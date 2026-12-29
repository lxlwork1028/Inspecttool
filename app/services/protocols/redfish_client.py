"""Redfish REST client supporting auto-discovery, Basic/Session auth, and collection expansion."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.services.protocols.base import CommandResult, redact_secrets, target_mgmt_ip

_MAX_WILDCARD_FANOUT = 24


class RedfishNotFound(RuntimeError):
    """Resource is not implemented by this BMC/firmware (HTTP 404/405/501)."""


def _find_link(obj: dict[str, Any], segment: str) -> str:
    """Find a child @odata.id link on a Redfish resource matching segment name variants."""
    if not isinstance(obj, dict):
        return ""
    seg = segment.lower()
    variants = {seg, seg + "s", seg.rstrip("s"), seg + "es"}
    for key, val in obj.items():
        if key.lower() in variants and isinstance(val, dict) and val.get("@odata.id"):
            return str(val["@odata.id"])
    links = obj.get("Links") if isinstance(obj.get("Links"), dict) else {}
    for key, val in links.items():
        if key.lower() in variants and isinstance(val, dict) and val.get("@odata.id"):
            return str(val["@odata.id"])
    return ""


class RedfishClient:
    def __init__(
        self,
        host: str,
        port: int = 443,
        username: str = "",
        password: str = "",
        verify_ssl: bool = False,
        timeout: int = 20,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.base_url = f"https://{host}:{port}"
        self._client: httpx.Client | None = None
        self._session_uri: str | None = None
        self._auth_header: dict[str, str] = {}
        self._ids: dict[str, str] = {}

    def __enter__(self) -> "RedfishClient":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def connect(self) -> None:
        self._client = httpx.Client(
            base_url=self.base_url,
            verify=self.verify_ssl,
            timeout=self.timeout,
            follow_redirects=True,
        )
        # Validate connectivity & auth using Basic first; fall back to SessionService
        auth = (self.username, self.password) if self.username else None
        resp = self._client.get("/redfish/v1/Systems", auth=auth)
        if resp.status_code == 401 and self.username:
            sess_resp = self._client.post(
                "/redfish/v1/SessionService/Sessions",
                json={"UserName": self.username, "Password": self.password},
            )
            if sess_resp.status_code in (200, 201):
                token = sess_resp.headers.get("X-Auth-Token")
                loc = sess_resp.headers.get("Location")
                if token:
                    self._auth_header = {"X-Auth-Token": token}
                    self._session_uri = loc
                else:
                    raise RuntimeError("Redfish 会话认证成功但未返回 X-Auth-Token")
            else:
                raise RuntimeError(f"Redfish 认证失败 (HTTP {sess_resp.status_code})")
        elif resp.status_code >= 400 and resp.status_code != 404:
            raise RuntimeError(f"Redfish 连接失败 (HTTP {resp.status_code})")
        else:
            if auth:
                self._client.auth = auth
        self._discover_ids()

    def close(self) -> None:
        if self._client is not None:
            if self._session_uri and self._auth_header:
                try:
                    self._client.delete(self._session_uri, headers=self._auth_header, timeout=5)
                except Exception:
                    pass
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def get_json(self, path: str) -> dict[str, Any]:
        if not self._client:
            raise RuntimeError("Redfish 客户端未连接")
        uri = path if path.startswith("/") else f"/{path}"
        resp = self._client.get(uri, headers=self._auth_header)
        if resp.status_code in (404, 405, 501):
            raise RedfishNotFound(f"GET {uri} 返回 HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise RuntimeError(f"GET {uri} 返回 HTTP {resp.status_code}")
        data = resp.json()
        return data if isinstance(data, dict) else {"value": data}

    def _smart_get(self, uri: str, depth: int = 0) -> tuple[dict[str, Any], str]:
        """GET uri; on 404 rediscover the real path from the parent resource links (e.g. Storage -> Storages)."""
        try:
            return self.get_json(uri), uri
        except RedfishNotFound:
            # Log service named differently (Log1 / Sel / IEL / Lclog ...): enumerate all log services instead
            if "/LogServices/" in uri and uri.rstrip("/").lower().endswith("/entries") and "*" not in uri:
                base = uri.split("/LogServices/", 1)[0] + "/LogServices/*/Entries"
                return self._wildcard_get(base), base
            if depth >= 2 or uri.rstrip("/").count("/") <= 3:
                raise
            parent, seg = uri.rstrip("/").rsplit("/", 1)
            parent_obj, parent_uri = self._smart_get(parent, depth + 1)
            link = _find_link(parent_obj, seg)
            if link and link.rstrip("/") != uri.rstrip("/"):
                return self.get_json(link), link
            raise

    def _wildcard_get(self, uri: str) -> dict[str, Any]:
        """Expand '*' path segments by enumerating collection Members, e.g. /LogServices/*/Entries."""
        prefix, rest = uri.split("*", 1)
        col, _ = self._smart_get(prefix.rstrip("/"))
        results: list[Any] = []
        for m in (col.get("Members") or [])[:_MAX_WILDCARD_FANOUT]:
            oid = str(m.get("@odata.id") or "") if isinstance(m, dict) else ""
            if not oid:
                continue
            sub = oid.rstrip("/") + rest
            try:
                if "*" in rest:
                    results.append({"@odata.id": sub, "Result": self._wildcard_get(sub)})
                else:
                    data, real = self._smart_get(sub)
                    if isinstance(data, dict) and isinstance(data.get("Members"), list) and len(data["Members"]) > 200:
                        data = {**data, "Members": data["Members"][:200], "Members@InspectTool.Trimmed": len(data["Members"])}
                    results.append({"@odata.id": real, **data} if isinstance(data, dict) else {"@odata.id": real, "value": data})
            except RedfishNotFound:
                continue
            except Exception as exc:
                results.append({"@odata.id": sub, "_error": str(exc)})
        if not results:
            raise RedfishNotFound(f"GET {uri} 未匹配到任何资源")
        return {"@odata.id": uri, "MembersCount": len(results), "ExpandedMembers": results}

    def _discover_ids(self) -> None:
        mapping = {
            "system_id": "/redfish/v1/Systems",
            "chassis_id": "/redfish/v1/Chassis",
            "manager_id": "/redfish/v1/Managers",
        }
        for key, endpoint in mapping.items():
            try:
                col = self.get_json(endpoint)
                members = col.get("Members", [])
                if members and isinstance(members[0], dict):
                    oid = str(members[0].get("@odata.id", ""))
                    if oid:
                        self._ids[key] = oid.rstrip("/").split("/")[-1]
            except Exception:
                continue
        # Provide common sensible defaults if discovery didn't resolve
        self._ids.setdefault("system_id", "1")
        self._ids.setdefault("chassis_id", "1")
        self._ids.setdefault("manager_id", "1")

    def resolve_path(self, template: str) -> str:
        clean = template.strip()
        for prefix in ("GET ", "get "):
            if clean.startswith(prefix):
                clean = clean[len(prefix):].strip()
        for key, val in self._ids.items():
            clean = clean.replace("{" + key + "}", val)
        return clean

    def fetch_with_optional_expand(self, path_template: str, expand_members: bool = False, max_members: int = 32) -> Any:
        uri = self.resolve_path(path_template)
        if "*" in uri:
            data = self._wildcard_get(uri)
        else:
            data, uri = self._smart_get(uri)
        if expand_members and isinstance(data.get("Members"), list) and data["Members"]:
            items: list[Any] = []
            for m in data["Members"][:max_members]:
                oid = m.get("@odata.id") if isinstance(m, dict) else None
                if oid:
                    try:
                        items.append(self.get_json(oid))
                    except Exception as exc:
                        items.append({"@odata.id": oid, "_error": str(exc)})
            return {"@odata.id": uri, "MembersCount": len(data["Members"]), "ExpandedMembers": items}
        # Trim very long inline Members (e.g. SEL with thousands of entries) to keep logs readable
        if isinstance(data.get("Members"), list) and len(data["Members"]) > max(max_members, 200):
            total = len(data["Members"])
            data = {**data, "Members": data["Members"][: max(max_members, 200)], "Members@InspectTool.Trimmed": total}
        return data

    def run_command(self, cmd: dict[str, Any], redact_list: list[str]) -> CommandResult:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command", ""))
        try:
            data = self.fetch_with_optional_expand(
                raw_cmd,
                expand_members=bool(cmd.get("expand_members", False)),
                max_members=int(cmd.get("max_members", 32)),
            )
            text = json.dumps(data, ensure_ascii=False, indent=2)
            text = redact_secrets(text, redact_list)
            return CommandResult(
                command_id=str(cmd.get("id", raw_cmd)),
                name=str(cmd.get("name", raw_cmd)),
                category=str(cmd.get("category", "general")),
                command=raw_cmd,
                protocol="redfish",
                ok=True,
                output=text,
                duration_ms=int((time.monotonic() - t0) * 1000),
                structured=data,
            )
        except Exception as exc:
            not_found = isinstance(exc, RedfishNotFound)
            return CommandResult(
                command_id=str(cmd.get("id", raw_cmd)),
                name=str(cmd.get("name", raw_cmd)),
                category=str(cmd.get("category", "general")),
                command=raw_cmd,
                protocol="redfish",
                ok=False,
                error=("该设备/固件未提供此 Redfish 资源（已尝试自动发现）：" if not_found else "") + redact_secrets(str(exc), redact_list),
                duration_ms=int((time.monotonic() - t0) * 1000),
                unsupported=not_found,
            )

    def collect_asset(self) -> dict[str, Any]:
        """Collect standardized hardware asset summary from Redfish."""
        sys_uri = f"/redfish/v1/Systems/{self._ids['system_id']}"
        ch_uri = f"/redfish/v1/Chassis/{self._ids['chassis_id']}"
        mgr_uri = f"/redfish/v1/Managers/{self._ids['manager_id']}"

        system = self.get_json(sys_uri)
        chassis: dict[str, Any] = {}
        manager: dict[str, Any] = {}
        try:
            chassis = self.get_json(ch_uri)
        except Exception:
            pass
        try:
            manager = self.get_json(mgr_uri)
        except Exception:
            pass

        proc_summary = system.get("ProcessorSummary", {}) if isinstance(system.get("ProcessorSummary"), dict) else {}
        mem_summary = system.get("MemorySummary", {}) if isinstance(system.get("MemorySummary"), dict) else {}
        status = system.get("Status", {}) if isinstance(system.get("Status"), dict) else {}

        # Count drives via Storage collection
        disk_count = 0
        total_disk_gb = 0.0
        storage_notes: list[str] = []
        try:
            st_col = self.get_json(f"{sys_uri}/Storage")
            for m in (st_col.get("Members") or [])[:8]:
                oid = m.get("@odata.id")
                if not oid:
                    continue
                st = self.get_json(oid)
                drives = st.get("Drives") or []
                for drv_ref in drives[:32]:
                    d_oid = drv_ref.get("@odata.id") if isinstance(drv_ref, dict) else None
                    if not d_oid:
                        continue
                    try:
                        d = self.get_json(d_oid)
                        disk_count += 1
                        cap_bytes = d.get("CapacityBytes")
                        if isinstance(cap_bytes, (int, float)) and cap_bytes > 0:
                            total_disk_gb += cap_bytes / (1024 ** 3)
                    except Exception:
                        disk_count += 1
        except Exception:
            pass

        if disk_count:
            if total_disk_gb >= 1024:
                storage_notes.append(f"{disk_count} 块硬盘，约 {total_disk_gb / 1024:.2f} TB")
            elif total_disk_gb > 0:
                storage_notes.append(f"{disk_count} 块硬盘，约 {total_disk_gb:.1f} GB")
            else:
                storage_notes.append(f"{disk_count} 块硬盘")

        # NICs count
        nic_summary = ""
        try:
            eth_col = self.get_json(f"{sys_uri}/EthernetInterfaces")
            cnt = len(eth_col.get("Members") or [])
            if cnt:
                nic_summary = f"{cnt} 个网口"
        except Exception:
            pass

        cpu_count = proc_summary.get("Count")
        cpu_model = proc_summary.get("Model", "")
        cpu_text = f"{cpu_count}x {cpu_model}".strip() if cpu_count and cpu_model else (str(cpu_model) or (f"{cpu_count} 颗" if cpu_count else ""))
        mem_gb = mem_summary.get("TotalSystemMemoryGiB")
        mem_text = f"{mem_gb} GiB" if mem_gb is not None else ""

        return {
            "vendor": str(system.get("Manufacturer") or chassis.get("Manufacturer") or "").strip(),
            "model": str(system.get("Model") or chassis.get("Model") or "").strip(),
            "serial_number": str(system.get("SerialNumber") or chassis.get("SerialNumber") or "").strip(),
            "bios_version": str(system.get("BiosVersion") or "").strip(),
            "bmc_version": str(manager.get("FirmwareVersion") or "").strip(),
            "os_or_firmware": str(system.get("SKU") or "").strip(),
            "cpu_summary": cpu_text,
            "cpu_count": int(cpu_count) if isinstance(cpu_count, (int, float)) else None,
            "memory_gb": float(mem_gb) if isinstance(mem_gb, (int, float)) else None,
            "memory_summary": mem_text,
            "disk_count": disk_count or None,
            "disk_summary": "；".join(storage_notes),
            "nic_summary": nic_summary,
            "power_state": str(system.get("PowerState") or "").strip(),
            "health_status": str(status.get("HealthRollup") or status.get("Health") or "").strip(),
            "hostname": str(system.get("HostName") or "").strip(),
            "source_protocol": "redfish",
            "raw_fields": {
                "system_uri": sys_uri,
                "part_number": system.get("PartNumber", ""),
                "uuid": system.get("UUID", ""),
                "asset_tag": system.get("AssetTag") or chassis.get("AssetTag") or "",
                "indicator_led": system.get("IndicatorLED", ""),
            },
        }


def open_redfish(device: dict[str, Any], timeout: int = 20) -> RedfishClient:
    host = target_mgmt_ip(device, "redfish")
    return RedfishClient(
        host=host,
        port=int(device.get("redfish_port") or 443),
        username=str(device.get("redfish_user") or ""),
        password=str(device.get("redfish_password") or ""),
        verify_ssl=bool(device.get("verify_ssl", False)),
        timeout=timeout,
    )
