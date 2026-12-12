"""从 ARW 本身读取相机已完成显影的全尺寸 JPEG，保留拍摄时的 Picture Profile。"""
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

AS_SHOT = "as-shot"
AS_SHOT_LABEL = "按拍摄时"
AS_SHOT_SOURCE = "ARW 内嵌全尺寸机内 JPEG（8 位）"


def _display_size(size, orientation):
    return size[::-1] if orientation in (5, 6, 7, 8) else size


@contextmanager
def open_camera_jpeg(raw):
    """核对相机输出画幅、方向和色彩空间。列出选项时只解析 JPEG 头。"""
    import tifffile
    from PIL import Image

    raw = Path(raw)
    if raw.suffix.lower() != ".arw":
        raise ValueError("按拍摄时需要索尼 ARW 原片")
    with tifffile.TiffFile(raw) as tif:
        tags = tif.pages[0].tags
        if str(tags.valueof("Make", "")).strip().upper() != "SONY":
            raise ValueError("无法确认索尼 ARW 的机内成片")
        exif = tags.valueof("ExifTag")
        if not isinstance(exif, dict):
            raise ValueError("缺少机内成片的 EXIF 画幅")
        size = (exif.get("PixelXDimension", 0), exif.get("PixelYDimension", 0))
        orientation = int(tags.valueof("Orientation", 1))
        if not all(isinstance(side, int) and side > 0 for side in size) or orientation not in range(1, 9):
            raise ValueError("缺少机内成片的画幅或方向")
        expected = _display_size(size, orientation)
        reason = "这张 ARW 缺少与机内成片画幅一致的 JPEG"
        for page in tif.pages:
            if (page.imagewidth, page.imagelength) not in (size, size[::-1]):
                continue
            if 513 not in page.tags and page.compression not in (6, 7):
                continue
            if len(page.dataoffsets) != 1 or len(page.databytecounts) != 1:
                continue
            offset, length = page.dataoffsets[0], page.databytecounts[0]
            if not (0 < offset < tif.filehandle.size and 0 < length <= tif.filehandle.size - offset):
                continue
            # 只向 JPEG 解码器提供当前 IFD 的字节，损坏的预览不能跨入相邻 RAW 数据。
            tif.filehandle.seek(offset)
            try:
                jpeg = Image.open(BytesIO(tif.filehandle.read(length)), formats=("JPEG",))
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                continue
            with jpeg:
                jpeg_exif = jpeg.getexif()
                rotation = int(page.tags.valueof("Orientation", jpeg_exif.get(274, orientation)))
                if (rotation not in range(1, 9) or _display_size(jpeg.size, rotation) != expected
                        or jpeg.mode != "RGB" or jpeg.bits != 8):
                    continue
                icc = jpeg.info.get("icc_profile") or page.tags.valueof(34675)
                color_space = jpeg_exif.get_ifd(34665).get(40961, exif.get("ColorSpace"))
                if icc:
                    from PIL import ImageCms
                    try:
                        profile = ImageCms.ImageCmsProfile(BytesIO(icc))
                    except (OSError, TypeError, ValueError):
                        reason = "全尺寸机内 JPEG 的 ICC 色彩配置损坏"
                        continue
                    if profile.profile.xcolor_space.strip() != "RGB":
                        reason = "全尺寸机内 JPEG 的 ICC 与 RGB 像素不匹配"
                        continue
                elif color_space != 1:
                    reason = "全尺寸机内 JPEG 缺少可转换到 sRGB 的色彩标记"
                    continue
                yield jpeg, rotation, icc
                return
        raise ValueError(reason)


def as_shot_pixels(raw):
    import numpy as np
    from app_common.image_pixels import orient_pixels, srgb_profile

    with open_camera_jpeg(raw) as (jpeg, orientation, icc):
        rgb = np.asarray(jpeg)
        if icc:
            import imagecodecs
            rgb16 = imagecodecs.cms_transform(rgb, icc, srgb_profile(), colorspace="RGB",
                                              outcolorspace="RGB", outdtype=np.uint16)
        else:
            # 8 位机内码值无损展开到导出母片，取高 8 位预览即可还原输入。
            rgb16 = np.multiply(rgb, 257, dtype=np.uint16)
        return np.ascontiguousarray(orient_pixels(rgb16, orientation))
