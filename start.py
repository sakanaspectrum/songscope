import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import webbrowser

import uvicorn

ROOT = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8765"


def is_songscope():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(URL + "/api/health", timeout=2) as response:
            data = json.loads(response.read(8192))
            return response.status == 200 and isinstance(data, dict) and data.get("name") == "SongScope" and data.get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def edge_executable():
    if os.name != "nt":
        return None
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        folder = os.environ.get(variable)
        if folder:
            candidate = Path(folder) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    return None


def open_workbench():
    executable = edge_executable()
    if executable:
        try:
            subprocess.Popen([str(executable), "--app=" + URL], cwd=ROOT,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(URL)


def open_when_ready(server, timeout=60):
    deadline = time.monotonic() + timeout
    while not server.should_exit and time.monotonic() < deadline:
        if server.started and is_songscope():
            open_workbench()
            return
        threading.Event().wait(0.25)
    if not server.should_exit:
        print("SongScope did not become ready. Check the service window for errors.", flush=True)


def main():
    with socket.socket() as probe:
        probe.settimeout(2)
        occupied = probe.connect_ex(("127.0.0.1", 8765)) == 0
    if occupied:
        if is_songscope():
            open_workbench()
            return 0
        print("Port 8765 is already in use by another program. No process was stopped.", flush=True)
        return 1
    if os.name == "nt":
        import ctypes
        # Windows launchers can pass down an ignored Ctrl+C setting.
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
    from songscope.app import app as application
    shutdown_event = threading.Event()
    application.state.shutdown_event = shutdown_event
    config = uvicorn.Config("songscope.app:app", host="127.0.0.1", port=8765, log_level="info", access_log=False)
    server = uvicorn.Server(config)

    def stop_when_requested():
        shutdown_event.wait()
        server.should_exit = True

    threading.Thread(target=open_when_ready, args=(server,), daemon=True).start()
    threading.Thread(target=stop_when_requested, daemon=True).start()
    print("SongScope local service is running. Use the stop button on the page to exit.", flush=True)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
