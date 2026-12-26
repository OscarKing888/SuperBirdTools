"""本机外观配方、收藏和缓存设置。和内容寻址的个人 LUT 库同目录，不改照片侧车。"""
from __future__ import annotations

from contextlib import contextmanager, closing
import sqlite3
import unicodedata

from app_common.photo_edit.local_luts import library_path
from .sony_look_recipe import BUILTIN_RECIPES, LookRecipe


def clean_name(text):
    name = unicodedata.normalize("NFC", text.strip())
    if not name or not name.isprintable() or len(name) > 80:
        raise ValueError("名称须为 1 到 80 个可显示字符")
    return name


@contextmanager
def _library():
    path = library_path().with_name("looks.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=.25)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS preferences (kind TEXT NOT NULL, name TEXT NOT NULL, "
                   "value TEXT, PRIMARY KEY (kind, name))")
        yield db


def preferences():
    if not library_path().with_name("looks.sqlite3").exists():
        return {}, set(), 0
    recipes, favorites, size = {}, set(), 0
    with _library() as db:
        for kind, name, value in db.execute("SELECT kind,name,value FROM preferences ORDER BY rowid"):
            if kind == "recipe":
                try:
                    recipes[name] = LookRecipe.read(value)
                except ValueError:
                    continue
            elif kind == "favorite":
                favorites.add(name)
            elif kind == "settings" and name == "cache_gb" and value in ("0", "2", "5", "10", "20", "50", "100"):
                size = int(value)
    return recipes, favorites, size


def _store(kind, key, value):
    with _library() as db:
        if value is None:
            db.execute("DELETE FROM preferences WHERE kind=? AND name=?", (kind, key))
        else:
            db.execute("INSERT INTO preferences VALUES (?,?,?) ON CONFLICT(kind,name) DO UPDATE SET value=excluded.value",
                       (kind, key, value))


def save_recipe(name, recipe):
    name = clean_name(name)
    if name in BUILTIN_RECIPES or name == "自定义":
        raise ValueError("请使用与内置配方不同的名称")
    _store("recipe", name, recipe.to_json() if recipe is not None else None)
    return name


def set_favorite(key, enabled):
    _store("favorite", key, "1" if enabled else None)


def set_capacity(size):
    _store("settings", "cache_gb", str(size))


# 0 表示按视口自动排版。保存目标逻辑像素宽度，换屏幕、换栏宽后仍保留偏好。
GALLERY_WIDTHS = (0, *range(96, 385, 16))


def gallery_width():
    if not library_path().with_name("looks.sqlite3").exists():
        return 0
    with _library() as db:
        row = db.execute("SELECT value FROM preferences WHERE kind='settings' AND name='gallery_width'").fetchone()
    if row and row[0] in {str(width) for width in GALLERY_WIDTHS}:
        return int(row[0])
    return 0


def set_gallery_width(width):
    if width not in GALLERY_WIDTHS:
        raise ValueError("无效的风格缩略图大小")
    _store("settings", "gallery_width", str(width) if width else None)
