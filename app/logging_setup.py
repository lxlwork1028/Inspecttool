"""Structured rotating file + console logging setup for InspectTool."""

from __future__ import annotations

import logging
import uuid
from logging.handlers import RotatingFileHandler

from app.config import APP_LOG_DIR

_CONFIGURED = False
_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure application logging idempotently (safe under pytest and uvicorn reload)."""
    global _CONFIGURED
    root_logger = logging.getLogger("inspecttool")
    if _CONFIGURED and root_logger.handlers:
        return root_logger

    root_logger.setLevel(level)
    root_logger.propagate = False
    formatter = logging.Formatter(_LOG_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")

    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
        console = logging.StreamHandler()
        console.setLevel(level)
        console.setFormatter(formatter)
        root_logger.addHandler(console)

    try:
        APP_LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_file = APP_LOG_DIR / "inspecttool.log"
        if not any(isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
            fh = RotatingFileHandler(
                str(log_file),
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            fh.setLevel(level)
            fh.setFormatter(formatter)
            root_logger.addHandler(fh)
    except OSError:
        # Never fail startup if log directory is temporarily read-only
        pass

    _CONFIGURED = True
    return root_logger


def get_logger(name: str) -> logging.Logger:
    setup_logging()
    if name.startswith("inspecttool."):
        return logging.getLogger(name)
    return logging.getLogger(f"inspecttool.{name}")


def safe_error_detail(label: str, exc: BaseException, logger: logging.Logger | None = None) -> str:
    """Log full traceback internally and return a sanitized message with an error ID."""
    err_id = uuid.uuid4().hex[:8]
    log = logger or get_logger("api")
    log.exception("%s [err_id=%s]: %s", label, err_id, exc)
    return f"{label}（错误编号：{err_id}，详情请查看日志 log/_app/inspecttool.log）"
