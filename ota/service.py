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
import time
import zipfile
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
# Download staging directories older than this are leftovers (on Windows the updater cannot
# delete the directory it runs from) and are purged before the next download.
_STALE_STAGING_AGE_S = 60 * 60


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


def _archive_member_named(zip_path: Path, name: str) -> Optional[zipfile.ZipInfo]:
    """Return the shallowest file member of *zip_path* whose basename is *name*."""
    with zipfile.ZipFile(zip_path) as zf:
        matches = [
            info for info in zf.infolist()
            if not info.is_dir() and info.filename.replace("\\", "/").rsplit("/", 1)[-1] == name
        ]
    return min(matches, key=lambda info: info.filename.count("/")) if matches else None


def stage_updater(staged: StagedUpdate, installed_updater: Path) -> Path:
    """Place the OTA helper that will perform the swap in the staging directory.

    The helper shipped in the verified archive is preferred, so updater fixes take effect
    for the very release that ships them and the installed helper is replaced by the swap.
    Archives without a helper fall back to a copy of the installed one. Running from the
    staging directory also means the helper never has to overwrite its own executable.
    """
    installed_updater = Path(installed_updater)
    dest = staged.staging_dir / installed_updater.name
    try:
        member = _archive_member_named(staged.zip_path, installed_updater.name)
        if member is not None:
            with zipfile.ZipFile(staged.zip_path) as zf, zf.open(member) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    except (OSError, zipfile.BadZipFile):
        member = None
    if member is None:
        shutil.copy2(installed_updater, dest)
    if os.name == "posix":
        os.chmod(dest, 0o755)
    return dest


def launch_updater(
    *,
    updater_exe: Path,
    main_exe: Path,
    installed_dir: Path,
    staged: StagedUpdate,
    log_file: Path,
) -> Path:
    """Spawn the detached OTA helper that swaps the installed files and relaunches the app.

    The helper runs from the staging directory (see :func:`stage_updater`). If the staged
    copy cannot be executed (for example a ``noexec`` temporary filesystem), the installed
    helper is used instead. Returns the path of the helper that was started.
    """
    installed_dir = Path(installed_dir)
    target_dir = resolve_ota_target_dir(installed_dir)
    args = [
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
        "--sha256",
        staged.info.sha256,
    ]

    # The helper must never inherit the caller's stdio: in headless mode stdout is the
    # JSON-RPC channel to the SwiftUI frontend.
    popen_kwargs: dict = {
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "posix":
        # Survive termination of the frontend process group that requested the update.
        popen_kwargs["start_new_session"] = True

    staged_updater = stage_updater(staged, Path(updater_exe))
    try:
        subprocess.Popen([str(staged_updater), *args], cwd=str(staged.staging_dir), **popen_kwargs)
        return staged_updater
    except OSError:
        if target_dir != installed_dir:
            # A macOS helper inside the bundle it replaces cannot perform the swap.
            raise
        subprocess.Popen([str(updater_exe), *args], cwd=str(installed_dir), **popen_kwargs)
        return Path(updater_exe)


def purge_stale_staging(temp_root: Optional[Path] = None, *, max_age_s: float = _STALE_STAGING_AGE_S) -> None:
    """Remove download staging directories left behind by earlier updates."""
    root = Path(temp_root or tempfile.gettempdir())
    cutoff = time.time() - max_age_s
    try:
        candidates = list(root.glob(f"{OTA_TEMP_DIR_NAME}_*"))
    except OSError:
        return
    for path in candidates:
        try:
            if path.is_dir() and path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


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
        purge_stale_staging()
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

        try:
            spawned = launch_updater(
                updater_exe=updater_exe,
                main_exe=main_exe,
                installed_dir=installed_dir,
                staged=staged,
                log_file=self.log_file,
            )
        except OSError as err:
            self.discard(staged)
            raise OtaError(f"Could not start the updater: {err}") from err
        self.log(f"[install] updater {spawned} launched for {staged.info.latest_version}")

    @staticmethod
    def discard(staged: StagedUpdate) -> None:
        shutil.rmtree(staged.staging_dir, ignore_errors=True)
