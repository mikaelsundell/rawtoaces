# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

"""Dockable render-job cards with stable identities and explicit statuses."""

from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QSizePolicy, QVBoxLayout,
)


class JobCard(QFrame):
    def __init__(self, job):
        super().__init__()
        self.setObjectName("jobCard")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        header = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("jobTitle")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status = QLabel()
        header.addWidget(self.title, 1)
        header.addWidget(self.status)
        layout.addLayout(header)
        self.path = QLabel()
        self.path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.error = QLabel()
        self.error.setWordWrap(True)
        for label in (self.title, self.status, self.path, self.error):
            label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.path)
        layout.addWidget(self.error)
        self.refresh(job)

    def refresh(self, job):
        self.title.setText(f"Job {job.id + 1} · {Path(job.filename).name}")
        self.title.setToolTip(job.filename)
        self.status.setText(job.status + (" · marked" if job.marked else ""))
        colour = {"Rendered": "#91bea1", "Failed": "#e6a3a3", "Rendering": "#9dbce2"}.get(job.status, "#dcdfe3")
        self.status.setStyleSheet("color: " + colour + ";")
        path = job.output or job.filename
        self.path.setText(path)
        self.path.setToolTip(path)
        self.error.setText(job.error)
        self.error.setVisible(bool(job.error))


class JobList(QListWidget):
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setSpacing(5)
        self.setMinimumWidth(360)

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()

    def add_job(self, job):
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, job.id)
        self.addItem(item)
        card = JobCard(job)
        self.setItemWidget(item, card)
        item.setSizeHint(card.sizeHint())

    def refresh(self, job):
        for row in range(self.count()):
            item = self.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == job.id:
                card = self.itemWidget(item)
                card.refresh(job)
                item.setSizeHint(card.sizeHint())
                return

    def select_job(self, job_id):
        for row in range(self.count()):
            item = self.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == job_id:
                self.setCurrentItem(item, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                self.scrollToItem(item)
                return

    def selected_ids(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.selectedItems()]
