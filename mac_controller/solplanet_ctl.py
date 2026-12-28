#!/usr/bin/env python3
"""Battery controller that runs on a Mac and talks to the Solplanet dongle directly (no Home Assistant).

Daily plan (AGL Battery Rewards):
  10:00-14:00  charge slot. Solar first; buy from the grid only the gap that spare solar will not fill by 5pm.
  14:00        back to Custom mode (outside a slot it behaves like self-consumption, so solar still fills the battery).
  17:00-21:00  discharge slot. Export power is set so the battery lands on the 9pm target.
  21:00        back to Custom mode with safe default powers.

Fail-safe: whenever this program is not actively steering, the inverter is left in Custom mode with the
10-14 charge / 17-21 discharge schedule and default powers, so it still charges and exports if this Mac
sleeps or the program stops.

Usage:
  solplanet_ctl.py            run forever (launchd)
  solplanet_ctl.py --dry-run  run forever, log decisions, write nothing
  solplanet_ctl.py --status   print one reading and the decision for now, write nothing
  solplanet_ctl.py --pair     copy the phone app's pairing link to the clipboard (needs cloud_url and cloud_app_token)
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from collections import deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
DATA_DIR = Path.home() / "Library" / "Application Support" / "solplanet-ctl"
STATE_PATH = DATA_DIR / "state.json"
LOG_PATH = DATA_DIR / "controller.log"

DEFAULTS = {
    "dongle": "",                 # dongle IP on the home network; set in config.json
    "battery_sn": "",             # battery serial (Solplanet app); set in config.json
    "battery_kwh": 50.0,
    "target_9pm": 25,             # least % left at 9pm; raised when recent nights used more
    "floor_pct": 10,              # inverter discharge floor; below it the inverter charges itself from the grid at ~10 kW
    "night_margin": 1.15,         # keep this much more than the largest recent night used
    "night_target_max": 50,       # never keep more than this at 9pm
    "clear_sky_peak_kw": 9.5,     # ceiling for the solar estimate
    "solar_trust": 0.8,           # count only this share of expected spare solar
    "solar_trust_good": 0.9,      # ... when today's forecast has matched real solar within forecast_good_pct
    "forecast_good_pct": 10,
    "solar_trust_bad": 0.5,       # ... when today's solar has fallen short of the forecast by more than forecast_bad_pct
    "forecast_bad_pct": 30,       # (also: no waiting to buy later while the forecast is this far off)
    "bias_min": 0.15,             # least share of the forecast that today's real-vs-forecast ratio can scale it to
    "bias_fade_h": 4.0,           # that ratio fades back toward the plain forecast over about this many hours
    "cloud_cap_pct": 90,          # hours forecast with at least this much cloud cover ...
    "cloud_cap_factor": 0.3,      # ... count only this share of the forecast sunshine
    "future_load_cap_w": 3000,    # do not assume a big load (car) runs until 5pm
    "grid_limit_w": 12500,        # planning limit for grid import (the supply handles 13 kW; solar on top is extra)
    "guard_trip_w": 13000,        # cut charge power when grid import goes above this
    "pin_ceiling_w": 7000,
    "batt_max_charge_w": 10000,   # most the battery takes; Pin can follow solar up to this
    "export_trigger_w": 300,
    "defer_margin_h": 0.5,        # buy grid only when the gap would no longer fit before 2pm with this much spare time
    "surplus_alert_w": 2000,      # battery full and exporting more than this before 5pm -> suggest using it      # while grid-charging, raise Pin when export exceeds this
    "failsafe_pin_w": 4800,       # charge power the inverter uses 10-14 if nobody is steering
    "failsafe_pout_w": 6000,      # discharge power the inverter uses 17-21 if nobody is steering
    "latitude": -33.87,           # Sydney (from the Mac time zone); only used for sunrise/sunset
    "longitude": 151.21,
    "rates": {"peak": 41.91, "shoulder": 11.11, "offpeak": 32.12, "fit_evening": 28.0, "fit_other": 3.0, "supply": 166.617},
    "ntfy_topic": "",             # optional phone push via ntfy.sh; empty = Mac notifications only
    "healthcheck_url": "",        # optional dead-man ping (e.g. https://hc-ping.com/<uuid>); alerts if pings stop
    "healthcheck_every_s": 300,
    "status_bind": "127.0.0.1",   # read-only status page; publish to the phone with `tailscale serve`
    "status_port": 8765,
    "cloud_url": "",              # optional Cloudflare Worker (cloud/): readings, events and notifications go there each minute
    "cloud_token": "",            # device token for cloud_url (set by cloud/scripts/setup.mjs)
    "cloud_app_token": "",        # the phone app's pairing code, used only by --pair
    "app_controls": True,         # follow today's plan controls from the phone app (no grid buying, 9pm target, hands off)
    "forecast": True,             # hourly Open-Meteo cloud forecast (sends latitude/longitude rounded to 2 decimals)
    "hot_from_c": 28,             # afternoon above this: expect air conditioning on top of the normal house load
    "hot_w_per_c": 350,           # extra afternoon load per degree above hot_from_c; refitted daily from real load
    "hot_max_w": 4000,            # cap for that extra load
    "wall_connector": "",         # optional Tesla Wall Connector Gen 3 IP; its local API reports the car's real draw
    "schedule_read_s": 600,       # re-read Pin/Pout/slots this often (and after every write)
    "mode_read_s": 300,           # re-read the battery mode this often (and after every write)
    "pv_kw_per_sun": 11.0,        # starting guess: PV kW per 1000 W/m2 of sunshine; learned from readings
}

CHARGE = 2
DISCHARGE = 3
SLOTS = [(10 << 24) | (0 << 16) | (240 << 8) | CHARGE, (17 << 24) | (0 << 16) | (240 << 8) | DISCHARGE, 0, 0, 0, 0]
DAYS = ("Sun", "Mon", "Tus", "Wen", "Thu", "Fri", "Sat")
SELF_CONSUMPTION = 2
CUSTOM = 4
MODE_NAME = {SELF_CONSUMPTION: "Self-consumption", CUSTOM: "Custom"}

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if CONFIG_PATH.exists():
        user = json.loads(CONFIG_PATH.read_text())
        rates = {**cfg["rates"], **user.pop("rates", {})}
        cfg.update(user)
        cfg["rates"] = rates
    missing = [k for k in ("dongle", "battery_sn") if not cfg[k]]
    if missing:
        sys.exit(f"Set {', '.join(missing)} in {CONFIG_PATH}")
    return cfg


CFG = load_config()
DRY_RUN = "--dry-run" in sys.argv or "--status" in sys.argv


EVENTS: deque = deque(maxlen=30)  # recent actions and notifications for the status page


# ---------------------------------------------------------------- logging and notifications

def log(msg: str) -> None:
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    if msg.startswith(("NOTIFY", "SET", "error")):
        EVENTS.appendleft(line)
    print(line, flush=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a") as f:
        f.write(line + "\n")


def notify(msg: str, title: str = "Solar battery") -> None:
    log(f"NOTIFY {msg}")
    if "--status" in sys.argv:
        return
    try:
        script = f"display notification {json.dumps(msg)} with title {json.dumps(title)}"
        subprocess.run(["osascript", "-e", script], timeout=10, capture_output=True)
    except Exception as err:  # noqa: BLE001
        log(f"mac notification failed: {err}")
    if CFG.get("cloud_url") and CFG.get("cloud_token"):
        threading.Thread(target=_cloud_notify, args=(title, msg), daemon=True).start()
    topic = CFG.get("ntfy_topic")
    if topic:
        try:
            req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=msg.encode(), headers={"Title": title})
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as err:  # noqa: BLE001
            log(f"ntfy failed: {err}")


# ---------------------------------------------------------------- cloud sync (optional, outbound only)

CLOUD = {"busy": False, "synced": 0, "err_t": 0.0, "log_pos": 0, "pending": [], "after": None}
SUMMARY_RE = re.compile(r"NOTIFY Today: bought ([\d.]+) kWh shoulder, ([\d.]+) peak, ([\d.]+) off-peak \(\$([\d.]+)\); "
                        r"sold ([\d.]+) kWh 5-9pm and ([\d.]+) other \(\$([\d.]+)\); supply \$([\d.]+)\. Net \$(-?[\d.]+)\. "
                        r"Battery (\d+)%")


def _new_log_events(state: dict) -> None:
    """Queue controller log lines worth showing (notifications, setting changes, errors) not yet sent.

    Reads only what was appended since the last call; on first use it starts 7 days back.
    """
    after = CLOUD["after"] = CLOUD["after"] or state.get("cloud_events") or \
        f"{dt.datetime.now() - dt.timedelta(days=7):%Y-%m-%d %H:%M:%S}"
    try:
        size = LOG_PATH.stat().st_size
        if size < CLOUD["log_pos"]:  # log was replaced
            CLOUD["log_pos"] = 0
        with LOG_PATH.open("rb") as f:
            f.seek(CLOUD["log_pos"])
            chunk = f.read()
    except OSError:
        return
    end = chunk.rfind(b"\n") + 1  # leave a half-written last line for next time
    CLOUD["log_pos"] += end
    for line in chunk[:end].decode(errors="replace").splitlines():
        if line[:19] > after and line[20:].startswith(("NOTIFY", "SET", "error")):
            CLOUD["pending"].append(_redact(line))


def _redact(line: str) -> str:
    """Keep the battery serial and dongle address on the Mac (older error lines contain them)."""
    line = re.sub(r"sn=[A-Za-z0-9]+", "sn=…", line)
    for secret in (CFG["battery_sn"], CFG["dongle"]):
        if secret:
            line = line.replace(secret, "…")
    return line


def _summary_days(lines: list[str]) -> list[dict]:
    """Daily totals from the 9:05pm summary lines, so the history table has days from before the cloud existed."""
    out = []
    for line in lines:
        m = SUMMARY_RE.search(line)
        if m:
            v = [float(x) for x in m.groups()]
            out.append({"day": line[:10], "soc": v[9], "partial": "Counted only" in line or "not answering" in line,
                        "totals": dict(zip(("shoulder", "peak", "offpeak"), v[0:3]), fit_evening=v[4], fit_other=v[5]),
                        "money": {"buy": v[3], "sell": v[6], "supply": v[7], "net": v[8]}})
    return out


def _cloud_post(path: str, payload: dict, timeout: int = 30) -> dict:
    req = urllib.request.Request(
        CFG["cloud_url"].rstrip("/") + path, data=json.dumps(payload, separators=(",", ":")).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {CFG['cloud_token']}",
                 "User-Agent": "solar-battery-controller"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def _cloud_error(what: str, err: Exception) -> None:
    if time.time() - CLOUD["err_t"] > 3600:  # at most hourly, so an outage does not flood the log
        CLOUD["err_t"] = time.time()
        log(f"cloud {what} failed: {type(err).__name__}: {err}")


def _cloud_notify(title: str, msg: str) -> None:
    try:
        _cloud_post("/api/notify", {"title": title, "body": msg})
    except Exception as err:  # noqa: BLE001 - phone push must never stop battery control
        _cloud_error("notification", err)


def cloud_sync(state: dict) -> None:
    """Send new readings, recent events and the status to the cloud in the background (at most one request running).

    Readings since the last confirmed sync are sent in batches of 2000, so after an outage (or on first use) the
    saved days catch up over a few minutes.
    """
    if not CFG.get("cloud_url") or not CFG.get("cloud_token") or DRY_RUN or CLOUD["busy"]:
        return
    if state.get("cloud_target") != CFG["cloud_url"]:  # a new cloud (e.g. local test -> deployed) starts from scratch
        state["cloud_target"] = CFG["cloud_url"]
        for k in ("cloud_synced", "cloud_events"):
            state.pop(k, None)
        CLOUD.update(synced=0, log_pos=0, pending=[], after=None)
    synced = CLOUD["synced"] or state.get("cloud_synced", 0)
    rows = [r for r in SAMPLES if r[0] > synced]
    if not SAMPLES or synced < SAMPLES[0][0] - 120:  # earlier days are in the saved files
        older: list = []
        for f in sorted(DATA_DIR.glob("samples-*.json")):
            try:
                older += [r for r in json.loads(f.read_text()) if r[0] > synced]
            except Exception:  # noqa: BLE001 - partly written file
                pass
        rows = sorted({r[0]: r for r in older + rows}.values())
    batch = rows[:2000]
    _new_log_events(state)
    events = CLOUD["pending"][:200]
    payload = {"status": dict(STATUS), "samples": batch, "events": events, "days": _summary_days(events)}
    CLOUD["busy"] = True

    def run() -> None:
        try:
            resp = _cloud_post("/api/ingest", payload)
            CLOUD["controls"] = resp.get("controls")
            if "car" in resp:
                CLOUD["car"] = resp.get("car")
            if batch:
                CLOUD["synced"] = batch[-1][0]
            if events:
                del CLOUD["pending"][:len(events)]
                CLOUD["after"] = events[-1][:19]
        except Exception as err:  # noqa: BLE001
            _cloud_error("sync", err)
        finally:
            CLOUD["busy"] = False

    threading.Thread(target=run, daemon=True).start()
    if CLOUD["synced"]:
        state["cloud_synced"] = CLOUD["synced"]
    if CLOUD["after"] and not CLOUD["pending"]:
        state["cloud_events"] = CLOUD["after"]


def pair_link() -> None:
    if not CFG.get("cloud_url") or not CFG.get("cloud_app_token"):
        sys.exit("Set up the cloud first: node cloud/scripts/setup.mjs --deploy")
    link = f"{CFG['cloud_url'].rstrip('/')}/#pair={CFG['cloud_app_token']}"
    subprocess.run(["pbcopy"], input=link.encode(), check=True)
    print("Pairing link copied to the clipboard. Paste it into Safari on the phone (Universal Clipboard) or send it to "
          "yourself, open it, then Share > Add to Home Screen. If the installed app asks to connect, paste the link there.")


_last_ping = 0.0


# ---------------------------------------------------------------- plan controls from the phone app

def _hhmm(minute: int) -> str:
    return dt.time(minute // 60, minute % 60).strftime("%-I:%M%p").lower()


def valid_controls(raw, now: dt.datetime) -> dict:
    """Today's controls, bounded here again: the cloud and the app are not trusted to keep within limits."""
    if not isinstance(raw, dict) or raw.get("day") != now.date().isoformat():
        return {}
    c: dict = {"rev": raw.get("rev")}
    if raw.get("skip_buy") is True:
        c["skip_buy"] = True
    t = raw.get("target")
    if isinstance(t, int) and not isinstance(t, bool) and CFG["floor_pct"] + 5 <= t <= 90:
        c["target"] = t
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(raw.get("hold_until") or ""))
    if m:
        c["hold_until"] = int(m[1]) * 60 + int(m[2])
        c["held"] = minutes(now) < c["hold_until"]
    return c


def describe_controls(c: dict) -> str:
    parts = []
    if c.get("skip_buy"):
        parts.append("no grid buying")
    if c.get("target"):
        parts.append(f"{c['target']}% at 9pm")
    if c.get("held"):
        parts.append(f"hands off until {_hhmm(c['hold_until'])}")
    return ", ".join(parts) or "automatic"


def controls_today(state: dict, now: dt.datetime) -> tuple[dict, bool]:
    """Pick up controls from the last cloud sync; return today's controls and whether the plan should run again now."""
    changed = False
    if "controls" in CLOUD:
        new = CLOUD.pop("controls") if CFG.get("app_controls", True) else None
        if (new or {}).get("rev") != (state.get("controls") or {}).get("rev"):
            state["controls"] = new
            c = valid_controls(new, now)
            if new and not c:
                log(f"ignored phone app controls for {new.get('day')!r} (not today)")
            elif new:
                notify(f"Plan changed from the phone app for today: {describe_controls(c)}.")
                changed = True
    c = valid_controls(state.get("controls"), now)
    held = bool(c.get("held"))
    if state.get("held") and not held:  # hands-off time is over: plan again straight away
        log("hands-off time from the phone app is over; back to the plan")
        changed = True
    state["held"] = held
    state["ctl_now"] = {k: v for k, v in c.items() if k != "hold_until"} | (
        {"hold_until": f"{c['hold_until'] // 60:02d}:{c['hold_until'] % 60:02d}"} if "hold_until" in c else {})
    return c, changed


def healthcheck(ok: bool, force: bool = False) -> None:
    """Ping the dead-man check: success while the inverter is reachable, /fail when it is not."""
    global _last_ping
    url = CFG.get("healthcheck_url")
    if not url or DRY_RUN:
        return
    if ok and not force and time.time() - _last_ping < CFG["healthcheck_every_s"]:
        return
    try:
        urllib.request.urlopen(url.rstrip("/") + ("" if ok else "/fail"), timeout=10).read()
        if ok:
            _last_ping = time.time()
    except Exception as err:  # noqa: BLE001
        log(f"healthcheck ping failed: {err}")


# ---------------------------------------------------------------- read-only status page

STATUS: dict = {"started": dt.datetime.now().isoformat(timespec="seconds")}
SAMPLES: list = []  # today's one-minute samples: [epoch, soc, pv, batt, grid, load, car]


def samples_path(day: str) -> Path:
    return DATA_DIR / f"samples-{day}.json"


def night_use_kwh(day: dt.date, nights: int = 3) -> list[float]:
    """Battery energy the house needed on recent nights: house load not covered by solar, 9pm to 8am.

    Each sample counts at most 3.5 kW so a car charging overnight does not set the reserve. Nights with
    less than 80% of their samples are skipped.
    """
    out = []
    for i in range(1, nights + 1):
        d1 = day - dt.timedelta(days=i)
        t1 = dt.datetime.combine(d1, dt.time(21)).timestamp()
        t2 = t1 + 11 * 3600
        rows = []
        for dd in (d1, d1 + dt.timedelta(days=1)):
            try:
                rows += [r for r in json.loads(samples_path(dd.isoformat()).read_text()) if t1 <= r[0] < t2]
            except Exception:  # noqa: BLE001 - missing or partly written file
                pass
        if len(rows) < 0.8 * 11 * 60:
            continue
        rows.sort()
        kwh = 0.0
        for a, b in zip(rows, rows[1:]):
            h = min(b[0] - a[0], 300) / 3600
            kwh += min(max(a[5] - a[2], 0), 3500) * h / 1000
        out.append(kwh)
    return out


def night_target(state: dict, day: dt.date) -> int:
    """% to leave at 9pm: enough for the largest of the last 3 nights (plus a margin) above the floor.

    Calculated once a day so the 5-9pm export aims at one target.
    """
    cached = state.get("night_target", {})
    if cached.get("day") == day.isoformat():
        return cached["pct"]
    nights = night_use_kwh(day)
    pct = CFG["target_9pm"]
    if nights:
        need = max(nights) * CFG["night_margin"] / CFG["battery_kwh"] * 100
        pct = int(min(max(CFG["target_9pm"], math.ceil(CFG["floor_pct"] + need)), CFG["night_target_max"]))
        log(f"night reserve: recent nights used {', '.join(f'{n:.1f}' for n in nights)} kWh; "
            f"keeping {pct}% at 9pm (floor {CFG['floor_pct']}%)")
    state["night_target"] = {"day": day.isoformat(), "pct": pct}
    return pct


def load_samples() -> None:
    try:
        SAMPLES[:] = json.loads(samples_path(dt.date.today().isoformat()).read_text())
    except Exception:  # noqa: BLE001
        SAMPLES.clear()


def record_sample(d: dict, now: dt.datetime) -> None:
    if SAMPLES and dt.date.fromtimestamp(SAMPLES[-1][0]) != now.date():
        SAMPLES.clear()
        for old in DATA_DIR.glob("samples-*.json"):
            if old.stem < f"samples-{(now.date() - dt.timedelta(days=7)).isoformat()}":
                old.unlink(missing_ok=True)
    SAMPLES.append([int(now.timestamp()), d["soc"], round(d["pv"]), round(d["batt"]), round(d["grid"]), round(d["load"]),
                    round(CAR["w"])])
    if not DRY_RUN and (now.minute % 5 == 0 or len(SAMPLES) == 1):
        tmp = samples_path(now.date().isoformat()).with_suffix(".tmp")
        tmp.write_text(json.dumps(SAMPLES, separators=(",", ":")))
        tmp.replace(samples_path(now.date().isoformat()))


def start_status_server() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    page = HERE / "status.html"

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/status":
                self._send(200, json.dumps({**STATUS, "events": list(EVENTS)}).encode(), "application/json")
            elif path == "/api/samples":
                self._send(200, json.dumps(SAMPLES, separators=(",", ":")).encode(), "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, *args) -> None:  # keep the controller log clean
            pass

    try:
        srv = ThreadingHTTPServer((CFG["status_bind"], int(CFG["status_port"])), Handler)
    except OSError as err:
        log(f"status page not started: {err}")
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"status page on http://{CFG['status_bind']}:{CFG['status_port']}/")


def update_status(d: dict, state: dict, now: dt.datetime) -> None:
    tot, r = state.get("totals", {}), CFG["rates"]
    buy = sum(tot.get(k, 0) * r[k] for k in ("shoulder", "peak", "offpeak")) / 100
    sell = sum(tot.get(k, 0) * r[k] for k in ("fit_evening", "fit_other")) / 100
    nt = state.get("night_target", {})
    STATUS.pop("error", None)
    STATUS.update({
        "time": now.isoformat(timespec="seconds"),
        "soc": d["soc"], "pv": d["pv"], "batt": d["batt"], "grid": d["grid"], "load": d["load"],
        "mode": MODE_NAME.get(d["mode"], str(d["mode"])), "pin": d["pin"], "pout": d["pout"],
        "target": nt["pct"] if nt.get("day") == now.date().isoformat() else CFG["target_9pm"],
        "battery_kwh": CFG["battery_kwh"],
        "plan_kwh": state.get("plan_kwh", 0), "import_period": import_period(now), "export_period": export_period(now),
        "totals": {k: round(v, 2) for k, v in tot.items() if isinstance(v, float)}, "partial": bool(tot.get("partial")),
        "money": {"buy": round(buy, 2), "sell": round(sell, 2), "supply": round(r["supply"] / 100, 2),
                  "net": round(buy - sell + r["supply"] / 100, 2)},
        "car": state.get("car_advice_now"), "dry_run": DRY_RUN, "controls": state.get("ctl_now") or {},
        "car_home": car_home(state, now)[0], "car_home_auto": car_home(state, now)[1],
    })
    if (state.get("ctl_now") or {}).get("target"):
        STATUS["target"] = state["ctl_now"]["target"]


# ---------------------------------------------------------------- dongle

PROTO = {"pref": 0, "alt_t": 0.0}  # which dongle protocol answered last; the other is tried at most every 10 minutes
CACHE: dict = {}  # slow-changing dongle reads: {"info": (epoch, data), "sched": (epoch, data)}
MODE = {"expected": None, "watch": False}  # mode the controller last set; read it every minute in the control windows


def _request(path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    bases = ((f"https://{CFG['dongle']}", SSL_CTX), (f"http://{CFG['dongle']}:8484", None))
    last = None
    for i in (PROTO["pref"], 1 - PROTO["pref"]):
        if i != PROTO["pref"]:
            if time.time() - PROTO["alt_t"] < 600:
                break
            PROTO["alt_t"] = time.time()
        base, ctx = bases[i]
        try:
            req = urllib.request.Request(f"{base}/{path}", data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
                text = r.read().decode(errors="replace").strip()
            PROTO["pref"] = i
            return json.loads(text) if text.startswith("{") else {"raw": text}
        except Exception as err:  # noqa: BLE001
            last = err
    raise RuntimeError(f"dongle {path.split('?')[0]}: {last}")


def _cached(key: str, path: str, max_age: float) -> dict:
    t, val = CACHE.get(key, (0.0, None))
    if val is None or time.time() - t >= max_age:
        val = _request(path)
        CACHE[key] = (time.time(), val)
    return val


def read() -> dict:
    """One reading. Live values every call (3 requests); mode and schedule only every few minutes, to spare the dongle."""
    sn = CFG["battery_sn"]
    bat = _request(f"getdevdata.cgi?device=4&sn={sn}")
    invs = _request("getdev.cgi?device=2").get("inv") or []
    if not invs:  # the dongle briefly returns an empty list (seen just after midnight)
        raise RuntimeError("dongle returned no inverter data")
    inv = invs[0]
    meter = _request("getting.cgi", {"cmd": "get_meter_data_req"})["payload"]
    info = _cached("info", "getdev.cgi?device=4", 55 if MODE["watch"] else CFG["mode_read_s"])
    sched = _cached("sched", "getdefine.cgi", CFG["schedule_read_s"])
    pac = float(inv.get("pac", 0))
    grid = float(meter["power"])  # + import, - export
    return {
        "soc": float(bat["soc"]),
        "batt": float(bat["pb"]),  # + discharging, - charging
        "pv": float(bat["ppv"]),
        "grid": grid,
        "load": max(pac + grid, 0.0),
        "i_total": float(meter["i_total"]),
        "o_total": float(meter["o_total"]),
        "mode": int(info["mod_r"]),
        "info": info,
        "pin": int(sched["Pin"]),
        "pout": int(sched["Pout"]),
        "sched": sched,
    }


LAST_WRITE_ALERT = 0.0


def write_verified(what: str, write, check, tries: int = 3) -> None:
    """Write a setting, read it back, and retry: the dongle can answer OK without applying it."""
    for attempt in range(1, tries + 1):
        resp = write()
        for _ in range(3):
            time.sleep(3)
            try:
                if check():
                    return
            except Exception:  # noqa: BLE001 - a failed read-back counts as not applied
                pass
        log(f"{what} write not applied (attempt {attempt}, dongle replied {str(resp)[:80]})")
    global LAST_WRITE_ALERT
    if time.time() - LAST_WRITE_ALERT > 1800:
        LAST_WRITE_ALERT = time.time()
        notify(f"The inverter did not accept a {what} change after {tries} tries. Check the controller log.")
    raise RuntimeError(f"{what} write not applied")


def set_mode(d: dict, mode: int, why: str) -> None:
    if not DRY_RUN:
        MODE["expected"] = mode
    if d["mode"] == mode:
        return
    log(f"SET mode {MODE_NAME.get(d['mode'], d['mode'])} -> {MODE_NAME[mode]} ({why})")
    if DRY_RUN:
        return
    info = d["info"]
    body = {"value": {"type": info["type"], "mod_r": mode, "sn": CFG["battery_sn"],
                      "discharge_max": info["discharge_max"], "charge_max": info["charge_max"],
                      "muf": info["muf"], "mod": info["mod"], "num": info["num"]},
            "device": 4, "action": "setbattery"}
    write_verified("mode", lambda: _request("setting.cgi", body),
                   lambda: int(_request("getdev.cgi?device=4")["mod_r"]) == mode)
    d["mode"] = mode
    CACHE["info"] = (time.time(), {**info, "mod_r": mode})


def set_powers(d: dict, pin: int | None = None, pout: int | None = None, why: str = "") -> None:
    pin = d["pin"] if pin is None else int(pin)
    pout = d["pout"] if pout is None else int(pout)
    slots_ok = all(d["sched"].get(day) == SLOTS for day in DAYS)
    if pin == d["pin"] and pout == d["pout"] and slots_ok:
        return
    log(f"SET Pin {d['pin']} -> {pin} W, Pout {d['pout']} -> {pout} W{'' if slots_ok else ', schedule restored'} ({why})")
    if DRY_RUN:
        return
    value = {"Pin": pin, "Pout": pout, **{day: SLOTS for day in DAYS}}

    def applied() -> bool:
        cur = _request("getdefine.cgi")
        return int(cur["Pin"]) == pin and int(cur["Pout"]) == pout

    write_verified("Pin/Pout", lambda: _request("setting.cgi", {"value": value, "device": 4, "action": "setdefine"}), applied)
    d["pin"], d["pout"] = pin, pout
    d["sched"] = {**d["sched"], **value}
    CACHE["sched"] = (time.time(), d["sched"])


def failsafe(d: dict, why: str) -> None:
    set_mode(d, CUSTOM, why)
    set_powers(d, CFG["failsafe_pin_w"], CFG["failsafe_pout_w"], why)


# ---------------------------------------------------------------- state

def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:  # noqa: BLE001
        return {}


def save_state(s: dict) -> None:
    if DRY_RUN:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    tmp.replace(STATE_PATH)


# ---------------------------------------------------------------- solar model

def sun_times(day: dt.date) -> tuple[float, float]:
    """Sunrise and sunset as local timestamps (NOAA approximation)."""
    lat, lon = math.radians(CFG["latitude"]), CFG["longitude"]
    n = day.timetuple().tm_yday
    g = 2 * math.pi / 365 * (n - 1)
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g) - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    ha = math.degrees(math.acos(math.cos(math.radians(90.833)) / (math.cos(lat) * math.cos(decl)) - math.tan(lat) * math.tan(decl)))
    midnight_utc = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp()
    rise = midnight_utc + (720 - 4 * (lon + ha) - eqt) * 60
    sset = midnight_utc + (720 - 4 * (lon - ha) - eqt) * 60
    return rise, sset


def today_ts(hh: int, mm: int = 0, day: dt.date | None = None) -> float:
    return dt.datetime.combine(day or dt.date.today(), dt.time(hh, mm)).timestamp()


# Hourly sunshine forecast: {"t": [epoch...], "ghi": [W/m2...], "fetched": epoch}. Each value is the mean of the
# hour ending at t (Open-Meteo convention), so it is placed at t - 30 min.
FORECAST: dict = {}
PV_K = {"k": None}  # learned PV kW per 1000 W/m2


def fetch_forecast() -> None:
    lat, lon = round(CFG["latitude"], 2), round(CFG["longitude"], 2)
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
           "&hourly=shortwave_radiation,temperature_2m,cloud_cover"
           "&forecast_days=2&timeformat=unixtime&timezone=auto" % (lat, lon))
    req = urllib.request.Request(url, headers={"User-Agent": "solar-battery-controller"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    hourly = data["hourly"]
    FORECAST.update(t=[x - 1800 for x in hourly["time"]], ghi=[float(v or 0) for v in hourly["shortwave_radiation"]],
                    cloud=[float(v) if v is not None else 0.0 for v in hourly.get("cloud_cover") or []],
                    temp_t=list(hourly["time"]), temp=[v for v in hourly["temperature_2m"]], fetched=time.time())


def afternoon_temp(day: dt.date) -> float | None:
    """Hottest forecast temperature between 2pm and 5pm, or None without a forecast."""
    if not FORECAST.get("temp") or time.time() - FORECAST.get("fetched", 0) > 4 * 3600:
        return None
    t2, t5 = today_ts(14, day=day), today_ts(17, day=day)
    temps = [v for t, v in zip(FORECAST["temp_t"], FORECAST["temp"]) if t2 <= t <= t5 and v is not None]
    return max(temps) if temps else None


AC = {"w_per_c": None}  # air-con W per degree above hot_from_c, fitted from recent hot afternoons


def ac_w_per_c() -> float:
    return AC["w_per_c"] or CFG["hot_w_per_c"]


def hot_extra_w(day: dt.date) -> float:
    """Air conditioning load to expect 2-5pm from the forecast high alone."""
    temp = afternoon_temp(day)
    return 0.0 if temp is None else min(max(temp - CFG["hot_from_c"], 0) * ac_w_per_c(), CFG["hot_max_w"])


def learn_aircon(state: dict, day: dt.date, base_w: float) -> None:
    """At 5pm: compare today's 2-5pm house load (without the car) with the forecast high, and refit W per degree.

    The fit goes through zero at hot_from_c and uses the last 21 days; it needs 3 days at least 2 degrees above
    hot_from_c and is kept between 150 and 600 W per degree.
    """
    temp = afternoon_temp(day)
    t2, t5 = today_ts(14, day=day), today_ts(17, day=day)
    rows = [r for r in SAMPLES if t2 <= r[0] < t5]
    if temp is None or len(rows) < 120:
        return
    house = sorted(r[5] - (r[6] if len(r) > 6 else 0) for r in rows)
    # Normal load: the running base can already include air-con by 5pm, so take the 9-11am load if lower.
    t9, t11 = today_ts(9, day=day), today_ts(11, day=day)
    morning = sorted(r[5] for r in SAMPLES if t9 <= r[0] < t11 and r[5] < 2500)
    normal = min(base_w, morning[len(morning) // 2]) if len(morning) >= 60 else base_w
    extra = max(house[len(house) // 2] - normal, 0)
    days = [x for x in state.get("ac_days", []) if x[0] != day.isoformat()][-20:]
    days.append([day.isoformat(), round(temp, 1), round(extra)])
    state["ac_days"] = days
    hot = [(t - CFG["hot_from_c"], e) for _, t, e in days if t - CFG["hot_from_c"] >= 2]
    if len(hot) >= 3:
        AC["w_per_c"] = round(min(max(sum(x * e for x, e in hot) / sum(x * x for x, _ in hot), 150), 600))
    state["ac_w_per_c"] = AC["w_per_c"]
    log(f"air-con: 2-5pm house load {extra:.0f} W above normal at a forecast high of {temp:.0f}C; "
        f"now expecting {ac_w_per_c():.0f} W per degree above {CFG['hot_from_c']}C ({len(hot)} hot days)")


def aircon_share(base_w: float, extra: float) -> float:
    """Share of the hot-day allowance to keep, judged from the last hour of real house load (11am-5pm).

    A house that is still near its normal load on a hot day is unlikely to suddenly use the full allowance,
    so keep at least half of it. Each sample counts at most the allowance, so a charging car does not inflate it.
    """
    now = time.time()
    if extra <= 0 or not 11 <= dt.datetime.fromtimestamp(now).hour < 17:
        return 1.0
    rows = [r for r in SAMPLES if now - 3600 <= r[0] <= now]
    if len(rows) < 30:
        return 1.0
    seen = sum(min(max(r[5] - (r[6] if len(r) > 6 else 0) - base_w, 0), extra) for r in rows) / len(rows)
    return min(max(seen / extra, 0.5), 1.0)


# ---------------------------------------------------------------- car detection

CAR = {"w": 0.0, "src": "readings"}  # the car's charge power now, and where it came from
_wc_err_t = 0.0


def wall_connector_w() -> float | None:
    """Car charge power from a Tesla Wall Connector Gen 3 (local API, no login), or None if not set or unreachable."""
    global _wc_err_t
    host = CFG.get("wall_connector")
    if not host:
        return None
    try:
        with urllib.request.urlopen(f"http://{host}/api/1/vitals", timeout=5) as r:
            v = json.loads(r.read().decode())
        if not v.get("contactor_closed"):
            return 0.0
        return float(v.get("vehicle_current_a") or 0) * float(v.get("grid_v") or VOLTS)
    except Exception as err:  # noqa: BLE001 - fall back to the readings
        if time.time() - _wc_err_t > 3600:
            _wc_err_t = time.time()
            log(f"wall connector unavailable, estimating the car from the readings: {type(err).__name__}: {err}")
        return None


def car_from_load(s: dict, load: float, base_w: float) -> float:
    """Spot the car from one-minute house load.

    A charger switches on in one jump of at least 2.5 kW and then holds a flat level (within 300 W for 4 minutes);
    air conditioning ramps and wanders. Once on, a flat step of 1 kW or more for 3 minutes is a current change, and
    losing most of the step means it stopped. After a restart mid-charge, 5 kW above normal for 10 minutes counts too.
    """
    h = s.setdefault("hist", [])
    if s.get("on"):
        lvl, w = s["level"], s["w"]
        if load - lvl < -0.8 * w:
            s.update(on=False, w=0.0, chg=None)
        elif abs(load - lvl) >= 1000:
            c = s["chg"] = (s.get("chg") or []) + [load]
            v = c[-3:]
            if len(v) == 3 and max(v) - min(v) < 300 and all(abs(x - lvl) >= 1000 for x in v):
                new = sorted(v)[1]
                s.update(w=w + new - lvl, level=new, chg=None)
                if s["w"] < 1100:
                    s.update(on=False, w=0.0)
        else:
            s["chg"] = None
            s["level"] = 0.8 * lvl + 0.2 * load
    elif s.get("pend"):
        p = s["pend"]
        p["vals"].append(load)
        v = p["vals"][1:][-4:]  # the first minute may catch the ramp
        if load < p["pre"] + 1100 or len(p["vals"]) > 15:
            s["pend"] = None
        elif len(v) == 4 and max(v) - min(v) < max(300, 0.08 * p["step"]):
            lvl = sorted(v)[2]
            s.update(on=True, w=lvl - p["pre"], level=lvl, pend=None, chg=None)
    elif len(h) >= 3 and load - sorted(h[-3:])[1] >= 2500:
        pre = sorted(h[-3:])[1]
        s["pend"] = {"pre": pre, "step": load - pre, "vals": [load]}
    elif len(h) >= 10 and min(h[-10:] + [load]) - base_w >= 5000:
        lvl = sorted(h[-10:] + [load])[5]
        s.update(on=True, w=lvl - base_w, level=lvl)
    h.append(round(load))
    del h[:-15]
    return s["w"] if s.get("on") else 0.0


def car_setting_sync(state: dict) -> None:
    """Pick up the "Tesla at home" setting from the last cloud sync (it stays until changed in the app)."""
    if "car" not in CLOUD:
        return
    raw = CLOUD.pop("car") or {}
    home = raw.get("home") if raw.get("home") in (True, False) else None
    old = (state.get("car_setting") or {}).get("home")
    state["car_setting"] = {"home": home, "rev": raw.get("rev")}
    if home != old:
        log("Tesla setting from the phone app: " + {True: "at home", False: "away", None: "automatic (weekly pattern)"}[home])


def car_home(state: dict, now: dt.datetime) -> tuple[bool, bool]:
    """Is the Tesla at home? Returns (home, automatic). Set in the phone app; automatic is the weekly pattern:
    home Thursday to Sunday, away 8am-5pm Monday to Wednesday."""
    home = (state.get("car_setting") or {}).get("home")
    if home in (True, False):
        return home, False
    return now.weekday() in (3, 4, 5, 6) or not (8 * 60 <= minutes(now) < 17 * 60), True


def update_car(state: dict, d: dict, base_w: float) -> None:
    det = state.setdefault("car_det", {})
    guess = car_from_load(det, d["load"], base_w)  # keep the detector warm even when the Wall Connector answers
    if not car_home(state, dt.datetime.now())[0]:
        guess = 0.0  # the car is away, so a big load is something else (air conditioning, oven)
    wc = wall_connector_w()
    was = CAR["w"]
    CAR.update(w=guess if wc is None else wc, src="readings" if wc is None else "wall connector")
    if (was >= 1000) != (CAR["w"] >= 1000):
        log(f"car {'charging at about ' + format(CAR['w'] / 1000, '.1f') + ' kW' if CAR['w'] >= 1000 else 'stopped'} "
            f"(from the {CAR['src']})")


def afternoon_load_w(base_w: float, day: dt.date) -> float:
    """House load to expect 2-5pm: normal load plus air conditioning on a hot afternoon."""
    extra = hot_extra_w(day)
    return base_w * 1.2 + extra * aircon_share(base_w, extra)


def forecast_ok(t: float) -> bool:
    return bool(FORECAST) and time.time() - FORECAST["fetched"] < 4 * 3600 and FORECAST["t"][0] <= t <= FORECAST["t"][-1]


def ghi_at(t: float) -> float:
    ts, gs = FORECAST["t"], FORECAST["ghi"]
    for i in range(1, len(ts)):
        if ts[i] >= t:
            f = (t - ts[i - 1]) / (ts[i] - ts[i - 1])
            return gs[i - 1] + f * (gs[i] - gs[i - 1])
    return 0.0


def overcast(t: float) -> bool:
    """The forecast hour around t has at least cloud_cap_pct cloud cover. The weather models often give fair-weather
    sunshine under thick cloud, so until today's own readings show how far off they are, only a share counts."""
    ts, cloud = FORECAST["t"], FORECAST.get("cloud") or []
    if len(cloud) != len(ts):
        return False
    i = min(range(len(ts)), key=lambda k: abs(ts[k] - t))
    return cloud[i] >= CFG["cloud_cap_pct"]


def pv_k() -> float:
    return PV_K["k"] or CFG["pv_kw_per_sun"]


def pv_k_from_days(state: dict) -> float | None:
    """PV factor from daily medians: days whose factor is under 60% of the best recent day are ones where the
    forecast missed the clouds, not weak panels, so they are left out; the median of the rest is used."""
    vals = [k for _, k in state.get("pv_k_days", [])[-7:]]
    today = state.get("pv_k_today", {})
    if today.get("day") == dt.date.today().isoformat() and len(today.get("ks", [])) >= 60:
        ks = sorted(today["ks"])
        vals.append(ks[len(ks) // 2])
    if not vals:
        return None
    good = sorted(v for v in vals if v >= 0.6 * max(vals))
    return min(max(good[len(good) // 2], 3.0), 18.0)


def learn_pv_k(state: dict, d: dict) -> None:
    """Ratio of real PV to forecast sunshine around midday, kept as one median per day (skipped when the battery is
    full and PV may be capped)."""
    today = state.setdefault("pv_k_today", {"day": "", "ks": []})
    day = dt.date.today().isoformat()
    if today.get("day") != day:
        if len(today.get("ks", [])) >= 60:
            ks = sorted(today["ks"])
            days = state.setdefault("pv_k_days", [])
            days.append([today["day"], ks[len(ks) // 2]])
            del days[:-10]
        today.update(day=day, ks=[])
        PV_K["k"] = pv_k_from_days(state)
    t = time.time()
    if not forecast_ok(t) or d["soc"] >= 98:
        return
    g = ghi_at(t)
    if g < 400 or d["pv"] < 500:
        return
    today["ks"].append(round(d["pv"] / g, 2))
    if len(today["ks"]) % 15 == 0:
        PV_K["k"] = pv_k_from_days(state)


# Today's forecast accuracy: real PV energy vs forecast PV energy since 9am (one-minute samples).
FC_ACC: dict = {"day": "", "pv": 0.0, "fc": 0.0, "n": 0}


def track_forecast(state: dict, d: dict, now: dt.datetime) -> None:
    acc = state.setdefault("fc_acc", {"day": "", "pv": 0.0, "fc": 0.0, "n": 0})
    if acc["day"] != now.date().isoformat():
        acc.update(day=now.date().isoformat(), pv=0.0, fc=0.0, n=0, last=0)
        if forecast_ok(time.time()):  # after a restart, catch up from today's saved samples
            for e, soc, pv, *_ in SAMPLES:
                fc = pv_k() * ghi_at(e)
                if dt.datetime.fromtimestamp(e).date() == now.date() and dt.datetime.fromtimestamp(e).hour >= 9 \
                        and soc < 98 and fc > 500:
                    acc["pv"] += pv
                    acc["fc"] += fc
                    acc["n"] += 1
                    acc["last"] = e
    t = time.time()
    if t - acc.get("last", 0) < 50:
        return
    if now.hour >= 9 and forecast_ok(t) and d["soc"] < 98:  # a full battery may cap PV
        fc = pv_k() * ghi_at(t)
        if fc > 500:
            acc["pv"] += d["pv"]
            acc["fc"] += fc
            acc["n"] += 1
            acc["last"] = t
    FC_ACC.update(acc)


def forecast_error_pct() -> float | None:
    if FC_ACC["n"] < 60 or FC_ACC["day"] != dt.date.today().isoformat() or not FC_ACC["fc"]:
        return None
    return (FC_ACC["pv"] / FC_ACC["fc"] - 1) * 100


def solar_trust() -> float:
    """Share of expected spare solar to count on: higher once the forecast has proven itself today."""
    err = forecast_error_pct()
    if CFG.get("forecast") and err is not None and abs(err) <= CFG["forecast_good_pct"]:
        return CFG["solar_trust_good"]
    if forecast_failing():
        return CFG["solar_trust_bad"]
    return CFG["solar_trust"]


def forecast_failing() -> bool:
    """Today's real solar has fallen well short of the forecast (for at least an hour of readings)."""
    err = forecast_error_pct()
    return bool(CFG.get("forecast")) and err is not None and err <= -CFG["forecast_bad_pct"]


def day_bias() -> float | None:
    """Today's real PV / forecast PV so far, or None before there is an hour of readings."""
    err = forecast_error_pct()
    return None if err is None else min(max(1 + err / 100, CFG["bias_min"]), 1.5)


def solar_model(pv_avg: float, t: float | None = None) -> dict:
    """Expected solar from now on.

    With the forecast: forecast sunshine x learned PV factor, scaled by how today has gone so far (real vs forecast,
    fading back over about bias_fade_h hours), and nudged toward what the panels make right now (fading over about
    1.5 hours, because clouds come and go). Before there is an hour of readings today, hours forecast as overcast
    count only cloud_cap_factor of their sunshine. Without the forecast: clear-sky sine shape scaled to the last
    20 minutes.
    """
    t = time.time() if t is None else t
    if CFG.get("forecast") and forecast_ok(t):
        fc_now = pv_k() * ghi_at(t)
        bias = day_bias()
        ratio = min(max(pv_avg / fc_now, CFG["bias_min"]), 1.5) if fc_now > 300 else (bias or 1.0)
        return {"fc": True, "t0": t, "ratio": ratio, "bias": bias or 1.0, "cap": bias is None,
                "sset": sun_times(dt.date.fromtimestamp(t))[1]}
    rise, sset = sun_times(dt.date.fromtimestamp(t))
    rise, sset = rise + 900, sset - 900
    span = sset - rise
    ph_now = math.pi * (min(max(t, rise), sset) - rise) / span
    peak_kw = min(pv_avg / 1000 / max(math.sin(ph_now), 0.25), CFG["clear_sky_peak_kw"])
    return {"rise": rise, "sset": sset, "span": span, "peak_kw": peak_kw}


def solar_kwh(model: dict, t1: float, t2: float) -> float:
    """Expected solar energy between two timestamps."""
    if model.get("fc"):
        total, step_s = 0.0, 300
        t = t1
        while t < t2:
            dt_s = min(step_s, t2 - t)
            mid = t + dt_s / 2
            age = max(mid - model["t0"], 0)
            bias = model.get("bias", 1.0)
            day = 1 + (bias - 1) * math.exp(-age / (CFG["bias_fade_h"] * 3600))
            nudge = day * (1 + (model["ratio"] / bias - 1) * math.exp(-age / 5400))
            if model.get("cap", True) and overcast(mid):
                nudge = min(nudge, CFG["cloud_cap_factor"])
            kw = min(pv_k() * ghi_at(mid) / 1000 * nudge, CFG["clear_sky_peak_kw"] * 1.1)
            total += kw * dt_s / 3600
            t += dt_s
        return total
    rise, sset, span = model["rise"], model["sset"], model["span"]
    t1, t2 = min(max(t1, rise), sset), min(max(t2, rise), sset)
    if t2 <= t1:
        return 0.0
    ph1, ph2 = math.pi * (t1 - rise) / span, math.pi * (t2 - rise) / span
    return model["peak_kw"] * span / 3600 / math.pi * (math.cos(ph1) - math.cos(ph2))


def need_kwh(soc: float) -> float:
    return max(100 - soc, 0) * CFG["battery_kwh"] / 100 * 1.05


def midday_plan(d: dict, pv_avg: float, load_avg: float, start: bool, mode_now: int, base_w: float = 800.0) -> dict:
    """Grid top-up needed before 2pm so the battery is full by 5pm.

    Before 2pm the real load is assumed to continue (a charging car takes solar the battery would get).
    After 2pm only the normal house load is assumed, because the Tesla advice says to stop or to use surplus only.
    """
    now = time.time()
    day = dt.date.fromtimestamp(now)
    model = solar_model(pv_avg, now)
    t2, t5 = today_ts(14, day=day), min(today_ts(17, day=day), model["sset"])
    h_before = max((t2 - now) / 3600, 0)
    h_after = max((t5 - max(now, t2)) / 3600, 0)
    solar_before = solar_kwh(model, now, t2)
    solar_after = solar_kwh(model, max(now, t2), t5)
    spare_kwh = max(solar_before - load_avg / 1000 * h_before, 0) + max(solar_after - afternoon_load_w(base_w, day) / 1000 * h_after, 0)
    need = need_kwh(d["soc"])
    grid_kwh = max(need - solar_trust() * spare_kwh, 0)
    hours_to_2 = max(h_before, 0.25)
    spare_w = max(pv_avg - load_avg, 0)
    ceiling = min(max(CFG["pin_ceiling_w"], spare_w + 300), CFG["batt_max_charge_w"])
    pin = min(ceiling, max(spare_w + grid_kwh * 1000 / hours_to_2, 500), CFG["grid_limit_w"] - d["load"] + d["pv"])
    pin = int(max(pin, 0) // 100 * 100)
    # Buy as late as possible: morning cloud makes the solar estimate low, and it is much better by early afternoon.
    # Grid can add at most (battery max - spare solar) per hour, so only buy what would no longer fit later.
    # Only grid import counts against the limit: load that solar covers does not use it.
    rate_w = max(min(CFG["batt_max_charge_w"] - spare_w, CFG["grid_limit_w"] - max(d["load"] - d["pv"], 0)), 1000)
    later_kwh = max(h_before - 0.25 - CFG["defer_margin_h"], 0) * rate_w / 1000
    if forecast_failing():  # the solar estimate is not holding up today: buy as soon as the gap is clear
        later_kwh = 0.0
    buy_now_kwh = max(grid_kwh - later_kwh, 0)
    if buy_now_kwh > 0:  # buy at the full rate until the next check
        pin = int(min(spare_w + rate_w, CFG["batt_max_charge_w"], CFG["grid_limit_w"] - d["load"] + d["pv"]) // 100 * 100)
    # Start buying at 1 kWh, but once buying (Custom mode) keep going down to 0.5 kWh, so the mode does not flip every check.
    start_kwh = 0.5 if mode_now == CUSTOM else 1.0
    use_grid = grid_kwh >= 0.5 and (buy_now_kwh >= start_kwh or (buy_now_kwh > 0 and h_before < 0.75))
    return {"solar_kwh": solar_before + solar_after, "spare_kwh": spare_kwh, "need_kwh": need, "grid_kwh": grid_kwh,
            "deferred": grid_kwh >= 0.5 and not use_grid, "latest_kwh": later_kwh,
            "pin": pin, "grid_rate_w": rate_w, "use_grid": use_grid, "pin_squeezed": pin < grid_kwh * 1000 / hours_to_2 - 300}


VOLTS = 240
MIN_AMPS, MAX_AMPS = 6, 32


def car_advice(d: dict, pv_avg: float, load_recent: float, base_w: float, now: dt.datetime) -> dict:
    """Largest Tesla charge current that still lets the home battery be full by 5pm.

    10am-2pm (11c): the car may use the grid, but must leave room under the main-switch limit for the battery to charge
    at the rate it needs. After 2pm the grid costs 32c (41.9c from 4pm on weekdays), so the car may use only solar the
    battery will not need.
    """
    t = now.timestamp()
    day = now.date()
    model = solar_model(pv_avg, t)
    t2, t5 = today_ts(14, day=day), min(today_ts(17, day=day), model["sset"])
    car_end = today_ts(16, day=day) if now.weekday() < 5 else t5
    need = need_kwh(d["soc"])
    trust = solar_trust()
    # The car's own draw (Wall Connector, or a charger-shaped step in the readings); the rest is the house,
    # including air conditioning on a hot day.
    car_w_now = CAR["w"] if CAR["w"] >= MIN_AMPS * VOLTS * 0.8 else 0.0
    house_w = max(load_recent - car_w_now, base_w)
    if t < t2:
        h_after = max((t5 - t2) / 3600, 0)
        spare_after = max(solar_kwh(model, t2, t5) - afternoon_load_w(base_w, day) / 1000 * h_after, 0)
        h_before = max((t2 - t) / 3600, 0.25)
        battery_w = min(max(need - trust * spare_after, 0) * 1000 / h_before, 10000)
        if d["soc"] >= 99:
            battery_w = 0.0
        car_w = CFG["grid_limit_w"] - house_w - battery_w + pv_avg
        if d["soc"] >= 99:
            reason = "The home battery is full."
        elif battery_w > 0:
            reason = (f"That still leaves {battery_w / 1000:.1f} kW for the home battery under the main switch limit, "
                      "enough for it to be full by 5pm.")
        else:
            reason = "Solar after 2pm is expected to fill the home battery."
        cheap = True
    elif t < car_end:
        h = max((car_end - t) / 3600, 0.1)
        h5 = max((t5 - t) / 3600, 0.1)
        surplus = trust * max(solar_kwh(model, t, t5) - afternoon_load_w(base_w, day) / 1000 * h5, 0) - need
        car_w = min(surplus * 1000 / h, max(pv_avg - base_w, 0)) if surplus > 0 else 0.0
        if d["soc"] >= 99:
            car_w = max(pv_avg - base_w, 0)
        reason = (f"The home battery still needs {need:.0f} kWh by 5pm." if surplus <= 0 and d["soc"] < 99
                  else "This uses only solar the home battery will not need.")
        cheap = False
    else:
        return {"amps": 0, "car_amps": round(car_w_now / VOLTS), "cheap": False, "need": need, "car_w": car_w_now,
                "reason": "The evening price period has started and the home battery is about to export."}
    amps = int(min(max(car_w, 0) // VOLTS, MAX_AMPS))
    if amps < MIN_AMPS:
        amps = 0
    return {"amps": amps, "car_amps": round(car_w_now / VOLTS), "reason": reason, "cheap": cheap, "need": need,
            "car_w": car_w_now}


# ---------------------------------------------------------------- tariffs and daily totals

def import_period(t: dt.datetime) -> str:
    h = t.hour
    if 10 <= h < 14:
        return "shoulder"
    if t.weekday() < 5 and 16 <= h < 20:
        return "peak"
    return "offpeak"


def export_period(t: dt.datetime) -> str:
    return "fit_evening" if 17 <= t.hour < 21 else "fit_other"


def account(state: dict, d: dict, now: dt.datetime) -> None:
    day = now.date().isoformat()
    tot = state.setdefault("totals", {})
    if tot.get("day") != day:
        tot.clear()
        tot.update({"day": day, "shoulder": 0.0, "peak": 0.0, "offpeak": 0.0, "fit_evening": 0.0, "fit_other": 0.0})
    last = state.get("last_meter")
    if last and 0 <= d["i_total"] - last[0] < 20 and 0 <= d["o_total"] - last[1] < 20:
        tot[import_period(now)] += d["i_total"] - last[0]
        tot[export_period(now)] += d["o_total"] - last[1]
    state["last_meter"] = [d["i_total"], d["o_total"]]


def daily_summary(state: dict, d: dict, note: str = "") -> None:
    tot, r = state.get("totals", {}), CFG["rates"]
    buy = sum(tot.get(k, 0) * r[k] for k in ("shoulder", "peak", "offpeak")) / 100
    sell = sum(tot.get(k, 0) * r[k] for k in ("fit_evening", "fit_other")) / 100
    net = buy - sell + r["supply"] / 100
    notify(
        f"Today: bought {tot.get('shoulder', 0):.1f} kWh shoulder, {tot.get('peak', 0):.1f} peak, {tot.get('offpeak', 0):.1f} off-peak "
        f"(${buy:.2f}); sold {tot.get('fit_evening', 0):.1f} kWh 5-9pm and {tot.get('fit_other', 0):.1f} other (${sell:.2f}); "
        f"supply ${r['supply'] / 100:.2f}. Net ${net:.2f}. Battery {d['soc']:.0f}%."
        + (" (Counted only since the controller started today.)" if tot.get("partial") else "") + note,
        "Solar daily summary",
    )


def summary_from_totals(state: dict, now: dt.datetime) -> None:
    """Send the 9:05pm summary from the saved totals when the inverter cannot be read then."""
    done, tot = state.get("done", {}), state.get("totals", {})
    if minutes(now) < 21 * 60 + 5 or done.get("day") != now.date().isoformat() or done.get("summary"):
        return
    if tot.get("day") != now.date().isoformat():
        return
    done["summary"] = True
    daily_summary(state, {"soc": STATUS.get("soc", 0)},
                  f" The inverter is not answering, so this counts only until {STATUS.get('time', '?')[11:16]}.")
    save_state(state)


# ---------------------------------------------------------------- main loop

def at(now: dt.datetime, hh: int, mm: int) -> bool:
    return now.hour == hh and now.minute == mm


def minutes(now: dt.datetime) -> int:
    return now.hour * 60 + now.minute


def follow_pin(d: dict, state: dict, now: dt.datetime) -> None:
    """Adjust Pin from the meter: grid import should stay near the planned rate, and nothing should export."""
    g = state.setdefault("grid_recent", [])
    g.append(d["grid"])
    del g[:-2]
    if len(g) < 2 or time.time() - state.get("follow_t", 0) < 110:
        return
    grid = sum(g) / 2
    rate = state["grid_rate_w"]
    top = min(CFG["batt_max_charge_w"], CFG["grid_limit_w"] - d["load"] + d["pv"])
    # Only the battery's share of the grid draw counts against the plan: the house (car, air-con) is not
    # something a lower charge power fixes, except near the main-switch limit.
    batt_grid = grid - max(d["load"] - d["pv"], 0)
    if grid < -CFG["export_trigger_w"] and d["pin"] < top:
        pin, why = d["pin"] - grid + 300, "solar spike, charge it instead of exporting"
    elif grid > CFG["grid_limit_w"] and d["pin"] > top:
        pin, why = top, "main switch limit"
    elif batt_grid > rate + 2000:
        pin, why = d["pin"] - (batt_grid - rate - 500), "clouds, keep grid near plan"
    else:
        return
    pin = int(min(max(pin, 500), top) // 100 * 100)
    if abs(pin - d["pin"]) < 300:
        return
    set_powers(d, pin=pin, why=why)
    state["follow_t"] = time.time()
    g.clear()


def step(d: dict, state: dict, hist: deque, now: dt.datetime) -> None:
    m = minutes(now)
    day = now.date().isoformat()
    hist.append((d["pv"], d["load"]))
    pv_avg = sum(x[0] for x in hist) / len(hist)
    load_avg = sum(x[1] for x in hist) / len(hist)
    recent = list(hist)[-5:]
    load_recent = sum(x[1] for x in recent) / len(recent)
    # Normal house load (no car): median of the last 3 hours of samples below 2.5 kW.
    base_samples = state.setdefault("base_samples", [])
    if d["load"] < 2500:
        base_samples.append(round(d["load"]))
        del base_samples[:-180]
    base_w = min(max(sorted(base_samples)[len(base_samples) // 2] if len(base_samples) >= 10 else 800, 300), 2500)
    update_car(state, d, base_w)
    target = night_target(state, now.date()) if m >= 8 * 60 else CFG["target_9pm"]  # after 8am last night is complete
    done = state.setdefault("done", {})
    if done.get("day") != day:
        done.clear()
        done["day"] = day
    car_setting_sync(state)
    ctl, ctl_changed = controls_today(state, now)
    target = ctl.get("target", target)
    held = bool(ctl.get("held"))  # hands off: change nothing except the main switch guard
    if ctl_changed:  # run the midday or export plan at once with the new controls
        done.pop("midday_start", None)
        done.pop("export_start", None)

    # Mode changed by something other than the controller (app, retailer, inverter): log it, put it back while buying
    # from the grid, and tell the user if it keeps happening.
    MODE["watch"] = 10 * 60 <= m < 14 * 60 or 16 * 60 + 57 <= m < 21 * 60
    if MODE["expected"] is not None and d["mode"] != MODE["expected"] and held:
        MODE["expected"] = d["mode"]
    elif MODE["expected"] is not None and d["mode"] != MODE["expected"]:
        n = done["outside_mode"] = done.get("outside_mode", 0) + 1
        log(f"mode changed outside the controller: expected {MODE_NAME.get(MODE['expected'])}, "
            f"inverter reports {MODE_NAME.get(d['mode'], d['mode'])} (time {n} today)")
        if n == 2:
            notify(f"Something other than the controller switched the battery to {MODE_NAME.get(d['mode'], d['mode'])} "
                   "twice today (the Solplanet app, the retailer, or the inverter). The controller puts it back while charging.")
        if 10 * 60 <= m < 14 * 60 and state.get("grid_rate_w") and MODE["expected"] == CUSTOM:
            set_mode(d, CUSTOM, "put back after an outside change")
        else:
            MODE["expected"] = d["mode"]

    # Main switch guard: always on.
    if d["grid"] > CFG["guard_trip_w"] and d["batt"] < -500:
        state["guard_hits"] = state.get("guard_hits", 0) + 1
        if state["guard_hits"] >= 2:
            pin = int(max(d["pin"] - (d["grid"] - (CFG["grid_limit_w"] - 500)), 0) // 100 * 100)
            if not state.get("guard_pin"):
                state["guard_pin"] = d["pin"]
            set_powers(d, pin=pin, why="main switch guard")
            state["guard_cut"], state["guard_t"] = pin, time.time()
            notify(f"Grid draw {d['grid'] / 1000:.1f} kW is close to the main switch limit. Charge power cut to {pin / 1000:.1f} kW.")
            state["guard_hits"] = 0
    else:
        state["guard_hits"] = 0
    # Put the charge power back 10 minutes after a cut once the grid draw is well below the limit,
    # unless something else has changed it since.
    if state.get("guard_pin") and time.time() - state.get("guard_t", 0) >= 600 and d["grid"] < CFG["grid_limit_w"] - 3000:
        if d["pin"] == state.get("guard_cut") and d["pin"] < state["guard_pin"]:
            set_powers(d, pin=state["guard_pin"], why="grid draw back to normal")
        for k in ("guard_pin", "guard_cut", "guard_t"):
            state.pop(k, None)

    # Midday: 09:58 start, then every 15 minutes until 13:58.
    if not held and 9 * 60 + 58 <= m < 13 * 60 + 58 and (m == 9 * 60 + 58 or m % 15 == 0 or not done.get("midday_start")):
        start = not done.get("midday_start")
        done["midday_start"] = True
        p = midday_plan(d, pv_avg, load_avg, start, d["mode"], base_w)
        if ctl.get("skip_buy"):
            p.update(use_grid=False, deferred=False)
        summary = (f"Battery {d['soc']:.0f}%, needs {p['need_kwh']:.0f} kWh to be full. "
                   f"Spare solar expected by 5pm: about {p['spare_kwh']:.0f} kWh.")
        err = forecast_error_pct()
        log(f"midday plan: {summary} grid {p['grid_kwh']:.1f} kWh (fits later: {p['latest_kwh']:.1f}), "
            f"trust {solar_trust():.0%} (forecast error {'n/a' if err is None else f'{err:+.0f}%'}, "
            f"day ratio {day_bias() or 1:.2f}), "
            f"air-con allowance {aircon_share(base_w, hot_extra_w(now.date())) * hot_extra_w(now.date()):.0f} W, "
            f"pin {p['pin']} W, use_grid {p['use_grid']}")
        state["plan_kwh"] = round(p["grid_kwh"] if p["use_grid"] else 0, 1)
        state["grid_rate_w"] = round(p["grid_rate_w"]) if p["use_grid"] else 0
        if p["use_grid"]:
            was = d["mode"]
            if abs(p["pin"] - d["pin"]) >= 300 or was != CUSTOM:
                set_powers(d, pin=p["pin"], why="midday grid top-up")
            set_mode(d, CUSTOM, "midday grid top-up")
            if was != CUSTOM or start:
                notify(f"Charge plan at {now:%-I:%M%p}: {summary} Buying about {p['grid_kwh']:.0f} kWh from the grid before 2pm "
                       f"at 11c (charge power {p['pin'] / 1000:.1f} kW); solar fills the rest by 5pm.")
        else:
            was = d["mode"]
            set_mode(d, SELF_CONSUMPTION, "solar only")
            if ctl.get("skip_buy"):
                text = "Grid buying is off today (set in the phone app), so solar only."
            elif p["deferred"]:
                text = (f"Solar only for now. It may still need about {p['grid_kwh']:.0f} kWh from the grid; "
                        "I will buy it later only if the sun does not cover it.")
            else:
                text = "Solar only, no grid charging."
            if was != SELF_CONSUMPTION or start or done.get("midday_text") != p["deferred"]:
                notify(f"Charge plan at {now:%-I:%M%p}: {summary} {text}")
            done["midday_text"] = p["deferred"]

    # Between plan runs while grid-charging: make Pin follow solar so a sunny spell charges the battery
    # instead of exporting at 3c, and ease off when clouds make the grid supply more than planned.
    if not held and 10 * 60 <= m < 14 * 60 and d["mode"] == CUSTOM and state.get("grid_rate_w"):
        follow_pin(d, state, now)

    # 14:00: back to Custom (behaves like self-consumption outside a slot) so a stop later still exports.
    if not held and 14 * 60 <= m < 16 * 60 + 55 and not done.get("afternoon"):
        failsafe(d, "after the charge window")
        done["afternoon"] = True

    # 16:30 export outlook. The battery also runs the house 5-9pm, so only part of what it gives reaches the grid.
    if 16 * 60 + 30 <= m < 16 * 60 + 55 and not done.get("outlook"):
        done["outlook"] = True
        give = max((d["soc"] - target) * CFG["battery_kwh"] / 100, 0)
        house = min(max(load_recent - CAR["w"], base_w * 1.2) * 4 / 1000, give)
        notify(f"Battery {d['soc']:.0f}% at {now:%-I:%M%p}. Plan: the battery gives about {give:.0f} kWh 5-9pm, leaving "
               f"{target}% at 9pm; the house should use about {house:.0f} kWh of it and about {give - house:.0f} kWh "
               "goes to the grid at 28c.")

    # 17:00: refit the air-con allowance from today's afternoon.
    if m >= 17 * 60 and not done.get("ac_fit"):
        done["ac_fit"] = True
        learn_aircon(state, now.date(), base_w)

    # Evening export: 16:57 start, then every 30 minutes until 20:45.
    if not held and 16 * 60 + 57 <= m < 20 * 60 + 45 and (m % 30 == 0 or not done.get("export_start")):
        first = not done.get("export_start")
        done["export_start"] = True
        start_t = max(now, now.replace(hour=17, minute=0, second=0, microsecond=0))
        hours = max((now.replace(hour=21, minute=0, second=0, microsecond=0) - start_t).total_seconds() / 3600, 0.25)
        pout = int(round(min(max((d["soc"] - target) * CFG["battery_kwh"] * 10 / hours, 0), 10000) / 100) * 100)
        log(f"export plan: soc {d['soc']:.0f}%, target {target}%, {hours:.2f} h left, pout {pout} W, load {d['load']:.0f} W")
        if d["soc"] <= target + 1 or pout <= d["load"] + 300:
            if d["mode"] == CUSTOM:
                set_mode(d, SELF_CONSUMPTION, "export target reached")
                notify(f"No export now: battery is at {d['soc']:.0f}% against a 9pm target of {target}%. The battery will only run the house.")
        else:
            set_mode(d, CUSTOM, "evening export")
            if abs(pout - d["pout"]) >= 300:
                set_powers(d, pout=pout, why="evening export")
            if first:
                notify(f"Export starting: battery {d['soc']:.0f}%, discharge power {pout / 1000:.1f} kW to reach {target}% at 9pm.")

    # 21:00: safe defaults for overnight and for tomorrow if nobody is steering.
    if not held and m >= 21 * 60 and not done.get("night"):
        failsafe(d, "end of export window")
        done["night"] = True

    # 21:05 daily summary.
    if m >= 21 * 60 + 5 and not done.get("summary"):
        done["summary"] = True
        daily_summary(state, d)

    # Battery full and solar going to the grid at 3c before the 5pm export: suggest using it.
    surplus = state.setdefault("surplus_streak", 0)
    if 9 * 60 <= m < 16 * 60 + 45 and d["soc"] >= 97 and -d["grid"] > CFG["surplus_alert_w"]:
        state["surplus_streak"] = surplus + 1
        if state["surplus_streak"] >= 3 and time.time() - state.get("surplus_alert_t", 0) > 3600:
            state["surplus_alert_t"] = time.time()
            amps = int(min(max(-d["grid"] / VOLTS, MIN_AMPS), MAX_AMPS))
            notify(f"Battery full ({d['soc']:.0f}%) and {-d['grid'] / 1000:.1f} kW of solar is going to the grid at 3c. "
                   "Use it now: " + (f"charge the Tesla at about {amps} A, or " if car_home(state, now)[0] else "")
                   + "run the dishwasher, washing machine, dryer or air conditioning. "
                   "It costs nothing while the grid figure stays negative.")
    else:
        state["surplus_streak"] = 0

    try:
        tesla_step(d, state, now, pv_avg, load_avg, load_recent, base_w)
    except Exception as err:  # noqa: BLE001 - advice must never stop battery control
        log(f"tesla advice error: {type(err).__name__}: {err}")


def tesla_step(d: dict, state: dict, now: dt.datetime, pv_avg: float, load_avg: float,
               load_recent: float, base_w: float) -> None:
    """Charging advice for the Tesla while it is at home (see car_home: set in the phone app, or the weekly pattern).

    Besides the fixed reminders, a live check every 5 minutes from 10am compares the car's draw (house load minus the
    normal house load) with the largest current that still lets the home battery be full by 5pm, and says when to
    lower, stop, start or raise the charge current.
    """
    m, wd = minutes(now), now.weekday()
    done = state["done"]
    home_day, _ = car_home(state, now)
    if not home_day:  # no Tesla advice while the car is away
        state["car_advice_now"] = None
        return
    streak = state.setdefault("tesla_streak", {"night_load": 0})
    last = state.setdefault("tesla_last", {})

    def once(key: str, start: int, end: int) -> bool:
        if start <= m < end and not done.get(key):
            done[key] = True
            return True
        return False

    def cooled(key: str, hours: float) -> bool:
        if time.time() - last.get(key, 0) > hours * 3600:
            last[key] = time.time()
            return True
        return False

    def amps_text(a: int) -> str:
        return f"{a} A (about {a * VOLTS / 1000:.1f} kW)"

    def remember(kind: str, amps: int) -> None:
        state["car_last_advice"] = {"kind": kind, "amps": amps, "t": time.time()}

    if home_day and once("tesla_window", 9 * 60 + 50, 9 * 60 + 58):
        adv = car_advice(d, pv_avg, load_recent, base_w, now.replace(hour=10, minute=0))
        extra = ("Charge to about 90% today; that covers Monday to Wednesday driving (about 25 kWh)." if wd == 6
                 else "Top up to your usual limit.")
        if adv["amps"]:
            notify(f"Tesla: charge between 10am and 2pm today at 11c, at up to {amps_text(adv['amps'])}. {adv['reason']} "
                   f"I will tell you if it needs to change. {extra}", "Tesla")
            remember("plan", adv["amps"])
        else:
            notify("Tesla: wait before charging; the home battery needs the full grid allowance this morning. "
                   f"I will tell you when there is room. {extra}", "Tesla")
            remember("stop", 0)

    # Live advice every 5 minutes from 10am until the car should stop (4pm weekdays, 5pm weekends).
    car_stop_m = 16 * 60 if wd < 5 else 16 * 60 + 55
    if 10 * 60 <= m < car_stop_m and m % 5 == 0 and done.get("car_check") != m:
        done["car_check"] = m
        adv = car_advice(d, pv_avg, load_recent, base_w, now)
        state["car_advice_now"] = adv
        car_a, ok_a = adv["car_amps"], adv["amps"]
        prev = state.get("car_last_advice") or {}
        since = time.time() - prev.get("t", 0)
        kind, msg = None, None
        if car_a >= MIN_AMPS - 1:  # the car (or another big load) is charging
            if ok_a == 0:
                kind = "stop"
                msg = (f"Tesla: stop charging now. The car is drawing about {amps_text(car_a)}. {adv['reason']}"
                       + ("" if adv["cheap"] else " Grid power now costs 32c or more."))
            elif car_a > ok_a + 2:
                kind = "lower"
                msg = f"Tesla: lower the charge current from about {car_a} A to {amps_text(ok_a)}. {adv['reason']}"
            elif ok_a >= car_a + 6 and home_day:
                kind = "raise"
                msg = f"Tesla: you can raise the charge current to {amps_text(ok_a)}. {adv['reason']}"
        elif home_day and ok_a >= MIN_AMPS and (adv["cheap"] or d["soc"] >= 95):
            kind = "start"
            msg = (f"Tesla: good time to charge, at up to {amps_text(ok_a)}"
                   + (" at 11c until 2pm. " if adv["cheap"] else " from spare solar. ") + adv["reason"])
        if kind:
            changed = kind != prev.get("kind")
            much_lower = kind in ("lower", "stop") and ok_a <= prev.get("amps", 99) - 4
            if kind in ("raise", "start"):
                # Start only after an earlier "stop"; the 9:50am and 1:50pm messages already cover the rest.
                send = since >= 30 * 60 and (prev.get("kind") == "stop" if kind == "start" else changed)
            else:
                send = changed or much_lower or since >= 30 * 60
            if send:
                notify(msg, "Tesla")
                remember(kind, ok_a)

    if home_day and once("tesla_window_end", 13 * 60 + 50, 13 * 60 + 58):
        adv = car_advice(d, pv_avg, load_recent, base_w, now.replace(hour=14, minute=5))
        if adv["amps"]:
            notify(f"Tesla: the cheap rate ends at 2pm. After 2pm charge at no more than {amps_text(adv['amps'])} and stop "
                   f"by {'4pm' if wd < 5 else '5pm'}. {adv['reason']}", "Tesla")
            remember("lower", adv["amps"])
        else:
            notify(f"Tesla: the cheap rate ends at 2pm. Stop charging at 2pm; after 2pm the grid costs 32c. {adv['reason']}",
                   "Tesla")
            remember("stop", 0)

    stop_at = 15 * 60 + 50 if wd < 5 else 16 * 60 + 50
    if once("tesla_stop", stop_at, stop_at + 5) and load_avg > 3000:
        notify(f"A large load of about {load_avg / 1000:.1f} kW is running. If it is the Tesla, stop charging now: "
               f"{'from 4pm the grid costs 41.9c, and ' if wd < 5 else ''}from 5pm the home battery is selling at 28c.", "Tesla")

    night = m >= 21 * 60 or m < 7 * 60
    streak["night_load"] = streak.get("night_load", 0) + 1 if night and d["load"] > 3000 else 0
    if streak["night_load"] >= 10 and cooled("night_load", 10):
        notify(f"A large load of about {d['load'] / 1000:.1f} kW is running on the home battery (now {d['soc']:.0f}%). "
               "If it is the Tesla, it is using the charge kept for the house; once the battery reaches its minimum the grid "
               "supplies it at 32c. Unless the car needs it for tomorrow, set it to start charging at 10am.", "Tesla")

    if wd in (0, 1, 2) and once("tesla_evening", 17 * 60 + 15, 17 * 60 + 25):
        if wd == 2:
            notify("Tesla: no need to charge tonight. Charge tomorrow (Thursday) between 10am and 2pm at 11c.", "Tesla")
        else:
            notify("Tesla: only charge tonight if the car lacks range for tomorrow (about 8 kWh for 50 km). Overnight it comes "
                   "from the home battery first and then the grid at 32c, so charge just what is needed and start after 9pm.",
                   "Tesla")


def decide_on_start(d: dict, state: dict, now: dt.datetime) -> None:
    """Put the inverter in the safe state unless a control window will steer it within a minute (or hands off is on)."""
    m = minutes(now)
    if valid_controls(state.get("controls"), now).get("held"):
        log("controller start: hands off (set in the phone app), leaving the inverter as it is")
    elif not (9 * 60 + 58 <= m < 13 * 60 + 58 or 16 * 60 + 57 <= m < 20 * 60 + 45):
        failsafe(d, "controller start")


def main() -> None:
    state = load_state()
    hist: deque = deque(maxlen=20)  # 20 one-minute samples
    if "--pair" in sys.argv:
        pair_link()
        return
    if "--status" in sys.argv:
        d = read()
        print(json.dumps({k: v for k, v in d.items() if k not in ("info", "sched")}, indent=1))
        print("mode:", MODE_NAME.get(d["mode"]), "slots ok:", all(d["sched"].get(x) == SLOTS for x in DAYS))
        rise, sset = sun_times(dt.date.today())
        print("sunrise", dt.datetime.fromtimestamp(rise).strftime("%H:%M"), "sunset", dt.datetime.fromtimestamp(sset).strftime("%H:%M"))
        if CFG.get("forecast"):
            try:
                fetch_forecast()
                print("afternoon high", afternoon_temp(dt.date.today()), "C, 2-5pm load", round(afternoon_load_w(800, dt.date.today())), "W")
            except Exception as err:  # noqa: BLE001
                print("forecast unavailable:", err)
        p = midday_plan(d, d["pv"], d["load"], True, d["mode"])
        print("midday plan if run now:", {k: round(v, 1) if isinstance(v, float) else v for k, v in p.items()})
        return
    if not DRY_RUN:
        import fcntl

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        lock = (DATA_DIR / "controller.lock").open("w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another controller is running; waiting for it to stop")
            fcntl.flock(lock, fcntl.LOCK_EX)
    log(f"controller started{' (dry run)' if DRY_RUN else ''}")
    load_samples()
    start_status_server()
    AC["w_per_c"] = state.get("ac_w_per_c")
    fails = 0
    fail_since = 0.0
    first = True
    while True:
        now = dt.datetime.now()
        try:
            d = read()
            fails_before, fails, fail_since = fails, 0, 0.0
            if first:
                first = False
                if state.get("totals", {}).get("day") != now.date().isoformat():
                    state["totals"] = {"day": now.date().isoformat(), "shoulder": 0.0, "peak": 0.0, "offpeak": 0.0,
                                       "fit_evening": 0.0, "fit_other": 0.0, "partial": True}
                    state.pop("last_meter", None)
                decide_on_start(d, state, now)
            if PV_K["k"] is None:
                PV_K["k"] = pv_k_from_days(state)
            if CFG.get("forecast") and time.time() - FORECAST.get("tried", 0) > 3600:
                FORECAST["tried"] = time.time()
                try:
                    first_fc = "fetched" not in FORECAST
                    fetch_forecast()
                    if first_fc or now.hour == 9:
                        m0 = {"fc": True, "t0": time.time(), "ratio": 1.0}
                        log(f"forecast: today 10am-2pm {solar_kwh(m0, today_ts(10), today_ts(14)):.0f} kWh, "
                            f"2-5pm {solar_kwh(m0, today_ts(14), today_ts(17)):.0f} kWh of solar (factor {pv_k():.1f}); "
                            f"afternoon high {afternoon_temp(now.date()) or 0:.0f}C, expecting "
                            f"{afternoon_load_w(800, now.date()) - 960:.0f} W extra load 2-5pm")
                except Exception as err:  # noqa: BLE001 - fall back to the sine model
                    log(f"forecast unavailable: {type(err).__name__}: {err}")
            learn_pv_k(state, d)
            track_forecast(state, d, now)
            account(state, d, now)
            step(d, state, hist, now)
            state["last_ok"] = now.isoformat(timespec="seconds")
            record_sample(d, now)
            update_status(d, state, now)
            cloud_sync(state)
            save_state(state)
            healthcheck(True, force=fails_before >= 3)
        except Exception as err:  # noqa: BLE001
            fails += 1
            fail_since = fail_since or time.time()
            ours = [f for f in traceback.extract_tb(err.__traceback__) if f.filename == __file__]
            where = ours[-1] if ours else None
            at = f" (in {where.name}, line {where.lineno})" if where and not isinstance(err, RuntimeError) else ""
            log(f"error: {type(err).__name__}: {err}{at}")
            STATUS["error"] = f"{now:%H:%M} {type(err).__name__}: {err}"
            if not state.get("offline_alerted") and time.time() - fail_since >= 600:
                state["offline_alerted"] = True
                notify("Cannot reach the inverter for more than 10 minutes. The inverter keeps running its own schedule.")
                healthcheck(False)
            summary_from_totals(state, now)
        if not fails:
            state.pop("offline_alerted", None)
        # Back off while the dongle is not answering: 1, 2, 4, then every 8 minutes, so a struggling dongle can recover.
        wait = 60 * min(2 ** max(fails - 1, 0), 8)
        time.sleep(max(wait - dt.datetime.now().second, 5))


if __name__ == "__main__":
    main()
