import numpy as np
import pytest

from image_denoise.stage_cache import PredictionCache
from image_denoise.types import DenoiseCancelled


def test_cache_validates_data_and_reuses_without_source_mutation(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.disk_usage", lambda path: type("Usage", (), {"free": 10 * 1024**3}))
    src = np.arange(5000, dtype=np.float32).reshape((100, 50))
    calls = []

    def compute():
        calls.append(1)
        return src.copy()

    def fetch(version=1, size=1):
        cache = PredictionCache(size, directory=tmp_path)
        return cache.get("srgb", [version, "fp32"], src.shape, src.dtype, compute)

    assert np.array_equal(src, fetch())
    fetch()[0] = 0
    np.testing.assert_array_equal(src, fetch())
    assert len(calls) == 1
    item = next(tmp_path.glob("*.npy"))
    content = item.read_bytes()
    item.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    np.testing.assert_array_equal(src, fetch())
    assert len(calls) == 2
    fetch(2)
    fetch(2, size=0)
    assert len(calls) == 4
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "no-device")
    fetch(2)
    assert len(calls) == 5
    safe = tmp_path / "保留.npy"
    safe.write_text("保留", encoding="utf-8")
    cache = PredictionCache(1, directory=tmp_path)
    cache.limit = len(content)
    assert cache.trim() == len(content)
    PredictionCache(0, directory=tmp_path).trim()
    assert list(tmp_path.iterdir()) == [safe]


def test_cancelled_cache_does_not_publish_partial(tmp_path):
    with pytest.raises(ValueError):
        PredictionCache(-1)
    cache = PredictionCache(2, directory=tmp_path, cancelled=lambda: True)
    pixels = np.ones((128, 256, 3), np.float32)
    with pytest.raises(DenoiseCancelled):
        cache.get("srgb", [], pixels.shape, pixels.dtype, lambda: pixels)
    assert not list(tmp_path.iterdir())
