"""GitHub repository identifier normalization and git-origin discovery.

Dependency-free so it can be imported by ``build.spec`` and build scripts
without pulling in network or UI modules.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Optional

_SLUG = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_HTTPS = re.compile(r"github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
_SSH = re.compile(r"git@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?$")


def normalize_github_repo(repo: Optional[str]) -> Optional[str]:
    """Return ``owner/name`` for a slug, HTTPS URL, or SSH URL; ``None`` when invalid."""
    repo = (repo or "").strip()
    if not repo:
        return None
    if _SLUG.fullmatch(repo):
        return repo
    for pattern in (_HTTPS, _SSH):
        match = pattern.search(repo)
        if match:
            return f"{match.group(1)}/{match.group(2)}"
    return None


def git_origin_repo(work_tree: Optional[Path] = None) -> Optional[str]:
    """Resolve ``owner/name`` from ``remote.origin.url`` of the git work tree, if any."""
    cwd = str(work_tree or Path(__file__).resolve().parent.parent)
    try:
        result = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return normalize_github_repo(result.stdout)
