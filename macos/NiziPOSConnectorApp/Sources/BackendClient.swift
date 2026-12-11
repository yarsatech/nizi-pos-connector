import Foundation
import SwiftUI

struct SerialPortInfo: Identifiable, Hashable {
    let port: String
    let description: String
    let isCh340: Bool
    var id: String { port }
}

struct OtaUpdateInfo {
    let currentVersion: String
    let latestVersion: String
}

enum ControlTab: Int, CaseIterable, Identifiable {
    case quick = 0
    case config
    case images
    case status
    case qr
    case text
    case idle

    var id: Int { rawValue }

    var shortTitle: String {
        switch self {
        case .quick: return "Quick"
        case .config: return "Config"
        case .images: return "Images"
        case .status: return "Status"
        case .qr: return "QR"
        case .text: return "Text"
        case .idle: return "Idle"
        }
    }

    var fullTitle: String {
        switch self {
        case .quick: return "Quick Actions"
        case .config: return "Device Config"
        case .images: return "Upload Images"
        case .status: return "Status Screen"
        case .qr: return "QR Display"
        case .text: return "Text Display"
        case .idle: return "Idle Mode"
        }
    }

    var sfSymbol: String {
        switch self {
        case .quick: return "bolt.fill"
        case .config: return "slider.horizontal.3"
        case .images: return "photo.on.rectangle.angled"
        case .status: return "rectangle.inset.filled.and.person.filled"
        case .qr: return "qrcode"
        case .text: return "text.alignleft"
        case .idle: return "moon.stars.fill"
        }
    }
}

@MainActor
final class BackendClient: ObservableObject {
    @Published var appVersion: String = ""
    @Published var serverUrl: String = "http://127.0.0.1:9121"
    @Published var connected: Bool = false
    @Published var port: String? = nil
    @Published var deviceId: String? = nil
    @Published var firmwareId: String? = nil
    @Published var autoConnect: Bool = true
    @Published var firmwareUpdateUrl: String? = nil
    @Published var firmwareLatestVersion: String? = nil
    @Published var firmwareUpdateAvailable: Bool = false

    @Published var apiKey: String = ""
    @Published var isCustomApiKey: Bool = false
    @Published var corsMode: String = "allowlist"
    @Published var corsAllowedOrigins: [String] = []
    /// Bundled with the release and always allowed; shown but not removable.
    @Published var corsDefaultOrigins: [String] = []
    @Published var logFilePath: String = ""

    @Published var availablePorts: [SerialPortInfo] = []
    @Published var selectedPort: String = ""
    @Published var isConnecting: Bool = false

    @Published var volume: Double = 80
    @Published var brightness: Double = 80
    @Published var bleEnabled: Bool = false
    @Published var blePinChanged: Bool = true
    @Published var languages: [String] = []
    @Published var selectedLanguage: String = ""
    @Published var logText: String = "Loading logs..."

    // Idle state populated from device query
    @Published var idleModeIndex: Int = 0
    @Published var idleImg1: String = "IMG1"
    @Published var idleImg2: String = "IMG2"
    @Published var idleSleepSec: String = "30"
    @Published var idleWakeSec: String = "120"
    @Published var idleTime1Sec: String = "60"
    @Published var idleTime2Sec: String = "60"

    // Shared quick / QR values
    @Published var qrAmount: String = "Rs. 123.45"
    @Published var qrScanText: String = "SCAN TO PAY"
    @Published var qrPayload: String = ""

    // Feedback toast inside current page
    @Published var feedbackMessage: String? = nil
    @Published var feedbackIsError: Bool = false
    @Published var showBlePinWarning: Bool = false

    // OTA state
    @Published var otaUpdate: OtaUpdateInfo? = nil
    @Published var otaProgressWritten: Int = 0
    @Published var otaProgressTotal: Int = 0
    @Published var otaInstalling: Bool = false
    @Published var otaError: String? = nil

    private var process: Process?
    private var stdinPipe: Pipe?
    private var nextId: Int = 1
    private var pending: [Int: CheckedContinuation<[String: Any], Error>] = [:]
    private var feedbackClearTask: Task<Void, Never>?
    private var isShuttingDown = false
    private var restartAttempts = 0
    private static let maxRestartAttempts = 5

    /// Upper bound for one RPC; long transfers get more time. A call never waits forever.
    private static func timeoutSeconds(for method: String) -> Double {
        switch method {
        case "install_ota": return 900
        case "upload_wallpaper": return 240
        case "upload_image", "check_ota", "get_languages", "build_language_url": return 90
        default: return 30
        }
    }

    private static func backendError(_ message: String, code: Int = 3) -> NSError {
        NSError(domain: "NiziBackend", code: code, userInfo: [NSLocalizedDescriptionKey: message])
    }

    var hasBuzzer: Bool {
        let norm = (deviceId ?? "").uppercased().replacingOccurrences(of: "_", with: "")
        return norm.contains("B30") || norm.contains("B32")
    }

    var lockedScreenSizeIndex: Int? {
        let norm = (deviceId ?? "").uppercased().replacingOccurrences(of: "_", with: "")
        if norm.contains("B30") || norm.contains("B31") { return 0 }
        if norm.contains("B32") || norm.contains("B33") { return 1 }
        return nil
    }

    func start() {
        guard process == nil else { return }
        isShuttingDown = false
        // A write to a backend that just exited must surface as an error, not kill the app.
        signal(SIGPIPE, SIG_IGN)

        let proc = Process()
        let inPipe = Pipe()
        let outPipe = Pipe()

        if let execDir = Bundle.main.executableURL?.deletingLastPathComponent() {
            let bundledBackend = execDir.appendingPathComponent("nizi-pos-backend")
            if FileManager.default.isExecutableFile(atPath: bundledBackend.path) {
                proc.executableURL = bundledBackend
                proc.arguments = ["--headless"]
                proc.currentDirectoryURL = execDir
            }
        }

        if proc.executableURL == nil {
            // Development fallback: NIZI_POS_CONNECTOR_REPO_ROOT, the current directory, or the
            // repository root relative to macos/NiziPOSConnectorApp.
            let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
            var candidates = [cwd, cwd.deletingLastPathComponent().deletingLastPathComponent()]
            if let override = ProcessInfo.processInfo.environment["NIZI_POS_CONNECTOR_REPO_ROOT"] {
                candidates.insert(URL(fileURLWithPath: override), at: 0)
            }
            if let root = candidates.first(where: { FileManager.default.fileExists(atPath: $0.appendingPathComponent("main.py").path) }) {
                let venvPy = ["venv/bin/python", ".venv/bin/python"]
                    .map { root.appendingPathComponent($0) }
                    .first(where: { FileManager.default.isExecutableFile(atPath: $0.path) })
                    ?? root.appendingPathComponent("venv/bin/python")
                proc.executableURL = FileManager.default.isExecutableFile(atPath: venvPy.path)
                    ? venvPy
                    : URL(fileURLWithPath: "/usr/bin/env")
                proc.arguments = FileManager.default.isExecutableFile(atPath: venvPy.path)
                    ? [root.appendingPathComponent("main.py").path, "--headless"]
                    : ["python3", root.appendingPathComponent("main.py").path, "--headless"]
                proc.currentDirectoryURL = root
            }
        }

        proc.standardInput = inPipe
        proc.standardOutput = outPipe
        // The backend logs to app.log; an undrained stderr pipe would block it once full.
        proc.standardError = FileHandle.nullDevice
        proc.terminationHandler = { [weak self] finished in
            let status = finished.terminationStatus
            Task { @MainActor in self?.backendTerminated(finished, status: status) }
        }

        self.process = proc
        self.stdinPipe = inPipe

        let handle = outPipe.fileHandleForReading
        Task.detached { [weak self] in
            var buffer = Data()
            while true {
                let chunk = handle.availableData
                if chunk.isEmpty { break }
                buffer.append(chunk)
                while let nlIndex = buffer.firstIndex(of: 0x0A) {
                    let lineData = buffer.subdata(in: 0..<nlIndex)
                    buffer.removeSubrange(0...nlIndex)
                    if let obj = try? JSONSerialization.jsonObject(with: lineData) as? [String: Any] {
                        await self?.handleIncoming(obj)
                    }
                }
            }
        }

        do {
            try proc.run()
            Task {
                try? await Task.sleep(nanoseconds: 300_000_000)
                await self.refreshState()
                await self.fetchLanguages()
                await self.refreshLogs()
                await self.checkOta()
            }
        } catch {
            process = nil
            stdinPipe = nil
            showFeedback("Backend failed to start: \(error.localizedDescription)", isError: true)
        }
    }

    func shutdown() {
        isShuttingDown = true
        try? stdinPipe?.fileHandleForWriting.close()
        if let p = process, p.isRunning {
            p.terminate()
        }
        process = nil
        stdinPipe = nil
        failAllPending("The app is shutting down.")
    }

    /// Fails every waiting call so no view awaits a reply that can never arrive.
    private func failAllPending(_ message: String) {
        let waiting = pending
        pending.removeAll()
        for (_, cont) in waiting {
            cont.resume(throwing: Self.backendError(message))
        }
    }

    private func backendTerminated(_ proc: Process, status: Int32) {
        guard proc === process else { return }  // a previous, already replaced process
        process = nil
        stdinPipe = nil
        connected = false
        failAllPending("The local service stopped.")
        guard !isShuttingDown else { return }

        restartAttempts += 1
        if restartAttempts > Self.maxRestartAttempts {
            showFeedback("The local service keeps stopping. Check the log file, then restart the app.", isError: true)
            return
        }
        showFeedback("The local service stopped (exit \(status)). Restarting…", isError: true)
        let delaySeconds = min(30, 1 << restartAttempts)
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(delaySeconds) * 1_000_000_000)
            guard let self, !self.isShuttingDown, self.process == nil else { return }
            self.start()
        }
    }

    private func expireCall(_ reqId: Int, method: String) {
        if let cont = pending.removeValue(forKey: reqId) {
            cont.resume(throwing: Self.backendError("\(method) did not respond in time.", code: 4))
        }
    }

    private func handleIncoming(_ payload: [String: Any]) {
        if let event = payload["event"] as? String {
            let data = payload["data"] as? [String: Any] ?? [:]
            switch event {
            case "ready", "status_changed":
                if event == "ready" {
                    restartAttempts = 0
                    if let serverError = data["server_error"] as? String {
                        showFeedback(serverError, isError: true)
                    }
                }
                applyState(data)
                if connected {
                    Task { await self.queryDeviceSettings() }
                } else if !autoConnect {
                    Task { await self.rescanPorts() }
                }
            case "ota_progress":
                otaProgressWritten = data["written"] as? Int ?? 0
                otaProgressTotal = data["total"] as? Int ?? 0
            default:
                break
            }
            return
        }

        if let reqId = payload["id"] as? Int, let cont = pending.removeValue(forKey: reqId) {
            if (payload["ok"] as? Bool) == true {
                let res = payload["result"] as? [String: Any] ?? [:]
                cont.resume(returning: res)
            } else {
                let errMsg = payload["error"] as? String ?? "Unknown backend error"
                cont.resume(throwing: NSError(domain: "NiziBackend", code: 1, userInfo: [NSLocalizedDescriptionKey: errMsg]))
            }
        }
    }

    @discardableResult
    func call(_ method: String, params: [String: Any] = [:]) async throws -> [String: Any] {
        guard let pipe = stdinPipe, process?.isRunning == true else {
            throw Self.backendError("Backend is not running.", code: 2)
        }
        let reqId = nextId
        nextId += 1

        let reqObj: [String: Any] = ["id": reqId, "method": method, "params": params]
        var data = try JSONSerialization.data(withJSONObject: reqObj)
        data.append(0x0A)
        let timeout = Self.timeoutSeconds(for: method)

        return try await withCheckedThrowingContinuation { cont in
            pending[reqId] = cont
            do {
                // Throwing write: EPIPE from a dead backend becomes an error, not a crash.
                try pipe.fileHandleForWriting.write(contentsOf: data)
            } catch {
                pending.removeValue(forKey: reqId)
                cont.resume(throwing: Self.backendError("Backend is not running.", code: 2))
                return
            }
            Task { [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
                self?.expireCall(reqId, method: method)
            }
        }
    }

    private func applyState(_ s: [String: Any]) {
        if let v = s["app_version"] as? String { appVersion = v }
        if let u = s["server_url"] as? String { serverUrl = u }
        connected = s["connected"] as? Bool ?? false
        port = s["port"] as? String
        deviceId = s["device_id"] as? String
        firmwareId = s["firmware_id"] as? String
        autoConnect = s["auto_connect"] as? Bool ?? true
        if let key = s["api_key"] as? String { apiKey = key }
        isCustomApiKey = s["is_custom_api_key"] as? Bool ?? false
        if let mode = s["cors_mode"] as? String { corsMode = mode }
        if let origins = s["cors_allowed_origins"] as? [String] { corsAllowedOrigins = origins }
        if let defaults = s["cors_default_origins"] as? [String] { corsDefaultOrigins = defaults }
        if let lf = s["log_file"] as? String { logFilePath = lf }

        if let fwInfo = s["firmware_update_info"] as? [String: Any] {
            firmwareUpdateAvailable = fwInfo["update_available"] as? Bool ?? false
            firmwareLatestVersion = fwInfo["latest_clean"] as? String
            firmwareUpdateUrl = fwInfo["update_url"] as? String
        } else {
            firmwareUpdateAvailable = false
            firmwareLatestVersion = nil
            firmwareUpdateUrl = nil
        }
        isConnecting = false
    }

    func showFeedback(_ message: String, isError: Bool = false) {
        feedbackClearTask?.cancel()
        withAnimation(BrandTheme.spring) {
            feedbackMessage = message
            feedbackIsError = isError
        }
        feedbackClearTask = Task {
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard !Task.isCancelled else { return }
            await MainActor.run {
                withAnimation(BrandTheme.spring) {
                    self.feedbackMessage = nil
                }
            }
        }
    }

    func refreshState() async {
        if let s = try? await call("get_state") {
            applyState(s)
        }
    }

    func setAutoConnect(_ enabled: Bool) async {
        autoConnect = enabled
        _ = try? await call("set_auto_connect", params: ["enabled": enabled])
        if !enabled && !connected {
            await rescanPorts()
        }
    }

    func rescanPorts() async {
        guard let res = try? await call("list_ports"),
              let rawPorts = res["ports"] as? [[String: Any]] else { return }
        let ch340 = rawPorts.compactMap { item -> SerialPortInfo? in
            guard let p = item["port"] as? String else { return nil }
            let isCh = item["is_ch340"] as? Bool ?? false
            guard isCh else { return nil }
            let desc = item["description"] as? String ?? "USB Serial"
            return SerialPortInfo(port: p, description: desc, isCh340: isCh)
        }
        availablePorts = ch340
        if selectedPort.isEmpty || !ch340.contains(where: { $0.port == selectedPort }) {
            selectedPort = ch340.first?.port ?? ""
        }
    }

    func toggleConnection() async {
        if connected {
            _ = try? await call("disconnect")
            await refreshState()
        } else {
            isConnecting = true
            let p: [String: Any] = selectedPort.isEmpty ? [:] : ["port": selectedPort]
            let res = try? await call("connect", params: p)
            isConnecting = false
            if let ok = res?["success"] as? Bool, !ok {
                showFeedback(res?["error"] as? String ?? "Connection failed", isError: true)
            }
            await refreshState()
        }
    }

    func sendCommand(_ command: String, allowAdmin: Bool = false, successText: String) async {
        do {
            let res = try await call("send_command", params: ["command": command, "allow_admin": allowAdmin])
            if (res["success"] as? Bool) == true {
                showFeedback(successText, isError: false)
            } else {
                showFeedback(res["error"] as? String ?? "Command failed", isError: true)
            }
        } catch {
            showFeedback(error.localizedDescription, isError: true)
        }
    }

    func queryDeviceSettings() async {
        guard let res = try? await call("query_device_settings") else { return }
        if let vol = res["volume"] as? Int { volume = Double(vol) }
        if let br = res["brightness"] as? Int { brightness = Double(br) }
        if let ble = res["ble"] as? Bool { bleEnabled = ble }
        if let changed = res["ble_pin_changed"] as? Bool {
            blePinChanged = changed
            if bleEnabled && !changed {
                showBlePinWarning = true
            }
        }
        if let idle = res["idle"] as? [String: String] {
            let mode = (idle["mode"] ?? "").uppercased()
            switch mode {
            case "SLEEP_WAKE":
                idleModeIndex = 0
                idleImg1 = idle["image_name"] ?? "IMG1"
                if let ms = Int(idle["sleep_ms"] ?? "") { idleSleepSec = String(ms / 1000) }
                if let ms = Int(idle["wake_ms"] ?? "") { idleWakeSec = String(ms / 1000) }
            case "SINGLE":
                idleModeIndex = 1
                idleImg1 = idle["image_name"] ?? "IMG1"
            case "CYCLE":
                idleModeIndex = 2
                idleImg1 = idle["img1"] ?? "IMG1"
                idleImg2 = idle["img2"] ?? "IMG2"
                if let ms = Int(idle["time1"] ?? "") { idleTime1Sec = String(ms / 1000) }
                if let ms = Int(idle["time2"] ?? "") { idleTime2Sec = String(ms / 1000) }
            case "SLEEP":
                idleModeIndex = 3
                idleImg1 = idle["image_name"] ?? "IMG1"
                if let ms = Int(idle["inactivity_ms"] ?? "") { idleSleepSec = String(ms / 1000) }
            default:
                break
            }
        }
    }

    func fetchLanguages() async {
        guard let res = try? await call("get_languages"),
              let list = res["languages"] as? [String] else { return }
        languages = list
        if selectedLanguage.isEmpty, let first = list.first {
            selectedLanguage = first
        }
    }

    func refreshLogs() async {
        guard let res = try? await call("read_logs", params: ["lines": 80]),
              let txt = res["text"] as? String else { return }
        logText = txt
    }

    func openFirmwareUpdatePage() async {
        _ = try? await call("suspend_and_disconnect", params: ["duration": 120])
        if let urlStr = firmwareUpdateUrl, let url = URL(string: urlStr) {
            NSWorkspace.shared.open(url)
        } else if let url = URL(string: "https://yarsa.tech/firmware-update") {
            NSWorkspace.shared.open(url)
        }
        await refreshState()
    }

    func openLanguageUpdatePage() async {
        guard !selectedLanguage.isEmpty else { return }
        if let res = try? await call("build_language_url", params: ["language": selectedLanguage]),
           let urlStr = res["url"] as? String,
           let url = URL(string: urlStr) {
            NSWorkspace.shared.open(url)
            await refreshState()
        }
    }

    func checkOta() async {
        guard let res = try? await call("check_ota"),
              (res["update_available"] as? Bool) == true,
              let latest = res["latest_version"] as? String else { return }
        otaUpdate = OtaUpdateInfo(
            currentVersion: res["current_version"] as? String ?? appVersion,
            latestVersion: latest
        )
    }

    func installOta() async {
        guard otaUpdate != nil else { return }
        otaError = nil
        otaInstalling = true
        do {
            // The backend installs only the update it resolved and verified in check_ota.
            _ = try await call("install_ota")
            NSApplication.shared.terminate(nil)
        } catch {
            otaInstalling = false
            otaError = error.localizedDescription
        }
    }
}
