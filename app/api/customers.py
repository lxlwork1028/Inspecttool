"""Customer management API with RBAC and per-customer authorization."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from app.logging_setup import safe_error_detail
from app.models import CustomerCreate, CustomerUpdate
from app.services import auth, demo_data, storage

router = APIRouter(prefix="/api/customers", tags=["customers"])


@router.get("")
def get_customers(request: Request):
    user = auth.require_user(request)
    items = storage.list_customers()
    return {"customers": auth.filter_customers_for_user(user, items)}


@router.post("")
def create_customer(payload: CustomerCreate, request: Request):
    auth.require_perm(request, "can_manage_devices")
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
def update_customer(customer_name: str, payload: CustomerUpdate, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_devices")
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
def delete_customer(customer_name: str, request: Request, delete_logs: bool = Query(False)):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_delete")
    try:
        storage.delete_customer(customer_name, delete_logs=delete_logs)
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/demo/seed")
def seed_demo(request: Request):
    auth.require_perm(request, "can_manage_devices")
    try:
        info = demo_data.seed_demo_customer()
        return {"ok": True, **info}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("生成演示客户失败", exc))
