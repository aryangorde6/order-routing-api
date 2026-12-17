"""Two requests at once must never book the same truck twice."""
import sqlite3
import threading

import pytest

from app import db, service
from app.models import Order
from tests.factories import make_driver, make_order, make_truck


def seeded_db(path):
    conn = db.connect(path)
    db.init_db(conn)
    # One truck, two drivers: two orders can't both be served.
    db.seed_if_empty(conn, [make_driver(driver_id="D1"), make_driver(driver_id="D2")],
                     [make_truck("mini", truck_id="T-ONLY")])
    conn.close()


@pytest.mark.parametrize("attempt", range(5))
def test_two_threads_want_the_same_truck_exactly_one_gets_it(tmp_path, attempt):
    path = tmp_path / "race.db"
    seeded_db(path)
    orders = [make_order(order_id="A"), make_order(order_id="B")]
    start = threading.Barrier(2)
    results = {}

    def route(order: Order):
        conn = db.connect(path)  # each "request" has its own connection, like the API
        try:
            start.wait()  # release both threads at the same moment
            results[order.order_id] = service.route_one(conn, order)
        finally:
            conn.close()

    threads = [threading.Thread(target=route, args=(order,)) for order in orders]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    statuses = sorted(status for status, _ in results.values())
    assert statuses == [200, 201]  # one routed, one unroutable
    loser = next(body for status, body in results.values() if status == 200)
    assert loser["status"] == "unroutable"

    conn = db.connect(path)
    active = conn.execute("SELECT COUNT(*) FROM assignments "
                          "WHERE truck_id = 'T-ONLY' AND status = 'active'").fetchone()[0]
    conn.close()
    assert active == 1


def test_unique_index_refuses_a_second_active_job_for_one_truck(tmp_path):
    # The safety net under the lock: even a direct insert can't double-book.
    path = tmp_path / "net.db"
    seeded_db(path)
    conn = db.connect(path)
    db.insert_assignment(conn, "A", "hash-a", "D1", "T-ONLY", 1.0, "{}", "{}")
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_assignment(conn, "B", "hash-b", "D2", "T-ONLY", 1.0, "{}", "{}")
    conn.close()
