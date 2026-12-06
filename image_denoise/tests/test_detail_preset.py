import numpy as np
import pytest

from image_denoise.detail_preset import apply_detail_preset, detail_recipe


def test_preset_matches_reference_recipe_signature():
    assert detail_recipe().signature() == "e8878157da870d7aef62d959bfa3e22bd40d54a45998b11adb9686c1d224559f"


def test_in_memory_preset_matches_reopened_16bit_tiff(tmp_path):
    pytest.importorskip("app_common.photo_edit._native")
    import tifffile
    from app_common.image_pixels import decode_image, srgb_profile
    from app_common.photo_edit.native import render_pixels

    pixels = np.random.default_rng(90).integers(0, 65536, (329, 75, 3), dtype=np.uint16)
    path = tmp_path / "纯降噪.tif"
    tifffile.imwrite(path, pixels, photometric="rgb", iccprofile=srgb_profile())
    rgba = np.ones((*pixels.shape[:2], 4), dtype=np.float32)
    rgba[..., :3] = decode_image(path).rgb
    expected = np.rint(render_pixels(rgba, detail_recipe())[..., :3] * 65535).astype(np.uint16)
    assert not np.array_equal(expected, pixels)
    np.testing.assert_array_equal(apply_detail_preset(pixels), expected)
