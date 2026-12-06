# -*- coding: utf-8 -*-
"""读取索尼原片记录的创意外观和 ARW 压缩级别。"""
from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path


SONY_CAPTURE_EXTENSIONS = frozenset({".arw", ".hif"})
# 显影器使用相机外观表的名称；信息面板和显影器共用相机菜单的缩写。
LOOK_LABELS = {"Standard": "ST", "Vivid": "VV", "Neutral": "NT", "Portrait": "PT",
               "FL": "FL", "FL2": "FL2", "FL3": "FL3", "VV2": "VV2",
               "IN": "IN", "SH": "SH", "BW": "BW", "Sepia": "SE"}
_EXIF_LOOK_CODES = {name.casefold(): code for name, code in LOOK_LABELS.items()}
_EXIF_LOOK_CODES.update((code.casefold(), code) for code in LOOK_LABELS.values())
_EXIF_LOOK_CODES.update({"vivid 2": "VV2", "b&w": "BW"})


@dataclass(frozen=True)
class SonyCaptureInfo:
    compression: str = ""
    creative_look: str = ""


def creative_look_code(record: dict) -> str:
    # 只认相机记录的拍摄外观。ARW 还可能内置整套可选外观表，XMP 也可能记录后期所选外观。
    style = record.get("Sony:CreativeStyle")
    if style is None or style == "":
        style = record.get("Sony:ColorMode")
    return _EXIF_LOOK_CODES.get(str(style).strip().casefold(), "")


def compression_label(record: dict) -> str:
    # 两个 RAW 类型标签的数值定义不同；SubIFD 描述实际存储的 RAW 数据。
    mode = {0: "未压缩", 1: "未压缩", 2: "有损", 3: "无损", 4: "无损", 6: "有损"}.get(
        record.get("SubIFD:SonyRawFileType"))
    if mode is None:
        mode = {0: "有损", 1: "未压缩", 2: "无损", 3: "有损"}.get(record.get("Sony:RAWFileType"))
    if mode is None:
        # 旧机型可能只记录 TIFF 压缩编码。预览 JPEG 有自己的 Compression。
        mode = {32767: "有损", 1: "未压缩"}.get(record.get("SubIFD:Compression"))
    if mode is None and record.get("IFD0:Compression") == 32767:
        mode = "有损"
    if mode == "无损":
        # 0x202e 的第一项为 RAW 档位，第二项为随拍 JPEG 质量。
        # 单值的旧 Sony:Quality 同名但语义不同，不能据此推断 L 档。
        quality = str(record.get("Sony:Quality", "")).split()
        if len(quality) == 2:
            size = {"1": "L", "2": "S", "3": "M"}.get(quality[0])
            if size:
                return f"无损 {size}"
    return mode or "压缩未知"


def read_sony_capture_info(path: str) -> SonyCaptureInfo:
    if Path(path).suffix.lower() not in SONY_CAPTURE_EXTENSIONS:
        return SonyCaptureInfo()
    stat = os.stat(path)
    return _read_cached(path, stat.st_size, stat.st_mtime_ns)


@lru_cache(maxsize=256)
def _read_cached(path: str, size: int, mtime_ns: int) -> SonyCaptureInfo:
    from app_common.exif_io import get_exiftool_executable_path
    from app_common.exif_io.exiftool_runner import run_exiftool

    executable = get_exiftool_executable_path()
    if not executable:
        raise OSError("未找到 ExifTool")
    is_arw = Path(path).suffix.lower() == ".arw"
    # CreativeStyle 有多个编码表，交给 ExifTool 解读。只有压缩字段需要原始数值。
    args = ["-charset", "filename=UTF8", "-fast", "-j", "-G1", "-Sony:CreativeStyle", "-Sony:ColorMode"]
    if is_arw:
        args.extend(("-Sony:Quality#", "-Sony:RAWFileType#", "-SubIFD:SonyRawFileType#",
                     "-SubIFD:Compression#", "-IFD0:Compression#"))
    result = run_exiftool(executable, [*args, path], text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise OSError(result.stderr or "读取索尼原片元数据失败")
    record = json.loads(result.stdout)[0]
    return SonyCaptureInfo(compression_label(record) if is_arw else "", creative_look_code(record))
