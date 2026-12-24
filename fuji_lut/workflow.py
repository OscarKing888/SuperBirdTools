"""窗口和 CLI 共用同一个采集流程。会话独立，离线自检永远不写个人库。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import secrets
from tempfile import mkdtemp

import numpy as np
from PIL import Image

from . import camera, chart, raf

ROOT = Path.home() / "Pictures" / "SuperViewer" / "FujiLUT"
TARGET = "SBT00001.RAF"
READY = ROOT / "X-M5" / TARGET
DEFAULT = "REALA ACE"


@dataclass(frozen=True)
class Job:
    action: str
    source: Path | None = None
    jpeg: Path | None = None
    output: Path = ROOT
    film: str = DEFAULT
    install: bool = False


def _json(path, record):
    with path.open("x", encoding="utf-8") as out:
        json.dump(record, out, ensure_ascii=False, indent=2, allow_nan=False)


def _read(path, maximum):
    if not path or not path.is_file():
        raise ValueError(f"找不到文件，请重新选择。{path or ''}")
    if path.stat().st_size > maximum:
        raise ValueError(f"文件过大，请检查 {path.name}。")
    return path.read_bytes()


def prepare(source, folder, progress):
    template = _read(source, raf.MAX_RAF)
    seed = secrets.randbits(32)
    data, metrics = raf.build_chart(template, seed, progress)
    progress(47, f"输入校准通过，P95 误差 {metrics['p95']:.2f} 级")
    record = dict(layout=1, seed=seed, model="X-M5", calibration=metrics,
                  source_sha256=sha256(template).hexdigest(), chart_sha256=sha256(data).hexdigest())
    with (folder / TARGET).open("xb") as out:
        out.write(data)
    _json(folder / "capture.json", record)
    return data, record


def load_target(source):
    if not source or source.name != TARGET:
        raise ValueError(f"请选择准备色卡步骤生成的 {TARGET}。")
    path = source.with_name("capture.json")
    record = json.loads(_read(path, 64 * 1024))
    data = _read(source, raf.MAX_RAF)
    if (not isinstance(record, dict) or record.get("layout") != 1 or record.get("model") != "X-M5"
            or not isinstance(record.get("seed"), int) or not 0 <= record["seed"] < 2 ** 32
            or sha256(data).hexdigest() != record.get("chart_sha256")):
        raise ValueError("色卡校验失败，请使用同一批次的 RAF 和 capture.json。")
    raf.parse(data)
    return data, record


def _demo(seed):
    """离线 JPEG 往返，使用已知的非对称测试色变，以检出红蓝轴颠倒。"""
    rgb, order = chart.targets(seed)
    demo = rgb @ np.array([[.9, .03, .07], [.08, .96, .01], [.02, .01, .92]])
    tiles = np.rint(demo[order].reshape(chart.ROWS, chart.COLS, 3) * 255).astype(np.uint8)
    with BytesIO() as buf:
        Image.fromarray(tiles).resize((6240, 4160), Image.Resampling.NEAREST).save(
            buf, format="JPEG", quality=97, subsampling=1)
        buf.seek(0)
        with Image.open(buf) as im:
            return np.asarray(im)


def run(job, notify, stopped=lambda: False, on_folder=None):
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
    if action == "probe":
        progress(15, "检查 USB RAW 连接，不传输照片")
        with camera.camera() as (_, info):
            progress(100, f"已识别 {info['model']} · 固件 {info['firmware']} · USB RAW 可用")
        return None
    if action not in ("prepare", "capture", "finish", "selftest") or job.film not in chart.FILMS:
        raise ValueError("未知任务或胶片模式。")
    if action != "selftest" and not job.source:
        raise ValueError("请先选择色卡或 X-M5 未压缩 RAF。")
    check()
    job.output.mkdir(parents=True, exist_ok=True)
    prefix = datetime.now().strftime("%Y%m%d-%H%M%S-") + action + "-"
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
        pixels = _demo(seed)
    else:
        if action == "prepare" or (action == "capture" and job.source.name != TARGET):
            data, record = prepare(job.source, folder, progress)
            progress(48, f"色卡已保存  {folder / TARGET}")
            if action == "prepare":
                progress(100, "准备完成，可通过 USB 采集或用 X RAW STUDIO 显影。")
                return folder / TARGET
        else:
            progress(12, "检查色卡版本、机型与 SHA-256")
            data, record = load_target(job.source)
        seed = record["seed"]
        meta = dict(mode=action, film=job.film, chart=record)
        name = f"X-M5 {job.film} sRGB 33"
        if action == "capture":
            progress(51, "连接 X-M5 · USB RAW 转换")
            with camera.camera() as (ptp, info):
                meta["camera"] = info
                response = camera.convert(ptp, data, job.film, progress)
        else:
            response = _read(job.jpeg, 64 << 20)
        del data
        check()
        if not response.startswith(b"\xff\xd8"):
            raise ValueError("未收到 JPEG，请检查机身显影的文件格式。")
        (folder / "returned.jpg").write_bytes(response)
        meta["jpeg_sha256"] = sha256(response).hexdigest()
        _json(folder / "response.json", meta)
        progress(82, "核对回传 JPEG 的机型、尺寸、sRGB 和实际胶片模式")
        pixels = chart.read_return(response, job.film)

    progress(88, "读取色块，校验灰阶与 SuperViewer RGB16 三线性插值")
    path, stats = chart.measure(pixels, seed, folder, name, check)
    meta.update(metrics=stats, cube_sha256=sha256(path.read_bytes()).hexdigest())
    _json(folder / "report.json", meta)
    notify(96, f"留出色块最大通道误差（0–255）  中位 {stats['median']:.2f}    P95 {stats['p95']:.2f}")
    notify(98, f"色表已保存  {path}")
    if job.install and not test:
        from app_common.photo_edit.local_luts import import_local_lut
        check()
        key = import_local_lut(path)
        (folder / "lut-id.txt").write_text(key, encoding="ascii")
        notify(100, f"已加入 SuperViewer 个人库 · 本地 · {path.stem}")
    else:
        notify(100, "离线自检通过，仅生成 TEST-ONLY 测试表。" if test else "采集完成，可在调色页导入 .cube。")
    return path
