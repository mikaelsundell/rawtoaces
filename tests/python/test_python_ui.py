# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

"""UI behaviour and real worker/rendering checks; enabled with the UI build."""

import os
from pathlib import Path
import shutil
import time

import numpy as np
import pytest
import rawtoaces
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QColorSpace, QDragEnterEvent, QDropEvent, QSurfaceFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from rawtoaces_ui.image_view import ImageView, configure_surface_format
from rawtoaces_ui.jobs import BatchJob, ConversionOptions, RenderRequest, output_path, validate_queue
from rawtoaces_ui.main_window import MainWindow
from rawtoaces_ui.preview import PreviewImage, read_preview
from rawtoaces_ui.color_management import ColorPipeline, default_view, views
from rawtoaces_ui.settings import SettingsStore, initial_data_directory
from rawtoaces_ui.workers import ConversionQueue
from rawtoaces_ui.export import display_pixels, export_image, writable_formats


@pytest.fixture(scope="session")
def app():
    configure_surface_format()
    return QApplication.instance() or QApplication([])


def wait_until(app, predicate, timeout=30):
    limit = time.monotonic() + timeout
    while not predicate() and time.monotonic() < limit:
        app.processEvents()
        time.sleep(0.01)
    assert predicate(), "Timed out waiting for the asynchronous UI operation"


@pytest.fixture(autouse=True)
def close_render_services(app, monkeypatch):
    queues = []
    original = ConversionQueue.__init__
    def initialize(queue, *args, **kwargs):
        original(queue, *args, **kwargs)
        queues.append(queue)
    monkeypatch.setattr(ConversionQueue, "__init__", initialize)
    yield
    for queue in queues:
        if queue.busy:
            queue.cancel()
            wait_until(app, lambda: not queue.busy, timeout=90)
        queue.shutdown()


def test_data_path_is_only_explicit(monkeypatch):
    monkeypatch.delenv("RAWTOACES_DATA_PATH", raising=False)
    assert initial_data_directory() == ""
    monkeypatch.setenv("RAWTOACES_DATA_PATH", "/explicit/rawtoaces-data/data")
    assert initial_data_directory() == "/explicit/rawtoaces-data/data"


def test_default_surface_is_srgb(app):
    assert QSurfaceFormat.defaultFormat().colorSpace() == QColorSpace(QColorSpace.NamedColorSpace.SRgb)


def test_queue_prevents_output_collisions_and_overwrite(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    inputs = [first / "image.dng", second / "image.nef"]
    for path in inputs:
        path.touch()
    options = ConversionOptions({"output_dir": str(tmp_path / "output")})
    with pytest.raises(ValueError, match="same output"):
        validate_queue([str(path) for path in inputs], options)
    destination = output_path(str(inputs[0]), "")
    destination.write_text("existing image")
    with pytest.raises(ValueError, match="already exists"):
        validate_queue([str(inputs[0])], ConversionOptions())
    assert destination.read_text() == "existing image"


def test_drop_adds_files_deduplicates_and_persists_parameters(app, tmp_path, monkeypatch):
    monkeypatch.delenv("RAWTOACES_DATA_PATH", raising=False)
    filename = tmp_path / "sample.dng"
    filename.touch()
    state = tmp_path / "settings.ini"
    window = MainWindow(rawtoaces, state)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(filename))])
    drag = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, mime,
                           Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    window.sources.dragEnterEvent(drag)
    assert drag.isAccepted()
    drop = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    window.sources.dropEvent(drop)
    window.sources.dropEvent(drop)
    assert window.filenames == [str(filename)]
    assert window.properties.options().parameters["database_directories"] == []
    window.properties.fields["headroom"].setValue(4.0)
    window.properties.fields["matrix_method"].setCurrentText("Custom")
    window.properties._setters["custom_matrix"]([[1.1, 0.2, 0.3], [0.1, 1.2, 0.1], [0, 0, 1]])
    window.properties._setters["database_directories"]([str(tmp_path / "chosen-data")])
    window.properties.lens_checks["Distortion"].setChecked(True)
    window.image_panel.exposure.setValue(1.5)
    window.image_panel.view_selector.setCurrentIndex(window.image_panel.view_selector.findData("ACES 1.0 - SDR Video"))
    expected = window.properties.options().to_dict()
    window.close()
    restored = MainWindow(rawtoaces, state)
    assert restored.filenames == [str(filename)]
    assert restored.properties.options().to_dict() == expected
    assert restored.image_panel.exposure.value() == 1.5
    assert restored.image_panel.view_selector.currentData() == "ACES 1.0 - SDR Video"
    assert not restored.queue.busy
    restored.close()


def test_settings_recovers_from_invalid_json(tmp_path):
    store = SettingsStore(tmp_path / "settings.ini")
    store.settings.setValue("session", "{broken json")
    assert store.load() == {}


def test_default_ocio_view_preserves_neutral_white():
    assert default_view() == "Un-tone-mapped"
    assert "ACES 1.0 - SDR Video" in views()
    white = np.ones((1, 1, 4), dtype=np.float32)
    ColorPipeline().apply(white)
    np.testing.assert_allclose(white, 1.0, atol=1e-4)


def test_preview_preserves_hdr_data_and_channel_order(tmp_path):
    import OpenImageIO as oiio
    path = tmp_path / "hdr.exr"
    pixels = np.array([[[4.0, 0.25, -0.5, 0.5], [0.1, 0.2, 0.3, 1.0]]], dtype=np.float32)
    spec = oiio.ImageSpec(2, 1, 4, oiio.FLOAT)
    writer = oiio.ImageOutput.create(str(path))
    assert writer.open(str(path), spec)
    assert writer.write_image(pixels)
    writer.close()
    loaded = read_preview(path)
    np.testing.assert_allclose(loaded.pixels, pixels)
    assert loaded.width == 2 and loaded.height == 1


def test_full_resolution_export_and_display_pixels(tmp_path):
    import OpenImageIO as oiio
    assert any(name == "png" for name, _ in writable_formats())
    source = tmp_path / "source.exr"
    values = np.full((8, 3072, 4), 1.0, np.float32)
    values[..., :3] = [0.25, 0.5, 2.0]
    image = oiio.ImageBuf(oiio.ImageSpec(3072, 8, 4, oiio.FLOAT))
    image.specmod().attribute("oiio:ColorSpace", "lin_ap0_scene")
    image.specmod().attribute("acesImageContainerFlag", 1)
    image.specmod().attribute("compression", "none")
    assert image.set_pixels(image.roi, values)
    assert image.write(str(source), oiio.HALF)
    linear = tmp_path / "linear.tif"
    export_image(source, linear, "float")
    assert read_preview(source, maximum=64).pixels.shape[1] == 64
    np.testing.assert_allclose(read_preview(linear, maximum=4096).pixels, values)
    display = tmp_path / "display.png"
    export_image(source, display, "uint16", {"exposure": 1.0, "view": "Raw"})
    expected = np.clip(values * [2, 2, 2, 1], 0, 1)
    result = read_preview(display, maximum=4096)
    assert (result.width, result.height) == (3072, 8)
    np.testing.assert_allclose(result.pixels, expected, atol=2 / 65535)
    before = display.read_bytes()
    with pytest.raises(FileExistsError):
        export_image(source, display)
    assert display.read_bytes() == before
    float_exr = tmp_path / "float.exr"
    export_image(source, float_exr, "float")
    float_image = oiio.ImageBuf(str(float_exr))
    assert float_image.init_spec(str(float_exr), 0, 0)
    assert float_image.spec().get_int_attribute("acesImageContainerFlag") == 0


def test_queue_can_write_another_format(app, tmp_path):
    source = Path(__file__).resolve().parents[1] / "materials" / "blackmagic_cinema_camera_cinemadng.dng"
    copied = tmp_path / "input.dng"
    shutil.copy2(source, copied)
    queue = ConversionQueue()
    options = ConversionOptions({"output_dir": str(tmp_path), "output_format": "png",
                                 "output_type": "uint16", "output_pixels": "display",
                                 "display_settings": {"view": default_view()},
                                 "WB_method": "Metadata", "matrix_method": "Metadata",
                                 "half_size": True})
    finished, completed, log = [], [], []
    queue.completed.connect(lambda _, success: completed.append(success))
    queue.output.connect(log.append)
    queue.finished.connect(finished.append)
    queue.start([str(copied)], options)
    wait_until(app, lambda: bool(finished), timeout=90)
    assert completed == [True], "".join(log)
    assert output_path(str(copied), str(tmp_path), "png").is_file()
    assert not output_path(str(copied), str(tmp_path)).exists()


def test_worker_converts_with_bindings_and_cancels_between_files(app, tmp_path):
    source = Path(__file__).resolve().parents[1] / "materials" / "blackmagic_cinema_camera_cinemadng.dng"
    copied = tmp_path / "source.dng"
    shutil.copy2(source, copied)
    queue = ConversionQueue()
    options = ConversionOptions({"output_dir": str(tmp_path / "output"), "create_dirs": True,
                                 "WB_method": "Metadata", "matrix_method": "Metadata",
                                 "half_size": True})
    completed, finished, log = [], [], []
    queue.completed.connect(lambda index, success: completed.append((index, success)))
    queue.output.connect(log.append)
    queue.finished.connect(finished.append)
    queue.started.connect(lambda *_: queue.cancel())
    second = tmp_path / "second.dng"
    shutil.copy2(source, second)
    queue.start([str(copied), str(second)], options)
    wait_until(app, lambda: bool(finished), timeout=90)
    assert completed == [(0, True)], "".join(log)
    assert finished == [True]
    assert output_path(str(copied), options.output_dir).is_file()
    assert not output_path(str(second), options.output_dir).exists()


def test_failed_worker_reports_failure_and_finishes(app, tmp_path):
    bad = tmp_path / "broken.dng"
    bad.write_text("not a RAW file")
    queue = ConversionQueue()
    completed, finished, log = [], [], []
    queue.completed.connect(lambda index, success: completed.append(success))
    queue.finished.connect(finished.append)
    queue.output.connect(log.append)
    queue.start([str(bad)], ConversionOptions())
    wait_until(app, lambda: bool(finished))
    assert completed == [False]
    assert "Conversion failed" in "".join(log)


def render_inputs(tmp_path, names):
    source = Path(__file__).resolve().parents[1] / "materials" / "blackmagic_cinema_camera_cinemadng.dng"
    result = []
    for name in names:
        path = tmp_path / (name + ".dng")
        shutil.copy2(source, path)
        result.append(str(path))
    return result


def configure_window_render(window, tmp_path):
    data = tmp_path / "spectral-data"
    for name in ("camera", "illuminant", "cmf", "training"):
        (data / name).mkdir(parents=True, exist_ok=True)
    window.properties._setters["database_directories"]([str(data)])
    window.properties._setters["output_dir"](str(tmp_path / "output"))
    window.properties._setters["create_dirs"](True)
    window.properties._setters["matrix_method"]("Metadata")
    window.properties._setters["half_size"](True)


def test_priority_waits_for_active_and_preserves_setting_snapshots(app, tmp_path):
    first, last, priority = render_inputs(tmp_path, ["first", "last", "priority"])
    queue = ConversionQueue()
    options = ConversionOptions({"output_dir": str(tmp_path / "output"), "create_dirs": True,
                                 "matrix_method": "Metadata", "half_size": True})
    started, completed, finished = [], [], []
    def on_started(job_id, filename):
        started.append(job_id)
        if job_id == 0:
            assert queue.active_id == 0
            queue.enqueue([RenderRequest(99, priority, options)], priority=True)
            assert queue.active_id == 0
            assert queue.pending_ids == [99, 1]
            options.parameters["output_dir"] = str(tmp_path / "changed-after-submit")
    queue.started.connect(on_started)
    queue.completed.connect(lambda job_id, ok: completed.append((job_id, ok)))
    queue.finished.connect(finished.append)
    queue.start([first, last], options)
    wait_until(app, lambda: bool(finished), timeout=90)
    assert started == [0, 99, 1]
    assert completed == [(0, True), (99, True), (1, True)]
    for filename in (first, last, priority):
        assert output_path(filename, str(tmp_path / "output")).is_file()
    assert not (tmp_path / "changed-after-submit").exists()


def make_batch(window, paths, name):
    window.add_paths(paths)
    window.batch_name.setText(name)
    batch = window.add_to_queue()
    assert batch is not None
    return batch


def test_batch_settings_are_captured_and_files_render_sequentially(app, tmp_path):
    first, second, third = render_inputs(tmp_path, ["first", "second", "third"])
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    window.properties._setters["headroom"](2.0)
    first_batch = make_batch(window, [first, second], "First camera")
    assert window.filenames == []
    window.properties._setters["headroom"](8.0)
    window.properties._setters["output_dir"](str(tmp_path / "second-output"))
    second_batch = make_batch(window, [third], "Second camera")
    window.properties._setters["headroom"](12.0)
    assert first_batch.parameters["headroom"] == 2.0
    assert second_batch.parameters["headroom"] == 8.0
    started, completed, captured, progress = [], [], [], []
    window.queue.started.connect(lambda file_id, filename: (started.append(filename), captured.append(window.queue._active.options.parameters["headroom"])))
    window.queue.completed.connect(lambda file_id, ok: (completed.append(ok), progress.append(first_batch.completed)))
    window.start_conversion()
    wait_until(app, lambda: not window.queue.busy, timeout=90)
    assert started == [first, second, third]
    assert captured == [2.0, 2.0, 8.0]
    assert completed == [True, True, True]
    assert progress == [1, 2, 2]
    assert window.properties.isEnabled() and window.sources.isEnabled()
    assert first_batch.status == second_batch.status == "Rendered"
    assert output_path(first, str(tmp_path / "output")).is_file()
    assert output_path(third, str(tmp_path / "second-output")).is_file()
    assert window.progress.value() == 3
    window.close()


def test_batch_stop_finishes_current_file_and_can_resume(app, tmp_path):
    first, second = render_inputs(tmp_path, ["first", "second"])
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    batch = make_batch(window, [first, second], "Stopped batch")
    def stop_once(file_id, filename):
        if file_id == batch.files[0].id:
            window._stop()
    window.queue.started.connect(stop_once)
    window.start_conversion()
    wait_until(app, lambda: not window.queue.busy, timeout=90)
    assert [entry.status for entry in batch.files] == ["Rendered", "Pending"]
    assert batch.completed == 1
    window.start_conversion()
    wait_until(app, lambda: not window.queue.busy, timeout=90)
    assert batch.status == "Rendered" and batch.completed == 2
    window.close()


def test_remove_waiting_batch_preserves_active_batch_and_outputs(app, tmp_path):
    first, second, removed = render_inputs(tmp_path, ["first", "second", "removed"])
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    active_batch = make_batch(window, [first, second], "Keep")
    remove_batch = make_batch(window, [removed], "Remove")
    def on_started(file_id, filename):
        if filename == first:
            window.files.select_batch(active_batch.id)
            window.remove_batches()
            assert active_batch in window.batches
            window.files.select_batch(remove_batch.id)
            window.remove_batches()
    window.queue.started.connect(on_started)
    window.start_conversion()
    wait_until(app, lambda: not window.queue.busy, timeout=90)
    assert window.batches == [active_batch]
    assert active_batch.status == "Rendered"
    assert not output_path(removed, str(tmp_path / "output")).exists()
    window.close()


def test_batches_draft_and_interrupted_statuses_persist(app, tmp_path):
    first, interrupted, draft = render_inputs(tmp_path, ["marked", "interrupted", "draft"])
    state = tmp_path / "settings.ini"
    window = MainWindow(rawtoaces, state)
    configure_window_render(window, tmp_path)
    batch = make_batch(window, [first, interrupted], "Saved batch")
    batch.files[0].status, batch.files[0].marked = "Rendered", True
    batch.files[1].status = "Rendering"
    window.add_paths([draft])
    window.batch_name.setText("Unqueued draft")
    window.tabs.setCurrentIndex(3)
    window.close()
    restored = MainWindow(rawtoaces, state)
    assert restored.batches[0].name == "Saved batch"
    assert [entry.status for entry in restored.batches[0].files] == ["Rendered", "Pending"]
    assert restored.batches[0].parameters == batch.parameters
    assert restored.filenames == [draft] and restored.batch_name.text() == "Unqueued draft"
    assert restored.tabs.currentIndex() == 0
    assert not restored.queue.busy
    restored.close()


def test_render_all_skips_marked_batch(app, tmp_path):
    skipped, rendered = render_inputs(tmp_path, ["skipped", "rendered"])
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    marked = make_batch(window, [skipped], "Marked")
    window.files.select_batch(marked.id)
    window._mark(True)
    batch = make_batch(window, [rendered], "Render")
    started = []
    window.queue.started.connect(lambda file_id, filename: started.append(filename))
    window.start_conversion()
    wait_until(app, lambda: not window.queue.busy, timeout=90)
    assert started == [rendered]
    assert not output_path(skipped, str(tmp_path / "output")).exists()
    assert batch.status == "Rendered"
    window.close()


def test_batch_reports_per_file_failure_and_continues(app, tmp_path):
    good = render_inputs(tmp_path, ["good"])[0]
    bad = tmp_path / "broken.dng"
    bad.write_text("not a RAW image")
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    batch = make_batch(window, [str(bad), good], "Mixed results")
    window.start_conversion()
    wait_until(app, lambda: not window.queue.busy, timeout=90)
    assert [entry.status for entry in batch.files] == ["Failed", "Rendered"]
    assert batch.completed == 2 and batch.status == "Failed"
    assert batch.files[0].error
    assert window.properties.isEnabled()
    window.close()


def test_preview_is_explicit_and_does_not_enqueue_or_change_batch(app, tmp_path):
    source = render_inputs(tmp_path, ["preview"])[0]
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    window.open_file(source)
    assert window.filenames == [source] and not window.batches and not window.queue.busy
    window.preview_selected()
    wait_until(app, lambda: not window.queue.busy, timeout=90)
    assert not window.preview_note.text().startswith("Preview failed"), window.preview_note.text() + window.log.toPlainText()
    wait_until(app, lambda: bool(window.image_panel.loaded_filename))
    assert not window.batches and window.filenames == [source]
    assert "Preview" in window.preview_note.text()
    first_preview = window.image_panel.loaded_filename
    assert Path(first_preview).is_file()
    window.properties._setters["headroom"](2.0)
    window.preview_selected()
    wait_until(app, lambda: not window.queue.busy and window.image_panel.loaded_filename != first_preview, timeout=90)
    assert Path(window.image_panel.loaded_filename).is_file()
    wait_until(app, lambda: not Path(first_preview).exists())
    assert not output_path(source, str(tmp_path / "output")).exists()
    window.close()


def test_legacy_single_file_jobs_migrate_to_batches(app, tmp_path):
    source = render_inputs(tmp_path, ["old-job"])[0]
    state = tmp_path / "settings.ini"
    SettingsStore(state).save({"parameters": {"headroom": 3.0}, "jobs": [
        {"id": 7, "filename": source, "status": "Waiting", "parameters": {"headroom": 2.0}}]})
    window = MainWindow(rawtoaces, state)
    assert len(window.batches) == 1 and window.batches[0].parameters["headroom"] == 2.0
    assert window.batches[0].files[0].status == "Pending"
    assert window._next_file_id == 8 and not window.queue.busy
    window.close()


def test_load_batch_as_new_draft_preserves_original_settings(app, tmp_path):
    source = render_inputs(tmp_path, ["source"])[0]
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    window.image_panel.exposure.setValue(1.5)
    batch = make_batch(window, [source], "Original")
    window.properties._setters["headroom"](10.0)
    window.image_panel.exposure.setValue(0)
    window.files.select_batch(batch.id)
    window.load_selected_batch()
    assert window.filenames == [source]
    assert window.batch_name.text() == "Original copy"
    assert window.properties.options().parameters["headroom"] == batch.parameters["headroom"]
    assert window.image_panel.exposure.value() == 1.5
    window.properties._setters["headroom"](12.0)
    assert batch.parameters["headroom"] != 12.0
    window.close()


def test_batch_output_collisions_are_rejected_before_enqueue(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    source = render_inputs(tmp_path, ["source"])[0]
    window = MainWindow(rawtoaces, tmp_path / "settings.ini")
    configure_window_render(window, tmp_path)
    make_batch(window, [source], "First")
    window.add_paths([source])
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, message: warnings.append(message))
    assert window.add_to_queue() is None
    assert len(window.batches) == 1 and "same output" in warnings[0]
    window.properties._setters["output_dir"](str(tmp_path / "different-output"))
    assert window.add_to_queue() is not None
    assert len(window.batches) == 2 and not window.queue.busy
    window.close()


def test_worker_reuses_process_and_native_cache_across_submissions(app, tmp_path):
    first, second = render_inputs(tmp_path, ["first", "second"])
    queue = ConversionQueue()
    options = ConversionOptions({"output_dir": str(tmp_path / "output"), "create_dirs": True,
                                 "matrix_method": "Metadata", "half_size": True, "verbosity": 1})
    completed, log = [], []
    queue.completed.connect(lambda job_id, ok: completed.append((job_id, ok)))
    queue.output.connect(log.append)
    queue.start([first], options)
    wait_until(app, lambda: not queue.busy, timeout=90)
    pid = queue.worker_pid
    assert pid > 0 and completed == [(0, True)], "".join(log)
    log.clear()
    queue.start([second], options)
    wait_until(app, lambda: not queue.busy, timeout=90)
    assert queue.worker_pid == pid
    assert completed == [(0, True), (0, True)], "".join(log)
    wait_until(app, lambda: "Cache (matrix from DNG metadata): found in cache!" in "".join(log))
    queue.shutdown()
    assert queue.worker_pid == 0


def test_worker_survives_conversion_failure_and_restarts_after_crash(app, tmp_path):
    good, after_crash = render_inputs(tmp_path, ["good", "after-crash"])
    bad = tmp_path / "broken.dng"
    bad.write_text("not RAW data")
    queue = ConversionQueue()
    options = ConversionOptions({"output_dir": str(tmp_path / "output"), "create_dirs": True,
                                 "matrix_method": "Metadata", "half_size": True})
    completed, pids = [], []
    queue.completed.connect(lambda job_id, ok: (completed.append((job_id, ok)), pids.append(queue.worker_pid)))
    queue.start([str(bad), good], options)
    wait_until(app, lambda: not queue.busy, timeout=90)
    assert completed == [(0, False), (1, True)]
    assert pids[0] == pids[1] and pids[0] > 0
    old_process = queue._process
    def crash_once(job_id, filename):
        if job_id == 20:
            queue._process.kill()
    queue.started.connect(crash_once)
    queue.enqueue([RenderRequest(20, str(bad), options), RenderRequest(21, after_crash, options)])
    wait_until(app, lambda: not queue.busy, timeout=90)
    assert completed[-2:] == [(20, False), (21, True)]
    assert queue._process is not old_process


def test_database_directory_change_recycles_worker(app, tmp_path):
    first, second = render_inputs(tmp_path, ["first", "second"])
    queue = ConversionQueue()
    options = ConversionOptions({"output_dir": str(tmp_path / "output"), "create_dirs": True,
                                 "matrix_method": "Metadata", "half_size": True})
    queue.start([first], options)
    wait_until(app, lambda: not queue.busy, timeout=90)
    process = queue._process
    options.parameters["database_directories"] = [str(tmp_path / "different-database")]
    queue.start([second], options)
    wait_until(app, lambda: not queue.busy, timeout=90)
    assert queue._process is not process
    assert output_path(second, options.output_dir).is_file()


@pytest.mark.skipif(os.environ.get("RTA_TEST_OPENGL") != "1", reason="Requires a native OpenGL window")
@pytest.mark.filterwarnings("ignore:.*QApplication.setActiveWindow.*:DeprecationWarning")
def test_glsl_rendering_exposure_channels_views_and_orientation(app):
    view = ImageView()
    view.resize(320, 240)
    pixels = np.empty((8, 8, 4), dtype=np.float32)
    pixels[:] = [0.25, 0.5, 0.75, 1.0]
    view.set_image(PreviewImage(pixels, 8, 8))
    view.color_view = "Raw"
    view.show()
    try:
        assert QTest.qWaitForWindowExposed(view, 10000)
        wait_until(app, lambda: bool(view.gl_error) or (view.isValid() and view._texture is not None))
        assert not view.gl_error
        view.activateWindow()
        # Keep keyboard checks independent of the desktop's foreground app.
        QApplication.setActiveWindow(view)
        view.setFocus()
        wait_until(app, view.hasFocus)
        view.zoom = 2.0
        view.pan = QPointF(20, 10)
        QTest.keyClick(view, Qt.Key.Key_Z)
        assert view.zoom == 1.0 and view.pan == QPointF() and view.fit_image
        def center():
            image = view.grabFramebuffer()
            colour = image.pixelColor(image.width() // 2, image.height() // 2)
            return np.array([colour.red(), colour.green(), colour.blue()])
        np.testing.assert_allclose(center(), [64, 128, 191], atol=2)
        view.exposure = 1.0
        view.update()
        np.testing.assert_allclose(center(), [128, 255, 255], atol=2)
        view.exposure = 0.0
        view.channel = 1
        view.update()
        np.testing.assert_allclose(center(), [64, 64, 64], atol=2)
        view.channel = 0
        for color_view in views():
            view.color_view = color_view
            view.update()
            expected = display_pixels(pixels, {"view": color_view})[0, 0, :3]
            np.testing.assert_allclose(center(), np.clip(expected, 0, 1) * 255, atol=3)
        view.color_view = "Raw"
        pixels[:4] = [1.0, 0.0, 0.0, 1.0]
        pixels[4:] = [0.0, 0.0, 1.0, 1.0]
        view.channel = 0
        view.set_image(PreviewImage(pixels, 8, 8))
        frame = view.grabFramebuffer()
        assert frame.pixelColor(frame.width() // 2, frame.height() // 3).red() > 240
        assert frame.pixelColor(frame.width() // 2, 2 * frame.height() // 3).blue() > 240
    finally:
        view.cleanup()
        view.close()
