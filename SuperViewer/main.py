#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Super Viewer - 图片元信息查看器
支持拖拽图片到窗口，预览图像并展示扩展元信息面板。
"""

import json
import os
import sys
import shutil
import re
import subprocess
import tempfile
import threading
import time as _time
from pathlib import Path


def _ensure_default_log_file_env() -> None:
    if os.environ.get("APP_COMMON_LOG_FILE", "").strip():
        return
    try:
        repo_root = Path(__file__).resolve().parent.parent
        log_dir = repo_root / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        os.environ["APP_COMMON_LOG_FILE"] = str(log_dir / "SuperViewer.log")
    except OSError:
        return


_ensure_default_log_file_env()

# Must precede app_common widgets and every Qt import. This also covers the
# eager SuperViewer package import used by `python -m SuperViewer.entry`.
if __package__:
    from .superviewer.windows_runtime import preload_windows_runtime
else:
    from superviewer.windows_runtime import preload_windows_runtime

preload_windows_runtime()

from app_common.toggle_button import ToggleToolButton
from app_common.preview_toolbar import ViewportOverlayTools
from app_common import show_about_dialog, load_about_images, load_about_info
from app_common.log import get_logger
from app_common.perf_probe import elapsed_ms, perf_counter, perf_log
from app_common.exif_io import (
    PhotoMetaDataXMP,
    close_exiftool_process,
    shutdown_exiftool_process,
    find_same_stem_xmp_sidecar,
    _get_exiftool_tag_target,
)
from app_common.file_browser import DirectoryBrowserWidget
from app_common.file_browser._browser_core import _get_cached_actual_path
from app_common.image_formats import HEIF_EXTENSIONS, IMAGE_EXTENSIONS, RAW_EXTENSIONS
from app_common.video import is_video
from app_common.preview_canvas import (
    PREVIEW_COMPOSITION_GRID_LINE_WIDTHS,
    PREVIEW_COMPOSITION_GRID_MODES,
    configure_preview_scale_preset_combo,
    normalize_preview_composition_grid_line_width,
    normalize_preview_composition_grid_mode,
    sync_preview_scale_preset_combo,
)
from app_common.send_to_app import (
    ensure_file_open_aware_application,
    get_initial_file_list_from_argv,
    install_file_open_handler,
    send_file_list_to_running_app,
    SingleInstanceReceiver,
    send_files_to_app,
    get_external_apps,
    external_app_display_name,
)
from app_common.send_to_app.settings_ui import show_external_apps_settings_dialog
from app_common.superviewer_user_options import (
    USER_OPTIONS_FILENAME,
    PERSISTENT_THUMB_SIZE_LEVELS,
    KEY_NAVIGATION_FPS_OPTIONS,
    KEY_PERF_PROBES_ENABLED,
    get_user_options_path,
    get_runtime_user_options,
    get_keep_view_on_switch,
    save_user_options,
    reload_runtime_user_options,
    apply_runtime_user_options,
)

# 开发时从包内相对导入，打包后 entry/main 作为顶层脚本无父包，改用绝对导入 superviewer
try:
    from .superviewer import (
        APP_INFO as _SUPERVIEWER_APP_INFO,
        DEFAULT_APP_NAME as _SUPERVIEWER_DEFAULT_APP_NAME,
        __version__ as _SUPERVIEWER_VERSION,
    )
    from .superviewer.exif_helpers import (
        META_DESCRIPTION_TAG_ID,
        META_IFD_NAME,
        META_TITLE_TAG_ID,
        apply_tag_priority,
        load_all_exif,
        exif_rows_from_metadata,
        load_display_description,
        load_display_title,
        load_exif_piexif,
        load_tag_priority_from_settings,
        load_preview_grid_mode_from_settings,
        load_preview_grid_line_width_from_settings,
        save_preview_grid_mode_to_settings,
        save_preview_grid_line_width_to_settings,
        _format_exception_message,
        _normalize_meta_edit_text,
    )
    from .superviewer.paths_settings import (
        _build_main_window_title,
        _get_app_dir,
        _get_app_icon_path,
        _get_about_config_resource_path,
        _apply_runtime_app_identity,
        _get_product_display_name,
        _get_resource_path,
        load_auto_focus_center_from_settings,
        save_auto_focus_center_to_settings,
        load_include_subdirectories_from_settings,
        save_include_subdirectories_to_settings,
        load_main_splitter_state_from_settings,
        load_last_selected_directory_from_settings,
        save_main_splitter_state_to_settings,
        save_last_selected_directory_to_settings,
    )
    from .superviewer.focus_preview_loader import (
        _load_exifread_metadata_for_focus,
        _load_focus_box_for_preview,
        _load_preview_pixmap_for_canvas,
        _resolve_focus_calc_image_size,
    )
    from .superviewer.focus_box_loader import FocusBoxLoader
    from .superviewer.video_preview import MediaPreviewPanel as PreviewPanel, VideoInfoPanel
    from .superviewer.qt_compat import QStackedWidget
    from .superviewer.image_info_tabs import (
        ImageInfoTabPanel_EXIF,
        ImageInfoTabPanel_ImageInfo,
        ImageInfoTabPanel_Tags,
        ImageInfoTabWidget,
        ImageInfoTabPanel_CameraRaw,
        ImageInfoTabPanel_ColorAdjust,
    )
    from .superviewer.photo_edit_controller import PhotoEditController
    from .superviewer.photo_edit_preview import PhotoEditPreviewBridge, render_for_viewer
    from .superviewer.super_viewer_user_options_dialog import SuperViewerUserOptionsDialog
    from .superviewer.tagged_file_list import SuperViewerTaggedFileListPanel
    from .superviewer.bird_sharpness_controller import BirdSharpnessController
    from .superviewer.bird_body_controller import BirdBodyController
    from .superviewer.bird_archive_ui import BirdArchiveController, archive_action
    from .superviewer.denoise_controller import DenoiseController
    from .superviewer.bird_identification_controller import BirdIDController
    from .superviewer.per_bird_identification_ui import IndividualBirdHover
    from .superviewer.bird_pinyin_controller import PinyinController
    from .superviewer.shooting_location_controller import ShootingLocationController
    from .superviewer.capture_time_controller import CaptureTimeController
    from .superviewer.rarity_controller import RarityController
    from .superviewer.burst_info_controller import BurstInfoController
    from .superviewer.video_frame_export_controller import VideoFrameExportController
    from .superviewer.image_png_export_controller import ImagePngExportController
    from .superviewer.directory_file_controller import DirectoryFileController
    from .superviewer.file_drag_views import ViewerDirectoryBrowser
    from .superviewer.preview_key_router import PreviewKeyRouter
    from .superviewer.viewer_ab_preview import ViewerABPreview
    from .superviewer.tag_history_actions import TagHistoryActions
    from .superviewer.file_move_actions import FileMoveHistoryActions
    from .superviewer.send_to_toolbar import create_send_to_toolbar, rebuild_send_to_toolbar
    from .superviewer.view_layout import ViewerMainSplitter, add_layout_toolbar
    from .superviewer.process_toolbar import ProcessToolbar
    from .superviewer.metadata_edit_sync import sync_saved_xmp_edit
    from .superviewer.ui_theme import get_ui_theme_manager, install_app_theme, panel_theme_colors
    from .superviewer import qt_compat
    from .superviewer.qt_compat import (
        QAction,
        QApplication,
        QColor,
        QComboBox,
        QDialog,
        QFileDialog,
        QHBoxLayout,
        QIcon,
        QLabel,
        QMainWindow,
        QMessageBox,
        QPainter,
        QPen,
        QPixmap,
        QTimer,
        QVBoxLayout,
        QWidget,
    )
except ImportError:
    from superviewer import (
        APP_INFO as _SUPERVIEWER_APP_INFO,
        DEFAULT_APP_NAME as _SUPERVIEWER_DEFAULT_APP_NAME,
        __version__ as _SUPERVIEWER_VERSION,
    )
    from superviewer.exif_helpers import (
        META_DESCRIPTION_TAG_ID,
        META_IFD_NAME,
        META_TITLE_TAG_ID,
        apply_tag_priority,
        load_all_exif,
        exif_rows_from_metadata,
        load_display_description,
        load_display_title,
        load_exif_piexif,
        load_tag_priority_from_settings,
        load_preview_grid_mode_from_settings,
        load_preview_grid_line_width_from_settings,
        save_preview_grid_mode_to_settings,
        save_preview_grid_line_width_to_settings,
        _format_exception_message,
        _normalize_meta_edit_text,
    )
    from superviewer.paths_settings import (
        _build_main_window_title,
        _get_app_dir,
        _get_app_icon_path,
        _get_about_config_resource_path,
        _apply_runtime_app_identity,
        _get_product_display_name,
        _get_resource_path,
        load_auto_focus_center_from_settings,
        save_auto_focus_center_to_settings,
        load_include_subdirectories_from_settings,
        save_include_subdirectories_to_settings,
        load_main_splitter_state_from_settings,
        load_last_selected_directory_from_settings,
        save_main_splitter_state_to_settings,
        save_last_selected_directory_to_settings,
    )
    from superviewer.focus_preview_loader import (
        _load_exifread_metadata_for_focus,
        _load_focus_box_for_preview,
        _load_preview_pixmap_for_canvas,
        _resolve_focus_calc_image_size,
    )
    from superviewer.focus_box_loader import FocusBoxLoader
    from superviewer.video_preview import MediaPreviewPanel as PreviewPanel, VideoInfoPanel
    from superviewer.qt_compat import QStackedWidget
    from superviewer.image_info_tabs import (
        ImageInfoTabPanel_EXIF,
        ImageInfoTabPanel_ImageInfo,
        ImageInfoTabPanel_Tags,
        ImageInfoTabWidget,
        ImageInfoTabPanel_CameraRaw,
        ImageInfoTabPanel_ColorAdjust,
    )
    from superviewer.photo_edit_controller import PhotoEditController
    from superviewer.photo_edit_preview import PhotoEditPreviewBridge, render_for_viewer
    from superviewer.super_viewer_user_options_dialog import SuperViewerUserOptionsDialog
    from superviewer.tagged_file_list import SuperViewerTaggedFileListPanel
    from superviewer.bird_sharpness_controller import BirdSharpnessController
    from superviewer.bird_body_controller import BirdBodyController
    from superviewer.bird_archive_ui import BirdArchiveController, archive_action
    from superviewer.denoise_controller import DenoiseController
    from superviewer.bird_identification_controller import BirdIDController
    from superviewer.per_bird_identification_ui import IndividualBirdHover
    from superviewer.bird_pinyin_controller import PinyinController
    from superviewer.shooting_location_controller import ShootingLocationController
    from superviewer.capture_time_controller import CaptureTimeController
    from superviewer.rarity_controller import RarityController
    from superviewer.burst_info_controller import BurstInfoController
    from superviewer.video_frame_export_controller import VideoFrameExportController
    from superviewer.image_png_export_controller import ImagePngExportController
    from superviewer.directory_file_controller import DirectoryFileController
    from superviewer.file_drag_views import ViewerDirectoryBrowser
    from superviewer.preview_key_router import PreviewKeyRouter
    from superviewer.viewer_ab_preview import ViewerABPreview
    from superviewer.tag_history_actions import TagHistoryActions
    from superviewer.file_move_actions import FileMoveHistoryActions
    from superviewer.send_to_toolbar import create_send_to_toolbar, rebuild_send_to_toolbar
    from superviewer.view_layout import ViewerMainSplitter, add_layout_toolbar
    from superviewer.process_toolbar import ProcessToolbar
    from superviewer.metadata_edit_sync import sync_saved_xmp_edit
    from superviewer.ui_theme import get_ui_theme_manager, install_app_theme, panel_theme_colors
    from superviewer import qt_compat
    from superviewer.qt_compat import (
        QAction,
        QApplication,
        QColor,
        QComboBox,
        QDialog,
        QFileDialog,
        QHBoxLayout,
        QIcon,
        QLabel,
        QMainWindow,
        QMessageBox,
        QPainter,
        QPen,
        QPixmap,
        QTimer,
        QVBoxLayout,
        QWidget,
    )

PREVIEW_GRID_MODE_ITEMS = (
    ("none", "构图线：不显示"),
    ("thirds", "构图线：均分九宫格"),
    ("golden_thirds", "构图线：黄金分割九宫格"),
    ("square", "构图线：方格网格"),
    ("diag_square", "构图线：对角线 + 方格"),
    ("crosshair", "构图线：中心十字线"),
)
PREVIEW_GRID_MODE_COMBO_WIDTH = 190
PREVIEW_GRID_LINE_WIDTH_COMBO_WIDTH = 120
PREVIEW_SCALE_COMBO_WIDTH = 96


def _build_preview_grid_line_width_icon(width: int) -> QIcon:
    """生成线宽预览图标，便于在下拉框里直观看到粗细。"""
    line_width = normalize_preview_composition_grid_line_width(width)
    pixmap = QPixmap(56, 16)
    pixmap.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    except Exception:
        pass
    pen = QPen(QColor(0, 0, 0, 112))
    pen.setWidth(line_width)
    if hasattr(pen, "setCosmetic"):
        pen.setCosmetic(True)
    painter.setPen(pen)
    y = pixmap.height() / 2.0
    painter.drawLine(6, int(round(y)), pixmap.width() - 6, int(round(y)))
    painter.end()
    return QIcon(pixmap)


_log = get_logger("main")


def _load_superviewer_about_info() -> dict:
    return _SUPERVIEWER_APP_INFO.about_info(load_about_info(
        _get_about_config_resource_path(),
        app_name=_SUPERVIEWER_DEFAULT_APP_NAME,
        version=_SUPERVIEWER_VERSION,
    ))


def _norm_paths_for_compare(paths: object) -> set[str]:
    if isinstance(paths, (str, os.PathLike)):
        values = [paths]
    else:
        try:
            values = list(paths or [])  # type: ignore[arg-type]
        except TypeError:
            values = []
    normalized: set[str] = set()
    for path in values:
        if path:
            normalized.add(os.path.normcase(os.path.normpath(os.fspath(path))))
    return normalized


class MainWindow(QMainWindow):
    def __init__(self, initial_received_files=None):
        super().__init__()
        self._shutdown_requested = False
        self._shutdown_finalized = False
        self._shutdown_started_at: float | None = None
        self._shutdown_pending_state: tuple[bool, ...] | None = None
        self._ab_pre_sizes: list[int] | None = None
        self._focus_display_panel = None
        self._exiftool_shutdown_thread: threading.Thread | None = None
        self._exiftool_shutdown_done = threading.Event()
        info = _load_superviewer_about_info()
        self.setWindowTitle(_build_main_window_title(info))
        self.setMinimumSize(900, 600)
        self.resize(1500, 960)
        self._tag_history_actions = TagHistoryActions(self)
        self._move_history_actions = FileMoveHistoryActions(self)
        self._init_menu_bar()
        self._edit_toolbar = self._tag_history_actions.create_toolbar(self)
        self.addToolBar(self._edit_toolbar)
        self._send_to_toolbar = create_send_to_toolbar(self)
        self.addToolBar(self._send_to_toolbar)
        self._rebuild_send_to_toolbar()
        add_layout_toolbar(self, self._apply_default_view_layout, self._apply_selection_layout)
        self._main_splitter_state_save_timer = QTimer(self)
        self._main_splitter_state_save_timer.setSingleShot(True)
        self._main_splitter_state_save_timer.timeout.connect(self._save_main_splitter_state)
        self._shutdown_retry_timer = QTimer(self)
        self._shutdown_retry_timer.setSingleShot(True)
        self._shutdown_retry_timer.timeout.connect(self.close)
        icon_path = _get_app_icon_path()
        if icon_path:
            self.setWindowIcon(QIcon(icon_path))

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setSpacing(8)
        layout.setContentsMargins(8, 8, 8, 8)

        # 主分割器：目录树 | 文件列表 | 图片预览 | 元信息 Tab
        splitter = ViewerMainSplitter()
        self._main_splitter = splitter

        # ── 面板 1：目录浏览器 ──
        include_subdirectories = load_include_subdirectories_from_settings()
        self._dir_browser = ViewerDirectoryBrowser(include_subdirectories=include_subdirectories)
        self._dir_browser.setMinimumWidth(140)
        splitter.addWidget(self._dir_browser)

        # ── 面板 2：图像文件列表 ──
        self._file_list = SuperViewerTaggedFileListPanel()
        self._file_list.set_include_subdirectories(include_subdirectories)
        self._tag_history_actions.set_panel(self._file_list)
        splitter.addWidget(self._file_list)

        self._pending_dir_browser_sync_file_path = ""
        self._dir_browser_sync_timer = QTimer(self)
        self._dir_browser_sync_timer.setSingleShot(True)
        self._dir_browser_sync_timer.timeout.connect(self._sync_directory_browser_to_pending_file)

        # 连接目录选择 → 文件列表加载
        self._dir_browser.directory_selected.connect(self._on_directory_selected)
        self._dir_browser.include_subdirectories_changed.connect(self._on_include_subdirectories_changed)
        # 鸟清晰度检测：目录树 / 文件列表右键菜单 → 后台检测 → 写 XMP → 刷新列表与缩略图
        self._bird_sharpness = BirdSharpnessController(self, self._file_list, self._dir_browser)
        self._bird_archive = BirdArchiveController(self, self._file_list)
        self._bird_pinyin = PinyinController(self, self._file_list, self._dir_browser)
        self._shooting_location = ShootingLocationController(self, self._file_list, self._dir_browser)
        self._capture_time = CaptureTimeController(self, self._file_list)
        self._rarity_edit = RarityController(self, self._file_list)
        self._bird_id = BirdIDController(self, self._file_list, self._dir_browser)
        self._denoise = DenoiseController(self, self._file_list, self._dir_browser)
        self._bird_sharpness.set_denoise_controller(self._denoise)
        # 照片处理工具栏：放在编辑与发送到之间，复用上面控制器的右键菜单动作。
        self._process_toolbar = ProcessToolbar(
            self, self._file_list, self._bird_id, self._bird_sharpness, self._denoise,
        )
        self.insertToolBar(self._send_to_toolbar, self._process_toolbar.toolbar)
        # 计算连拍信息：目录树右键 → 按拍摄时间分组 → 写 XMP burst_id/burst_position → 刷新连拍显示
        self._burst_info = BurstInfoController(self, self._file_list, self._dir_browser)
        self._video_frame_export = VideoFrameExportController(self, self._file_list)
        self._image_png_export = ImagePngExportController(self, self._file_list)
        self._directory_files = DirectoryFileController(self, self._file_list, self._dir_browser)
        self._directory_files.photos_moved.connect(self._on_archive_photos_moved)
        # 连接文件列表选中 → 预览 + 元信息刷新
        self._file_list.file_fast_preview_requested.connect(self._on_file_fast_preview_requested)
        self._file_list.file_fast_preview_pixmap_requested.connect(
            self._on_file_fast_preview_pixmap_requested
        )
        self._file_list.file_selected.connect(self._on_file_selected_from_list)

        # ── 面板 3：App 信息 + 文件名 + 拖放预览区 ──
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        self.file_label = QLabel("未选择图片或视频")
        self.file_label.setStyleSheet("color: palette(text); font-size: 12px;")
        self.file_label.setWordWrap(True)
        left_layout.addWidget(self.file_label)
        overlay_row = QHBoxLayout()
        overlay_row.setContentsMargins(0, 0, 0, 0)
        overlay_row.setSpacing(8)
        self.check_show_focus = ToggleToolButton("显示对焦点")
        self.check_show_focus.setChecked(True)
        self.check_show_focus.setToolTip("在预览图上叠加显示相机对焦点（来自原始 RAW/HEIF 元数据）。")
        self.check_show_focus.toggled.connect(self._on_preview_overlay_toggled)
        self.check_show_bird = ToggleToolButton("显示鸟体")
        self.check_show_bird.setToolTip(
            "显示检测到的主体鸟框。停留后在后台计算并缓存到 XMP；连续浏览只使用已有缓存。"
        )
        self.check_show_bird.toggled.connect(self._on_bird_body_toggled)
        self.check_auto_focus_center = ToggleToolButton("自动焦点居中")
        self.check_auto_focus_center.setChecked(load_auto_focus_center_from_settings())
        self.check_auto_focus_center.setToolTip(
            "切图及缩放时将焦点保持在预览中央；无焦点时以图像中心为准。"
            "连续浏览使用已缓存焦点，未缓存时暂用图像中心。关闭后可自由拖动。"
        )
        self.check_auto_focus_center.toggled.connect(self._on_auto_focus_center_toggled)
        self.combo_preview_grid = QComboBox(self)
        self.combo_preview_grid.setFixedWidth(PREVIEW_GRID_MODE_COMBO_WIDTH)
        valid_preview_grid_modes = set(PREVIEW_COMPOSITION_GRID_MODES)
        for mode, label in PREVIEW_GRID_MODE_ITEMS:
            if mode in valid_preview_grid_modes:
                self.combo_preview_grid.addItem(label, mode)
        current_grid_mode = load_preview_grid_mode_from_settings()
        current_index = self.combo_preview_grid.findData(current_grid_mode)
        if current_index < 0:
            current_index = self.combo_preview_grid.findData("none")
        if current_index < 0 and self.combo_preview_grid.count() > 0:
            current_index = 0
        if current_index >= 0:
            self.combo_preview_grid.setCurrentIndex(current_index)
        self.combo_preview_grid.setToolTip("设置预览图上的构图辅助线，可选均分九宫格、黄金分割、方格、对角线等。")
        self.combo_preview_grid.currentIndexChanged.connect(self._on_preview_grid_mode_changed)
        self.combo_preview_grid_line_width = QComboBox(self)
        self.combo_preview_grid_line_width.setFixedWidth(PREVIEW_GRID_LINE_WIDTH_COMBO_WIDTH)
        valid_preview_grid_line_widths = set(PREVIEW_COMPOSITION_GRID_LINE_WIDTHS)
        for line_width in PREVIEW_COMPOSITION_GRID_LINE_WIDTHS:
            if line_width in valid_preview_grid_line_widths:
                self.combo_preview_grid_line_width.addItem(
                    _build_preview_grid_line_width_icon(line_width),
                    f"{line_width} px",
                    line_width,
                )
        current_line_width = load_preview_grid_line_width_from_settings()
        if self.combo_preview_grid_line_width.findData(current_line_width) < 0:
            self.combo_preview_grid_line_width.addItem(f"{current_line_width} px", current_line_width)
        current_width_index = self.combo_preview_grid_line_width.findData(current_line_width)
        if current_width_index < 0:
            current_width_index = self.combo_preview_grid_line_width.findData(1)
        if current_width_index < 0 and self.combo_preview_grid_line_width.count() > 0:
            current_width_index = 0
        if current_width_index >= 0:
            self.combo_preview_grid_line_width.setCurrentIndex(current_width_index)
        self.combo_preview_grid_line_width.setToolTip("设置构图辅助线线宽，支持 1–32 px。")
        self.combo_preview_grid_line_width.currentIndexChanged.connect(self._on_preview_grid_line_width_changed)
        self.combo_preview_scale = QComboBox(self)
        configure_preview_scale_preset_combo(
            self.combo_preview_scale,
            tooltip="设置预览缩放比例，表示当前显示像素相对原图像素的百分比。",
            fixed_width=PREVIEW_SCALE_COMBO_WIDTH,
        )
        self.combo_preview_scale.activated.connect(self._on_preview_scale_preset_activated)
        overlay_row.addStretch(1)
        left_layout.addLayout(overlay_row)
        self.preview_panel = PreviewPanel(central)
        self._preview_key_router = PreviewKeyRouter(self.preview_panel._canvas, self._file_list, self)
        self.preview_panel.set_quick_preview_provider(self._file_list.cached_quick_preview_for_path)
        self.preview_panel.full_preview_ready.connect(self._on_full_preview_ready)
        self.preview_panel.set_auto_focus_center(self.check_auto_focus_center.isChecked())
        self.preview_panel.set_show_focus_enabled(self.check_show_focus.isChecked())
        self.preview_panel.set_composition_grid_mode(self.combo_preview_grid.currentData())
        self.preview_panel.set_composition_grid_line_width(self.combo_preview_grid_line_width.currentData())
        self.preview_panel.display_scale_percent_changed.connect(self._sync_preview_scale_combo)
        self._sync_preview_scale_combo(self.preview_panel.current_display_scale_percent())
        self.preview_a = PreviewPanel(central)
        self._preview_key_router_a = PreviewKeyRouter(self.preview_a._canvas, self._file_list, self)
        self.preview_a.set_quick_preview_provider(self._file_list.cached_quick_preview_for_path)
        self.preview_a.set_show_focus_enabled(self.check_show_focus.isChecked())
        self.preview_a.set_composition_grid_mode(self.combo_preview_grid.currentData())
        self.preview_a.set_composition_grid_line_width(self.combo_preview_grid_line_width.currentData())
        self.preview_a.set_keep_view_on_switch(bool(get_keep_view_on_switch()))
        self.preview_a.full_preview_ready.connect(lambda path: self._on_full_preview_ready(path, panel=self.preview_a))
        self._bird_body = BirdBodyController(self, pool_provider=self._file_list.background_work_pool)
        self._file_list.playback_state_changed.connect(self._bird_body.set_playback_active)
        self._file_list.playback_state_changed.connect(self._on_preview_playback_state_changed)
        self._bird_body.status_changed.connect(lambda message: self.statusBar().showMessage(message, 6000))
        self._denoise.output_ready.connect(self._on_denoised_output_ready)
        self._bird_archive.photos_moved.connect(self._on_archive_photos_moved)
        b_overlays = ViewportOverlayTools(focus=self.check_show_focus, bird=self.check_show_bird,
                                           grid=self.combo_preview_grid, width=self.combo_preview_grid_line_width)
        self.ab_preview = ViewerABPreview(
            self, self.preview_panel, self.preview_a,
            b_center=self.check_auto_focus_center, b_scale=self.combo_preview_scale, b_overlays=b_overlays,
            metadata_provider=self._file_list.cached_preview_metadata_for_path,
        )
        for viewport in (self.ab_preview.a_panel, self.ab_preview.b_panel):
            self._bird_body.set_panel_enabled(viewport.preview, viewport.overlays.bird.isChecked())
        self.ab_preview.a_panel.center.toggled.connect(lambda _checked: self._refresh_preview_focus_options())
        overlay_row.insertWidget(0, self.ab_preview.enabled)
        overlay_row.insertWidget(1, self.ab_preview.linked)
        left_layout.addWidget(self.ab_preview.splitter, stretch=1)
        splitter.addWidget(left_widget)

        # ── 面板 4：可扩展元信息 Tab ──
        self.image_info_tabs = ImageInfoTabWidget(self)
        self.image_info_tabs.setMinimumWidth(300)
        from app_common.file_browser._metadata_commit import get_metadata_commit_bridge
        self.image_info_panel = ImageInfoTabPanel_ImageInfo(
            self._file_list.available_photo_tags,
            self._file_list.photo_tags_for_path,
            self._file_list.set_photo_tag_for_paths,
            self._rename_photo_from_info_panel,
            metadata_provider=self._file_list.cached_photo_metadata_for_path,
            run_metadata_task=get_metadata_commit_bridge(self._file_list).execute,
            comment_save_callback=self._save_photo_comment_from_info_panel,
            location_save_callback=self._shooting_location.save_one,
            rarity_edit_callback=self._rarity_edit.show_for_path,
            preview_pixmap_provider=lambda path: self._active_preview_panel().source_pixmap_for_path(path),
            write_enabled_provider=self._file_writes_allowed,
            write_disabled_tooltip_provider=self._file_writes_disabled_message,
            tag_write_enabled_provider=self._sidecar_writes_allowed,
            available_tag_tree_provider=self._file_list.available_photo_tag_tree,
            parent=self.image_info_tabs,
            pinyin_update_callback=lambda path: self._bird_pinyin.start_for_paths([path]),
        )
        self._individual_bird_hover = IndividualBirdHover(
            self.image_info_panel, (self.preview_a, self.preview_panel), self)
        self._bird_id.primary_bird.bind(self.image_info_panel.individual_birds)
        self._file_list.playback_state_changed.connect(lambda active: self._individual_bird_hover.clear() if active else None)
        self.tags_info_panel = ImageInfoTabPanel_Tags(
            self._file_list.available_photo_tags,
            self._file_list.photo_tags_for_path,
            self._file_list.set_photo_tag_for_paths,
            self._file_list.clear_photo_tags_for_paths,
            self._sidecar_writes_allowed,
            self.image_info_tabs,
            edit_tags_callback=self._file_list.tag_library.edit,
            selected_paths_provider=self._file_list.selected_photo_paths,
            refresh_enabled_provider=lambda: (
                not self._shutdown_requested
                and not self._file_list._key_navigation_playback_active
                and self.image_info_tabs.currentWidget() is self.tags_info_panel
            ),
        )
        self.exif_info_panel = ImageInfoTabPanel_EXIF(
            self._load_metadata_rows_for_current_path,
            self._save_exif_value,
            self.image_info_tabs,
            cached_rows_loader=self._cached_metadata_rows_for_path,
        )

        self.image_info_tabs.add_info_panel(self.image_info_panel)
        self.image_info_tabs.add_info_panel(self.tags_info_panel)
        self.image_info_tabs.add_info_panel(self.exif_info_panel)
        self._photo_edit = PhotoEditController(self,renderer=render_for_viewer)
        self._file_list.file_operation_guard = self._photo_edit_file_guard
        self.camera_raw_panel = ImageInfoTabPanel_CameraRaw(self._photo_edit,self.image_info_tabs)
        self.color_adjust_panel = ImageInfoTabPanel_ColorAdjust(self._photo_edit,self.image_info_tabs,files=self._file_list)
        self.color_adjust_panel.sony_looks.output_recorder = self._denoise.record_denoised_output
        self.color_adjust_panel.batch_export_requested.connect(self._batch_color_export)
        self.image_info_tabs.add_info_panel(self.camera_raw_panel)
        # 保留原参数页和既有配方，只在调色页提供显影、外观与调色入口。
        self.image_info_tabs.setTabVisible(self.image_info_tabs.indexOf(self.camera_raw_panel), False)
        self.image_info_tabs.add_info_panel(self.color_adjust_panel)
        self._photo_edit_preview = PhotoEditPreviewBridge(self,self._photo_edit,self.ab_preview,
                                                        self.camera_raw_panel,self.color_adjust_panel)
        self._file_list.playback_state_changed.connect(self._photo_edit_preview.set_suspended)
        self._file_list.photo_tags_cache_updated.connect(self._on_photo_tags_cache_updated)
        self._file_list.photo_selection_changed.connect(self.tags_info_panel.schedule_refresh)
        self.image_info_tabs.currentChanged.connect(lambda _index: self.tags_info_panel.schedule_refresh())
        self._file_list.tag_library_changed.connect(self.tags_info_panel.refresh_current_photo)
        self._file_list.tag_library_changed.connect(self.image_info_panel.refresh_photo_tags)
        self._file_list.photo_metadata_cache_updated.connect(self._on_photo_metadata_cache_updated)
        self.image_info_tabs.on_photo_selected("")
        self.video_info_panel = VideoInfoPanel(self)
        self.media_info_stack = QStackedWidget(self)
        self.media_info_stack.setMinimumWidth(300)
        self.media_info_stack.addWidget(self.image_info_tabs)
        self.media_info_stack.addWidget(self.video_info_panel)
        self.preview_panel.video_info_ready.connect(
            lambda path, info, error: self._on_video_info_ready("b", path, info, error))
        self.preview_a.video_info_ready.connect(
            lambda path, info, error: self._on_video_info_ready("a", path, info, error))
        self._file_list.video_playback_stop_requested.connect(
            lambda: self._active_preview_panel().stop_video_playback())
        splitter.addWidget(self.media_info_stack)
        splitter.set_handle_toggle_target(3, 3)
        splitter.set_compare_mode(False)

        saved_layout = load_main_splitter_state_from_settings()
        if not splitter.restore_panel_state(saved_layout):
            splitter.apply_view_layout(self._file_list.show_three_column_thumbnails(), show_directory=True)
        elif saved_layout.get("compact_thumbnail_grid") is True:
            self._file_list.show_three_column_thumbnails()
            splitter.setStretchFactor(2, 1)
        splitter.splitterMoved.connect(self._queue_save_main_splitter_state)
        splitter.stateChanged.connect(self._queue_save_main_splitter_state)
        layout.addWidget(splitter)

        self._current_exif_path = None

        # 「显示对焦点」异步加载状态
        self._focus_loader: FocusBoxLoader | None = None
        self._focus_pending_request: tuple[int, str, str, int, int] | None = None
        self._focus_request_sequence = 0
        self._focus_display_request_id = 0

        # preview_panel 的 parent 为 central，回调挂在 left_widget 上供拖放/选图后调用
        left_widget.on_image_loaded = self.on_image_loaded

        if not initial_received_files:
            QTimer.singleShot(0, self._restore_last_selected_directory)

        self._ui_theme_manager = get_ui_theme_manager()
        if self._ui_theme_manager is not None:
            self._ui_theme_manager.add_listener(self._apply_ui_theme)
        self._apply_ui_theme()

    def _apply_ui_theme(self, scheme=None) -> None:
        if self._shutdown_requested:
            return
        colors = panel_theme_colors(scheme)
        self.file_label.setStyleSheet("color: %s; font-size: 12px;" % colors.secondary_text)
        for preview in (self.preview_panel, self.preview_a):
            preview.apply_status_theme(scheme)

    def _on_include_subdirectories_changed(self, enabled: bool) -> None:
        """范围改变后重新加载当前列表，沿用目录切换的取消与预览清理流程。"""
        save_include_subdirectories_to_settings(enabled)
        self._file_list.set_include_subdirectories(enabled)
        path = self._file_list.get_current_dir()
        if path:
            self._on_directory_selected(path, force_reload=True, preserve_meta_cache=True)

    def _batch_color_export(self, paths, plan, cache_gb):
        self._denoise.start_for_paths(paths, recipe=plan, cache_gb=cache_gb)

    def _on_directory_selected(self, path: str, *, force_reload: bool = False,
                               preserve_meta_cache: bool = False):
        """目录树选中目录后，保存路径到设置与 .last_folder.txt，并刷新文件列表。"""
        # 只重置响应列表选择的视口，另一侧保留原图和视野以便跨目录对照。
        panel = self._active_preview_panel()
        self._bird_body.clear_panel(panel)
        self.ab_preview.clear_active()
        self.video_info_panel.set_path('')
        self.media_info_stack.setCurrentWidget(self.image_info_tabs)
        self.image_info_tabs.on_photo_selected('')
        self._current_exif_path = ''
        self.file_label.setText('未选择图片或视频')
        self.file_label.setToolTip('')
        self._stop_focus_loader()
        save_last_selected_directory_to_settings(path)
        if preserve_meta_cache:
            self._file_list.load_directory(path, force_reload=force_reload,
                                           preserve_meta_cache=True, reuse_cached_listing=True)
        else:
            self._file_list.load_directory(path, force_reload=force_reload)

    def _restore_last_selected_directory(self) -> None:
        """启动时从 .last_folder.txt 或设置恢复并展开上次选中的目录。"""
        last_dir = load_last_selected_directory_from_settings()
        if not last_dir:
            return
        try:
            self._dir_browser.select_directory(last_dir, emit_signal=True)
        except Exception:
            pass

    def _queue_save_main_splitter_state(self, *_args) -> None:
        try:
            self._main_splitter_state_save_timer.start(250)
        except Exception:
            self._save_main_splitter_state()

    def _apply_default_view_layout(self) -> None:
        if self._shutdown_requested:
            return
        self._restore_single_preview_for_layout()
        thumb_width = self._file_list.show_three_column_thumbnails()
        self._main_splitter.apply_view_layout(thumb_width, show_directory=True)

    def _apply_selection_layout(self) -> None:
        if self._shutdown_requested:
            return
        self._restore_single_preview_for_layout()
        thumb_width = self._file_list.show_three_column_thumbnails()
        if self.media_info_stack.currentWidget() is self.image_info_tabs:
            self.image_info_tabs.setCurrentWidget(self.image_info_panel)
        self._main_splitter.apply_view_layout(thumb_width, show_directory=False)

    def _restore_single_preview_for_layout(self) -> None:
        # 取消上一次 A/B 切换排队的宽度恢复，保留当前正在查看的照片。
        self._ab_pre_sizes = None
        ab = self.ab_preview
        if ab.enabled.isChecked():
            if ab.active_side == "a":
                path = ab.active_path()
                if path != (self.preview_panel.current_path() or ""):
                    self.preview_panel.set_image(path, quick_size=self._file_list.preview_quick_size())
                ab.set_side_path("b", path, display_path=ab.display_paths["a"])
                ab.video_info["b"] = ab.video_info["a"]
            ab.enabled.setChecked(False)

    def _save_main_splitter_state(self) -> None:
        splitter = getattr(self, "_main_splitter", None)
        if not isinstance(splitter, ViewerMainSplitter):
            return
        try:
            state = splitter.export_panel_state()
            if self._file_list.uses_compact_thumbnail_grid():
                state["compact_thumbnail_grid"] = True
            if self.ab_preview.enabled.isChecked() and self._ab_pre_sizes:
                state["sizes"] = list(self._ab_pre_sizes)
            save_main_splitter_state_to_settings(state)
        except Exception:
            pass

    def _active_preview_panel(self):
        ab = getattr(self, "ab_preview", None)
        return ab.active_panel() if ab is not None else self.preview_panel

    def _on_ab_toggled(self, enabled: bool) -> None:
        self._file_list.stop_key_navigation_playback(commit=False)
        if enabled:
            self._ab_pre_sizes = list(self._main_splitter.sizes())
            self._main_splitter.set_compare_mode(True)
            sizes = list(self._main_splitter.sizes())
            if len(sizes) == 4:
                target_width = self._file_list.minimumWidth()
                released = max(0, sizes[1] - target_width)
                sizes[1] = target_width
                sizes[2] += released
                self._main_splitter.setSizes(sizes)
            path = self._current_exif_path or self.preview_panel.current_path() or ""
            display_path = self._file_list.get_selected_display_path() or path
            self.ab_preview.set_side_path("b", path, display_path=display_path)
            self.ab_preview.set_side_path("a", path, display_path=display_path)
            if path:
                self.preview_a.set_image(path, quick_size=self._file_list.preview_quick_size())
                self.preview_a.set_focus_box(self.preview_panel._source_focus_box)
                self._bird_body.show_source(self.preview_a, path)
        else:
            self._bird_body.clear_panel(self.preview_a)
            self.preview_a.clear_image()
            self.ab_preview.set_side_path("a", "")
            self.ab_preview.video_info["a"] = None
            self._main_splitter.set_compare_mode(False)
            restore_sizes = self._ab_pre_sizes
            if restore_sizes:
                self._main_splitter.setSizes(restore_sizes)
                # Qt may relayout the newly hidden A pane after this toggle slot.
                QTimer.singleShot(0, lambda sizes=restore_sizes: self._restore_ab_splitter_sizes(sizes))
            self._on_ab_activated("b")

    def _restore_ab_splitter_sizes(self, sizes: list[int]) -> None:
        if (self._ab_pre_sizes is sizes and not self._shutdown_requested
                and not self.ab_preview.enabled.isChecked()):
            self._main_splitter.setSizes(sizes)
            self._ab_pre_sizes = None

    def _on_ab_activated(self, side: str) -> None:
        path = self.ab_preview.active_path()
        display_path = self.ab_preview.display_paths[side]
        if display_path and display_path != self._file_list.get_selected_display_path():
            self._file_list.select_display_path_silently(display_path)
        self.on_image_loaded(path)

    def _on_video_info_ready(self, side: str, path: str, info, error: str) -> None:
        panel = self.preview_a if side == "a" else self.preview_panel
        if not path or os.path.normcase(os.path.normpath(path)) != os.path.normcase(os.path.normpath(panel.current_path() or "")):
            return
        self.ab_preview.video_info[side] = (path, info, error)
        if self._active_preview_panel() is panel and self._current_exif_path == path:
            self.video_info_panel.update_info(path, info, error)

    def _sync_directory_browser_to_file_selection(self, path: str) -> None:
        display_path = self._file_list.get_selected_display_path()
        target_path = display_path or path
        if not target_path:
            return
        self._pending_dir_browser_sync_file_path = os.path.normpath(str(target_path))
        if self._dir_browser_sync_timer.isActive():
            self._dir_browser_sync_timer.stop()
        self._dir_browser_sync_timer.start(0)

    def _sync_directory_browser_to_pending_file(self) -> None:
        target_path = self._pending_dir_browser_sync_file_path
        self._pending_dir_browser_sync_file_path = ""
        if not target_path:
            return
        try:
            self._dir_browser.select_file_parent_directory(target_path, emit_signal=False)
        except Exception as exc:
            _log.debug("[dir_browser.sync] failed path=%r: %s", target_path, exc)

    def _on_file_selected_from_list(self, path: str):
        """文件列表中选中图像文件，触发预览和元信息刷新（等同于拖放）。"""
        edit_preview = getattr(self,"_photo_edit_preview",None)
        if edit_preview is not None:
            edit_preview.set_suspended(False)
        t0 = _time.perf_counter()
        probe_t0 = perf_counter()
        perf_log(_log, "[PERF][image_switch][main] START source=%r", path)
        self._sync_directory_browser_to_file_selection(path)
        preview_t0 = _time.perf_counter()
        quick_size_fn = getattr(self._file_list, "preview_quick_size", None)
        quick_size = quick_size_fn() if callable(quick_size_fn) else None
        panel = self._active_preview_panel()
        panel.set_navigation_playback_active(False)
        panel.set_image(path, quick_size=quick_size)
        side = "a" if panel is self.preview_a else "b"
        self.ab_preview.video_info[side] = None
        self.ab_preview.set_side_path(
            side, path, display_path=self._file_list.get_selected_display_path() or path)
        preview_ms = (_time.perf_counter() - preview_t0) * 1000.0
        info_t0 = _time.perf_counter()
        self.on_image_loaded(path)
        info_ms = (_time.perf_counter() - info_t0) * 1000.0
        perf_log(
            _log,
            "[PERF][image_switch][main] END source=%r preview_ms=%.1f info_ms=%.1f total_ms=%.1f",
            path,
            preview_ms,
            info_ms,
            (_time.perf_counter() - t0) * 1000.0,
        )
        perf_log(
            _log,
            "[image.switch.main] source=%r preview_ms=%.1f info_ms=%.1f total_ms=%.1f",
            path,
            preview_ms,
            info_ms,
            elapsed_ms(probe_t0),
        )

    def _on_file_fast_preview_requested(self, path: str):
        """连续方向键长按时显示已解析的当前档位缓存。"""
        edit_preview = getattr(self,"_photo_edit_preview",None)
        if edit_preview is not None:
            edit_preview.set_suspended(True)
        quick_size_fn = getattr(self._file_list, "preview_quick_size", None)
        quick_size = quick_size_fn() if callable(quick_size_fn) else None
        panel = getattr(self, "_active_preview_panel", lambda: self.preview_panel)()
        panel.set_image(path, load_full=False, quick_size=quick_size)
        self._update_preview_focus_box(path, allow_async_load=False, panel=panel)
        if getattr(self, "_bird_body", None) is not None:
            source = self._file_list.get_selected_display_path() or path
            source = _get_cached_actual_path(source) or source
            panel.set_source_identity(source)
            self._bird_body.show_source(panel, source, committed=False)

    def _on_file_fast_preview_pixmap_requested(self, path: str, pixmap, quick_size: int) -> None:
        """直接复用缩略图视图已解码的当前档位帧，避免 JPEG 落盘再读。"""
        edit_preview = getattr(self,"_photo_edit_preview",None)
        if edit_preview is not None:
            edit_preview.set_suspended(True)
        if not isinstance(pixmap, QPixmap) or pixmap.isNull():
            return
        panel = getattr(self, "_active_preview_panel", lambda: self.preview_panel)()
        panel.set_quick_pixmap(path, pixmap, quick_size=quick_size)
        self._update_preview_focus_box(path, allow_async_load=False, panel=panel)
        if getattr(self, "_bird_body", None) is not None:
            source = _get_cached_actual_path(path) or path
            panel.set_source_identity(source)
            self._bird_body.show_source(panel, source, committed=False)

    def _init_menu_bar(self):
        file_menu = self.menuBar().addMenu("文件")
        action = archive_action(self)
        action.triggered.connect(lambda: self._bird_archive.start_selected())
        file_menu.addAction(action)
        file_menu.addSeparator()
        extern_apps = get_external_apps()
        if extern_apps:
            send_menu = file_menu.addMenu("发送到外部应用")
            for app in extern_apps:
                act = QAction(external_app_display_name(app), self)
                act.triggered.connect(lambda checked=False, a=app: self._send_to_external_app(a))
                send_menu.addAction(act)
        settings_act = QAction("外部应用设置...", self)
        settings_act.triggered.connect(self._open_external_apps_settings)
        file_menu.addAction(settings_act)
        file_menu.addSeparator()

        edit_menu = self.menuBar().addMenu("编辑")
        self._tag_history_actions.add_to_menu(edit_menu)
        self._move_history_actions.add_to_menu(edit_menu)

        tools_menu = self.menuBar().addMenu("工具")
        capture = tools_menu.addAction("富士 3D LUT 采集…")
        capture.triggered.connect(self._open_fuji_lut)

        settings_menu = self.menuBar().addMenu("设置")
        user_options_act = QAction("用户选项...", self)
        user_options_act.triggered.connect(self._open_user_options_dialog)
        settings_menu.addAction(user_options_act)
        perf_probe_act = QAction("性能探针日志", self)
        perf_probe_act.setCheckable(True)
        perf_probe_act.setChecked(bool(get_runtime_user_options().get(KEY_PERF_PROBES_ENABLED, 0)))
        perf_probe_act.setToolTip("开启后在日志中记录图片切换、过滤、标星、标签写入等关键路径耗时。")
        perf_probe_act.triggered.connect(self._set_perf_probes_enabled)
        self._perf_probe_action = perf_probe_act
        settings_menu.addAction(perf_probe_act)

        help_menu = self.menuBar().addMenu("帮助")
        about_action = QAction("关于...", self)
        about_action.triggered.connect(self._show_about_dialog)
        help_menu.addAction(about_action)
        updater_menu = getattr(self, "_updater_menu", None)
        if updater_menu is not None:
            self.menuBar().addMenu(updater_menu)

    def _send_to_external_app(self, app: dict) -> None:
        """将文件列表中选中的文件（多选时全部）发送到指定外部应用。"""
        file_list = getattr(self, "_file_list", None)
        paths = file_list.get_selected_file_paths() if file_list is not None else []
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths and self._current_exif_path and os.path.isfile(self._current_exif_path):
            paths = [self._current_exif_path]
        if not paths:
            QMessageBox.information(self, "发送", "请先选择要发送的文件。")
            return
        base_dir = file_list.get_current_dir() if file_list is not None else ""
        send_files_to_app(paths, app, base_directory=base_dir or _get_app_dir())

    def _rebuild_send_to_toolbar(self) -> None:
        rebuild_send_to_toolbar(
            self._send_to_toolbar, self._send_to_external_app, open_settings=self._open_external_apps_settings,
        )

    def _open_external_apps_settings(self) -> None:
        def on_saved():
            self.menuBar().clear()
            self._init_menu_bar()
            self._rebuild_send_to_toolbar()

        show_external_apps_settings_dialog(self, on_saved=on_saved)

    def _open_fuji_lut(self):
        # 单独的工具窗口，既不依赖选中的照片，也不切换调色配方。
        from fuji_lut.window import CapturePanel

        if getattr(self, "_fuji_lut_panel", None) is None:
            self._fuji_lut_panel = CapturePanel(self)
            self._fuji_lut_panel.library_changed.connect(self.color_adjust_panel.sony_looks.refresh_capture_library)
        self._fuji_lut_panel.showNormal()
        self._fuji_lut_panel.raise_()
        self._fuji_lut_panel.activateWindow()

    def _open_user_options_dialog(self) -> None:
        dialog = SuperViewerUserOptionsDialog(self, options=get_runtime_user_options())
        accepted_code = QDialog.DialogCode.Accepted if hasattr(QDialog, "DialogCode") else QDialog.Accepted
        if dialog.exec() != accepted_code:
            return
        options = dialog.selected_options()
        try:
            normalized = save_user_options(options)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", f"无法写入用户选项：\n{exc}")
            return
        apply_runtime_user_options(normalized)
        self.color_adjust_panel.refresh_output_options()
        self.image_info_panel.refresh_metadata_fields()
        self._sync_perf_probe_action()
        self._file_list.apply_user_options()
        for panel in (self.preview_panel, self.preview_a):
            panel.set_keep_view_on_switch(bool(normalized.get("keep_view_on_switch", 1)))
        try:
            dialog.save_archive_options()
        except OSError as exc:
            QMessageBox.critical(self, "保存失败", f"常规用户选项已保存，但珍禽入册设置保存失败：\n{exc}")
            return
        QMessageBox.information(
            self,
            "已保存",
            "用户选项已保存。",
        )

    def _sync_perf_probe_action(self) -> None:
        action = getattr(self, "_perf_probe_action", None)
        if action is None:
            return
        try:
            action.blockSignals(True)
            action.setChecked(bool(get_runtime_user_options().get(KEY_PERF_PROBES_ENABLED, 0)))
        finally:
            action.blockSignals(False)

    def _set_perf_probes_enabled(self, checked: bool) -> None:
        options = get_runtime_user_options()
        options[KEY_PERF_PROBES_ENABLED] = int(bool(checked))
        try:
            normalized = save_user_options(options)
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", f"无法写入性能探针选项：\n{exc}")
            self._sync_perf_probe_action()
            return
        apply_runtime_user_options(normalized)
        self._sync_perf_probe_action()
        self._file_list.apply_user_options()
        _log.info("[PERF_PROBE] enabled=%s config=%r", bool(normalized.get(KEY_PERF_PROBES_ENABLED, 0)), get_user_options_path())

    def _on_received_file_list(self, paths: list) -> None:
        """由单例 IPC 或启动时传入的文件列表回调（在主线程执行）。"""
        if not paths:
            return
        self._open_received_file_list(paths)

    def _open_received_file_list(self, paths: list) -> None:
        """打开「发送到本应用」收到的文件列表：与目录列表多选同等——打开首文件所在目录，待加载完成后多选收到的路径。"""
        if not paths:
            return
        normalized = [os.path.abspath(os.path.normpath(str(p))) for p in paths if p]
        if not normalized:
            return
        first = normalized[0]
        parent = os.path.dirname(first)
        if not parent or not os.path.isdir(parent):
            return
        self._file_list.set_pending_selection(normalized)
        self._dir_browser.select_directory(parent, emit_signal=True)

    def _show_about_dialog(self):
        about_cfg_path = _get_about_config_resource_path()
        info = _load_superviewer_about_info()
        about_images = load_about_images(about_cfg_path)
        show_about_dialog(self, info, images=about_images)

    def _on_preview_grid_mode_changed(self, index: int) -> None:
        mode = self.combo_preview_grid.itemData(index)
        if mode is None:
            mode = self.combo_preview_grid.currentData()
        normalized = normalize_preview_composition_grid_mode(mode)
        self.preview_panel.set_composition_grid_mode(normalized)
        save_preview_grid_mode_to_settings(normalized)

    def _on_preview_grid_line_width_changed(self, index: int) -> None:
        width = self.combo_preview_grid_line_width.itemData(index)
        if width is None:
            width = self.combo_preview_grid_line_width.currentData()
        normalized = normalize_preview_composition_grid_line_width(width)
        self.preview_panel.set_composition_grid_line_width(normalized)
        save_preview_grid_line_width_to_settings(normalized)

    def _on_preview_scale_preset_activated(self, index: int) -> None:
        percent = self.combo_preview_scale.itemData(index)
        try:
            parsed = float(percent)
        except Exception:
            return
        panel = self.preview_panel
        panel.set_display_scale_percent(parsed, preserve_view=True)
        self._sync_preview_scale_combo(panel.current_display_scale_percent())

    def _sync_preview_scale_combo(self, scale_percent: object) -> None:
        sync_preview_scale_preset_combo(self.combo_preview_scale, scale_percent)

    def _load_metadata_rows_for_current_path(self, path: str, tag_label_chinese: bool) -> list[tuple]:
        rows = load_all_exif(path, tag_label_chinese=tag_label_chinese)
        return apply_tag_priority(rows, load_tag_priority_from_settings())

    def _cached_metadata_rows_for_path(self, path: str, tag_label_chinese: bool) -> list[tuple]:
        from app_common.exif_io.metadata_store import get_store
        record = get_store().peek(path, profile="full-display")
        if not record:
            return []
        return apply_tag_priority(exif_rows_from_metadata(record, tag_label_chinese),
                                  load_tag_priority_from_settings())

    def _sync_metadata_after_exif_save(self, path: str, meta_tag_id: str, value: str) -> None:
        meta_updates: dict[str, str] = {}
        if meta_tag_id == META_TITLE_TAG_ID:
            meta_updates.update({
                "title": value,
                "XMP-dc:Title": value,
                "IFD0:XPTitle": value,
                "IFD0:DocumentName": value,
            })
        elif meta_tag_id == META_DESCRIPTION_TAG_ID:
            meta_updates.update({
                "comment": value,
                "Description": value,
                "XMP-dc:Description": value,
                "XMP:Description": value,
                "IFD0:XPComment": value,
                "IFD0:ImageDescription": value,
                "EXIF:UserComment": value,
            })
        if not meta_updates:
            return
        try:
            self._file_list.sync_metadata_edit_for_path(path, meta_updates=meta_updates)
        except Exception:
            _log.exception("[_sync_metadata_after_exif_save] path=%r meta_tag_id=%r", path, meta_tag_id)

    def _save_exif_value(self, ifd_name: str, tag_id, new_val: str, raw_value, exiftool_key=None):
        """Commit locally, then synchronize XMP in the owned worker."""
        path = self._current_exif_path
        if not path:
            QMessageBox.warning(self, "无法保存", "未选择图片。")
            return
        try:
            if ifd_name == META_IFD_NAME and str(tag_id) in (META_TITLE_TAG_ID, META_DESCRIPTION_TAG_ID):
                meta_tag_id = str(tag_id)
                new_text = _normalize_meta_edit_text(new_val)
                old_text = _normalize_meta_edit_text(raw_value if raw_value is not None else "")
                if new_text == old_text:
                    QMessageBox.information(self, "未变更", "输入内容与当前值一致，未执行写入。")
                    return
                tag_key = "XMP-dc:Title" if meta_tag_id == META_TITLE_TAG_ID else "XMP-dc:Description"
                new_val = new_text
            else:
                tag_key = str(exiftool_key or "").strip()
                if not tag_key and ifd_name is not None and tag_id is not None:
                    try:
                        tag_key = _get_exiftool_tag_target(str(ifd_name), int(tag_id)) or ""
                    except Exception:
                        tag_key = ""
                if not tag_key:
                    raise RuntimeError("无法确定可写入 XMP sidecar 的标签名。")
                from app_common.exif_io.photo_meta import _is_xmp_subject_key
                if _is_xmp_subject_key(tag_key) and not self._file_list.tag_edits_allowed():
                    raise RuntimeError("标签操作尚未完成；请等待，或在“编辑标签”中重试恢复。")
            from app_common.file_browser._metadata_commit import get_metadata_commit_bridge

            def committed(receipts):
                sync_saved_xmp_edit(self._file_list, path, tag_key, record=receipts[-1].record)
                if os.path.normcase(self._current_exif_path or "") == os.path.normcase(path):
                    self.exif_info_panel.refresh_current_photo()
                status = getattr(self, "statusBar", None)
                if callable(status):
                    status().showMessage("元数据已保存，正在后台同步侧车。", 4000)

            return get_metadata_commit_bridge(self._file_list).submit_edits(
                [(path, {tag_key: new_val}, None)], committed,
                lambda exc: QMessageBox.critical(self, "保存失败", _format_exception_message(exc)),
            )
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", _format_exception_message(exc))

    @staticmethod
    def _same_filesystem_key(path_a: str | os.PathLike, path_b: str | os.PathLike) -> bool:
        path_a_abs = os.path.abspath(os.path.normpath(os.fspath(path_a)))
        path_b_abs = os.path.abspath(os.path.normpath(os.fspath(path_b)))
        if path_a_abs == path_b_abs:
            return True
        try:
            if os.path.exists(path_a_abs) and os.path.exists(path_b_abs):
                return bool(os.path.samefile(path_a_abs, path_b_abs))
        except OSError:
            pass
        return os.path.normcase(path_a_abs) == os.path.normcase(path_b_abs)

    @staticmethod
    def _case_safe_rename_path(source: Path, target: Path) -> None:
        source_text = os.path.normpath(str(source))
        target_text = os.path.normpath(str(target))
        if source_text == target_text:
            return
        if MainWindow._same_filesystem_key(source_text, target_text):
            for idx in range(1000):
                tmp = source.with_name(f".{source.name}.rename-{os.getpid()}-{idx}.tmp")
                if not tmp.exists():
                    break
            else:
                raise RuntimeError("无法创建临时重命名路径。")
            os.rename(source_text, str(tmp))
            try:
                os.rename(str(tmp), target_text)
            except Exception:
                try:
                    if tmp.exists() and not source.exists():
                        os.rename(str(tmp), source_text)
                except Exception:
                    _log.exception(
                        "[_case_safe_rename_path] failed to restore temporary path source=%r temp=%r target=%r",
                        source_text,
                        str(tmp),
                        target_text,
                    )
                raise
            return
        os.rename(source_text, target_text)

    @staticmethod
    def _rename_target_path(source_path: str, requested_name: str) -> Path:
        source = Path(source_path)
        clean_name = str(requested_name or "").strip()
        if not clean_name:
            raise ValueError("文件名不能为空。")
        invalid_chars = set('<>:"/\\|?*')
        if any(ch in invalid_chars for ch in clean_name):
            raise ValueError('文件名不能包含 <>:"/\\|?* 等字符。')
        if clean_name in (".", ".."):
            raise ValueError("文件名无效。")
        if clean_name.endswith((".", " ")) or any(ord(ch) < 32 for ch in clean_name):
            raise ValueError("文件名不能以点或空格结尾，也不能包含控制字符。")
        requested_suffix = Path(clean_name).suffix.lower()
        source_suffix = source.suffix.lower()
        if requested_suffix in IMAGE_EXTENSIONS:
            if requested_suffix != source_suffix:
                raise ValueError(f"重命名不能改变图片格式；请保留原后缀 {source.suffix}。")
            clean_name = clean_name[: -len(Path(clean_name).suffix)]
            if not clean_name:
                raise ValueError("文件名不能为空。")
        target_name = f"{clean_name}{source.suffix}"
        return source.with_name(target_name)

    def _file_writes_allowed(self, path: str | None = None) -> bool:
        return True

    def _photo_edit_file_guard(self, paths, *, warn=False):
        reason = self._photo_edit.file_operation_reason(paths,prepare=warn)
        if reason and warn:
            self.statusBar().showMessage(reason,10000)
        return not reason

    def _sidecar_writes_allowed(self) -> bool:
        return self._file_list.tag_edits_allowed()

    def _file_writes_disabled_message(self, action: str = "写入操作", path: str | None = None) -> str:
        return ""

    def _rename_photo_from_info_panel(self, path: str, requested_name: str):
        editor = getattr(self, "_photo_edit", None)
        if editor:
            reason = editor.file_operation_reason([path], prepare=True)
            if reason:
                raise RuntimeError(reason)
        if not self._file_writes_allowed(path):
            raise PermissionError(self._file_writes_disabled_message("重命名", path))
        source_path = os.path.normpath(os.path.abspath(path)) if path else ""
        if not source_path:
            raise FileNotFoundError("当前图片不存在，无法重命名。")
        from app_common.file_browser._metadata_commit import get_metadata_commit_bridge
        requested_dir = self._file_list.get_current_dir()

        def rename():
            from app_common.exif_io.metadata_store import get_store
            store = get_store()
            target = str(MainWindow._rename_target_path(source_path, requested_name))
            with store.file_operation([source_path, target]):
                renamed_path = MainWindow._rename_photo_files(source_path, requested_name)
                store.invalidate_paths([source_path, renamed_path]).result()
                return renamed_path

        def renamed(target_path):
            files = self._file_list
            from app_common.file_browser._browser_core import _set_cached_actual_path
            _set_cached_actual_path(source_path, target_path)
            current_dir = files.get_current_dir()
            if (os.path.normcase(self._current_exif_path or "") == os.path.normcase(source_path)
                    and current_dir == requested_dir):
                self._apply_photo_rename(target_path)
                return
            # Selection can change while the worker waits for pending XMP writes.
            # Repair the listing/history even then, without selecting the renamed
            # photo or navigating back to its former directory.
            files.clear_tag_history()
            if current_dir and files.is_listed_path(source_path):
                selected = [target_path if os.path.normcase(p) == os.path.normcase(source_path) else p
                            for p in files._active_view_selected_paths()]
                current = files._active_view_current_path()
                if os.path.normcase(current or "") == os.path.normcase(source_path):
                    current = target_path
                files.set_pending_selection(selected, current_path=current, apply_immediately=False)
                files.load_directory(current_dir, force_reload=True)

        return get_metadata_commit_bridge(self._file_list).execute(rename, renamed)

    @staticmethod
    def _rename_photo_files(source_path: str, requested_name: str) -> str:
        source = Path(source_path)
        target = MainWindow._rename_target_path(source_path, requested_name)
        target_path = os.path.normpath(os.path.abspath(str(target)))
        if source_path == target_path:
            return source_path

        same_photo_key = MainWindow._same_filesystem_key(source_path, target_path)
        if not same_photo_key and os.path.exists(target_path):
            raise FileExistsError(f"目标文件已存在：{target_path}")

        sidecar_pairs: list[tuple[Path, Path]] = []
        xmp_sidecar_source = find_same_stem_xmp_sidecar(source_path)
        if xmp_sidecar_source and os.path.isfile(xmp_sidecar_source):
            sidecar_suffix = Path(xmp_sidecar_source).suffix or ".xmp"
            sidecar_target = Path(target_path).with_suffix(sidecar_suffix)
            sidecar_target_text = os.path.normpath(os.path.abspath(str(sidecar_target)))
            if (
                not MainWindow._same_filesystem_key(xmp_sidecar_source, sidecar_target_text)
                and os.path.exists(sidecar_target_text)
            ):
                raise FileExistsError(f"目标 sidecar 已存在：{sidecar_target_text}")
            sidecar_pairs.append((Path(xmp_sidecar_source), Path(sidecar_target_text)))

        renamed_photo = False
        renamed_sidecars: list[tuple[Path, Path]] = []
        try:
            MainWindow._case_safe_rename_path(source, Path(target_path))
            renamed_photo = True
            for sidecar_source, sidecar_target in sidecar_pairs:
                MainWindow._case_safe_rename_path(sidecar_source, sidecar_target)
                renamed_sidecars.append((sidecar_source, sidecar_target))
        except Exception as rename_exc:
            rollback_errors: list[str] = []
            for sidecar_source, sidecar_target in reversed(renamed_sidecars):
                if sidecar_target.exists() and not sidecar_source.exists():
                    try:
                        MainWindow._case_safe_rename_path(sidecar_target, sidecar_source)
                    except Exception as exc:
                        rollback_errors.append(f"{sidecar_target} → {sidecar_source}: {exc}")
            if renamed_photo and os.path.exists(target_path) and not os.path.exists(source_path):
                try:
                    MainWindow._case_safe_rename_path(Path(target_path), source)
                except Exception as exc:
                    rollback_errors.append(f"{target_path} → {source_path}: {exc}")
            if rollback_errors:
                raise RuntimeError(
                    f"重命名失败且回滚不完整：{rename_exc}；" + "；".join(rollback_errors)
                ) from rename_exc
            raise

        return target_path

    def _apply_photo_rename(self, target_path: str) -> None:
        # Tag history holds file paths; a successful rename invalidates them.
        clear_tag_history = getattr(self._file_list, "clear_tag_history", None)
        if callable(clear_tag_history):
            clear_tag_history()
        self._current_exif_path = target_path
        self.file_label.setText(target_path)
        self.file_label.setToolTip(target_path)
        getattr(self, "_active_preview_panel", lambda: self.preview_panel)().set_image(target_path)
        ab = getattr(self, "ab_preview", None)
        if ab is not None:
            ab.set_side_path(ab.active_side, target_path, display_path=target_path)

        current_dir = self._file_list.get_current_dir() or str(Path(target_path).parent)
        self._file_list.set_pending_selection([target_path], current_path=target_path, apply_immediately=False)
        self._file_list.load_directory(current_dir, force_reload=True)

    def _save_photo_comment_from_info_panel(self, path: str, comment: str):
        if not self._file_writes_allowed(path):
            raise PermissionError(self._file_writes_disabled_message("保存注释", path))
        source_path = os.path.normpath(os.path.abspath(path)) if path else ""
        if not source_path:
            raise FileNotFoundError("当前图片不存在，无法保存注释。")

        text = str(comment or "").strip()
        from app_common.file_browser._metadata_commit import get_metadata_commit_bridge
        return get_metadata_commit_bridge(self._file_list).submit_edits(
            [(source_path, {"XMP-dc:Description": text}, None)],
            lambda receipts: sync_saved_xmp_edit(
                self._file_list, source_path, "XMP-dc:Description", record=receipts[-1].record),
        )

    def on_image_loaded(self, path: str):
        """图片被拖入或选择后调用。"""
        edit_preview = getattr(self,"_photo_edit_preview",None)
        if edit_preview is not None:
            edit_preview.sync_target(path)
        t0 = _time.perf_counter()
        probe_t0 = perf_counter()
        perf_log(_log, "[PERF][image_switch][info] START path=%r", path)
        self._current_exif_path = path
        label_t0 = _time.perf_counter()
        self.file_label.setText(path)
        self.file_label.setToolTip(path)
        label_ms = (_time.perf_counter() - label_t0) * 1000.0
        tabs_t0 = _time.perf_counter()
        if hasattr(self, 'media_info_stack'):
            video = is_video(path)
            self.media_info_stack.setCurrentWidget(self.video_info_panel if video else self.image_info_tabs)
            self.video_info_panel.set_path(path if video else '')
            self.ab_preview.a_panel._update_available()
            self.ab_preview.b_panel._update_available()
            if video:
                side = "a" if self._active_preview_panel() is self.preview_a else "b"
                cached = self.ab_preview.video_info[side]
                if cached is not None and os.path.normcase(os.path.normpath(cached[0])) == os.path.normcase(os.path.normpath(path)):
                    self.video_info_panel.update_info(*cached)
        self.image_info_tabs.on_photo_selected('' if is_video(path) else path)
        tabs_ms = (_time.perf_counter() - tabs_t0) * 1000.0
        self._update_preview_focus_box(path, panel=self._active_preview_panel())
        self._bird_body.show_source(
            self._active_preview_panel(), path,
            committed=not self._file_list._key_navigation_playback_active,
        )
        perf_log(
            _log,
            "[PERF][image_switch][info] END path=%r label_ms=%.1f tabs_ms=%.1f total_ms=%.1f",
            path,
            label_ms,
            tabs_ms,
            (_time.perf_counter() - t0) * 1000.0,
        )
        perf_log(
            _log,
            "[image.info] path=%r label_ms=%.1f tabs_ms=%.1f total_ms=%.1f",
            path,
            label_ms,
            tabs_ms,
            elapsed_ms(probe_t0),
        )

    def _on_photo_tags_cache_updated(self, paths: object) -> None:
        if self.image_info_tabs.currentWidget() is self.tags_info_panel:
            updated = _norm_paths_for_compare(paths)
            selected = _norm_paths_for_compare(self.tags_info_panel.selected_photo_paths())
            if updated & selected:
                self.tags_info_panel.schedule_refresh()
            return
        current = os.path.normpath(self._current_exif_path) if self._current_exif_path else ""
        if not current:
            return
        updated = _norm_paths_for_compare(paths)
        if os.path.normcase(current) not in updated:
            return
        panel = self.image_info_tabs.currentWidget()
        if panel is not self.image_info_panel:
            return
        try:
            panel_path = os.path.normpath(panel.current_photo_path()) if panel.current_photo_path() else ""
            if panel_path and os.path.normcase(panel_path) == os.path.normcase(current):
                panel.refresh_photo_tags()
        except Exception:
            pass

    def _on_photo_metadata_cache_updated(self, paths: object) -> None:
        if not self._shutdown_requested:
            changed = _norm_paths_for_compare(paths)
            self.ab_preview.refresh_photo_info(changed)
            # 焦点数据可能晚于快速位图到达。按各侧显示身份刷新，不读 EXIF，
            # 不使用播放中可能已前进到下一张的列表选择身份。
            for preview in (self.preview_panel, self.preview_a):
                source = getattr(preview, "_focus_cache_path", "")
                if source and os.path.normcase(os.path.normpath(source)) in changed:
                    checked, focus_box = self._get_cached_focus_box_for_preview(source)
                    if checked:
                        preview.set_focus_box(focus_box)
        if (
            self._shutdown_requested
            or not self._current_exif_path
            or self._file_list._key_navigation_playback_active
        ):
            return
        current = os.path.normcase(os.path.normpath(self._current_exif_path))
        if current not in _norm_paths_for_compare(paths):
            return
        if self.image_info_tabs.currentWidget() is self.image_info_panel:
            panel_path = self.image_info_panel.current_photo_path()
            if panel_path and os.path.normcase(os.path.normpath(panel_path)) == current:
                self.image_info_panel.refresh_metadata_fields()

    def _on_full_preview_ready(self, path: str, *, panel=None) -> None:
        panel = panel or self.preview_panel
        if (
            self._shutdown_requested
            or not self._current_exif_path
            or self._file_list._key_navigation_playback_active
            or panel is not self._active_preview_panel()
        ):
            return
        if os.path.normcase(os.path.normpath(path)) != os.path.normcase(os.path.normpath(self._current_exif_path)):
            return
        if panel is self.preview_panel:
            self._update_preview_focus_box(path)
        else:
            self._update_preview_focus_box(path, panel=panel)
        if self.image_info_tabs.currentWidget() is self.image_info_panel:
            self.image_info_panel.refresh_metadata_fields()

    def _on_viewport_overlays_changed(self, viewport) -> None:
        panel, controls = viewport.preview, viewport.overlays
        focus_changed = panel._show_focus_enabled != controls.focus.isChecked()
        bird_changed = getattr(panel, "_bird_body_enabled", False) != controls.bird.isChecked()
        panel.set_show_focus_enabled(controls.focus.isChecked())
        panel.set_composition_grid_mode(controls.grid.currentData())
        panel.set_composition_grid_line_width(controls.width.currentData())
        if bird_changed:
            self._bird_body.set_panel_enabled(panel, controls.bird.isChecked())
        playing = self._file_list._key_navigation_playback_active
        source = panel.source_identity_path() or panel.current_path()
        if source and bird_changed:
            self._bird_body.show_source(panel, source, committed=not playing)
        if source and focus_changed:
            self._update_preview_focus_box(source, allow_async_load=not playing, panel=panel)

    def _on_preview_overlay_toggled(self, _checked: bool) -> None:
        self._on_viewport_overlays_changed(self.ab_preview.b_panel)

    def _on_bird_body_toggled(self, enabled: bool) -> None:
        self._on_viewport_overlays_changed(self.ab_preview.b_panel)

    def _on_preview_playback_state_changed(self, playing: bool) -> None:
        # 首个重复帧可能因缺缓存被跳过；仍须立即抑制活动视口的完整解码。
        if playing:
            self._active_preview_panel().set_navigation_playback_active(True)
        else:
            for panel in (self.preview_panel, self.preview_a):
                panel.set_navigation_playback_active(False)

    def _on_archive_photos_moved(self, sources) -> None:
        """归档后的旧源路径不可继续编辑；列表刷新后会正常选择剩余照片。"""
        if self._shutdown_requested:
            return
        moved = {os.path.normcase(os.path.abspath(path)) for path in sources}
        clear_info = False
        for side, panel in (("a", self.preview_a), ("b", self.preview_panel)):
            source = panel.source_identity_path()
            if source and os.path.normcase(os.path.abspath(source)) in moved:
                clear_info = clear_info or panel is self._active_preview_panel()
                panel.set_image("")
                self.ab_preview.set_side_path(side, "", display_path="")
        if clear_info:
            self.on_image_loaded("")

    def _on_denoised_output_ready(self, source: str, destination: str) -> None:
        if self._shutdown_requested:
            return
        self._photo_edit.denoised_output_ready(source, destination)
        for panel in (self.preview_panel, self.preview_a):
            panel.refresh_denoised_preview(source)

    def _on_auto_focus_center_toggled(self, enabled: bool) -> None:
        self.preview_panel.set_auto_focus_center(enabled)
        save_auto_focus_center_to_settings(enabled)
        self._refresh_preview_focus_options()

    def _refresh_preview_focus_options(self) -> None:
        # 播放期间的选项变化也只能读内存，不能恢复 EXIF/完整预览任务。
        playing = self._file_list._key_navigation_playback_active
        panel = self._active_preview_panel()
        path = panel.current_path() if playing else self._current_exif_path
        if path:
            self._update_preview_focus_box(path, allow_async_load=not playing, panel=panel)

    def _find_source_file_by_stem(self, path: str) -> str | None:
        """Resolve a RAW/HEIF sibling from the directory-listing index."""
        resolver = getattr(self._file_list, "focus_source_for_sibling", None)
        if not callable(resolver):
            return None
        try:
            return resolver(path)
        except Exception:
            return None

    def _resolve_focus_metadata_source_path(self, path: str) -> str:
        """为「显示对焦点」解析元数据来源（仅源文件）：当前文件若为 RAW/HEIF 则直接用，
        否则取同目录同 stem 的 RAW/HEIF 源文件。"""
        path_norm = os.path.normpath(path) if path else ""
        if not path_norm:
            return ""
        ext = Path(path_norm).suffix.lower()
        if os.path.isfile(path_norm) and (ext in RAW_EXTENSIONS or ext in HEIF_EXTENSIONS):
            return path_norm
        sibling_source = self._find_source_file_by_stem(path_norm)
        if sibling_source:
            return sibling_source
        return ""

    def _get_cached_focus_box_for_preview(self, path: str, focus_source_path: str = "") -> tuple[bool, object | None]:
        getter = getattr(self._file_list, "get_cached_focus_box_state_for_path", None)
        if not callable(getter):
            return (False, None)
        seen: set[str] = set()
        for candidate in (path, focus_source_path):
            norm = os.path.normpath(candidate) if candidate else ""
            if not norm:
                continue
            key = os.path.normcase(norm)
            if key in seen:
                continue
            seen.add(key)
            try:
                checked, focus_box = getter(norm)
            except Exception:
                continue
            if checked:
                return (True, focus_box)
        return (False, None)

    def _update_preview_focus_box(self, path: str, *, allow_async_load: bool = True, panel=None) -> None:
        """根据当前预览图尺寸与元数据，异步加载并更新 PreviewCanvas 的对焦点框。

        `allow_async_load=False` 时只使用当前源图的内存缓存，不解析来源或启动线程。
        """
        panel = panel if panel is not None else self.preview_panel
        ab = getattr(self, "ab_preview", None)
        auto_center_control = (ab.a_panel.center if ab is not None and panel is ab.a_preview
                               else getattr(self, "check_auto_focus_center", None))
        auto_center = bool(auto_center_control and auto_center_control.isChecked())
        focus_control = (ab.a_panel.overlays.focus if ab is not None and panel is ab.a_preview
                         else getattr(self, "check_show_focus", None))
        show_focus_enabled = bool(focus_control and focus_control.isChecked())
        if not allow_async_load or is_video(path):
            self._stop_focus_loader()
            focus_box = None
            if (auto_center or show_focus_enabled) and not is_video(path):
                # 磁盘缓存帧的 path 是散列 JPEG；选择身份来自列表，不扫描源文件。
                source_path = self._file_list.get_selected_display_path() or path
                panel._focus_cache_path = source_path
                if not is_video(source_path):
                    _checked, focus_box = self._get_cached_focus_box_for_preview(source_path)
            panel.set_focus_box(focus_box)
            return
        if not show_focus_enabled and not auto_center:
            self._stop_focus_loader()
            panel.set_focus_box(None)
            return
        if not path or not os.path.isfile(path):
            self._stop_focus_loader()
            panel.set_focus_box(None)
            return
        panel._focus_cache_path = path
        focus_source_path = self._resolve_focus_metadata_source_path(path)
        cached_checked, cached_focus_box = self._get_cached_focus_box_for_preview(path, focus_source_path)
        if cached_checked:
            self._stop_focus_loader()
            panel.set_focus_box(cached_focus_box)
            return
        size = panel.get_preview_image_size()
        if not size:
            self._stop_focus_loader()
            panel.set_focus_box(None)
            return
        preview_path = panel.current_path() or path
        if (not preview_path or not os.path.isfile(preview_path)) and (
            not focus_source_path or not os.path.isfile(focus_source_path)
        ):
            self._stop_focus_loader()
            panel.set_focus_box(None)
            return
        self._focus_request_sequence += 1
        request_id = self._focus_request_sequence
        self._focus_display_request_id = request_id
        self._focus_display_panel = panel
        _log.info(
            "[_update_preview_focus_box] async request_id=%s preview=%r focus_source=%r size=%sx%s",
            request_id,
            preview_path,
            focus_source_path,
            size[0],
            size[1],
        )
        request = (
            request_id,
            os.path.normpath(preview_path),
            os.path.normpath(focus_source_path) if focus_source_path else "",
            int(size[0]),
            int(size[1]),
        )
        self._queue_focus_loader_request(request)
        panel.set_focus_box(None)

    def _queue_focus_loader_request(
        self,
        request: tuple[int, str, str, int, int],
    ) -> None:
        """Keep one active focus worker and coalesce replacements to the latest."""
        if self._shutdown_requested:
            return
        loader = self._focus_loader
        if loader is not None and loader.isRunning():
            self._focus_pending_request = request
            loader.requestInterruption()
            return
        if loader is not None:
            self._finalize_focus_loader(loader, start_pending=False)
        self._focus_pending_request = None
        self._start_focus_loader(request)

    def _start_focus_loader(self, request: tuple[int, str, str, int, int]) -> None:
        if self._shutdown_requested:
            return
        request_id, preview_path, focus_source_path, width, height = request
        loader = FocusBoxLoader(
            request_id,
            "",
            preview_path,
            focus_source_path,
            width,
            height,
            self,
        )
        loader.focus_loaded.connect(self._on_focus_box_loaded)
        loader.finished.connect(lambda ldr=loader: self._on_focus_loader_finished(ldr))
        self._focus_loader = loader
        loader.start()

    def _stop_focus_loader(
        self,
        *,
        wait: bool = False,
        wait_timeout_ms: int | None = None,
    ) -> bool:
        self._focus_request_sequence += 1
        self._focus_display_request_id = self._focus_request_sequence
        self._focus_pending_request = None
        loader = self._focus_loader
        if loader is None:
            return True
        loader.requestInterruption()
        if not wait:
            return not loader.isRunning()
        try:
            if wait_timeout_ms is None:
                wait_result = loader.wait()
            else:
                wait_result = loader.wait(max(0, int(wait_timeout_ms)))
        except Exception:
            wait_result = False
        finished = bool(wait_result)
        try:
            finished = finished or not loader.isRunning()
        except Exception:
            pass
        if not finished:
            return False
        self._finalize_focus_loader(loader, start_pending=False)
        return True

    def _on_focus_box_loaded(self, request_id: int, focus_box, used_path: str) -> None:
        if self._shutdown_requested or request_id != self._focus_display_request_id:
            _log.info(
                "[_on_focus_box_loaded] ignore stale request_id=%s current=%s used_path=%r",
                request_id,
                self._focus_display_request_id,
                used_path,
            )
            return
        _log.info(
            "[_on_focus_box_loaded] request_id=%s used_path=%r focus_box=%r",
            request_id,
            used_path,
            focus_box,
        )
        panel = getattr(self, "_focus_display_panel", None) or self.preview_panel
        active = getattr(self, "_active_preview_panel", lambda: self.preview_panel)()
        if panel is active:
            panel.set_focus_box(focus_box)

    def _on_focus_loader_finished(self, loader: FocusBoxLoader) -> None:
        self._finalize_focus_loader(loader, start_pending=True)

    def _finalize_focus_loader(self, loader: FocusBoxLoader, *, start_pending: bool) -> None:
        if loader is not self._focus_loader:
            return
        self._focus_loader = None
        try:
            loader.focus_loaded.disconnect(self._on_focus_box_loaded)
        except Exception:
            pass
        try:
            loader.deleteLater()
        except Exception:
            pass
        if self._shutdown_requested or not start_pending:
            self._focus_pending_request = None
            return
        pending = self._focus_pending_request
        self._focus_pending_request = None
        if pending is not None:
            self._start_focus_loader(pending)

    def _begin_exiftool_shutdown(self) -> None:
        if self._exiftool_shutdown_thread is not None:
            return
        self._exiftool_shutdown_done.clear()

        def close_shared_process() -> None:
            try:
                close_exiftool_process()
            finally:
                self._exiftool_shutdown_done.set()

        worker = threading.Thread(
            target=close_shared_process,
            name="SuperViewerExifToolShutdown",
            daemon=True,
        )
        self._exiftool_shutdown_thread = worker
        worker.start()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._shutdown_finalized:
            super().closeEvent(event)
            return
        panel = getattr(self, "_fuji_lut_panel", None)
        if panel is not None and not panel.close():
            event.ignore()
            if not self._shutdown_retry_timer.isActive():
                self._shutdown_retry_timer.start(100)
            return
        photo_edit = getattr(self,"_photo_edit",None)
        if not self._shutdown_requested and photo_edit is not None:
            # Finish saves before shutting down the rest of the application.
            # If even the local journal failed, leave the usable window open.
            if not getattr(self,"_edit_close_pending",False) or any(
                    s.dirty and not s.error and s.recovery_serial<s.serial
                    for s in photo_edit.sessions.values()):
                self._edit_close_pending = True
                for session in photo_edit.sessions.values():
                    session.finish_gesture()
                photo_edit.flush(for_close=True)
            if photo_edit._saving:
                event.ignore()
                if not self._shutdown_retry_timer.isActive():
                    self._shutdown_retry_timer.start(25)
                return
            if photo_edit.unsafe_drafts():
                self._edit_close_pending = False
                event.ignore()
                QMessageBox.warning(self,"编辑草稿尚未保存",
                    "编辑参数和本地恢复草稿均未能写入，窗口暂时保留。请处理磁盘或目录权限问题后重试关闭，"
                    "也可先复制配方备份。\n"+"\n".join(photo_edit.unsafe_drafts()))
                return
        if not self._shutdown_requested:
            self._shutdown_requested = True
            if self._ui_theme_manager is not None:
                self._ui_theme_manager.remove_listener(self._apply_ui_theme)
                self._ui_theme_manager = None
            self._shutdown_started_at = _time.monotonic()
            _log.info("[shutdown] requested; stopping background work")
            try:
                self._file_list.stop_key_navigation_playback()
            except Exception:
                pass
            try:
                self._stop_focus_loader(wait=False)
            except Exception:
                pass
            try:
                self.image_info_tabs.request_shutdown()
            except Exception:
                pass
            try:
                self.preview_panel.request_shutdown()
                self.preview_a.request_shutdown()
            except Exception:
                pass
            try:
                self._bird_body.shutdown()
            except Exception:
                pass
            try:
                self._file_list.request_shutdown()
            except Exception:
                pass
            try:
                self._process_toolbar.request_shutdown()
            except Exception:
                pass
            try:
                self._bird_sharpness.request_shutdown()
            except Exception:
                pass
            try:
                self._bird_archive.request_shutdown()
            except Exception:
                pass
            try:
                self._rarity_edit.request_shutdown()
            except Exception:
                pass
            try:
                self._shooting_location.request_shutdown()
            except Exception:
                pass
            try:
                self._capture_time.request_shutdown()
            except Exception:
                pass
            try:
                self._bird_pinyin.request_shutdown()
            except Exception:
                pass
            try:
                self._bird_id.request_shutdown()
            except Exception:
                pass
            try:
                self._denoise.request_shutdown()
            except Exception:
                pass
            try:
                self._burst_info.request_shutdown()
            except Exception:
                pass
            self._video_frame_export.request_shutdown()
            self._image_png_export.request_shutdown()
            self._directory_files.request_shutdown()
            # Closing the shared stay-open process interrupts metadata calls
            # before the bounded worker waits below.  Its process teardown is
            # kept off the GUI thread because a wedged child may need a bounded
            # terminate/kill sequence.
            self._begin_exiftool_shutdown()

        focus_done = False
        tabs_done = False
        preview_done = False
        try:
            focus_done = self._stop_focus_loader(wait=True, wait_timeout_ms=25)
        except Exception:
            pass
        try:
            tabs_done = bool(self.image_info_tabs.shutdown(wait_timeout_ms=25))
        except Exception:
            pass
        try:
            preview_done = bool(self.preview_panel.shutdown(wait_timeout_ms=25))
            preview_done = bool(self.preview_a.shutdown(wait_timeout_ms=25)) and preview_done
        except Exception:
            pass
        exiftool_done = self._exiftool_shutdown_done.is_set()
        directory_scans_done = not self._file_list.has_pending_directory_scans()
        pool_pending = getattr(self._file_list, 'has_pending_pool_work', lambda: False)
        directory_scans_done = directory_scans_done and not pool_pending()
        bird_sharpness_done = self._bird_sharpness.is_shutdown_done()
        archive_done = self._bird_archive.is_shutdown_done()
        bird_pinyin_done = self._bird_pinyin.is_shutdown_done()
        shooting_location_done = self._shooting_location.is_shutdown_done()
        capture_time_done = self._capture_time.is_shutdown_done()
        rarity_edit_done = self._rarity_edit.is_shutdown_done()
        bird_id_done = self._bird_id.is_shutdown_done()
        denoise_done = self._denoise.is_shutdown_done()
        bird_body_done = self._bird_body.is_shutdown_done()
        burst_info_done = self._burst_info.is_shutdown_done()
        video_frame_export_done = self._video_frame_export.is_shutdown_done()
        image_png_export_done = self._image_png_export.is_shutdown_done()
        directory_files_done = self._directory_files.is_shutdown_done()
        pending_state = (
            video_frame_export_done, image_png_export_done, directory_files_done,
            focus_done, tabs_done, preview_done, exiftool_done, directory_scans_done, bird_sharpness_done,
            burst_info_done, denoise_done, bird_body_done, archive_done, bird_id_done, bird_pinyin_done, shooting_location_done, rarity_edit_done, capture_time_done,
        )
        if not all(pending_state):
            if pending_state != self._shutdown_pending_state:
                _log.info(
                    "[shutdown] waiting focus=%s image_info=%s preview=%s exiftool=%s directory_scans_and_pool=%s bird_sharpness=%s burst_info=%s denoise=%s bird_body=%s archive=%s bird_id=%s bird_pinyin=%s shooting_location=%s rarity_edit=%s capture_time=%s video_frame_export=%s image_png_export=%s directory_files=%s",
                    focus_done,
                    tabs_done,
                    preview_done,
                    exiftool_done,
                    directory_scans_done,
                    bird_sharpness_done,
                    burst_info_done,
                    denoise_done,
                    bird_body_done,
                    archive_done,
                    bird_id_done,
                    bird_pinyin_done,
                    shooting_location_done,
                    rarity_edit_done,
                    capture_time_done,
                    video_frame_export_done,
                    image_png_export_done,
                    directory_files_done,
                )
                self._shutdown_pending_state = pending_state
            event.ignore()
            self.hide()
            if not self._shutdown_retry_timer.isActive():
                self._shutdown_retry_timer.start(25)
            return

        try:
            self._file_list.shutdown()
        except Exception:
            pass
        try:
            if self._main_splitter_state_save_timer.isActive():
                self._main_splitter_state_save_timer.stop()
            self._save_main_splitter_state()
        except Exception:
            pass
        self._shutdown_finalized = True
        elapsed_s = (
            max(0.0, _time.monotonic() - self._shutdown_started_at)
            if self._shutdown_started_at is not None
            else 0.0
        )
        _log.info("[shutdown] finalized elapsed=%.3fs", elapsed_s)
        super().closeEvent(event)
        # The first deferred close hides the window so shutdown appears
        # immediate.  Once hidden, accepting a later close event does not
        # reliably emit QApplication.lastWindowClosed, leaving the Qt event
        # loop alive with no windows.  Explicitly quit after all owned workers
        # have finished; quit() is idempotent if Qt already scheduled it.
        app = QApplication.instance()
        if app is not None:
            QTimer.singleShot(0, app.quit)


def main():
    from app_qt_language import install_chinese_dialogs

    # 打包运行时将工作目录设为 exe 所在目录，便于资源与插件加载
    if getattr(sys, "frozen", False):
        app_dir = os.path.dirname(os.path.abspath(sys.executable))
        if app_dir and os.path.isdir(app_dir):
            os.chdir(app_dir)
    reload_runtime_user_options()
    about_info = _load_superviewer_about_info()
    app_name = _get_product_display_name(about_info)
    _apply_runtime_app_identity(app_name)

    # 冷启动/二次启动：解析命令行文件列表，若已有实例在运行则转发后退出
    # 先创建支持 macOS QFileOpenEvent 的 QApplication：
    # 1) 冷启动 open -a App file
    # 2) 已运行实例接收 Finder/LaunchServices 的热打开事件
    # 3) 第二实例转发 QLocalSocket 前也已完成 Qt 初始化
    app = ensure_file_open_aware_application(sys.argv)
    install_chinese_dialogs(app)
    argv_files = get_initial_file_list_from_argv()
    app_id = (app_name or "SuperViewer").strip()
    if argv_files and send_file_list_to_running_app(app_id, argv_files):
        return
    if hasattr(app, "setApplicationName"):
        app.setApplicationName(app_name)
    if hasattr(app, "setApplicationDisplayName"):
        app.setApplicationDisplayName(app_name)
    if hasattr(app, "setApplicationVersion"):
        app.setApplicationVersion(about_info.get("version", ""))
    icon_path = _get_app_icon_path()
    if icon_path:
        app.setWindowIcon(QIcon(icon_path))
    install_app_theme(app)
    window = MainWindow(initial_received_files=argv_files if argv_files else None)

    # 单例接收：其它进程「发送到本应用」时回调到主线程
    def on_files_received(paths):
        QTimer.singleShot(0, (lambda p: lambda: window._on_received_file_list(p))(paths))

    # macOS FileOpen 事件在窗口创建前可能已经到达，这里安装回调后会自动冲刷缓存。
    install_file_open_handler(app, on_files_received)

    receiver = SingleInstanceReceiver(app_id, on_files_received)
    if not receiver.start():
        _log.warning("[main] SingleInstanceReceiver failed to listen (another instance may be running)")
    window._single_instance_receiver = receiver

    def stop_receiver():
        _log.info("[main] Qt aboutToQuit emitted")
        try:
            if getattr(window, "_single_instance_receiver", None):
                window._single_instance_receiver.stop()
        finally:
            shutdown_exiftool_process()

    app.aboutToQuit.connect(stop_receiver)
    window.showMaximized()
    from SuperBirdUpdater.bridge import attach as attach_updater
    attach_updater(window, "SuperViewer")
    if argv_files:
        QTimer.singleShot(100, (lambda p: lambda: window._open_received_file_list(p))(argv_files))
    exit_code = app.exec()
    _log.info(
        "[main] Qt event loop exited code=%s window_visible=%s shutdown_finalized=%s",
        exit_code,
        window.isVisible(),
        window._shutdown_finalized,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # 打包后无控制台时把错误写入文件便于排查
        if getattr(sys, "frozen", False):
            import traceback
            app_dir = os.path.dirname(os.path.abspath(sys.executable))
            log_path = os.path.join(app_dir, "superviewer_error.txt")
            try:
                with open(log_path, "w", encoding="utf-8") as f:
                    traceback.print_exc(file=f)
            except Exception:
                pass
        raise
