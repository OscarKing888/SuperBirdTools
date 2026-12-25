"""将调色步骤中的内置特效也作为显影风格提供，旧配方的原生 ID 不变。"""
from functools import lru_cache
import json

from app_common.photo_edit.native import backend


@lru_cache(maxsize=1)
def effect_labels():
    # 显影配方的品牌和个人库有自己的 ID 空间，前缀仅用于显影层。
    try:
        effects = json.loads(backend().info_json())["looks"]
    except (ImportError, OSError, RuntimeError):
        # 缺少可选原生模块时调色页仍可打开，原有表单显示诊断信息。
        return {}
    return {f"effect-{key}": label for key, label, *_ in effects}


@lru_cache(maxsize=2)
def effect_cube(key):
    if key not in effect_labels():
        raise ValueError(f"未知内置滤镜：{key}")
    lookup = json.loads(backend().load_lut_json("", b"", key.removeprefix("effect-")))
    return {field: lookup[field] for field in ("name", "size", "lut")}
