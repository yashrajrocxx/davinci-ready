"""QtWidgets GUI frontend over the resolve_media core.

One toolkit for Plasma, GNOME, and Hyprland/Wayland: native dialogs via
portals, system theme followed automatically, no compositor-specific code.
The core stays Qt-free; this module is only imported on demand.
"""
from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from .cli import SERVICE_UNIT_NAME
from .config import Settings
from .notify import notify
from .pipeline import JobOutcome, is_media_file, iter_media, process_file

try:
    from PySide6.QtCore import Qt, QThread, Signal, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (
        QApplication, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
        QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
        QMainWindow, QMessageBox, QProgressBar, QPushButton, QSpinBox,
        QSplitter, QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
        QWidget,
    )
    _HAVE_QT = True
except ImportError:  # pragma: no cover - GUI optional, core never needs Qt
    _HAVE_QT = False


def _require_qt() -> None:
    if not _HAVE_QT:
        raise SystemExit(
            "PySide6 is not installed. On CachyOS/Arch: sudo pacman -S pyside6"
        )


class JobWorker(QThread):
    """Background conversion. Honors cfg.workers; results via queued signals."""

    file_done = Signal(object)  # JobOutcome
    all_done = Signal()

    def __init__(self, files: list[Path], cfg: Settings,
                 base_dir: Path | None, parent=None):
        super().__init__(parent)
        self._files = files
        self._cfg = cfg
        self._base = base_dir
        self._stop = False

    def stop(self) -> None:
        """Finish the in-flight file(s), start nothing new."""
        self._stop = True

    def run(self) -> None:
        try:
            with ThreadPoolExecutor(max_workers=max(1, self._cfg.workers)) as ex:
                pending = {ex.submit(process_file, f, self._cfg, base_dir=self._base): f
                           for f in self._files}
                for fut in as_completed(pending):
                    if self._stop:
                        for p in pending:
                            p.cancel()
                        break
                    try:
                        self.file_done.emit(fut.result())
                    except Exception as e:  # never kill the thread on one file
                        src = pending[fut]
                        self.file_done.emit(JobOutcome(
                            "failed", src, None, f"Worker error: {e}"))
        finally:
            self.all_done.emit()


@dataclass
class _Row:
    item: QTreeWidgetItem
    source: Path


class SettingsDialog(QDialog):
    def __init__(self, cfg: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Resolve Media settings")
        self._cfg = cfg
        lay = QVBoxLayout(self)

        dirs = QGroupBox("Folders")
        form = QFormLayout(dirs)
        self.incoming = self._dir_row(form, "Watch folder", cfg.incoming)
        self.edit = self._dir_row(form, "Ready folder", cfg.edit)
        self.failed = self._dir_row(form, "Failed folder", cfg.failed)
        lay.addWidget(dirs)

        perf = QGroupBox("Conversion")
        pform = QFormLayout(perf)
        self.workers = QSpinBox()
        self.workers.setRange(1, 8)
        self.workers.setValue(cfg.workers)
        pform.addRow("Concurrent jobs", self.workers)
        self.nvdec = QCheckBox("Use NVIDIA decode acceleration when available")
        self.nvdec.setChecked(cfg.use_nvdec)
        pform.addRow(self.nvdec)
        self.settle = QDoubleSpinBox()
        self.settle.setRange(1.0, 30.0)
        self.settle.setSingleStep(0.5)
        self.settle.setValue(cfg.settle_seconds)
        pform.addRow("File settle time (s)", self.settle)
        self.notifs = QCheckBox("Desktop notifications")
        self.notifs.setChecked(cfg.notifications)
        pform.addRow(self.notifs)
        lay.addWidget(perf)

        watch = QGroupBox("Background watcher")
        wlay = QVBoxLayout(watch)
        self.watch_status = QLabel()
        wlay.addWidget(self.watch_status)
        wrow = QHBoxLayout()
        self.watch_toggle = QPushButton()
        self.watch_toggle.clicked.connect(self._toggle_watcher)
        self.autostart = QCheckBox("Start watcher at login")
        self.autostart.stateChanged.connect(self._toggle_autostart)
        wrow.addWidget(self.watch_toggle)
        wrow.addWidget(self.autostart)
        wrow.addStretch(1)
        wlay.addLayout(wrow)
        lay.addWidget(watch)
        self._refresh_watcher()

        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _dir_row(self, form: QFormLayout, label: str, value: Path) -> QLineEdit:
        row = QHBoxLayout()
        edit = QLineEdit(str(value))
        browse = QPushButton("Browse")
        browse.clicked.connect(lambda: self._browse(edit))
        row.addWidget(edit, 1)
        row.addWidget(browse)
        form.addRow(label, row)
        return edit

    def _browse(self, edit: QLineEdit) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose folder", edit.text())
        if d:
            edit.setText(d)

    @staticmethod
    def _systemctl(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["systemctl", "--user", *args],
                              capture_output=True, timeout=30)

    def _watch_state(self) -> tuple[bool, bool]:
        try:
            active = self._systemctl("is-active", SERVICE_UNIT_NAME
                                     ).stdout.decode().strip() == "active"
            enabled = self._systemctl("is-enabled", SERVICE_UNIT_NAME
                                      ).stdout.decode().strip() == "enabled"
        except (OSError, subprocess.SubprocessError):
            active, enabled = False, False
        return active, enabled

    def _refresh_watcher(self) -> None:
        active, enabled = self._watch_state()
        self.watch_status.setText(
            f"Watcher is {'running' if active else 'stopped'}; "
            f"autostart is {'on' if enabled else 'off'}.")
        self.watch_toggle.setText("Stop watcher" if active else "Start watcher")
        self.autostart.blockSignals(True)
        self.autostart.setChecked(enabled)
        self.autostart.blockSignals(False)

    def _toggle_watcher(self) -> None:
        active, _ = self._watch_state()
        try:
            self._systemctl("stop" if active else "start", SERVICE_UNIT_NAME)
        except (OSError, subprocess.SubprocessError) as e:
            QMessageBox.warning(self, "Watcher", f"Could not switch watcher:\n{e}")
        self._refresh_watcher()

    def _toggle_autostart(self) -> None:
        try:
            if self.autostart.isChecked():
                self._systemctl("enable", SERVICE_UNIT_NAME)
            else:
                self._systemctl("disable", SERVICE_UNIT_NAME)
        except (OSError, subprocess.SubprocessError) as e:
            QMessageBox.warning(self, "Watcher", f"Could not change autostart:\n{e}")
        self._refresh_watcher()

    def _save(self) -> None:
        self._cfg.incoming = Path(self.incoming.text()).expanduser()
        self._cfg.edit = Path(self.edit.text()).expanduser()
        self._cfg.failed = Path(self.failed.text()).expanduser()
        self._cfg.workers = int(self.workers.value())
        self._cfg.use_nvdec = self.nvdec.isChecked()
        self._cfg.settle_seconds = float(self.settle.value())
        self._cfg.notifications = self.notifs.isChecked()
        try:
            self._cfg.save()
        except OSError as e:
            QMessageBox.warning(self, "Settings", f"Could not save:\n{e}")
            return
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self, cfg: Settings):
        super().__init__()
        self._cfg = cfg
        self._rows: dict[str, _Row] = {}
        self._folder_roots: list[Path] = []
        self._worker: JobWorker | None = None
        self._total = 0
        self._finished = 0
        self.setWindowTitle("Resolve Media")
        self.resize(860, 600)

        central = QWidget()
        self.setCentralWidget(central)
        lay = QVBoxLayout(central)

        bar = QHBoxLayout()
        add_files = QPushButton("Add files")
        add_files.clicked.connect(self._add_files)
        add_folder = QPushButton("Add folder")
        add_folder.clicked.connect(self._add_folder)
        self.check_btn = QPushButton("Check selected")
        self.check_btn.clicked.connect(self._check_selected)
        self.start_btn = QPushButton("Make ready")
        self.start_btn.clicked.connect(self._start)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        remove_btn = QPushButton("Remove selected")
        remove_btn.clicked.connect(self._remove_selected)
        settings_btn = QPushButton("Settings")
        settings_btn.clicked.connect(self._open_settings)
        for b in (add_files, add_folder, self.check_btn, self.start_btn,
                  self.stop_btn, remove_btn, settings_btn):
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)

        split = QSplitter(Qt.Vertical)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "Status", "Result"])
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self._show_details)
        self.tree.setAcceptDrops(True)
        self.tree.dragEnterEvent = self._drag_enter  # type: ignore[method-assign]
        self.tree.dropEvent = self._drop  # type: ignore[method-assign]
        split.addWidget(self.tree)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("Select a file to see analysis details.")
        split.addWidget(self.details)
        split.setSizes([380, 220])
        lay.addWidget(split, 1)

        out = QHBoxLayout()
        out.addWidget(QLabel("Output folder (empty = Ready folder):"))
        self.output = QLineEdit()
        self.output.setPlaceholderText(str(cfg.edit))
        out_browse = QPushButton("Browse")
        out_browse.clicked.connect(self._browse_output)
        open_edit = QPushButton("Open Ready folder")
        open_edit.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(cfg.edit))))
        out.addWidget(self.output, 1)
        out.addWidget(out_browse)
        out.addWidget(open_edit)
        lay.addLayout(out)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        lay.addWidget(self.progress)
        self.status = QLabel("Add files or a folder, then Make ready.")
        lay.addWidget(self.status)

    # -- file intake ----------------------------------------------------
    def _add_paths(self, paths: list[Path]) -> None:
        media, skipped = iter_media(paths)
        for p in paths:
            if p.is_dir():
                self._folder_roots.append(p)
        for f in media:
            key = str(f)
            if key not in self._rows:
                item = QTreeWidgetItem([f.name, "queued", ""])
                item.setData(0, Qt.UserRole, key)
                self.tree.addTopLevelItem(item)
                self._rows[key] = _Row(item, f)
        msg = f"{len(media)} file(s) queued."
        if skipped:
            msg += f" {len(skipped)} non-media skipped."
        self.status.setText(msg)

    def _add_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Add media files")
        self._add_paths([Path(f) for f in files])

    def _add_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Add folder")
        if d:
            self._add_paths([Path(d)])

    def _drag_enter(self, event) -> None:  # noqa: N802 (Qt override)
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def _drop(self, event) -> None:  # noqa: N802 (Qt override)
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls()
                 if u.isLocalFile()]
        self._add_paths(paths)
        event.acceptProposedAction()

    def _remove_selected(self) -> None:
        for item in self.tree.selectedItems():
            key = item.data(0, Qt.UserRole)
            self._rows.pop(key, None)
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))

    # -- details --------------------------------------------------------
    def _show_details(self) -> None:
        from .compat import analyze
        from .probe import probe

        items = self.tree.selectedItems()
        if not items:
            return
        key = items[0].data(0, Qt.UserRole)
        row = self._rows.get(key)
        if row is None:
            return
        try:
            r = probe(row.source, ffprobe_path=self._cfg.ffprobe_path)
            c = analyze(r)
            lines = [r.summary(), "", c.user_summary(), ""]
            lines += [f"- {x}" for x in c.reasons]
            self.details.setPlainText("\n".join(lines))
        except Exception as e:
            self.details.setPlainText(f"Could not analyze:\n{e}")

    def _check_selected(self) -> None:
        self._show_details()
        self.status.setText("Analysis shown below.")

    # -- run ------------------------------------------------------------
    def _output_root(self) -> Path:
        text = self.output.text().strip()
        return Path(text).expanduser() if text else self._cfg.edit

    def _base_dir(self, files: list[Path]) -> Path | None:
        if len(self._folder_roots) == 1:
            root = self._folder_roots[0].resolve()
            if all(str(f.resolve()).startswith(str(root)) for f in files):
                return self._folder_roots[0]
        return None

    def _start(self) -> None:
        if self._worker is not None:
            return
        files = [r.source for r in self._rows.values()
                 if r.item.text(1) in ("queued", "failed")]
        if not files:
            self.status.setText("Nothing to do: add files first.")
            return
        out = self._output_root()
        out.mkdir(parents=True, exist_ok=True)
        # Output override without touching saved config.
        cfg = Settings(
            incoming=self._cfg.incoming, edit=out, failed=self._cfg.failed,
            workers=self._cfg.workers, settle_seconds=self._cfg.settle_seconds,
            use_nvdec=self._cfg.use_nvdec, ffmpeg_path=self._cfg.ffmpeg_path,
            ffprobe_path=self._cfg.ffprobe_path,
            ready_suffix=self._cfg.ready_suffix,
            notifications=self._cfg.notifications,
        )
        self._total = len(files)
        self._finished = 0
        self.progress.setVisible(True)
        self.progress.setRange(0, self._total)
        self.progress.setValue(0)
        for r in self._rows.values():
            if r.item.text(1) in ("queued", "failed"):
                r.item.setText(1, "working")
        self._worker = JobWorker(files, cfg, self._base_dir(files), self)
        self._worker.file_done.connect(self._on_file_done)
        self._worker.all_done.connect(self._on_all_done)
        self._worker.start()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.status.setText(f"Working on {self._total} file(s)...")

    def _on_file_done(self, outcome: object) -> None:
        assert isinstance(outcome, JobOutcome)
        self._finished += 1
        self.progress.setValue(self._finished)
        row = self._rows.get(str(outcome.source))
        if row is not None:
            row.item.setText(1, outcome.status)
            row.item.setText(2, outcome.message)
        self.status.setText(f"{self._finished}/{self._total} done.")
        if self._cfg.notifications and outcome.status == "failed":
            notify("Resolve Media",
                   f"[{outcome.status}] {outcome.source.name}: {outcome.message}",
                   urgency="critical")

    def _on_all_done(self) -> None:
        self._worker = None
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.progress.setVisible(False)
        counts: dict[str, int] = {}
        for r in self._rows.values():
            counts[r.item.text(1)] = counts.get(r.item.text(1), 0) + 1
        summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
        self.status.setText(f"Finished: {summary}.")
        if self._cfg.notifications:
            notify("Resolve Media", f"Finished: {summary}.")
        self._show_details()

    def _stop(self) -> None:
        if self._worker is not None:
            self._worker.stop()
            self.status.setText("Stopping after in-flight file(s)...")
            self.stop_btn.setEnabled(False)

    def _browse_output(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Output folder",
                                             self.output.text() or str(self._cfg.edit))
        if d:
            self.output.setText(d)

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self._cfg, self)
        if dlg.exec():
            self.output.setPlaceholderText(str(self._cfg.edit))
            self._show_details()


def main(argv: list[str] | None = None) -> int:
    _require_qt()
    import sys

    app = QApplication(sys.argv if argv is None else [sys.argv[0], *argv])
    app.setApplicationName("Resolve Media")
    app.setOrganizationName("Resolve Media")
    win = MainWindow(Settings.load())
    win.show()
    return app.exec()
