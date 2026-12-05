"""Bundled decoder imports sibling source modules by file name at runtime."""
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata

datas = collect_data_files("sony_arw_decoder", include_py_files=True,
                           includes=["_base/**", "_native/shaders/**"])
datas += copy_metadata("sony-arw-decoder")
binaries = collect_dynamic_libs("sony_arw_decoder")
# The sibling modules are shipped as source, so Analysis cannot see their imports.
hiddenimports = ["numpy", "rawpy", "tifffile", "PIL.Image", "PIL.ImageCms"]
