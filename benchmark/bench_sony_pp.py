"""用指定的本地 ARW 离线复查 PP，输出对照报告。临时 RGB16 端点在退出时释放。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile
import time

import cv2
import numpy as np

from app_common.photo_edit.brand_luts import BRAND_LUTS
from SuperViewer.superviewer.sony_look_profile import camera_model
from SuperViewer.superviewer.sony_look_task import _run
from SuperViewer.superviewer.sony_look_strength import result_rows


def _sample(folder, strength=None):
    record = json.loads((folder / "result.json").read_text("utf-8"))
    pixels = np.empty((record["height"], record["width"], 3), np.uint16)
    for rows, band in result_rows(folder, record, strength=strength):
        pixels[rows] = band
    rgb = pixels[::8, ::8].astype(float) / 65535
    y = rgb @ np.array([.2126, .7152, .0722])
    stats = dict(size=[pixels.shape[1], pixels.shape[0]], shadow_p01=float(np.percentile(y, 1)),
                 highlight_p99=float(np.percentile(y, 99)), black_fraction=float(np.mean(y == 0)),
                 white_fraction=float(np.mean(y == 1)), clipped_channels=float(np.mean(rgb == 1)))
    small = cv2.resize(pixels, (1100, round(1100 * pixels.shape[0] / pixels.shape[1])), interpolation=cv2.INTER_AREA)
    return (small >> 8).astype("u1"), stats


def _sheet(path, title, subtitle, images):
    from PyQt6.QtGui import QImage, QColor, QPainter, QFont, QColorSpace

    height, width = next(iter(images.values())).shape[:2]
    output = QImage(width*2+84, 132 + len(images)//2 * (height+72), QImage.Format.Format_RGB32)
    output.setColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
    output.fill(QColor("#191b1e"))
    painter = QPainter(output)
    font = QFont()
    font.setPixelSize(34)
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(32, 48, title)
    font.setBold(False)
    font.setPixelSize(23)
    painter.setFont(font)
    painter.setPen(QColor("#c6cbd1"))
    painter.drawText(32, 90, subtitle)
    for i, (name, rgb) in enumerate(images.items()):
        x, y = 32 + (i % 2) * (width + 20), 154 + (i // 2) * (height + 72)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(x, y-14, name)
        painter.drawImage(x, y, QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888))
    painter.end()
    if not output.save(str(path)):
        raise OSError(f"无法写入对照报告 {path}")


def benchmark(raw, output, brand, amount, root, export):
    info = dict(raw=raw.name, model=camera_model(raw), mode="raw", look="none", base="sRGB",
                wb="原照", brand=brand, strength=amount, pp_strength=100, elapsed_seconds={}, samples={})
    stage = root / "stage"
    stage.mkdir()
    frames = {}

    def run(name, *extra, reuse=None, strength=None):
        folder = root / name
        folder.mkdir()
        args = ["--raw", raw, "--mode", "raw", "--look", "none", "--stage-cache", stage, "--no-proxy", *extra]
        if reuse:
            args.extend(["--reuse-base", reuse])
        start = time.perf_counter()
        _run("render", folder, args, lambda: False)
        info["elapsed_seconds"][name] = round(time.perf_counter() - start, 3)
        frames[name], info["samples"][name] = _sample(folder, strength)
        return folder

    both = run("pp_lut", "--pp", "reala_ace_a", "--brand-lut", brand, "--keep-brand-base", strength=amount)
    pp = run("pp", "--pp", "reala_ace_a", reuse=both)
    base = run("base", reuse=both)
    run("lut", "--brand-lut", brand, "--brand-strength", amount, reuse=base)
    run("pp_b", "--pp", "reala_ace_b", reuse=pp)
    for previous, current in (("pp-base", base), ("brand-base", pp)):
        if not np.array_equal(np.load(both / f"{previous}.npy", mmap_mode="r"),
                              np.load(current / "pixels.npy", mmap_mode="r")):
            raise RuntimeError(f"{previous} 缓存复用与独立结果不一致")
    if export:
        import tifffile
        from SuperViewer.superviewer.sony_look_xmp import read_look
        path = output / f"{raw.stem}-PP-LUT.tif"
        _run("export", both, ["--brand-strength", amount, "--destination", path], lambda: False)
        restored = read_look(path, lambda: False)
        if restored.strength != amount or restored.layers.pp.preset != "reala_ace_a":
            raise RuntimeError("导出 XMP 恢复失败")
        record = json.loads((both / "result.json").read_text("utf-8"))
        pixels = tifffile.imread(path)
        if pixels.dtype != np.uint16 or any(not np.array_equal(band, pixels[rows])
                for rows, band in result_rows(both, record, strength=amount)):
            raise RuntimeError("TIFF 未能逐像素匹配 RGB16 预览母片")
        info["verified_rgb16_tiff"] = path.name
    w, h = info["samples"]["base"]["size"]
    title = f'{info["model"]}   /   {raw.name}    ·    {w} × {h}    ·    Sony PP 模拟（实验性）'
    text = "标准 RAW 显影    ·    原照白平衡    ·    无基础 LUT    ·    SDR sRGB"
    _sheet(output / f"{raw.stem}-four.png", title,
           text + f"    ·    REALA ACE A 100%    ·    {BRAND_LUTS[brand]} {amount}%",
           dict(zip(("原始显影", "仅 LUT", "仅 PP 模拟", "PP + LUT"),
                    (frames[k] for k in ("base", "lut", "pp", "pp_lut")))))
    _sheet(output / f"{raw.stem}-AB.png", title, text + "    ·    无品牌 LUT    ·    PP 强度 100%",
           {"REALA ACE A": frames["pp"], "REALA ACE B": frames["pp_b"]})
    (output / f"{raw.stem}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(raw.name, info["elapsed_seconds"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="新建报告目录")
    parser.add_argument("--brand", choices=BRAND_LUTS, default="bird_n")
    parser.add_argument("--strength", type=int, default=45)
    parser.add_argument("--export", action="store_true", help="同时导出并逐像素核对 16 位 TIFF 和侧车")
    args = parser.parse_args()
    if any(path.suffix.lower() != ".arw" or not path.is_file() for path in args.raw):
        parser.error("需要本机 ARW 原片")
    if len({p.stem.casefold() for p in args.raw}) != len(args.raw) or not 0 <= args.strength <= 100:
        parser.error("请检查重名或强度")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtGui import QGuiApplication
    app = QGuiApplication([])
    args.output.mkdir(parents=True, exist_ok=False)
    for raw in args.raw:
        with tempfile.TemporaryDirectory(prefix="pp-check-") as folder:
            benchmark(raw.resolve(), args.output.resolve(), args.brand, args.strength, Path(folder), args.export)
    app.quit()


if __name__ == "__main__":
    main()
