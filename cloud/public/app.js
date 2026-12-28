"use strict";
const $ = (id) => document.getElementById(id);
const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
const kw = (w, d = 1) => (Math.abs(w || 0) / 1000).toFixed(d);
const pad2 = (n) => String(n).padStart(2, "0");
const PERIOD = { shoulder: "Shoulder 11c", peak: "Peak 41.9c", offpeak: "Off-peak 32c" };
const RATE = { shoulder: 0.1111, peak: 0.4191, offpeak: 0.3212, fit_evening: 0.28, fit_other: 0.03 };
const SERIES = [
  { key: 2, name: "Solar", color: "var(--solar)", tip: (v) => ["Solar", v] },
  { key: 5, name: "House", color: "var(--house)", tip: (v) => ["House", v] },
  { key: 3, name: "Battery", color: "var(--batt)", tip: (v) => [v >= 0 ? "Battery out" : "Battery in", Math.abs(v)] },
  { key: 4, name: "Grid", color: "var(--grid)", tip: (v) => [v >= 0 ? "Grid buying" : "Grid selling", Math.abs(v)] },
];
let samples = [];
let status = null;
let days = [];
let dayOffset = 0; // 0 = today, -1 = yesterday, ...
const hiddenSeries = new Set();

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

// ---------------------------------------------------------------- views

const VIEWS = { overview: "Home battery", history: "History", plan: "Today's plan" };
let view = "overview";
function route() {
  const want = location.hash.slice(1);
  const next = Object.prototype.hasOwnProperty.call(VIEWS, want) ? want : "overview";
  const changed = next !== view;
  view = next;
  for (const v of Object.keys(VIEWS)) $("view-" + v).hidden = v !== view;
  document.querySelectorAll(".tabs a").forEach((a) => (a.dataset.view === view ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  $("viewTitle").textContent = VIEWS[view];
  if (changed) window.scrollTo(0, 0);
  if (view === "history") loadDay().catch(() => {});
  if (view === "plan") renderCtl();
}
addEventListener("hashchange", () => { if (pairFromLink()) refresh(); route(); });

// ---------------------------------------------------------------- time helpers

function dayStart(offset) {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + offset);
  return d;
}
const isoDay = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
function dayName(offset) {
  if (offset === 0) return "Today";
  if (offset === -1) return "Yesterday";
  return dayStart(offset).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
}
const hhmm = (epoch) => new Date(epoch * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
function clock(hm) {
  const [h, m] = hm.split(":").map(Number);
  return new Date(2000, 0, 1, h, m).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}
function statusMinutes() {
  const d = status && status.time ? new Date(status.time) : new Date();
  return d.getHours() * 60 + d.getMinutes();
}
const setV = (el, value, unit) => { el.innerHTML = `${value}<small>${unit}</small>`; };

// ---------------------------------------------------------------- overview

function flow(id, watts, forward) {
  const el = $("flow-" + id);
  if (!el) return;
  el.classList.toggle("on", Math.abs(watts) >= 60);
  el.classList.toggle("back", !forward);
  el.style.setProperty("--flow-s", clamp(2.4 - Math.abs(watts) / 1000 * 0.2, 0.5, 2.4).toFixed(2) + "s");
}

function renderHouse(s) {
  const night = s.pv < 30;
  $("houseArt").classList.toggle("night", night);
  $("hero").classList.toggle("night", night);
  flow("solar", s.pv, true);
  flow("batt", s.batt, s.batt < 0); // path runs inverter -> battery
  flow("house", s.load, true);
  flow("grid", s.grid, s.grid < 0); // path runs meter -> street
  setV($("cSolar"), kw(s.pv, 2), "kW");
  setV($("cHouse"), kw(s.load, 2), "kW");
  setV($("cBatt"), kw(s.batt, 2), "kW");
  setV($("cGrid"), kw(s.grid, 2), "kW");
  $("cSoc").textContent = Math.round(s.soc) + "%";
  const bs = $("cBattSt"), gs = $("cGridSt");
  [bs.textContent, bs.className] = s.batt < -60 ? ["Charging", "st green"] : s.batt > 60 ? ["Discharging", "st amber"] : ["Idle", "st"];
  [gs.textContent, gs.className] = s.grid < -60 ? ["Exporting", "st blue"] : s.grid > 60 ? ["Importing", "st amber"] : ["Idle", "st"];
  $("houseLabel").textContent = `The house: solar ${kw(s.pv)} kW, house ${kw(s.load)} kW, battery ${Math.round(s.soc)}% ${bs.textContent.toLowerCase()}, grid ${gs.textContent.toLowerCase()} ${kw(s.grid)} kW`;
}

function renderPlanCard(s) {
  const m = statusMinutes(), c = s.controls || {};
  const tag = (el, text, color) => { el.textContent = text; el.className = "tag " + color; };
  if (c.held) tag($("planTag"), "Hands off", "amber");
  else if (c.skip_buy || c.target) tag($("planTag"), "Changed today", "amber");
  else tag($("planTag"), "Automatic", "green");
  let time, label, color, text;
  if (m < 600) [time, label, color, text] = ["Until 10:00", "Self-use", "slate", "The battery runs the house until the 10am charge window."];
  else if (m < 840) {
    [time, label, color] = ["10:00–14:00", "Charge", "green"];
    text = c.skip_buy ? "Grid buying is off today, so solar only."
      : s.plan_kwh > 0 ? `Buying ${s.plan_kwh.toFixed(1)} kWh at 11c before 2pm; solar fills the rest.` : "Solar only, no grid buying needed.";
  } else if (m < 1020) [time, label, color, text] = ["14:00–17:00", "Solar top-up", "amber", "Solar fills the battery before the 5pm export."];
  else if (m < 1260) {
    [time, label, color] = ["17:00–21:00", "Export", "blue"];
    text = s.soc <= s.target + 1 ? `The battery runs the house; it is at the ${s.target}% target.`
      : s.mode === "Custom" && s.pout > 0 ? `Exporting up to ${kw(s.pout)} kW at 28c to reach ${s.target}% at 9pm.` : `Aiming for ${s.target}% at 9pm.`;
  } else [time, label, color, text] = ["21:00–10:00", "Self-use", "slate", "The battery runs the house overnight."];
  if (c.held && c.hold_until) text = `Hands off until ${clock(c.hold_until)}. ` + text;
  $("winTime").textContent = time;
  tag($("winTag"), label, color);
  $("winText").textContent = text;
  $("nowMark").style.left = (m / 1440 * 100).toFixed(2) + "%";
}

function renderBattery(s) {
  const kwh = s.soc / 100 * s.battery_kwh, m = statusMinutes();
  $("soc").textContent = Math.round(s.soc);
  $("socKwh").textContent = `${kwh.toFixed(1)} of ${s.battery_kwh} kWh`;
  const on = s.soc > 2 ? Math.max(1, Math.round(s.soc / 10)) : 0;
  $("pills").querySelectorAll("i").forEach((p, i) => p.classList.toggle("on", i < on));
  $("pills").classList.toggle("low", s.soc <= s.target);
  $("targetV").textContent = s.target + "%";
  $("sellV").textContent = m < 1260 ? Math.max(0, (s.soc - s.target) / 100 * s.battery_kwh).toFixed(1) + " kWh" : "Done today";
  $("pinPout").textContent = `${kw(s.pin)} / ${kw(s.pout)} kW`;
}

function renderStatus(s) {
  status = s;
  const age = s.time ? (Date.now() - new Date(s.time).getTime()) / 1000 : Infinity;
  $("health").className = "chip " + (age < 240 ? "ok" : age < 900 ? "stale" : "down");
  $("healthText").textContent = !s.time ? "No reading yet" : age < 240 ? "Live" : age < 5400 ? Math.round(age / 60) + " min ago" : "Offline";
  $("updated").textContent = !s.time ? "Waiting for the Mac" : age < 5400 ? "Updated " + new Date(s.time).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : "Last reading " + new Date(s.time).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
  $("errorCard").hidden = !s.error;
  $("errorText").textContent = s.error ? s.error + ". The inverter keeps running its own schedule." : "";
  if (s.soc == null) return;
  $("periodChip").hidden = !PERIOD[s.import_period];
  $("periodChip").textContent = PERIOD[s.import_period] || "";
  $("modeChip").hidden = !s.mode;
  $("modeChip").textContent = s.mode + " mode";

  renderHouse(s);
  renderPlanCard(s);
  renderBattery(s);

  const car = s.car;
  if (car && (car.car_amps >= 5 || car.amps)) {
    $("carCard").hidden = false;
    $("carTitle").textContent = car.amps ? `Tesla: charge up to ${car.amps} A` : "Tesla: do not charge now";
    $("carText").textContent = (car.car_amps >= 5 ? `Drawing about ${car.car_amps} A. ` : "Not charging. ") + (car.reason || "");
  } else {
    $("carCard").hidden = true;
  }

  $("events").innerHTML = (s.events || []).slice(0, 12).map((e) => {
    const li = document.createElement("li");
    li.innerHTML = `<time>${e.slice(11, 16)}</time>`;
    li.append(document.createTextNode(e.slice(20).replace(/^NOTIFY /, "").replace(/^SET /, "Changed ")));
    return li.outerHTML;
  }).join("") || "<li>No activity yet today.</li>";
}

// ---------------------------------------------------------------- history: charts

function dayBounds() {
  return [dayStart(dayOffset).getTime() / 1000, dayStart(dayOffset + 1).getTime() / 1000];
}

function lineChart(el, opts) {
  const width = Math.max(el.clientWidth, 280), height = opts.height;
  const pad = { l: 34, r: 8, t: 8, b: 22 };
  const [x0, x1] = dayBounds();
  const X = (t) => pad.l + (t - x0) / (x1 - x0) * (width - pad.l - pad.r);
  const [y0, y1] = opts.domain;
  const Y = (v) => pad.t + (1 - (v - y0) / (y1 - y0)) * (height - pad.t - pad.b);
  const series = opts.series.filter((s) => !s.hidden);
  let g = "";
  for (const v of opts.ticks) {
    g += `<line x1="${pad.l}" x2="${width - pad.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="${v === 0 && y0 < 0 ? "rgba(255,255,255,0.22)" : "rgba(255,255,255,0.07)"}" ${v === 0 && y0 < 0 ? "" : 'stroke-dasharray="3 4"'}/>`;
    g += `<text x="${pad.l - 6}" y="${Y(v) + 3.5}" text-anchor="end">${opts.fmt(v)}</text>`;
  }
  for (let h = 6; h <= 18; h += 6) g += `<text x="${X(x0 + h * 3600)}" y="${height - 5}" text-anchor="middle">${h === 12 ? "12pm" : h > 12 ? h - 12 + "pm" : h + "am"}</text>`;
  if (opts.target != null) g += `<line x1="${pad.l}" x2="${width - pad.r}" y1="${Y(opts.target)}" y2="${Y(opts.target)}" stroke="var(--solar)" stroke-width="1.2" stroke-dasharray="4 4"/>`;
  let defs = "";
  const lines = series.map((s, i) => {
    const pts = samples.map((r) => `${X(r[0]).toFixed(1)},${Y(s.get(r)).toFixed(1)}`);
    let area = "";
    if (s.fill) {
      const id = el.id + "Fill" + i;
      defs += `<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${s.fill}" stop-opacity="0.26"/><stop offset="1" stop-color="${s.fill}" stop-opacity="0"/></linearGradient>`;
      const base = Y(Math.max(y0, 0));
      area = `<path d="M${X(samples[0][0]).toFixed(1)},${base} L${pts.join(" L")} L${X(samples[samples.length - 1][0]).toFixed(1)},${base} Z" fill="url(#${id})"/>`;
    }
    return area + `<polyline points="${pts.join(" ")}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  }).join("");
  el.innerHTML = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${opts.label}"><defs>${defs}</defs>${g}${lines}
    <line class="cross" y1="${pad.t}" y2="${height - pad.b}" stroke="var(--solar)" stroke-opacity="0.7" stroke-width="1" visibility="hidden"/>
    <g class="marks"></g><rect x="${pad.l}" y="0" width="${width - pad.l - pad.r}" height="${height}" fill="transparent"/></svg><div class="tip"></div>`;
  const svg = el.querySelector("svg"), tip = el.querySelector(".tip"), cross = el.querySelector(".cross"), marks = el.querySelector(".marks");
  const move = (clientX) => {
    if (!samples.length) return;
    const box = svg.getBoundingClientRect();
    const t = x0 + ((clientX - box.left) * width / box.width - pad.l) / (width - pad.l - pad.r) * (x1 - x0);
    let best = samples[0];
    for (const r of samples) if (Math.abs(r[0] - t) < Math.abs(best[0] - t)) best = r;
    const x = X(best[0]);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
    marks.innerHTML = series.map((s) => `<circle cx="${x}" cy="${Y(s.get(best))}" r="4.5" fill="${s.color}" stroke="var(--card)" stroke-width="2"/>`).join("");
    tip.innerHTML = `<div class="t">${hhmm(best[0])}</div>` + opts.tipRows(best).map(([color, name, val], i) =>
      `<div class="row${color ? "" : " sep"}">${color ? `<i style="background:${color}"></i>` : ""}${name}<b>${val}</b></div>`).join("");
    tip.style.display = "block";
    const px = x * box.width / width;
    const left = px > box.width / 2 ? px - tip.offsetWidth - 14 : px + 14;
    tip.style.left = clamp(left, 0, box.width - tip.offsetWidth) + "px";
    tip.style.top = "6px";
  };
  const hide = () => { tip.style.display = "none"; cross.setAttribute("visibility", "hidden"); marks.innerHTML = ""; };
  svg.addEventListener("pointermove", (e) => move(e.clientX));
  svg.addEventListener("pointerdown", (e) => move(e.clientX));
  svg.addEventListener("pointerleave", hide);
}

function renderToggles() {
  $("toggles").innerHTML = SERIES.map((s) => `<button type="button" class="toggle" data-key="${s.key}" aria-pressed="${!hiddenSeries.has(s.key)}"><i style="background:${s.color}"></i>${s.name}</button>`).join("");
}
$("toggles").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-key]");
  if (!b) return;
  const k = Number(b.dataset.key);
  hiddenSeries.has(k) ? hiddenSeries.delete(k) : hiddenSeries.add(k);
  renderToggles();
  renderCharts();
});

function energy(rows) {
  const e = { solar: 0, house: 0, ch: 0, dis: 0, buy: 0, sell: 0 };
  for (let i = 0; i < rows.length - 1; i++) {
    const r = rows[i], h = Math.min(rows[i + 1][0] - r[0], 300) / 3600 / 1000;
    e.solar += r[2] * h; e.house += r[5] * h;
    if (r[3] > 0) e.dis += r[3] * h; else e.ch -= r[3] * h;
    if (r[4] > 0) e.buy += r[4] * h; else e.sell -= r[4] * h;
  }
  return e;
}

function renderCharts() {
  if (view !== "history") return;
  const name = dayName(dayOffset);
  $("dayLbl").textContent = name;
  $("nextDay").disabled = dayOffset >= 0;
  const e = energy(samples);
  const tile = (id, v) => setV($(id), samples.length ? v.toFixed(1) : "--", "kWh");
  tile("tSolar", e.solar); tile("tHouse", e.house); tile("tCharged", e.ch); tile("tDischarged", e.dis); tile("tBought", e.buy); tile("tSold", e.sell);
  const target = dayOffset === 0 && status ? status.target : null;
  $("socTargetLbl").textContent = target != null ? `9pm target ${target}%` : "";
  if (!samples.length) {
    $("socChart").innerHTML = $("powerChart").innerHTML = '<div class="empty">No readings for this day.</div>';
    $("hourTable").innerHTML = "";
  } else {
    let lo = 0, hi = 1;
    for (const r of samples) for (const s of SERIES) if (!hiddenSeries.has(s.key)) { lo = Math.min(lo, r[s.key] / 1000); hi = Math.max(hi, r[s.key] / 1000); }
    const step = (hi - lo) > 12 ? 5 : 2;
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    const ticks = [];
    for (let v = lo; v <= hi; v += step) ticks.push(v);
    lineChart($("powerChart"), {
      height: 230, domain: [lo, hi], ticks, fmt: (v) => String(v).replace("-", "−"),
      label: "Solar, house, battery and grid power, " + name,
      series: SERIES.map((s) => ({ color: s.color, hidden: hiddenSeries.has(s.key), fill: s.key === 2 ? "#f6a623" : null, get: (r) => r[s.key] / 1000 })),
      tipRows: (r) => [...SERIES.filter((s) => !hiddenSeries.has(s.key)).map((s) => { const [n, v] = s.tip(r[s.key] / 1000); return [s.color, n, v.toFixed(2) + " kW"]; }), [null, "Battery", Math.round(r[1]) + "%"]],
    });
    lineChart($("socChart"), {
      height: 120, domain: [0, 100], ticks: [0, 50, 100], fmt: (v) => v + "%", target,
      label: "Battery charge, " + name,
      series: [{ color: "var(--batt)", fill: "#3dd68c", get: (r) => r[1] }],
      tipRows: (r) => [["var(--batt)", "Battery", Math.round(r[1]) + "%"]],
    });
    const hours = {};
    for (const r of samples) (hours[new Date(r[0] * 1000).getHours()] ||= []).push(r);
    const avg = (rs, k) => (rs.reduce((a, r) => a + r[k], 0) / rs.length / 1000).toFixed(1);
    $("hourTable").innerHTML = "<tr><th>Hour</th><th>Battery</th><th>Solar</th><th>House</th><th>Battery kW</th><th>Grid kW</th></tr>" +
      Object.keys(hours).map(Number).sort((a, b) => a - b).map((h) => {
        const rs = hours[h], last = rs[rs.length - 1];
        const lbl = h === 0 ? "12am" : h === 12 ? "12pm" : h > 12 ? h - 12 + "pm" : h + "am";
        return `<tr><td>${lbl}</td><td>${Math.round(last[1])}%</td><td>${avg(rs, 2)}</td><td>${avg(rs, 5)}</td><td>${avg(rs, 3)}</td><td>${avg(rs, 4)}</td></tr>`;
      }).join("");
  }
  renderBill();
  renderDays();
}

// ---------------------------------------------------------------- history: money

function renderBill() {
  const key = isoDay(dayStart(dayOffset));
  const d = dayOffset === 0 && status && status.totals ? { totals: status.totals, money: status.money, partial: status.partial } : days.find((x) => x.day === key);
  const money = (v) => "$" + Math.abs(v).toFixed(2);
  if (!d || !d.money) {
    $("billAmt").textContent = "--"; $("billAmt").className = "amt"; $("billKind").textContent = "";
    $("money").innerHTML = ""; $("moneyNote").textContent = "No bill for this day.";
    return;
  }
  const t = d.totals || {}, net = d.money.net;
  $("billAmt").textContent = money(net);
  $("billAmt").className = "amt" + (net < 0 ? " credit" : "");
  $("billKind").textContent = net < 0 ? "credit" : "cost";
  const rows = [
    ["Sold 5–9pm at 28c", t.fit_evening, RATE.fit_evening, true], ["Sold other times at 3c", t.fit_other, RATE.fit_other, true],
    ["Bought at 11c", t.shoulder, RATE.shoulder, false], ["Bought at 32c", t.offpeak, RATE.offpeak, false], ["Bought at 41.9c", t.peak, RATE.peak, false],
  ].filter(([, q], i) => i < 3 || (q || 0) >= 0.05);
  $("money").innerHTML = rows.map(([label, q, rate, plus]) =>
    `<span>${label}</span><span class="q">${(q || 0).toFixed(1)} kWh</span><span class="m${plus ? " plus" : ""}">${plus ? "+" : "−"}$${((q || 0) * rate).toFixed(2)}</span>`).join("") +
    `<span>Supply charge</span><span></span><span class="m">−$${(d.money.supply || 0).toFixed(2)}</span>`;
  $("moneyNote").textContent = (d.partial ? "Counted only while the controller was running. " : "") + "Public holidays are treated as normal weekdays.";
}

function renderDays() {
  const list = days.slice(0, 14).reverse();
  const nets = list.map((d) => (d.money ? d.money.net : 0));
  const total = nets.reduce((a, b) => a + b, 0);
  $("daysTotal").textContent = list.length ? "$" + Math.abs(total).toFixed(2) + (total < 0 ? " credit" : " cost") : "";
  $("daysTotal").style.color = total < 0 ? "var(--batt)" : "var(--text)";
  if (!list.length) { $("daysChart").innerHTML = '<div class="empty">No days yet.</div>'; $("daysTable").innerHTML = ""; return; }
  const W = Math.max($("daysChart").clientWidth, 280), H = 110, zero = 64, max = Math.max(1, ...nets.map(Math.abs));
  const slot = W / 14, bw = Math.min(18, slot - 6), sel = isoDay(dayStart(dayOffset));
  const bars = list.map((d, i) => {
    const v = nets[i], h = Math.max(Math.abs(v) / max * 54, 2), x = i * slot + (slot - bw) / 2;
    const fill = d.day === sel ? (v < 0 ? "var(--batt)" : "#9ca3af") : v < 0 ? "#2f7a55" : "#6b7280";
    const lbl = new Date(d.day + "T12:00:00").toLocaleDateString([], { day: "numeric", month: "short" });
    return `<rect x="${x.toFixed(1)}" y="${(v < 0 ? zero - h : zero).toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="4" fill="${fill}"><title>${lbl}: $${Math.abs(v).toFixed(2)} ${v < 0 ? "credit" : "cost"}</title></rect>`;
  }).join("");
  const first = new Date(list[0].day + "T12:00:00").toLocaleDateString([], { day: "numeric", month: "short" });
  const last = new Date(list[list.length - 1].day + "T12:00:00").toLocaleDateString([], { day: "numeric", month: "short" });
  $("daysChart").innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily bill, last ${list.length} days: $${Math.abs(total).toFixed(2)} ${total < 0 ? "credit" : "cost"} in total">
    <line x1="0" x2="${W}" y1="${zero}" y2="${zero}" stroke="rgba(255,255,255,0.18)"/>${bars}
    <text x="0" y="${H - 4}">${first}</text><text x="${W}" y="${H - 4}" text-anchor="end">${last}</text></svg>`;
  const money = (v) => v == null ? "–" : (v < 0 ? "−$" : "$") + Math.abs(v).toFixed(2);
  $("daysTable").innerHTML = "<tr><th>Day</th><th>Bought 11c</th><th>Bought 32–42c</th><th>Sold 28c</th><th>Sold 3c</th><th>Net</th></tr>" +
    days.slice(0, 14).map((d) => {
      const t = d.totals || {}, net = d.money ? d.money.net : null, k = (v) => (v || 0).toFixed(1);
      const lbl = new Date(d.day + "T12:00:00").toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
      return `<tr><td>${lbl}${d.partial ? " *" : ""}</td><td>${k(t.shoulder)}</td><td>${k((t.peak || 0) + (t.offpeak || 0))}</td><td>${k(t.fit_evening)}</td><td>${k(t.fit_other)}</td><td class="${net < 0 ? "neg" : ""}">${money(net)}</td></tr>`;
    }).join("");
}

async function loadDay() {
  const [from, to] = dayBounds();
  samples = await api(`samples?from=${from}&to=${to}`);
  renderCharts();
}
$("prevDay").addEventListener("click", () => { dayOffset -= 1; loadDay().catch(() => {}); });
$("nextDay").addEventListener("click", () => { if (dayOffset < 0) { dayOffset += 1; loadDay().catch(() => {}); } });

// ---------------------------------------------------------------- plan controls (today only; the Mac applies them)

let controls = null; // what the cloud holds
let autoTarget = null; // the controller's own 9pm target, seen while no override is applied
const form = { target: null, skip: false, hold: 0 };
let holdOpts = [{ label: "Off", value: null }];
let ctlDirty = false;

function macDay() { return status && status.time ? status.time.slice(0, 10) : isoDay(new Date()); }
function todays() { return controls && controls.day === macDay() ? controls : null; }
const nowHM = () => { const d = new Date(); return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`; };

function buildHoldOpts(c) {
  const now = new Date(), mins = now.getHours() * 60 + now.getMinutes();
  const opts = [{ label: "Off", value: null }];
  if (c && c.hold_until && c.hold_until > nowHM()) opts.push({ label: "Until " + clock(c.hold_until), value: c.hold_until });
  for (const [label, m] of [["For 1 hour", 60], ["For 2 hours", 120], ["For 4 hours", 240]]) {
    const end = Math.min(mins + m, 23 * 60 + 59);
    opts.push({ label, value: `${pad2(Math.floor(end / 60))}:${pad2(end % 60)}` });
  }
  if (mins < 21 * 60) opts.push({ label: "Until 9pm", value: "21:00" });
  return opts;
}

function fillControls() {
  const c = todays() || {};
  form.target = c.target || null;
  form.skip = !!c.skip_buy;
  holdOpts = buildHoldOpts(c);
  form.hold = c.hold_until && c.hold_until > nowHM() ? 1 : 0;
  ctlDirty = false;
  renderCtl();
}

function renderCtl() {
  const c = todays();
  const val = form.target ?? autoTarget ?? (status ? status.target : 30);
  const slider = $("ctlTarget");
  slider.value = val;
  slider.style.setProperty("--pct", ((val - 15) / 75 * 100).toFixed(1) + "%");
  $("ctlTargetV").textContent = val;
  $("ctlTargetNote").textContent = form.target == null ? "Automatic" : "Your setting";
  $("ctlAuto").disabled = form.target == null;
  const m = statusMinutes(), soc = status ? status.soc : 100, cap = status ? status.battery_kwh : 50;
  const start = m >= 1020 ? soc : 100, give = Math.max((start - val) / 100 * cap, 0);
  $("ctlGive").textContent = m >= 1260 ? "Tonight's export window is over."
    : give < 0.5 ? "The battery keeps its charge for tonight (no export)."
    : `${m >= 1020 ? "From now" : "If full at 5pm"}, the battery gives up to ${give.toFixed(0)} kWh by 9pm.`;
  $("buyAuto").setAttribute("aria-pressed", String(!form.skip));
  $("buyOff").setAttribute("aria-pressed", String(form.skip));
  $("buyNote").textContent = form.skip ? "Solar only today. On a cloudy day the battery may not be full by 5pm."
    : "Buys only the gap solar will not fill by 5pm, as late as possible, at 11c.";
  form.hold = clamp(form.hold, 0, holdOpts.length - 1);
  $("holdText").textContent = holdOpts[form.hold].label;
  $("holdDown").disabled = form.hold === 0;
  $("holdUp").disabled = form.hold === holdOpts.length - 1;
  const changed = c && (c.skip_buy || c.target || (c.hold_until && c.hold_until > nowHM()));
  $("ctlTag").textContent = changed ? "Changed today" : "Automatic";
  $("ctlTag").className = "tag end " + (changed ? "amber" : "green");
  ctlStateText();
}

function ctlStateText() {
  const c = todays(), applied = status && status.controls && c && status.controls.rev === c.rev;
  const auto = !c || (!c.skip_buy && !c.target && !c.hold_until);
  const el = $("ctlState");
  el.classList.toggle("applied", !!applied && !ctlDirty && !auto);
  el.textContent = ctlDirty ? "Not saved yet."
    : auto && (!c || applied) ? "Automatic. Changes here last until midnight."
    : auto ? "Back to automatic. The Mac picks it up within a minute or two."
    : applied ? "The Mac is following this. It goes back to automatic at midnight."
    : "Saved. The Mac picks it up within a minute or two.";
}

const edit = (fn) => { fn(); ctlDirty = true; renderCtl(); };
$("ctlTarget").addEventListener("input", (e) => edit(() => { form.target = Number(e.target.value); }));
$("ctlAuto").addEventListener("click", () => edit(() => { form.target = null; }));
$("buyAuto").addEventListener("click", () => edit(() => { form.skip = false; }));
$("buyOff").addEventListener("click", () => edit(() => { form.skip = true; }));
$("holdDown").addEventListener("click", () => edit(() => { form.hold -= 1; }));
$("holdUp").addEventListener("click", () => edit(() => { form.hold += 1; }));

async function saveControls(body) {
  $("ctlSave").disabled = $("ctlReset").disabled = true;
  try {
    controls = await api("controls", { method: "PUT", body: JSON.stringify({ day: macDay(), ...body }) });
    fillControls();
  } catch (err) {
    $("ctlState").textContent = err instanceof Unauthorized ? "Connect this device first." : "Could not save: " + err.message;
  } finally {
    $("ctlSave").disabled = $("ctlReset").disabled = false;
  }
}
$("ctlSave").addEventListener("click", () => {
  const body = {};
  if (form.skip) body.skip_buy = true;
  if (form.target != null) body.target = form.target;
  if (holdOpts[form.hold].value) body.hold_until = holdOpts[form.hold].value;
  saveControls(body);
});
$("ctlReset").addEventListener("click", () => saveControls({}));

// ---------------------------------------------------------------- Tesla at home (stays until changed)

let carSetting = null; // { home: true | false | null }

function renderCar() {
  const home = carSetting ? carSetting.home : null;
  $("carAuto").setAttribute("aria-pressed", String(home === null));
  $("carIn").setAttribute("aria-pressed", String(home === true));
  $("carOut").setAttribute("aria-pressed", String(home === false));
  const now = status && status.car_home != null ? status.car_home : null;
  $("carHomeTag").textContent = now === null ? "Unknown" : now ? "At home now" : "Away now";
  $("carHomeTag").className = "tag end " + (now ? "green" : "slate");
  const applied = status && status.car_home_auto === (home === null) && (home === null || status.car_home === home);
  $("carHomeNote").textContent = (home === null
    ? "Follows the weekly pattern: home Thursday to Sunday, away 8am–5pm Monday to Wednesday."
    : home ? "The Mac tells you how fast the car can charge while the home battery still gets full by 5pm. Set it back when the car leaves."
    : "No Tesla advice, and a big load is not taken for the car.")
    + (applied ? "" : " The Mac picks this up within a minute or two.");
}

async function setCar(home) {
  for (const id of ["carAuto", "carIn", "carOut"]) $(id).disabled = true;
  try {
    carSetting = await api("car", { method: "PUT", body: JSON.stringify({ home }) });
    renderCar();
  } catch (err) {
    $("carHomeNote").textContent = err instanceof Unauthorized ? "Connect this device first." : "Could not save: " + err.message;
  } finally {
    for (const id of ["carAuto", "carIn", "carOut"]) $(id).disabled = false;
  }
}
$("carAuto").addEventListener("click", () => setCar(null));
$("carIn").addEventListener("click", () => setCar(true));
$("carOut").addEventListener("click", () => setCar(false));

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

async function refresh() {
  try {
    const [s, d, c, car] = await Promise.all([api("status"), api("days?n=14"), api("controls"), api("car")]);
    $("pairCard").hidden = true;
    controls = c;
    carSetting = car;
    days = d;
    const t = todays();
    if (s.target != null && !(t && t.target)) autoTarget = s.target;
    renderStatus(s);
    if (!ctlDirty) fillControls(); else renderCtl();
    renderCar();
    if (view === "history") {
      if (dayOffset === 0) await loadDay(); else renderCharts();
    }
  } catch (err) {
    if (err instanceof Unauthorized) {
      const had = !!getToken();
      setToken(null);
      showPair(had ? "That pairing code was not accepted." : "");
      $("health").className = "chip stale";
      $("healthText").textContent = "Not connected";
      $("updated").textContent = "Connect this device to see the battery";
      return;
    }
    $("health").className = "chip down";
    $("healthText").textContent = navigator.onLine ? "Cannot reach the cloud" : "Offline";
  }
}

renderToggles();
route();
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").then(() => pushState()).catch(() => pushState());
else pushState();
refresh();
setInterval(refresh, 60000);
let rt;
addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(renderCharts, 150); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
