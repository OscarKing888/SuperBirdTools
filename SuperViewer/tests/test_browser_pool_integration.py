import threading
from pathlib import Path

from PIL import Image
import pytest

from app_common.file_browser import _panel as browser
from app_common.file_browser._workers import MetadataLoader
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until


def test_directory_metadata_reuses_pool_and_rejects_old_results(window, tmp_path, monkeypatch):
    panel = window._file_list
    monkeypatch.setattr(browser, '_metadata_loader_worker_count', lambda: 1)
    monkeypatch.setattr(browser, '_thumbnail_loader_worker_count', lambda: 3)
    monkeypatch.setattr(browser, '_persistent_thumb_cache_worker_count', lambda: 1)
    old = str(tmp_path / '旧目录.jpg')
    new = str(tmp_path / '新目录.jpg')
    entered = threading.Event()
    release = threading.Event()

    def read(loader, paths):
        if paths == [old]:
            entered.set()
            release.wait(3)
        return {path: {'comment': '中文备注'} for path in paths}, {}, len(paths)

    monkeypatch.setattr(MetadataLoader, '_read_parse_chunk', read)
    try:
        panel._start_metadata_loader([old])
        _wait_until(entered.is_set)
        pool = panel._browser_work_pool
        assert pool.metadata_workers == 2  # Even a stored setting of 1 is clamped.
        panel._start_metadata_loader([new])
        _wait_until(lambda: new in panel._meta_cache)
        assert panel._browser_work_pool is pool
        assert old not in panel._meta_cache
        release.set()
        _wait_until(lambda: not panel._live_pool_loaders)
        assert old not in panel._meta_cache
    finally:
        release.set()


def test_window_close_retains_running_pool_work(window):
    pool = window._file_list._get_browser_work_pool()
    entered = threading.Event()
    release = threading.Event()

    def slow_decode():
        entered.set()
        release.wait(3)

    try:
        future = pool.submit(slow_decode)
        _wait_until(entered.is_set)
        window.close()
        assert not window._shutdown_finalized
        assert window._file_list.has_pending_pool_work()
        release.set()
        _wait_until(lambda: window._shutdown_finalized)
        assert future.done() and pool.is_finished()
    finally:
        release.set()


def test_finished_thumbnail_work_lends_capacity_to_metadata(window):
    panel = window._file_list
    panel._view_mode = panel._MODE_THUMB
    pool = panel._get_browser_work_pool()
    panel._persistent_thumb_cache_done = 10
    panel._persistent_thumb_cache_total = 10
    panel._sync_shared_pool_budget()
    assert not pool._thumbnail_mode
    panel._persistent_thumb_cache_pending_paths = ['new.jpg']
    panel._sync_shared_pool_budget()
    assert pool._thumbnail_mode
    panel._persistent_thumb_cache_pending_paths = []


@pytest.mark.parametrize("create_scope", [False, True])
def test_automatic_thumbnail_plan_uses_browser_pool_and_prompts_on_gui(
        window, tmp_path, monkeypatch, create_scope):
    from app_common.file_browser import _thumbnail as thumbs

    panel = window._file_list
    panel._current_dir = str(tmp_path)
    panel._use_preview_cache = True
    gui_thread = threading.get_ident()
    pool = panel._get_browser_work_pool()
    sources = [tmp_path / name / "白鹭.jpg" for name in ("有缓存", "无缓存")]
    for source in sources:
        source.parent.mkdir()
        Image.new("RGB", (600, 400), "blue").save(source)
    (sources[0].parent / ".superpicky").mkdir()
    calls, prompts = [], []

    def scope(path, selected):
        calls.append((Path(path).parent, pool.is_worker_thread()))
        for directory in (Path(path).parent, tmp_path):
            if (directory / ".superpicky").is_dir():
                return str(directory / ".superpicky")
        return ""

    def prompt(count):
        prompts.append((count, threading.get_ident()))
        if create_scope:
            (tmp_path / ".superpicky").mkdir()
        return create_scope

    monkeypatch.setattr(thumbs, "_find_cache_superpicky_dir_for_file", scope)
    monkeypatch.setattr(panel, "_prompt_create_superpicky_cache_scope", prompt)
    monkeypatch.setattr(panel, "_file_writes_allowed", lambda *_: True)
    monkeypatch.setattr(browser, "_effective_persistent_thumb_cache_sizes", lambda size: (128, 256))
    panel._schedule_persistent_thumb_cache_build([str(p) for p in sources])
    _wait_until(lambda: panel._persistent_plan_request is None)
    assert prompts == [(1, gui_thread)]
    assert len(calls) == (4 if create_scope else 2) and all(pooled for _, pooled in calls)
    count = 2 if create_scope else 1
    assert panel._persistent_thumb_cache_pending_paths == [str(p) for p in sources[:count]]
    panel._persistent_thumb_cache_timer.stop()
    panel._start_persistent_thumb_cache_worker()
    _wait_until(lambda: panel._persistent_thumb_cache_done == count)
    assert panel._persistent_thumb_cache_generated == count
    assert len(list((sources[0].parent / ".superpicky").rglob("*.thumb.jpg"))) == 2
    assert len(list((tmp_path / ".superpicky").rglob("*.thumb.jpg"))) == (2 if create_scope else 0)
    assert not panel._persistent_thumb_cache_tasks
    assert panel._browser_work_pool is pool


def test_late_thumbnail_plan_cannot_prompt_or_restart_old_directory(window, tmp_path, monkeypatch):
    from app_common.file_browser import _thumbnail as thumbs

    panel = window._file_list
    panel._current_dir = str(tmp_path)
    panel._use_preview_cache = True
    started, release = threading.Event(), threading.Event()
    prompts, probes = [], []

    def slow_scope(path, selected):
        probes.append(path)
        started.set()
        release.wait(3)
        return ""

    monkeypatch.setattr(thumbs, "_find_cache_superpicky_dir_for_file", slow_scope)
    monkeypatch.setattr(panel, "_prompt_create_superpicky_cache_scope", prompts.append)
    monkeypatch.setattr(panel, "_file_writes_allowed", lambda *_: True)
    try:
        paths = [str(tmp_path / str(i) / "飞鸟.jpg") for i in range(100)]
        panel._schedule_persistent_thumb_cache_build(paths)
        _wait_until(started.is_set)
        request = panel._persistent_plan_request
        assert request and not request[1].done()
        panel._schedule_persistent_thumb_cache_build([])
        release.set()
        _wait_until(request[1].done)
        assert probes == paths[:1] and not prompts
        assert not panel._persistent_thumb_cache_pending_paths and panel._persistent_plan_request is None
    finally:
        release.set()
