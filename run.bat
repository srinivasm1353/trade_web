@echo off
REM Start Trade Web. From a terminal:  run.bat [--port 5001] [--no-browser] [--debug]
REM The window pauses only if something went wrong, so an error stays readable
REM when the file was double-clicked. Set NO_PAUSE=1 to never pause.
setlocal
cd /d "%~dp0"
set "CODE=0"

if not exist .venv\Scripts\python.exe (
  echo The .venv folder is missing - running setup first...
  set "KEEP_NO_PAUSE=%NO_PAUSE%"
  set "NO_PAUSE=1"
  call "%~dp0setup_env.bat"
  call set "NO_PAUSE=%%KEEP_NO_PAUSE%%"
  if not exist .venv\Scripts\python.exe (
    set "CODE=1"
    goto :end
  )
)
REM Install anything missing since setup was last run (e.g. after an upgrade).
.venv\Scripts\python.exe -c "import flask, waitress, pyotp, fyers_apiv3" 2>nul || (
  echo Installing updated packages...
  if exist requirements.lock.txt (
    .venv\Scripts\python.exe -m pip install -q -r requirements.lock.txt
  ) else (
    .venv\Scripts\python.exe -m pip install -q -r requirements.txt
  )
  .venv\Scripts\python.exe -m pip install -q --no-deps fyers-apiv3==3.3.0
)
.venv\Scripts\python.exe run.py %*
set "CODE=%errorlevel%"

:end
if not "%CODE%"=="0" if not "%NO_PAUSE%"=="1" pause
exit /b %CODE%
