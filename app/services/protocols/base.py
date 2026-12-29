"""Shared result structures and helpers for protocol adapters."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CommandResult:
    command_id: str
    name: str
    category: str
    command: str
    protocol: str
    ok: bool
    output: str = ""
    error: str = ""
    duration_ms: int = 0
    structured: Any = None
    unsupported: bool = False  # Device/firmware does not provide this resource (e.g. Redfish 404) — not a failure


def redact_secrets(text: str, secrets: list[str]) -> str:
    """Mask known passwords/tokens inside command outputs or error strings."""
    result = text or ""
    for secret in secrets:
        if secret and len(secret) >= 3:
            result = result.replace(secret, "******")
    # Also redact obvious inline password flags
    result = re.sub(r"(-P\s+)(\S+)", r"\1******", result)
    return result


def target_mgmt_ip(device: dict[str, Any], protocol: str) -> str:
    """Resolve management address for any protocol, supporting BMC-only records.

    - redfish / ipmi: prefer bmc_ip, fall back to ip
    - ssh (or other): prefer ip, fall back to bmc_ip
    """
    ip = str(device.get("ip") or "").strip()
    bmc = str(device.get("bmc_ip") or "").strip()
    if protocol in {"redfish", "ipmi"}:
        return bmc or ip
    return ip or bmc
