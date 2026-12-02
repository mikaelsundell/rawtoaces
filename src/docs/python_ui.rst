..
  Copyright Contributors to the rawtoaces Project.
  SPDX-License-Identifier: CC-BY-4.0

Python desktop application
==========================

The optional PySide6 application converts a queue of RAW images through the
Python bindings and provides an OpenGL view of converted images.

Build and run
-------------

Enable ``RTA_BUILD_PYTHON_UI`` alongside ``RTA_BUILD_PYTHON_BINDINGS``. The UI is
disabled by default. It requires PySide6 with QtOpenGLWidgets and QtUiTools,
NumPy, OpenColorIO 2.4+, and the OpenImageIO Python module in the interpreter
selected for the bindings. CMake
checks those imports when the UI is enabled; it does not install packages.

.. code-block:: bash

   cmake -S . -B build -DRTA_BUILD_PYTHON_UI=ON \
     -DPython_EXECUTABLE=/path/to/python3
   cmake --build build --target rawtoaces_python_ui --config Release
   cmake --build build --target run_python_ui --config Release

The existing ``RTA_PYTHON_VERSION`` override can select Python 3.9 explicitly:
add ``-DRTA_PYTHON_VERSION=3.9`` and select that interpreter with
``Python_EXECUTABLE``. The application's Python code supports 3.9; the default
binding discovery still requests 3.10 or newer. Install versions of PySide6,
OpenImageIO, and NumPy that support the selected interpreter and platform.

``cmake --install build --config Release`` installs a ``rawtoaces-ui`` launcher
under the configured ``INSTALL_BIN_DIR``. On Windows, use
``rawtoaces-ui.cmd``. The Python application installs next to the extension in
``INSTALL_LIB_DIR``. The launcher uses the configured Python interpreter.

For an existing Python installation where the compiled ``rawtoaces`` extension
is already importable, ``src/python/pyproject.toml`` also packages the pure
Python UI separately. Its GUI entry point is ``rawtoaces-ui``; it does not
build or bundle the C++ extension.

Conversion workflow
-------------------

The application starts on **Batch**, with a source-file list as the main
workspace. **Settings**, **Preview**, **Queue**, and **Activity** are separate
tabs, also available through the **View** menu.

1. Use **Open Source**, **Add Folder**, or drag files and folders onto **Batch**.
   Duplicate source paths within the draft are ignored. Embedded source
   thumbnails load in the background; files without an embedded thumbnail
   retain a file icon. These thumbnails show the camera preview, not the
   result of the conversion settings. Select files to remove them, or use
   **Clear Batch** to start a new file list.
2. In **Settings → Database & diagnostics**, explicitly select the ``data``
   directory inside your ``rawtoaces-data`` checkout, containing ``camera``,
   ``illuminant``, ``cmf``, and ``training``. An explicitly supplied
   ``RAWTOACES_DATA_PATH`` can prefill this field. The application does not
   search sibling checkouts or guess this location.
3. Review the conversion settings for the entire batch. **Metadata** white
   balance and **Auto** matrix selection use each file's metadata and the
   available spectral data. Empty camera and lens overrides preserve each
   file's identification in a mixed-camera batch.
4. In **Output**, choose a destination or leave it empty to write beside each
   input. Select an installed OpenImageIO writer and pixel type. OpenEXR is
   the default; output names are ``<source-stem>_aces.<extension>``.
   **Scene-linear ACES** retains scene values where the format and pixel type
   support them. **Display-adjusted** captures the viewer controls when the
   batch is added to the queue. Integer formats quantise and clip values.
5. Optionally select one source and choose **Preview Selected**. This renders
   a temporary image using a snapshot of the draft's conversion settings and
   opens **Preview**. It does not add a queue job or write the final output.
   Changes to conversion settings require another preview; viewer exposure,
   channels, and view controls update inspection only. The preview label
   distinguishes draft previews from existing queued outputs.
6. Name the batch and choose **Add to Queue**. This captures the complete file
   list, conversion parameters, destination, and display-adjusted export
   controls. The draft file list clears for the next batch; current settings
   remain available. Later draft edits do not change queued batches.
7. Choose **Start Queue**, or select batches in **Queue** and choose
   **Start Selected**. One batch runs at a time, with its files converted
   sequentially. Expand a batch to see each file's status and output. The
   batch progress counts completed files; the footer identifies the current
   file and its position within the batch. Completed files are skipped on
   subsequent starts; failed and pending files can be retried.

Batch preparation, settings, preview inspection, and activity remain available
while rendering. Selecting a completed file in **Queue** loads its output in
**Preview**. **Load as New Batch** copies a queued batch's files and settings
back to the draft without modifying the original job. **Remove Batch**
removes inactive batches and **Clear Finished** removes completed batches;
output files are preserved. **Status** can mark batches as already rendered
or return them to pending. Overwrite checks still apply to another render.

Output collisions and existing files are checked when adding a batch and
again when starting jobs. Enable **Create output folders** when needed;
overwriting is disabled initially. A failed file keeps its error in the queue
while the remaining files continue. **Stop After Current File** finishes the
active file and leaves the rest pending. Starting again resumes unfinished
files. Closing during rendering follows the same behaviour before exiting.

Conversion runs in a persistent child process using the same interpreter and
bindings. Files in a batch reuse a converter and native white-balance, matrix,
and lens-map caches, as in the command-line application's sequential loop.
Caches also remain available between batches. Changing the captured spectral
database directories restarts the worker before the next file, discarding
cached results from the previous database. Draft edits alone do not alter a
running batch's database. If the worker crashes, the active file fails and the
next file uses a new worker. Explicit preview requests run between files
without changing the queued batch's captured settings.

Property categories
-------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Category
     - Parameters
   * - Colour & white balance
     - White-balance method, illuminant, WB region and multipliers, matrix
       method and custom matrix, headroom, scale, camera overrides.
   * - RAW decoding
     - Demosaicing, half-size decoding, brightness, thresholds, black and
       saturation overrides, highlight recovery, denoising, aberration scales,
       bad-pixel file.
   * - Crop & orientation
     - Crop mode and box, orientation override.
   * - Lens correction
     - Distortion, chromatic aberration, vignetting, mandatory correction,
       lens identity, aperture, focal length, and focus-distance overrides.
   * - Output
     - Destination, file format, pixel type, scene-linear or display-adjusted
       pixels, compression, directory creation, and overwrite policy.
   * - Database & diagnostics
     - Explicit spectral-data directory, ExifTool, cache, timing, diagnostic
       attributes, and verbosity.

Defaults come from ``ImageConverter.Settings``. Method-specific editors are
enabled when their white-balance or matrix method is selected. A custom
matrix must describe the complete camera RGB to ACES AP0 transform.

Image inspection
----------------

The image view uses ``QOpenGLWidget``, GLSL 3.30 core shaders, a floating-point
texture, and vertex-buffer drawing. OpenColorIO generates the GPU shader from
the built-in ``studio-config-v2.2.0_aces-v1.3_ocio-v2.4`` configuration. Input
is fixed to ``ACES2065-1`` and the display to ``sRGB - Display``. Only **View**
is selectable, defaulting to **Un-tone-mapped (sRGB)**. The other ACES views and
``Raw`` come from the same configuration.

The application requests an sRGB default surface format before creating its
windows and OpenGL contexts. OCIO produces the sRGB display-encoded pixels;
the surface colour-space tag describes those pixels to the window system.

Exposure in stops, RGB or individual channels, and luminance are inspection
controls. OCIO handles display encoding; there is no separate gamma or manual
tone mapper. Viewing adjustments leave the normal scene-linear ACES output
unchanged. Display-adjusted exports use the matching OCIO CPU processor.

Drag inside the image to pan, scroll to zoom, double-click to fit, or use
**Fit** and **1:1**. Press **Z** with the image viewer focused to fit. Images larger than 2048 pixels on the longest side are
downsampled for this first viewer; the label reports both the original and
preview dimensions. Preview loading runs outside the UI thread.

**Save as** exports the currently displayed file at its full source resolution
through OpenImageIO, even when the interactive preview is downsampled. Choose
**Source pixels** or **Display-adjusted**, a pixel type, and an optional
writer-specific compression name. The file picker lists the installed output
writers. The checkerboard is not baked into the export. Half/float EXR and
float TIFF can retain HDR values; PNG and JPEG use bounded integer samples.
Other queue formats are written from the library's ACES conversion result.

Interface resources
-------------------

``src/python/rawtoaces_ui/resources/main_window.ui`` defines the batch toolbar,
source, settings, preview, queue, activity, and action blocks. ``render_queue.ui`` and ``render_log.ui``
define the queue and activity contents. Python inserts the functional
panels into those named containers at runtime through QtUiTools. A plain
``application.qss`` provides the gray palette while retaining the native Qt
style. These resources are staged, packaged, and installed with the application.

Saved sessions
--------------

The application uses per-user Qt settings to save conversion parameters,
the explicit data directory, viewer controls, window layout, category states,
the draft file list and name, queued batches, per-file statuses, captured
parameters, and output associations. The application starts on **Batch**;
interrupted files return to pending and rendering starts only when requested.
Sessions from the earlier single-file queue migrate to single-file batches. Changes are saved while using the
application and again on exit.
