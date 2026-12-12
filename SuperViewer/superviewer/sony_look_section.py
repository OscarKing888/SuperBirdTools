"""Camera RAW 页内的索尼创意外观分组。"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from functools import partial
from pathlib import Path
import tempfile
from typing import NamedTuple

try:
    from PyQt6.QtCore import Qt, QSignalBlocker, QTimer, pyqtSignal
    from PyQt6.QtGui import QImage
    from PyQt6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout
except ImportError:
    from PyQt5.QtCore import Qt, QSignalBlocker, QTimer, pyqtSignal
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout

from app_common.collapsible_section import CollapsibleSection
from app_common.photo_edit.brand_luts import BRAND_LUTS
from app_common.photo_edit.qt_controls import ScalarEditor
from app_common.image_processing_types import ImageProcessingCancelled
from app_common.superviewer_user_options import get_runtime_user_options
from image_denoise.adaptive_detail import ADAPTIVE_ID, DEFAULT_SHARPEN
from image_denoise.detail_preset import PRESET_ID, STRENGTHS as DETAIL_STRENGTHS
from .denoise_strength_fields import denoise_strength_fields
from .photo_edit_controller import EditWorker
from .sony_look_as_shot import AS_SHOT, AS_SHOT_LABEL, AS_SHOT_POLICY
from .sony_look_task import EXTERNAL_SUFFIXES, export_look, import_look_lut, input_path, read_choices, read_look_preview, render_look, result_is_current
from .sony_look_worker import NO_LOOK, RAW_BASE_LABEL, default_camera_look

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


@dataclass
class LookResult:
    workspace: tempfile.TemporaryDirectory
    image: QImage
    detail: str
    brand_strength: int
    base_only: bool = False


class LookSelection(NamedTuple):
    raw: Path
    look: str
    mode: str
    external: Path | None
    strengths: tuple[int, int] | None
    detail_preset: bool
    brand_lut: str
    sharpen: int | None


@dataclass
class ViewportChoice:
    photo: Path
    raw_path: str
    external_path: str
    mode: str
    look: str
    preview: bool
    strengths: tuple[int, int]
    last_camera_look: str | None
    detail_preset: bool
    pending_preview: bool
    brand_lut: str
    brand_strength: int
    detail_style: str
    sharpen: int


class SonyLookSection(CollapsibleSection):
    applied = pyqtSignal(str, str, object, int)
    original_requested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__("索尼创意外观", parent=parent, expanded=True)
        self.photo = self.raw = None
        self._viewport = ""
        self._revision = 0
        self._needs_catalogue = self._closing = self._suspended = False
        self._job = self._working_dir = self._job_key = None
        self._working_base = None
        self._import_job = None
        self.brand_labels = dict(BRAND_LUTS)
        self._job_strength = 100
        self._stage_dir = self._working_stage = None
        self._results = OrderedDict()
        self._viewport_settings = {}
        self._restoring = None
        self._last_camera_look = None
        self._as_shot_available = False
        self._action = ""
        self._want_export = self._want_preview = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(140)
        self._timer.timeout.connect(self._drive)

        body = QVBoxLayout(self.body)
        # 外层折叠分组已有左右留白，窄栏为大字体和双控件行留出完整宽度。
        body.setContentsMargins(0, 4, 0, 6)
        form = QFormLayout()
        form.setHorizontalSpacing(4)
        form.setRowWrapPolicy(getattr(QFormLayout, "RowWrapPolicy", QFormLayout).WrapLongRows)
        form.setFieldGrowthPolicy(getattr(QFormLayout, "FieldGrowthPolicy", QFormLayout).AllNonFixedFieldsGrow)
        body.addLayout(form)

        self.mode = QComboBox(self.body)
        for key, label in MODES.items():
            self.mode.addItem(label, key)
        self.look = QComboBox(self.body)
        self.brand = QComboBox(self.body)
        for selector in (self.look, self.brand):
            selector.setSizeAdjustPolicy(getattr(QComboBox, "SizeAdjustPolicy", QComboBox).AdjustToContents)
            selector.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Minimum, selector.sizePolicy().verticalPolicy())
        self.brand.addItem("无", "")
        for key, label in BRAND_LUTS.items():
            self.brand.addItem(label, key)
        self.brand.setToolTip("在显影后的 sRGB 图像上应用拍鸟、风景或人像风格。")
        self.brand_strength = ScalarEditor(0, 100, parent=self.body)
        self.brand_strength.spin.setSuffix("%")
        self.brand_strength.spin.setAccessibleName("LUT 强度百分比")
        self.brand_strength.slider.setAccessibleName("LUT 强度滑块")
        self.brand_strength.set_value(100)
        self.brand_strength.setToolTip("0% 显示当前显影底图，100% 显示完整的品牌风格。")
        self.luma, self.chroma = denoise_strength_fields(self.body, get_runtime_user_options())
        self.detail_check = QCheckBox("细节增强预设", self.body)
        self.detail_check.setAccessibleName("细节增强预设")
        self.detail_check.setToolTip("使用亮度 60%、彩噪 98% 的内置降噪并增强细节。取消勾选可对比同强度纯降噪。")
        self.detail_style = QComboBox(self.body)
        self.detail_style.setAccessibleName("细节增强方式")
        self.detail_style.addItem("自适应 · 保持明暗", ADAPTIVE_ID)
        self.detail_style.addItem("经典 · 锐化 90", PRESET_ID)
        self.detail_style.setMinimumWidth(0)
        self.detail_style.setToolTip("自适应仅在纹理和轮廓处锐化，额外抑制暗部平坦区噪声。经典沿用旧版明暗、对比度和锐化配方。")
        self.sharpen = ScalarEditor(0, 100, parent=self.body)
        self.sharpen.slider.setAccessibleName("自适应锐化滑块")
        self.sharpen.spin.setAccessibleName("自适应锐化数值")
        self.sharpen.set_value(DEFAULT_SHARPEN)
        self.sharpen.setToolTip("锐化 0 只关闭锐化，仍会抑制暗部平坦区的噪声。取消勾选细节增强预设可查看纯降噪。")
        self.preview_check = QCheckBox("预览外观", self.body)
        self.preview_check.setChecked(True)
        self.preview_check.setToolTip("取消勾选可查看原片。导出使用当前选择的处理参数。")
        self.import_button = QPushButton("导入 .cube…", self.body)
        self.import_button.setAccessibleName("导入本地品牌风格 LUT")
        self.import_button.setToolTip("选择适用于显影后 sRGB 图像的 .cube 文件，保存到个人 LUT 库。")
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
                             (self.luma.accessibleName(), self.luma), (self.chroma.accessibleName(), self.chroma),
                             ("机内外观", self.look), ("品牌风格 LUT", self.brand), ("LUT 强度", self.brand_strength),
                             ("导出格式", self.format), ("输出目录", self.directory)):
            field.setAccessibleName(title)
            field.setMinimumWidth(0)
            form.addRow(title, field)
            if field is self.chroma:
                form.addRow(self.detail_check, self.detail_style)
                form.addRow("自适应锐化", self.sharpen)
            if field is self.brand_strength:
                comparison = QHBoxLayout()
                comparison.setSpacing(4)
                comparison.addWidget(self.preview_check)
                comparison.addWidget(self.import_button)
                comparison.addStretch()
                form.addRow(comparison)
        self._form = form
        self._adobe = self.mode.model().item(self.mode.findData("acr"))
        self._adobe.setEnabled(False)

        actions = QHBoxLayout()
        self.cancel_button = QPushButton("取消", self.body)
        self.export_button = QPushButton("导出外观", self.body)
        actions.addWidget(self.export_button)
        actions.addWidget(self.cancel_button)
        body.addLayout(actions)
        self.status = QLabel(self.body)
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        self.status.setTextFormat(getattr(Qt, "TextFormat", Qt).PlainText)
        self.status.setTextInteractionFlags(getattr(Qt, "TextInteractionFlag", Qt).TextSelectableByMouse)
        body.addWidget(self.status)

        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.look.currentIndexChanged.connect(self._settings_changed)
        self.brand.currentIndexChanged.connect(self._brand_changed)
        self.brand.activated.connect(self._look_activated)
        self.import_button.clicked.connect(self._choose_lut)
        self.brand_strength.changed.connect(self._strength_changed)
        self.luma.valueChanged.connect(self._settings_changed)
        self.chroma.valueChanged.connect(self._settings_changed)
        self.detail_check.toggled.connect(self._detail_toggled)
        self.detail_style.currentIndexChanged.connect(self._settings_changed)
        self.sharpen.changed.connect(self._settings_changed)
        self.look.activated.connect(self._look_activated)
        self.external_field.textChanged.connect(self._settings_changed)
        self.raw_field.textEdited.connect(self._raw_edited)
        self.preview_check.toggled.connect(self._comparison_changed)
        self.cancel_button.clicked.connect(self._cancel)
        self.export_button.clicked.connect(self._export)
        self.hide()
        self._controls()

    def _row_visible(self, field, visible):
        label = self._form.labelForField(field)
        if label is not None:
            label.setVisible(visible)
        field.setVisible(visible)

    def _selection(self):
        mode, look = self.mode.currentData(), self.look.currentData()
        if not self.raw or not look:
            return None
        external = None
        if mode == "external":
            if not self.external_field.text().strip():
                return None
            external = input_path(self.external_field.text(), self.photo)
        strengths = (self.luma.value(), self.chroma.value()) if mode == "denoise" else None
        preset = self.detail_check.isChecked()
        sharpen = int(self.sharpen.value()) if preset and self.detail_style.currentData() == ADAPTIVE_ID else None
        return LookSelection(self.raw, look, mode, external, strengths, preset, self.brand.currentData(), sharpen)

    def _add_local_luts(self, labels):
        if not labels:
            return
        # 很长的下载文件名可以在列表内查看，不应把整个侧栏撑宽。
        self.brand.setSizeAdjustPolicy(getattr(QComboBox, "SizeAdjustPolicy", QComboBox).AdjustToMinimumContentsLengthWithIcon)
        self.brand.setMinimumContentsLength(16)
        for key, label in labels.items():
            if self.brand_labels.get(key) == label:
                continue
            self.brand_labels[key] = label
            index = self.brand.findData(key)
            if index < 0:
                index = self.brand.count()
                self.brand.addItem(label, key)
            else:
                self.brand.setItemText(index, label)
            self.brand.setItemData(index, label, getattr(Qt, "ItemDataRole", Qt).ToolTipRole)

    def _choose_lut(self):
        if self._import_job or self._closing:
            return
        origin = self._revision, self.brand.currentData()
        filename, _ = QFileDialog.getOpenFileName(self, "导入本地品牌风格 LUT", "", "Cube 色表 (*.cube *.CUBE)")
        if not filename or self._closing:
            return
        self._import_origin = origin
        self._import_job = EditWorker(partial(import_look_lut, filename), self)
        self._import_job.finished.connect(self._import_finished)
        self._controls()
        self._import_job.start()

    def _brand_changed(self):
        if self._import_job:
            # 导入期间即使切到别的风格再切回，仍以用户最后的选择为准。
            self._import_origin = None
        self._settings_changed()

    def _import_finished(self):
        job, self._import_job = self._import_job, None
        current = (self._revision, self.brand.currentData()) == self._import_origin
        if not self._closing and not job.stop_event.is_set():
            if job.error:
                if current:
                    self._message(f"LUT 导入失败：{job.error}")
            else:
                key, labels = job.value
                self._add_local_luts(labels)
                if current and key in labels and not self._suspended:
                    self._message(f"已导入 {labels[key]}")
                    if key == self.brand.currentData():
                        self._look_activated()
                    else:
                        self.brand.setCurrentIndex(self.brand.findData(key))
        job.deleteLater()
        self._controls()

    def _detail_toggled(self, enabled):
        if enabled:
            # 一次选择写入整套参数，只提交一次全幅预览。
            with (QSignalBlocker(self.mode), QSignalBlocker(self.look),
                  QSignalBlocker(self.luma), QSignalBlocker(self.chroma)):
                self.mode.setCurrentIndex(self.mode.findData("denoise"))
                self._update_source_looks()
                self.look.setCurrentIndex(self.look.findData(NO_LOOK))
                self.luma.setValue(DETAIL_STRENGTHS[0])
                self.chroma.setValue(DETAIL_STRENGTHS[1])
        with QSignalBlocker(self.preview_check):
            self.preview_check.setChecked(True)
        self._settings_changed()

    def _update_source_looks(self):
        mode = self.mode.currentData()
        with QSignalBlocker(self.look):
            if self.look.currentData() in (AS_SHOT, NO_LOOK):
                self.look.setCurrentIndex(self.look.findData(self._last_camera_look))
            for key in (AS_SHOT, NO_LOOK):
                index = self.look.findData(key)
                if index >= 0:
                    self.look.removeItem(index)
            if self.raw is not None:
                if mode == "denoise":
                    self.look.addItem("仅降噪（无外观）", NO_LOOK)
                elif not self.look.count() and mode in ("raw", "external"):
                    self.look.addItem(RAW_BASE_LABEL, NO_LOOK)
                if mode == "raw" and self._as_shot_available:
                    self.look.insertItem(0, AS_SHOT_LABEL, AS_SHOT)
                    self.look.setItemData(0, AS_SHOT_POLICY, getattr(Qt, "ItemDataRole", Qt).ToolTipRole)

    def _mode_changed(self):
        self._update_source_looks()
        self._settings_changed()

    def _controls(self):
        paired = self.photo is not None and self.photo.suffix.lower() != ".arw"
        show_options = not paired or self.raw is not None
        self._row_visible(self.raw_field, paired)
        for field in (self.mode, self.look, self.brand, self.brand_strength, self.preview_check, self.format, self.directory):
            self._row_visible(field, show_options)
        self._row_visible(self.external_field, self.mode.currentData() == "external" and not paired)
        for field in (self.luma, self.chroma):
            self._row_visible(field, show_options and self.mode.currentData() == "denoise")
        self.detail_check.setVisible(show_options)
        self.detail_style.setVisible(show_options and self.detail_check.isChecked())
        self._row_visible(self.sharpen, show_options and self.detail_check.isChecked()
                          and self.detail_style.currentData() == ADAPTIVE_ID)
        self.import_button.setVisible(show_options)
        only = self.mode.currentData() == "denoise" and self.look.currentData() == NO_LOOK and not self.brand.currentData()
        self.preview_check.setText("预览降噪" if only else "预览外观")
        self.export_button.setText("导出降噪成片" if only else "导出外观")
        self.export_button.setVisible(show_options)
        available = not (self._closing or self._suspended)
        exporting = self._want_export or self._action == "export"
        for field in (self.mode, self.look, self.brand, self.luma, self.chroma, self.detail_check,
                      self.detail_style, self.sharpen,
                      self.external_field, self.format, self.directory):
            field.setEnabled(available and not exporting and bool(self.raw))
        self.raw_field.setEnabled(available and not exporting)
        self.brand_strength.setEnabled(available and not exporting and bool(self.raw and self.brand.currentData()))
        self.import_button.setEnabled(available and not exporting and bool(self.raw) and self._import_job is None)
        self.import_button.setText("正在导入…" if self._import_job else "导入 .cube…")
        self.preview_check.setEnabled(available and bool(self.raw))
        self.export_button.setEnabled(available and not exporting and self._import_job is None and self._selection() is not None)
        self.cancel_button.setVisible(show_options and (self._action in ("render", "blend", "export") or exporting))
        self.cancel_button.setEnabled(available and bool(self._job) and not self._job.isInterruptionRequested())

    def _message(self, message="", tooltip=""):
        self.status.setText(message)
        self.status.setToolTip(tooltip or message)
        self.status.setVisible(bool(message))

    def _settings_changed(self):
        if self.detail_check.isChecked() and (self.mode.currentData() != "denoise" or self.look.currentData() != NO_LOOK
                or (self.luma.value(), self.chroma.value()) != DETAIL_STRENGTHS):
            with QSignalBlocker(self.detail_check):
                self.detail_check.setChecked(False)
        if self.look.currentData() and self.look.currentData() not in (AS_SHOT, NO_LOOK):
            self._last_camera_look = self.look.currentData()
        self._want_preview = self.preview_check.isChecked()
        key = self._selection()
        # 同一输入换外观时让在途的降噪完成一次。改换输入时立刻交出工作进程。
        if ((self._action == "render" and (not key or key.mode != self._job_key.mode or key.external != self._job_key.external))
                or (self._action == "blend" and key != self._job_key)):
            self._job.stop()
        self._message()
        self._controls()
        self._schedule()

    def _strength_changed(self, _value, committed):
        if self.brand.currentData() and self.preview_check.isChecked():
            self._want_preview = True
            # 拖动中保持第一个计时点，已有混合任务完成后直接读取最新百分比。
            if not self._job and (committed or not self._timer.isActive()):
                self._schedule()

    def _look_activated(self):
        # 再次选中拍摄时的外观也能显影，包括先前出错后的重试。
        result = self._results.get(self._selection())
        if (self.preview_check.isChecked() and not self._want_preview and not self._want_export
                and (not result or (result.base_only and self.brand_strength.value() > 0))):
            self._want_preview = True
            self._schedule()

    def _comparison_changed(self, enabled):
        self._want_preview = bool(enabled)
        if not enabled and self.photo:
            self.original_requested.emit(str(self.photo))
        self._schedule()

    def sync_comparison(self, enabled):
        """工具栏的调整前／后与组内复选框共用视口状态。"""
        if self.preview_check.isChecked() != enabled:
            with QSignalBlocker(self.preview_check):
                self.preview_check.setChecked(enabled)
            self._want_preview = enabled
            self._schedule()

    def set_target(self, source, viewport=""):
        photo = Path(source) if source and Path(source).suffix.lower() in (".arw", *EXTERNAL_SUFFIXES) else None
        if self._closing or (photo, viewport) == (self.photo, self._viewport):
            return
        if self.photo and self.raw:
            self._viewport_settings[self._viewport] = ViewportChoice(
                self.photo, self.raw_field.text(), self.external_field.text(),
                self.mode.currentData(), self.look.currentData(), self.preview_check.isChecked(),
                (self.luma.value(), self.chroma.value()), self._last_camera_look, self.detail_check.isChecked(),
                self._want_preview, self.brand.currentData(), int(self.brand_strength.value()),
                self.detail_style.currentData(), int(self.sharpen.value()))
        saved = self._viewport_settings.get(viewport)
        self._restoring = saved if saved and saved.photo == photo else None
        self._timer.stop()
        if self._job and self._action != "export":
            self._job.stop()
        self._revision += 1
        self._want_export = False
        self._want_preview = bool(self._restoring and self._restoring.pending_preview and self._restoring.preview)
        if photo != self.photo:
            self._clear_results()
        self.photo, self._viewport, self.raw = photo, viewport, None
        self._as_shot_available = False
        self.look.setToolTip("")
        if self._restoring:
            strengths = self._restoring.strengths
        else:
            opts = get_runtime_user_options()
            strengths = opts["denoise_strength"], opts["denoise_chroma_strength"]
        with QSignalBlocker(self.luma), QSignalBlocker(self.chroma), QSignalBlocker(self.detail_check):
            self.luma.setValue(strengths[0])
            self.chroma.setValue(strengths[1])
            self.detail_check.setChecked(bool(self._restoring and self._restoring.detail_preset))
        with QSignalBlocker(self.detail_style):
            style = self._restoring.detail_style if self._restoring else ADAPTIVE_ID
            self.detail_style.setCurrentIndex(self.detail_style.findData(style))
        self.sharpen.set_value(self._restoring.sharpen if self._restoring else DEFAULT_SHARPEN)
        with QSignalBlocker(self.brand):
            self.brand.setCurrentIndex(self.brand.findData(self._restoring.brand_lut if self._restoring else ""))
        self.brand_strength.set_value(self._restoring.brand_strength if self._restoring else 100)
        with QSignalBlocker(self.mode), QSignalBlocker(self.look), QSignalBlocker(self.external_field):
            self.look.clear()
            self.raw_field.setText(self._restoring.raw_path if self._restoring else "")
            self.external_field.clear()
            self.mode.setCurrentIndex(self.mode.findData("external" if photo and photo.suffix.lower() != ".arw" else "raw"))
        with QSignalBlocker(self.preview_check):
            self.preview_check.setChecked(self._restoring.preview if self._restoring else True)
        self._adobe.setEnabled(False)
        self._needs_catalogue = photo is not None
        self.setVisible(photo is not None)
        self._message()
        self._controls()
        self._schedule()

    def _clear_results(self):
        for result in self._results.values():
            if result.workspace not in (self._working_dir, self._working_base):
                result.workspace.cleanup()
        self._results.clear()
        if self._stage_dir and self._stage_dir is not self._working_stage:
            self._stage_dir.cleanup()
        self._stage_dir = None

    def _raw_edited(self):
        self._revision += 1
        if self._job:
            self._job.stop()
        self._restoring = None
        self._clear_results()
        self.raw = None
        self._as_shot_available = False
        self.look.setToolTip("")
        with QSignalBlocker(self.look), QSignalBlocker(self.detail_check):
            self.look.clear()
            self.detail_check.setChecked(False)
        self._needs_catalogue = True
        self._want_preview = self.preview_check.isChecked()
        self._controls()
        self._schedule()

    def _schedule(self):
        self._timer.stop()
        if self._suspended or self._closing or not self.photo:
            return
        if self._want_preview and self._selection() in self._results:
            self._drive()
        elif not self._job and (self._needs_catalogue or self._want_preview or self._want_export):
            if self.isVisible() or self._want_export:
                self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule()

    def _drive(self):
        if self._suspended or self._closing or not self.photo:
            return
        if self._needs_catalogue:
            if not self._job and self.isVisible():
                self._needs_catalogue = False
                self._start("catalogue", partial(read_choices, self.photo, self.raw_field.text().strip()),
                            "正在读取机内外观…")
            return
        key = self._selection()
        if not key or not (self._want_preview or self._want_export):
            return
        strength = int(self.brand_strength.value()) if key.brand_lut else 100
        result = self._results.get(key)
        if result and not result_is_current(Path(result.workspace.name)):
            del self._results[key]
            if result.workspace not in (self._working_dir, self._working_base):
                result.workspace.cleanup()
            self._want_preview = self.preview_check.isChecked()
            result = None
        if result and result.base_only and strength:
            # 0% 首次预览只有底图，首次调高后再缓存完整 LUT，后续拖动只混合。
            result = None
        if result:
            self._results.move_to_end(key)
            if self._want_preview and result.brand_strength != strength:
                if not self._job:
                    self._job_key, self._job_strength = key, strength
                    self._start("blend", partial(read_look_preview, brand_strength=strength),
                                f"正在预览 {strength}%…", workspace=result.workspace)
                return
            if key.look == AS_SHOT:
                label = AS_SHOT
                title = " · ".join(filter(None, (AS_SHOT_LABEL, result.detail)))
                if key.brand_lut:
                    title += f" {strength}%"
            elif key.look == NO_LOOK and key.mode != "denoise":
                label = title = RAW_BASE_LABEL
            elif key.look == NO_LOOK:
                if key.sharpen is not None:
                    label, title = ADAPTIVE_ID, f"内置降噪 · 自适应锐化 {key.sharpen}"
                elif key.detail_preset:
                    label, title = PRESET_ID, "内置降噪 · 经典细节增强"
                else:
                    label, title = NO_LOOK, "内置降噪"
            else:
                label = self.look.currentText().split()[0]
                title = f"外观 {label}"
            if key.brand_lut and key.look != AS_SHOT:
                title += f" · {self.brand_labels[key.brand_lut]} {strength}%"
            if self._want_preview:
                self._want_preview = False
                self.applied.emit(str(self.photo), key.brand_lut or label, result.image, strength)
                if self._action != "export":
                    self._message(f"{title} · {result.image.width()} × {result.image.height()}", result.detail)
            if self._want_export and not self._job:
                self._want_export = False
                self._start("export", partial(export_look, self.raw, label,
                            key.mode, self.format.currentData(), self.directory.text().strip(),
                            brand_lut=key.brand_lut, brand_strength=strength),
                            "正在导出…", workspace=result.workspace)
        elif not self._job and (self.isVisible() or self._want_export):
            if self._stage_dir is None:
                self._stage_dir = tempfile.TemporaryDirectory(prefix="superviewer-sony-stages-")
            self._job_key, self._job_strength = key, strength
            self._working_stage = self._stage_dir
            # 跨品牌优先复用最近的同一份底图，工作进程还会核对文件版本和显影参数。
            for previous in reversed(self._results):
                if previous._replace(brand_lut=key.brand_lut) == key:
                    self._working_base = self._results[previous].workspace
                    break
            if key.look == AS_SHOT:
                message = "正在读取拍摄时的机内成片…"
            elif key.look == NO_LOOK:
                message = "正在降噪…" if key.mode == "denoise" else "正在生成标准 RAW 底图…"
            else:
                message = f"正在显影 {self.look.currentText().split()[0]}…"
            self._start("render", partial(render_look, key.raw, key.look, key.mode, key.external,
                                          strengths=key.strengths, detail_preset=key.detail_preset, sharpen=key.sharpen,
                                          brand_lut=key.brand_lut,
                                          reuse_base=Path(self._working_base.name) if self._working_base else None,
                                          brand_strength=strength, stage_cache=Path(self._stage_dir.name)),
                        message)

    def _load_choices(self, info):
        self._add_local_luts(info.get("local_luts"))
        self.raw = info["raw"]
        self._as_shot_available = bool(info.get("as_shot"))
        if self._as_shot_available:
            self.look.setToolTip(AS_SHOT_POLICY)
        else:
            self.look.setToolTip(info.get("as_shot_unavailable", ""))
        if self.raw and self.photo.suffix.lower() != ".arw":
            self.raw_field.setText(str(self.raw))
        saved = self._restoring
        with QSignalBlocker(self.external_field), QSignalBlocker(self.mode), QSignalBlocker(self.look):
            self.external_field.setText(saved.external_path if saved else str(info["external"] or ""))
            self.look.clear()
            for key, label in info["looks"].items():
                self.look.addItem(label + (" · 拍摄时" if key == info.get("shot") else ""), key)
            self._adobe.setEnabled(bool(info.get("adobe")))
            self._adobe.setToolTip(info.get("adobe") or info.get("adobe_unavailable", "需要同名 ACR 和 XMP"))
            if saved and (saved.mode != "acr" or self._adobe.isEnabled()):
                self.mode.setCurrentIndex(self.mode.findData(saved.mode))
            elif self.mode.currentData() == "acr" and not self._adobe.isEnabled():
                fallback = "raw" if self.photo.suffix.lower() == ".arw" else "external"
                self.mode.setCurrentIndex(self.mode.findData(fallback))
            self._last_camera_look = (saved.last_camera_look if saved and saved.last_camera_look in info["looks"]
                                      else default_camera_look(info))
            self._update_source_looks()
            look = saved.look if saved and self.look.findData(saved.look) >= 0 else self._last_camera_look
            if look is None:
                look = NO_LOOK if self.look.findData(NO_LOOK) >= 0 else self.look.itemData(0)
            self.look.setCurrentIndex(self.look.findData(look))
            if look not in (AS_SHOT, NO_LOOK):
                self._last_camera_look = look
        self._restoring = None
        self._message(info.get("hint", ""))

    def _start(self, action, function, message, *, workspace=None):
        self._action = action
        self._working_dir = workspace or tempfile.TemporaryDirectory(prefix="superviewer-sony-")
        self._job_revision = self._revision
        self._job = EditWorker(partial(function, Path(self._working_dir.name)), self)
        self._job.finished.connect(self._finished)
        self._message(message)
        self._controls()
        self._job.start()

    def _cancel(self):
        self._want_export = self._want_preview = False
        self._timer.stop()
        if self._job:
            self._job.stop()
            self._message("正在取消…")
        self._controls()

    def _export(self):
        self._timer.stop()
        self._want_export = True
        self._controls()
        self._drive()

    def _finished(self):
        job, action, key = self._job, self._action, self._job_key
        workspace, stage = self._working_dir, self._working_stage
        base, self._working_base = self._working_base, None
        self._job = self._working_dir = self._working_stage = self._job_key = None
        self._action = ""
        current = not self._closing and self._revision == self._job_revision
        preview_job = action in ("render", "blend")
        selected = current and (not preview_job or self._selection() == key)
        if (current and preview_job and not (job.error or job.stop_event.is_set())
                and (action == "render" or key in self._results)):
            image, detail = job.value
            base_only = action == "render" and self._job_strength == 0
            self._results[key] = LookResult(workspace, image, detail, self._job_strength, base_only)
            self._results.move_to_end(key)
            # 两份完整成片供来回对照。超大画幅只留当前帧，限制常驻显示缓冲区。
            while len(self._results) > 1 and (len(self._results) > 2 or
                    sum(item.image.sizeInBytes() for item in self._results.values()) > 480 * 1024**2):
                self._results.popitem(last=False)[1].workspace.cleanup()
            # 连续移动时也显示新完成的帧；一旦松手，只允许最终百分比上屏。
            if (selected and self._want_preview and key.brand_lut and self.brand_strength.slider.isSliderDown()
                    and self._job_strength != int(self.brand_strength.value()) and result_is_current(Path(workspace.name))):
                self.applied.emit(str(self.photo), key.brand_lut, image, self._job_strength)
            if selected and not self._want_preview:
                title = self.brand_labels.get(key.brand_lut) or self.look.currentText().split(" · ")[0]
                self._message(f"{title}已就绪", detail)
        elif selected and (job.error or job.stop_event.is_set() and action != "export"):
            if job.error and not isinstance(job.error, ImageProcessingCancelled):
                if action == "blend":
                    self._results.pop(key, None)
                if preview_job and self._want_preview:
                    # 失败时撤下上一款 LUT，保留当前选择，修复色表后可原位重试。
                    self.original_requested.emit(str(self.photo))
                self._want_export = self._want_preview = False
                self._message(str(job.error))
            else:
                self._message("已取消")
        elif selected and action == "catalogue":
            self._load_choices(job.value)
        elif selected and action == "export":
            self._message(f"已导出 {job.value.name}", str(job.value))
        # 取消时异常回溯可能持有 RGB16 文件映射，Windows 需要先释放它才能清理工作目录。
        job.error = None
        if not any(item.workspace is workspace for item in self._results.values()):
            workspace.cleanup()
        if base and not any(item.workspace is base for item in self._results.values()):
            base.cleanup()
        if stage and stage is not self._stage_dir:
            stage.cleanup()
        job.deleteLater()
        self._controls()
        if self._want_export:
            self._drive()
        else:
            self._schedule()

    def cancel_pending_preview(self):
        self._want_preview = False
        if self._action in ("render", "blend") and not self._want_export:
            self._job.stop()

    def preview_pending(self):
        return self._want_preview

    def set_suspended(self, value):
        if self._suspended == bool(value):
            return
        self._suspended = bool(value)
        if value:
            self._timer.stop()
            self._want_preview = self._want_export = False
            if self._job and self._action != "export":
                self._needs_catalogue |= self._action == "catalogue"
                self._job.stop()
                self._revision += 1
        self._controls()
        self._schedule()

    def request_shutdown(self):
        self._closing = True
        self._timer.stop()
        if self._job:
            self._job.stop()
        if self._import_job:
            self._import_job.stop()
        self._clear_results()

    def shutdown(self, wait_timeout_ms=0):
        self.request_shutdown()
        if self._job and wait_timeout_ms:
            self._job.wait(wait_timeout_ms)
        if self._import_job and wait_timeout_ms:
            self._import_job.wait(wait_timeout_ms)
        return self._job is None and self._import_job is None
