-- One-minute readings from the Mac controller (W, battery %). car is the car's charge power estimate.
CREATE TABLE samples (
  ts INTEGER PRIMARY KEY,
  soc REAL NOT NULL,
  pv INTEGER NOT NULL,
  batt INTEGER NOT NULL,
  grid INTEGER NOT NULL,
  load INTEGER NOT NULL,
  car INTEGER
);

-- Controller log lines worth showing (notifications, setting changes, errors), as written: "YYYY-MM-DD HH:MM:SS text".
CREATE TABLE events (
  line TEXT PRIMARY KEY,
  ts TEXT NOT NULL
);
CREATE INDEX events_ts ON events (ts);

-- Daily totals per tariff period and money, keyed by the controller's local date.
CREATE TABLE days (
  day TEXT PRIMARY KEY,
  data TEXT NOT NULL
);

-- Latest status, last sync time, alert flags.
CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Web Push subscriptions from installed apps.
CREATE TABLE push_subs (
  endpoint TEXT PRIMARY KEY,
  p256dh TEXT NOT NULL,
  auth TEXT NOT NULL,
  created INTEGER NOT NULL
);
