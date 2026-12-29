"""Optional one-click demo customer with realistic simulated inspection logs."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from app.config import customer_log_dir
from app.services.storage import (
    batch_add_or_upsert_devices,
    create_customer,
    get_customer,
    list_devices,
    now_iso,
    write_json_atomic,
)


def seed_demo_customer(customer_name: str = "演示客户-华东机房") -> dict[str, Any]:
    """Create a sample customer, 4 representative devices, and simulated raw inspection logs."""
    if not get_customer(customer_name):
        create_customer(
            name=customer_name,
            description="内置演示数据：包含服务器、存储与交换机样本及模拟巡检日志",
            contact="张工 (演示)",
            location="上海张江 A 栋 3F 机房",
        )

    demo_devices = [
        {
            "name": "SRV-DELL-WEB01",
            "ip": "10.20.1.11",
            "bmc_ip": "10.20.100.11",
            "device_type": "server",
            "vendor": "Dell",
            "model": "PowerEdge R750",
            "serial_number": "DL98K23",
            "role": "核心业务节点",
            "location": "A01-U04",
            "preferred_protocols": ["redfish", "ipmi"],
            "redfish_user": "root",
            "ipmi_user": "root",
            "default_tool_id": "server_dell_idrac",
            "tags": ["生产", "演示"],
            "notes": "模拟健康设备样本",
        },
        {
            "name": "SRV-HW-DB02",
            "ip": "10.20.1.22",
            "bmc_ip": "10.20.100.22",
            "device_type": "server",
            "vendor": "华为/超聚变",
            "model": "2288H V6",
            "serial_number": "HW2288V6-0092",
            "role": "数据库节点",
            "location": "A01-U10",
            "preferred_protocols": ["redfish"],
            "redfish_user": "Administrator",
            "default_tool_id": "server_huawei_ibmc",
            "tags": ["数据库", "演示"],
            "notes": "模拟含硬盘警告与 PSU 异常设备样本",
        },
        {
            "name": "STO-OCEAN-01",
            "ip": "10.20.2.10",
            "device_type": "storage",
            "vendor": "华为/超聚变",
            "model": "OceanStor 5310",
            "serial_number": "210235G7H80012",
            "role": "主生产存储",
            "location": "A02-U06",
            "preferred_protocols": ["ssh"],
            "ssh_user": "admin",
            "default_tool_id": "storage_huawei_oceanstor",
            "tags": ["存储", "演示"],
            "notes": "模拟含容量警告的存储样本",
        },
        {
            "name": "SW-H3C-CORE01",
            "ip": "10.20.3.1",
            "device_type": "switch",
            "vendor": "H3C",
            "model": "S7506E-X",
            "serial_number": "H3CS7506-202501",
            "role": "核心交换机",
            "location": "N01-U18",
            "preferred_protocols": ["ssh"],
            "ssh_user": "admin",
            "default_tool_id": "switch_h3c_comware",
            "tags": ["核心网络", "演示"],
            "notes": "模拟含风扇/光模块告警样本",
        },
    ]
    batch_add_or_upsert_devices(customer_name, demo_devices, update_existing=True)
    devs = {d["name"]: d for d in list_devices(customer_name)}

    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    run_dir = customer_log_dir(customer_name, date_str, time_str)
    run_dir.mkdir(parents=True, exist_ok=True)

    ts = now_iso()

    # Simulated records
    records = [
        {
            "dev": devs["SRV-DELL-WEB01"],
            "status": "success",
            "tool_runs": [{
                "tool_id": "server_dell_idrac",
                "tool_name": "Dell PowerEdge / iDRAC 巡检",
                "protocol": "redfish",
                "connection_error": "",
                "ok_count": 2,
                "fail_count": 0,
                "commands": [
                    {
                        "command_id": "rf_system",
                        "name": "系统概要与健康状态",
                        "category": "system",
                        "command": "GET /redfish/v1/Systems/System.Embedded.1",
                        "protocol": "redfish",
                        "ok": True,
                        "duration_ms": 145,
                        "structured": {
                            "Name": "System",
                            "Manufacturer": "Dell Inc.",
                            "Model": "PowerEdge R750",
                            "SerialNumber": "DL98K23",
                            "Status": {"State": "Enabled", "Health": "OK", "HealthRollup": "OK"},
                        },
                        "output": json.dumps({"Model": "PowerEdge R750", "Status": {"Health": "OK", "HealthRollup": "OK"}}, ensure_ascii=False, indent=2),
                        "error": "",
                    },
                    {
                        "command_id": "rf_thermal",
                        "name": "温度与风扇传感器",
                        "category": "thermal",
                        "command": "GET /redfish/v1/Chassis/System.Embedded.1/Thermal",
                        "protocol": "redfish",
                        "ok": True,
                        "duration_ms": 162,
                        "structured": {
                            "Temperatures": [
                                {"Name": "Inlet Temp", "ReadingCelsius": 23, "UpperThresholdNonCritical": 42, "UpperThresholdCritical": 47, "Status": {"Health": "OK"}},
                                {"Name": "CPU1 Temp", "ReadingCelsius": 54, "UpperThresholdNonCritical": 85, "UpperThresholdCritical": 95, "Status": {"Health": "OK"}},
                            ],
                            "Fans": [
                                {"Name": "Fan1A", "Reading": 5600, "ReadingUnits": "RPM", "Status": {"State": "Enabled", "Health": "OK"}},
                            ],
                        },
                        "output": "Inlet Temp: 23C (OK), CPU1 Temp: 54C (OK), Fan1A: 5600 RPM (OK)",
                        "error": "",
                    },
                ],
            }],
        },
        {
            "dev": devs["SRV-HW-DB02"],
            "status": "success",
            "tool_runs": [{
                "tool_id": "server_huawei_ibmc",
                "tool_name": "华为/超聚变 FusionServer iBMC 巡检",
                "protocol": "redfish",
                "connection_error": "",
                "ok_count": 3,
                "fail_count": 0,
                "commands": [
                    {
                        "command_id": "rf_power",
                        "name": "电源模块与功耗",
                        "category": "power",
                        "command": "GET /redfish/v1/Chassis/1/Power",
                        "protocol": "redfish",
                        "ok": True,
                        "duration_ms": 190,
                        "structured": {
                            "PowerControl": [{"PowerConsumedWatts": 342}],
                            "PowerSupplies": [
                                {"Name": "PSU1", "Status": {"State": "Enabled", "Health": "OK"}},
                                {"Name": "PSU2", "Status": {"State": "Enabled", "Health": "Critical"}},
                            ],
                        },
                        "output": json.dumps({"PSU1": "OK", "PSU2": "Critical", "PowerConsumedWatts": 342}, ensure_ascii=False, indent=2),
                        "error": "",
                    },
                    {
                        "command_id": "rf_storage",
                        "name": "存储控制器与物理硬盘",
                        "category": "storage",
                        "command": "GET /redfish/v1/Systems/1/Storage",
                        "protocol": "redfish",
                        "ok": True,
                        "duration_ms": 220,
                        "structured": {
                            "Drives": [
                                {"Name": "Disk Slot 0", "Status": {"State": "Enabled", "Health": "OK"}},
                                {"Name": "Disk Slot 3", "Status": {"State": "Enabled", "Health": "Warning"}},
                            ]
                        },
                        "output": json.dumps({"Disk Slot 3": "Warning - Predictive Failure"}, ensure_ascii=False, indent=2),
                        "error": "",
                    },
                    {
                        "command_id": "hw_log",
                        "name": "iBMC 系统事件日志",
                        "category": "logs",
                        "command": "GET /redfish/v1/Systems/1/LogServices/Log1/Entries",
                        "protocol": "redfish",
                        "ok": True,
                        "duration_ms": 150,
                        "structured": {
                            "Members": [
                                {"Created": ts, "Severity": "Critical", "Message": "PSU2 input power lost, redundancy degraded."}
                            ]
                        },
                        "output": f"{ts} Critical: PSU2 input power lost, redundancy degraded.",
                        "error": "",
                    },
                ],
            }],
        },
        {
            "dev": devs["STO-OCEAN-01"],
            "status": "success",
            "tool_runs": [{
                "tool_id": "storage_huawei_oceanstor",
                "tool_name": "华为 OceanStor 存储 SSH 巡检",
                "protocol": "ssh",
                "connection_error": "",
                "ok_count": 2,
                "fail_count": 0,
                "commands": [
                    {
                        "command_id": "os_sys",
                        "name": "系统版本与状态",
                        "category": "system",
                        "command": "show system general",
                        "protocol": "ssh",
                        "ok": True,
                        "duration_ms": 310,
                        "structured": None,
                        "output": "System Name : OceanStor-5310\nHealth Status : Normal\nRunning Status : Normal\nProduct Version : V500R007C60",
                        "error": "",
                    },
                    {
                        "command_id": "os_alarm",
                        "name": "当前活动告警",
                        "category": "logs",
                        "command": "show alarm current",
                        "protocol": "ssh",
                        "ok": True,
                        "duration_ms": 280,
                        "structured": None,
                        "output": "Warning | StoragePool_01 capacity usage reached 86%, threshold is 85%.\n",
                        "error": "",
                    },
                ],
            }],
        },
        {
            "dev": devs["SW-H3C-CORE01"],
            "status": "success",
            "tool_runs": [{
                "tool_id": "switch_h3c_comware",
                "tool_name": "H3C Comware 交换机巡检",
                "protocol": "ssh",
                "connection_error": "",
                "ok_count": 3,
                "fail_count": 0,
                "commands": [
                    {
                        "command_id": "h3c_cpu",
                        "name": "CPU 利用率",
                        "category": "cpu",
                        "command": "display cpu-usage",
                        "protocol": "ssh",
                        "ok": True,
                        "duration_ms": 220,
                        "structured": None,
                        "output": "Slot 1 CPU usage: 28% in last 5 minutes",
                        "error": "",
                    },
                    {
                        "command_id": "h3c_opt",
                        "name": "光模块告警信息",
                        "category": "network",
                        "command": "display transceiver alarm interface",
                        "protocol": "ssh",
                        "ok": True,
                        "duration_ms": 240,
                        "structured": None,
                        "output": "Ten-GigabitEthernet1/0/12: Rx power low warning alarm (-14.8 dBm)",
                        "error": "",
                    },
                    {
                        "command_id": "h3c_env",
                        "name": "环境温度状态",
                        "category": "thermal",
                        "command": "display environment",
                        "protocol": "ssh",
                        "ok": True,
                        "duration_ms": 180,
                        "structured": None,
                        "output": "System temperature: 41 C (normal)",
                        "error": "",
                    },
                ],
            }],
        },
    ]

    manifest_devices = []
    for item in records:
        d = item["dev"]
        stem = f"{d['name']}_{d['ip']}"
        json_name = f"{stem}.json"
        txt_name = f"{stem}.txt"
        rec = {
            "device_id": d["id"],
            "device_name": d["name"],
            "ip": d["ip"],
            "bmc_ip": d.get("bmc_ip", ""),
            "device_type": d["device_type"],
            "vendor": d["vendor"],
            "model": d["model"],
            "serial_number": d["serial_number"],
            "location": d["location"],
            "role": d["role"],
            "inspected_at": ts,
            "status": item["status"],
            "commands_ok": sum(tr["ok_count"] for tr in item["tool_runs"]),
            "commands_failed": 0,
            "connection_errors": 0,
            "tool_runs": item["tool_runs"],
            "raw_txt_file": txt_name,
            "raw_json_file": json_name,
        }
        write_json_atomic(run_dir / json_name, rec)
        txt_lines = [f"=== {d['name']} ({d['ip']}) 模拟巡检原始输出 ===", f"时间: {ts}", ""]
        for tr in item["tool_runs"]:
            txt_lines.append(f"### {tr['tool_name']} ({tr['protocol']})")
            for c in tr["commands"]:
                txt_lines.append(f"--- [OK] {c['name']} | {c['command']} ---")
                txt_lines.append(str(c["output"]))
                txt_lines.append("")
        (run_dir / txt_name).write_text("\n".join(txt_lines), encoding="utf-8")
        manifest_devices.append({
            "device_id": d["id"],
            "device_name": d["name"],
            "ip": d["ip"],
            "device_type": d["device_type"],
            "vendor": d["vendor"],
            "status": item["status"],
            "commands_ok": rec["commands_ok"],
            "commands_failed": 0,
            "raw_txt_file": txt_name,
            "raw_json_file": json_name,
            "error": "",
        })

    write_json_atomic(run_dir / "manifest.json", {
        "job_id": "demo-seed",
        "customer_name": customer_name,
        "date_str": date_str,
        "time_str": time_str,
        "started_at": ts,
        "finished_at": ts,
        "protocols": ["redfish", "ssh"],
        "total": len(manifest_devices),
        "succeeded": len(manifest_devices),
        "partial": 0,
        "failed": 0,
        "skipped": 0,
        "devices": manifest_devices,
    })

    return {
        "customer_name": customer_name,
        "device_count": len(demo_devices),
        "date_str": date_str,
        "time_str": time_str,
        "log_dir": f"log/{customer_name}/{date_str}/{time_str}",
    }
