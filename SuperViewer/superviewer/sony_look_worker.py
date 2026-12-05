"""索尼创意外观。每次显影在独立子进程中运行，Qt 进程不载入解码器。"""
from __future__ import annotations

import argparse
from functools import partial
import json
from pathlib import Path

import numpy as np

LOOK_LABELS = {"Standard": "ST", "Vivid": "VV", "Neutral": "NT", "Portrait": "PT",
               "FL": "FL", "FL2": "FL2", "FL3": "FL3", "VV2": "VV2",
               "IN": "IN", "SH": "SH", "BW": "BW", "Sepia": "SE"}


def catalogue(raw):
    import tifffile
    try:
        import sony_arw_decoder as sony
    except ImportError as exc:
        raise RuntimeError("当前平台缺少索尼 ARW 解码器，请安装完整的 SuperViewer 或更新开发环境依赖") from exc

    raw = Path(raw)
    if raw.suffix.lower() != ".arw":
        raise ValueError("请指定带机内创意外观的索尼 ARW 原片")
    with tifffile.TiffFile(raw) as tif:
        tags = tif.pages[0].tags
        model = str(tags.valueof("Model", ""))
        orientation = int(tags.valueof("Orientation", 1))
    data = sony.load_looks(str(raw))
    available = {key: label for key, label in LOOK_LABELS.items() if key in data}
    shot = str(data.get("_main", {}).get("0x7770", "")).strip()
    if shot == "ST":
        shot = "Standard"
    if not available or shot not in available:
        raise ValueError("这张 ARW 没有可用的索尼创意外观表")
    return dict(model=model, orientation=orientation, looks=available, shot=shot)


def _denoise_linear(linear):
    """对外观之前的线性 RGB 降噪；只接受模型的局部噪声修正。"""
    import cv2
    from image_denoise.engine import DenoiseEngine

    # 用可逆 gamma 编码适配 NAFNet 的显示 RGB 输入；维持传感器黑位与曝光。
    scale = 65535.
    codes = np.arange(65536, dtype=np.float32) / scale
    encoded = np.sqrt(codes)[linear]
    with DenoiseEngine() as engine:
        prediction, _, _ = engine.denoise(encoded)
    # SIDD 模型偶尔会把整块深暗区域染色。仅向线性输入传回高频残差；
    # 对超出局部噪声幅度的预测使用局部中值，避免暗部拼块印进目标外观。
    for channel in range(3):
        source = np.ascontiguousarray(encoded[..., channel])
        delta = prediction[..., channel] - source
        local_bias = cv2.blur(delta, (17, 17))
        median = cv2.medianBlur(source, 3)
        noise = cv2.blur(np.abs(median - source), (9, 9))
        limit = np.clip(noise * 4, 0.003, 0.045)
        correction = np.clip(delta - local_bias, -limit, limit)
        # 渐变权重避免坏块边缘产生硬接缝。
        weight = np.clip(1 - np.abs(local_bias) / 0.025, 0, 1)
        corrected = np.clip(source + weight * correction + (1 - weight) * (median - source), 0, 1)
        linear[..., channel] = np.rint(corrected * corrected * scale).astype(np.uint16)
    return linear


def _shadow_mismatch(reference, actual):
    import cv2
    # 空间锐化可以影响边缘；只在周围同样暗的平坦区域核对独立、逐点的外观表结果。
    peak = reference.max(axis=2)
    dark = cv2.dilate(peak, np.ones((3, 3), np.uint8)) < 1150
    outlier = dark & (actual.max(axis=2) > 3300) & (actual.max(axis=2) > peak.astype(np.int32)+2500)
    if not np.any(outlier):
        return False
    density = cv2.boxFilter(outlier.astype(np.float32), -1, (7, 7), borderType=cv2.BORDER_CONSTANT)
    return float(density.max()) >= .20


def native_pixels(raw, look, info, denoise=False, *, mosaic=None):
    import sony_arw_decoder as sony
    import sony_render
    import develop_settings
    import sony_marble
    from app_common.image_pixels import orient_pixels

    if look not in info["looks"]:
        raise ValueError(f'{info["model"]} 的这张 RAW 不支持该外观')
    original = sony_render.Look
    original_settings = develop_settings.effective_settings

    def settings_for_look(path):
        settings = dict(original_settings(path))
        # 同时关闭 CFA RawNR 和后段 Marble 色噪，保留单独的清晰度参数。
        settings[develop_settings.NR_ON] = 0
        if look != info["shot"]:
            settings[develop_settings.FADE] = 10 * sony_render.CAMERA_FADE.get(look, 0)
            settings[develop_settings.CLARITY] = sony_marble.clarity_default(sony_render.LOOK_IDS[look])
        return settings

    class CameraLook(original):
        def __init__(self, name, tables, **options):
            import sony_effect
            # 0.1.0 的原生表构造器漏写两个零码值。Marble 和单色外观共用此缓存；
            # 与参考构造器一致，让纯黑的 gamma 编解码都映射为零。
            curves = sony_effect.tables()
            curves["gamma_dec"][0] = 0
            curves["gamma_enc"][0] = 0
            # 显式切换时使用该外观的独立表及拍摄时的光源权重。
            main = tables["_main"]
            custom = any(main.get("settings", {}).values())
            if name != info["shot"] or not custom:
                options["ycc_weights"] = [int(v) for v in main["0x7848"].split()]
            super().__init__(name, tables, **options)

        def render(self, linear, **options):
            # ITP/DRO 正码值最大为 32766。镜头边缘双线性外插偶尔把负值存成
            # uint16 的 65535/65534；在送入显示域模型和外观表之前恢复物理黑位。
            signed = linear.view(np.int16)
            np.maximum(signed, 0, out=signed)
            step = 16
            samples = np.ascontiguousarray(linear[::step, ::step])
            reference = super().render(samples, pointwise=True, strip=0, output_bits=14)
            if denoise:
                linear = _denoise_linear(linear)
            image = super().render(linear, **options)
            if _shadow_mismatch(reference, image[::step, ::step]):
                # 复用同一套 Sony 表重算颜色和空间阶段，再次核对通过才可导出。
                self._use_rust = False
                image = super().render(linear, **options)
                if _shadow_mismatch(reference, image[::step, ::step]):
                    raise ValueError("深阴影出现与 RAW 外观表不符的颜色，无法生成可靠成片")
            return image

    # 上游 0.1.0 通过模块符号构造 Look。此工作进程独占解码器，退出前复位。
    sony_render.Look = CameraLook
    develop_settings.effective_settings = settings_for_look
    try:
        image = sony.decode(str(raw), look=look, output="srgb", output_bits=14, raw=mosaic, nr=False, rust=True, metal=False)
    finally:
        develop_settings.effective_settings = original_settings
        sony_render.Look = original
    # 先在有符号域饱和再扩展至 16 位，负的黑位修正不能在左移时回绕成亮色。
    codes = np.clip(image.view(np.int16), 0, 16383).astype(np.uint16)
    return orient_pixels(np.left_shift(codes, 2, out=codes), info["orientation"])


def fingerprint(paths):
    result = {}
    for path in paths:
        path = Path(path).resolve()
        stat = path.stat()
        result[str(path)] = [stat.st_size, stat.st_mtime_ns, stat.st_ino]
    return result


def verify_inputs(snapshot):
    if fingerprint(snapshot) != snapshot:
        raise ValueError("输入文件已变化，请重新预览")


def cancelled(folder):
    return (folder / "cancel").exists()


def render(raw, look, mode, folder, external=None):
    import cv2
    from PIL import Image
    raw = Path(raw).resolve()
    folder = Path(folder)
    # 失效先于写像素，工作进程失败或被取消时不能重新发布上一次的预览。
    (folder / "result.json").unlink(missing_ok=True)
    paths = [raw]
    if mode == "external":
        if not external:
            raise ValueError("请选择这张 RAW 的外部降噪成片")
        paths.append(Path(external).resolve())
    if mode == "acr":
        from .sony_look_adobe import sidecars
        paths.extend(sidecars(raw))
    initial = fingerprint(paths)
    info = catalogue(raw)
    detail = ""
    if mode == "acr":
        from .sony_look_adobe import denoised_mosaic, read_cache
        cache = read_cache(raw, paths[1:])
        from .sony_look_transfer import _blocks, MAX_ERROR
        baseline = _blocks(native_pixels(raw, look, info)) / 65535
        pixels = native_pixels(raw, look, info, mosaic=denoised_mosaic(raw, cache))
        error = float(np.abs(_blocks(pixels)/65535 - baseline).mean())
        if error > MAX_ERROR:
            raise ValueError(f"ACR 与同张 RAW 目标显影的平均 RGB 差 {error:.2%}，超过 5%")
        detail = f"{cache.label()}，与同张 RAW 目标显影的平均 RGB 差 {error:.2%}"
    else:
        pixels = native_pixels(raw, look, info, denoise=mode == "denoise")
        if mode == "external":
            from .sony_look_transfer import apply_paired_look
            pixels, detail = apply_paired_look(external, pixels, raw)
    if cancelled(folder):
        raise InterruptedError("已取消显影")
    verify_inputs(initial)
    np.save(folder / "pixels.npy", pixels, allow_pickle=False)
    height, width = pixels.shape[:2]
    scale = min(1., 1600 / max(height, width))
    size = (max(1, round(width*scale)), max(1, round(height*scale)))
    proxy = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
    Image.fromarray((proxy >> 8).astype(np.uint8)).save(folder / "preview.png")
    manifest = dict(inputs=initial, source=str(raw), look=look, mode=mode, detail=detail,
                    width=pixels.shape[1], height=pixels.shape[0])
    (folder / "result.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def output_sidecar(raw, record, width, height):
    from xml.dom import Node, minidom
    from app_common.exif_io.export_xmp import (export_xmp_geometry, read_export_xmp,
                                               _descriptions, _photo_indices, _properties)
    from app_common.photo_edit.storage import EDIT_FIELD
    payload = export_xmp_geometry(read_export_xmp(raw), source=raw, size=(width, height))
    sony_ns = "https://superbirdtools.local/xmp/superpicky/1.0/"
    crs = "http://ns.adobe.com/camera-raw-settings/1.0/"
    with minidom.parseString(payload) as doc:
        _, descriptions = _descriptions(doc)
        photos = [descriptions[i] for i in sorted(_photo_indices(payload, raw))]
        for photo in photos:
            for prop in list(_properties(photo)):
                if prop.namespaceURI == crs or (prop.namespaceURI == sony_ns and
                        prop.localName in (EDIT_FIELD, "sony_creative_look", "sony_look_input")):
                    if prop.nodeType == Node.ATTRIBUTE_NODE:
                        photo.removeAttributeNode(prop)
                    else:
                        photo.removeChild(prop)
        for name, value in (("sony_creative_look", LOOK_LABELS[record["look"]]),
                            ("sony_look_input", record["mode"])):
            element = doc.createElementNS(sony_ns, "superpicky:" + name)
            element.setAttributeNS("http://www.w3.org/2000/xmlns/", "xmlns:superpicky", sony_ns)
            element.appendChild(doc.createTextNode(value))
            photos[0].appendChild(element)
        return doc.toxml(encoding="utf-8")


def export(folder, destination):
    from app_common.image_export import copy_output_metadata, export_pixels
    folder, destination = Path(folder), Path(destination)
    record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    verify_inputs(record["inputs"])
    raw = Path(record["source"])
    fmt = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".tif": "tiff",
           ".tiff": "tiff"}.get(destination.suffix.lower())
    if not fmt:
        raise ValueError("请选择 PNG、TIFF 或 JPEG")
    def prepare(sidecar, width, height):
        sidecar.write_bytes(output_sidecar(raw, record, width, height))
    image = np.load(folder / "pixels.npy", mmap_mode="r", allow_pickle=False)
    export_pixels(raw, destination, image.astype(np.float32) / 65535, None, fmt,
                  prepare_sidecar=prepare, cancelled=partial(cancelled, folder), validate_source=partial(verify_inputs, record["inputs"]),
                  metadata_writer=partial(copy_output_metadata, strip_edit_settings=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description="索尼创意外观离线显影")
    parser.add_argument("action", choices=["catalogue", "render", "export"])
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--look")
    parser.add_argument("--mode", choices=["raw", "denoise", "external", "acr"], default="raw")
    parser.add_argument("--external", type=Path)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "catalogue":
            from .sony_look_adobe import read_cache
            info = catalogue(args.raw)
            try:
                info["adobe"] = read_cache(args.raw).label()
            except (ValueError, OSError, SyntaxError) as exc:
                info["adobe_unavailable"] = str(exc)
            (args.folder / "catalogue.json").write_text(json.dumps(info), encoding="utf-8")
        elif args.action == "export":
            export(args.folder, args.destination)
        else:
            render(args.raw, args.look, args.mode, args.folder, args.external)
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        (args.folder / "error.txt").write_text(message, encoding="utf-8")
        return 1
    return 0
