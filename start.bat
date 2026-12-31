@echo off
cd /d "%~dp0"

REM Priority 1: Green portable Python runtime (tray mode, no black console window)
if exist "runtime\python\pythonw.exe" (
    start "" "runtime\python\pythonw.exe" "launcher.py" --tray %*
    exit /b 0
)
if exist "runtime\python\python.exe" (
    "runtime\python\python.exe" "launcher.py" %*
    goto :done
)

REM Priority 2: Local virtual environment (tray mode, no black console window)
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "launcher.py" --tray %*
    exit /b 0
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "launcher.py" %*
    goto :done
)

REM Priority 3: First-time auto setup for source checkouts (shows console progress)
if exist "install.bat" (
    echo [INFO] Python runtime not found. Starting first-time environment setup...
    call "install.bat"
    if errorlevel 1 (
        echo.
        echo [ERROR] Environment setup failed. See message above.
        pause
        exit /b 1
    )
    if exist ".venv\Scripts\pythonw.exe" (
        start "" ".venv\Scripts\pythonw.exe" "launcher.py" --tray %*
        exit /b 0
    )
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" "launcher.py" %*
        goto :done
    )
)

echo [ERROR] Neither runtime\python\pythonw.exe nor .venv\Scripts\pythonw.exe was found.
echo [HINT]  Download the Windows portable zip from GitHub Releases, or run install.bat first.
pause
exit /b 1

:done
if errorlevel 1 (
    echo.
    echo [ERROR] InspectTool failed to start. See message above.
    pause
    exit /b 1
)
