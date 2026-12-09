"use strict";
const $ = (id) => document.getElementById(id);
const kw = (w) => (Math.abs(w) / 1000).toFixed(1) + " kW";
const PERIOD = { shoulder: "Shoulder 11c", peak: "Peak 41.9c", offpeak: "Off-peak 32c" };
const SERIES = [
  { key: 2, name: "Solar", color: "var(--s1)" },
  { key: 5, name: "House", color: "var(--s2)" },
  { key: 3, name: "Battery", color: "var(--s3)" },
  { key: 4, name: "Grid", color: "var(--s4)" },
];
let samples = [];
let status = null;
let dayOffset = 0; // 0 = today, -1 = yesterday, ...

// ---------------------------------------------------------------- pairing and API

const TOKEN_KEY = "solar.token";
function getToken() { try { return localStorage.getItem(TOKEN_KEY); } catch { return null; } }
function setToken(t) { try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch { /* private mode */ } }
function pairFromLink() {
  const m = location.hash.match(/[#&]pair=([A-Za-z0-9_-]{20,})/);
  if (m) { setToken(m[1]); history.replaceState(null, "", location.pathname); }
  return !!m;
}
pairFromLink();
addEventListener("hashchange", () => { if (pairFromLink()) refresh(); }); // link opened while the app is already open

class Unauthorized extends Error {}
async function api(path, opts = {}) {
  const token = getToken();
  if (!token) throw new Unauthorized();
  const r = await fetch("api/" + path, { cache: "no-store", ...opts, headers: { ...(opts.headers || {}), Authorization: "Bearer " + token, ...(opts.body ? { "Content-Type": "application/json" } : {}) } });
  if (r.status === 401) throw new Unauthorized();
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}

function showPair(note) {
  $("pairCard").hidden = false;
  $("pairNote").textContent = note || "";
}
$("pairForm").addEventListener("submit", (e) => {
  e.preventDefault();
  let code = $("pairCode").value.trim();
  const m = code.match(/pair=([A-Za-z0-9_-]{20,})/); // a pasted pairing link works too
  if (m) code = m[1];
  if (!/^[A-Za-z0-9_-]{20,}$/.test(code)) { $("pairNote").textContent = "That does not look like a pairing code."; return; }
  setToken(code);
  $("pairCode").value = "";
  refresh();
});

function dayStart(offset) {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + offset);
  return d;
}
function dayName(offset) {
  if (offset === 0) return "Today";
  if (offset === -1) return "Yesterday";
  return dayStart(offset).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
}

function hhmm(epoch) {
  return new Date(epoch * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function renderStatus(s) {
  status = s;
  const age = s.time ? (Date.now() - new Date(s.time).getTime()) / 1000 : Infinity;
  const h = $("health");
  h.className = "badge " + (age < 240 ? "ok" : age < 900 ? "stale" : "down");
  $("healthText").textContent = !s.time ? "No reading yet"
    : age < 240 ? "Live · " + new Date(s.time).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : age < 5400 ? "Last reading " + Math.round(age / 60) + " min ago"
    : "Last reading " + new Date(s.time).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
  $("errorCard").hidden = !s.error;
  $("errorText").textContent = s.error ? s.error + ". The inverter keeps running its own schedule." : "";
  if (s.soc == null) return;

  $("soc").textContent = Math.round(s.soc);
  const kwh = s.soc / 100 * s.battery_kwh;
  $("socSub").textContent = kwh.toFixed(1) + " of " + s.battery_kwh + " kWh";
  $("socBar").style.width = Math.max(0, Math.min(100, s.soc)) + "%";
  $("targetMark").style.left = s.target + "%";
  $("targetLbl").textContent = "9pm target " + s.target + "%";
  $("modeSub").innerHTML = s.mode + " mode<br>" + (PERIOD[s.import_period] || "");

  $("pv").textContent = kw(s.pv);
  $("load").textContent = kw(s.load);
  $("batt").textContent = kw(s.batt);
  $("battD").textContent = s.batt > 150 ? "Discharging" : s.batt < -150 ? "Charging" : "Idle";
  $("grid").textContent = kw(s.grid);
  $("gridD").textContent = s.grid > 150 ? "Buying" : s.grid < -150 ? "Selling" : "About zero";

  const now = new Date(s.time), m = now.getHours() * 60 + now.getMinutes();
  const rows = [];
  if (m >= 600 && m < 840) rows.push(["Charge window (10am–2pm)", s.plan_kwh > 0 ? "Buying " + s.plan_kwh.toFixed(1) + " kWh at 11c" : "Solar only"]);
  else if (m >= 840 && m < 1020) rows.push(["Afternoon", "Solar fills the battery"]);
  else if (m >= 1020 && m < 1260) rows.push(["Export window (5–9pm)", "Discharge " + kw(s.pout) + " at 28c"]);
  else rows.push(["Overnight", "Battery runs the house"]);
  const left = Math.max(0, (s.soc - s.target) / 100 * s.battery_kwh);
  if (m < 1260) rows.push(["Available to sell before 9pm", left.toFixed(1) + " kWh"]);
  rows.push(["Charge / discharge setting", kw(s.pin) + " / " + kw(s.pout)]);
  $("plan").innerHTML = rows.map(([a, b]) => `<div>${a}</div><div class="r">${b}</div>`).join("");

  const car = s.car;
  if (car && (car.car_amps >= 5 || car.amps)) {
    $("carCard").hidden = false;
    const draw = car.car_amps >= 5 ? `Car (or another big load) is drawing about ${car.car_amps} A. ` : "Car is not charging. ";
    const ok = car.amps ? `Charge at up to ${car.amps} A (about ${(car.amps * 0.24).toFixed(1)} kW).` : "Do not charge now.";
    $("carText").textContent = draw + ok + " " + (car.reason || "");
  } else {
    $("carCard").hidden = true;
  }

  const t = s.totals || {}, mo = s.money || {};
  const kwh2 = (v) => (v || 0).toFixed(1) + " kWh";
  $("money").innerHTML = [
    ["Bought shoulder (11c)", kwh2(t.shoulder)], ["Bought peak (41.9c)", kwh2(t.peak)], ["Bought off-peak (32c)", kwh2(t.offpeak)],
    ["Sold 5–9pm (28c)", kwh2(t.fit_evening)], ["Sold other times (3c)", kwh2(t.fit_other)],
    ["Grid cost", "$" + (mo.buy || 0).toFixed(2)], ["Feed-in credit", "−$" + (mo.sell || 0).toFixed(2)],
    ["Supply charge", "$" + (mo.supply || 0).toFixed(2)],
  ].map(([a, b]) => `<div>${a}</div><div class="r">${b}</div>`).join("") +
    `<div class="tot">Net bill today</div><div class="r tot">${mo.net < 0 ? "−$" + Math.abs(mo.net).toFixed(2) + " credit" : "$" + (mo.net || 0).toFixed(2)}</div>`;
  $("moneyNote").textContent = (s.partial ? "Counted only since the controller started today. " : "") + "Public holidays are treated as normal weekdays.";

  $("events").innerHTML = (s.events || []).slice(0, 12).map((e) => {
    const time = e.slice(11, 16);
    const text = e.slice(20).replace(/^NOTIFY /, "").replace(/^SET /, "Changed ");
    const li = document.createElement("li");
    li.innerHTML = `<time>${time}</time>`;
    li.append(document.createTextNode(text));
    return li.outerHTML;
  }).join("") || "<li>No activity yet today.</li>";
}

// ---------------------------------------------------------------- charts

function dayBounds() {
  const start = dayStart(dayOffset).getTime() / 1000;
  return [start, dayStart(dayOffset + 1).getTime() / 1000]; // midnight to midnight
}

function lineChart(el, opts) {
  const width = Math.max(el.clientWidth, 280), height = opts.height;
  const pad = { l: 34, r: opts.endLabels ? 58 : 10, t: 8, b: 22 };
  const [x0, x1] = dayBounds();
  const X = (t) => pad.l + (t - x0) / (x1 - x0) * (width - pad.l - pad.r);
  const [y0, y1] = opts.domain;
  const Y = (v) => pad.t + (1 - (v - y0) / (y1 - y0)) * (height - pad.t - pad.b);
  let g = "";
  for (const v of opts.ticks) {
    g += `<line x1="${pad.l}" x2="${width - pad.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--grid)" stroke-width="1"/>`;
    g += `<text x="${pad.l - 6}" y="${Y(v) + 4}" text-anchor="end">${opts.fmt(v)}</text>`;
  }
  if (y0 < 0) g += `<line x1="${pad.l}" x2="${width - pad.r}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--muted)" stroke-width="1"/>`;
  for (let h = 3; h <= 21; h += 3) {
    const t = x0 + h * 3600;
    const lbl = h === 12 ? "12pm" : h > 12 ? (h - 12) + "pm" : h + "am";
    g += `<text x="${X(t)}" y="${height - 6}" text-anchor="middle">${lbl}</text>`;
  }
  const lines = opts.series.map((s) => {
    const pts = samples.map((r) => `${X(r[0]).toFixed(1)},${Y(s.get(r)).toFixed(1)}`).join(" ");
    const last = samples[samples.length - 1];
    return `<polyline points="${pts}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>` +
      `<circle cx="${X(last[0])}" cy="${Y(s.get(last))}" r="4" fill="${s.color}" stroke="var(--surface)" stroke-width="2"/>`;
  }).join("");
  let labels = "";
  if (opts.endLabels && samples.length) {
    const last = samples[samples.length - 1];
    const items = opts.series.map((s) => ({ s, y: Y(s.get(last)) })).sort((a, b) => a.y - b.y);
    for (let i = 1; i < items.length; i++) if (items[i].y - items[i - 1].y < 13) items[i].y = items[i - 1].y + 13;
    labels = items.map(({ s, y }) => `<text x="${X(last[0]) + 6}" y="${y + 4}" style="fill:var(--text-2)">${s.name}</text>`).join("");
  }
  el.innerHTML = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${opts.label}">${g}${lines}${labels}
    <line class="cross" y1="${pad.t}" y2="${height - pad.b}" stroke="var(--muted)" stroke-width="1" visibility="hidden"/>
    <g class="marks"></g>
    <rect x="${pad.l}" y="0" width="${width - pad.l - pad.r}" height="${height}" fill="transparent"/></svg><div class="tip"></div>`;
  const svg = el.querySelector("svg"), tip = el.querySelector(".tip"), cross = el.querySelector(".cross"), marks = el.querySelector(".marks");
  const move = (clientX) => {
    if (!samples.length) return;
    const box = svg.getBoundingClientRect();
    const px = (clientX - box.left) * width / box.width;
    const t = x0 + (px - pad.l) / (width - pad.l - pad.r) * (x1 - x0);
    let best = samples[0];
    for (const r of samples) if (Math.abs(r[0] - t) < Math.abs(best[0] - t)) best = r;
    const x = X(best[0]);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
    marks.innerHTML = opts.series.map((s) => `<circle cx="${x}" cy="${Y(s.get(best))}" r="4" fill="${s.color}" stroke="var(--surface)" stroke-width="2"/>`).join("");
    tip.innerHTML = `<div class="t">${hhmm(best[0])}</div>` + opts.series.map((s) =>
      `<div class="row"><i class="dot" style="background:${s.color}"></i>${s.name}: ${opts.tipFmt(s.get(best))}</div>`).join("");
    tip.style.display = "block";
    const left = x * box.width / width;
    tip.style.left = Math.min(Math.max(left - tip.offsetWidth / 2, 0), box.width - tip.offsetWidth) + "px";
    tip.style.top = "-6px";
  };
  const hide = () => { tip.style.display = "none"; cross.setAttribute("visibility", "hidden"); marks.innerHTML = ""; };
  svg.addEventListener("pointermove", (e) => move(e.clientX));
  svg.addEventListener("pointerdown", (e) => move(e.clientX));
  svg.addEventListener("pointerleave", hide);
}

function renderCharts() {
  const name = dayName(dayOffset);
  $("dayLbl").textContent = name;
  $("nextDay").disabled = dayOffset >= 0;
  $("socTitle").textContent = dayOffset === 0 ? "Battery today" : "Battery · " + name;
  $("powerTitle").textContent = dayOffset === 0 ? "Power today" : "Power · " + name;
  if (!samples.length) {
    $("socChart").innerHTML = $("powerChart").innerHTML = '<div class="sub">No readings for this day.</div>';
    $("hourTable").innerHTML = "";
    return;
  }
  lineChart($("socChart"), {
    height: 150, domain: [0, 100], ticks: [0, 25, 50, 75, 100], fmt: (v) => v + "%", tipFmt: (v) => Math.round(v) + "%",
    label: "Battery charge, " + name, series: [{ name: "Battery", color: "var(--s1)", get: (r) => r[1] }],
  });
  let lo = 0, hi = 1;
  for (const r of samples) for (const s of SERIES) { lo = Math.min(lo, r[s.key] / 1000); hi = Math.max(hi, r[s.key] / 1000); }
  lo = Math.floor(lo / 2) * 2; hi = Math.ceil(hi / 2) * 2;
  const step = (hi - lo) > 12 ? 4 : 2, ticks = [];
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  for (let v = lo; v <= hi; v += step) ticks.push(v);
  lineChart($("powerChart"), {
    height: 220, domain: [lo, hi], ticks, fmt: (v) => v + " kW", tipFmt: (v) => v.toFixed(1) + " kW", endLabels: true,
    label: "Solar, house, battery and grid power, " + name,
    series: SERIES.map((s) => ({ name: s.name, color: s.color, get: (r) => r[s.key] / 1000 })),
  });
  const hours = {};
  for (const r of samples) {
    const h = new Date(r[0] * 1000).getHours();
    (hours[h] = hours[h] || []).push(r);
  }
  const avg = (rs, k) => (rs.reduce((a, r) => a + r[k], 0) / rs.length / 1000).toFixed(1);
  $("hourTable").innerHTML = "<tr><th>Hour</th><th>Battery</th><th>Solar</th><th>House</th><th>Battery kW</th><th>Grid kW</th></tr>" +
    Object.keys(hours).map(Number).sort((a, b) => a - b).map((h) => {
      const rs = hours[h], last = rs[rs.length - 1];
      const lbl = h === 0 ? "12am" : h === 12 ? "12pm" : h > 12 ? (h - 12) + "pm" : h + "am";
      return `<tr><td>${lbl}</td><td>${Math.round(last[1])}%</td><td>${avg(rs, 2)}</td><td>${avg(rs, 5)}</td><td>${avg(rs, 3)}</td><td>${avg(rs, 4)}</td></tr>`;
    }).join("");
}

// ---------------------------------------------------------------- history table

function renderDays(days) {
  const money = (v) => v == null ? "–" : (v < 0 ? "−$" : "$") + Math.abs(v).toFixed(2);
  const k = (v) => (v || 0).toFixed(1);
  $("daysTable").innerHTML = "<tr><th>Day</th><th>Bought 11c</th><th>Bought 32–42c</th><th>Sold 28c</th><th>Sold 3c</th><th>Net</th></tr>" +
    days.map((d) => {
      const t = d.totals || {}, net = d.money ? d.money.net : null;
      const lbl = new Date(d.day + "T12:00:00").toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
      return `<tr><td>${lbl}${d.partial ? " *" : ""}</td><td>${k(t.shoulder)}</td><td>${k((t.peak || 0) + (t.offpeak || 0))}</td>` +
        `<td>${k(t.fit_evening)}</td><td>${k(t.fit_other)}</td><td class="${net < 0 ? "neg" : ""}">${money(net)}</td></tr>`;
    }).join("") || '<tr><td colspan="6">No days yet.</td></tr>';
}

// ---------------------------------------------------------------- notifications

const pushSupported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

async function pushState() {
  const show = (text, on, test, off) => {
    $("pushText").textContent = text;
    $("pushOn").hidden = !on; $("pushTest").hidden = !test; $("pushOff").hidden = !off;
  };
  if (isIOS && !standalone) return show("On iPhone, add this page to the Home Screen first (Share, then Add to Home Screen), then open it from there to turn on notifications.", false, false, false);
  if (!pushSupported) return show("This browser cannot receive notifications.", false, false, false);
  if (Notification.permission === "denied") return show("Notifications are blocked for this app. Allow them in the phone's settings, then reopen the app.", false, false, false);
  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.getSubscription();
  if (sub) show("This device gets the controller's notifications (charge plan, export, Tesla advice, alerts).", false, true, true);
  else show("Get the charge plan, export, Tesla advice and alerts on this device.", true, false, false);
}

function keyBytes(b64) {
  const s = atob(b64.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((b64.length + 3) % 4));
  return Uint8Array.from(s, (c) => c.charCodeAt(0));
}

$("pushOn").addEventListener("click", async () => {
  try {
    if (await Notification.requestPermission() !== "granted") return pushState();
    const { key } = await api("push/key");
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
    await api("push/subscribe", { method: "POST", body: JSON.stringify(sub.toJSON()) });
  } catch (err) {
    $("pushText").textContent = "Could not turn on notifications: " + err.message;
    return;
  }
  pushState();
});
$("pushTest").addEventListener("click", async () => {
  try {
    const r = await api("push/test", { method: "POST", body: "{}" });
    $("pushText").textContent = `Test sent to ${r.sent} device${r.sent === 1 ? "" : "s"}.`;
  } catch (err) { $("pushText").textContent = "Test failed: " + err.message; }
});
$("pushOff").addEventListener("click", async () => {
  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.getSubscription();
  if (sub) {
    await api("push/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint: sub.endpoint }) }).catch(() => {});
    await sub.unsubscribe();
  }
  pushState();
});

// ---------------------------------------------------------------- refresh

async function loadDay() {
  const from = dayStart(dayOffset).getTime() / 1000, to = dayStart(dayOffset + 1).getTime() / 1000;
  samples = await api(`samples?from=${from}&to=${to}`);
  renderCharts();
}

async function refresh() {
  try {
    const [s, days] = await Promise.all([api("status"), api("days?n=14")]);
    $("pairCard").hidden = true;
    renderStatus(s);
    renderDays(days);
    if (dayOffset === 0) await loadDay();
  } catch (err) {
    if (err instanceof Unauthorized) {
      const had = !!getToken();
      setToken(null);
      showPair(had ? "That pairing code was not accepted." : "");
      $("health").className = "badge stale";
      $("healthText").textContent = "Not connected";
      return;
    }
    $("health").className = "badge down";
    $("healthText").textContent = navigator.onLine ? "Cannot reach the cloud" : "Offline";
  }
}

$("prevDay").addEventListener("click", () => { dayOffset -= 1; loadDay().catch(() => {}); });
$("nextDay").addEventListener("click", () => { if (dayOffset < 0) { dayOffset += 1; loadDay().catch(() => {}); } });

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").then(() => pushState()).catch(() => pushState());
else pushState();
refresh();
setInterval(refresh, 60000);
let rt;
addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(renderCharts, 150); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
