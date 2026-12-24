# 富士 3D LUT 采集

在 SuperViewer 选「工具 → 富士 3D LUT 采集…」。也可双击根目录的 `FujiLUT.command`（macOS）或 `FujiLUT.bat`（Windows）。窗口与调色页分开，不需要先选照片。USB 操作针对 X-M5，首次使用需实机验证。

## 第一次连接

1. 先选「离线自检」。成功后有一个名为 `TEST-ONLY-33.cube` 的测试表。它只验证 JPEG 采样、生成、解析和 RGB16 渲染，使用程序生成的颜色，不含富士实测数据，不会自动入库。
2. 如果窗口提示已找到预制色卡，直接用它。默认位置为用户主目录下的 `Pictures/SuperViewer/FujiLUT/X-M5/SBT00001.RAF`，旁边需保留 `capture.json`。色卡在本机保存，不随仓库分发。更换电脑时可复制这两个文件。
3. 在 X-M5 的网络/USB 设置中选择「USB RAW 转换/备份恢复」。退出 X RAW STUDIO、照片和图像捕捉等占用机身的应用，使用数据线直连 Mac。点击「检查连接」。检测只读取型号、固件和功能列表。
4. 检测成功后会切换到「USB 采集并生成 LUT」。选 REALA ACE 和预制色卡，保留勾选「校验通过后加入 SuperViewer 个人库」，点击「开始采集」。工具只提交本次显影参数，不写机身自定义档、不删除相机中的对象。
5. 成功后点「打开任务目录」查看色表、回传 JPEG 与报告。在 SuperViewer 切换照片重新读取个人库，进入「调色 → 外观、PP 与 LUT → 品牌风格 LUT」，选「本地 · X-M5 REALA ACE sRGB 33」。也可用该组的「导入 .cube…」选择生成文件。相同文件重复导入复用同一 ID。
6. 第一次对比建议用 Sony ARW 标准显影，关闭机内外观、额外基础校色及 PP。将品牌风格强度在 0% 与 100% 之间切换。后续可自由叠加其它处理。

### 没有现成色卡

选「制作 RAF 色卡」，选择一张 **X-M5 未压缩 14 位、横向 3:2、L、非裁切、DR100** 的 RAF。推荐日光白平衡，偏移归零，无镜头或无几何与暗角校正的镜头。可使用已有的同型号样本，不需要用富士重拍 Sony 的场景。公开样本可参考 [raw.pixls.us](https://raw.pixls.us/) 的 X-M5 未压缩文件 7747。压缩和无损压缩 RAF 均不支持。

生成器仅在副本中替换感光区。原始 EXIF、机身标识、内嵌预览等会随模板保留，分享色卡前留意隐私。照片浏览器和 X RAW STUDIO 的初始缩略图可能显示模板照片，实际 RAW 显影才会看到密集彩色色块。每次制作会更换色块排列，用于发现拿错批次的问题。整套色卡可反复用于不同胶片模拟。

### USB 连接或转换失败

先检查连接模式、线缆和其它应用是否在占用机身。再次采集时如旧显影对象仍在，重新插拔相机。工具不会抢占其它会话或删除旧对象。若固件没有报告预期的 USB 能力，或系统驱动阻止直接访问，请用下面的手动路径。

1. 停止工具内的 USB 任务，打开富士 [X RAW STUDIO](https://www.fujifilm-x.com/zh-cn/stories/fujifilm-x-raw-studio-features-users-guide/)，连接同型号机身。选择这次的 `SBT00001.RAF`，不要选择原始模板。
2. 使用 REALA ACE，L 3:2、JPEG 精细、sRGB、DR100、原片白平衡、曝光补偿 0、白平衡偏移 0。颗粒、色彩增强、蓝色增强、柔肤和动态范围优先关闭。高光、阴影、色彩、清晰度、锐度、降噪归零。保存 6240 × 4160 原始 JPEG，保留 EXIF 和 MakerNote。
3. 回到采集窗口，选「从显影 JPEG 生成 LUT」。选择同一张合成 RAF、回传 JPEG 和实际使用的胶片模式。此步骤可离线进行。若机身拒绝预制色卡，可改用所借机身自己的未压缩 RAF 制作色卡。
4. 若校验失败，检查是否选了缩略图、错误批次、其它胶片、非 sRGB 或开启了镜头校正。失败时不发布色表。排查时可复制窗口日志、查看任务目录下的 `response.json` 与 `samples.npz`（如已生成）。

## 如何读结果

- `*.cube` 为 SDR sRGB 输入、sRGB 输出，33³，红轴最快。可单独保存，勾选入库后由 Viewer 保存原始字节。每次任务新建目录，之前的结果保留。
- `report.json` 记录来源、色卡和结果的 SHA-256、胶片模式、采集方式和误差统计。USB 采集另记机身及固件。自检报告明确标为 `offline-test`。
- 35,937 个网格点与 1,800 个留出色块、663 个重复灰阶打散在 240 × 160 的网格中。各块中心 7 × 7 区域取中位数。先检查灰阶顺序和位置偏差，再由 SuperViewer 的 RGB16 三线性插值计算留出色块误差。报告的误差为每块最大通道绝对差，按 0–255 计。中位数、P95、P99 分别不能超过 4、9、17 级。重复灰阶偏差 P95 不能超过 6 级。这些阈值用于发现误操作和明显异常，仍需实机评估。
- 输入校准用当前模板的白平衡、黑电平及 X-Trans 位置写入探针，测量与 Viewer 标准 RAW 解码一致的 LibRaw 线性 sRGB 变换，逆映射色块，再显影回读。校验按实际色卡的输入与机身输出进行，无法衡量不同相机在同一光源下的光谱响应差异。此表作用于已经显影的 SDR 照片，无法恢复剪裁的高光或复刻依赖周围像素的锐化、降噪和颗粒。没有连接 X-M5 就没有这台机身的实测 LUT。

## 源码与命令行

需要项目共享开发环境、照片编辑原生组件和支持 X-M5 的 rawpy。USB 模式另需 PyUSB 和 libusb-package，已列在 Viewer 的依赖中。旧环境可在仓库根执行第一行。Windows 64 位使用 `.venv\Scripts\python.exe` 替换解释器，路径按本机填写。

```sh
./.venv/bin/python3 -m pip install -r fuji_lut/requirements.txt
./.venv/bin/python3 -m fuji_lut selftest
./.venv/bin/python3 -m fuji_lut probe
./.venv/bin/python3 -m fuji_lut capture --film "REALA ACE" --install
./.venv/bin/python3 -m fuji_lut prepare --raf "模板.RAF" --output "采集"
./.venv/bin/python3 -m fuji_lut finish --raf "色卡目录/SBT00001.RAF" --jpeg "显影.JPG" --film "REALA ACE" --install
```

命令行不加 `--install` 时只保存文件。可通过 `--output` 指定任务父目录。首次用其它模板直接采集也可向 `capture` 传入 `--raf`。

## 实现参考

- [富士 X-M5 的 USB RAW 转换](https://fujifilm-dsc.com/en-int/manual/x-m5/connections/raw/) 与 [X-M5 胶片模拟](https://www.fujifilm-x.com/zh-cn/products/cameras/x-m5/)。富士官方支持同型号机身与原片。合成色卡和第三方 USB 实现仍需在所借固件上测试。
- [FilmKit](https://github.com/eggricesoy/filmkit) 的 USB 会话、D185 参数表及胶片编号。[fuji-look-charts](https://github.com/JackalCOB/fuji-look-charts) 的 RAF 结构、独立验证与相机回读实验。[RAWmakase](https://github.com/pch/rawmakase/blob/main/docs/lightroom-profiles.md) 的 33³ 数字采样思路。[ExifTool 富士标签](https://exiftool.org/TagNames/FujiFilm.html) 用于区分 JPEG 的 FilmMode 与 USB 参数编号。本工具使用自己的输入校准和色表代码，不包含上述项目生成的预设或相机固件。
