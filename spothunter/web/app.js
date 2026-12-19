/* SpotHunter page logic. Talks to the local Python server at /api/... */
"use strict";

const $ = (id) => document.getElementById(id);
const BANDS = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m", "2m"];
const MODES = [["CW", "CW"], ["PHONE", "Phone"], ["DIGI", "Digital"]];
const SOURCE_LABELS = { POTA: "POTA", WWFF: "WWFF", DX: "DX cluster", RBN: "RBN" };

const state = {
  settings: null,
  spots: [],
  serverNow: Date.now(),
  clockSkew: 0,
  filters: { sources: [], bands: [], modes: [], hideQrt: true, hideWorked: false, onlyNew: false, watch: false, search: "" },
  sort: { key: "age", asc: true },
  selectedId: null,
  lastLookup: "",
  lastRadioKhz: null,
  freqEdited: false,
  watch: new Set(),
  map: null,
  marker: null,
};

// ---------- helpers ----------
async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, opts);
  return r.json();
}
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v);
  }
  for (const k of kids) if (k !== null && k !== undefined) e.append(k);
  return e;
}
function pad(n) { return String(n).padStart(2, "0"); }
function utcStamp(d) {
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}
function ageMinutes(iso) {
  if (!iso) return 9999;
  return Math.max(0, Math.round((Date.now() + state.clockSkew - Date.parse(iso)) / 60000));
}
function fmtKhz(k) {
  // For the eye: 144,390 / 14,310 / 7,175 / 1,844.2
  if (k === null || k === undefined || k === "") return "";
  const n = Number(k);
  return n.toLocaleString("en-US", { minimumFractionDigits: Number.isInteger(n) ? 0 : 1, maximumFractionDigits: 1 });
}
function rawKhz(k) {
  // For the frequency box, which must stay a plain number
  if (k === null || k === undefined || k === "") return "";
  const n = Number(k);
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}
function radioCovers(band) {
  const r = state.settings && state.settings.radio;
  if (!r || r.backend === "none") return true;
  return !!band && (r.bands || []).includes(band);
}
function modeGroup(m) {
  m = (m || "").toUpperCase();
  if (m.startsWith("CW")) return "CW";
  if (["SSB", "USB", "LSB", "AM", "FM", "PHONE", "DV", "DSTAR", "C4FM", "DMR"].includes(m)) return "PHONE";
  if (m) return "DIGI";
  return "OTHER";
}
function defaultRst(mode) {
  const g = modeGroup(mode);
  if (g === "CW") return "599";
  if (g === "DIGI") return (mode || "").toUpperCase().startsWith("FT") ? "-10" : "599";
  return "59";
}
function setMsg(id, text, ok, detail) {
  const m = $(id);
  m.textContent = text;
  m.className = "msg " + (ok === undefined ? "" : ok ? "ok" : "err");
  m.title = detail || "";
}
function saveUi() {
  clearTimeout(saveUi.t);
  saveUi.t = setTimeout(() => api("/api/ui", { filters: state.filters }), 800);
}

// ---------- clock & radio ----------
function tickClock() {
  const now = new Date();
  $("clockUtc").textContent = utcStamp(now).slice(11) + " UTC";
  // local time from the PC's own time zone (EST/EDT etc.)
  $("clockLocal").textContent = now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short" });
  if (!$("clockLocal").title) $("clockLocal").title = `Local time (${Intl.DateTimeFormat().resolvedOptions().timeZone}, from this PC's clock)`;
}
async function pollRadio() {
  if (state.radioPolling) return;      // the last check is still waiting on the radio
  state.radioPolling = true;
  try {
    const r = await api("/api/radio");
    state.radio = r;
    const pill = $("radioPill");
    if (r.backend === "none") {
      pill.textContent = "Radio: not set up"; pill.className = "pill"; pill.title = "Settings > Radio";
      $("meters").hidden = true;
    } else if (r.connected) {
      pill.textContent = `${fmtKhz(r.freq_khz)} kHz  ${r.mode || ""}`;
      pill.className = "pill ok"; pill.title = `Connected through ${r.backend}`;
      if (r.freq_khz && r.freq_khz !== state.lastRadioKhz) {
        state.lastRadioKhz = r.freq_khz;
        // follow the radio's dial unless you are typing a frequency yourself
        if (document.activeElement !== $("fFreq") && !state.freqEdited) $("fFreq").value = rawKhz(r.freq_khz);
      }
      showMeters(r);
    } else {
      $("meters").hidden = true;
      pill.textContent = "Radio: not connected"; pill.className = "pill bad"; pill.title = r.error || "";
    }
  } catch (e) { /* server busy; try again next time */ }
  finally { state.radioPolling = false; }
}
// S-meter is read while receiving, SWR while transmitting; each keeps its last reading
function showMeters(r) {
  $("meters").hidden = false;
  if (r.smeter) state.lastS = r.smeter;
  if (r.swr) state.lastSwr = (r.swr_approx ? "≈" : "") + r.swr.toFixed(1);
  $("sMeter").textContent = "S-Meter: " + (state.lastS || "--");
  $("swrMeter").textContent = "SWR: " + (state.lastSwr || "--");
  $("swrMeter").classList.toggle("tx", !!r.tx);
}
async function tune(khz, mode) {
  if (!khz) return;
  setMsg("qsoMsg", "");
  const r = await api("/api/tune", { freq_khz: khz, mode });
  if (!r.ok && state.settings && state.settings.radio.backend !== "none") setMsg("qsoMsg", "Radio: " + r.error, false);
  state.lastRadioKhz = null;
  setTimeout(pollRadio, 300);
}

// ---------- spots ----------
async function pollSpots() {
  try {
    const d = await api("/api/spots");
    state.clockSkew = Date.parse(d.now) - Date.now();
    state.spots = d.spots;
    renderFeedStatus(d);
    renderSpots();
  } catch (e) {
    $("spotEmpty").textContent = "Can't reach the SpotHunter service.";
  }
}
function renderFeedStatus(d) {
  const box = $("feedStatus");
  box.replaceChildren();
  const src = state.settings ? state.settings.sources : {};
  const items = [["POTA", src.pota], ["WWFF", src.wwff], ["DX", src.dxsummit]];
  for (const [name, on] of items) {
    if (!on) continue;
    const err = d.errors[name];
    box.append(el("span", { class: err ? "err" : "", title: err ? `Problem: ${err}` : `Updated ${d.updated[name] || "…"}`,
      text: name + (err ? " !" : " ✓") }));
  }
  if (src.rbn) box.append(el("span", { class: d.rbn_status.startsWith("error") ? "err" : "", title: d.rbn_status,
    text: "RBN " + (d.rbn_status === "connected" ? "✓" : "…") }));
}
function passesFilters(s) {
  const f = state.filters;
  if (f.sources.length && !f.sources.includes(s.source)) return false;
  if (f.bands.length && !f.bands.includes(s.band)) return false;
  if (f.modes.length && !f.modes.includes(modeGroup(s.mode))) return false;
  if (f.hideQrt && s.qrt) return false;
  if (f.hideWorked && s.worked_today_band) return false;
  if (f.onlyNew && !s.new_ref) return false;
  if (f.watch && !isWatched(s)) return false;
  if (f.search) {
    const hay = `${s.call} ${s.name || ""} ${s.ref} ${s.ref_name} ${s.location} ${s.comment}`.toUpperCase();
    for (const w of f.search.toUpperCase().split(/\s+/).filter(Boolean)) {
      if (w.startsWith("-")) { if (w.length > 1 && hay.includes(w.slice(1))) return false; }
      else if (!hay.includes(w)) return false;
    }
  }
  return true;
}
function isWatched(s) {
  if (!state.watch.size) return false;
  const base = s.call.split("/").sort((a, b) => b.length - a.length)[0];
  return state.watch.has(s.call) || state.watch.has(base) ||
    (s.ref || "").split(",").some((r) => state.watch.has(r.trim()));
}
function sortValue(s, key) {
  if (key === "age") return -(Date.parse(s.time) || 0);
  if (key === "freq_khz" || key === "dist") return Number(s[key] ?? 1e12);
  return String(s[key] ?? "").toUpperCase();
}
function renderSpots() {
  const body = $("spotBody");
  const { key, asc } = state.sort;
  const rows = state.spots.filter(passesFilters).sort((a, b) => {
    const va = sortValue(a, key), vb = sortValue(b, key);
    return (va < vb ? -1 : va > vb ? 1 : 0) * (asc ? 1 : -1);
  });
  const frag = document.createDocumentFragment();
  for (const s of rows) {
    const cls = [];
    if (isWatched(s)) cls.push("watch");
    if (s.worked_today_band) cls.push("worked");
    if (s.qrt) cls.push("qrt");
    if (s.id === state.selectedId) cls.push("selected");
    const tr = el("tr", { class: cls.join(" "), "data-id": s.id });
    const refCell = el("td", { class: "num" }, s.ref || "");
    if (s.new_ref) refCell.append(" ", el("span", { class: "badge new", text: "NEW" }));
    const covered = radioCovers(s.band);
    const freqBtn = el("button", { class: covered ? "freqbtn" : "freqbtn off", text: fmtKhz(s.freq_khz),
      title: covered ? `Tune the radio (${s.band})` : `${s.band || "This frequency"} is not one of your radio's bands` });
    freqBtn.addEventListener("click", (ev) => { ev.stopPropagation(); tune(s.freq_khz, s.mode); });
    tr.append(
      el("td", { class: "num", text: `${ageMinutes(s.time)}m` }),
      el("td", {}, el("span", { class: `src ${s.source}`, text: s.source })),
      el("td", { class: "callcell", text: s.call, title: s.worked_count ? `Worked ${s.worked_count} time(s) before` : "" }),
      el("td", { class: "namecell", text: s.name || "", title: s.name || "" }),
      el("td", { class: "num" }, freqBtn),
      el("td", { text: (s.mode || "") + (s.mode_how === "bandplan" ? "?" : "") + (s.wpm ? ` ${s.wpm}wpm` : ""),
        title: { bandplan: "Guessed from the band plan (the spot didn't say)", rbn: "Confirmed by RBN skimmers",
          "other spot": "Taken from another spot of this station", "CW contest on this band": "A CW contest is running on this band",
          comment: "From the spot's comment" }[s.mode_how] || "" }),
      refCell,
      el("td", { class: "parkcell", text: s.ref_name || "", title: s.ref_name || "" }),
      el("td", { class: "num", text: s.location || "" }),
      el("td", { class: "num", text: s.dist !== undefined ? `${s.dist} ${s.units}` : "" }),
      el("td", { class: "spottercell", text: s.spotter || "", title: s.spotter || "" }),
      el("td", { class: "comment", text: s.comment || "", title: s.comment || "" }),
    );
    tr.addEventListener("click", () => selectSpot(s));
    frag.append(tr);
  }
  body.replaceChildren(frag);
  $("spotEmpty").textContent = rows.length ? "" : (state.spots.length ? "No spots match your filters." : "Waiting for spots…");
  $("spotEmpty").classList.toggle("hidden", rows.length > 0);
  $("spotCount").textContent = `Showing ${rows.length} of ${state.spots.length} spots`;
  document.querySelectorAll("thead th[data-sort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === key);
    th.classList.toggle("asc", th.dataset.sort === key && asc);
  });
}

// ---------- selecting a spot / QSO entry ----------
function selectSpot(s) {
  state.selectedId = s.id;
  document.querySelectorAll("#spotBody tr.selected").forEach((t) => t.classList.remove("selected"));
  const tr = document.querySelector(`#spotBody tr[data-id="${CSS.escape(s.id)}"]`);
  if (tr) tr.classList.add("selected");

  const callChanged = $("fCall").value.toUpperCase() !== s.call;
  $("fCall").value = s.call;
  $("fFreq").value = rawKhz(s.freq_khz);
  state.freqEdited = false;
  $("fMode").value = s.mode || "";
  $("fRstS").value = defaultRst(s.mode);
  $("fRstR").value = defaultRst(s.mode);
  $("fSig").value = (s.source === "POTA" || s.source === "WWFF") ? s.source : "";
  $("fRef").value = s.ref || "";
  if (callChanged) { $("fName").value = ""; $("fQth").value = ""; $("fComment").value = ""; }
  setNow();
  setMsg("qsoMsg", "");
  updateSpotButtons();
  tune(s.freq_khz, s.mode);
  lookupCall(s.call, true, { country: s.source === "DX" ? s.location : "" });
  loadRef(s.source, s.ref, s.call, s);
}
function setNow() { $("fTime").value = utcStamp(new Date()); }
function clearForm() {
  for (const id of ["fCall", "fFreq", "fMode", "fRstS", "fRstR", "fName", "fQth", "fRef", "fComment", "fTime"]) $(id).value = "";
  $("fSig").value = "";
  state.selectedId = null;
  state.lastLookup = "";
  state.freqEdited = false;
  document.querySelectorAll("#spotBody tr.selected").forEach((t) => t.classList.remove("selected"));
  $("stationBody").replaceChildren(el("div", { class: "muted", text: "Click a spot or type a callsign." }));
  $("refBody").replaceChildren(el("div", { class: "muted", text: "Park or reference details appear here." }));
  $("map").style.display = "none";
  $("refComments").replaceChildren();
  updateSpotButtons();
  if (state.lastRadioKhz) $("fFreq").value = rawKhz(state.lastRadioKhz);
  $("fCall").focus();
}
function spotTarget() {
  return $("fSig").value === "POTA" && $("fRef").value.trim() !== "" ? "POTA" : "Cluster";
}
function updateSpotButtons() {
  const canSpot = $("fCall").value.trim() !== "" && $("fFreq").value.trim() !== "";
  const where = spotTarget();
  $("btnSpot").disabled = !canSpot;
  $("btnSpotLog").disabled = !canSpot;
  $("btnSpot").textContent = `SPOT → ${where}`;
  $("btnSpotLog").textContent = `SPOT + LOG → ${where}`;
  const tip = where === "POTA" ? "Send a spot to POTA" : "Send a spot to the DX cluster (shows on DX Summit too)";
  $("btnSpot").title = tip;
  $("btnSpotLog").title = tip + " and log the QSO";
}

async function lookupCall(call, force, hint, refresh) {
  call = (call || "").toUpperCase().trim();
  if (!call || (!force && call === state.lastLookup)) return;
  if (hint !== undefined) state.hint = hint; else if (call !== state.lastLookup) state.hint = null;
  state.lastLookup = call;
  const box = $("stationBody");
  box.replaceChildren(el("div", { class: "st-call", text: call }), el("div", { class: "muted", text: "Looking up…" }));
  let r;
  try { r = await api(`/api/lookup?call=${encodeURIComponent(call)}${refresh ? "&refresh=1" : ""}`); } catch (e) { r = { error: String(e) }; }
  if ($("fCall").value.toUpperCase().trim() !== call) return; // you moved on to another call
  // A DX cluster spot tells us the country even when no lookup service knows the call
  const spotHint = state.hint;
  if (!r.country && spotHint && spotHint.country) r.country = spotHint.country;
  if (r.name && !$("fName").value) $("fName").value = r.name;
  if (!$("fQth").value) $("fQth").value = r.qth || r.country || "";
  state.lookup = r;

  const kids = [el("div", { class: "st-call", text: call })];
  kids.push(el("div", { class: "st-name", text: r.name || "Name not found" }));
  const where = [r.qth, r.country].filter(Boolean).join(" · ");
  if (where) kids.push(el("div", { class: "st-line", text: where }));
  const det = [];
  if (r.grid) det.push(`Grid ${r.grid}`);
  if (r.dist !== undefined) det.push(`${r.dist} ${r.units} at ${r.bearing}°`);
  if (r.wpm) det.push(`CW ${r.wpm} wpm (RBN)`);
  if (det.length) kids.push(el("div", { class: "st-line", text: det.join(" · ") }));
  const badges = el("div", { class: "st-badges" });
  const hist = r.history || [];
  badges.append(el("span", { class: hist.length ? "badge worked" : "badge new", text: hist.length ? `Worked ${hist.length}×` : "New call" }));
  if (r.pota && r.pota.activations) badges.append(el("span", { class: "badge", text: `${r.pota.activations} POTA activations` }));
  if (r.club) badges.append(el("span", { class: "badge", text: "Club" }));
  kids.push(badges);
  const links = el("div", { class: "links" });
  const enc = encodeURIComponent(call.split("/").sort((a, b) => b.length - a.length)[0]);
  links.append(el("a", { href: `https://www.qrz.com/db/${enc}`, target: "_blank", text: "QRZ" }),
    el("a", { href: `https://www.hamqth.com/${enc}`, target: "_blank", text: "HamQTH" }),
    el("a", { href: `https://pota.app/#/profile/${enc}`, target: "_blank", text: "POTA profile" }),
    el("a", { href: `https://www.reversebeacon.net/main.php?spotted_call=${enc}`, target: "_blank", text: "RBN" }));
  kids.push(links);
  if (!r.name) {
    const lk = state.settings ? state.settings.lookup : {};
    kids.push(el("div", { class: "hint", text: (lk.hamqth_user || lk.qrz_user) ? "No lookup service knows this call."
      : "Not found. For DX calls, add your QRZ or a free HamQTH login in Settings > Callsign lookup." }));
  }
  const again = el("a", { href: "#", text: "Look up again" });
  again.addEventListener("click", (e) => { e.preventDefault(); lookupCall(call, true, state.hint, true); });
  kids.push(el("div", { class: "hint" }, r.sources && r.sources.length ? `From: ${r.sources.join(", ")}${r.cached ? " (saved)" : ""} · ` : "", again));
  if (hist.length) {
    const t = el("table", { class: "mini" }, el("tr", {}, el("th", { text: "Previous QSOs" }), el("th", { text: "Band" }), el("th", { text: "Mode" }), el("th", { text: "Ref" })));
    for (const h of hist.slice(0, 8)) {
      t.append(el("tr", {}, el("td", { text: h.time_on.replace("T", " ").slice(0, 16) }), el("td", { text: h.band }),
        el("td", { text: h.mode }), el("td", { text: h.ref || "" })));
    }
    kids.push(t);
  }
  box.replaceChildren(...kids);
}

async function loadRef(source, ref, call, spot) {
  const box = $("refBody");
  $("refComments").replaceChildren();
  if (!ref) {
    const kids = [];
    if (spot && spot.location) kids.push(el("div", { class: "st-name", text: spot.location }));
    kids.push(el("div", { class: "muted", text: "No park reference for this spot." }));
    box.replaceChildren(...kids);
    showMap(spot && spot.lat, spot && spot.lon, spot && spot.location);
    return;
  }
  box.replaceChildren(el("div", { class: "st-call", text: ref }), el("div", { class: "muted", text: "Loading…" }));
  const firstRef = ref.split(",")[0].trim();
  let r;
  try {
    r = await api(`/api/refinfo?ref=${encodeURIComponent(firstRef)}&source=${encodeURIComponent(source)}&call=${encodeURIComponent(call || "")}`);
  } catch (e) { r = { error: String(e) }; }
  const name = r.name || (spot && spot.ref_name) || "";
  const title = r.url ? el("a", { href: r.url, target: "_blank", text: name || ref }) : document.createTextNode(name);
  const kids = [el("div", { class: "st-call", text: ref }), el("div", { class: "st-name" }, title)];
  const info = [r.type, r.location || (spot && spot.location)].filter(Boolean).join(" · ");
  if (info) kids.push(el("div", { class: "st-line", text: info }));
  const det = [];
  if (r.grid) det.push(`Grid ${r.grid}`);
  if (r.dist !== undefined) det.push(`${r.dist} ${r.units} at ${r.bearing}°`);
  if (det.length) kids.push(el("div", { class: "st-line", text: det.join(" · ") }));
  kids.push(el("div", { class: "st-badges" },
    el("span", { class: r.worked ? "badge worked" : "badge new", text: r.worked ? `Hunted ${r.worked}×` : "New park for you" })));
  const cbox = $("refComments");
  cbox.replaceChildren();
  if (r.comments && r.comments.length) {
    const t = el("table", { class: "mini" }, el("tr", {}, el("th", { text: "Spot comments (newest first)" }), el("th", { text: "By" })));
    for (const c of r.comments.slice(0, 15)) t.append(el("tr", {}, el("td", { text: `${c.spotTime.slice(11, 16)}  ${c.comments || ""}` }), el("td", { text: c.spotter })));
    cbox.append(t);
  }
  box.replaceChildren(...kids);
  const lat = r.lat ?? (spot && spot.lat), lon = r.lon ?? (spot && spot.lon);
  showMap(lat, lon, name || ref);
}

function showMap(lat, lon, label) {
  const div = $("map");
  if (typeof L === "undefined" || lat === null || lat === undefined || lon === null || lon === undefined) {
    div.style.display = "none";
    return;
  }
  div.style.display = "block";
  if (!state.map) {
    state.map = L.map(div, { zoomControl: true, attributionControl: true });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 18, attribution: "© OpenStreetMap",
    }).addTo(state.map);
  }
  state.map.invalidateSize();
  state.map.setView([lat, lon], 9);
  if (state.marker) state.marker.remove();
  state.marker = L.marker([lat, lon]).addTo(state.map);
  if (label) state.marker.bindTooltip(label);
}

function collectQso() {
  const t = $("fTime").value.trim().replace(" ", "T");
  return {
    call: $("fCall").value.trim().toUpperCase(),
    freq_khz: $("fFreq").value.trim(),
    mode: $("fMode").value.trim().toUpperCase(),
    rst_sent: $("fRstS").value.trim(),
    rst_rcvd: $("fRstR").value.trim(),
    name: $("fName").value.trim(),
    qth: $("fQth").value.trim(),
    sig: $("fSig").value,
    ref: $("fRef").value.trim().toUpperCase().replace(/\s+/g, ""),
    comment: $("fComment").value.trim(),
    time_on: /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?$/.test(t) ? (t.length === 16 ? t + ":00" : t) : "",
    state: (state.lookup && state.lookup.state) || "",
    country: (state.lookup && state.lookup.country) || "",
    grid: (state.lookup && state.lookup.call === $("fCall").value.trim().toUpperCase().split("/").sort((a, b) => b.length - a.length)[0] && state.lookup.grid) || "",
  };
}

// spotted: true when SPOT + LOG already sent the spot, so the message covers both
async function doLog(spotted) {
  const q = collectQso();
  if (!q.call) { setMsg("qsoMsg", "Enter a callsign first.", false); return false; }
  if (!q.freq_khz) { setMsg("qsoMsg", "Enter a frequency first.", false); return false; }
  if ($("fTime").value.trim() && !q.time_on) { setMsg("qsoMsg", "Time should look like 2026-12-05 18:30:00", false); return false; }
  const failed = spotted ? "Spotted, but logging failed: " : "Logging failed: ";
  $("btnLog").disabled = true;
  try {
    let r;
    try { r = await api("/api/log", q); }
    catch (e) { setMsg("qsoMsg", failed + "can't reach the SpotHunter service.", false); return false; }
    if (!r.ok) { setMsg("qsoMsg", failed + (r.error || "unknown error"), false); return false; }
    const bad = Object.entries(r.targets || {}).filter(([, v]) => v !== "ok");
    const good = Object.entries(r.targets || {}).filter(([, v]) => v === "ok").map(([k]) => k.split(" (")[0]);
    const done = spotted ? "Spotted and logged" : "Logged";
    let detail = `Logged ${q.call}.` + (good.length ? ` Sent to ${good.join(", ")}.` : "");
    const problems = [];
    if (r.adif_error) problems.push(`ADIF file problem: ${r.adif_error}`);
    if (bad.length) problems.push("not sent to " + bad.map(([k, v]) => `${k.split(" (")[0]} (${v})`).join("; "));
    if (problems.length) detail += " " + problems.join(". ");
    const call = q.call;
    clearForm();
    if (problems.length) setMsg("qsoMsg", `${done}, but ${problems.join(". ")}`, false, detail);
    else setMsg("qsoMsg", `${done}!`, true, detail);
    pollSpots();
    return call;
  } finally {
    $("btnLog").disabled = false;
  }
}

async function doSpot() {
  const q = collectQso();
  if (!q.call || !q.freq_khz) { setMsg("qsoMsg", "A spot needs a callsign and frequency.", false); return false; }
  setMsg("qsoMsg", spotTarget() === "POTA" ? "Spotting to POTA…" : "Spotting to the DX cluster…");
  const comment = q.comment || [q.rst_sent && `RST ${q.rst_sent}`].filter(Boolean).join(" ");
  let r;
  try { r = await api("/api/spot", { call: q.call, freq_khz: q.freq_khz, mode: q.mode, ref: q.ref, sig: q.sig, comment }); }
  catch (e) { r = { ok: false, error: "can't reach the SpotHunter service." }; }
  if (r.ok) setMsg("qsoMsg", "Spotted!", true, `Spotted ${q.call} to ${r.where}.`);
  else setMsg("qsoMsg", `Spot failed: ${r.error}`, false);
  return r.ok;
}

// ---------- filters ----------
function buildFilters() {
  const src = state.settings.sources;
  const avail = [["POTA", src.pota], ["WWFF", src.wwff], ["DX", src.dxsummit], ["RBN", src.rbn && src.rbn_show_rows]]
    .filter(([, on]) => on).map(([k]) => [k, SOURCE_LABELS[k]]);
  makeToggles("fltSources", avail, "sources");
  makeToggles("fltBands", BANDS.map((b) => [b, b.replace("m", "")]), "bands");
  makeToggles("fltModes", MODES, "modes");
  $("fltHideQrt").checked = state.filters.hideQrt;
  $("fltHideWorked").checked = state.filters.hideWorked;
  $("fltOnlyNew").checked = state.filters.onlyNew;
  $("fltWatch").checked = state.filters.watch;
  $("fltSearch").value = state.filters.search || "";
}
function makeToggles(boxId, items, key) {
  const box = $(boxId);
  box.replaceChildren();
  for (const [val, label] of items) {
    const b = el("button", { class: "tog" + (state.filters[key].includes(val) ? " on" : ""), text: label,
      title: "Click to show only these. Click again to remove." });
    b.addEventListener("click", () => {
      const list = state.filters[key];
      const i = list.indexOf(val);
      if (i >= 0) list.splice(i, 1); else list.push(val);
      b.classList.toggle("on", i < 0);
      saveUi(); renderSpots();
    });
    box.append(b);
  }
}

// ---------- settings ----------
function getPath(obj, path) { return path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj); }
function setPath(obj, path, val) {
  const keys = path.split(".");
  let o = obj;
  for (const k of keys.slice(0, -1)) o = o[k] = o[k] || {};
  o[keys[keys.length - 1]] = val;
}
const NUMERIC = new Set(["cw.pitch", "radio.rigctld_port", "radio.flrig_port", "radio.hamlib_model", "sources.refresh_seconds",
  "sources.dx_max_age_minutes", "sources.rbn_max_age_minutes", "ui.font_size"]);

async function loadSettings() {
  const d = await api("/api/settings");
  state.settings = d.settings;
  state.meta = d;
  const f = d.settings.ui.filters || {};
  state.filters = Object.assign(state.filters, f);
  for (const k of ["sources", "bands", "modes"]) if (!Array.isArray(state.filters[k])) state.filters[k] = [];
  applyDisplay();
  buildFilters();
  $("footVer").textContent = `SpotHunter ${d.version}`;
}
function applyDisplay() {
  const s = state.settings;
  document.documentElement.style.setProperty("--fs", `${s.ui.font_size || 16}px`);
  document.documentElement.dataset.theme = s.ui.theme === "dark" ? "dark" : "light";
  $("btnTheme").textContent = s.ui.theme === "dark" ? "Light mode" : "Dark mode";
  state.watch = new Set((s.ui.watchlist || "").toUpperCase().split(/[\s,;]+/).filter(Boolean));
}

function fillSettingsForm() {
  const s = state.settings;
  const form = $("settingsForm");
  for (const inp of form.querySelectorAll("[name]")) {
    const v = getPath(s, inp.name);
    if (inp.type === "checkbox") inp.checked = !!v;
    else if (inp.name !== "radio.hamlib_model" && inp.name !== "radio.hamlib_port") inp.value = v ?? "";
  }
  $("pwHint").textContent = s.lookup.hamqth_password_set ? "(saved; leave blank to keep)" : "";
  $("qrzPwHint").textContent = s.lookup.qrz_password_set ? "(saved; leave blank to keep)" : "";
  setMsg("qrzTestMsg", "");
  $("adifDefault").textContent = `In use now: ${state.meta.adif_path}`;
  // mode map
  const mm = $("modeMapBox");
  mm.replaceChildren();
  for (const k of ["CW", "USB", "LSB", "DATA", "RTTY", "FM", "AM"]) {
    mm.append(el("label", {}, k, el("input", { name: `radio.mode_map.${k}`, value: s.radio.mode_map[k] || "", spellcheck: "false" })));
  }
  // logger targets
  const tb = $("targetTable").querySelector("tbody");
  tb.replaceChildren();
  for (const [key, label] of Object.entries(state.meta.targets)) {
    const t = s.logging.targets[key] || {};
    const on = el("input", { type: "checkbox", name: `logging.targets.${key}.enabled` });
    on.checked = !!t.enabled;
    tb.append(el("tr", {}, el("td", {}, on), el("td", { text: label }),
      el("td", {}, el("input", { name: `logging.targets.${key}.host`, value: t.host || "127.0.0.1" })),
      el("td", {}, el("input", { name: `logging.targets.${key}.port`, type: "number", value: t.port || "" }))));
  }
  const bb = $("radioBands");
  bb.replaceChildren();
  for (const b of BANDS.concat(["70cm"])) {
    const c = el("input", { type: "checkbox", "data-band": b });
    c.checked = (s.radio.bands || []).includes(b);
    bb.append(el("label", { class: "chk" }, c, b));
  }
  fillRigSelects();
  fillCwInputs();
  radioVisibility();
}

async function fillRigSelects() {
  const s = state.settings.radio;
  const model = $("rigModel"), port = $("rigPort");
  model.replaceChildren(el("option", { value: s.hamlib_model, text: `Loading radio list… (model ${s.hamlib_model})` }));
  port.replaceChildren(el("option", { value: s.hamlib_port, text: s.hamlib_port || "Loading…" }));
  $("rigHint").textContent = state.meta.rigctld_found ? "" : "(Hamlib's rigctld was not found; see README)";
  let d;
  try { d = await api("/api/rigs"); } catch (e) { d = { rigs: [], ports: [] }; }
  if (d.rigs.length) {
    model.replaceChildren();
    const groups = {};
    for (const r of d.rigs) {
      if (!groups[r.mfg]) { groups[r.mfg] = el("optgroup", { label: r.mfg }); model.append(groups[r.mfg]); }
      const o = el("option", { value: r.model, text: `${r.mfg} ${r.name}${r.status && r.status !== "Stable" ? " (" + r.status + ")" : ""}` });
      if (Number(r.model) === Number(s.hamlib_model)) o.selected = true;
      groups[r.mfg].append(o);
    }
  }
  port.replaceChildren(el("option", { value: "", text: "Choose a COM port…" }));
  const ports = d.ports.map((p) => p.port);
  if (s.hamlib_port && !ports.includes(s.hamlib_port)) ports.unshift(s.hamlib_port);
  for (const p of ports) {
    const info = d.ports.find((x) => x.port === p);
    const o = el("option", { value: p, text: p + (info && info.device ? `  (${info.device})` : "  (not plugged in?)") });
    if (p === s.hamlib_port) o.selected = true;
    port.append(o);
  }
  fillKeyerPorts(d.ports || []);
}
function radioVisibility() {
  const b = $("radioBackend").value;
  $("hamlibBox").classList.toggle("hidden", b !== "hamlib");
  $("flrigBox").classList.toggle("hidden", b !== "flrig");
  $("hamlibLaunchBox").classList.toggle("hidden", !$("hamlibLaunch").checked);
}
function collectSettings() {
  const out = {};
  for (const inp of $("settingsForm").querySelectorAll("[name]")) {
    let v = inp.type === "checkbox" ? inp.checked : inp.value.trim();
    // network port numbers (flrig_port, targets.*.port); the keyer's port is a COM port name, not a number
    if (NUMERIC.has(inp.name) || (/\.port$/.test(inp.name) && inp.name !== "keyer.port")) v = v === "" ? 0 : Number(v);
    if (inp.name === "station.callsign" || inp.name === "ui.watchlist") v = String(v).toUpperCase();
    setPath(out, inp.name, v);
  }
  setPath(out, "radio.bands", [...document.querySelectorAll("#radioBands input:checked")].map((c) => c.dataset.band));
  return out;
}
async function saveSettings() {
  const r = await api("/api/settings", collectSettings());
  if (!r.ok) { setMsg("settingsMsg", r.error || "Could not save.", false); return false; }
  await loadSettings();
  setMsg("settingsMsg", "Saved.", true);
  pollSpots();
  return true;
}

async function openLogbook() {
  const d = await api("/api/recent");
  const tb = $("logbookBody");
  tb.replaceChildren();
  for (const q of d.qsos) {
    tb.append(el("tr", {}, el("td", { text: q.time_on.replace("T", " ").replace("Z", "") }), el("td", { class: "callcell", text: q.call }),
      el("td", { text: q.name || "" }), el("td", { text: q.band }), el("td", { text: fmtKhz(q.freq_khz) }), el("td", { text: q.mode }),
      el("td", { text: q.ref || "" }), el("td", { text: q.rst_sent || "" }), el("td", { text: q.rst_rcvd || "" })));
  }
  if (!d.qsos.length) tb.append(el("tr", {}, el("td", { colspan: 9, text: "No QSOs logged yet." })));
  $("logbookPath").textContent = `ADIF backup file: ${state.meta.adif_path}`;
  $("dlgLogbook").showModal();
}


// ---------- CW decoder panel ----------
const cw = { timer: null, seq: 0, busy: false, lut: null, lines: new Map() };

// waterfall colours: black -> blue -> cyan -> yellow -> white
function cwLut() {
  const stops = [[0, 0, 0, 0], [50, 0, 0, 140], [100, 0, 150, 255], [160, 255, 230, 0], [255, 255, 255, 255]];
  const lut = [];
  for (let v = 0; v < 256; v++) {
    let i = 0;
    while (stops[i + 1][0] < v) i++;
    const [a, b] = [stops[i], stops[i + 1]];
    const t = (v - a[0]) / (b[0] - a[0]);
    lut.push([1, 2, 3].map((k) => Math.round(a[k] + (b[k] - a[k]) * t)));
  }
  return lut;
}
// Real frequency (kHz) of a station heard at this audio pitch, from the radio's dial and mode
function cwRfKhz(pitch) {
  const r = state.radio;
  if (!r || !r.connected || !r.freq_khz) return null;
  const m = (r.mode || "").toUpperCase();
  const myPitch = Number(state.settings.cw.pitch) || 700;
  let off;
  if (m === "CW" || m === "CW-U") off = pitch - myPitch;
  else if (m === "CWR" || m === "CW-R" || m === "CW-L") off = myPitch - pitch;
  else if (m.includes("LSB") || m.endsWith("-L")) off = -pitch;
  else off = pitch;
  return r.freq_khz + off / 1000;
}
function cwShow(on) {
  $("cwPanel").hidden = !on;
  $("cwWfCol").hidden = !on;
  $("btnCw").classList.toggle("on", on);
  clearInterval(cw.timer);
  cw.timer = on ? setInterval(cwPoll, 200) : null;
  if (on) { cw.seq = 0; cwPoll(); }
}
async function cwToggle() {
  const on = $("cwPanel").hidden;
  cwShow(on);
  const r = await api("/api/cw", { action: on ? "start" : "stop" });
  if (on && !r.ok) cwStatus(r.error || "Could not start listening.", false);
}
function cwStatus(text, ok) {
  $("cwStatus").textContent = text;
  $("cwStatus").className = ok === false ? "err" : "muted";
}
async function cwPoll() {
  if (cw.busy) return;
  cw.busy = true;
  try {
    const d = await (await fetch(`/api/cw?since=${cw.seq}`)).json();
    if (!d.running) { cwStatus(d.error || "Not listening.", d.error ? false : undefined); return; }
    let lvl = `peak ${Math.round(d.level_db)} dBFS`;
    let ok;
    if (d.level_db > -3) { lvl += " — too loud: turn the RF gain down"; ok = false; }
    cwStatus(`Listening to ${d.input} · ${lvl}`, ok);
    cwDraw(d);
    cwRender(d);
    if (d.keyer && !keyerInFlight) keyerShow(d.keyer);
  } catch (e) {
    cwStatus("Can't reach the SpotHunter service.", false);
  } finally { cw.busy = false; }
}
// Tall waterfall: one row per screen pixel (30 a second), newest at the top
function cwDraw(d) {
  const c = $("cwCanvas");
  const h = Math.max(20, Math.round(c.clientHeight));
  if (c.width !== d.bins || c.height !== h) { c.width = d.bins; c.height = h; }   // (resizing clears it)
  const ctx = c.getContext("2d");
  if (!cw.lut) cw.lut = cwLut();
  const n = Math.min(d.rows.length, h);
  if (!n) { cw.seq = d.seq; return; }
  ctx.drawImage(c, 0, 0, c.width, h - n, 0, n, c.width, h - n);     // older rows move down
  const img = ctx.createImageData(c.width, n);
  const rows = d.rows.slice(-n);
  for (let r = 0; r < n; r++) {
    const bytes = atob(rows[n - 1 - r]);                               // newest row on top
    for (let i = 0; i < c.width && i < bytes.length; i++) {
      const [R, G, B] = cw.lut[bytes.charCodeAt(i)];
      img.data.set([R, G, B, 255], (r * c.width + i) * 4);
    }
  }
  ctx.putImageData(img, 0, 0);
  cw.seq = d.seq;
}
function cwX(d, hz) { return ((hz - d.bin0_hz) / (d.bins * d.bin_hz)) * 100; }
function cwRender(d) {
  // marks above the waterfall: your pitch, and each decoded station
  const marks = $("cwMarks");
  marks.replaceChildren();
  const myPitch = Number(state.settings.cw.pitch) || 700;
  $("cwPitchLine").style.left = `${cwX(d, myPitch)}%`;
  for (const s of d.signals) {
    marks.append(el("span", { style: `left:${cwX(d, s.pitch)}%`, text: "▼ " + (s.call || ""), title: `${s.pitch} Hz` }));
  }
  // one line per station; lines are kept and updated so a click is never lost
  const box = $("cwLines");
  const seen = new Set();
  const formCall = $("fCall").value.trim().toUpperCase();
  for (const s of d.signals) {
    seen.add(s.ch);
    let L = cw.lines.get(s.ch);
    if (!L) {
      L = { row: el("div", { class: "cwline" }), f: el("span", { class: "f" }), w: el("span", { class: "w" }),
        t: el("span", { class: "t" }, el("span")), c: el("span", { class: "c" }), call: null, btn: null };
      L.btn = el("button", { class: "cwcall", title: "Put this call in the QSO form and look it up",
        onclick: () => cwUseCall(L.call, L.rf) });
      L.c.append(L.btn);
      L.row.append(L.f, L.w, L.t, L.c);
      cw.lines.set(s.ch, L);
    }
    const rf = cwRfKhz(s.pitch);
    L.rf = rf;
    L.f.textContent = rf ? fmtKhz(rf) : `${s.pitch} Hz`;
    L.f.title = `${s.pitch} Hz audio`;
    L.w.textContent = s.wpm ? `${s.wpm} wpm` : "";
    L.t.firstChild.textContent = s.text.slice(-200);
    L.t.classList.toggle("full", L.t.firstChild.offsetWidth > L.t.clientWidth);
    L.call = s.call;
    L.btn.hidden = !s.call;
    L.btn.textContent = s.call || "";
    L.btn.classList.toggle("match", !!s.call && s.call === formCall);
  }
  for (const [ch, L] of cw.lines) if (!seen.has(ch)) { L.row.remove(); cw.lines.delete(ch); }
  // keep lines in frequency order
  const order = d.signals.map((s) => cw.lines.get(s.ch).row);
  if (order.some((r, i) => box.children[i] !== r) || box.children.length !== order.length) box.replaceChildren(...order);
  if (!d.signals.length) box.replaceChildren(el("div", { class: "muted", text: "No CW heard yet." }));
}
function cwUseCall(call, rf) {
  if (!call) return;
  $("fCall").value = call;
  if (!$("fFreq").value && rf) $("fFreq").value = rawKhz(rf);
  if (!$("fMode").value) { $("fMode").value = "CW"; $("fRstS").value = $("fRstS").value || "599"; $("fRstR").value = $("fRstR").value || "599"; }
  $("fCall").dispatchEvent(new Event("change"));
  updateSpotButtons();
}
async function fillCwInputs() {
  const sel = $("cwDevice");
  const want = state.settings.cw.device || "";
  let names = [];
  try { names = (await api("/api/cw_inputs")).inputs || []; } catch (e) { /* no sound system */ }
  if (want && !names.includes(want)) names.push(want);
  sel.replaceChildren(el("option", { value: "", text: "Automatic (the radio's USB sound card)" }),
    ...names.map((n) => el("option", { value: n, text: n })));
  sel.value = want;
}


// ---------- CW keyer (send box in the CW panel) ----------
const KEYER_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,?/=-+<>':@ ";
let keyerChain = Promise.resolve();   // keystrokes go to the server one at a time, in order
let keyerInFlight = 0;                // keystrokes not yet answered: the panel's updates wait for them

function keyerMsg(text, ok) { setMsg("cwKeyerMsg", text, ok); }
function keyerShow(k) {
  const box = $("cwSendBox");
  $("cwSent").textContent = (k.sent || "").slice(-60);
  $("cwPending").textContent = k.pending || "";
  box.classList.toggle("has", !!(k.sent || k.pending));
  box.classList.toggle("keying", !!k.keying);
  if (document.activeElement !== $("cwWpm")) $("cwWpm").value = k.wpm;
  if (k.error) keyerMsg(k.error, false);
  else if (!k.port) keyerMsg("Keyer is off: pick its COM port in Settings > Radio > CW keyer.");
  else keyerMsg(`Keyer on ${k.port} (${k.line})` + (k.keying ? " · SENDING" : ""), k.keying ? false : undefined);
}
function keyerPost(body) {
  keyerInFlight++;
  keyerChain = keyerChain.then(() => api("/api/keyer", body)).then((r) => {
    if (keyerInFlight === 1) keyerShow(r);
    if (!r.ok && r.error) keyerMsg(r.error, false);
  }).catch(() => keyerMsg("Can't reach the SpotHunter service.", false))
    .finally(() => { keyerInFlight--; });
  return keyerChain;
}
// STOP skips the queue of keystrokes: it goes straight to the server
async function keyerStop() {
  $("cwPending").textContent = "";
  try { keyerShow(await api("/api/keyer", { action: "stop" })); } catch (e) { keyerMsg("Can't reach the SpotHunter service.", false); }
}
function keyerWpm(wpm) {
  wpm = Math.max(5, Math.min(50, Math.round(Number(wpm) || 20)));
  $("cwWpm").value = wpm;
  keyerPost({ action: "wpm", wpm });
}
function keyerKey(e) {
  if (e.ctrlKey || e.altKey || e.metaKey) return;
  if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); keyerStop(); return; }
  if (e.key === "Backspace") {
    e.preventDefault();
    const p = $("cwPending");
    p.textContent = p.textContent.slice(0, -1);
    keyerPost({ action: "backspace" });
    return;
  }
  if (e.key === "PageUp" || e.key === "PageDown") {
    e.preventDefault();
    keyerWpm(Number($("cwWpm").value) + (e.key === "PageUp" ? 2 : -2));
    return;
  }
  if (e.key.length !== 1) return;
  e.preventDefault();
  const ch = e.key.toUpperCase();
  if (!KEYER_CHARS.includes(ch)) return;
  $("cwPending").textContent += ch;           // show it at once; the server confirms
  $("cwSendBox").classList.add("has");
  keyerPost({ action: "send", text: ch });
}
function fillKeyerPorts(ports) {
  const sel = $("keyerPort");
  const want = (state.settings.keyer || {}).port || "";
  const list = ports.map((p) => p.port);
  if (want && !list.includes(want)) list.unshift(want);
  sel.replaceChildren(el("option", { value: "", text: "Off" }), ...list.map((p) => {
    const info = ports.find((x) => x.port === p);
    return el("option", { value: p, text: p + (info && info.device ? `  (${info.device})` : "  (not plugged in?)") });
  }));
  sel.value = want;
}

// ---------- wiring ----------
function wire() {
  $("cwSendBox").addEventListener("keydown", keyerKey);
  $("btnCwStop").addEventListener("click", keyerStop);
  $("cwWpm").addEventListener("change", () => keyerWpm($("cwWpm").value));
  $("btnCw").addEventListener("click", cwToggle);
  $("btnCwClear").addEventListener("click", () => { api("/api/cw", { action: "clear" }); cw.lines.clear(); $("cwLines").replaceChildren(); });
  $("btnLog").addEventListener("click", () => doLog());
  $("btnSpot").addEventListener("click", doSpot);
  $("btnSpotLog").addEventListener("click", async () => { if (await doSpot()) await doLog(true); });
  $("btnClear").addEventListener("click", () => { clearForm(); setMsg("qsoMsg", ""); });
  $("btnNow").addEventListener("click", (e) => { e.preventDefault(); setNow(); });
  $("fSig").addEventListener("change", updateSpotButtons);
  $("fRef").addEventListener("input", updateSpotButtons);
  $("fCall").addEventListener("input", updateSpotButtons);
  $("fFreq").addEventListener("input", updateSpotButtons);
  $("fFreq").addEventListener("input", () => { state.freqEdited = true; });
  $("fFreq").addEventListener("change", () => { const k = parseFloat($("fFreq").value); if (k) tune(k, $("fMode").value); state.freqEdited = false; });
  $("fCall").addEventListener("change", () => { $("fName").value = ""; $("fQth").value = ""; lookupCall($("fCall").value); if (!$("fTime").value) setNow(); });
  $("fCall").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); lookupCall($("fCall").value, true); if (!$("fTime").value) setNow(); } });
  $("fMode").addEventListener("change", () => { if (!$("fRstS").value) { $("fRstS").value = defaultRst($("fMode").value); $("fRstR").value = defaultRst($("fMode").value); } });
  document.addEventListener("keydown", (e) => {
    if (document.querySelector("dialog[open]")) return;
    if (e.key === "Enter" && e.ctrlKey) { e.preventDefault(); doLog(); }
    if (e.key === "Escape") { keyerStop(); clearForm(); setMsg("qsoMsg", ""); }
  });

  document.querySelectorAll("thead th[data-sort]").forEach((th) => th.addEventListener("click", () => {
    const k = th.dataset.sort;
    state.sort = { key: k, asc: state.sort.key === k ? !state.sort.asc : true };
    renderSpots();
  }));
  const chk = { fltHideQrt: "hideQrt", fltHideWorked: "hideWorked", fltOnlyNew: "onlyNew", fltWatch: "watch" };
  for (const [id, key] of Object.entries(chk)) $(id).addEventListener("change", () => { state.filters[key] = $(id).checked; saveUi(); renderSpots(); });
  $("fltSearch").addEventListener("input", () => { state.filters.search = $("fltSearch").value; saveUi(); renderSpots(); });
  $("btnClearFilters").addEventListener("click", () => {
    Object.assign(state.filters, { sources: [], bands: [], modes: [], hideQrt: true, hideWorked: false, onlyNew: false, watch: false, search: "" });
    buildFilters(); saveUi(); renderSpots();
  });
  $("btnRefresh").addEventListener("click", async () => { await api("/api/refresh", {}); setTimeout(pollSpots, 3000); });
  $("btnLogbook").addEventListener("click", openLogbook);
  $("btnTheme").addEventListener("click", async () => {
    state.settings.ui.theme = state.settings.ui.theme === "dark" ? "light" : "dark";
    applyDisplay();
    await api("/api/ui", { theme: state.settings.ui.theme });
  });
  $("btnCloseLogbook").addEventListener("click", () => $("dlgLogbook").close());

  $("btnSettings").addEventListener("click", () => { fillSettingsForm(); setMsg("settingsMsg", ""); $("dlgSettings").showModal(); });
  document.querySelectorAll("#setTabs button").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll("#setTabs button").forEach((x) => x.classList.toggle("active", x === b));
    document.querySelectorAll("#settingsForm .tab").forEach((t) => t.classList.toggle("hidden", t.id !== b.dataset.tab));
  }));
  $("radioBackend").addEventListener("change", radioVisibility);
  $("hamlibLaunch").addEventListener("change", radioVisibility);
  $("btnSaveSettings").addEventListener("click", saveSettings);
  $("settingsForm").addEventListener("submit", (e) => {
    // Enter in a box saves; only the Close button closes the dialog
    if (!e.submitter || e.submitter.value !== "cancel") { e.preventDefault(); saveSettings(); }
  });
  $("btnTestQrz").addEventListener("click", async () => {
    setMsg("qrzTestMsg", "Saving and logging in to QRZ…");
    if (!(await saveSettings())) return;
    const r = await api("/api/qrz_test", {});
    setMsg("qrzTestMsg", r.ok ? r.status : r.error, r.ok);
  });
  $("btnTestRadio").addEventListener("click", async () => {
    setMsg("radioTestMsg", "Saving and connecting…");
    if (!(await saveSettings())) return;
    await new Promise((r) => setTimeout(r, 1500));
    const r = await api("/api/radio");
    if (r.backend === "none") setMsg("radioTestMsg", "Radio control is off.", false);
    else if (r.connected) setMsg("radioTestMsg", `Connected! Radio is on ${fmtKhz(r.freq_khz)} kHz ${r.mode}.`, true);
    else setMsg("radioTestMsg", `Not connected: ${r.error}`, false);
    pollRadio();
  });
}

async function start() {
  wire();
  tickClock();
  setInterval(tickClock, 1000);
  await loadSettings();
  if (!state.settings.station.callsign) {
    fillSettingsForm();
    setMsg("settingsMsg", "Welcome! Enter your callsign and grid square, then press Save.", true);
    $("dlgSettings").showModal();
  }
  updateSpotButtons();
  if (state.settings.cw.enabled) cwShow(true);
  pollSpots();
  pollRadio();
  setInterval(pollSpots, 15000);
  setInterval(pollRadio, 1000);
  setInterval(() => { if (state.spots.length) renderSpots(); }, 60000); // keep ages fresh
}
start();
