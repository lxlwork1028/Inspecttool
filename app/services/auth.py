"""Local user management, RBAC permissions, and cookie/token session authentication."""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any

from fastapi import HTTPException, Request

from app import config
from app.logging_setup import get_logger
from app.services import security, storage

_LOG = get_logger("auth")
_LOCK = threading.RLock()

SESSION_COOKIE = "inspecttool_session"
SESSION_TTL_SEC = 24 * 3600
_MAX_SESSIONS = 500
_LOGIN_FAIL_WINDOW = 60.0
_LOGIN_MAX_FAILS = 8

_SESSIONS: dict[str, dict[str, Any]] = {}
_LOGIN_FAILS: dict[str, list[float]] = {}

PERM_KEYS = (
    "can_inspect",
    "can_delete",
    "can_manage_devices",
    "can_manage_reports",
    "can_manage_tools",
    "can_manage_settings",
    "can_manage_users",
)

ROLE_DEFAULTS: dict[str, dict[str, bool]] = {
    "admin": {k: True for k in PERM_KEYS},
    "operator": {
        "can_inspect": True,
        "can_delete": False,
        "can_manage_devices": True,
        "can_manage_reports": True,
        "can_manage_tools": False,
        "can_manage_settings": False,
        "can_manage_users": False,
    },
    "viewer": {k: False for k in PERM_KEYS},
}


def _default_admin_record() -> dict[str, Any]:
    now = storage.now_iso()
    return {
        "username": "admin",
        "display_name": "系统管理员",
        "role": "admin",
        "password_hash": "",
        "must_change_password": True,
        "enabled": True,
        "allowed_customers": ["*"],
        **ROLE_DEFAULTS["admin"],
        "created_at": now,
        "updated_at": now,
    }


def _normalize_user(raw: dict[str, Any]) -> dict[str, Any]:
    role = str(raw.get("role") or "viewer")
    if role not in ROLE_DEFAULTS:
        role = "viewer"
    defaults = ROLE_DEFAULTS[role]
    allowed = raw.get("allowed_customers")
    if not isinstance(allowed, list):
        allowed = ["*"] if role == "admin" else []
    cleaned_allowed = [str(c).strip() for c in allowed if str(c).strip()]
    if role == "admin":
        cleaned_allowed = ["*"]
    user = {
        "username": str(raw.get("username") or "").strip(),
        "display_name": str(raw.get("display_name") or raw.get("username") or "").strip(),
        "role": role,
        "password_hash": str(raw.get("password_hash") or ""),
        "must_change_password": bool(raw.get("must_change_password", False)),
        "enabled": bool(raw.get("enabled", True)),
        "allowed_customers": cleaned_allowed,
        "created_at": str(raw.get("created_at") or storage.now_iso()),
        "updated_at": str(raw.get("updated_at") or storage.now_iso()),
    }
    for k in PERM_KEYS:
        user[k] = True if role == "admin" else bool(raw.get(k, defaults[k]))
    return user


def _load_users_unsafe() -> list[dict[str, Any]]:
    config.ensure_base_dirs()
    raw = storage.read_json(config.USERS_FILE, None)
    users: list[dict[str, Any]] = []
    if isinstance(raw, dict) and isinstance(raw.get("users"), list):
        users = [_normalize_user(u) for u in raw["users"] if isinstance(u, dict) and u.get("username")]
    elif isinstance(raw, list):
        users = [_normalize_user(u) for u in raw if isinstance(u, dict) and u.get("username")]

    if not any(u["username"] == "admin" for u in users):
        users.insert(0, _default_admin_record())
        _save_users_unsafe(users)
    return users


def _save_users_unsafe(users: list[dict[str, Any]]) -> None:
    payload = {
        "schema_version": "1.0",
        "updated_at": storage.now_iso(),
        "users": users,
    }
    storage.write_json_atomic(config.USERS_FILE, payload, backup=True)


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in user.items() if k != "password_hash"}


def ensure_users_initialized() -> None:
    with _LOCK:
        _load_users_unsafe()


def setup_required() -> bool:
    with _LOCK:
        users = _load_users_unsafe()
        admin = next((u for u in users if u["username"] == "admin"), None)
        return admin is None or not bool(admin.get("password_hash"))


def _validate_password_policy(password: str) -> None:
    if len(password or "") < 6:
        raise ValueError("密码长度至少为 6 位")
    if len(password) > 128:
        raise ValueError("密码长度不能超过 128 位")


def _validate_username(username: str) -> str:
    uname = (username or "").strip()
    if not uname:
        raise ValueError("用户名不能为空")
    if len(uname) < 2 or len(uname) > 40:
        raise ValueError("用户名长度需在 2-40 个字符之间")
    if not all(ch.isalnum() or ch in "._-" for ch in uname):
        raise ValueError("用户名仅允许字母、数字及 ._ -")
    return uname


def setup_admin_password(new_password: str) -> dict[str, Any]:
    _validate_password_policy(new_password)
    with _LOCK:
        users = _load_users_unsafe()
        admin = next((u for u in users if u["username"] == "admin"), None)
        if admin is None:
            admin = _default_admin_record()
            users.insert(0, admin)
        if admin.get("password_hash"):
            raise ValueError("管理员密码已初始化，请直接登录")
        admin["password_hash"] = security.hash_password(new_password)
        admin["must_change_password"] = False
        admin["enabled"] = True
        admin["updated_at"] = storage.now_iso()
        _save_users_unsafe(users)
        _LOG.info("Initial admin password configured")
        return public_user(admin)


def _check_rate_limit(key: str) -> None:
    now = time.monotonic()
    fails = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_FAIL_WINDOW]
    _LOGIN_FAILS[key] = fails
    if len(fails) >= _LOGIN_MAX_FAILS:
        raise HTTPException(status_code=429, detail="登录失败次数过多，请 1 分钟后再试")


def _record_login_fail(key: str) -> None:
    now = time.monotonic()
    fails = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_FAIL_WINDOW]
    fails.append(now)
    _LOGIN_FAILS[key] = fails


def _clear_login_fail(key: str) -> None:
    _LOGIN_FAILS.pop(key, None)


def authenticate(username: str, password: str, client_ip: str = "") -> dict[str, Any]:
    uname = (username or "").strip()
    rl_key = f"{client_ip}:{uname.lower()}"
    with _LOCK:
        _check_rate_limit(rl_key)
        users = _load_users_unsafe()
        user = next((u for u in users if u["username"].lower() == uname.lower()), None)
        if not user or not user.get("enabled") or not user.get("password_hash"):
            _record_login_fail(rl_key)
            raise ValueError("用户名或密码错误")
        if not security.verify_password(password, user["password_hash"]):
            _record_login_fail(rl_key)
            raise ValueError("用户名或密码错误")
        _clear_login_fail(rl_key)
        return public_user(user)


def create_session(username: str) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _LOCK:
        # Prune expired sessions and cap total
        expired = [k for k, v in _SESSIONS.items() if v["expires_at"] <= now]
        for k in expired:
            _SESSIONS.pop(k, None)
        if len(_SESSIONS) >= _MAX_SESSIONS:
            oldest = sorted(_SESSIONS.items(), key=lambda kv: kv[1]["created_at"])[: len(_SESSIONS) - _MAX_SESSIONS + 1]
            for k, _ in oldest:
                _SESSIONS.pop(k, None)
        _SESSIONS[token] = {
            "username": username,
            "created_at": now,
            "expires_at": now + SESSION_TTL_SEC,
        }
    return token


def revoke_session(token: str) -> None:
    if not token:
        return
    with _LOCK:
        _SESSIONS.pop(token, None)


def revoke_user_sessions(username: str) -> None:
    with _LOCK:
        for tok in [k for k, v in _SESSIONS.items() if v.get("username") == username]:
            _SESSIONS.pop(tok, None)


def reset_sessions() -> None:
    """Clear in-memory sessions and rate limit state (useful for tests)."""
    with _LOCK:
        _SESSIONS.clear()
        _LOGIN_FAILS.clear()


def _get_token_from_request(request: Request) -> str:
    tok = request.cookies.get(SESSION_COOKIE) or ""
    if tok:
        return tok.strip()
    auth_hdr = request.headers.get("Authorization") or ""
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return ""


def get_current_user_optional(request: Request) -> dict[str, Any] | None:
    token = _get_token_from_request(request)
    if not token:
        return None
    now = time.time()
    with _LOCK:
        sess = _SESSIONS.get(token)
        if not sess:
            return None
        if sess["expires_at"] <= now:
            _SESSIONS.pop(token, None)
            return None
        sess["expires_at"] = now + SESSION_TTL_SEC
        users = _load_users_unsafe()
        user = next((u for u in users if u["username"] == sess["username"]), None)
        if not user or not user.get("enabled"):
            _SESSIONS.pop(token, None)
            return None
        return public_user(user)


def require_user(request: Request) -> dict[str, Any]:
    if setup_required():
        raise HTTPException(status_code=403, detail="系统尚未初始化管理员密码，请先完成首次设置")
    user = get_current_user_optional(request)
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_perm(request: Request, perm: str) -> dict[str, Any]:
    user = require_user(request)
    if user.get("role") == "admin":
        return user
    if not user.get(perm):
        raise HTTPException(status_code=403, detail="当前账号无此操作权限")
    return user


def can_access_customer(user: dict[str, Any], customer_name: str) -> bool:
    if user.get("role") == "admin":
        return True
    allowed = user.get("allowed_customers") or []
    return "*" in allowed or customer_name in allowed


def require_customer_access(request: Request, customer_name: str) -> dict[str, Any]:
    user = require_user(request)
    if not can_access_customer(user, customer_name):
        raise HTTPException(status_code=403, detail=f"当前账号无权访问客户「{customer_name}」的数据")
    return user


def filter_customers_for_user(user: dict[str, Any], customers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if user.get("role") == "admin":
        return customers
    allowed = user.get("allowed_customers") or []
    if "*" in allowed:
        return customers
    allowed_set = set(allowed)
    return [c for c in customers if c.get("name") in allowed_set]


# ---------- CRUD ----------

def list_users() -> list[dict[str, Any]]:
    with _LOCK:
        return [public_user(u) for u in _load_users_unsafe()]


def create_user(payload: dict[str, Any]) -> dict[str, Any]:
    uname = _validate_username(payload.get("username", ""))
    password = str(payload.get("password") or "")
    _validate_password_policy(password)
    role = str(payload.get("role") or "viewer")
    if role not in ROLE_DEFAULTS:
        raise ValueError(f"不支持的角色：{role}")
    defaults = ROLE_DEFAULTS[role]
    now = storage.now_iso()
    with _LOCK:
        users = _load_users_unsafe()
        if any(u["username"].lower() == uname.lower() for u in users):
            raise ValueError(f"用户名「{uname}」已存在")
        record = _normalize_user({
            "username": uname,
            "display_name": str(payload.get("display_name") or uname).strip(),
            "role": role,
            "password_hash": security.hash_password(password),
            "must_change_password": bool(payload.get("must_change_password", False)),
            "enabled": bool(payload.get("enabled", True)),
            "allowed_customers": payload.get("allowed_customers") if payload.get("allowed_customers") is not None else (["*"] if role == "admin" else []),
            **{k: payload.get(k, defaults[k]) for k in PERM_KEYS},
            "created_at": now,
            "updated_at": now,
        })
        users.append(record)
        _save_users_unsafe(users)
        _LOG.info("Created user %s (role=%s)", uname, role)
        return public_user(record)


def update_user(username: str, updates: dict[str, Any]) -> dict[str, Any]:
    uname = (username or "").strip()
    with _LOCK:
        users = _load_users_unsafe()
        target = next((u for u in users if u["username"] == uname), None)
        if not target:
            raise FileNotFoundError(f"用户「{uname}」不存在")
        if uname == "admin":
            if updates.get("enabled") is False:
                raise ValueError("不能禁用内置管理员 admin")
            if updates.get("role") and updates["role"] != "admin":
                raise ValueError("不能降低内置管理员 admin 的角色")
        if "display_name" in updates and updates["display_name"] is not None:
            target["display_name"] = str(updates["display_name"]).strip() or uname
        if "role" in updates and updates["role"] is not None:
            if updates["role"] not in ROLE_DEFAULTS:
                raise ValueError(f"不支持的角色：{updates['role']}")
            target["role"] = updates["role"]
        if "enabled" in updates and updates["enabled"] is not None:
            target["enabled"] = bool(updates["enabled"])
        if "allowed_customers" in updates and updates["allowed_customers"] is not None:
            target["allowed_customers"] = [str(x).strip() for x in updates["allowed_customers"] if str(x).strip()]
        for k in PERM_KEYS:
            if k in updates and updates[k] is not None:
                target[k] = bool(updates[k])
        target["updated_at"] = storage.now_iso()
        idx = users.index(target)
        users[idx] = _normalize_user(target)
        _save_users_unsafe(users)
        if not users[idx]["enabled"]:
            revoke_user_sessions(uname)
        return public_user(users[idx])


def reset_user_password(username: str, new_password: str, must_change: bool = False) -> dict[str, Any]:
    _validate_password_policy(new_password)
    uname = (username or "").strip()
    with _LOCK:
        users = _load_users_unsafe()
        target = next((u for u in users if u["username"] == uname), None)
        if not target:
            raise FileNotFoundError(f"用户「{uname}」不存在")
        target["password_hash"] = security.hash_password(new_password)
        target["must_change_password"] = bool(must_change)
        target["updated_at"] = storage.now_iso()
        _save_users_unsafe(users)
        revoke_user_sessions(uname)
        return public_user(target)


def change_own_password(username: str, old_password: str, new_password: str) -> dict[str, Any]:
    _validate_password_policy(new_password)
    with _LOCK:
        users = _load_users_unsafe()
        target = next((u for u in users if u["username"] == username), None)
        if not target:
            raise FileNotFoundError("用户不存在")
        if not security.verify_password(old_password, target["password_hash"]):
            raise ValueError("当前密码不正确")
        target["password_hash"] = security.hash_password(new_password)
        target["must_change_password"] = False
        target["updated_at"] = storage.now_iso()
        _save_users_unsafe(users)
        return public_user(target)


def verify_admin_password(password: str) -> bool:
    """Verify password against built-in admin account (used for high-risk confirmations)."""
    if not password:
        return False
    with _LOCK:
        users = _load_users_unsafe()
        admin = next((u for u in users if u["username"] == "admin"), None)
        if not admin or not admin.get("password_hash"):
            return False
        return security.verify_password(password, admin["password_hash"])


def delete_user(username: str) -> None:
    uname = (username or "").strip()
    if uname == "admin":
        raise ValueError("不能删除内置管理员 admin")
    with _LOCK:
        users = _load_users_unsafe()
        remaining = [u for u in users if u["username"] != uname]
        if len(remaining) == len(users):
            raise FileNotFoundError(f"用户「{uname}」不存在")
        _save_users_unsafe(remaining)
        revoke_user_sessions(uname)
        _LOG.info("Deleted user %s", uname)
