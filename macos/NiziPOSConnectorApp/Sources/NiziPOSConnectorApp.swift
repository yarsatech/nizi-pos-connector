import SwiftUI
import AppKit

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let backend = BackendClient()
    var openWindowAction: (() -> Void)?

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Enforce single running app instance
        if let bundleId = Bundle.main.bundleIdentifier {
            let others = NSRunningApplication.runningApplications(withBundleIdentifier: bundleId)
                .filter { $0.processIdentifier != ProcessInfo.processInfo.processIdentifier }
            if !others.isEmpty {
                NSApplication.shared.terminate(nil)
                return
            }
        }
        AppearanceMode.applyStoredAppearance()
        backend.start()
    }

    func applicationWillTerminate(_ notification: Notification) {
        backend.shutdown()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            openWindowAction?()
        }
        return true
    }
}

@main
struct NiziPOSConnectorApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @Environment(\.openWindow) private var openWindow
    @AppStorage(AppearanceMode.storageKey) private var appearanceMode: AppearanceMode = .auto

    var body: some Scene {
        MenuBarExtra {
            ConnectorPanelView(
                backend: appDelegate.backend,
                isPopover: true,
                onPopOut: {
                    openWindow(id: "control-panel")
                    NSApp.activate(ignoringOtherApps: true)
                }
            )
            .preferredColorScheme(appearanceMode.colorScheme)
            .onAppear {
                appDelegate.openWindowAction = {
                    openWindow(id: "control-panel")
                    NSApp.activate(ignoringOtherApps: true)
                }
            }
        } label: {
            Image(nsImage: BrandTheme.menuBarLogo(connected: appDelegate.backend.connected))
        }
        .menuBarExtraStyle(.window)

        Window("Nizi POS Connector", id: "control-panel") {
            ConnectorPanelView(
                backend: appDelegate.backend,
                isPopover: false,
                onPopOut: nil
            )
            .preferredColorScheme(appearanceMode.colorScheme)
        }
        .windowResizability(.contentSize)
        .defaultPosition(.center)

        Window("Settings", id: "settings") {
            SettingsView(backend: appDelegate.backend)
                .preferredColorScheme(appearanceMode.colorScheme)
        }
        .windowResizability(.contentSize)
        .defaultPosition(.center)

        Settings {
            SettingsView(backend: appDelegate.backend)
                .preferredColorScheme(appearanceMode.colorScheme)
        }
    }
}

struct ConnectorPanelView: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.openWindow) private var openWindow
    @Environment(\.colorScheme) private var colorScheme
    @AppStorage(AppearanceMode.storageKey) private var appearanceMode: AppearanceMode = .auto
    let isPopover: Bool
    let onPopOut: (() -> Void)?

    @State private var selectedTab: ControlTab = .quick
    @State private var showQuitConfirm = false
    @State private var showChangePinFromAlert = false
    @Namespace private var tabNamespace

    var body: some View {
        VStack(spacing: 0) {
            // ── Header ───────────────────────────────────────────────────
            HStack(spacing: 10) {
                BrandLogoBadge(size: 26)
                VStack(alignment: .leading, spacing: 1) {
                    Text("Nizi POS Connector")
                        .font(.system(size: 13.5, weight: .bold))
                        .tracking(-0.2)
                    Text(backend.serverUrl.replacingOccurrences(of: "http://", with: ""))
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundStyle(.secondary)
                }

                Spacer()

                Button {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        let nextMode = appearanceMode.next
                        appearanceMode = nextMode
                        NSApp.appearance = nextMode.nsAppearance
                    }
                } label: {
                    Image(systemName: appearanceMode.iconName)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.secondary)
                        .frame(width: 24, height: 24)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(BrandTheme.subtleFill(for: colorScheme))
                        )
                }
                .buttonStyle(.borderless)
                .help("Theme: \(appearanceMode.label) (click to switch)")

                Text("v\(backend.appVersion)")
                    .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(BrandTheme.subtleFill(for: colorScheme)))

                if isPopover, let onPopOut {
                    Button(action: onPopOut) {
                        Image(systemName: "macwindow")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(.secondary)
                            .frame(width: 24, height: 24)
                            .background(
                                RoundedRectangle(cornerRadius: 6, style: .continuous)
                                    .fill(BrandTheme.subtleFill(for: colorScheme))
                            )
                    }
                    .buttonStyle(.borderless)
                    .help("Open Control Window")
                }
            }
            .padding(.horizontal, 16)
            .padding(.top, 14)
            .padding(.bottom, 10)

            ScrollView {
                VStack(spacing: 12) {
                    // ── Connection Card ──────────────────────────────────
                    GroupedSurfaceCard {
                        VStack(spacing: 10) {
                            HStack(spacing: 10) {
                                Circle()
                                    .fill(backend.connected ? BrandTheme.green : Color.secondary.opacity(0.45))
                                    .frame(width: 9, height: 9)

                                VStack(alignment: .leading, spacing: 2) {
                                    Text(backend.connected ? "Connected" : "Disconnected")
                                        .font(.system(size: 13, weight: .semibold))
                                    if backend.connected {
                                        let fw = backend.firmwareId.map {
                                            " · v\($0.trimmingCharacters(in: CharacterSet(charactersIn: "vV ")))"
                                        } ?? ""
                                        Text("\(backend.port ?? "Serial")\(fw)")
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundStyle(.secondary)
                                    } else {
                                        Text(backend.autoConnect ? "Scanning for NiziPOS devices…" : "Select serial port to connect")
                                            .font(.system(size: 11.5))
                                            .foregroundStyle(.secondary)
                                    }
                                }

                                Spacer()

                                Button {
                                    Task { await backend.toggleConnection() }
                                } label: {
                                    if backend.isConnecting {
                                        ProgressView().controlSize(.small)
                                    } else {
                                        Label(
                                            backend.connected ? "Disconnect" : "Connect",
                                            systemImage: backend.connected ? "cable.connector.slash" : "cable.connector"
                                        )
                                    }
                                }
                                .buttonStyle(
                                    backend.connected
                                        ? AnyButtonStyle(TactileSecondaryButtonStyle())
                                        : AnyButtonStyle(TactilePrimaryButtonStyle())
                                )
                                .disabled(backend.isConnecting)
                            }

                            if backend.connected && backend.firmwareUpdateAvailable {
                                Divider()
                                HStack(spacing: 8) {
                                    Text("Update available: \(backend.firmwareLatestVersion ?? "")")
                                        .font(.system(size: 11.5, weight: .semibold))
                                        .foregroundStyle(BrandTheme.amber)
                                    Spacer()
                                    Button {
                                        Task { await backend.openFirmwareUpdatePage() }
                                    } label: {
                                        Label("Update Device Firmware", systemImage: "arrow.down.circle")
                                    }
                                    .buttonStyle(TactileSecondaryButtonStyle())
                                }
                            }

                            Divider()

                            HStack {
                                Text("Auto-Connect")
                                    .font(.system(size: 12.5, weight: .medium))
                                Spacer()
                                Picker("", selection: Binding(
                                    get: { backend.autoConnect ? 0 : 1 },
                                    set: { idx in
                                        Task { await backend.setAutoConnect(idx == 0) }
                                    }
                                )) {
                                    Text("Auto").tag(0)
                                    Text("Manual").tag(1)
                                }
                                .pickerStyle(.segmented)
                                .frame(width: 150)
                            }

                            if !backend.connected && !backend.autoConnect {
                                Divider()
                                HStack(spacing: 8) {
                                    if backend.availablePorts.isEmpty {
                                        Text("No NiziPOS devices found")
                                            .font(.system(size: 12))
                                            .foregroundStyle(.secondary)
                                        Spacer()
                                    } else {
                                        Picker("Port", selection: $backend.selectedPort) {
                                            ForEach(backend.availablePorts) { p in
                                                Text("\(p.port) — \(p.description)").tag(p.port)
                                            }
                                        }
                                        .labelsHidden()
                                    }

                                    Button {
                                        Task { await backend.rescanPorts() }
                                    } label: {
                                        Image(systemName: "arrow.clockwise")
                                    }
                                    .buttonStyle(TactileSecondaryButtonStyle())
                                    .help("Rescan Serial Ports")
                                }
                            }
                        }
                    }

                    // ── Control Panel (when connected) ───────────────────
                    if backend.connected {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Control Panel")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(.secondary)
                                .padding(.leading, 2)

                            // Native SwiftUI single-row 7-tab SF Symbols pill strip
                            HStack(spacing: 3) {
                                ForEach(ControlTab.allCases) { tab in
                                    let active = selectedTab == tab
                                    Button {
                                        withAnimation(BrandTheme.spring) {
                                            selectedTab = tab
                                        }
                                    } label: {
                                        VStack(spacing: 3) {
                                            Image(systemName: tab.sfSymbol)
                                                .font(.system(size: 13, weight: .semibold))
                                                .foregroundStyle(active ? BrandTheme.red : .secondary)
                                                .frame(height: 15)
                                            Text(tab.shortTitle)
                                                .font(.system(size: 10.5, weight: active ? .semibold : .medium))
                                                .foregroundStyle(active ? .primary : .secondary)
                                                .lineLimit(1)
                                        }
                                        .frame(maxWidth: .infinity)
                                        .frame(height: 44)
                                        .background {
                                            if active {
                                                RoundedRectangle(cornerRadius: 7, style: .continuous)
                                                    .fill(Color(nsColor: .controlBackgroundColor))
                                                    .overlay(
                                                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                                                            .strokeBorder(BrandTheme.cardStroke(for: colorScheme), lineWidth: 1)
                                                    )
                                                    .shadow(color: .black.opacity(colorScheme == .dark ? 0.18 : 0.06), radius: 2, y: 1)
                                                    .matchedGeometryEffect(id: "activeTabPill", in: tabNamespace)
                                            }
                                        }
                                    }
                                    .buttonStyle(.plain)
                                    .help(tab.fullTitle)
                                }
                            }
                            .padding(4)
                            .background(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .fill(BrandTheme.subtleFill(for: colorScheme))
                            )

                            Group {
                                switch selectedTab {
                                case .quick: QuickActionsPage(backend: backend)
                                case .config: DeviceConfigPage(backend: backend)
                                case .images: UploadImagesPage(backend: backend)
                                case .status: StatusScreenPage(backend: backend)
                                case .qr: QRDisplayPage(backend: backend)
                                case .text: TextDisplayPage(backend: backend)
                                case .idle: IdleModePage(backend: backend)
                                }
                            }
                            .transition(.opacity)
                        }
                        .transition(.opacity.combined(with: .move(edge: .top)))
                    }

                    if let msg = backend.feedbackMessage {
                        StatusFeedbackPill(message: msg, isError: backend.feedbackIsError)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 4)
            }
            .frame(maxHeight: backend.connected ? 560 : 280)

            Divider()

            // ── Footer ───────────────────────────────────────────────────
            HStack {
                Button {
                    openWindow(id: "settings")
                    NSApp.activate(ignoringOtherApps: true)
                } label: {
                    Label("Settings…", systemImage: "gearshape")
                        .font(.system(size: 12))
                }
                .buttonStyle(.borderless)

                Spacer()

                Button {
                    showQuitConfirm = true
                } label: {
                    Label("Quit", systemImage: "power")
                        .font(.system(size: 12))
                }
                .buttonStyle(.borderless)
            }
            .foregroundStyle(.secondary)
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
        }
        .frame(width: 420)
        .background(Color(nsColor: .windowBackgroundColor))
        .tint(BrandTheme.red)
        .onChange(of: appearanceMode) { _, mode in
            NSApp.appearance = mode.nsAppearance
        }
        .animation(BrandTheme.spring, value: backend.connected)
        .sheet(isPresented: Binding(
            get: { backend.otaUpdate != nil },
            set: { if !$0 { backend.otaUpdate = nil } }
        )) {
            OtaUpdateSheet(backend: backend)
                .preferredColorScheme(appearanceMode.colorScheme)
        }
        .sheet(isPresented: $showChangePinFromAlert) {
            ChangeBlePinSheet(backend: backend)
                .preferredColorScheme(appearanceMode.colorScheme)
        }
        .alert("Default BLE PIN Active", isPresented: $backend.showBlePinWarning) {
            Button("Dismiss", role: .cancel) {}
            Button("Change PIN") { showChangePinFromAlert = true }
        } message: {
            Text("Default BLE PIN active. Set a custom PIN.")
        }
        .confirmationDialog("Exit Nizi POS Connector", isPresented: $showQuitConfirm, titleVisibility: .visible) {
            Button("Exit", role: .destructive) {
                backend.shutdown()
                NSApplication.shared.terminate(nil)
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Disconnect device and stop local service.")
        }
    }
}

struct AnyButtonStyle: ButtonStyle {
    private let _makeBody: (Configuration) -> AnyView
    init<S: ButtonStyle>(_ style: S) {
        _makeBody = { configuration in AnyView(style.makeBody(configuration: configuration)) }
    }
    func makeBody(configuration: Configuration) -> some View {
        _makeBody(configuration)
    }
}
