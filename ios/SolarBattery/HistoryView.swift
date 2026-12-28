import Charts
import SwiftUI

enum Series: String, CaseIterable, Identifiable {
    case solar = "Solar", house = "House", battery = "Battery", grid = "Grid"
    var id: String { rawValue }
    var color: Color {
        switch self { case .solar: .solar; case .house: .house; case .battery: .batt; case .grid: .grid }
    }
    func kw(_ s: Sample) -> Double {
        switch self { case .solar: s.pv / 1000; case .house: s.load / 1000; case .battery: s.batt / 1000; case .grid: s.grid / 1000 }
    }
    func tip(_ v: Double) -> String {
        switch self {
        case .solar, .house: rawValue
        case .battery: v >= 0 ? "Battery out" : "Battery in"
        case .grid: v >= 0 ? "Grid buying" : "Grid selling"
        }
    }
}

struct HistoryView: View {
    @Environment(AppModel.self) private var model
    @State private var hidden: Set<Series> = []
    @State private var selected: Date?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text("History").font(.system(size: 26, weight: .bold)).padding(.horizontal, 4).padding(.top, 8)
                    dayBar
                    tiles
                    powerCard
                    socCard
                    BillCard(day: billDay, isToday: model.dayOffset == 0)
                    DaysCard(days: model.days, selected: Fmt.isoDay(model.dayStart))
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 24)
            }
            .background(Color.bg)
            .refreshable { await model.loadDay(); await model.loadDays() }
            .toolbar(.hidden, for: .navigationBar)
        }
    }

    private var dayName: String {
        switch model.dayOffset {
        case 0: "Today"
        case -1: "Yesterday"
        default: model.dayStart.formatted(.dateTime.weekday(.abbreviated).day().month(.abbreviated))
        }
    }

    private var dayBar: some View {
        HStack(spacing: 8) {
            Button { Task { await model.shiftDay(-1) } } label: { Image(systemName: "chevron.left").frame(width: 44, height: 44) }
                .accessibilityLabel("Previous day")
            Text(dayName).font(.system(size: 16, weight: .semibold)).frame(maxWidth: .infinity)
                .overlay(alignment: .trailing) { if model.loadingDay { ProgressView().controlSize(.small) } }
            Button { Task { await model.shiftDay(1) } } label: { Image(systemName: "chevron.right").frame(width: 44, height: 44) }
                .disabled(model.dayOffset >= 0)
                .accessibilityLabel("Next day")
        }
        .foregroundStyle(Color(hex: 0xD7DBE0))
        .padding(4)
        .background(Color(hex: 0x1B1F25), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line))
    }

    private var tiles: some View {
        let e = Energy(model.samples), has = !model.samples.isEmpty
        let items: [(String, Double, String, Color)] = [
            ("Solar", e.solar, "sun.max", .solar), ("House", e.house, "house", .house),
            ("Charged", e.charged, "battery.100percent.bolt", .batt), ("Discharged", e.discharged, "battery.25percent", .batt),
            ("Bought", e.bought, "arrow.down.to.line", .grid), ("Sold", e.sold, "arrow.up.to.line", .grid),
        ]
        return LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
            ForEach(items, id: \.0) { name, v, icon, color in
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(name).font(.footnote).foregroundStyle(Color.text2)
                        Spacer()
                        Image(systemName: icon).foregroundStyle(color).font(.footnote)
                    }
                    Value(value: has ? String(format: "%.1f", v) : "--", unit: "kWh", size: 24)
                }
                .padding(.horizontal, 16).padding(.vertical, 14)
                .background(Color.card, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).stroke(Color.line))
                .accessibilityElement(children: .combine)
            }
        }
    }

    private var selectedSample: Sample? {
        guard let selected else { return nil }
        return model.samples.min { abs($0.date.timeIntervalSince(selected)) < abs($1.date.timeIntervalSince(selected)) }
    }

    private var powerCard: some View {
        Card {
            HStack {
                SectionTitle(text: "Power")
                Spacer()
                Text("kW · drag across the chart").font(.caption).foregroundStyle(Color.muted)
            }
            if model.samples.isEmpty {
                empty
            } else {
                Chart {
                    ForEach(Series.allCases.filter { !hidden.contains($0) }) { s in
                        ForEach(model.samples) { r in
                            LineMark(x: .value("Time", r.date), y: .value("kW", s.kw(r)), series: .value("Series", s.rawValue))
                                .foregroundStyle(s.color)
                                .lineStyle(StrokeStyle(lineWidth: 1.6))
                                .interpolationMethod(.monotone)
                        }
                    }
                    if !hidden.contains(.solar) {
                        ForEach(model.samples) { r in
                            AreaMark(x: .value("Time", r.date), y: .value("kW", r.pv / 1000))
                                .foregroundStyle(LinearGradient(colors: [Color.solar.opacity(0.28), Color.solar.opacity(0)], startPoint: .top, endPoint: .bottom))
                                .interpolationMethod(.monotone)
                        }
                    }
                    RuleMark(y: .value("Zero", 0)).foregroundStyle(Color.white.opacity(0.18)).lineStyle(StrokeStyle(lineWidth: 1))
                    if let r = selectedSample {
                        RuleMark(x: .value("Selected", r.date))
                            .foregroundStyle(Color.white.opacity(0.35))
                            .annotation(position: .top, spacing: 4, overflowResolution: .init(x: .fit(to: .chart), y: .disabled)) {
                                Tip(sample: r, hidden: hidden)
                            }
                    }
                }
                .chartXScale(domain: model.dayStart...model.dayEnd)
                .chartXAxis { AxisMarks(values: .stride(by: .hour, count: 6)) { AxisGridLine().foregroundStyle(Color.line); AxisValueLabel(format: .dateTime.hour()) } }
                .chartYAxis { AxisMarks(position: .leading) { AxisGridLine().foregroundStyle(Color.line); AxisValueLabel() } }
                .chartXSelection(value: $selected)
                .frame(height: 240)
                .padding(.top, 34)
                .accessibilityLabel("Solar, house, battery and grid power, \(dayName)")
            }
            HStack(spacing: 8) {
                ForEach(Series.allCases) { s in
                    Button {
                        if hidden.contains(s) { hidden.remove(s) } else { hidden.insert(s) }
                    } label: {
                        HStack(spacing: 6) { Circle().fill(s.color).frame(width: 10, height: 10); Text(s.rawValue) }
                            .font(.footnote).padding(.horizontal, 10).frame(height: 34)
                            .background(Color(hex: 0x20242A), in: Capsule())
                            .overlay(Capsule().stroke(Color.line))
                            .opacity(hidden.contains(s) ? 0.45 : 1)
                    }
                    .buttonStyle(.plain)
                    .accessibilityValue(hidden.contains(s) ? "hidden" : "shown")
                }
            }
            .padding(.top, 12)
            Text("Above zero: battery giving power, grid buying. Below zero: battery charging, selling to the grid.")
                .font(.footnote).foregroundStyle(Color.text2).padding(.top, 10)
        }
    }

    private var socCard: some View {
        let target = model.dayOffset == 0 ? model.status?.targetPct : nil
        return Card {
            HStack {
                SectionTitle(text: "Battery charge")
                Spacer()
                if let target { Text("9pm target \(target)%").font(.caption).foregroundStyle(Color.solar) }
            }
            if model.samples.isEmpty {
                empty
            } else {
                Chart {
                    ForEach(model.samples) { r in
                        AreaMark(x: .value("Time", r.date), y: .value("%", r.soc))
                            .foregroundStyle(LinearGradient(colors: [Color.batt.opacity(0.3), Color.batt.opacity(0)], startPoint: .top, endPoint: .bottom))
                        LineMark(x: .value("Time", r.date), y: .value("%", r.soc)).foregroundStyle(Color.batt).lineStyle(StrokeStyle(lineWidth: 1.8))
                    }
                    if let target {
                        RuleMark(y: .value("Target", target)).foregroundStyle(Color.solar.opacity(0.8)).lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4]))
                    }
                }
                .chartXScale(domain: model.dayStart...model.dayEnd)
                .chartYScale(domain: 0...100)
                .chartXAxis { AxisMarks(values: .stride(by: .hour, count: 6)) { AxisGridLine().foregroundStyle(Color.line); AxisValueLabel(format: .dateTime.hour()) } }
                .chartYAxis { AxisMarks(position: .leading, values: [0, 50, 100]) { v in AxisGridLine().foregroundStyle(Color.line); AxisValueLabel("\(v.as(Int.self) ?? 0)%") } }
                .frame(height: 130)
                .padding(.top, 12)
                .accessibilityLabel("Battery charge, \(dayName)")
            }
        }
    }

    private var empty: some View {
        Text("No readings for this day.").font(.subheadline).foregroundStyle(Color.muted)
            .frame(maxWidth: .infinity).padding(.vertical, 40)
    }

    private var billDay: DayRow? {
        let key = Fmt.isoDay(model.dayStart)
        if model.dayOffset == 0, let s = model.status, s.totals != nil {
            return DayRow(day: key, totals: s.totals, money: s.money, partial: s.partial, soc: s.soc)
        }
        return model.days.first { $0.day == key }
    }
}

struct Tip: View {
    let sample: Sample
    let hidden: Set<Series>

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(Fmt.time(sample.date)).font(.caption.weight(.semibold))
            ForEach(Series.allCases.filter { !hidden.contains($0) }) { s in
                let v = s.kw(sample)
                HStack(spacing: 6) {
                    Circle().fill(s.color).frame(width: 7, height: 7)
                    Text(s.tip(v))
                    Spacer(minLength: 10)
                    Text(String(format: "%.2f kW", abs(v))).fontWeight(.semibold)
                }
            }
            HStack { Text("Battery"); Spacer(minLength: 10); Text("\(Int(sample.soc.rounded()))%").fontWeight(.semibold) }
        }
        .font(.caption2)
        .padding(10)
        .frame(width: 170)
        .background(Color(hex: 0x282C33, opacity: 0.97), in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.line2))
    }
}

// MARK: - money

struct BillCard: View {
    let day: DayRow?
    let isToday: Bool

    var body: some View {
        Card {
            SectionTitle(text: isToday ? "Today's bill" : "Bill")
            if let d = day, let money = d.money, let net = money.net {
                let t = d.totals ?? [:]
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(Fmt.money(net)).font(.system(size: 40, weight: .bold)).foregroundStyle(net < 0 ? Color.batt : Color.text1)
                    Text(net < 0 ? "credit" : "cost").foregroundStyle(Color.text2)
                }
                .padding(.top, 10)
                Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 10) {
                    ForEach(rows(t), id: \.0) { label, q, rate, plus in
                        GridRow {
                            Text(label).foregroundStyle(Color(hex: 0xC9CED5))
                            Text(String(format: "%.1f kWh", q)).foregroundStyle(Color.muted).font(.footnote).gridColumnAlignment(.trailing)
                            Text((plus ? "+" : "−") + Fmt.money(q * rate)).fontWeight(.semibold)
                                .foregroundStyle(plus ? Color.batt : Color.text1).gridColumnAlignment(.trailing)
                        }
                    }
                    GridRow {
                        Text("Supply charge").foregroundStyle(Color(hex: 0xC9CED5))
                        Text("")
                        Text("−" + Fmt.money(money.supply ?? 0)).fontWeight(.semibold)
                    }
                }
                .font(.subheadline)
                .padding(.top, 14)
                Text((d.partial == true ? "Counted only while the controller was running. " : "") + "Public holidays are treated as normal weekdays.")
                    .font(.footnote).foregroundStyle(Color.text2).padding(.top, 12)
            } else {
                Text("No bill for this day.").font(.subheadline).foregroundStyle(Color.text2).padding(.top, 10)
            }
        }
    }

    private func rows(_ t: [String: Double]) -> [(String, Double, Double, Bool)] {
        let all: [(String, String, Bool)] = [
            ("Sold 5–9pm at 28c", "fit_evening", true), ("Sold other times at 3c", "fit_other", true),
            ("Bought at 11c", "shoulder", false), ("Bought at 32c", "offpeak", false), ("Bought at 41.9c", "peak", false),
        ]
        return all.enumerated().compactMap { i, r in
            let q = t[r.1] ?? 0
            return i < 3 || q >= 0.05 ? (r.0, q, Tariff.rate[r.1] ?? 0, r.2) : nil
        }
    }
}

struct DaysCard: View {
    let days: [DayRow]
    let selected: String

    var body: some View {
        let list = Array(days.prefix(14).reversed())
        let total = list.reduce(0) { $0 + ($1.money?.net ?? 0) }
        Card {
            HStack {
                SectionTitle(text: "Last 14 days")
                Spacer()
                if !list.isEmpty {
                    Text(Fmt.money(total) + (total < 0 ? " credit" : " cost")).font(.subheadline.weight(.semibold))
                        .foregroundStyle(total < 0 ? Color.batt : Color.text1)
                }
            }
            if list.isEmpty {
                Text("No days yet.").font(.subheadline).foregroundStyle(Color.muted).frame(maxWidth: .infinity).padding(.vertical, 30)
            } else {
                Chart(list) { d in
                    let v = d.money?.net ?? 0
                    BarMark(x: .value("Day", d.date, unit: .day), y: .value("Net", -v), width: .ratio(0.6))
                        .foregroundStyle(v < 0 ? (d.day == selected ? Color.batt : Color(hex: 0x2F7A55)) : (d.day == selected ? Color(hex: 0x9CA3AF) : Color(hex: 0x6B7280)))
                        .clipShape(RoundedRectangle(cornerRadius: 4))
                        .accessibilityLabel(d.date.formatted(.dateTime.day().month(.abbreviated)))
                        .accessibilityValue(Fmt.money(v) + (v < 0 ? " credit" : " cost"))
                }
                .chartYAxis { AxisMarks(position: .leading) { v in AxisGridLine().foregroundStyle(Color.line); AxisValueLabel { Text(Fmt.money(v.as(Double.self) ?? 0)) } } }
                .chartXAxis { AxisMarks(values: .stride(by: .day, count: 3)) { AxisValueLabel(format: .dateTime.day().month(.abbreviated)) } }
                .frame(height: 140)
                .padding(.top, 12)
                Text("Up is a credit (you earned), down is a cost.").font(.footnote).foregroundStyle(Color.text2).padding(.top, 8)
            }
        }
    }
}
