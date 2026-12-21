"""Reads DSL line status from Huawei EchoLife DSL routers (tested on the DN8245V-56).

Read-only: logs in, opens the DSL information page, parses it, logs out.
Login (from the router's own login page): token from /asp/GetRandCount.asp, then
POST /login.cgi with UserName, PassWord=base64(password), Language, x.X_HW_Token.

Test:  python dsl_router.py 192.168.0.1   (asks for the password, prints the DSL figures)
"""
import base64
import re
import urllib.error
import ssl
import sys
import time
import urllib.parse
import urllib.request

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE  # the router uses a self-signed certificate on the LAN


class DSLLoginFailed(Exception):
    pass


class DSLRouter:
    def __init__(self, host, password, user="admin"):
        self.base = f"https://{host}"
        self.host = host
        self.user = user
        self._pw = password
        # The router keeps its session in one cookie literally named "Cookie"
        # ("Cookie=body:Language:english:id=-1" before login, "Cookie=sid=...:..." after).
        # Managed by hand: urllib's cookie jar and a fixed header would fight each other.
        self.cookie = "Cookie=body:Language:english:id=-1"
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_CTX))
        self.last_login = 0.0
        self.last_status = None

    def _open(self, path, data=None, timeout=8, referer=None):
        req = urllib.request.Request(self.base + path, data=data, headers={
            "User-Agent": "Mozilla/5.0 multiwan-dashboard", "Cookie": self.cookie,
            "Referer": referer or self.base + "/"})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                self.last_status = r.status
                self._take_cookie(r.headers)
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            self.last_status = e.code
            self._take_cookie(e.headers)
            if e.code in (401, 403):
                raise DSLLoginFailed(f"router answered {e.code} for {path}")
            raise

    def _take_cookie(self, headers):
        for h in headers.get_all("Set-Cookie") or []:
            first = h.split(";", 1)[0].strip()
            if first.startswith("Cookie="):
                self.cookie = first

    def login(self):
        if time.time() - self.last_login < 30:
            raise DSLLoginFailed("waiting before next login")
        self.last_login = time.time()
        self.cookie = "Cookie=body:Language:english:id=-1"
        token = self._open("/asp/GetRandCount.asp", data=b"").strip().lstrip("﻿")
        form = urllib.parse.urlencode({
            "UserName": self.user,
            "PassWord": base64.b64encode(self._pw.encode("utf-8")).decode(),
            "Language": "english",
            "x.X_HW_Token": token,
        }).encode()
        resp = self._open("/login.cgi", data=form, referer=self.base + "/")
        if "sid=" not in self.cookie:
            # No session cookie: the router rejected the login (its page says why).
            hint = re.search(r"(LoginFailed|UserNamePwd|lockt|locked|Locked)\w*", resp)
            raise DSLLoginFailed("wrong password or login refused" + (f" ({hint.group(0)})" if hint else ""))
        page = self._open("/index.asp")
        if 'id="txt_Password"' in page:
            raise DSLLoginFailed("wrong password or login refused")

    def _dsl_page(self):
        text = self._open("/html/ssmp/deviceinfo/dslinfo.asp")
        if "GetRandCount" in text or "txt_Password" in text:
            raise DSLLoginFailed("session expired")
        return text

    def dsl(self):
        """Returns a dict with the DSL figures (kbit/s and dB), or raises."""
        try:
            text = self._dsl_page()
        except DSLLoginFailed:
            self.login()
            text = self._dsl_page()
        return parse_dsl(text)

    def logout(self):
        try:
            self._open("/logout.cgi", data=b"RequestFile=html/logout.html")
        except Exception:
            pass


def _unescape(s):
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)


def parse_dsl(text):
    """The page holds: function DSLInfo(domain,Status,UpstreamCurrRate,...) and
    var DSLInfos = new Array(new DSLInfo("...","Up","5120","40959",...),null).
    Field names are read from the function's own parameter list, so a firmware that
    reorders them still parses. Rates are kbit/s; margins and attenuation are tenths of dB."""
    sig = re.search(r"function\s+DSLInfo\s*\(([^)]*)\)", text)
    data = re.search(r"new\s+DSLInfo\s*\((.*?)\)\s*,\s*null", text, re.S) or re.search(r"new\s+DSLInfo\s*\((.*?)\)\s*\)", text, re.S)
    if not sig or not data:
        raise ValueError("DSL data not found on the page")
    names = [n.strip() for n in sig.group(1).split(",")]
    vals = [_unescape(v) for v in re.findall(r'"([^"]*)"', data.group(1))]
    d = dict(zip(names, vals))

    def num(k, div=1.0):
        try:
            return round(float(d.get(k, "")) / div, 2)
        except ValueError:
            return None

    return {
        "status": d.get("Status"),                                # "Up" when synced
        "syncDown": num("DownstreamCurrRate", 1000),              # Mbps
        "syncUp": num("UpstreamCurrRate", 1000),
        "maxDown": num("DownstreamMaxRate", 1000),
        "maxUp": num("UpstreamMaxRate", 1000),
        "snrDown": num("DownstreamNoiseMargin", 10),              # dB
        "snrUp": num("UpstreamNoiseMargin", 10),
        "attnDown": num("DownstreamAttenuation", 10),
        "attnUp": num("UpstreamAttenuation", 10),
        "standard": d.get("StandardUsed"),
        "mode": d.get("ModulationType"),
        "upSeconds": int(d["ShowtimeStart"]) if d.get("ShowtimeStart", "").isdigit() else None,
    }


SECRET_NAMES = {"192.168.0.1": "dsl1", "192.168.2.1": "dsl2"}

if __name__ == "__main__":
    import getpass
    import secret_store
    host = sys.argv[1] if len(sys.argv) > 1 else "192.168.0.1"
    dump = sys.argv[2] if len(sys.argv) > 2 else None
    name = SECRET_NAMES.get(host, host)
    pw = secret_store.load(name)
    typed = pw is None
    if typed:
        pw = getpass.getpass(f"{host} admin password: ")
    r = DSLRouter(host, pw)
    try:
        r.login()
        print("login OK (session cookie received)")
        if typed:
            secret_store.save(pw, name)
            print(f"password saved encrypted as '{name}'")
        text = r._dsl_page()
        print("page bytes:", len(text))
        if dump:
            with open(dump, "w", encoding="utf-8") as f:
                f.write(text)
            print("page written to", dump)
        print("parsed:", parse_dsl(text))
    except DSLLoginFailed as e:
        print("login failed:", e)
        if not typed:
            secret_store.forget(name)
            print("saved password removed")
    finally:
        r.logout()
