from __future__ import annotations

from birdstamp.constants import DEFAULT_TEMPLATE_NAME
from ..image_proc_context import ImageProcContext
from ..image_proc_option_choice import ImageProcOptionChoice
from ..image_proc_option_spec import ImageProcOptionSpec
from birdstamp.export_stage.constants import (
    STAGE_TEMPLATE_CROP_ID,
    _CENTER_MODE_BIRD,
    _CENTER_MODE_CUSTOM,
    _CENTER_MODE_FOCUS,
    _CENTER_MODE_IMAGE,
    _DEFAULT_TEMPLATE_CENTER_MODE,
)

from ._export_stage_core import export_stage_core
from .image_proc_stage import ImageProcStage


class ImageProcTemplateCropStage(ImageProcStage):
    stage_id = STAGE_TEMPLATE_CROP_ID
    label = "模板裁切"
    description = "根据模板比例、中心模式、照片级裁切框与留边设置生成裁切后的图像。"
    enabled_option_key = None
    enabled_by_default = True

    def parameter_options(self) -> tuple[ImageProcOptionSpec, ...]:
        from birdstamp.overlays.safe_area_options import current_options
        return (
            ImageProcOptionSpec(
                key="template_name",
                label="模板",
                value_type="template",
                default=DEFAULT_TEMPLATE_NAME,
                description="用于裁切参数、模板字段和照片级重载的当前模板。",
            ),
            ImageProcOptionSpec(
                key="ratio",
                label="裁切比例",
                value_type="ratio",
                default=None,
                description="模板裁切比例；原比例、不裁切和自由比例由现有 ratio 选项表达。",
            ),
            ImageProcOptionSpec(
                key="center_mode",
                label="中心模式",
                value_type="choice",
                default=_DEFAULT_TEMPLATE_CENTER_MODE,
                choices=(
                    ImageProcOptionChoice("图像中心", _CENTER_MODE_IMAGE),
                    ImageProcOptionChoice("焦点中心", _CENTER_MODE_FOCUS),
                    ImageProcOptionChoice("鸟体中心", _CENTER_MODE_BIRD),
                    ImageProcOptionChoice("自定义", _CENTER_MODE_CUSTOM),
                ),
            ),
            ImageProcOptionSpec(key="crop_padding_top", label="上留边", value_type="int", default=0),
            ImageProcOptionSpec(key="crop_padding_bottom", label="下留边", value_type="int", default=0),
            ImageProcOptionSpec(key="crop_padding_left", label="左留边", value_type="int", default=0),
            ImageProcOptionSpec(key="crop_padding_right", label="右留边", value_type="int", default=0),
            ImageProcOptionSpec(key="crop_padding_fill", label="留边颜色", value_type="color", default="#FFFFFF"),
            ImageProcOptionSpec(
                key="platform_safe_area", label="安全框组", value_type="choice", default="off",
                choices=tuple(ImageProcOptionChoice(label, value)
                              for value, label in current_options()['labels'].items()),
                description="全屏图在平台安全框内重新对齐布局、收紧间距及换行，不自动缩小；非全屏关闭。",
            ),
            ImageProcOptionSpec(key="dejitter_reference_enabled", label="参考区去抖动", value_type="bool",
                                default=False, description="导出前按源图参考区预计算裁切位移。"),
            ImageProcOptionSpec(key="dejitter_reference_strength", label="参考区补偿强度", value_type="int",
                                default=100, minimum=0, maximum=100, step=1,
                                description="0% 不补偿；100% 跟随参考区平移，不改变手动裁切尺寸。"),
        )

    def process(self, context: ImageProcContext) -> ImageProcContext:
        core = export_stage_core()
        settings = core._clone_render_settings(context.settings)
        raw_metadata = dict(context.raw_metadata or {})
        precomputed_crop_plan = core._normalize_precomputed_crop_plan(context.crop_plan)
        if precomputed_crop_plan is None:
            precomputed_crop_plan = core._normalize_precomputed_crop_plan(context.precomputed.get("crop_plan"))

        if core._is_ratio_no_crop(core._parse_ratio_value(settings.get("ratio"))):
            crop_box, outer_pad = None, (0, 0, 0, 0)
        elif precomputed_crop_plan is None:
            crop_box, outer_pad = core._compute_crop_plan_for_image(
                path=context.source_path,
                image=context.image,
                raw_metadata=raw_metadata,
                settings=settings,
                bird_box_cache=core._context_bird_box_cache(context),
                bird_box_lock=context.bird_box_lock,
            )
        else:
            crop_box, outer_pad = precomputed_crop_plan

        context.crop_plan = (crop_box, outer_pad)
        context.crop_box = crop_box
        context.outer_pad = outer_pad
        context.precomputed["crop_plan"] = (crop_box, outer_pad)

        fill = str(settings.get("crop_padding_fill") or "#FFFFFF").strip() or "#FFFFFF"
        context.image = core._pad_and_crop_image(context.image, outer_pad, crop_box, fill=fill)
        return context
