from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from birdstamp.gui import editor_options
from birdstamp.gui.editor_collapsible import CollapsibleSection
from birdstamp.gui.editor_export_choices import ExportChoiceRow
from birdstamp.gui.editor_workspace_style import option_form
from birdstamp.gui.editor_fps_combo import FpsComboBox
from birdstamp.gui.editor_repeat_fps import REPEAT_FPS_MAX, REPEAT_FPS_MIN, REPEAT_PASS_LIMIT, RepeatFpsEditor

GIF_SCALE_OPTIONS = editor_options.GIF_SCALE_OPTIONS
DEFAULT_GIF_FPS = editor_options.DEFAULT_GIF_FPS
DEFAULT_GIF_LOOP = editor_options.DEFAULT_GIF_LOOP
GIF_FPS_MIN = REPEAT_FPS_MIN
GIF_FPS_MAX = REPEAT_FPS_MAX
GIF_REPEAT_PASS_LIMIT = REPEAT_PASS_LIMIT


@dataclass(slots=True)
class GifExportRequest:
    fps: float
    loop: int
    keep_frame_images: bool
    scale_factors: list[float]
    wechat_sticker: bool = True
    repeat_fps: list[float] = field(default_factory=list)
    repeat_reverse: list[bool] = field(default_factory=list)


class GifExportPanel(CollapsibleSection):
    """GIF 导出参数面板。"""

    optionsChanged = pyqtSignal()
    autoFpsRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("GIF 选项", parent=parent)
        self._scale_checks: list[tuple[float, QCheckBox]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self.body)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        form = option_form()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)

        self.fps_combo = FpsComboBox(GIF_FPS_MIN, GIF_FPS_MAX, DEFAULT_GIF_FPS)
        self.fps_combo.valueChanged.connect(lambda _value: self.optionsChanged.emit())
        self.auto_fps_button = QPushButton("自动")
        self.auto_fps_button.setToolTip("根据当前照片列表的拍摄时间自动计算 FPS。")
        self.auto_fps_button.clicked.connect(self.autoFpsRequested.emit)
        fps_widget = QWidget()
        fps_layout = QHBoxLayout(fps_widget)
        fps_layout.setContentsMargins(0, 0, 0, 0)
        fps_layout.setSpacing(8)
        fps_layout.addWidget(self.fps_combo)
        fps_layout.addWidget(self.auto_fps_button)
        fps_layout.addStretch(1)
        form.addRow("FPS", fps_widget)

        self.repeat_editor = RepeatFpsEditor(self.fps_combo.value, minimum=GIF_FPS_MIN, maximum=GIF_FPS_MAX, allow_reverse=True)
        self.repeat_editor.changed.connect(self.optionsChanged.emit)
        form.addRow("重复播放", self.repeat_editor)

        self.loop_spin = QSpinBox()
        self.loop_spin.setRange(0, 9999)
        self.loop_spin.setValue(DEFAULT_GIF_LOOP)
        self.loop_spin.setToolTip("0 表示无限循环，1 表示播放 1 次。")
        self.loop_spin.valueChanged.connect(self.optionsChanged.emit)
        form.addRow("循环次数", self.loop_spin)

        scale_widget = ExportChoiceRow()
        self.wechat_sticker_check = QCheckBox("微信表情")
        self.wechat_sticker_check.setChecked(editor_options.DEFAULT_GIF_WECHAT_STICKER)
        self.wechat_sticker_check.setToolTip("额外生成微信表情 GIF：长边不超过 480 像素，自动缩小至不超过 5 MB，保持播放时长。")
        self.wechat_sticker_check.toggled.connect(self.optionsChanged.emit)
        scale_widget.add_option(self.wechat_sticker_check)
        for label, scale in GIF_SCALE_OPTIONS:
            check = QCheckBox(label)
            check.toggled.connect(self.optionsChanged.emit)
            scale_widget.add_option(check)
            self._scale_checks.append((float(scale), check))
        form.addRow("缩小版本", scale_widget)

        self.keep_frames_check = QCheckBox("保留单帧图片")
        self.keep_frames_check.setChecked(True)
        self.keep_frames_check.setToolTip("勾选后会保留 GIF 合成前的 PNG 单帧序列。")
        self.keep_frames_check.toggled.connect(self.optionsChanged.emit)
        form.addRow("帧序列", self.keep_frames_check)

        root.addLayout(form)

        hint_label = QLabel(
            "按当前照片列表顺序合成 GIF，并生成勾选的缩小版本。"
            "重复播放会把完整序列按各自 FPS 依次追加到同一个 GIF，勾选倒放可反向播放该遍。"
            "GIF 以 10 毫秒计时；高于 100 FPS 时按原总时长采样到 100 FPS，部分输入帧不会写入 GIF。"
        )
        hint_label.setStyleSheet("color: #7A7A7A; font-size: 11px;")
        hint_label.setWordWrap(True)
        root.addWidget(hint_label)

    def current_request(self) -> GifExportRequest:
        fps = float(self.fps_combo.value())

        scales: list[float] = []
        for scale, check in self._scale_checks:
            if check.isChecked():
                scales.append(float(scale))

        return GifExportRequest(
            fps=fps,
            loop=max(0, int(self.loop_spin.value())),
            keep_frame_images=bool(self.keep_frames_check.isChecked()),
            scale_factors=scales,
            wechat_sticker=self.wechat_sticker_check.isChecked(),
            repeat_fps=self.repeat_editor.values(),
            repeat_reverse=self.repeat_editor.reverse_values(),
        )

    def set_state(
        self,
        *,
        fps: float | None = None,
        loop: int | None = None,
        keep_frame_images: bool | None = None,
        scale_factors: list[float] | tuple[float, ...] | None = None,
        wechat_sticker: bool | None = None,
        repeat_fps: list[float] | tuple[float, ...] | None = None,
        repeat_reverse: list[bool] | tuple[bool, ...] | None = None,
    ) -> None:
        wechat_was_blocked = self.wechat_sticker_check.blockSignals(True)
        self.fps_combo.blockSignals(True)
        self.loop_spin.blockSignals(True)
        self.keep_frames_check.blockSignals(True)
        for _scale, check in self._scale_checks:
            check.blockSignals(True)
        try:
            if wechat_sticker is not None:
                self.wechat_sticker_check.setChecked(bool(wechat_sticker))
            if fps is not None:
                self.fps_combo.setValue(float(fps))
            if loop is not None:
                self.loop_spin.setValue(max(0, int(loop)))
            if keep_frame_images is not None:
                self.keep_frames_check.setChecked(bool(keep_frame_images))
            if scale_factors is not None:
                selected = {round(float(scale), 6) for scale in scale_factors if float(scale) > 0}
                for scale, check in self._scale_checks:
                    check.setChecked(round(float(scale), 6) in selected)
            if repeat_fps is not None:
                self.repeat_editor.set_values(repeat_fps, repeat_reverse)
        finally:
            self.wechat_sticker_check.blockSignals(wechat_was_blocked)
            for _scale, check in reversed(self._scale_checks):
                check.blockSignals(False)
            self.keep_frames_check.blockSignals(False)
            self.loop_spin.blockSignals(False)
            self.fps_combo.blockSignals(False)
