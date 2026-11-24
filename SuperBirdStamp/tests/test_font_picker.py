"""字体列表异步就绪、跨平台发现和集合字面实际绘制。"""
from copy import deepcopy
from io import BytesIO
import sys
from threading import Event, get_ident
from time import monotonic
from types import SimpleNamespace

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, newTable
from fontTools.ttLib.tables.sbixGlyph import Glyph
from fontTools.ttLib.tables.sbixStrike import Strike
from PIL import Image, ImageChops
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton

from birdstamp import config
from birdstamp.gui import font_picker
from birdstamp.gui.editor_template import load_template_payload, render_template_overlay, save_template_payload
from birdstamp.gui.overlay_panel import OverlayPanel
from birdstamp.overlays.model import new_item
from birdstamp.render import font_catalog
from birdstamp.render.typography import load_font

_APP = QApplication.instance() or QApplication([])


def latin_font(family, width):
    # 两个仅含拉丁字母的字体使用不同的 A 轮廓，像素比较可以抓到总用第 0 面的回归。
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder([".notdef", "A"])
    builder.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((width // 2, 700))
    pen.lineTo((width, 0))
    pen.closePath()
    builder.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "A": pen.glyph()})
    builder.setupHorizontalMetrics({name: (width, 0) for name in (".notdef", "A")})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": family, "styleName": "Regular", "fullName": family})
    builder.setupOS2()
    builder.setupPost()
    return builder.font


@pytest.fixture
def collection(tmp_path):
    path = tmp_path / "收藏 #1.ttc"
    with TTCollection() as fonts:
        fonts.fonts = [latin_font("Narrow Bird", 300), latin_font("Wide Bird", 900)]
        fonts[1]["name"].setName("宽体飞鸟", 4, 3, 1, 0x804)
        fonts.save(path)
    return path


def test_catalog_includes_latin_and_individual_collection_faces(tmp_path, collection, monkeypatch):
    broken = tmp_path / "broken.otf"
    broken.write_bytes(b"ttcf")
    standalone = tmp_path / "独立.ttf"
    latin_font("Latin Only", 600).save(standalone)
    monkeypatch.setattr(font_catalog, "list_available_font_paths", lambda: [broken, collection, standalone])
    choices = dict(font_catalog.installed_font_choices(lambda: False))
    assert choices == {"Narrow Bird": str(collection), "宽体飞鸟 / Wide Bird": font_catalog.font_face_key(collection, 1),
                       "Latin Only": str(standalone)}
    assert load_font(choices["宽体飞鸟 / Wide Bird"], 33).getname()[0] == "Wide Bird"
    assert load_font(collection, 33).getname()[0] == "Narrow Bird"
    assert load_font(tmp_path / "缺失.ttf", 33).getname() == load_font(None, 33).getname()


@pytest.mark.parametrize(("kind", "mode"), [("text", "manual"), ("text", "auto"), ("badge", "manual")])
def test_saved_face_used_for_rendering(tmp_path, collection, kind, mode, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp_path)
    item = dict(new_item(kind), text_mode="literal", text="AAA", font_size=100, layout_mode=mode)
    template = tmp_path / "模板.json"

    def render(key):
        item["font_type"] = key
        save_template_payload(template, {"overlays": [item]})
        payload = load_template_payload(template)
        assert payload["overlays"][0]["font_type"] == key
        with Image.new("RGB", (1000, 500)) as base:
            return render_template_overlay(base, raw_metadata={}, metadata_context={}, template_payload=payload)

    with render(str(collection)) as first, render(font_catalog.font_face_key(collection, 1)) as second:
        assert first.getbbox() and second.getbbox()
        assert ImageChops.difference(first, second).getbbox()


def test_windows_machine_and_user_font_registration(tmp_path, monkeypatch):
    from contextlib import nullcontext

    system = tmp_path / "Windows/Fonts"
    user = tmp_path / "Local/Microsoft/Windows/Fonts"
    external = tmp_path / "字体/外部字体.ttc"
    entries = {"machine": ["regular.ttf"], "user": ["user.otf", str(external)]}
    registry = SimpleNamespace(
        HKEY_LOCAL_MACHINE="machine", HKEY_CURRENT_USER="user", REG_SZ=1, REG_EXPAND_SZ=2,
        OpenKey=lambda hive, key: nullcontext(hive), QueryInfoKey=lambda hive: (0, len(entries[hive]), 0),
        EnumValue=lambda hive, i: ("family", entries[hive][i], 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert set(font_catalog._windows_font_paths(system, user)) == {system / "regular.ttf", user / "user.otf", external}


def test_fixed_size_font_can_be_selected_and_drawn_with_outline(tmp_path, monkeypatch):
    path = tmp_path / "位图.ttf"
    with BytesIO() as encoded, Image.new("RGBA", (8, 10), "black") as glyph:
        glyph.save(encoded, format="PNG")
        strike = Strike(ppem=16)
        strike.glyphs["A"] = Glyph(glyphName="A", graphicType="png ", imageData=encoded.getvalue())
    with latin_font("Bitmap Bird", 600) as face:
        face["sbix"] = newTable("sbix")
        face["sbix"].strikes[16] = strike
        face.save(path)
    monkeypatch.setattr(font_catalog, "list_available_font_paths", lambda: [path])
    assert font_catalog.installed_font_choices(lambda: False) == [("Bitmap Bird（固定字号）", str(path))]
    assert load_font(path, 37).size == 16
    item = dict(new_item("text"), text="AAA", font_type=str(path), stroke_color="#ff0000",
                stroke_enabled=True, stroke_width=2, font_size=37)
    with Image.new("RGB", (800, 450)) as base:
        with render_template_overlay(base, raw_metadata={}, metadata_context={}, template_payload={"overlays": [item]}) as output:
            assert any(rgb == (255, 0, 0) for _, rgb in output.getcolors())


def test_native_paths_and_recursive_directory_fonts_are_combined(tmp_path, monkeypatch):
    user_dir = tmp_path / "Library/Fonts"
    nested = user_dir / "合集"
    nested.mkdir(parents=True)
    user_font = nested / "个人.TTC"
    user_font.touch()
    (nested / "说明.txt").touch()
    registered = tmp_path / "系统下载的字体.otf"
    registered.touch()
    monkeypatch.setattr(font_catalog, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(font_catalog.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(font_catalog, "_macos_font_paths", lambda: [registered, user_font])
    walk = font_catalog.os.walk
    monkeypatch.setattr(font_catalog.os, "walk", lambda root: walk(root) if root == user_dir else ())
    assert set(font_catalog.list_available_font_paths()) == {registered, user_font}


def wait_for(predicate):
    deadline = monotonic() + 5
    while not predicate() and monotonic() < deadline:
        _APP.processEvents()
        QTest.qWait(5)
    assert predicate()


def test_catalog_retries_failure_and_coalesces_system_changes(monkeypatch):
    started, release = Event(), Event()
    calls = []

    def scan(cancelled):
        calls.append(get_ident())
        if len(calls) == 1:
            raise OSError("暂时无法访问")
        if len(calls) == 2:
            started.set()
            assert release.wait(5)
        return [(f"字体 {len(calls)}", "file.ttf")]

    monkeypatch.setattr(font_picker, "installed_font_choices", scan)
    catalog = font_picker._FontCatalog(_APP)
    updates = []
    catalog.updated.connect(lambda: updates.append(catalog.choices))
    try:
        catalog.ensure_loaded()
        wait_for(lambda: updates == [None])
        catalog.ensure_loaded()
        wait_for(started.is_set)
        catalog._invalidate()
        catalog._invalidate()
        release.set()
        wait_for(lambda: len(updates) == 3)
        assert catalog.choices[-1] == ("字体 3", "file.ttf") and len(calls) == 3
    finally:
        release.set()
        catalog.shutdown()
        catalog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_open_search_during_shared_scan_keeps_latest_layer_and_undo(tmp_path, monkeypatch, collection):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp_path)
    started, release = Event(), Event()
    calls = []
    key = font_catalog.font_face_key(collection, 1)

    def scan(cancelled):
        calls.append(get_ident())
        started.set()
        assert release.wait(5)
        return [("宽体飞鸟 / Wide Bird", key)]

    monkeypatch.setattr(font_picker, "installed_font_choices", scan)
    catalog = font_picker._FontCatalog(_APP)
    monkeypatch.setattr(font_picker, "_application_catalog", lambda: catalog)
    panel = OverlayPanel()
    peer = font_picker.FontPicker()
    missing = r"C:\旧电脑\字体\旧字体.ttf"
    text = dict(new_item("text"), font_type=str(collection))
    badge = dict(new_item("badge"), font_type=missing)
    panel.set_document({"overlays": [text, badge]}, "照片")
    panel.select(text["id"])
    changes = []
    panel.changed.connect(changes.append)
    try:
        panel.show()
        peer.show()
        wait_for(started.is_set)
        assert len(calls) == 1 and calls[0] != get_ident()
        assert not any(b.text() == "加载字体列表" for b in panel.findChildren(QPushButton))
        peer.close()
        peer.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        panel.select(badge["id"])
        combo = panel.font
        before = deepcopy(panel.doc)
        assert combo.currentData() == missing and "旧字体" in combo.currentText()
        combo.showPopup()
        popup = combo._filter_popup
        popup.search.setText("宽体 wide")
        assert popup.empty.isVisible() and "读取" in popup.empty.text()
        release.set()
        wait_for(lambda: combo.findData(key) >= 0)
        assert combo._filter_popup is popup and popup.search.text() == "宽体 wide"
        assert popup.results.model().rowCount() == 1
        assert combo.currentData() == missing and panel.doc == before and not changes
        QTest.keyClick(popup.search, Qt.Key.Key_Escape)
        assert panel.doc == before

        combo.showPopup()
        combo._filter_popup.search.setText("收藏 #1")
        QTest.keyClick(combo._filter_popup.search, Qt.Key.Key_Return)
        assert panel.selected()["font_type"] == key and len(changes) == 1
        panel.undo()
        assert panel.doc == before and combo.currentData() == missing
        panel.redo()
        assert combo.currentData() == key and len(calls) == 1
    finally:
        release.set()
        catalog.shutdown()
        panel.close()
        panel.deleteLater()
        catalog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
