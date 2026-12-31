"""Authentication, first-time admin setup, user management (RBAC), and help document APIs."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from app import __version__, config
from app.models import (
    AuthChangePasswordRequest,
    AuthLoginRequest,
    AuthSetupRequest,
    UserCreate,
    UserResetPassword,
    UserUpdate,
)
from app.services import auth, security

router = APIRouter(tags=["auth"])


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=auth.SESSION_COOKIE,
        value=token,
        max_age=auth.SESSION_TTL_SEC,
        httponly=True,
        samesite="lax",
        path="/",
    )


@router.get("/api/auth/status")
def auth_status(request: Request):
    need_setup = auth.setup_required()
    user = None if need_setup else auth.get_current_user_optional(request)
    return {
        "setup_required": need_setup,
        "authenticated": bool(user),
        "user": user,
        "version": __version__,
        "author": config.APP_AUTHOR,
        "copyright": config.APP_COPYRIGHT,
        "key_source": security.key_source_info(),
    }


@router.post("/api/auth/setup")
def auth_setup(payload: AuthSetupRequest, response: Response):
    try:
        user = auth.setup_admin_password(payload.password)
        token = auth.create_session(user["username"])
        _set_session_cookie(response, token)
        return {"ok": True, "user": user}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/auth/login")
def auth_login(payload: AuthLoginRequest, request: Request, response: Response):
    if auth.setup_required():
        raise HTTPException(status_code=400, detail="请先完成管理员密码初始化设置")
    client_ip = request.client.host if request.client else ""
    try:
        user = auth.authenticate(payload.username, payload.password, client_ip=client_ip)
        token = auth.create_session(user["username"])
        _set_session_cookie(response, token)
        return {"ok": True, "user": user}
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


@router.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    tok = request.cookies.get(auth.SESSION_COOKIE) or ""
    auth.revoke_session(tok)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/api/auth/me")
def auth_me(request: Request):
    return {"user": auth.require_user(request)}


@router.post("/api/auth/change-password")
def auth_change_password(payload: AuthChangePasswordRequest, request: Request):
    user = auth.require_user(request)
    try:
        updated = auth.change_own_password(user["username"], payload.old_password, payload.new_password)
        return {"ok": True, "user": updated}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------- User Management (admin / can_manage_users) ----------

@router.get("/api/users")
def list_users_api(request: Request):
    auth.require_perm(request, "can_manage_users")
    return {"users": auth.list_users()}


@router.post("/api/users")
def create_user_api(payload: UserCreate, request: Request):
    auth.require_perm(request, "can_manage_users")
    try:
        user = auth.create_user(payload.model_dump())
        return {"user": user}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/api/users/{username}")
def update_user_api(username: str, payload: UserUpdate, request: Request):
    auth.require_perm(request, "can_manage_users")
    try:
        user = auth.update_user(username, payload.model_dump(exclude_unset=True))
        return {"user": user}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/users/{username}/reset-password")
def reset_password_api(username: str, payload: UserResetPassword, request: Request):
    auth.require_perm(request, "can_manage_users")
    try:
        user = auth.reset_user_password(username, payload.new_password, must_change=payload.must_change_password)
        return {"ok": True, "user": user}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/users/{username}")
def delete_user_api(username: str, request: Request):
    actor = auth.require_perm(request, "can_manage_users")
    if username == actor.get("username"):
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    try:
        auth.delete_user(username)
        return {"ok": True}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/help")
def get_help_doc(request: Request, doc: str = "help"):
    auth.require_user(request)
    if doc == "api":
        target = config.API_REFERENCE_DOC_FILE
        fallback = "# Redfish 与存储 API 文档手册\n\n暂未找到 docs/API_REFERENCE.md 文件。"
    else:
        target = config.HELP_DOC_FILE
        fallback = "# 帮助文档\n\n暂未找到 docs/HELP.md 文件。"
    content = target.read_text(encoding="utf-8") if target.exists() else fallback
    return {
        "doc": doc,
        "content": content,
        "version": __version__,
        "author": config.APP_AUTHOR,
        "copyright": config.APP_COPYRIGHT,
    }


@router.get("/api/docs/api-reference")
def get_api_reference_doc(request: Request):
    auth.require_user(request)
    content = (
        config.API_REFERENCE_DOC_FILE.read_text(encoding="utf-8")
        if config.API_REFERENCE_DOC_FILE.exists()
        else "# Redfish 与存储 API 文档手册\n\n暂未找到 docs/API_REFERENCE.md 文件。"
    )
    return {"content": content}
