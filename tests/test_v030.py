"""Focused tests for v0.3.0 features (auth/RBAC, encryption, connectivity, merge reports) and L1-L18 fixes."""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pydantic import ValidationError

from app import config
from app.models import DeviceUpdate, ScanRequest
from app.services import (
    analyzer,
    auth,
    connectivity,
    excel_service,
    inspector,
    report_generator,
    scanner,
    security,
    storage,
    tool_registry,
)
from app.services.protocols import base as proto_base
from app.services.protocols import ipmi_client, redfish_client, ssh_client


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    sys_dir = data_dir / "_system"
    tools_dir = data_dir / "inspect" / "tools"
    log_dir = tmp_path / "log"
    tpl_dir = tmp_path / "templates"

    for mod in (config, storage, tool_registry, inspector, analyzer, excel_service, report_generator):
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
        if hasattr(mod, "MASTER_KEY_FILE"):
            monkeypatch.setattr(mod, "MASTER_KEY_FILE", sys_dir / ".master.key")
        if hasattr(mod, "INSTANCE_LOCK_FILE"):
            monkeypatch.setattr(mod, "INSTANCE_LOCK_FILE", sys_dir / ".instance.lock")
        if hasattr(mod, "EXCEL_TEMPLATE_FILE"):
            monkeypatch.setattr(mod, "EXCEL_TEMPLATE_FILE", tpl_dir / "device_import_template.xlsx")
        if hasattr(mod, "WORD_TEMPLATE_FILE"):
            monkeypatch.setattr(mod, "WORD_TEMPLATE_FILE", tpl_dir / "inspection_report_template.docx")

    security.reset_key_cache()
    auth.reset_sessions()
    config.ensure_base_dirs()
    auth.ensure_users_initialized()
    tool_registry.ensure_default_presets(overwrite=True)
    excel_service.generate_device_template()
    report_generator.generate_word_template()
    return tmp_path


def _make_admin_client() -> TestClient:
    from app.main import app

    c = TestClient(app)
    r = c.post("/api/auth/setup", json={"password": "StrongAdminPassword!"})
    assert r.status_code == 200, r.text
    return c


def test_auth_setup_rbac_and_customer_isolation(isolated_env: Path):
    from app.main import app

    unauth = TestClient(app)
    st = unauth.get("/api/auth/status").json()
    assert st["setup_required"] is True and st["authenticated"] is False
    assert unauth.get("/api/customers").status_code == 403

    admin = _make_admin_client()
    assert admin.get("/api/auth/status").json()["setup_required"] is False
    # Second setup attempt must fail
    assert admin.post("/api/auth/setup", json={"password": "AnotherPassword!"}).status_code == 400

    # Create two customers
    assert admin.post("/api/customers", json={"name": "客户A"}).status_code == 200
    assert admin.post("/api/customers", json={"name": "客户B"}).status_code == 200

    # Create operator restricted to 客户A, allowed to inspect, NOT allowed to delete
    r_op = admin.post("/api/users", json={
        "username": "op_a",
        "display_name": "操作员A",
        "password": "OperatorPassword1!",
        "role": "operator",
        "allowed_customers": ["客户A"],
        "can_inspect": True,
        "can_delete": False,
    })
    assert r_op.status_code == 200, r_op.text

    # Verify bcrypt hash in users.json (plaintext never stored!)
    users_disk = config.USERS_FILE.read_text(encoding="utf-8")
    assert "StrongAdminPassword!" not in users_disk
    assert "OperatorPassword1!" not in users_disk
    assert "$2b$" in users_disk

    op = TestClient(app)
    assert op.post("/api/auth/login", json={"username": "op_a", "password": "wrong"}).status_code == 401
    assert op.post("/api/auth/login", json={"username": "op_a", "password": "OperatorPassword1!"}).status_code == 200
    custs = [c["name"] for c in op.get("/api/customers").json()["customers"]]
    assert custs == ["客户A"]
    assert op.get("/api/customers/客户B/devices").status_code == 403
    assert op.delete("/api/customers/客户A").status_code == 403
    assert op.get("/api/users").status_code == 403

    # Verify viewer is read-only
    admin.post("/api/users", json={
        "username": "viewer_a",
        "password": "ViewerPassword1!",
        "role": "viewer",
        "allowed_customers": ["客户A"],
    })
    vw = TestClient(app)
    assert vw.post("/api/auth/login", json={"username": "viewer_a", "password": "ViewerPassword1!"}).status_code == 200
    assert vw.get("/api/customers/客户A/devices").status_code == 200
    assert vw.post("/api/customers/客户A/devices", json={"name": "D1", "bmc_ip": "10.0.0.1"}).status_code == 403

    # Verify help endpoint serves docs/HELP.md
    help_res = vw.get("/api/help")
    assert help_res.status_code == 200 and "InspectTool" in help_res.json()["content"]


def test_device_secret_encryption_and_allowlist(isolated_env: Path):
    storage.create_customer("加密客户")
    dev = storage.add_device("加密客户", {
        "name": "SRV-ENC-01",
        "bmc_ip": "10.10.10.10",
        "device_type": "server",
        "redfish_user": "root",
        "redfish_password": "UltraSecretBmcPassword!",
        "ssh_password": "UltraSecretSshPassword!",
    })
    disk_text = config.customer_device_file("加密客户").read_text(encoding="utf-8")
    assert "UltraSecretBmcPassword!" not in disk_text
    assert "UltraSecretSshPassword!" not in disk_text
    assert "enc:v1:" in disk_text

    # Transparent decryption on load
    reloaded = storage.list_devices("加密客户")[0]
    assert reloaded["redfish_password"] == "UltraSecretBmcPassword!"
    assert reloaded["ssh_password"] == "UltraSecretSshPassword!"

    # L18: update_device must reject/ignore non-editable fields like id / created_at
    orig_id = dev["id"]
    orig_created = dev["created_at"]
    updated = storage.update_device("加密客户", orig_id, {
        "id": "hacked_id",
        "created_at": "1999-01-01 00:00:00",
        "customer_name": "evil",
        "location": "机房B",
    })
    assert updated["id"] == orig_id
    assert updated["created_at"] == orig_created
    assert updated["customer_name"] == "加密客户"
    assert updated["location"] == "机房B"


def test_connectivity_check_and_backfill(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    client = _make_admin_client()
    storage.create_customer("验证客户")
    dev = storage.add_device("验证客户", {
        "name": "SRV-CHK-01",
        "bmc_ip": "10.20.0.10",
        "device_type": "server",
        "vendor": "通用",
        "redfish_user": "root",
        "redfish_password": "secret",
        "preferred_protocols": ["redfish"],
    })

    def fake_rf_check(device, timeout):
        return {
            "ok": True,
            "status": "online",
            "protocol": "redfish",
            "vendor": "Dell",
            "model": "PowerEdge R750",
            "serial_number": "TAG1234",
            "bmc_version": "7.00.00",
            "error": "",
        }

    monkeypatch.setattr(connectivity, "_check_redfish", fake_rf_check)
    r = client.post("/api/customers/验证客户/devices/check-one", json={
        "device_id": dev["id"],
        "bmc_ip": "10.20.0.10",
        "device_type": "server",
        "preferred_protocols": ["redfish"],
        "redfish_user": "root",
    })
    assert r.status_code == 200, r.text
    assert r.json()["result"]["status"] == "online"
    reloaded = storage.list_devices("验证客户")[0]
    assert reloaded["last_check_status"] == "online"
    assert reloaded["vendor"] == "Dell"
    assert reloaded["model"] == "PowerEdge R750"
    assert reloaded["serial_number"] == "TAG1234"
    assert reloaded["asset_info"]["bmc_version"] == "7.00.00"

    # Batch check job completes cleanly
    r_job = client.post("/api/customers/验证客户/devices/check", json={"device_ids": [dev["id"]]})
    assert r_job.status_code == 200
    jid = r_job.json()["job"]["job_id"]
    for _ in range(30):
        j = client.get(f"/api/devices/check-jobs/{jid}").json()["job"]
        if j["status"] != "running":
            break
        time.sleep(0.1)
    assert j["status"] == "completed" and j["online"] == 1


def test_multibatch_merge_and_markdown_preview(isolated_env: Path):
    client = _make_admin_client()
    storage.create_customer("合并客户")
    b1 = config.customer_log_dir("合并客户", "2026-11-10", "09-00-00")
    b2 = config.customer_log_dir("合并客户", "2026-12-20", "14-00-00")
    b1.mkdir(parents=True)
    b2.mkdir(parents=True)

    # Batch 1: SRV-1 critical, SRV-2 healthy
    (b1 / "srv1_d1.json").write_text(json.dumps({
        "device_id": "d1", "device_name": "SRV-1", "bmc_ip": "10.1.0.1", "ip": "10.1.0.1",
        "device_type": "server", "vendor": "Dell", "model": "R740", "serial_number": "SN1",
        "status": "success",
        "tool_runs": [{"protocol": "redfish", "commands": [{
            "command_id": "sys", "name": "系统", "category": "system", "protocol": "redfish", "ok": True,
            "structured": {"@odata.id": "/redfish/v1/Systems/1", "Status": {"Health": "Critical"}},
        }]}],
    }, ensure_ascii=False), encoding="utf-8")
    (b1 / "srv2_d2.json").write_text(json.dumps({
        "device_id": "d2", "device_name": "SRV-2", "bmc_ip": "10.1.0.2", "ip": "10.1.0.2",
        "device_type": "server", "vendor": "H3C", "model": "R4900", "serial_number": "SN2",
        "status": "success",
        "tool_runs": [{"protocol": "redfish", "commands": [{
            "command_id": "sys", "name": "系统", "category": "system", "protocol": "redfish", "ok": True,
            "structured": {"@odata.id": "/redfish/v1/Systems/1", "Status": {"Health": "OK"}},
        }]}],
    }, ensure_ascii=False), encoding="utf-8")

    # Batch 2: SRV-1 recovered to OK; HDD PredictedMediaLifeLeftPercent=0 must NOT alert!
    (b2 / "srv1_d1.json").write_text(json.dumps({
        "device_id": "d1", "device_name": "SRV-1", "bmc_ip": "10.1.0.1", "ip": "10.1.0.1",
        "device_type": "server", "vendor": "Dell", "model": "R740", "serial_number": "SN1",
        "status": "success",
        "tool_runs": [{"protocol": "redfish", "commands": [{
            "command_id": "sto", "name": "存储", "category": "storage", "protocol": "redfish", "ok": True,
            "structured": {
                "@odata.id": "/redfish/v1/Systems/1/Storage/1/Drives/0",
                "Name": "HDD-Bay0",
                "MediaType": "HDD",
                "Protocol": "SAS",
                "CapacityBytes": 1200 * 1000 ** 3,
                "PredictedMediaLifeLeftPercent": 0,
                "FailurePredicted": False,
                "Status": {"Health": "OK"},
            },
        }]}],
    }, ensure_ascii=False), encoding="utf-8")

    r = client.post("/api/reports/analyze", json={
        "customer_name": "合并客户",
        "batches": [
            {"date_str": "2026-12-20", "time_str": "14-00-00"},
            {"date_str": "2026-11-10", "time_str": "09-00-00"},
        ],
        "use_ai": False,
    })
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert len(rep["merged_batches"]) == 2
    assert rep["stats"]["total"] == 2
    assert rep["stats"]["healthy"] == 2
    assert rep["stats"]["critical"] == 0

    # Markdown preview endpoint works and keeps merged batch note
    md_res = client.get("/api/customers/合并客户/reports/content", params={"path": rep["md_file"]})
    assert md_res.status_code == 200
    md = md_res.json()["content"]
    assert "多批次合并" in md
    assert "HDD-Bay0" in md

    # Delivery Word uses date range only (no HH:MM:SS, no merge footnote, no matrix legend)
    docx_path = analyzer.resolve_report_file("合并客户", rep["docx_file"])
    doc = Document(str(docx_path))
    txt = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
        c.text for t in doc.tables for row in t.rows for c in row.cells
    )
    assert "2026-11-10 至 2026-12-20" in txt
    assert "14:00:00" not in txt
    assert "说明：通过=正常" not in txt
    assert "合并生成，重复设备" not in txt


def test_muse_fixes_core_guards(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    # L2: pyghmi timeout helper raises TimeoutError promptly
    with pytest.raises(TimeoutError):
        ipmi_client._run_with_timeout(lambda: time.sleep(5), timeout=1.0, label="slow-op")

    # L3: corrupted JSON is quarantined and falls back to .bak
    target = config.SYSTEM_DATA_DIR / "corrupt_test.json"
    storage.write_json_atomic(target, {"v": 1}, backup=True)
    storage.write_json_atomic(target, {"v": 2}, backup=True)
    target.write_text("{broken json", encoding="utf-8")
    recovered = storage.read_json(target, {"v": 0})
    assert recovered == {"v": 1}
    assert any("corrupt_test.json.corrupt." in p.name for p in config.SYSTEM_DATA_DIR.iterdir())

    # L6 & L12: device_id in filename + partial status when ok>0 and fail>0
    storage.create_customer("并发客户")
    d1 = storage.add_device("并发客户", {"name": "DUP", "bmc_ip": "10.3.0.1", "device_type": "server", "redfish_user": "root"})
    d2 = {"id": "d2_same_ip", "name": "DUP", "bmc_ip": "10.3.0.1", "ip": "10.3.0.1", "device_type": "server", "vendor": "Dell", "preferred_protocols": ["redfish"], "redfish_user": "root"}

    class PartialRF:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def run_command(self, cmd, secrets):
            if cmd["id"] == "rf_system":
                return proto_base.CommandResult(command_id=cmd["id"], name=cmd["name"], category="system", command=cmd["command"], protocol="redfish", ok=True, output="{}")
            return proto_base.CommandResult(command_id=cmd["id"], name=cmd["name"], category="logs", command=cmd["command"], protocol="redfish", ok=False, error="timeout", unsupported=False)

    monkeypatch.setattr(inspector, "open_redfish", lambda *a, **k: PartialRF())
    run_dir = isolated_env / "l6_run"
    run_dir.mkdir()
    r1 = inspector.inspect_single_device(d1, ["redfish"], {}, 5, "", True, run_dir)
    r2 = inspector.inspect_single_device(d2, ["redfish"], {}, 5, "", True, run_dir)
    assert r1["raw_json_file"] != r2["raw_json_file"]
    assert d1["id"] in r1["raw_json_file"]
    assert r1["status"] == "partial"

    # L8: Excel validation warnings for bad port, invalid IP, unknown device_type
    wb = Workbook()
    ws = wb.active
    ws.title = "设备清单"
    ws.append(["设备名称*", "BMC/带外IP", "设备类型*", "Redfish端口"])
    ws.append(["BAD-DEV", "999.999.999.999", "神秘设备", 99999])
    buf = io.BytesIO()
    wb.save(buf)
    _, warns = excel_service.parse_devices_excel_with_report(buf.getvalue())
    assert any("神秘设备" in w for w in warns)
    assert any("99999" in w for w in warns)
    assert any("999.999.999.999" in w for w in warns)

    # L9: Word template upload rejects fake non-docx file
    client = _make_admin_client()
    r_bad_docx = client.post(
        "/api/templates/report-word",
        files={"file": ("fake.docx", b"not a real zip archive" * 10, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert r_bad_docx.status_code == 400

    # L14: Pydantic bounds on DeviceUpdate ports & ScanRequest ports
    with pytest.raises(ValidationError):
        DeviceUpdate(ssh_port=70000)
    with pytest.raises(ValidationError):
        ScanRequest(target="10.0.0.1", tcp_ports=[0])

    # L15: reverse DNS timeout helper returns promptly
    def slow_host(ip):
        time.sleep(5)
        return ("slow.local", [], [ip])
    monkeypatch.setattr(scanner.socket, "gethostbyaddr", slow_host)
    t0 = time.monotonic()
    assert scanner._resolve_hostname("10.0.0.1", timeout=0.2) == ""
    assert time.monotonic() - t0 < 1.0

    # L18: Redfish IPv6 brackets
    rf_v6 = redfish_client.RedfishClient("fe80::1", 443)
    assert rf_v6.base_url == "https://[fe80::1]:443"

    # L11: SSH close called when connect raises
    closed = {"called": False}
    orig_close = ssh_client.SSHClient.close
    def spy_close(self):
        closed["called"] = True
        orig_close(self)
    monkeypatch.setattr(ssh_client.SSHClient, "close", spy_close)
    c_ssh = ssh_client.SSHClient("127.0.0.1", port=1, username="u", password="p", timeout=1)
    with pytest.raises(Exception):
        c_ssh.connect()
    assert closed["called"] is True


def test_storage_api_guardrails_pools_and_report_polish(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.protocols import storage_api_client as sapi

    # 1. Read-only HTTP blocks non-allowlisted POST/DELETE
    ro = sapi._ReadOnlyHTTP(
        "127.0.0.1", 443, "admin", "pw",
        allow_post=sapi._PS_ALLOW_POST,
        allow_delete=sapi._HDS_ALLOW_DELETE,
    )
    try:
        with pytest.raises(sapi.StorageAPIWriteBlocked):
            ro.post_allowed("/api/rest/volume", {"name": "evil"})
        with pytest.raises(sapi.StorageAPIWriteBlocked):
            ro.delete_allowed("/api/rest/volume/123")
    finally:
        ro.close()

    # 2. Storage REST API structured snapshot renders pool table in both MD and Word
    storage.create_customer("存储客户")
    st_dir = config.customer_log_dir("存储客户", "2026-12-30", "23-00-00")
    st_dir.mkdir(parents=True)
    (st_dir / "unity_s1.json").write_text(json.dumps({
        "device_id": "s1", "device_name": "UNITY-480XT", "bmc_ip": "10.50.0.10", "ip": "10.50.0.10",
        "device_type": "storage", "vendor": "Dell", "model": "Unity 480XT", "serial_number": "CKM001234",
        "status": "success",
        "tool_runs": [{"protocol": "api", "commands": [{
            "command_id": "storage_api_snapshot", "name": "Dell 存储 REST API 只读快照采集",
            "category": "storage", "protocol": "api(dell_unity)", "ok": True,
            "structured": {
                "family": "dell_unity",
                "hardware": {"vendor": "Dell", "model": "Unity 480XT", "serial_number": "CKM001234", "bmc_version": "5.3.0"},
                "pools": [{
                    "name": "Pool-Core-01", "raid": "RAID 5", "total": "40.00 TiB", "used": "34.40 TiB",
                    "free": "5.60 TiB", "used_pct": "86.0%", "sub_or_drr": "订阅 120%", "status": "告警",
                }],
                "drives": [{
                    "name": "DPE Drive 0_0", "media_proto": "HDD SAS", "capacity": "1.64 TiB",
                    "model_sn": "ST1800 / SN01", "status": "正常", "predicted": "否", "ssd_health": "-", "is_ssd": False,
                }],
                "findings": [
                    {"severity": "critical", "category": "storage", "component": "Pool-Core-01", "item": "存储池空间严重不足", "detail": "物理使用率异常测试"},
                ],
            },
        }]}],
    }, ensure_ascii=False), encoding="utf-8")

    client = _make_admin_client()
    r_rep = client.post("/api/reports/analyze", json={
        "customer_name": "存储客户",
        "date_str": "2026-12-30",
        "time_str": "23-00-00",
        "use_ai": False,
    })
    assert r_rep.status_code == 200, r_rep.text
    rep = r_rep.json()["report"]
    md = client.get("/api/customers/存储客户/reports/content", params={"path": rep["md_file"]}).json()["content"]
    assert "存储池 / RAID 组明细" in md and "Pool-Core-01" in md and "86.0%" in md
    doc = Document(str(analyzer.resolve_report_file("存储客户", rep["docx_file"])))
    full_docx = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
        c.text for t in doc.tables for row in t.rows for c in row.cells
    )
    assert "Pool-Core-01" in full_docx and "订阅 120%" in full_docx

    # 3. POST /api/reports/polish rejects when AI disabled, updates JSON/MD/DOCX with guardrail when enabled
    r_dis = client.post("/api/reports/polish", json={"customer_name": "存储客户", "path": rep["json_file"]})
    assert r_dis.status_code == 400

    cfg = storage.load_settings()
    cfg.ai.enabled = True
    cfg.ai.base_url = "https://mock-llm.local/v1"
    cfg.ai.api_key = "sk-polish-test"
    cfg.ai.model = "polish-model"
    storage.save_settings(cfg)

    def fake_polish(*args, **kwargs):
        return (
            {
                "executive_summary": "润色后的总结：UNITY-480XT 存储池 Pool-Core-01 水位偏高，请立即规划扩容。",
                "overall_recommendations": ["本周内完成 Pool-Core-01 容量评估与扩容"],
                "devices": [{
                    "device_id": "s1",
                    "health_status": "healthy",  # Guardrail must block downgrading critical -> healthy!
                    "summary": "润色后设备结论：需优先扩容 Pool-Core-01。",
                    "recommendations": ["核查卷占用并执行扩容"],
                }],
            },
            "AI 模型：polish-model",
        )

    monkeypatch.setattr(analyzer, "_call_openai_compatible_ai", fake_polish)
    r_pol = client.post("/api/reports/polish", json={
        "customer_name": "存储客户",
        "path": rep["json_file"],
        "custom_prompt": "更加简洁正式",
    })
    assert r_pol.status_code == 200, r_pol.text
    assert r_pol.json()["report"]["ai_polished"] is True
    assert "润色后的总结" in r_pol.json()["report"]["executive_summary"]
    # Verify critical status guardrail held AND markdown/docx updated
    rep_json = storage.read_json(analyzer.resolve_report_file("存储客户", rep["json_file"]))
    assert rep_json["devices"][0]["health_status"] == "critical"
    md_after = client.get("/api/customers/存储客户/reports/content", params={"path": rep["md_file"]}).json()["content"]
    assert "润色后的总结" in md_after
    doc_after = Document(str(analyzer.resolve_report_file("存储客户", rep["docx_file"])))
    assert "润色后的总结" in "\n".join(p.text for p in doc_after.paragraphs)

    # 4. Also verify api_password is encrypted on disk
    st_dev = storage.add_device("存储客户", {
        "name": "UNITY-API-01",
        "bmc_ip": "10.50.0.11",
        "device_type": "storage",
        "storage_family": "dell_unity",
        "api_user": "admin",
        "api_password": "StorageSecretPassword!",
    })
    disk_txt = config.customer_device_file("存储客户").read_text(encoding="utf-8")
    assert "StorageSecretPassword!" not in disk_txt and "enc:v1:" in disk_txt
    assert storage.list_devices("存储客户")[0]["api_password"] == "StorageSecretPassword!"
    assert st_dev["preferred_protocols"] == ["api", "ssh", "redfish"]


def test_diag_fs_picker_and_sanitized_placeholder(isolated_env: Path):
    from app.main import app

    client = _make_admin_client()
    # Unauthenticated request rejected
    anon = TestClient(app)
    assert anon.get("/api/diag/fs/list").status_code == 401

    # Viewer lacks can_inspect permission
    viewer = auth.create_user({
        "username": "viewer_fs",
        "password": "ViewerPass123",
        "role": "viewer",
        "allowed_customers": ["*"],
        "can_inspect": False,
    })
    assert viewer["username"] == "viewer_fs"
    vc = TestClient(app)
    assert vc.post("/api/auth/login", json={"username": "viewer_fs", "password": "ViewerPass123"}).status_code == 200
    assert vc.get("/api/diag/fs/list").status_code == 403

    # Admin browses synthetic directory with filtering
    sample = isolated_env / "diag_pick"
    (sample / "sub_folder").mkdir(parents=True)
    (sample / "alpha.sds").write_bytes(b"sds")
    (sample / "beta_service-data.tgz").write_bytes(b"tgz")
    (sample / "ignore.exe").write_bytes(b"exe")

    r_sup = client.get("/api/diag/fs/list", params={"path": str(sample), "mode": "supported"})
    assert r_sup.status_code == 200, r_sup.text
    names_sup = [e["name"] for e in r_sup.json()["entries"]]
    assert names_sup == ["sub_folder", "alpha.sds", "beta_service-data.tgz"]

    r_dir = client.get("/api/diag/fs/list", params={"path": str(sample), "mode": "dir"})
    assert [e["name"] for e in r_dir.json()["entries"]] == ["sub_folder"]

    r_all = client.get("/api/diag/fs/list", params={"path": str(sample), "mode": "all"})
    assert "ignore.exe" in [e["name"] for e in r_all.json()["entries"]]

    r_q = client.get("/api/diag/fs/list", params={"path": str(sample), "q": "BETA"})
    assert [e["name"] for e in r_q.json()["entries"]] == ["beta_service-data.tgz"]

    assert client.get("/api/diag/fs/list", params={"path": str(sample / "not_exist")}).status_code == 404

    # Frontend placeholder must not contain real customer names or real IPs
    app_js = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")
    for leaked in ("青岛欧科林格", "内农大", "172.24.125.111", "455 MB PowerStore"):
        assert leaked not in app_js, f"Found un-sanitized sample string in app.js: {leaked}"
