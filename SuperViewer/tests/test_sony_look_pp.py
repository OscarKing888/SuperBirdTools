"""PP 菜单快照、显示域参考模型、缓存边界及可恢复的 RGB16 发布。"""
from dataclasses import asdict, replace
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import tifffile

from app_common import image_pixels
from app_common.exif_io.photo_meta import PhotoMetaDataXMP
from app_common.photo_edit.brand_luts import apply_brand_lut
from app_common.photo_edit.storage import BAKED_FIELD, LOOK_FIELD, RecipeStore
from SuperViewer.superviewer import sony_look_worker as worker
from SuperViewer.superviewer.sony_look_batch import apply_recipes
from SuperViewer.superviewer.sony_look_recipe import LookLayers, LookRecipe
from SuperViewer.superviewer.sony_look_task import read_look_preview
from SuperViewer.superviewer.sony_look_xmp import read_look, save_look
from SuperViewer.superviewer.sony_pp import PRESETS, PictureProfile, cube, reference, tone
from SuperViewer.superviewer.sony_pp_balance import gains_for_white, resolve_balance


def running():
    return False


def mix(base, full, amount):
    return ((base.astype("u4") * (100-amount) + full.astype("u4") * amount + 50) // 100).astype("u2")


def test_menu_data_and_legacy_roundtrip():
    a, b = (0, "Manual", 2, 3, 7, 7, 4), (-7, "Manual", 2, 1, 0, 7, 4)
    expected = {
        "reala_ace_a": (2, "Still", "Wide", 2, "Auto", None, None, "Still", 10, -1, -2, 7, 4, 2, -4, 2, 3900, 7, 0, *a),
        "provia_a": (2, "Still", "Wide", -7, "Manual", 75, 4, "Still", 2, 1, 1, 7, 0, 3, 2, 1, 4000, 7, -.25, *a),
        "astia_a": (-8, "Movie", "Middle", -7, "Manual", 75, 4, "Still", 5, 0, 0, 2, 3, 2, -7, 0, 4100, 7, -.25, *a),
        "reala_ace_b": (-10, "Movie", "Wide", 7, "Manual", 75, 2, "Movie", 4, -2, -4, 7, 7, 7, 7, -4, 5500, -1, 1, *b),
        "astia_b": (-4, "Still", "Middle", 4, "Manual", 75, 4, "Movie", 0, 0, 0, 2, 4, 2, -7, -1, 4000, 7, -.5, *b),
    }
    assert {k: tuple(asdict(v).values()) for k, v in PRESETS.items()} == expected
    old = LookRecipe.read('{"brand":"bird_n","layers":{"light":35,"base_strength":25}}')
    assert old.layers.pp is None and "pp" not in json.loads(old.to_json())["layers"]
    for key in expected:
        pp = PictureProfile.select(key, use_wb=True, strength=43)
        recipe = replace(old, layers=replace(old.layers, pp=pp))
        assert LookRecipe.read(recipe.to_json()) == recipe
        assert recipe.layers.before_brand().pp == pp and recipe.layers.before_pp().pp is None
    with pytest.raises(ValueError):
        LookRecipe.read(recipe.to_json().replace('"version":1', '"version":8'))


@pytest.mark.parametrize("field,value", [("black", -16), ("point_pct", 75), ("slope", 0), ("gamma", "Log"),
                                         ("gm", .3), ("R", True), ("Y", 8), ("bw", 0), ("highlight", 5)])
def test_menu_rejects_invalid_values(field, value):
    with pytest.raises(ValueError):
        replace(PRESETS["reala_ace_a"], **{field: value})


@pytest.mark.parametrize("key", PRESETS)
def test_gray_hue_skin_saturated_and_interpolation(key):
    p = PRESETS[key]
    gray = np.linspace(0, 1, 4096)
    curve = tone(gray, p)
    assert curve[0] == 0 and .90 < curve[-1] <= 1 and np.all(np.diff(curve) > 0)
    ramp = np.rint(gray[:, None, None] * 65535).astype("u2").repeat(3, axis=2)
    actual = apply_brand_lut(ramp, cube(p)).reshape(-1, 3).astype(int)
    assert np.ptp(actual, axis=1).max() <= 1 and np.diff(actual, axis=0).min() > 0
    hsv = np.zeros((3601, 1, 3), np.float32)
    hsv[:, 0, 0] = np.linspace(0, 360, len(hsv))
    hsv[:, 0, 1:] = (1, 1)
    circle = reference(cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB), p)
    np.testing.assert_allclose(circle[0], circle[-1], atol=1e-5)
    assert np.abs(np.diff(circle, axis=0)).max() < .01
    assert circle.min() >= 0 and circle.max() <= 1
    skin = np.array([[242, 202, 175], [196, 139, 105], [148, 94, 71], [85, 53, 43]]) / 255
    transformed = reference(skin, p)
    assert np.all(transformed[:, 0] > transformed[:, 1]) and np.all(transformed[:, 1] > transformed[:, 2])
    assert np.max(np.abs(transformed - skin)) < .12
    pixels = np.random.default_rng(415).integers(0, 65536, (300, 500, 3), dtype="u2")
    error = abs(apply_brand_lut(pixels, cube(p))/65535 - reference(pixels/65535, p)) * 255
    assert error.mean() < .06 and np.percentile(error, 99) < .4 and error.max() < 1


def test_knee_neutral_depth_and_detail_independence():
    p = PRESETS["reala_ace_a"]
    y = np.linspace(0, 1, 8192)
    manual = replace(p, knee="Manual", slope=5, point_pct=75)
    np.testing.assert_array_equal(tone(y, p), tone(y, manual))
    assert np.all(np.diff(tone(y, replace(manual, slope=-5))) > 0)
    assert tone(y, replace(manual, slope=4))[-1] < 1
    rgb = np.array([[.2, .64, .2], [.52, .52, .52]])
    darker = reference(rgb, p)
    lighter = reference(rgb, replace(p, G=-7))
    assert np.all(darker[0] < lighter[0])
    np.testing.assert_array_equal(darker[1], lighter[1])
    np.testing.assert_array_equal(darker, reference(rgb, replace(p, detail=-7, gm=-2, kelvin=8000)))


def test_camera_gains_are_relative_and_unavailable_sources_keep_wb(tmp_path):
    pp = PictureProfile.select(use_wb=True)
    source = [2400, 1024, 1540, 1024]
    camera = [[.8161, -.2947, -.0739], [-.4811, 1.2668, .2389], [-.0437, .1229, .6524]]
    gains = gains_for_white(pp.params, source, camera)
    assert gains[1] == gains[3] == 1
    cooler = gains_for_white(replace(pp.params, ab=-1), source, camera)
    assert cooler[0] < gains[0] and cooler[2] > gains[2]
    greener = gains_for_white(replace(pp.params, gm=1), source, camera)
    assert greener[0] < gains[0] and greener[2] < gains[2]
    with pytest.raises(ValueError):
        gains_for_white(pp.params, [0]*4, camera)
    for mode, look in (("external", "none"), ("raw", "Standard"), ("raw", "as-shot"), ("acr", "FL")):
        gain, reason = resolve_balance(tmp_path / "无.ARW", mode, look, pp)
        assert gain is None and "保留" in reason


def test_disabled_pp_is_bit_exact_and_does_not_decode_wb(tmp_path, monkeypatch):
    path = tmp_path / "旁路.tif"
    pixels = np.random.default_rng(4).integers(0, 65536, (30, 56, 3), dtype="u2")
    tifffile.imwrite(path, pixels, photometric="rgb")
    original = worker.apply_brand_lut
    seen = []

    def apply(rgb, key, **kw):
        assert isinstance(key, str)
        seen.append(key)
        return original(rgb, key, **kw)

    monkeypatch.setattr(worker, "apply_brand_lut", apply)
    for i, pp in enumerate((None, PictureProfile.select(enabled=False, use_wb=True),
                            PictureProfile.select(strength=0, use_wb=True))):
        folder = tmp_path / str(i)
        folder.mkdir()
        worker.render(path, "none", "raw", folder, layers=LookLayers(base_lut="bird_c", pp=pp),
                      brand_lut="bird_n", brand_strength=71, write_proxy=False)
        assert not (folder / "pp-base.npy").exists()
        if not i:
            baseline = (folder / "pixels.npy").read_bytes()
        assert (folder / "pixels.npy").read_bytes() == baseline
    assert seen == ["bird_c", "bird_n"] * 3


def test_cache_boundaries_and_wb_endpoints(tmp_path, monkeypatch):
    source = tmp_path / "夕阳.ARW"
    source.touch()
    rng = np.random.default_rng(655)
    zero, balanced = rng.integers(0, 65536, (2, 34, 64, 3), dtype="u2")
    decode, tables = [], []

    def develop(raw, *, raw_white_balance=None):
        decode.append(raw_white_balance)
        return SimpleNamespace(rgb=(balanced if raw_white_balance else zero).astype("f")/65535)

    def apply(rgb, key, **kwargs):
        tables.append("pp" if isinstance(key, dict) else key)
        if key == "bird_f":
            return ((rgb.astype("u4")**2) // 65535).astype("u2")
        return 65535 - rgb

    monkeypatch.setattr(image_pixels, "decode_image", develop)
    monkeypatch.setattr(worker, "apply_brand_lut", apply)
    monkeypatch.setattr(worker, "resolve_balance", lambda raw, mode, look, pp:
                        ((pp.params.kelvin, 1, 2, 1), "近似") if pp and pp.use_wb else (None, ""))
    last = None

    def run(name, pp, brand="bird_f"):
        nonlocal last
        folder = tmp_path / name
        folder.mkdir()
        worker.render(source, "none", "raw", folder, brand_lut=brand, layers=LookLayers(pp=pp, base_lut="bird_c"),
                      stage_cache=tmp_path, reuse_base=last, keep_brand_base=bool(brand), write_proxy=False)
        last = folder
        return np.load(folder / "pixels.npy")

    pp = PictureProfile.select(use_wb=True)
    np.testing.assert_array_equal(run("完整", pp, ""), balanced)
    assert tables == ["bird_c", "bird_c", "pp"]
    half = mix(65535 - zero, balanced, 50)
    result = run("半档", replace(pp, strength=50))
    np.testing.assert_array_equal(result, ((half.astype("u4")**2)//65535).astype("u2"))
    assert tables == ["bird_c", "bird_c", "pp", "bird_f"]
    np.testing.assert_array_equal(run("换品牌", replace(pp, strength=50), "bird_n"), 65535-half)
    assert tables[-2:] == ["bird_f", "bird_n"]
    run("换相位", replace(pp, params=replace(pp.params, phase=2)))
    assert tables.count("pp") == 2 and len(decode) == 2
    run("换白点", replace(pp, params=replace(pp.params, kelvin=5500)))
    assert len(decode) == 3 and tables.count("pp") == 3
    np.testing.assert_array_equal(run("关闭", None, ""), 65535-zero)
    assert len(decode) == 3
    source.write_bytes(b"changed")
    run("更新", pp)
    assert len(decode) == 5


def test_cached_subject_protection_survives_wb_redevelopment(tmp_path, monkeypatch):
    from image_denoise import subject

    raw = tmp_path / "白鹭.ARW"
    raw.touch()
    rgb = np.full((60, 72, 3), 25000, dtype="u2")
    mask = subject.BirdMask(np.full(rgb.shape[:2], 240, dtype="u1"), 1, "已识别白鹭",
                            (.4, .5), ((31, 27, 6),))
    monkeypatch.setattr(subject, "installed_models", lambda *_: ())
    monkeypatch.setattr(subject, "detect_subject", lambda *a, **kw: mask)
    monkeypatch.setattr(worker, "resolve_balance", lambda raw, mode, look, pp:
                        ((2, 1, 1, 1), "近似") if pp and pp.use_wb else (None, ""))
    seen = []

    def develop(*args, stages, **kwargs):
        stages.subject(rgb, {})
        seen.append((stages.white_balance, stages.features, stages.mask.focus))
        return rgb.copy()

    monkeypatch.setattr(worker, "_standard_raw_pixels", develop)
    last = None
    for i, pp in enumerate((None, PictureProfile.select(use_wb=True))):
        folder = tmp_path / str(i)
        folder.mkdir()
        worker.render(raw, "none", "denoise", folder, layers=LookLayers(pp=pp, protect_detail=True, background=0),
                      luma_strength=0, chroma_strength=0, sharpen=40, detail_preset=True,
                      stage_cache=tmp_path, reuse_base=last, write_proxy=False)
        last = folder
    assert seen == [(None, mask.features, mask.focus), ((2, 1, 1, 1), mask.features, mask.focus)]


def test_cli_help_lists_pp_and_denoise_strengths(capsys):
    with pytest.raises(SystemExit) as done:
        worker.main(["render", "--help"])
    assert done.value.code == 0
    help_text = capsys.readouterr().out
    assert all(option in help_text for option in ("--pp-strength", "--pp-wb", "reala_ace_a", "60% / 98%"))


def test_cli_export_baked_and_preview_with_chinese(tmp_path):
    raw, folder = tmp_path / "林中.tif", tmp_path / "预览"
    pixels = np.random.default_rng(5).integers(0, 65536, (246, 322, 3), dtype="u2")
    tifffile.imwrite(raw, pixels, photometric="rgb")
    folder.mkdir()
    meta = PhotoMetaDataXMP()
    meta.update_json_field(str(raw), "pp_note", lambda _: "蓝天与白鹭")
    source = raw.read_bytes(), raw.with_suffix(".xmp").read_bytes()
    args = ["render", "--raw", str(raw), "--folder", str(folder), "--mode", "raw",
            "--pp", "reala_ace_a", "--pp-strength", "50", "--brand-lut", "bird_n", "--keep-brand-base"]
    assert worker.main(args) == 0
    output = tmp_path / "成片.tif"
    assert worker.main(["export", "--folder", str(folder), "--destination", str(output), "--brand-strength", "37"]) == 0
    half = mix(pixels, apply_brand_lut(pixels, cube(PRESETS["reala_ace_a"])), 50)
    expected = mix(half, apply_brand_lut(half, "bird_n"), 37)
    actual = tifffile.imread(output)
    assert actual.dtype == np.uint16
    np.testing.assert_array_equal(actual, expected)
    image, _ = read_look_preview(folder, running, brand_strength=37)
    data = image.constBits()
    data.setsize(image.sizeInBytes())
    np.testing.assert_array_equal(np.frombuffer(data, np.uint8).reshape(*pixels.shape[:2], 4)[..., 2::-1], expected >> 8)
    assert meta.read_json_field(str(output), "pp_note") == "蓝天与白鹭"
    assert meta.read_json_field(str(output), BAKED_FIELD)["baked"] is True
    assert meta.read_json_field(str(output), LOOK_FIELD) is None
    assert RecipeStore().load(output).current.recipe.is_identity()
    restored = read_look(output.with_suffix(".xmp"), running)
    assert restored.layers.pp == PictureProfile.select(strength=50)
    assert restored.strength == 37 and restored.fmt == "tiff"
    assert source == (raw.read_bytes(), raw.with_suffix(".xmp").read_bytes())


def test_drag_sample_and_later_edits_use_same_pp_and_selected_brand_strength(tmp_path):
    from app_common.image_output_paths import ImageOutputOptions
    from app_common.photo_edit.export import export_recipe
    from app_common.photo_edit.model import AdjustmentStep
    from SuperViewer.superviewer.photo_edit_sources import CameraRawInput
    from SuperViewer.superviewer.sony_pp_live import _sample

    raw, folder = tmp_path / "蓝天.tif", tmp_path / "全幅"
    pixels = np.random.default_rng(27).integers(0, 65536, (120, 160, 3), dtype="u2")
    tifffile.imwrite(raw, pixels, photometric="rgb")
    folder.mkdir()
    pp = PictureProfile.select(strength=65)
    worker.render(raw, "none", "raw", folder, stage_cache=tmp_path, write_proxy=False,
                  layers=LookLayers(pp=pp), brand_lut="bird_n", keep_brand_base=True)
    full = apply_brand_lut(pixels, cube(pp.params))
    for amount in (0, 31, 65, 100):
        key = SimpleNamespace(layers=LookLayers(pp=replace(pp, strength=amount)), brand_lut="bird_n")
        image, rect, size = _sample(folder, tmp_path, key, 43, (.25, .5, 1, 1), running)
        assert size == (160, 120) and rect == (40, 60, 160, 120)
        base = mix(pixels, full, amount)
        frame = mix(base, apply_brand_lut(base, "bird_n"), 43)
        assert image.pixelColor(11, 7).getRgb()[:3] == tuple(frame[67, 51] >> 8)

    state = RecipeStore().load(raw)
    state.current.recipe.steps.append(AdjustmentStep("invert"))
    developed = CameraRawInput(str(raw), SimpleNamespace(name=str(folder)), 43, size, "显影")
    target = Path(export_recipe(state, ImageOutputOptions(format="tiff"), developed=developed))
    base = mix(pixels, full, pp.strength)
    expected = mix(base, apply_brand_lut(base, "bird_n"), 43)
    np.testing.assert_allclose(tifffile.imread(target).astype(float), 65535 - expected, atol=4)
    restored = read_look(target, running)
    assert restored.layers.pp == pp and restored.strength == 43
    assert RecipeStore().load(target).current.recipe.is_identity()


def test_actual_arw_pp_only_batch_and_source_restore(tmp_path):
    path = Path(__file__).parents[2] / "benchmark" / "DSC01182.ARW"
    if not path.exists() or path.stat().st_size < 1024:
        pytest.skip("没有仓库的 A1M2 样片")
    raw = tmp_path / "飞鸟.ARW"
    raw.write_bytes(path.read_bytes())
    pp = PictureProfile.select("astia_a", strength=57)
    pp = replace(pp, params=replace(pp.params, phase=-4), custom=True)
    recipe = LookRecipe(mode="raw", detail="off", layers=LookLayers(pp=pp), fmt="tiff")
    save_look(raw, recipe, running)
    assert read_look(raw, running) == recipe
    saved = raw.with_suffix(".xmp").read_bytes()
    reports = []
    results = apply_recipes([raw, raw], recipe, str(tmp_path), 0, cancelled=running,
                            progress=lambda *args: None, on_result=reports.append)
    assert len(results) == 1 and results == reports and not results[0].error
    output, = tmp_path.glob("*.tif")
    assert "_pp_astia_a_57pct" in output.name and read_look(output, running) == recipe
    assert raw.read_bytes() == path.read_bytes() and saved == raw.with_suffix(".xmp").read_bytes()
    with tifffile.TiffFile(output) as t:
        assert t.pages[0].dtype == np.uint16 and t.pages[0].imagewidth > 5000
