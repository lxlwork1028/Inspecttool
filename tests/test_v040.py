"""Focused tests for v0.4.0 features: offline tools JSON export, MD layout studio, ignore rules, 15d merge, 30d archive, customer backup & admin-password delete, branding, and API docs."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app import config
from app.services import (
    analyzer,
    auth,
    excel_service,
    report_layout,
    security,
    storage,
    tool_registry,
)

# Valid 1x1 PNG bytes
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    sys_dir = data_dir / "_system"
    tools_dir = data_dir / "inspect" / "tools"
    log_dir = tmp_path / "log"
    tpl_dir = tmp_path / "templates"

    for mod in (config, storage, tool_registry, analyzer, excel_service):
        if hasattr(mod, "DATA_DIR"):
            monkeypatch.setattr(mod, "DATA_DIR", data_dir)
        if hasattr(mod, "SYSTEM_DATA_DIR"):
            monkeypatch.setattr(mod, "SYSTEM_DATA_DIR", sys_dir)
        if hasattr(mod, "TOOLS_DIR"):
            monkeypatch.setattr(mod, "TOOLS_DIR", tools_dir)
        if hasattr(mod, "LOG_DIR"):
            monkeypatch.setattr(mod, "LOG_DIR", log_dir)
        if hasattr(mod, "TEMPLATES_DIR"):
            monkeypatch.setattr(mod, "TEMPLATES_DIR", tpl_dir)
        if hasattr(mod, "CUSTOMERS_FILE"):
            monkeypatch.setattr(mod, "CUSTOMERS_FILE", sys_dir / "customers.json")
        if hasattr(mod, "SETTINGS_FILE"):
            monkeypatch.setattr(mod, "SETTINGS_FILE", sys_dir / "settings.json")
        if hasattr(mod, "USERS_FILE"):
            monkeypatch.setattr(mod, "USERS_FILE", sys_dir / "users.json")
        if hasattr(mod, "OFFLINE_TOOLS_FILE"):
            monkeypatch.setattr(mod, "OFFLINE_TOOLS_FILE", sys_dir / "offline_tools.json")
        if hasattr(mod, "REPORT_PRESETS_FILE"):
            monkeypatch.setattr(mod, "REPORT_PRESETS_FILE", sys_dir / "report_presets.json")
        if hasattr(mod, "MASTER_KEY_FILE"):
            monkeypatch.setattr(mod, "MASTER_KEY_FILE", sys_dir / ".master.key")
        if hasattr(mod, "EXCEL_TEMPLATE_FILE"):
            monkeypatch.setattr(mod, "EXCEL_TEMPLATE_FILE", tpl_dir / "device_import_template.xlsx")

    security.reset_key_cache()
    auth.reset_sessions()
    config.ensure_base_dirs()
    auth.ensure_users_initialized()
    tool_registry.ensure_default_presets(overwrite=True)
    return tmp_path


def _admin_client() -> TestClient:
    from app.main import app

    c = TestClient(app)
    r = c.post("/api/auth/setup", json={"password": "AdminSecretPassword!"})
    assert r.status_code == 200, r.text
    return c


def test_offline_tools_catalog_and_native_json_exports(isolated_env: Path):
    client = _admin_client()
    res = client.get("/api/offline-tools")
    assert res.status_code == 200
    ids = [t["id"] for t in res.json()["tools"]]
    assert ids == ["srv_inspect_tool", "storage_inspect_tool", "sw_inspect_tool", "vmware_inspect_tool"]
    assert "MDmerge" not in ids

    # Old portable kit endpoints must be gone
    assert client.get("/api/diag/portable-runtime").status_code == 404
    assert client.post("/api/diag/export-portable-kit", json={}).status_code == 404

    # Create mixed devices
    client.post("/api/customers", json={"name": "离线导出客户"}).raise_for_status()
    storage.batch_add_or_upsert_devices("离线导出客户", [
        {"name": "SRV-1", "bmc_ip": "10.0.1.10", "device_type": "server", "vendor": "Dell", "redfish_user": "root", "redfish_password": "SrvPwd!", "location": "机房A"},
        {"name": "STO-1", "bmc_ip": "10.0.2.10", "device_type": "storage", "storage_family": "dell_unity", "api_user": "admin", "api_password": "StoPwd!", "location": "机房A"},
        {"name": "SW-1", "ip": "10.0.3.10", "device_type": "switch", "vendor": "华为/超聚变", "ssh_user": "ops", "ssh_password": "SwPwd!", "ssh_enable_password": "EnPwd!", "location": "核心"},
        {"name": "VC-1", "ip": "10.0.4.10", "device_type": "virtualization", "role": "vCenter 8", "redfish_user": "administrator@vsphere.local", "redfish_password": "VcPwd!"},
    ])

    # Default export omits passwords
    srv_no_pwd = client.get("/api/customers/离线导出客户/offline-tools/srv_inspect_tool/export-devices").json()
    assert len(srv_no_pwd) == 1 and srv_no_pwd[0]["ip"] == "10.0.1.10" and srv_no_pwd[0]["vendor"] == "dell" and srv_no_pwd[0]["password"] == ""

    # Plaintext password export for controlled USB
    srv_pwd = client.get("/api/customers/离线导出客户/offline-tools/srv_inspect_tool/export-devices?include_passwords=true").json()
    assert srv_pwd[0]["password"] == "SrvPwd!"

    sto_json = client.get("/api/customers/离线导出客户/offline-tools/storage_inspect_tool/export-devices?include_passwords=true").json()
    assert sto_json[0]["host"] == "10.0.2.10" and sto_json[0]["family"] == "dell_unity" and sto_json[0]["password"] == "StoPwd!"

    sw_json = client.get("/api/customers/离线导出客户/offline-tools/sw_inspect_tool/export-devices?include_passwords=true").json()
    assert sw_json[0]["vendor"] == "huawei" and sw_json[0]["switch_type"] == "network" and sw_json[0]["enable_pass"] == "EnPwd!"

    vc_json = client.get("/api/customers/离线导出客户/offline-tools/vmware_inspect_tool/export-devices?include_passwords=true").json()
    assert vc_json[0]["role"] == "vcenter" and vc_json[0]["password"] == "VcPwd!"


def test_merge_15day_limit_and_30day_archive(isolated_env: Path):
    client = _admin_client()
    client.post("/api/customers", json={"name": "归档测试客户"}).raise_for_status()

    b_old = config.customer_log_dir("归档测试客户", "2026-11-01", "09-00-00")
    b_mid = config.customer_log_dir("归档测试客户", "2026-12-10", "09-00-00")
    b_new = config.customer_log_dir("归档测试客户", "2026-12-28", "10-00-00")
    for bd in (b_old, b_mid, b_new):
        bd.mkdir(parents=True)
        (bd / "srv_1.json").write_text(json.dumps({
            "device_id": "d1", "device_name": "SRV-A", "ip": "10.2.0.1", "bmc_ip": "10.2.0.1",
            "device_type": "server", "vendor": "Dell", "status": "success",
            "tool_runs": [{"protocol": "redfish", "commands": [{
                "command_id": "sys", "name": "系统", "category": "system", "protocol": "redfish", "ok": True,
                "structured": {"@odata.id": "/redfish/v1/Systems/1", "Status": {"Health": "OK"}},
            }]}],
        }), encoding="utf-8")

    # 18 days apart -> MUST be rejected (max 15 days)
    r_fail = client.post("/api/reports/analyze", json={
        "customer_name": "归档测试客户",
        "batches": [
            {"date_str": "2026-12-10", "time_str": "09-00-00"},
            {"date_str": "2026-12-28", "time_str": "10-00-00"},
        ],
        "use_ai": False,
    })
    assert r_fail.status_code == 400 and "15 天" in r_fail.json()["detail"]

    # Create an old report (> 30 days ago) and a recent report
    old_date = (datetime.now() - timedelta(days=45)).strftime("%Y-%m-%d")
    old_rep_dir = config.customer_report_dir("归档测试客户", old_date)
    old_rep_dir.mkdir(parents=True)
    (old_rep_dir / "old.json").write_text(json.dumps({"title": "旧报告"}), encoding="utf-8")
    (old_rep_dir / "old.md").write_text("# 旧报告", encoding="utf-8")

    old_log_dir = config.customer_log_dir("归档测试客户", old_date, "08-00-00")
    old_log_dir.mkdir(parents=True)
    (old_log_dir / "a.txt").write_text("old", encoding="utf-8")

    r_arch = client.post("/api/customers/归档测试客户/archive", json={"days": 30})
    assert r_arch.status_code == 200
    assert r_arch.json()["archived_runs"] >= 1 and r_arch.json()["archived_reports"] == 1

    # Hidden by default, visible when include_archived=true
    active_reps = client.get("/api/customers/归档测试客户/reports").json()["reports"]
    all_reps = client.get("/api/customers/归档测试客户/reports?include_archived=true").json()["reports"]
    assert not any(r["title"] == "旧报告" for r in active_reps)
    assert any(r["title"] == "旧报告" and r["archived"] for r in all_reps)

    active_logs = client.get("/api/customers/归档测试客户/logs").json()["runs"]
    all_logs = client.get("/api/customers/归档测试客户/logs?include_archived=true").json()["runs"]
    assert not any(r["date_str"] == old_date for r in active_logs)
    assert any(r["date_str"] == old_date and r["archived"] for r in all_logs)


def test_md_layout_studio_ignore_rules_and_manual_healthy_report(isolated_env: Path):
    client = _admin_client()
    client.post("/api/customers", json={"name": "排版客户"}).raise_for_status()
    storage.batch_add_or_upsert_devices("排版客户", [
        {"name": "SRV-01", "bmc_ip": "10.3.0.1", "device_type": "server", "vendor": "Dell", "model": "R750", "serial_number": "SN-01"},
    ])

    # Create inspection log with 1 Critical anomaly
    bd = config.customer_log_dir("排版客户", "2026-12-30", "11-00-00")
    bd.mkdir(parents=True)
    (bd / "srv1.json").write_text(json.dumps({
        "device_id": "d1", "device_name": "SRV-01", "ip": "10.3.0.1", "bmc_ip": "10.3.0.1",
        "device_type": "server", "vendor": "Dell", "model": "R750", "serial_number": "SN-01", "status": "success",
        "tool_runs": [{"protocol": "redfish", "commands": [{
            "command_id": "psu", "name": "电源", "category": "power", "protocol": "redfish", "ok": True,
            "structured": {"@odata.id": "/redfish/v1/Chassis/1/Power", "PowerSupplies": [{"Name": "PSU2", "Status": {"Health": "Critical"}}]},
        }]}],
    }, ensure_ascii=False), encoding="utf-8")

    rep = client.post("/api/reports/analyze", json={
        "customer_name": "排版客户", "date_str": "2026-12-30", "time_str": "11-00-00", "use_ai": False,
    }).json()["report"]
    assert rep["stats"]["critical"] == 1

    # Open detail & check presets
    presets = client.get("/api/reports/presets").json()["presets"]
    assert len(presets) == 4
    compact = next(p["layout"] for p in presets if p["id"] == "compact")

    detail = client.get("/api/customers/排版客户/reports/detail", params={"path": rep["json_file"]}).json()
    aid = detail["data"]["anomalies"][0]["id"]

    # Mark anomaly as false_positive + save compact layout (no device_details, appendix mode)
    saved = client.post("/api/reports/save-layout", json={
        "customer_name": "排版客户",
        "path": rep["json_file"],
        "reviewer_name": "王总",
        "layout": compact,
        "generate_docx": True,
        "anomalies_updates": [{"id": aid, "ignored": True, "ignore_type": "false_positive", "ignore_reason": "PSU2 未接市电"}],
        "recommendation_items": [
            {"id": "r1", "text": "保留建议A", "ignored": False},
            {"id": "r2", "text": "隐藏建议B", "ignored": True},
        ],
    }).json()
    assert saved["data"]["stats"]["critical"] == 0
    assert saved["data"]["stats"]["healthy"] == 1
    assert saved["data"]["stats"]["false_positive_issues"] == 1
    assert "已确认忽略 / 误报项说明" in saved["markdown"]
    assert "PSU2 未接市电" in saved["markdown"]
    assert "保留建议A" in saved["markdown"] and "隐藏建议B" not in saved["markdown"]
    assert "设备详细信息" not in saved["markdown"]

    doc = Document(str(analyzer.resolve_report_file("排版客户", saved["docx_file"])))
    full_doc = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    assert "已确认忽略 / 误报项说明" in full_doc
    assert "王总" in full_doc
    assert "隐藏建议B" not in full_doc

    # Switch to hidden mode -> appendix removed
    compact_hidden = json.loads(json.dumps(compact))
    for m in compact_hidden["modules"]:
        if m["id"] == "anomalies":
            m["options"]["show_ignored"] = "hidden"
    saved_h = client.post("/api/reports/save-layout", json={
        "customer_name": "排版客户", "path": rep["json_file"], "layout": compact_hidden,
    }).json()
    assert "已确认忽略 / 误报项说明" not in saved_h["markdown"]

    # Persistent customer ignore rule auto-applies on next report generation
    r_rule = client.post("/api/customers/排版客户/ignore-rules", json={
        "scope": "device", "device_name": "SRV-01", "ip": "10.3.0.1", "category": "power",
        "keyword": "PSU2", "ignore_type": "ignored", "reason": "长期单路供电豁免",
    })
    assert r_rule.status_code == 200
    rep2 = client.post("/api/reports/analyze", json={
        "customer_name": "排版客户", "date_str": "2026-12-30", "time_str": "11-00-00", "use_ai": False,
    }).json()["report"]
    assert rep2["stats"]["critical"] == 0 and rep2["stats"]["ignored_issues"] == 1

    # Save custom preset & delete it
    cp = client.post("/api/reports/presets", json={"name": "我的月报模版", "layout": compact}).json()["preset"]
    assert client.delete(f"/api/reports/presets/{cp['id']}").status_code == 200

    # Manual healthy MD report persists and is ready for Layout Studio
    man = client.post("/api/customers/排版客户/reports/manual-template", json={}).json()["report"]
    assert man["source"] == "manual_template" and man["stats"]["healthy"] == 1 and man["stats"]["critical"] == 0
    assert man["json_file"] and man["md_file"] and man["docx_file"]


def test_customer_maintenance_backup_delete_and_branding_and_docs(isolated_env: Path):
    client = _admin_client()

    # Create customer with maintenance period
    rc = client.post("/api/customers", json={
        "name": "维保客户",
        "maintenance_start": "2026-01-01",
        "maintenance_end": "2027-01-15",
    })
    assert rc.status_code == 200, rc.text
    c_item = rc.json()["customer"]
    assert c_item["maintenance_start"] == "2026-01-01" and c_item["maintenance_end"] == "2027-01-15"
    assert c_item["maintenance_status"] in {"active", "expiring"}

    # Full backup ZIP export
    rb = client.get("/api/customers/维保客户/export-all")
    assert rb.status_code == 200 and rb.content[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(rb.content), "r") as zf:
        names = zf.namelist()
        assert "customer_info.json" in names and "README.txt" in names
        assert "data/维保客户/device_list.json" in names

    # Delete requires admin password
    assert client.post("/api/customers/维保客户/delete", json={"admin_password": "WrongPassword"}).status_code == 403
    assert client.delete("/api/customers/维保客户").status_code == 400
    assert client.get("/api/customers").json()["customers"]  # Still exists!
    assert client.post("/api/customers/维保客户/delete", json={"admin_password": "AdminSecretPassword!", "delete_logs": True}).status_code == 200
    assert client.get("/api/customers").json()["customers"] == []

    # Branding: custom title & PNG logo (reject SVG)
    r_svg = client.post("/api/settings/logo", files={"file": ("evil.svg", b"<svg></svg>", "image/svg+xml")})
    assert r_svg.status_code == 400
    r_png = client.post("/api/settings/logo", files={"file": ("logo.png", _TINY_PNG, "image/png")})
    assert r_png.status_code == 200
    assert client.get("/api/brand/logo").status_code == 200

    cfg = storage.load_settings()
    cfg.app_title = "我的运维中心"
    cfg.app_subtitle = "内部巡检平台"
    storage.save_settings(cfg)
    brand = client.get("/api/brand").json()
    assert brand["app_title"] == "我的运维中心" and brand["has_logo"] is True

    assert client.delete("/api/settings/logo").status_code == 200
    assert client.get("/api/brand/logo").status_code == 404

    # API Reference handbook endpoint & help?doc=api
    api_doc = client.get("/api/docs/api-reference").json()["content"]
    assert "DSP2046" in api_doc and "PowerStore" in api_doc and "OceanStor" in api_doc
    help_api = client.get("/api/help?doc=api").json()["content"]
    assert "DSP0266" in help_api


def test_go_tool_result_zip_import_and_md_first_docx_on_demand(isolated_env: Path):
    client = _admin_client()
    client.post("/api/customers", json={"name": "回传客户"}).raise_for_status()

    # Build a ZIP containing batch.json + srv_inspect_tool JSON + storage_inspect_tool JSON
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("batch.json", json.dumps({"id": "20261231_090000", "date": "2026-12-31"}))
        zf.writestr("10.10.1.5_SRVSN1.json", json.dumps({
            "device": {
                "name": "SRV-GO-01",
                "ip": "10.10.1.5",
                "vendor": "dell",
                "model": "PowerEdge R750",
                "service_tag": "SRVSN1",
                "protocol": "redfish",
                "group": "机房1",
            },
            "overall": "critical",
            "findings": [
                {"level": "critical", "item": "power", "component": "PSU1", "message": "PSU1 掉电", "suggestion": "检查供电"},
            ],
            "items": [
                {"name": "power", "title": "电源", "status": "critical", "findings": [
                    {"level": "critical", "item": "power", "component": "PSU1", "message": "PSU1 掉电", "suggestion": "检查供电"},
                ]},
            ],
        }, ensure_ascii=False))
        zf.writestr("10.10.2.8_STOSN2.json", json.dumps({
            "device": {
                "id": "sto_1",
                "name": "STO-GO-01",
                "host": "10.10.2.8",
                "family": "dell_unity",
                "vendor": "Dell",
                "model": "Unity XT 480",
                "serial_number": "STOSN2",
            },
            "overall": "ok",
            "items": [
                {"name": "pools", "title": "存储池", "status": "ok", "summary": "Pool-A 正常"},
            ],
            "snapshot": {
                "pools": [{"name": "Pool-A", "raid_level": "RAID5", "total_gb": 1000, "used_pct": 42.5, "status": "OK"}],
            },
        }, ensure_ascii=False))

    r_imp = client.post(
        "/api/customers/回传客户/offline-tools/import-result-zip",
        files={"file": ("go_results.zip", zbuf.getvalue(), "application/zip")},
        data={"auto_report": "true", "inspector_name": "赵工"},
    )
    assert r_imp.status_code == 200, r_imp.text
    res = r_imp.json()
    assert res["parsed_count"] == 2
    rep = res["report"]
    # MD-first workflow: no .docx written eagerly yet!
    assert rep["docx_file"] == "" and rep["md_file"] and rep["json_file"]
    assert rep["stats"]["critical"] == 1 and rep["stats"]["healthy"] == 1

    # Shows up as an inspection log run
    logs = client.get("/api/customers/回传客户/logs").json()["runs"]
    assert any(r["source"] == "go_tool_import" and r["total"] == 2 for r in logs)

    # Enters Report Studio detail cleanly with storage pool preserved
    detail = client.get("/api/customers/回传客户/reports/detail", params={"path": rep["json_file"]}).json()
    assert "PSU1 掉电" in detail["markdown"]
    assert "Pool-A" in detail["markdown"]

    # Word (.docx) generated on demand via download endpoint
    expected_docx = rep["json_file"][:-5] + ".docx"
    dl = client.get("/api/customers/回传客户/reports/download", params={"path": expected_docx})
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    doc = Document(io.BytesIO(dl.content))
    txt = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(c.text for t in doc.tables for row in t.rows for c in row.cells)
    assert "SRV-GO-01" in txt and "STO-GO-01" in txt and "Pool-A" in txt and "PSU1 掉电" in txt

