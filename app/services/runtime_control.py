"""Runtime lifecycle hooks connecting launcher (console or system tray) with the Web API."""

from __future__ import annotations

import threading
from typing import Callable

_LOCK = threading.Lock()
_SHUTDOWN_CB: Callable[[], None] | None = None


def register_shutdown_callback(cb: Callable[[], None] | None) -> None:
    with _LOCK:
        global _SHUTDOWN_CB
        _SHUTDOWN_CB = cb


def trigger_shutdown(delay_sec: float = 0.35) -> bool:
    """Invoke the registered launcher shutdown callback shortly after returning HTTP 200.

    Returns True when a live launcher callback is registered, False in standalone/test mode.
    """
    with _LOCK:
        cb = _SHUTDOWN_CB
    if cb is None:
        return False

    def _later() -> None:
        try:
            cb()
        except Exception:
            pass

    timer = threading.Timer(max(0.05, delay_sec), _later)
    timer.daemon = True
    timer.start()
    return True
