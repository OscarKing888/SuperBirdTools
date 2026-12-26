"""检查发布清单、源代码与冻结版默认卡，以及手动显影的写入边界。"""
from io import BytesIO
from pathlib import Path
import struct

import numpy as np
from PIL import Image
import pytest

from fuji_lut import bundled, chart, preview, raf, workflow
from fuji_lut.models import BODIES, GFX100II, XM5, XT50

ROOT = Path(__file__).resolve().parents[2]


def _real_chart(model):
    source = workflow.CHARTS / model / workflow.TARGET
    if not source.exists():
        pytest.skip(f"本机未提供 {model} 预制 RAF")
    return source


def test_real_raf_pairs_and_all_viewer_specs():
    assets = bundled.collect_fuji_charts(ROOT)
    assert {"X-M5", "X-T5", "X-T50", "GFX100 II", "GFX100S II"} <= BODIES.keys()
    expected = set()
    for model in BODIES:
        rel = f"fuji_lut/charts/{model}"
        expected.update((str(ROOT / rel / name), rel) for name in ("capture.json", "来源.txt"))
        source = ROOT / rel / workflow.TARGET
        if source.exists():
            expected.add((str(source), rel))
    assert set(assets) == expected
    for name in ("SuperViewer/SuperViewer_mac.spec", "SuperViewer/SuperViewer_win.spec",
                 "build_all_win_merged.spec"):
        assert "collect_fuji_charts(REPO_ROOT)" in (ROOT / name).read_text(encoding="utf-8")


def test_packaging_without_local_raf_or_with_one_card(tmp_path, monkeypatch):
    relative = "fuji_lut/charts/GFX100 II"
    folder = tmp_path / relative
    folder.mkdir(parents=True)
    for name in ("capture.json", "来源.txt", "我的照片.RAF"):
        (folder / name).touch()
    metadata = {(str(folder / name), relative) for name in ("capture.json", "来源.txt")}
    assert set(bundled.collect_fuji_charts(tmp_path)) == metadata
    calls = []
    monkeypatch.setattr(bundled, "_check_builtin", lambda path, model: calls.append((path, model)))
    source = folder / workflow.TARGET
    source.touch()
    assert set(bundled.collect_fuji_charts(tmp_path)) == metadata | {(str(source), relative)}
    assert calls == [(source, "GFX100 II")]


def test_packaging_rejects_lfs_stub_without_using_personal_charts(tmp_path):
    folder = tmp_path / "fuji_lut" / "charts" / next(iter(BODIES))
    folder.mkdir(parents=True)
    (folder / workflow.TARGET).write_text("version https://git-lfs.github.com/spec/v1\n")
    (folder / "capture.json").write_bytes((workflow.CHARTS / folder.name / "capture.json").read_bytes())
    with pytest.raises(RuntimeError, match="内置色卡校验失败"):
        bundled.collect_fuji_charts(tmp_path)


@pytest.mark.parametrize("model,iso,bits", [
    ("X-T5", 125, 14), ("X-M5", 640, 14), ("X-T50", 125, 14),
    ("GFX100 II", 80, 16), ("GFX100S II", 100, 16),
])
def test_builtin_preview_matches_its_chart(model, iso, bits):
    source = _real_chart(model)
    check = bundled._check_builtin(source, model)
    assert check["dynamic_range"] == 100 and check["bits"] == bits
    assert check["preview"] == check["thumbnail"] == "ok"
    data, record = workflow.load_target(source)
    start, size = struct.unpack_from(">II", data, 84)
    with Image.open(BytesIO(data[start:start + size])) as image:
        assert image.size == BODIES[model].preview_size
        assert image.getexif().get_ifd(0x8769)[0x8827] == iso
        # 用独立的 EXIF 读取器确认 IFD1 仍能定位缩略图。
        entries = image.getexif().get_ifd(-1)
        offset = start + 12 + entries[513]
        with Image.open(BytesIO(data[offset:offset + entries[514]])) as thumbnail:
            assert thumbnail.size == (160, 120)
            thumbnail.load()
        reference, order = chart.targets(record["seed"])
        # 确认预览也是本批色块，防止把样片照片或其他批次的预览放进安装包。
        delta = np.abs(chart.read_cells(np.asarray(image), order) - 255 * reference)
        assert np.percentile(delta.max(axis=1), 95) < 3


@pytest.mark.parametrize("body", [XM5, GFX100II])
def test_replacing_both_previews_preserves_raw_and_moves_offsets(body):
    data, record = workflow.load_target(_real_chart(body.name))
    copy = bytearray(data)
    seed = record["seed"] ^ 123
    preview.replace_previews(copy, seed, body)
    before, after = raf.parse(data), raf.parse(copy)
    assert np.array_equal(before.strip(data), after.strip(copy))
    assert struct.unpack_from(">I", copy, 100)[0] % 512 == 0
    start, size = struct.unpack_from(">II", copy, 84)
    jpeg = copy[start:start + size]
    with Image.open(BytesIO(jpeg)) as image:
        assert image.getexif().get_ifd(0x927C)[0x1403] == 100
        bundled._check_previews(image, jpeg, seed, body)
        with pytest.raises(ValueError, match="内嵌预览"):
            bundled._check_previews(image, jpeg, record["seed"], body)


def test_rejects_wrong_thumbnail_even_if_preview_matches():
    data, record = workflow.load_target(_real_chart(XT50.name))
    start, size = struct.unpack_from(">II", data, 84)
    jpeg = bytearray(data[start:start + size])
    with Image.open(BytesIO(jpeg)) as image:
        entries = image.getexif().get_ifd(-1)
        offset = 12 + entries[513]
        blank = BytesIO()
        Image.new("RGB", (160, 120)).save(blank, "JPEG")
        jpeg[offset:offset + entries[514]] = blank.getvalue().ljust(entries[514], b"\0")
        with pytest.raises(ValueError, match="缩略图"):
            bundled._check_previews(image, jpeg, record["seed"], XT50)


@pytest.mark.parametrize("mode, tag", [(0, 0x140B), (1, 0x1403)])
def test_packaging_rejects_dr200_after_digest_check(monkeypatch, mode, tag):
    note = (b"FUJIFILM" + struct.pack("<IH", 12, 2)
            + struct.pack("<HHII", 0x1402, 3, 1, mode)
            + struct.pack("<HHII", tag, 3, 1, 200) + bytes(4))
    exif = Image.Exif()
    exif[0x0110] = XT50.name
    exif[0x8769] = {0x927C: note}
    jpeg = BytesIO()
    Image.new("RGB", (2, 2)).save(jpeg, "JPEG", exif=exif)
    preview = jpeg.getvalue()
    data = bytes(84) + struct.pack(">II", 92, len(preview)) + preview
    monkeypatch.setattr(bundled, "load_target", lambda _: (data, {"model": XT50.name}))
    with pytest.raises(ValueError, match="DR100"):
        bundled._check_builtin(workflow.CHARTS / XT50.name / workflow.TARGET, XT50.name)


def test_personal_chart_preferred_only_as_a_pair(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow, "ROOT", tmp_path / "用户")
    model = XM5.name
    builtin = workflow.CHARTS / model / workflow.TARGET
    assert workflow.default_chart(model) == builtin
    assert not workflow.ROOT.exists()
    personal = workflow.ROOT / model / workflow.TARGET
    personal.parent.mkdir(parents=True)
    personal.touch()
    assert workflow.default_chart(model) == builtin
    personal.with_name("capture.json").touch()
    assert workflow.default_chart(model) == personal


def test_manual_watch_uses_writable_copy_and_keeps_builtins_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow, "ROOT", tmp_path / "个人库")
    source = _real_chart(XM5.name)
    assert workflow.default_chart(XM5.name) == source
    original = {f.name: f.stat().st_mtime_ns for f in source.parent.iterdir()}
    steps = []
    job = workflow.Job("watch", source, output=tmp_path / "保存", model=XM5.name)
    with pytest.raises(InterruptedError):
        workflow.run(job, lambda *_: None, lambda: bool(steps), on_step=steps.append)
    copy = Path(steps[0].message)
    assert steps[0].status == "chart" and copy.is_relative_to(job.output)
    assert workflow.load_target(copy)[1] == workflow.load_target(source)[1]
    assert {f.name: f.stat().st_mtime_ns for f in source.parent.iterdir()} == original


def test_source_tags_for_builtins_and_exact_old_personal_copies(tmp_path):
    import json
    for body, code in (("X-T50", "PB02"), ("X-T5", "PX6124"), ("X-M5", "PX7747"),
                       ("GFX100 II", "PB10"), ("GFX100S II", "PB23")):
        folder = workflow.CHARTS / body
        original = workflow.manifest(folder / workflow.TARGET)
        assert original["chart_tag"] == "网卡-" + code
        assert original["chart_source"] in (folder / "来源.txt").read_text(encoding="utf-8")
        old = {k: v for k, v in original.items() if k not in ("chart_tag", "chart_source")}
        meta = tmp_path / "capture.json"
        meta.write_text(json.dumps(old), encoding="utf-8")
        assert workflow.manifest(tmp_path / workflow.TARGET) == original
        assert json.loads(meta.read_text(encoding="utf-8")) == old
        old["chart_sha256"] = "1" * 64
        meta.write_text(json.dumps(old), encoding="utf-8")
        assert "chart_tag" not in workflow.manifest(tmp_path / workflow.TARGET)
