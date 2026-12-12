"""成片分析与有界预览的磁盘缓存。仅由成片 worker 读写，不阻塞工作区保存。"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

from PyQt6.QtGui import QImage, QImageReader

from app_common.log import get_logger
from birdstamp.config import get_config_path
from birdstamp.export_stage.sequence_preview import SequencePreview, sequence_input_key
from birdstamp.export_stage.video_frame_job import VideoFrameJob
from birdstamp.image_dejitter.region_tracking_result import RegionTrackingResult
from birdstamp.image_dejitter.recognition import SubjectSettings
from birdstamp.image_dejitter.subject_local_tracker import LocalObservation
from birdstamp.image_dejitter.rigid_alignment import FrameAlignment, ALIGNMENT_MODE_KEY, normalize_alignment_mode
from . import editor_options
from .editor_utils import path_key
from .sequence_preview_frame import SequencePreviewFrame

CACHE_VERSION = 6
_log = get_logger('birdstamp.sequence_cache')


SHARP_FRAME_KEY = 'BirdStampSharpFrame'


def sharp_frame_key(sequence, path):
    # 磁盘目录和画幅相同仍可能拿错帧。将序列、照片及实际对齐参数一起标记在缓存 PNG 中。
    key = path_key(path)
    identity = (sequence.input_key, key, sequence.frame_crop_plan(key), sequence.canvas_box,
                sequence.alignments.get(key), sequence.output_size)
    return hashlib.sha256(repr(identity).encode('utf-8')).hexdigest()


def quick_frame_edge(count):
    """新建和恢复缓存共用同一上限，每张照片分配原图、成片各一份。"""
    budget = editor_options.DEJITTER_QUICK_CACHE_BYTES // (8 * max(1, count))
    return min(256, editor_options.DEJITTER_QUICK_MAX_EDGE, max(1, math.isqrt(budget)))


class SequencePreviewCache:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else get_config_path().parent / 'cache' / 'sequence_preview'

    def _folder(self, key):
        if len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('无效的成片缓存签名')
        return self.root / key

    @staticmethod
    def _save_image(image, path):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.png', delete=False) as stream:
                temporary = Path(stream.name)
            if not image.save(str(temporary), 'PNG'):
                raise OSError(f'无法写入成片缓存：{path}')
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def save(self, sequence, frames, *, cancelled=lambda: False):
        """先完整写临时桶，再发布 manifest；取消/失败不会发布半成品。"""
        if sequence.partial:
            return
        staging = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            folder = self._folder(sequence.input_key)
            staging = Path(tempfile.mkdtemp(prefix='.pending-', dir=self.root))
            records = []
            for index, (key, job) in enumerate(sequence.jobs.items()):
                if cancelled():
                    return
                frame = frames[key]
                self._save_image(frame.image, staging / f'quick-{index}.png')
                self._save_image(frame.source_image, staging / f'source-{index}.png')
                records.append(dict(path=str(job.path), settings=job.settings, raw_metadata=job.raw_metadata,
                                    source_size=sequence.source_sizes[key], pixel_box=sequence.pixel_boxes.get(key),
                                    alignment=asdict(sequence.alignments[key]) if key in sequence.alignments else None,
                                    subject_plan=asdict(sequence.subject_plans[key]) if key in sequence.subject_plans else None,
                                    relay=sequence.relay_segments.get(key),
                                    tracking=asdict(sequence.tracking[key])))
            document = dict(version=CACHE_VERSION, input_key=sequence.input_key,
                            output_size=sequence.output_size, signatures=sequence.signatures, frames=records,
                            bird_boxes=list(sequence.bird_boxes.items()),canvas_box=sequence.canvas_box,
                            intersection_box=sequence.intersection_box, union_box=sequence.union_box)
            (staging / 'manifest.json').write_text(json.dumps(document, ensure_ascii=False, default=str), encoding='utf-8')
            if cancelled() or not sequence.files_current():
                return
            # 无 manifest 的桶仅可能是早先失败的缓存，不含用户输出。
            if folder.exists():
                shutil.rmtree(folder)
            os.replace(staging, folder)
            staging = None
            self.prune(keep=folder)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _log.warning('成片分析缓存写入失败，保留内存结果：%s', exc)
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _read_image(path, budget, *, max_edge=None):
        reader = QImageReader(str(path))
        size = reader.size()
        if (not size.isValid() or size.width()*size.height()*4 > budget
                or (max_edge is not None and max(size.width(), size.height()) > max_edge)):
            raise ValueError('成片缓存图像尺寸无效或超过预算')
        image = reader.read()
        if image.isNull() or image.sizeInBytes() > budget:
            raise ValueError('成片缓存图像损坏')
        return image.convertToFormat(QImage.Format.Format_RGB888)

    def load(self, seeds, *, cancelled=lambda: False):
        try:
            key = sequence_input_key(seeds)
            folder = self._folder(key)
            manifest = folder / 'manifest.json'
            if not manifest.exists():
                return None
            if manifest.stat().st_size > 64*1024*1024:
                raise ValueError('成片缓存清单过大')
            raw = json.loads(manifest.read_text(encoding='utf-8'))
            # 格式版本只控制几何字段的兼容。分析版本、文件、设置仍须匹配当前签名。
            version = raw['version']
            if type(version) is not int or version not in (2, 3, 4, 5, CACHE_VERSION) or raw['input_key'] != key:
                return None
            records = raw['frames']
            if [path_key(seed.path) for seed in seeds] != [path_key(Path(r['path'])) for r in records]:
                return None
            signatures = tuple((path, tuple(sig) if sig is not None else None) for path, sig in raw['signatures'])
            sequence = SequencePreview(key, {}, signatures, output_size=tuple(raw['output_size']))
            sequence.canvas_box = tuple(raw.get('canvas_box') or ())
            rigid = (normalize_alignment_mode(seeds[0].settings.get(ALIGNMENT_MODE_KEY)) == 'rigid'
                     and SubjectSettings.from_settings(seeds[0].settings).method != 'subject_local')
            if bool(sequence.canvas_box) != rigid:
                raise ValueError('成片缓存缺少对应的对齐几何')
            if sequence.canvas_box and (len(sequence.canvas_box) != 4 or
                    any(type(v) is not int for v in sequence.canvas_box) or
                    (sequence.canvas_box[2]-sequence.canvas_box[0],sequence.canvas_box[3]-sequence.canvas_box[1]) != sequence.output_size):
                raise ValueError('成片缓存画布无效')
            # 编辑器以字符串签名为键，未检测到鸟的 None 也是有效的缓存结果。
            for signature, box in raw.get('bird_boxes', []):
                if not isinstance(signature, str) or (box is not None and len(box) != 4):
                    raise ValueError('成片缓存鸟体框无效')
                sequence.bird_boxes[signature] = tuple(box) if box is not None else None
            frames = {}
            budget = editor_options.DEJITTER_QUICK_CACHE_BYTES
            edge = quick_frame_edge(len(records))
            for index, record in enumerate(records):
                if cancelled():
                    return None
                path = Path(record['path'])
                frame_key = path_key(path)
                size = tuple(record['source_size'])
                box = tuple(record['pixel_box']) if record['pixel_box'] is not None else None
                raw_alignment = record.get('alignment')
                if (raw_alignment is not None) != rigid:
                    raise ValueError('成片缓存对齐方式不一致')
                alignment = None
                if raw_alignment is not None:
                    alignment = FrameAlignment(**{**raw_alignment,
                        'source_to_reference':tuple(raw_alignment['source_to_reference']),
                        'region_indices':tuple(raw_alignment['region_indices'])})
                    if not sequence.canvas_box or alignment.source_pixel_box(sequence.canvas_box) != box:
                        raise ValueError('成片缓存变换与画布不一致')
                    sequence.alignments[frame_key] = alignment
                if (len(size) != 2 or min(size) <= 0 or min(sequence.output_size) <= 0 or
                        (box is None and alignment is None) or (box is not None and
                        (len(box) != 4 or (box[2]-box[0], box[3]-box[1]) != sequence.output_size))):
                    raise ValueError('成片缓存几何无效')
                tracking = record['tracking']
                result = RegionTrackingResult(
                    tuple(tuple(b) if b is not None else None for b in tracking['boxes']),
                    tuple(tracking['signature']) if tracking['signature'] else None,
                    tracking['error'], tuple(tracking['scores']), tuple(tracking['reasons']),
                    tuple(tuple(b) for b in tracking['predicted_boxes']), tuple(tracking.get('manual_indices', ())),
                    observation=LocalObservation(**tracking['observation']) if tracking.get('observation') else None)
                image = self._read_image(folder / f'quick-{index}.png', budget, max_edge=edge)
                budget -= image.sizeInBytes()
                source = self._read_image(folder / f'source-{index}.png', budget, max_edge=edge)
                budget -= source.sizeInBytes()
                sequence.jobs[frame_key] = VideoFrameJob(path, record['settings'], record['raw_metadata'], {})
                sequence.source_sizes[frame_key] = size
                if box is not None:
                    sequence.pixel_boxes[frame_key] = box
                sequence.tracking[frame_key] = result
                relay = record.get('relay')
                if relay is not None:
                    # 接力段诊断框按接力选区编号；没有接力的旧缓存不含此字段。
                    anchor, relay_boxes = relay
                    relay_boxes = tuple(tuple(float(v) for v in box) for box in relay_boxes)
                    if not isinstance(anchor, str) or len(relay_boxes) != len(result.boxes):
                        raise ValueError('成片缓存接力选区无效')
                    sequence.relay_segments[frame_key] = (anchor, relay_boxes)
                if record.get("subject_plan"):
                    from birdstamp.export_stage.subject_sequence import SubjectFramePlan
                    sequence.subject_plans[frame_key] = SubjectFramePlan(**record["subject_plan"])
                frames[frame_key] = SequencePreviewFrame(path, image, size, sequence.output_size,
                                                        sequence.frame_crop_plan(frame_key), source,alignment,sequence.canvas_box)
            if not sequence.files_current() or sequence_input_key(sequence.jobs.values()) != key:
                return None
            if version == 2:
                # Geometry-only upgrade in the owned worker; no photo decode/matching.
                from birdstamp.export_stage.sequence_intersection import compute_intersection_box
                sequence.intersection_box = compute_intersection_box(sequence, cancelled=cancelled)
            else:
                box = raw['intersection_box']
                if box is not None:
                    if (len(box) != 4 or any(type(v) is not int for v in box) or
                            not (0 <= box[0] < box[2] <= sequence.output_size[0] and
                                 0 <= box[1] < box[3] <= sequence.output_size[1])):
                        raise ValueError('成片缓存最大交集范围无效')
                    sequence.intersection_box = tuple(box)
            # 完整范围只需四角几何；旧缓存可直接补算，新缓存同时核验坐标。
            from birdstamp.export_stage.sequence_intersection import compute_union_box
            sequence.union_box = compute_union_box(sequence, cancelled=cancelled)
            if version >= 4 and raw.get('union_box') != list(sequence.union_box):
                raise ValueError('成片缓存完整范围与对齐几何不一致')
            os.utime(folder, None)
            return sequence, frames
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            _log.warning('成片缓存不可用，需要重新分析：%s', exc)
            return None

    def _sharp_path(self, sequence, path):
        name = hashlib.sha256(path_key(path).encode('utf-8')).hexdigest()
        return self._folder(sequence.input_key) / f'sharp-{name}.png'

    def save_sharp(self, sequence, frame):
        if sequence.partial:
            return
        if frame.image.sizeInBytes() > editor_options.DEJITTER_PREVIEW_CACHE_BYTES:
            return
        try:
            path = self._sharp_path(sequence, frame.path)
            if not (path.parent / 'manifest.json').is_file():
                return
            self._save_image(frame.image, path)
            self.prune(keep=path.parent)
        except (OSError, ValueError) as exc:
            _log.warning('清晰成片缓存写入失败：%s', exc)

    def load_sharp(self, sequence, path):
        if sequence.partial:
            return None
        try:
            image_path = self._sharp_path(sequence, path)
            if not image_path.exists():
                return None
            image = self._read_image(image_path, editor_options.DEJITTER_PREVIEW_CACHE_BYTES)
            if ((image.width(), image.height()) != sequence.output_size
                    or image.text(SHARP_FRAME_KEY) != sharp_frame_key(sequence, path)):
                return None
            os.utime(image_path, None)
            key = path_key(path)
            size = sequence.source_sizes[key]
            return SequencePreviewFrame(path, image, size, sequence.output_size,
                                        sequence.frame_crop_plan(key),alignment=sequence.alignments.get(key),canvas_box=sequence.canvas_box)
        except (OSError, ValueError, KeyError):
            return None

    def prune(self, *, keep):
        # 优先淘汰旧清晰帧，再淘汰旧分析桶；当前整组快速预览始终保留。
        sharp = sorted(self.root.glob('*/sharp-*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
        used = 0
        for path in sharp:
            used += path.stat().st_size
            if used > editor_options.DEJITTER_DISK_CACHE_BYTES // 2:
                path.unlink(missing_ok=True)
        folders = sorted((p for p in self.root.iterdir() if p.is_dir() and not p.name.startswith('.')),
                         key=lambda p: (p == keep, p.stat().st_mtime), reverse=True)
        used = 0
        for index, folder in enumerate(folders):
            used += sum(p.stat().st_size for p in folder.iterdir() if p.is_file())
            if folder != keep and (index >= 8 or used > editor_options.DEJITTER_DISK_CACHE_BYTES):
                shutil.rmtree(folder)
