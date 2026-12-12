@echo off
setlocal
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
title Agent-Tasker - Local Multi-Agent Assistant (Windows 10 & Windows 11)
where pwsh >nul 2>nul
if %errorlevel%==0 (
    pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
) else (
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
)
set EXIT_CODE=%errorlevel%
if %EXIT_CODE% neq 0 (
    echo.
    echo [Agent-Tasker] Startup encountered an error. Review messages above.
    pause
)
exit /b %EXIT_CODE%
