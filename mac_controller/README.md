# Mac battery controller

Runs the AGL Battery Rewards plan on a Mac by talking to the Solplanet dongle directly, without Home Assistant.

| Time | Action |
|---|---|
| 09:58, then every 15 min to 13:58 | Solar first; a charging car's load is counted until 2pm. Works out the gap that spare solar will not fill by 5pm, but buys it as late as possible: only the part that would no longer fit before 2pm (with 30 min to spare) is bought now, at the full charge rate (Custom mode with Pin); otherwise Self-consumption. While grid-charging, Pin is checked every 2 min: raised when solar would export, lowered when clouds make the battery's own share of the grid draw well above the plan. The house's own draw (car, air conditioning) does not lower it, except to stay under the main switch limit. |
| 14:00 | Custom mode with safe default powers. Outside a slot Custom behaves like Self-consumption, so solar keeps charging. |
| 16:30 | Export outlook notification: what the battery gives 5-9pm, how much of it the house should use, and the rest that reaches the grid. |
| 17:00 | Refits the air-conditioning allowance from today's 2-5pm load (see Solar estimate). |
| 16:57, then every 30 min to 20:45 | Sets Pout so the battery reaches the 9pm target: at least 25%, more when recent nights needed it (see Night reserve). |
| 21:00 | Custom mode, Pin 4.8 kW, Pout 6 kW, schedule 10-14 charge / 17-21 discharge. |
| 21:05 | Daily summary: kWh and dollars per tariff period, including the supply charge. Sent from the saved totals if the inverter is not answering then. |
| 9am-4:45pm | Battery 97%+ and more than 2 kW going to the grid for 3 min: suggests charging the Tesla (with the current) or running appliances, at most hourly. |
| Always | Grid limit: plans keep grid import (not total load) under 12.5 kW, since the supply handles 13 kW and load that solar covers does not count. Main switch guard: cuts charge power when grid import stays above 13 kW, and puts it back 10 minutes later once it is 3 kW under the planning limit. |
| Tesla advice | Only while the car is at home: set **Tesla** to Automatic, At home or Away in the phone app (it stays until changed); Automatic means home Thursday to Sunday and away 8am-5pm Monday to Wednesday. While away, a big load is not taken for the car. 9:50 charge window with the largest safe current; live check every 5 min from 10am to 4pm (5pm weekends) comparing the car's draw (see Car detection) with the largest current that still lets the home battery be full by 5pm, saying when to lower, stop, start or raise (only on a change, at most one reminder per 30 min); 13:50 after-2pm current or stop; stop before 4pm/5pm; overnight load warning; Mon-Wed 17:15 evening advice. Advice only; the car is not controlled. |

**Fail-safe.** Whenever the controller is not steering, the inverter stays in Custom mode with its own schedule.
If the Mac sleeps or the controller stops, the inverter still charges 10am-2pm and exports 5-9pm at 6 kW
(until its SOC minimum).

**Solar estimate.** Hourly sunshine forecast from Open-Meteo (free, no account; the request carries the
`latitude`/`longitude` from the config rounded to 2 decimals) times a PV factor learned from the panels' real output (one median per day; days under 60% of the best recent day are
left out because the forecast missed the clouds there, and the median of the other last 7 days is used),
scaled by how today has gone so far (today's real solar against the forecast since 9am, from 0.15 to 1.5 times,
fading back over about 4 hours; the log shows it as `day ratio`), and nudged toward the current output for the next
1.5 hours. Until there is an hour of today's readings, hours the forecast gives at least 90% cloud cover count only
30% of their forecast sunshine, because the weather models often give fair-weather sunshine under thick cloud. If the forecast is unavailable it falls back to a clear-sky
curve scaled to the last 20 minutes. On a hot afternoon (forecast above 28°C between 2pm and 5pm) the plan expects 350 W more house
load per degree, up to 4 kW, for air conditioning. At 5pm each day it compares the 2-5pm house load (without the car) with the forecast high and refits the W per degree from the last 21 days, once 3 days were at least 2°C above 28°C (kept between 150 and 600 W). The log shows it as `air-con: ...`. From 11am it keeps only the share of that allowance the house has really used over the last hour, but never less than half. The plan counts 80% of the expected spare solar, or 90% once today's forecast has matched the
panels' real output within 10% for at least an hour, or only 50% once today's solar has fallen more than 30% short
of the forecast. Grid buying starts when at least 1 kWh would no longer fit later (on a day 30% short of the forecast,
as soon as at least 1 kWh is needed), and once started it continues until that drops below 0.5 kWh, so the mode does not switch back and forth every 15 minutes. Set `{"forecast": false}` in `config.json` to turn it off.

**Night reserve.** Below its 10% floor the inverter charges the battery from the grid at about 10 kW on its own,
which costs the 32c off-peak rate and adds 10 kW to whatever the house draws. From 8am the controller works out how much
battery energy the house needed on each of the last 3 nights (house load not covered by solar, 9pm to 8am, each minute
capped at 3.5 kW so an overnight car charge does not count) and keeps the largest of those plus 15% above the floor at
9pm, between `target_9pm` (25%) and `night_target_max` (50%). The log shows it as `night reserve: ...`.

**Car detection.** With `{"wall_connector": "<IP>"}` in `config.json` the controller reads the car's real charge
current from a Tesla Wall Connector Gen 3 (`/api/1/vitals` on the home network, no login). Without it, it looks for a
charger-shaped step in the house load: a jump of at least 2.5 kW that holds within 300 W for 4 minutes (air conditioning
ramps and wanders). Once found, a flat 1 kW step for 3 minutes is a current change, and losing most of the step means
the car stopped. Samples record the car's draw as a 7th column.

**Dongle polling.** Each minute reads 3 values (battery, inverter, meter); the mode is re-read every 5 minutes and the
schedule every 10, and both after every write. The protocol that answered last is used first; the other one is tried at
most every 10 minutes. When the dongle does not answer, the controller waits 1, 2, 4, then 8 minutes between tries; the
inverter keeps its own schedule meanwhile, and the offline alert goes out after 10 minutes. During the control windows
(10am-2pm, 4:57-9pm) the mode is read every minute. If something other than the controller changes it (the Solplanet
app, the retailer, the inverter), the log shows `mode changed outside the controller`; while buying from the grid the
controller puts Custom back, and a notification goes out the second time it happens in a day.

## Files

- `solplanet_ctl.py` - the controller (Python standard library only).
- `config.json` (local, git-ignored) - must set `dongle` (IP) and `battery_sn`; also overrides for the defaults at the top of the script, for example
  `{"target_9pm": 30}`, `{"ntfy_topic": "..."}` for phone notifications through ntfy.sh, or
  `{"healthcheck_url": "https://hc-ping.com/..."}` for an alert when the controller stops checking in.
  `cloud_url`, `cloud_token` and `cloud_app_token` are written by `cloud/scripts/setup.mjs`: the controller then sends
  readings, events and notifications to the Cloudflare Worker each minute in the background (see `cloud/README.md`).
  The reply carries any plan controls set in the phone app for today (no grid buying, the 9pm target, hands off);
  the controller checks their limits again before using them. `"app_controls": false` ignores them.
- `~/Library/Application Support/solplanet-ctl/` - `controller.log`, `state.json`, launchd output.
- `~/Library/LaunchAgents/com.solplanet.controller.plist` - starts the controller at login, restarts it if it exits,
  and keeps the Mac awake on mains power (`caffeinate -s -i`).

## Commands

```sh
python3 mac_controller/solplanet_ctl.py --status        # one reading + what the midday plan would do; writes nothing
python3 mac_controller/solplanet_ctl.py --dry-run       # run the loop, log decisions, write nothing
python3 mac_controller/solplanet_ctl.py --pair          # copy the phone app's pairing link to the clipboard
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.solplanet.controller.plist   # start the service
launchctl bootout   gui/$(id -u)/com.solplanet.controller                                 # stop the service
tail -f ~/Library/Application\ Support/solplanet-ctl/controller.log
```

## Requirements

- macOS Local Network permission for `python3` (System Settings > Privacy & Security > Local Network);
  without it the service logs `No route to host`.
- The Mac stays on, on mains power, with the lid open (a closed lid without an external display still sleeps).
- Only one controller runs at a time (file lock).

## Status page

Read-only page at `http://127.0.0.1:8765/` (battery, power now, plan, Tesla advice, charts for today, money, recent actions).
It listens on this Mac only and has no controls. To open it on a phone anywhere, install Tailscale on the Mac and the
phone (same account), then publish it to your own devices only:

```sh
/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg 8765
```

Today's one-minute samples are kept in `~/Library/Application Support/solplanet-ctl/samples-YYYY-MM-DD.json` (7 days).
