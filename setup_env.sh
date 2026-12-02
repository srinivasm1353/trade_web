#!/usr/bin/env bash
# One-time setup on macOS / Linux: creates .venv and installs everything.
# Uses the exact tested versions from requirements.lock.txt when it's present.
set -e
cd "$(dirname "$0")"
PY=${PYTHON:-$(command -v python3 || command -v python)}   # PYTHON=python3.13 ./setup_env.sh picks one
"$PY" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" \
  || { echo "Python 3.11 or newer is required."; exit 1; }
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip
if [ -f requirements.lock.txt ]; then
  .venv/bin/python -m pip install -r requirements.lock.txt -r requirements-dev.lock.txt
else
  .venv/bin/python -m pip install -r requirements-dev.txt
fi
.venv/bin/python -m pip install --no-deps fyers-apiv3==3.3.0
.venv/bin/python -c "from fyers_apiv3 import fyersModel; import flask, waitress, pyotp; print('Environment OK')"
echo "Setup complete. Next: add fyersLogin.txt (see fyersLogin.example.txt), run ./check.sh, then ./run.sh"
