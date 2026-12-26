"""离线检查 X-M5 RAF、USB 事务、回传色块及实际个人库。测试不访问网络或相机。"""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import struct

import numpy as np
from PIL import Image
import pytest

from app_common.photo_edit.brand_luts import apply_brand_lut, load_brand_lut
from app_common.photo_edit.local_luts import local_lut_labels, read_local_lut
from fuji_lut import camera, chart, raf, workflow
from fuji_lut.__main__ import main


def _raf(model="X-M5"):
    # 与机身输出的结构相同，所有照片内容均为虚构。只分配感光区一次。
    header = bytearray(4096)
    header[:16] = b"FUJIFILMCCD-RAW "
    body = raf.BODIES[model]
    header[28:60] = model.encode("ascii").ljust(32, b"\0")
    cfa = bytes.fromhex("010002010200020101000101000101020101010200010002000101020101020101000101")
    records = {0x110: (13, 6), 0x111: (body.height, body.width), 0x115: body.aspect[::-1]}
    if body.gfx:
        records[0x130] = bytes((10, 11, 9, 8))
    else:
        records[0x131] = cfa
    struct.pack_into(">I", header, 256, len(records))
    pos = 260
    for key, pair in records.items():
        value = pair if isinstance(pair, bytes) else struct.pack(">HH", *pair)
        struct.pack_into(">HH", header, pos, key, len(value))
        header[pos + 4:pos + 4 + len(value)] = value
        pos += 4 + len(value)
    base = 2048
    size = body.raw_width * body.raw_height * 2
    struct.pack_into(">4I", header, 92, 256, pos - 256, base, size + 2048)
    struct.pack_into("<2sHIHHHII", header, base, b"II", 42, 8, 1, 0xF000, 13, 1, 26)
    entries = [(1, 1, body.raw_width), (2, 1, body.raw_height), (3, 1, 16 if body.gfx else 14),
               (7, 1, 2048), (8, 1, size), (10, 4 if body.gfx else 36, 272), (14, 3, 612)]
    struct.pack_into("<H", header, base + 26, len(entries))
    for i, (tag, count, value) in enumerate(entries):
        struct.pack_into("<HHII", header, base + 28 + i * 12, 0xF000 + tag, 4, count, value)
    struct.pack_into("<36I", header, base + 272, *([1023] * 36))
    struct.pack_into("<3I", header, base + 612, 300, 600, 450)
    header.extend(bytes(size))
    return header


def test_uncompressed_raf_preserves_header_and_uses_sensor_phase():
    data = _raf()
    layout = raf.parse(data)
    header = data[:layout.start]
    layout.paint(data, np.array([[[.4, .5, .6]]]))
    assert header == data[:layout.start]
    mask = layout.pattern
    assert np.array_equal(layout.strip(data)[:6, :6], np.array([4095, 8703, 7167])[mask])
    with pytest.raises(ValueError):
        raf.parse(data[:-20])
    struct.pack_into("<I", data, 2048 + 28 + 4*12 + 8, 25_000_000)
    with pytest.raises(ValueError, match="未压缩"):
        raf.parse(data)
    data[28:32] = b"X-T4"
    with pytest.raises(ValueError, match="X-M5"):
        raf.parse(data)


def _jpeg(pixels, mode=0xB00, space=1, model="X-M5"):
    e = Image.Exif()
    note = b"FUJIFILM" + struct.pack("<IHHHIH", 12, 1, 0x1401, 3, 1, mode) + bytes(6)
    e[272] = model
    e[34665] = {40961: space, 37500: note}
    io = BytesIO()
    Image.fromarray(pixels).save(io, format="JPEG", quality=98, exif=e)
    return io.getvalue()


def _prepared(tmp_path, seed):
    source = tmp_path / workflow.TARGET
    data = _raf()
    source.write_bytes(data)
    record = dict(layout=1, seed=seed, model="X-M5", chart_sha256=sha256(data).hexdigest())
    (tmp_path / "capture.json").write_text(json.dumps(record))
    return source


def _sample_chart(tmp_path, model):
    """优先测本机真卡。干净检出时用同机型的合成 RAF 测试批次、来源及回读。"""
    source = workflow.CHARTS / model / workflow.TARGET
    if source.exists():
        return source
    record = workflow.manifest(source)
    data = _raf(model)
    record["chart_sha256"] = sha256(data).hexdigest()
    target = tmp_path / model / workflow.TARGET
    target.parent.mkdir()
    target.write_bytes(data)
    workflow._json(target.with_name("capture.json"), record)
    return target


def test_manual_measured_cube_import_and_trilinear_rgb16(tmp_path, monkeypatch):
    pytest.importorskip("app_common.photo_edit._native")
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    source = _prepared(tmp_path, 7)
    response = tmp_path / "显影.JPG"
    response.write_bytes(_jpeg(workflow._demo(7)))
    result = workflow.run(workflow.Job("finish", source, response, tmp_path, install=True), lambda *_: None)
    assert result.read_bytes().startswith(b'TITLE "X-M5 REALA ACE sRGB 33"')
    key, = local_lut_labels()
    assert read_local_lut(key) == result.read_bytes()
    assert "REALA ACE" in result.name and load_brand_lut(key)["size"] == 33
    probes = np.array([[[65535, 0, 0], [0, 0, 65535], [13240, 24812, 56782]]], dtype=np.uint16)
    output = apply_brand_lut(probes, key)
    expected = probes @ np.array([[.9, .03, .07], [.08, .96, .01], [.02, .01, .92]])
    np.testing.assert_allclose(output / 257, expected / 257, atol=4)
    report = json.loads(result.with_name("report.json").read_text())
    assert report["metrics"]["nodes"] == 35937 and report["metrics"]["p95"] < 5
    assert report["jpeg_sha256"] == sha256(response.read_bytes()).hexdigest()
    source.write_bytes(b"tamper")
    with pytest.raises(ValueError, match="校验失败"):
        workflow.load_target(source)


def test_reject_wrong_photo_or_mode_and_cancel(tmp_path):
    pixels = workflow._demo(320)
    for option, match in ((dict(mode=0x600), "FilmMode"), (dict(space=65535), "sRGB"),
                          (dict(model="X-T5"), "机身型号")):
        with pytest.raises(ValueError, match=match):
            chart.read_return(_jpeg(pixels, **option), workflow.DEFAULT)
    with pytest.raises(ValueError, match="灰阶"):
        chart.measure(pixels, 12, tmp_path, "wrong", lambda: None)
    with pytest.raises(InterruptedError):
        workflow.run(workflow.Job("selftest", output=tmp_path), lambda *_: None, lambda: True)
    assert not list(tmp_path.rglob("*.cube"))


def test_cli_offline_only(tmp_path, monkeypatch):
    pytest.importorskip("app_common.photo_edit._native")
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setattr(camera, "camera", lambda: pytest.fail("不应访问机身"))
    assert main(["selftest", "--output", str(tmp_path)]) == 0
    assert len(list(tmp_path.rglob("TEST-ONLY*.cube"))) == 1
    assert not (tmp_path / "library").exists()


class _Endpoint:
    wMaxPacketSize = 512

    def __init__(self, parts=()):
        self.parts = list(parts)

    def read(self, _, timeout):
        return self.parts.pop(0)

    def write(self, data, timeout):
        self.parts.append(bytes(data))
        return len(data)


def test_ptp_checks_fragmented_and_coalesced_packets():
    block = struct.pack("<IHHI", 16, 2, 0x1015, 1) + b"data" + struct.pack("<IHHI", 12, 3, 0x2001, 1)
    out = _Endpoint()
    ptp = camera.PTP(_Endpoint([block[:5], block[5:14], block[14:]]), out)
    assert ptp.request(0x1015, 0xD185) == b"data"
    assert out.parts == [struct.pack("<IHHII", 16, 1, 0x1015, 1, 0xD185)]
    ptp.reader = _Endpoint([block])
    with pytest.raises(camera.CameraError, match="序号"):
        ptp.request(0x1015, 0xD185)
    ptp.reader = _Endpoint([struct.pack("<IHHI", 12, 3, 0x2001, 3)])
    payload = bytes(camera.CHUNK - 12)
    ptp.request(0x900D, payload=payload)
    assert out.parts[-2][12:] == payload and out.parts[-1] == b""


def _info(model):
    def string(s):
        return bytes([1 + len(s)]) + (s + "\0").encode("utf-16-le")
    return (bytes(11) + struct.pack("<IHHIIHHII", 2, 0x900C, 0x900D, 0, 2, 0xD185, 0xD183, 0, 0)
            + string("FUJIFILM") + string(model) + string("1.02"))


def test_ptp_device_guard_and_profile():
    assert camera.device_info(_info("X-M5"))["firmware"] == "1.02"
    with pytest.raises(camera.CameraError, match="仅支持"):
        camera.device_info(_info("X-T4"))
    with pytest.raises(camera.CameraError, match="未报告"):
        camera.device_info(_info("X-M5").replace(b"\x85\xd1", b"\0\0"))
    with pytest.raises(camera.CameraError):
        camera.profile(bytes(625), workflow.DEFAULT)


def test_usb_conversion_ignores_old_handles_and_never_deletes():
    original = struct.pack("<H", 32) + bytes([123]) * 623
    changes = []
    handles = iter([struct.pack("<II", 1, 11), struct.pack("<III", 2, 11, 98)])

    class Device:
        def request(self, op, *args, payload=None):
            changes.append((op, args, payload))
            if op == 0x1015:
                return original
            if op == 0x1007:
                return next(handles)
            if op == 0x1009:
                assert args == (98,)
                return b"jpeg"

    assert camera.convert(Device(), b"raf", "REALA ACE", lambda *_: None) == b"jpeg"
    assert [entry[0] for entry in changes] == [0x900C, 0x900D, 0x1015, 0x1016, 0x1007, 0x1016, 0x1007, 0x1009]
    assert struct.unpack_from("<IHHI", changes[0][2]) == (0, 0xF802, 0, 3)
    edited = changes[3][2]
    assert edited[:-128] == original[:-128] and edited[-4:] == original[-4:]
    settings = struct.unpack_from("<32i", edited, len(edited) - 128)
    assert (settings[6], settings[8], settings[22]) == (100, 20, 1)


def test_cancel_and_failed_usb_return_do_not_publish(tmp_path, monkeypatch):
    @contextmanager
    def fake():
        yield None, {"model": "X-M5"}

    monkeypatch.setattr(camera, "camera", fake)
    monkeypatch.setattr(camera, "convert", lambda *_, **__: b"bad jpeg")
    monkeypatch.setattr(workflow, "load_target", lambda _: (b"raf", {"seed": 1, "model": "X-M5"}))
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "library"))
    job = workflow.Job("capture", tmp_path / workflow.TARGET, output=tmp_path, install=True)
    with pytest.raises(ValueError, match="JPEG"):
        workflow.run(job, lambda *_: None)
    assert not list(tmp_path.rglob("*.cube")) and not local_lut_labels()


def test_usb_round_trip_and_dr_guard(tmp_path, monkeypatch):
    pytest.importorskip("app_common.photo_edit._native")
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "USB 测试库"))
    body = _jpeg(workflow._demo(112))
    note = b"FUJIFILM" + struct.pack("<IHHHIH", 12, 1, 0x1403, 3, 1, 400) + bytes(6)
    with pytest.raises(ValueError, match="DR400"):
        chart.film_tag(note)
    calls = []

    class Device:
        count = 0

        def request(self, op, *args, payload=None):
            calls.append(op)
            if op == 0x900D:
                assert payload[:16] == b"FUJIFILMCCD-RAW "
            if op == 0x1015:
                return struct.pack("<H", 32) + bytes(623)
            if op == 0x1007:
                self.count += 1
                return bytes(4) if self.count == 1 else struct.pack("<II", 1, 9)
            if op == 0x1009:
                assert args == (9,)
                return body

    @contextmanager
    def fake():
        try:
            yield Device(), {"model": "X-M5", "firmware": "TEST"}
        finally:
            calls.append("closed")

    monkeypatch.setattr(camera, "camera", fake)
    source = _prepared(tmp_path, 112)
    path = workflow.run(workflow.Job("capture", source, output=tmp_path, install=True), lambda *_: None)
    assert calls[-1] == "closed"
    assert path.with_name("returned.jpg").read_bytes() == body
    assert read_local_lut(path.with_name("lut-id.txt").read_text()) == path.read_bytes()
    assert json.loads(path.with_name("report.json").read_text())["camera"]["firmware"] == "TEST"


def test_identical_tables_have_separate_library_ids_and_source_tags(tmp_path, monkeypatch):
    pytest.importorskip("app_common.photo_edit._native")
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    source = _sample_chart(tmp_path, "X-T50")
    card = workflow.manifest(source)
    response = tmp_path / "回图.jpg"
    response.write_bytes(_jpeg(workflow._demo(card["seed"], "X-T50"), model="X-T50"))
    first = source.with_name("capture.json").read_bytes()
    keys = []
    for tag in ("网上参考", "租机甲", "租机甲"):
        result = workflow.run(workflow.Job("finish", source, response, tmp_path, install=True, tag=tag),
                              lambda *_: None)
        key = result.with_name("lut-id.txt").read_text(encoding="ascii")
        keys.append(key)
        assert local_lut_labels()[key] == f"本地 · X-T50 【{tag} · 网卡-PB02】 REALA ACE sRGB 33"
        assert result.stem in result.read_text(encoding="utf-8").splitlines()[0]
        assert load_brand_lut(key)["size"] == 33
        for name in ("report.json", "response.json"):
            report = json.loads(result.with_name(name).read_text(encoding="utf-8"))
            assert report["batch_tag"] == tag and report["chart_tag"] == "网卡-PB02"
            assert report["chart"]["chart_source"] == "Photography Blog #02"
    assert keys[0] != keys[1] == keys[2] and len(local_lut_labels()) == 2
    assert read_local_lut(keys[0]).split(b"\n", 1)[1] == read_local_lut(keys[1]).split(b"\n", 1)[1]
    assert source.with_name("capture.json").read_bytes() == first


def test_new_template_tag_survives_reload_and_history(tmp_path, monkeypatch):
    from fuji_lut import tags
    raw = tmp_path / "本机拍摄.RAF"
    raw.write_bytes(_raf())
    monkeypatch.setattr(raf, "build_chart", lambda template, *_: (template, {"p95": 0}))
    target = workflow.run(workflow.Job("prepare", raw, output=tmp_path, tag="日光测试", origin="camera"),
                          lambda *_: None)
    record = workflow.load_target(target)[1]
    assert record["batch_tag"] == "日光测试" and record["chart_source"] == "本机拍摄"
    assert record["chart_tag"].startswith("机拍-")
    assert tags.history(tmp_path, record["model"])[0]["source"] == str(target)
    assert tags.mark_template(record, "web", "样片")["chart_tag"].startswith("网卡-")
