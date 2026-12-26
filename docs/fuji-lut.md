# 富士 3D LUT 采集

在 SuperViewer 打开 **「工具 → 富士 3D LUT 采集…」**，默认进入自动采集向导。打开时只检测连接。点一次「开始采集」，向导会识别所连接的机身，有对应色卡时直接使用，缺少时引导你选择或制作色卡。随后逐个切换胶片并校验回图，将 33³ SDR sRGB 色表逐项加入个人库。已有调色配方保持原样。

面板已内置采集流程，无需打开终端或执行脚本。要单独使用工具，仍可双击仓库根目录的 `FujiLUT.command`（macOS）或 `FujiLUT.bat`（Windows）。所有入口调用同一套处理程序。

## 租机前准备

- **X-T50** 自带 REALA ACE 等 20 种模式。只为采集可以租单机身，带机身盖、充满电的 NP-W126S 电池、USB-C 数据线，另备 SD 卡和读卡器，便于临时制卡。记录租借时的设置，结束后恢复。无需转动胶片模拟拨盘，也不需要重拍 Sony 的照片。[X-T50 规格](https://www.fujifilm-x.com/en-us/products/cameras/x-t50/specifications/) · [X-T50 固件记录](https://www.fujifilm-x.com/global/support/download/firmware/cameras/x-t50/)
- **仅 X-T5** 采集 REALA ACE 需要 4.00 或以上固件。低版本被识别后，工具会提示缺项，继续处理其余 19 种。工具不会升级固件或写入自定义档位。[X-T5 固件记录](https://www.fujifilm-x.com/global/support/download/firmware/cameras/x-t5/)
- 预留几 GB 磁盘空间，保存全尺寸 JPEG、色表和校验记录。可提前安装 [FUJIFILM X RAW STUDIO](https://www.fujifilm-x.com/global/support/download/software/x-raw-studio/) 备用。自动采集时请将它完全退出。
- 预制 RAF 只在本机保存。换电脑时，将同一批次的 `SBT00001.RAF` 和 `capture.json` 一起复制到 `~/Pictures/SuperViewer/FujiLUT/<机型>/`。向导和命令行优先使用这对个人文件，其次使用本地构建时带入的色卡。两处都没有时，可[用本机型的未压缩 RAF 制卡](#预制卡被拒绝或没有色卡)。
- X-T50 的可选预制色卡采用 [Photography Blog 第 02 号 RAF 样片](https://www.photographyblog.com/reviews/fujifilm_x_t50_review) 的机身参数，原机记录为手动 DR100、ISO 125、曝光补偿 0、横向 3:2、14 位未压缩。缩略图和内嵌预览也显示本批色块。采集时必须使用机身实际显影的全尺寸 JPEG。详见[色卡来源与校验](../fuji_lut/charts/X-T50/来源.txt)。
- 可先选「离线自检」。它通过合成 JPEG 验证采样、色表生成及 SuperViewer RGB16 回读，仅产生 `TEST-ONLY-33.cube`，不写个人库。预制卡、USB 协议和实际成色仍需在租来的机身上验证。

### 五款可选预制色卡

五份未压缩模板都保留相机原生的手动 DR100 记录。各卡的感光区、内嵌 JPEG 和 160 × 120 缩略图采用该卡自己的色块排列。机身参数来源见表中链接。不要把预览提取出来当作回传成片。

| 机型与参数来源 | 色卡标签 | 感光度 | 位深 | 成片比例 | 显影回传尺寸 |
| --- | --- | ---: | ---: | --- | --- |
| [X-T5](../fuji_lut/charts/X-T5/来源.txt) | 网卡-PX6124 | ISO 125 | 14 位 | 3:2 | 7728 × 5152 |
| [X-M5](../fuji_lut/charts/X-M5/来源.txt) | 网卡-PX7747 | ISO 640 | 14 位 | 3:2 | 6240 × 4160 |
| [X-T50](../fuji_lut/charts/X-T50/来源.txt) | 网卡-PB02 | ISO 125 | 14 位 | 3:2 | 7728 × 5152 |
| [GFX100 II](../fuji_lut/charts/GFX100%20II/来源.txt) | 网卡-PB10 | ISO 80 | 16 位 | 4:3 | 11648 × 8736 |
| [GFX100S II](../fuji_lut/charts/GFX100S%20II/来源.txt) | 网卡-PB23 | ISO 100 | 16 位 | 4:3 | 11648 × 8736 |

两款 GFX 分别采用 Photography Blog 的 [GFX100 II 第 10 号样片](https://www.photographyblog.com/reviews/fujifilm_gfx_100_ii_review)和 [GFX100S II 第 23 号样片](https://www.photographyblog.com/reviews/fujifilm_gfx_100s_ii_review)的机身参数。两台的黑电平和白平衡独立校准，请勿混用色卡。USB 的大尺寸 4:3 编号参照[公开的 GFX 编码记录](https://github.com/zgrimz/fujifilm-ptp-reference/blob/main/docs/03-encodings.md)，尚待这两台机身实测。如自动转换不可用，请用下方的手动显影流程。

## 多组色卡与采集批次

**色卡标签**记录 RAF 模板的来源。网卡-PB02 是 Photography Blog 的第 02 号样片，PX 编号来自 raw.pixls.us。选择自己的未压缩 RAF 时，在「模板来源」选择本机拍摄、网络样片或自备模板。生成器会附上色卡摘要前六位。只有与内置卡摘要完全相同的旧副本会自动补认来源。

**批次 Tag** 区分对这张色卡的多次显影。向导在连接前就会生成时间标签，可改为 1–20 个字符的中文、英文或数字，如「租机A」。识别机身后，「入库名称」显示第一种胶片的完整名称。X-T50 用同一张网卡做两轮测试，会在个人库里看到下面两个独立选项。

- 本地 · X-T50 【租机A · 网卡-PB02】 REALA ACE sRGB 33
- 本地 · X-T50 【租机B · 网卡-PB02】 REALA ACE sRGB 33

点「新批次」可保留当前 RAF，换一个 Tag，并清空上一组回图路径。想补齐上次的模式时，选相同的保存位置，点「历史…」恢复机型对应的批次和色卡。开始后会重新核验完整摘要。历史只记录色卡位置和批次，手动回图目录请按当次任务选择。本机有内置色卡时，也可从历史菜单切回。批次配置存放在保存位置下的「采集批次」目录，删除配置不会删除 LUT。

选择不同 Tag 会分开存储和续采，即使两组显影数值完全相同也可独立选用。关闭「续采」只会重跑当前组，想同时保留两套可辨识的结果请新建批次。已有个人 LUT 的 ID、名称与 XMP 引用保持原样。

## 连接后一次采完

1. 退出 X RAW STUDIO、照片、图像捕捉等占用机身的应用。在机身「网络/USB 设置」中将「USB供电/设置」设为「自动」或「电源关闭/通信开启」，「连接模式」设为「USB RAW转换/备份恢复」。关机，用数据线直连 Mac，再开机。[X-T50 官方步骤](https://fujifilm-dsc.com/zhs/manual/x-t50/connections/raw/) · [X-T5 官方步骤](https://fujifilm-dsc.com/en/manual/x-t5/connections/raw/) · [X-M5 官方步骤](https://fujifilm-dsc.com/en-int/manual/x-m5/connections/raw/)
2. 等待自动识别机型和固件，确认批次 Tag、色卡来源和保存位置，保留默认的续采与入库勾选，点「开始采集」。也可以先点开始再插线，向导会等待相机并自动继续。点「停止」会取消等待。只想检测设备时，直接打开面板等待识别即可。
3. 工具上传一次色卡，优先显影 REALA ACE。逐一检查全尺寸、sRGB、机型、实际胶片模式、灰阶与色块误差。通过后独立保存并加入个人库。仅在批量采集期间，若触发前对象列表为空，完成后仍仅有本次临时 JPEG，且复读内容与已校验并保存的文件完全相同，才会释放该临时对象。不会清空对象列表，不处理机身原有照片。单项采集不清理临时对象。
4. 还机前在「查看结果」确认 **已完成 20/20，个人库已确认 20 种**。低版本固件缺少 REALA ACE，或机身在触发前明确拒绝某组显影参数时，向导会标为「跳过」并继续。跳过、失败与入库数量分开统计。按「打开任务目录」可查看原始回传与每次执行的 `batch.json`。点「补采缺项」保留成功结果。工具按机型、色卡 SHA-256 和 Tag 分批，复核每份成功报告和色表内容，只补缺失、损坏或失败的模式。已通过的表可重新入库，重复导入相同文件沿用原 ID。要整批重采，请取消勾选「续采」。先前文件保留。
5. 在同一窗口完成采集入库后，调色面板会自动刷新，保留当前照片。未勾选入库时，可在「调色 → 风格与 LUT」用「导入 .cube…」添加单个文件。

## 在同一张照片上对比 REALA ACE

1. 打开 Sony ARW 或 HIF，在「调色 → 风格与 LUT → 风格」选择 REALA ACE。首次比较可用标准 RAW 显影，关闭额外校色和 PP，避免其他设置影响判断。
2. 选择「机型」和「批次 Tag」，例如 X-T50 的「租机A · 网卡-PB02」。再选另一批或另一机型，胶片、强度和主图视野保持不变。每款胶片在主列表只列一次。切换机型时会记住上次用过的可用批次。
3. 点「上一组」「下一组」依次切换已采集 REALA ACE 的各组。缺少这款胶片的机型和批次标为「未采集」并跳过。如果改选另一款胶片，而当前批次缺少该款，风格选项会在括号内注明可用的其他批次或机型。
4. 点「同胶片对比」并排看各组缩略图。放大或平移主图，缩略图会跟随同一区域。悬停临时预览，移开恢复，点击才选定。改选「本批胶片」可浏览这批实际入库的胶片。「本地」保留完整个人库，便于改名和删除。

即使个人库为空，也能在以下两组的 20 款同名胶片之间切换。

| 机型 | 批次 Tag | 数据来源 |
| --- | --- | --- |
| X100VI | DR100 实测 · RAWmakase | [机身回读色块](../app_common/photo_edit/fuji_x100vi/SOURCES.md) |
| X-T5 | DR200 拟合 · voronkovsa | [6 张日光 RAW 和各款胶片的机身 JPEG 所拟合的颜色模型](../app_common/photo_edit/fuji_xt5_dr200/SOURCES.md) |

两组的动态范围和采样方法不同，明暗差异也受这些条件影响。租到 X-T5 后，用对应机型的 DR100 色卡采集并填写自己的 Tag。入库后选择 X-T5，在「批次 Tag」中切换个人批次与内置拟合组。其他机型的结果在实际入库后出现。

RAF 色卡只用于采集，不能拿来直接调色。旧版无 Tag 的结果显示为「未标记」。个人库改名不会改变原始采集标题。收藏、配方、XMP 和导出均引用选定的具体 LUT，删除个人表后需重新导入同一文件才能恢复。

### 20 种模式

| 类别 | 模式 | 数量 |
| --- | --- | ---: |
| 彩色 | REALA ACE、PROVIA、Classic Chrome、Classic Neg、ASTIA、Velvia、PRO Neg Hi、PRO Neg Std、Nostalgic Neg、ETERNA、ETERNA Bleach Bypass | 11 |
| ACROS | 标准、黄滤镜 Ye、红滤镜 R、绿滤镜 G | 4 |
| Monochrome | 标准、黄滤镜 Ye、红滤镜 R、绿滤镜 G | 4 |
| 棕褐色 | Sepia | 1 |

滤镜各自独立生成色表。五款机型按相同的模式清单处理，结果以实际机型命名。租 X-T50 得到 X-T50 版本，采集其他机型的版本需连接对应机身。[X-M5 规格](https://www.fujifilm-x.com/en-us/products/cameras/x-m5/specifications/) · [X-T5 规格](https://www.fujifilm-x.com/en-us/products/cameras/x-t5/specifications/)

## 预制卡被拒绝或没有色卡

向导会停在「检查色卡」。可以选已制作的 `SBT00001.RAF`，也可用所借机身自己的 **未压缩、横向正立、L、无裁切、DR100** RAF 作模板。X 系列选 3:2、14 位，两款 GFX 选 4:3、14 或 16 位。建议日光白平衡、偏移归零、镜头校正尽量少。可以用已有样本，不用重拍 Sony 场景。压缩和无损压缩 RAF 均不支持。点击「使用此 RAF 继续」，向导会自动制卡并回到采集。重新打开面板后，可在「历史…」中恢复自制色卡。

若机身拒绝模板，或回传明确显示 DR200 或 DR400，USB 向导会停下并提示重新制卡。只租机身时可在「按钮/拨盘设置」开启「无镜头拍摄」，盖好机身盖，选日光白平衡和 DR100，将「RAW 录制」设为「未压缩」，按一次快门。用读卡器复制 RAF 到电脑，在向导中选它即可。[无镜头拍摄](https://fujifilm-dsc.com/zhs/manual/x-t50/menu_setup/button-dial_setting/) · [选取未压缩 RAW](https://fujifilm-dsc.com/zhs/manual/x-t50/menu_shooting/image_quality_setting/)

用自己的 RAF 制卡时，生成器只修改副本，在副本中替换感光区，将可识别的畸变、色差与暗角校正调为中性。生成器也会重建内嵌预览和缩略图。若模板预览结构不兼容，程序会提示保留原预览。自制卡仍带有原 EXIF 与机身标识，分享前请检查隐私信息。每次制作都会打乱色块排列以发现拿错批次。其他机型的公开模板可参考 [raw.pixls.us](https://raw.pixls.us/) 的 X-T5 样本 6124 和 X-M5 样本 7747。

## USB 连接或转换失败

向导确认机身已断开时，会等待相同机型重连并自动续采，最多自动恢复两次。误接其他机型时会暂停。多次断开、机身忙、出现多个回传对象或显影超时时，先检查电量、连接模式、线缆和后台占用，重新连接后点「重试并继续」。停止或关闭会取消自动跳转，等待在途传输结束。高级操作仍可从顶部任务列表单独选择。

### 手动显影向导

1. 如果驱动占用或机身固件不支持直接访问，按「使用手动显影向导」停止 USB 检测，选择机型、色卡和 JPEG 保存目录，点「开始引导」。显影目录留空时，向导会在本次任务目录建立独立的可写色卡副本，并监看该目录，防止混入上次的回图。按「打开色卡目录」即可找到文件。打开富士 [X RAW STUDIO](https://www.fujifilm-x.com/zh-cn/stories/fujifilm-x-raw-studio-features-users-guide/)，连接同型号机身。选择本批次的 `SBT00001.RAF`。
2. 分别选用所需胶片，使用 L（X 系列 3:2，GFX 4:3）、JPEG 精细、sRGB、DR100、原片白平衡、曝光补偿 0 和白平衡偏移 0。颗粒、色彩增强、蓝色增强、柔肤、镜头优化和动态范围优先关闭。高光、阴影、色彩、黑白色调、清晰度、锐度和降噪归零。保留 EXIF 和 MakerNote。X-T50 和 X-T5 成片应为 7728 × 5152，X-M5 为 6240 × 4160，两款 GFX 为 11648 × 8736。X-M5 模板原有白平衡偏移和色彩增强，手动显影时尤其要检查这两项。
3. 按向导提示切到对应胶片，把全尺寸 JPEG 存入选定目录即可。向导等待文件写完后，按 EXIF 识别、校验并自动跳到下一种。可以乱序保存，保留每种模式一份，重复时按提示移走多余文件。没有对应模式时点「跳过此模式」。中途停止后可继续。已有一整批 JPEG 时也可以选顶部「批量读取显影 JPEG 文件夹」，一次处理目录里已有的文件。单个模式可选「从显影 JPEG 生成 LUT」。回读可离线进行。
4. 如校验失败，检查是否选了缩略图、错误批次、错误模式或开启镜头校正。失败的显影不会发布色表。保留窗口日志、任务目录下的 `response.json` 和 `samples.npz`（如已生成）供排查。

## 如何读结果

- 每份 `*.cube` 有 35,937 个网格点，红轴最快。每次执行创建新目录，成功项含 `report.json`，记录色卡和色表 SHA-256、胶片模式、采集方式和误差。USB 采集另记机身及固件。批次记录按模式保存路径、结果、错误或入库 ID。
- 35,937 个网格点、1,800 个留出色块和 663 个重复灰阶打散在 240 × 160 的网格中。各块中心 7 × 7 取中位数。先检查灰阶顺序和位置偏差，再以 SuperViewer 的 RGB16 三线性插值计算留出色块误差。误差为每块最大通道绝对差，按 0–255 计。中位数、P95、P99 分别不能超过 4、9、17 级。重复灰阶偏差 P95 不能超过 6 级。阈值用于发现操作和采样异常，仍需实机评估。
- 输入校准用模板白平衡、黑电平及 X-Trans 或 Bayer 色阵位置写入探针，测量与 Viewer 标准 RAW 解码一致的 LibRaw 线性 sRGB 变换，逆映射色块，再显影回读。此表作用于已显影的 SDR 照片，无法消除不同感光元件在同一光源下的光谱响应差异，无法恢复剪裁高光或复刻依赖周围像素的锐化、降噪和颗粒。

## 源码与命令行

仓库的 `fuji_lut/charts/<机型>/` 只跟踪 `capture.json` 和 `来源.txt`，Git 忽略该目录下的 RAF。全新检出和 CI 可以直接构建。若在对应目录放入匹配的 `SBT00001.RAF`，macOS 和 Windows 本地构建会将它打入 Viewer，打包前校验机型、布局、SHA-256、手动 DR100 记录、预览与缩略图的色块排列及配套文件。个人目录中的色卡不会被打包。

运行 `SuperViewer --check-fuji-charts --output report.json` 可离线检查内置色卡和 USB 运行库。`charts` 为空表示该构建未带预制 RAF。

需要共享开发环境、照片编辑原生组件和支持相应机型的 rawpy。USB 模式另需 PyUSB 和 libusb-package，已列在 Viewer 的依赖中。旧环境可在仓库根执行第一行。Windows 64 位用 `.venv\Scripts\python.exe` 替换解释器。

```sh
./.venv/bin/python3 -m pip install -r fuji_lut/requirements.txt
./.venv/bin/python3 -m fuji_lut selftest --model X-T5
./.venv/bin/python3 -m fuji_lut probe
./.venv/bin/python3 -m fuji_lut batch --model X-T50 --tag "租机A"
./.venv/bin/python3 -m fuji_lut batch --model X-T5
./.venv/bin/python3 -m fuji_lut batch --model "GFX100 II"
./.venv/bin/python3 -m fuji_lut batch --model "GFX100S II" --tag "中画幅第一组"
./.venv/bin/python3 -m fuji_lut batch --model X-M5 --no-install --fresh
./.venv/bin/python3 -m fuji_lut finish-batch --model X-T5 --jpeg-dir "显影目录"
./.venv/bin/python3 -m fuji_lut capture --model X-T5 --film "REALA ACE" --install
./.venv/bin/python3 -m fuji_lut prepare --raf "模板.RAF" --output "采集" --tag "日光测试" --origin camera
./.venv/bin/python3 -m fuji_lut finish --raf "色卡目录/SBT00001.RAF" --jpeg "显影.JPG" --film "REALA ACE" --install
```

制卡、USB 采集和 JPEG 回读命令均接受 `--tag`。新制卡可用 `--origin camera`、`--origin web` 或 `--origin other` 记录模板来源。省略 Tag 时命令行沿用清单中已有批次或色卡标签，未标记的旧卡保持原命名。

批量命令默认 X-T5、续采和入库，`--no-install` 关闭入库，`--fresh` 忽略旧结果。单项命令沿用 X-M5 默认值，需 `--install` 才会入库。指定 `--raf` 时可从色卡自动识别机型，批量任务需已制作好的色卡。`--output` 指定任务父目录。

## 实现参考

- [FilmKit](https://github.com/eggricesoy/filmkit) 的 USB 会话、D185 参数表及胶片编号，[全尺寸触发讨论](https://github.com/eggricesoy/filmkit/issues/15)和 [X-M5 案例](https://github.com/eggricesoy/filmkit/issues/18)。[fujicli](https://github.com/karaolidis/fujicli/blob/main/crates/fujicore/src/features/render/manager.rs) 的 X-T5 显影流程。[转换参数记录](https://github.com/zgrimz/fujifilm-ptp-reference/blob/main/docs/06-conversion-profile.md)及[编码记录](https://github.com/zgrimz/fujifilm-ptp-reference/blob/main/docs/03-encodings.md)。
- [fuji-look-charts](https://github.com/JackalCOB/fuji-look-charts) 的 RAF 结构与相机回读实验。[RAWmakase](https://github.com/pch/rawmakase/blob/main/docs/lightroom-profiles.md) 的 33³ 数字采样思路。[ExifTool 富士标签](https://exiftool.org/TagNames/FujiFilm.html) 用于区分 JPEG 的 FilmMode、Saturation 与 USB 参数编号。实现不包含这些项目生成的预设或相机固件。
