import Foundation
import Observation

@MainActor
@Observable
final class AppModel {
    var pairing: Pairing? = PairingStore.load()
    var status: Status?
    var controls: PlanControls?
    var carSetting: CarSetting?
    var days: [DayRow] = []
    var samples: [Sample] = []
    var dayOffset = 0 // 0 = today, -1 = yesterday, ...
    var loadingDay = false
    var lastError: String?
    var lastRefresh: Date?

    private var api: API? { pairing.map(API.init) }

    init() {
        #if DEBUG
        // Simulator testing: SIMCTL_CHILD_SB_PAIR_LINK=<pairing link> xcrun simctl launch ...
        if pairing == nil, let link = ProcessInfo.processInfo.environment["SB_PAIR_LINK"], let p = Pairing.parse(link) {
            pairing = p
        }
        #endif
    }

    func connect(_ p: Pairing) async throws {
        _ = try await API(pairing: p).status() // proves the code before keeping it
        PairingStore.save(p)
        pairing = p
        await refreshAll()
    }

    func disconnect() {
        PairingStore.save(nil)
        pairing = nil
        status = nil; controls = nil; days = []; samples = []
    }

    /// Live reading and today's plan (every 30 s while the app is open).
    func refresh() async {
        guard let api else { return }
        do {
            async let s = api.status()
            async let c = api.controls()
            async let car = api.car()
            status = try await s
            controls = try await c
            carSetting = try? await car
            lastError = nil
            lastRefresh = Date()
        } catch {
            lastError = error.localizedDescription
        }
    }

    func refreshAll() async {
        await refresh()
        await loadDay()
        await loadDays()
    }

    func loadDays() async {
        guard let api else { return }
        if let d = try? await api.days(30) { days = d }
    }

    var dayStart: Date {
        Calendar.current.date(byAdding: .day, value: dayOffset, to: Calendar.current.startOfDay(for: Date()))!
    }
    var dayEnd: Date { Calendar.current.date(byAdding: .day, value: 1, to: dayStart)! }

    func loadDay() async {
        guard let api else { return }
        loadingDay = true
        defer { loadingDay = false }
        if let rows = try? await api.samples(from: dayStart, to: dayEnd) { samples = rows }
    }

    func shiftDay(_ by: Int) async {
        let next = min(dayOffset + by, 0)
        guard next != dayOffset else { return }
        dayOffset = next
        samples = []
        await loadDay()
    }

    /// Today's controls only (a plan left for another day no longer applies).
    var todaysControls: PlanControls? {
        guard let c = controls, c.day == (status?.day ?? Fmt.isoDay(Date())) else { return nil }
        return c
    }

    func setCar(home: Bool?) async throws {
        guard let api else { return }
        carSetting = try await api.setCar(home: home)
    }

    func saveControls(_ c: PlanControls) async throws {
        guard let api else { return }
        var body = c
        body.day = status?.day ?? Fmt.isoDay(Date())
        body.rev = nil
        controls = try await api.setControls(body)
    }
}
