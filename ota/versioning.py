"""Semantic version parsing and ordering shared by application OTA and firmware checks.

Supports the version shapes produced by release tags and the firmware API:
``2.2.0``, ``v2.2.0``, ``2.2``, ``2.2.0-rc.1``, ``2.2.0+build.5`` and
prefixed firmware identifiers such as ``FW-B31-v1.2.0``.

Ordering follows SemVer 2.0.0 precedence rules:
* release components compare numerically, and trailing zeros are insignificant
  (``2.2`` == ``2.2.0``);
* a pre-release sorts below its release (``2.2.0-rc.1`` < ``2.2.0``);
* build metadata (``+...``) is ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Union

# A dotted numeric core is preferred so prefixes like "B31" in "FW-B31-v1.2.0" are skipped.
_DOTTED_CORE = re.compile(r"(\d+(?:\.\d+)+)(?:-([0-9A-Za-z.-]+))?")
_BARE_CORE = re.compile(r"(\d+)(?:-([0-9A-Za-z.-]+))?")

_Identifier = Union[int, str]


@dataclass(frozen=True)
class Version:
    release: tuple[int, ...]
    prerelease: tuple[_Identifier, ...] = ()

    def _key(self) -> tuple:
        release = list(self.release)
        while len(release) > 1 and release[-1] == 0:
            release.pop()
        if not self.prerelease:
            pre_key: tuple = (1,)
        else:
            pre_key = (0,) + tuple(
                (0, ident, "") if isinstance(ident, int) else (1, 0, ident)
                for ident in self.prerelease
            )
        return (tuple(release), pre_key)

    def __lt__(self, other: "Version") -> bool:
        return self._key() < other._key()

    def __le__(self, other: "Version") -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: "Version") -> bool:
        return self._key() > other._key()

    def __ge__(self, other: "Version") -> bool:
        return self._key() >= other._key()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Version) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __str__(self) -> str:
        text = ".".join(str(p) for p in self.release)
        if self.prerelease:
            text += "-" + ".".join(str(p) for p in self.prerelease)
        return text


def parse_version(text: Optional[str]) -> Optional[Version]:
    """Parse *text* into a :class:`Version`, or return ``None`` when no numeric core exists."""
    raw = (text or "").strip().split("+", 1)[0]
    if not raw:
        return None
    match = _DOTTED_CORE.search(raw) or _BARE_CORE.search(raw)
    if not match:
        return None
    release = tuple(int(part) for part in match.group(1).split("."))
    prerelease: tuple[_Identifier, ...] = ()
    if match.group(2):
        prerelease = tuple(
            int(ident) if ident.isdigit() else ident
            for ident in match.group(2).split(".")
            if ident
        )
    return Version(release=release, prerelease=prerelease)


def is_newer(candidate: Optional[str], current: Optional[str]) -> bool:
    """Return True when *candidate* is strictly newer than *current*.

    An unparseable candidate is never newer. An unparseable current version is
    treated as ``0`` so a valid release always supersedes it.
    """
    candidate_version = parse_version(candidate)
    if candidate_version is None:
        return False
    current_version = parse_version(current) or Version(release=(0,))
    return candidate_version > current_version
