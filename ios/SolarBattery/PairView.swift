import SwiftUI
import UIKit

struct PairView: View {
    @Environment(AppModel.self) private var model
    @State private var text = ""
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Image(systemName: "bolt.batteryblock.fill").font(.system(size: 44)).foregroundStyle(Color.batt).padding(.top, 40)
                Text("Connect this iPhone").font(.system(size: 28, weight: .bold))
                Text("On the Mac, run this in the project folder. It copies a pairing link; paste it here (Universal Clipboard, AirDrop or a note to yourself).")
                    .foregroundStyle(Color.text2)
                Text("python3 mac_controller/solplanet_ctl.py --pair")
                    .font(.system(.footnote, design: .monospaced))
                    .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.inset, in: RoundedRectangle(cornerRadius: 12))
                    .textSelection(.enabled)
                SecureField("Pairing link", text: $text)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .padding(.horizontal, 14).frame(minHeight: 50)
                    .background(Color.inset, in: RoundedRectangle(cornerRadius: 14))
                    .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color.line2))
                HStack(spacing: 10) {
                    Button {
                        if let s = UIPasteboard.general.string { text = s; connect() }
                    } label: { Label("Paste and connect", systemImage: "doc.on.clipboard").frame(maxWidth: .infinity, minHeight: 50) }
                        .buttonStyle(.borderedProminent)
                        .foregroundStyle(Color(hex: 0x1A1206))
                    Button { connect() } label: { Text("Connect").frame(minWidth: 90, minHeight: 50) }
                        .buttonStyle(.bordered)
                        .disabled(text.isEmpty)
                }
                .disabled(busy)
                if busy { ProgressView() }
                if let error { Text(error).font(.footnote).foregroundStyle(Color.bad) }
                Text("The link is the key to your battery app. It is kept in this iPhone's Keychain and never shown again.")
                    .font(.footnote).foregroundStyle(Color.muted)
            }
            .padding(.horizontal, 20)
        }
        .background(Color.bg)
    }

    private func connect() {
        guard let p = Pairing.parse(text) else {
            error = "That is not a pairing link. It looks like https://…/#pair=…"
            return
        }
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                try await model.connect(p)
                text = ""
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

struct SettingsView: View {
    @Environment(AppModel.self) private var model
    @State private var confirm = false

    var body: some View {
        NavigationStack {
            List {
                Section("Connection") {
                    LabeledContent("Server", value: model.pairing?.base.host() ?? "–")
                    if let s = model.status?.synced {
                        LabeledContent("Mac last synced", value: Date(timeIntervalSince1970: s).formatted(date: .abbreviated, time: .shortened))
                    }
                    if let r = model.lastRefresh {
                        LabeledContent("This phone refreshed", value: Fmt.time(r))
                    }
                    Button("Disconnect this iPhone", role: .destructive) { confirm = true }
                }
                Section {
                    Text("Notifications need a paid Apple Developer account for a native app. Until then, keep the Home Screen web app for alerts.")
                        .font(.footnote).foregroundStyle(Color.text2)
                } header: { Text("Notifications") }
                Section("About") {
                    LabeledContent("Version", value: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "–")
                    Text("Reads what the Mac controller syncs to your Cloudflare Worker. Plan changes are checked again by the Mac before it applies them.")
                        .font(.footnote).foregroundStyle(Color.text2)
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color.bg)
            .navigationTitle("Settings")
            .confirmationDialog("Disconnect this iPhone?", isPresented: $confirm, titleVisibility: .visible) {
                Button("Disconnect", role: .destructive) { model.disconnect() }
            } message: {
                Text("You will need the pairing link again to reconnect.")
            }
        }
    }
}
