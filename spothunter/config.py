"""Settings, stored as JSON in %APPDATA%\\SpotHunter (or ~/.spothunter elsewhere)."""

import copy
import json
import os
import threading

from . import APP_NAME


def data_dir():
    base = os.environ.get("APPDATA")
    path = os.path.join(base, APP_NAME) if base else os.path.join(os.path.expanduser("~"), ".spothunter")
    os.makedirs(path, exist_ok=True)
    return path


DEFAULTS = {
    "station": {
        "callsign": "",
        "grid": "",
        "power": "100",
        "units": "mi",          # "mi" or "km"
    },
    "sources": {
        "pota": True,
        "wwff": True,
        "dxsummit": True,
        "rbn": False,           # needs your callsign to log in to the RBN
        "rbn_show_rows": False,  # False = only use RBN for CW speed / skimmer info
        "refresh_seconds": 60,
        "dx_max_age_minutes": 30,
        "rbn_max_age_minutes": 10,
        # Telnet DX cluster node used when you send a spot that isn't a POTA park
        "cluster_host": "w3lpl.net",
        "cluster_port": 7373,
    },
    "radio": {
        "backend": "none",      # "none", "hamlib", "flrig"
        "hamlib_launch": True,  # True = SpotHunter starts rigctld itself
        "hamlib_model": 1042,   # Yaesu FTDX-10
        "hamlib_port": "",      # e.g. COM5
        "hamlib_baud": "",      # blank = Hamlib default for the rig
        "hamlib_extra": "",     # extra rigctld arguments, for experts
        "rigctld_host": "127.0.0.1",
        "rigctld_port": 4532,
        "rigctld_path": "",     # blank = use the copy bundled with SpotHunter
        "flrig_host": "127.0.0.1",
        "flrig_port": 12345,
        "set_mode": True,
        # Bands this radio can tune; spots on other bands are greyed out (FTDX10: 160 m - 6 m)
        "bands": ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m"],
        # Generic mode -> what to send to the radio (blank = sensible default)
        "mode_map": {"CW": "", "USB": "", "LSB": "", "DATA": "", "RTTY": "", "FM": "", "AM": ""},
    },
    "cw": {
        "enabled": False,       # listening (the CW panel is shown)
        "device": "",           # sound input name; blank = the radio's USB sound card
        "pitch": 700,           # your radio's CW pitch (Hz): a station at this tone is on the dial frequency
    },
    "keyer": {
        "port": "",             # COM port whose DTR/RTS keys the radio (FTDX10: the Standard COM port)
        "line": "DTR",          # "DTR" or "RTS", to match the radio's PC KEYING menu
        "wpm": 20,
    },
    "lookup": {
        "qrz_user": "",
        "qrz_password": "",
        "hamqth_user": "",
        "hamqth_password": "",
        "use_callook": True,
        "use_hamdb": True,
        "use_pota_profile": True,
    },
    "logging": {
        "adif_path": "",        # blank = %APPDATA%\SpotHunter\spothunter_log.adi
        "targets": {
            "log4om": {"enabled": False, "host": "127.0.0.1", "port": 2234},
            "n3fjp": {"enabled": False, "host": "127.0.0.1", "port": 1100},
            "dxkeeper": {"enabled": False, "host": "127.0.0.1", "port": 52001},
            "hrd": {"enabled": False, "host": "127.0.0.1", "port": 2333},
            "wsjtx": {"enabled": False, "host": "127.0.0.1", "port": 2237},
            "udp_adif": {"enabled": False, "host": "127.0.0.1", "port": 2235},
            "tcp_adif": {"enabled": False, "host": "127.0.0.1", "port": 1100},
        },
    },
    "ui": {
        "font_size": 16,
        "theme": "light",
        "filters": {},
        "watchlist": "",
    },
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self):
        self.path = os.path.join(data_dir(), "settings.json")
        self.lock = threading.Lock()
        self.data = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    self.data = _merge(DEFAULTS, json.load(f))
            except (OSError, ValueError):
                self.data = copy.deepcopy(DEFAULTS)

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, self.path)

    def update(self, new):
        with self.lock:
            self.data = _merge(self.data, new)
        self.save()

    def get(self, section, key=None):
        sec = self.data.get(section, {})
        return sec if key is None else sec.get(key)

    def public(self):
        """Settings for the web page. The HamQTH password is replaced by a flag."""
        d = copy.deepcopy(self.data)
        d["lookup"]["hamqth_password_set"] = bool(d["lookup"].get("hamqth_password"))
        d["lookup"]["hamqth_password"] = ""
        d["lookup"]["qrz_password_set"] = bool(d["lookup"].get("qrz_password"))
        d["lookup"]["qrz_password"] = ""
        return d

    def adif_path(self):
        p = self.data["logging"].get("adif_path") or ""
        return p or os.path.join(data_dir(), "spothunter_log.adi")
