"""风格表单的富士胶片选择。每种胶片只占一行，选中的值始终是可显影的 LUT ID。"""
from __future__ import annotations

try:
    from PyQt6.QtCore import Qt, QSignalBlocker
    from PyQt6.QtWidgets import QComboBox, QPushButton
except ImportError:
    from PyQt5.QtCore import Qt, QSignalBlocker
    from PyQt5.QtWidgets import QComboBox, QPushButton

from fuji_lut.catalog import BUILTIN, BUILTIN_FILMS, XT5_FIT, FilmCatalog
from .photo_edit_forms import X100VI_CATEGORY
from .sony_look_controls import _combo, _row

SAME_FILM = "同胶片对比"
BATCH_FILMS = "本批胶片"
_TIP = getattr(Qt, "ItemDataRole", Qt).ToolTipRole


class FujiStylePicker:
    def __init__(self, section, form):
        self.s = section
        box = section.brand
        self.rows = {film: box.findData(key) for key, film in BUILTIN_FILMS.items()}
        self.heading = box.findText(X100VI_CATEGORY)
        self.builtin_count = box.count()
        self.labels = {}
        self.titles = {}
        self.catalog = FilmCatalog({}, {})
        self.active = BUILTIN
        self.last = {}
        self.shown = None
        parent = section.lut_group.body
        self.model = _combo(parent, "富士机型")
        self.batch = _combo(parent, "批次 Tag", 16)
        self.previous = QPushButton("上一组", parent)
        self.following = QPushButton("下一组", parent)
        self.compare = QPushButton(SAME_FILM, parent)
        self.actions = _row(parent, self.previous, self.following, self.compare, wrap=True)
        form.addRow("机型", self.model)
        form.addRow("批次 Tag", self.batch)
        form.addRow(self.actions)
        self.model.currentIndexChanged.connect(self._model_changed)
        self.batch.currentIndexChanged.connect(self._batch_changed)
        self.previous.clicked.connect(lambda: self.step(-1))
        self.following.clicked.connect(lambda: self.step(1))
        self.compare.clicked.connect(self._compare)
        self.previous.setToolTip("保留当前胶片，切换到上一台机身或批次")
        self.following.setToolTip("保留当前胶片，切换到下一台机身或批次")
        self.compare.setToolTip("并排预览同一胶片在各机型和批次中的效果，跟随主图缩放")
        with QSignalBlocker(box):
            self._project(BUILTIN)

    def description(self, key):
        name = self.s.brand_labels[key]
        entry = self.catalog.entries.get(key)
        if entry and entry[0] == XT5_FIT:
            return name + "\n根据 X-T5 的 6 张日光 RAW 与各胶片的机身 JPEG 拟合。与 DR100 色卡采集条件不同。"
        title = self.titles.get(key, "")
        if key in self.catalog.entries and title and title not in name:
            return f"{name}\n{title}"
        return name

    def reload(self, labels, titles=None):
        """同一份个人库只建一次索引。改名后继续按文件头中的原始机型和批次归组。"""
        titles = {k: v for k, v in (self.titles if titles is None else titles).items() if k in labels}
        if self.labels == labels and self.titles == titles:
            return
        self.labels, self.titles = dict(labels), titles
        self.catalog = FilmCatalog(labels, titles)
        self.shown = None
        box = self.s.brand
        current = box.currentData()
        with QSignalBlocker(box):
            while box.count() > self.builtin_count:
                box.removeItem(box.count() - 1)
            box.setSizeAdjustPolicy(getattr(QComboBox, "SizeAdjustPolicy", QComboBox).AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(16)
            for key, name in labels.items():
                if key in self.catalog.entries:
                    continue
                if box.count() == self.builtin_count:
                    box.insertSeparator(box.count())
                box.addItem(name, key)
                box.setItemData(box.count() - 1, name, _TIP)
            self._project(self.active if self.active in self.catalog.groups else BUILTIN)
            self.select(current if current in self.s.brand_labels else "")

    def _project(self, group):
        """换机型时更新每个胶片选项指向的实际色表。缺项明确标出可用的备用来源。"""
        box = self.s.brand
        self.active = group
        self.last[group.model] = group
        multi = len(self.catalog.groups) > 1
        box.setItemText(self.heading, "富士胶片模拟" if multi else X100VI_CATEGORY)
        for film, row in self.rows.items():
            match = self.catalog.preferred(group.model, film, group) or BUILTIN
            key = self.catalog.groups[match][film]
            text = self.s.brand_labels[key] if not multi else f"富士 · {film}"
            if group != match:
                text += f"（{match.model if group.model != match.model else match.label}）"
            box.setItemText(row, text)
            box.setItemData(row, key)
            box.setItemData(row, self.description(key), _TIP)

    def select(self, key):
        """恢复配方、选缩略图和切换组共用同一入口。一个选择只提交一次显影。"""
        box = self.s.brand
        before = box.currentData()
        with QSignalBlocker(box):
            if key in self.catalog.entries:
                group, _ = self.catalog.entries[key]
                if group != self.active:
                    self._project(group)
            index = box.findData(key)
            box.setCurrentIndex(max(0, index))
        if before != box.currentData() and not box.signalsBlocked():
            self.s._brand_changed()

    def sync(self, enabled):
        key = self.s.brand.currentData()
        found = self.catalog.entries.get(key)
        self.s._row_visible(self.model, bool(found))
        self.s._row_visible(self.batch, bool(found))
        self.actions.setVisible(bool(found) and len(self.catalog.groups) > 1)
        if not found:
            self.shown = None
            return
        group, film = found
        if key != self.shown:
            self.shown = key
            if group != self.active:
                with QSignalBlocker(self.s.brand):
                    self._project(group)
            with QSignalBlocker(self.model), QSignalBlocker(self.batch):
                self.model.clear()
                self.batch.clear()
                for model, groups in self.catalog.models.items():
                    present = any(film in self.catalog.groups[g] for g in groups)
                    self._option(self.model, model, model, present)
                    if model == group.model:
                        self.model.setCurrentIndex(self.model.count() - 1)
                        for candidate in groups:
                            lut = self.catalog.groups[candidate].get(film)
                            self._option(self.batch, candidate.label, lut, bool(lut))
                            if candidate == group:
                                self.batch.setCurrentIndex(self.batch.count() - 1)
            self.model.setToolTip(f"{group.model} · {film}。仅可选择已采集这款胶片的机型。")
            self.batch.setToolTip(self.description(key) + "\n可在「工具 → 富士 3D LUT 采集」添加批次。")
        self.model.setEnabled(enabled and self.model.count() > 1)
        self.batch.setEnabled(enabled and self.batch.count() > 1)
        self.actions.setEnabled(enabled and len(self.catalog.matches(film)) > 1)

    @staticmethod
    def _option(box, text, data, available):
        box.addItem(text if available else text + "（未采集）", data)
        item = box.model().item(box.count() - 1)
        item.setEnabled(available)
        item.setToolTip(item.text())

    def _model_changed(self):
        entry = self.catalog.entries.get(self.s.brand.currentData())
        model = self.model.currentData()
        if entry and model in self.catalog.models:
            group, film = entry
            target = self.catalog.preferred(model, film, group, self.last.get(model))
            if target:
                self.select(self.catalog.groups[target][film])

    def _batch_changed(self):
        if self.batch.currentData():
            self.select(self.batch.currentData())

    def step(self, direction):
        key = self.s.brand.currentData()
        if key in self.catalog.entries:
            choices = self.catalog.matches(self.catalog.entries[key][1])
            self.select(choices[(choices.index(key) + direction) % len(choices)])

    def _compare(self):
        self.s.gallery.category.setCurrentText(SAME_FILM)
        self.s.extra.gallery_toggle.setChecked(True)
