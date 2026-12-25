"""由未压缩 RAF 样片确认的 RAW 布局与全尺寸成片规格。"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Body:
    name: str
    width: int
    height: int
    raw_width: int
    raw_height: int
    gfx: bool = False

    @property
    def size(self):
        return self.width, self.height

    @property
    def preview_size(self):
        return (4000, 3000) if self.gfx else (4416, 2944)

    @property
    def aspect(self):
        return (4, 3) if self.gfx else (3, 2)

    @property
    def ratio(self):
        return "%d:%d" % self.aspect

    @property
    def depths(self):
        return (14, 16) if self.gfx else (14,)

    @property
    def template_hint(self):
        depth = " 或 ".join(map(str, self.depths))
        return f"横向 {self.ratio}、L、DR100、{depth} 位未压缩 RAF"


XT5 = Body("X-T5", 7728, 5152, 7872, 5196)
XM5 = Body("X-M5", 6240, 4160, 6336, 4182)
# X-T50 和 X-T5 的画幅相同，但 RAF、USB 识别与回传校验都要匹配完整型号。
XT50 = Body("X-T50", 7728, 5152, 7872, 5196)
GFX100II = Body("GFX100 II", 11648, 8736, 11808, 8754, gfx=True)
GFX100SII = Body("GFX100S II", 11648, 8736, 11808, 8754, gfx=True)
BODIES = {item.name: item for item in (XT5, XM5, XT50, GFX100II, GFX100SII)}


def model_name(value):
    """接受 USB 或命令行省略 II 前空格的写法，始终区分有无 S。"""
    name = value.strip(" \0").upper().removeprefix("FUJIFILM ").strip()
    return {"GFX100II": GFX100II.name, "GFX100SII": GFX100SII.name}.get(name, name)


class ModelMismatch(ValueError):
    """输入文件或已连接机身与本次选择不匹配。"""


def check_model(expected, actual):
    if expected and expected != actual:
        raise ModelMismatch(f"机身型号不匹配，需要 {expected}，实际为 {actual}。请更换机身或色卡。")


def lacks_reala(info):
    """未知的版本格式不猜测，最终以回传 JPEG 的 MakerNote 为准。"""
    if info.get("model") != XT5.name:
        return False
    found = re.search(r"(\d+)\.\d+", info.get("firmware", ""))
    return bool(found and int(found[1]) < 4)
