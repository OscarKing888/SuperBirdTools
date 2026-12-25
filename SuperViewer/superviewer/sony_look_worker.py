"""索尼创意外观。每次显影在独立子进程中运行，Qt 进程不载入解码器。"""
from __future__ import annotations

import argparse
from dataclasses import replace
from functools import lru_cache, partial
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import sys
import tempfile

import numpy as np

from app_common.photo_edit.brand_luts import BRAND_LUTS, apply_brand_lut
from app_common.photo_edit.local_luts import LOCAL_LABEL_PREFIX, import_local_lut, local_lut_labels
from image_denoise.adaptive_detail import ADAPTIVE_ID, ADAPTIVE_IDS, CUSTOM_ID, PREVIOUS_ADAPTIVE_ID, adaptive_pixels
from image_denoise.blend import blend_prediction
from image_denoise.detail_preset import PRESET_ID, STRENGTHS as DETAIL_STRENGTHS, apply_detail_preset, detail_recipe
from image_denoise.shadow_chroma import suppress_lut_chroma
from image_denoise.types import DenoiseOptions

from .sony_capture_info import LOOK_LABELS
from . import sony_look_profile
from .sony_look_as_shot import AS_SHOT, AsShotSource, is_heif, selected_heif_pixels
from .sony_look_layers import LookStages, style_channels
from .sony_look_progress import NO_PROGRESS, RenderProgress
from .sony_look_recipe import DEFAULT_LAYERS, LookLayers
from .sony_style_catalog import effect_cube, effect_labels
from .sony_look_strength import brand_rows, result_rows, validate_brand_strength
from .sony_pp import PRESETS, PictureProfile, cube
from .sony_pp_balance import resolve_balance

NO_LOOK = "none"
RAW_BASE_LABEL = "标准 RAW 显影"


def default_camera_look(info):
    # 目录按相机菜单排列，ST 在前。拍摄时关闭外观不会改变 RAW 内置的可选表。
    return info.get("shot") or next(iter(info["looks"]), None)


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
    try:
        data = sony.load_looks(str(raw))
    except KeyError as exc:
        raise ValueError(f"这张 ARW 的索尼创意外观表缺少字段 {exc}") from exc
    available = {key: label for key, label in LOOK_LABELS.items() if key in data}
    if not available:
        raise ValueError("这张 ARW 没有可用的索尼创意外观表")
    recorded = str(data.get("_main", {}).get("0x7770", "")).strip()
    shot = next((key for key, label in available.items() if recorded in (key, label)), None)
    info = dict(model=model, orientation=orientation, looks=available, shot=shot)
    if shot is None:
        reason = "拍摄时已关闭创意外观" if recorded.casefold() == "off" else "拍摄外观未匹配到内置表"
        info["hint"] = f"{reason}，默认使用 {available[default_camera_look(info)]} 显影。"
    return info


def catalogue_choices(raw):
    from .sony_look_adobe import read_cache

    # 相机已渲染的成片与供 RAW 重新显影的索尼表可独立存在。
    source = AsShotSource.for_raw(raw)
    try:
        source.check()
        camera = {"as_shot": True, "as_shot_source": source.label}
    except (ImportError, OSError, ValueError, SyntaxError, TypeError, IndexError) as exc:
        reason = f"「按拍摄时」无法使用 {source.hif.name}（{exc}）。" if source.hif else str(exc)
        camera = {"as_shot": False, "as_shot_unavailable": reason}
    try:
        info = catalogue(raw)
    except (OSError, ValueError, RuntimeError, IndexError, KeyError) as exc:
        if not camera["as_shot"]:
            if source.hif:
                raise ValueError(camera["as_shot_unavailable"]) from exc
            raise
        info = dict(looks={}, shot=None, hint=f"{exc}。可选择「按拍摄时」使用机内成片。")
    if camera["as_shot"] and info["looks"] and not info.get("shot"):
        info["hint"] += " 选择「按拍摄时」可保留机内色彩。"
    elif source.hif and not camera["as_shot"]:
        info["hint"] = " ".join(filter(None, (info.get("hint"), camera["as_shot_unavailable"])))
    info.update(camera)
    if sony_look_profile.available(info.get("model")):
        info["base_profile"] = True
    if info["looks"]:
        try:
            info["adobe"] = read_cache(raw).label()
        except (ValueError, OSError, SyntaxError) as exc:
            info["adobe_unavailable"] = str(exc)
    return info


def _predict(source, report, stop, *, priority=None, balance=False):
    from image_denoise.engine import DenoiseEngine

    report("加载降噪模型")
    callback = None
    if report.path is not None:
        callback = partial(report.tiles, label="PP 白平衡降噪" if balance else "内置降噪")
    if priority is not None:
        # 引擎按类型识别局部优先任务，不能用普通回调包住 PriorityRegion。
        priority.progress = callback
        callback = priority
    with DenoiseEngine() as engine:
        if callback is None:
            return engine.denoise(source)[0]
        prediction = engine.denoise(source, progress=callback, cancelled=stop)[0]
        report("合并降噪结果")
        return prediction


def _denoise_linear(linear, predict=None, *, report=NO_PROGRESS, stop=None):
    """对外观之前的线性 RGB 降噪；只接受模型的局部噪声修正。"""
    import cv2

    # 用可逆 gamma 编码适配 NAFNet 的显示 RGB 输入；维持传感器黑位与曝光。
    scale = 65535.
    codes = np.arange(65536, dtype=np.float32) / scale
    encoded = np.sqrt(codes)[linear]
    if predict is None:
        prediction = _predict(encoded, report, stop)
    else:
        prediction = predict(encoded)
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


def _mix_linear_strengths(linear, full, strengths):
    if strengths == (100, 100):
        return full
    # 在模型使用的相同编码域混合。完整强度的校正缓存可供不同外观和强度反复使用。
    encoded = np.sqrt(np.arange(65536, dtype=np.float32) / 65535)
    for row in range(0, len(linear), 128):
        band = slice(row, row + 128)
        rgb = blend_prediction(encoded[linear[band]], encoded[full[band]], *strengths)
        linear[band] = np.rint(rgb * rgb * 65535).astype(np.uint16)
    return linear


def _standard_raw_pixels(raw, strengths, stage_cache, inputs, *, sharpen=None, cancelled=None, stages=None,
                         report=NO_PROGRESS):
    from app_common.image_pixels import decode_image

    # 普通 RAW 显影与全强度推理分别缓存。改变数字只重新混合，切换外观不会污染这里的颜色。
    balance = stages.white_balance if stages else None
    prefix = "pp-wb-" if balance else ""
    source_key = {str(raw): inputs[str(raw)]}
    kwargs = {}
    if balance:
        kwargs["raw_white_balance"] = balance
        source_key["balance"] = balance
    report("按 PP 白平衡显影" if balance else "标准 RAW 显影")
    source = _cached_stage(stage_cache, prefix + "srgb-source", source_key, lambda: decode_image(raw, **kwargs).rgb)
    rgb = source
    if stages and stages.layers.needs_mask and stages.mask is None:
        report("识别主体")
    alpha = stages.subject(source, inputs) if stages else None
    if any(strengths) or (alpha is not None and stages.layers.protect_detail and stages.layers.background):
        from image_denoise.cuda_profile import stage_token

        def predict():
            priority = None
            if stages and stages.priority:
                from .sony_look_region import priority_preview
                priority = priority_preview(source, raw, strengths, sharpen, stages, *stages.priority, _apply_layer)
            return _predict(source, report, cancelled, priority=priority, balance=balance)
        signature = [inputs, stage_token()]
        if balance:
            signature.append(balance)
        compute = predict
        if stages and stages.cache:
            compute = partial(stages.cache.get, "srgb-nafnet", signature, source.shape, source.dtype, predict)
        report("检查降噪缓存")
        full = _cached_stage(stage_cache, prefix + "srgb-nafnet", signature, compute)
        if sharpen is None:
            report("混合降噪强度")
            rgb = blend_prediction(source, full, *strengths, cancelled=cancelled)
    else:
        full = source
    if sharpen is not None and (sharpen or full is not source):
        report("自适应细节增强")
        enhance = partial(adaptive_pixels, source, full, sharpen, strengths=strengths, cancelled=cancelled,
                          subject=alpha if stages and stages.layers.protect_detail else None,
                          features=stages.features if stages else (),
                          background=stages.layers.background if stages else 90)
        if stages and (stages.layers.base_lut or stages.layers.active_pp) and stage_cache:
            return _cached_stage(stage_cache, prefix + "adaptive", stages.raw_settings, enhance)
        return enhance()
    # 不分配整幅浮点临时图，也不就地覆盖原片或共享的推理缓存。
    from image_denoise.types import check_cancelled
    pixels = np.empty(rgb.shape, np.uint16)
    for row in range(0, len(rgb), 128):
        check_cancelled(cancelled)
        band = slice(row, row + 128)
        data = np.clip(rgb[band], 0, 1)
        data *= 65535
        np.rint(data, out=pixels[band], casting="unsafe")
    return pixels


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


def _stage_path(folder, stage, signature):
    digest = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    return Path(folder) / f"{stage}-{digest}.npy"


def _cached_stage(folder, stage, signature, compute):
    """单张照片每步只留一个完整的中间结果。写完后再发布，避免命中半张图。"""
    if folder is None:
        return compute()
    folder = Path(folder)
    path = _stage_path(folder, stage, signature)
    try:
        return np.load(path, mmap_mode="c", allow_pickle=False)
    except (OSError, ValueError, EOFError):
        pass
    pixels = compute()
    staging = None
    try:
        if pixels.nbytes > 1024**2 and shutil.disk_usage(folder).free < pixels.nbytes + 2 * 1024**3:
            return pixels
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
            staging = Path(stream.name)
            np.save(stream, pixels, allow_pickle=False)
        staging.replace(path)
        for old in folder.glob(f"{stage}-*.npy"):
            if old != path and re.fullmatch(re.escape(stage) + r"-[0-9a-f]{64}\.npy", old.name) and not old.is_symlink():
                old.unlink(missing_ok=True)
    except OSError:
        # 临时空间不足时，仍能使用本次在内存内完成的显影。
        pass
    finally:
        if staging:
            staging.unlink(missing_ok=True)
    return pixels


def _metal_supported():
    return sys.platform == "darwin" and platform.machine() == "arm64"


def native_pixels(raw, look, info, denoise=False, *, mosaic=None, stage_cache=None,
                  stage_inputs=None, diagnostics=None, denoise_predict=None, strengths=(100, 100),
                  prediction_cache=None, report=NO_PROGRESS, stop=None):
    import sony_arw_decoder as sony
    import sony_render
    import develop_settings
    import sony_marble
    from app_common.image_pixels import orient_pixels

    if look not in info["looks"]:
        raise ValueError(f'{info["model"]} 的这张 RAW 不支持该外观')
    original = sony_render.Look
    original_settings = develop_settings.effective_settings
    if denoise and stage_cache is not None and stage_inputs is None:
        from image_denoise.models import resolve_model_path
        stage_inputs = fingerprint([raw, resolve_model_path()])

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
                def predict_full():
                    # 双 100% 沿用原地校正。其余档位只在缺少缓存时复制待混合的线性输入。
                    source = linear if strengths == (100, 100) else linear.copy()
                    return _denoise_linear(source, denoise_predict, report=report, stop=stop)
                if denoise_predict is not None:
                    # 校准每种批次均完整推理。
                    full = predict_full()
                else:
                    signature = ["nafnet-fp32-v2", stage_inputs, use_metal]
                    if stage_cache is not None or prediction_cache:
                        from image_denoise.cuda_profile import stage_token
                        token = stage_token()
                        if token is not None:
                            signature.append(token)
                    compute = predict_full
                    if prediction_cache:
                        compute = partial(prediction_cache.get, "nafnet", signature, linear.shape,
                                          linear.dtype, predict_full)
                    report("检查降噪缓存")
                    full = _cached_stage(stage_cache, "nafnet", signature, compute)
                report("混合降噪强度")
                linear = _mix_linear_strengths(linear, full, strengths)
                report("应用机内外观")
            # 独立阴影复核可能回读输入；GPU 不能用输出覆盖这份线性像素。
            options["reuse_input"] = False
            image = super().render(linear, **options)
            if _shadow_mismatch(reference, image[::step, ::step]):
                # 复用同一套 Sony 表重算颜色和空间阶段，再次核对通过才可导出。
                self._use_rust = False
                options.update(metal_look=False, metal_spatial=False, metal_marble=False, metal_post=False)
                image = super().render(linear, **options)
                if _shadow_mismatch(reference, image[::step, ::step]):
                    raise ValueError("深阴影出现与 RAW 外观表不符的颜色，无法生成可靠成片")
            return image

    # 上游 0.1.0 通过模块符号构造 Look。此工作进程独占解码器，退出前复位。
    sony_render.Look = CameraLook
    develop_settings.effective_settings = settings_for_look
    use_metal = _metal_supported()
    options = dict(look=look, output="srgb", output_bits=14, raw=mosaic, nr=False, rust=True)
    try:
        if use_metal:
            try:
                # 线性 RGB 必须已同步到 CPU，才能做黑位、降噪及阴影复核。
                # 不合并 GeoCorr 和 SSCS 到延迟执行的 Metal 外观前端。
                image = sony.decode(str(raw), **options, metal_itp=True, metal_dro=True, metal_geo=True,
                                    metal_look=True, metal_spatial=True, metal_marble=True, metal_post=True)
            except (ImportError, OSError, RuntimeError) as exc:
                if diagnostics is not None:
                    diagnostics["metal_error"] = str(exc)
                use_metal = False
        if not use_metal:
            image = sony.decode(str(raw), **options, metal=False)
    finally:
        develop_settings.effective_settings = original_settings
        sony_render.Look = original
    if diagnostics is not None:
        diagnostics["backend"] = "metal" if use_metal else "cpu"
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


@lru_cache(maxsize=16)
def _acr_signature(raw, xmp, acr, versions):
    # 调色自动保存后只复核一次，后续读取按三份文件的实际版本复用。只在工作线程调用。
    from .sony_look_adobe import read_cache
    return read_cache(raw, (Path(xmp), Path(acr))).signature()


def verify_result_inputs(record, *, recheck_acr=False):
    if record.get("look") == AS_SHOT and record.get("mode") != "heif":
        current = AsShotSource.for_raw(record["source"]).hif
        if (str(current) if current else None) != record.get("as_shot_hif"):
            raise ValueError("同名 HIF 已变化，请重新预览「按拍摄时」")
    inputs = record["inputs"]
    if not (recheck_acr and record.get("mode") == "acr" and record.get("acr_signature")):
        return verify_inputs(inputs)
    current = fingerprint(inputs)
    changed = [path for path in inputs if current.get(path) != inputs[path]]
    if not changed:
        return
    # 同名 XMP 同时保存 Adobe 降噪和本应用调色。仅 XMP 变化时重验配对、混合和裁切，
    # 其他任意输入（包括原片和 .acr）变化仍直接拒绝旧母片。
    if len(changed) == 1 and Path(changed[0]).suffix.lower() == ".xmp":
        acr = next((path for path in inputs if Path(path).suffix.lower() == ".acr"), None)
        versions = tuple((name, tuple(stat)) for name, stat in current.items())
        if acr and _acr_signature(record["source"], changed[0], acr, versions) == record["acr_signature"]:
            return verify_inputs(current)
    raise ValueError("输入文件已变化，请重新预览")


def cancelled(folder):
    return (folder / "cancel").exists()


def _reuse_look_base(folder, signature, *, before_pp=False):
    """按签名复用 PP 前或品牌前的 RGB16 底图，禁止在上一种风格上叠加。"""
    if not folder:
        return None
    folder = Path(folder)
    try:
        record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        prefix = "pp" if before_pp and isinstance(record, dict) and record.get("pp_signature") else "base"
        if (not isinstance(record, dict) or record.get(prefix + "_signature") != signature
                or not isinstance(record.get(prefix + "_detail"), str)
                or not isinstance(record.get(prefix + "_diagnostics"), dict)):
            return None
        if prefix == "pp":
            path = folder / "pp-base.npy"
        elif record.get("brand_base"):
            path = folder / "brand-base.npy"
        elif not record.get("brand_lut") or record.get("brand_lut_strength") == 0:
            path = folder / "pixels.npy"
        else:
            return None
        pixels = np.load(path, mmap_mode="r", allow_pickle=False)
        if pixels.dtype != np.uint16 or pixels.shape != (record["height"], record["width"], 3):
            return None
        return pixels, record[prefix + "_detail"], record[prefix + "_diagnostics"]
    except (OSError, ValueError, EOFError, KeyError):
        return None


def _lut_name(key, kind):
    label = BRAND_LUTS.get(key) or effect_labels().get(key) or local_lut_labels().get(key)
    if not label:
        raise ValueError(f"未知{kind} LUT：{key}")
    return label


def _apply_layer(pixels, key, strength, adaptive, stop, *, layers=DEFAULT_LAYERS, alpha=None, endpoint=None):
    if not strength or (not layers.light and not layers.color):
        return pixels

    def apply_full():
        table = effect_cube(key) if isinstance(key, str) and key.startswith("effect-") else key
        full = apply_brand_lut(pixels, table, cancelled=stop)
        return suppress_lut_chroma(full, pixels, cancelled=stop) if adaptive else full

    # 缓存 100% 的纯色表端点，强度、明暗和主体原色保护都在其后混合。
    full = _cached_stage(*endpoint, apply_full) if endpoint else apply_full()
    full = style_channels(pixels, full, layers, alpha, stop)
    if strength < 100 and full is not pixels:
        for rows, band in brand_rows(full, pixels, strength, cancelled=stop):
            full[rows] = band
    return full


def _pp_endpoint(original, stages, raw, initial, strengths, sharpen, preset_id, profile_inputs, balance, report):
    """配方白平衡属于全强度端点。原照端点、蒙版和原有白平衡始终保留。"""
    layers, folder, stop = stages.layers, stages.directory, stages.stop
    pixels = original
    if balance:
        stages.white_balance = balance
        stages.pp_original = original
        stages.raw_settings += (balance,)
        if profile_inputs:
            stages.base_table = sony_look_profile.build_profile(
                raw, sony_look_profile.profile_paths(), white_balance=balance)
        pixels = _standard_raw_pixels(raw, strengths, folder, initial, sharpen=sharpen, cancelled=stop,
                                      stages=stages, report=report)
        if preset_id == PRESET_ID:
            pixels = apply_detail_preset(pixels, cancelled=stop)
        if layers.base_lut:
            endpoint = (folder, "pp-wb-base", [stages.raw_settings, profile_inputs, sony_look_profile.PROFILE_REVISION,
                                               layers.base_lut])
            pixels = _apply_layer(pixels, stages.base_table or layers.base_lut, layers.base_strength,
                                  preset_id in ADAPTIVE_IDS, stop, endpoint=endpoint)
    report("应用 PP 模拟")
    return _apply_layer(pixels, cube(layers.pp.params), 100, preset_id in ADAPTIVE_IDS, stop)


def _apply_pp(original, stages, raw, initial, strengths, sharpen, preset_id, profile_inputs, balance, signature, report):
    pp = stages.layers.active_pp
    endpoint = partial(_pp_endpoint, original, stages, raw, initial, strengths, sharpen, preset_id,
                       profile_inputs, balance, report)
    # 强度变化只混合两个 PP 端点。品牌 LUT 是非线性的，必须在混合后重新采样。
    key = [signature, pp.version, pp.params.color_key(), balance]
    full = _cached_stage(stages.directory, "pp-full", key, endpoint)
    if pp.strength < 100:
        for rows, band in brand_rows(full, original, pp.strength, cancelled=stages.stop):
            full[rows] = band
    return full


def render(raw, look, mode, folder, external=None, *, stage_cache=None, write_proxy=True,
           luma_strength=None, chroma_strength=None, detail_preset=False, sharpen=None, brand_lut="",
           brand_strength=100, keep_brand_base=False, reuse_base=None, layers=DEFAULT_LAYERS,
           cache_gb=0, priority=None, report=NO_PROGRESS):
    raw = Path(raw).resolve()
    folder = Path(folder)
    report("准备显影")
    # 失效先于写像素，工作进程失败或被取消时不能重新发布上一次的预览。
    (folder / "result.json").unlink(missing_ok=True)
    (folder / "brand-base.npy").unlink(missing_ok=True)
    (folder / "pp-base.npy").unlink(missing_ok=True)
    (folder / "subject.npy").unlink(missing_ok=True)
    stop = partial(cancelled, folder)
    (folder / "partial.npz").unlink(missing_ok=True)
    stages = LookStages(layers, folder, Path(stage_cache) if stage_cache else None, stop)
    if priority and mode == "denoise" and look == NO_LOOK and (not detail_preset or sharpen is not None):
        viewport, amount = priority
        stages.priority = (brand_lut, validate_brand_strength(amount), viewport)
    if cache_gb:
        from image_denoise.stage_cache import PredictionCache
        stages.cache = PredictionCache(cache_gb, cancelled=stop)
    brand_strength = validate_brand_strength(brand_strength)
    if keep_brand_base and (not brand_lut or brand_strength != 100):
        raise ValueError("缓存强度端点需要完整的品牌风格 LUT")
    if mode == "heif" or is_heif(raw):
        if mode != "heif" or not is_heif(raw) or look != AS_SHOT:
            raise ValueError("直接处理 HIF / HEIF 请使用当前成片（--mode heif --look as-shot）")
    elif look == AS_SHOT and mode != "raw":
        raise ValueError("按拍摄时使用机内成片，请选择 RAW 原片作为像素来源")
    brand_label = _lut_name(brand_lut, "品牌风格") if brand_lut else ""
    profile_inputs = {}
    if layers.base_lut == sony_look_profile.PROFILE_KEY:
        sony_look_profile.require_standard(mode, look)
        base_label = sony_look_profile.PROFILE_LABEL
        try:
            profile_inputs = fingerprint(sony_look_profile.profile_paths())
        except OSError as exc:
            raise ValueError("本机缺少 A1M2 的 Adobe Standard v2 或 Adobe Color 配置") from exc
    else:
        base_label = _lut_name(layers.base_lut, "基础色彩配置") if layers.base_lut else ""
    if layers.protect_detail and sharpen is None:
        raise ValueError("智能主体保护需要启用自适应细节增强")
    if sharpen is not None and (not detail_preset or type(sharpen) is not int or not 0 <= sharpen <= 100):
        raise ValueError("自适应锐化需要启用细节增强预设，数值范围为 0–100")
    if detail_preset:
        if mode != "denoise" or look != NO_LOOK:
            raise ValueError("细节增强预设需要使用内置降噪，并选择“无机内外观”")
        if luma_strength is None:
            luma_strength = DETAIL_STRENGTHS[0]
        if chroma_strength is None:
            chroma_strength = DETAIL_STRENGTHS[1]
        if sharpen is None and (luma_strength, chroma_strength) != DETAIL_STRENGTHS:
            raise ValueError("经典细节增强预设需要亮度 60% 和彩噪 98%")
    paths = [raw]
    camera = AsShotSource.for_raw(raw) if look == AS_SHOT and mode == "raw" else None
    if camera and camera.hif:
        paths.append(camera.hif)
    if mode == "external":
        if not external:
            raise ValueError("请选择这张 RAW 的外部降噪成片")
        paths.append(Path(external).resolve())
    if mode == "acr":
        from .sony_look_adobe import sidecars
        paths.extend(sidecars(raw))
    strengths = DenoiseOptions(strength=100 if luma_strength is None else luma_strength,
                               chroma_strength=chroma_strength).strengths()
    denoise = mode == "denoise" and (any(strengths) or (layers.protect_detail and layers.background > 0))
    profile = None
    if denoise:
        from image_denoise.cuda_profile import stage_token
        from image_denoise.models import resolve_model_path
        paths.append(resolve_model_path())
        profile = stage_token()
    initial = fingerprint(paths)
    # 同一照片选用不同的外观表、降噪强度、外部成片或新版 HIF 时均需重算底图。
    preset_id = (ADAPTIVE_ID if sharpen is not None else PRESET_ID) if detail_preset else None
    if sharpen is not None and (strengths != DETAIL_STRENGTHS or layers.protect_detail):
        preset_id = CUSTOM_ID
    stages.mask_context = (look, mode)
    model_inputs = fingerprint(m for m in stages.mask_models() if m)
    settings = [str(raw), initial, look, mode, strengths if mode == "denoise" else None, preset_id, sharpen, profile]
    if layers.needs_mask:
        settings += [model_inputs, layers.protect_detail, layers.refine, layers.background]
    # 模型推理不依赖蒙版或色彩。基础表和品牌表分别只依赖其上游的处理参数。
    stages.raw_settings = tuple(settings)
    if profile_inputs:
        settings.extend((profile_inputs, sony_look_profile.PROFILE_REVISION))
    base_endpoint = (stage_cache, "base-lut", [*settings, layers.base_lut])
    if layers.before_pp() != DEFAULT_LAYERS or layers.needs_mask:
        settings += [layers.before_pp().to_json(), layers.needs_mask, layers.refine]
    pp_signature = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    pp = layers.active_pp
    signature = pp_signature
    if pp:
        settings.append(layers.before_brand().to_json())
        signature = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    cached = _reuse_look_base(reuse_base, signature)
    keep_pp = bool(pp and (stage_cache is not None or keep_brand_base))
    zero = (_reuse_look_base(reuse_base, pp_signature, before_pp=True)
            if keep_pp or cached is None else None)
    if keep_pp and zero is None:
        cached = None
    reuse_pp = bool(pp and cached is not None)
    if cached is None:
        cached = zero
    priority = stages.priority
    balance, wb_note = resolve_balance(raw, mode, look, pp if not reuse_pp else None)
    if balance:
        # 只在第二份预测就绪时显示带配方白平衡的局部图，防止展示错误端点。
        stages.priority = None
    diagnostics = {}
    detail = ""
    if cached is not None:
        report("复用显影缓存")
        pixels, detail, diagnostics = cached
        if diagnostics.get("subject_count"):
            from image_denoise.subject import BirdMask
            try:
                mask = np.load(Path(reuse_base) / "subject.npy", mmap_mode="r", allow_pickle=False)
                if mask.shape != pixels.shape[:2] or mask.dtype != np.uint8:
                    raise ValueError
                # 配方白平衡会在同一张底图上重跑细节增强，沿用原照的焦点与羽毛保护区。
                focus = diagnostics.get("subject_focus")
                features = tuple(tuple(point) for point in diagnostics.get("subject_features", ()))
                stages.mask = BirdMask(mask, diagnostics["subject_count"], diagnostics["subject_note"],
                                       tuple(focus) if focus else None, features)
            except (OSError, ValueError, EOFError):
                raise ValueError("主体蒙版已失效，请重新显影") from None
    elif mode == "heif":
        report("读取 HEIF 成片")
        pixels, detail = selected_heif_pixels(raw)
        diagnostics["as_shot_hif"] = str(raw)
    elif camera:
        report("读取机内成片")
        pixels = camera.pixels()
        detail = camera.label
        if camera.hif:
            diagnostics["as_shot_hif"] = str(camera.hif)
    elif look == NO_LOOK:
        if mode == "acr":
            raise ValueError("ACR 降噪需要选择 RAW 内置的机内外观")
        if profile_inputs:
            stages.base_table = sony_look_profile.build_profile(raw, sony_look_profile.profile_paths())
        pixels = _standard_raw_pixels(raw, strengths if denoise else (0, 0), stage_cache, initial,
                                      sharpen=sharpen, cancelled=stop, stages=stages, report=report)
    elif mode == "acr":
        report("读取 ACR 降噪结果")
        info = catalogue(raw)
        from .sony_look_adobe import denoised_mosaic, read_cache
        cache = read_cache(raw, paths[1:])
        diagnostics["acr_signature"] = cache.signature()
        from .sony_look_transfer import _blocks, MAX_ERROR
        baseline = _blocks(native_pixels(raw, look, info)) / 65535
        mosaic = _cached_stage(stage_cache, "adobe", initial, partial(denoised_mosaic, raw, cache))
        pixels = native_pixels(raw, look, info, mosaic=mosaic, diagnostics=diagnostics)
        error = float(np.abs(_blocks(pixels)/65535 - baseline).mean())
        if error > MAX_ERROR:
            raise ValueError(f"ACR 与同张 RAW 目标显影的平均 RGB 差 {error:.2%}，超过 5%")
        detail = f"{cache.label()}，与同张 RAW 目标显影的平均 RGB 差 {error:.2%}"
    else:
        report("读取 RAW 与机内外观")
        pixels = native_pixels(raw, look, catalogue(raw), denoise=denoise, strengths=strengths,
                               stage_cache=stage_cache, stage_inputs=initial, diagnostics=diagnostics,
                               report=report, stop=stop,
                               **({"prediction_cache": stages.cache} if stages.cache else {}))
    if cached is None and mode == "external":
        from .sony_look_transfer import apply_paired_look
        report("匹配外部降噪成片")
        pixels, detail = apply_paired_look(external, pixels, raw)
    if cached is None and mode == "denoise":
        detail = f"亮度降噪 {strengths[0]}%，彩噪降噪 {strengths[1]}%"
        diagnostics["denoise_strengths"] = strengths
        if detail_preset:
            diagnostics["denoise_detail_preset"] = preset_id
            if sharpen is None:
                report("经典细节增强")
                pixels = apply_detail_preset(pixels, cancelled=partial(cancelled, folder))
                detail += "，经典细节增强（锐化 90，调整明暗）"
            else:
                diagnostics["denoise_sharpen_amount"] = sharpen
                detail += f"，暗部平坦区降噪，自适应锐化 {sharpen}"
    if cached is None:
        if layers.needs_mask:
            if stages.mask is None:
                report("识别主体")
            stages.subject(pixels, initial)
            diagnostics.update(subject_count=stages.mask.count, subject_note=stages.mask.note)
            if stages.mask.count and layers.protect_detail:
                diagnostics["subject_focus"] = stages.mask.focus
                diagnostics["subject_features"] = stages.mask.features
            detail = " · ".join(filter(None, (detail, stages.mask.note)))
        if layers.base_lut:
            report("应用基础色彩")
            pixels = _apply_layer(pixels, stages.base_table or layers.base_lut, layers.base_strength,
                                  preset_id in ADAPTIVE_IDS, stop, endpoint=base_endpoint)
            diagnostics.update(base_lut=layers.base_lut, base_lut_strength=layers.base_strength,
                               base_lut_name=base_label.removeprefix(LOCAL_LABEL_PREFIX))
            detail = " · ".join(filter(None, (detail, f"基础 {base_label} {layers.base_strength}%")))
    pp_record = {}
    if pp:
        if not reuse_pp:
            zero = pixels, detail, diagnostics.copy()
            stages.priority = priority
            report("应用 PP 模拟")
            pixels = _apply_pp(pixels, stages, raw, initial, strengths if denoise else (0, 0), sharpen,
                               preset_id, profile_inputs, balance, pp_signature, report)
            diagnostics.update(pp_id=pp.preset, pp_strength=pp.strength, pp_wb_note=wb_note, pp_balance=balance)
            detail = " · ".join(filter(None, (detail, f"PP 模拟 {pp.label} {pp.strength}%", wb_note)))
        if keep_pp:
            # 跨品牌复用时也保留零端点，供临时对照和下一次 PP 改动使用。
            original, zero_detail, zero_info = zero
            np.save(folder / "pp-base.npy", np.ascontiguousarray(original), allow_pickle=False)
            pp_record = dict(pp_signature=pp_signature, pp_detail=zero_detail, pp_diagnostics=zero_info)
    alpha = stages.mask.alpha if stages.mask else None
    if alpha is not None:
        np.save(folder / "subject.npy", alpha, allow_pickle=False)
    base_detail = detail
    base_diagnostics = diagnostics.copy()
    if layers != DEFAULT_LAYERS:
        diagnostics["look_layers"] = layers.to_json()
    if brand_lut:
        if keep_brand_base:
            np.save(folder / "brand-base.npy", np.ascontiguousarray(pixels), allow_pickle=False)
            diagnostics["brand_base"] = True
        if brand_strength:
            report("应用风格 LUT")
            pixels = _apply_layer(pixels, brand_lut, brand_strength, preset_id in ADAPTIVE_IDS, stop,
                                  layers=layers, alpha=alpha, endpoint=(stage_cache, "brand-lut", [signature, brand_lut]))
        diagnostics["brand_lut"] = brand_lut
        diagnostics["brand_lut_strength"] = brand_strength
        if brand_lut not in BRAND_LUTS and brand_lut not in effect_labels():
            diagnostics["brand_lut_name"] = brand_label.removeprefix(LOCAL_LABEL_PREFIX)
        detail = " · ".join(filter(None, (detail, brand_label)))
    if cancelled(folder):
        raise InterruptedError("已取消显影")
    report("生成全分辨率图像")
    # 竖拍旋转得到负步长视图；连续写盘避免 NumPy 对跨行像素逐个 fwrite。
    pixels = np.ascontiguousarray(pixels)
    np.save(folder / "pixels.npy", pixels, allow_pickle=False)
    height, width = pixels.shape[:2]
    if write_proxy:
        import cv2
        from PIL import Image
        scale = min(1., 1600 / max(height, width))
        size = (max(1, round(width*scale)), max(1, round(height*scale)))
        proxy = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
        Image.fromarray((proxy >> 8).astype(np.uint8)).save(folder / "preview.png")
    manifest = dict(inputs={**initial, **profile_inputs, **model_inputs}, source=str(raw), look=look, mode=mode, detail=detail,
                    base_signature=signature, base_detail=base_detail, base_diagnostics=base_diagnostics,
                    width=width, height=height, **pp_record, **diagnostics)
    verify_result_inputs(manifest, recheck_acr=True)
    (folder / "result.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def output_sidecar(raw, record, width, height, *, fmt="png"):
    from xml.dom import Node, minidom
    from app_common.exif_io.export_xmp import (export_xmp_geometry, read_export_xmp,
                                               _descriptions, _photo_indices, _properties)
    from app_common.photo_edit.storage import BAKED_FIELD, EDIT_FIELD
    from image_denoise.export import CAMERA_RAW, RENDER_FIELDS
    from image_denoise.preview import source_provenance
    payload = export_xmp_geometry(read_export_xmp(raw), source=raw, size=(width, height))
    sony_ns = "https://superbirdtools.local/xmp/superpicky/1.0/"
    fields = {"sony_look_input": record["mode"]}
    preset = record.get("denoise_detail_preset")
    if preset in (*ADAPTIVE_IDS, PREVIOUS_ADAPTIVE_ID, PRESET_ID):
        fields.update(source_provenance(raw))
        if preset in (*ADAPTIVE_IDS, PREVIOUS_ADAPTIVE_ID):
            amount = record["denoise_sharpen_amount"]
            luma, chroma = record["denoise_strengths"]
            recipe = {"preset": preset, "sharpenAmount": amount, "luma": luma, "chroma": chroma}
        else:
            recipe = detail_recipe().to_dict()
            amount = recipe["cameraRaw"]["sharpenAmount"]
        fields.update(denoise_detail_preset=preset, denoise_sharpen_amount=str(amount),
                      denoise_detail_recipe=json.dumps(recipe, ensure_ascii=False))
    elif record["look"] == AS_SHOT:
        fields["sony_look_base"] = "as-shot-embedded-jpeg"
        if record.get("as_shot_hif"):
            fields.update(sony_look_base="as-shot-hif", sony_look_base_file=Path(record["as_shot_hif"]).name)
    elif record["look"] != NO_LOOK:
        fields["sony_creative_look"] = LOOK_LABELS[record["look"]]
    if record["mode"] == "denoise":
        luma, chroma = record["denoise_strengths"]
        fields.update(denoise_luma_strength=str(luma), denoise_chroma_strength=str(chroma))
    if record.get("brand_lut"):
        fields["brand_lut"] = record["brand_lut"]
        fields["brand_lut_strength"] = str(record.get("brand_lut_strength", 100))
        if record.get("brand_lut_name"):
            fields["brand_lut_name"] = record["brand_lut_name"]
    for key in ("look_layers", "base_lut", "base_lut_name", "base_lut_strength", "subject_count", "subject_note"):
        if key in record:
            fields[key] = str(record[key])
    # 仅套用品牌 LUT 的 RAW 也要能从成片恢复。沿用已烘焙快照，打开成片时不会二次调色。
    if (record.get("brand_lut") or record["mode"] == "heif"
            or ("look_layers" in record and LookLayers.read(record["look_layers"]).pp)):
        from .sony_look_xmp import baked_look
        fields[BAKED_FIELD] = baked_look(raw, record, fmt)
    replaced = RENDER_FIELDS | {EDIT_FIELD, *fields}
    with minidom.parseString(payload) as doc:
        _, descriptions = _descriptions(doc)
        photos = [descriptions[i] for i in sorted(_photo_indices(payload, raw))]
        for photo in photos:
            for prop in list(_properties(photo)):
                if prop.namespaceURI == CAMERA_RAW or (prop.namespaceURI == sony_ns and
                        prop.localName in replaced):
                    if prop.nodeType == Node.ATTRIBUTE_NODE:
                        photo.removeAttributeNode(prop)
                    else:
                        photo.removeChild(prop)
        for name, value in fields.items():
            element = doc.createElementNS(sony_ns, "superpicky:" + name)
            element.setAttributeNS("http://www.w3.org/2000/xmlns/", "xmlns:superpicky", sony_ns)
            element.appendChild(doc.createTextNode(value))
            photos[0].appendChild(element)
        return doc.toxml(encoding="utf-8")


def export(folder, destination, *, brand_strength=None, png_8bit=False):
    from app_common.image_export import copy_output_metadata, export_pixels
    folder, destination = Path(folder), Path(destination)
    record = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    verify_result_inputs(record, recheck_acr=True)
    raw = Path(record["source"])
    fmt = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".tif": "tiff",
           ".tiff": "tiff"}.get(destination.suffix.lower())
    if not fmt:
        raise ValueError("请选择 PNG、TIFF 或 JPEG")
    if png_8bit:
        if fmt != "png":
            raise ValueError("PNG 位深选项仅用于 .png 成片")
        fmt = "png8"
    stop = partial(cancelled, folder)
    if brand_strength is not None:
        brand_strength = validate_brand_strength(brand_strength)
    bands = result_rows(folder, record, strength=brand_strength, display=png_8bit, cancelled=stop)
    # 无损成片直接交付已经精确舍入的整数，JPEG 保留原有的归一化输入与缩略图流程。
    dtype = np.float32 if fmt == "jpeg" else (np.uint8 if png_8bit else np.uint16)
    rgb = np.empty((record["height"], record["width"], 3), dtype=dtype)
    for rows, band in bands:
        if fmt == "jpeg":
            np.divide(band, np.float32(65535), out=rgb[rows])
        else:
            rgb[rows] = band
    if record.get("brand_lut") and brand_strength is not None:
        record["brand_lut_strength"] = brand_strength
    if (record["look"] == NO_LOOK and record["mode"] == "denoise"
            and not record.get("denoise_detail_preset") and not record.get("brand_lut") and not record.get("look_layers")):
        from image_denoise.export import _prepare_sidecar
        prepare = partial(_prepare_sidecar, raw, strengths=record["denoise_strengths"])
        metadata_writer = copy_output_metadata
    else:
        def prepare(sidecar, width, height):
            sidecar.write_bytes(output_sidecar(raw, record, width, height, fmt="png8" if png_8bit else fmt))
        metadata_writer = partial(copy_output_metadata, strip_edit_settings=True)
    export_pixels(raw, destination, rgb, None, fmt,
                  prepare_sidecar=prepare, cancelled=stop, validate_source=partial(verify_result_inputs, record, recheck_acr=True),
                  metadata_writer=metadata_writer)


def main(argv=None):
    parser = argparse.ArgumentParser(description="索尼创意外观离线显影")
    parser.add_argument("action", choices=["catalogue", "render", "export", "import-lut", "recommend"])
    parser.add_argument("--raw", type=Path, help="原片路径，heif 模式传入当前 HIF / HEIF 成片")
    parser.add_argument("--look", help="机内表名称，none 用标准底图，as-shot 保留拍摄时成片。指定 PP 时默认 none")
    parser.add_argument("--cube", type=Path, help="导入个人库的 .cube 文件")
    parser.add_argument("--brand-lut", metavar="ID", help="在显影后的 sRGB 图像上应用内置或本地 LUT 的 ID")
    parser.add_argument("--pp", choices=["off", *PRESETS], help="在基础色彩与品牌 LUT 之间应用实验性 PP 模拟")
    parser.add_argument("--pp-strength", type=int, metavar="0..100", help="PP 模拟强度")
    parser.add_argument("--pp-wb", action="store_true", help="在标准 RAW 上使用配方白平衡近似")
    parser.add_argument("--brand-strength", type=int, metavar="0..100", help="品牌风格 LUT 百分比，显影默认 100，导出默认使用已存强度")
    parser.add_argument("--keep-brand-base", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--reuse-base", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--mode", choices=["raw", "denoise", "external", "acr", "heif"], default="raw")
    parser.add_argument("--luma-strength", type=int)
    parser.add_argument("--chroma-strength", type=int)
    parser.add_argument("--detail-preset", action="store_true", help="使用 60%% / 98%% 内置降噪与细节增强配方")
    parser.add_argument("--sharpen", type=int, metavar="0..100", help="与 --detail-preset 合用启用自适应锐化，省略沿用经典配方")
    parser.add_argument("--external", type=Path)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--png-8bit", action="store_true", help="导出与主图相同的 8 位 PNG，默认保留 16 位")
    parser.add_argument("--stage-cache", type=Path, help="复用当前照片外观之前的降噪像素")
    parser.add_argument("--layers", help="基础色彩、PP 模拟、主体保护和风格参数（JSON）")
    parser.add_argument("--cache-gb", type=int, default=0, help="可跨照片复用的模型预测缓存容量，0 为关闭")
    parser.add_argument("--viewport", type=float, nargs=4, help=argparse.SUPPRESS)
    parser.add_argument("--preview-strength", type=int, default=100, help=argparse.SUPPRESS)
    parser.add_argument("--no-proxy", action="store_true", help="主画布从完整成片读取时跳过缩略 PNG")
    parser.add_argument("--progress", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        layers = LookLayers.read(args.layers) if args.layers else DEFAULT_LAYERS
        if args.pp or args.pp_strength is not None or args.pp_wb:
            if args.action != "render":
                raise ValueError("PP 参数仅适用于 render")
            pp = layers.pp
            if args.pp:
                pp = None if args.pp == "off" else PictureProfile.select(args.pp)
            if args.pp_strength is not None or args.pp_wb:
                if not pp:
                    raise ValueError("请先指定 PP 预设")
                pp = replace(pp, strength=args.pp_strength if args.pp_strength is not None else pp.strength,
                             use_wb=args.pp_wb or pp.use_wb)
            layers = replace(layers, pp=pp)
        if args.png_8bit and args.action != "export":
            raise ValueError("仅导出 PNG 时可指定 --png-8bit")
        if args.action == "recommend":
            from app_common.image_pixels import decode_image
            from image_denoise.recommendation import camera_exposure, recommend
            snapshot = fingerprint([args.raw])
            suggestion = recommend(decode_image(args.raw).rgb, *camera_exposure(args.raw))
            verify_inputs(snapshot)
            (args.folder / "recommendation.json").write_text(json.dumps(suggestion), encoding="utf-8")
        elif args.action == "import-lut":
            if args.cube is None:
                raise ValueError("导入 LUT 需要 --cube 文件路径")
            key = import_local_lut(args.cube)
            (args.folder / "lut-id.txt").write_text(key, encoding="utf-8")
        elif args.action == "catalogue":
            info = catalogue_choices(args.raw)
            (args.folder / "catalogue.json").write_text(json.dumps(info), encoding="utf-8")
        elif args.action == "export":
            export(args.folder, args.destination, brand_strength=args.brand_strength, png_8bit=args.png_8bit)
        else:
            if args.look is None and args.mode == "heif":
                args.look = AS_SHOT
            elif args.look is None and layers.pp and args.mode in ("raw", "denoise"):
                args.look = NO_LOOK
            render(args.raw, args.look, args.mode, args.folder, args.external,
                   stage_cache=args.stage_cache, write_proxy=not args.no_proxy,
                   luma_strength=args.luma_strength, chroma_strength=args.chroma_strength,
                   detail_preset=args.detail_preset, sharpen=args.sharpen, brand_lut=args.brand_lut or "",
                   brand_strength=100 if args.brand_strength is None else args.brand_strength,
                   keep_brand_base=args.keep_brand_base, reuse_base=args.reuse_base, cache_gb=args.cache_gb,
                   priority=(args.viewport, args.preview_strength) if args.viewport else None,
                   layers=layers, report=RenderProgress(args.folder) if args.progress else NO_PROGRESS)
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        (args.folder / "error.txt").write_text(message, encoding="utf-8")
        return 1
    return 0
