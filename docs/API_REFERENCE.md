# Redfish 与存储 API 文档手册

用途：给 InspectTool 自定义指令时查接口。分三部分：Redfish 官方标准与厂家实现、巡检常用 Redfish 路径速查、存储阵列 REST API。

---

## 一、Redfish 官方标准（DMTF）

| 文档 | 内容 | 入口 |
| --- | --- | --- |
| DSP0266 Redfish Specification | 主规范：协议、认证、查询参数、错误格式。当前 1.25.0 | https://dmtf.org/standards/redfish |
| DSP2046 Resource and Schema Guide | **写自定义指令最常用**：每个资源的全部属性表，按资源名组织 | 同上页面下载 |
| DSP0268 Data Model Specification | 每个 Schema 的规范描述 + 每种资源的示例 payload | 同上 |
| DSP8010 Schema Bundle | JSON Schema 原文件，在线版 https://redfish.dmtf.org/schemas/v1/DSP8010_2024.1.html | redfish.dmtf.org |
| DSP2053 Property Guide | 按属性名反查定义 | 同上 |

要点：先查 DSP2046 确认属性名，再到厂家手册确认该机型/固件是否实现（标准有 ≠ 厂家实现了）。

## 二、厂家 Redfish 实现文档

### Dell iDRAC
- 最新版指南在开发者门户：https://developer.dell.com → Servers → iDRAC9 / iDRAC10 Redfish API
- 入口说明 KB：https://www.dell.com/support/kbdoc/en-id/000178045/redfish-api-with-dell-integrated-remote-access-controller
- 旧版 PDF 示例（4.20.20.20）：https://dl.dell.com/topicspdf/idrac9-lifecycle-controller-v4x-series_api-guide_en-us.pdf
- 开源脚本库：GitHub 搜 Dell iDRAC-Redfish-Scripting（Python/PowerShell 示例，pip 包 IdracRedfishSupport）
- 资源 ID：`Systems/System.Embedded.1`、`Managers/iDRAC.Embedded.1`、`Chassis/System.Embedded.1`；服务标签在 `SKU` 字段

### HPE iLO
- 开发者站：https://developer.hpe.com （iLO Redfish API 参考）
- 资源 ID 为数字：`Systems/1`、`Managers/1`、`Chassis/1`；序列号在 `SerialNumber`

### H3C HDM
- 《H3C HDM2&HDM3 Redfish 参考手册》V1.11（HDM2-1.69+/2.06+、HDM3-1.06+，规范 1.15.1）：https://dlaz.h3c.com/websitedownload/cn/202404/22/20240422_63986_H3C%20HDM2%20Redfish%E5%8F%82%E8%80%83%E6%89%8B%E5%86%8C_V1_2105984_30001_0.pdf?verify=1780041685-j0HUgP4yGx%2f%2bqXHtILu872l1Ff%2fXizyQQEe2aEKeO4M%3d （链接带时效校验，失效去 h3c.com 文档中心搜标题）
- 《H3C HDM2 Redfish 技术白皮书》：https://www.h3c.com/cn/Service/Document_Software/Document_Center/Home/Public/00-Public/Learn_Technologies/White_Paper/H3C_HDM2_Redfish_WP-12709/?CHID=1142803
- 注意：H3C 硬盘路径用 `Storages` 复数；SSD 剩余寿命 `PredictedMediaLifeLeftPercent` 只对部分盘有效

### 华为 iBMC / 超聚变、浪潮、联想
- 华为：`support.huawei.com` 搜「iBMC Redfish 接口参考」
- 联想 XCC：Lenovo XClarity Controller REST API 文档（lenovopress）
- 通用原则：先 GET 集合（`/redfish/v1/Systems`）跟 `Members` 的 `@odata.id`，不要硬编码 ID

## 三、巡检常用 Redfish 路径速查

认证：`POST /redfish/v1/SessionService/Sessions` `{"UserName":"...","Password":"..."}`，响应头 `X-Auth-Token` + `Location`（会话 URI）；用完 `DELETE` 会话 URI，避免占满 BMC 会话表。或 Basic Auth（每请求带账号密码）。

| 目的 | 路径（GET） | 关键字段 |
| --- | --- | --- |
| 整机 | `/redfish/v1/Systems/{id}` | `Model`、`SerialNumber`/`SKU`、`BiosVersion`、`PowerState`、`Status.Health`、`ProcessorSummary`、`MemorySummary` |
| CPU | `/redfish/v1/Systems/{id}/Processors` | `Model`、`TotalCores`、`Status` |
| 内存 | `/redfish/v1/Systems/{id}/Memory` | `CapacityMiB`、`OperatingSpeedMhz`、`Status` |
| 存储控制器/盘 | `/redfish/v1/Systems/{id}/Storage`（H3C: `Storages`）→ `/Drives/{id}` | `Model`、`SerialNumber`、`CapacityBytes`、`PredictedMediaLifeLeftPercent`、`FailurePredicted`、`Status` |
| 逻辑卷 | `.../Storage/{id}/Volumes` | `CapacityBytes`、`RAIDType`、`Status` |
| 温度风扇 | `/redfish/v1/Chassis/{id}/Thermal` | `Temperatures[].ReadingCelsius`、`Fans[].Reading` |
| 电源功耗 | `/redfish/v1/Chassis/{id}/Power` | `PowerSupplies[].Status`、`PowerControl[].PowerConsumedWatts` |
| 网卡 | `/redfish/v1/Systems/{id}/EthernetInterfaces` 或 Chassis 下 `NetworkAdapters` | `MACAddress`、`SpeedMbps`、`LinkStatus` |
| 固件清单 | `/redfish/v1/UpdateService/FirmwareInventory` | `Name`、`Version`、`Updateable` |
| BMC 自身 | `/redfish/v1/Managers/{id}` | `FirmwareVersion`、`DateTime`、`Status` |
| 事件/SEL 日志 | `/redfish/v1/Managers/{id}/LogServices/{id}/Entries` | `Created`、`Severity`、`Message` |
| BIOS 设置 | `/redfish/v1/Systems/{id}/Bios` | `Attributes` |

查询参数（厂家支持程度不一，先试）：`?$select=Status,Model` 只取字段；`?$expand=.($levels=1)` 展开集合成员；`?$top`/`$skip` 分页。

curl 示例：
```bash
# 建会话
curl -sk -D - -X POST https://<BMC>/redfish/v1/SessionService/Sessions \
  -H 'Content-Type: application/json' \
  -d '{"UserName":"readonly","Password":"***"}'
# 带 token 查询
curl -sk https://<BMC>/redfish/v1/Systems/1 -H 'X-Auth-Token: <token>'
# 删会话
curl -sk -X DELETE https://<BMC><Location> -H 'X-Auth-Token: <token>'
```

## 四、存储阵列 REST API

### 日立 HDS VSP（G350 以后 / E 系列 / VSP 5000）
- 官方文档站：`docs.hitachivantara.com`，搜 Configuration Manager REST API
- 直连阵列：`https://<SVP或控制器IP>/ConfigurationManager/v1/objects/...`（443）
- 常用：`GET /v1/objects/storages`（拿 `storageDeviceId`）、`/storages/{id}/drives`、`/pools`、`/ports`、`/parity-groups`、`/ldevs`、`/host-groups`、`/alerts`；`detailInfoType=class` 取详情；drives 可加 `detailInfoType=usedEnduranceIndicator` 查 SSD 寿命
- 驱动器列表文档示例：https://docs.hitachivantara.com/r/en-us/mk-99cfm000/latest/parity-group-management/getting-a-list-of-drive-information?contentId=FR3XPBPX5Ia1btd5th2GkQ
- 认证：`POST /v1/objects/storages/{id}/sessions` 拿 token，或 Basic；建议只读账号 Storage Administrator (View Only)
- `storageDeviceId` 构成：型号固定值 + 6 位序列号共 12 位（G350/F350=882000，G370/G700/G900/F370/F700/F900=886000，E590/E790=934000，E990=936000）

### Dell PowerStore
- 开发者门户：https://developer.dell.com/apis/3898/versions/4.1.0/docs/Intro-files/01-Overview/01-The-PowerStore-REST-API.md
- 开发者指南 PDF：https://dl.dell.com/content/manual55475248-dell-powerstore-rest-api-developers-guide.pdf?language=en-us
- 阵列自带：Swagger UI `https://<管理IP>/swaggerui` ，OpenAPI `https://<管理IP>/api/rest/openapi.json`
- 常用：`GET /api/rest/appliance`、`/node`、`/alert`、`/volume`、`/host`、`/hardware`；`?select=id,name,size` 选字段；先 `GET /api/rest/login_session` 拿 `DELL-EMC-TOKEN`

### Dell Unity
- 阵列自带文档：`https://<Unisphere IP>/apidocs/index.html`（Reference）、`/apidocs/programmers-guide/index.html`（Programmer's Guide）
- 参考指南 PDF：https://dl.dell.com/content/manual39510293-dell-unity-unisphere-management-rest-api-reference-guide.pdf?language=en-us
- 基址 `https://<IP>/api` ，如 `GET /api/types/pool/instances`；必填头 `X-EMC-REST-CLIENT: true`；写操作另需 `EMC-CSRF-TOKEN`

### 华为 OceanStor / Dorado
- 官方：《OceanStor REST 接口参考》，在 `support.huawei.com` 按型号 + 软件版本下载（需登录）；管理员指南对接章节：https://support.huawei.com/enterprise/zh/doc/EDOC1100233726/765585c0
- 基址：`https://<管理IP>:8088/deviceManager/rest/{deviceId}/...` ；先 `POST .../sessions` 登录拿 `iBaseToken`，后续头带 `iBaseToken` + `Cookie`
- 常用：`/controller`、`/disk`、`/storagepool`、`/lun`、`/host`、`/alarm/currentalarm`
- 社区实现参考（状态码映射齐全）：https://linuxfabrik.github.io/lib/lib/huawei_dorado.html

### Dell SC / Compellent、FS8600
- 无 Redfish、无直连 REST：SC 走 DSM Data Collector 的 Dell Storage REST API 或 CompCU/SNMP；FS8600 走 FluidFS CLI(SSH)+SNMP。自定义指令优先 SSH/SNMP 模板。

## 五、写自定义指令的建议

1. Redfish 指令只写 GET 路径 + 字段路径，ID 用占位符由工具先查集合解析，不要写死 `System.Embedded.1`/`1`。
2. 每条指令标注适用厂家/固件下限；属性不存在时工具应记为「不支持」而非失败。
3. 存储 API 每家认证方式都不同（token 头名各异），指令模板里把登录步骤和业务 GET 分开定义。
4. 先在 Postman/curl 对真机验证返回 JSON，再录入指令集；保存一份脱敏样例响应附在指令说明里。
