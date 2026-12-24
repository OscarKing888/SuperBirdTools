"""libusb_package 按包内路径加载动态库，让冻结应用不依赖系统安装的 libusb。"""
from PyInstaller.utils.hooks import collect_dynamic_libs

binaries = collect_dynamic_libs("libusb_package")
