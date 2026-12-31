"""Import offline-collected hardware asset & component PN/SN inventories into customer devices.

Supported inputs (upload or local paths):
1. InspectTool asset export JSON (`{"assets": [...]}`).
2. Go single-file tool result `.zip` or `.json` (contains `device`, `items`, `overall`, optional `snapshot`).
3. Offline diagnostic bundles & logs parsed via `bundle_analyzer.parse_single_bundle`:
   H3C `.sds`, CF22000 `.zip`, Dell PowerStore `.tgz`, Dell TSR `.zip`, Inspur `onekeylog`, switch logs.
"""

from __future__ import annotations

import io
import json
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from app.services import bundle_analyzer, storage
from app.services.offline_tools import _infer_go_device_type

_PLACEHOLDER_SNS = {"", "-", "unknown", "none", "n/a", "na", "null", "to be filled by o.e.m.", "default string"}
_MAX_UPLOAD_BYTES = 250 * 1024 * 1024
_MAX_JSON_MEMBER_BYTES = 16 * 1024 * 1024


def _clean_sn(val: Any) -> str:
    s = str(val or "").strip()
    return "" if s.lower() in _PLACEHOLDER_SNS else s


def _norm_comp(c: dict[str, Any]) -> dict[str, str]:
    return {
        "category": str(c.get("category") or "其他部件").strip() or "其他部件",
        "slot": str(c.get("slot") or "").strip(),
        "name": str(c.get("name") or "").strip(),
        "manufacturer": str(c.get("manufacturer") or c.get("vendor") or "").strip(),
        "model": str(c.get("model") or "").strip(),
        "part_number": str(c.get("part_number") or c.get("pn") or "").strip(),
        "serial_number": str(c.get("serial_number") or c.get("sn") or "").strip(),
        "spec": str(c.get("spec") or "").strip(),
        "firmware": str(c.get("firmware") or "").strip(),
        "status": str(c.get("status") or "-").strip() or "-",
    }


def _extract_from_inspecttool_json(obj: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in (obj.get("assets") or []):
        if not isinstance(row, dict):
            continue
        asset = dict(row.get("asset_info") or {})
        comps = [_norm_comp(x) for x in (asset.get("components") or []) if isinstance(x, dict)]
        asset.setdefault("vendor", row.get("vendor", ""))
        asset.setdefault("model", row.get("model", ""))
        asset.setdefault("serial_number", row.get("serial_number", ""))
        asset["components"] = comps
        asset["asset_source"] = "offline_import"
        asset["source_protocol"] = str(asset.get("source_protocol") or "offline_json")
        asset["collected_at"] = str(asset.get("collected_at") or storage.now_iso())
        out.append({
            "name": str(row.get("name") or "").strip(),
            "ip": str(row.get("ip") or "").strip(),
            "bmc_ip": str(row.get("bmc_ip") or row.get("ip") or "").strip(),
            "device_type": str(row.get("device_type") or "server").strip(),
            "vendor": str(asset.get("vendor") or row.get("vendor") or "").strip(),
            "model": str(asset.get("model") or row.get("model") or "").strip(),
            "serial_number": str(asset.get("serial_number") or row.get("serial_number") or "").strip(),
            "location": str(row.get("location") or "").strip(),
            "role": str(row.get("role") or "").strip(),
            "asset_info": asset,
        })
    return out


def _extract_from_go_result(obj: dict[str, Any], source_name: str) -> dict[str, Any]:
    dev = obj.get("device") if isinstance(obj.get("device"), dict) else {}
    dtype = _infer_go_device_type(dev)
    ip = str(dev.get("ip") or dev.get("host") or "").strip()
    vendor = str(dev.get("vendor") or dev.get("manufacturer") or dev.get("family") or "").strip()
    model = str(dev.get("model") or dev.get("product_name") or "").strip()
    sn = str(dev.get("serial_number") or dev.get("service_tag") or dev.get("instance_uuid") or "").strip()
    fw = str(dev.get("bmc_version") or dev.get("firmware") or dev.get("firmware_version") or dev.get("os_version") or dev.get("version") or "").strip()
    bios = str(dev.get("bios_version") or "").strip()
    name = str(dev.get("name") or ip or source_name).strip()

    components: list[dict[str, str]] = []
    if vendor or model or sn:
        components.append(_norm_comp({
            "category": "主板/机箱",
            "slot": "System",
            "name": name,
            "manufacturer": vendor,
            "model": model,
            "part_number": str(dev.get("part_number") or ""),
            "serial_number": sn,
            "spec": str(dev.get("switch_type") or dev.get("role") or ""),
            "firmware": fw or bios,
            "status": str(obj.get("overall") or "-"),
        }))

    snap = obj.get("snapshot") if isinstance(obj.get("snapshot"), dict) else {}
    # Common Go tool snapshot collections containing PN/SN
    collection_defs = (
        ("cpus", "CPU"), ("processors", "CPU"),
        ("memory", "内存"), ("dimms", "内存"),
        ("drives", "硬盘"), ("disks", "硬盘"),
        ("controllers", "RAID/存储控制器"),
        ("nics", "网卡/FC HBA"), ("ports", "光模块/端口"), ("transceivers", "光模块/端口"), ("optical_dom", "光模块/端口"),
        ("psus", "电源"), ("power_supplies", "电源"),
        ("fans", "风扇"),
        ("pools", "存储池"),
    )
    for key, cat in collection_defs:
        arr = snap.get(key)
        if not isinstance(arr, list):
            continue
        for idx, it in enumerate(arr[:120], start=1):
            if not isinstance(it, dict):
                continue
            cap = it.get("capacity_gb") or it.get("capacity") or it.get("total_gb") or it.get("size_gb") or ""
            spec = str(cap) if not isinstance(cap, (int, float)) else f"{cap} GB"
            if it.get("media_type") or it.get("type"):
                spec = " / ".join(x for x in (spec, str(it.get("media_type") or it.get("type") or "")) if x)
            components.append(_norm_comp({
                "category": cat,
                "slot": str(it.get("slot") or it.get("id") or f"{key}{idx}"),
                "name": str(it.get("name") or it.get("slot") or f"{cat} {idx}"),
                "manufacturer": str(it.get("manufacturer") or it.get("vendor") or vendor),
                "model": str(it.get("model") or it.get("raid_level") or ""),
                "part_number": str(it.get("part_number") or it.get("pn") or ""),
                "serial_number": str(it.get("serial_number") or it.get("sn") or ""),
                "spec": spec,
                "firmware": str(it.get("firmware") or it.get("revision") or ""),
                "status": str(it.get("status") or it.get("health") or "-"),
            }))

    # Also capture explicit hardware asset components array if present in JSON
    if isinstance(obj.get("components"), list):
        for c in obj["components"][:200]:
            if isinstance(c, dict):
                components.append(_norm_comp(c))

    asset_info = {
        "vendor": vendor,
        "model": model,
        "serial_number": sn,
        "bios_version": bios,
        "bmc_version": fw,
        "os_or_firmware": fw,
        "hostname": str(dev.get("hostname") or "").strip(),
        "cpu_summary": "",
        "memory_summary": "",
        "disk_summary": f"共 {len(snap.get('drives') or [])} 块硬盘" if isinstance(snap.get("drives"), list) and snap.get("drives") else "",
        "nic_summary": "",
        "power_state": str(dev.get("power_state") or ""),
        "health_status": str(obj.get("overall") or ""),
        "source_protocol": f"offline_go_json({source_name})",
        "asset_source": "offline_import",
        "collected_at": str(obj.get("finished_at") or (obj.get("meta") or {}).get("finished_at") or storage.now_iso()),
        "components": components,
        "raw_fields": {"source_file": source_name},
    }
    return {
        "name": name,
        "ip": ip,
        "bmc_ip": ip,
        "device_type": dtype,
        "vendor": vendor,
        "model": model,
        "serial_number": sn,
        "location": str(dev.get("group") or "").strip(),
        "role": str(dev.get("role") or "").strip(),
        "asset_info": asset_info,
    }


def _extract_components_from_bundle_sections(rec: dict[str, Any]) -> list[dict[str, str]]:
    """Best-effort extract PN/SN component rows from parsed diagnostic bundle record."""
    comps: list[dict[str, str]] = []
    ai = rec.get("asset_info") if isinstance(rec.get("asset_info"), dict) else {}
    if isinstance(ai.get("components"), list) and ai["components"]:
        return [_norm_comp(c) for c in ai["components"] if isinstance(c, dict)]

    # Base device chassis row
    if rec.get("vendor") or rec.get("model") or rec.get("serial_number"):
        comps.append(_norm_comp({
            "category": "主板/机箱",
            "slot": "System",
            "name": str(rec.get("device_name") or "整机"),
            "manufacturer": str(rec.get("vendor") or ""),
            "model": str(rec.get("model") or ""),
            "part_number": str(ai.get("part_number") or (ai.get("raw_fields") or {}).get("part_number") or ""),
            "serial_number": str(rec.get("serial_number") or ""),
            "spec": "",
            "firmware": str(ai.get("bmc_version") or ai.get("bios_version") or ""),
            "status": str(rec.get("status") or "-"),
        }))

    # Parse structured PN/SN key-value lines inside section contents (e.g. H3C .sds FRU/INV/drives)
    pn_re = re.compile(r"(?:part\s*number|part\s*no|pn|bom\s*id|fru\s*pn)\s*[:=]\s*([A-Za-z0-9._-]+)", re.I)
    sn_re = re.compile(r"(?:serial\s*number|serial\s*no|service\s*tag|sn)\s*[:=]\s*([A-Za-z0-9._-]+)", re.I)
    model_re = re.compile(r"(?:product\s*name|model)\s*[:=]\s*([^\r\n,;]+)", re.I)
    seen: set[tuple[str, str, str]] = set()
    for tool_run in (rec.get("tool_runs") or []):
        for cmd in (tool_run.get("commands") or []):
            text = str(cmd.get("output") or "")
            if not text or len(text) > 500_000:
                continue
            cname = str(cmd.get("name") or "")
            low_cat = str(cmd.get("category") or "").lower()
            cat = "其他部件"
            if any(k in low_cat or k in cname.lower() for k in ("cpu", "proc")):
                cat = "CPU"
            elif any(k in low_cat or k in cname.lower() for k in ("mem", "dimm")):
                cat = "内存"
            elif any(k in low_cat or k in cname.lower() for k in ("disk", "drive", "storage", "raid")):
                cat = "硬盘"
            elif any(k in low_cat or k in cname.lower() for k in ("power", "psu")):
                cat = "电源"
            elif "fan" in low_cat or "fan" in cname.lower():
                cat = "风扇"
            elif any(k in low_cat or k in cname.lower() for k in ("nic", "net", "port", "optic")):
                cat = "网卡/FC HBA"
            elif any(k in low_cat or k in cname.lower() for k in ("fru", "board", "chassis", "sys")):
                cat = "主板/机箱"

            # Scan blank-line or dashed blocks that contain a PN or SN
            blocks = re.split(r"(?:\r?\n\s*\r?\n|\r?\n-{4,}\r?\n)", text)
            for blk in blocks[:120]:
                m_pn = pn_re.search(blk)
                m_sn = sn_re.search(blk)
                if not (m_pn or m_sn):
                    continue
                pn = m_pn.group(1).strip() if m_pn else ""
                sn = _clean_sn(m_sn.group(1) if m_sn else "")
                if not pn and not sn:
                    continue
                m_mod = model_re.search(blk)
                mod = m_mod.group(1).strip()[:64] if m_mod else ""
                sig = (cat, pn, sn)
                if sig in seen:
                    continue
                seen.add(sig)
                comps.append(_norm_comp({
                    "category": cat,
                    "slot": "",
                    "name": cname[:48] or cat,
                    "manufacturer": str(rec.get("vendor") or ""),
                    "model": mod,
                    "part_number": pn,
                    "serial_number": sn,
                    "spec": "",
                    "firmware": "",
                    "status": "在位",
                }))
    return comps[:300]


def _extract_from_path(path: Path) -> list[dict[str, Any]]:
    name = path.name
    low = name.lower()
    extracted: list[dict[str, Any]] = []

    if low.endswith(".json"):
        obj = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        if isinstance(obj, dict) and isinstance(obj.get("assets"), list):
            return _extract_from_inspecttool_json(obj)
        if isinstance(obj, dict) and isinstance(obj.get("device"), dict) and "items" in obj:
            return [_extract_from_go_result(obj, name)]
        if isinstance(obj, list):
            for i, el in enumerate(obj, 1):
                if isinstance(el, dict) and isinstance(el.get("device"), dict) and "items" in el:
                    extracted.append(_extract_from_go_result(el, f"{name}#{i}"))
            if extracted:
                return extracted

    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                for info in sorted(zf.infolist(), key=lambda x: x.filename):
                    if info.is_dir() or info.file_size > _MAX_JSON_MEMBER_BYTES:
                        continue
                    norm = info.filename.replace("\\", "/")
                    parts = [p for p in norm.split("/") if p]
                    if not parts or "__MACOSX" in parts or "raw" in parts:
                        continue
                    base = parts[-1]
                    if not base.lower().endswith(".json") or base.lower() == "batch.json":
                        continue
                    try:
                        obj = json.loads(zf.read(info).decode("utf-8-sig"))
                    except Exception:
                        continue
                    if isinstance(obj, dict) and isinstance(obj.get("assets"), list):
                        extracted.extend(_extract_from_inspecttool_json(obj))
                    elif isinstance(obj, dict) and isinstance(obj.get("device"), dict) and "items" in obj:
                        extracted.append(_extract_from_go_result(obj, base))
            if extracted:
                return extracted
        except zipfile.BadZipFile:
            pass

    # Fallback: parse as offline diagnostic bundle (H3C .sds, CF22000, PowerStore, TSR, switch logs)
    records = bundle_analyzer.parse_single_bundle(path)
    for rec in records:
        if rec.get("status") == "failed" and rec.get("source_format") == "encrypted_or_binary":
            continue
        ai = dict(rec.get("asset_info") or {})
        comps = _extract_components_from_bundle_sections(rec)
        asset_info = {
            **ai,
            "vendor": str(ai.get("vendor") or rec.get("vendor") or "").strip(),
            "model": str(ai.get("model") or rec.get("model") or "").strip(),
            "serial_number": str(ai.get("serial_number") or rec.get("serial_number") or "").strip(),
            "source_protocol": f"offline_bundle({rec.get('source_format') or 'bundle'})",
            "asset_source": "offline_import",
            "collected_at": str(ai.get("collected_at") or storage.now_iso()),
            "components": comps,
            "raw_fields": {**(ai.get("raw_fields") or {}), "source_file": name},
        }
        extracted.append({
            "name": str(rec.get("device_name") or "").strip(),
            "ip": str(rec.get("ip") or "").strip() if rec.get("ip") != "-" else "",
            "bmc_ip": str(rec.get("bmc_ip") or (rec.get("ip") if rec.get("ip") != "-" else "") or "").strip(),
            "device_type": str(rec.get("device_type") or "server").strip(),
            "vendor": asset_info["vendor"],
            "model": asset_info["model"],
            "serial_number": asset_info["serial_number"],
            "location": str(rec.get("location") or "").strip(),
            "role": str(rec.get("role") or "").strip(),
            "asset_info": asset_info,
        })
    return extracted


def _apply_extracted_assets(
    customer_name: str,
    extracted: list[dict[str, Any]],
    *,
    create_missing: bool = True,
) -> dict[str, Any]:
    safe_customer = storage.ensure_customer_exists(customer_name)
    existing = storage.list_devices(safe_customer)

    by_ip: dict[str, dict[str, Any]] = {}
    by_sn: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for d in existing:
        for k in ("bmc_ip", "ip"):
            val = str(d.get(k) or "").strip()
            if val and val != "-":
                by_ip[val] = d
        sn = _clean_sn(d.get("serial_number"))
        if sn:
            by_sn[sn.lower()] = d
        nm = str(d.get("name") or "").strip().lower()
        if nm:
            by_name[nm] = d

    updated = 0
    created = 0
    skipped = 0
    total_components = 0
    details: list[dict[str, Any]] = []

    for item in extracted:
        asset_info = item["asset_info"]
        comps = asset_info.get("components") or []
        ip_cands = [str(item.get("bmc_ip") or "").strip(), str(item.get("ip") or "").strip()]
        sn_cand = _clean_sn(item.get("serial_number") or asset_info.get("serial_number"))
        name_cand = str(item.get("name") or "").strip()

        matched = None
        for ip_v in ip_cands:
            if ip_v and ip_v in by_ip:
                matched = by_ip[ip_v]
                break
        if matched is None and sn_cand and sn_cand.lower() in by_sn:
            matched = by_sn[sn_cand.lower()]
        if matched is None and name_cand and name_cand.lower() in by_name:
            matched = by_name[name_cand.lower()]

        if matched is not None:
            storage.merge_device_asset(safe_customer, matched["id"], asset_info)
            updated += 1
            total_components += len(comps)
            details.append({"action": "updated", "name": matched["name"], "ip": matched.get("bmc_ip") or matched.get("ip", ""), "components": len(comps)})
        elif create_missing and (name_cand or any(ip_cands) or sn_cand):
            new_dev = storage.add_device(safe_customer, {
                "name": name_cand or next((x for x in ip_cands if x), sn_cand),
                "ip": item.get("ip") or "",
                "bmc_ip": item.get("bmc_ip") or item.get("ip") or "",
                "device_type": item.get("device_type") or "server",
                "vendor": item.get("vendor") or "通用",
                "model": item.get("model") or "",
                "serial_number": sn_cand,
                "location": item.get("location") or "",
                "role": item.get("role") or "",
            })
            storage.merge_device_asset(safe_customer, new_dev["id"], asset_info)
            for ip_v in ip_cands:
                if ip_v:
                    by_ip[ip_v] = new_dev
            if sn_cand:
                by_sn[sn_cand.lower()] = new_dev
            by_name[new_dev["name"].lower()] = new_dev
            created += 1
            total_components += len(comps)
            details.append({"action": "created", "name": new_dev["name"], "ip": new_dev.get("bmc_ip") or new_dev.get("ip", ""), "components": len(comps)})
        else:
            skipped += 1
            details.append({"action": "skipped", "name": name_cand or "-", "ip": next((x for x in ip_cands if x), "-"), "components": len(comps)})

    return {
        "customer_name": safe_customer,
        "parsed_count": len(extracted),
        "updated": updated,
        "created": created,
        "skipped": skipped,
        "total_components": total_components,
        "details": details[:200],
    }


def import_offline_assets_files(
    customer_name: str,
    files: list[tuple[str, bytes]],
    *,
    create_missing: bool = True,
) -> dict[str, Any]:
    if not files:
        raise ValueError("请至少选择一个离线资产文件")
    total_bytes = sum(len(data) for _, data in files)
    if total_bytes > _MAX_UPLOAD_BYTES:
        raise ValueError("上传文件总大小超过 250 MB 上限")

    extracted: list[dict[str, Any]] = []
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="inspecttool_offasset_") as td:
        tdir = Path(td)
        for idx, (fname, data) in enumerate(files, start=1):
            if not data:
                continue
            safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(fname or f"file_{idx}").name).strip(". ") or f"file_{idx}"
            fpath = tdir / f"{idx:02d}_{safe_name}"
            fpath.write_bytes(data)
            try:
                extracted.extend(_extract_from_path(fpath))
            except Exception as exc:
                errors.append(f"{fname}: {exc}")

    if not extracted:
        raise ValueError("未从上传文件中解析出有效的设备资产信息" + (f"（{'；'.join(errors[:5])}）" if errors else ""))
    res = _apply_extracted_assets(customer_name, extracted, create_missing=create_missing)
    res["errors"] = errors
    return res


def import_offline_assets_local_paths(
    customer_name: str,
    raw_paths: list[str],
    *,
    create_missing: bool = True,
) -> dict[str, Any]:
    expanded = bundle_analyzer._expand_input_paths(raw_paths)
    if not expanded:
        raise ValueError("未找到可解析的本地文件或目录")
    extracted: list[dict[str, Any]] = []
    errors: list[str] = []
    for p in expanded[:200]:
        try:
            extracted.extend(_extract_from_path(p))
        except Exception as exc:
            errors.append(f"{p.name}: {exc}")
    if not extracted:
        raise ValueError("未从指定本地路径中解析出有效的设备资产信息" + (f"（{'；'.join(errors[:5])}）" if errors else ""))
    res = _apply_extracted_assets(customer_name, extracted, create_missing=create_missing)
    res["errors"] = errors
    return res
