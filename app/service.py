"""The service layer: ties the routing core to the database.

This is where retries (idempotency), transactions and the batch flow live.
Each function returns plain dicts; app/main.py turns them into HTTP responses.
"""
import hashlib
import json
import sqlite3

from pydantic import ValidationError

from app import db, routing
from app.models import Order


class ApiError(Exception):
    """An error with an HTTP status, returned as {"error": {code, message, details}}."""

    def __init__(self, status_code: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def error_body(code: str, message: str, details=None) -> dict:
    return {"error": {"code": code, "message": message, "details": details}}


def field_errors(errors: list[dict]) -> list[dict]:
    """Pydantic errors -> [{"field": "weight_kg", "message": "..."}]."""
    result = []
    for err in errors:
        if err["type"] == "json_invalid":
            field = "body"
        else:
            field = ".".join(str(part) for part in err["loc"] if part != "body") or "body"
        result.append({"field": field, "message": err["msg"]})
    return result


def request_hash(order: Order) -> str:
    """Fingerprint of the validated order. Same values -> same hash, so 500 and 500.0 match."""
    canonical = json.dumps(order.model_dump(), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Shapes of the responses
# ---------------------------------------------------------------------------

def assignment_details(result: routing.RouteResult) -> dict:
    """What we store (and return) about a routing decision."""
    driver, truck, trip = result.best.driver, result.best.truck, result.best.trip
    return {
        "depot": trip.depot,
        "driver": {
            "driver_id": driver.driver_id,
            "name": driver.name,
            "licence_class": driver.licence_class,
            "hazmat_certified": driver.hazmat_certified,
            "rating": driver.rating,
            "hours_before_trip": round(driver.hours_driven_today, 2),
        },
        "truck": {
            "truck_id": truck.truck_id,
            "type": truck.type,
            "capacity_kg": truck.capacity_kg,
            "capacity_m3": truck.capacity_m3,
            "gvw_kg": truck.gvw_kg,
            "refrigerated": truck.refrigerated,
            "hazmat_approved": truck.hazmat_approved,
        },
        "distance_km": {
            "depot_to_pickup": round(trip.depot_to_pickup_km, 1),
            "pickup_to_drop": round(trip.pickup_to_drop_km, 1),
            "total": round(trip.total_km, 1),
        },
        "estimated_hours": round(trip.hours, 2),
        "driver_hours_after_trip": round(driver.hours_driven_today + trip.hours, 2),
        "valid_pairs": result.valid_pair_count,
        "reason": result.reason,
    }


def assignment_to_dict(row: sqlite3.Row) -> dict:
    return {
        "order_id": row["order_id"],
        "status": row["status"],
        **json.loads(row["details_json"]),
        "order": json.loads(row["order_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def unroutable_body(result: routing.RouteResult) -> dict:
    return {"order_id": result.order.order_id, "status": "unroutable",
            "blocked_by": result.blocked_by}


def save_assignment(conn: sqlite3.Connection, order: Order, order_hash: str,
                    result: routing.RouteResult) -> sqlite3.Row:
    return db.insert_assignment(
        conn, order.order_id, order_hash,
        driver_id=result.best.driver.driver_id,
        truck_id=result.best.truck.truck_id,
        estimated_hours=result.best.trip.hours,  # unrounded, so the 9 h check stays exact
        order_json=order.model_dump_json(),
        details_json=json.dumps(assignment_details(result)))


def existing_result(existing: sqlite3.Row, order_hash: str) -> tuple[int, dict]:
    """The answer when this order_id already has a live assignment (a retry or a clash)."""
    order_id = existing["order_id"]
    if existing["status"] == "completed":
        return 409, error_body(
            "order_completed",
            f"Order {order_id} was already delivered. Use a new order_id for a new order.",
            {"assignment": assignment_to_dict(existing)})
    if existing["request_hash"] != order_hash:
        return 409, error_body(
            "order_id_conflict",
            f"Order {order_id} is already routed with a different body. Use a new order_id, "
            f"or cancel the existing assignment first.",
            {"assignment": assignment_to_dict(existing)})
    # Same order_id, same body: a retry. Return what we already decided; reserve nothing new.
    return 200, {**assignment_to_dict(existing), "replayed": True}


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

def route_one(conn: sqlite3.Connection, order: Order) -> tuple[int, dict]:
    """Route one order. Returns (HTTP status, body).

    The whole read -> choose -> insert runs inside one write transaction, so a
    concurrent request can't take the same driver or truck in between.
    """
    order_hash = request_hash(order)
    try:
        with db.write_transaction(conn):
            existing = db.live_assignment(conn, order.order_id)
            if existing is not None:
                return existing_result(existing, order_hash)

            drivers, trucks = db.load_drivers(conn), db.load_trucks(conn)
            busy_drivers, busy_trucks = db.busy_ids(conn)
            result = routing.route_order(order, drivers, trucks, busy_drivers, busy_trucks)
            if not result.routed:
                # Not stored: a retry later is judged fresh against the fleet as it is then.
                return 200, unroutable_body(result)
            row = save_assignment(conn, order, order_hash, result)
    except sqlite3.IntegrityError:
        # Only reachable if something got past the lock: the unique indexes stopped it.
        return 409, error_body("double_booking_prevented",
                               "The database refused a second active assignment for the same "
                               "driver, truck or order. Nothing was saved; please retry.")
    return 201, {**assignment_to_dict(row), "replayed": False}


def route_batch(conn: sqlite3.Connection, raw_orders: list) -> dict:
    """Route a list of orders in one transaction. Results come back in input order.

    1. Validate each item on its own, so one bad item doesn't sink the batch.
    2. A repeated order_id inside the batch: the later one is a conflict.
    3. Orders already routed earlier: replay or conflict, as for a single call.
    4. The rest are routed most-constrained first (see routing.route_batch).
    """
    try:
        return _route_batch(conn, raw_orders)
    except sqlite3.IntegrityError:
        raise ApiError(409, "double_booking_prevented",
                       "The database refused a second active assignment for the same driver, "
                       "truck or order. Nothing in this batch was saved; please retry.")


def _route_batch(conn: sqlite3.Connection, raw_orders: list) -> dict:
    results: list[dict | None] = [None] * len(raw_orders)
    to_route: list[tuple[int, Order, str]] = []
    first_seen: dict[str, int] = {}

    with db.write_transaction(conn):
        for index, raw in enumerate(raw_orders):
            raw_id = raw.get("order_id") if isinstance(raw, dict) else None
            try:
                order = Order.model_validate(raw)
            except ValidationError as error:
                results[index] = {"index": index, "order_id": raw_id, "status": "invalid",
                                  "http_status": 422,
                                  **error_body("validation_error", "This order is invalid.",
                                               field_errors(error.errors()))}
                continue

            if order.order_id in first_seen:
                results[index] = {"index": index, "order_id": order.order_id, "status": "conflict",
                                  "http_status": 409,
                                  **error_body("duplicate_in_batch",
                                               f"order_id {order.order_id} already appears at "
                                               f"position {first_seen[order.order_id]} of this "
                                               f"batch; only the first one is routed.")}
                continue
            first_seen[order.order_id] = index

            order_hash = request_hash(order)
            existing = db.live_assignment(conn, order.order_id)
            if existing is not None:
                status_code, body = existing_result(existing, order_hash)
                if status_code == 200:
                    results[index] = {"index": index, "order_id": order.order_id,
                                      "status": "replayed", "http_status": 200,
                                      "assignment": assignment_to_dict(existing)}
                else:
                    results[index] = {"index": index, "order_id": order.order_id,
                                      "status": "conflict", "http_status": status_code, **body}
                continue
            to_route.append((index, order, order_hash))

        drivers, trucks = db.load_drivers(conn), db.load_trucks(conn)
        busy_drivers, busy_trucks = db.busy_ids(conn)
        processed = routing.route_batch([order for _, order, _ in to_route],
                                        drivers, trucks, busy_drivers, busy_trucks)
        processed_order = []
        for position, result in processed:
            index, order, order_hash = to_route[position]
            if result.routed:
                row = save_assignment(conn, order, order_hash, result)
                results[index] = {"index": index, "order_id": order.order_id, "status": "routed",
                                  "http_status": 201, "assignment": assignment_to_dict(row)}
            else:
                results[index] = {"index": index, "http_status": 200, **unroutable_body(result)}
            processed_order.append(order.order_id)

    summary: dict[str, int] = {}
    for item in results:
        summary[item["status"]] = summary.get(item["status"], 0) + 1
    return {"summary": summary, "processed_order": processed_order, "results": results}


# ---------------------------------------------------------------------------
# Assignments
# ---------------------------------------------------------------------------

def get_assignment(conn: sqlite3.Connection, order_id: str) -> dict:
    row = db.latest_assignment(conn, order_id)
    if row is None:
        raise ApiError(404, "not_found", f"No assignment for order {order_id}.")
    return assignment_to_dict(row)


def cancel_assignment(conn: sqlite3.Connection, order_id: str) -> dict:
    """Cancel, freeing the driver and the truck. Cancelling twice is harmless (returns 200)."""
    with db.write_transaction(conn):
        row = db.latest_assignment(conn, order_id)
        if row is None:
            raise ApiError(404, "not_found", f"No assignment for order {order_id}.")
        if row["status"] == "completed":
            raise ApiError(409, "already_completed",
                           f"Order {order_id} was already delivered, so it can't be cancelled.")
        if row["status"] == "active":
            row = db.set_status(conn, row["id"], "cancelled")
    return assignment_to_dict(row)


def complete_assignment(conn: sqlite3.Connection, order_id: str) -> dict:
    """Mark delivered: free the truck and the driver, and add the trip hours to the driver."""
    with db.write_transaction(conn):
        row = db.latest_assignment(conn, order_id)
        if row is None:
            raise ApiError(404, "not_found", f"No assignment for order {order_id}.")
        if row["status"] == "cancelled":
            raise ApiError(409, "cancelled", f"Order {order_id} was cancelled, so it can't be "
                                             f"completed.")
        if row["status"] == "completed":
            # Not a silent 200: completing twice would add the hours twice.
            raise ApiError(409, "already_completed", f"Order {order_id} is already completed.")
        db.add_driver_hours(conn, row["driver_id"], row["estimated_hours"])
        row = db.set_status(conn, row["id"], "completed")
    return assignment_to_dict(row)


# ---------------------------------------------------------------------------
# Fleet listings
# ---------------------------------------------------------------------------

def list_drivers(conn: sqlite3.Connection, available: bool | None) -> list[dict]:
    busy_drivers, _ = db.busy_ids(conn)
    result = []
    for driver in db.load_drivers(conn):
        is_available = driver.on_duty and driver.driver_id not in busy_drivers
        if available is None or available == is_available:
            result.append({**driver.model_dump(),
                           "hours_driven_today": round(driver.hours_driven_today, 2),
                           "on_assignment": driver.driver_id in busy_drivers,
                           "available": is_available})
    return result


def list_trucks(conn: sqlite3.Connection, available: bool | None) -> list[dict]:
    _, busy_trucks = db.busy_ids(conn)
    result = []
    for truck in db.load_trucks(conn):
        is_available = truck.status == "available" and truck.truck_id not in busy_trucks
        if available is None or available == is_available:
            result.append({**truck.model_dump(),
                           "on_assignment": truck.truck_id in busy_trucks,
                           "available": is_available})
    return result
