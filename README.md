# Order Routing API

A small web service that picks the best driver + truck pair for a delivery order, or explains clearly why no pair can take it.

> Draft. The sections below are written first; setup, endpoints and Part C follow once the API is built.

## Scoring rule (draft, waiting for approval)

Every valid pair (one that passes all 8 hard rules) gets a sort key. The keys are compared in order, and the first difference decides. There are no weights to tune.

**Standard orders**

1. **Wasted refrigeration (lower first).** 1 if a refrigerated truck would carry goods that don't need cooling, else 0.
2. **Truck fit (lower first).** `(capacity_kg - weight) / capacity_kg + (capacity_m3 - volume) / capacity_m3`. The tightest fit wins, so a small parcel goes in a mini, not a 20ft.
3. **Unneeded driver skills (lower first).** +1 for a hazmat-certified driver on a non-hazmat order, +1 for an HMV driver on a truck of 7,500 kg gross or less.
4. **Hours after the trip (lower first).** The driver with the most hours left takes it. This keeps drivers away from the 9-hour limit and spreads the work.
5. **Tie-break:** `truck_id`, then `driver_id`, so the result never depends on input order.

**Express orders:** the same, with **driver rating (higher first)** added just before key 3. The express order gets the best-rated driver who can drive the chosen truck.

**Why the truck comes before the driver.** Any driver can drive a light truck, so picking the truck first never shuts out a driver who could have taken a smaller one. If driver penalties and truck penalties were added into one number, an HMV driver would look "less wasted" on a heavy truck. Then a 66 kg parcel would be sent in a 20ft just to use the driver's licence.

**Why a hazmat-approved truck is not counted as waste.** Every 14ft and 20ft in this fleet is hazmat-approved, so it isn't a scarce resource. Counting it made a plain reefer score the same as a 14ft for dry goods.

## Data issues found

See `python scripts/check_data.py` for the full list. In short:

- `orders.csv`: O0001 appears twice with different contents. O0028 has weight and volume 0. O0026 (9,000 kg) is heavier than any truck. O0020 (39.7 m³) is larger than any truck. O0029 is a 1,255 km trip (31.9 h). O0027 needs a hazmat driver at BOM, and BOM has none.
- `drivers.csv`: D001 and D002 are off duty. Six drivers are at 8.5 h, so no real trip fits. Four names repeat on different IDs. BOM has no hazmat-certified driver.
- `trucks.csv`: T004 and T011 are in maintenance.
- Some Mumbai points look like they are in the sea: the drops of O0005 and O0006, and the pickups of O0002 and O0003.
