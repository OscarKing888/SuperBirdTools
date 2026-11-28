"""主编辑器叠加层实例的绑定；配置优先级由无窗口模型处理。"""
from copy import deepcopy
from pathlib import Path
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QDialog, QFileDialog, QGridLayout, QLabel, QMessageBox, QPushButton
from birdstamp.overlays.model import document
from .overlay_panel import OverlayPanel
from .overlay_edit import OverlaySession, EDIT_MODE_OVERLAY
from .editor_template import save_template_payload
from .editor_utils import path_key, sanitize_template_name
from .overlay_editor_dock import OverlayEditorDock


class _BirdStampOverlaysMixin:
    def _build_overlay_panel(self,form):
        self.overlay_panel=OverlayPanel(self)
        self.overlay_panel.setEnabled(False)
        self.overlay_panel.changed.connect(self._overlay_document_changed)
        self.overlay_panel.activateRequested.connect(self._activate_overlay_edit)
        self.overlay_summary = QLabel('请选择照片')
        self.overlay_summary.setWordWrap(True)
        form.addRow(self.overlay_summary)
        self.overlay_editor_button = QPushButton('编辑叠加层…')
        self.overlay_editor_button.clicked.connect(self._activate_overlay_edit)
        form.addRow(self.overlay_editor_button)
        row=QGridLayout()
        for index,(label,slot) in enumerate([('恢复模板',self._restore_overlay_template),('应用到选中',lambda:self._apply_overlays(False)),
                           ('应用到全部',lambda:self._apply_overlays(True)),('另存模板',self._save_overlay_template)]):
            button=QPushButton(label); button.clicked.connect(slot); row.addWidget(button,index//2,index%2)
        self.overlay_dock = OverlayEditorDock(self, self.overlay_panel, row)
        self.overlay_panel.selectionChanged.connect(self._update_overlay_summary)

    def _update_overlay_summary(self, *_args):
        following = '跟随模板' if self.overlay_panel.following else '仅当前照片'
        count = len(self.overlay_panel.doc['overlays'])
        self.overlay_summary.setText(f'{following} · {count} 个图层' if self.current_path else '请选择照片')
        selected = self.overlay_panel.selected()
        name = selected.get('name', '') if selected else '未选择图层'
        if not self.overlay_panel.isEnabled():
            name = '正在加载叠加层…' if self.current_path else ''
            self.overlay_summary.setText(name or '请选择照片')
        filename = self.current_path.name if self.current_path else '请选择照片'
        self.overlay_dock.context_label.setText(f'{filename}\n{name}')
        self.overlay_dock.context_label.setToolTip(str(self.current_path or ''))
        self.overlay_editor_button.setEnabled(self.overlay_panel.isEnabled())

    def _overlay_session(self):
        canvas=self.preview_label.canvas
        session=getattr(canvas,'overlay_session',None)
        if session is None:
            session=OverlaySession(canvas,self.overlay_panel,committed=self._overlay_commit_preview)
            canvas.overlay_exit_requested.connect(self._exit_overlay_edit)
        return session

    def _sync_overlay_panel(self,settings=None):
        if not hasattr(self,'overlay_panel'): return
        self.overlay_panel.setEnabled(self.current_path is not None and self.current_source_image is not None)
        settings=settings or self._build_current_render_settings()
        payload=self._resolve_template_payload_for_render(settings)
        context='photo:'+path_key(self.current_path) if self.current_path else 'placeholder'
        self.overlay_panel.set_document(payload,context,following=settings.get('overlay_override') is None)
        self._update_overlay_summary()
        self._overlay_session()

    def _overlay_document_changed(self,doc):
        self._overlay_override=None if self.overlay_panel.following else deepcopy(doc)
        self._update_overlay_summary()
        self._on_output_settings_changed()
        self._overlay_commit_preview()

    def _overlay_commit_preview(self):
        self._preview_debounce_timer.stop()
        self.render_preview()

    def _reveal_overlay_panel(self):
        self._update_overlay_summary()
        self.overlay_dock.reveal()

    def _activate_overlay_edit(self):
        if self.current_path is None or self.current_source_image is None:
            self._set_edit_mode_button_checked('none')
            self._set_status('请选择照片后编辑叠加层，或在模板管理中编辑默认图层。')
            return
        if self._dejitter_tab_active(): self.export_tabs.setCurrentIndex(0)
        self._reveal_overlay_panel()
        if hasattr(self,'sequence_transport'): self.sequence_transport.stop(commit=False)
        self._dejitter_view='edit'
        if hasattr(self,'ab_preview'): self.ab_preview.activate('b')
        self._set_edit_mode_button_checked(EDIT_MODE_OVERLAY)
        # 新增图层后立即可见，显式启用对应的输出类别。
        enabled=self._current_pipeline_stage_enabled_map()
        if not enabled.get('template_overlay', True):
            enabled['template_overlay']=True
            self._set_pipeline_stage_enabled_map(enabled,save=True,mark_dirty=True)
        item=self.overlay_panel.selected()
        if item:
            widget={'badge':self.draw_text_check,'text':self.draw_text_check,'image':self.draw_images_check,'background':self.draw_banner_check}[item['type']]
            widget.setChecked(True)
        self._overlay_session()
        self.render_preview()
        self.preview_label.canvas.setFocus()
        self._schedule_workspace_autosave()
        name=self.current_path.name if self.current_path else '预览'
        self._set_status(f'编辑叠加层 · B · {name} | 拖动移动，角手柄缩放，顶部手柄旋转')

    def _exit_overlay_edit(self):
        self._set_edit_mode_button_checked('none')
        self.render_preview()
        self._schedule_workspace_autosave()

    def _restore_overlay_template(self):
        self.overlay_panel.flush_text()
        settings=self._build_current_render_settings(); settings['overlay_override']=None
        self.overlay_panel.commit(document(self._resolve_template_payload_for_render(settings)),following=True)

    def _apply_overlays(self,all_photos):
        self.overlay_panel.flush_text()
        paths=self._list_photo_paths() if all_photos else self._selected_photo_paths()
        snapshot=deepcopy(self.overlay_panel.doc)
        for path in paths:
            settings=self._render_settings_for_path(path,prefer_current_ui=False)
            settings['overlay_override']=deepcopy(snapshot)
            self.photo_render_overrides[path_key(path)]=self._photo_override_settings_from_snapshot(settings)
            self._mark_photo_export_dirty(path)
        if self.current_path and any(path_key(p)==path_key(self.current_path) for p in paths):
            self._overlay_override=deepcopy(snapshot)
        self._schedule_workspace_autosave(); self.render_preview()
        self._set_status(f'已将叠加层应用到 {len(paths)} 张照片。')

    def _save_overlay_template(self):
        self.overlay_panel.flush_text()
        settings = self._build_current_render_settings()
        payload = self._resolve_template_payload_for_render(settings)
        # 只携带可在另一张照片上复用的参数，保留图层中的元数据字段和内嵌素材。
        for key in ("ratio", "center_mode", "custom_center_x", "custom_center_y", "crop_box",
                    "crop_padding_top", "crop_padding_bottom", "crop_padding_left", "crop_padding_right",
                    "crop_padding_fill", "max_long_edge", "text_scale", "platform_safe_area"):
            payload[key] = settings[key]

        dialog = QFileDialog(self, "另存为模板", str(self.template_dir), "模板 JSON (*.json)")
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setDefaultSuffix("json")
        source_name = sanitize_template_name(settings["template_name"]) or "叠加层"
        dialog.selectFile(f"{source_name}_副本.json")
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            selected = Path(dialog.selectedFiles()[0])
        finally:
            dialog.deleteLater()
        target = selected.with_suffix(".json") if selected.suffix.lower() == ".json" else Path(f"{selected}.json")
        payload["name"] = target.stem
        try:
            # 文件对话框只确认了所选路径的覆盖。补全后缀不能静默替换另一个文件。
            if target != selected and target.exists() and not (selected.exists() and selected.samefile(target)):
                raise FileExistsError(f"模板文件已存在，请在保存窗口中选择 {target.name} 以确认覆盖。")
            save_template_payload(target, payload)
        except Exception as exc:
            QMessageBox.warning(self, "模板保存失败", f"{target}\n\n{exc}")
            return

        if target.parent.resolve() == self.template_dir.resolve():
            self.template_paths[target.stem] = target
            with QSignalBlocker(self.template_combo):
                index = self.template_combo.findText(target.stem)
                if index < 0:
                    self.template_combo.addItem(target.stem)
                else:
                    # 库文件已删除时，下拉框可能还保留着禁用的照片快照项。
                    self.template_combo.model().item(index).setEnabled(True)
        self._set_status(f"已保存模板：{target}")

    def _capture_overlay_scene(self,base,scene,crop,settings,raw_metadata,outer_pad):
        from birdstamp.export_stage import normalize_pipeline_stage_order
        order=normalize_pipeline_stage_order(settings.get('pipeline_stage_order'))
        post=None
        if order.index('focus_overlay')>order.index('template_overlay') and self._is_preview_stage_enabled(settings,'focus_overlay'):
            source=self.current_source_image
            post=lambda image:self._render_focus_box_for_image(image,raw_metadata=raw_metadata,source_image=source,
                settings=settings,crop_box=crop,outer_pad=outer_pad,apply_ratio_crop=False)
        self._overlay_session().capture(base,scene,crop,postprocess=post)
