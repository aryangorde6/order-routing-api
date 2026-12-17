"""Reset the database: delete all assignments and reload drivers and trucks from CSV.

    python scripts/reset_db.py   (or: make reset)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so "import app" works

from app import config, db  # noqa: E402
from app.data_loader import load_fleet  # noqa: E402


def main() -> None:
    drivers, trucks, _ = load_fleet(config.DATA_DIR)
    config.DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = db.connect(config.DEFAULT_DB_PATH)
    try:
        db.init_db(conn)
        db.reseed(conn, drivers, trucks)
    finally:
        conn.close()
    print(f"Reset {config.DEFAULT_DB_PATH}: {len(drivers)} drivers, {len(trucks)} trucks, "
          f"no assignments.")


if __name__ == "__main__":
    main()
