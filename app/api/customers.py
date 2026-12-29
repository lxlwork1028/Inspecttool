"""Customer management API."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.models import CustomerCreate, CustomerUpdate
from app.services import demo_data, storage

router = APIRouter(prefix="/api/customers", tags=["customers"])


@router.get("")
def get_customers():
    return {"customers": storage.list_customers()}


@router.post("")
def create_customer(payload: CustomerCreate):
    try:
        cust = storage.create_customer(
            name=payload.name,
            description=payload.description,
            contact=payload.contact,
            location=payload.location,
        )
        return {"customer": cust}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/{customer_name}")
def update_customer(customer_name: str, payload: CustomerUpdate):
    try:
        cust = storage.update_customer(
            customer_name,
            new_name=payload.new_name,
            description=payload.description,
            contact=payload.contact,
            location=payload.location,
        )
        return {"customer": cust}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{customer_name}")
def delete_customer(customer_name: str, delete_logs: bool = Query(False)):
    try:
        storage.delete_customer(customer_name, delete_logs=delete_logs)
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/demo/seed")
def seed_demo():
    try:
        info = demo_data.seed_demo_customer()
        return {"ok": True, **info}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
