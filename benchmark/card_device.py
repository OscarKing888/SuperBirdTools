"""只识别已挂载的外置卷。测速只通过普通文件句柄进行，不打开裸设备。"""

from __future__ import annotations

import ctypes
import errno
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys


def _query(*args: str) -> bytes:
    result = subprocess.run(
        args, capture_output=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(f"{args[0]} 查询失败，{result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def _usb_reader(nodes: list, disk: str, parents=()) -> dict:
    """按整盘 BSD 名称找上游设备，避免误选同一集线器上的另一个读卡器。"""
    for node in nodes:
        if any(m.get("bsd_name") == disk for m in node.get("Media", [])):
            return {
                "reader": node.get("_name", "").strip(),
                "reader_vendor": node.get("manufacturer"),
                "reader_vid_pid": " / ".join(
                    str(node.get(k, "")).split(" ")[0] for k in ("vendor_id", "product_id")
                ),
                "reader_version": node.get("bcd_device"),
                "reader_serial": node.get("serial_num"),
                "usb_speed": node.get("device_speed"),
                "usb_port": node.get("location_id", "").split(" / ")[0],
                "usb_path": " > ".join(parents),
            }
        found = _usb_reader(node.get("_items", []), disk, (*parents, node.get("_name", "").strip()))
        if found:
            return found
    return {}


def _mac_volume(root: Path) -> dict:
    def info(path):
        return plistlib.loads(_query("/usr/sbin/diskutil", "info", "-plist", str(path)))

    vol = info(root)
    if vol.get("MountPoint") != str(root) or vol.get("Internal") is not False:
        raise ValueError("请指定已挂载的外置卷根目录")
    disk = info(vol["ParentWholeDisk"])
    if (disk.get("Internal") is not False or disk.get("VirtualOrPhysical") != "Physical"
            or disk.get("DeviceIdentifier") != vol["ParentWholeDisk"] or not disk.get("WholeDisk")):
        raise ValueError("无法确认外置物理磁盘")
    device = {
        "model": disk.get("IORegistryEntryName", "").removesuffix(" Media"),
        "disk": disk["DeviceIdentifier"], "partition": vol["DeviceIdentifier"],
        "capacity_bytes": disk["TotalSize"], "volume_bytes": vol["TotalSize"],
        "sector_bytes": disk["DeviceBlockSize"], "partition_map": disk.get("Content"),
        "bus": disk.get("BusProtocol"), "smart": disk.get("SMARTStatus"),
        "volume_label": vol.get("VolumeName"), "volume_id": vol.get("VolumeUUID"),
        "filesystem": vol.get("FilesystemName"),
        "writable": bool(vol.get("WritableVolume") and disk.get("WritableMedia")),
        "io_mode": "F_NOCACHE", "host": _query("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string").decode().strip(),
    }
    if device["bus"] == "USB":
        tree = json.loads(_query("/usr/sbin/system_profiler", "SPUSBDataType", "-json"))
        device.update(_usb_reader(tree["SPUSBDataType"], device["disk"]))
    return device


def _windows_volume(root: Path) -> dict:
    if not re.fullmatch(r"[a-zA-Z]:\\", str(root)):
        raise ValueError("请指定盘符根目录，例如 E:\\")
    # Windows PowerShell 默认输出编码跟随系统区域设置，显式使用 UTF-8 传递中文卷名。
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$p = Get-Partition -DriveLetter '__DRIVE__'
$d = Get-Disk -Number $p.DiskNumber
$v = Get-Volume -DriveLetter $p.DriveLetter
if ($d.IsBoot -or $d.IsSystem -or $d.IsOffline -or $d.BusType -notin 'USB','SD','MMC') {
    throw 'Expected an external USB, SD or MMC drive'
}
[pscustomobject]@{
    model=$d.FriendlyName; disk=[string]$d.Number; partition=[string]$p.PartitionNumber
    sector_bytes=$d.LogicalSectorSize; physical_sector_bytes=$d.PhysicalSectorSize
    capacity_bytes=$d.Size; volume_bytes=$v.Size; partition_map=[string]$d.PartitionStyle
    volume_label=$v.FileSystemLabel; volume_id=$v.UniqueId; filesystem=$v.FileSystem
    bus=[string]$d.BusType; writable=(-not ($d.IsReadOnly -or $p.IsReadOnly))
    io_mode='FILE_FLAG_NO_BUFFERING'; host=(Get-CimInstance Win32_Processor | Select-Object -First 1).Name
} | ConvertTo-Json -Compress
"""
    return json.loads(_query("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                             script.replace("__DRIVE__", root.drive[0])).decode("utf-8-sig"))


def inspect_volume(root: Path) -> dict:
    if not root.is_dir() or root.is_symlink() or not root.is_mount() or root.resolve() != root:
        raise ValueError("必须提供外置卷根目录的真实绝对路径")
    if sys.platform == "darwin":
        device = _mac_volume(root)
    elif sys.platform == "win32":
        device = _windows_volume(root)
    else:
        raise RuntimeError("支持 macOS 和 Windows 64 位")
    return dict(device, mount=str(root), os=platform.platform(), free_bytes=shutil.disk_usage(root).free)


def _windows_file(path: Path):
    # CreateFileW 的 HANDLE 在 64 位 Windows 上必须使用指针宽度。
    import msvcrt
    from ctypes import wintypes as w

    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    create = lib.CreateFileW
    create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    create.restype = w.HANDLE
    # GENERIC_READ | GENERIC_WRITE，独占 CREATE_NEW，禁止系统文件缓存。
    handle = create(str(path), 0xC0000000, 0, None, 1, 0x20000000, None)
    if handle == w.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        lib.CloseHandle(w.HANDLE(handle))
        path.unlink()
        raise
    return os.fdopen(fd, "r+b", buffering=0)


def create_file(path: Path):
    if sys.platform == "win32":
        return _windows_file(path)
    import fcntl

    file = path.open("x+b", buffering=0)
    try:
        fcntl.fcntl(file, fcntl.F_NOCACHE, 1)
        return file
    except BaseException:
        file.close()
        path.unlink()
        raise


def disable_readahead(file):
    if sys.platform == "darwin":
        import fcntl

        fcntl.fcntl(file, fcntl.F_RDAHEAD, 0)


def sync_file(file) -> str:
    if sys.platform == "darwin":
        import fcntl

        try:
            fcntl.fcntl(file, fcntl.F_FULLFSYNC)
            return "F_FULLFSYNC"
        except OSError as exc:
            if exc.errno not in {errno.EINVAL, errno.ENOTSUP, errno.ENOTTY}:
                raise
    os.fsync(file.fileno())
    return "fsync"
