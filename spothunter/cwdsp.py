"""CW decoding: a port of CWdroid's decoder (github.com/kyphur/CWdroid) to Python.

Audio (48 kHz mono, floats -1..1) goes into CwEngine.feed(). Thirty times a second the
engine makes a spectrum, finds CW signals in the 200-2800 Hz audio band and keeps up to
eight decoders on them, one per signal (CwSkimmer). Each decoder (CwDecoder) mixes its
signal down to 0 Hz, filters it to about 80 Hz wide, follows the envelope and turns the
key-down / key-up timing into text.

The logic follows the Android code closely so both apps copy the same way; only the
48 kHz part of each decoder is done in numpy blocks instead of sample by sample.
Nothing here touches sound cards or the radio: see cwaudio.py for that.
"""

import base64
import collections
import math
import re

import numpy as np

FS = 48000
N = 4096            # FFT size: 11.7 Hz bins
HOP = 1600          # 30 spectrum frames a second
LO_HZ, HI_HZ = 200, 2800
CENTRE_HZ = (LO_HZ + HI_HZ) // 2


def _jround(x):
    """Java's Math.round (halves go up), so results match the Android app."""
    return int(math.floor(x + 0.5))


# ---------------------------------------------------------------------------- decoder

DEC = 48            # 48 kHz -> 1 kHz
MA = 8              # moving-average length at 1 kHz (two in cascade)
GLITCH_MS = 6       # ignore on/off flickers shorter than this
_LP = 1 - math.exp(-2 * math.pi * 150.0 / FS)
# Two one-pole low-pass stages in cascade (as on Android), written out as one FIR:
# impulse response a^2 (n+1) (1-a)^n, cut off where it has died away (below 2e-6).
_TAPS = 1024
_H = (_LP * _LP) * (np.arange(_TAPS) + 1) * (1 - _LP) ** np.arange(_TAPS)
HISTORY = _TAPS - 1  # audio the decoders need from before each block

_TABLE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F",
    "--.": "G", "....": "H", "..": "I", ".---": "J", "-.-": "K", ".-..": "L",
    "--": "M", "-.": "N", "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R",
    "...": "S", "-": "T", "..-": "U", "...-": "V", ".--": "W", "-..-": "X",
    "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4",
    ".....": "5", "-....": "6", "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", "-..-.": "/", "-...-": "=",
    ".-.-.": "<AR>", "...-.-": "<SK>", "-.--.": "<KN>", "-....-": "-",
    ".----.": "'", "---...": ":", ".--.-.": "@", "........": "<HH>",
}


def lookup(code):
    return _TABLE.get(code, "*")


class CwDecoder:
    """One Morse decoder, kept on one signal by the skimmer."""

    def __init__(self):
        self.text = ""
        self.wpm = 0
        self.locked = False
        self.target_rel = math.nan   # Hz, audio frequency of the signal
        self._out = ""
        self._symbol = ""
        self._phase = 0.0            # mixer phase at the start of the next block
        self._w = 0.0                # mixer step per sample
        # two moving averages at 1 kHz (complex)
        self._m1 = [0j] * MA
        self._m2 = [0j] * MA
        self._s1 = 0j
        self._s2 = 0j
        self._m_idx = 0
        self._new_signal()

    # ------------------------------------------------------------------ tracking

    def lock_to(self, hz):
        """Starts decoding a new signal at audio frequency hz."""
        self._new_signal()
        self._out = ""
        self.text = ""
        self.wpm = 0
        self._set_target(hz)

    def nudge(self, hz):
        """Follows small drifts of the same signal."""
        self._set_target(self.target_rel + (hz - self.target_rel) * 0.1)

    def shift(self, d):
        if self.locked:
            self._set_target(self.target_rel - d)

    def key_down(self):
        return self.locked and self._state

    def release(self):
        self.locked = False
        self.target_rel = math.nan

    def clear(self):
        self._out = ""
        self.text = ""

    def _set_target(self, hz):
        self.target_rel = hz
        self.locked = True
        self._w = -2 * math.pi * hz / FS

    def _new_signal(self):
        self._symbol = ""
        self._char_pending = False
        self._peak = 0.0
        self._noise = 0.0
        self._warm = 0
        self._marks = []
        self._speed_ok = False
        self._dot = 60.0
        self._gaps = []
        self._learned_char_gap = 0.0
        self._long_gaps = []
        self._learned_word_gap = 0.0
        self._state = False
        self._run = 0
        self._pend = 0
        self._space_done = True

    # ------------------------------------------------------------------ samples

    def block(self, ext, outs):
        """One audio block. ext: HISTORY samples from before the block, then the block.
        outs: positions in the block where a 1 kHz sample is due."""
        if not self.locked:
            return
        n_blk = len(ext) - HISTORY
        t = np.arange(-HISTORY, n_blk)
        osc = np.exp(1j * (self._phase + self._w * t))
        mixed = ext * osc
        if len(outs):
            # y[j] = sum_k h[k] * mixed[j - k]   (j is a position in the block)
            idx = outs[:, None] + HISTORY - np.arange(_TAPS)[None, :]
            ys = mixed[idx] @ _H
            for y in ys:
                self._env1k(complex(y))
        self._phase = math.fmod(self._phase + self._w * n_blk, 2 * math.pi)

    def _env1k(self, y):
        i = self._m_idx
        self._s1 += y - self._m1[i]
        self._m1[i] = y
        a = self._s1 / MA
        self._s2 += a - self._m2[i]
        self._m2[i] = a
        self._m_idx = (i + 1) % MA
        e = abs(self._s2 / MA)

        # adaptive levels: noise = average envelope while the key is up,
        # peak = recent key-down level, slowly sinking towards the noise
        if self._warm < 300:     # first 0.3 s: filters settle, then learn the noise
            self._warm += 1
            if self._warm > 30:
                self._noise += (e - self._noise) * 0.05
            self._peak = self._noise
            return
        if not self._state:
            self._noise += (e - self._noise) * (0.02 if e < self._noise else 0.005)
        if e > self._peak:
            self._peak = e
        else:
            self._peak -= (self._peak - self._noise) * 0.0008
        strong = self._peak > self._noise * 6.0
        hi = self._noise + 0.55 * (self._peak - self._noise)
        lo = self._noise + 0.40 * (self._peak - self._noise)
        on = strong and (e > lo if self._state else e > hi)

        self._run += 1
        if on == self._state:
            self._pend = 0
        else:
            self._pend += 1
            if self._pend >= GLITCH_MS:
                self._end_run(self._state, self._run - self._pend)
                self._state = on
                self._run = self._pend
                self._pend = 0
        if not self._state:
            if self._char_pending and self._run > self._char_gap():
                self._flush_char()
            if not self._space_done and self._run > self._word_gap():
                self._emit(" ")
                self._space_done = True

    def _char_gap(self):
        """Silence that ends a character: learned from this sender's gaps, else 2.5 dots."""
        g = self._learned_char_gap if self._learned_char_gap > 0 else 2.5 * self._dot
        return max(1.5 * self._dot, min(2.5 * self._dot, g))

    def _word_gap(self):
        """Silence that ends a word: 6 dots, or longer for Farnsworth spacing."""
        return max(6 * self._dot, self._learned_word_gap)

    def _learn_word_gap(self):
        if len(self._long_gaps) < 5:
            return
        g = sorted(self._long_gaps)
        letter = g[len(g) // 4]
        self._learned_word_gap = 1.7 * letter if letter > 5 * self._dot else 0.0

    def _learn_gaps(self):
        if len(self._gaps) < 12:
            return
        g = sorted(self._gaps)
        best_ratio, split = 0.0, 0.0
        for i in range(3, len(g) - 2):     # at least 3 gaps on each side
            r = g[i] / max(1, g[i - 1])
            if r > best_ratio:
                best_ratio = r
                split = math.sqrt(g[i] * g[i - 1])
        self._learned_char_gap = split if best_ratio >= 1.5 else 0.0

    @staticmethod
    def _push(lst, v, cap):
        lst.append(v)
        if len(lst) > cap:
            del lst[0]

    def _end_run(self, was_mark, length):
        dot = self._dot
        if not was_mark:
            if 0.3 * dot < length < 6 * dot:
                self._push(self._gaps, length, 40)
                self._learn_gaps()
            if self._char_gap() < length < 100 * dot:
                self._push(self._long_gaps, length, 30)
                self._learn_word_gap()
            return
        if length > 12 * dot and length > 400:    # a long carrier, not Morse
            self._symbol = ""
            self._char_pending = False
            return
        if length < 0.25 * dot and length < 20:   # a noise blip, not an element
            return
        self._symbol += "." if length < 2 * dot else "-"
        self._char_pending = True
        self._space_done = False
        self._push(self._marks, length, 24)
        self._update_speed()
        if len(self._symbol) > 7:                # runaway: give up on this character
            if self._speed_ok:
                self._emit("*")
            self._symbol = ""
            self._char_pending = False

    def _update_speed(self):
        """Splits recent marks into dots and dashes at the split that fits best."""
        if len(self._marks) < 4:
            return
        m = sorted(self._marks)
        n = len(m)
        best_score, est = float("inf"), 0.0
        for split in range(1, n):
            dots = sum(m[:split]) / split
            dashes = sum(m[split:]) / (n - split)
            ratio = dashes / max(1, dots)
            if ratio < 2 or ratio > 4.5:
                continue
            unit = (dots + dashes / 3) / 2
            err = sum(abs(x - dots) for x in m[:split]) + sum(abs(x - dashes) for x in m[split:])
            score = err / (n * unit) + abs(ratio - 3) * 0.2
            if score < best_score:
                best_score = score
                est = unit
        if est <= 0:
            return
        if not self._speed_ok:   # first good look at the speed: jump straight to it
            self._speed_ok = True
            self._dot = max(25.0, min(250.0, est))
        else:
            self._dot = max(25.0, min(250.0, self._dot * 0.7 + est * 0.3))
        self.wpm = _jround(1200 / self._dot)

    def _flush_char(self):
        if self._symbol:
            c = lookup(self._symbol)
            if self._speed_ok or c != "*":
                self._emit(c)
        self._symbol = ""
        self._char_pending = False

    def _emit(self, s):
        if s == " " and (not self._out or self._out[-1] == " "):
            return
        self._out += s
        if len(self._out) > 400:
            self._out = self._out[-300:]
        self.text = self._out


# ---------------------------------------------------------------------------- skimmer

CHANNELS = 8
WINDOW_HZ = 2000
FPS = FS // HOP
NEW_DB, KEEP_DB = 14, 8
RELEASE_FRAMES = 30 * FPS     # silent this long: let go
STEAL_FRAMES = 4 * FPS        # may be reused if all are busy


class Channel:
    def __init__(self):
        self.dec = CwDecoder()
        self.abs_hz = 0
        self.active = False
        self.last_seen = 0
        self.last_db = -999.0     # recent key-down level, slowly sinking
        self.skirt_frames = 0
        self.locked_at = 0
        self.both = [0.0] * CHANNELS
        self.either = [0.0] * CHANNELS

    def showable(self):
        """Worth a line on screen: recent text is more than stray E/T/I noise."""
        if not self.active:
            return False
        t = self.dec.text[-60:]
        real = junk = 0
        for c in t:
            if c == " ":
                continue
            if c in "ETI*":
                junk += 1
            else:
                real += 1
        return real >= 3 and junk < real * 1.5


def _is_skirt(hz, db, strong_hz, strong_db):
    """True if a peak is probably the spread-out edge of a much stronger signal nearby."""
    dist = abs(hz - strong_hz)
    if dist < 70:
        return True
    if dist > 900:
        return False
    return strong_db - db > 10 + 0.1 * dist


class CwSkimmer:
    """Several decoders at once, each kept on its own signal."""

    def __init__(self):
        self.ch = [Channel() for _ in range(CHANNELS)]
        self._frame = 0
        self._last_centre = math.nan
        self._cand_hz = [0.0] * 16
        self._cand_count = [0] * 16
        self._cand_frame = [0] * 16

    def block(self, ext, outs):
        for c in self.ch:
            if c.active:
                c.dec.block(ext, outs)

    def clear_text(self):
        for c in self.ch:
            c.dec.clear()

    def frame(self, db, floor, iq_centre, dial_rel):
        """One FFT frame. db: whitened spectrum, bin N/2 = 0 Hz; dial_rel: middle of the search."""
        self._frame += 1
        frame = self._frame
        ch = self.ch
        n = len(db)
        bin_hz = FS / n

        if not math.isnan(self._last_centre) and self._last_centre != iq_centre:
            d = iq_centre - self._last_centre
            for c in ch:
                if c.active:
                    c.dec.shift(d)
        self._last_centre = iq_centre

        # peaks near the middle, strongest first
        c0 = n // 2 + _jround(dial_rel / bin_hz)
        span = math.ceil(WINDOW_HZ / bin_hz)
        k0, k1 = max(4, c0 - span), min(n - 5, c0 + span)
        seg = db[k0 - 3:k1 + 4]
        # local maxima, as on Android: higher than the 3 bins below, at least the 3 above
        v = seg[3:-3]
        ok = v >= floor + KEEP_DB
        for j in range(1, 4):
            ok &= seg[3 - j:len(seg) - 3 - j] <= v
            ok &= seg[3 + j:len(seg) - 3 + j] < v
        peaks = []
        for k in (np.nonzero(ok)[0] + k0):
            v = float(db[k])
            y0, y2 = float(db[k - 1]), float(db[k + 1])
            den = y0 - 2 * v + y2
            frac = max(-0.5, min(0.5, 0.5 * (y0 - y2) / den)) if den < 0 else 0.0
            peaks.append(((k + frac - n // 2) * bin_hz, v))
        peaks.sort(key=lambda p: -p[1])   # stable: equal levels keep low-to-high order
        peaks = peaks[:24]
        pk = [p[0] for p in peaks]
        pk_db = [p[1] for p in peaks]
        np_ = len(pk)
        used = [False] * np_

        # busy decoders follow their own signal
        for c in ch:
            if not c.active:
                continue
            t = c.dec.target_rel
            best = -1
            for p in range(np_):
                if used[p] or abs(pk[p] - t) > 30:
                    continue
                if best < 0 or abs(pk[p] - t) < abs(pk[best] - t):
                    best = p
            c.last_db -= 0.1
            if best >= 0:
                used[best] = True
                c.dec.nudge(pk[best])
                c.last_seen = frame
                c.last_db = max(c.last_db, pk_db[best])
        # skirts and key clicks right next to a busy signal are not new signals
        for p in range(np_):
            if used[p]:
                continue
            for c in ch:
                if c.active and abs(pk[p] - c.dec.target_rel) < 70:
                    used[p] = True
                    break
        # new signals: strong, and seen in several frames in a row
        for p in range(np_):
            if used[p] or pk_db[p] < floor + NEW_DB:
                continue
            skirt = False
            for q in range(p):
                if _is_skirt(pk[p], pk_db[p], pk[q], pk_db[q]):
                    skirt = True
                    break
            if not skirt:
                for c in ch:
                    if c.active and frame - c.last_seen < FPS and \
                            _is_skirt(pk[p], pk_db[p], c.dec.target_rel, c.last_db):
                        skirt = True
                        break
            if skirt:
                continue
            if self._seen_enough(pk[p]):
                self._assign(pk[p])
        # keying overlap between channels (a signal's clicks key in step with it)
        for a in range(CHANNELS):
            c = ch[a]
            if not c.active:
                continue
            kc = c.dec.key_down()
            for b in range(CHANNELS):
                o = ch[b]
                if a == b or not o.active:
                    continue
                ko = o.dec.key_down()
                if kc or ko:
                    c.either[b] += (1 - c.either[b]) * 0.02
                    c.both[b] += ((1 if kc and ko else 0) - c.both[b]) * 0.02
                else:
                    c.either[b] *= 0.995
                    c.both[b] *= 0.995
        # release silent or far-off signals, and edges of a stronger signal
        for a in range(CHANNELS):
            c = ch[a]
            if not c.active:
                continue
            skirt = False
            for b in range(CHANNELS):
                o = ch[b]
                if o is c or not o.active or o.last_db <= c.last_db:
                    continue
                if frame - o.last_seen <= FPS and \
                        _is_skirt(c.dec.target_rel, c.last_db, o.dec.target_rel, o.last_db):
                    skirt = True
                # keyed in step with a stronger signal most of the time: its clicks
                if c.either[b] > 0.3 and c.both[b] > 0.75 * c.either[b]:
                    skirt = True
            c.skirt_frames = c.skirt_frames + 1 if skirt else 0
            if c.skirt_frames > 2 * FPS:
                c.active = False
                c.dec.release()
                continue
            off = c.dec.target_rel - dial_rel
            if frame - c.last_seen > RELEASE_FRAMES or abs(off) > WINDOW_HZ + 500:
                c.active = False
                c.dec.release()
            else:
                c.abs_hz = _jround(iq_centre + c.dec.target_rel)

    def _seen_enough(self, hz):
        frame = self._frame
        slot, oldest = -1, 0
        for i in range(16):
            if frame - self._cand_frame[i] <= 2 and abs(self._cand_hz[i] - hz) < 25:
                slot = i
                break
            if self._cand_frame[i] < self._cand_frame[oldest]:
                oldest = i
        if slot < 0:
            slot = oldest
            self._cand_count[slot] = 0
        self._cand_hz[slot] = hz
        self._cand_frame[slot] = frame
        self._cand_count[slot] += 1
        return self._cand_count[slot] >= 4

    def _assign(self, hz):
        frame = self._frame
        pick = next((c for c in self.ch if not c.active), None)
        if pick is None:   # all busy: take over the weakest one decoding nothing useful
            for c in self.ch:
                if frame - c.locked_at > 10 * FPS and not c.showable() and \
                        (pick is None or c.last_db < pick.last_db):
                    pick = c
        if pick is None:   # otherwise the one silent longest, if it has been a while
            for c in self.ch:
                if pick is None or c.last_seen < pick.last_seen:
                    pick = c
            if frame - pick.last_seen < STEAL_FRAMES:
                return
        pick.dec.lock_to(hz)
        pick.last_seen = frame
        pick.locked_at = frame
        pick.last_db = -999.0
        pick.skirt_frames = 0
        me = self.ch.index(pick)
        pick.both = [0.0] * CHANNELS
        pick.either = [0.0] * CHANNELS
        for o in self.ch:
            o.both[me] = 0.0
            o.either[me] = 0.0
        pick.active = True


# ---------------------------------------------------------------------------- engine

class CwEngine:
    """Audio in, decoded signals and a waterfall row out. Call feed() from the audio thread."""

    def __init__(self):
        self.skim = CwSkimmer()
        self.lo_bin = int(math.floor(LO_HZ * N / FS))
        self.hi_bin = int(math.ceil(HI_HZ * N / FS))
        self.row = np.zeros(self.hi_bin - self.lo_bin + 1)   # waterfall: dB above display noise
        self.level_db = -120.0
        self.frames = 0
        # recent waterfall rows for the page: (number, base64 of bytes, 5 per dB above the noise)
        self._rows = collections.deque(maxlen=90)
        self._window = np.hanning(N)        # 0.5 - 0.5 cos(2 pi i / (N-1)), as on Android
        self._ring = np.zeros(N)
        self._hist = np.zeros(HISTORY)
        self._pending = np.zeros(0)
        self._sample_no = 0                 # samples processed so far
        self._avg = np.zeros(N // 2)
        self._noise = np.zeros(N // 2)
        self._disp_noise = np.zeros(N // 2)
        self._noise_init = False
        self._db = np.full(N, -200.0)

    def feed(self, samples):
        x = np.concatenate([self._pending, np.asarray(samples, dtype=np.float64)])
        pos = 0
        while len(x) - pos >= HOP:
            self._block(x[pos:pos + HOP])
            pos += HOP
        self._pending = x[pos:]

    def _block(self, blk):
        self.level_db = 20 * math.log10(float(np.max(np.abs(blk))) + 1e-9)
        # 1 kHz samples fall on every 48th sample of the whole stream
        first = (-(self._sample_no + 1)) % DEC
        outs = np.arange(first, HOP, DEC)
        ext = np.concatenate([self._hist, blk])
        self.skim.block(ext, outs)
        self._hist = ext[-HISTORY:]
        self._sample_no += HOP
        self._ring = np.concatenate([self._ring[HOP:], blk])
        self._spectrum()

    def _spectrum(self):
        spec = np.fft.rfft(self._ring * self._window)[:N // 2]
        p = spec.real ** 2 + spec.imag ** 2
        self._avg += (p - self._avg) * 0.5
        d = 10 * np.log10(self._avg + 1e-20)
        if not self._noise_init:
            self._noise[:] = d
            self._disp_noise[:] = d
            self._noise_init = True
        else:
            # per-pitch noise: falls fast in key-up gaps, rises slowly, so filter shapes cancel
            down = d < self._noise
            self._noise = np.where(down, self._noise + (d - self._noise) * 0.1,
                                   self._noise + np.minimum(d - self._noise, 6) * 0.004)
            # display noise rises far more slowly, so stations stay visible on the waterfall
            down = d < self._disp_noise
            self._disp_noise = np.where(down, self._disp_noise + (d - self._disp_noise) * 0.05,
                                        self._disp_noise + np.minimum(d - self._disp_noise, 6) * 0.0003)
        lo, hi = self.lo_bin, self.hi_bin
        self._db[:] = -200.0
        self._db[N // 2 + lo:N // 2 + hi + 1] = d[lo:hi + 1] - self._noise[lo:hi + 1]
        self.skim.frame(self._db, 0, 0, CENTRE_HZ)
        self.row = d[lo:hi + 1] - self._disp_noise[lo:hi + 1]
        self.frames += 1
        q = np.clip(self.row * 5, 0, 255).astype(np.uint8).tobytes()
        self._rows.append((self.frames, base64.b64encode(q).decode("ascii")))

    def rows_since(self, seq):
        """Waterfall rows newer than seq, oldest first, as (number, base64)."""
        return [r for r in list(self._rows) if r[0] > seq]

    def signals(self):
        """Signals worth showing: list of dicts with audio pitch, wpm, text and call guess."""
        out = []
        for i, c in enumerate(self.skim.ch):
            if c.showable():
                out.append({"ch": i, "pitch": c.abs_hz, "wpm": c.dec.wpm,
                            "text": c.dec.text, "call": guess_call(c.dec.text)})
        out.sort(key=lambda s: s["pitch"])
        return out

    def clear_text(self):
        self.skim.clear_text()


# ---------------------------------------------------------------------------- call guess

# optional prefix like VE3/, a prefix (W, KD, 9A, E7), one or two digits, 1-4 letters, optional /P etc.
_CALL = re.compile(r"(?<![A-Z0-9/])((?:[A-Z0-9]{1,4}/)?(?:[A-Z]{1,2}|\d[A-Z]|[A-Z]\d)\d{1,2}[A-Z]{1,4}"
                   r"(?:/[A-Z0-9]{1,4})?)(?![A-Z0-9/])")


def guess_call(text):
    """The likely callsign in decoded text, or None. Needs to be seen twice, or once after DE."""
    if not text or len(text) < 3:
        return None
    score = {}
    for m in _CALL.finditer(text):
        c = m.group(1)
        s = 1
        st = m.start(1)
        if st >= 3 and text.startswith("DE ", st - 3):
            s += 3
        score[c] = score.get(c, 0) + s
    best, bs = None, 0
    for c, s in score.items():
        if s > bs:
            best, bs = c, s
    return best if bs >= 2 else None
