"""限于 X-M5 的 USB RAW 显影会话，不改自定义档位，不删除机身对象。"""
from __future__ import annotations

from contextlib import contextmanager
import struct
import time

from .chart import FILMS

CHUNK = 1024 * 1024
TIMEOUT = 12000
MODE = "请在相机选择 USB RAW 转换/备份恢复，退出 X RAW STUDIO、照片和图像捕捉。"


class CameraError(RuntimeError):
    pass


class PTP:
    """每次只允许一个事务，校验分段容器的长度、方向、操作码及事务号。"""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.pending = bytearray()
        self.seq = 0

    def _write(self, kind, op, body):
        length = len(body) + 12
        header = struct.pack("<IHHI", length, kind, op, self.seq)
        view = memoryview(body)
        for pos in range(0, length, CHUNK):
            part = header + view[:CHUNK - 12] if pos == 0 else view[pos - 12:pos + CHUNK - 12]
            if self.writer.write(part, timeout=TIMEOUT) != len(part):
                raise CameraError("USB 发出数据不完整，请重新连接。")
        if length % self.writer.wMaxPacketSize == 0:
            self.writer.write(b"", timeout=TIMEOUT)

    def _read(self):
        needed = 12
        empty = 0
        while True:
            if len(self.pending) >= needed:
                size, kind, code, seq = struct.unpack_from("<IHHI", self.pending)
                if not 12 <= size <= 64 * CHUNK or seq != self.seq:
                    self.pending.clear()
                    raise CameraError(f"PTP 回包大小或序号不匹配（{size} 字节，#{seq}）。")
                needed = size
                if len(self.pending) >= size:
                    value = bytes(self.pending[12:size])
                    del self.pending[:size]
                    return kind, code, value
            part = self.reader.read(CHUNK, timeout=TIMEOUT)
            if not len(part):
                empty += 1
                if empty > 2:
                    raise CameraError("USB 返回连续空包。")
            self.pending.extend(part)

    def request(self, op, *params, payload=None):
        self.seq += 1
        self._write(1, op, struct.pack(f"<{len(params)}I", *params))
        if payload is not None:
            self._write(2, op, payload)
        kind, code, data = self._read()
        result = b""
        if kind == 2 and code == op and payload is None:
            result = data
            kind, code, _ = self._read()
        if kind != 3 or code != 0x2001:
            raise CameraError(f"PTP 操作 0x{op:04X} 失败，响应 0x{code:04X}。{MODE}")
        return result


def device_info(block):
    pos = 8

    def string():
        nonlocal pos
        n = block[pos] * 2
        pos += 1
        pos += n
        return block[pos-n:pos].decode("utf-16-le").rstrip("\0 ")

    try:
        string()
        pos += 2
        groups = []
        for _ in range(5):
            n, = struct.unpack_from("<I", block, pos)
            pos += 4
            if n > 4096:
                raise CameraError("PTP 设备描述过长。")
            groups.append(struct.unpack_from(f"<{n}H", block, pos))
            pos += n * 2
        make, model, firmware = string(), string(), string()
    except (IndexError, struct.error, UnicodeError) as exc:
        raise CameraError("无法读取 PTP 设备描述。") from exc
    if model.upper() not in ("X-M5", "FUJIFILM X-M5") or "FUJI" not in make.upper():
        raise CameraError(f"仅支持 X-M5，当前设备为 {make} {model}。")
    missing = ({0x900C, 0x900D} - set(groups[0])) | ({0xD185, 0xD183} - set(groups[2]))
    if missing:
        codes = "、".join(f"0x{code:04X}" for code in sorted(missing))
        raise CameraError(f"{model} 固件 {firmware} 未报告 RAW 转换功能 {codes}。{MODE}也可手动显影。")
    return {"model": model, "firmware": firmware}


@contextmanager
def camera():
    try:
        import libusb_package
        import usb.core
        import usb.util
    except ImportError as exc:
        raise CameraError("缺少 USB 支持，请在共享环境安装 fuji_lut/requirements.txt。") from exc
    try:
        devices = list(libusb_package.find(find_all=True, idVendor=0x04CB))
        if len(devices) != 1:
            raise CameraError(f"找到 {len(devices)} 台富士 USB 设备，请只连接一台并用数据线。{MODE}")
        device, = devices
        try:
            cfg = device.get_active_configuration()
            port = next((p for p in cfg if p.bInterfaceClass == 6), None)
            if port is None:
                raise CameraError(f"没有 PTP 接口。{MODE}")
            endpoints = {usb.util.endpoint_direction(e.bEndpointAddress): e for e in port
                         if usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK}
            if len(endpoints) != 2:
                raise CameraError("PTP 接口没有完整的批量收发端点。")
            usb.util.claim_interface(device, port.bInterfaceNumber)
            ptp = PTP(endpoints[usb.util.ENDPOINT_IN], endpoints[usb.util.ENDPOINT_OUT])
            ptp.request(0x1002, 1)
            try:
                yield ptp, device_info(ptp.request(0x1001))
            finally:
                # 不抢占其它程序的会话。发生断线时保留原错误。
                try:
                    ptp.request(0x1003)
                except (CameraError, usb.core.USBError):
                    pass
        finally:
            usb.util.dispose_resources(device)
    except (usb.core.USBError, usb.core.NoBackendError, NotImplementedError) as exc:
        raise CameraError(f"无法访问 USB（{exc}）。{MODE}也可改用手动显影。") from exc


def profile(base, film):
    """保留机身提供的头部和未识别字段，只改本次显影参数。"""
    if len(base) < 2:
        raise CameraError("未收到有效的显影参数。")
    count, = struct.unpack_from("<H", base)
    start = len(base) - 4 * count
    if not (28 <= count <= 128 and 2 <= start <= 1024):
        raise CameraError(f"无法识别机身显影参数（长度 {len(base)}，字段数 {count}）。")
    out = bytearray(base)
    # DR100，曝光补偿 0，颗粒、色彩增强、柔肤、蓝色增强关，使用原白平衡，
    # 明暗调、颜色、锐度、降噪和清晰度中性，色彩空间 sRGB。
    values = {4: 0, 6: 100, 7: 0, 8: FILMS[film][0], 9: 1, 10: 1, 11: 1, 12: 0,
              13: 0, 14: 0, 15: 0, 16: 0, 17: 0, 18: 0, 19: 0, 20: 0x2000,
              22: 1, 25: 1, 27: 0}
    for index, value in values.items():
        struct.pack_into("<i", out, start + 4 * index, value)
    return bytes(out)


def _handles(ptp):
    data = ptp.request(0x1007, 0xFFFFFFFF, 0, 0)
    if len(data) < 4 or len(data) != 4 + int.from_bytes(data[:4], "little") * 4:
        raise CameraError("机身回传的对象列表不完整。")
    return {entry[0] for entry in struct.iter_unpack("<I", data[4:])}


def convert(ptp, raf, film, progress, timeout=60):
    """只读本次显影新增的唯一对象。无需向卡上写入或清除任何文件。"""
    progress(55, "通过 USB 发送 X-M5 色块 RAF")
    name = "FUP_FILE.dat\0"
    info = (struct.pack("<IHHI40xB", 0, 0xF802, 0, len(raf), len(name))
            + name.encode("utf-16-le") + bytes(3))
    ptp.request(0x900C, 0, 0, 0, payload=info)
    ptp.request(0x900D, payload=raf)
    base = ptp.request(0x1015, 0xD185)
    updated = profile(base, film)
    previous = _handles(ptp)
    progress(68, f"请求机身显影 {film} · DR100 · sRGB（参数块 {len(base)} 字节）")
    ptp.request(0x1016, 0xD185, payload=updated)
    ptp.request(0x1016, 0xD183, payload=bytes(2))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        progress(75, "等待机身返回 JPEG")
        current = _handles(ptp) - previous
        if len(current) > 1:
            raise CameraError("出现多个新对象，已停止。请只连接一台相机并重新进入 USB RAW 转换。")
        if current:
            return ptp.request(0x1009, current.pop())
        time.sleep(.35)
    raise CameraError("等待机身显影超时。若刚完成一次转换，请重新连接，或用 X RAW STUDIO 手动显影。")
