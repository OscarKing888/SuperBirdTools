from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

@dataclass(slots=True)
class VideoExportProgress:
    """导出进度通知。"""

    phase: str
    current: int
    total: int
    message: str

    @property
    def fraction(self) -> float:
        """各阶段按完成帧数推进，留出最后一步提交视频文件。"""
        start, end = {
            "metadata": (0, 10), "prepare": (10, 15), "source": (15, 55),
            "render": (55, 73), "timeline": (73, 75), "encode": (75, 99), "done": (100, 100),
        }.get(self.phase, (0, 0))
        return (start + (end - start) * min(1, max(0, self.current / max(1, self.total)))) / 100

VideoExportProgressCallback = Callable[[VideoExportProgress], None]
