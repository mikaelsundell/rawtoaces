# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

"""Queued batches and the status of each source file."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTreeWidget, QTreeWidgetItem


class BatchList(QTreeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(4)
        self.setHeaderLabels(["Batch / file", "Status", "Progress", "Output"])
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAlternatingRowColors(True)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.header().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._batches = {}
        self._files = {}

    def add_batch(self, batch):
        item = QTreeWidgetItem(self)
        item.setData(0, Qt.ItemDataRole.UserRole, batch.id)
        self._batches[batch.id] = item
        for entry in batch.files:
            child = QTreeWidgetItem(item)
            child.setData(0, Qt.ItemDataRole.UserRole, batch.id)
            child.setData(0, Qt.ItemDataRole.UserRole + 1, entry.id)
            child.setText(0, Path(entry.filename).name)
            child.setToolTip(0, entry.filename)
            self._files[entry.id] = child
        self.refresh(batch)

    def refresh(self, batch):
        item = self._batches[batch.id]
        item.setText(0, batch.name)
        item.setText(1, batch.status)
        item.setText(2, f"{batch.completed} / {len(batch.files)} files")
        item.setText(3, batch.parameters.get("output_dir") or "Beside each input")
        for entry in batch.files:
            child = self._files[entry.id]
            child.setText(1, entry.status + (" · marked" if entry.marked else ""))
            child.setText(3, entry.output)
            child.setToolTip(1, entry.error)
            child.setToolTip(3, entry.output)
        item.setToolTip(0, f"{batch.name}\nSettings captured when added to the queue")

    def selected_batch_ids(self):
        return {item.data(0, Qt.ItemDataRole.UserRole) for item in self.selectedItems()}

    def selected_file_id(self):
        item = self.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole + 1) if item else None

    def remove_batch(self, batch):
        item = self._batches.pop(batch.id)
        self.takeTopLevelItem(self.indexOfTopLevelItem(item))
        for entry in batch.files:
            self._files.pop(entry.id, None)

    def select_batch(self, batch_id):
        self.clearSelection()
        self.setCurrentItem(self._batches[batch_id])
