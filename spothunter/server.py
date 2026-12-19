"""Local web server: serves the page and a small JSON API. Only listens on 127.0.0.1."""

import json
import logging
import mimetypes
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import APP_NAME, __version__
from .cluster import ClusterError, send_spot
from .loggers import TARGET_NAMES, append_adif_file, build_adif, send_to_targets
from .radio import RadioError, find_rigctld, list_rigs, list_serial_ports
from .util import (band_for_khz, base_call, distance_bearing, grid_to_latlon, http_get, http_post_json,
                   iso_utc, rig_mode_for, utc_now)

log = logging.getLogger(__name__)

POTA_SPOT_URL = "https://api.pota.app/spot/"


class App:
    """Holds everything the request handler needs."""

    def __init__(self, config, db, spots, lookup, radio, web_dir):
        self.config = config
        self.db = db
        self.spots = spots
        self.lookup = lookup
        self.radio = radio
        self.web_dir = web_dir
        self._park_cache = {}
        self._rigs = None
        self._rigs_lock = threading.Lock()
        self.cw = None                     # CwAudio while the CW decoder is listening
        self._cw_lock = threading.Lock()
        self.keyer = None                  # Keyer, made when you first send
        self._keyer_lock = threading.Lock()

    # ---- helpers ----------------------------------------------------------
    def my_latlon(self):
        return grid_to_latlon(self.config.get("station", "grid"))

    def dist(self, lat, lon):
        me = self.my_latlon()
        if not me or lat is None or lon is None:
            return None
        km, brg = distance_bearing(me[0], me[1], float(lat), float(lon))
        if self.config.get("station", "units") == "mi":
            return {"dist": round(km * 0.621371), "units": "mi", "bearing": round(brg)}
        return {"dist": round(km), "units": "km", "bearing": round(brg)}

    def rigs(self):
        with self._rigs_lock:
            if not self._rigs:
                self._rigs = list_rigs(self.config.get("radio", "rigctld_path"))
            return self._rigs

    def park(self, ref):
        ref = (ref or "").upper()
        hit = self._park_cache.get(ref)
        if hit and time.time() - hit[0] < 24 * 3600:
            return hit[1]
        d = http_get(f"https://api.pota.app/park/{urllib.parse.quote(ref, safe='')}", timeout=10)
        self._park_cache[ref] = (time.time(), d)
        return d

    # ---- API --------------------------------------------------------------
    def api_spots(self, _q):
        snap = self.spots.snapshot()
        calls, refs = self.db.worked_summary()
        today = utc_now().strftime("%Y-%m-%d")
        lookups_cached = {}
        for s in snap["spots"]:
            worked = calls.get(s["call"], [])
            s["worked_count"] = len(worked)
            s["worked_today_band"] = any(b == s["band"] and d == today for b, d in worked)
            ref_list = [r.strip().upper() for r in (s.get("ref") or "").split(",") if r.strip()]
            s["ref_worked"] = sum(refs.get(r, 0) for r in ref_list)
            s["new_ref"] = bool(ref_list) and s["ref_worked"] == 0
            d = self.dist(s.get("lat"), s.get("lon"))
            if d:
                s.update(d)
            if s["call"] not in lookups_cached:
                c = self.db.cache_get(base_call(s["call"]), 7 * 24 * 3600)
                lookups_cached[s["call"]] = (c or {}).get("name", "")
            s["name"] = lookups_cached[s["call"]]
        snap["now"] = iso_utc(utc_now())
        return snap

    def api_lookup(self, q):
        call = (q.get("call") or [""])[0]
        r = dict(self.lookup.lookup(call, refresh=(q.get("refresh") or [""])[0] == "1"))
        r.pop("_t", None)
        d = self.dist(r.get("lat"), r.get("lon"))
        if d:
            r.update(d)
        r["history"] = self.db.history(r.get("call") or call.upper())
        r["wpm"] = self.spots.rbn.speed_for(call)
        return r

    def api_refinfo(self, q):
        ref = (q.get("ref") or [""])[0].upper()
        source = (q.get("source") or [""])[0].upper()
        call = (q.get("call") or [""])[0].upper()
        out = {"ref": ref, "source": source, "worked": self.db.ref_count(ref)}
        if source == "POTA" and ref:
            try:
                p = self.park(ref)
                out.update(name=p.get("name"), type=p.get("parktypeDesc"), location=p.get("locationName"),
                           location_code=p.get("locationDesc"), lat=p.get("latitude"), lon=p.get("longitude"),
                           grid=p.get("grid6"), website=p.get("website"),
                           url=f"https://pota.app/#/park/{ref}")
            except Exception as e:
                out["error"] = str(e)
            if call:
                try:
                    out["comments"] = http_get(
                        f"https://api.pota.app/spot/comments/{urllib.parse.quote(call, safe='')}/{urllib.parse.quote(ref, safe='')}",
                        timeout=10)[:30]
                except Exception:
                    out["comments"] = []
        elif source == "WWFF" and ref:
            out["url"] = f"https://wwff.co/directory/?showRef={ref}"
        d = self.dist(out.get("lat"), out.get("lon"))
        if d:
            out.update(d)
        return out

    def api_radio(self, _q):
        return self.radio.status()

    def api_tune(self, body):
        khz = float(body["freq_khz"])
        band = band_for_khz(khz)
        allowed = self.config.get("radio", "bands") or []
        if self.config.get("radio", "backend") != "none" and (not band or band not in allowed):
            where = band or "that frequency"
            return {"ok": False, "error": f"Your radio isn't set up for {where} ({khz:,.1f} kHz). "
                                          "Change this in Settings > Radio > Bands."}
        generic = rig_mode_for(body.get("mode"), khz)
        try:
            self.radio.tune(khz, generic)
            return {"ok": True, "rig_mode": generic}
        except RadioError as e:
            return {"ok": False, "error": str(e)}

    def api_log(self, body):
        q = dict(body)
        q["call"] = (q.get("call") or "").upper().strip()
        if not q["call"]:
            return {"ok": False, "error": "Enter a callsign first."}
        try:
            khz = float(q.get("freq_khz") or 0)
        except ValueError:
            return {"ok": False, "error": "The frequency doesn't look right."}
        q["freq_khz"] = khz
        q["band"] = band_for_khz(khz)
        if not q.get("time_on"):
            q["time_on"] = iso_utc(utc_now())
        station = self.config.get("station")
        record = build_adif(q, station)
        self.db.add_qso(q, record)
        result = {"ok": True, "adif_file": self.config.adif_path()}
        try:
            append_adif_file(self.config.adif_path(), record)
        except OSError as e:
            result["adif_error"] = str(e)
        result["targets"] = {TARGET_NAMES.get(k, k): v for k, v in
                             send_to_targets(self.config.get("logging", "targets"), q, record, station).items()}
        return result

    def api_spot(self, body):
        me = (self.config.get("station", "callsign") or "").upper()
        if not me:
            return {"ok": False, "error": "Put your callsign in Settings before spotting."}
        if not body.get("call") or not body.get("freq_khz"):
            return {"ok": False, "error": "A spot needs a callsign and frequency."}
        if (body.get("sig") or "").upper() != "POTA" or not body.get("ref"):
            return self._spot_cluster(me, body)
        payload = {
            "activator": body["call"].upper(),
            "spotter": me,
            "frequency": str(round(float(body["freq_khz"]), 1)).rstrip("0").rstrip("."),
            "reference": body["ref"].split(",")[0].strip().upper(),
            "mode": (body.get("mode") or "").upper(),
            "source": APP_NAME,
            "comments": body.get("comment") or "",
        }
        try:
            status, text = http_post_json(POTA_SPOT_URL, payload)
            ok = 200 <= status < 300
            if ok:
                self.spots.refresh_now()
            return {"ok": ok, "where": "POTA", "error": "" if ok else text[:300]}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _spot_cluster(self, me, body):
        src = self.config.get("sources")
        host, port = src.get("cluster_host") or "w3lpl.net", src.get("cluster_port") or 7373
        comment = body.get("comment") or ""
        if (body.get("sig") or "").upper() == "WWFF" and body.get("ref"):
            comment = f"{body['ref'].split(',')[0].strip().upper()} {comment}".strip()
        try:
            send_spot(host, port, me, body["freq_khz"], body["call"], comment)
            self.spots.refresh_now()
            return {"ok": True, "where": f"the DX cluster ({host})"}
        except ClusterError as e:
            return {"ok": False, "error": f"{host}: {e}"}
        except OSError as e:
            return {"ok": False, "error": f"Couldn't reach the DX cluster node {host}:{port} ({e})"}

    def api_settings_get(self, _q):
        return {"settings": self.config.public(), "targets": TARGET_NAMES, "version": __version__,
                "rigctld_found": bool(find_rigctld(self.config.get("radio", "rigctld_path"))),
                "adif_path": self.config.adif_path()}

    def api_settings_post(self, body):
        body = dict(body)
        lk = body.get("lookup")
        if isinstance(lk, dict):
            for k in ("hamqth", "qrz"):
                lk.pop(f"{k}_password_set", None)
                if not lk.get(f"{k}_password"):   # blank = keep the saved password
                    lk.pop(f"{k}_password", None)
        old_radio = json.dumps(self.config.get("radio"), sort_keys=True)
        old_key = (self.config.get("keyer", "port"), self.config.get("keyer", "line"))
        self.config.update(body)
        if (self.config.get("keyer", "port"), self.config.get("keyer", "line")) != old_key:
            self.keyer_close()             # another port or line: open it fresh when next used
        self.db.clear_misses()
        self.lookup.qrz_reset()
        if json.dumps(self.config.get("radio"), sort_keys=True) != old_radio:
            self._rigs = None
            self.radio.apply_settings()
        self.spots.apply_settings()
        cw = self.cw
        if cw is not None and cw.device_name != (self.config.get("cw", "device") or ""):
            self.cw_start()                # another sound input was picked: reopen
        return {"ok": True}

    # ---- CW decoder ---------------------------------------------------------
    def cw_start(self):
        from .cwaudio import CwAudio
        with self._cw_lock:
            if self.cw is not None:
                self.cw.stop()
            self.cw = CwAudio(self.config.get("cw", "device") or "")
            ok = self.cw.start()
            return ok, self.cw.error

    def cw_stop(self):
        with self._cw_lock:
            if self.cw is not None:
                self.cw.stop()
            self.cw = None

    def api_cw(self, q):
        """Decoder state for the CW panel; ?since=N also returns waterfall rows newer than N."""
        cw = self.cw
        if cw is None:
            return {"running": False, "enabled": bool(self.config.get("cw", "enabled"))}
        if not cw.running:
            return {"running": False, "enabled": True, "error": cw.error}
        e = cw.engine
        since = int((q.get("since") or ["0"])[0] or 0)
        rows = e.rows_since(since)
        from .cwdsp import FS, N
        return {"running": True, "enabled": True, "keyer": self.keyer_status(),
                "input": cw.input_name, "level_db": round(e.level_db, 1),
                "signals": e.signals(), "rows": [r[1] for r in rows], "seq": rows[-1][0] if rows else since,
                "bin0_hz": e.lo_bin * FS / N, "bin_hz": FS / N, "bins": len(e.row)}

    def api_cw_post(self, body):
        action = body.get("action")
        if action == "start":
            self.config.update({"cw": {"enabled": True}})
            ok, err = self.cw_start()
            return {"ok": ok, "error": err or ""}
        if action == "stop":
            self.config.update({"cw": {"enabled": False}})
            if self.keyer is not None:     # the panel (and its STOP button) is going away
                self.keyer.stop()
            self.cw_stop()
            return {"ok": True}
        if action == "clear":
            cw = self.cw
            if cw is not None:
                cw.engine.clear_text()
            return {"ok": True}
        return {"ok": False, "error": "unknown action"}

    # ---- CW keyer -------------------------------------------------------------
    def keyer_get(self):
        from .keyer import ComKeyLine, Keyer
        with self._keyer_lock:
            if self.keyer is None:
                port = self.config.get("keyer", "port") or ""
                line = self.config.get("keyer", "line") or "DTR"
                self.keyer = Keyer(lambda: ComKeyLine(port, line), self.config.get("keyer", "wpm") or 20)
            return self.keyer

    def keyer_close(self):
        with self._keyer_lock:
            k, self.keyer = self.keyer, None
        if k is not None:
            k.close()

    def keyer_status(self):
        k = self.keyer
        port = self.config.get("keyer", "port") or ""
        st = k.status() if k is not None else {"wpm": self.config.get("keyer", "wpm") or 20, "sent": "",
                                                "pending": "", "keying": False, "error": ""}
        st.update(port=port, line=self.config.get("keyer", "line") or "DTR")
        return st

    def api_keyer(self, _q):
        return self.keyer_status()

    def api_keyer_post(self, body):
        action = body.get("action")
        if action == "stop":                       # always works, even with nothing set up
            if self.keyer is not None:
                self.keyer.stop()
            return {"ok": True, **self.keyer_status()}
        if action == "wpm":
            from .keyer import MAX_WPM, MIN_WPM
            wpm = max(MIN_WPM, min(MAX_WPM, int(body.get("wpm") or 20)))
            self.config.update({"keyer": {"wpm": wpm}})
            if self.keyer is not None:
                self.keyer.set_wpm(wpm)
            return {"ok": True, **self.keyer_status()}
        if not self.config.get("keyer", "port"):
            return {"ok": False, "error": "Pick the keyer's COM port in Settings > Radio > Keyer.",
                    **self.keyer_status()}
        k = self.keyer_get()
        if action == "send":
            k.send(body.get("text") or "")
        elif action == "backspace":
            k.backspace()
        else:
            return {"ok": False, "error": "unknown action"}
        return {"ok": True, **self.keyer_status()}

    def api_cw_inputs(self, _q):
        from .cwaudio import list_inputs
        try:
            return {"inputs": [d["name"] for d in list_inputs()]}
        except Exception as e:   # noqa: BLE001 - no sound system at all
            return {"inputs": [], "error": str(e)}

    def api_ui_post(self, body):
        """Small, frequent saves from the page (filters, watchlist) without touching the radio."""
        self.config.update({"ui": body})
        return {"ok": True}

    def api_qrz_test(self, _body):
        if not (self.config.get("lookup", "qrz_user") and self.config.get("lookup", "qrz_password")):
            return {"ok": False, "error": "Enter your QRZ username and password first."}
        self.lookup.qrz_reset()
        try:
            self.lookup.qrz_login()
            return {"ok": True, "status": self.lookup.qrz_status}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def api_rigs(self, _q):
        return {"rigs": self.rigs(), "ports": list_serial_ports()}

    def api_recent(self, _q):
        return {"qsos": self.db.recent(100)}

    def api_refresh(self, _body):
        self.spots.refresh_now()
        return {"ok": True}


GET_ROUTES = {
    "/api/spots": "api_spots",
    "/api/lookup": "api_lookup",
    "/api/refinfo": "api_refinfo",
    "/api/radio": "api_radio",
    "/api/settings": "api_settings_get",
    "/api/rigs": "api_rigs",
    "/api/recent": "api_recent",
    "/api/cw": "api_cw",
    "/api/cw_inputs": "api_cw_inputs",
    "/api/keyer": "api_keyer",
}
POST_ROUTES = {
    "/api/tune": "api_tune",
    "/api/log": "api_log",
    "/api/spot": "api_spot",
    "/api/settings": "api_settings_post",
    "/api/ui": "api_ui_post",
    "/api/refresh": "api_refresh",
    "/api/qrz_test": "api_qrz_test",
    "/api/cw": "api_cw_post",
    "/api/keyer": "api_keyer_post",
}


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"{APP_NAME}/{__version__}"

        def log_message(self, fmt, *args):
            log.debug("%s - %s", self.address_string(), fmt % args)

        def _json(self, obj, code=200):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            # Refuse requests from web pages on other sites (DNS rebinding protection)
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def do_GET(self):
            if not self._host_ok():
                return self._json({"error": "forbidden"}, 403)
            url = urllib.parse.urlparse(self.path)
            if url.path in GET_ROUTES:
                try:
                    return self._json(getattr(app, GET_ROUTES[url.path])(urllib.parse.parse_qs(url.query)))
                except Exception as e:
                    log.exception("GET %s failed", url.path)
                    return self._json({"error": str(e)}, 500)
            path = url.path.lstrip("/") or "index.html"
            full = os.path.normpath(os.path.join(app.web_dir, path))
            if not full.startswith(os.path.normpath(app.web_dir)) or not os.path.isfile(full):
                return self._json({"error": "not found"}, 404)
            with open(full, "rb") as f:
                data = f.read()
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if not self._host_ok():
                return self._json({"error": "forbidden"}, 403)
            url = urllib.parse.urlparse(self.path)
            if url.path not in POST_ROUTES:
                return self._json({"error": "not found"}, 404)
            # Only accept JSON posts, so ordinary web forms on other sites can't reach us
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._json({"error": "expected JSON"}, 415)
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                return self._json(getattr(app, POST_ROUTES[url.path])(body))
            except Exception as e:
                log.exception("POST %s failed", url.path)
                return self._json({"ok": False, "error": str(e)}, 500)

    return Handler


class _Server(ThreadingHTTPServer):
    # On Windows "reuse address" lets two programs share one port; we never want that
    allow_reuse_address = os.name != "nt"


def start_server(app, port=0):
    """Start on 127.0.0.1. Tries the given port first, then any free port."""
    handler = make_handler(app)
    try:
        httpd = _Server(("127.0.0.1", port), handler)
    except OSError:
        httpd = _Server(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True, name="http")
    t.start()
    return httpd
