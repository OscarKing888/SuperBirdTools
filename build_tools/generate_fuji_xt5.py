"""从固定版本的 X-T5 实拍拟合参数离线生成 SuperViewer 的 33³ SDR 色表。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from app_common.photo_edit.brand_luts import XT5_LUTS, brand_lut_path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "https://github.com/voronkovsa/xt5-raf-develop/blob/85df340cbf1c4944c1a2847610b3a74ef2349cb0"
SHA256 = "0583ba36d4df754ff010e43fcde9b2f721dc399226ea2e135ad111cd0bdc0cf8"
# 顺序与上游 src/lib.rs 的 FILMS 完全一致，特别注意 mono 与 monochrome 的名称差异。
ORDER = (
    "acros", "acros-g", "acros-r", "acros-ye", "astia", "classic-chrome", "classic-neg",
    "eterna", "eterna-bleach-bypass", "mono", "mono-g", "mono-r", "mono-ye", "nostalgic-neg",
    "pro-neg-hi", "pro-neg-std", "provia", "reala-ace", "sepia", "velvia",
)


def read_weights(path):
    blob = path.read_bytes()
    if hashlib.sha256(blob).hexdigest() != SHA256:
        raise ValueError("X-T5 参数文件的 SHA-256 与 85df340c 不符")
    params = np.frombuffer(blob, dtype="<f4").reshape(len(ORDER), 1292).astype(np.float64)
    return {f"xt5-dr200-v1-{film.replace('mono', 'monochrome')}": row for film, row in zip(ORDER, params)}


def camera_input(srgb):
    # 与采集工具使用同一份 X-T5 线性标定。采集输入以白平衡后的相机 RGB 表示。
    record = json.loads((ROOT / "fuji_lut/charts/X-T5/capture.json").read_text(encoding="utf-8"))
    if record["model"] != "X-T5" or record["chart_tag"] != "网卡-PX6124":
        raise ValueError("缺少 X-T5 PX6124 标定")
    matrix = np.array(record["calibration"]["matrix"])
    linear = np.where(srgb < 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    # 输入已有 SDR 曝光。为 DR200 拟合模型预留一档高光空间，不改变其输出曲线。
    return np.clip((linear @ np.linalg.inv(matrix)) * 0.5, 0., 1.)


def film_response(camera, weights):
    """只采样上游逐像素的胶片响应。不引入去马赛克、锐化和任何运行时模型。"""
    matrix, w0, b0, w1, b1, w2, b2 = np.split(weights, [9, 105, 137, 1161, 1193, 1289])
    base = np.maximum(camera @ matrix.reshape(3, 3).T, 1e-5) ** (1 / 2.2)
    hidden = np.maximum(base @ w0.reshape(32, 3).T + b0, 0.)
    hidden = np.maximum(hidden @ w1.reshape(32, 32).T + b1, 0.)
    return np.clip(base + b2 + hidden @ w2.reshape(3, 32).T, 0., 1.)


def generate(source, destination):
    weights = read_weights(source)
    if weights.keys() != XT5_LUTS.keys():
        raise ValueError("X-T5 胶片名称与参数索引不匹配")
    license_path = brand_lut_path(next(iter(XT5_LUTS))).with_name("LICENSE-voronkovsa.txt")
    notice = "\n".join(f"# {line}".rstrip() for line in license_path.read_text(encoding="utf-8").splitlines())
    # .cube 节点按红轴最快写入。
    b, g, r = np.indices((33, 33, 33)).reshape(3, -1)
    camera = camera_input(np.column_stack((r, g, b)) / 32.)
    destination.mkdir(parents=True, exist_ok=True)
    for key, film in XT5_LUTS.items():
        rgb = film_response(camera, weights[key])
        path = destination / f"{key}.cube"
        with path.open("w", encoding="utf-8", newline="\n") as output:
            output.write(f'TITLE "X-T5 {film} - DR200 fitted - voronkovsa - sRGB 33"\n'
                         f'# Source: {SOURCE}/models/films.f32\n'
                         f'# SHA-256: {SHA256}\n'
                         '# SuperViewer SDR sRGB to SDR sRGB. X-T5 daylight JPEG fit, six scenes.\n'
                         '# PX6124 camera matrix, linear input gain 0.5. Not a direct chart measurement.\n'
                         f'{notice}\nLUT_3D_SIZE 33\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n')
            np.savetxt(output, rgb, fmt="%.7f")
        print(key, hashlib.sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("weights", type=Path, help="上游 models/films.f32")
    parser.add_argument("destination", type=Path, help="生成的 .cube 文件目录")
    args = parser.parse_args()
    generate(args.weights, args.destination)
