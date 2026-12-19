"""Listen to the radio's USB sound card and print what the CW decoder copies. Receive only:
nothing is sent to the radio.

    py -3.12 tools\\cw_live.py [SECONDS] [--save FILE.raw]

--save also records the audio (16-bit 48 kHz mono) for tools\\cw_regress.py.
"""

import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from spothunter.cwaudio import CwAudio, list_inputs  # noqa: E402


def main(args):
    save = None
    if "--save" in args:
        i = args.index("--save")
        save = args[i + 1]
        del args[i:i + 2]
    secs = float(args[0]) if args else 30
    print("Inputs:", ", ".join(f"{d['name']} [{d['hostapi']}]" for d in list_inputs()))
    a = CwAudio()
    rec = []
    if save:
        feed = a.engine.feed

        def feed_and_keep(x):
            rec.append(np.asarray(x).copy())
            feed(x)
        a.engine.feed = feed_and_keep
    if not a.start():
        print("ERROR:", a.error)
        return 1
    print("Listening to", a.input_name)
    t0 = time.time()
    try:
        while time.time() - t0 < secs:
            time.sleep(3)
            e = a.engine
            print(f"--- {time.time() - t0:4.0f} s  peak {e.level_db:6.1f} dBFS  frames {e.frames}  dropped {a.dropped}")
            for s in e.signals():
                print(f"  {s['pitch']:5d} Hz {s['wpm']:2d} wpm  {s['text'][-70:]}"
                      + (f"   <{s['call']}>" if s["call"] else ""))
    finally:
        a.stop()
    if save and rec:
        x = np.concatenate(rec)
        np.clip(np.round(x * 32767), -32768, 32767).astype("<i2").tofile(save)
        print(f"Saved {len(x) / 48000:.0f} s to {save}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
