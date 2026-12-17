# Order Routing API

A small web service that picks the best driver + truck pair for a delivery order, or explains clearly which rules block it.
It is built with Python, FastAPI and Pydantic, and keeps its state in one SQLite file.

## How to run

Needs Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

make run      # start the API on http://127.0.0.1:8000 (docs at /docs)
make test     # run all tests
make demo     # send the 30 sample orders as one batch and print the result
make check    # check the CSV files and show each sample order on an empty fleet
make reset    # delete all assignments and reload drivers and trucks from CSV
```

Without `make`: `uvicorn app.main:app`, `pytest`, `python scripts/demo_batch.py`, `python scripts/check_data.py`, `python scripts/reset_db.py`.

`make demo` runs in-process on a temporary database, so every run starts from the CSV fleet. To send the batch to the running server instead, use `python scripts/demo_batch.py --url http://127.0.0.1:8000`.

### Project layout

| Path | What it does |
|---|---|
| `app/config.py` | Every fixed number: 9 h, 40 km/h, 0.5 h, 100 km, 7,500 kg, depot coordinates |
| `app/models.py` | Pydantic models for orders, drivers and trucks (used for the API and the CSVs) |
| `app/routing.py` | The routing core: the 8 rules, scoring, reason text, batch order. Plain Python, no web or database code |
| `app/db.py` | SQLite schema, seeding and queries |
| `app/service.py` | Retries, transactions, batch flow, cancel and complete |
| `app/main.py` | FastAPI routes and error handlers |
| `app/data_loader.py` | Loads and checks the CSV files, collects data issues |
| `scripts/` | `check_data.py`, `demo_batch.py`, `reset_db.py` |
| `tests/` | pytest tests (66) |

## Endpoints

Every error uses the same shape: `{"error": {"code": "...", "message": "...", "details": ...}}`.

### `GET /health`

```bash
curl http://127.0.0.1:8000/health
```
```json
{"status": "ok", "database": "ok"}
```

### `GET /drivers` and `GET /trucks`

`?available=true` shows only drivers who are on duty and trucks that are `available`, in both cases not on an active assignment. `?available=false` shows the rest.

```bash
curl "http://127.0.0.1:8000/drivers?available=true"
curl "http://127.0.0.1:8000/trucks?available=true"
```
```json
[{"driver_id": "D003", "name": "Sunil Sharma", "licence_class": "HMV", "hazmat_certified": true,
  "depot": "BLR", "hours_driven_today": 0.0, "on_duty": true, "rating": 4.3,
  "on_assignment": false, "available": true}, ...]
```

### `POST /orders/route`

```bash
curl -X POST http://127.0.0.1:8000/orders/route -H "content-type: application/json" -d '{
  "order_id": "O0002", "customer": "Customer 06",
  "pickup_lat": 19.0661, "pickup_lon": 72.7329, "drop_lat": 18.8044, "drop_lon": 73.3655,
  "weight_kg": 3568, "volume_m3": 15.4, "temp_controlled": false, "hazmat": false,
  "priority": "express"}'
```

**201 Created**, a new assignment:

```json
{
  "order_id": "O0002", "status": "active", "depot": "BOM",
  "driver": {"driver_id": "D022", "name": "Pradeep Naik", "licence_class": "LMV",
             "hazmat_certified": false, "rating": 4.8, "hours_before_trip": 1.5},
  "truck": {"truck_id": "T013", "type": "14ft", "capacity_kg": 4000.0, "capacity_m3": 22.0,
            "gvw_kg": 7000.0, "refrigerated": false, "hazmat_approved": true},
  "distance_km": {"depot_to_pickup": 15.3, "pickup_to_drop": 72.6, "total": 87.9},
  "estimated_hours": 2.7,
  "driver_hours_after_trip": 4.2,
  "valid_pairs": 11,
  "reason": "Express order: D022 (Pradeep Naik, rating 4.8) is the highest-rated driver who can take it. T013 (14ft, 4,000 kg / 22 m³) is the tightest fit for 3,568 kg / 15.4 m³ among 3 usable trucks at BOM. Hazmat-certified and HMV drivers were kept free for orders that need them. An LMV licence is enough for a 14ft truck. Trip 88 km, about 2.7 h; the driver will be at 4.2 h today (limit 9). Chosen from 11 valid pairs.",
  "order": {"...": "the request as received"},
  "created_at": "2026-12-17T14:41:28+00:00", "updated_at": "2026-12-17T14:41:28+00:00",
  "replayed": false
}
```

The other answers:

| Case | Status | Body |
|---|---|---|
| Same `order_id`, same body (a retry) | **200** | The stored assignment, unchanged, with `"replayed": true` |
| Same `order_id`, different body | **409** | `order_id_conflict`, with the existing assignment in `details` |
| The order was already completed | **409** | `order_completed` |
| Invalid input | **422** | `validation_error`, one entry per field |
| Valid, but no pair can take it | **200** | `"status": "unroutable"` and `blocked_by` (see below) |

Unroutable (O0027, refrigerated and hazmat, at Mumbai):

```json
{"order_id": "O0027", "status": "unroutable",
 "blocked_by": {
   "reasons": ["No hazmat-certified driver at BOM."],
   "depots_checked": ["BOM"], "pairs_checked": 64,
   "rules": [
     {"rule": "1_available", "pairs_failed": 28, "example": "Driver D002 is off duty"},
     {"rule": "3_refrigeration", "pairs_failed": 48, "example": "The order needs refrigeration; truck T009 (mini) is not refrigerated"},
     {"rule": "4_hazmat", "pairs_failed": 64, "example": "Hazmat order; truck T009 is not hazmat-approved"},
     {"rule": "5_licence", "pairs_failed": 12, "example": "Truck T014 (20ft) weighs 12,000 kg gross, over 7,500 kg, so it needs an HMV licence; driver D002 has LMV"}]}}
```

`reasons` are short order-level messages. `rules` counts, for the driver + truck pairs at the depot near the pickup, how many pairs each rule ruled out. A pair can fail several rules, so the counts can add up to more than `pairs_checked`.

Invalid input:

```json
{"error": {"code": "validation_error", "message": "The request is invalid. See details for each field.",
  "details": [{"field": "pickup_lat", "message": "Input should be less than or equal to 90"},
              {"field": "weight_kg", "message": "Input should be greater than 0"},
              {"field": "temp_controlled", "message": "Input should be a valid boolean"},
              {"field": "priority", "message": "Input should be 'express' or 'standard'"}]}}
```

### `POST /orders/route-batch`

Body: `{"orders": [ ...up to 200 orders... ]}`. The HTTP status is 200. Each item has its own `status` (`routed`, `replayed`, `unroutable`, `invalid`, `conflict`) and `http_status` (what a single call would have returned). Results come back **in input order**. `processed_order` shows the order they were actually routed in.

```bash
curl -X POST http://127.0.0.1:8000/orders/route-batch -H "content-type: application/json" \
  -d '{"orders": [{"order_id": "O0019", "customer": "Customer 10", "pickup_lat": 28.4205, "pickup_lon": 77.3175, "drop_lat": 28.0678, "drop_lon": 76.5352, "weight_kg": 6808, "volume_m3": 37.6, "temp_controlled": false, "hazmat": false, "priority": "express"},
                   {"order_id": "O0028", "customer": "Customer 11", "pickup_lat": 12.97, "pickup_lon": 77.59, "drop_lat": 12.99, "drop_lon": 77.6, "weight_kg": 0, "volume_m3": 0, "temp_controlled": false, "hazmat": false, "priority": "standard"}]}'
```
```json
{"summary": {"routed": 1, "invalid": 1},
 "processed_order": ["O0019"],
 "results": [
   {"index": 0, "order_id": "O0019", "status": "routed", "http_status": 201,
    "assignment": {"driver": {"driver_id": "D021", "...": "..."}, "truck": {"truck_id": "T006", "...": "..."}, "...": "..."}},
   {"index": 1, "order_id": "O0028", "status": "invalid", "http_status": 422,
    "error": {"code": "validation_error", "message": "This order is invalid.",
              "details": [{"field": "weight_kg", "message": "Input should be greater than 0"},
                          {"field": "volume_m3", "message": "Input should be greater than 0"}]}}]}
```

### `GET /assignments` and `GET /assignments/{order_id}`

```bash
curl "http://127.0.0.1:8000/assignments?status=active"      # or completed, cancelled; omit for all
curl http://127.0.0.1:8000/assignments/O0002                 # 404 if unknown
```

The list returns assignments in the same shape as the 201 above. `GET /assignments/{order_id}` returns the latest assignment for that order.

### `DELETE /assignments/{order_id}`

Cancels the assignment and frees the driver and the truck. Returns the cancelled assignment. 404 if unknown, 409 if already completed. Cancelling twice returns 200 again and changes nothing.

```bash
curl -X DELETE http://127.0.0.1:8000/assignments/O0019
```
```json
{"order_id": "O0019", "status": "cancelled", "...": "..."}
```

### `POST /assignments/{order_id}/complete`

Marks the order delivered. This frees the truck and the driver, and adds the trip's estimated hours to the driver's `hours_driven_today`. 404 if unknown, 409 if cancelled or already completed.

```bash
curl -X POST http://127.0.0.1:8000/assignments/O0002/complete
```
```json
{"order_id": "O0002", "status": "completed", "...": "..."}
```

### `GET /data-issues`

Rows from the CSV files that were skipped or flagged at startup, with the reason.

```json
{"count": 17, "issues": [{"file": "drivers.csv", "line": null, "id": "D001, D012", "action": "flagged",
  "problem": "Name 'Pradeep Kumar' is shared by D001, D012. The service always uses driver_id, never the name."}, ...]}
```

## Scoring rule

A pair is **valid** when it passes all 8 hard rules. If several pairs are valid, each gets a sort key. The keys are compared in order, and the first difference decides. There are no weights to tune, so the result is easy to explain.

**Standard orders**

1. **Wasted refrigeration (lower first).** 1 if a refrigerated truck would carry goods that don't need cooling, else 0. Refrigerated trucks are the scarcest kind: two per depot.
2. **Truck fit (lower first).** `(capacity_kg - weight) / capacity_kg + (capacity_m3 - volume) / capacity_m3`. This is the unused share of the truck. The tightest fit wins, so a small parcel goes in a mini, not a 20ft.
3. **Unneeded driver skills (lower first).** +1 for a hazmat-certified driver on a non-hazmat order. +1 for an HMV driver on a truck of 7,500 kg gross or less. This keeps those drivers free for orders that need them.
4. **Hours after the trip (lower first).** The driver with the most hours left takes the job. This keeps drivers away from the 9-hour limit and spreads the work.
5. **Tie-break:** `truck_id`, then `driver_id`. The same input always gives the same answer.

**Express orders** use the same keys, with **driver rating (higher first)** added just before key 3. The brief says to give express orders the best available driver. So an express order gets the best-rated driver who can drive the chosen truck. Any driver can drive a light truck, so in practice this is the best-rated free driver at the depot.

**Why the truck is chosen before the driver.** My first draft added truck and driver penalties into one number. That had a bad side effect. An HMV driver on a heavy truck counted as "not wasted", so the 20ft came out cheaper. The 66 kg hazmat parcel O0021 got Bengaluru's only 20ft. That left O0016 and O0023, which only fit a 20ft, with nothing. Choosing the truck first fixes this. It never shuts out a driver, because every driver can drive a light truck.

**Why a hazmat-approved truck is not counted as waste.** Every 14ft and 20ft in this fleet is hazmat-approved, so it isn't scarce. Counting it made a plain reefer score the same as a 14ft for dry goods.

**Known trade-off.** "Most hours left" gives short jobs to fresh drivers too. A "best fit" rule (the most-driven driver who still fits) would keep fresh drivers for long trips. I chose the safer, fairer option. It is one line to change in `routing.score`.

## Part C: real-world behaviour

**Repeated calls.** Each assignment stores a SHA-256 hash of the validated request body. A retry with the same `order_id` and the same body returns the stored assignment with `"replayed": true` and reserves nothing. The same `order_id` with a different body returns 409, because a silent overwrite would hide a caller bug. A completed order returns 409 too. The hash is taken after validation, so `500` and `500.0` count as the same body. A partial unique index allows at most one active or completed assignment per `order_id`. A cancelled order can be routed again as a new attempt.

**Two requests at once.** There are two layers.
1. The whole read → choose → insert runs in **one SQLite transaction opened with `BEGIN IMMEDIATE`**. That takes the database write lock before anything is read. A second routing request waits (up to 10 s) until the first commits, and then sees the truck as busy. Reads (GET) carry on meanwhile, thanks to WAL mode.
2. As a safety net, **partial unique indexes** allow only one `active` assignment per `truck_id` and per `driver_id`. Even if a future bug skipped the lock, the database would refuse the second booking. The API would answer 409 instead of double-booking.

A test starts two threads at the same moment, each routing a different order to the only truck. Exactly one wins, and the database never holds two active assignments for that truck.

**Batch order.** Orders are processed **most-constrained first**: the fewest valid pairs go first, then express before standard, then the heavier order, then input position. The pair counts are worked out again after every assignment, because the pair just taken may have been another order's last option. A first-come order is worse. In the sample, O0019 (express, 6.8 t) has exactly one valid pair: T006 with D021. A smaller order that comes first and has other options could take it. One trade-off: when a depot runs out of drivers, an express order with many options can lose out to a standard order with few. In the sample that happens to O0012. Putting express first would serve O0012 but lose O0016, because express O0009 would take the only 20ft. Both routed 16 of the 28 unique orders. I kept most-constrained first because it serves the orders that have the fewest alternatives. A repeated `order_id` inside one batch is a conflict for the later item. The whole batch is one transaction.

**Bad input.** The order model is strict: weight and volume must be above 0, latitude must be in −90..90 and longitude in −180..180, priority must be `express` or `standard`, the flags must be real booleans (`"yes"` and `1` are refused), there are no unknown fields and no NaN or Infinity. Any failure is a 422 with one message per field. Broken JSON is also a 422, never a 500. A catch-all handler turns any unexpected error into a 500 in the same error shape, without a stack trace.

**Data you don't trust.** At every start, the CSV files are checked with the same Pydantic models. A row that fails is skipped and logged, a repeated ID keeps the first row, and rows that load but look wrong are flagged. Everything appears on `GET /data-issues`. `orders.csv` is treated as **sample requests, not state**. The fleet comes from CSV, and orders arrive only through the API. `make check` prints the full analysis.

**Restart.** Assignments and updated driver hours are stored in `data/state.db`, so they survive a restart. The fleet is seeded from CSV **only when the database is empty**, so a restart never resets driver hours. `make reset` reseeds on purpose. A request in flight during a crash is lost. Its transaction rolls back, so the state stays consistent, and the caller's retry is safe because of the request hash. That is acceptable for this service: nothing is half-written, and nothing is lost that the caller can't retry.

## Why SQLite and not just memory

One small tool answers two of the Part C questions. It **survives a restart**, unlike a dict in memory. Its **transactions and unique constraints** stop double-booking, which a dict plus a thread lock would only do inside one process. It is in the standard library and needs no server. The limit: it is one file on one machine. See "What I'd do next".

## Data issues found

| Issue | How it is handled |
|---|---|
| `O0001` appears twice with different contents (2,704 kg refrigerated at Mumbai, and 300 kg at Delhi) | The second is a 409 conflict, in a batch or as a single call |
| `O0028` has weight 0 and volume 0 | 422 with field messages |
| `O0026` is 9,000 kg, and the largest truck carries 7,000 kg | Unroutable: "No truck in the fleet can carry 9,000 kg" |
| `O0020` is 39.7 m³, and the largest truck holds 38 m³ (its 6,100 kg would fit) | Unroutable: "No truck in the fleet can hold 39.7 m³" |
| `O0029` runs from Hyderabad to Delhi, 1,255 km or 31.9 h | Unroutable: "The trip alone takes 31.9 h", over the 9 h limit |
| `O0027` is refrigerated **and** hazmat at Mumbai. Only T016 fits, and Mumbai has no hazmat-certified driver | Unroutable: "No hazmat-certified driver at BOM" |
| `O0019` has exactly one valid pair (T006 + D021) | Most-constrained-first batch order protects it |
| `O0016` and `O0023` both fit only Bengaluru's 20ft (T022) | Only one can be routed at a time; the other names T022 as the blocker |
| `O0009` is 12.1 m³, just over the LCV's 12.0 | Needs a 14ft or bigger. The rule handles it; noted because it is easy to miss |
| D001 and D002 are off duty. T004 and T011 are in maintenance | Never chosen (rule 1) |
| D007, D008, D012, D017, D023 and D029 are at 8.5 h. The 0.5 h handling alone reaches 9 h | Never chosen for a real trip (rule 7). Flagged |
| Four names repeat on different IDs (Pradeep Kumar, Imran Yadav, Sunil Singh, Pradeep Naik) | Everything keys on `driver_id`. Flagged |
| Mumbai has no hazmat-certified driver | Hazmat orders there are unroutable with a clear reason. Flagged |
| In Bengaluru and Hyderabad, every usable HMV driver is also hazmat-certified | Heavy-truck orders there must use one. The reason text says so |
| Drops of O0005 and O0006, and pickups of O0002 and O0003, look like they are in the Arabian Sea | Flagged by a rough check (west of 72.75°E near Mumbai), but still routed, since straight-line distance can't tell |
| Delhi has one free LCV, and four Delhi orders weigh 772–1,404 kg, just over the mini's 750 kg | Handled by the rules; in a batch, some of them wait for a free truck or driver |

Driver capacity is the real bottleneck. A driver can hold one open order at a time, and Delhi has 5 usable drivers for 8 orders that could be routed. In Bengaluru only 4 drivers can make any of its 8 trips. So the 30-order demo routes 16, and 8 orders are unroutable only because every suitable driver or truck is busy. Their `blocked_by` names the resources they are waiting for.

## Assumptions

- **Each order's depot comes from its pickup point.** Orders have no depot column. Rules 6 and 8 together mean only a depot within 100 km of the pickup can serve the order. The depots are hundreds of km apart, so at most one qualifies.
- **The trip starts at the depot:** depot → pickup → drop. The return leg is not counted, as the brief's formula says.
- **All orders are for today.** Orders have no date, and `hours_driven_today` is a snapshot of today. There is no daily reset.
- **One open order per driver and per truck** (rule 1).
- **An unroutable order returns 200 and is not stored.** The request was valid and the service did its job: the answer is "not now, and here is why". It is not a client error (4xx) and not a server error (5xx). Nothing is stored, so a later retry is judged fresh against the fleet as it is then. This is a judgment call: some teams would use 409 or 422.
- **A cancelled order can be routed again** with the same `order_id`, as a new attempt.
- **Completing frees the driver as well as the truck.** The brief only says the truck. A driver who has delivered is free for the next job, and their hours go up by the estimate.
- **Hours added on completion are the estimate.** There is no actual-time input.
- **Straight-line distance ignores roads and water.** It is the brief's formula. Real road distances would be longer, and points at sea are not caught.
- **Cancelling twice is not an error**, because DELETE should be safe to retry. Completing twice is a 409, because it would add the hours twice.
- **`customer` is required**, like every other column in the data dictionary.
- **A batch holds at most 200 orders**, so one call can't hold the write lock for long.

## What I'd do next

- **Real road distances and times** from a routing service, instead of straight lines at 40 km/h.
- **A daily hours reset**, and orders with a date and pickup time windows.
- **Authentication**, plus rate limits on the batch endpoint.
- **Postgres with row locks** (`SELECT ... FOR UPDATE SKIP LOCKED`) to run several instances behind a load balancer. SQLite locks one file on one machine.
- **Metrics:** routed vs unroutable rate, which rules block most often, and lock wait time.
- **Better batch assignment:** treat the batch as a matching problem (maximum matching or a small optimiser) instead of greedy most-constrained-first.
- **Re-check the scoring weights with dispatchers.** For example, should rating beat truck fit for express orders?
