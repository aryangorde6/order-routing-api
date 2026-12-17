"""SQLite storage: the schema, seeding, and the small queries the service needs.

Everything lives in one file (data/state.db by default), so assignments and
updated driver hours survive a restart.
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.models import Driver, Truck

SCHEMA = """
CREATE TABLE IF NOT EXISTS drivers (
    driver_id          TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    licence_class      TEXT NOT NULL,
    hazmat_certified   INTEGER NOT NULL,
    depot              TEXT NOT NULL,
    hours_driven_today REAL NOT NULL,
    on_duty            INTEGER NOT NULL,
    rating             REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS trucks (
    truck_id        TEXT PRIMARY KEY,
    type            TEXT NOT NULL,
    capacity_kg     REAL NOT NULL,
    capacity_m3     REAL NOT NULL,
    gvw_kg          REAL NOT NULL,
    refrigerated    INTEGER NOT NULL,
    hazmat_approved INTEGER NOT NULL,
    depot           TEXT NOT NULL,
    status          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assignments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        TEXT NOT NULL,
    request_hash    TEXT NOT NULL,   -- sha256 of the validated request body
    status          TEXT NOT NULL CHECK (status IN ('active', 'completed', 'cancelled')),
    driver_id       TEXT NOT NULL REFERENCES drivers(driver_id),
    truck_id        TEXT NOT NULL REFERENCES trucks(truck_id),
    estimated_hours REAL NOT NULL,   -- added to the driver's hours on completion
    order_json      TEXT NOT NULL,   -- the request, as JSON
    details_json    TEXT NOT NULL,   -- the routing result (driver, truck, distances, reason)
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

-- Safety net under the transaction: even if a bug got past the locking, the
-- database itself refuses a second active job for the same truck or driver.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_job_per_truck
    ON assignments(truck_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS one_active_job_per_driver
    ON assignments(driver_id) WHERE status = 'active';
-- An order has at most one live assignment. A cancelled one may be routed again.
CREATE UNIQUE INDEX IF NOT EXISTS one_live_assignment_per_order
    ON assignments(order_id) WHERE status IN ('active', 'completed');
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    """Open a connection. One per request; they are cheap.

    isolation_level=None: we start and end transactions ourselves (BEGIN IMMEDIATE).
    timeout=10: a writer waits up to 10 s for another writer to finish.
    """
    conn = sqlite3.connect(db_path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """Run a block as one transaction that holds SQLite's write lock from the start.

    BEGIN IMMEDIATE takes the lock before we read anything. A second request
    that also wants to write waits here until the first commits, and then reads
    the updated state. So two routings can never both see the same truck as free.
    Any exception rolls everything back.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init_db(conn: sqlite3.Connection) -> None:
    # WAL lets readers (GET requests) carry on while a writer holds the lock.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)


def insert_fleet(conn: sqlite3.Connection, drivers: list[Driver], trucks: list[Truck]) -> None:
    conn.executemany(
        "INSERT INTO drivers VALUES (:driver_id, :name, :licence_class, :hazmat_certified, "
        ":depot, :hours_driven_today, :on_duty, :rating)",
        [d.model_dump() for d in drivers])
    conn.executemany(
        "INSERT INTO trucks VALUES (:truck_id, :type, :capacity_kg, :capacity_m3, :gvw_kg, "
        ":refrigerated, :hazmat_approved, :depot, :status)",
        [t.model_dump() for t in trucks])


def seed_if_empty(conn: sqlite3.Connection, drivers: list[Driver], trucks: list[Truck]) -> bool:
    """Load the fleet from CSV only on first start. Later starts keep the saved state."""
    with write_transaction(conn):
        has_fleet = conn.execute("SELECT (SELECT COUNT(*) FROM drivers) + "
                                 "(SELECT COUNT(*) FROM trucks)").fetchone()[0]
        if has_fleet:
            return False
        insert_fleet(conn, drivers, trucks)
        return True


def reseed(conn: sqlite3.Connection, drivers: list[Driver], trucks: list[Truck]) -> None:
    """Throw away all assignments and reload the fleet from CSV (make reset)."""
    with write_transaction(conn):
        conn.execute("DELETE FROM assignments")
        conn.execute("DELETE FROM drivers")
        conn.execute("DELETE FROM trucks")
        insert_fleet(conn, drivers, trucks)


# ---------------------------------------------------------------------------
# Fleet
# ---------------------------------------------------------------------------

def load_drivers(conn: sqlite3.Connection) -> list[Driver]:
    rows = conn.execute("SELECT * FROM drivers ORDER BY driver_id").fetchall()
    return [Driver(**{**dict(row), "hazmat_certified": bool(row["hazmat_certified"]),
                      "on_duty": bool(row["on_duty"])}) for row in rows]


def load_trucks(conn: sqlite3.Connection) -> list[Truck]:
    rows = conn.execute("SELECT * FROM trucks ORDER BY truck_id").fetchall()
    return [Truck(**{**dict(row), "refrigerated": bool(row["refrigerated"]),
                     "hazmat_approved": bool(row["hazmat_approved"])}) for row in rows]


def busy_ids(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
    """Drivers and trucks that are on an active assignment right now."""
    rows = conn.execute("SELECT driver_id, truck_id FROM assignments WHERE status = 'active'")
    drivers, trucks = set(), set()
    for row in rows:
        drivers.add(row["driver_id"])
        trucks.add(row["truck_id"])
    return drivers, trucks


def add_driver_hours(conn: sqlite3.Connection, driver_id: str, hours: float) -> None:
    conn.execute("UPDATE drivers SET hours_driven_today = hours_driven_today + ? "
                 "WHERE driver_id = ?", (hours, driver_id))


# ---------------------------------------------------------------------------
# Assignments
# ---------------------------------------------------------------------------

def insert_assignment(conn: sqlite3.Connection, order_id: str, request_hash: str,
                      driver_id: str, truck_id: str, estimated_hours: float,
                      order_json: str, details_json: str) -> sqlite3.Row:
    timestamp = now()
    cursor = conn.execute(
        "INSERT INTO assignments (order_id, request_hash, status, driver_id, truck_id, "
        "estimated_hours, order_json, details_json, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)",
        (order_id, request_hash, driver_id, truck_id, estimated_hours,
         order_json, details_json, timestamp, timestamp))
    return get_assignment_by_id(conn, cursor.lastrowid)


def get_assignment_by_id(conn: sqlite3.Connection, assignment_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()


def latest_assignment(conn: sqlite3.Connection, order_id: str) -> sqlite3.Row | None:
    """The most recent assignment for an order, whatever its status."""
    return conn.execute("SELECT * FROM assignments WHERE order_id = ? ORDER BY id DESC LIMIT 1",
                        (order_id,)).fetchone()


def live_assignment(conn: sqlite3.Connection, order_id: str) -> sqlite3.Row | None:
    """The active or completed assignment for an order, if any (at most one exists)."""
    return conn.execute("SELECT * FROM assignments WHERE order_id = ? "
                        "AND status IN ('active', 'completed')", (order_id,)).fetchone()


def list_assignments(conn: sqlite3.Connection, status: str | None) -> list[sqlite3.Row]:
    if status is None:
        return conn.execute("SELECT * FROM assignments ORDER BY id").fetchall()
    return conn.execute("SELECT * FROM assignments WHERE status = ? ORDER BY id",
                        (status,)).fetchall()


def set_status(conn: sqlite3.Connection, assignment_id: int, status: str) -> sqlite3.Row:
    conn.execute("UPDATE assignments SET status = ?, updated_at = ? WHERE id = ?",
                 (status, now(), assignment_id))
    return get_assignment_by_id(conn, assignment_id)
