"""调色页成片与右键显影配方共用逐张处理、进度和取消。"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile

from image_denoise.adaptive_detail import ADAPTIVE_ID
from image_denoise.detail_preset import PRESET_ID
from image_denoise.types import DenoiseCancelled, DenoiseResult, check_cancelled
from .photo_edit_export import PhotoExport
from .sony_capture_info import LOOK_LABELS
from .sony_look_as_shot import is_heif
from .sony_look_task import _run, _sibling, export_look, EXTERNAL_SUFFIXES, NO_LOOK, RAW_BASE_LABEL


def _render_one(raw, recipe, directory, cache_gb, stop):
    if not raw.is_file():
        raise ValueError("找不到原片")
    source = raw
    final = recipe if isinstance(recipe, PhotoExport) else None
    external = None
    if final:
        recipe = final.look
        if recipe is None:
            return final.publish(source, stop)
        if source == Path(final.state.source) or source == final.raw:
            raw, external = final.raw, final.external
        elif source.suffix.lower() in EXTERNAL_SUFFIXES:
            raw = _sibling(source, (".arw",))
            if raw is None:
                raise ValueError("缺少与此照片配对的 ARW 原片")
            external = source
    if is_heif(raw):
        recipe = recipe.for_heif()
        if final:
            final = replace(final, look=recipe)
    elif recipe.mode == "heif":
        raise ValueError("该配方需要 HIF / HEIF 成片")
    elif raw.suffix.lower() != ".arw":
        raise ValueError("请选择索尼 ARW 原片")
    args = ["--raw", raw, "--look", recipe.look, "--mode", recipe.mode, "--no-proxy",
            "--layers", recipe.layers.to_json(), "--cache-gb", cache_gb]
    label = LOOK_LABELS.get(recipe.look, recipe.look)
    if recipe.mode == "denoise":
        args.extend(["--luma-strength", recipe.luma, "--chroma-strength", recipe.chroma])
        if recipe.detail != "off":
            args.append("--detail-preset")
            label = PRESET_ID
            if recipe.detail == "adaptive":
                args.extend(["--sharpen", recipe.sharpen])
                label = ADAPTIVE_ID
    elif recipe.look == NO_LOOK:
        label = RAW_BASE_LABEL
    if recipe.mode == "external":
        external = external or _sibling(raw, EXTERNAL_SUFFIXES)
        if external is None:
            raise ValueError("缺少同名的外部降噪成片")
        args.extend(["--external", external])
    if recipe.brand:
        args.extend(["--brand-lut", recipe.brand])
        # 与单张预览一样从 RGB16 两端按最终强度混合，避免在调色前多一次量化。
        if final and recipe.strength:
            args.append("--keep-brand-base")
        else:
            args.extend(["--brand-strength", recipe.strength])
    workspace = tempfile.TemporaryDirectory(prefix="superviewer-look-batch-")
    with workspace as root:
        folder = Path(root)
        _run("render", folder, args, stop)
        check_cancelled(stop)
        if final:
            return final.publish(source, stop, workspace=workspace, raw=raw, label=label)
        return export_look(raw, label, recipe.mode, recipe.fmt, directory, folder, stop,
                           brand_lut=recipe.brand, brand_strength=recipe.strength)


def apply_recipes(paths, recipe, directory, cache_gb, *, cancelled, progress, on_result):
    sources = list(dict.fromkeys(Path(name).absolute() for name in paths))
    results = []
    for i, raw in enumerate(sources):
        if cancelled():
            break
        progress(i, len(sources), str(raw))
        try:
            output = _render_one(raw, recipe, directory, cache_gb, cancelled)
            result = DenoiseResult(str(raw), str(output))
        except DenoiseCancelled:
            break
        except Exception as exc:
            result = DenoiseResult(str(raw), status="failed", error=str(exc))
        results.append(result)
        on_result(result)
        progress(i + 1, len(sources), str(raw))
    return results
