from pathlib import Path
import json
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
    for recorded in ("Off", "", "未识别", "FL3", "ST"):
        tables["_main"]["0x7770"] = recorded
        choices = worker.catalogue(raw)
        assert choices["looks"] == {"Standard": "ST", "FL": "FL", "FL2": "FL2"}
        assert choices["shot"] == ("Standard" if recorded == "ST" else None)
        assert worker.default_camera_look(choices) == "Standard"
    del tables["Standard"]
    tables["_main"]["0x7770"] = "Off"
    assert worker.default_camera_look(worker.catalogue(raw)) == "FL"
    tables.clear()
    with pytest.raises(ValueError, match="没有可用"):
        worker.catalogue(raw)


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


def test_exported_sidecar_bakes_look_and_preserves_chinese(tmp_path, monkeypatch):
    import app_common.exif_io.export_xmp as shared
    source = tmp_path / "相机.ARW"
    payload = b'''<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about=""
xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" crs:LuminanceSmoothing="80"
xmlns:sp="https://superbirdtools.local/xmp/superpicky/1.0/" sp:photo_edit_state="active" sp:brand_lut="old" sp:brand_lut_strength="27"
sp:denoise_detail_preset="previous" sp:denoise_luma_strength="30" sp:denoise_detail_recipe="previous"
xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>TITLE</dc:title></rdf:Description></rdf:RDF></x:xmpmeta>'''
    monkeypatch.setattr(shared, "read_export_xmp", lambda _: payload.replace(b"TITLE", "镜头盖".encode()))
    data = worker.output_sidecar(source, dict(look="FL", mode="acr"), 200, 100)
    assert "镜头盖" in data.decode() and b"photo_edit_state" not in data and b"LuminanceSmoothing" not in data
    doc = ET.fromstring(data)
    assert b"brand_lut" not in data and b"denoise_" not in data
    assert doc.find(".//{*}sony_creative_look").text == "FL"
    assert doc.find(".//{*}Orientation").text == "1"
    assert doc.find(".//{*}ImageWidth").text == "200"
    source.touch()
    record = dict(look=worker.NO_LOOK, mode="denoise", denoise_detail_preset=worker.PRESET_ID,
                  denoise_strengths=[60, 98], brand_lut="bird_c")
    data = worker.output_sidecar(source, record, 200, 100)
    doc = ET.fromstring(data)
    assert "镜头盖" in data.decode() and b"photo_edit_state" not in data and b"LuminanceSmoothing" not in data
    assert doc.find(".//{*}sony_creative_look") is None
    assert doc.find(".//{*}denoise_source_path").text == str(source)
    assert doc.find(".//{*}denoise_detail_preset").text == worker.PRESET_ID
    assert doc.find(".//{*}sony_look_input").text == "denoise"
    assert doc.find(".//{*}brand_lut").text == "bird_c" and b'"old"' not in data
    assert doc.find(".//{*}brand_lut_strength").text == "100"
    assert json.loads(doc.find(".//{*}denoise_detail_recipe").text) == worker.detail_recipe().to_dict()
    assert doc.find(".//{*}denoise_sharpen_amount").text == "90"
    adaptive = dict(record, denoise_detail_preset=worker.ADAPTIVE_ID, denoise_sharpen_amount=0)
    doc = ET.fromstring(worker.output_sidecar(source, adaptive, 200, 100))
    assert doc.findtext(".//{*}denoise_sharpen_amount") == "0"
    assert json.loads(doc.findtext(".//{*}denoise_detail_recipe")) == {
        "preset": worker.ADAPTIVE_ID, "luma": 60, "chroma": 98, "sharpenAmount": 0,
    }
    legacy = dict(adaptive, denoise_detail_preset=worker.PREVIOUS_ADAPTIVE_ID)
    doc = ET.fromstring(worker.output_sidecar(source, legacy, 200, 100))
    assert json.loads(doc.findtext(".//{*}denoise_detail_recipe"))["preset"] == worker.PREVIOUS_ADAPTIVE_ID
    del record["denoise_detail_preset"]
    doc = ET.fromstring(worker.output_sidecar(source, record, 200, 100))
    assert doc.find(".//{*}denoise_chroma_strength").text == "98"
    assert doc.find(".//{*}brand_lut").text == "bird_c"
    assert doc.find(".//{*}sony_creative_look") is None
    record.update(look="FL", brand_lut_strength=35)
    doc = ET.fromstring(worker.output_sidecar(source, record, 200, 100))
    assert doc.find(".//{*}sony_creative_look").text == "FL"
    assert doc.find(".//{*}denoise_luma_strength").text == "60"
    assert doc.find(".//{*}denoise_chroma_strength").text == "98"
    assert doc.find(".//{*}denoise_detail_preset") is None
    assert doc.find(".//{*}brand_lut_strength").text == "35"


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


def test_sony_look_initializes_only_the_two_unwritten_black_codes(monkeypatch):
    class Look:
        def __init__(self, name, tables, **options):
            pass

    # 模拟原生分配器回收了含非零数据的内存，不依赖操作系统本次是否返回零页。
    original = {key: np.arange(9, 13, dtype=np.int16)
                for key in ("gamma_enc", "gamma_dec", "srgb_enc", "srgb_dec")}
    tables = {key: values.copy() for key, values in original.items()}
    renderer = SimpleNamespace(Look=Look)
    def decode(*args, **kwargs):
        renderer.Look("FL", {"_main": {"0x7848": "1 2 3"}})
        return np.zeros((2, 3, 3), np.uint16)
    monkeypatch.setitem(sys.modules, "sony_arw_decoder", SimpleNamespace(decode=decode))
    monkeypatch.setitem(sys.modules, "sony_render", renderer)
    monkeypatch.setitem(sys.modules, "sony_marble", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "develop_settings", SimpleNamespace(effective_settings=lambda p: {}))
    monkeypatch.setitem(sys.modules, "sony_effect", SimpleNamespace(tables=lambda: tables))
    worker.native_pixels("test.ARW", "FL", dict(shot="FL", looks={"FL": "FL"}, orientation=1))
    for key, expected in original.items():
        if key.startswith("gamma_"):
            expected[0] = 0
        np.testing.assert_array_equal(tables[key], expected)


def test_acr_container_requires_matching_instance_and_bounds(tmp_path):
    digest = bytes(range(16))
    raw = tmp_path / "原片.ARW"
    xmp = raw.with_suffix(".XMP")
    acr = raw.with_suffix(".ACR")
    with pytest.raises(ValueError, match="同名"):
        adobe.sidecars(raw)
    xmp.touch()
    # ACR v1 记录按 4 字节对齐，记录长度不含末尾的填充。
    body = b"II*\0test!"
    record = adobe.RECORD.pack(5, 2, digest, 64, 32, 3, 3, 16+len(body), 2, 1, 0)
    total = len(record)+len(body)
    hdr = adobe.HEADER.pack(b"ACR\0", 1, b"ARW\0", 1, 0, digest, total, adobe.HEADER.size)
    acr.write_bytes(hdr + record + body + b"\0"*((-total)%4))
    assert adobe.sidecars(raw) == (xmp, acr)
    cache = adobe.Cache(xmp, acr, digest, (64, 32), (0, 0, 64, 32), (), (.7, .75))
    assert adobe._tiff_bounds(cache) == (112, len(body))
    from dataclasses import replace
    with pytest.raises(ValueError, match="标识"):
        adobe._tiff_bounds(replace(cache, digest=bytes(16)))
    acr.write_bytes(acr.read_bytes()[:-4])
    with pytest.raises(ValueError):
        adobe._tiff_bounds(cache)


def test_acr_uses_linearized_cache_pixels_and_honors_blend_coefficients():
    rgb = np.zeros((32, 32, 3), np.uint16)
    rgb[:] = (10000, 18000, 26000)
    layout = [(0, 0, 0, 0, 65535, 1, .2126), (0, 1, 1, 0, 65535, 1, .3576),
              (1, 0, 1, 0, 65535, 1, .3576), (1, 1, 2, 0, 65535, 1, .0722)]
    cache = SimpleNamespace(polynomials=[(0, 0, 1, 0)]*3)
    tables = adobe._luts(cache)
    original = np.full((32, 32), 28000, np.uint16)
    for strength in (0, .5, 1):
        mosaic = original.copy()
        adobe._blend_band(mosaic, rgb, layout, tables, (strength, strength))
        for yy, xx, ch, *_ in layout:
            target = (1-strength)*28000 + strength*rgb[0, 0, ch].item()**2 / 65535
            assert abs(mosaic[yy, xx].item()-target) < 1
    # 纯亮度修正须在单位白平衡的各平面一致。
    mosaic = original.copy()
    adobe._blend_band(mosaic, rgb, layout, tables, (1, 0))
    assert len(np.unique(mosaic)) == 1


def test_acr_rejects_other_filters_before_rendering(tmp_path):
    raw = tmp_path/"photo.ARW"
    raw.with_suffix(".acr").touch()
    raw.with_suffix(".xmp").write_text('<xmp xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" crs:ColorNoiseReduction="25"/>')
    with pytest.raises(ValueError, match="Adobe AI"):
        adobe.read_cache(raw)


def test_acr_reads_xmp_curves_blend_crop_and_capture(tmp_path):
    import piexif
    from PIL import Image
    c, rdf = adobe.CRS, adobe.RDF
    raw = tmp_path/"灰卡.ARW"
    tags = piexif.dump({"0th": {272: b"ILCE-test"}, "Exif": {36867: b"2026:12:05 10:58:10", 37521:b"263"}})
    Image.new("L", (64, 32)).save(raw, format="TIFF", exif=tags)
    xmp, acr = raw.with_suffix(".xmp"), raw.with_suffix(".acr")
    root = ET.Element(rdf+"RDF")
    photo = ET.SubElement(root, rdf+"Description", {adobe.EXIF+"DateTimeOriginal":"2026-12-05T10:58:10.263+08:00",
                                                   adobe.TIFF+"Model":"ILCE-test"})
    def items(node, name, n):
        seq = ET.SubElement(ET.SubElement(node, c+name), rdf+"Seq")
        return [ET.SubElement(seq, rdf+"li") for _ in range(n)]
    def values(node, name, vals):
        for li, val in zip(items(node, name, len(vals)), vals):
            li.text = val
    def props(node, **kwargs):
        node.attrib.update({c+k:str(v) for k,v in kwargs.items()})
    f = ET.SubElement(items(ET.SubElement(photo,c+"FilterList"),"Filters",1)[0], rdf+"Description")
    props(f, Name="Enhance",Title="$$$/CRaw/Filter/Title/Denoise=Denoise")
    im = ET.SubElement(items(f,"Images",1)[0],rdf+"Description")
    props(im, BlendType=1,BlendWhiteBalanceMode=2,MatrixTypeA=1,MatrixTypeB=1,MatrixTypeC=4,Opacity="1,1")
    for prefix, coords in [("ReferenceImageArea",(0,0,64,32)),("ReferenceDefaultCropArea",(2,2,62,30))]:
        props(im,**dict(zip([prefix+k for k in ("Left","Top","Right","Bottom")], coords)))
    values(im,"BlendParams",["7/10","3/4","1/1","1/1"])
    v = items(im,"ColorVariations",1)[0]
    for li in items(v,"Linearization",3):
        values(li,"MapPolynomial",["0","1","0","0"])
    for li in items(v,"BlackLevels",3):
        props(li,Black="0,1")
    digest = bytes(range(16))
    props(items(v,"ImageGroup",1)[0],OriginalInstanceDigest=digest.hex(),SizeX=64,SizeY=32,
          Stage3X=60,Stage3Y=28,PixelType=3,Planes=3)
    ET.ElementTree(root).write(xmp,encoding="utf-8")
    body=b"II*\0test"
    record=adobe.RECORD.pack(5,2,digest,64,32,3,3,16+len(body),2,1,0)
    acr.write_bytes(adobe.HEADER.pack(b"ACR\0",1,b"ARW\0",1,0,digest,len(record)+len(body),52)+record+body)
    cache = adobe.read_cache(raw)
    assert cache.blend == (.7,.75) and cache.crop == (2,2,62,30) and cache.digest == digest
    from app_common.photo_edit.storage import RecipeStore
    manifest = dict(mode="acr", source=str(raw), inputs=worker.fingerprint([raw, xmp, acr]),
                    acr_signature=cache.signature())
    store = RecipeStore()
    state = store.load(raw)
    state.current.recipe.camera["exposure"] = .25
    store.save(state)
    assert store.load(raw).current.recipe.camera["exposure"] == .25
    worker.verify_result_inputs(manifest, recheck_acr=True)
    # 改变真实的 Adobe 混合比例、缓存或原图，均不能继续采用旧显影结果。
    saved = xmp.read_bytes()
    assert b"7/10" in saved
    xmp.write_bytes(saved.replace(b"7/10", b"6/10"))
    with pytest.raises(ValueError, match="输入文件已变化"):
        worker.verify_result_inputs(manifest, recheck_acr=True)
    xmp.write_bytes(saved)
    acr.write_bytes(acr.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="输入文件已变化"):
        worker.verify_result_inputs(manifest, recheck_acr=True)
    acr.write_bytes(acr.read_bytes()[:-7])
    photo.set(adobe.EXIF+"DateTimeOriginal","2026-12-05T10:58:10.264+08:00")
    ET.ElementTree(root).write(xmp,encoding="utf-8")
    with pytest.raises(ValueError, match="另一张原片"):
        adobe.read_cache(raw)


def test_shadow_check_catches_local_color_corruption_below_global_tolerance():
    reference = np.full((90, 120, 3), 120, np.uint16)
    actual = reference.copy()
    actual[24:31, 44:51, 2] = 14500
    assert np.abs(actual.astype(float)-reference).mean()/16383 < .05
    assert worker._shadow_mismatch(reference, actual)
    reference[24:31, 44:51, 2] = 14500
    assert not worker._shadow_mismatch(reference, actual)


def test_no_look_reuses_full_prediction_across_channel_strengths(tmp_path, monkeypatch):
    from app_common import image_pixels
    from image_denoise import engine, models
    from image_denoise.blend import blend_prediction

    raw = tmp_path / "原片.ARW"
    model = tmp_path / "weights"
    raw.touch()
    model.touch()
    cache = tmp_path / "stages"
    cache.mkdir()
    rng = np.random.default_rng(31)
    src, pred = rng.random((2, 16, 12, 3), dtype=np.float32)
    calls = []
    class Model:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def denoise(self, image):
            calls.append("model")
            np.testing.assert_array_equal(image, src)
            return pred.copy(), "cpu", 512

    monkeypatch.setattr(worker, "catalogue", lambda _: pytest.fail("仅降噪不应调用 Sony 外观"))
    monkeypatch.setattr(models, "resolve_model_path", lambda: model)
    monkeypatch.setattr(engine, "DenoiseEngine", Model)
    def decode(_path):
        calls.append("raw")
        return SimpleNamespace(rgb=src.copy())
    monkeypatch.setattr(image_pixels, "decode_image", decode)
    for luma, chroma in [(0, 0), (60, 60), (60, 98), (60, 60), (0, 98)]:
        worker.render(raw, worker.NO_LOOK, "denoise", tmp_path, stage_cache=cache, write_proxy=False,
                      luma_strength=luma, chroma_strength=chroma)
        actual = np.load(tmp_path / "pixels.npy")
        expected = blend_prediction(src, pred.copy(), luma, chroma)
        np.testing.assert_array_equal(actual, np.rint(expected * 65535))
    # 细节预设和随后的关选必须共享预测；细节只作用在私有的 60/98 母片上。
    monkeypatch.setattr(worker, "apply_detail_preset", lambda pixels, **kw: np.bitwise_not(pixels))
    pure = np.rint(blend_prediction(src, pred.copy(), 60, 98) * 65535).astype(np.uint16)
    worker.render(raw, worker.NO_LOOK, "denoise", tmp_path, stage_cache=cache, detail_preset=True, write_proxy=False)
    np.testing.assert_array_equal(np.load(tmp_path / "pixels.npy"), np.bitwise_not(pure))
    assert json.loads((tmp_path / "result.json").read_text())["denoise_detail_preset"] == worker.PRESET_ID
    # 切换品牌时可以复用增强结果，但勾选状态与强度也必须匹配。
    styled = tmp_path / "叠加品牌"
    styled.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(worker, "apply_detail_preset", lambda *a, **k: pytest.fail("不能重复增强"))
        patch.setattr(worker, "apply_brand_lut", lambda pixels, *a, **k: np.bitwise_not(pixels))
        worker.render(raw, worker.NO_LOOK, "denoise", styled, detail_preset=True, write_proxy=False,
                      brand_lut="bird_n", keep_brand_base=True, reuse_base=tmp_path)
    np.testing.assert_array_equal(np.load(styled / "brand-base.npy"), np.bitwise_not(pure))
    assert json.loads((styled / "result.json").read_text(encoding="utf-8"))["denoise_strengths"] == [60, 98]
    worker.render(raw, worker.NO_LOOK, "denoise", tmp_path, stage_cache=cache, luma_strength=60,
                  chroma_strength=98, write_proxy=False, reuse_base=styled)
    np.testing.assert_array_equal(np.load(tmp_path / "pixels.npy"), pure)
    assert "denoise_detail_preset" not in json.loads((tmp_path / "result.json").read_text())
    worker.render(raw, worker.NO_LOOK, "denoise", styled, stage_cache=cache, luma_strength=45,
                  chroma_strength=98, write_proxy=False, reuse_base=tmp_path)
    np.testing.assert_array_equal(np.load(styled / "pixels.npy"),
                                  np.rint(blend_prediction(src, pred.copy(), 45, 98) * 65535))
    # 锐化为 0 仍然走自适应暗部降噪。切换锐化要换母片，不需要重新显影或推理。
    previous = styled
    for index, amount in enumerate((40, 0, 40)):
        folder = tmp_path / f"自适应-{index}"
        folder.mkdir()
        worker.render(raw, worker.NO_LOOK, "denoise", folder, stage_cache=cache, write_proxy=False,
                      detail_preset=True, sharpen=amount, reuse_base=previous)
        np.testing.assert_array_equal(np.load(folder / "pixels.npy"), worker.adaptive_pixels(src, pred, amount))
        record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        assert record["denoise_detail_preset"] == worker.ADAPTIVE_ID
        assert record["denoise_sharpen_amount"] == amount
        previous = folder
    assert calls == ["raw", "model"]


@pytest.mark.parametrize("preset,amount", [(False, 0), (True, -1), (True, 101), (True, 2.5)])
def test_invalid_sharpen_does_not_publish_old_master(tmp_path, preset, amount):
    (tmp_path / "result.json").write_text("{}")
    with pytest.raises(ValueError, match="锐化"):
        worker.render(tmp_path / "raw.ARW", worker.NO_LOOK, "denoise", tmp_path,
                      detail_preset=preset, sharpen=amount)
    assert not (tmp_path / "result.json").exists()


def test_invalid_preset_settings_cannot_publish_stale_master(tmp_path):
    for look, mode, strength in [("FL", "denoise", 60), (worker.NO_LOOK, "raw", 60), (worker.NO_LOOK, "denoise", 40)]:
        (tmp_path / "result.json").write_text("{}")
        with pytest.raises(ValueError, match="细节增强预设"):
            worker.render(tmp_path / "raw.ARW", look, mode, tmp_path, luma_strength=strength, detail_preset=True)
        assert not (tmp_path / "result.json").exists()


def test_denoised_stage_reuses_only_matching_inputs_without_mutating_saved_pixels(tmp_path):
    calls = []
    def compute():
        calls.append(1)
        return np.full((9, 13), len(calls), np.uint16)
    first = worker._cached_stage(tmp_path, "adobe", {"xmp": [1, 2]}, compute)
    cached = worker._cached_stage(tmp_path, "adobe", {"xmp": [1, 2]}, compute)
    assert np.array_equal(first, cached)
    cached[:] = 99
    del cached
    assert worker._cached_stage(tmp_path, "adobe", {"xmp": [1, 2]}, compute).max() == 1
    assert worker._cached_stage(tmp_path, "adobe", {"xmp": [1, 3]}, compute).max() == 2
    assert len(calls) == 2 and len(list(tmp_path.glob("adobe-*.npy"))) == 1


def test_unavailable_metal_retries_with_cpu_and_restores_decoder(monkeypatch):
    calls = []
    def decode(path, **opts):
        calls.append(opts)
        if opts.get("metal_itp"):
            raise RuntimeError("Metal device unavailable")
        return np.ones((13, 17, 3), np.uint16)
    settings = SimpleNamespace(effective_settings=lambda p: {})
    renderer = SimpleNamespace(Look=object)
    monkeypatch.setattr(worker, "_metal_supported", lambda: True)
    for name, module in (("sony_arw_decoder", SimpleNamespace(decode=decode)), ("sony_render", renderer),
                         ("develop_settings", settings), ("sony_marble", SimpleNamespace())):
        monkeypatch.setitem(sys.modules, name, module)
    stats = {}
    image = worker.native_pixels("test.ARW", "FL", dict(shot="FL", looks={"FL": "FL"}, orientation=1),
                                 diagnostics=stats)
    assert len(calls) == 2 and calls[1]["metal"] is False and renderer.Look is object
    assert stats["backend"] == "cpu" and image.min() == image.max() == 4
