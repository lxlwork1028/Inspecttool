"""Inspection command preset registry stored under /data/inspect/tools/."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import TOOLS_DIR, ensure_base_dirs, sanitize_segment
from app.models import default_protocols_for_type
from app.services.storage import now_iso, read_json, write_json_atomic


def _cmd(
    cid: str,
    name: str,
    category: str,
    command: str,
    description: str = "",
    timeout: int = 25,
    expand_members: bool = False,
    max_members: int = 32,
) -> dict[str, Any]:
    return {
        "id": cid,
        "name": name,
        "category": category,
        "command": command,
        "description": description,
        "enabled": True,
        "timeout": timeout,
        "expand_members": expand_members,
        "max_members": max_members,
    }


def _common_redfish_commands() -> list[dict[str, Any]]:
    return [
        _cmd("rf_system", "系统概要与健康状态", "system", "GET /redfish/v1/Systems/{system_id}", "型号、序列号、BIOS、CPU/内存摘要与整机健康"),
        _cmd("rf_chassis", "机箱状态与资产标识", "chassis", "GET /redfish/v1/Chassis/{chassis_id}", "机箱健康、电源状态、资产标签"),
        _cmd("rf_manager", "BMC 管理器信息", "bmc", "GET /redfish/v1/Managers/{manager_id}", "BMC 固件版本与运行状态"),
        _cmd("rf_thermal", "温度与风扇传感器", "thermal", "GET /redfish/v1/Chassis/{chassis_id}/Thermal", "进风口/CPU 温度、风扇转速与告警状态"),
        _cmd("rf_power", "电源模块与功耗", "power", "GET /redfish/v1/Chassis/{chassis_id}/Power", "PSU 健康、冗余状态、电压与当前功耗"),
        _cmd("rf_storage", "存储控制器与物理硬盘", "storage", "GET /redfish/v1/Systems/{system_id}/Storage", "RAID 控制器、虚拟盘与硬盘健康状态（自动兼容浪潮 Storages 路径）", expand_members=True, max_members=12),
        _cmd("rf_memory", "内存条健康明细", "memory", "GET /redfish/v1/Systems/{system_id}/Memory", "DIMM 在位与健康状态", expand_members=True, max_members=32),
        _cmd("rf_processors", "处理器健康明细", "cpu", "GET /redfish/v1/Systems/{system_id}/Processors", "CPU 型号、核心数与健康状态", expand_members=True, max_members=8),
        _cmd("rf_sel", "系统事件日志(SEL)", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/*/Entries", "自动枚举全部 LogServices 日志源并读取最近告警事件", expand_members=False),
    ]


def get_redfish_command_catalog() -> list[dict[str, Any]]:
    """Curated optional Redfish command library grouped by category for custom tool editing."""
    return [
        # 系统与资产
        _cmd_cat("rf_root", "Redfish 服务根与版本", "system", "GET /redfish/v1/", "通用", "查看 Redfish Schema 版本与顶层资源入口"),
        _cmd_cat("rf_system", "系统概要与健康状态", "system", "GET /redfish/v1/Systems/{system_id}", "通用", "型号、序列号、BIOS、CPU/内存摘要与整机健康"),
        _cmd_cat("rf_bios", "BIOS 基础属性", "system", "GET /redfish/v1/Systems/{system_id}/Bios", "通用", "读取 BIOS 启动项与高级参数（Dell/H3C/浪潮/华为）"),
        _cmd_cat("rf_boot_opt", "启动项配置明细", "system", "GET /redfish/v1/Systems/{system_id}/BootOptions", "通用", "查看 UEFI/Legacy 启动顺序", expand_members=True, max_members=16),
        _cmd_cat("rf_secure_boot", "安全启动(SecureBoot)状态", "system", "GET /redfish/v1/Systems/{system_id}/SecureBoot", "通用", "检查 SecureBoot 开关与状态"),
        _cmd_cat("rf_chassis", "机箱状态与资产标识", "chassis", "GET /redfish/v1/Chassis/{chassis_id}", "通用", "机箱健康、电源状态、资产标签与序列号"),
        # 硬件部件（CPU / 内存 / PCIe）
        _cmd_cat("rf_processors", "处理器健康明细", "cpu", "GET /redfish/v1/Systems/{system_id}/Processors", "通用", "CPU 型号、核心数、主频与健康状态", expand_members=True, max_members=8),
        _cmd_cat("rf_memory", "内存条健康明细", "memory", "GET /redfish/v1/Systems/{system_id}/Memory", "通用", "DIMM 在位、容量、速率与健康状态", expand_members=True, max_members=32),
        _cmd_cat("rf_pcie_devs", "PCIe 设备清单", "hardware", "GET /redfish/v1/Chassis/{chassis_id}/PCIeDevices", "通用", "RAID卡/网卡/GPU/HBA 卡健康与固件版本", expand_members=True, max_members=24),
        _cmd_cat("rf_pcie_slots", "PCIe 插槽状态", "hardware", "GET /redfish/v1/Chassis/{chassis_id}/PCIeSlots", "通用", "查看物理 PCIe 插槽占用与速率"),
        _cmd_cat("rf_net_adapters", "物理网卡适配器(NetworkAdapters)", "network", "GET /redfish/v1/Chassis/{chassis_id}/NetworkAdapters", "通用", "网卡型号、固件版本与整卡健康", expand_members=True, max_members=12),
        _cmd_cat("rf_net_ports", "物理网口链路(NetworkPorts)", "network", "GET /redfish/v1/Chassis/{chassis_id}/NetworkAdapters/*/NetworkPorts", "通用", "通过通配符枚举各网卡端口速率与 Link 状态", expand_members=True, max_members=24),
        _cmd_cat("rf_eth_if", "系统以太网接口", "network", "GET /redfish/v1/Systems/{system_id}/EthernetInterfaces", "通用", "带内网卡 MAC、速率与链路状态", expand_members=True, max_members=16),
        # 存储与磁盘
        _cmd_cat("rf_storage", "存储控制器与硬盘(自动兼容 Storages)", "storage", "GET /redfish/v1/Systems/{system_id}/Storage", "通用", "RAID 控制器、虚拟盘与物理盘健康，自动兼容浪潮复数路径 Storages", expand_members=True, max_members=12),
        _cmd_cat("rf_storage_volumes", "逻辑卷/虚拟盘明细(Volumes)", "storage", "GET /redfish/v1/Systems/{system_id}/Storage/*/Volumes", "通用", "展开全部 RAID 控制器下的逻辑卷与 RAID 级别", expand_members=True, max_members=16),
        _cmd_cat("rf_storage_drives", "物理硬盘明细(Drives)", "storage", "GET /redfish/v1/Systems/{system_id}/Storage/*/Drives", "通用", "展开各控制器下硬盘容量、介质、磨损度与健康状态", expand_members=True, max_members=32),
        _cmd_cat("rf_simple_storage", "简化存储清单(SimpleStorage)", "storage", "GET /redfish/v1/Systems/{system_id}/SimpleStorage", "通用", "部分老机型/BMC 使用此集合上报磁盘信息", expand_members=True, max_members=12),
        # 散热、电源与传感器
        _cmd_cat("rf_thermal", "温度与风扇传感器(Thermal)", "thermal", "GET /redfish/v1/Chassis/{chassis_id}/Thermal", "通用", "进风口/CPU 温度、风扇转速与告警阈值"),
        _cmd_cat("rf_power", "电源模块与功耗(Power)", "power", "GET /redfish/v1/Chassis/{chassis_id}/Power", "通用", "PSU 健康、冗余状态、电压与当前功耗"),
        _cmd_cat("rf_sensors", "统一传感器集合(Sensors)", "sensor", "GET /redfish/v1/Chassis/{chassis_id}/Sensors", "通用", "新版 Redfish 统一温度/电压/功耗/转速传感器", expand_members=True, max_members=32),
        _cmd_cat("rf_thermal_sub", "热管理子系统(ThermalSubsystem)", "thermal", "GET /redfish/v1/Chassis/{chassis_id}/ThermalSubsystem", "通用", "Redfish 2020+ 机型风扇与散热汇总状态"),
        _cmd_cat("rf_power_sub", "电源子系统(PowerSubsystem)", "power", "GET /redfish/v1/Chassis/{chassis_id}/PowerSubsystem", "通用", "Redfish 2020+ 机型电源冗余与额定功率汇总"),
        # BMC 管理、网络与固件
        _cmd_cat("rf_manager", "BMC 管理器信息", "bmc", "GET /redfish/v1/Managers/{manager_id}", "通用", "BMC 固件版本、时间与运行状态"),
        _cmd_cat("rf_mgr_eth", "BMC 管理网口配置", "bmc", "GET /redfish/v1/Managers/{manager_id}/EthernetInterfaces", "通用", "BMC IP、子网掩码、网关、VLAN 与 MAC", expand_members=True, max_members=4),
        _cmd_cat("rf_mgr_netproto", "BMC 网络协议服务", "bmc", "GET /redfish/v1/Managers/{manager_id}/NetworkProtocol", "通用", "检查 SSH/HTTPS/IPMI/SNMP/NTP 等服务开关与端口"),
        _cmd_cat("rf_fw_inv", "固件清单(FirmwareInventory)", "system", "GET /redfish/v1/UpdateService/FirmwareInventory", "通用", "全机 BIOS/BMC/RAID/网卡/硬盘固件版本", expand_members=True, max_members=32),
        _cmd_cat("rf_accounts", "BMC 账户列表", "bmc", "GET /redfish/v1/AccountService/Accounts", "通用", "检查带外账户名称、角色与启用状态（不含密码）", expand_members=True, max_members=16),
        # 日志集合（通配符 + 厂家专用）
        _cmd_cat("rf_mgr_logs_all", "管理端全部事件日志(自动枚举)", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/*/Entries", "通用", "自动枚举 Managers 下所有 LogServices（SEL/Lclog/Log1/IEL 等）"),
        _cmd_cat("rf_sys_logs_all", "系统端全部事件日志(自动枚举)", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/*/Entries", "通用", "自动枚举 Systems 下所有 LogServices（IML/ActiveLog/PlatformLog 等）"),
        _cmd_cat("rf_dell_lc", "Dell Lifecycle Controller 日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/Lclog/Entries", "Dell", "Dell iDRAC 8/9/10 专用 LC 硬件日志"),
        _cmd_cat("rf_dell_sel", "Dell iDRAC SEL 系统日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/Sel/Entries", "Dell", "Dell iDRAC 8/9/10 专用 SEL 事件日志"),
        _cmd_cat("rf_dell_oem_idrac", "Dell iDRAC 属性明细(OEM)", "bmc", "GET /redfish/v1/Managers/{manager_id}/Oem/Dell/DellAttributes/{manager_id}", "Dell", "Dell iDRAC 扩展配置属性"),
        _cmd_cat("rf_hpe_iml", "HPE IML 集成管理日志", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/IML/Entries", "HPE", "HPE iLO 4/5/6 专用 IML 日志"),
        _cmd_cat("rf_hpe_iel", "HPE iLO 事件日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/IEL/Entries", "HPE", "HPE iLO 4/5/6 专用 IEL 日志"),
        _cmd_cat("rf_lenovo_active", "联想 XCC 活动告警日志", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/ActiveLog/Entries", "联想", "联想 ThinkSystem XClarity 活动告警"),
        _cmd_cat("rf_lenovo_plat", "联想 XCC 平台事件日志", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/PlatformLog/Entries", "联想", "联想 ThinkSystem XClarity 平台日志"),
        _cmd_cat("rf_chassis_logs", "机箱级事件日志(自动枚举)", "logs", "GET /redfish/v1/Chassis/{chassis_id}/LogServices/*/Entries", "通用", "部分浪潮/H3C/存储机箱将日志挂载在 Chassis 下"),
        _cmd_cat("rf_task_svc", "Redfish 任务状态", "bmc", "GET /redfish/v1/TaskService/Tasks", "通用", "查看带外异步任务执行情况"),
    ]


def _cmd_cat(
    cid: str,
    name: str,
    category: str,
    command: str,
    vendor_hint: str = "通用",
    description: str = "",
    timeout: int = 25,
    expand_members: bool = False,
    max_members: int = 32,
) -> dict[str, Any]:
    item = _cmd(cid, name, category, command, description, timeout=timeout, expand_members=expand_members, max_members=max_members)
    item["vendor_hint"] = vendor_hint
    return item


def _common_ipmi_commands() -> list[dict[str, Any]]:
    return [
        _cmd("ipmi_mc", "BMC 版本与状态", "bmc", "mc info", "读取 BMC 固件版本与厂商 ID"),
        _cmd("ipmi_fru", "FRU 资产序列号", "asset", "fru print", "读取主板/整机型号与序列号"),
        _cmd("ipmi_chassis", "机箱与电源健康", "chassis", "chassis status", "电源状态、故障指示与过热/断电标志"),
        _cmd("ipmi_sdr", "传感器明细(温度/风扇/电压)", "sensor", "sdr list full", "温度、风扇、电压传感器读数与状态", timeout=40),
        _cmd("ipmi_sel", "系统事件日志(SEL)", "logs", "sel list", "检查历史硬件故障与告警事件", timeout=40),
    ]


def build_default_presets() -> list[dict[str, Any]]:
    return [
        # --- 通用标准 ---
        {
            "id": "server_generic_redfish",
            "name": "通用服务器 Redfish 巡检",
            "device_type": "server",
            "vendor": "通用",
            "protocol": "redfish",
            "is_preset": True,
            "description": "适用于所有兼容 DMTF Redfish 标准的服务器带外管理口。",
            "ssh_init_commands": [],
            "commands": _common_redfish_commands(),
        },
        {
            "id": "server_generic_ipmi",
            "name": "通用服务器 IPMI 巡检",
            "device_type": "server",
            "vendor": "通用",
            "protocol": "ipmi",
            "is_preset": True,
            "description": "适用于支持 IPMI 2.0 RMCP+ 的通用服务器 BMC（支持外部 ipmitool 或内置 pyghmi）。",
            "ssh_init_commands": [],
            "commands": _common_ipmi_commands(),
        },
        {
            "id": "server_generic_linux_ssh",
            "name": "通用 Linux 服务器 SSH 巡检",
            "device_type": "server",
            "vendor": "通用",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 CentOS / Rocky / Ubuntu / 麒麟 / 统信等 Linux 主机带内巡检。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("lnx_sys", "主机名/内核/运行时间", "system", "hostnamectl 2>/dev/null || uname -a; uptime"),
                _cmd("lnx_cpu", "CPU 负载与核心数", "cpu", "nproc; cat /proc/loadavg; top -bn1 | head -n 12"),
                _cmd("lnx_mem", "内存与 Swap 使用率", "memory", "free -h"),
                _cmd("lnx_disk", "文件系统空间与 inode", "storage", "df -hT -x tmpfs -x devtmpfs; df -i -x tmpfs -x devtmpfs"),
                _cmd("lnx_block", "块设备与软 RAID", "storage", "lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,STATE; cat /proc/mdstat 2>/dev/null || true"),
                _cmd("lnx_net", "网卡链路与错误包", "network", "ip -br addr; ip -s link"),
                _cmd("lnx_svc", "失败的 Systemd 服务", "service", "systemctl --failed --no-pager 2>/dev/null || true"),
                _cmd("lnx_dmesg", "内核近期错误日志", "logs", "dmesg -T --level=err,crit,alert,emerg 2>/dev/null | tail -n 50 || dmesg | tail -n 50"),
                _cmd("lnx_time", "时间同步状态", "service", "timedatectl status 2>/dev/null || date"),
            ],
        },
        # --- 服务器厂家预设 ---
        {
            "id": "server_dell_idrac",
            "name": "Dell PowerEdge / iDRAC 巡检",
            "device_type": "server",
            "vendor": "Dell",
            "protocol": "redfish",
            "is_preset": True,
            "description": "针对 Dell iDRAC 8/9/10 优化，包含 System/Storage/Thermal/Power 与 LC 日志检查。",
            "ssh_init_commands": [],
            "commands": [
                *_common_redfish_commands()[:8],
                _cmd("dell_lc_log", "Lifecycle Controller 告警日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/Lclog/Entries"),
                _cmd("dell_sel_log", "iDRAC SEL 系统日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/Sel/Entries"),
                _cmd("dell_bios", "BIOS 基础属性", "system", "GET /redfish/v1/Systems/{system_id}/Bios"),
            ],
        },
        {
            "id": "server_hpe_ilo",
            "name": "HPE ProLiant / iLO 巡检",
            "device_type": "server",
            "vendor": "HPE",
            "protocol": "redfish",
            "is_preset": True,
            "description": "针对 HPE iLO 4/5/6 优化，含 IML 集成管理日志与 Smart Array 状态。",
            "ssh_init_commands": [],
            "commands": [
                *_common_redfish_commands()[:8],
                _cmd("hpe_iml", "IML 集成管理日志", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/IML/Entries"),
                _cmd("hpe_ilo_log", "iLO 事件日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/IEL/Entries"),
            ],
        },
        {
            "id": "server_huawei_ibmc",
            "name": "华为/超聚变 FusionServer iBMC 巡检",
            "device_type": "server",
            "vendor": "华为/超聚变",
            "protocol": "redfish",
            "is_preset": True,
            "description": "针对华为/超聚变 iBMC（2288H V5/V6/V7 等）优化，覆盖健康状态、散热电源与 SEL。",
            "ssh_init_commands": [],
            "commands": [
                *_common_redfish_commands()[:8],
                _cmd("hw_log", "iBMC 系统事件日志", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/Log1/Entries"),
                _cmd("hw_eth", "网络接口状态", "network", "GET /redfish/v1/Systems/{system_id}/EthernetInterfaces", expand_members=True, max_members=16),
            ],
        },
        {
            "id": "server_inspur_bmc",
            "name": "浪潮 NF/M5/M6 BMC 巡检",
            "device_type": "server",
            "vendor": "浪潮",
            "protocol": "redfish",
            "is_preset": True,
            "description": "针对浪潮英信 M5/M6/M7 BMC 优化，读取硬件健康、温控电源、存储与事件日志。",
            "ssh_init_commands": [],
            "commands": [
                *_common_redfish_commands()[:8],
                _cmd("inspur_sel", "BMC 事件日志(自动枚举)", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/*/Entries", "自动枚举浪潮 Systems 下全部日志源"),
                _cmd("inspur_mgr_sel", "管理事件日志(自动枚举)", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/*/Entries", "自动枚举浪潮 Managers 下全部日志源"),
            ],
        },
        {
            "id": "server_h3c_hdm",
            "name": "H3C UniServer HDM 巡检",
            "device_type": "server",
            "vendor": "H3C",
            "protocol": "redfish",
            "is_preset": True,
            "description": "针对 H3C UniServer R4900/R4700 G3/G5/G6 HDM 优化。",
            "ssh_init_commands": [],
            "commands": [
                *_common_redfish_commands()[:8],
                _cmd("h3c_sel", "HDM 事件日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/Log1/Entries"),
                _cmd("h3c_eth", "网口信息与链路状态", "network", "GET /redfish/v1/Systems/{system_id}/EthernetInterfaces", expand_members=True, max_members=16),
            ],
        },
        {
            "id": "server_lenovo_xclarity",
            "name": "联想 ThinkSystem XClarity 巡检",
            "device_type": "server",
            "vendor": "联想",
            "protocol": "redfish",
            "is_preset": True,
            "description": "针对联想 ThinkSystem SR650/SR550 XCC 优化。",
            "ssh_init_commands": [],
            "commands": [
                *_common_redfish_commands()[:8],
                _cmd("lenovo_active_log", "XCC 活动告警日志", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/ActiveLog/Entries"),
                _cmd("lenovo_platform_log", "XCC 平台事件日志", "logs", "GET /redfish/v1/Systems/{system_id}/LogServices/PlatformLog/Entries"),
            ],
        },
        # --- 存储厂家预设 ---
        {
            "id": "storage_huawei_oceanstor",
            "name": "华为 OceanStor 存储 SSH 巡检",
            "device_type": "storage",
            "vendor": "华为/超聚变",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于华为 OceanStor V3/V5/Dorado 存储 CLI 巡检。",
            "ssh_init_commands": ["change cli_pager mode=disabled"],
            "commands": [
                _cmd("os_sys", "系统版本与状态", "system", "show system general"),
                _cmd("os_alarm", "当前活动告警", "logs", "show alarm current"),
                _cmd("os_ctrl", "控制器健康状态", "hardware", "show controller general"),
                _cmd("os_encl", "硬盘框状态", "hardware", "show enclosure"),
                _cmd("os_disk", "物理硬盘状态", "storage", "show disk general"),
                _cmd("os_pool", "存储池容量与健康", "storage", "show storage_pool general"),
                _cmd("os_lun", "LUN 健康摘要", "storage", "show lun general"),
                _cmd("os_psu", "电源模块状态", "power", "show power_module"),
                _cmd("os_bbu", "BBU 电池状态", "power", "show bbu"),
                _cmd("os_eth", "以太网与端口状态", "network", "show port eth"),
            ],
        },
        {
            "id": "storage_dell_emc",
            "name": "Dell EMC Unity / PowerStore Redfish 巡检",
            "device_type": "storage",
            "vendor": "Dell",
            "protocol": "redfish",
            "is_preset": True,
            "description": "通过 Redfish 接口检查 Dell EMC 存储控制器、硬盘、容量与告警状态（可按型号调整 URI）。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("emc_root", "Redfish 服务与版本", "system", "GET /redfish/v1/"),
                _cmd("emc_sys", "存储系统概要", "system", "GET /redfish/v1/Systems/{system_id}"),
                _cmd("emc_chassis", "机箱健康与状态", "chassis", "GET /redfish/v1/Chassis/{chassis_id}"),
                _cmd("emc_thermal", "温度与风扇状态", "thermal", "GET /redfish/v1/Chassis/{chassis_id}/Thermal"),
                _cmd("emc_power", "电源冗余与功耗", "power", "GET /redfish/v1/Chassis/{chassis_id}/Power"),
                _cmd("emc_storage", "存储与硬盘状态", "storage", "GET /redfish/v1/Systems/{system_id}/Storage", expand_members=True, max_members=16),
                _cmd("emc_log", "事件与告警日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/Log1/Entries"),
            ],
        },
        {
            "id": "storage_inspur_as",
            "name": "浪潮 AS 存储 SSH 巡检",
            "device_type": "storage",
            "vendor": "浪潮",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于浪潮 AS5300/AS5500/AS13000 等存储系统 CLI 巡检（请按具体微码版本核对指令）。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("ias_sys", "系统与集群状态", "system", "lssystem"),
                _cmd("ias_node", "控制器节点状态", "hardware", "lsnode"),
                _cmd("ias_encl", "机框状态", "hardware", "lsenclosure"),
                _cmd("ias_drive", "物理硬盘状态", "storage", "lsdrive"),
                _cmd("ias_pool", "存储池容量与健康", "storage", "lsmdiskgrp"),
                _cmd("ias_event", "未修复告警事件", "logs", "lseventlog -fixed no -alert yes"),
                _cmd("ias_psu", "电源模块状态", "power", "lsenclosurepsu"),
            ],
        },
        {
            "id": "storage_h3c",
            "name": "H3C 存储 Redfish/基础巡检",
            "device_type": "storage",
            "vendor": "H3C",
            "protocol": "redfish",
            "is_preset": True,
            "description": "适用于支持 Redfish 的 H3C CF/UniStor 存储设备（非 Redfish 型号可克隆为 SSH 指令集）。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("h3cs_sys", "系统概要与健康", "system", "GET /redfish/v1/Systems/{system_id}"),
                _cmd("h3cs_chassis", "机框状态", "chassis", "GET /redfish/v1/Chassis/{chassis_id}"),
                _cmd("h3cs_thermal", "温度与风扇", "thermal", "GET /redfish/v1/Chassis/{chassis_id}/Thermal"),
                _cmd("h3cs_power", "电源状态", "power", "GET /redfish/v1/Chassis/{chassis_id}/Power"),
                _cmd("h3cs_storage", "存储池与磁盘", "storage", "GET /redfish/v1/Systems/{system_id}/Storage", expand_members=True, max_members=16),
                _cmd("h3cs_log", "告警事件日志", "logs", "GET /redfish/v1/Managers/{manager_id}/LogServices/Log1/Entries"),
            ],
        },
        # --- 交换机厂家预设 ---
        {
            "id": "switch_h3c_comware",
            "name": "H3C Comware 交换机巡检",
            "device_type": "switch",
            "vendor": "H3C",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 H3C Comware V5/V7 系列交换机（S5130/S5560/S6800/S7500/S12500 等）。",
            "ssh_init_commands": ["screen-length disable"],
            "commands": [
                _cmd("h3c_ver", "版本与运行时间", "system", "display version"),
                _cmd("h3c_dev", "设备板卡与硬件状态", "hardware", "display device"),
                _cmd("h3c_env", "环境温度状态", "thermal", "display environment"),
                _cmd("h3c_fan", "风扇运行状态", "thermal", "display fan"),
                _cmd("h3c_power", "电源模块状态", "power", "display power"),
                _cmd("h3c_cpu", "CPU 利用率", "cpu", "display cpu-usage"),
                _cmd("h3c_mem", "内存利用率", "memory", "display memory"),
                _cmd("h3c_if", "接口摘要状态", "network", "display interface brief"),
                _cmd("h3c_opt", "光模块告警信息", "network", "display transceiver alarm interface"),
                _cmd("h3c_stp", "STP 生成树摘要", "network", "display stp brief"),
                _cmd("h3c_irf", "IRF 堆叠状态", "cluster", "display irf"),
                _cmd("h3c_alarm", "当前告警与近期日志", "logs", "display logbuffer level 4 size 60"),
            ],
        },
        {
            "id": "switch_huawei_vrp",
            "name": "华为 VRP 交换机巡检",
            "device_type": "switch",
            "vendor": "华为/超聚变",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于华为 CloudEngine / S 系列（如 S5700/S6700/CE6800）VRP 交换机。",
            "ssh_init_commands": ["screen-length 0 temporary"],
            "commands": [
                _cmd("hwsw_ver", "版本与运行时间", "system", "display version"),
                _cmd("hwsw_esn", "设备序列号(ESN)", "asset", "display esn"),
                _cmd("hwsw_patch", "补丁版本信息", "system", "display patch-information"),
                _cmd("hwsw_health", "整机健康摘要", "hardware", "display health"),
                _cmd("hwsw_dev", "设备单板状态", "hardware", "display device"),
                _cmd("hwsw_env", "温度检查", "thermal", "display temperature all"),
                _cmd("hwsw_fan", "风扇状态", "thermal", "display fan"),
                _cmd("hwsw_power", "电源状态", "power", "display power"),
                _cmd("hwsw_cpu", "CPU 使用率", "cpu", "display cpu-usage"),
                _cmd("hwsw_mem", "内存使用率", "memory", "display memory-usage"),
                _cmd("hwsw_if", "接口摘要状态", "network", "display interface brief"),
                _cmd("hwsw_opt", "光模块信息与告警", "network", "display transceiver", timeout=35),
                _cmd("hwsw_stp", "STP 生成树摘要", "network", "display stp brief"),
                _cmd("hwsw_stack", "堆叠状态(iStack)", "cluster", "display stack"),
                _cmd("hwsw_alarm", "活动告警", "logs", "display alarm active"),
                _cmd("hwsw_trap", "近期 Trap 告警", "logs", "display trapbuffer size 40"),
                _cmd("hwsw_log", "近期系统日志", "logs", "display logbuffer size 60"),
                _cmd("hwsw_clock", "系统时间", "service", "display clock"),
            ],
        },
        {
            "id": "switch_cisco",
            "name": "Cisco IOS / NX-OS 交换机巡检",
            "device_type": "switch",
            "vendor": "Cisco",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 Cisco Catalyst IOS/IOS-XE 及 Nexus NX-OS 交换机。",
            "ssh_init_commands": ["terminal length 0"],
            "commands": [
                _cmd("c_ver", "版本与运行时间", "system", "show version"),
                _cmd("c_inv", "硬件清单与序列号", "asset", "show inventory"),
                _cmd("c_env", "环境/温度/风扇/电源", "thermal", "show environment all"),
                _cmd("c_cpu", "CPU 利用率", "cpu", "show processes cpu sorted | exclude 0.00%"),
                _cmd("c_mem", "内存利用率", "memory", "show processes memory sorted"),
                _cmd("c_if", "接口摘要状态", "network", "show ip interface brief"),
                _cmd("c_err", "接口错误计数摘要", "network", "show interfaces status err-disabled"),
                _cmd("c_log", "近期告警日志", "logs", "show logging last 60"),
            ],
        },
        {
            "id": "switch_ruijie_rgos",
            "name": "锐捷 RGOS 交换机巡检",
            "device_type": "switch",
            "vendor": "锐捷",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于锐捷 RG-S 系列 RGOS 交换机。",
            "ssh_init_commands": ["terminal length 0"],
            "commands": [
                _cmd("rj_ver", "版本与运行时间", "system", "show version"),
                _cmd("rj_temp", "设备温度", "thermal", "show temperature"),
                _cmd("rj_fan", "风扇状态", "thermal", "show fan"),
                _cmd("rj_power", "电源状态", "power", "show power"),
                _cmd("rj_cpu", "CPU 利用率", "cpu", "show cpu"),
                _cmd("rj_mem", "内存利用率", "memory", "show memory"),
                _cmd("rj_if", "接口摘要状态", "network", "show interface status"),
                _cmd("rj_log", "近期日志", "logs", "show logging | tail 60"),
            ],
        },
        {
            "id": "switch_dell_os9_os10",
            "name": "Dell 网络交换机 OS9/OS10 (S4048/S4148)",
            "device_type": "switch",
            "vendor": "Dell",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 Dell PowerSwitch / Networking S4048(OS9)、S4148(OS10)、S4810/S5200 等网络交换机。",
            "ssh_init_commands": ["terminal length 0"],
            "commands": [
                _cmd("dellsw_ver", "版本与运行时间", "system", "show version"),
                _cmd("dellsw_inv", "硬件清单与序列号", "asset", "show inventory"),
                _cmd("dellsw_sys", "系统概要与硬件状态", "hardware", "show system"),
                _cmd("dellsw_env", "温度/风扇/电源环境", "thermal", "show environment"),
                _cmd("dellsw_cpu", "CPU 利用率", "cpu", "show processes cpu summary"),
                _cmd("dellsw_mem", "内存利用率", "memory", "show processes memory"),
                _cmd("dellsw_if", "接口摘要状态", "network", "show interface status"),
                _cmd("dellsw_ip_if", "三层接口摘要", "network", "show ip interface brief"),
                _cmd("dellsw_opt", "光模块信息与告警", "network", "show interface transceiver", timeout=35),
                _cmd("dellsw_stp", "STP 生成树状态", "network", "show spanning-tree brief"),
                _cmd("dellsw_vlt", "VLT 堆叠/双活状态", "cluster", "show vlt"),
                _cmd("dellsw_log", "近期系统与告警日志", "logs", "show logging", timeout=35),
            ],
        },
        {
            "id": "switch_dell_n_series",
            "name": "Dell N系列网络交换机 OS6 (N1548等)",
            "device_type": "switch",
            "vendor": "Dell",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 Dell Networking N1548 / N2000 / N3000 / N4000 系列 OS6 交换机。",
            "ssh_init_commands": ["terminal length 0"],
            "commands": [
                _cmd("delln_ver", "版本与运行时间", "system", "show version"),
                _cmd("delln_inv", "硬件清单与序列号", "asset", "show inventory"),
                _cmd("delln_sw", "堆叠/整机状态", "hardware", "show switch"),
                _cmd("delln_env", "温度/风扇/电源环境", "thermal", "show environment"),
                _cmd("delln_cpu", "CPU 利用率", "cpu", "show process cpu"),
                _cmd("delln_mem", "内存利用率", "memory", "show memory"),
                _cmd("delln_if", "接口摘要状态", "network", "show interfaces status"),
                _cmd("delln_opt", "光模块信息", "network", "show interfaces transceiver", timeout=35),
                _cmd("delln_stp", "STP 生成树状态", "network", "show spanning-tree brief"),
                _cmd("delln_log", "缓冲区告警日志", "logs", "show logging buffered", timeout=35),
            ],
        },
        {
            "id": "switch_brocade_fos",
            "name": "Brocade / Connectrix 光纤交换机 (FOS)",
            "device_type": "switch",
            "vendor": "Brocade",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 Brocade Fabric OS 光纤交换机（含 Dell Connectrix B6510、浪潮 FS6600 等 OEM 机型）。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("brc_ver", "FOS 版本信息", "system", "version"),
                _cmd("brc_status", "交换机整机健康状态", "hardware", "switchstatusshow"),
                _cmd("brc_chassis", "机箱序列号与部件清单", "asset", "chassisshow"),
                _cmd("brc_uptime", "运行时间与负载", "cpu", "uptime"),
                _cmd("brc_sensor", "温度/风扇/电源传感器", "thermal", "sensorshow"),
                _cmd("brc_psu", "电源模块状态", "power", "psshow"),
                _cmd("brc_fan", "风扇模块状态", "thermal", "fanshow"),
                _cmd("brc_sw", "FC 端口与交换机状态", "network", "switchshow", timeout=35),
                _cmd("brc_err", "端口误码与错误统计", "network", "porterrshow", timeout=35),
                _cmd("brc_sfp", "光模块收发光功率", "network", "sfpshow -all", timeout=45),
                _cmd("brc_fabric", "Fabric 级联状态", "cluster", "fabricshow"),
                _cmd("brc_zone", "Zone 配置校验", "storage", "zoneshow --validate", timeout=35),
                _cmd("brc_maps", "MAPS 监控告警汇总", "logs", "mapsdb --show"),
                _cmd("brc_errdump", "系统错误日志", "logs", "errdump -r", timeout=45),
                _cmd("brc_lic", "License 授权状态", "system", "licenseshow"),
            ],
        },
        # --- 新增平台预设（CF22000 / H3C CAS / VMware / VxRail） ---
        {
            "id": "storage_h3c_cf22000",
            "name": "H3C CF22000 存储 SSH 巡检",
            "device_type": "storage",
            "vendor": "H3C",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 H3C CF22000（Primera/3PAR OEM）存储阵列 CLI 巡检，涵盖健康检查、节点环境、磁盘与告警。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("cf_sys", "系统概要与容量", "system", "showsys"),
                _cmd("cf_ver", "软件版本信息", "system", "showversion -a -b"),
                _cmd("cf_lic", "许可授权状态", "system", "showlicense"),
                _cmd("cf_alert", "当前活动告警", "logs", "showalert"),
                _cmd("cf_event", "近24小时事件日志", "logs", "showeventlog -d -oneline -min 1440", timeout=40),
                _cmd("cf_ch_net", "网络健康检查", "network", "checkhealth -detail -svc network", timeout=35),
                _cmd("cf_ch_port", "端口健康检查", "network", "checkhealth -detail -svc port", timeout=35),
                _cmd("cf_ch_rc", "远程复制健康检查", "storage", "checkhealth -detail -svc rc", timeout=35),
                _cmd("cf_ch_fs", "文件系统健康检查", "storage", "checkhealth -detail -svc fs", timeout=35),
                _cmd("cf_ch_vv", "虚拟卷健康检查", "storage", "checkhealth -detail -svc vv", timeout=35),
                _cmd("cf_ch_vlun", "VLUN 映射健康检查", "storage", "checkhealth -detail -svc vlun", timeout=35),
                _cmd("cf_ch_ld", "逻辑盘健康检查", "storage", "checkhealth -detail -svc ld", timeout=35),
                _cmd("cf_ch_qos", "QoS 健康检查", "storage", "checkhealth -detail -svc qos", timeout=35),
                _cmd("cf_node", "控制器节点详情", "hardware", "shownode -d"),
                _cmd("cf_nodeenv", "控制器温度与电源环境", "thermal", "shownodeenv"),
                _cmd("cf_cage", "硬盘框状态", "hardware", "showcage -d"),
                _cmd("cf_cage_pwr", "硬盘框电源状态", "power", "showcage -power"),
                _cmd("cf_pd", "物理盘与 Chunklet 状态", "storage", "showpd -c"),
                _cmd("cf_cpg", "CPG 存储池状态", "storage", "showcpg"),
                _cmd("cf_vv", "虚拟卷列表与状态", "storage", "showvv"),
                _cmd("cf_port", "前端/后端端口状态", "network", "showport"),
            ],
        },
        {
            "id": "virt_h3c_cas_ssh",
            "name": "H3C CAS / CVM / CVK 巡检",
            "device_type": "virtualization",
            "vendor": "H3C",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 H3C CAS 管理节点（CVM）与计算节点（CVK）日常巡检，支持配合离线导出的 ini_alarm/asset JSON 分析。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("cas_host", "主机名与运行时间", "system", "hostname; uptime; date; hwclock -r 2>/dev/null || true"),
                _cmd("cas_ver", "CAS 版本与内核信息", "system", "cat /etc/cas-release 2>/dev/null || ls /etc/cas* 2>/dev/null || true; uname -a"),
                _cmd("cas_cpu", "CPU 负载", "cpu", "nproc; cat /proc/loadavg"),
                _cmd("cas_mem", "内存与 Swap 使用率", "memory", "free -h"),
                _cmd("cas_disk", "文件系统空间与 inode", "storage", "df -hT -x tmpfs -x devtmpfs; df -i -x tmpfs -x devtmpfs"),
                _cmd("cas_o2cb", "OCFS2 / o2cb 集群状态", "cluster", "service o2cb status 2>/dev/null || systemctl status o2cb --no-pager 2>/dev/null || true; cat /etc/ocfs2/cluster.conf 2>/dev/null || true"),
                _cmd("cas_defunct", "僵尸进程检查", "service", "ps -eo stat,pid,ppid,cmd | awk '$1 ~ /^Z/'"),
                _cmd("cas_virsh", "虚拟机运行清单", "service", "virsh list --all 2>/dev/null || true"),
                _cmd("cas_net", "网卡链路与丢包统计", "network", "ip -br link; ip -s link"),
                _cmd("cas_dmesg", "内核近期错误日志", "logs", "dmesg -T --level=err,crit,alert,emerg 2>/dev/null | tail -n 50 || dmesg | tail -n 50"),
                _cmd("cas_svc", "失败的 Systemd 服务", "service", "systemctl --failed --no-pager 2>/dev/null || true"),
            ],
        },
        {
            "id": "virt_vmware_esxi_ssh",
            "name": "VMware ESXi 主机巡检",
            "device_type": "virtualization",
            "vendor": "VMware",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 VMware ESXi 6.7 / 7.0 / 8.0 主机 SSH 巡检（需先在主机开启 SSH 服务）。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("esxi_ver", "ESXi 版本与构建号", "system", "esxcli system version get"),
                _cmd("esxi_plat", "硬件型号与序列号", "asset", "esxcli hardware platform get"),
                _cmd("esxi_time", "系统时间与 NTP 状态", "service", "esxcli system time get; esxcli system ntp get 2>/dev/null || true"),
                _cmd("esxi_sdr", "硬件传感器状态(IPMI)", "sensor", "esxcli hardware ipmi sdr list", timeout=40),
                _cmd("esxi_dev", "存储设备列表", "storage", "esxcli storage core device list | grep -E 'Display Name:|Status:|Size:|Is SSD:|Device Type:'", timeout=40),
                _cmd("esxi_vmfs", "VMFS 存储卷清单", "storage", "esxcli storage vmfs extent list"),
                _cmd("esxi_nic", "物理网卡状态", "network", "esxcli network nic list"),
                _cmd("esxi_vsan", "vSAN 集群健康状态", "cluster", "esxcli vsan health cluster list 2>/dev/null || true", timeout=40),
                _cmd("esxi_vmnic_err", "主机运行时间与负载", "cpu", "uptime; esxcli system stats uptime get"),
            ],
        },
        {
            "id": "virt_vmware_vcenter",
            "name": "VMware vCenter (VCSA) 巡检",
            "device_type": "virtualization",
            "vendor": "VMware",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 VMware vCenter Server Appliance (VCSA 7/8) SSH 巡检，若默认进入 Appliance Shell 可先切换至 bash。",
            "ssh_init_commands": ["shell"],
            "commands": [
                _cmd("vc_ver", "vCenter 版本信息", "system", "cat /etc/applmgmt/appliance/build_number 2>/dev/null || vpxd -v 2>/dev/null || uname -a"),
                _cmd("vc_svc", "核心服务运行状态", "service", "vmon-cli -S 2>/dev/null || service-control --status 2>/dev/null || true", timeout=40),
                _cmd("vc_disk", "分区容量检查", "storage", "df -hT -x tmpfs -x devtmpfs"),
                _cmd("vc_mem", "内存与 Swap 使用率", "memory", "free -m"),
                _cmd("vc_time", "系统时间与 NTP", "service", "date; timedatectl status 2>/dev/null || ntpq -p 2>/dev/null || true"),
                _cmd("vc_cert", "证书过期时间概览", "service", "for s in /usr/lib/vmware-vmafd/bin/vecs-cli; do [ -x $s ] && $s entry list --store MACHINE_SSL_CERT --text | grep -E 'Not Before|Not After|Subject:' | head -n 12; done", timeout=30),
                _cmd("vc_uptime", "运行时间与负载", "cpu", "uptime"),
            ],
        },
        {
            "id": "virt_dell_vxrail",
            "name": "Dell VxRail 超融合节点巡检",
            "device_type": "virtualization",
            "vendor": "VxRail",
            "protocol": "ssh",
            "is_preset": True,
            "description": "适用于 Dell VxRail 超融合节点（ESXi + vSAN + iSM 状态），建议配合带外 iDRAC Redfish 预设同时巡检硬件。",
            "ssh_init_commands": [],
            "commands": [
                _cmd("vx_ver", "ESXi 与节点版本", "system", "esxcli system version get"),
                _cmd("vx_plat", "硬件型号与序列号", "asset", "esxcli hardware platform get"),
                _cmd("vx_vsan_get", "vSAN 集群成员状态", "cluster", "esxcli vsan cluster get"),
                _cmd("vx_vsan_health", "vSAN 健康检查汇总", "cluster", "esxcli vsan health cluster list", timeout=50),
                _cmd("vx_sdr", "硬件传感器状态(IPMI)", "sensor", "esxcli hardware ipmi sdr list", timeout=40),
                _cmd("vx_dev", "磁盘与 SSD 状态", "storage", "esxcli storage core device list | grep -E 'Display Name:|Status:|Size:|Is SSD:|Model:'", timeout=40),
                _cmd("vx_nic", "物理网卡状态", "network", "esxcli network nic list"),
                _cmd("vx_vib", "VxRail / iSM 组件版本", "service", "esxcli software vib list | grep -iE 'vxrail|ism|dcism|marvin|ptagent' || true"),
                _cmd("vx_time", "时间与运行状态", "service", "esxcli system time get; uptime"),
            ],
        },
        {
            "id": "storage_api_auto",
            "name": "通用存储 · REST API 自动识别",
            "device_type": "storage",
            "vendor": "通用",
            "protocol": "api",
            "is_preset": True,
            "description": "只读 REST API 优先：自动探测 Dell Unity / PowerStore / Dell SC / HDS VSP / Swordfish，401/403 不重试并强制注销会话",
            "commands": [
                _cmd("storage_api_snapshot", "存储 REST API 只读快照采集", "storage", "COLLECT_SNAPSHOT", timeout=45),
            ],
        },
        {
            "id": "storage_dell_api",
            "name": "Dell 存储 · Unity/PowerStore/SC API",
            "device_type": "storage",
            "vendor": "Dell",
            "protocol": "api",
            "is_preset": True,
            "description": "Dell Unity (443) / PowerStore (443 + DRR/Wear Metrics) / Dell SC DSM (3033) 只读 REST API 采集",
            "commands": [
                _cmd("storage_api_snapshot", "Dell 存储 REST API 只读快照采集", "storage", "COLLECT_SNAPSHOT", timeout=45),
            ],
        },
        {
            "id": "storage_hds_vsp_api",
            "name": "HDS VSP · PF-REST API (GUM/CM)",
            "device_type": "storage",
            "vendor": "HDS",
            "protocol": "api",
            "is_preset": True,
            "description": "HDS VSP 内置 GUM (443) 或外置 CM REST (23451) 只读采集，短 aliveTime 会话并在结束时强制注销",
            "commands": [
                _cmd("storage_api_snapshot", "HDS VSP PF-REST 只读快照采集", "storage", "COLLECT_SNAPSHOT", timeout=45),
            ],
        },
    ]


def ensure_default_presets(overwrite: bool = False) -> int:
    ensure_base_dirs()
    readme_path = TOOLS_DIR / "_schema_readme.txt"
    if not readme_path.exists():
        readme_path.write_text(
            "巡检指令集存放目录 (/data/inspect/tools/)\n"
            "====================================\n"
            "每个 .json 文件对应一套可复用的巡检指令集，既可通过 Web 界面编辑，\n"
            "也可以直接在此目录中修改或新增。\n\n"
            "关键字段说明：\n"
            "- id: 唯一标识（与文件名一致，如 switch_h3c_comware）\n"
            "- device_type: server / storage / switch / virtualization / other\n"
            "- vendor: 通用 / Dell / HPE / 华为/超聚变 / 浪潮 / H3C / 联想 / Cisco / 锐捷 / Brocade / VMware / VxRail\n"
            "- protocol: redfish / ipmi / ssh\n"
            "- ssh_init_commands: 仅 SSH 交互模式生效（如关闭分屏显示）\n"
            "- commands: 指令列表，Redfish 支持 {system_id}/{chassis_id}/{manager_id} 自动发现\n",
            encoding="utf-8",
        )
    count = 0
    for preset in build_default_presets():
        target = TOOLS_DIR / f"{preset['id']}.json"
        if overwrite or not target.exists():
            preset["updated_at"] = now_iso()
            write_json_atomic(target, preset)
            count += 1
    return count


def list_tools(
    device_type: str | None = None,
    vendor: str | None = None,
    protocol: str | None = None,
) -> list[dict[str, Any]]:
    ensure_default_presets(overwrite=False)
    items: list[dict[str, Any]] = []
    for path in sorted(TOOLS_DIR.glob("*.json")):
        data = read_json(path, None)
        if not isinstance(data, dict) or not data.get("id"):
            continue
        if device_type and data.get("device_type") != device_type:
            continue
        if vendor and data.get("vendor") != vendor:
            continue
        if protocol and data.get("protocol") != protocol:
            continue
        data["file_path"] = f"data/inspect/tools/{path.name}"
        items.append(data)
    items.sort(key=lambda x: (x.get("device_type", ""), 0 if x.get("vendor") != "通用" else 1, x.get("name", "")))
    return items


def get_tool(tool_id: str) -> dict[str, Any] | None:
    safe_id = sanitize_segment(tool_id, "指令集ID")
    path = TOOLS_DIR / f"{safe_id}.json"
    data = read_json(path, None)
    if isinstance(data, dict):
        data["file_path"] = f"data/inspect/tools/{path.name}"
        return data
    return None


def save_tool(payload: dict[str, Any]) -> dict[str, Any]:
    ensure_base_dirs()
    safe_id = sanitize_segment(str(payload.get("id", "")), "指令集ID")
    data = dict(payload)
    data["id"] = safe_id
    data["updated_at"] = now_iso()
    data.pop("file_path", None)
    path = TOOLS_DIR / f"{safe_id}.json"
    write_json_atomic(path, data)
    data["file_path"] = f"data/inspect/tools/{path.name}"
    return data


def clone_tool(source_id: str, new_id: str, new_name: str) -> dict[str, Any]:
    src = get_tool(source_id)
    if not src:
        raise FileNotFoundError(f"指令集「{source_id}」不存在")
    safe_new = sanitize_segment(new_id, "新指令集ID")
    if (TOOLS_DIR / f"{safe_new}.json").exists():
        raise ValueError(f"指令集 ID「{safe_new}」已存在")
    cloned = dict(src)
    cloned["id"] = safe_new
    cloned["name"] = new_name.strip()
    cloned["is_preset"] = False
    return save_tool(cloned)


def delete_tool(tool_id: str) -> None:
    safe_id = sanitize_segment(tool_id, "指令集ID")
    path = TOOLS_DIR / f"{safe_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"指令集「{tool_id}」不存在")
    path.unlink()


def match_tools_for_device(device: dict[str, Any], allowed_protocols: list[str] | None = None) -> list[dict[str, Any]]:
    """Select best-matching inspection command sets for a device by type, vendor, and protocol."""
    all_tools = list_tools()
    by_id = {t["id"]: t for t in all_tools}
    dev_order = list(device.get("preferred_protocols") or default_protocols_for_type(str(device.get("device_type") or "")))
    if allowed_protocols:
        allowed = set(allowed_protocols)
        # Honor per-device protocol priority order filtered by allowed checkboxes
        protocols = [p for p in dev_order if p in allowed]
    else:
        protocols = dev_order

    # Explicit default tool takes highest priority
    explicit_id = str(device.get("default_tool_id") or "").strip()
    selected: list[dict[str, Any]] = []
    if explicit_id and explicit_id in by_id:
        t = by_id[explicit_id]
        if t.get("protocol") in protocols:
            selected.append(t)

    dtype = str(device.get("device_type") or "server")
    vendor = str(device.get("vendor") or "通用").strip()

    for proto in protocols:
        if any(s.get("protocol") == proto for s in selected):
            continue
        # Only try protocols the device actually has credentials for (if credentials exist at all)
        if proto == "api":
            has_cred = bool(device.get("api_user") or device.get("redfish_user") or device.get("ssh_user"))
        else:
            has_cred = bool(device.get(f"{proto}_user"))
        if not has_cred:
            continue
        # 1. Exact device_type + vendor + protocol
        exact = [
            t for t in all_tools
            if t.get("device_type") == dtype and t.get("vendor") == vendor and t.get("protocol") == proto
        ]
        if exact:
            # Prefer custom (non-preset) if user created one
            exact.sort(key=lambda x: (1 if x.get("is_preset") else 0, x.get("name", "")))
            selected.append(exact[0])
            continue
        # 2. Fallback to generic preset for same device_type + protocol
        generic = [
            t for t in all_tools
            if t.get("device_type") == dtype and t.get("vendor") == "通用" and t.get("protocol") == proto
        ]
        if generic:
            selected.append(generic[0])
            continue
        # 3. For server/storage/other, allow generic server protocol preset fallback
        if proto in {"redfish", "ipmi", "ssh"}:
            fb = [t for t in all_tools if t.get("vendor") == "通用" and t.get("protocol") == proto]
            if fb:
                selected.append(fb[0])

    # Preserve preferred protocol order when running tools
    order_idx = {p: i for i, p in enumerate(protocols)}
    selected.sort(key=lambda t: order_idx.get(str(t.get("protocol") or ""), 99))
    return selected
