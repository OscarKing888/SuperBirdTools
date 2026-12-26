"""在后台读取 Sony 外观、生成主画布图像，并发布预览所用的同一份成片。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

import numpy as np

try:
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QImage
except ImportError:
    from PyQt5.QtCore import QUrl
    from PyQt5.QtGui import QImage

from app_common.exif_io.exiftool_runner import hidden_subprocess_kwargs
from app_common.image_output_paths import ImageOutputOptions, allocate_outputs
from app_common.image_processing_types import check_cancelled
from app_common.photo_edit.local_luts import local_lut_labels, local_lut_titles
from image_denoise.adaptive_detail import ADAPTIVE_ID
from image_denoise.detail_preset import PRESET_ID
from .sony_look_as_shot import is_heif
from .sony_look_strength import result_rows
from .sony_look_recipe import DEFAULT_LAYERS
from .sony_look_worker import NO_LOOK, RAW_BASE_LABEL

EXTERNAL_SUFFIXES = (".png", ".tif", ".tiff", ".dng")


def _run(action, folder, args, cancelled, *, partial_ready=None):
    check_cancelled(cancelled)
    prefix = [sys.executable]
    if not getattr(sys, "frozen", False):
        prefix.append(str(Path(__file__).resolve().parents[1] / "entry.py"))
    error = folder / "error.txt"
    error.unlink(missing_ok=True)
    marker = folder / "cancel"
    marker.unlink(missing_ok=True)
    command = [*prefix, "--sony-look", action, "--folder", str(folder), *map(str, args)]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, **hidden_subprocess_kwargs()) as process:
        while process.poll() is None:
            if cancelled():
                if action == "export":
                    # 发布图像与 XMP 的过程中只协作取消，交由原子发布流程清理。
                    marker.touch(exist_ok=True)
                else:
                    process.kill()
            elif partial_ready and (folder / "partial.npz").is_file():
                try:
                    with np.load(folder / "partial.npz", allow_pickle=False) as data:
                        patch = np.ascontiguousarray(data["image"])
                        fmt = getattr(QImage, "Format", QImage).Format_RGB888
                        image = QImage(patch.data, patch.shape[1], patch.shape[0], patch.strides[0], fmt).copy()
                        partial_ready((image, tuple(map(int, data["bounds"])), tuple(map(int, data["size"]))))
                except (ValueError, OSError, KeyError, RuntimeError):
                    pass
                partial_ready = None
            try:
                process.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                continue
        if process.returncode:
            check_cancelled(cancelled)
            message = error.read_text(encoding="utf-8") if error.is_file() else f"显影进程退出（{process.returncode}）"
            raise ValueError(message)


def read_local_styles(cancelled):
    check_cancelled(cancelled)
    labels = local_lut_labels()
    check_cancelled(cancelled)
    return labels, local_lut_titles(labels)


def import_look_lut(path, cancelled):
    # 大尺寸色表的原生解析和校验在子进程运行，切换预览时仍可操作主窗口。
    with tempfile.TemporaryDirectory(prefix="superviewer-lut-import-") as directory:
        folder = Path(directory)
        _run("import-lut", folder, ["--cube", path], cancelled)
        key = (folder / "lut-id.txt").read_text(encoding="utf-8")
    return key, *read_local_styles(cancelled)


def read_recommendation(raw, cancelled):
    with tempfile.TemporaryDirectory(prefix="superviewer-suggest-") as directory:
        folder = Path(directory)
        _run("recommend", folder, ["--raw", raw], cancelled)
        return json.loads((folder / "recommendation.json").read_text(encoding="utf-8"))


def _sibling(photo, suffixes):
    for suffix in suffixes:
        for extension in (suffix.upper(), suffix):
            path = photo.with_suffix(extension)
            if path.is_file():
                return path
    return None


def input_path(value, photo):
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    if text.lower().startswith("file:"):
        url = QUrl(text)
        if url.isLocalFile():
            text = url.toLocalFile()
    path = Path(text).expanduser()
    return path if path.is_absolute() else photo.parent / path


def read_choices(photo, raw_hint, folder, cancelled):
    if is_heif(photo):
        # 已显影的成片只用自身做底图。打开面板只读个人库，选定效果后才解码。
        info = dict(raw=photo, external=None, looks={}, as_shot=True)
    else:
        info = _raw_choices(photo, raw_hint, folder, cancelled)
    if info["raw"]:
        try:
            info["local_luts"], info["local_titles"] = read_local_styles(cancelled)
        except (OSError, sqlite3.Error) as exc:
            info["hint"] = " ".join(filter(None, (info.get("hint"), f"个人 LUT 库读取失败：{exc}")))
    return info


def _raw_choices(photo, raw_hint, folder, cancelled):
    if photo.suffix.lower() == ".arw":
        raw, external = photo, _sibling(photo, EXTERNAL_SUFFIXES)
    else:
        raw = input_path(raw_hint, photo) if raw_hint else _sibling(photo, (".arw",))
        external = photo
    if raw is None or raw.suffix.lower() != ".arw" or not raw.is_file():
        hint = "未找到指定的 ARW 原片。" if raw_hint else "未找到同名 ARW。"
        return {"raw": None, "external": external, "looks": {}, "hint": hint}
    try:
        _run("catalogue", folder, ["--raw", raw], cancelled)
    except ValueError as exc:
        # 品牌 LUT 和常规内置降噪均可使用 LibRaw 提供的 sRGB 底图。
        info = dict(looks={}, hint=f"{exc}。可在标准 RAW 显影上应用品牌 LUT，或选择内置降噪。")
    else:
        info = json.loads((folder / "catalogue.json").read_text(encoding="utf-8"))
    if not info.get("model"):
        # 机内创意外观表不可读时，标准 RAW 显影仍可按独立的相机型号匹配本机配置。
        from . import sony_look_profile
        try:
            if sony_look_profile.available(sony_look_profile.camera_model(raw)):
                info["base_profile"] = True
        except (ImportError, OSError, ValueError, IndexError, KeyError, TypeError):
            pass
    return dict(info, raw=raw, external=external)


def render_look(raw, look, mode, external, folder, cancelled, *, stage_cache=None, strengths=None,
                detail_preset=False, sharpen=None, brand_lut="", brand_strength=100, reuse_base=None,
                layers=DEFAULT_LAYERS, cache_gb=0, viewport=None, partial_ready=None):
    args = ["--raw", raw, "--look", look, "--mode", mode, "--no-proxy", "--progress"]
    if layers != DEFAULT_LAYERS:
        args.extend(["--layers", layers.to_json()])
    if cache_gb:
        args.extend(["--cache-gb", cache_gb])
    if viewport and partial_ready:
        args.extend(["--viewport", *viewport, "--preview-strength", brand_strength])
    if stage_cache is not None:
        args.extend(["--stage-cache", stage_cache])
    if strengths is not None:
        args.extend(["--luma-strength", strengths[0], "--chroma-strength", strengths[1]])
    if detail_preset:
        args.append("--detail-preset")
    if sharpen is not None:
        args.extend(["--sharpen", sharpen])
    if reuse_base is not None:
        args.extend(["--reuse-base", reuse_base])
    if brand_lut:
        args.extend(["--brand-lut", brand_lut])
        # 第一次选择风格时强度可能已是 0%，此时只需底图。随后调高时再生成完整端点。
        if brand_strength:
            args.append("--keep-brand-base")
        else:
            args.extend(["--brand-strength", "0"])
    if mode == "external":
        args.extend(["--external", external])
    _run("render", folder, args, cancelled, **({"partial_ready": partial_ready} if partial_ready else {}))
    return read_look_preview(folder, cancelled, brand_strength=brand_strength)


def read_look_preview(folder, cancelled, *, brand_strength):
    check_cancelled(cancelled)
    record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    bands = result_rows(folder, record, strength=brand_strength, display=True, cancelled=cancelled)
    h, w = record["height"], record["width"]
    return preview_image(bands, w, h), record["detail"]


def preview_image(bands, w, h):
    import cv2
    # 直接写入 Qt 自有的完整尺寸缓冲区，画布缩放到 100% 时仍来自导出母片。
    image = QImage(w, h, getattr(QImage, "Format", QImage).Format_RGB32)
    if image.isNull():
        raise MemoryError("内存不足，无法生成全分辨率外观预览")
    data = image.bits()
    data.setsize(h * image.bytesPerLine())
    bgra = np.frombuffer(data, np.uint8).reshape(h, w, 4)
    for rows, band in bands:
        cv2.cvtColor(band, cv2.COLOR_RGB2BGRA, dst=bgra[rows])
    return image


def result_is_current(folder):
    from .sony_look_worker import verify_result_inputs
    try:
        record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict) or not isinstance(record.get("inputs"), dict):
            return False
        verify_result_inputs(record)
        return ((folder / "pixels.npy").is_file() and (not record.get("brand_base") or (folder / "brand-base.npy").is_file())
                and (not record.get("pp_signature") or (folder / "pp-base.npy").is_file())
                and (not record.get("subject_count") or (folder / "subject.npy").is_file()))
    except (KeyError, OSError, ValueError):
        return False


def export_look(raw, label, mode, fmt, directory, folder, cancelled, *, brand_lut="", brand_strength=100):
    options = ImageOutputOptions(output_mode="fixed" if directory else "source_dir",
                                 output_directory=str(input_path(directory, raw)) if directory else "",
                                 format="png" if fmt == "png8" else fmt)
    if label == RAW_BASE_LABEL:
        label = "sRGB"
    suffix = label if mode == "raw" else f"{label}_{mode}"
    if label == NO_LOOK:
        suffix = "denoised"
    elif label == PRESET_ID:
        suffix = "denoised_detail"
    elif label == ADAPTIVE_ID:
        suffix = "denoised_adaptive"
    if (folder / "result.json").exists():
        record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        if record.get("base_lut"):
            suffix += "_base" + str(record["base_lut_strength"])
        if record.get("pp_id"):
            suffix += f'_pp_{record["pp_id"]}_{record["pp_strength"]}pct'
        if record.get("subject_count"):
            suffix += "_subject"
    if brand_lut:
        name = brand_lut
        if brand_lut.startswith("local-"):
            record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            # 名称只取渲染时的快照，兼容 Windows 文件名和超长下载名称。
            portable = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", record["brand_lut_name"])
            name = portable[:32].strip(" ._") or brand_lut[:18]
        suffix += "_" + name
        if brand_strength != 100:
            suffix += f"_{brand_strength}pct"
    destination, = allocate_outputs([raw], options, suffix=suffix)
    args = ["--brand-strength", brand_strength] if brand_lut else []
    if fmt == "png8":
        args.append("--png-8bit")
    _run("export", folder, [*args, "--destination", destination], cancelled)
    return Path(destination)
