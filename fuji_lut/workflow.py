"""窗口和 CLI 共用同一个采集流程。会话独立，离线自检永远不写个人库。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import secrets
from tempfile import mkdtemp

import numpy as np
from PIL import Image

from . import camera, chart, raf, tags
from .models import BODIES, XM5, XT5, check_model, lacks_reala

ROOT = Path.home() / "Pictures" / "SuperViewer" / "FujiLUT"
TARGET = tags.TARGET
CHARTS = Path(__file__).resolve().parent / "charts"
DEFAULT = "REALA ACE"


def default_chart(model):
    """保留成对的个人色卡，缺失时直接读取源码或应用内的只读资源。"""
    personal = ROOT / model / TARGET
    if personal.is_file() and personal.with_name("capture.json").is_file():
        return personal
    return CHARTS / model / TARGET


def is_builtin(source):
    return source is not None and source.resolve().is_relative_to(CHARTS.resolve())


# 兼容旧脚本导入的路径常量。新任务按所选机型即时解析个人或内置色卡。
READY = default_chart(XM5.name)
XT5_READY = default_chart(XT5.name)


@dataclass(frozen=True)
class Job:
    action: str
    source: Path | None = None
    jpeg: Path | None = None
    output: Path = ROOT
    film: str = DEFAULT
    install: bool = False
    model: str | None = None
    resume: bool = True
    firmware: str = ""
    tag: str = ""
    origin: str = "other"
    expected_sha: str = ""


def _json(path, record):
    with path.open("x", encoding="utf-8") as out:
        json.dump(record, out, ensure_ascii=False, indent=2, allow_nan=False)


def _read(path, maximum):
    if not path or not path.is_file():
        raise ValueError(f"找不到文件，请重新选择。{path or ''}")
    if path.stat().st_size > maximum:
        raise ValueError(f"文件过大，请检查 {path.name}。")
    return path.read_bytes()


def prepare(source, folder, progress, expected=None, *, origin="other", tag=""):
    template = _read(source, raf.MAX_RAF)
    model = raf.parse(template).body.name
    check_model(expected, model)
    seed = secrets.randbits(32)
    data, metrics = raf.build_chart(template, seed, progress)
    progress(47, f"输入校准通过，P95 误差 {metrics['p95']:.2f} 级")
    record = dict(layout=1, seed=seed, model=model, calibration=metrics,
                  source_sha256=sha256(template).hexdigest(), chart_sha256=sha256(data).hexdigest())
    record = tags.mark_template(record, origin, tag)
    with (folder / TARGET).open("xb") as out:
        out.write(data)
    _json(folder / "capture.json", record)
    return data, record


def manifest(source):
    return tags.read_manifest(source.with_name("capture.json"),
                              {model: CHARTS / model / "capture.json" for model in BODIES})


def load_target(source):
    if not source or source.name != TARGET:
        raise ValueError(f"请选择准备色卡步骤生成的 {TARGET}。")
    if not source.is_file() and is_builtin(source):
        raise ValueError(f"未找到 {source.parent.name} 预制色卡，请指定配有 capture.json 的 {TARGET}，"
                         "或用该机型的未压缩 RAF 制卡。")
    record = manifest(source)
    data = _read(source, raf.MAX_RAF)
    if (not isinstance(record, dict) or record.get("layout") != 1 or record.get("model") not in BODIES
            or not isinstance(record.get("seed"), int) or not 0 <= record["seed"] < 2 ** 32
            or sha256(data).hexdigest() != record.get("chart_sha256")):
        raise ValueError("色卡校验失败，请使用同一批次的 RAF 和 capture.json。")
    check_model(record["model"], raf.parse(data).body.name)
    return data, record


def _demo(seed, model=XM5.name):
    """离线 JPEG 往返，使用已知的非对称测试色变，以检出红蓝轴颠倒。"""
    rgb, order = chart.targets(seed)
    demo = rgb @ np.array([[.9, .03, .07], [.08, .96, .01], [.02, .01, .92]])
    tiles = np.rint(demo[order].reshape(chart.ROWS, chart.COLS, 3) * 255).astype(np.uint8)
    with BytesIO() as buf:
        Image.fromarray(tiles).resize(BODIES[model].size, Image.Resampling.NEAREST).save(
            buf, format="JPEG", quality=97, subsampling=1)
        buf.seek(0)
        with chart.open_return(buf, model) as im:
            return np.asarray(im)


def _finish(folder, record, film, response, mode, info, progress, check):
    check()
    if not response.startswith(b"\xff\xd8"):
        raise ValueError("未收到 JPEG，请检查机身显影的文件格式。")
    model = record["model"]
    meta = dict(mode=mode, film=film, chart=record, jpeg_sha256=sha256(response).hexdigest(),
                batch_tag=tags.batch_tag(record), chart_tag=record.get("chart_tag", ""))
    if info:
        meta["camera"] = info
    (folder / "returned.jpg").write_bytes(response)
    _json(folder / "response.json", meta)
    progress(82, "核对回传 JPEG 的机型、尺寸、sRGB 和实际胶片模式")
    pixels = chart.read_return(response, film, model)
    progress(88, "读取色块，校验灰阶与 SuperViewer RGB16 三线性插值")
    path, stats = chart.measure(pixels, record["seed"], folder, tags.cube_stem(record, film), check)
    meta.update(metrics=stats, cube_sha256=sha256(path.read_bytes()).hexdigest())
    _json(folder / "report.json", meta)
    return path, stats


def _install(path):
    from app_common.photo_edit.local_luts import import_local_lut
    key = import_local_lut(path)
    receipt = path.with_name("lut-id.txt")
    if not receipt.exists():
        receipt.write_text(key, encoding="ascii")
    return key


def run(job, notify, stopped=lambda: False, on_folder=None, *, on_step=None):
    last = None

    def check():
        if stopped():
            raise InterruptedError("任务已取消。已完成的色卡或回传文件保留在任务目录。")

    def progress(percent, text):
        nonlocal last
        check()
        if text != last:
            notify(percent, text)
            last = text

    action = job.action
    if job.tag:
        job = replace(job, tag=tags.normalize(job.tag))
    if action == "probe":
        progress(15, "检查 USB RAW 连接，不传输照片")
        with camera.camera() as (_, info):
            progress(100, f"已识别 {info['model']} · 固件 {info['firmware']} · USB RAW 可用")
            if lacks_reala(info):
                progress(100, "这台 X-T5 固件低于 4.00，无法采集 REALA ACE，其余 19 种可采集。")
        return info
    if action in ("batch", "finish-batch", "watch"):
        from .batch import collect
        return collect(job, progress, check, on_folder, on_step)
    if action not in ("prepare", "capture", "finish", "selftest") or job.film not in chart.FILMS:
        raise ValueError("未知任务或胶片模式。")
    if action != "selftest" and not job.source:
        raise ValueError("请先选择色卡或未压缩 RAF。")
    check()
    job.output.mkdir(parents=True, exist_ok=True)
    prefix = datetime.now().strftime("%Y%m%d-%H%M%S-") + action + "-"
    if job.tag and action != "selftest":
        prefix += job.tag + "-"
    folder = Path(mkdtemp(dir=job.output, prefix=prefix))
    if on_folder is not None:
        on_folder(folder)
    progress(3, f"本次目录  {folder}")
    test = action == "selftest"
    if test:
        seed = 3301
        meta = {"mode": "offline-test", "seed": seed}
        name = "TEST-ONLY-33"
        progress(35, "离线自检 · 使用合成 JPEG，不连接相机、不写入个人库")
        pixels = _demo(seed, job.model or XM5.name)
        path, stats = chart.measure(pixels, seed, folder, name, check)
        meta.update(metrics=stats, cube_sha256=sha256(path.read_bytes()).hexdigest())
        _json(folder / "report.json", meta)
    else:
        if action == "prepare" or (action == "capture" and job.source.name != TARGET):
            data, record = prepare(job.source, folder, progress, job.model, origin=job.origin, tag=job.tag)
            tags.remember(job.output, folder / TARGET, record, False)
            progress(48, f"色卡已保存  {folder / TARGET}")
            if action == "prepare":
                progress(100, "准备完成，可通过 USB 采集或用 X RAW STUDIO 显影。")
                return folder / TARGET
        else:
            progress(12, "检查色卡版本、机型与 SHA-256")
            data, record = load_target(job.source)
            record = tags.with_batch(record, job.tag, job.expected_sha)
            check_model(job.model, record["model"])
            tags.remember(job.output, job.source, record, is_builtin(job.source))
        model = record["model"]
        if tags.label(record):
            progress(50, f"{model} · {tags.label(record)}")
        info = None
        if action == "capture":
            progress(51, f"连接 {model} · USB RAW 转换")
            with camera.camera() as (ptp, info):
                check_model(model, info["model"])
                if job.film == DEFAULT and lacks_reala(info):
                    raise ValueError("X-T5 的 REALA ACE 需要 4.00 或以上固件。")
                response = camera.convert(ptp, data, job.film, progress, model=model)
        else:
            response = _read(job.jpeg, chart.MAX_JPEG)
        del data
        path, stats = _finish(folder, record, job.film, response, action, info, progress, check)
    notify(96, f"留出色块最大通道误差（0–255）  中位 {stats['median']:.2f}    P95 {stats['p95']:.2f}")
    notify(98, f"色表已保存  {path}")
    if job.install and not test:
        check()
        _install(path)
        notify(100, f"已加入 SuperViewer 个人库 · 本地 · {path.stem}")
    else:
        notify(100, "离线自检通过，仅生成 TEST-ONLY 测试表。" if test else "采集完成，可在调色页导入 .cube。")
    return path
