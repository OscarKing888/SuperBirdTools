"""Viewer 三个打包入口和离线诊断共用的富士色卡清单。"""
from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
import struct

from PIL import Image

from .models import BODIES, check_model
from .workflow import CHARTS, TARGET, default_chart, load_target


def _check_builtin(source, model):
    data, record = load_target(source)
    check_model(model, record["model"])
    # 摘要只能防止文件错配。旧版 X-T50 色卡也有合法摘要，需核对机身实际记录的 DR。
    start, size = struct.unpack_from(">II", data, 84)
    if start + size > len(data):
        raise ValueError("RAF 内嵌预览越界。")
    with Image.open(BytesIO(memoryview(data)[start:start + size]), formats=["JPEG"]) as image:
        exif = image.getexif()
        check_model(model, str(exif.get(0x0110, "")).strip(" \0"))
        note = exif.get_ifd(0x927C)
        dr = note.get(0x1403)
        if note.get(0x1402) != 1 or dr != 100:
            raise ValueError("内置色卡需要记录为手动 DR100 的 RAF 模板。")
    if not source.with_name("来源.txt").read_text(encoding="utf-8").strip():
        raise ValueError("缺少来源说明")
    return {"path": str(source.resolve()), "sha256": record["chart_sha256"], "dynamic_range": dr}


def verify_charts(directory):
    """只检查内置文件，不能让本机个人色卡掩盖缺失资源或 Git LFS 指针。"""
    result = {}
    for model in BODIES:
        source = directory / model / TARGET
        try:
            result[model] = _check_builtin(source, model)
        except (OSError, TypeError, ValueError, struct.error) as exc:
            raise RuntimeError(f"{model} 内置色卡校验失败，请检查 Git LFS 和配套文件。{source}  {exc}") from exc
    return result


def collect_fuji_charts(repo_root):
    """显式列出允许分发的文件，避免误收工作目录中的照片、显影结果或个人配方。"""
    relative = Path("fuji_lut") / "charts"
    directory = Path(repo_root) / relative
    verify_charts(directory)
    return [(str(directory / model / name), (relative / model).as_posix())
            for model in BODIES for name in (TARGET, "capture.json", "来源.txt")]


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
