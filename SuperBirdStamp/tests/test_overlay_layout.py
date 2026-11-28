"""自动组合的动态尺寸、持久化、导出及真实 Qt 拖拽回归。"""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat
from PyQt6.QtCore import Qt, QPointF, QEvent, QCoreApplication
from PyQt6.QtTest import QTest
from test_template_text_scale import _APP
from test_overlay_editor import mouse
from birdstamp.overlays.assets import import_image
from birdstamp.overlays.model import new_item, document, with_document
from birdstamp.overlays.render import build_scene, Layer, Scene
from birdstamp.overlays.layout import arrange, bounds, ancestors, members, move_group, Snap, join, snap_candidate
from birdstamp.gui.overlay_panel import OverlayPanel
from birdstamp.gui.overlay_edit import OverlaySession
from birdstamp.gui.editor_preview_canvas import EditorPreviewCanvas
from birdstamp.gui.editor_utils import pil_to_qpixmap
from birdstamp.gui import editor_template as template
from birdstamp.gui.template_context import PhotoInfo
from birdstamp.export_stage import VideoFrameJob, render_video_frame, source_frame_signature_for_job
from birdstamp.workspace import read_workspace_json, write_workspace_json


def text(key, value, **kwargs):
    return dict(new_item('text'), id=key, text=value, font_size=60, **kwargs)


def group(key, children, direction='row', **kwargs):
    return dict(id=key, children=children, direction=direction, x=.1, y=.9,
                anchor_x=0, anchor_y=1, gap=.01, align='start', **kwargs)


def payload():
    return dict(overlays=[text('bird', '白鹭'), text('badge', '稀有'), text('camera', '相机')],
                overlay_layouts=[group('row', ['bird', 'badge']), group('column', ['row', 'camera'], 'up')])


def boxes(scene):
    return {v.item['id']: bounds([v]) for v in scene.layers}


def test_nested_dynamic_text_keeps_row_and_bottom_anchor():
    doc = payload()
    for value in ('白鹭', '非常长的中文鸟种名称', '两行文字\n第二行更长'):
        doc['overlays'][0]['text'] = value
        scene = build_scene(doc, (1600, 900))
        try:
            b = boxes(scene)
            assert b['badge'][0]-b['bird'][2] == pytest.approx(9)
            assert b['badge'][1] == pytest.approx(b['bird'][1])
            assert min(b['bird'][1], b['badge'][1])-b['camera'][3] == pytest.approx(9)
            assert max(b['bird'][3], b['badge'][3]) == pytest.approx(810)
            assert b['bird'][0] == pytest.approx(160)
        finally:
            scene.close()


@pytest.mark.parametrize('hidden', [True, False])
def test_empty_and_hidden_items_collapse_without_extra_gaps(hidden):
    doc = payload()
    if hidden:
        doc['overlays'][0]['visible'] = False
    else:
        doc['overlays'][0]['text'] = ''
    scene = build_scene(doc, (1000, 600))
    try:
        b = boxes(scene)
        assert 'bird' not in b
        assert b['badge'][0] == pytest.approx(100)
        assert b['badge'][1]-b['camera'][3] == pytest.approx(6)
    finally:
        scene.close()


def test_rotated_effects_and_badge_use_full_extents():
    first = text('first', '中文', rotation=33, stroke_enabled=True, shadow_enabled=True, shadow_blur=8)
    second = dict(new_item('badge'), id='second', text_mode='literal', text='长徽章')
    doc = dict(overlays=[first, second], overlay_layouts=[group('row', ['first', 'second'])])
    scene = build_scene(doc, (1200, 800))
    try:
        b = boxes(scene)
        assert b['second'][0]-b['first'][2] == pytest.approx(8)
        assert b['first'][1] == pytest.approx(b['second'][1])
    finally:
        scene.close()


@pytest.mark.parametrize('rotation', [0, 90])
def test_row_centers_visible_logo_and_text_in_preview_and_instance_export(tmp_path, rotation):
    path = tmp_path/'留白图标.png'
    with Image.new('RGBA', (100, 80)) as image:
        image.paste('red', (5, 6, 40, 25))
        image.save(path)
    key, asset = import_image(path)
    logo = dict(new_item('image'), id='logo', asset_id=key, width=.14, rotation=rotation)
    label = text('model', 'ILCE-1M2', color='#00FF00', style='bold', stroke_enabled=False,
                 shadow_enabled=True, shadow_color='#0000FF', shadow_opacity=100,
                 shadow_offset_x=0, shadow_offset_y=40, shadow_blur=0)
    doc = dict(overlays=[logo, label], overlay_assets={key: asset}, overlay_layouts=[
        group('nested', ['logo'], 'down'), dict(group('row', ['nested', 'model']), align='center')])
    settings = dict(ratio='no_crop', template_payload={'fields': []}, overlay_override=doc)
    with Image.new('RGB', (1200, 800)) as source, Image.new('RGB', (600, 400)) as small:
        scene = build_scene(doc, source.size)
        try:
            assert bounds(scene.layers)[3] == pytest.approx(source.height*.9)
        finally:
            scene.close()
        job = VideoFrameJob(tmp_path/'照片.png', settings, {}, {}, source_image=source)
        with render_video_frame(job) as exported, template.render_template_overlay(
                small, template_payload=doc, raw_metadata={}, metadata_context={}, layout_size=source.size) as preview:
            for image in (exported, preview):
                # 直接从成图分离红色图标、绿色正文字形和蓝色阴影，不用布局框验证自身。
                boxes_by_color = []
                for channel in 'RGB':
                    with image.getchannel(channel) as band, band.point(lambda p: 255 if p >= 128 else 0) as mask:
                        boxes_by_color.append(mask.getbbox())
                logo_box, text_box, shadow_box = boxes_by_color
                assert logo_box and text_box and shadow_box
                assert abs((logo_box[1]+logo_box[3]-text_box[1]-text_box[3])/2) <= 1
                assert shadow_box[3] > text_box[3]+5


def test_model_rejects_cycles_duplicates_and_cleans_deletion():
    doc = payload()
    assert document(document(doc)) == document(doc)
    broken = deepcopy(doc)
    broken['overlay_layouts'][0]['children'].append('column')
    with pytest.raises(ValueError, match='循环'):
        document(broken)
    broken = deepcopy(doc)
    broken['overlay_layouts'][1]['children'].append('bird')
    with pytest.raises(ValueError, match='多个'):
        document(broken)
    doc['overlays'] = [doc['overlays'][2]]
    cleaned = document(doc)
    assert [n['id'] for n in cleaned['overlay_layouts']] == ['column']
    assert cleaned['overlay_layouts'][0]['children'] == ['camera']
    assert 'overlay_layouts' not in with_document(payload(), {'overlays': []})


def test_group_template_workspace_export_and_cache(tmp_path):
    doc = payload()
    path = tmp_path/'中文布局.json'
    template.save_template_payload(path, dict(doc, ratio='no_crop'))
    saved = template.load_template_payload(path)
    assert saved['overlay_layouts'] == document(doc)['overlay_layouts']
    workspace = tmp_path/'工作区.json'
    write_workspace_json(workspace, dict(photos=[{'render_settings': {'overlay_override': saved}}]))
    restored = read_workspace_json(workspace)['photos'][0]['render_settings']['overlay_override']
    assert restored == saved
    job = VideoFrameJob(Path('bird.jpg'), dict(template_payload=saved, ratio='no_crop'), {}, {})
    sig = source_frame_signature_for_job(job)
    saved['overlay_layouts'][0]['gap'] = .02
    assert source_frame_signature_for_job(job) != sig
    with Image.new('RGB', (1600, 900), '#657080') as image:
        job.source_image = image
        rendered = render_video_frame(job)
        small = image.resize((800, 450))
        preview = template.render_template_overlay(small, raw_metadata={}, metadata_context={},
                                                  template_payload=saved, layout_size=image.size)
        expected = rendered.resize(small.size, Image.Resampling.LANCZOS)
        try:
            assert max(ImageStat.Stat(ImageChops.difference(expected, preview)).mean) < 1.5
            assert preview.tobytes() != small.tobytes()
        finally:
            for im in (rendered, small, preview, expected): im.close()


def test_snap_joins_rows_into_column_and_rejects_remote_or_locked():
    doc = dict(overlays=[text('a', 'A'), text('b', 'B'), text('c', 'C'), text('d', 'D')],
               overlay_layouts=[group('one', ['a', 'b']), group('two', ['c', 'd'])])
    scene = build_scene(doc, (1000, 600))
    try:
        joined = join(doc, 'two', Snap('one', 'down', False, bounds(scene.layers[:2])), scene)
        normalized = document(joined)
        assert len(ancestors(normalized, 'a')) == 2
        assert set(members(normalized, ancestors(normalized, 'a')[-1]['id'])) == {'a', 'b', 'c', 'd'}
        assert snap_candidate(doc, scene.layers[:1], scene.layers[0], (10, 10), 6) is None
    finally:
        scene.close()


def test_snap_recognizes_visible_centers_across_transparent_padding():
    icon = dict(new_item('image'), id='logo')
    model = text('model', '相机型号')
    doc = dict(overlays=[icon, model])
    with Image.new('RGBA', (100, 100)) as pixels:
        target = Layer(icon, pixels, (200, 200), (100, 100), content_box=(10, 5, 90, 25))
        moving = Layer(model, pixels, (286, 165), (60, 40))
        snap = snap_candidate(doc, [target, moving], moving, (3, 3), 6)
        assert snap == Snap('logo', 'row', False, bounds([target]))


@pytest.mark.parametrize('before', [False, True])
@pytest.mark.parametrize('center, anchor', [(150, 0), (300, 0), (301, .5), (500, .5),
                                             (699, .5), (700, 1), (850, 1)])
def test_new_row_anchors_its_full_span_and_keeps_drop_position(before, center, anchor):
    size = (1000, 600)
    # 两项宽 80 和 34，吸附间距 6。分区以整排 120 像素的中心为准。
    left = center - 60
    items = [dict(id=key, type='text') for key in ('target', 'moving')]
    with Image.new('RGBA', (1, 1), 'white') as pixels:
        target = Layer(items[0], pixels, (left + (80 if before else 40), 250), (80, 30))
        moving = Layer(items[1], pixels, (left + (17 if before else 103), 250), (34, 30))
        scene = Scene(size, [target, moving])
        snap = Snap('target', 'row', before, bounds([target]))
        doc = join(dict(overlays=items), 'moving', snap, scene, gap=.01)
        row, = doc['overlay_layouts']
        fixed = left + 120 * anchor
        assert row['anchor_x'] == anchor
        assert row['x'] == pytest.approx(fixed / size[0])
        order = ['moving', 'target'] if before else ['target', 'moving']
        assert row['children'] == order
        placed = dict(target=target, moving=moving)
        arrange(doc, placed, size)
        assert placed['target'].center == pytest.approx(target.center)
        assert placed['moving'].center == pytest.approx(moving.center)
        placed['moving'] = replace(moving, size=(134, 30))
        arrange(doc, placed, size)
        l, _, r, _ = bounds(placed.values())
        assert l + (r-l)*anchor == pytest.approx(fixed)
        assert placed[order[0]].center[0] < placed[order[1]].center[0]


@pytest.mark.parametrize('center, anchor', [(.15, 0), (.5, .5), (.85, 1)])
@pytest.mark.parametrize('direction,axis', [('row', 0), ('down', 1)])
def test_saved_group_keeps_its_alignment_across_photos_in_preview_and_export(tmp_path, center, anchor, direction, axis):
    path = tmp_path / '标记.png'
    with Image.new('RGBA', (20, 20), 'red') as marker:
        marker.save(path)
    key, asset = import_image(path)
    cap = dict(new_item('image'), asset_id=key, width=.02)
    name = dict(new_item('text', metadata=True), id='name', font_size=52, color='#00FF00')
    if direction == 'down':
        name['text_source'] = {'type': 'exif', 'key': 'XMP-dc:Description'}
    doc = document(dict(overlays=[dict(cap, id='first'), name, dict(cap, id='last')], overlay_assets={key: asset},
                        overlay_layouts=[group('group', ['first', 'name', 'last'], direction)]))
    metadata = [{'XMP-superpicky:bird_species_cn': '白鹭', 'XMP-dc:Description': 'Ardea alba'},
                {'XMP-superpicky:bird_species_cn': '黑脸琵鹭', 'XMP-dc:Description': 'Épervier d’Europe'}]
    photos = [PhotoInfo(tmp_path / f'{i}.png', raw_metadata=raw, metadata_is_snapshot=True,
                        report_row_is_snapshot=True) for i, raw in enumerate(metadata)]
    size = (1000, 600)
    scene = build_scene(doc, size, photo_info=photos[0])
    try:
        box = bounds(scene.layers)
        start, end = box[axis], box[axis+2]
        delta = [0., 0.]
        delta[axis] = center*size[axis] - (start+end)/2
        moved = move_group(doc, 'group', scene, *delta)
        fixed = start + delta[axis] + (end-start)*anchor
    finally:
        scene.close()
    template_path = tmp_path / '模板.json'
    template.save_template_payload(template_path, moved)
    saved = template.load_template_payload(template_path)
    extents = []
    with Image.new('RGB', size) as source, Image.new('RGB', (500, 300)) as small:
        for info in photos:
            job = VideoFrameJob(info.path, dict(ratio='no_crop', overlay_override=saved),
                                info.raw_metadata, {}, photo_info=info, source_image=source)
            with render_video_frame(job) as exported, template.render_template_overlay(
                    small, template_payload=saved, raw_metadata=info.raw_metadata, metadata_context={},
                    photo_info=info, layout_size=size) as preview:
                for image in (exported, preview):
                    # 直接取成图两端实心红色标记的位置，与编辑时的固定点比较。
                    with image.getchannel('R') as red, red.point(lambda p: 255 if p >= 128 else 0) as mask:
                        box = mask.getbbox()
                    start, end = box[axis], box[axis+2]
                    assert start + (end-start)*anchor == pytest.approx(fixed * image.size[axis]/size[axis], abs=1)
                    if image is exported:
                        extents.append(end-start)
    assert extents[1] > extents[0]


@pytest.mark.parametrize('before', [True, False])
def test_snap_extends_existing_row_in_column_and_respects_lock(before):
    doc = payload()
    doc['overlays'].append(text('moving', '新元素', x=.8, y=.2))
    scene = build_scene(doc, (1000, 600))
    try:
        l, t, r, b = bounds(scene.layers[:2])
        moving = scene.layers[-1]
        moving = replace(moving, center=((l-moving.size[0]/2-6 if before else r+moving.size[0]/2+6),
                                         (t+b)/2))
        layers = scene.layers[:-1]+[moving]
        snap = snap_candidate(doc, layers, moving, (12, 12), 6)
        assert snap is not None and snap.target == 'row'
        joined = document(join(doc, 'moving', snap, Scene(scene.size, layers)))
        row, column = ancestors(joined, 'moving')
        assert row['children'] == (['moving', 'bird', 'badge'] if before else ['bird', 'badge', 'moving'])
        assert row['align'] == 'start'
        assert column['children'] == ['row', 'camera']
        # 锁定目标行中的成员后，不允许吸附导致它重新排版。
        doc['overlays'][0]['locked'] = True
        layers[0].item['locked'] = True
        assert snap_candidate(doc, layers, moving, (12, 12), 6) is None
    finally:
        scene.close()


@pytest.fixture
def edit_session(tmp_path, monkeypatch):
    from birdstamp import config
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: tmp_path/'user')
    doc = dict(overlays=[text('a', '白鹭', x=.2, y=.5), text('b', 'B', x=.7, y=.5)])
    panel = OverlayPanel(); panel.set_document(doc, 'photo:layout')
    canvas = EditorPreviewCanvas(); canvas.resize(1000, 600)
    session = OverlaySession(canvas, panel)
    image = Image.new('RGB', (1000, 600), '#657080')
    canvas.set_source_pixmap(pil_to_qpixmap(image))
    def refresh():
        session.capture(image, build_scene(panel.doc, image.size))
    panel.changed.connect(lambda _: refresh())
    refresh(); canvas.set_edit_mode('overlay')
    try:
        yield panel, session, canvas
    finally:
        session.clear(); image.close(); canvas.close(); panel.close()
        canvas.deleteLater(); panel.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_drag_preview_commit_undo_detach_and_group_controls(edit_session):
    panel, session, canvas = edit_session
    panel.select('b')
    first, second = session.scene.layers
    start = session.to_widget(second.center)
    gap = .006*min(session.scene.size)
    end = session.to_widget((first.center[0]+first.size[0]/2+second.size[0]/2+gap, first.center[1]))
    original = deepcopy(panel.doc)
    assert session.press(mouse(QEvent.Type.MouseButtonPress, start))
    assert session.move(mouse(QEvent.Type.MouseMove, end))
    assert session.drag['snap'] is not None
    assert panel.doc == original
    assert session.drag['layers'][1].center != second.center
    session.release(mouse(QEvent.Type.MouseButtonRelease, end))
    assert len(panel.doc['overlay_layouts']) == 1
    assert not panel.layout_box.isHidden()
    assert panel.widgets['x'].isHidden()
    grouped = deepcopy(panel.doc)
    panel.undo(); assert panel.doc == original
    panel.redo(); assert panel.doc == grouped
    panel._edit_layout('direction', 'up')
    b = boxes(session.scene)
    assert b['b'][3] < b['a'][1]
    assert panel.doc['overlay_layouts'][0]['anchor_y'] == 1
    panel._edit_layout('gap', 0)
    b = boxes(session.scene)
    assert b['b'][3] == pytest.approx(b['a'][1])
    panel._detach_layout()
    assert not ancestors(panel.doc, 'b')
    assert boxes(session.scene)['b'] == pytest.approx(b['b'])


def test_new_row_at_top_edge_previews_and_saves_center_alignment(edit_session):
    panel, session, _ = edit_session
    doc = dict(overlays=[text('a', 'G', x=.2, y=.5), text('b', 'FE 300mm\nF2.8 GM', x=.7, y=.5)])
    panel.commit(doc)
    original = deepcopy(panel.doc)
    panel.select('b')
    logo, model = session.scene.layers
    _, top, right, _ = bounds([logo])
    gap = .006*min(session.scene.size)
    start = session.to_widget(model.center)
    end = session.to_widget((right+gap+model.size[0]/2, top+model.size[1]/2))
    session.press(mouse(QEvent.Type.MouseButtonPress, start))
    session.move(mouse(QEvent.Type.MouseMove, end))
    assert session.drag['snap'].direction == 'row'
    assert session.drag['document']['overlay_layouts'][0]['align'] == 'center'
    assert panel.doc == original
    preview_centers = [layer.center for layer in session.drag['layers']]
    session.release(mouse(QEvent.Type.MouseButtonRelease, end))
    assert panel.layout_align.currentData() == 'center'
    assert [v.center for v in session.scene.layers] == preview_centers
    panel.undo()
    assert panel.doc == original
    panel.redo()
    panel._edit_layout('align', 'end')
    assert boxes(session.scene)['a'][3] == pytest.approx(boxes(session.scene)['b'][3])
    panel._edit_layout('direction', 'down')
    panel._edit_layout('direction', 'row')
    assert panel.layout_align.currentData() == 'center'


@pytest.mark.parametrize('direction', ['down', 'up'])
@pytest.mark.parametrize('before', [True, False])
@pytest.mark.parametrize('target', ['top', 'middle', 'bottom'])
def test_drag_beside_column_member_creates_nested_row(edit_session, direction, before, target):
    panel, session, canvas = edit_session
    children = ['top', 'middle', 'bottom']
    doc = dict(overlays=[text(key, '白鹭') for key in children]
               + [text('moving', '徽章', x=.8, y=.3)],
               overlay_layouts=[group('column', children, direction)])
    doc['overlay_layouts'][0].update(x=.4, y=.8)
    panel.commit(doc)
    panel.select('moving')
    original = deepcopy(panel.doc)
    target_layer = next(v for v in session.scene.layers if v.item['id'] == target)
    moving = session.selected_layer()
    gap = .006*min(session.scene.size)
    offset = (target_layer.size[0]+moving.size[0])/2+gap
    start = session.to_widget(moving.center)
    end = session.to_widget((target_layer.center[0]+(-offset if before else offset),
                             target_layer.center[1]))
    session.press(mouse(QEvent.Type.MouseButtonPress, start))
    session.move(mouse(QEvent.Type.MouseMove, end))
    assert session.drag['snap'] is not None
    assert session.drag['snap'].target == target
    assert session.drag['snap'].direction == 'row'
    assert session.drag['snap'].before == before
    assert panel.doc == original
    session.release(mouse(QEvent.Type.MouseButtonRelease, end))
    row, column = ancestors(panel.doc, 'moving')
    assert row['direction'] == 'row'
    assert row['children'] == (['moving', target] if before else [target, 'moving'])
    assert column == dict(original['overlay_layouts'][0],
                          children=[row['id'] if key == target else key for key in children])
    b = boxes(session.scene)
    left, right = ('moving', target) if before else (target, 'moving')
    assert b[right][0]-b[left][2] == pytest.approx(gap)
    assert (b['moving'][1]+b['moving'][3])/2 == pytest.approx((b[target][1]+b[target][3])/2)
    committed = deepcopy(panel.doc)
    panel.undo(); assert panel.doc == original
    panel.redo(); assert panel.doc == committed


def test_drag_cancel_and_ctrl_group_move(edit_session):
    panel, session, canvas = edit_session
    panel.commit(dict(panel.doc, overlay_layouts=[group('row', ['a', 'b'])]))
    panel.select('b')
    initial = deepcopy(panel.doc)
    old = [v.center for v in session.scene.layers]
    start = session.to_widget(old[1])
    end = start + QPointF(60, -40)
    mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    session.press(mouse(QEvent.Type.MouseButtonPress, start))
    session.move(mouse(QEvent.Type.MouseMove, end, modifiers=mods))
    delta = [(v.center[0]-c[0], v.center[1]-c[1]) for v, c in zip(session.drag['layers'], old)]
    assert delta[0] == pytest.approx(delta[1])
    session.cancel(); assert panel.doc == initial
    session.press(mouse(QEvent.Type.MouseButtonPress, start))
    session.move(mouse(QEvent.Type.MouseMove, end, modifiers=mods))
    session.release(mouse(QEvent.Type.MouseButtonRelease, end, modifiers=mods))
    assert panel.doc['overlay_layouts'][0]['x'] != initial['overlay_layouts'][0]['x']
    assert panel.doc['overlays'] == initial['overlays']
    panel.undo(); assert panel.doc == initial


def test_row_drag_and_keyboard_change_horizontal_anchor_without_jumping(edit_session):
    panel, session, canvas = edit_session
    panel.commit(dict(panel.doc, overlay_layouts=[group('row', ['a', 'b'])]))
    panel.select('b')
    original = deepcopy(panel.doc)
    mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    for center_x, anchor in [(850, 1), (695, .5)]:
        before = deepcopy(panel.doc)
        left, _, right, _ = bounds(session.scene.layers)
        dx = center_x - (left + right)/2
        layer = session.selected_layer()
        start = session.to_widget(layer.center)
        end = session.to_widget((layer.center[0] + dx, layer.center[1]))
        session.press(mouse(QEvent.Type.MouseButtonPress, start))
        session.move(mouse(QEvent.Type.MouseMove, end, modifiers=mods))
        assert panel.doc == before
        row, = session.drag['document']['overlay_layouts']
        assert (row['anchor_x'], row['anchor_y'], row['align']) == (anchor, 1, 'start')
        preview = [v.center for v in session.drag['layers']]
        for pos, old in zip(preview, session.scene.layers):
            assert pos == pytest.approx((old.center[0] + dx, old.center[1]))
        session.release(mouse(QEvent.Type.MouseButtonRelease, end, modifiers=mods))
        assert panel.layout_anchor.currentData() == (anchor, 1)
        for v, pos in zip(session.scene.layers, preview):
            assert v.center == pytest.approx(pos)

    left, _, right, _ = bounds(session.scene.layers)
    QTest.keyClick(canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    l, _, r, _ = bounds(session.scene.layers)
    assert (l, r) == pytest.approx((left+10, right+10))
    assert panel.layout_anchor.currentData() == (1, 1)
    panel.select('a')
    panel.edit('text', '白鹭与黑脸琵鹭')
    assert bounds(session.scene.layers)[2] == pytest.approx(r)
    for _ in range(4):
        panel.undo()
    assert panel.doc == original
    for _ in range(4):
        panel.redo()
    assert bounds(session.scene.layers)[2] == pytest.approx(r)


def test_wrapped_row_uses_visible_safe_area_during_drag_and_after_release(edit_session, tmp_path):
    panel, session, _ = edit_session
    path = tmp_path / '长条.png'
    with Image.new('RGB', (100, 10), 'orange') as strip:
        strip.save(path)
    asset, data = import_image(path)
    items = [dict(new_item('image'), id=key, asset_id=asset, width=.3) for key in 'abc']
    panel.commit(dict(overlays=items, overlay_assets={asset: data},
                      overlay_layouts=[group('row', list('abc'))]))
    with Image.new('RGB', (1000, 600)) as base:
        def capture_safe():
            session.capture(base, build_scene(panel.doc, base.size, platform_safe_area='douyin'))
        capture_safe()
        panel.select('b')
        x, y = session.selected_layer().center
        start, end = session.to_widget((x, y)), session.to_widget((x+500, y))
        mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        session.press(mouse(QEvent.Type.MouseButtonPress, start))
        session.move(mouse(QEvent.Type.MouseMove, end, modifiers=mods))
        assert session.drag['document']['overlay_layouts'][0]['anchor_x'] == .5
        a, b, c = (bounds([layer]) for layer in session.drag['layers'])
        assert c[1] > a[3]
        assert c[0]+c[2] == pytest.approx(a[0]+b[2])
        preview = [layer.center for layer in session.drag['layers']]
        session.release(mouse(QEvent.Type.MouseButtonRelease, end, modifiers=mods))
        capture_safe()
        for layer, point in zip(session.scene.layers, preview):
            assert layer.center == pytest.approx(point)


def test_column_changed_to_row_anchors_at_visible_right_edge(edit_session):
    panel, session, _ = edit_session
    column = dict(group('stack', ['a', 'b'], 'down'), x=.83)
    panel.commit(dict(panel.doc, overlay_layouts=[column]))
    before = deepcopy(panel.doc)
    panel.select('a')
    right = bounds(session.scene.layers)[2]
    panel._edit_layout('direction', 'row')
    row, = panel.doc['overlay_layouts']
    assert (row['align'], row['anchor_x'], row['anchor_y']) == ('center', 1, 1)
    assert bounds(session.scene.layers)[2] == pytest.approx(right)
    panel.undo()
    assert panel.doc == before


@pytest.mark.parametrize('x, anchor', [(.1, 0), (.5, .5), (.9, 1)])
def test_dissolve_outer_preserves_nested_row_positions(edit_session, x, anchor):
    panel, session, canvas = edit_session
    doc = payload()
    doc['overlay_layouts'][1].update(x=x, anchor_x=anchor)
    panel.commit(doc); panel.select('bird')
    before = boxes(session.scene)
    panel.layout_group.setCurrentIndex(1)
    panel._dissolve_layout()
    after = boxes(session.scene)
    for key in before:
        assert after[key] == pytest.approx(before[key])
    row, = ancestors(panel.doc, 'bird')
    assert row['anchor_x'] == doc['overlay_layouts'][0]['anchor_x']
    panel.undo()
    assert len(ancestors(panel.doc, 'bird')) == 2


def test_alt_drag_detaches_and_resize_preserves_group(edit_session):
    panel, session, canvas = edit_session
    panel.commit(dict(panel.doc, overlay_layouts=[group('row', ['a', 'b'])]))
    panel.select('b')
    layer = session.selected_layer()
    corner = session.handles(layer)['corner2']
    end = corner + QPointF(35, 20)
    session.press(mouse(QEvent.Type.MouseButtonPress, corner))
    session.move(mouse(QEvent.Type.MouseMove, end))
    session.release(mouse(QEvent.Type.MouseButtonRelease, end))
    assert ancestors(panel.doc, 'b')
    b = boxes(session.scene)
    assert b['b'][0]-b['a'][2] == pytest.approx(6)
    start = session.to_widget(session.selected_layer().center)
    end = start + QPointF(80, -100)
    session.press(mouse(QEvent.Type.MouseButtonPress, start))
    session.move(mouse(QEvent.Type.MouseMove, end, modifiers=Qt.KeyboardModifier.AltModifier))
    assert session.drag['snap'] is None
    session.release(mouse(QEvent.Type.MouseButtonRelease, end))
    assert not ancestors(panel.doc, 'b')


@pytest.mark.parametrize('size', [(1200, 800), (800, 1200)])
def test_down_column_right_anchor_and_scale(size):
    doc = payload()
    root = doc['overlay_layouts'][1]
    root.update(direction='down', x=.9, y=.1, anchor_x=1, anchor_y=0, align='end')
    for value in (.5, 1, 2):
        scene = build_scene(doc, size, text_scale=value)
        try:
            b = boxes(scene)
            assert b['bird'][1] == pytest.approx(size[1]*.1)
            assert b['badge'][2] == pytest.approx(size[0]*.9)
            assert b['camera'][2] == pytest.approx(size[0]*.9)
            assert b['camera'][1]-max(b['bird'][3], b['badge'][3]) == pytest.approx(min(size)*.01)
        finally:
            scene.close()


def test_layout_cli_uses_same_saved_geometry(tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from birdstamp import cli, config
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: tmp_path/'user')
    source = tmp_path/'source.png'
    with Image.new('RGB', (1200, 800), '#657080') as image: image.save(source)
    path = tmp_path/'layout.json'
    template.save_template_payload(path, dict(payload(), ratio='no_crop'))
    monkeypatch.setattr(cli, 'extract_many_with_xmp_priority', lambda *a, **k: {source: {'SourceFile': str(source)}})
    result = CliRunner().invoke(cli.app, ['render', str(source), '--out', str(tmp_path/'out'),
                               '--template', str(path), '--format', 'png'])
    assert result.exit_code == 0, result.output+str(result.exception)
    with Image.open(next((tmp_path/'out').glob('*.png'))) as actual, Image.open(source) as image:
        expected = template.render_template_overlay(image, raw_metadata={}, metadata_context={},
                                                    template_payload=template.load_template_payload(path))
        try:
            assert actual.size == expected.size
            assert actual.convert('RGB').tobytes() == expected.convert('RGB').tobytes()
        finally:
            expected.close()


def test_template_dialog_persists_layout_and_undo(tmp_path, monkeypatch):
    from birdstamp import config
    from birdstamp.gui.editor_template_dialog import TemplateManagerDialog
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: tmp_path/'user')
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    folder = tmp_path/'templates'; folder.mkdir()
    path = folder/'test.json'
    template.save_template_payload(path, template.default_template_payload())
    image = Image.new('RGB', (1000, 600))
    dialog = TemplateManagerDialog(folder, image)
    try:
        dialog._reload_template_list('test')
        dialog.overlay_panel.commit(payload())
        assert template.load_template_payload(path)['overlay_layouts'] == document(payload())['overlay_layouts']
        dialog.overlay_panel.select('bird')
        dialog.overlay_panel._edit_layout('gap', .02)
        assert template.load_template_payload(path)['overlay_layouts'][0]['gap'] == .02
        dialog.overlay_panel.undo()
        assert template.load_template_payload(path)['overlay_layouts'][0]['gap'] == .01
    finally:
        dialog.close(); dialog.deleteLater(); image.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()


def test_ctrl_drag_combines_two_rows_as_nested_column(edit_session):
    panel, session, canvas = edit_session
    doc = dict(overlays=[text(key, value) for key, value in [('a','白鹭'),('b','稀有'),('c','相机'),('d','光圈')]],
               overlay_layouts=[group('one',['a','b']), group('two',['c','d'])])
    doc['overlay_layouts'][0].update(x=.15, y=.3)
    doc['overlay_layouts'][1].update(x=.6, y=.7)
    panel.commit(doc); panel.select('d')
    old = deepcopy(panel.doc)
    first = bounds(session.scene.layers[:2]); second = bounds(session.scene.layers[2:])
    start = session.to_widget(session.selected_layer().center)
    dx = first[0]-second[0]
    dy = first[3]+.006*min(session.scene.size)-second[1]
    point = session.selected_layer().center
    end = session.to_widget((point[0]+dx, point[1]+dy))
    session.press(mouse(QEvent.Type.MouseButtonPress, start))
    # 按下到第一次移动之间也会重绘，此时尚未生成临时布局。
    assert not canvas.grab().isNull()
    session.move(mouse(QEvent.Type.MouseMove, end, modifiers=Qt.KeyboardModifier.ControlModifier))
    assert session.drag['snap'] is not None
    assert session.drag['snap'].direction == 'down'
    assert not canvas.grab().isNull()
    session.release(mouse(QEvent.Type.MouseButtonRelease, end))
    for key in ('a','b','c','d'):
        assert len(ancestors(panel.doc, key)) == 2
    b = boxes(session.scene)
    assert min(b['c'][1],b['d'][1])-max(b['a'][3],b['b'][3]) == pytest.approx(3.6)
    panel.undo(); assert panel.doc == old


def test_gap_slider_single_undo_and_locked_group(edit_session):
    panel, session, canvas = edit_session
    panel.commit(dict(panel.doc, overlay_layouts=[group('row',['a','b'])]))
    panel.select('a')
    before = deepcopy(panel.doc)
    panel.layout_gap.slider.setSliderDown(True)
    panel.layout_gap.slider.setSliderPosition(200)
    panel.layout_gap.slider.setSliderPosition(300)
    panel.layout_gap.slider.setSliderDown(False)
    assert panel.doc['overlay_layouts'][0]['gap'] == .03
    panel.undo(); assert panel.doc == before
    panel.select('b'); panel.edit('locked', True); panel.select('a')
    assert not panel.layout_gap.isEnabled()
    start = session.to_widget(session.selected_layer().center)
    session.press(mouse(QEvent.Type.MouseButtonPress, start))
    session.move(mouse(QEvent.Type.MouseMove, start+QPointF(40,40), modifiers=Qt.KeyboardModifier.ControlModifier))
    assert not session.drag['changed']
    session.cancel()
