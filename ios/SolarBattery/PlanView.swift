import SwiftUI

/// Today's plan: the Mac controller collects these with its next sync, checks them again and applies them.
/// Everything goes back to automatic at midnight.
struct PlanView: View {
    @Environment(AppModel.self) private var model
    @State private var target: Int? = nil        // nil = automatic
    @State private var skipBuy = false
    @State private var holdIndex = 0
    @State private var holdOptions: [(String, String?)] = [("Off", nil)]
    @State private var dirty = false
    @State private var saving = false
    @State private var message: String?
    @State private var loadedRev: Double? = -1

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    HStack {
                        Text("Today's plan").font(.system(size: 26, weight: .bold))
                        Spacer()
                        Tag(text: changedToday ? "Changed today" : "Automatic", color: changedToday ? .solar : .batt)
                    }
                    .padding(.horizontal, 4).padding(.top, 8)
                    targetCard
                    buyCard
                    holdCard
                    actions
                    CarHomeCard().padding(.top, 8)
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 24)
            }
            .background(Color.bg)
            .toolbar(.hidden, for: .navigationBar)
            .onAppear(perform: fillIfNeeded)
            .onChange(of: model.controls) { fillIfNeeded() }
        }
    }

    private var status: Status? { model.status }
    private var autoTarget: Int { status?.controls?.target == nil ? (status?.targetPct ?? 30) : 30 }
    private var shownTarget: Int { target ?? autoTarget }
    private var changedToday: Bool {
        guard let c = model.todaysControls else { return false }
        return c.skip_buy == true || c.target != nil || (c.hold_until.map { $0 > Self.nowHM() } ?? false)
    }

    // MARK: cards

    private var targetCard: some View {
        Card {
            HStack {
                SectionTitle(text: "Keep at 9pm")
                Spacer()
                Button("Automatic") { edit { target = nil } }.disabled(target == nil).font(.subheadline.weight(.semibold))
            }
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 2) {
                    Text("\(shownTarget)").font(.system(size: 64, weight: .bold)).monospacedDigit()
                    Text("%").font(.system(size: 28, weight: .semibold)).foregroundStyle(Color.text2)
                }
                Text(target == nil ? "Automatic" : "Your setting").foregroundStyle(Color.text2)
            }
            .padding(.top, 4)
            Slider(value: Binding(get: { Double(shownTarget) }, set: { v in edit { target = Int(v.rounded()) } }), in: 15...90, step: 1)
                .tint(.solar)
                .padding(.top, 10)
                .accessibilityLabel("Battery to keep at 9pm")
                .accessibilityValue("\(shownTarget) percent")
            HStack { Text("15%"); Spacer(); Text("Sell more"); Spacer(); Text("Keep more"); Spacer(); Text("90%") }
                .font(.caption).foregroundStyle(Color.muted).padding(.top, 6)
            Text(giveText).font(.footnote).foregroundStyle(Color.text2).padding(.top, 10)
        }
    }

    private var giveText: String {
        let m = status?.minutes ?? 0, soc = status?.soc ?? 100, cap = status?.capacity ?? 50
        let start = m >= 1020 ? soc : 100, give = max((start - Double(shownTarget)) / 100 * cap, 0)
        if m >= 1260 { return "Tonight's export window is over." }
        if give < 0.5 { return "The battery keeps its charge for tonight (no export)." }
        return "\(m >= 1020 ? "From now" : "If full at 5pm"), the battery gives up to \(Int(give.rounded())) kWh by 9pm."
    }

    private var buyCard: some View {
        Card {
            SectionTitle(text: "Grid buying, 10am–2pm")
            Picker("Grid buying", selection: Binding(get: { skipBuy }, set: { v in edit { skipBuy = v } })) {
                Text("Automatic").tag(false)
                Text("Solar only").tag(true)
            }
            .pickerStyle(.segmented)
            .padding(.top, 14)
            Text(skipBuy ? "Solar only today. On a cloudy day the battery may not be full by 5pm."
                 : "Buys only the gap solar will not fill by 5pm, as late as possible, at 11c.")
                .font(.footnote).foregroundStyle(Color.text2).padding(.top, 10)
        }
    }

    private var holdCard: some View {
        Card {
            SectionTitle(text: "Hands off")
            HStack {
                Button { edit { holdIndex -= 1 } } label: { Image(systemName: "minus").frame(width: 64, height: 56) }
                    .disabled(holdIndex == 0).accessibilityLabel("Shorter")
                Text(holdOptions[min(holdIndex, holdOptions.count - 1)].0)
                    .font(.system(size: 18, weight: .semibold)).frame(maxWidth: .infinity)
                Button { edit { holdIndex += 1 } } label: { Image(systemName: "plus").frame(width: 64, height: 56) }
                    .disabled(holdIndex >= holdOptions.count - 1).accessibilityLabel("Longer")
            }
            .foregroundStyle(Color(hex: 0xD7DBE0))
            .background(Color.raise, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .padding(.top, 14)
            Text("The controller changes nothing (except the main switch guard) until then.")
                .font(.footnote).foregroundStyle(Color.text2).padding(.top, 10)
        }
    }

    private var actions: some View {
        VStack(spacing: 12) {
            HStack(spacing: 0) {
                Button { save(PlanControls()) } label: { Text("Back to automatic").frame(maxWidth: .infinity, minHeight: 56) }
                    .foregroundStyle(Color(hex: 0xD7DBE0))
                    .background(Color(hex: 0x1B1F25))
                Button { save(current) } label: { Text("Save for today").fontWeight(.bold).frame(maxWidth: .infinity, minHeight: 56) }
                    .foregroundStyle(Color(hex: 0x1A1206))
                    .background(Color.solar)
            }
            .font(.system(size: 15, weight: .semibold))
            .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).stroke(Color.line))
            .disabled(saving)
            .padding(.top, 4)
            Text(stateText).font(.footnote).foregroundStyle(applied ? Color.batt : Color.text2).multilineTextAlignment(.center)
        }
    }

    // MARK: state

    private var current: PlanControls {
        var c = PlanControls()
        if skipBuy { c.skip_buy = true }
        c.target = target
        c.hold_until = holdOptions[min(holdIndex, holdOptions.count - 1)].1
        return c
    }

    private var applied: Bool {
        guard let c = model.todaysControls, !dirty, !c.isAutomatic else { return false }
        return status?.controls?.rev == c.rev
    }

    private var stateText: String {
        if let message { return message }
        let c = model.todaysControls
        let isApplied = c != nil && status?.controls?.rev == c?.rev
        if dirty { return "Not saved yet." }
        if c?.isAutomatic ?? true { return c == nil || isApplied ? "Automatic. Changes here last until midnight." : "Back to automatic. The Mac picks it up within a minute or two." }
        return isApplied ? "The Mac is following this. It goes back to automatic at midnight." : "Saved. The Mac picks it up within a minute or two."
    }

    private func edit(_ change: () -> Void) {
        change()
        holdIndex = min(max(holdIndex, 0), holdOptions.count - 1)
        dirty = true
        message = nil
    }

    private func fillIfNeeded() {
        let c = model.todaysControls
        guard !dirty, c?.rev != loadedRev else { return }
        loadedRev = c?.rev
        target = c?.target
        skipBuy = c?.skip_buy == true
        holdOptions = Self.holdOptions(existing: c?.hold_until)
        holdIndex = (c?.hold_until.map { $0 > Self.nowHM() } ?? false) ? 1 : 0
    }

    private func save(_ c: PlanControls) {
        saving = true
        Task {
            defer { saving = false }
            do {
                try await model.saveControls(c)
                dirty = false
                message = nil
                loadedRev = -1
                fillIfNeeded()
            } catch {
                message = "Could not save: \(error.localizedDescription)"
            }
        }
    }

    static func nowHM() -> String {
        let c = Calendar.current.dateComponents([.hour, .minute], from: Date())
        return String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
    }

    static func holdOptions(existing: String?) -> [(String, String?)] {
        let c = Calendar.current.dateComponents([.hour, .minute], from: Date())
        let mins = (c.hour ?? 0) * 60 + (c.minute ?? 0)
        var opts: [(String, String?)] = [("Off", nil)]
        if let e = existing, e > nowHM() { opts.append(("Until " + Fmt.clock(e), e)) }
        for (label, m) in [("For 1 hour", 60), ("For 2 hours", 120), ("For 4 hours", 240)] {
            let end = min(mins + m, 23 * 60 + 59)
            opts.append((label, String(format: "%02d:%02d", end / 60, end % 60)))
        }
        if mins < 21 * 60 { opts.append(("Until 9pm", "21:00")) }
        return opts
    }
}

/// The Tesla setting is separate from today's plan: it saves straight away and stays until changed.
struct CarHomeCard: View {
    @Environment(AppModel.self) private var model
    @State private var saving = false
    @State private var error: String?

    private enum Choice: Hashable { case auto, home, away }

    var body: some View {
        let home = model.carSetting?.home
        let choice: Choice = home == nil ? .auto : home! ? .home : .away
        let now = model.status?.car_home
        let applied = model.status?.car_home_auto == (home == nil) && (home == nil || now == home)
        Card {
            HStack(spacing: 10) {
                Image(systemName: "car.fill").foregroundStyle(Color.batt)
                SectionTitle(text: "Tesla")
                Spacer()
                if let now { Tag(text: now ? "At home now" : "Away now", color: now ? .batt : .muted) }
            }
            Picker("Tesla", selection: Binding(get: { choice }, set: { set($0) })) {
                Text("Automatic").tag(Choice.auto)
                Text("At home").tag(Choice.home)
                Text("Away").tag(Choice.away)
            }
            .pickerStyle(.segmented)
            .disabled(saving)
            .padding(.top, 14)
            Text(note(home) + (applied ? "" : " The Mac picks this up within a minute or two."))
                .font(.footnote).foregroundStyle(Color.text2).padding(.top, 10)
            if let error { Text(error).font(.footnote).foregroundStyle(Color.bad).padding(.top, 6) }
        }
    }

    private func note(_ home: Bool?) -> String {
        switch home {
        case nil: "Follows the weekly pattern: home Thursday to Sunday, away 8am–5pm Monday to Wednesday."
        case true?: "The Mac tells you how fast the car can charge while the home battery still gets full by 5pm. Set it back when the car leaves."
        case false?: "No Tesla advice, and a big load is not taken for the car."
        }
    }

    private func set(_ c: Choice) {
        saving = true
        error = nil
        Task {
            defer { saving = false }
            do { try await model.setCar(home: c == .auto ? nil : c == .home) }
            catch { self.error = "Could not save: \(error.localizedDescription)" }
        }
    }
}
