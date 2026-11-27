from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time
from datetime import date, datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

FRAME_CACHE_MANIFEST_VERSION = 1
FRAME_CACHE_ROOT_NAME = "birdstamp_export_cache"
SOURCE_FRAME_BUCKET_KIND = "rendered_source_frames"
VIDEO_FRAME_BUCKET_KIND = "video_frames"
# v10 保留完整 EXIF；v11 支持图像着色；v12 支持圆角 Badge；v13 支持嵌套行/列布局。
# v18 每帧配套独立 XMP，不复用旧的内嵌 XMP 输出。
# v19 无文本时也绘制底部渐变，旧帧需重新渲染。
# v20 按实际字体集合字面 / 位图字号绘制，已有模板可能曾渲染为回退字体。
# v21 横行按图像和字形的可见中心对齐，重新生成旧排版的成片。
# v22 符号字体及含有失效 TrueType 指令的字面按正确轮廓绘制。
# v23 鸟种拼音自动按元数据鸟名逐字排版。
SOURCE_FRAME_CACHE_VERSION = 23
VIDEO_FRAME_CACHE_VERSION = 2
_DEFAULT_PIPELINE_STAGE_ORDER = (
    "template_crop",
    "resize_limit",
    "template_overlay",
    "focus_overlay",
)
_PIPELINE_STAGE_ENABLED_KEYS = (
    "stage_template_crop_enabled",
    "stage_resize_limit_enabled",
    "stage_template_overlay_enabled",
    "stage_focus_overlay_enabled",
)


def stable_json_dumps(value: Any) -> str:
    return json.dumps(
        normalize_signature_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def hash_payload(value: Any) -> str:
    return hashlib.sha1(stable_json_dumps(value).encode("utf-8")).hexdigest()


def normalize_signature_value(value: Any) -> Any:
    """Return a deterministic JSON-safe value for cache signatures.

    Metadata may contain Paths, datetimes, sets, byte strings, numpy-like
    scalar values, or plugin-specific objects. Cache signatures must remain
    stable without failing the export merely because one metadata field is not
    directly JSON serializable.
    """

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "__float_nan__"
        if math.isinf(value):
            return "__float_inf__" if value > 0 else "__float_neg_inf__"
        return value
    if isinstance(value, Path):
        return normalized_path_text(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return {"__bytes_sha1__": hashlib.sha1(value).hexdigest(), "size": len(value)}
    if isinstance(value, Mapping):
        normalized_items = sorted(
            ((str(key), normalize_signature_value(item)) for key, item in value.items()),
            key=lambda item: item[0],
        )
        return {key: item for key, item in normalized_items}
    if isinstance(value, (list, tuple)):
        return [normalize_signature_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        normalized = [normalize_signature_value(item) for item in value]
        return sorted(normalized, key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))

    scalar_item = getattr(value, "item", None)
    if callable(scalar_item):
        try:
            return normalize_signature_value(scalar_item())
        except Exception:
            pass
    return {
        "__type__": f"{type(value).__module__}.{type(value).__qualname__}",
        "__text__": str(value),
    }


def _parse_bool_value(value: Any, default: bool) -> bool:
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n"}:
        return False
    return bool(default)


def _parse_int_range(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(round(float(value)))
    except Exception:
        parsed = int(default)
    return max(int(minimum), min(int(maximum), parsed))


def normalized_path_text(path: Path) -> str:
    try:
        resolved = path.resolve(strict=False)
    except Exception:
        resolved = path
    return os.path.normcase(str(resolved))


def path_signature(path: Path) -> str:
    normalized = normalized_path_text(path)
    try:
        stat = path.stat()
        return f"{normalized}:{stat.st_size}:{stat.st_mtime_ns}"
    except Exception:
        return normalized


def global_export_settings_from_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    raw = settings if isinstance(settings, dict) else {}
    try:
        max_long_edge = max(0, int(raw.get("max_long_edge") or 0))
    except Exception:
        max_long_edge = 0
    raw_stage_order = raw.get("pipeline_stage_order")
    stage_order: list[str] = []
    if isinstance(raw_stage_order, (list, tuple)):
        for item in raw_stage_order:
            stage_id = str(item or "").strip()
            if stage_id in _DEFAULT_PIPELINE_STAGE_ORDER and stage_id not in stage_order:
                stage_order.append(stage_id)
    if "template_crop" in stage_order:
        stage_order.remove("template_crop")
    stage_order.insert(0, "template_crop")
    for stage_id in _DEFAULT_PIPELINE_STAGE_ORDER:
        if stage_id not in stage_order:
            stage_order.append(stage_id)
    stage_enabled = {
        key: _parse_bool_value(raw.get(key), True)
        for key in _PIPELINE_STAGE_ENABLED_KEYS
    }
    stage_enabled["stage_template_crop_enabled"] = True
    dejitter_reference = _normalize_dejitter_reference(raw)
    return {
        "draw_banner": _parse_bool_value(raw.get("draw_banner"), True),
        "draw_text": _parse_bool_value(raw.get("draw_text"), True),
        "draw_images": _parse_bool_value(raw.get("draw_images"), True),
        "draw_focus": _parse_bool_value(raw.get("draw_focus"), False),
        "pipeline_stage_order": stage_order,
        **stage_enabled,
        "max_long_edge": max_long_edge,
        "dejitter_reference_strength": _parse_int_range(raw.get("dejitter_reference_strength"), 100, 0, 100),
        "dejitter_strategy": dejitter_reference["strategy"],
        "dejitter_reference_enabled": dejitter_reference["enabled"],
        "dejitter_reference_regions": dejitter_reference["regions"],
        "dejitter_reference_source": dejitter_reference["source"],
    }


def _normalize_dejitter_reference(raw: dict[str, Any]) -> dict[str, Any]:
    """提取去抖动参考区相关的缓存敏感字段（影响整批源帧缓存桶）。"""
    strategy = str(raw.get("dejitter_strategy") or "none").strip().lower() or "none"
    if strategy not in {"none", "reference_region"}:
        strategy = "none"
    enabled = _parse_bool_value(raw.get("dejitter_reference_enabled"), False)
    regions: list[list[float]] = []
    raw_regions = raw.get("dejitter_reference_regions")
    if isinstance(raw_regions, (list, tuple)):
        for item in raw_regions:
            if isinstance(item, (list, tuple)) and len(item) == 4:
                try:
                    regions.append([round(float(value), 6) for value in item])
                except (TypeError, ValueError):
                    continue
    reference_active = strategy == "reference_region" and enabled and bool(regions)
    source_raw = raw.get("dejitter_reference_source")
    source = str(source_raw).strip() if reference_active and source_raw else ""
    return {
        "strategy": strategy,
        "enabled": reference_active,
        "regions": regions if reference_active else [],
        "source": source,
    }


def build_source_frame_bucket_key(*, global_export_settings: dict[str, Any]) -> str:
    payload = {
        "version": SOURCE_FRAME_CACHE_VERSION,
        "global_export_settings": global_export_settings_from_settings(global_export_settings),
    }
    return hash_payload(payload)


def build_source_frame_signature(
    *,
    render_settings: dict[str, Any],
    raw_metadata: Mapping[str, Any] | None = None,
    metadata_context: Mapping[str, Any] | None = None,
    photo_info: Mapping[str, Any] | None = None,
    template_signature: Mapping[str, Any] | None = None,
) -> str:
    payload = {
        "version": SOURCE_FRAME_CACHE_VERSION,
        "render_settings": render_settings if isinstance(render_settings, dict) else {},
        "raw_metadata": dict(raw_metadata or {}),
        "metadata_context": dict(metadata_context or {}),
        "photo_info": dict(photo_info or {}),
        "template_signature": dict(template_signature or {}),
    }
    # 跟随配色是外部渲染输入，设置变化后不能复用旧徽章帧（含文件模板）。
    from birdstamp.overlays.badge import load_badge_palette
    payload["metadata_badge_palette"] = load_badge_palette()
    return hash_payload(payload)


def build_video_frame_bucket_key(
    *,
    source_bucket_key: str,
    target_size: tuple[int, int],
    background_color: str,
) -> str:
    payload = {
        "version": VIDEO_FRAME_CACHE_VERSION,
        "source_bucket_key": str(source_bucket_key or "").strip(),
        "target_size": [int(target_size[0]), int(target_size[1])],
        "background_color": str(background_color or "").strip(),
    }
    return hash_payload(payload)


def build_video_frame_signature(
    *,
    source_frame_signature: str,
    target_size: tuple[int, int],
    background_color: str,
) -> str:
    payload = {
        "version": VIDEO_FRAME_CACHE_VERSION,
        "source_frame_signature": str(source_frame_signature or "").strip(),
        "target_size": [int(target_size[0]), int(target_size[1])],
        "background_color": str(background_color or "").strip(),
    }
    return hash_payload(payload)


@dataclass(slots=True)
class FrameCachePlan:
    cache_dir: Path
    frames_dir: Path
    manifest_path: Path
    bucket_kind: str
    bucket_key: str
    persistent: bool


def create_frame_cache_plan(
    output_path: Path,
    *,
    bucket_kind: str,
    bucket_key: str,
    persistent: bool,
) -> FrameCachePlan:
    parent_dir = output_path.parent.resolve(strict=False)
    parent_dir.mkdir(parents=True, exist_ok=True)
    normalized_kind = str(bucket_kind or "frames").strip() or "frames"
    normalized_key = str(bucket_key or "default").strip().lower() or "default"
    if persistent:
        cache_dir = parent_dir / FRAME_CACHE_ROOT_NAME / normalized_kind / normalized_key
    else:
        prefix = f"{normalized_kind}_{normalized_key[:12]}_"
        cache_dir = Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent_dir)))
    return FrameCachePlan(
        cache_dir=cache_dir,
        frames_dir=cache_dir / "frames",
        manifest_path=cache_dir / "manifest.json",
        bucket_kind=normalized_kind,
        bucket_key=normalized_key,
        persistent=bool(persistent),
    )


def empty_frame_manifest(plan: FrameCachePlan, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "version": FRAME_CACHE_MANIFEST_VERSION,
        "bucket_kind": plan.bucket_kind,
        "bucket_key": plan.bucket_key,
        "metadata": dict(metadata or {}),
        "frames": {},
    }


def load_frame_manifest(plan: FrameCachePlan) -> dict[str, Any]:
    try:
        raw = json.loads(plan.manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return empty_frame_manifest(plan)
    if not isinstance(raw, dict):
        return empty_frame_manifest(plan)
    try:
        version = int(raw.get("version") or 0)
    except (TypeError, ValueError, OverflowError):
        return empty_frame_manifest(plan)
    if version != FRAME_CACHE_MANIFEST_VERSION:
        return empty_frame_manifest(plan)
    if str(raw.get("bucket_kind") or "").strip() != plan.bucket_kind:
        return empty_frame_manifest(plan)
    if str(raw.get("bucket_key") or "").strip() != plan.bucket_key:
        return empty_frame_manifest(plan)
    metadata = raw.get("metadata")
    frames = raw.get("frames")
    if not isinstance(metadata, dict):
        metadata = {}
    if not isinstance(frames, dict):
        frames = {}
    return {
        "version": FRAME_CACHE_MANIFEST_VERSION,
        "bucket_kind": plan.bucket_kind,
        "bucket_key": plan.bucket_key,
        "metadata": dict(metadata),
        "frames": dict(frames),
    }


def write_frame_manifest(
    plan: FrameCachePlan,
    manifest: dict[str, Any],
    *,
    metadata: dict[str, Any] | None = None,
) -> None:
    payload = empty_frame_manifest(plan)
    if isinstance(manifest, dict):
        raw_metadata = manifest.get("metadata")
        raw_frames = manifest.get("frames")
        if isinstance(raw_metadata, dict):
            payload["metadata"] = dict(raw_metadata)
        if isinstance(raw_frames, dict):
            payload["frames"] = dict(raw_frames)
    if isinstance(metadata, dict) and metadata:
        payload["metadata"].update(metadata)
    plan.cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = plan.manifest_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, plan.manifest_path)


def frame_output_path(plan: FrameCachePlan, index: int, *, suffix: str = "png") -> Path:
    normalized_suffix = str(suffix or "png").strip().lower().lstrip(".") or "png"
    return plan.frames_dir / f"frame_{max(1, int(index)):06d}.{normalized_suffix}"


def reusable_frame_path(
    plan: FrameCachePlan,
    manifest: dict[str, Any],
    *,
    index: int,
    source_path: Path,
    source_signature: str,
    frame_signature: str,
) -> Path | None:
    frames = manifest.get("frames") if isinstance(manifest, dict) else None
    if not isinstance(frames, dict):
        return None
    record = frames.get(str(int(index)))
    if not isinstance(record, dict):
        return None
    if str(record.get("source_path") or "").strip() != normalized_path_text(source_path):
        return None
    if str(record.get("source_signature") or "").strip() != str(source_signature or "").strip():
        return None
    if str(record.get("frame_signature") or "").strip() != str(frame_signature or "").strip():
        return None
    relative_path = str(record.get("relative_path") or "").strip()
    if not relative_path:
        return None
    frame_path = plan.cache_dir / relative_path
    try:
        # 缓存记录只允许引用本桶内的文件，损坏的清单按未命中处理。
        frame_path.resolve(strict=False).relative_to(plan.cache_dir.resolve(strict=False))
        if not frame_path.is_file():
            return None
        from birdstamp.export_image_pair import sidecar_signature
        if sidecar_signature(frame_path) != record.get("sidecar_signature"):
            return None
        file_signature = path_signature(frame_path)
        recorded_signature = record.get("file_signature")
        if recorded_signature is not None:
            if recorded_signature != file_signature:
                return None
        else:
            # 旧清单没有输出文件指纹：首次复用只校验 PNG，不重解码 HIF。
            # 调用方随后保存清单，后续热缓存只需 stat，避免每次重读整组 PNG。
            from PIL import Image

            with Image.open(frame_path) as image:
                image.verify()
            if path_signature(frame_path) != file_signature:
                return None
            record["file_signature"] = file_signature
    except (OSError, ValueError, SyntaxError):
        return None
    return frame_path


def update_frame_manifest_record(
    plan: FrameCachePlan,
    manifest: dict[str, Any],
    *,
    index: int,
    source_path: Path,
    source_signature: str,
    frame_signature: str,
    frame_path: Path,
) -> None:
    from birdstamp.export_image_pair import sidecar_signature
    frames = manifest.setdefault("frames", {})
    if not isinstance(frames, dict):
        frames = {}
        manifest["frames"] = frames
    frames[str(int(index))] = {
        "source_path": normalized_path_text(source_path),
        "source_signature": str(source_signature or "").strip(),
        "frame_signature": str(frame_signature or "").strip(),
        "relative_path": frame_path.resolve(strict=False).relative_to(plan.cache_dir.resolve(strict=False)).as_posix(),
        "file_signature": path_signature(frame_path),
        "sidecar_signature": sidecar_signature(frame_path),
    }


def source_origin_matches(manifest: dict[str, Any], index: int, candidate: Path | None) -> bool:
    record = manifest.get("frames", {}).get(str(index), {})
    if not isinstance(record, dict):
        return False
    if candidate is None:
        return "exported_image" not in record
    return record.get("exported_image") == {
        "path": normalized_path_text(candidate),
        "signature": path_signature(candidate),
    }


def set_source_origin(manifest: dict[str, Any], index: int, exported_image: Path | None) -> None:
    record = manifest.get("frames", {}).get(str(index), {})
    if not isinstance(record, dict):
        return
    if exported_image is None:
        record.pop("exported_image", None)
    else:
        record["exported_image"] = {
            "path": normalized_path_text(exported_image),
            "signature": path_signature(exported_image),
        }


__all__ = [
    "FRAME_CACHE_MANIFEST_VERSION",
    "FRAME_CACHE_ROOT_NAME",
    "SOURCE_FRAME_BUCKET_KIND",
    "VIDEO_FRAME_BUCKET_KIND",
    "FrameCachePlan",
    "build_source_frame_bucket_key",
    "build_source_frame_signature",
    "build_video_frame_bucket_key",
    "build_video_frame_signature",
    "create_frame_cache_plan",
    "empty_frame_manifest",
    "frame_output_path",
    "global_export_settings_from_settings",
    "hash_payload",
    "load_frame_manifest",
    "normalized_path_text",
    "path_signature",
    "normalize_signature_value",
    "reusable_frame_path",
    "set_source_origin",
    "source_origin_matches",
    "stable_json_dumps",
    "update_frame_manifest_record",
    "write_frame_manifest",
]


class ThrottledFrameManifestWriter:
    """按时间或帧数节流的 manifest 写入器。

    每帧都重写整份 JSON 会让写入总量随帧数平方增长。这里每累计 max_pending 帧或
    间隔 min_interval_s 秒才写一次；调用方必须在 finally 中 flush()，保证完成、取消
    或失败时已记录的帧都进入 manifest（与逐帧写入时的可复用语义一致）。
    """

    def __init__(
        self,
        plan: FrameCachePlan,
        manifest: dict[str, Any],
        *,
        metadata_factory: Callable[[], dict[str, Any]],
        min_interval_s: float = 1.0,
        max_pending: int = 32,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._plan = plan
        self._manifest = manifest
        self._metadata_factory = metadata_factory
        self._min_interval_s = max(0.0, float(min_interval_s))
        self._max_pending = max(1, int(max_pending))
        self._clock = clock
        self._pending = 0
        self._last_write = clock()
        self.write_count = 0

    def record_written(self) -> None:
        self._pending += 1
        if self._pending >= self._max_pending or (self._clock() - self._last_write) >= self._min_interval_s:
            self.flush()

    def flush(self) -> None:
        if self._pending <= 0:
            return
        write_frame_manifest(self._plan, self._manifest, metadata=self._metadata_factory())
        self._pending = 0
        self._last_write = self._clock()
        self.write_count += 1
