"""Read-only Storage REST API client implementing the storage_inspect_plan.md architecture.

Supports 5 storage families with strict read-only guardrails:
- dell_unity      : Unisphere REST (443, X-EMC-REST-CLIENT: true)
- dell_powerstore : PowerStore Native REST (443, DELL-EMC-TOKEN + metrics/generate)
- dell_sc         : DSM (3033) / Unisphere for SC (443) REST (x-dell-api-version)
- hds_vsp         : PF-REST built-in GUM (443) / external CM REST (23451)
- generic         : SNIA Swordfish / DMTF Redfish Storage (443)

Security guardrails:
- Only GET plus explicit session login/logout & PowerStore metrics POST/DELETE allowlists.
- HTTP 401/403 NEVER retried to avoid locking storage accounts.
- Forced session logout on close() for all stateful arrays.
"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.logging_setup import get_logger
from app.services.protocols.base import CommandResult, redact_secrets, target_mgmt_ip

_LOG = get_logger("storage_api")


class StorageAPIAuthError(RuntimeError):
    """Authentication/authorization failed (HTTP 401/403) — never retry."""


class StorageAPIWriteBlocked(RuntimeError):
    """Non-read-only HTTP method/path blocked by safety policy."""


class StorageAPINotFound(RuntimeError):
    """Endpoint not present (HTTP 404)."""


def _format_url_host(host: str) -> str:
    h = (host or "").strip()
    if ":" in h and not h.startswith("["):
        return f"[{h}]"
    return h


def _is_ssd_drive(media: str, proto: str = "", model: str = "") -> bool:
    txt = f"{media} {proto} {model}".upper()
    if "HDD" in (media or "").upper() and "SSD" not in txt and "NVME" not in txt and "FLASH" not in txt:
        return False
    return any(k in txt for k in ("SSD", "SOLID STATE", "NVME", "FLASH", "FMD"))


def _fmt_bytes(num: Any) -> str:
    try:
        b = float(num)
    except (TypeError, ValueError):
        return "-"
    if b <= 0:
        return "-"
    for unit, div in (("TiB", 1024 ** 4), ("GiB", 1024 ** 3), ("MiB", 1024 ** 2)):
        if b >= div:
            return f"{b / div:.2f} {unit}"
    return f"{b:.0f} B"


def _fmt_gb_val(val: Any) -> str:
    try:
        gb = float(val)
    except (TypeError, ValueError):
        return "-"
    if gb <= 0:
        return "-"
    if gb >= 1024:
        return f"{gb / 1024:.2f} TiB"
    return f"{gb:.1f} GiB"


def _match_path_allowlist(path: str, patterns: tuple[str, ...]) -> bool:
    p = (urlsplit(path).path or path).lower()
    for pat in patterns:
        if "*" in pat:
            parts = pat.split("*")
            idx = 0
            ok = True
            for part in parts:
                pos = p.find(part, idx)
                if pos < 0:
                    ok = False
                    break
                idx = pos + len(part)
            if ok and p.endswith(parts[-1]):
                return True
        elif p == pat or p.rstrip("/") == pat.rstrip("/"):
            return True
    return False


_UNITY_ALLOW_POST = ("/api/types/loginSessionInfo/action/logout",)
_PS_ALLOW_POST = ("/api/rest/metrics/generate", "/api/rest/logout")
_SC_ALLOW_POST = ("/api/rest/apiconnection/login", "/api/rest/apiconnection/logout")
_HDS_ALLOW_POST = (
    "/configurationmanager/v1/objects/sessions",
    "/configurationmanager/v1/objects/storages/*/sessions",
)
_HDS_ALLOW_DELETE = (
    "/configurationmanager/v1/objects/sessions/*",
    "/configurationmanager/v1/objects/storages/*/sessions/*",
)


class _ReadOnlyHTTP:
    """Thin httpx wrapper enforcing read-only allowlists, no-retry on 401/403, and cleanup."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        verify_ssl: bool = False,
        timeout: int = 25,
        default_headers: dict[str, str] | None = None,
        allow_post: tuple[str, ...] = (),
        allow_delete: tuple[str, ...] = (),
    ) -> None:
        self.base_url = f"https://{_format_url_host(host)}:{port}"
        self.username = username
        self.password = password
        self.timeout = max(3, int(timeout))
        self.allow_post = tuple(x.lower() for x in allow_post)
        self.allow_delete = tuple(x.lower() for x in allow_delete)
        self.extra_headers: dict[str, str] = {}
        self.client = httpx.Client(
            base_url=self.base_url,
            verify=verify_ssl,
            timeout=self.timeout,
            headers=default_headers or {"Accept": "application/json"},
            follow_redirects=False,
        )

    def close(self) -> None:
        try:
            self.client.close()
        except Exception as exc:
            _LOG.debug("Storage HTTP close error on %s: %s", self.base_url, exc)

    def _headers(self) -> dict[str, str]:
        return dict(self.extra_headers)

    def get(self, path: str, basic_auth: bool = False) -> httpx.Response:
        auth = (self.username, self.password) if (basic_auth and self.username) else None
        resp = self.client.get(path, headers=self._headers(), auth=auth)
        self._check_status(path, resp)
        return resp

    def get_json(self, path: str, basic_auth: bool = False) -> Any:
        return self.get(path, basic_auth=basic_auth).json()

    def post_allowed(self, path: str, body: Any = None, basic_auth: bool = False) -> httpx.Response:
        if not _match_path_allowlist(path, self.allow_post):
            raise StorageAPIWriteBlocked(f"安全拦截：禁止向存储发送非白名单 POST 请求：{path}")
        auth = (self.username, self.password) if (basic_auth and self.username) else None
        resp = self.client.post(path, headers=self._headers(), json=body, auth=auth)
        self._check_status(path, resp)
        return resp

    def delete_allowed(self, path: str) -> httpx.Response:
        if not _match_path_allowlist(path, self.allow_delete):
            raise StorageAPIWriteBlocked(f"安全拦截：禁止向存储发送非白名单 DELETE 请求：{path}")
        resp = self.client.delete(path, headers=self._headers())
        return resp

    def _check_status(self, path: str, resp: httpx.Response) -> None:
        if resp.status_code in (401, 403):
            raise StorageAPIAuthError(f"存储 API 认证失败 (HTTP {resp.status_code})，已停止重试防锁号：{path}")
        if resp.status_code == 404:
            raise StorageAPINotFound(f"接口不存在 (HTTP 404)：{path}")
        if resp.status_code >= 400:
            raise RuntimeError(f"存储 API 返回 HTTP {resp.status_code}：{path}")


def _unity_health(code: Any) -> str:
    """Unity health enum: 5=OK, 7=OK_BUT, 10=DEGRADED, 15=MINOR, 20=MAJOR, 25=CRITICAL, 30=NON_RECOVERABLE."""
    try:
        v = int(code)
    except (TypeError, ValueError):
        return "unknown"
    if v in (5, 7):
        return "ok"
    if v in (10, 15):
        return "warning"
    if v >= 20:
        return "critical"
    return "unknown"


class StorageAPIClient:
    """Unified read-only REST API client for enterprise storage arrays."""

    def __init__(
        self,
        host: str,
        port: int = 443,
        username: str = "",
        password: str = "",
        family: str = "auto",
        verify_ssl: bool = False,
        timeout: int = 25,
    ) -> None:
        self.host = host
        self.port = int(port or 443)
        self.username = username
        self.password = password
        self.family = (family or "auto").strip().lower()
        self.verify_ssl = verify_ssl
        self.timeout = max(5, int(timeout))
        self.detected_family = ""
        self._http: _ReadOnlyHTTP | None = None
        self._logout_fn: Any = None
        self._snapshot: dict[str, Any] | None = None

    def __enter__(self) -> "StorageAPIClient":
        self.connect()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def connect(self) -> None:
        if not self.host:
            raise ValueError("尚未填写存储管理 IP")
        if not self.username:
            raise ValueError("尚未配置存储 REST API 用户名")

        order = self._family_probe_order()
        last_err: Exception | None = None
        for fam in order:
            try:
                self._connect_family(fam)
                self.detected_family = fam
                return
            except StorageAPIAuthError:
                # 401/403 must stop immediately to prevent account lockout!
                self.close()
                raise
            except Exception as exc:
                self.close()
                last_err = exc
                _LOG.debug("Storage API probe %s on %s:%s failed: %s", fam, self.host, self.port, exc)
                continue
        raise last_err or RuntimeError(f"无法识别 {self.host}:{self.port} 的存储 REST API")

    def _family_probe_order(self) -> list[str]:
        if self.family and self.family != "auto":
            return [self.family]
        if self.port == 3033:
            return ["dell_sc"]
        if self.port == 23451:
            return ["hds_vsp"]
        return ["dell_unity", "dell_powerstore", "hds_vsp", "dell_sc", "generic"]

    def _connect_family(self, fam: str) -> None:
        if fam == "dell_unity":
            h = _ReadOnlyHTTP(
                self.host, self.port, self.username, self.password,
                self.verify_ssl, self.timeout,
                default_headers={"Accept": "application/json", "X-EMC-REST-CLIENT": "true"},
                allow_post=_UNITY_ALLOW_POST,
            )
            self._http = h
            h.get_json("/api/types/basicSystemInfo/instances?compact=true&fields=id,name,model,softwareVersion", basic_auth=True)
            self._logout_fn = lambda: h.post_allowed("/api/types/loginSessionInfo/action/logout", {})
            return

        if fam == "dell_powerstore":
            h = _ReadOnlyHTTP(
                self.host, self.port, self.username, self.password,
                self.verify_ssl, self.timeout,
                allow_post=_PS_ALLOW_POST,
            )
            self._http = h
            resp = h.get("/api/rest/login_session", basic_auth=True)
            tok = resp.headers.get("DELL-EMC-TOKEN") or ""
            if tok:
                h.extra_headers["DELL-EMC-TOKEN"] = tok
            self._logout_fn = lambda: h.post_allowed("/api/rest/logout", {})
            return

        if fam == "dell_sc":
            h = _ReadOnlyHTTP(
                self.host, self.port, self.username, self.password,
                self.verify_ssl, self.timeout,
                default_headers={"Accept": "application/json", "Content-Type": "application/json", "x-dell-api-version": "3.0"},
                allow_post=_SC_ALLOW_POST,
            )
            self._http = h
            try:
                h.post_allowed("/api/rest/ApiConnection/Login", None, basic_auth=True)
            except StorageAPIAuthError:
                raise
            except Exception:
                h.client.headers["x-dell-api-version"] = "2.0"
                h.post_allowed("/api/rest/ApiConnection/Login", None, basic_auth=True)
            self._logout_fn = lambda: h.post_allowed("/api/rest/ApiConnection/Logout", None)
            return

        if fam == "hds_vsp":
            h = _ReadOnlyHTTP(
                self.host, self.port, self.username, self.password,
                self.verify_ssl, self.timeout,
                default_headers={"Accept": "application/json", "Content-Type": "application/json"},
                allow_post=_HDS_ALLOW_POST,
                allow_delete=_HDS_ALLOW_DELETE,
            )
            self._http = h
            sess_path = "/ConfigurationManager/v1/objects/sessions"
            try:
                sr = h.post_allowed(sess_path, {"aliveTime": 60}, basic_auth=True)
                sdata = sr.json() if sr.content else {}
                sid = sdata.get("sessionId")
                tok = sdata.get("token")
                if tok:
                    h.extra_headers["Authorization"] = f"Session {tok}"
                if sid is not None:
                    del_path = f"/ConfigurationManager/v1/objects/sessions/{sid}"
                    self._logout_fn = lambda: h.delete_allowed(del_path)
                self._hds_base = "/ConfigurationManager/v1/objects"
                return
            except StorageAPIAuthError:
                raise
            except StorageAPINotFound:
                # External CM REST requires storageDeviceId
                storages = h.get_json("/ConfigurationManager/v1/objects/storages", basic_auth=True)
                items = storages.get("data") if isinstance(storages, dict) else []
                if not items:
                    raise
                dev_id = str(items[0].get("storageDeviceId") or "")
                base_obj = f"/ConfigurationManager/v1/objects/storages/{dev_id}"
                sr = h.post_allowed(f"{base_obj}/sessions", {"aliveTime": 60}, basic_auth=True)
                sdata = sr.json() if sr.content else {}
                sid = sdata.get("sessionId")
                tok = sdata.get("token")
                if tok:
                    h.extra_headers["Authorization"] = f"Session {tok}"
                if sid is not None:
                    del_path = f"{base_obj}/sessions/{sid}"
                    self._logout_fn = lambda: h.delete_allowed(del_path)
                self._hds_base = base_obj
                return

        if fam == "generic":
            h = _ReadOnlyHTTP(
                self.host, self.port, self.username, self.password,
                self.verify_ssl, self.timeout,
            )
            self._http = h
            root = h.get_json("/redfish/v1/", basic_auth=True)
            if not isinstance(root, dict) or ("RedfishVersion" not in root and "@odata.id" not in root):
                raise RuntimeError("未检测到 Swordfish/Redfish 根文档")
            self._logout_fn = None
            return

        raise ValueError(f"不支持的存储系列：{fam}")

    def close(self) -> None:
        if self._logout_fn is not None:
            fn = self._logout_fn
            self._logout_fn = None
            try:
                fn()
            except Exception as exc:
                _LOG.debug("Storage API logout warning on %s: %s", self.host, exc)
        if self._http is not None:
            self._http.close()
            self._http = None

    def collect_snapshot(self) -> dict[str, Any]:
        """Collect normalized storage snapshot using the active family driver."""
        if self._snapshot is not None:
            return self._snapshot
        assert self._http is not None
        fam = self.detected_family or self.family
        if fam == "dell_unity":
            snap = self._collect_unity(self._http)
        elif fam == "dell_powerstore":
            snap = self._collect_powerstore(self._http)
        elif fam == "dell_sc":
            snap = self._collect_dell_sc(self._http)
        elif fam == "hds_vsp":
            snap = self._collect_hds_vsp(self._http)
        else:
            snap = self._collect_generic_swordfish(self._http)
        self._snapshot = snap
        return snap

    def _safe_get(self, h: _ReadOnlyHTTP, path: str, basic_auth: bool = False) -> Any:
        try:
            return h.get_json(path, basic_auth=basic_auth)
        except StorageAPIAuthError:
            raise
        except Exception as exc:
            _LOG.debug("Optional endpoint %s failed on %s: %s", path, self.host, exc)
            return None

    # ---------- Dell Unity ----------
    def _collect_unity(self, h: _ReadOnlyHTTP) -> dict[str, Any]:
        findings: list[dict[str, str]] = []
        pools: list[dict[str, Any]] = []
        drives: list[dict[str, Any]] = []
        hw: dict[str, Any] = {}

        def _entries(typ: str, fields: str) -> list[dict[str, Any]]:
            data = self._safe_get(h, f"/api/types/{typ}/instances?compact=true&fields={fields}")
            if not isinstance(data, dict):
                return []
            return [e.get("content", {}) for e in (data.get("entries") or []) if isinstance(e, dict) and isinstance(e.get("content"), dict)]

        basics = _entries("basicSystemInfo", "id,name,model,softwareVersion")
        sys_list = _entries("system", "serialNumber,model,health")
        if basics:
            hw["hostname"] = str(basics[0].get("name") or "")
            hw["model"] = str(basics[0].get("model") or "")
            hw["bmc_version"] = str(basics[0].get("softwareVersion") or "")
        hw["vendor"] = "Dell"
        if sys_list:
            hw["serial_number"] = str(sys_list[0].get("serialNumber") or "")
            hw["model"] = hw.get("model") or str(sys_list[0].get("model") or "")

        # Storage processors (check Service Mode!)
        sp_ok = 0
        sps = _entries("storageProcessor", "id,name,health,mode,isRescueMode")
        for sp in sps:
            hl = _unity_health((sp.get("health") or {}).get("value"))
            rescue = bool(sp.get("isRescueMode")) or str(sp.get("mode", "")).lower() == "rescue"
            if rescue:
                findings.append({"severity": "critical", "category": "system", "component": str(sp.get("name") or "SP"), "item": "控制器处于 Service Mode", "detail": f"控制器 {sp.get('name')} 跌入救援模式"})
            elif hl in {"critical", "warning"}:
                findings.append({"severity": hl, "category": "system", "component": str(sp.get("name") or "SP"), "item": "控制器健康异常", "detail": f"控制器 {sp.get('name')} 状态 {hl}"})
            else:
                sp_ok += 1
        if sps:
            hw["controller_summary"] = f"在位 {len(sps)} 控（正常 {sp_ok}）"

        # Power / Fan / Battery
        for typ, cat, lbl in (("powerSupply", "power", "电源"), ("fan", "thermal", "风扇"), ("battery", "power", "BBU电池")):
            for item in _entries(typ, "id,name,health"):
                hl = _unity_health((item.get("health") or {}).get("value"))
                if hl in {"critical", "warning"}:
                    findings.append({"severity": hl, "category": cat, "component": str(item.get("name") or lbl), "item": f"{lbl}状态异常", "detail": f"{item.get('name')} 健康状态：{hl}"})

        # Drives (HDD 0% strictly guarded!)
        for dk in _entries("disk", "id,name,slotNumber,tierType,diskTechnology,rawSize,health,needsReplacement,estRemainLifePercent,model,serialNumber"):
            d_name = str(dk.get("name") or f"Slot {dk.get('slotNumber', '')}").strip()
            media = str(dk.get("diskTechnology") or dk.get("tierType") or "")
            model = str(dk.get("model") or "")
            is_ssd = _is_ssd_drive(media, "", model)
            hl = _unity_health((dk.get("health") or {}).get("value"))
            pred = bool(dk.get("needsReplacement"))
            life = dk.get("estRemainLifePercent")
            ssd_health = f"{int(life)}%" if (is_ssd and isinstance(life, (int, float)) and 0 <= life <= 100) else "-"
            if hl in {"critical", "warning"}:
                findings.append({"severity": hl, "category": "storage", "component": d_name, "item": "物理磁盘异常", "detail": f"磁盘 {d_name} 状态：{hl}"})
            if pred:
                findings.append({"severity": "warning", "category": "storage", "component": d_name, "item": "磁盘建议更换", "detail": f"磁盘 {d_name} 标记为 needsReplacement"})
            if is_ssd and isinstance(life, (int, float)) and 0 <= life <= 15:
                findings.append({"severity": "critical" if life <= 5 else "warning", "category": "storage", "component": d_name, "item": "SSD 剩余寿命偏低", "detail": f"SSD {d_name} 剩余寿命 {int(life)}%"})
            drives.append({
                "name": d_name, "media_proto": media or "-", "capacity": _fmt_bytes(dk.get("rawSize")),
                "model_sn": " / ".join(x for x in (model, str(dk.get("serialNumber") or "")) if x) or "-",
                "status": "正常" if hl == "ok" else ("告警" if hl == "warning" else ("严重" if hl == "critical" else "-")),
                "predicted": "是" if pred else "否", "ssd_health": ssd_health, "is_ssd": is_ssd,
            })

        # Pools (decouple Thin subscription from physical used %)
        for pl in _entries("pool", "id,name,health,sizeTotal,sizeUsed,sizeFree,sizeSubscribed,raidType"):
            tot = float(pl.get("sizeTotal") or 0)
            used = float(pl.get("sizeUsed") or 0)
            free = float(pl.get("sizeFree") or 0)
            sub = float(pl.get("sizeSubscribed") or 0)
            used_pct = (used / tot * 100) if tot > 0 else 0
            sub_pct = (sub / tot * 100) if tot > 0 else 0
            hl = _unity_health((pl.get("health") or {}).get("value"))
            pname = str(pl.get("name") or pl.get("id") or "Pool")
            if hl in {"critical", "warning"}:
                findings.append({"severity": hl, "category": "storage", "component": pname, "item": "存储池状态异常", "detail": f"存储池 {pname} 状态：{hl}"})
            if used_pct >= 90:
                findings.append({"severity": "critical", "category": "storage", "component": pname, "item": "存储池空间严重不足", "detail": f"物理使用率 {used_pct:.1f}%"})
            elif used_pct >= 80:
                findings.append({"severity": "warning", "category": "storage", "component": pname, "item": "存储池空间告警", "detail": f"物理使用率 {used_pct:.1f}%"})
            elif sub_pct > 100 and used_pct >= 75:
                findings.append({"severity": "warning", "category": "storage", "component": pname, "item": "精简超配水位偏高", "detail": f"订阅率 {sub_pct:.1f}%，物理使用率 {used_pct:.1f}%"})
            pools.append({
                "name": pname, "raid": str(pl.get("raidType") or "-"),
                "total": _fmt_bytes(tot), "used": _fmt_bytes(used), "free": _fmt_bytes(free),
                "used_pct": f"{used_pct:.1f}%", "sub_or_drr": f"订阅 {sub_pct:.0f}%",
                "status": "正常" if hl == "ok" else ("告警" if hl == "warning" else ("严重" if hl == "critical" else "-")),
            })

        # Alerts (cleared historical alerts downgraded to info)
        for al in _entries("alert", "id,severity,state,description,timestamp")[:100]:
            state_val = int(al.get("state") or 0)
            sev_val = int(al.get("severity") or 0)
            msg = str(al.get("description") or "")[:180]
            if not msg:
                continue
            if state_val == 2:  # Cleared/historical
                findings.append({"severity": "info", "category": "logs", "component": "告警", "item": "历史已清除告警", "detail": msg})
            elif sev_val <= 2:
                findings.append({"severity": "critical", "category": "logs", "component": "告警", "item": "活动严重告警", "detail": msg})
            elif sev_val == 3:
                findings.append({"severity": "warning", "category": "logs", "component": "告警", "item": "活动告警", "detail": msg})

        return {"family": "dell_unity", "hardware": hw, "pools": pools, "drives": drives, "findings": findings}

    # ---------- Dell PowerStore ----------
    def _collect_powerstore(self, h: _ReadOnlyHTTP) -> dict[str, Any]:
        findings: list[dict[str, str]] = []
        pools: list[dict[str, Any]] = []
        drives: list[dict[str, Any]] = []
        hw: dict[str, Any] = {"vendor": "Dell"}

        clusters = self._safe_get(h, "/api/rest/cluster?select=*")
        apps = self._safe_get(h, "/api/rest/appliance?select=*")
        sws = self._safe_get(h, "/api/rest/software_installed?select=*&is_cluster=eq.true")
        if isinstance(clusters, list) and clusters:
            hw["hostname"] = str(clusters[0].get("name") or "")
        if isinstance(apps, list) and apps:
            hw["model"] = str(apps[0].get("model") or "")
            hw["serial_number"] = str(apps[0].get("service_tag") or "")
        if isinstance(sws, list) and sws:
            hw["bmc_version"] = str(sws[0].get("release_version") or "")

        # Read-only metrics/generate for physical space + DRR + NVMe drive wear
        wear_by_hw: dict[str, float] = {}
        try:
            mr = h.post_allowed("/api/rest/metrics/generate", {"entity": "space_metrics_by_appliance", "entity_id": apps[0]["id"], "interval": "Five_Mins"}) if (isinstance(apps, list) and apps and apps[0].get("id")) else None
            if mr is not None:
                mrows = mr.json()
                if isinstance(mrows, list) and mrows:
                    latest = mrows[-1]
                    tot = float(latest.get("physical_total") or 0)
                    used = float(latest.get("physical_used") or 0)
                    drr = latest.get("data_reduction")
                    pct = (used / tot * 100) if tot > 0 else 0
                    pools.append({
                        "name": hw.get("hostname") or "PowerStore 物理池", "raid": "DRE",
                        "total": _fmt_bytes(tot), "used": _fmt_bytes(used), "free": _fmt_bytes(max(0.0, tot - used)),
                        "used_pct": f"{pct:.1f}%", "sub_or_drr": f"DRR {float(drr):.2f}:1" if isinstance(drr, (int, float)) else "-",
                        "status": "严重" if pct >= 90 else ("告警" if pct >= 80 else "正常"),
                    })
                    if pct >= 90:
                        findings.append({"severity": "critical", "category": "storage", "component": "物理池", "item": "存储池空间严重不足", "detail": f"物理使用率 {pct:.1f}%"})
                    elif pct >= 80:
                        findings.append({"severity": "warning", "category": "storage", "component": "物理池", "item": "存储池空间告警", "detail": f"物理使用率 {pct:.1f}%"})
        except StorageAPIAuthError:
            raise
        except Exception as exc:
            _LOG.debug("PowerStore space metrics unavailable on %s: %s", self.host, exc)

        hws = self._safe_get(h, "/api/rest/hardware?select=*")
        if isinstance(hws, list):
            for item in hws:
                htype = str(item.get("type") or "")
                name = str(item.get("name") or item.get("id") or "")
                state = str(item.get("lifecycle_state") or "Healthy")
                if state.lower() not in {"healthy", "ok", ""}:
                    cat = "power" if "power" in htype.lower() or "battery" in htype.lower() else ("thermal" if "fan" in htype.lower() else "storage")
                    sev = "critical" if state.lower() in {"failed", "faulted", "missing"} else "warning"
                    findings.append({"severity": sev, "category": cat, "component": name, "item": f"硬件状态异常 ({htype})", "detail": f"{name} 状态：{state}"})
                if htype in {"Drive", "M2_Drive"}:
                    try:
                        wr = h.post_allowed("/api/rest/metrics/generate", {"entity": "wear_metrics_by_drive", "entity_id": item["id"], "interval": "One_Hour"})
                        wrows = wr.json()
                        if isinstance(wrows, list) and wrows:
                            rem = wrows[-1].get("percent_endurance_remaining")
                            if isinstance(rem, (int, float)):
                                wear_by_hw[str(item["id"])] = float(rem)
                    except Exception:
                        pass
                    rem = wear_by_hw.get(str(item["id"]))
                    ssd_h = f"{int(rem)}%" if rem is not None and 0 <= rem <= 100 else "-"
                    if rem is not None and rem <= 15:
                        findings.append({"severity": "critical" if rem <= 5 else "warning", "category": "storage", "component": name, "item": "SSD 剩余寿命偏低", "detail": f"{name} 剩余寿命 {int(rem)}%"})
                    drives.append({
                        "name": name, "media_proto": "NVMe SSD" if htype == "Drive" else "M.2 SSD",
                        "capacity": "-", "model_sn": str(item.get("serial_number") or item.get("part_number") or "-"),
                        "status": "正常" if state.lower() in {"healthy", "ok", ""} else "异常",
                        "predicted": "否", "ssd_health": ssd_h, "is_ssd": True,
                    })

        alerts = self._safe_get(h, "/api/rest/alert?select=*&limit=100")
        if isinstance(alerts, list):
            for al in alerts:
                st = str(al.get("state") or "").upper()
                sev = str(al.get("severity") or "").upper()
                msg = str(al.get("description_l10n") or al.get("event_code") or "")[:180]
                if not msg:
                    continue
                if st == "CLEARED":
                    findings.append({"severity": "info", "category": "logs", "component": "告警", "item": "历史已清除告警", "detail": msg})
                elif sev in {"CRITICAL", "MAJOR"}:
                    findings.append({"severity": "critical" if sev == "CRITICAL" else "warning", "category": "logs", "component": "告警", "item": f"活动告警 ({sev})", "detail": msg})
                elif sev == "MINOR":
                    findings.append({"severity": "warning", "category": "logs", "component": "告警", "item": "活动告警 (MINOR)", "detail": msg})

        return {"family": "dell_powerstore", "hardware": hw, "pools": pools, "drives": drives, "findings": findings}

    # ---------- Dell SC (Compellent / DSM) ----------
    def _collect_dell_sc(self, h: _ReadOnlyHTTP) -> dict[str, Any]:
        findings: list[dict[str, str]] = []
        pools: list[dict[str, Any]] = []
        drives: list[dict[str, Any]] = []
        hw: dict[str, Any] = {"vendor": "Dell"}

        scs = self._safe_get(h, "/api/rest/StorageCenter/StorageCenter")
        if not isinstance(scs, list) or not scs:
            raise RuntimeError("DSM / SC 未返回任何 StorageCenter 实例")
        sc = scs[0]
        sc_id = str(sc.get("instanceId") or sc.get("serialNumber") or "")
        hw["hostname"] = str(sc.get("name") or "")
        hw["model"] = str(sc.get("model") or "Dell SC")
        hw["serial_number"] = str(sc.get("serialNumber") or sc_id)
        hw["bmc_version"] = str(sc.get("version") or "")

        usages = self._safe_get(h, f"/api/rest/StorageCenter/StorageCenter/{sc_id}/StorageUsage")
        if isinstance(usages, list) and usages:
            u = usages[0]
            tot = float(u.get("totalSpace") or 0)
            used = float(u.get("usedSpace") or 0)
            free = float(u.get("availableSpace") or 0)
            pct = (used / tot * 100) if tot > 0 else 0
            pools.append({
                "name": f"{hw['hostname'] or 'SC'} StorageUsage", "raid": "Tiered",
                "total": _fmt_bytes(tot), "used": _fmt_bytes(used), "free": _fmt_bytes(free),
                "used_pct": f"{pct:.1f}%", "sub_or_drr": "-",
                "status": "严重" if pct >= 90 else ("告警" if pct >= 80 else "正常"),
            })
            if pct >= 90:
                findings.append({"severity": "critical", "category": "storage", "component": "StorageUsage", "item": "存储空间严重不足", "detail": f"使用率 {pct:.1f}%"})
            elif pct >= 80:
                findings.append({"severity": "warning", "category": "storage", "component": "StorageUsage", "item": "存储空间告警", "detail": f"使用率 {pct:.1f}%"})

        for ctl in (self._safe_get(h, f"/api/rest/StorageCenter/StorageCenter/{sc_id}/ControllerList") or []):
            st = str(ctl.get("status") or "").lower()
            if st and st not in {"up", "ok", "healthy"}:
                findings.append({"severity": "critical", "category": "system", "component": str(ctl.get("name") or "Controller"), "item": "控制器异常", "detail": f"状态：{ctl.get('status')}"})

        for dk in (self._safe_get(h, f"/api/rest/StorageCenter/StorageCenter/{sc_id}/DiskConfigurationList") or []):
            d_name = str(dk.get("name") or dk.get("slot") or "Disk")
            healthy = dk.get("healthy")
            st = str(dk.get("status") or "")
            media = str(dk.get("diskTier") or dk.get("type") or "")
            is_ssd = _is_ssd_drive(media, "", str(dk.get("product") or ""))
            if healthy is False or (st and st.lower() not in {"up", "ok", "healthy"}):
                findings.append({"severity": "critical", "category": "storage", "component": d_name, "item": "物理磁盘异常", "detail": f"状态：{st}"})
            drives.append({
                "name": d_name, "media_proto": media or "-", "capacity": _fmt_bytes(dk.get("size")),
                "model_sn": " / ".join(x for x in (str(dk.get("product") or ""), str(dk.get("serialNumber") or "")) if x) or "-",
                "status": "正常" if healthy is not False else "异常", "predicted": "-", "ssd_health": "-", "is_ssd": is_ssd,
            })

        for al in (self._safe_get(h, f"/api/rest/StorageCenter/StorageCenter/{sc_id}/AlertList") or [])[:100]:
            msg = str(al.get("message") or "")[:180]
            sev = str(al.get("severity") or "").lower()
            if not msg:
                continue
            if al.get("cleared") or str(al.get("status") or "").lower() == "cleared":
                findings.append({"severity": "info", "category": "logs", "component": "告警", "item": "历史已清除告警", "detail": msg})
            elif sev in {"critical", "error"}:
                findings.append({"severity": "critical", "category": "logs", "component": "告警", "item": "活动严重告警", "detail": msg})
            elif sev in {"warning", "degraded"}:
                findings.append({"severity": "warning", "category": "logs", "component": "告警", "item": "活动告警", "detail": msg})

        return {"family": "dell_sc", "hardware": hw, "pools": pools, "drives": drives, "findings": findings}

    # ---------- HDS VSP (GUM / CM PF-REST) ----------
    def _collect_hds_vsp(self, h: _ReadOnlyHTTP) -> dict[str, Any]:
        findings: list[dict[str, str]] = []
        pools: list[dict[str, Any]] = []
        drives: list[dict[str, Any]] = []
        hw: dict[str, Any] = {"vendor": "HDS"}
        base = getattr(self, "_hds_base", "/ConfigurationManager/v1/objects")

        inst = self._safe_get(h, f"{base}/storages/instance")
        if isinstance(inst, dict):
            hw["model"] = str(inst.get("model") or "HDS VSP")
            hw["serial_number"] = str(inst.get("serialNumber") or "")
            hw["bmc_version"] = str(inst.get("dkcMicroVersion") or inst.get("ctl1MicroVersion") or "")

        p_data = self._safe_get(h, f"{base}/pools")
        for pl in ((p_data or {}).get("data") if isinstance(p_data, dict) else []):
            tot_mb = float(pl.get("totalPoolCapacity") or 0)
            free_mb = float(pl.get("availableVolumeCapacity") or 0)
            used_mb = max(0.0, tot_mb - free_mb)
            used_rate = float(pl.get("usedCapacityRate") or (used_mb / tot_mb * 100 if tot_mb > 0 else 0))
            sub_rate = float(pl.get("virtualVolumeCapacityRate") or 0)
            pstatus = str(pl.get("poolStatus") or "POLN").upper()
            pname = str(pl.get("poolName") or pl.get("poolId") or "Pool")
            if pstatus not in {"POLN", "NORMAL", "OK"}:
                findings.append({"severity": "critical" if pstatus == "POLF" else "warning", "category": "storage", "component": pname, "item": "存储池状态异常", "detail": f"池状态：{pstatus}"})
            if used_rate >= 90:
                findings.append({"severity": "critical", "category": "storage", "component": pname, "item": "存储池空间严重不足", "detail": f"使用率 {used_rate:.1f}%"})
            elif used_rate >= 80:
                findings.append({"severity": "warning", "category": "storage", "component": pname, "item": "存储池空间告警", "detail": f"使用率 {used_rate:.1f}%"})
            pools.append({
                "name": pname, "raid": str(pl.get("poolType") or "HDP"),
                "total": _fmt_gb_val(tot_mb / 1024), "used": _fmt_gb_val(used_mb / 1024), "free": _fmt_gb_val(free_mb / 1024),
                "used_pct": f"{used_rate:.1f}%", "sub_or_drr": f"订阅 {sub_rate:.0f}%",
                "status": "正常" if pstatus == "POLN" else ("严重" if pstatus == "POLF" else "告警"),
            })

        d_data = self._safe_get(h, f"{base}/drives")
        for dk in ((d_data or {}).get("data") if isinstance(d_data, dict) else []):
            st = str(dk.get("status") or "NML").upper()
            loc = str(dk.get("driveLocationId") or "Drive")
            dtype = str(dk.get("driveType") or "")
            is_ssd = _is_ssd_drive(dtype)
            if st == "BLK":
                findings.append({"severity": "critical", "category": "storage", "component": loc, "item": "物理磁盘阻塞 (BLK)", "detail": f"磁盘 {loc} 状态 BLK"})
            elif st in {"CPY", "RBL"}:
                findings.append({"severity": "warning", "category": "storage", "component": loc, "item": "物理磁盘重建中", "detail": f"磁盘 {loc} 状态 {st}"})
            drives.append({
                "name": loc, "media_proto": dtype or "-", "capacity": _fmt_gb_val(dk.get("driveCapacity")),
                "model_sn": str(dk.get("driveTypeCode") or "-"), "status": "正常" if st == "NML" else ("严重" if st == "BLK" else "告警"),
                "predicted": "否", "ssd_health": "-", "is_ssd": is_ssd,
            })

        a_data = self._safe_get(h, f"{base}/alerts")
        for al in ((a_data or {}).get("data") if isinstance(a_data, dict) else [])[:100]:
            lvl = str(al.get("alertLevel") or al.get("simLevel") or "").lower()
            msg = str(al.get("message") or al.get("simMessage") or "")[:180]
            if not msg:
                continue
            if lvl in {"acute", "serious"}:
                findings.append({"severity": "critical", "category": "logs", "component": "SIM告警", "item": f"SIM 严重告警 ({lvl})", "detail": msg})
            elif lvl == "moderate":
                findings.append({"severity": "warning", "category": "logs", "component": "SIM告警", "item": "SIM 告警 (moderate)", "detail": msg})
            elif lvl == "service":
                findings.append({"severity": "info", "category": "logs", "component": "SIM告警", "item": "SIM 提示 (service)", "detail": msg})

        return {"family": "hds_vsp", "hardware": hw, "pools": pools, "drives": drives, "findings": findings}

    # ---------- Generic Swordfish / Redfish Storage ----------
    def _collect_generic_swordfish(self, h: _ReadOnlyHTTP) -> dict[str, Any]:
        findings: list[dict[str, str]] = []
        hw: dict[str, Any] = {}
        root = self._safe_get(h, "/redfish/v1/", basic_auth=True) or {}
        if isinstance(root, dict):
            hw["model"] = str(root.get("Product") or root.get("Name") or "")
        for col_ep in ("/redfish/v1/StorageSystems", "/redfish/v1/StorageServices", "/redfish/v1/Systems"):
            col = self._safe_get(h, col_ep, basic_auth=True)
            if not isinstance(col, dict):
                continue
            for m in (col.get("Members") or [])[:8]:
                oid = m.get("@odata.id") if isinstance(m, dict) else None
                if not oid:
                    continue
                obj = self._safe_get(h, oid, basic_auth=True) or {}
                if not isinstance(obj, dict):
                    continue
                hw["vendor"] = hw.get("vendor") or str(obj.get("Manufacturer") or "")
                hw["model"] = hw.get("model") or str(obj.get("Model") or "")
                hw["serial_number"] = hw.get("serial_number") or str(obj.get("SerialNumber") or "")
                hl = str((obj.get("Status") or {}).get("Health") or "").lower()
                if hl in {"critical", "warning"}:
                    findings.append({"severity": hl, "category": "system", "component": str(obj.get("Name") or oid), "item": "存储健康状态异常", "detail": f"Status.Health = {hl}"})
        return {"family": "generic", "hardware": hw, "pools": [], "drives": [], "findings": findings}

    def run_command(self, cmd: dict[str, Any], redact_list: list[str]) -> CommandResult:
        t0 = time.monotonic()
        raw_cmd = str(cmd.get("command") or "COLLECT_SNAPSHOT")
        try:
            snap = self.collect_snapshot()
            payload = {"family": snap.get("family"), "hardware": snap.get("hardware"), "pools": snap.get("pools"), "drives": snap.get("drives"), "findings": snap.get("findings")}
            text = redact_secrets(json.dumps(payload, ensure_ascii=False, indent=2), redact_list)
            return CommandResult(
                command_id=str(cmd.get("id", "storage_api_snapshot")),
                name=str(cmd.get("name", "存储 REST API 快照采集")),
                category=str(cmd.get("category", "storage")),
                command=raw_cmd,
                protocol=f"api({snap.get('family', self.detected_family)})",
                ok=True,
                output=text,
                duration_ms=int((time.monotonic() - t0) * 1000),
                structured=payload,
            )
        except Exception as exc:
            return CommandResult(
                command_id=str(cmd.get("id", "storage_api_snapshot")),
                name=str(cmd.get("name", "存储 REST API 快照采集")),
                category=str(cmd.get("category", "storage")),
                command=raw_cmd,
                protocol="api",
                ok=False,
                error=redact_secrets(str(exc), redact_list),
                duration_ms=int((time.monotonic() - t0) * 1000),
            )

    def collect_asset(self) -> dict[str, Any]:
        snap = self.collect_snapshot()
        hw = snap.get("hardware") or {}
        drives = snap.get("drives") or []
        pools = snap.get("pools") or []
        components: list[dict[str, str]] = []
        if hw.get("vendor") or hw.get("model") or hw.get("serial_number"):
            components.append({
                "category": "主板/机箱",
                "slot": "Array",
                "name": str(hw.get("hostname") or hw.get("model") or "存储阵列"),
                "manufacturer": str(hw.get("vendor") or ""),
                "model": str(hw.get("model") or ""),
                "part_number": str(hw.get("part_number") or ""),
                "serial_number": str(hw.get("serial_number") or ""),
                "spec": str(hw.get("controller_summary") or ""),
                "firmware": str(hw.get("bmc_version") or ""),
                "status": "正常" if not any(f["severity"] in {"critical", "warning"} for f in snap.get("findings", [])) else "告警",
            })
        for idx, dr in enumerate(drives[:120], start=1):
            if not isinstance(dr, dict):
                continue
            model_sn = str(dr.get("model_sn") or "")
            d_model, d_sn = "", ""
            if " / " in model_sn:
                parts = model_sn.split(" / ", 1)
                d_model, d_sn = parts[0].strip(), parts[1].strip()
            elif model_sn and model_sn != "-":
                d_model = model_sn.strip()
            components.append({
                "category": "硬盘",
                "slot": str(dr.get("name") or f"Disk{idx}"),
                "name": str(dr.get("name") or f"磁盘 {idx}"),
                "manufacturer": str(dr.get("vendor") or hw.get("vendor") or ""),
                "model": str(dr.get("model") or d_model),
                "part_number": str(dr.get("part_number") or ""),
                "serial_number": str(dr.get("serial_number") or d_sn),
                "spec": " / ".join(x for x in (str(dr.get("capacity") or ""), str(dr.get("media_proto") or "")) if x and x != "-"),
                "firmware": str(dr.get("firmware") or ""),
                "status": str(dr.get("status") or "-"),
            })
        for idx, pl in enumerate(pools[:60], start=1):
            if not isinstance(pl, dict):
                continue
            spec_parts = [x for x in (
                str(pl.get("raid") or ""),
                f"总 {pl['total']}" if pl.get("total") and pl.get("total") != "-" else "",
                f"已用 {pl['used_pct']}" if pl.get("used_pct") and pl.get("used_pct") != "-" else "",
            ) if x and x != "-"]
            components.append({
                "category": "存储池",
                "slot": f"Pool{idx}",
                "name": str(pl.get("name") or f"存储池 {idx}"),
                "manufacturer": str(hw.get("vendor") or ""),
                "model": str(pl.get("raid") or ""),
                "part_number": "",
                "serial_number": "",
                "spec": " / ".join(spec_parts),
                "firmware": "",
                "status": str(pl.get("status") or "-"),
            })
        return {
            "vendor": str(hw.get("vendor") or ""),
            "model": str(hw.get("model") or ""),
            "serial_number": str(hw.get("serial_number") or ""),
            "bios_version": "",
            "bmc_version": str(hw.get("bmc_version") or ""),
            "os_or_firmware": str(hw.get("bmc_version") or ""),
            "cpu_summary": str(hw.get("controller_summary") or ""),
            "cpu_count": None,
            "memory_gb": None,
            "memory_summary": "",
            "disk_count": len(drives) or None,
            "disk_summary": f"共 {len(drives)} 块盘 / {len(pools)} 个存储池" if (drives or pools) else "",
            "nic_summary": "",
            "power_state": "On",
            "health_status": "critical" if any(f["severity"] == "critical" for f in snap.get("findings", [])) else ("warning" if any(f["severity"] == "warning" for f in snap.get("findings", [])) else "healthy"),
            "hostname": str(hw.get("hostname") or ""),
            "source_protocol": f"api({snap.get('family', self.detected_family)})",
            "asset_source": "online",
            "components": components,
            "raw_fields": {"storage_family": snap.get("family", self.detected_family)},
        }


def open_storage_api(device: dict[str, Any], timeout: int = 25) -> StorageAPIClient:
    host = target_mgmt_ip(device, "redfish")
    port = int(device.get("api_port") or device.get("redfish_port") or 443)
    user = str(device.get("api_user") or device.get("redfish_user") or device.get("ssh_user") or "").strip()
    pwd = str(device.get("api_password") or device.get("redfish_password") or device.get("ssh_password") or "")
    family = str(device.get("storage_family") or "auto").strip().lower()
    return StorageAPIClient(
        host=host,
        port=port,
        username=user,
        password=pwd,
        family=family,
        verify_ssl=bool(device.get("verify_ssl", False)),
        timeout=timeout,
    )
