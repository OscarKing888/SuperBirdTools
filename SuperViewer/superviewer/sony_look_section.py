"""调色页的降噪和外观分组，共用一套配方、预览和显影任务。"""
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
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QLineEdit,
                                  QPushButton, QSizePolicy, QVBoxLayout, QWidget)
except ImportError:
    from PyQt5.QtCore import Qt, QSignalBlocker, QTimer, pyqtSignal
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QLineEdit,
                                  QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from app_common.collapsible_section import CollapsibleSection
from app_common.photo_edit.brand_luts import BRAND_LUTS
from app_common.image_processing_types import ImageProcessingCancelled
from app_common.superviewer_user_options import get_runtime_user_options
from image_denoise.adaptive_detail import ADAPTIVE_ID, DEFAULT_SHARPEN
from image_denoise.detail_preset import PRESET_ID, STRENGTHS as DETAIL_STRENGTHS
from .denoise_strength_fields import denoise_strength_fields, strength_editor
from .fuji_style_picker import FujiStylePicker
from .photo_edit_controller import EditWorker
from .photo_edit_forms import add_brand_luts, add_heading, form_layout
from .sony_look_as_shot import AS_SHOT, AS_SHOT_LABEL, AS_SHOT_POLICY, is_heif
from .sony_look_controls import LookControls
from .sony_look_compare import LookComparison
from .sony_look_feedback import LookFeedback
from .sony_look_gallery import LookGallery
from .sony_look_live import LiveLUT
from .sony_style_catalog import effect_labels
from .sony_look_profile import PROFILE_KEY
from .sony_look_recipe import DEFAULT_LAYERS, LookLayers
from .sony_look_task import (EXTERNAL_SUFFIXES, import_look_lut, input_path, read_choices, read_local_styles,
                             read_look_preview, render_look, result_is_current)
from .sony_look_worker import NO_LOOK, RAW_BASE_LABEL, default_camera_look
from .sony_pp_controls import PPControls

MODES = {"raw": "关闭 · RAW 原片", "denoise": "内置降噪",
         "external": "外部降噪成片", "acr": "Adobe ACR 降噪"}


def _tab_stops(layout):
    # 两组控件分散创建。按表单行遍历到第一个可聚焦控件，复合输入框内部由 Qt 管理。
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget()
        if widget is not None and widget.focusPolicy() & getattr(Qt, "FocusPolicy", Qt).TabFocus:
            yield widget
        else:
            child = widget.layout() if widget is not None else item.layout()
            if child is not None:
                yield from _tab_stops(child)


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
    base_strength: int = 100


class LookSelection(NamedTuple):
    raw: Path
    look: str
    mode: str
    external: Path | None
    strengths: tuple[int, int] | None
    detail_preset: bool
    brand_lut: str
    sharpen: int | None
    layers: LookLayers = DEFAULT_LAYERS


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
    layers: LookLayers = DEFAULT_LAYERS
    recipe: str = ""
    fmt: str = "png"
    use_development: bool = False
    resume_on_edit: bool = False


class SonyLookSection(QWidget):
    applied = pyqtSignal(str, str, object, int)
    preview_pending_changed = pyqtSignal()
    denoised_ready = pyqtSignal(str, object)
    target_changing = pyqtSignal(str)
    original_requested = pyqtSignal(str)
    export_state_changed = pyqtSignal()
    export_message = pyqtSignal(str, str)
    overlay_changed = pyqtSignal(str, object)
    _partial_ready = pyqtSignal(int, object, int, object)

    def __init__(self, parent=None, *, export_format):
        super().__init__(parent)
        self.photo = self.raw = None
        self.use_development = False
        self._resume_on_edit = False
        self.format = export_format
        self.output_recorder = None
        self._viewport = ""
        self._revision = 0
        self._library_revision = self._catalogue_library_revision = 0
        self._needs_catalogue = self._closing = self._suspended = False
        self._job = self._working_dir = self._job_key = None
        self._working_base = None
        self._import_job = None
        self._helpers = {}
        self._leases = {}
        self._retired = set()
        self.viewport_provider = None
        self._partial_ready.connect(self._show_partial)
        self.brand_labels = {**BRAND_LUTS, **effect_labels()}
        self._job_strength = 100
        self._stage_dir = self._working_stage = None
        self._results = OrderedDict()
        self._viewport_settings = {}
        self._restoring = None
        self._last_camera_look = None
        self._as_shot_available = False
        self._action = ""
        self._reported_pending = None
        self._pending_export = None
        self._want_preview = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(140)
        self._timer.timeout.connect(self._drive)

        # 分组只负责显隐。显影配方、固定预览区和底部导出共用本页状态。
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        self.recipe_area = QWidget(self)
        self.denoise_group = CollapsibleSection("底图与降噪", self)
        self.lut_group = CollapsibleSection("风格与 LUT", self)
        self.output_area = QWidget(self)

        denoise, looks = self.denoise_group.body, self.lut_group.body
        self.mode = QComboBox(denoise)
        for key, label in MODES.items():
            self.mode.addItem(label, key)
        self.look = QComboBox(denoise)
        self.brand = QComboBox(looks)
        for selector in (self.mode, self.look, self.brand):
            selector.setSizeAdjustPolicy(getattr(QComboBox, "SizeAdjustPolicy", QComboBox).AdjustToContents)
            selector.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Minimum, selector.sizePolicy().verticalPolicy())
        self.brand.addItem("无", "")
        add_brand_luts(self.brand, grouped=True)
        if effect_labels():
            add_heading(self.brand, "内置滤镜")
            for key, label in effect_labels().items():
                self.brand.addItem(label, key)
        self.brand.setToolTip("选择富士胶片后可直接切换机型和批次。勾选「浏览风格」可预览当前照片。")
        self.brand_strength = strength_editor(looks, "LUT 强度", 100)
        self.brand_strength.setToolTip("0% 显示当前显影底图，100% 显示完整的品牌风格。")
        self.luma, self.chroma = denoise_strength_fields(denoise, get_runtime_user_options())
        self.detail_check = QCheckBox("细节增强", denoise)
        self.detail_check.setAccessibleName("细节增强")
        self.detail_check.setToolTip("从 RAW 勾选时自动开启内置降噪，亮度 60% / 彩噪 98%。自适应模式可以独立调节，取消勾选可对比同强度纯降噪。")
        self.detail_style = QComboBox(denoise)
        self.detail_style.setAccessibleName("细节增强方式")
        self.detail_style.addItem("自适应 · 保持明暗", ADAPTIVE_ID)
        self.detail_style.addItem("经典 · 锐化 90", PRESET_ID)
        self.detail_style.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Minimum,
                                        self.detail_style.sizePolicy().verticalPolicy())
        self.detail_style.setMinimumWidth(0)
        self.detail_style.setToolTip("自适应仅在纹理和轮廓处锐化，额外抑制暗部平坦区噪声。经典沿用旧版明暗、对比度和锐化配方。")
        self.sharpen = strength_editor(denoise, "自适应锐化", DEFAULT_SHARPEN, percent=False)
        self.sharpen.spin.setMinimumWidth(self.brand_strength.spin.minimumWidth())
        self.sharpen.setToolTip("锐化 0 只关闭锐化，仍会抑制暗部平坦区的噪声。取消勾选细节增强预设可查看纯降噪。")
        self.preview_check = QCheckBox("预览外观", self.output_area)
        self.preview_check.setChecked(True)
        self.preview_check.setToolTip("预览底图、降噪、PP 和风格的合成效果。取消勾选可对照原片，导出仍使用当前设置。")
        self.import_button = QPushButton("导入 .cube…", looks)
        self.import_button.setAccessibleName("导入本地品牌风格 LUT")
        self.import_button.setToolTip("选择适用于显影后 sRGB 图像的 .cube 文件，保存到个人 LUT 库。")
        self.raw_field = LocalPathEdit(denoise)
        self.raw_field.setPlaceholderText("拖入 ARW 或粘贴路径")
        self.external_field = LocalPathEdit(denoise)
        self.external_field.setPlaceholderText("拖入成片或粘贴路径")
        self.extra = LookControls(self)
        self.pp = PPControls(self)
        self.extra.xmp.toggled.connect(self.pp.xmp_row.setVisible)
        self._layout_controls()
        self.lut_live = LiveLUT(self)
        self._adobe = self.mode.model().item(self.mode.findData("acr"))
        self._adobe.setEnabled(False)
        self.feedback = LookFeedback(self)
        self.status, self.cancel_button = self.feedback.status, self.feedback.cancel
        self.groups = (self.denoise_group, self.pp.group, self.lut_group)
        for widget in (self.feedback, self.recipe_area, *self.groups):
            body.addWidget(widget)
        stops = list(_tab_stops(body))
        for current, following in zip(stops, stops[1:]):
            QWidget.setTabOrder(current, following)

        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.look.currentIndexChanged.connect(self._settings_changed)
        self.brand.currentIndexChanged.connect(self._brand_changed)
        self.brand.activated.connect(self._look_activated)
        self.import_button.clicked.connect(self._choose_lut)
        self.brand_strength.changed.connect(self._strength_changed)
        self.luma.changed.connect(self._settings_changed)
        self.chroma.changed.connect(self._settings_changed)
        self.detail_check.toggled.connect(self._detail_toggled)
        self.detail_style.currentIndexChanged.connect(self._style_changed)
        self.format.currentIndexChanged.connect(self.extra.mark_custom)
        self.sharpen.changed.connect(self._settings_changed)
        self.look.activated.connect(self._look_activated)
        self.external_field.textChanged.connect(self._settings_changed)
        self.raw_field.textEdited.connect(self._raw_edited)
        self.preview_check.toggled.connect(self._comparison_changed)
        self.cancel_button.clicked.connect(self._cancel)
        self.hide()
        self._controls()

    def _layout_controls(self):
        extra = self.extra
        recipe = form_layout(self.recipe_area)
        denoise = form_layout(self.denoise_group.body)
        looks = form_layout(self.lut_group.body)
        output = form_layout(self.output_area)
        for form in (recipe, denoise, looks, output):
            form.setHorizontalSpacing(4)

        def field(form, label, control):
            control.setAccessibleName(label)
            control.setMinimumWidth(0)
            form.addRow(label, control)

        recipe.addRow("显影配方", extra.recipe_row)
        recipe.addRow(extra.editor)
        recipe.addRow(self.pp.xmp_row)

        field(denoise, "配对原片", self.raw_field)
        field(denoise, "降噪方式", self.mode)
        self.mode.setToolTip("关闭使用 RAW 原片。内置降噪在本次显影中计算，外部成片与 ACR 使用已有文件。")
        field(denoise, "降噪成片", self.external_field)
        field(denoise, "机内外观", self.look)
        denoise.addRow(extra.tools)
        denoise.addRow(self.luma.accessibleName(), self.luma)
        denoise.addRow(self.chroma.accessibleName(), self.chroma)
        denoise.addRow(self.detail_check, self.detail_style)
        denoise.addRow("自适应锐化", self.sharpen)
        denoise.addRow(extra.subject)
        denoise.addRow("背景降噪", extra.background)
        denoise.addRow(extra.mask_row)
        denoise.addRow("磁盘缓存", extra.cache_row)

        field(looks, "风格", self.brand)
        self.fuji = FujiStylePicker(self, looks)
        looks.addRow("强度", self.brand_strength)
        looks.addRow(extra.switches)
        self.gallery = LookGallery(self)
        looks.addRow(self.gallery)
        looks.addRow("色彩强度", extra.color)
        looks.addRow("明暗强度", extra.light)
        looks.addRow(extra.protection)
        looks.addRow("基础校色", extra.base)
        looks.addRow("校色强度", extra.base_strength)
        looks.addRow(extra.import_base)
        looks.addRow(extra.layer_button)

        extra.preview_row.layout().addWidget(self.pp.compare)
        output.addRow(extra.preview_row)
        self.comparison = LookComparison(self, output)

    @staticmethod
    def _row_visible(field, visible):
        # 标签跟随控件所在的表单，不能通过分组是否展开推断业务可见性。
        form = field.parentWidget().layout()
        label = form.labelForField(field) if isinstance(form, QFormLayout) else None
        if label is not None:
            label.setVisible(visible)
        field.setVisible(visible)

    def _denoise_strengths(self):
        # ScalarEditor 也支持小数，显影命令、缓存键和配方都使用整数百分比。
        return int(self.luma.value()), int(self.chroma.value())

    def _selection(self):
        mode, look = self.mode.currentData(), self.look.currentData()
        if not self.raw or not look:
            return None
        external = None
        if mode == "external":
            if not self.external_field.text().strip():
                return None
            external = input_path(self.external_field.text(), self.photo)
        strengths = self._denoise_strengths() if mode == "denoise" else None
        preset = self.detail_check.isChecked()
        sharpen = int(self.sharpen.value()) if preset and self.detail_style.currentData() == ADAPTIVE_ID else None
        return LookSelection(self.raw, look, mode, external, strengths, preset, self.brand.currentData(), sharpen,
                             self.extra.layer_values())

    def _add_local_luts(self, labels, titles=None):
        if labels is None:
            return
        # 只有带标题的整库快照可以移除旧条目。增量通知不能冲掉刚导入的 LUT。
        if titles is None:
            labels = {**self.fuji.labels, **labels}
        if labels == self.fuji.labels:
            self.fuji.reload(labels, titles)
            return
        for key in self.fuji.labels.keys() - labels.keys():
            self.brand_labels.pop(key, None)
            with QSignalBlocker(self.extra.base):
                index = self.extra.base.findData(key)
                if index >= 0:
                    if self.extra.base.currentData() == key:
                        self.extra.base.setCurrentIndex(0)
                    self.extra.base.removeItem(index)
        self.brand_labels.update(labels)
        self.extra.add_local(labels)
        self.fuji.reload(labels, titles)

    def refresh_capture_library(self):
        """采集窗口入库后只更新风格目录，当前底图、配方和视口保持不变。"""
        revision = self._library_revision

        def apply(result):
            if revision == self._library_revision:
                self._library_revision += 1
                self._add_local_luts(*result)
                self._controls()
                self.gallery.refresh()

        if self.photo and not self._needs_catalogue:
            self.background("capture-library", read_local_styles, apply)

    def _choose_lut(self, *, base=False):
        if self._import_job or self._closing:
            return
        box = self.extra.base if base else self.brand
        origin = self._revision, box.currentData()
        title = "导入基础色彩配置" if base else "导入本地品牌风格 LUT"
        filename, _ = QFileDialog.getOpenFileName(self, title, "", "Cube 色表 (*.cube *.CUBE)")
        if not filename or self._closing:
            return
        self._import_origin = origin
        self._import_target = box
        self._import_job = EditWorker(partial(import_look_lut, filename), self)
        self._import_job.finished.connect(self._import_finished)
        self._controls()
        self._import_job.start()

    def _brand_changed(self):
        if self._import_job and self._import_target is self.brand:
            # 导入期间即使切到别的风格再切回，仍以用户最后的选择为准。
            self._import_origin = None
        self._settings_changed()

    def _import_finished(self):
        job, self._import_job = self._import_job, None
        box = self._import_target
        current = (self._revision, box.currentData()) == self._import_origin
        if not self._closing and not job.stop_event.is_set():
            if job.error:
                if current:
                    self._message(f"LUT 导入失败：{job.error}")
            else:
                key, labels, titles = job.value
                self._library_revision += 1
                self._add_local_luts(labels, titles)
                self.gallery.refresh()
                if current and key in labels and not self._suspended:
                    self._message(f"已导入 {labels[key]}")
                    if key == box.currentData():
                        self._look_activated()
                    elif box is self.brand:
                        self.fuji.select(key)
                    else:
                        box.setCurrentIndex(box.findData(key))
        job.deleteLater()
        self._controls()

    def _detail_toggled(self, enabled):
        if enabled:
            # 一次选择写入整套参数，只提交一次全幅预览。
            reset = self.mode.currentData() != "denoise" or self.detail_style.currentData() == PRESET_ID
            with QSignalBlocker(self.mode), QSignalBlocker(self.look):
                self.mode.setCurrentIndex(self.mode.findData("denoise"))
                self._update_source_looks()
                self.look.setCurrentIndex(self.look.findData(NO_LOOK))
                if reset:
                    self.luma.set_value(DETAIL_STRENGTHS[0])
                    self.chroma.set_value(DETAIL_STRENGTHS[1])
        with QSignalBlocker(self.preview_check):
            self.preview_check.setChecked(True)
        self._settings_changed()

    def _style_changed(self):
        if self.detail_check.isChecked() and self.detail_style.currentData() == PRESET_ID:
            self.luma.set_value(DETAIL_STRENGTHS[0])
            self.chroma.set_value(DETAIL_STRENGTHS[1])
        self._settings_changed()

    def _update_source_looks(self):
        mode = self.mode.currentData()
        with QSignalBlocker(self.look):
            if mode == "heif":
                self.look.clear()
                self.look.addItem(f"当前 {self.photo.suffix[1:].upper()} · 按拍摄时", AS_SHOT)
                return
            if self.look.currentData() in (AS_SHOT, NO_LOOK):
                self.look.setCurrentIndex(self.look.findData(self._last_camera_look))
            for key in (AS_SHOT, NO_LOOK):
                index = self.look.findData(key)
                if index >= 0:
                    self.look.removeItem(index)
            if self.raw is not None:
                if mode == "denoise":
                    # 关闭机内外观时仍可叠加基础校色和品牌 LUT。
                    self.look.addItem("无机内外观", NO_LOOK)
                elif (not self.look.count() and mode in ("raw", "external")
                      or mode == "raw" and self.extra.base.findData(PROFILE_KEY) >= 0):
                    self.look.addItem(RAW_BASE_LABEL, NO_LOOK)
                if mode == "raw" and self._as_shot_available:
                    self.look.insertItem(0, AS_SHOT_LABEL, AS_SHOT)
                    self.look.setItemData(0, AS_SHOT_POLICY, getattr(Qt, "ItemDataRole", Qt).ToolTipRole)

    def _mode_changed(self):
        previous = self.look.currentData()
        self._update_source_looks()
        # 标准显影和降噪之间切换，避免隐式套回上一个机内外观。
        if ((previous == NO_LOOK and self.look.findData(NO_LOOK) >= 0)
                or self.extra.base.currentData() == PROFILE_KEY and self.mode.currentData() in ("raw", "denoise")):
            with QSignalBlocker(self.look):
                self.look.setCurrentIndex(self.look.findData(NO_LOOK))
        self._settings_changed()

    def _controls(self):
        direct = self.mode.currentData() == "heif"
        paired = self.photo is not None and not direct and self.photo.suffix.lower() != ".arw"
        show_options = not paired or self.raw is not None
        self.recipe_area.setVisible(show_options)
        self.denoise_group.setVisible(not direct)
        self.pp.group.setVisible(show_options)
        self.lut_group.setVisible(show_options)
        self.feedback.setVisible(self.photo is not None)
        self.output_area.setVisible(show_options)
        self._row_visible(self.look, show_options and not direct)
        self._row_visible(self.raw_field, paired)
        self._row_visible(self.mode, show_options)
        self._row_visible(self.external_field, show_options and self.mode.currentData() == "external" and not paired)
        for field in (self.luma, self.chroma):
            self._row_visible(field, show_options and self.mode.currentData() == "denoise")
        self.detail_check.setVisible(show_options)
        self.detail_style.setVisible(show_options and self.detail_check.isChecked())
        self._row_visible(self.sharpen, show_options and self.detail_check.isChecked()
                          and self.detail_style.currentData() == ADAPTIVE_ID)
        if self.mode.currentData() == "denoise":
            styled = (self.look.currentData() != NO_LOOK or self.brand.currentData() or self.extra.base.currentData()
                      or self.extra.layer_values().active_pp)
            self.preview_check.setText("预览降噪与外观" if styled else "预览降噪")
        else:
            self.preview_check.setText("预览效果")
        available = not (self._closing or self._suspended)
        exporting = self.exporting
        self.extra.visibility(show_options, available and not exporting and bool(self.raw),
                              self.detail_check.isChecked() and self.detail_style.currentData() == ADAPTIVE_ID)
        self.pp.sync(available and not exporting and bool(self.raw))
        self.look.setEnabled(available and not exporting and bool(self.raw) and not direct)
        for field in (self.mode, self.brand, self.luma, self.chroma, self.detail_check,
                      self.detail_style, self.sharpen,
                      self.external_field):
            field.setEnabled(available and not exporting and bool(self.raw))
        self.raw_field.setEnabled(available and not exporting)
        self.fuji.sync(self.brand.isEnabled())
        self.brand_strength.setEnabled(available and not exporting and bool(self.raw and self.brand.currentData()))
        self.import_button.setEnabled(available and not exporting and bool(self.raw) and self._import_job is None)
        self.import_button.setText("正在导入…" if self._import_job else "导入 .cube…")
        self.preview_check.setEnabled(available and bool(self.raw))
        self.cancel_button.setVisible(show_options and not exporting and self._action in ("render", "blend"))
        self.cancel_button.setEnabled(available and bool(self._job) and not self._job.isInterruptionRequested())
        self.export_state_changed.emit()

    def _message(self, message="", tooltip=""):
        self.status.setText(message)
        self.status.setToolTip(tooltip if tooltip and message in tooltip else "\n".join(filter(None, (message, tooltip))))
        self.status.setVisible(bool(message))

    def _stop_helpers(self, kind=None):
        if not kind:
            self.lut_live.cancel()
            self.pp.live.timer.stop()
        for job, (task, _, _) in self._helpers.items():
            if not kind or task == kind:
                job.stop()

    def _dispose(self, workspace):
        # 图像文件可能正被对比或风格预览读取。Windows 需等最后一个读取者退出后清理。
        if any(workspace in leases for leases in self._leases.values()):
            self._retired.add(workspace)
        else:
            self._retired.discard(workspace)
            workspace.cleanup()

    def retain_resources(self, owner, resources=()):
        """更新一位读取者的租用关系。先保留新引用，再尝试回收旧目录。"""
        previous = self._leases.pop(owner, ())
        if resources:
            self._leases[owner] = resources
        for resource in previous:
            if resource in self._retired:
                self._dispose(resource)

    def background(self, kind, function, callback, *, resources=()):
        if self._closing or self._suspended:
            return
        self._stop_helpers(kind)
        job = EditWorker(function, self)
        self._helpers[job] = (kind, self._revision, callback)
        self._leases[job] = resources
        job.finished.connect(self._helper_finished)
        job.start()

    def _helper_finished(self):
        job = self.sender()
        kind, revision, callback = self._helpers.pop(job)
        if not (self._closing or self._suspended or job.stop_event.is_set()) and revision == self._revision:
            if job.error:
                self._message(str(job.error))
                if kind == "pp-compare":
                    self.pp.dialog.status.setText(str(job.error))
            else:
                callback(job.value)
        if kind == "pp-save" and not self._closing:
            self._controls()
        job.error = None
        self.retain_resources(job)
        job.deleteLater()

    def clear_cache(self, size):
        from image_denoise.stage_cache import PredictionCache

        def complete(remaining):
            if not size and remaining:
                self._message("部分缓存正在使用，任务完成后可再次清除")
            else:
                self._message(f"降噪缓存上限 {size} GB" if size else "已清除跨照片降噪缓存")

        self.background("cache", lambda stop: PredictionCache(size, cancelled=stop).trim(), complete)

    def recommend_settings(self):
        from .sony_look_task import read_recommendation
        from .sony_look_recipe import LookRecipe
        raw = self.raw
        if not raw:
            return
        self._message("正在测量暗部噪声和纹理…")

        def complete(result):
            if self.exporting:
                return
            self.extra.mark_custom()
            self.extra.apply(LookRecipe(luma=result["luma"], chroma=result["chroma"], sharpen=result["sharpen"],
                                       layers=self.extra.layer_values(), brand=self.brand.currentData(),
                                       strength=int(self.brand_strength.value()), fmt=self.format.currentData()))
            self._message(result["description"])
            self.extra.recommend.setToolTip(result["description"])

        self.background("recommend", partial(read_recommendation, raw), complete)

    def _show_partial(self, revision, key, strength, patch):
        if (not self._closing and not self._suspended and self._want_preview and self._action == "render"
                and self._job_key == key == self._selection() and self._revision == revision
                and (not key.brand_lut or strength == self.brand_strength.value())):
            self.lut_live.cancel()
            self.overlay_changed.emit(str(self.photo), {"partial": patch, "denoise": True})

    def _begin_edit(self):
        self.use_development = True
        # 手动切到其它来源只影响当前查看。明确关闭面板预览时仍允许对照原片调参。
        if self._resume_on_edit:
            with QSignalBlocker(self.preview_check):
                self.preview_check.setChecked(True)
            self._resume_on_edit = False

    def _settings_changed(self, *_, from_recipe=False, interactive_pp=False):
        self._begin_edit()
        if not interactive_pp:
            self.pp.live.cancel()
        self._stop_helpers("pp-load")
        if self.pp.dialog:
            self.pp.dialog.pending()
        self.gallery.cancel_hover()
        self.comparison.clear(keep_overlay=interactive_pp and self.pp.live.showing)
        self._stop_helpers("recommend")
        if not from_recipe:
            self.extra.mark_custom()
        if self.extra.base.currentData() == PROFILE_KEY and (
                self.look.currentData() != NO_LOOK or self.mode.currentData() not in ("raw", "denoise")):
            with QSignalBlocker(self.extra.base):
                self.extra.base.setCurrentIndex(0)
        if self.detail_check.isChecked() and (self.mode.currentData() != "denoise" or self.look.currentData() != NO_LOOK
                or self.detail_style.currentData() == PRESET_ID and self._denoise_strengths() != DETAIL_STRENGTHS):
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
        self._message(self._pending_label() if self._want_preview else "")
        self._controls()
        self.gallery.sync_selection()
        self._schedule()

    def source_label(self):
        mode = self.mode.currentData()
        if mode == "raw":
            return AS_SHOT_LABEL if self.look.currentData() == AS_SHOT else "RAW 显影"
        return self.mode.currentText()

    def _pending_label(self):
        parts = []
        if self.mode.currentData() == "denoise":
            luma, chroma = self._denoise_strengths()
            parts.append(f"亮度 {luma}% · 彩噪 {chroma}%")
        if self.look.currentData() not in (None, NO_LOOK, AS_SHOT):
            parts.append(self.look.currentText())
        if self.extra.base.currentData():
            parts.append(self.extra.base.currentText())
        if self.pp.value and self.pp.value.active:
            parts.append(f"PP {self.pp.value.label}")
        if self.brand.currentData():
            parts.append(f"{self.brand_labels[self.brand.currentData()]} {int(self.brand_strength.value())}%")
        return " · ".join(filter(None, parts)) or self.source_label()

    def _strength_changed(self, _value, committed):
        self._begin_edit()
        self.pp.live.cancel()
        self._stop_helpers("pp-load")
        self.pp.sync(bool(self.raw) and not self._suspended and not self._closing)
        if self.pp.dialog:
            self.pp.dialog.pending()
        self.gallery.cancel_hover()
        self.comparison.clear()
        self._stop_helpers("recommend")
        self.extra.mark_custom()
        if self.brand.currentData() and self.preview_check.isChecked():
            self._want_preview = True
            self._message(self._pending_label())
            # 拖动中保持第一个计时点，已有混合任务完成后直接读取最新百分比。
            if not self._job and (committed or not self._timer.isActive()):
                self._schedule()
            else:
                self.lut_live.request()

    def current_result(self):
        return self._results.get(self._selection())

    def _look_activated(self):
        resume = self._resume_on_edit
        self._begin_edit()
        # 再次选中拍摄时的外观也能显影，包括先前出错后的重试。
        result = self.current_result()
        if (self.preview_check.isChecked() and not self._want_preview and not self._pending_export
                and (resume or not result or (result.base_only and self.brand_strength.value() > 0))):
            self._want_preview = True
            self._schedule()

    def _comparison_changed(self, enabled):
        self._resume_on_edit = False
        if enabled:
            self.use_development = True
        self.comparison.clear()
        self._want_preview = bool(enabled)
        self._controls()
        if not enabled and self.photo:
            self.pp.close_comparison()
            self.original_requested.emit(str(self.photo))
        self._schedule()

    def sync_comparison(self, enabled):
        """工具栏的调整前／后与组内复选框共用视口状态。"""
        self._resume_on_edit = False
        if self.preview_check.isChecked() != enabled:
            self.comparison.clear()
            with QSignalBlocker(self.preview_check):
                self.preview_check.setChecked(enabled)
            if not enabled:
                self.pp.close_comparison()
            self._controls()
            self._want_preview = enabled
            self._schedule()

    def set_target(self, source, viewport=""):
        direct = is_heif(source)
        photo = Path(source) if source and (direct or Path(source).suffix.lower() in (".arw", *EXTERNAL_SUFFIXES)) else None
        if self._closing or (photo, viewport) == (self.photo, self._viewport):
            return
        self.target_changing.emit(str(photo or ""))
        self.pp.close_comparison()
        if self.photo and self.raw:
            self._viewport_settings[self._viewport] = ViewportChoice(
                self.photo, self.raw_field.text(), self.external_field.text(),
                self.mode.currentData(), self.look.currentData(), self.preview_check.isChecked(),
                self._denoise_strengths(), self._last_camera_look, self.detail_check.isChecked(),
                self._want_preview, self.brand.currentData(), int(self.brand_strength.value()),
                self.detail_style.currentData(), int(self.sharpen.value()), self.extra.layer_values(False),
                self.extra.recipe.currentData(), self.format.currentData(), self.use_development, self._resume_on_edit)
        saved = self._viewport_settings.get(viewport)
        self.extra.gallery_toggle.setChecked(False)
        self.comparison.clear(reset=True)
        self._restoring = saved if saved and saved.photo == photo else None
        self._resume_on_edit = bool(self._restoring and self._restoring.resume_on_edit)
        self.feedback.stop()
        self._timer.stop()
        self._stop_helpers()
        self.extra.editor.hide()
        self.extra.restore(self._restoring.layers if self._restoring else DEFAULT_LAYERS)
        if self._job and self._action != "export":
            self._job.stop()
        self._revision += 1
        self._pending_export = None
        self._want_preview = bool(self._restoring and self._restoring.pending_preview and self._restoring.preview)
        if photo != self.photo:
            self._clear_results()
        self.photo, self._viewport, self.raw = photo, viewport, None
        self._as_shot_available = False
        self.look.setToolTip("")
        self.use_development = bool(self._restoring and self._restoring.use_development)
        self.comparison.choice.setItemText(0, "当前成片 · 未调色" if direct else "原片 · 标准 RAW")
        self.comparison.choice.model().item(self.comparison.choice.findData("pure")).setEnabled(not direct)
        if self._restoring:
            strengths = self._restoring.strengths
        else:
            opts = get_runtime_user_options()
            strengths = opts["denoise_strength"], opts["denoise_chroma_strength"]
        self.luma.set_value(strengths[0])
        self.chroma.set_value(strengths[1])
        with QSignalBlocker(self.detail_check):
            self.detail_check.setChecked(bool(self._restoring and self._restoring.detail_preset))
        with QSignalBlocker(self.detail_style):
            style = self._restoring.detail_style if self._restoring else ADAPTIVE_ID
            self.detail_style.setCurrentIndex(self.detail_style.findData(style))
        self.sharpen.set_value(self._restoring.sharpen if self._restoring else DEFAULT_SHARPEN)
        with QSignalBlocker(self.brand):
            self.fuji.select(self._restoring.brand_lut if self._restoring else "")
        self.brand_strength.set_value(self._restoring.brand_strength if self._restoring else 100)
        with QSignalBlocker(self.mode), QSignalBlocker(self.look), QSignalBlocker(self.external_field):
            self.look.clear()
            self.raw_field.setText(self._restoring.raw_path if self._restoring else "")
            self.external_field.clear()
            heif = self.mode.findData("heif")
            if direct:
                if heif < 0:
                    self.mode.addItem("当前 HEIF 成片", "heif")
                self.mode.setCurrentIndex(self.mode.findData("heif"))
            else:
                if heif >= 0:
                    self.mode.removeItem(heif)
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
                self._dispose(result.workspace)
        self._results.clear()
        if self._stage_dir and self._stage_dir is not self._working_stage:
            self._dispose(self._stage_dir)
        self._stage_dir = None

    def _raw_edited(self):
        self.use_development = True
        self.pp.close_comparison()
        self.pp.restore(None)
        self.comparison.clear(reset=True)
        self._stop_helpers()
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
        self._notify_pending()
        self.lut_live.request()
        self._timer.stop()
        if self._suspended or self._closing or not self.photo:
            return
        if self._want_preview and self._selection() in self._results:
            self._drive()
        elif not self._job and (self._needs_catalogue or self._want_preview or self._pending_export):
            if self.isVisible() or self._pending_export:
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
                self._catalogue_library_revision = self._library_revision
                self._start("catalogue", partial(read_choices, self.photo, self.raw_field.text().strip()),
                            "正在读取机内外观…")
            return
        key = self._selection()
        if not key or not (self._want_preview or self._pending_export):
            return
        strength = int(self.brand_strength.value()) if key.brand_lut else 100
        result = self._results.get(key)
        if result and not result_is_current(Path(result.workspace.name)):
            del self._results[key]
            if result.workspace not in (self._working_dir, self._working_base):
                self._dispose(result.workspace)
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
            if key.layers.base_lut:
                title += f" · 基础校色 {key.layers.base_strength}%"
            if key.layers.active_pp or key.layers.needs_mask:
                title = result.detail
                if key.brand_lut:
                    title += f" {strength}%"
            if self._want_preview:
                self._want_preview = False
                if self._action in ("render", "blend"):
                    # 切回已有全图时，旧任务只供缓存，不再显示它的进度或取消按钮。
                    self.feedback.stop()
                self.lut_live.cancel()
                self.pp.live.cancel()
                self.applied.emit(str(self.photo), key.brand_lut or label, result.image, strength)
                self._notify_pending()
                if self._action != "export":
                    display = title
                    if key.brand_lut:
                        display = f"{self.brand_labels[key.brand_lut]} {strength}%"
                        if key.layers.active_pp:
                            display = f"PP {key.layers.pp.label} → {display}"
                    self._message(f"{display} · {result.image.width()} × {result.image.height()}",
                                  result.detail or title)
                self.comparison.changed()
                self.gallery.refresh()
                if self.pp.dialog:
                    self.pp.dialog.refresh()
            if self._pending_export and not self._job:
                plan, self._pending_export = self._pending_export, None
                recorder = self.output_recorder

                def publish(_folder, cancelled):
                    target = plan.publish(plan.state.source, cancelled, workspace=result.workspace,
                                          raw=key.raw, label=label)
                    if recorder and plan.pure_denoise and target.is_file() and target.with_suffix(".xmp").is_file():
                        recorder(key.raw, target, notify=True)
                    return target
                self._start("export", publish, "正在导出…", workspace=result.workspace)
        elif not self._job and (self.isVisible() or self._pending_export):
            if self._stage_dir is None:
                self._stage_dir = tempfile.TemporaryDirectory(prefix="superviewer-sony-stages-")
            self._job_key, self._job_strength = key, strength
            self._working_stage = self._stage_dir
            # 先找 PP 也相同的品牌前底图，其次复用 PP 前的基础校色。进程会再次核对输入签名。
            for previous in reversed(self._results):
                if (previous._replace(brand_lut=key.brand_lut, layers=key.layers) == key
                        and previous.layers.needs_mask == key.layers.needs_mask
                        and previous.layers.refine == key.layers.refine
                        and previous.layers.before_pp() == key.layers.before_pp()):
                    if previous.layers.before_brand() == key.layers.before_brand():
                        self._working_base = self._results[previous].workspace
                        break
                    if self._working_base is None:
                        self._working_base = self._results[previous].workspace
            if key.look == AS_SHOT:
                message = "正在读取拍摄时的机内成片…"
            elif key.look == NO_LOOK:
                message = "正在降噪…" if key.mode == "denoise" else "正在生成标准 RAW 底图…"
            else:
                message = f"正在显影 {self.look.currentText().split()[0]}…"
            extra_args = {}
            if key.layers != DEFAULT_LAYERS:
                extra_args["layers"] = key.layers
            if key.mode == "denoise" and self.extra.capacity.currentData():
                extra_args["cache_gb"] = self.extra.capacity.currentData()
            if self.viewport_provider and key.mode == "denoise" and key.look == NO_LOOK and self._want_preview:
                viewport = self.viewport_provider(str(self.photo))
                if viewport:
                    extra_args.update(viewport=viewport, partial_ready=partial(
                        self._partial_ready.emit, self._revision, key, strength))
            self._start("render", partial(render_look, key.raw, key.look, key.mode, key.external,
                                          strengths=key.strengths, detail_preset=key.detail_preset, sharpen=key.sharpen,
                                          brand_lut=key.brand_lut,
                                          reuse_base=Path(self._working_base.name) if self._working_base else None,
                                          brand_strength=strength, stage_cache=Path(self._stage_dir.name), **extra_args),
                        message)

    def _load_choices(self, info):
        self.extra.set_profile(bool(info.get("base_profile")))
        self.extra.reload()
        if self._catalogue_library_revision == self._library_revision:
            self._add_local_luts(info.get("local_luts"), info.get("local_titles"))
        self.raw = info["raw"]
        self._as_shot_available = bool(info.get("as_shot"))
        if is_heif(self.photo):
            self.look.setToolTip("直接使用当前成片的色彩和画幅。若要重新显影，请选择 ARW 原片。")
        elif self._as_shot_available:
            self.look.setToolTip(AS_SHOT_POLICY)
        else:
            self.look.setToolTip(info.get("as_shot_unavailable", ""))
        if self.raw and not is_heif(self.photo) and self.photo.suffix.lower() != ".arw":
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
            if saved and saved.mode == "raw" and saved.look == NO_LOOK and self.look.findData(NO_LOOK) < 0:
                self.look.addItem(RAW_BASE_LABEL, NO_LOOK)
            look = saved.look if saved and self.look.findData(saved.look) >= 0 else self._last_camera_look
            if look is None:
                look = NO_LOOK if self.look.findData(NO_LOOK) >= 0 else self.look.itemData(0)
            self.look.setCurrentIndex(self.look.findData(look))
            if look not in (AS_SHOT, NO_LOOK):
                self._last_camera_look = look
        hint = info.get("hint", "")
        if saved:
            self.extra.restore(saved.layers)
            with QSignalBlocker(self.format):
                self.format.setCurrentIndex(self.format.findData(saved.fmt))
            with QSignalBlocker(self.brand):
                self.fuji.select(saved.brand_lut)
            if self.brand.currentData() != saved.brand_lut or self.extra.base.currentData() != saved.layers.base_lut:
                # 另一视口可能删除了当前使用的个人表。切回时让用户先确认剩余配方。
                self.extra.mark_custom()
                self._want_preview = False
                with QSignalBlocker(self.preview_check):
                    self.preview_check.setChecked(False)
                self.original_requested.emit(str(self.photo))
                hint = "原先使用的 LUT 或基础配置不可用，已显示原片。请重新选择后预览。"
            else:
                self.extra.recipe.setCurrentIndex(max(0, self.extra.recipe.findData(saved.recipe)))
        self._restoring = None
        self._message(hint)

    def _start(self, action, function, message, *, workspace=None):
        self._action = action
        self._working_dir = workspace or tempfile.TemporaryDirectory(prefix="superviewer-sony-")
        self._job_revision = self._revision
        self._job = EditWorker(partial(function, Path(self._working_dir.name)), self)
        self._job.finished.connect(self._finished)
        self.feedback.start(action)
        self._message(self._pending_label() if action in ("render", "blend") else message, message)
        self._controls()
        self._job.start()

    def _cancel(self):
        self.feedback.stop()
        self.pp.close_comparison()
        self.comparison.clear()
        self._stop_helpers()
        if self._pending_export:
            self.export_message.emit(str(self.photo), "已取消导出")
        self._pending_export = None
        self._want_preview = False
        self._notify_pending()
        self._timer.stop()
        if self._job:
            self._job.stop()
            self._message("正在取消…")
        self._controls()

    @property
    def exporting(self):
        return self._pending_export is not None or self._action == "export"

    def can_export(self):
        # 没有显影选择时，普通照片和未配对的成片仍能导出当前调色。
        return (not self.exporting and not self._import_job and not self._needs_catalogue
                and self._action != "catalogue" and (not self.use_development or self._selection() is not None))

    def export_final(self, plan):
        # 等待当前选择的完整显影，关掉对照或切换预览都不能用上一份底图替代。
        self.gallery.cancel_hover()
        self._timer.stop()
        self._pending_export = plan
        self._controls()
        self._drive()

    def _finished(self):
        self.feedback.stop()
        exporting = self.exporting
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
            self._results[key] = LookResult(workspace, image, detail, self._job_strength, base_only,
                                            base_strength=0 if key.brand_lut else 100)
            self._results.move_to_end(key)
            # 两份完整成片供来回对照。超大画幅只留当前帧，限制常驻显示缓冲区。
            while len(self._results) > 1 and (len(self._results) > 2 or
                    sum(item.image.sizeInBytes() for item in self._results.values()) > 480 * 1024**2):
                self._dispose(self._results.popitem(last=False)[1].workspace)
            # 连续移动时也显示新完成的帧；一旦松手，只允许最终百分比上屏。
            if (selected and self._want_preview and key.brand_lut and self.brand_strength.slider.isSliderDown()
                    and self._job_strength != int(self.brand_strength.value()) and result_is_current(Path(workspace.name))):
                self.applied.emit(str(self.photo), key.brand_lut, image, self._job_strength)
            if selected and not self._want_preview:
                if key.mode in ("denoise", "acr") and not key.layers.active_pp:
                    # 用户可能正在对照原片，或只点了导出。仍向调色页提供已完成的降噪底图。
                    self.denoised_ready.emit(str(self.photo), self._results[key])
                title = self.brand_labels.get(key.brand_lut) or self.look.currentText().split(" · ")[0]
                self._message(f"{title}已就绪", detail)
        elif selected and (job.error or job.stop_event.is_set() and action != "export"):
            if job.error and not isinstance(job.error, ImageProcessingCancelled):
                if action == "blend":
                    self._results.pop(key, None)
                if preview_job and self._want_preview:
                    # 失败时撤下上一款 LUT，保留当前选择，修复色表后可原位重试。
                    self.original_requested.emit(str(self.photo))
                self._pending_export = None
                self._want_preview = False
                self._message(str(job.error))
                if self.pp.dialog and self.pp.dialog.isVisible():
                    self.pp.dialog.status.setText(str(job.error))
            else:
                self._message("已取消")
        elif selected and action == "catalogue":
            self._load_choices(job.value)
        elif selected and action == "export":
            name = self.status.fontMetrics().elidedText(
                job.value.name, getattr(Qt, "TextElideMode", Qt).ElideMiddle, max(80, self.status.width() - 2))
            self._message(f"已导出 {name}", str(job.value))
        if selected and exporting and self._pending_export is None:
            self.export_message.emit(str(self.photo), self.status.text())
        # 取消时异常回溯可能持有 RGB16 文件映射，Windows 需要先释放它才能清理工作目录。
        job.error = None
        if not any(item.workspace is workspace for item in self._results.values()):
            self._dispose(workspace)
        if base and not any(item.workspace is base for item in self._results.values()):
            self._dispose(base)
        if stage and stage is not self._stage_dir:
            self._dispose(stage)
        job.deleteLater()
        self._controls()
        if self._pending_export:
            self._drive()
        else:
            self._schedule()

    def cancel_pending_preview(self):
        self._resume_on_edit = True
        self.lut_live.cancel()
        self.comparison.clear()
        self._want_preview = False
        self._notify_pending()
        if (self._action in ("render", "blend") and not self._pending_export
                and self._job_key.mode not in ("denoise", "acr")):
            self._job.stop()

    def preview_pending(self):
        return self._want_preview and self._selection() is not None

    def _notify_pending(self):
        # 合并定时器、显影和混合都属于同一次底图更新。缺少配对原片时仍可做普通调色。
        pending = self.mode.currentData() if self.preview_pending() else None
        if pending != self._reported_pending:
            self._reported_pending = pending
            self.preview_pending_changed.emit()

    def set_suspended(self, value):
        if self._suspended == bool(value):
            return
        self._suspended = bool(value)
        if value:
            self.feedback.stop()
            self.pp.close_comparison()
            self.comparison.clear()
            self._stop_helpers()
            self._timer.stop()
            self._pending_export = None
            self._want_preview = False
            if self._job and self._action != "export":
                self._needs_catalogue |= self._action == "catalogue"
                self._job.stop()
                self._revision += 1
        self._controls()
        self._schedule()

    def request_shutdown(self):
        self._closing = True
        self.feedback.stop()
        self.pp.close_comparison()
        self.comparison.clear(reset=True)
        self._stop_helpers()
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
        for job in list(self._helpers):
            if wait_timeout_ms:
                job.wait(wait_timeout_ms)
        return self._job is None and self._import_job is None and not self._helpers
