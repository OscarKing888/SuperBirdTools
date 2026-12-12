"""Editing-to-preview adapter. Each A/B viewport keeps its own mode and request."""
from __future__ import annotations
import numpy as np
try:
    from PyQt6.QtCore import QObject
    from PyQt6.QtGui import QImage
except ImportError:
    from PyQt5.QtCore import QObject
    from PyQt5.QtGui import QImage

from app_common.photo_edit.pipeline import render_recipe
from app_common.video import is_video
from .photo_edit_controller import source_key


def render_for_viewer(snapshot,**kwargs):
    result = render_recipe(snapshot,**kwargs)
    pixels = np.ascontiguousarray(np.rint(result.rgba*255).astype(np.uint8))
    height,width = pixels.shape[:2]
    format = getattr(QImage,"Format",QImage).Format_RGBA8888
    result.display_image = QImage(pixels.data,width,height,pixels.strides[0],format).copy()
    return result


class PhotoEditPreviewBridge(QObject):
    def __init__(self,owner,controller,ab,camera_panel,color_panel):
        super().__init__(owner)
        self.controller,self.ab,self.panels = controller,ab,(camera_panel,color_panel)
        self.sony_section = camera_panel.sony_looks
        self.sony_section.applied.connect(self._show_sony_look)
        self.sony_section.original_requested.connect(self._show_sony_original)
        self._sony_looks = {}
        self._sony_comparison = {}
        self._changing_sony_view = False
        self._view_state = {}
        self._requests = {}
        self._descriptions = {}
        self._previews = (ab.a_panel.preview,ab.b_panel.preview)
        self._suspended = False
        from .sony_look_overlay import LookOverlay
        self.look_overlay = LookOverlay(self)
        for preview in self._previews:
            preview.canvas.viewport_interacted.connect(self.sony_section.gallery.viewport_changed)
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

    def _resume_recipe_history(self):
        preview = self.ab.active_panel()
        if preview in self._sony_looks:
            self.activate_editing(preview.source_identity_path())
        else:
            self.sony_section.cancel_pending_preview()

    def activate_editing(self,source):
        preview = self.ab.active_panel()
        if source_key(source)==source_key(preview.source_identity_path()):
            self.look_overlay.clear(preview)
            if self._sony_comparison.pop(preview, None) or self.sony_section.preview_pending():
                self.sony_section.sync_comparison(False)
            if self._sony_looks.pop(preview, None) is not None:
                preview.refresh_edited_preview()
            self.sony_section.cancel_pending_preview()
            # 用户执行编辑动作后必须看到结果，即使上一次停留在“调整前”。
            preview.set_edit_before(False)
            preview.set_preview_source_mode("edited")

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
        from .sony_look_as_shot import AS_SHOT, AS_SHOT_LABEL
        from .sony_look_worker import NO_LOOK, RAW_BASE_LABEL
        from image_denoise.adaptive_detail import ADAPTIVE_ID
        from image_denoise.detail_preset import PRESET_ID
        preview = self.ab.active_panel()
        if self._suspended or source_key(source) != source_key(preview.source_identity_path()):
            return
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
        self._sony_looks[preview] = (source_key(source), description, image)
        if preview.preview_source_mode() == "edited" and not preview.edit_before():
            preview.refresh_edited_preview()
        else:
            self._set_sony_view(preview, before=False)
        preview.show_cached_edited_preview(source, image, description)

    def sync_target(self,source):
        if source_key(source)!=source_key(self.controller.current_source):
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
        return (source_key(session.state.source),session.state.active,
                session.state.current.recipe.signature(),preview.edit_before())

    def _state_changed(self,source):
        if self._suspended:
            return
        for preview in self._previews:
            if (preview not in self._sony_looks and preview.preview_source_mode()=="edited" and not preview.edit_before()
                    and source_key(preview.source_identity_path())==source_key(source)):
                description = self._description(preview)
                if description!=self._descriptions.get(preview):
                    self._descriptions[preview] = description
                    preview.refresh_edited_preview()

    def _request(self,preview,token,path):
        if self._suspended or is_video(path) or preview.preview_source_mode()!="edited" or preview.edit_before():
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
        consumer.apply_edited_preview(token,path,result.display_image,
            full=True,camera_crop=result.camera_crop)

    def _failed(self,source,consumer,request_id,error):
        request = self._requests.get(consumer)
        if request and request[0]==request_id:
            consumer.set_edit_preview_error(request[1],request[2],error)
