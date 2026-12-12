"""分析中断后双图修复的完整流程，使用真实原图、跟踪器和 Qt 照片列表。"""
import threading

import numpy as np
from PIL import Image

from birdstamp.gui import dejitter_repair
from birdstamp.gui.edit_modes import EDIT_MODE_REFERENCE_REGION
from birdstamp.image_dejitter.region_recommendation import ordered_samples
from birdstamp.image_dejitter.relay_anchors import relay_record
from test_dejitter_relay import BASE, RELAY, _analyze, _select, wait_repair, write_frames
from test_editor_ab_preview import finish
from test_editor_dejitter import window
from test_reference_tracking import wait_until
from test_sequence_transport import populate


def setup_group(window, paths):
    populate(window, paths)
    window._preview_outer_pad = (0, 0, 0, 0)
    window.export_tabs.setCurrentWidget(window.dejitter_page)
    _select(window, paths[0])
    window._commit_source_reference_regions(paths[0], (BASE,))
    window._update_dejitter_controls()


def test_bridge_precedes_every_sample_including_singleton_and_reverse(tmp_path):
    paths = [tmp_path / f'{n}.jpg' for n in range(30)]
    for segment, bridge in ((paths[5:], paths[4]), (paths[20::-1], paths[21]), (paths[-1:], paths[-2])):
        samples = ordered_samples(segment, segment[0], bridge=bridge)
        assert samples[:2] == (segment[0], bridge)
        assert len(samples) == len(set(samples)) <= 7


def test_auto_repair_is_draft_until_one_click_resume(window, tmp_path):
    paths = write_frames(tmp_path / '连拍')
    setup_group(window, paths)
    window.resize(1130, 740)
    window.show()
    window.dejitter_selection_group.set_expanded(False)
    _analyze(window)
    wait_repair(window)
    ab = window.ab_preview
    finish(ab)
    wait_until(lambda: window._preview_decode_worker is None)
    repair = window.dejitter_repair
    assert ab.path == paths[2] and window.current_path == paths[3]
    assert repair.showing_pair() and repair.verified and repair.suggestions
    assert repair.matches.matched_count and ab.preview.canvas._reference_diagnostics
    assert window.preview_label.canvas._region_drafts
    assert not window._relay_settings_value() and window._dejitter_reference_regions == (BASE,)
    assert window.dejitter_selection_group.is_expanded() and not window.dejitter_hud.is_collapsed()
    assert window.dejitter_hud.height() < window.preview_label.canvas.height() / 3
    assert window.dejitter_preprocess_btn.text() == '继续分析剩余 3 张'
    assert not window.dejitter_export_btn.isEnabled()
    expected = repair.suggestions
    _analyze(window)
    assert not window._sequence_preview.partial and len(window._sequence_preview.jobs) == 6
    assert window._relay_anchor_for_path(paths[3]).regions == expected
    assert window.dejitter_export_btn.isEnabled() and not window.dejitter_hud.is_collapsed()


def test_failed_existing_bridge_retains_b_and_edits_in_place(window, tmp_path):
    paths = write_frames(tmp_path / '断点')
    setup_group(window, paths)
    window._restore_relay_anchors([relay_record(paths[3], (BASE,))])
    _analyze(window)
    wait_repair(window)
    ab = window.ab_preview
    assert ab.path == paths[2] and window.current_path == paths[3]
    assert not ab._can_edit() and window._current_edit_mode_id() == EDIT_MODE_REFERENCE_REGION
    assert '第 4/6 张图像' in window.dejitter_analysis_progress.format()
    assert '匹配 0 / 1' in window.dejitter_repair_status.text()
    assert not window.dejitter_preprocess_btn.isEnabled() and not window.dejitter_relay_action.isVisible()
    assert window._relay_anchor_for_path(paths[3]).regions == (BASE,)
    window._commit_source_reference_regions(paths[3], (RELAY,))
    wait_repair(window)
    assert window.dejitter_repair.verified and window.dejitter_preprocess_btn.isEnabled()
    assert ab.path == paths[2] and window.current_path == paths[3]
    assert len(window._relay_settings_value()) == 1
    _analyze(window)
    assert len(window._sequence_preview.jobs) == 6 and window.dejitter_export_btn.isEnabled()


def test_proactive_relay_uses_active_a_and_stale_check_cannot_win(window, tmp_path, monkeypatch):
    paths = write_frames(tmp_path / '手动')
    setup_group(window, paths)
    ab = window.ab_preview
    ab.enabled.setChecked(True)
    ab.select_a(paths[3])
    ab.activate('a')
    assert window.dejitter_relay_action.text() == '从 A 图接力追踪'
    window.dejitter_relay_action.trigger()
    assert ab.path == paths[2] and window.current_path == paths[3] and ab.active_side == 'b'
    assert not window.dejitter_preprocess_btn.isEnabled()
    entered, release = threading.Event(), threading.Event()
    check = dejitter_repair.check_relay_bridge

    def delayed(*args, **kwargs):
        result = check(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            release.wait(6)
        return result

    monkeypatch.setattr(dejitter_repair, 'check_relay_bridge', delayed)
    try:
        window._commit_relay_regions(paths[3], (RELAY,))
        wait_until(entered.is_set)
        window._commit_relay_regions(paths[3], (BASE,))
    finally:
        release.set()
    wait_repair(window)
    assert not window.dejitter_repair.verified and not window.dejitter_preprocess_btn.isEnabled()
    assert window._relay_anchor_for_path(paths[3]).regions == (BASE,)


def test_no_overlap_offers_padding_and_keeps_all_frames(window, tmp_path):
    pixels = np.random.default_rng(784).integers(0, 256, (384, 1312, 3), dtype=np.uint8)
    paths = [tmp_path / f'平移{i}.png' for i in range(6)]
    for i, path in enumerate(paths):
        Image.fromarray(pixels[:, 160*i:160*i+512]).save(path)
    setup_group(window, paths)
    window.dejitter_pad_to_union_check.setChecked(False)
    window.dejitter_export_intersection_check.setChecked(True)
    window._commit_source_reference_regions(paths[0], ((.72, .39, .95, .70),))
    window._restore_relay_anchors([relay_record(paths[i], ((.38, .3, .61, .6),)) for i in (1, 3, 5)])
    _analyze(window)
    assert window._sequence_preview.partial and window.dejitter_repair.anchor is None
    assert window.dejitter_preprocess_btn.text() == '补边并重试' and not window.dejitter_relay_action.isVisible()
    _analyze(window)
    assert window.dejitter_pad_to_union_check.isChecked() and not window.dejitter_export_intersection_check.isChecked()
    assert len(window._sequence_preview.jobs) == 6 and window.dejitter_export_btn.isEnabled()


def test_auto_on_empty_draft_can_return_from_result_and_resume(window, tmp_path):
    paths = write_frames(tmp_path / '补框')
    setup_group(window, paths)
    _analyze(window)
    wait_repair(window)
    window.dejitter_manual_relay.click()
    assert not window.dejitter_preprocess_btn.isEnabled()
    assert not window.ab_preview.a_panel.play.isEnabled()
    window.dejitter_auto_regions_btn.click()
    wait_repair(window)
    assert window.dejitter_repair.verified and window.dejitter_repair.suggestions
    assert not window._relay_settings_value()
    assert window.dejitter_preprocess_btn.isEnabled()
    window._set_dejitter_view('result')
    wait_until(lambda: window._sequence_worker is None)
    assert window.dejitter_preprocess_btn.text() == '返回修复照片'
    window.dejitter_preprocess_btn.click()
    assert window.current_path == paths[3] and window.dejitter_repair.showing_pair()
    window.dejitter_alignment_combo.setCurrentIndex(1-window.dejitter_alignment_combo.currentIndex())
    wait_repair(window)
    assert window.dejitter_repair.verified
    window.dejitter_pad_to_union_check.toggle()
    assert window.dejitter_repair.verified and window.dejitter_preprocess_btn.isEnabled()
    _analyze(window)
    assert len(window._sequence_preview.jobs) == 6 and window._relay_settings_value()


def test_single_frame_fix_reuses_original_regions(window, tmp_path):
    paths = write_frames(tmp_path / '仅一张', occluded=lambda i: i == 3)
    setup_group(window, paths)
    _analyze(window)
    window.dejitter_fix_one.click()
    wait_repair(window)
    assert not window._relay_settings_value() and window.ab_preview.path == paths[0]
    assert window.current_path == paths[3] and window._current_edit_mode_id() == EDIT_MODE_REFERENCE_REGION
    w, h = 512, 384
    box = tuple(v + d for v, d in zip(BASE, (15/w, 9/h, 15/w, 9/h)))
    window._commit_manual_region_match(paths[3], 0, box, original=True)
    _analyze(window)
    assert len(window._sequence_preview.jobs) == 6
    assert window._manual_record_for_path(paths[3]) and not window._relay_settings_value()


def test_dismiss_while_auto_search_running_keeps_partial_and_ignores_late_result(window, tmp_path, monkeypatch):
    paths = write_frames(tmp_path / '退出')
    setup_group(window, paths)
    entered, release = threading.Event(), threading.Event()

    def slow_search(*args, **kwargs):
        from birdstamp.image_dejitter.region_recommendation import Recommendation
        entered.set()
        release.wait(6)
        return Recommendation('ready', '', (RELAY,))

    monkeypatch.setattr(dejitter_repair, 'recommend_background', slow_search)
    try:
        _analyze(window)
        wait_until(entered.is_set)
        preview = window._sequence_preview
        assert window.dejitter_dismiss_action.isVisible()
        window.dejitter_dismiss_action.trigger()
        assert window.dejitter_recommendation.worker.isInterruptionRequested()
    finally:
        release.set()
    wait_repair(window)
    assert window._sequence_preview is preview and len(preview.jobs) == 3
    assert window.dejitter_repair.anchor is None and not window._dejitter_relay_anchors
    assert not window.preview_label.canvas._region_drafts and window.dejitter_relay_action.isVisible()
