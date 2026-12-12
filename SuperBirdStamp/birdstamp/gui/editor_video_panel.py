from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import threading
from typing import Any, Callable

from PyQt6.QtCore import QSignalBlocker, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QProgressBar,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from birdstamp.gui import editor_options
from birdstamp.gui.editor_collapsible import CollapsibleSection
from birdstamp.gui import editor_utils
from birdstamp.gui.editor_export_choices import ExportChoiceRow
from birdstamp.gui.editor_repeat_fps import RepeatFpsEditor
from app_common.exif_io import extract_many_with_xmp_priority
from birdstamp.export_stage import VideoExportCancelledError, VideoExportOptions, VideoFrameJob, export_video
from birdstamp.export_stage.render_job_seed import RenderJobSeed as VideoExportJobSeed, prepare_render_jobs
from birdstamp.export_stage.video_export_options import VIDEO_CODEC_RAWVIDEO, is_uncompressed_video_container

VIDEO_CONTAINER_OPTIONS = editor_options.VIDEO_CONTAINER_OPTIONS
VIDEO_CODEC_OPTIONS = editor_options.VIDEO_CODEC_OPTIONS
VIDEO_PRESET_OPTIONS = editor_options.VIDEO_PRESET_OPTIONS
VIDEO_ORIENTATION_OPTIONS = editor_options.VIDEO_ORIENTATION_OPTIONS
VIDEO_FRAME_SIZE_OPTIONS = editor_options.VIDEO_FRAME_SIZE_OPTIONS
VIDEO_FPS_OPTIONS = editor_options.VIDEO_FPS_OPTIONS
DEFAULT_VIDEO_CONTAINER = editor_options.DEFAULT_VIDEO_CONTAINER
DEFAULT_VIDEO_CODEC = editor_options.DEFAULT_VIDEO_CODEC
DEFAULT_VIDEO_PRESET = editor_options.DEFAULT_VIDEO_PRESET
DEFAULT_VIDEO_ORIENTATION = editor_options.DEFAULT_VIDEO_ORIENTATION
DEFAULT_VIDEO_FRAME_SIZE_MODE = editor_options.DEFAULT_VIDEO_FRAME_SIZE_MODE
DEFAULT_VIDEO_FPS = editor_options.DEFAULT_VIDEO_FPS
DEFAULT_VIDEO_CRF = editor_options.DEFAULT_VIDEO_CRF
DEFAULT_VIDEO_WIDTH = editor_options.DEFAULT_VIDEO_WIDTH
DEFAULT_VIDEO_HEIGHT = editor_options.DEFAULT_VIDEO_HEIGHT


@dataclass(slots=True)
class VideoExportRequest:
    container: str
    codec: str
    fps: float
    preset: str
    crf: int
    frame_size_mode: str
    frame_width: int
    frame_height: int
    preserve_temp_files: bool = True
    repeat_fps: list[float] = field(default_factory=list)


class VideoExportPanel(CollapsibleSection):
    """视频导出参数面板。"""

    exportRequested = pyqtSignal(object)
    cancelRequested = pyqtSignal()
    busyChanged = pyqtSignal()
    autoFpsRequested = pyqtSignal()
    frameSizeChanged = pyqtSignal(object)  # (width, height), or None for automatic size

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("视频导出", parent=parent)
        self._busy = False
        self._restoring_state = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        editor_utils.configure_form_layout(form)
        form.setVerticalSpacing(6)

        (
            self.video_format_widget,
            self.container_button_group,
            self.container_buttons,
        ) = self._build_radio_group(
            [(label, suffix) for suffix, label in VIDEO_CONTAINER_OPTIONS],
            DEFAULT_VIDEO_CONTAINER,
            property_name="container",
            on_changed=self._sync_codec_quality_state,
        )
        form.addRow("视频格式", self.video_format_widget)

        (
            self.codec_widget,
            self.codec_button_group,
            self.codec_buttons,
        ) = self._build_radio_group(
            VIDEO_CODEC_OPTIONS,
            DEFAULT_VIDEO_CODEC,
            property_name="codec",
        )
        form.addRow("编码器", self.codec_widget)

        self.fps_combo = QComboBox()
        self.fps_combo.setEditable(True)
        for value in VIDEO_FPS_OPTIONS:
            text = f"{float(value):.3f}".rstrip("0").rstrip(".")
            self.fps_combo.addItem(text, float(value))
        self.fps_combo.setCurrentText(f"{DEFAULT_VIDEO_FPS:.3f}".rstrip("0").rstrip("."))
        self.auto_fps_button = QPushButton("自动")
        self.auto_fps_button.setToolTip("根据当前照片列表的拍摄时间自动计算 FPS。")
        self.auto_fps_button.clicked.connect(self.autoFpsRequested.emit)
        fps_widget = QWidget()
        fps_layout = QHBoxLayout(fps_widget)
        fps_layout.setContentsMargins(0, 0, 0, 0)
        fps_layout.setSpacing(8)
        self.fps_combo.setMaximumWidth(112)
        fps_layout.addWidget(self.fps_combo)
        fps_layout.addWidget(self.auto_fps_button)
        fps_layout.addStretch()
        form.addRow("FPS", fps_widget)

        self.repeat_editor = RepeatFpsEditor(self._current_fps, presets=VIDEO_FPS_OPTIONS)
        self.repeat_editor.setToolTip(
            "在完整序列之后按新的 FPS 再播放一遍。视频以恒定帧率编码，慢速遍通过重复帧实现。"
        )
        form.addRow("重复播放", self.repeat_editor)

        self.frame_size_combo = QComboBox()
        for item in VIDEO_FRAME_SIZE_OPTIONS:
            data = {
                "mode": str(item.get("mode") or "auto").strip().lower(),
                "width": int(item.get("width") or 0),
                "height": int(item.get("height") or 0),
            }
            self.frame_size_combo.addItem(str(item.get("label") or ""), data)
        frame_size_index = 0
        for idx in range(self.frame_size_combo.count()):
            data = self.frame_size_combo.itemData(idx) or {}
            if str(data.get("mode") or "").strip().lower() == DEFAULT_VIDEO_FRAME_SIZE_MODE:
                frame_size_index = idx
                break
        self.frame_size_combo.setCurrentIndex(frame_size_index)
        self.frame_size_combo.currentIndexChanged.connect(self._sync_frame_size_state)
        frame_size_widget = ExportChoiceRow()
        frame_size_widget.add_option(self.frame_size_combo)
        self.show_safe_frame_check = QCheckBox("显示安全框")
        self.show_safe_frame_check.setChecked(True)
        self.show_safe_frame_check.setToolTip("仅在选择视频导出时，在预览中显示目标尺寸的构图安全框。")
        self.show_safe_frame_check.toggled.connect(self._emit_frame_size_changed)
        frame_size_widget.add_option(self.show_safe_frame_check)
        form.addRow("尺寸", frame_size_widget)

        (
            self.orientation_widget,
            self.orientation_button_group,
            self.orientation_buttons,
        ) = self._build_radio_group(
            VIDEO_ORIENTATION_OPTIONS,
            DEFAULT_VIDEO_ORIENTATION,
            property_name="orientation",
            on_changed=self._sync_frame_size_state,
        )
        form.addRow("方向", self.orientation_widget)

        custom_size_widget = QWidget()
        custom_size_layout = QHBoxLayout(custom_size_widget)
        custom_size_layout.setContentsMargins(0, 0, 0, 0)
        custom_size_layout.setSpacing(6)

        self.frame_width_spin = QSpinBox()
        self.frame_width_spin.setRange(2, 16384)
        self.frame_width_spin.setSingleStep(2)
        self.frame_width_spin.setValue(DEFAULT_VIDEO_WIDTH)
        custom_size_layout.addWidget(self.frame_width_spin)

        custom_size_layout.addWidget(QLabel("x"))

        self.frame_height_spin = QSpinBox()
        self.frame_height_spin.setRange(2, 16384)
        self.frame_height_spin.setSingleStep(2)
        self.frame_height_spin.setValue(DEFAULT_VIDEO_HEIGHT)
        custom_size_layout.addWidget(self.frame_height_spin)
        self.frame_width_spin.valueChanged.connect(self._emit_frame_size_changed)
        self.frame_height_spin.valueChanged.connect(self._emit_frame_size_changed)
        custom_size_layout.addStretch(1)
        form.addRow("自定义尺寸", custom_size_widget)

        (
            self.preset_widget,
            self.preset_button_group,
            self.preset_buttons,
        ) = self._build_radio_group(
            VIDEO_PRESET_OPTIONS,
            DEFAULT_VIDEO_PRESET,
            property_name="preset",
        )
        form.addRow("编码预设", self.preset_widget)

        self.crf_spin = QSpinBox()
        self.crf_spin.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.crf_spin.setRange(0, 51)
        self.crf_spin.setValue(DEFAULT_VIDEO_CRF)
        self.crf_spin.setToolTip("CRF 越小画质越高，体积通常也越大。")
        form.addRow("编码质量 CRF", self.crf_spin)

        self.preserve_temp_files_check = QCheckBox("保留临时文件")
        self.preserve_temp_files_check.setChecked(True)
        self.preserve_temp_files_check.setToolTip(
            "保留并复用导出缓存；全局导出开关会切换缓存桶，单张模板或裁切变化只重做对应帧。"
        )
        form.addRow("帧缓存", self.preserve_temp_files_check)

        self.export_actions = QWidget()
        button_row = QHBoxLayout(self.export_actions)
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(6)

        self.export_button = QPushButton("生成视频")
        self.export_button.clicked.connect(self._emit_export_request)

        self.cancel_button = QPushButton("中断导出")
        self.cancel_button.clicked.connect(self._emit_cancel_request)

        button_min_width = max(
            self.export_button.sizeHint().width(),
            self.cancel_button.sizeHint().width(),
            112,
        )
        for button in (self.export_button, self.cancel_button):
            button.setMinimumWidth(button_min_width)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button_row.addWidget(button, stretch=1)

        self.cancel_button.hide()

        form.addRow("", self.export_actions)
        root.addLayout(form)

        self.hint_label = QLabel(
            "按当前列表顺序生成视频；保留临时文件可复用渲染缓存。"
        )
        self.hint_label.setToolTip(
            "需要 ffmpeg；勾选“保留临时文件”后，FPS/编码参数会复用已有缓存，"
            "全局导出开关变化会切换缓存桶，单张模板或裁切变化只重做对应帧。"
        )
        self.hint_label.setStyleSheet("color: #7A7A7A; font-size: 11px;")
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

        self.progress = QProgressBar()
        self.progress.setAccessibleName("视频导出进度")
        self.progress.setRange(0, 10000)
        self.progress.hide()
        root.addWidget(self.progress)
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: #7A7A7A; font-size: 11px;")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        self._sync_frame_size_state()
        self._sync_codec_quality_state()

    def _is_uncompressed_container(self) -> bool:
        container = self._radio_group_value(self.container_buttons, DEFAULT_VIDEO_CONTAINER)
        return is_uncompressed_video_container(container)

    def _sync_codec_quality_state(self) -> None:
        uncompressed = self._is_uncompressed_container()
        quality_enabled = (not self._busy) and (not uncompressed)
        self.preset_widget.setEnabled(quality_enabled)
        self.crf_spin.setEnabled(quality_enabled)
        self.codec_widget.setEnabled((not self._busy) and (not uncompressed))

    def _build_radio_group(
        self,
        items: list[tuple[str, str]],
        default_value: str,
        *,
        property_name: str,
        on_changed: Callable[[], None] | None = None,
    ) -> tuple[QWidget, QButtonGroup, dict[str, QRadioButton]]:
        widget = ExportChoiceRow()

        group = QButtonGroup(self)
        group.setExclusive(True)
        buttons: dict[str, QRadioButton] = {}
        for label, value in items:
            normalized = self._normalize_choice_value(value)
            if not normalized or normalized in buttons:
                continue
            radio = QRadioButton(str(label))
            radio.setProperty(property_name, normalized)
            group.addButton(radio)
            buttons[normalized] = radio
            widget.add_option(radio)
        self._set_radio_group_value(buttons, default_value)
        if callable(on_changed):
            for radio in buttons.values():
                radio.toggled.connect(lambda checked, _slot=on_changed: _slot() if checked else None)
        return widget, group, buttons

    @staticmethod
    def _normalize_choice_value(value: object) -> str:
        return str(value or "").strip().lower()

    def _radio_group_value(self, buttons: dict[str, QRadioButton], default_value: str) -> str:
        for value, button in buttons.items():
            try:
                if button.isChecked():
                    return self._normalize_choice_value(value)
            except Exception:
                continue
        return self._normalize_choice_value(default_value)

    def _set_radio_group_value(
        self,
        buttons: dict[str, QRadioButton],
        value: object,
        *,
        fallback_to_first: bool = True,
    ) -> bool:
        normalized = self._normalize_choice_value(value)
        target = buttons.get(normalized)
        if target is None and fallback_to_first and buttons:
            target = next(iter(buttons.values()))
        if target is None:
            return False
        target.setChecked(True)
        return True

    def _sync_frame_size_state(self) -> None:
        data = self.current_frame_size_data()
        mode = str(data.get("mode") or "auto").strip().lower()
        width, height = self._resolved_preset_size(data)

        is_custom = mode == "custom"
        self.orientation_widget.setEnabled((not self._busy) and mode == "preset")
        self.frame_width_spin.setEnabled((not self._busy) and is_custom)
        self.frame_height_spin.setEnabled((not self._busy) and is_custom)

        if mode == "preset" and width > 0 and height > 0:
            with QSignalBlocker(self.frame_width_spin), QSignalBlocker(self.frame_height_spin):
                self.frame_width_spin.setValue(width)
                self.frame_height_spin.setValue(height)
        self._emit_frame_size_changed()

    def current_safe_frame_size(self) -> tuple[int, int] | None:
        data = self.current_frame_size_data()
        mode = str(data.get("mode") or "auto").strip().lower()
        if mode == "preset":
            size = self._resolved_preset_size(data)
        elif mode == "custom":
            size = (self.frame_width_spin.value(), self.frame_height_spin.value())
        else:
            return None
        if size[0] <= 0 or size[1] <= 0:
            return None
        return (size[0] + size[0] % 2, size[1] + size[1] % 2)

    def _emit_frame_size_changed(self, *_args) -> None:
        if not self._restoring_state:
            self.frameSizeChanged.emit(self.current_safe_frame_size())

    def current_frame_size_data(self) -> dict[str, int | str]:
        data = self.frame_size_combo.currentData()
        return data if isinstance(data, dict) else {"mode": "auto", "width": 0, "height": 0}

    def current_orientation(self) -> str:
        return (
            self._radio_group_value(self.orientation_buttons, DEFAULT_VIDEO_ORIENTATION)
            or DEFAULT_VIDEO_ORIENTATION
        )

    def _resolved_preset_size(self, data: dict[str, int | str] | None = None) -> tuple[int, int]:
        frame_data = data if isinstance(data, dict) else self.current_frame_size_data()
        width = int(frame_data.get("width") or 0)
        height = int(frame_data.get("height") or 0)
        if width <= 0 or height <= 0:
            return (width, height)

        orientation = self.current_orientation()
        long_edge = max(width, height)
        short_edge = min(width, height)
        if orientation == "portrait" and long_edge != short_edge:
            return (short_edge, long_edge)
        if orientation == "landscape" and long_edge != short_edge:
            return (long_edge, short_edge)
        return (width, height)

    def _current_fps(self) -> float:
        fps_text = str(self.fps_combo.currentText() or "").strip()
        try:
            return float(fps_text or DEFAULT_VIDEO_FPS)
        except Exception:
            return float(DEFAULT_VIDEO_FPS)

    def current_request(self) -> VideoExportRequest:
        fps = self._current_fps()
        frame_data = self.current_frame_size_data()
        mode = str(frame_data.get("mode") or "auto").strip().lower() or "auto"
        width = self.frame_width_spin.value()
        height = self.frame_height_spin.value()
        if mode == "preset":
            width, height = self._resolved_preset_size(frame_data)
        elif mode == "auto":
            width = 0
            height = 0

        return VideoExportRequest(
            container=self._radio_group_value(self.container_buttons, DEFAULT_VIDEO_CONTAINER),
            codec=(
                VIDEO_CODEC_RAWVIDEO
                if self._is_uncompressed_container()
                else self._radio_group_value(self.codec_buttons, DEFAULT_VIDEO_CODEC)
            ),
            fps=fps,
            preset=self._radio_group_value(self.preset_buttons, DEFAULT_VIDEO_PRESET),
            crf=int(self.crf_spin.value()),
            frame_size_mode=mode,
            frame_width=width,
            frame_height=height,
            preserve_temp_files=bool(self.preserve_temp_files_check.isChecked()),
            repeat_fps=self.repeat_editor.values(),
        )

    def current_state(self) -> dict[str, object]:
        frame_data = self.current_frame_size_data()
        container = self._radio_group_value(self.container_buttons, DEFAULT_VIDEO_CONTAINER)
        codec = (
            VIDEO_CODEC_RAWVIDEO
            if is_uncompressed_video_container(container)
            else self._radio_group_value(self.codec_buttons, DEFAULT_VIDEO_CODEC)
        )
        return {
            "container": container,
            "codec": codec,
            "fps_text": str(self.fps_combo.currentText() or "").strip(),
            "repeat_fps": self.repeat_editor.values(),
            "frame_size_mode": str(frame_data.get("mode") or DEFAULT_VIDEO_FRAME_SIZE_MODE).strip().lower(),
            "frame_size_width": int(frame_data.get("width") or 0),
            "frame_size_height": int(frame_data.get("height") or 0),
            "orientation": self.current_orientation(),
            "custom_width": int(self.frame_width_spin.value()),
            "custom_height": int(self.frame_height_spin.value()),
            "show_safe_frame": bool(self.show_safe_frame_check.isChecked()),
            "preset": self._radio_group_value(self.preset_buttons, DEFAULT_VIDEO_PRESET),
            "crf": int(self.crf_spin.value()),
            "preserve_temp_files": bool(self.preserve_temp_files_check.isChecked()),
        }

    def set_fps(self, fps: float) -> None:
        fps_value = max(1.0, min(240.0, float(fps)))
        fps_text = f"{fps_value:.3f}".rstrip("0").rstrip(".")
        self.fps_combo.setCurrentText(fps_text)

    def set_state(self, state: dict[str, object] | None) -> None:
        if not isinstance(state, dict):
            return

        widgets = [
            self.fps_combo,
            self.frame_size_combo,
            self.frame_width_spin,
            self.frame_height_spin,
            self.show_safe_frame_check,
            self.crf_spin,
            self.preserve_temp_files_check,
            *self.container_buttons.values(),
            *self.codec_buttons.values(),
            *self.orientation_buttons.values(),
            *self.preset_buttons.values(),
        ]
        self._restoring_state = True
        previous_blocks: list[tuple[QWidget, bool]] = []
        for widget in widgets:
            previous_blocks.append((widget, bool(widget.blockSignals(True))))
        try:
            container = str(state.get("container") or "").strip().lower()
            self._set_radio_group_value(self.container_buttons, container, fallback_to_first=False)

            codec = str(state.get("codec") or "").strip().lower()
            self._set_radio_group_value(self.codec_buttons, codec, fallback_to_first=False)

            fps_text = str(state.get("fps_text") or "").strip()
            if fps_text:
                self.fps_combo.setCurrentText(fps_text)
            # 旧状态没有重复播放设置，按只播放一遍恢复。
            self.repeat_editor.set_values(state.get("repeat_fps") or [])

            target_mode = str(state.get("frame_size_mode") or "").strip().lower() or DEFAULT_VIDEO_FRAME_SIZE_MODE
            try:
                target_frame_width = int(state.get("frame_size_width") or 0)
            except Exception:
                target_frame_width = 0
            try:
                target_frame_height = int(state.get("frame_size_height") or 0)
            except Exception:
                target_frame_height = 0

            frame_index = -1
            for idx in range(self.frame_size_combo.count()):
                data = self.frame_size_combo.itemData(idx) or {}
                item_mode = str(data.get("mode") or "").strip().lower()
                item_width = int(data.get("width") or 0)
                item_height = int(data.get("height") or 0)
                if item_mode != target_mode:
                    continue
                if target_mode != "preset":
                    frame_index = idx
                    break
                if item_width == target_frame_width and item_height == target_frame_height:
                    frame_index = idx
                    break
                if frame_index < 0:
                    frame_index = idx
            if frame_index >= 0:
                self.frame_size_combo.setCurrentIndex(frame_index)

            orientation = str(state.get("orientation") or "").strip().lower()
            self._set_radio_group_value(self.orientation_buttons, orientation, fallback_to_first=False)

            self._sync_frame_size_state()

            try:
                custom_width = int(state.get("custom_width") or 0)
            except Exception:
                custom_width = 0
            try:
                custom_height = int(state.get("custom_height") or 0)
            except Exception:
                custom_height = 0
            if custom_width > 0:
                self.frame_width_spin.setValue(custom_width)
            if custom_height > 0:
                self.frame_height_spin.setValue(custom_height)

            show_safe_frame = state.get("show_safe_frame")
            if show_safe_frame is not None:
                self.show_safe_frame_check.setChecked(bool(show_safe_frame))

            preset = str(state.get("preset") or "").strip().lower()
            self._set_radio_group_value(self.preset_buttons, preset, fallback_to_first=False)

            try:
                crf = int(state.get("crf"))
            except Exception:
                crf = None
            if crf is not None:
                self.crf_spin.setValue(max(self.crf_spin.minimum(), min(self.crf_spin.maximum(), crf)))

            preserve_temp_files = state.get("preserve_temp_files")
            if preserve_temp_files is not None:
                self.preserve_temp_files_check.setChecked(bool(preserve_temp_files))
        finally:
            for widget, old_block in reversed(previous_blocks):
                widget.blockSignals(old_block)
            self._restoring_state = False
        self._sync_frame_size_state()
        self._sync_codec_quality_state()

    def set_busy(self, busy: bool, *, status_text: str | None = None) -> None:
        self._busy = busy
        self.video_format_widget.setEnabled(not busy)
        self.codec_widget.setEnabled(not busy)
        self.fps_combo.setEnabled(not busy)
        self.auto_fps_button.setEnabled(not busy)
        self.repeat_editor.setEnabled(not busy)
        self.frame_size_combo.setEnabled(not busy)
        self.orientation_widget.setEnabled(not busy and str(self.current_frame_size_data().get("mode") or "") == "preset")
        self.frame_width_spin.setEnabled(not busy and str(self.current_frame_size_data().get("mode") or "") == "custom")
        self.frame_height_spin.setEnabled(not busy and str(self.current_frame_size_data().get("mode") or "") == "custom")
        self.show_safe_frame_check.setEnabled(not busy)
        self._sync_codec_quality_state()
        self.preserve_temp_files_check.setEnabled(not busy)
        self.export_button.setVisible(not busy)
        self.cancel_button.setVisible(busy)
        if busy:
            self.progress.setValue(0)
            self.progress.setFormat("准备视频 · %p%")
        self.progress.setVisible(busy)
        self.status_label.setVisible(not busy)
        self.busyChanged.emit()
        if status_text is not None:
            self.set_status_text(status_text)

    def set_export_progress(self, event):
        if not self._busy:
            return
        stage = {"metadata": "元数据", "prepare": "裁切", "source": "渲染源帧",
                 "render": "准备视频帧", "timeline": "重复播放帧", "encode": "编码", "done": "完成", "cancel": "正在停止"}
        self.progress.setValue(max(self.progress.value(), int(event.fraction * 10000)))
        self.progress.setFormat(f"{stage.get(event.phase, '视频')} {event.current}/{event.total} · %p%")
        self.progress.setToolTip(event.message)

    def set_status_text(self, text: str) -> None:
        self.status_label.setText(str(text or "").strip())

    def _emit_export_request(self) -> None:
        if self._busy:
            return
        self.exportRequested.emit(self.current_request())

    def _emit_cancel_request(self) -> None:
        if not self._busy:
            return
        self.cancelRequested.emit()


class VideoExportWorker(QThread):
    """后台视频导出线程。"""

    progressTextChanged = pyqtSignal(str)
    progressChanged = pyqtSignal(object)
    exportSucceeded = pyqtSignal(str)
    exportCancelled = pyqtSignal(str)
    exportFailed = pyqtSignal(str)

    def __init__(
        self,
        jobs: list[VideoFrameJob],
        options: VideoExportOptions,
        template_paths: dict[str, Path] | None = None,
        dirty_path_keys: set[str] | None = None,
        job_seeds: list[VideoExportJobSeed] | None = None,
        parent: QWidget | None = None,
        *, owns_job_sources: bool = False,
    ) -> None:
        super().__init__(parent)
        self._jobs = jobs
        self._owns_job_sources = owns_job_sources
        self._options = options
        self._template_paths = template_paths or {}
        self._dirty_path_keys = set(dirty_path_keys or set())
        self._job_seeds = list(job_seeds or [])
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def _report_progress(self, event):
        self.progressChanged.emit(event)
        self.progressTextChanged.emit(event.message)

    def run(self) -> None:
        try:
            jobs = self._prepare_jobs() if self._job_seeds else self._jobs
            output_path = export_video(
                jobs,
                self._options,
                template_paths=self._template_paths,
                dirty_path_keys=self._dirty_path_keys,
                progress_callback=self._report_progress,
                cancel_event=self._cancel_event,
            )
        except VideoExportCancelledError as exc:
            self.exportCancelled.emit(str(exc))
            return
        except Exception as exc:
            self.exportFailed.emit(str(exc))
            return
        finally:
            if self._owns_job_sources:
                for job in self._jobs:
                    if job.source_image is not None:
                        job.source_image.close()
                    job.preview_overlay = None
        self.exportSucceeded.emit(str(output_path))

    def _prepare_jobs(self) -> list[VideoFrameJob]:
        return prepare_render_jobs(
            self._job_seeds, cancelled=self._cancel_event.is_set,
            progress=self.progressTextChanged.emit, metadata_loader=extract_many_with_xmp_priority,
        )
