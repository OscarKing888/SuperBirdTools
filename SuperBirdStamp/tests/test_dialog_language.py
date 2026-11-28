"""在真实 Qt 对话框中验证中文按钮、快捷键和未保存工作区的三个选择。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QCoreApplication, QLibraryInfo, QLocale, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QColorDialog, QDialogButtonBox, QFileDialog, QInputDialog, QMessageBox, QPushButton,
)

import app_qt_language
from test_overlay_editor import window


_APP = QApplication.instance() or QApplication([])
_NATIVE_FLAG = Qt.ApplicationAttribute.AA_DontUseNativeDialogs


@pytest.fixture
def install_language(monkeypatch):
    old_flag = _APP.testAttribute(_NATIVE_FLAG)
    previous = getattr(_APP, '_superbird_dialog_translators', ())
    for translator in reversed(previous):
        _APP.removeTranslator(translator)
    monkeypatch.delattr(_APP, '_superbird_dialog_translators', raising=False)
    _APP.setAttribute(_NATIVE_FLAG, False)

    def install(system_language):
        class SystemLocale(QLocale):
            @staticmethod
            def system():
                return QLocale(system_language)

        monkeypatch.setattr(app_qt_language, 'QLocale', SystemLocale)
        app_qt_language.install_chinese_dialogs(_APP)

    yield install
    for translator in reversed(getattr(_APP, '_superbird_dialog_translators', ())):
        _APP.removeTranslator(translator)
    if hasattr(_APP, '_superbird_dialog_translators'):
        del _APP._superbird_dialog_translators
    for translator in previous:
        _APP.installTranslator(translator)
    _APP.setAttribute(_NATIVE_FLAG, old_flag)


@pytest.mark.parametrize('has_catalog', [True, False])
def test_standard_buttons_in_english_system(install_language, has_catalog, tmp_path, monkeypatch):
    if not has_catalog:
        monkeypatch.setattr(QLibraryInfo, 'path', lambda _: str(tmp_path))
    numeric_locale = QLocale().name()
    install_language('en_US')
    translators = _APP._superbird_dialog_translators
    app_qt_language.install_chinese_dialogs(_APP)
    assert _APP._superbird_dialog_translators is translators
    assert _APP.testAttribute(_NATIVE_FLAG)
    assert QLocale().name() == numeric_locale

    expected = {
        'Ok': '确定', 'Yes': '是', 'YesToAll': '全是', 'No': '否', 'NoToAll': '全否',
        'Save': '保存', 'SaveAll': '全部保存', 'Discard': '不保存', 'Cancel': '取消',
        'Close': '关闭', 'Open': '打开', 'Apply': '应用', 'Reset': '重置',
        'RestoreDefaults': '恢复默认值', 'Abort': '中止', 'Retry': '重试', 'Ignore': '忽略', 'Help': '帮助',
    }
    box = QDialogButtonBox()
    for role, label in expected.items():
        button = box.addButton(getattr(QDialogButtonBox.StandardButton, role))
        assert button.text().partition('(&')[0] == label
    custom = box.addButton('仅导出当前照片', QDialogButtonBox.ButtonRole.ActionRole)
    assert custom.text() == '仅导出当前照片'
    tr = QCoreApplication.translate
    assert tr('QPlatformTheme', '&Yes') == '是(&Y)'
    for source in ("Don't Save", 'Don’t Save'.encode('utf-8')):
        assert tr('QCocoaTheme', source) == '不保存'
    assert tr('PhotoTitle', 'Save') == 'Save'
    if has_catalog:
        assert '文件' in tr('QFileDialog', 'File &name:')

    files = QFileDialog(None, '选择照片', str(tmp_path))
    buttons = files.findChild(QDialogButtonBox)
    for mode, file_mode, label in [
        (QFileDialog.AcceptMode.AcceptOpen, QFileDialog.FileMode.ExistingFile, '打开'),
        (QFileDialog.AcceptMode.AcceptSave, QFileDialog.FileMode.AnyFile, '保存'),
        (QFileDialog.AcceptMode.AcceptOpen, QFileDialog.FileMode.Directory, '选择'),
    ]:
        files.setAcceptMode(mode)
        files.setFileMode(file_mode)
        assert {b.text().partition('(&')[0] for b in buttons.buttons()} == {label, '取消'}
    colors = QColorDialog()
    assert all(b.text().partition('(&')[0] in {'确定', '取消', '拾取屏幕颜色', '添加到自定义颜色'}
               for b in colors.findChildren(QPushButton))
    dialog = QInputDialog()
    dialog.setInputMode(QInputDialog.InputMode.TextInput)
    dialog.show()
    assert {b.text() for b in dialog.findChild(QDialogButtonBox).buttons()} == {'确定', '取消'}
    dialog.close()


@pytest.mark.parametrize(('platform', 'bundled', 'qt_dialogs'), [
    ('darwin', True, False), ('darwin', False, True), ('win32', True, False),
])
def test_chinese_system_dialogs(install_language, monkeypatch, platform, bundled, qt_dialogs):
    monkeypatch.setattr(app_qt_language, 'sys', SimpleNamespace(platform=platform, frozen=bundled))
    install_language('zh_CN')
    assert _APP.testAttribute(_NATIVE_FLAG) == qt_dialogs
    assert QCoreApplication.translate('QPlatformTheme', 'Discard') == '不保存'


def test_workspace_dialog_buttons_and_keyboard(install_language, window, tmp_path, monkeypatch):
    install_language('en_US')
    role = QMessageBox.StandardButton
    observed = []

    def respond(key_or_button):
        def press():
            dialog = _APP.activeModalWidget()
            observed.append((
                {dialog.standardButton(b): b.text().partition('(&')[0] for b in dialog.buttons()},
                dialog.standardButton(dialog.defaultButton()),
            ))
            if isinstance(key_or_button, Qt.Key):
                QTest.keyClick(dialog, key_or_button)
            else:
                dialog.button(key_or_button).click()
        QTimer.singleShot(0, press)

    monkeypatch.setattr(window, '_has_workspace_session_content', lambda: True)
    for key, result in [(Qt.Key.Key_Return, False), (role.Yes, True)]:
        respond(key)
        assert window._confirm_replace_workspace_session() is result
        assert observed.pop() == ({role.Yes: '是', role.No: '否'}, role.No)

    with monkeypatch.context() as changes:
        changes.setattr(window, '_workspace_path', tmp_path / '测试工作区.json')
        changes.setattr(window, '_workspace_dirty', True)
        save = Mock(return_value=True)
        changes.setattr(window, 'save_workspace', save)
        for key, result, save_count in [
            (Qt.Key.Key_Escape, False, 0), (role.Discard, True, 0), (Qt.Key.Key_Return, True, 1),
        ]:
            respond(key)
            assert window._confirm_save_workspace_changes('切换工作区') is result
            assert observed.pop() == ({role.Save: '保存', role.Discard: '不保存', role.Cancel: '取消'}, role.Save)
            assert save.call_count == save_count
