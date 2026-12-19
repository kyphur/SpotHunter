"""Run the CW decoder on raw recordings (16-bit little-endian mono, 48 kHz, as CWdroid's
test hook saves them) and print every signal it copied.

    py -3.12 tools\\cw_regress.py FOLDER_OR_FILES...

With --check, compares against the known-good copies in EXPECTED and fails if one is missing.
"""

import glob
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from spothunter.cwdsp import CHANNELS, HOP, CwEngine, guess_call  # noqa: E402

# recording -> text that must appear in one of its signals (what CWdroid copied on air)
EXPECTED = {
    "audio3.raw": "Q4RXX DE N2OTG K",      # FTDX10, 14 wpm
    "qmx2.raw": "OMEHR TMRRW",             # QMX
}


def run(path):
    x = np.fromfile(path, dtype="<i2").astype(np.float64) / 32768.0
    eng = CwEngine()
    seen = [None] * CHANNELS
    info = [(0, 0)] * CHANNELS
    done = []

    def keep(i):
        if seen[i] is not None and seen[i].strip():
            done.append((info[i][0], info[i][1], seen[i].strip()))

    for pos in range(0, len(x) - HOP + 1, HOP):
        eng.feed(x[pos:pos + HOP])
        for i, c in enumerate(eng.skim.ch):
            if c.active:
                if seen[i] is not None and len(c.dec.text) < len(seen[i]):
                    keep(i)
                seen[i] = c.dec.text
                info[i] = (c.abs_hz, c.dec.wpm)
            elif seen[i] is not None:
                keep(i)
                seen[i] = None
    for i in range(CHANNELS):
        keep(i)
    return done, len(x) / 48000


def main(args):
    check = "--check" in args
    args = [a for a in args if a != "--check"]
    files = []
    for a in args:
        files += sorted(glob.glob(os.path.join(a, "*.raw"))) if os.path.isdir(a) else [a]
    failed = False
    for f in files:
        t0 = time.perf_counter()
        done, secs = run(f)
        took = time.perf_counter() - t0
        name = os.path.basename(f)
        print(f"== {name}   ({secs:.0f} s of audio in {took:.1f} s)")
        for hz, wpm, text in done:
            print(f"{hz:5d} Hz {wpm:2d} wpm [{text}]  call={guess_call(text)}")
        want = EXPECTED.get(name)
        if check and want:
            ok = any(want in text for _, _, text in done)
            print(f"   {'PASS' if ok else 'FAIL'}: expected '{want}'")
            failed |= not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
