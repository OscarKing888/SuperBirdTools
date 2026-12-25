"""单次显影工作目录内的进度快照。只影响显示，不属于配方、缓存或照片侧车。"""
from __future__ import annotations

import json
from pathlib import Path

_FILE = "render-progress.json"


def read_progress(folder) -> tuple[str, int | None] | None:
    """无分块计数的阶段返回 None 百分比。任务尚未启动或工作目录已释放时不报错。"""
    try:
        stage, percent = json.loads((Path(folder) / _FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(stage, str) or not stage:
        return None
    if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
        return None
    return stage, percent


class RenderProgress:
    """每个显影任务只有一个写入者。CLI 和批量任务默认不产生额外文件。"""

    def __init__(self, folder=None):
        self.path = Path(folder) / _FILE if folder else None
        self._last = None

    def __call__(self, stage, percent=None):
        if self.path is None or self._last == (stage, percent):
            return
        temp = self.path.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps([stage, percent], ensure_ascii=False), encoding="utf-8")
            temp.replace(self.path)
        except OSError:
            # Windows 上短暂共享冲突或取消时目录消失，均不应使显影失败。
            return
        self._last = stage, percent

    def tiles(self, done, total, *, label="内置降噪"):
        # 引擎在整图重试时会从零重新计数。只显示当前这一轮已累计的块，不猜测总耗时。
        if total > 0:
            self(label, done * 100 // total)


NO_PROGRESS = RenderProgress()
