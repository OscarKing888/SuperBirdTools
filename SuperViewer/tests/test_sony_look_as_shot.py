"""机内 HIF、内嵌 JPEG 的选择、精度及与 LUT 预览／导出的联动。"""
from io import BytesIO
import json
import os
import xml.etree.ElementTree as ET

import imagecodecs
import numpy as np
import piexif
import pillow_heif
from PIL import Image
import pytest
import tifffile

from app_common.image_pixels import srgb_profile
from app_common.photo_edit.brand_luts import apply_brand_lut
from SuperViewer.superviewer import sony_look_worker as worker
from SuperViewer.superviewer.sony_look_as_shot import AS_SHOT, as_shot_pixels
from SuperViewer.superviewer.sony_look_task import read_look_preview, result_is_current


def write_arw(path, *, size=(36, 20), jpeg_size=(36, 20), ifd_size=None, color_space=1, icc=None):
    # 独立记录相机画幅、IFD 尺寸和 JPEG 帧头，以覆盖元数据不一致的文件。
    width, height = jpeg_size
    rgb = np.random.default_rng(73).integers(0, 256, (height, width, 3), dtype=np.uint8)
    data = BytesIO()
    Image.fromarray(rgb).save(data, format="JPEG", quality=95)
    stored = ifd_size or jpeg_size
    page = {256: stored[0], 257: stored[1], 259: 6, 274: 8}
    if icc:
        page[34675] = icc
    exif = {"0th": {271: b"SONY", 272: b"ILCE-7CM2", 274: 8},
            "Exif": {40961: color_space, 40962: size[0], 40963: size[1],
                     36867: b"2026:12:06 14:02:49", 37521: b"857"},
            "1st": page, "thumbnail": data.getvalue()}
    path.write_bytes(piexif.dump(exif)[6:])
    with Image.open(BytesIO(data.getvalue())) as jpeg:
        return np.rot90(np.asarray(jpeg)).astype(np.uint16) * 257


@pytest.mark.parametrize("declared", [(36, 20), (72, 40)])
def test_small_jpeg_never_becomes_full_resolution(tmp_path, declared):
    raw = tmp_path / "仅小预览.ARW"
    write_arw(raw, size=(72, 40), ifd_size=declared)
    with pytest.raises(ValueError, match="画幅"):
        as_shot_pixels(raw)


def test_embedded_jpeg_needs_known_color_and_honors_icc(tmp_path):
    raw = tmp_path / "色彩空间.ARW"
    write_arw(raw, color_space=65535)
    with pytest.raises(ValueError, match="sRGB"):
        as_shot_pixels(raw)
    write_arw(raw, icc=b"broken profile")
    with pytest.raises(ValueError, match="ICC"):
        as_shot_pixels(raw)
    expected = write_arw(raw, color_space=65535, icc=srgb_profile())
    assert np.abs(as_shot_pixels(raw).astype(np.int32) - expected).max() <= 2


def test_no_hif_uses_arw_without_creative_tables(tmp_path, monkeypatch):
    raw = tmp_path / "人像.ARW"
    expected = write_arw(raw)
    def no_tables(_):
        raise ValueError("无创意外观表")
    monkeypatch.setattr(worker, "catalogue", no_tables)
    info = worker.catalogue_choices(raw)
    assert info["as_shot"] and not info["looks"] and "adobe" not in info
    monkeypatch.setattr(worker, "native_pixels", lambda *a, **k: pytest.fail("不应重新显影"))
    monkeypatch.setattr(worker, "_standard_raw_pixels", lambda *a, **k: pytest.fail("不应重新显影"))
    worker.render(raw, AS_SHOT, "raw", tmp_path, write_proxy=False, brand_lut="fuji-astia-100f", keep_brand_base=True)
    record = json.loads((tmp_path / "result.json").read_text())
    assert record["inputs"] == worker.fingerprint([raw])
    np.testing.assert_array_equal(np.load(tmp_path / "brand-base.npy"), expected)
    full = apply_brand_lut(expected, "fuji-astia-100f")
    assert not np.array_equal(expected, full)
    for percent in (0, 35, 100):
        dest = tmp_path / f"人像-{percent}.tif"
        worker.export(tmp_path, dest, brand_strength=percent)
        mixed = (expected.astype(np.uint32)*(100-percent) + full.astype(np.uint32)*percent + 50) // 100
        np.testing.assert_array_equal(tifffile.imread(dest), mixed)
        preview, detail = read_look_preview(tmp_path, lambda: False, brand_strength=percent)
        assert (preview.width(), preview.height()) == (20, 36) and "机内 JPEG" in detail
        assert preview.pixelColor(3, 7).getRgb()[:3] == tuple(mixed[7, 3] >> 8)
        doc = ET.parse(dest.with_suffix(".xmp"))
        assert doc.find(".//{*}sony_look_base").text == "as-shot-embedded-jpeg"
        assert doc.find(".//{*}sony_creative_look") is None
        assert doc.find(".//{*}brand_lut_strength").text == str(percent)


@pytest.mark.parametrize("mode", ["denoise", "acr", "external"])
def test_as_shot_never_drops_selected_input_processing(tmp_path, mode):
    with pytest.raises(ValueError, match="RAW 原片"):
        worker.render(tmp_path / "原片.ARW", AS_SHOT, mode, tmp_path)


def write_hif(path, *, size=(32, 64), subsec="8570", transfer=13, capture=True):
    width, height = size
    rgb = np.random.default_rng(62).integers(0, 1024, (height, width, 3), dtype=np.uint16)
    exif = Image.Exif()
    exif[271], exif[272] = "SONY", "ILCE-7CM2"
    exif_fields = {36867: "2026:12:06 14:02:49", 37521: subsec} if capture else {}
    exif[34665] = {40961: 1, **exif_fields}
    heif = pillow_heif.from_bytes("RGB;10", size, rgb.tobytes())
    heif.save(path, quality=-1, bit_depth=10, chroma="444", exif=exif, save_nclx_profile=True,
              color_primaries=1, transfer_characteristics=transfer, matrix_coefficients=1)


def test_native_hif_zero_and_blended_png_use_all_ten_bits(tmp_path, monkeypatch):
    raw = tmp_path / "人像.ARW"
    write_arw(raw, size=(128, 64), jpeg_size=(20, 16))
    hif = raw.with_suffix(".hIf")
    write_hif(hif)
    def no_tables(_):
        raise ValueError("无创意外观表")
    monkeypatch.setattr(worker, "catalogue", no_tables)
    info = worker.catalogue_choices(raw)
    assert info["as_shot"] and "10 位" in info["as_shot_source"]
    worker.render(raw, AS_SHOT, "raw", tmp_path, write_proxy=False, brand_lut="fuji-astia-100f", keep_brand_base=True)
    record = json.loads((tmp_path / "result.json").read_text())
    assert len(record["inputs"]) == 2 and os.path.samefile(record["as_shot_hif"], hif)
    # 独立解码参考采用左对齐缓冲，取回原来的 10 位码值并检查 PNG 两个方向的量化。
    reference = pillow_heif.open_heif(hif, convert_hdr_to_8bit=False, hdr_to_16bit=True)
    native = np.asarray(reference)[:, :reference.size[0]] >> 6
    assert len(np.unique(native)) > 900
    base = np.rint(native.astype(float) * 65535 / 1023).astype(np.uint16)
    full = apply_brand_lut(base, "fuji-astia-100f")
    for strength in (0, 35):
        dest = tmp_path / f"机内-{strength}.png"
        worker.export(tmp_path, dest, brand_strength=strength)
        png = imagecodecs.png_decode(dest.read_bytes())
        expected = (base.astype(np.uint32)*(100-strength) + full.astype(np.uint32)*strength + 50) // 100
        if strength == 0:
            np.testing.assert_array_equal(np.rint(png.astype(float) * 1023 / 65535), native)
        assert png.dtype == np.uint16
        np.testing.assert_array_equal(png, expected)
        preview, detail = read_look_preview(tmp_path, lambda: False, brand_strength=strength)
        assert "同名机内 HIF" in detail and preview.pixelColor(3, 7).getRgb()[:3] == tuple(png[7, 3] >> 8)
        doc = ET.parse(dest.with_suffix(".xmp"))
        assert doc.find(".//{*}sony_look_base").text == "as-shot-hif"
        assert doc.find(".//{*}sony_look_base_file").text.casefold() == hif.name.casefold()
        assert doc.find(".//{*}brand_lut_strength").text == str(strength)


def test_adding_replacing_or_removing_hif_expires_as_shot_results(tmp_path, monkeypatch):
    raw = tmp_path / "底图.ARW"
    jpeg = write_arw(raw, size=(64, 32), jpeg_size=(64, 32))
    hif = raw.with_suffix(".HIF")
    def render():
        worker.render(raw, AS_SHOT, "raw", tmp_path, write_proxy=False)
        assert result_is_current(tmp_path)
    render()
    # 文件在暂存图像和 XMP 均已生成后出现，发布前必须重新核对底图。
    with monkeypatch.context() as patch:
        patch.setattr("app_common.image_export.copy_output_metadata", lambda *a, **kw: write_hif(hif))
        with pytest.raises(ValueError, match="同名 HIF"):
            worker.export(tmp_path, tmp_path / "过期.png")
    assert not (tmp_path / "过期.png").exists() and not (tmp_path / "过期.xmp").exists()
    assert not result_is_current(tmp_path)
    render()
    replacement = tmp_path / "替换.HIF"
    write_hif(replacement)
    replacement.replace(hif)
    assert not result_is_current(tmp_path)
    render()
    hif.unlink()
    assert not result_is_current(tmp_path)
    render()
    np.testing.assert_array_equal(np.load(tmp_path / "pixels.npy"), jpeg)


def test_unreadable_companion_is_identified_in_the_panel_hint(tmp_path, monkeypatch):
    raw = tmp_path / "人像.ARW"
    write_arw(raw)
    raw.with_suffix(".HIF").write_bytes(b"damaged HIF")
    monkeypatch.setattr(worker, "catalogue", lambda _: {"looks": {"Standard": "ST"}, "shot": None, "hint": ""})
    info = worker.catalogue_choices(raw)
    assert not info["as_shot"] and "人像.HIF" in info["hint"] and "按拍摄时" in info["as_shot_unavailable"]


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"size": (64, 32), "capture": False}, "画幅"), ({"subsec": "858"}, "拍摄时间"), ({"transfer": 18}, "HDR"),
])
def test_mismatched_or_hdr_hif_is_not_used_as_an_srgb_pair(tmp_path, overrides, reason):
    raw = tmp_path / "照片.ARW"
    write_arw(raw, size=(64, 32), jpeg_size=(64, 32))
    write_hif(raw.with_suffix(".HIF"), **overrides)
    with pytest.raises(ValueError, match=reason):
        as_shot_pixels(raw)
