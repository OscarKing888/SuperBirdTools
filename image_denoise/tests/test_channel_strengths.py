import numpy as np
import pytest

from image_denoise.blend import blend_prediction
from image_denoise.types import DenoiseOptions


@pytest.mark.parametrize("strength", [0, 37, 60, 100])
def test_equal_channels_reproduce_single_strength_exactly(strength):
    rng = np.random.default_rng(17)
    source, predicted = rng.random((2, 143, 13, 3), dtype=np.float32)
    original = source.copy()
    expected = predicted * (strength / 100) + source * (1 - strength / 100)
    actual = blend_prediction(source, predicted.copy(), *DenoiseOptions(strength=strength).strengths())
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(source, original)


@pytest.mark.parametrize("luma,chroma", [(0, 100), (100, 0), (60, 98), (91, 14)])
def test_luma_and_color_are_independent_including_saturated_pixels(luma, chroma):
    rng = np.random.default_rng(284)
    source, predicted = rng.random((2, 131, 21, 3), dtype=np.float32)
    source[0, 0], predicted[0, 0] = (0, 0, 1), (1, 1, 0)
    weights = np.array([.2126, .7152, .0722])
    ys, yp = source @ weights, predicted @ weights
    target_y = ys + (yp - ys) * luma / 100
    cs, cp = source - ys[..., None], predicted - yp[..., None]
    target_c = cs + (cp - cs) * chroma / 100
    in_gamut = ((target_y[..., None]+target_c >= 0) & (target_y[..., None]+target_c <= 1)).all(axis=2)
    actual = blend_prediction(source, predicted.copy(), luma, chroma)
    assert actual.min() >= 0 and actual.max() <= 1
    np.testing.assert_allclose(actual @ weights, target_y, rtol=0, atol=3e-7)
    np.testing.assert_allclose(actual[in_gamut] - target_y[in_gamut, None], target_c[in_gamut], atol=3e-7)
    # 越界的色差沿同一方向收缩，不让饱和边缘发生色相翻转。
    colors = actual[~in_gamut] - target_y[~in_gamut, None]
    np.testing.assert_allclose(np.cross(colors, target_c[~in_gamut]), 0, atol=3e-7)


def test_chroma_only_cli_loads_one_model_and_writes_image_pair(tmp_path, monkeypatch):
    from PIL import Image
    import tifffile
    from image_denoise import engine
    from image_denoise.__main__ import main

    calls = []
    class Model:
        def load(self, **_kwargs):
            calls.append("load")

        def denoise(self, rgb, **_kwargs):
            calls.append("denoise")
            return np.full_like(rgb, .5), "cpu", 512

        def close(self):
            pass

    monkeypatch.setattr(engine, "DenoiseEngine", lambda *args: Model())
    photo = tmp_path / "原图.png"
    Image.new("RGB", (24, 16), (80, 100, 120)).save(photo)
    assert main([str(photo), "--output-dir", str(tmp_path/"输出"),
                 "--luma-strength", "0", "--chroma-strength", "100", "--workers", "1"]) == 0
    dest = tmp_path/"输出"/"原图_denoised.tif"
    assert calls == ["load", "denoise"] and dest.with_suffix(".xmp").is_file()
    rgb = tifffile.imread(dest)[0, 0]
    target = np.dot((80, 100, 120), (.2126, .7152, .0722)) * 257
    np.testing.assert_allclose(rgb, target, rtol=0, atol=1)
    with pytest.raises(ValueError, match="彩噪"):
        DenoiseOptions(strength=0, chroma_strength=101).strengths()
