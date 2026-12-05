"""索尼创意外观的单图预览与导出窗口。"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

try:
    from PyQt6.QtCore import Qt, QProcess, QTimer
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                                 QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout)
except ImportError:
    from PyQt5.QtCore import Qt, QProcess, QTimer
    from PyQt5.QtGui import QPixmap
    from PyQt5.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                                 QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout)

MODES = {"raw": "RAW 原片", "denoise": "SuperViewer 降噪后应用外观",
         "external": "外部降噪成片", "acr": "Adobe Camera Raw 降噪设置"}
EXTERNAL_FILTER = "降噪成片 (*.png *.PNG *.tif *.TIF *.tiff *.TIFF *.dng *.DNG)"
EXTERNAL_SUFFIXES = {".png", ".tif", ".tiff", ".dng"}


def worker_command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--sony-look"]
    return [sys.executable, str(Path(__file__).resolve().parents[1] / "entry.py"), "--sony-look"]


class SonyLookDialog(QDialog):
    def __init__(self, photo, parent=None):
        super().__init__(parent)
        self.setWindowTitle("索尼创意外观")
        self.resize(850, 700)
        self.setMinimumSize(480, 420)
        photo = Path(photo)
        self.raw = photo if photo.suffix.lower() == ".arw" else None
        self.external = None if self.raw else photo
        self._temp = tempfile.TemporaryDirectory(prefix="superviewer-sony-")
        self.folder = Path(self._temp.name)
        self._preview = QPixmap()
        self._result = self._closing = False
        self._model = ""
        self._action = ""
        self._dest = None
        self._job = QProcess(self)
        self._job.finished.connect(self._finished)
        self._job.errorOccurred.connect(self._process_error)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.raw_label = QLabel(self)
        self.raw_pick = QPushButton("选择 ARW…", self)
        self.raw_pick.clicked.connect(self._choose_raw)
        row = QHBoxLayout()
        row.addWidget(self.raw_label, 1)
        row.addWidget(self.raw_pick)
        form.addRow("原始照片", row)
        self.mode = QComboBox(self)
        for key, label in MODES.items():
            self.mode.addItem(label, key)
        if self.external:
            self.mode.setCurrentIndex(self.mode.findData("external"))
        form.addRow("像素来源", self.mode)
        self.external_label = QLabel(self)
        self.external_pick = QPushButton("选择成片…", self)
        self.external_pick.clicked.connect(self._choose_external)
        row = QHBoxLayout()
        row.addWidget(self.external_label, 1)
        row.addWidget(self.external_pick)
        self.external_title = QLabel("降噪成片", self)
        form.addRow(self.external_title, row)
        self._adobe = self.mode.model().item(self.mode.findData("acr"))
        self._adobe.setEnabled(False)
        self.look = QComboBox(self)
        form.addRow("机内外观", self.look)
        layout.addLayout(form)
        self.canvas = QLabel(self)
        self.canvas.setAlignment(getattr(Qt, "AlignmentFlag", Qt).AlignCenter)
        ignored = getattr(QSizePolicy, "Policy", QSizePolicy).Ignored
        self.canvas.setSizePolicy(ignored, ignored)
        layout.addWidget(self.canvas, 1)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(getattr(Qt, "TextInteractionFlag", Qt).TextSelectableByMouse)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(self)
        roles = getattr(QDialogButtonBox, "ButtonRole", QDialogButtonBox)
        self.preview_button = buttons.addButton("预览", roles.ActionRole)
        self.save_button = buttons.addButton("导出…", roles.ActionRole)
        self.close_button = buttons.addButton("关闭", roles.RejectRole)
        self.preview_button.setDefault(True)
        self.preview_button.clicked.connect(self._render)
        self.save_button.clicked.connect(self._export)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.mode.currentIndexChanged.connect(self._changed)
        self.look.currentIndexChanged.connect(self._changed)
        self._changed()
        if self.raw:
            QTimer.singleShot(0, self._load)

    def _changed(self):
        self._result = False
        self._preview = QPixmap()
        self.canvas.clear()
        self.raw_label.setText(" · ".join(filter(None, (self._model, self.raw.name)))
                               if self.raw else "请选择这张成片对应的 ARW")
        self.raw_label.setToolTip(str(self.raw or ""))
        self.external_label.setText(self.external.name if self.external else "请选择同一张照片的成片")
        self.external_label.setToolTip(str(self.external or ""))
        external = self.mode.currentData() == "external"
        for widget in (self.external_title, self.external_label, self.external_pick):
            widget.setVisible(external)
        hints = {"acr": "使用本机 Photoshop 和 Camera Raw 读取同名 XMP 以及配套的 .acr 文件。",
                 "external": "请选择同一曝光、完整画幅的 PNG、TIFF 或降噪 DNG。颜色取自 ARW，细节取自成片。"}
        self.status.setText(hints.get(self.mode.currentData(), ""))
        self._controls()

    def _controls(self):
        idle = not self._action
        for widget in (self.mode, self.look, self.raw_pick, self.external_pick):
            widget.setEnabled(idle)
        ready = bool(self.raw and self.look.currentData() and (self.mode.currentData() != "external" or self.external))
        self.preview_button.setEnabled(idle and ready)
        self.save_button.setEnabled(idle and self._result)

    def _choose_raw(self):
        source = self.raw or self.external
        path, _ = QFileDialog.getOpenFileName(self, "选择配对的原始 ARW", str(source.parent), "索尼 RAW (*.arw *.ARW)")
        if path:
            self.raw = Path(path)
            self._load()

    def _choose_external(self):
        source = self.external or self.raw
        path, _ = QFileDialog.getOpenFileName(self, "选择外部降噪成片", str(source.parent), EXTERNAL_FILTER)
        if path:
            self.external = Path(path)
            self._changed()

    def _load(self):
        if not self.folder.is_dir():
            return
        self._model = ""
        self.look.clear()
        self._changed()
        self._start("catalogue", ["--raw", str(self.raw)], "正在读取这张 ARW 的外观列表…")

    def _render(self):
        mode = self.mode.currentData()
        args = ["--raw", str(self.raw), "--look", self.look.currentData(), "--mode", mode]
        if mode == "external":
            args += ["--external", str(self.external)]
        self._changed()
        self._start("render", args, "正在生成全分辨率预览…" if mode != "acr" else "正在使用本机 Camera Raw 显影…")

    def _export(self):
        suggested = self.raw.with_name(f"{self.raw.stem}-{self.look.currentText().split()[0]}.png")
        dest, selected = QFileDialog.getSaveFileName(self, "导出索尼创意外观", str(suggested),
                                                    "PNG (*.png);;TIFF (*.tif);;JPEG (*.jpg)")
        if dest:
            self._dest = Path(dest)
            if not self._dest.suffix:
                suffix = {"TIFF": ".tif", "JPEG": ".jpg"}.get(selected.split(" ")[0], ".png")
                self._dest = self._dest.with_suffix(suffix)
            self._start("export", ["--destination", str(self._dest)], "正在导出图像和 XMP…")

    def _start(self, action, args, message):
        self._action = action
        self._controls()
        for name in ("error.txt", "cancel"):
            (self.folder/name).unlink(missing_ok=True)
        self.status.setText(message)
        program, *prefix = worker_command()
        self._job.start(program, [*prefix, action, "--folder", str(self.folder), *args])

    def _process_error(self, error):
        errors = getattr(QProcess, "ProcessError", QProcess)
        if error == errors.FailedToStart:
            self._finished(-1, None)

    def _finished(self, code, _exit_status):
        action, self._action = self._action, ""
        if self._closing:
            super().reject()
            return
        try:
            if code != 0:
                error = self.folder / "error.txt"
                raise ValueError(error.read_text("utf-8") if error.is_file() else
                                 f"显影进程未完成（退出码 {code}）。{self._job.errorString()}")
            if action == "catalogue":
                info = json.loads((self.folder / "catalogue.json").read_text("utf-8"))
                self.look.blockSignals(True)
                try:
                    for key, label in info["looks"].items():
                        self.look.addItem(label + (" · 拍摄时" if key == info["shot"] else ""), key)
                    self.look.setCurrentIndex(self.look.findData(info["shot"]))
                finally:
                    self.look.blockSignals(False)
                self._adobe.setEnabled(bool(info.get("adobe")))
                self._adobe.setText(info.get("adobe") or "Adobe Camera Raw（缺少可用降噪设置）")
                self._adobe.setToolTip(info.get("adobe_unavailable", "使用本机 Photoshop 显影，并对照核验降噪效果"))
                if self.mode.currentData() == "acr" and not self._adobe.isEnabled():
                    self.mode.setCurrentIndex(self.mode.findData("raw"))
                self._model = info["model"]
                self.raw_label.setText(f'{self._model} · {self.raw.name}')
            elif action == "render":
                record = json.loads((self.folder / "result.json").read_text("utf-8"))
                self._preview = QPixmap(str(self.folder / "preview.png"))
                if self._preview.isNull():
                    raise ValueError("无法读取渲染预览")
                self._draw()
                self._result = True
                self.status.setText(f'{record["width"]} × {record["height"]}　{record["detail"]}')
            elif action == "export":
                self.status.setText(f"已导出 {self._dest}")
            if action == "catalogue":
                self.status.setText("请选择外观并点击预览。")
        except (ValueError, OSError, KeyError) as exc:
            self.status.setText(str(exc))
        self._controls()

    def _draw(self):
        if not self._preview.isNull():
            self.canvas.setPixmap(self._preview.scaled(self.canvas.size(),
                                  getattr(Qt, "AspectRatioMode", Qt).KeepAspectRatio,
                                  getattr(Qt, "TransformationMode", Qt).SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "canvas"):
            self._draw()

    def reject(self):
        if self._action:
            self._closing = True
            (self.folder / "cancel").touch()
            if self._action == "export" or (self._action == "render" and self.mode.currentData() == "acr"):
                self.status.setText("正在结束后台操作…")
                self.close_button.setEnabled(False)
            else:
                self._job.kill()
            return
        super().reject()

    def done(self, result):
        if not self._action:
            self._temp.cleanup()
        super().done(result)
