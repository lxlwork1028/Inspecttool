"""Inspection command sets API (/data/inspect/tools/) with RBAC."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from app.models import ToolCloneRequest, ToolPreset
from app.services import auth, tool_registry

router = APIRouter(prefix="/api/tools", tags=["tools"])


@router.get("")
def list_tools(
    request: Request,
    device_type: str | None = Query(None),
    vendor: str | None = Query(None),
    protocol: str | None = Query(None),
):
    auth.require_user(request)
    return {
        "tools_dir": "data/inspect/tools/",
        "tools": tool_registry.list_tools(device_type=device_type, vendor=vendor, protocol=protocol),
    }


@router.get("/redfish-catalog")
def get_redfish_catalog(request: Request):
    auth.require_user(request)
    return {
        "commands": tool_registry.get_redfish_command_catalog(),
    }


@router.get("/{tool_id}")
def get_tool(tool_id: str, request: Request):
    auth.require_user(request)
    try:
        tool = tool_registry.get_tool(tool_id)
        if not tool:
            raise HTTPException(status_code=404, detail="巡检指令集不存在")
        return {"tool": tool}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("")
def create_tool(payload: ToolPreset, request: Request):
    auth.require_perm(request, "can_manage_tools")
    try:
        if tool_registry.get_tool(payload.id):
            raise HTTPException(status_code=400, detail=f"指令集 ID「{payload.id}」已存在")
        saved = tool_registry.save_tool(payload.model_dump())
        return {"tool": saved}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/{tool_id}")
def update_tool(tool_id: str, payload: ToolPreset, request: Request):
    auth.require_perm(request, "can_manage_tools")
    try:
        data = payload.model_dump()
        data["id"] = tool_id
        saved = tool_registry.save_tool(data)
        return {"tool": saved}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{tool_id}/clone")
def clone_tool(tool_id: str, payload: ToolCloneRequest, request: Request):
    auth.require_perm(request, "can_manage_tools")
    try:
        cloned = tool_registry.clone_tool(tool_id, payload.new_id, payload.new_name)
        return {"tool": cloned}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{tool_id}")
def delete_tool(tool_id: str, request: Request):
    user = auth.require_perm(request, "can_manage_tools")
    if user.get("role") != "admin" and not user.get("can_delete"):
        raise HTTPException(status_code=403, detail="当前账号无删除权限")
    try:
        tool_registry.delete_tool(tool_id)
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/reset-presets")
def reset_presets(request: Request):
    auth.require_perm(request, "can_manage_tools")
    count = tool_registry.ensure_default_presets(overwrite=True)
    return {"ok": True, "restored_count": count}
