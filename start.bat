@echo off
title InspectTool
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Python virtualenv not found: .venv\Scripts\python.exe
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "launcher.py"
if errorlevel 1 (
    echo.
    echo [ERROR] InspectTool failed to start. See message above.
    pause
)
