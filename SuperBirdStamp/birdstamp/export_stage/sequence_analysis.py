"""固定参考模板的有界并行跟踪；第二轮只读取第一轮的邻帧证据。"""
from concurrent.futures import FIRST_COMPLETED, wait
from dataclasses import replace
import threading
from time import monotonic

from app_common.file_browser._work_action import WorkerAction
from app_common.file_browser._work_pool import BrowserWorkPool
from app_common.file_browser._work_policy import WorkKind
from app_common.log import get_logger
from birdstamp.decoders.image_decoder import decode_image
from birdstamp.gui.editor_utils import path_key
from birdstamp.image_dejitter.region_tracking_result import RegionTrackingResult, image_file_signature
from birdstamp.image_dejitter.manual_region_matches import MANUAL_MATCHES_KEY, valid_manual_boxes, apply_manual_boxes
from birdstamp.image_dejitter.region_consensus import resolve_tracking_consensus
from .core import estimate_video_job_max_pixels, resolve_video_render_workers
from .sequence_photo_error import SequencePhotoError, sequence_photo_errors
from .video_export_cancelled_error import VideoExportCancelledError

_LOG = get_logger('sequence_analysis')


class SequenceAnalysisAction(WorkerAction):
    """一张照片的跟踪或遮挡核验；共享参考模板只读，原图由 action 独占。"""

    def __init__(self, path, tracker, *, cancelled, preview_source=None, recovery=None, manual_boxes=(), cache_key=None):
        super().__init__(cancelled=cancelled)
        self.path, self.tracker = path, tracker
        self.preview_source, self.recovery = preview_source, recovery
        self.manual_boxes = manual_boxes
        self.cache_key = cache_key

    def execute(self):
        if self.is_cancelled():
            raise VideoExportCancelledError('已取消去抖动分析。')
        with decode_image(self.path, decoder='auto') as image:
            if self.recovery is None:
                result = (RegionTrackingResult((None,) * len(self.manual_boxes))
                          if self.manual_boxes and all(box is not None for box in self.manual_boxes)
                          else (self.tracker.track_cached(self.path, image, cancelled=self.is_cancelled)
                                if hasattr(self.tracker, "track_cached") else self.tracker.track(image, cancelled=self.is_cancelled)))
                if self.preview_source is not None and not self.is_cancelled():
                    self.preview_source(self.path, image)
            else:
                result = self.tracker.recover(image, *self.recovery, cancelled=self.is_cancelled)
            if any(box is not None for box in self.manual_boxes):
                if hasattr(self.tracker, "resolve_manual"):
                    result = self.tracker.resolve_manual(result, self.manual_boxes, image.size)
                else:
                    result = resolve_tracking_consensus(self.tracker.regions, apply_manual_boxes(result, self.manual_boxes),
                                                        image.size, self.tracker.reference_size)
            if self.is_cancelled():
                raise VideoExportCancelledError('已取消去抖动分析。')
            return (path_key(self.path), replace(result, signature=image_file_signature(self.path)), image.size)


def analyze_sequence_frames(jobs, tracker, reference, *, cancel_event, preview_source=None,
                            progress=lambda message: None,
                            progress_counts=lambda current, total, stage: None, analysis_workers=0,
                            photo_errors=None, segment_trackers=None, tracking_cache=None):
    """preview_source 在池线程调用；传入 photo_errors 可保留失败前已派发的结果。

    segment_trackers 把接力段照片映射到 (接力跟踪器, 接力参考图路径)；其余照片匹配原参考图。
    tracking_cache（SequenceTrackingCache）命中的照片不再解码、跟踪，也不调用 preview_source。
    """
    keys = tuple(path_key(job.path) for job in jobs)
    positions = {key: index for index, key in enumerate(keys)}
    failure_index = len(keys)
    tracking, sizes = {}, {}
    definitions = dict(segment_trackers or {})

    def definition(key):
        return definitions.get(key, (tracker, reference))

    manual_boxes = {}
    for job in jobs:
        owner, source = definition(path_key(job.path))
        manual_boxes[path_key(job.path)] = valid_manual_boxes(job.settings.get(MANUAL_MATCHES_KEY),
                                                              job.path, source, owner.regions)
    identities = {key: (owner, source) for key, (owner, source) in
                  ((key, definition(key)) for key in keys) if path_key(source) == key}
    for key, (owner, source) in identities.items():
        tracking[key] = RegionTrackingResult(owner.regions, signature=image_file_signature(source))
        sizes[key] = owner.reference_size
    cache_keys, reused = {}, 0
    if tracking_cache is not None:
        from .sequence_tracking_cache import tracking_key
        for job in jobs:
            key = path_key(job.path)
            owner, source = definition(key)
            if key in identities:
                # 参考图本身的结果固定；给出标识键，使其邻帧的遮挡核验也能复用。
                signature = image_file_signature(source)
                cache_keys[key] = ('identity', signature, tuple(owner.regions)) if signature else None
                continue
            if getattr(owner, 'options', None) is None:
                continue
            cache_keys[key] = tracking_key(job.path, source, owner.regions, owner.options, manual_boxes[key])
            hit = tracking_cache.get(cache_keys[key])
            if hit is not None:
                tracking[key], sizes[key] = hit
                reused += 1
    # 分析另有 FFT 临时数组；尺寸缺失/小图也至少按 2400 万像素估算预算。
    max_pixels = max(24_000_000, estimate_video_job_max_pixels(jobs),
                     tracker.reference_size[0] * tracker.reference_size[1])
    workers = resolve_video_render_workers(analysis_workers, len(jobs), max_frame_pixels=max_pixels)
    stopped = threading.Event()

    def cancelled():
        return stopped.is_set() or cancel_event.is_set()

    def check():
        if cancelled():
            raise VideoExportCancelledError('已取消去抖动分析。')

    check()
    started = monotonic()
    pool = BrowserWorkPool(workers)
    pool.set_thumbnail_mode(False)

    def run_phase(actions, stage, total, completed=0):
        nonlocal failure_index
        actions = iter(actions)
        pending = {}

        def report():
            progress_counts(completed, total, stage)
            progress(f'{stage} {completed}/{total} · 最多 {workers} 张并行')

        def refill():
            check()
            while len(pending) < workers:
                action = next(actions, None)
                if action is None:
                    break
                if positions[path_key(action.path)] >= failure_index:
                    break
                pending[pool.submit_action(action, kind=WorkKind.METADATA)] = action

        report()
        refill()
        while pending:
            check()
            done, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
            for future in done:
                action = pending.pop(future)
                path = action.path
                try:
                    with sequence_photo_errors(path, reference_path=definition(path_key(path))[1], stage=stage):
                        key, result, size = future.result()
                except SequencePhotoError as exc:
                    check()
                    if photo_errors is None:
                        raise
                    key = path_key(path)
                    photo_errors[key] = exc
                    failure_index = min(failure_index, positions[key])
                    # 不再提交失败帧之后的任务；已派发的前序帧必须等到真实完成。
                    continue
                tracking[key], sizes[key] = result, size
                if tracking_cache is not None and action.cache_key is not None:
                    tracking_cache.put(action.cache_key, result, size)
                completed += 1
                report()
            refill()

    try:
        _LOG.info('sequence analysis start photos=%s workers=%s', len(jobs), workers)
        actions = (SequenceAnalysisAction(job.path, definition(path_key(job.path))[0], cancelled=cancelled,
                                           preview_source=preview_source, manual_boxes=manual_boxes[path_key(job.path)],
                                           cache_key=cache_keys.get(path_key(job.path)))
                   for job in jobs if path_key(job.path) not in identities and path_key(job.path) not in tracking)
        # 复用的照片计入进度；分析从第一张需要重算的照片开始实际解码。
        run_phase(actions, f'对齐照片（复用 {reused} 张）' if reused else '对齐照片', len(jobs), len(tracking))
        # 用列表顺序恢复字典；完成顺序不能改变邻帧或最终输出的语义。
        tracking = {key: tracking[key] for key in keys if key in tracking}
        sizes = {key: sizes[key] for key in keys if key in sizes}
        first_pass = dict(tracking)
        recovery_actions = []
        for index in range(1, min(failure_index, len(jobs) - 1)):
            check()
            if any(key not in first_pass for key in keys[index - 1:index + 2]):
                continue
            owner = definition(keys[index])[0]
            # 邻帧证据只在同一组选区内有效；接力段边界两侧的编号含义不同。
            if (not getattr(owner, 'supports_recovery', True)
                    or any(definition(key)[0] is not owner for key in (keys[index - 1], keys[index + 1]))):
                continue
            result = first_pass[keys[index]]
            if result.matched_count == len(owner.regions):
                continue
            previous, following = first_pass[keys[index - 1]], first_pass[keys[index + 1]]
            if any(box is None and previous.boxes[i] is not None and following.boxes[i] is not None
                   for i, box in enumerate(result.boxes)):
                # 核验结果只取决于本张与前后两张的首轮输入；三者都可缓存时一起作键。
                around = tuple(cache_keys.get(k) for k in keys[index - 1:index + 2])
                recovery_key = ('recover', *around) if all(around) else None
                hit = tracking_cache.get(recovery_key) if tracking_cache is not None else None
                if hit is not None:
                    tracking[keys[index]], sizes[keys[index]] = hit
                    continue
                recovery_actions.append(SequenceAnalysisAction(
                    jobs[index].path, owner, cancelled=cancelled, recovery=(result, previous, following),
                    manual_boxes=manual_boxes[keys[index]], cache_key=recovery_key))
        if recovery_actions:
            run_phase(recovery_actions, '核验遮挡', len(recovery_actions))
        check()
        _LOG.info('sequence analysis complete photos=%s tracked=%s reused=%s read_errors=%s recovery=%s workers=%s elapsed_s=%.3f',
                  len(jobs), len(tracking), reused, len(photo_errors or {}), len(recovery_actions), workers,
                  monotonic() - started)
        return tracking, sizes
    except BaseException as exc:
        stopped.set()
        _LOG.warning('sequence analysis stopped photos=%s workers=%s elapsed_s=%.3f error=%s',
                     len(jobs), workers, monotonic() - started, exc)
        if cancel_event.is_set() and isinstance(exc, Exception):
            raise VideoExportCancelledError('已取消去抖动分析。') from exc
        raise
    finally:
        # 调用线程拥有线程池；等待 action 完成后，GUI worker 才能释放小图缓存。
        pool.shutdown()
