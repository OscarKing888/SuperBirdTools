"""在指定外置卷上测试顺序吞吐、连拍式文件写入和随机读延迟。"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import math
import mmap
import os
from pathlib import Path
import random
from statistics import median
import struct
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from . import card_device as device

MIB = 1024**2
RANDOM_SIZE = 4096
PROTOCOL = 1


@dataclass(frozen=True)
class Plan:
    rounds: int = 3
    block_bytes: int = 4 * MIB
    segment_blocks: int = 64
    segments: int = 16
    files: int = 32
    file_blocks: int = 8
    random_reads: int = 2048

    @property
    def sequential_bytes(self):
        return self.block_bytes * self.segment_blocks * self.segments

    @property
    def burst_bytes(self):
        return self.block_bytes * self.files * self.file_blocks

    @property
    def total_bytes(self):
        return (self.sequential_bytes + self.burst_bytes) * self.rounds


def _stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _rate(size, ns):
    return size * 1000 / ns  # 以十进制 MB/s 计，测试文件尺寸则以 MiB 和 GiB 计。


def _p95_ms(ns):
    return sorted(ns)[math.ceil(len(ns) * 0.95) - 1] / 1e6


@contextmanager
def _owned_file(path):
    # 只删除本次独占创建的文件。不要递归清除目录或碰到其他应用新建的文件。
    file = device.create_file(path)
    try:
        yield file
    finally:
        try:
            identity = os.fstat(file.fileno())
        finally:
            file.close()
        if path.is_symlink() or not os.path.samestat(path.stat(), identity):
            raise OSError(f"临时文件已被替换，保留现场，{path}")
        path.unlink()


class _Workload:
    def __init__(self, stack: ExitStack, plan: Plan):
        self.plan = plan
        # 匿名映射提供 Windows 非缓冲 I/O 所需的页对齐。数据在计时前生成。
        def buffer(size):
            return stack.enter_context(mmap.mmap(-1, size))

        rng = random.Random(240)
        self.pool = [buffer(plan.block_bytes) for _ in range(32)]
        for block in self.pool:
            block[:] = rng.randbytes(plan.block_bytes)
        self.scratch = buffer(plan.block_bytes)
        self.scratch[:] = self.pool[0]
        self.small = buffer(RANDOM_SIZE)
        self.sync_modes = set()
        self.verified = 0

    def block(self, number):
        block = self.pool[number % len(self.pool)]
        struct.pack_into("<Q", block, 0, number)
        return block

    def write(self, file, number):
        if file.write(self.block(number)) != self.plan.block_bytes:
            raise OSError(f"写入不足一个数据块，{file.name}，块 {number}")

    def read(self, file, number):
        if file.readinto(self.scratch) != self.plan.block_bytes:
            raise OSError(f"读取不足一个数据块，{file.name}，块 {number}")

    def verify(self, file, first, count):
        # 另做完整回读比对，校验的 CPU 时间不进入测速。
        file.seek(0)
        for number in range(first, first + count):
            self.read(file, number)
            if bytearray(self.block(number)) != self.scratch:
                raise OSError(f"数据校验失败，{file.name}，块 {number}")
            self.verified += self.plan.block_bytes

    def sync(self, file):
        self.sync_modes.add(device.sync_file(file))

    def sequential(self, file, writing):
        plan = self.plan
        action = "write" if writing else "read"
        transfer = self.write if writing else self.read
        file.seek(0)
        block = 0
        for index in range(plan.rounds):
            durations = []
            start = last = perf_counter_ns()
            for segment in range(plan.segments):
                for _ in range(plan.segment_blocks):
                    transfer(file, block)
                    block += 1
                if writing and segment == plan.segments - 1:
                    self.sync(file)
                now = perf_counter_ns()
                durations.append(now - last)
                last = now
            elapsed = last - start
            speed = _rate(plan.sequential_bytes, elapsed)
            print(f"顺序{'写入' if writing else '读取'} {index + 1}，{speed:.1f} MB/s", flush=True)
            yield {f"{action}_ns": elapsed, f"{action}_segments_ns": durations}

    def random_read(self, file):
        plan = self.plan
        device.disable_readahead(file)
        rng = random.Random(413)
        offsets = rng.sample(range(plan.sequential_bytes * plan.rounds // RANDOM_SIZE),
                             plan.random_reads * plan.rounds)
        for i in range(plan.rounds):
            times = []
            for offset in offsets[i * plan.random_reads:(i + 1) * plan.random_reads]:
                start = perf_counter_ns()
                file.seek(offset * RANDOM_SIZE)
                if file.readinto(self.small) != RANDOM_SIZE:
                    raise OSError("4 KiB 随机读取不完整")
                times.append(perf_counter_ns() - start)
            yield times

    def burst(self, folder, index):
        plan = self.plan
        times = []
        start_block = (plan.sequential_bytes * plan.rounds + index * plan.burst_bytes) // plan.block_bytes
        with ExitStack() as files:
            opened = []
            for seq in range(plan.files):
                path = folder / f"burst-{index}-{seq}.bin"
                first = start_block + seq * plan.file_blocks
                start = perf_counter_ns()
                file = files.enter_context(_owned_file(path))
                for number in range(first, first + plan.file_blocks):
                    self.write(file, number)
                self.sync(file)
                times.append(perf_counter_ns() - start)
                opened.append((file, first))
            print(f"多文件写入 {index + 1}，{_rate(plan.burst_bytes, sum(times)):.1f} MB/s", flush=True)
            for file, first in opened:
                self.verify(file, first, plan.file_blocks)
        return times


def measure(root: Path, plan: Plan) -> dict:
    rows = [{} for _ in range(plan.rounds)]
    with ExitStack() as stack:
        workload = _Workload(stack, plan)
        folder = Path(tempfile.mkdtemp(prefix=".sbt-card-", dir=root))
        stack.callback(folder.rmdir)
        print(f"临时目录 {folder}", flush=True)
        with _owned_file(folder / "sequential.bin") as file:
            for writing in (True, False):
                for i, row in enumerate(workload.sequential(file, writing)):
                    rows[i].update(row)
            print("独立回读校验顺序文件", flush=True)
            workload.verify(file, 0, plan.rounds * plan.sequential_bytes // plan.block_bytes)
            for i, times in enumerate(workload.random_read(file)):
                rows[i]["random_ns"] = times
        for i in range(plan.rounds):
            rows[i]["burst_ns"] = workload.burst(folder, i)
    if workload.verified != plan.total_bytes:
        raise OSError("未完整校验全部测试数据")
    return {"rounds": rows, "verified_bytes": workload.verified, "sync": sorted(workload.sync_modes)}


def metrics(plan, row):
    return {
        "write": _rate(plan.sequential_bytes, row["write_ns"]),
        "read": _rate(plan.sequential_bytes, row["read_ns"]),
        "burst": _rate(plan.burst_bytes, sum(row["burst_ns"])),
        "burst_p95": _p95_ms(row["burst_ns"]),
        "random_iops": 1e9 * len(row["random_ns"]) / sum(row["random_ns"]),
        "random_p95": _p95_ms(row["random_ns"]),
        "slowest_write": _rate(plan.block_bytes * plan.segment_blocks, max(row["write_segments_ns"])),
    }


METRICS = {
    "write": "顺序写入 MB/s", "read": "顺序读取 MB/s", "burst": "多文件写入 MB/s",
    "burst_p95": "单文件写入 P95 ms", "random_iops": "4 KiB 随机读 IOPS",
    "random_p95": "4 KiB 随机读 P95 ms", "slowest_write": "轮内最慢 256 MiB 写入 MB/s",
}


def validate_target(card, expected, plan, reference=None):
    if not expected or expected != card.get("volume_id"):
        raise ValueError("卷标识不匹配，请重新运行 info 核实目标卡")
    if not card["writable"]:
        raise ValueError("卷为只读")
    if card["free_bytes"] < max(plan.sequential_bytes * plan.rounds, plan.burst_bytes) + 2**30:
        raise ValueError("可用空间不足，除测试文件外须至少保留 1 GiB")
    if str(card["filesystem"]).lower() in ("ms-dos fat32", "fat32", "ms-dos", "fat"):
        raise ValueError("当前文件系统不支持 12 GiB 单文件")
    for key in ("sector_bytes", "physical_sector_bytes"):
        if card.get(key) and RANDOM_SIZE % card[key]:
            raise ValueError("当前扇区尺寸不支持 4 KiB 测试")
    if reference and reference["card"]["volume_id"] == expected:
        raise ValueError("检测到与旧卡相同的卷标识，请核对换卡情况")


def run(root: Path, expected: str, output: Path, reference=None):
    plan = Plan()
    if reference is not None:
        summary(reference)
    card = device.inspect_volume(root)
    validate_target(card, expected, plan, reference)
    if output.suffix != ".json" or any(os.path.lexists(p) for p in (output, output.with_suffix(".md"))):
        raise ValueError("请指定新的 .json 文件名，已有结果不会被覆盖")
    if output.parent.resolve().is_relative_to(root) or output.parent.stat().st_dev == root.stat().st_dev:
        raise ValueError("报告目录必须位于测试卷以外")
    if not os.access(output.parent, os.W_OK):
        raise ValueError("报告目录不可写")
    print(f"{card['model']}，{root}，共写入 {plan.total_bytes / 2**30:g} GiB，请勿拔卡", flush=True)
    report = {"protocol": PROTOCOL, "plan": asdict(plan), "card": card, "started": _stamp()}
    report.update(measure(root, plan))
    report["finished"] = _stamp()
    with output.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    return report


def summary(report):
    plan = Plan(**report["plan"])
    if (report["protocol"] != PROTOCOL or plan != Plan() or report["plan"] != asdict(plan)
            or report["verified_bytes"] != plan.total_bytes
            or len(report["rounds"]) != plan.rounds):
        raise ValueError("测试方案不符或校验不完整")
    for row in report["rounds"]:
        for key in ("read_segments_ns", "write_segments_ns", "burst_ns", "random_ns"):
            if any(type(value) is not int or value <= 0 for value in row[key]):
                raise ValueError("记录中的耗时必须为正整数纳秒")
        for direction in ("read", "write"):
            segments = row[direction + "_segments_ns"]
            if len(segments) != plan.segments or sum(segments) != row[direction + "_ns"]:
                raise ValueError("分段数据不完整")
        if len(row["burst_ns"]) != plan.files or len(row["random_ns"]) != plan.random_reads:
            raise ValueError("延迟数据不完整")
    rows = [metrics(plan, row) for row in report["rounds"]]
    return rows, {key: median(row[key] for row in rows) for key in METRICS}


def table(old, new=None):
    rows, base = summary(old)
    entries = [("旧卡" if new is not None else "本次测试", old, rows, base)]
    text = ["# 存储卡实测", "", "数值取三轮中位数。延迟越低越好，其余指标越高越好。", ""]
    if new is not None:
        if old["card"]["volume_id"] == new["card"]["volume_id"]:
            raise ValueError("两份记录的卷标识相同，无法区分新旧卡")
        other, current = summary(new)
        entries.append(("新卡", new, other, current))
        environment = {
            "host": "主机", "os": "系统", "filesystem": "文件系统", "bus": "接口",
            "io_mode": "缓存策略", "reader": "读卡器", "reader_serial": "读卡器序列号",
            "usb_speed": "USB 速率", "usb_port": "USB 端口",
        }
        changed = [label for k, label in environment.items() if old["card"].get(k) != new["card"].get(k)]
        if old["sync"] != new["sync"]:
            changed.append("同步方式")
        if changed:
            text.extend(["**测试环境有差异** " + "、".join(changed), ""])
        text += ["| 指标 | 旧卡 | 新卡 | 新卡减旧卡 | 相对旧卡变化 |", "|---|---:|---:|---:|---:|"]
        for key, name in METRICS.items():
            a, b = base[key], current[key]
            text.append(f"| {name} | {a:.3f} | {b:.3f} | {b-a:+.3f} | {b/a-1:+.2%} |")
        text.append("")
    text += ["## 硬件与测试条件", "", "| 项目 | " + " | ".join(e[0] for e in entries) + " |",
             "|---|" + "---|" * len(entries)]
    fields = {
        "model": "系统识别型号", "capacity_bytes": "物理容量（字节）", "free_bytes": "可用空间（字节）",
        "filesystem": "文件系统", "sector_bytes": "逻辑扇区（字节）", "volume_label": "卷名",
        "volume_id": "卷标识", "bus": "接口", "reader": "读卡器", "reader_vid_pid": "USB 厂商与产品 ID",
        "reader_version": "读卡器版本", "usb_speed": "USB 速率类别", "usb_port": "USB 端口",
        "smart": "S.M.A.R.T.", "host": "主机处理器", "os": "系统",
    }
    for key, name in fields.items():
        values = [str(e[1]["card"][key]) if e[1]["card"].get(key) is not None else "未提供" for e in entries]
        text.append(f"| {name} | " + " | ".join(v.replace("|", "\\|").replace("\n", " ") for v in values) + " |")
    text += ["", "顺序测试连续读写各 12 GiB，每 4 GiB 计为一轮。多文件测试每轮写 32 个 32 MiB 文件，"
             "每个文件单独同步。随机读取每轮 2,048 次，队列深度为 1。", ""]
    for label, report, details, middle in entries:
        card = report["card"]
        text += [f"## {label}", "", report["started"],
                 f"{card['io_mode']}，{', '.join(report['sync'])}，回读校验 {report['verified_bytes']/2**30:g} GiB 通过。", "",
                 "| 指标 | 第 1 轮 | 第 2 轮 | 第 3 轮 | 中位数 |", "|---|---:|---:|---:|---:|"]
        for key, name in METRICS.items():
            values = " | ".join(f"{r[key]:.3f}" for r in [*details, middle])
            text.append(f"| {name} | {values} |")
        text.append("")
    return "\n".join(text)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("info", help="只读查询外置卷及读卡器")
    inspect.add_argument("root", type=Path)
    bench = actions.add_parser("run", help="独占创建临时文件，写入并校验 15 GiB")
    bench.add_argument("root", type=Path)
    bench.add_argument("--expect-id", required=True, help="info 返回的 volume_id")
    bench.add_argument("--out", type=Path, required=True, help="本机已有目录中的新 .json 路径")
    bench.add_argument("--reference", type=Path, help="旧卡 JSON，核对换卡并生成对比表")
    compare = actions.add_parser("compare", help="仅用已有记录重新对比")
    compare.add_argument("old", type=Path)
    compare.add_argument("new", type=Path)

    def load(path):
        return json.loads(path.read_text(encoding="utf-8"))

    args = parser.parse_args(argv)
    try:
        if args.action == "info":
            print(json.dumps(device.inspect_volume(args.root), ensure_ascii=False, indent=2))
        elif args.action == "compare":
            print(table(load(args.old), load(args.new)))
        else:
            baseline = load(args.reference) if args.reference else None
            result = run(args.root, args.expect_id, args.out, baseline)
            markdown = table(baseline, result) if baseline is not None else table(result)
            with args.out.with_suffix(".md").open("x", encoding="utf-8") as file:
                file.write(markdown)
            print(markdown)
    except KeyboardInterrupt:
        print("已中断测试，请检查临时文件清理情况", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"卡片测试失败，{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
