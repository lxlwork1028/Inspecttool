# 机房设备巡检工具（InspectTool）安装与部署手册

> 适用版本：**v0.5.2** | 作者：`lxlwork1028` | 项目地址：[github.com/lxlwork1028/Inspecttool](https://github.com/lxlwork1028/Inspecttool) | © 2026 lxlwork1028. All Rights Reserved.

---

## 1. 环境要求与架构说明

| 项目 | 要求 |
| --- | --- |
| **操作系统** | Windows 10/11 / Server 2016+（64 位），或 Linux（推荐 Ubuntu 22.04 LTS x86_64） |
| **Python** | Python **3.12**（推荐），支持便携版 / `uv` / 官方安装包 |
| **网络** | 安装依赖时需联网或使用离线 wheels 包；**运行阶段 100% 离线**（零外链/零 CDN） |
| **默认端口** | `127.0.0.1:8999`（Windows）/ `0.0.0.0:8999`（Linux），支持在设置页或参数中修改 |
| **可选外部工具** | `ipmitool`（未安装时自动使用内置纯 Python `pyghmi` 执行 IPMI 巡检） |
| **运行模式** | **单实例设计**，请勿同时启动多个进程读写同一 `data/` 目录 |

---

## 2. Windows 部署（推荐方式）

### 方式一：绿色免安装便携包（最推荐 · 离线机房零安装）

内置独立 CPython 3.12 与全部依赖（`runtime\python\`），**无需安装 Python、无需配置环境变量、无需联网**：

1. 前往 [GitHub Releases](https://github.com/lxlwork1028/Inspecttool/releases) 下载对应版本的 **`InspectTool-v<VERSION>-windows-x64-portable.zip`**。
2. 完整解压到任意目录（例如 `D:\InspectTool`，建议路径不要过深）。
3. 双击根目录 **`start.bat`**，等待数秒后浏览器会自动打开 `http://127.0.0.1:8999`。
4. **后续升级**：停止旧服务 → 将新版本 zip 内文件解压覆盖原目录即可。便携包不包含 `data\`、`log\` 与 `.master.key`，客户资产、历史报告、账号和加密密钥都会完整保留。

*(如需自行重新打包，可在已装好依赖的环境中运行 `python windows\build_bundle.py`，产物位于 `dist\` 目录。)*

### 方式二：源码部署（一键自动配环境）

适合开发者或需要直接跟进 `main` 分支的场景：

1. **获取代码**
   ```powershell
   git clone https://github.com/lxlwork1028/Inspecttool.git D:\InspectTool
   cd D:\InspectTool
   ```
2. **双击 `start.bat`（或单独运行 `install.bat`）**
   - `start.bat` 启动优先级：`runtime\python\python.exe`（便携包）→ `.venv\Scripts\python.exe`（虚拟环境）→ 自动调用 `install.bat`。
   - `install.bat`（底层调用 `windows\install_env.ps1`）会自动检测本机 `uv` 或 Python 3.11+；若均未安装，则自动下载便携版 `uv`（至 `.tools\uv\`）与 Python 3.12（至 `.python312\`），创建 `.venv` 并安装 `requirements.txt`（官方源失败时自动切换清华镜像重试）。
3. 安装完成后自动拉起服务并打开浏览器访问 `http://127.0.0.1:8999`。

### 方式三：手动创建虚拟环境（离线/定制环境备用）

```powershell
# 官方 Python 3.12
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 或使用便携版 uv + 独立 Python 3.12（不污染系统环境）
$env:UV_PYTHON_INSTALL_DIR = "D:\devtools\python"
D:\devtools\uv\uv.exe python install 3.12
D:\devtools\uv\uv.exe venv .venv --python "D:\devtools\python\cpython-3.12-windows-x86_64-none\python.exe" --seed
D:\devtools\uv\uv.exe pip install --python .\.venv\Scripts\python.exe -r requirements.txt
```

完成后双击 `start.bat` 或运行 `.\.venv\Scripts\python.exe launcher.py`。

---

## 3. Linux 部署（x86_64）

### 方式一：绿色免安装便携包（最推荐 · 解压即用）

通过 GitHub Actions 自动构建的便携包内置独立 CPython 3.12（`runtime/python/`）、全部预装依赖（含 `bcrypt`、`cryptography`、`matplotlib` 等）及开源中文字体，**无需联网、无需 `apt`、无需 `pip`、无需 `gcc`**，也不影响系统自带 Python：

1. 前往 [GitHub Releases](https://github.com/lxlwork1028/Inspecttool/releases) 下载 **`InspectTool-v<VERSION>-linux-x86_64-portable.tar.gz`**。
2. 上传至服务器并解压到目标目录（如 `/opt/inspecttool`）：
   ```bash
   sudo mkdir -p /opt/inspecttool
   sudo chown "$USER:$USER" /opt/inspecttool
   tar -xzf InspectTool-v*-linux-x86_64-portable.tar.gz -C /opt/inspecttool --strip-components=1
   cd /opt/inspecttool
   ```
3. 直接启动（默认监听 `0.0.0.0:8999`）：
   ```bash
   bash start.sh --bg      # 后台常驻启动
   bash status.sh          # 查看进程与健康检查
   bash stop.sh            # 停止服务
   ```
4. （可选）配置 `systemd` 开机自启：
   ```bash
   bash install.sh --host 0.0.0.0 --port 8999   # 自动跳过依赖安装，仅校验并生成 service 文件
   sudo cp /opt/inspecttool/inspecttool.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now inspecttool
   ```
5. 防火墙放行（如启用 `ufw`）：`sudo ufw allow 8999/tcp`。
6. **后续升级**：停止旧服务 → 将新版本便携包解压覆盖原目录即可，原有 `data/`、`log/` 与 `.master.key` 均完整保留。

### 方式二：在线源码部署

```bash
sudo apt update && sudo apt install -y python3.12 python3.12-venv git ipmitool
# 可选：安装中文字体，避免 Word 报告图表中文乱码
sudo apt install -y fonts-noto-cjk

sudo mkdir -p /opt/inspecttool
sudo chown "$USER:$USER" /opt/inspecttool
git clone https://github.com/lxlwork1028/Inspecttool.git /opt/inspecttool
cd /opt/inspecttool

python3.12 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt

# 使用 linux/start.sh 后台运行
chmod +x linux/*.sh
bash linux/start.sh --bg --host 0.0.0.0 --port 8999
```

### 方式三：离线 wheel 安装包部署（备用）

如自行使用 `python linux/build_bundle.py` 打包了含 `runtime/python3-linux-x86_64.tar.gz` 与 `wheels/*.whl` 的离线安装盘：
1. 解压后执行 `bash install.sh --host 0.0.0.0 --port 8999`（如需安装随包 `ipmitool` `.deb` 可加 `--install-ipmitool`）。
2. 按提示执行 `bash start.sh --bg` 或启用 `systemd` 服务。

---

## 4. 首次登录与初始化

1. 浏览器访问 `http://127.0.0.1:8999`（或 `http://<服务器IP>:8999`）。
2. 首次启动会自动弹出 **初始化管理员** 界面，请为内置账号 `admin` 设置登录密码（至少 6 位）。
3. 登录后建议立即在 **「用户与权限」** 页签按需创建子账号（`operator` 巡检操作员 / `viewer` 只读访客），并为每个账号勾选允许访问的客户范围及操作权限（如仅巡检、不允许删除）。

---

## 5. 端口修改与环境变量

### 5.1 界面修改（推荐）
进入 **「系统与模版设置」** → 修改 **监听地址 (`listen_host`)** 与 **监听端口 (`listen_port`，默认 `8999`)** → 点击「保存所有设置」→ **重启服务**生效。

### 5.2 命令行与环境变量（优先级高于配置文件）

| 参数 / 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `--host` / `INSPECTTOOL_HOST` | 监听地址（本机用 `127.0.0.1`，服务器远程访问用 `0.0.0.0`） | `127.0.0.1`（Linux 脚本为 `0.0.0.0`） |
| `--port` / `INSPECTTOOL_PORT` | 监听端口 | `8999` |
| `--no-browser` / `INSPECTTOOL_NO_BROWSER=1` | 禁止启动后自动打开浏览器 | Windows 关闭 / Linux 开启 |
| `INSPECTTOOL_MASTER_KEY` | 设备密码与 AI API Key 的 Fernet 主密钥（强烈建议生产环境设置） | 未设时自动生成 `data/_system/.master.key` |

*(注：Windows 双击 `start.bat` 未显式传 `--port` 时，若 `8999` 被占用会自动顺延 `9000..9019` 并在控制台打印实际地址。)*

### 5.3 Linux systemd 注入主密钥示例
在 `/etc/systemd/system/inspecttool.service` 的 `[Service]` 段添加：
```ini
Environment=INSPECTTOOL_MASTER_KEY=<替换为你保存的强随机字符串或合法 Fernet 密钥>
```
执行 `sudo systemctl daemon-reload && sudo systemctl restart inspecttool` 生效。

---

## 6. 数据目录、备份与升级迁移

### 6.1 目录清单
- `data/_system/settings.json`：系统设置（端口、AI 配置、API Key 密文）
- `data/_system/users.json`：用户账号、角色与 `bcrypt` 密码哈希
- `data/_system/.master.key`：自动生成的本地 Fernet 主密钥（**如未设 `INSPECTTOOL_MASTER_KEY`，备份与迁移必带**）
- `data/inspect/tools/`：预设与自定义巡检指令集 JSON
- `data/<客户名称>/device_list.json`：客户设备清单（密码以 `enc:v1:` 加密保存）
- `data/<客户名称>/report/<日期>/`：生成的 Word (`.docx`)、Markdown (`.md`) 与分析 JSON 报告
- `log/<客户名称>/<日期>/<时间>/`：每次巡检的原始输出与 `manifest.json`
- `log/_app/inspecttool.log`：程序运行与错误排查日志（5 MB 自动轮转，保留 3 份）

> 以上 `data/`、`log/`、`.master.key`、`users.json`、`settings.json`、`*.bak` 均已列入 `.gitignore`，不会随 Git 同步或泄露。

### 6.2 旧版本升级（v0.2.x → v0.3.0）
1. **停止旧服务**并备份整个 `data/` 目录。
2. 更新代码并重新执行 `pip install -r requirements.txt`（v0.3.0 使用了 `bcrypt` 与 `cryptography`，通常随 `paramiko` 已安装）。
3. 重启服务：
   - 原有明文保存的设备密码与 AI API Key **会自动兼容读取**，并在下次保存时自动升级为 `enc:v1:` 密文。
   - 默认端口已改为 **`8999`**（如原脚本写死 `8080` 请同步调整）。
   - 首次打开界面需为内置 `admin` 设置登录密码。

---

## 7. 安装自检与测试

```powershell
# Windows
.\.venv\Scripts\python.exe -m pytest -v

# Linux
./.venv/bin/python -m pytest -v
```

健康检查接口：
```bash
curl http://127.0.0.1:8999/api/settings/health
# 预期返回: {"status":"ok","version":"0.3.0","author":"lxlwork1028"}
```

---

## 8. 常见问题排查

1. **双击 `start.bat` 启动失败或环境初始化失败**：
   - 便携包请确认已**完整解压**（勿直接在压缩包预览窗口中双击），检查 `runtime\python\python.exe` 是否存在。
   - 源码目录若自动下载 `uv` / Python 或依赖超时（常见于内网无外网环境），请改用 **方式一：Windows 绿色免安装便携包**，或检查本机代理设置。
2. **忘记 `admin` 登录密码**：停止服务 → 备份并删除 `data/_system/users.json` → 重启服务后重新访问页面初始化 `admin` 密码。
3. **迁移后设备密码显示为空 / 解密失败**：检查是否遗漏拷贝旧机器上的 `data/_system/.master.key`（或未设置相同的 `INSPECTTOOL_MASTER_KEY` 环境变量）。
4. **Linux 下 Word 图表中文变方框**：确认已安装中文字体（`fonts-noto-cjk` 或将 `.ttf`/`.otf` 字体放到 `templates/fonts/`）后重新生成报告。
5. **配置文件 JSON 损坏无法启动**：系统会自动将损坏文件隔离为 `*.corrupt.<时间戳>.bak` 并尝试从 `.bak` 恢复；详情查看 `log/_app/inspecttool.log`。
6. **端口访问不通**：检查是否将 `listen_host` 设为 `0.0.0.0`（默认 `127.0.0.1` 仅限本机访问），并核查防火墙是否放行对应端口。
