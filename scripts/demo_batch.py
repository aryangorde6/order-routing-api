"""Send all 30 sample orders to POST /orders/route-batch and print what happened.

    python scripts/demo_batch.py                              # in-process, fresh database
    python scripts/demo_batch.py --url http://127.0.0.1:8000  # against a running server

By default it starts the app in-process on a temporary database, so every run
starts from the CSV fleet and gives the same result. With --url it calls a
running server (run `make reset` first for a clean fleet).
"""
import argparse
import csv
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so "import app" works

from app import config  # noqa: E402


def csv_value(text: str):
    """Turn CSV text into the JSON type a caller would send: bool, number or string."""
    if text in ("true", "false"):
        return text == "true"
    try:
        return float(text)
    except ValueError:
        return text


def read_sample_orders() -> list[dict]:
    with open(config.DATA_DIR / "orders.csv", newline="", encoding="utf-8") as fh:
        return [{key: (value if key in ("order_id", "customer") else csv_value(value))
                 for key, value in row.items()} for row in csv.DictReader(fh)]


def describe(item: dict) -> str:
    status = item["status"]
    if status in ("routed", "replayed"):
        a = item.get("assignment", item)
        return (f"{a['truck']['truck_id']} {a['truck']['type']:<9} + {a['driver']['driver_id']} "
                f"at {a['depot']}, {a['distance_km']['total']} km, {a['estimated_hours']} h")
    if status == "unroutable":
        return " ".join(item["blocked_by"]["reasons"])
    error = item["error"]
    details = error.get("details") or []
    fields = "; ".join(f"{d['field']}: {d['message']}" for d in details if isinstance(d, dict))
    return f"{error['message']} {fields}".strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", help="base URL of a running server, e.g. http://127.0.0.1:8000")
    args = parser.parse_args()
    orders = read_sample_orders()

    if args.url:
        import httpx
        response = httpx.post(f"{args.url.rstrip('/')}/orders/route-batch",
                              json={"orders": orders}, timeout=60)
    else:
        import warnings
        warnings.filterwarnings("ignore", message="Using .httpx. with")  # harmless Starlette notice
        from fastapi.testclient import TestClient
        from app.main import create_app
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_app(db_path=Path(tmp) / "demo.db")) as client:
                response = client.post("/orders/route-batch", json={"orders": orders})

    print(f"POST /orders/route-batch with {len(orders)} orders -> HTTP {response.status_code}\n")
    body = response.json()
    if response.status_code != 200:
        print(body)
        sys.exit(1)

    for item in body["results"]:
        print(f"{item['index']:>2}  {str(item['order_id']):6}  {item['status']:<10}  {describe(item)}")
    print("\nProcessed in this order (most constrained first):")
    print("  " + " ".join(body["processed_order"]))
    print("\nSummary: " + ", ".join(f"{count} {status}" for status, count in body["summary"].items()))


if __name__ == "__main__":
    main()
