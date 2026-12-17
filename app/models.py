"""Pydantic models for orders, drivers and trucks.

The same models validate API requests and the CSV rows loaded at startup,
so "valid" means the same thing everywhere.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

Depot = Literal["DEL", "BOM", "BLR", "HYD"]


class Order(BaseModel):
    """One delivery order, as a caller sends it to POST /orders/route."""

    # extra="forbid": a typo such as "weight" instead of "weight_kg" is an error,
    #   not a silently ignored field.
    # allow_inf_nan=False: NaN or Infinity are not real weights or coordinates.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    order_id: str = Field(min_length=1, max_length=64)
    customer: str = Field(min_length=1, max_length=200)
    pickup_lat: float = Field(ge=-90, le=90)
    pickup_lon: float = Field(ge=-180, le=180)
    drop_lat: float = Field(ge=-90, le=90)
    drop_lon: float = Field(ge=-180, le=180)
    weight_kg: float = Field(gt=0)
    volume_m3: float = Field(gt=0)
    # StrictBool: only true/false. Pydantic would otherwise accept "yes" or 1.
    temp_controlled: StrictBool
    hazmat: StrictBool
    priority: Literal["express", "standard"]


class Driver(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, allow_inf_nan=False)

    driver_id: str = Field(min_length=1)
    name: str
    licence_class: Literal["LMV", "HMV"]
    hazmat_certified: StrictBool
    depot: Depot
    hours_driven_today: float = Field(ge=0, le=24)
    on_duty: StrictBool
    rating: float = Field(ge=1, le=5)


class Truck(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, allow_inf_nan=False)

    truck_id: str = Field(min_length=1)
    type: str
    capacity_kg: float = Field(gt=0)
    capacity_m3: float = Field(gt=0)
    gvw_kg: float = Field(gt=0)
    refrigerated: StrictBool
    hazmat_approved: StrictBool
    depot: Depot
    status: Literal["available", "maintenance"]
