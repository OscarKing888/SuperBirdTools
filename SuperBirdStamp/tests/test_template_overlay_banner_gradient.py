import pytest
from PIL import Image

from birdstamp.gui.editor_template import (
    _resolve_template_field_text,
    default_template_payload,
    normalize_template_payload,
    render_template_overlay,
)
from birdstamp.gui.template_context import PhotoInfo, build_template_context_provider
from birdstamp.overlays.model import document


def _legacy_template(name):
    """为 fields / Banner 兼容路径提供固定输入，内置默认模板可独立更新。"""
    return normalize_template_payload({
        "fields": [{"tag": "EXIF:Model"}],
        "banner_color": "#000000",
        "banner_background_style": "gradient_bottom",
    }, fallback_name=name)


def test_default_template_draws_bottom_gradient_banner() -> None:
    image = Image.new("RGB", (1080, 1920), color="#FFFFFF")
    payload = default_template_payload(name="default")
    metadata_context = {
        "bird": "红胁蓝尾鸲",
        "capture_text": "",
        "location": "",
        "gps_text": "",
        "camera": "SONY · ILCE-1M2",
        "lens": "",
        "settings_text": "f/5.6  1/640s  ISO4000  600mm",
        "stem": "sample",
        "filename": "sample.jpg",
    }

    rendered = render_template_overlay(
        image,
        raw_metadata={},
        metadata_context=metadata_context,
        template_payload=payload,
        draw_text=False,
        draw_images=False,
    )

    background = next(item for item in document(payload)["overlays"] if item["type"] == "background")
    gradient_height = max(
        1,
        int(round(image.height * float(background["banner_gradient_height_pct"]) / 100.0)),
    )
    gradient_top = image.height - gradient_height
    top_sample = rendered.getpixel((image.width // 2, max(0, gradient_top - 10)))
    mid_sample = rendered.getpixel((image.width // 2, gradient_top + gradient_height // 2))
    bottom_sample = rendered.getpixel((image.width // 2, image.height - 20))

    assert top_sample == (255, 255, 255)
    assert 255 > mid_sample[0] > bottom_sample[0]
    assert 255 > mid_sample[1] > bottom_sample[1]
    assert 255 > mid_sample[2] > bottom_sample[2]
    assert bottom_sample[0] < 140
    assert bottom_sample[1] < 140
    assert bottom_sample[2] < 140


def test_render_template_overlay_honors_draw_text_false() -> None:
    image = Image.new("RGB", (640, 360), color="#FFFFFF")
    payload = _legacy_template("default")
    payload["draw_banner_background"] = False
    for field in payload.get("fields", []):
        field["color"] = "#000000"

    rendered = render_template_overlay(
        image,
        raw_metadata={"SourceFile": "sample.jpg", "XMP-dc:Title": "不应绘制"},
        metadata_context={},
        template_payload=payload,
        draw_banner=False,
        draw_text=False,
    )

    assert rendered.getextrema() == ((255, 255), (255, 255), (255, 255))


def test_template_field_text_falls_back_to_provider_caption_when_empty() -> None:
    photo = PhotoInfo.from_path("/tmp/sample.jpg", raw_metadata={"SourceFile": "/tmp/sample.jpg"})
    provider = build_template_context_provider("exif", "EXIF:Model", display_label="机身型号")

    assert _resolve_template_field_text(provider, photo) == "机身型号"


def test_template_payload_allows_explicit_empty_fields() -> None:
    payload = _legacy_template("empty-fields")
    payload["fields"] = []

    normalized = normalize_template_payload(payload, fallback_name="empty-fields")

    assert normalized["fields"] == []


def _overlay_payload(style: str, banner_color: str, text_style: str = "bold_italic") -> dict:
    payload = _legacy_template("equivalence")
    payload["banner_background_style"] = style
    payload["draw_banner_background"] = True
    payload["banner_color"] = banner_color
    for field in payload.get("fields") or []:
        field["style"] = text_style
        field["color"] = "#ffcc0099"
    return payload


def _render_both_paths(monkeypatch, image, payload, **kwargs):
    from birdstamp.gui import editor_template as template

    monkeypatch.setattr(template, "_resolve_template_field_text", lambda provider, info: "北红尾鸲 Daurian Redstart 1/2000s")
    fast = template.render_template_overlay(image, raw_metadata={}, metadata_context={}, template_payload=payload, **kwargs)
    monkeypatch.setattr(template, "_banner_fill_is_opaque", lambda _payload: False)
    reference = template.render_template_overlay(image, raw_metadata={}, metadata_context={}, template_payload=payload, **kwargs)
    return fast, reference


def test_rgb_canvas_fast_path_matches_rgba_round_trip(monkeypatch) -> None:
    from birdstamp.gui import editor_template as template

    gradient = Image.linear_gradient("L").resize((1600, 1000))
    image = Image.merge("RGB", (gradient, gradient.transpose(Image.Transpose.FLIP_LEFT_RIGHT), gradient.rotate(90)))
    for style in (template.BANNER_BACKGROUND_STYLE_SOLID, template.BANNER_BACKGROUND_STYLE_GRADIENT_BOTTOM):
        for layout in (None, (4800, 3000)):
            payload = _overlay_payload(style, "#203040")
            fast, reference = _render_both_paths(monkeypatch, image, payload, layout_size=layout)
            assert fast.mode == reference.mode == "RGB"
            assert fast.tobytes() == reference.tobytes(), (style, layout)
            monkeypatch.undo()


def test_translucent_banner_keeps_rgba_canvas_semantics(monkeypatch) -> None:
    from birdstamp.gui import editor_template as template

    assert template._banner_fill_is_opaque({"banner_color": "#ffffff"})
    assert template._banner_fill_is_opaque({"banner_color": "none"})
    assert not template._banner_fill_is_opaque({"banner_color": "#ffffff80"})


def test_rgb_layer_composite_matches_alpha_composite_with_clipping() -> None:
    from birdstamp.gui.editor_template import _composite_rgba_layer

    base = Image.linear_gradient("L").resize((64, 48)).convert("RGB")
    layer = Image.radial_gradient("L").resize((40, 30))
    rgba_layer = Image.merge("RGBA", (layer, layer.rotate(90), layer.transpose(Image.Transpose.FLIP_TOP_BOTTOM), layer))
    for dest in ((5, 7), (-10, -6), (40, 30), (0, 0)):
        rgb = base.copy()
        _composite_rgba_layer(rgb, rgba_layer, dest)
        rgba = base.convert("RGBA")
        rgba.alpha_composite(rgba_layer, dest)
        assert rgb.tobytes() == rgba.convert("RGB").tobytes(), dest


@pytest.mark.parametrize("scene", [False, True])
@pytest.mark.parametrize("text_state", ["absent", "empty", "disabled"])
@pytest.mark.parametrize("draw_banner", [False, True])
def test_bottom_gradient_does_not_require_text(scene, text_state, draw_banner):
    image = Image.new("RGB", (320, 200), "white")
    payload = _legacy_template("background-only")
    payload.update(banner_gradient_height_pct=50, banner_gradient_bottom_opacity_pct=100,
                   banner_gradient_top_opacity_pct=0, banner_gradient_top_color="#000000",
                   banner_gradient_bottom_color="#000000")
    payload["fields"] = ([] if text_state == "absent" else
                         [dict(text_mode="literal", text="" if text_state == "empty" else "Bird")])
    if scene:
        payload = document(payload)
    result = render_template_overlay(image, raw_metadata={}, metadata_context={},
                                    template_payload=payload, draw_banner=draw_banner,
                                    draw_text=text_state != "disabled")
    assert result.getpixel((160, 50)) == (255, 255, 255)
    if draw_banner:
        assert 0 < result.getpixel((160, 150))[0] < 255
        assert result.getpixel((160, 199))[0] < 10
    else:
        assert result.tobytes() == image.tobytes()
    assert image.getextrema() == ((255, 255),) * 3


@pytest.mark.parametrize("style", ["solid", "gradient_bottom"])
def test_scene_background_with_hidden_text(style):
    payload = _legacy_template("hidden-text")
    payload["banner_background_style"] = style
    payload = document(payload)
    for item in payload["overlays"]:
        if item["type"] == "text":
            item["visible"] = False
    image = Image.new("RGB", (320, 200), "white")
    result = render_template_overlay(image, raw_metadata={}, metadata_context={}, template_payload=payload)
    assert (result.tobytes() != image.tobytes()) == (style == "gradient_bottom")
    payload["overlays"][0]["visible"] = False
    hidden = render_template_overlay(image, raw_metadata={}, metadata_context={}, template_payload=payload)
    assert hidden.tobytes() == image.tobytes()


def test_gradient_only_preview_respects_safe_area(monkeypatch):
    from birdstamp.overlays import safe_area_options

    monkeypatch.setattr(safe_area_options, "current_options", lambda: {
        "labels": {"off": "关闭", "test": "测试"},
        "presets": {"test": {"portrait": (.1, .1, .1, .1), "landscape": (.1, .1, .1, .1)}},
    })
    payload = _legacy_template("safe-background")
    payload["fields"] = []
    payload["banner_gradient_height_pct"] = 50
    image = Image.new("RGB", (320, 200), "white")
    result = render_template_overlay(image, raw_metadata={}, metadata_context={},
                                    template_payload=document(payload), draw_text=False,
                                    layout_size=(640, 400), platform_safe_area="test")
    assert result.getpixel((160, 170))[0] < 200
    assert result.getpixel((160, 195)) == (255, 255, 255)
    assert result.getpixel((5, 170)) == (255, 255, 255)
    assert result.getpixel((160, 30)) == (255, 255, 255)
