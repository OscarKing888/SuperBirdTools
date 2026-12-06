# -*- coding: utf-8 -*-
"""Image summary information tab for SuperViewer."""
from __future__ import annotations

import os
import re
import time as _time
from pathlib import Path
from typing import Callable

from app_common.file_browser._browser_core import (
    _format_burst_text,
    _focus_status_text_color,
    _metadata_aesthetic_text,
    _metadata_aperture_text,
    _metadata_camera_model_text,
    _metadata_capture_time_text,
    _metadata_focus_status_text,
    _metadata_focal_length_text,
    _metadata_iso_text,
    _metadata_lens_model_text,
    _metadata_sharpness_text,
    _metadata_shutter_text,
    _metadata_species_text,
    _metadata_value_from_candidates,
)
from app_common.bird_pinyin import bird_name, stored_pinyin
from app_common.shooting_location import shooting_location
from app_common.bird_rarity import rarity_metadata, IUCN_LABELS
from .rarity_badge import RarityBadge, ConservationBadge, MetadataBadge, InfoBadge
from .sony_capture_info import SONY_CAPTURE_EXTENSIONS, SonyCaptureInfo, read_sony_capture_info
from app_common.bird_sharpness_fields import bird_sharpness_from_meta
from app_common.log import get_logger
from app_common.perf_probe import perf_log
from app_common.psd_composite import read_psd_composite_size

from .image_info_tab_base import ImageInfoTabPanel
from .photo_tags import TagTreeNode
from .qt_compat import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QImageReader,
    QPixmap,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QTextEdit, 
    _AlignCenter,
)
from .tag_menu import add_filterable_tag_actions
from .ui_theme import PanelThemeColors, current_panel_colors


_PREVIEW_HEIGHT = 180
_BASIC_INFO_ROWS = (
    "鸟名",
    "拼音",
    "稀有度",
    "保护等级",
    #"文件夹",
    "评分",
    "尺寸",
    "文件大小",
    "格式",
    "拍摄时间",
    "快门",
    "光圈",
    "ISO",
    "焦距",
    "相机",
    "镜头",
    "连拍",
    "锐度",
    "鸟清晰度",
    "头部清晰度",
    "身体清晰度",
    "平均清晰度",
    "美学",
    "对焦",
    "添加日期",
    "创建日期",
    "修改日期",
)
_log = get_logger("superviewer.image_info_tab_image_info")
_PART_SCORE_ROWS = ("头部清晰度", "身体清晰度", "平均清晰度")


def _bird_sharpness_text(metadata: dict | None) -> str:
    display = bird_sharpness_from_meta(metadata)
    if display is None:
        return ""
    sigma = display.sigma
    details = []
    if display.region_label:
        details.append(f"{display.region_label}区域")
    if sigma is not None:
        details.append(f"模糊半径 {sigma:.2f}px")
    if display.bird_count and display.bird_count > 1:
        details.append(f"{display.bird_count} 只鸟中最清晰")
    return f"{display.label}（{'，'.join(details)}）" if details else display.label


def mark_write_action_disabled(target, tooltip: str = "") -> None:
    if target is not None and tooltip:
        try:
            target.setToolTip(tooltip)
        except Exception:
            pass


def superpicky_root_write_disabled_tooltip(action: str = "写入操作") -> str:
    return ""


def superpicky_sidecar_write_disabled_tooltip(action: str = "写入操作") -> str:
    return ""


def _exec_menu(menu: QMenu, pos):
    if hasattr(menu, "exec"):
        return menu.exec(pos)
    return menu.exec_(pos)  # type: ignore[attr-defined]


def _format_file_size(size_bytes: int | float | None) -> str:
    try:
        size = float(size_bytes)
    except (TypeError, ValueError):
        return "-"
    if size < 0:
        return "-"
    units = ("B", "KB", "MB", "GB", "TB")
    idx = 0
    while size >= 1024.0 and idx < len(units) - 1:
        size /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(size)} {units[idx]}"
    return f"{size:.2f} {units[idx]}"


def _format_timestamp(ts: float | int | None) -> str:
    if ts is None:
        return "-"
    try:
        from datetime import datetime

        return datetime.fromtimestamp(float(ts)).strftime("%Y/%m/%d %H:%M")
    except Exception:
        return "-"


def _rating_text(value) -> str:
    try:
        rating = int(value or 0)
    except Exception:
        rating = 0
    rating = max(0, min(5, rating))
    return "★" * rating + "☆" * (5 - rating)


def _metadata_text_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in ("x-default", "default", "en", "zh"):
            text = _metadata_text_value(value.get(key))
            if text:
                return text
        for item in value.values():
            text = _metadata_text_value(item)
            if text:
                return text
        return ""
    if isinstance(value, (list, tuple, set)):
        for item in value:
            text = _metadata_text_value(item)
            if text:
                return text
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip("\x00").strip()
    return str(value).strip("\x00").strip()


def _metadata_comment(metadata: dict) -> str:
    for key in (
        "comment",
        "Description",
        "XMP-dc:Description",
        "XMP-dc:description",
        "XMP:Description",
        "IFD0:XPComment",
        "IFD0:ImageDescription",
        "EXIF:UserComment",
        "ExifIFD:UserComment",
        "Comment",
    ):
        text = _metadata_text_value(metadata.get(key))
        if text:
            return text
    return ""


def _metadata_burst_int(metadata: dict | None, key: str) -> int | None:
    raw = _metadata_value_from_candidates(metadata, key)
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = int(float(text))
    except Exception:
        return None
    # 0 = 非连拍（SuperPicky 约定）。
    return value if value > 0 else None


def _metadata_burst_text(metadata: dict | None) -> str:
    return _format_burst_text(
        _metadata_burst_int(metadata, "burst_position"),
        _metadata_burst_int(metadata, "burst_id"),
    )


def _empty_basic_info() -> dict[str, str]:
    return {label: ("☆☆☆☆☆" if label == "评分" else "—" if label in _PART_SCORE_ROWS else "-")
            for label in _BASIC_INFO_ROWS}


class _CommentTextEdit(QTextEdit):
    """QTextEdit 无 editingFinished，在失焦时提交注释。"""

    def __init__(self, commit_callback: Callable[[], None], parent=None) -> None:
        super().__init__(parent)
        self._commit_callback = commit_callback

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._commit_callback()


class ImageInfoTabPanel_ImageInfo(ImageInfoTabPanel):
    """Image preview, filename, tags, and basic file information tab."""

    tab_title = "图片信息"

    def __init__(
        self,
        available_tags_provider: Callable[[], list[str]],
        tags_for_path_provider: Callable[[str], set[str]],
        set_tag_callback: Callable[[list[str], str, bool], None],
        rename_callback: Callable[[str, str], str],
        metadata_provider: Callable[[str], dict] | None = None,
        comment_save_callback: Callable[[str, str], bool] | None = None,
        preview_pixmap_provider: Callable[[str], QPixmap | None] | None = None,
        write_enabled_provider: Callable[..., bool] | None = None,
        write_disabled_tooltip_provider: Callable[..., str] | None = None,
        tag_write_enabled_provider: Callable[[], bool] | None = None,
        parent=None,
        *,
        available_tag_tree_provider: Callable[[], list[TagTreeNode]] | None = None,
        pinyin_update_callback: Callable[[str], None] | None = None,
        location_save_callback: Callable[[str, str], bool] | None = None,
        rarity_edit_callback: Callable | None = None,
        run_metadata_task: Callable | None = None,
    ) -> None:
        self._run_metadata_task = run_metadata_task
        self._capture_info_future = None
        self._rarity_edit_callback = rarity_edit_callback
        self._location_save_callback = location_save_callback
        self._current_location = ""
        self._location_path = ""
        self._pinyin_update_callback = pinyin_update_callback
        self._available_tags_provider = available_tags_provider
        self._available_tag_tree_provider = available_tag_tree_provider
        self._tags_for_path_provider = tags_for_path_provider
        self._set_tag_callback = set_tag_callback
        self._rename_callback = rename_callback
        self._metadata_provider = metadata_provider
        self._comment_save_callback = comment_save_callback
        self._preview_pixmap_provider = preview_pixmap_provider
        self._write_enabled_provider = write_enabled_provider
        self._write_disabled_tooltip_provider = write_disabled_tooltip_provider
        self._tag_write_enabled_provider = tag_write_enabled_provider
        self._preview_pixmap: QPixmap | None = None
        self._current_tags: set[str] = set()
        self._current_comment = ""
        self._updating_comment = False
        self._updating_name = False
        self._section_title_labels: list[QLabel] = []
        self._separator_lines: list[QFrame] = []
        self._basic_label_widgets: list[QLabel] = []
        self._theme_colors = current_panel_colors()
        super().__init__(parent)

    def _writes_allowed(self, path: str | None = None) -> bool:
        if self._write_enabled_provider is None:
            return True
        try:
            if path:
                return bool(self._write_enabled_provider(path))
            return bool(self._write_enabled_provider())
        except TypeError:
            try:
                return bool(self._write_enabled_provider())
            except Exception:
                return False
        except Exception:
            return False

    def _write_disabled_tooltip(self, action: str = "写入操作", path: str | None = None) -> str:
        if self._write_disabled_tooltip_provider is not None:
            try:
                if path:
                    return str(self._write_disabled_tooltip_provider(action, path))
                return str(self._write_disabled_tooltip_provider(action))
            except TypeError:
                try:
                    return str(self._write_disabled_tooltip_provider(action))
                except Exception:
                    pass
            except Exception:
                pass
        return superpicky_root_write_disabled_tooltip(action)

    def _tag_writes_allowed(self) -> bool:
        if self._tag_write_enabled_provider is None:
            return self._writes_allowed()
        try:
            return bool(self._tag_write_enabled_provider())
        except Exception:
            return False

    def _tag_write_disabled_tooltip(self, action: str = "写入操作") -> str:
        return superpicky_sidecar_write_disabled_tooltip(action)

    def create_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame if hasattr(QFrame, "Shape") else QFrame.NoFrame)
        outer.addWidget(scroll)

        content = QWidget(scroll)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(12)

        self.preview_label = QLabel("未选择图片")
        self.preview_label.setAlignment(_AlignCenter)
        self.preview_label.setFixedHeight(_PREVIEW_HEIGHT)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding if hasattr(QSizePolicy, "Policy") else QSizePolicy.Expanding, QSizePolicy.Policy.Fixed if hasattr(QSizePolicy, "Policy") else QSizePolicy.Fixed)
        #layout.addWidget(self.preview_label)

        self.comment_edit = _CommentTextEdit(self._commit_comment_edit)
        self.comment_edit.setFixedHeight(120)
        self.comment_edit.setPlaceholderText("添加注释")
        layout.addWidget(self.comment_edit)

        self.filename_edit = QLineEdit()
        self.filename_edit.setPlaceholderText("文件名")
        self.filename_edit.editingFinished.connect(self._commit_filename_edit)
        layout.addWidget(self.filename_edit)

        location_row = QHBoxLayout()
        location_row.addWidget(QLabel("拍摄地点"))
        self.location_edit = QLineEdit()
        self.location_edit.setPlaceholderText("输入拍摄地点")
        self.location_edit.setAccessibleName("拍摄地点")
        self.location_edit.editingFinished.connect(self._commit_location_edit)
        location_row.addWidget(self.location_edit, stretch=1)
        layout.addLayout(location_row)

        self._add_separator(layout)
        layout.addWidget(self._section_title("标签"))
        self.tags_container = QWidget(content)
        self.tags_layout = QHBoxLayout(self.tags_container)
        self.tags_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_layout.setSpacing(6)
        layout.addWidget(self.tags_container)

        self._add_separator(layout)
        layout.addWidget(self._section_title("基本信息"))
        self.basic_rows: dict[str, QLabel] = {}
        for label in _BASIC_INFO_ROWS:
            self._add_basic_row(layout, label)
            if label == "格式":
                self._add_creative_look_row(layout)

        self._add_separator(layout)
        layout.addWidget(self._section_title("逐只识别"))
        from .per_bird_identification_ui import IndividualBirdsPanel
        self.individual_birds = IndividualBirdsPanel(content)
        layout.addWidget(self.individual_birds)
        layout.addStretch(1)
        scroll.setWidget(content)

    def apply_theme(self, colors: PanelThemeColors | None = None) -> None:
        theme = colors or current_panel_colors()
        self._theme_colors = theme
        self.preview_label.setStyleSheet(
            "QLabel { background: %s; border: 1px solid %s; "
            "border-radius: 8px; color: %s; }"
            % (theme.preview_bg, theme.preview_border, theme.preview_text)
        )
        self.comment_edit.setStyleSheet(
            "QTextEdit { padding: 8px 10px; font-size: 14px; "
            "border: 1px solid %s; border-radius: 7px; }" % theme.input_border
        )
        self.filename_edit.setStyleSheet(
            "QLineEdit { padding: 8px 10px; font-size: 14px; "
            "border: 1px solid %s; border-radius: 7px; }" % theme.input_border
        )
        self.location_edit.setStyleSheet(self.filename_edit.styleSheet())
        for label in self._section_title_labels:
            label.setStyleSheet(
                "color: %s; font-size: 13px; font-weight: 600;" % theme.section_title
            )
        for line in self._separator_lines:
            line.setStyleSheet("color: %s;" % theme.separator)
        for label in self._basic_label_widgets:
            label.setStyleSheet("color: %s; font-size: 13px;" % theme.label_text)
            label.ensurePolished()
        # 同级字段共用标签列，五字清晰度标题也要完整显示。
        label_width = max(64, *(label.fontMetrics().horizontalAdvance(label.text()) + 4
                                for label in self._basic_label_widgets))
        for label in self._basic_label_widgets:
            label.setFixedWidth(label_width)
        for key, label in self.basic_rows.items():
            self._apply_basic_row_style(key, label.text(), label)
        self.individual_birds.refresh_badges()
        # Style existing and future chips through their container. Do not
        # rebuild them here: that rechecks files and can discard focused UI.
        self.tags_container.setStyleSheet(
            "QFrame#svTagChip { border: 1px solid %s; border-radius: 7px; background: %s; }"
            "QLabel#svTagChipLabel { color: %s; font-size: 13px; border: none; background: transparent; }"
            "QToolButton#svTagRemove { color: %s; border: none; font-size: 14px; }"
            "QToolButton#svTagAdd { padding: 5px 10px; border: 1px solid %s; border-radius: 7px; "
            "background: %s; color: %s; font-size: 13px; }"
            "QToolButton#svTagAdd:hover { background: %s; }"
            % (
                theme.chip_border, theme.chip_bg, theme.chip_text, theme.chip_btn,
                theme.button_border, theme.button_bg, theme.button_text, theme.button_hover,
            )
        )

    def refresh_ui(self) -> dict[str, str]:
        t0 = _time.perf_counter()
        path = self.current_photo_path()
        has_file = bool(path and os.path.isfile(path))
        metadata_t0 = _time.perf_counter()
        metadata = self._load_metadata(path) if has_file else {}
        metadata_ms = (_time.perf_counter() - metadata_t0) * 1000.0
        comment = _metadata_comment(metadata)
        can_write = has_file and self._writes_allowed(path)
        self.comment_edit.setEnabled(can_write)
        self.filename_edit.setEnabled(can_write)
        self.location_edit.setEnabled(can_write and self._location_save_callback is not None)
        self._location_path = path if has_file else ""
        self._current_location = shooting_location(metadata)
        self.location_edit.setText(self._current_location)
        self.location_edit.setToolTip("自定义拍摄地点；回车或离开输入框保存，留空可清除。")
        disabled_tip = "" if can_write else self._write_disabled_tooltip("编辑图片信息", path)
        self.comment_edit.setToolTip(disabled_tip if has_file and not can_write else comment)
        self.filename_edit.setToolTip(disabled_tip if has_file and not can_write else path if has_file else "")

        fields_t0 = _time.perf_counter()
        self._updating_comment = True
        try:
            self._current_comment = comment
            self.comment_edit.setText(comment)
            if not (has_file and not can_write):
                self.comment_edit.setToolTip(comment)
        finally:
            self._updating_comment = False

        self._updating_name = True
        try:
            self.filename_edit.setText(Path(path).stem if has_file else "")
            if not (has_file and not can_write):
                self.filename_edit.setToolTip(path if has_file else "")
        finally:
            self._updating_name = False

        fields_ms = (_time.perf_counter() - fields_t0) * 1000.0
        preview_t0 = _time.perf_counter()
        self._load_preview(path if has_file else "")
        preview_ms = (_time.perf_counter() - preview_t0) * 1000.0
        tags_t0 = _time.perf_counter()
        self._current_tags = self._load_current_tags(path) if has_file else set()
        self._rebuild_tag_chips()
        tags_ms = (_time.perf_counter() - tags_t0) * 1000.0
        basic_t0 = _time.perf_counter()
        info = self._load_basic_info(path if has_file else "", metadata=metadata)
        self._set_basic_info(info)
        self._refresh_capture_badges(path if has_file else "")
        self.individual_birds.set_metadata(path if has_file else "", metadata)
        basic_ms = (_time.perf_counter() - basic_t0) * 1000.0
        perf_log(
            _log,
            "[PERF][image_switch][ImageInfoTabPanel_ImageInfo.refresh_ui] path=%r has_file=%s metadata_ms=%.1f fields_ms=%.1f preview_ms=%.1f tags_ms=%.1f basic_ms=%.1f total_ms=%.1f",
            path,
            has_file,
            metadata_ms,
            fields_ms,
            preview_ms,
            tags_ms,
            basic_ms,
            (_time.perf_counter() - t0) * 1000.0,
        )
        return info

    def _refresh_capture_badges(self, path: str) -> None:
        if self._capture_info_future is not None:
            self._capture_info_future.cancel()
            self._capture_info_future = None
        self.compression_badge.hide()
        self.creative_look_row.hide()
        suffix = Path(path).suffix.lower()
        if suffix not in SONY_CAPTURE_EXTENSIONS or not self._run_metadata_task:
            return

        def show(info: SonyCaptureInfo) -> None:
            if self._capture_info_future is not future or path != self.current_photo_path():
                return
            self._capture_info_future = None
            if info.compression:
                background = {
                    "无损 L": "#146044", "无损 M": "#176270", "无损 S": "#324F87",
                    "无损": "#24674C", "有损": "#89501F", "未压缩": "#57477C",
                }.get(info.compression, "#555D66")
                self.compression_badge.set_badge(info.compression, background, "#FFFFFF")
                self.compression_badge.show()
            if info.creative_look:
                self.creative_look_badge.set_badge(info.creative_look, "palette(highlight)",
                                                  "palette(highlighted-text)")
                self.creative_look_badge.setAccessibleName(f"机内创意外观 {info.creative_look}")
                self.creative_look_row.show()

        unavailable = SonyCaptureInfo(compression="压缩未知" if suffix == ".arw" else "")
        future = self._run_metadata_task(lambda: read_sony_capture_info(path), show,
                                         lambda _exc: show(unavailable))
        self._capture_info_future = future

    def refresh_photo_tags(self) -> None:
        """Apply asynchronous tag results without resetting editable drafts."""
        path = self.current_photo_path()
        self._current_tags = self._load_current_tags(path) if path else set()
        self._rebuild_tag_chips()

    def refresh_metadata_fields(self) -> None:
        """Apply cached background metadata while preserving editable drafts."""
        path = self.current_photo_path()
        if not path or not os.path.isfile(path):
            return
        metadata = self._load_metadata(path)
        location = shooting_location(metadata)
        has_location_draft = self.location_edit.text().strip() != self._current_location
        self._current_location = location
        if not has_location_draft and self.location_edit.text() != location:
            self.location_edit.setText(location)
        comment = _metadata_comment(metadata)
        has_comment_draft = self.comment_edit.toPlainText().strip() != self._current_comment
        self._current_comment = comment
        if not has_comment_draft:
            self._updating_comment = True
            try:
                if self.comment_edit.toPlainText() != comment:
                    self.comment_edit.setPlainText(comment)
                if self.comment_edit.isEnabled():
                    self.comment_edit.setToolTip(comment)
            finally:
                self._updating_comment = False
        self._set_basic_info(self._load_basic_info(path, metadata=metadata))
        self.individual_birds.set_metadata(path, metadata)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)

    def _section_title(self, text: str) -> QLabel:
        label = QLabel(text)
        self._section_title_labels.append(label)
        return label

    def _add_separator(self, layout: QVBoxLayout) -> None:
        line = QFrame()
        if hasattr(QFrame, "Shape"):
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Plain)
        else:
            line.setFrameShape(QFrame.HLine)
            line.setFrameShadow(QFrame.Plain)
        self._separator_lines.append(line)
        layout.addWidget(line)

    def _add_basic_row(self, layout: QVBoxLayout, label_text: str) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        label = QLabel(label_text)
        label.setFixedWidth(64)
        self._basic_label_widgets.append(label)
        badge_class = {"稀有度": RarityBadge, "保护等级": ConservationBadge}.get(label_text)
        value = badge_class(self) if badge_class else QLabel("—" if label_text in _PART_SCORE_ROWS else "-")
        value.setWordWrap(not bool(badge_class))
        if not badge_class:
            value.setStyleSheet("color: %s; font-size: 13px;" % self._theme_colors.value_text)
        row.addWidget(label)
        if label_text == "稀有度":
            row.addWidget(value)
            row.addStretch(1)
            self.rarity_edit_button = QToolButton(self)
            self.rarity_edit_button.setText("修改稀有度")
            self.rarity_edit_button.setToolTip("一键选择稀有度档位，或输入 0–100 分")
            self.rarity_edit_button.clicked.connect(self._edit_rarity)
            row.addWidget(self.rarity_edit_button)
        elif label_text == "格式":
            row.addWidget(value)
            self.compression_badge = InfoBadge(self)
            self.compression_badge.setAccessibleName("RAW 压缩级别")
            self.compression_badge.hide()
            row.addWidget(self.compression_badge)
            row.addStretch(1)
        elif badge_class:
            row.addWidget(value)
            row.addStretch(1)
        else:
            row.addWidget(value, stretch=1)
        if label_text == "拼音":
            self.pinyin_update_button = QToolButton(self)
            self.pinyin_update_button.setText("更新拼音")
            self.pinyin_update_button.setToolTip("根据已有鸟名补全带声调拼音并保存到 XMP")
            self.pinyin_update_button.clicked.connect(self._update_pinyin)
            self.pinyin_update_button.hide()
            row.addWidget(self.pinyin_update_button)
        layout.addLayout(row)
        self.basic_rows[label_text] = value

    def _add_creative_look_row(self, layout: QVBoxLayout) -> None:
        self.creative_look_row = QWidget()
        row = QHBoxLayout(self.creative_look_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        label = QLabel("机内外观")
        self._basic_label_widgets.append(label)
        row.addWidget(label)
        self.creative_look_badge = InfoBadge(self.creative_look_row)
        self.creative_look_badge.setToolTip("拍摄时相机记录的索尼创意外观")
        row.addWidget(self.creative_look_badge)
        row.addStretch(1)
        layout.addWidget(self.creative_look_row)
        self.creative_look_row.hide()

    def _load_preview(self, path: str) -> None:
        # The preview label is intentionally not part of the layout.  Do not
        # fetch or scale another pixmap on every selection merely to populate a
        # hidden widget; the main PreviewPanel already owns image rendering.
        self._preview_pixmap = None

    def _update_preview_pixmap(self) -> None:
        return

    def _load_available_tags(self) -> list[str]:
        try:
            return list(self._available_tags_provider())
        except Exception as exc:
            QMessageBox.warning(self, "TAG", f"读取标签配置失败：\n{exc}")
            return []

    def _load_available_tag_tree(self) -> list[TagTreeNode]:
        if self._available_tag_tree_provider is not None:
            try:
                return list(self._available_tag_tree_provider())
            except Exception as exc:
                QMessageBox.warning(self, "TAG", f"读取标签配置失败：\n{exc}")
                return []
        return [TagTreeNode(name=tag) for tag in self._load_available_tags()]

    def _load_current_tags(self, path: str) -> set[str]:
        try:
            return set(self._tags_for_path_provider(path))
        except Exception as exc:
            QMessageBox.warning(self, "TAG", f"读取当前照片标签失败：\n{exc}")
            return set()

    def _clear_tag_layout(self) -> None:
        while self.tags_layout.count():
            item = self.tags_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _rebuild_tag_chips(self) -> None:
        self._clear_tag_layout()
        path = self.current_photo_path()
        has_file = bool(path and os.path.isfile(path))
        can_write = has_file and self._tag_writes_allowed()
        tags = sorted(self._current_tags)
        if not tags:
            btn = self._make_add_tag_button("＋ 添加标签")
            btn.setEnabled(can_write)
            if has_file and not can_write:
                mark_write_action_disabled(btn, self._tag_write_disabled_tooltip("添加标签"))
            self.tags_layout.addWidget(btn, stretch=1)
            return

        for tag in tags:
            chip = self._make_tag_chip(tag)
            self.tags_layout.addWidget(chip)
        btn_add = self._make_add_tag_button("＋")
        btn_add.setFixedWidth(32)
        btn_add.setEnabled(can_write)
        if has_file and not can_write:
            btn_add.setToolTip(self._tag_write_disabled_tooltip("添加标签"))
        self.tags_layout.addWidget(btn_add)
        self.tags_layout.addStretch(1)

    def _make_tag_chip(self, tag: str) -> QWidget:
        chip = QFrame()
        chip.setObjectName("svTagChip")
        layout = QHBoxLayout(chip)
        layout.setContentsMargins(9, 4, 5, 4)
        layout.setSpacing(5)
        label = QLabel(tag)
        label.setObjectName("svTagChipLabel")
        btn = QToolButton(chip)
        btn.setText("×")
        btn.setToolTip(f"删除标签「{tag}」")
        can_write = bool(self.current_photo_path() and os.path.isfile(self.current_photo_path()) and self._tag_writes_allowed())
        btn.setEnabled(can_write)
        if not can_write:
            btn.setToolTip(self._tag_write_disabled_tooltip("删除标签"))
        btn.setAutoRaise(True)
        btn.setObjectName("svTagRemove")
        btn.clicked.connect(lambda checked=False, t=tag: self._set_current_tag(t, False))
        layout.addWidget(label)
        layout.addWidget(btn)
        return chip

    def _make_add_tag_button(self, text: str) -> QToolButton:
        btn = QToolButton()
        btn.setText(str(text or ""))
        btn.setToolTip("添加标签")
        btn.setAutoRaise(False)
        btn.setObjectName("svTagAdd")
        btn.clicked.connect(lambda checked=False, b=btn: self._show_add_tag_menu(b))
        return btn

    def _show_add_tag_menu(self, button: QToolButton) -> None:
        path = self.current_photo_path()
        if not path or not os.path.isfile(path):
            return
        if not self._tag_writes_allowed():
            QMessageBox.warning(self, "写入失败", self._tag_write_disabled_tooltip("添加标签"))
            return
        available = self._load_available_tags()
        addable = [tag for tag in available if tag not in self._current_tags]
        menu = QMenu(self)
        if not available:
            act = menu.addAction("tags.cfg 未配置")
            act.setEnabled(False)
        elif not addable:
            act = menu.addAction("没有可添加的标签")
            act.setEnabled(False)
        else:
            add_filterable_tag_actions(
                menu,
                addable,
                lambda tag, checked=False: self._set_current_tag(tag, True),
                tag_tree=self._load_available_tag_tree(),
            )
        _exec_menu(menu, button.mapToGlobal(button.rect().bottomLeft()))

    def _set_current_tag(self, tag: str, enabled: bool) -> None:
        path = self.current_photo_path()
        if not path:
            return
        if not self._tag_writes_allowed():
            QMessageBox.warning(self, "写入失败", self._tag_write_disabled_tooltip("保存标签"))
            self.refresh_current_photo()
            return
        try:
            self._set_tag_callback([path], tag, enabled)
        except Exception as exc:
            QMessageBox.warning(self, "TAG", f"保存标签失败：\n{exc}")
            return
        self.refresh_current_photo()

    def _commit_location_edit(self) -> None:
        path = self.current_photo_path()
        # 非活动页可能已切换逻辑照片，不能把上一张的草稿写到新照片。
        if not path or path != self._location_path or self._location_save_callback is None:
            return
        text = self.location_edit.text().strip()
        if text == self._current_location:
            return
        try:
            if not self._writes_allowed(path):
                raise PermissionError(self._write_disabled_tooltip("保存拍摄地点", path))
            saved = self._location_save_callback(path, text)
            if self._watch_metadata_commit(saved, path, text, "location"):
                return
            if not saved:
                raise OSError("拍摄地点保存失败。")
        except Exception as exc:
            QMessageBox.warning(self, "拍摄地点保存失败", str(exc))
            return
        self._current_location = text
        # 只更新地点，保留备注/文件名草稿和当前预览。
        self.location_edit.setText(text)

    def _commit_comment_edit(self) -> None:
        if self._updating_comment:
            return
        path = self.current_photo_path()
        if not path:
            return
        if not self._writes_allowed(path):
            QMessageBox.warning(self, "写入失败", self._write_disabled_tooltip("保存注释", path))
            self.refresh_current_photo()
            return
        comment = self.comment_edit.toPlainText().strip()
        if comment == self._current_comment:
            return
        if self._comment_save_callback is None:
            QMessageBox.warning(self, "注释", "当前没有可用的注释保存器。")
            self.refresh_current_photo()
            return
        try:
            saved = self._comment_save_callback(path, comment)
            if self._watch_metadata_commit(saved, path, comment, "comment"):
                return
        except Exception as exc:
            QMessageBox.warning(self, "注释保存失败", str(exc))
            self.refresh_current_photo()
            return
        if not saved:
            QMessageBox.warning(self, "注释保存失败", "无法写入 EXIF 或 sidecar。")
            self.refresh_current_photo()
            return
        self._current_comment = comment
        self.refresh_current_photo()

    def _watch_metadata_commit(self, result, path, text, field) -> bool:
        """Keep drafts until SQLite commit; late receipts never change another photo."""
        from concurrent.futures import Future
        if not isinstance(result, Future):
            return False
        from app_common.file_browser._metadata_commit import get_metadata_commit_bridge

        attribute = "_pending_" + field + "_commit"
        setattr(self, attribute, result)

        def committed(_receipt):
            if getattr(self, attribute, None) is not result:
                return
            setattr(self, attribute, None)
            if self.current_photo_path() != path:
                return
            setattr(self, "_current_" + field, text)
            self.refresh_metadata_fields()

        def failed(exc):
            if getattr(self, attribute, None) is result:
                setattr(self, attribute, None)
            QMessageBox.warning(self, "元数据保存失败", str(exc))

        get_metadata_commit_bridge(self).watch(result, committed, failed)
        return True

    def _commit_filename_edit(self) -> None:
        if self._updating_name:
            return
        path = self.current_photo_path()
        if not path:
            return
        if not self._writes_allowed(path):
            QMessageBox.warning(self, "写入失败", self._write_disabled_tooltip("重命名", path))
            self.refresh_current_photo()
            return
        requested_name = self.filename_edit.text().strip()
        if not requested_name or requested_name == Path(path).stem:
            self.refresh_current_photo()
            return
        try:
            new_path = self._rename_callback(path, requested_name)
        except Exception as exc:
            QMessageBox.warning(self, "重命名失败", str(exc))
            self.refresh_current_photo()
            return
        from concurrent.futures import Future
        if isinstance(new_path, Future):
            from app_common.file_browser._metadata_commit import get_metadata_commit_bridge
            get_metadata_commit_bridge(self).watch(
                new_path,
                lambda renamed: self.on_photo_selected(renamed) if self.current_photo_path() == path else None,
                lambda exc: QMessageBox.warning(self, "重命名失败", str(exc)),
            )
            return
        if new_path:
            self.on_photo_selected(new_path)

    def _load_basic_info(self, path: str, *, metadata: dict | None = None) -> dict[str, str]:
        if not path or not os.path.isfile(path):
            return _empty_basic_info()

        p = Path(path)
        try:
            stat = p.stat()
        except OSError:
            stat = None
        metadata = metadata if isinstance(metadata, dict) else self._load_metadata(path)
        width, height = self._image_size(path, metadata=metadata)
        created_ts = getattr(stat, "st_birthtime", None) if stat is not None else None
        if created_ts is None and stat is not None:
            created_ts = stat.st_ctime

        rarity, iucn = rarity_metadata(metadata)
        sharpness = bird_sharpness_from_meta(metadata)
        part_scores = (sharpness.head_score, sharpness.body_score, sharpness.mean_score) if sharpness else (None,) * 3
        info = {
            "稀有度": f"{rarity:g}" if rarity is not None else "-",
            "保护等级": f"{iucn} · {IUCN_LABELS[iucn]}" if iucn in IUCN_LABELS else iucn or "-",
            "鸟名": bird_name(metadata) or _metadata_species_text(metadata) or "-",
            "拼音": stored_pinyin(metadata) or "-",
            #"文件夹": str(p.parent),
            "评分": _rating_text(metadata.get("rating")),
            "尺寸": f"{width} × {height}" if width and height else "-",
            "文件大小": _format_file_size(stat.st_size if stat is not None else None),
            "格式": "RAW（ARW）" if p.suffix.lower() == ".arw" else (p.suffix[1:] or "-").upper(),
            "拍摄时间": _metadata_capture_time_text(metadata) or "-",
            "快门": _metadata_shutter_text(metadata) or "-",
            "光圈": _metadata_aperture_text(metadata) or "-",
            "ISO": _metadata_iso_text(metadata) or "-",
            "焦距": _metadata_focal_length_text(metadata) or "-",
            "相机": _metadata_camera_model_text(metadata) or "-",
            "镜头": _metadata_lens_model_text(metadata) or "-",
            "连拍": _metadata_burst_text(metadata) or "-",
            "锐度": _metadata_sharpness_text(metadata) or "-",
            "鸟清晰度": _bird_sharpness_text(metadata) or "-",
            "美学": _metadata_aesthetic_text(metadata) or "-",
            "对焦": _metadata_focus_status_text(metadata) or "-",
            "添加日期": _format_timestamp(stat.st_ctime if stat is not None else None),
            "创建日期": _format_timestamp(created_ts),
            "修改日期": _format_timestamp(stat.st_mtime if stat is not None else None),
        }
        info.update({label: "—" if value is None else f"{value:.{1 if index == 2 else 0}f}"
                     for index, (label, value) in enumerate(zip(_PART_SCORE_ROWS, part_scores))})
        return {label: str(info.get(label) or "-") for label in _BASIC_INFO_ROWS}

    def _load_metadata(self, path: str) -> dict:
        if self._metadata_provider is None:
            return {}
        try:
            data = self._metadata_provider(path)
        except Exception:
            return {}
        return dict(data) if isinstance(data, dict) else {}

    @staticmethod
    def _positive_dimension(value) -> int | None:
        if isinstance(value, (int, float)):
            parsed = int(value)
            return parsed if parsed > 0 else None
        match = re.search(r"\d+", str(value or ""))
        if not match:
            return None
        try:
            parsed = int(match.group(0))
        except Exception:
            return None
        return parsed if parsed > 0 else None

    @classmethod
    def _metadata_image_size(cls, metadata: dict | None) -> tuple[int | None, int | None]:
        width = cls._positive_dimension(_metadata_value_from_candidates(
            metadata,
            "width",
            "image_width",
            "ImageWidth",
            "ExifImageWidth",
            "EXIF:ExifImageWidth",
            "ExifIFD:ExifImageWidth",
            "File:ImageWidth",
            "RawImageWidth",
            "SourceImageWidth",
            "original_width",
        ))
        height = cls._positive_dimension(_metadata_value_from_candidates(
            metadata,
            "height",
            "image_height",
            "ImageHeight",
            "ExifImageHeight",
            "ExifImageLength",
            "EXIF:ExifImageHeight",
            "EXIF:ExifImageLength",
            "ExifIFD:ExifImageHeight",
            "ExifIFD:ExifImageLength",
            "File:ImageHeight",
            "RawImageHeight",
            "SourceImageHeight",
            "original_height",
        ))
        if width and height:
            return width, height
        pair = _metadata_value_from_candidates(
            metadata,
            "ImageSize",
            "Composite:ImageSize",
            "ExifImageSize",
        )
        numbers = re.findall(r"\d+", str(pair or ""))
        if len(numbers) >= 2:
            pair_width = cls._positive_dimension(numbers[0])
            pair_height = cls._positive_dimension(numbers[1])
            if pair_width and pair_height:
                return pair_width, pair_height
        return width, height

    def _image_size(
        self,
        path: str,
        *,
        metadata: dict | None = None,
    ) -> tuple[int | None, int | None]:
        metadata_width, metadata_height = self._metadata_image_size(metadata)
        if metadata_width and metadata_height:
            return metadata_width, metadata_height
        psd_size = read_psd_composite_size(path)
        if psd_size is not None:
            return psd_size
        try:
            reader = QImageReader(path)
            size = reader.size()
            if size is not None and size.isValid():
                width, height = int(size.width()), int(size.height())
                if width > 0 and height > 0:
                    return width, height
        except Exception:
            pass
        if self._preview_pixmap_provider is not None:
            try:
                # PreviewPanel only exposes this provider after a true full
                # preview is loaded; quick-tier pixmaps are deliberately hidden.
                pixmap = self._preview_pixmap_provider(path)
            except Exception:
                pixmap = None
            if pixmap is not None and not pixmap.isNull():
                return int(pixmap.width()), int(pixmap.height())
        return None, None

    def _edit_rarity(self) -> None:
        path = self.current_photo_path()
        if path and self._rarity_edit_callback is not None and self._writes_allowed(path):
            self._rarity_edit_callback(path, self.rarity_edit_button)

    def _update_pinyin(self) -> None:
        path = self.current_photo_path()
        if path and self._pinyin_update_callback is not None and self._writes_allowed(path):
            self._pinyin_update_callback(path)

    def _set_basic_info(self, info: dict[str, str]) -> None:
        path = self.current_photo_path()
        self.rarity_edit_button.setEnabled(bool(path and os.path.isfile(path) and self._rarity_edit_callback is not None and self._writes_allowed(path)))
        has_name = info.get("鸟名", "-") not in ("", "-")
        missing = info.get("拼音", "-") in ("", "-")
        self.pinyin_update_button.setVisible(has_name and missing)
        self.pinyin_update_button.setEnabled(self._pinyin_update_callback is not None and self._writes_allowed(self.current_photo_path()))
        for key, label in self.basic_rows.items():
            value = str(info.get(key) or ("—" if key in _PART_SCORE_ROWS else "-"))
            if key == "稀有度":
                label.set_score(value)
            elif key == "保护等级":
                label.set_category(value)
            else:
                label.setText(value)
                label.setToolTip(value if key == "文件夹" else "")
            self._apply_basic_row_style(key, value, label)

    def _apply_basic_row_style(self, key: str, value: str, label: QLabel) -> None:
        if isinstance(label, MetadataBadge):
            label.refresh_style()
        elif key == "对焦" and value and value != "-":
            label.setStyleSheet(f"color: {_focus_status_text_color(value)}; font-size: 13px;")
        else:
            label.setStyleSheet("color: %s; font-size: 13px;" % self._theme_colors.value_text)


__all__ = [
    "ImageInfoTabPanel_ImageInfo",
]
