# -*- mode: python ; coding: utf-8 -*-
# macOS 打包用：SuperViewer 位于子模块目录，app_common 位于仓库根目录平级共享

from __future__ import annotations

import sys
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules


APP_ROOT = Path(SPECPATH).resolve()
REPO_ROOT = APP_ROOT.parent
ENTRY_SCRIPT = APP_ROOT / "entry.py"
ICON_PATH = APP_ROOT / "icons" / "app_icon.icns"
APP_COMMON_ROOT = REPO_ROOT / "app_common"

for candidate in (REPO_ROOT, APP_ROOT):
    candidate_str = str(candidate)
    if candidate_str not in sys.path:
        sys.path.insert(0, candidate_str)


from build_tools.viewer_ffmpeg import collect_viewer_ffmpeg
from fuji_lut.bundled import collect_fuji_charts

video_datas, video_hiddenimports = collect_viewer_ffmpeg()

from build_tools.viewer_denoise import collect_viewer_denoise

denoise_datas, denoise_binaries, denoise_hiddenimports = collect_viewer_denoise(REPO_ROOT)

from build_tools.viewer_bird_body import collect_viewer_bird_body

bird_datas, bird_binaries, bird_hiddenimports = collect_viewer_bird_body(REPO_ROOT)

from app_identity import load_app_identity
from build_tools.set_build_version import prepare_build_metadata
from build_tools.macos_exiftool import collect_macos_exiftool
from build_tools.photo_edit_native import collect_photo_edit

edit_datas, edit_binaries, edit_imports = collect_photo_edit(REPO_ROOT)

BUILD_METADATA = prepare_build_metadata(REPO_ROOT)

APP_INFO = load_app_identity("SuperViewer", BUILD_METADATA)


def collect_tree(source: Path, dest: str) -> list[tuple[str, str]]:
    if not source.exists():
        return []
    if source.is_file():
        return [(str(source), dest)]

    items: list[tuple[str, str]] = []
    dest_root = Path(dest)
    for child in source.rglob("*"):
        if not child.is_file():
            continue
        relative_parent = child.parent.relative_to(source)
        target_dir = dest_root / relative_parent
        items.append((str(child), str(target_dir).replace("\\", "/")))
    return items


datas: list[tuple[str, str]] = list(video_datas) + denoise_datas + bird_datas
datas.extend(collect_fuji_charts(REPO_ROOT))
datas.extend(collect_tree(BUILD_METADATA, "."))
datas.extend(collect_tree(APP_ROOT / "about.cfg", "."))
datas.extend(collect_tree(APP_ROOT / "super_viewer.cfg", "."))
datas.extend(collect_tree(APP_ROOT / "tags.cfg", "."))
datas.extend(collect_tree(APP_ROOT / "icons", "icons"))
datas.extend(collect_tree(APP_ROOT / "images", "images"))
datas.extend(collect_tree(APP_COMMON_ROOT / "about_dialog" / "about.cfg", "app_common/about_dialog"))
datas.extend(collect_tree(APP_COMMON_ROOT / "about_dialog" / "images", "app_common/about_dialog/images"))
datas.extend(collect_macos_exiftool(REPO_ROOT))


datas.extend(edit_datas)

a = Analysis(
    [str(ENTRY_SCRIPT)],
    pathex=[str(APP_ROOT), str(REPO_ROOT)],
    binaries=edit_binaries + denoise_binaries + bird_binaries,
    datas=datas,
    hiddenimports=edit_imports + collect_submodules("app_common")
    + collect_submodules("superviewer") + video_hiddenimports + denoise_hiddenimports + bird_hiddenimports,
    hookspath=[str(REPO_ROOT / "build_tools" / "viewer_hooks")],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["IPython", "notebook", "nbformat", "matplotlib", "tkinter", "__main__"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SuperViewer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=os.environ.get("SUPERBIRDTOOLS_TARGET_ARCH") or None,
    codesign_identity=None,
    entitlements_file=str(APP_ROOT / "macos_entitlements.plist"),
    icon=[str(ICON_PATH)] if ICON_PATH.exists() else None,
)
# 直接生成 .app，避免先收集完整 onedir 再重复拷贝进 BUNDLE。
app = BUNDLE(
    exe,
    a.binaries,
    a.datas,
    name="SuperViewer.app",
    icon=str(ICON_PATH) if ICON_PATH.exists() else None,
    bundle_identifier=None,
    info_plist={
        "CFBundleDevelopmentRegion": "zh-Hans",
        "CFBundleLocalizations": ["zh-Hans"],
        "CFBundleShortVersionString": APP_INFO.bundle_version,
        "CFBundleVersion": APP_INFO.build_number,
        "CFBundleDisplayName": APP_INFO.product_name,
        "NSAppleEventsUsageDescription": "将拖放的照片及 XMP 交给 Finder 移动或复制，并由系统处理文件冲突。",
    },
)
