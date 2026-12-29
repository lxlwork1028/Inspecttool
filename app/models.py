"""Pydantic schemas for InspectTool APIs and persistence."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field, model_validator

DeviceType = Literal["server", "storage", "switch", "virtualization", "other"]
ProtocolType = Literal["redfish", "ipmi", "ssh"]
HealthStatus = Literal["healthy", "warning", "critical", "unknown"]

DEFAULT_PROTOCOL_PRIORITY: dict[str, list[ProtocolType]] = {
    "server": ["redfish", "ipmi", "ssh"],
    "storage": ["ssh", "redfish", "ipmi"],
    "switch": ["ssh"],
    "virtualization": ["ssh", "redfish"],
    "other": ["ssh", "redfish", "ipmi"],
}


def default_protocols_for_type(device_type: str) -> list[str]:
    """Return default protocol priority: servers prefer redfish; storage & switches prefer ssh."""
    return list(DEFAULT_PROTOCOL_PRIORITY.get(str(device_type or "other"), ["ssh", "redfish", "ipmi"]))

DEVICE_TYPE_LABELS: dict[str, str] = {
    "server": "服务器",
    "storage": "存储设备",
    "switch": "交换机",
    "virtualization": "虚拟化/超融合",
    "other": "其他设备",
}

VENDOR_OPTIONS: list[str] = [
    "通用",
    "Dell",
    "HPE",
    "华为/超聚变",
    "浪潮",
    "H3C",
    "联想",
    "Cisco",
    "锐捷",
    "Brocade",
    "VMware",
    "VxRail",
    "其他",
]

HEALTH_LABELS: dict[str, str] = {
    "healthy": "正常",
    "warning": "警告",
    "critical": "严重",
    "unknown": "未知",
}


class CustomerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = ""
    contact: str = ""
    location: str = ""


class CustomerUpdate(BaseModel):
    new_name: str | None = None
    description: str | None = None
    contact: str | None = None
    location: str | None = None


class DeviceAssetInfo(BaseModel):
    vendor: str = ""
    model: str = ""
    serial_number: str = ""
    bios_version: str = ""
    bmc_version: str = ""
    os_or_firmware: str = ""
    cpu_summary: str = ""
    cpu_count: int | None = None
    memory_gb: float | None = None
    memory_summary: str = ""
    disk_count: int | None = None
    disk_summary: str = ""
    nic_summary: str = ""
    power_state: str = ""
    health_status: str = ""
    hostname: str = ""
    collected_at: str = ""
    source_protocol: str = ""
    raw_fields: dict[str, Any] = Field(default_factory=dict)


class DeviceBase(BaseModel):
    name: str = Field("", max_length=120)
    ip: str = Field("", max_length=100)
    device_type: DeviceType = "server"
    vendor: str = "通用"
    model: str = ""
    serial_number: str = ""
    role: str = ""
    location: str = ""
    # Protocols & ports (empty defaults to policy by device_type)
    preferred_protocols: list[ProtocolType] = Field(default_factory=list)
    bmc_ip: str = ""
    redfish_port: int = Field(443, ge=1, le=65535)
    redfish_user: str = ""
    redfish_password: str = ""
    ipmi_port: int = Field(623, ge=1, le=65535)
    ipmi_user: str = ""
    ipmi_password: str = ""
    ssh_port: int = Field(22, ge=1, le=65535)
    ssh_user: str = ""
    ssh_password: str = ""
    ssh_enable_password: str = ""
    verify_ssl: bool = False
    default_tool_id: str = ""
    tags: list[str] = Field(default_factory=list)
    notes: str = ""
    enabled: bool = True

    @model_validator(mode="after")
    def _apply_default_protocols(self) -> "DeviceBase":
        if not self.preferred_protocols:
            self.preferred_protocols = default_protocols_for_type(self.device_type)  # type: ignore[assignment]
        return self


class DeviceCreate(DeviceBase):
    pass


class DeviceUpdate(BaseModel):
    name: str | None = None
    ip: str | None = None
    device_type: DeviceType | None = None
    vendor: str | None = None
    model: str | None = None
    serial_number: str | None = None
    role: str | None = None
    location: str | None = None
    preferred_protocols: list[ProtocolType] | None = None
    bmc_ip: str | None = None
    redfish_port: int | None = None
    redfish_user: str | None = None
    redfish_password: str | None = None
    ipmi_port: int | None = None
    ipmi_user: str | None = None
    ipmi_password: str | None = None
    ssh_port: int | None = None
    ssh_user: str | None = None
    ssh_password: str | None = None
    ssh_enable_password: str | None = None
    verify_ssl: bool | None = None
    default_tool_id: str | None = None
    tags: list[str] | None = None
    notes: str | None = None
    enabled: bool | None = None


class DeviceBatchDelete(BaseModel):
    device_ids: list[str]


class DeviceBatchAdd(BaseModel):
    devices: list[DeviceCreate]


class AssetCollectRequest(BaseModel):
    device_ids: list[str] | None = None
    protocols: list[ProtocolType] | None = None
    timeout: int = Field(15, ge=3, le=120)
    concurrency: int = Field(5, ge=1, le=30)


class ScanRequest(BaseModel):
    target: str = Field(..., min_length=1, description="CIDR 或 IP 范围，如 192.168.1.0/24 或 192.168.1.1-192.168.1.50")
    tcp_ports: list[int] = Field(default_factory=lambda: [22, 443, 80, 161])
    probe_ipmi: bool = True
    probe_redfish: bool = True
    probe_ssh_banner: bool = True
    timeout: float = Field(1.0, ge=0.2, le=5.0)
    concurrency: int = Field(64, ge=1, le=200)


class ToolCommand(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    category: str = "general"
    command: str = Field(..., min_length=1)
    description: str = ""
    enabled: bool = True
    timeout: int = Field(25, ge=3, le=180)
    expand_members: bool = False
    max_members: int = Field(32, ge=1, le=256)


class ToolPreset(BaseModel):
    id: str = Field(..., min_length=1, max_length=80)
    name: str = Field(..., min_length=1, max_length=120)
    device_type: DeviceType = "server"
    vendor: str = "通用"
    protocol: ProtocolType = "ssh"
    is_preset: bool = False
    description: str = ""
    ssh_init_commands: list[str] = Field(default_factory=list)
    commands: list[ToolCommand] = Field(default_factory=list)
    updated_at: str = ""


class ToolCloneRequest(BaseModel):
    new_id: str = Field(..., min_length=1, max_length=80)
    new_name: str = Field(..., min_length=1, max_length=120)


class InspectionStartRequest(BaseModel):
    customer_name: str
    device_ids: list[str] | None = None
    protocols: list[ProtocolType] = Field(default_factory=lambda: ["redfish", "ipmi", "ssh"])
    tool_overrides: dict[str, list[str]] = Field(
        default_factory=dict,
        description="可选：device_id -> tool_id 列表；若为空则按设备默认或厂家/类型自动匹配",
    )
    timeout: int = Field(25, ge=5, le=180)
    concurrency: int = Field(5, ge=1, le=30)
    auto_analyze: bool = False


class LogZipRequest(BaseModel):
    customer_name: str
    entries: list[str] = Field(
        ...,
        min_length=1,
        description="相对 log/<customer_name>/ 的路径列表（可以是日期/时间目录或具体文件）",
    )
    archive_name: str = ""


class LogDeleteRequest(BaseModel):
    customer_name: str
    entries: list[str] = Field(
        ...,
        min_length=1,
        description="相对 log/<customer_name>/ 的路径列表（日期/时间目录或具体文件）",
    )


class ReportDeleteRequest(BaseModel):
    customer_name: str
    path: str = Field(..., min_length=1, description="相对 data/<customer_name>/report/ 的报告文件路径")


class ReportAnalyzeRequest(BaseModel):
    customer_name: str
    date_str: str
    time_str: str
    use_ai: bool = True
    inspector_name: str = "运维工程师"
    custom_prompt: str = ""
    report_title: str = ""


class AIConfig(BaseModel):
    enabled: bool = False
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    model: str = "deepseek-chat"
    temperature: float = Field(0.2, ge=0.0, le=1.5)
    timeout: int = Field(90, ge=10, le=300)
    max_raw_chars_per_device: int = Field(4500, ge=500, le=20000)
    system_prompt: str = (
        "你是一名资深数据中心基础设施运维专家，精通服务器（Dell iDRAC、HPE iLO、华为/超聚变 iBMC、"
        "浪潮 BMC、H3C HDM、联想 XClarity）、存储（华为 OceanStor、Dell EMC、浪潮 AS、H3C）及交换机"
        "（H3C Comware、华为 VRP、Cisco IOS/NX-OS、锐捷 RGOS）巡检诊断。"
        "请基于输入的巡检数据与规则预检结果，严谨判断设备健康状态，不得编造不存在的指标或故障；"
        "返回符合要求的 JSON 结构。"
    )


class AppSettings(BaseModel):
    ai: AIConfig = Field(default_factory=AIConfig)
    ipmitool_path: str = ""
    default_inspector_name: str = "运维工程师"
    default_concurrency: int = Field(5, ge=1, le=30)
    default_timeout: int = Field(25, ge=5, le=180)
    org_name: str = "IT 基础设施运维中心"
    redact_secrets_in_logs: bool = True


class DiagImportLocalRequest(BaseModel):
    customer_name: str
    paths: list[str] = Field(..., min_length=1, description="本机绝对文件路径或目录路径")
    auto_analyze: bool = True
    use_ai: bool = False
    inspector_name: str = "运维工程师"


class DiagOOBCollectRequest(BaseModel):
    customer_name: str
    device_ids: list[str] | None = None
    custom_action_uri: str = ""
    custom_body: dict[str, Any] | None = None
    timeout: int = Field(180, ge=15, le=900)
    include_plaintext_fallback: bool = True
    auto_analyze: bool = False


class DiagSwitchCollectRequest(BaseModel):
    customer_name: str
    device_ids: list[str] | None = None
    include_logfiles: bool = True
    timeout: int = Field(180, ge=15, le=900)
    auto_analyze: bool = False


class PortableKitExportRequest(BaseModel):
    customer_name: str
    device_ids: list[str] | None = None
    protocols: list[ProtocolType] | None = None
    tool_overrides: dict[str, list[str]] = Field(default_factory=dict)
    platform: Literal["linux", "windows", "both"] = "both"
    include_passwords: bool = False
    include_python_runtime: bool = False
    archive_format: Literal["tar.gz", "zip"] | None = None
    concurrency: int = Field(5, ge=1, le=20)
    timeout: int = Field(25, ge=5, le=180)
