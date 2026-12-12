"""editor_exporter.py – _BirdStampExporterMixin

图片导出统一走一条渲染链：
- 主界面当前图导出
- 批量图片导出

两者仅在目标路径生成方式上不同，渲染任务均复用 export_stage 中的
`render_video_frame()` 与相同的自动线程数策略。
"""
from __future__ import annotations

from concurrent.futures import CancelledError, FIRST_COMPLETED, ThreadPoolExecutor, wait as _wait_futures
import logging
import queue
from dataclasses import dataclass
from pathlib import Path
import shutil
import threading
import time
import unicodedata
from typing import Any, Callable

from PIL import Image
from PyQt6.QtCore import QEventLoop
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox
from app_common.file_browser._work_action import WorkerAction
from app_common.file_browser._work_pool import BrowserWorkPool
from app_common.file_browser._work_policy import WorkKind

from birdstamp.export_frame_cache import (
    SOURCE_FRAME_BUCKET_KIND,
    build_source_frame_bucket_key,
    create_frame_cache_plan,
    frame_output_path as _cache_frame_output_path,
    global_export_settings_from_settings,
    load_frame_manifest,
    path_signature,
    reusable_frame_path,
    set_source_origin,
    source_origin_matches,
    update_frame_manifest_record,
    write_frame_manifest,
)
from birdstamp.exported_image_index import ExportedImageIndex, ImageExportReuse, materialize_exported_image
from birdstamp.gui import editor_options
from birdstamp.gif_export import (
    DEFAULT_GIF_BACKGROUND_COLOR,
    GifExportOptions,
    build_gif_frame_timing,
    build_gif_variant_output_paths,
    export_gif,
)
from birdstamp.export_stage import (
    EXPORT_STAGE_GIF_ID,
    EXPORT_STAGE_VIDEO_ID,
    VideoFrameJob,
    VideoExportCancelledError,
    build_template_signature_state,
    estimate_video_job_max_pixels,
    render_video_frame,
    source_frame_signature_for_job,
)
from birdstamp.export_stage.sequence_export_workers import resolve_sequence_export_workers

OUTPUT_FORMAT_OPTIONS = editor_options.OUTPUT_FORMAT_OPTIONS
_IMAGE_EXPORT_PROGRESS_HIDE_DELAY_MS = 600
_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class _ImageExportTask:
    job: VideoFrameJob
    target_path: Path
    # GIF 中间缓存帧只供随后编码读取：用快速 PNG 压缩（无损，像素相同），
    # 避免 optimize=True 在 1920 px 帧上耗时约 9 s。用户可见的 PNG 导出不受影响。
    fast_png: bool = False
    reuse_source: Path | None = None
    image_reuse: ImageExportReuse | None = None
    template_state: dict | None = None


class _ImageExportAction(WorkerAction):
    """渲染并写入一张图片；每个 action 独占自己的原图和输出文件。"""

    def __init__(self, exporter, task, template_paths, bird_box_cache, bird_box_lock):
        super().__init__()
        self.exporter = exporter
        self.task = task
        self.template_paths = template_paths
        self.bird_box_cache = bird_box_cache
        self.bird_box_lock = bird_box_lock

    def execute(self):
        return self.exporter._render_and_save_image_task(
            self.task,
            template_paths=self.template_paths,
            bird_box_cache=self.bird_box_cache,
            bird_box_lock=self.bird_box_lock,
        )


class _BirdStampExporterMixin:
    """Mixin: export_current, export_all, _save_image."""

    def _is_gif_output_selected(self) -> bool:
        getter = getattr(self, "_selected_export_stage_id", None)
        return callable(getter) and getter() == EXPORT_STAGE_GIF_ID

    def _is_video_output_selected(self) -> bool:
        getter = getattr(self, "_selected_export_stage_id", None)
        return callable(getter) and getter() == EXPORT_STAGE_VIDEO_ID

    def _format_export_elapsed_time(self, elapsed_seconds: float) -> str:
        seconds = max(0.0, float(elapsed_seconds or 0.0))
        if seconds < 60.0:
            return f"{seconds:.1f}秒"

        total_minutes = int(seconds // 60.0)
        second_value = seconds - total_minutes * 60.0
        if total_minutes < 60:
            return f"{total_minutes}分{second_value:04.1f}秒"

        hours = total_minutes // 60
        minutes = total_minutes % 60
        return f"{hours}小时{minutes:02d}分{second_value:04.1f}秒"

    def _format_image_export_timing_summary(self, total_images: int, elapsed_seconds: float) -> str:
        total = max(1, int(total_images or 0))
        elapsed = max(0.0, float(elapsed_seconds or 0.0))
        average = elapsed / float(total)
        return (
            f"总时长 {self._format_export_elapsed_time(elapsed)}，"
            f"平均每张 {self._format_export_elapsed_time(average)}"
        )

    def _format_image_export_progress_text(
        self,
        current: int,
        total: int,
        *,
        label: str,
        phase_text: str | None = None,
        worker_count: int | None = None,
    ) -> str:
        total_value = max(0, int(total))
        current_value = max(0, min(int(current), max(1, total_value)))
        label_text = str(label or "图片导出").strip() or "图片导出"
        phase = str(phase_text or "").strip()
        prefix = f"{label_text}{phase}" if phase else label_text
        text = f"{prefix} {current_value}/{total_value}"
        workers = max(0, int(worker_count or 0))
        if workers > 0:
            text += f" | {workers}线程"
        return text

    def _process_image_export_ui_events(self) -> None:
        app = QApplication.instance()
        if app is None:
            return
        try:
            flags = (QEventLoop.ProcessEventsFlag.AllEvents if getattr(self, '_image_cancel_event', None) is not None
                     else QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            app.processEvents(flags)
        except Exception:
            app.processEvents()

    def _set_image_export_busy(self, busy: bool) -> None:
        self._image_export_is_busy = bool(busy)
        cancel = getattr(self, 'image_cancel_btn', None)
        event = getattr(self, '_image_cancel_event', None)
        if cancel is not None:
            cancel.setVisible(busy and event is not None)
            cancel.setEnabled(event is not None and not event.is_set())
        for attr_name in ("pipeline_stage_list", "gif_export_panel"):
            widget = getattr(self, attr_name, None)
            if widget is None:
                continue
            try:
                widget.setEnabled(not busy)
            except Exception:
                pass
        for buttons_name in ("output_format_buttons", "export_stage_buttons"):
            buttons = getattr(self, buttons_name, None)
            if not isinstance(buttons, dict):
                continue
            for button in buttons.values():
                try:
                    button.setEnabled(not busy)
                except Exception:
                    pass
        self._refresh_image_export_action_states()

    def _refresh_image_export_action_states(self) -> None:
        busy = bool(getattr(self, "_image_export_is_busy", False))
        is_gif = self._is_gif_output_selected()
        is_video = self._is_video_output_selected()

        export_current_btn = getattr(self, "export_current_btn", None)
        if export_current_btn is not None:
            try:
                export_current_btn.setEnabled((not busy) and (not is_gif) and (not is_video))
                if is_video:
                    export_current_btn.setToolTip("视频导出使用视频导出面板。")
                else:
                    export_current_btn.setToolTip("GIF 仅支持按当前照片列表导出。" if is_gif else "")
            except Exception:
                pass

        export_batch_btn = getattr(self, "export_batch_btn", None)
        if export_batch_btn is not None:
            try:
                export_batch_btn.setEnabled((not busy) and (not is_video))
                export_batch_btn.setText("导出 GIF" if is_gif else "批量导出")
            except Exception:
                pass

        action_bar = getattr(self, "export_action_bar", None)
        if action_bar is not None:
            action_bar.sync()

    def _set_image_export_progress(
        self,
        current: int,
        total: int,
        *,
        label: str,
        phase_text: str | None = None,
        worker_count: int | None = None,
        fraction: float = 0.0,
    ) -> None:
        progress = getattr(self, "image_export_progress", None)
        total_value = max(0, int(total))
        current_value = max(0, min(int(current), max(1, total_value)))
        active_worker_count = (
            max(0, int(worker_count))
            if worker_count is not None
            else max(0, int(getattr(self, "_image_export_active_worker_count", 0) or 0))
        )
        self._image_export_active_worker_count = active_worker_count
        if progress is not None:
            try:
                # 文案显示当前阶段的真实计数，条形只表示整次任务。微信版重试不能倒退。
                progress.setRange(0, 10000)
                progress.setValue(max(progress.value(), min(10000, int(fraction * 10000))))
                progress.setFormat(
                    self._format_image_export_progress_text(
                        current_value,
                        total_value,
                        label=label,
                        phase_text=phase_text,
                        worker_count=active_worker_count,
                    ) + " · %p%"
                )
                if total_value > 0:
                    progress.show()
            except Exception:
                pass
        if not getattr(self, "_image_export_is_busy", False):
            self._set_image_export_busy(True)
        self._process_image_export_ui_events()

    def _reset_image_export_progress(self, *, expected_token: int | None = None) -> None:
        current_token = int(getattr(self, "_image_export_progress_token", 0) or 0)
        if expected_token is not None and int(expected_token) != current_token:
            return
        progress = getattr(self, "image_export_progress", None)
        if progress is not None:
            try:
                progress.setMaximum(1)
                progress.setValue(0)
                progress.setFormat("图片导出 0/0")
                progress.hide()
            except Exception:
                pass
        self._image_export_active_worker_count = 0
        self._set_image_export_busy(False)
        self._process_image_export_ui_events()

    def _begin_image_export_progress(
        self,
        *,
        total: int,
        label: str,
        phase_text: str | None = None,
        worker_count: int | None = None,
    ) -> int:
        token = int(getattr(self, "_image_export_progress_token", 0) or 0) + 1
        self._image_export_progress_token = token
        self._image_export_hide_timer.stop()
        self.image_export_progress.setValue(0)
        self._gif_output_progress = {}
        self._set_image_export_progress(0, total, label=label, phase_text=phase_text, worker_count=worker_count)
        return token

    def _finish_image_export_progress(
        self,
        *,
        current: int,
        total: int,
        label: str,
        token: int,
    ) -> None:
        if token != self._image_export_progress_token:
            return
        self._set_image_export_progress(current, total, label=label, worker_count=0,
                                        fraction=current / max(1, total))
        self._set_image_export_busy(False)
        if token == self._image_export_progress_token:
            self._image_export_hide_timer.start(_IMAGE_EXPORT_PROGRESS_HIDE_DELAY_MS)
        self._process_image_export_ui_events()

    def _check_image_export_cancelled(self):
        event = getattr(self, '_image_cancel_event', None)
        if event is not None and event.is_set():
            raise CancelledError()

    def _run_cancellable_export(self, operation):
        if getattr(self, '_image_cancel_event', None) is not None:
            return
        self._image_cancel_event = threading.Event()
        # Processing Qt input keeps the footer cancel button live. Lock editing and shortcuts
        # for the duration of this synchronous command, including the transitions between phases.
        controls = []
        if hasattr(self, 'workspace_splitter'):
            self.export_action_bar.settings_button.setChecked(False)
            controls = [self.workspace_splitter, self.mode_bar, self.menuBar(), self.export_action_bar.options,
                        *self.actions()]
        enabled = [control for control in controls if control.isEnabled()]
        for control in enabled:
            control.setEnabled(False)
        try:
            operation()
        except CancelledError:
            self._set_status("已取消导出，已经写出的完整文件已保留。")
        finally:
            self._image_cancel_event = None
            for control in enabled:
                control.setEnabled(True)
            if hasattr(self, 'image_cancel_btn'):
                self.image_cancel_btn.hide()
                self.export_action_bar.sync_shortcuts()

    def _cancel_image_export(self):
        event = getattr(self, '_image_cancel_event', None)
        if event is not None:
            event.set()
            self.image_cancel_btn.setEnabled(False)
            self._set_status("正在取消导出…")

    def export_current(self) -> None:
        self._run_cancellable_export(self._export_current_image)

    def _export_current_image(self) -> None:
        if not self.current_path or self._is_placeholder_active():
            self._set_status("没有可导出的照片。")
            return
        if self._is_video_output_selected():
            self._set_status("视频导出使用视频导出面板。")
            return
        if self._is_gif_output_selected():
            self._set_status("GIF 仅支持按当前照片列表导出。")
            return

        suffix = self._selected_output_suffix()
        default_name = f"{self.current_path.stem}__birdstamp.{suffix}"
        remembered_dir = getattr(self, "_image_export_last_output_dir", None)
        fallback_dir = remembered_dir if isinstance(remembered_dir, Path) and remembered_dir.is_dir() else self.current_path.parent
        default_path = fallback_dir / default_name
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出当前照片",
            str(default_path),
            "PNG (*.png);;JPG (*.jpg);;All Files (*.*)",
        )
        if not file_path:
            return

        target = self._normalized_image_export_target(Path(file_path), default_suffix=suffix)
        started_at = time.perf_counter()
        token = self._begin_image_export_progress(total=1, label="导出当前", phase_text="准备中", worker_count=0)
        try:
            jobs = self._build_export_render_jobs([self.current_path], prefer_current_ui_for_current_path=True)
            ok_paths, _failed = self._export_render_jobs_to_images(jobs, [target], label="导出当前")
            self._remember_exported_images(jobs, [target], ok_paths)
            self._finish_image_export_progress(current=1, total=1, label="导出当前", token=token)
        except Exception as exc:
            self._reset_image_export_progress(expected_token=token)
            if isinstance(exc, CancelledError):
                raise
            self._show_error("导出失败", str(exc))
            return
        self._clear_photo_export_dirty([self.current_path])

        remembered_target_dir = target.parent.resolve(strict=False)
        self._image_export_last_output_dir = remembered_target_dir
        self._save_image_export_last_output_dir(remembered_target_dir)
        elapsed = time.perf_counter() - started_at
        timing_text = self._format_image_export_timing_summary(1, elapsed)
        self._set_status(f"导出完成: {target} | {timing_text}")

    def export_all(self) -> None:
        if self._is_video_output_selected():
            self._export_photo_list()
        else:
            self._run_cancellable_export(self._export_photo_list)

    def _export_photo_list(self) -> None:
        paths = self._list_photo_paths()
        if not paths:
            self._set_status("照片列表为空。")
            return

        if self._is_video_output_selected():
            panel = getattr(self, "video_export_panel", None)
            if panel is None:
                self._set_status("视频导出面板不可用。")
                return
            self._start_video_export(panel.current_request())
            return

        if self._is_gif_output_selected():
            try:
                self._export_all_as_gif(paths)
            except CancelledError:
                raise
            except Exception as exc:
                self._show_error("GIF 导出失败", str(exc))
            return

        remembered_dir = getattr(self, "_batch_export_last_output_dir", None)
        if not isinstance(remembered_dir, Path) or not remembered_dir.is_dir():
            remembered_dir = getattr(self, "_image_export_last_output_dir", None)
        if not isinstance(remembered_dir, Path) or not remembered_dir.is_dir():
            remembered_dir = paths[0].parent if paths else None
        output_dir = QFileDialog.getExistingDirectory(
            self,
            "选择批量导出目录",
            str(remembered_dir) if isinstance(remembered_dir, Path) else "",
        )
        if not output_dir:
            return

        suffix = self._selected_output_suffix()
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        remembered_output_dir = out_dir.resolve(strict=False)
        self._batch_export_last_output_dir = remembered_output_dir
        self._save_batch_export_last_output_dir(remembered_output_dir)

        targets = self._build_batch_image_targets(paths, out_dir=out_dir, suffix=suffix)
        started_at = time.perf_counter()
        prepare_token = self._begin_image_export_progress(total=len(paths), label="批量导出", phase_text="准备中", worker_count=0)
        self._set_status(f"批量导出准备中: 0/{len(paths)}")

        def _on_prepare_progress(current: int, total: int) -> None:
            self._set_image_export_progress(current, total, label="批量导出", phase_text="准备中", worker_count=0,
                                            fraction=.05 * current / total)
            self._set_status(f"批量导出准备中: {current}/{total}")
            self._check_image_export_cancelled()

        try:
            jobs = self._build_export_render_jobs(
                paths,
                prefer_current_ui_for_current_path=True,
                progress_callback=_on_prepare_progress,
            )
            ok_paths, failed = self._export_render_jobs_to_images(jobs, targets, label="批量导出")
            self._remember_exported_images(jobs, targets, ok_paths)
            self._finish_image_export_progress(current=len(ok_paths), total=len(paths),
                                               label="批量导出成功" if failed else "批量导出", token=prepare_token)
        except Exception as exc:
            self._reset_image_export_progress(expected_token=prepare_token)
            if isinstance(exc, CancelledError):
                raise
            self._show_error("批量导出失败", str(exc))
            return

        if failed:
            preview = "\n".join(failed[:8])
            if len(failed) > 8:
                preview += f"\n... 另有 {len(failed) - 8} 项失败"
            QMessageBox.warning(self, "批量导出", f"成功 {len(ok_paths)}，失败 {len(failed)}\n\n{preview}")
        else:
            self._clear_photo_export_dirty(paths)
        elapsed = time.perf_counter() - started_at
        timing_text = self._format_image_export_timing_summary(len(targets), elapsed)
        self._set_status(f"批量导出完成: 成功 {len(ok_paths)}，失败 {len(failed)} | {timing_text}")

    def _default_gif_output_path(self, paths: list[Path], base_dir: Path | None) -> Path:
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        if len(paths) == 1:
            stem = f"{paths[0].stem}__birdstamp"
        else:
            stem = f"birdstamp_animation_{timestamp}"
        output_dir = base_dir if isinstance(base_dir, Path) else (paths[0].parent if paths else Path.cwd())
        return output_dir / f"{stem}.gif"

    def _gif_frame_output_directory(self, output_path: Path) -> Path:
        bucket_key = build_source_frame_bucket_key(
            global_export_settings=global_export_settings_from_settings(self._build_current_render_settings())
        )
        plan = create_frame_cache_plan(
            output_path,
            bucket_kind=SOURCE_FRAME_BUCKET_KIND,
            bucket_key=bucket_key,
            persistent=True,
        )
        return plan.frames_dir

    def _gif_background_color_for_export(self) -> str:
        getter = getattr(self, "_get_crop_padding_state", None)
        if callable(getter):
            try:
                state = getter()
            except Exception:
                state = {}
        else:
            state = {}
        if isinstance(state, dict):
            color_text = str(state.get("fill") or "").strip()
            if color_text:
                return color_text
        return DEFAULT_GIF_BACKGROUND_COLOR

    def _on_gif_export_progress(self, progress, total_outputs: int) -> None:
        phase = str(getattr(progress, "phase", "") or "").strip().lower()
        message = str(getattr(progress, "message", "") or "").strip()
        current = max(0, int(getattr(progress, "current", 0) or 0))
        total = max(0, int(getattr(progress, "total", 0) or 0))
        stages = getattr(self, "_gif_output_progress", None)
        if stages is None:
            stages = self._gif_output_progress = {}
        if phase == "scan":
            stages.clear()
            label = "检查帧尺寸"
        else:
            index = max(1, int(progress.output_index))
            # 准备调色板结束后，Pillow 仍需编码。只有原子替换完成才记为一个完整输出。
            value = 1.0 if phase == "done" else .75 * current / max(1, total)
            stages[index] = max(stages.get(index, 0), value)
            action = "已保存" if phase == "done" else ("写入" if current == total else "量化")
            saved = sum(value == 1 for value in stages.values())
            label = (f"已保存 {saved}/{total_outputs} 份 ·" if phase == "done"
                     else f"{action}第 {index}/{total_outputs} 份 ·")
        self._set_image_export_progress(
            current, total, label="GIF ", phase_text=label, worker_count=0,
            fraction=.55 + .44 * sum(stages.values()) / max(1, total_outputs),
        )
        if message:
            self._set_status(message)

    def _ensure_gif_frame_cache(
        self,
        jobs: list[VideoFrameJob],
        *,
        output_path: Path,
        persistent: bool,
    ) -> tuple[list[Path], Path]:
        from birdstamp.export_snapshot import prepare_export_jobs
        def metadata_progress(done, count):
            self._set_image_export_progress(done, count, label="GIF 元数据", worker_count=0,
                                            fraction=.03 + .12 * done / count)

        try:
            self._run_blocking_task_off_gui_thread(
                prepare_export_jobs, jobs, refresh=True, progress_handler=metadata_progress,
                cancel_event=getattr(self, "_image_cancel_event", None))
        except VideoExportCancelledError as exc:
            raise CancelledError() from exc
        total = len(jobs)
        bucket_key = build_source_frame_bucket_key(
            global_export_settings=global_export_settings_from_settings(jobs[0].settings if jobs else {})
        )
        cache_plan = create_frame_cache_plan(
            output_path,
            bucket_kind=SOURCE_FRAME_BUCKET_KIND,
            bucket_key=bucket_key,
            persistent=persistent,
        )
        self._gif_transient_cache_dir = None if persistent else cache_plan.cache_dir
        manifest = load_frame_manifest(cache_plan)
        cache_plan.frames_dir.mkdir(parents=True, exist_ok=True)

        frame_paths = [_cache_frame_output_path(cache_plan, index, suffix="png") for index in range(1, total + 1)]
        missing_jobs: list[VideoFrameJob] = []
        missing_targets: list[Path] = []
        missing_records: list[tuple[int, VideoFrameJob, str, str]] = []
        reuse_sources: dict[Path, Path] = {}
        reused_count = 0
        template_paths = dict(getattr(self, "template_paths", {}) or {})
        template_signature_state = build_template_signature_state(jobs, template_paths)
        exported_index = ExportedImageIndex()
        exported_records = exported_index.load()
        dirty_getter = getattr(self, "_dirty_photo_path_keys", None)
        dirty_keys = (
            set(dirty_getter([job.path for job in jobs]))
            if callable(dirty_getter)
            else set()
        )

        for index, job in enumerate(jobs, start=1):
            if index == 1 or index % 16 == 0:
                self._process_image_export_ui_events()
                self._check_image_export_cancelled()
            source_signature = path_signature(job.path)
            frame_signature = source_frame_signature_for_job(
                job,
                template_paths=template_paths,
                template_signature_state=template_signature_state,
            )
            reusable_path = None
            candidate = None
            if str(job.path.resolve(strict=False)).casefold() not in dirty_keys:
                candidate = exported_index.find(
                    exported_records, source=job.path, frame_signature=frame_signature,
                )
                reusable_path = reusable_frame_path(
                    cache_plan,
                    manifest,
                    index=index,
                    source_path=job.path,
                    source_signature=source_signature,
                    frame_signature=frame_signature,
                )
                if reusable_path is not None and not source_origin_matches(manifest, index, candidate):
                    reusable_path = None
            if reusable_path is not None:
                frame_paths[index - 1] = reusable_path
                reused_count += 1
                continue
            missing_jobs.append(job)
            target = frame_paths[index - 1]
            missing_targets.append(target)
            missing_records.append((index, job, source_signature, frame_signature))
            if candidate is not None:
                reuse_sources[target] = candidate

        _LOG.info("gif frame cache total=%s cached_frames=%s pending_frames=%s export_candidates=%s "
                  "persistent=%s cache=%s",
                  total, reused_count, len(missing_jobs), len(reuse_sources), persistent, cache_plan.cache_dir)
        self._gif_reused_frames = reused_count
        if reused_count > 0:
            self._set_image_export_progress(reused_count, total, label="GIF 复用帧", worker_count=0,
                                            fraction=.15 + .4 * reused_count / total)
            self._set_status(f"GIF 导出复用缓存帧 {reused_count}/{total}")

        if missing_jobs:
            used_sources: dict[Path, Path] = {}
            ok_paths, failed = self._export_render_jobs_to_images(
                missing_jobs, missing_targets, label="GIF 帧导出", fast_png=True,
                **({"reuse_sources": reuse_sources, "used_sources": used_sources} if reuse_sources else {}),
            )
            ok_path_set = {path.resolve(strict=False) for path in ok_paths}
            for index, job, source_signature, frame_signature in missing_records:
                frame_path = frame_paths[index - 1]
                if frame_path.resolve(strict=False) not in ok_path_set:
                    continue
                update_frame_manifest_record(
                    cache_plan,
                    manifest,
                    index=index,
                    source_path=job.path,
                    source_signature=source_signature,
                    frame_signature=frame_signature,
                    frame_path=frame_path,
                )
                set_source_origin(manifest, index, used_sources.get(frame_path))
            write_frame_manifest(cache_plan, manifest, metadata={"total": total})
            if failed:
                raise RuntimeError(self._format_gif_frame_failures(failed))
        else:
            write_frame_manifest(cache_plan, manifest, metadata={"total": total})
        return (frame_paths, cache_plan.frames_dir)

    def _export_all_as_gif(self, paths: list[Path]) -> None:
        remembered_dir = getattr(self, "_batch_export_last_output_dir", None)
        if not isinstance(remembered_dir, Path) or not remembered_dir.is_dir():
            remembered_dir = getattr(self, "_image_export_last_output_dir", None)
        if not isinstance(remembered_dir, Path) or not remembered_dir.is_dir():
            remembered_dir = paths[0].parent if paths else None

        default_output_path = self._default_gif_output_path(paths, remembered_dir)
        output_path_text, _ = QFileDialog.getSaveFileName(
            self,
            "导出 GIF",
            str(default_output_path),
            "GIF (*.gif);;All Files (*.*)",
        )
        if not output_path_text:
            return

        started_at = time.perf_counter()
        output_path = Path(output_path_text)
        gif_request = self.gif_export_panel.current_request()
        remembered_output_dir = output_path.parent.resolve(strict=False)
        self._batch_export_last_output_dir = remembered_output_dir
        self._save_batch_export_last_output_dir(remembered_output_dir)

        prepare_token = self._begin_image_export_progress(total=len(paths), label="GIF 导出", phase_text="准备中", worker_count=0)
        self._set_status(f"GIF 导出准备中: 0/{len(paths)}")

        def _on_prepare_progress(current: int, total: int) -> None:
            self._set_image_export_progress(current, total, label="GIF 导出", phase_text="准备中", worker_count=0,
                                            fraction=.03 * current / total)
            self._set_status(f"GIF 导出准备中: {current}/{total}")
            self._check_image_export_cancelled()

        frame_paths: list[Path] = []
        frame_output_dir: Path | None = None
        self._gif_transient_cache_dir = None
        try:
            jobs = self._build_export_render_jobs(
                paths,
                prefer_current_ui_for_current_path=True,
                progress_callback=_on_prepare_progress,
            )
            jobs_ready_at = time.perf_counter()
            frame_paths, frame_output_dir = self._ensure_gif_frame_cache(
                jobs,
                output_path=output_path,
                persistent=gif_request.keep_frame_images,
            )
            frames_ready_at = time.perf_counter()
            gif_paths = self._export_gif_from_frame_paths(
                frame_paths,
                output_path,
                fps=gif_request.fps,
                loop=gif_request.loop,
                scale_factors=gif_request.scale_factors,
                wechat_sticker=gif_request.wechat_sticker,
                repeat_fps=list(getattr(gif_request, "repeat_fps", None) or ()),
                repeat_reverse=list(getattr(gif_request, "repeat_reverse", None) or ()),
            )
            _LOG.info("gif export photos=%s prepare_s=%.3f render_cache_s=%.3f encode_s=%.3f output=%s",
                      len(paths), jobs_ready_at - started_at, frames_ready_at - jobs_ready_at,
                      time.perf_counter() - frames_ready_at, output_path)
        except Exception:
            self._reset_image_export_progress(expected_token=prepare_token)
            raise
        finally:
            if "jobs" in locals():
                self._close_render_job_sources(jobs)
            transient_cache_dir = getattr(self, "_gif_transient_cache_dir", None)
            self._gif_transient_cache_dir = None
            if not gif_request.keep_frame_images and isinstance(transient_cache_dir, Path):
                try:
                    shutil.rmtree(transient_cache_dir)
                except Exception:
                    pass
        elapsed = time.perf_counter() - started_at
        timing_text = self._format_image_export_timing_summary(max(1, len(frame_paths)), elapsed)
        gif_timing = build_gif_frame_timing(
            len(frame_paths), gif_request.fps, list(getattr(gif_request, "repeat_fps", None) or ()),
        )
        timing_text = f"{gif_timing.summary()} | {timing_text}"
        outputs_text = "，".join(path.name for path in gif_paths)
        self._clear_photo_export_dirty(paths)
        if gif_request.keep_frame_images and frame_output_dir is not None:
            self._set_status(f"GIF 导出完成: {outputs_text} | 帧目录 {frame_output_dir} | {timing_text}")
        else:
            self._set_status(f"GIF 导出完成: {outputs_text} | {timing_text}")

    def _format_gif_frame_failures(self, failed: list[str]) -> str:
        preview = "\n".join(failed[:8])
        if len(failed) > 8:
            preview += f"\n... 另有 {len(failed) - 8} 项失败"
        return f"单帧图片导出失败 {len(failed)} 项，已停止 GIF 合成。\n\n{preview}"

    def _export_gif_from_frame_paths(
        self,
        frame_paths: list[Path],
        output_path: Path,
        *,
        fps: float,
        loop: int,
        scale_factors: list[float],
        wechat_sticker: bool = False,
        repeat_fps: list[float] | None = None,
        repeat_reverse: list[bool] | None = None,
    ) -> list[Path]:
        variant_paths = build_gif_variant_output_paths(output_path.with_suffix(".gif"), scale_factors)
        total_outputs = 1 + len(variant_paths) + int(wechat_sticker)
        timing = build_gif_frame_timing(len(frame_paths), fps, repeat_fps or (), repeat_reverse or ())
        progress_token = (self._image_export_progress_token if getattr(self, "_image_export_is_busy", False)
                          else self._begin_image_export_progress(total=timing.encoded_frame_count,
                                                                 label="GIF 合成", phase_text="编码中"))
        try:
            options = GifExportOptions(
                output_path=output_path,
                fps=fps,
                loop=loop,
                repeat_fps=tuple(repeat_fps or ()),
                repeat_reverse=tuple(repeat_reverse or ()),
                scale_factors=tuple(scale_factors),
                wechat_sticker=wechat_sticker,
                background_color=self._gif_background_color_for_export(),
            )
            written_paths = self._run_gif_export_off_gui_thread(frame_paths, options, total_outputs)
            self._finish_image_export_progress(
                current=timing.encoded_frame_count,
                total=timing.encoded_frame_count,
                label="GIF 合成",
                token=progress_token,
            )
            return written_paths
        except Exception:
            self._reset_image_export_progress(expected_token=progress_token)
            raise

    def _run_blocking_task_off_gui_thread(
        self,
        func: Callable[..., Any],
        *args: Any,
        progress_handler: Callable[..., None] | None = None,
        **kwargs: Any,
    ) -> Any:
        """在单个后台线程执行耗时任务，GUI 线程按序应用进度并处理重绘。

        ``func`` 通过关键字参数 ``progress_callback`` 上报进度（任意位置参数），回调只入队；
        所有 Qt 控件更新都在 GUI 线程由 ``progress_handler`` 执行。与图片批量导出一致，
        等待期间仍处理重绘和正在导出时的取消操作。异常原样抛给调用方。
        """
        progress_queue: "queue.SimpleQueue[tuple[Any, ...]]" = queue.SimpleQueue()

        def _enqueue(*progress_args: Any) -> None:
            progress_queue.put(progress_args)

        def _drain_progress() -> None:
            while True:
                try:
                    progress_args = progress_queue.get_nowait()
                except queue.Empty:
                    return
                if progress_handler is not None:
                    progress_handler(*progress_args)

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="birdstamp-blocking-task") as executor:
            future = executor.submit(func, *args, progress_callback=_enqueue, **kwargs)
            while True:
                done, _pending = _wait_futures([future], timeout=0.03)
                _drain_progress()
                if done:
                    break
                self._process_image_export_ui_events()
        _drain_progress()
        return future.result()

    def _run_gif_export_off_gui_thread(self, frame_paths: list[Path], options, total_outputs: int) -> list[Path]:
        """GIF 编码（Pillow 编码期间释放 GIL）在后台线程执行，进度按序在 GUI 线程应用。"""
        return self._run_blocking_task_off_gui_thread(
            export_gif,
            frame_paths,
            options,
            progress_handler=lambda progress: self._on_gif_export_progress(progress, total_outputs),
            **({'cancelled': self._image_cancel_event.is_set} if getattr(self, '_image_cancel_event', None) else {}),
        )

    def _normalized_image_export_target(self, target: Path, *, default_suffix: str) -> Path:
        if target.suffix.lower() in {".png", ".jpg", ".jpeg"}:
            return target
        return target.with_suffix(f".{default_suffix}")

    def _remember_exported_images(
        self, jobs: list[VideoFrameJob], targets: list[Path], completed: list[Path],
    ) -> None:
        try:
            completed_set = {path.resolve(strict=False) for path in completed}
            template_paths = dict(getattr(self, "template_paths", {}) or {})
            template_state = build_template_signature_state(jobs, template_paths)
            entries = [
                (
                    job.path,
                    path_signature(job.path),
                    source_frame_signature_for_job(
                        job, template_paths=template_paths, template_signature_state=template_state,
                    ),
                    target,
                )
                for job, target in zip(jobs, targets)
                if target.resolve(strict=False) in completed_set
            ]
            ExportedImageIndex().add_many(entries)
        except Exception as exc:
            # An index failure must not turn a completed user image into a
            # reported export failure; later video/GIF exports can re-render.
            self._set_status(f"图片已导出，复用索引保存失败: {exc}")

    def _build_batch_image_targets(
        self,
        paths: list[Path],
        *,
        out_dir: Path,
        suffix: str,
    ) -> list[Path]:
        targets: list[Path] = []
        stem_counter: dict[str, int] = {}
        for path in paths:
            stem = f"{path.stem}__birdstamp"
            # Allocate portable names before starting parallel writes. Windows
            # and typical macOS volumes may identify differently-cased (or
            # canonically equivalent Unicode) names as the same destination.
            key = unicodedata.normalize("NFC", stem).casefold()
            count = stem_counter.get(key, 0)
            stem_counter[key] = count + 1
            file_name = f"{stem}.{suffix}" if count == 0 else f"{stem}_{count + 1}.{suffix}"
            targets.append(out_dir / file_name)
        return targets

    def _render_and_save_image_task(
        self,
        task: _ImageExportTask,
        *,
        template_paths: dict[str, Path],
        bird_box_cache: dict[str, tuple[float, float, float, float] | None],
        bird_box_lock: threading.Lock,
    ) -> Path:
        from birdstamp.export_snapshot import prepare_export_job
        self._check_image_export_cancelled()
        prepare_export_job(task.job)
        self._check_image_export_cancelled()
        if task.image_reuse is not None and task.image_reuse.reuse(
                task.job, task.target_path, template_paths, task.template_state):
            return task.target_path
        if task.fast_png and task.reuse_source is not None:
            if materialize_exported_image(
                task.reuse_source, task.target_path, original=task.job.path,
                xmp_snapshot=task.job.export_metadata.xmp,
            ):
                return task.target_path
            task.reuse_source = None
        rendered = render_video_frame(
            task.job,
            template_paths=template_paths,
            bird_box_cache=bird_box_cache,
            bird_box_lock=bird_box_lock,
        )
        try:
            self._check_image_export_cancelled()
            self._save_image(rendered, task.target_path, fast_png=task.fast_png, source_path=task.job.path,
                             xmp_snapshot=task.job.export_metadata.xmp)
        finally:
            try:
                rendered.close()
            except Exception:
                pass
        return task.target_path

    def _close_render_job_sources(self, jobs: list[VideoFrameJob]) -> None:
        for job in jobs:
            source_image = getattr(job, "source_image", None)
            if source_image is None:
                continue
            try:
                source_image.close()
            finally:
                job.source_image = None
                job.preview_overlay = None

    def _export_render_jobs_to_images(
        self,
        jobs: list[VideoFrameJob],
        targets: list[Path],
        *,
        label: str,
        fast_png: bool = False,
        reuse_sources: dict[Path, Path] | None = None,
        used_sources: dict[Path, Path] | None = None,
    ) -> tuple[list[Path], list[str]]:
        if len(jobs) != len(targets):
            raise ValueError("导出任务与目标路径数量不一致。")
        if not jobs:
            return ([], [])

        template_paths = dict(getattr(self, "template_paths", {}) or {})
        reuse = template_state = None
        if not fast_png:
            dirty_getter = getattr(self, "_dirty_photo_path_keys", None)
            dirty = set(dirty_getter([job.path for job in jobs])) if callable(dirty_getter) else set()
            reuse = ImageExportReuse(targets, dirty)
            template_state = build_template_signature_state(jobs, template_paths)
        tasks = [
            _ImageExportTask(
                job=job, target_path=target, fast_png=fast_png,
                reuse_source=(reuse_sources or {}).get(target),
                image_reuse=reuse, template_state=template_state,
            )
            for job, target in zip(jobs, targets)
        ]
        bird_box_cache: dict[str, tuple[float, float, float, float] | None] = {}
        bird_box_lock = threading.Lock()
        total = len(tasks)
        # 普通批量和 GIF 中间帧都是独立图片，按逻辑核心和可用内存计算同一份预算。
        worker_count = resolve_sequence_export_workers(
            0,
            total,
            max_frame_pixels=estimate_video_job_max_pixels(jobs),
        )
        ok_paths: list[Path] = []
        failed: list[str] = []
        owns_progress = not getattr(self, "_image_export_is_busy", False)
        if owns_progress:
            progress_token = self._begin_image_export_progress(total=total, label=label, worker_count=worker_count)
        reused = getattr(self, "_gif_reused_frames", 0) if fast_png else 0

        def report():
            done = reused + len(ok_paths)
            count = reused + total
            fraction = (.15 + .4 * done / count) if fast_png else (.05 + .94 * done / count)
            self._set_image_export_progress(done, count, label=label, worker_count=worker_count, fraction=fraction)

        report()
        self._set_status(f"{label}开始: 0/{total}，线程数 {worker_count}")
        try:
            # 线程池至少 3 个线程；按 worker_count 限制在途 action，实际并发即为内存预算值。
            pool = BrowserWorkPool(worker_count)
            pool.set_thumbnail_mode(False)
            try:
                task_iterator = iter(tasks)
                futures: dict[object, _ImageExportTask] = {}

                def _submit_tasks() -> None:
                    max_in_flight = max(1, worker_count)
                    while len(futures) < max_in_flight:
                        cancel = getattr(self, '_image_cancel_event', None)
                        if cancel is not None and cancel.is_set():
                            return
                        try:
                            task = next(task_iterator)
                        except StopIteration:
                            return
                        future = pool.submit_action(
                            _ImageExportAction(
                                self, task, template_paths, bird_box_cache, bird_box_lock,
                            ),
                            kind=WorkKind.METADATA,
                        )
                        futures[future] = task

                _submit_tasks()
                completed = 0
                while futures:
                    done, _ = _wait_futures(tuple(futures), timeout=0.03, return_when=FIRST_COMPLETED)
                    if not done:
                        self._process_image_export_ui_events()
                        continue
                    for future in done:
                        task = futures.pop(future)
                        try:
                            output = future.result()
                            ok_paths.append(output)
                            if used_sources is not None and task.reuse_source is not None:
                                used_sources[output] = task.reuse_source
                        except CancelledError:
                            continue
                        except Exception as exc:
                            failed.append(f"{task.job.path.name}: {exc}")
                        completed += 1
                        report()
                        self._set_status(f"{label}进行中: {completed}/{total}，线程数 {worker_count}")
                    _submit_tasks()
            finally:
                pool.shutdown()
            self._check_image_export_cancelled()
            if total == 1 and failed:
                raise RuntimeError(failed[0])
            if owns_progress:
                self._finish_image_export_progress(current=len(ok_paths), total=total, label=label, token=progress_token)
            return (ok_paths, failed)
        except Exception:
            if owns_progress:
                self._reset_image_export_progress(expected_token=progress_token)
            raise
        finally:
            self._close_render_job_sources(jobs)

    def _save_image(self, image: Image.Image, path: Path, *, fast_png: bool = False, source_path: Path,
                    xmp_snapshot: bytes | None = None) -> None:
        from birdstamp.export_metadata import save_export_image
        suffix = path.suffix.lower()
        if suffix == ".png":
            if fast_png:
                save_export_image(image, path, source_path=source_path, xmp_snapshot=xmp_snapshot, format="PNG", compress_level=1)
            else:
                save_export_image(image, path, source_path=source_path, xmp_snapshot=xmp_snapshot, format="PNG", optimize=True)
            return

        if suffix not in {".jpg", ".jpeg"}:
            raise ValueError(f"不支持的图片导出格式: {path.suffix}")
        save_export_image(image, path, source_path=source_path, xmp_snapshot=xmp_snapshot, format="JPEG", quality=92, optimize=True, progressive=True)
