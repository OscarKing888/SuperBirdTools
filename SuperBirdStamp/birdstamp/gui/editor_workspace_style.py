"""BirdStamp 工作区的深浅配色和横向导航外观。"""
from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFormLayout, QTabBar

from app_common.qt_theme import scheme_from_palette


@dataclass(frozen=True)
class WorkspaceColors:
    window: str
    surface: str
    field: str
    button: str
    edge: str
    hover: str
    text: str
    muted: str
    disabled: str
    accent: str
    selection: str
    primary: str
    on_primary: str


_DARK = WorkspaceColors(
    window='#151722', surface='#202230', field='#191c28', button='#2b3040',
    edge='#394051', hover='#30394a', text='#e8ecf5', muted='#b0b9cb',
    disabled='#8290a7', accent='#82c2ff', selection='#263d58',
    primary='#83bfff', on_primary='#112438',
)
_LIGHT = WorkspaceColors(
    window='#edf1f6', surface='#fafbfd', field='#ffffff', button='#eef2f7',
    edge='#c7d0dc', hover='#e3ebf6', text='#243248', muted='#526479',
    disabled='#6c798b', accent='#205fa0', selection='#dbeafe',
    primary='#2869ab', on_primary='#ffffff',
)


OPTION_LABEL_ALIGNMENT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def option_form(parent=None) -> QFormLayout:
    """让字段标题靠向输入列，各表单自行设置间距和换行。"""
    form = QFormLayout(parent)
    form.setLabelAlignment(OPTION_LABEL_ALIGNMENT)
    return form


def navigation_tabs(*, compact=False):
    bar = QTabBar()
    bar.setObjectName('BirdStampViewTabs' if compact else 'BirdStampModeTabs')
    bar.setProperty('birdstampNavigation', True)
    bar.setDrawBase(False)
    bar.setExpanding(False)
    return bar


def _stylesheet(c):
    return f"""
        QWidget {{ font-size: 13px; }}
        QWidget#BirdStampWorkspace, QWidget#BirdStampInspector, QScrollArea#EditorInspectorScroll {{
            background: {c.window};
        }}
        QFrame#CollapsibleSection {{
            background-color: {c.surface}; color: {c.text};
        }}
        QFrame#BirdStampExportSettingsPopup, QWidget#BirdStampExportSettingsForm {{
            background: {c.surface}; color: {c.text};
        }}
        QFrame#BirdStampExportSettingsPopup {{ border: 1px solid {c.edge}; border-radius: 6px; }}
        QFrame#BirdStampNavigation, QFrame#BirdStampExportActionBar {{
            background: {c.surface}; border: 0;
        }}
        QFrame#BirdStampNavigation {{ border-bottom: 1px solid {c.edge}; }}
        QFrame#BirdStampExportActionBar {{ border-top: 1px solid {c.edge}; }}
        QToolButton#BirdStampBrand {{
            background: transparent; color: {c.text}; font-weight: 600;
            border: 1px solid transparent; border-radius: 4px; padding: 3px 8px;
        }}
        QToolButton#BirdStampBrand:hover {{ background: {c.hover}; }}
        QToolButton#BirdStampBrand:focus {{ border-color: {c.accent}; }}
        QToolButton[photoOrderAction="true"] {{
            background: transparent; border: 1px solid transparent; border-radius: 4px; padding: 0;
        }}
        QToolButton[photoOrderAction="true"]:enabled:hover {{ background: {c.hover}; }}
        QToolButton[photoOrderAction="true"]:enabled:pressed {{ background: {c.selection}; }}
        QToolButton[photoOrderAction="true"]:focus {{ border-color: {c.accent}; }}
        QTabBar[birdstampNavigation="true"]::tab {{
            color: {c.muted}; background: transparent;
            border: 1px solid transparent; border-bottom-width: 2px;
            margin: 0; padding: 8px 16px 6px;
        }}
        QTabBar#BirdStampViewTabs::tab {{ padding: 4px 11px 3px; }}
        QTabBar[birdstampNavigation="true"]::tab:hover:!selected {{
            color: {c.text}; background: {c.hover};
        }}
        QTabBar[birdstampNavigation="true"]::tab:selected {{
            color: {c.accent}; font-weight: 600; border-bottom-color: {c.accent};
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                        stop:0 {c.surface}, stop:1 {c.selection});
        }}
        QTabBar[birdstampNavigation="true"]::tab:selected:focus {{
            border: 1px solid {c.accent}; border-bottom-width: 2px;
        }}
        QTabBar[birdstampNavigation="true"]::tab:disabled {{ color: {c.disabled}; }}
        QTabBar[birdstampNavigation="true"]::tab:selected:disabled {{ border-bottom-color: {c.disabled}; }}
        QTabWidget#BirdStampInspectorModes::pane {{ border: 0; }}
        QMenuBar, QStatusBar {{ background: {c.surface}; color: {c.muted}; }}
        QLabel#BirdStampTemplateApplyHint {{ color: {c.muted}; }}
        QMenuBar::item:selected {{ background: {c.hover}; color: {c.text}; }}
        QStatusBar::item {{ border: 0; }}
        QLineEdit {{
            background: {c.field}; color: {c.text}; border: 1px solid {c.edge};
            border-radius: 4px; min-height: 24px; padding: 4px 7px;
        }}
        QLineEdit:focus {{ border-color: {c.accent}; }}
        QComboBox {{
            background: {c.field}; color: {c.text}; border: 1px solid {c.edge};
            border-radius: 3px; padding: 2px 4px;
        }}
        QComboBox:focus {{ border-color: {c.accent}; }}
        QComboBox:disabled, QLineEdit:disabled {{ color: {c.disabled}; }}
        QComboBox QLineEdit, QAbstractSpinBox QLineEdit {{
            min-height: 0; background: transparent; border: 0; padding: 0;
        }}
        QComboBox QAbstractItemView {{
            background: {c.surface}; color: {c.text}; border: 1px solid {c.edge};
            selection-background-color: {c.selection}; selection-color: {c.text};
        }}
        QListWidget, QTreeWidget {{
            background: {c.field}; alternate-background-color: {c.surface}; color: {c.text};
            selection-background-color: {c.selection}; selection-color: {c.text};
            border: 1px solid {c.edge}; border-radius: 4px;
        }}
        QListWidget#BirdStampFilmstrip {{ show-decoration-selected: 1; }}
        QListWidget#BirdStampFilmstrip::item {{ border: 1px solid transparent; border-radius: 3px; }}
        QListWidget#BirdStampFilmstrip::item:hover:!selected {{ background: {c.hover}; }}
        QListWidget#BirdStampFilmstrip::item:selected {{
            background: {c.selection}; border-color: {c.accent}; color: {c.text};
        }}
        QHeaderView::section {{
            background: {c.surface}; color: {c.muted}; border: 0;
            border-bottom: 1px solid {c.edge}; padding: 3px 4px;
        }}
        QPushButton {{
            background: {c.button}; color: {c.text}; border: 1px solid {c.edge};
            border-radius: 4px; padding: 5px 10px;
        }}
        QPushButton:hover {{ background: {c.hover}; }}
        QPushButton:pressed {{ background: {c.selection}; }}
        QPushButton:focus {{ border-color: {c.accent}; }}
        QPushButton[primary="true"] {{
            background: {c.primary}; color: {c.on_primary}; border-color: {c.primary}; font-weight: 600;
        }}
        QPushButton[primary="true"]:hover {{ border-color: {c.on_primary}; }}
        QPushButton[primary="true"]:pressed {{ background: {c.selection}; color: {c.text}; }}
        QPushButton[primary="true"]:focus {{ border: 1px dashed {c.on_primary}; }}
        QPushButton:disabled, QPushButton[primary="true"]:disabled {{
            color: {c.disabled}; background: {c.surface}; border-color: {c.edge};
        }}
        QToolBar QToolButton:hover:!checked {{ background: {c.hover}; }}
        QLabel#BirdStampExportScope, QLabel#PreviewInfoLabel {{ color: {c.muted}; }}
        QLabel#PreviewInfoLabel {{ padding: 2px 4px; }}
    """


def apply_workspace_style(window):
    # Keep the native palette as the theme source; Qt re-polishes descendants on a scheme change.
    colors = _DARK if scheme_from_palette(window.palette()) == 'dark' else _LIGHT
    current = window.styleSheet()
    previous = getattr(window, '_workspace_stylesheet', '')
    stylesheet = _stylesheet(colors)
    if previous == stylesheet and current:
        return
    # Keep host overrides (for example, a larger font) when Qt delivers a palette change later.
    overrides = current[len(previous):] if current.startswith(previous) else ''
    window._workspace_stylesheet = stylesheet
    window.setStyleSheet(stylesheet + overrides)
