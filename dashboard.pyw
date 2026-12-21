"""Desktop-shortcut launcher for the Multi-WAN dashboard (runs without a console window).

- Dashboard already running: just opens it in the browser.
- Not running: starts the collector (password from the encrypted saved file, or a small
  password window the first time), then opens http://127.0.0.1:8088.
Stop it with the Stop button in the dashboard header. Log: %LOCALAPPDATA%\\MultiWAN-Dashboard\\dashboard.log
"""
import os
import sys
import threading
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)
URL = f"http://127.0.0.1:{os.environ.get('DASH_PORT', '8088')}"


def running():
    try:
        urllib.request.urlopen(URL + "/api/state", timeout=1)
        return True
    except Exception:
        return False


if running():
    webbrowser.open(URL)
    sys.exit(0)


def open_when_ready():
    for _ in range(120):
        if running():
            webbrowser.open(URL)
            return
        time.sleep(0.5)


import collector  # noqa: E402

threading.Thread(target=open_when_ready, daemon=True).start()
collector.main(gui=True)
