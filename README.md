# 机房设备巡检工具 (InspectTool)

面向机房服务器、存储设备与交换机的本地化自动化巡检工具，支持 **Windows 离线机房环境** 运行（前端零外部 CDN 依赖），采用 **Python FastAPI + 简洁中文 Web 界面**，方便在反重力（Antigravity）中持续迭代功能与调整交互。

## 目录结构

```text
d:\Inspecttool\
├── app\
│   ├── main.py                 # FastAPI 入口与静态页面托管
│   ├── config.py               # 目录路径常量与路径安全校验
│   ├── models.py               # 数据模型定义
│   ├── api\                    # REST API 路由（客户/设备/扫描/指令集/巡检/日志/报告/设置）
│   ├── services\               # 核心业务（扫描、资产采集、Excel、指令集、巡检、AI分析、Word报告）
│   │   └── protocols\          # Redfish / IPMI(ipmitool+pyghmi) / SSH 协议适配
│   └── static\                 # 离线中文 Web 前端 (index.html / styles.css / app.js)
├── data\
│   ├── _system\                # 客户索引与系统设置（settings.json 不纳入版本控制）
│   ├── inspect\tools\          # 预设与自定义巡检指令集 (JSON)
│   └── <客户名称>\
│       ├── device_list.json    # 客户设备与资产数据
│       └── report\<日期>\      # 生成的 Word (.docx) 报告、Markdown 摘要、分析 JSON
├── log\
│   └── <客户名称>\<日期>\<时间>\  # 每次巡检的原始结果 (.txt / .json) 与 manifest.json
├── templates\
│   ├── device_import_template.xlsx
│   └── inspection_report_template.docx
├── docs\log_formats.md         # 各类离线诊断包与日志格式脱敏规范
├── tests\test_core.py          # 核心自动化测试
├── windows\                    # Windows 一键环境初始化与绿色便携包构建脚本
├── start.bat                   # 智能一键启动（便携 runtime → .venv → 自动调用 install.bat）
├── install.bat                 # Windows 源码环境一键初始化入口
├── VERSION                     # 当前版本号
└── CHANGELOG.md                # 持续迭代记录
```

## 快速启动

- **Windows 零安装绿色版（推荐）**：前往 [GitHub Releases](https://github.com/lxlwork1028/Inspecttool/releases) 下载 `InspectTool-v0.3.0-windows-x64-portable.zip` → 解压 → 双击 [start.bat](start.bat)。
- **Windows 源码一键启动**：克隆仓库后直接双击 [start.bat](start.bat)（首次缺失环境时会自动调用 [install.bat](install.bat) 初始化 `.venv` 并安装依赖，官方源失败自动切换清华镜像）。
- **命令行启动**：
  ```powershell
  .\.venv\Scripts\python.exe launcher.py
  ```
- 浏览器访问 `http://127.0.0.1:8999`（首次登录需为内置管理员 `admin` 设置密码）。
- 首次体验可在「总览仪表盘」点击 **生成演示客户与模拟日志**，即可完整测试设备查看、日志预览、ZIP 打包与 Word/Markdown 报告生成。

## 关键说明

- **IPMI 双后端**：本机未安装外部 `ipmitool.exe` 时自动使用内置纯 Python `pyghmi` 执行 IPMI 2.0 RMCP+ 指令；若已安装或指定了 `ipmitool.exe` 路径（可在「系统与模版设置」配置），将优先调用外部 `ipmitool`。
- **AI 分析配置**：在「系统与模版设置」中可一键填入 DeepSeek / 通义千问 / 智谱 / 本地 Ollama / OpenAI 的 API Base URL 与模型名，填写 API Key 并测试连接。未启用或调用失败时，自动使用内置健康规则引擎生成报告。
- **自定义 Word 报告模版**：可在「系统与模版设置」下载默认模版修改排版样式，再上传替换。保留 `{{report_title}}`、`{{customer_name}}`、`{{inspection_date}}`、`{{executive_summary}}` 等占位符及 `{{TABLE_DEVICE_LIST}}`、`{{CHARTS_OVERVIEW}}`、`{{TABLE_DEVICE_SUMMARY}}`、`{{TABLE_ANOMALIES}}`、`{{SECTION_RECOMMENDATIONS}}`、`{{SECTION_DEVICE_DETAILS}}` 区块标记即可自动填充。
- **自定义巡检指令集**：可在 Web 页面「巡检指令集」克隆/编辑，或直接修改 `data/inspect/tools/*.json`。

## 作者与版权

- 版本：`v0.3.0`（详见 [CHANGELOG.md](CHANGELOG.md)、安装手册 [docs/INSTALL.md](docs/INSTALL.md) 与内置帮助 [docs/HELP.md](docs/HELP.md)）
- 作者：`lxlwork1028`
- 版权：`© 2026 lxlwork1028. All Rights Reserved.`（仅供授权运维巡检使用）
- 说明：本工具为单实例设计，请勿同时启动多个实例读写同一 `data/` 目录。

## 在反重力中持续迭代

后续需要新增厂家指令、调整巡检报告格式、优化解析规则或修复 Bug 时，直接描述需求即可；建议每次改动后运行测试确认：

```powershell
d:\Inspecttool\.venv\Scripts\python.exe -m pytest -v
```
