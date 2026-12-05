"""Camera RAW 页内的索尼创意外观分组。"""
from __future__ import annotations

from functools import partial
from pathlib import Path
import tempfile

try:
    from PyQt6.QtCore import Qt, QSignalBlocker, QTimer, pyqtSignal
    from PyQt6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout
except ImportError:
    from PyQt5.QtCore import Qt, QSignalBlocker, QTimer, pyqtSignal
    from PyQt5.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from app_common.collapsible_section import CollapsibleSection
from app_common.image_processing_types import ImageProcessingCancelled
from .photo_edit_controller import EditWorker
from .sony_look_task import EXTERNAL_SUFFIXES, export_look, input_path, read_choices, render_look

MODES = {"raw": "RAW 原片", "denoise": "SuperViewer 内置降噪",
         "external": "外部降噪成片", "acr": "Adobe ACR 降噪"}


class LocalPathEdit(QLineEdit):
    """原生路径输入同时接受访达／资源管理器拖入的本地文件或目录。"""

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            self.setText(urls[0].toLocalFile())
            self.textEdited.emit(self.text())
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class SonyLookSection(CollapsibleSection):
    applied = pyqtSignal(str, str, object)

    def __init__(self, parent=None):
        super().__init__("索尼创意外观", parent=parent, expanded=True)
        self.photo = self.raw = None
        self._viewport = ""
        self._revision = 0
        self._needs_catalogue = self._closing = self._suspended = False
        self._job = self._working_dir = self._result_dir = None
        self._action = ""
        self._export_after_render = False
        self._display_render = True
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self._load)

        body = QVBoxLayout(self.body)
        body.setContentsMargins(6, 4, 6, 6)
        form = QFormLayout()
        form.setRowWrapPolicy(getattr(QFormLayout, "RowWrapPolicy", QFormLayout).WrapLongRows)
        form.setFieldGrowthPolicy(getattr(QFormLayout, "FieldGrowthPolicy", QFormLayout).AllNonFixedFieldsGrow)
        body.addLayout(form)

        self.mode = QComboBox(self.body)
        for key, label in MODES.items():
            self.mode.addItem(label, key)
        self.look = QComboBox(self.body)
        self.raw_field = LocalPathEdit(self.body)
        self.raw_field.setPlaceholderText("拖入 ARW 或粘贴路径")
        self.external_field = LocalPathEdit(self.body)
        self.external_field.setPlaceholderText("拖入成片或粘贴路径")
        self.format = QComboBox(self.body)
        for fmt, label in (("png", "PNG · 16 位"), ("tiff", "TIFF · 16 位"), ("jpeg", "JPEG · 8 位")):
            self.format.addItem(label, fmt)
        self.directory = LocalPathEdit(self.body)
        self.directory.setPlaceholderText("与原始 ARW 同目录")
        self.directory.setToolTip("留空时保存到原片目录，也可拖入或粘贴输出目录。重名时自动编号。")
        for title, field in (("配对原片", self.raw_field), ("像素来源", self.mode), ("降噪成片", self.external_field),
                             ("机内外观", self.look), ("导出格式", self.format), ("输出目录", self.directory)):
            field.setAccessibleName(title)
            field.setMinimumWidth(0)
            form.addRow(title, field)
        self._form = form
        self._adobe = self.mode.model().item(self.mode.findData("acr"))
        self._adobe.setEnabled(False)

        actions = QHBoxLayout()
        self.apply_button = QPushButton("应用外观", self.body)
        self.export_button = QPushButton("导出外观", self.body)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.export_button)
        body.addLayout(actions)
        self.status = QLabel(self.body)
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        self.status.setTextFormat(getattr(Qt, "TextFormat", Qt).PlainText)
        self.status.setTextInteractionFlags(getattr(Qt, "TextInteractionFlag", Qt).TextSelectableByMouse)
        body.addWidget(self.status)

        self.mode.currentIndexChanged.connect(self._settings_changed)
        self.look.currentIndexChanged.connect(self._settings_changed)
        self.external_field.textChanged.connect(self._settings_changed)
        self.raw_field.textEdited.connect(self._raw_edited)
        self.apply_button.clicked.connect(self._apply_or_cancel)
        self.export_button.clicked.connect(self._export)
        self.hide()
        self._controls()

    def _row_visible(self, field, visible):
        self._form.labelForField(field).setVisible(visible)
        field.setVisible(visible)

    def _controls(self):
        paired = self.photo is not None and self.photo.suffix.lower() != ".arw"
        external = self.mode.currentData() == "external"
        show_options = not paired or self.raw is not None
        self._row_visible(self.raw_field, paired)
        for field in (self.mode, self.look, self.format, self.directory):
            self._row_visible(field, show_options)
        self._row_visible(self.external_field, external and not paired)
        self.apply_button.setVisible(show_options)
        self.export_button.setVisible(show_options)
        idle = self._job is None and not self._closing and not self._suspended
        for field in (self.mode, self.look, self.raw_field, self.external_field, self.format, self.directory):
            field.setEnabled(idle)
        ready = bool(self.raw and self.look.currentData() and (not external or paired or self.external_field.text().strip()))
        cancellable = self._action in ("render", "export")
        self.apply_button.setText("取消" if cancellable else "应用外观")
        self.apply_button.setEnabled((idle and ready) or (cancellable and not self._job.isInterruptionRequested()))
        self.export_button.setEnabled(idle and ready)

    def _message(self, message="", tooltip=""):
        self.status.setText(message)
        self.status.setToolTip(tooltip or message)
        self.status.setVisible(bool(message))

    def _discard_result(self):
        result, self._result_dir = self._result_dir, None
        if result is not None and result is not self._working_dir:
            result.cleanup()

    def _settings_changed(self):
        self._revision += 1
        self._export_after_render = False
        self._discard_result()
        self._message()
        self._controls()

    def set_target(self, source, viewport=""):
        photo = Path(source) if source and Path(source).suffix.lower() in (".arw", *EXTERNAL_SUFFIXES) else None
        if self._closing or (photo, viewport) == (self.photo, self._viewport):
            return
        self._timer.stop()
        if self._job and self._action != "export":
            self._job.stop()
        self.photo, self._viewport, self.raw = photo, viewport, None
        with QSignalBlocker(self.mode), QSignalBlocker(self.look), QSignalBlocker(self.external_field):
            self.look.clear()
            self.raw_field.clear()
            self.external_field.clear()
            self.mode.setCurrentIndex(self.mode.findData("external" if photo and photo.suffix.lower() != ".arw" else "raw"))
        self._adobe.setEnabled(False)
        self._settings_changed()
        self._needs_catalogue = photo is not None
        self.setVisible(photo is not None)
        self._schedule()

    def _raw_edited(self):
        self.raw = None
        with QSignalBlocker(self.look):
            self.look.clear()
        self._settings_changed()
        self._needs_catalogue = True
        self._schedule()

    def _schedule(self):
        if self._needs_catalogue and self.photo and self.isVisible() and not (self._job or self._closing or self._suspended):
            self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule()

    def _load(self):
        if self._closing or self._suspended or self._job or not self.photo or not self.isVisible():
            return
        self._needs_catalogue = False
        self._start("catalogue", partial(read_choices, self.photo, self.raw_field.text().strip()),
                    "正在读取机内外观…")

    def _load_choices(self, info):
        self.raw = info["raw"]
        if self.raw and self.photo.suffix.lower() != ".arw":
            self.raw_field.setText(str(self.raw))
        with QSignalBlocker(self.external_field), QSignalBlocker(self.look):
            self.external_field.setText(str(info["external"] or ""))
            self.look.clear()
            for key, label in info["looks"].items():
                self.look.addItem(label + (" · 拍摄时" if key == info["shot"] else ""), key)
            self.look.setCurrentIndex(self.look.findData(info.get("shot")))
        self._adobe.setEnabled(bool(info.get("adobe")))
        self._adobe.setToolTip(info.get("adobe") or info.get("adobe_unavailable", "需要同名 ACR 和 XMP"))
        if self.mode.currentData() == "acr" and not self._adobe.isEnabled():
            with QSignalBlocker(self.mode):
                self.mode.setCurrentIndex(self.mode.findData("raw" if self.photo.suffix.lower() == ".arw" else "external"))
        self._message(info.get("hint", ""))

    def _start(self, action, function, message):
        workspace = self._result_dir if action == "export" else tempfile.TemporaryDirectory(prefix="superviewer-sony-")
        self._action = action
        self._working_dir = workspace
        self._job_revision = self._revision
        self._job = EditWorker(partial(function, Path(workspace.name)), self)
        self._job.finished.connect(self._finished)
        self._message(message)
        self._controls()
        self._job.start()

    def _apply_or_cancel(self):
        if self._job:
            self._export_after_render = False
            self._job.stop()
            self._message("正在取消…")
            self._controls()
        else:
            self._render()

    def _render(self):
        self._display_render = True
        self._discard_result()
        mode = self.mode.currentData()
        external = input_path(self.external_field.text(), self.photo) if mode == "external" else None
        self._start("render", partial(render_look, self.raw, self.look.currentData(), mode, external),
                    "正在按所选外观显影…")

    def _export(self):
        if self._result_dir is None:
            self._export_after_render = True
            self._render()
            return
        self._start("export", partial(export_look, self.raw, self.look.currentText().split()[0],
                    self.mode.currentData(), self.format.currentData(), self.directory.text().strip()), "正在导出外观…")

    def _finished(self):
        job, action, workspace = self._job, self._action, self._working_dir
        self._job, self._action, self._working_dir = None, "", None
        follow_export = False
        current = not self._closing and self._revision == self._job_revision
        if current:
            if job.error:
                self._message("已取消" if isinstance(job.error, ImageProcessingCancelled) else str(job.error))
            elif action == "catalogue":
                self._load_choices(job.value)
            elif action == "render" and not job.stop_event.is_set():
                self._result_dir = workspace
                image, detail = job.value
                label = self.look.currentText().split()[0]
                self._message(f"已应用 {label} · {image.width()} × {image.height()}", detail)
                if self._display_render:
                    self.applied.emit(str(self.photo), label, image)
                follow_export = self._export_after_render
            elif action == "render":
                self._message("已取消")
            elif action == "export":
                self._message(f"已导出 {job.value.name}", str(job.value))
        self._export_after_render = False
        if workspace is not self._result_dir:
            workspace.cleanup()
        job.deleteLater()
        self._controls()
        if follow_export:
            self._export()
        else:
            self._schedule()

    def cancel_pending_preview(self):
        if self._action == "render":
            self._display_render = False
            if not self._export_after_render:
                self._job.stop()
                self._message("正在取消…")

    def set_suspended(self, value):
        if self._suspended == bool(value):
            return
        self._suspended = bool(value)
        if value:
            self._timer.stop()
            if self._job and self._action != "export":
                self._needs_catalogue = self._action == "catalogue"
                self._job.stop()
                self._revision += 1
                self._export_after_render = False
        self._controls()
        self._schedule()

    def request_shutdown(self):
        self._closing = True
        self._timer.stop()
        if self._job:
            self._job.stop()
        self._discard_result()

    def shutdown(self, wait_timeout_ms=0):
        self.request_shutdown()
        if self._job and wait_timeout_ms:
            self._job.wait(wait_timeout_ms)
        return self._job is None
