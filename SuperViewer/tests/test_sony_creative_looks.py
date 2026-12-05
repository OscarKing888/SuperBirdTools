from pathlib import Path
import sys
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import cv2
import numpy as np
import pytest
import tifffile

from SuperViewer.superviewer import sony_look_adobe as adobe
from SuperViewer.superviewer import sony_look_worker as worker
from SuperViewer.superviewer.sony_look_transfer import transfer


def test_camera_catalogue_uses_only_embedded_tables(tmp_path, monkeypatch):
    raw = tmp_path / "镜头盖.ARW"
    tifffile.imwrite(raw, np.zeros((8, 9), np.uint16), extratags=[
        (272, "s", 0, "ILCE-7CM2", False), (274, "H", 1, 8, False)])
    tables = dict(Standard={}, ST={}, FL={}, _main={"0x7770": "FL"})
    monkeypatch.setitem(sys.modules, "sony_arw_decoder", SimpleNamespace(load_looks=lambda _: tables))
    info = worker.catalogue(raw)
    assert info == dict(model="ILCE-7CM2", orientation=8, looks={"Standard": "ST", "FL": "FL"}, shot="FL")
    tables["FL2"] = {}
    assert worker.catalogue(raw)["looks"]["FL2"] == "FL2"


def test_preview_snapshot_detects_external_change(tmp_path):
    raw = tmp_path / "原片.ARW"
    rgb = tmp_path / "降噪.PNG"
    raw.write_bytes(b"raw")
    rgb.write_bytes(b"version one")
    snapshot = worker.fingerprint([raw, rgb])
    worker.verify_inputs(snapshot)
    rgb.write_bytes(b"new")
    with pytest.raises(ValueError, match="重新预览"):
        worker.verify_inputs(snapshot)


def scenery():
    rng = np.random.default_rng(9411)
    return cv2.resize(rng.uniform(.12, .78, (14, 16, 3)).astype(np.float32),
                      (768, 704), interpolation=cv2.INTER_CUBIC).clip(.02, .95)


def test_transfer_keeps_external_detail_and_checks_registration():
    source = scenery()
    checker = np.indices(source.shape[:2]).sum(0) % 2
    target = np.rint(np.clip(source * .84 + .055 + (checker[..., None]-.5)*.05, 0, 1)*65535).astype(np.uint16)
    mapped, message = transfer(source, target)
    assert mapped.shape == target.shape and mapped.dtype == np.uint16
    assert "留出区域" in message
    assert np.abs(mapped.astype(float)/65535 - source*.84-.055).mean() < .003
    assert np.abs(mapped.astype(float)-target).mean() > .015*65535
    with pytest.raises(ValueError, match="对齐"):
        transfer(source[:, ::-1], target)
    with pytest.raises(ValueError, match="尺寸"):
        transfer(source[2:], target)


def test_transfer_rejects_spatial_color_change_over_limit():
    source = scenery()
    yy, xx = np.indices(source.shape[:2])
    offset = np.where((xx//128+yy//128)%2==0, .19, -.19)
    target = np.clip(source+offset[..., None], 0, 1)
    with pytest.raises(ValueError, match="5%|对齐"):
        transfer(source, np.rint(target*65535).astype(np.uint16))


def test_adobe_requires_active_noise_and_preserves_other_settings(tmp_path):
    raw = tmp_path / "配对.ARW"
    raw.touch()
    with pytest.raises(ValueError, match="XMP"):
        adobe.sidecars(raw)
    xmp = raw.with_suffix(".XMP")
    xmp.write_text('<rdf xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
                   'crs:LuminanceSmoothing="42" crs:EnhanceDenoiseLumaAmount="55" crs:Exposure2012=".3"/>')
    with pytest.raises(ValueError, match=".acr"):
        adobe.sidecars(raw)
    acr = raw.with_suffix(".ACR")
    acr.write_bytes(b"test")
    assert adobe.sidecars(raw) == [xmp, acr]
    ref = tmp_path / "control.xmp"
    adobe._reference_settings(xmp, ref, ai=True)
    values = ET.parse(ref).getroot().attrib
    assert values[adobe.CRS+"LuminanceSmoothing"] == "42"
    assert values[adobe.CRS+"EnhanceDenoiseLumaAmount"] == "0"
    assert values[adobe.CRS+"Exposure2012"] == ".3"
    assert adobe._amounts(xmp)["EnhanceDenoiseLumaAmount"] == 55


def test_adobe_rejects_ignored_sidecar_and_requires_real_denoise(tmp_path):
    rgb = np.rint(scenery()*65535).astype("uint16")
    noise = np.random.default_rng(53).integers(-600,600,size=rgb.shape)
    noisy = (rgb.astype(np.int32)+noise).clip(0,65535).astype(np.uint16)
    first, second = tmp_path/"原图.tif", tmp_path/"降噪.tif"
    tifffile.imwrite(first, noisy, photometric="rgb")
    tifffile.imwrite(second, rgb, photometric="rgb")
    adobe._verify_adobe_denoise(second, first)
    with pytest.raises(ValueError, match="未能验证"):
        adobe._verify_adobe_denoise(first, first)


def test_exported_sidecar_bakes_look_and_preserves_chinese(tmp_path, monkeypatch):
    import app_common.exif_io.export_xmp as shared
    source = tmp_path / "相机.ARW"
    payload = b'''<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about=""
xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" crs:LuminanceSmoothing="80"
xmlns:sp="https://superbirdtools.local/xmp/superpicky/1.0/" sp:photo_edit_state="active"
xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>TITLE</dc:title></rdf:Description></rdf:RDF></x:xmpmeta>'''
    monkeypatch.setattr(shared, "read_export_xmp", lambda _: payload.replace(b"TITLE", "镜头盖".encode()))
    data = worker.output_sidecar(source, dict(look="FL", mode="acr"), 200, 100)
    assert "镜头盖" in data.decode() and b"photo_edit_state" not in data and b"LuminanceSmoothing" not in data
    doc = ET.fromstring(data)
    assert doc.find(".//{*}sony_creative_look").text == "FL"
    assert doc.find(".//{*}Orientation").text == "1"
    assert doc.find(".//{*}ImageWidth").text == "200"


def test_dialog_invalidates_preview_on_source_change(tmp_path):
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QPixmap
    from SuperViewer.superviewer.sony_look_dialog import SonyLookDialog
    app = QApplication.instance() or QApplication([])
    dialog = SonyLookDialog(tmp_path/"外部.png")
    dialog.show()
    app.processEvents()
    assert dialog.external_pick.isVisible() and not dialog.save_button.isEnabled()
    dialog.raw = tmp_path/"原片.ARW"
    dialog.look.addItem("FL", "FL")
    dialog._preview = QPixmap(32, 32)
    dialog._result = True
    dialog._controls()
    assert dialog.save_button.isEnabled()
    dialog.mode.setCurrentIndex(dialog.mode.findData("raw"))
    assert not dialog.external_pick.isVisible() and not dialog.save_button.isEnabled()
    assert dialog.preview_button.isEnabled()
    dialog.reject()
    assert not dialog.folder.exists()


def test_capture_identity_uses_timestamp_even_with_identical_composition(monkeypatch):
    import app_common.exif_io as exif
    from app_common.exif_io import exiftool_runner
    from SuperViewer.superviewer.sony_look_transfer import _check_capture
    monkeypatch.setattr(exif, "get_exiftool_executable_path", lambda: "exiftool")
    monkeypatch.setattr(exiftool_runner, "run_exiftool_utf8_args", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=b'[{"DateTimeOriginal":"2026:01:01 15:20:01"},'
                             b'{"DateTimeOriginal":"2026:01:01 15:20:02"}]'))
    with pytest.raises(ValueError, match="另一张照片"):
        _check_capture(Path("RAW.ARW"), Path("processed.png"))


def test_failed_render_invalidates_earlier_result(tmp_path):
    (tmp_path/"result.json").write_text("{}")
    with pytest.raises(ValueError, match="成片"):
        worker.render(tmp_path/"photo.arw", "FL", "external", tmp_path)
    assert not (tmp_path/"result.json").exists()


def test_native_switch_disables_both_optional_nr_stages_and_uses_target_defaults(monkeypatch):
    old_settings = lambda path: {1: 1, 2: 0, 3: 80}
    settings = SimpleNamespace(effective_settings=old_settings, NR_ON=1, FADE=2, CLARITY=3)
    renderer = SimpleNamespace(Look=object, CAMERA_FADE={"FL2": 1}, LOOK_IDS={"FL2": 22})
    def decode(path, **opts):
        assert opts["nr"] is False
        assert settings.effective_settings(path) == {1: 0, 2: 10, 3: 30}
        return np.zeros((3, 5, 3), np.uint16)
    monkeypatch.setitem(sys.modules, "sony_arw_decoder", SimpleNamespace(decode=decode))
    monkeypatch.setitem(sys.modules, "sony_render", renderer)
    monkeypatch.setitem(sys.modules, "develop_settings", settings)
    monkeypatch.setitem(sys.modules, "sony_marble", SimpleNamespace(clarity_default=lambda look_id: 30))
    image = worker.native_pixels("test.arw", "FL2", dict(shot="VV2", looks={"FL2": "FL2"}, orientation=8))
    assert image.shape == (5, 3, 3)
    assert settings.effective_settings is old_settings and renderer.Look is object
