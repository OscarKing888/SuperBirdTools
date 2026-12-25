"""调色页的显影配方、主体和双层 LUT 控件。折叠或展开只改变显隐。"""
from __future__ import annotations

from contextlib import ExitStack
import sqlite3

try:
    from PyQt6.QtCore import QSignalBlocker, Qt
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QPushButton,
                                  QSizePolicy, QWidget)
except ImportError:
    from PyQt5.QtCore import QSignalBlocker, Qt
    from PyQt5.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QPushButton,
                                  QSizePolicy, QWidget)

from image_denoise.adaptive_detail import ADAPTIVE_ID
from image_denoise.detail_preset import PRESET_ID

from .denoise_strength_fields import strength_editor
from .filter_controls import FilterFlowLayout
from .sony_look_library import clean_name, preferences, save_recipe, set_capacity
from .sony_look_profile import PROFILE_KEY, PROFILE_LABEL
from .sony_look_recipe import BUILTIN_RECIPES, DEFAULT_LAYERS, LookLayers, LookRecipe


def _row(parent, *items, wrap=False):
    box = QWidget(parent)
    layout = FilterFlowLayout(box) if wrap else QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    for item in items:
        layout.addWidget(item)
    return box


def _combo(parent, label, minimum=8):
    box = QComboBox(parent)
    box.setAccessibleName(label)
    box.setSizeAdjustPolicy(getattr(QComboBox, "SizeAdjustPolicy", QComboBox).AdjustToMinimumContentsLengthWithIcon)
    box.setMinimumContentsLength(minimum)
    box.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Expanding, box.sizePolicy().verticalPolicy())
    box.setMinimumWidth(0)
    return box


def _block(*items):
    stack = ExitStack()
    for control in items:
        stack.enter_context(QSignalBlocker(control))
    return stack


class LookControls:
    def __init__(self, section):
        self.section = section
        self.personal = {}
        self.favorites = set()
        p = section.recipe_area
        self.recipe = _combo(p, "显影配方", 10)
        self.save = QPushButton("存为…", p)
        self.save.setToolTip("保存降噪和外观设置，供其他照片使用。下方调色步骤另行保存。")
        self.xmp = QPushButton("XMP", p)
        self.xmp.setCheckable(True)
        self.xmp.setToolTip("显影配方的保存、恢复与导入，包含降噪、PP 和风格。")
        self.recipe_row = _row(p, self.recipe, self.save, self.xmp)
        self.name = QLineEdit(p)
        self.name.setPlaceholderText("输入新配方名称")
        self.name.setAccessibleName("配方名称")
        self.confirm = QPushButton("保存", p)
        self.delete = QPushButton("删除", p)
        self.editor = _row(p, self.name, self.confirm, self.delete)
        self.editor.hide()
        self._confirming = None

        p = section.denoise_group.body
        self.recommend = QPushButton("推荐降噪", p)
        self.cache_toggle = QCheckBox("磁盘缓存设置", p)
        self.cache_toggle.toggled.connect(section._controls)
        self.tools = _row(p, self.recommend, self.cache_toggle, wrap=True)
        self.recommend.setToolTip("在后台测量 ISO、暗部噪声和局部纹理，点击后应用推荐参数。")
        self.subject = QCheckBox("智能主体保护", p)
        self.subject.setToolTip("保护鸟体纹理，按局部反差调整锐化。未检出鸟时沿用全图设置。")
        self.background = strength_editor(p, "背景降噪", 90)
        self.background.setToolTip("平坦背景的亮度降噪上限。树枝等有纹理区域会适当减弱。")
        self.refine = QCheckBox("SAM 精修", p)
        self.refine.setToolTip("使用已安装的 sam2.1_b.pt 精修鸟体边缘，缺少时保留 YOLO 分割。")
        self.mask = QCheckBox("查看蒙版", p)
        self.mask.setToolTip("仅在当前主图上以红色显示受保护区域，不写入导出成片。")
        self.mask_row = _row(p, self.refine, self.mask, wrap=True)
        self.capacity = _combo(p, "降噪磁盘缓存")
        self.capacity.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Minimum,
                                    self.capacity.sizePolicy().verticalPolicy())
        self.capacity.addItem("仅当前照片", 0)
        for size in (2, 5, 10, 20, 50, 100):
            self.capacity.addItem(f"上限 {size} GB", size)
        self.capacity.setToolTip("可选保存本机模型预测，切图后可复用。与源图分开保存，超出上限时清理最久未用的缓存。")
        self.clear = QPushButton("清除", p)
        self.clear.setToolTip("只清除 SuperViewer 的跨照片降噪缓存，不改原片、成片或 XMP。")
        self.cache_row = _row(p, self.capacity, self.clear)

        p = section.lut_group.body
        self.base = _combo(p, "基础色彩配置", 15)
        self.base.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Minimum,
                                self.base.sizePolicy().verticalPolicy())
        self.base.addItem("无", "")
        self.base.setToolTip("显影后先校色，再叠加品牌风格。个人 sRGB 校色表须匹配机型和白平衡。"
                             "安装匹配的 Camera Raw 配置后，A1M2 支持本机 Adobe Color 近似。")
        self.base_strength = strength_editor(p, "配置强度", 100)
        self.import_base = QPushButton("导入基础校色 .cube…", p)
        self.import_base.clicked.connect(lambda: section._choose_lut(base=True))
        self.more = QCheckBox("混合与校色", p)
        self.gallery_toggle = QCheckBox("浏览风格", p)
        self.switches = _row(p, self.gallery_toggle, section.import_button, self.more, wrap=True)
        self.layer_button = QPushButton("附加 LUT 调色步骤…", p)
        self.layer_button.setToolTip("在下方有序调色步骤中再叠加一层 LUT，可独立关闭、移动和撤销。")
        self.color = strength_editor(p, "色彩强度", 100)
        self.light = strength_editor(p, "明暗强度", 100)
        self.highlights = QCheckBox("保护高光", p)
        self.keep = QCheckBox("保护主体原色", p)
        self.keep.setToolTip("在鸟体内保留基础校色的色差。明暗仍受明暗强度控制。")
        self.protection = _row(p, self.highlights, self.keep, wrap=True)

        p = section.output_area
        self.compare = QCheckBox("对比", p)
        self.preview_row = _row(p, section.preview_check, self.compare, wrap=True)

        self._reload_recipes()
        self.recipe.activated.connect(self.apply_current)
        self.save.clicked.connect(self.show_editor)
        self.name.textChanged.connect(self.reset_actions)
        self.delete.clicked.connect(lambda: self.edit_recipe(True))
        self.confirm.clicked.connect(lambda: self.edit_recipe(False))
        self.name.returnPressed.connect(lambda: self.edit_recipe(False))
        self.more.toggled.connect(section._controls)
        self.capacity.currentIndexChanged.connect(self._cache_changed)
        self.clear.clicked.connect(lambda: section.clear_cache(0))
        self.recommend.clicked.connect(section.recommend_settings)
        self.base.currentIndexChanged.connect(self._base_changed)
        self.base.activated.connect(section._look_activated)
        for control in (self.background, self.base_strength, self.color, self.light):
            control.changed.connect(section._settings_changed)
        for control in (self.subject, self.refine, self.keep, self.highlights):
            control.toggled.connect(section._settings_changed)

    def _cache_changed(self):
        size = self.capacity.currentData()
        try:
            set_capacity(size)
        except (OSError, sqlite3.Error) as exc:
            self.section._message(f"无法保存缓存设置（{exc}）")
            return
        self.section.clear_cache(size)

    def reload(self):
        try:
            self.personal, self.favorites, size = preferences()
        except (OSError, sqlite3.Error) as exc:
            self.section._message(f"无法读取个人配方（{exc}）")
            return
        self._reload_recipes()
        with QSignalBlocker(self.capacity):
            self.capacity.setCurrentIndex(self.capacity.findData(size))

    def set_profile(self, available):
        with QSignalBlocker(self.base):
            index = self.base.findData(PROFILE_KEY)
            if available and index < 0:
                self.base.insertItem(1, PROFILE_LABEL, PROFILE_KEY)
                self.base.setItemData(1, "按原照白平衡估算。选择后将使用标准 RAW 显影或仅降噪，关闭机内外观。",
                                      getattr(Qt, "ItemDataRole", Qt).ToolTipRole)
            elif not available and index >= 0:
                if self.base.currentData() == PROFILE_KEY:
                    self.base.setCurrentIndex(0)
                self.base.removeItem(index)

    def _base_changed(self):
        s = self.section
        if s._import_job and s._import_target is self.base:
            s._import_origin = None
        if self.base.currentData() == PROFILE_KEY:
            with QSignalBlocker(s.look):
                s.look.setCurrentIndex(s.look.findData("none"))
        s._settings_changed()

    def _reload_recipes(self):
        with QSignalBlocker(self.recipe):
            self.recipe.clear()
            self.recipe.addItem("自定义", "")
            for name in (*BUILTIN_RECIPES, *self.personal):
                recipe = self.personal.get(name) or BUILTIN_RECIPES[name]
                direct = self.section.mode.currentData() == "heif"
                if (direct and not recipe.supports_heif) or (not direct and recipe.mode == "heif"):
                    continue
                if (name in BUILTIN_RECIPES and BUILTIN_RECIPES[name].layers.base_lut == PROFILE_KEY
                        and self.base.findData(PROFILE_KEY) < 0):
                    continue
                self.recipe.addItem(name, name)
                self.recipe.setItemData(self.recipe.count() - 1, name, getattr(Qt, "ItemDataRole", Qt).ToolTipRole)

    def add_local(self, labels):
        with QSignalBlocker(self.base):
            for key, label in labels.items():
                i = self.base.findData(key)
                if i < 0:
                    self.base.addItem(label, key)
                    i = self.base.count() - 1
                else:
                    self.base.setItemText(i, label)
                self.base.setItemData(i, label, getattr(Qt, "ItemDataRole", Qt).ToolTipRole)

    def layer_values(self, active=True):
        s = self.section
        brand = not active or bool(s.brand.currentData())
        adaptive = s.detail_check.isChecked() and s.detail_style.currentData() == ADAPTIVE_ID
        detail = self.subject.isChecked() and (not active or adaptive)
        keep = brand and self.keep.isChecked()
        return LookLayers(base_lut=self.base.currentData() or "", pp=s.pp.value,
                          base_strength=int(self.base_strength.value()) if self.base.currentData() or not active else 100,
                          color=int(self.color.value()) if brand else 100,
                          light=int(self.light.value()) if brand else 100,
                          highlights=brand and self.highlights.isChecked(), protect_color=keep, protect_detail=detail,
                          background=int(self.background.value()) if detail or not active else 90,
                          refine=self.refine.isChecked() and (not active or detail or keep))

    def restore(self, layers=DEFAULT_LAYERS):
        self.section.pp.restore(layers.pp)
        with _block(self.base, self.subject, self.keep, self.highlights, self.refine):
            self.base.setCurrentIndex(max(0, self.base.findData(layers.base_lut)))
            self.base_strength.set_value(layers.base_strength)
            self.color.set_value(layers.color)
            self.light.set_value(layers.light)
            self.background.set_value(layers.background)
            self.subject.setChecked(layers.protect_detail)
            self.keep.setChecked(layers.protect_color)
            self.highlights.setChecked(layers.highlights)
            self.refine.setChecked(layers.refine)

    def value(self):
        s = self.section
        selection = s._selection()
        if selection is None:
            raise ValueError("请先选择可用的原片、外观和像素来源")
        style = ("adaptive" if selection.sharpen is not None else "classic") if selection.detail_preset else "off"
        return LookRecipe(selection.mode, selection.look, *s._denoise_strengths(), style, int(s.sharpen.value()),
                          selection.brand_lut, int(s.brand_strength.value()), selection.layers, s.format.currentData())

    def mark_custom(self):
        if self.recipe.currentIndex() > 0:
            with QSignalBlocker(self.recipe):
                self.recipe.setCurrentIndex(0)

    def apply_current(self):
        name = self.recipe.currentData()
        if not name:
            return
        try:
            self.apply(self.personal.get(name) or BUILTIN_RECIPES[name])
        except ValueError as exc:
            self.mark_custom()
            self.section._message(str(exc))

    def apply(self, recipe):
        s = self.section
        if s.mode.currentData() == "heif":
            recipe = recipe.for_heif()
        elif recipe.mode == "heif":
            raise ValueError("请先选择 HIF / HEIF 成片，再应用此配方")
        if not s.raw or (recipe.mode == "acr" and not s._adobe.isEnabled()):
            raise ValueError("当前照片缺少该配方需要的原片或 ACR 信息")
        if recipe.look == "as-shot" and not s._as_shot_available:
            raise ValueError("当前照片没有可用的机内成片")
        if recipe.look not in ("none", "as-shot") and s.look.findData(recipe.look) < 0:
            raise ValueError("当前照片不支持配方中的机内外观")
        if recipe.layers.base_lut == PROFILE_KEY and self.base.findData(PROFILE_KEY) < 0:
            raise ValueError("需要 A1M2 原片和匹配的本机 Adobe Color 配置")
        if s.brand.findData(recipe.brand) < 0 or self.base.findData(recipe.layers.base_lut) < 0:
            raise ValueError("个人 LUT 缺失，请先重新导入原 .cube 文件")
        if recipe.mode == "external" and not s.external_field.text().strip():
            raise ValueError("请先指定这张照片的外部降噪成片")
        if s._import_job:
            s._import_origin = None
        with _block(s.mode, s.look, s.detail_check, s.detail_style, s.brand, s.preview_check, s.format):
            s.mode.setCurrentIndex(s.mode.findData(recipe.mode))
            s._update_source_looks()
            if recipe.look == "none" and s.look.findData("none") < 0:
                from .sony_look_worker import RAW_BASE_LABEL
                s.look.addItem(RAW_BASE_LABEL, "none")
            s.look.setCurrentIndex(s.look.findData(recipe.look))
            s.luma.set_value(recipe.luma)
            s.chroma.set_value(recipe.chroma)
            s.detail_check.setChecked(recipe.detail != "off")
            s.detail_style.setCurrentIndex(s.detail_style.findData(PRESET_ID if recipe.detail == "classic" else ADAPTIVE_ID))
            s.sharpen.set_value(recipe.sharpen)
            s.brand.setCurrentIndex(s.brand.findData(recipe.brand))
            s.brand_strength.set_value(recipe.strength)
            s.format.setCurrentIndex(s.format.findData(recipe.fmt))
            s.preview_check.setChecked(True)
            self.restore(recipe.layers)
        self.editor.hide()
        s._settings_changed(from_recipe=True)

    def show_editor(self):
        if not self.editor.isHidden():
            self.editor.hide()
            return
        name = self.recipe.currentData()
        self.name.setText(name if name in self.personal else "")
        self.reset_actions()
        self.editor.show()
        self.name.setFocus()
        self.name.selectAll()

    def reset_actions(self):
        self._confirming = None
        self.confirm.setText("保存")
        self.delete.setText("删除")
        self.delete.setVisible(self.name.text().strip() in self.personal)

    def edit_recipe(self, delete):
        try:
            name = clean_name(self.name.text())
            if name in self.personal and self._confirming != (name, delete):
                self.reset_actions()
                self._confirming = (name, delete)
                (self.delete if delete else self.confirm).setText("确认删除" if delete else "确认覆盖")
                return
            save_recipe(name, None if delete else self.value())
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.section._message(str(exc))
            return
        self.editor.hide()
        self.reload()
        if not delete:
            self.recipe.setCurrentIndex(self.recipe.findData(name))
        self.section._message(("已删除配方 " if delete else "已保存配方 ") + name)

    def visibility(self, show, enabled, adaptive):
        s = self.section
        brand = bool(s.brand.currentData())
        profile = self.base.findData(PROFILE_KEY)
        if profile >= 0:
            self.base.model().item(profile).setEnabled(s.mode.currentData() in ("denoise", "raw"))
        masks = (adaptive and self.subject.isChecked()) or (brand and self.keep.isChecked())
        more = self.more.isChecked()
        if not show:
            self.editor.hide()
        self.tools.setVisible(show)
        self.cache_toggle.setVisible(s.mode.currentData() == "denoise")
        s._row_visible(self.base, show and (more or bool(self.base.currentData())))
        self.layer_button.setVisible(show and more)
        self.subject.setVisible(adaptive and show)
        s._row_visible(self.background, show and adaptive and self.subject.isChecked())
        s._row_visible(self.mask_row, show and masks)
        s._row_visible(self.base_strength, show and bool(self.base.currentData()))
        self.import_base.setVisible(show and more)
        self.import_base.setEnabled(enabled and not s._import_job)
        for field in (self.protection, self.color, self.light):
            s._row_visible(field, show and more and brand)
        s._row_visible(self.cache_row, show and self.cache_toggle.isChecked() and s.mode.currentData() == "denoise")
        for control in (self.recipe_row, self.editor, self.tools, self.layer_button, self.base, self.base_strength, self.switches,
                        self.protection, self.background, self.color, self.light, self.subject, self.mask_row,
                        self.cache_row, self.compare):
            control.setEnabled(enabled)
        s.gallery.setEnabled(enabled and not s._import_job)
