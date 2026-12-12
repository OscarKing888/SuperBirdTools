"""叠加层画布编辑：显示坐标与成片坐标隔离，手势只在松手时提交。"""
from __future__ import annotations

from dataclasses import replace
from copy import deepcopy
import math
from PyQt6.QtCore import QObject, QEvent, Qt, QPointF, QRectF
from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF, QKeySequence
from PyQt6.QtWidgets import QApplication
from .edit_modes import EditMode
from .editor_utils import pil_to_qpixmap
from . import editor_options
from . import overlay_drag_guides as drag_ui
from birdstamp.overlays.render import Scene, compose_scene
from birdstamp.overlays.pinyin import position_pinyin_layers
from birdstamp.overlays import layout as flow

EDIT_MODE_OVERLAY = 'overlay'


class OverlaySession(QObject):
    def __init__(self, canvas, panel, *, committed=lambda:None):
        super().__init__(canvas)
        self.canvas, self.panel = canvas, panel
        self.committed = committed
        panel.manual_geometry = lambda: self.selected_layer().manual_item(self.scene.size) if self.selected_layer() else None
        panel.layout_scene = self._scene_for_edit
        self.scene = None
        self.base = None
        self.crop = (0,0,1,1)
        self.postprocess = None
        self.drag = None
        self.space = False
        self.guides = []
        self._over_grip = False
        self._drawing = False
        self._original_pixmap = None
        canvas.overlay_session = self
        canvas.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        canvas.installEventFilter(self)
        panel.selectionChanged.connect(lambda _id:canvas.update())
        canvas._edit_modes.register(OverlayEditMode())

    def capture(self, full_image, scene, crop=None, postprocess=None):
        self.clear()
        self.scene = scene
        self.base = full_image.copy()
        self.base.thumbnail((editor_options.OVERLAY_PREVIEW_MAX_EDGE,)*2)
        self.crop = crop or (0,0,1,1)
        self.postprocess = postprocess

    def clear(self):
        if self.drag or self._over_grip or self._original_pixmap is not None: self.cancel()
        if self.scene: self.scene.close()
        if self.base: self.base.close()
        self.scene = self.base = None
        self.postprocess = None

    def active(self):
        return self.canvas.edit_mode()==EDIT_MODE_OVERLAY and self.scene is not None

    def _scene_for_edit(self):
        # 提交输入会同步清空旧场景。只有需要命中或计算位置时才提前刷新待绘制的预览。
        self.panel.flush_text()
        if self.scene is None and self.canvas.edit_mode() == EDIT_MODE_OVERLAY:
            self.committed()
        return self.scene

    def target(self):
        rect=self.canvas.display_rect()
        if rect is None: return QRectF()
        l,t,r,b=self.crop
        return QRectF(rect.left()+l*rect.width(),rect.top()+t*rect.height(),(r-l)*rect.width(),(b-t)*rect.height())

    def to_widget(self,point):
        r=self.target()
        return QPointF(r.left()+point[0]*r.width()/self.scene.size[0],r.top()+point[1]*r.height()/self.scene.size[1])

    def to_scene(self,point):
        r=self.target()
        if r.width()<=0 or r.height()<=0: return (0,0)
        return ((point.x()-r.left())*self.scene.size[0]/r.width(),(point.y()-r.top())*self.scene.size[1]/r.height())

    def selected_layer(self):
        if self.drag: return self.drag['preview']
        return next((v for v in self.scene.layers if v.item['id']==self.panel.selected_id),None) if self.scene else None

    def handles(self,layer):
        points=[self.to_widget(p) for p in layer.corners()]
        top=(points[0]+points[1])/2
        center=self.to_widget(layer.center)
        vector=top-center
        length=max(.001,math.hypot(vector.x(),vector.y()))
        rotate=top+vector*(28/length)
        result={f'corner{i}':p for i,p in enumerate(points)}
        if layer.item['type']=='background':
            result.update({f'edge{i}':(points[i]+points[(i+1)%4])/2 for i in range(4)})
        result['rotate']=rotate
        return result

    def widget_rect(self, bounds, frame=None):
        if frame is None:
            frame = self.target()
        left, top, right, bottom = bounds
        sx, sy = frame.width()/self.scene.size[0], frame.height()/self.scene.size[1]
        return QRectF(frame.left()+left*sx, frame.top()+top*sy, (right-left)*sx, (bottom-top)*sy)

    def viewport(self):
        return QRectF(self.canvas.contentsRect()).adjusted(2, 2, -2, -2)

    def group_control(self, layer):
        doc, layers = self.panel.doc, self.scene.layers
        if self.drag and self.drag['document'] is not None:
            doc, layers = self.drag['document'], self.drag['layers']
        chain = flow.ancestors(doc, layer.item['id'])
        if not chain:
            return None
        root = chain[-1]
        ids = set(flow.members(doc, root['id']))
        outline = self.widget_rect(flow.bounds(v for v in layers if v.item['id'] in ids))
        text = '移动整排' if root['direction'] == 'row' else '移动整组'
        grip = QRectF()
        if not self.drag and not any(i['locked'] for i in doc['overlays'] if i['id'] in ids):
            grip = drag_ui.group_grip(outline, self.viewport(), self.canvas.fontMetrics(), text,
                                      self.handles(layer).values())
        return outline, grip, text

    def press(self,event):
        if self.canvas.edit_mode() != EDIT_MODE_OVERLAY or self.space or event.button() != Qt.MouseButton.LeftButton:
            return False
        self.canvas.setFocus(Qt.FocusReason.MouseFocusReason)
        self._scene_for_edit()
        if not self.active():
            return False
        layer=self.selected_layer(); handle=None
        control = self.group_control(layer) if layer else None
        by_grip = bool(control and control[1].contains(event.position()))
        if layer and not layer.item['locked']:
            distances=[(math.hypot(p.x()-event.position().x(),p.y()-event.position().y()),h) for h,p in self.handles(layer).items()]
            distance,hit=min(distances)
            if distance<=9:
                handle=hit
                by_grip=False
        point=self.to_scene(event.position())
        if by_grip:
            handle = 'move'
        elif handle is None:
            layer=next((v for v in reversed(self.scene.layers) if not v.item['locked'] and v.contains(point)),None)
            self.panel.select(layer.item['id'] if layer else '')
            handle='move'
        if layer:
            self._original_pixmap=self.canvas._source_pixmap
            self.drag=dict(original=layer,preview=layer,start=point,handle=handle,changed=False,
                           by_grip=by_grip, last_pos=QPointF(event.position()), started=False,
                           modifiers=event.modifiers(), document=None, layers=None, snap=None, dock=None)
            self.canvas.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept(); return True

    def move(self,event):
        if not self.active(): return False
        if not self.drag:
            layer = self.selected_layer()
            control = self.group_control(layer) if layer and not self.space else None
            if control and control[1].contains(event.position()):
                self.canvas.setCursor(Qt.CursorShape.OpenHandCursor)
                self._over_grip = True
                return True
            if self._over_grip:
                self._over_grip = False
                self.canvas.unsetCursor()
            return False
        self._update_drag(event.position(), event.modifiers())
        event.accept()
        return True

    def _transform_layer(self, point, modifiers):
        d=self.drag; layer=d['original']; handle=d['handle']
        x,y=layer.center; sx,sy=d['start']; px,py=point
        if handle=='rotate':
            delta=math.degrees(math.atan2(py-y,px-x)-math.atan2(sy-y,sx-x))
            angle=(layer.rotation+delta)%360
            if modifiers & Qt.KeyboardModifier.ShiftModifier: angle=round(angle/editor_options.OVERLAY_ROTATION_STEP)*editor_options.OVERLAY_ROTATION_STEP
            return replace(layer,rotation=angle)
        if handle.startswith('edge'):
            angle=math.radians(-layer.rotation)
            dx,dy=(px-x)*math.cos(angle)-(py-y)*math.sin(angle),(px-x)*math.sin(angle)+(py-y)*math.cos(angle)
            w,h=layer.size
            if int(handle[-1])%2: w=max(1,abs(dx)*2)
            else: h=max(1,abs(dy)*2)
            return replace(layer,size=(w,h))
        index=int(handle[-1])
        corner=layer.corners()[index]
        anchor=layer.center if modifiers & Qt.KeyboardModifier.AltModifier else layer.corners()[(index+2)%4]
        vx,vy=corner[0]-anchor[0],corner[1]-anchor[1]
        tx,ty=corner[0]+px-sx-anchor[0],corner[1]+py-sy-anchor[1]
        ratio=max(.01,min(100,(tx*vx+ty*vy)/max(.001,vx*vx+vy*vy)))
        center=(anchor[0]+(x-anchor[0])*ratio,anchor[1]+(y-anchor[1])*ratio)
        return replace(layer,center=center,size=(max(1,layer.size[0]*ratio),max(1,layer.size[1]*ratio)),
                       effective_scale=layer.effective_scale*ratio)

    def _update_drag(self, position, modifiers):
        d = self.drag
        layer = d['original']
        d['last_pos'], d['modifiers'] = QPointF(position), modifiers
        if d['handle'] == 'move':
            if not d['started'] and (position-self.to_widget(d['start'])).manhattanLength() < QApplication.startDragDistance():
                return
            d['started'] = True
            result, layers = self._move_preview(position, modifiers)
        else:
            preview = self._transform_layer(self.to_scene(position), modifiers)
            key = layer.item['id']
            result = deepcopy(self.panel.doc)
            item = next(i for i in result['overlays'] if i['id'] == key)
            item.update(preview.manual_item(self.scene.size))
            layers = [preview if v is layer else v for v in self.scene.layers]
            d['changed'] = preview != layer
        positioned = {v.item['id']: v for v in layers}
        flow.arrange(result, positioned, self.scene.size, rect=self.scene.layout_rect)
        if any(layer.pinyin_target for layer in layers):
            position_pinyin_layers(positioned)
        layers = list(positioned.values())
        d['document'], d['layers'] = result, layers
        d['preview'] = positioned[layer.item['id']]
        if d['snap']:
            ids = flow.members(d['base'], d['snap'].target)
            d['insertion_box'] = self.widget_rect(flow.bounds(positioned[k] for k in ids if k in positioned))
        elif self.guides:
            d['moving_box'] = self.widget_rect(flow.bounds(v for v in layers if v.item['id'] in d['members']))
            self.guides = [g for g in self.guides if g.matches(d['moving_box'])]
        self.draw_preview()

    def _move_preview(self, position, modifiers):
        d = self.drag
        doc, scene, original = self.panel.doc, self.scene, d['original']
        key = original.item['id']
        chain = flow.ancestors(doc, key)
        whole = bool(chain and (d['by_grip'] or modifiers & Qt.KeyboardModifier.ControlModifier))
        moving_id = chain[-1]['id'] if whole else key
        if d.get('moving_id') != moving_id:
            # 指向手柄时预览会重排，命中仍使用拖动前的目标，避免手柄跟着预览跳动。
            base = doc if whole else flow.detach(doc, key, scene)
            members = set(flow.members(base, moving_id))
            reference_layers = scene.layers
            if chain and not whole:
                # 拖出成员后，余下的行会先合拢；箭头应落在合拢后的可见元素上。
                remaining = {v.item['id']: v for v in scene.layers}
                flow.arrange(base, remaining, scene.size, rect=scene.layout_rect)
                if any(v.pinyin_target for v in scene.layers):
                    position_pinyin_layers(remaining)
                reference_layers = list(remaining.values())
            d.update(moving_id=moving_id, members=members, base=base, reference_layers=reference_layers,
                     bounds=flow.bounds(v for v in scene.layers if v.item['id'] in members),
                     targets=flow.layout_targets(base, reference_layers, moving_id), mapping=None, dock=None, snap=None,
                     locked=whole and any(i['locked'] for i in doc['overlays'] if i['id'] in members))
            self.guides = []
        if d['locked']:
            d['changed'] = False
            return doc, scene.layers
        delta = position - self.to_widget(d['start'])
        frame, viewport = self.target(), self.viewport()
        targets = d['targets']
        if d['mapping'] != (frame, viewport):
            boxes = {k: self.widget_rect(v.rect, frame) for k, v in targets.items()}
            d['boxes'] = {k: rect for k, rect in boxes.items() if rect.intersects(viewport)}
            d['visible_targets'] = {k: targets[k] for k in d['boxes']}
            d['mapping'] = frame, viewport
        boxes = d['boxes']
        moving_box = self.widget_rect(d['bounds'], frame).translated(delta)
        free = bool(modifiers & Qt.KeyboardModifier.AltModifier)
        if free:
            self.guides = []
        else:
            offset, self.guides = drag_ui.align_drag(moving_box, frame, targets, boxes, whole,
                                                    editor_options.OVERLAY_SNAP_DISTANCE, self.guides, viewport=viewport)
            delta += offset
        dx = delta.x()*scene.size[0]/max(1., frame.width())
        dy = delta.y()*scene.size[1]/max(1., frame.height())
        preview = replace(original, center=(original.center[0]+dx, original.center[1]+dy))
        if whole:
            # 沿一条原本就重合的线平移时，保留另一轴上手工指定的固定边。
            fixed = {g.axis: g.moving_anchor/2 for g in self.guides if abs((dx, dy)[g.axis]) > 1e-6}
            result = flow.move_group(doc, moving_id, scene, dx, dy, row_anchor=fixed.get(0),
                                     vertical_anchor=fixed.get(1))
            layers = [replace(v, center=(v.center[0]+dx, v.center[1]+dy)) if v.item['id'] in d['members'] else v
                      for v in scene.layers]
            l, t, r, b = d['bounds']
            moving = replace(preview, item=dict(preview.item, id=moving_id), center=((l+r)/2+dx, (t+b)/2+dy),
                             size=(r-l, b-t), rotation=0)
        else:
            result = deepcopy(d['base'])
            item = next(i for i in result['overlays'] if i['id'] == key)
            item.update(preview.manual_item(scene.size))
            layers = [preview if v.item['id'] == key else v for v in d['reference_layers']]
            moving = preview
        if not free and original.item['type'] != 'background' and viewport.contains(position):
            gap = editor_options.OVERLAY_LAYOUT_GAP_PCT/100
            dock, snap = self._dock_candidate(position, whole, moving, result, layers, gap)
            if snap:
                result = flow.join(result, moving_id, snap, Scene(scene.size, layers), gap)
                self.guides = []
        else:
            dock, snap = None, None
        d.update(snap=snap, dock=dock, changed=bool(dx or dy or snap))
        return result, layers

    def _dock_candidate(self, position, whole, moving, doc, layers, gap):
        d = self.drag
        frame, viewport = d['mapping']
        previous = d['snap']
        targets, boxes = d['visible_targets'], d['boxes']
        dock, side = drag_ui.nearby_handles(position, targets, boxes, viewport, whole_group=whole,
                                            previous=d['dock'], active_side=previous.side if previous else None)
        if side:
            return dock, targets[dock.key].snap_at(side, targets)
        if d['by_grip'] or (dock and dock.outline.contains(position)):
            return dock, None
        distance = editor_options.OVERLAY_LAYOUT_SNAP_DISTANCE
        width, height = self.scene.size
        threshold = distance*width/max(1., frame.width()), distance*height/max(1., frame.height())
        snap = flow.snap_candidate(doc, layers, moving, threshold, gap*min(width, height), targets=targets)
        if snap:
            dock = drag_ui.dock_handles(snap.target, boxes[snap.target], viewport)
        return dock, snap

    def draw_preview(self):
        if self.base is None or self.scene is None: return
        scene=self.scene
        if self.drag:
            scene=Scene(scene.size,self.drag.get('layers') or [self.drag['preview'] if v is self.drag['original'] else v for v in scene.layers])
        l,t,r,b=self.crop
        box=(round(l*self.base.width),round(t*self.base.height),round(r*self.base.width),round(b*self.base.height))
        region=self.base.crop(box)
        rendered=compose_scene(region,scene); region.close()
        result=self.base.copy(); result.paste(rendered,box[:2]); rendered.close()
        if self.postprocess:
            processed=self.postprocess(result)
            if processed is not result: result.close(); result=processed
        self._drawing=True
        try:
            self.canvas.set_source_pixmap(pil_to_qpixmap(result),preserve_view=True,preserve_scale=True,log_performance=False)
        finally:
            self._drawing=False; result.close()
        if self.drag:
            snap = self.drag['snap']
            self.canvas.setCursor(Qt.CursorShape.PointingHandCursor if snap and snap.from_handle else Qt.CursorShape.ClosedHandCursor)
        self.canvas.update()

    def release(self,event):
        if not self.drag or event.button()!=Qt.MouseButton.LeftButton: return False
        d=self.drag
        # 某些平台会合并最后一次 MouseMove。落点必须与松手时指向的箭头一致。
        if event.position() != d['last_pos'] or (event.modifiers() & Qt.KeyboardModifier.AltModifier and
                                                  not d['modifiers'] & Qt.KeyboardModifier.AltModifier):
            self._update_drag(event.position(), event.modifiers())
        self.drag=None; self.guides=[]; self._over_grip=False; self.canvas.unsetCursor()
        if d['changed']:
            self._original_pixmap = None
            self.panel.commit(d['document'])
            self.committed()
        else:
            self.cancel()
        self._original_pixmap=None; self.canvas.update(); event.accept(); return True

    def cancel(self):
        self.drag=None; self.guides=[]; self._over_grip=False; self.canvas.unsetCursor()
        if self._original_pixmap is not None:
            self._drawing=True
            try: self.canvas.set_source_pixmap(self._original_pixmap,preserve_view=True,preserve_scale=True,log_performance=False)
            finally: self._drawing=False
        self._original_pixmap=None; self.canvas.update()

    def paint(self,painter):
        if not self.active() or painter.device() is not self.canvas: return
        layer=self.selected_layer()
        if layer is None: return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        viewport = self.viewport()
        painter.setClipRect(viewport, Qt.ClipOperation.IntersectClip)
        pen=QPen(QColor('#2C91FF'),1.5); pen.setCosmetic(True); painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(QPolygonF([self.to_widget(p) for p in layer.corners()]))
        if not layer.item['locked'] and not (self.drag and self.drag['started']):
            handles=self.handles(layer)
            points=[self.to_widget(p) for p in layer.corners()]
            painter.drawLine((points[0]+points[1])/2,handles['rotate'])
            painter.setBrush(QColor('white'))
            for key,p in handles.items():
                if key=='rotate': painter.drawEllipse(p,5,5)
                else: painter.drawRect(QRectF(p.x()-4,p.y()-4,8,8))
        control = self.group_control(layer)
        if control:
            outline, grip, text = control
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor('#20CBA8'),1.5,Qt.PenStyle.DashLine))
            painter.drawRect(outline)
            drag_ui.paint_grip(painter, grip, text)
        if self.drag:
            if self.guides:
                drag_ui.paint_alignments(painter, self.guides, self.drag['moving_box'], viewport)
            dock, snap = self.drag['dock'], self.drag['snap']
            if dock:
                drag_ui.paint_dock(painter, dock, snap.side if snap else None,
                                   self.drag['insertion_box'] if snap else dock.outline, viewport)
        painter.restore()

    def eventFilter(self,watched,event):
        # Qt 销毁窗口时仍可能分发事件，此时 Python 循环引用已被清理。
        if not hasattr(self, 'canvas'):
            return False
        kind=event.type()
        if kind in (QEvent.Type.FocusOut,QEvent.Type.WindowDeactivate,QEvent.Type.Hide):
            if self.drag: self.cancel()
            self.space=False
        if self.canvas.edit_mode() != EDIT_MODE_OVERLAY:
            return False
        if self.scene is None and kind == QEvent.Type.KeyPress and not self.panel.isEnabled():
            return False
        if (self.drag and self.drag['started'] and kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
                and event.key() == Qt.Key.Key_Alt and not event.isAutoRepeat()):
            modifiers = self.drag['modifiers']
            alt = Qt.KeyboardModifier.AltModifier
            modifiers = modifiers | alt if kind == QEvent.Type.KeyPress else modifiers & ~alt
            self._update_drag(self.drag['last_pos'], modifiers)
            return True
        if kind==QEvent.Type.MouseButtonDblClick:
            self.cancel()
            if self._scene_for_edit() is None:
                return False
            point=self.to_scene(event.position())
            layer=next((v for v in reversed(self.scene.layers) if not v.item['locked'] and v.contains(point)),None)
            if layer:
                self.panel.select(layer.item['id']); self.panel.focus_content()
                return True
        if kind==QEvent.Type.KeyRelease and event.key()==Qt.Key.Key_Space:
            self.space=False; return True
        if kind!=QEvent.Type.KeyPress: return False
        key=event.key()
        if key==Qt.Key.Key_Space: self.space=True; return True
        if key==Qt.Key.Key_Escape:
            if self.drag: self.cancel()
            else:
                self.panel.select(''); self.canvas.set_edit_mode('none')
                self.canvas.overlay_exit_requested.emit()
            return True
        if event.matches(QKeySequence.StandardKey.Undo): self.panel.undo(); return True
        if event.matches(QKeySequence.StandardKey.Redo): self.panel.redo(); return True
        if key in (Qt.Key.Key_Delete,Qt.Key.Key_Backspace): self.panel.delete(); return True
        directions={Qt.Key.Key_Left:(-1,0),Qt.Key.Key_Right:(1,0),Qt.Key.Key_Up:(0,-1),Qt.Key.Key_Down:(0,1)}
        if key not in directions or self._scene_for_edit() is None:
            return False
        layer=self.selected_layer()
        if layer and not layer.item['locked']:
            dx,dy=directions[key]; step=10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            item=replace(layer,center=(layer.center[0]+dx*step,layer.center[1]+dy*step)).manual_item(self.scene.size)
            chain=flow.ancestors(self.panel.doc,layer.item['id'])
            if chain:
                ids=flow.members(self.panel.doc,chain[-1]['id'])
                if any(i['locked'] for i in self.panel.doc['overlays'] if i['id'] in ids): return True
                doc = flow.move_group(self.panel.doc, chain[-1]['id'], self.scene, dx*step, dy*step)
                self.panel.commit(doc)
            else:
                self.panel.replace_item(item)
            self.committed(); return True
        return False


class OverlayEditMode(EditMode):
    mode_id=EDIT_MODE_OVERLAY
    label='编辑叠加层'
    def deactivate(self,canvas):
        session=getattr(canvas,'overlay_session',None)
        if session: session.cancel(); session.space=False
    def on_mouse_press(self,canvas,event):
        return bool(getattr(canvas,'overlay_session',None) and canvas.overlay_session.press(event))
    def on_mouse_move(self,canvas,event):
        return bool(getattr(canvas,'overlay_session',None) and canvas.overlay_session.move(event))
    def on_mouse_release(self,canvas,event):
        return bool(getattr(canvas,'overlay_session',None) and canvas.overlay_session.release(event))
    def paint(self,canvas,painter,draw_rect,content_rect):
        session=getattr(canvas,'overlay_session',None)
        if session: session.paint(painter)
