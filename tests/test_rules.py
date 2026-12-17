"""One test per hard rule: a pair that passes and a pair that fails with the right message."""
from app import config, routing
from app.routing import Trip
from tests.factories import make_driver, make_order, make_truck


def test_haversine_delhi_to_mumbai_is_about_1150_km():
    km = routing.haversine_km(*config.DEPOTS["DEL"], *config.DEPOTS["BOM"])
    assert 1140 < km < 1160


def test_trip_hours_are_distance_over_40_plus_handling():
    trip = Trip("DEL", depot_to_pickup_km=20, pickup_to_drop_km=60)
    assert trip.total_km == 80
    assert trip.hours == 80 / 40 + 0.5


def test_rule_1_available():
    driver, truck = make_driver(), make_truck()
    assert routing.rule_1_available(driver, truck, set(), set()) is None
    assert "maintenance" in routing.rule_1_available(
        driver, make_truck(status="maintenance"), set(), set())
    assert "off duty" in routing.rule_1_available(make_driver(on_duty=False), truck, set(), set())
    assert "Truck T1 is already on an active assignment" == routing.rule_1_available(
        driver, truck, set(), {"T1"})
    assert "Driver D1 is already on an active assignment" == routing.rule_1_available(
        driver, truck, {"D1"}, set())


def test_rule_2_capacity():
    truck = make_truck("mini")  # 750 kg, 4 m3
    assert routing.rule_2_capacity(make_order(weight_kg=750, volume_m3=4), truck) is None
    assert "carries up to 750 kg" in routing.rule_2_capacity(make_order(weight_kg=751), truck)
    assert "holds up to 4 m³" in routing.rule_2_capacity(make_order(volume_m3=4.1), truck)


def test_rule_3_refrigeration():
    cold = make_order(temp_controlled=True)
    assert routing.rule_3_refrigeration(cold, make_truck("reefer")) is None
    assert routing.rule_3_refrigeration(make_order(), make_truck("mini")) is None
    assert "not refrigerated" in routing.rule_3_refrigeration(cold, make_truck("mini"))


def test_rule_4_hazmat():
    hazmat = make_order(hazmat=True)
    certified = make_driver(hazmat_certified=True)
    assert routing.rule_4_hazmat(hazmat, certified, make_truck("14ft")) is None
    assert routing.rule_4_hazmat(make_order(), make_driver(), make_truck("mini")) is None
    assert "truck T1 is not hazmat-approved" in routing.rule_4_hazmat(
        hazmat, certified, make_truck("mini"))
    assert "driver D1 is not hazmat-certified" in routing.rule_4_hazmat(
        hazmat, make_driver(), make_truck("14ft"))


def test_rule_5_licence():
    lmv, hmv = make_driver(licence_class="LMV"), make_driver(licence_class="HMV")
    assert routing.rule_5_licence(hmv, make_truck("20ft")) is None
    assert routing.rule_5_licence(lmv, make_truck("reefer")) is None  # 7,400 kg: LMV is enough
    assert routing.rule_5_licence(lmv, make_truck("mini", gvw_kg=7500)) is None  # exactly 7,500
    assert "needs an HMV licence" in routing.rule_5_licence(lmv, make_truck("20ft"))


def test_rule_6_same_depot():
    assert routing.rule_6_same_depot(make_driver(depot="DEL"), make_truck(depot="DEL")) is None
    assert "Driver D1 is at BOM; truck T1 is at DEL" == routing.rule_6_same_depot(
        make_driver(depot="BOM"), make_truck(depot="DEL"))


def test_rule_7_hours():
    short_trip = Trip("DEL", 0, 0)  # 0.5 h handling only
    assert routing.rule_7_hours(make_driver(hours_driven_today=8.5), short_trip) is None  # exactly 9
    message = routing.rule_7_hours(make_driver(hours_driven_today=8.6), short_trip)
    assert "would make 9.10 h (limit 9 h)" in message


def test_rule_8_pickup_range():
    assert routing.rule_8_pickup_range(Trip("DEL", 100, 5)) is None  # exactly 100 km
    assert "The pickup is 101 km from DEL (limit 100 km)" == routing.rule_8_pickup_range(
        Trip("DEL", 100.6, 5))


def test_check_pair_reports_every_failing_rule():
    order = make_order(weight_kg=5000, hazmat=True)
    failures = routing.check_pair(order, make_driver(depot="BOM", on_duty=False),
                                  make_truck("mini"), Trip("DEL", 150, 400),
                                  set(), set())
    names = [name for name, _ in failures]
    assert names == ["1_available", "2_capacity", "4_hazmat", "6_same_depot",
                     "7_hours", "8_pickup_range"]
