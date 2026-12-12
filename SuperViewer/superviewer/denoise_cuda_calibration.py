"""用真实照片在目标 NVIDIA 设备上校准完整的 FP32 NAFNet 分块降噪。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

from image_denoise.cuda_profile import BATCH_SIZES, environment, profile_path, save_batch_size, write_json
from image_denoise.engine import DenoiseEngine, _tile_starts, _TILE_OVERLAP, _TILE_SIZES

# 相对原单块输出，平均最多一个 16 位码值，每个通道最多一个 8 位显示码值。
MAX_MEAN_CODES = 1.
MAX_CHANNEL_CODES = 257
MIN_TIME_SAVING = .05


def _compare(reference_path, pixels, *, baseline):
    """分带写入、读回单块母片。两次推理不必在内存中同时保留两张大图。"""
    if baseline:
        reference = np.lib.format.open_memmap(reference_path, mode="w+", dtype=np.uint16, shape=pixels.shape)
    else:
        reference = np.load(reference_path, mmap_mode="r", allow_pickle=False)
        if pixels.shape != reference.shape:
            raise ValueError("分块推理改变了成片尺寸")
    peak = total = changed = 0
    for start in range(0, len(pixels), 64):
        rows = slice(start, start + 64)
        values = pixels[rows]
        if values.dtype != np.uint16:
            values = np.rint(values * 65535).astype(np.uint16)
        if baseline:
            reference[rows] = values
        else:
            diff = np.abs(reference[rows].astype(np.int32) - values)
            peak = max(peak, int(diff.max()))
            total += int(diff.sum(dtype=np.int64))
            changed += int(np.count_nonzero(diff))
    if baseline:
        reference.flush()
    mean = total / pixels.size
    return {"mean_abs_u16": mean, "max_abs_u16": peak, "unchanged_pct": 100 * (1 - changed / pixels.size),
            "passed": mean <= MAX_MEAN_CODES and peak <= MAX_CHANNEL_CODES}


def _photo_renderer(path):
    if path.suffix.lower() == ".arw":
        from .sony_look_worker import catalogue, default_camera_look, native_pixels
        info = catalogue(path)
        look = "FL" if "FL" in info["looks"] else default_camera_look(info)
        return f"Camera RAW / {look}", lambda predict: native_pixels(
            path, look, info, denoise=True, denoise_predict=predict,
        )
    from image_denoise.image_io import decode_image
    rgb = decode_image(path).rgb

    def render(predict):
        predict(rgb)  # 普通照片的模型输出就是待比较的 RGB 成片。
        return None

    return "RGB", render


def _predict_trial(engine, rgb, size):
    # 校准进程独占这个引擎。直接使用正式分块/融合实现，禁用任何静默降级。
    torch = engine._torch
    model = engine._models["cuda"]
    edge = _TILE_SIZES[0]
    height, width = rgb.shape[:2]
    ys = _tile_starts(height, edge, _TILE_OVERLAP)
    xs = _tile_starts(width, edge, _TILE_OVERLAP)
    count = len(ys) * len(xs)
    if min(height, width) < edge or count < max(BATCH_SIZES):
        raise ValueError("请选择至少包含四个完整 512×512 分块的照片")
    base_allocated = torch.cuda.memory_allocated()
    tile = rgb[:edge, :edge]
    if size == 1:
        engine._infer_tile(model, tile, "cuda", None)
    else:
        engine._infer_batch(model, [tile] * size, "cuda", None)
    torch.cuda.synchronize()
    torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    output = engine._run_tiled(rgb, model, "cuda", edge, None, None, batch_size=size)
    torch.cuda.synchronize()
    seconds = time.perf_counter() - start
    peak_reserved = torch.cuda.max_memory_reserved()
    return output, {"seconds": seconds, "tiles": count,
                    "peak_allocated_mib": torch.cuda.max_memory_allocated() / 2**20,
                    "peak_reserved_mib": peak_reserved / 2**20,
                    "working_bytes": peak_reserved - base_allocated}


def _measure_photo(engine, path, folder):
    initial = path.stat()
    route, render = _photo_renderer(path)
    trials = {}
    for size in BATCH_SIZES:
        trial = {}
        baseline = size == 1
        if sys.stderr is not None:
            print(f"{path.name}  校准 CUDA，每次 {size} 块", file=sys.stderr, flush=True)

        def predict(rgb):
            result, stats = _predict_trial(engine, rgb, size)
            trial.update(stats)
            trial["denoised_rgb"] = _compare(folder / "single-rgb.npy", result, baseline=baseline)
            return result

        try:
            rendered = render(predict)
            if rendered is not None:
                trial["rendered_look"] = _compare(folder / "single-look.npy", rendered, baseline=baseline)
                del rendered
            trial["passed_quality"] = trial["denoised_rgb"]["passed"]
            if "rendered_look" in trial:
                trial["passed_quality"] &= trial["rendered_look"]["passed"]
        except (RuntimeError, MemoryError) as exc:
            if baseline:
                raise
            trial.update(error=str(exc), passed_quality=False)
        trials[str(size)] = trial
        # 离开 except 后再释放缓存，OOM 的 traceback 不再持有设备张量。
        engine._empty_cache("cuda")
    final = path.stat()
    if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
        raise ValueError(f"校准期间原图发生变化：{path}")
    return {"source": str(path), "route": route, "batches": trials}


def _choose(photos):
    """每张样片均达标的批次中，采用合计用时最少的一组。"""
    single = sum(photo["batches"]["1"]["seconds"] for photo in photos)
    fastest, best = single, 1
    for size in (2, 4):
        times = []
        for photo in photos:
            trials = photo["batches"]
            trial = trials[str(size)]
            if not trial["passed_quality"] or trial["seconds"] > trials["1"]["seconds"] * (1 - MIN_TIME_SAVING):
                break
            times.append(trial["seconds"])
        else:
            duration = sum(times)
            if duration < fastest:
                fastest, best = duration, size
    return best


def calibrate(paths, *, apply):
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError("需要可用的 NVIDIA GPU、驱动和 CUDA 版 PyTorch 才能校准")
    paths = list(dict.fromkeys(Path(path).resolve(strict=True) for path in paths))
    if not paths:
        raise ValueError("请选择校准照片")
    hardware = environment(torch)
    with DenoiseEngine("cuda") as engine, tempfile.TemporaryDirectory(prefix="superviewer-cuda-") as folder:
        engine.load()
        if engine._device != "cuda":
            raise RuntimeError("NAFNet 未成功载入 CUDA，无法记录 NVIDIA 性能")
        photos = [_measure_photo(engine, path, Path(folder)) for path in paths]
    size = _choose(photos)
    record = {"ok": True, "environment": hardware, "photos": photos, "batch_size": size,
              "quality_limits_u16": {"mean": MAX_MEAN_CODES, "maximum": MAX_CHANNEL_CODES},
              "minimum_time_saving_pct": 100 * MIN_TIME_SAVING}
    if apply and (size == 1 or hardware["driver"]):
        needed = max(photo["batches"][str(size)]["working_bytes"] for photo in photos) if size > 1 else 0
        record["profile"] = str(save_batch_size(hardware, size, needed))
    elif apply:
        record["profile_unavailable"] = "已完成实测，但未识别驱动版本，程序将使用单块"
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("photos", nargs="+", type=Path, help="真实 ARW 或其他待降噪照片")
    parser.add_argument("--output", type=Path, help="写出各批次耗时、显存和逐通道差异的 JSON 报告")
    parser.add_argument("--measure-only", action="store_true", help="只生成测量结果")
    args = parser.parse_args(argv)
    if args.output:
        reserved = {path.resolve() for path in args.photos} | {profile_path().resolve()}
        if args.output.suffix.lower() != ".json" or args.output.resolve() in reserved:
            parser.error("报告需要独立的 .json 文件")
    try:
        result = calibrate(args.photos, apply=not args.measure_only)
    except Exception as exc:
        result = {"ok": False, "error": str(exc) or type(exc).__name__}
    if args.output:
        try:
            write_json(args.output, result)
        except OSError as exc:
            result.update(ok=False, report_error=f"无法写入报告：{exc}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1
