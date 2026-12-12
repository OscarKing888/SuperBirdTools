"""可见区域优先计算，复用整图分块、分组和求和顺序。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np


@dataclass
class PriorityRegion:
    """坐标包括滤波所需的外圈。ready 收到的浮点局部已包含所有重叠块。"""

    bounds: tuple[int, int, int, int]
    ready: Callable
    progress: Callable | None = None

    def __call__(self, done, total):
        if self.progress:
            self.progress(done, total)

    def groups(self, batches):
        left, top, right, bottom = self.bounds
        priority = []
        size = 0
        for index, group in enumerate(batches):
            if any(x.start < right and y.start < bottom and x.stop > left and y.stop > top
                   for (y, _), (x, _) in group):
                priority.append(index)
                size += sum((x.stop - x.start) * (y.stop - y.start) * 12 for (y, _), (x, _) in group)
        # 极小图、过大视口或小块重试时跳过中间帧，避免额外持有第二幅全图。
        if size > 192 * 1024**2 or len(priority) >= len(batches):
            return []
        return priority

    def publish(self, accumulated, total_weight):
        x1, y1, x2, y2 = self.bounds
        area = np.s_[y1:y2, x1:x2]
        patch = accumulated[area] / total_weight[area][..., None]
        np.clip(patch, 0, 1, out=patch)
        self.ready(patch)
