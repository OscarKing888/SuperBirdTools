"""叠加编辑的视口手柄和吸附线。绘制与命中使用同一份 Qt 逻辑像素几何。"""
from __future__ import annotations

from dataclasses import dataclass
import math

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPen, QPolygonF

from birdstamp.overlays.layout import region_anchor


_HANDLE_SIZE = 30
_REVEAL_DISTANCE = 44
_DIRECTIONS = {'left': (-1, 0), 'right': (1, 0), 'top': (0, -1), 'bottom': (0, 1)}
_SIDE_NAMES = {'left': '左侧', 'right': '右侧', 'top': '上方', 'bottom': '下方'}
ALIGN_NAMES = (('左边对齐', '水平居中', '右边对齐'), ('顶边对齐', '垂直居中', '底边对齐'))
_DOCK = QColor('#50E8C4')
_GUIDE = QColor('#FF9BE6')
_DARK = QColor('#142832')


def _clamp(value, low, high):
    return min(max(value, low), high)


def _fit(rect, viewport):
    rect = QRectF(rect)
    rect.moveLeft(_clamp(rect.left(), viewport.left(), viewport.right()-rect.width()))
    rect.moveTop(_clamp(rect.top(), viewport.top(), viewport.bottom()-rect.height()))
    return rect


@dataclass
class DockHandles:
    key: str
    outline: QRectF
    buttons: dict[str, QRectF]

    def hit(self, point, previous_side=None):
        for side, button in self.buttons.items():
            if button.contains(point):
                return side
        if previous_side in self.buttons and self.buttons[previous_side].adjusted(-4, -4, 4, 4).contains(point):
            return previous_side
        return None

    def contains_path(self, point):
        area = self.outline
        for hit in self.buttons.values():
            area = area.united(hit)
        return area.adjusted(-4, -4, 4, 4).contains(point)


def dock_handles(key, rect, viewport):
    visible = rect.intersected(viewport)
    if visible.isEmpty():
        return None
    # 小图层的四个热区向外展开。靠视口边缘时把十字收回屏内，各方向仍可独立命中。
    half = min(_HANDLE_SIZE/2, (min(viewport.width(), viewport.height())-4)/6)
    if half <= 0:
        return None
    inside = viewport.adjusted(half+2, half+2, -half-2, -half-2)
    spacing = min(2*half+2, inside.width()/2, inside.height()/2)
    cx = _clamp(visible.center().x(), inside.left()+spacing, inside.right()-spacing)
    cy = _clamp(visible.center().y(), inside.top()+spacing, inside.bottom()-spacing)
    centers = {
        'left': (max(inside.left(), min(visible.left()-5, cx-spacing)), cy),
        'right': (min(inside.right(), max(visible.right()+5, cx+spacing)), cy),
        'top': (cx, max(inside.top(), min(visible.top()-5, cy-spacing))),
        'bottom': (cx, min(inside.bottom(), max(visible.bottom()+5, cy+spacing))),
    }
    return DockHandles(key, rect, {s: QRectF(x-half, y-half, 2*half, 2*half) for s, (x, y) in centers.items()})


def nearby_handles(point, targets, boxes, viewport, *, whole_group, previous, active_side):
    if not viewport.contains(point):
        return None, None
    current = None
    if previous and previous.key in boxes:
        current = dock_handles(previous.key, boxes[previous.key], viewport)
        side = current.hit(point, active_side) if current else None
        if side:
            return current, side
    best = None
    for key, rect in boxes.items():
        target = targets[key]
        if target.locked:
            continue
        dx = max(0., rect.left()-point.x(), point.x()-rect.right())
        dy = max(0., rect.top()-point.y(), point.y()-rect.bottom())
        distance = math.hypot(dx, dy)
        if distance > _REVEAL_DISTANCE:
            continue
        # 整组拖动优先同行/组合，单项拖动可选中嵌套列中的具体成员。
        rank = (distance, bool(target.direction) != whole_group, rect.width()*rect.height())
        if best is None or rank <= best[0]:
            best = rank, key
    if best is None:
        # 角落的小目标会把箭头移到屏内。慢慢穿过目标与箭头之间的空隙也应保持可见。
        if current and current.contains_path(point):
            return current, None
        return None, None
    key = best[1]
    handles = dock_handles(key, boxes[key], viewport)
    return handles, handles.hit(point) if handles else None


@dataclass(frozen=True)
class AlignmentGuide:
    axis: int
    key: str | None
    moving_anchor: int
    target_anchor: int
    position: float
    reference: QRectF

    def matches(self, moving):
        return abs(_anchors(moving, self.axis)[self.moving_anchor] - self.position) < .5


def _anchors(rect, axis):
    if axis == 0:
        return rect.left(), rect.center().x(), rect.right()
    return rect.top(), rect.center().y(), rect.bottom()


def _nearest_anchor(moving, reference, whole_group, preferred, held, distance, visible):
    best = None
    for src, value in enumerate(moving):
        for dest in ((src,) if whole_group else range(3)):
            if not visible[0] <= reference[dest] <= visible[1]:
                continue
            delta = reference[dest] - value
            keeping = (src, dest) == held
            if abs(delta) > distance * (1.75 if keeping else 1.):
                continue
            # 同一参照先取最近的同类边。等高或等宽时，按画面区域决定提示哪条线。
            rank = (not keeping, src != dest, round(abs(delta), 4), src != preferred)
            if best is None or rank < best[0]:
                best = rank, src, dest, delta
    return best


def align_drag(moving, frame, targets, boxes, whole_group, distance, previous, *, viewport):
    """在两个轴上分别选择参照，吸附后允许指针在稍大的范围内抖动。"""
    offset = [0., 0.]
    guides = []
    if distance <= 0:
        return QPointF(), guides
    references = [(None, frame, False)]
    for key, rect in boxes.items():
        target = targets[key]
        if not whole_group or target.direction or target.parent is None:
            references.append((key, rect, bool(target.direction)))
    for axis in (0, 1):
        best = None
        prior = next((g for g in previous if g.axis == axis), None)
        moving_anchors = _anchors(moving, axis)
        first, _, last = _anchors(frame, axis)
        low, _, high = _anchors(viewport, axis)
        # 贴着视口边缘时仍可吸附到成片外沿；放大后跳过完全不可见的参照。
        visible = low-distance, high+distance
        preferred = 2*region_anchor(moving_anchors[0]-first, moving_anchors[2]-first, last-first)
        moving_cross_center = _anchors(moving, 1-axis)[1]
        for key, rect, group in references:
            anchors = _anchors(rect, axis)
            held = (prior.moving_anchor, prior.target_anchor) if prior is not None and key == prior.key else None
            match = _nearest_anchor(moving_anchors, anchors, whole_group, preferred, held, distance, visible)
            if match is None:
                continue
            (not_held, crossed, separation, off_region), src, dest, delta = match
            across = abs(moving_cross_center - _anchors(rect, 1-axis)[1])
            # 靠近画框时，仍可像两排右对齐一样，优先对齐邻组的同侧边。
            preferred_group = whole_group and group and not off_region
            rank = (not_held, crossed, not preferred_group, separation, across)
            if best is None or rank < best[0]:
                best = rank, delta, AlignmentGuide(axis, key, src, dest, anchors[dest], rect)
        if best:
            _, offset[axis], guide = best
            guides.append(guide)
    return QPointF(*offset), guides


def _pen(color, width):
    pen = QPen(color, width)
    pen.setCosmetic(True)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _label_size(metrics, text, extra=0):
    return metrics.horizontalAdvance(text)+14+extra, max(22, metrics.height()+4)


def group_grip(outline, viewport, metrics, text, avoid):
    if not outline.intersects(viewport):
        return QRectF()
    w, h = _label_size(metrics, text, 14)
    visible = outline.intersected(viewport)
    gap = 12
    positions = [(x, y) for y in (visible.top()-h-gap, visible.bottom()+gap)
                 for x in (visible.left(), visible.right()-w)]
    positions.extend([(visible.left()-w-gap, visible.top()), (visible.right()+gap, visible.top())])
    choices = [_fit(QRectF(x, y, w, h), viewport) for x, y in positions]
    clear = [r for r in choices if not any(r.adjusted(-9, -9, 9, 9).contains(p) for p in avoid)]
    return next((r for r in clear if not r.intersects(outline)), (clear or choices)[0])


def paint_grip(painter, rect, text):
    if rect.isEmpty():
        return
    painter.setPen(_pen(_DOCK, 1.3))
    painter.setBrush(_DARK)
    painter.drawRoundedRect(rect, 5, 5)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_DOCK)
    for x in (7, 11):
        for y in (-4, 0, 4):
            painter.drawEllipse(QPointF(rect.left()+x, rect.center().y()+y), 1.1, 1.1)
    painter.setPen(QColor('white'))
    painter.drawText(rect.adjusted(15, 0, 0, 0), Qt.AlignmentFlag.AlignCenter, text)


def _badge(painter, text, rect, color):
    painter.setPen(_pen(color, 1))
    painter.setBrush(_DARK)
    painter.drawRoundedRect(rect, 4, 4)
    painter.setPen(QColor('white'))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


def paint_dock(painter, handles, side, target_rect, viewport):
    outline = handles.outline
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen(_DARK, 3))
    painter.drawRect(outline)
    painter.setPen(_pen(_DOCK, 1.5))
    painter.drawRect(outline)
    if side:
        rect = target_rect
        ends = {'left': (rect.topLeft(), rect.bottomLeft()), 'right': (rect.topRight(), rect.bottomRight()),
                'top': (rect.topLeft(), rect.topRight()), 'bottom': (rect.bottomLeft(), rect.bottomRight())}
        painter.setPen(_pen(_DOCK, 4))
        painter.drawLine(*ends[side])
        top = min(button.top() for button in handles.buttons.values())
        bottom = max(button.bottom() for button in handles.buttons.values())
        text = '松开停靠到'+_SIDE_NAMES[side]
        w, h = _label_size(painter.fontMetrics(), text)
        y = top-h-4 if top-h-4 >= viewport.top() else bottom+4
        _badge(painter, text, _fit(QRectF(outline.center().x()-w/2, y, w, h), viewport), _DOCK)
    for name, hit in handles.buttons.items():
        active = name == side
        chip = hit.adjusted(2, 2, -2, -2)
        painter.setBrush(_DOCK if active else _DARK)
        painter.setPen(_pen(_DARK if active else _DOCK, 2))
        painter.drawRoundedRect(chip, 5, 5)
        dx, dy = _DIRECTIONS[name]
        unit = QPointF(dx, dy)
        normal = QPointF(-dy, dx)
        center = chip.center()
        tip = center + unit*6
        painter.setPen(_pen(_DARK if active else QColor('white'), 2))
        painter.drawLine(center-unit*6, tip)
        painter.drawPolyline(QPolygonF([tip-unit*5+normal*5, tip, tip-unit*5-normal*5]))


def _paint_guide_line(painter, guide, moving, viewport):
    axis = guide.axis
    start, _, end = _anchors(viewport, axis)
    pos = _clamp(guide.position, start, end)
    bounds = moving.united(guide.reference).intersected(viewport)
    if bounds.isEmpty():
        return
    low, mid, high = _anchors(bounds, 1-axis)
    def point(along, across=0):
        return QPointF(pos+across, along) if axis == 0 else QPointF(along, pos+across)
    for color, width in ((_DARK, 4), (_GUIDE, 2)):
        painter.setPen(_pen(color, width))
        painter.drawLine(point(low-4), point(high+4))
        for rect, anchor in ((moving, guide.moving_anchor), (guide.reference, guide.target_anchor)):
            first, middle, last = _anchors(rect, 1-axis)
            if anchor == 1:
                painter.drawLine(point(middle, -5), point(middle, 5))
            else:
                inward = 7 if anchor == 0 else -7
                for tick in (first, last):
                    painter.drawLine(point(tick), point(tick, inward))
    return mid


def _alignment_badge_rect(axis, pos, mid, width, height, viewport, occupied):
    gap = 7
    if axis == 0:
        origins = ((x, y) for x in (pos-width-gap, pos+gap) for y in (mid-height/2, mid+gap, mid-height-gap))
    else:
        origins = ((x, y) for y in (pos-height-gap, pos+gap) for x in (mid-width/2, mid+gap, mid-width-gap))
    candidates = [QRectF(x, y, width, height) for x, y in origins]
    choices = [r for r in candidates if viewport.contains(r)] + [_fit(r, viewport) for r in candidates]
    return next((r for r in choices if not any(r.adjusted(-3, -3, 3, 3).intersects(o) for o in occupied)), choices[0])


def paint_alignments(painter, guides, moving, viewport):
    # 先画完两个轴的线，再排标签，交点处的线和标签不会盖住另一方向的文字。
    labels = {}
    for guide in guides:
        mid = _paint_guide_line(painter, guide, moving, viewport)
        if mid is not None and guide.moving_anchor == guide.target_anchor:
            text = ALIGN_NAMES[guide.axis][guide.moving_anchor]
            w, h = _label_size(painter.fontMetrics(), text)
            labels[text] = _alignment_badge_rect(guide.axis, guide.position, mid, w, h, viewport, labels.values())
    for text, rect in labels.items():
        _badge(painter, text, rect, _GUIDE)
