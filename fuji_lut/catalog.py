"""将已入库的富士机身采集结果按胶片、机型、批次索引，不改变色表 ID。"""
from __future__ import annotations

from dataclasses import dataclass
import re

from app_common.photo_edit.brand_luts import X100VI_LUTS, XT5_LUTS, XT5_TAG
from app_common.photo_edit.local_luts import LOCAL_LABEL_PREFIX

from .chart import FILMS
from .models import BODIES, model_name


@dataclass(frozen=True)
class Group:
    model: str
    tag: str
    variant: str = ""

    @property
    def label(self):
        return self.tag + (f" ({self.variant})" if self.variant else "")

    @property
    def batch(self):
        return self.tag.split(" · ", 1)[0]


BUILTIN = Group("X100VI", "DR100 实测 · RAWmakase")
XT5_FIT = Group("X-T5", XT5_TAG)
# X100VI 显示名有 Classic Neg. 和 PRO Neg. Hi，机身采集清单的写法不带点。
BUILTIN_FILMS = {key: name.replace(".", "") for key, name in X100VI_LUTS.items()}
_CAPTURE = re.compile(r"(\S+(?: II)?) (?:【([^【】]+)】 )?(.+?) sRGB 33(?: \([0-9a-f]{8}\))?")


def capture(text):
    """只认采集工具的完整命名格式，避免把普通的富士模拟预设当成机身测量。"""
    match = _CAPTURE.fullmatch(text.removeprefix(LOCAL_LABEL_PREFIX))
    if not match:
        return None
    model, tag, film = match.groups()
    model = model_name(model)
    film = film.replace(".", "")
    if model not in BODIES or film not in FILMS:
        return None
    return Group(model, tag or "未标记"), film


class FilmCatalog:
    def __init__(self, labels, titles):
        self.entries = {}
        self.groups = {}
        for group, films in ((BUILTIN, X100VI_LUTS), (XT5_FIT, XT5_LUTS)):
            self.groups[group] = {}
            for key, name in films.items():
                film = name.replace(".", "")
                self.entries[key] = (group, film)
                self.groups[group][film] = key
        for key, name in labels.items():
            if not key.startswith("local-"):
                continue
            found = capture(titles.get(key, "")) or capture(name)
            if found:
                group, film = found
                # 同名重采或多份未标记的旧文件都要可达，不能覆盖已有 ID。
                if film in self.groups.get(group, {}):
                    group = Group(group.model, group.tag, key[6:14])
                self.groups.setdefault(group, {})[film] = key
                self.entries[key] = (group, film)
        self.models = {}
        for group in self.groups:
            self.models.setdefault(group.model, []).append(group)

    def matches(self, film):
        return [self.groups[g][film] for groups in self.models.values()
                for g in groups if film in self.groups[g]]

    def preferred(self, model, film, current, remembered=None):
        """在有这款胶片的组里先保留完整批次，再匹配跨机型同名 Tag。"""
        options = [g for g in self.models[model] if film in self.groups[g]]
        for group in (current, remembered):
            if group in options:
                return group
        return next((g for g in options if g.batch == current.batch), options[0] if options else None)
