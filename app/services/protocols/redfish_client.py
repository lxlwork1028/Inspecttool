"""Redfish REST client supporting auto-discovery, Basic/Session auth, IPv6, and deadline guards."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.logging_setup import get_logger
from app.services.protocols.base import CommandResult, redact_secrets, target_mgmt_ip

_LOG = get_logger("redfish")
_MAX_WILDCARD_FANOUT = 24


class RedfishNotFound(RuntimeError):
    """Resource is not implemented by this BMC/firmware (HTTP 404/405/501)."""


class RedfishAuthError(RuntimeError):
    """Authentication/authorization failed (HTTP 401/403)."""


class RedfishCancelled(RuntimeError):
    """Operation cancelled by user stop request."""


def _format_url_host(host: str) -> str:
    h = (host or "").strip()
    if ":" in h and not h.startswith("["):
        return f"[{h}]"
    return h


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
        deadline: float | None = None,
        cancel_event: Any = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.verify_ssl = verify_ssl
        self.timeout = max(1, int(timeout))
        self.deadline = deadline
        self.cancel_event = cancel_event
        self.base_url = f"https://{_format_url_host(host)}:{port}"
        self._client: httpx.Client | None = None
        self._session_uri: str | None = None
        self._auth_header: dict[str, str] = {}
        self._ids: dict[str, str] = {}

    def __enter__(self) -> "RedfishClient":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _check_deadline(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RedfishCancelled(f"已取消采集设备 {self.host}")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError(f"Redfish 设备 {self.host} 已超出单设备总超时限制")

    def _effective_timeout(self) -> float:
        if self.deadline is None:
            return float(self.timeout)
        rem = self.deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"Redfish 设备 {self.host} 已超出单设备总超时限制")
        return max(1.0, min(float(self.timeout), rem))

    def connect(self) -> None:
        client = httpx.Client(
            base_url=self.base_url,
            verify=self.verify_ssl,
            timeout=self.timeout,
            follow_redirects=True,
        )
        self._client = client
        try:
            auth = (self.username, self.password) if self.username else None
            # Try /Systems first; if 404 probe /Managers and /Chassis so 404 doesn't mask 401/403 (L18)
            resp = client.get("/redfish/v1/Systems", auth=auth, timeout=self._effective_timeout())
            if resp.status_code == 404:
                for fallback_ep in ("/redfish/v1/Managers", "/redfish/v1/Chassis"):
                    r2 = client.get(fallback_ep, auth=auth, timeout=self._effective_timeout())
                    if r2.status_code != 404:
                        resp = r2
                        break
            if resp.status_code == 401 and self.username:
                sess_resp = client.post(
                    "/redfish/v1/SessionService/Sessions",
                    json={"UserName": self.username, "Password": self.password},
                    timeout=self._effective_timeout(),
                )
                if sess_resp.status_code in (200, 201):
                    token = sess_resp.headers.get("X-Auth-Token")
                    loc = sess_resp.headers.get("Location")
                    if token:
                        self._auth_header = {"X-Auth-Token": token}
                        self._session_uri = loc
                    else:
                        raise RedfishAuthError("Redfish 会话认证成功但未返回 X-Auth-Token")
                else:
                    raise RedfishAuthError(f"Redfish 认证失败 (HTTP {sess_resp.status_code})")
            elif resp.status_code in (401, 403):
                raise RedfishAuthError(f"Redfish 认证失败 (HTTP {resp.status_code})")
            elif resp.status_code >= 400:
                raise RuntimeError(f"Redfish 连接失败 (HTTP {resp.status_code})")
            else:
                if auth:
                    client.auth = auth
            self._discover_ids()
        except Exception:
            # Always clean up httpx client & any created BMC session on connect failure (L11)
            self.close()
            raise

    def close(self) -> None:
        if self._client is not None:
            if self._session_uri and self._auth_header:
                try:
                    self._client.delete(self._session_uri, headers=self._auth_header, timeout=5)
                except Exception as exc:
                    _LOG.debug("Redfish session delete failed on %s: %s", self.host, exc)
            try:
                self._client.close()
            except Exception as exc:
                _LOG.debug("Redfish client close failed on %s: %s", self.host, exc)
            self._client = None
            self._session_uri = None
            self._auth_header = {}

    def get_json(self, path: str) -> dict[str, Any]:
        if not self._client:
            raise RuntimeError("Redfish 客户端未连接")
        self._check_deadline()
        uri = path if path.startswith("/") else f"/{path}"
        resp = self._client.get(uri, headers=self._auth_header, timeout=self._effective_timeout())
        if resp.status_code in (401, 403):
            raise RedfishAuthError(f"GET {uri} 认证失败 (HTTP {resp.status_code})")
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
            if "/LogServices/" in uri and uri.rstrip("/").lower().endswith("/entries") and "*" not in uri:
                base = uri.split("/LogServices/", 1)[0] + "/LogServices/*/Entries"
                return self._wildcard_get(base), base
            if depth >= 2 or uri.rstrip("/").count("/") <= 3:
                raise
            parent, seg = uri.rstrip("/").rsplit("/", 1)
            parent_obj, _ = self._smart_get(parent, depth + 1)
            link = _find_link(parent_obj, seg)
            if link and link.rstrip("/") != uri.rstrip("/"):
                return self.get_json(link), link
            raise

    def _wildcard_get(self, uri: str) -> dict[str, Any]:
        """Expand '*' path segments by enumerating collection Members with deadline guard (L13)."""
        prefix, rest = uri.split("*", 1)
        col, _ = self._smart_get(prefix.rstrip("/"))
        results: list[Any] = []
        for m in (col.get("Members") or [])[:_MAX_WILDCARD_FANOUT]:
            self._check_deadline()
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
            except TimeoutError:
                raise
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
            except TimeoutError:
                raise
            except Exception as exc:
                _LOG.debug("Redfish discovery %s on %s failed: %s", endpoint, self.host, exc)
                continue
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
                self._check_deadline()
                oid = m.get("@odata.id") if isinstance(m, dict) else None
                if oid:
                    try:
                        items.append(self.get_json(oid))
                    except TimeoutError:
                        raise
                    except Exception as exc:
                        items.append({"@odata.id": oid, "_error": str(exc)})
            return {"@odata.id": uri, "MembersCount": len(data["Members"]), "ExpandedMembers": items}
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
        """Collect standardized hardware asset summary and full component PN/SN inventory from Redfish."""
        sys_uri = f"/redfish/v1/Systems/{self._ids['system_id']}"
        ch_uri = f"/redfish/v1/Chassis/{self._ids['chassis_id']}"
        mgr_uri = f"/redfish/v1/Managers/{self._ids['manager_id']}"

        system = self.get_json(sys_uri)
        chassis: dict[str, Any] = {}
        manager: dict[str, Any] = {}
        try:
            chassis = self.get_json(ch_uri)
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("Chassis fetch failed on %s: %s", self.host, exc)
        try:
            manager = self.get_json(mgr_uri)
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("Manager fetch failed on %s: %s", self.host, exc)

        proc_summary = system.get("ProcessorSummary", {}) if isinstance(system.get("ProcessorSummary"), dict) else {}
        mem_summary = system.get("MemorySummary", {}) if isinstance(system.get("MemorySummary"), dict) else {}
        status = system.get("Status", {}) if isinstance(system.get("Status"), dict) else {}

        def _st_text(obj: dict[str, Any]) -> str:
            st = obj.get("Status") if isinstance(obj.get("Status"), dict) else {}
            state = str(st.get("State") or "").strip()
            health = str(st.get("Health") or st.get("HealthRollup") or "").strip()
            if state.lower() == "absent":
                return "不在位"
            if health.lower() == "ok":
                return "正常"
            if health.lower() == "warning":
                return "告警"
            if health.lower() == "critical":
                return "严重"
            return health or state or "-"

        def _is_absent(obj: dict[str, Any]) -> bool:
            st = obj.get("Status") if isinstance(obj.get("Status"), dict) else {}
            return str(st.get("State") or "").strip().lower() == "absent"

        def _add_comp(
            category: str,
            *,
            slot: str = "",
            name: str = "",
            manufacturer: str = "",
            model: str = "",
            part_number: str = "",
            serial_number: str = "",
            spec: str = "",
            firmware: str = "",
            status_txt: str = "",
        ) -> None:
            components.append({
                "category": category,
                "slot": str(slot or "").strip(),
                "name": str(name or "").strip(),
                "manufacturer": str(manufacturer or "").strip(),
                "model": str(model or "").strip(),
                "part_number": str(part_number or "").strip(),
                "serial_number": str(serial_number or "").strip(),
                "spec": str(spec or "").strip(),
                "firmware": str(firmware or "").strip(),
                "status": str(status_txt or "").strip() or "-",
            })

        components: list[dict[str, str]] = []

        mfr = str(system.get("Manufacturer") or chassis.get("Manufacturer") or "").strip()
        # Match srv_inspect_tool convention: Dell prefers SKU (Service Tag), others prefer SerialNumber
        if "dell" in mfr.lower():
            sn = str(system.get("SKU") or system.get("SerialNumber") or chassis.get("SerialNumber") or "").strip()
        else:
            sn = str(system.get("SerialNumber") or system.get("SKU") or chassis.get("SerialNumber") or "").strip()

        # 1. Chassis / System / Manager
        _add_comp(
            "主板/机箱",
            slot="System",
            name=str(system.get("Name") or "整机系统"),
            manufacturer=mfr,
            model=str(system.get("Model") or chassis.get("Model") or ""),
            part_number=str(system.get("PartNumber") or chassis.get("PartNumber") or ""),
            serial_number=sn,
            spec=f"SKU: {system.get('SKU')}" if system.get("SKU") else "",
            firmware=str(system.get("BiosVersion") or ""),
            status_txt=_st_text(system),
        )
        if chassis and (chassis.get("SerialNumber") or chassis.get("PartNumber")):
            _add_comp(
                "主板/机箱",
                slot=str(chassis.get("Id") or "Chassis"),
                name=str(chassis.get("Name") or "机箱"),
                manufacturer=str(chassis.get("Manufacturer") or mfr),
                model=str(chassis.get("Model") or ""),
                part_number=str(chassis.get("PartNumber") or ""),
                serial_number=str(chassis.get("SerialNumber") or ""),
                spec=f"资产标签: {chassis.get('AssetTag')}" if chassis.get("AssetTag") else "",
                firmware="",
                status_txt=_st_text(chassis),
            )
        if manager and (manager.get("FirmwareVersion") or manager.get("Model")):
            _add_comp(
                "主板/机箱",
                slot=str(manager.get("Id") or "BMC"),
                name=str(manager.get("Name") or "BMC/带外管理卡"),
                manufacturer=str(manager.get("Manufacturer") or mfr),
                model=str(manager.get("Model") or ""),
                part_number=str(manager.get("PartNumber") or ""),
                serial_number=str(manager.get("SerialNumber") or ""),
                spec="",
                firmware=str(manager.get("FirmwareVersion") or ""),
                status_txt=_st_text(manager),
            )

        # 2. CPUs
        cpu_count_actual = 0
        cpu_model_actual = ""
        try:
            proc_col = self.get_json(f"{sys_uri}/Processors")
            for ref in (proc_col.get("Members") or [])[:16]:
                oid = ref.get("@odata.id") if isinstance(ref, dict) else None
                if not oid:
                    continue
                self._check_deadline()
                try:
                    p = self.get_json(oid)
                except RedfishCancelled:
                    raise
                except Exception:
                    continue
                if _is_absent(p):
                    continue
                cpu_count_actual += 1
                pmodel = str(p.get("Model") or "").strip()
                if pmodel and not cpu_model_actual:
                    cpu_model_actual = pmodel
                specs = []
                if p.get("TotalCores"):
                    specs.append(f"{p['TotalCores']}C")
                if p.get("TotalThreads"):
                    specs.append(f"{p['TotalThreads']}T")
                if p.get("MaxSpeedMHz"):
                    specs.append(f"{p['MaxSpeedMHz']} MHz")
                _add_comp(
                    "CPU",
                    slot=str(p.get("Socket") or p.get("Id") or ""),
                    name=str(p.get("Name") or p.get("Id") or "CPU"),
                    manufacturer=str(p.get("Manufacturer") or ""),
                    model=pmodel,
                    part_number=str(p.get("PartNumber") or ""),
                    serial_number=str(p.get("SerialNumber") or ""),
                    spec=" / ".join(specs),
                    firmware=str((p.get("ProcessorId") or {}).get("Step") or ""),
                    status_txt=_st_text(p),
                )
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("Processors asset fetch failed on %s: %s", self.host, exc)

        # 3. Memory DIMMs
        mem_dimm_count = 0
        mem_total_mib = 0.0
        try:
            mem_col = self.get_json(f"{sys_uri}/Memory")
            for ref in (mem_col.get("Members") or [])[:64]:
                oid = ref.get("@odata.id") if isinstance(ref, dict) else None
                if not oid:
                    continue
                self._check_deadline()
                try:
                    mm = self.get_json(oid)
                except RedfishCancelled:
                    raise
                except Exception:
                    continue
                cap = mm.get("CapacityMiB")
                if _is_absent(mm) or (cap is None and not mm.get("SerialNumber") and not mm.get("PartNumber")):
                    continue
                if isinstance(cap, (int, float)) and cap <= 0 and not mm.get("SerialNumber"):
                    continue
                mem_dimm_count += 1
                if isinstance(cap, (int, float)) and cap > 0:
                    mem_total_mib += float(cap)
                specs = []
                if isinstance(cap, (int, float)) and cap > 0:
                    specs.append(f"{cap / 1024:.0f} GiB" if cap >= 1024 and cap % 1024 == 0 else f"{cap / 1024:.1f} GiB")
                if mm.get("MemoryDeviceType"):
                    specs.append(str(mm["MemoryDeviceType"]))
                if mm.get("OperatingSpeedMhz"):
                    specs.append(f"{mm['OperatingSpeedMhz']} MT/s")
                _add_comp(
                    "内存",
                    slot=str(mm.get("DeviceLocator") or mm.get("Id") or ""),
                    name=str(mm.get("Name") or mm.get("DeviceLocator") or "DIMM"),
                    manufacturer=str(mm.get("Manufacturer") or ""),
                    model=str(mm.get("MemoryType") or mm.get("BaseModuleType") or ""),
                    part_number=str(mm.get("PartNumber") or ""),
                    serial_number=str(mm.get("SerialNumber") or ""),
                    spec=" / ".join(specs),
                    firmware=str(mm.get("FirmwareRevision") or ""),
                    status_txt=_st_text(mm),
                )
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("Memory asset fetch failed on %s: %s", self.host, exc)

        # 4. Storage controllers & drives
        disk_count = 0
        total_disk_gb = 0.0
        storage_notes: list[str] = []
        try:
            st_col = self.get_json(f"{sys_uri}/Storage")
            for m in (st_col.get("Members") or [])[:8]:
                oid = m.get("@odata.id")
                if not oid:
                    continue
                self._check_deadline()
                st = self.get_json(oid)
                for ctrl in (st.get("StorageControllers") or [])[:4]:
                    if not isinstance(ctrl, dict):
                        continue
                    _add_comp(
                        "RAID/存储控制器",
                        slot=str(st.get("Id") or ctrl.get("MemberId") or ""),
                        name=str(ctrl.get("Name") or st.get("Name") or "RAID 控制器"),
                        manufacturer=str(ctrl.get("Manufacturer") or ""),
                        model=str(ctrl.get("Model") or ""),
                        part_number=str(ctrl.get("PartNumber") or ""),
                        serial_number=str(ctrl.get("SerialNumber") or ""),
                        spec=f"速率 {ctrl['SpeedGbps']} Gbps" if ctrl.get("SpeedGbps") else "",
                        firmware=str(ctrl.get("FirmwareVersion") or ""),
                        status_txt=_st_text(ctrl),
                    )
                drives = st.get("Drives") or []
                for drv_ref in drives[:64]:
                    d_oid = drv_ref.get("@odata.id") if isinstance(drv_ref, dict) else None
                    if not d_oid:
                        continue
                    self._check_deadline()
                    try:
                        d = self.get_json(d_oid)
                        if _is_absent(d):
                            continue
                        disk_count += 1
                        cap_bytes = d.get("CapacityBytes")
                        cap_str = ""
                        if isinstance(cap_bytes, (int, float)) and cap_bytes > 0:
                            gb = cap_bytes / (1024 ** 3)
                            total_disk_gb += gb
                            cap_str = f"{gb / 1024:.2f} TiB" if gb >= 1024 else f"{gb:.1f} GiB"
                        specs = [x for x in (cap_str, str(d.get("MediaType") or ""), str(d.get("Protocol") or "")) if x]
                        loc = ""
                        ploc = d.get("PhysicalLocation")
                        if isinstance(ploc, dict):
                            pinfo = ploc.get("PartLocation") or {}
                            if isinstance(pinfo, dict) and pinfo.get("ServiceLabel"):
                                loc = str(pinfo["ServiceLabel"])
                        _add_comp(
                            "硬盘",
                            slot=str(loc or d.get("Id") or ""),
                            name=str(d.get("Name") or d.get("Id") or "Drive"),
                            manufacturer=str(d.get("Manufacturer") or ""),
                            model=str(d.get("Model") or ""),
                            part_number=str(d.get("PartNumber") or ""),
                            serial_number=str(d.get("SerialNumber") or ""),
                            spec=" / ".join(specs),
                            firmware=str(d.get("Revision") or ""),
                            status_txt=_st_text(d),
                        )
                    except RedfishCancelled:
                        raise
                    except Exception:
                        disk_count += 1
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("Storage asset fetch failed on %s: %s", self.host, exc)

        if disk_count:
            if total_disk_gb >= 1024:
                storage_notes.append(f"{disk_count} 块硬盘，约 {total_disk_gb / 1024:.2f} TB")
            elif total_disk_gb > 0:
                storage_notes.append(f"{disk_count} 块硬盘，约 {total_disk_gb:.1f} GB")
            else:
                storage_notes.append(f"{disk_count} 块硬盘")

        # 5. Network Adapters & Ethernet Interfaces
        nic_summary = ""
        try:
            na_col = None
            try:
                na_col = self.get_json(f"{ch_uri}/NetworkAdapters")
            except RedfishCancelled:
                raise
            except Exception:
                na_col = None
            if na_col and na_col.get("Members"):
                for ref in (na_col.get("Members") or [])[:24]:
                    oid = ref.get("@odata.id") if isinstance(ref, dict) else None
                    if not oid:
                        continue
                    self._check_deadline()
                    try:
                        na = self.get_json(oid)
                        if _is_absent(na):
                            continue
                        ctrls = na.get("Controllers") or []
                        fw = str(ctrls[0].get("FirmwarePackageVersion") or "") if ctrls and isinstance(ctrls[0], dict) else ""
                        _add_comp(
                            "网卡/FC HBA",
                            slot=str(na.get("Id") or ""),
                            name=str(na.get("Name") or "网络适配器"),
                            manufacturer=str(na.get("Manufacturer") or ""),
                            model=str(na.get("Model") or ""),
                            part_number=str(na.get("PartNumber") or ""),
                            serial_number=str(na.get("SerialNumber") or ""),
                            spec=str(na.get("SKU") or ""),
                            firmware=fw,
                            status_txt=_st_text(na),
                        )
                    except RedfishCancelled:
                        raise
                    except Exception:
                        continue
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("NetworkAdapters fetch failed on %s: %s", self.host, exc)

        try:
            eth_col = self.get_json(f"{sys_uri}/EthernetInterfaces")
            eth_members = eth_col.get("Members") or []
            if eth_members:
                nic_summary = f"{len(eth_members)} 个网口"
                for ref in eth_members[:24]:
                    oid = ref.get("@odata.id") if isinstance(ref, dict) else None
                    if not oid:
                        continue
                    self._check_deadline()
                    try:
                        eth = self.get_json(oid)
                        if _is_absent(eth):
                            continue
                        specs = [x for x in (
                            f"MAC: {eth['MACAddress']}" if eth.get("MACAddress") else "",
                            f"{eth['SpeedMbps']} Mbps" if eth.get("SpeedMbps") else "",
                        ) if x]
                        _add_comp(
                            "网卡/FC HBA",
                            slot=str(eth.get("Id") or ""),
                            name=str(eth.get("Name") or eth.get("Id") or "网口"),
                            manufacturer="",
                            model="",
                            part_number="",
                            serial_number="",
                            spec=" / ".join(specs),
                            firmware="",
                            status_txt=_st_text(eth),
                        )
                    except RedfishCancelled:
                        raise
                    except Exception:
                        continue
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("NIC asset fetch failed on %s: %s", self.host, exc)

        # 6. PCIe Devices
        try:
            pcie_col = self.get_json(f"{sys_uri}/PCIeDevices")
            for ref in (pcie_col.get("Members") or [])[:32]:
                oid = ref.get("@odata.id") if isinstance(ref, dict) else None
                if not oid:
                    continue
                self._check_deadline()
                try:
                    pd = self.get_json(oid)
                    if _is_absent(pd):
                        continue
                    _add_comp(
                        "PCIe/加速卡",
                        slot=str(pd.get("Id") or ""),
                        name=str(pd.get("Name") or pd.get("Id") or "PCIe 设备"),
                        manufacturer=str(pd.get("Manufacturer") or ""),
                        model=str(pd.get("Model") or ""),
                        part_number=str(pd.get("PartNumber") or ""),
                        serial_number=str(pd.get("SerialNumber") or ""),
                        spec=str(pd.get("DeviceType") or pd.get("SKU") or ""),
                        firmware=str(pd.get("FirmwareVersion") or ""),
                        status_txt=_st_text(pd),
                    )
                except RedfishCancelled:
                    raise
                except Exception:
                    continue
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("PCIeDevices fetch failed on %s: %s", self.host, exc)

        # 7. Power Supplies (PSU)
        try:
            pwr = self.get_json(f"{ch_uri}/Power")
            for idx, psu in enumerate((pwr.get("PowerSupplies") or [])[:12], start=1):
                if not isinstance(psu, dict) or _is_absent(psu):
                    continue
                watts = psu.get("PowerCapacityWatts") or psu.get("LastPowerOutputWatts")
                _add_comp(
                    "电源",
                    slot=str(psu.get("MemberId") or f"PSU{idx}"),
                    name=str(psu.get("Name") or f"PSU {idx}"),
                    manufacturer=str(psu.get("Manufacturer") or ""),
                    model=str(psu.get("Model") or ""),
                    part_number=str(psu.get("PartNumber") or ""),
                    serial_number=str(psu.get("SerialNumber") or ""),
                    spec=f"{watts} W" if watts else "",
                    firmware=str(psu.get("FirmwareVersion") or ""),
                    status_txt=_st_text(psu),
                )
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("Power asset fetch failed on %s: %s", self.host, exc)

        # 8. Fans
        try:
            th = self.get_json(f"{ch_uri}/Thermal")
            for idx, fan in enumerate((th.get("Fans") or [])[:20], start=1):
                if not isinstance(fan, dict) or _is_absent(fan):
                    continue
                reading = fan.get("Reading")
                unit = str(fan.get("ReadingUnits") or "")
                _add_comp(
                    "风扇",
                    slot=str(fan.get("MemberId") or f"FAN{idx}"),
                    name=str(fan.get("Name") or fan.get("FanName") or f"FAN {idx}"),
                    manufacturer=str(fan.get("Manufacturer") or ""),
                    model=str(fan.get("Model") or ""),
                    part_number=str(fan.get("PartNumber") or ""),
                    serial_number=str(fan.get("SerialNumber") or ""),
                    spec=f"{reading} {unit}".strip() if reading is not None else "",
                    firmware="",
                    status_txt=_st_text(fan),
                )
        except RedfishCancelled:
            raise
        except Exception as exc:
            _LOG.debug("Thermal asset fetch failed on %s: %s", self.host, exc)

        cpu_count = proc_summary.get("Count") or cpu_count_actual or None
        cpu_model = str(proc_summary.get("Model") or cpu_model_actual or "").strip()
        cpu_text = f"{cpu_count}x {cpu_model}".strip() if cpu_count and cpu_model else (cpu_model or (f"{cpu_count} 颗" if cpu_count else ""))
        mem_gb = mem_summary.get("TotalSystemMemoryGiB")
        if mem_gb is None and mem_total_mib > 0:
            mem_gb = round(mem_total_mib / 1024, 1)
        mem_text = f"{mem_gb} GiB" if mem_gb is not None else ""
        if mem_dimm_count and mem_text:
            mem_text = f"{mem_text} ({mem_dimm_count} 条)"

        return {
            "vendor": mfr,
            "model": str(system.get("Model") or chassis.get("Model") or "").strip(),
            "serial_number": sn,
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
            "asset_source": "online",
            "components": components,
            "raw_fields": {
                "system_uri": sys_uri,
                "part_number": system.get("PartNumber", ""),
                "uuid": system.get("UUID", ""),
                "asset_tag": system.get("AssetTag") or chassis.get("AssetTag") or "",
                "indicator_led": system.get("IndicatorLED", ""),
            },
        }


def open_redfish(device: dict[str, Any], timeout: int = 20, deadline: float | None = None, cancel_event: Any = None) -> RedfishClient:
    host = target_mgmt_ip(device, "redfish")
    return RedfishClient(
        host=host,
        port=int(device.get("redfish_port") or 443),
        username=str(device.get("redfish_user") or ""),
        password=str(device.get("redfish_password") or ""),
        verify_ssl=bool(device.get("verify_ssl", False)),
        timeout=timeout,
        deadline=deadline,
        cancel_event=cancel_event,
    )
