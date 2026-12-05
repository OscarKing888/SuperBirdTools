"""GPU 批次必须与标定的分块形状、拼接顺序和当前 CUDA 环境匹配。"""
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from image_denoise import cuda_profile
from image_denoise.engine import DenoiseEngine
from image_denoise.types import DenoiseCancelled
from SuperViewer.superviewer import denoise_cuda_calibration as calibration


@pytest.mark.parametrize("size", [2, 4])
def test_fusion_keeps_tile_order_edge_overlap_and_single_tail(monkeypatch, size):
    rng = np.random.default_rng(829)
    pixels = rng.random((715, 1763, 3), dtype=np.float32)
    calls, singles = [], []

    def one(tile):
        return tile * .5 + tile[0, 0] * .25

    with DenoiseEngine() as engine:
        def single(model, tile, device, cancelled):
            singles.append(tile[0, 0, 0])
            return one(tile)

        def batch(model, tiles, device, cancelled):
            calls.append([tile[0, 0, 0] for tile in tiles])
            return np.stack([one(tile) for tile in tiles])

        monkeypatch.setattr(engine, "_infer_tile", single)
        monkeypatch.setattr(engine, "_infer_batch", batch)
        ref = engine._run_tiled(pixels, None, "cuda", 512, None, None)
        order = singles.copy()
        singles.clear()
        updates = []
        result = engine._run_tiled(pixels, None, "cuda", 512, None, lambda n, total: updates.append(n), batch_size=size)
        assert np.array_equal(ref, result)
        assert [v for group in calls for v in group] + singles == order
        assert len(singles) == len(order) % size
        assert all(len(group) == size for group in calls)
        assert updates == list(range(len(order) + 1))


@pytest.mark.parametrize("failure", ["CUDA out of memory", "invalid pixels"])
def test_failure_discards_whole_batch_render_before_single_cuda_retry(monkeypatch, failure):
    with DenoiseEngine("cuda") as engine:
        engine._device = "cuda"
        engine._models["cuda"] = object()
        engine._cuda_batch_size = 4
        calls = []
        singles = []

        def batch(model, tiles, device, cancelled):
            calls.append(len(tiles))
            if len(calls) > 1 and failure == "CUDA out of memory":
                raise RuntimeError(failure)
            return np.full((len(tiles), *tiles[0].shape), .8 if len(calls) == 1 else np.nan, np.float32)

        def single(model, tile, device, cancelled):
            singles.append((device, tile.shape))
            return np.full_like(tile, .2)

        monkeypatch.setattr(engine, "_infer_batch", batch)
        monkeypatch.setattr(engine, "_infer_tile", single)
        a = np.zeros((715, 1763, 3), np.float32)
        updates = []
        result, device, tile = engine.denoise(a, progress=lambda n, total: updates.append(n))
        np.testing.assert_allclose(result, .2, atol=1e-7)
        assert (device, tile) == ("cuda", 512)
        assert updates.count(0) == 2 and engine._cuda_batch_size == 1
        assert calls == [4, 4] and all(x == ("cuda", (512, 512, 3)) for x in singles)
        engine.denoise(a)
        assert calls == [4, 4]


def test_cancel_in_batch_stops_fusion_without_single_retry(monkeypatch):
    stop = threading.Event()
    engine = DenoiseEngine("cuda")
    engine._cuda_batch_size = 2
    monkeypatch.setattr(engine, "_infer_batch", lambda model, tiles, *a: np.stack(tiles))
    monkeypatch.setattr(engine, "_infer_tile", lambda *a: pytest.fail("unexpected single retry"))
    a = np.zeros((715, 1763, 3), np.float32)
    with engine, pytest.raises(DenoiseCancelled):
        engine._process_image(a, object(), "cuda", 512, stop.is_set, lambda n, total: stop.set() if n else None)
    assert engine._cuda_batch_size == 2


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_torch_batch_is_independent_for_each_real_tensor(device):
    torch = pytest.importorskip("torch")
    if device == "cuda" and not torch.cuda.is_available():
        pytest.skip("需要 NVIDIA CUDA 设备")
    rng = np.random.default_rng(21)
    src = rng.random((4, 38, 66, 3), dtype=np.float32)
    tiles = [tile[:, ::2] for tile in src]
    with DenoiseEngine() as engine:
        engine._torch = torch

        def net(x):
            assert x.dtype == torch.float32 and not torch.is_grad_enabled()
            return x * .5 + x.mean((2, 3), keepdim=True) * .3

        ref = np.stack([engine._infer_tile(net, t, device, None) for t in tiles])
        result = engine._infer_batch(net, tiles, device, None)
        np.testing.assert_allclose(result, ref, atol=2e-6, rtol=1e-6)


def test_profile_disabled_if_missing_changed_or_corrupt(tmp_path, monkeypatch):
    path = tmp_path / "本机" / "profile.json"
    monkeypatch.setattr(cuda_profile, "profile_path", lambda: path)
    hardware = {"gpu":"NVIDIA test", "driver":"1"}
    monkeypatch.setattr(cuda_profile, "environment", lambda torch: dict(hardware))
    assert cuda_profile.read_batch_size(None) == 1
    cuda = SimpleNamespace(mem_get_info=lambda: (200, 500), memory_reserved=lambda: 100,
                           memory_allocated=lambda: 50)
    torch = SimpleNamespace(cuda=cuda)
    assert cuda_profile.save_batch_size(hardware, 4, 190) == path
    assert cuda_profile.read_batch_size(torch) == 4
    cuda.mem_get_info = lambda: (100, 500)
    assert cuda_profile.read_batch_size(torch) == 1
    cuda.mem_get_info = lambda: (200, 500)
    hardware["driver"] = "2"
    assert cuda_profile.read_batch_size(torch) == 1
    cuda_profile.save_batch_size(hardware, 1, 0)
    assert cuda_profile.read_batch_size(None) == 1
    path.write_text("{", encoding="utf-8")
    assert cuda_profile.read_batch_size(None) == 1
    assert not list(path.parent.glob("tmp*"))


def test_batch_choice_requires_speed_and_both_pixel_checks_on_every_photo():
    def photo(two, four):
        return {"batches":{"1":{"seconds":10}, "2":two, "4":four}}
    two = dict(seconds=8, passed_quality=True)
    four = dict(seconds=7, passed_quality=True)
    assert calibration._choose([photo(two, four), photo(two, four)]) == 4
    assert calibration._choose([photo(two, four), photo(two, dict(passed_quality=False))]) == 2
    assert calibration._choose([photo(two, four), photo(dict(seconds=9.7, passed_quality=True),
                                                       dict(seconds=6, passed_quality=False))]) == 1


def test_u16_gate_rejects_local_spike_and_widespread_small_changes(tmp_path):
    path = tmp_path / "single.npy"
    ref = np.full((256, 513, 3), 24000, np.uint16)
    assert calibration._compare(path, ref, baseline=True)["passed"]
    almost = ref.copy()
    almost[200, 400, 0] += 257
    result = calibration._compare(path, almost, baseline=False)
    assert result["passed"] and result["max_abs_u16"] == 257
    almost[200, 400, 0] += 1
    assert not calibration._compare(path, almost, baseline=False)["passed"]
    assert not calibration._compare(path, ref + 2, baseline=False)["passed"]
    floats = ref.astype(np.float32) / 65535
    assert calibration._compare(path, floats, baseline=False)["unchanged_pct"] == 100.


def test_photo_trial_checks_both_network_and_final_fl(tmp_path, monkeypatch):
    path = tmp_path / "原片.ARW"
    path.touch()
    rgb = np.full((6, 7, 3), .3, np.float32)

    def render(predict):
        processed = predict(rgb)
        # 很小的预测差经过不连续外观表后可能有可见差异。
        return np.where(processed > rgb, 50000, 40000).astype(np.uint16)

    def predict(engine, source, size):
        data = source.copy()
        if size == 4:
            data[0, 0, 0] += 1e-5
        return data, {"seconds": 10.0 / size}

    monkeypatch.setattr(calibration, "_photo_renderer", lambda p: ("FL", render))
    monkeypatch.setattr(calibration, "_predict_trial", predict)
    with DenoiseEngine() as engine:
        photo = calibration._measure_photo(engine, path, tmp_path)
    four = photo["batches"]["4"]
    assert four["denoised_rgb"]["passed"] and not four["rendered_look"]["passed"]
    assert calibration._choose([photo]) == 2


def test_diagnostic_without_cuda_never_benchmarks_cpu_or_writes_profile(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    path = tmp_path / "sample.ARW"
    path.write_bytes(b"raw")
    monkeypatch.setattr(cuda_profile, "profile_path", lambda: tmp_path / "profile.json")
    report = tmp_path / "report.json"
    assert calibration.main([str(path), "--output", str(report)]) == 1
    assert not json.loads(report.read_text(encoding="utf-8"))["ok"]
    assert not (tmp_path / "profile.json").exists()
    with pytest.raises(SystemExit):
        calibration.main([str(path), "--output", str(path)])
    assert path.read_bytes() == b"raw"


def test_normal_denoise_uses_accepted_profile_and_real_geometry(monkeypatch, tmp_path):
    path = tmp_path / "profile.json"
    monkeypatch.setattr(cuda_profile, "profile_path", lambda: path)
    hardware = {"gpu": "probed", "driver": "1"}
    monkeypatch.setattr(cuda_profile, "environment", lambda torch: hardware)
    cuda_profile.save_batch_size(hardware, 4, 100)
    cuda = SimpleNamespace(mem_get_info=lambda: (200, 1000), memory_reserved=lambda: 0,
                           memory_allocated=lambda: 0, empty_cache=lambda: None)
    calls = []
    pixels = np.full((715, 1763, 3), .3, np.float32)
    with DenoiseEngine("cuda") as engine:
        engine._device = "cuda"
        engine._models["cuda"] = object()
        engine._torch = SimpleNamespace(cuda=cuda)

        def batch(model, tiles, device, cancelled):
            calls.append(len(tiles))
            return np.stack(tiles)

        monkeypatch.setattr(engine, "_infer_batch", batch)
        monkeypatch.setattr(engine, "_infer_tile", lambda model, tile, device, cancelled: tile)
        output, device, tile = engine.denoise(pixels)
        assert (device, tile) == ("cuda", 512) and calls == [4, 4]
        np.testing.assert_allclose(output, pixels, atol=1e-7)


@pytest.mark.parametrize(("apply", "driver"), [(False, "2"), (True, "2"), (True, None)])
def test_calibration_saves_only_measured_choice_and_peak(monkeypatch, tmp_path, apply, driver):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    hardware = {"gpu": "NVIDIA fixture", "driver": driver}
    monkeypatch.setattr(calibration, "environment", lambda torch: hardware)
    path = tmp_path / "profile.json"
    monkeypatch.setattr(cuda_profile, "profile_path", lambda: path)
    monkeypatch.setattr(DenoiseEngine, "load", lambda self: setattr(self, "_device", "cuda"))
    photos = [tmp_path / "ST.ARW", tmp_path / "FL.ARW"]
    for photo in photos:
        photo.touch()

    def measure(engine, photo, folder):
        peak = 700 if photo == photos[0] else 800
        return {"batches": {"1": {"seconds": 100},
                            "2": {"seconds": 75, "passed_quality": True, "working_bytes": peak},
                            "4": {"seconds": 80, "passed_quality": False}}}

    monkeypatch.setattr(calibration, "_measure_photo", measure)
    result = calibration.calibrate(photos, apply=apply)
    assert result["ok"] and result["batch_size"] == 2
    if apply and driver:
        assert json.loads(path.read_text(encoding="utf-8"))["working_bytes"] == 800
    else:
        assert not path.exists()
    if apply and not driver:
        assert "profile_unavailable" in result


def test_sony_stage_key_tracks_profile_runtime_and_driver_without_loading_torch(tmp_path, monkeypatch):
    monkeypatch.setattr(cuda_profile.sys, "platform", "win32")
    location = tmp_path / "profile.json"
    monkeypatch.setattr(cuda_profile, "profile_path", lambda: location)
    monkeypatch.setattr(cuda_profile, "_driver_id", lambda: "first")
    (tmp_path / "version.py").write_text("1", encoding="ascii")
    monkeypatch.setattr(cuda_profile.importlib.util, "find_spec", lambda name: SimpleNamespace(
        origin=str(tmp_path / "__init__.py")))
    assert cuda_profile.stage_token() is None
    cuda_profile.save_batch_size({"driver": "first"}, 2, 10)
    original = cuda_profile.stage_token()
    assert original is not None
    monkeypatch.setattr(cuda_profile, "_driver_id", lambda: "second")
    assert original != cuda_profile.stage_token()
    monkeypatch.setattr(cuda_profile, "_driver_id", lambda: "first")
    (tmp_path / "version.py").write_text("next release", encoding="ascii")
    assert original != cuda_profile.stage_token()
    cuda_profile.save_batch_size({"driver": "first"}, 1, 0)
    assert cuda_profile.stage_token() is None
