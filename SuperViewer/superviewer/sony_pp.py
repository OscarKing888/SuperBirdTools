"""Sony PP 模拟 v1。菜单快照、验证和控件共用范围，映射系数独立于五份配方。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache

import numpy as np


VERSION = 1
DEFAULT_ID = "reala_ace_a"
# 白平衡轴用有符号菜单单位，正方向是琥珀和绿。范围和步长是本模拟器的限制。
FIELDS = {
    "black": ("黑色等级", -15, 15),
    "gamma": ("伽玛", "Still", "Movie"),
    "bg_range": ("黑伽玛范围", "Wide", "Middle", "Narrow"),
    "bg_level": ("黑伽玛等级", -7, 7),
    "knee": ("膝点模式", "Auto", "Manual"),
    "point_pct": ("膝点 (%)", 75, 105),
    "slope": ("斜率", -5, 5),
    "color_mode": ("色彩模式", "Still", "Movie"),
    "saturation": ("饱和度", -32, 32),
    "phase": ("色彩相位", -7, 7),
    **{key: (f"浓度 · {label}", -7, 7) for key, label in zip("RGBCMY", ("红", "绿", "蓝", "青", "品红", "黄"))},
    "kelvin": ("参考色温 (K)", 2500, 9900),
    "ab": ("B 蓝 − / A 琥珀 +", -9, 9),
    "gm": ("M 品红 − / G 绿 +", -9, 9),
    "detail": ("细节等级", -7, 7),
    "adjust": ("细节调整", "Auto", "Manual"),
    "vh": ("V/H 平衡", -2, 2),
    "bw": ("B/W 类型", 1, 5),
    "limit": ("限制", 0, 7),
    "crispening": ("Crispening", 0, 7),
    "highlight": ("高亮细节", 0, 4),
}


@dataclass(frozen=True)
class PPParams:
    black: int
    gamma: str
    bg_range: str
    bg_level: int
    knee: str
    point_pct: int | None
    slope: int | None
    color_mode: str
    saturation: int
    phase: int
    R: int
    G: int
    B: int
    C: int
    M: int
    Y: int
    kelvin: int
    ab: float
    gm: float
    detail: int
    adjust: str
    vh: int
    bw: int
    limit: int
    crispening: int
    highlight: int

    def __post_init__(self):
        for key, (label, low, *options) in FIELDS.items():
            value = getattr(self, key)
            if key in ("point_pct", "slope") and self.knee == "Auto":
                valid = value is None
            elif isinstance(low, str):
                valid = value in (low, *options)
            elif key in ("ab", "gm"):
                valid = type(value) in (int, float) and low <= value <= options[0] and value * 4 % 1 == 0
            else:
                valid = type(value) is int and low <= value <= options[0]
            if not valid:
                raise ValueError(f"PP 模拟的{label}无效")

    def edit(self, key, value):
        if key == "knee":
            return replace(self, knee=value, point_pct=75 if value == "Manual" else None,
                           slope=4 if value == "Manual" else None)
        return replace(self, **{key: value})

    @property
    def balance_label(self):
        def axis(value, positive, negative):
            return f"{positive if value > 0 else negative}{abs(value):g}" if value else "0"
        return f'{self.kelvin} K · {axis(self.ab, "A", "B")} · {axis(self.gm, "G", "M")}'

    def color_key(self):
        # 细节只存档。白平衡在 RAW 解码时处理，不能二次写入色表。
        return {key: value for key, value in asdict(self).items() if key in COLOR_FIELDS}


COLOR_FIELDS = ("black", "gamma", "bg_range", "bg_level", "knee", "point_pct", "slope",
                "color_mode", "saturation", "phase", *"RGBCMY")
_A = (0, "Manual", 2, 3, 7, 7, 4)
_B = (-7, "Manual", 2, 1, 0, 7, 4)
PRESETS = {
    "reala_ace_a": PPParams(2, "Still", "Wide", 2, "Auto", None, None, "Still",
                            10, -1, -2, 7, 4, 2, -4, 2, 3900, 7, 0, *_A),
    "provia_a": PPParams(2, "Still", "Wide", -7, "Manual", 75, 4, "Still",
                         2, 1, 1, 7, 0, 3, 2, 1, 4000, 7, -.25, *_A),
    "astia_a": PPParams(-8, "Movie", "Middle", -7, "Manual", 75, 4, "Still",
                        5, 0, 0, 2, 3, 2, -7, 0, 4100, 7, -.25, *_A),
    "reala_ace_b": PPParams(-10, "Movie", "Wide", 7, "Manual", 75, 2, "Movie",
                            4, -2, -4, 7, 7, 7, 7, -4, 5500, -1, 1, *_B),
    "astia_b": PPParams(-4, "Still", "Middle", 4, "Manual", 75, 4, "Movie",
                        0, 0, 0, 2, 4, 2, -7, -1, 4000, 7, -.5, *_B),
}


def preset_label(key):
    return key.upper().replace("_", " ")


@dataclass(frozen=True)
class PictureProfile:
    preset: str
    params: PPParams
    strength: int = 100
    use_wb: bool = False
    enabled: bool = True
    custom: bool = False
    version: int = VERSION

    def __post_init__(self):
        if not isinstance(self.preset, str) or self.preset not in PRESETS or not isinstance(self.params, PPParams):
            raise ValueError("无效的 PP 预设或参数快照")
        if type(self.version) is not int or self.version != VERSION:
            raise ValueError("不支持的 PP 模拟版本")
        if type(self.strength) is not int or not 0 <= self.strength <= 100:
            raise ValueError("PP 强度须为 0 到 100 的整数")
        if any(type(v) is not bool for v in (self.use_wb, self.enabled, self.custom)):
            raise ValueError("PP 模拟开关无效")

    @classmethod
    def select(cls, key=DEFAULT_ID, **kwargs):
        if key not in PRESETS:
            raise ValueError("未知的 PP 预设")
        return cls(key, PRESETS[key], **kwargs)

    @classmethod
    def read(cls, value):
        data = dict(value)
        if "version" not in data or "params" not in data:
            raise ValueError("PP 模拟缺少版本或快照")
        data["params"] = PPParams(**data["params"])
        return cls(**data)

    @property
    def active(self):
        return self.enabled and self.strength > 0

    @property
    def label(self):
        return preset_label(self.preset) + (" · 自定义" if self.custom else "")


def tone(y, params):
    """直接作用于已编码的 SDR 亮度 Y′。各项保持单调，不再施加一次相机 OETF。"""
    p = params
    contrast = .16 if p.gamma == "Still" else -.14
    y = y + contrast * y * (1 - y) * (2*y - 1)
    # 黑位在约 10% 处影响最大，保留黑点。黑伽玛范围控制影响从暗部衰减的速度。
    y = y + .036 * p.black * y * (1 - y)**9
    power = {"Wide": 3, "Middle": 5, "Narrow": 8}[p.bg_range]
    y = y + .065 * p.bg_level * y * (1 - y)**power
    if p.knee == "Auto":
        if p.gamma == "Still":
            return y
        point, slope = .90, 2  # Movie 自动膝点的静态近似
    else:
        point, slope = p.point_pct / 100, p.slope
    if slope == 5 or point >= 1:
        return y
    # 膝点处一阶导数为 1。越靠近白端，压缩越强，斜率始终大于零。
    delta = np.maximum(y - point, 0)
    return y - delta + delta / (1 + .085 * (5 - slope) * delta / (1 - point))


def reference(rgb, params):
    """浮点参考模型，输入输出均为 [0,1] 的非线性 sRGB，末维是 R、G、B。"""
    rgb = np.asarray(rgb, dtype=np.float64)
    r, g, b = np.moveaxis(rgb, -1, 0)
    y = rgb @ np.array([.2126, .7152, .0722])
    # 对手色平面：纯红在 0°，六种标准色相隔 60°。用重叠圆周权重调整明度。
    u, v = r - (g + b) * .5, (g - b) * (np.sqrt(3) / 2)
    angle = np.arctan2(v, u)
    chroma = np.hypot(u, v)
    gate = chroma**2 / (chroma**2 + .18**2)
    depth = weight = 0.
    for index, name in enumerate("RYGCBM"):
        w = (.5 + .5 * np.cos(angle - index * np.pi / 3))**8
        depth = depth + w * getattr(params, name)
        weight = weight + w
    light = tone(y, params)
    light -= .037 * (depth / weight) * gate * light * (1 - light)

    # 色彩模式独立于伽玛。相位在色度平面旋转，饱和度不移动中性轴。
    if params.color_mode == "Movie":
        u, v = .94*u + .025*v, .96*v - .015*u
    phase = np.radians(params.phase * 1.5)
    scale = 1 + params.saturation * (.014 if params.saturation >= 0 else 1/32)
    a = (u*np.cos(phase) - v*np.sin(phase)) * scale
    d = (v*np.cos(phase) + u*np.sin(phase)) * scale / np.sqrt(3)
    residual = np.stack((a, d, -d), axis=-1)
    residual -= (residual @ np.array([.2126, .7152, .0722]))[..., None]
    # 高色度先整体收缩，再用两个平滑正部函数之差软限幅。中性轴宽度为零。
    # 避免以接近 0 的明度作除数，尤其是饱和蓝和黄色边界的格点之间。
    result = light[..., None] + residual / (1 + .09 * chroma[..., None]**2)
    width2 = .055**2 * gate[..., None]
    bounded = .5 * (1 + np.sqrt(result**2 + width2) - np.sqrt((result - 1)**2 + width2))
    # 对角线上的灰色样本也会插值到旁边六个非灰格点。首格使用同一条逐通道
    # 单调曲线，之后平滑过渡，避免高光和近黑的灰阶沾色或反转。
    t = np.clip((chroma[..., None] - 1/32) / .12, 0, 1)
    blend = t*t*(3 - 2*t)
    return tone(rgb, params) * (1 - blend) + bounded * blend


@lru_cache(maxsize=4)
def cube(params):
    """与共享 ColorLookup 的 .cube 顺序一致，红轴变化最快。"""
    grid = np.linspace(0, 1, 33)
    rgb = np.stack(np.meshgrid(grid, grid, grid, indexing="ij"), axis=-1).reshape(-1, 3)[:, ::-1]
    return {"name": f"Sony PP v{VERSION}", "size": 33, "lut": reference(rgb, params).ravel().tolist()}
