# SuperViewer 批量 RGB 降噪

SuperViewer 使用本地 NAFNet-SIDD width64 模型对照片进行 RGB 降噪。RAW 会完整显影为 sRGB 后处理，**不是 Bayer 原始域降噪**；不输出 DNG，不修改源照片、原 XMP 或 `report.db`。

## 使用

在列表或缩略图中右键单张/多张照片启动降噪；目录右键的批量降噪菜单可分别处理本目录或包括子目录。菜单直接使用已保存设置。非模态进度窗口显示结果和失败原因，可以停止，并打开已完成照片的输出目录。切换浏览目录不会取消正在处理的批次；关闭程序会取消排队任务并等待运行任务安全结束。

在“设置 → 用户选项 → 批量降噪”中配置：

- 输出到每张照片所在目录下的子目录（默认 `denoised`）、原图同目录、原目录的平级目录（`原目录名_denoised`）、固定目录，或每次弹框选择目录。命名与位置策略复用 `app_common.image_output_paths`，设置与照片编辑分别保存。
- TIFF（默认 16 位，保留透明度），或 JPEG（质量 95、无色度抽样）。有透明度的图片不能输出 JPEG。
- 亮度降噪和彩噪降噪各为 0–100%。较低的亮度强度保留更多明暗细纹，较高的彩噪强度抑制彩色斑点。两项相等时复现原有单强度的输出，两项均为 0 时只显影和转换格式。新安装默认双 100%，旧配置的单强度自动用于两项。
- 设备自动选择 CUDA、MPS 或 CPU；可以强制 CPU。同时处理照片默认 2 张、上限 4 张，还受浏览器池分析配额及可用内存限制。

成片为 `<原主干>_denoised.tif/jpg`，对应同名 `.xmp`；冲突自动追加 `_2` 等编号。比较名称时统一 Unicode 规范化并忽略大小写。目录扫描先固定源文件集合，排除隐藏缓存目录、默认/指定的降噪子目录以及当前固定输出目录，不跟随目录符号链接。目录扫描也跳过已有 `_denoised` 成片；需要再次处理时可显式选择该文件。

打开支持的索尼 ARW 后，在 Camera RAW 的「降噪与细节」中选「SuperViewer 内置降噪」。只看降噪效果时，在「外观与 LUT」中选「无机内外观」，基础色彩配置和品牌风格都选「无」。亮度和彩噪使用与批量降噪相同的普通 sRGB 显影、模型预测和混合。两处都可分别拖动 0%–100% 的滑块，也可用方向键微调或在右侧输入整数。Camera RAW 自动更新主图，关闭「预览降噪」可对照原片，「导出降噪成片」使用选定参数。每个视口的当前照片保留自己的调整，批量设置用于新照片。

在两组上方的「处理配方」中选择「自适应 · 60 / 98 / 40」，即可用亮度 60%、彩噪 98% 和锐化 40 预览和导出。在内置降噪中直接勾选「细节增强」会保留当前双强度。手调时转为自定义，各滑块独立。默认「自适应」对平坦暗部额外降噪，在纹理与轮廓处锐化，保留全局明暗。锐化可调 0–100，初值 40，设为 0 可单看额外的暗部处理。「经典」保留旧版固定双强度、锐化 90 与明暗调整。取消勾选可对照同一强度的纯降噪。

「自适应」在暗部额外检查色彩边缘，只有平坦区域会扩大彩噪采样范围。叠加品牌风格 LUT 时，还会抑制色表在低饱和暗部放大的色斑。每一层强度 0% 保留进入这一层前的底图。全局对比度、白平衡和色彩配置仍由显影和所选 LUT 决定。

默认「PNG · 16 位」或「TIFF · 16 位」适合继续后期。直接交付或对照 8 位照片时，可选「PNG · 8 位」，其像素与主图缩放前的 8 位预览一致。「自适应」会在有颗粒的平坦暗部联合计算红、绿、蓝的舍入方向，减少取整带来的彩点。其他软件把 16 位图转成 8 位时，舍入方法可能不同。

切换方式和锐化量会复用同一张原片的模型预测。成片 XMP 记录实际参数，避免读取成片时再次套用源文件的显影指令。命令行 `--sony-look render` 在仅降噪模式下传入 `--detail-preset --sharpen 40` 使用自适应方案，仅传 `--detail-preset` 保持经典方案。`--sony-look export` 的 PNG 默认为 16 位，加 `--png-8bit` 导出 8 位。

### 在 Camera RAW 处理鸟片

1. 打开索尼 ARW，选「拍鸟标准」从 60% 亮度、98% 彩噪、自适应锐化 40 和背景 90% 开始。「高 ISO 林鸟」适用于更暗的环境。在「降噪与细节」中点击「按照片推荐」会按机型、ISO、平坦区噪声、暗部和纹理占比应用一组可手调的估值。打开照片时不会自动改参数。
2. 「智能主体保护」用本机 YOLO 分割轮廓，在鸟体内保留纹理，背景滑块控制平坦区的亮度降噪。若有本机 CUB-200 关键点模型，可靠的眼喙区域会额外保留亮度细节。「SAM 精修」可改善细小轮廓。「查看蒙版」只在主图标红，不进入导出。缺少 SAM 时沿用 YOLO。无分割模型或未找到鸟时保留全图设置，并在状态中提示。不会自动下载模型。
3. 展开「外观与 LUT」，先在「基础色彩配置」中选校色表，再在「品牌风格 LUT」上试 20%～35%。「高级选项」可单独设置色彩、明暗、保护高光及鸟体原色。「浏览风格」支持按题材或品牌筛选、悬停临时预览、单击选定、收藏。删除个人 LUT 只删除库中的副本。重导同一份文件可恢复配方引用。
4. 在两组下方勾选「对比」切换原片、纯降噪、未叠加两层 LUT、品牌前或已固定成片。左右分割可拖动。按住反斜杠键查看基准，松开还原。先「固定当前」再调参数可对照两套处理。大图标准 RAW 内置降噪会尽量先显示当前可见区，完整成片就绪后再导出。
5. 选择「存为…」保存来源、降噪参数、两层校色、保护选项和格式。选中多张 ARW 后点「批量应用」，或在照片右键菜单选「应用 Camera RAW 配方」。面板上的批量操作使用当前输出目录，留空及右键入口均导出到各自原片目录。批量外部降噪按每张 ARW 查找同名 PNG、TIFF 或 DNG。每张单独保留元数据，失败列出原因，取消保留已完成结果。
6. 默认只在当前照片临时复用结果。使用内置降噪时，在「降噪与细节 → 磁盘缓存」可选 2～100 GB，按最近使用顺序保留全强度降噪预测。它包含照片像素，存放在本机用户状态目录 `Cache/Denoise-v1`。选择「清除」可删除这些缓存，不影响原片或已导出的成片。

本机装有兼容的 Sony ILCE-1M2 Adobe Standard v2 和 Adobe Color 时，A1M2 标准 RAW 与内置仅降噪可以选「本机 Adobe Color（近似）」。选择后会关闭机内外观，切到 FL、按拍摄时、ACR 或外部成片会退出这项校色。它只读取本机匹配版本的配置，按原照白平衡估算，使用 SuperViewer 自身的去马赛克、降噪和影调。其他配置版本仍可导入 sRGB `.cube`。与机内 HIF 直接对照时请选「按拍摄时」，两层均选「无」。

「A1M2 · 拍鸟轻调色」可一次套用 60% 亮度、98% 彩噪、锐化 40、主体保护、背景 90% 和 SAM 精修。以本机 Adobe Color 近似为基础，叠加 32% 的尼康 Standard，色彩 82%、明暗 30%，同时保护高光和主体原色。默认导出 16 位 PNG。使用其他机型或没有匹配配置时可以从「拍鸟标准」开始。

### 查看已有降噪图

两款应用预览工具栏的来源按钮按“默认预览 → 显示 RAW → 显示降噪”循环；右侧箭头展开互斥单选菜单，可直接选择目标来源。菜单勾选与该视口实际模式同步，非 RAW 照片跳过 RAW，A/B 两侧独立记忆本会话选择。“显示降噪”只查找已有成片，缺失或损坏时回退原图并在预览状态中提示。文件查找、XMP 校验及成片解码都在完整预览 worker 中执行；长按仍显示原照片的精确档位缩略图，松键后才升级成片。当前照片的降噪任务完成后，已处于降噪模式的视口自动刷新。

[`preview.py`](../image_denoise/preview.py) 通过成片 XMP 中的源路径、文件大小、修改时间及 RAW 裁切几何验证对应关系，不靠固定输出目录中的同名文件猜测。旧成片仅在源子目录且同名来源无歧义时兼容。GUI 自选输出位置记录在本机用户状态目录的 `denoise_previews.json`（最多 2048 项）；重新打开 Viewer 后仍可查找，索引只提供候选提示，实际成片仍须通过来源校验。源照片及其 XMP 不因新增索引而修改。

支持静态 JPEG、PNG、WebP、8/16 位灰度/RGB TIFF、SDR HEIF，以及 LibRaw/rawpy 支持的 RAW。PSD、动画、多页 TIFF/HEIF、浮点 TIFF、PQ/HLG HDR 图片会报告跳过，不静默取第一帧或压成 SDR。未知或损坏的 ICC 会报告失败。无 ICC 的普通 RGB 图片按 sRGB 解释；HEIF 的 SDR NCLX 信息用于传递函数/色域转换。

## 算法与数据保留

无 Qt 核心在 [`image_denoise`](../image_denoise/)，入口为 `denoise_file()`、`DenoiseOptions`、`DenoiseResult`。RAW 经相机白平衡、全尺寸 16 位线性 sRGB 显影，再按 LibRaw 默认有效画幅裁去传感器填充并应用 sRGB 编码曲线。裁切使用扣除传感器边距、应用显示旋转后的几何，不按黑色像素猜测范围；缺少有效几何时保留完整图像。`image_io.camera_frame_pixels()` 在模型推理前完成裁切，新输出已处于相机画幅，XMP 的 `denoise_camera_crop` 为 `null`，焦点/鸟体不再重复应用 RAW 边距。旧成片的实际像素不会自动重写；需要重新降噪或另存修正版。模型接受 float32 RGB `[0,1]`；不会读取缩略图或 RAW 内嵌 JPEG。普通图片按 ICC 转入 sRGB，高位深 PNG/TIFF 不经过 Pillow 的 8 位 RGB 缓冲区。

模型遵循 [NAFNet 官方 SIDD width64 配置](https://github.com/megvii-research/NAFNet/blob/main/options/test/SIDD/NAFNet-width64.yml)。默认 FP32、512 分块、128 重叠，边界加权融合；整图累加器留在 CPU。内存不足会缩小分块并整张重试，设备失败回退 CPU，日志记录实际设备。NAFNet 包含全局池化，因此分块结果不保证与整图逐像素一致；应结合真实照片检查羽毛与平滑背景，不把测试集分数当成本相机的画质保证。

Apple 芯片的 Mac 在照片至少需要 16 个完整的 512×512 分块时，自动使用 MPSGraph 在 GPU 上执行整个 FP32 网络。Camera RAW 的内置降噪和批量降噪共用这条路径。模型权重、分块位置和边缘融合与 PyTorch 版本相同。小图直接使用 PyTorch。加速库不可用或运行失败时，以相同的分块大小在 PyTorch MPS 上重新处理整张照片。

每张照片通过 `DenoiseAction` 提交到浏览器已有 `WorkKind.ANALYSIS` 低优先级任务池。协调器提交前预留估算内存。CPU 照片可并行推理，同一降噪引擎每次只向 GPU 提交一组分块。解码、颜色处理和编码可在不同照片间并行。CPU 模式需要减少原生运算线程时，可在启动前设置 `OMP_NUM_THREADS=2`、`MKL_NUM_THREADS=2`。

输出使用 `tifffile`/`imagecodecs` 真正写出 16 位数组；8 位原图转成 16 位不会恢复原本不存在的信息。成片图片保存标准拍摄 EXIF 和 sRGB ICC，XMP 只保存在配套同名侧车，不再内嵌到图片。共享 `exif_io.export_xmp.read_export_xmp` 合并只读原图 XMP（含扩展段）与优先侧车，保留自定义 namespace；方向和尺寸按最终像素校正，超大 XMP 不受 JPEG 单段容量限制。源 RAW/TIFF 的像素数据偏移、压缩与位深结构不能拷贝覆盖成片；含原文件偏移的二进制 MakerNotes 也不复制，避免生成无法再次读取的 TIFF/JPEG。

图片和 XMP 先在目标目录的临时子目录完成，再无覆盖发布。写入失败或取消会清理本次未完成输出；如果清理也失败，错误中列出残留路径。ExifTool 写出用有超时的独立进程，不占用浏览器元数据全局读取锁。

## CLI、资源与构建

### Windows NVIDIA 分块校准

CUDA 默认一次处理一块。在 CUDA 版 SuperViewer 所在目录用本机实拍照片做一次校准，Camera RAW 的内置降噪和批量降噪就会自动采用通过验证的批次。把下面的文件名换成照片的实际路径。

```powershell
.\SuperViewer.exe --calibrate-cuda-denoise ".\DSC06231.ARW" ".\DSC06232.ARW" --output ".\CUDA降噪验证.json" | Out-Null
```

源码运行时可把 `.\SuperViewer.exe` 换成 `.\.venv\Scripts\python.exe SuperViewer\entry.py`。加上 `--measure-only` 只输出测量结果。校准保持原来的 FP32 张量、cuDNN 精度、512×512 分块和 128 像素重叠。1、2、4 块分别预热，再同步计时整张照片的推理、传输与融合。报告列出各批次的秒数和 PyTorch 峰值显存。索尼 ARW 同时比较完整降噪 RGB 和最终的 16 位外观成片，支持 FL 的机型使用 FL。

每张样片都至少节省 5% 降噪时间，且与单块基准的平均通道差最多为一个 16 位码值、最大通道差最多为 257 个码值（一个 8 位码值），才采用该批次。两种批次都达标时，选合计用时较短的一种。本机校准记录按显卡、驱动、模型、Torch 和 cuDNN 设置匹配。当前显存不足时选单块。多块在处理中失败时丢弃整图中间结果，并从同尺寸单块 CUDA 重新计算。

### 其他命令

从仓库根目录使用共享 `.venv`。macOS 示例（Windows 使用 `.venv\Scripts\python.exe`）：

```bash
.venv/bin/python3 -m image_denoise /path/to/photos --recursive
.venv/bin/python3 -m image_denoise /path/to/photo.ARW --output-dir /path/to/outputs --format jpeg --strength 80 --device cpu --workers 2
.venv/bin/python3 -m image_denoise /path/to/photo.ARW --luma-strength 60 --chroma-strength 98
.venv/bin/python3 build_tools/download_denoise_model.py --check-only
.venv/bin/python3 SuperViewer/entry.py --check-denoise --device cpu --output /tmp/denoise-check.json
```

固定的原始权重约 443 MiB，来源、revision、大小及 SHA-256 在 [`image_denoise/models.py`](../image_denoise/models.py)。模型只从作者 Hugging Face 源预下载，保存于被 Git 忽略的 `SuperViewer/models/denoise/`；上游代码及完整许可证随源码和包分发。

`init_dev.py` 与 Viewer 构建前步骤准备模型，已校验缓存不重复下载；`--dry-run` 不下载。下载完成后校验大小和哈希再原子替换，截断内容不会成为正式模型。三个 Viewer spec 共用 `collect_viewer_denoise()` 离线校验并收集模型与原生运行库。运行时不访问网络。

模型和新增依赖改变了打包内容，首次集成或正式发布使用 `build_all.sh --clean` / `build_all.bat --clean`。CI 在 macOS arm64、Windows 64 位执行真实包内 `--check-denoise`，校验模型推理、16 位 TIFF 和 ICC 编解码；诊断 JSON 不写用户运行配置。Windows CUDA 与 macOS MPS 仍需对应设备验证。

回归入口：`image_denoise/tests`、`SuperViewer/tests/test_denoise_controller.py`、共享用户选项和浏览器工作池测试，以及原有预览/快切/关闭回归。测试只写临时照片目录；模型测试在本地权重准备好后运行。

共享实现：`app_common.image_pixels` 提供高位深解码，`app_common.image_export` 提供像素编码与安全发布；原 `image_denoise.image_io` 和导出入口保留兼容接口。[Camera RAW / 调色](photo_edit.md) 可将已验证的降噪成片固定为独立编辑底图。
