# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

"""Draft batch files with asynchronous source thumbnails."""

from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem, QStyle


class ThumbnailSignals(QObject):
    ready = Signal(str, object)


class ThumbnailTask(QRunnable):
    def __init__(self, filename, signals):
        super().__init__()
        self.filename, self.signals = filename, signals

    def run(self):
        try:
            import OpenImageIO as oiio
            reader = oiio.ImageInput.open(self.filename)
            if reader is None:
                oiio.geterror()
                return
            try:
                thumbnail = reader.get_thumbnail()
            finally:
                reader.close()
            if thumbnail.spec().width < 1 or thumbnail.spec().height < 1:
                return
            scale = min(1.0, 144 / max(thumbnail.spec().width, thumbnail.spec().height))
            if scale < 1:
                thumbnail = oiio.ImageBufAlgo.resize(thumbnail, roi=oiio.ROI(
                    0, max(1, round(thumbnail.spec().width * scale)),
                    0, max(1, round(thumbnail.spec().height * scale))))
            pixels = thumbnail.get_pixels(oiio.FLOAT)
            if pixels is None:
                return
            pixels = np.repeat(pixels[..., :1], 3, axis=2) if pixels.shape[2] < 3 else pixels[..., :3]
            values = np.ascontiguousarray(np.clip(np.nan_to_num(pixels), 0, 1) * 255, dtype=np.uint8)
            image = QImage(values.data, values.shape[1], values.shape[0], values.strides[0],
                           QImage.Format.Format_RGB888).copy()
            self.signals.ready.emit(self.filename, image)
        except Exception:
            # Missing or unsupported embedded previews keep their file icon.
            return


class SourceList(QListWidget):
    paths_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setMovement(QListWidget.Movement.Static)
        self.setIconSize(QSize(144, 100))
        self.setGridSize(QSize(190, 145))
        self.setSpacing(8)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.signals = ThumbnailSignals(self)
        self.signals.ready.connect(self._thumbnail)

    @property
    def filenames(self):
        return [self.item(index).data(Qt.ItemDataRole.UserRole) for index in range(self.count())]

    def add_file(self, filename):
        if filename in self.filenames:
            return
        item = QListWidgetItem(self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon), Path(filename).name)
        item.setData(Qt.ItemDataRole.UserRole, filename)
        item.setToolTip(filename + "\nSource thumbnail · conversion settings are applied only when rendering or previewing.")
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        item.setSizeHint(QSize(190, 145))
        self.addItem(item)
        self.pool.start(ThumbnailTask(filename, self.signals))

    def _thumbnail(self, filename, image):
        for index in range(self.count()):
            item = self.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == filename:
                item.setIcon(QIcon(QPixmap.fromImage(image)))
                return

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        self.paths_dropped.emit([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()

    def shutdown(self):
        self.pool.clear()
        self.pool.waitForDone()
