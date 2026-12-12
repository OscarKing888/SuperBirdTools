"""中断修复。建议框只存在于当前双图会话，确认续算后才写入接力链。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import QScrollArea

from birdstamp.export_stage.sequence_relay import check_relay_bridge
from birdstamp.image_dejitter.matching_options import MatchingOptions
from birdstamp.image_dejitter.region_recommendation import recommend_background
from birdstamp.image_dejitter.region_tracking_result import image_file_signature
from birdstamp.image_dejitter.relay_anchors import RelayAnchor, relay_candidate_bridge, relay_segments
from .edit_modes import EDIT_MODE_NONE, EDIT_MODE_REFERENCE_REGION
from .editor_utils import path_key


class RelayRepair(QObject):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.start_pending)
        self.reset()

    def reset(self):
        self.timer.stop()
        self.anchor = None
        self.single = False
        self.editing = False
        self.completed = None
        self.pending = False
        self.find = False
        self.suggestions = ()
        self.matches = None
        self.verified = False
        self.message = ''
        self.snapshot = None

    def checking(self):
        panel = self.editor.dejitter_recommendation
        return self.pending or (self.snapshot is not None and panel.task_kind == 'repair')

    def away(self):
        return (self.anchor is not None and not self.showing_pair()
                and self.editor._find_photo_item_by_path(self.anchor.path) is not None)

    def showing_pair(self):
        e = self.editor
        if self.anchor is None or e.current_path != self.anchor.path or e._sequence_result_mode():
            return False
        ab = e.ab_preview
        return (ab.enabled.isChecked() and ab.path == self.bridge and ab.mode.currentIndex() == 0
                and e._dejitter_tab_active())

    def show_pair(self):
        e = self.editor
        if not self.showing_pair():
            e.ab_preview.compare_analysis_failure(self.anchor.path, self.bridge)
            if e._sequence_result_mode():
                e._set_dejitter_view('edit')
        e.ab_preview.activate('b')
        e._set_edit_mode_button_checked(EDIT_MODE_REFERENCE_REGION if self.editing else EDIT_MODE_NONE)
        e._update_dejitter_controls()
        e._refresh_preview_label(preserve_view=True)

    def reveal(self):
        e = self.editor
        e.dejitter_selection_group.set_expanded(True)
        # 布局在本轮事件后才有新高度。只在进入修复时滚动，拖框时不抢焦点。
        QTimer.singleShot(0, self._scroll_into_view)

    def _scroll_into_view(self):
        label = self.editor.dejitter_repair_status
        parent = label.parentWidget()
        while parent and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent and label.isVisible():
            parent.ensureWidgetVisible(label, 0, 65)

    def begin(self, target, *, find=False, completed=None, failed=False):
        """保留接力方向，预先划分将来覆盖的段。失败时不会改动工作区里的任何框。"""
        e = self.editor
        paths = tuple(map(Path, e._list_photo_paths()))
        keys = [path_key(p) for p in paths]
        key = path_key(Path(target))
        if not e._relay_enabled() or key not in keys:
            return False
        index = keys.index(key)
        reference = path_key(Path(e._dejitter_reference_source))
        base = keys.index(reference) if reference in keys else -1
        bridge = relay_candidate_bridge(index, len(paths), base)
        if bridge is None:
            return False
        anchor = e._relay_anchor_for_path(target)
        if failed and anchor is None:
            return False
        self.reset()
        self.editing = anchor is not None
        self.anchor = anchor or RelayAnchor(index, bridge, paths[index], ())
        self.completed = completed
        self.total = len(paths)
        self.bridge = paths[bridge]
        # 反向接力也从新参考图向远处抽样；遇到下一段即止。
        others = [a for a in e._relay_plan()[2] if a.regions and a.index != index]
        owners = relay_segments(self.total, base, [*others, self.anchor])
        segment = tuple(p for p, owner in zip(paths, owners) if owner is self.anchor)
        self.paths = segment if self.anchor.forward else segment[::-1]
        self.find = find
        self.pending = bool(find or self.anchor.regions)
        self.message = ('正在查找两张图都能看到的背景纹理…' if find else
                        '正在用两张原图检查选区…' if self.pending else
                        '在 B 框选两图都有的树皮、岩石等静止纹理，松手后自动检查。')
        if failed:
            self.message = '接力未衔接。请在 B 调整原框，松手后自动检查。'
        self.show_pair()
        if find or failed or not self.anchor.regions:
            self.reveal()
        if self.pending:
            self.timer.start(0 if find or failed else 220)
        return True

    def _inputs(self):
        e = self.editor
        return (image_file_signature(self.anchor.path), image_file_signature(self.bridge),
                MatchingOptions.from_settings(e.dejitter_matching_controls.settings()),
                e.dejitter_alignment_combo.currentData())

    def start_pending(self):
        e = self.editor
        panel = e.dejitter_recommendation
        if (not self.pending or self.timer.isActive() or e._sequence_shutdown
                or e._sequence_worker is not None or panel.worker is not None):
            return
        self.pending = False
        self.snapshot = self._inputs()
        _, _, options, mode = self.snapshot
        anchor, bridge, paths, find = self.anchor, self.bridge, self.paths, self.find
        count = e.dejitter_auto_region_count.value()
        cache = e._sequence_tracking_cache

        def task(cancelled, progress, preview):
            suggestions = ()
            if find:
                proposal = recommend_background(anchor.path, paths, bridge=bridge, existing=anchor.regions,
                                                target_count=count, options=options, cancelled=cancelled)
                suggestions = proposal.regions
                if not suggestions and not anchor.regions:
                    return (), None, '未找到共同纹理。请手动框选。若两图完全不重叠，建议分段处理。'
            regions = (*anchor.regions, *suggestions)
            if cancelled():
                raise InterruptedError
            progress('正在用两张原图检查选区…')
            # 缩略图通过的建议在原图上仍可能失配。只淘汰建议，人工框按原编号保留。
            while True:
                result, error = check_relay_bridge(anchor.path, bridge, regions, options=options,
                                                   mode=mode, cache=cache, cancelled=cancelled)
                valid = tuple(box for box, match in zip(suggestions, result.boxes[len(anchor.regions):])
                              if match is not None)
                if len(valid) == len(suggestions) or not (valid or anchor.regions):
                    return suggestions, result, error
                suggestions = valid
                regions = (*anchor.regions, *suggestions)

        panel.start(task, kind='repair')

    def finish(self, outcome):
        if self.anchor is None:
            return
        suggestions, result, error = outcome
        if self.snapshot != self._inputs():
            self.message = '照片或设置已变化，请重新查找或调整选区。'
        elif result is None:
            self.message = error
        else:
            self.matches = result
            count = f'匹配 {result.matched_count} / {len(result.boxes)} 个选区'
            if error:
                self.message = f'{count}，未衔接。请在 B 换一处共同纹理。\n{error}'
            else:
                self.suggestions = suggestions
                self.verified = True
                action = '继续时采用虚线框。' if suggestions else '可继续分析。'
                self.message = f'检查通过，{count}。{action}'
        self.editor._refresh_preview_label(preserve_view=True)
        if self.verified and self.completed is not None and self.editor._dejitter_tab_active():
            self.editor._set_status(f'第 {self.anchor.index + 1} 张衔接检查通过，可继续分析。')

    def cancel(self):
        self.timer.stop()
        self.snapshot = None
        self.pending = False
        if self.editor.dejitter_recommendation.task_kind == 'repair':
            self.editor.dejitter_recommendation.cancel()
        self.message = '检查已停止。可重新查找或在 B 上手动框选。'
        self.editor._update_dejitter_controls()

    def dismiss(self):
        # 放弃还没采用的建议，用户可以浏览成功帧并在更早的照片上主动接力。
        e = self.editor
        e.dejitter_recommendation.cancel()
        self.reset()
        e._update_dejitter_controls()
        e._refresh_preview_label(preserve_view=True)

    def fix_one(self):
        e = self.editor
        target = self.anchor.path
        source = e._definition_for_path(target, effective=True)[0]
        e.dejitter_recommendation.cancel()
        self.reset()
        self.single = True
        e.ab_preview.compare_analysis_failure(target, source)
        e._set_edit_mode_button_checked(EDIT_MODE_REFERENCE_REGION)
        e._sequence_message = '只修正这张照片。在 B 拖动未定位的框到正确位置，然后继续分析。'
        e._update_dejitter_controls()
        e._refresh_preview_label(preserve_view=True)

    def accept(self):
        """再次核对原图。用户手绘的选区已经提交，只有自动建议需要在此落地。"""
        if not self.verified:
            return False
        if self.snapshot != self._inputs():
            self.begin(self.anchor.path, find=self.find, completed=self.completed)
            return False
        if self.suggestions:
            self.editor._commit_relay_regions(self.anchor.path, (*self.anchor.regions, *self.suggestions),
                                              verify=False)
        return True

    def description(self):
        a = self.anchor
        progress = f'已完成 {self.completed} / {self.total} 张 · ' if self.completed is not None else ''
        return (f'{progress}第 {a.index + 1} 张待修复\n'
                f'A 第 {a.bridge + 1} 张 · 衔接图　B 第 {a.index + 1} 张 · 待修复\n{self.message}')

    def drafts(self):
        return tuple((box, f'建议 {i}', False)
                     for i, box in enumerate(self.suggestions, len(self.anchor.regions) + 1))
