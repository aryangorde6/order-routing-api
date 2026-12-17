"""State lives in SQLite, so a new app on the same file sees everything."""
from fastapi.testclient import TestClient

from app.main import create_app
from tests.factories import sample_order


def test_new_app_instance_keeps_assignments_and_driver_hours(tmp_path):
    db_file = tmp_path / "state.db"

    with TestClient(create_app(db_path=db_file)) as first:
        done = first.post("/orders/route", json=sample_order("O0002")).json()
        first.post("/assignments/O0002/complete")
        active = first.post("/orders/route", json=sample_order("O0004")).json()

    # "Restart": a brand-new app object on the same database file.
    with TestClient(create_app(db_path=db_file)) as second:
        assignments = {a["order_id"]: a["status"] for a in second.get("/assignments").json()}
        assert assignments == {"O0002": "completed", "O0004": "active"}

        d022 = next(d for d in second.get("/drivers").json() if d["driver_id"] == "D022")
        assert d022["hours_driven_today"] == round(1.5 + done["estimated_hours"], 2)  # not reseeded

        busy_driver = active["driver"]["driver_id"]
        available = {d["driver_id"] for d in second.get("/drivers?available=true").json()}
        assert busy_driver not in available

        # A retry after the restart is still recognised.
        retry = second.post("/orders/route", json=sample_order("O0004"))
        assert retry.status_code == 200 and retry.json()["replayed"] is True
