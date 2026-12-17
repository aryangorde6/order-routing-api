"""Load the CSV files, validate every row, and record what looks wrong.

Each problem becomes an "issue" dict. Rows that can't be used are skipped
(action "skipped"); rows that load but look suspicious are kept and flagged
(action "flagged"). GET /data-issues returns this list.
"""
import csv
import logging
from pathlib import Path

from pydantic import BaseModel, ValidationError

from app import config
from app.models import Driver, Order, Truck

log = logging.getLogger("data_loader")

BOOL_COLUMNS = {"hazmat_certified", "on_duty", "refrigerated", "hazmat_approved",
                "temp_controlled", "hazmat"}


def issue(file: str, line: int | None, record_id: str | None, action: str, problem: str) -> dict:
    return {"file": file, "line": line, "id": record_id, "action": action, "problem": problem}


def describe_validation_error(error: ValidationError) -> str:
    """Turn a Pydantic error into one short line, e.g. 'weight_kg: Input should be greater than 0'."""
    parts = []
    for err in error.errors():
        field = ".".join(str(part) for part in err["loc"]) or "row"
        parts.append(f"{field}: {err['msg']}")
    return "; ".join(parts)


def csv_row_to_dict(row: dict) -> dict:
    """The CSV holds booleans as the text 'true'/'false'. Convert exactly those two
    spellings; anything else stays text and the model rejects it."""
    converted = {}
    for key, value in row.items():
        if key in BOOL_COLUMNS and value in ("true", "false"):
            converted[key] = value == "true"
        else:
            converted[key] = value
    return converted


def load_rows(path: Path, model: type[BaseModel], id_field: str) -> tuple[list, list[dict]]:
    """Validate each row with `model`. Skip invalid rows and repeated IDs (keep the first)."""
    records, issues, seen = [], [], {}
    with open(path, newline="", encoding="utf-8") as fh:
        for line, row in enumerate(csv.DictReader(fh), start=2):  # line 1 is the header
            record_id = row.get(id_field)
            try:
                record = model.model_validate(csv_row_to_dict(row))
            except ValidationError as error:
                issues.append(issue(path.name, line, record_id, "skipped",
                                    f"Invalid row: {describe_validation_error(error)}"))
                continue
            if record_id in seen:
                first = seen[record_id]
                same = first.model_dump() == record.model_dump()
                issues.append(issue(path.name, line, record_id, "skipped",
                                    f"Repeats {id_field} {record_id} from an earlier row "
                                    f"{'with the same contents' if same else 'with different contents'}; "
                                    f"the first row is kept."))
                continue
            seen[record_id] = record
            records.append(record)
    for item in issues:
        log.warning("%s line %s (%s): %s", item["file"], item["line"], item["id"], item["problem"])
    return records, issues


def probably_in_the_sea(lat: float, lon: float) -> bool:
    """Rough check for points off the Mumbai coast.

    Between 18.5 and 20 deg N the coastline runs at about 72.75-72.9 deg E, so a
    point west of 72.75 deg E in that band is very likely in the Arabian Sea.
    This is a flag for a human to look at, not a real coastline test.
    """
    return 18.5 <= lat <= 20.0 and lon < 72.75


def flag_drivers(drivers: list[Driver]) -> list[dict]:
    issues = []

    # Same name on different IDs: always key on driver_id.
    by_name: dict[str, list[str]] = {}
    for d in drivers:
        by_name.setdefault(d.name, []).append(d.driver_id)
    for name, ids in by_name.items():
        if len(ids) > 1:
            issues.append(issue("drivers.csv", None, ", ".join(ids), "flagged",
                                f"Name '{name}' is shared by {', '.join(ids)}. "
                                f"The service always uses driver_id, never the name."))

    # Drivers so close to the limit that no real trip fits.
    for d in drivers:
        if d.on_duty and d.hours_driven_today + config.HANDLING_HOURS >= config.MAX_HOURS_PER_DAY:
            issues.append(issue("drivers.csv", None, d.driver_id, "flagged",
                                f"Already at {d.hours_driven_today:g} h: the "
                                f"{config.HANDLING_HOURS:g} h handling time alone reaches the "
                                f"{config.MAX_HOURS_PER_DAY:g} h limit, so no real trip fits."))

    # Depots where hazmat orders can never be served.
    for depot in config.DEPOTS:
        if not any(d.hazmat_certified and d.on_duty for d in drivers if d.depot == depot):
            issues.append(issue("drivers.csv", None, depot, "flagged",
                                f"No on-duty hazmat-certified driver at {depot}: hazmat orders "
                                f"there can't be routed."))
    return issues


def load_fleet(data_dir: Path) -> tuple[list[Driver], list[Truck], list[dict]]:
    """Load drivers and trucks. Returns the usable rows and the list of issues."""
    drivers, driver_issues = load_rows(data_dir / "drivers.csv", Driver, "driver_id")
    trucks, truck_issues = load_rows(data_dir / "trucks.csv", Truck, "truck_id")
    return drivers, trucks, driver_issues + flag_drivers(drivers) + truck_issues


def check_sample_orders(path: Path) -> tuple[list[Order], list[dict]]:
    """Check orders.csv. These are sample requests, not state: the service never loads
    them, but the same problems would reach the API, so we report them.

    Returns the valid orders in file order (including a repeated ID, so the demo can
    send it) and the issues found.
    """
    orders, issues, seen = [], [], {}
    with open(path, newline="", encoding="utf-8") as fh:
        for line, row in enumerate(csv.DictReader(fh), start=2):
            order_id = row.get("order_id")
            try:
                order = Order.model_validate(csv_row_to_dict(row))
            except ValidationError as error:
                issues.append(issue(path.name, line, order_id, "flagged",
                                    f"Invalid order, the API answers 422: "
                                    f"{describe_validation_error(error)}"))
                continue
            if order_id in seen:
                same = seen[order_id].model_dump() == order.model_dump()
                issues.append(issue(path.name, line, order_id, "flagged",
                                    f"order_id {order_id} appears again "
                                    f"{'with the same contents' if same else 'with different contents'}; "
                                    f"the API treats the second one as a conflict (409)."))
            else:
                seen[order_id] = order
            orders.append(order)
            for label, lat, lon in (("pickup", order.pickup_lat, order.pickup_lon),
                                    ("drop", order.drop_lat, order.drop_lon)):
                if probably_in_the_sea(lat, lon):
                    issues.append(issue(path.name, line, order_id, "flagged",
                                        f"The {label} point ({lat}, {lon}) looks like it is in "
                                        f"the Arabian Sea, west of the Mumbai coast. Straight-line "
                                        f"distance can't tell; the order is still routed."))
    return orders, issues
