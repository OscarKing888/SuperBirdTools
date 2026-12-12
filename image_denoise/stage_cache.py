"""跨照片复用全强度 NAFNet 输出。默认关闭，只在本机用户缓存目录保存像素。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import tempfile
import time

import numpy as np

from .types import check_cancelled

_LOG = logging.getLogger(__name__)
_GB = 1024**3
_FILE = re.compile(r"[0-9a-f]{64}-[0-9a-f]{64}\.npy\Z")


def cache_root():
    from app_common.superviewer_user_options import get_user_state_dir
    return Path(get_user_state_dir()) / "Cache" / "Denoise-v1"


def _runtime_token():
    """缓存命中不加载 Torch，同时区分本机推理桥接库、分块和可见设备变化。"""
    from .engine import _TILE_OVERLAP, _TILE_SIZES
    from .mps_graph import library_path

    library = library_path()
    version = None
    if library:
        try:
            stat = library.stat()
            version = [stat.st_size, stat.st_mtime_ns]
        except OSError:
            pass
    return (platform.system(), platform.machine(), platform.release(), _TILE_SIZES, _TILE_OVERLAP, version,
            os.environ.get("CUDA_VISIBLE_DEVICES"), os.environ.get("NVIDIA_TF32_OVERRIDE"))


def _checksum(array, stop):
    digest = hashlib.sha256()
    for row in range(0, len(array), 256):
        check_cancelled(stop)
        digest.update(memoryview(np.ascontiguousarray(array[row:row + 256])).cast("B"))
    return digest.hexdigest()


class PredictionCache:
    def __init__(self, gigabytes, *, directory=None, cancelled=None):
        if type(gigabytes) is not int or not 0 <= gigabytes <= 256:
            raise ValueError("降噪缓存容量须为 0–256 GB")
        self.limit = gigabytes * _GB
        self.root = Path(directory) if directory is not None else cache_root()
        self.stop = cancelled

    def trim(self, *, reserve=0):
        """按最近命中顺序保留。其他进程在 Windows 正映射的文件稍后再清理。"""
        size, items = 0, []
        try:
            for path in self.root.iterdir():
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    stat = path.stat()
                    if _FILE.fullmatch(path.name):
                        items.append((stat.st_mtime_ns, path, stat.st_size))
                    elif re.fullmatch(r"pending-[a-zA-Z0-9_-]+\.tmp", path.name) and time.time() - stat.st_mtime > 3600:
                        path.unlink()
                except OSError:
                    continue
        except FileNotFoundError:
            return 0
        for _, path, amount in sorted(items, reverse=True):
            if size + amount + reserve > self.limit:
                try:
                    path.unlink(missing_ok=True)
                    continue
                except OSError:
                    pass
            size += amount
        return size

    def get(self, stage, signature, shape, dtype, compute):
        if not self.limit:
            return compute()
        from .models import MODEL_SHA256
        import importlib.metadata

        def version(name):
            try:
                return importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                return ""

        # 缓存只认同一输入、引擎及模型；显影参数在推理之后混合，不参与键。
        identity = ("v1", MODEL_SHA256, _runtime_token(), version("torch"), version("rawpy"), np.__version__,
                    stage, signature, tuple(shape), np.dtype(dtype).str)
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        size = int(np.prod(shape)) * np.dtype(dtype).itemsize
        if size + 256 > self.limit:
            return compute()
        try:
            for path in self.root.glob(key + "-*.npy"):
                if not _FILE.fullmatch(path.name) or path.is_symlink():
                    continue
                try:
                    if size < path.stat().st_size <= size + 256:
                        data = np.load(path, mmap_mode="c", allow_pickle=False)
                        if (data.shape == shape and data.dtype == dtype and data.flags.c_contiguous
                                and _checksum(data, self.stop) == path.stem[65:]):
                            os.utime(path, None)
                            return data
                        del data
                    path.unlink(missing_ok=True)
                except (OSError, ValueError, EOFError):
                    continue
        except OSError:
            pass
        pixels = compute()
        if pixels.shape != shape or pixels.dtype != dtype:
            return pixels
        temp = None
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.trim(reserve=size + 256) + size + 256 > self.limit:
                return pixels
            if shutil.disk_usage(self.root).free < size + 2 * _GB:
                return pixels
            checksum = _checksum(pixels, self.stop)
            with tempfile.NamedTemporaryFile(prefix="pending-", suffix=".tmp", dir=self.root, delete=False) as stream:
                temp = Path(stream.name)
                np.save(stream, np.ascontiguousarray(pixels), allow_pickle=False)
            check_cancelled(self.stop)
            temp.replace(self.root / f"{key}-{checksum}.npy")
            self.trim()
        except OSError as exc:
            _LOG.debug("无法持久化降噪缓存：%s", exc)
        finally:
            if temp:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
        return pixels
