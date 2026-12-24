"""独立的非模态采集窗口。工具可从 Viewer 菜单或源码入口启动。"""
from __future__ import annotations

from pathlib import Path
import sys

try:
    from PyQt6 import QtCore as C, QtGui as G, QtWidgets as W
except ImportError:
    from PyQt5 import QtCore as C, QtGui as G, QtWidgets as W

from app_common.collapsible_section import CollapsibleSection
from .workflow import DEFAULT, Job, READY, ROOT, TARGET, chart, run

# 切换任务只切换视图，路径和胶片选择在当前窗口内保留。
ACTIONS = {
    "probe": ("检查机身连接", "用数据线连接一台 X-M5，选择「USB RAW 转换/备份恢复」。"
              "请先退出 X RAW STUDIO、照片和图像捕捉。此步骤仅读取设备信息。", "检查连接"),
    "capture": ("USB 采集并生成 LUT", "直接显影预制色卡。也可以选择 X-M5 未压缩原片作为模板。"
                "机身回传 JPEG 后会自动核对胶片模式和色块误差。", "开始采集"),
    "prepare": ("制作 RAF 色卡", "选择 X-M5 横向 3:2、全尺寸、DR100 的未压缩 RAF。"
                "建议使用无镜头或无畸变、无暗角校正的模板。原片保持不变。", "生成色卡"),
    "finish": ("从显影 JPEG 生成 LUT", "选择同一批次的色卡和显影结果。"
               "请在 X RAW STUDIO 选择对应胶片、DR100、sRGB、L 3:2 和中性设置，保留 EXIF。", "生成 LUT"),
    "selftest": ("离线自检", "使用合成色块验证 JPEG 回读、色表生成和 SuperViewer 插值。"
                 "无需连接机身，只生成测试文件，不写入个人库。", "开始自检"),
}


class Worker(C.QThread):
    message = C.pyqtSignal(int, str)
    directory = C.pyqtSignal(object)

    def __init__(self, job, parent):
        super().__init__(parent)
        self.job = job
        self.result = None
        self.error = ""

    def run(self):
        try:
            self.result = run(self.job, self.message.emit, self.isInterruptionRequested, self.directory.emit)
        except InterruptedError as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = f"未完成  {exc or type(exc).__name__}"


class CapturePanel(W.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("富士 3D LUT 采集")
        self.resize(700, 620)
        self.worker = None
        self.closing = False
        self.folder = None
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)
        heading = W.QLabel("FUJIFILM X-M5   ·   33³   ·   SDR sRGB")
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        outer.addWidget(heading)

        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(getattr(W.QFrame, "Shape", W.QFrame).NoFrame)
        content = W.QWidget()
        stack = W.QVBoxLayout(content)
        stack.setContentsMargins(0, 0, 0, 0)
        self.action = W.QComboBox()
        self.action.setAccessibleName("任务")
        for key, (label, _, _) in ACTIONS.items():
            self.action.addItem(label, key)
        self.hint = W.QLabel()
        self.hint.setWordWrap(True)
        stack.addWidget(self.action)
        stack.addWidget(self.hint)
        self.section = CollapsibleSection("文件与选项")
        self.form = W.QFormLayout(self.section.body)
        self.form.setRowWrapPolicy(getattr(W.QFormLayout, "RowWrapPolicy", W.QFormLayout).WrapLongRows)
        self.form.setFieldGrowthPolicy(getattr(W.QFormLayout, "FieldGrowthPolicy", W.QFormLayout).AllNonFixedFieldsGrow)
        self.film = W.QComboBox()
        self.film.addItems(chart.FILMS)
        self.film.setCurrentText(DEFAULT)
        self.form.addRow("胶片模式", self.film)
        self.raf = self._path("色卡 RAF", "raf", str(READY) if READY.is_file() else "")
        self.template = self._path("未压缩 RAF", "raf")
        self.jpeg = self._path("显影 JPEG", "jpeg")
        self.output = self._path("保存位置", "output", str(ROOT))
        self.install = W.QCheckBox("校验通过后加入 SuperViewer 个人库")
        self.install.setChecked(True)
        self.form.addRow(self.install)
        stack.addWidget(self.section)
        stack.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 3)

        self.status = W.QLabel("就绪")
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(120)
        self.log.setAccessibleName("采集日志")
        self.log.setPlaceholderText("连接信息、采集步骤与色块误差会显示在这里。")
        self.log.setMinimumHeight(66)
        outer.addWidget(self.status)
        outer.addWidget(self.log, 2)
        self.progress = W.QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        outer.addWidget(self.progress)
        bar = W.QHBoxLayout()
        self.reveal = W.QPushButton("打开目录")
        self.reveal.setEnabled(bool(self.raf.text()))
        if self.raf.text():
            self.folder = Path(self.raf.text()).parent
            self.reveal.setText("打开色卡目录")
        self.reveal.clicked.connect(self._reveal)
        self.stop = W.QPushButton("停止")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self._cancel)
        self.start = W.QPushButton()
        self.start.setDefault(True)
        self.start.clicked.connect(self._start)
        bar.addWidget(self.reveal)
        bar.addStretch()
        bar.addWidget(self.stop)
        bar.addWidget(self.start)
        outer.addLayout(bar)
        self.action.currentIndexChanged.connect(self._update_mode)
        self._update_mode()

    def _path(self, label, kind, default=""):
        holder = W.QWidget()
        row = W.QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        field = W.QLineEdit(default)
        field.setAccessibleName(label)
        field.textChanged.connect(field.setToolTip)
        field.setToolTip(default)
        field.setPlaceholderText("选择" + label)
        pick = W.QPushButton("选择…")
        pick.setAccessibleName("选择" + label)
        pick.setAutoDefault(False)

        def choose():
            path = field.text() or str(ROOT)
            if kind == "output":
                result = W.QFileDialog.getExistingDirectory(self, label, path)
            else:
                filters = "RAF (*.RAF *.raf)" if kind == "raf" else "JPEG (*.JPG *.jpg *.JPEG *.jpeg)"
                result, _ = W.QFileDialog.getOpenFileName(self, label, path, filters)
            if result:
                field.setText(result)

        pick.clicked.connect(choose)
        row.addWidget(field, 1)
        row.addWidget(pick)
        self.form.addRow(label, holder)
        return field

    def _update_mode(self):
        mode = self.action.currentData()
        _, hint, title = ACTIONS[mode]
        if mode == "probe":
            hint += "\n\n" + ("已找到预制色卡，连接通过后可直接采集。"
                              if self.raf.text() else "可先选择「制作 RAF 色卡」或「离线自检」。")
        self.hint.setText(hint)
        self.start.setText(title)
        self.section.setVisible(mode != "probe")
        self.layout().setStretch(1, 2 if mode == "probe" else 6)
        measured = mode in ("capture", "finish")
        for item, visible in ((self.film, measured), (self.raf.parentWidget(), measured),
                              (self.template.parentWidget(), mode == "prepare"),
                              (self.jpeg.parentWidget(), mode == "finish")):
            self.form.labelForField(item).setVisible(visible)
            item.setVisible(visible)
        self.install.setVisible(measured)

    def _start(self):
        def path(field):
            return Path(field.text().strip()).expanduser() if field.text().strip() else None

        if self.worker is not None:
            return
        mode = self.action.currentData()
        job = Job(mode, path(self.template if mode == "prepare" else self.raf), path(self.jpeg),
                  path(self.output) or ROOT, self.film.currentText(), self.install.isChecked())
        self.action.setEnabled(False)
        self.section.body.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.log.clear()
        self.progress.setValue(0)
        self.status.setText(ACTIONS[mode][0] + "中…")
        self.worker = Worker(job, self)
        self.worker.message.connect(self._message)
        self.worker.directory.connect(self._folder)
        self.worker.finished.connect(self._done)
        self.worker.start()

    def _message(self, percent, message):
        self.progress.setValue(percent)
        self.log.appendPlainText(message)

    def _folder(self, folder):
        self.folder = folder
        self.reveal.setText("打开任务目录")
        self.reveal.setEnabled(True)

    def _reveal(self):
        G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.folder.absolute())))

    def _cancel(self):
        if self.worker is not None:
            self.worker.requestInterruption()
            self.stop.setEnabled(False)
            self.status.setText("正在停止，等待当前操作结束…")

    def _done(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.stop.setEnabled(False)
        self.start.setEnabled(True)
        self.action.setEnabled(True)
        self.section.body.setEnabled(True)
        if worker.error:
            self.status.setText("已停止")
            self.log.appendPlainText(worker.error)
        else:
            self.status.setText(ACTIONS[worker.job.action][0] + "完成")
            if worker.result and worker.result.name == TARGET:
                self.raf.setText(str(worker.result))
            if worker.job.action == "probe":
                self.action.setCurrentIndex(self.action.findData("capture"))
        if self.closing:
            self.closing = False
            self.close()

    def reject(self):
        if self.worker is not None:
            self.closing = True
            self._cancel()
        else:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            self.closing = True
            self._cancel()
            event.ignore()
            return
        super().closeEvent(event)


def launch():
    app = W.QApplication(sys.argv[:1])
    panel = CapturePanel()
    panel.show()
    return (getattr(app, "exec", None) or app.exec_)()
