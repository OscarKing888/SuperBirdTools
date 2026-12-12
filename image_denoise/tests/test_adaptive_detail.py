import numpy as np
import pytest

from image_denoise import adaptive_detail as detail
from image_denoise.blend import blend_prediction
from image_denoise.types import DenoiseCancelled


@pytest.mark.parametrize("amount", [0, 40, 100])
def test_bands_match_one_full_frame_and_reuse_readonly_prediction(monkeypatch, amount):
    rng = np.random.default_rng(124)
    source = rng.random((326, 137, 3), dtype=np.float32)
    prediction = rng.random(source.shape, dtype=np.float32)
    # 让跨条带的平坦暗部与细纹理同时覆盖掩模渐变区。
    source[:, :75] *= .18
    prediction[:, :75] = .09 + .025 * prediction[:, :75]
    source.flags.writeable = prediction.flags.writeable = False
    expected = detail.adaptive_pixels(source, prediction, amount)
    monkeypatch.setattr(detail, "_BAND_PIXELS", 64 * source.shape[1])
    actual = detail.adaptive_pixels(source, prediction, amount)
    assert actual.dtype == np.uint16
    np.testing.assert_array_equal(actual, expected)


def test_dark_flat_noise_decreases_without_brightening_or_sharpening_it():
    source = np.random.default_rng(43).normal(.12, .017, (80, 131, 3)).astype("f")
    guide = np.full_like(source, .12)
    pure = blend_prediction(source, guide.copy(), 60, 98)
    flat = detail.adaptive_pixels(source, guide, 0)
    np.testing.assert_array_equal(detail.adaptive_pixels(source, guide, 100), flat)
    result = flat.astype("f") / 65535
    assert abs(result.mean() - pure.mean()) < .0001
    assert result.std() < .8 * pure.std()
    assert (result[..., 0] - result[..., 1]).std() < (pure[..., 0] - pure[..., 1]).std()


def test_sharpen_only_changes_luminance_and_bounds_overshoot():
    wave = np.sin(np.arange(251, dtype="f") * .8) * .044
    rgb = np.broadcast_to(np.array([.31, .38, .22], "f") + wave[:, None], (63, 251, 3)).copy()
    pure = detail.adaptive_pixels(rgb, rgb, 0).astype(int)
    sharp = detail.adaptive_pixels(rgb, rgb, 40).astype(int)
    assert sharp[..., 0].std() > pure[..., 0].std() * 1.1
    assert np.abs(np.diff(sharp - pure, axis=2)).max() <= 1
    assert sharp.max() <= pure.max() + 2 * 257 + 1
    assert sharp.min() >= pure.min() - 2 * 257 - 1


@pytest.mark.parametrize("color", [(0, 0, 0), (65535, 65535, 65535), (0, 65280, 65535), (6025, 3200, 105)])
def test_uniform_color_and_small_frame_unchanged(color):
    pixels = np.full((1, 3, 3), color, np.uint16)
    source = pixels.astype("f") / 65535
    np.testing.assert_array_equal(detail.adaptive_pixels(source, source, 40), pixels)


def test_extra_shadow_smoothing_preserves_luminance_and_an_isoluminant_thread(monkeypatch):
    from image_denoise.blend import _LUMA

    rng = np.random.default_rng(43)
    source = np.full((170, 123, 3), 29.0, dtype=np.float32)
    # 在平坦暗部叠加色彩颗粒和一根近似等亮度的彩色纤维。
    direction = np.array([1, -_LUMA[0] / _LUMA[1], 0], dtype=np.float32)
    source += rng.uniform(-.28, .28, (*source.shape[:2], 1)) * direction
    source[:, 60] += 7 * direction
    source /= 255
    refined = detail.adaptive_pixels(source, source, 40)
    monkeypatch.setattr(detail, "_refine_shadow_chroma", lambda *_: None)
    previous = detail.adaptive_pixels(source, source, 40)
    np.testing.assert_array_equal(refined[:, 54:67], previous[:, 54:67])
    delta = refined.astype(np.int32) - previous
    assert np.abs(delta @ _LUMA).max() <= 1.01

    def spread(pixels):
        region = pixels[:, :40].astype(np.float32)
        return np.std(region[..., 0] - region[..., 1])

    assert spread(refined) < .75 * spread(previous)


def test_cancellation_after_filtering_cannot_publish_partial_result(monkeypatch):
    image = np.full((16, 32, 3), .1, np.float32)
    stop = []
    def interrupt(pixels, *_args):
        stop.append(True)
        return pixels
    monkeypatch.setattr(detail, "_enhance", interrupt)
    with pytest.raises(DenoiseCancelled):
        detail.adaptive_pixels(image, image, 40, cancelled=lambda: bool(stop))
