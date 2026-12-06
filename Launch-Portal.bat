@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -AppWindow -NoReload
if errorlevel 1 (
    echo.
    echo Portal exited with an error. Press any key to close...
    pause >nul
    exit /b 1
)
