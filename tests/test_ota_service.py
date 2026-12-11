"""UI-agnostic OTA pipeline: check caching, SHA-256 verification, cancellation, install hand-off (ISO/IEC 27001 A.8.32, OWASP ASVS V10/V12)."""

import hashlib
import os
import sys
import tempfile
import time
import subprocess
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _config_sandbox  # noqa: E402,F401  (isolates config.json; precedes app imports)
from ota.github import UpdateInfo
from ota.service import (
    OtaCancelled,
    OtaError,
    OtaService,
    StagedUpdate,
    default_manifest_asset_name,
    launch_updater,
    purge_stale_staging,
    resolve_ota_target_dir,
    stage_updater,
)

PAYLOAD = b"OTA-ARCHIVE-BYTES" * 64
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def _fake_response(body: bytes):
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.headers = {"Content-Length": str(len(body))}
    response.raise_for_status.return_value = None
    response.iter_content.return_value = [body[i:i + 100] for i in range(0, len(body), 100)]
    return response


class TestOtaService(unittest.TestCase):

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.config_dir = Path(self._td.name)
        self.service = OtaService(
            github_repo="owner/repo", current_version="2.2.0", config_dir=self.config_dir
        )

    def tearDown(self):
        self._td.cleanup()

    def _info(self, sha=PAYLOAD_SHA):
        return UpdateInfo(latest_version="2.3.0", zip_url="https://example.com/u.zip", sha256=sha)

    def test_platform_manifest_names(self):
        self.assertEqual(default_manifest_asset_name("win32"), "manifest-win.json")
        self.assertEqual(default_manifest_asset_name("linux"), "manifest-linux.json")
        self.assertEqual(default_manifest_asset_name("darwin"), "manifest-macos.json")
        self.assertIsNone(default_manifest_asset_name("sunos5"))

    def test_check_caches_pending_update(self):
        info = self._info()
        with patch("ota.service.fetch_latest_release_json", return_value={"assets": []}), \
             patch("ota.service.parse_update_info", return_value=info):
            self.assertEqual(self.service.check(), info)
        self.assertEqual(self.service.pending, info)

    def test_check_without_repository_disables_ota(self):
        service = OtaService(github_repo="", current_version="2.2.0", config_dir=self.config_dir)
        with patch("ota.service.load_repo_from_embedded_source", return_value=None), \
             patch("ota.service.fetch_latest_release_json") as fetch:
            self.assertIsNone(service.check())
            fetch.assert_not_called()
        self.assertIn("OTA disabled", (self.config_dir / "ota.log").read_text(encoding="utf-8"))

    def test_download_verifies_digest_and_reports_progress(self):
        progress = []
        with patch("ota.service.requests.get", return_value=_fake_response(PAYLOAD)):
            staged = self.service.download(self._info(), on_progress=lambda w, t: progress.append((w, t)))
        try:
            self.assertEqual(staged.zip_path.read_bytes(), PAYLOAD)
            self.assertEqual(progress[-1], (len(PAYLOAD), len(PAYLOAD)))
        finally:
            OtaService.discard(staged)
        self.assertFalse(staged.staging_dir.exists())

    def test_download_rejects_digest_mismatch_and_cleans_staging(self):
        created = []
        real_mkdtemp = tempfile.mkdtemp

        def tracking_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            created.append(Path(path))
            return path

        with patch("ota.service.requests.get", return_value=_fake_response(b"TAMPERED")), \
             patch("ota.service.tempfile.mkdtemp", side_effect=tracking_mkdtemp):
            with self.assertRaises(OtaError) as ctx:
                self.service.download(self._info())
        self.assertIn("SHA-256 mismatch", str(ctx.exception))
        self.assertTrue(created and not created[0].exists())

    def test_download_cancellation(self):
        with patch("ota.service.requests.get", return_value=_fake_response(PAYLOAD)):
            with self.assertRaises(OtaCancelled):
                self.service.download(self._info(), is_cancelled=lambda: True)

    def test_network_failure_maps_to_ota_error(self):
        with patch("ota.service.requests.get", side_effect=ConnectionError("offline")):
            with self.assertRaises(OtaError) as ctx:
                self.service.download(self._info())
        self.assertIn("offline", str(ctx.exception))

    def test_install_requires_both_executables(self):
        staging = Path(tempfile.mkdtemp())
        staged = StagedUpdate(info=self._info(), staging_dir=staging, zip_path=staging / "u.zip")
        installed = self.config_dir / "install"
        installed.mkdir()
        with patch("ota.service.launch_updater") as launch:
            with self.assertRaises(OtaError):
                self.service.install(staged, installed_dir=installed)
            launch.assert_not_called()
        self.assertFalse(staging.exists())


class TestLaunchUpdater(unittest.TestCase):

    def test_darwin_stages_updater_outside_bundle(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            macos_dir = root / "NiziPOSConnector.app" / "Contents" / "MacOS"
            macos_dir.mkdir(parents=True)
            updater = macos_dir / "ota-updater"
            main_exe = macos_dir / "NiziPOSConnector"
            updater.write_text("#!/bin/sh\n", encoding="utf-8")
            main_exe.write_text("#!/bin/sh\n", encoding="utf-8")
            staging = root / "staging"
            staging.mkdir()
            staged = StagedUpdate(
                info=UpdateInfo("2.3.0", "https://example.com/u.zip", PAYLOAD_SHA),
                staging_dir=staging,
                zip_path=staging / "update.zip",
            )

            with patch("ota.service.sys.platform", "darwin"), \
                 patch("ota.service.subprocess.Popen") as popen:
                self.assertEqual(resolve_ota_target_dir(macos_dir), root / "NiziPOSConnector.app")
                launch_updater(
                    updater_exe=updater,
                    main_exe=main_exe,
                    installed_dir=macos_dir,
                    staged=staged,
                    log_file=root / "ota.log",
                )
            cmd = popen.call_args[0][0]
            self.assertEqual(Path(cmd[0]), staging / "ota-updater")
            self.assertEqual(popen.call_args[1]["cwd"], str(staging))
            self.assertEqual(cmd[cmd.index("--target-dir") + 1], str(root / "NiziPOSConnector.app"))
            self.assertEqual(cmd[cmd.index("--new-version") + 1], "2.3.0")

    def test_non_bundle_target_is_install_dir(self):
        with patch("ota.service.sys.platform", "linux"):
            self.assertEqual(resolve_ota_target_dir(Path("/opt/NiziPOSConnector")), Path("/opt/NiziPOSConnector"))


@unittest.skipUnless(sys.platform.startswith("win") or sys.platform.startswith("linux"), "non-bundle layout")
class TestInstallHandOff(unittest.TestCase):

    def test_install_launches_updater_with_staged_archive(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ext = ".exe" if sys.platform.startswith("win") else ""
            (root / f"ota-updater{ext}").write_text("", encoding="utf-8")
            (root / f"NiziPOSConnector{ext}").write_text("", encoding="utf-8")
            staging = root / "staging"
            staging.mkdir()
            staged = StagedUpdate(
                info=UpdateInfo("2.3.0", "https://example.com/u.zip", PAYLOAD_SHA),
                staging_dir=staging,
                zip_path=staging / "update.zip",
            )
            service = OtaService(github_repo="o/r", current_version="2.2.0", config_dir=root)
            with patch("ota.service.subprocess.Popen") as popen:
                service.install(staged, installed_dir=root)
            cmd = popen.call_args[0][0]
            self.assertEqual(cmd[cmd.index("--update-zip") + 1], str(staging / "update.zip"))


class TestUpdaterStaging(unittest.TestCase):
    """The helper that performs an update comes from the verified archive when it ships one."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.ext = ".exe" if sys.platform.startswith("win") else ""
        self.installed = self.root / "install"
        self.installed.mkdir()
        self.updater = self.installed / f"ota-updater{self.ext}"
        self.updater.write_bytes(b"INSTALLED_UPDATER")
        self.main_exe = self.installed / f"NiziPOSConnector{self.ext}"
        self.main_exe.write_bytes(b"MAIN")
        self.staging = self.root / "staging"
        self.staging.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def _staged(self, members):
        zip_path = self.staging / "update.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, data)
        return StagedUpdate(
            info=UpdateInfo("2.3.0", "https://example.com/u.zip", PAYLOAD_SHA),
            staging_dir=self.staging,
            zip_path=zip_path,
        )

    def test_archive_updater_is_preferred(self):
        staged = self._staged({f"ota-updater{self.ext}": b"NEW_UPDATER", f"NiziPOSConnector{self.ext}": b"NEW"})
        dest = stage_updater(staged, self.updater)
        self.assertEqual(dest, self.staging / self.updater.name)
        self.assertEqual(dest.read_bytes(), b"NEW_UPDATER")
        if os.name == "posix":
            self.assertTrue(os.access(dest, os.X_OK))

    def test_bundle_updater_is_found_inside_app(self):
        staged = self._staged({
            "NiziPOSConnector.app/Contents/MacOS/ota-updater": b"BUNDLE_UPDATER",
            "NiziPOSConnector.app/Contents/Resources/ota-updater/readme": b"decoy",
        })
        dest = stage_updater(staged, self.root / "ota-updater")
        self.assertEqual(dest.read_bytes(), b"BUNDLE_UPDATER")

    def test_archive_without_updater_falls_back_to_installed(self):
        staged = self._staged({f"NiziPOSConnector{self.ext}": b"NEW"})
        self.assertEqual(stage_updater(staged, self.updater).read_bytes(), b"INSTALLED_UPDATER")

    def test_unreadable_archive_falls_back_to_installed(self):
        staged = self._staged({})
        staged.zip_path.write_bytes(b"not a zip")
        self.assertEqual(stage_updater(staged, self.updater).read_bytes(), b"INSTALLED_UPDATER")

    def test_launch_runs_staged_helper_from_staging_directory(self):
        staged = self._staged({f"ota-updater{self.ext}": b"NEW_UPDATER"})
        with patch("ota.service.sys.platform", "linux"), patch("ota.service.subprocess.Popen") as popen:
            spawned = launch_updater(
                updater_exe=self.updater, main_exe=self.main_exe, installed_dir=self.installed,
                staged=staged, log_file=self.root / "ota.log",
            )
        self.assertEqual(spawned, self.staging / self.updater.name)
        self.assertEqual(Path(popen.call_args[0][0][0]), spawned)
        self.assertEqual(popen.call_args[1]["cwd"], str(self.staging))
        argv = popen.call_args[0][0]
        self.assertEqual(argv[argv.index("--sha256") + 1], staged.info.sha256)
        # Never inherit stdio: in headless mode stdout is the JSON-RPC channel.
        for stream in ("stdin", "stdout", "stderr"):
            self.assertIs(popen.call_args[1][stream], subprocess.DEVNULL)

    def test_launch_falls_back_when_staging_is_not_executable(self):
        staged = self._staged({f"ota-updater{self.ext}": b"NEW_UPDATER"})
        popen = MagicMock(side_effect=[PermissionError("noexec"), MagicMock()])
        with patch("ota.service.sys.platform", "linux"), patch("ota.service.subprocess.Popen", popen):
            spawned = launch_updater(
                updater_exe=self.updater, main_exe=self.main_exe, installed_dir=self.installed,
                staged=staged, log_file=self.root / "ota.log",
            )
        self.assertEqual(spawned, self.updater)
        self.assertEqual(popen.call_args_list[1][1]["cwd"], str(self.installed))

    def test_install_reports_unstartable_updater(self):
        staged = self._staged({})
        service = OtaService(github_repo="o/r", current_version="2.2.0", config_dir=self.root)
        with patch("ota.service.launch_updater", side_effect=PermissionError("denied")):
            with self.assertRaises(OtaError):
                service.install(staged, installed_dir=self.installed)
        self.assertFalse(self.staging.exists())


class TestStaleStagingPurge(unittest.TestCase):

    def test_only_old_ota_directories_are_removed(self):
        from config import OTA_TEMP_DIR_NAME

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = root / f"{OTA_TEMP_DIR_NAME}_old"
            fresh = root / f"{OTA_TEMP_DIR_NAME}_fresh"
            unrelated = root / "other_old"
            for d in (old, fresh, unrelated):
                d.mkdir()
            past = time.time() - 2 * 60 * 60
            os.utime(old, (past, past))
            os.utime(unrelated, (past, past))

            purge_stale_staging(root)

            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            self.assertTrue(unrelated.exists())


if __name__ == "__main__":
    unittest.main()
