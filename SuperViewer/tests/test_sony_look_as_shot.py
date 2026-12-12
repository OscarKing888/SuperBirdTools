"""相机 JPEG 的画幅、色彩、方向及与 LUT 预览／导出的联动。"""
from io import BytesIO
import json
import xml.etree.ElementTree as ET

import numpy as np
import piexif
from PIL import Image
import pytest
import tifffile

from app_common.image_pixels import srgb_profile
from app_common.photo_edit.brand_luts import apply_brand_lut
from SuperViewer.superviewer import sony_look_worker as worker
from SuperViewer.superviewer.sony_look_as_shot import AS_SHOT, as_shot_pixels
from SuperViewer.superviewer.sony_look_task import read_look_preview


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
            "Exif": {40961: color_space, 40962: size[0], 40963: size[1]},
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


def test_as_shot_uses_only_arw_with_or_without_creative_tables(tmp_path, monkeypatch):
    raw = tmp_path / "人像.ARW"
    expected = write_arw(raw)
    raw.with_suffix(".HIF").write_bytes(b"independent reference")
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
    raw.with_suffix(".HIF").unlink()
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
