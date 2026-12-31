@echo off
title InspectTool (Debug Console)
cd /d "%~dp0"

if exist "runtime\python\python.exe" (
    "runtime\python\python.exe" "launcher.py" --console %*
    goto :done
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "launcher.py" --console %*
    goto :done
)

echo [ERROR] Python runtime not found. Run install.bat first or download the portable zip.
pause
exit /b 1

:done
echo.
pause
