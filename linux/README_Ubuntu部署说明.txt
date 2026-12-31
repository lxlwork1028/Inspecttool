InspectTool Linux (x86_64) 部署说明
================================================================

本平台提供两种 Linux 部署方式：

一、绿色免安装便携包（最推荐 · 解压即用）
包名：InspectTool-v<VERSION>-linux-x86_64-portable.tar.gz
内含独立 Python 3.12（runtime/python/）、全部预装依赖（含 bcrypt / cryptography / matplotlib）与中文字体，
无需联网、无需 apt、无需 pip、无需 gcc，也不干扰系统 Python。

部署步骤：
1. 上传压缩包并解压到目标目录（例如 /opt/inspecttool）：
     sudo mkdir -p /opt/inspecttool
     sudo chown $USER:$USER /opt/inspecttool
     tar -xzf InspectTool-v*-linux-x86_64-portable.tar.gz -C /opt/inspecttool --strip-components=1
     cd /opt/inspecttool

2. 直接启动服务（默认监听 0.0.0.0:8999）：
     bash start.sh --bg      # 后台常驻启动
     bash status.sh          # 查看进程与健康检查
     bash stop.sh            # 停止服务
     bash start.sh           # 前台调试运行
   如需自定义端口或监听地址：
     bash start.sh --bg --host 0.0.0.0 --port 9000

3. （可选）生成 systemd 开机自启服务文件：
     bash install.sh --host 0.0.0.0 --port 8999
     sudo cp /opt/inspecttool/inspecttool.service /etc/systemd/system/
     sudo systemctl daemon-reload
     sudo systemctl enable --now inspecttool

二、离线 wheel 安装包部署（如有）
如使用含 runtime/python3-linux-x86_64.tar.gz 与 wheels/*.whl 的离线安装包：
1. 解压后执行 bash install.sh --host 0.0.0.0 --port 8999（可附加 --install-ipmitool 安装随包 debs）。
2. 按提示使用 bash start.sh --bg 或 systemd 启动服务。

三、防火墙与首次访问
- 若启用 ufw 防火墙，请放行端口：sudo ufw allow 8999/tcp
- 浏览器访问：http://<Linux服务器IP>:8999
- 首次访问需为内置管理员账号 admin 设置登录密码（至少 6 位）。

四、加密主密钥与数据迁移
- 便携包默认不包含 data/ 与 log/ 业务数据，覆盖解压即可无损升级。
- 生产 Linux 部署建议在 systemd 服务中通过环境变量注入主密钥：
    Environment=INSPECTTOOL_MASTER_KEY=<你的强随机密钥>
  若未设置环境变量，系统会自动生成 data/_system/.master.key，迁移设备密码时需一并迁移该文件。
- 详细说明请查看 docs/INSTALL.md（安装部署）与 docs/HELP.md（功能使用）。
