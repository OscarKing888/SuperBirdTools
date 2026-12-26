"""用当前成片在品牌 LUT 之前的像素生成风格网格。悬停只在主图覆盖，不改变导出选择。"""
from __future__ import annotations

from functools import partial
import json
from pathlib import Path
import sqlite3

import numpy as np

try:
    from PyQt6.QtCore import QEvent, Qt, QTimer, QSize, pyqtSignal, QSignalBlocker
    from PyQt6.QtGui import QIcon, QPixmap, QImage
    from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QLabel, QSlider, QCheckBox, QLineEdit, QPushButton, QListWidget,
                                  QListWidgetItem, QListView, QScrollArea, QStyledItemDelegate)
except ImportError:
    from PyQt5.QtCore import QEvent, Qt, QTimer, QSize, pyqtSignal, QSignalBlocker
    from PyQt5.QtGui import QIcon, QPixmap, QImage
    from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QLabel, QSlider, QCheckBox, QLineEdit, QPushButton, QListWidget,
                                  QListWidgetItem, QListView, QScrollArea, QStyledItemDelegate)

from app_common.image_processing_types import check_cancelled
from app_common.photo_edit.brand_luts import X100VI_LUTS, XT5_LUTS
from fuji_lut.chart import FILMS
from app_common.photo_edit.local_luts import LOCAL_LABEL_PREFIX, local_lut_labels, update_local_lut
from image_denoise.adaptive_detail import ADAPTIVE_IDS
from .fuji_style_picker import BATCH_FILMS, SAME_FILM
from .photo_edit_forms import X100VI_CATEGORY, XT5_CATEGORY
from .sony_look_controls import _row, _combo
from .sony_look_library import GALLERY_WIDTHS, gallery_width, set_favorite, set_gallery_width
from .sony_look_strength import brand_rows
from .sony_look_task import preview_image
from .sony_look_worker import _apply_layer

_ROLE = getattr(Qt, "ItemDataRole", Qt).UserRole


def _base(folder):
    record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    name = "brand-base.npy" if record.get("brand_base") else "pixels.npy"
    pixels = np.load(folder / name, mmap_mode="r", allow_pickle=False)
    mask = folder / "subject.npy"
    return (pixels, np.load(mask, mmap_mode="r", allow_pickle=False) if mask.is_file() else None,
            record.get("denoise_detail_preset") in ADAPTIVE_IDS)


def thumbnails(folder, keys, layers, strength, stop, *, viewport=None, publish=None, edge=192):
    import cv2

    check_cancelled(stop)
    base, alpha, _ = _base(folder)
    if viewport:
        # 放大时用同一块鸟羽对比风格。蒙版和底图按完全相同的像素边界取样。
        h, w = base.shape[:2]
        x, y, right, bottom = (round(min(1., max(0., v)) * n) for v, n in zip(viewport, (w, h, w, h)))
        if right > x and bottom > y:
            base = base[y:bottom, x:right]
            if alpha is not None:
                alpha = alpha[y:bottom, x:right]
    h, w = base.shape[:2]
    scale = min(1, edge / max(h, w))
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    rgb = cv2.resize(base, size, interpolation=cv2.INTER_AREA)
    if alpha is not None:
        alpha = cv2.resize(alpha, size, interpolation=cv2.INTER_AREA)
    images = {}
    for key in keys:
        check_cancelled(stop)
        try:
            styled = _apply_layer(rgb, key, strength, False, stop, layers=layers, alpha=alpha)
            pixels = (styled >> 8).astype(np.uint8)
            fmt = getattr(QImage, "Format", QImage).Format_RGB888
            image = QImage(pixels.data, *size, pixels.strides[0], fmt).copy()
        except (ValueError, OSError, sqlite3.Error) as exc:
            image = str(exc)
        if publish is None:
            images[key] = image
        else:
            check_cancelled(stop)
            publish(key, image)
    return images


def _hover_image(folder, key, layers, strength, stop):
    base, alpha, adaptive = _base(folder)
    styled = _apply_layer(base, key, strength, adaptive, stop, layers=layers, alpha=alpha)
    bands = brand_rows(styled, None, 100, display=True, adaptive=adaptive, cancelled=stop)
    return preview_image(bands, styled.shape[1], styled.shape[0])


class _GridDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return self.parent().gridSize()

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        # 仅缩短紧凑格子的显示名。列表检索、辅助功能、提示仍使用原名。
        width = self.parent().gridSize().width() - 8
        if option.text.startswith("Monochrome") and option.fontMetrics.horizontalAdvance("Monochrome") > width:
            option.text = option.text.replace("Monochrome", "Mono", 1)
        elif option.text == "ETERNA Bleach Bypass" and option.fontMetrics.horizontalAdvance("Bleach Bypass") > width:
            option.text = "ETERNA BB"


class _StyleGrid(QListWidget):
    left = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.aspect = 0.75
        self.setAccessibleName("当前照片风格缩略图")
        self.setViewMode(getattr(QListView, "ViewMode", QListView).IconMode)
        self.setMovement(getattr(QListView, "Movement", QListView).Static)
        self.setFlow(getattr(QListView, "Flow", QListView).LeftToRight)
        self.setWrapping(True)
        self.setWordWrap(True)
        self.setItemDelegate(_GridDelegate(self))
        self.setUniformItemSizes(True)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(getattr(QListView, "ScrollMode", QListView).ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(getattr(Qt, "ScrollBarPolicy", Qt).ScrollBarAlwaysOff)

    def fit(self, height, lines, target=0):
        # 用控件宽度计算可容纳的列数，不让滚动条的出现和消失反复改变列数。
        frame = 2 * self.frameWidth()
        available = max(1, self.width() - frame - 2)
        metrics = self.fontMetrics()
        caption = lines * metrics.height() + 12
        minimum = max(72, metrics.horizontalAdvance("REALA ACE") + 4)
        count = max(1, self.count())
        limit = min(count, max(1, available // minimum))
        budget = max(caption + 48, height - frame)

        if target:
            # 用户选的是目标图宽；窄栏允许收缩，保留偏好供下次拉宽。
            columns = min(limit, max(1, available // (target + 6)))
            # 同一批风格共用底图，按取样区域的宽高比给横幅照片收紧行间距。
            edge = min(target, available)
            photo = max(1, min(budget - caption, round(edge * self.aspect)))
        else:
            # 在能看全的排法中选照片最大的，同样大小时优先给名称留宽度。
            # 实在放不下时保留最小图高，按最大列数纵向滚动。
            columns, photo = limit, 48
            for n in range(limit, 0, -1):
                rows = (count + n - 1) // n
                size = min(144, available * 3 // (4 * n), budget // rows - caption)
                if size >= photo:
                    columns, photo = n, size
                    if photo == 144:
                        break
        rows = (count + columns - 1) // columns
        if lines == 1:  # 空分类只显示一行提示。
            photo = 0
        policy = getattr(Qt, "ScrollBarPolicy", Qt)
        overflow = rows * (photo + caption) > budget
        self.setVerticalScrollBarPolicy(policy.ScrollBarAlwaysOn if overflow else policy.ScrollBarAlwaysOff)
        # 按实际视口扣掉系统滚动条，避免刚好整除时 Qt 把末列挤到下一行。
        width = max(1, (self.viewport().width() - 2) // columns)
        grid = QSize(width, photo + caption)
        icon = QSize(max(1, min(target or 192, width - 6)), photo)
        if grid != self.gridSize() or icon != self.iconSize():
            self.setGridSize(grid)
            self.setIconSize(icon)
        self.setFixedHeight(frame + min(budget, rows * grid.height()))

    def leaveEvent(self, event):
        self.left.emit()
        super().leaveEvent(event)

    def hideEvent(self, event):
        # 键盘收起分组时缩略图可能收不到 leaveEvent，按鼠标离开处理临时预览。
        self.left.emit()
        super().hideEvent(event)


class LookGallery(QWidget):
    _icon_ready = pyqtSignal(object, str, object)

    def __init__(self, section):
        super().__init__(section.lut_group.body)
        self.s = s = section
        self.hide()
        self._hover = None
        self._pending = QTimer(self)
        self._pending.setSingleShot(True)
        self._pending.timeout.connect(self._preview)
        self._viewport_timer = QTimer(self)
        self._viewport_timer.setSingleShot(True)
        self._viewport_timer.timeout.connect(self._icons)
        self._items = {}
        self._context = None
        self._icon_request = None
        self._icon_ready.connect(self._show_icon)
        self._region = None
        self._key = ""
        self._delete = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.category = _combo(self, "风格分类", 16)
        self.category.addItems(["全部风格", "收藏", SAME_FILM, BATCH_FILMS, X100VI_CATEGORY, XT5_CATEGORY,
                                "内置滤镜", "拍鸟", "人像", "风景", "尼康", "佳能", "富士", "本地"])
        self.favorite = QCheckBox("收藏", self)
        self.favorite.setEnabled(False)
        layout.addWidget(_row(self, self.category, self.favorite))
        self.zoom = QSlider(getattr(Qt, "Orientation", Qt).Horizontal, self)
        self.zoom.setAccessibleName("风格缩略图大小")
        self.zoom.setRange(0, len(GALLERY_WIDTHS) - 1)
        self.zoom.setPageStep(3)
        self.zoom.setToolTip("最左为自动适应，向右放大。栏宽不足时按可用空间显示。")
        self.zoom_label = QLabel("自适应", self)
        self.zoom_label.setMinimumWidth(self.zoom_label.fontMetrics().horizontalAdvance("384 px"))
        self.auto_zoom = QPushButton("自动", self)
        self.auto_zoom.setToolTip("恢复自动适应")
        self.auto_zoom.setEnabled(False)
        layout.addWidget(_row(self, QLabel("缩略图", self), self.zoom, self.zoom_label, self.auto_zoom))
        self._zoom_loaded = False
        self._edge = 192
        self._zoom_anchor = None
        self.strip = _StyleGrid(self)
        self._page = None
        self._reveal = False
        self._anchor = None
        self._lines = 2
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._fit_grid)
        layout.addWidget(self.strip)
        self.name = QLineEdit(self)
        self.name.setAccessibleName("个人 LUT 名称")
        self.rename = QPushButton("改名", self)
        self.remove = QPushButton("删除", self)
        self.manage = _row(self, self.name, self.rename, self.remove)
        layout.addWidget(self.manage)
        self.manage.hide()
        self.zoom.valueChanged.connect(self._zoom_changed)
        self.zoom.sliderReleased.connect(self._save_zoom)
        self.auto_zoom.clicked.connect(lambda: self.zoom.setValue(0))
        self.category.currentIndexChanged.connect(self.refresh)
        self.strip.itemClicked.connect(self.choose)
        self.strip.itemActivated.connect(self.choose)
        self.strip.itemEntered.connect(self.hover)
        self.strip.left.connect(self.cancel_hover)
        self.strip.viewportEntered.connect(self.cancel_hover)
        self.favorite.toggled.connect(self.toggle_favorite)
        self.rename.clicked.connect(lambda: self.update_personal(False))
        self.remove.clicked.connect(lambda: self.update_personal(True))
        self.name.textEdited.connect(self.reset_delete)
        s.extra.gallery_toggle.toggled.connect(self.toggle)

    def _display_zoom(self, width):
        self.zoom_label.setText(f"{width} px" if width else "自适应")
        self.auto_zoom.setEnabled(bool(width))
        self._layout_timer.start(0)

    def _zoom_changed(self, index):
        # 优先跟随可见的选中项；已经滚到其他区域时保留当前浏览位置。
        grid = self.strip
        selected = grid.currentItem()
        if selected is None or not grid.viewport().rect().intersects(grid.visualItemRect(selected)):
            selected = grid.itemAt(grid.viewport().rect().center())
        self._zoom_anchor = selected.data(_ROLE) if selected else None
        self._display_zoom(GALLERY_WIDTHS[index])
        if not self.zoom.isSliderDown():
            self._save_zoom()

    def _save_zoom(self):
        width = GALLERY_WIDTHS[self.zoom.value()]
        try:
            set_gallery_width(width)
        except (OSError, sqlite3.Error) as exc:
            self.s._message(f"无法保存缩略图大小（{exc}）")
        # 拖动时复用已有图标，松开后按需在后台补大图，不重跑整张照片的显影。
        if width > self._edge:
            self._icons(force=True)

    def showEvent(self, event):
        super().showEvent(event)
        # 调色页在构造完分组后才装入滚动区。监听实际视口，排除顶部状态和固定导出栏。
        if self._page is None:
            page = self.parentWidget()
            while page is not None and not isinstance(page, QScrollArea):
                page = page.parentWidget()
            self._page = page
            if page is not None:
                page.viewport().installEventFilter(self)
            for widget in (self.strip, self.strip.viewport(), self.s.extra.switches, self.manage, self.category):
                widget.installEventFilter(self)
        self._layout_timer.start(0)

    def eventFilter(self, obj, event):
        types = getattr(QEvent, "Type", QEvent)
        if event.type() in (types.Resize, types.Move, types.FontChange, types.StyleChange, types.Show, types.Hide):
            self._layout_timer.start(0)
        return super().eventFilter(obj, event)

    def _fit_grid(self):
        if not self.isVisible():
            return
        page = self._page
        switches = self.s.extra.switches
        height = page.viewport().height() if page else self.window().height()
        if not self.manage.isHidden():
            height -= self.manage.sizeHint().height() + self.layout().spacing()
        # 上方控件高度会随栏宽和字体变化，按实际布局留位。
        origin = switches.mapTo(self.s.lut_group, switches.rect().topLeft()).y()
        top = self.strip.mapTo(self.s.lut_group, self.strip.rect().topLeft()).y()
        self.strip.fit(height - (top - origin) - 8, self._lines, GALLERY_WIDTHS[self.zoom.value()])
        item = self._items.get(self._zoom_anchor)
        if item is not None:
            self.strip.doItemsLayout()
            self.strip.scrollToItem(item)
        self._zoom_anchor = None
        if page:
            # 首次选富士胶片会在上方插入机型和批次行。用户自行滚走后不再跟随。
            bar = page.verticalScrollBar()
            y = switches.mapTo(page.widget(), switches.rect().topLeft()).y() - 4
            if self._reveal or bar.value() == self._anchor:
                bar.setValue(y)
            self._anchor = y
            self._reveal = False

    def reset_delete(self):
        self._delete = None
        self.remove.setText("删除")

    def toggle(self, show):
        if show and not self._zoom_loaded:
            try:
                width = gallery_width()
            except (OSError, sqlite3.Error) as exc:
                self.s._message(f"无法读取缩略图大小（{exc}）")
            else:
                with QSignalBlocker(self.zoom):
                    self.zoom.setValue(GALLERY_WIDTHS.index(width))
                self._display_zoom(width)
                self._zoom_loaded = True
        self._reveal = show
        self.setVisible(show)
        self.cancel_hover()
        if show:
            if self.s._selection() not in self.s._results:
                self.s._look_activated()
            self.refresh()
        else:
            self._viewport_timer.stop()
            self.s._stop_helpers("thumbnails")

    def _selected(self, key):
        s = self.s
        self._key = key
        self.reset_delete()
        self.favorite.setEnabled(bool(key))
        with QSignalBlocker(self.favorite):
            self.favorite.setChecked(key in s.extra.favorites)
        self.manage.setVisible(key.startswith("local-"))
        self.name.setText(s.brand_labels.get(key, "").removeprefix(LOCAL_LABEL_PREFIX))
        self.name.setCursorPosition(0)

    def sync_selection(self):
        # 切换下拉框或恢复配方时立即同步缩略图和收藏目标，不必等待全图完成。
        if self.isHidden():
            return
        key = self.s.brand.currentData() or ""
        if self._context != self._group_context():
            self.refresh()
            return
        if key != self._key:
            self._selected(key)
        item = self._items.get(key)
        if item is not None:
            self.strip.setCurrentItem(item)
        else:
            self.strip.setCurrentRow(-1)

    def _group_context(self):
        category = self.category.currentText()
        if category in ("全部风格", "富士"):
            return self.s.fuji.active
        if category not in (SAME_FILM, BATCH_FILMS):
            return None
        entry = self.s.fuji.catalog.entries.get(self.s.brand.currentData())
        if entry:
            group, film = entry
            return film if category == SAME_FILM else group
        return None

    def _options(self, label):
        s = self.s
        catalog = s.fuji.catalog
        if label in (X100VI_CATEGORY, XT5_CATEGORY):
            yield from (X100VI_LUTS if label == X100VI_CATEGORY else XT5_LUTS).items()
            return
        if label == SAME_FILM:
            for key in catalog.matches(self._context):
                group, _ = catalog.entries[key]
                yield key, group.model + "\n" + group.label.replace(" · ", "\n", 1)
            return
        if label == BATCH_FILMS:
            films = catalog.groups.get(self._context, {})
            for film in FILMS:
                if film in films:
                    yield films[film], film
            return
        # 总览每款胶片只画一次。收藏和明确选择的分类仍能定位各自的具体 ID。
        if label in ("全部风格", "富士"):
            keys = (s.brand.itemData(i) for i in range(s.brand.count()))
        else:
            keys = s.brand_labels
        for key in keys:
            if not key:
                continue
            name = s.brand_labels[key]
            if label == "内置滤镜":
                match = key.startswith("effect-")
            elif label == "收藏":
                match = key in s.extra.favorites
            else:
                match = label == "全部风格" or label in name or (label == "富士" and key in catalog.entries)
            if match:
                if key in catalog.entries:
                    group, film = catalog.entries[key]
                    if label in ("收藏", "本地"):
                        yield key, f"{group.model} · {film}\n{group.label}"
                    elif group != s.fuji.active:
                        yield key, f"{group.model} · {film}"
                    else:
                        yield key, film
                else:
                    yield key, name.split(" · ", 1)[-1]

    def refresh(self):
        self._viewport_timer.stop()
        self._icon_request = None
        self.s._stop_helpers("thumbnails")
        if self.isHidden():
            return
        s = self.s
        self.cancel_hover()
        self.strip.clear()
        label = self.category.currentText()
        self._items = available = {}
        self._context = self._group_context()
        self._lines = 3 if label in (SAME_FILM, "收藏", "本地") else 2
        self._layout_timer.start(0)
        for key, caption in self._options(label):
            item = QListWidgetItem(caption, self.strip)
            item.setToolTip(s.fuji.description(key))
            item.setData(_ROLE, key)
            available[key] = item
        self._selected(s.brand.currentData() or "")
        self.sync_selection()
        if not available:
            empty = "暂无收藏" if label == "收藏" else "此分类暂无风格"
            if label in (SAME_FILM, BATCH_FILMS):
                empty = "请先选择富士胶片"
            self._lines = 1
            item = QListWidgetItem(empty, self.strip)
            item.setFlags(getattr(Qt, "ItemFlag", Qt).NoItemFlags)
            return
        self._icons(force=True)

    def viewport_changed(self):
        # 平移期间主图保持流畅，停下后只更新图标，保留分类、滚动位置和改名输入。
        if self.isVisible() and not self.s._suspended and not self.s._closing:
            self._viewport_timer.start(180)

    def _icons(self, *, force=False):
        s, available = self.s, self._items
        if not available or self.isHidden() or s._suspended or s._closing or not s.photo:
            return
        key = s._selection()
        result = s._results.get(key)
        if not result:
            return
        viewport = s.viewport_provider(str(s.photo)) if s.viewport_provider else None
        if not force and viewport == self._region:
            return
        self._region = viewport

        # 冷启动时逐张发布，先显示当前风格。后台只创建 QImage，图标由主线程更新。
        self._icon_request = (s._revision, key)
        keys = sorted(available, key=lambda lut: lut != key.brand_lut)
        self._edge = GALLERY_WIDTHS[-1] if GALLERY_WIDTHS[self.zoom.value()] > 192 else 192
        function = partial(thumbnails, Path(result.workspace.name), keys, key.layers,
                           int(s.brand_strength.value()), viewport=viewport, edge=self._edge,
                           publish=partial(self._icon_ready.emit, self._icon_request))
        s.background("thumbnails", function, lambda _: None, resources=(result.workspace,))

    def _show_icon(self, request, lut, image):
        s = self.s
        # 切换照片、分类或缩放区域后，旧请求已排队的信号也要丢弃。
        if (request is not self._icon_request or self.isHidden() or s._suspended or s._closing
                or request[0] != s._revision or request[1] != s._selection()):
            return
        item = self._items[lut]
        if isinstance(image, str):
            item.setToolTip(image)
            return
        # 系统默认会给已选图标套上高亮色，干扰对 LUT 原色的判断。保留文字选中态。
        aspect = min(1., image.height() / max(1, image.width()))
        if self.strip.aspect != aspect:
            self.strip.aspect = aspect
            if self.zoom.value():
                self._layout_timer.start(0)
        pixmap = QPixmap.fromImage(image)
        icon = QIcon(pixmap)
        icon.addPixmap(pixmap, getattr(QIcon, "Mode", QIcon).Selected)
        item.setIcon(icon)

    def choose(self, item):
        self.cancel_hover()
        key = item.data(_ROLE)
        if key:
            self._selected(key)
            self.s.fuji.select(key)
            self.s._look_activated()

    def toggle_favorite(self, checked):
        try:
            set_favorite(self._key, checked)
        except (OSError, sqlite3.Error) as exc:
            self.s._message(str(exc))
            self._selected(self._key)
            return
        if checked:
            self.s.extra.favorites.add(self._key)
        else:
            self.s.extra.favorites.discard(self._key)
        self.refresh()

    def update_personal(self, deleting):
        s = self.s
        key = self._key
        if not key.startswith("local-"):
            return
        if deleting and self._delete != key:
            self._delete = key
            self.remove.setText("确认删除")
            s._message("将从个人库移除该 LUT。已保存的配方会保留引用，重新导入同一文件即可恢复。")
            return
        try:
            update_local_lut(key, None if deleting else self.name.text())
            labels = local_lut_labels()
            s._library_revision += 1
            s._add_local_luts(labels, s.fuji.titles)
            if deleting:
                s.extra.favorites.discard(key)
                set_favorite(key, False)
                s._settings_changed()
            else:
                s._controls()
        except (OSError, ValueError, sqlite3.Error) as exc:
            s._message(str(exc))
        self.refresh()

    def cancel_hover(self):
        self._pending.stop()
        self.s._stop_helpers("hover")
        if self._hover is not None:
            self._hover = None
            if self.s.photo:
                self.s.overlay_changed.emit(str(self.s.photo), None)
            if not self.s._closing and not self.s._suspended:
                self.s.comparison.changed()

    def hover(self, item):
        self.cancel_hover()
        key = item.data(_ROLE)
        if key and key != self.s.brand.currentData():
            self._hover = key
            self._pending.start(320)

    def _preview(self):
        s = self.s
        key = s._selection()
        if not self._hover or not s.comparison.available() or self.isHidden():
            return
        result = s._results[key]
        hover = self._hover
        fn = partial(_hover_image, Path(result.workspace.name), hover, key.layers, int(s.brand_strength.value()))

        def show(image):
            if self._hover == hover and key == s._selection() and s.comparison.available():
                s.overlay_changed.emit(str(s.photo), {"hover": image})
        s.background("hover", fn, show, resources=(result.workspace,))
