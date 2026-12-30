InspectTool Ubuntu 22.04.2 LTS (x86_64) 离线部署说明
================================================================

本离线包为完整自包含部署包，无需外网、无需 apt、无需 gcc，也不会修改系统自带 Python 3.10。
内含：
  - InspectTool 全部程序源码、预设巡检指令集与 Excel/Word 模版
  - runtime/python3-linux-x86_64.tar.gz   独立免编译 Python 3.12 运行环境
  - wheels/*.whl                          全部 Python 依赖离线包（manylinux x86_64）
  - fonts/                                开源中文字体（保障 Linux 下 Word 图表中文不乱码）
  - debs/                                 （如有）可选 Ubuntu 22.04 原生 ipmitool .deb
  - install.sh / start.sh / stop.sh / status.sh / inspecttool.service.tpl

注意：出于安全考虑，离线安装包默认不包含客户业务数据（data/<客户名称>/）和历史日志（log/）。

一、部署步骤（全程离线）
1. 将 inspecttool-ubuntu2204-offline-*.tar.gz 上传到 Ubuntu 22.04 服务器，例如 /opt/：
     sudo mkdir -p /opt/inspecttool
     sudo chown $USER:$USER /opt/inspecttool
     tar -xzf inspecttool-ubuntu2204-offline-*.tar.gz -C /opt/inspecttool --strip-components=1
     cd /opt/inspecttool

2. 执行一键离线安装：
     bash install.sh
   （默认监听 0.0.0.0:8999；如需改端口可加：bash install.sh --port 9000）

3. 启动服务：
   - 后台常驻启动：
       bash start.sh --bg
   - 查看状态 / 停止服务：
       bash status.sh
       bash stop.sh
   - 或前台运行调试：
       bash start.sh

4. 配置开机自启（可选，systemd）：
     sudo cp /opt/inspecttool/inspecttool.service /etc/systemd/system/
     sudo systemctl daemon-reload
     sudo systemctl enable --now inspecttool
     sudo systemctl status inspecttool

5. 防火墙放行（如启用了 ufw）：
     sudo ufw allow 8999/tcp

6. 浏览器访问：
     http://<Ubuntu服务器IP>:8999
   首次访问需为内置管理员账号 admin 设置登录密码（至少 6 位）。

二、加密主密钥与数据迁移
- 生产 Linux 部署建议在 systemd 服务中通过环境变量注入主密钥：
    Environment=INSPECTTOOL_MASTER_KEY=<你的强随机密钥>
  若未设置环境变量，系统会自动生成 data/_system/.master.key，迁移设备密码时需一并迁移该文件。
- 迁移 Windows 已有客户数据：
  - 将 Windows 上 data\_system\customers.json 拷到 /opt/inspecttool/data/_system/
  - 将 Windows 上 data\<客户名称>\ 整个目录拷到 /opt/inspecttool/data/
  - 如需保留历史日志，再拷贝 log\<客户名称>\ 到 /opt/inspecttool/log/
  - 不建议直接覆盖 settings.json 中的 ipmitool_path，Linux 上留空自动识别即可。

三、安全提示
  - v0.3.0 起已内置登录与 RBAC 权限体系（bcrypt 哈希 + Fernet 加密），仍建议仅在内网/管理网段或受控跳板机环境使用，并定期备份 data/_system/ 与客户数据目录。
  - 详见完整安装手册：docs/INSTALL.md
