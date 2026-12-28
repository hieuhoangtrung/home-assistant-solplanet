import SwiftUI

// Same tokens as the phone web app (cloud/public/index.html :root).
extension Color {
    init(hex: UInt32, opacity: Double = 1) {
        self.init(.sRGB, red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255, opacity: opacity)
    }
    static let bg = Color(hex: 0x0D0F12)
    static let card = Color(hex: 0x171A1F)
    static let card2 = Color(hex: 0x1E2228)
    static let inset = Color(hex: 0x111317)
    static let raise = Color(hex: 0x262B32)
    static let line = Color.white.opacity(0.07)
    static let line2 = Color.white.opacity(0.12)
    static let text1 = Color(hex: 0xF3F4F6)
    static let text2 = Color(hex: 0xA3A9B2)
    static let muted = Color(hex: 0x858C96)
    static let solar = Color(hex: 0xF6A623)
    static let house = Color(hex: 0xA78BFA)
    static let batt = Color(hex: 0x3DD68C)
    static let grid = Color(hex: 0x4DA3FF)
    static let bad = Color(hex: 0xF87171)
}

struct Card<Content: View>: View {
    var tint: Color? = nil
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 0) { content }
            .padding(18)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(tint.map { $0.opacity(0.08) } ?? Color.card, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).stroke(tint.map { $0.opacity(0.4) } ?? Color.line))
    }
}

struct Tag: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(.caption.weight(.semibold))
            .padding(.horizontal, 10).padding(.vertical, 3)
            .foregroundStyle(color)
            .background(color.opacity(0.15), in: Capsule())
    }
}

struct Chip: View {
    let text: String
    var color: Color? = nil
    var dot = false

    var body: some View {
        HStack(spacing: 6) {
            if dot { Circle().fill(color ?? .muted).frame(width: 8, height: 8) }
            Text(text)
        }
        .font(.footnote.weight(.medium))
        .padding(.horizontal, 12).frame(height: 28)
        .foregroundStyle(color ?? Color(hex: 0xD7DBE0))
        .background((color ?? .white).opacity(color == nil ? 0 : 0.14), in: Capsule())
        .background(Color.card, in: Capsule())
    }
}

/// A big number with a small unit, e.g. "1.49 kW".
struct Value: View {
    let value: String
    let unit: String
    var size: CGFloat = 30

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
            Text(value).font(.system(size: size, weight: .semibold)).monospacedDigit()
            Text(unit).font(.system(size: size * 0.47, weight: .medium)).foregroundStyle(Color.text2)
        }
    }
}

struct SectionTitle: View {
    let text: String
    var body: some View { Text(text).font(.headline) }
}
