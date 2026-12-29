[Unit]
Description=InspectTool Data Center Inspection Web Platform
After=network.target

[Service]
Type=simple
User=__RUN_USER__
WorkingDirectory=__INSTALL_DIR__
ExecStart=__INSTALL_DIR__/.venv/bin/python __INSTALL_DIR__/launcher.py --host __HOST__ --port __PORT__ --no-browser
Restart=on-failure
RestartSec=5
Environment=INSPECTTOOL_NO_BROWSER=1

[Install]
WantedBy=multi-user.target
