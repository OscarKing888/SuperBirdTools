"""LUT 临时反馈只复用签名一致的显影底图，不改变正式成片。"""
from dataclasses import replace
import json
import threading

import numpy as np
import pytest

from app_common.image_processing_types import ImageProcessingCancelled
from app_common.photo_edit.brand_luts import brand_lut_path
from app_common.photo_edit.local_luts import import_local_lut
from image_denoise.adaptive_detail import ADAPTIVE_ID
from SuperViewer.superviewer import sony_look_live as live, sony_look_section as ui
from SuperViewer.superviewer.sony_look_recipe import LookLayers
from SuperViewer.superviewer.sony_look_strength import brand_rows
from SuperViewer.superviewer.sony_look_worker import _apply_layer, fingerprint
from SuperViewer.superviewer.sony_pp import PictureProfile
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_panel import _open
from SuperViewer.tests.test_sony_look_workflow import ready


def _base(folder, *, height=144, width=256):
    raw = folder / "显影.ARW"
    raw.write_bytes(b"raw")
    group = LookLayers(pp=PictureProfile.select(), protect_color=True)
    key = ui.LookSelection(raw, "none", "denoise", None, (60, 98), True, "bird_n", 40, group)
    rng = np.random.default_rng(23)
    pixels = rng.integers(0, 65535, (height, width, 3), dtype=np.uint16)
    alpha = rng.integers(0, 256, (height, width), dtype=np.uint8)
    np.save(folder / "subject.npy", alpha)
    np.save(folder / "brand-base.npy", pixels)
    np.save(folder / "pixels.npy", 65535 - pixels)
    record = dict(brand_lut=key.brand_lut, brand_base=True, brand_lut_strength=100, inputs=fingerprint([raw]),
                  denoise_detail_preset=ADAPTIVE_ID, width=width, height=height, subject_count=1)
    (folder / "result.json").write_text(json.dumps(record), encoding="utf-8")
    return key, pixels, alpha


def _rgb(image):
    data = image.constBits()
    data.setsize(image.sizeInBytes())
    return np.frombuffer(data, np.uint8).reshape(image.height(), image.width(), 4)[:, :, 2::-1]


@pytest.mark.parametrize("lut", ["x100vi-reala-ace", "effect-warm", "personal"])
def test_live_samples_post_pp_base_with_same_mask_and_strength_as_final(tmp_path, monkeypatch, lut):
    old, base, alpha = _base(tmp_path)
    if lut == "personal":
        monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
        lut = import_local_lut(brand_lut_path("x100vi-reala-ace"))
    key = old._replace(brand_lut=lut, layers=replace(old.layers, color=72, light=54, highlights=True))
    image, bounds, size = live._sample(tmp_path, old, key, 43, (.25, .25, .75, .75), None)
    assert bounds == (64, 36, 192, 108) and size == (256, 144)
    full = _apply_layer(base, lut, 43, True, None, layers=key.layers, alpha=alpha)
    expected = np.concatenate([b for _, b in brand_rows(full, None, 100, display=True, adaptive=True)])
    np.testing.assert_array_equal(_rgb(image), expected[36:108, 64:192])
    np.testing.assert_array_equal(np.load(tmp_path / "pixels.npy"), 65535 - base)


def test_live_off_and_strength_use_endpoint_without_decoding_lut(tmp_path, monkeypatch):
    old, base, _ = _base(tmp_path)
    monkeypatch.setattr(live, "_apply_layer", lambda *_a, **_k: pytest.fail("不应重新解析色表"))
    for lut, strength in (("", 100), ("land_f", 0), (old.brand_lut, 36)):
        image, *_ = live._sample(tmp_path, old, old._replace(brand_lut=lut), strength, (0, 0, 1, 1), None)
        expected = brand_rows(65535 - base, base, strength if lut else 0, display=True, adaptive=True)
        np.testing.assert_array_equal(_rgb(image), np.concatenate([b for _, b in expected]))


def test_live_rejects_stale_base_and_limits_overlay_size(tmp_path):
    old, *_ = _base(tmp_path, height=192, width=2400)
    key = old._replace(brand_lut="")
    vp = (0., 0., 1., 1.)
    image, bounds, size = live._sample(tmp_path, old, key, 100, vp, None)
    assert image.width() <= 1100 and image.height() * 2400 == image.width() * 192
    assert bounds == (0, 0, 2400, 192) and size == (2400, 192)
    for changed in (key._replace(mode="raw"), key._replace(strengths=(61, 98)),
                    key._replace(layers=replace(key.layers, pp=None)),
                    key._replace(layers=replace(key.layers, base_lut="bird_f")),
                    key._replace(layers=replace(key.layers, refine=True)),
                    key._replace(layers=replace(key.layers, protect_color=False))):
        assert not live.compatible_base(old, changed)
    with pytest.raises(ImageProcessingCancelled):
        live._sample(tmp_path, old, key, 100, vp, lambda: True)
    assert live._sample(tmp_path, old, key, 100, (0., 0., 0., 0.), None) is None
    old.raw.write_bytes(b"changed")
    assert live._sample(tmp_path, old, key, 100, vp, None) is None


def test_live_coalesces_lut_switches_and_never_replaces_full_frame(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    canvas = window.preview_panel.canvas
    source = canvas._source_pixmap.toImage()
    render = ui.render_look
    full_gate, first_gate, first_start = threading.Event(), threading.Event(), threading.Event()
    requested = []
    original = live._sample

    def pause_full(*args, **kwargs):
        assert full_gate.wait(15)
        return render(*args, **kwargs)

    def pause_first(folder, previous, key, strength, viewport, stop):
        requested.append(key.brand_lut)
        if len(requested) == 1:
            first_start.set()
            assert first_gate.wait(15)
            # 模拟已计算完却晚于下一次选择才抵达的旧帧。
            return source, (0, 0, 64, 48), (64, 48)
        return original(folder, previous, key, strength, viewport, stop)

    monkeypatch.setattr(ui, "render_look", pause_full)
    monkeypatch.setattr(live, "_sample", pause_first)
    try:
        s.brand.setCurrentIndex(s.brand.findData("bird_n"))
        _wait_until(first_start.is_set)
        s.brand.setCurrentIndex(s.brand.findData("land_f"))
        s.brand.setCurrentIndex(s.brand.findData("x100vi-reala-ace"))
        first_gate.set()
        _wait_until(lambda: s.lut_live.showing and s._job is not None, timeout=10)
        item = canvas.look_overlay.layer["partial"]
        assert item[0].pixelColor(2, 2).red() == 226 and item[2] == (64, 48)
        assert canvas._source_pixmap.toImage() == source
        assert s.current_result() is None
        s.lut_live.request()
        s.lut_live.request()
        assert not s.lut_live.timer.isActive()
        assert requested == ["bird_n", "x100vi-reala-ace"]
        # 放大后按当前可见区域重取样，正式显影尚未结束时仍能响应强度调整。
        monkeypatch.setattr(s, "viewport_provider", lambda _path: (.25, .25, .75, .75))
        s.lut_live.viewport_changed()
        _wait_until(lambda: s.lut_live.showing)
        assert canvas.look_overlay.layer["partial"][1] == (16, 12, 48, 36)
        s.brand_strength.spin.setValue(50)
        _wait_until(lambda: s.lut_live.showing)
        mixed = canvas.look_overlay.layer["partial"][0].pixelColor(2, 2)
        assert 148 < mixed.red() < 226
        s.preview_check.click()
        assert not s.lut_live.showing and canvas.look_overlay is None
        s.preview_check.click()
    finally:
        first_gate.set()
        full_gate.set()
    _wait_until(lambda: ready(s) and not s._helpers, timeout=10)
    assert s.current_result().image.pixelColor(2, 2) == mixed
    assert canvas.look_overlay is None and not s.lut_live.showing
