"""Camera RAW 预览、命令行与批量任务共用的不可变参数。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import json

from .sony_look_profile import PROFILE_KEY, require_standard
from .sony_look_as_shot import AS_SHOT
from .sony_pp import PictureProfile


def _percent(value, name):
    if type(value) is not int or not 0 <= value <= 100:
        raise ValueError(f"{name}须为 0 到 100 的整数")


@dataclass(frozen=True)
class LookLayers:
    base_lut: str = ""
    base_strength: int = 100
    color: int = 100
    light: int = 100
    highlights: bool = False
    protect_color: bool = False
    protect_detail: bool = False
    background: int = 90
    refine: bool = False
    pp: PictureProfile | None = None

    def __post_init__(self):
        if self.pp is not None and not isinstance(self.pp, PictureProfile):
            raise ValueError("PP 模拟参数无效")
        for key, name in (("base_strength", "基础配置强度"), ("color", "色彩强度"),
                          ("light", "明暗强度"), ("background", "背景降噪")):
            _percent(getattr(self, key), name)
        if not isinstance(self.base_lut, str) or any(type(v) is not bool for v in
                (self.highlights, self.protect_color, self.protect_detail, self.refine)):
            raise ValueError("外观配置类型无效")

    @property
    def advanced(self):
        return self.color != 100 or self.light != 100 or self.highlights or self.protect_color

    @property
    def needs_mask(self):
        return self.protect_detail or self.protect_color

    def before_brand(self):
        return replace(self, color=100, light=100, highlights=False, protect_color=False,
                       refine=self.refine and self.protect_detail)

    @property
    def active_pp(self):
        return self.pp if self.pp and self.pp.active else None

    def before_pp(self):
        return replace(self.before_brand(), pp=None)

    def to_dict(self):
        data = asdict(self)
        if self.pp is None:
            del data["pp"]  # 不改变旧配方的序列化和底图签名
        return data

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise ValueError("外观配置须为对象")
        data = value.copy()
        if data.get("pp") is not None:
            data["pp"] = PictureProfile.read(data["pp"])
        return cls(**data)

    @classmethod
    def read(cls, text):
        try:
            return cls.from_dict(json.loads(text))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"无效的外观配置（{exc}）") from exc


DEFAULT_LAYERS = LookLayers()


@dataclass(frozen=True)
class LookRecipe:
    """跨照片保存处理参数。输入、输出路径和蒙版都必须按当前照片重新解析。"""

    mode: str = "denoise"
    look: str = "none"
    luma: int = 60
    chroma: int = 98
    detail: str = "adaptive"
    sharpen: int = 40
    brand: str = ""
    strength: int = 100
    layers: LookLayers = DEFAULT_LAYERS
    fmt: str = "png"

    def __post_init__(self):
        from .sony_capture_info import LOOK_LABELS
        for value, name in ((self.luma, "亮度降噪"), (self.chroma, "彩噪降噪"),
                            (self.sharpen, "自适应锐化"), (self.strength, "LUT 强度")):
            _percent(value, name)
        if self.mode not in ("raw", "denoise", "external", "acr", "heif") or self.fmt not in ("png", "png8", "tiff", "jpeg"):
            raise ValueError("配方的来源或输出格式无效")
        if self.look not in ("none", AS_SHOT, *LOOK_LABELS) or not isinstance(self.brand, str):
            raise ValueError("配方中的机内外观或品牌风格无效")
        if ((self.look == AS_SHOT and self.mode not in ("raw", "heif"))
                or (self.mode == "heif" and self.look != AS_SHOT) or (self.look == "none" and self.mode == "acr")):
            raise ValueError("配方的像素来源与机内外观不兼容")
        if self.detail not in ("adaptive", "classic", "off") or self.detail != "off" and (
                self.mode != "denoise" or self.look != "none"):
            raise ValueError("细节增强需要标准 RAW 内置降噪")
        if self.detail == "classic" and (self.luma, self.chroma) != (60, 98):
            raise ValueError("经典细节增强预设需要亮度 60% 和彩噪 98%")
        if self.layers.protect_detail and self.detail != "adaptive":
            raise ValueError("智能主体保护需要自适应细节增强")
        if self.layers.base_lut == PROFILE_KEY:
            require_standard(self.mode, self.look)

    def to_json(self):
        return json.dumps(dict(asdict(self), layers=self.layers.to_dict()), ensure_ascii=False, separators=(",", ":"))

    @property
    def supports_heif(self):
        """可移用标准显影后的色表和 PP，但不能丢弃配方指定的 RAW 降噪、机内表或 DCP。"""
        return (self.mode in ("raw", "heif") and self.look in ("none", AS_SHOT)
                and self.layers.base_lut != PROFILE_KEY)

    def for_heif(self):
        if not self.supports_heif:
            raise ValueError("该配方需要 RAW 显影，请选择 ARW 原片")
        return self if self.mode == "heif" else replace(self, mode="heif", look=AS_SHOT)

    @classmethod
    def read(cls, text):
        try:
            data = json.loads(text)
            data["layers"] = LookLayers.from_dict(data["layers"])
            return cls(**data)
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"无效的外观配方（{exc}）") from exc


BUILTIN_RECIPES = {
    "自适应 · 60 / 98 / 40": LookRecipe(),
    "纯降噪 · 60 / 98": LookRecipe(detail="off"),
    "A1M2 · Adobe Color 近似": LookRecipe(layers=LookLayers(base_lut=PROFILE_KEY)),
    "拍鸟标准": LookRecipe(layers=LookLayers(protect_detail=True)),
    "A1M2 · 拍鸟轻调色": LookRecipe(
        brand="bird_n", strength=32,
        layers=LookLayers(base_lut=PROFILE_KEY, protect_detail=True, refine=True, color=82,
                          light=30, highlights=True, protect_color=True)),
    "高 ISO 林鸟": LookRecipe(luma=72, chroma=100, sharpen=35,
                             layers=LookLayers(protect_detail=True, background=96, refine=True)),
    "白羽高光保护": LookRecipe(brand="bird_n", strength=30,
                             layers=LookLayers(protect_detail=True, protect_color=True, light=25, highlights=True)),
    "富士淡色": LookRecipe(brand="fuji-astia-100f", strength=30,
                          layers=LookLayers(protect_detail=True, light=20, highlights=True)),
}
