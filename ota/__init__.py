"""Over-the-air updates (GitHub Releases) for Nizi POS Connector.

Module layout:
* ``versioning``   — SemVer parsing/ordering (app and firmware).
* ``repository``   — GitHub repository normalization and git-origin discovery.
* ``github``       — release lookup and platform manifest parsing.
* ``service``      — UI-agnostic check / download / verify / launch pipeline.
* ``update_manager`` — PyQt6 presentation layer over ``service``.
* ``ota_updater``  — standalone helper process that swaps the installed files.
* ``firmware_api`` — NiziPOS device firmware availability checks.

Submodules are imported explicitly; this package performs no eager imports so the
standalone updater and build tooling never load network or UI dependencies.
"""
