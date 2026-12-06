"""Build check: start SpotHunter with throw-away settings (no radio), load the page in headless Edge,
and fail if the page reports any script error. Run:  py -3.12 tools\\check_page.py"""

import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def main():
    edge = next((p for p in EDGE_PATHS if os.path.isfile(p)), None)
    if not edge:
        print("check_page: Edge not found, skipping the page check")
        return 0
    tmp = tempfile.mkdtemp(prefix="spothunter_check_")
    os.environ["APPDATA"] = tmp          # never touch the real settings, log or radio
    sys.path.insert(0, ROOT)
    from spothunter.config import Config
    from spothunter.db import Database
    from spothunter.lookup import Lookup
    from spothunter.radio import RadioManager
    from spothunter.server import App, start_server
    from spothunter.sources import SpotManager

    cfg = Config()
    cfg.update({"station": {"callsign": "N0CALL", "grid": "FN31pr"}, "radio": {"backend": "none"}})
    db = Database()
    app = App(cfg, db, SpotManager(cfg), Lookup(cfg, db), RadioManager(cfg),
              os.path.join(ROOT, "spothunter", "web"))
    httpd = start_server(app, 0)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    out = subprocess.run(
        [edge, "--headless=new", "--disable-gpu", "--enable-logging=stderr", "--v=0",
         f"--user-data-dir={os.path.join(tmp, 'edge')}", "--virtual-time-budget=5000", "--dump-dom", url],
        capture_output=True, text=True, timeout=120, errors="replace")
    httpd.shutdown()
    errors = [line for line in out.stderr.splitlines()
              if "CONSOLE" in line and ("Uncaught" in line or "Error" in line) and "chrome-extension" not in line]
    if errors:
        print("check_page: the page has script errors:")
        for e in errors:
            print("   ", e)
        return 1
    if 'id="spotTable"' not in out.stdout:
        print("check_page: the page did not load")
        return 1
    print("check_page: page loads with no script errors")
    return 0


if __name__ == "__main__":
    sys.exit(main())
