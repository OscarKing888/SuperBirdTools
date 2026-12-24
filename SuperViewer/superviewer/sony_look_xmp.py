"""手动保存／恢复显影配方。原片保存可编辑快照，成片只携带已烘焙记录。"""
from __future__ import annotations

import json
from pathlib import Path

from app_common.exif_io.photo_meta import PhotoMetaDataXMP
from app_common.photo_edit.storage import BAKED_FIELD, LOOK_FIELD, fingerprint
from .sony_look_as_shot import is_heif
from .sony_look_recipe import LookLayers, LookRecipe


def development_recipe(record, fmt="png"):
    """按实际发布强度还原用户配方，避免把预览缓存中的 100% 端点写成最终值。"""
    preset = record.get("denoise_detail_preset")
    detail = ("adaptive" if "denoise_sharpen_amount" in record else "classic") if preset else "off"
    luma, chroma = record.get("denoise_strengths", (60, 98))
    return LookRecipe(mode=record["mode"], look=record["look"], luma=luma, chroma=chroma,
                      detail=detail, sharpen=record.get("denoise_sharpen_amount", 40),
                      brand=record.get("brand_lut", ""), strength=record.get("brand_lut_strength", 100),
                      layers=LookLayers.read(record.get("look_layers", "{}")), fmt=fmt)


def baked_look(raw, record, fmt):
    from app_common.photo_edit.model import Recipe

    development = {"look_recipe": json.loads(development_recipe(record, fmt).to_json()),
                   "pp_wb_note": record.get("pp_wb_note", "")}
    return json.dumps(dict(schema=1, baked=True, source=str(Path(raw).resolve()),
                           sourceFingerprint=fingerprint(raw), recipe=Recipe().to_dict(),
                           input=dict(mode="camera-raw", development=development), cameraCrop=None),
                      ensure_ascii=False, separators=(",", ":"))


def save_look(raw, recipe, cancelled):
    from app_common.image_processing_types import check_cancelled

    raw = Path(raw)
    direct = is_heif(raw)
    if direct:
        recipe = recipe.for_heif()
    elif raw.suffix.lower() != ".arw" or recipe.mode == "heif":
        raise ValueError("请选择与配方对应的 ARW 或 HEIF 原片")
    snapshot = json.loads(recipe.to_json())

    def update(previous):
        check_cancelled(cancelled)
        if previous is not None and (not isinstance(previous, dict) or previous.get("schema") != 1):
            raise ValueError("无法覆盖未知版本的外观配方")
        # 机身同时记录的 ARW 和 HIF 会共用同名侧车，手动保存时只替换当前来源。
        state = dict(previous or {"schema": 1})
        state["heif_recipe" if direct else "recipe"] = snapshot
        return state

    PhotoMetaDataXMP().update_json_field(str(raw), LOOK_FIELD, update)
    return raw.with_suffix(".xmp").name


def read_look(path, cancelled, *, prefer_heif=False):
    from app_common.image_processing_types import check_cancelled

    check_cancelled(cancelled)
    meta = PhotoMetaDataXMP()
    saved = meta.read_json_field(str(path), LOOK_FIELD)
    if saved is not None:
        if not isinstance(saved, dict) or saved.get("schema") != 1:
            raise ValueError("不支持的外观配方版本")
        direct = is_heif(path) or prefer_heif
        recipe = saved.get("heif_recipe" if direct else "recipe")
        if recipe is None and Path(path).suffix.lower() == ".xmp":
            recipe = saved.get("recipe" if direct else "heif_recipe")
        if recipe is None:
            raise ValueError("XMP 中没有为当前来源保存的外观配方")
    else:
        baked = meta.read_json_field(str(path), BAKED_FIELD)
        if not isinstance(baked, dict) or baked.get("baked") is not True:
            raise ValueError("XMP 中没有可恢复的显影配方")
        try:
            recipe = baked["input"]["development"]["look_recipe"]
        except (KeyError, TypeError):
            raise ValueError("成片没有可恢复的显影快照") from None
    check_cancelled(cancelled)
    return LookRecipe.read(json.dumps(recipe))
