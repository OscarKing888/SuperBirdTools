"""检查阴影中的色差、取整、真实色边及逐带处理。"""
import numpy as np
import pytest

from image_denoise import shadow_chroma as shadow
from image_denoise.blend import _LUMA
from image_denoise.types import DenoiseCancelled


def _shadow():
    # 模拟暗部均匀墙面。色表对蓝色的局部斜率较低，亮度颗粒会带上颜色。
    grain = np.random.default_rng(276).normal(0, .73, (319, 117, 1))
    base = np.array([34.3, 32.5, 30.2]) + grain
    styled = np.array([27.6, 25.4, 22.7]) + grain * [1, 1.02, .69]
    return tuple(np.rint(x * 257).astype(np.uint16) for x in (base, styled))


def _display(pixels):
    return np.concatenate([part for _, part in shadow.adaptive_rgb8_rows(pixels.shape, pixels.__getitem__)])


def _chroma(x):
    return np.std(x - (x @ _LUMA)[..., None], axis=(0, 1)).mean()


def test_lut_induced_color_noise_drops_without_a_tone_or_color_shift():
    base, styled = _shadow()
    base.flags.writeable = styled.flags.writeable = False
    cleaned = shadow.suppress_lut_chroma(styled, base)
    assert _chroma(cleaned) < .45 * _chroma(styled)
    delta = cleaned.astype(np.int32) - styled
    assert np.max(np.abs(delta @ _LUMA)) <= .501
    assert np.abs(delta.mean(axis=(0, 1))).max() < .02 * 257
    # 恒等 LUT 不重复降噪，黑白 LUT 不能被还原出假彩色。
    np.testing.assert_array_equal(shadow.suppress_lut_chroma(base, base), base)
    gray = np.repeat(styled[..., 1:2], 3, axis=2)
    np.testing.assert_array_equal(shadow.suppress_lut_chroma(gray, base), gray)


def test_only_flat_shadows_get_joint_rounding_and_the_precision_loss_is_bounded():
    base, styled = _shadow()
    pixels = shadow.suppress_lut_chroma(styled, base)
    ordinary = np.rint(pixels / 257).astype(np.uint8)
    improved = _display(pixels)
    assert improved.dtype == np.uint8
    assert _chroma(improved) < .96 * _chroma(ordinary)
    changes = improved.astype(int) - ordinary
    assert np.max(np.abs(changes).sum(axis=2)) == 1
    assert np.abs(changes.mean(axis=(0, 1))).max() < .10

    def cost(image):
        e = pixels - image.astype(np.int32) * 257
        return 7 * (e * e).sum(axis=2) - e.sum(axis=2) ** 2

    assert np.all(cost(improved) <= cost(ordinary))
    np.testing.assert_array_equal(_display(improved.astype(np.uint16) * 257), improved)


def test_grain_with_nearly_aligned_channel_errors_keeps_nearest_rounding():
    # 暗部颗粒很明显，但色差刚好接近整数。强行合并三个通道的取整方向
    # 会把整片区域的红蓝差锁成一个值，丢失缓慢的颜色过渡。
    grain = np.random.default_rng(745).normal(0, .77, (263, 113, 1))
    offset = np.linspace(.01, .06, 113)[:, None] * [1, 0, -1]
    pixels = np.rint((grain + [28.5, 25.5, 22.5] + offset) * 257).astype(np.uint16)
    np.testing.assert_array_equal(_display(pixels), np.rint(pixels / 257))


@pytest.mark.parametrize("offset", [(0, 0, 0), (180, 180, 180), (0, 50, 0)])
def test_smooth_gradient_uniform_regions_and_color_edges(offset):
    x = np.arange(310, dtype=np.float32)
    rgb = np.broadcast_to(x[None, :, None] / 25 + [23.3, 20.4, 18.6], (30, len(x), 3)).copy()
    rgb[:, 80:160, :] = [28.35, 24.97, 21.85]
    rgb[:, 180] += [10, -3, .27]  # 细色线近似等亮度
    styled = np.rint((rgb + offset) * 257).astype(np.uint16)
    base = np.repeat(styled[..., 1:2], 3, axis=2)
    clean = shadow.suppress_lut_chroma(styled, base)
    np.testing.assert_array_equal(clean[:, 174:187], styled[:, 174:187])
    np.testing.assert_array_equal(clean[:, 95:145], styled[:, 95:145])
    np.testing.assert_array_equal(_display(styled), np.rint(styled / 257))


def test_tiny_frame_saturation_and_bright_noisy_region_use_nearest_rounding():
    base, styled = _shadow()
    for image in (styled + 120 * 257, styled[:1, :1],
                  np.array([[[0, 32768, 65535], [65535, 0, 1]]], np.uint16)):
        np.testing.assert_array_equal(_display(image), np.rint(image / 257))
        assert np.array_equal(shadow.suppress_lut_chroma(image, np.zeros_like(image)), image)


def test_no_seams_across_shadow_and_display_bands(monkeypatch):
    base, styled = _shadow()
    styled[128:130, 32:50, 1] += 3 * 257
    expected = shadow.suppress_lut_chroma(styled, base)
    expected8 = _display(expected)
    monkeypatch.setattr(shadow, "_BAND_PIXELS", 64 * styled.shape[1])
    actual = shadow.suppress_lut_chroma(styled, base)
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(_display(actual), expected8)


def test_cancellation_stops_display_and_lut_correction(monkeypatch):
    base, styled = _shadow()
    monkeypatch.setattr(shadow, "_BAND_PIXELS", 64 * styled.shape[1])
    with pytest.raises(DenoiseCancelled):
        shadow.suppress_lut_chroma(styled, base, cancelled=lambda: True)
    stop = []

    def read(area):
        stop.append(True)
        return styled[area]

    with pytest.raises(DenoiseCancelled):
        list(shadow.adaptive_rgb8_rows(styled.shape, read, cancelled=lambda: bool(stop)))
