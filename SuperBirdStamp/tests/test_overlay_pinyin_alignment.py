"""拼音逐字注音的像素、元数据、布局与持久化回归。"""
from copy import deepcopy
from dataclasses import replace
import math
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from birdstamp import config
from birdstamp.export_stage import VideoFrameJob, render_video_frame, source_frame_signature_for_job
from birdstamp.gui import editor_template as template
from birdstamp.gui.template_context import PhotoInfo
from birdstamp.overlays.pinyin import position_pinyin_layers
from birdstamp.overlays.render import build_scene
from birdstamp.render.typography import load_font
from birdstamp.workspace import read_workspace_json, write_workspace_json


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: tmp_path / 'user')


def pair():
    # 两层采用不同锚点与阴影；按图层外框左对齐会明显错位。
    return {'overlays': [
        dict(id='name', type='text', text_source={'type': 'auto', 'key': '{bird}'},
             layout_mode='manual', x=.4, y=.6, font_size=72, color='#00FF00',
             shadow_enabled=True, shadow_offset_x=-19, shadow_color='#0000FF'),
        dict(id='pinyin', type='text', text_source={'type': 'auto', 'key': 'pinyin_name'},
             layout_mode='manual', x=.65, y=.4, font_size=32, color='#FF0000', shadow_enabled=True),
    ]}


def photo(name, pinyin=None):
    raw = {'XMP-superpicky:bird_species_cn': name}
    if pinyin is not None:
        raw['XMP-superpicky:pinyin_name'] = pinyin
    return PhotoInfo(Path('样片.png'), raw_metadata=raw, metadata_is_snapshot=True, report_row_is_snapshot=True)


def foreground_bounds(font, text):
    mask, offset = font.getmask2(text, mode='L')
    left, _, right, _ = mask.getbbox()
    return left + offset[0], right + offset[0]


@pytest.mark.parametrize(('name', 'pinyin', 'shrink'), [
    ('黑脸琵鹭', 'hēi liǎn pí lù', False), ('黄胸鹀', 'huáng xiōng wú', True),
])
def test_each_syllable_is_centered_in_preview_and_export(name, pinyin, shrink, tmp_path):
    doc = pair()
    info = photo(name, pinyin)
    cn, latin = load_font('auto', 72), load_font('auto', 32)
    with Image.new('RGB', (1600, 900)) as source, Image.new('RGB', (800, 450)) as thumbnail:
        job = VideoFrameJob(tmp_path/'样片.png', {'ratio': 'no_crop', 'overlay_override': doc},
                            info.raw_metadata, {}, photo_info=info, source_image=source)
        with render_video_frame(job) as export, template.render_template_overlay(
                thumbnail, template_payload=doc, raw_metadata=info.raw_metadata, metadata_context={},
                photo_info=info, layout_size=source.size) as preview:
            for rendered in (export, preview):
                ratio = rendered.width / source.width
                red = rendered.getchannel('R').point(lambda p: 255 if p > 100 else 0)
                green = rendered.getchannel('G').point(lambda p: 255 if p > 100 else 0)
                # 从成图中的绿色鸟名独立定位字格，不依赖场景返回的拼音边界。
                x = green.getbbox()[0] - ratio * foreground_bounds(cn, name)[0]
                scales = []
                for char, syllable in zip(name, pinyin.split()):
                    width = cn.getlength(char) * ratio
                    cell_left = round(x)
                    with red.crop((cell_left, 0, round(x + width), rendered.height)) as cell:
                        l, _, r, _ = cell.getbbox()
                    assert cell_left + (l + r)/2 == pytest.approx(x + width/2, abs=2)
                    native_l, native_r = foreground_bounds(latin, syllable)
                    scales.append((r - l) / ((native_r - native_l)*ratio))
                    if not shrink:
                        assert r - l == pytest.approx((native_r - native_l)*ratio, abs=2)
                    x += width
                assert max(scales) - min(scales) < .15
                if shrink:
                    assert max(scales) < .95
                red.close()
                green.close()


def test_metadata_changes_replace_syllables_without_changing_the_template():
    doc = pair()
    frames = []
    for info in (photo('黑脸琵鹭'), photo('黑脸琵鹭', 'hēi liǎn pí lù'), photo('黑脸琵鹭', 'jiǎ yǐ bǐng dīng')):
        scene = build_scene(doc, (1600, 900), photo_info=info)
        try:
            layer = scene.layers[1]
            assert layer.pinyin_target == 'name'
            frames.append(layer.pixels.tobytes())
        finally:
            scene.close()
    assert frames[0] == frames[1] and frames[1] != frames[2]
    assert doc == pair()


@pytest.mark.parametrize('case', ['hidden', 'transparent', 'missing-name', 'missing-pinyin', 'mismatch', 'literal', 'row'])
def test_unpaired_metadata_retains_whole_line_pixels_and_position(case):
    doc = pair()
    name, pinyin = doc['overlays']
    info = photo('黑脸琵鹭', 'hēi liǎn pí lù')
    if case == 'hidden':
        name['visible'] = False
    elif case == 'transparent':
        name['opacity'] = 0
    elif case == 'missing-name':
        doc['overlays'].remove(name)
    elif case == 'missing-pinyin':
        info = photo('未收录的鸟名')
    elif case == 'mismatch':
        info = photo('黑脸琵鹭', 'hēiliǎn pí lù')
    elif case == 'literal':
        pinyin.update(text_mode='literal', text='hēi liǎn pí lù')
    elif case == 'row':
        doc['overlay_layouts'] = [dict(id='row', children=['name', 'pinyin'], direction='row')]
    original = deepcopy(doc)
    original['overlays'][-1]['align_pinyin_to_name'] = False
    with Image.new('RGB', (900, 600)) as source:
        kw = dict(raw_metadata=info.raw_metadata, metadata_context={}, photo_info=info)
        with template.render_template_overlay(source, template_payload=doc, **kw) as actual, \
                template.render_template_overlay(source, template_payload=original, **kw) as expected:
            assert actual.tobytes() == expected.tobytes()


def test_nested_column_prefers_its_own_name_and_follows_rotation():
    doc = pair()
    name, pinyin = doc['overlays']
    doc['overlays'].insert(0, dict(name, id='other', font_size=48))
    name['rotation'] = 20
    doc['overlay_layouts'] = [dict(id='column', direction='down', children=['pinyin', 'name'])]
    scene = build_scene(doc, (1600, 900), photo_info=photo('家燕'), platform_safe_area='xiaohongshu')
    try:
        _, target, annotation = scene.layers
        assert annotation.pinyin_target == target.item['id'] == 'name'
        assert annotation.rotation == target.rotation == 20
        angle = math.radians(target.rotation)
        dx, dy = (a-b for a, b in zip(annotation.center, target.center))
        assert dx*math.cos(angle) + dy*math.sin(angle) == pytest.approx(0, abs=.001)
    finally:
        scene.close()


@pytest.mark.parametrize('angle', [0, 90])
def test_new_overlapping_layers_place_pinyin_above_name(angle):
    doc = pair()
    for item in doc['overlays']:
        item.update(x=.5, y=.5)
    doc['overlays'][0]['rotation'] = angle
    scene = build_scene(doc, (1600, 900), photo_info=photo('家燕'))
    try:
        name, annotation = scene.layers
        radians = math.radians(angle)
        dx, dy = (a-b for a, b in zip(annotation.center, name.center))
        distance = dy*math.cos(radians) - dx*math.sin(radians)
        assert distance == pytest.approx(-(name.size[1] + annotation.size[1])/2)
        dragged = {'name': replace(name, size=(name.size[0]*1.5, name.size[1]*1.5)), 'pinyin': annotation}
        position_pinyin_layers(dragged)
        assert dragged['pinyin'].size[0] == pytest.approx(annotation.size[0]*1.5)
    finally:
        scene.close()


def test_long_shadow_stays_behind_all_syllables():
    doc = pair()
    item = doc['overlays'][1]
    item.update(shadow_color='#0000FF', shadow_opacity=100, shadow_blur=0,
                shadow_offset_x=-72, shadow_offset_y=0)
    info = photo('黑脸琵鹭')
    frames = []
    with Image.new('RGB', (1600, 900)) as source:
        for show in (True, False):
            item['shadow_enabled'] = show
            with template.render_template_overlay(source, template_payload=doc, raw_metadata=info.raw_metadata,
                                                  metadata_context={}, photo_info=info) as rendered:
                frames.append(rendered.copy())
    with frames[0], frames[1], ImageChops.difference(*frames) as diff:
        red, _, blue = diff.getextrema()
        assert red[1] <= 1  # 8 位 alpha 合成允许一个色阶的舍入。
        assert blue[1] > 100


def test_legacy_fields_match_interactive_scene_with_unscaled_font():
    fields = [dict(tag='bird', font_size=64, y_offset_pct=40),
              dict(fallback='{bird_pinyin}', font_size=28, y_offset_pct=15)]
    payload = dict(fields=fields, draw_banner_background=False)
    info = photo('黑脸琵鹭')
    kw = dict(template_payload=payload, auto_scale_font=False, raw_metadata=info.raw_metadata, metadata_context={}, photo_info=info)
    with Image.new('RGB', (850, 450)) as source, template.render_template_overlay(source, **kw) as result:
        targets = []
        def capture(_, scene):
            targets.extend(layer.pinyin_target for layer in scene.layers)
            scene.close()
        with template.render_template_overlay(source, scene_callback=capture, **kw) as preview:
            assert preview.tobytes() == result.tobytes()
        assert targets == [None, 'legacy-text-0']
        fields[1]['align_pinyin_to_name'] = False
        with template.render_template_overlay(source, **kw) as ordinary:
            assert result.tobytes() != ordinary.tobytes()


def test_alignment_option_roundtrip_and_export_signature(tmp_path):
    doc = pair()
    job = VideoFrameJob(tmp_path/'照片.png', {'overlay_override': doc}, {}, {})
    aligned_signature = source_frame_signature_for_job(job)
    doc['overlays'][1]['align_pinyin_to_name'] = False
    assert source_frame_signature_for_job(job) != aligned_signature
    template_path, workspace_path = tmp_path/'注音.json', tmp_path/'工作区.json'
    template.save_template_payload(template_path, doc)
    saved = template.load_template_payload(template_path)
    write_workspace_json(workspace_path, dict(photos=[{'render_settings': {'overlay_override': saved}}]))
    restored = read_workspace_json(workspace_path)['photos'][0]['render_settings']['overlay_override']
    assert restored['overlays'][1]['align_pinyin_to_name'] is False
