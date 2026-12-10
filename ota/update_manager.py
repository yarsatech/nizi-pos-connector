"""PyQt6 presentation layer for the OTA pipeline in ``ota.service``.

Network work runs on ``QThread`` workers; results are delivered to the GUI thread via
queued signals, so the tray UI stays responsive while a release check or download runs.
"""

from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import QEventLoop, QObject, QThread, pyqtSignal
from PyQt6.QtWidgets import QMessageBox

from config import UPDATE_ERROR_CAPTION, UPDATE_WINDOW_TITLE
from ota.github import UpdateInfo
from ota.service import OtaCancelled, OtaError, OtaService, StagedUpdate
from ui_components import ModernProgressDialog, ModernPromptDialog


class CheckWorker(QThread):
    """Runs :meth:`OtaService.check` off the GUI thread."""

    result = pyqtSignal(object)  # Optional[UpdateInfo]

    def __init__(self, service: OtaService):
        super().__init__()
        self._service = service

    def run(self):
        try:
            self.result.emit(self._service.check())
        except Exception as exc:  # network stack failures must never crash the tray
            self._service.log(f"[check] failed: {exc}")
            self.result.emit(None)


class DownloadWorker(QThread):
    """Runs :meth:`OtaService.download` off the GUI thread with cooperative cancellation."""

    progress_updated = pyqtSignal(int, int)  # written, total
    finished_ok = pyqtSignal(object)  # StagedUpdate
    failed = pyqtSignal(str, bool)  # message, cancelled

    def __init__(self, service: OtaService, info: UpdateInfo):
        super().__init__()
        self._service = service
        self._info = info
        self.is_cancelled = False

    def cancel(self):
        self.is_cancelled = True

    def run(self):
        try:
            staged = self._service.download(
                self._info,
                on_progress=self.progress_updated.emit,
                is_cancelled=lambda: self.is_cancelled,
            )
            self.finished_ok.emit(staged)
        except OtaCancelled:
            self.failed.emit("Cancelled", True)
        except OtaError as exc:
            self.failed.emit(str(exc), False)
        except Exception as exc:
            self.failed.emit(f"Update download failed: {exc}", False)


class UpdateManager(QObject):
    """Checks for an application update in the background and drives the install dialogs."""

    def __init__(self, service: OtaService, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.service = service
        self._check_worker: Optional[CheckWorker] = None
        self._on_launched: Optional[Callable[[], None]] = None

    def check_in_background(self, *, on_launched: Callable[[], None]) -> None:
        """Start a non-blocking release check; prompt the operator when an update exists.

        *on_launched* runs on the GUI thread after the OTA helper has been spawned and must
        terminate the application so the helper can replace its files.
        """
        if self._check_worker is not None and self._check_worker.isRunning():
            return
        self._on_launched = on_launched
        self._check_worker = CheckWorker(self.service)
        self._check_worker.result.connect(self._on_check_result)
        self._check_worker.start()

    def _on_check_result(self, info: Optional[UpdateInfo]) -> None:
        if info and self.prompt_and_install(info) and self._on_launched:
            self._on_launched()

    def prompt_and_install(self, info: UpdateInfo, parent_widget=None) -> bool:
        """Confirm, download, verify and hand off *info*. Returns True once the helper runs."""
        prompt = ModernPromptDialog(
            parent=parent_widget,
            title=UPDATE_WINDOW_TITLE,
            headline_text="Update Available",
            info_text=f"Install v{info.latest_version} (current: v{self.service.current_version}).",
            yes_text="Update Now",
            no_text="Later",
        )
        prompt.exec()
        if not prompt.is_accepted:
            self.service.log(f"[prompt] operator deferred {info.latest_version}")
            return False

        staged = self._download_with_progress(info, parent_widget)
        if staged is None:
            return False

        try:
            self.service.install(staged)
        except OtaError as exc:
            QMessageBox.critical(parent_widget, UPDATE_ERROR_CAPTION, str(exc))
            return False
        return True

    def _download_with_progress(self, info: UpdateInfo, parent_widget) -> Optional[StagedUpdate]:
        progress = ModernProgressDialog(
            parent=parent_widget,
            title=UPDATE_WINDOW_TITLE,
            label_text="Downloading update...",
        )
        worker = DownloadWorker(self.service, info)
        loop = QEventLoop()
        outcome: dict = {"staged": None, "error": None, "cancelled": False}

        def on_progress(written: int, total: int) -> None:
            if total > 0:
                progress.setRange(0, total)
                progress.setValue(min(written, total))
                progress.setLabelText(f"Downloading update... {written * 100 // total}%")
            else:
                progress.setRange(0, 0)
                progress.setLabelText(f"Downloading update... {written // 1024} KB")

        def on_ok(staged: StagedUpdate) -> None:
            outcome["staged"] = staged
            loop.quit()

        def on_failed(message: str, cancelled: bool) -> None:
            outcome["error"] = message
            outcome["cancelled"] = cancelled
            loop.quit()

        progress.canceled.connect(worker.cancel)
        progress.rejected.connect(worker.cancel)
        worker.progress_updated.connect(on_progress)
        worker.finished_ok.connect(on_ok)
        worker.failed.connect(on_failed)

        progress.show()
        worker.start()
        loop.exec()
        worker.wait()
        progress.close()

        if outcome["staged"] is not None:
            return outcome["staged"]
        if not outcome["cancelled"]:
            QMessageBox.critical(parent_widget, UPDATE_ERROR_CAPTION, outcome["error"] or "Update failed.")
        return None
