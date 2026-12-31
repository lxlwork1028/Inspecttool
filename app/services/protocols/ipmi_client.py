"""Dual-backend IPMI client: external ipmitool binary OR built-in pure-Python pyghmi with enforced timeouts."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, TypeVar

from app.config import BASE_DIR
from app.logging_setup import get_logger
from app.services.protocols.base import CommandResult, redact_secrets, target_mgmt_ip

_LOG = get_logger("ipmi")
_T = TypeVar("_T")


def _run_with_timeout(fn: Callable[[], _T], timeout: float, label: str) -> _T:
    """Execute blocking pyghmi call in a daemon thread with strict timeout (L2)."""
    result: dict[str, Any] = {}
    err: dict[str, BaseException] = {}

    def _target() -> None:
        try:
            result["value"] = fn()
        except BaseException as exc:
            err["exc"] = exc

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout=max(1.0, float(timeout)))
    if t.is_alive():
        raise TimeoutError(f"{label} 超时 ({int(timeout)}s)")
    if "exc" in err:
        raise err["exc"]
    return result["value"]


def detect_ipmitool_binary(configured_path: str = "") -> str | None:
    """Locate external ipmitool executable if available (including bundled runtime dir)."""
    if configured_path and os.path.isfile(configured_path):
        return configured_path
    bundled_name = "ipmitool.exe" if sys.platform == "win32" else "ipmitool"
    bundled = BASE_DIR / "portable" / "runtime" / "ipmitool" / bundled_name
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ipmitool")
    if found:
        return found
    return None


def ipmi_backend_status(configured_path: str = "") -> dict[str, Any]:
    binary = detect_ipmitool_binary(configured_path)
    pyghmi_ok = False
    try:
        import pyghmi.ipmi.command  # noqa: F401
        pyghmi_ok = True
    except Exception:
        pyghmi_ok = False
    active = "ipmitool" if binary else ("pyghmi" if pyghmi_ok else "none")
    return {
        "active_backend": active,
        "ipmitool_path": binary or "",
        "ipmitool_available": bool(binary),
        "pyghmi_available": pyghmi_ok,
    }


def _exec_ipmitool(
    binary: str,
    host: str,
    port: int,
    username: str,
    password: str,
    command_str: str,
    timeout: int,
) -> tuple[bool, str, str]:
    tokens = shlex.split(command_str)
    args = [
        binary,
        "-I", "lanplus",
        "-H", host,
        "-p", str(port),
        "-U", username,
        "-E",  # Read password from IPMI_PASSWORD env var so it never appears in process args
        *tokens,
    ]
    env = os.environ.copy()
    env["IPMI_PASSWORD"] = password
    try:
        proc = subprocess.run(
            args,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1, int(timeout)),
            shell=False,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode == 0:
            return True, out, ""
        return False, out, err or f"ipmitool 退出码 {proc.returncode}"
    except subprocess.TimeoutExpired:
        return False, "", f"ipmitool 执行超时 ({timeout}s)"
    except Exception as exc:
        return False, "", str(exc)


def _exec_pyghmi_command_sync(ipmi_cmd: Any, command_str: str) -> tuple[bool, str, str]:
    norm = " ".join(command_str.lower().split())
    try:
        if norm.startswith("power status") or norm == "chassis power status":
            res = ipmi_cmd.get_power()
            return True, f"Chassis Power is {res.get('powerstate', 'unknown')}", ""

        if norm.startswith("mc info"):
            info = ipmi_cmd.get_bmc_version()
            if isinstance(info, dict):
                lines = [f"{k}: {v}" for k, v in info.items()]
                return True, "\n".join(lines), ""
            return True, f"BMC Version: {info}", ""

        if norm.startswith("fru"):
            lines: list[str] = []
            try:
                inv = ipmi_cmd.get_inventory()
                for name, data in inv:
                    lines.append(f"FRU Device Description : {name}")
                    if isinstance(data, dict):
                        for k, v in data.items():
                            lines.append(f"  {k:22s}: {v}")
                    lines.append("")
            except Exception as exc:
                return False, "", f"pyghmi 读取 FRU 失败: {exc}"
            return True, "\n".join(lines).strip() or "无 FRU 数据", ""

        if norm.startswith(("sdr", "sensor")):
            lines = []
            for reading in ipmi_cmd.get_sensor_data():
                name = getattr(reading, "name", "")
                value = getattr(reading, "value", "")
                units = getattr(reading, "units", "")
                states = getattr(reading, "states", [])
                health = getattr(reading, "health", 0)
                state_str = ",".join(states) if states else ("ok" if health == 0 else f"health={health}")
                val_str = f"{value} {units}".strip() if value is not None else "na"
                lines.append(f"{name:28s} | {val_str:16s} | {state_str}")
            return True, "\n".join(lines) or "无传感器数据", ""

        if norm.startswith("sel"):
            events = ipmi_cmd.get_event_log()
            lines = []
            for ev in events:
                if isinstance(ev, dict):
                    ts = ev.get("timestamp", "")
                    comp = ev.get("component", "")
                    event_txt = ev.get("event", "")
                    sev = ev.get("severity", "")
                    lines.append(f"{ts} | {sev} | {comp} | {event_txt}")
                else:
                    lines.append(str(ev))
            return True, "\n".join(lines) or "SEL 日志为空", ""

        if norm.startswith("chassis status"):
            pw = ipmi_cmd.get_power()
            hl = ipmi_cmd.get_health()
            lines = [f"System Power : {pw.get('powerstate', 'unknown')}"]
            if isinstance(hl, dict):
                lines.append(f"Health Code  : {hl.get('health', 'unknown')}")
                for b in hl.get("badreadings", []):
                    lines.append(f"Bad Reading  : {b}")
            return True, "\n".join(lines), ""

        if norm.startswith("lan print"):
            cfg = ipmi_cmd.get_net_configuration()
            lines = [f"{k}: {v}" for k, v in (cfg.items() if isinstance(cfg, dict) else [])]
            return True, "\n".join(lines) or str(cfg), ""

        return False, "", f"内置 pyghmi 暂不支持指令「{command_str}」，请安装外部 ipmitool.exe 或改用 Redfish"
    except Exception as exc:
        return False, "", str(exc)


class IPMIClient:
    def __init__(
        self,
        host: str,
        port: int = 623,
        username: str = "",
        password: str = "",
        timeout: int = 20,
        ipmitool_path: str = "",
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = max(1, int(timeout))
        self.binary = detect_ipmitool_binary(ipmitool_path)
        self.backend = "ipmitool" if self.binary else "pyghmi"
        self._pyghmi_cmd: Any = None

    def connect(self) -> None:
        if self.backend != "pyghmi":
            return
        from pyghmi.ipmi.command import Command

        def _open() -> Any:
            cmd = Command(
                bmc=self.host,
                userid=self.username,
                password=self.password,
                port=self.port,
                keepalive=False,
            )
            sess = getattr(cmd, "ipmi_session", None)
            sock = getattr(sess, "socket", None)
            if sock is not None and hasattr(sock, "settimeout"):
                try:
                    sock.settimeout(float(self.timeout))
                except OSError:
                    pass
            return cmd

        try:
            self._pyghmi_cmd = _run_with_timeout(_open, self.timeout, f"pyghmi 连接 {self.host}:{self.port}")
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._pyghmi_cmd is not None:
            cmd = self._pyghmi_cmd
            self._pyghmi_cmd = None
            try:
                sess = getattr(cmd, "ipmi_session", None)
                if sess is not None:
                    _run_with_timeout(sess.logout, 3.0, "pyghmi 注销")
            except Exception as exc:
                _LOG.debug("pyghmi logout warning for %s: %s", self.host, exc)

    def __enter__(self) -> "IPMIClient":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def exec_raw(self, command_str: str, timeout: int | None = None) -> tuple[bool, str, str]:
        eff_timeout = max(1, int(timeout if timeout is not None else self.timeout))
        if self.binary:
            return _exec_ipmitool(
                self.binary,
                self.host,
                self.port,
                self.username,
                self.password,
                command_str,
                eff_timeout,
            )
        if self._pyghmi_cmd is None:
            return False, "", "pyghmi 会话未建立"
        try:
            return _run_with_timeout(
                lambda: _exec_pyghmi_command_sync(self._pyghmi_cmd, command_str),
                eff_timeout,
                f"pyghmi 执行 {command_str}",
            )
        except TimeoutError as exc:
            return False, "", str(exc)

    def run_command(self, cmd: dict[str, Any], redact_list: list[str]) -> CommandResult:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command", ""))
        cmd_timeout = int(cmd.get("timeout") or self.timeout)
        ok, out, err = self.exec_raw(raw_cmd, timeout=cmd_timeout)
        return CommandResult(
            command_id=str(cmd.get("id", raw_cmd)),
            name=str(cmd.get("name", raw_cmd)),
            category=str(cmd.get("category", "general")),
            command=raw_cmd,
            protocol=f"ipmi({self.backend})",
            ok=ok,
            output=redact_secrets(out, redact_list),
            error=redact_secrets(err, redact_list),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )

    def collect_asset(self) -> dict[str, Any]:
        ok_fru, fru_out, _ = self.exec_raw("fru print")
        ok_mc, mc_out, _ = self.exec_raw("mc info")
        ok_pw, pw_out, _ = self.exec_raw("power status")

        fields: dict[str, str] = {}
        fru_sections: list[tuple[str, dict[str, str]]] = []
        if ok_fru:
            cur_name = "Builtin FRU"
            cur_map: dict[str, str] = {}
            for line in fru_out.splitlines():
                stripped = line.strip()
                if stripped.lower().startswith("fru device description"):
                    if cur_map:
                        fru_sections.append((cur_name, cur_map))
                    cur_name = stripped.split(":", 1)[-1].strip() or "FRU"
                    cur_map = {}
                    continue
                if ":" in line:
                    k, v = line.split(":", 1)
                    k_clean = k.strip().lower()
                    v_clean = v.strip()
                    if v_clean and k_clean not in cur_map:
                        cur_map[k_clean] = v_clean
                    if v_clean and k_clean not in fields:
                        fields[k_clean] = v_clean
            if cur_map:
                fru_sections.append((cur_name, cur_map))

        components: list[dict[str, str]] = []
        for idx, (sec_name, fm) in enumerate(fru_sections[:40], start=1):
            pn = fm.get("product part number") or fm.get("board part number") or fm.get("chassis part number") or ""
            sn_val = fm.get("product serial") or fm.get("board serial") or fm.get("chassis serial") or ""
            mfg = fm.get("product manufacturer") or fm.get("board mfg") or ""
            mod = fm.get("product name") or fm.get("board product") or ""
            if not any((pn, sn_val, mod)):
                continue
            low_sec = sec_name.lower()
            cat = "电源" if ("psu" in low_sec or "power" in low_sec) else ("风扇" if "fan" in low_sec else ("主板/机箱" if ("builtin" in low_sec or "main" in low_sec or "board" in low_sec or "chassis" in low_sec) else "其他部件"))
            components.append({
                "category": cat,
                "slot": f"FRU{idx}",
                "name": sec_name,
                "manufacturer": mfg,
                "model": mod,
                "part_number": pn,
                "serial_number": sn_val,
                "spec": fm.get("product version") or "",
                "firmware": "",
                "status": "在位",
            })

        bmc_ver = ""
        if ok_mc:
            for line in mc_out.splitlines():
                low = line.lower()
                if "firmware revision" in low or "bmc version" in low or "bmc_version" in low:
                    bmc_ver = line.split(":", 1)[-1].strip()
                    break

        power_state = ""
        if ok_pw:
            low = pw_out.lower()
            if "on" in low:
                power_state = "On"
            elif "off" in low:
                power_state = "Off"

        vendor = fields.get("product manufacturer") or fields.get("board mfg") or fields.get("manufacturer") or ""
        model = fields.get("product name") or fields.get("board product") or fields.get("model") or ""
        sn = fields.get("product serial") or fields.get("chassis serial") or fields.get("board serial") or fields.get("serial number") or ""

        if not (ok_fru or ok_mc or ok_pw):
            raise RuntimeError("IPMI 获取基础信息失败，请检查 BMC 地址、账号密码及网络连通性")

        return {
            "vendor": vendor,
            "model": model,
            "serial_number": sn,
            "bios_version": "",
            "bmc_version": bmc_ver,
            "os_or_firmware": "",
            "cpu_summary": "",
            "cpu_count": None,
            "memory_gb": None,
            "memory_summary": "",
            "disk_count": None,
            "disk_summary": "",
            "nic_summary": "",
            "power_state": power_state,
            "health_status": "",
            "hostname": "",
            "source_protocol": f"ipmi({self.backend})",
            "asset_source": "online",
            "components": components,
            "raw_fields": {"fru_fields_count": len(fields)},
        }


def open_ipmi(device: dict[str, Any], timeout: int = 20, ipmitool_path: str = "") -> IPMIClient:
    return IPMIClient(
        host=target_mgmt_ip(device, "ipmi"),
        port=int(device.get("ipmi_port") or 623),
        username=str(device.get("ipmi_user") or ""),
        password=str(device.get("ipmi_password") or ""),
        timeout=timeout,
        ipmitool_path=ipmitool_path,
    )
