"""检查发布清单、源代码与冻结版默认卡，以及手动显影的写入边界。"""
from pathlib import Path

import pytest

from fuji_lut import bundled, workflow
from fuji_lut.models import BODIES, XM5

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
