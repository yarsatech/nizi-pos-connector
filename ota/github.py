"""GitHub Releases lookup and platform manifest parsing for OTA (no UI)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, Optional

import requests

from config import OTA_HTTP_USER_AGENT, _dist_config_paths
from ota.versioning import is_newer

LogFn = Optional[Callable[[str], None]]

_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")
GITHUB_LATEST_RELEASE_URL = "https://api.github.com/repos/{repo}/releases/latest"


@dataclass(frozen=True)
class UpdateInfo:
    latest_version: str
    zip_url: str
    sha256: str


def _log(write_log: LogFn, message: str) -> None:
    if write_log:
        write_log(message)


def load_repo_from_embedded_source(*, write_log: LogFn = None) -> Optional[str]:
    """Read ``github_repo`` from bundled ``config.json`` (including macOS .app Resources)."""
    try:
        for src_path in _dist_config_paths():
            if not src_path.is_file():
                continue
            payload = json.loads(src_path.read_text(encoding="utf-8"))
            repo = (payload.get("github_repo") or "").strip()
            if repo:
                return repo
        return None
    except Exception as e:
        _log(write_log, f"[load_repo_from_embedded_source] failed: {e}")
        return None


def fetch_latest_release_json(
    repo: str,
    *,
    api_url_template: str = GITHUB_LATEST_RELEASE_URL,
    timeout_s: int = 20,
    write_log: LogFn = None,
) -> Optional[dict]:
    api_url = api_url_template.format(repo=repo)
    try:
        r = requests.get(api_url, headers={"User-Agent": OTA_HTTP_USER_AGENT}, timeout=timeout_s)
        if r.status_code != 200:
            _log(write_log, f"[fetch_latest_release_json] status_code={r.status_code}")
            return None
        return r.json()
    except Exception as e:
        _log(write_log, f"[fetch_latest_release_json] failed: {e}")
        return None


def download_text(url: str, *, timeout_s: int = 20, write_log: LogFn = None) -> Optional[str]:
    try:
        r = requests.get(url, headers={"User-Agent": OTA_HTTP_USER_AGENT}, timeout=timeout_s)
        if r.status_code != 200:
            _log(write_log, f"[download_text] status_code={r.status_code}")
            return None
        return r.text
    except Exception as e:
        _log(write_log, f"[download_text] failed: {e}")
        return None


def parse_update_info(
    release: dict,
    *,
    current_version: str,
    manifest_asset_name: str,
    timeout_s: int = 20,
    write_log: LogFn = None,
) -> Optional[UpdateInfo]:
    """Resolve the platform manifest of *release* into an :class:`UpdateInfo` when it is newer."""
    assets = release.get("assets") or []
    manifest_asset = next((a for a in assets if (a.get("name") or "") == manifest_asset_name), None)
    if not manifest_asset or not manifest_asset.get("browser_download_url"):
        _log(write_log, f"[parse_update_info] asset {manifest_asset_name!r} not found")
        return None

    manifest_text = download_text(
        manifest_asset["browser_download_url"], timeout_s=timeout_s, write_log=write_log
    )
    if not manifest_text:
        return None
    try:
        manifest = json.loads(manifest_text)
    except ValueError:
        _log(write_log, "[parse_update_info] manifest parse failed")
        return None
    if not isinstance(manifest, dict):
        _log(write_log, "[parse_update_info] manifest is not a JSON object")
        return None

    latest_version = str(manifest.get("version") or release.get("tag_name") or "").strip().lstrip("vV")
    sha256 = str(manifest.get("sha256") or "").strip().lower()
    if not latest_version or not _SHA256_HEX.fullmatch(sha256):
        _log(write_log, "[parse_update_info] manifest missing version or valid sha256")
        return None

    zip_url = str(manifest.get("zip_url") or "").strip()
    if not zip_url and manifest.get("zip_asset_name"):
        zip_asset = next((a for a in assets if a.get("name") == manifest["zip_asset_name"]), None)
        zip_url = str((zip_asset or {}).get("browser_download_url") or "").strip()
    if not zip_url.startswith("https://"):
        _log(write_log, "[parse_update_info] HTTPS zip_url not found in manifest/assets")
        return None

    if not is_newer(latest_version, current_version):
        _log(
            write_log,
            f"[parse_update_info] up to date: latest={latest_version!r} current={current_version!r}",
        )
        return None

    return UpdateInfo(latest_version=latest_version, zip_url=zip_url, sha256=sha256)
