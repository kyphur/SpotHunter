"""Free callsign lookups: callook.info (US, no account), POTA profiles, HamQTH (worldwide, free account)."""

import logging
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

from .util import base_call, grid_to_latlon, http_get, is_us_call

log = logging.getLogger(__name__)

CACHE_SECONDS = 7 * 24 * 3600
MISS_SECONDS = 6 * 3600
HAMQTH_NS = "{https://www.hamqth.com}"
QRZ_NS = "{http://xmldata.qrz.com}"
QRZ_URL = "https://xmldata.qrz.com/xml/current/"


def _title(name):
    """'WELLS, JOSHUA D' -> 'Joshua D Wells'; 'JOHN SMITH' -> 'John Smith'."""
    name = (name or "").strip()
    if not name:
        return ""
    if "," in name:
        last, first = [p.strip() for p in name.split(",", 1)]
        name = f"{first} {last}"
    if name.isupper() or name.islower():
        name = " ".join(w.capitalize() for w in name.split())
    return name


class Lookup:
    def __init__(self, config, db):
        self.config = config
        self.db = db
        self._hamqth_session = None
        self._hamqth_time = 0
        self._hamqth_user = None
        self._qrz_key = None
        self._qrz_user = None
        self.qrz_status = ""
        self._lock = threading.Lock()

    def lookup(self, call, refresh=False):
        call = (call or "").upper().strip()
        if not call:
            return {}
        home = base_call(call)
        cached = None if refresh else self.db.cache_get(home, CACHE_SECONDS)
        if cached is not None:
            if cached.get("found") or time.time() - cached.get("_t", 0) < MISS_SECONDS:
                cached["cached"] = True
                return cached

        result = {"call": home, "found": False, "name": "", "qth": "", "state": "", "country": "",
                  "grid": "", "lat": None, "lon": None, "sources": [], "_t": time.time()}
        opts = self.config.get("lookup")

        if opts.get("qrz_user") and opts.get("qrz_password"):
            self._try(self._qrz, home, result)
        if opts.get("use_callook", True) and is_us_call(home) and not result["name"]:
            self._try(self._callook, home, result)
        if opts.get("hamqth_user") and opts.get("hamqth_password") and not result["name"]:
            self._try(self._hamqth, home, result)
        if opts.get("use_hamdb", True) and not result["name"]:
            self._try(self._hamdb, home, result)
        if opts.get("use_pota_profile", True) and (not result["name"] or not result["qth"]):
            self._try(self._pota_profile, home, result)

        if result["grid"] and result["lat"] is None:
            ll = grid_to_latlon(result["grid"])
            if ll:
                result["lat"], result["lon"] = ll
        result["found"] = bool(result["name"] or result["qth"])
        self.db.cache_put(home, result)
        return result

    @staticmethod
    def _try(fn, call, result):
        try:
            fn(call, result)
        except Exception as e:
            log.info("lookup %s via %s failed: %s", call, fn.__name__, e)

    @staticmethod
    def _fill(result, **kw):
        for k, v in kw.items():
            if v not in (None, "") and not result.get(k):
                result[k] = v

    def _callook(self, call, result):
        d = http_get(f"https://callook.info/{urllib.parse.quote(call)}/json", timeout=10)
        if d.get("status") != "VALID":
            return
        loc = d.get("location") or {}
        addr = d.get("address") or {}
        line2 = addr.get("line2") or ""
        state = ""
        parts = line2.replace(",", " ").split()
        if len(parts) >= 2 and len(parts[-2]) == 2:
            state = parts[-2]
        city = line2.split(",")[0].strip().title() if "," in line2 else ""
        lat = loc.get("latitude")
        lon = loc.get("longitude")
        self._fill(result, name=_title(d.get("name")), qth=f"{city}, {state}".strip(", "), state=state,
                   country="United States", grid=loc.get("gridsquare") or "",
                   lat=float(lat) if lat else None, lon=float(lon) if lon else None)
        result["sources"].append("callook.info")
        if d.get("type") == "CLUB":
            result["club"] = True

    def _hamdb(self, call, result):
        """hamdb.org: free, no account. Covers the US and Canada."""
        d = http_get(f"https://api.hamdb.org/v1/{urllib.parse.quote(call, safe='')}/json/SpotHunter", timeout=10)
        c = ((d or {}).get("hamdb") or {}).get("callsign") or {}
        if not c.get("call") or c.get("call") == "NOT_FOUND":
            return

        def v(k):
            x = (c.get(k) or "").strip()
            return "" if x == "NOT_FOUND" else x

        name = " ".join(p for p in (v("fname"), v("mi"), v("name")) if p)
        city, state = v("addr2").title(), v("state")
        lat, lon = v("lat"), v("lon")
        self._fill(result, name=_title(name), qth=", ".join(p for p in (city, state) if p), state=state,
                   country=v("country"), grid=v("grid"),
                   lat=float(lat) if lat else None, lon=float(lon) if lon else None)
        result["sources"].append("hamdb.org")

    def _pota_profile(self, call, result):
        d = http_get(f"https://api.pota.app/stats/user/{urllib.parse.quote(call)}", timeout=10)
        if not isinstance(d, dict) or not d.get("callsign"):
            return
        self._fill(result, name=_title(d.get("name")), qth=d.get("qth") or "")
        act = d.get("activator") or {}
        result["pota"] = {"activations": act.get("activations"), "parks": act.get("parks"),
                          "qsos": act.get("qsos"), "hunted_parks": (d.get("hunter") or {}).get("parks")}
        result["sources"].append("POTA profile")

    # ---- QRZ.com (your own QRZ username and password) ---------------------
    def _qrz_get(self, params):
        q = urllib.parse.urlencode(dict(params, agent="SpotHunter"))
        root = ET.fromstring(http_get(f"{QRZ_URL}?{q}", timeout=10, as_json=False))
        sess = root.find(f"{QRZ_NS}Session")
        return root, sess

    def qrz_login(self):
        """Log in and return the session key. Also notes whether the account has an XML subscription."""
        opts = self.config.get("lookup")
        user = opts.get("qrz_user")
        with self._lock:
            if self._qrz_key and self._qrz_user == user:
                return self._qrz_key
            _, sess = self._qrz_get({"username": user, "password": opts.get("qrz_password")})
            key = sess.findtext(f"{QRZ_NS}Key") if sess is not None else None
            if not key:
                err = (sess.findtext(f"{QRZ_NS}Error") if sess is not None else "") or "no session"
                self.qrz_status = f"QRZ login failed: {err.strip()}"
                raise RuntimeError(self.qrz_status)
            sub = (sess.findtext(f"{QRZ_NS}SubExp") or "").strip()
            self.qrz_status = ("QRZ: logged in, no XML subscription (QRZ only gives limited details)"
                               if "non-subscriber" in sub.lower() else f"QRZ: logged in, XML subscription until {sub}")
            self._qrz_key, self._qrz_user = key, user
            return key

    def qrz_reset(self):
        self._qrz_key = None
        self.qrz_status = ""

    def _qrz(self, call, result, retry=True):
        key = self.qrz_login()
        root, sess = self._qrz_get({"s": key, "callsign": call})
        err = (sess.findtext(f"{QRZ_NS}Error") or "") if sess is not None else ""
        if retry and ("session" in err.lower() or "key" in err.lower()):
            self._qrz_key = None
            return self._qrz(call, result, retry=False)
        c = root.find(f"{QRZ_NS}Callsign")
        if c is None:
            return

        def g(tag):
            return (c.findtext(f"{QRZ_NS}{tag}") or "").strip()

        name = " ".join(p for p in (g("fname"), g("name")) if p)
        state = g("state")
        city = g("addr2")
        qth = f"{city}, {state}" if city and state and state not in city else city
        lat, lon = g("lat"), g("lon")
        self._fill(result, name=_title(name), qth=qth, state=state, country=g("country"), grid=g("grid"),
                   lat=float(lat) if lat else None, lon=float(lon) if lon else None)
        if g("nickname"):
            result["nickname"] = g("nickname")
        result["sources"].append("QRZ")

    def _hamqth_login(self):
        opts = self.config.get("lookup")
        user = opts.get("hamqth_user")
        with self._lock:
            if self._hamqth_session and self._hamqth_user == user and time.time() - self._hamqth_time < 50 * 60:
                return self._hamqth_session
            q = urllib.parse.urlencode({"u": user, "p": opts.get("hamqth_password")})
            root = ET.fromstring(http_get(f"https://www.hamqth.com/xml.php?{q}", timeout=10, as_json=False))
            sess = root.find(f"{HAMQTH_NS}session")
            sid = sess.findtext(f"{HAMQTH_NS}session_id") if sess is not None else None
            if not sid:
                err = sess.findtext(f"{HAMQTH_NS}error") if sess is not None else "no session"
                raise RuntimeError(f"HamQTH login failed: {err}")
            self._hamqth_session, self._hamqth_time, self._hamqth_user = sid, time.time(), user
            return sid

    def _hamqth(self, call, result, retry=True):
        sid = self._hamqth_login()
        q = urllib.parse.urlencode({"id": sid, "callsign": call, "prg": "SpotHunter"})
        root = ET.fromstring(http_get(f"https://www.hamqth.com/xml.php?{q}", timeout=10, as_json=False))
        sess = root.find(f"{HAMQTH_NS}session")
        if retry and sess is not None and "expired" in (sess.findtext(f"{HAMQTH_NS}error") or "").lower():
            self._hamqth_session = None
            return self._hamqth(call, result, retry=False)
        s = root.find(f"{HAMQTH_NS}search")
        if s is None:
            return

        def g(tag):
            return (s.findtext(f"{HAMQTH_NS}{tag}") or "").strip()

        lat, lon = g("latitude"), g("longitude")
        state = g("us_state")
        qth = g("adr_city") or g("qth")
        if state and qth:
            qth = f"{qth}, {state}"
        self._fill(result, name=_title(g("adr_name") or g("nick")), qth=qth, state=state,
                   country=g("country"), grid=g("grid"),
                   lat=float(lat) if lat else None, lon=float(lon) if lon else None)
        result["sources"].append("HamQTH")
