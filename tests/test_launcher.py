import io
import json
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

import start as launcher
from tools import install_shortcut


@pytest.mark.parametrize("body,status,expected", [
    (b'{"name":"SongScope","status":"ok"}', 200, True),
    (b'{"name":"other","status":"ok"}', 200, False),
    (b'{"name":"SongScope","status":"starting"}', 200, False),
    (b'{"name":"SongScope","status":"ok"}', 503, False),
    (b'<html>SongScope</html>', 200, False),
    (b'[]', 200, False),
    (b'null', 200, False),
    (b'\xff', 200, False),
])
def test_health_requires_exact_app_identity(monkeypatch, body, status, expected):
    response = io.BytesIO(body)
    response.status = status
    monkeypatch.setattr(launcher.urllib.request, "build_opener",
                        lambda *args: SimpleNamespace(open=lambda *args, **kwargs: response))
    assert launcher.is_songscope() is expected


def test_health_connection_failure_is_not_our_service(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("not listening")
    monkeypatch.setattr(launcher.urllib.request, "build_opener", lambda *args: SimpleNamespace(open=fail))
    assert not launcher.is_songscope()


def test_edge_discovery_uses_existing_executable(monkeypatch, tmp_path):
    executable = tmp_path / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"test placeholder")
    monkeypatch.setattr(launcher, "os", SimpleNamespace(name="nt", environ={"ProgramFiles(x86)": str(tmp_path)}))
    assert launcher.edge_executable() == executable


def test_no_edge_on_non_windows(monkeypatch):
    monkeypatch.setattr(launcher, "os", SimpleNamespace(name="posix", environ={}))
    assert launcher.edge_executable() is None


def test_opens_edge_app_without_shell(monkeypatch):
    calls = []
    executable = Path("C:/Program Files/Microsoft/Edge/msedge.exe")
    monkeypatch.setattr(launcher, "edge_executable", lambda: executable)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda *args: pytest.fail("unexpected browser fallback"))
    launcher.open_workbench()
    assert calls[0][0] == [str(executable), "--app=http://127.0.0.1:8765"]
    assert not calls[0][1].get("shell")
    assert calls[0][1]["cwd"] == launcher.ROOT


@pytest.mark.parametrize("missing", [True, False])
def test_browser_fallback_when_edge_unavailable(monkeypatch, missing):
    opened = []
    monkeypatch.setattr(launcher, "edge_executable", lambda: None if missing else Path("missing-edge.exe"))
    def fail(*args, **kwargs):
        raise OSError("cannot start Edge")
    monkeypatch.setattr(launcher.subprocess, "Popen", fail)
    monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
    launcher.open_workbench()
    assert opened == [launcher.URL]


@pytest.mark.parametrize("same_app", [True, False])
def test_existing_port_never_starts_or_stops_another_service(monkeypatch, same_app):
    opened = []
    class Probe:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def settimeout(self, value):
            pass
        def connect_ex(self, address):
            assert address == ("127.0.0.1", 8765)
            return 0
    monkeypatch.setattr(launcher.socket, "socket", Probe)
    monkeypatch.setattr(launcher, "is_songscope", lambda: same_app)
    monkeypatch.setattr(launcher, "open_workbench", lambda: opened.append(True))
    monkeypatch.setattr(launcher.uvicorn, "Config", lambda *args, **kwargs: pytest.fail("must not start another server"))
    assert launcher.main() == (0 if same_app else 1)
    assert opened == ([True] if same_app else [])


def test_cold_start_binds_locally_and_restores_ctrl_c(monkeypatch):
    import ctypes
    from songscope.app import app as application
    events = []
    configs = []
    class Probe:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def settimeout(self, value):
            pass
        def connect_ex(self, address):
            return 1
    server = SimpleNamespace(run=lambda: events.append("run"))
    def config(target, **kwargs):
        configs.append((target, kwargs))
        return "config"
    threads = []
    def thread(target, args=(), daemon=False):
        assert daemon
        threads.append(target.__name__ if hasattr(target, "__name__") else target)
        return SimpleNamespace(start=lambda: events.append("thread"))
    def restore(handler, ignore):
        assert handler is None and ignore is False
        events.append("ctrl_c")
        return 1
    monkeypatch.setattr(launcher.socket, "socket", Probe)
    monkeypatch.setattr(launcher, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(SetConsoleCtrlHandler=restore)), raising=False)
    monkeypatch.setattr(launcher.uvicorn, "Config", config)
    monkeypatch.setattr(launcher.uvicorn, "Server", lambda config: server)
    monkeypatch.setattr(launcher.threading, "Thread", thread)
    try:
        assert launcher.main() == 0
    finally:
        del application.state.shutdown_event
    assert events == ["ctrl_c", "thread", "thread", "run"]
    assert threads == ["open_when_ready", "stop_when_requested"]
    assert configs == [("songscope.app:app", {"host": "127.0.0.1", "port": 8765, "log_level": "info", "access_log": False})]


def test_browser_waits_for_server_readiness(monkeypatch):
    server = SimpleNamespace(started=False, should_exit=False)
    opened = []
    waits = []
    def ready_after_wait(seconds):
        waits.append(seconds)
        server.started = True
    monkeypatch.setattr(launcher.threading, "Event", lambda: SimpleNamespace(wait=ready_after_wait))
    monkeypatch.setattr(launcher, "is_songscope", lambda: True)
    monkeypatch.setattr(launcher, "open_workbench", lambda: opened.append(True))
    launcher.open_when_ready(server)
    assert waits == [0.25]
    assert opened == [True]


@pytest.mark.parametrize("stopping", [True, False])
def test_stopped_or_timed_out_server_does_not_open_browser(monkeypatch, stopping):
    monkeypatch.setattr(launcher, "open_workbench", lambda: pytest.fail("must not open browser"))
    launcher.open_when_ready(SimpleNamespace(started=False, should_exit=stopping), timeout=0)


def test_icon_contains_four_valid_png_sizes():
    data = (launcher.ROOT / "static" / "songscope.ico").read_bytes()
    assert struct.unpack_from("<HHH", data) == (0, 1, 4)
    for index, size in enumerate((16, 32, 48, 256)):
        width, height, _, _, planes, bits, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + index * 16)
        assert (width or 256, height or 256, planes, bits) == (size, size, 1, 32)
        png = data[offset:offset + length]
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack_from(">II", png, 16) == (size, size)


def test_shortcut_installer_uses_current_root_without_execution_policy_changes(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(install_shortcut, "os", SimpleNamespace(name="nt", environ={"TEST": "1"}))
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps({"shortcut": "test.lnk"}), stderr="")
    monkeypatch.setattr(install_shortcut.subprocess, "run", run)
    assert install_shortcut.main() == 0
    assert calls[0][0][:3] == ["powershell.exe", "-NoProfile", "-Command"]
    assert "ExecutionPolicy" not in " ".join(calls[0][0])
    assert calls[0][1]["env"]["SONGSCOPE_INSTALL_ROOT"] == str(launcher.ROOT)
    assert "test.lnk" in capsys.readouterr().out
    assert "launch.vbs" in install_shortcut.SCRIPT
    assert "wscript.exe" in install_shortcut.SCRIPT
    assert "ComSpec" not in install_shortcut.SCRIPT


def test_hidden_launcher_starts_project_cmd_without_console_window():
    script = (launcher.ROOT / "launch.vbs").read_text(encoding="utf-8")
    assert 'GetParentFolderName(WScript.ScriptFullName)' in script
    assert '".venv-runtime\\Scripts\\python.exe"' in script
    assert 'shell.Run """" & launcher & """ hidden", 0, False' in script
    assert 'if /i "%~1"=="hidden" exit /b 1' in (launcher.ROOT / "start.cmd").read_text(encoding="utf-8")
