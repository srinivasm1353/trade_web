@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo The .venv folder is missing - running setup first...
  set "NO_PAUSE=1"
  call "%~dp0setup_env.bat"
)
.venv\Scripts\python.exe check_setup.py
if not "%NO_PAUSE_CHECK%"=="1" pause
