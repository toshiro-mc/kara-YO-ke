@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /i "%~1"=="--setup" (
    "%PS%" -NoProfile -ExecutionPolicy RemoteSigned -File ".\setup.ps1" -NoGui
    if errorlevel 1 exit /b 1
    exit /b 0
)
"%PS%" -NoProfile -ExecutionPolicy RemoteSigned -File ".\setup.ps1" -Launch
if errorlevel 1 (
    pause
    exit /b 1
)
