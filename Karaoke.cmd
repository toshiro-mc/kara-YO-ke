@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
set "mode=-Launch"
set "cpu="
set "rocm="
set "repair="
:options
if "%~1"=="" goto run
if /i "%~1"=="--setup" (
    set "mode=-NoGui"
) else if /i "%~1"=="--cpu" (
    set "cpu=-Cpu"
) else if /i "%~1"=="--rocm" (
    set "rocm=-Rocm"
) else if /i "%~1"=="--repair" (
    set "repair=-Repair"
) else (
    goto usage
)
shift
goto options

:run
if defined cpu if defined rocm goto usage
"%PS%" -NoProfile -ExecutionPolicy RemoteSigned -File ".\setup.ps1" %mode% %cpu% %rocm% %repair%
if errorlevel 1 (
    if "%mode%"=="-Launch" pause
    exit /b 1
)
exit /b 0

:usage
echo Usage: Karaoke.cmd [--setup] [--cpu ^| --rocm] [--repair] 1>&2
exit /b 1
