"""单次上传、逐项发布。只复用与当前机型和随机色卡完全匹配的已验证结果。"""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import mkdtemp

from PIL import Image

from . import camera, chart
from .models import check_model, lacks_reala
from .workflow import DEFAULT, _finish, _install, _read, load_target


def _completed(root, record):
    """独立检查每个结果，进程异常退出、文件丢失或损坏都不依赖总进度恢复。"""
    results = {}
    for path in sorted(root.glob("*/*/report.json"), reverse=True):
        try:
            report = json.loads(_read(path, 128 << 10))
            film = report["film"]
            if (film not in chart.FILMS or film in results or report["mode"] not in ("batch", "finish-batch")
                    or report["chart"]["chart_sha256"] != record["chart_sha256"]
                    or report["chart"]["model"] != record["model"]
                    or report["metrics"]["nodes"] != chart.NODES):
                continue
            cube = path.with_name(f"{record['model']} {film} sRGB 33.cube")
            if sha256(_read(cube, 4 << 20)).hexdigest() == report["cube_sha256"]:
                results[film] = cube
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return results


def _jpeg_files(directory, model, progress, check):
    """按胶片标签配对，不读文件名顺序。重复模式不能任意取其中一个。"""
    if not directory or not directory.is_dir():
        raise ValueError("请选择同一批次的显影 JPEG 文件夹。")
    files = {}
    for path in directory.iterdir():
        check()
        if path.suffix.lower() not in (".jpg", ".jpeg") or not path.is_file():
            continue
        try:
            with Image.open(path) as image:
                film = chart.return_film(image, model)
            files.setdefault(film, []).append(path)
        except (OSError, ValueError) as exc:
            progress(3, f"忽略 {path.name}  {exc}")
    return files


def collect(job, progress, check, on_folder):
    progress(1, "校验预制色卡与机型")
    data, record = load_target(job.source)
    model = record["model"]
    check_model(job.model, model)
    manual = job.action == "finish-batch"
    root = job.output / f"{model}-33-{record['chart_sha256'][:16]}"
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(dir=root, prefix=datetime.now().strftime("%Y%m%d-%H%M%S-")))
    if on_folder:
        on_folder(root)
    progress(2, f"批次目录  {root}")
    completed = _completed(root, record) if job.resume else {}
    pending = set(chart.FILMS) - completed.keys()
    total = len(chart.FILMS)
    report = {"model": model, "chart_sha256": record["chart_sha256"], "results": {}}
    results = report["results"]

    def save():
        temp = folder / "batch.tmp"
        temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(folder / "batch.json")

    save()
    info = None
    with ExitStack() as stack:
        if pending and manual:
            images = _jpeg_files(job.jpeg, model, progress, check)
        elif pending:
            progress(3, f"检查 {model} 连接，计划显影 {len(pending)} 种")
            ptp, info = stack.enter_context(camera.camera())
            check_model(model, info["model"])
            report["camera"] = info
            base = camera.upload(ptp, data, lambda _, msg: progress(4, msg))
        del data
        for index, film in enumerate(chart.FILMS, 1):
            check()
            prefix = f"{index:02d}/{total}  {film}"
            percent = 5 + (index - 1) * 94 // total
            progress(percent, prefix)
            item = results[film] = {}
            try:
                path = completed.get(film)
                if path:
                    label = "复用"
                else:
                    if film == DEFAULT and info and lacks_reala(info):
                        raise ValueError("X-T5 固件低于 4.00，缺少 REALA ACE")
                    if manual:
                        matches = images.get(film, ())
                        if len(matches) != 1:
                            raise ValueError(f"需要一份对应 JPEG，找到 {len(matches)} 份")
                        jpeg = _read(matches[0], 64 << 20)
                    else:
                        jpeg, handle = camera.render(ptp, base, film, lambda *_: check())
                    dest = folder / f"{index:02d} {film}"
                    dest.mkdir()
                    path, stats = _finish(dest, record, film, jpeg, job.action, info,
                                          lambda *_: check(), check)
                    label = f"通过  P95 {stats['p95']:.2f}"
                    item["p95"] = stats["p95"]
                    if not manual:
                        camera.release_chart(ptp, handle, jpeg)
                    del jpeg
                item["cube"] = str(path.relative_to(root))
                check()
                if job.install:
                    item["lut_id"] = _install(path)
                    label += "  已入库"
                item["status"] = "reused" if film in completed else "ok"
                progress(percent, f"{prefix}  {label}")
            except InterruptedError:
                item["status"] = "cancelled"
                raise
            except camera.CameraError as exc:
                item.update(status="failed", error=str(exc))
                raise camera.CameraError(f"{prefix}  {exc} 重新连接后可续采。") from exc
            except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
                item.update(status="failed", error=str(exc))
                progress(percent, f"{prefix}  未通过  {exc}")
            finally:
                save()

    errors = [film for film, item in results.items() if item["status"] == "failed"]
    reused = sum(item["status"] == "reused" for item in results.values())
    success = total - len(errors)
    summary = f"{model} 已完成 {success}/{total}，其中复用 {reused} 种"
    if job.install:
        summary += f"，个人库已确认 {success} 种"
    progress(100, summary)
    if errors:
        raise ValueError("未完成的模式有 " + "、".join(errors) + "。保留已通过的结果，再次执行可续采。")
    return root
