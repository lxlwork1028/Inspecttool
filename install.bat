@echo off
title InspectTool Environment Setup
cd /d "%~dp0"

if exist "runtime\python\python.exe" (
    echo [INFO] Bundled portable runtime detected. No installation needed - run start.bat directly.
    pause
    exit /b 0
)

if not exist "windows\install_env.ps1" (
    echo [ERROR] Missing windows\install_env.ps1
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\install_env.ps1"
if errorlevel 1 (
    echo.
    echo [ERROR] Setup failed. See message above.
    pause
    exit /b 1
)
echo.
echo [OK] Setup complete. You can now double-click start.bat to launch InspectTool.
exit /b 0
