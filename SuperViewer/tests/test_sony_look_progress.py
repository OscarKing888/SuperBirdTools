"""进度从真实分块回调发出，不能改变缓存复用、局部优先顺序和取消语义。"""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app_common import image_pixels
from image_denoise import models
from image_denoise.engine import DenoiseEngine
from image_denoise.priority import PriorityRegion
from image_denoise.types import DenoiseCancelled
from SuperViewer.superviewer import sony_look_region, sony_look_task, sony_look_worker as worker
from SuperViewer.superviewer.sony_look_progress import RenderProgress, read_progress


def test_snapshot_retries_and_tolerates_missing_or_unreadable_workspace(tmp_path, monkeypatch):
    assert read_progress(tmp_path) is None
    report = RenderProgress(tmp_path)
    report("标准 RAW 显影")
    assert read_progress(str(tmp_path)) == ("标准 RAW 显影", None)
    for done, total, expected in [(0, 3, 0), (2, 3, 66), (0, 8, 0), (8, 8, 100)]:
        report.tiles(done, total)
        assert read_progress(tmp_path) == ("内置降噪", expected)
    with monkeypatch.context() as patch:
        def locked(*args):
            raise PermissionError("工作目录已释放")

        patch.setattr(Path, "replace", locked)
        report("调整")
        assert read_progress(tmp_path) == ("内置降噪", 100)
    report("调整")
    assert read_progress(tmp_path) == ("调整", None)
    for corrupt in ('[', '["降噪", true]', '["降噪", 101]', '["", 50]', 'null'):
        report.path.write_text(corrupt, encoding="utf-8")
        assert read_progress(tmp_path) is None
    RenderProgress(tmp_path / "已释放")("结束")


@pytest.fixture
def inference(monkeypatch, tmp_path):
    # 只替换权重与单块计算，继续走实际的调度、重叠合并和分块计数。
    def load(engine, cancelled):
        engine._device = "cpu"
        engine._models = {"cpu": object()}

    monkeypatch.setattr(DenoiseEngine, "_load", load)
    monkeypatch.setattr(DenoiseEngine, "_infer_tile", lambda self, model, tile, device, cancelled: tile.copy())
    weights = tmp_path / "权重"
    weights.touch()
    monkeypatch.setattr(models, "resolve_model_path", lambda: weights)
    events = []
    publish = RenderProgress.__call__

    def capture(report, stage, percent=None):
        publish(report, stage, percent)
        if report.path is not None:
            events.append(read_progress(report.path.parent))

    monkeypatch.setattr(RenderProgress, "__call__", capture)
    return events


@pytest.mark.parametrize("priority", [False, True])
def test_render_reports_real_tiles_and_skips_inference_on_cache_hit(tmp_path, monkeypatch, inference, priority):
    raw = tmp_path / "飞鸟.ARW"
    raw.touch()
    source = np.full((700, 700, 3), .25, np.float32)
    monkeypatch.setattr(image_pixels, "decode_image", lambda path: SimpleNamespace(rgb=source))
    patches = []
    region = PriorityRegion((0, 0, 8, 8), patches.append)
    monkeypatch.setattr(sony_look_region, "priority_preview", lambda *args: region)
    cache = tmp_path / "缓存"
    cache.mkdir()
    args = ["render", "--raw", str(raw), "--mode", "denoise", "--look", "none", "--no-proxy",
            "--folder", str(tmp_path), "--stage-cache", str(cache), "--progress"]
    if priority:
        args.extend(["--viewport", "0", "0", ".1", ".1"])
    assert worker.main(args) == 0
    assert [p for stage, p in inference if stage == "内置降噪"] == [0, 25, 50, 75, 100]
    assert bool(patches) == priority
    assert inference[-1] == ("生成全分辨率图像", None)
    first = np.load(tmp_path / "pixels.npy")
    inference.clear()
    assert worker.main([*args, "--luma-strength", "35"]) == 0
    assert ("检查降噪缓存", None) in inference and ("混合降噪强度", None) in inference
    assert all(p is None and stage != "加载降噪模型" for stage, p in inference)
    np.testing.assert_array_equal(first, np.load(tmp_path / "pixels.npy"))


def test_linear_and_white_balance_progress_and_cancellation(tmp_path, inference):
    report = RenderProgress(tmp_path)
    source = np.full((700, 700, 3), 8000, dtype=np.uint16)
    worker._denoise_linear(source, report=report)
    assert ("内置降噪", 50) in inference
    inference.clear()

    def stop():
        return ("PP 白平衡降噪", 25) in inference

    with pytest.raises(DenoiseCancelled):
        worker._predict(source.astype(np.float32) / 65535, report, stop, balance=True)
    assert inference[-1] == ("PP 白平衡降噪", 25)


def test_interactive_render_requests_progress_without_changing_default_cli(tmp_path, monkeypatch):
    raw = tmp_path / "照片.ARW"
    raw.touch()
    monkeypatch.setattr(image_pixels, "decode_image",
                        lambda path: SimpleNamespace(rgb=np.zeros((6, 8, 3), np.float32)))
    assert worker.main(["render", "--raw", str(raw), "--look", "none", "--folder", str(tmp_path)]) == 0
    assert read_progress(tmp_path) is None

    def run(action, folder, args, cancelled):
        assert action == "render" and "--progress" in args
        assert worker.main([action, "--folder", str(folder), *map(str, args)]) == 0

    monkeypatch.setattr(sony_look_task, "_run", run)
    image, _ = sony_look_task.render_look(raw, "none", "raw", None, tmp_path, lambda: False)
    assert (image.width(), image.height()) == (8, 6)
    assert read_progress(tmp_path) == ("生成全分辨率图像", None)
