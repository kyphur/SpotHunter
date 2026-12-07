# SpotHunter

A spot-chasing station helper for Windows. It shows live **POTA**, **WWFF**, **DX cluster** (dxsummit.fi) and
**Reverse Beacon Network** spots in one list. Click a spot and your radio tunes to it. The QSO form fills in,
including the operator's **name and location**. When you've made the contact, click **LOG**.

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
- **CLEAR** (or Esc) empties the form.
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

Python backend (standard library, plus pywebview for the window) in `spothunter/`. The page is plain
HTML/JS/CSS in `spothunter/web/`. Settings, database and logs live in `%APPDATA%\SpotHunter`.

License: GPL-3.0. Hamlib (bundled in the .exe) is LGPL/GPL; see its licence files.
