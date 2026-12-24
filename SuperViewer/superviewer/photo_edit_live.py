"""分区曲线的屏幕刷新。保留全尺寸画布、视野与导出源，拖动结束仍走正式浮点渲染。"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil, floor, sqrt
from time import monotonic

import numpy as np

try:
    from PyQt6.QtCore import Qt, QTimer, QRectF
    from PyQt6.QtGui import QImage
except ImportError:
    from PyQt5.QtCore import Qt, QTimer, QRectF
    from PyQt5.QtGui import QImage

from app_common.image_processing_types import ImageProcessingCancelled, check_cancelled
from app_common.photo_edit.assets import load_asset
from app_common.photo_edit.cache import ImageCache
from app_common.photo_edit.model import Recipe
from app_common.photo_edit.native import render_pixels
from app_common.photo_edit.pipeline import render_recipe, resolve_input_geometry

_FORMAT = getattr(QImage, "Format", QImage)
_MAX_MIXED_PIXELS = 256_000
# 这些步骤的每个输出通道只依赖同一输入通道，可一次性对灰阶表求出整条变换。
_CHANNEL_STEPS = {"curves", "levels", "brightnessContrast", "exposure", "invert", "posterize", "colorBalance"}
# Camera RAW 先于全部调色步骤，独立标记不会和导入配方的字符串步骤编号冲突。
CAMERA_CURVE = object()
_CHANNEL_CAMERA = {"exposure", "temperature", "tint", "pointCurve", "pointCurveRed", "pointCurveGreen",
                   "pointCurveBlue", "curveHighlights", "curveLights", "curveDarks", "curveShadows", "curveSplits"}


@dataclass
class _GestureBuffers:
    """一段连续手势只转换一次已显示的画面。结束后随最后一个读取任务释放。"""
    image: QImage | None = None
    spare: QImage | None = None
    lookups: dict = field(default_factory=dict)
    validated: bool = False

    def bgra(self):
        if self.image.format() not in (_FORMAT.Format_ARGB32, _FORMAT.Format_RGB32):
            self.image = self.image.convertToFormat(_FORMAT.Format_ARGB32)
        data = self.image.constBits()
        data.setsize(self.image.sizeInBytes())
        rows = np.frombuffer(data, np.uint8).reshape(self.image.height(), self.image.bytesPerLine() // 4, 4)
        return rows[:, :self.image.width()]


@dataclass
class CurveFrame:
    image: QImage
    view: QRectF | None = None
    destination: QRectF | None = None

    def paint(self, painter, rect):
        if self.view is not None and self.view != rect:
            return False
        painter.drawImage(self.destination if self.destination is not None else rect, self.image)
        return True


def _image_buffer(width, height, fmt, image=None):
    if image is None or image.width() != width or image.height() != height or image.format() != fmt:
        image = QImage(width, height, fmt)
    if image.isNull():
        raise MemoryError("无法创建交互帧")
    data = image.bits()
    data.setsize(image.sizeInBytes())
    return image, np.frombuffer(data, np.uint8).reshape(height, width, 4)


def display_pixels(rgba, cancelled, dst=None):
    """渲染结果已经限制在 [0,1]，可一次转换并舍入。Qt 使用原生 BGRA 字节顺序。"""
    import cv2
    check_cancelled(cancelled)
    band = cv2.convertScaleAbs(rgba, alpha=255)
    check_cancelled(cancelled)
    return cv2.cvtColor(band, cv2.COLOR_RGBA2BGRA, dst=dst)


def display_image(rgba, cancelled):
    image, pixels = _image_buffer(rgba.shape[1], rgba.shape[0], _FORMAT.Format_ARGB32)
    display_pixels(rgba, cancelled, pixels)
    return image.convertToFormat(_FORMAT.Format_ARGB32_Premultiplied)


def _curve_key(state, prefix, developed):
    return ImageCache.key(["curve-screen-v1", state.source, state.fingerprint, state.active,
                           developed.key if developed else None, prefix.signature()])


def prepare_curve_cache(state, prefix, pixels, *, cache, developed, cancelled):
    """准备编辑画面时直接留存曲线之前的显示像素，首次拖动也无需重算 Camera RAW。"""
    if pixels.size <= cache.memory_bytes // 2:
        key = _curve_key(state, prefix, developed)
        cached = cache.get_memory(key)
        size = pixels.shape[1], pixels.shape[0]
        if cached is None:
            screen = display_pixels(pixels, cancelled)
            cache.put(key, screen, size)
        else:
            screen = cached[0]
        # 完整构图的样本只和曲线之前的输入有关。提前缩放一次，避免第一次拖动时
        # 还要等待数千万像素的面积取样。放大局部时仍然从整张底图按视野截取。
        tail = state.current.recipe.steps[len(prefix.steps):]
        if (pixels.size > 4 * _MAX_MIXED_PIXELS and any(s.enabled and s.kind not in _CHANNEL_STEPS for s in tail)
                and cache.get_memory(key + "-fit") is None):
            check_cancelled(cancelled)
            cache.put(key + "-fit", _mixed_sample(screen), size)


def _visible_region(pixels, view, visible):
    """切在整像素边缘，保留插值边界。放大时不能将取整后的区域拉伸到视口。"""
    h, w = pixels.shape[:2]
    x = w / view.width()
    y = h / view.height()
    left = max(0, floor((visible.left() - view.left()) * x) - 1)
    top = max(0, floor((visible.top() - view.top()) * y) - 1)
    right = min(w, ceil((visible.right() - view.left()) * x) + 1)
    bottom = min(h, ceil((visible.bottom() - view.top()) * y) + 1)
    destination = QRectF(view.left() + left / x, view.top() + top / y, (right-left) / x, (bottom-top) / y)
    return pixels[top:bottom, left:right], destination


def _mixed_sample(tile, scale=1.):
    import cv2
    height, width = tile.shape[:2]
    scale = min(1., sqrt(_MAX_MIXED_PIXELS / (width * height)), scale)
    size = max(1, round(width * scale)), max(1, round(height * scale))
    output = cv2.resize(tile, size, interpolation=cv2.INTER_AREA)
    if output.dtype == np.uint8:
        output = cv2.cvtColor(output, cv2.COLOR_BGRA2RGBA).astype(np.float32) / 255
    return output


def _visible_pixels(pixels, view, visible):
    """后置步骤混合通道时，仅在当前可见区域计算交互帧，放大查看时从全幅重新取样。"""
    tile, destination = _visible_region(pixels, view, visible)
    scale = min(destination.width() / tile.shape[1], destination.height() / tile.shape[0])
    return _mixed_sample(tile, scale), destination.getRect()


def _table_frame(bgra, recipe, view, visible, cancelled, buffers=None):
    import cv2
    # 用正式渲染器求表，保留自然样条、单色通道和后续色阶的顺序。透明度始终直通。
    ramp = np.linspace(0, 1, 256, dtype=np.float32)
    source = np.ones((1, 256, 4), np.float32)
    source[:, :, :3] = ramp[:, None]
    rendered = render_pixels(source, recipe, cancelled=cancelled)
    table = display_pixels(rendered, cancelled)
    table[0, :, 3] = np.arange(256, dtype=np.uint8)
    if view == visible:
        destination = view = None
    else:
        bgra, destination = _visible_region(bgra, view, visible)
    h, w = bgra.shape[:2]
    spare = None
    if buffers:
        spare, buffers.spare = buffers.spare, None
    image, pixels = _image_buffer(w, h, _FORMAT.Format_ARGB32, spare)
    cv2.LUT(bgra, table, dst=pixels)
    return CurveFrame(image, view, destination)


def render_curve_frame(state, step_id, cache, developed, view, visible, buffers, cancelled):
    recipe = state.current.recipe
    if step_id is CAMERA_CURVE:
        prefix = Recipe()
        if any(key not in _CHANNEL_CAMERA and value != prefix.camera[key] for key, value in recipe.camera.items()):
            # 局部明暗、锐化和暗角等依赖完整构图。仅临时绘制全幅取样，不能对灰阶表或裁切区域显影。
            result = render_recipe(state, proxy=True, cache=cache, developed=developed,
                                   cancelled=cancelled, histogram=False)
            return CurveFrame(display_image(result.rgba, cancelled))
        tail = recipe
    else:
        index = next(i for i, step in enumerate(recipe.steps) if step.id == step_id)
        prefix = Recipe(recipe.camera, recipe.steps[:index], recipe.camera_enabled)
        tail = Recipe(steps=recipe.steps[index:], camera_enabled=False)
    state.current.recipe = prefix
    separate = all(step.kind in _CHANNEL_STEPS for step in tail.steps if step.enabled)
    # 键只包含曲线之前的步骤。拖动中变化的控制点不影响底图，调换顺序或切换母片则不能复用。
    key = _curve_key(state, prefix, developed)
    full = cache.get_memory(key)
    # 刚启用曲线就开始拖动时，精确缓存可能还没生成。只在前序处理为空时借用
    # 已经显示的完整原图或匹配强度的显影画面，绝不把它写回正式解码缓存。
    use_display = full is None and buffers.image is not None and prefix.is_identity()
    tile_key = ImageCache.key([key, view.getRect(), visible.getRect(), use_display])
    tile = cache.get_memory(tile_key)
    if not separate and view == visible:
        fitted = cache.get_memory(key + "-fit")
        if fitted is not None:
            tile = fitted[0], view.getRect()
    if full is not None or tile is not None or use_display:
        if not buffers.validated:
            resolve_input_geometry(state, developed)
            for step in prefix.steps:
                if step.enabled and step.kind == "colorLookup" and step.params.get("asset"):
                    load_asset(state.source, step.params["asset"])
        if use_display and (separate or tile is None):
            full = buffers.bgra(), buffers.image.size()
    else:
        result = render_recipe(state, proxy=False, cache=cache, developed=developed, cancelled=cancelled,
                               histogram=False)
        # 通道独立时整幅查表，缩放与移动可立即跟随。小内存预算走可见区域分支。
        if result.rgba.size <= cache.memory_bytes // 2:
            full = display_pixels(result.rgba, cancelled), result.full_size
            cache.put(key, *full)
        else:
            tile = _visible_pixels(result.rgba, view, visible)
            cache.put(tile_key, *tile)
    check_cancelled(cancelled)
    buffers.validated = True
    if separate and full is not None:
        return _table_frame(full[0], tail, view, visible, cancelled, buffers)
    if tile is None:
        tile = _visible_pixels(full[0], view, visible)
        cache.put(tile_key, *tile)
    output = render_pixels(tile[0], tail, asset_loader=lambda ref: load_asset(state.source, ref),
                           cancelled=cancelled, lookup_cache=buffers.lookups)
    return CurveFrame(display_image(output, cancelled), view, QRectF(*tile[1]))


class LiveCurvePreview:
    """至多一项计算和一份最新参数。持续拖动可展示已完成的帧，换图和松手严格检查代次。"""
    def __init__(self, controller, ab, invalidate):
        self.controller = controller
        self.ab = ab
        self.invalidate = invalidate
        self._timer = QTimer(controller)
        self._timer.setTimerType(getattr(Qt, "TimerType", Qt).PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._start)
        # 数字框和键盘会为每一小步发出提交。仍逐步记录撤销，只在停下后补一次完整预览。
        self._key_timer = QTimer(controller)
        self._key_timer.setSingleShot(True)
        self._key_timer.setInterval(90)
        self._key_timer.timeout.connect(self._finish_keys)
        self._last_start = 0.
        self._pending = None
        self._active = None
        self._target = None
        self._generation = 0
        self._buffers = None
        self.dragging = False
        self._failed = False

    def targets(self, preview):
        return self._target is not None and self._target[0] is preview

    @property
    def reading(self):
        return self._active.source if self._active is not None else ""

    def cancel(self, preview=None):
        if preview is not None and (self._target is None or self._target[0] is not preview):
            return
        self._generation += 1
        self._buffers = None
        self.dragging = False
        self._timer.stop()
        self._key_timer.stop()
        self._failed = False
        self._pending = None
        if self._active:
            self._active.stop()
        if self._target:
            self._target[0].canvas.set_curve_frame()
            self._target = None

    def request(self, session, step_id, commit):
        ctl = self.controller
        preview = self.ab.active_panel()
        source = session.state.source
        if (preview.preview_source_mode() != "edited" or preview.edit_before() or
                not preview._is_current_path(source) or preview._navigation_playback_active or
                preview._fast_preview_only or not preview.canvas.isVisible() or not preview._has_canvas_pixmap()):
            return False
        developed = ctl.developed_input(source, preview)
        target = (preview, source, session.state.active, step_id, developed)
        first = target != self._target or not self.dragging
        key_step = commit and (first or self._key_timer.isActive())
        if first:
            self.cancel()
            self._target = target
            self._buffers = _GestureBuffers()
            if developed is not None and developed.display is not None:
                self._buffers.image = QImage(developed.display)
            elif developed is None and session.state.active == "original":
                self._buffers.image = preview.cached_curve_original(source, session.state.fingerprint)
            # 进入手势即撤销尚未完成的旧参数，画布保持上次完整分辨率及其几何。
            self.invalidate(preview)
            preview.begin_curve_drag()
        if key_step:
            self._key_timer.start()
        else:
            self._key_timer.stop()
        self.dragging = not commit or key_step
        if not self._failed:
            self._pending = (session, session.serial)
            self._schedule()
        return self.dragging

    def _finish_keys(self):
        self.dragging = False
        if self._target:
            self.controller.state_changed.emit(self._target[1])

    def _schedule(self):
        if self._pending and not self._active and not self._timer.isActive():
            # 限制提交频率，持续移动不延后第一个时钟点。
            self._timer.start(max(0, ceil(16 - (monotonic() - self._last_start) * 1000)))

    def _start(self):
        ctl = self.controller
        if not self._pending or not self._target or ctl._closing or ctl._suspended or ctl._file_busy:
            return
        preview, source, active, step_id, developed = self._target
        session, serial = self._pending
        self._pending = None
        view = preview.canvas._display_rect()
        if view is None or view.isEmpty():
            return
        visible = view.intersected(QRectF(preview.canvas.contentsRect()))
        if visible.isEmpty():
            return
        # 画布用 QRect 的整数中心定位，适应窗口时边缘可超出半个或一个逻辑像素。
        # 仍按原浮点矩形绘制，由画布裁切，避免把完整构图误判成局部放大。
        if view.width() - visible.width() <= 1.001 and view.height() - visible.height() <= 1.001:
            visible = view
        generation = self._generation
        buffers = self._buffers
        snapshot = session.snapshot()
        self._last_start = monotonic()

        def render(cancelled):
            return render_curve_frame(snapshot, step_id, ctl.cache, developed, view, visible, buffers, cancelled)

        def done(frame, error):
            self._active = None
            if error and generation == self._generation and not isinstance(error, ImageProcessingCancelled):
                # 首帧会校验照片与资源。校验失败后不得跳过检查继续复用过期的缓存。
                self._failed = True
                self._pending = None
                preview.canvas.set_curve_frame()
                ctl.error_changed.emit(source, str(error))
            elif (not error and generation == self._generation and not ctl._closing and not ctl._suspended
                    and not ctl._file_busy and ctl.session(source) is session and session.state.active == active
                    and ctl.developed_input(source, preview) is developed and preview._is_current_path(source)
                    and preview.preview_source_mode() == "edited" and not preview.edit_before()
                    and not preview._full_preview_loaded and not preview._fast_preview_only
                    and not preview._navigation_playback_active
                    and (serial == session.serial or self._pending and self.dragging)):
                previous = preview.canvas.set_curve_frame(frame)
                if self.dragging and previous is not None and previous.image.format() == _FORMAT.Format_ARGB32:
                    # 画布换帧后才能回收旧缓冲。若仍有读取者，下一次 bits() 会由 Qt 写时分离。
                    buffers.spare = QImage(previous.image)
            self._schedule()

        self._active = ctl._launch(render, done, developed=developed)
        self._active.source = source
