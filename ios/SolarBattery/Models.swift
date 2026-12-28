import Foundation

// Shapes of what the Cloudflare Worker returns (cloud/src/index.js). Every field is optional: the Mac controller
// may not have sent a reading yet, and older days carry fewer fields.

struct Money: Codable, Hashable {
    var buy: Double?
    var sell: Double?
    var supply: Double?
    var net: Double?
}

struct CarAdvice: Codable, Hashable {
    var amps: Double?
    var car_amps: Double?
    var reason: String?
}

/// Today's plan overrides. Missing fields mean automatic.
struct PlanControls: Codable, Hashable {
    var day: String?
    var rev: Double?
    var skip_buy: Bool?
    var target: Int?
    var hold_until: String?

    var isAutomatic: Bool { skip_buy != true && target == nil && hold_until == nil }
}

/// Whether the Tesla is at home: true / false, or nil = automatic (the controller's weekly pattern).
/// Unlike the plan controls it stays until changed.
struct CarSetting: Codable, Equatable {
    var home: Bool?
    var rev: Double?

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(home, forKey: .home) // send null for automatic
    }
}

struct Status: Codable {
    var time: String?
    var soc: Double?
    var pv: Double?
    var batt: Double?
    var grid: Double?
    var load: Double?
    var mode: String?
    var pin: Double?
    var pout: Double?
    var target: Double?
    var battery_kwh: Double?
    var plan_kwh: Double?
    var import_period: String?
    var export_period: String?
    var totals: [String: Double]?
    var partial: Bool?
    var money: Money?
    var car: CarAdvice?
    var dry_run: Bool?
    var controls: PlanControls?
    var error: String?
    var synced: Double?
    var events: [String]?
    var car_home: Bool?
    var car_home_auto: Bool?

    /// The controller's clock time of this reading (it sends local time without a zone).
    var date: Date? { time.flatMap(Fmt.parseLocal) }
    /// Minutes since midnight at the controller, used for "which window are we in".
    var minutes: Int {
        let d = date ?? Date()
        let c = Calendar.current.dateComponents([.hour, .minute], from: d)
        return (c.hour ?? 0) * 60 + (c.minute ?? 0)
    }
    var targetPct: Int { Int((target ?? 30).rounded()) }
    var capacity: Double { battery_kwh ?? 50 }
    /// The controller's local date ("yyyy-MM-dd"); plan controls apply to that day.
    var day: String { time.map { String($0.prefix(10)) } ?? Fmt.isoDay(Date()) }
}

/// One reading: [ts, soc, pv, batt, grid, load, car]. Battery > 0 is discharging, grid > 0 is buying.
struct Sample: Identifiable, Hashable {
    let ts: Double
    let soc: Double
    let pv: Double
    let batt: Double
    let grid: Double
    let load: Double
    var id: Double { ts }
    var date: Date { Date(timeIntervalSince1970: ts) }

    init?(_ row: [Double?]) {
        guard row.count >= 6, let ts = row[0], let soc = row[1], let pv = row[2], let batt = row[3],
              let grid = row[4], let load = row[5] else { return nil }
        self.ts = ts; self.soc = soc; self.pv = pv; self.batt = batt; self.grid = grid; self.load = load
    }
}

struct DayRow: Codable, Identifiable, Hashable {
    var day: String
    var totals: [String: Double]?
    var money: Money?
    var partial: Bool?
    var soc: Double?
    var id: String { day }
    var date: Date { Fmt.parseDay(day) ?? Date() }
}

/// Energy over a day of readings, in kWh (gaps over 5 minutes count as 5 minutes, like the web app).
struct Energy {
    var solar = 0.0, house = 0.0, charged = 0.0, discharged = 0.0, bought = 0.0, sold = 0.0

    init(_ rows: [Sample]) {
        guard rows.count > 1 else { return }
        for i in 0..<(rows.count - 1) {
            let r = rows[i], h = min(rows[i + 1].ts - r.ts, 300) / 3600 / 1000
            solar += r.pv * h
            house += r.load * h
            if r.batt > 0 { discharged += r.batt * h } else { charged -= r.batt * h }
            if r.grid > 0 { bought += r.grid * h } else { sold -= r.grid * h }
        }
    }
}

enum Tariff {
    static let period = ["shoulder": "Shoulder 11c", "peak": "Peak 41.9c", "offpeak": "Off-peak 32c"]
    static let rate = ["shoulder": 0.1111, "peak": 0.4191, "offpeak": 0.3212, "fit_evening": 0.28, "fit_other": 0.03]
}

enum Fmt {
    private static let local: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return f
    }()
    private static let dayF: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()

    static func parseLocal(_ s: String) -> Date? { local.date(from: String(s.prefix(19))) }
    static func parseDay(_ s: String) -> Date? { dayF.date(from: s) }
    static func isoDay(_ d: Date) -> String { dayF.string(from: d) }

    static func kw(_ w: Double?, _ digits: Int = 2) -> String {
        String(format: "%.\(digits)f", abs(w ?? 0) / 1000)
    }
    static func time(_ d: Date) -> String { d.formatted(date: .omitted, time: .shortened) }
    /// "10:00" -> "10:00 AM" in the phone's style.
    static func clock(_ hm: String) -> String {
        let p = hm.split(separator: ":").compactMap { Int($0) }
        guard p.count == 2, let d = Calendar.current.date(bySettingHour: p[0], minute: p[1], second: 0, of: Date()) else { return hm }
        return time(d)
    }
    static func money(_ v: Double) -> String { String(format: "$%.2f", abs(v)) }
}
