"""富士 USB RAW 显影会话。整批复用同一上传，不改自定义档位。"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import struct
import time

from .chart import FILMS, MAX_JPEG
from .models import BODIES, model_name

CHUNK = 1024 * 1024
TIMEOUT = 12000
MODE = "请在相机选择 USB RAW 转换/备份恢复，退出 X RAW STUDIO、照片和图像捕捉。"


class CameraError(RuntimeError):
    pass


class Disconnected(CameraError):
    """确认没有设备时才能等待重连。超时或响应异常不能盲目重发。"""


class ChartRejected(CameraError):
    """机身没有接受当前 RAF 模板。"""


class ProfileRejected(CameraError):
    """机身拒绝本组显影参数，尚未触发显影。"""


class ResponseError(CameraError):
    def __init__(self, op, code):
        self.code = code
        super().__init__(f"PTP 操作 0x{op:04X} 失败，响应 0x{code:04X}。{MODE}")


def _removed(exc):
    return exc.errno == errno.ENODEV or getattr(exc, "backend_error_code", None) == -4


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
                if not 12 <= size <= MAX_JPEG + 12 or seq != self.seq:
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
        # PyUSB 的断线/超时也是 OSError，不能作为单项文件读写失败继续显影。
        try:
            return self._request(op, *params, payload=payload)
        except OSError as exc:
            if _removed(exc):
                raise Disconnected("相机已断开，请重新连接原机型。") from exc
            raise CameraError(f"USB 传输中断（0x{op:04X}，{exc}）。{MODE}") from exc

    def _request(self, op, *params, payload):
        self.seq = 0 if op == 0x1002 else self.seq + 1
        self._write(1, op, struct.pack(f"<{len(params)}I", *params))
        if payload is not None:
            self._write(2, op, payload)
        kind, code, data = self._read()
        result = b""
        if kind == 2 and code == op and payload is None:
            result = data
            kind, code, _ = self._read()
        if kind != 3:
            raise CameraError(f"PTP 操作 0x{op:04X} 收到意外数据，请重新连接。")
        if code != 0x2001:
            raise ResponseError(op, code)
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
    model = model_name(model)
    if model not in BODIES or "FUJI" not in make.upper():
        raise CameraError(f"仅支持 {'、'.join(BODIES)}，当前设备为 {make} {model}。")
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
        if not devices:
            raise Disconnected("未检测到富士机身。请用 USB 数据线直连并打开相机。")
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
        if isinstance(exc, OSError) and _removed(exc):
            raise Disconnected("相机已断开，请重新连接原机型。") from exc
        raise CameraError(f"无法访问 USB（{exc}）。{MODE}也可改用手动显影。") from exc


def profile(base, film, model=None):
    """保留机身提供的头部和未识别字段，只改本次显影参数。"""
    if len(base) < 2:
        raise CameraError("未收到有效的显影参数。")
    count, = struct.unpack_from("<H", base)
    start = len(base) - 4 * count
    # 部分机身返回 629 字节并仍报告 29 项。额外末项不应将整张表后移 4 字节。
    if len(base) == 629 and count == 29:
        start = 509
    if not (28 <= count <= 128 and 2 <= start <= 1024):
        raise CameraError(f"无法识别机身显影参数（长度 {len(base)}，字段数 {count}）。")
    out = bytearray(base)
    # JPEG、L 原生比例（GFX 4:3 编号 14，X 系列 3:2 编号 7）、FINE、曝光补偿 0、DR100。
    # 关闭颗粒、色彩增强、柔肤、蓝色增强和镜头优化。沿用原白平衡，偏移归零。
    # 明暗调、颜色、锐度、降噪和清晰度中性，色彩空间 sRGB。
    size = 14 if model and BODIES[model].gfx else 7
    values = {2: 7, 3: size, 4: 2, 5: 0, 6: 100, 7: 0, 8: FILMS[film][0], 9: 1, 10: 1, 11: 1, 12: 0,
              13: 0, 14: 0, 15: 0, 16: 0, 17: 0, 18: 0, 19: 0, 20: 0x2000,
              21: 2, 22: 1, 23: 0, 24: 1, 25: 1, 26: 0, 27: 0}
    for index, value in values.items():
        struct.pack_into("<i", out, start + 4 * index, value)
    return bytes(out)


def _handles(ptp):
    data = ptp.request(0x1007, 0xFFFFFFFF, 0, 0)
    if len(data) < 4 or len(data) != 4 + int.from_bytes(data[:4], "little") * 4:
        raise CameraError("机身回传的对象列表不完整。")
    handles = {entry[0] for entry in struct.iter_unpack("<I", data[4:])}
    if 0 in handles or 0xFFFFFFFF in handles or len(handles) * 4 != len(data) - 4:
        raise CameraError("机身返回了无效或重复的对象编号。")
    return handles


def upload(ptp, raf, progress):
    progress(55, "通过 USB 发送色卡 RAF")
    name = "FUP_FILE.dat\0"
    info = (struct.pack("<IHHI40xB", 0, 0xF802, 0, len(raf), len(name))
            + name.encode("utf-16-le") + bytes(3))
    ptp.request(0x900C, 0, 0, 0, payload=info)
    ptp.request(0x900D, payload=raf)
    try:
        return ptp.request(0x1015, 0xD185)
    except ResponseError as exc:
        if exc.code == 0x2002:
            raise ChartRejected(f"{exc} 机身未返回色卡参数，请用这台机身的未压缩 RAF 重新制卡。") from exc
        raise


def render(ptp, base, film, progress, timeout=60, *, model=None):
    """只读取触发后新增的唯一对象。每种胶片都从同一份初始显影参数派生。"""
    updated = profile(base, film, model)
    progress(68, f"请求机身显影 {film} · DR100 · sRGB（参数块 {len(base)} 字节）")
    try:
        ptp.request(0x1016, 0xD185, payload=updated)
    except ResponseError as exc:
        # 仅跳过明确拒绝参数值的模式。触发后的任何异常都必须先停下。
        if exc.code == 0x201C:
            raise ProfileRejected(f"机身拒绝 {film} 的显影参数（0x201C）") from exc
        raise
    previous = _handles(ptp)
    # 0 返回预览尺寸，1 请求全尺寸成片。
    ptp.request(0x1016, 0xD183, payload=struct.pack("<H", 1))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        progress(75, "等待机身返回 JPEG")
        current = _handles(ptp) - previous
        if len(current) > 1:
            raise CameraError("出现多个新对象，已停止。请只连接一台相机并重新进入 USB RAW 转换。")
        if current:
            handle = current.pop()
            return ptp.request(0x1009, handle), handle if not previous else None
        time.sleep(.35)
    raise CameraError("等待机身显影超时。若刚完成一次转换，请重新连接，或用 X RAW STUDIO 手动显影。")


def convert(ptp, raf, film, progress, timeout=60, *, model=None):
    """单张保持只读回传，不执行批量临时对象清理。"""
    return render(ptp, upload(ptp, raf, progress), film, progress, timeout, model=model)[0]


def release_chart(ptp, handle, jpeg):
    """仅在整批模式且该色卡已通过测量、保存后，释放本次转换的临时 JPEG。"""
    if not handle or handle == 0xFFFFFFFF:
        return
    # 有原有对象、对象列表变化或编号被复用时一律保留。绝不清空对象列表。
    if _handles(ptp) == {handle} and ptp.request(0x1009, handle) == jpeg:
        ptp.request(0x100B, handle)
