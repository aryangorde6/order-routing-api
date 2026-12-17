"""HTTP layer: FastAPI routes and error handlers. The logic lives in app/service.py.

Start it with:  make run   (uvicorn app.main:app)
"""
import logging
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config, db, service
from app.data_loader import check_sample_orders, load_fleet
from app.models import Order
from app.service import ApiError, error_body, field_errors

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # quiet the test client's request log
log = logging.getLogger("app")

router = APIRouter()


def get_db(request: Request):
    """One SQLite connection per request, closed afterwards."""
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


class BatchRequest(BaseModel):
    # Items are validated one by one in the service, so one bad order doesn't
    # reject the whole batch.
    orders: list[Any] = Field(min_length=1, max_length=config.BATCH_MAX_ORDERS)


@router.get("/health")
def health(conn: sqlite3.Connection = Depends(get_db)):
    try:
        conn.execute("SELECT COUNT(*) FROM drivers").fetchone()
    except sqlite3.Error as error:
        raise ApiError(503, "database_unavailable", f"Database check failed: {error}")
    return {"status": "ok", "database": "ok"}


@router.get("/drivers")
def list_drivers(available: bool | None = None, conn: sqlite3.Connection = Depends(get_db)):
    """?available=true: on duty and not on an active assignment."""
    return service.list_drivers(conn, available)


@router.get("/trucks")
def list_trucks(available: bool | None = None, conn: sqlite3.Connection = Depends(get_db)):
    """?available=true: status 'available' and not on an active assignment."""
    return service.list_trucks(conn, available)


@router.post("/orders/route")
def route_order(order: Order, conn: sqlite3.Connection = Depends(get_db)):
    status_code, body = service.route_one(conn, order)
    return JSONResponse(status_code=status_code, content=body)


@router.post("/orders/route-batch")
def route_batch(batch: BatchRequest, conn: sqlite3.Connection = Depends(get_db)):
    return service.route_batch(conn, batch.orders)


@router.get("/assignments")
def list_assignments(status: Literal["active", "completed", "cancelled"] | None = None,
                     conn: sqlite3.Connection = Depends(get_db)):
    return [service.assignment_to_dict(row) for row in db.list_assignments(conn, status)]


@router.get("/assignments/{order_id}")
def get_assignment(order_id: str, conn: sqlite3.Connection = Depends(get_db)):
    return service.get_assignment(conn, order_id)


@router.delete("/assignments/{order_id}")
def cancel_assignment(order_id: str, conn: sqlite3.Connection = Depends(get_db)):
    return service.cancel_assignment(conn, order_id)


@router.post("/assignments/{order_id}/complete")
def complete_assignment(order_id: str, conn: sqlite3.Connection = Depends(get_db)):
    return service.complete_assignment(conn, order_id)


@router.get("/data-issues")
def data_issues(request: Request):
    """Rows skipped or flagged when the CSV files were checked at startup."""
    issues = request.app.state.data_issues
    return {"count": len(issues), "issues": issues}


# ---------------------------------------------------------------------------
# Errors: one shape everywhere, {"error": {"code", "message", "details"}}
# ---------------------------------------------------------------------------

async def handle_api_error(request: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status_code,
                        content=error_body(exc.code, exc.message, exc.details))


async def handle_validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content=error_body(
        "validation_error", "The request is invalid. See details for each field.",
        field_errors(exc.errors())))


async def handle_http_error(request: Request, exc: StarletteHTTPException):
    codes = {404: "not_found", 405: "method_not_allowed"}
    return JSONResponse(status_code=exc.status_code,
                        content=error_body(codes.get(exc.status_code, "http_error"), str(exc.detail)))


async def handle_unexpected_error(request: Request, exc: Exception):
    log.exception("Unexpected error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content=error_body(
        "internal_error", "Something went wrong on our side. Nothing was changed."))


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

def create_app(db_path: Path | str | None = None, data_dir: Path | str | None = None) -> FastAPI:
    """Build the app. Tests pass their own database file and data folder."""
    db_path = Path(db_path or os.environ.get("ROUTING_DB_PATH", config.DEFAULT_DB_PATH))
    data_dir = Path(data_dir or config.DATA_DIR)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Check the CSVs on every start, so /data-issues is always current.
        drivers, trucks, issues = load_fleet(data_dir)
        orders_file = data_dir / "orders.csv"
        if orders_file.exists():
            issues += check_sample_orders(orders_file)[1]
        app.state.data_issues = issues

        # Seed the fleet only into an empty database; otherwise keep the saved state.
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = db.connect(db_path)
        try:
            db.init_db(conn)
            if db.seed_if_empty(conn, drivers, trucks):
                log.info("Seeded %d drivers and %d trucks into %s", len(drivers), len(trucks), db_path)
            else:
                log.info("Using the existing state in %s", db_path)
        finally:
            conn.close()
        yield

    app = FastAPI(title="Order Routing API", version="1.0", lifespan=lifespan)
    app.state.db_path = db_path
    app.state.data_issues = []
    app.include_router(router)
    app.add_exception_handler(ApiError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
    return app


app = create_app()
