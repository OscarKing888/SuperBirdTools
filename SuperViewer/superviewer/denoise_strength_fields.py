"""批量设置与 Camera RAW 的强度滑块和整数输入框。"""
from app_common.photo_edit.qt_controls import ScalarEditor


def strength_editor(parent, label, value, *, percent=True):
    field = ScalarEditor(0, 100, parent=parent)
    field.setAccessibleName(label)
    field.slider.setAccessibleName(label + "滑块")
    field.spin.setAccessibleName(label + ("百分比" if percent else "数值"))
    if percent:
        field.spin.setSuffix("%")
    # 留出手柄和每档约一个逻辑像素。空间不足时由表单把整行移到标签下方。
    field.slider.setMinimumWidth(100 + field.slider.sizeHint().height())
    field.spin.setMinimumWidth(field.spin.sizeHint().width())
    field.set_value(value)
    return field


def denoise_strength_fields(parent, options):
    fields = []
    for label, key, tip in (("亮度降噪", "denoise_strength", "降低亮度降噪可保留更多细纹与明暗颗粒。"),
                            ("彩噪降噪", "denoise_chroma_strength", "提高彩噪降噪可减少彩色斑点。")):
        field = strength_editor(parent, label, options[key])
        field.setToolTip(tip)
        fields.append(field)
    return fields
