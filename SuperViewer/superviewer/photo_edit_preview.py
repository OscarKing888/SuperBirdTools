"""Editing-to-preview adapter. Each A/B viewport keeps its own mode and request."""
from __future__ import annotations
from functools import partial
from math import ceil, sqrt
try:
    from PyQt6.QtCore import QObject
except ImportError:
    from PyQt5.QtCore import QObject

from app_common.photo_edit.pipeline import render_recipe, rgb_histogram
from app_common.video import is_video
from .photo_edit_controller import source_key
from .sony_look_as_shot import AS_SHOT, AS_SHOT_LABEL
from .photo_edit_sources import CameraRawInput, CameraRawInputs
from .photo_edit_live import LiveCurvePreview, display_image, prepare_curve_cache


def render_for_viewer(snapshot,**kwargs):
    # 直方图只需分析有界样本，画布也无需额外计算一遍全幅统计。
    proxy = kwargs.get("proxy", True)
    if not proxy and kwargs.get("cache") is not None:
        kwargs["prepare_curve"] = partial(prepare_curve_cache, cache=kwargs["cache"],
                                          developed=kwargs.get("developed"), cancelled=kwargs.get("cancelled"))
    result = render_recipe(snapshot, histogram=proxy, **kwargs)
    if not proxy:
        result.display_image = display_image(result.rgba, kwargs.get("cancelled"))
        # 直接从本帧取样，避免显示完成后又为面板解码、渲染和压缩一张代理图。
        stride = max(1, ceil(sqrt(result.rgba.size / (4 * 65536))))
        result.histogram = rgb_histogram(result.rgba[::stride, ::stride])
    return result


_DEVELOPMENT_LABELS = {
    "raw": "RAW 显影", "denoise": "内置降噪", "heif": "HEIF 成片",
    "external": "外部降噪成片", "acr": "Adobe ACR 降噪",
}


class PhotoEditPreviewBridge(QObject):
    def __init__(self,owner,controller,ab,camera_panel,color_panel):
        super().__init__(owner)
        self.controller,self.ab,self.panels = controller,ab,(camera_panel,color_panel)
        self.sony_section = color_panel.sony_looks
        self.inputs = controller.camera_inputs = CameraRawInputs(self.sony_section, ab)
        self.curves = controller.curve_preview = LiveCurvePreview(controller, ab, self._invalidate)
        self.sony_section.applied.connect(self._show_sony_look)
        self.sony_section.denoised_ready.connect(self._denoised_ready)
        self.sony_section.target_changing.connect(self._target_changing)
        self.sony_section.original_requested.connect(self._show_sony_original)
        self._sony_looks = {}
        self._sony_comparison = {}
        self._development_after_drag = None
        self._changing_sony_view = False
        self._view_state = {}
        self._requests = {}
        self._descriptions = {}
        self._previews = (ab.a_panel.preview,ab.b_panel.preview)
        self._suspended = False
        self._developing = None
        self._editing_while_pending = False
        self._base_labels = {}
        self.sony_section.live_lut_allowed = self._live_lut_allowed
        self.sony_section.preview_pending_changed.connect(self._development_changed)
        self.sony_section.mode.currentIndexChanged.connect(self._update_pending_label)
        from .sony_look_overlay import LookOverlay
        self.look_overlay = LookOverlay(self)
        for preview in self._previews:
            preview.canvas.viewport_interacted.connect(self.sony_section.gallery.viewport_changed)
            preview.canvas.viewport_interacted.connect(partial(self._viewport_changed, preview))
            preview.canvas.viewport_content_changed.connect(self.sony_section.gallery.viewport_changed)
            preview.canvas.individual_centered.connect(self.sony_section.gallery.viewport_changed)
            preview.edit_preview_requested.connect(lambda token,path,preview=preview:self._request(preview,token,path))
            preview.source_changed.connect(lambda preview=preview:self._source_changed(preview))
        controller.state_changed.connect(self._state_changed)
        controller.render_ready.connect(self._ready)
        controller.render_failed.connect(self._failed)
        for panel in self.panels:
            panel.editing_started.connect(self.activate_editing)
            panel.undo_button.clicked.connect(self._resume_recipe_history)
            panel.redo_button.clicked.connect(self._resume_recipe_history)

    def _viewport_changed(self, preview):
        if preview is self.ab.active_panel():
            self.sony_section.lut_live.viewport_changed()

    def _live_lut_allowed(self, size=None):
        """裸显影的局部预览不能覆盖后续调色，也不能错位叠加在不同画幅上。"""
        preview = self.ab.active_panel()
        source = preview.source_identity_path()
        if (self._suspended or self.controller._closing or not self.sony_section.preview_check.isChecked()
                or not source or source_key(source) != source_key(self.sony_section.photo)
                or preview.edit_before() or self.curves.dragging):
            return False
        session = self.controller.session(source)
        current = preview.get_preview_image_size()
        if (size and current and min(*size, *current) > 0
                and abs(size[0] * current[1] / (size[1] * current[0]) - 1) > .012):
            return False
        return bool(session and session.state.current.recipe.is_identity())

    def _selection_label(self):
        mode = self.sony_section.mode.currentData()
        if mode == "raw" and self.sony_section.look.currentData() == AS_SHOT:
            return AS_SHOT_LABEL
        return _DEVELOPMENT_LABELS.get(mode, "")

    def _set_base_label(self, preview, label):
        viewport = self.ab.a_panel if preview is self.ab.a_panel.preview else self.ab.b_panel
        viewport.set_edit_caption(label)

    def _update_pending_label(self):
        if self._developing is self.ab.active_panel():
            self._set_base_label(self._developing, f"{self._selection_label()}处理中")

    def _development_changed(self):
        """显影发起时马上跟随调色来源。等待期间保留当前帧，避免先闪过另一份底图。"""
        if not self.sony_section.preview_pending():
            self._finish_wait()
            return
        preview = self.ab.active_panel()
        path = source_key(self.sony_section.photo)
        if self._suspended or self.controller._closing or not path or path != source_key(preview.source_identity_path()):
            return
        self._developing = preview
        self._editing_while_pending = False
        self._sony_comparison[preview] = path
        self.controller.cancel_render(preview, keep_source=preview.source_identity_path())
        self._requests.pop(preview, None)
        self._descriptions.pop(preview, None)
        self._update_pending_label()
        if preview.preview_source_mode() == "edited" and not preview.edit_before():
            preview.refresh_edited_preview()
        else:
            self._set_sony_view(preview, before=False)

    def _finish_wait(self):
        preview, self._developing = self._developing, None
        if preview is None:
            return
        self._set_base_label(preview, self._base_labels.get(preview, ""))
        # 仅取消／切换视口走这里，成功结果由 _show_sony_look 直接发布。
        if (not self._suspended and not self.controller._closing and preview is self.ab.active_panel()
                and preview.preview_source_mode() == "edited" and not preview.edit_before()):
            preview.refresh_edited_preview()

    def _invalidate(self, preview):
        # 已经开始的同图渲染可以完成解码、预热内存，撤销发布资格即可。
        self.controller.cancel_render(preview, keep_source=preview.source_identity_path())
        for panel in self.panels:
            self.controller.cancel_render(panel)
        self._requests.pop(preview, None)
        self._descriptions.pop(preview, None)

    def _resume_recipe_history(self):
        preview = self.ab.active_panel()
        if preview in self._sony_looks:
            self.activate_editing(preview.source_identity_path())
        else:
            self.sony_section.comparison.clear()

    def _target_changing(self, source):
        self._finish_wait()
        self._development_after_drag = None
        preview = self.ab.active_panel()
        if self.inputs.current(source, preview) is None:
            self.inputs.select(preview, None)
            self._sony_looks.pop(preview, None)
            self._sony_comparison.pop(preview, None)

    def activate_editing(self,source):
        preview = self.ab.active_panel()
        if source_key(source)==source_key(preview.source_identity_path()):
            self.look_overlay.clear(preview)
            developed = self.inputs.current(source, preview)
            # 在同一页继续调色时，上方刚选的降噪、PP 和 LUT 仍应作为这次调色的底图。
            if not developed and not self.sony_section.preview_pending() and self._sony_comparison.pop(preview, None):
                self.sony_section.sync_comparison(False)
            self.sony_section.comparison.clear()
            # 用户在显影尚未完成时主动调色，先用当前底图响应手势。
            # 新底图仍由 _remember_development 在松手后切入，不重启上游降噪。
            resume = preview is self._developing and not self._editing_while_pending
            if resume:
                self._editing_while_pending = True
            if self._sony_looks.pop(preview, None) is not None or resume:
                preview.refresh_edited_preview()
            # 用户执行编辑动作后必须看到结果，即使上一次停留在“调整前”。
            self._set_sony_view(preview, before=False)

    def _denoised_ready(self, source, result):
        preview = self.ab.active_panel()
        if (self._suspended or self.controller._closing
                or source_key(source) != source_key(preview.source_identity_path())):
            return
        # 仅对照原片也能复用已完成的降噪。未预览的品牌 LUT 不叠入调色。
        if not self._remember_development(preview, source, result, result.base_strength, self._selection_label()):
            return
        self._sony_looks.pop(preview, None)
        self._sony_comparison.pop(preview, None)
        self.controller.state_changed.emit(source)

    def _remember_development(self, preview, source, result, strength, label):
        if self.curves.dragging and self.curves.targets(preview):
            # 只记目录和已应用的强度，不持有整幅图。松手后核对当前选择再换底图。
            self._development_after_drag = (preview, source, result.workspace, strength, label)
            return False
        self.curves.cancel(preview)
        size = result.image.width(), result.image.height()
        display = result.image if result.brand_strength == strength else None
        self.inputs.select(preview, CameraRawInput(source_key(source), result.workspace, strength, size, label, display))
        self._base_labels[preview] = self._selection_label()
        self._set_base_label(preview, self._base_labels[preview])
        return True

    def _show_sony_original(self, source):
        preview = self.ab.active_panel()
        if self._suspended or source_key(source) != source_key(preview.source_identity_path()):
            return
        self.look_overlay.clear(preview)
        self._sony_comparison[preview] = source_key(source)
        self._set_sony_view(preview, before=True)

    def _set_sony_view(self, preview, *, before):
        self._changing_sony_view = True
        try:
            preview.set_edit_before(before)
            preview.set_preview_source_mode("edited")
        finally:
            self._changing_sony_view = False

    def _show_sony_look(self, source, label, image, brand_strength=100):
        from .sony_look_worker import NO_LOOK, RAW_BASE_LABEL
        from image_denoise.adaptive_detail import ADAPTIVE_ID
        from image_denoise.detail_preset import PRESET_ID
        preview = self.ab.active_panel()
        if self._suspended or source_key(source) != source_key(preview.source_identity_path()):
            return
        self._developing = None
        self.look_overlay.clear(preview)
        self.controller.cancel_render(preview)
        self._requests.pop(preview, None)
        self._sony_comparison[preview] = source_key(source)
        if label in self.sony_section.brand_labels:
            description = f"{self.sony_section.brand_labels[label]} · {brand_strength}%"
        else:
            description = {AS_SHOT: AS_SHOT_LABEL, NO_LOOK: "内置降噪", PRESET_ID: "内置降噪 · 经典细节增强",
                           ADAPTIVE_ID: "内置降噪 · 自适应细节增强",
                           RAW_BASE_LABEL: RAW_BASE_LABEL}.get(label, f"索尼外观 {label}")
        base_label = self._selection_label()
        if base_label and base_label not in description:
            description = f"{base_label} · {description}"
        result = self.sony_section.current_result()
        if result is not None:
            pp = self.sony_section.pp.value
            if pp and pp.active:
                description = f"PP 模拟 · {pp.label} {pp.strength}% · {description}"
            if not self._remember_development(preview, source, result, brand_strength, description):
                return
        session = self.controller.session(source)
        if session and not session.state.current.recipe.is_identity():
            # 已有调整必须在新母片上重算，不能用裸显影图覆盖调色结果。
            self._sony_looks.pop(preview, None)
            self._set_sony_view(preview, before=False)
            self.controller.state_changed.emit(source)
            return
        self._sony_looks[preview] = (source_key(source), description, image)
        if preview.preview_source_mode() == "edited" and not preview.edit_before():
            preview.refresh_edited_preview()
        else:
            self._set_sony_view(preview, before=False)
        preview.show_cached_edited_preview(source, image, description)
        self.controller.state_changed.emit(source)

    def sync_target(self,source):
        if (source_key(source)!=source_key(self.controller.current_source) or
                self.curves.dragging and not self.curves.targets(self.ab.active_panel())):
            self.controller.finish_gesture()
        name = self.ab.active_viewport().name if self.ab.enabled.isChecked() else ""
        for panel in self.panels:
            panel.set_target_name(name)
        self.sony_section.set_target(source, name)
        # Hidden tabs do not cause XMP reads; edited viewports can load independently.
        self.controller.current_source = source if source and not is_video(source) else ""

    def set_suspended(self,value):
        self._suspended = bool(value)
        self.sony_section.set_suspended(value)
        self.controller.set_suspended(value)
        if value:
            self.look_overlay.clear()
            self._requests.clear()
            self._descriptions.clear()

    def _source_changed(self,preview):
        path = source_key(preview.source_identity_path())
        mode, before = preview.preview_source_mode(), preview.edit_before()
        previous = self._view_state.get(preview)
        self._view_state[preview] = (path, mode, before)
        if previous and previous[0] != path:
            self._base_labels.pop(preview, None)
            self._set_base_label(preview, "")
            if self._developing is preview:
                self._developing = None
        if previous != (path, mode, before):
            if self.curves.dragging and self.curves.targets(preview):
                self.controller.finish_gesture()
            else:
                self.curves.cancel(preview)
        if self._sony_comparison.get(preview) != path:
            if not self.look_overlay.layer.get("partial") or source_key(self.sony_section.photo) != path:
                self.look_overlay.clear(preview)
            self._sony_comparison.pop(preview, None)
        if (not self._changing_sony_view and preview is self.ab.active_panel() and path == source_key(self.sony_section.photo)
                and previous and previous[0] == path and previous[1:] != (mode, before)
                and (preview in self._sony_comparison or self.sony_section.preview_pending())):
            self.sony_section.sync_comparison(mode == "edited" and not before)
            if mode != "edited":
                self.sony_section.cancel_pending_preview()
        look = self._sony_looks.get(preview)
        if look is not None and look[0] != source_key(preview.source_identity_path()):
            del self._sony_looks[preview]
        if not self.inputs.current(path, preview):
            self.inputs.select(preview, None)
        if (preview.preview_source_mode()!="edited" or preview.edit_before()
                or not preview.source_identity_path() or is_video(preview.source_identity_path())):
            if not self.look_overlay.layer.get("partial"):
                self.look_overlay.clear(preview)
            self.controller.cancel_render(preview)
            self._requests.pop(preview,None)
            self._descriptions.pop(preview,None)

    def _description(self,preview):
        session = self.controller.session(preview.source_identity_path())
        if session is None:
            return None
        base = self.inputs.current(session.state.source, preview)
        return (source_key(session.state.source),session.state.fingerprint,session.state.active,base.key if base else None,
                session.state.current.recipe.signature(),preview.edit_before())

    def _state_changed(self,source):
        if self._suspended:
            return
        if self._development_after_drag and not self.curves.dragging:
            preview, path, workspace, strength, label = self._development_after_drag
            self._development_after_drag = None
            result = self.sony_section.current_result()
            if (preview is self.ab.active_panel() and result is not None and result.workspace is workspace
                    and source_key(path) == source_key(preview.source_identity_path())):
                self._remember_development(preview, path, result, strength, label)
                self._sony_looks.pop(preview, None)
                self.controller.state_changed.emit(path)
                if source_key(source) == source_key(path):
                    return  # 新底图已触发两页同步及一次最终渲染。
        session = self.controller.session(source)
        for preview in self._previews:
            if ((preview is self._developing and not self._editing_while_pending)
                    or source_key(preview.source_identity_path()) != source_key(source)):
                continue
            if preview is not self._developing and not self.inputs.current(source, preview):
                label = "降噪成片" if session and session.state.current.mode == "denoised" else ""
                self._base_labels[preview] = label
                self._set_base_label(preview, label)
            if preview.preview_source_mode() == "edited" and not preview.edit_before():
                if preview in self._sony_looks:
                    if not session or session.state.current.recipe.is_identity() and self.inputs.current(source, preview):
                        continue
                    self._sony_looks.pop(preview, None)
                description = self._description(preview)
                if self.curves.targets(preview) and self.curves.dragging:
                    continue
                if description!=self._descriptions.get(preview):
                    self._descriptions[preview] = description
                    # 其他参数的手势仍合并高开销请求，已提交的曲线直接开始精算。
                    preview.refresh_edited_preview(debounce=bool(session and session.history.gesture_active))

    def _request(self,preview,token,path):
        if (self._suspended or (preview is self._developing and not self._editing_while_pending) or is_video(path)
                or preview.preview_source_mode()!="edited" or preview.edit_before()):
            return
        look = self._sony_looks.get(preview)
        if look is not None and look[0] == source_key(path):
            preview.apply_edited_preview(token, path, look[2], full=True, label=look[1])
            return
        # 画布始终接收原尺寸像素；去抖、取消和串行后台渲染由控制器负责。
        request_id = self.controller.request_render(path,preview,full=True)
        self._requests[preview] = (request_id,token,path)
        self._descriptions[preview] = self._description(preview)

    def _ready(self,source,consumer,request_id,result):
        request = self._requests.get(consumer)
        if self._suspended or not request or request[0]!=request_id:
            return
        _,token,path = request
        base = self.inputs.current(source, consumer)
        label = base.label if base else {"embedded-jpeg": "内嵌 JPEG", "raw": "RAW 显影",
                                        "denoised": "降噪成片"}.get(result.input_kind)
        if consumer.apply_edited_preview(token,path,result.display_image,
                full=True,camera_crop=result.camera_crop, label="编辑效果" + (" · " + label if label else "")):
            self.curves.cancel(consumer)
            if consumer is self.ab.active_panel():
                for panel in self.panels:
                    panel.accept_preview_histogram(source, result.histogram)

    def _failed(self,source,consumer,request_id,error):
        request = self._requests.get(consumer)
        if request and request[0]==request_id:
            self.curves.cancel(consumer)
            consumer.set_edit_preview_error(request[1],request[2],error)
