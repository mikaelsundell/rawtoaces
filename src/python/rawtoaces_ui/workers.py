# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

"""A serial renderer with stable job identities and non-preemptive priority."""

from copy import deepcopy
import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from .jobs import ConversionOptions, RenderRequest, validate_queue


class ConversionQueue(QObject):
    started = Signal(int, str)
    completed = Signal(int, bool)
    output = Signal(str)
    finished = Signal(bool)
    removed = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.busy = False
        self._process = None
        self._active = None
        self._pending = []
        self._cancelled = False
        self.last_error = ""
        self._log_tail = ""
        self._replies = bytearray()
        self._database_paths = None

    @property
    def active_id(self):
        return self._active.job_id if self._active else None

    @property
    def pending_ids(self):
        return [request.job_id for request in self._pending]

    def is_scheduled(self, job_id):
        return self.active_id == job_id or job_id in self.pending_ids

    def start(self, filenames, options):
        """Convenience batch API preserving index-based signals for callers."""
        if self.busy:
            raise RuntimeError("A conversion is already running.")
        self.enqueue([RenderRequest(index, name, options) for index, name in enumerate(filenames)])

    def enqueue(self, requests, priority=False):
        """Validate before mutation; an active process is never interrupted."""
        if not requests:
            raise ValueError("Add at least one RAW image to the queue.")
        reserved = {}
        for request in ([self._active] if self._active else []) + self._pending:
            reserved[str(request.destination).casefold()] = request.job_id
        existing = {request.job_id: request for request in self._pending}
        additions = []
        requested_ids = set()
        for request in requests:
            if request.job_id in requested_ids or request.job_id == self.active_id:
                continue
            requested_ids.add(request.job_id)
            if request.job_id in existing:
                additions.append(existing[request.job_id])
                continue
            validate_queue([request.filename], request.options)
            key = str(request.destination).casefold()
            if key in reserved and reserved[key] != request.job_id:
                raise ValueError("Multiple jobs would write the same output: " + str(request.destination))
            reserved[key] = request.job_id
            additions.append(RenderRequest(request.job_id, request.filename,
                             ConversionOptions(deepcopy(request.options.parameters)), request.batch_id))
        if priority:
            self._pending = additions + [request for request in self._pending
                                         if request.job_id not in requested_ids]
        else:
            self._pending.extend(request for request in additions if request.job_id not in existing)
        self._cancelled = False
        if self._pending or self._active:
            self.busy = True
            QTimer.singleShot(0, self._next)

    def remove_pending(self, job_ids):
        ids = set(job_ids)
        removed = [request.job_id for request in self._pending if request.job_id in ids]
        self._pending = [request for request in self._pending if request.job_id not in ids]
        if removed:
            self.removed.emit(removed)

    def cancel(self):
        """Finish the active file and return waiting jobs to the editable list."""
        self._cancelled = True
        self.remove_pending(self.pending_ids)
        QTimer.singleShot(0, self._next)

    def _next(self):
        if self._active is not None:
            return
        if not self._pending:
            if self.busy:
                self.busy = False
                self.finished.emit(self._cancelled)
            return
        self._active = request = self._pending.pop(0)
        self.last_error = ""
        self._log_tail = ""
        # Native transform cache keys omit database paths. A path change must
        # discard the old process's cached results before accepting another job.
        paths = tuple(str(Path(path).expanduser().resolve())
                      for path in request.options.parameters.get("database_directories", []))
        if self._process is not None and paths != self._database_paths:
            self._close_worker()
        self._database_paths = paths
        if self._process is None:
            self._start_worker()
        self.started.emit(request.job_id, request.filename)
        self._process.write((json.dumps({"job_id": request.job_id,
                                        "batch_id": request.batch_id,
                                        "filename": request.filename,
                                        "options": request.options.to_dict()}) + "\n").encode("utf-8"))

    @property
    def worker_pid(self):
        return int(self._process.processId()) if self._process else 0

    def _start_worker(self):
        import rawtoaces

        process = QProcess(self)
        self._process = process
        self._replies.clear()
        environment = QProcessEnvironment.systemEnvironment()
        paths = [str(Path(__file__).resolve().parent.parent),
                 str(Path(rawtoaces.__file__).resolve().parent)]
        if environment.contains("PYTHONPATH"):
            paths.append(environment.value("PYTHONPATH"))
        environment.insert("PYTHONPATH", os.pathsep.join(paths))
        process.setProcessEnvironment(environment)
        process.readyReadStandardOutput.connect(lambda: self._read_replies(process))
        process.readyReadStandardError.connect(lambda: self._read_log(process))
        process.finished.connect(lambda code, status: self._exited(process))
        process.errorOccurred.connect(lambda error: self._error(process, error))
        process.start(sys.executable, ["-u", "-m", "rawtoaces_ui.worker"])

    def _read_log(self, process):
        text = bytes(process.readAllStandardError()).decode("utf-8", errors="replace")
        if text:
            self._log_tail = (self._log_tail + text)[-8192:]
            self.output.emit(text)

    def _read_replies(self, process):
        if self._process is not process:
            return
        self._replies.extend(bytes(process.readAllStandardOutput()))
        while b"\n" in self._replies:
            line, _, remaining = self._replies.partition(b"\n")
            self._replies = bytearray(remaining)
            try:
                result = json.loads(line)
                if (self._active is None or result["job_id"] != self._active.job_id
                        or not isinstance(result["success"], bool)):
                    raise ValueError("Unexpected job result")
                error = result.get("error", "")
                if not isinstance(error, str):
                    raise ValueError("Invalid job error")
            except (ValueError, TypeError, KeyError):
                self.last_error = "Invalid response from the render worker."
                process.kill()
                return
            self._read_log(process)
            self.last_error = error
            if error:
                self.output.emit("Conversion failed: " + error + "\n")
            self._complete(result["success"])

    def _error(self, process, error):
        if self._process is process and error == QProcess.ProcessError.FailedToStart:
            self.last_error = process.errorString()
            self.output.emit(self.last_error + "\n")
            self._exited(process)

    def _exited(self, process):
        if self._process is not process:
            return
        self._read_replies(process)
        self._read_log(process)
        self._process = None
        self._dispose_process(process)
        if self._active is not None:
            if not self.last_error:
                self.last_error = (self._log_tail.strip().splitlines()[-1] if self._log_tail.strip()
                                   else "The render worker exited before completing the image.")
            self._complete(False)

    def _complete(self, success):
        job_id = self._active.job_id
        self._active = None
        self.completed.emit(job_id, success)
        QTimer.singleShot(0, self._next)

    def _close_worker(self):
        process, self._process = self._process, None
        if process is not None:
            process.closeWriteChannel()
            if not process.waitForFinished(3000):
                process.kill()
                process.waitForFinished(1000)
            self._read_log(process)
            self._dispose_process(process)
        self._replies.clear()

    @staticmethod
    def _dispose_process(process):
        # Release Python callbacks capturing the process before Qt deletes its
        # native object; otherwise cyclic collection can race deferred deletion.
        for signal in (process.readyReadStandardOutput, process.readyReadStandardError,
                       process.finished, process.errorOccurred):
            signal.disconnect()
        process.deleteLater()

    def shutdown(self):
        """Close an idle service; callers must finish active rendering first."""
        if self.busy:
            raise RuntimeError("Finish or cancel the render queue before shutting down.")
        self._close_worker()
