"""Camera RAW 强度端点、三通道舍入、预览与导出的同一份像素。"""
import json
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import tifffile

from app_common.photo_edit.brand_luts import brand_lut_path
from app_common.photo_edit.storage import RecipeStore
from SuperViewer.superviewer import sony_look_worker as worker
from SuperViewer.superviewer.sony_look_recipe import LookRecipe
from SuperViewer.superviewer.sony_look_strength import brand_rows
from SuperViewer.superviewer.sony_look_task import read_look_preview
from SuperViewer.superviewer.sony_look_xmp import read_look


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


def test_adaptive_lut_keeps_rgb16_endpoints_and_exports_the_preview_as_png8(tmp_path, monkeypatch):
    import imagecodecs
    from image_denoise import models

    source = tmp_path / "暗墙.tif"
    weights = tmp_path / "模型.pth"
    weights.touch()
    grain = np.random.default_rng(111).normal(0, .75, (257, 91, 1))
    base = np.rint(([34.2, 32.6, 30.3] + grain) * 257).astype(np.uint16)
    styled = np.rint(([27.6, 25.4, 22.7] + grain * [1, 1.02, .69]) * 257).astype(np.uint16)
    tifffile.imwrite(source, base, photometric="rgb")
    monkeypatch.setattr(models, "resolve_model_path", lambda: weights)
    monkeypatch.setattr(worker, "_standard_raw_pixels", lambda *args, **kwargs: base.copy())
    monkeypatch.setattr(worker, "apply_brand_lut", lambda *args, **kwargs: styled.copy())
    folder = tmp_path / "预览"
    folder.mkdir()
    render = ["render", "--raw", str(source), "--look", "none", "--mode", "denoise",
              "--detail-preset", "--sharpen", "40", "--brand-lut", "bird_n", "--no-proxy"]
    assert worker.main([*render, "--folder", str(folder), "--keep-brand-base"]) == 0
    full = np.load(folder / "pixels.npy")
    assert not np.array_equal(full, styled)
    np.testing.assert_array_equal(np.load(folder / "brand-base.npy"), base)
    for percent in (0, 37, 100):
        args = ["export", "--folder", str(folder), "--brand-strength", str(percent), "--destination"]
        expected = (base.astype(np.uint32)*(100-percent) + full.astype(np.uint32)*percent + 50) // 100
        dest = tmp_path / f"母片-{percent}.png"
        assert worker.main([*args, str(dest)]) == 0
        rgb16 = imagecodecs.png_decode(dest.read_bytes())
        assert rgb16.dtype == np.uint16
        np.testing.assert_array_equal(rgb16, expected)

        image, _ = read_look_preview(folder, lambda: False, brand_strength=percent)
        buf = image.constBits()
        buf.setsize(image.sizeInBytes())
        preview = np.frombuffer(buf, np.uint8).reshape(image.height(), image.width(), 4)[:, :, 2::-1]
        dest = tmp_path / f"预览-{percent}.png"
        assert worker.main([*args, str(dest), "--png-8bit"]) == 0
        rgb8 = imagecodecs.png_decode(dest.read_bytes())
        assert rgb8.dtype == np.uint8
        np.testing.assert_array_equal(rgb8, preview)
        assert np.any(rgb8 != np.rint(expected / 257))
        doc = ET.parse(dest.with_suffix(".xmp"))
        assert doc.findtext(".//{*}brand_lut_strength") == str(percent)
        assert doc.findtext(".//{*}denoise_detail_preset") == worker.ADAPTIVE_ID
        assert doc.findtext(".//{*}denoise_sharpen_amount") == "40"
        restored = read_look(dest, lambda: False)
        assert (restored.brand, restored.strength, restored.fmt) == ("bird_n", percent, "png8")

    single = tmp_path / "直接显影"
    single.mkdir()
    assert worker.main([*render, "--folder", str(single), "--brand-strength", "37"]) == 0
    np.testing.assert_array_equal(np.load(single / "pixels.npy"),
                                  imagecodecs.png_decode((tmp_path / "母片-37.png").read_bytes()))
    dest = tmp_path / "不是PNG.jpg"
    assert worker.main([*args, str(dest), "--png-8bit"]) == 1
    assert not dest.exists() and not dest.with_suffix(".xmp").exists()
    assert worker.main([*render, "--folder", str(single), "--png-8bit"]) == 1


def test_switching_brands_reuses_only_a_matching_unstyled_base(tmp_path, monkeypatch):
    from app_common.photo_edit.brand_luts import apply_brand_lut

    raw = tmp_path / "原片.ARW"
    raw.touch()
    base = np.random.default_rng(18).integers(0, 65536, (9, 23, 3), dtype=np.uint16)
    calls = []

    def develop(raw, look, *args, **kwargs):
        calls.append(look)
        return base.copy()

    monkeypatch.setattr(worker, "catalogue", lambda _: {})
    monkeypatch.setattr(worker, "native_pixels", develop)

    def render(name, previous=None, *, look="Standard", brand="bird_n", strength=100):
        folder = tmp_path / name
        folder.mkdir()
        worker.render(raw, look, "raw", folder, write_proxy=False, brand_lut=brand,
                      brand_strength=strength, keep_brand_base=strength == 100,
                      reuse_base=previous)
        return folder

    first = render("首次")
    second = render("换风格", first, brand="land_f")
    np.testing.assert_array_equal(np.load(second / "pixels.npy"), apply_brand_lut(base, "land_f"))
    np.testing.assert_array_equal(np.load(second / "brand-base.npy"), base)
    info = json.loads((second / "result.json").read_text(encoding="utf-8"))
    assert info["detail"] == worker.BRAND_LUTS["land_f"]
    zero = render("零强度", second, strength=0)
    partial = render("中间强度", zero, strength=35)
    assert calls == ["Standard"]
    render("已混合的成片不能做底图", partial)
    render("另一外观", first, look="FL")
    raw.write_bytes(b"changed")
    current = render("文件被替换", first)
    (current / "brand-base.npy").write_bytes(b"broken")
    render("缓存损坏", current)
    assert calls == ["Standard", "Standard", "FL", "Standard", "Standard"]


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


@pytest.mark.parametrize("lut", ["fuji-astia-100f", "x100vi-reala-ace", "x100vi-acros-r", "xt5-dr200-v1-reala-ace"])
def test_brand_on_standard_raw_needs_no_sony_tables_or_denoise(tmp_path, monkeypatch, lut):
    from app_common import image_pixels
    from app_common.photo_edit.brand_luts import apply_brand_lut

    raw = tmp_path / "无机内表.ARW"
    base = np.random.default_rng(31).integers(0, 65536, (11, 23, 3), dtype=np.uint16)
    tifffile.imwrite(raw, base, photometric="rgb", extratags=[(271, "s", 0, "SONY", False)])
    monkeypatch.setattr(worker, "catalogue", lambda _: pytest.fail("基础显影不依赖索尼表"))
    monkeypatch.setattr(image_pixels, "decode_image", lambda _: SimpleNamespace(rgb=base.astype(np.float32) / 65535))
    worker.render(raw, worker.NO_LOOK, "raw", tmp_path, write_proxy=False,
                  brand_lut=lut, keep_brand_base=True)
    full = apply_brand_lut(base, lut)
    assert not np.array_equal(base, full)
    np.testing.assert_array_equal(np.load(tmp_path / "brand-base.npy"), base)
    result = tmp_path / "基础显影.tif"
    worker.export(tmp_path, result, brand_strength=35)
    expected = (base.astype(np.uint32)*65 + full.astype(np.uint32)*35 + 50) // 100
    np.testing.assert_array_equal(tifffile.imread(result), expected)
    xmp = ET.parse(result.with_suffix(".xmp"))
    assert xmp.find(".//{*}sony_creative_look") is None and xmp.find(".//{*}denoise_luma_strength") is None
    assert xmp.find(".//{*}brand_lut").text == lut
    assert xmp.find(".//{*}brand_lut_strength").text == "35"
    restored = read_look(result, lambda: False)
    assert restored == LookRecipe(mode="raw", detail="off", brand=lut, strength=35, fmt="tiff")
    assert RecipeStore().load(result).current.recipe.is_identity()


def test_personal_lut_uses_same_master_and_exports_provenance_after_source_is_moved(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    cube = tmp_path / "人像 & 柔光.cube"
    cube.write_bytes(brand_lut_path("fuji-astia-100f").read_bytes())
    assert worker.main(["import-lut", "--cube", str(cube), "--folder", str(tmp_path)]) == 0
    key = (tmp_path / "lut-id.txt").read_text(encoding="utf-8")
    cube.rename(tmp_path / "原下载已移动.cube")
    base = np.random.default_rng(17).integers(0, 65536, (13, 11, 3), dtype=np.uint16)
    source = tmp_path / "原片.tif"
    tifffile.imwrite(source, base, photometric="rgb")
    monkeypatch.setattr(worker, "catalogue", lambda _: {})
    monkeypatch.setattr(worker, "native_pixels", lambda *args, **kw: base)
    worker.render(source, "Standard", "raw", tmp_path, brand_lut=key, keep_brand_base=True, write_proxy=False)
    full = worker.apply_brand_lut(base, "fuji-astia-100f").astype(np.uint32)
    for percent in (0, 35, 100):
        output = tmp_path / f"成片-{percent}.tif"
        worker.export(tmp_path, output, brand_strength=percent)
        expected = ((100-percent) * base.astype(np.uint32) + percent * full + 50) // 100
        np.testing.assert_array_equal(tifffile.imread(output), expected)
        image, detail = read_look_preview(tmp_path, lambda: False, brand_strength=percent)
        assert image.pixelColor(3, 8).getRgb()[:3] == tuple(expected[8, 3] >> 8)
        xml = ET.parse(output.with_suffix(".xmp"))
        assert xml.find(".//{*}brand_lut").text == key
        assert xml.find(".//{*}brand_lut_strength").text == str(percent)
        assert xml.find(".//{*}brand_lut_name").text == "人像 & 柔光"
        restored = read_look(output, lambda: False)
        assert (restored.brand, restored.strength) == (key, percent)
        assert detail == "本地 · 人像 & 柔光"
