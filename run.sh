#!/usr/bin/env bash
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || ./setup_env.sh
.venv/bin/python -c "import flask, waitress, pyotp, fyers_apiv3" 2>/dev/null || {
  .venv/bin/pip install -q -r requirements.txt && .venv/bin/pip install -q --no-deps fyers-apiv3==3.3.0; }
exec .venv/bin/python run.py "$@"
