# -*- mode: python ; coding: utf-8 -*-
# Windows onedir suite: both bootloaders use the same physical _internal.

from __future__ import annotations

import filecmp
import sys
import subprocess
from pathlib import Path

from PyInstaller.config import CONF
from PyInstaller.utils.hooks import collect_all, collect_submodules


REPO_ROOT = Path(SPECPATH).resolve()
SUPERVIEWER_ROOT = REPO_ROOT / "SuperViewer"
SUPERBIRDSTAMP_ROOT = REPO_ROOT / "SuperBirdStamp"
APP_COMMON_ROOT = REPO_ROOT / "app_common"
MERGED_WORKPATH = Path(CONF["workpath"]).resolve()

exiftool = APP_COMMON_ROOT / "exif_io" / "exiftools_win" / "exiftool.exe"
try:
    probe = subprocess.run([str(exiftool), "-ver"], capture_output=True, text=True, timeout=10)
except (OSError, subprocess.TimeoutExpired) as exc:
    raise RuntimeError(f"Bundled ExifTool cannot start: {exiftool}") from exc
if probe.returncode != 0 or not probe.stdout.strip():
    raise RuntimeError(f"Bundled ExifTool cannot start: {exiftool}\n{probe.stderr}")

for candidate in (REPO_ROOT, SUPERVIEWER_ROOT, SUPERBIRDSTAMP_ROOT):
    candidate_str = str(candidate)
    if candidate_str not in sys.path:
        sys.path.insert(0, candidate_str)


from build_tools.viewer_ffmpeg import collect_viewer_ffmpeg
from fuji_lut.bundled import collect_fuji_charts

video_datas, video_hiddenimports = collect_viewer_ffmpeg()

from build_tools.windows_version import version_resource
from build_tools.set_build_version import prepare_build_metadata
from build_tools.photo_edit_native import collect_photo_edit

edit_datas, edit_binaries, edit_imports = collect_photo_edit(REPO_ROOT)

BUILD_METADATA = prepare_build_metadata(REPO_ROOT)

from SuperBirdUpdater.common import WINDOWS_APP_DIR
from SuperBirdUpdater.manifest import excluded_path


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
        if excluded_path(child.as_posix()):
            continue
        relative_parent = child.parent.relative_to(source)
        target_dir = dest_root / relative_parent
        items.append((str(child), str(target_dir).replace("\\", "/")))
    return items


def use_app_workpath(app_name: str) -> None:
    """Keep each Analysis/PYZ cache from overwriting the other's base library."""
    app_workpath = MERGED_WORKPATH / app_name
    app_workpath.mkdir(parents=True, exist_ok=True)
    CONF["workpath"] = str(app_workpath)


# Collect Torch/Ultralytics before Qt analysis as a defense-in-depth ordering.
# The build-only sitecustomize bootstrap is what protects every PyInstaller
# isolated worker from loading Qt's older MSVC runtime before Torch.
ultralytics_datas, ultralytics_binaries, ultralytics_hiddenimports = collect_all("ultralytics")

from build_tools.viewer_denoise import collect_viewer_denoise

denoise_datas, denoise_binaries, denoise_hiddenimports = collect_viewer_denoise(REPO_ROOT)

from build_tools.viewer_bird_body import collect_viewer_bird_body

bird_datas, bird_binaries, bird_hiddenimports = collect_viewer_bird_body(
    REPO_ROOT,
    ultralytics_assets=(ultralytics_datas, ultralytics_binaries, ultralytics_hiddenimports),
)


# --------------------------------------------------------------------------- #
# SuperViewer
# --------------------------------------------------------------------------- #
use_app_workpath("superviewer")
superviewer_datas = [
    *collect_fuji_charts(REPO_ROOT),
    *edit_datas,
    *video_datas,
    *denoise_datas,
    *bird_datas,
    *collect_tree(BUILD_METADATA, "."),
    *collect_tree(SUPERVIEWER_ROOT / "about.cfg", "."),
    *collect_tree(SUPERVIEWER_ROOT / "super_viewer.cfg", "."),
    *collect_tree(SUPERVIEWER_ROOT / "tags.cfg", "."),
    *collect_tree(SUPERVIEWER_ROOT / "icons", "icons"),
    *collect_tree(SUPERVIEWER_ROOT / "images", "images"),
    *collect_tree(APP_COMMON_ROOT / "about_dialog" / "about.cfg", "app_common/about_dialog"),
    *collect_tree(APP_COMMON_ROOT / "about_dialog" / "images", "app_common/about_dialog/images"),
    *collect_tree(APP_COMMON_ROOT / "exif_io" / "exiftools_win", "app_common/exif_io/exiftools_win"),
]

superviewer_a = Analysis(
    [str(SUPERVIEWER_ROOT / "entry.py")],
    pathex=[str(SUPERVIEWER_ROOT), str(REPO_ROOT)],
    binaries=edit_binaries + denoise_binaries + bird_binaries,
    datas=superviewer_datas,
    hiddenimports=edit_imports + collect_submodules("app_common")
    + collect_submodules("superviewer") + video_hiddenimports + denoise_hiddenimports + bird_hiddenimports,
    hookspath=[str(REPO_ROOT / "build_tools" / "viewer_hooks")],
    hooksconfig={},
    runtime_hooks=[str(REPO_ROOT / "build_tools" / "pyinstaller_bootstrap" / "sitecustomize.py")],
    # platform falls back to local APIs when its optional WMI backend is absent.
    # Keep frozen startup/model imports independent of an unresponsive WMI service.
    excludes=["IPython", "notebook", "nbformat", "matplotlib", "tkinter", "__main__", "_wmi"],
    noarchive=False,
    optimize=0,
)
superviewer_pyz = PYZ(superviewer_a.pure)

# --------------------------------------------------------------------------- #
# SuperBirdStamp
# --------------------------------------------------------------------------- #
use_app_workpath("superbirdstamp")
# Keep BirdStamp's branding, templates and any custom tools or weights private.
# Stock weights and the FFmpeg installed by init_dev already ship with Viewer.
shared_files = {
    Path("models") / Path(src).name: [src] for src, dest in bird_datas if dest == "models"
}
shared_files[Path("tools/ffmpeg/windows/ffmpeg.exe")] = [src for src, _ in video_datas]


def stamp_assets(relative_path: str) -> list[tuple[str, str]]:
    """Store each BirdStamp asset privately unless the shared copy matches byte for byte."""
    source = SUPERBIRDSTAMP_ROOT / relative_path
    dest = Path("SuperBirdStamp") / relative_path
    entries = collect_tree(source, (dest.parent if source.is_file() else dest).as_posix())
    return [
        (src, folder) for src, folder in entries
        if not any(filecmp.cmp(src, other, shallow=False)
                   for other in shared_files.get(Path(src).relative_to(SUPERBIRDSTAMP_ROOT), ()))
    ]


superbirdstamp_datas = [
    *stamp_assets("about.cfg"),
    *stamp_assets("models"),
    *stamp_assets("icons"),
    *stamp_assets("images"),
    *stamp_assets("config"),
    *stamp_assets("tools/ffmpeg"),
    *stamp_assets("scripts_dev/install_ffmpeg_tool.py"),
]

superbirdstamp_a = Analysis(
    [str(SUPERBIRDSTAMP_ROOT / "entry.py")],
    pathex=[str(SUPERBIRDSTAMP_ROOT), str(REPO_ROOT)],
    binaries=edit_binaries + ultralytics_binaries,
    datas=superbirdstamp_datas + ultralytics_datas,
    hiddenimports=[
        "PyQt6.QtCore",
        "PyQt6.QtGui",
        "PyQt6.QtWidgets",
        "PyQt6.QtPrintSupport",
        "PyQt6.QtSvg",
        "PIL.ImageDraw",
        "PIL.ImageFont",
        "PIL.ImageFilter",
        "PIL.ExifTags",
        "PIL.TiffImagePlugin",
        "PIL.JpegImagePlugin",
        "PIL.PngImagePlugin",
        "PIL.WebPImagePlugin",
        "rawpy",
        "pillow_heif",
        "yaml",
        "typer",
        "click",
        "win32timezone",
    ]
    + collect_submodules("birdstamp")
    + collect_submodules("app_common")
    + ultralytics_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[
        str(REPO_ROOT / "build_tools" / "pyinstaller_bootstrap" / "sitecustomize.py"),
        str(SUPERBIRDSTAMP_ROOT / "scripts_dev" / "pyi_rthook_cwd.py"),
    ],
    excludes=[
        "_wmi",  # Use platform's local Windows fallback in the frozen app too.
        "IPython",
        "notebook",
        "nbformat",
        "matplotlib",
        "tkinter",
        # PyInstaller 6.19 appends this in-place to every non-empty excludes
        # list. Declare it up front so Analysis-01.toc remains stable and can
        # be reused by subsequent incremental builds.
        "__main__",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    noarchive=False,
)
superbirdstamp_pyz = PYZ(superbirdstamp_a.pure, superbirdstamp_a.zipped_data)

# EXE/PKG targets remain in the merged root; only the Analysis/PYZ caches need
# separate base_library.zip and localpycs paths.
CONF["workpath"] = str(MERGED_WORKPATH)

superviewer_exe = EXE(
    superviewer_pyz,
    superviewer_a.scripts,
    [],
    exclude_binaries=True,
    name="SuperViewer",
    version=version_resource("SuperViewer", BUILD_METADATA),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(SUPERVIEWER_ROOT / "icons" / "app_icon.ico"),
)

superbirdstamp_exe = EXE(
    superbirdstamp_pyz,
    superbirdstamp_a.scripts,
    [],
    exclude_binaries=True,
    name="SuperBirdStamp",
    version=version_resource("SuperBirdStamp", BUILD_METADATA),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(SUPERBIRDSTAMP_ROOT / "icons" / "app_icon.ico"),
)

suite = COLLECT(
    superviewer_exe,
    superbirdstamp_exe,
    superviewer_a.binaries,
    superviewer_a.zipfiles,
    superviewer_a.datas,
    superbirdstamp_a.binaries,
    superbirdstamp_a.zipfiles,
    superbirdstamp_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=WINDOWS_APP_DIR,
)
