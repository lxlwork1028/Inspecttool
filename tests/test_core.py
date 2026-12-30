"""Automated tests for InspectTool core services and FastAPI endpoints."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app import config
from app.services import (
    analyzer,
    auth,
    demo_data,
    excel_service,
    inspector,
    report_generator,
    scanner,
    security,
    storage,
    tool_registry,
)
from app.services.protocols.base import redact_secrets


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect all mutable runtime dirs to a temp folder so tests stay clean."""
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


def _auth_client() -> TestClient:
    """Create a TestClient initialized with admin password and logged in."""
    from app.main import app

    client = TestClient(app)
    r = client.post("/api/auth/setup", json={"password": "AdminTestPassword123!"})
    assert r.status_code == 200, r.text
    return client


def test_path_sanitization():
    assert config.sanitize_segment("华东政务云-机房A") == "华东政务云-机房A"
    for bad in ("", "..", "a/b", "a\\b", "foo:bar", "_system", "CON", "x" * 100):
        with pytest.raises(ValueError):
            config.sanitize_segment(bad)


def test_scanner_expand_targets():
    assert scanner.expand_targets("192.168.1.0/30") == ["192.168.1.1", "192.168.1.2"]
    assert scanner.expand_targets("10.0.0.1-10.0.0.3") == ["10.0.0.1", "10.0.0.2", "10.0.0.3"]
    assert scanner.expand_targets("10.0.0.5-7") == ["10.0.0.5", "10.0.0.6", "10.0.0.7"]
    with pytest.raises(ValueError):
        scanner.expand_targets("10.0.0.0/16")


def test_secret_redaction():
    raw = "ipmitool -I lanplus -H 10.0.0.1 -U root -P SuperSecret123 mc info; err=SuperSecret123"
    cleaned = redact_secrets(raw, ["SuperSecret123"])
    assert "SuperSecret123" not in cleaned
    assert "******" in cleaned


def test_customer_devices_and_excel_roundtrip(isolated_env: Path):
    storage.create_customer("测试银行", description="核心机房", contact="李工", location="北京")
    assert (config.DATA_DIR / "测试银行" / "device_list.json").exists()

    tpl_bytes = config.EXCEL_TEMPLATE_FILE.read_bytes()
    parsed = excel_service.parse_devices_excel(tpl_bytes)
    assert len(parsed) == 3
    assert parsed[0]["vendor"] == "Dell"
    assert parsed[1]["device_type"] == "storage"
    assert parsed[2]["device_type"] == "switch"

    res = storage.batch_add_or_upsert_devices("测试银行", parsed)
    assert res["added"] == 3
    storage.update_device("测试银行", storage.list_devices("测试银行")[0]["id"], {"redfish_password": "pw123"})

    # Re-importing with blank password must NOT wipe existing password
    storage.batch_add_or_upsert_devices("测试银行", parsed, update_existing=True)
    reloaded = storage.list_devices("测试银行")
    assert reloaded[0]["redfish_password"] == "pw123"

    # Export Excel (without passwords) & asset Excel
    xlsx = excel_service.export_devices_excel_bytes(reloaded, include_passwords=False)
    assert xlsx[:2] == b"PK"
    asset_xlsx = excel_service.export_assets_excel_bytes("测试银行", reloaded)
    assert asset_xlsx[:2] == b"PK"


def test_presets_and_matching(isolated_env: Path):
    tools = tool_registry.list_tools()
    assert len(tools) >= 25
    dell_srv = {"device_type": "server", "vendor": "Dell", "preferred_protocols": ["redfish"], "redfish_user": "root"}
    matched = tool_registry.match_tools_for_device(dell_srv)
    assert matched and matched[0]["id"] == "server_dell_idrac"

    h3c_sw = {"device_type": "switch", "vendor": "H3C", "preferred_protocols": ["ssh"], "ssh_user": "admin"}
    matched_sw = tool_registry.match_tools_for_device(h3c_sw)
    assert matched_sw and matched_sw[0]["id"] == "switch_h3c_comware"

    brc_sw = {"device_type": "switch", "vendor": "Brocade", "preferred_protocols": ["ssh"], "ssh_user": "admin"}
    matched_brc = tool_registry.match_tools_for_device(brc_sw)
    assert matched_brc and matched_brc[0]["id"] == "switch_brocade_fos"

    dell_sw = {"device_type": "switch", "vendor": "Dell", "preferred_protocols": ["ssh"], "ssh_user": "admin", "default_tool_id": "switch_dell_os9_os10"}
    matched_dsw = tool_registry.match_tools_for_device(dell_sw)
    assert matched_dsw and matched_dsw[0]["id"] == "switch_dell_os9_os10"

    dell_n = {"device_type": "switch", "vendor": "Dell", "preferred_protocols": ["ssh"], "ssh_user": "admin", "default_tool_id": "switch_dell_n_series"}
    matched_dn = tool_registry.match_tools_for_device(dell_n)
    assert matched_dn and matched_dn[0]["id"] == "switch_dell_n_series"

    cf = {"device_type": "storage", "vendor": "H3C", "preferred_protocols": ["ssh"], "ssh_user": "admin"}
    matched_cf = tool_registry.match_tools_for_device(cf)
    assert matched_cf and matched_cf[0]["id"] == "storage_h3c_cf22000"

    vx = {"device_type": "virtualization", "vendor": "VxRail", "preferred_protocols": ["ssh"], "ssh_user": "root"}
    matched_vx = tool_registry.match_tools_for_device(vx)
    assert matched_vx and matched_vx[0]["id"] == "virt_dell_vxrail"

    # Protocol priority: servers prefer redfish; storage prefers api (REST API -> ssh -> redfish); switches prefer ssh
    from app.models import default_protocols_for_type
    assert default_protocols_for_type("server")[0] == "redfish"
    assert default_protocols_for_type("storage") == ["api", "ssh", "redfish"]
    assert default_protocols_for_type("switch")[0] == "ssh"
    sto_api = {
        "device_type": "storage", "vendor": "Dell",
        "preferred_protocols": ["api", "ssh", "redfish"],
        "api_user": "admin", "ssh_user": "admin", "redfish_user": "admin",
    }
    matched_sto_api = tool_registry.match_tools_for_device(sto_api, allowed_protocols=["api", "redfish", "ipmi", "ssh"])
    assert matched_sto_api and matched_sto_api[0]["protocol"] == "api"
    sto = {
        "device_type": "storage", "vendor": "华为/超聚变",
        "preferred_protocols": ["ssh", "redfish"],
        "ssh_user": "admin", "redfish_user": "admin",
    }
    matched_sto = tool_registry.match_tools_for_device(sto, allowed_protocols=["redfish", "ipmi", "ssh"])
    assert matched_sto and matched_sto[0]["protocol"] == "ssh"
    srv = {
        "device_type": "server", "vendor": "Dell",
        "preferred_protocols": ["redfish", "ipmi"],
        "redfish_user": "root", "ipmi_user": "root",
    }
    matched_srv = tool_registry.match_tools_for_device(srv, allowed_protocols=["redfish", "ipmi", "ssh"])
    assert matched_srv and matched_srv[0]["protocol"] == "redfish"

    cloned = tool_registry.clone_tool("switch_h3c_comware", "my_h3c_core", "自定义H3C核心")
    assert cloned["is_preset"] is False
    tool_registry.delete_tool("my_h3c_core")
    assert tool_registry.get_tool("my_h3c_core") is None


def test_bundle_parsers_and_diag_api(isolated_env: Path):
    import json
    import tarfile
    from app.main import app
    from app.services import bundle_analyzer

    storage.create_customer("诊断测试客户")
    bdir = isolated_env / "bundles"
    bdir.mkdir()

    # 1. Synthetic H3C .sds (plain TAR with ./ prefix & GB18030 text)
    sds_path = bdir / "HDM210235A2CT620AF000BD_20261218.sds"
    with tarfile.open(sds_path, "w:") as tf:
        files = {
            "./static/board_cfg.ini": "Board Type : R4900 G3\n".encode("utf-8"),
            "./static/firmware_version.ini": "BIOS Version : 2.00.43\nHDM Version : 1.30.24\n".encode("utf-8"),
            "./static/psu_cfg.ini": "Current total power(W) : 310\nPower ID : 1\nPresent Status : Present\nPower ID : 2\nPresent Status : Absent\n".encode("utf-8"),
            "./static/sensor_info.ini": "Sensor Name | Reading | Unit | Status\n01-Inlet Temp | 25.0 | degrees C | ok\n02-CPU 1 | 95.0 | degrees C | cr\n".encode("utf-8"),
            "./static/LSI_9361_raid_conf[2].txt": "Controller Name : LSI-9361\nTemperature : 76℃\nLogical Device Number 0\nLogical Device Status : Optimal\n".encode("gb18030"),
            "./user/test.csv": "Record Time Stamp,Severity Level,SensorName,DescInfo\n2026-12-10 10:00:00,Warning,PSU2,Power lost\n".encode("utf-8"),
        }
        for name, data in files.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    # 2. Synthetic CF22000 zip
    cf_path = bdir / "3par_collect_20261218101340.zip"
    cf_xml = """<results>
      <result><command><![CDATA[showsys]]></command><echo><![CDATA[0x29B7D Primera22030 HPE_3PAR A630 CNX24301ZQ 2 0 Green 100000 50000 50000 0]]></echo></result>
      <result><command><![CDATA[showalert]]></command><echo><![CDATA[no alerts]]></echo></result>
      <result><command><![CDATA[checkhealth -detail -svc vlun]]></command><echo><![CDATA[Component Summary Qty\nvlun Hosts not connected to a port 5\n---]]></echo></result>
      <result><command><![CDATA[showpd -c]]></command><echo><![CDATA[0 0:0:0 SSD normal 100 50 0 50 0 0 0 0 0 0 0 0]]></echo></result>
    </results>"""
    with zipfile.ZipFile(cf_path, "w") as zf:
        zf.writestr("result_1/cmdsResult/storage/172.24.123.70_CF22000_20261218.xml", cf_xml)

    # 3. Synthetic PowerStore service-data.tgz
    ps_path = bdir / "powerstore_B0Y2BK4_service-data.tgz"
    with tarfile.open(ps_path, "w:gz") as tf:
        ps_files = {
            "pkg/node_a/command_output/svc_diag_list_--info.txt": "Appliance Friendly Name : PS500T-1\nService Tag : B0Y2BK4\nModel Number : PowerStore 500T\nManagement IP Address : 10.31.124.147\n".encode("utf-8"),
            "pkg/node_a/config_capture_management_data/alert.json": json.dumps({"data": [{"event_code": "0x1", "description_l10n": "Link asymmetric", "severity": "MINOR", "state": "ACTIVE", "cleared_timestamp": None}]}).encode("utf-8"),
            "pkg/node_a/config_capture_management_data/hardware.json": json.dumps({"data": [{"name": "NodeA-IOM", "lifecycle_state": "Healthy", "stale_state": "Not_Stale"}]}).encode("utf-8"),
            "pkg/node_a/config_capture_management_data/system_health_check_table.json": json.dumps({"data": [{"name": "Node Health", "failure_description": "None"}]}).encode("utf-8"),
        }
        for name, data in ps_files.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    # 4. Synthetic paired H3C CAS JSONs
    cas_alarm = bdir / "ini_alarm_20261218103913.json"
    cas_asset = bdir / "asset_20261218103913.json"
    cas_alarm.write_text(json.dumps({"alarmList": [
        {"itemCode": "cas_ok", "itemName": "OK项", "itemCategory": "系统检查", "level": 3, "pass": "1", "alarmContent": ""},
        {"itemCode": "cas_mem", "itemName": "内存检查", "itemCategory": "主机检查", "level": "1", "pass": "0", "alarmContent": "free mem < 10g"},
    ]}), encoding="utf-8")
    cas_asset.write_text(json.dumps({
        "resourceInfo": [{"product": "H3C CAS", "version": "E0730P11", "managerAddress": "172.25.3.11", "resourceSN": "SN-CAS-01", "hostCPUs": 64, "hostMems": "512GB"}],
        "hostResource": [{"hostName": "CVK-01", "hostStat": "正常", "cpuUsage": "10%", "memoryUsage": "96.5%"}],
        "storageResource": [{"storageName": "raw_iscsi", "storageType": "iSCSI网络存储", "storageStat": "活动", "storageCapacityTotal": "100MB", "storageCapacityAllocated": "100MB", "storageCapacityAvailable": "0MB"}],
        "vmList": [{"vmName": "vm1", "vmStat": "运行", "CASToolStat": "运行", "memoryUsage": "20%", "netRwTrend": [1, 2, 3]}],
        "serverHardwareInfo": {"basicInfo": [{"hostName": "CVK-01", "productName": "UIS 3030", "serialNumber": "S1", "biosVersion": "2.0"}], "networkCardInfo": []},
    }), encoding="utf-8")

    # 5. Encrypted binary fallback
    enc_path = bdir / "locked_dump.sds"
    enc_path.write_bytes(b"\x00\x01\x02\x03ENCRYPTED_BLOB" * 20)

    # Call import-local API (authenticated)
    client = _auth_client()
    resp = client.post("/api/diag/import-local", json={
        "customer_name": "诊断测试客户",
        "paths": [str(bdir)],
        "auto_analyze": True,
        "use_ai": False,
        "inspector_name": "张工",
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["parsed_count"] == 5  # CAS paired into 1!
    fmts = {d["source_format"] for d in data["devices"]}
    assert fmts == {"h3c_sds", "h3c_cf22000", "dell_powerstore", "h3c_cas", "encrypted_or_binary"}

    rep = data["report"]
    assert rep["stats"]["total"] == 5
    assert rep["stats"]["critical"] >= 2  # SDS Absent PSU/cr temp + CAS mem level=1
    docx_path = analyzer.resolve_report_file("诊断测试客户", rep["docx_file"])
    doc = Document(str(docx_path))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                full_text += "\n" + cell.text
    for expected in ("R4900 G3", "CNX24301ZQ", "B0Y2BK4", "SN-CAS-01"):
        assert expected in full_text, f"Word 报告缺少字段: {expected}"
    for forbidden in ("分析引擎", "AI 综合诊断", "AI 模型", "规则引擎", "自动化巡检"):
        assert forbidden not in full_text
    assert "。；" not in full_text


def test_demo_seed_analyze_word_and_zip(isolated_env: Path):
    info = demo_data.seed_demo_customer("演示银行")
    assert info["device_count"] == 4

    report = analyzer.analyze_and_generate_report(
        customer_name="演示银行",
        date_str=info["date_str"],
        time_str=info["time_str"],
        use_ai=False,
        inspector_name="自动化测试",
    )
    assert report["stats"]["total"] == 4
    assert report["stats"]["healthy"] >= 1
    assert report["stats"]["critical"] >= 1
    assert report["stats"]["warning"] >= 1

    docx_path = analyzer.resolve_report_file("演示银行", report["docx_file"])
    assert docx_path.exists()
    doc = Document(str(docx_path))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                full_text += "\n" + cell.text
    for sec in doc.sections:
        full_text += "\n" + "\n".join(p.text for p in sec.header.paragraphs)
        full_text += "\n" + "\n".join(p.text for p in sec.footer.paragraphs)
    assert "演示银行" in full_text
    assert "{{" not in full_text  # All placeholders should be replaced cleanly
    # Verify Chapter 1 includes the device list table with required columns and no AI-flavored wording
    # Verify new restrained 7-chapter report spec (srv_inspect_tool convention)
    for required in ("1. 巡检概况", "2. 设备清单", "设备名称", "类型", "型号", "序列号", "状态", "PowerEdge R750", "DL98K23"):
        assert required in full_text, f"缺少字段: {required}"
    for forbidden in ("分析引擎", "AI 综合诊断", "AI 模型", "规则引擎", "自动化巡检", "Redfish 状态", "生成时间："):
        assert forbidden not in full_text, f"报告中不应出现: {forbidden}"
    assert "说明：通过=正常" not in full_text
    assert "单台原始数据归档于" not in full_text
    assert len(doc.tables) >= 5

    # Also verify Markdown report matches 7-chapter layout & retains archive note + legend
    md_path = analyzer.resolve_report_file("演示银行", report["md_file"])
    md_text = md_path.read_text(encoding="utf-8")
    assert "分析引擎" not in md_text
    assert "| 序号 | 设备名称 | 管理 IP | 类型 | 型号 | 序列号 | 状态 |" in md_text
    assert "## 1. 巡检概况" in md_text
    assert "## 6. 巡检项状态矩阵" in md_text
    assert "单台原始数据归档于" in md_text

    # Batch ZIP export
    fname, zbytes = inspector.build_logs_zip("演示银行", [f"{info['date_str']}/{info['time_str']}"])
    assert fname.endswith(".zip")
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        names = zf.namelist()
        assert any(n.endswith("manifest.json") for n in names)
        assert any(n.endswith(".txt") for n in names)


def test_ai_guardrail_and_fallback(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify AI enhancement never silently downgrades critical findings and falls back cleanly."""
    info = demo_data.seed_demo_customer("AI测试客户")
    cfg = storage.load_settings()
    cfg.ai.enabled = True
    cfg.ai.base_url = "https://mock-llm.local/v1"
    cfg.ai.api_key = "sk-mock"
    cfg.ai.model = "mock-model"
    storage.save_settings(cfg)

    # First check: fake LLM tries to downgrade critical server to healthy -> guardrail keeps critical!
    devs = {d["name"]: d["id"] for d in storage.list_devices("AI测试客户")}

    def fake_ai_ok(*args, **kwargs):
        return (
            {
                "executive_summary": "AI 综合分析：发现 1 台严重异常服务器需立即处理。",
                "overall_recommendations": ["优先排查 PSU2 供电"],
                "devices": [
                    {
                        "device_id": devs["SRV-HW-DB02"],
                        "health_status": "healthy",
                        "summary": "测试护栏",
                        "recommendations": ["核查 PSU2"],
                    }
                ],
            },
            "AI 模型：mock-model（结合本地规则预检）",
        )

    monkeypatch.setattr(analyzer, "_call_openai_compatible_ai", fake_ai_ok)
    rep = analyzer.analyze_and_generate_report("AI测试客户", info["date_str"], info["time_str"], use_ai=True)
    assert rep["stats"]["critical"] >= 1
    assert "AI 综合分析" in rep["executive_summary"]


def test_fastapi_endpoints_smoke(isolated_env: Path):
    client = _auth_client()
    r = client.get("/api/settings/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"

    # Settings API key masking & preservation + default port 8999
    r_get = client.get("/api/settings")
    assert r_get.status_code == 200 and r_get.json()["settings"]["listen_port"] == 8999
    r_put = client.put("/api/settings", json={
        "ai": {"enabled": False, "base_url": "https://api.deepseek.com/v1", "api_key": "sk-test-secret-9999", "model": "deepseek-chat"},
        "ipmitool_path": "",
        "listen_host": "127.0.0.1",
        "listen_port": 9001,
        "default_inspector_name": "王工",
        "default_concurrency": 5,
        "default_timeout": 25,
        "org_name": "测试中心",
        "redact_secrets_in_logs": True,
    })
    assert r_put.status_code == 200
    ai_cfg = r_put.json()["settings"]["ai"]
    assert ai_cfg["has_api_key"] is True
    assert ai_cfg["api_key"] == ""
    assert "secret-9999" not in ai_cfg["api_key_masked"]
    # Verify API key is encrypted on disk
    disk_settings = config.SETTINGS_FILE.read_text(encoding="utf-8")
    assert "sk-test-secret-9999" not in disk_settings
    assert "enc:v1:" in disk_settings

    # Seed demo via API -> analyze -> download docx & excel template
    assert client.post("/api/customers/demo/seed").status_code == 200
    custs = client.get("/api/customers").json()["customers"]
    cname = custs[0]["name"]
    assert client.get(f"/api/customers/{cname}/devices").status_code == 200
    logs = client.get(f"/api/customers/{cname}/logs").json()["runs"]
    assert len(logs) == 1
    rep = client.post("/api/reports/analyze", json={
        "customer_name": cname,
        "date_str": logs[0]["date_str"],
        "time_str": logs[0]["time_str"],
        "use_ai": False,
    })
    assert rep.status_code == 200
    docx_rel = rep.json()["report"]["docx_file"]
    dl = client.get(f"/api/customers/{cname}/reports/download", params={"path": docx_rel})
    assert dl.status_code == 200 and dl.content[:2] == b"PK"

    # Index & static assets served cleanly
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/api/templates/device-excel").status_code == 200
    assert client.get("/api/templates/report-word").status_code == 200


def test_portable_kit_roundtrip(isolated_env: Path):
    """Test exporting a Linux/Win portable kit, running stdlib XLSX + inspector, and importing returned .tar.gz."""
    import importlib.util
    import json
    import sys
    import tarfile
    from app.main import app

    client = _auth_client()
    storage.create_customer("离岸客户A")
    storage.batch_add_or_upsert_devices("离岸客户A", [
        {
            "name": "SRV-OFF-01",
            "ip": "10.99.1.10",
            "bmc_ip": "10.99.100.10",
            "device_type": "server",
            "vendor": "Dell",
            "model": "PowerEdge R740",
            "serial_number": "OFFSN001",
            "redfish_user": "root",
            "redfish_password": "TopSecretPassword99!",
            "preferred_protocols": ["redfish", "ipmi"],
        },
        {
            "name": "SW-OFF-01",
            "ip": "10.99.3.1",
            "device_type": "switch",
            "vendor": "H3C",
            "model": "S5560",
            "serial_number": "SWSN002",
            "ssh_user": "admin",
            "ssh_password": "SwitchSecret88!",
            "preferred_protocols": ["ssh"],
        },
    ])

    # 1. Export .tar.gz kit WITHOUT passwords
    r_tgz = client.post("/api/diag/export-portable-kit", json={
        "customer_name": "离岸客户A",
        "include_passwords": False,
        "archive_format": "tar.gz",
    })
    assert r_tgz.status_code == 200
    kit_dir = isolated_env / "extracted_kit"
    kit_dir.mkdir()
    kit_tar = isolated_env / "kit.tar.gz"
    kit_tar.write_bytes(r_tgz.content)
    with tarfile.open(kit_tar, "r:gz") as tf:
        members = {m.name.split("/", 1)[1]: m for m in tf.getmembers() if "/" in m.name}
        assert "portable_inspector.py" in members
        assert "run_linux.sh" in members
        assert "run_windows.bat" in members
        assert "device_list.xlsx" in members
        assert "config.json" in members
        assert sum(1 for k in members if k.startswith("tools/") and k.endswith(".json")) >= 22
        assert (members["run_linux.sh"].mode & 0o111) != 0  # Executable bit set!
        sh_bytes = tf.extractfile(members["run_linux.sh"]).read()
        assert b"\r\n" not in sh_bytes  # LF only for Linux
        bat_bytes = tf.extractfile(members["run_windows.bat"]).read()
        assert b"\r\n" in bat_bytes and all(b < 128 for b in bat_bytes)  # Pure ASCII + CRLF for Windows
        # Extract cleanly
        for m in tf.getmembers():
            rel = m.name.split("/", 1)[1] if "/" in m.name else m.name
            dest = kit_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if m.isfile():
                dest.write_bytes(tf.extractfile(m).read())

    # Also verify .zip export works
    r_zip = client.post("/api/diag/export-portable-kit", json={
        "customer_name": "离岸客户A",
        "include_passwords": True,
        "archive_format": "zip",
    })
    assert r_zip.status_code == 200 and r_zip.content[:2] == b"PK"

    # Verify runtime endpoint returns structured availability (portable/runtime is gitignored)
    rt_info = client.get("/api/diag/portable-runtime").json()
    assert isinstance(rt_info.get("available"), bool) and isinstance(rt_info.get("files"), list)

    # 2. Load portable_inspector.py in isolation & verify pure-stdlib XLSX reader (NO openpyxl!)
    spec = importlib.util.spec_from_file_location("portable_inspector_test", str(kit_dir / "portable_inspector.py"))
    pi = importlib.util.module_from_spec(spec)
    sys.modules["portable_inspector_test"] = pi
    spec.loader.exec_module(pi)

    loaded = pi.load_devices_file(kit_dir / "device_list.xlsx")
    assert len(loaded) == 2
    by_name = {d["name"]: d for d in loaded}
    assert by_name["SRV-OFF-01"]["preferred_protocols"][0] == "redfish"
    assert not by_name["SRV-OFF-01"].get("redfish_password")  # Passwords were excluded!
    assert by_name["SW-OFF-01"]["preferred_protocols"] == ["ssh"]

    tools = pi.load_tools(kit_dir / "tools")
    assert len(tools) >= 22
    m_srv = pi.match_tools(by_name["SRV-OFF-01"], tools)
    assert m_srv and m_srv[0]["protocol"] == "redfish"
    m_sw = pi.match_tools(by_name["SW-OFF-01"], tools)
    assert m_sw and m_sw[0]["protocol"] == "ssh"

    # 3. Simulate executing portable_inspector on a Redfish server with a critical sensor & secret password
    by_name["SRV-OFF-01"]["redfish_password"] = "TopSecretPassword99!"

    class FakeRF:
        def __init__(self, device, timeout=20):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def run_command(self, cmd, secrets):
            out_obj = {"Name": "System", "Status": {"Health": "Critical", "State": "Enabled"}}
            raw = json.dumps(out_obj) + " TopSecretPassword99!"
            return {
                "command_id": cmd["id"],
                "name": cmd["name"],
                "category": cmd.get("category", "system"),
                "command": cmd["command"],
                "protocol": "redfish",
                "ok": True,
                "output": pi.redact_secrets(raw, secrets),
                "error": "",
                "duration_ms": 12,
                "structured": out_obj,
            }

    run_dir = isolated_env / "portable_out" / "2026-12-27" / "20-15-00"
    run_dir.mkdir(parents=True)
    pi.StdlibRedfishClient = FakeRF
    rec = pi.inspect_device(by_name["SRV-OFF-01"], tools, None, 15, True, run_dir)
    assert rec["status"] == "success"
    assert "TopSecretPassword99!" not in (run_dir / rec["raw_txt_file"]).read_text(encoding="utf-8")

    manifest = {
        "job_id": "portable_test1",
        "source": "portable_inspector",
        "portable_bundle": True,
        "customer_name": "离岸客户A",
        "date_str": "2026-12-27",
        "time_str": "20-15-00",
        "total": 1,
        "succeeded": 1,
        "partial": 0,
        "failed": 0,
        "skipped": 0,
        "devices": [rec],
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    ret_tar = isolated_env / "returned_logs.tar.gz"
    with tarfile.open(ret_tar, "w:gz") as tf:
        for f in sorted(run_dir.iterdir()):
            tf.add(f, arcname=f"2026-12-27/20-15-00/{f.name}")

    # 4. Import returned .tar.gz back into InspectTool and generate Word report!
    r_imp = client.post("/api/diag/import-local", json={
        "customer_name": "离岸客户A",
        "paths": [str(ret_tar)],
        "auto_analyze": True,
        "use_ai": False,
        "inspector_name": "李工",
    })
    assert r_imp.status_code == 200, r_imp.text
    imp_data = r_imp.json()
    assert imp_data["parsed_count"] == 1
    assert imp_data["devices"][0]["source_format"] == "portable_result"
    assert imp_data["report"]["stats"]["critical"] == 1

    # Verify Word report contains real SN/model and zero AI wording
    docx_path = analyzer.resolve_report_file("离岸客户A", imp_data["report"]["docx_file"])
    doc = Document(str(docx_path))
    txt = "\n".join(p.text for p in doc.paragraphs)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                txt += "\n" + cell.text
    assert "OFFSN001" in txt and "PowerEdge R740" in txt
    for bad in ("分析引擎", "AI 综合诊断", "AI 模型", "规则引擎", "自动化巡检"):
        assert bad not in txt


def test_v023_redfish_catalog_excel_smart_import_and_semantics(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    from openpyxl import Workbook
    from app.main import app
    from app.services.protocols.base import CommandResult
    from app.services.protocols.redfish_client import RedfishClient, RedfishNotFound

    client = _auth_client()
    r_cat = client.get("/api/tools/redfish-catalog")
    assert r_cat.status_code == 200
    catalog = r_cat.json()["commands"]
    assert len(catalog) >= 25
    assert any("LogServices/*/Entries" in c["command"] for c in catalog)

    # 1. Smart Excel import: NO-IP rows are KEPT with blank IP; BMC-only, cred copy, 10.0.0.2/3, telnet handled
    wb = Workbook()
    ws = wb.active
    ws.title = "设备清单"
    ws.append(["设备名称*", "BMC/带外IP", "设备类型*", "厂家", "Redfish用户名", "Redfish密码", "SSH用户名", "SSH密码"])
    ws.append(["SRV-1", "192.168.10.1", "服务器", "Dell", "root", "pw1", "", ""])
    ws.append(["SW-1", "10.0.0.2/3", "交换机", "华为/超聚变", "admin", "pw2", "", ""])
    ws.append(["SW-2", "10.0.0.9 telnet", "交换机", "华为/超聚变", "admin", "pw3", "", ""])
    ws.append(["NO-IP", "", "存储设备", "Dell", "", "", "", ""])
    buf = io.BytesIO()
    wb.save(buf)

    devs, warns = excel_service.parse_devices_excel_with_report(buf.getvalue())
    assert len(devs) == 4
    by_n = {d["name"]: d for d in devs}
    assert by_n["SRV-1"]["bmc_ip"] == "192.168.10.1"
    assert by_n["SW-1"]["bmc_ip"] == "10.0.0.2" and by_n["SW-1"]["ip"] == ""
    assert "10.0.0.3" in by_n["SW-1"]["notes"]
    assert by_n["SW-1"]["ssh_user"] == "admin" and by_n["SW-1"]["ssh_password"] == "pw2"
    assert by_n["SW-2"]["bmc_ip"] == "10.0.0.9"
    assert by_n["NO-IP"]["bmc_ip"] == "" and by_n["NO-IP"]["ip"] == ""
    assert any("telnet" in w.lower() for w in warns)
    assert any("NO-IP" in w and "空地址" in w for w in warns)

    # Verify template removed 业务/管理IP* and allows importing IP-less devices into storage
    tpl_wb = __import__("openpyxl").load_workbook(config.EXCEL_TEMPLATE_FILE)
    tpl_hdr = [c.value for c in tpl_wb["设备清单"][1]]
    assert "业务/管理IP*" not in tpl_hdr and "BMC/带外IP" in tpl_hdr
    storage.create_customer("空IP测试")
    imp_res = storage.batch_add_or_upsert_devices("空IP测试", devs)
    assert imp_res["added"] == 4 and imp_res["skipped"] == 0
    reloaded = storage.list_devices("空IP测试")
    assert len(reloaded) == 4
    # Re-import keeps 4 (upserts NO-IP by name+type instead of duplicating)
    imp_res2 = storage.batch_add_or_upsert_devices("空IP测试", devs)
    assert imp_res2["added"] == 0 and imp_res2["updated"] == 4
    # Inspector skips NO-IP device cleanly instead of failing
    skip_dir = isolated_env / "skip_run"
    skip_dir.mkdir()
    no_ip_dev = next(d for d in reloaded if d["name"] == "NO-IP")
    skip_rec = inspector.inspect_single_device(no_ip_dev, ["redfish", "ssh"], {}, 5, "", True, skip_dir)
    assert skip_rec["status"] == "skipped"

    # 2. RedfishClient _smart_get (Storage -> Storages) and _wildcard_get (LogServices/*/Entries)
    rf = RedfishClient("127.0.0.1")
    fake_map = {
        "/redfish/v1/Systems/1": {"Storages": {"@odata.id": "/redfish/v1/Systems/1/Storages"}},
        "/redfish/v1/Systems/1/Storages": {"Members": [{"@odata.id": "/redfish/v1/Systems/1/Storages/0"}]},
        "/redfish/v1/Managers/1/LogServices": {"Members": [{"@odata.id": "/redfish/v1/Managers/1/LogServices/SEL"}]},
        "/redfish/v1/Managers/1/LogServices/SEL/Entries": {"Members": [{"Severity": "OK", "Message": "Normal"}]},
    }

    def fake_get_json(path: str):
        if path in fake_map:
            return fake_map[path]
        raise RedfishNotFound(f"404 {path}")

    monkeypatch.setattr(rf, "get_json", fake_get_json)
    st_data, st_uri = rf._smart_get("/redfish/v1/Systems/1/Storage")
    assert st_uri == "/redfish/v1/Systems/1/Storages"
    assert "Members" in st_data
    log_data, log_uri = rf._smart_get("/redfish/v1/Managers/1/LogServices/Log1/Entries")
    assert log_uri == "/redfish/v1/Managers/1/LogServices/*/Entries"
    assert log_data["MembersCount"] == 1

    # 3. Inspector stops fallback chain after Redfish collects data & counts 404 unsupported separately
    called_protos: list[str] = []

    class MockRF:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            called_protos.append("redfish")
            return self
        def __exit__(self, *a):
            pass
        def run_command(self, cmd, secrets):
            if "unsupported" in cmd["id"]:
                return CommandResult(command_id=cmd["id"], name=cmd["name"], category="logs", command=cmd["command"], protocol="redfish", ok=False, error="404", unsupported=True)
            return CommandResult(command_id=cmd["id"], name=cmd["name"], category="system", command=cmd["command"], protocol="redfish", ok=True, output='{"Status":{"Health":"OK"}}', structured={"Status": {"Health": "OK"}})

    class MockIPMI:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            called_protos.append("ipmi")
            return self
        def __exit__(self, *a):
            pass
        def run_command(self, cmd, secrets):
            raise AssertionError("IPMI should not run once Redfish collected data")

    monkeypatch.setattr(inspector, "open_redfish", lambda *a, **k: MockRF())
    monkeypatch.setattr(inspector, "open_ipmi", lambda *a, **k: MockIPMI())
    run_dir = isolated_env / "ins_run"
    run_dir.mkdir()
    rec = inspector.inspect_single_device(
        device={"id": "d1", "name": "SRV-RF", "ip": "10.0.1.1", "device_type": "server", "vendor": "浪潮", "preferred_protocols": ["redfish", "ipmi"], "redfish_user": "root", "ipmi_user": "root"},
        protocols=["redfish", "ipmi"],
        tool_overrides={},
        timeout=10,
        ipmitool_path="",
        redact_logs=True,
        run_dir=run_dir,
    )
    assert called_protos == ["redfish"]
    assert rec["status"] == "success"
    assert rec["commands_ok"] >= 1

    # 4. Analyzer ignores Margin temp sensors / UpperThreshold<=0 and downgrades >90d Critical SEL
    raw_rec = {
        "device_id": "d2",
        "device_name": "NF8480M5",
        "ip": "10.0.1.2",
        "device_type": "server",
        "vendor": "浪潮",
        "model": "NF8480M5",
        "status": "success",
        "tool_runs": [{
            "tool_id": "server_inspur_bmc",
            "tool_name": "浪潮",
            "protocol": "redfish",
            "commands": [
                {
                    "command_id": "rf_thermal",
                    "name": "温度",
                    "category": "thermal",
                    "protocol": "redfish",
                    "ok": True,
                    "structured": {
                        "Temperatures": [
                            {"Name": "CPU0_Margin_Temp", "ReadingCelsius": 42, "UpperThresholdCritical": 0.0, "Status": {"Health": "OK"}},
                            {"Name": "Inlet_Temp", "ReadingCelsius": 24, "UpperThresholdCritical": 45.0, "Status": {"Health": "OK"}},
                        ]
                    },
                },
                {
                    "command_id": "inspur_sel",
                    "name": "SEL",
                    "category": "logs",
                    "protocol": "redfish",
                    "ok": True,
                    "structured": {
                        "Members": [
                            {"Severity": "Critical", "Created": "2020-03-20T08:00:00Z", "Message": "Old power loss"},
                        ]
                    },
                },
                {
                    "command_id": "rf_bad",
                    "name": "未知项",
                    "category": "logs",
                    "protocol": "redfish",
                    "ok": False,
                    "error": "HTTP 404",
                    "unsupported": True,
                },
            ],
        }],
    }
    analyzed = analyzer.rule_analyze_device(raw_rec)
    assert analyzed["health_status"] != "critical"
    assert analyzed["health_status"] == "warning"
    assert any("历史记录" in str(f) for f in analyzed["findings"])
    assert not any("Margin" in str(f) for f in analyzed["findings"])


def test_v025_slim_offline_kit_and_curl_scripts(isolated_env: Path):
    import json
    import subprocess
    import tarfile
    from app.main import app

    client = _auth_client()
    storage.create_customer("离线脚本客户")
    res = storage.batch_add_or_upsert_devices("离线脚本客户", [
        {
            "name": "R740-01",
            "bmc_ip": "192.168.50.10",
            "device_type": "server",
            "vendor": "Dell",
            "redfish_user": "root",
            "redfish_password": "P@ss'w0rd$123!",
            "ipmi_user": "root",
            "ipmi_password": "P@ss'w0rd$123!",
            "preferred_protocols": ["redfish", "ipmi"],
        },
        {
            "name": "HW-S5700",
            "bmc_ip": "192.168.50.20",
            "device_type": "switch",
            "vendor": "华为/超聚变",
            "ssh_user": "admin",
            "ssh_password": "Sw$Pwd'456",
            "preferred_protocols": ["ssh"],
        },
        {
            "name": "NOT-SELECTED",
            "bmc_ip": "192.168.50.99",
            "device_type": "server",
            "vendor": "Dell",
            "redfish_user": "root",
            "redfish_password": "ignored",
            "preferred_protocols": ["redfish"],
        },
    ])
    assert res["added"] == 3
    devs = {d["name"]: d for d in storage.list_devices("离线脚本客户")}
    sel_ids = [devs["R740-01"]["id"], devs["HW-S5700"]["id"]]

    # 1. Linux slim kit (.tar.gz)
    r_lnx = client.post("/api/diag/export-portable-kit", json={
        "customer_name": "离线脚本客户",
        "device_ids": sel_ids,
        "protocols": ["redfish", "ipmi", "ssh"],
        "platform": "linux",
        "include_passwords": True,
        "include_python_runtime": False,
        "archive_format": "tar.gz",
    })
    assert r_lnx.status_code == 200, r_lnx.text
    lnx_tar = isolated_env / "lnx_kit.tar.gz"
    lnx_tar.write_bytes(r_lnx.content)
    with tarfile.open(lnx_tar, "r:gz") as tf:
        members = {m.name.split("/", 1)[1]: m for m in tf.getmembers() if "/" in m.name}
        assert "devices.json" in members
        assert "inspect_curl.sh" in members
        assert "run_linux.sh" in members
        assert "device_list.xlsx" not in members
        assert "inspect_curl.ps1" not in members
        assert not any(k.startswith("runtime/") for k in members)
        assert (members["inspect_curl.sh"].mode & 0o111) != 0
        sh_bytes = tf.extractfile(members["inspect_curl.sh"]).read()
        assert b"\r\n" not in sh_bytes
        sh_text = sh_bytes.decode("utf-8")
        assert "P@ss'\"'\"'w0rd$123!" in sh_text  # Proper POSIX single-quote escaping!
        assert "NOT-SELECTED" not in sh_text

        dj = json.loads(tf.extractfile(members["devices.json"]).read().decode("utf-8"))
        assert dj["device_count"] == 2
        by_n = {d["name"]: d for d in dj["devices"]}
        assert by_n["R740-01"]["ip"] == "192.168.50.10"
        assert by_n["R740-01"]["redfish"]["password"] == "P@ss'w0rd$123!"
        assert by_n["HW-S5700"]["ssh"]["password"] == "Sw$Pwd'456"
        assert "NOT-SELECTED" not in by_n
        assert "location" not in by_n["R740-01"] and "notes" not in by_n["R740-01"]

    # 2. Windows slim kit (.zip) + PowerShell AST syntax validation
    r_win = client.post("/api/diag/export-portable-kit", json={
        "customer_name": "离线脚本客户",
        "device_ids": sel_ids,
        "protocols": ["redfish", "ipmi", "ssh"],
        "platform": "windows",
        "include_passwords": True,
        "include_python_runtime": False,
        "archive_format": "zip",
    })
    assert r_win.status_code == 200, r_win.text
    win_zip = isolated_env / "win_kit.zip"
    win_zip.write_bytes(r_win.content)
    with zipfile.ZipFile(win_zip, "r") as zf:
        znames = {n.split("/", 1)[1]: n for n in zf.namelist() if "/" in n}
        assert "devices.json" in znames
        assert "inspect_curl.ps1" in znames
        assert "inspect_curl.bat" in znames
        assert "run_windows.bat" in znames
        assert "inspect_curl.sh" not in znames
        assert "device_list.xlsx" not in znames
        ps_bytes = zf.read(znames["inspect_curl.ps1"])
        assert ps_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for PowerShell 5.1
        bat_bytes = zf.read(znames["inspect_curl.bat"])
        assert b"\r\n" in bat_bytes and all(b < 128 for b in bat_bytes)
        ps_file = isolated_env / "inspect_curl.ps1"
        ps_file.write_bytes(ps_bytes)

    chk = subprocess.run(
        [
            "powershell", "-NoProfile", "-Command",
            f"$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('{ps_file}',[ref]$t,[ref]$e);if($e.Count -gt 0){{$e|ForEach-Object{{Write-Error $_.Message}};exit 1}};Write-Output 'PS_SYNTAX_OK'",
        ],
        capture_output=True, text=True, timeout=15,
    )
    assert chk.returncode == 0, f"PowerShell syntax error: {chk.stderr}"
    assert "PS_SYNTAX_OK" in chk.stdout

    # 3. Verify pure-Shell return archive (portable_shell + raw/<slug>/) imports & generates Word report
    ret_tar = isolated_env / "shell_ret.tar.gz"
    with tarfile.open(ret_tar, "w:gz") as tf:
        def add_bytes(arcname: str, b: bytes):
            ti = tarfile.TarInfo(name=arcname)
            ti.size = len(b)
            tf.addfile(ti, io.BytesIO(b))

        prefix = "2026-12-28/20-30-00"
        add_bytes(f"{prefix}/manifest.json", json.dumps({
            "job_id": "shell_20261228", "source": "portable_shell", "portable_bundle": True,
            "customer_name": "离线脚本客户", "date_str": "2026-12-28", "time_str": "20-30-00",
            "total": 1, "succeeded": 1, "partial": 0, "failed": 0, "skipped": 0,
        }).encode("utf-8"))
        slug = "01_R740-01_192.168.50.10"
        add_bytes(f"{prefix}/{slug}.txt", b"--- [OK] system ---\n")
        add_bytes(f"{prefix}/raw/{slug}/meta.json", json.dumps({
            "device_id": "old_id", "device_name": "R740-01", "ip": "192.168.50.10",
            "bmc_ip": "192.168.50.10", "device_type": "server", "vendor": "Dell", "slug": slug,
        }).encode("utf-8"))
        add_bytes(f"{prefix}/raw/{slug}/results.tsv", (
            "server_dell_idrac\tredfish\trf_system\tok\tsystem\t系统概要\tGET /redfish/v1/Systems/1\t120\trf_system.json\n"
            "server_dell_idrac\tredfish\tdell_lc_log\tok\tlogs\tLC日志\tGET /redfish/v1/Managers/1/LogServices/*/Entries\t200\t\n"
        ).encode("utf-8"))
        add_bytes(f"{prefix}/raw/{slug}/rf_system.json", json.dumps({
            "Model": "PowerEdge R740", "SerialNumber": "SHSN999", "Status": {"Health": "Critical", "State": "Enabled"},
        }).encode("utf-8"))
        add_bytes(f"{prefix}/raw/{slug}/dell_lc_log__1.json", json.dumps({
            "Members": [{"Severity": "OK", "Message": "All fine"}],
        }).encode("utf-8"))

    r_imp = client.post("/api/diag/import-local", json={
        "customer_name": "离线脚本客户",
        "paths": [str(ret_tar)],
        "auto_analyze": True,
        "use_ai": False,
        "inspector_name": "张工",
    })
    assert r_imp.status_code == 200, r_imp.text
    imp = r_imp.json()
    assert imp["parsed_count"] == 1
    assert imp["report"]["stats"]["critical"] == 1
    docx_p = analyzer.resolve_report_file("离线脚本客户", imp["report"]["docx_file"])
    doc = Document(str(docx_p))
    full = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
        c.text for t in doc.tables for row in t.rows for c in row.cells
    )
    assert "SHSN999" in full and "PowerEdge R740" in full


def test_v027_delete_tools_logs_and_reports(isolated_env: Path):
    from app.main import app

    client = _auth_client()
    info = demo_data.seed_demo_customer("删除测试客户")
    run_rel = f"{info['date_str']}/{info['time_str']}"
    rep = analyzer.analyze_and_generate_report("删除测试客户", info["date_str"], info["time_str"], use_ai=False)

    # 1. Delete report trio (.docx/.md/.json) + empty date dir cleanup
    assert client.post("/api/reports/delete", json={"customer_name": "删除测试客户", "path": "../evil"}).status_code == 400
    r_del_rep = client.post("/api/reports/delete", json={"customer_name": "删除测试客户", "path": rep["json_file"]})
    assert r_del_rep.status_code == 200 and r_del_rep.json()["deleted_files"] == 3
    assert analyzer.list_reports("删除测试客户") == []
    assert not (config.DATA_DIR / "删除测试客户" / "report" / info["date_str"]).exists()

    # 2. Delete single log file then full batch + empty date dir cleanup
    runs = client.get("/api/customers/删除测试客户/logs").json()["runs"]
    assert len(runs) == 1 and len(runs[0]["files"]) >= 2
    first_file = runs[0]["files"][0]["rel_path"]
    assert client.post("/api/logs/delete", json={"customer_name": "删除测试客户", "entries": ["../../x"]}).status_code == 400
    assert client.post("/api/logs/delete", json={"customer_name": "删除测试客户", "entries": [first_file]}).status_code == 200
    runs_after_file = client.get("/api/customers/删除测试客户/logs").json()["runs"]
    assert len(runs_after_file[0]["files"]) == len(runs[0]["files"]) - 1

    r_del_batch = client.post("/api/logs/delete", json={"customer_name": "删除测试客户", "entries": [run_rel]})
    assert r_del_batch.status_code == 200 and r_del_batch.json()["deleted"] == 1
    assert client.get("/api/customers/删除测试客户/logs").json()["runs"] == []
    assert not (config.LOG_DIR / "删除测试客户" / info["date_str"]).exists()

    # 3. Delete preset tool then restore via reset-presets
    assert client.delete("/api/tools/switch_ruijie_rgos").status_code == 200
    assert tool_registry.get_tool("switch_ruijie_rgos") is None
    assert client.post("/api/tools/reset-presets").status_code == 200
    assert tool_registry.get_tool("switch_ruijie_rgos") is not None


def test_v028_manual_template_report(isolated_env: Path):
    from app.main import app

    client = _auth_client()
    storage.create_customer("手工模版客户")
    storage.batch_add_or_upsert_devices("手工模版客户", [
        {"name": "SRV-01", "bmc_ip": "10.1.1.1", "device_type": "server", "vendor": "Dell", "model": "R740", "serial_number": "SN-SRV-1"},
        {"name": "STO-01", "bmc_ip": "", "device_type": "storage", "vendor": "Dell", "model": "SC9000", "serial_number": "SN-STO-1"},
        {"name": "SW-01", "bmc_ip": "10.1.3.1", "device_type": "switch", "vendor": "华为/超聚变", "model": "S5700", "serial_number": "SN-SW-1"},
    ])

    resp = client.post("/api/customers/手工模版客户/reports/manual-template")
    assert resp.status_code == 200 and resp.content[:2] == b"PK"
    doc = Document(io.BytesIO(resp.content))

    full_text = "\n".join(p.text for p in doc.paragraphs)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                full_text += "\n" + cell.text

    assert "{{" not in full_text
    assert "运行正常" in full_text
    for bad in ("分析引擎", "AI 综合诊断", "AI 模型", "规则引擎", "自动化巡检"):
        assert bad not in full_text

    # Locate Chapter 1.1, Chapter 2, Chapter 3, and Chapter 5 tables by header row
    dev_list_tbl = None
    summary_tbl = None
    anomaly_tbl = None
    checklist_tbls = []
    for tbl in doc.tables:
        hdr = [c.text.strip() for c in tbl.rows[0].cells]
        if hdr[:2] == ["序号", "设备名称"]:
            dev_list_tbl = tbl
        elif hdr == ["序号", "级别", "设备 / IP", "巡检项", "部件", "问题描述", "处理建议"]:
            anomaly_tbl = tbl
        elif hdr == ["序号", "巡检项", "检查内容", "巡检结果", "备注"]:
            checklist_tbls.append(tbl)

    assert dev_list_tbl is not None
    dl_text = "\n".join(c.text for r in dev_list_tbl.rows for c in r.cells)
    for tok in ("服务器（共 1 台）", "存储设备（共 1 台）", "交换机（共 1 台）", "SRV-01", "STO-01", "SW-01", "SN-STO-1", "正常"):
        assert tok in dl_text, f"Missing {tok} in Chapter 2"
    # Every non-header, non-category row must be marked 正常
    data_rows = [r for r in dev_list_tbl.rows[1:] if len({c._tc for c in r.cells}) > 1]
    assert len(data_rows) == 3
    assert all(r.cells[6].text.strip() == "正常" for r in data_rows)

    # Chapter 3 has header + 3 blank rows
    assert anomaly_tbl is not None and len(anomaly_tbl.rows) == 4
    assert all(c.text.strip() == "" for r in anomaly_tbl.rows[1:] for c in r.cells)

    # Chapter 5: grouped by type with independent subsection + table for every device
    assert len(checklist_tbls) == 3
    for sub in ("5.1 服务器（共 1 台）", "5.1.1 SRV-01（10.1.1.1）", "5.2 存储设备（共 1 台）", "5.2.1 STO-01（待填写）", "5.3 交换机（共 1 台）", "5.3.1 SW-01（10.1.3.1）"):
        assert sub in full_text, f"Missing {sub}"
    for ctbl in checklist_tbls:
        assert len(ctbl.rows) >= 10
        assert all(r.cells[3].text.strip() == "正常" for r in ctbl.rows[1:])
