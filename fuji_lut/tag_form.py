"""采集面板的批次输入、配套色卡和入库名称预览。"""
from pathlib import Path

try:
    from PyQt6 import QtCore as C, QtWidgets as W
except ImportError:
    from PyQt5 import QtCore as C, QtWidgets as W

from . import tags, workflow


class TagFields:
    def __init__(self, panel):
        self.panel = panel
        self.saved = {}
        self.expected_sha = ""
        self.preview_record = {}
        self.generated = tags.new_tag()
        self.issued = {self.generated}
        self.row = W.QWidget()
        line = W.QHBoxLayout(self.row)
        line.setContentsMargins(0, 0, 0, 0)
        self.edit = W.QLineEdit(self.generated)
        self.edit.setAccessibleName("批次 Tag")
        self.edit.setPlaceholderText("如 租机A，留空自动命名")
        self.edit.setToolTip("每批使用一个名称。相同机型、色卡和 Tag 可续采。最多 20 个字符。")
        self.fresh = W.QPushButton("新批次")
        self.fresh.setToolTip("换一个批次名称，保留当前色卡")
        self.recent = W.QPushButton("历史…")
        self.menu = W.QMenu(self.recent)
        self.recent.setMenu(self.menu)
        self.menu.aboutToShow.connect(self._history)
        self.fresh.clicked.connect(self.new)
        line.addWidget(self.edit, 1)
        for button in (self.fresh, self.recent):
            button.setAutoDefault(False)
            line.addWidget(button)
        panel.form.addRow("批次 Tag", self.row)
        self.origin = W.QComboBox()
        for code, title in tags.ORIGINS.items():
            self.origin.addItem(title, code)
        self.origin.setCurrentIndex(self.origin.findData("other"))
        self.origin.setAccessibleName("新色卡模板来源")
        self.source = W.QLabel()
        self.example = W.QLabel()
        for widget in (self.source, self.example):
            widget.setTextFormat(getattr(C.Qt, "TextFormat", C.Qt).PlainText)
            widget.setWordWrap(True)
        panel.form.addRow("模板来源", self.origin)
        panel.form.addRow("色卡来源", self.source)
        panel.form.addRow("入库名称", self.example)
        self.edit.textChanged.connect(self._preview)

    def bind(self):
        p = self.panel
        p.film.currentTextChanged.connect(self._preview)
        p.raf.textChanged.connect(self._changed)

    def switch(self, old, model):
        self.saved[old] = self.edit.text(), self.origin.currentIndex(), self.expected_sha, self.generated
        text, origin, self.expected_sha, self.generated = self.saved.get(
            model, (self.generated, self.origin.findData("other"), "", self.generated))
        self.edit.setText(text)
        self.origin.setCurrentIndex(origin)

    def new(self):
        p = self.panel
        # 连点两次仍须得到新名称，不能绕回首个批次。
        base = name = tags.new_tag()
        self.issued.add(self.edit.text())
        serial = 1
        while name in self.issued:
            serial += 1
            name = f"{base}-{serial}"
        self.issued.add(name)
        self.generated = name
        self.edit.setText(name)
        self.edit.selectAll()
        self.edit.setFocus()
        self.expected_sha = ""
        p.jpeg.clear()
        p.jpeg_folder.clear()
        p.resume.setChecked(True)

    def _history(self):
        p = self.panel
        self.menu.clear()
        builtin = workflow.CHARTS / p._model / workflow.TARGET
        try:
            card = workflow.manifest(builtin)
            title = f"使用内置色卡 · {card['chart_tag']}"
        except (OSError, ValueError, KeyError):
            title = "使用内置色卡"
        action = self.menu.addAction(title)
        action.setEnabled(builtin.is_file())
        action.triggered.connect(lambda: p.raf.setText(str(builtin)))
        self.menu.addSeparator()
        try:
            entries = tags.history(Path(p.output.text().strip() or workflow.ROOT).expanduser(), p._model)
        except (OSError, ValueError, RuntimeError) as exc:
            self.menu.addAction(str(exc)).setEnabled(False)
            return
        if not entries:
            self.menu.addAction("当前保存位置没有本机型的历史批次").setEnabled(False)
        for entry in entries:
            title = f"{tags.label(entry)}   ·   {entry['chart_sha256'][:8]}"
            action = self.menu.addAction(title.replace("&", "&&"))
            action.triggered.connect(lambda _, item=entry: self.restore(item))

    def restore(self, entry):
        p = self.panel
        source = entry["source"] or workflow.CHARTS / p._model / workflow.TARGET
        p.raf.setText(str(source))
        self.edit.setText(entry["batch_tag"])
        self.expected_sha = entry["chart_sha256"]
        p.jpeg.clear()
        p.jpeg_folder.clear()
        p.resume.setChecked(True)
        p.status.setText(f"已选择 {p._model} · {tags.label(entry)}，开始时核对色卡摘要。")

    def _changed(self):
        if self.panel.model.currentText() != self.panel._model:
            return
        self.expected_sha = ""
        if not self.waiting and self.row.isVisibleTo(self.panel.section.body):
            self.refresh(changed=True)

    def _show(self, field, visible):
        self.panel.form.labelForField(field).setVisible(visible)
        field.setVisible(visible)

    def show(self, *, enabled, waiting, preparing):
        self.preparing = preparing
        self.waiting = waiting
        self._show(self.row, enabled)
        self.recent.setVisible(not waiting and not preparing)
        self._show(self.example, enabled and not waiting and not preparing)
        self._show(self.origin, False)
        self._show(self.source, False)
        if enabled and not waiting:
            self.refresh()

    def refresh(self, changed=False):
        p = self.panel
        path = Path(p.raf.text().strip())
        template = self.preparing or path.name != workflow.TARGET
        self._show(self.origin, template)
        self._show(self.source, not template)
        self.preview_record = {}
        if not template:
            try:
                card = workflow.manifest(path.expanduser())
                if card["model"] != p._model:
                    self.source.setText(f"当前文件属于 {card['model']}，请选择 {p._model} 色卡。")
                    self.example.setText("机型不匹配")
                    return
                self.preview_record = card
                source = card.get("chart_source") or "旧版色卡，来源未记录"
                self.source.setText(f"{card['chart_tag']} · {source}" if card.get("chart_tag") else source)
                if changed and card.get("batch_tag") and self.edit.text() == self.generated:
                    self.edit.setText(card["batch_tag"])
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                self.source.setText("请检查色卡与配套的 capture.json")
        self._preview()

    def _preview(self):
        if not self.preview_record:
            self.example.setText("制卡后按批次、来源和胶片命名")
            return
        try:
            record = tags.with_batch(self.preview_record, self.edit.text() or self.generated)
            single = self.panel.action.currentData() in ("capture", "finish")
            film = self.panel.film.currentText() if single else workflow.DEFAULT
            self.example.setText("本地 · " + tags.cube_stem(record, film))
        except (ValueError, KeyError, TypeError) as exc:
            self.example.setText(str(exc))
