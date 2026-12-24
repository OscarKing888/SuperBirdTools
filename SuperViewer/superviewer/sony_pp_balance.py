"""只在标准 RAW 解码时设置配方白平衡。已显影影像没有可信的处理前白点。"""
from __future__ import annotations

import numpy as np


def supports_balance(mode, look):
    return mode in ("raw", "denoise") and look == "none"


def gains_for_white(params, original, matrix):
    """用黑体轨迹近似目标白点，通过 LibRaw 的 XYZ→相机矩阵换算相对于原照的增益。"""
    source = np.asarray(original, float)[:3]
    camera = np.asarray(matrix, float)[:3]
    if (camera.shape != (3, 3) or source.shape != (3,) or not np.all(np.isfinite(camera))
            or not np.all(np.isfinite(source) & (source > 0)) or np.linalg.cond(camera) > 100):
        raise ValueError("缺少可靠的原照白点或相机矩阵")
    neutral = source[1] / source
    xyz = np.linalg.solve(camera, neutral)
    if not np.all(xyz > 0):
        raise ValueError("无法推算原照白点")
    # A 向暖色偏移，等效提高设定色温。7 mired/格和 G/M 的 1.5%/格均待实拍标定。
    m = np.clip(1000 / params.kelvin - .007 * params.ab, .05, .5)
    if m >= .25:
        x = -.2661239*m**3 - .234358*m**2 + .8776956*m + .17991
        y = -.9549476*x**3 - 1.37418593*x**2 + 2.09137015*x - .16748867
    else:
        x = -3.0258469*m**3 + 2.1070379*m**2 + .2226347*m + .24039
        y = 3.081758*x**3 - 5.8733867*x**2 + 3.75112997*x - .37001483
    target = camera @ np.array([x, y, 1 - x - y])
    if not np.all(target > 0):
        raise ValueError("目标白点超出相机矩阵范围")
    # 以原照各通道为基准求相对倍率，再合成一组绝对增益。LibRaw 不再叠用 camera_wb。
    ratio = neutral / (target / target[1])
    gains = source * ratio
    gains[1] *= np.exp(.015 * params.gm)
    gains /= gains[1]
    if not np.all((gains >= .2) & (gains <= 8)):
        raise ValueError("白平衡增益超出可靠范围")
    return tuple(map(float, (*gains, gains[1])))


def resolve_balance(raw, mode, look, pp):
    if not pp or not pp.use_wb:
        return None, ""
    if not supports_balance(mode, look):
        return None, "已显影输入缺少可靠白点，保留当前白平衡"
    import rawpy
    try:
        with raw.open("rb") as stream, rawpy.imread(stream) as photo:
            if photo.color_desc != b"RGBG" or photo.num_colors != 3:
                raise ValueError("不支持的相机通道")
            gains = gains_for_white(pp.params, photo.camera_whitebalance, photo.rgb_xyz_matrix)
    except (OSError, ValueError, TypeError, IndexError, np.linalg.LinAlgError, rawpy.LibRawError) as exc:
        return None, f"保留原照白平衡（{exc}）"
    return gains, f"配方白平衡近似 · {pp.params.balance_label}"
