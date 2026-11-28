"""通过实际编辑画布验证停靠手柄、整排吸附和导出边界。"""
from copy import deepcopy

import pytest
from PIL.ImageQt import fromqimage
from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from birdstamp.gui import overlay_drag_guides
from birdstamp.gui.overlay_drag_guides import dock_handles, nearby_handles
from birdstamp.overlays.layout import LayoutTarget, ancestors, bounds
from birdstamp.overlays.model import new_item
from test_overlay_editor import mouse
from test_overlay_layout import edit_session, group, text


def send(canvas, kind, point, modifiers=Qt.KeyboardModifier.NoModifier):
    QApplication.sendEvent(canvas, mouse(kind, point, modifiers=modifiers))


def screen_box(session, keys, *, preview=False):
    layers = session.drag['layers'] if preview else session.scene.layers
    return session.widget_rect(bounds(v for v in layers if v.item['id'] in keys))


def colored_pixels(pixmap, color):
    with fromqimage(pixmap.toImage()) as image, image.convert('RGB') as rgb:
        return sum(count for count, value in rgb.getcolors(rgb.width*rgb.height) if value == color)


@pytest.mark.parametrize('side', ['left', 'right', 'top', 'bottom'])
def test_point_at_arrow_previews_and_commits_the_requested_side(edit_session, side):
    panel, session, canvas = edit_session
    panel.commit(dict(overlays=[text('target', '白鹭', x=.43, y=.48),
                                text('source', '长镜头型号', x=.78, y=.18)]))
    panel.select('source')
    initial = deepcopy(panel.doc)
    source = screen_box(session, ['source'])
    target = screen_box(session, ['target'])
    # 从长文字的左端抓起，四方向应由指针决定。
    start = QPointF(source.left()+4, source.center().y())
    send(canvas, QEvent.Type.MouseButtonPress, start)
    send(canvas, QEvent.Type.MouseMove, target.center())
    dock = session.drag['dock']
    assert dock.key == 'target'
    assert set(dock.buttons) == {'left', 'right', 'top', 'bottom'}
    for rect in dock.buttons.values():
        assert session.viewport().contains(rect)
    end = dock.buttons[side].center()
    send(canvas, QEvent.Type.MouseMove, end)
    assert (session.drag['snap'].target, session.drag['snap'].side) == ('target', side)
    assert canvas.cursor().shape() == Qt.CursorShape.PointingHandCursor
    assert session.drag['dock'].buttons == dock.buttons
    assert session.drag['insertion_box'].getRect() == pytest.approx(target.getRect())
    before_release = screen_box(session, ['source'], preview=True)
    assert panel.doc == initial
    assert colored_pixels(canvas.grab(), (80, 232, 196)) > 100
    assert colored_pixels(canvas.render_source_pixmap_with_overlays(), (80, 232, 196)) == 0
    send(canvas, QEvent.Type.MouseButtonRelease, end)
    node, = ancestors(panel.doc, 'source')
    assert node['direction'] == ('row' if side in ('left', 'right') else 'down')
    assert node['align'] == 'center'
    assert node['children'] == (['source', 'target'] if side in ('left', 'top') else ['target', 'source'])
    assert screen_box(session, ['source']).getRect() == pytest.approx(before_release.getRect())
    panel.undo()
    assert panel.doc == initial


def two_rows(panel):
    first = dict(group('reference', ['a', 'b']), x=.94, y=.36, anchor_x=1)
    second = dict(group('moving', ['c', 'd']), x=.79, y=.79, anchor_x=1)
    panel.commit(dict(overlays=[text('a', '鸟名'), text('b', '白鹭'), text('c', '镜头'), text('d', 'FE 300 mm')],
                      overlay_layouts=[first, second]))
    panel.select('c')


def start_grip(panel, session, canvas, label='移动整排'):
    outline, grip, actual_label = session.group_control(session.selected_layer())
    assert actual_label == label and session.viewport().contains(grip) and not grip.intersects(outline)
    start = grip.center()
    send(canvas, QEvent.Type.MouseMove, start)
    assert canvas.cursor().shape() == Qt.CursorShape.OpenHandCursor
    selected = panel.selected_id
    send(canvas, QEvent.Type.MouseButtonPress, start)
    assert session.drag['by_grip'] and panel.selected_id == selected
    return start


def test_right_edges_of_different_rows_snap_hold_release_and_stay_independent(edit_session):
    panel, session, canvas = edit_session
    two_rows(panel)
    initial = deepcopy(panel.doc)
    start = start_grip(panel, session, canvas)
    reference = screen_box(session, ['a', 'b'])
    moving = screen_box(session, ['c', 'd'])
    aligned = start + QPointF(reference.right()-moving.right(), -27)
    for error in (5, 11):
        position = aligned+QPointF(error, 0)
        send(canvas, QEvent.Type.MouseMove, position)
        guide, = [g for g in session.guides if g.axis == 0]
        assert (guide.key, guide.moving_anchor, guide.target_anchor) == ('reference', 2, 2)
        assert guide.reference == reference
        assert screen_box(session, ['c', 'd'], preview=True).right() == pytest.approx(reference.right())
        assert session.drag['snap'] is None
    assert colored_pixels(canvas.grab(), (255, 155, 230)) > 70
    assert colored_pixels(canvas.render_source_pixmap_with_overlays(), (255, 155, 230)) == 0
    assert panel.doc == initial
    QTest.keyPress(canvas, Qt.Key.Key_Alt)
    assert not session.guides and session.drag['dock'] is None
    assert screen_box(session, ['c', 'd'], preview=True).right() == pytest.approx(reference.right()+11)
    QTest.keyRelease(canvas, Qt.Key.Key_Alt)
    send(canvas, QEvent.Type.MouseMove, aligned+QPointF(20, 0))
    assert screen_box(session, ['c', 'd'], preview=True).right() == pytest.approx(reference.right()+20)
    end = aligned+QPointF(4, 0)
    send(canvas, QEvent.Type.MouseButtonRelease, end)
    assert len(panel.doc['overlay_layouts']) == 2 and not ancestors(panel.doc, 'moving')
    assert screen_box(session, ['c', 'd']).right() == pytest.approx(reference.right())
    panel.edit('text', '超长焦镜头')
    assert screen_box(session, ['c', 'd']).right() == pytest.approx(reference.right())
    panel.undo()
    panel.undo()
    assert panel.doc == initial


def test_grip_can_explicitly_stack_different_width_right_aligned_rows(edit_session):
    panel, session, canvas = edit_session
    two_rows(panel)
    initial = deepcopy(panel.doc)
    start_grip(panel, session, canvas)
    ref = screen_box(session, ['a', 'b'])
    send(canvas, QEvent.Type.MouseMove, ref.center())
    dock = session.drag['dock']
    assert dock.key == 'reference' and session.drag['snap'] is None
    # 松手事件可以携带最后一段位移；也可以在四个方向之间直接切换。
    send(canvas, QEvent.Type.MouseMove, dock.buttons['top'].center())
    assert session.drag['snap'].side == 'top'
    send(canvas, QEvent.Type.MouseButtonRelease, dock.buttons['bottom'].center())
    row, column = ancestors(panel.doc, 'c')
    assert row['id'] == 'moving'
    assert (column['direction'], column['align'], column['children']) == ('down', 'end', ['reference', 'moving'])
    assert screen_box(session, ['a', 'b']).getRect() == pytest.approx(ref.getRect())
    assert screen_box(session, ['c', 'd']).right() == pytest.approx(ref.right())
    panel.undo()
    assert panel.doc == initial


@pytest.mark.parametrize('index,x', [(0, .08), (1, .50), (2, .94)])
def test_matching_a_row_edge_persists_the_anchor_for_long_text(edit_session, index, x):
    panel, session, canvas = edit_session
    reference = dict(group('reference', ['a', 'b']), x=x, y=.2, anchor_x=index/2)
    moving = dict(group('moving', ['c', 'd']), x=.52, y=.85, anchor_x=.5)
    panel.commit(dict(overlays=[text('a', '相机'), text('b', 'A1'), text('c', '索尼全画幅镜头'),
                                text('d', 'FE 600mm F4 GM OSS')], overlay_layouts=[reference, moving]))
    panel.select('c')
    start = start_grip(panel, session, canvas)
    ref = screen_box(session, ['a', 'b'])
    box = screen_box(session, ['c', 'd'])
    def anchor(rect):
        return (rect.left(), rect.center().x(), rect.right())[index]
    assert box.width() > session.target().width()*.52
    send(canvas, QEvent.Type.MouseButtonRelease, start+QPointF(anchor(ref)-anchor(box)+3, -22))
    assert ancestors(panel.doc, 'c')[0]['anchor_x'] == index/2
    panel.edit('text', '镜头')
    assert anchor(screen_box(session, ['c', 'd'])) == pytest.approx(anchor(ref))


def vertical_anchor(rect, index):
    return (rect.top(), rect.center().y(), rect.bottom())[index]


def separate_groups(panel, index, direction):
    reference = dict(group('reference', ['a', 'b'], 'down'), x=.13, y=.53, anchor_y=index/2)
    moving = dict(group('moving', ['c', 'd'], direction), x=.70, y=.24, anchor_y=.5)
    panel.commit(dict(overlays=[text('a', '白鹭'), text('b', '池鹭'), text('c', '拍摄'), text('d', '记录\n地点')],
                      overlay_layouts=[reference, moving]))
    panel.select('c')


@pytest.mark.parametrize('index,direction', [(0, 'down'), (1, 'row'), (2, 'up')])
def test_group_vertical_snap_holds_then_saves_the_edge_when_content_grows(edit_session, index, direction):
    panel, session, canvas = edit_session
    separate_groups(panel, index, direction)
    initial = deepcopy(panel.doc)
    start = start_grip(panel, session, canvas, '移动整排' if direction == 'row' else '移动整组')
    ref = screen_box(session, ['a', 'b'])
    moving = screen_box(session, ['c', 'd'])
    fixed = vertical_anchor(ref, index)
    aligned = start + QPointF(0, fixed - vertical_anchor(moving, index))
    for error in (4, 11):
        send(canvas, QEvent.Type.MouseMove, aligned+QPointF(0, error))
        guide, = [g for g in session.guides if g.axis == 1]
        assert (guide.key, guide.moving_anchor, guide.target_anchor) == ('reference', index, index)
        assert vertical_anchor(screen_box(session, ['c', 'd'], preview=True), index) == pytest.approx(fixed)
        assert session.drag['snap'] is None
    assert colored_pixels(canvas.grab(), (255, 155, 230)) > 70
    assert colored_pixels(canvas.render_source_pixmap_with_overlays(), (255, 155, 230)) == 0
    QTest.keyPress(canvas, Qt.Key.Key_Alt)
    assert not session.guides
    assert vertical_anchor(screen_box(session, ['c', 'd'], preview=True), index) == pytest.approx(fixed+11)
    QTest.keyRelease(canvas, Qt.Key.Key_Alt)
    send(canvas, QEvent.Type.MouseMove, aligned+QPointF(0, 20))
    assert vertical_anchor(screen_box(session, ['c', 'd'], preview=True), index) != pytest.approx(fixed)
    send(canvas, QEvent.Type.MouseMove, aligned+QPointF(0, 80))
    assert panel.doc == initial
    send(canvas, QEvent.Type.MouseButtonRelease, aligned+QPointF(0, 3))
    node, = ancestors(panel.doc, 'c')
    assert node['anchor_y'] == index/2
    assert len(panel.doc['overlay_layouts']) == 2
    assert vertical_anchor(screen_box(session, ['c', 'd']), index) == pytest.approx(fixed)
    panel.edit('text', '拍摄\n时间\n地点')
    grown = screen_box(session, ['c', 'd'])
    assert grown.height() > moving.height()
    assert vertical_anchor(grown, index) == pytest.approx(fixed)
    panel.undo()
    panel.undo()
    assert panel.doc == initial


@pytest.mark.parametrize('to_photo', [True, False], ids=['photo', 'equal-height-layer'])
@pytest.mark.parametrize('index', [0, 1, 2])
def test_single_layer_snaps_to_top_middle_and_bottom(edit_session, index, to_photo):
    panel, session, canvas = edit_session
    items = [text('source', '白鹭', x=.28, y=.36)]
    if not to_photo:
        items.append(text('target', '白鹭', x=.72, y=(.22, .58, .80)[index]))
    panel.commit(dict(overlays=items))
    panel.select('source')
    source = screen_box(session, ['source'])
    target = session.target() if to_photo else screen_box(session, ['target'])
    end = source.center() + QPointF(0, vertical_anchor(target, index)-vertical_anchor(source, index)+4)
    send(canvas, QEvent.Type.MouseButtonPress, source.center())
    send(canvas, QEvent.Type.MouseMove, end)
    guide, = [g for g in session.guides if g.axis == 1]
    assert (guide.key, guide.moving_anchor, guide.target_anchor) == (None if to_photo else 'target', index, index)
    send(canvas, QEvent.Type.MouseButtonRelease, end)
    assert vertical_anchor(screen_box(session, ['source']), index) == pytest.approx(vertical_anchor(target, index))


@pytest.mark.parametrize('index,side', [(0, 'right'), (2, 'left')])
def test_side_dock_preserves_target_columns_fixed_vertical_edge(edit_session, index, side):
    panel, session, canvas = edit_session
    separate_groups(panel, index, 'up')
    ref = screen_box(session, ['a', 'b'])
    start_grip(panel, session, canvas, '移动整组')
    send(canvas, QEvent.Type.MouseMove, ref.center())
    dock = session.drag['dock']
    assert dock.key == 'reference'
    end = dock.buttons[side].center()
    send(canvas, QEvent.Type.MouseMove, end)
    preview = screen_box(session, ['c', 'd'], preview=True)
    send(canvas, QEvent.Type.MouseButtonRelease, end)
    _, row = ancestors(panel.doc, 'c')
    assert (row['direction'], row['align'], row['anchor_y']) == ('row', 'start' if index == 0 else 'end', index/2)
    assert screen_box(session, ['a', 'b']).getRect() == pytest.approx(ref.getRect())
    assert screen_box(session, ['c', 'd']).getRect() == pytest.approx(preview.getRect())
    assert vertical_anchor(preview, index) == pytest.approx(vertical_anchor(ref, index))


def test_moving_along_common_top_keeps_manual_bottom_anchor(edit_session):
    panel, session, canvas = edit_session
    separate_groups(panel, 0, 'down')
    doc = deepcopy(panel.doc)
    ref = screen_box(session, ['a', 'b'])
    moving = screen_box(session, ['c', 'd'])
    doc['overlay_layouts'][1].update(y=(ref.top()+moving.height()-session.target().top())/session.target().height(),
                                     anchor_y=1)
    panel.commit(doc)
    panel.select('c')
    start = start_grip(panel, session, canvas, '移动整组')
    end = start + QPointF(-40, 0)
    send(canvas, QEvent.Type.MouseMove, end)
    guide, = [g for g in session.guides if g.axis == 1]
    assert (guide.moving_anchor, guide.target_anchor) == (0, 0)
    send(canvas, QEvent.Type.MouseButtonRelease, end)
    assert ancestors(panel.doc, 'c')[0]['anchor_y'] == 1


def test_both_center_labels_stay_readable_on_a_small_zoomed_canvas(edit_session, monkeypatch):
    panel, session, canvas = edit_session
    canvas.resize(510, 340)
    canvas.setFont(QFont(canvas.font().family(), 20))
    canvas.set_display_scale_percent(48)
    panel.commit(dict(overlays=[text('source', '白鹭', x=.25, y=.3)]))
    panel.select('source')
    send(canvas, QEvent.Type.MouseButtonPress, screen_box(session, ['source']).center())
    send(canvas, QEvent.Type.MouseMove, session.target().center()+QPointF(3, 3))
    labels = {}
    paint = overlay_drag_guides._badge
    def capture(painter, text, rect, color):
        labels[text] = QRectF(rect)
        paint(painter, text, rect, color)
    monkeypatch.setattr(overlay_drag_guides, '_badge', capture)
    assert colored_pixels(canvas.grab(), (255, 155, 230)) > 100
    assert set(labels) == {'水平居中', '垂直居中'}
    assert all(session.viewport().contains(rect) for rect in labels.values())
    assert not labels['水平居中'].intersects(labels['垂直居中'])


def test_neighbor_edges_win_near_photo_edges_and_stop_snapping_when_zoomed_out_of_view():
    frame = QRectF(0, 0, 1000, 600)
    reference = QRectF(720, 350, 274, 244)
    moving = QRectF(850, 520, 149, 79)
    targets = {'neighbor': LayoutTarget('neighbor', reference.getCoords(), reference.center().y(), 'down', None, False)}
    boxes = {'neighbor': reference}
    offset, guides = overlay_drag_guides.align_drag(moving, frame, targets, boxes, True, 8, [], viewport=frame)
    assert offset == QPointF(-5, -5)
    assert [(g.axis, g.key, g.moving_anchor) for g in guides] == [(0, 'neighbor', 2), (1, 'neighbor', 2)]
    viewport = QRectF(100, 90, 850, 480)
    offset, guides = overlay_drag_guides.align_drag(moving, frame, targets, boxes, True, 8, guides, viewport=viewport)
    assert offset.isNull() and not guides


@pytest.mark.parametrize('side', ['left', 'bottom'])
def test_member_arrows_insert_horizontally_and_stack_against_the_whole_row(edit_session, side):
    panel, session, canvas = edit_session
    panel.commit(dict(overlays=[text('a', '相机'), text('b', '镜头'), text('source', '品牌', x=.8, y=.2)],
                      overlay_layouts=[dict(group('row', ['a', 'b']), x=.33, y=.65)]))
    panel.select('source')
    send(canvas, QEvent.Type.MouseButtonPress, screen_box(session, ['source']).center())
    send(canvas, QEvent.Type.MouseMove, screen_box(session, ['b']).center())
    dock = session.drag['dock']
    assert dock.key == 'b'
    end = dock.buttons[side].center()
    send(canvas, QEvent.Type.MouseMove, end)
    assert session.drag['snap'].target == ('b' if side == 'left' else 'row')
    send(canvas, QEvent.Type.MouseButtonRelease, end)
    owner, = ancestors(panel.doc, 'source')
    assert owner['children'] == (['a', 'source', 'b'] if side == 'left' else ['row', 'source'])


def test_dragged_member_can_dock_to_a_sibling_after_the_row_closes_up(edit_session):
    panel, session, canvas = edit_session
    panel.commit(dict(overlays=[text('a', '长文字说明'), text('b', '相机'), text('c', '镜头')],
                      overlay_layouts=[dict(group('row', ['a', 'b', 'c']), x=.1, y=.6)]))
    panel.select('a')
    send(canvas, QEvent.Type.MouseButtonPress, screen_box(session, ['a']).center())
    send(canvas, QEvent.Type.MouseMove, session.to_widget((800, 120)))
    sibling = screen_box(session, ['c'], preview=True)
    assert sibling.right() < screen_box(session, ['c']).left()
    send(canvas, QEvent.Type.MouseMove, sibling.center())
    dock = session.drag['dock']
    assert dock.key == 'c' and dock.outline == sibling
    send(canvas, QEvent.Type.MouseButtonRelease, dock.buttons['right'].center())
    assert ancestors(panel.doc, 'a')[0]['children'] == ['b', 'c', 'a']


def test_alt_escape_locks_and_switching_target(edit_session):
    panel, session, canvas = edit_session
    panel.commit(dict(overlays=[text('target', '目标', x=.55, y=.4), text('other', '其他', x=.8, y=.8),
                                text('locked', '锁定', x=.2, y=.8, locked=True),
                                text('hidden', '隐藏', visible=False), dict(new_item('background'), id='bg'),
                                text('source', '来源', x=.2, y=.2)]))
    panel.select('source')
    initial = deepcopy(panel.doc)
    start = screen_box(session, ['source']).center()
    send(canvas, QEvent.Type.MouseButtonPress, start)
    send(canvas, QEvent.Type.MouseMove, screen_box(session, ['locked']).center())
    assert session.drag['dock'] is None
    assert session.drag['targets']['locked'].locked
    assert not {'source', 'hidden', 'bg'}.intersection(session.drag['targets'])
    for key in ('target', 'other'):
        send(canvas, QEvent.Type.MouseMove, screen_box(session, [key]).center())
        dock = session.drag['dock']
        assert dock.key == key
        end = dock.buttons['right'].center()
        send(canvas, QEvent.Type.MouseMove, end)
        assert (session.drag['snap'].target, session.drag['snap'].side) == (key, 'right')
    QTest.keyPress(canvas, Qt.Key.Key_Alt)
    assert not session.guides and session.drag['snap'] is None and session.drag['dock'] is None
    QTest.keyRelease(canvas, Qt.Key.Key_Alt)
    assert session.drag['snap'].side == 'right'
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert session.drag is None and not session.guides and panel.doc == initial


@pytest.mark.parametrize('x,y', [(0., 0.), (1., 0.), (0., 1.), (1., 1.)])
def test_all_four_handles_remain_separate_at_viewport_edges(x, y):
    viewport = QRectF(2, 2, 300, 180)
    target = QRectF(0, 0, 6, 6)
    target.moveCenter(QPointF(viewport.left()+viewport.width()*x, viewport.top()+viewport.height()*y))
    dock = dock_handles('tiny', target, viewport)
    targets = {'tiny': LayoutTarget('tiny', target.getCoords(), target.center().y(), None, None, False)}
    start = target.intersected(viewport).center()
    for side, hit in dock.buttons.items():
        assert viewport.contains(hit) and hit.width() == 30
        assert dock.hit(hit.center()) == side
        assert all(not hit.intersects(other) for key, other in dock.buttons.items() if side != key)
        previous, active = dock, None
        for step in range(1, 31):
            point = start+(hit.center()-start)*(step/30)
            previous, active = nearby_handles(point, targets, {'tiny': target}, viewport, whole_group=False,
                                              previous=previous, active_side=active)
            assert previous is not None
        assert active == side


def test_small_zoomed_canvas_uses_fixed_size_handles_and_readable_grip(edit_session):
    panel, session, canvas = edit_session
    two_rows(panel)
    canvas.resize(510, 340)
    canvas.setFont(QFont(canvas.font().family(), 20))
    canvas.set_display_scale_percent(55)
    start_grip(panel, session, canvas)
    ref = screen_box(session, ['a', 'b'])
    send(canvas, QEvent.Type.MouseMove, ref.intersected(session.viewport()).center())
    dock = session.drag['dock']
    assert dock.key == 'reference'
    for side, hit in dock.buttons.items():
        assert hit.width() == 30 and session.viewport().contains(hit)
        send(canvas, QEvent.Type.MouseMove, hit.center())
        assert session.drag['snap'].side == side
    assert colored_pixels(canvas.grab(), (80, 232, 196)) > 100
