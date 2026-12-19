"""Start SpotHunter: background services, the local web server, and the app window."""

import logging
import os
import sys
import threading
import time
import webbrowser

from . import APP_NAME, __version__
from .config import Config, data_dir
from .db import Database
from .lookup import CACHE_SECONDS, Lookup
from .radio import RadioManager, app_root
from .server import App, start_server
from .sources import SpotManager
from .util import base_call

PREFERRED_PORT = 8737


def setup_logging():
    logfile = os.path.join(data_dir(), "spothunter.log")
    handlers = [logging.FileHandler(logfile, mode="w", encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def name_prefetcher(spots, lookup, db, stop):
    """Quietly looks up names for POTA/WWFF activators so the spot table can show them.
    One lookup every 2 seconds at most, and each call is only looked up once a week."""
    while not stop.is_set():
        try:
            snap = spots.snapshot()["spots"]
            todo = []
            for s in snap:
                if s["source"] in ("POTA", "WWFF"):
                    c = base_call(s["call"])
                    if c and c not in todo and db.cache_get(c, CACHE_SECONDS) is None:
                        todo.append(c)
            for c in todo[:30]:
                if stop.is_set():
                    break
                lookup.lookup(c)
                stop.wait(2)
        except Exception as e:
            logging.getLogger("prefetch").info("name prefetch: %s", e)
        stop.wait(20)


def already_running():
    """True if another SpotHunter is already serving on the usual port."""
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PREFERRED_PORT}/api/settings", timeout=2) as r:
            return "version" in json.load(r)
    except Exception:
        return False


def tell_user(text):
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x40)
    else:
        print(text)


def main():
    if already_running():
        tell_user("SpotHunter is already running. Look for its window on the taskbar.")
        return
    setup_logging()
    log = logging.getLogger(APP_NAME)
    log.info("%s %s starting; data folder %s", APP_NAME, __version__, data_dir())

    config = Config()
    db = Database()
    spots = SpotManager(config)
    lookup = Lookup(config, db)
    radio = RadioManager(config)
    radio.apply_settings()
    spots.start()

    stop = threading.Event()
    threading.Thread(target=name_prefetcher, args=(spots, lookup, db, stop), daemon=True,
                     name="prefetch").start()

    web_dir = os.path.join(app_root(), "spothunter", "web") if getattr(sys, "frozen", False) \
        else os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
    app = App(config, db, spots, lookup, radio, web_dir)
    httpd = start_server(app, PREFERRED_PORT)
    if config.get("cw", "enabled"):
        ok, err = app.cw_start()
        if not ok:
            log.warning("CW decoder did not start: %s", err)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    log.info("serving %s", url)

    window_ok = False
    try:
        if "--browser" not in sys.argv:
            try:
                import webview  # pywebview: a normal app window using Windows' built-in Edge engine
                webview.create_window(f"{APP_NAME} {__version__}", url, width=1600, height=1000,
                                      min_size=(1100, 700), text_select=True)
                webview.start()
                window_ok = True
            except Exception as e:
                log.warning("app window unavailable (%s); using the web browser instead", e)
        if not window_ok:
            webbrowser.open(url)
            print(f"{APP_NAME} is running at {url}  (close this window to quit)")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
    finally:
        stop.set()
        app.keyer_close()                  # key up and let go of the COM port
        app.cw_stop()
        radio.stop()
        httpd.shutdown()
        log.info("stopped")


if __name__ == "__main__":
    main()
