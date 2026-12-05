"""通过本机 Photoshop/Camera Raw 读取照片的 Adobe 降噪设置。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

CRS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
AI_AMOUNTS = {"EnhanceDenoiseLumaAmount", "DenoiseAmount"}
CLASSIC_AMOUNTS = {"LuminanceSmoothing", "ColorNoiseReduction"}


def _sidecar(raw, suffix):
    matches = [p for p in raw.parent.iterdir() if p.is_file() and p.stem.casefold() == raw.stem.casefold()
               and p.suffix.lower() == suffix]
    if len(matches) > 1:
        raise ValueError(f"原片旁有多个同名 {suffix}，请确认使用哪套 Adobe 设置")
    return next(iter(matches), None)


def _amounts(xmp):
    if xmp.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Adobe XMP 太大，无法核对降噪设置")
    values = {}
    for node in ET.parse(xmp).iter():
        for name, value in [(node.tag, node.text), *node.attrib.items()]:
            if name.startswith(CRS) and name[len(CRS):] in AI_AMOUNTS | CLASSIC_AMOUNTS:
                try:
                    values[name[len(CRS):]] = float(value)
                except (ValueError, TypeError):
                    pass
    return values


def noise_kind(xmp):
    values = _amounts(xmp)
    return "Adobe AI 降噪" if any(values.get(name, 0) > 0 for name in AI_AMOUNTS) else "Adobe 常规降噪"


def sidecars(raw):
    raw = Path(raw)
    xmp, acr = _sidecar(raw, ".xmp"), _sidecar(raw, ".acr")
    if not xmp:
        raise ValueError("原片旁缺少同名 Adobe XMP。请在 Camera Raw 或 Lightroom 中将设置保存到文件。")
    values = _amounts(xmp)
    if not any(v > 0 for v in values.values()):
        raise ValueError("同名 XMP 中没有启用的 Adobe 降噪设置")
    if any(values.get(name, 0) > 0 for name in AI_AMOUNTS) and not acr:
        raise ValueError("AI 降噪缺少配套的 .acr 缓存，请一并保存，或使用 Adobe 已导出的成片")
    return [xmp, acr] if acr else [xmp]


def _script(raw, output):
    # 路径作为 JSON 字符串传入 JSX，覆盖空格、中文和引号。
    return """
(function () {
    var previous = app.displayDialogs, doc = null;
    try {
        app.displayDialogs = DialogModes.NO;
        var options = new CameraRAWOpenOptions();
        options.settings = CameraRAWSettingsType.SELECTEDIMAGE;
        options.bitsPerChannel = BitsPerChannelType.SIXTEEN;
        options.colorSpace = ColorSpaceType.SRGB;
        doc = app.open(new File(%s), options);
        var save = new TiffSaveOptions();
        save.imageCompression = TIFFEncoding.NONE;
        save.embedColorProfile = true;
        save.layers = false;
        doc.saveAs(new File(%s), save, true, Extension.LOWERCASE);
    } finally {
        try { if (doc) doc.close(SaveOptions.DONOTSAVECHANGES); }
        finally { app.displayDialogs = previous; }
    }
}());
""" % (json.dumps(str(raw)), json.dumps(str(output)))


def _photoshop(script):
    env = os.environ.copy()
    if sys.platform == "darwin":
        program = ('on run argv\nset scriptFile to POSIX file (item 1 of argv)\n'
                   'with timeout of 600 seconds\ntell application id "com.adobe.Photoshop" '
                   'to do javascript scriptFile\nend timeout\nend run')
        cmd = ["osascript", "-e", program, str(script)]
    elif sys.platform == "win32":
        env["SUPERBIRD_SONY_JSX"] = str(script)
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
               "$ErrorActionPreference='Stop'; $ps=New-Object -ComObject Photoshop.Application; "
               "$null=$ps.DoJavaScriptFile($env:SUPERBIRD_SONY_JSX)"]
    else:
        raise ValueError("Adobe 显影需要 macOS 或 Windows 上安装的 Photoshop 和 Camera Raw")
    try:
        proc = subprocess.run(cmd, capture_output=True, env=env, timeout=630,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("无法完成本机 Photoshop 显影。可改选 Adobe 导出的 PNG、TIFF 或 DNG。") from exc
    if proc.returncode:
        reason = proc.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Photoshop 未完成 Camera Raw 显影。{reason[-700:]}")


def _reference_settings(source, dest, ai):
    # 对照副本仅关闭本次要验证的降噪。蒙版等其他设置与缓存保持一致。
    controls = {CRS + name for name in (AI_AMOUNTS if ai else CLASSIC_AMOUNTS)}
    tree = ET.parse(source)
    for node in tree.iter():
        if node.tag in controls:
            node.text = "0"
        for key in list(node.attrib):
            if key in controls:
                node.set(key, "0")
    tree.write(dest, encoding="utf-8", xml_declaration=True)


def _verify_adobe_denoise(processed, reference):
    from app_common.image_pixels import decode_image
    import cv2
    import numpy as np
    a, b = decode_image(processed).rgb, decode_image(reference).rgb
    if a.shape != b.shape:
        raise ValueError("Adobe 降噪与对照图的画幅不同")
    # 在同一曝光的完整分辨率小块上验证实际像素，防止 ACR 忽略侧车后仍导出。
    h, w = a.shape[:2]
    differences, noise_before, noise_after = [], [], []
    for y in np.linspace(0, max(0, h-96), 14, dtype=int):
        for x in np.linspace(0, max(0, w-96), 14, dtype=int):
            before, after = b[y:y+96, x:x+96], a[y:y+96, x:x+96]
            if .025 < before.mean() < .94:
                differences.append(np.mean(np.abs(before-after)))
                noise_before.append(np.mean(np.abs(before-cv2.GaussianBlur(before, (3, 3), .8))))
                noise_after.append(np.mean(np.abs(after-cv2.GaussianBlur(after, (3, 3), .8))))
    if (not differences or np.mean(differences) < 1/65535 or
            np.mean(noise_after) >= np.mean(noise_before)):
        raise ValueError("Camera Raw 返回的像素未能验证降噪生效。请更新 Adobe AI 设置或选择已导出的降噪成片。")


def develop(raw, folder):
    """让 Adobe 只打开私有副本，原片、原始侧车与用户已打开的文档不变。"""
    import tempfile
    raw, folder = Path(raw), Path(folder)
    source_sidecars = sidecars(raw)
    with tempfile.TemporaryDirectory(prefix="adobe-", dir=folder) as temp:
        temp = Path(temp)
        private_raw = temp / raw.name
        shutil.copyfile(raw, private_raw)
        for src in source_sidecars:
            shutil.copyfile(src, private_raw.with_suffix(src.suffix.lower()))
        output = folder / "adobe.tif"
        output.unlink(missing_ok=True)
        script = temp / "render.jsx"
        script.write_text(_script(private_raw, output), encoding="utf-8")
        _photoshop(script)
        if not output.is_file():
            raise RuntimeError("Camera Raw 没有生成可用于外观转换的图像")
        if (folder / "cancel").exists():
            raise InterruptedError("已取消 Adobe 显影")
        # 独立路径避免 Adobe 复用上一次打开文档的已缓存开发设置。
        control = temp / "reference"
        control.mkdir()
        ref_raw = control / raw.name
        shutil.copyfile(raw, ref_raw)
        xmp = source_sidecars[0]
        ai = noise_kind(xmp) == "Adobe AI 降噪"
        _reference_settings(xmp, ref_raw.with_suffix(".xmp"), ai)
        if len(source_sidecars) == 2:
            shutil.copyfile(source_sidecars[1], ref_raw.with_suffix(".acr"))
        ref_tif = control / "reference.tif"
        script.write_text(_script(ref_raw, ref_tif), encoding="utf-8")
        _photoshop(script)
        _verify_adobe_denoise(output, ref_tif)
        return output
