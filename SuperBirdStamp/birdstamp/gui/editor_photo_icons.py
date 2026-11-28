"""照片工具的单色轮廓图标，按 Qt 主题和缩放比例绘制。"""
from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QIcon, QIconEngine, QPainter, QPalette, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QApplication


# All tools use one 24 × 24 view box. Small badges distinguish import and removal.
_PATHS = {
    'add-photo': 'M12 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-6 '
                 'M3 16l5-5 4 4 3-3 6 6 M15 6h7 M18.5 2.5v7',
    'add-folder': 'M3 7V5a1 1 0 0 1 1-1h5l2 3h8a2 2 0 0 1 2 2v2 '
                  'M3 7v11a2 2 0 0 0 2 2h7 M15 17h7 M18.5 13.5v7',
    'remove': 'M12 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-6 '
              'M3 16l5-5 4 4 3-3 6 6 M15 6h7',
    'refresh': 'M20 9a8 8 0 0 0-14-3L3 9 M3 4v5h5 '
               'M4 15a8 8 0 0 0 14 3l3-3 M21 20v-5h-5',
    'clear': 'M3 5h16 M3 10h12 M3 15h5 M14 14l7 7 M21 14l-7 7',
    'thumbnails': 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
    'columns': 'M3 4h18v16H3z M3 9h18 M9 9v11 M15 9v11',
    'move-up': 'M4 16l8-8 8 8',
    'move-down': 'M4 8l8 8 8-8',
    'link-db': 'M9.5 14.5l5-5 M8.5 11l-3 3a3.9 3.9 0 0 0 5.5 5.5l3-3 '
               'M10 7.5l3-3A3.9 3.9 0 0 1 18.5 10l-3 3',
    'databases': 'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0z M4 6v12a8 3 0 0 0 16 0V6 '
                 'M4 12a8 3 0 0 0 16 0',
}


class PhotoToolIcon(QIconEngine):
    def __init__(self, name):
        super().__init__()
        self.name = name

    def clone(self):
        return PhotoToolIcon(self.name)

    def paint(self, painter, rect, mode, state):
        group = QPalette.ColorGroup.Disabled if mode == QIcon.Mode.Disabled else QPalette.ColorGroup.Active
        role = QPalette.ColorRole.ButtonText
        color = QApplication.palette().color(group, role).name()
        if state == QIcon.State.On:
            color = '#c0cbd6' if mode == QIcon.Mode.Disabled else '#ffffff'
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path d="{_PATHS[self.name]}" fill="none" stroke="{color}" stroke-width="1.8" '
               f'stroke-linecap="round" stroke-linejoin="round"/></svg>')
        QSvgRenderer(QByteArray(svg.encode('ascii'))).render(painter, QRectF(rect))

    def pixmap(self, size, mode, state):
        pixmap = QPixmap(size)
        if not pixmap.isNull():
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            self.paint(painter, pixmap.rect(), mode, state)
            painter.end()
        return pixmap
