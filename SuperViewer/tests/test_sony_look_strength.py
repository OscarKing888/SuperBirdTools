"""Camera RAW 强度端点、三通道舍入、预览与导出的同一份像素。"""
import json
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import tifffile

from SuperViewer.superviewer import sony_look_worker as worker
from SuperViewer.superviewer.sony_look_strength import brand_rows
from SuperViewer.superviewer.sony_look_task import read_look_preview


@pytest.mark.parametrize("percent", [0, 1, 35, 50, 75, 99, 100])
def test_rgb16_and_display_use_identical_integer_rounding(percent):
    rng = np.random.default_rng(61)
    base, full = rng.integers(0, 65536, (2, 259, 35, 3), dtype=np.uint16)
    base[0, :2] = [[0, 65535, 255], [65535, 0, 256]]
    full[0, :2] = [[65535, 0, 256], [0, 65535, 255]]
    expected = (base.astype(np.uint64) * (100-percent) + full.astype(np.uint64) * percent + 50) // 100
    for display in (False, True):
        result = np.concatenate([band for _, band in brand_rows(full, base, percent, display=display)])
        assert result.dtype == (np.uint8 if display else np.uint16)
        np.testing.assert_array_equal(result, expected >> 8 if display else expected)


def test_cached_endpoints_export_and_standalone_cli_match(tmp_path, monkeypatch):
    source = tmp_path / "靠垫.tif"
    cache = tmp_path / "缓存"
    cache.mkdir()
    single = tmp_path / "单次显影"
    single.mkdir()
    base = np.random.default_rng(23).integers(0, 65536, (131, 23, 3), dtype=np.uint16)
    full = np.uint16(65535) - base
    tifffile.imwrite(source, base, photometric="rgb")
    monkeypatch.setattr(worker, "catalogue", lambda raw: {})
    monkeypatch.setattr(worker, "native_pixels", lambda *args, **kwargs: base)
    monkeypatch.setattr(worker, "apply_brand_lut", lambda *args, **kwargs: full.copy())
    args = ["render", "--raw", str(source), "--look", "Standard", "--brand-lut", "bird_n", "--no-proxy"]
    assert worker.main([*args, "--folder", str(cache), "--keep-brand-base"]) == 0
    assert worker.main([*args, "--folder", str(single), "--brand-strength", "35"]) == 0
    expected = (base.astype(np.uint32)*65 + full.astype(np.uint32)*35 + 50) // 100
    np.testing.assert_array_equal(np.load(single / "pixels.npy"), expected)
    for folder, strength_args in ((cache, ["--brand-strength", "35"]), (single, [])):
        dest = folder / "镜头盖.tif"
        assert worker.main(["export", "--folder", str(folder), "--destination", str(dest), *strength_args]) == 0
        np.testing.assert_array_equal(tifffile.imread(dest), expected)
        assert ET.parse(dest.with_suffix(".xmp")).find(".//{*}brand_lut_strength").text == "35"
        im, _ = read_look_preview(folder, lambda: False, brand_strength=35)
        assert im.pixelColor(3, 130).getRgb()[:3] == tuple(expected[130, 3] >> 8)
    assert json.loads((cache / "result.json").read_text())["brand_lut_strength"] == 100
    assert worker.main([*args, "--folder", str(single), "--brand-strength", "101"]) == 1
    assert not (single / "result.json").exists()


def test_zero_skips_lut_and_old_masters_default_to_full_strength(tmp_path, monkeypatch):
    raw = tmp_path / "原片.ARW"
    raw.touch()
    pixels = np.array([[[0xabcd, 0x1234, 0xffff]]], np.uint16)
    monkeypatch.setattr(worker, "catalogue", lambda _: {})
    monkeypatch.setattr(worker, "native_pixels", lambda *a, **k: pixels)
    monkeypatch.setattr(worker, "apply_brand_lut", lambda *a, **k: pytest.fail("0% 不需要计算 LUT"))
    worker.render(raw, "Standard", "raw", tmp_path, write_proxy=False, brand_lut="bird_n", brand_strength=0)
    np.testing.assert_array_equal(np.load(tmp_path/"pixels.npy"), pixels)
    record = json.loads((tmp_path/"result.json").read_text())
    del record["brand_lut_strength"]
    (tmp_path/"result.json").write_text(json.dumps(record))
    assert read_look_preview(tmp_path, lambda: False, brand_strength=100)[0].pixelColor(0, 0).getRgb()[:3] == (0xab, 0x12, 0xff)
    with pytest.raises(ValueError, match="端点"):
        read_look_preview(tmp_path, lambda: False, brand_strength=25)
