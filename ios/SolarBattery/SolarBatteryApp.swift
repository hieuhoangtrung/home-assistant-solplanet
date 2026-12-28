import SwiftUI

@main
struct SolarBatteryApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .preferredColorScheme(.dark)
                .tint(.solar)
        }
    }
}

struct RootView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.scenePhase) private var phase
    @State private var tab = RootView.initialTab

    var body: some View {
        Group {
            if model.pairing == nil {
                PairView()
            } else {
                TabView(selection: $tab) {
                    NowView().tabItem { Label("Now", systemImage: "house.fill") }.tag(0)
                    HistoryView().tabItem { Label("History", systemImage: "chart.xyaxis.line") }.tag(1)
                    PlanView().tabItem { Label("Plan", systemImage: "slider.horizontal.3") }.tag(2)
                    SettingsView().tabItem { Label("Settings", systemImage: "gearshape") }.tag(3)
                }
                // Refresh every 30 s while the app is on screen; the task stops when it goes to the background.
                .task(id: phase) {
                    guard phase == .active else { return }
                    await model.refreshAll()
                    while !Task.isCancelled {
                        try? await Task.sleep(for: .seconds(30))
                        if Task.isCancelled { break }
                        await model.refresh()
                        if model.dayOffset == 0 { await model.loadDay() }
                    }
                }
            }
        }
        .background(Color.bg.ignoresSafeArea())
    }
}

extension RootView {
    static var initialTab: Int {
        #if DEBUG
        return Int(ProcessInfo.processInfo.environment["SB_TAB"] ?? "") ?? 0 // simulator screenshots
        #else
        return 0
        #endif
    }
}
