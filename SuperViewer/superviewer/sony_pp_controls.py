"""调色页的 Sony PP 实验性处理层。折叠、浏览和对照均不提交配方。"""
from __future__ import annotations

from dataclasses import replace
from functools import partial

try:
    from PyQt6.QtCore import Qt, QSignalBlocker
    from PyQt6.QtWidgets import QCheckBox, QDoubleSpinBox, QFileDialog, QLabel, QPushButton
except ImportError:
    from PyQt5.QtCore import Qt, QSignalBlocker
    from PyQt5.QtWidgets import QCheckBox, QDoubleSpinBox, QFileDialog, QLabel, QPushButton

from app_common.collapsible_section import CollapsibleSection
from app_common.photo_edit.qt_controls import ScalarEditor
from .denoise_strength_fields import strength_editor
from .photo_edit_forms import form_layout
from .sony_look_controls import _block, _combo, _row
from .sony_look_worker import NO_LOOK, RAW_BASE_LABEL
from .sony_look_xmp import read_look, save_look
from .sony_pp import FIELDS, PRESETS, PictureProfile, preset_label
from .sony_pp_live import LivePP
from .sony_pp_balance import supports_balance


class _Note(QLabel):
    """嵌套的表单有时按单行提示分配高度，按实际栏宽为每行说明留出空间。"""

    def __init__(self, parent, text=""):
        super().__init__(text, parent)
        self.setTextFormat(getattr(Qt, "TextFormat", Qt).PlainText)
        self.setWordWrap(True)
        self.setMinimumWidth(0)

    def _fit_text(self):
        # heightForWidth 会计入旧的最小高度，先解除它才能在侧栏变宽时缩回。
        self.setMinimumHeight(0)
        if self.text() and self.width() > 0:
            self.setMinimumHeight(self.heightForWidth(self.width()))

    def setText(self, text):
        if text != self.text():
            super().setText(text)
            self._fit_text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._fit_text()


class PPControls:
    def __init__(self, section):
        self.section = section
        self.live = LivePP(section)
        self.value = self.dialog = None
        self.group = CollapsibleSection("Sony PP 模拟 · 实验性", section, expanded=False)
        body = self.group.body
        form = form_layout(body)
        self.enabled = QCheckBox("启用", body)
        self.enabled.setAccessibleName("启用 Sony PP 模拟")
        self.choice = _combo(body, "PP 预设", 12)
        self.choice.addItem("关闭", "")
        for key in PRESETS:
            self.choice.addItem(preset_label(key), key)
        self.choice.addItem("自定义", "custom")
        form.addRow(self.enabled, self.choice)
        self.strength = strength_editor(body, "PP 强度", 100)
        form.addRow("PP 强度", self.strength)
        self.wb = QCheckBox("使用配方白平衡", body)
        self.reset = QPushButton("恢复预设", body)
        self.reset.setToolTip("恢复当前预设的菜单参数和 100% 强度，保留白平衡开关。")
        form.addRow(_row(body, self.wb, self.reset, wrap=True))
        self.summary = _Note(body)
        form.addRow(self.summary)
        self.standard = QPushButton("改用标准 RAW 显影", body)
        self.standard.setToolTip("明确选择无机内外观的标准显影，保留当前品牌 LUT、基础校色和降噪强度。")
        form.addRow(self.standard)
        self.advanced = CollapsibleSection("高级参数", body, expanded=False)
        self.fields = {}
        self._build_fields()
        form.addRow(self.advanced)

        self.compare = QPushButton("四图对照", body)
        self.compare.setToolTip("对照原始显影、仅品牌 LUT、仅 PP 和 PP + LUT。滚轮缩放，拖动平移。")
        self.save = QPushButton("保存到 XMP", body)
        self.save.setToolTip("将当前配方保存到所用 ARW 或 HEIF 的同名 XMP，替换上一次手动保存的同类外观。")
        self.load = QPushButton("恢复 XMP", body)
        self.load.setToolTip("恢复当前 ARW 或 HEIF 同名 XMP 中手动保存的配方。")
        self.import_xmp = QPushButton("从 XMP 导入…", body)
        self.import_xmp.setToolTip("从原片或已导出成片的 XMP 读取显影配方，应用于当前照片。")
        # 四图对照与 XMP 操作属于整个显影配方，关闭 PP 时也可使用。
        self.xmp_row = _row(section.recipe_area, self.save, self.load, self.import_xmp, wrap=True)
        self.xmp_row.hide()
        self.choice.currentIndexChanged.connect(self._choose)
        self.enabled.toggled.connect(self._toggle)
        self.reset.clicked.connect(self._reset)
        self.strength.changed.connect(self._strength)
        self.wb.toggled.connect(self._balance)
        self.standard.clicked.connect(self._standard)
        self.compare.clicked.connect(self._compare)
        self.save.clicked.connect(self._save)
        self.load.clicked.connect(lambda: self._load(section.raw))
        self.import_xmp.clicked.connect(self._import)

    def _build_fields(self):
        body = self.advanced.body
        form = form_layout(body)
        form.setHorizontalSpacing(4)
        for key, (label, low, *options) in FIELDS.items():
            if key == "detail":
                form.addRow(_Note(body, "细节仅记录到配方，不参与渲染。锐化请在「降噪与细节」中调整。"))
            if isinstance(low, str):
                widget = _combo(body, label, 7)
                widget.addItems([low, *options])
                widget.currentTextChanged.connect(partial(self._edit, key))
            elif key in ("ab", "gm"):
                widget = QDoubleSpinBox(body)
                widget.setRange(low, options[0])
                widget.setDecimals(2)
                widget.setSingleStep(.25)
                widget.setKeyboardTracking(False)
                widget.valueChanged.connect(partial(self._edit, key))
            else:
                widget = ScalarEditor(low, options[0], parent=body)
                widget.spin.setAccessibleName(label + "数值")
                widget.slider.setAccessibleName(label + "滑块")
                widget.changed.connect(partial(self._edit, key))
            widget.setAccessibleName(label)
            self.fields[key] = widget
            form.addRow(label, widget)

    def restore(self, value):
        self.value = value
        pp = value or PictureProfile.select(enabled=False)
        selected = ("custom" if pp.custom else pp.preset) if pp.enabled else ""
        with _block(self.enabled, self.choice, self.wb):
            self.enabled.setChecked(pp.enabled)
            self.choice.setCurrentIndex(self.choice.findData(selected))
            self.wb.setChecked(pp.use_wb)
        self.strength.set_value(pp.strength)
        for key, widget in self.fields.items():
            number = getattr(pp.params, key)
            with QSignalBlocker(widget):
                if isinstance(widget, ScalarEditor):
                    widget.set_value(number if number is not None else (75 if key == "point_pct" else 4))
                elif isinstance(widget, QDoubleSpinBox):
                    widget.setValue(number)
                else:
                    widget.setCurrentText(number)
            if key in ("point_pct", "slope"):
                widget.setEnabled(pp.params.knee == "Manual")
            if key in ("vh", "bw", "limit", "crispening", "highlight"):
                widget.setEnabled(pp.params.adjust == "Manual")

    def sync(self, enabled):
        s, pp = self.section, self.value
        self.group.setEnabled(enabled)
        active = bool(pp and pp.enabled)
        self.group.setTitle(f"Sony PP · {pp.label} {pp.strength}%" if active else "Sony PP 模拟 · 实验性")
        mode, look = s.mode.currentData(), s.look.currentData()
        standard = supports_balance(mode, look)
        self.standard.setVisible(not standard and mode in ("raw", "denoise") and bool(look))
        self.standard.setText("改用无机内外观" if mode == "denoise" else "改用标准 RAW 显影")
        self.strength.setEnabled(active)
        self.wb.setVisible(mode != "heif")
        self.wb.setEnabled(active and standard)
        self.advanced.setEnabled(active)
        self.reset.setEnabled(active)
        self.compare.setEnabled(enabled and s._selection() is not None and s.preview_check.isChecked())
        self.xmp_row.setEnabled(enabled)
        self.save.setEnabled(s._selection() is not None and not any(
            kind == "pp-save" for kind, _, _ in s._helpers.values()))
        lines = []
        if active:
            brand = s.brand.currentText() if s.brand.currentData() else ""
            label = f"{pp.label} {pp.strength}%" if pp.strength else "PP 0% · 已旁路"
            if brand:
                label += f" → {brand} {int(s.brand_strength.value())}%"
            lines.append(label)
            wb = "使用配方白平衡近似" if pp.active and pp.use_wb and standard else "保留当前白平衡"
            result = s.current_result()
            if result and "保留原照白平衡" in result.detail:
                wb = "白点不可用，保留原照白平衡"
            lines.append(f"参考 {pp.params.balance_label}，{wb}。")
            if pp.params.knee == "Auto" and pp.params.gamma == "Still" or pp.params.slope == 5:
                lines.append("膝点旁路。")
        if mode == "heif" and active:
            lines.append("PP 会叠加在已显影的成片上。")
        elif look and not standard and mode != "heif":
            lines.append("机内外观、按拍摄时或外部成片可能已调色。启用 PP 会额外叠加，无法可靠换算白点。")
        self.summary.setText("\n".join(lines))
        self.summary.setVisible(bool(lines))

    def _change(self, value, *, interactive=False):
        if self.value != value:
            self.restore(value)
            self.section._settings_changed(interactive_pp=interactive)
            if interactive:
                self.live.request()

    def _toggle(self, enabled):
        self._change(replace(self.value or PictureProfile.select(), enabled=enabled))

    def _choose(self):
        key = self.choice.currentData()
        if not key:
            self._toggle(False)
        elif key == "custom":
            self._change(replace(self.value or PictureProfile.select(), enabled=True, custom=True))
            self.advanced.set_expanded(True)
        else:
            self._change(PictureProfile.select(key, use_wb=bool(self.value and self.value.use_wb)))

    def _reset(self):
        self._change(PictureProfile.select(self.value.preset, use_wb=self.value.use_wb))

    def _strength(self, amount, committed):
        self._change(replace(self.value, strength=int(amount)), interactive=True)

    def _balance(self, checked):
        self._change(replace(self.value, use_wb=checked))

    def _edit(self, key, value, committed=True):
        if key in ("ab", "gm"):
            value = round(value * 4) / 4
            with QSignalBlocker(self.fields[key]):
                self.fields[key].setValue(value)
        elif not isinstance(value, str):
            value = int(value)
        self._change(replace(self.value, custom=True, params=self.value.params.edit(key, value)), interactive=True)

    def _standard(self):
        s = self.section
        if s.look.findData(NO_LOOK) < 0:
            s.look.addItem(RAW_BASE_LABEL, NO_LOOK)
        s.look.setCurrentIndex(s.look.findData(NO_LOOK))

    def _compare(self):
        from .sony_pp_compare import PPComparison
        s = self.section
        if self.dialog is None:
            self.dialog = PPComparison(s)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.canvas.setFocus()
        s._look_activated()
        self.dialog.refresh()

    def close_comparison(self):
        if self.dialog is not None:
            self.dialog.close()

    def _save(self):
        s = self.section
        try:
            recipe = s.extra.value()
        except ValueError as exc:
            s._message(str(exc))
            return
        self.save.setEnabled(False)
        s.background("pp-save", partial(save_look, s.raw, recipe), lambda name: s._message(f"外观配方已保存到 {name}"))

    def _load(self, path):
        s = self.section
        if not path:
            return

        def ready(recipe):
            if s.exporting:
                return
            try:
                s.extra.apply(recipe)
                s.extra.mark_custom()
            except ValueError as exc:
                s._message(str(exc))

        s.background("pp-load", partial(read_look, path, prefer_heif=s.mode.currentData() == "heif"), ready)

    def _import(self):
        s = self.section
        revision = s._revision
        path, _ = QFileDialog.getOpenFileName(s, "导入显影配方", str(s.raw.parent), "XMP (*.xmp *.XMP)")
        if path and revision == s._revision and not s._closing:
            self._load(path)
