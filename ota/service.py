"""UI-agnostic OTA pipeline: release check, download, SHA-256 verification, updater launch.

Both frontends consume this module:
* the PyQt6 tray app through ``ota.update_manager`` (dialogs + worker threads);
* the macOS SwiftUI app through ``backend_rpc`` (``check_ota`` / ``install_ota``).

Trust model: the platform manifest of the latest non-prerelease GitHub Release supplies
the target version, the HTTPS asset URL and the SHA-256 digest. The downloaded archive
is rejected unless its digest matches. Callers never supply URLs or digests directly;
``install`` only accepts the :class:`UpdateInfo` previously resolved by ``check``.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import requests

from config import (
    MAIN_EXE_BASENAME,
    OTA_HTTP_USER_AGENT,
    OTA_TEMP_DIR_NAME,
    UPDATER_EXE_BASENAME,
)
from ota.github import (
    GITHUB_LATEST_RELEASE_URL,
    UpdateInfo,
    fetch_latest_release_json,
    load_repo_from_embedded_source,
    parse_update_info,
)
from ota.repository import normalize_github_repo

ProgressFn = Callable[[int, int], None]
CancelledFn = Callable[[], bool]

_CHUNK_SIZE = 64 * 1024


class OtaError(RuntimeError):
    """An OTA step failed; the message is suitable for display to the operator."""


class OtaCancelled(Exception):
    """The operator cancelled an in-flight OTA download."""


@dataclass(frozen=True)
class StagedUpdate:
    """A downloaded, digest-verified update archive awaiting installation."""

    info: UpdateInfo
    staging_dir: Path
    zip_path: Path


def default_manifest_asset_name(platform: Optional[str] = None) -> Optional[str]:
    platform = platform or sys.platform
    if platform.startswith("win"):
        return "manifest-win.json"
    if platform.startswith("linux"):
        return "manifest-linux.json"
    if platform.startswith("darwin"):
        return "manifest-macos.json"
    return None


def candidate_binary_names(name: str) -> list[str]:
    name = (name or "").strip()
    if not name:
        return []
    candidates = [name]
    if sys.platform.startswith("win") and not name.lower().endswith(".exe"):
        candidates.append(f"{name}.exe")
    return candidates


def resolve_binary(installed_dir: Path, name: str) -> Optional[Path]:
    for candidate in candidate_binary_names(name):
        path = Path(installed_dir) / candidate
        if path.exists():
            return path
    return None


def resolve_ota_target_dir(installed_dir: Path) -> Path:
    """Return the ``.app`` bundle root on macOS when running inside ``Contents/MacOS``."""
    installed_dir = Path(installed_dir)
    if (
        sys.platform.startswith("darwin")
        and installed_dir.name == "MacOS"
        and installed_dir.parent.name == "Contents"
        and installed_dir.parent.parent.suffix == ".app"
    ):
        return installed_dir.parent.parent
    return installed_dir


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def launch_updater(
    *,
    updater_exe: Path,
    main_exe: Path,
    installed_dir: Path,
    staged: StagedUpdate,
    log_file: Path,
) -> None:
    """Spawn the detached OTA helper that swaps the installed files and relaunches the app.

    On macOS the helper lives inside the bundle it replaces, so it is copied into the
    staging directory and executed from there.
    """
    installed_dir = Path(installed_dir)
    target_dir = resolve_ota_target_dir(installed_dir)
    spawn_updater = Path(updater_exe)
    spawn_cwd = installed_dir
    if sys.platform.startswith("darwin") and target_dir != installed_dir:
        staged_updater = staged.staging_dir / spawn_updater.name
        shutil.copy2(spawn_updater, staged_updater)
        os.chmod(staged_updater, 0o755)
        spawn_updater = staged_updater
        spawn_cwd = staged.staging_dir

    popen_kwargs: dict = {"close_fds": True, "cwd": str(spawn_cwd)}
    if os.name == "posix":
        # Survive termination of the frontend process group that requested the update.
        popen_kwargs["start_new_session"] = True

    subprocess.Popen(
        [
            str(spawn_updater),
            "--target-dir",
            str(target_dir),
            "--update-zip",
            str(staged.zip_path),
            "--main-exe",
            str(main_exe),
            "--log-file",
            str(log_file),
            "--new-version",
            staged.info.latest_version,
        ],
        **popen_kwargs,
    )


class OtaService:
    """Stateful OTA pipeline for one running application instance."""

    def __init__(
        self,
        *,
        github_repo: str,
        current_version: str,
        config_dir: Path,
        manifest_asset_name: Optional[str] = None,
        api_url_template: str = GITHUB_LATEST_RELEASE_URL,
        timeout_s: int = 20,
    ):
        self.github_repo = (github_repo or "").strip()
        self.current_version = current_version
        self.config_dir = Path(config_dir)
        self.manifest_asset_name = manifest_asset_name or default_manifest_asset_name()
        self.api_url_template = api_url_template
        self.timeout_s = timeout_s
        self.log_file = self.config_dir / "ota.log"
        self.pending: Optional[UpdateInfo] = None

    # ── Logging ────────────────────────────────────────────────────────────

    def log(self, message: str) -> None:
        try:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(f"{stamp}  {message.rstrip()}\n")
        except OSError:
            pass

    # ── Check ──────────────────────────────────────────────────────────────

    def resolve_repo(self) -> Optional[str]:
        return normalize_github_repo(self.github_repo) or normalize_github_repo(
            load_repo_from_embedded_source(write_log=self.log)
        )

    def check(self) -> Optional[UpdateInfo]:
        """Query the latest release; cache and return :class:`UpdateInfo` when newer."""
        self.pending = None
        repo = self.resolve_repo()
        self.log(f"[check] current_version={self.current_version!r} github_repo={repo!r}")
        if not repo:
            self.log("[check] no GitHub repository configured; OTA disabled")
            return None
        if not self.manifest_asset_name:
            self.log(f"[check] unsupported platform {sys.platform!r}")
            return None

        release = fetch_latest_release_json(
            repo,
            api_url_template=self.api_url_template,
            timeout_s=self.timeout_s,
            write_log=self.log,
        )
        if not release:
            return None
        self.pending = parse_update_info(
            release,
            current_version=self.current_version,
            manifest_asset_name=self.manifest_asset_name,
            timeout_s=self.timeout_s,
            write_log=self.log,
        )
        if self.pending:
            self.log(f"[check] update available: {self.pending.latest_version}")
        return self.pending

    # ── Download & verify ─────────────────────────────────────────────────

    def download(
        self,
        info: UpdateInfo,
        *,
        on_progress: Optional[ProgressFn] = None,
        is_cancelled: Optional[CancelledFn] = None,
    ) -> StagedUpdate:
        """Download the archive for *info* into a fresh staging directory and verify its digest.

        Raises :class:`OtaCancelled` or :class:`OtaError`; the staging directory is removed
        on any failure.
        """
        staging_dir = Path(tempfile.mkdtemp(prefix=f"{OTA_TEMP_DIR_NAME}_"))
        staged = StagedUpdate(
            info=info,
            staging_dir=staging_dir,
            zip_path=staging_dir / f"update_{info.latest_version}.zip",
        )
        self.log(f"[download] url={info.zip_url}")
        try:
            written = 0
            timeout = (10, max(60, self.timeout_s * 6))
            with requests.get(
                info.zip_url,
                headers={"User-Agent": OTA_HTTP_USER_AGENT},
                stream=True,
                timeout=timeout,
            ) as response:
                response.raise_for_status()
                try:
                    total = int(response.headers.get("Content-Length") or 0)
                except ValueError:
                    total = 0
                with open(staged.zip_path, "wb") as f:
                    for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                        if is_cancelled and is_cancelled():
                            raise OtaCancelled()
                        if not chunk:
                            continue
                        f.write(chunk)
                        written += len(chunk)
                        if on_progress:
                            on_progress(written, total)

            actual = sha256_file(staged.zip_path)
            if actual != info.sha256.lower():
                self.log(f"[download] sha256 mismatch expected={info.sha256} actual={actual}")
                raise OtaError("Update download verification failed (SHA-256 mismatch).")
            self.log("[download] sha256 verified")
            return staged
        except OtaCancelled:
            self.log("[download] cancelled by operator")
            self.discard(staged)
            raise
        except OtaError:
            self.discard(staged)
            raise
        except Exception as exc:
            self.log(f"[download] failed: {exc}")
            self.discard(staged)
            raise OtaError(f"Update download failed: {exc}") from exc

    # ── Install ────────────────────────────────────────────────────────────

    def install(self, staged: StagedUpdate, *, installed_dir: Optional[Path] = None) -> None:
        """Hand *staged* to the OTA helper process. The caller must exit afterwards."""
        installed_dir = Path(installed_dir or os.path.dirname(sys.executable))
        updater_exe = resolve_binary(installed_dir, UPDATER_EXE_BASENAME)
        main_exe = resolve_binary(installed_dir, MAIN_EXE_BASENAME)
        missing = [
            name
            for name, path in ((UPDATER_EXE_BASENAME, updater_exe), (MAIN_EXE_BASENAME, main_exe))
            if path is None
        ]
        if missing:
            self.discard(staged)
            raise OtaError(f"Installed executable not found: {', '.join(missing)}")

        launch_updater(
            updater_exe=updater_exe,
            main_exe=main_exe,
            installed_dir=installed_dir,
            staged=staged,
            log_file=self.log_file,
        )
        self.log(f"[install] updater launched for {staged.info.latest_version}")

    @staticmethod
    def discard(staged: StagedUpdate) -> None:
        shutil.rmtree(staged.staging_dir, ignore_errors=True)
