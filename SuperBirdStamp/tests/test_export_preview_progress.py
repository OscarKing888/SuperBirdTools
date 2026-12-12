"""导出必须复用正确像素，不能重画已有成片或过早显示完成。"""
from dataclasses import replace
from pathlib import Path
import threading

from PIL import Image
from PyQt6.QtWidgets import QFileDialog, QMessageBox
import pytest

from birdstamp import export_snapshot, gif_export
from birdstamp.export_stage import core, render_video_frame
from birdstamp.export_stage.video_export_progress import VideoExportProgress
from birdstamp.gui import editor_template
from birdstamp.overlays.model import new_item
from test_overlay_editor import window
from test_reference_tracking import wait_until


def photo(tmp_path, name='白鹭.png'):
    path = tmp_path / name
    with Image.new('RGB', (401, 243), '#405060') as image:
        image.save(path)
    return path


def select_native(window, path):
    window._append_photo_path_to_list(path, existing_keys=set(), default_settings=window._build_current_render_settings())
    window.photo_list.setCurrentItem(window._find_photo_item_by_path(path))
    wait_until(lambda: window.current_path == path and window.current_source_image is not None
               and not window._preview_is_quick and window._preview_decode_worker is None)


def test_ordinary_preview_matches_fresh_render_and_rechecks_fields(window, tmp_path, monkeypatch):
    from birdstamp.export_preview import PREVIEW_SIGNATURE
    name = '列表编号'
    field = dict(new_item('text'), text_mode='metadata', text_source=dict(type='editor', key='row_number'))
    editor_template.save_template_payload(window.template_dir / f'{name}.json',
                                          dict(name=name, ratio='no_crop', overlays=[field]))
    window._reload_template_combo(preferred=name)
    window.reset_override_btn.click()
    path = photo(tmp_path)
    select_native(window, path)
    window.render_preview()
    assert PREVIEW_SIGNATURE in window.current_source_image.info
    monkeypatch.setattr(window, '_load_raw_metadata_batch', lambda *_: pytest.fail('GUI 不应预读完整元数据'))
    job, = window._build_export_render_jobs([path])
    assert job.source_image is not None and job.source_image is not window.current_source_image
    assert job.preview_overlay and job.preview_overlay.fields
    alias = tmp_path / '别名' / '..' / path.name
    (tmp_path / '别名').mkdir()
    pixels, preview = window._snapshot_export_preview(alias)
    assert preview is job.preview_overlay
    pixels.close()
    export_snapshot.prepare_export_jobs([job])
    with render_video_frame(replace(job, source_image=None, preview_overlay=None),
                            template_paths=window.template_paths) as expected:
        calls = []
        original = core._render_template_overlay

        def track(*args, **kwargs):
            calls.append('overlay')
            return original(*args, **kwargs)

        monkeypatch.setattr(core, '_render_template_overlay', track)
        monkeypatch.setattr(core, 'decode_image', lambda *a, **kw: pytest.fail('不应重复解码原图'))
        with render_video_frame(job, template_paths=window.template_paths) as result:
            assert result.tobytes() == expected.tobytes()
        assert not calls
        changed = replace(job, photo_info=replace(job.photo_info, editor_row_number=66, _snapshot_contexts={}))
        with render_video_frame(changed, template_paths=window.template_paths) as result:
            assert result.tobytes() != expected.tobytes()
        assert calls == ['overlay']
        with render_video_frame(replace(job, settings=dict(job.settings, max_long_edge=100)),
                                template_paths=window.template_paths) as result:
            assert max(result.size) == 100
        assert calls == ['overlay', 'overlay']
    job.source_image.close()
    assert window.current_source_image.getpixel((0, 0)) == (64, 80, 96)


def test_native_crop_cache_avoids_second_decode_and_rechecks_source(window, tmp_path):
    path = photo(tmp_path)
    with window._decode_image_for_path(path) as original:
        job, = window._build_export_render_jobs([path])
        assert job.source_image.tobytes() == original.tobytes()
        window._close_render_job_sources([job])
    with Image.new('RGB', (401, 243), 'blue') as replacement:
        replacement.save(path, compress_level=0)
    assert window._snapshot_export_preview(path) == (None, None)


def test_template_options_follow_user_safe_area_margins(monkeypatch):
    from birdstamp.export_preview import overlay_options

    margins = {'portrait': {'left': .1}}
    monkeypatch.setattr('birdstamp.overlays.safe_area_options.preset_for', lambda key: margins)
    settings = {'platform_safe_area': 'custom'}
    saved = overlay_options(settings)
    margins['portrait']['left'] = .3
    assert overlay_options(settings) != saved


def test_replaced_source_is_never_taken_from_preview(window, tmp_path):
    path = photo(tmp_path)
    select_native(window, path)
    job, = window._build_export_render_jobs([path])
    assert job.source_image is not None
    with Image.new('RGB', (401, 243), 'yellow') as updated:
        updated.save(path, compress_level=0)
    assert window._snapshot_export_preview(path) == (None, None)
    with render_video_frame(replace(job, settings=dict(ratio='no_crop', draw_banner=False, draw_text=False,
                                                        draw_images=False))) as result:
        assert result.getpixel((0, 0)) == (255, 255, 0)
    job.source_image.close()


@pytest.mark.parametrize('gif', [False, True])
def test_progress_never_resets_between_phases_or_finishes_before_files(window, tmp_path, monkeypatch, gif):
    paths = [photo(tmp_path, f'白鹭{index}.png') for index in range(2)]
    for path in paths:
        select_native(window, path)
    window._set_selected_export_stage_id('export_gif' if gif else 'export_png', save=False)
    output = tmp_path / '结果'
    output.mkdir()
    if gif:
        monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *_: (str(output / '成片.gif'), ''))
        monkeypatch.setattr(window.gif_export_panel, 'current_request',
                            lambda: type('Request', (), dict(fps=20, loop=0, scale_factors=[.5],
                                                             wechat_sticker=True, keep_frame_images=False))())
    else:
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *_: str(output))
    bar = window.image_export_progress
    observations = []

    def progress(value):
        count = len(list(output.glob('*.gif' if gif else '*.xmp')))
        observations.append((value, bar.maximum(), count, window._image_export_is_busy))

    bar.valueChanged.connect(progress)
    monkeypatch.setattr(window, '_show_error', lambda *args: pytest.fail(str(args)))
    window.export_all()
    values = [value / maximum for value, maximum, _, _ in observations]
    assert values == sorted(values) and len(values) >= 4 and values[-1] == 1
    assert values.count(1) == 1 and observations[-1][2] == (3 if gif else 2)
    assert all(busy for _, _, _, busy in observations[1:-1])
    assert not window._image_export_is_busy


def test_parallel_metadata_keeps_job_order_and_progress_owner(tmp_path, monkeypatch):
    jobs = [object(), object()]
    barrier = threading.Barrier(2)
    owner = threading.get_ident()
    counts = []
    threads = set()

    def prepare(job):
        threads.add(threading.get_ident())
        barrier.wait(5)

    monkeypatch.setattr(export_snapshot, 'prepare_export_job', prepare)
    monkeypatch.setattr('birdstamp.export_stage.sequence_export_workers.resolve_sequence_export_workers',
                        lambda *_args, **kwargs: 2)
    assert export_snapshot.prepare_export_jobs(
        jobs, progress_callback=lambda done, total: counts.append((threading.get_ident(), done, total))) is jobs
    assert len(threads) == 2 and owner not in threads
    assert counts == [(owner, 1, 2), (owner, 2, 2)]


def test_gif_variants_share_frame_decodes_and_encode_concurrently(tmp_path, monkeypatch):
    paths = [photo(tmp_path, f'白鹭{index}.png') for index in range(2)]
    monkeypatch.setattr(gif_export.os, 'process_cpu_count', lambda: 4, raising=False)
    monkeypatch.setattr(gif_export, '_gif_prepare_memory_budget', lambda: 512 * 1024 ** 2)
    real_open, real_write = Image.open, gif_export._write_palette_gif
    barrier = threading.Barrier(3)
    decoded = []
    threads = set()

    def track(path, *args, **kwargs):
        image = real_open(path, *args, **kwargs)
        load = image.load

        def tracked_load(*args, **kwargs):
            if image.tile:
                decoded.append(path)
            return load(*args, **kwargs)
        image.load = tracked_load
        return image

    def encode(*args):
        threads.add(threading.get_ident())
        barrier.wait(5)
        real_write(*args)

    monkeypatch.setattr(Image, 'open', track)
    monkeypatch.setattr(gif_export, '_write_palette_gif', encode)
    outputs = gif_export.export_gif(paths, gif_export.GifExportOptions(
        tmp_path / '导出.gif', scale_factors=(.5,), wechat_sticker=True, repeat_fps=(12,)))
    assert len(threads) == 3 and sorted(decoded) == sorted(paths)
    assert [p.name for p in outputs] == ['导出.gif', '导出__wechat.gif', '导出__1_2.gif']


def test_video_bar_counts_encoded_frames_and_waits_for_publication(window):
    window._set_selected_export_stage_id('export_video', save=False)
    window.show()
    panel = window.video_export_panel
    panel.set_busy(True)
    assert panel.progress.isVisible() and panel.cancel_button.isVisible()
    values = []
    for phase, current, total in [('metadata', 2, 2), ('source', 2, 2), ('render', 2, 2),
                                  ('encode', 0, 14), ('encode', 14, 14), ('done', 14, 14)]:
        panel.set_export_progress(VideoExportProgress(phase, current, total, '进度'))
        values.append(panel.progress.value())
    assert values == sorted(values) and values[-2] < values[-1] == panel.progress.maximum()
    panel.set_busy(False)
    assert panel.progress.isHidden()


def test_collage_reuses_native_canvas_but_not_after_replacing_photo(window, tmp_path, monkeypatch):
    from test_editor_collage import ready, wait_for
    from birdstamp import collage

    path = photo(tmp_path)
    editor = window.collage
    editor.add_paths([path])
    ready(editor)
    renders = []
    original = collage.render_collage

    def track(*args, **kwargs):
        renders.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(collage, 'render_collage', track)
    output = tmp_path / '拼图.png'
    editor.start_export(output)
    wait_for(lambda: editor.worker is None)
    assert output.is_file() and not renders
    with Image.open(output) as result:
        assert result.tobytes() == editor._export_preview.image.tobytes()
    with Image.new('RGB', (401, 243), 'yellow') as updated:
        updated.save(path, compress_level=0)
    editor.start_export(output)
    wait_for(lambda: editor.worker is None)
    assert renders == [1]
    with Image.open(output) as result:
        assert result.getpixel((540, 720)) == (255, 255, 0)


def test_split_reuses_exact_canvas_for_group_and_selected_slice(window, tmp_path, monkeypatch):
    from test_editor_seamless_split import ready, wait_for
    from test_seamless_split import stub_metadata
    from birdstamp import seamless_split

    stub_metadata(monkeypatch)
    source = photo(tmp_path)
    split = window.seamless_split
    monkeypatch.setattr(window, '_list_photo_paths', lambda: [source])
    split.set_source(source)
    split.width.setValue(128)
    ready(split)
    assert split.canvas_image.size == split.options().size
    calls = []
    original = seamless_split.render_canvas

    def track(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(seamless_split, 'render_canvas', track)
    for index in (None, 1):
        split.start_export(tmp_path / '切片', page_index=index)
        wait_for(lambda: split.worker is None)
    assert not calls
    assert len(list((tmp_path / '切片').rglob('*.png'))) == 4
    assert len(list((tmp_path / '切片').rglob('*.xmp'))) == 4


@pytest.mark.parametrize('mode', ['collage', 'split', 'split_batch'])
def test_independent_tiles_or_photos_run_in_parallel(tmp_path, monkeypatch, mode):
    from test_seamless_split import stub_metadata
    from birdstamp import collage, seamless_split
    from birdstamp.decoders import image_decoder

    paths = [photo(tmp_path, f'鸟{i}.png') for i in range(2)]
    metadata, save = stub_metadata(monkeypatch)
    barrier = threading.Barrier(2)
    threads = set()

    def together(func):
        def call(*args, **kwargs):
            threads.add(threading.get_ident())
            barrier.wait(5)
            return func(*args, **kwargs)
        return call

    def workers(*args, **kwargs):
        return 2

    if mode == 'collage':
        monkeypatch.setattr(collage, 'resolve_sequence_export_workers', workers)
        monkeypatch.setattr(image_decoder, 'decode_image', together(image_decoder.decode_image))
        output = tmp_path / '拼图.png'
        counts = []
        collage.export_collage(paths, collage.CollageOptions(width=240, height=320), output,
                               progress=lambda d, t: counts.append((d, t, output.exists())))
        assert counts[-1] == (4, 4, True)
        assert all(d < t and not saved for d, t, saved in counts[:-1])
    else:
        monkeypatch.setattr(seamless_split, 'resolve_sequence_export_workers', workers)
        monkeypatch.setattr(metadata, 'save_export_image', together(save))
        options = seamless_split.SplitOptions(2, 64, 64)
        if mode == 'split':
            seamless_split.export_split(paths[0], options, tmp_path)
        else:
            jobs = [seamless_split.SplitExportJob(path, tmp_path) for path in paths]
            published = []
            results = seamless_split.export_split_batch(jobs, options, published=published.append)
            assert list(results) == published == [tmp_path / f'{path.stem}_连屏' for path in paths]
    assert len(threads) == 2


def test_failed_image_batch_never_reports_full_progress(window, tmp_path, monkeypatch):
    paths = [photo(tmp_path, f'白鹭{index}.png') for index in range(2)]
    for path in paths:
        select_native(window, path)
    window._set_selected_export_stage_id('export_png', save=False)
    output = tmp_path / '结果'
    output.mkdir()
    original = window._save_image

    def fail_one(*args, **kwargs):
        if kwargs['source_path'] == paths[0]:
            raise OSError('磁盘空间不足')
        original(*args, **kwargs)

    errors, values = [], []
    monkeypatch.setattr(window, '_save_image', fail_one)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: errors.append(str(args)))
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *_: str(output))
    window.image_export_progress.valueChanged.connect(values.append)
    window.export_all()
    assert errors and '磁盘空间不足' in errors[0]
    assert max(values) < window.image_export_progress.maximum()
    assert not window._image_export_is_busy
    assert len(list(output.glob('*.xmp'))) == 1


def test_focus_drawing_does_not_modify_shared_native_pixels(window, tmp_path, monkeypatch):
    path = photo(tmp_path)
    select_native(window, path)
    job, = window._build_export_render_jobs([path])
    original = window.current_source_image.tobytes()
    monkeypatch.setattr(core, '_resolve_focus_box_after_processing', lambda *a, **kw: (.25, .25, .75, .75))
    settings = dict(ratio='no_crop', draw_text=False, draw_images=False, draw_banner=False)
    with render_video_frame(replace(job, settings=dict(settings, draw_focus=True))) as marked:
        assert marked.tobytes() != original
    with render_video_frame(replace(job, settings=dict(settings, draw_focus=False))) as plain:
        assert plain.tobytes() == original
    assert job.source_image.tobytes() == window.current_source_image.tobytes() == original
    job.source_image.close()


def test_native_source_accepts_resolved_alias_but_rejects_unrelated_path(window, tmp_path):
    # 预览 worker 会 resolve 路径，照片列表仍可保留经过上级目录的原始写法。
    folder = tmp_path / '目录'
    folder.mkdir()
    path = photo(tmp_path)
    alias = folder / '..' / path.name
    select_native(window, alias)
    job, = window._build_export_render_jobs([alias])
    assert job.source_image is not None
    window._close_render_job_sources([job])
    other = photo(tmp_path, '另一张.png')
    assert window._snapshot_export_preview(other) == (None, None)
    select_native(window, other)
    # 模拟尚未注册别名的工作区，LRU 的显示路径可能和作业里的规范路径不同。
    old_key = next(key for key in window._preview_image_cache if path.name in key)
    window._preview_image_cache['旧显示路径'] = window._preview_image_cache.pop(old_key)
    window._preview_source_size_cache['旧显示路径'] = window._preview_source_size_cache.pop(old_key)
    job, = window._build_export_render_jobs([alias])
    assert job.source_image is not None
    window._close_render_job_sources([job])


def test_verified_native_preview_detection_avoids_second_inference(window, tmp_path, monkeypatch):
    from birdstamp.export_preview import PREVIEW_BIRD_BOX
    from birdstamp.gui import bird_detect_worker

    path = photo(tmp_path)
    select_native(window, path)
    box = (.2, .25, .45, .65)
    monkeypatch.setattr(bird_detect_worker, 'detect_primary_bird_box', lambda _image: box)
    window._start_bird_detect_worker(window._source_signature(path), window.current_source_image.copy())
    wait_until(lambda: window._bird_detect_worker is None)
    job, = window._build_export_render_jobs([path])
    assert job.source_image.info[PREVIEW_BIRD_BOX] == box
    detections = []
    monkeypatch.setattr(core, '_detect_primary_bird_box_for_export', lambda _image: detections.append(1) or box)
    settings = dict(ratio=1., center_mode='bird', draw_banner=False, draw_text=False, draw_images=False)
    job = replace(job, settings=settings)
    with render_video_frame(job) as rendered:
        assert not detections
        with render_video_frame(replace(job, source_image=None)) as fresh:
            assert fresh.tobytes() == rendered.tobytes()
            assert detections == [1]
    window._close_render_job_sources([job])


def test_split_progress_counts_staged_pairs_while_first_photo_is_blocked(window, tmp_path, monkeypatch):
    from test_editor_seamless_split import ready, wait_for
    from test_seamless_split import stub_metadata
    from birdstamp import seamless_split

    metadata, save = stub_metadata(monkeypatch)
    paths = [photo(tmp_path, f'鸟{i}.png') for i in range(2)]
    split = window.seamless_split
    window.resize(1120, 720)
    window.setStyleSheet(window.styleSheet() + '\nQWidget { font-size: 21px; }')
    window.show()
    window.export_tabs.setCurrentWidget(split.page)
    monkeypatch.setattr(window, '_list_photo_paths', lambda: paths)
    split.set_source(paths[0])
    split.width.setValue(128)
    ready(split)
    release = threading.Event()
    destination = tmp_path / '连屏'

    def write(image, path, **kwargs):
        if kwargs['source_path'] == paths[0]:
            assert release.wait(10)
        save(image, path, **kwargs)

    monkeypatch.setattr(seamless_split, 'resolve_sequence_export_workers', lambda *a, **kw: 2)
    monkeypatch.setattr(metadata, 'save_export_image', write)
    observations = []
    split.progress.valueChanged.connect(lambda n: observations.append((n, len(list(destination.glob('*_连屏'))))))
    split.start_export(destination)
    try:
        wait_for(lambda: split.progress.value() == 3)
        assert observations[-1] == (3, 0)
        assert split.status.isHidden() and window.export_action_bar.scope.isHidden()
        assert split.progress.isVisible() and split.cancel_button.isVisible()
        assert split.progress.width() >= split.progress.fontMetrics().horizontalAdvance(split.progress.text())
    finally:
        release.set()
        wait_for(lambda: split.worker is None)
    assert split.status.isVisible() and window.export_action_bar.scope.isVisible()
    assert observations[-1] == (6, 2)
    assert [v for v, _ in observations] == sorted(v for v, _ in observations)
