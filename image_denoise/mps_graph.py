"""把现有 NAFNet 的固定尺寸 FP32 前向图交给 macOS 系统 MPSGraph。"""
from __future__ import annotations

import ctypes
import json
from pathlib import Path
import platform
import sys

import numpy as np


LIBRARY_NAME = "libsuperbird_nafnet.dylib"


def library_path():
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return None
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "image_denoise" / LIBRARY_NAME
    return Path(__file__).resolve().parents[1] / "build" / "denoise_mpsgraph" / "arm64" / LIBRARY_NAME


class _Buffer(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_void_p), ("size", ctypes.c_size_t)]


class MPSGraphRunner:
    """一个降噪引擎拥有一个同步执行的图；模型权重在建图时一次交给系统。"""

    def __init__(self, path, model, tile_size):
        self._lib = ctypes.CDLL(str(path))
        pointer, size = ctypes.c_void_p, ctypes.c_size_t
        self._lib.naf_graph_create.argtypes = [ctypes.c_char_p, ctypes.POINTER(_Buffer), size,
                                               ctypes.c_int, pointer, size]
        self._lib.naf_graph_create.restype = pointer
        self._lib.naf_graph_predict.argtypes = [pointer, pointer, pointer, size, pointer, size]
        self._lib.naf_graph_predict.restype = ctypes.c_bool
        self._lib.naf_graph_destroy.argtypes = [pointer]
        self._lib.naf_graph_destroy.restype = None
        self._tile_size = tile_size
        self._handle = None
        # FX 描图仅在构建时进行；工作线程不修改其他 Torch 模型的调用钩子。
        plan = json.loads(path.with_name("nafnet_graph.json").read_text(encoding="utf-8"))
        if plan["schema"] != 1:
            raise ValueError("不支持的 NAFNet 计算图版本")
        weights = []
        for name in plan["weights"]:
            array = model.get_parameter(name).detach().cpu().contiguous().numpy()
            if array.dtype != np.float32:
                raise ValueError("NAFNet 计算图需要 FP32 权重")
            weights.append(array)
        buffers = (_Buffer * len(weights))(*(_Buffer(a.ctypes.data, a.nbytes) for a in weights))
        error = ctypes.create_string_buffer(1024)
        self._handle = self._lib.naf_graph_create(json.dumps(plan).encode(), buffers, len(weights),
                                                  tile_size, error, len(error))
        if not self._handle:
            raise RuntimeError(error.value.decode("utf-8", "replace") or "无法创建 NAFNet MPSGraph")

    def predict(self, tile):
        if not self._handle or tile.shape != (self._tile_size, self._tile_size, 3) or tile.dtype != np.float32:
            raise RuntimeError("NAFNet MPSGraph 分块不可用")
        pixels = np.ascontiguousarray(tile)
        output = np.empty_like(pixels)
        error = ctypes.create_string_buffer(1024)
        if not self._lib.naf_graph_predict(self._handle, pixels.ctypes.data, output.ctypes.data,
                                           pixels.nbytes, error, len(error)):
            raise RuntimeError(error.value.decode("utf-8", "replace") or "NAFNet MPSGraph 推理失败")
        return output

    def close(self):
        if self._handle:
            self._lib.naf_graph_destroy(self._handle)
            self._handle = None
