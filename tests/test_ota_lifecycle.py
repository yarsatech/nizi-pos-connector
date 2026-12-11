"""
Formal automated test suite for OTA Update Lifecycle, Manifest Verification,
and In-Place Upgrade Engine against ISO 25010 & OWASP Security Standards.
"""

import hashlib
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from config import OTA_TEMP_DIR_NAME
from ota.github import UpdateInfo, parse_update_info
from ota.ota_updater import (
    EXIT_ELEVATION_REFUSED,
    _extract_update_zip,
    _find_app_root,
    _is_install_dir_writable,
    _is_macos_bundle_writable,
    _preserve_installed_entry,
    _resolve_main_exe_path,
    _terminate_posix_app_processes,
    main as ota_updater_main,
)
import ota.ota_updater as ota_updater_module
from ota.repository import git_origin_repo, normalize_github_repo
from ota.service import (
    OtaService,
    candidate_binary_names,
    default_manifest_asset_name,
    resolve_binary,
    resolve_ota_target_dir,
    sha256_file,
)
from ota.update_manager import DownloadWorker

_IS_WINDOWS = sys.platform.startswith("win")
_EXE_SUFFIX = ".exe" if _IS_WINDOWS else ""


class TestOtaLifecycleEngine(unittest.TestCase):
    """Verifies end-to-end OTA upgrade logic, SHA-256 integrity, and security hardening."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config_dir = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_platform_default_manifest_asset_name(self):
        """Platform manifest mapping must accurately match OS targets."""
        with patch("sys.platform", "win32"):
            self.assertEqual(default_manifest_asset_name(), "manifest-win.json")
        with patch("sys.platform", "linux"):
            self.assertEqual(default_manifest_asset_name(), "manifest-linux.json")
        with patch("sys.platform", "darwin"):
            self.assertEqual(default_manifest_asset_name(), "manifest-macos.json")
        with patch("sys.platform", "unknown_os"):
            self.assertIsNone(default_manifest_asset_name())

    def test_repo_normalization(self):
        """normalize_github_repo must validate and sanitize repository paths."""
        self.assertEqual(normalize_github_repo("owner/repo"), "owner/repo")
        self.assertEqual(normalize_github_repo("  YarsaTech/Nizi-POS-Connector  "), "YarsaTech/Nizi-POS-Connector")
        self.assertEqual(normalize_github_repo("https://github.com/alphaseneca/nizi-pos-connector.git"), "alphaseneca/nizi-pos-connector")
        self.assertEqual(normalize_github_repo("git@github.com:yarsatech/nizi-pos-connector.git"), "yarsatech/nizi-pos-connector")
        self.assertIsNone(normalize_github_repo("invalid_format_no_slash"))
        self.assertIsNone(normalize_github_repo(""))
        self.assertIsNone(normalize_github_repo(None))

    def test_git_origin_repo_resolution(self):
        """Fork and upstream clones resolve their own repository from remote.origin.url."""
        completed = MagicMock(returncode=0, stdout="https://github.com/alphaseneca/nizi-pos-connector.git\n")
        with patch("ota.repository.subprocess.run", return_value=completed):
            self.assertEqual(git_origin_repo(), "alphaseneca/nizi-pos-connector")
        with patch("ota.repository.subprocess.run", return_value=MagicMock(returncode=1, stdout="")):
            self.assertIsNone(git_origin_repo())
        with patch("ota.repository.subprocess.run", side_effect=FileNotFoundError("git")):
            self.assertIsNone(git_origin_repo())

    def test_parse_update_info_rejects_invalid_digest_and_plain_http(self):
        """Manifests must carry a 64-hex SHA-256 digest and an HTTPS archive URL."""
        release = {"assets": [{"name": "manifest-win.json", "browser_download_url": "https://e.com/m.json"}]}
        for manifest in (
            {"version": "9.0.0", "sha256": "not-a-digest", "zip_url": "https://e.com/u.zip"},
            {"version": "9.0.0", "sha256": "a" * 64, "zip_url": "http://e.com/u.zip"},
            ["not", "an", "object"],
        ):
            with patch("ota.github.download_text", return_value=json.dumps(manifest)):
                self.assertIsNone(
                    parse_update_info(release, current_version="1.0.0", manifest_asset_name="manifest-win.json")
                )

    def test_parse_update_info_ignores_prerelease_of_installed_version(self):
        """A pre-release manifest never supersedes its own final release."""
        release = {"assets": [{"name": "manifest-win.json", "browser_download_url": "https://e.com/m.json"}]}
        manifest = {"version": "2.3.0-rc1", "sha256": "a" * 64, "zip_url": "https://e.com/u.zip"}
        with patch("ota.github.download_text", return_value=json.dumps(manifest)):
            self.assertIsNone(
                parse_update_info(release, current_version="2.3.0", manifest_asset_name="manifest-win.json")
            )

    def test_parse_update_info_valid_manifest(self):
        """parse_update_info must extract SHA-256 and target zip URL when newer release exists."""
        release_payload = {
            "tag_name": "v2.5.0",
            "assets": [
                {
                    "name": "manifest-win.json",
                    "browser_download_url": "https://example.com/manifest-win.json",
                },
                {
                    "name": "NiziPOSConnector-win-ota-2.5.0.zip",
                    "browser_download_url": "https://example.com/NiziPOSConnector-win-ota-2.5.0.zip",
                },
            ],
        }
        manifest_payload = {
            "version": "2.5.0",
            "sha256": "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
            "zip_asset_name": "NiziPOSConnector-win-ota-2.5.0.zip",
        }

        with patch("ota.github.download_text", return_value=json.dumps(manifest_payload)):
            info = parse_update_info(
                release_payload,
                current_version="2.4.0",
                manifest_asset_name="manifest-win.json",
            )
            self.assertIsNotNone(info)
            self.assertEqual(info.latest_version, "2.5.0")
            self.assertEqual(info.sha256, manifest_payload["sha256"])
            self.assertEqual(info.zip_url, "https://example.com/NiziPOSConnector-win-ota-2.5.0.zip")

    def test_parse_update_info_already_up_to_date(self):
        """When installed version matches or exceeds latest release, no update is parsed."""
        release_payload = {
            "tag_name": "v2.0.0",
            "assets": [
                {
                    "name": "manifest-win.json",
                    "browser_download_url": "https://example.com/manifest-win.json",
                }
            ],
        }
        manifest_payload = {
            "version": "2.0.0",
            "sha256": "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
            "zip_asset_name": "NiziPOSConnector-win-ota-2.0.0.zip",
        }

        with patch("ota.github.download_text", return_value=json.dumps(manifest_payload)):
            # Same version
            info = parse_update_info(
                release_payload,
                current_version="2.0.0",
                manifest_asset_name="manifest-win.json",
            )
            self.assertIsNone(info)

            # Newer version already installed
            info2 = parse_update_info(
                release_payload,
                current_version="2.1.0",
                manifest_asset_name="manifest-win.json",
            )
            self.assertIsNone(info2)

    def test_sha256_verification_integrity(self):
        """SHA-256 verification must detect bit flips and payload tampering."""
        dummy_file = self.config_dir / "test_package.zip"
        dummy_file.write_bytes(b"VALID_BINARY_PAYLOAD_CONTENT_BYTES")

        valid_sha = hashlib.sha256(b"VALID_BINARY_PAYLOAD_CONTENT_BYTES").hexdigest()
        self.assertEqual(sha256_file(dummy_file), valid_sha)

        # Tampered content
        dummy_file.write_bytes(b"TAMPERED_MALICIOUS_PAYLOAD_BYTES")
        self.assertNotEqual(sha256_file(dummy_file), valid_sha)

    def test_zip_slip_vulnerability_defense(self):
        """Zip Slip directory traversal attacks must be intercepted and rejected."""
        malicious_zip = self.config_dir / "malicious.zip"
        extract_root = self.config_dir / "extract"
        extract_root.mkdir()

        # Build in-memory zip archive with path traversal attempt
        with zipfile.ZipFile(malicious_zip, "w") as zf:
            zf.writestr("../../evil.sh", "#!/bin/bash\nrm -rf /")

        with patch("ota.ota_updater.sys.platform", "linux"):
            with self.assertRaises(RuntimeError) as ctx:
                _extract_update_zip(str(malicious_zip), str(extract_root))
        self.assertIn("Zip slip security violation", str(ctx.exception))
        self.assertFalse((self.config_dir / "evil.sh").exists())

    def test_binary_resolution_multiplatform(self):
        """Main binary and updater binary paths must resolve across Windows, macOS, and Linux."""
        test_dir = self.config_dir / "bin_staging"
        test_dir.mkdir()

        # 1. Windows resolution
        win_exe = test_dir / "NiziPOSConnector.exe"
        win_exe.touch()
        with patch("sys.platform", "win32"):
            candidates = candidate_binary_names("NiziPOSConnector")
            self.assertIn("NiziPOSConnector.exe", candidates)
            self.assertEqual(resolve_binary(test_dir, "NiziPOSConnector"), win_exe)

        # 2. Darwin resolution
        mac_bundle = test_dir / "NiziPOSConnector.app" / "Contents" / "MacOS"
        mac_bundle.mkdir(parents=True)
        mac_bin = mac_bundle / "NiziPOSConnector"
        mac_bin.touch()
        with patch("sys.platform", "darwin"):
            resolved_mac = _resolve_main_exe_path(str(test_dir))
            self.assertIsNotNone(resolved_mac)
            self.assertTrue(resolved_mac.endswith("NiziPOSConnector"))

            target_dir = resolve_ota_target_dir(mac_bundle)
            self.assertEqual(target_dir, test_dir / "NiziPOSConnector.app")

            bundle_root = _find_app_root(str(test_dir), target_dir=str(target_dir))
            self.assertEqual(Path(bundle_root), test_dir / "NiziPOSConnector.app")

        with patch("sys.platform", "linux"):
            self.assertEqual(resolve_ota_target_dir(test_dir), test_dir)

    def test_download_worker_cancellation(self):
        """DownloadWorker must abort immediately when user cancels."""
        service = OtaService(github_repo="o/r", current_version="1.0.0", config_dir=self.config_dir)
        info = UpdateInfo("2.0.0", "https://dummy.url/file.zip", "a" * 64)
        worker = DownloadWorker(service, info)
        self.assertFalse(worker.is_cancelled)
        worker.cancel()
        self.assertTrue(worker.is_cancelled)

    def test_terminate_posix_skips_self_and_updater(self):
        """POSIX process terminator must never kill its own PID or ota-updater."""
        my_pid = os.getpid()
        parent_pid = os.getppid()
        fake_pgrep = MagicMock(returncode=0, stdout=f"{my_pid}\n{parent_pid}\n99991\n99992\n")

        def fake_run(cmd, **kwargs):
            if cmd[0] == "pgrep":
                return fake_pgrep
            if cmd[0] == "ps":
                pid = cmd[2]
                if pid == "99991":
                    return MagicMock(returncode=0, stdout="/Applications/NiziPOSConnector.app/Contents/MacOS/ota-updater --target-dir /Applications/NiziPOSConnector.app\n")
                if pid == "99992":
                    return MagicMock(returncode=0, stdout="/Applications/NiziPOSConnector.app/Contents/MacOS/NiziPOSConnector\n")
            return MagicMock(returncode=1, stdout="")

        with patch("ota.ota_updater.subprocess.run", side_effect=fake_run), \
             patch("ota.ota_updater.os.kill") as mock_kill:
            _terminate_posix_app_processes(
                "/Applications/NiziPOSConnector.app",
                "NiziPOSConnector",
                "ota-updater",
            )
            mock_kill.assert_called_once()
            self.assertEqual(mock_kill.call_args[0][0], 99992)

    @unittest.skipUnless(sys.platform.startswith("darwin"), "macOS bundle test")
    def test_macos_bundle_ota_swap_preserves_updater_and_resigns(self):
        """End-to-end macOS .app OTA swap replaces bundle contents, preserves updater, and relaunches cleanly."""
        target_app = self.config_dir / "NiziPOSConnector.app"
        old_macos = target_app / "Contents" / "MacOS"
        old_res = target_app / "Contents" / "Resources"
        old_macos.mkdir(parents=True)
        old_res.mkdir(parents=True)
        (old_macos / "NiziPOSConnector").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(old_macos / "NiziPOSConnector", 0o755)
        (old_macos / "ota-updater").write_text("OLD_UPDATER", encoding="utf-8")
        (old_res / "config.json").write_text('{"version":"2.1.0"}', encoding="utf-8")

        self.assertTrue(_is_macos_bundle_writable(str(target_app)))

        # Build a v2.2.0 .app ZIP without ota-updater (pre-2.2.0 archive layout): the helper is carried forward
        new_stage = self.config_dir / "new_stage"
        new_app = new_stage / "NiziPOSConnector.app"
        (new_app / "Contents" / "MacOS").mkdir(parents=True)
        (new_app / "Contents" / "Resources").mkdir(parents=True)
        (new_app / "Contents" / "MacOS" / "NiziPOSConnector").write_text("#!/bin/sh\necho v2.2.0\n", encoding="utf-8")
        os.chmod(new_app / "Contents" / "MacOS" / "NiziPOSConnector", 0o755)
        (new_app / "Contents" / "Resources" / "config.json").write_text('{"version":"2.2.0"}', encoding="utf-8")
        (new_app / "Contents" / "Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
            '<key>CFBundleIdentifier</key><string>com.yarsatech.niziposconnector</string>'
            '<key>CFBundleExecutable</key><string>NiziPOSConnector</string>'
            '</dict></plist>',
            encoding="utf-8",
        )

        zip_path = self.config_dir / "NiziPOSConnector-macos-ota-2.2.0.zip"
        import subprocess
        subprocess.run(
            ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(new_app), str(zip_path)],
            check=True,
        )

        log_path = self.config_dir / "ota.log"
        argv = [
            "ota-updater",
            "--target-dir",
            str(target_app),
            "--update-zip",
            str(zip_path),
            "--log-file",
            str(log_path),
            "--new-version",
            "2.2.0",
        ]
        with patch.object(sys, "argv", argv), \
             patch.object(sys, "executable", "/tmp/fake-staged/ota-updater"), \
             patch("ota.ota_updater._terminate_posix_app_processes"), \
             patch("ota.ota_updater._restart_app") as mock_restart:
            rc = ota_updater_main()

        self.assertEqual(rc, 0)
        self.assertEqual(json.loads((old_res / "config.json").read_text(encoding="utf-8"))["version"], "2.2.0")
        self.assertEqual((old_macos / "ota-updater").read_text(encoding="utf-8"), "OLD_UPDATER")
        mock_restart.assert_called_once()

    @unittest.skipUnless(os.name == "posix", "POSIX executable permission test")
    def test_extract_update_zip_preserves_linux_executable_bit(self):
        """Non-macOS ZIP extraction must preserve 0755 executable bits for Linux binaries."""
        src_bin = self.config_dir / "NiziPOSConnector"
        src_bin.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        os.chmod(src_bin, 0o755)

        zip_path = self.config_dir / "linux-ota.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(src_bin, "NiziPOSConnector")

        extract_root = self.config_dir / "linux_extract"
        extract_root.mkdir()
        with patch("ota.ota_updater.sys.platform", "linux"):
            _extract_update_zip(str(zip_path), str(extract_root))

        extracted_bin = extract_root / "NiziPOSConnector"
        self.assertTrue(os.access(extracted_bin, os.X_OK))
        self.assertTrue(_is_install_dir_writable(str(extract_root)))

    def test_windows_ota_preserves_uninstaller_entries(self):
        """Windows OTA swaps must preserve ota-updater.exe and Inno Setup unins* files."""
        with patch("ota.ota_updater.sys.platform", "win32"):
            self.assertTrue(_preserve_installed_entry("ota-updater.exe", "ota-updater.exe", False))
            self.assertTrue(_preserve_installed_entry("unins000.exe", "ota-updater.exe", False))
            self.assertTrue(_preserve_installed_entry("unins000.dat", "ota-updater.exe", False))
            self.assertFalse(_preserve_installed_entry("NiziPOSConnector.exe", "ota-updater.exe", False))
            self.assertFalse(_preserve_installed_entry("_internal", "ota-updater.exe", False))

        with patch("ota.ota_updater.sys.platform", "linux"):
            self.assertTrue(_preserve_installed_entry("ota-updater", "ota-updater", False))
            self.assertFalse(_preserve_installed_entry("unins000.exe", "ota-updater", False))

        # A helper running from the download staging directory replaces the installed copy;
        # the uninstaller is kept regardless.
        with patch("ota.ota_updater.sys.platform", "win32"):
            self.assertFalse(
                _preserve_installed_entry("ota-updater.exe", "ota-updater.exe", False, preserve_updater=False)
            )
            self.assertTrue(
                _preserve_installed_entry("unins000.exe", "ota-updater.exe", False, preserve_updater=False)
            )



class TestOtaUpdaterProcess(unittest.TestCase):
    """In-place upgrade engine: state preservation, privilege boundaries, rollback, cleanup."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.target = self.root / "NiziPOSConnector"
        (self.target / "_internal").mkdir(parents=True)
        (self.target / f"NiziPOSConnector{_EXE_SUFFIX}").write_bytes(b"OLD_MAIN")
        (self.target / "_internal" / "old_only.txt").write_text("stale", encoding="utf-8")
        (self.target / f"ota-updater{_EXE_SUFFIX}").write_bytes(b"INSTALLED_UPDATER")
        if _IS_WINDOWS:
            # Inno Setup uninstaller entries exist only in Windows installations.
            (self.target / "unins000.exe").write_bytes(b"INNO_UNINSTALLER")
            (self.target / "unins000.dat").write_bytes(b"INNO_UNINSTALL_LOG")

        # Per-user state lives in user_config_dir, outside the install directory.
        self.user_dir = self.root / "user_config"
        self.user_dir.mkdir()
        (self.user_dir / "config.json").write_text('{"cors_mode":"allowlist"}', encoding="utf-8")
        (self.user_dir / "api_key.protected").write_bytes(b"\x01DPAPI-PROTECTED-KEY\x02")

        self.download_dir = Path(tempfile.mkdtemp(prefix=f"{OTA_TEMP_DIR_NAME}_"))
        self.zip_path = self.download_dir / "update_2.3.0.zip"
        with zipfile.ZipFile(self.zip_path, "w") as zf:
            zf.writestr(f"NiziPOSConnector{_EXE_SUFFIX}", b"NEW_MAIN")
            zf.writestr("_internal/new_only.txt", "fresh")

    def tearDown(self):
        self._td.cleanup()
        if self.download_dir.exists():
            import shutil
            shutil.rmtree(self.download_dir, ignore_errors=True)

    def _argv(self, *extra):
        return [
            "ota-updater",
            "--target-dir", str(self.target),
            "--update-zip", str(self.zip_path),
            "--log-file", str(self.user_dir / "ota.log"),
            "--new-version", "2.3.0",
            *extra,
        ]

    def _run(self, *extra, executable=None, **patches):
        defaults = {
            "_terminate_running_app": MagicMock(),
            "_restart_app": MagicMock(),
            "_update_windows_registry_version": MagicMock(),
            "_show_error_box": MagicMock(),
            # Avoid a process-wide FileHandler holding the temp log open on Windows.
            "_configure_logger": MagicMock(),
        }
        defaults.update(patches)
        ctx = [patch(f"ota.ota_updater.{name}", mock) for name, mock in defaults.items()]
        ctx.append(patch.object(sys, "argv", self._argv(*extra)))
        running = executable or (self.target / f"ota-updater{_EXE_SUFFIX}")
        ctx.append(patch.object(sys, "executable", str(running)))
        for c in ctx:
            c.start()
        try:
            rc = ota_updater_main()
        finally:
            for c in reversed(ctx):
                c.stop()
        return rc, defaults

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_ota_upgrade_preserves_user_config_and_protected_api_key(self):
        user_before = {p.name: p.read_bytes() for p in self.user_dir.iterdir()}
        rc, mocks = self._run()

        self.assertEqual(rc, 0)
        self.assertEqual((self.target / f"NiziPOSConnector{_EXE_SUFFIX}").read_bytes(), b"NEW_MAIN")
        self.assertTrue((self.target / "_internal" / "new_only.txt").exists())
        self.assertFalse((self.target / "_internal" / "old_only.txt").exists())
        # Running updater and Inno Setup uninstaller survive byte-identical.
        self.assertEqual((self.target / f"ota-updater{_EXE_SUFFIX}").read_bytes(), b"INSTALLED_UPDATER")
        if _IS_WINDOWS:
            self.assertEqual((self.target / "unins000.exe").read_bytes(), b"INNO_UNINSTALLER")
            self.assertEqual((self.target / "unins000.dat").read_bytes(), b"INNO_UNINSTALL_LOG")
        # Per-user configuration and the protected API key are untouched.
        for name, data in user_before.items():
            if name != "ota.log":
                self.assertEqual((self.user_dir / name).read_bytes(), data)
        mocks["_restart_app"].assert_called_once()
        # The download staging directory is removed once consumed.
        self.assertFalse(self.download_dir.exists())

    def _staged_helper(self):
        """Path of a helper running from the download staging directory, as the app launches it."""
        helper = self.download_dir / f"ota-updater{_EXE_SUFFIX}"
        helper.write_bytes(b"STAGED_UPDATER")
        return helper

    def _add_archive_updater(self, data=b"NEW_UPDATER"):
        with zipfile.ZipFile(self.zip_path, "a") as zf:
            zf.writestr(f"ota-updater{_EXE_SUFFIX}", data)

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_staged_helper_replaces_installed_updater(self):
        self._add_archive_updater()
        rc, _ = self._run(executable=self._staged_helper())
        self.assertEqual(rc, 0)
        self.assertEqual((self.target / f"ota-updater{_EXE_SUFFIX}").read_bytes(), b"NEW_UPDATER")
        if _IS_WINDOWS:
            self.assertEqual((self.target / "unins000.exe").read_bytes(), b"INNO_UNINSTALLER")
        self.assertEqual((self.target / f"NiziPOSConnector{_EXE_SUFFIX}").read_bytes(), b"NEW_MAIN")

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_archive_without_updater_keeps_installed_updater(self):
        rc, _ = self._run(executable=self._staged_helper())
        self.assertEqual(rc, 0)
        self.assertEqual((self.target / f"ota-updater{_EXE_SUFFIX}").read_bytes(), b"INSTALLED_UPDATER")

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_failed_install_restores_installed_updater(self):
        self._add_archive_updater()
        rc, _ = self._run(
            executable=self._staged_helper(),
            _copy_entry_preserving_symlinks=MagicMock(side_effect=OSError("disk full")),
        )
        self.assertEqual(rc, 1)
        self.assertEqual((self.target / f"ota-updater{_EXE_SUFFIX}").read_bytes(), b"INSTALLED_UPDATER")
        self.assertEqual((self.target / f"NiziPOSConnector{_EXE_SUFFIX}").read_bytes(), b"OLD_MAIN")

    def _digest(self):
        import hashlib
        return hashlib.sha256(self.zip_path.read_bytes()).hexdigest()

    def test_elevated_invocation_never_relaunches(self):
        apply = MagicMock(return_value=0)
        rc, mocks = self._run("--elevated", "--sha256", self._digest(), _apply_update=apply)
        self.assertEqual(rc, 0)
        apply.assert_called_once()
        mocks["_restart_app"].assert_not_called()

    def test_elevated_invocation_without_digest_is_refused(self):
        apply = MagicMock(return_value=0)
        rc, _ = self._run("--elevated", _apply_update=apply)
        self.assertNotEqual(rc, 0)
        apply.assert_not_called()

    def test_privileged_install_relaunches_as_invoking_user(self):
        expected = self._digest()
        elevate = MagicMock(return_value=0)
        launch = MagicMock()
        rc, _ = self._run(
            _is_install_dir_writable=MagicMock(return_value=False),
            _relaunch_elevated=elevate,
            _launch_installed_app=launch,
        )
        self.assertEqual(rc, 0)
        elevated_argv = elevate.call_args[0][0]
        self.assertIn("--elevated", elevated_argv)
        # The archive bytes are pinned before elevation.
        self.assertEqual(elevated_argv[elevated_argv.index("--sha256") + 1], expected)
        launch.assert_called_once()

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_digest_mismatch_leaves_install_untouched(self):
        rc, _ = self._run("--sha256", "0" * 64)
        self.assertEqual(rc, 1)
        self.assertEqual((self.target / f"NiziPOSConnector{_EXE_SUFFIX}").read_bytes(), b"OLD_MAIN")
        self.assertTrue((self.target / "_internal" / "old_only.txt").exists())

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_matching_digest_installs(self):
        rc, _ = self._run("--sha256", self._digest())
        self.assertEqual(rc, 0)
        self.assertEqual((self.target / f"NiziPOSConnector{_EXE_SUFFIX}").read_bytes(), b"NEW_MAIN")

    def test_refused_elevation_reports_and_restores_service(self):
        launch = MagicMock()
        rc, mocks = self._run(
            _is_install_dir_writable=MagicMock(return_value=False),
            _relaunch_elevated=MagicMock(return_value=EXIT_ELEVATION_REFUSED),
            _launch_installed_app=launch,
        )
        self.assertEqual(rc, EXIT_ELEVATION_REFUSED)
        mocks["_show_error_box"].assert_called_once()
        launch.assert_called_once()

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_failed_install_rolls_back_previous_version(self):
        rc, _ = self._run(_copy_entry_preserving_symlinks=MagicMock(side_effect=OSError("disk full")))
        self.assertEqual(rc, 1)
        self.assertEqual((self.target / f"NiziPOSConnector{_EXE_SUFFIX}").read_bytes(), b"OLD_MAIN")
        self.assertTrue((self.target / "_internal" / "old_only.txt").exists())

    def _main_exe(self):
        return self.target / f"NiziPOSConnector{_EXE_SUFFIX}"

    def _fail_moving_new_entries(self, after: int = 1):
        """_move_with_retry that fails once the swap starts moving incoming entries into place."""
        real_move = ota_updater_module._move_with_retry
        state = {"incoming_moves": 0}

        def move(src, dst, **kwargs):
            if ota_updater_module.SWAP_INCOMING_NAME in Path(src).parts:
                state["incoming_moves"] += 1
                if state["incoming_moves"] > after:
                    raise OSError("power loss")
            return real_move(src, dst, **kwargs)

        return MagicMock(side_effect=move)

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_failure_mid_swap_restores_previous_version(self):
        rc, _ = self._run(_move_with_retry=self._fail_moving_new_entries(after=1))
        self.assertEqual(rc, 1)
        self.assertEqual(self._main_exe().read_bytes(), b"OLD_MAIN")
        self.assertTrue((self.target / "_internal" / "old_only.txt").exists())
        self.assertFalse((self.target / "_internal" / "new_only.txt").exists())
        for work in ota_updater_module._SWAP_WORK_ENTRIES:
            self.assertFalse((self.target / work).exists(), work)

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_failed_rollback_keeps_backup_and_next_run_recovers(self):
        rc, _ = self._run(
            _move_with_retry=self._fail_moving_new_entries(after=1),
            _restore_backup=MagicMock(side_effect=OSError("locked")),
        )
        self.assertEqual(rc, 1)
        backup = self.target / ota_updater_module.SWAP_BACKUP_NAME
        self.assertEqual((backup / f"NiziPOSConnector{_EXE_SUFFIX}").read_bytes(), b"OLD_MAIN")
        self.assertTrue((self.target / ota_updater_module.SWAP_JOURNAL_NAME).exists())

        # The next updater run resolves the interrupted swap before installing again.
        self.assertEqual(ota_updater_module.recover_interrupted_swap(str(self.target)), "restored")
        self.assertEqual(self._main_exe().read_bytes(), b"OLD_MAIN")
        self.assertTrue((self.target / "_internal" / "old_only.txt").exists())
        self.assertFalse(backup.exists())

    def _simulate_interrupted_swap(self, moved_out, moved_in):
        """State left by a kill mid-swap: some old entries in the backup, some new ones in place."""
        backup = self.target / ota_updater_module.SWAP_BACKUP_NAME
        backup.mkdir()
        old_entries = [e for e in os.listdir(self.target)
                       if e not in (f"ota-updater{_EXE_SUFFIX}",) and not e.startswith("unins") and not e.startswith(".")]
        (self.target / ota_updater_module.SWAP_JOURNAL_NAME).write_text(
            json.dumps({"phase": "swapping", "version": "2.3.0", "old_entries": old_entries,
                        "new_entries": sorted(set(moved_out) | set(moved_in))}), encoding="utf-8")
        for name in moved_out:
            os.replace(self.target / name, backup / name)
        for name, content in moved_in.items():
            (self.target / name).write_bytes(content)

    def test_recovery_after_kill_mid_swap_restores_exact_previous_install(self):
        self._simulate_interrupted_swap(
            moved_out=[f"NiziPOSConnector{_EXE_SUFFIX}"],
            moved_in={f"NiziPOSConnector{_EXE_SUFFIX}": b"NEW_MAIN", "new_top_level.dat": b"NEW"},
        )
        self.assertEqual(ota_updater_module.recover_interrupted_swap(str(self.target)), "restored")
        self.assertEqual(self._main_exe().read_bytes(), b"OLD_MAIN")
        # Not yet moved when the swap stopped: untouched.
        self.assertEqual((self.target / "_internal" / "old_only.txt").read_text(encoding="utf-8"), "stale")
        self.assertFalse((self.target / "new_top_level.dat").exists())
        self.assertEqual((self.target / f"ota-updater{_EXE_SUFFIX}").read_bytes(), b"INSTALLED_UPDATER")
        if _IS_WINDOWS:
            self.assertEqual((self.target / "unins000.exe").read_bytes(), b"INNO_UNINSTALLER")
        for work in ota_updater_module._SWAP_WORK_ENTRIES:
            self.assertFalse((self.target / work).exists(), work)

    def test_corrupt_journal_restores_only_backed_up_entries(self):
        self._simulate_interrupted_swap(
            moved_out=[f"NiziPOSConnector{_EXE_SUFFIX}"],
            moved_in={f"NiziPOSConnector{_EXE_SUFFIX}": b"NEW_MAIN"},
        )
        (self.target / ota_updater_module.SWAP_JOURNAL_NAME).write_text("{truncated", encoding="utf-8")
        self.assertEqual(ota_updater_module.recover_interrupted_swap(str(self.target)), "restored")
        self.assertEqual(self._main_exe().read_bytes(), b"OLD_MAIN")
        self.assertTrue((self.target / "_internal" / "old_only.txt").exists())

    def test_interruption_while_copying_leaves_install_untouched(self):
        incoming = self.target / ota_updater_module.SWAP_INCOMING_NAME
        incoming.mkdir()
        (incoming / f"NiziPOSConnector{_EXE_SUFFIX}").write_bytes(b"NEW_PARTIAL")
        (self.target / ota_updater_module.SWAP_JOURNAL_NAME).write_text('{"phase": "staging"}', encoding="utf-8")
        self.assertEqual(ota_updater_module.recover_interrupted_swap(str(self.target)), "discarded")
        self.assertEqual(self._main_exe().read_bytes(), b"OLD_MAIN")
        self.assertFalse(incoming.exists())

    def test_interruption_after_commit_keeps_new_version(self):
        backup = self.target / ota_updater_module.SWAP_BACKUP_NAME
        backup.mkdir()
        (backup / f"NiziPOSConnector{_EXE_SUFFIX}").write_bytes(b"OLD_MAIN")
        self._main_exe().write_bytes(b"NEW_MAIN")
        (self.target / ota_updater_module.SWAP_JOURNAL_NAME).write_text('{"phase": "installed"}', encoding="utf-8")
        self.assertEqual(ota_updater_module.recover_interrupted_swap(str(self.target)), "completed")
        self.assertEqual(self._main_exe().read_bytes(), b"NEW_MAIN")
        self.assertFalse(backup.exists())

    def test_no_journal_means_nothing_to_recover(self):
        self.assertIsNone(ota_updater_module.recover_interrupted_swap(str(self.target)))
        self.assertEqual(self._main_exe().read_bytes(), b"OLD_MAIN")

    @unittest.skipIf(sys.platform.startswith("darwin"), "flat install layout (Windows/Linux)")
    def test_next_update_recovers_interrupted_swap_then_installs(self):
        self._simulate_interrupted_swap(
            moved_out=[f"NiziPOSConnector{_EXE_SUFFIX}"],
            moved_in={f"NiziPOSConnector{_EXE_SUFFIX}": b"HALF_NEW"},
        )
        rc, _ = self._run()
        self.assertEqual(rc, 0)
        self.assertEqual(self._main_exe().read_bytes(), b"NEW_MAIN")
        self.assertFalse((self.target / "_internal" / "old_only.txt").exists())
        for work in ota_updater_module._SWAP_WORK_ENTRIES:
            self.assertFalse((self.target / work).exists(), work)

if __name__ == "__main__":
    unittest.main()
