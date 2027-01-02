"""Multi-WAN network dashboard collector.

Logs in to the Tenda W30E, polls its read-only status calls every 2 seconds, keeps
one hour of history in memory, and serves the dashboard on http://127.0.0.1:8088.

Safety:
- Only names starting with "get" (plus the login call) are ever sent to the router.
- The password comes from the W30E_PASSWORD environment variable, the saved file (encrypted
  with DPAPI on Windows; an owner-only 0600 file on Linux/Android) or a prompt. It is never
  written to the page or the log.
- The page is served to this PC and to the local network (DASH_ALLOW); set DASH_BIND=127.0.0.1 for this PC only.
  Only this machine (and anything in DASH_ADMIN) can stop, resume or rename; everyone else gets a read-only view.

Run:  python collector.py            (asks for the W30E admin password)
      python collector.py --check    (log in once, print a summary, exit)
"""

import base64
import getpass
import http.cookiejar
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from secret_store import APP_DIR   # settings, labels, log and passwords: %LOCALAPPDATA%\MultiWAN-Dashboard on Windows, ~/.config/multiwan-dashboard elsewhere (DASH_HOME overrides)


def _load_config():
    """Optional settings file (see config.example.json): config.json in the app folder, or the
    file named by DASH_CONFIG. A missing file means defaults; a broken one is reported and ignored."""
    inline = os.environ.get("DASH_CONFIG_JSON")   # the whole config as one line, for hosts with no files to edit
    if inline:
        try:
            return json.loads(inline)
        except Exception as e:
            print(f"DASH_CONFIG_JSON ignored: {e}", file=sys.stderr)
            return {}
    p = Path(os.environ.get("DASH_CONFIG", APP_DIR / "config.json"))
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"config file {p} ignored: {e}", file=sys.stderr)
        return {}


CONFIG = _load_config()

ROUTER = os.environ.get("W30E_HOST") or CONFIG.get("gateway", "192.168.1.1")   # the Tenda W30E multi-WAN gateway
LAN_PREFIX = ".".join(ROUTER.split(".")[:3]) + "."                             # its LAN, e.g. "192.168.1."

# 4G/LTE router on line 3 (Huawei LTE router web API, e.g. Flybox or B-series). List several addresses when two routers
# are swapped in and out; the one that answers is used and shown under its own name.
_lte_env = [h.strip() for h in os.environ.get("LTE_HOST", "").split(",") if h.strip()]
_lte_cfg = CONFIG.get("lte") or [{"host": "192.168.8.1", "name": "4G"}]
LTE_NAMES = {h["host"]: h.get("name", "4G") for h in _lte_cfg}
LTE_HOSTS = _lte_env or [h["host"] for h in _lte_cfg]
LTE = LTE_HOSTS[0]    # the one that answered last (tried first next time)
LTE_ACTIVE = None     # address of the 4G router that answered on the last read (None = none answered)


def lte_name():
    return LTE_NAMES.get(LTE_ACTIVE, "4G")


def admin_url(line_id):
    """Admin page of the router behind a line, for the clickable line name."""
    if line_id in DSL_ROUTERS:
        return "http://" + DSL_ROUTERS[line_id][0]
    if line_id == 3:
        return "http://" + (LTE_ACTIVE or LTE_HOSTS[0])
    return None


PORT = int(os.environ.get("DASH_PORT", "8088"))
POLL_S = max(1, int(os.environ.get("DASH_POLL_S", "2")))   # router poll interval, seconds
HISTORY_POINTS = 3600 // POLL_S                            # one hour of history

# Line capacity in Mbps: measure each line once (speed test with the other lines paused) and
# put the real figures in config.json. These defaults are placeholders.
_DEFAULT_LINES = {
    "1": {"name": "WAN 1", "kind": "VDSL", "down": 40.0, "up": 10.0, "dsl": "192.168.0.1"},
    "2": {"name": "WAN 2", "kind": "VDSL", "down": 40.0, "up": 10.0, "dsl": "192.168.2.1"},
    "3": {"name": "4G", "kind": "4G", "down": 20.0, "up": 10.0},
}
_lines_cfg = {str(k): {**_DEFAULT_LINES.get(str(k), {}), **v} for k, v in (CONFIG.get("lines") or _DEFAULT_LINES).items()}
LINES = {int(k): {f: v[f] for f in ("name", "kind", "down", "up")} for k, v in _lines_cfg.items()}
DSL_ROUTERS = {int(k): (v["dsl"], f"dsl{k}") for k, v in _lines_cfg.items() if v.get("dsl")}  # line id -> (router, saved-password name)
DSL_POLL_S = 60                    # read DSL sync once a minute (login, read, logout)
LOW_SNR_DB = 6.0                   # downstream noise margin below this = unstable line
VIP_RANGE = tuple(CONFIG["vip_range"]) if CONFIG.get("vip_range") else None   # last octets, e.g. [240, 250]: a no-limit group
OFFICE_UP_LIMIT_MBPS = float(CONFIG.get("office_up_limit_mbps", 0))             # per-device cap you set on the gateway (0 = none)
GUEST_PREFIX = CONFIG.get("guest_prefix", "192.168.168.")   # the W30E's guest network
INFRA = {m.upper(): n for m, n in (CONFIG.get("infra") or {}).items()}   # known network gear by MAC: {"AA:BB:..": "Hall AP"}

# Devices you pinned to one line in the gateway's Multi-WAN Policy, so the dashboard can colour their bar
# with that ISP's colour. The gateway doesn't report which line a device uses, so this list is yours to keep
# in step with the policy. Config: "pins": {"192.168.1.251": 1}  or  DASH_PINS="192.168.1.251=1,AA:BB:CC:DD:EE:FF=2"
def _parse_pins():
    raw = dict(CONFIG.get("pins") or {})
    for part in (os.environ.get("DASH_PINS") or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            raw[k.strip()] = v.strip()
    pins = {}
    for k, v in raw.items():
        try:
            pins[k.strip().upper()] = int(v)
        except (TypeError, ValueError):
            pass
    return pins
PINS = _parse_pins()

BUSY_SHARE = 0.85      # a line above 85% of capacity...
BUSY_SAMPLES = max(1, 30 // POLL_S)  # ...for 30 s is "busy"
HOG_SHARE = 0.6        # one device using >60% of a line's upload capacity

HERE = Path(__file__).resolve().parent


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    if sys.stdout is not None:  # console run
        print(line, flush=True)
    else:                       # windowless run (desktop shortcut): log to a file
        d = APP_DIR
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "dashboard.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")


class LoginFailed(Exception):
    pass


class SessionLost(Exception):
    """The W30E allows one admin session; someone else logged in (or it timed out)."""


class W30E:
    def __init__(self, host, password):
        self.base = f"http://{host}"
        self._pw = password
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.last_login = 0.0
        self.login_failures = 0

    def _post(self, query, body, timeout=8):
        req = urllib.request.Request(
            f"{self.base}/goform/module?{query}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"},
            method="POST",
        )
        with self.opener.open(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")

    def login(self):
        # Never hammer the login: at most one attempt per 60 s, give up after 3 failures.
        if self.login_failures >= 3:
            raise LoginFailed("stopped after 3 failed logins")
        wait = 60 - (time.time() - self.last_login)
        if self.last_login and wait > 0:
            raise LoginFailed(f"waiting {int(wait)} s before next login")
        self.last_login = time.time()
        now = datetime.now()
        body = {"auth": {
            "password": base64.b64encode(self._pw.encode("utf-8")).decode(),
            "time": f"{now.year}-{now.month}-{now.day} {now.hour}:{now.minute}:{now.second}",
            "bLanguage": "en",
        }}
        try:
            res = json.loads(self._post(str(int(time.time() * 1000)), body))
        except (ValueError, urllib.error.URLError) as e:
            self.login_failures += 1
            raise LoginFailed(f"router did not answer the login ({e.__class__.__name__})")
        if res.get("auth") != 0:
            self.login_failures += 1
            raise LoginFailed("wrong password" if res.get("auth") == 1 else f"login refused ({res})")
        self.login_failures = 0
        log("logged in to W30E")

    def get(self, calls):
        """calls: {"getName": arg}. Only get* names are allowed."""
        for name in calls:
            if not name.startswith("get"):
                raise ValueError(f"refusing non-read call {name}")
        query = "".join(f"{n}&" for n in calls)
        text = self._post(query, calls)
        try:
            return json.loads(text)
        except ValueError:
            # Not JSON: the router sent its login page. Don't log straight back in, that
            # would throw out whoever just opened the W30E admin page. Wait for Resume.
            raise SessionLost()


def _xml_value(text, key):
    s = text.find(f"<{key}>")
    if s < 0:
        return None
    e = text.find(f"</{key}>", s)
    return text[s + len(key) + 2:e]


def lte_status():
    """Status of the 4G router on line 3. If two routers are swapped in and out, so
    each address in LTE_HOSTS is tried (the last one that answered first). Uses the router's
    anonymous session token (no password). Returns {} when none answers."""
    global LTE, LTE_ACTIVE
    out = {}
    headers = None
    for host in sorted(LTE_HOSTS, key=lambda h: h != LTE):
        try:
            with urllib.request.urlopen(f"http://{host}/api/webserver/SesTokInfo", timeout=2) as r:
                tok = r.read().decode("utf-8", "replace")
            headers = {"Cookie": _xml_value(tok, "SesInfo") or "",
                       "__RequestVerificationToken": _xml_value(tok, "TokInfo") or ""}
            if host != LTE:
                log(f"4G router now answering at {host}")
            LTE = host
            LTE_ACTIVE = host
            break
        except Exception:
            continue
    if headers is None:
        LTE_ACTIVE = None
        return out
    for path, keys in (("/api/monitoring/status", ("ConnectionStatus", "SignalIcon", "maxsignal", "CurrentNetworkTypeEx", "CurrentWifiUser")),
                       ("/api/monitoring/traffic-statistics", ("CurrentConnectTime", "CurrentUpload", "CurrentDownload", "CurrentUploadRate", "CurrentDownloadRate")),
                       ("/api/device/signal", ("rsrp", "rsrq", "sinr", "rssi")),
                       ("/api/monitoring/month_statistics", ("CurrentMonthDownload", "CurrentMonthUpload", "MonthLastClearTime"))):
        try:
            req = urllib.request.Request(f"http://{LTE}{path}", headers=headers)
            with urllib.request.urlopen(req, timeout=4) as r:
                text = r.read().decode("utf-8", "replace")
            for k in keys:
                s = text.find(f"<{k}>")
                if s >= 0:
                    e = text.find(f"</{k}>", s)
                    out[k] = text[s + len(k) + 2:e]
        except Exception:
            pass
    return out


def db_value(text):
    """'-75dBm' -> -75.0, '7dB' -> 7.0, '>=-51dBm' -> -51.0; None when empty."""
    import re
    m = re.search(r"-?\d+(\.\d+)?", text or "")
    return float(m.group(0)) if m else None


def gb(text):
    return round(int(text) / 1e9, 2) if (text or "").isdigit() else None


def kbs(text):
    """'688.80KB/s' -> 688.8 (KB/s)."""
    try:
        t = str(text).strip().upper().replace("/S", "")
        mult = 1024 if t.endswith("MB") else 1.0
        return float(t.rstrip("KMB")) * mult
    except ValueError:
        return 0.0


def mbps_from_kbs(v):
    return v * 8 / 1000


def last_octet(ip):
    try:
        return int(ip.rsplit(".", 1)[1])
    except (ValueError, IndexError):
        return -1


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.snapshot = None
        self.error = None
        self.error_since = None
        self.history = deque(maxlen=HISTORY_POINTS)
        self.busy_run = {i: {"down": 0, "up": 0} for i in LINES}
        self.hog_run = {}
        self.router_info = {}
        self.lte = {}
        self.lte_at = 0.0
        self.bypass_run = 0
        self.isp = {}                # line id -> latest DSL reading from that line's DSL router
        self.poor_since = None       # when the 4G signal became poor (None = fine)
        self.lan_ip = None           # this PC's office address, refreshed every minute
        self.paused = False          # stepped aside because someone opened the W30E admin page
        self.resume = threading.Event()


STATE = State()


def classify(c):
    ip = c.get("hostIP", "")
    mac = (c.get("hostMAC") or "").upper()
    if mac in INFRA:
        return "infra"
    if ip.startswith(GUEST_PREFIX):
        return "guest"
    if VIP_RANGE and ip.startswith(LAN_PREFIX) and VIP_RANGE[0] <= last_octet(ip) <= VIP_RANGE[1]:
        return "vip"
    return "office"


def band(t):
    return {2: "wired", 3: "2.4 GHz", 4: "5 GHz"}.get(t, "other")


# ---- device names and types set on the dashboard (never written to the router) ----
DEVICE_TYPES = ("phone", "tablet", "laptop", "desktop", "tv", "camera", "printer", "network", "other")
LABELS_FILE = APP_DIR / "device-labels.json"
_MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")


class Labels:
    """{MAC: {"name": str, "type": str}} saved next to the encrypted passwords."""
    def __init__(self):
        self.lock = threading.Lock()
        try:
            self.data = json.loads(LABELS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def all(self):
        with self.lock:
            return dict(self.data)

    def set(self, mac, name, dtype, pin=False):
        """pin: False = leave the saved pin alone; None or 0 = clear it; a line number = pin to that line."""
        with self.lock:
            entry = {}
            if name:
                entry["name"] = name
            if dtype in DEVICE_TYPES:
                entry["type"] = dtype
            old_pin = self.data.get(mac, {}).get("pin")
            new_pin = old_pin if pin is False else pin
            if new_pin:
                entry["pin"] = int(new_pin)
            self.data[mac] = entry   # even an empty entry: saving a device confirms it (clears "new")
            LABELS_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = LABELS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(LABELS_FILE)


LABELS = Labels()

def guess_type(name, kind, link):
    """Best guess of the device type from its name (phones and PCs name themselves)."""
    n = (name or "").lower()
    has = lambda pat: re.search(pat, n) is not None
    if has(r"ipad|tablet|\btab\b|galaxy-?tab|sm-t\d|mediapad"):
        return "tablet"
    if has(r"cam|hikvision|dvr|nvr|\bipc\b"):
        return "camera"
    if has(r"print|laserjet|deskjet|epson|canon|brother"):
        return "printer"
    if has(r"\btv\b|-tv|roku|chromecast|bravia|webos|firetv"):
        return "tv"
    if kind == "infra" or has(r"\bap\b|switch|router|tenda|access.?point|extender|repeater"):
        return "network"
    if has(r"iphone|galaxy|sm-[a-z]\d|oppo|reno|redmi|xiaomi|poco|huawei|honor|realme|vivo|pixel|android|infinix|tecno|nokia|moto|oneplus|cph\d|\ba\d{2}\b|-a\d"):
        return "phone"
    if has(r"laptop|book|thinkpad|latitude|xps|inspiron|zenbook|vivobook|probook|elitebook|surface"):
        return "laptop"
    if has(r"desktop|workstation|server"):
        return "desktop"
    if has(r"(^|[-_ ])pc$|^pc[-_ ]|-pc\b"):
        return "desktop" if link == "wired" else "laptop"
    return "other"


def with_labels(snap, viewer_ip=None):
    """Copy of the snapshot whose clients carry dtype (type) and the saved name, if any."""
    if not snap:
        return snap
    saved = LABELS.all()

    def one(c):
        o = saved.get(c.get("mac"), {})
        d = dict(c)
        d["you"] = bool(viewer_ip) and c.get("ip") == viewer_ip
        # "new" = the device is not in the saved labels file yet (network gear is never new)
        d["isNew"] = c.get("mac") not in saved and c.get("kind") != "infra"
        if snap.get("demo"):   # sample data: one new device
            d["isNew"] = c.get("name") == "Sara-iPhone"
        d["dtype"] = o.get("type") or guess_type(c.get("name"), c.get("kind"), c.get("band"))
        d["typeSet"] = bool(o.get("type"))
        if o.get("name"):
            d["routerName"] = c.get("name")
            d["name"] = o["name"]
        d["custom"] = bool(o.get("name"))
        if o.get("pin"):   # pinned on the dashboard: wins over the config/env list
            d["pinLine"] = o["pin"]
        return d
    s = dict(snap)
    s["clients"] = [one(c) for c in snap.get("clients") or []]
    s["offline"] = [one(c) for c in snap.get("offline") or []]
    return s


def poll_once(router):
    data = router.get({
        "getSystemStatus": "",
        "getNetwork": "",
        "getWanFlow": "",
        "getQosUserList": {"type": 1},
    })
    if not STATE.router_info or time.time() - STATE.router_info.get("_at", 0) > 300:
        try:
            mesh = router.get({"getMeshList": ""}).get("getMeshList") or []
            if mesh:
                m = mesh[0]
                STATE.router_info = {"model": m.get("model"), "firmware": m.get("version"),
                                     "place": m.get("meshPlace"), "_at": time.time()}
        except Exception:
            pass
    if time.time() - STATE.lte_at > 10:
        STATE.lte = lte_status()
        STATE.lte_at = time.time()

    now = time.time()
    lines = []
    for w in data.get("getNetwork") or []:
        i = int(w.get("ID", 0))
        cap = LINES.get(i, {"name": f"WAN{i}", "kind": "", "down": 0, "up": 0})
        down = mbps_from_kbs(kbs(w.get("wanDownFlux")))
        up = mbps_from_kbs(kbs(w.get("wanUpFlux")))
        online = w.get("wanError") == "networked"
        run = STATE.busy_run.setdefault(i, {"down": 0, "up": 0})
        for k, v in (("down", down), ("up", up)):
            run[k] = run[k] + 1 if (cap[k] and v >= BUSY_SHARE * cap[k]) else 0
        lines.append({
            "id": i, "name": lte_name() if i == 3 else cap["name"], "kind": cap["kind"], "online": online,
            "adminUrl": admin_url(i),
            "status": w.get("wanError") or w.get("wanStatus") or "unknown",
            "down": round(down, 2), "up": round(up, 2),
            "capDown": cap["down"], "capUp": cap["up"],
            "busyDown": run["down"] >= BUSY_SAMPLES, "busyUp": run["up"] >= BUSY_SAMPLES,
        })

    clients = []
    offline = []
    for c in data.get("getQosUserList") or []:
        if int(c.get("hostOnlineStatus", 0)) != 1:
            mac = (c.get("hostMAC") or "").upper()
            offline.append({
                "name": c.get("hostRemark") or INFRA.get(mac) or c.get("hostName") or "Unknown",
                "ip": c.get("hostIP"), "mac": mac, "kind": classify(c),
                "band": band(int(c.get("hostConnectType") or 0)), "online": False,
                "down": 0, "up": 0, "totalMB": round(float(c.get("hostDownloadSum") or 0) / 1024, 1),
                "sessions": 0, "onlineMin": 0, "hog": False,
            })
            continue
        kind = classify(c)
        up = mbps_from_kbs(float(c.get("hostUploadSpeed") or 0))
        down = mbps_from_kbs(float(c.get("hostDownloadSpeed") or 0))
        mac = (c.get("hostMAC") or "").upper()
        run = STATE.hog_run.get(mac, 0)
        run = run + 1 if up >= HOG_SHARE * 5.0 else 0  # 3 Mbps = 60% of a typical 5 Mbps DSL upload
        STATE.hog_run[mac] = run
        clients.append({
            "name": c.get("hostRemark") or INFRA.get(mac) or c.get("hostName") or "Unknown",
            "ip": c.get("hostIP"), "mac": mac, "kind": kind,
            "band": band(int(c.get("hostConnectType") or 0)),
            "down": round(down, 2), "up": round(up, 2),
            "totalMB": round(float(c.get("hostDownloadSum") or 0) / 1024, 1),
            "sessions": int(c.get("hostConnectCount") or 0),
            "onlineMin": int(c.get("onlineTime") or 0),
            "hog": run >= BUSY_SAMPLES, "online": True,
            "pinLine": PINS.get((c.get("hostIP") or "").upper()) or PINS.get(mac),
        })
    clients.sort(key=lambda c: c["down"] + c["up"], reverse=True)
    offline.sort(key=lambda c: c["name"].lower())

    totals = {
        "down": round(sum(l["down"] for l in lines), 2),
        "up": round(sum(l["up"] for l in lines), 2),
        "capDown": sum(l["capDown"] for l in lines if l["online"]),
        "capUp": sum(l["capUp"] for l in lines if l["online"]),
    }
    point = {"t": int(now), "lines": {l["id"]: [l["down"], l["up"]] for l in lines},
             "down": totals["down"], "up": totals["up"]}

    problems = []
    for l in lines:
        if not l["online"]:
            problems.append({"kind": "line-down", "line": l["id"], "text": f"{l['name']} offline"})
        elif l["busyUp"]:
            problems.append({"kind": "line-busy", "line": l["id"], "dir": "up", "text": f"{l['name']} upload full"})
        elif l["busyDown"]:
            problems.append({"kind": "line-busy", "line": l["id"], "dir": "down", "text": f"{l['name']} download full"})
    for c in clients:
        if c["hog"]:
            problems.append({"kind": "hog", "mac": c["mac"], "text": f"{c['name']} uploading {c['up']:.1f} Mbps"})
    fb = STATE.lte
    rsrp, rsrq, sinr = db_value(fb.get("rsrp")), db_value(fb.get("rsrq")), db_value(fb.get("sinr"))
    if fb.get("SignalIcon") and fb["SignalIcon"].isdigit() and int(fb["SignalIcon"]) <= 2:
        problems.append({"kind": "signal", "line": 3, "text": f"{lte_name()} signal {fb['SignalIcon']}/5"})
    poor = (rsrp is not None and rsrp < -100) or (sinr is not None and sinr < 0)
    STATE.poor_since = (STATE.poor_since or now) if poor else None   # 4G signal swings: flag only if poor for 60 s
    if poor and now - STATE.poor_since >= 60:
        problems.append({"kind": "signal", "line": 3, "text": f"{lte_name()} poor 4G signal for {int((now - STATE.poor_since) // 60)} min (RSRP {rsrp:g} dBm, SINR {sinr:g} dB)"})
    # Traffic the 4G router carries that never passed through the W30E (a device plugged into the 4G router).
    fb_up = int(fb["CurrentUploadRate"]) * 8 / 1e6 if fb.get("CurrentUploadRate", "").isdigit() else None
    fb_down = int(fb["CurrentDownloadRate"]) * 8 / 1e6 if fb.get("CurrentDownloadRate", "").isdigit() else None
    for lid, d in list(STATE.isp.items()):
        name = LINES.get(lid, {}).get("name", f"WAN{lid}")
        if d.get("status") and d["status"] != "Up":
            problems.append({"kind": "dsl-down", "line": lid, "text": f"{name} DSL not synced"})
        elif d.get("snrDown") is not None and d["snrDown"] < LOW_SNR_DB:
            problems.append({"kind": "dsl-snr", "line": lid, "text": f"{name} noise margin {d['snrDown']} dB"})
        elif d.get("upSeconds") is not None and d["upSeconds"] < 600:
            problems.append({"kind": "dsl-resync", "line": lid, "text": f"{name} resynced {d['upSeconds'] // 60} min ago"})
    w3 = next((l for l in lines if l["id"] == 3), None)
    bypass_up = max(0.0, fb_up - w3["up"]) if (fb_up is not None and w3) else None
    STATE.bypass_run = STATE.bypass_run + 1 if (bypass_up or 0) >= 2.0 else 0
    if STATE.bypass_run >= BUSY_SAMPLES:
        problems.append({"kind": "bypass", "line": 3, "text": f"{lte_name()} upload {bypass_up:.1f} Mbps not via W30E"})

    sysst = data.get("getSystemStatus") or {}
    snap = {
        "updatedAt": int(now),
        "pollSeconds": POLL_S,
        "router": {**{k: v for k, v in STATE.router_info.items() if not k.startswith("_")},
                   "uptime": sysst.get("runTime"), "host": ROUTER},
        "lines": lines, "totals": totals, "clients": clients, "offline": offline, "problems": problems,
        "isp": {str(k): v for k, v in STATE.isp.items()},
        "counts": {
            "online": len(clients),
            "office": sum(1 for c in clients if c["kind"] == "office"),
            "vip": sum(1 for c in clients if c["kind"] == "vip"),
            "guest": sum(1 for c in clients if c["kind"] == "guest"),
            "infra": sum(1 for c in clients if c["kind"] == "infra"),
            "wired": sum(1 for c in clients if c["band"] == "wired"),
            "g24": sum(1 for c in clients if c["band"] == "2.4 GHz"),
            "g5": sum(1 for c in clients if c["band"] == "5 GHz"),
        },
        "lte": {
            "connected": fb.get("ConnectionStatus") == "901" if fb else None,
            "signal": int(fb["SignalIcon"]) if fb.get("SignalIcon", "").isdigit() else None,
            "signalMax": int(fb["maxsignal"]) if fb.get("maxsignal", "").isdigit() else 5,
            "sessionUpGB": round(int(fb["CurrentUpload"]) / 1e9, 2) if fb.get("CurrentUpload", "").isdigit() else None,
            "sessionDownGB": round(int(fb["CurrentDownload"]) / 1e9, 2) if fb.get("CurrentDownload", "").isdigit() else None,
            "up": round(fb_up, 2) if fb_up is not None else None,
            "down": round(fb_down, 2) if fb_down is not None else None,
            "bypassUp": round(bypass_up, 2) if bypass_up is not None else None,
            "rsrp": rsrp, "rsrq": rsrq, "sinr": sinr,
            "monthDownGB": gb(fb.get("CurrentMonthDownload")), "monthUpGB": gb(fb.get("CurrentMonthUpload")),
            "monthSince": fb.get("MonthLastClearTime"),
        },
        "limits": {"officeUpMbps": OFFICE_UP_LIMIT_MBPS, "vipRange": f"{LAN_PREFIX}{VIP_RANGE[0]}–{VIP_RANGE[1]}" if VIP_RANGE else None},
    }
    with STATE.lock:
        STATE.history.append(point)
        STATE.snapshot = snap
        STATE.error = None
        STATE.error_since = None


def we_poller():
    """Every DSL_POLL_S: log in to each DSL router, read its DSL page, log out.
    A rejected saved password is not retried until it changes (no lockouts)."""
    import secret_store
    import dsl_router
    routers, bad = {}, {}
    while True:
        STATE.lan_ip = lan_ip()   # the office link follows the PC if its address changes
        for lid, (host, name) in DSL_ROUTERS.items():
            pw = secret_store.load(name)
            if not pw:
                STATE.isp[lid] = {"error": "no password saved", "at": int(time.time())}
                continue
            if bad.get(lid) == pw:
                continue
            r = routers.get(lid)
            if r is None or r._pw != pw:
                r = routers[lid] = dsl_router.DSLRouter(host, pw)
            try:
                d = r.dsl()
                d.update({"at": int(time.time()), "error": None})
                STATE.isp[lid] = d
            except dsl_router.DSLLoginFailed as e:
                prev = STATE.isp.get(lid, {})
                STATE.isp[lid] = {**prev, "error": str(e), "errorAt": int(time.time())}
                if "wrong password" in str(e):
                    bad[lid] = pw
                    log(f"{host}: saved password rejected - not retrying until it is updated")
            except Exception as e:
                prev = STATE.isp.get(lid, {})
                STATE.isp[lid] = {**prev, "error": f"unreachable ({e.__class__.__name__})", "errorAt": int(time.time())}
            finally:
                r.logout()
        time.sleep(DSL_POLL_S)


def ensure_we_passwords(gui):
    """At start-up: check each saved DSL router password still works. A missing password, or one the
    router now rejects (it was changed), is asked for once, checked and saved encrypted."""
    import secret_store
    import dsl_router
    for lid, (host, name) in DSL_ROUTERS.items():
        label = LINES[lid]["name"]
        saved = secret_store.load(name)
        changed = False
        if saved:
            r = dsl_router.DSLRouter(host, saved)
            try:
                r.login()
                continue                      # still valid
            except dsl_router.DSLLoginFailed as e:
                if "wrong password" not in str(e):
                    continue                  # router busy/unreachable: keep the saved password
                secret_store.forget(name)
                changed = True
                log(f"{label}: saved password rejected (changed?) - asking for the new one")
            except Exception:
                continue                      # unreachable now: keep it, try later
            finally:
                r.logout()
        prompt = (f"The saved {label} password didn't work (changed, or someone is logged in to {label} right now).\n" if changed else "") + \
                 f"{label} router admin password ({host}).\nLeave empty to skip the live line speed for {label}."
        pw = _ask_password(prompt, gui, f"{label} ({host}) admin password, Enter to skip: ", f"{name.upper()}_PASSWORD")
        if not pw:
            continue
        r = dsl_router.DSLRouter(host, pw)
        try:
            r.login()
            secret_store.save(pw, name)
            log(f"{label} password saved (encrypted)")
        except Exception as e:
            log(f"{label}: could not log in ({e})")
            if gui:
                _gui_error(f"{label}: could not log in ({e}).\nThe dashboard runs without its line speed. It will ask again next start.")
        finally:
            r.logout()


SESSION_RENEW_S = int(os.environ.get("DASH_RENEW_S", 19 * 60))   # the W30E ends every admin session 20 minutes after login


def renew_session(router, why):
    """Log in again. Only called when the old session ended by itself (20-minute limit),
    never to take the W30E back from someone who logged in to its admin page."""
    try:
        router.login()
        log(f"W30E session renewed ({why})")
        return True
    except LoginFailed as e:
        log(f"W30E session renewal failed: {e}")
        return False


def poller(router):
    while True:
        if STATE.paused:
            STATE.resume.wait()
            STATE.resume.clear()
            try:
                router.login()
                with STATE.lock:
                    STATE.paused = False
                    STATE.error = None
            except LoginFailed as e:
                with STATE.lock:
                    STATE.error = f"login: {e}"
                log(f"resume failed: {e}")
                time.sleep(POLL_S)
                continue
        try:
            # Renew just before the 20-minute limit: nobody else can have the session at this
            # point (if they had, the last poll would have failed and we would be paused).
            if router.last_login and time.time() - router.last_login >= SESSION_RENEW_S:
                renew_session(router, "it expires after 20 minutes")
            poll_once(router)
        except SessionLost:
            # Lost right at the 20-minute limit = it simply expired: log in again.
            # Lost earlier = someone opened the W30E admin page: wait for Resume.
            if router.last_login and time.time() - router.last_login >= SESSION_RENEW_S - 30 and renew_session(router, "expired"):
                continue
            with STATE.lock:
                STATE.paused = True
            log("W30E session taken by another login - paused until Resume")
            continue
        except LoginFailed as e:
            with STATE.lock:
                STATE.error = f"login: {e}"
                STATE.error_since = STATE.error_since or time.time()
            log(f"login problem: {e}")
        except Exception as e:
            with STATE.lock:
                STATE.error = f"router unreachable ({e.__class__.__name__})"
                STATE.error_since = STATE.error_since or time.time()
            log(f"poll failed: {e.__class__.__name__}: {e}")
        time.sleep(POLL_S)


import ipaddress
import socket

BIND = os.environ.get("DASH_BIND", "0.0.0.0")                  # listen on the office network too
OFFICE_NET = ipaddress.ip_network(os.environ.get("DASH_ALLOW") or CONFIG.get("allow") or LAN_PREFIX + "0/24")  # who may view
# Who may stop, resume and rename besides the machine the dashboard runs on. Empty by default. On a
# phone or server nobody sits at that machine, so list your own PC here: DASH_ADMIN=192.168.1.251
ADMIN_NETS = [ipaddress.ip_network(x.strip(), strict=False)
              for x in (os.environ.get("DASH_ADMIN") or ",".join(CONFIG.get("admin", []))).split(",") if x.strip()]


def lan_ip():
    """This PC's address on the office network (the route towards the W30E)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((ROUTER, 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _client(self):
        ip = self.client_address[0].replace("::ffff:", "")
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return "denied"
        if addr.is_loopback or any(addr in n for n in ADMIN_NETS):
            return "local"          # may stop, resume and rename
        return "remote" if addr in OFFICE_NET else "denied"

    def handle_one_request(self):
        # Office network only: guests (192.168.168.x) and anything else are refused.
        try:
            super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError):
            pass

    def parse_request(self):
        ok = super().parse_request()
        if ok and self._client() == "denied":
            self._send(403, b"Multi-WAN dashboard: local network only", "text/plain")
            return False
        return ok

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/favicon.ico" and (HERE / "dashboard.ico").exists():
            self._send(200, (HERE / "dashboard.ico").read_bytes(), "image/x-icon")
        elif self.path.startswith("/api/state"):
            with STATE.lock:
                if STATE.snapshot and STATE.snapshot.get("demo"):
                    STATE.snapshot["updatedAt"] = int(time.time())  # sample data never goes stale
                ip = self.client_address[0]
                if ip in ("127.0.0.1", "::1"):
                    ip = STATE.lan_ip       # the dashboard PC itself: its office address
                body = {"snapshot": with_labels(STATE.snapshot, ip), "error": STATE.error,
                        "errorSince": STATE.error_since, "history": list(STATE.history),
                        "paused": STATE.paused, "lineMeta": LINES, "now": int(time.time()),
                        "viewer": self._client(),
                        "lanUrl": f"http://{STATE.lan_ip}:{PORT}" if STATE.lan_ip and BIND != "127.0.0.1" else None}
            self._send(200, json.dumps(body).encode(), "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        # Stop / Resume only from this PC; other office PCs get a view-only dashboard.
        if self._client() != "local":
            self._send(403, b"Only the dashboard PC can do this", "text/plain")
            return
        if self.path == "/api/resume":
            STATE.resume.set()
            self._send(200, b'{"ok":true}', "application/json")
        elif self.path == "/api/device":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
                mac = str(req.get("mac", "")).upper()
                name = " ".join(str(req.get("name", "")).split())[:40]
                dtype = str(req.get("type", ""))
                if not _MAC_RE.match(mac):
                    raise ValueError("bad MAC")
                pin = False                      # a request without "pin" keeps the saved one
                if "pin" in req:
                    raw = req.get("pin")
                    pin = None if raw in (None, "", 0, "0") else int(raw)
                    if pin is not None and pin not in LINES:
                        raise ValueError("unknown line")
                LABELS.set(mac, name, dtype, pin)
            except (ValueError, TypeError, OSError):
                self._send(400, b'{"ok":false}', "application/json")
                return
            self._send(200, b'{"ok":true}', "application/json")
        elif self.path == "/api/stop" and SERVER is not None:
            self._send(200, b'{"ok":true}', "application/json")
            threading.Thread(target=SERVER.shutdown, daemon=True).start()
        else:
            self._send(404, b"not found", "text/plain")


def demo_state():
    """Fixed sample data that triggers every problem rule. Known answers (for QA):
    download 28.5 Mbps, upload 6.6 Mbps, capacity 37 / 14 (WAN 2 offline), 12 online
    (office 7, VIP 1, guest 2, infra 2), top user Finance-Laptop 9.8 Mbps down.
    Problems: WAN 2 offline, WAN 1 upload full, Ahmed-PC uploading 4.2 Mbps,
    4G upload 7.4 Mbps not via W30E."""
    import math
    now = int(time.time())
    lines = [
        {"id": 1, "name": "WAN 1", "kind": "VDSL", "online": True, "status": "networked", "down": 22.4, "up": 4.6,
         "capDown": 27.0, "capUp": 5.0, "busyDown": False, "busyUp": True},
        {"id": 2, "name": "WAN 2", "kind": "VDSL", "online": False, "status": "disconnected", "down": 0.0, "up": 0.0,
         "capDown": 26.0, "capUp": 5.0, "busyDown": False, "busyUp": False},
        {"id": 3, "name": "4G", "kind": "4G", "online": True, "status": "networked", "down": 6.1, "up": 2.0,
         "capDown": 10.0, "capUp": 9.0, "busyDown": False, "busyUp": False},
    ]
    for l in lines:
        l["adminUrl"] = admin_url(l["id"])
    def c(name, ip, kind, band, down, up, total, sess, mins, hog=False):
        return {"name": name, "ip": ip, "mac": "02:00:00:00:00:%02X" % last_octet(ip), "kind": kind, "band": band,
                "down": down, "up": up, "totalMB": total, "sessions": sess, "onlineMin": mins, "hog": hog,
                "pinLine": PINS.get(ip.upper())}
    clients = [
        c("Finance-Laptop", "192.168.1.34", "office", "5 GHz", 9.8, 0.4, 1840.2, 212, 245),
        c("Ahmed-PC", "192.168.1.58", "office", "wired", 3.1, 4.2, 920.5, 340, 390, hog=True),
        c("Meeting-Room", "192.168.1.240", "vip", "5 GHz", 6.2, 0.9, 1220.0, 96, 75),
        c("Reception-iPad", "192.168.1.88", "office", "5 GHz", 2.7, 0.3, 310.4, 44, 410),
        c("Galaxy-Guest", "192.168.168.152", "guest", "2.4 GHz", 2.4, 0.2, 155.1, 67, 136),
        c("Sara-iPhone", "192.168.1.120", "office", "5 GHz", 1.9, 0.3, 240.9, 58, 200),
        c("DESKTOP-4F2K9QA", "192.168.1.3", "office", "wired", 1.2, 0.2, 512.0, 57, 480),
        c("Guest-Phone-07", "192.168.168.93", "guest", "2.4 GHz", 0.8, 0.1, 37.0, 22, 55),
        c("Design-MacBook", "192.168.1.20", "office", "5 GHz", 0.3, 0.0, 80.3, 83, 300),
        c("HP-Printer", "192.168.1.150", "office", "2.4 GHz", 0.1, 0.0, 2.0, 3, 900),
        c("Lobby camera", "192.168.1.220", "infra", "wired", 0.0, 0.0, 0.3, 7, 900),
        c("Hall AP", "192.168.1.95", "infra", "wired", 0.0, 0.0, 0.9, 6, 900),
    ]
    history = []
    for k in range(HISTORY_POINTS):
        t = now - (HISTORY_POINTS - 1 - k) * POLL_S
        w = k / HISTORY_POINTS
        d1 = round(14 + 8 * math.sin(k / 40) + 6 * w, 1)
        u1 = round(2.5 + 1.8 * w + 0.4 * math.sin(k / 9), 1)
        d2 = round(12 + 6 * math.sin(k / 33), 1) if k < 600 else 0.0
        u2 = round(1.5 + 0.6 * math.sin(k / 17), 1) if k < 600 else 0.0
        d3 = round(3 + 2 * math.sin(k / 25) + 3 * (k >= 600), 1)
        u3 = round(1 + 0.6 * math.sin(k / 21), 1)
        history.append({"t": t, "lines": {1: [d1, u1], 2: [d2, u2], 3: [d3, u3]},
                        "down": round(d1 + d2 + d3, 1), "up": round(u1 + u2 + u3, 1)})
    history[-1] = {"t": now, "lines": {1: [22.4, 4.6], 2: [0.0, 0.0], 3: [6.1, 2.0]}, "down": 28.5, "up": 6.6}
    snap = {
        "updatedAt": now, "pollSeconds": POLL_S, "demo": True,
        "router": {"model": "W30EV2.0", "firmware": "V16.01.0.1(5042)", "place": "Front desk", "uptime": "5h12m40s", "host": ROUTER},
        "lines": lines,
        "totals": {"down": 28.5, "up": 6.6, "capDown": 37.0, "capUp": 14.0},
        "clients": clients,
        "offline": [
            {"name": "DESKTOP-7QX1M3B", "ip": "192.168.1.245", "mac": "02:00:00:00:01:01", "kind": "office", "band": "wired",
             "online": False, "down": 0, "up": 0, "totalMB": 410.0, "sessions": 0, "onlineMin": 0, "hog": False},
            {"name": "Phone-Android-02", "ip": "192.168.1.175", "mac": "02:00:00:00:01:02", "kind": "office", "band": "2.4 GHz",
             "online": False, "down": 0, "up": 0, "totalMB": 12.4, "sessions": 0, "onlineMin": 0, "hog": False},
            {"name": "Guest-Phone-03", "ip": "192.168.168.121", "mac": "02:00:00:00:01:03", "kind": "guest", "band": "2.4 GHz",
             "online": False, "down": 0, "up": 0, "totalMB": 0.8, "sessions": 0, "onlineMin": 0, "hog": False},
        ],
        "problems": [
            {"kind": "line-down", "line": 2, "text": "WAN 2 offline"},
            {"kind": "line-busy", "line": 1, "dir": "up", "text": "WAN 1 upload full"},
            {"kind": "hog", "mac": clients[1]["mac"], "text": "Ahmed-PC uploading 4.2 Mbps"},
            {"kind": "bypass", "line": 3, "text": "4G upload 7.4 Mbps not via W30E"},
        ],
        "counts": {"online": 12, "office": 7, "vip": 1, "guest": 2, "infra": 2, "wired": 4, "g24": 3, "g5": 5},
        "isp": {
            "1": {"status": "Up", "syncDown": 40.96, "syncUp": 5.12, "maxDown": 43.02, "maxUp": 10.4, "snrDown": 6.9,
                  "snrUp": 11.8, "attnDown": 17.4, "attnUp": 6.8, "standard": "G.993.2_Annex_B", "mode": "VDSL2",
                  "upSeconds": 74151, "at": now - 20, "error": None},
            "2": {"status": "NoSignal", "syncDown": 0, "syncUp": 0, "maxDown": 0, "maxUp": 0, "snrDown": None,
                  "snrUp": None, "attnDown": None, "attnUp": None, "standard": "", "mode": "VDSL2",
                  "upSeconds": 0, "at": now - 35, "error": None},
        },
        "lte": {"connected": True, "signal": 4, "signalMax": 5, "sessionUpGB": 8.58, "sessionDownGB": 6.84,
                   "up": 9.4, "down": 6.3, "bypassUp": 7.4, "rsrp": -75.0, "rsrq": -8.0, "sinr": 7.0,
                   "monthDownGB": 0.96, "monthUpGB": 0.08, "monthSince": "2026-11-1"},
        "limits": {"officeUpMbps": OFFICE_UP_LIMIT_MBPS, "vipRange": f"{LAN_PREFIX}{VIP_RANGE[0]}–{VIP_RANGE[1]}" if VIP_RANGE else None},
    }
    with STATE.lock:
        STATE.snapshot = snap
        STATE.history.extend(history)


def _ask_password(gui_message, gui, console_prompt, env_name):
    """Ask for a password: a small window (desktop shortcut), or the console. With neither (a
    background service on a phone or server) nothing can be asked, so say how to give it instead."""
    if gui:
        return _gui_password(gui_message)
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass(console_prompt)
    log(f"no password and no terminal to ask in: run `python3 collector.py` once in a terminal "
        f"to save it, or set {env_name}")
    return None


def _gui_password(message):
    """Small password window, used when there is no console (desktop shortcut)."""
    import tkinter as tk
    from tkinter import simpledialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    pw = simpledialog.askstring("Multi-WAN dashboard", message, show="•", parent=root)
    root.destroy()
    return pw


def _gui_error(message):
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    messagebox.showerror("Multi-WAN dashboard", message, parent=root)
    root.destroy()


def connect(gui=False):
    """Log in to the W30E. Password order: W30E_PASSWORD env var, then the encrypted saved
    file, then a prompt. A password typed at the prompt is saved (encrypted) after it works.
    A saved password the router rejects is deleted and the user is asked again.
    At most 3 attempts, so the router is never hammered."""
    import secret_store
    source = None
    password = os.environ.get("W30E_PASSWORD")
    if password:
        source = "env"
    else:
        password = secret_store.load()
        source = "saved" if password else None
    message = f"W30E admin password ({ROUTER}):"
    for attempt in range(3):
        if not password:
            password = _ask_password(message, gui, f"W30E admin password for {ROUTER}: ", "W30E_PASSWORD")
            source = "typed"
            if not password:
                return None  # cancelled
        router = W30E(ROUTER, password)
        try:
            router.login()
        except LoginFailed as e:
            log(f"could not log in: {e}")
            if "wrong password" in str(e):
                if source == "saved":
                    secret_store.forget()
                    log("saved password no longer works - removed it")
                password = None
                message = f"Wrong password. W30E admin password ({ROUTER}):"
                continue
            if gui:
                _gui_error(f"Can't reach the W30E at {ROUTER}.\n\nCheck that this PC is on the office network, then open the dashboard again.")
            return None
        if source == "typed":
            try:
                secret_store.save(password)
                log(f"password saved in {secret_store.SECRET_FILE}" +
                    (" (encrypted for this Windows user)" if os.name == "nt" else " (readable only by this user)"))
            except OSError as e:
                log(f"could not save the password: {e}")
        return router
    if gui:
        _gui_error("Three wrong passwords. Open the dashboard again to retry.")
    return None


SERVER = None


def main(gui=False):
    global SERVER
    if "--demo" in sys.argv:
        demo_state()
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        log(f"DEMO dashboard (sample data) on http://127.0.0.1:{PORT}")
        server.serve_forever()
        return
    if "--forget-password" in sys.argv:
        # --forget-password            -> W30E only
        # --forget-password dsl1 / dsl2  -> that DSL router
        # --forget-password all        -> all three
        import secret_store
        i = sys.argv.index("--forget-password")
        which = sys.argv[i + 1].lower() if len(sys.argv) > i + 1 else "w30e"
        names = ["w30e"] + [n for _, n in DSL_ROUTERS.values()] if which == "all" else [which]
        for n in names:
            secret_store.forget(n)
            log(f"saved password removed: {n}")
        return
    router = connect(gui=gui)
    if router is None:
        if not gui:
            sys.exit(1)
        return

    if "--check" in sys.argv:
        poll_once(router)
        s = STATE.snapshot
        print(json.dumps({
            "router": s["router"], "lines": s["lines"], "totals": s["totals"],
            "counts": s["counts"], "lte": s["lte"], "problems": s["problems"],
            "topClients": s["clients"][:5],
        }, indent=2))
        return

    ensure_we_passwords(gui)
    threading.Thread(target=poller, args=(router,), daemon=True).start()
    threading.Thread(target=we_poller, daemon=True).start()
    STATE.lan_ip = lan_ip()
    SERVER = ThreadingHTTPServer((BIND, PORT), Handler)
    log(f"dashboard on http://127.0.0.1:{PORT}" + (f" and http://{STATE.lan_ip}:{PORT} (office network {OFFICE_NET})" if BIND != "127.0.0.1" and STATE.lan_ip else "")
        + "  (Ctrl+C or the Stop button to stop)")
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        pass
    log("dashboard stopped")


if __name__ == "__main__":
    main()
