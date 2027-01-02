# 更新日志 (CHANGELOG)

记录在反重力（Antigravity）中的持续迭代与版本变更。

## [0.5.2] - 2027-01-02
### 新增与优化
- **离线巡检工具私有源码与公开二进制分发解耦**：接入公开分发仓库 `lxlwork1028/inspect-tools-releases` 的 `latest.json` 清单（`GET /api/offline-tools/latest`，免 Token、6 秒超时离线安全回退）。
- **一键直下与版本自动检测**：「离线巡检工具」页新增「检查最新版本」与状态徽章，自动显示最新版号、文件大小、SHA256 前缀及「下载 Windows (.exe)」「下载 Linux」直链按钮。

## [0.5.1] - 2026-12-31
### 新增与优化
- **设备列表排序与健康状态筛选**：表头支持点击升序/降序/恢复默认排序（设备名称、BMC/带外 IP 数值序、类型、厂家/型号、序列号、通讯状态、健康状态严重度排序）；筛选栏新增「全部健康状态」下拉框。
- **首页图表联动筛选**：首页「当前客户设备健康分布」与「当前客户设备类型构成」图例及扇区均可点击，直达设备列表并筛选对应状态/类型。
- **Windows 系统托盘无黑窗启动**：`start.bat` 优先使用 `pythonw.exe` + `pystray` 系统托盘启动（右键支持打开界面、查看运行日志、停止并退出），同时保留 `start_debug.bat` 供排错；`requirements.txt` 仅在 Windows 平台引入 `pystray`。
- **网页内「退出服务」**：顶栏新增管理员专属「退出服务」按钮与 `POST /api/settings/shutdown` 接口，支持优雅停止服务与托盘图标。

## [0.5.0] - 2026-12-31
### 新增与优化
- **多页签硬件资产台账 Excel 导出**：重构导出结构为 `总览`（KPI 卡片、设备类型/来源/厂商/部件 PN·SN 分布统计及原生柱状图）+ `列表`（冻结表头、筛选、状态配色与超链接跳转）+ **每台设备独立详情页签**（已采集设备完整展开所有部件 PN / SN；未采集设备导出基本信息并附提示）。
- **全协议部件级 PN / SN 采集升级**：Redfish（CPU、内存自动跳过空槽、RAID 控制器、硬盘、网卡/网口、PCIe、电源、风扇、主板/机箱）、存储 REST API、IPMI 多段 FRU、SSH（含尽力而为 `dmidecode`）全面支持部件明细采集，并支持单设备总超时与取消信号实时中断。
- **采集资产信息拆分为在线采集 & 离线导入**：新增 `offline_asset_importer` 与上传/本地路径双接口，支持本平台资产 JSON、4 款单文件 Go 工具 `results.zip`/`.json`、H3C `.sds`/CF22000/PowerStore/TSR/onekeylog/交换机回显，按 IP → SN → 名称匹配并可选自动新增未匹配设备。
- **资产采集任务暂停 / 继续 / 停止**：支持线程安全暂停、恢复与停止（未执行设备计入 `skipped` 不计入失败），进度卡片提供状态徽章与操作按钮。
- **演示数据增强**：`载入演示数据` 内置 4 台已完成通讯验证（`online`）并预置 67 项部件 PN/SN 配置的演示设备，可直接体验多页签资产台账导出。

## [0.4.0] - 2026-12-31
### 新增与优化
- **MD 模块化排版工作台与 MD 优先流程**：支持 8 大模块显隐/排序与 4 套内置预设模版（及自定义模版），Word 改为按需输出；新增告警/处理建议「忽略/误报」与客户长期忽略规则。
- **单文件离线 Go 工具协同**：左侧新增「离线巡检工具」页（4 款 Go 工具原生 `devices.json` 导出 + `results.zip` 结果包回传导入，数据目录按 `srv_data`/`storage_data`/`sw_data`/`VMware_data` 隔离）。
- **客户维保生命周期与品牌定制**：支持维保起止日期、全量备份导出、输入 `admin` 密码确认删除、15 天合并上限与超 30 天自动归档；支持自定义工具名、副标题与位图 LOGO 上传。
- **Linux 绿色便携包自动化发布与文档重写**：补齐 `requirements*.txt` 中漏列的 `bcrypt` 与 `cryptography`，新增 GitHub Actions 自动构建 `InspectTool-v*-linux-x86_64-portable.tar.gz`，并将 `docs/HELP.md` 重写为面向操作步骤的使用手册。

## [0.3.0] - 2026-12-30
### 新增
- **交付版报告重做（对齐 `srv_inspect_tool` 规范）**：白底黑字克制运维版面 Word (`.docx`)，固定 7 章结构 + 落款，低饱和双图（图 2 隐藏 0 值标签），原生 `PAGE/NUMPAGES` 页码域，交付版仅显示日期并精简页尾注；新增 **Markdown 在线预览弹窗** 与 **导出 `.md`**，并在第 5 章支持渲染 **存储池 / RAID 组明细** 表格。
- **报告一键 AI 润色**：报告卡片新增「AI 润色」按钮及 `POST /api/reports/polish` 接口，仅润色总结与建议措辞并保持严重故障不可降级护栏，原地同步重写 `.json` / `.md` / `.docx`。
- **存储巡检 REST API 优先（对齐 `storage_inspect_plan.md`）**：存储设备默认协议优先级改为 `api -> ssh -> redfish`；新增只读安全存储 REST API 客户端（Dell Unity / PowerStore T / Dell SC DSM / HDS VSP PF-REST / 通用 Swordfish），硬拦截非白名单写/删请求、401/403 不重试防锁号、结束强制注销 Session，并新增 3 套存储 API 预设指令集。
- **多批次合并生成报告**：支持在巡检报告页多选批次合并为一份统一报告，按有效 IP / 非占位符序列号 / 设备 ID 跨批去重并以最新结果为准。
- **设备与资产增强**：新增「全选 / 反选 / 清空」辅助按钮组（置于筛选栏右侧）；新增单台（弹窗草稿态 / 列表行）与批量并发「验证通讯」功能并自动回填厂商、型号、序列号及 BMC/微码版本；全站删除操作统一接入自定义二次确认弹窗。
- **默认端口 8999 与可配置监听地址/端口**：支持在系统设置修改 `listen_host` / `listen_port`（启动器自动读取，端口被占用时可自动顺延），同步更新 `linux/start.sh`。
- **登录权限体系（RBAC）与加密存储**：内置 `admin` 首次启动强制设置密码；支持新增/编辑/禁用/重置密码/删除用户、角色预设（`admin` / `operator` / `viewer`）、按客户范围授权与细粒度操作权限。登录密码采用 `bcrypt` 单向加盐哈希，设备密码与 AI API Key 采用 `Fernet` 对称加密存储（优先读 `INSPECTTOOL_MASTER_KEY` 环境变量，回退本地 `.master.key`）。
- **内置帮助文档与版权信息**：新增 `docs/HELP.md` 及 Web UI「帮助文档」页签；侧边栏左下角、登录页与设置页展示版本 `v0.3.0`、作者 `lxlwork1028` 及版权声明。

### 修复与加固 (Muse 审查报告 L1-L18)
- **L1-L4（高）**：后台任务 `_run()` 包裹顶层 `try/except/finally` 防永久卡 `running`；为 `pyghmi` 连接与命令增加强制超时并统一指令级 `timeout`；`read_json` 捕获 JSON/编码损坏隔离留档并回退 `.bak`；Excel 导入、诊断包上传、Word 模版上传改用 `run_in_threadpool`。
- **L5-L15（中）**：任务字典容量淘汰与 `deepcopy`；日志文件名附带 `device_id` 防覆盖；客户删除/改名先暂存或移动目录并支持回滚；Excel 15 MB / 5000 行上限与逐行 IP/端口/类型校验告警；Word 模版 20 MB 与 ZIP/`word/document.xml` 校验；诊断包上传重名防覆盖；SSH 双流并发排空防死锁 + 2 MB 输出上限；Redfish/SSH/IPMI 连接失败释放客户端与会话；存在成功且失败指令时记 `partial`；单设备总超时截止时间；收紧 Pydantic 入参边界校验；反向 DNS 查询 1 秒超时。
- **L16-L18（低）**：接入 `log/_app/inspecttool.log` 轮转日志并脱敏 500 响应；启动器增加单实例锁提示；修复 IPv6 URL 方括号、`/Systems` 404 时探测 `/Managers` 与 `/Chassis` 避免掩盖 401/403、返回未匹配 `missing_device_ids`、`update_device` 字段白名单防覆盖 `id`/`created_at`。

## [0.2.9] - 2026-12-28
### 优化
- **手工巡检报告模版第五章拆分到单台设备小节**：按设备类型分组（`5.1 服务器`、`5.2 存储设备`、`5.3 交换机`...），组内**每台设备独立成节**（如 `5.1.1 NF8480M5-1（192.168.244.161）`）并附独立巡检项表格（全标「正常」+ 空白备注列），方便单台出现故障时单独修改。
- 表格设置标题与表头防分页孤立（`keep_with_next` / `tblHeader` / `cantSplit`），跨页打印排版更整齐。

## [0.2.8] - 2026-12-28
### 新增
- **「AI 巡检报告」页签新增「一键生成巡检报告手工模版」按钮**（`POST /api/customers/{customer_name}/reports/manual-template`）：
  - 复用自动生成 Word 报告模版的完整样式、封面、页眉页脚、KPI 卡片与分布图（无任何 AI 字样）。
  - 第一章总体结论与统计默认全部正常；**1.1 按设备类别分组列出客户全部设备并全部标为「健康」**。
  - 第二章（设备检查结论汇总）与第三章（异常与告警清单）表头保留、**各留 3 行空白**供手工填写。
  - 第五章按客户实际包含的设备类型（服务器 / 存储设备 / 交换机 / 虚拟化/超融合 / 其他设备）列出标准巡检项，**巡检结果全部默认「正常」**。

## [0.2.7] - 2026-12-28
### 新增
- **补齐 4 个页签的界面删除功能（无需再进文件夹手动删）**：
  - **巡检指令集**：预设与自定义指令集卡片均支持直接点击「删除」（删除预设可随时通过「恢复默认预设」找回）。
  - **原始日志归集**：新增 `POST /api/logs/delete`，支持「删除选中」「删除本批」及单文件「删」，自动清理空的日期目录。
  - **诊断日志与导入**：导入结果卡片新增「删除本批」，并在「离线导入 / 带外抓取 / 交换机 Support」子页签底部展示对应历史批次表，每条均支持直接「删除」。
  - **AI 巡检报告**：新增 `POST /api/reports/delete`，每张报告卡片新增「删除报告」，一键同步清理关联的 `.docx` / `.md` / `.json` 文件及空日期目录。

## [0.2.6] - 2026-12-28
### 新增
- **Ubuntu 22.04 (x86_64) 完整离线部署包（`linux/`）**：
  - `launcher.py` 支持 `--host`、`--port`、`--no-browser` 及环境变量，便于 Linux 服务器常驻运行与远程访问。
  - `report_generator.py` 自动加载 `templates/fonts/` 下的随包中文字体，并增加 `Noto Sans CJK SC` / `WenQuanYi Zen Hei` 等 Linux 字体回退，避免无桌面 Ubuntu 生成图表中文乱码。
  - 提供 `install.sh`、`start.sh`、`stop.sh`、`status.sh`、`inspecttool.service.tpl` 及 `README_Ubuntu部署说明.txt`，配合内置独立 Python 3.12 与离线 wheels 实现零外网一键部署。

## [0.2.5] - 2026-12-28
### 新增与优化
- **「设备巡检」页新增「离线巡检」按钮（位于「开始巡检」左侧）**：
  - 弹窗支持选择目标跳板机平台：**Linux（`.tar.gz`）** 或 **Windows（`.zip`）**，按需勾选是否内嵌单平台离线 Python 3.12 + `pyghmi`/`paramiko` 组件（不勾选为轻量纯脚本包）。
  - 仅针对当前勾选的设备导出精简明文 `devices.json`（只含 IP、协议、用户名密码与匹配指令集 ID）及对应 `tools/*.json`。
- **新增零 Python 纯命令行 `curl` 离线巡检脚本**：
  - Linux 包内置 `inspect_curl.sh`（纯 POSIX `sh` + `curl`，无需 Python / `jq`，支持 Basic 与 `SessionService` 认证、`Storage`→`Storages` 兼容、`LogServices/*/Entries` 通配枚举及密码脱敏；检测到 `ipmitool`/`sshpass` 时自动执行 IPMI/SSH）。
  - Windows 包内置 `inspect_curl.ps1` 与双击入口 `inspect_curl.bat`（优先调用系统 `curl.exe`，自动回退 `Invoke-RestMethod`；兼容 PowerShell 5.1 TLS 1.2 与自签证书）。
  - 回传的 `.tar.gz`/`.zip` 日志包（含纯 Shell 脚本产出的 `raw/<slug>/` 结构）均已支持直接导入「诊断日志与导入」并生成 Word 报告。
- 离线运行时改为**按平台打包**（仅 Windows 或仅 Linux），单平台带运行时包体积大幅缩小。

## [0.2.4] - 2026-12-28
### 优化与调整
- **移除必填「业务/管理IP\*」列，改为统一选填「BMC/带外IP」**：
  - 新版 Excel 导入模版 `templates/device_import_template.xlsx` 已移除「业务/管理IP\*」，仅保留 `BMC/带外IP` 作为主地址列（允许留空导入，后续在「设备与资产」界面补填）。
  - 导入解析与存储全面支持空 IP 设备入库（按 `BMC/带外IP` 或 `设备名称+类型` 去重更新，不再跳过未填 IP 的设备）；巡检与资产采集遇到未填 IP 的设备时自动友好跳过。
  - 协议目标地址解析 `target_mgmt_ip` 统一支持 `bmc_ip` / `ip` 双向回退，旧版包含「业务/管理IP\*」的 Excel 清单仍完全兼容。
  - 更新前端「设备与资产」「设备巡检」表格及「添加/编辑设备」弹窗字段。

## [0.2.3] - 2026-12-28
### 新增与优化
- **离线巡检包内置 IPMI/SSH 组件**：
  - 在 `portable/runtime/` 内嵌官方 `pyghmi` + `paramiko` 预打包依赖（`pylibs_linux.tar.gz` / `pylibs_win.zip`），Linux x86_64 与 Windows x64 免联网、免 root 开箱支持 IPMI 与 SSH 巡检；同时附带 Rocky/RHEL 8 官方 `ipmitool-1.8.18-19.el8.x86_64.rpm`。
  - `run_linux.sh` 在检测到 `pylibs_linux.tar.gz` 时优先使用内嵌 Python 3.12 确保二进制 ABI 匹配；`portable_inspector.py` 自动解压 `.pylibs` 并检测内嵌 `ipmitool` 与 `pyghmi`。
  - 主程序 `ipmi_client.py` 同步支持检索 `portable/runtime/ipmitool/` 下的可执行文件。
- **Redfish 路径自动发现与指令库扩充**：
  - `RedfishClient` 与离线 `StdlibRedfishClient` 新增 `_smart_get`（自动兼容 `/Storage` → 浪潮 `/Storages`）与 `_wildcard_get`（支持 `LogServices/*/Entries`、`Storage/*/Drives` 等通配符枚举），404/405/501 标记为 `unsupported=True`。
  - 新增 `GET /api/tools/redfish-catalog` 与 **38 项分类可选 Redfish 指令库**，指令集编辑器新增「+ 从 Redfish 指令库勾选」弹窗。
  - 更新 `server_generic_redfish` 与 `server_inspur_bmc` 预设日志 URI 为通配符 `LogServices/*/Entries`。
- **简化巡检执行成功判定与报告去噪**：
  - 主程序与离线巡检器统一：高优先级协议采集到数据后不再冗余回退低优先级协议；只要采集到任意数据即判定「成功」，告警与健康度留到报告阶段分析。
  - 报告规则分析自动忽略 `Margin` 温度传感器及 `UpperThreshold<=0` 误报，超过 90 天的历史 Redfish SEL `Critical` 事件降级为 `warning`（历史记录）。
- **智能兼容 Excel 设备清单导入**：
  - 主程序与离线执行器均自动处理「业务/管理IP 为空但填了 BMC/带外IP」、杂乱 IP 文本（如 `10.0.0.2/3`、`telnet`）、交换机/存储仅填 Redfish/IPMI 凭据自动复制给 SSH，并返回清晰告警提示。

## [0.2.2] - 2026-12-28
### 新增
- **新增 3 套交换机预设指令集（总计 25 套）**：
  - `switch_dell_os9_os10`：Dell 网络交换机 OS9 / OS10（S4048 / S4148 / S4810 / S5200 等）。
  - `switch_dell_n_series`：Dell N 系列网络交换机 OS6（N1548 / N2000 / N3000 / N4000 等）。
  - `switch_brocade_fos`：Brocade / Dell Connectrix / 浪潮 FS 光纤交换机 Fabric OS（B6510 / FS6600 等）。
- **增强 `switch_huawei_vrp`（华为 VRP 交换机巡检，扩充至 18 条指令）**：补充 `display esn`、`display patch-information`、`display health`、`display transceiver`、`display stp brief`、`display stack`、`display trapbuffer size 40`。
- 新增厂家选项 `Brocade`（同步更新 Excel 导入模版、扫描识别、前端筛选），并更新中车四方清单与离线巡检包内的交换机默认指令集映射。

## [0.2.1] - 2026-12-27
### 新增
- **单客户离线巡检包（Linux / Windows 通用）**：
  - 新增零第三方依赖执行器 `portable/portable_inspector.py`（纯 Python 3 标准库实现 XLSX 读取、Redfish HTTPS 认证与采集、Linux OpenSSH+`pty` 交互式 SSH 及 `ipmitool` 调用；若安装 `paramiko` 则优先使用 Paramiko）。
  - 新增打包服务 `app/services/portable_packager.py` 与接口 `POST /api/diag/export-portable-kit`，支持导出 `.tar.gz` / `.zip`（含 `device_list.xlsx`、全部 22 套 `tools/*.json`、`run_linux.sh`、`run_windows.bat`、`config.json` 与使用说明）。
  - 回传日志自动脱敏密码且不含 `device_list.xlsx`，打包为 `output/<客户>_巡检日志_<时间戳>.tar.gz`。
  - 扩展 `bundle_analyzer.py` 与前端「诊断日志与导入」页：新增「离线巡检包导出 (Linux/Win)」页签，回传 `.tar.gz`/`.zip` 可直接导入并保留原始结构化结果，一键生成 Word 报告。
- **默认协议优先级与启动修复**：
  - 全链路统一协议优先级：服务器优先 `redfish`（IPMI 兜底），存储优先 `ssh`（Redfish 兜底），光/网络交换机统一 `ssh`。
  - 修复 `start.bat` 在中文 Windows 10 下的 LF+UTF-8 编码报错，改为纯 ASCII CRLF 并新增 `launcher.py`。

## [0.2.0] - 2026-12-25
### 新增
- **诊断日志与导入模块（「诊断日志与导入」视图 + `/api/diag/*`）**：
  - **离线诊断包解析器 (`app/services/bundle_analyzer.py`)**：
    - 支持 **H3C UniServer HDM `.sds`**（实测为未加密标准 TAR，优先按 TAR 解析并兼容 `./` 前缀与 `GB18030` 编码；解析主板型号、固件版本、电源状态/功耗、传感器读数与异常、PMC/LSI RAID 控制器与逻辑盘、SMART 温度/坏块及 `user/test.csv` 去重 SEL 事件，跳过 `dump/*.dup`）。
    - 支持 **H3C CF22000（Primera/3PAR OEM）** `3par_collect_*.zip` 及原始 XML（解析 `showsys`、`showversion`、`showalert`、`checkhealth -detail -svc *`、`showpd -c`、`showcage -power`、`shownodeenv`）。
    - 支持 **Dell PowerStore `*_service-data.tgz`**（流式定向读取 `node_a`/`node_b` 的 `svc_diag_list_--info/--basic/--show_drives/--battery`、`svc_coredump_check.json`、`cyc_get_free_space.sh.txt` 与 `alert.json` / `hardware.json` / `system_health_check_table.json`，避免 455 MB 大包全量解压）。
    - 支持 **H3C CAS v7.0** `ini_alarm_*.json` 与 `asset_*.json`（独立或合并 JSON，批量导入自动按时间戳配对合并，跳过庞大趋势数组，排除 iSCSI/FC 原始块设备容量误报，并去重共享存储池）。
    - 支持交换机 Support / VMware / VxRail / OceanStor 等通用诊断包与文本日志扫描，对加密/私有二进制文件如实归档提示不编造结果。
    - 同时支持浏览器拖拽多选上传（≤ 250 MB）与**本地路径秒级导入**（大包免重复复制）。
  - **带外与交换机日志抓取 (`app/services/diag_collect.py`)**：
    - 服务器带外：Redfish HTTPS / TaskService 自动发现与触发诊断导出（支持自定义 OEM Action URI），下载后自动解析；若设备未暴露标准导出地址，则同步采集明文硬件与告警快照兜底。
    - 交换机 Support：Paramiko SSH 交互式采集（H3C Comware `display diagnostic-information` + 内置 SFTP 拉取 + 可选 `logfile`/`diagnostic-logfile save`；华为 VRP；Cisco/锐捷 `show tech-support` 流式捕获）。
- **新增虚拟化/超融合设备类型与 5 套预设指令集（总计 22 套）**：
  - 新增设备类型 `virtualization`（「虚拟化/超融合」）及厂商选项 `VMware`、`VxRail`（同步更新 Excel 导入模版下拉列表、仪表盘图表与巡检快捷筛选）。
  - 新增预设：`storage_h3c_cf22000`、`virt_h3c_cas_ssh`、`virt_vmware_esxi_ssh`、`virt_vmware_vcenter`、`virt_dell_vxrail`。
- **格式参考文档**：新增 `docs/log_formats.md` 记录脱敏字段结构规范。

### 修复与优化
- 修复 `report_generator.py` 中单设备处置建议多句拼接时出现 `。；` 的标点问题。
- 扩展 `analyzer.py` 直接消费诊断包解析器产出的结构化 `parsed_findings` / `parsed_metrics`，消除表格文本正则误报，并新增 `virtualization` 分类处置建议。

## [0.1.1] - 2026-12-25
### 优化
- **Word 巡检报告模版与文案去 AI 化**：
  - 在第一章「一、巡检概况与设备列表」中新增 `1.1 本次巡检设备列表`（包含序号、设备名称、管理 IP、类型、型号、序列号、是否健康）。
  - 移除封面中的「分析引擎」「报告生成时间」及正文/页脚/Markdown 中的「自动化」「AI 综合诊断」「Redfish 状态」等技术与 AI 痕迹，改为人工正式运维报告口吻。
  - 图表与表格去除数据来源小字注释，优化第二章列结构与第一章互补，并更新 AI 提示词要求以驻场运维工程师口吻输出。

## [0.1.0] - 2026-12-25
### 新增
- **基础架构**：基于 Python FastAPI + 零外网依赖中文 Web SPA，内置 Windows 一键启动脚本 `start.bat`。
- **设备与资产管理**：
  - 支持按客户分类管理，设备数据持久化于 `data/<客户名称>/device_list.json`。
  - 支持 CIDR / IP 范围并发网段扫描（TCP 端口探测 + UDP 623 IPMI RMCP Ping + Redfish 识别 + SSH Banner），勾选后批量入库。
  - 提供专业中文 Excel 导入模版（含下拉验证与填写说明），支持 Excel 批量导入及设备清单导出（Excel / JSON）。
  - 支持通过 Redfish / IPMI（外部 `ipmitool` 或内置纯 Python `pyghmi` 双后端）/ SSH 批量采集基础资产信息（序列号、型号、CPU、内存、硬盘、BIOS/BMC 版本等），支持按客户导出资产台账 Excel / JSON。
- **设备巡检引擎**：
  - 支持 Redfish、IPMI、SSH（含交换机/存储交互式 Shell 与自动翻页/关闭分页）执行巡检指令。
  - 内置 17 套厂商与设备类型预设指令集（通用标准、Dell iDRAC、HPE iLO、华为/超聚变 iBMC、浪潮 BMC、H3C HDM、联想 XClarity、华为 OceanStor、Dell EMC、浪潮 AS、H3C 存储、H3C Comware、华为 VRP、Cisco IOS/NX-OS、锐捷 RGOS），存放于 `data/inspect/tools/`。
  - 支持 Web 界面新建、编辑、克隆自定义指令集与恢复默认预设。
  - 原始巡检结果按 `log/<客户名称>/<日期>/<时间>/` 归集，支持在线预览、单批或跨批勾选打包导出 ZIP。
- **AI 分析与 Word 报告**：
  - 本地确定性健康诊断规则引擎 + 可配置 OpenAI 兼容大模型 API（DeepSeek / 通义千问 / 智谱 / Ollama / OpenAI 等），自动回退防中断。
  - 自动生成并支持自定义上传替换 `templates/inspection_report_template.docx`，输出含封面、KPI 概览、统计图表、设备健康汇总表、异常清单、整改建议与单设备明细的 Word 报告、Markdown 摘要及分析 JSON 至 `data/<客户名称>/report/<日期>/`。
- **体验与安全**：
  - 界面支持浅色/深色主题切换，零 CDN 依赖，适配离线机房环境。
  - 列表与设置页自动掩码密码与 API Key，原始日志默认开启密码脱敏。
  - 内置「演示客户与模拟巡检日志」一键生成，方便快速验证全流程。
