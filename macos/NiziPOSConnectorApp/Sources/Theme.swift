import SwiftUI
import AppKit
import CoreImage

enum BrandTheme {
    static let red = Color(red: 239.0 / 255.0, green: 68.0 / 255.0, blue: 68.0 / 255.0)       // #EF4444
    static let redDark = Color(red: 220.0 / 255.0, green: 38.0 / 255.0, blue: 38.0 / 255.0)    // #DC2626
    static let redSoft = Color(red: 239.0 / 255.0, green: 68.0 / 255.0, blue: 68.0 / 255.0).opacity(0.12)
    static let green = Color(red: 34.0 / 255.0, green: 197.0 / 255.0, blue: 94.0 / 255.0)      // #22C55E
    static let amber = Color(red: 245.0 / 255.0, green: 158.0 / 255.0, blue: 11.0 / 255.0)     // #F59E0B
    static let cardCorner: CGFloat = 12
    static let controlCorner: CGFloat = 8
    static let spring = Animation.spring(response: 0.28, dampingFraction: 0.82)

    static func cardStroke(for scheme: ColorScheme) -> Color {
        scheme == .dark ? Color.white.opacity(0.14) : Color.black.opacity(0.12)
    }

    static func subtleFill(for scheme: ColorScheme) -> Color {
        scheme == .dark ? Color.white.opacity(0.08) : Color.black.opacity(0.06)
    }

    static func fieldFill(for scheme: ColorScheme) -> Color {
        Color(nsColor: .textBackgroundColor).opacity(scheme == .dark ? 0.68 : 0.92)
    }

    private static let ciContext = CIContext(options: nil)

    /// Loads the existing Nizi brand logo from bundled resources (`icon.icns` / `assets/icon.ico`).
    static let brandLogo: NSImage = {
        var candidates: [URL] = []
        if let icns = Bundle.main.url(forResource: "icon", withExtension: "icns") {
            candidates.append(icns)
        }
        let resourcesDir = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
        candidates.append(resourcesDir.appendingPathComponent("assets/icon.ico"))
        candidates.append(resourcesDir.appendingPathComponent("icon.icns"))

        if let execDir = Bundle.main.executableURL?.deletingLastPathComponent() {
            var dir = execDir
            for _ in 0..<6 {
                candidates.append(dir.appendingPathComponent("assets/icon.ico"))
                candidates.append(dir.appendingPathComponent("assets/icon.icns"))
                dir.deleteLastPathComponent()
            }
        }
        let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
        candidates.append(cwd.appendingPathComponent("assets/icon.ico"))

        for url in candidates where FileManager.default.fileExists(atPath: url.path) {
            if let img = NSImage(contentsOf: url) {
                return img
            }
        }
        return NSApp.applicationIconImage ?? NSImage(size: NSSize(width: 64, height: 64))
    }()

    /// Returns a menu-bar-sized Nizi logo matching Windows/Linux tray behavior (color when connected, monochrome when disconnected).
    static func menuBarLogo(connected: Bool, size: CGFloat = 18) -> NSImage {
        let targetSize = NSSize(width: size, height: size)
        let source = brandLogo
        if connected {
            let img = NSImage(size: targetSize)
            img.lockFocus()
            NSGraphicsContext.current?.imageInterpolation = .high
            source.draw(in: NSRect(origin: .zero, size: targetSize), from: .zero, operation: .sourceOver, fraction: 1.0)
            img.unlockFocus()
            img.isTemplate = false
            return img
        }

        // Disconnected state: desaturate the existing logo cleanly just like tray_app.py.
        guard let tiff = source.tiffRepresentation,
              let ciInput = CIImage(data: tiff),
              let filter = CIFilter(name: "CIColorControls") else {
            let img = NSImage(size: targetSize)
            img.lockFocus()
            source.draw(in: NSRect(origin: .zero, size: targetSize), from: .zero, operation: .sourceOver, fraction: 0.55)
            img.unlockFocus()
            img.isTemplate = false
            return img
        }
        filter.setValue(ciInput, forKey: kCIInputImageKey)
        filter.setValue(0.0, forKey: kCIInputSaturationKey)
        if let output = filter.outputImage,
           let cgImage = ciContext.createCGImage(output, from: ciInput.extent) {
            let gray = NSImage(cgImage: cgImage, size: targetSize)
            gray.isTemplate = false
            return gray
        }
        let fallback = NSImage(size: targetSize)
        fallback.isTemplate = false
        return fallback
    }
}

struct BrandLogoBadge: View {
    var size: CGFloat = 28

    var body: some View {
        Image(nsImage: BrandTheme.brandLogo)
            .resizable()
            .interpolation(.high)
            .aspectRatio(contentMode: .fit)
            .frame(width: size, height: size)
    }
}

enum AppearanceMode: String, CaseIterable, Identifiable {
    case auto
    case light
    case dark

    static let storageKey = "appearanceMode"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .auto: return "Auto"
        case .light: return "Light"
        case .dark: return "Dark"
        }
    }

    var iconName: String {
        switch self {
        case .auto: return "circle.lefthalf.filled"
        case .light: return "sun.max.fill"
        case .dark: return "moon.fill"
        }
    }

    var colorScheme: ColorScheme? {
        switch self {
        case .auto: return nil
        case .light: return .light
        case .dark: return .dark
        }
    }

    var nsAppearance: NSAppearance? {
        switch self {
        case .auto: return nil
        case .light: return NSAppearance(named: .aqua)
        case .dark: return NSAppearance(named: .darkAqua)
        }
    }

    var next: AppearanceMode {
        switch self {
        case .auto: return .dark
        case .dark: return .light
        case .light: return .auto
        }
    }

    @MainActor
    static func applyStoredAppearance() {
        let raw = UserDefaults.standard.string(forKey: storageKey) ?? AppearanceMode.auto.rawValue
        let mode = AppearanceMode(rawValue: raw) ?? .auto
        NSApp.appearance = mode.nsAppearance
    }
}

struct GroupedSurfaceCard<Content: View>: View {
    @Environment(\.colorScheme) private var colorScheme
    let padding: CGFloat
    @ViewBuilder let content: Content

    init(padding: CGFloat = 12, @ViewBuilder content: () -> Content) {
        self.padding = padding
        self.content = content()
    }

    var body: some View {
        content
            .padding(padding)
            .background(
                RoundedRectangle(cornerRadius: BrandTheme.cardCorner, style: .continuous)
                    .fill(Color(nsColor: .controlBackgroundColor).opacity(colorScheme == .dark ? 0.90 : 0.96))
            )
            .overlay(
                RoundedRectangle(cornerRadius: BrandTheme.cardCorner, style: .continuous)
                    .strokeBorder(BrandTheme.cardStroke(for: colorScheme), lineWidth: 1)
            )
    }
}

struct TactilePrimaryButtonStyle: ButtonStyle {
    var destructive: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        StyledBody(configuration: configuration, destructive: destructive)
    }

    private struct StyledBody: View {
        @Environment(\.isEnabled) private var isEnabled
        let configuration: Configuration
        let destructive: Bool

        var body: some View {
            configuration.label
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(.white.opacity(isEnabled ? 1.0 : 0.65))
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .frame(minHeight: 30)
                .background(
                    RoundedRectangle(cornerRadius: BrandTheme.controlCorner, style: .continuous)
                        .fill((destructive ? Color.red : BrandTheme.red).opacity(isEnabled ? 1.0 : 0.42))
                        .brightness(configuration.isPressed && isEnabled ? -0.06 : 0)
                )
                .scaleEffect(configuration.isPressed && isEnabled ? 0.96 : 1.0)
                .animation(.spring(response: 0.18, dampingFraction: 0.72), value: configuration.isPressed)
        }
    }
}

struct TactileSecondaryButtonStyle: ButtonStyle {
    var tint: Color? = nil

    func makeBody(configuration: Configuration) -> some View {
        StyledBody(configuration: configuration, tint: tint)
    }

    private struct StyledBody: View {
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.colorScheme) private var colorScheme
        let configuration: Configuration
        let tint: Color?

        var body: some View {
            configuration.label
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(tint ?? .primary)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .frame(minHeight: 30)
                .background(
                    RoundedRectangle(cornerRadius: BrandTheme.controlCorner, style: .continuous)
                        .fill(
                            tint != nil
                                ? tint!.opacity(configuration.isPressed && isEnabled ? 0.22 : 0.13)
                                : Color(nsColor: .controlBackgroundColor).opacity(
                                    configuration.isPressed && isEnabled ? 0.65 : (colorScheme == .dark ? 0.95 : 1.0)
                                )
                        )
                )
                .overlay(
                    RoundedRectangle(cornerRadius: BrandTheme.controlCorner, style: .continuous)
                        .strokeBorder(
                            tint != nil
                                ? tint!.opacity(0.32)
                                : (colorScheme == .dark ? Color.white.opacity(0.16) : Color.black.opacity(0.14)),
                            lineWidth: 1
                        )
                )
                .opacity(isEnabled ? 1.0 : 0.48)
                .scaleEffect(configuration.isPressed && isEnabled ? 0.96 : 1.0)
                .animation(.spring(response: 0.18, dampingFraction: 0.72), value: configuration.isPressed)
        }
    }
}

struct TactileTileButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        StyledBody(configuration: configuration)
    }

    private struct StyledBody: View {
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.colorScheme) private var colorScheme
        let configuration: Configuration

        var body: some View {
            configuration.label
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(.primary)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 10)
                .padding(.horizontal, 10)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(
                            Color(nsColor: .controlBackgroundColor).opacity(
                                configuration.isPressed && isEnabled ? 0.65 : (colorScheme == .dark ? 0.95 : 1.0)
                            )
                        )
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .strokeBorder(BrandTheme.cardStroke(for: colorScheme), lineWidth: 1)
                )
                .opacity(isEnabled ? 1.0 : 0.48)
                .scaleEffect(configuration.isPressed && isEnabled ? 0.96 : 1.0)
                .animation(.spring(response: 0.18, dampingFraction: 0.72), value: configuration.isPressed)
        }
    }
}

struct StatusFeedbackPill: View {
    let message: String
    let isError: Bool

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: isError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                .font(.system(size: 11, weight: .semibold))
            Text(message)
                .font(.system(size: 11.5, weight: .medium))
                .lineLimit(2)
        }
        .foregroundStyle(isError ? BrandTheme.amber : BrandTheme.green)
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill((isError ? BrandTheme.amber : BrandTheme.green).opacity(0.12))
        )
        .transition(.opacity.combined(with: .scale(scale: 0.97)))
    }
}
