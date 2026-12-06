# -*- coding: utf-8 -*-
"""只需 ARW 压缩级别的调用方沿用原接口。"""
from .sony_capture_info import compression_label, read_sony_capture_info

__all__ = ["compression_label", "read_arw_compression"]


def read_arw_compression(path: str) -> str:
    return read_sony_capture_info(path).compression or "压缩未知"
