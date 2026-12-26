"""Viewer 三个打包入口和离线诊断共用的富士色卡清单。"""
from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
import struct

import numpy as np
from PIL import Image

from . import chart, preview, raf
from .models import BODIES, check_model
from .workflow import CHARTS, TARGET, default_chart, load_target


def _check_previews(image, jpeg, seed, body):
    if image.size != body.preview_size:
        raise ValueError(f"{body.name} 色卡内嵌预览尺寸不符。")
    reference, order = chart.targets(seed)
    delta = np.abs(chart.read_cells(np.asarray(image), order) - reference * 255)
    if np.percentile(delta.max(axis=1), 95) > 3:
        raise ValueError("内嵌预览与本批色卡的排列不符。")
    with Image.open(BytesIO(preview.thumbnail_bytes(jpeg)), formats=["JPEG"]) as thumb:
        if thumb.size != (160, 120):
            raise ValueError("色卡缩略图尺寸不符。")
        # 缩略图里的色块只有一个像素。JPEG 4:2:2 共享相邻色度，按亮度检查排列。
        expected = Image.fromarray(preview.thumbnail_grid(seed, body)).convert("L")
        error = np.asarray(thumb.convert("L"), dtype=np.int16) - np.asarray(expected)
        if np.abs(error).mean() > 10:
            raise ValueError("缩略图与本批色卡的排列不符。")


def _check_builtin(source, model):
    data, record = load_target(source)
    check_model(model, record["model"])
    # 摘要只能防止文件错配。旧版 X-T50 色卡也有合法摘要，需核对机身实际记录的 DR。
    start, size = struct.unpack_from(">II", data, 84)
    if start + size > len(data):
        raise ValueError("RAF 内嵌预览越界。")
    jpeg = memoryview(data)[start:start + size]
    with Image.open(BytesIO(jpeg), formats=["JPEG"]) as image:
        exif = image.getexif()
        check_model(model, str(exif.get(0x0110, "")).strip(" \0"))
        note = exif.get_ifd(0x927C)
        dr = note.get(0x1403)
        if note.get(0x1402) != 1 or dr != 100:
            raise ValueError("内置色卡需要记录为手动 DR100 的 RAF 模板。")
        _check_previews(image, jpeg, record["seed"], BODIES[model])
    if not source.with_name("来源.txt").read_text(encoding="utf-8").strip():
        raise ValueError("缺少来源说明")
    if not record.get("chart_tag") or not record.get("chart_source"):
        raise ValueError("缺少内置色卡的来源或标签。")
    return {"path": str(source.resolve()), "sha256": record["chart_sha256"], "dynamic_range": dr,
            "chart_tag": record["chart_tag"], "chart_source": record["chart_source"],
            "bits": raf.parse(data).bits, "preview": "ok", "thumbnail": "ok"}


def verify_charts(directory):
    """仅校验构建目录中实际提供的 RAF，不能用个人库补齐或替换。"""
    result = {}
    for model in BODIES:
        source = directory / model / TARGET
        if not source.exists():
            continue
        try:
            result[model] = _check_builtin(source, model)
        except (OSError, TypeError, ValueError, struct.error) as exc:
            raise RuntimeError(f"{model} 内置色卡校验失败，请检查本地 RAF 和配套文件。{source}  {exc}") from exc
    return result


def collect_fuji_charts(repo_root):
    """显式列出允许分发的文件，避免误收工作目录中的照片、显影结果或个人配方。"""
    relative = Path("fuji_lut") / "charts"
    directory = Path(repo_root) / relative
    verified = verify_charts(directory)
    assets = []
    for model in BODIES:
        # 没有预制 RAF 时仍保留小清单，供旧版个人副本按摘要识别来源。
        names = ["capture.json", "来源.txt"]
        if model in verified:
            names.append(TARGET)
        for name in names:
            source = directory / model / name
            if source.is_file():
                assets.append((str(source), (relative / model).as_posix()))
    return assets


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线检查应用内置的富士色卡和 USB 运行库，不连接相机")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        import libusb_package
        charts = verify_charts(CHARTS)
        for model in charts:
            charts[model]["default"] = str(default_chart(model).resolve())
        library = libusb_package.get_library_path()
        if not library or not libusb_package.get_libusb1_backend():
            raise RuntimeError("找不到内置 libusb 运行库或无法加载 USB 后端")
        report = {"ok": True, "charts": charts, "libusb": str(library.resolve())}
    except Exception as exc:
        report = {"ok": False, "error": str(exc)}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1
