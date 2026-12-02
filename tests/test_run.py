"""Tests for the terminal launcher (run.py). No server is started."""

import socket

import pytest

import run


def test_defaults(monkeypatch):
    for var in ("PORT", "NO_BROWSER", "FLASK_DEBUG"):
        monkeypatch.delenv(var, raising=False)
    args = run.parse_args([])
    assert (args.port, args.no_browser, args.debug, args.threads) == (5000, False, False, 8)


def test_flags():
    args = run.parse_args(["--port", "5001", "--no-browser", "--debug", "--threads", "4"])
    assert (args.port, args.no_browser, args.debug, args.threads) == (5001, True, True, 4)


def test_environment_variables_still_work(monkeypatch):
    monkeypatch.setenv("PORT", "5009")
    monkeypatch.setenv("NO_BROWSER", "1")
    monkeypatch.setenv("FLASK_DEBUG", "1")
    args = run.parse_args([])
    assert (args.port, args.no_browser, args.debug) == (5009, True, True)


@pytest.mark.parametrize("argv", [["--port", "0"], ["--port", "70000"], ["--port", "abc"],
                                  ["--threads", "0"], ["--host", "0.0.0.0"]])
def test_bad_arguments_exit_with_usage_error(argv):
    with pytest.raises(SystemExit) as exc:
        run.parse_args(argv)
    assert exc.value.code == 2


def test_port_in_use_is_reported_without_starting(monkeypatch, capsys):
    with socket.socket() as s:
        s.bind((run.HOST, 0))
        s.listen()
        port = s.getsockname()[1]
        opened = []
        monkeypatch.setattr(run.webbrowser, "open", opened.append)
        assert run.main(["--port", str(port), "--no-browser"]) == 1
    out = capsys.readouterr().out
    assert "already in use" in out and f"--port {port + 1}" in out
    assert opened == []


def test_no_relaunch_when_already_in_venv(monkeypatch):
    monkeypatch.setattr(run, "_in_venv_python", lambda: True)
    assert run._relaunch_in_venv() is None


def test_no_relaunch_when_guard_set(monkeypatch):
    monkeypatch.setattr(run, "_in_venv_python", lambda: False)
    monkeypatch.setenv("TRADE_WEB_NO_RELAUNCH", "1")
    assert run._relaunch_in_venv() is None


def test_relaunch_passes_arguments_to_venv_python(monkeypatch, tmp_path):
    fake_python = tmp_path / "python.exe"
    fake_python.write_text("")
    calls = []

    class FakeProc:
        def __init__(self, cmd, env):
            calls.append((cmd, env))

        def wait(self):
            return 7

    monkeypatch.setattr(run, "_in_venv_python", lambda: False)
    monkeypatch.delenv("TRADE_WEB_NO_RELAUNCH", raising=False)
    monkeypatch.setattr(run, "VENV_PYTHON", fake_python)
    monkeypatch.setattr(run.sys, "argv", ["run.py", "--port", "5001"])
    monkeypatch.setattr(run.subprocess, "Popen", FakeProc)
    assert run._relaunch_in_venv() == 7
    cmd, env = calls[0]
    assert cmd[0] == str(fake_python) and cmd[-2:] == ["--port", "5001"]
    assert env["TRADE_WEB_NO_RELAUNCH"] == "1"
