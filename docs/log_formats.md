# 诊断日志与巡检包格式参考

> 本文档仅记录字段结构与脱敏示例，不包含真实客户大文件或密码凭据。

## 1. H3C UniServer HDM `.sds` 诊断包

实测 H3C R4900 G3 / UIS-Cell 3030 G3 导出的 `.sds` 为**未加密标准 TAR 归档**（部分版本内置 `.xlsx` 文件会导致 `zipfile.is_zipfile()` 误判为 ZIP，因此解析器必须优先使用 `tarfile.open(..., "r:")` 打开）。文本文件需使用 `UTF-8` 解码并在失败时回退至 `GB18030`。

- 路径差异：不同 HDM 版本成员路径可能带或不带 `./` 前缀，需统一标准化 `name.lstrip("./")`。
- 关键文件：
  - `static/board_cfg.ini`：`Board Type`、`Board Version`
  - `static/FruInfo.ini`：板卡/整机 FRU 信息（序列号亦可从文件名 `HDM<SN>_<DATE>.sds` 兜底提取）
  - `static/firmware_version.ini`：`BIOS Version`、`ME Version`、`CPLD Version`、`HDM Version`
  - `static/hardware_info.ini`：CPU、内存等硬件明细
  - `static/psu_cfg.ini`：`Current Host State`、`Current total power(W)`、各电源模块 `Power ID` / `Present Status` / `Model` / `SN` / `Max Power(W)`
  - `static/sensor_info.ini`：竖线分隔表格 `Sensor Name | Reading | Unit | Status | Crit low | Major low | Minor low | Minor high | Major high | Crit high`
  - `static/PMC_raid_*.txt` / `static/LSI_*_raid_conf*.txt`：RAID 控制器型号、固件、SN、缓存、温度、逻辑盘状态
  - `static/smartdata/**/*analysis_slot*.txt`：磁盘序列号、`Current Drive Temperature`、`Drive Trip Temperature`、`Elements in grown defect list`
  - `user/test.csv`：SEL 事件日志 CSV（含 `Severity Level`、`SensorTypeStr`、`SensorName`、`Event Occurred Time`、`DescInfo`、`Explanation`、`Suggestion`）
- 跳过项：`dump/*.dup`（约 15 MB/个 的二进制转储）。

## 2. H3C CF22000（Primera / 3PAR OEM）巡检包

文件命名通常为 `3par_collect_<YYYYMMDDHHMMSS>.zip`，内含：

- `package_info.json`：采集客户端信息（如 `client_type`、`client_version`）
- `result_*/cmdsResult/storage/<IP>_CF22000_<TS>.xml`：
  - XML 结构：`<results><result><command><![CDATA[...]]></command><echo><![CDATA[...]]></echo></result></results>`
  - 关键指令：
    - `showsys`：系统名称、型号、序列号、节点数、容量（`TotalCap / AllocCap / FreeCap / FailedCap`，MiB）
    - `showversion -a -b`：软件版本
    - `showalert`：`no alerts` 表示无当前告警
    - `checkhealth -detail -svc {network,port,rc,fs,vv,vlun,ld,qos,...}`：健康项包含 `"The following components are healthy:"`，异常项输出摘要表（`Component / Summary Description / Qty`）及明细表
    - `showpd -c`：物理盘状态表（`Id CagePos Type State ...`）
    - `shownode -d` / `shownodeenv` / `showcage -d` / `showcage -power` / `showeventlog -d -oneline ...`
- `result_*/cmdsResult/storage/big_data/*.txt`：7 天性能统计（`srstatpd` / `srstatvlun` / `statvlun`），离线解析默认跳过明细只记录统计存在性。

## 3. Dell PowerStore `service-data.tgz`

体量较大（数百 MB，10,000+ 文件），解析器**必须流式读取** `tarfile.open(..., "r:gz")`，严禁全量解压到磁盘。成员名剥离顶层目录前缀后检查 `node_a/` 与 `node_b/`：

- `node_*/command_output/svc_diag_list_--info.txt`：`Node ID`、`Appliance Friendly Name`、`Service Tag`、`Model Number`、`Software Revision`、`Management IP Address`、`Boot Mode`、`Bootcount`
- `node_*/command_output/svc_diag_list_--basic.txt`：集群拓扑（`name`、`state`、`release_version`、`appliance count`、`serial_number`）
- `node_*/command_output/svc_diag_list_--show_drives.txt`：物理盘清单
- `node_*/command_output/svc_diag_list_--battery.txt`：电池状态
- `node_*/command_output/svc_coredump_check.json`：`cores.node_a` / `cores.node_b`（`processing` / `processed` / `collecting` / `collected`）
- `node_*/command_output/cyc_get_free_space.sh.txt`、`cyc_ipmitool_sensor_list.txt`
- `node_*/config_capture_management_data/alert.json`：`{"data": [{event_code, description_l10n, severity, state, is_acknowledged, generated_timestamp, cleared_timestamp, name, ...}]}`
- `node_*/config_capture_management_data/alert_health_view.json`：活动告警视图
- `node_*/config_capture_management_data/hardware.json`：`{"data": [{name, part_number, serial_number, lifecycle_state, stale_state, slot, type, extra_details}]}`
- `node_*/config_capture_management_data/system_health_check_table.json`：`{"data": [{name, failure_description, location, repair_details, system_impact, type}]}`（`failure_description == "None"` 表示通过）

## 4. H3C CAS v7.0 巡检 JSON

现场导出可能为**两个独立文件**，也可能为合并后的单个 JSON：

- `ini_alarm_<TS>.json`：包含 `alarmList[]`（`itemCode`, `itemName`, `itemCategory`, `level` — 注意可能为字符串或整数 `1/2/3`, `pass` — `"0"` 未通过 / `"1"` 通过, `alarmContent`, `description`）
- `asset_<TS>.json`：
  - `resourceInfo[]`：`product`, `version`, `patchVersion[]`, `managerAddress`, `resourceSN`, `inspectionTime`, `hostCPUs`, `vmCPUs`, `hostMems`, `vmMems`, `storageCapacityTotal`, `storageCapacityAvailable`, `licenseValidityPeriod`
  - `hostResource[]`：`hostName`, `clusterName`, `hostpoolName`, `hostStat`, `cpu`, `cpuUsage`, `memory`, `memoryUsage`, `diskCapacity`
  - `storageResource[]`：`hostName`, `storageName`, `storageType`, `storageStat`, `storageCapacityTotal`, `storageCapacityAllocated`, `storageCapacityAvailable`, `storageLockType`
  - `vmList[]`：`vmName`, `hostName`, `clusterName`, `vmStat`, `CASToolStat`, `cpu`, `cpuUsage`, `memory`, `memoryUsage`, `osType`（解析时丢弃体积巨大的 `netRwTrend` / `iopsTrend` 时序数组）
  - `serverHardwareInfo`：`basicInfo[]`（`hostName`, `serialNumber`, `manufacturer`, `productName`, `biosVersion`）、`cpuInfo[]`、`RAIDCardInfo[]`、`networkCardInfo[]`（`stat`, `speed`, `cardName`）、`GPUCardInfo[]`

批量导入同批次的 `ini_alarm_<TS>.json` 与 `asset_<TS>.json` 时，解析器会自动按时间戳（或告警+资产配对）合并为同一份集群巡检记录。

## 5. VMware ESXi / vCenter / vSAN 与 Dell VxRail

- **主动巡检**：通过 SSH 执行预设 `esxcli` / VCSA 命令集采集版本、硬件平台、IPMI 传感器、存储设备、VMFS、物理网卡、vSAN 集群健康及系统时间。
- **离线诊断包**：支持 `.tgz` / `.tar.gz` / `.zip` 日志包与文本日志归档，自动识别 `commands/`、`vm-support` 等结构并扫描关键告警（PSOD、APD/PDL、vSAN health、disk/NIC failure）。

## 6. 交换机 Support / Diagnostic 诊断包

- **H3C Comware**：SSH 交互执行 `display diagnostic-information`，应答 `Y` 后解析生成的 `flash:/diag_*.tar.gz`（或 `.diag`）路径，通过 Paramiko SFTP 拉取到本地 `dumps/` 目录；可选执行 `logfile save` 与 `diagnostic-logfile save`。
- **华为 VRP**：SSH 交互采集 `display diagnostic-information` 或拉取对应诊断文件。
- **Cisco / 锐捷**：SSH 流式捕获 `show tech-support` 输出并归档分析。
