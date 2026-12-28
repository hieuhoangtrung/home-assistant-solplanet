// Solar battery cloud: stores what the Mac controller sends and serves it to the installed app.
// The Worker never talks to the inverter; the Mac controller stays the only thing that changes settings. The app can
// leave plan controls for today here; the Mac collects them with its next sync, checks them again and applies them.

import { allowedEndpoint, sendPush } from "./push.js";

const MAX_SAMPLES = 3000; // per ingest request
const SILENT_AFTER_S = 15 * 60; // alert when the controller has not synced for this long

const json = (data, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store", "x-content-type-options": "nosniff" },
  });

async function bearerMatches(request, secret) {
  const m = (request.headers.get("authorization") || "").match(/^Bearer (\S+)$/);
  if (!m || !secret) return false;
  const te = new TextEncoder();
  const [a, b] = await Promise.all([
    crypto.subtle.digest("SHA-256", te.encode(m[1])),
    crypto.subtle.digest("SHA-256", te.encode(secret)),
  ]);
  return crypto.subtle.timingSafeEqual(a, b);
}

async function getMeta(env, key) {
  const row = await env.DB.prepare("SELECT value FROM meta WHERE key = ?").bind(key).first();
  return row ? row.value : null;
}

const putMeta = (env, key, value) =>
  env.DB.prepare("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value").bind(key, value);

async function readJson(request, limit = 1_000_000) {
  const text = await request.text();
  if (text.length > limit) throw new Error("body too large");
  return JSON.parse(text);
}

// ---------------------------------------------------------------- push

async function pushAll(env, message) {
  const { results } = await env.DB.prepare("SELECT endpoint, p256dh, auth FROM push_subs").all();
  const gone = [];
  await Promise.all(results.map(async (sub) => {
    try {
      const status = await sendPush(env, sub, message);
      if (status === 404 || status === 410) gone.push(sub.endpoint);
      else if (status >= 400) console.log("push failed", status, new URL(sub.endpoint).hostname);
    } catch (err) {
      console.log("push error", String(err));
    }
  }));
  if (gone.length) await env.DB.batch(gone.map((e) => env.DB.prepare("DELETE FROM push_subs WHERE endpoint = ?").bind(e)));
  return { sent: results.length - gone.length, removed: gone.length };
}

// ---------------------------------------------------------------- controller (device token)

const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

async function ingest(request, env) {
  const body = await readJson(request, 2_000_000);
  const stmts = [];

  const rows = Array.isArray(body.samples) ? body.samples.slice(0, MAX_SAMPLES) : [];
  const clean = rows
    .filter((r) => Array.isArray(r) && r.length >= 6 && r.slice(0, 6).every((v) => num(v) !== null))
    .map((r) => [Math.trunc(r[0]), r[1], Math.round(r[2]), Math.round(r[3]), Math.round(r[4]), Math.round(r[5]),
      num(r[6]) === null ? null : Math.round(r[6])]);
  for (let i = 0; i < clean.length; i += 14) { // 14 rows x 7 values stays under D1's 100 bound parameters
    const chunk = clean.slice(i, i + 14);
    stmts.push(env.DB.prepare(
      "INSERT OR REPLACE INTO samples (ts, soc, pv, batt, grid, load, car) VALUES " + chunk.map(() => "(?,?,?,?,?,?,?)").join(","),
    ).bind(...chunk.flat()));
  }

  const events = Array.isArray(body.events) ? body.events.filter((e) => typeof e === "string" && /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d /.test(e)) : [];
  for (const line of events.slice(0, 200)) {
    stmts.push(env.DB.prepare("INSERT OR IGNORE INTO events (line, ts) VALUES (?, ?)").bind(line.slice(0, 1000), line.slice(0, 19)));
  }

  const status = body.status && typeof body.status === "object" ? body.status : null;
  if (status) {
    stmts.push(putMeta(env, "status", JSON.stringify(status)));
    const day = typeof status.time === "string" ? status.time.slice(0, 10) : null;
    if (day && /^\d{4}-\d\d-\d\d$/.test(day) && status.totals) {
      const data = { totals: status.totals, money: status.money, partial: !!status.partial, soc: status.soc, target: status.target };
      stmts.push(env.DB.prepare("INSERT OR REPLACE INTO days (day, data) VALUES (?, ?)").bind(day, JSON.stringify(data)));
    }
  }
  // Past days from the controller's 9:05pm summaries (today's row comes from the status above).
  const past = Array.isArray(body.days) ? body.days.slice(0, 400) : [];
  for (const d of past) {
    if (!d || typeof d.day !== "string" || !/^\d{4}-\d\d-\d\d$/.test(d.day) || typeof d.totals !== "object") continue;
    const data = { totals: d.totals, money: d.money, partial: !!d.partial, soc: num(d.soc) };
    stmts.push(env.DB.prepare("INSERT OR REPLACE INTO days (day, data) VALUES (?, ?)").bind(d.day, JSON.stringify(data)));
  }
  stmts.push(putMeta(env, "last_ingest", String(Math.floor(Date.now() / 1000))));
  await env.DB.batch(stmts);

  if (await getMeta(env, "silent_alerted")) {
    await env.DB.prepare("DELETE FROM meta WHERE key = 'silent_alerted'").run();
    await pushAll(env, { title: "Solar battery", body: "The Mac controller is syncing again." });
  }
  const [controls, car] = await Promise.all([getMeta(env, "controls"), getMeta(env, "car")]);
  return json({ ok: true, samples: clean.length, events: events.length, last: clean.length ? clean[clean.length - 1][0] : null,
    controls: controls ? JSON.parse(controls) : null, car: car ? JSON.parse(car) : null });
}

async function notify(request, env) {
  const body = await readJson(request, 10_000);
  const title = String(body.title || "Solar battery").slice(0, 100);
  const text = String(body.body || "").slice(0, 1000);
  if (!text) return json({ error: "body required" }, 400);
  return json(await pushAll(env, { title, body: text }));
}

// ---------------------------------------------------------------- app (app token)

// Plan controls for one day (the controller's local date). Every field is optional; missing means automatic.
//   skip_buy: true      no grid buying in the 10am-2pm window (solar only)
//   target: 15-90       % to leave at 9pm (90 keeps the battery for the night: no export)
//   hold_until: "HH:MM" the controller changes nothing (except the main switch guard) until this time
function cleanControls(body) {
  if (!body || typeof body !== "object" || !/^\d{4}-\d\d-\d\d$/.test(body.day || "")) throw new RangeError("day required");
  const out = { day: body.day, rev: Date.now() };
  if (body.skip_buy === true) out.skip_buy = true;
  if (body.target != null) {
    if (!Number.isInteger(body.target) || body.target < 15 || body.target > 90) throw new RangeError("target must be 15-90");
    out.target = body.target;
  }
  if (body.hold_until != null) {
    const m = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(body.hold_until);
    if (!m) throw new RangeError("hold_until must be HH:MM");
    out.hold_until = body.hold_until;
  }
  return out;
}

async function controls(env) {
  const c = await getMeta(env, "controls");
  return json(c ? JSON.parse(c) : null);
}

async function setControls(request, env) {
  let c;
  try { c = cleanControls(await readJson(request, 2_000)); } catch (err) {
    if (err instanceof RangeError) return json({ error: err.message }, 400);
    throw err;
  }
  await putMeta(env, "controls", JSON.stringify(c)).run();
  return json(c);
}

// Whether the Tesla is at home. Unlike the plan controls it stays until changed.
//   home: true / false, or null = automatic (the controller's weekly pattern)
async function getCar(env) {
  const c = await getMeta(env, "car");
  return json(c ? JSON.parse(c) : { home: null });
}

async function setCar(request, env) {
  const body = await readJson(request, 1_000);
  if (!body || typeof body !== "object" || !(body.home === true || body.home === false || body.home === null)) {
    return json({ error: "home must be true, false or null" }, 400);
  }
  const c = { home: body.home, rev: Date.now() };
  await putMeta(env, "car", JSON.stringify(c)).run();
  return json(c);
}

async function status(env) {
  const [s, last, ev] = await Promise.all([
    getMeta(env, "status"),
    getMeta(env, "last_ingest"),
    env.DB.prepare("SELECT line FROM events ORDER BY ts DESC LIMIT 30").all(),
  ]);
  return json({ ...(s ? JSON.parse(s) : {}), synced: last ? Number(last) : null, events: ev.results.map((r) => r.line) });
}

async function samples(url, env) {
  const now = Math.floor(Date.now() / 1000);
  const to = Number(url.searchParams.get("to")) || now;
  const from = Number(url.searchParams.get("from")) || to - 86400;
  if (!(to > from) || to - from > 3 * 86400) return json({ error: "range must be under 3 days" }, 400);
  const rows = await env.DB.prepare(
    "SELECT ts, soc, pv, batt, grid, load, car FROM samples WHERE ts >= ? AND ts < ? ORDER BY ts",
  ).bind(from, to).raw();
  return json(rows);
}

async function days(url, env) {
  const n = Math.min(Math.max(Number(url.searchParams.get("n")) || 14, 1), 400);
  const { results } = await env.DB.prepare("SELECT day, data FROM days ORDER BY day DESC LIMIT ?").bind(n).all();
  return json(results.map((r) => ({ day: r.day, ...JSON.parse(r.data) })));
}

async function subscribe(request, env) {
  const body = await readJson(request, 10_000);
  const { endpoint, keys } = body || {};
  if (!allowedEndpoint(endpoint) || !keys || typeof keys.p256dh !== "string" || typeof keys.auth !== "string") {
    return json({ error: "not a supported push subscription" }, 400);
  }
  await env.DB.prepare(
    "INSERT OR REPLACE INTO push_subs (endpoint, p256dh, auth, created) VALUES (?, ?, ?, ?)",
  ).bind(endpoint, keys.p256dh.slice(0, 200), keys.auth.slice(0, 100), Math.floor(Date.now() / 1000)).run();
  return json({ ok: true });
}

async function unsubscribe(request, env) {
  const body = await readJson(request, 10_000);
  await env.DB.prepare("DELETE FROM push_subs WHERE endpoint = ?").bind(String(body.endpoint || "")).run();
  return json({ ok: true });
}

// ---------------------------------------------------------------- router

async function handle(request, env) {
  const url = new URL(request.url);
  const route = `${request.method} ${url.pathname}`;

  if (route === "GET /api/push/key") return json({ key: env.VAPID_PUBLIC_KEY || null });

  if (route === "POST /api/ingest" || route === "POST /api/notify") {
    if (!(await bearerMatches(request, env.DEVICE_TOKEN))) return json({ error: "unauthorized" }, 401);
    return route === "POST /api/ingest" ? ingest(request, env) : notify(request, env);
  }

  if (!(await bearerMatches(request, env.APP_TOKEN))) return json({ error: "unauthorized" }, 401);
  switch (route) {
    case "GET /api/status": return status(env);
    case "GET /api/samples": return samples(url, env);
    case "GET /api/days": return days(url, env);
    case "GET /api/controls": return controls(env);
    case "PUT /api/controls": return setControls(request, env);
    case "GET /api/car": return getCar(env);
    case "PUT /api/car": return setCar(request, env);
    case "POST /api/push/subscribe": return subscribe(request, env);
    case "POST /api/push/unsubscribe": return unsubscribe(request, env);
    case "POST /api/push/test": return json(await pushAll(env, { title: "Solar battery", body: "Test notification: this phone will get battery alerts." }));
    default: return json({ error: "not found" }, 404);
  }
}

export default {
  async fetch(request, env) {
    try {
      return await handle(request, env);
    } catch (err) {
      console.log("error", request.method, new URL(request.url).pathname, String(err));
      return json({ error: err instanceof SyntaxError ? "bad JSON" : "server error" }, err instanceof SyntaxError ? 400 : 500);
    }
  },

  async scheduled(event, env) {
    const last = Number(await getMeta(env, "last_ingest"));
    if (!last || (await getMeta(env, "silent_alerted"))) return;
    const quiet = Math.floor(Date.now() / 1000) - last;
    if (quiet < SILENT_AFTER_S) return;
    await putMeta(env, "silent_alerted", String(Date.now())).run();
    await pushAll(env, {
      title: "Solar battery",
      body: `The Mac controller has not synced for ${Math.round(quiet / 60)} minutes. The inverter keeps running its own schedule; check that the Mac is awake and online.`,
    });
  },
};
