# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

from copy import deepcopy
from pathlib import Path
import tempfile

from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QKeySequence, QTextCursor
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QFileDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QTabWidget, QWidget,
)

from .image_panel import ImagePanel
from .jobs import BatchJob, ConversionOptions, RenderJob, RenderRequest, output_path, validate_queue
from .properties import PropertyPanel
from .render_queue import BatchList
from .settings import SettingsStore, is_data_directory
from .source_list import SourceList
from .workers import ConversionQueue


class MainWindow(QMainWindow):
    def __init__(self, rawtoaces, state_path=None):
        super().__init__()
        self.rawtoaces = rawtoaces
        self.store = SettingsStore(state_path)
        self.batches = []
        self._next_batch_id = 0
        self._next_file_id = 0
        self._preview_jobs = {}
        self._preview_directories = []
        self._close_when_finished = False
        self._restoring = True
        self.setWindowTitle("rawtoaces · RAW to ACES")
        self.resize(1280, 880)
        self.setAcceptDrops(True)
        self.resources = Path(__file__).resolve().parent / "resources"
        self.setStyleSheet((self.resources / "application.qss").read_text(encoding="utf-8"))
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(400)
        self.save_timer.timeout.connect(self.save_state)
        self.preview_cleanup_timer = QTimer(self)
        self.preview_cleanup_timer.setSingleShot(True)
        self.preview_cleanup_timer.setInterval(250)
        self.preview_cleanup_timer.timeout.connect(self._release_previews)
        self.queue = ConversionQueue(self)
        root = self._load_form("main_window.ui", self)
        self.setCentralWidget(root)
        self.tabs = root.findChild(QTabWidget, "workflowTabs")
        self.tabs.currentChanged.connect(lambda *_: self.save_timer.start())
        self.batch_name = root.findChild(QLineEdit, "batchName")
        self.batch_name.textChanged.connect(lambda *_: self.save_timer.start())
        self.source_count = root.findChild(QLabel, "sourceCount")
        self.sources = SourceList()
        root.findChild(QWidget, "sourceHost").layout().addWidget(self.sources)
        self.sources.paths_dropped.connect(self.add_paths)
        self.sources.itemSelectionChanged.connect(self._update_actions)
        self.sources.itemDoubleClicked.connect(lambda *_: self.preview_selected())
        self.properties = PropertyPanel(rawtoaces)
        root.findChild(QWidget, "propertiesHost").layout().addWidget(self.properties)
        self.properties.changed.connect(self.save_timer.start)
        self.image_panel = ImagePanel()
        root.findChild(QWidget, "viewerHost").layout().addWidget(self.image_panel)
        self.image_panel.open_button.hide()
        self.image_panel.changed.connect(self.save_timer.start)
        self.image_panel.changed.connect(self._release_previews)
        self.image_panel.message.connect(self._log)
        self.preview_note = root.findChild(QLabel, "previewNote")
        self.preview_note.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_note.setWordWrap(True)
        queue_form = self._load_form("render_queue.ui", self)
        root.findChild(QWidget, "queueHost").layout().addWidget(queue_form)
        self.files = BatchList()
        queue_form.findChild(QWidget, "batchTreeHost").layout().addWidget(self.files)
        self.files.itemSelectionChanged.connect(self._selection_changed)
        self.selection_info = queue_form.findChild(QLabel, "selectionInfo")
        self.selection_info.setTextFormat(Qt.TextFormat.PlainText)
        self.selection_info.setWordWrap(True)
        log_form = self._load_form("render_log.ui", self)
        self.log = log_form.findChild(QPlainTextEdit, "conversionLog")
        root.findChild(QWidget, "logHost").layout().addWidget(log_form)
        self.progress = root.findChild(QProgressBar, "conversionProgress")
        self.status_label = root.findChild(QLabel, "statusLabel")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.open_button = root.findChild(QPushButton, "openButton")
        self.add_queue_button = root.findChild(QPushButton, "addQueueButton")
        self.convert_button = root.findChild(QPushButton, "startButton")
        self.preview_button = root.findChild(QPushButton, "previewButton")
        self.stop_button = root.findChild(QPushButton, "stopButton")
        self.render_all_button = queue_form.findChild(QPushButton, "renderAllButton")
        self.render_selected_button = queue_form.findChild(QPushButton, "renderSelectedButton")
        for name, callback in [("openButton", self._browse_files), ("addFolderButton", self._browse_folder),
                               ("addQueueButton", self.add_to_queue), ("startButton", self.start_conversion),
                               ("previewButton", self.preview_selected), ("stopButton", self._stop),
                               ("queueButton", lambda: self.tabs.setCurrentIndex(3)),
                               ("activityButton", lambda: self.tabs.setCurrentIndex(4)),
                               ("removeSourceButton", self.remove_sources), ("clearSourceButton", self.clear_sources)]:
            root.findChild(QPushButton, name).clicked.connect(callback)
        for name, callback in [("loadBatchButton", self.load_selected_batch), ("removeButton", self.remove_batches),
                               ("clearButton", self.clear_finished), ("renderAllButton", self.start_conversion),
                               ("renderSelectedButton", self.render_selected)]:
            queue_form.findChild(QPushButton, name).clicked.connect(callback)
        self.status_menu = QMenu(self)
        self.mark_rendered_action = self.status_menu.addAction("Mark batch as rendered", lambda: self._mark(True))
        self.mark_pending_action = self.status_menu.addAction("Return batch to pending", lambda: self._mark(False))
        queue_form.findChild(QPushButton, "statusButton").setMenu(self.status_menu)
        menu = self.menuBar().addMenu("File")
        action = menu.addAction("Open source files…", self._browse_files)
        action.setShortcut(QKeySequence.StandardKey.Open)
        menu.addAction("Add source folder…", self._browse_folder)
        menu.addAction("Add batch to queue", self.add_to_queue)
        view = self.menuBar().addMenu("View")
        for index, title in enumerate(("Batch", "Settings", "Preview", "Queue", "Activity")):
            view.addAction(title, lambda checked=False, page=index: self.tabs.setCurrentIndex(page))
        self.queue.started.connect(self._started)
        self.queue.completed.connect(self._completed)
        self.queue.removed.connect(self._unscheduled)
        self.queue.output.connect(self._log)
        self.queue.finished.connect(self._finished)
        self.restore_state()
        self._restoring = False
        self._update_actions()

    @property
    def jobs(self):
        return [entry for batch in self.batches for entry in batch.files]

    @property
    def filenames(self):
        return self.sources.filenames

    def _load_form(self, name, parent):
        loader = QUiLoader()
        form = loader.load(str(self.resources / name), parent)
        if form is None:
            raise RuntimeError(loader.errorString())
        return form

    def _job(self, file_id):
        return next((entry for entry in self.jobs if entry.id == file_id), None)

    def _batch_for_file(self, file_id):
        return next((batch for batch in self.batches if any(entry.id == file_id for entry in batch.files)), None)

    def _selected_batches(self):
        ids = self.files.selected_batch_ids()
        return [batch for batch in self.batches if batch.id in ids]

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self._close_when_finished:
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_paths([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()

    def _raw_filter(self):
        extensions = " ".join("*." + ext.lstrip(".") for ext in self.rawtoaces.ImageConverter().get_supported_formats())
        return "RAW images (" + extensions + ");;OpenEXR (*.exr);;All files (*)"

    def _browse_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add source files to batch", "", self._raw_filter())
        self.add_paths(paths)

    def _browse_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Add RAW image folder to batch")
        if path:
            self.add_paths([path])

    def open_file(self, filename):
        self.add_paths([filename])

    def add_paths(self, paths):
        if self._close_when_finished:
            return
        supported = {ext.lower().lstrip(".") for ext in self.rawtoaces.ImageConverter().get_supported_formats()}
        additions = []
        for item in paths:
            path = Path(item).expanduser()
            if path.is_dir():
                additions.extend(name for batch in self.rawtoaces.collect_image_files([str(path.resolve())]) for name in batch)
            elif path.is_file() and path.suffix.lower() == ".exr":
                self.image_panel.load(str(path.resolve()))
                self.preview_note.setText("Inspecting an existing converted image. Draft batch settings have not been applied.")
                self.tabs.setCurrentIndex(2)
            elif path.is_file() and path.suffix.lower().lstrip(".") in supported:
                additions.append(str(path.resolve()))
            else:
                self._log("Not a supported source image: " + str(path) + "\n")
        for filename in additions:
            self.sources.add_file(str(Path(filename).resolve()))
        if additions:
            self.tabs.setCurrentIndex(0)
            if not self.sources.selectedItems():
                self.sources.setCurrentRow(0)
        self._update_actions()
        self.save_timer.start()

    def remove_sources(self):
        for item in self.sources.selectedItems():
            self.sources.takeItem(self.sources.row(item))
        self._update_actions()
        self.save_timer.start()

    def clear_sources(self):
        self.sources.pool.clear()
        self.sources.clear()
        self._update_actions()
        self.save_timer.start()

    def _options(self):
        options = self.properties.options()
        options.parameters["display_settings"] = self.image_panel.state()
        paths = options.parameters.get("database_directories", [])
        if not paths or not is_data_directory(paths[0]):
            raise ValueError("Choose the spectral data directory in Settings → Database & diagnostics.")
        if options.parameters["WB_method"] == "Illuminant" and not options.parameters["illuminant"]:
            raise ValueError("Specify an illuminant, for example D55 or 3200K.")
        return options

    def add_to_queue(self):
        if not self.filenames or self._close_when_finished:
            return None
        try:
            options = self._options()
            validate_queue(self.filenames, options)
            destinations = {str(output_path(filename, options.output_dir, options.output_format)).casefold()
                            for filename in self.filenames}
            for queued in self.batches:
                previous = ConversionOptions(queued.parameters)
                for entry in queued.files:
                    if entry.status != "Rendered" and str(output_path(entry.filename, previous.output_dir, previous.output_format)).casefold() in destinations:
                        raise ValueError("Another queued batch would write the same output. Choose another output folder or remove that batch.")
        except (ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Cannot add batch", str(error))
            return None
        batch = BatchJob(self._next_batch_id, self.batch_name.text().strip() or f"Batch {self._next_batch_id + 1}",
                         parameters=deepcopy(options.parameters))
        self._next_batch_id += 1
        for filename in self.filenames:
            batch.files.append(RenderJob(self._next_file_id, filename))
            self._next_file_id += 1
        self.batches.append(batch)
        self.files.add_batch(batch)
        self.files.select_batch(batch.id)
        self.clear_sources()
        self.batch_name.clear()
        self.status_label.setText(f"Added {batch.name} · {len(batch.files)} files")
        self.save_state()
        return batch

    def load_selected_batch(self):
        selected = self._selected_batches()
        if not selected:
            return
        if self.filenames and QMessageBox.question(self, "Replace draft batch?", "Replace the current draft file list with this batch?") != QMessageBox.StandardButton.Yes:
            return
        batch = selected[0]
        self.clear_sources()
        self.properties.restore(deepcopy(batch.parameters))
        self.image_panel.restore(deepcopy(batch.parameters.get("display_settings", {})))
        self.batch_name.setText(batch.name + " copy")
        self.add_paths([entry.filename for entry in batch.files])
        self.tabs.setCurrentIndex(0)

    def _schedule_batches(self, batches):
        if self._close_when_finished:
            return False
        requests = []
        for batch in batches:
            requests.extend(RenderRequest(entry.id, entry.filename, ConversionOptions(batch.parameters), batch.id)
                            for entry in batch.files if entry.kind == "raw" and entry.status in ("Pending", "Failed")
                            and not self.queue.is_scheduled(entry.id))
        if not requests:
            return False
        try:
            self.queue.enqueue(requests)
        except (ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Cannot start queue", str(error))
            return False
        for request in requests:
            entry = self._job(request.job_id)
            entry.status, entry.error, entry.marked = "Waiting", "", False
        self._refresh()
        self.tabs.setCurrentIndex(3)
        self.save_state()
        return True

    def start_conversion(self):
        return self._schedule_batches(self.batches)

    def render_selected(self):
        return self._schedule_batches(self._selected_batches())

    def preview_selected(self):
        selected = self.sources.selectedItems()
        if not selected or self._preview_jobs or self._close_when_finished:
            return
        filename = selected[0].data(Qt.ItemDataRole.UserRole)
        try:
            options = self._options()
            directory = tempfile.TemporaryDirectory(prefix="rawtoaces-preview-")
            options.parameters.update(output_dir=directory.name, create_dirs=True, overwrite=True,
                                      output_format="exr", output_type="auto", output_pixels="scene-linear", compression="")
            file_id = self._next_file_id
            self._next_file_id += 1
            self._preview_jobs[file_id] = (filename, options)
            self._preview_directories.append(directory)
            self.queue.enqueue([RenderRequest(file_id, filename, options)], priority=True)
        except (ValueError, RuntimeError) as error:
            self._preview_jobs.pop(locals().get("file_id"), None)
            self._release_previews()
            QMessageBox.warning(self, "Cannot preview source", str(error))
            return
        self.preview_note.setText("Preparing preview of " + Path(filename).name + ". These conversion settings apply to the whole draft batch.")
        self.tabs.setCurrentIndex(2)
        self._update_actions()

    def _release_previews(self):
        if self.image_panel.pool.activeThreadCount() or self.image_panel.export_pool.activeThreadCount():
            self.preview_cleanup_timer.start()
            return
        keep = [self.image_panel.filename, self.image_panel.loaded_filename]
        keep.extend(str(output_path(filename, options.output_dir)) for filename, options in self._preview_jobs.values())
        for directory in list(self._preview_directories):
            if not any(path and Path(path).resolve().is_relative_to(Path(directory.name).resolve()) for path in keep):
                directory.cleanup()
                self._preview_directories.remove(directory)

    def remove_batches(self):
        for batch in self._selected_batches():
            if any(entry.id == self.queue.active_id for entry in batch.files):
                continue
            self.queue.remove_pending([entry.id for entry in batch.files])
            self.batches.remove(batch)
            self.files.remove_batch(batch)
        self._refresh()
        self.save_state()

    def clear_finished(self):
        for batch in list(self.batches):
            if batch.status in ("Rendered", "Failed"):
                self.batches.remove(batch)
                self.files.remove_batch(batch)
        self._refresh()
        self.save_state()

    def _mark(self, rendered):
        for batch in self._selected_batches():
            if any(entry.id == self.queue.active_id for entry in batch.files):
                continue
            self.queue.remove_pending([entry.id for entry in batch.files])
            for entry in batch.files:
                entry.status, entry.marked, entry.error = ("Rendered" if rendered else "Pending"), rendered, ""
                candidate = output_path(entry.filename, batch.parameters.get("output_dir", ""), batch.parameters.get("output_format", "exr"))
                if rendered and candidate.is_file():
                    entry.output = str(candidate)
                    entry.display_encoded = batch.parameters.get("output_pixels") == "display"
        self._refresh()
        self.save_state()

    def _selection_changed(self):
        selected = self._selected_batches()
        if selected:
            batch = selected[0]
            params = batch.parameters
            self.selection_info.setText(f"{batch.name} · {len(batch.files)} files · {params.get('matrix_method', 'Auto')} matrix · "
                                        + str(params.get('output_format', 'exr')) + " · " + (params.get('output_dir') or "Beside each input"))
        entry = self._job(self.files.selected_file_id())
        if entry:
            self.selection_info.setText(entry.error or entry.output or entry.filename)
            if entry.status == "Rendered" and entry.output and Path(entry.output).is_file():
                self.image_panel.load(entry.output, display_encoded=entry.display_encoded)
                self.preview_note.setText("Queued output · " + Path(entry.filename).name + ". Draft settings do not change this rendered file.")
        self._update_actions()

    def _started(self, file_id, filename):
        entry = self._job(file_id)
        batch = self._batch_for_file(file_id)
        if entry:
            entry.status = "Rendering"
            position = batch.files.index(entry) + 1
            self.status_label.setText(f"{batch.name} · file {position}/{len(batch.files)} · {Path(filename).name}")
            self._log(f"\n{batch.name} · file {position}/{len(batch.files)}: {filename}\n")
        else:
            self.status_label.setText("Previewing " + Path(filename).name)
        self._refresh()

    def _completed(self, file_id, success):
        if file_id in self._preview_jobs:
            filename, options = self._preview_jobs.pop(file_id)
            if success:
                self.image_panel.load(str(output_path(filename, options.output_dir)))
                self.preview_note.setText("Preview · " + Path(filename).name + ". Rendered using the captured draft batch settings; viewer controls are for inspection.")
            else:
                self.preview_note.setText("Preview failed: " + self.queue.last_error)
        else:
            entry = self._job(file_id)
            batch = self._batch_for_file(file_id)
            if entry:
                entry.status = "Rendered" if success else "Failed"
                entry.error = "" if success else self.queue.last_error
                if success:
                    entry.output = str(output_path(entry.filename, batch.parameters.get("output_dir", ""), batch.parameters.get("output_format", "exr")))
                    entry.display_encoded = batch.parameters.get("output_pixels") == "display"
                    if self.files.selected_file_id() == file_id:
                        self.image_panel.load(entry.output, display_encoded=entry.display_encoded)
        self._release_previews()
        self._refresh()
        self.save_state()

    def _unscheduled(self, file_ids):
        for file_id in file_ids:
            entry = self._job(file_id)
            if entry:
                entry.status = "Pending"
            self._preview_jobs.pop(file_id, None)
        self._release_previews()
        self._refresh()

    def _stop(self):
        self.queue.cancel()
        self.status_label.setText("Finishing the current file; remaining files stay pending.")
        self._update_actions()

    def _finished(self, cancelled):
        done = sum(entry.status == "Rendered" for entry in self.jobs)
        failed = sum(entry.status == "Failed" for entry in self.jobs)
        self.status_label.setText(("Stopped" if cancelled else "Finished") + f" · {done} files rendered · {failed} failed")
        self._refresh()
        self.save_state()
        if self._close_when_finished:
            self.close()

    def _refresh(self):
        for batch in self.batches:
            self.files.refresh(batch)
        self._update_actions()

    def _update_actions(self):
        closing = self._close_when_finished
        self.sources.setEnabled(not closing)
        self.properties.setEnabled(not closing)
        self.open_button.setEnabled(not closing)
        self.add_queue_button.setEnabled(bool(self.filenames) and not closing)
        ready = any(entry.kind == "raw" and entry.status in ("Pending", "Failed") for entry in self.jobs)
        self.convert_button.setEnabled(ready and not closing)
        self.render_all_button.setEnabled(ready and not closing)
        self.render_selected_button.setEnabled(not closing and any(entry.kind == "raw" and entry.status in ("Pending", "Failed") for batch in self._selected_batches() for entry in batch.files))
        self.preview_button.setEnabled(bool(self.sources.selectedItems()) and not self._preview_jobs and not closing)
        self.stop_button.setEnabled(self.queue.busy)
        self.source_count.setText(f"Draft · {self.sources.count()} source files · shared batch settings")
        done = sum(entry.status in ("Rendered", "Failed") for entry in self.jobs)
        self.progress.setRange(0, max(1, len(self.jobs)))
        self.progress.setValue(done)
        editable = not closing and any(not any(entry.id == self.queue.active_id for entry in batch.files) for batch in self._selected_batches())
        self.mark_rendered_action.setEnabled(editable)
        self.mark_pending_action.setEnabled(editable)

    def _log(self, text):
        self.log.moveCursor(QTextCursor.MoveOperation.End)
        self.log.insertPlainText(text)
        self.log.ensureCursorVisible()

    def save_state(self):
        if self._restoring:
            return
        last = self.image_panel.loaded_filename
        if any(last and Path(last).resolve().is_relative_to(Path(directory.name).resolve()) for directory in self._preview_directories):
            last = ""
        self.store.save({"version": 2, "parameters": self.properties.options().to_dict(),
                         "viewer": self.image_panel.state(), "batches": [batch.to_dict() for batch in self.batches],
                         "draft": {"name": self.batch_name.text(), "files": self.filenames},
                         "last_image": last,
                         "geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
                         "tab": self.tabs.currentIndex(),
                         "categories": {name: category.toggle.isChecked() for name, category in self.properties.categories.items()}})

    def restore_state(self):
        state = self.store.load()
        if isinstance(state.get("parameters", {}), dict):
            self.properties.restore(state.get("parameters", {}))
        self.image_panel.restore(state.get("viewer", {}))
        records = state.get("batches", [])
        if "batches" not in state:
            # Earlier sessions stored one file per job. Preserve their captured
            # settings and output associations as single-file batches.
            records = [{"id": index, "name": Path(entry["filename"]).stem, "parameters": entry.get("parameters") or state.get("parameters", {}), "files": [entry]}
                       for index, entry in enumerate(state.get("jobs", [])) if isinstance(entry, dict) and isinstance(entry.get("filename"), str)]
        used = set()
        for record in records:
            try:
                batch = BatchJob.from_dict(record)
                ids = [entry.id for entry in batch.files]
                if not batch.files or used.intersection(ids) or len(set(ids)) != len(ids) or any(old.id == batch.id for old in self.batches):
                    continue
                used.update(ids)
                self.batches.append(batch)
                self.files.add_batch(batch)
            except (KeyError, TypeError, ValueError):
                continue
        self._next_batch_id = max((batch.id for batch in self.batches), default=-1) + 1
        self._next_file_id = max(used, default=-1) + 1
        draft = state.get("draft", {})
        if isinstance(draft, dict):
            self.batch_name.setText(draft.get("name", ""))
            self.add_paths([path for path in draft.get("files", []) if isinstance(path, str) and Path(path).is_file()])
        if isinstance(state.get("geometry"), str):
            self.restoreGeometry(QByteArray.fromBase64(state["geometry"].encode("ascii")))
        for name, expanded in state.get("categories", {}).items():
            if name in self.properties.categories:
                self.properties.categories[name].toggle.setChecked(bool(expanded))
        # Start with the source list even if the previous session ended in Queue.
        self.tabs.setCurrentIndex(0)
        last = state.get("last_image", "")
        if last and Path(last).is_file():
            self.image_panel.load(last, display_encoded=bool(state.get("viewer", {}).get("display_encoded", False)))

    def closeEvent(self, event):
        if self.queue.busy:
            self._close_when_finished = True
            self._stop()
            event.ignore()
            return
        self.queue.shutdown()
        self.preview_cleanup_timer.stop()
        self.sources.shutdown()
        self.image_panel.shutdown()
        self.save_timer.stop()
        self.save_state()
        for directory in self._preview_directories:
            directory.cleanup()
        event.accept()
