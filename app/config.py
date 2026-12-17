"""Every fixed number the service uses, in one place."""
from pathlib import Path

# Routing rules (from the brief)
MAX_HOURS_PER_DAY = 9.0          # rule 7: daily driving limit
AVERAGE_SPEED_KMH = 40.0         # rule 7: trip time = distance / 40 km/h ...
HANDLING_HOURS = 0.5             # rule 7: ... + 0.5 h handling
MAX_PICKUP_DISTANCE_KM = 100.0   # rule 8: pickup must be this close to the depot
HMV_GVW_THRESHOLD_KG = 7500.0    # rule 5: trucks heavier than this need an HMV licence

# Haversine distance (from the data dictionary)
EARTH_RADIUS_KM = 6371.0

DEPOTS = {
    "DEL": (28.6139, 77.2090),
    "BOM": (19.0760, 72.8777),
    "BLR": (12.9716, 77.5946),
    "HYD": (17.3850, 78.4867),
}

# Files
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_DB_PATH = DATA_DIR / "state.db"

# API limits
BATCH_MAX_ORDERS = 200
