"""Paramiko SSH client supporting both exec (Linux/BMC) and interactive shell (switches/storage)."""

from __future__ import annotations

import re
import time
from typing import Any

import paramiko

from app.services.protocols.base import CommandResult, redact_secrets, target_mgmt_ip

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_PROMPT_RE = re.compile(r"(<[^>]{1,64}>|\[[^\]]{1,64}\]|[A-Za-z0-9_.@-]+[>#$])\s*$")


def _clean_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


class SSHClient:
    def __init__(
        self,
        host: str,
        port: int = 22,
        username: str = "",
        password: str = "",
        enable_password: str = "",
        timeout: int = 20,
        interactive: bool = False,
        init_commands: list[str] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.enable_password = enable_password
        self.timeout = timeout
        self.interactive = interactive
        self.init_commands = init_commands or []
        self._client: paramiko.SSHClient | None = None
        self._shell: paramiko.Channel | None = None

    def __enter__(self) -> "SSHClient":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def connect(self) -> None:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            hostname=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            timeout=self.timeout,
            banner_timeout=self.timeout,
            auth_timeout=self.timeout,
            allow_agent=False,
            look_for_keys=False,
        )
        self._client = client
        if self.interactive:
            self._shell = client.invoke_shell(term="vt100", width=220, height=60)
            self._shell.settimeout(1.0)
            self._read_until_idle(wait_max=3.0, idle_sec=0.5)
            if self.enable_password:
                self._shell_exec("enable", timeout=5)
                if "password" in self._last_chunk.lower():
                    self._shell_exec(self.enable_password, timeout=5)
            for init_cmd in self.init_commands:
                if init_cmd.strip():
                    self._shell_exec(init_cmd.strip(), timeout=6)

    def close(self) -> None:
        if self._shell is not None:
            try:
                self._shell.close()
            except Exception:
                pass
            self._shell = None
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _read_until_idle(self, wait_max: float = 20.0, idle_sec: float = 0.8) -> str:
        assert self._shell is not None
        deadline = time.monotonic() + wait_max
        last_data_at = time.monotonic()
        chunks: list[str] = []
        while time.monotonic() < deadline:
            if self._shell.recv_ready():
                data = self._shell.recv(65535).decode("utf-8", errors="replace")
                if data:
                    chunks.append(data)
                    last_data_at = time.monotonic()
                    # Auto-handle pagination prompts if paging couldn't be disabled
                    tail = data[-80:].lower()
                    if "--more--" in tail or "---- more ----" in tail or "<more>" in tail:
                        self._shell.send(" ")
                    continue
            else:
                if chunks and (time.monotonic() - last_data_at) >= idle_sec:
                    combined = _clean_ansi("".join(chunks))
                    last_line = combined.rstrip().splitlines()[-1] if combined.strip() else ""
                    if _PROMPT_RE.search(last_line) or (time.monotonic() - last_data_at) >= idle_sec * 2:
                        break
                time.sleep(0.1)
        result = _clean_ansi("".join(chunks))
        self._last_chunk = result
        return result

    def _shell_exec(self, command: str, timeout: int = 25) -> str:
        assert self._shell is not None
        # Drain stale output
        while self._shell.recv_ready():
            self._shell.recv(65535)
        self._shell.send(command + "\n")
        raw = self._read_until_idle(wait_max=float(timeout), idle_sec=0.8)
        lines = raw.splitlines()
        # Strip echoed command line and trailing prompt line
        if lines and command.strip() in lines[0]:
            lines = lines[1:]
        if lines and _PROMPT_RE.search(lines[-1].strip()):
            lines = lines[:-1]
        return "\n".join(lines).strip()

    def exec_command(self, command: str, timeout: int = 25) -> tuple[bool, str, str]:
        if not self._client:
            return False, "", "SSH 客户端未连接"
        try:
            if self.interactive and self._shell is not None:
                out = self._shell_exec(command, timeout=timeout)
                return True, out, ""
            _, stdout, stderr = self._client.exec_command(command, timeout=timeout)
            out = stdout.read().decode("utf-8", errors="replace").strip()
            err = stderr.read().decode("utf-8", errors="replace").strip()
            exit_status = stdout.channel.recv_exit_status()
            if exit_status == 0 or (out and not err):
                return True, out, err
            return False, out, err or f"SSH 命令退出码 {exit_status}"
        except Exception as exc:
            return False, "", str(exc)

    def run_command(self, cmd: dict[str, Any], redact_list: list[str]) -> CommandResult:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command", ""))
        timeout = int(cmd.get("timeout", self.timeout))
        ok, out, err = self.exec_command(raw_cmd, timeout=timeout)
        return CommandResult(
            command_id=str(cmd.get("id", raw_cmd)),
            name=str(cmd.get("name", raw_cmd)),
            category=str(cmd.get("category", "general")),
            command=raw_cmd,
            protocol="ssh",
            ok=ok,
            output=redact_secrets(out, redact_list),
            error=redact_secrets(err, redact_list),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )

    def collect_asset(self) -> dict[str, Any]:
        """Best-effort asset info collection for Linux servers via SSH."""
        ok_hn, hn, _ = self.exec_command("hostname", timeout=10)
        ok_cpu, cpu_cnt, _ = self.exec_command("nproc", timeout=10)
        ok_mem, mem_kb, _ = self.exec_command("awk '/MemTotal/{print $2}' /proc/meminfo", timeout=10)
        ok_os, os_rel, _ = self.exec_command("grep -m1 '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '\"' || uname -sr", timeout=10)
        ok_sn, sn, _ = self.exec_command("cat /sys/class/dmi/id/product_serial 2>/dev/null", timeout=10)
        ok_model, model, _ = self.exec_command("cat /sys/class/dmi/id/product_name 2>/dev/null", timeout=10)
        ok_vendor, vendor, _ = self.exec_command("cat /sys/class/dmi/id/sys_vendor 2>/dev/null", timeout=10)
        mem_gb = None
        if ok_mem and mem_kb.strip().isdigit():
            mem_gb = round(int(mem_kb.strip()) / (1024 * 1024), 1)
        cpu_count = int(cpu_cnt.strip()) if ok_cpu and cpu_cnt.strip().isdigit() else None
        if not (ok_hn or ok_cpu or ok_mem or ok_os):
            raise RuntimeError("SSH 获取基础信息失败（该设备可能是非 Linux 设备）")
        return {
            "vendor": vendor.strip() if ok_vendor else "",
            "model": model.strip() if ok_model else "",
            "serial_number": sn.strip() if ok_sn else "",
            "bios_version": "",
            "bmc_version": "",
            "os_or_firmware": os_rel.strip() if ok_os else "",
            "cpu_summary": f"{cpu_count} vCPU" if cpu_count else "",
            "cpu_count": cpu_count,
            "memory_gb": mem_gb,
            "memory_summary": f"{mem_gb} GiB" if mem_gb is not None else "",
            "disk_count": None,
            "disk_summary": "",
            "nic_summary": "",
            "power_state": "On",
            "health_status": "",
            "hostname": hn.strip() if ok_hn else "",
            "source_protocol": "ssh",
            "raw_fields": {},
        }


def open_ssh(
    device: dict[str, Any],
    timeout: int = 20,
    interactive: bool = False,
    init_commands: list[str] | None = None,
) -> SSHClient:
    return SSHClient(
        host=target_mgmt_ip(device, "ssh"),
        port=int(device.get("ssh_port") or 22),
        username=str(device.get("ssh_user") or ""),
        password=str(device.get("ssh_password") or ""),
        enable_password=str(device.get("ssh_enable_password") or ""),
        timeout=timeout,
        interactive=interactive,
        init_commands=init_commands,
    )
