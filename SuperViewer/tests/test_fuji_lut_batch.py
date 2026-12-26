"""支持机型的 20 种胶片、显影事务和断点恢复。全程使用本地模拟设备。"""
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import struct

from PIL import Image
import pytest

from fuji_lut import __main__ as cli, batch, camera, chart, raf, tags, workflow
from fuji_lut.models import GFX100II, GFX100SII, XT5, XM5, XT50, lacks_reala
from SuperViewer.tests.test_fuji_lut import _info, _raf, _sample_chart


def _note(mode, saturation):
    return (b"FUJIFILM" + struct.pack("<IH", 12, 2)
            + struct.pack("<HHII", 0x1401, 3, 1, mode)
            + struct.pack("<HHII", 0x1003, 3, 1, saturation) + bytes(4))


def test_all_modes_and_real_profile_offsets():
    assert len(chart.FILMS) == 20
    assert list(chart.FILMS)[0] == "REALA ACE"
    assert sorted(pair[0] for pair in chart.FILMS.values()) == list(range(1, 21))
    assert chart.film_tag(_note(0x501, 0)) == "PRO Neg Hi"
    assert chart.film_tag(_note(0, 0x501)) == "ACROS + R"
    assert chart.film_tag(_note(0, 0x302)) == "Monochrome + Ye"
    assert chart.film_tag(_note(0, 0x310)) == "Sepia"
    for name, (code, tag) in chart.FILMS.items():
        note = _note(0, tag) if name in chart.MONO else _note(tag, 0)
        assert chart.film_tag(note) == name
        for length in (625, 629):
            base = struct.pack("<H", 29) + b"\xab" * (length - 2)
            updated = camera.profile(base, name)
            assert updated[:509] == base[:509] and updated[621:] == base[621:]
            fields = struct.unpack_from("<29i", updated, 509)
            assert fields[2:9] == (7, 7, 2, 0, 100, 0, code)
            assert fields[21:28] == (2, 1, 0, 1, 1, 0, 0)
    assert camera.device_info(_info("FUJIFILM X-T5"))["model"] == "X-T5"


def test_xt50_identity_and_full_frame_only():
    info = camera.device_info(_info("FUJIFILM X-T50"))
    assert info == {"model": "X-T50", "firmware": "1.02"} and not lacks_reala(info)
    data = _raf(XT50.name)
    layout = raf.parse(data)
    assert layout.body == XT50 and layout.strip(data).shape == (5196, 7872)
    assert layout.body.size == XT5.size == (7728, 5152)
    # 成片同尺寸也不能互换机型，5:4 画幅标记不能直接用于制卡。
    image = Image.new("RGB", (1, 1))
    image.getexif()[272] = XT5.name
    with pytest.raises(ValueError, match="机身型号"):
        chart.return_film(image, XT50.name)
    raf._records(data)[0][0x115][:] = struct.pack(">HH", 4, 5)
    with pytest.raises(ValueError, match="3:2"):
        raf.parse(data)


@pytest.mark.parametrize("body", [GFX100II, GFX100SII])
def test_gfx_native_bayer_and_identity(body, tmp_path):
    alias = body.name.replace(" ", "")
    assert camera.device_info(_info("FUJIFILM " + alias))["model"] == body.name
    data, _ = workflow.load_target(_sample_chart(tmp_path, body.name))
    layout = raf.parse(data)
    assert layout.body == body and body.size == (11648, 8736)
    assert layout.strip(data).shape == (8754, 11808) and layout.bits == 16
    assert layout.pattern.tolist() == [[0, 1], [1, 2]]
    # 两台机器的像素数相同，不能因此共用色卡或回图。
    image = Image.new("RGB", (1, 1))
    image.getexif()[272] = GFX100SII.name if body == GFX100II else GFX100II.name
    with pytest.raises(ValueError, match="机身型号"):
        chart.return_film(image, body.name)
    data = bytearray(data)
    raf._records(data)[0][0x115][:] = struct.pack(">HH", 2, 3)
    with pytest.raises(ValueError, match="4:3"):
        raf.parse(data)


def test_auto_dr_makernote_respects_explicit_development():
    def note(*values):
        return (b"FUJIFILM" + struct.pack("<IH", 12, 1 + len(values))
                + struct.pack("<HHII", 0x1401, 3, 1, 0xB00)
                + b"".join(struct.pack("<HHII", key, 3, 1, value) for key, value in values) + bytes(4))

    auto = (0x140B, 200)
    dev = (0x1403, 100)
    with pytest.raises(chart.DynamicRangeMismatch, match="DR200"):
        chart.film_tag(note(auto))
    assert chart.film_tag(note(auto, dev)) == chart.film_tag(note(dev, auto)) == "REALA ACE"


def test_xt5_layout_and_lens_bounds():
    data = _raf("X-T5")
    struct.pack_into("<H", data, 2048 + 26, 10)
    for i, (tag, count, start) in enumerate(((0xF00B, 19, 650), (0xF00F, 29, 810), (0xF010, 19, 1050))):
        struct.pack_into("<HHII", data, 2048 + 28 + (7 + i) * 12, tag, 10, count, start)
        for j in range(count):
            struct.pack_into("<ii", data, 2048 + start + j * 8, -123, 1000)
    layout = raf.parse(data)
    assert layout.body == XT5 and layout.strip(data).shape == (5196, 7872)
    assert [n for _, n in layout.corrections] == [0] * 27 + [100000] * 9
    struct.pack_into("<I", data, 2048 + 28 + 9 * 12 + 8, 2048)
    with pytest.raises(ValueError):
        raf.parse(data)


def test_xt5_full_resolution_monochrome_measurement(tmp_path):
    pytest.importorskip("app_common.photo_edit._native")
    image = Image.fromarray(workflow._demo(68, XT5.name)).convert("L")
    exif = Image.Exif()
    exif[272] = XT5.name
    exif[34665] = {40961: 1, 37500: _note(0, 0x503)}
    out = BytesIO()
    image.save(out, "JPEG", quality=97, exif=exif)
    data = out.getvalue()
    with pytest.raises(ValueError, match="ACROS"):
        chart.read_return(data, "PROVIA", XT5.name)
    with pytest.raises(ValueError, match="全尺寸"):
        chart.return_film(Image.open(BytesIO(data)).reduce(2), XT5.name)
    pixels = chart.read_return(data, "ACROS + G", XT5.name)
    assert pixels.shape == (5152, 7728, 3)
    path, stats = chart.measure(pixels, 68, tmp_path, "X-T5 ACROS + G sRGB 33", lambda: None)
    assert stats["nodes"] == 35937 and stats["p95"] < 5
    assert path.read_bytes().startswith(b'TITLE "X-T5 ACROS + G sRGB 33"')


class Device:
    """机身每次显影都复用编号 9，前一张未释放时不能覆盖。"""
    def __init__(self):
        self.info = {"model": XT5.name, "firmware": "4.00"}
        self.uploads = self.closed = 0
        self.renders = []
        self.released = []
        self.jpeg = None
        self.fail = None

    @contextmanager
    def session(self):
        try:
            yield self, self.info
        finally:
            self.closed += 1

    def request(self, op, *args, payload=None):
        if op == 0x900C:
            return
        if op == 0x900D:
            self.uploads += 1
        elif op == 0x1015:
            return struct.pack("<H", 29) + bytes(623)
        elif op == 0x1016 and args == (0xD185,):
            size = 14 if self.info["model"].startswith("GFX") else 7
            assert struct.unpack_from("<6i", payload, 509 + 8) == (7, size, 2, 0, 100, 0)
            self.code, = struct.unpack_from("<i", payload, 509 + 32)
            if self.code == self.fail:
                raise camera.CameraError("断开")
        elif op == 0x1016 and args == (0xD183,):
            assert self.jpeg is None and payload == b"\x01\x00"
            self.renders.append(self.code)
            self.jpeg = bytes([self.code])
        elif op == 0x1007:
            return struct.pack("<II", 1, 9) if self.jpeg else bytes(4)
        elif op == 0x1009:
            assert args == (9,)
            return self.jpeg
        elif op == 0x100B:
            assert args == (9,)
            self.released.append(self.code)
            self.jpeg = None
        else:
            pytest.fail(f"未知操作 {op:x}")


@pytest.fixture
def session(tmp_path, monkeypatch):
    record = dict(seed=2, chart_sha256="a" * 64, model=XT5.name)
    device = Device()
    monkeypatch.setattr(camera, "camera", device.session)
    monkeypatch.setattr(batch, "load_target", lambda _: (b"raf", record))

    def finish(dest, record, film, data, action, *_):
        if action == "batch":
            assert data == bytes([chart.FILMS[film][0]])
        path = dest / (tags.cube_stem(record, film) + ".cube")
        path.write_bytes(data)
        metrics = dict(nodes=35937, p95=1.)
        workflow._json(dest / "report.json", dict(mode=action, chart=record, film=film, metrics=metrics,
                                                  cube_sha256=sha256(data).hexdigest()))
        return path, metrics

    monkeypatch.setattr(batch, "_finish", finish)
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "隔离库"))
    return device, workflow.Job("batch", tmp_path / workflow.TARGET, output=tmp_path, model=XT5.name)


def _run(job, stopped=lambda: False):
    return workflow.run(job, lambda *_: None, stopped)


@pytest.mark.parametrize("body", [XT50, GFX100II, GFX100SII])
def test_uses_own_chart_and_all_films(session, monkeypatch, body):
    device, job = session
    device.info.update(model=body.name, firmware="1.32")
    with pytest.raises(ValueError, match="机身型号"):
        _run(job)
    assert device.uploads == 0
    job = replace(job, source=_sample_chart(job.output, body.name), model=body.name)
    monkeypatch.setattr(batch, "load_target", workflow.load_target)
    folder = _run(job)
    assert device.renders[0] == 20
    assert device.renders == device.released == [p[0] for p in chart.FILMS.values()]
    assert len(list(folder.rglob(f"{body.name} *.cube"))) == 20
    assert _run(job) == folder and device.uploads == 1


def test_usb_wrong_dynamic_range_stops_and_requests_new_card(session, monkeypatch):
    device, job = session

    def wrong_dr(*args):
        raise chart.DynamicRangeMismatch("回传照片为 DR200，请使用 DR100。")

    monkeypatch.setattr(batch, "_finish", wrong_dr)
    with pytest.raises(batch.InvalidChart, match="DR200.*DR100"):
        _run(replace(job, install=True))
    assert device.renders == [20] and device.closed == 1 and not device.released
    assert not list(job.output.rglob("*.cube"))
    report = json.loads(next(job.output.rglob("batch.json")).read_text(encoding="utf-8"))
    assert report["results"]["REALA ACE"]["status"] == "failed"


def test_bulk_reuse_repair_and_reinstall(session, monkeypatch):
    device, job = session
    keys = []
    monkeypatch.setattr(batch, "_install", lambda path: keys.append(path.name) or path.stem)
    job = replace(job, install=True)
    folder = _run(job)
    wanted = [entry[0] for entry in chart.FILMS.values()]
    assert device.renders == wanted == device.released
    assert device.uploads == device.closed == 1 and len(set(keys)) == 20
    report = json.loads(next(folder.rglob("batch.json")).read_text(encoding="utf-8"))
    assert len(report["results"]) == 20 and all(row["status"] == "ok" for row in report["results"].values())
    assert _run(job) == folder and device.closed == 1 and len(keys) == 40
    next(folder.rglob("*REALA ACE*.cube")).write_bytes(b"damaged")
    _run(job)
    assert device.uploads == 2 and device.renders == wanted + [20]
    _run(replace(job, resume=False))
    assert device.renders == wanted + [20] + wanted


@pytest.mark.parametrize("cancel", [True, False])
def test_interrupted_session_resumes_only_missing(session, cancel):
    device, job = session
    if cancel:
        with pytest.raises(InterruptedError):
            _run(job, lambda: len(device.released) == 2)
    else:
        device.fail = 11
        with pytest.raises(camera.CameraError, match="续采"):
            _run(job)
        device.fail = None
    assert device.closed == 1 and device.released == [20, 1]
    folder = _run(job)
    assert len(list(folder.rglob("*.cube"))) == 20 and device.closed == 2
    assert device.renders == [entry[0] for entry in chart.FILMS.values()]


def test_firmware_and_model_guard(session):
    device, job = session
    device.info.update(model=XM5.name)
    with pytest.raises(ValueError, match="机身型号"):
        _run(job)
    assert not device.uploads
    device.info.update(model=XT5.name, firmware="Ver.3.01")
    folder = _run(job)
    reports = [json.loads(file.read_text(encoding="utf-8")) for file in folder.rglob("batch.json")]
    old = next(report for report in reports if report["results"])
    assert old["results"]["REALA ACE"]["status"] == "skipped"
    assert len(device.renders) == 19 and 20 not in device.renders
    device.info["firmware"] = "4.00"
    _run(job)
    assert len(device.renders) == 20 and device.renders[-1] == 20


def test_no_delete_if_unrelated_or_ambiguous():
    device = Device()
    device.jpeg = b"unrelated"
    for handle in (0, None, 0xFFFFFFFF, 9, 10):
        camera.release_chart(device, handle, b"chart")
    assert not device.released and device.jpeg == b"unrelated"
    device.request = lambda *args: struct.pack("<III", 2, 9, 9)
    with pytest.raises(camera.CameraError):
        camera.release_chart(device, 9, b"chart")


def test_manual_batch_match_by_exif_and_skip_ambiguous(session, tmp_path, monkeypatch):
    device, job = session
    monkeypatch.setitem(chart.BODIES, XT5.name, replace(XT5, width=12, height=8))
    for i, (name, (_, tag)) in enumerate(chart.FILMS.items()):
        exif = Image.Exif()
        exif[272] = XT5.name
        exif[34665] = {40961: 1, 37500: _note(0, tag) if name in chart.MONO else _note(tag, 0)}
        Image.new("RGB", (12, 8)).save(tmp_path / f"乱序 {30-i}.JPG", exif=exif)
    duplicate = tmp_path / "重复.jpeg"
    duplicate.write_bytes((tmp_path / "乱序 30.JPG").read_bytes())
    job = replace(job, action="finish-batch", jpeg=tmp_path)
    with pytest.raises(ValueError, match="REALA ACE"):
        _run(job)
    assert len(list(tmp_path.rglob("*.cube"))) == 19
    duplicate.unlink()
    folder = _run(job)
    assert len(list(folder.rglob("*.cube"))) == 20 and not device.closed


def test_cli_batch_defaults_and_flags(monkeypatch, tmp_path):
    jobs = []
    monkeypatch.setattr(cli, "run", lambda job, _: jobs.append(job))
    assert cli.main(["batch"]) == 0
    assert jobs[-1].source == workflow.XT5_READY and jobs[-1].install and jobs[-1].resume
    assert cli.main(["finish-batch", "--jpeg-dir", str(tmp_path), "--model", "X-M5", "--no-install", "--fresh"]) == 0
    assert jobs[-1].source == workflow.READY and not jobs[-1].install and not jobs[-1].resume
    assert jobs[-1].jpeg == tmp_path
    for action in ("batch", "capture"):
        assert cli.main([action, "--model", "X-T50"]) == 0
        assert jobs[-1].model == "X-T50" and jobs[-1].source == workflow.default_chart("X-T50")
        for body in (GFX100II, GFX100SII):
            assert cli.main([action, "--model", body.name.replace(" ", "")]) == 0
            assert jobs[-1].model == body.name and jobs[-1].source == workflow.default_chart(body.name)


def test_only_rejected_profile_is_skipped_and_never_triggered(session, monkeypatch):
    device, job = session
    send = device.request

    def reject(op, *args, payload=None):
        if op == 0x1016 and args == (0xD185,) and struct.unpack_from("<i", payload, 541)[0] == 14:
            raise camera.ResponseError(op, 0x201C)
        return send(op, *args, payload=payload)

    monkeypatch.setattr(device, "request", reject)
    updates = []
    folder = workflow.run(job, lambda *_: None, on_step=updates.append)
    assert [u.film for u in updates if u.status == "skipped"] == ["ACROS + R"]
    assert len(device.renders) == 19 and 14 not in device.renders
    assert "19/20" in updates[-1].message and "跳过 1" in updates[-1].message
    assert len(list(folder.rglob("*.cube"))) == 19
    monkeypatch.setattr(device, "request", send)
    _run(job)
    assert len(device.renders) == 20 and device.renders[-1] == 14


def test_timeout_after_trigger_never_retries_or_skips(session, monkeypatch):
    device, job = session
    send = device.request

    def fail(op, *args, payload=None):
        if op == 0x1016 and args == (0xD183,):
            raise camera.ResponseError(op, 0x201C)
        return send(op, *args, payload=payload)

    monkeypatch.setattr(device, "request", fail)
    with pytest.raises(camera.CameraError, match="201C"):
        _run(job)
    assert device.code == 20 and not device.released and device.closed == 1


def test_watch_matches_new_files_skips_and_recovers_without_usb(session, tmp_path, monkeypatch):
    device, job = session
    job = replace(job, action="watch", jpeg=tmp_path)
    monkeypatch.setitem(chart.BODIES, XT5.name, replace(XT5, width=12, height=8))

    def write(film, name):
        exif = Image.Exif()
        exif[272] = XT5.name
        exif[34665] = {40961: 1, 37500: _note(chart.FILMS[film][1], 0)}
        Image.new("RGB", (12, 8)).save(tmp_path / name, exif=exif)

    write("PROVIA", "a.jpg")
    write("PROVIA", "b.jpg")
    steps = []

    def step(update):
        steps.append(update)
        if update.status != "waiting":
            return
        if update.film == "REALA ACE":
            write(update.film, "新建.jpg")
        elif update.film == "PROVIA":
            assert "2 份" in update.message
            (tmp_path / "b.jpg").unlink()
        else:
            update.skip.set()

    folder = workflow.run(job, lambda *_: None, on_step=step)
    assert len({id(s.skip) for s in steps if s.skip}) == 20
    assert [s.film for s in steps if s.status == "ok"] == ["REALA ACE", "PROVIA"]
    assert "2/20" in steps[-1].message and "跳过 18" in steps[-1].message
    assert len(list(folder.rglob("*.cube"))) == 2 and not device.uploads
    _run(replace(job, action="batch"))
    assert len(device.renders) == 18 and 1 not in device.renders and 20 not in device.renders


def test_watch_cannot_run_without_observer_and_stops_cleanly(session, tmp_path):
    device, job = session
    watching = replace(job, action="watch", jpeg=tmp_path)
    with pytest.raises(ValueError, match="向导"):
        _run(watching)
    steps = []
    with pytest.raises(InterruptedError):
        workflow.run(watching, lambda *_: None, lambda: bool(steps), on_step=steps.append)
    assert not list(tmp_path.rglob("*.cube")) and not device.closed


def test_removed_usb_is_distinct_from_timeout_and_profile_read_rejection():
    import errno

    class Endpoint:
        code = errno.ENODEV

        def write(self, data, timeout):
            raise OSError(self.code, "测试")

    endpoint = Endpoint()
    ptp = camera.PTP(None, endpoint)
    with pytest.raises(camera.Disconnected):
        ptp.request(0x1001)
    endpoint.code = errno.ETIMEDOUT
    with pytest.raises(camera.CameraError) as result:
        ptp.request(0x1001)
    assert not isinstance(result.value, camera.Disconnected)

    class Reject:
        def request(self, op, *args, payload=None):
            if op == 0x1015:
                raise camera.ResponseError(op, 0x2002)

    with pytest.raises(camera.ChartRejected):
        camera.upload(Reject(), b"raf", lambda *_: None)


def test_tagged_batches_never_share_completion_or_resume_the_wrong_chart(session):
    device, job = session
    first = replace(job, tag="租机A")
    second = replace(job, tag="租机a")
    with pytest.raises(InterruptedError):
        _run(first, lambda: len(device.released) == 2)
    root_b = _run(second)
    assert device.uploads == 2 and len(device.released) == 22
    root_a = _run(first)
    assert device.uploads == 3 and len(device.released) == 40
    assert root_a.name.casefold() != root_b.name.casefold()
    assert _run(first) == root_a and _run(second) == root_b and device.uploads == 3
    for folder, group in [(root_a, first), (root_b, second)]:
        assert len(list(folder.rglob("*.cube"))) == 20
        for file in folder.rglob("batch.json"):
            assert json.loads(file.read_text(encoding="utf-8"))["batch_tag"] == group.tag
    # 即使把另一个组的报告和文件放进同一目录，也不能复用已完成的模式。
    record = json.loads(next(root_a.rglob("report.json")).read_text(encoding="utf-8"))["chart"]
    assert not batch._completed(root_b, record)
    with pytest.raises(ValueError, match="历史批次"):
        _run(replace(first, expected_sha="9" * 64))
    assert device.uploads == 3
    assert {e["batch_tag"] for e in tags.history(job.output, job.model)} == {first.tag, second.tag}
    assert not tags.history(job.output, XM5.name)


@pytest.mark.parametrize("tag", ["   ", "../换组", "a:b", "a\\b", "A\nB", "A·B", "a" * 21])
def test_invalid_tag_cannot_open_usb_or_create_files(session, tag):
    device, job = session
    with pytest.raises(ValueError, match="Tag"):
        _run(replace(job, tag=tag))
    assert device.uploads == 0 and not list(job.output.iterdir())


def test_tagged_cli_preserves_origin_and_unicode(monkeypatch):
    jobs = []
    monkeypatch.setattr(cli, "run", lambda job, _: jobs.append(job))
    for action in ("prepare", "batch", "capture", "finish", "finish-batch"):
        args = [action, "--model", "GFX100SII", "--tag", "外借一号"]
        if action in ("prepare", "capture"):
            args += ["--raf", "模板.RAF", "--origin", "web"]
        if action == "finish":
            args += ["--jpeg", "回图.jpg"]
        if action == "finish-batch":
            args += ["--jpeg-dir", "回图"]
        assert cli.main(args) == 0
        assert jobs[-1].tag == "外借一号" and jobs[-1].model == GFX100SII.name
        if action in ("prepare", "capture"):
            assert jobs[-1].origin == "web"
