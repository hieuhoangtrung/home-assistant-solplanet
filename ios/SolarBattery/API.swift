import Foundation
import Security

/// The Worker address and the app token, taken from the pairing link `https://<worker>/#pair=<code>`
/// that `python3 mac_controller/solplanet_ctl.py --pair` copies.
struct Pairing: Codable, Equatable {
    var base: URL
    var token: String

    static func parse(_ text: String) -> Pairing? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let r = t.range(of: "#pair=") ?? t.range(of: "?pair=") ?? t.range(of: "&pair="),
              let url = URL(string: String(t[..<r.lowerBound])), url.scheme == "https", url.host != nil,
              var c = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        let code = String(t[r.upperBound...].prefix { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") })
        guard code.count >= 20 else { return nil }
        c.path = "/"; c.query = nil; c.fragment = nil
        guard let base = c.url else { return nil }
        return Pairing(base: base, token: code)
    }
}

enum APIError: LocalizedError {
    case unauthorized
    case http(Int, String)

    var errorDescription: String? {
        switch self {
        case .unauthorized: return "This phone is not connected: the pairing code was not accepted."
        case let .http(code, msg): return "The server answered \(code)\(msg.isEmpty ? "" : ": \(msg)")."
        }
    }
}

struct API {
    let pairing: Pairing

    private static let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.timeoutIntervalForRequest = 20
        return URLSession(configuration: c)
    }()

    private func request(_ path: String, query: [URLQueryItem] = [], method: String = "GET", body: Data? = nil) async throws -> Data {
        var c = URLComponents(url: pairing.base.appendingPathComponent("api/" + path), resolvingAgainstBaseURL: false)!
        if !query.isEmpty { c.queryItems = query }
        var req = URLRequest(url: c.url!)
        req.httpMethod = method
        req.setValue("Bearer \(pairing.token)", forHTTPHeaderField: "Authorization")
        if let body {
            req.httpBody = body
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, resp) = try await Self.session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 { throw APIError.unauthorized }
        guard (200..<300).contains(code) else {
            let msg = (try? JSONDecoder().decode([String: String].self, from: data))?["error"] ?? ""
            throw APIError.http(code, msg)
        }
        return data
    }

    func status() async throws -> Status {
        try JSONDecoder().decode(Status.self, from: await request("status"))
    }

    func samples(from: Date, to: Date) async throws -> [Sample] {
        let q = [URLQueryItem(name: "from", value: String(Int(from.timeIntervalSince1970))),
                 URLQueryItem(name: "to", value: String(Int(to.timeIntervalSince1970)))]
        let rows = try JSONDecoder().decode([[Double?]].self, from: await request("samples", query: q))
        return rows.compactMap(Sample.init)
    }

    func days(_ n: Int = 30) async throws -> [DayRow] {
        try JSONDecoder().decode([DayRow].self, from: await request("days", query: [URLQueryItem(name: "n", value: String(n))]))
    }

    func controls() async throws -> PlanControls? {
        try JSONDecoder().decode(PlanControls?.self, from: await request("controls"))
    }

    func car() async throws -> CarSetting {
        try JSONDecoder().decode(CarSetting.self, from: await request("car"))
    }

    func setCar(home: Bool?) async throws -> CarSetting {
        let body = try JSONEncoder().encode(CarSetting(home: home))
        return try JSONDecoder().decode(CarSetting.self, from: await request("car", method: "PUT", body: body))
    }

    func setControls(_ c: PlanControls) async throws -> PlanControls? {
        let body = try JSONEncoder().encode(c)
        return try JSONDecoder().decode(PlanControls?.self, from: await request("controls", method: "PUT", body: body))
    }
}

/// The pairing lives in the Keychain (this device only), never in UserDefaults.
enum PairingStore {
    private static let service = "solar-battery.pairing"

    static func load() -> Pairing? {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecReturnData as String: true, kSecMatchLimit as String: kSecMatchLimitOne]
        var item: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &item) == errSecSuccess, let data = item as? Data else { return nil }
        return try? JSONDecoder().decode(Pairing.self, from: data)
    }

    static func save(_ p: Pairing?) {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service]
        SecItemDelete(q as CFDictionary)
        guard let p, let data = try? JSONEncoder().encode(p) else { return }
        var add = q
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(add as CFDictionary, nil)
    }
}
