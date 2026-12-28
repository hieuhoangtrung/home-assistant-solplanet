# Solar battery cloud

A Cloudflare Worker that keeps the Mac controller's history and serves an installable phone app (PWA) with push
notifications and a few plan controls for today. The Mac stays the only thing that talks to the inverter: it sends
readings out to the Worker every minute and collects any plan controls in the reply, so nothing on the home network
accepts connections from outside.

```
Mac controller ── HTTPS, outbound, device token ──▶ Worker ──▶ D1 (readings, events, daily totals, push subscriptions)
                                                      │
Phone app (PWA) ◀── HTTPS, app token ─────────────────┘ ──▶ Web Push (Apple / Google / Mozilla push services)
```

## What it does

- `POST /api/ingest` (device token): one-minute readings `[ts, soc, pv, batt, grid, load, car]`, recent controller
  events, and the status (with today's totals). After an outage, or on first use, the controller catches up from its
  saved files (7 days) in batches of 2000.
- `POST /api/notify` (device token): every controller notification also goes to the subscribed phones.
- `GET /api/status`, `/api/samples?from=&to=`, `/api/days?n=` (app token): the dashboard.
- `GET | PUT /api/controls` (app token): today's plan controls, sent back to the controller in each `/api/ingest`
  reply. See [Plan controls](#plan-controls).
- `POST /api/push/subscribe | unsubscribe | test` (app token). Only Apple, Google, Mozilla and Microsoft push hosts
  are accepted.
- Every 5 minutes (cron): if the controller has not synced for 15 minutes, a push says so; another push says when it
  is back.

## Auth

Two random 256-bit tokens, created by `scripts/setup.mjs` and never printed:

- **Device token**: only the Mac controller has it (`cloud_token` in `mac_controller/config.json`). It can write
  readings and send notifications, not read the dashboard.
- **App token (pairing code)**: opens the dashboard, manages push subscriptions on a device and sets today's plan
  controls (within the limits below). It cannot write readings.
  `python3 mac_controller/solplanet_ctl.py --pair` copies the pairing link (`<url>/#pair=<code>`) to the clipboard.
  The code is in the URL fragment, which browsers never send to a server, and the app removes it from the address
  bar once stored.

To revoke every paired device, run `node scripts/setup.mjs --deploy` again (new tokens), restart the controller, and
pair again. For stronger sign-in later, put Cloudflare Access in front of the app (and keep `/api/ingest` and
`/api/notify` on the device token).

## Plan controls

The **Change today's plan** card in the app sets, for the controller's current day only:

| Control | Effect | Limits |
|---|---|---|
| No grid buying today | The 10am–2pm window stays solar only | on / off |
| Left at 9pm | Replaces the automatic 9pm target (90% means no export tonight) | 15–90%, and at least `floor_pct` + 5 |
| Hands off | The controller changes no inverter settings until then, and accepts mode changes made in the Solplanet app; the main switch guard stays on | a time today |

The Worker checks the limits and the controller checks them again, so a bad value in the cloud cannot push the battery
past them. Every change sends a notification ("Plan changed from the phone app…") to ntfy and the phones, and the
app shows when the Mac is following it. Controls stop at midnight. To turn them off on the Mac, set
`"app_controls": false` in `mac_controller/config.json` and restart the controller.

## Run locally

```sh
cd cloud
npm install
node scripts/setup.mjs --local   # writes .dev.vars and points the controller at http://127.0.0.1:8787
npm run dev                      # applies the schema to a local D1 and serves on :8787
npm test                         # push encryption and VAPID checks
launchctl kickstart -k gui/$(id -u)/com.solplanet.controller
python3 ../mac_controller/solplanet_ctl.py --pair
```

## Deploy

```sh
cd cloud
node scripts/setup.mjs --deploy  # creates the D1 database, applies the schema, deploys, stores fresh secrets
launchctl kickstart -k gui/$(id -u)/com.solplanet.controller
python3 ../mac_controller/solplanet_ctl.py --pair
```

On iPhone: open the pairing link in Safari, Share > Add to Home Screen, open the app from the Home Screen, and tap
**Turn on notifications** (needs iOS 16.4 or later; notifications only work from the Home Screen app). If the
installed app shows **Connect this device**, paste the pairing link there.

## Data

- Readings: about 1,440 rows a day (roughly 25 MB a year), kept indefinitely for now.
- Household energy data goes only to your Cloudflare account. The dongle IP, battery serial, ntfy topic and
  Healthchecks URL stay on the Mac.
- `.dev.vars`, `.wrangler/` and `node_modules/` are git-ignored.
