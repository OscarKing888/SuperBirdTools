"""直接选择 HEIF 时用当前成片预览和导出，不要求同名 ARW。"""
from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pillow_heif
import pytest
import tifffile

from app_common.exif_io.photo_meta import PhotoMetaDataXMP
from app_common.photo_edit.brand_luts import apply_brand_lut
from app_common.photo_edit.storage import LOOK_FIELD
from SuperViewer.superviewer import sony_look_task as task, sony_look_worker as worker
from SuperViewer.superviewer.sony_look_as_shot import AS_SHOT
from SuperViewer.superviewer.sony_look_batch import apply_recipes
from SuperViewer.superviewer.sony_look_library import save_recipe
from SuperViewer.superviewer.sony_look_recipe import LookLayers, LookRecipe
from SuperViewer.superviewer.sony_look_xmp import read_look, save_look
from SuperViewer.superviewer.sony_pp import PictureProfile, cube
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_as_shot import write_hif
from SuperViewer.tests.test_sony_look_workflow import ready


def running():
    return False


@pytest.mark.parametrize("suffix", [".HiF", ".HEIF", ".heic"])
def test_heif_catalogue_never_looks_for_a_paired_raw_or_decodes(tmp_path, monkeypatch, suffix):
    photo = tmp_path / ("照片" + suffix)
    photo.touch()
    photo.with_suffix(".ARW").touch()
    monkeypatch.setattr(task, "_run", lambda *args: pytest.fail("选择时只读取 LUT 库"))
    monkeypatch.setattr(task, "_sibling", lambda *args: pytest.fail("不应自动配对"))
    monkeypatch.setattr(task, "local_lut_labels", lambda: {"local-1": "旅行"})
    info = task.read_choices(photo, "", tmp_path, running)
    assert info["raw"] == photo and info["as_shot"] and not info["looks"]
    assert info["external"] is None and info["local_luts"]["local-1"] == "旅行"


@pytest.mark.parametrize("brand", ["bird_n", "x100vi-reala-ace", "xt5-dr200-v1-reala-ace"])
def test_hif_pp_brand_and_cache_are_bound_to_the_selected_file(tmp_path, brand):
    photo = tmp_path / "独立成片.HIF"
    write_hif(photo)
    original = photo.read_bytes()
    args = ["render", "--mode", "heif", "--raw", str(photo), "--folder", str(tmp_path),
            "--pp", "reala_ace_a", "--pp-wb", "--brand-lut", brand, "--keep-brand-base", "--no-proxy"]
    assert worker.main(args) == 0
    record = json.loads((tmp_path / "result.json").read_text("utf-8"))
    assert record["look"] == AS_SHOT and len(record["inputs"]) == 1 and "保留" in record["pp_wb_note"]
    data = pillow_heif.open_heif(photo, convert_hdr_to_8bit=False, hdr_to_16bit=True)
    rgb = np.rint((np.asarray(data)[:, :data.size[0]] >> 6).astype(float) * 65535 / 1023).astype(np.uint16)
    assert len(np.unique(rgb)) > 900
    pp = apply_brand_lut(rgb, cube(PictureProfile.select().params))
    np.testing.assert_array_equal(np.load(tmp_path / "pp-base.npy"), rgb)
    np.testing.assert_array_equal(np.load(tmp_path / "brand-base.npy"), pp)
    # 另存同名 RAW 不改变当前成片的身份，也不触发自动换底图。
    photo.with_suffix(".ARW").write_bytes(b"unrelated")
    assert task.result_is_current(tmp_path)
    dest = tmp_path / "合成.tif"
    worker.export(tmp_path, dest, brand_strength=45)
    actual = tifffile.imread(dest)
    target = (pp.astype("u4") * 55 + apply_brand_lut(pp, brand).astype("u4") * 45 + 50) // 100
    assert actual.dtype == np.uint16
    np.testing.assert_array_equal(actual, target)
    restored = read_look(dest, running)
    assert restored.brand == brand
    assert restored.mode == "heif" and restored.strength == 45 and restored.layers.pp.use_wb
    assert photo.read_bytes() == original and not photo.with_suffix(".xmp").exists()
    photo.write_bytes(b"changed")
    assert not task.result_is_current(tmp_path)
    with pytest.raises(ValueError, match="变化"):
        worker.export(tmp_path, tmp_path / "过期.tif")


@pytest.mark.parametrize("bits", [8, 12])
def test_heif_expands_native_codes_without_extra_rotation(tmp_path, bits):
    path = tmp_path / "成片.heic"
    mode = "RGB" if bits == 8 else "RGB;12"
    values = np.random.default_rng(24).integers(0, 1 << bits, (32, 64, 3), dtype="u1" if bits == 8 else "u2")
    image = pillow_heif.from_bytes(mode, (64, 32), values.tobytes())
    image.save(path, bit_depth=bits, quality=-1, chroma="444", save_nclx_profile=True,
               color_primaries=1, transfer_characteristics=13, matrix_coefficients=1)
    worker.render(path, AS_SHOT, "heif", tmp_path, write_proxy=False)
    decoded = pillow_heif.open_heif(path, convert_hdr_to_8bit=False, hdr_to_16bit=False)
    expected = np.rint(np.asarray(decoded)[:, :64].astype(float) * 65535 / (2**bits - 1))
    np.testing.assert_array_equal(np.load(tmp_path / "pixels.npy"), expected)


def test_same_stem_xmp_keeps_camera_and_raw_recipes_independent(tmp_path):
    photo = tmp_path / "树上的鸟.HIF"
    raw = photo.with_suffix(".ARW")
    raw.touch()
    write_hif(photo)
    metadata = PhotoMetaDataXMP()
    metadata.update_json_field(str(photo), "pp_note", lambda _: "林中白鹭")
    a = LookRecipe(mode="raw", detail="off", brand="bird_n", strength=37,
                   layers=LookLayers(pp=PictureProfile.select()))
    b = replace(a.for_heif(), strength=65)
    save_look(raw, a, running)
    save_look(photo, b, running)
    save_look(raw, replace(a, strength=5), running)
    assert read_look(photo, running) == b and read_look(raw, running).strength == 5
    assert read_look(photo.with_suffix(".xmp"), running, prefer_heif=True) == b
    assert metadata.read_json_field(str(photo), "pp_note") == "林中白鹭"
    assert raw.stat().st_size == 0
    with pytest.raises(ValueError, match="RAW"):
        LookRecipe().for_heif()
    with pytest.raises(ValueError, match="RAW"):
        replace(a, look="Standard").for_heif()


def test_hif_batch_lut_only_and_hdr_rejection(tmp_path):
    photo = tmp_path / "春天.HIF"
    write_hif(photo)
    recipe = LookRecipe(mode="heif", look=AS_SHOT, detail="off", brand="bird_n", strength=40, fmt="tiff")
    results = apply_recipes([photo], recipe, str(tmp_path), 0, cancelled=running,
                            progress=lambda *args: None, on_result=lambda result: None)
    assert results[0].status == "success", results[0].error
    output = Path(results[0].destination)
    assert read_look(output, running) == recipe
    assert PhotoMetaDataXMP().read_json_field(str(output), LOOK_FIELD) is None
    hdr = tmp_path / "高动态.HIF"
    write_hif(hdr, transfer=18)
    with pytest.raises(ValueError, match="HDR"):
        worker.render(hdr, AS_SHOT, "heif", tmp_path, write_proxy=False)
    with pytest.raises(ValueError, match="HEIF"):
        worker.render(photo, "none", "denoise", tmp_path, write_proxy=False)


def test_hif_panel_shows_lut_pp_without_raw_and_resets_on_switch(window, tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    photo = tmp_path / "DSC01090.HIF"
    write_hif(photo)
    raw_recipe = LookRecipe(mode="raw", detail="off", brand="bird_n", strength=45,
                            layers=LookLayers(pp=PictureProfile.select()))
    save_recipe("复用外观", raw_recipe)
    window.show()
    window._on_file_selected_from_list(str(photo))
    panel = window.color_adjust_panel
    window.image_info_tabs.setCurrentWidget(panel)
    s = panel.sony_looks
    _wait_until(lambda: s.raw == photo and not s._job)
    assert s.lut_group.isVisible() and s.brand.isVisible() and s.pp.group.isVisible()
    assert s.brand.isEnabled() and s.pp.choice.isEnabled() and s.import_button.isEnabled()
    assert not s.denoise_group.isVisible() and not s.raw_field.isVisible()
    assert s.look.currentData() == AS_SHOT and s._selection().mode == "heif"
    assert s.extra.recipe.findData("复用外观") >= 0 and s.extra.recipe.findData("拍鸟标准") < 0
    assert not s.pp.value and not s.current_result() and not s.brand.currentData()
    s.extra.apply(raw_recipe)
    _wait_until(lambda: ready(s), 12)
    assert not s.pp.wb.isVisible() and not s.pp.standard.isVisible()
    assert s.brand_strength.value() == 45 and s.extra.value().mode == "heif"
    s.pp.compare.click()
    _wait_until(lambda: len(s.pp.dialog.canvas.frames) == 4)
    assert not photo.with_suffix(".xmp").exists()
    s.pp.save.click()
    _wait_until(lambda: "已保存" in s.status.text())
    assert read_look(photo, running) == s.extra.value()
    next_raw = tmp_path / "切回.ARW"
    next_raw.touch()
    from SuperViewer.superviewer import sony_look_section as ui
    monkeypatch.setattr(ui, "read_choices", lambda *a: dict(raw=next_raw, external=None, looks={"Standard": "ST"}))
    s.set_target(next_raw, "A")
    _wait_until(lambda: s.raw == next_raw and not s._job)
    assert s.denoise_group.isVisible() and s.mode.isVisible() and s.mode.currentData() == "raw"
    assert s.mode.findData("heif") == -1 and s.look.currentData() == "Standard" and s.look.isEnabled()
    assert not s.pp.value and not s.pp.dialog.isVisible() and not s.brand.currentData()
