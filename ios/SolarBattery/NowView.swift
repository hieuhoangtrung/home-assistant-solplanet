import SwiftUI

struct NowView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    header
                    if let err = model.status?.error {
                        Card(tint: .bad) {
                            Text("Inverter not responding").font(.subheadline.weight(.semibold)).foregroundStyle(Color.bad)
                            Text("\(err). The inverter keeps running its own schedule.")
                                .font(.footnote).foregroundStyle(Color.text2).padding(.top, 6)
                        }
                    }
                    if let s = model.status, s.soc != nil {
                        HeroView(s: s)
                        PlanCard(s: s, controls: model.todaysControls).padding(.top, 8)
                        BatteryCard(s: s)
                        if let car = s.car, (car.car_amps ?? 0) >= 5 || (car.amps ?? 0) > 0 { CarCard(car: car) }
                        ActivityCard(events: s.events ?? [])
                    } else if model.lastError == nil {
                        ProgressView().frame(maxWidth: .infinity).padding(.top, 80)
                    }
                    if let err = model.lastError {
                        Text(err).font(.footnote).foregroundStyle(Color.bad).padding(.horizontal, 4)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 24)
            }
            .background(Color.bg)
            .refreshable { await model.refreshAll() }
            .toolbar(.hidden, for: .navigationBar)
        }
    }

    private var header: some View {
        let s = model.status
        let age = s?.date.map { Date().timeIntervalSince($0) } ?? .infinity
        let health: (String, Color) = s?.time == nil ? ("No reading yet", .muted)
            : age < 240 ? ("Live", .batt) : age < 900 ? ("\(Int(age / 60)) min ago", .solar)
            : age < 5400 ? ("\(Int(age / 60)) min ago", .bad) : ("Offline", .bad)
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Home battery").font(.system(size: 26, weight: .bold))
                Text(updatedText(s, age: age)).font(.footnote).foregroundStyle(Color.text2)
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    Chip(text: health.0, color: health.1, dot: true)
                    if let p = s?.import_period, let name = Tariff.period[p] { Chip(text: name) }
                    if let m = s?.mode { Chip(text: "\(m) mode") }
                    if s?.dry_run == true { Chip(text: "Dry run", color: .solar) }
                }
            }
        }
        .padding(.horizontal, 4)
        .padding(.top, 8)
    }

    private func updatedText(_ s: Status?, age: TimeInterval) -> String {
        guard let d = s?.date else { return "Waiting for the Mac" }
        if age < 5400 { return "Updated " + Fmt.time(d) }
        return "Last reading " + d.formatted(.dateTime.weekday(.abbreviated).hour().minute())
    }
}

// MARK: - the house with its four readings

struct HeroView: View {
    let s: Status

    var body: some View {
        let batt = s.batt ?? 0, grid = s.grid ?? 0
        let bState: (String, Color?) = batt < -60 ? ("Charging", .batt) : batt > 60 ? ("Discharging", .solar) : ("Idle", nil)
        let gState: (String, Color?) = grid < -60 ? ("Exporting", .grid) : grid > 60 ? ("Importing", .solar) : ("Idle", nil)
        VStack(spacing: 4) {
            HStack(alignment: .top, spacing: 12) {
                Callout(title: "Solar", value: Fmt.kw(s.pv), color: .solar)
                Callout(title: "House", value: Fmt.kw(s.load), color: .house)
            }
            HouseView(pv: s.pv ?? 0, load: s.load ?? 0, batt: batt, grid: grid)
                .aspectRatio(282.0 / 179.0, contentMode: .fit)
                .mask {
                    // fade the ground plane out at the edges instead of a hard rectangle
                    LinearGradient(stops: [.init(color: .clear, location: 0), .init(color: .black, location: 0.1),
                                           .init(color: .black, location: 0.9), .init(color: .clear, location: 1)],
                                   startPoint: .leading, endPoint: .trailing)
                        .mask(LinearGradient(stops: [.init(color: .black, location: 0.75), .init(color: .clear, location: 1)],
                                             startPoint: .top, endPoint: .bottom))
                }
                .padding(.horizontal, -8)
            HStack(alignment: .top, spacing: 12) {
                Callout(title: "Battery", badge: "\(Int((s.soc ?? 0).rounded()))%", value: Fmt.kw(batt), color: .batt, state: bState)
                Callout(title: "Grid", value: Fmt.kw(grid), color: .grid, state: gState)
            }
        }
        .background(alignment: .top) {
            // a soft sun glow that fades out inside its own frame (no visible edges)
            RadialGradient(colors: [Color.solar.opacity((s.pv ?? 0) < 30 ? 0.03 : 0.12), .clear],
                           center: UnitPoint(x: 0.35, y: 0.45), startRadius: 0, endRadius: 130)
                .frame(height: 340).offset(y: -40).allowsHitTesting(false)
        }
        .accessibilityElement(children: .combine)
    }
}

struct Callout: View {
    let title: String
    var badge: String? = nil
    let value: String
    let color: Color
    var state: (String, Color?)? = nil

    var body: some View {
        HStack(spacing: 10) {
            RoundedRectangle(cornerRadius: 1).fill(color).frame(width: 2)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 4) {
                    Text(title).foregroundStyle(Color.text2)
                    if let badge { Text(badge).fontWeight(.semibold) }
                }
                .font(.subheadline)
                Value(value: value, unit: "kW")
                if let state {
                    Text(state.0)
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(state.1 ?? .muted)
                        .padding(.horizontal, 8).padding(.vertical, 1)
                        .overlay(RoundedRectangle(cornerRadius: 6).stroke(state.1 ?? .muted))
                        .padding(.top, 4)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
    }
}

// MARK: - today's plan

struct PlanCard: View {
    let s: Status
    let controls: PlanControls?

    var body: some View {
        let w = window
        Card {
            HStack(spacing: 10) {
                Image(systemName: "calendar").foregroundStyle(Color.solar).font(.title3)
                SectionTitle(text: "Today's plan")
                planTag
                Spacer()
            }
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 10) {
                    Text(w.time).font(.system(size: 17, weight: .semibold))
                    Tag(text: w.label, color: w.color)
                }
                Text(w.text).font(.subheadline).foregroundStyle(Color.text2)
                Timeline(minutes: s.minutes).padding(.top, 6)
            }
            .padding(14)
            .background(Color.inset, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .padding(.top, 14)
        }
    }

    @ViewBuilder private var planTag: some View {
        if controls?.hold_until != nil { Tag(text: "Hands off", color: .solar) }
        else if controls?.skip_buy == true || controls?.target != nil { Tag(text: "Changed today", color: .solar) }
        else { Tag(text: "Automatic", color: .batt) }
    }

    private var window: (time: String, label: String, color: Color, text: String) {
        let m = s.minutes, kwh = s.plan_kwh ?? 0, target = s.targetPct
        var w: (String, String, Color, String)
        switch m {
        case ..<600: w = ("Until 10:00", "Self-use", .muted, "The battery runs the house until the 10am charge window.")
        case ..<840:
            let t = controls?.skip_buy == true ? "Grid buying is off today, so solar only."
                : kwh > 0 ? String(format: "Buying %.1f kWh at 11c before 2pm; solar fills the rest.", kwh)
                : "Solar only, no grid buying needed."
            w = ("10:00–14:00", "Charge", .batt, t)
        case ..<1020: w = ("14:00–17:00", "Solar top-up", .solar, "Solar fills the battery before the 5pm export.")
        case ..<1260:
            let t = (s.soc ?? 0) <= Double(target + 1) ? "The battery runs the house; it is at the \(target)% target."
                : s.mode == "Custom" && (s.pout ?? 0) > 0 ? "Exporting up to \(Fmt.kw(s.pout, 1)) kW at 28c to reach \(target)% at 9pm."
                : "Aiming for \(target)% at 9pm."
            w = ("17:00–21:00", "Export", .grid, t)
        default: w = ("21:00–10:00", "Self-use", .muted, "The battery runs the house overnight.")
        }
        if let h = controls?.hold_until { w.3 = "Hands off until \(Fmt.clock(h)). " + w.3 }
        return w
    }
}

struct Timeline: View {
    let minutes: Int
    private let parts: [(Double, Color)] = [(600, Color(hex: 0x3A3F48)), (240, .batt), (180, .solar), (240, .grid), (180, Color(hex: 0x3A3F48))]

    var body: some View {
        VStack(spacing: 8) {
            GeometryReader { geo in
                let w = geo.size.width
                ZStack(alignment: .leading) {
                    HStack(spacing: 3) {
                        ForEach(parts.indices, id: \.self) { i in
                            RoundedRectangle(cornerRadius: 3).fill(parts[i].1)
                                .frame(width: max(w * parts[i].0 / 1440 - 3, 0))
                        }
                    }
                    .frame(height: 6)
                    RoundedRectangle(cornerRadius: 1).fill(Color.text1)
                        .frame(width: 2, height: 16)
                        .offset(x: w * Double(minutes) / 1440 - 1)
                }
            }
            .frame(height: 16)
            HStack {
                Text("12am"); Spacer(); Text("6am"); Spacer(); Text("12pm"); Spacer(); Text("6pm"); Spacer(); Text("12am")
            }
            .font(.caption2).foregroundStyle(Color.muted)
        }
        .accessibilityHidden(true)
    }
}

// MARK: - battery

struct BatteryCard: View {
    let s: Status

    var body: some View {
        let soc = s.soc ?? 0, cap = s.capacity, target = s.targetPct
        let on = soc > 2 ? max(1, Int((soc / 10).rounded())) : 0
        Card {
            HStack(alignment: .center, spacing: 14) {
                ZStack {
                    RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Color.batt.opacity(0.14))
                    Image(systemName: "battery.75percent").foregroundStyle(Color.batt).font(.title3)
                }
                .frame(width: 44, height: 44)
                VStack(alignment: .leading, spacing: 0) {
                    Value(value: "\(Int(soc.rounded()))", unit: "%")
                    Text(String(format: "%.1f of %.0f kWh", soc / 100 * cap, cap)).font(.footnote).foregroundStyle(Color.text2)
                }
                Spacer()
                HStack(spacing: 7) {
                    ForEach(0..<10, id: \.self) { i in
                        RoundedRectangle(cornerRadius: 6)
                            .fill(i < on ? (soc <= Double(target) ? Color.solar : Color.batt) : Color(hex: 0x2C3138))
                            .frame(width: 8, height: 26)
                    }
                }
                .accessibilityHidden(true)
            }
            Divider().overlay(Color.line).padding(.vertical, 14)
            HStack(alignment: .top) {
                Stat(label: "9pm target", value: "\(target)%")
                Stat(label: "Can sell tonight", value: s.minutes < 1260 ? String(format: "%.1f kWh", max(0, (soc - Double(target)) / 100 * cap)) : "Done today")
                Stat(label: "Charge / export", value: "\(Fmt.kw(s.pin, 1)) / \(Fmt.kw(s.pout, 1)) kW")
            }
        }
    }
}

struct Stat: View {
    let label: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.footnote).foregroundStyle(Color.text2)
            Text(value).font(.system(size: 17, weight: .semibold)).monospacedDigit()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

// MARK: - car and activity

struct CarCard: View {
    let car: CarAdvice

    var body: some View {
        Card {
            HStack(spacing: 14) {
                ZStack {
                    RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Color.batt.opacity(0.14))
                    Image(systemName: "car.fill").foregroundStyle(Color.batt)
                }
                .frame(width: 44, height: 44)
                VStack(alignment: .leading, spacing: 4) {
                    Text((car.amps ?? 0) > 0 ? "Tesla: charge up to \(Int(car.amps!)) A" : "Tesla: do not charge now").font(.headline)
                    Text(((car.car_amps ?? 0) >= 5 ? "Drawing about \(Int(car.car_amps!)) A. " : "Not charging. ") + (car.reason ?? ""))
                        .font(.footnote).foregroundStyle(Color.text2)
                }
            }
        }
    }
}

struct ActivityCard: View {
    let events: [String]

    var body: some View {
        Card {
            SectionTitle(text: "Activity")
            if events.isEmpty {
                Text("No activity yet today.").font(.subheadline).foregroundStyle(Color.text2).padding(.top, 10)
            }
            ForEach(Array(events.prefix(12).enumerated()), id: \.offset) { i, e in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(e.count >= 16 ? String(e.dropFirst(11).prefix(5)) : "")
                        .font(.caption.weight(.semibold)).foregroundStyle(Color.grid).monospacedDigit()
                    Text(Self.clean(e)).font(.subheadline).foregroundStyle(Color(hex: 0xC9CED5))
                }
                .padding(.vertical, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .overlay(alignment: .bottom) { if i < min(events.count, 12) - 1 { Rectangle().fill(Color.line).frame(height: 1) } }
            }
        }
    }

    static func clean(_ e: String) -> String {
        var t = e.count > 20 ? String(e.dropFirst(20)) : e
        if t.hasPrefix("NOTIFY ") { t.removeFirst(7) }
        if t.hasPrefix("SET ") { t = "Changed " + t.dropFirst(4) }
        return t
    }
}
