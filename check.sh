#!/usr/bin/env bash
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || ./setup_env.sh
exec .venv/bin/python check_setup.py
