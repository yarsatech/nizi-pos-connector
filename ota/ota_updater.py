import argparse
import hashlib
import json
from typing import Optional
import logging
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile

from config import (
    MAIN_EXE_BASENAME,
    OTA_HELPER_CAPTION,
    OTA_STAGING_DIR_PREFIX,
    OTA_TEMP_DIR_NAME,
)


logger = logging.getLogger("nizi_pos_connector.ota_updater")

# Exit code when the operator declines (or the OS refuses) privilege elevation.
EXIT_ELEVATION_REFUSED = 3

# Swap journal and work areas, all inside the install directory so that every move of the
# swap is a same-volume rename. The journal records the phase and the entries being replaced;
# the next updater run reads it to roll back or finish an interrupted swap.
SWAP_JOURNAL_NAME = ".nizi-ota-swap.json"
SWAP_INCOMING_NAME = ".nizi-ota-incoming"
SWAP_BACKUP_NAME = ".nizi-ota-backup"
_SWAP_WORK_ENTRIES = frozenset({SWAP_JOURNAL_NAME, SWAP_INCOMING_NAME, SWAP_BACKUP_NAME})


def _configure_logger(log_file: Optional[str]):
    if not log_file:
        return
    try:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        if os.name == "posix":
            # The log lives in the invoking user's directory; an elevated (root) helper must not
            # follow a symlink planted there, or it would append to an arbitrary system file.
            fd = os.open(log_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            import stat as _stat
            if not _stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise OSError("updater log path is not a regular file")
            file_handler: logging.Handler = logging.StreamHandler(os.fdopen(fd, "a", encoding="utf-8"))
        else:
            file_handler = logging.FileHandler(log_file, encoding="utf-8")
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
            datefmt="%H:%M:%S",
            handlers=[file_handler, logging.StreamHandler(sys.stdout)],
        )
    except Exception:
        pass


def _show_error_box(text: str, caption: str = OTA_HELPER_CAPTION):
    """
    Show a platform-appropriate error message box (best-effort).
    """
    if sys.platform.startswith("win"):
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, caption, 0x10)
        except Exception:
            pass
    elif sys.platform.startswith("darwin"):
        try:
            # Text travels as argv, never inside the AppleScript source (no quoting/injection).
            subprocess.run(
                [
                    "osascript",
                    "-e", "on run argv",
                    "-e", "display alert (item 1 of argv) message (item 2 of argv) as critical",
                    "-e", "end run",
                    caption,
                    text,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


def _preserve_installed_entry(
    entry: str, updater_exe_name_lower: str, is_mac_bundle: bool, *, preserve_updater: bool = True
) -> bool:
    """True for installed entries the swap must leave in place.

    The Inno Setup uninstaller (``unins*``) is always kept. The updater is kept only while it
    runs from inside the install directory and therefore cannot replace its own executable;
    a helper running from the download staging directory replaces the installed copy.
    """
    if entry in _SWAP_WORK_ENTRIES:
        return True
    if is_mac_bundle:
        return False
    lower = entry.lower()
    if lower == updater_exe_name_lower:
        return preserve_updater
    if sys.platform.startswith("win") and lower.startswith("unins"):
        return True
    return False


def _is_within(path: str, directory: str) -> bool:
    """True when *path* resolves inside *directory* (case-insensitive on Windows)."""
    try:
        path_abs = os.path.normcase(os.path.realpath(path))
        dir_abs = os.path.normcase(os.path.realpath(directory))
        return os.path.commonpath([path_abs, dir_abs]) == dir_abs
    except ValueError:  # different drives on Windows
        return False


def _safe_delete_entry(path: str):
    if os.path.isfile(path) or os.path.islink(path):
        os.unlink(path)
    else:
        shutil.rmtree(path, ignore_errors=True)


def _resolve_main_exe_path(base_dir: str) -> Optional[str]:
    name = (MAIN_EXE_BASENAME or "").strip()
    if not name:
        return None
    if sys.platform.startswith("win"):
        candidate = f"{name}.exe"
        candidate_path = os.path.join(base_dir, candidate)
        if os.path.isfile(candidate_path):
            return candidate_path
    elif sys.platform.startswith("linux"):
        candidate = name
        candidate_path = os.path.join(base_dir, candidate)
        if os.path.isfile(candidate_path):
            return candidate_path
    elif sys.platform.startswith("darwin"):
        candidates = [
            name,
            os.path.join(f"{name}.app", "Contents", "MacOS", name),
            os.path.join("Contents", "MacOS", name),
        ]
        for cand in candidates:
            candidate_path = os.path.join(base_dir, cand)
            if os.path.isfile(candidate_path):
                return candidate_path
    return None


def _restart_app(exe_path: str, target_dir: str) -> None:
    """Relaunch the application from the non-elevated updater process.

    The elevated helper never relaunches the app: on Windows an over-the-shoulder UAC
    elevation runs under a different administrator account, whose profile would hold a
    different ``user_config_dir`` and DPAPI master key (and therefore a new API key).
    """
    if sys.platform.startswith("darwin"):
        app_idx = exe_path.find(".app")
        bundle_path = exe_path[:app_idx + 4] if app_idx != -1 else target_dir
        subprocess.Popen(["open", "-n", bundle_path])
        return
    subprocess.Popen([exe_path], cwd=target_dir)


def _is_dir_writable(path: str) -> bool:
    """Probe real write access to a directory (reliable across Windows ACLs and POSIX)."""
    if not os.path.isdir(path):
        return False
    probe = os.path.join(path, f".ota_write_probe_{os.getpid()}")
    try:
        with open(probe, "w", encoding="utf-8") as f:
            f.write("")
        os.unlink(probe)
        return True
    except OSError:
        try:
            if os.path.exists(probe):
                os.unlink(probe)
        except OSError:
            pass
        return False


def _is_macos_bundle_writable(target_dir: str) -> bool:
    """Return True if target .app and its Contents directory are writable."""
    if not _is_dir_writable(target_dir):
        return False
    contents = os.path.join(target_dir, "Contents")
    if os.path.isdir(contents) and not _is_dir_writable(contents):
        return False
    return True


def _is_install_dir_writable(target_dir: str) -> bool:
    """Return True if the installed application folder can be modified by current user."""
    if _is_macos_app_bundle(target_dir):
        return _is_macos_bundle_writable(target_dir)
    return _is_dir_writable(target_dir)


def _relaunch_elevated_windows(argv: list[str]) -> int:
    """Request UAC elevation on Windows via ShellExecuteExW and wait for completion."""
    import ctypes
    from ctypes import wintypes

    params = subprocess.list2cmdline(argv[1:])

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = argv[0]
    sei.lpParameters = params
    sei.nShow = 1

    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
        logger.error("Windows UAC elevation failed or was cancelled.")
        return EXIT_ELEVATION_REFUSED
    if not sei.hProcess:
        return 0
    ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 0xFFFFFFFF)
    exit_code = wintypes.DWORD(1)
    ctypes.windll.kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code))
    ctypes.windll.kernel32.CloseHandle(sei.hProcess)
    return int(exit_code.value)


def _relaunch_elevated(argv: list[str]) -> int:
    """Re-run updater with OS-appropriate administrator privileges."""
    if sys.platform.startswith("darwin"):
        return _relaunch_elevated_macos(argv)
    if sys.platform.startswith("win"):
        return _relaunch_elevated_windows(argv)
    pkexec = shutil.which("pkexec")
    if pkexec:
        res = subprocess.run([pkexec] + argv)
        # pkexec: 126 = authorization denied, 127 = dialog dismissed.
        return EXIT_ELEVATION_REFUSED if res.returncode in (126, 127) else res.returncode
    logger.error("No privilege elevation helper (pkexec) found on Linux.")
    return EXIT_ELEVATION_REFUSED


def _relaunch_elevated_macos(argv: list[str]) -> int:
    """Prompt macOS administrator privileges via osascript and re-run updater."""
    quoted_cmd = " ".join(shlex.quote(arg) for arg in argv)
    # Escape backslashes and double quotes for AppleScript string literal
    applescript_cmd = quoted_cmd.replace("\\", "\\\\").replace('"', '\\"')
    res = subprocess.run(
        ["osascript", "-e", f'do shell script "{applescript_cmd}" with administrator privileges'],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        err = (res.stderr or "").strip() or "Administrator authorization failed or was cancelled."
        logger.error("macOS elevated OTA launch failed: %s", err)
        if "-128" in err or "User canceled" in err:
            return EXIT_ELEVATION_REFUSED
    return res.returncode


def _terminate_posix_app_processes(
    target_dir: str,
    main_exe_name: str,
    updater_exe_name: str,
    owner_uid: Optional[int] = None,
) -> None:
    """Terminate the invoking user's app / backend processes, never this updater or its parent.

    An elevated helper runs as root; ``owner_uid`` restricts it to the user who requested the
    update so other users' sessions on a shared machine are left running.
    """
    my_pid = os.getpid()
    parent_pid = os.getppid()
    search_terms = [main_exe_name]
    if sys.platform.startswith("darwin"):
        search_terms.append("nizi-pos-backend")

    candidate_pids: set[int] = set()
    for term in search_terms:
        try:
            cmd = ["pgrep", "-f", term] if owner_uid is None else ["pgrep", "-U", str(owner_uid), "-f", term]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                for tok in res.stdout.splitlines():
                    tok = tok.strip()
                    if tok.isdigit():
                        candidate_pids.add(int(tok))
        except Exception:
            pass

    if not candidate_pids:
        return

    updater_lower = updater_exe_name.lower()
    target_abs = os.path.abspath(target_dir)
    for pid in sorted(candidate_pids):
        if pid in (my_pid, parent_pid):
            continue
        try:
            ps_res = subprocess.run(
                ["ps", "-p", str(pid), "-o", "command="],
                capture_output=True,
                text=True,
            )
            cmd = (ps_res.stdout or "").strip()
            if not cmd:
                continue
            cmd_lower = cmd.lower()
            if updater_lower and updater_lower in cmd_lower:
                logger.info("Skipping updater process PID %s (%s)", pid, cmd)
                continue
            if target_abs in cmd or any(t in os.path.basename(cmd.split()[0]) for t in search_terms):
                os.kill(pid, getattr(signal, "SIGKILL", 9))
        except ProcessLookupError:
            pass
        except Exception as e:
            logger.warning("Failed to terminate PID %s: %s", pid, e)


def _finalize_macos_bundle(target_dir: str) -> None:
    """Strip quarantine, keep a root-installed bundle root-owned, and re-sign the bundle seal.

    The LaunchAgent starts this bundle for every user, so it must not be writable by any one
    of them; updates of a root-owned bundle go through the elevated helper.
    """
    try:
        subprocess.run(["xattr", "-cr", target_dir], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    if os.geteuid() == 0:
        try:
            subprocess.run(
                ["chown", "-R", "root:wheel", target_dir],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
    codesign = shutil.which("codesign")
    if codesign:
        res = subprocess.run(
            [codesign, "--force", "--deep", "--sign", "-", target_dir],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            logger.warning("Ad-hoc codesign returned %s: %s", res.returncode, res.stderr.strip())


def _move_with_retry(src: str, dst: str, *, retries: int = 25, delay_s: float = 0.2):
    """
    Windows can temporarily lock files right as the app exits.
    This small retry loop makes the update more robust.
    """
    last_exc: Optional[Exception] = None
    for _ in range(retries):
        try:
            shutil.move(src, dst)
            return
        except PermissionError as e:
            last_exc = e
            time.sleep(delay_s)
        except Exception:
            raise
    if last_exc:
        raise last_exc


def _is_macos_app_bundle(path: Optional[str]) -> bool:
    return bool(path) and sys.platform.startswith("darwin") and path.rstrip(os.sep).endswith(".app")


def _cleanup_download_staging(update_zip: str) -> None:
    """Remove the frontend's download staging directory once the archive is consumed."""
    staging = os.path.dirname(os.path.abspath(update_zip))
    if os.path.basename(staging).startswith(OTA_TEMP_DIR_NAME):
        shutil.rmtree(staging, ignore_errors=True)


def _extract_update_zip(update_zip: str, extract_root: str) -> None:
    """Validate archive members against Zip Slip and extract (preserving symlinks on macOS)."""
    extract_root_abs = os.path.abspath(extract_root)
    with zipfile.ZipFile(update_zip, "r") as zf:
        for member in zf.infolist():
            member_target = os.path.abspath(os.path.join(extract_root, member.filename))
            if not member_target.startswith(extract_root_abs + os.sep) and member_target != extract_root_abs:
                raise RuntimeError(f"Zip slip security violation: {member.filename} resolves outside destination")

        if sys.platform.startswith("darwin"):
            ditto_res = subprocess.run(
                ["ditto", "-x", "-k", update_zip, extract_root],
                capture_output=True,
                text=True,
            )
            if ditto_res.returncode != 0:
                raise RuntimeError(f"ditto extraction failed: {ditto_res.stderr.strip()}")
            # Verify no extracted symlink escapes extract_root
            for root_dir, dirnames, filenames in os.walk(extract_root_abs):
                for entry_name in dirnames + filenames:
                    entry_path = os.path.join(root_dir, entry_name)
                    if os.path.islink(entry_path):
                        resolved = os.path.realpath(entry_path)
                        if not resolved.startswith(extract_root_abs + os.sep) and resolved != extract_root_abs:
                            raise RuntimeError(f"Zip slip symlink violation: {entry_name} resolves outside destination")
        else:
            zf.extractall(extract_root)
            # Preserve POSIX file permissions (e.g. Linux +x executable binaries/shared libs)
            if os.name == "posix":
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    mode = (member.external_attr >> 16) & 0o777
                    if mode:
                        target = os.path.abspath(os.path.join(extract_root, member.filename))
                        if os.path.isfile(target):
                            os.chmod(target, mode)


def _copy_entry_preserving_symlinks(src: str, dst: str) -> None:
    if os.path.lexists(dst):
        _safe_delete_entry(dst)
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)
    elif os.path.isdir(src):
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst)


def _find_app_root(extract_root: str, target_dir: Optional[str] = None) -> Optional[str]:
    if _is_macos_app_bundle(target_dir):
        contents_exe = os.path.join(extract_root, "Contents", "MacOS", MAIN_EXE_BASENAME)
        if os.path.isfile(contents_exe):
            return extract_root
        try:
            for name in os.listdir(extract_root):
                candidate = os.path.join(extract_root, name)
                if os.path.isdir(candidate) and os.path.isfile(
                    os.path.join(candidate, "Contents", "MacOS", MAIN_EXE_BASENAME)
                ):
                    return candidate
        except Exception:
            pass
        return None

    if _resolve_main_exe_path(extract_root):
        return extract_root

    try:
        for name in os.listdir(extract_root):
            candidate = os.path.join(extract_root, name)
            if os.path.isdir(candidate) and _resolve_main_exe_path(candidate):
                return candidate
    except Exception:
        pass

    return None


def _update_windows_registry_version(new_version: str):
    if not sys.platform.startswith("win"):
        return
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Nizi POS Connector_is1"
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE)
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, new_version)
            winreg.CloseKey(key)
            logger.info(f"Updated HKCU registry DisplayVersion to {new_version}")
            return
        except FileNotFoundError:
            logger.info("Uninstall key not found in HKCU, trying HKLM...")

        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_SET_VALUE)
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, new_version)
            winreg.CloseKey(key)
            logger.info(f"Updated HKLM registry DisplayVersion to {new_version}")
        except FileNotFoundError:
            logger.warning("Uninstall key not found in HKLM either.")
        except PermissionError:
            logger.warning("Permission denied writing to HKLM registry.")
    except Exception as e:
        logger.error(f"Failed to update registry: {e}")


def _terminate_running_app(target_dir: str, updater_exe_name: str, owner_uid: Optional[int] = None) -> None:
    """Forcibly stop running app instances so installed files are unlocked."""
    logger.info("Terminating any running instances of %s...", MAIN_EXE_BASENAME)
    try:
        if sys.platform.startswith("win"):
            exe_names = [MAIN_EXE_BASENAME]
            if not MAIN_EXE_BASENAME.lower().endswith(".exe"):
                exe_names.append(f"{MAIN_EXE_BASENAME}.exe")
            for name in exe_names:
                subprocess.run(
                    ["taskkill", "/F", "/IM", name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        else:
            _terminate_posix_app_processes(
                target_dir, MAIN_EXE_BASENAME.replace(".exe", ""), updater_exe_name, owner_uid
            )
        time.sleep(0.5)  # allow the OS to release file locks
    except Exception as e:
        logger.warning("Failed to terminate app processes: %s", e)


def _write_journal(target_dir: str, state: dict) -> None:
    """Atomically replace the swap journal (write, fsync, rename)."""
    path = os.path.join(target_dir, SWAP_JOURNAL_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _read_journal(target_dir: str) -> Optional[dict]:
    path = os.path.join(target_dir, SWAP_JOURNAL_NAME)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        logger.warning("Swap journal is unreadable; treating the swap as interrupted mid-rename.")
        return {"phase": "swapping"}
    return state if isinstance(state, dict) else {"phase": "swapping"}


def _remove_journal(target_dir: str) -> None:
    for name in (SWAP_JOURNAL_NAME, SWAP_JOURNAL_NAME + ".tmp"):
        try:
            os.unlink(os.path.join(target_dir, name))
        except FileNotFoundError:
            pass


def _restore_backup(target_dir: str, old_entries: Optional[list], new_entries: Optional[list]) -> None:
    """Put every backed-up entry back, removing what the interrupted swap installed.

    An entry present in the backup was moved out, so its name in *target_dir* now holds new
    content. A name listed in *new_entries* but not in *old_entries* was introduced by the
    update. Everything else (old entries not yet moved, preserved entries such as the
    uninstaller) stays untouched. Without a readable journal only names that also exist in the
    backup are replaced.
    """
    backup_dir = os.path.join(target_dir, SWAP_BACKUP_NAME)
    backed_up = set(os.listdir(backup_dir)) if os.path.isdir(backup_dir) else set()
    introduced = set(new_entries or ()) - set(old_entries or ())
    for entry in os.listdir(target_dir):
        if entry in _SWAP_WORK_ENTRIES:
            continue
        if entry in backed_up or entry in introduced:
            path = os.path.join(target_dir, entry)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.unlink(path)
    for entry in backed_up:
        _move_with_retry(os.path.join(backup_dir, entry), os.path.join(target_dir, entry))
    shutil.rmtree(backup_dir, ignore_errors=True)


def recover_interrupted_swap(target_dir: str) -> Optional[str]:
    """Resolve a swap left behind by a terminated updater.

    Returns ``"discarded"`` (interrupted while copying; the old install was never touched),
    ``"restored"`` (interrupted mid-swap; the previous version is back), ``"completed"``
    (the new version was fully in place; leftovers removed) or ``None`` (nothing to do).
    """
    state = _read_journal(target_dir)
    incoming = os.path.join(target_dir, SWAP_INCOMING_NAME)
    if state is None:
        # No journal: an incoming copy can only be a leftover from before the journal existed.
        if os.path.isdir(incoming):
            shutil.rmtree(incoming, ignore_errors=True)
        return None
    phase = state.get("phase")
    logger.warning("Found an interrupted update (phase %s); recovering.", phase)
    if phase == "swapping":
        _restore_backup(target_dir, state.get("old_entries"), state.get("new_entries"))
        if _is_macos_app_bundle(target_dir):
            _finalize_macos_bundle(target_dir)
        outcome = "restored"
    elif phase == "installed":
        outcome = "completed"
    else:
        outcome = "discarded"
    shutil.rmtree(incoming, ignore_errors=True)
    shutil.rmtree(os.path.join(target_dir, SWAP_BACKUP_NAME), ignore_errors=True)
    _remove_journal(target_dir)
    logger.info("Interrupted update recovery: %s.", outcome)
    return outcome


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _apply_update(
    *,
    target_dir: str,
    update_zip: str,
    main_exe_arg: Optional[str],
    log_file: Optional[str],
    new_version: Optional[str],
    expected_sha256: Optional[str] = None,
    owner_uid: Optional[int] = None,
) -> int:
    """Swap the installed application files for the archive contents, rolling back on failure.

    Returns 0 on success, 1 on failure (with the previous install restored when possible).
    """
    updater_exe_name = os.path.basename(sys.executable)
    updater_exe_name_lower = updater_exe_name.lower()
    is_mac_bundle = _is_macos_app_bundle(target_dir)
    preserve_updater = _is_within(sys.executable, target_dir)
    # Moving an open log file on Windows raises WinError 32, so it is never backed up.
    log_file_abs = os.path.abspath(log_file) if log_file else None

    _terminate_running_app(target_dir, updater_exe_name, owner_uid)

    backup_dir: Optional[str] = None
    staging_dir: Optional[str] = None
    try:
        # A previous run that was terminated mid-swap is resolved before a new swap starts.
        recover_interrupted_swap(target_dir)
        staging_dir = tempfile.mkdtemp(prefix=OTA_STAGING_DIR_PREFIX)
        extract_root = os.path.join(staging_dir, "extract")
        os.makedirs(extract_root, exist_ok=True)

        if expected_sha256:
            # Copy into this process's private staging directory first and verify that copy:
            # the download directory is user-writable, so an elevated helper must never read
            # the archive from it after the digest check.
            private_zip = os.path.join(staging_dir, "update.zip")
            shutil.copyfile(update_zip, private_zip)
            actual = _sha256_file(private_zip)
            if actual.lower() != expected_sha256.strip().lower():
                raise RuntimeError("Update archive digest mismatch; the update was not applied.")
            update_zip = private_zip

        logger.info("Extracting update zip: %s", update_zip)
        _extract_update_zip(update_zip, extract_root)

        app_root = _find_app_root(extract_root, target_dir=target_dir)
        if not app_root:
            raise RuntimeError(f"Could not locate {MAIN_EXE_BASENAME} inside the update ZIP.")
        new_main_exe = _resolve_main_exe_path(app_root)
        if not new_main_exe or not os.path.exists(new_main_exe):
            raise RuntimeError(f"Update ZIP does not contain {MAIN_EXE_BASENAME}.")

        main_exe_path = (
            os.path.abspath(main_exe_arg)
            if main_exe_arg
            else (_resolve_main_exe_path(target_dir) or os.path.join(target_dir, MAIN_EXE_BASENAME))
        )

        # 1. Copy the new version into the install directory (slow; the old install is intact
        #    and an interruption here only leaves an incoming copy to discard).
        incoming = os.path.join(target_dir, SWAP_INCOMING_NAME)
        if os.path.lexists(incoming):
            shutil.rmtree(incoming)
        _write_journal(target_dir, {"phase": "staging", "version": new_version})
        os.makedirs(incoming)
        logger.info("Copying new files into: %s", incoming)
        for entry in os.listdir(app_root):
            # Never overwrite a running in-place updater or the Inno Setup uninstaller.
            if _preserve_installed_entry(entry, updater_exe_name_lower, is_mac_bundle, preserve_updater=preserve_updater):
                continue
            _copy_entry_preserving_symlinks(os.path.join(app_root, entry), os.path.join(incoming, entry))

        # Archives built before the updater shipped in OTA bundles lack it: carry it forward.
        updater_rel = os.path.join("Contents", "MacOS", updater_exe_name) if is_mac_bundle else updater_exe_name
        new_updater = os.path.join(incoming, updater_rel)
        old_updater = os.path.join(target_dir, updater_rel)
        if not preserve_updater and not os.path.exists(new_updater) and os.path.exists(old_updater):
            os.makedirs(os.path.dirname(new_updater), exist_ok=True)
            shutil.copy2(old_updater, new_updater)
        if os.name == "posix" and os.path.isfile(new_updater):
            os.chmod(new_updater, 0o755)

        # 2. Swap by same-volume renames: old entries into the backup, new entries into place.
        old_entries = [
            entry for entry in os.listdir(target_dir)
            if not _preserve_installed_entry(entry, updater_exe_name_lower, is_mac_bundle, preserve_updater=preserve_updater)
            and not (log_file_abs and os.path.abspath(os.path.join(target_dir, entry)).lower() == log_file_abs.lower())
        ]
        backup_dir = os.path.join(target_dir, SWAP_BACKUP_NAME)
        if os.path.lexists(backup_dir):
            shutil.rmtree(backup_dir)
        os.makedirs(backup_dir)
        new_entries = os.listdir(incoming)
        _write_journal(target_dir, {
            "phase": "swapping", "version": new_version, "old_entries": old_entries, "new_entries": new_entries,
        })
        logger.info("Swapping %d entries in: %s", len(old_entries), target_dir)
        for entry in old_entries:
            _move_with_retry(os.path.join(target_dir, entry), os.path.join(backup_dir, entry))
        for entry in new_entries:
            _move_with_retry(os.path.join(incoming, entry), os.path.join(target_dir, entry))
        os.rmdir(incoming)

        if is_mac_bundle:
            _finalize_macos_bundle(target_dir)

        if not os.path.exists(main_exe_path):
            raise RuntimeError(f"Update failed validation: {MAIN_EXE_BASENAME} not found after install.")
        if os.name == "posix" and os.path.isfile(main_exe_path):
            os.chmod(main_exe_path, 0o755)

        # 3. Commit: from here an interruption only leaves the backup to delete.
        _write_journal(target_dir, {"phase": "installed", "version": new_version})
        shutil.rmtree(backup_dir, ignore_errors=True)
        backup_dir = None
        _remove_journal(target_dir)

        if new_version:
            _update_windows_registry_version(new_version)
        logger.info("Update to %s installed.", new_version or "new version")
        return 0
    except Exception as e:
        logger.exception("OTA update failed")
        _show_error_box(str(e))
        try:
            outcome = recover_interrupted_swap(target_dir)
            if outcome == "restored":
                logger.info("Previous install restored.")
        except Exception:
            # Keep the journal and backup: the next updater run retries the recovery.
            logger.exception("Rollback failed; previous install preserved in %s", os.path.join(target_dir, SWAP_BACKUP_NAME))
            _show_error_box(
                "Update rollback failed. The previous installation is preserved at:\n"
                f"{os.path.join(target_dir, SWAP_BACKUP_NAME)}\n"
                "It is restored automatically on the next update attempt."
            )
        return 1
    finally:
        if staging_dir and os.path.isdir(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)


def _launch_installed_app(target_dir: str, main_exe_arg: Optional[str]) -> None:
    exe = (
        os.path.abspath(main_exe_arg)
        if main_exe_arg and os.path.exists(main_exe_arg)
        else _resolve_main_exe_path(target_dir)
    )
    if exe and os.path.exists(exe):
        logger.info("Relaunching application: %s", exe)
        try:
            _restart_app(exe, target_dir)
            return
        except Exception:
            logger.exception("Relaunch of %s failed", exe)
    else:
        logger.error("Cannot relaunch: %s not found in %s", MAIN_EXE_BASENAME, target_dir)
    # Without this the operator is left with no app and no explanation.
    _show_error_box(
        "Nizi POS Connector could not be restarted automatically. "
        "Start it again from the Start menu, Applications folder or app launcher."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Nizi POS Connector OTA updater helper")
    parser.add_argument("--target-dir", required=True, help=f"Installed folder containing {MAIN_EXE_BASENAME}")
    parser.add_argument("--update-zip", required=True, help="Downloaded, SHA-256 verified OTA zip file")
    parser.add_argument("--main-exe", required=False, help=f"Path to {MAIN_EXE_BASENAME} inside target-dir")
    parser.add_argument("--log-file", required=False, help="Updater log file path")
    parser.add_argument("--new-version", required=False, help="Version being installed")
    # Internal: set on the privileged re-invocation, which installs but never relaunches.
    parser.add_argument("--sha256", required=False, help="Expected SHA-256 of the update zip")
    parser.add_argument("--owner-uid", type=int, required=False, help=argparse.SUPPRESS)
    parser.add_argument("--elevated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    _configure_logger(args.log_file)

    target_dir = os.path.abspath(args.target_dir)
    update_zip = os.path.abspath(args.update_zip)

    if not os.path.isdir(target_dir):
        _show_error_box(f"Updater cannot find target folder:\n{target_dir}")
        return 2
    if not os.path.exists(update_zip):
        _show_error_box(f"Updater cannot find update zip:\n{update_zip}")
        return 2

    if args.elevated:
        if not args.sha256:
            # Fail closed: an elevated helper only installs bytes pinned by its unelevated parent.
            logger.error("Elevated update refused: no archive digest supplied.")
            return 2
        return _apply_update(
            target_dir=target_dir,
            update_zip=update_zip,
            main_exe_arg=args.main_exe,
            log_file=args.log_file,
            new_version=args.new_version,
            expected_sha256=args.sha256,
            owner_uid=args.owner_uid,
        )

    try:
        if _is_install_dir_writable(target_dir):
            rc = _apply_update(
                target_dir=target_dir,
                update_zip=update_zip,
                main_exe_arg=args.main_exe,
                log_file=args.log_file,
                new_version=args.new_version,
                expected_sha256=args.sha256,
            )
        else:
            logger.info("Install directory requires administrator privileges; requesting elevation...")
            # Pin the archive bytes before elevating (the app verified them against the
            # manifest); the elevated helper re-verifies its private copy against this digest.
            pinned_sha256 = args.sha256 or _sha256_file(update_zip)
            elevated_argv = [
                sys.executable, "--target-dir", target_dir, "--update-zip", update_zip,
                "--sha256", pinned_sha256, "--elevated",
            ]
            if hasattr(os, "getuid"):
                elevated_argv.extend(["--owner-uid", str(os.getuid())])
            for flag, value in (
                ("--main-exe", args.main_exe),
                ("--log-file", args.log_file),
                ("--new-version", args.new_version),
            ):
                if value:
                    elevated_argv.extend([flag, value])
            rc = _relaunch_elevated(elevated_argv)
            if rc == EXIT_ELEVATION_REFUSED:
                _show_error_box("Administrator permission is required to update Nizi POS Connector.")
            elif rc != 0:
                logger.error("Elevated update returned %s", rc)
        # Relaunch as the invoking user: the new version on success, the restored one otherwise.
        _launch_installed_app(target_dir, args.main_exe)
        return rc
    finally:
        _cleanup_download_staging(update_zip)


if __name__ == "__main__":
    raise SystemExit(main())
