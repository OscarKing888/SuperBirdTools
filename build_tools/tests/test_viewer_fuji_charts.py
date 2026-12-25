"""检查发布清单、源代码与冻结版默认卡，以及手动显影的写入边界。"""
from io import BytesIO
from pathlib import Path
import struct

import numpy as np
from PIL import Image
import pytest

from fuji_lut import bundled, chart, workflow
from fuji_lut.models import BODIES, XM5, XT50

ROOT = Path(__file__).resolve().parents[2]


def test_real_raf_pairs_and_all_viewer_specs():
    assets = bundled.collect_fuji_charts(ROOT)
    assert {"X-M5", "X-T5", "X-T50"} <= BODIES.keys()
    assert len(assets) == 3 * len(BODIES)
    for model in BODIES:
        rel = f"fuji_lut/charts/{model}"
        assert {Path(src).name for src, dest in assets if dest == rel} == {
            workflow.TARGET, "capture.json", "来源.txt"}
        assert all(Path(src).parent == ROOT / dest for src, dest in assets if dest == rel)
    for name in ("SuperViewer/SuperViewer_mac.spec", "SuperViewer/SuperViewer_win.spec",
                 "build_all_win_merged.spec"):
        assert "collect_fuji_charts(REPO_ROOT)" in (ROOT / name).read_text(encoding="utf-8")


def test_packaging_rejects_lfs_stub_without_using_personal_charts(tmp_path):
    folder = tmp_path / "fuji_lut" / "charts" / next(iter(BODIES))
    folder.mkdir(parents=True)
    (folder / workflow.TARGET).write_text("version https://git-lfs.github.com/spec/v1\n")
    (folder / "capture.json").write_bytes((workflow.CHARTS / folder.name / "capture.json").read_bytes())
    with pytest.raises(RuntimeError, match="Git LFS"):
        bundled.collect_fuji_charts(tmp_path)


def test_xt50_builtin_preview_matches_its_chart():
    source = workflow.CHARTS / XT50.name / workflow.TARGET
    assert bundled._check_builtin(source, XT50.name)["dynamic_range"] == 100
    data, record = workflow.load_target(source)
    start, size = struct.unpack_from(">II", data, 84)
    with Image.open(BytesIO(data[start:start + size])) as image:
        assert image.size == (4416, 2944)
        assert image.getexif().get_ifd(0x8769)[0x8827] == 125
        reference, order = chart.targets(record["seed"])
        # 确认预览也是本批色块，防止把样片照片或其他批次的预览放进安装包。
        delta = np.abs(chart.read_cells(np.asarray(image), order) - 255 * reference)
        assert np.percentile(delta.max(axis=1), 95) < 3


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
    source = workflow.default_chart(XM5.name)
    original = {f.name: f.stat().st_mtime_ns for f in source.parent.iterdir()}
    steps = []
    job = workflow.Job("watch", source, output=tmp_path / "保存", model=XM5.name)
    with pytest.raises(InterruptedError):
        workflow.run(job, lambda *_: None, lambda: bool(steps), on_step=steps.append)
    copy = Path(steps[0].message)
    assert steps[0].status == "chart" and copy.is_relative_to(job.output)
    assert workflow.load_target(copy)[1] == workflow.load_target(source)[1]
    assert {f.name: f.stat().st_mtime_ns for f in source.parent.iterdir()} == original
