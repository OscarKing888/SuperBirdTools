"""只读取本机已有的分割模型，在实际显影像素坐标中生成软蒙版。"""
from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path

import numpy as np

from .types import DenoiseCancelled, check_cancelled

_LOG = logging.getLogger(__name__)
_REFINER = "sam2.1_b.pt"


@dataclass(frozen=True)
class BirdMask:
    alpha: np.ndarray | None
    count: int
    note: str
    focus: tuple[float, float] | None = None
    features: tuple[tuple[int, int, int], ...] = ()


def installed_models(refine):
    from bird_sharpness.models import KEYPOINT_MODEL_NAME, SEG_MODEL_NAMES, find_model

    return (find_model(SEG_MODEL_NAMES), find_model((_REFINER,)) if refine else None,
            find_model((KEYPOINT_MODEL_NAME,)))


def _rgb8(pixels, long_edge):
    import cv2
    h, w = pixels.shape[:2]
    scale = min(1., long_edge / max(h, w))
    small = cv2.resize(pixels, (max(1, round(w * scale)), max(1, round(h * scale))),
                       interpolation=cv2.INTER_AREA) if scale < 1 else pixels
    if small.dtype == np.uint16:
        return (small >> 8).astype(np.uint8)
    if small.dtype == np.uint8:
        return np.ascontiguousarray(small)
    return np.clip(np.rint(small * 255), 0, 255).astype(np.uint8)


def _head_regions(model, pixels, birds, small_shape, stop):
    """原片局部及其镜像须同时支持同一位置。最多细查八只，避免大鸟群拖慢预览。"""
    from bird_sharpness.analyzer import locate_head

    h, w = pixels.shape[:2]
    sy, sx = h / small_shape[0], w / small_shape[1]
    regions = []
    for bird in birds[:8]:
        check_cancelled(stop)
        x1, y1, x2, y2 = np.array(bird.box) * [sx, sy, sx, sy]
        size = max(x2 - x1, y2 - y1)
        if size < 96:
            continue
        pad = size * .08
        left, top = max(0, round(x1 - pad)), max(0, round(y1 - pad))
        right, bottom = min(w, round(x2 + pad)), min(h, round(y2 + pad))
        roi = _rgb8(pixels[top:bottom, left:right], 768)
        scale = np.array([(right - left) / roi.shape[1], (bottom - top) / roi.shape[0]])
        head = locate_head(model, roi, size / scale[0])
        if head is None or head.eye_visibility < .8 or head.eye_gap is None or head.eye_gap > .045:
            continue
        # 使用窄于清晰度测量的范围，只提高眼、喙邻域内有结构的纹理权重。
        points = [head.eye]
        if head.beak_usable and head.vis[2] >= .50 and head.beak_gap is not None and head.beak_gap <= .09:
            points.append(head.pts[2])
        for point in points:
            x, y = point * scale + [left, top]
            if x1 <= x < x2 and y1 <= y < y2:
                regions.append((round(x), round(y), max(8, round(size * .08))))
    return regions


def _detections(rgb, path, stop, pixels, keypoint):
    import cv2
    from bird_sharpness.analyzer import dedupe_detections
    from bird_sharpness.models import BirdSharpnessModels, ModelPaths

    model = BirdSharpnessModels(paths=ModelPaths(Path(path), keypoint))
    try:
        check_cancelled(stop)
        birds = model.detect_birds(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), conf=.35, imgsz=1280)
        birds = dedupe_detections([d for d in birds if d.mask is not None and
                                   d.mask.shape == rgb.shape[:2] and np.count_nonzero(d.mask) >= 12])
        features = []
        if model.has_keypoints and birds:
            try:
                features = _head_regions(model, pixels, birds, rgb.shape, stop)
            except DenoiseCancelled:
                raise
            except Exception as exc:
                _LOG.warning("眼喙定位不可用，保留纹理保护：%s", exc)
        return birds, features
    finally:
        model.release()


def _refine(pixels, birds, small_shape, model, stop):
    """小鸟在原片上放大局部再分割，过大或偏离 YOLO 的候选不能覆盖原蒙版。"""
    import cv2
    from bird_sharpness.refine import SamRefiner

    h, w = pixels.shape[:2]
    sy, sx = h / small_shape[0], w / small_shape[1]
    refiner = SamRefiner(model.name)
    try:
        # 大鸟群只精修面积和置信度靠前的几只，其余保留分割轮廓。
        for bird in birds[:8]:
            check_cancelled(stop)
            x1, y1, x2, y2 = np.array(bird.box) * [sx, sy, sx, sy]
            pad = max(x2 - x1, y2 - y1) * .35
            left, top = max(0, int(x1 - pad)), max(0, int(y1 - pad))
            right, bottom = min(w, int(x2 + pad + 1)), min(h, int(y2 + pad + 1))
            if min(right - left, bottom - top) < 16:
                continue
            roi = _rgb8(pixels[top:bottom, left:right], 1280)
            rx, ry = roi.shape[1] / (right - left), roi.shape[0] / (bottom - top)
            box = [(x1 - left) * rx, (y1 - top) * ry, (x2 - left) * rx, (y2 - top) * ry]
            proposed = refiner.mask(roi, box)
            if proposed is None:
                continue
            # 与整幅最近邻缩放同坐标，只为当前鸟的区域分配比较蒙版。
            rows = np.arange(top, bottom) * small_shape[0] // h
            columns = np.arange(left, right) * small_shape[1] // w
            guide = bird.mask[np.ix_(rows, columns)]
            proposed = cv2.resize(proposed.astype(np.uint8), (right - left, bottom - top),
                                  interpolation=cv2.INTER_NEAREST)
            intersection = np.count_nonzero(guide & proposed)
            if 2 * intersection >= max(np.count_nonzero(guide), np.count_nonzero(proposed), 1):
                yield id(bird), (slice(top, bottom), slice(left, right)), proposed
    finally:
        refiner.release()


def detect_subject(pixels, models, *, refine=False, cancelled=None):
    """未安装模型、未检出或推理失败时返回空结果，绝不把整张照片当成背景。"""
    import cv2

    check_cancelled(cancelled)
    detector, sam = models[:2]
    if not detector:
        return BirdMask(None, 0, "缺少本地分割模型，请在鸟清晰度设置中安装 yolo11l-seg.pt，已跳过主体保护")
    h, w = pixels.shape[:2]
    small = _rgb8(pixels, 1280)
    try:
        birds, regions = _detections(small, detector, cancelled, pixels, models[2] if len(models) > 2 else None)
    except DenoiseCancelled:
        raise
    except Exception as exc:
        _LOG.warning("鸟体分割不可用：%s", exc)
        return BirdMask(None, 0, f"分割不可用，已跳过主体保护（{exc}）")
    check_cancelled(cancelled)
    if not birds:
        return BirdMask(None, 0, "未识别到鸟，已跳过主体保护")
    alpha = np.zeros((h, w), dtype=np.uint8)
    accepted = set()
    note = f"识别到 {len(birds)} 只鸟"
    if refine:
        if sam:
            try:
                for identity, area, mask in _refine(pixels, birds, small.shape[:2], sam, cancelled):
                    np.maximum(alpha[area], mask, out=alpha[area])
                    accepted.add(identity)
            except DenoiseCancelled:
                raise
            except Exception as exc:
                _LOG.warning("SAM 精修失败，保留原分割：%s", exc)
            note += f"，SAM 精修 {len(accepted)} 只" if accepted else "，沿用 YOLO 轮廓"
        else:
            note += "，本机无 SAM，沿用 YOLO 轮廓"
    coarse = np.zeros(small.shape[:2], np.uint8)
    for bird in birds:
        if id(bird) not in accepted:
            np.maximum(coarse, bird.mask, out=coarse)
    if coarse.any():
        np.maximum(alpha, cv2.resize(coarse, (w, h), interpolation=cv2.INTER_NEAREST), out=alpha)
    # 羽化前小幅外扩，避免轮廓正好穿过眼、喙和细羽。权重不参与成片的直接上色。
    radius = max(1, min(6, round(max(h, w) / 1600)))
    alpha *= 255
    cv2.dilate(alpha, None, dst=alpha, iterations=radius)
    alpha = cv2.GaussianBlur(alpha, (0, 0), max(1., 1.5 * radius))
    x1, y1, x2, y2 = birds[0].box
    focus = ((x1 + x2) / (2 * small.shape[1]), (y1 + y2) / (2 * small.shape[0]))
    # 张喙时中心可落在两片喙之间。检查邻域的实际鸟体覆盖，增强时仍严格限于鸟体内部。
    features = tuple((x, y, r) for x, y, r in regions
                     if alpha[max(0, y-r):y+r, max(0, x-r):x+r].mean() > 50)
    if features:
        focus = features[0][0] / w, features[0][1] / h
        note += f"，眼喙定位 {len(features)} 处"
    return BirdMask(alpha, len(birds), note, focus, features)
