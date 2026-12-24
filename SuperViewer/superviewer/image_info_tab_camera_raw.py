"""Camera RAW: seven groups, with pixel work delegated to the shared controller."""
try:
    from PyQt6.QtCore import QSignalBlocker
    from PyQt6.QtWidgets import QCheckBox, QVBoxLayout, QWidget
except ImportError:
    from PyQt5.QtCore import QSignalBlocker
    from PyQt5.QtWidgets import QCheckBox, QVBoxLayout, QWidget

from app_common.photo_edit.catalog import camera_defaults
from .image_info_tab_photo_edit import ImageInfoTabPanel_PhotoEdit
from .photo_edit_forms import CameraRawForm
from .photo_edit_live import CAMERA_CURVE
from .sony_look_section import SonyLookSection


class ImageInfoTabPanel_CameraRaw(ImageInfoTabPanel_PhotoEdit):
    tab_title = "Camera RAW"

    def create_ui(self):
        super().create_ui()
        self.export_button.setText("导出调整…")
        self.export_button.setToolTip("在当前底图上依次应用 Camera RAW 调整和调色，导出完整效果。")

    def scroll_page(self):
        page = QWidget(self)
        body = QVBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        self.sony_looks = SonyLookSection(page)
        body.addWidget(self.sony_looks)
        body.addWidget(self.content)
        return page

    def _update_state(self):
        super()._update_state()
        self.sony_looks.setEnabled(not self.controller._file_busy and not self.controller.batch.locks(self.current_photo_path()))

    def refresh_ui(self):
        self.sony_looks.set_target(self.current_photo_path(), self._target_name)
        super().refresh_ui()

    def request_shutdown(self):
        self.sony_looks.request_shutdown()
        super().request_shutdown()

    def shutdown(self, *, wait_timeout_ms=0):
        looks_done = self.sony_looks.shutdown(wait_timeout_ms)
        return super().shutdown(wait_timeout_ms=wait_timeout_ms) and looks_done

    def create_editor(self,body):
        self.enabled = QCheckBox("启用 Camera RAW 调整",self)
        body.addWidget(self.enabled)
        self.form = CameraRawForm(self)
        self.bind_curve_histogram(self.form.curve_editor)
        body.addWidget(self.form)
        self.enabled.toggled.connect(self._enabled_changed)
        self.form.changed.connect(self._camera_changed)
        self.form.invalid.connect(lambda error:self._error_changed(self.current_photo_path(),error))

    def update_editor(self,recipe):
        with QSignalBlocker(self.enabled):
            self.enabled.setChecked(recipe.camera_enabled)
        self.form.setEnabled(recipe.camera_enabled)
        self.form.set_values(recipe.camera)

    def _enabled_changed(self,value):
        session = self._session()
        if session and not self._refreshing:
            recipe = session.state.current.recipe.validated()
            recipe.camera_enabled = value
            self.apply_recipe(recipe)

    def _camera_changed(self,value,commit):
        session = self._session()
        if session:
            recipe = session.state.current.recipe.validated()
            recipe.camera = value
            point_curve = self.form.edit_path == (self.form.channel_selector.currentData(),)
            self.apply_recipe(recipe, commit, curve_id=CAMERA_CURVE if point_curve else None)

    def reset_editor(self):
        session = self._session()
        if session:
            recipe = session.state.current.recipe.validated()
            recipe.camera = camera_defaults()
            recipe.camera_enabled = True
            self.apply_recipe(recipe)
