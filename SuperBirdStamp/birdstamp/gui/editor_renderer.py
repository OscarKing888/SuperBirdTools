"""editor_renderer.py – _BirdStampRendererMixin

Preview caching, render-settings building, image processing pipeline,
and the render_preview entry point.
Mixed into BirdStampEditorWindow via multiple inheritance.
"""
from __future__ import annotations
from birdstamp.image_dejitter.recognition import SubjectSettings, SUBJECT_KEYS
from birdstamp.image_dejitter.matching_options import MATCHING_KEYS, normalize_matching_settings
from birdstamp.image_dejitter.rigid_alignment import ALIGNMENT_MODE_KEY, normalize_alignment_mode

import hashlib
from pathlib import Path
from typing import Any, Iterable

from PIL import Image
from PyQt6.QtGui import QPixmap

from app_common.raw_preview_geometry import RAW_FOCUS_CROP_KEY, map_camera_focus_box
from app_common.preview_canvas import (
    normalize_preview_composition_grid_line_width,
    normalize_preview_composition_grid_mode,
)
from birdstamp.decoders.image_decoder import decode_image, decode_image_for_preview, read_decoded_image_size
from birdstamp.decoders.preview_source import PREVIEW_SOURCE_MESSAGE_KEY, PREVIEW_SOURCE_MODE_KEY
from birdstamp.render.text_scale import normalize_text_scale
from birdstamp.overlays.safe_area import normalize_platform, guide_box
from birdstamp.overlays.model import clone_override, effective_payload
from birdstamp import perf as birdstamp_perf
from birdstamp.crop_resolution import CropPixelContext
from birdstamp.export_preview import (
    PREVIEW_BIRD_BOX, PREVIEW_SIGNATURE, TemplatePreview, capture_template_fields,
    decode_native_source, matches_native_source, overlay_options,
)
from birdstamp.export_stage.constants import DEFAULT_PIPELINE_STAGE_ORDER
from birdstamp.constants import DEFAULT_TEMPLATE_NAME
from birdstamp.gui import editor_core, editor_options, editor_template, editor_utils, template_context as _template_context
from birdstamp.gui.edit_modes import EDIT_MODE_CROP_ADJUST, EDIT_MODE_NONE, EDIT_MODE_REFERENCE_REGION
from birdstamp.gui.editor_preview_canvas import EditorPreviewOverlayOptions, EditorPreviewOverlayState
from birdstamp.export_stage import (
    DEFAULT_EXPORT_STAGE_ID,
    DEJITTER_REFERENCE_ENABLED_KEY,
    DEJITTER_REFERENCE_REGIONS_KEY,
    DEJITTER_REFERENCE_SOURCE_KEY,
    DEJITTER_STRATEGY_KEY,
    EXPORT_STAGE_ID_KEY,
    PIPELINE_STAGE_ORDER_KEY,
    STAGE_FOCUS_OVERLAY_ENABLED_KEY,
    STAGE_FOCUS_OVERLAY_ID,
    STAGE_RESIZE_LIMIT_ENABLED_KEY,
    STAGE_RESIZE_LIMIT_ID,
    STAGE_TEMPLATE_CROP_ENABLED_KEY,
    STAGE_TEMPLATE_CROP_ID,
    STAGE_TEMPLATE_OVERLAY_ENABLED_KEY,
    STAGE_TEMPLATE_OVERLAY_ID,
    normalize_export_stage_id,
    normalize_pipeline_stage_order,
)

_pil_to_qpixmap                     = editor_utils.pil_to_qpixmap
_path_key                           = editor_utils.path_key
_safe_color                         = editor_utils.safe_color
_build_metadata_context             = editor_utils.build_metadata_context
_default_placeholder_path           = editor_utils._default_placeholder_path
_extract_focus_box                  = editor_core.extract_focus_box
_extract_focus_box_for_display      = editor_core.extract_focus_box_for_display
_draw_focus_box_overlay            = editor_core.draw_focus_box_overlay
_resolve_focus_box_after_processing = editor_core.resolve_focus_box_after_processing
_resolve_focus_camera_type_from_metadata = editor_core.resolve_focus_camera_type_from_metadata
_transform_source_box_after_crop_padding = editor_core.transform_source_box_after_crop_padding
_normalize_center_mode              = editor_core.normalize_center_mode
_parse_bool_value                   = editor_core.parse_bool_value
_parse_ratio_value                  = editor_core.parse_ratio_value
_is_ratio_free                      = editor_core.is_ratio_free
_is_ratio_no_crop                   = editor_core.is_ratio_no_crop
_parse_padding_value                = editor_core.parse_padding_value
_pad_image                          = editor_core.pad_image
_resize_fit                         = editor_core.resize_fit
_crop_image_by_normalized_box       = editor_core.crop_image_by_normalized_box
_crop_box_has_effect                = editor_core.crop_box_has_effect
_compute_crop_output_size           = editor_core.compute_crop_output_size
_normalized_box_to_pixel_box        = editor_core.normalized_box_to_pixel_box
_normalize_template_payload         = editor_template.normalize_template_payload
_deep_copy_payload                  = editor_template.deep_copy_payload
_default_template_payload           = editor_template.default_template_payload
_load_template_payload              = editor_template.load_template_payload
render_template_overlay             = editor_template.render_template_overlay
_render_template_overlay_in_crop_region = editor_template.render_template_overlay_in_crop_region
_DEFAULT_TEMPLATE_CENTER_MODE       = editor_template.DEFAULT_TEMPLATE_CENTER_MODE
_DEFAULT_TEMPLATE_MAX_LONG_EDGE     = editor_template.DEFAULT_TEMPLATE_MAX_LONG_EDGE
_DEFAULT_CROP_PADDING_PX            = editor_core.DEFAULT_CROP_PADDING_PX
_CENTER_MODE_CUSTOM                 = editor_core.CENTER_MODE_CUSTOM
OUTPUT_FORMAT_OPTIONS               = editor_options.OUTPUT_FORMAT_OPTIONS

_SOURCE_IMAGE_CACHE_MAX = 4
_SOURCE_PATH_KEY_CACHE_LIMIT = 20000
_PREVIEW_IMAGE_CACHE_MAX_BYTES = 128 * 1024 * 1024
_PREVIEW_IMAGE_CACHE_MAX_ITEMS = 32
_PREVIEW_DECODE_MAX_LONG_EDGE = 0  # 0 表示清晰预览保持原生像素。


class _BirdStampRendererMixin:
    """Mixin: preview-cache, render-settings, image processing pipeline, render_preview."""

    def _crop_padding_state_for_render(self) -> dict[str, Any]:
        getter = getattr(self, "_get_crop_padding_state", None)
        if callable(getter):
            try:
                state = getter()
            except Exception:
                state = {}
        else:
            state = {}
        if not isinstance(state, dict):
            state = {}
        return {
            "top": _parse_padding_value(state.get("top", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            "bottom": _parse_padding_value(state.get("bottom", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            "left": _parse_padding_value(state.get("left", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            "right": _parse_padding_value(state.get("right", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            "fill": _safe_color(str(state.get("fill", "#FFFFFF")), "#FFFFFF"),
        }

    def _apply_crop_padding_state_from_settings(self, settings: dict[str, Any]) -> None:
        setter = getattr(self, "_set_crop_padding_state", None)
        if not callable(setter):
            return
        setter(
            top=_parse_padding_value(settings.get("crop_padding_top", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            bottom=_parse_padding_value(settings.get("crop_padding_bottom", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            left=_parse_padding_value(settings.get("crop_padding_left", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            right=_parse_padding_value(settings.get("crop_padding_right", _DEFAULT_CROP_PADDING_PX), _DEFAULT_CROP_PADDING_PX),
            fill=_safe_color(str(settings.get("crop_padding_fill", "#FFFFFF")), "#FFFFFF"),
        )

    def _visible_dejitter_reference_regions(self):
        from birdstamp.gui.editor_metadata_state import cached_path_key
        source = getattr(self, "_dejitter_reference_source", None)
        current = getattr(self, "current_path", None)
        if source and current and cached_path_key(source) == cached_path_key(current):
            return getattr(self, "_dejitter_reference_regions", ())
        relay = getattr(self, "_relay_anchor_for_path", None)
        anchor = relay(current) if callable(relay) and current else None
        if anchor is not None:
            return anchor.regions
        getter = getattr(self, "_tracking_result_for_current", None)
        result = getter() if callable(getter) else None
        return tuple(box for box in result.boxes if box is not None) if result else ()

    def _dejitter_reference_mode_active(self) -> bool:
        getter = getattr(self, "_current_edit_mode_id", None)
        if callable(getter):
            return getter() == EDIT_MODE_REFERENCE_REGION
        return False

    def _build_preview_overlay_options(self, controls=None) -> EditorPreviewOverlayOptions:
        """Build editor preview overlay options from the current toolbar UI state."""
        preview_grid_combo = controls.grid if controls is not None else getattr(self, "preview_grid_combo", None)
        preview_grid_line_width_combo = controls.width if controls is not None else getattr(self, "preview_grid_line_width_combo", None)
        reference_regions = self._visible_dejitter_reference_regions()
        show_reference = self._dejitter_reference_mode_active() or bool(reference_regions)
        return EditorPreviewOverlayOptions(
            show_focus_box=bool((controls.focus if controls is not None else self.show_focus_box_check).isChecked()),
            show_bird_box=bool((controls.bird if controls is not None else self.show_bird_box_check).isChecked()),
            show_crop_effect=bool((controls.crop if controls is not None else self.show_crop_effect_check).isChecked()),
            crop_effect_alpha=int((controls.alpha if controls is not None else self.crop_effect_alpha_slider).value()),
            composition_grid_mode=normalize_preview_composition_grid_mode(
                preview_grid_combo.currentData() if preview_grid_combo is not None else "none"
            ),
            composition_grid_line_width=normalize_preview_composition_grid_line_width(
                preview_grid_line_width_combo.currentData() if preview_grid_line_width_combo is not None else 1
            ),
            show_reference_regions=show_reference,
        )

    def _apply_preview_overlay_options_from_ui(self) -> None:
        """Apply preview overlay options to the preview canvas/composite."""
        if hasattr(self, "ab_preview"):
            self.ab_preview.sync()
        if self._show_dejitter_edit_preview(preserve_view=True) or self._show_sequence_preview_result(preserve_view=True):
            self.preview_label.canvas.set_crop_pixel_context(None)
            return
        self.preview_label.apply_overlay_options(self._build_preview_overlay_options())
        canvas = self.preview_label.canvas
        source_aspect_ratio = None
        image = self.current_source_image
        source_size = self._crop_display_source_size()
        if source_size and image is not None:
            left, top, right, bottom = map_camera_focus_box(
                (0, 0, 1, 1), image.info.get(RAW_FOCUS_CROP_KEY))
            source_aspect_ratio = (source_size[0] * (right - left)) / (source_size[1] * (bottom - top))
        if hasattr(canvas, "set_crop_pixel_context"):
            source_size = getattr(self, "current_source_full_size", None)
            image = self.current_source_image
            selected_ratio = self._selected_ratio()
            ratio = (float(selected_ratio) if isinstance(selected_ratio, (int, float))
                     and not isinstance(selected_ratio, bool) else None)
            if source_size and image is not None and not _is_ratio_no_crop(selected_ratio):
                if selected_ratio is None:
                    ratio = source_aspect_ratio or source_size[0] / source_size[1]
                canvas.set_crop_pixel_context(CropPixelContext(
                    tuple(source_size), image.size, self._current_preview_outer_pad(), ratio,
                    str(self.current_path or ""),
                ))
            else:
                canvas.set_crop_pixel_context(None)
        if hasattr(canvas, "set_crop_ratio_constraint"):
            r = self._selected_ratio()
            ratio_constraint = float(r) if isinstance(r, (int, float)) and not isinstance(r, bool) else None
            source_size = self._crop_display_source_size()
            preview_source = self.current_source_image
            if source_size and preview_source is not None:
                if r is None:
                    ratio_constraint = source_aspect_ratio or source_size[0] / source_size[1]
                if ratio_constraint is not None:
                    # 预览缩小后的两个轴可能有不同的像素取整比例。
                    ratio_constraint *= (preview_source.width / source_size[0]) / (preview_source.height / source_size[1])
            canvas.set_crop_ratio_constraint(
                ratio_constraint,
                _is_ratio_free(r),
            )
        if hasattr(canvas, "set_edit_mode"):
            # 编辑模式由模式按钮决定；裁剪模式的 _crop_edit_mode 标志由 CropAdjustEditMode 管理。
            getter = getattr(self, "_current_edit_mode_id", None)
            mode = getter() if callable(getter) else EDIT_MODE_NONE
            editable = getattr(self, "_reference_regions_editable", lambda: True)()
            if mode == EDIT_MODE_REFERENCE_REGION and not editable:
                mode = EDIT_MODE_NONE
            if mode == EDIT_MODE_CROP_ADJUST and _is_ratio_no_crop(self._selected_ratio()):
                mode = EDIT_MODE_NONE
            canvas.set_edit_mode(mode)
        if hasattr(canvas, "set_reference_region_labels"):
            result = getattr(self, "_tracking_result_for_current", lambda: None)()
            editable = getattr(self, "_reference_regions_editable", lambda: True)()
            labels = tuple(str(i + 1) for i, box in enumerate(result.boxes) if box is not None) if result and not editable else ()
            canvas.set_reference_region_labels(labels)
        updater = getattr(self, "_update_reference_tracking_controls", None)
        if callable(updater):
            updater()
        if hasattr(canvas, "set_reference_regions"):
            canvas.set_reference_regions(
                self._reference_regions_source_to_preview(self._visible_dejitter_reference_regions())
            )

    # ------------------------------------------------------------------
    # 去抖动参考区：预览(含外填充)归一化 <-> 源图归一化 坐标互转
    # ------------------------------------------------------------------

    def _current_preview_outer_pad(self) -> tuple[int, int, int, int]:
        pad = getattr(self, "_preview_outer_pad", None)
        if isinstance(pad, (list, tuple)) and len(pad) == 4:
            try:
                return (int(pad[0]), int(pad[1]), int(pad[2]), int(pad[3]))
            except (TypeError, ValueError):
                return (0, 0, 0, 0)
        return (0, 0, 0, 0)

    def _reference_region_preview_to_source(
        self, box: tuple[float, float, float, float]
    ) -> tuple[float, float, float, float] | None:
        from .preview_source_geometry import preview_to_camera_box
        source = getattr(self, "current_source_image", None)
        if source is None:
            return tuple(float(v) for v in box)  # type: ignore[return-value]
        ab = getattr(self, 'ab_preview', None)
        direct_source = self._dejitter_tab_active() or (ab is not None and ab.enabled.isChecked())
        pt, pb, pl, pr = (0, 0, 0, 0) if direct_source else self._current_preview_outer_pad()
        sw = max(1, int(source.width))
        sh = max(1, int(source.height))
        pw = sw + max(0, pl) + max(0, pr)
        ph = sh + max(0, pt) + max(0, pb)

        def _convert(nx: float, ny: float) -> tuple[float, float]:
            px = nx * pw - max(0, pl)
            py = ny * ph - max(0, pt)
            return (max(0.0, min(1.0, px / sw)), max(0.0, min(1.0, py / sh)))

        l, t = _convert(box[0], box[1])
        r, b = _convert(box[2], box[3])
        # 先去模板补边，再去 RAW/降噪像素中相机预览之外的边距；存储仍是原图坐标。
        return preview_to_camera_box((min(l, r), min(t, b), max(l, r), max(t, b)),
                                     source.info.get(RAW_FOCUS_CROP_KEY))

    def _reference_regions_source_to_preview(self, regions) -> tuple[tuple[float, float, float, float], ...]:
        from .preview_source_geometry import camera_to_preview_box
        source = getattr(self, "current_source_image", None)
        if source is None or not regions:
            return tuple(tuple(float(v) for v in box) for box in (regions or ()) if len(box) == 4)
        ab = getattr(self, 'ab_preview', None)
        direct_source = self._dejitter_tab_active() or (ab is not None and ab.enabled.isChecked())
        pt, pb, pl, pr = (0, 0, 0, 0) if direct_source else self._current_preview_outer_pad()
        sw = max(1, int(source.width))
        sh = max(1, int(source.height))
        pw = sw + max(0, pl) + max(0, pr)
        ph = sh + max(0, pt) + max(0, pb)

        def _convert(nx: float, ny: float) -> tuple[float, float]:
            px = nx * sw + max(0, pl)
            py = ny * sh + max(0, pt)
            return (max(0.0, min(1.0, px / pw)), max(0.0, min(1.0, py / ph)))

        converted: list[tuple[float, float, float, float]] = []
        for box in regions:
            if len(box) != 4:
                continue
            box = camera_to_preview_box(box, source.info.get(RAW_FOCUS_CROP_KEY))
            l, t = _convert(float(box[0]), float(box[1]))
            r, b = _convert(float(box[2]), float(box[3]))
            converted.append((min(l, r), min(t, b), max(l, r), max(t, b)))
        return tuple(converted)

    def _source_signature(self, path: Path) -> str:
        # resolve() 逐级 lstat，播放大列表时每帧调用数千次；路径键可复用，文件变化仍由 stat 反映。
        keys = getattr(self, "_source_path_key_cache", None)
        if keys is None or len(keys) > _SOURCE_PATH_KEY_CACHE_LIMIT:
            keys = self._source_path_key_cache = {}
        key = keys.get(path)
        if key is None:
            from birdstamp.gui.editor_metadata_state import cached_path_key
            key = keys[path] = cached_path_key(path)
        try:
            stat = path.stat()
            return f"{key}:{stat.st_size}:{stat.st_mtime_ns}"
        except Exception:
            return key

    def _store_source_image_cache(self, signature: str, image: Image.Image) -> None:
        cache = getattr(self, "_source_image_cache", None)
        if not isinstance(cache, dict):
            self._source_image_cache = {}
            cache = self._source_image_cache
        existing = cache.get(signature)
        if existing is not None:
            if existing is not image:
                try:
                    image.close()
                except Exception:
                    pass
            return
        if len(cache) >= _SOURCE_IMAGE_CACHE_MAX:
            oldest = next(iter(cache))
            evicted = cache.pop(oldest)
            try:
                evicted.close()
            except Exception:
                pass
        cache[signature] = image

    def _decode_image_for_path(self, path: Path) -> Image.Image:
        """按源图签名缓存解码结果，避免重选同图时重复读盘。"""
        signature = self._source_signature(path)
        cache = getattr(self, "_source_image_cache", None)
        counts = getattr(self, "_perf_decode_counts", None)
        if not isinstance(cache, dict):
            self._source_image_cache = {}
            cache = self._source_image_cache
        if not isinstance(counts, dict):
            self._perf_decode_counts = {}
            counts = self._perf_decode_counts

        cached = cache.get(signature)
        if cached is not None:
            birdstamp_perf.plog(
                "[reuse-image] path=%s signature=%s prior_decodes=%s",
                path,
                signature,
                counts.get(signature, 0),
            )
            return cached.copy()

        with birdstamp_perf.span("decode", path=str(path)):
            image = decode_native_source(path, decode_image)
        self._store_source_image_cache(signature, image)
        counts[signature] = int(counts.get(signature, 0)) + 1
        birdstamp_perf.plog(
            "[decode] path=%s signature=%s decode_count=%s",
            path,
            signature,
            counts[signature],
        )
        return image.copy()

    def _decode_image_for_preview(self, path: Path) -> Image.Image:
        """Decode and downscale for editor preview; export still uses full resolution."""
        signature = self._preview_image_cache_signature(path)
        cache = getattr(self, "_preview_image_cache", None)
        counts = getattr(self, "_perf_decode_counts", None)
        if not isinstance(cache, dict):
            self._preview_image_cache = {}
            cache = self._preview_image_cache
        if not isinstance(counts, dict):
            self._perf_decode_counts = {}
            counts = self._perf_decode_counts

        cached = cache.get(signature)
        if cached is not None:
            birdstamp_perf.plog(
                "[reuse-preview-image] path=%s signature=%s prior_decodes=%s",
                path,
                signature,
                counts.get(signature, 0),
            )
            return cached.copy()

        with birdstamp_perf.span("decode_preview", path=str(path)):
            image = decode_image(path, decoder="auto")
        if image.width * image.height * 4 > _PREVIEW_IMAGE_CACHE_MAX_BYTES:
            return image
        self._store_preview_image_cache(signature, image)
        counts[signature] = int(counts.get(signature, 0)) + 1
        birdstamp_perf.plog(
            "[decode_preview] path=%s signature=%s decode_count=%s",
            path,
            signature,
            counts[signature],
        )
        return image.copy()

    def _preview_image_cache_signature(self, path: Path) -> str:
        mode = self._b_preview_source_mode(path)
        return f"{self._source_signature(path)}:preview{_PREVIEW_DECODE_MAX_LONG_EDGE}:{mode}"

    def _b_preview_source_mode(self, path: Path) -> str:
        ab = getattr(self, 'ab_preview', None)
        if ab is None or self._sequence_result_mode():
            return 'default'
        return ab.b_panel.effective_source_mode(path)

    def _b_show_raw_for_path(self, path: Path) -> bool:
        return self._b_preview_source_mode(path) == 'raw'

    def _preview_source_label(self, default_label: str = '原图', *, image=None) -> str:
        image = self.current_source_image if image is None else image
        info = image.info if image is not None else {}
        label = {'raw': '显示 RAW', 'denoised': '显示降噪'}.get(info.get(PREVIEW_SOURCE_MODE_KEY), default_label)
        message = info.get(PREVIEW_SOURCE_MESSAGE_KEY)
        return f'{label} · {message}' if message else label

    def _snapshot_export_preview(self, path, resolved_key=None):
        """只向作业交接独立的原生像素。快速帧、强制 RAW 和降噪预览不能污染导出。"""
        # 仅对路径相符的候选图查询文件状态，兼容当前照片在列表和视口中使用不同路径别名。
        prefix = (resolved_key or _path_key(path)) + ':'

        def matches(image, size):
            signature = image.info.get(PREVIEW_SIGNATURE) if image is not None else None
            return (isinstance(signature, str) and signature.casefold().startswith(prefix)
                    and matches_native_source(image, path, size))

        current = self.current_source_image
        if not self._preview_is_quick and matches(current, self.current_source_full_size):
            overlay = getattr(self, '_export_overlay', None)
            if overlay is not None and (overlay.image is not self.last_rendered
                                        or overlay.source_signature != current.info[PREVIEW_SIGNATURE]):
                overlay = None
            return current.copy(), overlay
        for signature, cached in self._preview_image_cache.items():
            if matches(cached, self._preview_source_size_cache.get(signature)):
                return cached.copy(), None
        for cached in self._source_image_cache.values():
            if matches(cached, cached.size):
                return cached.copy(), None
        return None, None

    def _preview_decode_max_long_edge(self) -> int:
        return _PREVIEW_DECODE_MAX_LONG_EDGE

    def _cached_preview_image(self, path: Path) -> Image.Image | None:
        # 成片可能在另一个应用刚生成/覆盖。只由 worker 重新验证输出，GUI 不扫描磁盘。
        if self._b_preview_source_mode(path) == 'denoised':
            return None
        cache = getattr(self, "_preview_image_cache", None)
        if not isinstance(cache, dict):
            return None
        signature = self._preview_image_cache_signature(path)
        cached = cache.pop(signature, None)
        if cached is not None:
            cache[signature] = cached  # 预览按最近使用淘汰，来回切换不重复解码。
        return cached.copy() if cached is not None else None

    def _store_preview_image_cache(self, signature: str, image: Image.Image) -> None:
        cache = getattr(self, "_preview_image_cache", None)
        if not isinstance(cache, dict):
            self._preview_image_cache = {}
            cache = self._preview_image_cache
        existing = cache.get(signature)
        if existing is not None:
            if existing is not image:
                try:
                    image.close()
                except Exception:
                    pass
            return
        # Pillow 的 RGB 存储也可能按四字节对齐，预算按 RGBA 保守计量。
        image_bytes = image.width * image.height * 4
        if image_bytes > _PREVIEW_IMAGE_CACHE_MAX_BYTES:
            return  # 原生大图只由当前视口持有，避免 LRU 再复制一份。
        cache_bytes = sum(entry.width * entry.height * 4 for entry in cache.values())
        while cache and (
            len(cache) >= _PREVIEW_IMAGE_CACHE_MAX_ITEMS
            or cache_bytes + image_bytes > _PREVIEW_IMAGE_CACHE_MAX_BYTES
        ):
            oldest = next(iter(cache))
            evicted = cache.pop(oldest)
            cache_bytes -= evicted.width * evicted.height * 4
            getattr(self, "_preview_source_size_cache", {}).pop(oldest, None)
            try:
                evicted.close()
            except Exception:
                pass
        cache[signature] = image

    def _accept_async_preview_image(self, path: Path, image: Image.Image) -> Image.Image:
        if self._b_preview_source_mode(path) == 'denoised':
            return image
        if image.width * image.height * 4 > _PREVIEW_IMAGE_CACHE_MAX_BYTES:
            return image
        signature = self._preview_image_cache_signature(path)
        self._store_preview_image_cache(signature, image)
        counts = getattr(self, "_perf_decode_counts", None)
        if isinstance(counts, dict):
            counts[signature] = int(counts.get(signature, 0)) + 1
        cached = self._cached_preview_image(path)
        if cached is None:
            raise RuntimeError(f"预览缓存写入失败: {path}")
        return cached

    def _read_source_full_size(self, path: Path) -> tuple[int, int]:
        return read_decoded_image_size(path)

    def _crop_display_source_size(self) -> tuple[int, int] | None:
        full_size = getattr(self, "current_source_full_size", None)
        if full_size:
            return (int(full_size[0]), int(full_size[1]))
        if self.current_source_image is not None:
            return (self.current_source_image.width, self.current_source_image.height)
        return None

    def _preview_pixmap_max_pixels(self) -> int | None:
        return None  # 缩放由视口完成；保留完整像素以支持放大检查。

    def _schedule_async_bird_detect(self, path: Path, source_image: Image.Image) -> None:
        if getattr(self, "_bird_detect_shutdown", False) or getattr(self, "_preview_is_quick", False):
            return
        signature = self._source_signature(path)
        if signature in self._bird_box_cache:
            return
        worker = getattr(self, "_bird_detect_worker", None)
        if worker is not None:
            if worker._signature == signature and not worker.isInterruptionRequested():
                return
            worker.requestInterruption()
            pending = getattr(self, "_bird_detect_pending", None)
            if isinstance(pending, tuple) and len(pending) == 2:
                try:
                    pending[1].close()
                except Exception:
                    pass
            self._bird_detect_pending = (signature, source_image.copy())
            return
        self._start_bird_detect_worker(signature, source_image.copy())

    def _start_bird_detect_worker(self, signature: str, source_image: Image.Image) -> None:
        from birdstamp.gui.bird_detect_worker import BirdDetectWorker

        new_worker = BirdDetectWorker(signature, source_image, parent=self)
        # 识别结果属于相机坐标。只有默认原生图、且没有传感器裁边转换时才与导出坐标完全相同。
        self._bird_detect_native_signature = (
            source_image.info.get(PREVIEW_SIGNATURE)
            if source_image.info.get(PREVIEW_SOURCE_MODE_KEY) == 'default'
            and source_image.info.get(RAW_FOCUS_CROP_KEY) is None else None
        )
        new_worker.result_ready.connect(self._on_async_bird_box_ready)
        new_worker.finished.connect(self._on_async_bird_detect_finished)
        new_worker.finished.connect(new_worker.deleteLater)
        self._bird_detect_worker = new_worker
        new_worker.start()

    def _on_async_bird_box_ready(self, signature: str, bird_box: object) -> None:
        if self.sender() is not getattr(self, "_bird_detect_worker", None) or getattr(self, "_bird_detect_shutdown", False):
            return
        self._bird_box_cache[signature] = bird_box  # type: ignore[assignment]
        native = getattr(self, '_bird_detect_native_signature', None)
        if native and bird_box is not None:
            # 框随已验证的像素一同淘汰。未检测到鸟时仍允许导出重试。
            for image in (self.current_source_image, *self._preview_image_cache.values()):
                if image is not None and image.info.get(PREVIEW_SIGNATURE) == native:
                    image.info[PREVIEW_BIRD_BOX] = bird_box
        if self.current_path is None or self._source_signature(self.current_path) != signature:
            return
        settings = self._render_settings_for_path(self.current_path, prefer_current_ui=True)
        crop_uses_bird = (
            not _is_ratio_no_crop(settings.get("ratio"))
            and not editor_core.normalize_extended_unit_box(settings.get("crop_box"))
            and _normalize_center_mode(settings.get("center_mode")) in {
                editor_core.CENTER_MODE_BIRD, editor_core.CENTER_MODE_FOCUS,
            }
        )
        if crop_uses_bird:
            # 自动裁切需要重新排版；仅显示识别框时保留当前缩放/平移和编辑画布。
            self.render_preview()
        else:
            self._refresh_preview_bird_overlay()

    def _on_async_bird_detect_finished(self) -> None:
        if self.sender() is not getattr(self, "_bird_detect_worker", None):
            return
        self._bird_detect_worker = None
        if bool(getattr(self, "_bird_detect_shutdown", False)):
            pending = getattr(self, "_bird_detect_pending", None)
            self._bird_detect_pending = None
            if isinstance(pending, tuple) and len(pending) == 2:
                try:
                    pending[1].close()
                except Exception:
                    pass
            return
        pending = getattr(self, "_bird_detect_pending", None)
        self._bird_detect_pending = None
        if not isinstance(pending, tuple) or len(pending) != 2:
            return
        signature, source_image = pending
        if signature in self._bird_box_cache:
            try:
                source_image.close()
            except Exception:
                pass
            return
        self._start_bird_detect_worker(str(signature), source_image)

    def _cancel_async_bird_detect(self, *, shutdown: bool = False) -> bool:
        if shutdown:
            self._bird_detect_shutdown = True
        pending = getattr(self, "_bird_detect_pending", None)
        self._bird_detect_pending = None
        if isinstance(pending, tuple) and len(pending) == 2:
            try:
                pending[1].close()
            except Exception:
                pass
        worker = getattr(self, "_bird_detect_worker", None)
        if worker is None or not worker.isRunning():
            return False
        worker.requestInterruption()
        return True

    def _refresh_preview_bird_overlay(self) -> None:
        if self.current_path is None or self.current_source_image is None:
            self._refresh_preview_label(preserve_view=True)
            return
        show_bird_box_check = getattr(self, "show_bird_box_check", None)
        if show_bird_box_check is None or not show_bird_box_check.isChecked():
            return
        signature = self._source_signature(self.current_path)
        if signature not in self._bird_box_cache:
            self._schedule_async_bird_detect(self.current_path, self.current_source_image)
        pad_top, pad_bottom, pad_left, pad_right = self._current_preview_outer_pad()
        preview_bird_box = _transform_source_box_after_crop_padding(
            map_camera_focus_box(self._bird_box_cache.get(signature),
                                 self.current_source_image.info.get(RAW_FOCUS_CROP_KEY)),
            crop_box=None,
            source_width=self.current_source_image.width,
            source_height=self.current_source_image.height,
            pt=pad_top,
            pb=pad_bottom,
            pl=pad_left,
            pr=pad_right,
        )
        state = self.preview_overlay_state
        self.preview_overlay_state = EditorPreviewOverlayState(
            focus_box=state.focus_box,
            bird_box=preview_bird_box,
            crop_effect_box=state.crop_effect_box,
            reference_regions=state.reference_regions,
            platform_safe_area_box=state.platform_safe_area_box,
            platform_safe_area=state.platform_safe_area,
        )
        self._refresh_preview_label(preserve_view=True)

    def _drop_source_image_cache_for_keys(self, keys: Iterable[str]) -> None:
        cache = getattr(self, "_source_image_cache", None)
        if not isinstance(cache, dict) or not keys:
            return
        key_set = {str(key) for key in keys if str(key)}
        for signature in list(cache.keys()):
            for key in key_set:
                if signature.startswith(f"{key}:"):
                    image = cache.pop(signature, None)
                    if image is not None:
                        try:
                            image.close()
                        except Exception:
                            pass
                    break

    def _drop_preview_image_cache_for_keys(self, keys: Iterable[str]) -> None:
        cache = getattr(self, "_preview_image_cache", None)
        if not isinstance(cache, dict) or not keys:
            return
        key_set = {str(key) for key in keys if str(key)}
        size_cache = getattr(self, "_preview_source_size_cache", None)
        for signature in list(cache.keys()):
            if not any(signature.startswith(f"{key}:") for key in key_set):
                continue
            image = cache.pop(signature, None)
            if image is not None:
                try:
                    image.close()
                except Exception:
                    pass
            if isinstance(size_cache, dict):
                size_cache.pop(signature, None)

    def _clear_decoded_image_caches(self) -> None:
        seen: set[int] = set()
        for cache_name in ("_source_image_cache", "_preview_image_cache"):
            cache = getattr(self, cache_name, None)
            if not isinstance(cache, dict):
                continue
            for image in cache.values():
                image_id = id(image)
                if image_id in seen:
                    continue
                seen.add(image_id)
                try:
                    image.close()
                except Exception:
                    pass
            cache.clear()
        size_cache = getattr(self, "_preview_source_size_cache", None)
        if isinstance(size_cache, dict):
            size_cache.clear()

    def _preview_cache_file_for_source(self, path: Path, signature: str) -> Path:
        digest = hashlib.sha1(signature.encode("utf-8")).hexdigest()[:12]
        preview_dir = path.parent / ".preview"
        return preview_dir / f"{path.stem}.{digest}.png"

    def _invalidate_original_mode_cache(self) -> None:
        self._original_mode_signature = None
        self._original_mode_pixmap = None

    def _original_mode_cache_key(self) -> str:
        """原尺寸图缓存键：含源图与裁切/填充设置，任一变化即失效。"""
        if self.current_path is None:
            return ""
        base = self._source_signature(self.current_path)
        template_name = self.template_combo.currentText().strip() or DEFAULT_TEMPLATE_NAME
        draw_overlay = f"{self.draw_banner_check.isChecked()}|{self.draw_text_check.isChecked()}|{self.draw_focus_check.isChecked()}"
        r = self._selected_ratio()
        cm = self._selected_center_mode()
        max_edge = self._selected_max_long_edge()
        stage_order = list(normalize_pipeline_stage_order(getattr(self, "_pipeline_stage_order", None)))
        stage_enabled_getter = getattr(self, "_current_pipeline_stage_enabled_map", None)
        stage_enabled = stage_enabled_getter() if callable(stage_enabled_getter) else {}
        padding = self._crop_padding_state_for_render()
        from birdstamp.overlays.safe_area_options import preset_for
        safe_area_preset = preset_for(self._selected_platform_safe_area())
        return (
            f"{base}|{template_name}|{draw_overlay}|{r}|{cm}|"
            f"{max_edge}|{stage_order}|{stage_enabled}|{self._selected_text_scale()}|{self._selected_platform_safe_area()}|{safe_area_preset}|"
            f"{padding['top']}_{padding['bottom']}_{padding['left']}_{padding['right']}|{padding['fill']}"
        )

    def _preview_render_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        """预览使用当前管线设置，但保留完整画布用于裁切框编辑。"""
        return self._clone_render_settings(settings)

    def _is_preview_stage_enabled(self, settings: dict[str, Any], stage_id: str) -> bool:
        if stage_id == STAGE_TEMPLATE_CROP_ID:
            return True
        enabled_keys = {
            STAGE_RESIZE_LIMIT_ID: STAGE_RESIZE_LIMIT_ENABLED_KEY,
            STAGE_TEMPLATE_OVERLAY_ID: STAGE_TEMPLATE_OVERLAY_ENABLED_KEY,
            STAGE_FOCUS_OVERLAY_ID: STAGE_FOCUS_OVERLAY_ENABLED_KEY,
        }
        key = enabled_keys.get(stage_id)
        if key is None:
            return True
        return _parse_bool_value(settings.get(key), True)

    def _resize_fit_size(self, size: tuple[int, int], max_long_edge: int) -> tuple[int, int]:
        return editor_core.resize_fit_size(size, max_long_edge)

    def _preview_pipeline_output_size(
        self,
        *,
        source_size: tuple[int, int],
        crop_box: tuple[float, float, float, float] | None,
        outer_pad: tuple[int, int, int, int],
        settings: dict[str, Any],
    ) -> tuple[int, int] | None:
        crop_size = _compute_crop_output_size(
            int(source_size[0]),
            int(source_size[1]),
            crop_box,
            outer_pad,
        )
        if crop_size is None:
            return None
        if not self._is_preview_stage_enabled(settings, STAGE_RESIZE_LIMIT_ID):
            return crop_size
        return self._resize_fit_size(crop_size, max(0, int(settings.get("max_long_edge") or 0)))

    def _load_original_mode_pixmap(self) -> QPixmap | None:
        if self.current_path is None or self.current_source_image is None:
            return None

        signature = self._original_mode_cache_key()
        if not signature:
            return None
        if (
            self._original_mode_signature == signature
            and self._original_mode_pixmap is not None
            and not self._original_mode_pixmap.isNull()
        ):
            return self._original_mode_pixmap

        settings = self._render_settings_for_path(self.current_path, prefer_current_ui=True)
        original_settings = self._preview_render_settings(settings)
        try:
            # 原尺寸模式显示未裁切预览源，仅保持原始分辨率。
            raw_metadata = dict(self.current_raw_metadata)
            crop_box, outer_pad = self._compute_crop_plan_for_image(
                path=self.current_path,
                image=self.current_source_image,
                raw_metadata=raw_metadata,
                settings=original_settings,
            )
            img = self._build_processed_image(
                self.current_source_image.copy(),
                raw_metadata,
                settings=original_settings,
                source_path=self.current_path,
                apply_ratio_crop=False,
                crop_plan=(crop_box, outer_pad),
            )
            img = self._render_overlay_for_preview_frame(
                preview_base=img,
                raw_metadata=raw_metadata,
                metadata_context=dict(self.current_metadata_context),
                photo_info=self.current_photo_info,
                settings=original_settings,
                crop_box=crop_box,
            )
            img = self._render_focus_box_for_image(
                img,
                raw_metadata=raw_metadata,
                source_image=self.current_source_image,
                settings=original_settings,
                crop_box=crop_box,
                outer_pad=outer_pad,
                apply_ratio_crop=False,
            )
            direct_pixmap = _pil_to_qpixmap(img)
            if not direct_pixmap.isNull():
                self._original_mode_signature = signature
                self._original_mode_pixmap = direct_pixmap
                return direct_pixmap
        except Exception:
            pass

        # 处理失败时退回原图，避免界面无预览。
        try:
            direct_pixmap = _pil_to_qpixmap(self.current_source_image)
            if not direct_pixmap.isNull():
                self._original_mode_signature = signature
                self._original_mode_pixmap = direct_pixmap
                return direct_pixmap
        except Exception:
            pass
        return None

    def _current_focus_box_after_processing(self, *, apply_ratio_crop: bool = True) -> tuple[float, float, float, float] | None:
        if self.current_path is None or self.current_source_image is None:
            return None

        source_width, source_height = self.current_source_image.size
        focus_camera_type = _resolve_focus_camera_type_from_metadata(self.current_raw_metadata)
        focus_box_source = _extract_focus_box_for_display(
            self.current_raw_metadata,
            source_width,
            source_height,
            camera_type=focus_camera_type,
            camera_crop_box=self.current_source_image.info.get(RAW_FOCUS_CROP_KEY),
        )
        if focus_box_source is None:
            return None

        settings = self._render_settings_for_path(self.current_path, prefer_current_ui=True)
        crop_box, outer_pad = self._compute_crop_plan_for_image(
            path=self.current_path,
            image=self.current_source_image,
            raw_metadata=self.current_raw_metadata,
            settings=settings,
        )
        pad_top, pad_bottom, pad_left, pad_right = outer_pad
        focus_box = _transform_source_box_after_crop_padding(
            focus_box_source,
            crop_box=None,
            source_width=source_width,
            source_height=source_height,
            pt=pad_top,
            pb=pad_bottom,
            pl=pad_left,
            pr=pad_right,
        )
        if not apply_ratio_crop or focus_box is None or crop_box is None:
            return focus_box
        return _transform_source_box_after_crop_padding(
            focus_box,
            crop_box=crop_box,
            source_width=source_width + pad_left + pad_right,
            source_height=source_height + pad_top + pad_bottom,
            pt=0,
            pb=0,
            pl=0,
            pr=0,
        )

    def _current_bird_box(self) -> tuple[float, float, float, float] | None:
        if self.current_path is None or self.current_source_image is None:
            return None
        return self._bird_box_for_path(self.current_path, source_image=self.current_source_image)

    def _show_instant_placeholder_preview(self) -> None:
        """冷启动瞬间显示内置占位图，不读盘、不跑元数据。"""
        self.placeholder_path = None
        self.current_path = None
        self.current_photo_info = None
        self.current_source_image = None
        self.current_source_full_size = None
        self.current_raw_metadata = {}
        self.current_metadata_context = {}
        self._preview_crop_size = None
        self.preview_pixmap = _pil_to_qpixmap(self.placeholder)
        self.preview_overlay_state = EditorPreviewOverlayState()
        self._invalidate_original_mode_cache()
        self._refresh_preview_label(reset_view=True)

    def _show_placeholder_preview(self) -> None:
        """激活 images/default.jpg 作为当前图像，走与真实照片完全相同的渲染流程。
        不将其加入照片列表，self.placeholder_path 标记当前处于占位状态。
        若 default.jpg 不存在则回退到裸 PIL 占位图。
        """
        src = _default_placeholder_path()
        if src.exists():
            try:
                image = self._decode_image_for_preview(src)
                self.placeholder_path: "Path | None" = src
                self.current_path = src
                self.current_source_image = image
                self._preview_is_quick = False
                self.current_source_full_size = self._read_source_full_size(src)
                self._invalidate_original_mode_cache()
                self.current_raw_metadata = self._load_raw_metadata(src)
                self.current_photo_info = _template_context.ensure_photo_info(src, raw_metadata=self.current_raw_metadata)
                self.current_metadata_context = self._cached_metadata_context(
                    self.current_photo_info,
                    self.current_raw_metadata,
                )
                # 走正常渲染流程（current_path 已设置，不会再次调用本函数）
                self.render_preview()
                return
            except Exception:
                pass
        # 回退：default.jpg 不可用，显示裸 PIL 占位图
        self.placeholder_path = None
        self.current_path = None
        self.current_photo_info = None
        self.current_source_image = None
        self.current_source_full_size = None
        self.current_raw_metadata = {}
        self.current_metadata_context = {}
        self._preview_crop_size: tuple[int, int] | None = None
        self.preview_pixmap = _pil_to_qpixmap(self.placeholder)
        self.preview_overlay_state = EditorPreviewOverlayState()
        self._invalidate_original_mode_cache()
        self._refresh_preview_label(reset_view=True)

    def _refresh_preview_label(
        self,
        *,
        reset_view: bool = False,
        preserve_view: bool = False,
        force_fit: bool = False,
        sync_transport: bool = True,
    ) -> None:
        if hasattr(self, "ab_preview"):
            self.ab_preview.sync()
        if sync_transport and hasattr(self, "sequence_transport") and not self.sequence_transport.selecting:
            self.sequence_transport.sync()
        if self._show_dejitter_edit_preview(reset_view=reset_view, preserve_view=preserve_view) or self._show_sequence_preview_result(reset_view=reset_view, preserve_view=preserve_view):
            self.preview_label.canvas.set_crop_pixel_context(None)
            return
        display_pixmap: QPixmap | None = self.preview_pixmap
        source_mode = self._preview_source_label()

        state = self.preview_overlay_state if self.preview_pixmap else EditorPreviewOverlayState()
        state.reference_regions = self._reference_regions_source_to_preview(self._visible_dejitter_reference_regions())
        self.preview_label.apply_overlay_state(state)
        # 先应用图像叠加状态，再从持久源坐标恢复参考区，避免空的旧状态清掉选区。
        self._apply_preview_overlay_options_from_ui()
        if self.current_source_image is not None:
            display_size = self._crop_display_source_size()
            if display_size is not None:
                self.preview_label.set_original_size(display_size[0], display_size[1])
            else:
                self.preview_label.set_original_size(None, None)
        else:
            self.preview_label.set_original_size(None, None)
        crop_size = getattr(self, "_preview_crop_size", None)
        if crop_size is not None:
            self.preview_label.set_cropped_size(crop_size[0], crop_size[1])
        else:
            self.preview_label.set_cropped_size(None, None)
        self.preview_label.set_source_mode(source_mode)
        self.preview_label.set_source_pixmap(
            display_pixmap,
            reset_view=reset_view,
            preserve_view=preserve_view,
            preserve_scale=preserve_view,
        )

    def _selected_center_mode(self) -> str:
        getter = getattr(self, "_center_mode_button_value", None)
        if callable(getter):
            try:
                return _normalize_center_mode(getter())
            except Exception:
                pass
        combo = getattr(self, "center_mode_combo", None)
        return _normalize_center_mode(combo.currentData() if combo is not None else _DEFAULT_TEMPLATE_CENTER_MODE)

    def _should_draw_template_overlay(self, settings: dict[str, Any]) -> bool:
        if not self._is_preview_stage_enabled(settings, STAGE_TEMPLATE_OVERLAY_ID):
            return False
        draw_banner = _parse_bool_value(settings.get("draw_banner"), True)
        draw_text = _parse_bool_value(settings.get("draw_text"), True)
        return draw_banner or draw_text or _parse_bool_value(settings.get("draw_images"), True)

    def _defer_template_overlay(self, settings: dict[str, Any]) -> bool:
        """播放/长按期间跳过模板叠加，停播后由 _restore_deferred_template_overlay 补画。"""
        transport = getattr(self, "sequence_transport", None)
        if transport is None or not transport.fast_playback or not self._should_draw_template_overlay(settings):
            return False
        self._template_overlay_deferred = True
        return True

    def _restore_deferred_template_overlay(self) -> None:
        # 停播时的提交选图通常已重新渲染；仅在当前画面仍缺模板叠加时补一次。
        if getattr(self, "_template_overlay_deferred", False) and self.current_source_image is not None:
            self.render_preview()

    def _selected_text_scale(self) -> float:
        slider = getattr(self, "text_scale_slider", None)
        return normalize_text_scale(slider.value() / 100.0 if slider is not None else None)

    def _selected_platform_safe_area(self) -> str:
        combo = getattr(self, 'platform_safe_area_combo', None)
        return normalize_platform(combo.currentData() if combo is not None else None)

    def _build_current_render_settings(self) -> dict[str, Any]:
        template_name = self.template_combo.currentText().strip() or DEFAULT_TEMPLATE_NAME
        template_payload = _normalize_template_payload(self.current_template_payload, fallback_name=template_name)
        center_mode = self._selected_center_mode()
        custom_center = getattr(self, "_custom_center", None)
        padding = self._crop_padding_state_for_render()
        pipeline_stage_order_getter = getattr(self, "_current_pipeline_stage_order", None)
        pipeline_stage_order = (
            pipeline_stage_order_getter()
            if callable(pipeline_stage_order_getter) else normalize_pipeline_stage_order(None)
        )
        export_stage_getter = getattr(self, "_selected_export_stage_id", None)
        export_stage_id = export_stage_getter() if callable(export_stage_getter) else DEFAULT_EXPORT_STAGE_ID
        stage_enabled_getter = getattr(self, "_is_pipeline_stage_enabled", None)

        def _stage_enabled(stage_id: str) -> bool:
            if callable(stage_enabled_getter):
                try:
                    return bool(stage_enabled_getter(stage_id))
                except Exception:
                    return True
            return True

        return {
            "template_name": template_name,
            "template_payload": _deep_copy_payload(template_payload),
            "overlay_override": clone_override(getattr(self, "_overlay_override", None)),
            "draw_banner": bool(self.draw_banner_check.isChecked()),
            "draw_text": bool(self.draw_text_check.isChecked()),
            "draw_images": bool(self.draw_images_check.isChecked()) if hasattr(self,"draw_images_check") else True,
            "text_scale": self._selected_text_scale(),
            "platform_safe_area": self._selected_platform_safe_area(),
            "draw_focus": bool(self.draw_focus_check.isChecked()),
            STAGE_TEMPLATE_CROP_ENABLED_KEY: _stage_enabled(STAGE_TEMPLATE_CROP_ID),
            STAGE_RESIZE_LIMIT_ENABLED_KEY: _stage_enabled(STAGE_RESIZE_LIMIT_ID),
            STAGE_TEMPLATE_OVERLAY_ENABLED_KEY: _stage_enabled(STAGE_TEMPLATE_OVERLAY_ID),
            STAGE_FOCUS_OVERLAY_ENABLED_KEY: _stage_enabled(STAGE_FOCUS_OVERLAY_ID),
            PIPELINE_STAGE_ORDER_KEY: list(normalize_pipeline_stage_order(pipeline_stage_order)),
            EXPORT_STAGE_ID_KEY: normalize_export_stage_id(export_stage_id),
            "ratio": self._selected_ratio(),
            "center_mode": center_mode,
            "max_long_edge": self._selected_max_long_edge(),
            "crop_padding_top": padding["top"],
            "crop_padding_bottom": padding["bottom"],
            "crop_padding_left": padding["left"],
            "crop_padding_right": padding["right"],
            "crop_padding_fill": padding["fill"],
            "crop_box": _template_context.normalize_crop_box(getattr(self, "_crop_box_override", None)),
            "custom_center_x": float(custom_center[0]) if center_mode == _CENTER_MODE_CUSTOM and custom_center else None,
            "custom_center_y": float(custom_center[1]) if center_mode == _CENTER_MODE_CUSTOM and custom_center else None,
            **self._dejitter_reference_settings(),
        }

    def _dejitter_reference_settings(self) -> dict[str, Any]:
        """构建去抖动参考区相关的全局导出设置（源图归一化坐标）。"""
        regions = [
            [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
            for box in (getattr(self, "_dejitter_reference_regions", ()) or ())
            if len(box) == 4
        ]
        check = getattr(self, "dejitter_reference_check", None)
        active = bool(regions) and (check.isChecked() if check is not None else True)
        slider = getattr(self, "dejitter_reference_strength_slider", None)
        source = getattr(self, "_dejitter_reference_source", None)
        return {
            **(self.dejitter_subject_controls.settings() if hasattr(self, "dejitter_subject_controls")
               else SubjectSettings().as_settings()),
            "dejitter_region_recommendation": self.dejitter_recommendation.settings() if hasattr(self,"dejitter_recommendation") else {},
            "dejitter_reference_strength": int(slider.value()) if slider is not None else 100,
            ALIGNMENT_MODE_KEY: (self.dejitter_alignment_combo.currentData() if hasattr(self,'dejitter_alignment_combo') else 'translation'),
            **(self.dejitter_matching_controls.settings() if hasattr(self, 'dejitter_matching_controls')
               else normalize_matching_settings()),
            "dejitter_pad_to_union": bool(getattr(self, "dejitter_pad_to_union_check", None)
                                           and self.dejitter_pad_to_union_check.isChecked()),
            DEJITTER_STRATEGY_KEY: "reference_region" if regions else "none",
            DEJITTER_REFERENCE_ENABLED_KEY: active,
            DEJITTER_REFERENCE_REGIONS_KEY: regions,
            DEJITTER_REFERENCE_SOURCE_KEY: str(source) if (regions and source) else None,
        }

    def _photo_override_settings_from_snapshot(self, settings: dict[str, Any]) -> dict[str, Any]:
        """照片级 override 只保留逐图渲染参数，不包含全局导出开关。"""
        normalized = self._clone_render_settings(settings)
        normalized.pop("draw_banner", None)
        normalized.pop("draw_text", None)
        normalized.pop("draw_images", None)
        normalized.pop("draw_focus", None)
        normalized.pop(STAGE_TEMPLATE_CROP_ENABLED_KEY, None)
        normalized.pop(STAGE_RESIZE_LIMIT_ENABLED_KEY, None)
        normalized.pop(STAGE_TEMPLATE_OVERLAY_ENABLED_KEY, None)
        normalized.pop(STAGE_FOCUS_OVERLAY_ENABLED_KEY, None)
        normalized.pop(PIPELINE_STAGE_ORDER_KEY, None)
        normalized.pop(EXPORT_STAGE_ID_KEY, None)
        normalized.pop("max_long_edge", None)
        normalized.pop("uniform_auto_crop", None)
        normalized.pop("auto_crop_stabilization", None)
        normalized.pop("dejitter_reference_strength", None)
        for key in SUBJECT_KEYS:
            normalized.pop(key, None)
        normalized.pop("dejitter_pad_to_union", None)
        normalized.pop(ALIGNMENT_MODE_KEY,None)
        for key in MATCHING_KEYS:
            normalized.pop(key, None)
        normalized.pop("dejitter_reference_crop_settings", None)
        normalized.pop(DEJITTER_STRATEGY_KEY, None)
        normalized.pop(DEJITTER_REFERENCE_ENABLED_KEY, None)
        normalized.pop(DEJITTER_REFERENCE_REGIONS_KEY, None)
        normalized.pop(DEJITTER_REFERENCE_SOURCE_KEY, None)
        return normalized

    def _clone_render_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        template_name = editor_template.render_template_name(settings, getattr(self, "template_paths", None))
        template_payload_raw = settings.get("template_payload")
        if isinstance(template_payload_raw, dict):
            template_payload = _normalize_template_payload(template_payload_raw, fallback_name=template_name)
        else:
            template_payload = _default_template_payload(name=template_name)

        ratio = _parse_ratio_value(settings.get("ratio"))

        max_long_edge = 0
        try:
            max_long_edge = int(settings.get("max_long_edge", 0))
        except Exception:
            max_long_edge = 0
        max_long_edge = max(0, max_long_edge)

        def _pad_px(key: str) -> int:
            return _parse_padding_value(settings.get(key), 0)

        fill = _safe_color(str(settings.get("crop_padding_fill", "#FFFFFF")), "#FFFFFF")
        custom_center_x = settings.get("custom_center_x")
        custom_center_y = settings.get("custom_center_y")
        return {
            "template_name": template_name,
            "template_payload": _deep_copy_payload(template_payload),
            "overlay_override": clone_override(settings.get("overlay_override")),
            "draw_banner": _parse_bool_value(settings.get("draw_banner"), True),
            "draw_text": _parse_bool_value(settings.get("draw_text"), True),
            "draw_images": _parse_bool_value(settings.get("draw_images"), True),
            "text_scale": normalize_text_scale(settings.get("text_scale")),
            "platform_safe_area": normalize_platform(settings.get("platform_safe_area")),
            "draw_focus": _parse_bool_value(settings.get("draw_focus"), False),
            STAGE_TEMPLATE_CROP_ENABLED_KEY: _parse_bool_value(settings.get(STAGE_TEMPLATE_CROP_ENABLED_KEY), True),
            STAGE_RESIZE_LIMIT_ENABLED_KEY: _parse_bool_value(settings.get(STAGE_RESIZE_LIMIT_ENABLED_KEY), True),
            STAGE_TEMPLATE_OVERLAY_ENABLED_KEY: _parse_bool_value(settings.get(STAGE_TEMPLATE_OVERLAY_ENABLED_KEY), True),
            STAGE_FOCUS_OVERLAY_ENABLED_KEY: _parse_bool_value(settings.get(STAGE_FOCUS_OVERLAY_ENABLED_KEY), True),
            PIPELINE_STAGE_ORDER_KEY: list(normalize_pipeline_stage_order(settings.get(PIPELINE_STAGE_ORDER_KEY))),
            EXPORT_STAGE_ID_KEY: normalize_export_stage_id(settings.get(EXPORT_STAGE_ID_KEY)),
            "ratio": ratio,
            "center_mode": _normalize_center_mode(settings.get("center_mode")),
            "max_long_edge": max_long_edge,
            "crop_padding_top": _pad_px("crop_padding_top"),
            "crop_padding_bottom": _pad_px("crop_padding_bottom"),
            "crop_padding_left": _pad_px("crop_padding_left"),
            "crop_padding_right": _pad_px("crop_padding_right"),
            "crop_padding_fill": fill,
            "crop_box": _template_context.normalize_crop_box(settings.get("crop_box")),
            "custom_center_x": float(custom_center_x) if custom_center_x is not None else None,
            "custom_center_y": float(custom_center_y) if custom_center_y is not None else None,
            **self._clone_dejitter_reference_settings(settings),
        }

    @staticmethod
    def _clone_dejitter_reference_settings(settings: dict[str, Any]) -> dict[str, Any]:
        from birdstamp.export_stage import core

        normalized = core._clone_render_settings(settings)
        return {key: normalized[key] for key in (
            DEJITTER_STRATEGY_KEY, DEJITTER_REFERENCE_ENABLED_KEY,
            DEJITTER_REFERENCE_REGIONS_KEY, DEJITTER_REFERENCE_SOURCE_KEY,
            "dejitter_reference_strength", "dejitter_reference_crop_settings", "dejitter_pad_to_union",
            *MATCHING_KEYS, *SUBJECT_KEYS,
            ALIGNMENT_MODE_KEY,
        )}

    def _normalize_render_settings(self, raw: Any, fallback: dict[str, Any]) -> dict[str, Any]:
        settings = self._clone_render_settings(fallback)
        settings["overlay_override"] = clone_override(raw.get("overlay_override") if isinstance(raw, dict) else None)
        # 旧照片未记录倍率时使用 100%，避免继承上一张照片的倍率。
        settings["text_scale"] = normalize_text_scale(raw.get("text_scale") if isinstance(raw, dict) else None)
        settings["platform_safe_area"] = normalize_platform(raw.get("platform_safe_area") if isinstance(raw, dict) else None)
        if not isinstance(raw, dict):
            return settings

        template_name = editor_template.render_template_name(
            raw, getattr(self, "template_paths", None), fallback=settings["template_name"],
        )
        settings["template_name"] = template_name
        payload_raw = raw.get("template_payload")
        if isinstance(payload_raw, dict):
            settings["template_payload"] = _normalize_template_payload(payload_raw, fallback_name=template_name)

        ratio_raw = raw.get("ratio")
        if ratio_raw is None or ratio_raw == "":
            settings["ratio"] = None
        else:
            parsed = _parse_ratio_value(ratio_raw)
            settings["ratio"] = parsed

        if "crop_box" in raw:
            cb = raw.get("crop_box")
            if cb is not None and isinstance(cb, (list, tuple)) and len(cb) == 4:
                try:
                    settings["crop_box"] = (float(cb[0]), float(cb[1]), float(cb[2]), float(cb[3]))
                except (TypeError, ValueError):
                    settings["crop_box"] = settings.get("crop_box")
            else:
                settings["crop_box"] = None
        if "center_mode" in raw:
            settings["center_mode"] = _normalize_center_mode(raw.get("center_mode"))
        for key in ("custom_center_x", "custom_center_y"):
            if key in raw:
                # 显式保存的空中心属于这张照片，不能继承当前模板或其他照片的坐标。
                value = raw[key]
                try:
                    settings[key] = float(value) if value is not None else None
                except (TypeError, ValueError, OverflowError):
                    pass

        if "max_long_edge" in raw:
            try:
                parsed_max_edge = int(raw.get("max_long_edge"))
            except Exception:
                parsed_max_edge = int(settings["max_long_edge"])
            settings["max_long_edge"] = max(0, parsed_max_edge)

        def _parse_pad(key: str) -> int:
            return _parse_padding_value(raw.get(key, settings[key]), settings[key])

        for key in ("crop_padding_top", "crop_padding_bottom", "crop_padding_left", "crop_padding_right"):
            if key in raw:
                settings[key] = _parse_pad(key)
        if "crop_padding_fill" in raw:
            settings["crop_padding_fill"] = _safe_color(str(raw.get("crop_padding_fill", "#FFFFFF")), "#FFFFFF")
        if any(
            key in raw
            for key in (
                DEJITTER_STRATEGY_KEY,
                DEJITTER_REFERENCE_ENABLED_KEY,
                DEJITTER_REFERENCE_REGIONS_KEY,
                DEJITTER_REFERENCE_SOURCE_KEY,
                "dejitter_reference_strength", "dejitter_pad_to_union",
                *MATCHING_KEYS, *SUBJECT_KEYS,
                ALIGNMENT_MODE_KEY,
            )
        ):
            settings.update(self._clone_dejitter_reference_settings(raw))
        return settings

    def _render_settings_for_path(self, path: Path | None, *, prefer_current_ui: bool) -> dict[str, Any]:
        from birdstamp.gui.editor_metadata_state import cached_path_key
        fallback = self._build_current_render_settings()
        if path is None:
            return fallback
        key = cached_path_key(path)
        if prefer_current_ui and self.current_path is not None and key == cached_path_key(self.current_path):
            return fallback
        settings = self._normalize_render_settings(self.photo_render_overrides.get(key), fallback=fallback)
        getter = getattr(self, "_photo_crop_box_for_path", None)
        if callable(getter):
            try:
                photo_crop_box = getter(path)
            except Exception:
                photo_crop_box = None
            if photo_crop_box is not None:
                settings["crop_box"] = photo_crop_box
        return settings

    def _ratio_combo_index_for_value(self, ratio: Any) -> int:
        return editor_utils.crop_ratio_index(self.ratio_combo, ratio)

    def _ensure_max_edge_option(self, max_edge: int) -> int:
        edge = max(0, int(max_edge))
        idx = self.max_edge_combo.findData(edge)
        if idx >= 0:
            return idx
        label = "不限制" if edge == 0 else str(edge)
        self.max_edge_combo.addItem(label, edge)
        return self.max_edge_combo.findData(edge)

    def _select_instance_template(self, name: str) -> None:
        index = self.template_combo.findText(name)
        if index < 0:
            # 模板文件已移除时仍显示工作区快照的原名，防止下次保存时错误关联其他模板。
            self.template_combo.addItem(name)
            index = self.template_combo.count() - 1
            self.template_combo.model().item(index).setEnabled(False)
        self.template_combo.setCurrentIndex(index)

    def _apply_render_settings_to_ui(self, settings: dict[str, Any]) -> None:
        normalized = self._clone_render_settings(settings)
        template_name = str(normalized["template_name"])
        self._overlay_override = clone_override(normalized.get("overlay_override"))

        widgets_to_block = [
            self.template_combo,
            self.ratio_combo,
        ]
        text_scale_slider = getattr(self, "text_scale_slider", None)
        if text_scale_slider is not None:
            widgets_to_block.append(text_scale_slider)
        safe_area_combo = getattr(self, 'platform_safe_area_combo', None)
        if safe_area_combo is not None:
            widgets_to_block.append(safe_area_combo)
        center_buttons = getattr(self, "center_mode_buttons", {}) or {}
        if isinstance(center_buttons, dict):
            widgets_to_block.extend(center_buttons.values())
        else:
            combo = getattr(self, "center_mode_combo", None)
            if combo is not None:
                widgets_to_block.append(combo)
        for w in widgets_to_block:
            w.blockSignals(True)
        try:
            self._select_instance_template(template_name)

            ratio_idx = editor_utils.crop_ratio_index(self.ratio_combo, normalized["ratio"], add_missing=True)
            self.ratio_combo.setCurrentIndex(ratio_idx)

            center_setter = getattr(self, "_set_center_mode_value", None)
            if callable(center_setter):
                center_setter(normalized["center_mode"], emit_changed=False)
            else:
                combo = getattr(self, "center_mode_combo", None)
                center_idx = combo.findData(normalized["center_mode"]) if combo is not None else -1
                if center_idx >= 0:
                    combo.setCurrentIndex(center_idx)

            if text_scale_slider is not None:
                text_scale_slider.setValue(round(normalized["text_scale"] * 100))
                self.text_scale_value_label.setText(f"{text_scale_slider.value()}%")
            if safe_area_combo is not None:
                safe_area_combo.setCurrentIndex(safe_area_combo.findData(normalized['platform_safe_area']))
            self._apply_crop_padding_state_from_settings(normalized)
        finally:
            for w in reversed(widgets_to_block):
                w.blockSignals(False)

        self.current_template_payload = _normalize_template_payload(
            normalized["template_payload"],
            fallback_name=template_name,
        )
        self._crop_box_override = _template_context.normalize_crop_box(normalized.get("crop_box"))
        if normalized["center_mode"] == _CENTER_MODE_CUSTOM:
            cx = normalized.get("custom_center_x")
            cy = normalized.get("custom_center_y")
            if cx is not None and cy is not None:
                self._custom_center = (float(cx), float(cy))
            else:
                self._custom_center = None
        else:
            self._custom_center = None

    def _restore_dejitter_reference_from_settings(self, settings: dict[str, Any]) -> None:
        """从 render settings 恢复去抖动参考区状态（源图归一化坐标）。"""
        self._dejitter_manual_matches.clear()
        invalidate = getattr(self, "_invalidate_reference_tracking", None)
        if callable(invalidate):
            invalidate()
        if hasattr(self, 'dejitter_subject_controls'):
            self.dejitter_subject_controls.set_settings(settings)
            if hasattr(self,'dejitter_recommendation'):
                self.dejitter_recommendation.set_metadata(settings.get('dejitter_region_recommendation'))
        if hasattr(self, 'dejitter_matching_controls'):
            self.dejitter_matching_controls.set_settings(settings)
        if hasattr(self,'dejitter_alignment_combo'):
            combo = self.dejitter_alignment_combo
            blocked = combo.blockSignals(True)
            combo.setCurrentIndex(combo.findData(normalize_alignment_mode(settings.get(ALIGNMENT_MODE_KEY))))
            combo.blockSignals(blocked)
        if hasattr(self, "dejitter_subject_controls"):
            self._sync_dejitter_method_controls()
        regions = []
        raw_regions = settings.get(DEJITTER_REFERENCE_REGIONS_KEY)
        if isinstance(raw_regions, (list, tuple)):
            for item in raw_regions:
                if isinstance(item, (list, tuple)) and len(item) == 4:
                    try:
                        regions.append((float(item[0]), float(item[1]), float(item[2]), float(item[3])))
                    except (TypeError, ValueError):
                        continue
        enabled = _parse_bool_value(settings.get(DEJITTER_REFERENCE_ENABLED_KEY), False) and bool(regions)
        self._dejitter_reference_regions = tuple(regions)
        source = settings.get(DEJITTER_REFERENCE_SOURCE_KEY)
        self._dejitter_reference_source = str(source) if (regions and source) else None
        for name, value in (("dejitter_reference_check", enabled),
                            ("dejitter_pad_to_union_check", _parse_bool_value(settings.get("dejitter_pad_to_union"), False)),
                            ("dejitter_reference_strength_slider", settings.get("dejitter_reference_strength", 100))):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.blockSignals(True)
                try:
                    if name.endswith("check"):
                        widget.setChecked(bool(value))
                    else:
                        widget.setValue(int(value))
                finally:
                    widget.blockSignals(False)
        update = getattr(self, "_update_dejitter_reference_clear_enabled", None)
        if callable(update):
            update()
        # 参考区被禁用且当前正处于参考区模式时，回退到「选择模式」。
        if not enabled:
            getter = getattr(self, "_current_edit_mode_id", None)
            setter = getattr(self, "_set_edit_mode_button_checked", None)
            if callable(getter) and callable(setter) and getter() == EDIT_MODE_REFERENCE_REGION:
                setter(EDIT_MODE_NONE)

    def _compose_preview_with_crop_aligned_overlay(
        self,
        *,
        preview_base: Image.Image,
        rendered_crop: Image.Image,
        crop_box: tuple[float, float, float, float] | None,
    ) -> Image.Image:
        if not _crop_box_has_effect(crop_box):
            return rendered_crop

        crop_px = _normalized_box_to_pixel_box(crop_box, preview_base.width, preview_base.height)
        if crop_px is None:
            return preview_base
        left, top, right, bottom = crop_px
        target_w = max(1, right - left)
        target_h = max(1, bottom - top)

        patch = rendered_crop.convert("RGB")
        if patch.width != target_w or patch.height != target_h:
            patch = patch.resize((target_w, target_h), Image.Resampling.LANCZOS)

        merged = preview_base.copy()
        merged.paste(patch, (left, top))
        return merged

    def _resolve_base_template_payload(self, settings: dict[str, Any]) -> dict[str, Any]:
        template_name = editor_template.render_template_name(settings, self.template_paths)
        payload_raw = settings.get("template_payload")
        if isinstance(payload_raw, dict):
            payload = _normalize_template_payload(payload_raw, fallback_name=template_name)
        else:
            payload = _default_template_payload(name=template_name)

        # 优先使用模板文件，文件不可用时沿用照片的模板快照。
        template_path = self.template_paths.get(template_name)
        if template_path and template_path.is_file():
            try:
                payload = _load_template_payload(template_path)
            except Exception:
                pass
        return payload

    def _resolve_template_payload_for_render(self, settings: dict[str, Any]) -> dict[str, Any]:
        return effective_payload(self._resolve_base_template_payload(settings), settings.get("overlay_override"))

    def _render_overlay_for_preview_frame(
        self,
        *,
        preview_base: Image.Image,
        raw_metadata: dict[str, Any],
        metadata_context: dict[str, str],
        photo_info: _template_context.PhotoInfo | None,
        settings: dict[str, Any],
        crop_box: tuple[float, float, float, float] | None,
        layout_size: tuple[int, int] | None = None,
    ) -> Image.Image:
        if not self._should_draw_template_overlay(settings):
            return preview_base

        template_payload = self._resolve_template_payload_for_render(settings)
        # 排版基于该阶段的导出尺寸，再映射到当前预览裁切区域。
        if photo_info is not None:
            photo_info = _template_context.preview_photo_info(photo_info)
        # 复用后台解码带回的文件属性；预览字段缺失时也不再打开原图探测。
        source = self.current_source_image
        properties = source.info.get("birdstamp_source_properties", {}) if source is not None else {}
        raw_metadata = dict(raw_metadata)
        for tag, key in (("ImageWidth", "width"), ("ImageHeight", "height"), ("HasAlpha", "has_alpha")):
            if key in properties:
                raw_metadata.setdefault(tag, properties[key])
        with capture_template_fields() as fields:
            rendered = _render_template_overlay_in_crop_region(
                preview_base,
                raw_metadata=raw_metadata,
                metadata_context=metadata_context,
                photo_info=photo_info,
                template_payload=template_payload,
                crop_box=crop_box,
                draw_banner=_parse_bool_value(settings.get("draw_banner"), True),
                draw_text=_parse_bool_value(settings.get("draw_text"), True),
                draw_images=_parse_bool_value(settings.get("draw_images"), True),
                text_scale=normalize_text_scale(settings.get("text_scale")),
                platform_safe_area=normalize_platform(settings.get("platform_safe_area")),
                layout_size=layout_size,
                scene_callback=(lambda _region, scene: self._capture_overlay_scene(
                    preview_base, scene, crop_box, settings, raw_metadata,
                    getattr(self, '_overlay_render_pad', (0,0,0,0))))
                    if getattr(self, '_current_edit_mode_id', lambda: 'none')() == 'overlay' else None,
            )
        signature = source.info.get(PREVIEW_SIGNATURE) if source is not None else None
        if (signature and layout_size is not None and not getattr(self, '_preview_is_quick', False)
                and not settings.get('draw_focus')
                and getattr(self, '_current_edit_mode_id', lambda: 'none')() != 'overlay'
                and normalize_pipeline_stage_order(settings.get(PIPELINE_STAGE_ORDER_KEY)) == DEFAULT_PIPELINE_STAGE_ORDER):
            # 记录实际绘制时的模板与取值，不重读模板，也不包含 Qt 画布的辅助线。
            self._export_overlay = TemplatePreview(
                rendered, signature, template_payload, overlay_options(settings), tuple(fields),
                (crop_box, self._overlay_render_pad), layout_size)
        return rendered

    def _build_processed_image(
        self,
        image: Image.Image,
        raw_metadata: dict[str, Any],
        *,
        settings: dict[str, Any],
        source_path: Path | None,
        apply_ratio_crop: bool = True,
        crop_plan: tuple[tuple[float, float, float, float] | None, tuple[int, int, int, int]] | None = None,
    ) -> Image.Image:
        if crop_plan is None:
            crop_box, outer_pad = self._compute_crop_plan_for_image(
                path=source_path,
                image=image,
                raw_metadata=raw_metadata,
                settings=settings,
            )
        else:
            crop_box, outer_pad = crop_plan
        top, bottom, left, right = outer_pad
        if top or bottom or left or right:
            fill = str(settings.get("crop_padding_fill") or "#FFFFFF").strip() or "#FFFFFF"
            image = _pad_image(image, top=top, bottom=bottom, left=left, right=right, fill=fill)

        if apply_ratio_crop:
            image = _crop_image_by_normalized_box(image, crop_box)

        if self._is_preview_stage_enabled(settings, STAGE_RESIZE_LIMIT_ID):
            max_long_edge = max(0, int(settings.get("max_long_edge") or 0))
            image = _resize_fit(image, max_long_edge)
        return image

    def _render_focus_box_for_image(
        self,
        image: Image.Image,
        *,
        raw_metadata: dict[str, Any],
        source_image: Image.Image,
        settings: dict[str, Any],
        crop_box: tuple[float, float, float, float] | None,
        outer_pad: tuple[int, int, int, int],
        apply_ratio_crop: bool,
    ) -> Image.Image:
        if not self._is_preview_stage_enabled(settings, STAGE_FOCUS_OVERLAY_ID):
            return image
        if not _parse_bool_value(settings.get("draw_focus"), False):
            return image
        focus_box = _resolve_focus_box_after_processing(
            raw_metadata,
            source_width=source_image.width,
            source_height=source_image.height,
            crop_box=crop_box,
            outer_pad=outer_pad,
            apply_ratio_crop=apply_ratio_crop,
            camera_type=_resolve_focus_camera_type_from_metadata(raw_metadata),
            camera_crop_box=source_image.info.get(RAW_FOCUS_CROP_KEY),
        )
        if focus_box is None:
            return image
        return _draw_focus_box_overlay(image, focus_box)

    def _render_preview_pipeline_image(
        self,
        image: Image.Image,
        raw_metadata: dict[str, Any],
        *,
        settings: dict[str, Any],
        source_image: Image.Image,
        crop_box: tuple[float, float, float, float] | None,
        outer_pad: tuple[int, int, int, int],
        crop_output_size: tuple[int, int] | None = None,
    ) -> Image.Image:
        """按当前管线渲染预览，同时保留未裁切画布上的裁切框语义。"""
        padded = False
        layout_size = crop_output_size or _compute_crop_output_size(*source_image.size, crop_box, outer_pad)
        for stage_id in normalize_pipeline_stage_order(settings.get(PIPELINE_STAGE_ORDER_KEY)):
            if stage_id == STAGE_TEMPLATE_CROP_ID:
                if padded:
                    continue
                top, bottom, left, right = outer_pad
                if top or bottom or left or right:
                    fill = str(settings.get("crop_padding_fill") or "#FFFFFF").strip() or "#FFFFFF"
                    image = _pad_image(image, top=top, bottom=bottom, left=left, right=right, fill=fill)
                padded = True
                continue

            if not self._is_preview_stage_enabled(settings, stage_id):
                continue

            if stage_id == STAGE_RESIZE_LIMIT_ID:
                if layout_size is not None:
                    layout_size = self._resize_fit_size(layout_size, max(0, int(settings.get("max_long_edge") or 0)))
                continue

            if stage_id == STAGE_TEMPLATE_OVERLAY_ID:
                if self._defer_template_overlay(settings):
                    continue
                self._overlay_render_pad = outer_pad
                image = self._render_overlay_for_preview_frame(
                    preview_base=image,
                    raw_metadata=raw_metadata,
                    metadata_context=dict(self.current_metadata_context),
                    photo_info=self.current_photo_info,
                    settings=settings,
                    crop_box=crop_box,
                    layout_size=layout_size,
                )
                continue

            if stage_id == STAGE_FOCUS_OVERLAY_ID:
                image = self._render_focus_box_for_image(
                    image,
                    raw_metadata=raw_metadata,
                    source_image=source_image,
                    settings=settings,
                    crop_box=crop_box,
                    outer_pad=outer_pad,
                    apply_ratio_crop=False,
                )

        if not padded:
            top, bottom, left, right = outer_pad
            if top or bottom or left or right:
                fill = str(settings.get("crop_padding_fill") or "#FFFFFF").strip() or "#FFFFFF"
                image = _pad_image(image, top=top, bottom=bottom, left=left, right=right, fill=fill)
        return image

    def _render_for_path(self, path: Path, *, prefer_current_ui: bool) -> Image.Image:
        settings = self._render_settings_for_path(path, prefer_current_ui=prefer_current_ui)
        if self.current_path and path == self.current_path and self.current_source_image is not None:
            source_image = self.current_source_image.copy()
            raw_metadata = dict(self.current_raw_metadata)
        else:
            source_image = self._decode_image_for_path(path)
            raw_metadata = self._load_raw_metadata(path)

        crop_box, outer_pad = self._compute_crop_plan_for_image(
            path=path,
            image=source_image,
            raw_metadata=raw_metadata,
            settings=settings,
        )
        processed = self._build_processed_image(
            source_image,
            raw_metadata,
            settings=settings,
            source_path=path,
            apply_ratio_crop=True,
            crop_plan=(crop_box, outer_pad),
        )
        rendered = processed
        if self._should_draw_template_overlay(settings):
            template_payload = self._resolve_template_payload_for_render(settings)
            if self.current_path and path == self.current_path and self.current_source_image is not None:
                context = dict(self.current_metadata_context)
                photo_info = self.current_photo_info
            else:
                photo_info = _template_context.ensure_photo_info(path, raw_metadata=raw_metadata)
                context = _build_metadata_context(photo_info, raw_metadata)
            rendered = render_template_overlay(
                processed,
                raw_metadata=raw_metadata,
                metadata_context=context,
                photo_info=photo_info,
                template_payload=template_payload,
                draw_banner=_parse_bool_value(settings.get("draw_banner"), True),
                draw_text=_parse_bool_value(settings.get("draw_text"), True),
                draw_images=_parse_bool_value(settings.get("draw_images"), True),
                text_scale=normalize_text_scale(settings.get("text_scale")),
                platform_safe_area=normalize_platform(settings.get("platform_safe_area")),
            )

        return self._render_focus_box_for_image(
            rendered,
            raw_metadata=raw_metadata,
            source_image=source_image,
            settings=settings,
            crop_box=crop_box,
            outer_pad=outer_pad,
            apply_ratio_crop=True,
        )

    def render_preview(self, *_args: Any, sync_transport: bool = True) -> None:
        session = getattr(getattr(getattr(self, "preview_label", None), "canvas", None), "overlay_session", None)
        if session is not None and session.drag:
            return
        if getattr(self, "_crop_drag_active", False):
            # 元数据/鸟体检测的异步完成也不能在拖动中重建坐标系。
            return
        if self.current_path and self.current_source_image is None:
            return  # 当前照片仍在解码，设置变化留待像素到达后一起渲染。
        if not self.current_path:
            # default.jpg 不可用时的降级路径；正常情况由 _show_placeholder_preview 负责激活占位图
            self._set_status("请选择照片后再预览。")
            return

        with birdstamp_perf.span("render_preview", path=str(self.current_path)):
            crop_box: tuple[float, float, float, float] | None = None
            outer_pad: tuple[int, int, int, int] = (0, 0, 0, 0)
            try:
                if self.current_source_image is None:
                    raise RuntimeError("缺少当前原图数据")
                settings = self._render_settings_for_path(self.current_path, prefer_current_ui=True)
                self._template_overlay_deferred = False
                self._export_overlay = None
                if hasattr(self, "_sync_overlay_panel"):
                    self._sync_overlay_panel(settings)
                preview_settings = self._preview_render_settings(settings)
                with birdstamp_perf.span("render_preview.copy_source"):
                    source_image = self.current_source_image.copy()
                raw_metadata = dict(self.current_raw_metadata)
                with birdstamp_perf.span("render_preview.crop_plan"):
                    source_crop_box, source_outer_pad = self._compute_crop_plan_for_image(
                        path=self.current_path,
                        image=self.current_source_image,
                        raw_metadata=raw_metadata,
                        settings=preview_settings,
                        preview_only=True,
                    )
                    source_size = self._crop_display_source_size() or source_image.size
                    crop_box, outer_pad = editor_core.rescale_crop_plan(
                        source_crop_box, source_outer_pad, source_size, source_image.size
                    )
                # 预览保留完整画布用于裁切框编辑，但其它 stage 按管线顺序渲染。
                with birdstamp_perf.span("render_preview.pipeline"):
                    rendered = self._render_preview_pipeline_image(
                        source_image,
                        raw_metadata,
                        settings=preview_settings,
                        source_image=self.current_source_image,
                        crop_box=crop_box,
                        outer_pad=outer_pad,
                        crop_output_size=_compute_crop_output_size(*source_size, source_crop_box, source_outer_pad),
                    )
            except Exception as exc:
                self._preview_crop_size = None
                self.preview_overlay_state = EditorPreviewOverlayState()
                self._show_error("预览失败", str(exc))
                self._set_status(f"预览失败: {exc}")
                return

            self.last_rendered = rendered
            self._preview_outer_pad = outer_pad
            self._preview_crop_size = self._preview_pipeline_output_size(
                source_size=self._crop_display_source_size() or (
                    self.current_source_image.width,
                    self.current_source_image.height,
                ),
                crop_box=source_crop_box,
                outer_pad=source_outer_pad,
                settings=preview_settings,
            )
            pad_top, pad_bottom, pad_left, pad_right = outer_pad
            focus_camera_type = _resolve_focus_camera_type_from_metadata(raw_metadata)
            # 注意：预览图是经过 EXIF Orientation 纠正后的显示坐标，不能直接用当前图像尺寸调用
            # extract_focus_box()。这里必须走 extract_focus_box_for_display()，否则“显示对焦点”会再次错位。
            preview_focus_box = _transform_source_box_after_crop_padding(
                _extract_focus_box_for_display(
                    raw_metadata,
                    self.current_source_image.width,
                    self.current_source_image.height,
                    camera_type=focus_camera_type,
                    camera_crop_box=self.current_source_image.info.get(RAW_FOCUS_CROP_KEY),
                ),
                crop_box=None,
                source_width=self.current_source_image.width,
                source_height=self.current_source_image.height,
                pt=pad_top,
                pb=pad_bottom,
                pl=pad_left,
                pr=pad_right,
            )
            with birdstamp_perf.span("render_preview.bird_box"):
                show_bird_box_check = getattr(self, "show_bird_box_check", None)
                show_bird_box = bool(show_bird_box_check is not None and show_bird_box_check.isChecked())
                preview_bird_box = None
                if show_bird_box:
                    signature = self._source_signature(self.current_path)
                    if signature in self._bird_box_cache:
                        preview_bird_box = _transform_source_box_after_crop_padding(
                            map_camera_focus_box(self._bird_box_cache.get(signature),
                                                 self.current_source_image.info.get(RAW_FOCUS_CROP_KEY)),
                            crop_box=None,
                            source_width=self.current_source_image.width,
                            source_height=self.current_source_image.height,
                            pt=pad_top,
                            pb=pad_bottom,
                            pl=pad_left,
                            pr=pad_right,
                        )
                    else:
                        self._schedule_async_bird_detect(self.current_path, self.current_source_image)
            focus_stage_draws = (
                self._is_preview_stage_enabled(preview_settings, STAGE_FOCUS_OVERLAY_ID)
                and _parse_bool_value(preview_settings.get("draw_focus"), False)
            )
            self.preview_overlay_state = EditorPreviewOverlayState(
                focus_box=None if focus_stage_draws else preview_focus_box,
                bird_box=preview_bird_box,
                crop_effect_box=crop_box,
                platform_safe_area_box=(guide_box(self._preview_crop_size, settings.get('platform_safe_area'), crop_box)
                                        if self._preview_crop_size and self._should_draw_template_overlay(settings) else None),
                platform_safe_area=normalize_platform(settings.get('platform_safe_area')),
            )

            with birdstamp_perf.span("render_preview.pil_to_qpixmap"):
                max_pixels = self._preview_pixmap_max_pixels()
                birdstamp_perf.plog(
                    "pil_to_qpixmap budget=%s rendered=%sx%s",
                    max_pixels,
                    rendered.width,
                    rendered.height,
                )
                self.preview_pixmap = _pil_to_qpixmap(
                    rendered,
                    max_pixels=max_pixels,
                )
            fit_reset = self._pending_preview_fit_reset
            self._pending_preview_fit_reset = False
            with birdstamp_perf.span("render_preview.refresh_label"):
                if sync_transport:
                    self._refresh_preview_label(reset_view=True, force_fit=fit_reset)
                else:
                    self._refresh_preview_label(reset_view=True, force_fit=fit_reset, sync_transport=False)
            output_size = self._preview_crop_size
            output_text = f" | 输出 {output_size[0]}x{output_size[1]}" if output_size is not None else ""
            if pad_top or pad_bottom or pad_left or pad_right:
                self._set_preview_status(
                    f"预览完成: {rendered.width}x{rendered.height}{output_text} | 外填充 上{pad_top}px 下{pad_bottom}px 左{pad_left}px 右{pad_right}px"
                )
            else:
                self._set_preview_status(f"预览完成: {rendered.width}x{rendered.height}{output_text}")
