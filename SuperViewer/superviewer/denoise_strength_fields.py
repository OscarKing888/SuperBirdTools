"""批量设置与 Camera RAW 复用的亮度、彩噪百分比输入框。"""
from .qt_compat import QSpinBox


def denoise_strength_fields(parent, options):
    fields = []
    for label, key, tip in (("亮度降噪", "denoise_strength", "降低亮度降噪可保留更多细纹与明暗颗粒。"),
                            ("彩噪降噪", "denoise_chroma_strength", "提高彩噪降噪可减少彩色斑点。")):
        field = QSpinBox(parent)
        field.setAccessibleName(label)
        field.setRange(0, 100)
        field.setSuffix(" %")
        field.setKeyboardTracking(False)
        field.setValue(options[key])
        field.setToolTip(tip)
        fields.append(field)
    return fields
