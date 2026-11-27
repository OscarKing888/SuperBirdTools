"""发现 Pillow 可用于模板的本机字体。扫描和读取名称均无需 Qt。"""
from __future__ import annotations

import logging
import os
import struct
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import ImageFont

_LOG = logging.getLogger(__name__)
_FONT_SUFFIXES = {".ttf", ".otf", ".ttc", ".otc", ".dfont"}
_FACE_PREFIX = "font-face:"


def font_face_key(path: Path, index: int) -> str:
    # 第 0 个字面沿用原路径，老模板不需要迁移。前缀避开路径中的 #、冒号等字符。
    return f"{_FACE_PREFIX}{index}:{path}" if index else str(path)


def split_font_face(value: str | Path) -> tuple[Path, int]:
    text = str(value)
    if text.startswith(_FACE_PREFIX):
        number, sep, path = text[len(_FACE_PREFIX):].partition(":")
        if sep and number.isascii() and number.isdecimal() and len(number) <= 10 and path:
            return Path(path), int(number)
    return Path(text), 0


@lru_cache(maxsize=128)
def _bitmap_sizes(path: Path, index: int, modified_ns: int) -> tuple[int, ...]:
    """仅读 OpenType 位图字号目录，避免为查询字号解包整套 Emoji 图片。"""
    from fontTools.ttLib import TTFont

    try:
        with TTFont(path, fontNumber=index, lazy=True) as font:
            reader = font.reader
            for tag in ("sbix", "CBLC", "EBLC", "bloc"):
                entry = reader.tables.get(tag)
                if entry is None:
                    continue
                stream = reader.file
                stream.seek(entry.offset + 4)
                count, = struct.unpack(">I", stream.read(4))
                # sbix 的每个偏移指向以 uint16 ppem 开头的 strike；
                # CBLC/EBLC/旧版 bloc 的每条 48 字节 bitmapSizeTable 在字节 45 保存 ppemY。
                stride = 4 if tag == "sbix" else 48
                if count > (entry.length - 8) // stride:
                    continue
                if tag == "sbix":
                    offsets = struct.unpack(f">{count}I", stream.read(4 * count))
                    width = 2
                else:
                    offsets = range(8 + 45, 8 + count * stride, stride)
                    width = 1
                sizes = set()
                for offset in offsets:
                    if offset + width <= entry.length:
                        stream.seek(entry.offset + offset)
                        sizes.add(int.from_bytes(stream.read(width), "big"))
                return tuple(sorted(sizes - {0}))
    except Exception as exc:
        _LOG.debug("无法读取字体位图字号 %s：%s", path, exc)
    return ()


def _face_at_size(path: Path, size: int, index: int) -> ImageFont.FreeTypeFont:
    # FreeType 可成功打开只有 Microsoft Symbol 映射的字体，却将所有字符画成缺字方框。
    for encoding in ("unic", "symb"):
        try:
            return ImageFont.FreeTypeFont(str(path), size=size, index=index, encoding=encoding)
        except OSError:
            continue
    return ImageFont.FreeTypeFont(str(path), size=size, index=index)


@lru_cache(maxsize=4)
def _unhinted_face(path: Path, index: int, modified_ns: int) -> bytes:
    """保留原字面轮廓，在内存副本上移除 FreeType 无法执行的 TrueType 指令。"""
    from fontTools.ttLib import TTFont

    with TTFont(path, fontNumber=index, recalcBBoxes=False, recalcTimestamp=False) as face:
        face["glyf"].removeHinting()
        for tag in ("fpgm", "prep", "cvt "):
            if tag in face:
                del face[tag]
        stream = BytesIO()
        face.save(stream)
        return stream.getvalue()


def open_font_face(path: Path, size: int, index: int) -> ImageFont.FreeTypeFont:
    try:
        font = _face_at_size(path, size, index)
    except OSError:
        # 对非原生字号 FreeType 会报错。取最接近的原生字号以保留选定的位图字面。
        sizes = _bitmap_sizes(path, index, path.stat().st_mtime_ns)
        if not sizes:
            raise
        nearest = min(sizes, key=lambda px: abs(px - size))
        font = _face_at_size(path, nearest, index)
    try:
        # 某些旧字面的指令在第一次度量时才报错，例如系统 Courier Oblique。
        font.getbbox(" ")
    except OSError as error:
        try:
            data = _unhinted_face(path, index, path.stat().st_mtime_ns)
            font = ImageFont.FreeTypeFont(BytesIO(data), size=font.size, encoding=font.encoding)
            font.getbbox(" ")
        except Exception:
            raise error
    return font


def _macos_font_paths() -> Iterator[Path]:
    # 字体册激活的文件可以位于任意目录，包括系统下载的 MobileAsset 字体。
    import ctypes as ct
    from ctypes.util import find_library

    core_text = ct.CDLL(find_library("CoreText"))
    cf = ct.CDLL(find_library("CoreFoundation"))
    core_text.CTFontManagerCopyAvailableFontURLs.argtypes = []
    core_text.CTFontManagerCopyAvailableFontURLs.restype = ct.c_void_p
    cf.CFArrayGetCount.argtypes = [ct.c_void_p]
    cf.CFArrayGetCount.restype = ct.c_long
    cf.CFArrayGetValueAtIndex.argtypes = [ct.c_void_p, ct.c_long]
    cf.CFArrayGetValueAtIndex.restype = ct.c_void_p
    cf.CFURLGetFileSystemRepresentation.argtypes = [ct.c_void_p, ct.c_bool, ct.c_char_p, ct.c_long]
    cf.CFURLGetFileSystemRepresentation.restype = ct.c_bool
    cf.CFRelease.argtypes = [ct.c_void_p]
    cf.CFRelease.restype = None
    urls = core_text.CTFontManagerCopyAvailableFontURLs()
    if urls:
        try:
            buffer = ct.create_string_buffer(os.pathconf("/", "PC_PATH_MAX") + 1)
            for index in range(cf.CFArrayGetCount(urls)):
                url = cf.CFArrayGetValueAtIndex(urls, index)
                if cf.CFURLGetFileSystemRepresentation(url, True, buffer, len(buffer)):
                    yield Path(os.fsdecode(buffer.value))
        finally:
            cf.CFRelease(urls)


def _windows_font_paths(system_dir: Path, user_dir: Path) -> Iterator[Path]:
    import winreg

    key_name = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
    for hive, base in ((winreg.HKEY_LOCAL_MACHINE, system_dir), (winreg.HKEY_CURRENT_USER, user_dir)):
        try:
            with winreg.OpenKey(hive, key_name) as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    _, value, kind = winreg.EnumValue(key, i)
                    if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and value:
                        yield base / os.path.expandvars(value)
        except OSError:
            continue


def list_available_font_paths() -> list[Path]:
    paths: set[Path] = set()
    if sys.platform == "darwin":
        roots = [Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts"]
        try:
            paths.update(_macos_font_paths())
        except (AttributeError, OSError) as exc:
            _LOG.warning("CoreText 字体目录不可用，继续读取字体文件夹：%s", exc)
    elif sys.platform == "win32":
        system_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        user_dir = local_data / "Microsoft/Windows/Fonts"
        roots = [system_dir, user_dir]
        paths.update(_windows_font_paths(system_dir, user_dir))
    else:
        roots = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"),
                 Path.home() / ".fonts", Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "fonts"]
    for root in roots:
        for directory, _, files in os.walk(root):
            paths.update(Path(directory) / name for name in files if Path(name).suffix.lower() in _FONT_SUFFIXES)
    return sorted(paths, key=lambda p: (p.name.casefold(), str(p)))


def _localized_full_name(path: Path, index: int) -> str:
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.tables._n_a_m_e import table__n_a_m_e

    with TTFont(path, fontNumber=index, lazy=True) as font:
        names: table__n_a_m_e = font["name"]
        # OpenType 完整名称含字重。先简中，再繁中；较老的 Mac 字体只有 Macintosh 记录。
        for platform, language in ((3, 0x0804), (1, 33), (3, 0x0404), (3, 0x0C04), (1, 19)):
            for record in names.names:
                if (record.nameID, record.platformID, record.langID) == (4, platform, language):
                    name = record.toUnicode().strip()
                    if name:
                        return name
    return ""


def _file_choices(path: Path, cancelled: Callable[[], bool]) -> Iterator[tuple[str, str]]:
    from fontTools.ttLib.sfnt import readTTCHeader

    with path.open("rb") as stream:
        signature = stream.read(4)
        if signature == b"ttcf":
            count = readTTCHeader(stream).numFonts
        elif path.suffix.lower() == ".dfont":
            from fontTools.misc.macRes import ResourceReader

            stream.seek(0)
            count = ResourceReader(stream).countResources("sfnt")
        else:
            count = 1
    for index in range(count):
        if cancelled():
            return
        try:
            # 用实际导出所用的 FreeType 探测字面，包括没有汉字的字体。
            face = open_font_face(path, 31, index)
            family, style = face.getname()
        except (OSError, ValueError):
            continue
        label = family or path.stem
        if style and style.casefold() != "regular":
            label = f"{label} {style}"
        try:
            localized = _localized_full_name(path, index)
        except Exception:
            localized = ""  # 名称表缺失或损坏时，仍可选择 FreeType 能绘制的字面。
        if localized and localized != label:
            label = f"{localized} / {label}"
        if face.size != 31:
            label += "（固定字号）"
        yield label, font_face_key(path, index)


def installed_font_choices(cancelled: Callable[[], bool]) -> list[tuple[str, str]]:
    entries = []
    for path in list_available_font_paths():
        if cancelled():
            break
        try:
            entries.extend(_file_choices(path, cancelled))
        except ImportError:
            raise
        except Exception as exc:
            _LOG.debug("无法读取字体文件 %s：%s", path, exc)
    names = Counter(label for label, _ in entries)
    choices = [
        (f"{label} ({split_font_face(key)[0].name})" if names[label] > 1 else label, key)
        for label, key in entries
    ]
    # macOS 的私有界面字面也可搜索，正常浏览时先看到常用的公开字体。
    return sorted(choices, key=lambda item: (item[0].startswith("."), item[0].casefold(), item[1]))
