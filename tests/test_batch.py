"""POST /orders/route-batch: processing order, duplicates, per-item results."""
from fastapi.testclient import TestClient

from app.main import create_app
from tests.factories import make_driver, make_truck, order_data, sample_order, sample_orders, write_fleet


def test_most_constrained_order_gets_its_only_truck(tmp_path):
    # BIG only fits the 20ft. MEDIUM fits the 20ft or the reefer_hv, and would
    # take the 20ft (no wasted cooling) if it went first. It is sent first.
    data_dir = write_fleet(tmp_path / "data",
                           drivers=[make_driver(driver_id="D1", licence_class="HMV"),
                                    make_driver(driver_id="D2", licence_class="HMV")],
                           trucks=[make_truck("20ft", truck_id="T-20FT"),
                                   make_truck("reefer_hv", truck_id="T-REEFER-HV")])
    medium = order_data(order_id="MEDIUM", weight_kg=5000, volume_m3=25)
    big = order_data(order_id="BIG", weight_kg=6800, volume_m3=37)

    with TestClient(create_app(db_path=tmp_path / "t.db", data_dir=data_dir)) as client:
        body = client.post("/orders/route-batch", json={"orders": [medium, big]}).json()

    assert body["processed_order"] == ["BIG", "MEDIUM"]
    results = {item["order_id"]: item for item in body["results"]}
    assert results["BIG"]["assignment"]["truck"]["truck_id"] == "T-20FT"
    assert results["MEDIUM"]["assignment"]["truck"]["truck_id"] == "T-REEFER-HV"
    # Results still come back in input order.
    assert [item["order_id"] for item in body["results"]] == ["MEDIUM", "BIG"]


def test_whole_sample_batch(client):
    body = client.post("/orders/route-batch", json={"orders": sample_orders()}).json()
    results = body["results"]
    assert [item["index"] for item in results] == list(range(30))
    assert body["summary"] == {"routed": 16, "unroutable": 12, "invalid": 1, "conflict": 1}

    by_index = {item["index"]: item for item in results}
    # O0019 has a single valid pair; it still gets it.
    o0019 = by_index[18]["assignment"]
    assert (o0019["truck"]["truck_id"], o0019["driver"]["driver_id"]) == ("T006", "D021")
    # O0028 is invalid, the second O0001 is a duplicate.
    assert by_index[27]["status"] == "invalid" and by_index[27]["http_status"] == 422
    assert by_index[29]["status"] == "conflict" and by_index[29]["http_status"] == 409
    assert by_index[29]["error"]["code"] == "duplicate_in_batch"
    # The database agrees: 16 active assignments, no truck or driver twice.
    active = client.get("/assignments?status=active").json()
    assert len(active) == 16
    assert len({a["truck"]["truck_id"] for a in active}) == 16
    assert len({a["driver"]["driver_id"] for a in active}) == 16


def test_duplicate_id_in_one_batch_is_reported(client):
    first = sample_order("O0002")
    second = {**first, "weight_kg": 100}
    body = client.post("/orders/route-batch", json={"orders": [first, second]}).json()
    assert body["results"][0]["status"] == "routed"
    assert body["results"][1]["status"] == "conflict"
    assert "position 0" in body["results"][1]["error"]["message"]


def test_batch_replays_an_order_routed_earlier(client):
    client.post("/orders/route", json=sample_order("O0002"))
    body = client.post("/orders/route-batch", json={"orders": [sample_order("O0002")]}).json()
    assert body["results"][0]["status"] == "replayed"
    assert len(client.get("/assignments").json()) == 1


def test_empty_or_malformed_batch_is_a_422(client):
    assert client.post("/orders/route-batch", json={"orders": []}).status_code == 422
    assert client.post("/orders/route-batch", json=[sample_order("O0002")]).status_code == 422
    body = client.post("/orders/route-batch", json={"orders": [42]}).json()
    assert body["results"][0]["status"] == "invalid"
