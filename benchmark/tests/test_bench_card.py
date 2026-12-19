"""只对 pytest 临时目录执行小规模 I/O，禁止接触用户存储卡。"""

from dataclasses import asdict
import json
from pathlib import PureWindowsPath
import sys

import pytest

from benchmark import bench_card as bench
from benchmark import card_device


def test_reader_follows_disk_instead_of_usb_device_order():
    tree = [{"_name": "Hub  ", "_items": [
        {"_name": "Other reader", "Media": [{"bsd_name": "disk3"}]},
        {"_name": "Reader", "location_id": "0x02220000 / 8",
         "Media": [{"bsd_name": "disk4"}], "serial_num": "bridge"},
    ]}]
    info = card_device._usb_reader(tree, "disk4")
    assert info["reader"] == "Reader" and info["usb_port"] == "0x02220000"
    assert info["usb_path"] == "Hub"
    assert info["reader_serial"] == "bridge"
    assert not card_device._usb_reader(tree, "disk5")


def test_never_creates_missing_mount(tmp_path):
    root = tmp_path / "未挂载"
    with pytest.raises(ValueError):
        card_device.inspect_volume(root)
    assert not root.exists()
    with pytest.raises(ValueError):
        card_device.inspect_volume(tmp_path)


def _card():
    return dict(volume_id="new", free_bytes=64 * 2**30, writable=True, filesystem="ExFAT",
                sector_bytes=512, model="卡片", capacity_bytes=240_000_000_000,
                bus="USB", io_mode="test")


@pytest.mark.parametrize("changes", [
    {"volume_id": "wrong"}, {"volume_id": None}, {"writable": False}, {"sector_bytes": 8192},
    {"free_bytes": 12 * 2**30}, {"filesystem": "FAT32"},
])
def test_run_rejects_unsafe_targets_before_writing(tmp_path, monkeypatch, changes):
    monkeypatch.setattr(card_device, "inspect_volume", lambda _: _card() | changes)
    monkeypatch.setattr(bench, "measure", lambda *_: pytest.fail("不应测速"))
    with pytest.raises(ValueError):
        bench.run(tmp_path, "new", tmp_path / "result.json")
    assert not list(tmp_path.iterdir())


def test_rejects_same_card():
    card = _card()
    plan = bench.Plan()
    bench.validate_target(card, "new", plan)
    with pytest.raises(ValueError, match="相同"):
        bench.validate_target(card, "new", plan, {"card": card})


def test_rejects_report_on_target_and_existing_files(tmp_path, monkeypatch):
    monkeypatch.setattr(card_device, "inspect_volume", lambda _: _card())
    monkeypatch.setattr(bench, "measure", lambda *_: pytest.fail("不应测速"))
    target = tmp_path / "result.json"
    with pytest.raises(ValueError, match="测试卷以外"):
        bench.run(tmp_path, "new", target)
    for suffix in (".json", ".md"):
        keep = target.with_suffix(suffix)
        keep.write_bytes(b"original")
        with pytest.raises(ValueError, match="不会被覆盖"):
            bench.run(tmp_path, "new", target)
        assert keep.read_bytes() == b"original"
        keep.unlink()


@pytest.fixture
def small():
    return bench.Plan(rounds=2, block_bytes=8192, segment_blocks=4, segments=2,
                      files=3, file_blocks=2, random_reads=8)


@pytest.fixture
def ordinary_files(monkeypatch):
    monkeypatch.setattr(card_device, "create_file", lambda path: path.open("x+b", buffering=0))
    monkeypatch.setattr(card_device, "sync_file", lambda _: "test")
    monkeypatch.setattr(card_device, "disable_readahead", lambda _: None)


def test_short_measurement_preserves_neighbors(tmp_path, small, ordinary_files):
    original = tmp_path / "旧卡照片.ARW"
    original.write_bytes(b"untouched")
    result = bench.measure(tmp_path, small)
    assert result["verified_bytes"] == small.total_bytes
    assert result["sync"] == ["test"]
    assert list(tmp_path.iterdir()) == [original] and original.read_bytes() == b"untouched"
    for row in result["rounds"]:
        assert len(row["random_ns"]) == small.random_reads
        assert sum(row["write_segments_ns"]) == row["write_ns"]
        assert sum(row["read_segments_ns"]) == row["read_ns"]
        assert len(row["burst_ns"]) == small.files
        assert all(value > 0 for value in bench.metrics(small, row).values())


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="依赖平台非缓冲 I/O")
def test_native_uncached_files(tmp_path, small):
    assert bench.measure(tmp_path, small)["verified_bytes"] == small.total_bytes
    assert not list(tmp_path.iterdir())


def test_existing_filename_never_removed(tmp_path, ordinary_files):
    existing = tmp_path / "sequential.bin"
    existing.write_bytes(b"original")
    with pytest.raises(FileExistsError), bench._owned_file(existing):
        pytest.fail("禁止覆盖现有文件")
    assert existing.read_bytes() == b"original"


def test_detects_corruption_and_cleans_up(tmp_path, small, ordinary_files, monkeypatch):
    verify = bench._Workload.verify

    def corrupt(self, file, first, count):
        file.seek(0)
        file.write(b"broken")
        return verify(self, file, first, count)

    monkeypatch.setattr(bench._Workload, "verify", corrupt)
    with pytest.raises(OSError, match="数据校验失败"):
        bench.measure(tmp_path, small)
    assert not list(tmp_path.iterdir())


def test_interrupt_during_burst_closes_all_handles(tmp_path, small, ordinary_files, monkeypatch):
    def interrupt(file):
        if "burst-0-1" in str(file.name):
            raise KeyboardInterrupt
        return "test"

    monkeypatch.setattr(card_device, "sync_file", interrupt)
    with pytest.raises(KeyboardInterrupt):
        bench.measure(tmp_path, small)
    assert not list(tmp_path.iterdir())


def _record(name, ns):
    plan = bench.Plan()
    rows = []
    for scale in (2, 1, 3):
        elapsed = ns * scale
        rows.append({
            "read_ns": elapsed * plan.segments, "write_ns": elapsed * plan.segments,
            "read_segments_ns": [elapsed] * plan.segments, "write_segments_ns": [elapsed] * plan.segments,
            "burst_ns": [elapsed] * plan.files, "random_ns": [elapsed] * plan.random_reads,
        })
    return {
        "protocol": bench.PROTOCOL, "plan": asdict(plan), "rounds": rows,
        "verified_bytes": plan.total_bytes, "card": _card() | {"volume_id": name},
        "sync": ["fsync"], "started": "2026-01-01T01:02:03+08:00",
    }


def test_median_p95_megabytes_and_percentages():
    old = _record("old", 10**8)
    new = _record("new", 5 * 10**7)
    rows, medians = bench.summary(old)
    assert medians["write"] == pytest.approx(1342.17728)
    assert medians["read"] == rows[0]["read"]
    assert medians["random_p95"] == 200
    assert bench._p95_ms([j * 10**6 for j in reversed(range(1, 33))]) == 31
    assert "本次测试" in bench.table(old)
    new["card"].update(usb_port="123", reader="绿联")
    result = bench.table(old, new)
    assert "+100.00%" in result and "-50.00%" in result
    assert "USB 端口" in result and "读卡器" in result and "绿联" in result
    with pytest.raises(ValueError, match="标识相同"):
        bench.table(old, old)


@pytest.mark.parametrize("key", ["read_segments_ns", "burst_ns", "random_ns"])
def test_incomplete_or_invalid_measurements_do_not_compare(key):
    record = _record("old", 1000)
    record["rounds"][0][key][0] = 0
    with pytest.raises(ValueError):
        bench.summary(record)
    record["rounds"][0][key].pop(0)
    with pytest.raises(ValueError):
        bench.summary(record)


def test_compare_cli_uses_only_saved_data(tmp_path, capsys):
    files = []
    for name in ["旧卡", "新卡"]:
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(_record(name, 1000)), encoding="utf-8")
        files.append(str(path))
    assert bench.main(["compare", *files]) == 0
    assert "+0.00%" in capsys.readouterr().out
    assert bench.main(["compare", files[0], files[0]]) == 1


def test_windows_drive_letter_filter_and_unicode(monkeypatch):
    def fake_query(*args):
        assert "Get-Partition -DriveLetter 'E'" in args[-1]
        return '{"volume_label": "相机卡"}'.encode("utf-8-sig")

    monkeypatch.setattr(card_device, "_query", fake_query)
    assert card_device._windows_volume(PureWindowsPath("E:/"))["volume_label"] == "相机卡"
    with pytest.raises(ValueError):
        card_device._windows_volume(PureWindowsPath("E:/相片"))


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 文件句柄独占，不允许重命名")
def test_replaced_file_is_not_deleted(tmp_path, ordinary_files):
    path = tmp_path / "replaced.bin"
    with pytest.raises(OSError, match="已被替换"):
        with bench._owned_file(path):
            path.rename(tmp_path / "original.bin")
            path.write_bytes(b"keep replacement")
    assert path.read_bytes() == b"keep replacement"


def test_mac_rejects_internal_disk_and_misdirected_mount(tmp_path, monkeypatch):
    import plistlib

    for mounted, internal in ((str(tmp_path), True), ("/", False)):
        data = {"MountPoint": mounted, "Internal": internal}
        monkeypatch.setattr(card_device, "_query", lambda *_: plistlib.dumps(data))
        with pytest.raises(ValueError, match="外置卷"):
            card_device._mac_volume(tmp_path)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 专用 fcntl")
def test_mac_disabling_cache_failure_and_sync_fallback(tmp_path, monkeypatch):
    import errno
    import fcntl

    def fail(*args):
        raise OSError(errno.ENOTSUP, "unsupported")

    path = tmp_path / "sbt.bin"
    monkeypatch.setattr(fcntl, "fcntl", fail)
    with pytest.raises(OSError, match="unsupported"):
        card_device.create_file(path)
    assert not path.exists()
    with path.open("xb") as file:
        assert card_device.sync_file(file) == "fsync"

        def disk_failure(*args):
            raise OSError(errno.EIO, "disk failure")

        monkeypatch.setattr(fcntl, "fcntl", disk_failure)
        with pytest.raises(OSError, match="disk failure"):
            card_device.sync_file(file)
