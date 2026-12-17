"""The scoring rule: which valid pair wins, and the explanation when none is valid."""
import random

from app import routing
from tests.factories import make_driver, make_order, make_truck


def pick(order, drivers, trucks):
    result = routing.route_order(order, drivers, trucks)
    assert result.routed, result.blocked_by
    return result.best.truck.truck_id, result.best.driver.driver_id


def test_small_parcel_gets_a_mini_not_a_20ft():
    trucks = [make_truck("20ft", truck_id="T-20FT"), make_truck("lcv", truck_id="T-LCV"),
              make_truck("mini", truck_id="T-MINI")]
    drivers = [make_driver(driver_id="D-HMV", licence_class="HMV"), make_driver(driver_id="D-LMV")]
    assert pick(make_order(weight_kg=120, volume_m3=0.8), drivers, trucks) == ("T-MINI", "D-LMV")


def test_medium_parcel_gets_an_lcv_when_the_mini_is_too_small():
    trucks = [make_truck("mini", truck_id="T-MINI"), make_truck("lcv", truck_id="T-LCV"),
              make_truck("14ft", truck_id="T-14FT")]
    assert pick(make_order(weight_kg=772, volume_m3=5), [make_driver()], trucks)[0] == "T-LCV"


def test_non_hazmat_order_avoids_a_hazmat_certified_driver():
    # The certified driver is fresher, but the order doesn't need the certificate.
    drivers = [make_driver(driver_id="D-HAZ", hazmat_certified=True, licence_class="HMV",
                           hours_driven_today=0),
               make_driver(driver_id="D-PLAIN", hours_driven_today=5)]
    assert pick(make_order(), drivers, [make_truck("mini")]) == ("T1", "D-PLAIN")


def test_express_order_gets_the_highest_rated_driver():
    drivers = [make_driver(driver_id="D-FRESH", rating=3.6, hours_driven_today=0),
               make_driver(driver_id="D-BEST", rating=4.8, hours_driven_today=5)]
    trucks = [make_truck("mini")]
    assert pick(make_order(priority="express"), drivers, trucks)[1] == "D-BEST"
    # A standard order instead goes to the driver with the most hours left.
    assert pick(make_order(priority="standard"), drivers, trucks)[1] == "D-FRESH"


def test_standard_order_goes_to_the_driver_with_most_hours_left():
    drivers = [make_driver(driver_id="D-TIRED", hours_driven_today=6),
               make_driver(driver_id="D-FRESH", hours_driven_today=1)]
    assert pick(make_order(), drivers, [make_truck("mini")])[1] == "D-FRESH"


def test_ties_are_broken_by_ids_whatever_the_input_order():
    drivers = [make_driver(driver_id=f"D{i}") for i in (3, 1, 2)]
    trucks = [make_truck("mini", truck_id=f"T{i}") for i in (2, 3, 1)]
    for seed in range(5):
        random.Random(seed).shuffle(drivers)
        random.Random(seed + 10).shuffle(trucks)
        assert pick(make_order(), drivers, trucks) == ("T1", "D1")


def test_small_hazmat_parcel_gets_a_14ft_not_a_20ft():
    # Truck is chosen before driver, so an HMV driver doesn't pull the order into a 20ft.
    trucks = [make_truck("20ft", truck_id="T-20FT"), make_truck("14ft", truck_id="T-14FT")]
    drivers = [make_driver(licence_class="HMV", hazmat_certified=True)]
    assert pick(make_order(weight_kg=66, volume_m3=0.3, hazmat=True), drivers, trucks)[0] == "T-14FT"


def test_dry_goods_avoid_a_refrigerated_truck_when_a_plain_one_fits():
    # The reefer is a tighter fit (3,000 kg) but cooling is wasted on dry goods.
    trucks = [make_truck("reefer", truck_id="T-REEFER"), make_truck("14ft", truck_id="T-14FT")]
    assert pick(make_order(weight_kg=2137, volume_m3=12.1), [make_driver()], trucks)[0] == "T-14FT"


def test_reason_names_the_choice_and_hours():
    result = routing.route_order(make_order(priority="express"),
                                 [make_driver(driver_id="D9", rating=4.7)], [make_truck("mini")])
    assert "Express order: D9" in result.reason
    assert "T1 (mini" in result.reason
    assert "limit 9" in result.reason


def test_blocked_explanation_gives_crisp_reasons_and_rule_counts():
    order = make_order(weight_kg=9000)
    result = routing.route_order(order, [make_driver()], [make_truck("mini"), make_truck("lcv", truck_id="T2")])
    assert not result.routed
    assert result.blocked_by["reasons"] == ["No truck in the fleet can carry 9,000 kg (largest is 2,000 kg)."]
    assert result.blocked_by["pairs_checked"] == 2
    assert result.blocked_by["rules"][0]["rule"] == "2_capacity"
    assert result.blocked_by["rules"][0]["pairs_failed"] == 2


def test_blocked_explanation_when_no_depot_is_near():
    # Pickup in Kolkata: more than 100 km from every depot.
    order = make_order(pickup_lat=22.57, pickup_lon=88.36, drop_lat=22.6, drop_lon=88.4)
    result = routing.route_order(order, [make_driver()], [make_truck()])
    assert result.blocked_by["reasons"][0].startswith("No depot within 100 km of the pickup")


def test_blocked_explanation_names_busy_resources():
    result = routing.route_order(make_order(), [make_driver()], [make_truck()],
                                 busy_driver_ids={"D1"})
    assert "on another active assignment" in result.blocked_by["reasons"][0]
    assert "drivers D1" in result.blocked_by["reasons"][0]
