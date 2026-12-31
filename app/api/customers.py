"""Customer management API with maintenance dates, full backup export, archive, and password-gated delete."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response

from app.logging_setup import safe_error_detail
from app.models import (
    CustomerArchiveRequest,
    CustomerCreate,
    CustomerDeleteRequest,
    CustomerUpdate,
)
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
            maintenance_start=payload.maintenance_start,
            maintenance_end=payload.maintenance_end,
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
            maintenance_start=payload.maintenance_start,
            maintenance_end=payload.maintenance_end,
        )
        return {"customer": cust}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{customer_name}/export-all")
def export_customer_all_data(customer_name: str, request: Request):
    user = auth.require_customer_access(request, customer_name)
    if user.get("role") != "admin" and not (user.get("can_manage_devices") or user.get("can_delete")):
        raise HTTPException(status_code=403, detail="当前账号无权导出客户全量备份")
    try:
        fname, data = storage.export_customer_archive_zip(customer_name)
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("导出客户备份失败", exc))


@router.post("/{customer_name}/archive")
def archive_customer(customer_name: str, payload: CustomerArchiveRequest, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_manage_reports")
    try:
        return storage.archive_customer_data(customer_name, days=payload.days)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{customer_name}/delete")
def delete_customer_confirmed(customer_name: str, payload: CustomerDeleteRequest, request: Request):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_delete")
    if not auth.verify_admin_password(payload.admin_password):
        raise HTTPException(status_code=403, detail="admin 管理员密码不正确，已取消删除")
    try:
        storage.delete_customer(customer_name, delete_logs=payload.delete_logs)
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{customer_name}")
def delete_customer_legacy(customer_name: str, request: Request, delete_logs: bool = True):
    """Legacy DELETE verb — still strictly enforces admin password via X-Admin-Password header."""
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_delete")
    admin_pwd = (request.headers.get("X-Admin-Password") or "").strip()
    if not admin_pwd:
        raise HTTPException(status_code=400, detail="删除客户所有资料必须验证 admin 管理员密码")
    if not auth.verify_admin_password(admin_pwd):
        raise HTTPException(status_code=403, detail="admin 管理员密码不正确，已取消删除")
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
