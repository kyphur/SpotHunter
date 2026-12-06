"""Build ADIF records, keep SpotHunter's own ADIF backup file, and send QSOs to other loggers."""

import logging
import os
import socket
import struct
import time
from datetime import datetime, timezone

from . import APP_NAME, __version__
from .util import band_for_khz

log = logging.getLogger(__name__)

TARGET_NAMES = {
    "log4om": "Log4OM (UDP ADIF)",
    "n3fjp": "N3FJP ACLog (TCP API)",
    "dxkeeper": "DXLab DXKeeper (TCP)",
    "hrd": "HRD Logbook (UDP ADIF)",
    "wsjtx": "WSJT-X 'Logged ADIF' (UDP) - GridTracker, JTAlert, MacLoggerDX, etc.",
    "udp_adif": "Other logger: plain ADIF over UDP",
    "tcp_adif": "Other logger: plain ADIF over TCP (Logger32, etc.)",
}


def _field(name, value):
    value = "" if value is None else str(value)
    if value == "":
        return ""
    return f"<{name}:{len(value.encode('utf-8'))}>{value} "


def adif_mode(mode):
    """Spot mode -> (ADIF MODE, SUBMODE)."""
    m = (mode or "").upper()
    if m in ("USB", "LSB"):
        return "SSB", m
    if m == "FT4":
        return "MFSK", "FT4"
    if m == "JS8":
        return "MFSK", "JS8"
    if m in ("PSK31", "PSK63"):
        return "PSK", m
    if m.startswith("CW"):
        return "CW", ""
    if m in ("PKT", "APRS", "PACKET"):
        return "PKT", ""
    if m in ("DATA", "DIGI", ""):
        return "DATA" if m else "", ""
    return m, ""


def build_adif(q, station):
    """q: the QSO dict from the page. station: settings['station']."""
    t = datetime.strptime(q["time_on"][:19], "%Y-%m-%dT%H:%M:%S")
    khz = float(q.get("freq_khz") or 0)
    mode, submode = adif_mode(q.get("mode"))
    sig = (q.get("sig") or "").upper()
    refs = q.get("ref") or ""
    parts = [
        _field("CALL", q["call"].upper()),
        _field("QSO_DATE", t.strftime("%Y%m%d")),
        _field("TIME_ON", t.strftime("%H%M%S")),
        _field("BAND", q.get("band") or band_for_khz(khz)),
        _field("FREQ", f"{khz / 1000:.6f}".rstrip("0").rstrip(".") if khz else ""),
        _field("MODE", mode),
        _field("SUBMODE", submode),
        _field("RST_SENT", q.get("rst_sent")),
        _field("RST_RCVD", q.get("rst_rcvd")),
        _field("NAME", q.get("name")),
        _field("QTH", q.get("qth")),
        _field("STATE", q.get("state")),
        _field("COUNTRY", q.get("country")),
        _field("GRIDSQUARE", q.get("grid")),
        _field("COMMENT", q.get("comment")),
        _field("STATION_CALLSIGN", (station.get("callsign") or "").upper()),
        _field("OPERATOR", (station.get("callsign") or "").upper()),
        _field("MY_GRIDSQUARE", station.get("grid")),
        _field("TX_PWR", q.get("power") or station.get("power")),
    ]
    if sig in ("POTA", "WWFF") and refs:
        parts.append(_field("SIG", sig))
        parts.append(_field("SIG_INFO", refs))
        parts.append(_field("POTA_REF" if sig == "POTA" else "WWFF_REF", refs))
    parts.append(_field("PROGRAMID", APP_NAME))
    return "".join(p for p in parts if p) + "<EOR>"


def adif_header():
    now = datetime.now(timezone.utc).strftime("%Y%m%d %H%M%S")
    return (f"{APP_NAME} ADIF log\n{_field('ADIF_VER', '3.1.4')}{_field('PROGRAMID', APP_NAME)}"
            f"{_field('PROGRAMVERSION', __version__)}{_field('CREATED_TIMESTAMP', now)}<EOH>\n")


def append_adif_file(path, record):
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        if new:
            f.write(adif_header())
        f.write(record + "\n")


# ---- senders ---------------------------------------------------------------

def _udp(host, port, payload):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(payload, (host, int(port)))


def _tcp(host, port, payload, read_reply=False):
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(payload)
        if read_reply:
            s.settimeout(3)
            try:
                return s.recv(4096).decode("utf-8", errors="replace")
            except socket.timeout:
                return ""
    return ""


def _n3fjp(host, port, q, station):
    """N3FJP ACLog TCP API: ADDDIRECT, then CHECKLOG so the new QSO shows in the list right away."""
    t = datetime.strptime(q["time_on"][:19], "%Y-%m-%dT%H:%M:%S")
    khz = float(q.get("freq_khz") or 0)
    mode, submode = adif_mode(q.get("mode"))
    comment = q.get("comment") or ""
    if q.get("ref"):
        comment = f"{q.get('sig', '')} {q['ref']} {comment}".strip()

    def tag(name, value):
        value = "" if value is None else str(value).replace("<", "(").replace(">", ")")
        return f"<{name}>{value}</{name}>"

    fields = [
        tag("fldCall", q["call"].upper()),
        tag("fldDateStr", t.strftime("%Y/%m/%d")),
        tag("fldTimeOnStr", t.strftime("%H:%M")),
        tag("fldTimeOffStr", t.strftime("%H:%M")),
        tag("fldBand", (q.get("band") or band_for_khz(khz)).replace("m", "").replace("c", "")),
        tag("fldMode", submode if mode in ("MFSK", "PSK") and submode else mode),  # SSB, CW, FT8, FT4...
        tag("fldFrequency", f"{khz / 1000:.4f}"),
        tag("fldRstS", q.get("rst_sent")),
        tag("fldRstR", q.get("rst_rcvd")),
        tag("fldNameR", q.get("name")),
        tag("fldQTH", q.get("qth")),
        tag("fldState", q.get("state")),
        tag("fldGridR", q.get("grid")),
        tag("fldPower", q.get("power") or station.get("power")),
        tag("fldOperator", (station.get("callsign") or "").upper()),
        tag("fldComments", comment),
    ]
    cmd = ("<CMD><ADDDIRECT><EXCLUDEDUPES>FALSE</EXCLUDEDUPES><STAYOPEN>FALSE</STAYOPEN>"
           + "".join(fields) + "</CMD>\r\n")
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(cmd.encode("utf-8"))
        time.sleep(0.5)
        s.sendall(b"<CMD><CHECKLOG></CMD>\r\n")
        time.sleep(0.3)


def _dxkeeper(host, port, record):
    param = f"<ExternalLogADIF:{len(record)}>{record}"
    cmd = f"<command:11>externallog<parameters:{len(param)}>{param}"
    _tcp(host, port, cmd.encode("utf-8"))


def _qstring(text):
    b = text.encode("utf-8")
    return struct.pack(">I", len(b)) + b


def _wsjtx_logged_adif(host, port, record):
    """WSJT-X UDP message type 12 ('Logged ADIF'); many loggers listen for this."""
    adif = f"<adif_ver:5>3.1.0<programid:{len(APP_NAME)}>{APP_NAME}<EOH>\n{record}"
    payload = struct.pack(">III", 0xADBCCBDA, 2, 12)
    payload += _qstring(APP_NAME) + _qstring(adif)
    _udp(host, port, payload)


def send_to_targets(targets, q, record, station):
    """Returns {target_key: 'ok' or error text} for each enabled target."""
    results = {}
    for key, t in (targets or {}).items():
        if not t.get("enabled"):
            continue
        host, port = t.get("host") or "127.0.0.1", t.get("port")
        try:
            if key == "n3fjp":
                _n3fjp(host, port, q, station)
            elif key == "dxkeeper":
                _dxkeeper(host, port, record)
            elif key == "wsjtx":
                _wsjtx_logged_adif(host, port, record)
            elif key in ("log4om", "hrd", "udp_adif"):
                _udp(host, port, record.encode("utf-8"))
            elif key == "tcp_adif":
                _tcp(host, port, (record + "\r\n").encode("utf-8"))
            else:
                continue
            results[key] = "ok"
        except OSError as e:
            log.warning("sending QSO to %s failed: %s", key, e)
            results[key] = str(e)
    return results
