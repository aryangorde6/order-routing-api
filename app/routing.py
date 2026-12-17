"""Routing core: the 8 hard rules, the scoring rule and the reason text.

This module is plain Python: no FastAPI and no database. Its inputs are an
order plus the current drivers, trucks and the IDs already busy on active
assignments. That keeps every rule and the scoring unit-testable on its own.
"""
import math
from dataclasses import dataclass

from app import config
from app.models import Driver, Order, Truck


# ---------------------------------------------------------------------------
# Distance and trip time
# ---------------------------------------------------------------------------

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance over the Earth's surface, in km."""
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    a = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * config.EARTH_RADIUS_KM * math.asin(math.sqrt(a))


@dataclass(frozen=True)
class Trip:
    """The trip for one order from one depot: depot -> pickup -> drop."""

    depot: str
    depot_to_pickup_km: float
    pickup_to_drop_km: float

    @property
    def total_km(self) -> float:
        return self.depot_to_pickup_km + self.pickup_to_drop_km

    @property
    def hours(self) -> float:
        return self.total_km / config.AVERAGE_SPEED_KMH + config.HANDLING_HOURS


def estimate_trip(order: Order, depot: str) -> Trip:
    depot_lat, depot_lon = config.DEPOTS[depot]
    return Trip(
        depot=depot,
        depot_to_pickup_km=haversine_km(depot_lat, depot_lon, order.pickup_lat, order.pickup_lon),
        pickup_to_drop_km=haversine_km(order.pickup_lat, order.pickup_lon,
                                       order.drop_lat, order.drop_lon),
    )


def kg(value: float) -> str:
    return f"{value:,.0f} kg"


def m3(value: float) -> str:
    return f"{value:g} m³"


# ---------------------------------------------------------------------------
# The 8 hard rules. Each returns None when the rule passes, or a message
# saying why it fails.
# ---------------------------------------------------------------------------

def rule_1_available(driver: Driver, truck: Truck,
                     busy_driver_ids: set[str], busy_truck_ids: set[str]) -> str | None:
    if truck.status != "available":
        return f"Truck {truck.truck_id} is in {truck.status}"
    if truck.truck_id in busy_truck_ids:
        return f"Truck {truck.truck_id} is already on an active assignment"
    if not driver.on_duty:
        return f"Driver {driver.driver_id} is off duty"
    if driver.driver_id in busy_driver_ids:
        return f"Driver {driver.driver_id} is already on an active assignment"
    return None


def rule_2_capacity(order: Order, truck: Truck) -> str | None:
    if order.weight_kg > truck.capacity_kg:
        return (f"Truck {truck.truck_id} carries up to {kg(truck.capacity_kg)}; "
                f"the order is {kg(order.weight_kg)}")
    if order.volume_m3 > truck.capacity_m3:
        return (f"Truck {truck.truck_id} holds up to {m3(truck.capacity_m3)}; "
                f"the order is {m3(order.volume_m3)}")
    return None


def rule_3_refrigeration(order: Order, truck: Truck) -> str | None:
    if order.temp_controlled and not truck.refrigerated:
        return f"The order needs refrigeration; truck {truck.truck_id} ({truck.type}) is not refrigerated"
    return None


def rule_4_hazmat(order: Order, driver: Driver, truck: Truck) -> str | None:
    if not order.hazmat:
        return None
    if not truck.hazmat_approved:
        return f"Hazmat order; truck {truck.truck_id} is not hazmat-approved"
    if not driver.hazmat_certified:
        return f"Hazmat order; driver {driver.driver_id} is not hazmat-certified"
    return None


def rule_5_licence(driver: Driver, truck: Truck) -> str | None:
    if truck.gvw_kg > config.HMV_GVW_THRESHOLD_KG and driver.licence_class != "HMV":
        return (f"Truck {truck.truck_id} ({truck.type}) weighs {kg(truck.gvw_kg)} gross, over "
                f"{kg(config.HMV_GVW_THRESHOLD_KG)}, so it needs an HMV licence; "
                f"driver {driver.driver_id} has {driver.licence_class}")
    return None


def rule_6_same_depot(driver: Driver, truck: Truck) -> str | None:
    if driver.depot != truck.depot:
        return (f"Driver {driver.driver_id} is at {driver.depot}; "
                f"truck {truck.truck_id} is at {truck.depot}")
    return None


def rule_7_hours(driver: Driver, trip: Trip) -> str | None:
    total = driver.hours_driven_today + trip.hours
    if total > config.MAX_HOURS_PER_DAY:
        return (f"Driver {driver.driver_id} has driven {driver.hours_driven_today:g} h today; "
                f"this {trip.hours:.2f} h trip would make {total:.2f} h "
                f"(limit {config.MAX_HOURS_PER_DAY:g} h)")
    return None


def rule_8_pickup_range(trip: Trip) -> str | None:
    if trip.depot_to_pickup_km > config.MAX_PICKUP_DISTANCE_KM:
        return (f"The pickup is {trip.depot_to_pickup_km:.0f} km from {trip.depot} "
                f"(limit {config.MAX_PICKUP_DISTANCE_KM:g} km)")
    return None


RULE_NAMES = ["1_available", "2_capacity", "3_refrigeration", "4_hazmat",
              "5_licence", "6_same_depot", "7_hours", "8_pickup_range"]


def check_pair(order: Order, driver: Driver, truck: Truck, trip: Trip,
               busy_driver_ids: set[str], busy_truck_ids: set[str]) -> list[tuple[str, str]]:
    """Run all 8 rules on one pair. Returns (rule name, message) for each rule that fails."""
    results = [
        ("1_available", rule_1_available(driver, truck, busy_driver_ids, busy_truck_ids)),
        ("2_capacity", rule_2_capacity(order, truck)),
        ("3_refrigeration", rule_3_refrigeration(order, truck)),
        ("4_hazmat", rule_4_hazmat(order, driver, truck)),
        ("5_licence", rule_5_licence(driver, truck)),
        ("6_same_depot", rule_6_same_depot(driver, truck)),
        ("7_hours", rule_7_hours(driver, trip)),
        ("8_pickup_range", rule_8_pickup_range(trip)),
    ]
    return [(name, message) for name, message in results if message is not None]


@dataclass
class Candidate:
    """One driver + truck pair for one order, with the rules it fails (if any)."""

    driver: Driver
    truck: Truck
    trip: Trip
    failures: list[tuple[str, str]]

    @property
    def is_valid(self) -> bool:
        return not self.failures


def evaluate_pairs(order: Order, drivers: list[Driver], trucks: list[Truck],
                   busy_driver_ids: set[str], busy_truck_ids: set[str]) -> list[Candidate]:
    """Check every driver + truck pair from the same depot against all 8 rules.

    A driver and a truck from different depots break rule 6 by definition, so
    we don't build those pairs at all (it saves 3/4 of the work). check_pair
    still runs rule 6, so such a pair could never pass if passed in directly.
    """
    trips = {depot: estimate_trip(order, depot) for depot in config.DEPOTS}
    candidates = []
    for truck in trucks:
        for driver in drivers:
            if driver.depot != truck.depot:
                continue
            trip = trips[truck.depot]
            failures = check_pair(order, driver, truck, trip, busy_driver_ids, busy_truck_ids)
            candidates.append(Candidate(driver, truck, trip, failures))
    return candidates


# ---------------------------------------------------------------------------
# Scoring: how to pick the best of several valid pairs
# ---------------------------------------------------------------------------

def truck_penalty(order: Order, truck: Truck) -> int:
    """1 if a refrigerated truck would carry goods that don't need cooling."""
    return 1 if truck.refrigerated and not order.temp_controlled else 0


def truck_waste(order: Order, truck: Truck) -> float:
    """Unused share of the truck's weight capacity plus its volume capacity. 0 = full."""
    return ((truck.capacity_kg - order.weight_kg) / truck.capacity_kg
            + (truck.capacity_m3 - order.volume_m3) / truck.capacity_m3)


def driver_penalty(order: Order, driver: Driver, truck: Truck) -> int:
    """Count the scarce driver skills this pair would use without needing them."""
    penalty = 0
    if driver.hazmat_certified and not order.hazmat:
        penalty += 1
    if driver.licence_class == "HMV" and truck.gvw_kg <= config.HMV_GVW_THRESHOLD_KG:
        penalty += 1
    return penalty


def hours_after_trip(driver: Driver, trip: Trip) -> float:
    return driver.hours_driven_today + trip.hours


def score(order: Order, candidate: Candidate) -> tuple:
    """Sort key for a valid pair. Lower is better, compared item by item.

    Truck first (no wasted refrigeration, then the tightest fit), then the
    driver for that truck (express: highest rating first; then fewest unneeded
    scarce skills; then fewest hours after the trip), then IDs so ties always
    resolve the same way.
    """
    driver, truck = candidate.driver, candidate.truck
    truck_part = (truck_penalty(order, truck), truck_waste(order, truck))
    driver_part = (driver_penalty(order, driver, truck), hours_after_trip(driver, candidate.trip))
    if order.priority == "express":
        driver_part = (-driver.rating,) + driver_part
    return truck_part + driver_part + (truck.truck_id, driver.driver_id)


# ---------------------------------------------------------------------------
# Routing one order
# ---------------------------------------------------------------------------

@dataclass
class RouteResult:
    order: Order
    valid_pair_count: int
    best: Candidate | None = None
    reason: str | None = None
    blocked_by: dict | None = None

    @property
    def routed(self) -> bool:
        return self.best is not None


def route_order(order: Order, drivers: list[Driver], trucks: list[Truck],
                busy_driver_ids: set[str] = frozenset(),
                busy_truck_ids: set[str] = frozenset()) -> RouteResult:
    """Pick the best valid driver + truck pair, or explain why there is none."""
    candidates = evaluate_pairs(order, drivers, trucks, busy_driver_ids, busy_truck_ids)
    valid = [c for c in candidates if c.is_valid]
    if not valid:
        return RouteResult(order, 0, blocked_by=explain_blocked(order, drivers, trucks, candidates))
    valid.sort(key=lambda c: score(order, c))
    best = valid[0]
    return RouteResult(order, len(valid), best, build_reason(order, best, valid))


def count_valid_pairs(order: Order, drivers: list[Driver], trucks: list[Truck],
                      busy_driver_ids: set[str], busy_truck_ids: set[str]) -> int:
    candidates = evaluate_pairs(order, drivers, trucks, busy_driver_ids, busy_truck_ids)
    return sum(1 for c in candidates if c.is_valid)


def build_reason(order: Order, best: Candidate, valid: list[Candidate]) -> str:
    """Explain the choice in plain words, from the factors that decided it."""
    driver, truck, trip = best.driver, best.truck, best.trip
    sentences = []

    # Express: the driver was chosen first.
    if order.priority == "express":
        sentences.append(
            f"Express order: {driver.driver_id} ({driver.name}, rating {driver.rating:g}) is the "
            f"highest-rated driver who can take it.")

    # The truck.
    truck_text = (f"{truck.truck_id} ({truck.type}, {kg(truck.capacity_kg)} / "
                  f"{m3(truck.capacity_m3)})")
    usable_trucks = {c.truck.truck_id for c in valid}
    if len(usable_trucks) == 1:
        sentences.append(f"{truck_text} is the only free truck at {trip.depot} that can take "
                         f"{kg(order.weight_kg)} / {m3(order.volume_m3)}.")
    else:
        sentences.append(f"{truck_text} is the tightest fit for {kg(order.weight_kg)} / "
                         f"{m3(order.volume_m3)} among {len(usable_trucks)} usable trucks "
                         f"at {trip.depot}.")
    if truck_penalty(order, truck):
        sentences.append("It is refrigerated although the goods don't need it, "
                         "because no plain truck could take the order.")

    # The driver (standard orders; express was explained above).
    same_truck = [c for c in valid if c.truck.truck_id == truck.truck_id]
    my_penalty = driver_penalty(order, driver, truck)
    if order.priority == "standard":
        equals = [c for c in same_truck if driver_penalty(order, c.driver, truck) == my_penalty]
        if len(same_truck) == 1:
            sentences.append(f"{driver.driver_id} ({driver.name}) is the only driver who can take it.")
        else:
            sentences.append(f"{driver.driver_id} ({driver.name}) has the fewest hours after this "
                             f"trip among {len(equals)} suitable drivers, which spreads the work.")
    if my_penalty == 0 and any(driver_penalty(order, c.driver, truck) > 0 for c in same_truck):
        sentences.append("Hazmat-certified and HMV drivers were kept free for orders that need them.")
    elif my_penalty > 0:
        skills = []
        if driver.hazmat_certified and not order.hazmat:
            skills.append("a hazmat certificate")
        if driver.licence_class == "HMV" and truck.gvw_kg <= config.HMV_GVW_THRESHOLD_KG:
            skills.append("an HMV licence")
        why = ("express orders put rating first" if order.priority == "express"
               else "no driver without them could take it")
        sentences.append(f"This driver's {' and '.join(skills)} is not needed here, but {why}.")

    # Licence.
    if truck.gvw_kg > config.HMV_GVW_THRESHOLD_KG:
        sentences.append(f"The {truck.type} is {kg(truck.gvw_kg)} gross, so it needs the "
                         f"driver's HMV licence.")
    elif driver.licence_class == "LMV":
        sentences.append(f"An LMV licence is enough for a {truck.type} truck.")

    # Hours.
    sentences.append(f"Trip {trip.total_km:.0f} km, about {trip.hours:.1f} h; the driver will be at "
                     f"{hours_after_trip(driver, trip):.1f} h today (limit "
                     f"{config.MAX_HOURS_PER_DAY:g}). Chosen from {len(valid)} valid pairs.")
    return " ".join(sentences)


def explain_blocked(order: Order, drivers: list[Driver], trucks: list[Truck],
                    candidates: list[Candidate]) -> dict:
    """Say why no pair works: crisp order-level reasons first, then per-rule counts."""
    trips = {depot: estimate_trip(order, depot) for depot in config.DEPOTS}
    nearby = [depot for depot, trip in trips.items()
              if trip.depot_to_pickup_km <= config.MAX_PICKUP_DISTANCE_KM]
    reasons = []

    if not nearby:
        nearest = min(trips.values(), key=lambda trip: trip.depot_to_pickup_km)
        reasons.append(f"No depot within {config.MAX_PICKUP_DISTANCE_KM:g} km of the pickup "
                       f"(nearest is {nearest.depot}, {nearest.depot_to_pickup_km:.0f} km away).")
    if trucks and order.weight_kg > max(t.capacity_kg for t in trucks):
        reasons.append(f"No truck in the fleet can carry {kg(order.weight_kg)} "
                       f"(largest is {kg(max(t.capacity_kg for t in trucks))}).")
    if trucks and order.volume_m3 > max(t.capacity_m3 for t in trucks):
        reasons.append(f"No truck in the fleet can hold {m3(order.volume_m3)} "
                       f"(largest is {m3(max(t.capacity_m3 for t in trucks))}).")
    for depot in nearby:
        trip = trips[depot]
        if trip.hours > config.MAX_HOURS_PER_DAY:
            reasons.append(f"The trip alone takes {trip.hours:.1f} h from {depot} "
                           f"({trip.total_km:,.0f} km), over the "
                           f"{config.MAX_HOURS_PER_DAY:g} h daily limit.")
        if order.hazmat and not any(d.hazmat_certified for d in drivers if d.depot == depot):
            reasons.append(f"No hazmat-certified driver at {depot}.")

    # Look only at pairs from the depot(s) that could serve this pickup. Counting
    # every far-away pair as "blocked by rule 8" would tell the caller nothing.
    depots_checked = nearby or list(config.DEPOTS)
    looked_at = [c for c in candidates if c.truck.depot in depots_checked]

    # Pairs that fail only rule 1, with an on-duty driver and a working truck,
    # would work once their driver or truck finishes its current assignment.
    only_busy = [c for c in looked_at
                 if [name for name, _ in c.failures] == ["1_available"]
                 and c.driver.on_duty and c.truck.status == "available"]
    if only_busy:
        trucks_needed = sorted({c.truck.truck_id for c in only_busy})
        drivers_needed = sorted({c.driver.driver_id for c in only_busy})
        reasons.append(f"Every suitable driver or truck is on another active assignment. "
                       f"It could go once one of these is free: trucks {', '.join(trucks_needed)}; "
                       f"drivers {', '.join(drivers_needed)}.")
    if not reasons:
        reasons.append("Every driver + truck pair near the pickup breaks at least one rule; "
                       "see the per-rule counts.")

    counts: dict[str, int] = {}
    examples: dict[str, str] = {}
    for c in looked_at:
        for name, message in c.failures:
            counts[name] = counts.get(name, 0) + 1
            examples.setdefault(name, message)
    rules = [{"rule": name, "pairs_failed": counts[name], "example": examples[name]}
             for name in RULE_NAMES if name in counts]

    return {
        "reasons": reasons,
        "depots_checked": depots_checked,
        "pairs_checked": len(looked_at),
        "rules": rules,
    }


# ---------------------------------------------------------------------------
# Routing a batch
# ---------------------------------------------------------------------------

def batch_priority(order: Order, valid_pairs: int, index: int) -> tuple:
    """Process order for a batch, lower first: fewest valid pairs, then express,
    then heavier, then input position."""
    return (valid_pairs, order.priority != "express", -order.weight_kg, index)


def route_batch(orders: list[Order], drivers: list[Driver], trucks: list[Truck],
                busy_driver_ids: set[str] = frozenset(),
                busy_truck_ids: set[str] = frozenset()) -> list[tuple[int, RouteResult]]:
    """Route several orders, most-constrained first.

    Returns (index in `orders`, result) in the order the orders were processed.
    After each assignment the remaining orders are counted again, because the
    pair just taken may have been one of their few options.
    """
    busy_drivers = set(busy_driver_ids)
    busy_trucks = set(busy_truck_ids)
    pending = list(enumerate(orders))
    processed = []
    while pending:
        pending.sort(key=lambda item: batch_priority(
            item[1], count_valid_pairs(item[1], drivers, trucks, busy_drivers, busy_trucks), item[0]))
        index, order = pending.pop(0)
        result = route_order(order, drivers, trucks, busy_drivers, busy_trucks)
        if result.routed:
            busy_drivers.add(result.best.driver.driver_id)
            busy_trucks.add(result.best.truck.truck_id)
        processed.append((index, result))
    return processed
