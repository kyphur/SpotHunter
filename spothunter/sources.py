"""Spot sources: POTA, WWFF, DXSummit (polled) and the Reverse Beacon Network (telnet stream).

Every spot is turned into the same dictionary shape:
    id, source, call, freq_khz, band, mode, ref, ref_name, location,
    spotter, comment, time (ISO UTC), lat, lon, grid, qrt
"""

import logging
import re
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

from .util import CW_CONTEST_RE, band_for_khz, guess_mode_how, http_get, iso_utc, parse_utc, utc_now

log = logging.getLogger(__name__)

POTA_URL = "https://api.pota.app/spot/activator"
WWFF_URL = "https://spots.wwff.co/static/spots.json"
DXSUMMIT_URL = "http://www.dxsummit.fi/api/v1/spots?limit=300"
RBN_HOST, RBN_PORT = "telnet.reversebeacon.net", 7000


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _is_qrt(text):
    return bool(re.search(r"\bQRT\b", (text or "").upper()))


def fetch_pota():
    out = []
    for s in http_get(POTA_URL):
        khz = _f(s.get("frequency"))
        t = parse_utc(s.get("spotTime"))
        comment = s.get("comments") or ""
        out.append({
            "id": f"POTA-{s.get('spotId')}",
            "source": "POTA",
            "call": (s.get("activator") or "").upper(),
            "freq_khz": khz,
            "band": band_for_khz(khz),
            "mode": (s.get("mode") or "").upper(),
            "ref": s.get("reference") or "",
            "ref_name": s.get("name") or s.get("parkName") or "",
            "location": s.get("locationDesc") or "",
            "spotter": s.get("spotter") or "",
            "comment": comment,
            "time": iso_utc(t) if t else "",
            "lat": s.get("latitude"),
            "lon": s.get("longitude"),
            "grid": s.get("grid6") or s.get("grid4") or "",
            "qrt": _is_qrt(comment),
            "count": s.get("count"),
        })
    return out


def fetch_wwff():
    out = []
    for s in http_get(WWFF_URL):
        khz = _f(s.get("frequency_khz"))
        try:
            t = datetime.fromtimestamp(int(s.get("spot_time")), tz=timezone.utc)
        except (TypeError, ValueError):
            t = None
        comment = s.get("remarks") or ""
        ref = s.get("reference") or ""
        out.append({
            "id": f"WWFF-{s.get('id')}",
            "source": "WWFF",
            "call": (s.get("activator") or "").upper(),
            "freq_khz": khz,
            "band": band_for_khz(khz),
            "mode": (s.get("mode") or "").upper(),
            "ref": ref,
            "ref_name": s.get("reference_name") or "",
            "location": ref.split("-")[0] if "-" in ref else "",
            "spotter": s.get("spotter") or "",
            "comment": comment,
            "time": iso_utc(t) if t else "",
            "lat": s.get("latitude"),
            "lon": s.get("longitude"),
            "grid": "",
            "qrt": _is_qrt(comment),
        })
    return out


def fetch_dxsummit(max_age_minutes=30):
    out = []
    cutoff = utc_now() - timedelta(minutes=max_age_minutes)
    for s in http_get(DXSUMMIT_URL):
        t = parse_utc(s.get("time"))
        if t and t < cutoff:
            continue
        khz = _f(s.get("frequency"))
        info = s.get("info") or ""
        lat = _f(s.get("dx_latitude"))
        lon = _f(s.get("dx_longitude"))
        mode, how = guess_mode_how(khz, info)
        out.append({
            "id": f"DX-{s.get('id')}",
            "source": "DX",
            "call": (s.get("dx_call") or "").upper(),
            "freq_khz": khz,
            "band": band_for_khz(khz),
            "mode": mode,
            "mode_how": how,
            "ref": "",
            "ref_name": "",
            "location": s.get("dx_country") or "",
            "spotter": s.get("de_call") or "",
            "comment": info,
            "time": iso_utc(t) if t else "",
            "lat": lat,
            # DXSummit gives longitude as positive-west; flip to the usual positive-east
            "lon": -lon if lon is not None else None,
            "grid": "",
            "qrt": _is_qrt(info),
        })
    return out


class RBNClient:
    """Keeps a telnet connection to the Reverse Beacon Network and remembers recent skimmer spots."""

    LINE = re.compile(
        r"^DX de (?P<spotter>\S+?):?\s+(?P<freq>\d+\.\d+)\s+(?P<call>\S+)\s+(?P<mode>\S+)\s+"
        r"(?P<snr>-?\d+)\s*dB\s+(?:(?P<speed>\d+)\s+(?:WPM|BPS)\s+)?(?P<kind>.*?)\s+(?P<hhmm>\d{4})Z")

    def __init__(self):
        self.callsign = ""
        self.max_age = 600
        self.spots = {}        # (call, band) -> spot dict
        self.speeds = {}       # call -> (wpm, time.time())
        self.lock = threading.Lock()
        self.status = "off"
        self._stop = threading.Event()
        self._thread = None

    def configure(self, enabled, callsign, max_age_minutes):
        self.max_age = max(60, int(max_age_minutes) * 60)
        callsign = (callsign or "").upper().strip()
        want = enabled and bool(callsign)
        if not want:
            self.stop()
            self.status = "off" if not enabled else "needs your callsign in Settings"
            return
        if self._thread and self._thread.is_alive() and callsign == self.callsign:
            return
        self.stop()
        self.callsign = callsign
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="rbn")
        self._thread.start()

    def stop(self):
        if self._thread:
            self._stop.set()
            self._thread = None

    def _run(self, stop):
        while not stop.is_set():
            try:
                self.status = "connecting"
                with socket.create_connection((RBN_HOST, RBN_PORT), timeout=30) as sock:
                    sock.settimeout(60)
                    buf = b""
                    logged_in = False
                    while not stop.is_set():
                        try:
                            chunk = sock.recv(4096)
                        except socket.timeout:
                            continue
                        if not chunk:
                            break
                        buf += chunk
                        if not logged_in and b"call:" in buf.lower():
                            sock.sendall((self.callsign + "\r\n").encode("ascii"))
                            logged_in = True
                            self.status = "connected"
                            buf = b""
                            continue
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            self._handle(line.decode("ascii", errors="replace").strip())
            except OSError as e:
                self.status = f"error: {e}"
                log.warning("RBN connection problem: %s", e)
            if not stop.is_set():
                stop.wait(30)
        self.status = "off"

    def _handle(self, line):
        m = self.LINE.match(line)
        if not m:
            return
        khz = _f(m.group("freq"))
        call = m.group("call").upper()
        band = band_for_khz(khz)
        now = utc_now()
        hhmm = m.group("hhmm")
        t = now.replace(hour=int(hhmm[:2]), minute=int(hhmm[2:]), second=0, microsecond=0)
        if t > now + timedelta(minutes=5):
            t -= timedelta(days=1)
        speed = m.group("speed")
        mode = m.group("mode").upper()
        with self.lock:
            if speed and mode == "CW":
                self.speeds[call] = (int(speed), time.time())
            key = (call, band)
            old = self.spots.get(key)
            skimmers = (old.get("skimmers", 0) + 1) if old else 1
            self.spots[key] = {
                "id": f"RBN-{call}-{band}",
                "source": "RBN",
                "call": call,
                "freq_khz": khz,
                "band": band,
                "mode": mode,
                "ref": "",
                "ref_name": "",
                "location": "",
                "spotter": m.group("spotter"),
                "comment": f"{m.group('snr')} dB" + (f" {speed} {'WPM' if mode == 'CW' else 'BPS'}" if speed else "")
                           + f" {m.group('kind').strip()} ({skimmers} skimmers)",
                "time": iso_utc(t),
                "lat": None, "lon": None, "grid": "",
                "qrt": False,
                "skimmers": skimmers,
            }

    def current(self):
        cutoff = utc_now() - timedelta(seconds=self.max_age)
        with self.lock:
            for k in [k for k, s in self.spots.items() if parse_utc(s["time"]) < cutoff]:
                del self.spots[k]
            return [dict(s) for s in self.spots.values()]

    def heard_mode(self, call, khz, window_khz=1.5):
        """Mode the skimmers heard this call on near this frequency (CW, RTTY, FT8...), or None."""
        cutoff = utc_now() - timedelta(minutes=15)
        with self.lock:
            for (c, _band), sp in self.spots.items():
                if c == call and sp["freq_khz"] is not None and abs(sp["freq_khz"] - khz) <= window_khz:
                    t = parse_utc(sp["time"])
                    if t and t >= cutoff:
                        return sp["mode"]
        return None

    def speed_for(self, call):
        with self.lock:
            v = self.speeds.get((call or "").upper())
        if v and time.time() - v[1] < 3600:
            return v[0]
        return None


class SpotManager:
    """Polls the web sources in the background and merges everything into one list."""

    def __init__(self, config):
        self.config = config
        self.rbn = RBNClient()
        self.lock = threading.Lock()
        self.cache = {"POTA": [], "WWFF": [], "DX": []}
        self.errors = {}
        self.updated = {}
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="spots")

    def start(self):
        self.apply_settings()
        self._thread.start()

    def apply_settings(self):
        src = self.config.get("sources")
        self.rbn.configure(src.get("rbn"), self.config.get("station", "callsign"),
                           src.get("rbn_max_age_minutes", 10))
        self._wake.set()

    def refresh_now(self):
        self._wake.set()

    def _run(self):
        while True:
            src = self.config.get("sources")
            jobs = [
                ("POTA", src.get("pota"), fetch_pota),
                ("WWFF", src.get("wwff"), fetch_wwff),
                ("DX", src.get("dxsummit"), lambda: fetch_dxsummit(src.get("dx_max_age_minutes", 30))),
            ]
            for name, enabled, fn in jobs:
                if not enabled:
                    with self.lock:
                        self.cache[name] = []
                        self.errors.pop(name, None)
                    continue
                try:
                    spots = fn()
                    with self.lock:
                        self.cache[name] = spots
                        self.errors.pop(name, None)
                        self.updated[name] = iso_utc(utc_now())
                except Exception as e:  # network problems must never stop the loop
                    log.warning("%s fetch failed: %s", name, e)
                    with self.lock:
                        self.errors[name] = str(e)
            wait = max(30, int(src.get("refresh_seconds") or 60))
            self._wake.wait(wait)
            self._wake.clear()

    def _fix_guessed_modes(self, spots):
        """DX cluster spots rarely say their mode, so the band plan guesses. Replace those guesses with
        better evidence: what the RBN skimmers heard, other spots of the same station, or a CW contest."""
        known = [s for s in spots if s.get("mode") and s.get("mode_how") != "bandplan"]
        contest_bands = {}
        for s in spots:
            if CW_CONTEST_RE.search(s.get("comment") or ""):
                contest_bands[s["band"]] = contest_bands.get(s["band"], 0) + 1
        for s in spots:
            if s.get("mode_how") != "bandplan" or s.get("freq_khz") is None:
                continue
            heard = self.rbn.heard_mode(s["call"], s["freq_khz"])
            if heard:
                s["mode"], s["mode_how"] = heard, "rbn"
                continue
            twin = next((k for k in known if k["call"] == s["call"] and k.get("freq_khz") is not None
                         and abs(k["freq_khz"] - s["freq_khz"]) <= 2), None)
            if twin:
                s["mode"], s["mode_how"] = twin["mode"], "other spot"
                continue
            if contest_bands.get(s["band"], 0) >= 3 and s["mode"] in ("SSB", "CW"):
                s["mode"], s["mode_how"] = "CW", "CW contest on this band"

    def snapshot(self):
        src = self.config.get("sources")
        with self.lock:
            spots = [dict(s) for lst in self.cache.values() for s in lst]
            errors = dict(self.errors)
            updated = dict(self.updated)
        if src.get("rbn") and src.get("rbn_show_rows"):
            spots += self.rbn.current()
        self._fix_guessed_modes(spots)
        for s in spots:
            if s["source"] != "RBN" and (s.get("mode") or "").startswith("CW"):
                wpm = self.rbn.speed_for(s["call"])
                if wpm:
                    s["wpm"] = wpm
        return {"spots": spots, "errors": errors, "updated": updated, "rbn_status": self.rbn.status}
