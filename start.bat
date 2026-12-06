@echo off
title Agent-Tasker - Local Multi-Agent Assistant (Windows 10 & Windows 11)
where pwsh >nul 2>nul
if %errorlevel%==0 (
    pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
) else (
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
)
if %errorlevel% neq 0 (
    echo.
    echo [Agent-Tasker] Startup encountered an error. Review messages above.
    pause
)
