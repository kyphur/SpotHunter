"""Radio control through Hamlib (rigctld) or flrig."""

import glob
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import xmlrpc.client

from .config import data_dir

log = logging.getLogger(__name__)

# Generic mode -> Hamlib mode name
HAMLIB_MODES = {"CW": "CW", "USB": "USB", "LSB": "LSB", "DATA": "PKTUSB", "RTTY": "RTTY", "FM": "FM", "AM": "AM"}
# Generic mode -> flrig mode names to try, in order (flrig names differ between radios)
FLRIG_MODES = {
    "CW": ["CW", "CW-U", "CW-USB", "CWU"],
    "USB": ["USB"],
    "LSB": ["LSB"],
    "DATA": ["DATA-U", "USB-D", "D-USB", "DIGU", "PKT-U", "USER-U", "DATA-USB", "USB-D1", "DATA", "USB"],
    "RTTY": ["RTTY", "RTTY-L", "RTTY-LSB", "FSK", "RTTY-U"],
    "FM": ["FM", "FM-N"],
    "AM": ["AM", "AM-N"],
}

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def app_root():
    """Folder holding bundled files (the PyInstaller unpack folder when running as an .exe)."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_rigctld(configured=""):
    exe = "rigctld.exe" if os.name == "nt" else "rigctld"
    if configured and os.path.isfile(configured):
        return configured
    candidates = [os.path.join(app_root(), "hamlib", "bin", exe)]
    candidates += glob.glob(os.path.join(app_root(), "vendor", "hamlib*", "bin", exe))
    if os.name == "nt":
        for pf in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
            if pf:
                candidates += glob.glob(os.path.join(pf, "hamlib*", "bin", exe))
    for path in os.environ.get("PATH", "").split(os.pathsep):
        candidates.append(os.path.join(path, exe))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def list_rigs(rigctld_path=""):
    """Run 'rigctld -l' and return [{model, mfg, name, status}]."""
    exe = find_rigctld(rigctld_path)
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "-l"], capture_output=True, text=True, timeout=20,
                             creationflags=CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("rigctld -l failed: %s", e)
        return []
    rigs = []
    pat = re.compile(r"^\s*(\d+)\s+(.+?)\s{2,}(.+?)\s{2,}(\S+)\s+(\S+)\s+(RIG_MODEL_\S+)")
    for line in out.splitlines():
        m = pat.match(line)
        if m:
            rigs.append({"model": int(m.group(1)), "mfg": m.group(2).strip(), "name": m.group(3).strip(),
                         "status": m.group(5)})
    rigs.sort(key=lambda r: (r["mfg"].lower(), r["name"].lower()))
    return rigs


def list_serial_ports():
    ports = []
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as k:
                i = 0
                while True:
                    try:
                        dev, port, _ = winreg.EnumValue(k, i)
                    except OSError:
                        break
                    ports.append({"port": port, "device": dev.split("\\")[-1]})
                    i += 1
        except OSError:
            pass
    else:
        ports = [{"port": p, "device": ""} for p in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))]

    def key(p):
        m = re.search(r"(\d+)$", p["port"])
        return int(m.group(1)) if m else 0
    return sorted(ports, key=key)


class RadioError(Exception):
    pass


class HamlibRadio:
    def __init__(self, cfg):
        self.cfg = cfg
        self.host = cfg.get("rigctld_host") or "127.0.0.1"
        self.port = int(cfg.get("rigctld_port") or 4532)
        self.proc = None
        self.lock = threading.Lock()
        self.last_error = ""
        self._log = None

    def start(self):
        if not self.cfg.get("hamlib_launch", True):
            return
        if not self.cfg.get("hamlib_port"):
            self.last_error = "Choose the radio's COM port in Settings."
            return
        exe = find_rigctld(self.cfg.get("rigctld_path", ""))
        if not exe:
            self.last_error = "rigctld (Hamlib) was not found."
            return
        args = [exe, "-m", str(self.cfg.get("hamlib_model") or 1042), "-r", str(self.cfg["hamlib_port"]),
                "-T", "127.0.0.1", "-t", str(self.port)]
        if str(self.cfg.get("hamlib_baud") or "").strip():
            args += ["-s", str(self.cfg["hamlib_baud"]).strip()]
        extra = (self.cfg.get("hamlib_extra") or "").split()
        args += extra
        self.host = "127.0.0.1"
        logpath = os.path.join(data_dir(), "rigctld.log")
        self._log = open(logpath, "w", encoding="utf-8")
        log.info("starting %s", " ".join(args))
        self.proc = subprocess.Popen(args, stdout=self._log, stderr=subprocess.STDOUT,
                                     creationflags=CREATE_NO_WINDOW)
        time.sleep(1.0)
        if self.proc.poll() is not None:
            self.last_error = f"rigctld stopped right away. See {logpath}"

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self._log:
            self._log.close()
            self._log = None

    def _cmd(self, cmd):
        if self.cfg.get("hamlib_launch", True) and (self.proc is None or self.proc.poll() is not None):
            raise RadioError(self.last_error or "rigctld is not running. Check Settings > Radio.")
        with self.lock:
            try:
                with socket.create_connection((self.host, self.port), timeout=3) as s:
                    s.settimeout(5)
                    s.sendall((cmd + "\n").encode("ascii"))
                    data = b""
                    # Get commands answer with value lines; set commands answer 'RPRT n'
                    end = time.time() + 5
                    while time.time() < end:
                        try:
                            chunk = s.recv(1024)
                        except socket.timeout:
                            break
                        if not chunk:
                            break
                        data += chunk
                        text = data.decode("ascii", errors="replace")
                        if "RPRT" in text or (cmd in ("f", "m") and text.count("\n") >= (1 if cmd == "f" else 2)):
                            break
            except OSError as e:
                self.last_error = f"Can't reach rigctld at {self.host}:{self.port} ({e})"
                raise RadioError(self.last_error)
        text = data.decode("ascii", errors="replace").strip()
        m = re.search(r"RPRT (-?\d+)", text)
        if m and m.group(1) != "0":
            self.last_error = f"Hamlib error {m.group(1)} for '{cmd}'"
            raise RadioError(self.last_error)
        return text

    def tune(self, khz, generic_mode):
        hz = int(round(float(khz) * 1000))
        # Mode first: on some radios a mode change moves the dial, so the frequency goes last
        if generic_mode and self.cfg.get("set_mode", True):
            mode = (self.cfg.get("mode_map") or {}).get(generic_mode) or HAMLIB_MODES.get(generic_mode)
            if mode:
                self._cmd(f"M {mode} 0")
        self._cmd(f"F {hz}")
        # Read it back and send it once more if the radio landed somewhere else
        try:
            got = self._cmd("f").splitlines()
            if got and got[0].strip().isdigit() and abs(int(got[0]) - hz) > 20:
                time.sleep(0.2)
                self._cmd(f"F {hz}")
        except RadioError:
            pass
        self.last_error = ""

    def status(self):
        f = self._cmd("f").splitlines()
        m = self._cmd("m").splitlines()
        self.last_error = ""
        return {"freq_khz": float(f[0]) / 1000 if f and f[0].strip().isdigit() else None,
                "mode": m[0] if m else ""}


class _TimeoutTransport(xmlrpc.client.Transport):
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = 3
        return conn


class FlrigRadio:
    def __init__(self, cfg):
        self.cfg = cfg
        self.url = f"http://{cfg.get('flrig_host') or '127.0.0.1'}:{int(cfg.get('flrig_port') or 12345)}"
        self.lock = threading.Lock()
        self.last_error = ""
        self._modes = None

    def start(self):
        pass

    def stop(self):
        pass

    def _proxy(self):
        return xmlrpc.client.ServerProxy(self.url, transport=_TimeoutTransport())

    def _call(self, name, *args):
        with self.lock:
            try:
                fn = self._proxy()
                for part in name.split("."):
                    fn = getattr(fn, part)
                return fn(*args)
            except (OSError, xmlrpc.client.Error) as e:
                self.last_error = f"Can't reach flrig at {self.url} ({e})"
                raise RadioError(self.last_error)

    def _pick_mode(self, generic):
        override = (self.cfg.get("mode_map") or {}).get(generic)
        if override:
            return override
        if self._modes is None:
            try:
                self._modes = [str(m).upper() for m in self._call("rig.get_modes")]
            except RadioError:
                self._modes = []
        for cand in FLRIG_MODES.get(generic, []):
            if not self._modes or cand in self._modes:
                return cand
        return None

    def tune(self, khz, generic_mode):
        hz = float(khz) * 1000.0
        # Mode first: on some radios a mode change moves the dial, so the frequency goes last
        if generic_mode and self.cfg.get("set_mode", True):
            mode = self._pick_mode(generic_mode)
            if mode:
                self._call("rig.set_mode", mode)
        self._call("rig.set_frequency", hz)
        # Read it back and send it once more if the radio landed somewhere else
        try:
            time.sleep(0.15)
            got = float(self._call("rig.get_vfo"))
            if abs(got - hz) > 20:
                self._call("rig.set_frequency", hz)
        except (RadioError, TypeError, ValueError):
            pass
        self.last_error = ""

    def status(self):
        f = self._call("rig.get_vfo")
        m = self._call("rig.get_mode")
        self.last_error = ""
        try:
            khz = float(f) / 1000
        except (TypeError, ValueError):
            khz = None
        return {"freq_khz": khz, "mode": str(m)}


class RadioManager:
    def __init__(self, config):
        self.config = config
        self.radio = None
        self.lock = threading.Lock()

    def apply_settings(self):
        with self.lock:
            if self.radio:
                self.radio.stop()
            cfg = dict(self.config.get("radio"))
            backend = cfg.get("backend")
            self.radio = HamlibRadio(cfg) if backend == "hamlib" else FlrigRadio(cfg) if backend == "flrig" else None
            if self.radio:
                try:
                    self.radio.start()
                except OSError as e:
                    self.radio.last_error = str(e)

    def stop(self):
        with self.lock:
            if self.radio:
                self.radio.stop()

    def tune(self, khz, generic_mode):
        r = self.radio
        if not r:
            raise RadioError("No radio is set up. Open Settings > Radio.")
        r.tune(khz, generic_mode)

    def status(self):
        r = self.radio
        if not r:
            return {"connected": False, "backend": "none", "error": ""}
        backend = self.config.get("radio", "backend")
        try:
            st = r.status()
            st.update(connected=True, backend=backend, error="")
            return st
        except RadioError as e:
            return {"connected": False, "backend": backend, "error": str(e) or r.last_error}
