"""Global paths and runtime configuration."""

from __future__ import annotations

import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
APP_DIR = BASE_DIR / "app"
STATIC_DIR = APP_DIR / "static"
DATA_DIR = BASE_DIR / "data"
SYSTEM_DATA_DIR = DATA_DIR / "_system"
TOOLS_DIR = DATA_DIR / "inspect" / "tools"
LOG_DIR = BASE_DIR / "log"
APP_LOG_DIR = LOG_DIR / "_app"
TEMPLATES_DIR = BASE_DIR / "templates"
DOCS_DIR = BASE_DIR / "docs"

CUSTOMERS_FILE = SYSTEM_DATA_DIR / "customers.json"
SETTINGS_FILE = SYSTEM_DATA_DIR / "settings.json"
USERS_FILE = SYSTEM_DATA_DIR / "users.json"
OFFLINE_TOOLS_FILE = SYSTEM_DATA_DIR / "offline_tools.json"
REPORT_PRESETS_FILE = SYSTEM_DATA_DIR / "report_presets.json"
MASTER_KEY_FILE = SYSTEM_DATA_DIR / ".master.key"
INSTANCE_LOCK_FILE = SYSTEM_DATA_DIR / ".instance.lock"
EXCEL_TEMPLATE_FILE = TEMPLATES_DIR / "device_import_template.xlsx"
HELP_DOC_FILE = DOCS_DIR / "HELP.md"
API_REFERENCE_DOC_FILE = DOCS_DIR / "API_REFERENCE.md"
BRAND_LOGO_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")

APP_AUTHOR = "lxlwork1028"
APP_COPYRIGHT = "© 2026 lxlwork1028. All Rights Reserved."
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8999

# Reserved Windows filenames & forbidden characters
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_INVALID_SEGMENT_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def ensure_base_dirs() -> None:
    """Create required directory layout on startup."""
    for directory in (DATA_DIR, SYSTEM_DATA_DIR, TOOLS_DIR, LOG_DIR, APP_LOG_DIR, TEMPLATES_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def sanitize_segment(name: str, field_label: str = "名称") -> str:
    """Validate and normalize a single directory/file path segment (supports Chinese)."""
    cleaned = (name or "").strip()
    if not cleaned:
        raise ValueError(f"{field_label}不能为空")
    if cleaned in {".", ".."} or ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"{field_label}不能包含路径分隔符或 '..'")
    if _INVALID_SEGMENT_RE.search(cleaned):
        raise ValueError(f'{field_label}包含非法字符（不能包含 <>:"/\\|?*）')
    cleaned = cleaned.rstrip(". ")
    if not cleaned:
        raise ValueError(f"{field_label}不能仅包含点或空格")
    if cleaned.upper() in _WIN_RESERVED or cleaned.startswith("_system"):
        raise ValueError(f"{field_label}使用了系统保留名称：{cleaned}")
    if len(cleaned) > 80:
        raise ValueError(f"{field_label}长度不能超过 80 个字符")
    return cleaned


def safe_resolve(base: Path, *parts: str) -> Path:
    """Resolve parts under base and guarantee no path traversal."""
    base_resolved = base.resolve()
    target = base_resolved.joinpath(*parts).resolve()
    if target != base_resolved and not target.is_relative_to(base_resolved):
        raise ValueError("检测到非法路径访问")
    return target


def customer_dir(customer_name: str) -> Path:
    safe_name = sanitize_segment(customer_name, "客户名称")
    if safe_name.lower() == "inspect":
        raise ValueError("客户名称不能使用保留目录名 inspect")
    return safe_resolve(DATA_DIR, safe_name)


def customer_device_file(customer_name: str) -> Path:
    return customer_dir(customer_name) / "device_list.json"


def customer_report_dir(customer_name: str, date_str: str | None = None) -> Path:
    base = customer_dir(customer_name) / "report"
    if date_str:
        safe_date = sanitize_segment(date_str, "日期")
        return safe_resolve(base, safe_date)
    return base


def customer_report_archive_dir(customer_name: str, date_str: str | None = None) -> Path:
    base = customer_report_dir(customer_name) / "archive"
    if date_str:
        safe_date = sanitize_segment(date_str, "日期")
        return safe_resolve(base, safe_date)
    return base


def customer_ignore_rules_file(customer_name: str) -> Path:
    return customer_dir(customer_name) / "ignore_rules.json"


def customer_log_dir(
    customer_name: str,
    date_str: str | None = None,
    time_str: str | None = None,
) -> Path:
    safe_name = sanitize_segment(customer_name, "客户名称")
    parts: list[str] = [safe_name]
    if date_str:
        parts.append(sanitize_segment(date_str, "日期"))
    if time_str:
        parts.append(sanitize_segment(time_str, "时间"))
    return safe_resolve(LOG_DIR, *parts)


def customer_log_archive_dir(
    customer_name: str,
    date_str: str | None = None,
    time_str: str | None = None,
) -> Path:
    safe_name = sanitize_segment(customer_name, "客户名称")
    parts: list[str] = [safe_name, "_archive"]
    if date_str:
        parts.append(sanitize_segment(date_str, "日期"))
    if time_str:
        parts.append(sanitize_segment(time_str, "时间"))
    return safe_resolve(LOG_DIR, *parts)


def get_brand_logo_path() -> Path | None:
    """Return active custom brand logo file path under data/_system/, if any."""
    for ext in BRAND_LOGO_EXTENSIONS:
        cand = SYSTEM_DATA_DIR / f"brand_logo{ext}"
        if cand.is_file():
            return cand
    return None


def remove_brand_logo() -> bool:
    removed = False
    for ext in BRAND_LOGO_EXTENSIONS:
        cand = SYSTEM_DATA_DIR / f"brand_logo{ext}"
        if cand.is_file():
            cand.unlink()
            removed = True
    return removed
