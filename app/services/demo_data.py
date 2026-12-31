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
    merge_device_asset,
    now_iso,
    update_device_check_state,
    update_device_inspection_state,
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

    ts = now_iso()

    # Populate simulated connectivity check results & full component PN/SN asset inventories
    demo_checks: dict[str, dict[str, Any]] = {
        "SRV-DELL-WEB01": {"status": "online", "protocol": "redfish", "elapsed_ms": 138, "vendor": "Dell", "model": "PowerEdge R750", "serial_number": "DL98K23", "bmc_version": "7.00.30.00"},
        "SRV-HW-DB02": {"status": "online", "protocol": "redfish", "elapsed_ms": 164, "vendor": "华为/超聚变", "model": "2288H V6", "serial_number": "HW2288V6-0092", "bmc_version": "6.50.02.10"},
        "STO-OCEAN-01": {"status": "online", "protocol": "ssh", "elapsed_ms": 246, "vendor": "华为/超聚变", "model": "OceanStor 5310", "serial_number": "210235G7H80012", "bmc_version": "V500R007C60"},
        "SW-H3C-CORE01": {"status": "online", "protocol": "ssh", "elapsed_ms": 192, "vendor": "H3C", "model": "S7506E-X", "serial_number": "H3CS7506-202501", "bmc_version": "7.1.070 R7628"},
    }

    demo_assets: dict[str, dict[str, Any]] = {
        "SRV-DELL-WEB01": {
            "vendor": "Dell",
            "model": "PowerEdge R750",
            "serial_number": "DL98K23",
            "hostname": "web-node-01.demo.local",
            "bios_version": "1.14.2",
            "bmc_version": "7.00.30.00",
            "os_or_firmware": "DL98K23",
            "cpu_summary": "2x Intel Xeon Gold 6338 (64C/128T)",
            "cpu_count": 2,
            "memory_gb": 256.0,
            "memory_summary": "256 GiB (8 条 DDR4 3200)",
            "disk_count": 4,
            "disk_summary": "4 块硬盘，约 5.27 TB",
            "nic_summary": "2 张网卡 / 4 个网口",
            "power_state": "On",
            "health_status": "healthy",
            "source_protocol": "redfish",
            "asset_source": "online",
            "collected_at": ts,
            "components": [
                {"category": "主板/机箱", "slot": "System", "name": "PowerEdge R750 主板", "manufacturer": "Dell Inc.", "model": "06CWX8", "part_number": "06CWX8", "serial_number": "CN74751D01001", "spec": "2U 机架式", "firmware": "1.14.2", "status": "正常"},
                {"category": "主板/机箱", "slot": "iDRAC", "name": "iDRAC9 Enterprise", "manufacturer": "Dell Inc.", "model": "iDRAC9", "part_number": "0G8R1A", "serial_number": "CNIDRAC9001", "spec": "带外管理卡", "firmware": "7.00.30.00", "status": "正常"},
                {"category": "CPU", "slot": "CPU1", "name": "Intel Xeon Gold 6338", "manufacturer": "Intel", "model": "Xeon Gold 6338", "part_number": "SRKJH-338", "serial_number": "CPU-DM-7501A", "spec": "32C / 64T / 2000 MHz", "firmware": "06-6A", "status": "正常"},
                {"category": "CPU", "slot": "CPU2", "name": "Intel Xeon Gold 6338", "manufacturer": "Intel", "model": "Xeon Gold 6338", "part_number": "SRKJH-338", "serial_number": "CPU-DM-7501B", "spec": "32C / 64T / 2000 MHz", "firmware": "06-6A", "status": "正常"},
                *[
                    {"category": "内存", "slot": f"DIMM_{s}", "name": "32GB DDR4 RDIMM", "manufacturer": "Samsung", "model": "RDIMM", "part_number": "M393A4K40EB3-CWE", "serial_number": f"SM32G-{s}-00{i}", "spec": "32 GiB / DDR4 / 3200 MT/s", "firmware": "", "status": "正常"}
                    for i, s in enumerate(("A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4"), start=1)
                ],
                {"category": "RAID/存储控制器", "slot": "RAID.Integrated.1", "name": "PERC H755 Front", "manufacturer": "Dell Inc.", "model": "PERC H755", "part_number": "076N8Y", "serial_number": "CN076N8Y-0102", "spec": "速率 12 Gbps / 8GB Cache", "firmware": "52.26.0-4979", "status": "正常"},
                {"category": "硬盘", "slot": "Bay 0", "name": "系统盘 SSD 480GB", "manufacturer": "Micron", "model": "MTFDDAK480TDN", "part_number": "0K7G9T", "serial_number": "DM-SSD-0480A", "spec": "447.1 GiB / SSD / SATA", "firmware": "D3MU001", "status": "正常"},
                {"category": "硬盘", "slot": "Bay 1", "name": "系统盘 SSD 480GB", "manufacturer": "Micron", "model": "MTFDDAK480TDN", "part_number": "0K7G9T", "serial_number": "DM-SSD-0480B", "spec": "447.1 GiB / SSD / SATA", "firmware": "D3MU001", "status": "正常"},
                {"category": "硬盘", "slot": "Bay 2", "name": "数据盘 NVMe 1.92TB", "manufacturer": "Kioxia", "model": "KCD6XLUL1T92", "part_number": "0R8F4D", "serial_number": "DM-NVME-1920A", "spec": "1.75 TiB / SSD / NVMe", "firmware": "0105", "status": "正常"},
                {"category": "硬盘", "slot": "Bay 3", "name": "数据盘 NVMe 1.92TB", "manufacturer": "Kioxia", "model": "KCD6XLUL1T92", "part_number": "0R8F4D", "serial_number": "DM-NVME-1920B", "spec": "1.75 TiB / SSD / NVMe", "firmware": "0105", "status": "正常"},
                {"category": "网卡/FC HBA", "slot": "NIC.Integrated.1", "name": "Broadcom NetXtreme 57414", "manufacturer": "Broadcom", "model": "BCM57414", "part_number": "0V370X", "serial_number": "BC25G-DM-001", "spec": "双口 25GbE SFP28", "firmware": "22.61.10.00", "status": "正常"},
                {"category": "网卡/FC HBA", "slot": "NIC.Slot.2", "name": "Intel E810-XXVDA2", "manufacturer": "Intel", "model": "E810-XXVDA2", "part_number": "0N21V6", "serial_number": "IN25G-DM-002", "spec": "双口 25GbE SFP28", "firmware": "4.20", "status": "正常"},
                {"category": "电源", "slot": "PSU1", "name": "Dell 1400W Platinum PSU", "manufacturer": "Dell Inc.", "model": "PWR1400-EPP", "part_number": "0RN0J2", "serial_number": "CN0RN0J2-1001", "spec": "1400 W", "firmware": "00.1D.5C", "status": "正常"},
                {"category": "电源", "slot": "PSU2", "name": "Dell 1400W Platinum PSU", "manufacturer": "Dell Inc.", "model": "PWR1400-EPP", "part_number": "0RN0J2", "serial_number": "CN0RN0J2-1002", "spec": "1400 W", "firmware": "00.1D.5C", "status": "正常"},
                {"category": "风扇", "slot": "Fan1A", "name": "System Fan 1A", "manufacturer": "Dell Inc.", "model": "FAN-HPR-2U", "part_number": "0T340Y", "serial_number": "FN-DM-750-1A", "spec": "5600 RPM", "firmware": "", "status": "正常"},
                {"category": "风扇", "slot": "Fan2A", "name": "System Fan 2A", "manufacturer": "Dell Inc.", "model": "FAN-HPR-2U", "part_number": "0T340Y", "serial_number": "FN-DM-750-2A", "spec": "5580 RPM", "firmware": "", "status": "正常"},
                {"category": "风扇", "slot": "Fan3A", "name": "System Fan 3A", "manufacturer": "Dell Inc.", "model": "FAN-HPR-2U", "part_number": "0T340Y", "serial_number": "FN-DM-750-3A", "spec": "5620 RPM", "firmware": "", "status": "正常"},
                {"category": "风扇", "slot": "Fan4A", "name": "System Fan 4A", "manufacturer": "Dell Inc.", "model": "FAN-HPR-2U", "part_number": "0T340Y", "serial_number": "FN-DM-750-4A", "spec": "5610 RPM", "firmware": "", "status": "正常"},
            ],
        },
        "SRV-HW-DB02": {
            "vendor": "华为/超聚变",
            "model": "2288H V6",
            "serial_number": "HW2288V6-0092",
            "hostname": "db-node-02.demo.local",
            "bios_version": "1.68",
            "bmc_version": "6.50.02.10",
            "os_or_firmware": "02313ABC",
            "cpu_summary": "2x Intel Xeon Gold 5320 (52C/104T)",
            "cpu_count": 2,
            "memory_gb": 512.0,
            "memory_summary": "512 GiB (8 条 DDR4 2933)",
            "disk_count": 4,
            "disk_summary": "4 块硬盘，约 9.6 TB",
            "nic_summary": "2 张网卡 / 4 个网口",
            "power_state": "On",
            "health_status": "critical",
            "source_protocol": "redfish",
            "asset_source": "online",
            "collected_at": ts,
            "components": [
                {"category": "主板/机箱", "slot": "Mainboard", "name": "BC13MBSB 主板", "manufacturer": "xFusion", "model": "BC13MBSB", "part_number": "03028KLM", "serial_number": "2103028KLM0092", "spec": "2U 双路服务器", "firmware": "1.68", "status": "正常"},
                {"category": "主板/机箱", "slot": "iBMC", "name": "iBMC 管理模块", "manufacturer": "xFusion", "model": "Hi1711", "part_number": "03029BMC", "serial_number": "2103029BMC0092", "spec": "带外管理", "firmware": "6.50.02.10", "status": "正常"},
                {"category": "CPU", "slot": "CPU1", "name": "Intel Xeon Gold 5320", "manufacturer": "Intel", "model": "Xeon Gold 5320", "part_number": "SRK8T-5320", "serial_number": "CPU-HW-5320A", "spec": "26C / 52T / 2200 MHz", "firmware": "06-6A", "status": "正常"},
                {"category": "CPU", "slot": "CPU2", "name": "Intel Xeon Gold 5320", "manufacturer": "Intel", "model": "Xeon Gold 5320", "part_number": "SRK8T-5320", "serial_number": "CPU-HW-5320B", "spec": "26C / 52T / 2200 MHz", "firmware": "06-6A", "status": "正常"},
                *[
                    {"category": "内存", "slot": f"DIMM0{s}", "name": "64GB DDR4 RDIMM", "manufacturer": "SK Hynix", "model": "RDIMM", "part_number": "HMAA8GR7AJR4N-XN", "serial_number": f"HY64G-{s}-00{i}", "spec": "64 GiB / DDR4 / 2933 MT/s", "firmware": "", "status": "正常"}
                    for i, s in enumerate(("00", "01", "02", "03", "10", "11", "12", "13"), start=1)
                ],
                {"category": "RAID/存储控制器", "slot": "RAIDCard1", "name": "Avago SAS3508", "manufacturer": "Broadcom", "model": "SR450C-M", "part_number": "03025RCD", "serial_number": "2103025RCD8801", "spec": "12 Gbps / 4GB Cache", "firmware": "5.140.00-3521", "status": "正常"},
                {"category": "硬盘", "slot": "Disk Slot 0", "name": "SAS HDD 2.4TB", "manufacturer": "Seagate", "model": "ST2400MM0129", "part_number": "02312GHD", "serial_number": "HW-SAS-2400-00", "spec": "2.4 TB / HDD / SAS", "firmware": "C004", "status": "正常"},
                {"category": "硬盘", "slot": "Disk Slot 1", "name": "SAS HDD 2.4TB", "manufacturer": "Seagate", "model": "ST2400MM0129", "part_number": "02312GHD", "serial_number": "HW-SAS-2400-01", "spec": "2.4 TB / HDD / SAS", "firmware": "C004", "status": "正常"},
                {"category": "硬盘", "slot": "Disk Slot 2", "name": "SAS HDD 2.4TB", "manufacturer": "Seagate", "model": "ST2400MM0129", "part_number": "02312GHD", "serial_number": "HW-SAS-2400-02", "spec": "2.4 TB / HDD / SAS", "firmware": "C004", "status": "正常"},
                {"category": "硬盘", "slot": "Disk Slot 3", "name": "SAS HDD 2.4TB", "manufacturer": "Seagate", "model": "ST2400MM0129", "part_number": "02312GHD", "serial_number": "HW-SAS-2400-03", "spec": "2.4 TB / HDD / SAS", "firmware": "C004", "status": "告警"},
                {"category": "网卡/FC HBA", "slot": "LOM1", "name": "TM210 双口 10GE", "manufacturer": "xFusion", "model": "TM210", "part_number": "03026NIC", "serial_number": "2103026NIC0021", "spec": "双口 10GbE SFP+", "firmware": "1.20.4", "status": "正常"},
                {"category": "PCIe/加速卡", "slot": "PCIe1", "name": "QLogic 16G 双口 FC HBA", "manufacturer": "Marvell", "model": "QLE2692", "part_number": "06030HBA", "serial_number": "QLE2692-DM-09", "spec": "双口 16Gb FC", "firmware": "8.08.00", "status": "正常"},
                {"category": "电源", "slot": "PSU1", "name": "900W AC Platinum PSU", "manufacturer": "Huawei", "model": "PAC900S12-B2", "part_number": "02311XAY", "serial_number": "2102311XAY0101", "spec": "900 W", "firmware": "1.12", "status": "正常"},
                {"category": "电源", "slot": "PSU2", "name": "900W AC Platinum PSU", "manufacturer": "Huawei", "model": "PAC900S12-B2", "part_number": "02311XAY", "serial_number": "2102311XAY0102", "spec": "900 W", "firmware": "1.12", "status": "严重"},
                {"category": "风扇", "slot": "FAN1", "name": "Fan Module 1", "manufacturer": "xFusion", "model": "FAN-8038", "part_number": "02312FAN", "serial_number": "FN-HW-2288-01", "spec": "6400 RPM", "firmware": "", "status": "正常"},
                {"category": "风扇", "slot": "FAN2", "name": "Fan Module 2", "manufacturer": "xFusion", "model": "FAN-8038", "part_number": "02312FAN", "serial_number": "FN-HW-2288-02", "spec": "6350 RPM", "firmware": "", "status": "正常"},
            ],
        },
        "STO-OCEAN-01": {
            "vendor": "华为/超聚变",
            "model": "OceanStor 5310",
            "serial_number": "210235G7H80012",
            "hostname": "OceanStor-5310",
            "bios_version": "",
            "bmc_version": "V500R007C60",
            "os_or_firmware": "V500R007C60",
            "cpu_summary": "双控制器（在位 2 控，正常 2）",
            "cpu_count": None,
            "memory_gb": 128.0,
            "memory_summary": "128 GiB 缓存（每控 64 GiB）",
            "disk_count": 8,
            "disk_summary": "8 块示例盘 / 2 个存储池",
            "nic_summary": "双控 4x 16G FC + 4x 10GE",
            "power_state": "On",
            "health_status": "warning",
            "source_protocol": "ssh",
            "asset_source": "online",
            "collected_at": ts,
            "components": [
                {"category": "主板/机箱", "slot": "CTE0", "name": "OceanStor 5310 控制框", "manufacturer": "Huawei", "model": "OceanStor 5310", "part_number": "0235G7H8", "serial_number": "210235G7H80012", "spec": "2U 双控阵列框", "firmware": "V500R007C60", "status": "正常"},
                {"category": "RAID/存储控制器", "slot": "CTE0.A", "name": "控制器 A", "manufacturer": "Huawei", "model": "STL6CTRL", "part_number": "03057CTA", "serial_number": "2103057CTA0001", "spec": "64 GiB Cache", "firmware": "V500R007C60", "status": "正常"},
                {"category": "RAID/存储控制器", "slot": "CTE0.B", "name": "控制器 B", "manufacturer": "Huawei", "model": "STL6CTRL", "part_number": "03057CTA", "serial_number": "2103057CTA0002", "spec": "64 GiB Cache", "firmware": "V500R007C60", "status": "正常"},
                *[
                    {"category": "硬盘", "slot": f"CTE0.{i}", "name": f"SSD 1.92TB" if i < 4 else f"SAS HDD 4TB", "manufacturer": "Huawei", "model": "HSSD-1T92" if i < 4 else "HSAS-4T00", "part_number": "02359SSD" if i < 4 else "02359HDD", "serial_number": f"OS5310-DRV-0{i}", "spec": "1.92 TB / SSD" if i < 4 else "4 TB / NL-SAS", "firmware": "V102", "status": "正常"}
                    for i in range(8)
                ],
                {"category": "存储池", "slot": "Pool0", "name": "StoragePool_01", "manufacturer": "Huawei", "model": "RAID5", "part_number": "", "serial_number": "", "spec": "总 24.0 TB / 已用 86.0%", "firmware": "", "status": "告警"},
                {"category": "存储池", "slot": "Pool1", "name": "StoragePool_02", "manufacturer": "Huawei", "model": "RAID10", "part_number": "", "serial_number": "", "spec": "总 8.0 TB / 已用 42.5%", "firmware": "", "status": "正常"},
                {"category": "电源", "slot": "CTE0.PSU0", "name": "AC Power Supply 0", "manufacturer": "Huawei", "model": "PAC1200", "part_number": "02131PSW", "serial_number": "2102131PSW0011", "spec": "1200 W", "firmware": "1.08", "status": "正常"},
                {"category": "电源", "slot": "CTE0.PSU1", "name": "AC Power Supply 1", "manufacturer": "Huawei", "model": "PAC1200", "part_number": "02131PSW", "serial_number": "2102131PSW0012", "spec": "1200 W", "firmware": "1.08", "status": "正常"},
            ],
        },
        "SW-H3C-CORE01": {
            "vendor": "H3C",
            "model": "S7506E-X",
            "serial_number": "H3CS7506-202501",
            "hostname": "SW-H3C-CORE01",
            "bios_version": "",
            "bmc_version": "7.1.070 R7628",
            "os_or_firmware": "Comware V7 R7628",
            "cpu_summary": "双主控 MPU（CPU 利用率 28%）",
            "cpu_count": None,
            "memory_gb": None,
            "memory_summary": "8 GiB",
            "disk_count": None,
            "disk_summary": "",
            "nic_summary": "48x 10GE SFP+ / 6x 40GE",
            "power_state": "On",
            "health_status": "warning",
            "source_protocol": "ssh",
            "asset_source": "online",
            "collected_at": ts,
            "components": [
                {"category": "主板/机箱", "slot": "Chassis", "name": "S7506E-X 框式交换机", "manufacturer": "H3C", "model": "S7506E-X", "part_number": "LSWM1CHASS", "serial_number": "H3CS7506-202501", "spec": "6 业务槽位", "firmware": "7.1.070 R7628", "status": "正常"},
                {"category": "主板/机箱", "slot": "Slot 0", "name": "LSWM1MPU 主控板", "manufacturer": "H3C", "model": "LSWM1MPU", "part_number": "0231A0MP", "serial_number": "H3C-MPU-0001", "spec": "主用引擎", "firmware": "7.1.070 R7628", "status": "正常"},
                {"category": "网卡/FC HBA", "slot": "Slot 1", "name": "LSWM1TG48S 业务板", "manufacturer": "H3C", "model": "LSWM1TG48S", "part_number": "0231A0TG", "serial_number": "H3C-LC1-0048", "spec": "48口 10GE SFP+", "firmware": "1.14", "status": "正常"},
                {"category": "光模块/端口", "slot": "XGE1/0/1", "name": "SFP+ 10G-SR 光模块", "manufacturer": "H3C", "model": "SFP-XG-SX-MM850", "part_number": "0231A59F", "serial_number": "H3C-OPT-1001", "spec": "10G / 850nm / Rx -2.1 dBm", "firmware": "", "status": "正常"},
                {"category": "光模块/端口", "slot": "XGE1/0/12", "name": "SFP+ 10G-LR 光模块", "manufacturer": "H3C", "model": "SFP-XG-LX-SM1310", "part_number": "0231A59L", "serial_number": "H3C-OPT-1012", "spec": "10G / 1310nm / Rx -14.8 dBm", "firmware": "", "status": "告警"},
                {"category": "电源", "slot": "PWR1", "name": "PSR1400A 电源模块", "manufacturer": "H3C", "model": "PSR1400A", "part_number": "0213A1PS", "serial_number": "H3C-PWR-0101", "spec": "1400 W", "firmware": "", "status": "正常"},
                {"category": "电源", "slot": "PWR2", "name": "PSR1400A 电源模块", "manufacturer": "H3C", "model": "PSR1400A", "part_number": "0213A1PS", "serial_number": "H3C-PWR-0102", "spec": "1400 W", "firmware": "", "status": "正常"},
                {"category": "风扇", "slot": "FAN1", "name": "S7506E-X 风扇框", "manufacturer": "H3C", "model": "LSWM1FAN", "part_number": "0231A1FN", "serial_number": "H3C-FAN-0101", "spec": "调速风扇框", "firmware": "", "status": "正常"},
            ],
        },
    }

    demo_health = {
        "SRV-DELL-WEB01": "healthy",
        "SRV-HW-DB02": "critical",
        "STO-OCEAN-01": "warning",
        "SW-H3C-CORE01": "warning",
    }

    for dev_name, dev_obj in devs.items():
        if dev_name in demo_checks:
            update_device_check_state(customer_name, dev_obj["id"], demo_checks[dev_name])
        if dev_name in demo_assets:
            merge_device_asset(customer_name, dev_obj["id"], demo_assets[dev_name])
        if dev_name in demo_health:
            update_device_inspection_state(customer_name, dev_obj["id"], ts, demo_health[dev_name])

    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")
    run_dir = customer_log_dir(customer_name, date_str, time_str)
    run_dir.mkdir(parents=True, exist_ok=True)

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
