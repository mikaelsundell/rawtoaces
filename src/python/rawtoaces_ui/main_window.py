# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QKeySequence, QTextCursor
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QDockWidget, QFileDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QToolButton, QWidget,
)

from .image_panel import ImagePanel
from .jobs import ConversionOptions, RenderJob, RenderRequest, output_path
from .properties import PropertyPanel
from .render_queue import JobList
from .settings import SettingsStore, is_data_directory
from .workers import ConversionQueue


class MainWindow(QMainWindow):
    def __init__(self, rawtoaces, state_path=None):
        super().__init__()
        self.rawtoaces = rawtoaces
        self.store = SettingsStore(state_path)
        self.jobs = []
        self._next_job_id = 0
        self._single_job_id = None
        self._close_when_finished = False
        self._restoring = True
        self.setWindowTitle("rawtoaces · RAW to ACES")
        self.resize(1440, 920)
        self.setAcceptDrops(True)
        self.resources = Path(__file__).resolve().parent / "resources"
        self.setStyleSheet((self.resources / "application.qss").read_text(encoding="utf-8"))
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(400)
        self.save_timer.timeout.connect(self.save_state)
        self.queue = ConversionQueue(self)

        root = self._load_form("main_window.ui", self)
        self.setCentralWidget(root)
        self.data_button = root.findChild(QPushButton, "dataButton")
        self.data_button.clicked.connect(self._choose_data)
        host = root.findChild(QWidget, "propertiesHost")
        self.properties = PropertyPanel(rawtoaces, host)
        host.layout().addWidget(self.properties)
        self.properties.changed.connect(self.save_timer.start)
        self.properties.changed.connect(self._update_data_button)
        host = root.findChild(QWidget, "viewerHost")
        self.image_panel = ImagePanel(host)
        host.layout().addWidget(self.image_panel)
        self.image_panel.changed.connect(self.save_timer.start)
        self.image_panel.message.connect(self._log)
        # Single-file opens go through the main file entry and render scheduler.
        self.image_panel.open_button.hide()
        self.splitter = root.findChild(QSplitter, "mainSplitter")
        self.splitter.setSizes([1000, 420])
        self.file_entry = root.findChild(QLineEdit, "fileEntry")
        self.file_entry.returnPressed.connect(lambda: self.open_file(self.file_entry.text()))
        self.open_button = root.findChild(QPushButton, "openButton")
        self.open_button.clicked.connect(self._browse_single)
        self.progress = root.findChild(QProgressBar, "conversionProgress")
        self.status_label = root.findChild(QLabel, "statusLabel")
        self.stop_button = root.findChild(QPushButton, "stopButton")
        self.stop_button.clicked.connect(self._stop)
        self.convert_button = root.findChild(QPushButton, "convertButton")
        self.convert_button.clicked.connect(self.start_conversion)

        self.queue_dock = self._dock("Render Queue", "renderQueueDock", "render_queue.ui",
                                     Qt.DockWidgetArea.RightDockWidgetArea, (540, 620))
        queue_form = self.queue_dock.widget()
        self.files = JobList()
        queue_form.findChild(QWidget, "queueHost").layout().addWidget(self.files)
        self.files.files_dropped.connect(self.add_paths)
        self.files.itemSelectionChanged.connect(self._selection_changed)
        self.files.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.selection_info = queue_form.findChild(QLabel, "selectionInfo")
        self.selection_info.setTextFormat(Qt.TextFormat.PlainText)
        self.file_buttons = queue_form.findChild(QWidget, "fileButtons")
        for name, callback in [("addFilesButton", self._browse_files), ("addFolderButton", self._browse_folder),
                               ("removeButton", self._remove), ("clearButton", self._clear)]:
            queue_form.findChild(QPushButton, name).clicked.connect(callback)
        self.render_all_button = queue_form.findChild(QPushButton, "renderAllButton")
        self.render_all_button.clicked.connect(self.start_conversion)
        self.render_selected_button = queue_form.findChild(QPushButton, "renderSelectedButton")
        self.render_selected_button.clicked.connect(self.render_selected)
        self.status_menu = QMenu(self)
        self.mark_rendered_action = self.status_menu.addAction("Mark as rendered", lambda: self._mark(True))
        self.mark_pending_action = self.status_menu.addAction("Return to pending", lambda: self._mark(False))
        queue_form.findChild(QPushButton, "statusButton").setMenu(self.status_menu)
        self.files.customContextMenuRequested.connect(
            lambda point: self.status_menu.exec(self.files.viewport().mapToGlobal(point)))

        self.log_dock = self._dock("Log", "renderLogDock", "render_log.ui",
                                   Qt.DockWidgetArea.BottomDockWidgetArea, (700, 300))
        self.log = self.log_dock.widget().findChild(QPlainTextEdit, "conversionLog")
        root.findChild(QToolButton, "queueWindowButton").setDefaultAction(self.queue_dock.toggleViewAction())
        root.findChild(QToolButton, "logWindowButton").setDefaultAction(self.log_dock.toggleViewAction())
        menu = self.menuBar().addMenu("File")
        action = menu.addAction("Open…", self._browse_single)
        action.setShortcut(QKeySequence.StandardKey.Open)
        menu.addAction("Add files to queue…", self._browse_files)
        menu.addAction("Add folder to queue…", self._browse_folder)
        view = self.menuBar().addMenu("View")
        view.addAction(self.queue_dock.toggleViewAction())
        view.addAction(self.log_dock.toggleViewAction())
        self.queue.started.connect(self._started)
        self.queue.completed.connect(self._completed)
        self.queue.removed.connect(self._unscheduled)
        self.queue.output.connect(self._log)
        self.queue.finished.connect(self._finished)
        self.restore_state()
        self._restoring = False
        self._update_data_button()
        self._update_actions()

    @property
    def filenames(self):
        return [job.filename for job in self.jobs]

    def _load_form(self, name, parent):
        loader = QUiLoader()
        form = loader.load(str(self.resources / name), parent)
        if form is None:
            raise RuntimeError(loader.errorString())
        return form

    def _dock(self, title, name, form, area, size):
        dock = QDockWidget(title, self)
        dock.setObjectName(name)
        dock.setWidget(self._load_form(form, dock))
        self.addDockWidget(area, dock)
        dock.setFloating(True)
        dock.resize(*size)
        dock.hide()
        dock.topLevelChanged.connect(lambda *_: self.save_timer.start())
        dock.dockLocationChanged.connect(lambda *_: self.save_timer.start())
        dock.visibilityChanged.connect(lambda *_: self.save_timer.start())
        return dock

    def _job(self, job_id):
        return next((job for job in self.jobs if job.id == job_id), None)

    def _selected_jobs(self):
        ids = set(self.files.selected_ids())
        return [job for job in self.jobs if job.id in ids]

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and self._single_job_id is None:
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_paths([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()

    def _raw_filter(self):
        extensions = " ".join("*." + ext.lstrip(".") for ext in self.rawtoaces.ImageConverter().get_supported_formats())
        return "RAW images (" + extensions + ");;OpenEXR (*.exr);;All files (*)"

    def _browse_single(self):
        filename, _ = QFileDialog.getOpenFileName(self, "Open and render image", self.file_entry.text(), self._raw_filter())
        if filename:
            self.open_file(filename)

    def _browse_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add render jobs", "", self._raw_filter())
        self.add_paths(paths)

    def _browse_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Add RAW image folder")
        if path:
            self.add_paths([path])

    def _choose_data(self):
        paths = self.properties.options().parameters.get("database_directories", [])
        folder = QFileDialog.getExistingDirectory(self, "Choose spectral data folder", paths[0] if paths else "")
        if folder:
            if is_data_directory(Path(folder) / "data"):
                folder = str(Path(folder) / "data")
            self.properties._setters["database_directories"]([folder])

    def _update_data_button(self):
        paths = self.properties.options().parameters.get("database_directories", [])
        valid = bool(paths) and is_data_directory(paths[0])
        self.data_button.setText("Spectral data ✓ · change…" if valid else "Choose spectral data folder…")
        self.data_button.setToolTip(paths[0] if paths else "Choose the data directory from rawtoaces-data.")

    def add_paths(self, paths, reveal=True):
        if self._single_job_id is not None or self._close_when_finished:
            return []
        supported = {ext.lower().lstrip(".") for ext in self.rawtoaces.ImageConverter().get_supported_formats()}
        additions = []
        for item in paths:
            path = Path(item).expanduser()
            if path.is_dir():
                additions.extend(name for batch in self.rawtoaces.collect_image_files([str(path.resolve())]) for name in batch)
            elif path.is_file() and (path.suffix.lower() == ".exr" or path.suffix.lower().lstrip(".") in supported):
                additions.append(str(path.resolve()))
            else:
                self._log("Not a supported image: " + str(path) + "\n")
        added = []
        for filename in additions:
            filename = str(Path(filename).resolve())
            job = next((entry for entry in self.jobs if entry.filename == filename), None)
            if job is None:
                is_output = Path(filename).suffix.lower() == ".exr"
                job = RenderJob(self._next_job_id, filename, status="Rendered" if is_output else "Pending",
                                output=filename if is_output else "", kind="output" if is_output else "raw")
                self._next_job_id += 1
                self.jobs.append(job)
                self.files.add_job(job)
            added.append(job)
        if added and not self.files.selectedItems():
            self.files.select_job(added[0].id)
        if added and reveal and not self._restoring:
            self.queue_dock.show()
            self.queue_dock.raise_()
        self._update_actions()
        self.save_timer.start()
        return added

    def open_file(self, filename):
        if self._single_job_id is not None or self._close_when_finished or not str(filename).strip():
            return
        added = self.add_paths([filename], reveal=False)
        if not added:
            self.statusBar().showMessage("Choose a supported image file.", 5000)
            return
        job = added[0]
        self.file_entry.setText(job.filename)
        self.files.select_job(job.id)
        if job.status == "Rendered" and job.output and Path(job.output).is_file():
            self.image_panel.load(job.output, display_encoded=job.display_encoded)
            return
        if self.queue.active_id == job.id:
            self._single_job_id = job.id
            self._update_actions()
            return
        if self._schedule([job], priority=True):
            self._single_job_id = job.id
            self._update_actions()
            self.status_label.setText("Waiting for current render…" if self.queue.active_id is not None else "Opening image…")

    def _remove(self):
        ids = {job.id for job in self._selected_jobs() if job.id != self.queue.active_id}
        self.queue.remove_pending(ids)
        self.jobs = [job for job in self.jobs if job.id not in ids]
        for row in range(self.files.count() - 1, -1, -1):
            if self.files.item(row).data(Qt.ItemDataRole.UserRole) in ids:
                self.files.takeItem(row)
        self._update_actions()
        self.save_state()

    def _clear(self):
        self.files.selectAll()
        self._remove()

    def _mark(self, rendered):
        for job in self._selected_jobs():
            if job.kind != "raw" or job.id == self.queue.active_id:
                continue
            self.queue.remove_pending([job.id])
            job.status = "Rendered" if rendered else "Pending"
            job.marked = rendered
            job.error = ""
            if rendered and not job.output:
                options = ConversionOptions(job.parameters or self.properties.options().to_dict())
                candidate = output_path(job.filename, options.output_dir, options.output_format)
                if candidate.is_file():
                    job.output = str(candidate)
                    job.display_encoded = options.parameters.get("output_pixels") == "display"
            self.files.refresh(job)
        self._update_actions()
        self.save_state()

    def _selection_changed(self):
        jobs = self._selected_jobs()
        if jobs:
            job = jobs[0]
            self.file_entry.setText(job.filename)
            self.selection_info.setText(job.error or (job.output if job.output else job.filename))
            if job.status == "Rendered" and job.output and Path(job.output).is_file():
                self.image_panel.load(job.output, display_encoded=job.display_encoded)
        self._update_actions()

    def _options(self):
        options = self.properties.options()
        options.parameters["display_settings"] = self.image_panel.state()
        paths = options.parameters.get("database_directories", [])
        if not paths or not is_data_directory(paths[0]):
            raise ValueError("Choose the spectral data directory inside rawtoaces-data.")
        if options.parameters["WB_method"] == "Illuminant" and not options.parameters["illuminant"]:
            raise ValueError("Specify an illuminant, for example D55 or 3200K.")
        return options

    def _schedule(self, jobs, priority=False):
        jobs = [job for job in jobs if job.kind == "raw" and job.id != self.queue.active_id]
        if not jobs:
            return False
        try:
            requests = []
            for job in jobs:
                options = ConversionOptions(job.parameters) if self.queue.is_scheduled(job.id) else self._options()
                requests.append(RenderRequest(job.id, job.filename, options))
            self.queue.enqueue(requests, priority=priority)
        except (ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Cannot render jobs", str(error))
            return False
        for job, request in zip(jobs, requests):
            job.parameters = deepcopy(request.options.parameters)
            job.status, job.error, job.marked = "Waiting", "", False
            self.files.refresh(job)
        self._update_actions()
        self.save_state()
        return True

    def start_conversion(self):
        self._schedule([job for job in self.jobs if job.status in ("Pending", "Failed")])

    def render_selected(self):
        self._schedule([job for job in self._selected_jobs() if job.status in ("Pending", "Failed")])

    def _started(self, job_id, filename):
        job = self._job(job_id)
        if job:
            job.status = "Rendering"
            self.files.refresh(job)
        self.status_label.setText("Rendering " + Path(filename).name)
        self._log("\nRendering: " + filename + "\n")
        self._update_actions()

    def _completed(self, job_id, success):
        job = self._job(job_id)
        if job is None:
            return
        job.status = "Rendered" if success else "Failed"
        job.error = "" if success else self.queue.last_error
        single = self._single_job_id == job_id
        if success:
            options = ConversionOptions(job.parameters)
            job.output = str(output_path(job.filename, options.output_dir, options.output_format))
            job.display_encoded = options.parameters.get("output_pixels") == "display"
            if single or job_id in self.files.selected_ids() or not self.image_panel.filename:
                self.image_panel.load(job.output, display_encoded=job.display_encoded)
        self.files.refresh(job)
        if single:
            self._single_job_id = None
        self._update_actions()
        self.save_state()

    def _unscheduled(self, job_ids):
        for job_id in job_ids:
            job = self._job(job_id)
            if job:
                job.status = "Pending"
                self.files.refresh(job)
        if self._single_job_id in job_ids:
            self._single_job_id = None
        self._update_actions()

    def _stop(self):
        self.queue.cancel()
        self._single_job_id = None
        self._update_actions()
        self.statusBar().showMessage("Finishing the active image; waiting jobs remain pending.")

    def _finished(self, cancelled):
        self._single_job_id = None
        rendered = sum(job.status == "Rendered" for job in self.jobs)
        failed = sum(job.status == "Failed" for job in self.jobs)
        self.status_label.setText(("Stopped" if cancelled else "Finished") + f" · {rendered} rendered · {failed} failed")
        self.statusBar().clearMessage()
        self._update_actions()
        self.save_state()
        if self._close_when_finished:
            self.close()

    def _update_actions(self):
        single = self._single_job_id is not None or self._close_when_finished
        ready = any(job.kind == "raw" and job.status in ("Pending", "Failed") for job in self.jobs)
        self.properties.setEnabled(not single)
        self.data_button.setEnabled(not single)
        self.image_panel.setEnabled(not single)
        self.file_entry.setEnabled(not single)
        self.open_button.setEnabled(not single)
        self.queue_dock.widget().setEnabled(not single)
        self.convert_button.setEnabled(ready and not single)
        self.render_all_button.setEnabled(ready and not single)
        selected = self._selected_jobs()
        self.render_selected_button.setEnabled(not single and any(job.kind == "raw" and job.status in ("Pending", "Failed") for job in selected))
        editable = not single and any(job.kind == "raw" and job.id != self.queue.active_id for job in selected)
        self.mark_rendered_action.setEnabled(editable)
        self.mark_pending_action.setEnabled(editable)
        self.stop_button.setEnabled(self.queue.busy)
        self.progress.setRange(0, max(1, len(self.jobs)))
        self.progress.setValue(sum(job.status == "Rendered" for job in self.jobs))

    def _log(self, text):
        self.log.moveCursor(QTextCursor.MoveOperation.End)
        self.log.insertPlainText(text)
        self.log.ensureCursorVisible()

    def save_state(self):
        if self._restoring:
            return
        self.store.save({"parameters": self.properties.options().to_dict(),
                         "viewer": self.image_panel.state(), "jobs": [job.to_dict() for job in self.jobs],
                         "last_image": self.image_panel.loaded_filename, "file_entry": self.file_entry.text(),
                         "geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
                         "docks": bytes(self.saveState(1).toBase64()).decode("ascii"),
                         "splitter": self.splitter.sizes(),
                         "categories": {name: category.toggle.isChecked() for name, category in self.properties.categories.items()}})

    def restore_state(self):
        state = self.store.load()
        if isinstance(state.get("parameters", {}), dict):
            self.properties.restore(state.get("parameters", {}))
        self.image_panel.restore(state.get("viewer", {}))
        if isinstance(state.get("jobs"), list):
            for entry in state["jobs"]:
                try:
                    job = RenderJob(**entry)
                    if not isinstance(job.id, int) or not isinstance(job.filename, str) or self._job(job.id):
                        continue
                    if job.status not in ("Pending", "Rendered", "Failed"):
                        job.status = "Pending"
                    if job.status == "Rendered" and not job.marked and not Path(job.output).is_file():
                        job.status = "Pending" if job.kind == "raw" else "Failed"
                        job.error = "The rendered output is no longer available."
                    self.jobs.append(job)
                    self.files.add_job(job)
                except (TypeError, ValueError):
                    continue
        else:
            self.add_paths([path for path in state.get("queue", []) if isinstance(path, str) and Path(path).is_file()], reveal=False)
            for job in self.jobs:
                output = state.get("outputs", {}).get(job.filename, {})
                if isinstance(output, str):
                    output = {"path": output}
                if output.get("path") and Path(output["path"]).is_file():
                    job.status, job.output = "Rendered", output["path"]
                    job.display_encoded = bool(output.get("display", False))
                    self.files.refresh(job)
        self._next_job_id = max((job.id for job in self.jobs), default=-1) + 1
        if self.jobs:
            self.files.select_job(self.jobs[0].id)
        if isinstance(state.get("geometry"), str):
            self.restoreGeometry(QByteArray.fromBase64(state["geometry"].encode("ascii")))
        if isinstance(state.get("docks"), str):
            self.restoreState(QByteArray.fromBase64(state["docks"].encode("ascii")), 1)
        values = state.get("splitter")
        if isinstance(values, list) and len(values) == 2 and all(isinstance(value, int) and value >= 0 for value in values):
            self.splitter.setSizes(values)
        for name, expanded in state.get("categories", {}).items():
            if name in self.properties.categories:
                self.properties.categories[name].toggle.setChecked(bool(expanded))
        self.file_entry.setText(state.get("file_entry", self.file_entry.text()))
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
        self.image_panel.shutdown()
        self.save_timer.stop()
        self.save_state()
        event.accept()
