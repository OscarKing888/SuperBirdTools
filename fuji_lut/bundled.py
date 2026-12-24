"""Viewer 三个打包入口和离线诊断共用的富士色卡清单。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .models import BODIES, check_model
from .workflow import CHARTS, TARGET, default_chart, load_target


def verify_charts(directory):
    """只检查内置文件，不能让本机个人色卡掩盖缺失资源或 Git LFS 指针。"""
    result = {}
    for model in BODIES:
        source = directory / model / TARGET
        try:
            record = load_target(source)[1]
            check_model(model, record["model"])
            if not source.with_name("来源.txt").read_text(encoding="utf-8").strip():
                raise ValueError("缺少来源说明")
        except (OSError, TypeError, ValueError) as exc:
            raise RuntimeError(f"{model} 内置色卡校验失败，请检查 Git LFS 和配套文件。{source}  {exc}") from exc
        result[model] = {"path": str(source.resolve()), "sha256": record["chart_sha256"]}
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
