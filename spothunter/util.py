"""Small helpers: bands, modes, grid squares, distance, HTTP."""

import json
import math
import re
import urllib.request
from datetime import datetime, timezone

from . import APP_NAME, __version__

USER_AGENT = f"{APP_NAME}/{__version__}"

# (band name, low kHz, high kHz)
BANDS = [
    ("160m", 1800, 2000),
    ("80m", 3500, 4000),
    ("60m", 5250, 5450),
    ("40m", 7000, 7300),
    ("30m", 10100, 10150),
    ("20m", 14000, 14350),
    ("17m", 18068, 18168),
    ("15m", 21000, 21450),
    ("12m", 24890, 24990),
    ("10m", 28000, 29700),
    ("6m", 50000, 54000),
    ("2m", 144000, 148000),
    ("70cm", 420000, 450000),
]


def band_for_khz(khz):
    try:
        khz = float(khz)
    except (TypeError, ValueError):
        return ""
    for name, lo, hi in BANDS:
        if lo <= khz <= hi:
            return name
    return ""


DIGITAL_MODES = {
    "FT8", "FT4", "RTTY", "PSK", "PSK31", "PSK63", "JS8", "JT65", "JT9", "OLIVIA",
    "MFSK", "DATA", "DIGI", "VARAC", "SSTV", "FST4", "Q65", "MSK144", "PKT", "APRS", "WSPR",
}
PHONE_MODES = {"SSB", "USB", "LSB", "AM", "FM", "PHONE", "DV", "DSTAR", "C4FM", "DMR"}


def mode_group(mode):
    """Group a mode name into CW / PHONE / DIGI / OTHER for filtering."""
    m = (mode or "").upper().strip()
    if m.startswith("CW"):
        return "CW"
    if m in PHONE_MODES:
        return "PHONE"
    if m in DIGITAL_MODES or m.startswith("PSK") or m.startswith("FT"):
        return "DIGI"
    return "OTHER"


# Common FT8 / FT4 dial frequencies (kHz)
FT8_FREQS = [1840, 3573, 5357, 7074, 10136, 14074, 18100, 21074, 24915, 28074, 50313]
FT4_FREQS = [3575, 7047.5, 10140, 14080, 18104, 21140, 24919, 28180, 50318]
# Rough CW sub-bands (kHz) used to guess a mode when a DX spot doesn't say
CW_SEGMENTS = [
    (1800, 1840), (3500, 3600), (7000, 7060), (10100, 10130), (14000, 14070),
    (18068, 18095), (21000, 21070), (24890, 24915), (28000, 28070), (50000, 50100),
]

_MODE_WORDS = ["FT8", "FT4", "CW", "SSB", "USB", "LSB", "RTTY", "PSK31", "PSK", "FM", "AM", "JS8", "SSTV",
               "PKT", "APRS", "PACKET", "MSK144", "Q65", "FT8", "DSTAR", "DMR", "C4FM"]


# Contests that are CW only. If several spots on a band mention one, that band is busy with CW.
CW_CONTEST_RE = re.compile(
    r"ARRL[\s-]*160|STEW\s*PERRY|STEWPERRY|CQ\s*WW\s*CW|CQWW\s*CW|ARRL\s*DX\s*CW|WPX\s*CW|NAQP\s*CW|"
    r"(?<![A-Z])(?:SS\s*CW|CW\s*SS|CWT|CWOPS|SST|SKCC|CW\s*TEST|TEST\s*CW|MST)(?![A-Z])",
    re.IGNORECASE)


def guess_mode(khz, text=""):
    """Guess the mode of a DX cluster spot from its comment, then the band plan."""
    return guess_mode_how(khz, text)[0]


def guess_mode_how(khz, text=""):
    """Returns (mode, how): how is 'comment' when the spot said so, or 'bandplan' when it is a guess."""
    mode = _mode_from_comment(text)
    if mode:
        return mode, "comment"
    return _mode_from_bandplan(khz), "bandplan"


def _mode_from_comment(text):
    upper = (text or "").upper()
    words = re.findall(r"[A-Z0-9]+", upper)
    if "5NN" in words or re.search(r"(?<![0-9])\d+\s*WPM(?![A-Z])", upper) or CW_CONTEST_RE.search(upper):
        return "CW"
    for w in _MODE_WORDS:
        if w in words:
            if w in ("USB", "LSB"):
                return "SSB"
            if w in ("PKT", "APRS", "PACKET"):
                return "PKT"
            return w
    return ""


def _mode_from_bandplan(khz):
    try:
        khz = float(khz)
    except (TypeError, ValueError):
        return ""
    if khz >= 144000:
        return _vhf_mode(khz)
    for f in FT8_FREQS:
        if abs(khz - f) <= 3:
            return "FT8"
    for f in FT4_FREQS:
        if abs(khz - f) <= 3:
            return "FT4"
    for lo, hi in CW_SEGMENTS:
        if lo <= khz < hi:
            return "CW"
    return "SSB"


def _vhf_mode(khz):
    """Rough 2 m / 70 cm band plan."""
    if abs(khz - 144390) <= 2 or abs(khz - 144800) <= 2:
        return "PKT"                       # APRS (Americas / Europe)
    if abs(khz - 144174) <= 3:
        return "FT8"
    if 144000 <= khz < 144100 or 432000 <= khz < 432100:
        return "CW"
    if 144100 <= khz < 144300 or 432100 <= khz < 432300:
        return "SSB"
    return "FM"


def rig_mode_for(mode, khz):
    """Turn a spot's mode into a generic radio mode: CW, USB, LSB, FM, AM, RTTY or DATA."""
    m = (mode or "").upper().strip()
    try:
        khz = float(khz)
    except (TypeError, ValueError):
        khz = 0
    if m.startswith("CW"):
        return "CW"
    if m in ("PKT", "APRS", "PACKET"):
        return "FM"
    if m in ("USB", "LSB", "FM", "AM", "RTTY"):
        return m
    if m in ("SSB", "PHONE", ""):
        # Below 10 MHz is LSB, except 60 m which is USB by rule
        if khz and khz < 10000 and not (5250 <= khz <= 5450):
            return "LSB"
        return "USB"
    if mode_group(m) == "DIGI":
        return "DATA"
    if m in ("DV", "DSTAR", "C4FM", "DMR"):
        return "FM"
    return "USB"


def base_call(call):
    """W1ABC/P -> W1ABC, VE3/W1ABC -> W1ABC, KH6/W1ABC/M -> W1ABC."""
    call = (call or "").upper().strip()
    parts = [p for p in call.split("/") if p]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    # The home call is normally the longest part that has both letters and a digit
    cands = [p for p in parts if re.search(r"\d", p) and re.search(r"[A-Z]", p)]
    if not cands:
        return parts[0]
    return max(cands, key=len)


def is_us_call(call):
    c = base_call(call)
    return bool(re.match(r"^(A[A-L]|K|N|W)[A-Z]?\d[A-Z]{1,3}$", c))


def grid_to_latlon(grid):
    """Maidenhead grid (4 or 6 chars) -> (lat, lon) of the square's centre."""
    g = (grid or "").strip()
    if len(g) < 4:
        return None
    try:
        g = g[:2].upper() + g[2:4] + g[4:6].lower()
        lon = (ord(g[0]) - 65) * 20 - 180
        lat = (ord(g[1]) - 65) * 10 - 90
        lon += int(g[2]) * 2
        lat += int(g[3])
        if len(g) >= 6:
            lon += (ord(g[4]) - 97) * (5 / 60) + (2.5 / 60)
            lat += (ord(g[5]) - 97) * (2.5 / 60) + (1.25 / 60)
        else:
            lon += 1
            lat += 0.5
        return lat, lon
    except (IndexError, ValueError):
        return None


def distance_bearing(lat1, lon1, lat2, lon2):
    """Great-circle distance (km) and initial bearing (degrees)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 6371.0 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    brg = (math.degrees(math.atan2(y, x)) + 360) % 360
    return km, brg


def utc_now():
    return datetime.now(timezone.utc)


def iso_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text):
    """Parse '2026-12-06T01:17:07' (UTC, with or without Z) to an aware datetime."""
    if not text:
        return None
    t = str(text).strip().replace("Z", "").replace(" ", "T")
    t = t.split(".")[0]
    try:
        return datetime.strptime(t, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def http_get(url, timeout=15, as_json=True):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    text = data.decode("utf-8", errors="replace")
    return json.loads(text) if as_json else text


def http_post_json(url, payload, timeout=15):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", errors="replace")
