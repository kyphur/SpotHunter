# SpotHunter

A spot-chasing station helper for Windows. It shows live **POTA**, **WWFF**, **DX cluster** (dxsummit.fi) and
**Reverse Beacon Network** spots in one list. Click a spot and your radio tunes to it. The QSO form fills in,
including the operator's **name and location**. When you've made the contact, click **LOG**.

It also has a built-in **CW decoder** (with a waterfall) that listens to your radio's USB sound card, and a
**CW keyer** that sends what you type, letter by letter, like N1MM.

The layout follows the idea of [Hunter Log](https://github.com/cwhelchel/hunterlog), and the click-to-tune approach
follows K6GTE's [dxsummit](https://github.com/mbridak/dxsummit) and [augratin](https://github.com/mbridak/augratin).

## Install

1. Copy `SpotHunter.exe` anywhere (for example, the Desktop) and double-click it. You don't need to install
   anything else.
2. The first time it starts, Settings opens. Enter your callsign and 6-character grid square, then press **Save**.
3. Settings > **Radio**:
   - Choose **Hamlib**, pick your radio model and its COM port, then press **Save and test the radio**.
   - **Yaesu FTDX10:** model "Yaesu FTDX-10". The radio shows up as two Silicon Labs COM ports. CAT is
     normally the *Enhanced* port, which is usually the lower number. Set the baud rate to match the radio's
     **CAT RATE** menu setting.
   - If you already run flrig, choose **flrig** instead (address 127.0.0.1, port 12345).

Windows SmartScreen may warn about a new, unsigned program the first time. Click *More info*, then *Run anyway*.

## Using it

- **Click a spot row**: the radio tunes, the QSO form fills in, and the Station and Reference panels load.
- **Green frequency button**: tunes the radio without changing the form.
- **LOG** (or Ctrl+Enter) saves the QSO. Nothing is logged until you click LOG.
- **SPOT** sends a re-spot to POTA. **SPOT + LOG** does both.
- Under those buttons, SpotHunter says what happened: **Logged!**, **Spotted!** or **Spotted and logged!** in
  green, or what went wrong in red. Hover over it to see which loggers got the QSO.
- **CLEAR** (top-right corner of the QSO box, or Esc) empties the form.
- **Clock** (middle of the top bar): UTC, with your local time under it, taken from your PC's time zone.
- **S-Meter / SWR** (top bar, next to the frequency): plain numeric readings from the radio.
  - The S-meter updates every second while receiving.
  - SWR is read while transmitting, and the last reading stays on screen after you unkey.
  - Through flrig the SWR is approximate (shown with ≈), because flrig reports only a 0–100 meter position.
    SpotHunter converts it using the Yaesu FTDX10/FTDX101 meter calibration.
  - Through Hamlib the SWR comes from Hamlib.
  - Both readings are hidden while the radio is not connected.
- SpotHunter doesn't need flrig or the radio to run. Spots, lookups and logging still work, and it reconnects
  on its own when flrig starts.
- Filters along the middle: source, band, mode, hide QRT, hide stations already worked today on that band,
  only parks you've never logged, and your watchlist (set in Settings > Display). In the search box, a word
  starting with `-` hides matches. For example, `-US-` hides US parks.

Name lookups, in Settings > Callsign lookup:
- **QRZ.com** uses your normal QRZ username and password, not the Logbook API key. An XML subscription gives
  full details; without one, QRZ sends less and the free services fill in the rest.
- **Free, no account:** callook.info and hamdb.org (US and Canada), and POTA profiles (activators worldwide).
- **HamQTH** covers the whole world and needs a free hamqth.com account.

## CW decoder

Click **CW decoder** in the top bar. SpotHunter listens to the radio's USB sound card (it finds it by itself;
you can choose another input in Settings > Radio > CW decoder). The page then shows:

- **On the left**, a tall waterfall, newest at the top. The dashed line is your CW pitch.
- **On the right**, one line per station it is copying: its frequency, speed, the decoded text and, once it has
  heard one, the callsign as a button. **Click the call** to put it in the QSO form and look it up (mode CW
  and 599 are filled in if those boxes are empty).

The frequency comes from your radio's dial, its mode (CW or CW-R) and your **CW pitch**, which you set in
Settings > Radio > CW decoder (700 Hz by default). Click **CW decoder** again to hide it and stop listening.

For good copy:
- **Turn the RF gain down** until the background noise between letters drops. On the FTDX10 about half way is a
  good start. With the RF gain at maximum, the AGC squashes the keying and the decoder copies garbage. If the
  panel says *too loud*, turn it down further.
- A narrow CW filter (300–500 Hz) helps when other stations are close by.
- The decoder learns each sender's speed and spacing, including Farnsworth spacing. Bug (semi-automatic key)
  senders with very long dashes, and stations in deep fades, copy poorly. Your ear does better there.

The decoder is a port of the one in [CWdroid](https://github.com/kyphur/CWdroid), the Android CW decoder by the
same author.

## CW keyer

The keyer keys the radio through a COM port's DTR or RTS line. Letters are sent as you type them.

Setting it up (Yaesu FTDX10):
1. In the radio's menu, set **PC KEYING** to **DTR**.
2. In SpotHunter, Settings > Radio > **CW keyer**: choose the radio's **Standard** COM port (not the Enhanced
   one used for CAT) and **DTR**, then press **Save**. If another program (for example flrig's own CW keyer) has
   the port open, SpotHunter tells you.
3. For a first test, turn **BK-IN off**: you hear the sidetone but nothing is transmitted.
4. Then turn BK-IN back on to transmit.

Using it, in the **Send** box under the decoded lines:
- Click the box and type. Unsent letters are highlighted, sent letters turn grey, and the box has a red edge
  while it is keying.
- **Backspace** takes back letters that haven't been sent yet.
- **Esc** or **STOP** stops at once (Esc works anywhere in SpotHunter).
- **Page Up / Page Down** or the WPM box change the speed (5–50 wpm).
- Prosigns: `+` = AR, `=` = BT, `<` = SK, `>` = KN.

Safety: SpotHunter sets the key line up as soon as it opens the port, releases it on STOP, Esc, errors and when
it closes, and a watchdog lets go if the key is ever held down for more than 1.5 seconds.

## Where your log goes

- SpotHunter's own database, plus an ADIF backup file. The default is `%APPDATA%\SpotHunter\spothunter_log.adi`;
  the Logbook button shows the path.
- Optionally your main logger, set in Settings > Logging. Turn on the matching option in that program too:

| Program | What to turn on there | Default port |
|---|---|---|
| Log4OM 2 | Connections: UDP inbound, *ADIF_MESSAGE* | 2234 |
| N3FJP ACLog | Settings > Application Program Interface > TCP API enabled | 1100 |
| DXLab DXKeeper | DXKeeper's TCP connection is on by default (base port 52000 + 1) | 52001 |
| HRD Logbook | QSO Forwarding > receive UDP QSO notifications | 2333 |
| GridTracker, JTAlert and other WSJT-X listeners | listen for WSJT-X UDP | 2237 |
| Others (Logger32, etc.) | plain ADIF over UDP or TCP | your choice |

N3FJP ACLog has been confirmed working (ACLog 7.0, API 2.2). The other logger connections follow each program's
published interface but haven't been tested with the real program yet. Check that your first QSO arrives.

## Not included

**SOTA** spots. The SOTA API's terms of service don't allow AI-written software to connect without prior
approval from the SOTA Management Team.

## For developers

```
py -3.12 -m pip install -r requirements.txt
py -3.12 run_spothunter.py            # app window
py -3.12 run_spothunter.py --browser  # use the web browser instead
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1   # builds dist\SpotHunter.exe (downloads Hamlib)
```

Python backend in `spothunter/` (standard library, plus pywebview for the window, numpy for the CW decoder and
sounddevice for the sound card). The page is plain HTML/JS/CSS in `spothunter/web/`. Settings, database and
logs live in `%APPDATA%\SpotHunter`.

CW decoder tests: `py -3.12 tools\cw_regress.py --check FOLDER` runs recordings (16-bit 48 kHz mono `.raw`)
through the decoder and checks known copies. `py -3.12 tools\cw_live.py 30` listens to the radio for 30
seconds and prints what it copies (receive only; `--save FILE.raw` keeps a recording).

License: GPL-3.0. Bundled in the .exe: Hamlib (LGPL/GPL; see its licence files), numpy (BSD) and PortAudio
through sounddevice (MIT).
