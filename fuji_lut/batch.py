"""单次上传、逐项发布。只复用与当前机型和随机色卡完全匹配的已验证结果。"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import mkdtemp
from threading import Event

from . import camera, chart, tags
from .models import check_model, lacks_reala
from .workflow import DEFAULT, TARGET, _finish, _install, _json, _read, is_builtin, load_target


class InvalidChart(ValueError):
    """制卡或重选可以恢复的输入错误。"""


class IncompleteBatch(ValueError):
    """保留所有成功的色表，允许从同一目录续采。"""


@dataclass(frozen=True)
class Step:
    status: str
    film: str
    message: str
    skip: Event | None = None


def _completed(root, record):
    """独立检查每个结果，进程异常退出、文件丢失或损坏都不依赖总进度恢复。"""
    results = {}
    tag = tags.batch_tag(record)
    for path in sorted(root.glob("*/*/report.json"), reverse=True):
        try:
            report = json.loads(_read(path, 128 << 10))
            film = report["film"]
            if (film not in chart.FILMS or film in results or report["mode"] not in ("batch", "finish-batch")
                    or report["chart"]["chart_sha256"] != record["chart_sha256"]
                    or report["chart"]["model"] != record["model"]
                    or tags.batch_tag(report["chart"]) != tag or report.get("batch_tag", tag) != tag
                    or report["chart"].get("chart_tag") != record.get("chart_tag")
                    or report["metrics"]["nodes"] != chart.NODES):
                continue
            cube = path.with_name(tags.cube_stem(record, film) + ".cube")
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
            with chart.open_return(path, model) as image:
                film = chart.return_film(image, model)
            files.setdefault(film, []).append(path)
        except (OSError, ValueError) as exc:
            progress(3, f"忽略 {path.name}  {exc}")
    return files


def _snapshot(directory):
    """仅记录顶层 JPEG 的写入状态，避免读取仍在导出的半个文件。"""
    files = {}
    for path in directory.iterdir():
        if path.suffix.lower() not in (".jpg", ".jpeg"):
            continue
        try:
            st = path.stat()
            if path.is_file():
                files[path] = st.st_size, st.st_mtime_ns
        except FileNotFoundError:
            continue
    return files


class _Watch:
    def __init__(self, directory, model):
        if not directory or not directory.is_dir():
            raise ValueError("请选择已有的显影 JPEG 文件夹。")
        self.directory, self.model = directory, model
        self.files = None
        self.images = {}

    def receive(self, film, emit, check, progress):
        # 每一项使用独立的跳过信号，晚到的按键不能跳过下一种胶片。
        skip = Event()
        last = None
        while True:
            check()
            if skip.is_set():
                return None
            files = _snapshot(self.directory)
            if files != self.files:
                if skip.wait(.55):
                    return None
                check()
                if files != _snapshot(self.directory):
                    continue
                self.images = _jpeg_files(self.directory, self.model, progress, check)
                self.files = files
            matches = self.images.get(film, ())
            if len(matches) == 1:
                path, = matches
                try:
                    jpeg = _read(path, chart.MAX_JPEG)
                except FileNotFoundError:
                    self.files = None
                    continue
                if files != _snapshot(self.directory):
                    continue
                if b"\xff\xd9" in jpeg[-4096:]:
                    return jpeg
                message = "文件还不完整，请等待保存结束或重新导出。"
            elif matches:
                message = f"发现 {len(matches)} 份同模式 JPEG，请只保留本次显影的一份。"
            else:
                message = "保存后会自动识别并进入下一项。找不到该模式可跳过。"
            if last != message:
                emit(Step("waiting", film, message, skip))
                last = message
            skip.wait(.5)


def collect(job, progress, check, on_folder, on_step=None):
    def emit(step):
        if on_step:
            on_step(step)

    progress(1, "校验预制色卡与机型")
    try:
        data, record = load_target(job.source)
        check_model(job.model, record["model"])
    except (ValueError, OSError, TypeError) as exc:
        raise InvalidChart(str(exc)) from exc
    model = record["model"]
    record = tags.with_batch(record, job.tag, job.expected_sha)
    watching = job.action == "watch"
    if watching and not on_step:
        raise ValueError("等待显影需要在向导中操作。")
    manual = watching or job.action == "finish-batch"
    root = job.output / tags.group_name(record)
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(dir=root, prefix=datetime.now().strftime("%Y%m%d-%H%M%S-")))
    if on_folder:
        on_folder(root)
    progress(2, f"批次目录  {root}")
    completed = _completed(root, record) if job.resume else {}
    pending = set(chart.FILMS) - completed.keys()
    total = len(chart.FILMS)
    report = {"model": model, "chart_sha256": record["chart_sha256"], "results": {},
              "batch_tag": tags.batch_tag(record), "chart_tag": record.get("chart_tag", ""),
              "chart_source": record.get("chart_source", "")}
    results = report["results"]

    def save():
        temp = folder / "batch.tmp"
        temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(folder / "batch.json")

    save()
    tags.remember(job.output, job.source, record, is_builtin(job.source))
    info = None
    with ExitStack() as stack:
        if pending and watching:
            directory = job.jpeg
            if is_builtin(job.source) or (job.tag and not directory):
                # X RAW STUDIO 需要可浏览、可写的普通目录，不能让它写入签名的应用包。
                copy = folder / "手动显影" / TARGET
                copy.parent.mkdir()
                copy.write_bytes(data)
                _json(copy.with_name("capture.json"), record)
                if not directory or is_builtin(directory):
                    directory = copy.parent
                emit(Step("chart", "", str(copy)))
                progress(3, f"请在 X RAW STUDIO 中打开色卡副本  {copy}")
            watcher = _Watch(directory, model)
        elif pending and manual:
            images = _jpeg_files(job.jpeg, model, progress, check)
        elif pending:
            progress(3, f"检查 {model} 连接，计划显影 {len(pending)} 种")
            ptp, info = stack.enter_context(camera.camera())
            check_model(model, info["model"])
            report["camera"] = info
            emit(Step("upload", "", f"{model} · 固件 {info['firmware']} · 待采集 {len(pending)} 种"))
            base = camera.upload(ptp, data, lambda _, msg: progress(4, msg))
        del data
        for index, film in enumerate(chart.FILMS, 1):
            check()
            prefix = f"{index:02d}/{total}  {film}"
            percent = 5 + (index - 1) * 94 // total
            progress(percent, prefix)
            item = results[film] = {}
            def skip(reason):
                item.update(status="skipped", reason=reason)
                progress(percent, f"{prefix}  已跳过  {reason}")
                emit(Step("skipped", film, reason))

            try:
                path = completed.get(film)
                if path:
                    label = "复用"
                else:
                    if film == DEFAULT and lacks_reala(info or {"model": model, "firmware": job.firmware}):
                        skip("X-T5 固件低于 4.00，缺少 REALA ACE")
                        continue
                    if watching:
                        jpeg = watcher.receive(film, emit, check, lambda _, msg: progress(percent, msg))
                        if jpeg is None:
                            skip("手动跳过")
                            continue
                    elif manual:
                        matches = images.get(film, ())
                        if len(matches) != 1:
                            raise ValueError(f"需要一份对应 JPEG，找到 {len(matches)} 份")
                        jpeg = _read(matches[0], chart.MAX_JPEG)
                    else:
                        emit(Step("render", film, "自动切换胶片并等待机身显影"))
                        jpeg, handle = camera.render(ptp, base, film, lambda *_: check(), model=model)
                    emit(Step("measure", film, "校验 JPEG 和 33³ 色表"))
                    dest = folder / f"{index:02d} {film}"
                    dest.mkdir()
                    path, stats = _finish(dest, record, film, jpeg, "finish-batch" if manual else "batch", info,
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
                emit(Step(item["status"], film, label))
            except InterruptedError:
                item["status"] = "cancelled"
                raise
            except camera.ProfileRejected as exc:
                skip(str(exc))
            except camera.Disconnected as exc:
                item.update(status="interrupted", error=str(exc))
                raise
            except camera.CameraError as exc:
                item.update(status="failed", error=str(exc))
                raise camera.CameraError(f"{prefix}  {exc} 重新连接后可续采。") from exc
            except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
                item.update(status="failed", error=str(exc))
                progress(percent, f"{prefix}  未通过  {exc}")
                emit(Step("failed", film, str(exc)))
                # 整批共用同一张 RAF。机身没有按请求使用 DR100 时，先换模板再采集。
                if not manual and isinstance(exc, chart.DynamicRangeMismatch):
                    raise InvalidChart(f"{exc} 请重新连接 {model}，用本机 DR100 原片制卡。") from exc
            finally:
                save()

    errors = [film for film, item in results.items() if item["status"] == "failed"]
    reused = sum(item["status"] == "reused" for item in results.values())
    skipped = [film for film, item in results.items() if item["status"] == "skipped"]
    success = total - len(errors) - len(skipped)
    title = f"{model} 【{tags.label(record)}】" if tags.label(record) else model
    summary = f"{title} 已完成 {success}/{total}，其中复用 {reused} 种"
    if job.install:
        summary += f"，个人库已确认 {success} 种"
    if skipped:
        summary += f"。跳过 {len(skipped)} 种（{'、'.join(skipped)}）"
    if errors:
        summary += f"。待补采 {len(errors)} 种（{'、'.join(errors)}）"
    progress(100, summary)
    emit(Step("summary", "", summary))
    if errors:
        raise IncompleteBatch("未完成的模式有 " + "、".join(errors) + "。保留已通过的结果，再次执行可续采。")
    if not success:
        raise IncompleteBatch("所有模式均已跳过，未生成色表。请检查机型、固件和显影设置，或改用手动显影。")
    return root
