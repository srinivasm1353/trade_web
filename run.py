"""Start the Trade_web dashboard from a terminal  ->  http://127.0.0.1:5000

    python run.py                  production server (Waitress), opens the browser
    python run.py --port 5001      use another port
    python run.py --no-browser     don't open the browser
    python run.py --debug          Flask's auto-reloading dev server (VS Code's F5 does this)

Works from any terminal: if it isn't started with the project's .venv Python,
it re-launches itself with it, so no "activate" step is needed.
Environment variables PORT, NO_BROWSER=1 and FLASK_DEBUG=1 still work.
Press Ctrl+C to stop.
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

HOST = "127.0.0.1"  # this computer only - never exposed to the network
BASE_DIR = Path(__file__).resolve().parent
VENV_PYTHON = BASE_DIR / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _in_venv_python() -> bool:
    try:
        return Path(sys.prefix).resolve() == (BASE_DIR / ".venv").resolve()
    except OSError:
        return False


def _relaunch_in_venv() -> int | None:
    """Re-run this script with .venv's Python. Returns its exit code, or None to carry on here."""
    if _in_venv_python() or os.environ.get("TRADE_WEB_NO_RELAUNCH") == "1" or not VENV_PYTHON.is_file():
        return None
    env = {**os.environ, "TRADE_WEB_NO_RELAUNCH": "1"}
    proc = subprocess.Popen([str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            continue  # Ctrl+C reaches the child too; wait for it to shut down cleanly


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((HOST, port)) == 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="run.py", description="Start the Trade Web dashboard (127.0.0.1 only).")
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", 5000)),
                   help="port to listen on (default 5000, or $PORT)")
    p.add_argument("--no-browser", action="store_true", default=os.environ.get("NO_BROWSER") == "1",
                   help="don't open the browser")
    p.add_argument("--debug", action="store_true", default=os.environ.get("FLASK_DEBUG") == "1",
                   help="Flask dev server with auto-reload (not for normal use)")
    p.add_argument("--threads", type=int, default=8, help="Waitress worker threads (default 8)")
    args = p.parse_args(argv)
    if not 1 <= args.port <= 65535:
        p.error(f"--port must be between 1 and 65535, got {args.port}")
    if args.threads < 1:
        p.error("--threads must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if argv is None:
        code = _relaunch_in_venv()
        if code is not None:
            return code

    try:
        from app import __version__, create_app
    except ImportError as exc:
        print(f"\n  Missing package: {exc}.\n  Run setup_env.bat (macOS/Linux: ./setup_env.sh) first.\n")
        return 1

    url = f"http://{HOST}:{args.port}"
    reloader_child = os.environ.get("WERKZEUG_RUN_MAIN") == "true"

    if not reloader_child and port_in_use(args.port):
        print(f"\n  Port {args.port} is already in use - Trade Web is probably already running.")
        print(f"  Open {url}, or start on another port:  python run.py --port {args.port + 1}\n")
        if not args.no_browser:
            webbrowser.open(url)
        return 1

    # Start the background scanners only in the process that serves requests
    # (Flask's debug reloader runs a second, watcher-only process).
    serving = not args.debug or reloader_child
    app = create_app(start_background=serving)
    if not reloader_child:
        mode = "debug (Flask dev server)" if args.debug else "Waitress"
        print(f"\n  Trade Web {__version__} running at {url}  [{mode}]  - press Ctrl+C to stop\n", flush=True)
        if not args.no_browser:
            threading.Timer(1.5, webbrowser.open, args=(url,)).start()

    try:
        if args.debug:
            app.run(host=HOST, port=args.port, debug=True)
            return 0
        try:
            from waitress import serve
        except ImportError:
            print("  waitress not installed - using Flask's dev server")
            app.run(host=HOST, port=args.port)
            return 0
        serve(app, host=HOST, port=args.port, threads=args.threads, ident="TradeWeb")
    except KeyboardInterrupt:
        pass
    print("\n  Trade Web stopped.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
