# SuperBirdStamp 架构与开发定位

导出版本由 [`export_snapshot.py`](../birdstamp/export_snapshot.py) 在 worker 中固定：完整元数据、模板/显式 provider 输入、XMP 与 revision 共用一次快照，图片和 GIF/video 源帧缓存签名及保存端都消费它。每次新导出重新捕获，JPEG 复用转码仍传递固定 XMP。列表批次由 [`editor_metadata_state.py`](../birdstamp/gui/editor_metadata_state.py) 在入队和应用时校验版本与完整性，源读取失败可继续重试；完整性只决定是否继续补读，已提交的局部编辑及保留字段仍立即显示。

## 元数据 SQLite 首响应与后台同步

两款应用的用户元数据读写统一经共享 `MetadataStore`：内存/SQLite 快照先显示，源文件校验在后台执行；SQLite 事务提交后刷新界面，XMP 同步由持久 outbox 驱动。目录列表、普通信息、标签和完整 EXIF 使用明确完整性的快照，筛选仍只读内存。跨目录、跨应用和退出恢复、文件操作屏障及输出侧车规则见 [元数据服务说明](../../docs/metadata-store.md)，界面状态见 [设计与验证](../../docs/ui-design/metadata-sqlite-first.md)。下文旧解析缓存和历史基准描述的是后台验证层，不能作为 GUI 首响应耗时或待同步编辑持久化的依据。

本文按当前代码说明功能入口、状态归属和数据流。行为约束与验证要求以仓库根目录的 [AGENTS.md](../../AGENTS.md) 和 [AI_CODING_RULES.md](../../ai_rules/AI_CODING_RULES.md) 为准；环境与构建入口见 [仓库 README](../../README.md)。移动模块或改变处理流程时，应同步更新这里的链接和边界说明。

## 1. 启动入口与模块边界

连屏切图由 [`seamless_split.py`](../birdstamp/seamless_split.py) 的 `SplitOptions`、`SplitCanvasStage` 和 `SplitExportStage` 提供独立管线；完整总画布统一采样，再沿整数边界切出 2–20 张等尺寸图片。GUI [`SeamlessSplitEditor`](../birdstamp/gui/editor_seamless_split.py) 与 CLI `split` 使用同一核心，独立于普通图片/GIF/视频阶段与模板裁剪。`SplitPreviewCanvas` 复用裁剪手势，仅在视口绘制分割线/编号。参数、逐图裁剪、显示状态和活动页随工作区保存，后台有界预览与完整源图导出由单个 Qt worker 拥有，真实 `finished` 后才交接。「导出整组」通过 `export_split_batch` 固定全局参数及逐图裁剪框，未调整的照片使用默认居中构图。多照片并行暂存，按原列表顺序分配不重名目录并发布。底栏逐片累计已写好的图片和 XMP，每组都发布成功才报满。只有一张照片时可以并行写切片，两层任务不叠加。原图指纹、原生采样、裁剪、布局和画布尺寸都匹配时，`SplitPreview` 可直接提供整张画布。「导出当前张」只输出当前照片所选切片。每张原图的全部切片使用同一总画布，共用一次 `capture_export_metadata` 快照，经 `save_export_image` 保留原生 EXIF/ICC、校正方向和尺寸，每张生成同名 XMP 侧车且不内嵌 XMP；每张照片完成后发布为新的不重名目录，取消/失败停止后续照片并保留已完成结果，状态显示已完成照片数及结果路径。源图相对输出规则逐照片解析，每次选择目录只询问一次。默认 PNG、每次选择目录，旧工作区显式设置保留。比例解析集中在 `resolve_split_ratio`，`split_dimensions` 负责尺寸联动。普通 `3:5` 保留旧工作区构图；新“小红书全屏（校准）”以 `xhs_fullscreen_calibrated` 保存，`fullscreen_calibration` 保存图片显示区宽高（初始 1280×2164）。按宽度向上取整高度、按高度向下取整宽度，1080 对应 1826；非法草稿或超限输出禁用导出，不静默截断目标尺寸。校准字段切换/折叠保留，新工作区仍默认 3:4。导出核心和 CLI 仍只接收最终宽高；来源、比对方法和实机验证边界见连屏切图设计文档。`PHONE_RESOLUTION_PRESETS` 与 `phone_split_dimensions` 提供 iPhone 14 Pro Max / 16 Pro / 16 Pro Max 短边像素预设，保留所选图片比例及显示区校准值；机型 key 保存在 `resolution_preset`，旧工作区和未知 key 保留最终宽高，手动改尺寸后退出不匹配预设。原生屏幕大小和实际导出尺寸分别显示，来源及平台验证边界见设计文档。固定操作区增加「导出当前张」，仅在逐张预览就绪时启用；CLI `split a.jpg b.jpg ...` 共用批量核心，`--page N` 可只输出各照片指定切片。组件/布局和验证见[连屏切图设计](../../docs/ui-design/birdstamp-seamless-split.md)，回归见 `test_seamless_split.py`、`test_editor_seamless_split.py`。

共享 [`exiftool_path.py`](../../app_common/exif_io/exiftool_path.py) 的 `_probe_exiftool` 仅缓存成功的健康检查；预览任务取消、启动超时或异常不会将工具永久标记为不可用，后续导出重新检查。真实工具缺失时仍停止需要保留原生 EXIF/ICC 的导出。普通图片与连屏导出均完整读取 XMP，并生成图片/XMP 配对结果。回归覆盖 `app_common/tests/test_exiftool_path.py` 及连屏导出的取消后中文 EXIF 往返。

| 入口或模块 | 职责与关键符号 |
| --- | --- |
| [entry.py](../entry.py) | `main` 补齐仓库导入路径，开发环境优先重启到仓库 `.venv`，再进入应用入口。Windows 保留 `pythonw.exe` 无控制台模式，已使用仓库解释器时不重启；目标环境缺少 `pythonw.exe` 时以隐藏控制台方式回退到 `python.exe`。回归见 [test_entry_venv.py](../tests/test_entry_venv.py)。 |
| [main.py](../main.py) | `main` 配置启动日志、处理文件参数和已有实例转发，延迟导入 GUI。 |
| [gui/editor.py](../birdstamp/gui/editor.py) | `launch_gui` 创建应用并安装[套件中文对话框翻译](../../app_qt_language.py)，再创建窗口、FileOpen 处理和单实例接收器。窗口显示后安排启动恢复与文件导入。`closeEvent` 先取消元数据读取、在后台关闭 ExifTool，并等实际线程结束；`aboutToQuit` 停止接收器并再次执行幂等清理。 |
| [cli.py](../birdstamp/cli.py) / [__main__.py](../birdstamp/__main__.py) | Typer 命令 `render`、`inspect`、`inspect-auto-proxy`、`init-config`、`gui`。适合批处理、字段路由诊断和无窗口验证。 |
| [gui/editor_core.py](../birdstamp/gui/editor_core.py) / [decoders/image_decoder.py](../birdstamp/decoders/image_decoder.py) | 裁切、缩放等图像计算与原图/预览解码。部分可复用计算目前仍位于 `gui` 包内，不能仅凭目录名判断是否依赖窗口。 |
| [collage.py](../birdstamp/collage.py) / [gui/editor_collage.py](../birdstamp/gui/editor_collage.py) | 素材并行解码和缩放，按原顺序合成。原生画布使用与导出相同的采样，`CollagePreview` 校验有序源文件指纹、版式和叠加层后复用合成图，临时文件替换目标后才报完成。独立页签持有一个 Qt 协调线程。CLI `collage` 使用同一核心。 |
| [image_pipeline](../birdstamp/image_pipeline/__init__.py) / [export_stage](../birdstamp/export_stage/__init__.py) | 处理阶段、单帧任务、批量预计算、帧缓存及视频编码。 |
| [app_common](../../app_common/__init__.py) | 两应用共用的格式定义、元数据/XMP/report.db、文件列表、预览画布、进程与应用间文件传递能力。 |

当前 CLI `render` 直接组合解码、裁切/缩放和模板叠加，并未通过 `VideoFrameJob` 运行 GUI 导出阶段管线。新增渲染能力时，需要明确是否同步到该命令，不能假设 GUI 改动已自动覆盖 CLI。

应用身份由根 [app_metadata.json](../../app_metadata.json) 经 [load_app_identity](../../app_identity.py) 读取，包入口导出 `APP_INFO` / `__version__`，窗口标题和 Qt 应用名使用同一对象。源码配置保存主次版本，`load_app_identity()` 自动追加 HEAD 前 8 位；打包时所有 spec 经 [prepare_build_metadata](../../build_tools/set_build_version.py) 收集 `build/version/app_metadata.json` 的完整版本，包内无需 Git，且构建不修改源码配置。应用自己的 [about.cfg](../about.cfg) 仅管理 About 内容与图片，共享 [config.py](../../app_common/about_dialog/config.py) 处理覆盖和路径，[AboutDialog](../../app_common/about_dialog/dialog.py) 负责屏幕边界、自适应换行和滚动。只读启动检查 [about_diagnostics.py](../../about_diagnostics.py) 通过 `entry.py --check-about` 调用应用实际配置入口，不构造主窗口或恢复工作区。

Hot-received photos switch the B preview from result view to source/edit view before the import queue starts, including when the photo list is empty. The IPC receiver reports transfer completion before the import callback, so a late transfer event cannot replace the final import status. File > New Workspace (Ctrl+N) reuses the empty workspace restore path and the editor defaults captured before startup workspace restoration; it clears photos, report databases, sequence results and workspace settings, then returns to source/edit view. The previous named workspace is not overwritten by this action.

热接收后的完整元数据经 `BirdStampEditorWindow._queue_photo_list_metadata_batch` 合并到逐路径队列，由窗口持有的定时器按 16 行 / 8 ms 双重预算增量应用（每轮至少一行）。后台读取结束后仍须等 UI 队列排空才恢复排序并完成加载；刷新、清空、关闭取消队列并拒绝旧 worker 结果，worker 交接等实际 `QThread.finished`。列表文件名保留模板 provider 优先级，但使用后台 EXIF/XMP 快照和单行解析缓存，不探测 RAW/HEIF 原图或同步补读侧车。`birdstamp/__init__.py` 在 detector 导入前禁用 Ultralytics 运行时依赖自动安装，避免其全局 PIL hook 遇到不支持的图片后启动 pip。回归见 [test_photo_list_metadata_refresh.py](../tests/test_photo_list_metadata_refresh.py)。

## 2. 编辑器状态与线程归属

处理管线参数分组由 `_sync_pipeline_stage_option_group_order()` 重排：移除布局项时保留控件父对象，禁用组仅隐藏，新建组先加入布局再显示。启动、工作区恢复与阶段启停不得让 `CollapsibleSection` 短暂成为独立顶层窗口（Windows 会显示标题为 `pythonw` 的闪现窗口）。回归 [test_editor_startup_windows.py](../tests/test_editor_startup_windows.py) 在窗口构造前记录 `Show` 事件，并检查重排、启停和恢复期间的窗口归属与参数保留。

主窗口 [BirdStampEditorWindow](../birdstamp/gui/editor.py) 组合六个 mixin：

| 组成 | 主要职责 |
| --- | --- |
| [_BirdStampCropMixin](../birdstamp/gui/editor_crop_calculator.py) | 裁切框、中心和边距等交互计算。 |
| [_BirdStampRendererMixin](../birdstamp/gui/editor_renderer.py) | 设置快照、原图/预览缓存、鸟检测结果和预览绘制。 |
| [_BirdStampExporterMixin](../birdstamp/gui/editor_exporter.py) | 图片/GIF 导出的目标分配、作业调度、进度与错误展示。 |
| [_BirdStampDejitterMixin](../birdstamp/gui/editor_dejitter.py) | 导出组的去抖动标签页、原生编辑/成片 Tab、整组分析签名与快/清晰两级有界成片缓存、共享画布辅助层映射。 |
| [ABPreview](../birdstamp/gui/editor_ab_preview.py) | 独立 A/B 对照：主预览工具栏的分屏图标开关带悬停提示；点击激活侧接收照片列表选择，原图/成片独立切换及可选视野联动；A 保持单 worker 所有权，B 保留原编辑上下文。 |
| [SequenceTransport](../birdstamp/gui/editor_sequence_transport.py) | 原图/成片共用播放条、帧率、循环和缩略图条；A/B 每侧按钮激活本侧。`SourceQuickLoader` 异步准备固定 256 档原图小图，优先读写 Viewer 的逐文件 `.superpicky/thumb_cache/256`，无作用域时回退用户配置目录 `config/cache/source_preview`；内存只保留播放附近的 64 MiB 帧。播放立即开始，缺帧时保持当前画面并优先补读，停播后升级最终帧。每帧节拍不得随列表长度增长：照片路径序列在列表模型结构或路径角色变化时才失效重建，选图逐帧回写的照片信息角色不触发整表重扫；`_source_signature` 复用路径键缓存，仅保留 stat 以反映文件变化。原图播放与长按连续切图（`fast_playback`）期间主预览跳过模板叠加排版，首帧、松键与停播后的画面仍完整渲染，停播时若当前画面缺叠加则补画一次。普通编辑页方向键首次按下执行正常选图策略，长按由精确定时器驱动，物理松键提交最终清晰预览。 |
| [_BirdStampReferenceTrackingMixin](../birdstamp/gui/editor_reference_tracking.py) | 多参考区预处理、结果签名与失效、切图跟踪预览及工作线程所有权。 |
| [_BirdStampDejitterRelayMixin](../birdstamp/gui/editor_dejitter_relay.py) | 去抖动接力追踪：接力参考图状态、按列表位置把每张照片归属原参考图或接力参考图（定义），供选区编辑、手动修正、诊断框与推荐选区共用；选区组状态、清除/移除接力与接力链列表均按当前照片所属定义显示和操作。 |
| [_BirdStampWorkspaceMixin](../birdstamp/gui/editor_workspace.py) | 工作区序列化、增量恢复、自动保存、文件菜单最近工作区记录及恢复期间的保存门控。最近列表保存在用户目录的 `editor_export_state.json`，只记录成功加载或手动保存的工作区；自动保存不进入列表。 |

窗口保存显式状态：`current_path` 指向源文件；`current_source_image` 可为受限尺寸的预览解码结果，完整尺寸另存于 `current_source_full_size`；原始元数据、模板上下文和 `PhotoInfo` 分别保存在当前照片状态中。`photo_render_overrides` 保存逐图设置，全局导出设置另行合并。不要用预览 JPEG 的路径或像素尺寸替代原图的元数据、裁切坐标或导出输入。

[PhotoListWidget](../birdstamp/gui/editor_photo_list.py) 是共享 `FileListPanel` 的编辑器适配层，内部保留 `QTreeWidget` 和既有列表 API。它未开启 SuperViewer 的应用定时器连续播放行为。普通编辑页由 `SequenceTransport.eventFilter` 接管照片列表左右键及播放列表方向键，按当前照片顺序切换；照片列表首次上下键仍沿用原生选择。长按复用 BirdStamp 的缓存预览节拍，首尾边界松键后可立即反向切换，回归见 [test_sequence_preview_keys.py](../tests/test_sequence_preview_keys.py)。导入发现结果通过队列和定时器分批加入 UI，避免一次插入大量行。

共享鸟名复制粘贴由 [`bird_species_copy`](../../app_common/bird_species_copy.py) 生成中英文名、拼音、稀有度、保护等级和拍摄地点快照，经 `PhotoMetaDataXMP` 一次写入各目标侧车；源照片缺失的关联字段清除目标旧值，不更改原图、报告或照片评分。字段映射与验证见 [Viewer 鸟名拼音](../../SuperViewer/docs/ARCHITECTURE.md#鸟名拼音)。

照片列表的“上移 / 下移”工具按钮支持连续和不连续多选；[photo_order.moved_photo_rows](../birdstamp/photo_order.py) 计算一步移动，保持所选照片相对顺序并在首尾停止。`PhotoListWidget.move_selected` 将当前可见顺序更新到独立的 `PHOTO_LIST_SEQUENCE_ROLE` 排序键，切回顺序升序，保留当前照片和多选状态；显示编号仍由起始编号派生。工作区沿用既有 `photos[].sequence` 与排序状态保存/恢复，新导入照片接在末尾；点击其他表头可重新按该列排序。`BirdStampEditorWindow._on_photo_manual_order_changed` 使依赖顺序的参考区跟踪及成片缓存失效，更新播放条并安排自动保存。此操作属于编辑器会话交互，不新增 CLI 参数；回归见 [test_editor_photo_list_sort.py](../tests/test_editor_photo_list_sort.py) 和 [test_photo_start_number.py](../tests/test_photo_start_number.py)。

| 后台工作 | 所有者、接收与结束条件 |
| --- | --- |
| [editor.py](../birdstamp/gui/editor.py) 的 `_PhotoInputDiscoveryWorker` | 窗口保存活动和待结束 worker 引用。`finished_discovery` 仅表示业务结果完成；直到真实 `QThread.finished` 才移除待结束引用。停止或等待超时均不能提前释放线程。已退出活动集合的旧结果不再导入列表。 |
| [EditorPreviewDecodeWorker](../birdstamp/gui/editor_preview_decode_worker.py) / [editor_shared_thumb_cache.py](../birdstamp/gui/editor_shared_thumb_cache.py) | 单个活动 Qt 协调线程 + 最新待处理请求，直到真实 `finished` 才交接；普通编辑和 A/B 原图预览均向有界 `BrowserWorkPool` 提交 `EditorPreviewAction`。选图优先显示内存中的 256 档小图，有小图时等待选择稳定再升级。清晰缓存未命中时在后台解码原生尺寸；普通图片可先在后台生成小图，RAW 和 HEIF 缺少小图时直接后台读取清晰预览。缓存适配层复用 `app_common` 的作用域、命名、有效性及原子写入规则，也读取 Viewer 本地 256 缓存；从源文件所在目录向上最多 6 层复用最近的 `.superpicky`，不要求 `report.db`，不受距卷根深度限制。缺失时自动在照片目录创建，不弹框、不创建数据库；创建失败记录日志并在本窗口会话避免重复尝试，创建或共享写入失败均回退 BirdStamp 本地缓存。两级结果均校验 token/路径/关闭状态。关闭时取消任务并等待池线程真实退出。 |
| [EditorPhotoListMetadataLoader](../birdstamp/gui/editor_photo_metadata_loader.py) | 分块调用 `extract_many_with_xmp_priority` 读取完整 EXIF/XMP 快照，供列表、模板预览与导出复用；不能用限定标签的浏览器缓存代替完整读取。窗口增量应用列表和当前照片数据；停止使用协作中断。 |
| [EditorSequencePreviewWorker](../birdstamp/gui/editor_sequence_preview_worker.py) | 使用共享 RenderJobSeed 在后台准备原图跟踪与公共裁切，按需通过独立去抖动管线生成成片；单个 Qt 协调线程拥有有界分析 action 池，切图合并为最新请求，取消后拒绝迟到结果且等待真实 finished。 |
| [BirdDetectWorker](../birdstamp/gui/bird_detect_worker.py) | 接收独立图像副本，在后台识别并在结束时关闭副本；渲染 mixin 按源图签名接收结果。 |
| [EditorReferenceTrackingWorker](../birdstamp/gui/editor_reference_tracking_worker.py) | 不可变参考区/路径快照，后台逐帧解码匹配，逐区结果只含坐标与签名；token/worker 身份拒绝过期结果。取消和关闭保留线程到真实 `finished`，期间不启动替代线程。 |
| [VideoExportWorker](../birdstamp/gui/editor_video_panel.py) | 窗口持有线程。图片、GIF 和视频经 `_iter_export_job_seeds` 读取编辑器状态，`_build_export_render_jobs` 交接作业和已核验像素。视频 worker 在导出核心固定完整元数据并在退出时释放作业像素。保留只传 seeds 的调用接口。 |

列表点击由 `_begin_photo_selection` 立即切换编辑目标，只应用一次逐图设置；不重写列表行、不重新排序。后台像素升级沿用最新设置和元数据，裁切拖动中延后替换像素，避免坐标系突变。已解码预览使用 128 MiB / 32 项上限的 LRU（像素按 4 字节计量），超预算的原生大图仅由当前视口持有，淘汰时同步移除原尺寸缓存；原图导出缓存保持独立。

裁剪框像素标注与分辨率吸附由 [crop_resolution.py](../birdstamp/crop_resolution.py) 的 `CropPixelContext`、`resolution_targets` 和 `choose_snap_target` 计算。主编辑器与模板预览向画布传入原图尺寸、实际预览尺寸及预览补边；标注复用导出的裁剪计划/取整，表示包含补边、后续缩放和模板扩展之前的裁剪像素。候选框先在原图坐标中落到整数边界，再转换到预览归一化坐标；角点固定对角，边中点固定对边并垂直居中，锚点取整最多偏移半个原图像素。工作区仍保存现有 `crop_box`，无需迁移。

`editor_options.json.crop_resolution_snap` 配置短边档位（默认 480p/480、720p/720、1080p/1080、1440p/1440、4K/2160）和进入/脱离距离（10/16 个逻辑像素）。长边按当前比例取整；自由模式取本次拖动起始比例。拖动裁剪手柄时立即预览最近一档，接近时吸附，整框平移不吸附；候选必须符合原有最小尺寸及可见重叠限制，允许补边。松开鼠标、失焦、切图和退出模式时清理参考线等临时状态并保持当前框，保留一次最终提交。

参考框、标签与吸附共用 `tiers` 配置中的 `label` / `short_edge`，不以 4K 为上限；例如 `{"label": "6K+", "short_edge": 3456}` 在 3:2 比例下生成 5184×3456 框。`load_crop_resolution_snap_options` 在画布创建和每次开始拖动裁剪手柄时通过 `resolve_bundled_path("config", "editor_options.json")` 重新读取，绕过其他编辑选项的启动缓存；增删或重命名档位下次拖动手柄即生效。一次拖动沿用同一快照，不在逐帧移动/绘制中读文件。文件缺失或 JSON 暂未保存完整时记录诊断并沿用上次有效配置。配置仍仅显示最近一个参考框。

[crop_resolution_overlay.py](../birdstamp/gui/crop_resolution_overlay.py) 的 `CropResolutionOverlayMixin` 管理拖动、滞回和标签；`EditorPreviewCanvas.paintEvent` 在正常绘制后添加界面提示，尺寸标签与青色虚线不进入叠加导出。无可靠原图尺寸时停用此提示和吸附，去抖动成片视图不复用普通裁剪上下文。核心几何不依赖 Qt，可由非 GUI 调用；本次没有新增 CLI 开关，因为指针吸附是编辑交互，CLI 沿用保存后的裁剪框。回归见 [test_crop_resolution.py](../tests/test_crop_resolution.py)，覆盖八个手柄、补边、真实导出、工作区往返、缩放/高 DPI、退出清理及导出隔离；[test_crop_coordinate_regressions.py](../tests/test_crop_coordinate_regressions.py) 同时验证主编辑器与模板预览的尺寸接线。

`render_preview` 的鸟体中心及缺失焦点回退通过后台识别计算，结果到达后重算裁切与文字；中间缩略图不参与检测，手动裁切框不会被覆盖。导出仍使用完整裁切管线。预览模板通过 `template_context.preview_photo_info` 消费已合并 XMP 的元数据快照，字段缺失时等待后台元数据刷新，不在 GUI 抢占 ExifTool 或打开原图探测。字段解析按优先级命中即返回，同次预览复用 provider context；导出和模板管理器保留完整读取规则。

A/B 的布局与显隐约定见 [A/B 预览工具栏布局](ux/AB_PREVIEW_LAYOUT.md)。[editor_preview_viewport.py](../birdstamp/gui/editor_preview_viewport.py) 的 `PreviewViewportPanel` 将 A/B 标识、当前文件名、原图/成片/焦点居中/适应/缩放合并为一行工具栏；单视口隐藏 B 标识。画布外围用蓝色边框区分激活侧，底部保留状态栏；移除文件下拉框和钉住功能。`align_viewport_rows` 按 Qt 字体和样式同步两侧行高。面板点击和焦点激活由 [ABPreview](../birdstamp/gui/editor_ab_preview.py) 记录，编辑器选图入口先将 A 的选择交给独立加载器，其余沿用 B 的原编辑上下文；程序恢复 B 原图显式指定目标，避免被激活侧拦截。播放条和方向键使用激活侧路径，切换激活侧停止旧播放。A/B 内两侧均可显示原图/成片，单视口普通导出恢复模板编辑预览。

[ABViewLink](../birdstamp/gui/editor_ab_view_link.py) 监听 `EditorPreviewCanvas` 的视野交互与画布换帧信号；开启时记录两侧各自的适应窗口倍率及归一化中心，之后按缩放比例变化和中心位移联动，保留原有相对关系。反馈保护阻止递归，源图/清晰帧升级和分栏调整恢复各侧自己的视野，不重新解码或改变裁切。联动默认值从 `editor_options.json.preview_ab_linked` 读取，和自动焦点居中互斥。关闭对照只收起 A 面板并取消 B 的激活高亮，B 工具行继续可用；空图仅禁用依赖像素的操作。回归见 [test_ab_preview_layout.py](../tests/test_ab_preview_layout.py)、[test_ab_view_link.py](../tests/test_ab_view_link.py)、[test_editor_ab_preview.py](../tests/test_editor_ab_preview.py)。

预览工具栏的“自动焦点居中”复用 [FocusCenteredPreviewCanvas](../../app_common/preview_canvas/focus_centered.py)，与 SuperViewer 共用实现。普通编辑、去抖动原图和成片都以各自画面坐标中的焦点居中，无焦点时回退图像中心；隐藏焦点框不影响锁定。切图/小图升级/加载占位保持相对适应窗口的缩放，滚轮和窗口变化继续锁定，关闭后恢复拖动。它只改变视口，不改变裁切或导出；默认值来自 `editor_options.json` 的 `preview_auto_focus_center`，开关随工作区 preview 状态保存。回归见 [test_editor_focus_center.py](../tests/test_editor_focus_center.py)。

启动示意位图只用于快速出窗；未恢复工作区时，`_show_startup_placeholder_if_idle` 延后加载带真实 EXIF 的内置示例，且不能覆盖已开始导入或选中的照片。恢复后没有有效照片时也加载该示例。示例图与普通照片都支持后台鸟体识别及焦点显示。重新勾选「显示鸟体框」会按需启动识别；仅更新辅助框时保持当前缩放/平移，只有自动裁切依赖鸟体中心时才重排预览。开关、空工作区、迟到元数据和补边坐标回归见 [test_editor_preview_boxes.py](../tests/test_editor_preview_boxes.py)。

普通格式解码在旋转/转色前缩小像素，并携带原尺寸和文件属性，避免再次打开 TIFF 读取尺寸。TIFF 原尺寸读取兼容 Pillow 已应用 Orientation 的情形，不能重复交换宽高。性能探针 `select.activate`、`select.render_preview`、`preview.cached_thumbnail`、`preview.source_size`、`preview.decode` 区分点击耗时和后台读取耗时。

[EditorPreviewCanvas.scale_edited](../birdstamp/gui/editor_preview_canvas.py) 记录用户缩放和 A/B 联动缩放。换帧、自动适应窗口或恢复视野时，显示比例的变化只刷新控件。[去抖动预览](../birdstamp/gui/editor_dejitter.py) 仅在分析引用发生变化时记录修改。恢复同一缓存、升级清晰帧和载入刚导出的工作区不会单独触发保存提示。

`BirdStampEditorWindow.closeEvent` 在视频导出仍运行时拒绝关闭并提示先停止；确认已命名工作区的保存选择后，先提交未命名草稿并停止自动保存/恢复，再协作停止其他工作，避免保存半清理状态。元数据加载器通过独立 ExifTool 会话和取消回调中断批量读取，关闭请求会在后台终止 ExifTool 子进程。只要预览、检测、元数据（包括待结束的旧加载器）、发现线程或 ExifTool 清理仍在运行，窗口忽略本次关闭并通过定时器重试，不阻塞 GUI 等待。全部结束后才接受关闭，重试不重复询问保存。修改这条路径时，应测试“业务完成信号已发出但线程尚未返回”的窗口期。

ExifTool 生命周期与 Viewer 共用 [`exiftool_runner.py`](../../app_common/exif_io/exiftool_runner.py)：并发清理必须等到子进程实际结束，失败保留所有权并记录错误；`aboutToQuit` 与 `atexit` 通过 `shutdown_exiftool_process()` 禁止再创建常驻会话并回收全部已注册会话。Windows 的 [`_windows_job.py`](../../app_common/exif_io/_windows_job.py) 给常驻进程配置独立 Job Object，宿主退出时系统回收这些进程；macOS 沿用共享的显式清理协议。回归见 [`test_exiftool_shutdown.py`](../../app_common/tests/test_exiftool_shutdown.py)，使用真实 ExifTool 验证并行会话和进程级退出，无需打开或改写用户工作区。

照片列表右键“删除所选”和列表获得焦点时的 `Delete`（macOS 另支持 `Backspace`）共用 `PhotoListWidget.remove_selected_action`，通过 `removeSelectedRequested` 交给 `BirdStampEditorWindow._remove_selected_photos`。支持多选，右键未选中行先切换选区；仅从工作区列表移除，保留原图和 XMP，并沿用缓存清理、编号刷新与自动保存。快捷键不拦截文本输入，也不随长按重复触发。此功能仅管理 GUI 工作区，无独立 CLI 参数。回归见 [test_editor_photo_list_sort.py](../tests/test_editor_photo_list_sort.py) 与 [test_photo_start_number.py](../tests/test_photo_start_number.py)。

照片列表操作行的「刷新信息」按钮、右键「刷新照片信息」与列表获得焦点时的 `F5` 共用 `PhotoListWidget.refresh_metadata_action`，经 `refreshMetadataRequested` 交给 `BirdStampEditorWindow._refresh_photo_list_metadata`，用于外部工具（SuperViewer、SuperPicky）修改 XMP 或 report.db 后重新读取。它重建 report.db 行缓存，失效全部照片的完整元数据缓存、`read_batch_metadata` 进程级缓存与模板上下文缓存，把全部照片重新标记为待读并复用 `EditorPhotoListMetadataLoader` 后台读取；加载期间列表保留旧值，到达后按批更新列表、当前照片预览（即使 EXIF/XMP 未变也强制重建上下文）并标记导出缓存失效。刷新只读，不写原图、XMP 或 report.db；工作区恢复期间忽略。此功能仅属 GUI 列表交互，无独立 CLI 参数。回归见 [test_photo_list_metadata_refresh.py](../tests/test_photo_list_metadata_refresh.py)。

## 3. 元数据与模板 provider

共享批量 XMP 读取通过 [`metadata_sqlite.py`](../../app_common/exif_io/metadata_sqlite.py) 复用本机 SQLite 解析缓存；所有 `PhotoMetaDataXMP` 成功写入都会异步刷新，外部修改在读取时核验侧车指纹。已提交的本地编辑优先于 XMP；`EditorPhotoListMetadataLoader` 先发布完整 SQLite 快照，再校验源数据，`EditorMetadataStoreWatch` 后台监听跨应用变化；可重建缓存失效时按原流程解析；容量、后台写入生命周期与诊断入口见 [Viewer 元数据缓存](../../SuperViewer/docs/ARCHITECTURE.md)。

照片列表使用 [`read_full_metadata_snapshot()`](../../app_common/exif_io/reader.py) 的完整快照。在每批的首次指纹核验中，[`XmpReadBatch`](../../app_common/exif_io/xmp_sidecar.py) 记录侧车路径和小文件字节，没有侧车的照片无需逐一重扫目录。同名照片按各自的 RDF 资源提取字段，读取后重新核验。损坏的 XML 不能当成空侧车写入完整快照。缓存核验及容量见[批量读取说明](../../docs/metadata-store.md#浏览器批量读取)。BirdStamp 照片列表沿用自身的加载器和严格缩略图校验，Viewer 的共享工作池由宿主单独启用。

“拍摄地点” `location` 使用共享 [shooting_location.py](../../app_common/shooting_location.py) 的 `XMP-superpicky:shooting_location` 文本，与 Viewer 编辑字段一致。[meta/normalize.py](../birdstamp/meta/normalize.py) 供模板、Overlay 预览/导出和 CLI 共用；不再拼接存储分析结果的 City/State/Country，也不以 GPS 代替地点，坐标仍由 `gps_text` 提供。自动字段路由固定读取已合并 XMP 的规范地点，清空侧车属性后不能回退到旧照片快照；空值沿用既有缺失字段显示规则。真实中文写入、修改/清空、原图及清晰度保留、Overlay 绘制回归见 [test_template_shooting_location.py](../tests/test_template_shooting_location.py)。

[template_context.py](../birdstamp/gui/template_context.py) 是模板字段的主要定位入口：

- `PhotoInfo` 保存源文件、sidecar 路径与原始元数据；`EditorPhotoInfo` 加入归一化裁切框和列表行号。
- `TemplateContextProvider` 定义字段与取值接口，子类注册到 provider registry；`TemplateContextField` 定义规范字段及别名。
- `AutoProxyTemplateContextProvider` 按 **Exif → FromFile → ReportDB → Editor** 查找首个非缺失值。Exif provider 内部先处理 XMP sidecar 优先级，因此这里的 Exif 不是“原图内嵌 EXIF 永远优先”。
- [template_context_routes.json](../config/template_context_routes.json) 配置字段候选路由，路由仍按固定 provider 优先级排序。`inspect_candidates` 可返回候选来源和值；CLI `inspect-auto-proxy` 用于诊断为何命中某来源。
- `build_template_context` 按低到高优先级合并上下文字典，`build_template_context_provider` 创建单字段 provider。模板编辑器通过 `iter_template_context_selector_provider_classes` 主要展示统一 AutoProxy 字段和独立 Editor 字段，兼容旧模板的来源定义。

`set_report_db_row_resolver` 将编辑器的 report.db 查询能力注入模板层。report.db 是只读兼容输入；用户元数据编辑通过共享 [PhotoMetaDataXMP](../../app_common/exif_io/photo_meta.py) 写同名 XMP sidecar，不能写回原图或数据库。`XMP-superpicky:*` 自定义字段和标准 XMP 字段共同参与兼容取值。sidecar 读取缓存以路径、大小和纳秒修改时间为签名，文件元数据缓存也包含 sidecar 签名，修改或删除 sidecar 后需要得到新值。

慧眼选鸟 v10 的 `picked`（生产者精选结果）、`aesthetic_index`（鸟种颜值）、`alt_species_cn/en` / `alt_confidence`（待确定候选）均为独立规范字段，通过默认 AutoProxy 路由保持 Exif/XMP → FromFile → ReportDB → Editor 优先级。`pick` 仍表示当前界面标记，report 回退复用 `report_pick_value()`；`picked` 不再作为 `pick` 的别名。候选字段不会替换已确认的鸟种，`aesthetic_index` 不会替换照片美学评分 `aesthetic`。

“鸟种拼音”字段 `bird_species_pinyin`（别名 `bird_pinyin` / `pinyin_name` / `pinyin`）先读取显式元数据或 report.db 可选列，缺失时由 [meta/pinyin_names.py](../birdstamp/meta/pinyin_names.py) 按合并后的规范中文鸟名查询带声调拼音（XMP/文件优先于 report，文件名推测不覆盖 report 的真实鸟名），未知名称沿用缺失字段规则。模板字段、上下文占位符 `{bird_pinyin}` 和 CLI 共用此路径；`inspect-auto-proxy` 将查表结果列为最后的 `bird_name_lookup` 候选。只读、线程安全的共享表 [`app_common._bird_pinyin_data`](../../app_common/_bird_pinyin_data.py) 等值移植自 SuperPicky 提交 `15fa30d` 的 `ioc/pinyin_toned.json`（11,388 个鸟名，由其 `scripts_dev/build_pinyin_toned.py` 生成并校正鸟类多音字）；[共享查询模块](../../app_common/bird_pinyin.py) 供 Viewer 与 BirdStamp 复用，原 `pinyin_names.py` 保留兼容入口。显式元数据优先使用 `XMP-superpicky:pinyin_name`，再兼容旧别名，模板字段名保持不变。现有 macOS/Windows spec 通过 `collect_submodules("app_common")` 收集词表 Python 模块，不依赖用户另装 SuperPicky、pypinyin 或联网；不修改 report.db 的 schema 或内容。回归见 [test_bird_pinyin.py](../tests/test_bird_pinyin.py)。

[editor_template.py](../birdstamp/gui/editor_template.py) 负责模板目录、默认模板初始化、JSON 规范化和 `render_template_overlay` 绘制；[editor_template_dialog.py](../birdstamp/gui/editor_template_dialog.py) 负责编辑 UI；模板列表右键复用 `_create_template` / `_copy_template` 新增和复制模板，空白处也可新增，复制以右键行作为来源并沿用 `_copy` 自动编号；复制前提交待保存文字。右键通过 `_reveal_template_file` 复用共享 `app_common.file_utils.reveal_in_file_manager` 定位对应 JSON，列表悬停显示绝对路径。这些菜单入口属于 GUI 交互，不新增 CLI 参数。字体与中文回退绘制见 [render/typography.py](../birdstamp/render/typography.py)。CLI 的标准化元数据模型则位于 [models.py](../birdstamp/models.py) 与 [meta/normalize.py](../birdstamp/meta/normalize.py)。

模板管理器每次打开时，在解码 `images/default.jpg` 的同时通过共享 [XMP 优先读取器](../../app_common/exif_io/reader.py) 校验原图和同名侧车。首帧的文字图层和字段上下文使用合并后的元数据。回归见[模板拍摄地点测试](../tests/test_template_shooting_location.py)。

模板管理器预览区的“预览方向 / 比例”可选跟随模板、横版、竖版及常用画幅；比例选项由 `editor_options.json.template_preview_ratio_options` 提供。无 Qt 的 [template_preview_format.py](../birdstamp/gui/template_preview_format.py) 生成临时渲染设置副本，保留图像方向与源像素，按所选比例重新裁切并排版；切回两个“跟随模板”恢复原手动裁切。试览不写模板 JSON、工作区或导出设置，调整裁剪框仅在跟随模板时可用，叠加层仍可编辑。模板效果、逻辑输出尺寸、裁切遮罩、构图线与叠加层编辑场景共用临时裁切计划；本功能是窗口内查看状态，不增加 CLI 参数。回归见 [test_template_preview_format.py](../tests/test_template_preview_format.py) 及 [裁切坐标测试](../tests/test_crop_coordinate_regressions.py)。

模板与照片实例的可视化叠加层由 [overlays/model.py](../birdstamp/overlays/model.py)、[overlays/render.py](../birdstamp/overlays/render.py) 和 [overlays/assets.py](../birdstamp/overlays/assets.py) 提供无窗口的数据、布局与合成核心。新模板使用有序 `overlays`（文字/Badge/图像/背景）及按 SHA-256 引用的内嵌 PNG；旧 `fields`/Banner 只在读取时适配，未编辑的旧模板继续沿用原绘制路径。逐照片 `overlay_override=None` 表示跟随模板，首次编辑记录整套图层快照，预览和导出重读模板后均由该快照覆盖；元数据取值优先级不变。工作区写入时将素材提升至文件级去重表，读回恢复自包含快照。实例的恢复/批量复制/另存模板见 [叠加层编辑](OVERLAY_EDITOR.md)。

[overlay_panel.py](../birdstamp/gui/overlay_panel.py) 的共用列表、内容/位置/效果属性页及有界撤销历史同时用于模板管理和主窗口；[overlay_edit.py](../birdstamp/gui/overlay_edit.py) 通过既有 `EditModeController` 注册 `overlay` 模式，处理旋转几何命中、吸附和一次性手势提交。拖动使用缓存底图和局部图层，不读取元数据、解码源照片或写配置；切图清理场景，关闭/失焦取消未提交手势。A/B 编辑目标为 B，独立去抖动结果保持原行为。预览按叠加阶段逻辑成片尺寸映射，手柄仅为 UI；导出和 CLI 使用同一合成函数。`draw_images` 与已有 `draw_text` / `draw_banner` 分别控制输出类别，参与工作区和源帧缓存签名。回归见 [test_overlay_layers.py](../tests/test_overlay_layers.py) 与 [test_overlay_editor.py](../tests/test_overlay_editor.py)。

画布用拖动开始时的目标几何定位四边停靠手柄，按成片、独立图层及组合的外框分别吸附水平和垂直方向。整组移动后在现有 `anchor_x`、`anchor_y` 中记录吸附的边或中线，内容尺寸改变时继续沿该点排版。手柄、对齐线、双轴标签避让与命中检测集中在 [overlay_drag_guides.py](../birdstamp/gui/overlay_drag_guides.py)，嵌套组合与停靠后的排版由 [layout.py](../birdstamp/overlays/layout.py) 处理。照片、模板和拼图共用该手势。四个方向、边角命中与独立行列对齐回归见 [test_overlay_dock_guides.py](../tests/test_overlay_dock_guides.py)。

主窗口「模板裁切」顶部的 [TemplateCropHeader](../birdstamp/gui/editor_compact_panels.py) 按侧栏可见宽度排列模板选择和操作按钮。打开管理器时将下拉框中的模板名传给列表的首次加载，属性与预览使用同一选中项。[TemplateDockWorkspace](../birdstamp/gui/template_dock_workspace.py) 在模板列表旁嵌入原生停靠区，默认中央预览、右侧编辑。预览画布及属性控件各创建一次，换位、调宽、浮动或叠成页签均复用这些实例。主窗口以 `template_manager_layout` 将停靠状态和列表宽度保存在本机视图偏好中。关闭模板管理器会收起浮窗。回归见 [test_template_panel_layout.py](../tests/test_template_panel_layout.py)。

模板管理器修改叠加层参数时立即保存，预览通过 `_schedule_preview_refresh` 的 120 ms 单次定时器合并连续输入；等待期间清除旧命中场景，切换模板立即绘制最新模板，关闭及 Esc/确认退出提交待输入文字并取消定时器。[template_context.template_render_context](../birdstamp/gui/template_context.py) 在每次 `_refresh_preview` 内复用 provider 上下文（最多 16 项）和元数据查找表（最多 8 项），退出即清空。完整元数据与仅侧车元数据、同名字段的命名空间插入顺序保持独立，下一帧沿用完整读取与 XMP 优先级规则；不跨帧缓存照片数据。此改动属于 GUI 调度，不增加 CLI 参数。回归见 [test_template_preview_performance.py](../tests/test_template_preview_performance.py)。

主窗口的 [EditorWorkspaceSplitter](../birdstamp/gui/editor_workspace_layout.py) 承载照片树、可伸缩预览和右侧参数栏。模板照片与拼图各自的 [OverlayEditorDock](../birdstamp/gui/overlay_editor_dock.py) 在右栏替换参数页，可浮动、重新停靠、Esc 关闭。关闭和切换模式先提交待输入文字，保留所选层及撤销历史。照片列表的 [PhotoListToolBar](../birdstamp/gui/editor_photo_toolbar.py) 将导入、列表、显示和数据库操作显示为带提示的图标，随栏宽换行。照片工作区与本机栏宽分别保存。参见[工作区设计](../../docs/ui-design/birdstamp-workspace.md)。

[工作区样式](../birdstamp/gui/editor_workspace_style.py) 根据编辑器的 Qt 配色调整页面表面、顶部和去抖动页签、缩略图选中态与导出按钮。模式选择仍由现有的 QTabBar 与参数页同步。

[ExportActionBar](../birdstamp/gui/editor_compact_panels.py) 位于整个窗口底部，复用各模式的操作、进度与取消按钮。四个工作模式在窗口顶端常驻。底栏右侧排列输出类型、设置及执行按钮。[ExportSettingsPopup](../birdstamp/gui/editor_export_settings_popup.py) 在按钮上方显示当前格式和目录，连屏使用同一入口配置逐图输出目录规则。切换工作模式后，仍在运行的任务保留原有进度和取消按钮。菜单快捷键调用本模式底栏的同一按钮，禁用状态同步，逐片、整组和拼图导出各有明确范围。回归见 [test_editor_compact_panels.py](../tests/test_editor_compact_panels.py)。

自动行/列组合由 [overlays/layout.py](../birdstamp/overlays/layout.py) 的 `normalize_layouts` / `arrange` / `snap_candidate` / `join` 提供无 Qt 核心。可选 `overlay_layouts` 保存独立于绘制顺序的树；`build_scene` 按真实内容与旋转/效果边界测量后递归布局，组合成员跳过旧字号避让，背景最后根据已排版文字计算。新横行默认垂直居中，居中线取图像的非透明范围、合成阴影前的字形范围或徽章外框，各成员仍按含效果的完整边界留位。行/列可嵌套，空/隐藏项折叠，固定边控制动态生长。`OverlaySession` 在缓存图层上预览组合，松手才提交完整文档，Command/Ctrl 移动/组合整组，Alt 移出，取消不写入。`OverlayPanel` 提供所在/外层组合方向、间距、对齐和固定边，精确独立定位默认折叠；同一历史覆盖组合与内容。模板/照片/工作区与现有 CLI、图片/GIF/视频共享保存和渲染入口，源帧缓存版本随排版更新。操作与边界见 [OVERLAY_EDITOR.md](OVERLAY_EDITOR.md)，回归见 [test_overlay_layout.py](../tests/test_overlay_layout.py)。

横排在创建、由列转换及水平移动时，根据整排中心和成片宽度的 30% / 70% 分界选取水平固定点。`layout.move_group` 供鼠标和键盘共用，按当前可见边界换算 `x` 和 `anchor_x`。预览和导出沿用这两个已保存的值，因此照片字段长度变化时仍固定同一边或中线。手势预览复用 `Scene.layout_rect` 计算安全区内的换行。

「模板裁切 → 安全框组」是逐图 `platform_safe_area` 参数，默认关闭，支持小红书/B站/抖音及全部应用、工作区往返；非全屏图保持关闭。无 Qt [overlays/safe_area.py](../birdstamp/overlays/safe_area.py) 按叠加阶段实际宽高选择横/竖预设，`build_scene` 向 `layout.arrange` 传入安全区，按根布局收紧间距、横行换行及最小平移，不改变文字/徽章/图像大小；无 Layout 的相邻元素按块平移，背景最后独立收边。无法容纳的单项保留尺寸，交由已有缩放设置处理。小红书仅保留上下边距，左右为零。内置组名/预设全部来自 `editor_options.json.platform_safe_area`；[safe_area_options.py](../birdstamp/overlays/safe_area_options.py) 管理用户 `Config/user_options.json` 覆盖、稳定组 ID、校验、原子保存和内存快照，[user_options_dialog.py](../birdstamp/gui/user_options_dialog.py) 提供「设置 → 用户选项 → 安全区」及裁切行的「配置…」入口，支持新增/复制/重命名/删除组与分别配置横竖屏四边百分比。确定后立即刷新列表和预览，组名变化不破坏照片选择；边距参与预览/导出缓存签名。照片底图、原图裁切和模板坐标不变；旧模板关闭时继续原渲染路径。`EditorPreviewOverlayState` 携带映射到当前裁切区域的参考框，由 `EditorPreviewCanvas.paintEvent` 绘制，不参与导出。CLI `render --platform-safe-area` 复用同一逻辑。预设含义、视频画幅与回归见 [平台安全框](PLATFORM_SAFE_AREA.md) 、[test_platform_safe_area.py](../tests/test_platform_safe_area.py) 和 [test_safe_area_user_options.py](../tests/test_safe_area_user_options.py)。

“字段/占位符”、Overlay 字体和旧模板字段/字体选择器统一复用共享 [app_common/filterable_combo.py](../../app_common/filterable_combo.py) 的 `FilterableComboBox`；BirdStamp 原模块仅保留兼容导入。顶部搜索条按中文显示名、字段名及来源进行不区分大小写的多词过滤，支持清除、方向键、回车选择和 Esc 取消。搜索不修改叠加层，明确选择才提交可撤销的字段变化，手动输入自定义占位符仍可用。过滤弹窗使用可获得原生键盘焦点的无边框工具窗口，避免 macOS 上仅 `focusWidget` 改变、`QWindow.focusObject` 仍落在原组合框的问题；组件统一处理窗口失活、外部点击、Esc、父控件隐藏和延迟销毁，弹窗位置限制在所在屏幕内。纯 UI 行为不新增 CLI 参数。共用组件回归见 [test_filterable_combo.py](../../app_common/tests/test_filterable_combo.py)，模板集成回归见 [test_overlay_field_search.py](../tests/test_overlay_field_search.py)。

文字、徽章及旧模板字段共用 [FontPicker](../birdstamp/gui/font_picker.py)。字体框首次显示时启动应用持有的后台扫描，多个面板复用目录，系统字体库变化时合并刷新请求，退出时中断并等待线程结束。共享过滤弹窗直接查看源模型，目录到达后沿用当前搜索和选中值，选择才提交编辑。[font_catalog.py](../birdstamp/render/font_catalog.py) 合并系统/个人字体目录、macOS CoreText 注册文件及 Windows 用户/机器注册表，读取中英文名称并验证 Pillow 能绘制的各个字面。原路径表示集合第 0 面，其余以 `font-face:<索引>:<路径>` 保存在原有 `font_type` 字段。预览、图片/GIF/视频和 CLI 沿用同一字体加载入口，固定字号位图取最近的原生字号。加载器支持 Microsoft Symbol 字符映射，TrueType 字面因指令失效而无法度量时在内存中移除提示指令，保留该字面的轮廓。缓存版本 22 重绘曾使用缺字图案的导出源帧。回归见 [test_font_picker.py](../tests/test_font_picker.py)。

[字体候选项委托](../birdstamp/gui/font_preview.py)用系统字体绘制名称，并在下一行按实际导出字面绘制当前文字或示例。每个选择器每次仅在后台绘制一个可见行的字样，结果按字体、文字和物理字号限量缓存。列表重绘沿用当前搜索、滚动位置和高亮行。

模板管理器与照片实例停靠／浮动面板直接使用同一个 [OverlayPanel](../birdstamp/gui/overlay_panel.py)，统一把「内容 / 布局 / 效果」横向并列分组，不再保留按宿主切换的 Tab 布局分支。属性绑定、组合布局、类型显隐、撤销历史和字段／字体选择均在组件内；图像和背景不显示文字效果组。长控件按可用列宽换到标签下方，窗口较小时由组件内属性区域横向滚动，外层编辑区负责纵向滚动。模板管理器的「当前模板」与「模板叠加层」按内容高度在顶部紧接排列，余量留在底部；共用叠加层列表固定为 280 个逻辑像素，切换图层或调整窗口不拉高列表或分组间距。点击选择和编辑刷新保持滚动位置，从预览选择其他图层仍自动显示目标行。布局一致性及实例停靠／浮动位置、关闭保留输入回归见 [test_editor_compact_panels.py](../tests/test_editor_compact_panels.py)。纯界面布局无新增 CLI 参数。

模板文本的描边和阴影由 [render/text_effects.py](../birdstamp/render/text_effects.py) 的 `normalize_text_effects` / `styled_text_layer` 规范化及绘制。每项保存独立开关、颜色、描边宽度/不透明度、阴影不透明度/偏移/柔化；旧模板缺省关闭，缺少 `stroke_opacity` 时保持 100%，新增文本项的默认值读取 `editor_options.json` 的 `text_effects`。共用 `OverlayPanel` 在两组之间显示分割线，各组勾选后才启用参数、颜色按钮及标签，关闭仍保留数值，锁定图层时统一禁用。描边 alpha 独立于正文颜色，沿用图层整体不透明度合成；参数随模板/工作区保存并进入源帧缓存签名。效果尺寸随实际字号缩放，排版避让包含效果边界；预览按导出逻辑画幅绘制后缩放，图片/GIF/视频和 CLI `render --template` 沿用同一模板渲染入口，无需新增 CLI 开关。回归见 [test_overlay_text_effects.py](../tests/test_overlay_text_effects.py) 和 [test_overlay_percent_editors.py](../tests/test_overlay_percent_editors.py)。

[color_editor.py](../birdstamp/gui/color_editor.py) 的 `ColorEditor` 统一文本、描边、阴影、Banner、渐变端点及外圈填充的预设/色值/可点击色块；调色板和屏幕吸色使用图标按钮。`AdvancedColorDialog` 提供高级选色和命名调色板，`PaletteStore` 原子保存到用户配置目录的 `color_palettes.json`，所有入口跨会话复用（最多 32 个色板，每板 16 色）。文本和 Banner 支持透明度；渐变和阴影的不透明度仍由各自参数管理。回归见 [test_color_editor.py](../tests/test_color_editor.py)。

图像叠加层复用 `ColorEditor` 的单色选择；`overlays/model.py:normalize_item()` 规范化 `tint_enabled`（旧配置默认关闭）与 `tint_color`。`overlays/render.py:build_scene()` 仅替换已解码图层副本的 RGB，保留素材 alpha 和缓存原色；手势预览与导出共用着色后的场景。颜色属于图层属性，随模板/实例持久化和撤销，并参与源帧缓存签名。

Badge 的 `badge_shape` 支持默认 `rounded_rect` 与 `circle`；缺失/无效值保持圆角矩形，圆形按含内边距及效果的文字矩形对角线计算直径并居中文字，形状随模板/工作区及缓存签名保存。绘制由 [overlays/badge.py](../birdstamp/overlays/badge.py) 规范化、解析元数据并绘制，复用 [`app_common.metadata_badges`](../../app_common/metadata_badges.py) 的通用字段注册表、分级和配色，以及 `bird_rarity` 的失效标记。稀有度与 IUCN 保护等级（含 report/XMP 别名）均支持自动名称/自动配色，自动标准字段遵循 Viewer 相同的来源与缺失判断；显式字段来源仍沿用 provider 优先级，其他字段保留自定义颜色。自动配色优先只读统一用户目录 `SuperViewer/Config/SuperViewerUser.cfg`，缺失时兼容相邻 Viewer 的旧配置，按文件时间戳/大小缓存解析；没有配置时回退当前运行选项及共享默认值。旧稀有度配置保持兼容，新增保护等级配置由 Viewer 左侧“保护等级徽章”页编辑。自定义配色值和自动/自定义模式独立持久化。Badge 复用文字字段 provider、字体/效果/整体缩放、画布手势及 `draw_text`，自动位置按完整徽章边界对齐；图片/GIF/视频/CLI 共用 `build_scene`，源帧缓存签名包含两组外部配色，颜色变化会使缓存失效。默认选项来自 `editor_options.json.overlay_badge`，操作说明见 [叠加层编辑](OVERLAY_EDITOR.md)，回归见 [test_overlay_badge.py](../tests/test_overlay_badge.py)。

[percent_editor.py](../birdstamp/gui/percent_editor.py) 的 `PercentEditor` 为叠加层的所有百分比参数组合滑动条与精确数值输入；常用滑动区间随超界输入扩展，同步配置不发出编辑信号。`OverlayPanel` 统一处理百分数与归一化值的转换，并把一次滑动手势合并为一条撤销记录，模板和实例共用。

模板列表上方固定提供“导入 / 导出”原生按钮，列表独立滚动。打开和导入共用 [load_editable_template](../birdstamp/gui/editor_template.py)，先校验旧 `fields` 或新 `overlays` 结构及引用的内嵌图片。加载失败恢复原选中行和高亮。尚无有效模板时禁用编辑和导出。导入同名文件会自动加序号。导出和实例另存均通过 `template_save_path` 补全 `.json` 并保护未经确认的同名文件，现有 CLI `render --template` 可直接使用导出文件。

[TemplateManagerDialog._flush_current_template](../birdstamp/gui/editor_template_dialog.py) 在切换模板、变更模板库和关闭前提交待输入文字。原子写入失败时保留草稿，允许导出备份，下一次操作重试保存。重命名同步迁移图层历史，删除清除对应历史。画布需要立即定位图层时，[OverlaySession._scene_for_edit](../birdstamp/gui/overlay_edit.py) 先提交文字并刷新失效的场景。管理器、主窗口显式重置和逐图恢复通过 [crop_ratio_index](../birdstamp/gui/editor_utils.py) 为预设之外的比例补充选项。回归见 [模板读写](../tests/test_template_transfer.py)、[画布交互](../tests/test_template_preview_performance.py) 和[逐图裁切](../tests/test_template_instance_crop.py)。

鸟名逐字注音由 [overlays/pinyin.py](../birdstamp/overlays/pinyin.py) 使用场景已解析的元数据文字和实际字体排版。拼音层的 `align_pinyin_to_name` 默认开启，模板、逐照片覆盖及旧字段模板共用 [build_scene](../birdstamp/overlays/render.py)。配对规则与编辑操作见 [叠加层编辑](OVERLAY_EDITOR.md)，逐字像素与预览/导出回归见 [test_overlay_pinyin_alignment.py](../tests/test_overlay_pinyin_alignment.py)。

## 4. 预览与导出图像管线

```mermaid
flowchart LR
    S[源文件 + 设置 + 元数据] --> J[VideoFrameJob]
    J --> P[批量裁切 / 去抖预计算]
    P --> R[render_video_frame]
    R --> C[ImageProcContext]
    C --> A[template_crop]
    A --> B[resize_limit]
    B --> T[template_overlay]
    T --> F[focus_overlay]
    F --> I[图片输出]
    F --> SC[渲染源帧缓存]
    SC --> G[GIF 时间采样与编码]
    SC --> VC[视频尺寸归一化缓存]
    VC --> V[FFmpeg]
```

图中是默认阶段顺序。实际构建由 [build_default_image_proc_pipeline](../birdstamp/export_stage/pipeline.py) 和 [normalize_pipeline_stage_order](../birdstamp/export_stage/core.py) 处理设置；裁切阶段固定在首位，其余阶段按规范化顺序执行。导出阶段选择与图像处理阶段是两个概念。

| 抽象 | 数据与扩展边界 |
| --- | --- |
| [VideoFrameJob](../birdstamp/export_stage/video_frame_job.py) | 单帧输入快照：源路径、设置、原始元数据、模板上下文、照片信息及可选预计算裁切。名称含 Video，但图片/GIF 渲染也复用它。GUI 可提供独立的原生图像和已渲染的叠加结果，复用边界见第 5 节。 |
| [ImageProcContext](../birdstamp/image_pipeline/image_proc_context.py) | 阶段间共享图像、源尺寸、裁切框/边距、批量输入、元数据、模板路径、预计算结果和带锁的鸟框缓存。 |
| [ImageProcStage](../birdstamp/image_pipeline/image_proc_stage/image_proc_stage.py) | `process` 处理单帧；`process_batch` 提供批量入口；阶段描述与选项负责 UI 元数据及启用条件。 |
| [ImageProcPipeline](../birdstamp/image_pipeline/image_proc_pipeline.py) | 按顺序执行启用阶段，提供单帧和批量入口。 |
| [ImageProcExportStage](../birdstamp/image_pipeline/image_proc_export_stage.py) | PNG/GIF/Video 终端选择的描述基类。其 `process` 本身不编码文件，实际编码由 exporter/core 调度。 |

[export_stage/core.py](../birdstamp/export_stage/core.py) 的 `render_video_frame_context` 构造上下文并运行阶段管线，返回实际图像及裁切几何；`render_video_frame` 包装它返回导出位图。旧“批量构图 / 构图平滑”的 UI、统一尺寸和中位中心算法已移除，旧字段不参与设置或缓存签名。`prepare_uniform_auto_crop_plans` 仅保留显式参考区策略的非 GUI 兼容入口；[resolve_dejitter_strategy](../birdstamp/image_dejitter/strategy_registry.py) 默认关闭，只有显式 `reference_region` 能启用旧入口。

普通图片导出的每张解码、阶段处理和写入由 [editor_exporter.py](../birdstamp/gui/editor_exporter.py) 的 `_ImageExportAction` 提交到 `BrowserWorkPool`，在途 action 数等于预算线程数，单张导出也在后台执行。视频导出的源帧渲染和目标尺寸规格化分别由 [core.py](../birdstamp/export_stage/core.py) 的 `_SourceFrameRenderAction`、`_VideoFrameNormalizeAction` 执行；协调线程在完成后更新缓存清单和进度。GIF 中间图片复用普通图片 action。显式参考区去抖动的旧兼容预计算仍按帧顺序汇总结果。

视频两个帧阶段使用 [video_render_workers.py](../birdstamp/export_stage/video_render_workers.py) 的独立预算：自动并发取进程可用逻辑核心、当前可用内存 50% 可容纳的任务数和待处理帧数的最小值，不再封顶 8 线程 / 4 GiB。每任务按最大处理画幅每像素 24 字节估算；内存探测失败使用 2 GiB，未知原图尺寸按 2400 万像素兜底。源帧计入已知补边/外扩裁切，规格化读取 PNG 尺寸头并同时考虑源帧与目标尺寸。在途任务不超过预算并发数，完成一张立即补交一张；显式 `render_workers` 保留覆盖与超预算警告。普通图片使用整组图片预算，去抖动分析保持原策略。日志记录预算限制原因、实际并发、缓存复用、阶段耗时与处理/写入累计耗时（写入含 PNG 和 EXIF），取消和失败也汇总；回归见 [test_video_render_workers.py](../tests/test_video_render_workers.py)。

独立去抖动流程位于“导出 → 去抖动”标签页，右侧使用“编辑构图 / 成片预览”按钮组。编辑视图显示原图，不应用模板裁切与补边；多参考区使用各自原图的归一化坐标，A/B 两侧原图均可编辑；框内拖动，八手柄缩放，Shift 保持当前比例、Alt 围绕中心对称缩放（可组合）。参考图可用 [auto_regions.py](../birdstamp/image_dejitter/auto_regions.py) 从长边不超过 768 的预览中按 Shi–Tomasi 角点强度建议选区，保留已有框并补足到按钮右侧的目标总数（1–36，默认 9）。等面积分格先保证未覆盖格各有一个，缺额再按质量和与已有/新增框的距离补选，每格候选上限 64；质量不足允许少选，建议需人工检查运动一致性。`suggest_reference_regions(..., target_count=9)` 只返回待追加框；数量默认值来自 `editor_options.json` 的 `dejitter_auto_region_count`，保存于工作区 `sequence_preview.auto_region_count`，数量偏好本身不进入分析签名或使旧结果失效。参考图空白处 Shift 追加、右键删除及页内列表多选删除保留；列表旁可一键清除全部选区并使旧分析结果失效。去抖动任务失败会自动开启局部对应点 DEBUG；提示按完整源路径匹配列表顺序，标出失败图像编号，同名文件也不会混淆。目标图只修正对应编号的匹配位置，右键恢复自动匹配，不能重设参考图或增删编号。成片视图只展示诊断。路径/模式切换会取消未提交手势，拖动几何由 [reference_region_geometry.py](../birdstamp/gui/reference_region_geometry.py) 统一约束。

[matching_options.py](../birdstamp/image_dejitter/matching_options.py) 的 `normalize_matching_settings` / `MatchingOptions.from_settings` 统一自动与自定义模式、有限数值校验和边界；跟踪、引导搜索、共识与最终公共裁切消费同一组有效参数。[DejitterMatchingControls](../birdstamp/gui/editor_matching_controls.py) 负责“自动（推荐）／高级自定义”、角度/短边百分比输入及恢复默认，初值由 `editor_options.json` 经资源解析器加载。参数随全局工作区状态保存，从逐图 override 排除，修改后取消旧分析并使跟踪/成片缓存失效；旧信号仍受 worker 身份及 epoch 检查。阶段参数描述由 `ImageProcSequenceAlignStage.parameter_options` 提供。回归见 [test_matching_options.py](../tests/test_matching_options.py)。

[region_consensus._rotation_consistent_groups](../birdstamp/image_dejitter/region_consensus.py) 用至少三个分散实测区域核验轻微相机转动，默认不超过 2°、逐点容差为短边的 0.3%；高级模式可调整，证据数量及唯一性门槛保持不变。[rigid_alignment.estimate_alignment / FrameAlignment](../birdstamp/image_dejitter/rigid_alignment.py) 对获胜组进行无缩放的刚性最小二乘拟合，保存原图到参考图的变换、逆变换、实测／应用角度、支持选区和降级原因；强度围绕匹配组中心插值。至少三区才能估计旋转，证据不足退回整数平移，参考帧恒等。新工作区默认 `dejitter_alignment_mode=rigid`，旧工作区缺字段为 `translation`。邻帧遮挡恢复只提供搜索窗口，不能代填坐标或角度。分析算法版本和模式进入 `sequence_input_key`，升级后不复用旧磁盘结果。回归见 [test_rigid_alignment.py](../tests/test_rigid_alignment.py)、[test_rotation_ui.py](../tests/test_rotation_ui.py)、[test_region_consensus.py](../tests/test_region_consensus.py)。

[region_motion.fit_region_motion](../birdstamp/image_dejitter/region_motion.py) 在共识之后用至少三个分散区域拟合并核验刚性运动，逐区预测失败框及局部补查窗口；转动证据不足时保留中位平移。预测不算成功，补查仍须通过当前图的完整纹理和边界检查。共识失败时，`region_consensus._rotation_limit_hint` 仅为诊断在自定义角度上限内复核一次，保留原位置容差及歧义拒绝；有唯一刚性组且实测超限才提示角度与建议设置，不自动放宽当前参数。分析算法版本 5 使旧预测结果缓存失效。

`SequencePreview.alignments / canvas_box` 是旋转模式的统一几何；只有不旋转的帧保留 `pixel_boxes`，不得由轴对齐源框反推旋转。[alignment_bounds.py](../birdstamp/image_dejitter/alignment_bounds.py) 对补边求四边形并集外接矩形并向外取整；对无补边求凸交集，扫描完整像素行区间，再用直方图最大矩形算法选取画布，同面积优先靠上、靠左。旋转采样边缘留 2 像素余量；逐帧检查是否尚有完整像素，保留首次失败归属及成功前缀。`render_alignment` 在原始分辨率以一次双三次采样合并旋转、平移与裁切，平移仍整数复制。快速／清晰帧和独立导出共用该几何。BirdStamp 本地画布扩展四边形焦点、鸟体、参考区及原图保留范围，构图网格裁剪在有效保留多边形内；不修改共享画布的网格模式及导出契约。缓存版本 2 保存变换和状态并验证刚性、角度、模式、画布一致性，缩略图及状态明确标记退回平移。

[sequence_preview.py](../birdstamp/export_stage/sequence_preview.py) 通过 `ReferenceRegionTracker` 逐图匹配，由 [region_consensus.py](../birdstamp/image_dejitter/region_consensus.py) 选择可靠一致组，剔除离群和越界，不要求严格多数，一个可靠区即可平移对齐；小位移相位相关失败时，由 [RegionTemplateSearch](../birdstamp/image_dejitter/region_template_search.py) 执行有界整图相关搜索与局部细化。默认求整组交集最大矩形，`dejitter_pad_to_union` 开启时取并集外接矩形并补黑。交集模式原图预览显示最终保留边界与面积比例；[sequence_geometry.py](../birdstamp/image_dejitter/sequence_geometry.py) 保留仅平移时的补边和整数裁切。`SequencePreview` 保存输入签名、原始尺寸、逐帧变换和共同画布；无法找到可靠组或无共同画面会明确失败，但保留逐区诊断供原图/A/B 检查。[editor_tracking_overlay.py](../birdstamp/gui/editor_tracking_overlay.py) 将成功黄框、失败红色预测框映射到原图或成片坐标，画面外保留编号提示；该辅助层不写入独立导出。[ImageProcSequenceAlignStage](../birdstamp/image_pipeline/image_proc_stage/image_proc_sequence_align_stage.py) 在独立 `ImageProcPipeline` 中执行同一组对齐变换与裁切，`ImageProcContext.precomputed` 携带对应几何。普通模板、尺寸限制及叠加不参与这条管线；“不裁切”不会禁用独立分析。

接力追踪见 [DEJITTER.md](DEJITTER.md#接力追踪失败后添加新选区继续)：[relay_anchors.py](../birdstamp/image_dejitter/relay_anchors.py) 校验接力记录、划分接力段并按强度插值合成变换；[sequence_relay.py](../birdstamp/export_stage/sequence_relay.py) 的 `RelayPlan` 为每张接力参考图建立跟踪器、在衔接照片上真实匹配接力选区，并把接力段的变换经衔接照片合成到原参考图坐标，由 `common_alignment_crop` / `prepare_rigid_geometry` 的 `fixed` 参数按列表顺序参与求共同画幅。`analyze_sequence_frames(..., segment_trackers=...)` 在同一线程池中按段选择跟踪器，邻帧遮挡核验不跨越接力段。回归见 [test_dejitter_relay.py](../tests/test_dejitter_relay.py)。

[RelayRepair](../birdstamp/gui/dejitter_repair.py) 管理失败照片、衔接图、已完成数量、推荐草稿和原图检查。复用 [RegionRecommendationPanel](../birdstamp/gui/region_recommendation_panel.py) 的后台线程与关闭流程。连续改框时只排队最后一次检查。推荐先测衔接照片，再测新段，随后 `check_relay_bridge` 通过与整组相同的 `_track_bridge` 和 `estimate_alignment` 验证原图。点击续算前再次核对输入，自动建议只在确认时写入接力链。回归见 [test_dejitter_repair.py](../tests/test_dejitter_repair.py)。

接力续算：[sequence_tracking_cache.py](../birdstamp/export_stage/sequence_tracking_cache.py) 的 `SequenceTrackingCache` 由编辑器持有、跨分析任务复用，经 `prepare_sequence_preview(..., tracking_cache=...)` 交给 `analyze_sequence_frames` 与 `RelayPlan.track_bridges`。键（`tracking_key`）为照片与所属定义源图的文件签名、选区、`MatchingOptions` 和该照片的手动位置；命中即跳过解码与跟踪，遮挡核验按本张与前后两张的首轮键缓存，衔接匹配单独以 `kind='bridge'` 缓存。worker 的快速预览小图同样缓存，缺失时只解码有界预览。`tracking_reuse_plan(seeds, cache)` 不解码地估算可复用张数和第一张需重算的位置，命中数包含失配记录。中断后显示的完成数来自成功预览的 `SequencePreview.jobs`。局部主体方法不使用此缓存。回归见 [test_sequence_tracking_cache.py](../tests/test_sequence_tracking_cache.py)。

[manual_region_matches.py](../birdstamp/image_dejitter/manual_region_matches.py) 管理逐照片手动匹配记录，绑定参考选区定义和两张原图的文件签名；由工作区保存，进入逐图设置和分析缓存键。修改参考选区清空修正，原图变化使其失效。人工位置优先确定平移，自动结果只能补充一致证据；人工位置互相冲突仍保留失败诊断。接力段内的记录以接力参考图及接力选区为定义，修改原参考选区不清除它们。所有编号均已指定时直接使用手动位置，部分指定时补充自动跟踪；邻帧核验不得覆盖人工位置。非 GUI 调用可在 `RenderJobSeed.settings['dejitter_manual_matches']` 传入 `manual_match_record()` 生成的记录，单图 CLI 不增加独立序列参数。回归见 [test_ab_region_edit.py](../tests/test_ab_region_edit.py)、[test_manual_region_matches.py](../tests/test_manual_region_matches.py)、[test_reference_region_handles.py](../tests/test_reference_region_handles.py)。

[sequence_analysis.py](../birdstamp/export_stage/sequence_analysis.py) 的 `SequenceAnalysisAction` 将每张照片的解码、参考区跟踪及原图小预览生成送入共享 `BrowserWorkPool`；固定参考模板只读，原图由 action 独占，小图交接使用锁。协调线程限制在途数量，按 CPU/可用内存估算并发，额外为 FFT 临时数组保留预算；第一轮全部结束后按照片列表顺序汇总，再并行核验孤立遮挡，邻帧证据始终取第一轮快照，不级联修复。取消/失败由协调线程停止提交并等待池退出，之后 GUI worker 才释放缓存。`prepare_sequence_preview` 保留原有文字进度并增加结构化 `progress_counts(current, total, stage)` 与 `analysis_workers` 参数；进度回调在协调线程执行，`preview_source` 在池线程执行，调用方必须安全交接小图。回归见 [test_sequence_analysis.py](../tests/test_sequence_analysis.py)。

[sequence_export.py](../birdstamp/export_stage/sequence_export.py) 的 `SequenceExportAction` 优先复用内存或磁盘中带 `BirdStampSharpFrame` 标记的原生清晰成片。核验序列、照片、源尺寸、输出尺寸、裁剪、对齐和画布，快速帧、旧缓存、无效帧和改变几何的交集导出回到同一像素渲染入口。每帧仍写入当前元数据。整组关闭线程池并复核来源后才报告满格。`export_aligned_sequence` 在 Qt 协调线程内创建并关闭共享 `BrowserWorkPool`，关闭缩略图额度预留，把 action 送入单一队列；每线程独立复用 ExifTool 会话，避免串行元数据锁。[sequence_export_workers.py](../birdstamp/export_stage/sequence_export_workers.py) 的 `resolve_sequence_export_workers` 默认尽量使用进程可用的全部逻辑核心，不继承旧视频渲染策略的 8 线程 / 4 GiB 固定上限；以当前可用内存的 50% 为预算，按最大原图或补边画幅每像素 24 字节估算在途任务上限，并受照片数量限制。内存探测不可用时使用 2 GiB 备用预算，尺寸未知按 2400 万像素估算；API 显式 `render_workers` 保留覆盖语义。完成一张即补交下一张。整组文件签名只在导出前后核验，单帧仍核对源尺寸；预先编号保持列表顺序，PNG 使用低压缩级别的无损编码。输出写入新建子目录，取消/失败等待全部 action 和进程退出后撤销本次文件；日志记录 CPU、内存预算、并发上限、总耗时与解码/写入累计耗时。预算及 12 路真实 action 并发回归见 [test_sequence_export_workers.py](../tests/test_sequence_export_workers.py)、[test_sequence_export.py](../tests/test_sequence_export.py)。普通图片/GIF/视频导出不再注入去抖动页的计划，也不会自动启用参考区策略。旧显式参考区策略仍可供非 GUI 调用，统一尺寸/中位中心策略已删除。

去抖动页在「2. 选区」复用主操作按钮。修复时把操作行移到提示下方，根据状态提供检查、手动框选、续算、补边重试或取消。底栏分别显示分析和导出进度；任务运行时，若上方按钮移出视野，可从底栏取消。[EditorSequencePreviewWorker / EditorSequenceExportWorker](../birdstamp/gui/editor_sequence_preview_worker.py) 将结构化进度作为 Qt 信号交给 [_BirdStampDejitterMixin](../birdstamp/gui/editor_dejitter.py)：有总数的阶段显示实际完成数/总数及百分比，读取缓存/元数据、参考图准备及最终校验阶段显示忙碌状态；完整成片或有效导出结果到达才隐藏对应进度条，在原位置显示绿色“完成✅”，完成数量保留在提示文字中。新任务隐藏旧完成文字并恢复进度条，分析失效时清除两处完成提示；取消和失败保留各自进度状态，不显示完成。旧任务信号仍受 worker 身份、epoch 和 shutdown 检查保护；按需清晰帧升级不重置整组完成提示。回归见 [test_dejitter_progress.py](../tests/test_dejitter_progress.py)。

[SequencePhotoError](../birdstamp/export_stage/sequence_photo_error.py) 保留有效成片前缀的截止照片、该步实际失败的照片、参考图及失败阶段。接力衔接会在上一段的衔接照片上匹配新参考图，读图和匹配失败均保留这对身份。主动分析失败由 [ABPreview.compare_analysis_failure](../birdstamp/gui/editor_ab_preview.py) 按失败阶段定位。匹配失配和衔接失配统一把衔接图放在 A，待修复图放在 B。读图错误按实际出错路径定位。无共同画幅可选择补边重试。恢复缓存、清晰升级、导出及已取消的回调沿用原有门控。

交互分析调用 `prepare_sequence_preview(..., allow_partial=True)`：解码失败后停止向失败位置之后提交任务，等待已派发的前序帧完成，按列表顺序取最早错误；几何检查同样逐帧验证，复用坐标重算失败前连续成功前缀的画幅。`SequencePreview.jobs` 只包含可预览前缀，`input_jobs` / `all_jobs` 保留整组身份与文件/XMP 校验，`failure` / `partial` 标记未完成的整组。worker 先发布成功前缀的小图，再报告失败触发 A/B；切回成片自动选首个可用帧，播放与清晰升级仅处理成功帧。部分进度显示 N/M，整组导出禁用且核心也拒绝部分结果；部分预览及清晰帧不写完整磁盘缓存，工作区不记录可恢复缓存键。默认非 GUI 调用仍失败即抛错，取消不生成部分结果。回归见 [test_sequence_partial_preview.py](../tests/test_sequence_partial_preview.py) 和 [test_dejitter_failure_ab.py](../tests/test_dejitter_failure_ab.py)。

[editor_dejitter.py](../birdstamp/gui/editor_dejitter.py) 管理页内状态和快/清晰两级有界位图缓存；分析时复用正在解码的源图生成整组小预览，再按同一源像素框裁出快速成片。默认小图长边不超过 768，组越大分辨率越低，原图/成片总预算 64 MiB；清晰成片另有 64 MiB LRU。停留 120ms 后请求清晰帧，播放/长按只读小图，不启动逐帧原图解码或识别。原图/XMP/参考区/强度/照片列表变化使结果失效，普通模板参数变化不影响独立结果。焦点、鸟体框和参考线沿用同一画布的辅助开关，按实际裁切坐标映射但不写入独立导出。 “显示对焦点”开启时，长按和播放的原图/成片小图同样绘制已有焦点，不依赖“自动焦点居中”；晚到元数据只重绘匹配侧已有像素，不启动逐帧 EXIF 或清晰解码。[EditorSequencePreviewWorker / EditorSequenceExportWorker](../birdstamp/gui/editor_sequence_preview_worker.py) 共用单活动任务所有权，真实 `finished` 之前不销毁或替换线程。播放/两级预览回归见 [test_sequence_transport.py](../tests/test_sequence_transport.py)，管线回归见 [test_dejitter_tab.py](../tests/test_dejitter_tab.py)，操作与边界见 [参考区去抖动](DEJITTER.md)，设计记录见 [UX 文档](ux/STABILIZATION_UX.md)。

RAW 源图的去抖动分析、成片预览和导出统一优先读取长边至少 1600 像素的内嵌 JPEG；缺失、损坏或过小时回退完整 RAW 解码。普通图片、GIF、视频渲染帧使用相同来源规则，源尺寸随实际像素来源确定。

每侧 [PreviewViewportPanel](../birdstamp/gui/editor_preview_viewport.py) 独立、仅本次会话保存“默认预览 → 显示 RAW → 显示降噪”的来源状态；右侧箭头通过共享 [PreviewSourceMenu](../../app_common/preview_source_menu.py) 的互斥 QActionGroup 直接选择来源，菜单与主按钮同步且不另行触发解码；非 RAW 图片跳过 RAW 并禁用菜单 RAW 项，去抖动成片视图禁用来源按钮。此状态只改变原图交互预览，不改变照片身份、元数据、分析及图片/GIF/视频导出。[EditorPreviewAction](../birdstamp/gui/editor_preview_decode_worker.py) 在共享有界池中调用 [preview_source.py](../birdstamp/decoders/preview_source.py)，复用 [image_denoise.preview](../../image_denoise/preview.py) 查找已有降噪成片，并读取 Viewer 的输出历史以支持自选目录及重启。来源路径、源文件指纹和 XMP 几何核验均在 worker 内执行；缺失/损坏输出回退默认预览并在该视口提示，不触发降噪推理。降噪模式每次提交选择重新核验输出，避免新增成片后仍命中旧回退缓存。长按及播放只显示源图缓存，首次自动重复即取消旧清晰任务，松键再提交当前来源；不会将 RAW 或降噪像素写进共享缩略图。回归见 [test_preview_source_modes.py](../tests/test_preview_source_modes.py)、[test_editor_preview_sources.py](../tests/test_editor_preview_sources.py) 和 [test_editor_ab_preview.py](../tests/test_editor_ab_preview.py)。

完整 RAW 的相机裁切几何由共享 [raw_preview_geometry.py](../../app_common/raw_preview_geometry.py) 计算，降噪成片从输出 XMP 读取，均随实际 PIL 像素的 `info["raw_camera_crop_box"]` 进入 A/B；焦点先映射到 RAW 可见区，再应用裁切/补边。[preview_source_geometry.py](../birdstamp/gui/preview_source_geometry.py) 将后台鸟体识别结果归一回相机坐标后缓存；鸟框、参考区、跟踪诊断和裁切框按每侧实际像素映射，编辑后反向还原再保存，避免来源切换改变工作区坐标。快速内嵌图及去抖动成片清除 RAW 几何，不能仅凭按钮状态决定坐标。Viewer 的来源切换见 [SuperViewer architecture](../../SuperViewer/docs/ARCHITECTURE.md)。

佳能 AFInfo/AFInfo2 由共享 [canon_focus.py](../../app_common/canon_focus.py) 解析，批量元数据读取同时请求 AF 坐标、尺寸、有效点数与合焦/选择位掩码。预览、裁切中心及焦点导出均经 `focus_calc` 的相机坐标和方向转换，再应用实际 RAW 几何；不另建佳能 GUI 分支。读取和有效点策略见 [Viewer 焦点来源](../../SuperViewer/docs/ARCHITECTURE.md#4-焦点来源与显示)，跨应用回归见 [test_canon_focus_integration.py](../../SuperViewer/tests/test_canon_focus_integration.py)。

预览由 [editor_renderer.py](../birdstamp/gui/editor_renderer.py) 的 `render_preview`、`_render_preview_pipeline_image` 适配相同的阶段顺序和设置，但保留裁切外画布以供编辑，不直接把最终裁切位图作为交互画布。模板要与裁切区域对齐，焦点框也要经过相同坐标变换。[editor_preview_canvas.py](../birdstamp/gui/editor_preview_canvas.py) 承接交互显示和网格叠加。

裁切框持久化使用**原图归一化坐标**，允许超出 0–1；裁切计划中的框则相对于补边后的画布，补边量为该计划尺寸下的像素数。[editor_core.py](../birdstamp/gui/editor_core.py) 的 `crop_box_to_source` 将交互框换回原图坐标，`rescale_crop_plan` 将原图计划映射到缩小预览。拖动期间不重建画布，松手后提交自定义裁切；四角保持对角点固定。留边表示从选定中心向四周扩展的原图像素距离，固定比例会居中包住该范围；单轴留边也参与计算。`原比例` 保持原图宽高比并应用留边，`不裁切` 则跳过所有裁切框、补边和旧预计算计划。

模板的 `crop_box` 与 `custom_center_x/y` 随 JSON 保存。`render_template_overlay(..., layout_size=...)` 按当前导出阶段的逻辑尺寸计算文字、百分比偏移和避让，再映射到预览尺寸；因此调整输出长边或阶段顺序不会让缩略预览独立改变排版。CLI 的 `apply_full_crop` 同样接收手动裁切框和自定义中心。文字自动倍率与画幅尺寸成正比，取消固定倍率和字体像素上限；「模板叠加 → 文本缩放」在自动倍率上乘以逐图 `text_scale`（25%～300%，默认 100%），可单独恢复 100%，也参与全部应用和工作区保存。参数范围由 [render/text_scale.py](../birdstamp/render/text_scale.py) 统一规范化，滑块配置读取 `editor_options.json`，GUI、图片/GIF/视频管线和 CLI `render --text-scale` 共用该倍率；逐帧缓存签名包含它，自动排版算法变化同时提升源帧缓存版本。相关回归见 [test_template_text_scale.py](../tests/test_template_text_scale.py)。

主窗口切换模板或刷新模板库只更新叠加内容。裁剪、文本缩放和平台安全框取自当前照片，输出最大长边取自工作区。要在已裁剪的照片上使用完整原图叠加文字，可选择内置「不裁切_仅文字」，再点击「重置为模板值」应用模板的裁剪和最大长边。也可在自定义模板中设置「不裁切」、最大长边「不限制」并关闭 Banner 背景。参见[内置模板](../config/templates/不裁切_仅文字.json)、[模板与实例参数回归](../tests/test_template_instance_crop.py)和[预览与导出坐标回归](../tests/test_crop_coordinate_regressions.py)。

「模板裁切 → 另存为模板」和图层面板底部的另存按钮共用 [_save_overlay_template](../birdstamp/gui/editor_overlays.py)。保存时提交待输入文字，从当前渲染设置取生效的模板、逐图图层和构图参数，将自包含的模板写入所选 JSON 文件。存到模板库后直接加入下拉框。实例另存的模板还记录可选默认值 `text_scale` 与 `platform_safe_area`，供显式重置、模板管理器预览和 CLI 渲染使用。旧模板重置时保留当前文本倍率，安全框回到关闭。回归见[模板读写与实例复用](../tests/test_template_transfer.py)。

渲染 mixin 的完整解码缓存和预览缓存分开管理，以源路径/大小/修改时间签名失效，各限制为少量图像并关闭被淘汰图像。清晰预览默认保持原生尺寸，快速预览、显示位图和 LRU 各有独立预算。显示控件尺寸不参与导出。

## 5. 图片、GIF、视频导出与缓存

底栏的 [ExportSettingsPopup](../birdstamp/gui/editor_export_settings_popup.py) 按当前可见表单的首选宽度放置。视频的单选项、尺寸与安全框以及 GIF 的缩放选项复用 [ExportChoiceRow](../birdstamp/gui/editor_export_choices.py)，由实际控件尺寸决定换行。

视频导出面板的尺寸、方向、自定义宽高和「显示安全框」开关变化通过 `VideoExportPanel.frameSizeChanged` 同步到主预览和 A/B 预览。只有选中视频导出且开关开启时，画布才使用 [video_safe_frame.py](../birdstamp/gui/video_safe_frame.py) 将目标宽高比居中内接于当前裁剪范围（无裁剪框时使用原图范围），以橙色虚线显示安全框和目标尺寸；自动尺寸不显示。开关随视频导出参数保存在工作区。辅助线仅在 QWidget 绘制，不进入叠加导出或视频帧。实际视频帧仍由 `normalize_frame_size` 等比缩放并补边，安全框只帮助构图，不改变导出裁剪。

### 进度与像素复用

固定底栏沿用 `ExportActionBar`。导出时用实际进度代替静态范围说明，视频、拼图和连屏切图的进度控件同时占用原状态文字的位置。任务结束后恢复。参数仍在设置浮层内滚动。关闭浮层或切换工作页保留后台任务及中断按钮。

```text
空闲    范围  │ 状态文字                    │ 输出类型  导出设置  导出视频
运行    编码 834/1823 · 85%                │ 输出类型  导出设置  中断导出
```

[图片和 GIF 进度](../birdstamp/gui/editor_exporter.py)与[视频进度](../birdstamp/export_stage/video_export_progress.py)按阶段分配百分比，阶段内以实际完成数推进，不预估剩余时间。单次任务只初始化一次，失败或取消不算成功。普通图片按成功的文件对计数。GIF 累加已复用源帧、各版本已量化的时间线帧和已发布文件，微信版重试保留历史最高进度。视频根据重复播放后的实际时间线设置编码总数，从 FFmpeg 的 `-progress` 文件增量读取帧数，最终文件替换成功才到 100%。

[export_preview.py](../birdstamp/export_preview.py) 区分源像素与模板结果。当前视口、最近的清晰预览和裁剪计算的原图缓存都能提供源像素。只接受默认解码路径下、原文件指纹和原生尺寸吻合的 RGB 像素，强制 RAW、降噪预览和快速缩略图均不能替代导出输入。工作线程再次校验源文件。默认原生图已检测出鸟体且没有传感器裁边转换时，检测框跟随对应像素复用。模板叠加阶段比较实际模板、管线顺序、裁剪补边、安全区边距、布局和输出尺寸，以及预览中实际绘制的字段值。任一不一致就重新合成。带徽章、焦点框和交互手柄的预览沿用正常渲染。只使用 PIL 像素或独立的去抖动成片，画布参考线和选框不参与输出。

[run_export_tasks](../birdstamp/export_workers.py) 限制在途任务及待交接结果的总数，协调线程负责更新进度、发布结果和失败清理。GIF 与视频按照片并行准备元数据，每线程复用独立 ExifTool 会话，最多 8 路。图片任务按 CPU 和内存预算调度。验证见 [test_export_preview_progress.py](../tests/test_export_preview_progress.py)、[test_sequence_preview_cache.py](../tests/test_sequence_preview_cache.py) 和 [test_video_export_cleanup.py](../tests/test_video_export_cleanup.py)。

### 图片和批量作业

[editor_exporter.py](../birdstamp/gui/editor_exporter.py) 的 `export_current` / `export_all` 根据终端选择调度图片或 GIF；图片进入 `_export_render_jobs_to_images`。单图和批量导出由 GUI 编排，批量图像任务使用线程池并限制在途任务；GUI 在进度更新处处理事件，因此不能把整个图片/GIF 流程描述成独立的后台 QThread。`_run_gif_export_off_gui_thread` 用后台线程协调 GIF 准备与编码，GUI 线程轮询完成并按序应用进度。导出期间锁定编辑和快捷键，保留底栏取消入口。GIF 中间缓存帧以 `compress_level=1` 快速写 PNG（无损），用户直接导出的 PNG 仍用 `optimize=True`。

所有新渲染的 PNG/JPG 写入（普通单图/批量、CLI、独立去抖动、GIF 和视频帧）统一经过 [export_metadata.py](../birdstamp/export_metadata.py) 的 `save_export_image`，必须传入实际 `source_path`；有效 PNG 成品或同尺寸源帧可配对复制完整图片字节和独立 XMP。ExifTool 从原文件复制 EXIF 块及可写元数据，包含 MakerNotes/未知 EXIF 标签；随后单独校正成片方向与尺寸，清除旧 IFD1 目录并按成片像素重建缩略图；即使源 EXIF 的缩略图目录截断，也不解析或沿用该损坏目录，其他 EXIF、未知标签及 MakerNotes 仍按原有完整复制路径保留。不能用模板筛选后的元数据字典重建 EXIF。临时文件完成图片和 EXIF 后才替换目标，元数据失败不冒充成功、不覆盖已有完整目标，也禁止覆盖原图。使用共享 ExifTool runner（超时、Windows 隐藏窗口、应用关闭/atexit 清理）；中文内容通过文件复制保留，不拼入命令行。原图没有 EXIF 时可正常导出。源帧缓存版本更新后不会复用旧的无 EXIF 缓存。

成片的 XMP **只保存到同名 `.xmp` 侧车**，JPEG/PNG 不内嵌 XMP。共享 [exif_io/export_xmp.py](../../app_common/exif_io/export_xmp.py) 的 `read_export_xmp` 只读提取原图内嵌 XMP（含扩展段），在侧车锁内冻结 SQLite 已提交补丁，经 `merge_export_xmp` 以同目录同名侧车及该补丁合并完整 RDF 属性，保留未知命名空间、多语言、数组、零值/空值和内嵌独有字段；`export_xmp_geometry` 将成片方向/尺寸写入输出侧车，移除旧 XMP 缩略图和扩展段指针，源照片/侧车不变。`birdstamp/export_xmp.py` 仅保留兼容入口。原生 EXIF 与 ICC 继续按既有规则保留，不转换成 XMP。64 KiB 填充包及更大的实际 XMP 均无需写入 JPEG 的 APP1 段。损坏或空侧车使导出明确失败。

[export_image_pair.py](../birdstamp/export_image_pair.py) 负责图片/XMP 的配对提交和完整帧复制；两文件都暂存成功后提交，任一步失败恢复旧配对，恢复失败保留并报告副本路径。禁止输出与原图同目录同 stem，避免另一图片扩展名覆盖源 XMP。普通单张/批量、CLI、去抖动和 GIF/视频中间帧全部共用该策略；去抖动不再额外复制未经几何校正的源侧车。发送或移动成片时需携带同名 XMP。GIF/视频最终容器不保存逐照片元数据，保留的 PNG 帧各带 XMP。源帧缓存版本 18 排除旧内嵌 XMP 成片；缓存记录和已导出图片索引同时校验 sidecar 指纹，丢失/修改时重新准备该帧。拼图由多张照片组成，继续不冒用其中一张的拍摄元数据。回归见 [test_export_metadata.py](../tests/test_export_metadata.py)、[test_export_sidecar_policy.py](../tests/test_export_sidecar_policy.py)。

`_build_batch_image_targets` 在启动并行写入前分配所有文件名：使用 NFC 规范化加 `casefold` 判断本批同名目标，依次追加 `_2`、`_3`。这避免不同目录的 `a.jpg`、`A.jpg` 或 Unicode 等价名称写到同一目标；它解决本批目标互撞，不提供跨进程文件锁。普通图片和 GIF 中间 PNG 帧共用 `resolve_sequence_export_workers` 的逻辑核心和可用内存预算，实际并发仍受待导出帧数限制。成功的普通 PNG/JPG 导出由 [exported_image_index.py](../birdstamp/exported_image_index.py) 记录到用户配置缓存目录，索引上限 50,000 个签名。普通图片再次导出只复用同格式且图片和 XMP 均通过验证的文件对，跳过本批其他任务的目标。视频/GIF 可跨输出目录按 PNG 优先、JPG 补帧的顺序复用，文件状态或处理输入变化时退回原图渲染。旧导出图和独立去抖动序列没有可验证的普通管线签名，不进入索引。

### 两级帧缓存和视频生命周期

[export_frame_cache.py](../birdstamp/export_frame_cache.py) 的 `FrameCachePlan` / `create_frame_cache_plan` 管理帧目录和 manifest：

| 缓存 | 内容与复用条件 |
| --- | --- |
| `rendered_source_frames` | 完成裁切、模板和焦点处理的 RGB 源帧。桶由全局导出设置与版本区分；逐帧记录源文件签名、渲染设置、元数据/模板上下文、照片信息和模板内容签名。 |
| `video_frames` | 按视频目标尺寸和背景归一化后的 PNG 帧，宽高满足编码的偶数要求。桶关联源帧桶、目标尺寸和背景；只改 FPS 或编码器通常可复用已渲染帧。 |

保留模式使用输出目录下的 `birdstamp_export_cache/<类型>/<桶>/frames` 与 manifest；临时模式在输出目录创建独立临时目录。`dirty_path_keys` 强制相关源图重渲染，manifest 验证命中条件。终端导出类型不进入源帧签名。视频两级缓存用 `ThrottledFrameManifestWriter` 节流写 manifest（每 32 帧或 1 秒一次），并在 `finally` 中 flush，完成、取消与失败时已完成的帧都会记录。GIF 的 `_ensure_gif_frame_cache` 也使用渲染源帧缓存；视频由 `_ensure_source_frame_cache`、`_ensure_video_frame_cache` 分两步准备。缓存帧 manifest 记录其来源导出图；当前最佳导出图（PNG 优先）变化或消失时重建该帧。源 PNG 已符合视频尺寸时配对复制图片和 XMP，保持像素和 EXIF，免去第二次编码。

`reusable_frame_path` 同时校验缓存 PNG 自身的路径、大小和修改时间（`file_signature`），被替换、截断或删除时只重建该帧。旧 manifest 没有此字段时先用 Pillow 校验文件结构，再补入指纹并随清单保存；不提升源帧算法版本，不因升级而把正常旧缓存的 HIF 全部重新解码。清单版本字段损坏或记录指向桶外文件均视为未命中；热缓存只做文件状态检查，不逐帧重读 PNG。回归 [test_gif_frame_cache.py](../tests/test_gif_frame_cache.py) 覆盖完整两次 GIF 导出、改文件名/FPS/重复遍/缩放版本仍零次原图解码，逐帧源文件/XMP/设置/dirty 失效、旧清单升级、损坏缓存修复，以及 GIF 与视频共用源帧。跨次复用需要开启“保留单帧图片”并使用同一输出目录；关闭时临时帧在导出结束后清理。日志 `gif frame cache` 记录命中帧数、待准备帧数、可复用导出图候选数及缓存目录。此缓存保存的是渲染后的 RGB PNG，后续 GIF 的调色板量化和编码仍按本次参数执行。

[export_video](../birdstamp/export_stage/core.py) 在每个缓存目录创建后立即接管所有权，不能等准备函数成功返回后才记录目录。成功时先在工作目录编码，再用 `os.replace` 放到最终目标；普通异常清理未完成视频，并按 `preserve_temp_files` 决定是否保留帧缓存。即使异常发生在首帧或 manifest 准备期间，临时目录也有清理责任方。

取消与普通失败的语义不同：取消会保留已完成帧，并通过 [VideoExportCancelledError](../birdstamp/export_stage/video_export_cancelled_error.py) 返回保留目录；已经有规范化视频帧时尝试生成部分视频，只有源帧时报告源帧目录。调用方应展示恢复路径。创建线程池的工作线程在 `finally` 中负责停止提交和等待池结束。

`_run_ffmpeg_command` 管理 FFmpeg 子进程，stderr 写临时文件以避免管道填满阻塞，失败时读取有限尾部信息；取消先终止，必要时强制结束并等待退出。窗口、worker、线程池与子进程分别有明确所有者，不能仅停止进度 UI 就视为任务已结束。

「AVI 无压缩」（容器 `raw`）由 `_codec_args_for_options` 输出 `-c:v rawvideo -pix_fmt bgr24`，完整视频和取消后的部分视频共用这组参数。AVI 的未压缩 RGB 是 BGR 字节序的 BI_RGB DIB，使用 `rgb24` 时 FFmpeg 会警告文件不可读，解码后红蓝互换；FFmpeg 写入负高度的自上而下 DIB 并按 4 字节对齐行，因此画面不翻转，奇数宽度也正确。真实 FFmpeg 纯色帧编解码回归见 [test_video_export.py](../tests/test_video_export.py)，找不到 FFmpeg 时跳过。

### 视频重复播放

`VideoExportOptions.repeat_fps` 在主 FPS 那一遍之后按各自 FPS 追加完整序列。视频以恒定帧率编码，[video_repeat.py](../birdstamp/export_stage/video_repeat.py) 的 `build_video_repeat_timeline` 选取输出帧率：取各遍最高 FPS，若其 2–4 倍（不超过 120 FPS）能让所有遍整除则用该倍数（如 30/24 → 120），否则用最高 FPS 并按累计时间四舍五入，每遍时长误差不超过半个输出帧、每张至少 1 帧。`export_video` 在视频帧缓存就绪后于工作目录生成 `repeat_timeline/frame_%06d.png`（优先硬链接，不支持时复制），以输出帧率编码，编码结束即删除；渲染缓存仍一图一帧，增删重复遍或改 FPS 都可复用。取消时的部分视频仍按主 FPS 从已渲染帧生成。面板「重复播放」与 GIF 共用 [RepeatFpsEditor](../birdstamp/gui/editor_repeat_fps.py)，随视频导出状态的 `repeat_fps` 保存到工作区，旧状态恢复为只播放一遍；进度与完成提示展示各遍 FPS、输出帧率、帧数和时长。回归见 [test_video_repeat.py](../tests/test_video_repeat.py)。

### GIF 时长与高 FPS 语义

[gif_export.py](../birdstamp/gif_export.py) 的 `build_gif_frame_timing` 先生成 `GifFrameTiming`，`export_gif` 再按计划采样、统一尺寸并编码主文件及缩放变体。

- GIF 时间粒度为 10 ms。请求不超过 100 FPS 时保留所有输入帧，按累计时间量化每帧时长，避免逐帧取整累计误差；例如 24 FPS 使用不同的 10 ms 倍数时长组合。
- [GifExportPanel](../birdstamp/gui/editor_gif_panel.py) 保留 1–240 FPS 输入。超过 100 FPS 时按原始总时长采样到 100 FPS，部分输入帧不会进入 GIF，编码帧数会改变，不能再假设一张输入图对应一帧 GIF。
- 总时长通常与请求时长相差不超过 5 ms；非空片段最少是一帧 10 ms，极短片段受此下限约束。所有帧时长均非零，主输出与缩放变体复用同一时间计划。
- 重复播放：`GifExportOptions.repeat_fps`（`build_gif_frame_timing` 的 `repeat_fps`）在主 FPS 那一遍之后，按各自 FPS 把完整序列再追加若干遍，例如 15 张照片按 20 → 10 → 5 FPS 得到 45 个编码帧。每遍独立按上述规则量化/采样，`GifFrameTiming.segment_fps` 记录各遍 FPS，`effective_fps` 为整段平均值；`input_frame_count` 仍是输入图片数。编码准备时同一输入帧只解码、缩放和量化一次，准备缓存不随遍数增长。面板「重复播放」逐行添加（默认取上一遍 FPS 的一半，最多 16 遍），随导出偏好和工作区的 `gif_repeat_fps` 保存，旧工作区恢复为只播放一遍；CLI 用可重复的 `--repeat-fps`。回归见 [test_gif_timing.py](../tests/test_gif_timing.py)、[test_gif_export_panel.py](../tests/test_gif_export_panel.py)。
- `GifExportProgress` 的 `current` / `total` 使用计划编码帧数，另有 `input_frame_count`、`encoded_frame_count`、`requested_fps`、`effective_fps`、`duration_ms` 和变体序号。非 GUI 调用方也应展示实际 FPS 与时长；GUI 的进度和完成摘要已展示这些信息。

GIF 的 `_gif_output_batches` 按可用 CPU 和各版本整段调色板内存估计值分批，每批最多四个版本。`_encode_output_batch` 对每条源路径只解码一次，相同画幅共享量化工作，各版本用独立调色板副本并行编码。协调线程按主文件、微信版和各个缩小版本的原顺序替换目标。微信版超过大小限制时只缩小该版本重试。单版本的 `_prepare_gif_palette_frames` 按源路径去重，在有界线程池中完成 PNG 解码、尺寸归一化和 Pillow 默认的自适应 256 色量化，再按原时间表编码。每个变体只缓存每张源图的 P 帧（1 字节/像素），重复播放复用该帧，不重复量化；RGB 临时图处理后立即关闭。线程数取可用 CPU、8 线程上限、独立帧数和内存预算的最小值；预算为当前可用内存的四分之一、最多 2 GiB，探测失败用 512 MiB，按最大输入或输出画幅每像素 24 字节估算，因此微信小图也计入原 PNG 解码成本。进度在协调线程按已完成路径对应的时间表帧数累计；失败停止提交、等待在途任务并关闭已完成/未交接图像。GUI 和 CLI 共用该入口，不新增参数。回归 [test_gif_preparation.py](../tests/test_gif_preparation.py) 比较旧 RGB 编码与新 P 帧编码的完整 GIF 字节，并覆盖真实并发、重复量化次数、内存预算和异常清理。

当前 Pillow GIF 编码会在内存中保留本批变体的全部采样调色板帧。在途预算不代表整段 GIF 的总内存上限，编码器内部仍会为重复段创建帧副本。编码器可能合并相同帧，播放器也可能施加自身最小时长；上述进度表达导出的时间计划，不能用来假设文件必然包含同等数量的独立帧记录或所有播放器具有相同播放策略。日志 `gif export` 分开记录作业准备、渲染/帧缓存、GIF 编码耗时，`gif encode` 记录单版本路径的量化准备和最终写入耗时、线程数及独立帧数，用于区分 HIF 解码/渲染与后续编码瓶颈。

“缩小版本”首位的“微信表情”默认开启，默认值读取 `editor_options.json.default_gif_wechat_sticker`；选择随导出偏好和工作区的 `gif_wechat_sticker` 保存，旧工作区使用配置默认值。核心 `GifExportOptions.wechat_sticker` 为可选附加输出，不改变主 GIF 和比例版本；生成 `__wechat.gif`，初始长边最多 480 像素、不放大小图。`_save_wechat_gif_variant` 开启调色板优化，实际编码并检查文件大小；超出 5,000,000 字节时按面积估算下一轮尺寸、等比缩小重试，保留相同帧顺序和时间计划。只有通过大小检查的临时文件才原子替换目标，失败清理临时目录并保留原有微信版本；即使缩到 1×1 仍超限则明确报错，要求减少照片。体积限制采用十进制 5 MB，以同时满足 5 MiB 的上限。回归见 [test_gif_wechat.py](../tests/test_gif_wechat.py) 与 [test_gif_export_panel.py](../tests/test_gif_export_panel.py)。CLI 可用 `python -m birdstamp gif frame1.png frame2.png -o clip.gif --wechat` 对已渲染帧使用同一编码算法（按传入顺序，CLI 默认不附加微信版本）。

### 局部主体去抖动

按算法一键选区由 [region_recommendation.py](../birdstamp/image_dejitter/region_recommendation.py) 和 [RegionRecommendationPanel](../birdstamp/gui/region_recommendation_panel.py) 接入。基本方法由 [background_regions.py](../birdstamp/image_dejitter/background_regions.py) 先在抽样上求整组一致的运动层（RANSAC），再按格配额挑选并复核，整组不一致时报告可覆盖范围供接力；推荐进行中的草稿经 `EditorPreviewOverlayState.region_drafts` 画在画布上，不进入选区；可选 HRNet 鸟类部位识别目前实验性、默认关闭。局部分析恢复源坐标后复用现有导出。CLI `recommend-regions` / `bird-parts-model`、模型安装、缓存及验证边界见 [自动参考区](AUTO_REFERENCE_REGIONS.md)。

模型按钮由 [BirdModelStatus](../birdstamp/gui/bird_model_status.py) 后台完整性校验驱动：已校验模型禁用下载，文件属性变化触发重新校验，校验线程参与窗口关闭等待。

部位候选由 `Recommendation.candidates` 独立返回，`RegionCandidatePreview` 在预检前展示草稿，失败后仍保留诊断；显式采用才进入人工选区。`target_trajectory.build_target_trajectory()` 在推荐和完整分析前按时间构建只读目标鸟轨迹，局部重检消除有包含关系的重复检测框，独立多鸟竞争仍拒绝。并行局部跟踪只读取轨迹中的搜索位置，实际位移仍来自图像对应；相关模型/文件与轨迹版本参与缓存签名。


局部鸟体分析的候选变体由 [part_region_variants.py](../birdstamp/image_dejitter/part_region_variants.py) 在可信部位框内生成；[local_registration.py](../birdstamp/image_dejitter/local_registration.py) 提供 LK 失败后的 NCC＋平移 ECC 后端，独立核验唯一性、有效覆盖、反向匹配和分块共同运动。每个选区由 [analysis_window.py](../birdstamp/image_dejitter/analysis_window.py) 确定规范分析尺度，[aperture.py](../birdstamp/image_dejitter/aperture.py) 分类二维纹理/单向边缘/平坦，[region_measurement.py](../birdstamp/image_dejitter/region_measurement.py) 逐区测量，[translation_solver.py](../birdstamp/image_dejitter/translation_solver.py) 做孔径约束联合求解（电线只约束法向）。[subject_keyframes.py](../birdstamp/image_dejitter/subject_keyframes.py) 对固定参考失配的连续帧做链式关键帧：仍能直接匹配原参考的选区保持锚定，只有失配选区对最近可靠帧测量；双向链须一致才融合，单侧链受后验误差与 12 段上限约束，身份中断不跨越。回归见 [test_local_registration.py](../tests/test_local_registration.py)，真实结果与限制见 [自动参考区补充记录](AUTO_REFERENCE_REGIONS.md#34-的实现与限制2026-10-01-补充)。

独立序列管线通过 [recognition.py](../birdstamp/image_dejitter/recognition.py) 选择基本参考区匹配或高级局部主体识别。高级方法由 [SubjectLocalTracker](../birdstamp/image_dejitter/subject_local_tracker.py) 生成只含平移的源坐标观测，[subject_sequence.py](../birdstamp/export_stage/subject_sequence.py) 按人工关键帧分段并生成锁定/自然跟随计划，再复用 `ImageProcSequenceAlignStage` 的共同裁切输出。完整人工匹配成为后续片段关键帧；修改关键帧使旧链失效。算法不在 Qt handler 中运行，不创建另一套 YOLO。

基本方法可开启两段式稳定：[bird_follow.py](../birdstamp/image_dejitter/bird_follow.py) 在 `prepare_rigid_geometry` 求共同画幅前，把目标鸟相对已稳定背景的平滑趋势加到逐帧变换上；目标轨迹复用 [target_trajectory.py](../birdstamp/image_dejitter/target_trajectory.py)（构图跟随允许至多 2 张短漏检），计划写入 `subject_plans`。

[SubjectControls](../birdstamp/gui/editor_subject_controls.py) 在去抖动页提供方法/模式/窗口，使用全局设置和现有工作区恢复；真实点 DEBUG 复用 A/B 的源裁切映射，不进入导出。观测有独立 32 MiB 会话缓存，强度/模式变更可复用；整段计划、对应点及预览仍归现有磁盘缓存和 worker 所有。CLI `stabilize` 调用同一分析/导出核心。使用、坐标/失败语义和验证见 [局部主体稳定](SUBJECT_STABILIZATION.md)。

## 6. 工作区、自动保存与配置

照片列表区的「起始编号」默认读取 `editor_options.json.photo_start_number`（1），按当前列表顺序递增。无 Qt 的 [photo_numbering.py](../birdstamp/photo_numbering.py) 统一校验和计算；[PhotoListWidget](../birdstamp/gui/editor_photo_list.py) 同步编号列、显示角色与 `EditorPhotoInfo.editor_row_number`，排序、删除与追加后仍使用相同规则。模板的 `row_number` / `editor.row_number` / `editor.index` / `editor.sequence` 及 `index` / `sequence` / `seq` 别名均沿用现有 Editor provider。编号变化刷新当前预览上下文并使导出缓存失效，图片、GIF、视频作业采用同一 PhotoInfo 快照。设置保存在工作区 `editor_state.photo_start_number`，旧工作区恢复为 1；这是编辑器列表状态，不新增独立 CLI 参数。回归见 [test_photo_start_number.py](../tests/test_photo_start_number.py)。

[workspace.py](../birdstamp/workspace.py) 是不依赖窗口的 JSON 存取层。`serialize_workspace_path` 保存相对/绝对路径信息，`resolve_workspace_path` 优先使用可用的相对路径，再回退绝对路径。`read_workspace_json` 校验格式；`write_workspace_json` 在同目录写临时文件、flush/fsync 后原子替换，失败清理临时文件。

[editor_workspace.py](../birdstamp/gui/editor_workspace.py) 把 UI 状态映射为工作区：照片顺序与逐图覆盖、report.db 路径、当前/选中照片、排序、全局设置、导出与预览状态。

仅未命名工作区自动保存到用户配置目录的会话草稿；保存或打开已命名工作区后停止自动保存，编辑时标记 dirty，并在标题路径后显示 `*`。退出、新建、清空及打开其他工作区前，dirty 的已命名工作区通过原生 `QMessageBox` 提供保存／不保存／取消；手动保存成功才清除 dirty，失败或取消保留当前内容，退出确认在后台任务停止前执行且关闭重试不重复询问。照片列表「清空」与新建共用完整重置入口，清空照片、report.db、拼图及编辑设置，回到未命名工作区。空白草稿也参与启动恢复，避免清空后重新打开旧工作区；命名保存或加载成功会移除过时草稿。旧版含已命名路径的自动保存仍可恢复，但标为 dirty，等待用户决定是否写回。此功能仅管理当前 GUI 会话，不增加 CLI 参数；回归见 [test_workspace_restore_autosave.py](../tests/test_workspace_restore_autosave.py)。

恢复是异步流程：

1. `_restore_startup_workspace` 优先尝试自动保存，再尝试上次工作区。
2. `_restore_workspace_payload` 安装恢复上下文和待恢复队列；定时器驱动 `_process_workspace_restore_photo_batch`，按数量与耗时预算添加照片。
3. `_finish_workspace_restore_payload` 完成排序、选中项、元数据加载和剩余 UI 状态，清除恢复上下文后才重新允许保存。
4. 恢复期间，dirty 标记、自动保存和 `_save_workspace_to_path` 手动保存都受门控。中途关闭由 `_shutdown_workspace_autosave` 保留上一次完整 autosave、停止恢复定时器并屏蔽晚到回调，不能用半恢复的列表覆盖原工作区。

工作区的 `editor_state.sequence_preview` 保存有效分析签名及去抖动页/编辑或成片视图状态。工作区照片和参数全部恢复后，[_BirdStampDejitterMixin._restore_sequence_workspace_state](../birdstamp/gui/editor_dejitter.py) 交给原有单 worker 后台加载 [SequencePreviewCache](../birdstamp/gui/sequence_preview_cache.py)，不会重新跟踪已缓存的分析。缓存保存整组跟踪诊断、原生裁切几何、原图/成片快速位图和已生成的清晰帧；只从匹配文件及参数签名的完整 manifest 恢复，旧工作区、丢失/损坏/过期缓存仍可正常打开。未缓存的清晰帧按需生成。关闭清理内存时保留工作区缓存引用，恢复中途关闭沿用原有自动保存门控。

去抖动导出可选择保存原工作区并自动建立成片工作区。选项默认值来自 `editor_options.json` 的 `dejitter_export_new_workspace`，随 `editor_state.sequence_preview.open_export_workspace` 保存；启动导出时固定本次选项，成功清单来自核心 `sequence_export_targets`，不扫描输出目录。有效完成信号只记录清单，真实 `QThread.finished` 后才调用 [_BirdStampWorkspaceMixin._open_dejitter_export_workspace](../birdstamp/gui/editor_workspace.py)。它先原子保存原工作区和成片工作区，再复用现有增量恢复、选图和自动保存门控；原工作区保存失败或新文件创建失败均保留当前列表。未命名原工作区与新工作区存放在本次输出目录，同名自动加编号。[dejitter_export_workspace.py](../birdstamp/gui/dejitter_export_workspace.py) 独立构建成片工作区，保留模板/输出偏好，清空源照片的几何、参考区、手动匹配和缓存引用；按输出序号加载完整画幅并切回普通单图编辑。取消、过期及关闭时清除待切换状态。本功能处理当前窗口工作区，因此未新增 CLI 开关，核心图片导出 API 不变。真实 PNG/JPG 输出、工作区读回、延迟线程结束和保存失败回归见 [test_dejitter_export_workspace.py](../tests/test_dejitter_export_workspace.py)。

磁盘缓存位于用户配置目录 `cache/sequence_preview`；默认总预算 512 MiB（`editor_options.json` 的 `dejitter_disk_cache_mb`），最多保留 8 组，优先淘汰旧清晰帧和旧组，保留当前组的有界快速预览。临时桶在完整写入后发布，取消/磁盘故障不丢弃内存分析。缓存属于本机派生数据，移动照片或只复制 workspace 到其他机器需要重新分析。回归见 [test_sequence_preview_cache.py](../tests/test_sequence_preview_cache.py)。

[sequence_intersection.py](../birdstamp/export_stage/sequence_intersection.py) 从分析后的变换／整数像素框同时计算 `SequencePreview.intersection_box`（所有照片共同覆盖区域内的最大完整像素矩形，无共同区域为 `None`）及 `union_box`（包住所有照片完整画幅的最小整数外接框）。两者使用同一成片坐标系，未补边时外框可超出成片边界；交集沿用旋转安全插值边缘，完整范围保留原图所有四角。[SequencePreviewCache.load](../birdstamp/gui/sequence_preview_cache.py) 读取格式版本 2 至 6，要求当前分析签名、输入文件和几何校验通过。版本 2／3 只补算缺失范围，版本 4 起还核验外框几何。各版本都按当前分组内存预算和最长边 256 像素限制快速帧，超限时重新分析。鸟体识别缓存保留字符串签名和未检出的空值。主预览及 A/B 同时叠加橙色外框与青色内框；[SequenceBoundsOverview](../birdstamp/gui/sequence_bounds_overview.py) 始终按完整范围显示双框示意图，侧栏同时显示两组尺寸，已裁切成片也能比较两者。`intersection_export_sequence` 派生导出画布并平移两框坐标，保持预览结果与源变换不变，`export_aligned_sequence(..., intersection_only=True)` 仍经原管线一次原生采样。无共同区域时保留外框，仅禁用交集导出；部分分析两框都限于成功前缀。两个开关沿用工作区 `editor_state.sequence_preview.show_intersection / export_intersection`，默认值来自 `editor_options.json`，切换不影响分析签名、裁切遮罩或构图网格。回归见 [test_sequence_intersection.py](../tests/test_sequence_intersection.py)、[test_sequence_bounds.py](../tests/test_sequence_bounds.py)（独立源图逆变换穷举复核）。

[config.py](../birdstamp/config.py) 区分只读资源与可写状态：`resolve_bundled_path` 定位内置资源；`get_user_data_dir` 在源码版和打包版均返回同一平台用户目录；`get_config_path` 返回其 `Config/config.yaml`。macOS 配置目录为 `~/Library/Application Support/BirdStamp/Config`，Windows 为 `%APPDATA%/BirdStamp/Config`（缺失时依次回退 `%LOCALAPPDATA%`、`~/AppData/Roaming`），Linux 使用 `$XDG_CONFIG_HOME/BirdStamp/Config` 或 `~/.config/BirdStamp/Config`。模板经 [template_directory](../birdstamp/gui/editor_template.py) 进入同级 `templates`，运行状态和 `editor_autosave.birdstamp-workspace.json` 也位于配置目录；各版本直接复用已有用户配置，不自动合并或覆盖旧源码目录的运行状态。内置模板通过资源路径补缺，已有用户模板不覆盖。默认编辑选项来自只读的 [editor_options.json](../config/editor_options.json)。自动保存、导出状态和用户路径不应打包为发行默认值。

新工作区和 CLI 的内置默认模板为 [默认.json](../config/templates/默认.json)。旧工作区仍按保存的名称查找 `default.json`。若旧文件缺失，优先使用工作区内嵌的布局，仅保存旧名称的引用则使用「默认」。

## 7. 按功能定位入口与回归

「拼图」位于处理设置的「去抖动」之后，使用独立画布及 Overlay 文档。成图默认 3:4 竖版 1080 × 1440 px，比例/分辨率可选或自定义，宽高按所选比例联动。单元格自动计算：4/6/9/16 宫格和自定义宫格均分扣除间距与外边距后的画布，自定义分别设置横向列数、纵向行数（每边 1–64，总计最多 64 格），按从左到右、从上到下填图；舍入余数分配到相邻格；纵向按照片高宽比、横向按宽高比分配长度。所有排版支持完整显示或居中裁满，照片不拉伸，少图留空、多图报错；间距占满画布时明确报错。素材来自主列表所选/全部照片或文件选择器，顺序可独立调整；使用源照片，不隐式套用逐图模板和去抖动结果。PNG 透明素材保留透明通道后合成到指定背景。`CollageOptions` / `plan_collage` / `render_collage` 统一计算逻辑尺寸，预览最长边 1600，导出逐张解码原图。单张最多 64 张素材、6400 万像素、单边 32768 px，超过限制在分配画布前报错。

`CollageEditor` 复用 `OverlayPanel`、`OverlaySession`、`OverlayEditorDock` 添加图像/文字并拖动编辑；预览与 PNG/JPEG 导出使用同一 `build_scene` / `compose_scene`。拼图参数（包括自定义列数/行数）、路径、排序与 Overlay 文档存于 `editor_state.collage`，素材经过既有工作区资产去重机制内嵌。无拼图字段的旧工作区恢复为空拼图；单格尺寸版本在 worker 中计算原画布后迁移为自由比例的最终宽高，重新生成预览，再保存新参数，保留路径与叠加层。`CollageWorker` 单任务运行，参数变更取消旧请求、合并到最新版本，只有真实 `QThread.finished` 才交接；关闭窗口等待拼图线程及素材导入完成。导出用同目录暂存再原子替换，取消/失败保留已有目标，拒绝覆盖输入照片。CLI 示例：`python -m birdstamp collage a.jpg b.jpg --preset grid4 --width 1080 --height 1440 --fit contain -o 拼图.png`（`PYTHONPATH=SuperBirdStamp`）；自定义排版使用 `--preset custom --columns 3 --rows 2`，`--columns/--rows` 不与其他排版混用；`--overlays` 可读自包含 Overlay JSON；旧 `--cell-size` 仍支持原排版，不能与宽高参数同时使用。交互布局见[设计说明](../../docs/ui-design/birdstamp-collage.md)，回归见 [test_collage.py](../tests/test_collage.py)、[test_editor_collage.py](../tests/test_editor_collage.py)。

| 要修改的功能 | 首先定位 | 主要回归入口 |
| --- | --- | --- |
| 新格式、原图/预览解码 | [image_decoder.py](../birdstamp/decoders/image_decoder.py)、共享 [image_formats.py](../../app_common/image_formats.py) | [test_decode_image_for_preview.py](../tests/test_decode_image_for_preview.py)、[test_raw_decoder.py](../tests/test_raw_decoder.py)、[test_psd_decoder.py](../tests/test_psd_decoder.py) |
| 导入、切图、关闭线程 | [editor.py](../birdstamp/gui/editor.py) 及 worker | [test_editor_selection_preview.py](../tests/test_editor_selection_preview.py)、[test_editor_discovery_shutdown.py](../tests/test_editor_discovery_shutdown.py)、[test_editor_worker_lifecycle.py](../tests/test_editor_worker_lifecycle.py) |
| 列表排序、方向键兼容、刷新照片信息 | [editor_photo_list.py](../birdstamp/gui/editor_photo_list.py) | [test_editor_photo_list_sort.py](../tests/test_editor_photo_list_sort.py)、[test_photo_list_metadata_refresh.py](../tests/test_photo_list_metadata_refresh.py)、[test_editor_photo_list_navigation_compat.py](../tests/test_editor_photo_list_navigation_compat.py)、[test_sequence_preview_keys.py](../tests/test_sequence_preview_keys.py) |
| 模板字段、XMP 优先级、缓存失效 | [template_context.py](../birdstamp/gui/template_context.py) | [test_template_context_report_db.py](../tests/test_template_context_report_db.py)、[test_template_context_cache_invalidation.py](../tests/test_template_context_cache_invalidation.py) |
| 裁切、阶段顺序、去抖 | [pipeline.py](../birdstamp/export_stage/pipeline.py)、[editor_renderer.py](../birdstamp/gui/editor_renderer.py) | [test_image_pipeline.py](../tests/test_image_pipeline.py)、[test_retired_batch_composition.py](../tests/test_retired_batch_composition.py)、[test_video_export_dejitter.py](../tests/test_video_export_dejitter.py)、[test_editor_preview_grid.py](../tests/test_editor_preview_grid.py) |
| 图片目标名、并行写出 | [editor_exporter.py](../birdstamp/gui/editor_exporter.py) | [test_image_export_targets.py](../tests/test_image_export_targets.py) |
| GIF 时长、采样、缩放变体 | [gif_export.py](../birdstamp/gif_export.py)、[editor_gif_panel.py](../birdstamp/gui/editor_gif_panel.py) | [test_gif_export.py](../tests/test_gif_export.py)、[test_gif_timing.py](../tests/test_gif_timing.py) |
| 视频编码、帧缓存、取消、重复播放 | [export_stage/core.py](../birdstamp/export_stage/core.py)、[video_repeat.py](../birdstamp/export_stage/video_repeat.py)、[editor_video_panel.py](../birdstamp/gui/editor_video_panel.py) | [test_video_export.py](../tests/test_video_export.py)、[test_video_repeat.py](../tests/test_video_repeat.py)、[test_video_export_cleanup.py](../tests/test_video_export_cleanup.py)、[test_editor_video_worker.py](../tests/test_editor_video_worker.py) |
| 工作区恢复与配置路径 | [editor_workspace.py](../birdstamp/gui/editor_workspace.py)、[workspace.py](../birdstamp/workspace.py) | [test_workspace.py](../tests/test_workspace.py)、[test_workspace_restore_autosave.py](../tests/test_workspace_restore_autosave.py)、[test_birdstamp_config_paths.py](../tests/test_birdstamp_config_paths.py) |

## 8. 扩展步骤与验证方式

预览工具栏、模板预览和 A/B 视口的布尔显示选项及互斥工具统一使用共享 [ToggleToolButton](../../app_common/toggle_button.py)。选中态为蓝底白字/图标，包括编辑模式、原图/成片、RAW、焦点居中及工具栏中的裁切/焦点/鸟体框；面板中的双状态选项默认使用 QCheckBox，包括去抖动 DEBUG、成片范围框、视频安全框和循环播放。工作区继续通过原生 checked/toggled 语义恢复，不新增配置项。去抖动页的「编辑参考图」开关与工具栏「去抖动参考区」编辑模式共用选中状态；开启时定位参考图，关闭时切回选择模式。[_on_dejitter_analyze](../birdstamp/gui/editor_dejitter.py) 开始分析前切到选择模式并退出编辑参考图，切回编辑构图后仍保持选择模式。新开关遵守根 [AGENTS](../../AGENTS.md#unified-toggle-buttons) 的统一样式规范。

新增处理阶段时，先实现 `ImageProcStage`，提供选项/描述并接入阶段注册与顺序规范化；随后检查设置快照、逐图覆盖、工作区往返和缓存签名。同步实现预览的坐标/画布语义，最后检查 CLI 是否需要新增入口。阶段测试之外，应比较真实输出和预览裁切区域。

新增模板字段时，先定义规范字段、别名和 provider 候选，再更新路由与编辑器选项。使用来源冲突样本验证 XMP、文件、report.db 与 Editor 的优先级，覆盖中文、数值零和 sidecar 修改/删除后的缓存失效。需要写入时使用共享 XMP 接口并实际读回。

新增导出方式时，把编码选项、验证、进度和取消放在无窗口核心，GUI 只快照状态和展示结果。先定义输出/临时资源所有者，再接入线程和 UI；覆盖创建后立即失败、半途取消、已有目标文件与 worker 关闭窗口期。性能优化优先检查有界并发、可复用帧和重复解码，不把更多任务一次性堆入队列。

测试从仓库根目录使用共享虚拟环境；[pytest.ini](../../pytest.ini) 已提供仓库和 BirdStamp 导入路径。Windows PowerShell 示例：

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -m pytest SuperBirdStamp/tests -q
.\.venv\Scripts\python.exe -m pytest -q
```

macOS 使用 `.venv/bin/python3` 执行相同的 `-m pytest` 参数。先运行受影响的专项测试，再按根规则运行完整回归；改 Python 还需对实际变更文件执行 `-m py_compile`。涉及共享格式、XMP 或列表行为时，连同相关 `app_common/tests` 和 SuperViewer 受保护流程一起验证。

GUI 测试必须在构造窗口前将 `birdstamp.config.get_user_data_dir` patch 到临时目录，并按需隔离缓存。构造后才禁用保存不能防止启动读取或初始化真实配置。使用进程级强引用保留 `QApplication`，按实际状态/定时器/线程完成条件等待，不能只增加固定 sleep。自动保存、模板与导出状态的真实用户文件不应成为测试输入或清理对象；离屏测试也不替代 Windows/macOS 打包后启动验证。
## 独立更新器接入

两个应用的 [`entry.py`](../entry.py) 均提供 `--check-exiftool [--output 报告.json]`，根 [`exiftool_diagnostics.py`](../../exiftool_diagnostics.py) 在主窗口、工作区恢复及更新登记前核验真实 ExifTool 解析路径。macOS 必须命中模块内的工具，打包态还核对其真实路径位于当前 `.app`；系统安装、环境覆盖和包外符号链接不能掩盖缺失组件。诊断全程使用临时 HOME 和系统 PATH 并清除 PERL 环境变量（结束恢复），库树每个真实文件均须留在同一 ExifTool 目录；保留 EXIFTOOL_EXE/PATH 覆盖，以便明确拒绝外部回退。BirdStamp 复用 [`runtime_diagnostics.check_export()`](../birdstamp/runtime_diagnostics.py) 在临时目录验证 JPEG/PNG 实际导出、中文 EXIF 和自定义侧车 XMP，保持原图与侧车不变并关闭 stay-open 进程。完整 `--check-runtime` 在 macOS 打包态同样执行路径核验，防止本机 Homebrew 造成假阳性；两项诊断均不加载用户工作区。

Windows 合并构建将两个 EXE 放入 `SuperBirdTools/`。[`stage_windows_exiftool.py`](../../build_tools/stage_windows_exiftool.py) 在共享的 `_internal/` 中部署一份完整 ExifTool 并核对版本。[`pyi_rthook_cwd.py`](../scripts_dev/pyi_rthook_cwd.py) 用 [`get_app_resource_dir()`](../birdstamp/config.py) 定位 BirdStamp 的私有资源目录，并保留显式 `EXIFTOOL_EXE` / `EXIFTOOL_PATH` 覆盖。`SuperBirdStamp.exe --check-runtime --output <报告.json>` 在临时目录验证中文元数据的 JPEG/PNG 导出与 CPU 模型推理。`--export-only` 可单独检查元数据导出。

[`entry.py`](../entry.py) 在业务模块导入前进行 `SuperBirdUpdater.runtime.admit_startup()` 登记。`launch_gui()` 在窗口显示后接入更新菜单、后台检查及独立 IPC；图片/GIF、序列和视频导出中的实例拒绝更新退出。通过准备检查后冻结窗口输入，再调用原 `closeEvent`，保留工作区保存及线程/ExifTool 清理语义。

更新源、文件级下载、自更新隔离与失败恢复由 [SuperBirdUpdater](../../SuperBirdUpdater/README.md) 负责。源码启动不会自动更新，不改变照片导入/发送协议。

### 视口显示选项归属

主工具栏编辑按钮按「选择模式 → 调整裁剪框 → 编辑叠加层 → 去抖动参考区」排列；`_setup_edit_mode_buttons` 与 `_on_export_tab_changed` 共用 `_sync_edit_mode_button_visibility` 初始化及切页时的显隐：调整裁剪框、编辑叠加层仅在「图片处理」页显示，去抖动参考区仅在「去抖动」页显示。沿用普通编辑页与去抖动页各自的工具选择和参考区参数。

显式点击「调整裁剪框」时，`_on_edit_mode_changed` 将当前照片的「不裁切」比例切换为 9:16，复用 `_on_ratio_changed` 更新裁剪框、逐图参数及工作区自动保存。其它比例、其它照片和模板文件保持原值；静默恢复编辑模式不会改比例。这是 GUI 工具激活行为，CLI 继续使用已保存的裁切设置。回归见 [test_crop_adjust_default_ratio.py](../tests/test_crop_adjust_default_ratio.py)。

[PreviewViewportPanel](../birdstamp/gui/editor_preview_viewport.py) 复用共享 [ViewportOverlayTools](../../app_common/preview_toolbar.py)，将原主工具栏显示选项移入每侧：裁切遮罩/透明度、焦点框、鸟体框、构图线/线宽均独立；构图菜单一级列出类型单选，下方的滑动条与输入框同步设置 1–32 px 整数线宽。来源、原图/成片、焦点居中、适应、缩放也统一为图标。主工具栏只保留编辑工具、A/B 和视野同步。`_build_preview_overlay_options(controls)` 接受指定侧控件；无参数沿用 B 以兼容编辑与模板管线，A 显式传入自己的选项。工作区通过 `a_overlays` 保存 A，旧字段保持 B，旧工作区初始化两侧相同后各自调整。详细布局见 [AB_PREVIEW_LAYOUT.md](ux/AB_PREVIEW_LAYOUT.md)，回归见 [test_editor_viewport_toolbar.py](../tests/test_editor_viewport_toolbar.py)。纯交互控件无独立 CLI 参数。

### 用户选项页面扩展

[user_options_dialog.py](../birdstamp/gui/user_options_dialog.py) 与 SuperViewer 共用 [SettingsDialog / SettingsPage](../../app_common/settings_dialog.py)：公共对话框提供可拖动缩放的窗口、固定底部的确定/取消按钮，以及 `add_page(content, title, icon)` 页面注册接口；每页统一滚动、边距和左上对齐，表单按所需尺寸显示，放大不拉散控件，小窗口可滚动访问全部选项。底层 [SidebarTabWidget](../../app_common/sidebar_tabs.py) 负责顶部对齐的左侧 Tab、横排图标和文字，避免 macOS 原生竖向 Tab 的旋转错位（回归见 [test_settings_dialog.py](../../app_common/tests/test_settings_dialog.py)、[test_sidebar_tabs.py](../../app_common/tests/test_sidebar_tabs.py) 和[双应用布局测试](../../tests/test_shared_settings_dialog.py)）。BirdStamp 窗口默认 1200×900，为参考图展开后的完整表单预留空间；打开时按父窗口所在屏幕的可用尺寸缩小，并预留窗口边框空间，最小仍为 640×420，小屏通过页面滚动访问全部内容。共享外壳的默认尺寸保持 920×660。

现有安全区编辑器由 `_build_safe_area_page()` 构建：左侧为有限高度的组列表及紧邻的管理按钮，右侧按组名、边距矩阵、预览分区；预览图与横竖屏标题保持固定间距，不随窗口高度拉散。页面使用 QScrollArea 容纳小窗口或较大字体，确定/取消按钮始终位于滚动区域外。后续设置以独立 QWidget 页面通过 `add_page(page, label, icon)` 接入，沿用 Qt 的切页及键盘导航。安全区校验、保存失败留在窗口及取消不落盘行为不变；此布局调整无新增 CLI 参数。回归沿用 [test_safe_area_user_options.py](../tests/test_safe_area_user_options.py)。

安全区用户选项的参考图由 [safe_area_reference.py](../birdstamp/gui/safe_area_reference.py) 的 `ReferenceImageLoader` 单任务排队加载，`SafeAreaPreview` 按参考图原比例绘制图像、半透明遮挡和安全框。每组分别保存横/竖参考路径到 `platform_safe_area.reference_images`，由 `normalize_options` 清理悬空组、`save_options` 原子写入；只用于配置对照，不进入渲染参数或导出签名。复用 `decode_image_for_preview`，结果长边有界，请求版本过滤迟到数据，窗口 `done`/销毁显式关闭并等待实际 QThread 退出。纯示意图沿用紧凑高度，有图时增高预览，页面仍可滚动。回归见 [test_safe_area_reference.py](../tests/test_safe_area_reference.py)。

### 通用分组与 UI 设计

所有有标题参数组统一使用共享 [CollapsibleSection](../../app_common/collapsible_section.py)，包括去抖动的方式/选区/分析、模板管理的当前模板/预览、叠加层属性及其内容/布局/效果/自动行列组合、安全区列表/边距/参考预览。正文布局挂 `body`；[editor_collapsible.py](../birdstamp/gui/editor_collapsible.py) 只保留兼容导出、当前页尺寸策略和应用布局诊断。共享类自带 palette 样式，独立窗口也不依赖编辑器 QSS。折叠不改模型、参数与任务；属性三列仍由 `_PropertyColumnsScroll` 处理横向溢出、外层滚动处理纵向高度，收起的列应释放高度且参数保持。纯视图变更无 CLI 参数。设计与选型以根 [UI 规范](../../docs/ui-style.md) 和 [skill](../../.agents/skills/superbird-ui-design/SKILL.md) 为准，迁移覆盖见 [设计清单](../../docs/ui-design/unified-groups.md)。

### GIF 逐遍倒放

`GifExportOptions.repeat_reverse` 与追加的 `repeat_fps` 逐项对应（缺省正放）。`build_gif_frame_timing` 先独立量化各遍时长，再将倒放遍的采样索引映射为 `frame_count - 1 - index`；原始帧缓存与照片列表顺序保留。全部 GIF 尺寸与微信版共用该时间线。`GifExportPanel` 在各追加遍提供倒放复选框，导出偏好及工作区以 `gif_repeat_reverse` 保存，旧文件默认正放。CLI 示例：`gif a.png b.png --output out.gif --fps 20 --repeat-fps 10 --reverse-pass 2`；可多次指定追加遍编号。回归见 `test_gif_timing.py`、`test_gif_export_panel.py`。

底部柔和渐变背景由画布尺寸和渐变高度决定，不依赖文本图层存在、可见或非空；旧模板与 `overlays/render.py:build_scene` 共用这一语义，安全区下仍沿安全区底边布局。实心自动底板继续依赖文本范围，背景开关仍控制绘制。预览、CLI 与导出使用同一模板渲染入口，源帧缓存版本随修复更新。回归见 [test_template_overlay_banner_gradient.py](../tests/test_template_overlay_banner_gradient.py)。
