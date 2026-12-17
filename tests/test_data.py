"""CSV checks: bad rows are skipped with a reason, odd rows are flagged."""
from app import config
from app.data_loader import check_sample_orders, load_fleet, load_rows
from app.models import Driver

HEADER = "driver_id,name,licence_class,hazmat_certified,depot,hours_driven_today,on_duty,rating\n"


def test_invalid_and_repeated_rows_are_skipped_with_a_reason(tmp_path):
    path = tmp_path / "drivers.csv"
    path.write_text(HEADER
                    + "D1,Good Driver,LMV,false,DEL,0,true,4.0\n"
                    + "D2,Bad Licence,XYZ,false,DEL,0,true,4.0\n"
                    + "D3,Bad Flag,LMV,maybe,DEL,0,true,4.0\n"
                    + "D4,Bad Rating,LMV,false,DEL,0,true,9.5\n"
                    + "D1,Same Id,HMV,false,BOM,0,true,4.0\n")
    drivers, issues = load_rows(path, Driver, "driver_id")
    assert [d.driver_id for d in drivers] == ["D1"]
    assert [(i["id"], i["action"]) for i in issues] == [
        ("D2", "skipped"), ("D3", "skipped"), ("D4", "skipped"), ("D1", "skipped")]
    assert "licence_class" in issues[0]["problem"]
    assert "hazmat_certified" in issues[1]["problem"]
    assert "rating" in issues[2]["problem"]
    assert "different contents" in issues[3]["problem"]


def test_sample_fleet_loads_fully_and_flags_the_odd_drivers():
    drivers, trucks, issues = load_fleet(config.DATA_DIR)
    assert len(drivers) == 30 and len(trucks) == 32
    flagged = {i["id"] for i in issues if i["action"] == "flagged"}
    for driver_id in ("D007", "D008", "D012", "D017", "D023", "D029"):  # at 8.5 h
        assert driver_id in flagged
    assert "BOM" in flagged  # no hazmat-certified driver
    assert "D001, D012" in flagged  # same name, different IDs


def test_sample_orders_issues():
    orders, issues = check_sample_orders(config.DATA_DIR / "orders.csv")
    assert len(orders) == 29  # O0028 is invalid; both O0001 rows are kept for the demo
    by_id = {}
    for item in issues:
        by_id.setdefault(item["id"], []).append(item["problem"])
    assert "weight_kg" in by_id["O0028"][0]
    assert "appears again" in by_id["O0001"][0]
    for order_id in ("O0002", "O0003", "O0005", "O0006"):
        assert "Arabian Sea" in by_id[order_id][0]
