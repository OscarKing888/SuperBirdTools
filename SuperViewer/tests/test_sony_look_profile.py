"""完全合成的相机矩阵和压缩测试表，无需安装或分发 Adobe 配置。"""
from dataclasses import replace
import hashlib
import json
import struct
from types import SimpleNamespace
import zlib

import numpy as np
import pytest
import tifffile

from SuperViewer.superviewer import sony_look_profile as profile, sony_look_worker as worker
from SuperViewer.superviewer.sony_look_recipe import LookLayers, LookRecipe


def test_local_profile_works_even_without_camera_look_tables(tmp_path, monkeypatch):
    from SuperViewer.superviewer import sony_look_task

    def no_catalogue(*args):
        raise ValueError("无外观表")

    raw = tmp_path / "标准显影.ARW"
    tifffile.imwrite(raw, np.zeros((9, 8), "u1"), extratags=[(272, "s", 0, profile.MODEL, True)])
    monkeypatch.setattr(sony_look_task, "_run", no_catalogue)
    monkeypatch.setattr(sony_look_task, "local_lut_labels", lambda: {})
    monkeypatch.setattr(profile, "available", lambda model: model == profile.MODEL)
    info = sony_look_task.read_choices(raw, "", tmp_path, lambda: False)
    assert info["base_profile"] and not info["looks"]


def test_profile_rejects_already_processed_inputs_and_missing_versions(tmp_path, monkeypatch):
    layers = LookLayers(base_lut=profile.PROFILE_KEY)
    for mode, look in (("external", "none"), ("raw", "as-shot"), ("denoise", "FL"), ("acr", "Standard")):
        with pytest.raises(ValueError, match="标准 RAW"):
            LookRecipe(detail="off", layers=layers, mode=mode, look=look)
        with pytest.raises(ValueError, match="标准 RAW"):
            worker.render(tmp_path / "飞鸟.ARW", look, mode, tmp_path, layers=layers)
    pair = tmp_path / "测试.dcp", tmp_path / "测试.xmp"
    monkeypatch.setattr(profile, "profile_paths", lambda: pair)
    assert not profile.available(profile.MODEL)
    pair[0].write_bytes(b"profile")
    pair[1].write_bytes(b"bogus")
    assert not profile.available(profile.MODEL)
    monkeypatch.setattr(profile, "_DCP_HASH", hashlib.sha256(b"profile").hexdigest())
    assert not profile.available(profile.MODEL)
    pair[1].write_text(f'<root xmlns:c="{profile._CRS[1:-1]}" c:LookTable="A" c:Table_A="sample"/>', encoding="utf-8")
    assert not profile.available(profile.MODEL)
    monkeypatch.setattr(profile, "_TABLE_HASH", hashlib.sha256(b"sample").hexdigest())
    assert profile.available(profile.MODEL)
    assert not profile.available("ILCE-7CM2")
    source = tmp_path / "其它相机.ARW"
    tifffile.imwrite(source, np.zeros((8, 8), "u1"))
    with pytest.raises(ValueError, match="A1M2"):
        profile.build_profile(source, pair)


def test_synthetic_hsv_table_digit_order_hue_wrap_and_neutral_ramp():
    table = np.zeros((16, 36, 16, 3), "<f4")
    table[:, :, :, 1:] = 1
    table[:, 0, :, 0] = 20
    body = struct.pack("<5I", 0, 1, 36, 16, 16) + table.tobytes() + bytes(4)
    compressed = struct.pack("<I", len(body)) + zlib.compress(body)
    words = np.frombuffer(compressed + bytes(-len(compressed) % 4), "<u4")
    encoded = "".join(profile._DIGITS[int(word) // 85**i % 85] for word in words for i in range(5))
    np.testing.assert_array_equal(profile._look_table(encoded), table)
    # 355 度跨越红色首尾，插值后偏转 10 度。
    result = profile._apply_hsv(np.array([[1, 0, 5 / 60]]), table)
    np.testing.assert_allclose(result, [[1, 5 / 60, 0]], atol=2e-6)
    values = profile._tone(np.linspace(0, 1, 65536))
    assert values[0] == 0 and .97 < values[-1] <= 1 and (np.diff(values) > 0).all()


def test_two_illuminants_and_identity_lattice(monkeypatch):
    # 只构造所需的 TIFF 字段，暖光和日光使用不同的修正值。
    data = bytearray(10 + 7 * 12)
    struct.pack_into("<4sIH", data, 0, b"IIRC", 8, 7)
    for i, key in enumerate((50721, 50722, 50964, 50965, 50938, 50939, 50982)):
        if i < 4:
            value = np.eye(3, dtype="<i4") * (2 if key == 50965 else 1)
            block = np.stack([value, np.ones_like(value)], axis=-1).tobytes()
            fmt, count = 10, 9
        else:
            count = (16*36*8 if key == 50982 else 90*30)*3
            block = np.full(count, int(key == 50939), "<f4").tobytes()
            fmt = 11
        struct.pack_into("<HHII", data, 10+12*i, key, fmt, count, len(data))
        data.extend(block)
    with pytest.raises(ValueError, match="原照白平衡"):
        profile._matrices(data, np.array([0, 1, 1]))
    a = profile._matrices(data, np.array([1, 1, 1.7]))
    b = profile._matrices(data, np.array([1.17, 1, .9]))
    assert a[0][0, 0] < b[0][0, 0]
    assert a[1][0, 0, 0, 0] < b[1][0, 0, 0, 0]
    monkeypatch.setattr(profile, "_RIMM_D50", profile._SRGB_D50)
    cube = profile._cube(np.linalg.inv(profile._SRGB_D65), profile._SRGB_D50, ())
    lattice = np.array(cube["lut"]).reshape(33, 33, 33, 3)
    assert cube["size"] == 33
    for i in range(3):
        index = [0, 0, 0]
        index[2-i] = 32
        assert lattice[tuple(index)][i] > .95
        np.testing.assert_allclose(np.delete(lattice[tuple(index)], i), 0, atol=1e-6)


def test_profile_depends_on_files_but_does_not_invalidate_raw_stage(tmp_path, monkeypatch):
    from app_common import image_pixels

    raw = tmp_path / "鸟.ARW"
    dcp, xmp = tmp_path / "相机.dcp", tmp_path / "色彩.xmp"
    for path in (raw, dcp, xmp):
        path.touch()
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    decoded = []
    monkeypatch.setattr(profile, "profile_paths", lambda: (dcp, xmp))
    monkeypatch.setattr(profile, "build_profile", lambda *args: {"name": "本机测试"})
    monkeypatch.setattr(image_pixels, "decode_image", lambda p: decoded.append(p) or
                        SimpleNamespace(rgb=np.ones((10, 12, 3), "f")))
    monkeypatch.setattr(worker, "apply_brand_lut", lambda rgb, key, **kw: np.zeros_like(rgb) if key["name"] else rgb)
    layers = LookLayers(base_lut=profile.PROFILE_KEY)
    worker.render(raw, "none", "raw", first, layers=layers, stage_cache=tmp_path)
    record = json.loads((first / "result.json").read_text(encoding="utf-8"))
    assert record["base_lut_name"] == profile.PROFILE_LABEL
    assert not np.load(first / "pixels.npy").any()
    worker.verify_result_inputs(record)
    dcp.write_bytes(b"changed")
    with pytest.raises(ValueError, match="已变化"):
        worker.verify_result_inputs(record)
    worker.render(raw, "none", "raw", second, layers=replace(layers, base_strength=0),
                  reuse_base=first, stage_cache=tmp_path)
    assert decoded == [raw.resolve()]
    assert np.all(np.load(second / "pixels.npy") == 65535)
