# 富士 3D LUT 采集

用 X-T5 或 X-M5 在一次 USB 会话中显影同一张数字色卡，按胶片模式分别生成 33³ 的 SDR sRGB 色表。入口在 SuperViewer 的「工具 → 富士 3D LUT 采集…」。也可双击仓库根目录的 `FujiLUT.command`（macOS）或 `FujiLUT.bat`（Windows）。独立窗口无需选中照片。已有调色配方保持原样。

## 租 X-T5 前

- 确认 **X-T5 固件为 4.00 或以上**。富士从这个版本加入 REALA ACE。低版本被识别后，工具会提示缺项，继续处理其余 19 种。工具不会升级固件或写入自定义档位。[X-T5 固件记录](https://www.fujifilm-x.com/global/support/download/firmware/cameras/x-t5/)
- 带好能传输数据的 USB 线和充足电量的电池。预留几 GB 磁盘空间，保存色卡、全尺寸返回 JPEG、色表和校验记录。
- 在面板中选择 X-T5。默认色卡在 `~/Pictures/SuperViewer/FujiLUT/X-T5/SBT00001.RAF`。X-M5 有单独的 `X-M5` 目录。每张卡都要保留旁边的 `capture.json`。预制卡在本机保存，可复制这两个文件到另一台电脑的相应位置。
- 可先选「离线自检」。它通过合成 JPEG 验证采样、色表生成及 SuperViewer RGB16 回读，仅产生 `TEST-ONLY-33.cube`，不写个人库。预制卡、USB 协议和实际成色仍需在租来的机身上验证。

## 连接后一次采完

1. 退出 X RAW STUDIO、照片、图像捕捉等占用机身的应用。在机身的网络/USB 设置中将连接模式设为「USB RAW 转换/备份恢复」，用数据线直连 Mac，开机。[X-T5 官方步骤](https://fujifilm-dsc.com/en/manual/x-t5/connections/raw/) · [X-M5 官方步骤](https://fujifilm-dsc.com/en-int/manual/x-m5/connections/raw/)
2. 点击「检查连接」。工具只读取型号、固件及 USB 功能，识别后切换到对应机型和「USB 批量采集 · 全部 20 种」。核对色卡和保存位置，保留默认的续采和入库勾选，点「开始批量采集」。
3. 工具上传一次色卡，优先显影 REALA ACE。逐一检查全尺寸、sRGB、机型、实际胶片模式、灰阶与色块误差。通过后独立保存并加入个人库。仅在批量采集期间，若触发前对象列表为空，完成后仍仅有本次临时 JPEG，且复读内容与已校验并保存的文件完全相同，才会释放该临时对象。不会清空对象列表，不处理机身原有照片。单项采集不清理临时对象。
4. 还机前在日志末尾确认 **已完成 20/20，个人库已确认 20 种**。按「打开任务目录」可查看原始回传与每次执行的 `batch.json`。如有缺项，保持机型、色卡及保存位置不变，重新连接并再次开始。工具按色卡 SHA-256 分批，复核每份成功报告和色表内容，只补缺失、损坏或失败的模式。已通过的表可重新入库，重复导入相同文件沿用原 ID。要整批重采，请取消勾选「续采」。先前文件保留。
5. 在 SuperViewer 切换照片以刷新个人库，进入「调色 → 外观、PP 与 LUT → 品牌风格 LUT」，选择如「本地 · X-T5 REALA ACE sRGB 33」。若没有自动入库，可用「导入 .cube…」选择单个文件。首次对比建议用 Sony ARW 标准显影，关闭额外校色与 PP，在 0% 与 100% 强度间切换。

### 20 种模式

| 类别 | 模式 | 数量 |
| --- | --- | ---: |
| 彩色 | REALA ACE、PROVIA、Classic Chrome、Classic Neg、ASTIA、Velvia、PRO Neg Hi、PRO Neg Std、Nostalgic Neg、ETERNA、ETERNA Bleach Bypass | 11 |
| ACROS | 标准、黄滤镜 Ye、红滤镜 R、绿滤镜 G | 4 |
| Monochrome | 标准、黄滤镜 Ye、红滤镜 R、绿滤镜 G | 4 |
| 棕褐色 | Sepia | 1 |

滤镜各自独立生成色表。两台机身按相同的模式清单处理，结果以实际机型命名。租 X-T5 得到 X-T5 版本，采集 X-M5 版本需连接 X-M5。[X-M5 规格](https://www.fujifilm-x.com/en-us/products/cameras/x-m5/specifications/) · [X-T5 规格](https://www.fujifilm-x.com/en-us/products/cameras/x-t5/specifications/)

## 预制卡被拒绝或没有色卡

用所借机身自己的 **14 位未压缩、横向正立 3:2、L、无裁切、DR100** RAF 作模板。建议日光白平衡、偏移归零、镜头校正尽量少。可以用已有样本，不用重拍 Sony 场景。压缩和无损压缩 RAF 均不支持。面板中选择机型及「制作 RAF 色卡」，完成后新色卡会自动填入当前窗口。切回批量任务，使用新生成的 RAF。再次打开窗口时，如使用自制卡请选择同一份文件。

制作时只改副本。生成器替换感光区，在能识别的镜头校正表中将畸变、色差与暗角调为中性。原片保持不变。副本仍带有模板的 EXIF、机身标识和内嵌预览，分享前留意隐私。初始缩略图会显示模板照片，实际 RAW 显影后才会看到密集彩色色块。每次制作都会打乱色块排列以发现拿错批次。公开模板可参考 [raw.pixls.us](https://raw.pixls.us/) 的 X-T5 样本 6124 和 X-M5 样本 7747。

## USB 连接或转换失败

先检查连接模式、线缆和后台占用。按「停止」后等待在途传输结束。若旧显影结果仍在或出现超时，断开再连接相机。工具不会抢占其它程序的会话。遇到驱动占用、固件不支持直接访问或无法批量显影时，可走手动路径。

1. 停止 USB 任务，打开富士 [X RAW STUDIO](https://www.fujifilm-x.com/zh-cn/stories/fujifilm-x-raw-studio-features-users-guide/)，连接同型号机身。选择本批次的 `SBT00001.RAF`。
2. 分别选用所需胶片，使用 L 3:2、JPEG 精细、sRGB、DR100、原片白平衡、曝光补偿 0 和白平衡偏移 0。颗粒、色彩增强、蓝色增强、柔肤、镜头优化和动态范围优先关闭。高光、阴影、色彩、黑白色调、清晰度、锐度和降噪归零。保留 EXIF 和 MakerNote。X-T5 成片应为 7728 × 5152，X-M5 为 6240 × 4160。
3. 每种模式保留一份原始 JPEG，放在同一个目录。回到面板，选「批量读取显影 JPEG 文件夹」及同一色卡，工具根据机型和富士标签配对，重复项会列出并跳过。只要单个模式时也可以选「从显影 JPEG 生成 LUT」。回读可离线进行。
4. 如校验失败，检查是否选了缩略图、错误批次、错误模式或开启镜头校正。失败的显影不会发布色表。保留窗口日志、任务目录下的 `response.json` 和 `samples.npz`（如已生成）供排查。

## 如何读结果

- 每份 `*.cube` 有 35,937 个网格点，红轴最快。每次执行创建新目录，成功项含 `report.json`，记录色卡和色表 SHA-256、胶片模式、采集方式和误差。USB 采集另记机身及固件。批次记录按模式保存路径、结果、错误或入库 ID。
- 35,937 个网格点、1,800 个留出色块和 663 个重复灰阶打散在 240 × 160 的网格中。各块中心 7 × 7 取中位数。先检查灰阶顺序和位置偏差，再以 SuperViewer 的 RGB16 三线性插值计算留出色块误差。误差为每块最大通道绝对差，按 0–255 计。中位数、P95、P99 分别不能超过 4、9、17 级。重复灰阶偏差 P95 不能超过 6 级。阈值用于发现操作和采样异常，仍需实机评估。
- 输入校准用模板白平衡、黑电平及 X-Trans 位置写入探针，测量与 Viewer 标准 RAW 解码一致的 LibRaw 线性 sRGB 变换，逆映射色块，再显影回读。此表作用于已显影的 SDR 照片，无法消除不同感光元件在同一光源下的光谱响应差异，无法恢复剪裁高光或复刻依赖周围像素的锐化、降噪和颗粒。

## 源码与命令行

需要共享开发环境、照片编辑原生组件和支持相应机型的 rawpy。USB 模式另需 PyUSB 和 libusb-package，已列在 Viewer 的依赖中。旧环境可在仓库根执行第一行。Windows 64 位用 `.venv\Scripts\python.exe` 替换解释器。

```sh
./.venv/bin/python3 -m pip install -r fuji_lut/requirements.txt
./.venv/bin/python3 -m fuji_lut selftest --model X-T5
./.venv/bin/python3 -m fuji_lut probe
./.venv/bin/python3 -m fuji_lut batch --model X-T5
./.venv/bin/python3 -m fuji_lut batch --model X-M5 --no-install --fresh
./.venv/bin/python3 -m fuji_lut finish-batch --model X-T5 --jpeg-dir "显影目录"
./.venv/bin/python3 -m fuji_lut capture --model X-T5 --film "REALA ACE" --install
./.venv/bin/python3 -m fuji_lut prepare --raf "模板.RAF" --output "采集"
./.venv/bin/python3 -m fuji_lut finish --raf "色卡目录/SBT00001.RAF" --jpeg "显影.JPG" --film "REALA ACE" --install
```

批量命令默认 X-T5、续采和入库，`--no-install` 关闭入库，`--fresh` 忽略旧结果。单项命令沿用 X-M5 默认值，需 `--install` 才会入库。指定 `--raf` 时可从色卡自动识别机型，批量任务需已制作好的色卡。`--output` 指定任务父目录。

## 实现参考

- [FilmKit](https://github.com/eggricesoy/filmkit) 的 USB 会话、D185 参数表及胶片编号，[全尺寸触发讨论](https://github.com/eggricesoy/filmkit/issues/15)和 [X-M5 案例](https://github.com/eggricesoy/filmkit/issues/18)。[fujicli](https://github.com/karaolidis/fujicli/blob/main/crates/fujicore/src/features/render/manager.rs) 的 X-T5 显影流程。[转换参数记录](https://github.com/zgrimz/fujifilm-ptp-reference/blob/main/docs/06-conversion-profile.md)及[编码记录](https://github.com/zgrimz/fujifilm-ptp-reference/blob/main/docs/03-encodings.md)。
- [fuji-look-charts](https://github.com/JackalCOB/fuji-look-charts) 的 RAF 结构与相机回读实验。[RAWmakase](https://github.com/pch/rawmakase/blob/main/docs/lightroom-profiles.md) 的 33³ 数字采样思路。[ExifTool 富士标签](https://exiftool.org/TagNames/FujiFilm.html) 用于区分 JPEG 的 FilmMode、Saturation 与 USB 参数编号。实现不包含这些项目生成的预设或相机固件。
