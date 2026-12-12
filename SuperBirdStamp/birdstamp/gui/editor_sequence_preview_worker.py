from __future__ import annotations

import threading

from .editor_utils import path_key

from PIL import Image
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QImage

from birdstamp.export_stage.sequence_preview import prepare_sequence_preview, render_sequence_preview_frame
from birdstamp.export_stage.sequence_photo_error import SequencePhotoError, sequence_photo_errors
from .sequence_preview_cache import SHARP_FRAME_KEY, quick_frame_edge, sharp_frame_key
from birdstamp.image_dejitter.sequence_geometry import render_aligned_thumbnail
from birdstamp.image_dejitter.rigid_alignment import render_alignment
from .sequence_preview_frame import SequencePreviewFrame


class EditorSequencePreviewWorker(QThread):
    ready = pyqtSignal(int, object, object)
    quick_ready = pyqtSignal(int, object, object)
    diagnostics = pyqtSignal(int, object)
    progress = pyqtSignal(int, str)
    progress_counts = pyqtSignal(int, int, int, str)
    failed = pyqtSignal(int, str)

    def __init__(self, *, token, path, seeds=(), template_paths=None, sequence=None, bird_boxes=None, restore_only=False, cache=None,
                 tracking_cache=None, parent=None):
        super().__init__(parent)
        # 逐照片跟踪缓存由编辑器持有、跨任务复用；本线程只读写，不负责释放。
        self.tracking_cache = tracking_cache
        self.token, self.path = token, path
        self.seeds, self.template_paths = tuple(seeds), dict(template_paths or {})
        self.sequence, self.bird_boxes = sequence, dict(bird_boxes or {})
        self.cancel_event = threading.Event()
        self.restore_only = restore_only
        self.cache = cache
        self.failure_path = None
        self.failure_reference = None
        self.failure_stage = ''

    def cancel(self):
        self.cancel_event.set()
        self.requestInterruption()

    def run(self):
        sources = {}
        sources_lock = threading.Lock()
        edge = quick_frame_edge(len(self.seeds))

        def capture(path, image):
            # 各 action 并行缩小独占原图；只在交接有界小图时锁住字典。
            with image.copy() as small:
                small.thumbnail((edge, edge), Image.Resampling.BILINEAR)
                preview = small.convert('RGB')
            if self.tracking_cache is not None:
                self.tracking_cache.put_thumbnail(path, edge, preview)
            with sources_lock:
                old = sources.get(path_key(path))
                sources[path_key(path)] = preview
                if old is not None:
                    old.close()

        def report_counts(current, total, stage):
            # 停留升级清晰帧不重置已完成的整组分析进度。
            if self.sequence is None and not self.cancel_event.is_set():
                self.progress_counts.emit(self.token, current, total, stage)

        try:
            sequence = self.sequence
            if sequence is None:
                report_counts(0, 0, '读取成片缓存')
                cached = self.cache.load(self.seeds, cancelled=self.cancel_event.is_set) if self.cache else None
                if cached is not None:
                    sequence, frames = cached
                    if not self.cancel_event.is_set():
                        self.quick_ready.emit(self.token, sequence, frames)
                elif self.restore_only:
                    raise ValueError('已有成片缓存缺失或已失效，请重新分析。')
            sequence = sequence or prepare_sequence_preview(
                self.seeds, self.template_paths, cancel_event=self.cancel_event,
                progress=lambda text: self.progress.emit(self.token, text), bird_boxes=self.bird_boxes,
                preview_source=capture, allow_partial=True,
                progress_counts=report_counts,
                tracking_ready=lambda key, tracking, signatures: self.diagnostics.emit(
                    self.token, (key, tracking, signatures)),
                tracking_cache=self.tracking_cache,
            )
            if self.cancel_event.is_set():
                return
            if sources:
                frames = {}
                report_counts(0, len(sequence.jobs), '生成快速预览')
                for index, (key, job) in enumerate(sequence.jobs.items(), 1):
                    if self.cancel_event.is_set():
                        return
                    with sequence_photo_errors(job.path), self._source_thumbnail(sources, key, job.path, edge) as small:
                        width, height = sequence.source_sizes[key]
                        alignment = sequence.alignments.get(key)
                        rendered = (render_alignment(small,(width,height),alignment,sequence.canvas_box,max_edge=edge)
                                    if alignment else render_aligned_thumbnail(small,(width,height),sequence.pixel_boxes[key],edge))
                        with rendered as aligned:
                            frames[key] = SequencePreviewFrame(
                                job.path, pil_qimage(aligned), (width,height), sequence.output_size,
                                sequence.frame_crop_plan(key), pil_qimage(small),alignment,sequence.canvas_box)
                    report_counts(index, len(sequence.jobs), '生成快速预览')
                if not self.cancel_event.is_set():
                    if self.cache and not sequence.partial:
                        self.progress.emit(self.token, '保存成片分析与快速预览缓存…')
                        report_counts(0, 0, '保存预览缓存')
                        self.cache.save(sequence, frames, cancelled=self.cancel_event.is_set)
                    if not self.cancel_event.is_set():
                        self.quick_ready.emit(self.token, sequence, frames)
            if sequence.partial and self.sequence is None:
                raise sequence.failure
            if self.cancel_event.is_set():
                return
            cached_frame = self.cache.load_sharp(sequence, self.path) if self.cache else None
            if cached_frame is not None:
                if not self.cancel_event.is_set() and sequence.files_current():
                    self.ready.emit(self.token, sequence, cached_frame)
                return
            self.progress.emit(self.token, '生成当前照片成片预览…')
            report_counts(0, 0, '生成清晰预览')
            context = render_sequence_preview_frame(sequence, self.path)
            with sequence_photo_errors(self.path), context.image as image:
                output_size = image.size
                rgb = image.convert('RGB')
                try:
                    qimage = QImage(rgb.tobytes(), rgb.width, rgb.height, rgb.width * 3,
                                    QImage.Format.Format_RGB888).copy()
                finally:
                    if rgb is not image:
                        rgb.close()
            qimage.setText(SHARP_FRAME_KEY, sharp_frame_key(sequence, self.path))
            frame = SequencePreviewFrame(self.path, qimage, context.source_size, output_size, context.crop_plan,
                                         alignment=sequence.alignments.get(path_key(self.path)),canvas_box=sequence.canvas_box)
            if not self.cancel_event.is_set():
                if self.cache:
                    self.cache.save_sharp(sequence, frame)
                if not self.cancel_event.is_set():
                    self.ready.emit(self.token, sequence, frame)
        except Exception as exc:
            if not self.cancel_event.is_set():
                if isinstance(exc, SequencePhotoError):
                    self.failure_path = exc.failed_path
                    self.failure_reference = exc.reference_path
                    self.failure_stage = exc.stage or '生成成片预览'
                    if self.failure_reference is None and sequence is not None:
                        segment = sequence.relay_segments.get(path_key(exc.failed_path))
                        self.failure_reference = segment[0] if segment else None
                    if self.failure_reference is None and self.seeds:
                        self.failure_reference = self.seeds[0].settings.get('dejitter_reference_source')
                self.failed.emit(self.token, str(exc))
        finally:
            for image in sources.values():
                image.close()

    def _source_thumbnail(self, sources, key, path, edge):
        """跟踪时顺带缩小的原图；复用缓存跳过解码的照片取缓存小图，缺失时只解码有界预览。"""
        small = sources.pop(key, None)
        if small is None and self.tracking_cache is not None:
            small = self.tracking_cache.thumbnail(path, edge)
        if small is None:
            from birdstamp.decoders.image_decoder import decode_image_for_preview
            with decode_image_for_preview(path, max_long_edge=edge) as image:
                small = image.convert('RGB')
            if self.tracking_cache is not None:
                self.tracking_cache.put_thumbnail(path, edge, small)
        return small


def pil_qimage(image):
    return QImage(image.tobytes(), image.width, image.height, image.width * 3,
                  QImage.Format.Format_RGB888).copy()


class EditorSequenceExportWorker(QThread):
    completed = pyqtSignal(int, str)
    progress = pyqtSignal(int, str)
    progress_counts = pyqtSignal(int, int, int, str)
    failed = pyqtSignal(int, str)

    def __init__(self, *, token, sequence, destination, output_format, intersection_only=False,
                 sharp_frames=None, cache=None, parent=None):
        super().__init__(parent)
        self.token, self.sequence = token, sequence
        self.destination, self.output_format = destination, output_format
        self.intersection_only = intersection_only
        self.cancel_event = threading.Event()
        self.exported_paths = ()
        # 清晰帧为只读 QImage，保留快照引用，绝不借用快速帧或带画布辅助线的截图。
        self.sharp_frames = dict(sharp_frames or {})
        self.cache = cache

    def _load_export_preview(self, path):
        key = path_key(path)
        frame = self.sharp_frames.get(key)
        if frame is None and self.cache:
            frame = self.cache.load_sharp(self.sequence, path)
        if (frame is None or frame.path != path or frame.output_size != self.sequence.output_size
                or frame.source_size != self.sequence.source_sizes[key]
                or frame.crop_plan != self.sequence.frame_crop_plan(key)
                or frame.canvas_box != self.sequence.canvas_box
                or frame.alignment != self.sequence.alignments.get(key)):
            return None
        image = frame.image
        if (image.isNull() or (image.width(), image.height()) != self.sequence.output_size
                or image.text(SHARP_FRAME_KEY) != sharp_frame_key(self.sequence, path)):
            return None
        rgb = image.convertToFormat(QImage.Format.Format_RGB888)
        # Qt 每行按 4 字节对齐，奇数宽度也必须按真实步长复制。
        return Image.frombytes('RGB', frame.output_size, rgb.constBits().asstring(rgb.sizeInBytes()),
                               'raw', 'RGB', rgb.bytesPerLine(), 1)

    def cancel(self):
        self.cancel_event.set()
        self.requestInterruption()

    def run(self):
        from birdstamp.export_stage.sequence_export import export_aligned_sequence, sequence_export_targets
        try:
            folder = export_aligned_sequence(
                self.sequence, self.destination, output_format=self.output_format,
                intersection_only=self.intersection_only, preview_loader=self._load_export_preview,
                cancel_event=self.cancel_event,
                progress=lambda text: self.progress.emit(self.token, text),
                progress_counts=lambda current, total, stage: self.progress_counts.emit(
                    self.token, current, total, stage),
            )
            self.exported_paths = sequence_export_targets(
                (job.path for job in self.sequence.jobs.values()), folder, self.output_format)
            self.completed.emit(self.token, str(folder))
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.failed.emit(self.token, str(exc))
