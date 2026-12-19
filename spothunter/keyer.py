"""CW keyer: sends typed text as Morse by switching a COM port's DTR or RTS line.

Letters are keyed as they are typed (like N1MM): send() adds to the queue, backspace()
takes back letters not sent yet, stop() releases the key at once and drops the rest.

Safety: the key line is set to key-up as soon as the port opens, after every element,
on stop, on any error and when the keyer closes. A watchdog releases the key if it has
been down for more than MAX_KEY_DOWN seconds (the longest dash, at 5 wpm, is 0.72 s).
"""

import collections
import ctypes
import logging
import os
import threading
import time

log = logging.getLogger(__name__)

MAX_KEY_DOWN = 1.5
MIN_WPM, MAX_WPM = 5, 50

MORSE = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.", "H": "....",
    "I": "..", "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.", "O": "---", "P": ".--.",
    "Q": "--.-", "R": ".-.", "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-",
    "Y": "-.--", "Z": "--..",
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-", "5": ".....",
    "6": "-....", "7": "--...", "8": "---..", "9": "----.",
    ".": ".-.-.-", ",": "--..--", "?": "..--..", "/": "-..-.", "=": "-...-", "-": "-....-",
    "+": ".-.-.",     # AR
    "<": "...-.-",    # SK
    ">": "-.--.",     # KN
    "'": ".----.", ":": "---...", "@": ".--.-.",
}


class KeyerError(Exception):
    pass


# ---------------------------------------------------------------------------- COM port line

class ComKeyLine:
    """One control line (DTR or RTS) of a Windows COM port, used as a straight key."""

    _SETRTS, _CLRRTS, _SETDTR, _CLRDTR = 3, 4, 5, 6

    def __init__(self, port, line="DTR"):
        if os.name != "nt":
            raise KeyerError("The keyer needs Windows.")
        self.port = port
        self.line = "RTS" if str(line).upper() == "RTS" else "DTR"
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                    ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        k32.EscapeCommFunction.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._k32 = k32
        h = k32.CreateFileW("\\\\.\\" + port, 0xC0000000, 0, None, 3, 0, None)   # read/write, open existing
        if h is None or h == ctypes.c_void_p(-1).value:
            err = ctypes.get_last_error()
            if err == 5:
                raise KeyerError(f"{port} is in use by another program (flrig's CW keyer, a logger, ...).")
            if err == 2:
                raise KeyerError(f"{port} was not found. Is the radio on and plugged in?")
            raise KeyerError(f"Could not open {port} (Windows error {err}).")
        self._h = h
        # key-up on both lines straight away, whatever the port was left in
        k32.EscapeCommFunction(h, self._CLRDTR)
        k32.EscapeCommFunction(h, self._CLRRTS)

    def set(self, down):
        h = self._h
        if h is None:
            return
        if self.line == "DTR":
            fn = self._SETDTR if down else self._CLRDTR
        else:
            fn = self._SETRTS if down else self._CLRRTS
        if not self._k32.EscapeCommFunction(h, fn) and down:
            raise KeyerError(f"Lost {self.port} (Windows error {ctypes.get_last_error()}).")

    def close(self):
        h, self._h = self._h, None
        if h is not None:
            self._k32.EscapeCommFunction(h, self._CLRDTR)
            self._k32.EscapeCommFunction(h, self._CLRRTS)
            self._k32.CloseHandle(h)


# ---------------------------------------------------------------------------- timing

class _Timer:
    """Accurate waits: Windows' 1 ms timer while keying, then a short spin to the exact time."""

    def __init__(self):
        self._winmm = ctypes.WinDLL("winmm") if os.name == "nt" else None
        self._on = False

    def fine(self, on):
        if self._winmm and on != self._on:
            (self._winmm.timeBeginPeriod if on else self._winmm.timeEndPeriod)(1)
            self._on = on

    @staticmethod
    def until(t, abort):
        """Wait until perf_counter() reaches t. Returns False if abort() became true."""
        while True:
            left = t - time.perf_counter()
            if abort():
                return False
            if left <= 0:
                return True
            if left > 0.003:
                time.sleep(min(left - 0.002, 0.02))


class Keyer:
    """Sends text through a key line. line_factory() opens the line when it is first needed."""

    def __init__(self, line_factory, wpm=20):
        self._factory = line_factory
        self._line = None
        self.wpm = max(MIN_WPM, min(MAX_WPM, int(wpm)))
        self._pending = collections.deque()
        self._sent = ""
        self._cv = threading.Condition()
        self._abort = False
        self._closed = False
        self._down_since = None
        self._busy = False         # a letter is being sent right now
        self.error = ""
        self._timer = _Timer()
        self._thread = threading.Thread(target=self._run, name="keyer", daemon=True)
        self._thread.start()
        self._dog = threading.Thread(target=self._watchdog, name="keyer-watchdog", daemon=True)
        self._dog.start()

    # ---- control (any thread) -----------------------------------------------------------
    def send(self, text):
        with self._cv:
            for ch in str(text).upper():
                if ch in MORSE or ch == " ":
                    self._pending.append(ch)
            self._abort = False
            self._cv.notify_all()

    def backspace(self):
        """Takes back the last letter that has not been sent. True if there was one."""
        with self._cv:
            if self._pending:
                self._pending.pop()
                return True
            return False

    def stop(self):
        """Key up now and forget everything not sent."""
        with self._cv:
            self._pending.clear()
            self._abort = True
            self._cv.notify_all()
        self._key(False)

    def set_wpm(self, wpm):
        self.wpm = max(MIN_WPM, min(MAX_WPM, int(wpm)))

    def status(self):
        with self._cv:
            return {"wpm": self.wpm, "sent": self._sent[-120:], "pending": "".join(self._pending),
                    "keying": bool(self._pending) or self._busy or self._down_since is not None,
                    "error": self.error}

    def close(self):
        self.stop()
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        self._thread.join(2)
        self._release_line()

    # ---- sending (keyer thread) ---------------------------------------------------------
    def _key(self, down):
        line = self._line
        if line is None:
            self._down_since = None
            return
        try:
            line.set(down)
        except Exception as e:   # noqa: BLE001 - any failure: key up and report
            self.error = str(e)
            log.warning("keyer: %s", e)
            self._release_line()
            down = False
        self._down_since = time.perf_counter() if down else None

    def _release_line(self):
        line, self._line = self._line, None
        self._down_since = None
        if line is not None:
            try:
                line.close()
            except Exception:   # noqa: BLE001
                pass

    def _aborted(self):
        return self._abort or self._closed

    def _run(self):
        while True:
            with self._cv:
                while not self._pending and not self._closed:
                    self._timer.fine(False)
                    self._cv.wait(0.5)
                if self._closed:
                    self._timer.fine(False)
                    return
                ch = self._pending.popleft()
                self._busy = True
                self._abort = False
            self._timer.fine(True)
            if self._line is None:
                try:
                    self._line = self._factory()
                    self.error = ""
                except Exception as e:   # noqa: BLE001
                    self.error = str(e)
                    log.warning("keyer: %s", e)
                    with self._cv:
                        self._pending.clear()
                        self._busy = False
                    continue
            dot = 1.2 / self.wpm
            t = time.perf_counter()
            if ch == " ":
                # a letter already ends with 3 dots of space; a word gap is 7
                ok = _Timer.until(t + 4 * dot, self._aborted)
            else:
                ok = True
                for el in MORSE[ch]:
                    if self._aborted():
                        ok = False
                        break
                    self._key(True)
                    t += dot * (3 if el == "-" else 1)
                    ok = _Timer.until(t, self._aborted)
                    self._key(False)
                    if not ok:
                        break
                    t += dot
                    ok = _Timer.until(t, self._aborted)
                    if not ok:
                        break
                if ok:
                    ok = _Timer.until(t + 2 * dot, self._aborted)
            self._key(False)
            with self._cv:
                if ok:
                    self._sent = (self._sent + ch)[-400:]
                self._busy = False

    def _watchdog(self):
        while not self._closed:
            since = self._down_since
            if since is not None and time.perf_counter() - since > MAX_KEY_DOWN:
                log.warning("keyer: key held down too long, releasing")
                self.error = "Key was held down too long and was released."
                self.stop()
            time.sleep(0.1)
