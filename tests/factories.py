"""Small helpers to build test orders, drivers, trucks and CSV files."""
import csv
from pathlib import Path

from app import config
from app.models import Driver, Order, Truck

# A pickup and drop close to the Delhi depot: a short trip (about 1 h).
NEAR_DELHI = {"pickup_lat": 28.62, "pickup_lon": 77.22, "drop_lat": 28.70, "drop_lon": 77.30}


def order_data(**overrides) -> dict:
    data = {"order_id": "T-1", "customer": "Test", **NEAR_DELHI, "weight_kg": 100,
            "volume_m3": 1.0, "temp_controlled": False, "hazmat": False, "priority": "standard"}
    data.update(overrides)
    return data


def make_order(**overrides) -> Order:
    return Order(**order_data(**overrides))


def make_driver(**overrides) -> Driver:
    data = {"driver_id": "D1", "name": "Test Driver", "licence_class": "LMV",
            "hazmat_certified": False, "depot": "DEL", "hours_driven_today": 0,
            "on_duty": True, "rating": 4.0}
    data.update(overrides)
    return Driver(**data)


TRUCK_TYPES = {
    "mini": (750, 4.0, 1800, False, False),
    "lcv": (2000, 12.0, 4500, False, False),
    "14ft": (4000, 22.0, 7000, False, True),
    "20ft": (7000, 38.0, 12000, False, True),
    "reefer": (3000, 18.0, 7400, True, False),
    "reefer_hv": (6000, 30.0, 11000, True, True),
}


def make_truck(truck_type: str = "mini", **overrides) -> Truck:
    kg, m3, gvw, refrigerated, hazmat = TRUCK_TYPES[truck_type]
    data = {"truck_id": "T1", "type": truck_type, "capacity_kg": kg, "capacity_m3": m3,
            "gvw_kg": gvw, "refrigerated": refrigerated, "hazmat_approved": hazmat,
            "depot": "DEL", "status": "available"}
    data.update(overrides)
    return Truck(**data)


def write_csv(path: Path, records: list) -> None:
    rows = [record.model_dump() for record in records]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (str(v).lower() if isinstance(v, bool) else v) for k, v in row.items()})


def write_fleet(data_dir: Path, drivers: list[Driver], trucks: list[Truck]) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    write_csv(data_dir / "drivers.csv", drivers)
    write_csv(data_dir / "trucks.csv", trucks)
    return data_dir


def sample_orders() -> list[dict]:
    """The 30 rows of data/orders.csv as JSON-ready dicts (bools and numbers converted)."""
    def value(key, text):
        if key in ("order_id", "customer", "priority"):
            return text
        if text in ("true", "false"):
            return text == "true"
        return float(text)

    with open(config.DATA_DIR / "orders.csv", newline="", encoding="utf-8") as fh:
        return [{k: value(k, v) for k, v in row.items()} for row in csv.DictReader(fh)]


def sample_order(order_id: str) -> dict:
    """The first sample order with this ID."""
    return next(o for o in sample_orders() if o["order_id"] == order_id)
