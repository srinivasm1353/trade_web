"""Build the production package: dist/TradeWeb-<version>.zip (+ .sha256).

    .venv\\Scripts\\python build_package.py            lint + tests, then build
    .venv\\Scripts\\python build_package.py --verify   ...and install the zip into an empty folder,
                                                      run its tests, start it and query /health

What it does
  1. Gates: ruff and the full pytest suite must pass (skip with --skip-checks, not recommended).
  2. Copies an explicit allow-list of files - code, templates, static files, tests, docs, launchers,
     lock files, example settings. Never: fyersLogin.txt, telegram.txt, data/, logs/, .venv, caches.
  3. Secret scan: fails if any packaged file contains a value from your real fyersLogin.txt,
     telegram.txt or cached access token, or anything shaped like a bot token / access token.
  4. Writes BUILD_INFO.json (version, build time, Python, test result, SHA-256 of every file),
     the zip and a .sha256 file next to it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "TradeWeb"

INCLUDE_FILES = [
    "run.py", "run.bat", "run.sh", "setup_env.bat", "setup_env.sh", "check.bat", "check.sh", "check_setup.py",
    "requirements.txt", "requirements-dev.txt", "requirements.lock.txt", "requirements-dev.lock.txt",
    "pyproject.toml", "README.md", "INSTALL.md", ".gitignore",
    "fyersLogin.example.txt", "telegram.example.txt", "VolumeCandleWithFIIDIIdata.txt",
    ".vscode/settings.json", ".vscode/launch.json", ".vscode/extensions.json",
]
INCLUDE_DIRS = ["app", "tests", "docs", "deploy"]
EMPTY_DIRS = ["data", "logs"]
NEVER = re.compile(r"(^|/)(__pycache__|\.pytest_cache|\.ruff_cache|\.venv)(/|$)|\.pyc$|"
                   r"(^|/)(fyersLogin\.txt|fyersLogin\.txt\.txt|telegram\.txt|telegram\.txt\.txt|\.env)$|"
                   r"^(data|logs|dist)/")
REQUIRED = ["app/__init__.py", "app/history.py", "app/index_trade.py", "app/notify.py", "run.py",
            "requirements.lock.txt", "setup_env.bat", "INSTALL.md", "docs/API.md", "docs/ARCHITECTURE.md",
            "deploy/godaddy-vps/install.sh", "deploy/godaddy-vps/DEPLOY.md"]
SHAPES = {  # things that look like secrets wherever they appear
    "Telegram bot token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    "JWT / access token": re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}"),
}


def say(msg: str) -> None:
    print(f"  {msg}", flush=True)


def fail(msg: str) -> None:
    print(f"\nBUILD FAILED: {msg}\n", flush=True)
    sys.exit(1)


def version() -> str:
    m = re.search(r'^__version__ = "([^"]+)"', (ROOT / "app" / "__init__.py").read_text(encoding="utf-8"), re.M)
    if not m:
        fail("app/__init__.py has no __version__")
    return m.group(1)


# ---------------------------------------------------------------- 1. gates
def run_checks() -> str:
    py = sys.executable
    say("ruff check ...")
    r = subprocess.run([py, "-m", "ruff", "check", "app", "tests", "run.py", "check_setup.py", "build_package.py"],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        print(r.stdout + r.stderr)
        fail("lint errors")
    say("pytest ...")
    r = subprocess.run([py, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ROOT, capture_output=True, text=True)
    summary = (r.stdout.strip().splitlines() or ["?"])[-1]
    if r.returncode:
        print(r.stdout[-4000:] + r.stderr[-2000:])
        fail(f"tests failed: {summary}")
    say(f"tests: {summary}")
    return summary


# ---------------------------------------------------------------- 2. collect
def collect() -> list[Path]:
    files: list[Path] = []
    for rel in INCLUDE_FILES:
        p = ROOT / rel
        if not p.is_file():
            fail(f"missing file: {rel}")
        files.append(p)
    for d in INCLUDE_DIRS:
        files += [p for p in sorted((ROOT / d).rglob("*")) if p.is_file()]
    out = []
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if NEVER.search(rel):
            continue
        out.append(p)
    rels = {p.relative_to(ROOT).as_posix() for p in out}
    missing = [r for r in REQUIRED if r not in rels]
    if missing:
        fail(f"required files missing from the package: {missing}")
    return out


# ---------------------------------------------------------------- 3. secret scan
def real_secrets() -> dict[str, str]:
    """Values from this machine's real settings that must never be packaged (label -> value)."""
    found: dict[str, str] = {}
    sys.path.insert(0, str(ROOT))
    try:
        from app.config import CredentialsError, load_credentials
        try:
            c = load_credentials(ROOT)
            found.update({"Fyers secret_key": c.secret_key, "Fyers totp_key": c.totp_key,
                          "Fyers app_id": c.app_id, "Fyers fy_id": c.fy_id})
        except CredentialsError:
            pass
        from app.notify import load_config
        cfg, _ = load_config(ROOT)
        if cfg:
            found["Telegram bot token"] = cfg.token
            found["Telegram chat id"] = cfg.chat_id
    finally:
        sys.path.pop(0)
    try:
        tok = json.loads((ROOT / "data" / "access_token.json").read_text(encoding="utf-8")).get("access_token")
        if tok:
            found["Fyers access token"] = tok
    except (OSError, ValueError):
        pass
    return {k: v for k, v in found.items() if v and len(v) >= 6}


def scan_secrets(files: list[Path]) -> None:
    secrets = real_secrets()
    say(f"secret scan: checking {len(files)} files for {len(secrets)} real values + token shapes")
    problems = []
    for p in files:
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = p.relative_to(ROOT).as_posix()
        for label, value in secrets.items():
            if value in text:
                problems.append(f"{rel}: contains your {label}")
        for label, rx in SHAPES.items():
            if rx.search(text):
                problems.append(f"{rel}: contains something shaped like a {label}")
    if problems:
        fail("possible secrets in the package (values not shown):\n    " + "\n    ".join(problems))
    say("secret scan: clean")


# ---------------------------------------------------------------- 4. build
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def build(files: list[Path], ver: str, tests: str) -> Path:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    top = f"{NAME}-{ver}"
    zpath = dist / f"{top}.zip"
    manifest = {
        "name": NAME, "version": ver,
        "built_at": datetime.now(UTC).astimezone().isoformat(timespec="seconds"),
        "python": platform.python_version(), "platform": platform.platform(), "tests": tests,
        "install": "See INSTALL.md",
        "files": [{"path": p.relative_to(ROOT).as_posix(), "bytes": p.stat().st_size, "sha256": sha256(p)}
                  for p in files],
    }
    tmp = zpath.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in files:
            z.write(p, f"{top}/{p.relative_to(ROOT).as_posix()}")
        for d in EMPTY_DIRS:
            z.writestr(f"{top}/{d}/.gitkeep", "")
        z.writestr(f"{top}/BUILD_INFO.json", json.dumps(manifest, indent=2))
    os.replace(tmp, zpath)
    digest = sha256(zpath)
    (dist / f"{top}.zip.sha256").write_text(f"{digest}  {zpath.name}\n", encoding="ascii")
    say(f"package: {zpath}  ({zpath.stat().st_size / 1024:.0f} KB, {len(files)} files)")
    say(f"sha256:  {digest}")
    return zpath


# ---------------------------------------------------------------- 5. verify (clean install)
def verify(zpath: Path, ver: str) -> None:
    if os.name != "nt":
        fail("--verify uses setup_env.bat and runs on Windows only")
    work = Path(tempfile.mkdtemp(prefix="tradeweb-verify-"))
    say(f"verify: extracting into {work}")
    with zipfile.ZipFile(zpath) as z:
        bad = [n for n in z.namelist() if NEVER.search(n.split("/", 1)[1]) and not n.endswith(".gitkeep")]
        if bad:
            fail(f"forbidden files inside the zip: {bad}")
        z.extractall(work)
    home = work / f"{NAME}-{ver}"
    env = {**os.environ, "NO_PAUSE": "1", "NO_BROWSER": "1", "TRADE_WEB_NO_RELAUNCH": "1"}
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "FYERS_LOGIN_FILE", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(k, None)
    say("verify: setup_env.bat (fresh .venv from requirements.lock.txt) ...")
    t0 = time.time()
    r = subprocess.run(["cmd", "/c", str(home / "setup_env.bat")], cwd=home, env=env, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    if r.returncode or "Environment OK" not in r.stdout:
        print(r.stdout[-3000:] + r.stderr[-3000:])
        fail("setup_env.bat failed in the clean folder")
    say(f"verify: setup OK in {time.time() - t0:.0f} s")
    py = home / ".venv" / "Scripts" / "python.exe"
    freeze = subprocess.run([str(py), "-m", "pip", "freeze"], capture_output=True, text=True).stdout
    lock = [ln for ln in (home / "requirements.lock.txt").read_text().splitlines() if "==" in ln]
    off = [ln for ln in lock if ln.lower() not in freeze.lower()]
    if off:
        fail(f"installed versions differ from the lock: {off}")
    say(f"verify: all {len(lock)} locked versions installed exactly")

    r = subprocess.run([str(py), "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=home, env=env,
                       capture_output=True, text=True)
    summary = (r.stdout.strip().splitlines() or ["?"])[-1]
    if r.returncode:
        print(r.stdout[-3000:])
        fail(f"tests failed in the clean install: {summary}")
    say(f"verify: tests in the clean install: {summary}")

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    say(f"verify: starting the server on port {port} (no credentials in the package) ...")
    proc = subprocess.Popen([str(py), "run.py", "--no-browser", "--port", str(port)], cwd=home, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        health = None
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                    health = json.loads(resp.read())
                    break
            except OSError:
                time.sleep(1)
        if not health or health.get("version") != ver or health.get("status") != "ok":
            fail(f"/health did not answer correctly: {health}")
        say(f"verify: /health -> {health}")
        for path, want in (("/history/nifty-weekly", 200), ("/intraday/index-trade", 200), ("/swing", 200),
                           ("/", 502)):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=60) as resp:
                    code = resp.status
            except urllib.error.HTTPError as e:
                code = e.code
            if code != want:
                fail(f"GET {path} returned {code}, expected {want}")
            note = "  (no fyersLogin.txt in the package - expected)" if code == 502 else ""
            say(f"verify: GET {path} -> {code}{note}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    shutil.rmtree(work, ignore_errors=True)
    say("verify: clean install works")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-checks", action="store_true", help="don't run lint and tests first (not recommended)")
    ap.add_argument("--verify", action="store_true", help="install the built zip into an empty folder and test it")
    args = ap.parse_args()
    ver = version()
    print(f"\nBuilding {NAME} {ver}\n", flush=True)
    tests = "not run" if args.skip_checks else run_checks()
    files = collect()
    scan_secrets(files)
    zpath = build(files, ver, tests)
    if args.verify:
        verify(zpath, ver)
    print(f"\nDone: {zpath}\n", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
