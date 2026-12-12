"""只用合成像素和本地假模型。验证分割回退、逐通道强度和分块重排。"""
from types import SimpleNamespace

import numpy as np
import pytest

from image_denoise import adaptive_detail as detail, subject
from image_denoise.engine import DenoiseEngine
from image_denoise.priority import PriorityRegion
from image_denoise.recommendation import recommend
from image_denoise.types import DenoiseCancelled


def test_strengths_are_independent_and_source_is_read_only():
    rng = np.random.default_rng(88)
    source = rng.uniform(.15, .7, (100, 79, 3)).astype("f")
    full = np.clip(source + np.array([.01, -.01, .03], "f"), 0, 1)
    source.flags.writeable = full.flags.writeable = False
    for weights in ((0, 0), (0, 92), (30, 0), (60, 98), (100, 100)):
        actual = detail.adaptive_pixels(source, full, 0, strengths=weights)
        pure = detail.blend_prediction(source, full.copy(), *weights)
        np.testing.assert_allclose(actual, np.rint(pure * 65535), atol=1)
        assert not source.flags.writeable
    assert not np.array_equal(detail.adaptive_pixels(source, full, 40, strengths=(38, 83)), actual)


def test_bird_weights_use_soft_mask_and_leave_texture_independent_of_background(monkeypatch):
    h, w = 277, 196
    mask = np.broadcast_to(np.clip((np.arange(w) - 80) * 5, 0, 255).astype(np.uint8), (h, w))
    rng = np.random.default_rng(123)
    source = rng.normal(.34, .015, (h, w, 3)).astype("f")
    guide = np.full_like(source, .34)
    guide[:, 105:] += (.015 * np.sin(np.arange(w - 105) * .2))[None, :, None]
    weak, strong = (detail.adaptive_pixels(source, guide, 40, subject=mask, background=b) for b in (45, 95))
    np.testing.assert_array_equal(weak[:, -30:], strong[:, -30:])
    assert strong[:, :40].std() < weak[:, :40].std() / 4
    monkeypatch.setattr(detail, "_BAND_PIXELS", w * 64)
    np.testing.assert_array_equal(strong, detail.adaptive_pixels(source, guide, 40, subject=mask, background=95))
    with pytest.raises(ValueError, match="蒙版"):
        detail.adaptive_pixels(source, guide, 0, subject=mask[1:])


def test_mask_fallback_without_model_or_bird_and_no_network(monkeypatch):
    frame = np.zeros((64, 96, 3), dtype=np.uint16)
    missing = subject.detect_subject(frame, (None, None))
    assert missing.alpha is None and "缺少" in missing.note
    monkeypatch.setattr(subject, "_detections", lambda *args: ([], []))
    absent = subject.detect_subject(frame, ("fake", None))
    assert absent.count == 0 and absent.alpha is None
    a = np.zeros(frame.shape[:2], np.uint8)
    a[10:30, 6:31] = 1
    birds = [SimpleNamespace(box=(6, 10, 31, 30), mask=a),
             SimpleNamespace(box=(56, 10, 81, 30), mask=np.roll(a, 50, axis=1))]
    monkeypatch.setattr(subject, "_detections", lambda *args: (birds, [(10, 18, 4), (4, 53, 4)]))
    found = subject.detect_subject(frame, ("fake", None), refine=True)
    assert found.count == 2 and "YOLO" in found.note
    assert found.features == ((10, 18, 4),)
    assert 0 < found.alpha[10, 6] < 255
    assert found.alpha[20, 10] == found.alpha[20, 60] == 255
    assert found.alpha[50, 66] == 0
    with pytest.raises(DenoiseCancelled):
        subject.detect_subject(frame, ("fake", None), cancelled=lambda: True)


def test_confirmed_eye_keeps_more_luma_detail_but_not_color_noise(monkeypatch):
    from bird_sharpness import analyzer

    frame = np.zeros((256, 256, 3), np.uint16)
    bird = SimpleNamespace(box=(28, 28, 228, 228))
    head = SimpleNamespace(eye_visibility=.97, eye_gap=.016, eye=np.array([116, 116]),
                           beak_usable=False)
    monkeypatch.setattr(analyzer, "locate_head", lambda *args: head)
    points = subject._head_regions(None, frame, [bird], frame.shape, None)
    assert points == [(128, 128, 16)]
    head.eye_gap = .3
    assert not subject._head_regions(None, frame, [bird], frame.shape, None)
    structure = np.full((256, 256), 1.7, "f")
    alpha = np.full((256, 256), 255, "u1")
    alpha[:, :126] = 0
    a, b = [detail._bird_weights(structure, alpha, (60, 98), 90, loc) for loc in ((), points)]
    assert b[2][128, 128] > a[2][128, 128] and b[0][128, 128] < a[0][128, 128]
    np.testing.assert_array_equal(a[1], b[1])
    for x, y in zip(a, b):
        np.testing.assert_array_equal(x[:, :126], y[:, :126])
        np.testing.assert_array_equal(x[:100], y[:100])
    rgb = np.random.default_rng(33).uniform(.25, .31, (256, 256, 3)).astype("f")
    expected = detail.adaptive_pixels(rgb, rgb, 35, subject=alpha, features=points)
    monkeypatch.setattr(detail, "_BAND_PIXELS", 256 * 64)
    actual = detail.adaptive_pixels(rgb, rgb, 35, subject=alpha, features=points)
    np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("batch", [1, 2, 4])
def test_priority_preserves_every_overlap_bit_and_batch_membership(monkeypatch, batch):
    src = np.random.default_rng(73).random((441, 559, 3), dtype=np.float32)
    calls = []

    def calculate(tile):
        # 每块都有不同偏差，同一像素在重叠的不同块上取值不同。
        return tile * .8 + tile[0, 0] * .2

    def one(_m, tile, *args):
        calls.append((float(tile[0, 0, 0]),))
        return calculate(tile)

    def many(_m, tiles, *args):
        calls.append(tuple(float(tile[0, 0, 0]) for tile in tiles))
        return [calculate(tile) for tile in tiles]

    with DenoiseEngine() as engine:
        monkeypatch.setattr(engine, "_infer_tile", one)
        monkeypatch.setattr(engine, "_infer_batch", many)
        expected = engine._run_tiled(src, None, "cpu", 96, None, None, batch_size=batch)
        normal = calls.copy()
        calls.clear()
        progress, early = [], []
        roi = PriorityRegion((210, 211, 345, 331), lambda data: early.append((len(calls), data)),
                             lambda done, total: progress.append(done))
        result = engine._run_tiled(src, None, "cpu", 96, None, roi, batch_size=batch)
        assert len(early) == 1 and early[0][0] < len(calls)
        assert sorted(calls) == sorted(normal) and calls[0] != normal[0]
        assert progress == list(range(1 + sum(map(len, calls))))
        np.testing.assert_array_equal(early[0][1], expected[211:331, 210:345])
        np.testing.assert_array_equal(result, expected)


def test_recommendation_uses_image_noise_and_exposure_with_bounded_output():
    rng = np.random.default_rng(53)
    low = np.full((300, 400, 3), .22, dtype="f")
    high = (low + rng.normal(0, .03, low.shape)).astype("f")
    for model in ("ILCE-1M2", "ILCE-7CM2", ""):
        a, b, c = (recommend(*params) for params in ((low, model, 100), (low, model, 3200), (high, model, 3200)))
        assert 0 < a["luma"] < b["luma"] < c["luma"] <= 100
        assert c["sharpen"] <= a["sharpen"] and c["chroma"] >= a["chroma"]
        assert "ISO 3200" in c["description"]
