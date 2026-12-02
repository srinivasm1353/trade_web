@echo off
REM One-time setup: creates .venv and installs everything.
REM Uses the exact tested versions from requirements.lock.txt when it's present.
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (set PY=py -3) else (set PY=python)

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during install.
  goto :fail
)

if not exist .venv\Scripts\python.exe (
  echo Creating virtual environment...
  %PY% -m venv .venv || goto :fail
)

.venv\Scripts\python.exe -m pip install --upgrade pip || goto :fail
if exist requirements.lock.txt (
  echo Installing the tested package versions...
  .venv\Scripts\python.exe -m pip install -r requirements.lock.txt -r requirements-dev.lock.txt || goto :fail
) else (
  .venv\Scripts\python.exe -m pip install -r requirements-dev.txt || goto :fail
)
.venv\Scripts\python.exe -m pip install --no-deps fyers-apiv3==3.3.0 || goto :fail

.venv\Scripts\python.exe -c "from fyers_apiv3 import fyersModel; import flask, waitress, pyotp; print('Environment OK')" || goto :fail
echo.
echo Setup complete. Next: put fyersLogin.txt in this folder (see fyersLogin.example.txt),
echo run check.bat, then start the dashboard with run.bat
if not "%NO_PAUSE%"=="1" pause
exit /b 0

:fail
echo.
echo Setup failed - see the error above.
if not "%NO_PAUSE%"=="1" pause
exit /b 1
