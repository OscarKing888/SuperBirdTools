# -*- coding: utf-8 -*-
"""从 Sony ARW 原图的相机标签读取压缩方式与记录尺寸。"""
from functools import lru_cache
import json
import os

from app_common.exif_io import get_exiftool_executable_path
from app_common.exif_io.exiftool_runner import run_exiftool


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


def read_arw_compression(path: str) -> str:
    stat = os.stat(path)
    return _read_cached(path, stat.st_size, stat.st_mtime_ns)


@lru_cache(maxsize=256)
def _read_cached(path: str, size: int, mtime_ns: int) -> str:
    executable = get_exiftool_executable_path()
    if not executable:
        raise OSError("未找到 ExifTool")
    result = run_exiftool(executable, [
        "-charset", "filename=UTF8", "-fast", "-j", "-G1", "-n", "-Sony:Quality",
        "-Sony:RAWFileType", "-SubIFD:SonyRawFileType", "-SubIFD:Compression", "-IFD0:Compression", path,
    ], text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise OSError(result.stderr or "读取 Sony ARW 元数据失败")
    return compression_label(json.loads(result.stdout)[0])
