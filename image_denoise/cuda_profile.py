"""本机 CUDA 实拍校准记录，仅在相同模型、驱动及 Torch 计算设置下复用。"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .models import MODEL_SHA256

_LOG = logging.getLogger(__name__)
SCHEMA = 1
BATCH_SIZES = (1, 2, 4)


def profile_path():
    from app_common.superviewer_user_options import get_user_state_dir
    return Path(get_user_state_dir()) / "nafnet-cuda-batches.json"


def _driver_id():
    try:
        if sys.platform == "win32":
            # 系统装载的 64 位 NVIDIA 驱动更新后需要重新校准。
            dll = Path(os.environ["SystemRoot"]) / "System32" / "nvcuda.dll"
            stat = dll.stat()
            return f"{stat.st_size}:{stat.st_mtime_ns}"
        return Path("/proc/driver/nvidia/version").read_text(encoding="utf-8").splitlines()[0]
    except (OSError, KeyError, IndexError, UnicodeError):
        # 部分驱动布局（例如 WSL）仅通过 NVIDIA 工具公开驱动版本。
        try:
            probe = subprocess.run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
                                   capture_output=True, text=True, timeout=3, check=True,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return probe.stdout.strip() or None
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None


def environment(torch):
    from .engine import _TILE_OVERLAP, _TILE_SIZES
    gpu = torch.cuda.get_device_properties(torch.cuda.current_device())
    cudnn = torch.backends.cudnn
    return {
        "gpu": gpu.name, "capability": [gpu.major, gpu.minor], "vram": gpu.total_memory,
        "gpu_uuid": str(getattr(gpu, "uuid", "")), "device_index": torch.cuda.current_device(),
        "os": sys.platform, "driver": _driver_id(), "torch": str(torch.__version__),
        "cuda": torch.version.cuda, "cudnn": cudnn.version(), "cudnn_enabled": cudnn.enabled,
        "tf32": cudnn.allow_tf32, "benchmark": cudnn.benchmark,
        "conv_precision": cudnn.conv.fp32_precision,
        "deterministic": [cudnn.deterministic, torch.are_deterministic_algorithms_enabled()],
        "tf32_override": os.environ.get("NVIDIA_TF32_OVERRIDE"),
        "model_sha256": MODEL_SHA256, "tile_size": _TILE_SIZES[0], "overlap": _TILE_OVERLAP,
    }


def read_batch_size(torch):
    try:
        record = json.loads(profile_path().read_text(encoding="utf-8"))
        size = record["batch_size"]
        if (record["schema"] == SCHEMA and type(size) is int and size in (2, 4)
                and record["environment"].get("driver") and record["environment"] == environment(torch)):
            needed = record["working_bytes"]
            free, _ = torch.cuda.mem_get_info()
            reusable = torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
            if type(needed) is not int or needed <= 0 or free + reusable < needed:
                return 1
            _LOG.info("NAFNet 使用本机已校准的 CUDA 批次，每次 %d 块", size)
            return size
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RuntimeError) as exc:
        _LOG.warning("NAFNet 无法使用本机 CUDA 校准记录，采用单块：%s", exc)
    return 1


def stage_token():
    """让持久化的索尼中间像素随 CUDA 校准和驱动切换失效。"""
    if sys.platform not in ("win32", "linux"):
        return None
    try:
        record = profile_path().read_bytes()
        if json.loads(record)["batch_size"] not in (2, 4):
            return None
        # 每次切换外观都启动独立 worker。用安装文件区分运行库升级，命中缓存时不导入 Torch。
        runtime = Path(sys.executable)
        if not getattr(sys, "frozen", False):
            spec = importlib.util.find_spec("torch")
            if spec is None or not spec.origin:
                return None
            runtime = Path(spec.origin).with_name("version.py")
        stamp = runtime.stat()
        digest = hashlib.sha256(record).hexdigest()
        return [digest, _driver_id(), str(runtime), stamp.st_size, stamp.st_mtime_ns,
                os.environ.get("CUDA_VISIBLE_DEVICES"), os.environ.get("NVIDIA_TF32_OVERRIDE")]
    except (OSError, KeyError, IndexError, TypeError, ValueError):
        return None


def write_json(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
            temp = Path(stream.name)
            json.dump(record, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def save_batch_size(hardware, size, working_bytes):
    if (type(size) is not int or size not in BATCH_SIZES or type(working_bytes) is not int
            or working_bytes < 0 or (size > 1 and not working_bytes)):
        raise ValueError("无效的 CUDA 分块或显存测量值")
    path = profile_path()
    write_json(path, {"schema": SCHEMA, "environment": hardware, "batch_size": size,
                      "working_bytes": working_bytes})
    return path
