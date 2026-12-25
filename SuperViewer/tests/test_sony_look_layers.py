"""Camera RAW 的基础校色、品牌风格和独立降噪的参数与像素契约。"""
from dataclasses import replace
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import tifffile

from image_denoise.adaptive_detail import CUSTOM_ID, adaptive_pixels
from image_denoise.blend import _LUMA
from SuperViewer.superviewer import sony_look_worker as worker
from SuperViewer.superviewer.sony_look_layers import style_channels
from SuperViewer.superviewer.sony_look_recipe import BUILTIN_RECIPES, LookLayers, LookRecipe
from SuperViewer.superviewer.sony_look_region import priority_preview, region_bounds
from SuperViewer.superviewer.sony_look_strength import brand_rows


def _percent(base, full, percent):
    return ((base.astype(np.uint32) * (100 - percent) + full.astype(np.uint32) * percent + 50) // 100).astype("u2")


def test_dual_lut_is_sequential_and_base_invalidates_cache(tmp_path, monkeypatch):
    source = tmp_path / "镜头盖.tif"
    base = np.random.default_rng(42).integers(0, 65536, (231, 80, 3), dtype="u2")
    tifffile.imwrite(source, base, photometric="rgb")
    monkeypatch.setattr(worker, "catalogue", lambda raw: {})
    calls = []

    def apply(pixels, key, **kwargs):
        calls.append(key)
        if key == "bird_n":
            return np.ascontiguousarray(pixels[..., ::-1])
        return (pixels.astype("f")**2 / 65535).astype("u2")

    monkeypatch.setattr(worker, "apply_brand_lut", apply)
    monkeypatch.setattr(worker, "native_pixels", lambda *args, **kwargs: base)
    layers = LookLayers(base_lut="bird_n", base_strength=39)
    first = tmp_path / "校色"
    first.mkdir()
    worker.render(source, "Standard", "raw", first, layers=layers, brand_lut="bird_f", keep_brand_base=True)
    exp_base = _percent(base, base[..., ::-1], 39)
    full = (exp_base.astype("f") ** 2 / 65535).astype("u2")
    assert calls == ["bird_n", "bird_f"]
    np.testing.assert_array_equal(np.load(first / "brand-base.npy"), exp_base)
    np.testing.assert_array_equal(np.load(first / "pixels.npy"), full)
    for strength in (0, 32, 100):
        dest = tmp_path / f"成片{strength}.tif"
        worker.export(first, dest, brand_strength=strength)
        np.testing.assert_array_equal(tifffile.imread(dest), _percent(exp_base, full, strength))
        xmp = ET.parse(dest.with_suffix(".xmp"))
        assert xmp.findtext(".//{*}base_lut") == "bird_n"
        assert xmp.findtext(".//{*}base_lut_strength") == "39"
        assert xmp.findtext(".//{*}brand_lut_strength") == str(strength)
        assert LookLayers.read(xmp.findtext(".//{*}look_layers")) == layers
    second = tmp_path / "复用"
    second.mkdir()
    worker.render(source, "Standard", "raw", second, layers=layers, reuse_base=first)
    np.testing.assert_array_equal(np.load(second / "pixels.npy"), exp_base)
    assert calls == ["bird_n", "bird_f"]
    worker.render(source, "Standard", "raw", second, layers=replace(layers, base_strength=0), reuse_base=first)
    np.testing.assert_array_equal(np.load(second / "pixels.npy"), base)
    worker.render(source, "Standard", "raw", second, layers=replace(layers, base_strength=100), reuse_base=first)
    np.testing.assert_array_equal(np.load(second / "pixels.npy"), base[..., ::-1])
    with pytest.raises(ValueError, match="未知基础"):
        worker.render(source, "Standard", "raw", second, layers=LookLayers(base_lut="bad"), reuse_base=first)
    assert not (second / "result.json").exists()


def test_highlights_and_bird_color_protection_do_not_affect_other_pixels():
    base = np.array([[[26000, 27000, 24000], [26000, 27000, 24000], [65535]*3]], "u2")
    styled = np.array([[[35600, 18000, 30000]]*3], "u2")
    alpha = np.array([[255, 0, 0]], "u1")
    layers = LookLayers(protect_color=True, highlights=True)
    result = style_channels(base, styled, layers, alpha, None)
    np.testing.assert_array_equal(result[0, 1], styled[0, 1])
    np.testing.assert_array_equal(result[0, 2], base[0, 2])
    np.testing.assert_array_equal(np.diff(result[0, 0].astype(int)), np.diff(base[0, 0].astype(int)))
    color_only = style_channels(base, styled, LookLayers(light=0), None, None)
    np.testing.assert_allclose(color_only @ _LUMA, base @ _LUMA, atol=1)
    np.testing.assert_array_equal(style_channels(base, styled, LookLayers(color=0, light=0), None, None), base)
    np.testing.assert_array_equal(style_channels(base, base, layers, alpha, None), base)


def test_tuning_strengths_reuses_only_the_right_endpoint(tmp_path, monkeypatch):
    raw = tmp_path / "原片.tif"
    base = np.random.default_rng(143).integers(0, 65536, (84, 97, 3), dtype=np.uint16)
    tifffile.imwrite(raw, base, photometric="rgb")
    monkeypatch.setattr(worker, "catalogue", lambda raw: {})
    monkeypatch.setattr(worker, "native_pixels", lambda *args, **kwargs: base)
    calls = []

    def apply(rgb, key, **kw):
        calls.append(key)
        return np.ascontiguousarray(rgb[..., ::-1] if key == "bird_n" else 65535 - rgb)

    monkeypatch.setattr(worker, "apply_brand_lut", apply)
    cache, output = tmp_path / "中间数据", tmp_path / "合成"
    cache.mkdir()
    output.mkdir()
    personal = cache / "base-lut-个人备份.npy"
    personal.touch()

    def run(strength, color, light, stage=cache):
        worker.render(raw, "Standard", "raw", output, layers=LookLayers(base_lut="bird_n", base_strength=strength,
                      color=color, light=light), stage_cache=stage, brand_lut="bird_c", brand_strength=61)
        return np.load(output / "pixels.npy")

    expected = run(55, 71, 30)
    assert calls == ["bird_n", "bird_c"]
    assert not np.array_equal(run(55, 37, 60), expected)
    np.testing.assert_array_equal(run(55, 71, 30), expected)
    assert calls == ["bird_n", "bird_c"]
    new = run(29, 71, 30)
    assert calls == ["bird_n", "bird_c", "bird_c"]
    np.testing.assert_array_equal(new, run(29, 71, 30, stage=None))
    assert not np.array_equal(expected, new) and personal.exists()


def test_independent_detail_does_not_mutate_prediction_and_records_recipe(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app_common import image_pixels
    from image_denoise import models, engine, subject

    raw = tmp_path / "鸟片.tif"
    weights = tmp_path / "预测"
    weights.touch()
    a, b = np.random.default_rng(1423).random((2, 178, 191, 3), dtype=np.float32)
    a.flags.writeable = b.flags.writeable = False
    tifffile.imwrite(raw, np.rint(a * 65535).astype("u2"), photometric="rgb")
    monkeypatch.setattr(models, "resolve_model_path", lambda: weights)
    monkeypatch.setattr(image_pixels, "decode_image", lambda _: SimpleNamespace(rgb=a))
    monkeypatch.setattr(engine.DenoiseEngine, "denoise", lambda *args: (b, "cpu", 512))
    monkeypatch.setattr(subject, "installed_models", lambda *_: (None, None))
    layers = LookLayers(protect_detail=True)
    folder = tmp_path / "结果"
    folder.mkdir()
    worker.render(raw, "none", "denoise", folder, layers=layers, luma_strength=43, chroma_strength=94,
                  detail_preset=True, sharpen=29, stage_cache=tmp_path, write_proxy=False)
    np.testing.assert_array_equal(np.load(folder / "pixels.npy"), adaptive_pixels(a, b, 29, strengths=(43, 94)))
    record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    assert record["subject_count"] == 0 and "跳过" in record["detail"]
    assert record["denoise_detail_preset"] == CUSTOM_ID
    xmp = ET.fromstring(worker.output_sidecar(raw, record, 191, 178))
    assert json.loads(xmp.findtext(".//{*}denoise_detail_recipe")) == {
        "preset": CUSTOM_ID, "luma": 43, "chroma": 94, "sharpenAmount": 29}
    assert xmp.findtext(".//{*}denoise_luma_strength") == "43"
    assert LookLayers.read(xmp.findtext(".//{*}look_layers")) == layers
    worker.render(raw, "none", "denoise", folder, luma_strength=0, chroma_strength=0,
                  detail_preset=True, sharpen=0, write_proxy=False)
    np.testing.assert_array_equal(np.load(folder / "pixels.npy"), np.rint(a * 65535))


@pytest.mark.parametrize("changes", [dict(color=-1), dict(light=5.4), dict(highlights=0), dict(base_strength=True),
                                    dict(background=111), dict(refine="false")])
def test_layers_and_recipes_validate_types(changes):
    with pytest.raises(ValueError):
        LookLayers.read(json.dumps(changes))
    with pytest.raises(ValueError):
        LookRecipe.read(json.dumps({"layers": changes}))
    for recipe in BUILTIN_RECIPES.values():
        assert LookRecipe.read(recipe.to_json()) == recipe


def test_cached_subject_mask_requires_matching_dimensions(tmp_path, monkeypatch):
    from image_denoise import subject
    from SuperViewer.superviewer.sony_look_layers import LookStages

    monkeypatch.setattr(subject, "installed_models", lambda *_: (None, None))
    calls = []

    def detect(image, *args, **kwargs):
        calls.append(image.shape)
        return subject.BirdMask(np.ones(image.shape[:2], np.uint8), 1, "鸟", (.8, .5))

    monkeypatch.setattr(subject, "detect_subject", detect)
    for n in (40, 40, 70):
        state = LookStages(LookLayers(protect_color=True), tmp_path, tmp_path, None)
        assert state.subject(np.zeros((n, 100, 3), np.uint16), {"raw": 1}).shape == (n, 100)
    assert len(calls) == 2


def test_denoise_region_covers_fractional_viewport_and_keeps_focus_limit():
    shape = (3000, 4000, 3)
    viewport = (.2511, .3011, .4511, .5011)
    assert region_bounds(shape, viewport) == (1004, 903, 1805, 1504)
    assert region_bounds(shape, (0, 0, 1, 1), (.75, .4)) == (2232, 640, 3768, 1760)


@pytest.mark.parametrize("with_pp", [False, True])
def test_zoom_region_uses_correct_halo_and_display_quantization(tmp_path, with_pp):
    from SuperViewer.superviewer.sony_pp import PictureProfile, cube
    from image_denoise.subject import BirdMask
    from SuperViewer.superviewer.sony_look_layers import LookStages

    h, w = 1536, 2000
    rng = np.random.default_rng(59)
    a = rng.normal(.13, .006, (h, w, 3)).astype("f")
    b = np.full_like(a, .13)
    alpha = np.zeros((h, w), dtype="u1")
    alpha[500:1000, 780:1100] = 255
    pp = PictureProfile.select(strength=51) if with_pp else None
    layers = LookLayers(protect_detail=True, protect_color=True, background=87, color=88, pp=pp)
    points = ((901, 733, 60),)
    stages = LookStages(layers, tmp_path, None, None, mask=BirdMask(alpha, 1, "测试", features=points))
    roi = priority_preview(a, tmp_path / "dummy", (57, 97), 40, stages, "bird_c", 34,
                           (.38, .28, .58, .56), worker._apply_layer)
    left, top, right, bottom = roi.bounds
    roi.ready(b[top:bottom, left:right])
    rgb = adaptive_pixels(a, b, 40, strengths=(57, 97), subject=alpha, background=87, features=points)
    if with_pp:
        rgb = worker._apply_layer(rgb, cube(pp.params), pp.strength, True, None)
    out = worker._apply_layer(rgb, "bird_c", 34, True, None, layers=layers, alpha=alpha)
    frame = np.concatenate([pixels for _, pixels in brand_rows(out, None, 100, display=True, adaptive=True)])
    with np.load(tmp_path / "partial.npz") as patch:
        x, y, r, bottom = patch["bounds"]
        np.testing.assert_array_equal(patch["image"], frame[y:bottom, x:r])
    with pytest.raises(ValueError):
        region_bounds(a.shape, (0, 1, 2, 0))


def test_apple_mix_and_shadow_rounding_match_cpu_when_available(monkeypatch):
    from image_denoise import metal_mix
    if not metal_mix.available():
        pytest.skip("本机未构建 Apple Silicon 的原生桥接库")
    assert metal_mix.verified_shadow()
    rng = np.random.default_rng(442)
    x, y = rng.integers(24*257, 29*257, (2, 978, 1561, 3), dtype=np.uint16)
    gpu = np.concatenate([a for _, a in brand_rows(x, y, 47, display=True, adaptive=True)])
    monkeypatch.setattr(metal_mix, "mix_band", lambda *args: None)
    monkeypatch.setattr(metal_mix, "verified_shadow", lambda: False)
    cpu = np.concatenate([a for _, a in brand_rows(x, y, 47, display=True, adaptive=True)])
    np.testing.assert_array_equal(gpu, cpu)
