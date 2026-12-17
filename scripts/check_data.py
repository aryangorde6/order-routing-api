"""Check the three CSV files and show how each sample order fares on an empty fleet.

Run from the project folder:  python scripts/check_data.py   (or: make check)

It prints:
  1. every skipped or flagged row, with the reason
  2. a per-depot summary of the fleet
  3. for each sample order: how many driver + truck pairs are valid with no
     assignments yet, the pair the scoring rule would pick, or what blocks it
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so "import app" works

from app import config  # noqa: E402
from app.data_loader import check_sample_orders, load_fleet  # noqa: E402
from app.routing import route_order  # noqa: E402


def main() -> None:
    drivers, trucks, fleet_issues = load_fleet(config.DATA_DIR)
    orders, order_issues = check_sample_orders(config.DATA_DIR / "orders.csv")

    print("== Rows loaded ==")
    print(f"drivers.csv: {len(drivers)} usable")
    print(f"trucks.csv:  {len(trucks)} usable")
    print(f"orders.csv:  {len(orders)} valid order rows "
          f"({len({o.order_id for o in orders})} unique IDs)")

    print("\n== Issues ==")
    for item in fleet_issues + order_issues:
        where = f"{item['file']}" + (f" line {item['line']}" if item["line"] else "")
        print(f"[{item['action']}] {where} {item['id']}: {item['problem']}")

    print("\n== Fleet by depot ==")
    for depot in config.DEPOTS:
        here = [d for d in drivers if d.depot == depot]
        usable = [d for d in here
                  if d.on_duty and d.hours_driven_today + config.HANDLING_HOURS < config.MAX_HOURS_PER_DAY]
        print(f"{depot}: drivers {len(here)}, usable {len(usable)} "
              f"(HMV {sum(d.licence_class == 'HMV' for d in usable)}, "
              f"hazmat {sum(d.hazmat_certified for d in usable)}); "
              f"trucks available: "
              + ", ".join(f"{t.truck_id} {t.type}" for t in trucks
                          if t.depot == depot and t.status == "available"))

    print("\n== Each sample order alone, on an empty fleet ==")
    for order in orders:
        result = route_order(order, drivers, trucks)
        head = (f"{order.order_id} {order.priority:8} {order.weight_kg:>6g} kg "
                f"{order.volume_m3:>5g} m3 temp={str(order.temp_controlled)[0]} "
                f"haz={str(order.hazmat)[0]}  valid pairs: {result.valid_pair_count:>3}")
        if result.routed:
            best = result.best
            print(f"{head}  -> {best.truck.truck_id} ({best.truck.type}) + {best.driver.driver_id} "
                  f"at {best.trip.depot}, {best.trip.hours:.2f} h")
        else:
            print(f"{head}  -> UNROUTABLE: " + " ".join(result.blocked_by["reasons"]))
            rules = ", ".join(f"{r['rule']}={r['pairs_failed']}" for r in result.blocked_by["rules"])
            print(f"{'':>8}pairs checked {result.blocked_by['pairs_checked']} at "
                  f"{result.blocked_by['depots_checked']}; failures by rule: {rules}")


if __name__ == "__main__":
    main()
