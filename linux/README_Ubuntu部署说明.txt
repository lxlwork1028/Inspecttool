InspectTool Ubuntu 22.04.2 LTS (x86_64) 离线部署说明
================================================================

本离线包为完整自包含部署包，无需外网、无需 apt、无需 gcc，也不会修改系统自带 Python 3.10。
内含：
  - InspectTool 全部程序源码、预设巡检指令集（25 套）与 Excel/Word 模版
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
   （默认监听 0.0.0.0:8080；如需改端口可加：bash install.sh --port 9000）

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
     sudo ufw allow 8080/tcp

6. 浏览器访问：
     http://<Ubuntu服务器IP>:8080

二、迁移 Windows 已有客户数据（可选）
如需把 Windows 电脑上的客户清单（例如「中车四方所」）迁到 Linux：
  - 将 Windows 上 D:\Inspecttool\data\_system\customers.json 拷到 /opt/inspecttool/data/_system/
  - 将 Windows 上 D:\Inspecttool\data\中车四方所\ 整个目录拷到 /opt/inspecttool/data/
  - 如需保留历史日志，再拷贝 D:\Inspecttool\log\中车四方所\ 到 /opt/inspecttool/log/
  - （不建议直接覆盖 settings.json 中的 ipmitool_path，Linux 上留空自动识别即可。）

三、安全提示
  - 当前 Web 界面没有登录密码校验，请务必仅在内网/管理网段或受控跳板机环境部署使用。
