# Sony PP 模拟 · 实验性

## 试拍对照

在仓库根目录运行 `./.venv/bin/python3 -m SuperViewer.entry`。Windows 64 位使用 `.\.venv\Scripts\python.exe -m SuperViewer.entry`。

1. 选中 Sony ARW，打开 **Camera RAW → 外观与 LUT → Sony PP 模拟**。初始关闭。要排除机内创意外观，点击「改用标准 RAW 显影」。使用内置降噪时选「无机内外观」。若已用标准底图就无需切换。
2. 基础色彩配置选「无」，选择 **REALA ACE A**，保留原照白平衡。试选品牌风格「拍鸟 · 尼康 Standard」45%。也可以关闭品牌，单独查看 PP。两项强度都可独立调整。
3. 点「四图对照」。左上为当前显影底图，右上为仅品牌或个人 LUT，左下为仅 PP，右下为 PP 后叠加 LUT。四图共用上游曝光、降噪、细节、基础校色及同一视野。关闭其中一层时对应的两组画面会相同。四图停在外观导出阶段，后续调色不参与。
4. 滚轮以指针为中心同步缩放，在任一格拖动或按方向键同步平移。点「100%」查看细节，点「适应窗口」复位。可让对照窗保持打开再调面板，完整显影完成时四图更新并保留视野。Esc 退出对照。浏览、缩放和悬停都不会提交编辑、配方或 XMP。
5. 展开「高级参数」微调。改参数后显示「自定义」，仍记住原预设。「恢复预设」恢复菜单值及 100% 强度，保留白平衡开关。取消「启用」可暂时旁路并保留改动。切换其他照片不会自动套用。
6. 用上方「处理配方 → 存为…」保存整套设置以便跨照片使用，选中多张 ARW 后可点「批量应用」。用「保存到 XMP」将设置写入配对 ARW 的同名侧车。下次点「恢复 XMP」，也可「从 XMP 导入…」读取其他原片或成片的显影快照。个人 LUT 仍需在本机库中可用。
7. 「导出外观」或「导出降噪与外观」保存完整尺寸的处理结果。TIFF 和默认 PNG 为 16 位，另可选 8 位 PNG 或 JPEG。如继续在调色页编辑，用「导出调整…」或调色页「导出…」保存合成结果。输出文件与同名 XMP 成对发布，重名自动编号，保留原片。

### 直接打开 HIF

选中 HIF、HEIF 或 HEIC 后，**Camera RAW → 外观与 LUT** 直接使用当前成片。可以选基础校色、Sony PP、品牌或个人 LUT，做四图对照、保存配方、批量应用和全幅导出，无需同名 ARW。支持有可用色彩标记的单幅 SDR RGB 成片，8、10、12 位按满量程展开为 RGB16。PQ / HLG、多图或带透明度的输入会提示不支持。

成片保留拍摄时的白平衡。RAW 降噪、重新选择机内创意外观、配方白平衡及 Adobe Color 近似需要选择 ARW。只包含显影后色表与 PP 的标准 RAW 配方可以导入 HEIF。直接在 HIF 上点「保存到 XMP」只更新同名侧车中的 `sony_look_recipe.heif_recipe`，保留同一侧车内 ARW 的 `recipe`。命令行可用 `--sony-look render --mode heif --raw 照片.HIF --brand-lut bird_n --folder pp-work`。

### 选择底图与白平衡

选择 PP 不会切换来源或清空已有 LUT。机内创意外观、按拍摄时 HIF／内嵌 JPEG、ACR 或外部成片可能已有风格。软件允许主动叠加，效果可能重叠。机内 PP 与创意外观的选择受相机限制。EXIF 中 Off 或标签缺失都不能证明拍摄时未使用 PP。

默认保留原白平衡。勾选「使用配方白平衡」仅在 `raw` 或 `denoise` 且 `look=none` 时生效。通过 [白点换算](../SuperViewer/superviewer/sony_pp_balance.py) 校验 RGBG 相机、拍摄增益与 LibRaw 矩阵。由原照中性响应和目标黑体轨迹色度估算相对倍率，再交给 [RAW 解码器](../app_common/image_pixels.py) 一次性设置 `user_wb`。A 正向每格减 7 mired，B 相反。G 正向每格为绿色增益乘 `exp(0.015)`，M 相反。两轴均支持 0.25 格。色温区间、轴范围和这些系数是模拟器的近似约定。已显影输入没有可信处理前白点时只显示参考数值和原因。

## v1 模型与限制

[五套预设、参数范围与参考实现](../SuperViewer/superviewer/sony_pp.py) 是单一数据源。菜单含义和取值参照 [ILCE-1M2 帮助指南](https://helpguide.sony.net/ilc/2440/v1/zh-cn/contents/0412D_picture_profile.html)。预设采用需求中给出的快照。A 组来源为 Veres Deni Alex《Sony Film Simulation Recipes VII》第 29、23、26 项，B 组来自 [像素工坊](https://www.shephe.com/tutorial/sony-picture-profile-film-simulation-settings/) 第 3.2、3.1 项。尚无配对机内实拍校准，所有曲线和颜色系数均待标定。只覆盖 SDR 的 Still 和 Movie。

| 预设 | 稳定 ID | 伽玛 / 色彩 | 膝点 | 白平衡参考 |
| --- | --- | --- | --- | --- |
| REALA ACE A | `reala_ace_a` | Still / Still | 自动旁路 | 3900 K，A7 |
| PROVIA A | `provia_a` | Still / Still | 75%，+4 | 4000 K，A7，M0.25 |
| ASTIA A | `astia_a` | Movie / Still | 75%，+4 | 4100 K，A7，M0.25 |
| REALA ACE B | `reala_ace_b` | Movie / Movie | 75%，+2 | 5500 K，B1，G1 |
| ASTIA B | `astia_b` | Still / Movie | 75%，+4 | 4000 K，A7，M0.5 |

**细节组仅编辑和保存。** 等级、调整模式、V/H、B/W、限制、Crispening、高亮细节属于空间处理，未写入 3D LUT。A 组为 `0 / Manual / +2 / 3 / 7 / 7 / 4`，B 组为 `−7 / Manual / +2 / 1 / 0 / 7 / 4`。现有「降噪与细节」继续独立控制锐化。

### 影调与颜色

输入为已通过 sRGB 传递函数编码的 SDR RGB16，除以 65535 后在显示域 [0, 1] 用浮点处理，输出仍是相同编码。无需逆变换或再做一次相机伽玛。以下公式按顺序执行，每步使用上一步输出。

- 以 `y = 0.2126R + 0.7152G + 0.0722B` 估计编码亮度。伽玛用 `y += k y(1−y)(2y−1)`，Still 的 k 为 0.16，Movie 为 −0.14。黑位用 `y += 0.036 black y(1−y)⁹`，黑伽玛用 `y += 0.065 bgLevel y(1−y)ⁿ`，Wide、Middle、Narrow 分别取 n 为 3、5、8。
- 膝点 P 以编码亮度百分比计，75% 对应当前显示域的 0.75。令 `d = max(y−P, 0)`，输出 `t = y−d + d/(1 + 0.085(5−slope)d/(1−P))`。膝点处导数连续。Still 自动、手动斜率 +5 或 P ≥ 1 旁路。Movie 自动用 90% 与 +2 作静态近似。
- 对手色平面 `u = R−(G+B)/2`、`v = √3(G−B)/2`，取色度 c 与色相 θ。按红黄绿青蓝品红六个中心，每隔 60° 用 `((1+cos(θ−θᵢ))/2)⁸` 归一化加权得到浓度 D。令 `g = c²/(c²+0.18²)`，调整亮度 `t −= 0.037 D g t(1−t)`。正浓度加深，负浓度减淡。环形权重使红色首尾相接。
- Still 保留色度平面。Movie 使用矩阵 `[[0.94, 0.025], [−0.015, 0.96]]`。相位每格旋转 1.5°，饱和度倍率为 `1 + 0.014 sat`，负向为 `1 + sat/32`。还原色差并减去其加权亮度，除以 `1+0.09c²` 后叠回 t。每通道用 `(1+√(x²+w²)−√((x−1)²+w²))/2` 软限幅，`w² = 0.055² g`。首格 `c ≤ 1/32` 逐通道只走影调曲线，之后以 0.12 宽度平滑过渡到完整变换，保护灰轴。

### 显影与缓存

[显影进程](../SuperViewer/superviewer/sony_look_worker.py) 依次执行原显影与降噪细节、基础色彩、PP、品牌或个人 LUT。调色页沿用完成的显影底图。PP 色表为红轴最快的 33³ 采样，使用[共享三线性插值](../app_common/photo_edit/brand_luts.py)。各层用 [RGB16 强度混合](../SuperViewer/superviewer/sony_look_strength.py) 取整。自适应模式在各完整端点单独执行原有暗部色差保护。

`LookLayers.before_pp()` 标识原照白平衡下的 PP 前底图，`before_brand()` 包含 PP。更换品牌可直接复用 PP 结果。PP 全强度端点独立按上游签名、版本、颜色参数和实际解码增益缓存。改变白平衡需要另一份解码和相应降噪预测。只改 PP 强度重混原照和全强度端点，再计算非线性的品牌 LUT。关闭或 0% 直接沿用旧管线。拖动在主画布临时显示最长边 1100 像素的可见区域，缺少白平衡端点时等待重新显影。正式预览和导出始终读取全分辨率结果。

[处理配方](../SuperViewer/superviewer/sony_look_recipe.py) 的 `layers.pp` 包含预设 ID、模型版本、参数快照、启用、自定义、强度和白平衡开关。无该字段的旧配方按关闭处理。[侧车读写](../SuperViewer/superviewer/sony_look_xmp.py) 通过 `PhotoMetaDataXMP` 保存 `XMP-superpicky:sony_look_recipe`。带 PP 快照的成片移除可执行原片指令，使用 `photo_edit_baked.input.development.look_recipe` 留档，重开不会二次执行。只在用户明确导入时还原显影参数。

## 命令行与复测

以下示例在仓库根目录运行，使用新的工作目录和输出文件名。`--pp-wb` 单独启用白平衡，`--pp off` 关闭 PP，自定义参数可用 `--layers` 传入序列化的 LookLayers。仅 PP 时省略两项品牌参数。

```sh
mkdir pp-work
./.venv/bin/python3 -m SuperViewer.entry --sony-look render --raw benchmark/DSC01182.ARW --mode raw --look none --pp reala_ace_a --pp-strength 100 --brand-lut bird_n --brand-strength 45 --folder pp-work
./.venv/bin/python3 -m SuperViewer.entry --sony-look export --folder pp-work --destination pp-work/对照.tif
./.venv/bin/python3 -m benchmark.bench_sony_pp benchmark/DSC01182.ARW --output pp-report --export
./.venv/bin/python3 -m pytest -q SuperViewer/tests/test_sony_look_*.py app_common/tests/test_image_pixels_balance.py app_common/tests/test_photo_edit_export.py
```

[离线对照工具](../benchmark/bench_sony_pp.py) 接受多张不同名的 ARW。输出四图、REALA ACE A/B 并排图和每张照片的 JSON。计时含显影子进程启动和结果写盘，不含报告缩图、导出或屏幕绘制。首项使用空阶段缓存，其他项复用同一底图。统计按横纵每 8 像素取一点，亮度分位数使用编码亮度。`--export` 额外核对 TIFF 与 RGB16 母片的每个像素及侧车强度。合成测试中的插值误差只衡量 LUT 对浮点模型的逼近精度。
