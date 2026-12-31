"""Tests for multi-sheet asset ledger Excel export, offline asset import, and pause/resume/stop controls."""

from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import config
from app.main import app
from app.services import asset_collector, excel_service, offline_asset_importer, storage
from app.services.protocols.redfish_client import RedfishClient
from tests.test_v040 import _admin_client, isolated_env  # noqa: F401


def test_multisheet_asset_ledger_excel_structure_and_pnsn(isolated_env: Path):
    storage.create_customer("台账客户")
    d1 = storage.add_device("台账客户", {
        "name": "SRV-CORE:01/A*VeryLongDeviceNameOverThirtyOneChars",
        "bmc_ip": "10.1.1.11",
        "device_type": "server",
        "vendor": "Dell",
        "model": "PowerEdge R750",
        "serial_number": "ABC1234",
        "location": "A机房-U01",
    })
    d2 = storage.add_device("台账客户", {
        "name": "SRV-CORE:01/A*VeryLongDeviceNameOverThirtyOneChars",  # colliding sheet name!
        "bmc_ip": "10.1.1.12",
        "device_type": "server",
        "vendor": "H3C",
        "model": "R4900 G5",
    })
    d3 = storage.add_device("台账客户", {
        "name": "SW-UNCOLLECTED-01",
        "bmc_ip": "10.1.1.99",
        "device_type": "switch",
        "vendor": "H3C",
        "model": "S6850",
    })
    # d1 has full collected PN/SN components; d2 collected summary only; d3 uncollected
    storage.merge_device_asset("台账客户", d1["id"], {
        "vendor": "Dell",
        "model": "PowerEdge R750",
        "serial_number": "ABC1234",
        "bios_version": "1.14.2",
        "bmc_version": "7.00.30",
        "cpu_summary": "2x Intel Xeon Gold 6338",
        "memory_summary": "256 GiB (8 条)",
        "source_protocol": "redfish",
        "asset_source": "online",
        "collected_at": "2026-12-31 15:00:00",
        "components": [
            {"category": "CPU", "slot": "CPU1", "name": "Intel Xeon Gold 6338", "manufacturer": "Intel", "model": "6338", "part_number": "PN-CPU-001", "serial_number": "SN-CPU-001", "spec": "32C / 64T", "firmware": "06-6A", "status": "正常"},
            {"category": "内存", "slot": "DIMM_A1", "name": "32GB DDR4", "manufacturer": "Samsung", "model": "RDIMM", "part_number": "M393A4K40EB3", "serial_number": "SN-DIMM-A1", "spec": "32 GiB / 3200 MT/s", "firmware": "", "status": "正常"},
            {"category": "硬盘", "slot": "Bay0", "name": "NVMe SSD", "manufacturer": "Kioxia", "model": "CD6", "part_number": "KCD6XLUL", "serial_number": "SN-NVME-00", "spec": "1.75 TiB / SSD", "firmware": "0105", "status": "正常"},
            {"category": "电源", "slot": "PSU1", "name": "PSU 1400W", "manufacturer": "Dell", "model": "EPP", "part_number": "0RN0J2", "serial_number": "CN0RN0J2", "spec": "1400 W", "firmware": "00.1D", "status": "正常"},
        ],
    })
    storage.merge_device_asset("台账客户", d2["id"], {
        "vendor": "H3C",
        "model": "R4900 G5",
        "serial_number": "H3CSN002",
        "source_protocol": "ipmi(pyghmi)",
        "asset_source": "online",
        "collected_at": "2026-12-31 15:01:00",
        "components": [],
    })

    devs = storage.list_devices("台账客户")
    xlsx = excel_service.export_assets_excel_bytes("台账客户", devs)
    wb = load_workbook(io.BytesIO(xlsx))

    # Sheet 1 = 总览, Sheet 2 = 列表, Sheets 3..5 = one per device (all <= 31 chars, unique)
    assert wb.sheetnames[0] == "总览"
    assert wb.sheetnames[1] == "列表"
    assert len(wb.sheetnames) == 5
    assert all(len(n) <= 31 for n in wb.sheetnames)
    assert len(set(n.lower() for n in wb.sheetnames)) == 5

    ws_ov = wb["总览"]
    assert ws_ov["A5"].value == 3  # total devices
    assert ws_ov["B5"].value == 2  # collected
    assert ws_ov["C5"].value == 1  # uncollected
    assert ws_ov["F5"].value == 4  # components
    assert ws_ov["G5"].value == 4  # with PN
    assert ws_ov["H5"].value == 4  # with SN

    ws_list = wb["列表"]
    assert ws_list["B2"].hyperlink is not None and wb.sheetnames[2] in ws_list["B2"].hyperlink.target
    assert ws_list["C2"].value == "已采集"
    assert ws_list["C4"].value == "未采集"

    # Detail sheet for d1 contains all PN/SN values
    d1_text = "\n".join(str(cell.value or "") for row in wb[wb.sheetnames[2]].iter_rows() for cell in row)
    for expected in ("PN-CPU-001", "SN-CPU-001", "M393A4K40EB3", "SN-DIMM-A1", "KCD6XLUL", "SN-NVME-00", "0RN0J2", "CN0RN0J2"):
        assert expected in d1_text, f"Missing {expected} in d1 sheet"

    # Detail sheet for d3 (uncollected) shows basic info + uncollected hint
    d3_text = "\n".join(str(cell.value or "") for row in wb[wb.sheetnames[4]].iter_rows() for cell in row)
    assert "SW-UNCOLLECTED-01" in d3_text
    assert "尚未采集详细资产信息" in d3_text


def test_offline_asset_import_json_and_go_zip(isolated_env: Path):
    client = _admin_client()
    storage.create_customer("离线资产客户")
    storage.add_device("离线资产客户", {"name": "SRV-OFF-01", "bmc_ip": "10.9.0.1", "device_type": "server"})

    # 1) InspectTool asset export JSON round-trip (matches existing SRV-OFF-01 by IP)
    payload_json = {
        "customer_name": "离线资产客户",
        "assets": [
            {
                "name": "SRV-OFF-01",
                "bmc_ip": "10.9.0.1",
                "device_type": "server",
                "vendor": "Dell",
                "model": "R740",
                "serial_number": "DELL740SN",
                "asset_info": {
                    "vendor": "Dell",
                    "model": "R740",
                    "serial_number": "DELL740SN",
                    "components": [
                        {"category": "内存", "slot": "A1", "name": "64GB DDR4", "part_number": "PN-MEM-64", "serial_number": "SN-MEM-64", "status": "正常"},
                    ],
                },
            }
        ],
    }
    r1 = client.post(
        "/api/customers/离线资产客户/assets/import-offline",
        files=[("files", ("assets.json", json.dumps(payload_json, ensure_ascii=False).encode("utf-8"), "application/json"))],
        data={"create_missing": "false"},
    )
    assert r1.status_code == 200, r1.text
    j1 = r1.json()
    assert j1["updated"] == 1 and j1["created"] == 0 and j1["total_components"] == 1

    # 2) Go tool results.zip creates unmatched storage array when create_missing=true
    go_res = {
        "device": {"id": "sto1", "name": "UNITY-OFF-01", "host": "10.9.0.21", "family": "dell_unity", "vendor": "Dell", "model": "Unity 480", "serial_number": "UNI480SN"},
        "overall": "ok",
        "items": [{"name": "health", "title": "健康", "status": "ok"}],
        "snapshot": {
            "drives": [{"slot": "DPE_0_0", "model": "SAS1200", "part_number": "PN-DRV-1", "serial_number": "SN-DRV-1", "capacity_gb": 1200, "status": "ok"}],
        },
    }
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("batch.json", json.dumps({"tool_id": "storage_inspect_tool", "date": "2026-12-31"}))
        zf.writestr("unity.json", json.dumps(go_res))

    r2 = client.post(
        "/api/customers/离线资产客户/assets/import-offline",
        files=[("files", ("results.zip", zbuf.getvalue(), "application/zip"))],
        data={"create_missing": "true"},
    )
    assert r2.status_code == 200, r2.text
    j2 = r2.json()
    assert j2["created"] == 1 and j2["total_components"] >= 2

    # Export Excel via API & confirm both devices' PN/SN are present
    rx = client.get("/api/customers/离线资产客户/assets/export?fmt=excel")
    assert rx.status_code == 200
    wb = load_workbook(io.BytesIO(rx.content))
    all_text = "\n".join(str(c.value or "") for sn in wb.sheetnames for row in wb[sn].iter_rows() for c in row)
    assert "PN-MEM-64" in all_text and "SN-MEM-64" in all_text
    assert "PN-DRV-1" in all_text and "SN-DRV-1" in all_text


def test_asset_collect_job_pause_resume_and_stop(isolated_env: Path, monkeypatch):
    client = _admin_client()
    storage.create_customer("暂停停止客户")
    ids = []
    for i in range(6):
        d = storage.add_device("暂停停止客户", {"name": f"DEV-{i}", "bmc_ip": f"10.8.0.{i+1}", "device_type": "server", "redfish_user": "u", "redfish_password": "p"})
        ids.append(d["id"])

    started_evt = threading.Event()

    def fake_collect(device, protocols=None, timeout=15, *, cancel_event=None):
        started_evt.set()
        for _ in range(15):
            if cancel_event is not None and cancel_event.is_set():
                raise asset_collector.AssetCollectCancelled("cancelled")
            time.sleep(0.05)
        return {"vendor": "Dell", "model": "R750", "serial_number": f"SN-{device['name']}", "source_protocol": "redfish", "components": []}

    monkeypatch.setattr(asset_collector, "collect_device_asset", fake_collect)

    # Start with concurrency=1 so pause/stop deterministically holds queued devices
    r = client.post("/api/customers/暂停停止客户/assets/collect", json={"device_ids": ids, "concurrency": 1, "timeout": 10})
    assert r.status_code == 200, r.text
    job_id = r.json()["job"]["job_id"]
    assert started_evt.wait(timeout=3.0)

    rp = client.post(f"/api/assets/jobs/{job_id}/pause")
    assert rp.status_code == 200 and rp.json()["job"]["status"] == "paused"

    rr = client.post(f"/api/assets/jobs/{job_id}/resume")
    assert rr.status_code == 200 and rr.json()["job"]["status"] == "running"

    rs = client.post(f"/api/assets/jobs/{job_id}/stop")
    assert rs.status_code == 200 and rs.json()["job"]["status"] in {"stopping", "cancelled"}

    final = None
    for _ in range(40):
        final = client.get(f"/api/assets/jobs/{job_id}").json()["job"]
        if final["status"] in {"cancelled", "completed", "failed"}:
            break
        time.sleep(0.1)
    assert final and final["status"] == "cancelled"
    assert final["skipped"] >= 1
    assert final["completed"] == len(ids)


def test_redfish_collect_asset_extracts_components_pnsn():
    mock_map = {
        "/redfish/v1/Systems/1": {"Name": "System", "Manufacturer": "Dell Inc.", "Model": "PowerEdge R750", "SKU": "SVC123", "SerialNumber": "CN123", "BiosVersion": "1.12", "PowerState": "On", "Status": {"HealthRollup": "OK"}},
        "/redfish/v1/Chassis/1": {"Id": "Chassis1", "Manufacturer": "Dell Inc.", "Model": "R750", "PartNumber": "CH-PN", "SerialNumber": "CH-SN", "Status": {"Health": "OK"}},
        "/redfish/v1/Managers/1": {"Id": "iDRAC", "Name": "iDRAC9", "FirmwareVersion": "7.00", "Status": {"Health": "OK"}},
        "/redfish/v1/Systems/1/Processors": {"Members": [{"@odata.id": "/redfish/v1/Systems/1/Processors/CPU1"}]},
        "/redfish/v1/Systems/1/Processors/CPU1": {"Socket": "CPU1", "Manufacturer": "Intel", "Model": "Xeon 6338", "PartNumber": "CPU-PN1", "SerialNumber": "CPU-SN1", "TotalCores": 32, "TotalThreads": 64, "Status": {"State": "Enabled", "Health": "OK"}},
        "/redfish/v1/Systems/1/Memory": {"Members": [{"@odata.id": "/redfish/v1/Systems/1/Memory/A1"}, {"@odata.id": "/redfish/v1/Systems/1/Memory/A2"}]},
        "/redfish/v1/Systems/1/Memory/A1": {"DeviceLocator": "A1", "Manufacturer": "Micron", "PartNumber": "MEM-PN1", "SerialNumber": "MEM-SN1", "CapacityMiB": 32768, "MemoryDeviceType": "DDR4", "OperatingSpeedMhz": 3200, "Status": {"State": "Enabled", "Health": "OK"}},
        "/redfish/v1/Systems/1/Memory/A2": {"DeviceLocator": "A2", "Status": {"State": "Absent"}},
        "/redfish/v1/Systems/1/Storage": {"Members": [{"@odata.id": "/redfish/v1/Systems/1/Storage/RAID1"}]},
        "/redfish/v1/Systems/1/Storage/RAID1": {"Id": "RAID1", "StorageControllers": [{"Name": "PERC H755", "Model": "H755", "PartNumber": "RAID-PN", "SerialNumber": "RAID-SN", "FirmwareVersion": "52.26", "Status": {"Health": "OK"}}], "Drives": [{"@odata.id": "/redfish/v1/Systems/1/Storage/RAID1/Drives/D0"}]},
        "/redfish/v1/Systems/1/Storage/RAID1/Drives/D0": {"Id": "D0", "Manufacturer": "Samsung", "Model": "PM9A3", "PartNumber": "DRV-PN1", "SerialNumber": "DRV-SN1", "CapacityBytes": 960 * 1024 ** 3, "MediaType": "SSD", "Protocol": "NVMe", "Revision": "GDC5", "Status": {"Health": "OK"}},
        "/redfish/v1/Chassis/1/Power": {"PowerSupplies": [{"MemberId": "PSU1", "Manufacturer": "Dell", "Model": "PWR1400", "PartNumber": "PSU-PN1", "SerialNumber": "PSU-SN1", "PowerCapacityWatts": 1400, "Status": {"Health": "OK"}}]},
        "/redfish/v1/Chassis/1/Thermal": {"Fans": [{"MemberId": "Fan1", "Name": "Fan 1", "PartNumber": "FAN-PN1", "SerialNumber": "FAN-SN1", "Reading": 7200, "ReadingUnits": "RPM", "Status": {"Health": "OK"}}]},
    }
    rf = RedfishClient("127.0.0.1")
    rf._ids = {"system_id": "1", "chassis_id": "1", "manager_id": "1"}
    rf.get_json = lambda path: mock_map[path] if path in mock_map else (_ for _ in ()).throw(KeyError(path))
    info = rf.collect_asset()
    assert info["serial_number"] == "SVC123"
    pns = {c["part_number"] for c in info["components"] if c["part_number"]}
    sns = {c["serial_number"] for c in info["components"] if c["serial_number"]}
    assert {"CPU-PN1", "MEM-PN1", "RAID-PN", "DRV-PN1", "PSU-PN1", "FAN-PN1"}.issubset(pns)
    assert {"CPU-SN1", "MEM-SN1", "RAID-SN", "DRV-SN1", "PSU-SN1", "FAN-SN1"}.issubset(sns)
    # Absent DIMM A2 must be skipped
    assert not any(c["slot"] == "A2" for c in info["components"])


def test_demo_seed_has_verified_checks_and_collected_pnsn_assets(isolated_env: Path):
    from app.services import demo_data

    demo_data.seed_demo_customer("演示客户-测试")
    devs = storage.list_devices("演示客户-测试")
    assert len(devs) == 4
    for d in devs:
        assert d["last_check_status"] == "online"
        assert d["last_check_protocol"] in {"redfish", "ssh"}
        ai = d.get("asset_info") or {}
        assert ai.get("collected_at")
        comps = ai.get("components") or []
        assert len(comps) >= 6
        assert any(c.get("part_number") for c in comps)
        assert any(c.get("serial_number") for c in comps)

    xlsx = excel_service.export_assets_excel_bytes("演示客户-测试", devs)
    wb = load_workbook(io.BytesIO(xlsx))
    assert wb.sheetnames[:2] == ["总览", "列表"]
    assert len(wb.sheetnames) == 6  # 总览 + 列表 + 4 devices
    assert wb["总览"]["B5"].value == 4  # all 4 collected
    assert wb["总览"]["F5"].value >= 40  # rich components count


def test_shutdown_api_requires_admin_and_invokes_callback(isolated_env: Path):
    from app.services import runtime_control

    client = _admin_client()
    called = threading.Event()
    runtime_control.register_shutdown_callback(lambda: called.set())
    try:
        # Viewer must be rejected (403)
        rv = client.post("/api/users", json={"username": "ro_user", "password": "ViewerPassword1!", "role": "viewer"})
        assert rv.status_code == 200, rv.text
        from fastapi.testclient import TestClient
        from app.main import app

        vc = TestClient(app)
        assert vc.post("/api/auth/login", json={"username": "ro_user", "password": "ViewerPassword1!"}).status_code == 200
        assert vc.post("/api/settings/shutdown").status_code == 403
        assert not called.is_set()

        # Admin triggers graceful shutdown callback
        rs = client.post("/api/settings/shutdown")
        assert rs.status_code == 200 and rs.json()["managed"] is True
        assert called.wait(timeout=2.0)
    finally:
        runtime_control.register_shutdown_callback(None)

    # Without callback registered, returns managed=False safely without killing process
    rs2 = client.post("/api/settings/shutdown")
    assert rs2.status_code == 200 and rs2.json()["managed"] is False
