# OTA, Versioning and VAPT Engineering Handoff

This specification records the architecture of the Nizi POS Connector over-the-air (OTA) update subsystem, the release and versioning contract, API key continuity across upgrades, and the security controls that close the VAPT baseline findings (NIZI-004, NIZI-005, NIZI-009). It is the reference for engineers maintaining the release pipeline and for auditors verifying controls against ISO/IEC 27001:2022, ISO/IEC 25010:2023, ISO/IEC 29119 and OWASP ASVS v4.0.3.

---

## 1. Repository and Submodule Architecture

| Component | Location | Responsibility |
| :--- | :--- | :--- |
| Desktop service | repository root | Flask/Socket.IO API on `127.0.0.1:9121`, UART device manager, PyQt6 tray UI, OTA client and updater. |
| macOS frontend | `macos/NiziPOSConnectorApp` | SwiftUI application. Spawns the Python backend with `--headless` and communicates over line-delimited JSON-RPC on stdio (`backend_rpc.py`). |
| Web dashboard | `static/` | Diagnostic dashboard served by `web_server.py`. |
| Browser extension | `extension/` (git submodule) | Chrome/Firefox extension for merchant payment pages. Released independently; the superproject pins an exact commit. |

The submodule pointer must reference a commit published on the extension remote before the superproject is merged or tagged; an unpublished pointer cannot be checked out by any consumer of the repository.

## 2. Naming Standard

| Context | Canonical form | Example |
| :--- | :--- | :--- |
| Application display name | Nizi POS Connector | Window titles, installer, dialogs, extension copy referring to the desktop app |
| Hardware | NiziPOS | "No NiziPOS devices found" |
| Binary and package prefix | `NiziPOSConnector` | `NiziPOSConnector.exe`, `NiziPOSConnector-win-ota-2.2.0.zip` |
| Build environment variables | `NIZI_BUILD_VERSION`, `NIZI_POS_CONNECTOR_GITHUB_REPO` | Set by `release.yml` |
| Per-user data directory | `Yarsa Tech/Nizi POS Connector` (Windows), `Nizi POS Connector` (macOS, Linux) | Resolved through `platformdirs` |

## 3. Versioning Contract

- Release versions follow Semantic Versioning 2.0.0. Tags take the form `vMAJOR.MINOR.PATCH[-PRERELEASE]`.
- `ota/versioning.py` is the single comparison implementation for application and firmware versions. Pre-release versions sort below their release (`2.3.0-rc.1 < 2.3.0`), build metadata is ignored, and trailing zero components are insignificant (`2.3 == 2.3.0`).
- An unparseable installed version compares as `0.0.0`, so a corrupted version string always resolves to "update available" rather than suppressing updates.
- Platform package formats receive a normalised version: Debian and RPM replace `-` with `~` so pre-releases sort below the release; pacman replaces `-` with `_`; macOS bundles use the numeric core only.

## 4. OTA Architecture

### 4.1 Components

| Module | Layer | Responsibility |
| :--- | :--- | :--- |
| `ota/repository.py` | Resolution | Normalises `owner/name`, HTTPS and SSH repository references; derives the repository from `git remote origin` for source runs. No third-party dependencies. |
| `ota/github.py` | Discovery | Queries `/releases/latest`, downloads the platform manifest and validates it (`parse_update_info`). |
| `ota/service.py` | Domain | `OtaService`: `check`, `download`, `install`, `discard`. UI-agnostic; used by both the PyQt presenter and the JSON-RPC backend. Raises `OtaError` / `OtaCancelled`. |
| `ota/update_manager.py` | Presentation (PyQt6) | Background check worker, prompt, progress dialog and cancellation. Contains no download or verification logic. |
| `backend_rpc.py` | Presentation (SwiftUI) | `check_ota` and `install_ota` RPC methods over a process-wide `OtaService`. |
| `ota/ota_updater.py` | Installer | Standalone executable that swaps the installation in place with a swap journal, rollback, interrupted-swap recovery and privilege elevation. |

### 4.2 Repository Resolution

`Config.github_repo` resolves in the following order; the first non-empty value applies:

1. Environment variable `NIZI_POS_CONNECTOR_GITHUB_REPO`.
2. `github_repo` in the per-user `config.json`.
3. `github_repo` in the bundled distribution `config.json`.
4. Source runs only (not frozen): the `origin` remote of the working tree.

The tracked repository-root `config.json` carries an empty `github_repo`. `build.spec` writes a stamped copy to `build/dist-config/config.json` containing `NIZI_BUILD_VERSION` and the resolved repository, and bundles that copy. Forks therefore publish OTA updates from their own releases without source changes, and the repository name is no longer a fixed constant.

When no repository resolves, OTA is disabled and the application logs the condition; no network request is issued.

### 4.3 Update Sequence

```mermaid
sequenceDiagram
    participant UI as PyQt6 / SwiftUI
    participant S as OtaService
    participant GH as GitHub Releases
    participant U as ota-updater
    UI->>S: check()
    S->>GH: GET /releases/latest, manifest-<platform>.json
    GH-->>S: version, sha256, zip_asset_name
    S-->>UI: UpdateInfo (cached as pending)
    UI->>S: download(pending)
    S->>GH: GET OTA zip (HTTPS)
    S->>S: SHA-256 verify; delete staging on mismatch
    UI->>S: install(staged)
    S->>S: extract new ota-updater from verified archive into staging
    S->>U: launch staged helper with --target-dir --update-zip
    UI->>UI: disconnect device, exit
    U->>U: elevate if target not writable
    U->>U: backup, extract (zip-slip checked), swap incl. ota-updater
    U-->>U: rollback from backup on failure
    U->>UI: relaunch as invoking user
```

### 4.4 Integrity and Trust Controls

| Control | Implementation |
| :--- | :--- |
| Transport | Manifest and archive URLs must use `https://`; plain HTTP manifests are rejected. |
| Integrity | The manifest digest must be 64 hexadecimal characters. The archive is hashed after download and discarded on mismatch. |
| Parameter isolation | `install_ota` accepts no parameters. Only the update discovered by the preceding `check_ota` call can be installed, so a JSON-RPC caller cannot supply a download URL or digest. |
| Archive extraction | Every member path is resolved against the target and rejected if it escapes it (CWE-22). |
| Updater currency | Every OTA archive ships `ota-updater`; `publish` refuses an archive without it. The application extracts that helper from the digest-verified archive into the staging directory and runs it from there, so each release is installed by its own updater and the swap replaces the installed helper. Archives without a helper fall back to a staged copy of the installed one, which is carried forward. If the staging directory cannot execute programs (`noexec`), the installed helper is started instead. Staging directories the updater could not delete (Windows locks a running executable) are purged before the next download once older than one hour. |
| Staging | Download staging uses `tempfile.mkdtemp` (mode `0700` on POSIX) and is removed after install or failure. |
| Atomicity | The new version is first copied into `.nizi-ota-incoming` inside the installation directory while the previous version stays intact. The swap then consists only of same-volume renames: previous entries into `.nizi-ota-backup`, new entries into place. The journal `.nizi-ota-swap.json` (written atomically with `fsync`) records the phase (`staging`, `swapping`, `installed`) and the previous and incoming entry names. Any failure restores the previous version. If restoration itself fails, the backup and journal are retained and the next updater run completes the recovery before installing. |
| Privilege | Elevation (UAC, `pkexec`, `osascript`) applies only to the file swap. The application is always relaunched as the invoking user, never from the elevated process. A refused elevation returns exit code `3` and the original installation keeps running. |
| Preservation | Windows `unins000.*`, the per-user `config.json` and `api_key.protected` are outside the swap scope and survive every upgrade. The installed `ota-updater` is kept in place only when the running helper is that installed copy. |

Manifest signing (for example Ed25519) is not implemented. The current trust anchor is the GitHub release published by the repository's own workflow over HTTPS together with the SHA-256 digest; signing is recorded as a residual item in section 7.

### 4.5 Updater Exit Codes

| Code | Meaning |
| :---: | :--- |
| `0` | Update applied. |
| `1` | Update failed; previous version restored (or backup retained and reported). |
| `3` | Elevation refused or unavailable; no files changed. |

## 5. Release Pipeline

`.github/workflows/release.yml` replaces the former per-platform release workflows.

| Job | Function |
| :--- | :--- |
| `metadata` | Validates the version as SemVer. Tag pushes publish; `workflow_dispatch` builds `0.0.0-dev.<run>` artifacts without publishing. A version containing `-` is marked as a pre-release. |
| `build-windows`, `build-linux`, `build-macos` | Run the full unit suite, build installers, create the OTA archive and `manifest-<platform>.json`, and upload artifacts. Each exports `NIZI_BUILD_VERSION` and `NIZI_POS_CONNECTOR_GITHUB_REPO` (the workflow's own repository). |
| `publish` | Verifies every manifest digest against its archive, creates a draft release, uploads archives and installers before manifests, then publishes. Pre-releases are published with `--latest=false`, so `/releases/latest` never offers a pre-release to production clients. |

The workflow token defaults to `contents: read`; only `publish` holds `contents: write`.

Published assets per release: `NiziPOSConnector-Installer-<version>.exe` (Windows), `.deb`, `.rpm` and `.pkg.tar.zst` (Linux), `NiziPOSConnector-Installer-<version>-macOS.pkg` (macOS), and `NiziPOSConnector-<platform>-ota-<version>.zip` with `manifest-<platform>.json` for each platform.

`ci.yml` checks out the private extension submodule when the `EXTENSION_REPO_TOKEN` secret (read-only access to the extension repository) is configured; the NIZI-009 tests and the extension's own syntax check and unit tests then run on every push. The extension repository has its own CI (tests, package verification, Mozilla addons-linter) and release workflow (Chrome and Firefox packages).

## 6. API Key Continuity

| Aspect | Specification |
| :--- | :--- |
| Storage | `api_key.protected` in the per-user data directory. Windows: DPAPI (`CryptProtectData`). macOS and Linux: file created atomically with mode `0600`. |
| Installer upgrades | `[InstallDelete]` in `win_setup.iss` is scoped to `{app}\*`. `%LOCALAPPDATA%` is never cleared on install, so the active key survives reinstall and upgrade. Only the uninstaller removes per-user data. |
| OTA upgrades | The updater writes only inside the installation directory; the key store is untouched. |
| Custom keys | `CUSTOM_API_KEY_MIN_LEN = 16`, `CUSTOM_API_KEY_MAX_LEN = 128` (`security.py`). Validation additionally enforces Shannon entropy, rejects ascending/descending runs and periodic repetition, and requires mixed character classes. `validate_custom_api_key` is the single enforcement point, reached from the PyQt dialog and from the `set_custom_api_key` JSON-RPC method used by the SwiftUI sheet; both frontends display the same bounds. |
| Legacy static key | No static or shared key is embedded in source or binaries. Installations migrating from v2.1.0 configure their existing integration key manually as a custom key; the 128-character upper bound accommodates SHA-512 hex keys. |

## 7. VAPT Control Matrix

| ID | Threat | Standard | Control | Verification |
| :--- | :--- | :--- | :--- | :--- |
| OTA-01 | Tampered or substituted update archive | ISO 27001 A.8.32, CWE-494, ASVS V10.3 | HTTPS-only manifest, SHA-256 verification, staging deletion on mismatch | `test_download_rejects_digest_mismatch_and_cleans_staging`, `test_parse_update_info_rejects_invalid_digest_and_plain_http` |
| OTA-02 | Caller-supplied update URL over JSON-RPC | ASVS V5.1, CWE-20 | `install_ota` parameterless; installs only the checked update | `test_install_ota_ignores_caller_supplied_urls`, `test_install_ota_requires_prior_check` |
| OTA-03 | Zip-slip path traversal | CWE-22, ASVS V12.3 | Member path containment check before extraction | `test_zip_slip_vulnerability_defense` |
| OTA-04 | Partial install leaves unusable application | ISO 25010 Reliability (Recoverability) | Copy before swap; rename-only swap; rollback; backup and journal retained on rollback failure | `test_failed_install_rolls_back_previous_version`, `test_failure_mid_swap_restores_previous_version`, `test_failed_rollback_keeps_backup_and_next_run_recovers` |
| OTA-12 | Updater terminated mid-swap (power loss, forced kill) | ISO 25010 Reliability (Recoverability), ISO 27001 A.8.14 | Swap journal read at the start of every updater run: `staging` discards the incoming copy, `swapping` restores exactly the moved entries and removes only entries the update introduced, `installed` removes the backup; an unreadable journal restores only backed-up entries | `test_recovery_after_kill_mid_swap_restores_exact_previous_install`, `test_corrupt_journal_restores_only_backed_up_entries`, `test_interruption_while_copying_leaves_install_untouched`, `test_interruption_after_commit_keeps_new_version`, `test_next_update_recovers_interrupted_swap_then_installs` |
| OTA-05 | Application running with elevated rights after update | ISO 27001 A.8.2, CWE-250 | Elevated process never relaunches the application | `test_elevated_invocation_never_relaunches`, `test_privileged_install_relaunches_as_invoking_user` |
| OTA-06 | Pre-release delivered to production | ISO 25010 Reliability | SemVer precedence; pre-releases published as not-latest | `test_parse_update_info_ignores_prerelease_of_installed_version`, `test_prerelease_sorts_below_release` |
| OTA-07 | Credential loss on upgrade | ISO 27001 A.8.13 | Key store outside install scope; scoped `[InstallDelete]` | `test_ota_upgrade_preserves_user_config_and_protected_api_key`, `tests/test_install_uninstall_integrity.py` |
| OTA-08 | Defective updater persisting across OTA upgrades | ISO 25010 Maintainability (Modifiability), ISO 27001 A.8.8 | Each archive ships and runs its own updater, which replaces the installed copy; publish blocks archives without it | `test_archive_updater_is_preferred`, `test_staged_helper_replaces_installed_updater`, `test_failed_install_restores_installed_updater` |
| OTA-09 | Archive substituted between verification and elevated install (TOCTOU) | CWE-367, ISO 27001 A.8.32 | The unelevated helper pins the archive digest (`--sha256`); the elevated helper copies the archive into its private staging directory and verifies the copy, and refuses to run without a digest | `test_elevated_invocation_without_digest_is_refused`, `test_digest_mismatch_leaves_install_untouched`, `test_privileged_install_relaunches_as_invoking_user` |
| OTA-10 | Elevated helper affecting other users or system files | ISO 27001 A.8.2, CWE-59, CWE-78 | Process termination limited to the invoking user (`pgrep -U`); updater log opened with `O_NOFOLLOW` as a regular file; dialog text passed to `osascript` as arguments | Code review of `ota/ota_updater.py` |
| OTA-11 | User-writable application started for every user (macOS) | ISO 27001 A.8.3, CWE-732 | The bundle remains `root:wheel` after package install and OTA update; updates of a root-owned bundle require administrator approval | Code review of `build_mac.sh`, `_finalize_macos_bundle` |
| API-05 | DNS rebinding against the loopback API | OWASP ASVS V14.5, CWE-350 | `Host` header restricted to loopback authorities (HTTP 421) on REST and Socket.IO | `test_non_loopback_host_is_rejected` |
| API-06 | Revoked API key retaining realtime access | ASVS V3.3, ISO 27001 A.5.18 | Socket.IO sessions bound to the key digest at connect; a key change disconnects sessions opened with the previous key | `test_key_rotation_revokes_socketio_sessions` |
| API-07 | Memory exhaustion through rotating `Origin` values | CWE-400, ISO 25010 Reliability | Throttle tables bounded (LRU, 1024 entries); origin component truncated to 128 characters | `test_failed_auth_tracking_is_bounded` |
| API-08 | Third-party script executed in the dashboard origin | OWASP ASVS V14.2.3, CWE-829, ISO 27001 A.8.28 | Socket.IO client 4.7.5 vendored in `static/vendor/` (byte-identical to the upstream release); the CSP `script-src` admits no external host | `test_dashboard_loads_no_third_party_script` |
| API-09 | Firefox extension unable to reach the API | ISO 25010 Compatibility | CORS preflights from extension origins (`moz-extension://`) are answered without the key, with `X-API-Key` and `Content-Type` allowed | `test_firefox_extension_preflight_is_answered_without_key`; extension Firefox end-to-end suite |
| LOG-01 | Payment data and credentials exposed through logs | ISO 27001 A.8.15, CWE-532 | Serial frames logged by verb at INFO (full frames at DEBUG only); configuration directory `0700` and log file `0600` on POSIX; log rotated at 2 MiB, three generations | `test_frame_verb_hides_payload`, `test_config_dir_is_owner_only` |
| PKG-01 | Package removal deleting other users' data | ISO 27001 A.8.10 | Linux remove scripts delete only the install prefix; Arch package entries owned by root (`--owner=0 --group=0`) | Code review of `build_linux.sh` |
| REL-01 | Process abort or silent failure | ISO 25010 Reliability (Fault Tolerance) | Global exception hooks; busy port reported to the operator; serial errors during transfers and auto-connect never escape; malformed JSON-RPC input answered with an error; SwiftUI frontend fails pending calls, applies per-call timeouts and restarts a terminated backend with back-off | `tests/test_resilience.py` |
| API-01 | Brute force of the API key | ASVS V2.2, NIST SP 800-63B | 10 failures per 60 s window block the caller for 60 s; buckets are partitioned by `Origin`, so one web origin cannot lock out the native POS integration | `test_failed_auth_rate_limiting`, `test_rate_limit_is_partitioned_by_origin` |
| API-02 | Cross-origin Socket.IO hijacking | ASVS V3.4, ISO 27001 A.8.20 | Socket.IO transport applies the REST CORS allowlist; per-client replies are not broadcast | `test_cors_allowlist_enforcement` |
| API-03 | Malformed parameters causing faults | ASVS V5.1, CWE-20 | Typed validation for idle-mode slots and timings, strict JSON boolean for BLE, bounded flash-preparation window | `test_idle_mode_rejects_malformed_values`, `test_ble_requires_json_boolean` |
| API-04 | Information disclosure through errors | ASVS V7.4, CWE-209 | Generic image processing error; details logged locally | `test_image_errors_do_not_echo_exception_text` |
| NIZI-004 | UART command injection | ASVS V5, ISO 27001 A.8.2 | Pre-serial frame validation, verb allowlist, 4096-character / 8-field frame bound, admin verbs excluded from network APIs | `test_nizi_004_raw_command_deprecation`, `test_api_command_sanitization` |
| NIZI-005 | Binary planting in a user-writable path | CWE-732, ISO 27001 A.8.2 | Administrative per-machine install in Program Files with `users-readexec` ACLs; fixed install directory | `test_windows_inno_setup_installer_specification` |
| NIZI-009 | Forged payment completion | CWE-345, ISO 27001 A.8.26 | Session-bound payment state machine in the extension core; no substring fallbacks | `test_nizi_009_core_anti_forgery_state_machine`, `test_nizi_009_all_site_adapters_exact_code_mapping_and_zero_fallbacks` |
| EXT-01 | Payment send blocked by local back-off | ISO 25010 Reliability (Availability) | Extension back-off (401/429) applies to background polling only; cashier-initiated sends always reach the app; `Retry-After` capped at 5 minutes | Extension `background.js` review; manual verification |

## 8. Residual Items

| Item | Rationale | Disposition |
| :--- | :--- | :--- |
| Platform code signing | Paid certificates (Windows Authenticode, Apple Developer ID and notarization) are not used. Windows SmartScreen and UAC report an unknown publisher; macOS Gatekeeper warns on first launch of the ad-hoc signed bundle. | Accepted by decision. OTA integrity relies on HTTPS and the SHA-256 digest (section 4.4). |
| Signed release manifests | SHA-256 over HTTPS authenticates content against the release but not the publisher identity independently of GitHub. | Deferred by decision; candidate scheme is an Ed25519 key with the public key embedded at build time. |
| Interrupted OTA swap | The swap journal (OTA-12) is resolved by the next updater run. If termination during the rename phase leaves the application unable to start, no updater run follows until the operator acts. | Reinstall from the release installer; the installer replaces the installation directory, journal included. |
| Dashboard key storage | The dashboard keeps the API key in `localStorage` for its own loopback origin. `sessionStorage` offers no protection against script running in that origin and would require re-entry on every visit. | Accepted. |
| Extension tests in desktop CI | The extension repository is private; without the `EXTENSION_REPO_TOKEN` secret the NIZI-009 tests are skipped in desktop CI (the extension repository's own CI still runs its suite). | Add `EXTENSION_REPO_TOKEN` (fine-grained token, read-only contents on the extension repository) to the desktop repository secrets. |

## 9. Verification Procedure

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests
```

The suite must report zero failures. Tests that require the extension submodule are skipped when it is not checked out; run `git submodule update --init` before an audit run so the NIZI-009 tests execute.

Related documents: [ISO_COMPLIANCE_AND_VAPT.md](./ISO_COMPLIANCE_AND_VAPT.md), [BUILD_GUIDE.md](./BUILD_GUIDE.md), [API_DOCUMENTATION.md](./API_DOCUMENTATION.md).
