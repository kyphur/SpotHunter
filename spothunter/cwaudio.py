"""Sound input for the CW decoder: reads the radio's USB sound card and feeds CwEngine.

Only ever opens an INPUT. The radio's USB sound card output is its transmit audio, so
nothing here plays sound anywhere.
"""

import logging
import queue
import threading

import numpy as np

from .cwdsp import FS, HOP, CwEngine

log = logging.getLogger(__name__)

# Preferred Windows sound systems, best first. WASAPI shares the input with other programs
# (WSJT-X, fldigi) and converts the rate for us; MME also converts and works everywhere.
_HOSTAPI_ORDER = ["Windows WASAPI", "MME", "Windows DirectSound"]
# what radios' USB sound cards call themselves
RADIO_NAMES = ["USB AUDIO  CODEC", "USB AUDIO CODEC", "USB Audio", "C-Media"]


def list_inputs():
    """Sound inputs as [{'name', 'hostapi'}], one entry per device name (best sound system)."""
    import sounddevice as sd
    apis = [a["name"] for a in sd.query_hostapis()]
    best = {}
    for i, d in enumerate(sd.query_devices()):
        api = apis[d["hostapi"]]
        if d["max_input_channels"] < 1 or api not in _HOSTAPI_ORDER:
            continue
        name = d["name"]
        rank = _HOSTAPI_ORDER.index(api)
        if name not in best or rank < best[name][0]:
            best[name] = (rank, i, api)
    return [{"name": n, "index": v[1], "hostapi": v[2]} for n, v in sorted(best.items(), key=lambda kv: kv[0])]


def find_input(wanted=""):
    """Device index for the named input, or the first one that looks like a radio, or None."""
    inputs = list_inputs()
    if wanted:
        for d in inputs:
            if d["name"] == wanted:
                return d
    for key in RADIO_NAMES:
        for d in inputs:
            if key.lower() in d["name"].lower():
                return d
    return None


class CwAudio:
    """Reads the sound card on a background thread and runs the decoder on another."""

    def __init__(self, device_name=""):
        self.device_name = device_name
        self.engine = CwEngine()
        self.input_name = ""
        self.error = None
        self._stream = None
        self._queue = queue.Queue(maxsize=200)
        self._thread = None
        self._running = False
        self.dropped = 0

    def start(self):
        if self._running:
            return True
        import sounddevice as sd
        dev = find_input(self.device_name)
        if dev is None:
            self.error = "No radio sound card found"
            return False
        extra = None
        if dev["hostapi"] == "Windows WASAPI":
            extra = sd.WasapiSettings(auto_convert=True)   # the card may run at 44.1 kHz
        try:
            self._stream = sd.InputStream(device=dev["index"], samplerate=FS, channels=2,
                                          dtype="float32", blocksize=HOP, callback=self._callback,
                                          extra_settings=extra)
            self._stream.start()
        except Exception as e:   # noqa: BLE001 - any sound system error ends up here
            log.warning("CW audio: could not open %s (%s): %s", dev["name"], dev["hostapi"], e)
            self.error = f"Could not open {dev['name']}: {e}"
            self._stream = None
            return False
        self.input_name = dev["name"]
        self.error = None
        self._running = True
        self._thread = threading.Thread(target=self._run, name="cw-decoder", daemon=True)
        self._thread.start()
        log.info("CW audio: listening to %s (%s)", dev["name"], dev["hostapi"])
        return True

    def stop(self):
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:   # noqa: BLE001
                pass
            self._stream = None
        if self._thread is not None:
            self._thread.join(2)
            self._thread = None

    def _callback(self, indata, frames, time_info, status):
        # sound thread: just hand the samples on (stereo mixed to mono)
        try:
            self._queue.put_nowait(indata.mean(axis=1).copy())
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while self._running:
            try:
                blk = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.engine.feed(blk)
            except Exception:   # noqa: BLE001 - keep listening after a bad block
                log.exception("CW decoder error")

    @property
    def running(self):
        return self._running
