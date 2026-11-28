from __future__ import annotations

import os
import time
from copy import deepcopy
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from app_common.log import get_logger
from birdstamp import perf as birdstamp_perf
from birdstamp.config import get_config_path
from birdstamp.photo_numbering import normalize_start_number
from . import editor_options
from birdstamp.constants import SUPPORTED_EXTENSIONS
from birdstamp.gui.edit_modes import (
    EDIT_MODE_CROP_ADJUST,
    EDIT_MODE_NONE,
    EDIT_MODE_REFERENCE_REGION,
)
from birdstamp.gui.editor_photo_list import PHOTO_COL_ROW, PHOTO_COL_SEQ, PHOTO_LIST_PATH_ROLE, PHOTO_LIST_SEQUENCE_ROLE
from birdstamp.export_stage import (
    PIPELINE_STAGE_ENABLED_KEY,
    PIPELINE_STAGE_ORDER_KEY,
    STAGE_FOCUS_OVERLAY_ENABLED_KEY,
    STAGE_RESIZE_LIMIT_ENABLED_KEY,
    STAGE_TEMPLATE_CROP_ENABLED_KEY,
    STAGE_TEMPLATE_OVERLAY_ENABLED_KEY,
)
from birdstamp.workspace import (
    WORKSPACE_FILE_EXTENSION,
    WorkspaceFormatError,
    read_workspace_json,
    resolve_workspace_path,
    serialize_workspace_path,
    write_workspace_json,
)

_WORKSPACE_AUTOSAVE_FILE_NAME = f"editor_autosave{WORKSPACE_FILE_EXTENSION}"
_WORKSPACE_AUTOSAVE_INTERVAL_MS = 1200
_WORKSPACE_RESTORE_PHOTO_BATCH_MIN = 12
_WORKSPACE_RESTORE_PHOTO_BATCH_MAX = 48
_WORKSPACE_RESTORE_PHOTO_BATCH_BUDGET_S = 0.010
_workspace_log = get_logger("birdstamp.workspace")
_LAST_WORKSPACE_PATH_KEY = "last_workspace_path"
_RECENT_WORKSPACE_PATHS_KEY = "recent_workspace_paths"
_RECENT_WORKSPACE_LIMIT = 10
# 兼容旧版自动保存中的已命名工作区路径；新版只自动保存未命名工作区。
_AUTOSAVE_CURRENT_WORKSPACE_KEY = "current_workspace_path"
_PIPELINE_STAGE_ENABLED_VALUE_KEYS = (
    STAGE_TEMPLATE_CROP_ENABLED_KEY,
    STAGE_RESIZE_LIMIT_ENABLED_KEY,
    STAGE_TEMPLATE_OVERLAY_ENABLED_KEY,
    STAGE_FOCUS_OVERLAY_ENABLED_KEY,
)


def _block_widget_signals(*widgets: object) -> list[tuple[object, bool]]:
    previous_states: list[tuple[object, bool]] = []
    for widget in widgets:
        if widget is None or not hasattr(widget, "blockSignals"):
            continue
        try:
            previous_states.append((widget, bool(widget.blockSignals(True))))
        except Exception:
            continue
    return previous_states


def _restore_widget_signals(previous_states: Iterable[tuple[object, bool]]) -> None:
    for widget, old_state in reversed(list(previous_states)):
        try:
            widget.blockSignals(old_state)
        except Exception:
            continue


def _recent_workspace_paths(raw: object, *, newest: Path | None = None) -> list[Path]:
    candidates = [newest] if newest is not None else []
    if isinstance(raw, list):
        candidates.extend(raw)
    paths: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, (str, Path)) or not str(candidate).strip():
            continue
        try:
            path = Path(candidate).expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        key = os.path.normcase(str(path))
        if key not in seen:
            paths.append(path)
            seen.add(key)
        if len(paths) >= _RECENT_WORKSPACE_LIMIT:
            break
    return paths


class _BirdStampWorkspaceMixin:
    @property
    def _workspace_path(self) -> Path | None:
        return self.__dict__.get("_workspace_path_value")

    @_workspace_path.setter
    def _workspace_path(self, value: Path | None) -> None:
        # 所有保存/打开/新建/去抖动切换都经由此赋值，统一刷新标题栏中的工作区路径。
        # 新路径对应的文件刚写入或刚读取，与界面一致，因此清除待写回标记。
        self.__dict__["_workspace_path_value"] = value
        self._workspace_dirty = False
        timer = getattr(self, "_workspace_autosave_timer", None)
        if isinstance(value, Path) and timer is not None:
            timer.stop()
        refresh = getattr(self, "_refresh_window_title", None)
        if callable(refresh):
            refresh()

    def _open_dejitter_export_workspace(self, folder, paths):
        """先持久保存两个完整工作区，再复用增量恢复流程切换照片列表。"""
        from .dejitter_export_workspace import unused_workspace_path, exported_workspace_payload
        folder, paths = Path(folder), tuple(paths)
        if self._workspace_restore_in_progress() or self._workspace_autosave_shutdown:
            return
        if self._video_export_worker is not None and self._video_export_worker.isRunning():
            self._show_error('暂未切换工作区', f'请先结束视频导出。去抖动图片已保存在：{folder}')
            return
        original = self._workspace_path
        try:
            if not isinstance(original, Path):
                original = unused_workspace_path(folder, '去抖动前工作区')
            if not paths or any(not path.is_file() for path in paths):
                raise ValueError('本次导出的图片清单为空或文件已被移走。')
            original_payload = self._collect_workspace_payload(original)
            write_workspace_json(original, original_payload)
            self._workspace_path = original
            self._save_workspace_last_path(original)
            target = unused_workspace_path(folder, '去抖动成片')
            # 重新采集以 target 为基准的相对路径，避免模板/导出目录引用错位。
            payload = exported_workspace_payload(self._collect_workspace_payload(target), paths, target,
                                                 sequence_column=PHOTO_COL_SEQ)
            write_workspace_json(target, payload)
        except Exception as exc:
            _workspace_log.warning('dejitter export workspace save failed folder=%s original=%s: %s',
                                   folder, original, exc)
            self._show_error('图片已导出，工作区未切换',
                             f'{exc}\n当前照片列表已保留。\n导出目录：{folder}\n原工作区路径：{original}')
            return
        # 此时导出线程已经真正退出；旧异步读图/识别由恢复流程取消并拒绝迟到结果。
        self.export_tabs.setCurrentIndex(0)
        self.ab_preview.mode.setCurrentIndex(0)
        self._restore_workspace_payload(payload, target,
                                        status_label=f'成片工作区已建立（原工作区：{original}）')

    def _init_workspace_autosave(self) -> None:
        self._workspace_autosave_suspend_depth = 0
        self._workspace_autosave_shutdown = False
        self._workspace_autosave_timer = QTimer(self)
        self._workspace_autosave_timer.setSingleShot(True)
        self._workspace_autosave_timer.setInterval(_WORKSPACE_AUTOSAVE_INTERVAL_MS)
        self._workspace_autosave_timer.timeout.connect(self._autosave_workspace_now)

    def _workspace_autosave_path(self) -> Path:
        return get_config_path().parent / _WORKSPACE_AUTOSAVE_FILE_NAME

    def _workspace_autosave_enabled(self) -> bool:
        return self._workspace_path is None and self._workspace_state_changes_enabled()

    def _workspace_state_changes_enabled(self) -> bool:
        return (
            not getattr(self, "_workspace_autosave_shutdown", False)
            and int(getattr(self, "_workspace_autosave_suspend_depth", 0) or 0) <= 0
            and not self._workspace_restore_in_progress()
        )

    def _workspace_restore_in_progress(self) -> bool:
        return (
            getattr(self, "_workspace_restore_context", None) is not None
            or bool(getattr(self, "_workspace_restore_pending_entries", ()))
        )

    def _shutdown_workspace_autosave(self) -> None:
        """Keep the last complete session if the window closes during restore."""
        timer = getattr(self, "_workspace_autosave_timer", None)
        if timer is not None:
            timer.stop()
        self._autosave_workspace_now()
        self._workspace_autosave_shutdown = True
        self._cancel_workspace_restore_in_progress()

    @contextmanager
    def _workspace_autosave_suspended(self):
        self._workspace_autosave_suspend_depth = int(getattr(self, "_workspace_autosave_suspend_depth", 0) or 0) + 1
        timer = getattr(self, "_workspace_autosave_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
        try:
            yield
        finally:
            depth = int(getattr(self, "_workspace_autosave_suspend_depth", 0) or 0) - 1
            self._workspace_autosave_suspend_depth = max(0, depth)

    def _schedule_workspace_autosave(self) -> None:
        """记录未保存改动；只有未命名工作区启动自动保存。"""
        if not self._workspace_state_changes_enabled():
            return
        self._workspace_dirty = True
        self._refresh_window_title()
        self._schedule_session_autosave()

    def _schedule_session_autosave(self) -> None:
        """合并未命名工作区的自动保存请求。"""
        if not self._workspace_autosave_enabled():
            return
        timer = getattr(self, "_workspace_autosave_timer", None)
        if timer is None:
            return
        try:
            timer.start()
        except Exception:
            pass

    def _autosave_workspace_now(self) -> None:
        if not self._workspace_autosave_enabled():
            return
        try:
            workspace_path = self._workspace_autosave_path()
            payload = self._collect_workspace_payload(workspace_path)
            write_workspace_json(workspace_path, payload)
        except Exception as exc:
            _workspace_log.warning("workspace autosave failed: %s", exc)

    def _remove_session_autosave(self) -> None:
        """已保存或明确放弃旧会话后，避免下次启动恢复过时的草稿。"""
        try:
            self._workspace_autosave_path().unlink(missing_ok=True)
        except OSError as exc:
            _workspace_log.warning("workspace autosave cleanup failed: %s", exc)

    def _flush_pending_workspace_autosave(self) -> None:
        timer = getattr(self, "_workspace_autosave_timer", None)
        if timer is None or not timer.isActive():
            return
        timer.stop()
        self._autosave_workspace_now()

    def _recovered_workspace_path(self, payload: dict[str, Any]) -> Path | None:
        raw = payload.get(_AUTOSAVE_CURRENT_WORKSPACE_KEY) if isinstance(payload, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            return None
        path = Path(raw)
        return path if path.is_file() else None

    def _restore_autosave_workspace_on_startup(self) -> bool:
        workspace_path = self._workspace_autosave_path()
        if not workspace_path.is_file():
            return False
        try:
            payload = read_workspace_json(workspace_path)
        except WorkspaceFormatError as exc:
            _workspace_log.warning("workspace autosave restore skipped: %s", exc)
            return False
        # 空白新工作区和只有拼图/参数的草稿也有效，不能回退到上次已命名工作区。
        try:
            self._restore_workspace_payload(
                payload,
                workspace_path,
                status_label="已恢复自动保存工作区",
                mark_as_current_workspace=False,
                autosave_after_restore=False,
                recovered_workspace_path=self._recovered_workspace_path(payload),
            )
        except Exception as exc:
            _workspace_log.warning("workspace autosave restore failed: %s", exc)
            return False
        return True

    def _restore_startup_workspace(self) -> bool:
        if self._restore_autosave_workspace_on_startup():
            return True
        return self._restore_last_workspace_on_startup()

    def _load_workspace_last_dir(self) -> Path | None:
        return self._load_remembered_output_dir("last_workspace_dir")

    def _save_workspace_last_dir(self, directory: Path) -> None:
        self._save_remembered_output_dir("last_workspace_dir", directory)

    def _load_workspace_last_path(self) -> Path | None:
        raw = str(self._load_editor_export_state_value(_LAST_WORKSPACE_PATH_KEY, "") or "").strip()
        if not raw:
            return self._discover_workspace_path_from_last_dir()
        try:
            path = Path(raw).expanduser().resolve(strict=False)
        except Exception:
            return self._discover_workspace_path_from_last_dir()
        return path if path.is_file() else self._discover_workspace_path_from_last_dir()

    def _discover_workspace_path_from_last_dir(self) -> Path | None:
        last_dir = self._load_workspace_last_dir()
        if not isinstance(last_dir, Path) or not last_dir.is_dir():
            return None
        try:
            candidates = [
                path for path in last_dir.glob(f"*{WORKSPACE_FILE_EXTENSION}")
                if path.is_file()
            ]
        except Exception:
            return None
        if not candidates:
            return None

        def _mtime(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except Exception:
                return 0.0

        return max(candidates, key=_mtime)

    def _save_workspace_last_path(self, workspace_path: Path) -> None:
        recent = self._load_recent_workspace_paths()
        try:
            target = workspace_path.expanduser().resolve(strict=False)
        except Exception:
            target = Path(workspace_path)
        # 最近文件与文件对话框目录是应用偏好，不是工作区内容修改。
        with self._workspace_autosave_suspended():
            self._save_editor_export_state_value(_LAST_WORKSPACE_PATH_KEY, str(target))
            self._save_workspace_last_dir(target.parent)
            recent = _recent_workspace_paths(recent, newest=target)
            self._save_editor_export_state_value(_RECENT_WORKSPACE_PATHS_KEY, [str(path) for path in recent])
        self._refresh_recent_workspace_menu()

    def _load_recent_workspace_paths(self) -> list[Path]:
        raw = self._load_editor_export_state_value(_RECENT_WORKSPACE_PATHS_KEY, None)
        if raw is None:
            last_path = self._load_workspace_last_path()
            return [last_path] if last_path is not None else []
        return _recent_workspace_paths(raw)

    def _refresh_recent_workspace_menu(self) -> None:
        menu = getattr(self, "recent_workspaces_menu", None)
        if menu is None:
            return
        menu.clear()
        for path in self._load_recent_workspace_paths():
            if not path.is_file():
                continue
            action = menu.addAction(f"{path.name} — {path.parent}")
            action.setToolTip(str(path))
            action.triggered.connect(lambda _checked=False, selected=path: self._open_workspace_path(selected))
        menu.setEnabled(bool(menu.actions()))

    def _restore_last_workspace_on_startup(self) -> bool:
        workspace_path = self._load_workspace_last_path()
        if workspace_path is None:
            return False
        try:
            payload = read_workspace_json(workspace_path)
        except WorkspaceFormatError as exc:
            _workspace_log.warning("last workspace restore skipped: %s", exc)
            return False
        try:
            self._restore_workspace_payload(
                payload,
                workspace_path,
                status_label="已恢复上次工作区",
                mark_as_current_workspace=True,
                autosave_after_restore=False,
            )
        except Exception as exc:
            _workspace_log.warning("last workspace restore failed: %s", exc)
            return False
        return True

    def _workspace_dialog_filter(self) -> str:
        return (
            "BirdStamp Workspace (*.birdstamp-workspace.json *.json);;"
            "JSON (*.json);;All Files (*.*)"
        )

    def _normalize_workspace_target_path(self, incoming_path: Path | str) -> Path:
        try:
            target = Path(str(incoming_path)).expanduser().resolve(strict=False)
        except Exception:
            target = Path(str(incoming_path))
        if target.suffix.lower() != ".json":
            target = Path(f"{target}{WORKSPACE_FILE_EXTENSION}")
        return target

    def _suggest_workspace_path(self) -> Path:
        current_workspace = getattr(self, "_workspace_path", None)
        if isinstance(current_workspace, Path):
            return current_workspace

        last_dir = self._load_workspace_last_dir()
        if isinstance(last_dir, Path) and last_dir.is_dir():
            base_dir = last_dir
        else:
            base_dir = None

        candidate_path = self.current_path
        if candidate_path is None or self._is_placeholder_active():
            paths = self._list_photo_paths()
            candidate_path = paths[0] if paths else None

        if candidate_path is not None:
            base_dir = candidate_path.parent
            stem = candidate_path.stem or "workspace"
            return base_dir / f"{stem}{WORKSPACE_FILE_EXTENSION}"

        if base_dir is None:
            base_dir = Path.cwd()
        return base_dir / f"superbirdstamp{WORKSPACE_FILE_EXTENSION}"

    def _has_workspace_session_content(self) -> bool:
        return bool(self.photo_list.topLevelItemCount() or self._report_db_entries)

    def _confirm_replace_workspace_session(self, *, creating: bool = False) -> bool:
        title = "新建工作区" if creating else "加载工作区"
        if isinstance(self._workspace_path, Path):
            return self._confirm_save_workspace_changes(title)
        if not self._has_workspace_session_content():
            return True
        message = (
            "新建工作区会清空当前照片、report.db 和编辑设置，是否继续？"
            if creating else
            "加载工作区会清空当前照片列表、report.db 列表和当前编辑设置，是否继续？"
        )
        answer = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _flush_workspace_text_edits(self) -> None:
        self.overlay_panel.flush_text()
        self.collage.panel.flush_text()

    def _confirm_save_workspace_changes(self, action: str) -> bool:
        if self._workspace_restore_in_progress():
            return True
        self._flush_workspace_text_edits()
        if self._workspace_path is None or not getattr(self, "_workspace_dirty", False):
            return True
        answer = QMessageBox.question(
            self, action,
            f"工作区有未保存的修改，是否保存？\n\n{self._workspace_path}",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save_workspace()
        return answer == QMessageBox.StandardButton.Discard

    def _current_workspace_selected_photo_paths(self) -> list[Path]:
        paths: list[Path] = []
        for item in self.photo_list.selectedItems():
            raw = item.data(PHOTO_COL_ROW, PHOTO_LIST_PATH_ROLE)
            if isinstance(raw, str):
                paths.append(Path(raw))
        if not paths and self.current_path is not None and not self._is_placeholder_active():
            item = self._find_photo_item_by_path(self.current_path)
            if item is not None:
                paths.append(self.current_path)
        return paths

    def _collect_workspace_image_export_state(self, workspace_path: Path) -> dict[str, Any]:
        gif_request = self.gif_export_panel.current_request()
        return {
            "output_format": self._selected_output_suffix(),
            "selected_export_stage_id": self._selected_export_stage_id(),
            PIPELINE_STAGE_ORDER_KEY: list(self._current_pipeline_stage_order()),
            PIPELINE_STAGE_ENABLED_KEY: dict(self._current_pipeline_stage_enabled_map()),
            "gif_fps": gif_request.fps,
            "gif_repeat_fps": list(gif_request.repeat_fps),
            "gif_repeat_reverse": list(gif_request.repeat_reverse),
            "gif_loop": gif_request.loop,
            "gif_keep_frame_images": gif_request.keep_frame_images,
            "gif_scale_factors": list(gif_request.scale_factors),
            "gif_wechat_sticker": gif_request.wechat_sticker,
            "last_image_output_dir": serialize_workspace_path(
                self._image_export_last_output_dir,
                workspace_path=workspace_path,
            ),
            "last_batch_output_dir": serialize_workspace_path(
                self._batch_export_last_output_dir,
                workspace_path=workspace_path,
            ),
        }

    def _apply_workspace_image_export_state(self, state: dict[str, Any], workspace_path: Path) -> None:
        if not isinstance(state, dict):
            return
        output_format_buttons = getattr(self, "output_format_buttons", {}) or {}
        widgets_state = _block_widget_signals(
            *list(output_format_buttons.values()),
            self.gif_export_panel.fps_combo,
            self.gif_export_panel.loop_spin,
            self.gif_export_panel.keep_frames_check,
            *[check for _scale, check in getattr(self.gif_export_panel, "_scale_checks", [])],
        )
        try:
            output_format = str(state.get("output_format") or "").strip().lower()
            selected_export_stage = state.get("selected_export_stage_id")
            if selected_export_stage is None and output_format == "gif":
                selected_export_stage = "export_gif"
            setter = getattr(self, "_set_selected_export_stage_id", None)
            if callable(setter):
                setter(selected_export_stage or "export_png", save=False)
            enabled_state = state.get(PIPELINE_STAGE_ENABLED_KEY)
            if enabled_state is None and any(key in state for key in _PIPELINE_STAGE_ENABLED_VALUE_KEYS):
                enabled_state = state
            enabled_setter = getattr(self, "_set_pipeline_stage_enabled_map", None)
            if callable(enabled_setter) and enabled_state is not None:
                enabled_setter(enabled_state, save=False, mark_dirty=False)
            order_setter = getattr(self, "_set_pipeline_stage_order", None)
            if callable(order_setter):
                order_setter(state.get(PIPELINE_STAGE_ORDER_KEY), save=False, mark_dirty=False)
            if output_format:
                suffix_setter = getattr(self, "_set_selected_output_suffix", None)
                if callable(suffix_setter):
                    suffix_setter(output_format, save=False)
            self.gif_export_panel.set_state(
                fps=state.get("gif_fps"),
                loop=state.get("gif_loop"),
                keep_frame_images=state.get("gif_keep_frame_images"),
                scale_factors=state.get("gif_scale_factors"),
                wechat_sticker=state.get("gif_wechat_sticker", editor_options.DEFAULT_GIF_WECHAT_STICKER),
                # 旧工作区没有重复播放设置，按只播放一遍恢复。
                repeat_fps=state.get("gif_repeat_fps") or [],
                repeat_reverse=state.get("gif_repeat_reverse") or [],
            )
        finally:
            _restore_widget_signals(widgets_state)

        self._image_export_last_output_dir = resolve_workspace_path(
            state.get("last_image_output_dir"),
            workspace_path=workspace_path,
        )
        self._batch_export_last_output_dir = resolve_workspace_path(
            state.get("last_batch_output_dir"),
            workspace_path=workspace_path,
        )
        self._save_image_export_preferences()
        self._refresh_image_export_action_states()

    def _collect_workspace_video_export_state(self, workspace_path: Path) -> dict[str, Any]:
        state = self.video_export_panel.current_state()
        state["last_video_output_dir"] = serialize_workspace_path(
            self._video_export_last_output_dir,
            workspace_path=workspace_path,
        )
        return state

    def _apply_workspace_video_export_state(self, state: dict[str, Any], workspace_path: Path) -> None:
        if not isinstance(state, dict):
            return
        self.video_export_panel.set_state(state)
        self._video_export_last_output_dir = resolve_workspace_path(
            state.get("last_video_output_dir"),
            workspace_path=workspace_path,
        )

    def _collect_workspace_preview_state(self) -> dict[str, Any]:
        getter = getattr(self, "_current_edit_mode_id", None)
        edit_mode = getter() if callable(getter) else EDIT_MODE_NONE
        return {
            "show_crop_effect": bool(self.show_crop_effect_check.isChecked()),
            "edit_mode": edit_mode,
            "crop_effect_alpha": int(self.crop_effect_alpha_slider.value()),
            "show_focus_box": bool(self.show_focus_box_check.isChecked()),
            "auto_focus_center": bool(self.auto_focus_center_check.isChecked()),
            "show_bird_box": bool(self.show_bird_box_check.isChecked()),
            "composition_grid_mode": self.preview_grid_combo.currentData(),
            "composition_grid_line_width": self.preview_grid_line_width_combo.currentData(),
            "preview_scale_percent": self.preview_label.current_display_scale_percent(),
            "a_overlays": self.ab_preview.a_panel.overlays.state(),
        }

    def _apply_workspace_preview_state(self, state: dict[str, Any]) -> float | None:
        if not isinstance(state, dict):
            return None
        widgets_state = _block_widget_signals(
            self.show_crop_effect_check,
            self.crop_effect_alpha_slider,
            self.show_focus_box_check,
            self.auto_focus_center_check,
            self.show_bird_box_check,
            self.preview_grid_combo,
            self.preview_grid_line_width_combo,
        )
        try:
            self.show_crop_effect_check.setChecked(bool(state.get("show_crop_effect", True)))
            self._apply_workspace_edit_mode(state)
            try:
                alpha = int(state.get("crop_effect_alpha", self.crop_effect_alpha_slider.value()))
            except Exception:
                alpha = int(self.crop_effect_alpha_slider.value())
            self.crop_effect_alpha_slider.setValue(
                max(self.crop_effect_alpha_slider.minimum(), min(self.crop_effect_alpha_slider.maximum(), alpha))
            )
            self.show_focus_box_check.setChecked(bool(state.get("show_focus_box", True)))
            from .editor_options import PREVIEW_AUTO_FOCUS_CENTER
            self.auto_focus_center_check.setChecked(state.get("auto_focus_center", PREVIEW_AUTO_FOCUS_CENTER) is True)
            self.show_bird_box_check.setChecked(bool(state.get("show_bird_box", True)))

            grid_mode = state.get("composition_grid_mode")
            grid_index = self.preview_grid_combo.findData(grid_mode)
            if grid_index >= 0:
                self.preview_grid_combo.setCurrentIndex(grid_index)

            grid_line_width = state.get("composition_grid_line_width")
            line_width_index = self.preview_grid_line_width_combo.findData(grid_line_width)
            if line_width_index >= 0:
                self.preview_grid_line_width_combo.setCurrentIndex(line_width_index)
        finally:
            _restore_widget_signals(widgets_state)

        self.ab_preview.b_panel.overlays.sync()
        self.ab_preview.a_panel.overlays.restore(state.get("a_overlays", state))
        self.crop_effect_alpha_value_label.setText(str(int(self.crop_effect_alpha_slider.value())))
        self.preview_label.canvas.set_auto_focus_center(self.auto_focus_center_check.isChecked())
        self._apply_preview_overlay_options_from_ui()
        preview_scale = state.get("preview_scale_percent")
        try:
            scale_percent = float(preview_scale)
        except Exception:
            return None
        return scale_percent if scale_percent > 0 else None

    def _apply_workspace_edit_mode(self, state: dict[str, Any]) -> None:
        """从工作区恢复编辑模式按钮（兼容旧字段 crop_edit_mode）。"""
        setter = getattr(self, "_set_edit_mode_button_checked", None)
        if not callable(setter):
            return
        mode = state.get("edit_mode")
        if not isinstance(mode, str) or mode not in (
            EDIT_MODE_NONE,
            "overlay",
            EDIT_MODE_REFERENCE_REGION,
            EDIT_MODE_CROP_ADJUST,
        ):
            # 旧工作区只持久化了 crop_edit_mode 复选框状态。
            mode = EDIT_MODE_CROP_ADJUST if bool(state.get("crop_edit_mode", False)) else EDIT_MODE_NONE
        setter(mode)

    def _collect_workspace_payload(self, workspace_path: Path) -> dict[str, Any]:
        photo_entries: list[dict[str, Any]] = []
        for idx in range(self.photo_list.topLevelItemCount()):
            item = self.photo_list.topLevelItem(idx)
            if item is None:
                continue
            raw_path = item.data(PHOTO_COL_ROW, PHOTO_LIST_PATH_ROLE)
            if not isinstance(raw_path, str):
                continue
            path = Path(raw_path)
            try:
                sequence = int(item.data(PHOTO_COL_ROW, PHOTO_LIST_SEQUENCE_ROLE))
            except Exception:
                sequence = None
            photo_entries.append(
                {
                    "path": serialize_workspace_path(path, workspace_path=workspace_path),
                    "sequence": sequence,
                    "render_settings": self._photo_override_settings_from_snapshot(
                        self._render_settings_for_path(path, prefer_current_ui=False)
                    ),
                }
            )

        header = self.photo_list.header()
        try:
            sort_column = int(header.sortIndicatorSection())
        except Exception:
            sort_column = PHOTO_COL_SEQ
        try:
            sort_order = header.sortIndicatorOrder()
        except Exception:
            sort_order = Qt.SortOrder.AscendingOrder

        current_photo = None
        if self.current_path is not None and not self._is_placeholder_active():
            if self._find_photo_item_by_path(self.current_path) is not None:
                current_photo = self.current_path

        return {
            "report_databases": [
                serialize_workspace_path(path, workspace_path=workspace_path)
                for path in self._report_db_entries
            ],
            "photos": photo_entries,
            "selection": {
                "current_photo": serialize_workspace_path(current_photo, workspace_path=workspace_path),
                "selected_photos": [
                    serialize_workspace_path(path, workspace_path=workspace_path)
                    for path in self._current_workspace_selected_photo_paths()
                ],
                "sort_column": sort_column,
                "sort_order": "desc" if sort_order == Qt.SortOrder.DescendingOrder else "asc",
            },
            "editor_state": {
                "photo_start_number": self.photo_list.start_number(),
                "current_render_settings": self._build_current_render_settings(),
                "global_export_settings": self._current_global_export_settings(),
                "image_export": self._collect_workspace_image_export_state(workspace_path),
                "video_export": self._collect_workspace_video_export_state(workspace_path),
                "preview": self._collect_workspace_preview_state(),
                "sequence_preview": self._collect_sequence_workspace_state(),
                "collage": self.collage.state(workspace_path),
                "seamless_split": self.seamless_split.state(workspace_path),
                "seamless_split_active": self.seamless_split.active(),
                "work_mode": ("template", "dejitter", "collage", "split")[self.export_tabs.currentIndex()],
                "dejitter_manual_matches": list(self._dejitter_manual_matches.values()),
                "dejitter_relay_anchors": self._relay_settings_value(),
            },
        }

    def _apply_workspace_global_export_state(self, state: dict[str, Any]) -> None:
        if not isinstance(state, dict):
            return
        widgets_state = _block_widget_signals(
            self.draw_banner_check,
            self.draw_text_check,
            self.draw_images_check,
            self.draw_focus_check,
            self.max_edge_combo,
        )
        try:
            self.draw_banner_check.setChecked(bool(state.get("draw_banner", True)))
            self.draw_text_check.setChecked(bool(state.get("draw_text", True)))
            self.draw_images_check.setChecked(bool(state.get("draw_images", True)))
            self.draw_focus_check.setChecked(bool(state.get("draw_focus", False)))
            if "max_long_edge" in state:
                try:
                    max_long_edge = max(0, int(state.get("max_long_edge") or 0))
                except Exception:
                    max_long_edge = 0
                ensure_option = getattr(self, "_ensure_max_edge_option", None)
                max_edge_idx = (
                    ensure_option(max_long_edge)
                    if callable(ensure_option)
                    else self.max_edge_combo.findData(max_long_edge)
                )
                if max_edge_idx >= 0:
                    self.max_edge_combo.setCurrentIndex(max_edge_idx)
            enabled_setter = getattr(self, "_set_pipeline_stage_enabled_map", None)
            if callable(enabled_setter):
                enabled_setter(state.get(PIPELINE_STAGE_ENABLED_KEY, state), save=False, mark_dirty=False)
            order_setter = getattr(self, "_set_pipeline_stage_order", None)
            if callable(order_setter):
                order_setter(state.get(PIPELINE_STAGE_ORDER_KEY), save=False, mark_dirty=False)
        finally:
            _restore_widget_signals(widgets_state)
        self._last_global_export_settings = self._current_global_export_settings()

    def _apply_workspace_photo_list_sort(self, selection_state: dict[str, Any]) -> None:
        if not isinstance(selection_state, dict):
            return
        try:
            column = int(selection_state.get("sort_column", PHOTO_COL_SEQ))
        except Exception:
            column = PHOTO_COL_SEQ
        try:
            column_count = int(self.photo_list.header().count())
        except Exception:
            column_count = PHOTO_COL_SEQ + 1
        if column < 0 or column >= column_count:
            column = PHOTO_COL_SEQ
        sort_order_text = str(selection_state.get("sort_order") or "asc").strip().lower()
        sort_order = (
            Qt.SortOrder.DescendingOrder
            if sort_order_text == "desc"
            else Qt.SortOrder.AscendingOrder
        )
        try:
            self.photo_list.header().setSortIndicator(column, sort_order)
        except Exception:
            pass
        self.photo_list.resort()
        self.photo_list.refresh_row_numbers()

    def _cancel_workspace_restore_in_progress(self) -> None:
        timer = getattr(self, "_workspace_restore_photo_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        pending = getattr(self, "_workspace_restore_pending_entries", None)
        if isinstance(pending, deque):
            pending.clear()
        self._workspace_restore_context = None

    def _process_workspace_restore_photo_batch(self) -> None:
        context = getattr(self, "_workspace_restore_context", None)
        pending = getattr(self, "_workspace_restore_pending_entries", None)
        if not isinstance(context, dict) or not isinstance(pending, deque) or not pending:
            timer = getattr(self, "_workspace_restore_photo_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            if isinstance(context, dict):
                self._finish_workspace_restore_payload()
            return

        existing_keys = context.get("existing_keys")
        added_paths = context.get("added_paths")
        if not isinstance(existing_keys, set) or not isinstance(added_paths, list):
            self._cancel_workspace_restore_in_progress()
            return

        tick_t0 = time.perf_counter()
        processed = 0
        with birdstamp_perf.span("workspace.restore_chunk", remaining=len(pending)):
            self.photo_list.setUpdatesEnabled(False)
            try:
                while pending:
                    entry = pending[0]
                    if not isinstance(entry, dict):
                        pending.popleft()
                        continue
                    path = entry.get("path")
                    if not isinstance(path, Path):
                        pending.popleft()
                        continue
                    normalized_settings = entry.get("normalized_settings")
                    if not isinstance(normalized_settings, dict):
                        normalized_settings = context.get("current_render_settings") or {}
                    sequence_value = entry.get("sequence")
                    pending.popleft()
                    added, _item = self._append_photo_path_to_list(
                        path,
                        existing_keys=existing_keys,
                        default_settings=normalized_settings,
                        sequence_value=sequence_value if isinstance(sequence_value, int) else None,
                    )
                    if added:
                        added_paths.append(path)
                    processed += 1
                    if processed >= _WORKSPACE_RESTORE_PHOTO_BATCH_MAX:
                        break
                    if (
                        processed >= _WORKSPACE_RESTORE_PHOTO_BATCH_MIN
                        and (time.perf_counter() - tick_t0) >= _WORKSPACE_RESTORE_PHOTO_BATCH_BUDGET_S
                    ):
                        break
            finally:
                self.photo_list.setUpdatesEnabled(True)

        total = int(context.get("total_photo_entries") or 0)
        self._set_status(f"正在恢复工作区照片 {len(added_paths)}/{total} ...")
        if pending:
            return

        timer = getattr(self, "_workspace_restore_photo_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        self._finish_workspace_restore_payload()

    def _finish_workspace_restore_payload(self) -> None:
        context = getattr(self, "_workspace_restore_context", None)
        if not isinstance(context, dict):
            return
        self._workspace_restore_context = None

        with self._workspace_autosave_suspended(), birdstamp_perf.span("workspace.restore_finish"):
            selection_state = context.get("selection_state")
            if not isinstance(selection_state, dict):
                selection_state = {}
            workspace_path = context.get("workspace_path")
            current_render_settings = context.get("current_render_settings")
            if not isinstance(current_render_settings, dict):
                current_render_settings = self._build_current_render_settings()
            added_paths = context.get("added_paths")
            if not isinstance(added_paths, list):
                added_paths = []
            missing_photos = context.get("missing_photos")
            if not isinstance(missing_photos, list):
                missing_photos = []
            missing_report_dbs = context.get("missing_report_dbs")
            if not isinstance(missing_report_dbs, list):
                missing_report_dbs = []
            missing_template_names = context.get("missing_template_names")
            if not isinstance(missing_template_names, set):
                missing_template_names = set()
            status_label = str(context.get("status_label") or "工作区已加载")
            mark_as_current_workspace = bool(context.get("mark_as_current_workspace", True))
            recovered_workspace_path = context.get("recovered_workspace_path")
            preview_scale_percent = context.get("preview_scale_percent")
            selected_photos = context.get("selected_photos")
            if not isinstance(selected_photos, list):
                selected_photos = []

            self.photo_list.setSortingEnabled(True)
            self._next_photo_sequence_number = 0
            self._apply_workspace_photo_list_sort(selection_state)
            if added_paths:
                self._restart_photo_list_metadata_loader()

            current_photo = (
                resolve_workspace_path(selection_state.get("current_photo"), workspace_path=workspace_path)
                if isinstance(workspace_path, Path)
                else None
            )
            current_item = self._find_photo_item_by_path(current_photo) if current_photo is not None else None
            if current_item is None and selected_photos:
                for path in selected_photos:
                    if not isinstance(path, Path):
                        continue
                    current_item = self._find_photo_item_by_path(path)
                    if current_item is not None:
                        break
            if current_item is None and self.photo_list.topLevelItemCount() > 0:
                current_item = self.photo_list.topLevelItem(0)

            if current_item is not None:
                self._schedule_workspace_photo_selection(
                    current_item,
                    selected_photos,
                    wait_metadata=False,
                )
            else:
                self._apply_render_settings_to_ui(current_render_settings)
                # 仅 report.db / 照片已失效的工作区也需要完整示例预览及其检测框。
                self._show_placeholder_preview()

            if preview_scale_percent is not None:
                self.preview_label.set_display_scale_percent(preview_scale_percent, preserve_view=True)
                self._sync_preview_scale_combo(self.preview_label.current_display_scale_percent())

            if mark_as_current_workspace and isinstance(workspace_path, Path):
                self._workspace_path = workspace_path
                self._save_workspace_last_path(workspace_path)
                self._remove_session_autosave()
            elif isinstance(recovered_workspace_path, Path):
                self._workspace_path = recovered_workspace_path
                # 旧版草稿可能在原文件写入失败后留下更新的数据，交由用户决定是否保存。
                self._workspace_dirty = True
                self._refresh_window_title()
            else:
                self._workspace_path = None

            loaded_photo_count = len(added_paths)
            loaded_report_db_count = len(self._report_db_entries)
            status = f"{status_label}：{loaded_photo_count} 张照片，{loaded_report_db_count} 个 report.db。"
            if missing_photos or missing_report_dbs:
                status = (
                    f"{status} 跳过 {len(missing_photos)} 个缺失照片、"
                    f"{len(missing_report_dbs)} 个缺失 report.db。"
                )
            self._set_status(status)

            warning_lines: list[str] = []
            if missing_photos:
                preview = "\n".join(missing_photos[:6])
                extra = "" if len(missing_photos) <= 6 else f"\n……另有 {len(missing_photos) - 6} 个文件"
                warning_lines.append(f"以下照片未找到，已跳过：\n{preview}{extra}")
            if missing_report_dbs:
                preview = "\n".join(missing_report_dbs[:6])
                extra = "" if len(missing_report_dbs) <= 6 else f"\n……另有 {len(missing_report_dbs) - 6} 个文件"
                warning_lines.append(f"以下 report.db 未找到，已跳过：\n{preview}{extra}")
            if missing_template_names:
                warning_lines.append(
                    "以下模板文件当前不在模板库中，已使用工作区内嵌模板快照恢复：\n"
                    + "\n".join(sorted(missing_template_names))
                )
            if warning_lines:
                QMessageBox.warning(self, "工作区加载完成", "\n\n".join(warning_lines))

            self._restore_sequence_workspace_state(context.get("sequence_preview_state"))
            mode = context.get('work_mode')
            modes = ('template', 'dejitter', 'collage', 'split')
            if mode not in modes:
                sequence_state = context.get('sequence_preview_state')
                if context.get('seamless_split_active'):
                    mode = 'split'
                elif isinstance(sequence_state, dict) and sequence_state.get('active'):
                    mode = 'dejitter'
                else:
                    mode = 'template'
            self.export_tabs.setCurrentIndex(modes.index(mode))
            self.export_action_bar.sync_directory()
        if bool(context.get("autosave_after_restore", True)):
            self._schedule_session_autosave()

    def _restore_workspace_payload(
        self,
        payload: dict[str, Any],
        workspace_path: Path,
        *,
        status_label: str = "工作区已加载",
        mark_as_current_workspace: bool = True,
        autosave_after_restore: bool = True,
        recovered_workspace_path: Path | None = None,
    ) -> None:
        if self._video_export_worker is not None and self._video_export_worker.isRunning():
            self._show_error("视频导出进行中", "请先中断当前视频导出，再加载工作区。")
            return
        # 切换前提交未命名工作区的待保存草稿；已命名工作区由确认对话框决定。
        self._flush_pending_workspace_autosave()

        self._cancel_workspace_restore_in_progress()

        with self._workspace_autosave_suspended():
            self._reload_template_combo(preferred=str(self.template_combo.currentText() or "default"))
            self._clear_report_dbs_state(status_message=None)
            self._clear_photos_state(status_message=None, show_placeholder=False)

            editor_state = payload.get("editor_state")
            if not isinstance(editor_state, dict):
                editor_state = {}
            self.collage.restore(editor_state.get('collage'), workspace_path)
            self.seamless_split.restore(editor_state.get('seamless_split'), workspace_path)
            # 旧工作区固定从 1 开始，不能沿用上一个工作区的编号。
            start_number = normalize_start_number(editor_state.get("photo_start_number", 1))
            blocked = self.photo_start_number_spin.blockSignals(True)
            try:
                self.photo_start_number_spin.setValue(start_number)
                self.photo_list.set_start_number(start_number)
            finally:
                self.photo_start_number_spin.blockSignals(blocked)
            current_render_settings = self._normalize_render_settings(
                editor_state.get("current_render_settings"),
                fallback=self._new_workspace_defaults["editor_state"]["current_render_settings"],
            )
            # 去抖动参考区为全局导出设置，需在照片选择前先恢复，确保后续 settings 携带。
            restore_dejitter = getattr(self, "_restore_dejitter_reference_from_settings", None)
            if callable(restore_dejitter):
                restore_dejitter(current_render_settings)
            # 接力参考图先恢复，接力段内的手动修正才能按接力选区校验。
            self._restore_relay_anchors(editor_state.get('dejitter_relay_anchors'))
            self._restore_manual_region_matches(editor_state.get('dejitter_manual_matches'))
            update_clear = getattr(self, "_update_dejitter_reference_clear_enabled", None)
            if callable(update_clear):
                update_clear()
            global_export_state = editor_state.get("global_export_settings")
            if not isinstance(global_export_state, dict):
                global_export_state = {
                    "draw_banner": current_render_settings.get("draw_banner"),
                    "draw_text": current_render_settings.get("draw_text"),
                    "draw_images": current_render_settings.get("draw_images"),
                    "draw_focus": current_render_settings.get("draw_focus"),
                    PIPELINE_STAGE_ORDER_KEY: current_render_settings.get(PIPELINE_STAGE_ORDER_KEY),
                    PIPELINE_STAGE_ENABLED_KEY: current_render_settings,
                }
            # 旧工作区可能只在当前渲染参数中保存长边。已保存的全局值（含 0）优先。
            global_export_state = {"max_long_edge": current_render_settings["max_long_edge"], **global_export_state}
            image_export_state = editor_state.get("image_export")
            video_export_state = editor_state.get("video_export")
            preview_state = editor_state.get("preview")
            selection_state = payload.get("selection")
            if not isinstance(selection_state, dict):
                selection_state = {}

            report_db_entries = payload.get("report_databases")
            if not isinstance(report_db_entries, list):
                report_db_entries = []
            resolved_report_dbs: list[Path] = []
            missing_report_dbs: list[str] = []
            for entry in report_db_entries:
                resolved = resolve_workspace_path(entry, workspace_path=workspace_path)
                if resolved is None or not resolved.is_file():
                    if resolved is not None:
                        missing_report_dbs.append(str(resolved))
                    continue
                resolved_report_dbs.append(resolved)
            if resolved_report_dbs:
                self._add_report_db_paths(resolved_report_dbs)

            photo_entries = payload.get("photos")
            if not isinstance(photo_entries, list):
                photo_entries = []

            existing_keys: set[str] = set()
            missing_photos: list[str] = []
            missing_template_names: set[str] = set()
            pending_photo_entries: list[dict[str, Any]] = []

            for entry in photo_entries:
                if not isinstance(entry, dict):
                    continue
                path = resolve_workspace_path(entry.get("path"), workspace_path=workspace_path)
                if path is None or not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    if path is not None:
                        missing_photos.append(str(path))
                    continue
                normalized_settings = self._photo_override_settings_from_snapshot(
                    self._normalize_render_settings(
                        entry.get("render_settings"),
                        fallback=current_render_settings,
                    )
                )
                template_name = str(normalized_settings.get("template_name") or "").strip()
                if template_name and template_name not in self.template_paths:
                    missing_template_names.add(template_name)

                try:
                    sequence = int(entry.get("sequence"))
                except Exception:
                    sequence = None
                pending_photo_entries.append(
                    {
                        "path": path,
                        "normalized_settings": normalized_settings,
                        "sequence": sequence,
                    }
                )

            self._apply_workspace_global_export_state(global_export_state)
            self._apply_workspace_image_export_state(
                image_export_state if isinstance(image_export_state, dict) else {},
                workspace_path,
            )
            self._apply_workspace_video_export_state(
                video_export_state if isinstance(video_export_state, dict) else {},
                workspace_path,
            )
            preview_scale_percent = self._apply_workspace_preview_state(
                preview_state if isinstance(preview_state, dict) else {}
            )

            selected_photos: list[Path] = []
            selected_photos_raw = selection_state.get("selected_photos")
            if isinstance(selected_photos_raw, list):
                for entry in selected_photos_raw:
                    resolved = resolve_workspace_path(entry, workspace_path=workspace_path)
                    if resolved is not None:
                        selected_photos.append(resolved)

            self._workspace_restore_context = {
                "workspace_path": workspace_path,
                "selection_state": selection_state,
                "current_render_settings": current_render_settings,
                "added_paths": [],
                "existing_keys": existing_keys,
                "missing_photos": missing_photos,
                "missing_report_dbs": missing_report_dbs,
                "missing_template_names": missing_template_names,
                "status_label": status_label,
                "mark_as_current_workspace": mark_as_current_workspace,
                "autosave_after_restore": autosave_after_restore,
                "recovered_workspace_path": recovered_workspace_path,
                "preview_scale_percent": preview_scale_percent,
                "sequence_preview_state": editor_state.get("sequence_preview"),
                "seamless_split_active": bool(editor_state.get('seamless_split_active', False)),
                "work_mode": editor_state.get('work_mode'),
                "selected_photos": selected_photos,
                "total_photo_entries": len(pending_photo_entries),
            }
            self._workspace_restore_pending_entries = deque(pending_photo_entries)
            self.photo_list.setSortingEnabled(False)

            if not pending_photo_entries:
                self._finish_workspace_restore_payload()
            else:
                self._set_status(f"正在恢复工作区照片 0/{len(pending_photo_entries)} ...")
                timer = getattr(self, "_workspace_restore_photo_timer", None)
                if timer is not None:
                    timer.start()

        return

    def new_workspace(self) -> None:
        if self._video_export_worker is not None and self._video_export_worker.isRunning():
            self._show_error("视频导出进行中", "请先中断当前视频导出，再新建工作区。")
            return
        if not self._confirm_replace_workspace_session(creating=True):
            return
        defaults = deepcopy(self._new_workspace_defaults)
        self._pending_startup_workspace_restore = False
        self._restore_workspace_payload(
            defaults, self._workspace_autosave_path(),
            status_label="已新建工作区", mark_as_current_workspace=False,
        )
        self.ab_preview.enabled.setChecked(editor_options.PREVIEW_AB_ENABLED)
        self.ab_preview.mode.setCurrentIndex(0)
        self.ab_preview.linked.setChecked(editor_options.PREVIEW_AB_LINKED)
        self.export_tabs.setCurrentIndex(0)
        self._set_dejitter_view('edit')
        self._workspace_path = None
        self._schedule_workspace_autosave()

    def save_workspace(self) -> bool:
        workspace_path = getattr(self, "_workspace_path", None)
        if not isinstance(workspace_path, Path):
            return self.save_workspace_as()
        return self._save_workspace_to_path(workspace_path)

    def save_workspace_as(self) -> bool:
        suggested_path = self._suggest_workspace_path()
        file_path, _selected = QFileDialog.getSaveFileName(
            self,
            "保存工作区",
            str(suggested_path),
            self._workspace_dialog_filter(),
        )
        if not file_path:
            return False
        return self._save_workspace_to_path(self._normalize_workspace_target_path(file_path))

    def _save_workspace_to_path(self, workspace_path: Path) -> bool:
        if self._workspace_restore_in_progress():
            self._set_status("工作区仍在恢复，请等待恢复完成后再保存。")
            return False
        try:
            self._flush_workspace_text_edits()
            payload = self._collect_workspace_payload(workspace_path)
            written_path = write_workspace_json(workspace_path, payload)
        except WorkspaceFormatError as exc:
            self._show_error("保存工作区失败", str(exc))
            return False
        self._workspace_path = written_path
        self._save_workspace_last_path(written_path)
        self._remove_session_autosave()
        self._set_status(f"工作区已保存：{written_path}")
        return True

    def load_workspace(self) -> None:
        if not self._confirm_replace_workspace_session():
            return

        suggested_path = self._suggest_workspace_path()
        file_path, _selected = QFileDialog.getOpenFileName(
            self,
            "加载工作区",
            str(suggested_path.parent),
            self._workspace_dialog_filter(),
        )
        if not file_path:
            return

        self._open_workspace_path(self._normalize_workspace_target_path(file_path), confirmed=True)

    def _open_workspace_path(self, workspace_path: Path, *, confirmed: bool = False) -> None:
        if not confirmed and not self._confirm_replace_workspace_session():
            return
        try:
            payload = read_workspace_json(workspace_path)
        except WorkspaceFormatError as exc:
            self._show_error("加载工作区失败", str(exc))
            return
        self._restore_workspace_payload(payload, workspace_path)
