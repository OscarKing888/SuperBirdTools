"""固定在调色页顶部的显影反馈。折叠表单或滚动页面不影响进度与取消。"""
from __future__ import annotations

try:
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy,
                                  QVBoxLayout, QWidget)
except ImportError:
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtWidgets import (QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy,
                                  QVBoxLayout, QWidget)

from .sony_look_progress import read_progress


class LookFeedback(QWidget):
    def __init__(self, section):
        super().__init__(section)
        self.section = section
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(section.output_area)
        self.status = QLabel(self)
        self.status.setTextFormat(getattr(Qt, "TextFormat", Qt).PlainText)
        self.status.setTextInteractionFlags(getattr(Qt, "TextInteractionFlag", Qt).TextSelectableByMouse)
        self.status.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Ignored,
                                  self.status.sizePolicy().verticalPolicy())
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        self.row = QWidget(self)
        line = QHBoxLayout(self.row)
        line.setContentsMargins(0, 0, 0, 0)
        self.stage = QLabel(self.row)
        self.bar = QProgressBar(self.row)
        self.bar.setTextVisible(False)
        self.bar.setMinimumWidth(32)
        self.bar.setToolTip("百分比为当前阶段已处理的分块。无分块计数时仅显示活动状态。")
        self.percent = QLabel(self.row)
        self.cancel = QPushButton("取消", self.row)
        self.cancel.setAccessibleName("取消当前显影")
        line.addWidget(self.stage)
        line.addWidget(self.bar, 1)
        line.addWidget(self.percent)
        line.addWidget(self.cancel)
        layout.addWidget(self.row)
        self.row.hide()
        self.timer = QTimer(self)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self.poll)

    def set_stage(self, text, percent=None):
        self.stage.setText(text)
        self.bar.setAccessibleName(text)
        self.percent.setText("" if percent is None else f"{percent}%")
        self.percent.setVisible(percent is not None)
        self.bar.setRange(0, 0 if percent is None else 100)
        if percent is not None:
            self.bar.setValue(percent)

    def start(self, action):
        self.stop()
        if action not in ("render", "blend", "export"):
            return
        self.set_stage({"render": "准备显影", "blend": "混合风格", "export": "导出成片"}[action])
        self.row.show()
        if action == "render":
            self.timer.start()

    def stop(self):
        self.timer.stop()
        self.row.hide()

    def poll(self):
        s = self.section
        if (s._closing or s._suspended or not s._working_dir or s._job_revision != s._revision
                or s._action != "render" or not s._job or s._job.isInterruptionRequested()):
            self.stop()
            return
        # 只读这个进程独占的临时目录。进度文件尚未发布时保留上一阶段。
        progress = read_progress(s._working_dir.name)
        if progress:
            self.set_stage(*progress)
