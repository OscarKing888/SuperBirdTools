"""调色页单张与批量导出共用的参数快照和成片发布。"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from app_common.image_output_paths import ImageOutputOptions, output_directory
from app_common.image_processing_types import check_cancelled
from app_common.photo_edit.export import export_recipe
from app_common.photo_edit.storage import PhotoEditState, RecipeStore, fingerprint
from .photo_edit_sources import CameraRawInput, automatic_denoised_input
from .sony_look_recipe import LookRecipe
from .sony_look_task import export_look, NO_LOOK


@dataclass(frozen=True)
class PhotoExport:
    state: PhotoEditState
    options: ImageOutputOptions
    png_8bit: bool = False
    look: LookRecipe | None = None
    raw: Path | None = None
    external: Path | None = None

    @property
    def pure_denoise(self):
        look = self.look
        return (look is not None and look.mode == "denoise" and look.look == NO_LOOK
                and not look.brand and not look.layers.base_lut and not look.layers.active_pp
                and self.state.current.recipe.is_identity())

    def _state_for(self, source, cancelled):
        if source == Path(self.state.source):
            return self.state
        # 只迁移参数。每张照片的文件指纹、配对关系和降噪底图都必须独立验证。
        if self.look is None and self.state.current.mode == "denoised":
            state = RecipeStore().load(source)
            if state.current.mode != "denoised":
                entry = automatic_denoised_input(state, cancelled)
                if entry is None:
                    raise ValueError("未找到与此照片匹配的降噪版本")
                state.inputs[entry.key] = entry
                state.active = entry.key
        else:
            state = PhotoEditState(str(source), fingerprint(source))
        state.current.recipe = self.state.current.recipe
        return state

    def publish(self, source, cancelled, *, workspace=None, raw=None, label="", cache=None):
        """仅发布最后一步的结果。显影工作目录在调用结束前由任务持有。"""
        check_cancelled(cancelled)
        state = self._state_for(Path(source), cancelled)
        developed = None
        if self.look is not None:
            if workspace is None or raw is None:
                raise ValueError("缺少已选降噪或外观的显影结果")
            folder = Path(workspace.name)
            look = self.look
            strength = look.strength if look.brand else 100
            if state.current.recipe.is_identity():
                # 没有后续调整时，保留显影原位深、暗部量化和纯降噪来源标记。
                directory = output_directory(source, self.options)
                return export_look(raw, label, look.mode, look.fmt, str(directory), folder, cancelled,
                                   brand_lut=look.brand, brand_strength=strength)
            record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            developed = CameraRawInput(state.source, workspace, strength, (record["width"], record["height"]),
                                       label, output_format=look.fmt)
        return Path(export_recipe(state, self.options, cancelled=cancelled, developed=developed,
                                  asset_source=self.state.source, png_8bit=self.png_8bit, cache=cache))
