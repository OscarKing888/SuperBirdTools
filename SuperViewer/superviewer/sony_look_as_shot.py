"""直接选择的 HEIF，或按拍摄时核验过的同名 10 位 HIF、ARW 内全尺寸 JPEG。"""
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from app_common.image_formats import HEIF_IMAGE_EXTENSIONS

AS_SHOT = "as-shot"
AS_SHOT_LABEL = "按拍摄时"
AS_SHOT_POLICY = "优先使用同名的 10 位机内 HIF，缺少 HIF 时使用 ARW 内嵌的全尺寸机内 JPEG。"

# 在区分大小写的卷上也识别混合大小写扩展名，避免逐张照片遍历整个目录。
_HIF_SUFFIXES = (".HIF", ".hif", ".Hif", ".HiF", ".HIf", ".hIF", ".hIf", ".hiF")


def is_heif(path):
    return bool(path and Path(path).suffix.lower() in HEIF_IMAGE_EXTENSIONS)


def _display_size(size, orientation):
    return size[::-1] if orientation in (5, 6, 7, 8) else size


def _camera_frame(tags):
    if str(tags.valueof("Make", "")).strip().upper() != "SONY":
        raise ValueError("无法确认索尼 ARW 的机内成片")
    exif = tags.valueof("ExifTag")
    if not isinstance(exif, dict):
        raise ValueError("缺少机内成片的 EXIF 画幅")
    size = (exif.get("PixelXDimension", 0), exif.get("PixelYDimension", 0))
    orientation = int(tags.valueof("Orientation", 1))
    if not all(isinstance(side, int) and side > 0 for side in size) or orientation not in range(1, 9):
        raise ValueError("缺少机内成片的画幅或方向")
    return size, orientation, exif


def _check_rgb_profile(icc):
    from PIL import ImageCms
    try:
        profile = ImageCms.ImageCmsProfile(BytesIO(icc))
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError("机内成片的 ICC 色彩配置损坏") from exc
    if profile.profile.xcolor_space.strip() != "RGB":
        raise ValueError("机内成片的 ICC 与 RGB 像素不匹配")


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
        size, orientation, exif = _camera_frame(tags)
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
                    try:
                        _check_rgb_profile(icc)
                    except ValueError as exc:
                        reason = str(exc)
                        continue
                elif color_space != 1:
                    reason = "全尺寸机内 JPEG 缺少可转换到 sRGB 的色彩标记"
                    continue
                yield jpeg, rotation, icc
                return
        raise ValueError(reason)


def _open_heif(path, *, paired=False):
    import pillow_heif
    from PIL import Image
    from app_common.image_pixels import _check_heif_sdr

    # libheif 已应用容器方向。读取原生码值，保留相机 10 位精度。
    image = pillow_heif.open_heif(path, convert_hdr_to_8bit=False, hdr_to_16bit=False)
    if paired and (len(image) != 1 or image.info["bit_depth"] != 10 or image.mode != "RGB;10"):
        raise ValueError("同名 HIF 需要是单幅 10 位 RGB 机内成片")
    if len(image) != 1 or image.mode not in ("RGB", "RGB;10", "RGB;12"):
        raise ValueError("外观与 LUT 仅支持单幅 8、10 或 12 位 RGB HEIF")
    _check_heif_sdr(image.info)
    tags = Image.Exif()
    if image.info.get("exif"):
        tags.load(image.info["exif"])
    exif = tags.get_ifd(34665)
    nclx = image.info.get("nclx_profile") or {}
    if image.info.get("icc_profile"):
        _check_rgb_profile(image.info["icc_profile"])
    elif (2 in (nclx.get("color_primaries", 2), nclx.get("transfer_characteristics", 2))
          and exif.get(40961) != 1):
        raise ValueError("同名 HIF 缺少可转换到 sRGB 的色彩标记" if paired else "HEIF 缺少可转换到 sRGB 的色彩标记")
    return image, tags, exif


def _open_camera_hif(raw, path):
    import tifffile

    image, tags, exif = _open_heif(path, paired=True)
    with tifffile.TiffFile(raw) as tif:
        raw_tags = tif.pages[0].tags
        raw_size, orientation, raw_exif = _camera_frame(raw_tags)
        for first, second in ((raw_tags.valueof("Make"), tags.get(271)),
                              (raw_tags.valueof("Model"), tags.get(272)),
                              (raw_exif.get("DateTimeOriginal"), exif.get(36867)),
                              (raw_exif.get("BodySerialNumber"), exif.get(42033))):
            if first and second and str(first).strip().casefold() != str(second).strip().casefold():
                raise ValueError("同名 HIF 与 ARW 的拍摄信息不匹配")
        raw_subsec, hif_subsec = raw_exif.get("SubsecTimeOriginal"), exif.get(37521)
        if raw_subsec and hif_subsec and str(raw_subsec).rstrip("0") != str(hif_subsec).rstrip("0"):
            raise ValueError("同名 HIF 与 ARW 的拍摄时间不匹配")
        # 相机可同时记录全尺寸 RAW 和 M/S 尺寸 HIF。同一曝光的成片使用自己的画幅；
        # 缺少机型或拍摄时间时，至少要核对同名文件的显示尺寸与方向。
        capture_matched = all((raw_tags.valueof("Model"), tags.get(272),
                               raw_exif.get("DateTimeOriginal"), exif.get(36867)))
        if not capture_matched and image.size != _display_size(raw_size, orientation):
            raise ValueError("同名 HIF 的拍摄信息不足以核对不同画幅的 ARW")
    return image


def _hif_pixels(image):
    import numpy as np
    from app_common.image_pixels import _nclx_to_srgb, srgb_profile

    codes = np.asarray(image)[:, :image.size[0]]
    # 满量程（10 位时为 1023）对应 65535，不在全图上构造浮点临时数组。
    peak = (1 << image.info["bit_depth"]) - 1
    scale = ((np.arange(peak + 1, dtype=np.uint32) * 65535 + peak // 2) // peak).astype(np.uint16)
    rgb = scale[codes]
    icc = image.info.get("icc_profile")
    if icc:
        import imagecodecs
        return imagecodecs.cms_transform(rgb, icc, srgb_profile(), colorspace="RGB",
                                         outcolorspace="RGB", outdtype=np.uint16)
    nclx = image.info.get("nclx_profile") or {}
    if nclx.get("color_primaries", 2) not in (1, 2) or nclx.get("transfer_characteristics", 2) not in (2, 13):
        for y in range(0, len(rgb), 96):
            rows = rgb[y:y + 96]
            srgb = _nclx_to_srgb(rows.astype(np.float32) / 65535, nclx)
            rows[:] = np.rint(srgb * 65535).astype(np.uint16)
    return rgb


def selected_heif_pixels(path):
    """直接读取用户选中的成片，不寻找或替换为同名 ARW。"""
    image, _, _ = _open_heif(path)
    return _hif_pixels(image), f"当前 {path.suffix[1:].upper()}（{image.info['bit_depth']} 位）"


def _jpeg_pixels(raw):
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


@dataclass(frozen=True)
class AsShotSource:
    raw: Path
    hif: Path | None

    @classmethod
    def for_raw(cls, raw):
        raw = Path(raw)
        if raw.suffix.lower() != ".arw":
            raise ValueError("按拍摄时需要索尼 ARW 原片")
        for suffix in _HIF_SUFFIXES:
            candidate = raw.with_suffix(suffix)
            if candidate.is_file():
                return cls(raw, candidate.resolve())
        return cls(raw, None)

    @property
    def label(self):
        return "同名机内 HIF（10 位）" if self.hif else "ARW 内嵌全尺寸机内 JPEG（8 位）"

    def check(self):
        if self.hif:
            _open_camera_hif(self.raw, self.hif)
        else:
            with open_camera_jpeg(self.raw):
                pass

    def pixels(self):
        if self.hif:
            return _hif_pixels(_open_camera_hif(self.raw, self.hif))
        return _jpeg_pixels(self.raw)


def as_shot_pixels(raw):
    return AsShotSource.for_raw(raw).pixels()
