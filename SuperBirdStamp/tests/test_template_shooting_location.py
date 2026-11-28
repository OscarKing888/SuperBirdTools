"""拍摄地点须与 Viewer 的中文文本一致，不把清晰度或 GPS 当作地点。"""
import os
from pathlib import Path

import pytest
from PIL import Image

from app_common.exif_io.photo_meta import PhotoMetaDataXMP
from app_common.shooting_location import LOCATION_TAG, write_shooting_location
from birdstamp.gui import editor_template, template_context as context
from birdstamp.meta.normalize import normalize_metadata
from birdstamp.overlays.model import new_item
from birdstamp.overlays.render import build_scene


ANALYSIS_METADATA = {
    "XMP-photoshop:City": "650.00",
    "XMP-photoshop:State": "87.50",
    "XMP-photoshop:Country": "1",
    "GPSLatitude": 31.22,
    "GPSLongitude": 121.48,
}


@pytest.mark.parametrize("value", ["上海·崇明东滩（保护区） & 湿地", "123号观鸟点", "123", "", None])
def test_snapshot_providers_separate_location_analysis_and_gps(value):
    raw = dict(ANALYSIS_METADATA)
    if value is not None:
        raw[LOCATION_TAG] = value
    info = context.PhotoInfo(Path("白鹭.jpg"), raw_metadata=raw, metadata_is_snapshot=True)
    for source in ("auto", "exif", "from_file"):
        provider = context.build_template_context_provider(source, "location")
        assert provider.get_text_content(info) == (value or ("N/A" if source == "auto" else ""))
    assert context.build_template_context(info)["location"] == (value or "")
    normalized = normalize_metadata(
        info.path, raw, bird_arg=None, bird_priority=["meta"], bird_regex="",
    )
    assert normalized.location == (value or None)
    assert normalized.gps_text == "31.22000, 121.48000"
    assert context.build_template_context_provider("auto", "sharpness").get_text_content(info) == "650.00"


def test_real_xmp_location_edit_clear_and_overlay_render(tmp_path, monkeypatch):
    source = tmp_path / "白鹭.jpg"
    Image.new("RGB", (32, 24), "white").save(source)
    original = source.read_bytes()
    source.with_suffix(".xmp").write_text('''<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/">
<photoshop:City>650.00</photoshop:City><photoshop:State>87.50</photoshop:State>
</rdf:Description></rdf:RDF></x:xmpmeta>''', encoding="utf-8")
    # 同一个导出 PhotoInfo 带旧缓存，侧车修改和清空都必须立即胜出。
    raw = dict(ANALYSIS_METADATA, shooting_location="旧地点", location="650.00")
    info = context.PhotoInfo.from_path(source, raw_metadata=raw)
    item = new_item("text")
    item.update(layout_mode="manual", text_mode="metadata", text_source={"type": "auto", "key": "location"})
    drawn = []
    original_draw = editor_template.styled_text_layer

    def capture_text(text, *args, **kwargs):
        drawn.append(text)
        return original_draw(text, *args, **kwargs)

    monkeypatch.setattr(editor_template, "styled_text_layer", capture_text)
    for value in ("上海东滩", "云南·高黎贡山 & 湿地", ""):
        write_shooting_location(str(source), value)
        saved = PhotoMetaDataXMP().read(str(source))
        assert saved.get(LOCATION_TAG, "") == value
        assert saved["XMP-photoshop:City"] == "650.00"
        assert source.read_bytes() == original
        assert context.build_template_context(info)["location"] == value
        provider = context.build_template_context_provider("auto", "location")
        assert editor_template._resolve_template_field_text(provider, info) == (value or "N/A")
        drawn.clear()
        scene = build_scene({"overlays": [item]}, (800, 600), photo_info=info, raw_metadata=raw)
        try:
            assert drawn == [value or "N/A"]
            assert len(scene.layers) == 1
        finally:
            scene.close()


def test_clear_last_sidecar_field_does_not_restore_cached_location(tmp_path):
    source = tmp_path / "翠鸟.jpg"
    Image.new("RGB", (8, 8)).save(source)
    write_shooting_location(str(source), "旧地点")
    info = context.PhotoInfo.from_path(source, raw_metadata={LOCATION_TAG: "旧地点"})
    assert context.build_template_context(info)["location"] == "旧地点"
    write_shooting_location(str(source), "")
    assert context.build_template_context(info)["location"] == ""
    assert context.build_template_context_provider("auto", "location").get_text_content(info) == "N/A"


def test_template_manager_revalidates_sample_xmp_before_rendering(tmp_path, monkeypatch):
    from PyQt6.QtCore import QCoreApplication, QEvent
    from test_template_text_scale import _APP
    from app_common.exif_io import extract_metadata_with_xmp_priority, reader
    from birdstamp import config
    from birdstamp.gui import editor_template_dialog as manager

    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp_path / "user")
    monkeypatch.setattr(reader, "get_exiftool_executable_path", lambda: None)
    source = tmp_path / "default.jpg"
    exif = Image.Exif()
    exif[0x0110] = "Camera from JPEG"
    exif[0x013B] = "Artist from JPEG"
    Image.new("RGB", (320, 200), "white").save(source, exif=exif)
    sidecar = source.with_suffix(".xmp")
    monkeypatch.setattr(manager, "_default_placeholder_path", lambda: source)
    monkeypatch.setattr(manager.TemplateManagerDialog, "_preview_source_bird_box", lambda self: None)
    # 模拟主窗口先看过这张图，随后在程序外新增或更改同名侧车。
    assert not extract_metadata_with_xmp_priority(source).get(LOCATION_TAG)
    folder = tmp_path / "templates"
    folder.mkdir()
    overlay = new_item("text", metadata=True)
    overlay["text_source"] = {"type": "auto", "key": "location"}
    editor_template.save_template_payload(folder / "地点.json", {
        "name": "地点", "ratio": "no_crop", "overlays": [overlay],
    })
    drawn = []
    render_text = editor_template.styled_text_layer

    def capture(text, *args, **kwargs):
        drawn.append(text)
        return render_text(text, *args, **kwargs)

    monkeypatch.setattr(editor_template, "styled_text_layer", capture)
    for location, artist in [("上海东滩", "作者甲"), ("云南湿地", "作者乙"), ("", "")]:
        if location:
            previous = sidecar.stat() if sidecar.exists() else None
            sidecar.write_text(f'''<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:superpicky="https://superbirdtools.local/xmp/superpicky/1.0/"
 superpicky:shooting_location="{location}"><dc:creator><rdf:Seq><rdf:li>{artist}</rdf:li></rdf:Seq>
</dc:creator></rdf:Description></rdf:RDF>''', encoding="utf-8")
            if previous:
                os.utime(sidecar, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        else:
            sidecar.unlink()
        drawn.clear()
        dialog = manager.TemplateManagerDialog(folder, Image.new("RGB", (32, 20)), initial_template="地点")
        try:
            assert drawn and set(drawn) == {location or "N/A"}
            assert dialog._preview_metadata_context["location"] == location
            raw = dialog._preview_raw_metadata
            assert raw.get(LOCATION_TAG, "") == location
            assert dialog._preview_metadata_context["author"] == (artist or "Artist from JPEG")
            assert raw["Model"] == "Camera from JPEG"
        finally:
            dialog.close()
            dialog.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            _APP.processEvents()
