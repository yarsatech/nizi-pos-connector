import SwiftUI
import AppKit
import UniformTypeIdentifiers

struct QuickActionsPage: View {
    @ObservedObject var backend: BackendClient
    @State private var showFormatConfirm = false

    var body: some View {
        VStack(spacing: 12) {
            GroupedSurfaceCard {
                VStack(spacing: 10) {
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 8), GridItem(.flexible(), spacing: 8)], spacing: 8) {
                        Button {
                            Task { await backend.sendCommand("IDLE", successText: "Device set to IDLE") }
                        } label: {
                            Label("IDLE", systemImage: "moon.zzz.fill")
                        }
                        .buttonStyle(TactileTileButtonStyle())

                        Button {
                            Task { await backend.sendCommand("WAKE", successText: "Device woken up") }
                        } label: {
                            Label("WAKE", systemImage: "sun.max.fill")
                        }
                        .buttonStyle(TactileTileButtonStyle())

                        Button {
                            Task { await backend.sendCommand("WAIT**Rs. 560.50**Please wait...", successText: "Wait screen sent") }
                        } label: {
                            Label("WAIT", systemImage: "hourglass")
                        }
                        .buttonStyle(TactileTileButtonStyle())

                        Button {
                            Task { await backend.sendCommand("PASS**SUCCESS!**Payment successful", successText: "Pass screen sent") }
                        } label: {
                            Label("PASS", systemImage: "checkmark.circle.fill")
                        }
                        .buttonStyle(TactileTileButtonStyle())
                    }

                    Button {
                        let cmd = "QR**\(backend.qrAmount)**\(backend.qrScanText)**\(backend.qrPayload.trimmingCharacters(in: .whitespacesAndNewlines))"
                        Task { await backend.sendCommand(cmd, successText: "QR screen sent") }
                    } label: {
                        Label("Send QR", systemImage: "qrcode")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(TactilePrimaryButtonStyle())
                }
            }

            GroupedSurfaceCard {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Maintenance")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.secondary)

                    HStack(spacing: 8) {
                        Button {
                            Task { await backend.sendCommand("RESET", allowAdmin: true, successText: "Device restarting…") }
                        } label: {
                            Label("Restart", systemImage: "arrow.triangle.2.circlepath")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(TactileSecondaryButtonStyle())

                        Button {
                            showFormatConfirm = true
                        } label: {
                            Label("Format", systemImage: "trash")
                                .foregroundStyle(BrandTheme.red)
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(TactileSecondaryButtonStyle())
                    }
                }
            }
        }
        .confirmationDialog("Format Device Flash", isPresented: $showFormatConfirm, titleVisibility: .visible) {
            Button("Format Device", role: .destructive) {
                Task { await backend.sendCommand("FORMAT", allowAdmin: true, successText: "Format command sent") }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Erase stored images and reset flash storage?")
        }
    }
}

struct DeviceConfigPage: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.colorScheme) private var colorScheme
    @State private var qrTimeout: String = "300"
    @State private var pfTimeout: String = "20"
    @State private var showChangePin = false
    @State private var showResetPinAlert = false

    var body: some View {
        VStack(spacing: 12) {
            // Audio & Display
            GroupedSurfaceCard {
                VStack(spacing: 12) {
                    VStack(spacing: 6) {
                        HStack {
                            Label("Volume", systemImage: "speaker.wave.2.fill")
                                .font(.system(size: 12.5, weight: .medium))
                            Spacer()
                            Text("\(Int(backend.volume))%")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                        Slider(value: $backend.volume, in: 0...100, step: 1) { editing in
                            if !editing {
                                let v = Int(backend.volume)
                                Task {
                                    _ = try? await backend.call("set_volume", params: ["value": v])
                                    backend.showFeedback("Volume set to \(v)%")
                                }
                            }
                        }
                    }

                    Divider()

                    VStack(spacing: 6) {
                        HStack {
                            Label("Brightness", systemImage: "sun.max.fill")
                                .font(.system(size: 12.5, weight: .medium))
                            Spacer()
                            Text("\(Int(backend.brightness))%")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                        Slider(value: $backend.brightness, in: 0...100, step: 1) { editing in
                            if !editing {
                                let v = Int(backend.brightness)
                                Task {
                                    _ = try? await backend.call("set_brightness", params: ["value": v])
                                    backend.showFeedback("Brightness set to \(v)%")
                                }
                            }
                        }
                    }
                }
            }

            // Screen Timeouts
            GroupedSurfaceCard {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Screen Timeouts (seconds)")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.secondary)

                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("QR Screen").font(.system(size: 11.5)).foregroundStyle(.secondary)
                            TextField("300", text: $qrTimeout).textFieldStyle(.roundedBorder)
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Pass / Fail").font(.system(size: 11.5)).foregroundStyle(.secondary)
                            TextField("20", text: $pfTimeout).textFieldStyle(.roundedBorder)
                        }
                    }

                    Button {
                        let qr = Int(qrTimeout) ?? 300
                        let pf = Int(pfTimeout) ?? 20
                        Task {
                            _ = try? await backend.call("set_timeout", params: ["qr_ms": qr * 1000, "pf_ms": pf * 1000])
                            backend.showFeedback("Timeouts updated")
                        }
                    } label: {
                        Label("Set Timeouts", systemImage: "clock")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(TactilePrimaryButtonStyle())
                }
            }

            // Bluetooth
            GroupedSurfaceCard {
                VStack(alignment: .leading, spacing: 10) {
                    Toggle(isOn: Binding(
                        get: { backend.bleEnabled },
                        set: { newVal in
                            backend.bleEnabled = newVal
                            Task {
                                _ = try? await backend.call("set_ble", params: ["enabled": newVal])
                                backend.showFeedback("Bluetooth \(newVal ? "ON" : "OFF")")
                            }
                        }
                    )) {
                        Label("Bluetooth", systemImage: "antenna.radiowaves.left.and.right")
                            .font(.system(size: 12.5, weight: .medium))
                    }
                    .toggleStyle(.switch)

                    Divider()

                    HStack(spacing: 8) {
                        Button {
                            showChangePin = true
                        } label: {
                            Label("Change PIN", systemImage: "key.fill")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(TactileSecondaryButtonStyle())

                        Button {
                            showResetPinAlert = true
                        } label: {
                            Label("Reset PIN", systemImage: "lock.rotation")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(TactileSecondaryButtonStyle())
                    }
                }
            }

            // Language Firmware
            GroupedSurfaceCard {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Language Firmware")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.secondary)

                    HStack(spacing: 8) {
                        if backend.languages.isEmpty {
                            Text("Loading languages…")
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                            Spacer()
                        } else {
                            Picker("Language", selection: $backend.selectedLanguage) {
                                ForEach(backend.languages, id: \.self) { lang in
                                    Text(lang).tag(lang)
                                }
                            }
                            .labelsHidden()
                        }

                        Button {
                            Task { await backend.openLanguageUpdatePage() }
                        } label: {
                            Label("Download", systemImage: "arrow.down.circle")
                        }
                        .buttonStyle(TactileSecondaryButtonStyle())
                        .disabled(backend.languages.isEmpty)
                    }
                }
            }

            if backend.hasBuzzer {
                GroupedSurfaceCard {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Buzzer (B30 / B32)")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                        HStack(spacing: 8) {
                            Button {
                                Task {
                                    _ = try? await backend.call("activate_buzzer", params: ["enabled": 1])
                                    backend.showFeedback("Buzzer enabled")
                                }
                            } label: {
                                Label("Enable", systemImage: "bell.fill")
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(TactileSecondaryButtonStyle())

                            Button {
                                Task {
                                    _ = try? await backend.call("activate_buzzer", params: ["enabled": 0])
                                    backend.showFeedback("Buzzer disabled")
                                }
                            } label: {
                                Label("Disable", systemImage: "bell.slash.fill")
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(TactileSecondaryButtonStyle())
                        }
                    }
                }
            }

            // Logs
            GroupedSurfaceCard {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("Application Logs")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button {
                            if !backend.logFilePath.isEmpty {
                                NSWorkspace.shared.open(URL(fileURLWithPath: backend.logFilePath))
                            }
                        } label: {
                            Image(systemName: "arrow.up.forward.square")
                        }
                        .buttonStyle(.borderless)
                        .help("Open Log File")

                        Button {
                            Task { await backend.refreshLogs() }
                        } label: {
                            Image(systemName: "arrow.clockwise")
                        }
                        .buttonStyle(.borderless)
                        .help("Refresh Logs")
                    }

                    ScrollView {
                        Text(backend.logText)
                            .font(.system(size: 10.5, design: .monospaced))
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .textSelection(.enabled)
                    }
                    .frame(height: 100)
                    .padding(8)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(BrandTheme.fieldFill(for: colorScheme))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .strokeBorder(BrandTheme.cardStroke(for: colorScheme), lineWidth: 1)
                    )
                }
            }
        }
        .sheet(isPresented: $showChangePin) {
            ChangeBlePinSheet(backend: backend)
        }
        .alert("Reset BLE PIN to Default", isPresented: $showResetPinAlert) {
            Button("Cancel", role: .cancel) {}
            Button("Reset PIN", role: .destructive) {
                Task {
                    let res = try? await backend.call("reset_ble_pin")
                    if (res?["success"] as? Bool) == true {
                        backend.showFeedback("BLE PIN reset. Device is rebooting…")
                    } else {
                        backend.showFeedback(res?["error"] as? String ?? "PIN reset failed", isError: true)
                    }
                }
            }
        } message: {
            Text("Restore the factory Bluetooth PIN and reboot?")
        }
    }
}

struct UploadImagesPage: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.colorScheme) private var colorScheme
    @State private var wallpaperPath: String? = nil
    @State private var wallpaperSlot: Int = 0
    @State private var wallpaperSize: Int = 0
    @State private var wallpaperUploading = false

    @State private var previewPath: String? = nil
    @State private var previewSize: Int = 0
    @State private var previewUploading = false

    private func pickImage(completion: @escaping (String) -> Void) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.jpeg, .png]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        if panel.runModal() == .OK, let url = panel.url {
            completion(url.path)
        }
    }

    var body: some View {
        VStack(spacing: 12) {
            GroupedSurfaceCard {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Wallpaper Image")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.secondary)

                    Picker("Slot", selection: $wallpaperSlot) {
                        Text("IMG1 — Primary").tag(0)
                        Text("IMG2 — Secondary").tag(1)
                    }
                    .pickerStyle(.segmented)

                    HStack(spacing: 10) {
                        imageThumbnail(path: wallpaperPath)
                        VStack(alignment: .leading, spacing: 6) {
                            Text(wallpaperPath.map { URL(fileURLWithPath: $0).lastPathComponent } ?? "No file selected")
                                .font(.system(size: 12, weight: .medium))
                                .lineLimit(1)
                                .foregroundStyle(wallpaperPath == nil ? .secondary : .primary)

                            Button {
                                pickImage { wallpaperPath = $0 }
                            } label: {
                                Label("Browse…", systemImage: "folder")
                            }
                            .buttonStyle(TactileSecondaryButtonStyle())
                        }
                        Spacer()
                    }

                    Picker("Screen Size", selection: Binding(
                        get: { backend.lockedScreenSizeIndex ?? wallpaperSize },
                        set: { wallpaperSize = $0 }
                    )) {
                        Text("2.8″ (240×320)").tag(0)
                        Text("3.5″ (320×480)").tag(1)
                    }
                    .disabled(backend.lockedScreenSizeIndex != nil)

                    Button {
                        guard let path = wallpaperPath else { return }
                        wallpaperUploading = true
                        let sz = (backend.lockedScreenSizeIndex ?? wallpaperSize) == 1 ? (320, 480) : (240, 320)
                        Task {
                            defer { wallpaperUploading = false }
                            do {
                                let res = try await backend.call("upload_wallpaper", params: [
                                    "path": path, "width": sz.0, "height": sz.1, "slot2": wallpaperSlot == 1,
                                ])
                                if (res["success"] as? Bool) == true {
                                    backend.showFeedback("Wallpaper saved to device")
                                } else {
                                    backend.showFeedback(res["error"] as? String ?? "Upload failed", isError: true)
                                }
                            } catch {
                                backend.showFeedback(error.localizedDescription, isError: true)
                            }
                        }
                    } label: {
                        Label(wallpaperUploading ? "Uploading…" : "Save Wallpaper to Device", systemImage: "arrow.down.to.line")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(TactilePrimaryButtonStyle())
                    .disabled(wallpaperPath == nil || wallpaperUploading)
                }
            }

            GroupedSurfaceCard {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Temporary Preview")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.secondary)

                    HStack(spacing: 10) {
                        imageThumbnail(path: previewPath)
                        VStack(alignment: .leading, spacing: 6) {
                            Text(previewPath.map { URL(fileURLWithPath: $0).lastPathComponent } ?? "No file selected")
                                .font(.system(size: 12, weight: .medium))
                                .lineLimit(1)
                                .foregroundStyle(previewPath == nil ? .secondary : .primary)

                            Button {
                                pickImage { previewPath = $0 }
                            } label: {
                                Label("Browse…", systemImage: "folder")
                            }
                            .buttonStyle(TactileSecondaryButtonStyle())
                        }
                        Spacer()
                    }

                    Picker("Screen Size", selection: Binding(
                        get: { backend.lockedScreenSizeIndex ?? previewSize },
                        set: { previewSize = $0 }
                    )) {
                        Text("2.8″ (240×320)").tag(0)
                        Text("3.5″ (320×480)").tag(1)
                    }
                    .disabled(backend.lockedScreenSizeIndex != nil)

                    Button {
                        guard let path = previewPath else { return }
                        previewUploading = true
                        let sz = (backend.lockedScreenSizeIndex ?? previewSize) == 1 ? (320, 480) : (240, 320)
                        Task {
                            defer { previewUploading = false }
                            do {
                                let res = try await backend.call("upload_image", params: [
                                    "path": path, "width": sz.0, "height": sz.1,
                                ])
                                if (res["success"] as? Bool) == true {
                                    backend.showFeedback("Preview loaded on device")
                                } else {
                                    backend.showFeedback(res["error"] as? String ?? "Upload failed", isError: true)
                                }
                            } catch {
                                backend.showFeedback(error.localizedDescription, isError: true)
                            }
                        }
                    } label: {
                        Label(previewUploading ? "Uploading…" : "Show Preview on Device", systemImage: "paperplane.fill")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(TactilePrimaryButtonStyle())
                    .disabled(previewPath == nil || previewUploading)
                }
            }
        }
    }

    @ViewBuilder
    private func imageThumbnail(path: String?) -> some View {
        ZStack {
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(BrandTheme.fieldFill(for: colorScheme))
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(BrandTheme.cardStroke(for: colorScheme), lineWidth: 1)
                )
            if let path, let img = NSImage(contentsOfFile: path) {
                Image(nsImage: img)
                    .resizable()
                    .scaledToFit()
                    .padding(4)
            } else {
                Image(systemName: "photo")
                    .font(.system(size: 18))
                    .foregroundStyle(.tertiary)
            }
        }
        .frame(width: 64, height: 64)
    }
}

struct StatusScreenPage: View {
    @ObservedObject var backend: BackendClient
    @State private var preset: String = "INFO"
    @State private var field1: String = "Important"
    @State private var field2: String = "Keep device connected"

    var body: some View {
        GroupedSurfaceCard {
            VStack(alignment: .leading, spacing: 10) {
                Picker("Screen Type", selection: $preset) {
                    Text("INFO — Information").tag("INFO")
                    Text("PASS — Payment Successful").tag("PASS")
                    Text("WAIT — Please Wait").tag("WAIT")
                    Text("FAIL — Payment Failed").tag("FAIL")
                    Text("WARN — Warning").tag("WARN")
                }
                .onChange(of: preset) { _, val in
                    switch val {
                    case "PASS": field1 = "SUCCESS!"; field2 = "Payment successful"
                    case "WAIT": field1 = "Rs. 560.50"; field2 = "Please wait..."
                    case "FAIL": field1 = "Rs. 560.50"; field2 = "Payment Failed"
                    case "WARN": field1 = "Device Not Ready"; field2 = "Please wait"
                    default:     field1 = "Important"; field2 = "Keep device connected"
                    }
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text("Title / Amount").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextField("Title / Amount", text: $field1).textFieldStyle(.roundedBorder)
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text("Message").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextField("Message", text: $field2).textFieldStyle(.roundedBorder)
                }

                Button {
                    Task { await backend.sendCommand("\(preset)**\(field1)**\(field2)", successText: "Status screen sent") }
                } label: {
                    Label("Send Status", systemImage: "paperplane.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(TactilePrimaryButtonStyle())
            }
        }
    }
}

struct QRDisplayPage: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        GroupedSurfaceCard {
            VStack(alignment: .leading, spacing: 10) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Amount").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextField("Rs. 123.45", text: $backend.qrAmount).textFieldStyle(.roundedBorder)
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text("Scan Text").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextField("SCAN TO PAY", text: $backend.qrScanText).textFieldStyle(.roundedBorder)
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text("QR Payload").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextEditor(text: $backend.qrPayload)
                        .font(.system(size: 12, design: .monospaced))
                        .scrollContentBackground(.hidden)
                        .frame(height: 68)
                        .padding(4)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(BrandTheme.fieldFill(for: colorScheme))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .strokeBorder(BrandTheme.cardStroke(for: colorScheme), lineWidth: 1)
                        )
                }

                Button {
                    let cmd = "QR**\(backend.qrAmount)**\(backend.qrScanText)**\(backend.qrPayload.trimmingCharacters(in: .whitespacesAndNewlines))"
                    Task { await backend.sendCommand(cmd, successText: "QR screen sent") }
                } label: {
                    Label("Send QR", systemImage: "qrcode")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(TactilePrimaryButtonStyle())
            }
        }
    }
}

struct TextDisplayPage: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.colorScheme) private var colorScheme
    @State private var title: String = "Main Title"
    @State private var subtitle: String = "Subtitle"
    @State private var message: String = "Message body"

    var body: some View {
        GroupedSurfaceCard {
            VStack(alignment: .leading, spacing: 10) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Title").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextField("Main Title", text: $title).textFieldStyle(.roundedBorder)
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text("Subtitle").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextField("Subtitle", text: $subtitle).textFieldStyle(.roundedBorder)
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text("Message").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    TextEditor(text: $message)
                        .font(.system(size: 12))
                        .scrollContentBackground(.hidden)
                        .frame(height: 68)
                        .padding(4)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(BrandTheme.fieldFill(for: colorScheme))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .strokeBorder(BrandTheme.cardStroke(for: colorScheme), lineWidth: 1)
                        )
                }

                Button {
                    let cmd = "TEXT**\(title)**\(subtitle)**\(message.trimmingCharacters(in: .whitespacesAndNewlines))"
                    Task { await backend.sendCommand(cmd, successText: "Text screen sent") }
                } label: {
                    Label("Send Text", systemImage: "paperplane.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(TactilePrimaryButtonStyle())
            }
        }
    }
}

struct IdleModePage: View {
    @ObservedObject var backend: BackendClient

    var body: some View {
        GroupedSurfaceCard {
            VStack(alignment: .leading, spacing: 10) {
                Picker("Idle Mode", selection: $backend.idleModeIndex) {
                    Text("Sleep/Wake Cycle").tag(0)
                    Text("Static Image").tag(1)
                    Text("Cycle Two Images").tag(2)
                    Text("Sleep After Inactivity").tag(3)
                }

                Picker("Image", selection: $backend.idleImg1) {
                    Text("IMG1").tag("IMG1")
                    Text("IMG2").tag("IMG2")
                }
                .pickerStyle(.segmented)

                if backend.idleModeIndex == 0 {
                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Sleep (sec, min 30)").font(.system(size: 11.5)).foregroundStyle(.secondary)
                            TextField("30", text: $backend.idleSleepSec).textFieldStyle(.roundedBorder)
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Wake (sec)").font(.system(size: 11.5)).foregroundStyle(.secondary)
                            TextField("120", text: $backend.idleWakeSec).textFieldStyle(.roundedBorder)
                        }
                    }
                } else if backend.idleModeIndex == 3 {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Sleep Duration (sec, min 30)").font(.system(size: 11.5)).foregroundStyle(.secondary)
                        TextField("30", text: $backend.idleSleepSec).textFieldStyle(.roundedBorder)
                    }
                }

                if backend.idleModeIndex == 2 {
                    Picker("Second Image", selection: $backend.idleImg2) {
                        Text("IMG1").tag("IMG1")
                        Text("IMG2").tag("IMG2")
                    }
                    .pickerStyle(.segmented)

                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Image 1 (sec)").font(.system(size: 11.5)).foregroundStyle(.secondary)
                            TextField("60", text: $backend.idleTime1Sec).textFieldStyle(.roundedBorder)
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Image 2 (sec)").font(.system(size: 11.5)).foregroundStyle(.secondary)
                            TextField("60", text: $backend.idleTime2Sec).textFieldStyle(.roundedBorder)
                        }
                    }
                }

                Button {
                    let sleepSec = max(30, Int(backend.idleSleepSec) ?? 30)
                    backend.idleSleepSec = String(sleepSec)
                    let wakeSec = Int(backend.idleWakeSec) ?? 120
                    let t1 = Int(backend.idleTime1Sec) ?? 60
                    let t2 = Int(backend.idleTime2Sec) ?? 60
                    let modeStr = ["SLEEP_WAKE", "SINGLE", "CYCLE", "SLEEP"][backend.idleModeIndex]
                    Task {
                        let res = try? await backend.call("set_idle_mode", params: [
                            "mode": modeStr,
                            "img1": backend.idleImg1,
                            "img2": backend.idleImg2,
                            "sleep_ms": sleepSec * 1000,
                            "wake_ms": wakeSec * 1000,
                            "time1_ms": t1 * 1000,
                            "time2_ms": t2 * 1000,
                            "inactivity_ms": sleepSec * 1000,
                        ])
                        if (res?["success"] as? Bool) == true {
                            backend.showFeedback("Idle mode set")
                        } else {
                            backend.showFeedback(res?["error"] as? String ?? "Failed", isError: true)
                        }
                    }
                } label: {
                    Label("Set Idle Mode", systemImage: "moon.stars.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(TactilePrimaryButtonStyle())
            }
            .animation(BrandTheme.spring, value: backend.idleModeIndex)
        }
    }
}
