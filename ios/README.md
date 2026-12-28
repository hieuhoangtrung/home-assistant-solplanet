# Solar Battery for iPhone

A native SwiftUI app for the same Cloudflare Worker the phone web app uses (`cloud/`). It shows the live house,
today's plan, the battery, history charts and the bill, and can change today's plan. The Mac controller stays the
only thing that talks to the inverter.

## Run it on your iPhone (free Apple ID, no developer account)

1. Open `ios/SolarBattery.xcodeproj` in Xcode.
2. Xcode > Settings > Accounts: add your Apple ID.
3. Select the **SolarBattery** target > **Signing & Capabilities** > Team: *your name (Personal Team)*.
   If Xcode says the bundle identifier is taken, change it to something unique, e.g. `com.yourname.solarbattery`.
4. Plug in the iPhone, unlock it and tap **Trust**. Turn on **Developer Mode** on the iPhone
   (Settings > Privacy & Security > Developer Mode; it restarts).
5. Pick the iPhone as the run destination at the top of Xcode and press **Run** (⌘R).
6. The first time, the iPhone blocks the app: Settings > General > VPN & Device Management > your Apple ID > **Trust**,
   then open the app.
7. Pair it: on the Mac run `python3 mac_controller/solplanet_ctl.py --pair`, then tap **Paste and connect** on the
   iPhone (Universal Clipboard), or AirDrop the link. The pairing is kept in the iPhone's Keychain.

With a free Apple ID the app stops opening after 7 days; plug in and press Run again to renew it.
Push notifications need a paid Apple Developer account, so keep the Home Screen web app for alerts.

## Changing it

- `project.yml` describes the project. After adding files or changing settings run `xcodegen` in `ios/`
  (`brew install xcodegen`); the generated `SolarBattery.xcodeproj` is committed so Xcode alone is enough.
- The house drawing is copied from the web app: after changing it in `cloud/public/index.html`, run
  `python3 ios/scripts/make_house.py`.
- Simulator testing without typing the link (debug builds only):
  `SIMCTL_CHILD_SB_PAIR_LINK='<pairing link>' SIMCTL_CHILD_SB_TAB=1 xcrun simctl launch booted io.github.hieuhoangtrung.solarbattery`
