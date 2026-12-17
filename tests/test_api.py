"""API tests against the real sample fleet (fresh database per test)."""
import pytest

from tests.factories import order_data, sample_order


def available_ids(client, kind: str) -> set[str]:
    key = "driver_id" if kind == "drivers" else "truck_id"
    return {item[key] for item in client.get(f"/{kind}?available=true").json()}


# ---------------------------------------------------------------------------
# Basics
# ---------------------------------------------------------------------------

def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_drivers_and_trucks_available_filter(client):
    assert len(client.get("/drivers").json()) == 30
    drivers = available_ids(client, "drivers")
    assert "D001" not in drivers and "D002" not in drivers  # off duty
    assert len(drivers) == 28
    trucks = available_ids(client, "trucks")
    assert "T004" not in trucks and "T011" not in trucks  # maintenance
    assert len(trucks) == 30


def test_unknown_path_uses_the_error_shape(client):
    response = client.get("/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# ---------------------------------------------------------------------------
# Routing one order
# ---------------------------------------------------------------------------

def test_route_returns_201_with_driver_truck_distance_hours_and_reason(client):
    response = client.post("/orders/route", json=sample_order("O0002"))
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "active" and body["replayed"] is False
    assert body["driver"]["driver_id"] == "D022"
    assert body["truck"]["truck_id"] == "T013"
    assert set(body["distance_km"]) == {"depot_to_pickup", "pickup_to_drop", "total"}
    assert body["estimated_hours"] == 2.7
    assert body["driver_hours_after_trip"] == 4.2
    assert "highest-rated" in body["reason"]
    # The pair is now busy.
    assert "D022" not in available_ids(client, "drivers")
    assert "T013" not in available_ids(client, "trucks")


def test_identical_retry_returns_the_same_assignment_and_reserves_nothing(client):
    first = client.post("/orders/route", json=sample_order("O0002")).json()
    drivers_before = available_ids(client, "drivers")
    retry = client.post("/orders/route", json=sample_order("O0002"))
    assert retry.status_code == 200
    body = retry.json()
    assert body["replayed"] is True
    assert body["driver"] == first["driver"] and body["truck"] == first["truck"]
    assert body["created_at"] == first["created_at"]
    assert available_ids(client, "drivers") == drivers_before
    assert len(client.get("/assignments").json()) == 1


def test_retry_with_a_different_body_is_a_409(client):
    client.post("/orders/route", json=sample_order("O0002"))
    changed = {**sample_order("O0002"), "weight_kg": 100}
    response = client.post("/orders/route", json=changed)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "order_id_conflict"
    assert len(client.get("/assignments").json()) == 1


@pytest.mark.parametrize("order_id, expected", [
    ("O0020", "No truck in the fleet can hold 39.7 m³ (largest is 38 m³)."),
    ("O0026", "No truck in the fleet can carry 9,000 kg (largest is 7,000 kg)."),
    ("O0027", "No hazmat-certified driver at BOM."),
    ("O0029", "The trip alone takes 31.9 h from HYD (1,255 km), over the 9 h daily limit."),
])
def test_sample_orders_that_cannot_be_routed(client, order_id, expected):
    response = client.post("/orders/route", json=sample_order(order_id))
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "unroutable"
    assert expected in body["blocked_by"]["reasons"]
    assert body["blocked_by"]["rules"]  # per-rule counts are there too
    # Not stored: nothing to fetch, nothing reserved.
    assert client.get(f"/assignments/{order_id}").status_code == 404


def test_sample_order_with_zero_weight_is_a_422(client):
    response = client.post("/orders/route", json=sample_order("O0028"))
    assert response.status_code == 422
    fields = {d["field"] for d in response.json()["error"]["details"]}
    assert fields == {"weight_kg", "volume_m3"}


# ---------------------------------------------------------------------------
# Bad input
# ---------------------------------------------------------------------------

def missing_weight():
    data = order_data()
    del data["weight_kg"]
    return data


@pytest.mark.parametrize("body, field, message", [
    (order_data(weight_kg=0), "weight_kg", "greater than 0"),
    (missing_weight(), "weight_kg", "Field required"),
    (order_data(priority="urgent"), "priority", "'express' or 'standard'"),
    (order_data(pickup_lat=95), "pickup_lat", "less than or equal to 90"),
    (order_data(drop_lon=-200), "drop_lon", "greater than or equal to -180"),
    (order_data(hazmat="maybe"), "hazmat", "valid boolean"),
    (order_data(hazmat=1), "hazmat", "valid boolean"),
    (order_data(weight=5), "weight", "Extra inputs are not permitted"),
])
def test_bad_input_returns_422_with_a_field_message(client, body, field, message):
    response = client.post("/orders/route", json=body)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    matching = [d for d in error["details"] if d["field"] == field]
    assert matching and message in matching[0]["message"]


def test_malformed_json_is_a_422_not_a_500(client):
    response = client.post("/orders/route", content=b"{not json",
                           headers={"content-type": "application/json"})
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["field"] == "body"


# ---------------------------------------------------------------------------
# Cancel and complete
# ---------------------------------------------------------------------------

def test_cancel_frees_the_driver_and_the_truck(client):
    client.post("/orders/route", json=sample_order("O0002"))
    response = client.delete("/assignments/O0002")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert "D022" in available_ids(client, "drivers")
    assert "T013" in available_ids(client, "trucks")
    # Cancelling again is harmless.
    assert client.delete("/assignments/O0002").status_code == 200
    # A cancelled order may be routed again as a new attempt.
    again = client.post("/orders/route", json=sample_order("O0002"))
    assert again.status_code == 201
    assert len(client.get("/assignments").json()) == 2
    assert len(client.get("/assignments?status=active").json()) == 1


def test_complete_frees_both_and_adds_the_trip_hours(client):
    routed = client.post("/orders/route", json=sample_order("O0002")).json()
    response = client.post("/assignments/O0002/complete")
    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert "D022" in available_ids(client, "drivers")
    assert "T013" in available_ids(client, "trucks")
    d022 = next(d for d in client.get("/drivers").json() if d["driver_id"] == "D022")
    assert d022["hours_driven_today"] == pytest.approx(1.5 + routed["estimated_hours"], abs=0.01)


def test_cancelling_a_completed_order_is_a_409(client):
    client.post("/orders/route", json=sample_order("O0002"))
    client.post("/assignments/O0002/complete")
    response = client.delete("/assignments/O0002")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_completed"


def test_completing_twice_or_after_cancel_is_a_409(client):
    client.post("/orders/route", json=sample_order("O0002"))
    client.post("/assignments/O0002/complete")
    assert client.post("/assignments/O0002/complete").status_code == 409

    client.post("/orders/route", json=sample_order("O0004"))
    client.delete("/assignments/O0004")
    assert client.post("/assignments/O0004/complete").status_code == 409


def test_routing_a_completed_order_again_is_a_409(client):
    client.post("/orders/route", json=sample_order("O0002"))
    client.post("/assignments/O0002/complete")
    response = client.post("/orders/route", json=sample_order("O0002"))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "order_completed"


def test_unknown_order_is_a_404_everywhere(client):
    assert client.get("/assignments/NOPE").status_code == 404
    assert client.delete("/assignments/NOPE").status_code == 404
    assert client.post("/assignments/NOPE/complete").status_code == 404


def test_assignment_status_filter(client):
    client.post("/orders/route", json=sample_order("O0002"))
    client.post("/orders/route", json=sample_order("O0004"))
    client.post("/assignments/O0004/complete")
    assert [a["order_id"] for a in client.get("/assignments?status=active").json()] == ["O0002"]
    assert [a["order_id"] for a in client.get("/assignments?status=completed").json()] == ["O0004"]
    assert client.get("/assignments?status=cancelled").json() == []
    assert client.get("/assignments?status=bogus").status_code == 422
    assert client.get("/assignments/O0004").json()["status"] == "completed"


def test_data_issues_lists_the_awkward_rows(client):
    body = client.get("/data-issues").json()
    problems = " | ".join(f"{i['id']}: {i['problem']}" for i in body["issues"])
    assert "O0028: Invalid order" in problems
    assert "O0001: order_id O0001 appears again with different contents" in problems
    assert "Arabian Sea" in problems
    assert "No on-duty hazmat-certified driver at BOM" in problems
