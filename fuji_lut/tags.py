"""色卡来源与采集批次独立保存。相同色卡可以在不同机身和参数下反复采集。"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import unicodedata


TARGET = "SBT00001.RAF"
ORIGINS = {"camera": "本机拍摄", "web": "网络样片", "other": "自备模板"}
_PREFIX = {"camera": "机拍", "web": "网卡", "other": "自备"}


def new_tag():
    return datetime.now().strftime("采集-%y%m%d-%H%M%S")


def normalize(value):
    """用于文件名、CUBE 标题和显示名。拒绝歧义字符，避免替换字符导致两个批次合并。"""
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError("批次 Tag 只能使用可显示的文字。")
    text = unicodedata.normalize("NFC", value.strip())
    if not 1 <= len(text) <= 20 or text.endswith(".") or any(c in text for c in '/\\:*?"<>|【】·'):
        raise ValueError("批次 Tag 请输入 1–20 个字符，避开文件名禁用符号、【】、间隔号和末尾的点。")
    return text


def mark_template(record, origin, tag):
    if origin not in ORIGINS:
        raise ValueError("请选择色卡模板来源。")
    card = f"{_PREFIX[origin]}-{record['chart_sha256'][:6]}"
    return dict(record, chart_tag=card, chart_source=ORIGINS[origin], batch_tag=tag or card)


def with_batch(record, tag, expected_sha=""):
    if expected_sha and record["chart_sha256"] != expected_sha:
        raise ValueError("历史批次的色卡已改变，请重新选择原色卡，或新建批次。")
    if not tag:
        return record
    # 旧版个人卡只有摘要，不能根据机型猜它来自哪个网站。
    card = record.get("chart_tag") or "旧卡-" + record["chart_sha256"][:6]
    return dict(record, chart_tag=card, batch_tag=normalize(tag))


def batch_tag(record):
    return record.get("batch_tag") or record.get("chart_tag", "")


def label(record):
    return " · ".join(dict.fromkeys(filter(None, (batch_tag(record), record.get("chart_tag")))))


def cube_stem(record, film):
    group = label(record)
    return f"{record['model']} " + (f"【{group}】 " if group else "") + f"{film} sRGB 33"


def group_name(record):
    # 旧目录无标签。大小写不敏感的文件系统也要允许 A 和 a 两个独立批次。
    prefix = f"{record['model']}-33-{record['chart_sha256'][:16]}"
    tag = batch_tag(record)
    if not tag:
        return prefix
    suffix = sha256(label(record).encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{tag}-{suffix}"


def read_manifest(path, builtins):
    """界面只预读小清单。实际任务还要核对整张 RAF 的摘要和机身。"""
    def read(p):
        with p.open("rb") as f:
            data = f.read(65537)
        if len(data) > 65536:
            raise ValueError("色卡清单过大。")
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError("无效的色卡清单。")
        return result

    record = read(path)
    model = record.get("model")
    if not isinstance(model, str) or model not in builtins:
        raise ValueError("色卡机型无法识别。")
    if not record.get("chart_tag") and path != builtins[model]:
        # 旧版个人目录可能直接复制了内置卡。只按完整摘要识别，不覆盖用户文件。
        try:
            ref = read(builtins[model])
            if record.get("chart_sha256") and record["chart_sha256"] == ref.get("chart_sha256"):
                record.update(chart_tag=ref["chart_tag"], chart_source=ref["chart_source"])
        except (OSError, ValueError, KeyError):
            pass
    if "chart_source" in record and (not isinstance(record["chart_source"], str)
                                     or len(record["chart_source"]) > 100 or not record["chart_source"].isprintable()):
        raise ValueError("色卡来源信息无效。")
    for key in ("chart_tag", "batch_tag"):
        if key in record:
            record[key] = normalize(record[key])
    return record


def remember(output, source, record, builtin):
    """只在本机保存色卡位置。发布的 CUBE 和可移植的色卡清单不携带用户路径。"""
    if not batch_tag(record):
        return
    directory = output / "采集批次"
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / (group_name(record) + ".json")
    entry = dict(model=record["model"], chart_sha256=record["chart_sha256"],
                 chart_tag=record.get("chart_tag", ""), batch_tag=batch_tag(record),
                 source=None if builtin else str(source.absolute()))
    temp = None
    try:
        with NamedTemporaryFile(dir=directory, delete=False, suffix=".tmp") as fp:
            temp = Path(fp.name)
            fp.write(json.dumps(entry, ensure_ascii=False).encode("utf-8"))
        temp.replace(dest)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def history(output, model):
    """按最近使用顺序列出本机型的配置，损坏条目不影响其他批次。"""
    found = []
    for path in (output / "采集批次").glob(f"{model}-33-*.json"):
        try:
            st = path.stat()
            if st.st_size > 65536:
                continue
            entry = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(entry, dict) or entry.get("model") != model
                    or not re.fullmatch("[0-9a-f]{64}", entry["chart_sha256"])):
                continue
            normalize(entry["batch_tag"])
            if entry.get("chart_tag"):
                normalize(entry["chart_tag"])
            if entry["source"] is not None:
                source = Path(entry["source"])
                if not source.is_absolute() or source.name != TARGET:
                    continue
            if path.stem == group_name(entry):
                found.append((st.st_mtime_ns, entry))
        except (ValueError, KeyError, TypeError, OSError):
            continue
    return [entry for _, entry in sorted(found, key=lambda p: p[0], reverse=True)]
