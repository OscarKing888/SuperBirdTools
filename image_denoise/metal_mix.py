"""在 Apple 芯片的后台工作线程上试用系统 Metal，旧程序库可继续走整数 CPU 路径。"""
from __future__ import annotations

import ctypes
from functools import lru_cache
import logging

import numpy as np

from .mps_graph import library_path


@lru_cache(maxsize=1)
def _function():
    path = library_path()
    if not path:
        return None
    try:
        mix = ctypes.CDLL(str(path)).sb_lut_mix
    except (OSError, AttributeError):
        return None
    ptr = ctypes.c_void_p
    mix.argtypes = [ptr, ptr, ptr, ctypes.c_size_t, ctypes.c_uint, ctypes.c_bool]
    mix.restype = ctypes.c_bool
    return mix


def mix_band(base, styled, strength, high_byte):
    mix = _function()
    if (mix is None or base.dtype != np.uint16 or styled.dtype != np.uint16 or base.shape != styled.shape
            or not (base.flags.c_contiguous and styled.flags.c_contiguous)):
        return None
    out = np.empty(base.shape, dtype=np.uint8 if high_byte else np.uint16)
    if mix(base.ctypes.data, styled.ctypes.data, out.ctypes.data, base.size, strength, high_byte):
        return out
    return None


def available():
    return _function() is not None


@lru_cache(maxsize=1)
def _quantizer():
    path = library_path()
    if not path:
        return None
    try:
        rgb8 = ctypes.CDLL(str(path)).sb_shadow_rgb8
    except (OSError, AttributeError):
        return None
    ptr = ctypes.c_void_p
    rgb8.argtypes = [ptr, ptr, ctypes.c_uint, ctypes.c_uint, ptr, ctypes.c_size_t]
    rgb8.restype = ctypes.c_bool
    return rgb8


def shadow_band(pixels):
    rgb8 = _quantizer()
    if (not rgb8 or pixels.dtype != np.uint16 or not pixels.flags.c_contiguous
            or pixels.ndim != 3 or pixels.shape[2] != 3):
        return None
    out = np.empty(pixels.shape, dtype=np.uint8)
    error = ctypes.create_string_buffer(2048)
    h, w = pixels.shape[:2]
    if rgb8(pixels.ctypes.data, out.ctypes.data, w, h, error, len(error)):
        return out
    if error.value:
        logging.getLogger(__name__).warning("Metal 暗部量化不可用：%s", error.value.decode("utf-8", "replace"))
    return None


@lru_cache(maxsize=1)
def verified_shadow():
    """每个进程首次使用前以包含暗阶边界和取整误差的条带校验实际驱动。"""
    if _quantizer() is None:
        return False
    from .shadow_chroma import _rgb8

    sample = np.random.default_rng(37).integers(0, 65536, (61, 197, 3), dtype=np.uint16)
    sample[:, :151] = sample[:, :151] % 684 + 29 * 257
    sample[:, 75:151, 0] += 6 * 257
    actual = shadow_band(sample)
    return actual is not None and np.array_equal(actual, _rgb8(sample))
