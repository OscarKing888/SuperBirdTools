"""从个人库切换富士机身和批次时，保留同一胶片、配方和缩略图取景。"""
from pathlib import Path

import pytest
import tifffile

from app_common.photo_edit.brand_luts import XT5_LUTS
from app_common.photo_edit.local_luts import import_local_lut
from fuji_lut import chart, tags
from fuji_lut.catalog import BUILTIN, BUILTIN_FILMS, XT5_FIT, FilmCatalog, Group, capture
from SuperViewer.superviewer.photo_edit_forms import XT5_CATEGORY
from SuperViewer.superviewer.sony_look_as_shot import AS_SHOT
from SuperViewer.superviewer.sony_look_batch import apply_recipes
from SuperViewer.superviewer.sony_look_recipe import LookRecipe
from SuperViewer.superviewer.sony_look_xmp import read_look, save_look
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_as_shot import write_hif
from SuperViewer.tests.test_sony_look_panel import _open
from SuperViewer.tests.test_sony_look_workflow import ready


def _title(model, batch, film):
    return tags.cube_stem(dict(model=model, batch_tag=batch, chart_tag="网卡-PB02"), film)


def _sample(folder, model, batch, factors, film="REALA ACE"):
    cube = folder / (_title(model, batch, film) + ".cube")
    chart.write_cube(cube, chart.targets(100)[0][:chart.NODES] * factors)
    return import_local_lut(cube)


def test_legacy_renames_and_ambiguous_batches_preserve_all_ids():
    assert set(BUILTIN_FILMS.values()) == set(chart.FILMS)
    assert capture("X-T50 REALA ACE sRGB 33") == (Group("X-T50", "未标记"), "REALA ACE")
    assert capture("本地 · GFX100SII 【自备】 Classic Neg. sRGB 33 (baad1234)") == (
        Group("GFX100S II", "自备"), "Classic Neg")
    assert capture("富士 · REALA ACE 风格") is None
    assert capture("X-T50 【普通】 其他 sRGB 33") is None
    title = _title("GFX100 II", "第二组", "REALA ACE")
    labels = {"local-12345678": "已改名", "local-abcdef12": title, "local-other": "普通"}
    index = FilmCatalog(labels, {"local-12345678": title})
    assert index.matches("REALA ACE") == ["x100vi-reala-ace", "xt5-dr200-v1-reala-ace",
                                         "local-12345678", "local-abcdef12"]
    first, second = index.models["GFX100 II"]
    assert first.label == "第二组 · 网卡-PB02" and second.label.endswith("(abcdef12)")
    assert index.preferred("GFX100 II", "ASTIA", BUILTIN) is None


def test_sixty_captures_do_not_add_sixty_rows(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch, choose=None)
    count = s.brand.count()
    labels = {"local-normal": "本地 · 我的日常色调"}
    for model, batch in (("X-T50", "甲"), ("X-T50", "乙"), ("GFX100S II", "乙")):
        for film in chart.FILMS:
            labels[f"local-{len(labels):064x}"] = _title(model, batch, film)
    s._add_local_luts(labels, {})
    assert s.brand.count() == count + 2  # 一条普通 LUT 和一条分隔线。
    assert s.brand.findData("local-normal") >= 0
    assert len(s.fuji.catalog.groups) == 5
    for film in chart.FILMS:
        assert len(s.fuji.catalog.matches(film)) == 5
        assert sum(f"富士 · {film}" == s.brand.itemText(i) for i in range(s.brand.count())) == 1
    other = s.fuji.catalog.models["GFX100S II"][0]
    assert s.fuji.catalog.preferred("X-T50", "ACROS", other).batch == "乙"
    assert sum(key in s.fuji.catalog.entries for key, _ in s.gallery._options("全部风格")) == 20


def test_hif_xmp_and_tiff_keep_same_film_with_different_batches(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    photo = tmp_path / "同一张照片.HIF"
    write_hif(photo)
    original = photo.read_bytes()
    outputs = []

    def running():
        return False

    for batch, factors in (("第一轮", [0.5, 1, 1]), ("第二轮", [1, 0.5, 1])):
        key = _sample(tmp_path, "X-T50", batch, factors)
        recipe = LookRecipe(mode="heif", look=AS_SHOT, detail="off", brand=key, strength=80, fmt="tiff")
        save_look(photo, recipe, running)
        restored = read_look(photo, running)
        assert restored == recipe
        result, = apply_recipes([photo], restored, str(tmp_path), 0, cancelled=running,
                                progress=lambda *args: None, on_result=lambda result: None)
        assert result.status == "success", result.error
        output = Path(result.destination)
        assert read_look(output, running) == recipe
        outputs.append(tifffile.imread(output))
    a, b = outputs
    assert a.shape == b.shape == (64, 32, 3) and photo.read_bytes() == original
    assert a[..., 0].mean() < b[..., 0].mean() and a[..., 1].mean() > b[..., 1].mean()
    assert (a[..., 2] == b[..., 2]).all()


def test_compare_same_film_after_capture_then_rename_restore_delete_and_export(window, tmp_path, monkeypatch):
    s, photo, calls = _open(window, tmp_path, monkeypatch)
    picker, gallery = s.fuji, s.gallery
    builtin = "x100vi-reala-ace"
    s.brand.setCurrentIndex(s.brand.findData(builtin))
    s.brand_strength.spin.setValue(55)
    _wait_until(lambda: ready(s))
    original = s._selection()
    first = _sample(tmp_path, "X-T50", "A", [0.65, 1, 1])
    second = _sample(tmp_path, "X-T50", "B", [1, 0.68, 1])
    other = _sample(tmp_path, "GFX100S II", "C", [1, 1, 0.71])
    missing = _sample(tmp_path, "X-T50", "D", [1, 1, 1], "ASTIA")
    _sample(tmp_path, "X-M5", "E", [1, 1, 1], "Velvia")
    s.refresh_capture_library()
    _wait_until(lambda: len(picker.catalog.groups) == 7)
    assert s._selection() == original and s.photo == photo
    picker.model.setCurrentText("X-T50")
    assert s.brand.currentData() == first
    assert not picker.model.model().item(picker.model.findData("X-M5")).isEnabled()
    assert not picker.batch.model().item(2).isEnabled() and "未采集" in picker.batch.itemText(2)
    picker.batch.setCurrentIndex(picker.batch.findData(second))
    assert s._selection() == original._replace(brand_lut=second)
    recipe = s.extra.value()
    picker.following.click()
    assert s.brand.currentData() == other
    picker.following.click()
    assert s.brand.currentData() == builtin
    picker.previous.click()
    picker.model.setCurrentText("X-T50")
    assert s.brand.currentData() == second and s.brand_strength.value() == 55
    assert s.photo == photo and calls.count("catalogue") == 1
    picker.compare.click()
    assert gallery.category.currentText() == "同胶片对比"
    assert list(gallery._items) == [builtin, "xt5-dr200-v1-reala-ace", first, second, other]
    _wait_until(lambda: ready(s) and all(not item.icon().isNull() for item in gallery._items.values()))
    assert gallery._items[other].text() == "GFX100S II\nC\n网卡-PB02"
    canvas = window.preview_panel.canvas
    gallery.hover(gallery._items[other])
    _wait_until(lambda: canvas.look_overlay and "hover" in canvas.look_overlay.layer)
    assert s.extra.value() == recipe
    gallery.cancel_hover()
    icons = {k: item.icon().cacheKey() for k, item in gallery._items.items()}
    s.viewport_provider = lambda path: (.25, 0., .75, .5)
    canvas.viewport_interacted.emit()
    _wait_until(lambda: all(item.icon().cacheKey() != icons[k] for k, item in gallery._items.items()))
    assert s.extra.value() == recipe
    gallery.choose(gallery._items[other])
    assert picker.model.currentText() == "GFX100S II"
    assert s.brand.currentText() == "富士 · REALA ACE"
    s.extra.apply(recipe)
    assert s.brand.currentData() == second and picker.batch.currentText() == "B · 网卡-PB02"
    gallery.name.setText("中文改名")
    gallery.rename.click()
    assert s.brand.currentData() == second and picker.batch.currentText() == "B · 网卡-PB02"
    assert "B · 网卡-PB02" in gallery._items[second].toolTip()
    gallery.category.setCurrentText("本批胶片")
    assert list(gallery._items) == [second]
    s.brand.setCurrentIndex(s.brand.findData(missing))
    assert picker.batch.currentText() == "D · 网卡-PB02"
    assert list(gallery._items) == [missing]
    s.extra.apply(recipe)
    _wait_until(lambda: ready(s))
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: s.status.text().startswith("已导出"))
    assert calls[-1][-2:] == (second, 55)
    gallery.remove.click()
    gallery.remove.click()
    assert second not in picker.catalog.entries and not s.brand.currentData()
    with pytest.raises(ValueError, match="个人 LUT 缺失"):
        s.extra.apply(recipe)
    s.fuji.select(first)
    assert picker.batch.currentText() == "A · 网卡-PB02"


def test_xt5_built_in_switch_without_library_then_keep_hardware_batch_separate(window, tmp_path, monkeypatch):
    s, photo, _ = _open(window, tmp_path, monkeypatch)
    picker, gallery = s.fuji, s.gallery
    s.brand.setCurrentIndex(s.brand.findData("x100vi-reala-ace"))
    s.brand_strength.spin.setValue(70)
    assert picker.model.isEnabled() and picker.compare.isVisible()
    assert picker.batch.currentText() == "DR100 实测 · RAWmakase"
    picker.model.setCurrentText("X-T5")
    key = "xt5-dr200-v1-reala-ace"
    assert s.brand.currentData() == key and picker.batch.currentText() == XT5_FIT.label
    assert "voronkovsa" in picker.batch.toolTip() and "6 张" in picker.batch.toolTip()
    assert s.brand_strength.value() == 70 and s.photo == photo
    _wait_until(lambda: ready(s))
    recipe = s.extra.value()
    picker.compare.click()
    assert list(gallery._items) == ["x100vi-reala-ace", key]
    assert gallery._items[key].text() == "X-T5\nDR200 拟合\nvoronkovsa"
    assert not gallery.manage.isVisible()
    assert not (tmp_path / "个人库" / "library.sqlite3").exists()
    # 用测试表模拟同机型的个人采集组，确保没有重名覆盖。
    personal = _sample(tmp_path, "X-T5", "租机", [0.95, 1., 1.])
    s.refresh_capture_library()
    _wait_until(lambda: picker.batch.count() == 2)
    assert s.extra.value() == recipe and list(gallery._items) == ["x100vi-reala-ace", key, personal]
    picker.following.click()
    assert s.brand.currentData() == personal and gallery.manage.isVisible()
    picker.previous.click()
    assert s.extra.value() == recipe
    gallery.category.setCurrentText(XT5_CATEGORY)
    assert tuple(gallery._items) == tuple(XT5_LUTS)
    gallery.choose(gallery._items["xt5-dr200-v1-acros-r"])
    assert picker.batch.currentText() == XT5_FIT.label and "ACROS + R" in s.brand.currentText()
    s.lut_group.set_expanded(False)
    s.lut_group.set_expanded(True)
    assert s.brand.currentData() == "xt5-dr200-v1-acros-r"
    picker.previous.click()
    assert s.brand.currentData() == "x100vi-acros-r"
    s.extra.apply(recipe)
    assert s.brand.currentData() == key and picker.batch.currentText() == XT5_FIT.label
    _wait_until(lambda: ready(s))
