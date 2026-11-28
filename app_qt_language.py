"""SuperBirdTools 的 Qt 界面使用简体中文，日期和数字继续沿用用户区域设置。"""

import sys

try:
    from PyQt6.QtCore import QLibraryInfo, QLocale, Qt, QTranslator
except ImportError:  # SuperViewer 也支持 PyQt5。
    from PyQt5.QtCore import QLibraryInfo, QLocale, Qt, QTranslator


_BUTTON_CONTEXTS = {
    'QPlatformTheme', 'QCocoaTheme', 'QDialogButtonBox', 'QMessageBox',
    'QFileDialog', 'QInputDialog', 'QColorDialog', 'QFontDialog', 'QProgressDialog', 'QWizard',
}
_STANDARD_LABELS = {
    'OK': '确定', 'Yes': '是', 'Yes to All': '全是', 'No': '否', 'No to All': '全否',
    'Save': '保存', 'Save All': '全部保存', 'Discard': '不保存', "Don't Save": '不保存',
    'Cancel': '取消', 'Close': '关闭', 'Open': '打开', 'Choose': '选择', 'Apply': '应用', 'Reset': '重置',
    'Restore Defaults': '恢复默认值', 'Abort': '中止', 'Retry': '重试', 'Ignore': '忽略',
    'Help': '帮助', 'Show Details...': '显示详情…', 'Hide Details...': '隐藏详情…',
    'Pick Screen Color': '拾取屏幕颜色', 'Add to Custom Colors': '添加到自定义颜色',
}


class _StandardButtonTranslator(QTranslator):
    """统一各平台的放弃保存措辞，缺少 Qt 翻译文件时仍能翻译标准按钮。"""

    def isEmpty(self):
        return False

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        if context not in _BUTTON_CONTEXTS or not sourceText:
            return None
        key = sourceText.replace('&', '').replace('’', "'")
        label = _STANDARD_LABELS.get(key)
        if label and '&' in sourceText:
            mnemonic = sourceText.partition('&')[2][:1].upper()
            return f'{label}(&{mnemonic})'
        return label


def install_chinese_dialogs(app):
    """每个 GUI 进程安装一次，翻译器随 QApplication 存活。"""
    if hasattr(app, '_superbird_dialog_translators'):
        return
    system = QLocale.system()
    languages = system.uiLanguages()
    ui_locale = QLocale(languages[0]) if languages else system
    scripts = getattr(QLocale, 'Script', QLocale)
    # macOS 源码运行使用 Python 自身的包语言，只有套件的 .app 声明了简体中文。
    unbundled_mac = sys.platform == 'darwin' and not getattr(sys, 'frozen', False)
    if ui_locale.script() != scripts.SimplifiedHanScript or unbundled_mac:
        # 系统文件选择器不读取 Qt 翻译，语言不一致时改用 Qt 绘制。
        attributes = getattr(Qt, 'ApplicationAttribute', Qt)
        app.setAttribute(attributes.AA_DontUseNativeDialogs)

    catalog = QTranslator(app)
    if hasattr(QLibraryInfo, 'path'):
        directory = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    else:
        directory = QLibraryInfo.location(QLibraryInfo.TranslationsPath)
    if catalog.load('qtbase_zh_CN', directory):
        app.installTranslator(catalog)
    buttons = _StandardButtonTranslator(app)
    app.installTranslator(buttons)
    app._superbird_dialog_translators = (catalog, buttons)
