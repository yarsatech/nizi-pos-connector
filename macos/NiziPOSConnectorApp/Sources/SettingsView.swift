import SwiftUI
import AppKit

struct SettingsView: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @AppStorage(AppearanceMode.storageKey) private var appearanceMode: AppearanceMode = .auto

    @State private var copied = false
    @State private var newOrigin = ""
    @State private var originError: String? = nil
    @State private var originSavedNotice: String? = nil
    @State private var saveError: String? = nil
    @State private var isSaving = false
    @State private var localCorsMode: String = "allowlist"
    @State private var localOrigins: [String] = []
    @State private var hasEditedPolicy = false

    @State private var pendingAddOrigin: String? = nil
    @State private var pendingRemoveOrigin: String? = nil
    @State private var showSaveConfirm = false

    @State private var showCustomKeySheet = false
    @State private var showRegenerateAlert = false
    @State private var showRevertAlert = false

    private func validateOriginCandidate(_ raw: String) -> String? {
        var cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while cleaned.hasSuffix("/") {
            cleaned.removeLast()
        }
        guard !cleaned.isEmpty else {
            originError = "Enter a site origin, e.g. https://pos.example.com"
            return nil
        }
        guard let parsed = URL(string: cleaned),
              let scheme = parsed.scheme?.lowercased(),
              (scheme == "http" || scheme == "https"),
              let host = parsed.host,
              !host.isEmpty else {
            originError = "Origin must start with http:// or https:// and include a valid host."
            return nil
        }
        guard !localOrigins.contains(cleaned) else {
            originError = "Origin already in allowlist."
            return nil
        }
        originError = nil
        return cleaned
    }

    private func requestAddOrigin() {
        guard let valid = validateOriginCandidate(newOrigin) else { return }
        pendingAddOrigin = valid
    }

    private func confirmAddOrigin() {
        guard let origin = pendingAddOrigin else { return }
        pendingAddOrigin = nil
        withAnimation(BrandTheme.spring) {
            if !localOrigins.contains(origin) {
                localOrigins.append(origin)
            }
            newOrigin = ""
            hasEditedPolicy = true
        }
        persistCorsPolicy(closeOnSuccess: false, notice: "Added and saved \(origin)")
    }

    private func isDefaultOrigin(_ origin: String) -> Bool {
        backend.corsDefaultOrigins.contains { $0.caseInsensitiveCompare(origin) == .orderedSame }
    }

    private func requestRemoveOrigin(_ origin: String) {
        pendingRemoveOrigin = origin
    }

    private func confirmRemoveOrigin() {
        guard let origin = pendingRemoveOrigin else { return }
        pendingRemoveOrigin = nil
        withAnimation(BrandTheme.spring) {
            localOrigins.removeAll { $0 == origin }
            hasEditedPolicy = true
        }
        persistCorsPolicy(closeOnSuccess: false, notice: "Removed and saved")
    }

    private func requestSaveSettings() {
        let pending = newOrigin.trimmingCharacters(in: .whitespacesAndNewlines)
        if localCorsMode == "allowlist" && !pending.isEmpty {
            guard let valid = validateOriginCandidate(pending) else { return }
            pendingAddOrigin = valid
            return
        }
        showSaveConfirm = true
    }

    private func persistCorsPolicy(closeOnSuccess: Bool, notice: String? = nil) {
        saveError = nil
        isSaving = true
        let modeToSave = localCorsMode
        let originsToSave = localOrigins
        Task {
            do {
                let res = try await backend.call("set_cors_settings", params: [
                    "mode": modeToSave,
                    "origins": originsToSave,
                ])
                await MainActor.run {
                    backend.corsMode = res["cors_mode"] as? String ?? modeToSave
                    backend.corsAllowedOrigins = res["cors_allowed_origins"] as? [String] ?? originsToSave
                    if let defaults = res["cors_default_origins"] as? [String] { backend.corsDefaultOrigins = defaults }
                    isSaving = false
                    if let notice {
                        withAnimation(BrandTheme.spring) { originSavedNotice = notice }
                        Task {
                            try? await Task.sleep(nanoseconds: 2_000_000_000)
                            await MainActor.run {
                                withAnimation(BrandTheme.spring) { originSavedNotice = nil }
                            }
                        }
                    }
                    if closeOnSuccess {
                        dismiss()
                    }
                }
            } catch {
                await MainActor.run {
                    isSaving = false
                    saveError = error.localizedDescription
                }
            }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            // Top bar
            HStack(spacing: 10) {
                BrandLogoBadge(size: 24)
                Text("Settings")
                    .font(.system(size: 15, weight: .semibold))
                    .tracking(-0.2)
                Spacer()
                Button("Close") { dismiss() }
                    .buttonStyle(.borderless)
                    .foregroundStyle(.secondary)
                    .keyboardShortcut(.cancelAction)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 14)

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    // ── Appearance ────────────────────────────────────────
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Appearance")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .padding(.leading, 2)

                        GroupedSurfaceCard(padding: 14) {
                            HStack(alignment: .center, spacing: 12) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Theme")
                                        .font(.system(size: 12.5, weight: .medium))
                                    Text("Switch between Auto, Light, or Dark appearance.")
                                        .font(.system(size: 11))
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                Picker("Theme", selection: $appearanceMode) {
                                    ForEach(AppearanceMode.allCases) { mode in
                                        Text(mode.label).tag(mode)
                                    }
                                }
                                .labelsHidden()
                                .pickerStyle(.segmented)
                                .frame(width: 185)
                            }
                        }
                    }

                    // ── API Authentication ────────────────────────────────
                    VStack(alignment: .leading, spacing: 8) {
                        Text("API Authentication")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .padding(.leading, 2)

                        GroupedSurfaceCard(padding: 14) {
                            VStack(alignment: .leading, spacing: 12) {
                                HStack(alignment: .center, spacing: 8) {
                                    Text("Active Credential")
                                        .font(.system(size: 12.5, weight: .medium))
                                    Spacer()
                                    HStack(spacing: 6) {
                                        Circle()
                                            .fill(backend.isCustomApiKey ? BrandTheme.green : BrandTheme.red)
                                            .frame(width: 7, height: 7)
                                        Text(backend.isCustomApiKey ? "Custom Merchant Key" : "Auto-Generated (256-bit)")
                                            .font(.system(size: 11.5, weight: .semibold))
                                    }
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 4)
                                    .background(
                                        Capsule().fill((backend.isCustomApiKey ? BrandTheme.green : BrandTheme.red).opacity(0.12))
                                    )
                                }

                                HStack(spacing: 10) {
                                    Button {
                                        NSPasteboard.general.clearContents()
                                        NSPasteboard.general.setString(backend.apiKey, forType: .string)
                                        withAnimation(BrandTheme.spring) { copied = true }
                                        Task {
                                            try? await Task.sleep(nanoseconds: 1_800_000_000)
                                            await MainActor.run {
                                                withAnimation(BrandTheme.spring) { copied = false }
                                            }
                                        }
                                    } label: {
                                        Label(copied ? "Copied" : "Copy Key", systemImage: copied ? "checkmark" : "doc.on.doc")
                                            .frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(TactileSecondaryButtonStyle())

                                    Button {
                                        showRegenerateAlert = true
                                    } label: {
                                        Label("Regenerate Key", systemImage: "arrow.clockwise")
                                            .frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(TactileSecondaryButtonStyle())
                                }
                            }
                        }
                    }

                    // ── Third-Party Integrations ──────────────────────────
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Third-Party Integrations")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .padding(.leading, 2)

                        GroupedSurfaceCard(padding: 14) {
                            VStack(alignment: .leading, spacing: 10) {
                                Text("Optional fixed key (default: auto-generated 256-bit).")
                                    .font(.system(size: 12))
                                    .foregroundStyle(.secondary)

                                HStack(spacing: 10) {
                                    Button {
                                        showCustomKeySheet = true
                                    } label: {
                                        Label("Set Custom Key…", systemImage: "key.fill")
                                    }
                                    .buttonStyle(TactileSecondaryButtonStyle())

                                    if backend.isCustomApiKey {
                                        Button {
                                            showRevertAlert = true
                                        } label: {
                                            Label("Revert to Auto Key", systemImage: "arrow.uturn.backward")
                                        }
                                        .buttonStyle(TactileSecondaryButtonStyle())
                                    }

                                    Spacer()
                                }
                            }
                        }
                    }

                    // ── Web Access & CORS Policy ──────────────────────────
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Web Access & CORS Policy")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .padding(.leading, 2)

                        GroupedSurfaceCard(padding: 14) {
                            VStack(alignment: .leading, spacing: 12) {
                                HStack(alignment: .center, spacing: 12) {
                                    Text("Origin Policy")
                                        .font(.system(size: 12.5, weight: .medium))
                                    Spacer()
                                    Picker("Origin Policy", selection: Binding(
                                        get: { localCorsMode },
                                        set: { val in
                                            localCorsMode = val
                                            hasEditedPolicy = true
                                        }
                                    )) {
                                        Text("Allowlist").tag("allowlist")
                                        Text("Allow All").tag("allow_all")
                                    }
                                    .labelsHidden()
                                    .pickerStyle(.segmented)
                                    .frame(width: 176)
                                }

                                if localCorsMode == "allowlist" {
                                    Divider()

                                    // Clean top input bar with Enter-to-add support
                                    HStack(spacing: 8) {
                                        TextField("https://pos.example.com", text: $newOrigin)
                                            .textFieldStyle(.roundedBorder)
                                            .onSubmit { requestAddOrigin() }
                                            .onChange(of: newOrigin) { _, _ in
                                                if originError != nil { originError = nil }
                                            }

                                        Button {
                                            requestAddOrigin()
                                        } label: {
                                            Label("Add", systemImage: "plus")
                                        }
                                        .buttonStyle(TactileSecondaryButtonStyle())
                                        .disabled(newOrigin.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                                    }

                                    if let originError {
                                        Text(originError)
                                            .font(.system(size: 11, weight: .medium))
                                            .foregroundStyle(BrandTheme.red)
                                    } else if let originSavedNotice {
                                        Text(originSavedNotice)
                                            .font(.system(size: 11, weight: .medium))
                                            .foregroundStyle(BrandTheme.green)
                                    }

                                    // Clean aligned list with direct per-row delete prompt
                                    ScrollView {
                                        if localOrigins.isEmpty {
                                            Text("No allowed origins configured")
                                                .font(.system(size: 11.5))
                                                .foregroundStyle(.secondary)
                                                .frame(maxWidth: .infinity, minHeight: 110)
                                        } else {
                                            LazyVStack(spacing: 0) {
                                                ForEach(Array(localOrigins.enumerated()), id: \.element) { idx, origin in
                                                    if idx > 0 {
                                                        Divider()
                                                    }
                                                    HStack(spacing: 8) {
                                                        Text(origin)
                                                            .font(.system(size: 11.5, design: .monospaced))
                                                            .lineLimit(1)
                                                            .truncationMode(.middle)
                                                            .frame(maxWidth: .infinity, alignment: .leading)

                                                        if isDefaultOrigin(origin) {
                                                            Text("Default")
                                                                .font(.system(size: 10.5, weight: .medium))
                                                                .foregroundStyle(.secondary)
                                                                .help("Built-in site, updated with the app")
                                                        } else {
                                                            Button {
                                                                requestRemoveOrigin(origin)
                                                            } label: {
                                                                Image(systemName: "minus.circle.fill")
                                                                    .font(.system(size: 13))
                                                                    .foregroundStyle(.secondary)
                                                            }
                                                            .buttonStyle(.borderless)
                                                            .help("Remove \(origin)")
                                                        }
                                                    }
                                                    .padding(.horizontal, 10)
                                                    .padding(.vertical, 7)
                                                }
                                            }
                                        }
                                    }
                                    .frame(height: 152)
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
                    }

                    if let saveError {
                        StatusFeedbackPill(message: saveError, isError: true)
                    }
                }
                .padding(18)
            }

            Divider()

            HStack(spacing: 10) {
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(TactileSecondaryButtonStyle())
                Button {
                    requestSaveSettings()
                } label: {
                    if isSaving {
                        ProgressView().controlSize(.small)
                    } else {
                        Text("Save Changes")
                    }
                }
                .buttonStyle(TactilePrimaryButtonStyle())
                .disabled(isSaving)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 12)
        }
        .frame(width: 520, height: 620)
        .tint(BrandTheme.red)
        .onChange(of: appearanceMode) { _, mode in
            NSApp.appearance = mode.nsAppearance
        }
        .onAppear {
            localCorsMode = backend.corsMode
            localOrigins = backend.corsAllowedOrigins
            hasEditedPolicy = false
            Task { await backend.refreshState() }
        }
        .onChange(of: backend.corsAllowedOrigins) { _, updated in
            if !hasEditedPolicy {
                localOrigins = updated
                localCorsMode = backend.corsMode
            }
        }
        .sheet(isPresented: $showCustomKeySheet) {
            CustomApiKeySheet(backend: backend)
                .preferredColorScheme(appearanceMode.colorScheme)
        }
        .alert("Add Origin", isPresented: Binding(
            get: { pendingAddOrigin != nil },
            set: { if !$0 { pendingAddOrigin = nil } }
        )) {
            Button("Cancel", role: .cancel) { pendingAddOrigin = nil }
            Button("Add") { confirmAddOrigin() }
        } message: {
            Text("Allow \(pendingAddOrigin ?? "").")
        }
        .alert("Remove Origin", isPresented: Binding(
            get: { pendingRemoveOrigin != nil },
            set: { if !$0 { pendingRemoveOrigin = nil } }
        )) {
            Button("Cancel", role: .cancel) { pendingRemoveOrigin = nil }
            Button("Remove", role: .destructive) { confirmRemoveOrigin() }
        } message: {
            Text("Remove \(pendingRemoveOrigin ?? "").")
        }
        .alert("Save Origin Policy", isPresented: $showSaveConfirm) {
            Button("Cancel", role: .cancel) {}
            Button("Save") { persistCorsPolicy(closeOnSuccess: true) }
        } message: {
            Text("Save updated CORS origins.")
        }
        .alert("Regenerate API Key", isPresented: $showRegenerateAlert) {
            Button("Cancel", role: .cancel) {}
            Button("Regenerate", role: .destructive) {
                Task {
                    if let res = try? await backend.call("regenerate_api_key") {
                        backend.apiKey = res["api_key"] as? String ?? backend.apiKey
                        backend.isCustomApiKey = false
                    }
                }
            }
        } message: {
            Text("Replace active key and reconnect apps.")
        }
        .alert("Revert to Auto Key", isPresented: $showRevertAlert) {
            Button("Cancel", role: .cancel) {}
            Button("Revert Key", role: .destructive) {
                Task {
                    if let res = try? await backend.call("regenerate_api_key") {
                        backend.apiKey = res["api_key"] as? String ?? backend.apiKey
                        backend.isCustomApiKey = false
                    }
                }
            }
        } message: {
            Text("Restore an auto-generated 256-bit API key.")
        }
    }
}

struct CustomApiKeySheet: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.dismiss) private var dismiss

    @State private var keyText: String = ""
    @State private var errorMsg: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Custom API Key")
                .font(.system(size: 16, weight: .bold))
                .tracking(-0.2)

            Text("Enter a 16–128 character secret key.")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Secret Key")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("\(keyText.trimmingCharacters(in: .whitespacesAndNewlines).count) / 128")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(.secondary)
                }

                TextField("Enter custom key (16–128 characters)", text: $keyText)
                    .textFieldStyle(.roundedBorder)

                if let err = errorMsg {
                    Text(err)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(BrandTheme.red)
                }
            }

            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(TactileSecondaryButtonStyle())
                Button("Save Key") {
                    Task {
                        do {
                            let res = try await backend.call("set_custom_api_key", params: ["key": keyText])
                            backend.apiKey = res["api_key"] as? String ?? keyText
                            backend.isCustomApiKey = true
                            dismiss()
                        } catch {
                            errorMsg = error.localizedDescription
                        }
                    }
                }
                .buttonStyle(TactilePrimaryButtonStyle())
            }
        }
        .padding(22)
        .frame(width: 440)
        .tint(BrandTheme.red)
    }
}

struct ChangeBlePinSheet: View {
    @ObservedObject var backend: BackendClient
    @Environment(\.dismiss) private var dismiss

    @State private var oldPin: String = ""
    @State private var newPin: String = ""
    @State private var showOld: Bool = false
    @State private var showNew: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Change BLE PIN")
                .font(.system(size: 16, weight: .bold))
                .tracking(-0.2)

            Text("Enter current and new 6-digit PIN.")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)

            VStack(spacing: 10) {
                HStack {
                    Group {
                        if showOld {
                            TextField("Current PIN", text: $oldPin)
                        } else {
                            SecureField("Current PIN", text: $oldPin)
                        }
                    }
                    .textFieldStyle(.roundedBorder)
                    Button {
                        showOld.toggle()
                    } label: {
                        Image(systemName: showOld ? "eye.slash" : "eye")
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                }

                HStack {
                    Group {
                        if showNew {
                            TextField("New PIN", text: $newPin)
                        } else {
                            SecureField("New PIN", text: $newPin)
                        }
                    }
                    .textFieldStyle(.roundedBorder)
                    Button {
                        showNew.toggle()
                    } label: {
                        Image(systemName: showNew ? "eye.slash" : "eye")
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                }
            }

            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(TactileSecondaryButtonStyle())
                Button("Change") {
                    let o = oldPin.trimmingCharacters(in: .whitespacesAndNewlines)
                    let n = newPin.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !o.isEmpty, !n.isEmpty else { return }
                    Task {
                        let res = try? await backend.call("change_ble_pin", params: ["old_pin": o, "new_pin": n])
                        let resp = (res?["response"] as? String ?? "").uppercased()
                        let isErr = ["ERROR", "FAIL", "WRONG", "INVALID"].contains { resp.contains($0) }
                        if (res?["success"] as? Bool) == true && !isErr {
                            backend.showFeedback("BLE PIN changed. Device is rebooting…", isError: false)
                        } else {
                            let err = (res?["response"] as? String) ?? (res?["error"] as? String) ?? "PIN change failed"
                            backend.showFeedback(err, isError: true)
                        }
                        dismiss()
                    }
                }
                .buttonStyle(TactilePrimaryButtonStyle())
            }
        }
        .padding(22)
        .frame(width: 390)
        .tint(BrandTheme.red)
    }
}

struct OtaUpdateSheet: View {
    @ObservedObject var backend: BackendClient

    var body: some View {
        if let ota = backend.otaUpdate {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 10) {
                    BrandLogoBadge(size: 32)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Update Available")
                            .font(.system(size: 15, weight: .bold))
                        Text("Install v\(ota.latestVersion) (current: v\(ota.currentVersion)).")
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }
                }

                if backend.otaInstalling {
                    if backend.otaProgressTotal > 0 {
                        ProgressView(
                            value: Double(backend.otaProgressWritten),
                            total: Double(backend.otaProgressTotal)
                        )
                    } else {
                        ProgressView()
                    }
                    Text("Downloading and verifying release package…")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                } else {
                    Text("Install v\(ota.latestVersion) now?")
                        .font(.system(size: 12.5))
                        .foregroundStyle(.secondary)
                }

                if let err = backend.otaError {
                    Text(err)
                        .font(.system(size: 11.5))
                        .foregroundStyle(BrandTheme.red)
                }

                HStack {
                    Spacer()
                    Button("Later") { backend.otaUpdate = nil }
                        .buttonStyle(TactileSecondaryButtonStyle())
                        .disabled(backend.otaInstalling)
                    Button("Update Now") {
                        Task { await backend.installOta() }
                    }
                    .buttonStyle(TactilePrimaryButtonStyle())
                    .disabled(backend.otaInstalling)
                }
            }
            .padding(22)
            .frame(width: 420)
            .tint(BrandTheme.red)
        }
    }
}
