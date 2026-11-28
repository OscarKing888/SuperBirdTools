"""可嵌套的行/列布局：真实边界测量、吸附建议与文档编辑，不依赖 Qt。"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
import uuid


def normalize_layouts(raw, items):
    from .model import number
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError('overlay_layouts 必须为列表')
    leaves = {i['id'] for i in items if i['type'] != 'background'}
    groups = {}
    for node in raw:
        key = str(node.get('id', ''))
        if not key or key in groups or key in {i['id'] for i in items}:
            raise ValueError('布局 ID 缺失或重复')
        direction = node.get('direction', 'row')
        groups[key] = dict(id=key, direction=direction if direction in ('row', 'down', 'up') else 'row',
            children=list(node.get('children', [])), gap=number(node.get('gap'), .006, 0, 1),
            align=node.get('align') if node.get('align') in ('start', 'center', 'end') else 'center',
            x=number(node.get('x'), .5), y=number(node.get('y'), .5),
            anchor_x=number(node.get('anchor_x'), .5, 0, 1),
            anchor_y=number(node.get('anchor_y'), .5, 0, 1))
    parents = {}
    for node in groups.values():
        children = []
        for child in node['children']:
            if child not in leaves and child not in groups:
                continue  # 删除图层后清理悬空引用。
            if child in parents:
                raise ValueError('同一元素不能属于多个布局')
            parents[child] = node['id']
            children.append(child)
        node['children'] = children
    for key in groups:
        seen = set()
        while key in parents:
            if key in seen:
                raise ValueError('布局不能循环嵌套')
            if len(seen) >= 64:
                raise ValueError('布局嵌套不能超过 64 层')
            seen.add(key)
            key = parents[key]
    # 空组合移除；单成员组合保留锚点，避免删除兄弟后剩余内容跳位。
    changed = True
    while changed:
        empty = {key for key, node in groups.items() if not node['children']}
        changed = bool(empty)
        for key in empty:
            del groups[key]
        for node in groups.values():
            node['children'] = [key for key in node['children'] if key not in empty]
    return list(groups.values())


def indexes(doc):
    groups = {node['id']: node for node in doc.get('overlay_layouts', [])}
    parents = {child: node['id'] for node in groups.values() for child in node['children']}
    return groups, parents


def ancestors(doc, key):
    groups, parents = indexes(doc)
    result = []
    while key in parents:
        key = parents[key]
        result.append(groups[key])
    return result


def members(doc, key):
    groups, _ = indexes(doc)
    if key not in groups:
        return [key]
    return [leaf for child in groups[key]['children'] for leaf in members(doc, child)]


def bounds(layers, *, content=False):
    points = [point for layer in layers for point in layer.corners(content=content)]
    if not points:
        return (0., 0., 0., 0.)
    return (min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points))


def region_anchor(start, end, extent):
    """按组合中心所在的成片区域选择固定点，两侧各占 30%。"""
    center = (start + end) / 2
    if center <= extent * .30:
        return 0.
    if center >= extent * .70:
        return 1.
    return .5


def arrange(doc, layers, size, *, rect=None):
    """按完整边界预留空间，横行居中使用可见内容；安全区仅调整间距、换行和位置。"""
    from .safe_area import clamp_start
    groups, parents = indexes(doc)
    measured, positions = {}, {}
    content_y = {}  # 相对各节点顶边的可见范围，嵌套组合也可作为一项居中。
    available = (rect[2]-rect[0], rect[3]-rect[1]) if rect else None

    def measure(key):
        if key not in groups:
            layer = layers.get(key)
            if layer is None:
                return None
            l, t, r, b = bounds([layer])
            measured[key] = (r-l, b-t)
            _, ink_top, _, ink_bottom = bounds([layer], content=True)
            content_y[key] = (ink_top-t, ink_bottom-t)
            return measured[key]
        node = groups[key]
        children = [child for child in node['children'] if measure(child) is not None]
        if not children:
            return None
        if node['direction'] == 'up':
            children.reverse()
        axis = 0 if node['direction'] == 'row' else 1
        gap = node['gap'] * min(size)
        total = sum(measured[child][axis] for child in children)
        if available and len(children) > 1:
            gap = min(gap, max(0., (available[axis]-total)/(len(children)-1)))
        lines = [children]
        if available and axis == 0 and total > available[0]:
            # 行内容本身过宽：恢复正常间距后按成员换行，不拆开文字/嵌套组合。
            gap = node['gap'] * min(size)
            lines, line, used = [], [], 0.
            for child in children:
                width = measured[child][0]
                if line and used+gap+width > available[0]:
                    lines.append(line)
                    line, used = [], 0.
                used += (gap if line else 0.)+width
                line.append(child)
            lines.append(line)
        # 从各项顶边量到同一条对齐线，线上/线下分别取最大值，确保阴影和留白也放得下。
        align = {'start': 0, 'center': .5, 'end': 1}[node['align']]
        if axis == 0 and node['align'] == 'center':
            anchors = {c: sum(content_y[c])/2 for c in children}
        else:
            anchors = {c: measured[c][1-axis]*align for c in children}
        extents = []
        for line in lines:
            length = sum(measured[c][axis] for c in line)+gap*(len(line)-1)
            leading = max(anchors[c] for c in line)
            trailing = max(measured[c][1-axis]-anchors[c] for c in line)
            extents.append((length, leading+trailing, leading))
        line_gap = node['gap']*min(size) if len(lines) > 1 else 0.
        if available and len(lines) > 1:
            line_gap = min(line_gap, max(0., (available[1]-sum(e[1] for e in extents))/(len(lines)-1)))
        result = [0., 0.]
        result[axis] = max(e[0] for e in extents)
        result[1-axis] = sum(e[1] for e in extents)+line_gap*(len(lines)-1)
        measured[key] = tuple(result)
        positions[key] = []
        cross_offset = 0.
        for line, (length, thickness, leading) in zip(lines, extents):
            # 换行后的短行沿原固定边对齐。
            offset = (result[axis]-length)*node['anchor_x'] if len(lines) > 1 else 0.
            for child in line:
                pos = [0., 0.]
                pos[axis] = offset
                pos[1-axis] = cross_offset+leading-anchors[child]
                positions[key].append((child, pos))
                offset += measured[child][axis]+gap
            cross_offset += thickness+line_gap
        content_y[key] = (min(pos[1]+content_y[c][0] for c, pos in positions[key]),
                          max(pos[1]+content_y[c][1] for c, pos in positions[key]))
        return measured[key]

    def place(key, left, top):
        if key not in groups:
            w, h = measured[key]
            layers[key] = replace(layers[key], center=(left+w/2, top+h/2))
            return
        for child, pos in positions[key]:
            place(child, left+pos[0], top+pos[1])

    for key, node in groups.items():
        if key in parents:
            continue
        extent = measure(key)
        if extent:
            pos = [node['x']*size[0]-node['anchor_x']*extent[0],
                   node['y']*size[1]-node['anchor_y']*extent[1]]
            if rect:
                for axis, anchor in enumerate((node['anchor_x'], node['anchor_y'])):
                    pos[axis] = clamp_start(pos[axis], extent[axis], rect[axis], rect[axis+2], anchor)
            place(key, *pos)
    return layers


def freeze(doc, scene, ids=None):
    """离开布局时保留已显示的位置和旧避让产生的真实字号。"""
    for layer in scene.layers:
        if ids is None or layer.item['id'] in ids:
            target = next(i for i in doc['overlays'] if i['id'] == layer.item['id'])
            target.update(layer.manual_item(scene.size))


def detach(doc, key, scene):
    result = deepcopy(doc)
    freeze(result, scene, [key])
    for node in result.get('overlay_layouts', []):
        node['children'] = [child for child in node['children'] if child != key]
    return result


@dataclass(frozen=True)
class Snap:
    target: str
    direction: str
    before: bool
    rect: tuple[float, float, float, float]
    from_handle: bool = False

    @property
    def side(self):
        if self.direction == 'row':
            return 'left' if self.before else 'right'
        return 'top' if self.before else 'bottom'


@dataclass(frozen=True)
class LayoutTarget:
    key: str
    rect: tuple[float, float, float, float]
    ink_center_y: float
    direction: str | None
    parent: str | None
    locked: bool

    def snap_at(self, side, targets):
        """左右可插入行内指定成员，上下停靠到其所在的整行。"""
        row = side in ('left', 'right')
        target = self
        while not row and target.parent in targets and targets[target.parent].direction == 'row':
            target = targets[target.parent]
        return Snap(target.key, 'row' if row else 'down', side in ('left', 'top'), target.rect, from_handle=True)


def layout_targets(doc, layers, moving_id):
    """从手势开始时的场景收集稳定参照。锁定组合只可参照对齐。"""
    groups, parents = indexes(doc)
    moving_ids = set(members(doc, moving_id))
    def root(key):
        while key in parents:
            key = parents[key]
        return key
    locked_roots = {root(item['id']) for item in doc['overlays'] if item.get('locked')}
    subsets = {}
    excluded = {node['id'] for node in ancestors(doc, moving_id)}
    for layer in layers:
        key = layer.item['id']
        if key in moving_ids or layer.item['type'] == 'background' or layer.item.get('opacity', 100) <= 0:
            continue
        subsets[key] = [layer]
        while key in parents:
            key = parents[key]
            if key not in excluded:
                subsets.setdefault(key, []).append(layer)
    targets = {}
    for key, subset in subsets.items():
        _, ink_top, _, ink_bottom = bounds(subset, content=True)
        targets[key] = LayoutTarget(key, bounds(subset), (ink_top+ink_bottom)/2,
                                    groups.get(key, {}).get('direction'), parents.get(key), root(key) in locked_roots)
    return targets


def snap_candidate(doc, layers, moving, threshold, gap, *, targets=None):
    """邻边吸附保留原手势，显式方向手柄共用同一套目标和组合规则。"""
    moving_id = moving.item['id']
    if targets is None:
        targets = layout_targets(doc, layers, moving_id)
    groups, _ = indexes(doc)
    a = bounds([moving])
    moving_layers = [moving]
    if moving_id in groups:
        moving_ids = set(members(doc, moving_id))
        moving_layers = [v for v in layers if v.item['id'] in moving_ids]
    _, moving_top, _, moving_bottom = bounds(moving_layers, content=True)
    best = None
    for key, target in targets.items():
        if target.locked:
            continue
        b = target.rect
        for axis, direction in ((0, 'row'), (1, 'down')):
            # 列中的单项允许左右组合成一行，join 会在原列位置嵌套新行。
            # 已有行的上下组合仍以整行为目标，避免拆散同一行。
            if axis == 1 and target.parent in groups and groups[target.parent]['direction'] == 'row':
                continue
            cross = 1-axis
            cross_distance = min(abs(a[cross]-b[cross]), abs(a[cross+2]-b[cross+2]),
                                 abs((a[cross]+a[cross+2]-b[cross]-b[cross+2])/2))
            if direction == 'row':
                cross_distance = min(cross_distance, abs((moving_top+moving_bottom)/2 - target.ink_center_y))
            if cross_distance > threshold[cross]:
                continue
            for before, distance in ((True, abs(a[axis+2]+gap-b[axis])),
                                     (False, abs(a[axis]-gap-b[axis+2]))):
                if distance > threshold[axis]:
                    continue
                score = distance/threshold[axis] + cross_distance/threshold[cross]
                # 单项拖到列中某一行旁时，列外框不能抢走同距离的行目标。
                # 沿已有行/列插入和拖动整组仍优先整组，减少嵌套深度。
                if (direction == 'row' and key in groups
                        and groups[key]['direction'] != 'row' and moving.item['id'] not in groups):
                    score += .02
                else:
                    score += 0 if key in groups else .01
                if best is None or score < best[0]:
                    best = (score, Snap(key, direction, before, b))
    return best[1] if best else None


def join(doc, moving_id, snap, scene, gap=.006):
    result = detach(doc, moving_id, scene)
    groups, parents = indexes(result)
    target = snap.target
    # 沿已有行/列插入；跨方向则包一层组合。
    owner = groups.get(parents.get(target))
    matching = lambda node: node and (node['direction'] == 'row') == (snap.direction == 'row')
    if matching(groups.get(target)):
        owner = groups[target]
        position = 0 if snap.before else len(owner['children'])
        if owner['direction'] == 'up':
            position = len(owner['children'])-position
        owner['children'].insert(position, moving_id)
    elif matching(owner):
        position = owner['children'].index(target)
        after = not snap.before
        if owner['direction'] == 'up':
            after = not after
        owner['children'].insert(position+int(after), moving_id)
    else:
        l, t, r, b = snap.rect
        ay = None
        alignments = {'center': .5, 'start': 0., 'end': 1.}
        ids = set(members(doc, moving_id))
        moving_layers = [v for v in scene.layers if v.item['id'] in ids]
        left, top, right, bottom = bounds(moving_layers)
        gap_px = gap * min(scene.size)
        if snap.direction == 'row':
            # 以目标不动、相邻边吸附后的整排宽度选固定边，保留用户放置的位置。
            extra = right - left + gap_px
            if snap.before:
                l -= extra
            else:
                r += extra
            ax = region_anchor(l, r, scene.size[0])
            alignment = 'center'
            # 两列并排时沿目标列的固定边生长；普通图文仍按可见内容居中。
            if target in groups and moving_id in groups and groups[moving_id]['direction'] != 'row':
                ay = groups[target]['anchor_y']
                alignment = min(alignments, key=lambda name: abs(alignments[name]-ay))
            if alignment == 'center':
                target_ids = set(members(doc, target))
                _, target_top, _, target_bottom = bounds((v for v in scene.layers if v.item['id'] in target_ids), content=True)
                _, ink_top, _, ink_bottom = bounds(moving_layers, content=True)
                shift = (target_top+target_bottom-ink_top-ink_bottom)/2
            else:
                shift = t-top if alignment == 'start' else b-bottom
            t, b = min(t, top+shift), max(b, bottom+shift)
        else:
            target_row = groups.get(target, {}).get('direction') == 'row'
            moving_row = groups.get(moving_id, {}).get('direction') == 'row'
            if snap.from_handle or (target_row and moving_row):
                # 明确指向上下箭头时，以目标的固定边对齐，与从哪里抓起元素无关。
                ax = groups[target]['anchor_x'] if target_row else region_anchor(l, r, scene.size[0])
                alignment = min(alignments, key=lambda name: abs(alignments[name]-ax))
            else:
                ax = 0 if (l+r)/2 < scene.size[0]/3 else 1 if (l+r)/2 > scene.size[0]*2/3 else .5
                distances = {'center': abs((left+right-l-r)/2), 'start': abs(left-l), 'end': abs(right-r)}
                alignment = min(distances, key=distances.get)
            # 新列以目标原位扩展，松手前后的目标边与手柄一致。
            extra_width = max(0., (right-left)-(r-l))
            l -= extra_width * alignments[alignment]
            r += extra_width * (1-alignments[alignment])
            if snap.before:
                t -= bottom-top+gap_px
            else:
                b += bottom-top+gap_px
        if ay is None:
            ay = region_anchor(t, b, scene.size[1])
        node = dict(id='layout-'+uuid.uuid4().hex, direction=snap.direction,
                    children=[moving_id, target] if snap.before else [target, moving_id],
                    gap=gap, align=alignment, x=(l+(r-l)*ax)/scene.size[0],
                    y=(t+(b-t)*ay)/scene.size[1], anchor_x=ax, anchor_y=ay)
        if owner:
            owner['children'][owner['children'].index(target)] = node['id']
        result.setdefault('overlay_layouts', []).append(node)
    freeze(result, scene, [moving_id] + members(doc, target))
    return result


def move_group(doc, key, scene, dx, dy, *, row_anchor=None, vertical_anchor=None):
    """按吸附线固定组合边。自由拖动按实际落点判区，保留未移动轴上的固定点。"""
    from .safe_area import clamp_start
    result = deepcopy(doc)
    groups, _ = indexes(result)
    node = groups[key]
    ids = set(members(doc, key))
    visible = [layer for layer in scene.layers if layer.item['id'] in ids]
    box = bounds(visible)
    for axis, (coord, delta, snap) in enumerate((('x', dx, row_anchor), ('y', dy, vertical_anchor))):
        if abs(delta) < 1e-6 and snap is None:
            continue
        canvas_extent = scene.size[axis]
        if not visible or (axis == 0 and node['direction'] != 'row' and snap is None):
            node[coord] += delta / canvas_extent
            continue
        start = box[axis] + delta
        extent = box[axis+2] - box[axis]
        if scene.layout_rect:
            low, high = scene.layout_rect[axis], scene.layout_rect[axis+2]
            clamped = clamp_start(start, extent, low, high, snap if snap is not None else node['anchor_'+coord])
            if abs(clamped-start) > 1e-6:
                snap = None
            start = clamped
        anchor = snap if snap is not None else region_anchor(start, start+extent, canvas_extent)
        if scene.layout_rect and extent > high-low:
            start = clamp_start(start, extent, low, high, anchor)
        node['anchor_'+coord] = anchor
        node[coord] = (start+extent*anchor) / canvas_extent
    return result


def anchor_group(doc, key, anchor, scene):
    """更换固定边而不移动当前组合；横向传入 None 时按可见位置选择。"""
    result = deepcopy(doc)
    groups, _ = indexes(result)
    node = groups[key]
    ids = members(result, key)
    visible = [v for v in scene.layers if v.item['id'] in ids]
    if not visible:
        return result
    l, t, r, b = bounds(visible)
    ax, ay = anchor
    if ax is None:
        ax = region_anchor(l, r, scene.size[0])
    node.update(anchor_x=ax, anchor_y=ay, x=(l+(r-l)*ax)/scene.size[0], y=(t+(b-t)*ay)/scene.size[1])
    return result


def dissolve(doc, key, scene):
    result = deepcopy(doc)
    groups, parents = indexes(result)
    freeze(result, scene, members(result, key))
    for child in groups[key]['children']:
        if child in groups:
            node = groups[child]
            result = anchor_group(result, child, (node['anchor_x'], node['anchor_y']), scene)
    groups, parents = indexes(result)
    if key in parents:
        parent = groups[parents[key]]
        pos = parent['children'].index(key)
        parent['children'][pos:pos+1] = groups[key]['children']
    result['overlay_layouts'] = [n for n in result['overlay_layouts'] if n['id'] != key]
    return result
