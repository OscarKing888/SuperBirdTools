"""独立的非模态采集窗口。工具可从 Viewer 菜单或源码入口启动。"""
from __future__ import annotations

from pathlib import Path
import sys

try:
    from PyQt6 import QtCore as C, QtGui as G, QtWidgets as W
except ImportError:
    from PyQt5 import QtCore as C, QtGui as G, QtWidgets as W

from app_common.collapsible_section import CollapsibleSection
from .guide import Guide
from .models import BODIES, XT5
from .tag_form import TagFields
from .workflow import DEFAULT, Job, ROOT, TARGET, chart, default_chart, run

# 切换任务只切换视图，路径和胶片选择在当前窗口内保留。
ACTIONS = {
    "probe": ("检查机身连接", "用数据线连接一台相机，选择「USB RAW 转换/备份恢复」。"
              "请退出 X RAW STUDIO、照片和图像捕捉。检查成功后自动选择机型与批量任务。", "检查连接"),
    "batch": ("USB 批量采集 · 全部 20 种", "从 REALA ACE 开始，用一张色卡逐项显影。"
              "每项校验并保存后，仅清理本次转换生成的临时 JPEG。停止后可继续采集。", "开始批量采集"),
    "capture": ("USB 采集 · 单个模式", "直接显影预制色卡。也可以选择本机型未压缩原片作为模板。"
                "机身回传 JPEG 后会自动核对胶片模式和色块误差。", "开始采集"),
    "prepare": ("制作 RAF 色卡", "选择与机型匹配的{template}。"
                "建议使用无镜头或无畸变、无暗角校正的模板。原片保持不变。", "生成色卡"),
    "finish-batch": ("批量读取显影 JPEG 文件夹", "每个模式放一份由同一色卡显影的全尺寸 sRGB JPEG。"
                     "按 EXIF 自动配对，缺少或重复的模式会在日志列出。", "批量生成 LUT"),
    "finish": ("从显影 JPEG 生成 LUT", "选择同一批次的色卡和显影结果。"
               "请在 X RAW STUDIO 选择对应胶片、DR100、sRGB、L {ratio} 和中性设置，保留 EXIF。", "生成 LUT"),
    "selftest": ("离线自检", "使用合成色块验证 JPEG 回读、色表生成和 SuperViewer 插值。"
                 "无需连接机身，只生成测试文件，不写入个人库。", "开始自检"),
}


class Worker(C.QThread):
    message = C.pyqtSignal(int, str)
    directory = C.pyqtSignal(object)
    step = C.pyqtSignal(object)

    def __init__(self, job, parent):
        super().__init__(parent)
        self.job = job
        self.guided = parent.guided
        self.result = None
        self.error = ""
        self.failure = None
        self.cancelled = False

    def run(self):
        try:
            options = {"on_step": self.step.emit} if self.guided and self.job.action in ("batch", "watch") else {}
            self.result = run(self.job, self.message.emit, self.isInterruptionRequested, self.directory.emit,
                              **options)
        except Exception as exc:
            self.failure = exc.with_traceback(None)
            self.error = str(exc) if isinstance(exc, InterruptedError) else f"未完成  {exc or type(exc).__name__}"


class CapturePanel(W.QDialog):
    library_changed = C.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("富士 3D LUT 采集")
        self.resize(720, 680)
        self.worker = None
        self.closing = False
        self.folder = None
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)
        title = W.QHBoxLayout()
        heading = W.QLabel("FUJIFILM")
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        self.model = W.QComboBox()
        self.model.setAccessibleName("机身型号")
        self.model.addItems(list(BODIES))
        self._model = self.model.currentText()
        self._inputs = {}
        for name in BODIES:
            path = default_chart(name)
            self._inputs[name] = (str(path) if path.is_file() else "", "", "", "")
        title.addWidget(heading)
        title.addWidget(self.model)
        self.detected = W.QLabel("自动识别机型")
        self.detected.setTextFormat(getattr(C.Qt, "TextFormat", C.Qt).PlainText)
        self.detected.setWordWrap(True)
        title.addWidget(self.detected)
        title.addStretch()
        title.addWidget(W.QLabel("33³  ·  sRGB"))
        outer.addLayout(title)

        scroll = W.QScrollArea()
        self.scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(getattr(W.QFrame, "Shape", W.QFrame).NoFrame)
        content = W.QWidget()
        stack = W.QVBoxLayout(content)
        stack.setContentsMargins(0, 0, 0, 0)
        self.action = W.QComboBox()
        self.action.setAccessibleName("任务")
        self.action.addItem("自动采集向导 · 全部 20 种", "wizard")
        for key, (label, _, _) in ACTIONS.items():
            self.action.addItem(label, key)
        self.steps = W.QLabel()
        self.steps.setWordWrap(True)
        self.headline = W.QLabel()
        if font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() + 2)
        self.headline.setFont(font)
        self.hint = W.QLabel()
        for label in (self.headline, self.hint):
            label.setTextFormat(getattr(C.Qt, "TextFormat", C.Qt).PlainText)
            label.setWordWrap(True)
        stack.addWidget(self.action)
        stack.addWidget(self.steps)
        stack.addWidget(self.headline)
        stack.addWidget(self.hint)
        self.alternate = W.QPushButton()
        self.alternate.setAutoDefault(False)
        stack.addWidget(self.alternate, 0, getattr(C.Qt, "AlignmentFlag", C.Qt).AlignLeft)
        self.section = CollapsibleSection("文件与选项")
        self.form = W.QFormLayout(self.section.body)
        self.form.setRowWrapPolicy(getattr(W.QFormLayout, "RowWrapPolicy", W.QFormLayout).WrapLongRows)
        self.form.setFieldGrowthPolicy(getattr(W.QFormLayout, "FieldGrowthPolicy", W.QFormLayout).AllNonFixedFieldsGrow)
        self.batches = TagFields(self)
        self.film = W.QComboBox()
        self.film.addItems(chart.FILMS)
        self.film.setCurrentText(DEFAULT)
        self.form.addRow("胶片模式", self.film)
        self.raf = self._path("色卡 RAF", "raf", self._inputs[self._model][0])
        self.template = self._path("未压缩 RAF", "raf")
        self.jpeg = self._path("显影 JPEG", "jpeg")
        self.jpeg_folder = self._path("显影目录", "folder")
        self.output = self._path("保存位置", "output", str(ROOT))
        self.resume = W.QCheckBox("续采，仅复用同批次、同色卡的结果")
        self.resume.setChecked(True)
        self.form.addRow(self.resume)
        self.install = W.QCheckBox("校验通过后加入 SuperViewer 个人库")
        self.install.setChecked(True)
        self.form.addRow(self.install)
        stack.addWidget(self.section)
        stack.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 3)

        self.status = W.QLabel("就绪")
        self.status.setWordWrap(True)
        self.status.setTextFormat(getattr(C.Qt, "TextFormat", C.Qt).PlainText)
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
        self.guide = Guide(self, C.QTimer(self))
        self.batches.bind()
        self.alternate.clicked.connect(self.guide.secondary)
        self.action.currentIndexChanged.connect(self._update_mode)
        self.model.currentTextChanged.connect(self._switch_body)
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
            if kind in ("output", "folder"):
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

    def _switch_body(self, model):
        fields = self.raf, self.template, self.jpeg, self.jpeg_folder
        self._inputs[self._model] = tuple(field.text() for field in fields)
        for field, text in zip(fields, self._inputs[model]):
            field.setText(text)
        self.batches.switch(self._model, model)
        self._model = model
        self.folder = Path(self.raf.text()).parent if self.raf.text() else None
        self.reveal.setEnabled(self.folder is not None)
        self.reveal.setText("打开色卡目录")
        if self.guided:
            self.guide.model_changed()
        else:
            self._update_mode()

    @property
    def guided(self):
        return self.action.currentData() == "wizard"

    def showEvent(self, event):
        super().showEvent(event)
        if self.guided and self.worker is None:
            self.guide.enter()

    def hideEvent(self, event):
        self.guide.timer.stop()
        super().hideEvent(event)

    def _update_mode(self):
        self.guide.leave()
        self.scroll.verticalScrollBar().setValue(0)
        self.status.setText("就绪")
        self.start.setEnabled(True)
        self.progress.setValue(0)
        self.model.setVisible(not self.guided)
        for widget in (self.detected, self.steps, self.headline):
            widget.setVisible(self.guided)
        self.alternate.hide()
        if self.guided:
            self.guide.enter()
            return
        mode = self.action.currentData()
        _, hint, title = ACTIONS[mode]
        body = BODIES[self._model]
        hint = hint.format(template=body.template_hint, ratio=body.ratio)
        batch = mode in ("batch", "finish-batch")
        if mode in ("probe", "batch") and self._model == XT5.name:
            hint += " X-T5 的 REALA ACE 需要 4.00 或以上固件。"
        if mode == "probe" or (batch and not self.raf.text()):
            hint += "\n\n" + (f"已找到 {self._model} 色卡。" if self.raf.text() else
                              "请选择已制作的色卡，或先运行「制作 RAF 色卡」。")
        self.hint.setText(hint)
        self.start.setText(title)
        measured = mode in ("capture", "finish")
        self._fields(output=mode != "probe", film=measured, raf=measured or batch,
                     template=mode == "prepare", jpeg_folder=mode == "finish-batch",
                     jpeg=mode == "finish", install=measured or batch, resume=batch)

    def _fields(self, **fields):
        visible = any(fields.values())
        self.section.setVisible(visible)
        self.layout().setStretch(1, 6 if visible else 3)
        self.batches.show(enabled=bool(fields.get("raf") or fields.get("template") or fields.get("tag")),
                          waiting=fields.get("tag", False), preparing=fields.get("template", False))
        for name in ("film", "raf", "template", "jpeg_folder", "jpeg", "output"):
            widget = getattr(self, name)
            item = widget if name == "film" else widget.parentWidget()
            visible = fields.get(name, False)
            self.form.labelForField(item).setVisible(visible)
            item.setVisible(visible)
        self.install.setVisible(fields.get("install", False))
        self.resume.setVisible(fields.get("resume", False))

    def _job(self, mode):
        def path(field):
            return Path(field.text().strip()).expanduser() if field.text().strip() else None

        tagged = mode not in ("probe", "selftest")
        if tagged and not self.batches.edit.text().strip():
            self.batches.edit.setText(self.batches.generated)
        return Job(mode, path(self.template if mode == "prepare" else self.raf),
                   path(self.jpeg_folder if mode in ("finish-batch", "watch") else self.jpeg),
                   path(self.output) or ROOT, self.film.currentText(), self.install.isChecked(),
                   model=self._model, resume=self.resume.isChecked(),
                   tag=self.batches.edit.text() if tagged else "", origin=self.batches.origin.currentData(),
                   expected_sha=self.batches.expected_sha)

    def _start(self):
        if self.guided:
            self.guide.primary()
            return
        if self.worker is not None:
            return
        mode = self.action.currentData()
        self.log.clear()
        self.progress.setValue(0)
        self.status.setText(ACTIONS[mode][0] + "中…")
        self._submit(self._job(mode))

    def _submit(self, job, *, quiet=False):
        if self.worker is not None or self.closing:
            return
        self.model.setEnabled(False)
        self.action.setEnabled(False)
        self.section.body.setEnabled(quiet)
        self.alternate.setEnabled(False)
        if not quiet:
            self.start.setEnabled(False)
            self.stop.setEnabled(True)
        self.worker = Worker(job, self)
        if not quiet:
            self.worker.message.connect(self._message)
        if self.guided:
            self.worker.step.connect(self._step)
        self.worker.directory.connect(self._folder)
        self.worker.finished.connect(self._done)
        self.worker.start()

    def _step(self, step):
        if self.worker is self.sender():
            self.guide.update(step)

    def _message(self, percent, message):
        self.progress.setValue(percent)
        self.log.appendPlainText(message)
        if self.guided and self.worker is not None and self.worker.job.action == "prepare":
            self.hint.setText(message)

    def _folder(self, folder):
        self.folder = folder
        self.reveal.setText("打开任务目录")
        self.reveal.setEnabled(True)

    def _reveal(self):
        G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.folder.absolute())))

    def _cancel(self):
        if self.worker is not None:
            self.worker.cancelled = True
            self.worker.requestInterruption()
            self.stop.setEnabled(False)
            self.alternate.setEnabled(False)
            self.status.setText("正在停止，等待当前操作结束…")
        elif self.guided:
            self.guide.pause()

    def _done(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        # 中断或部分失败时也可能已有成功入库的胶片。
        if worker.job.install and worker.job.action in ("batch", "finish-batch", "watch", "capture", "finish"):
            self.library_changed.emit()
        self.stop.setEnabled(False)
        self.start.setEnabled(True)
        self.model.setEnabled(True)
        self.action.setEnabled(True)
        self.section.body.setEnabled(True)
        self.alternate.setEnabled(True)
        if self.closing:
            self.closing = False
            self.close()
            return
        if self.guided:
            if worker.cancelled:
                self.guide.pause()
            else:
                self.guide.finished(worker)
            return
        if worker.error:
            self.status.setText("已停止")
            self.log.appendPlainText(worker.error)
        else:
            self.status.setText(ACTIONS[worker.job.action][0] + "完成")
            if isinstance(worker.result, Path) and worker.result.name == TARGET:
                self.raf.setText(str(worker.result))
            if worker.job.action == "probe" and isinstance(worker.result, dict):
                self.model.setCurrentText(worker.result["model"])
                self.action.setCurrentIndex(self.action.findData("batch"))

    def reject(self):
        self.guide.leave()
        if self.worker is not None:
            self.closing = True
            self._cancel()
        else:
            super().reject()

    def closeEvent(self, event):
        self.guide.leave()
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
