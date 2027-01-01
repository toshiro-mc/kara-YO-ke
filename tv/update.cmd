@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Run Karaoke.cmd --setup first.
    exit /b 1
)
".venv\Scripts\python.exe" -I -X utf8 tv\update.py %*
exit /b %ERRORLEVEL%
