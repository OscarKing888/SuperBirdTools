# SuperViewer 架构与代码定位

文件转移屏障同时覆盖源和目标（原生 Keep Both 覆盖目标目录），归档在读取鸟名和获取 XMP 锁之前完成同步。目录完整快照由扫描 worker 维护，GUI 只更新变更行，离开目录只触碰 LRU。完整 EXIF 读取记录明确的成功状态，失败占位不会阻止后续恢复读取。

## 元数据 SQLite 首响应与后台同步

两款应用的用户元数据读写统一经共享 `MetadataStore`：内存/SQLite 快照先显示，源文件校验在后台执行；SQLite 事务提交后刷新界面，XMP 同步由持久 outbox 驱动。目录列表、普通信息、标签和完整 EXIF 使用明确完整性的快照，筛选仍只读内存。跨目录、跨应用和退出恢复、文件操作屏障及输出侧车规则见 [元数据服务说明](../../docs/metadata-store.md)，界面状态见 [设计与验证](../../docs/ui-design/metadata-sqlite-first.md)。下文旧解析缓存和历史基准描述的是后台验证层，不能作为 GUI 首响应耗时或待同步编辑持久化的依据。

本文按运行中的数据流说明代码入口，供新增功能和排查问题时定位。行为约束以仓库 [AGENTS](../../AGENTS.md) 和 [AI_CODING_RULES](../../ai_rules/AI_CODING_RULES.md) 为准；安装与使用见 [README](../README.md)。共享浏览器、XMP 和画布位于 `app_common` 子模块，同时服务 BirdStamp，修改时需检查两端调用。

删除成功后，共享 `FileListPanel._forget_trashed_metadata()` 只移除成功路径的元数据、标签、缩略图内存项及受影响目录快照；文件操作 worker 通过 `MetadataStore.invalidate_paths()` / `MetadataSQLiteCache.invalidate_paths()` 清理本机 SQLite 记录，读取代次拒绝迟到回填。`report.db` 保留只读及精确路径 tombstone。Viewer 的 `SuperViewerTaggedFileListPanel._reload_after_trash()` 使用 `_remove_trashed_paths_from_view()` 原地移除列表/缩略图行，保留剩余元数据、pixmap、过滤及排序，不再强制扫描目录或重启整批元数据读取。当前图片成功删除后，按显示顺序选择最近未删除前项；没有前项则选剩余首项，删空则无选择，当前项未删除则保留。删除失败的照片不清缓存；删除期间切目录仍清理原照片缓存，不重载无关目录。BirdStamp 保持默认重载行为。回归见 [`test_delete_selection.py`](../tests/test_delete_selection.py) 和共享 `test_metadata_memory_cache.py`、`test_directory_snapshot.py`、`test_metadata_sqlite.py`、`test_metadata_store.py`；此交互无新增 CLI。

## 1. 启动与模块边界

[`entry.py`](../entry.py) 的 `--check-exiftool [--output 报告.json]` 在主窗口与更新登记前运行根 [`exiftool_diagnostics.py`](../../exiftool_diagnostics.py)。macOS 检查真实解析结果必须是模块自带 ExifTool，打包态还须位于正在运行的 `.app` 内；Homebrew、环境覆盖或包外符号链接均不能替代缺失组件。诊断隔离 PERL 环境、HOME 与 PATH 并核对整个库树没有包外依赖，保留 EXIFTOOL_EXE/PATH 以拒绝实际外部覆盖。临时样本经过 `PhotoMetaDataXMP` 中文侧车写入、ExifTool 读回及 [`export_image_png()`](../superviewer/image_png_export.py) 实际 PNG 导出，核对原图和侧车未改，结束显式关闭 stay-open 进程；不构造主窗口或读取用户工作区。源码可执行 `python SuperViewer/entry.py --check-exiftool`，打包检查由 `build_tools/macos_exiftool.py` 在系统路径隔离后调用。

Windows 下，`main.py` 在导入任何 Qt 控件前调用 [`preload_windows_runtime()`](../superviewer/windows_runtime.py)，预加载系统 `System32` 的 MSVC 运行库并保留句柄，避免 Qt 附带的旧运行库导致随后在识鸟/清晰度工作线程加载 Torch 时出现 `c10.dll / WinError 1114`。包入口的提前导入及无父包的脚本入口都经过此处；Torch 仍按需加载，非 Windows 跳过。回归见 [`test_windows_runtime.py`](../tests/test_windows_runtime.py) 的独立进程 Qt → Torch/Ultralytics 工作线程检查。已经启动的旧进程须完全退出后重启。

后台异常通过共享 [`log.py`](../../app_common/log.py) 的 `_Logger.exception()` 将原始 traceback 写入轮转日志；窗口打包态 `sys.stderr=None` 也必须正常工作。对焦点的 `report.db` 只读回退遇到数据库锁定时，关闭连接、记录错误并返回无焦点结果，不能因日志接口缺失让异常逸出 `QThread.run()`。回归见 [`test_focus_report_lock.py`](../tests/test_focus_report_lock.py)（真实 SQLite 排他锁、独立进程 Qt 线程）及共享 `test_log_exception.py`。

[`main.py`](../main.py) 的 `main()` 加载运行选项与应用身份，建立支持 macOS FileOpen 的 `QApplication` 并安装[套件中文对话框翻译](../../app_qt_language.py)，处理已有实例转发，安装主题，再创建 `MainWindow`。`SingleInstanceReceiver` 和 FileOpen 回调最终进入 `_on_received_file_list()` / `_open_received_file_list()`；普通启动恢复上次目录。窗口组装、信号接线、文件操作及关闭协调由 `MainWindow` 负责。

| 层 | 主要入口 | 职责 |
| --- | --- | --- |
| 窗口协调 | [`main.py`](../main.py)：`MainWindow` | 目录、列表、预览、信息页的连接；编辑回调、焦点任务、关闭状态 |
| 目录与列表 | [`_directory_browser.py`](../../app_common/file_browser/_directory_browser.py)、[`_panel.py`](../../app_common/file_browser/_panel.py) | 目录选择、报告范围、实际路径解析、过滤、选择、导航、剪贴板与缓存 |
| Viewer 列表扩展 | [`tagged_file_list.py`](../superviewer/tagged_file_list.py)：`SuperViewerTaggedFileListPanel` | 标签库、标签/镜头过滤、标签历史、共享元数据标签快照、Viewer 快切开关、只读缓存 provider |
| 数据模型与后台任务 | [`_models.py`](../../app_common/file_browser/_models.py)、[`_workers.py`](../../app_common/file_browser/_workers.py)、[`_thumbnail.py`](../../app_common/file_browser/_thumbnail.py) | 列表/缩略图模型，扫描、元数据、路径查找和缩略图任务 |
| 预览 | [`preview_panel.py`](../superviewer/preview_panel.py)：`PreviewPanel`；[`viewer_ab_preview.py`](../superviewer/viewer_ab_preview.py)：`ViewerABPreview`；[`canvas.py`](../../app_common/preview_canvas/canvas.py)：`PreviewCanvas` | 面板决定加载策略和线程交接；A/B 控制激活侧、工具行及视野联动；画布负责缩放、平移、构图线、焦点叠加和输出 |
| 焦点 | [`focus_box_loader.py`](../superviewer/focus_box_loader.py)、[`focus_preview_loader.py`](../superviewer/focus_preview_loader.py) | 来源选择、不同格式的元数据提取、方向变换、报告保底 |
| 右侧信息页 | [`image_info_tab_widget.py`](../superviewer/image_info_tab_widget.py) 及各 `image_info_tab_*` | 活动页按需刷新；信息编辑、标签管理、异步 EXIF 表 |
| 标签模型/命令 | [`photo_tags.py`](../superviewer/photo_tags.py)、[`photo_tag_commands.py`](../superviewer/photo_tag_commands.py) | 配置树、XMP subject 读写、逐照片逆操作 |
| 元数据编辑同步 | [`metadata_edit_sync.py`](../superviewer/metadata_edit_sync.py)：`sync_saved_xmp_edit()` | SQLite 提交成功后，将字段快照映射回列表及标签缓存 |
| 主题与设置 | [`ui_theme.py`](../superviewer/ui_theme.py)、[`paths_settings.py`](../superviewer/paths_settings.py) | 系统深浅色、语义颜色、资源路径、窗口状态与上次目录 |
| 鸟清晰度检测 | [`bird_sharpness_controller.py`](../superviewer/bird_sharpness_controller.py)：`BirdSharpnessController`；算法包 [`bird_sharpness`](../../bird_sharpness/)（头部方向运动检查：[`head_direction.py`](../../bird_sharpness/head_direction.py)）；字段 [`bird_sharpness_fields.py`](../../app_common/bird_sharpness_fields.py) | 目录树/文件右键菜单 → 协调线程把每张照片的 `BirdSharpnessAction` 提交到共享 `BrowserWorkPool`（`WorkKind.ANALYSIS`，低优先级并行；进度窗口 [`bird_sharpness_progress.py`](../superviewer/bird_sharpness_progress.py) 显示逐线程负载和分阶段计时（`bird_sharpness.timing.TimingStats`，每张的 `PhotoTiming` 由控制器在 GUI 线程汇总）；右键「查看清晰度计算过程…」以只读 `BirdSharpnessTraceAction` 计算并在 [`bird_sharpness_trace_view.py`](../superviewer/bird_sharpness_trace_view.py) 逐步展示；批量检测与计算过程窗口共用 `AnalysisParams` 和同一个参数表单 [`bird_sharpness_params_form.py`](../superviewer/bird_sharpness_params_form.py)（检测模型/SAM 精修/增强找鸟/分块，模型确认后下载到用户模型目录）；顶部常驻「＋ 添加模型（实验）」在结果就绪后可用，复用模型链的添加动作，空链或全部关闭后仍可重新打开；「参数」页模型旁的「预览」也可在窗口右侧的模型链 [`model_preview.py`](../superviewer/model_preview.py)（`ModelChainHost` 停靠多个 `ChainStage`）末尾加一个窗口：每个窗口选 YOLO/SAM 模型并切换参数，输入为上一窗口结果（逐框放大、只留轮廓，或抠出这些像素成一张新图再运行）、计算过程的鸟或原图（SAM 画框与点选），结果依次传给下一窗口；模型串行运行，复用窗口的已解码图像；控制器给窗口挂 [`model_chain_state.py`](../superviewer/model_chain_state.py) 的 `ModelChainStore`，链的每次改动（含停靠窗口宽度、浮动窗口的位置和大小）写入用户目录 `model_chain.json`，下一个计算过程窗口拿到首个计算过程后重建；窗口的「测清晰度」用 `preview.analysis_input` 把结果裁成临时图和 `GivenBirds`，控制器 `show_trace_for_given` 开新计算过程窗口，`BirdSharpnessTraceAction(given_input=…)` 不解码、不识别，直接测这些鸟）→ 写 XMP → `sync_metadata_edit_for_path()` 刷新列表「鸟清晰」列、缩略图底栏与信息页。算法与字段见 [鸟清晰度检测](../../docs/bird_sharpness.md) |
| 鸟体显示 | [`bird_body_controller.py`](../superviewer/bird_body_controller.py)、[`bird_body_worker.py`](../superviewer/bird_body_worker.py)、[`bird_body.py`](../superviewer/bird_body.py) | 停留选中 → 共享池 `BirdBodyAction` → 有版本及源指纹的 XMP 缓存 → 各视口按实际像素几何绘制，长按仅查内存 |
| 计算连拍信息 | [`burst_info_controller.py`](../superviewer/burst_info_controller.py)：`BurstInfoController`；规则 [`app_common/burst_info.py`](../../app_common/burst_info.py) | 目录树右键 → 参数对话框（最低连拍速度 FPS、每组最少张数；原生小数输入与厂商档位菜单，默认 4 FPS；[档位与换算](burst_fps_presets.md) 由 `burst_fps.py` 管理）→ `BurstInfoWorker` 用共享 ExifTool 批量读亚秒拍摄时间 → `plan_bursts()` 按目录分组编号 → `write_burst_plan()` 写 XMP `burst_id`/`burst_position` → `sync_metadata_edits_for_paths()` 一次刷新「连拍」列与分组底框 |

`image_info_tabs.py` 与共享 `_browser.py` 是兼容导出入口。新功能应定位到具体实现模块，避免往兼容文件继续堆逻辑。`main.py` 保留部分供已有脚本使用的导出；移动模块时要检查这些调用。

应用身份由根 [app_metadata.json](../../app_metadata.json) 经 [load_app_identity](../../app_identity.py) 读取，包入口导出 `APP_INFO` / `__version__`，窗口标题和 Qt 应用名使用同一对象。源码配置保存主次版本，`load_app_identity()` 自动追加 HEAD 前 8 位；打包时所有 spec 经 [prepare_build_metadata](../../build_tools/set_build_version.py) 收集 `build/version/app_metadata.json` 的完整版本，包内无需 Git，且构建不修改源码配置。应用自己的 [about.cfg](../about.cfg) 仅管理 About 内容与图片，共享 [config.py](../../app_common/about_dialog/config.py) 处理覆盖和路径，[AboutDialog](../../app_common/about_dialog/dialog.py) 负责屏幕边界、自适应换行和滚动。只读启动检查 [about_diagnostics.py](../../about_diagnostics.py) 通过 `entry.py --check-about` 调用应用实际配置入口，不构造主窗口或恢复工作区。

源码版和打包版的可写配置统一存放在用户状态目录的 `Config` 子目录：macOS 为 `~/Library/Application Support/SuperViewer/Config`，Windows 为 `%APPDATA%/SuperViewer/Config`（无 APPDATA 时沿用 home 回退），其他系统为 `~/.superviewer/Config`。[`paths_settings.py`](../superviewer/paths_settings.py) 管理 `super_viewer.cfg`；共享 [`superviewer_user_options.py`](../../app_common/superviewer_user_options.py) 管理 `SuperViewerUser.cfg` 和平台路径解析。已有用户配置优先，缺失时兼容读取旧程序目录/内置配置，保存只写用户目录；不覆盖或删除旧文件。最近目录、归档与降噪历史保持原用户状态路径。只读 About、图标和照片目录内的标签配置仍按原资源/目录作用域解析。回归见 [test_config_paths.py](../tests/test_config_paths.py) 和 [test_superviewer_config_paths.py](../../app_common/tests/test_superviewer_config_paths.py)。

## 2. 目录选择到可见列表

文件夹改名在共享 `meta_disk_cache.directory_file_operation()` 的短暂连接保护范围内执行，释放 Windows 下目录内的 SQLite 缓存句柄；过期缓存请求不会复建旧目录。成功后登记实际照片路径别名，报告查询跟随连续别名匹配新路径，原始报告字段和数据库保持只读。共享覆盖见 `app_common/tests/test_directory_file_operation.py`。

目录右键“重命名文件夹…”由 `DirectoryFileController` 调用无 Qt 的 `native_file_transfer.rename_directory()`，复用目录名校验，拒绝覆盖与根目录改名；执行前检查目录内已知照片编辑输入。`ViewerDirectoryBrowser.directory_renamed()` 增量更新已加载子树路径并保留选中和展开；当前浏览目录在改名目录内时沿新路径加载，父目录列表按需刷新，无关目录不切换。照片与 XMP 随目录整体移动，report.db 只读，失败明确提示。回归见 [`test_directory_rename.py`](../tests/test_directory_rename.py)，交互见[目录操作设计](../../docs/ui-design/viewer-directory-file-operations.md)。

元数据工作线程按小批返回时，`SuperViewerTaggedFileListPanel._on_metadata_batch_ready()`
只更新本批照片的标签缓存；目录标签缓存的完整性由 `_on_metadata_loader_finished()` 在当前
加载器结束时核对一次，拒绝旧加载器和退出后的回调。不能在每批或单张标签查询中重新
标准化并遍历 `_all_files`，否则递归大目录会让 GUI 队列积压数十秒。回归见
`test_photo_tag_concurrency.py::test_large_directory_tag_batches_do_not_rescan_listing`（25,682 张、每批 8 张）。

Viewer 通过 `FileListPanel.show_cut_state` 启用待剪切反馈：共享 [`FileCutState`](../../app_common/file_browser/_cut_state.py) 监听系统剪贴板，只解析内部剪切 payload 的源路径与旧显示路径，查询已缓存的实际路径，不访问文件系统。两个模型通过 `_CutPendingRole` 提供同一状态；[`ThumbnailItemDelegate` / `CutFileNameDelegate`](../../app_common/file_browser/_models.py) 分别将照片淡化到 40% 不透明度并叠加“待剪切”、给列表文件名前加提示及斜体。选中边框、鸟名/评级和原排序值不变。剪贴板更新只重绘视口，切目录、排序、筛选、图片异步到达和多窗口保持一致；复制其他内容、清空剪贴板或成功剪切粘贴恢复普通状态，事务失败保留提示。共享浏览器默认关闭此显示能力，BirdStamp 外观不变；不新增持久化设置或 CLI。回归见 [`test_cut_state.py`](../tests/test_cut_state.py) 和共享 [`test_file_browser_cut_state.py`](../../app_common/tests/test_file_browser_cut_state.py)。

目录标题栏的“包含子目录”复选框默认开启，状态通过 [`paths_settings.py`](../superviewer/paths_settings.py) 的 `include_subdirectories` 保存到用户配置。`MainWindow._on_include_subdirectories_changed()` 更新共享 `FileListPanel.set_include_subdirectories()` 后，沿用目录切换流程取消旧扫描、清空旧预览并刷新当前目录。关闭时，普通扫描、report.db 范围筛选、旧路径补充、空报告回退和视频枚举都只保留当前目录；文本/评级/标签过滤及刷新继续遵守该范围。共享目录组件仅在宿主显式传入 `include_subdirectories` 时显示此控件，BirdStamp 保持原有界面与默认扫描行为。此项为浏览界面偏好，无新增 CLI。

共享 `DirectoryBrowserWidget._on_dir_context_menu()` 提供“复制完整路径”，取右键节点的绝对路径写入剪贴板，不触发目录选择；空白处和占位节点不显示菜单。宿主通过 `add_context_menu_extender(callback(menu, path))` 追加目录动作（如鸟清晰度检测、计算连拍信息），文件列表/缩略图菜单对应 `FileListPanel.add_file_context_menu_extender(callback(menu, paths))`；扩展回调异常只记日志，不影响菜单。

Viewer 的 [`DirectoryFileController`](../superviewer/directory_file_controller.py) 增加目录右键“新建子目录…”和文件拖到目录：名称输入后增量插入子节点并保留当前浏览位置；列表/缩略图的多选以实际源文件和严格同名 XMP 组成系统批次，默认移动，实体 Ctrl 复制。专用 [`file_drag_views.py`](../superviewer/file_drag_views.py) 通过共享视图工厂接入，仅增加拖动标志与原生 QDrag，目录目标按主题描边、悬停展开并边缘滚动，空白/占位/外来拖动不接收；共享浏览器和 BirdStamp 默认不变。无 Qt 核心 [`native_file_transfer.py`](../superviewer/native_file_transfer.py) 使用 Windows Shell / macOS Finder Apple Event，系统负责冲突、进度与取消，后台线程由主窗持有到真实结束；部分完成按实际源文件是否存在更新只读报告缓存、预览、标签历史和当前目录，不改 report.db。macOS 包含 Finder 自动化说明与 entitlement，权限拒绝明确反馈。仅 UI 系统文件操作，无新增 CLI；原有粘贴/归档不变。设计、系统接口依据和覆盖见[目录操作设计](../../docs/ui-design/viewer-directory-file-operations.md)与 [`test_directory_file_transfer.py`](../tests/test_directory_file_transfer.py)。

拖放移动的撤销/重做使用 [`file_move_history.py`](../superviewer/file_move_history.py) 的有界会话日志（最多 100 批），记录系统实际完成的原名、无覆盖移动；同卷按文件身份确认，跨卷在 worker 用内容摘要验证。`MoveReplayWorker` 验证源身份、空闲目标和目录后仍调用系统移动；当前 XMP 随照片往返，取消/失败保留已完成逆操作及可重试余项，复制/空操作不破坏历史。覆盖或系统改名等无法确认完整还原的结果明确提示、不伪造历史。恢复实际路径后解除对应报告会话删除标记并重新读取报告，保留其它路径标记，数据库只读。[`FileMoveHistoryActions`](../superviewer/file_move_actions.py) 的“撤销移动 / 重做移动”由编辑菜单和目录右键共用，执行中禁用；标签和文本撤销入口不变。覆盖见 [`test_file_move_history.py`](../tests/test_file_move_history.py)。

目录菜单的“粘贴到此文件夹”由 `DirectoryFileController.paste_to_directory()` 固定右击目标，
复用剪贴板解析及 `NativeTransferWorker` 的系统复制/移动、XMP、撤销和关闭生命周期。
保留当前浏览位置，剪切全批（含 XMP）成功且剪贴板代次未改变才清除剪贴板；外部文件 URL
按复制处理。原列表粘贴事务不变。拖动视图通过
[`file_drag_feedback.file_drag_cursor()`](../superviewer/file_drag_feedback.py) 注册“＋ 复制 / → 移动”
光标，Qt 按目标实际接受动作切换，无效目标使用系统禁止提示。绘制只依赖主题、字体和 DPR，
无新增图片读取或全局光标状态；回归见 [`test_directory_paste_feedback.py`](../tests/test_directory_paste_feedback.py)。

Viewer 的列表/缩略图由 [`file_context_menu.build_file_context_menu()`](../superviewer/file_context_menu.py) 组装分组菜单：顶部依次为复制、粘贴、剪切，分隔线后紧接复制/粘贴鸟名，再用分隔线与“珍禽入册”、星级和标签区分；“鸟种信息”“拍摄信息”“分析与处理”收纳控制器动作；“发送到”“定位文件”收纳外部应用与路径操作，删除独立置底。控制器用 `@file_menu_group("bird", order=10)` 声明分组和组内顺序（另外两组为 `capture` / `process`），进度/停止入口随所属功能归组；未声明的扩展仍在主菜单，空组隐藏。动作仍使用共享浏览器和控制器原有实现，保留多选、实际源路径、快捷键及禁用状态；不改变 BirdStamp 菜单。复制/粘贴鸟名快捷键为 macOS `⌘⇧C` / `⌘⇧V`、Windows `Ctrl+Shift+C` / `Ctrl+Shift+V`，菜单显示与 `tagged_file_list._install_species_shortcuts()` 共用 `species_shortcut_sequence()`；仅照片列表/缩略图自身有焦点时启用，过滤框和行编辑器不触发，关闭后及无选择时不操作。复制优先当前选中的照片，粘贴复用原有快照/XMP 流程作用于全部选中照片，禁用按键自动重复。回归见 [`test_species_shortcuts.py`](../tests/test_species_shortcuts.py)。菜单及子菜单增加条目上下留白与分隔线间距，显式用主题 Highlight/HighlightedText 绘制悬停和键盘选中态，禁用项不高亮；根菜单拥有独立 `QProxyStyle`，将整个菜单树的子菜单展开等待设为 100 ms，不修改应用全局样式。菜单展示鸟名只取报告/内存缓存，通过共享 `_get_species_payload_for_path(allow_metadata_read=False)` 避免缺失鸟名时同步查询 EXIF；真正复制仍读取最新侧车及兼容回退。性能探针记录 `[context-menu] build_ms`。常用入口用随主题/状态绘制的 Qt 线条图标，无额外图片资源；现有 `collect_submodules("superviewer")` 收集新模块。此变更仅涉及菜单呈现，无 CLI 或算法流程变化。

```mermaid
flowchart TD
    D[DirectoryBrowserWidget.directory_selected] --> M[MainWindow._on_directory_selected]
    M --> L[TaggedFileListPanel.load_directory]
    L --> K[内存 / SQLite 目录快照]
    K --> A
    L --> S[后台 DirectoryScanWorker 校验 / 报告修复]
    S --> A[_apply_directory_listing_result]
    A --> V[过滤数据集 → 列表模型 / 缩略图模型]
    V --> P[file_selected → 预览与活动信息页]
    A --> B[MetadataLoader：SQLite 快照先发，后台校验]
    B --> C[校验来源和本地编辑状态 → 更新缓存]
    C --> T[计时器分批更新行和过滤结果]
    C --> I[当前信息页局部刷新]
```

`SuperViewerTaggedFileListPanel.load_directory()` 先切换标签配置范围、取消旧标签请求，再调用共享 `FileListPanel.load_directory()`。共享层负责复用同根报告缓存、扫描范围和取消旧任务；`_apply_directory_listing_result()` 拒绝过期目录结果，建立 `_all_files`、报告映射与视图。Viewer 在这里建立同目录同名 RAW/HEIF 的焦点来源索引。

Viewer 切换目录前通过 `_remember_directory_selection()` 保存活动列表/缩略图的当前照片路径和显示行号；无 Qt 的 [`DirectorySelectionCache`](../superviewer/directory_selection.py) 按规范化目录路径保存最近 256 个目录，使用 LRU 淘汰，仅当前窗口会话有效。两种视图共用同一照片记忆，切换视图继续沿用共享选择同步。返回目录时，`_select_first_file_if_needed()` 等活动模型分批填充和排序完成，优先按路径恢复原图；若原图被外部删除或过滤，则把旧行号限制在新列表范围内并查找邻近有效源文件，全部不可用时保持无选择。报告旧路径仍通过原有只读实际源路径解析验证，不保存 Qt 索引；有界目录快照先恢复列表，随后扫描纠正外部变化。

恢复沿用原有滚动机制并只提交一次正常预览选择；用户在填充期间主动选图、外部指定待选文件以及删除后选前一张的行为优先。中途切走时空模型不覆盖目录记忆，扫描仍由共享请求代次拒绝过期结果。此功能属于浏览会话状态，无新增配置、控件或 CLI。回归见 [`test_directory_selection_memory.py`](../tests/test_directory_selection_memory.py) 与删除选择测试。

报告模式保留整个根目录的 `_report_full_cache`，当前目录只是它的一个范围。`report.db.current_path` 可能仍指向 XMP，或照片实际已移动：[`_browser_core.py`](../../app_common/file_browser/_browser_core.py) 的报告路径规范化、范围筛选、实际路径缓存负责这种兼容。不要把原始报告路径、实际源图路径和预览 JPEG 路径合成一个可变字段，也不要回写报告修复路径。

多报告目录通过 `_build_report_scope_maps_for_files()` 按文件所属报告范围建立 `_IndexedReportCache` 路径索引；未命中的旧路径不能为每张照片重新遍历整份报告。索引随目录缓存保存和释放，保留同名照片的完整路径区分。扫描 worker 分别报告文件枚举与报告匹配进度，记录报告读取、文件枚举、报告匹配耗时，并在匹配期间响应取消。

目录切换先恢复可用目录快照，再启动可取消的新扫描；旧扫描取消后仍由面板持有，直到其真正的 `QThread.finished` 被处理。扫描进度和结果校验 worker 身份，排队的列表应用还校验请求代次，防止 A → B → A 时旧 A 的结果覆盖新请求。窗口关闭也等待这些扫描完成交接。

`FileTableModel` / `FileTableSortProxyModel` 和 `ThumbnailListModel` 展示同一套过滤数据。文本、评级、精选、排除、焦点及标签条件组合后重建数据集，不靠逐行隐藏控件。过滤栏通过 [`FilterFlowLayout`](../superviewer/filter_controls.py) 按实际字体与可用宽度换行，依次显示镜头、鸟种名、稀有度和标签下拉。镜头过滤是最前的可搜索下拉框：每次展开时从当前列表全部照片（不受其它过滤影响）的 `_meta_cache` 镜头型号汇总选项和张数，加载过程中不做额外工作；当前选中的镜头即使不在新列表中也保留为 0 张选项，便于看到和清除。编号列只表示当前自然顺序。列表模式不触发缩略图工作；缩略图模式依据可见区域加载。连拍分组底框由两个模型共享的 `_BurstGroupMixin` 按模型行序惰性计算（同目录 + 同 `burst_id`、至少 2 张），两种配色交替；列表模式走 `BackgroundRole`，缩略图模式由 `ThumbnailItemDelegate` 读取 `_MetaBurstGroupRole` 画色带。`_apply_filter()` / `_rebuild_views()` 调用 `_sync_burst_group_display()`，任何过滤（含标签过滤）激活时关闭底框。

Viewer 缩略图由 [`BirdThumbnailModel` / `BirdThumbnailDelegate`](../superviewer/thumbnail_metadata.py) 扩展共享模型与委托：照片下方固定鸟名、稀有度/IUCN 徽章、筛片状态三层，文件名和连拍编号仍独立置底；128 档也显示鸟名，长文本省略后可悬停查看完整鸟名、等级、已保存拼音与地点。徽章复用 `metadata_badges` 的配置和来源校验，缺失等级留空、0 分有效。标题字段解析与列表一致，初次加载和增量修改都会更新。`FileListPanel.thumbnail_model_class` / `thumbnail_delegate_class` 提供宿主扩展点，`ThumbnailItemDelegate.grid_size()` 将新增的 52 px 同时加到卡片与信息区高度，保留照片显示尺寸；滚动步长跟随新网格。绘制只读缓存，无逐项控件或文件读取，共享默认布局及 BirdStamp 不增加身份行。悬停通过模型 ToolTipRole 取得完整信息；测试见 [test_thumbnail_metadata.py](../tests/test_thumbnail_metadata.py) 与 [test_thumbnail_species_metadata.py](../../app_common/tests/test_thumbnail_species_metadata.py)。

`DirectoryScanWorker.run()` 在照片扫描、报告路径修复及视频补充完成后，统一按不区分大小写的文件名排序，仅在同名时按完整路径区分。缩略图与列表默认文件名升序因此一致，慧眼选鸟移动照片到不同分类目录后，目录名不会打断相机文件名顺序；筛选保持该顺序。此规则使用当前文件名，跨相机或编号回绕时可在列表中按拍摄时间排序。

两种视图共用 `FileListPanel._tree_last_sort_column` / `_tree_last_sort_order`。Viewer 的缩略图排序栏由 `show_thumbnail_sort_controls` 启用，可选现有列表字段及升降序，并与表头双向同步；共享浏览器默认不显示此栏。排序键位于 [`_models.py`](../../app_common/file_browser/_models.py) 的 `file_sort_key()`，同值按文件名、完整路径稳定排序。缩略图从元数据缓存计算顺序，不依赖隐藏列表是否已填充；`ThumbnailListModel.reorder_paths()` 原地重排并映射持久索引，保留多选、当前项和已解码图片。筛选重建、视图切换与元数据批次完成后使用当前排序，后台每个元数据小批不触发全量重排。此功能仅管理窗口内浏览顺序，不增加 CLI 或持久化设置。回归见 [视图排序](../../app_common/tests/test_file_browser_view_sort.py) 和 [排序栏](../tests/test_thumbnail_sort_controls.py)。

`MetadataLoader.metadata_batch_ready` 进入 `_on_metadata_batch_ready()` 后先更新模型缓存，再经 `_enqueue_meta_apply()` / `_apply_meta_batch_tick()` 按数量和时间预算更新行。结果槽只入队，由定时器合并小批；批量应用以 `notify_burst_groups=False` 保留分组失效/重算、用视口重绘更新底色，避免整表背景信号反复穿过排序代理。普通单次模型编辑仍通知全部受影响行。新增字段应补齐缓存解析和模型显示，不能在结果槽里同步循环更新整目录控件。元数据排序或异步填表后的延迟定位保留列表横向滚动位置，避免在查看拍摄参数或评分时被带回第一列。

HIF/HEIF/HEIC 即使已有完整报告或 XMP 拍摄字段，仍在 `MetadataLoader._read_metadata_batch()` 的后台文件读取路径取得相机焦点及 `CameraOrientation`，不能把未读取的焦点标成不存在。缩略图和预览共用这份方向正确的焦点缓存，迟到批次不会清除原图焦点或用报告坐标覆盖它；RAW 的报告快速路径仍使用内嵌焦点读取器。回归见共享 [`test_file_browser_heif_focus.py`](../../app_common/tests/test_file_browser_heif_focus.py)。

每个 `FileListPanel` 还持有独立的 [`MetadataMemoryCache`](../../app_common/file_browser/_metadata_memory.py)，跨目录保留已合并的浏览器元数据（包括自定义标签集的 HIF 与 RAW 焦点结果），与当前视图的 `_meta_cache` 分开管理。上限为 20,000 条和默认估算 256 MiB；“用户选项 → 浏览与性能 → 加载与缓存 → 元数据内存缓存”通过共享 `superviewer_user_options` 的配置键 `metadata_memory_mb` 设置 64–4096 MiB。确认后由 `FileListPanel.apply_user_options()` 调用 `set_max_bytes()` 即时调整，调大保留已有条目，调小按原策略淘汰，不重读元数据、不改变读取代次；取消不生效。优先淘汰当前目录范围外的 LRU，再淘汰范围内 LRU；闲置 15 分钟的条目在下一次缓存操作时清理。`MetadataLoader` 在后台核验源文件、实际解析到的 XMP 路径及两者的纳秒时间/大小/文件身份，并比较侧车 SHA-256、标签集和报告行。内存整批命中后跳过可重建的磁盘缓存、XML 解析和原图 EXIF 读取，仍向持久化的 `MetadataStore` 批量核对完整性、版本和待同步编辑，详见[浏览器批量读取](../../docs/metadata-store.md#浏览器批量读取)。侧车查找仍沿用大小写及派生图片父目录规则。读取前后指纹变化、取消及已知失败不进入缓存，返回深副本，显式清理的代次防止旧 worker 回填。

“包含子目录”只改变显示范围，保留本地编辑保护和已加载的元数据，并复用当前目录的 shallow/recursive 列表；切回其他目录仍重新扫描文件列表，元数据在 worker 中按指纹复用。显式刷新使该目录及后代的会话缓存失效，重新加载报告；关闭窗口清空缓存。`[metadata.memory]` 日志记录命中/未命中、条目数、估算字节数和耗时。此策略仅用于浏览器会话缓存，无 CLI 参数；回归见 [`test_metadata_memory_cache.py`](../../app_common/tests/test_metadata_memory_cache.py) 及 [`test_directory_scope.py`](../tests/test_directory_scope.py)。

[`MetadataSQLiteCache`](../../app_common/exif_io/metadata_sqlite.py) 在内存未命中后批量读取合并结果，命中跳过 XML、RAW 焦点提取与视频 ffprobe。`xmp-v1` 另存逐资源的解析行，`browser-v3` 保存合并后的拍摄/XMP/report/焦点/视频信息（v3 使未分离文件内字段与侧车、报告覆盖顺序不正确的旧记录失效）；改变字段解释时应升级对应 namespace。签名包含源文件和实际侧车的设备/文件身份、纳秒 mtime/ctime、大小，以及侧车摘要、请求标签集、报告行。SQL 内采用 JSON 序列化，不使用 pickle。这层保存可重建的来源数据；已提交未同步编辑由独立 `MetadataStore` 持久保存并覆盖这些来源。

缓存存于本机 `~/Library/Caches/SuperBirdTools/metadata-v1.sqlite3`（macOS）或 `%LOCALAPPDATA%/SuperBirdTools/Cache/metadata-v1.sqlite3`（Windows）；诊断可用 `SUPERBIRD_METADATA_CACHE_DIR` 覆盖。独立只读连接批量查询，[WAL](https://www.sqlite.org/wal.html) 写入由一个后台线程执行，GUI 保存只入队；16 MiB 待写预算防止慢盘积压，最多 100,000 条/估算 512 MiB 数据，超额按最早写入淘汰，数据库页面复用。退出通过 `close_cache()` / atexit 排空队列并关闭连接；损坏、权限或锁冲突降级为源读取，不影响 XMP 保存。旧 `meta_disk_cache.py` 仍只缓存原图派生字段。

`PhotoMetaDataXMP` 成功写入后异步重建该 XMP 的 SQL 解析行，按实际侧车依赖失效已登记的 RAW/JPEG/派生图合并缓存；保留逐资源 `rdf:about` 规则，空值/零值也按实际 XML 解析。外部工具修改、删除或原子替换在下次读取时由指纹发现并重建，不依赖进程内通知。显式目录刷新同步提升读取代次并异步清除 SQL 子树，旧任务不能回填；读取途中变化、失败或取消不持久化。每个 loader 的 [`XmpDirectoryIndex`](../../app_common/exif_io/xmp_sidecar.py) 由各 worker 共用，按目录指纹发现侧车新增/删除，最多缓存 128 个目录，避免每个小批重新扫描整个目录。

回归见 [`test_metadata_sqlite.py`](../../app_common/tests/test_metadata_sqlite.py)。只读诊断入口 [`metadata_cache_benchmark.py`](../scripts_dev/metadata_cache_benchmark.py) 使用真实扫描/worker 流程，必须指定图库外的缓存目录；以两个独立进程运行同一命令比较首次构建与跨进程命中（不清 OS 文件缓存、不包含缩略图和 GUI 行应用）：

```sh
.venv/bin/python3 SuperViewer/scripts_dev/metadata_cache_benchmark.py "<照片目录>" --cache-dir "<图库外的诊断缓存目录>" --workers 12
```

2026-10-19 在外置盘目录“2026-10-17-崇明沙锥”的 10,633 个文件上以 12 个 worker 实测：空应用缓存首次读取 177.95 秒，SQLite 已建立后另一进程读取 6.99 秒（目录扫描另计 2.88/1.72 秒）。第二轮 XML、RAW 焦点和视频探测调用均为 0，仅建立 22 次目录索引；两轮鸟名 5,648、焦点 9,145、视频信息 605 条一致。系统文件缓存未清空，此结果不包含 GUI/缩略图，也不代表全新目录首次打开可直接达到 7 秒。

RAW 焦点读取（[`raw_focus_metadata.py`](../../app_common/raw_focus_metadata.py)）与文件拍摄信息快速读取（[`fast_reader.py`](../../app_common/exif_io/fast_reader.py)）共用 [`tiff_reader.read_tiff_exif_tags()`](../../app_common/exif_io/tiff_reader.py)。它保留 ExifRead 的标签/MakerNote 解码，只将 TIFF 无符号字节字段改为整块读取，避免大型 MakerNote 的逐字节 Python 循环拖住整个目录；每次调用独占文件句柄和解析器，不修改依赖的全局状态。不支持的容器或不兼容的 ExifRead 内部 API 回退原入口，过大或截断的字节块终止读取。回归见 [TIFF 读取测试](../../app_common/tests/test_tiff_reader.py)，覆盖标签等价、大小端、并发和损坏长度。

缩略图滚动由共享 `FileListPanel._schedule_visible_thumbnail_update()` 使用 25 ms 精确定时器合并事件：已有待执行更新时不重启计时器，回调按最新视口计算需求，连续滚动无需等松手。`_apply_cached_thumbs_to_items()` 直接访问可见项；`ThumbnailListModel.pixmap_rows()` 通过模型维护的图片路径集合定位已持有 QPixmap 的行，供 `_evict_offscreen_item_pixmaps()` 回收远处图片，避免每次滚动扫描整目录。路径集合在图片设置、清除、过滤移除和模型重建时同步，排序和插入后使用当前行映射；保留原有四行回收缓冲、分档 QImage 缓存、预取限额、后台持久化及预览选择策略。此项仅调整视口调度和显示图片维护，无新增控件、设置或 CLI。回归见共享 [`test_thumbnail_scroll_streaming.py`](../../app_common/tests/test_thumbnail_scroll_streaming.py) 和 Viewer [`test_viewer_scroll_streaming.py`](../tests/test_viewer_scroll_streaming.py)，覆盖持续滚动、两万行维护边界、筛选排序、冷缓存工作池、选择保持及关闭。

## 3. 预览与连续快切

列表上方的评级（含星级）徽章保留原布局，标签徽章整理为单个“全部标签”下拉，激活后显示“标签(N)”。菜单复用 [`add_filterable_tag_actions`](../superviewer/tag_menu.py) 的搜索、分组与持续勾选，完全匹配和清除操作放在菜单内；部分匹配仍为任一标签命中，完全匹配仍要求同时包含全部已选标签。空标签库显示提示，关闭或重新展开保留条件。

鸟种名下拉由 `SuperViewerTaggedFileListPanel._species_filter_options()` 从当前目录全部照片的内存缓存收集，复用共享 `_metadata_species_text()`，与列表鸟名列的 XMP/报告/标题别名及优先级一致。通过无 Qt 的 [`species_filter_name()`](../superviewer/species_filter.py) 去掉末尾的待确定/待确认/疑似等识别状态与百分比置信度（兼容中英文括号），按主要鸟名去重并匹配；例如“反嘴鹬（待确定 33%）”与“反嘴鹬”合为一个选项，选中后覆盖两类照片，原始鸟名与元数据保持不变。支持搜索和连续多选，主要鸟名精确匹配；同项按 OR、与稀有度/镜头/标签等条件按 AND。菜单搜索与切换目录保留已选鸟名，当前目录没有的已选项仍可取消；空选择表示不限。元数据流入和手动鸟名修改通过既有增量过滤刷新进入/移出照片，迟到批次保留本地编辑。

稀有度下拉支持普通/少见/稀有/史诗/传奇/未知多选，多个等级按 OR、与其它条件按 AND 组合；空选择表示不限。复用共享 `rarity_metadata()` / `rarity_level()`，保留 0 分与缺失/过期鸟名的区分，显示名称跟随徽章配置，选择身份使用稳定等级键。`_has_any_filter()` 与 `_path_matches_active_filters()` 驱动同一过滤数据源，后台元数据及手动等级更新沿用增量刷新，只在成员资格改变时重建。菜单只读缓存，不额外读取照片/XMP，也不改变等级写入或清晰度流程。

鸟种名、稀有度和标签下拉通过 [`FilterDropdown / FilterMenu`](../superviewer/filter_controls.py) 使用原生 Qt 菜单，鼠标及空格/回车可连续勾选，Esc/点外部关闭。激活摘要沿用共享 [`TOGGLE_CHECKED_STYLE`](../../app_common/toggle_button.py) 的蓝底白字选中态。标签库变更、主题和窗口尺寸变化保留控件与选择状态，此处只控制浏览列表，复用现有缓存和过滤 API，无新增持久化配置或 CLI。回归见 [`test_filter_dropdowns.py`](../tests/test_filter_dropdowns.py)、`test_tag_filter_theme.py`、`test_tag_tree_menu.py` 和 `test_lens_filter.py`。

### A/B 对照

预览开关统一使用共享 [ToggleToolButton](../../app_common/toggle_button.py)：对焦点、自动居中、RAW、A/B、视野联动及视频静音均以蓝底白字显示选中态，未选中态跟随主题。组件只负责显示和原生 Qt 开关语义，不改变预览加载策略。

预览区的「A/B 对照」默认关闭。开启时 A、B 从当前文件开始，B 默认激活；点击任一侧画布或工具行会激活该侧，文件列表的新选择及方向键快切只更新激活侧。列表高亮与右侧图片信息、EXIF、视频信息及编辑目标跟随激活侧，切换侧本身不重新解码另一侧。两侧仅显示原图或原视频，没有 BirdStamp 的原图／成片模式按钮。视频各侧独立播放、定位和发声；长按浏览只停止激活侧的播放。

每侧都有文件名、自动焦点居中、适应窗口和缩放控件。公共构图线和对焦点显示作用于两侧；「同步缩放／移动」开启时以当前两侧视野为基准联动后续变化，并关闭两侧焦点居中。焦点与完整预览后台结果按请求代次、视口和源路径校验；关闭窗口等待两侧解码和视频探测完成。开启对照时文件列表最小宽度临时降为 260px 并自动收窄，主分隔条仍可拖动；关闭后恢复原 520px 下限及开启前宽度。

`MainWindow._on_directory_selected()` 只清空激活侧的图片、鸟体状态、文件名和视频信息，并重置其首张图适应窗口。未激活侧保留源路径、已显示像素、缩放／平移、叠加及独立视频播放，支持跨目录对照；进入空目录或重新加载目录也遵循该规则。再次激活保留侧时，右侧信息跟随该侧源文件，列表仍属于当前浏览目录。回归见 [`test_viewer_ab_preview.py`](../tests/test_viewer_ab_preview.py) 和 [`test_first_preview_fit.py`](../tests/test_first_preview_fit.py)。这是预览会话行为，无新增配置或 CLI。

### 正常选择

`MainWindow._on_file_selected_from_list()` 调用 `PreviewPanel.set_image()`，然后 `on_image_loaded()` 提交当前信息路径。缩略图档位由列表的 `preview_quick_size()` 提供。

| 图像情况 | `PreviewPanel` 的加载路径 |
| --- | --- |
| 非 RAW，像素数不超过同步阈值 | `_should_load_full_preview_sync()` 判定后同步完整解码。JPEG 等默认阈值 40 MP（`SuperViewer_SYNC_FULL_PREVIEW_MAX_MP`）；HEIF 使用独立阈值，默认 4 MP（`SuperViewer_SYNC_FULL_PREVIEW_HEIF_MAX_MP`，设为 40 恢复旧行为），因为 HEVC 单位像素解码成本远高于 JPEG |
| 大图 | 先尝试当前档位缓存或有尺寸限制的快速预览，再通过 `_full_preview_timer` 和 `_FullPreviewLoader` 替换完整图 |
| 超过 HEIF 阈值的 HIF / HEIF / HEIC 缓存未命中 | 显示“正在加载预览”，由完整预览 worker 解码；不能为了生成临时小图在 GUI 线程完整解码 HEVC。失败后显示“无法预览” |
| RAW | 两段式：GUI 线程只显示当前档位缓存，未命中时显示“正在加载预览”，不提取、不解码 RAW；随后 `_FullPreviewLoader` 经 `_load_full_preview_qimage_raw()` 加载原生尺寸清晰图。默认使用可解码且长边至少 1600 的内嵌 JPEG，并按 JPEG 自身 EXIF 方向显示；缺失、损坏或过小时回退 `_load_sensor_raw_qimage()` 完整解码。提取仍复用 `thumb_stream.get_raw_preview_jpeg()`：先用进程内 LibRaw（长边 ≥1600 直接采用），否则按 ExifTool `JpgFromRaw → PreviewImage → ThumbnailImage` 补查并取较大者 |

快速缓存 provider 是 `SuperViewerTaggedFileListPanel.cached_quick_preview_for_path()`：优先使用当前档位已解码的 `QPixmap`，再用共享 `_resolve_existing_sized_preview_image_path(..., exact_size_only=True)` 读取已有缓存。它不生成缓存、不返回原图冒充缩略图。缓存根和文件命名由 `_browser_core.py` 按每个源文件解析：检查源文件所在目录及向上最多 6 层，取最近的 `.superpicky`，不要求 `report.db`，也不限制距卷根的深度。目录选择不改变缓存归属；报告数据库查找独立保留原规则。没有缓存根时 Viewer 仍询问创建。

Viewer 通过 `fast_thumbnail_cache_check=True` 启用文件存在检查：后台预生成和快速预览选址只检查对应尺寸缓存文件是否存在，不打开 JPEG 读取尺寸，也不以源文件时间戳自动失效。源图变化、缓存过旧或损坏时，用户在列表/缩略图网格多选后右键“刷新缩略图”，调用共享 `FileListPanel.refresh_thumbnails(paths)`；无需重载目录或重置模型。后台直接解码实际源图，原子替换当前启用档位及已有其他档位；不读取旧的临时预览/哈希缓存来生成刷新结果，不改原图、XMP、report.db。无缓存作用域时使用本机回退缓存，不自行创建 `.superpicky`。

刷新复用 `PersistentThumbCacheWorker` 和有界共享池，与同源文件的自动生成串行；重复请求只保留最新代次，切换目录仍完成已明确请求的文件，关窗协作取消并等待实际线程结束。失败保留旧文件并计入原进度条的失败数，成功分批失效对应内存/模型缩略图，旧解码的内存写回受版本保护；列表选择、排序、滚动与元数据保持。显示持久 JPEG 时直接读取该文件，不再生成同尺寸哈希副本。BirdStamp 默认继续严格尺寸/时间校验。入口为 UI 菜单及共享 Python API，不新增 CLI。回归见共享 `test_thumbnail_refresh.py` 与 Viewer [`test_viewer_thumbnail_refresh.py`](../tests/test_viewer_thumbnail_refresh.py)。

Viewer 通过 [`PersistentThumbnailPlanAction`](../../app_common/file_browser/_thumbnail.py) 在共享池里按目录查找缓存和报告根目录。GUI 仅处理当前请求，缺少缓存根时才询问，切换目录会取消旧目录的自动生成，保留已请求的手动刷新。执行时按源文件复核缓存归属，一次解码生成全部缺失档位，直接写入分档目录。需要解码时，在解码前后核对原图和实际预览文件的身份、大小及纳秒时间戳。如果文件发生变化，放弃此次写入并保留已有缓存。

视口优先查对应档位的内存图。临时哈希缓存按路径合并写入，通过 Qt 写时复制和同目录原子替换发布，积压达到 128 张或 64 MiB 时跳过额外临时写入。此限制不影响持久档位和手动刷新。

[`thumb_stream.py`](../../app_common/thumb_stream.py) 在同一次打开 JPEG 时检查编码并对普通 JPEG 使用缩小解码。HEIF 插件按需注册，RAW 预览回退复用已提取的字节。

BirdStamp 的 [`editor_shared_thumb_cache.py`](../../SuperBirdStamp/birdstamp/gui/editor_shared_thumb_cache.py) 复用同一 `_browser_core.py` 作用域、精确档位校验和原子写入接口，读取并生成 `.superpicky/thumb_cache/256`，也能读取 Viewer 的本地 256 缓存。Viewer 因此可直接使用 BirdStamp 生成的共享 256 档；缺少 `.superpicky` 时 BirdStamp 自动在照片所在目录创建；创建失败记录日志并在本窗口会话避免重复尝试，创建或共享写入失败均回退自己的本地缓存，不弹框、不创建 `report.db`。

初始化及切换目录时，A/B 各侧的 `PreviewPanel` 标记 `_fit_next_image`。首个有效小图或完整图显式适应窗口，不套用“保持切图视野”的旧像素倍率；加载占位不消耗此标记。同一请求的清晰图升级再次适应，确保相机预览与 RAW 比例略有差异时仍完整显示。`viewport_interacted` 取消该请求的自动适应，保护用户在等待升级时的手动缩放/平移；后续选图继续遵守既有保持视野策略。回归见 [`test_first_preview_fit.py`](../tests/test_first_preview_fit.py)。

完整解码 worker 只传 `QImage` 回 GUI，GUI 转为 `QPixmap`。`_preview_request_token` 与当前路径共同拒绝晚到结果；`_full_preview_loader` 加一个 `_pending_full_preview_request` 实现单任务运行、只保留最新替换请求。原生线程退出后也必须保留引用，直到它自己的 `QThread.finished` 槽完成交接。

`full_preview_ready(path)` 通知主窗口：对仍选中的照片补充焦点请求，并调用信息页 `refresh_metadata_fields()` 补齐尺寸等字段。它不会重新加载整页、重置文件名或覆盖备注草稿。`source_pixmap_for_path()` 只暴露真正完整加载的图，避免把快速档位尺寸当作照片尺寸。

### 预览来源三态切换

`ViewerViewportPanel.source_button` 在单视口和 A/B 两侧工具栏分别提供“默认预览 → 显示 RAW → 显示降噪”循环，右侧箭头通过共享 [`PreviewSourceMenu`](../../app_common/preview_source_menu.py) 的互斥 QActionGroup 直接选择来源；菜单静默同步当前有效模式，非 RAW 照片禁用 RAW 项，主按钮循环时跳过 RAW，视频隐藏按钮。`PreviewPanel.set_preview_source_mode()` 接受 `default/raw/denoised`，默认 `default`，保留 `set_show_raw()` 兼容入口；每侧在当前窗口会话独立记忆，切换照片、隐藏 A 侧或暂时查看 JPEG/视频不会重置，不写入用户配置。RAW 模式由 `_FullPreviewLoader` 直接通过 rawpy 完整解码（相机白平衡、8-bit 输出、LibRaw 方向），原生尺寸显示；Windows 非 ASCII 路径使用二进制流并在完成后关闭。

模式变化使 `_preview_request_token` 递增，绕过同路径复用并取消旧任务；worker 在启动时固定本次模式，旧 token 的结果不能替换当前图像。长按期间开关只改变目标模式，仍显示精确档位小图，松键后才升级最终选中帧。两侧各自保持单 worker 和一个最新待处理请求；不建立完整 RAW 缓存，也不把完整 RAW 写入共享缩略图。解码失败保留快速图并提示关闭开关重试。构图叠加导出仍按默认内嵌优先规则取图，开关不改变导出来源或当前视口。

降噪模式在完整预览 worker 中调用 [`find_denoised_preview()`](../../image_denoise/preview.py)，校验成片 XMP 的源路径、大小、修改时间及实际 RAW 裁切几何；找不到或无法解码时回退原图并显示原因。主窗口及信息页仍以原照片为身份。新降噪输出的 `DenoiseController.output_ready` 刷新两侧匹配视口；长按期间延迟到最终提交。[`denoise_preview_history.py`](../superviewer/denoise_preview_history.py) 为自选输出位置提供最多 2048 项的本机持久索引，初始化载入、导出 worker 原子保存，热路径只用内存，源照片 XMP 不因降噪索引而修改。成片来源与导出约束见 [降噪说明](../../docs/image_denoise.md)。

这是视口会话选项，不新增 CLI 参数。回归见 [`test_raw_preview_toggle.py`](../tests/test_raw_preview_toggle.py)：1600 阈值、损坏回退、方向、中文路径、A/B 独立状态、迟到任务、快切结束升级及叠加导出。

### 显示鸟体

公共“显示鸟体”按钮默认关闭，作用于 A/B 两侧，显示每只鸟的框，置信度与面积综合评分最高的主体鸟（排第一）加粗；只有一只鸟时与原来一样。首遍有鸟框短于长边 1/16（与鸟清晰度的 64/1024 相同）时，在长边 2048 的图上用 2048 px 输入再识别一次，首遍的框原样保留、只补漏掉的鸟（重复判定同鸟清晰度）。[`BirdBodyController`](../superviewer/bird_body_controller.py) 维护最多 2048 项内存 LRU、两个视口请求和 180 ms 停留定时器；普通选中稳定后把 `BirdBodyAction` 交给已有 `BrowserWorkPool` 的低优先级 `ANALYSIS` 配额。同图 A/B 请求去重，离开、关闭或长按时协作取消，完成信号通过 Qt 队列回到 GUI 并核验请求与源身份。创建者保留 Future 到真实完成，不另建线程池。

[`bird_body.py`](../superviewer/bird_body.py) 不依赖 Qt，复用现有模型位置和设备选择，惰性加载本地 YOLO（不自动下载），只识别 bird 类。识别图缩至长边 1280；RAW 优先使用足够大的相机内嵌预览，否则后台显影并将传感器鸟框逆映射到相机坐标。GPU 失败回退 CPU。首遍没有鸟时，由 `MissedBirdFinder` 调用鸟清晰度的 `find_missed_bird()` 做同一套伪装鸟复检（全分辨率解码、暗图提亮再识别、1024 px 输入再识别、焦点处弱候选/放大印证，见[鸟清晰度检测](../../docs/bird_sharpness.md)），只用识别模型、不加载鸟眼模型；复检出错不缓存“无鸟”。缺模型、解码或写入失败在状态栏和日志中说明；XMP 写入失败仍可使用本次内存结果。

`XMP-superpicky:bird_body_cache_<扩展名>` 保存算法版本、源文件大小/纳秒修改时间/扩展名指纹、`camera` 坐标标记及归一化鸟框，`box:null` 明确缓存“无鸟”；多只鸟时另存 `boxes`（全部鸟框，主鸟在前，坐标保留 5 位小数，鸟群约 3 KB）。当前版本 `bird-body-v4`：首遍也复用 `merge_bird_boxes()` 的 70% 包含度去重，保留排名靠前的主体框，避免遮挡鸟的局部胸腹被重复算作另一只鸟。v1/v2 缺少多鸟信息、v3 可能包含重复框，旧缓存在查看时重新识别一次。同名 RAW/JPEG 共用侧车但分别保存结果；源文件改变或缓存损坏后重新计算。写前再次核验指纹和取消状态，通过共享 `PhotoMetaDataXMP` 完整事务锁防止后台缓存覆盖同时发生的标签、备注等编辑，只写 XMP，不改原图和 report.db。

快切 handler 只读取已显示源身份对应的内存结果，不读 XMP、不提交检测。Viewer 列表的 `playback_state_changed` 在第一帧之前暂停控制器，即使因缺少缩略图跳过全部帧，也不会启动停留任务。切回普通选中才重新校验缓存。蓝色框由 [`BirdBodyOverlayMixin`](../superviewer/bird_body_overlay.py) 通过共享画布绘制扩展点叠加；`PreviewPanel` 保存相机框，按当前实际 RAW/降噪像素的裁切几何重映射。普通小图、全图升级、A/B 与叠加导出均保留各自坐标。

CLI：从仓库根目录使用共享 `.venv` 运行 `python -m SuperViewer.superviewer.bird_body <照片> [--no-write]`，调用同一 WorkerAction，可独立检查缓存命中与识别结果。回归入口：`test_bird_body.py`、`test_bird_body_controller.py`、`test_bird_body_overlay.py`、`test_bird_body_integration.py` 及共享 `test_xmp_concurrent_writes.py`。

独立 Viewer 初始化通过 [`prepare_bird_body_model.py`](../../build_tools/prepare_bird_body_model.py) 复用本仓库已有 `yolo11n.pt`，缺少时调用 BirdStamp 的模型准备入口；权重仍被 Git 忽略。三个 Viewer 打包目标通过 [`collect_viewer_bird_body()`](../../build_tools/viewer_bird_body.py) 收集本地模型及 Ultralytics 运行资源，离线构建时缺资源明确失败。源码与打包程序均提供 `--check-bird-body <照片> [--output <诊断.json>]` 的只读诊断入口，验证实际资源发现、图片解码和推理，不写照片 XMP；Windows CUDA 和 macOS MPS/CPU 共用相同回退规则。

### 按住方向键

Viewer 在列表子类中启用 `enable_key_navigation_playback`、`enable_in_memory_fast_preview` 和 `skip_uncached_fast_preview`，共享浏览器默认不为所有使用者开启这套策略。

1. 第一次普通按键提交正常选择。
2. 第一次系统自动重复开始共享列表自身的播放计时器，之后按选定 FPS 推进。
3. `file_fast_preview_pixmap_requested` 直接复用已解码帧；文件路径回退走 `file_fast_preview_requested`。主窗口调用 `set_quick_pixmap()` 或 `set_image(..., load_full=False, quick_size=...)`。
4. 快切中不启动完整预览或焦点提取，不提交每帧的信息/EXIF 刷新。物理按键释放时只提交最终选择一次。

预览图键盘焦点由 [`PreviewKeyRouter`](../superviewer/preview_key_router.py) 接入：点击画布即可获得焦点，按键转交当前列表/缩略图视图，保留原始修饰键、自动重复标记和 press/release。Copy/Cut/Paste 复用文件列表已有的局部快捷键对象；全局菜单快捷键不重复注册。文件列表仍是唯一的选择与长按节拍所有者；画布失焦、隐藏或窗口失活时停止长按。路由只安装到图片画布，输入框和预览工具栏保留原生行为，Tab 保留焦点导航；视频回放控件由 `VideoPlayerView.eventFilter()` 单独处理空格/左右/Home/End 键，不转交文件列表。回归见 [`test_preview_key_router.py`](../tests/test_preview_key_router.py)，包括双视图导航、多选、评级/排除/精选、删除、剪贴板、8/24/60 FPS 与松键单次提交。

区间选择由共享 `FileListPanel` 的 `enable_range_mark_shortcuts` 开关控制，默认关闭（SuperBirdStamp 保持原生按键），`SuperViewerTaggedFileListPanel` 开启。`[` 记录当前图路径为起点（`_range_mark_start_path`，按路径保存，过滤/排序后按当前行序解析，切换目录清除）；`]` 用一个 `QItemSelection` 选中起点到当前图的整段行，当前图不变、不重新加载预览。起点被过滤掉时不选区间，只提示。按键在视图事件过滤器里被吞掉，避免 Qt 原生 keyboardSearch 跳转；预览画布经 `PreviewKeyRouter` 转发同样生效。回归见 [`test_file_browser_range_mark.py`](../../app_common/tests/test_file_browser_range_mark.py)。

新增预览回调必须检查它是否会在播放期间触发。后台元数据和完整预览完成信号也要保留当前选择及播放状态检查，不能绕过上述规则。

## 4. 焦点来源与显示

RAW 完整解码可能保留内嵌 JPEG 裁掉的传感器边缘。共享 [`raw_preview_geometry.py`](../../app_common/raw_preview_geometry.py) 的 `rawpy_camera_crop_box()` 将 LibRaw 默认裁切范围减去可见区原点，再按 `flip` 映射到显示坐标；`map_camera_focus_box()` 将相机归一化焦点框放入该区域。几何随完整 RAW `QImage` 的 `raw_camera_crop_box` 传回；`PreviewPanel` 分别保留相机焦点框和当前像素几何。切换小图／RAW、A/B 初始化、迟到任务及叠加导出均按实际像素来源使用对应坐标，不裁掉 RAW 画面。缺少有效裁切信息时保留原映射，不猜测偏移。验证见 [`test_preview_focus_streaming.py`](../tests/test_preview_focus_streaming.py)。


入口为 `MainWindow._update_preview_focus_box()`。快切传入 `allow_async_load=False`，停止旧焦点任务；开启“显示对焦点”或“自动焦点居中”任一选项时，仅按列表当前源图身份查询 `get_cached_focus_box_state_for_path()` 的内存缓存（磁盘缩略图路径可能是散列 JPEG），不解析来源、不扫描目录、不读文件元数据。普通预览在“显示对焦点”或“自动焦点居中”任一开启时查询缓存，必要时创建 `FocusBoxLoader`。 `_focus_cache_path` 保存各侧实际显示帧的源身份，后台元数据到达时仅重绘匹配侧的焦点；即使播放已选中但跳过下一张缺帧照片，也不把该照片的框画到旧画面上。无缓存时清空旧框，继续等待已有后台元数据任务，不在快速帧中启动焦点提取。

预览工具栏的“自动焦点居中”默认关闭，状态通过 [`paths_settings.py`](../superviewer/paths_settings.py) 的 `preview_auto_focus_center` 保存。开启后，[`preview_panel.py`](../superviewer/preview_panel.py) 复用共享的 [FocusCenteredPreviewCanvas](../../app_common/preview_canvas/focus_centered.py)，将归一化焦点框中心锁定到预览中央，无焦点/未缓存时使用图像中心；靠边焦点允许留白。切图、缩略图升级、RAW/HEIF 加载占位保持相对于适应窗口的放大程度，滚轮及缩放菜单也以焦点为基准；关闭后恢复自由拖动。焦点框是否可见不影响居中。该功能只改变交互视口，继续复用共享构图/导出，不改变导出裁剪，也不需要 CLI 参数。回归见 [焦点居中测试](../tests/test_preview_focus_center.py)。

`_resolve_focus_metadata_source_path()` 和列表 `focus_source_for_sibling()` 优先把预览 JPEG 对应到源 RAW/HEIF。`FocusBoxLoader` 先尝试源图，再尝试不同的预览路径；文件元数据都无法给出焦点时才使用报告中的 `focus_x/focus_y`。

[`focus_preview_loader.py`](../superviewer/focus_preview_loader.py) 的 `_load_focus_metadata_for_path()` 按 RAW、HEIF 和普通图像分别组合读取器；`_resolve_focus_calc_image_size()` 与方向变换保证焦点计算使用源尺寸和正确方向。实际相机焦点算法在共享 [`focus_calc.py`](../../app_common/focus_calc.py)。增加相机或格式支持时，优先扩展这些入口，不要在主窗口另建一条 EXIF 提取链。

佳能由 [`canon_focus.py`](../../app_common/canon_focus.py) 解析 AFInfo/AFInfo2：按 `AFImageWidth/Height` 的中心原点坐标转为左上角坐标（EOS 的 Y 向上，PowerShot 向下），随后统一应用 EXIF 方向与实际 RAW 裁切几何。`-n` 输出的 `AFPointsInFocus/Selected` 是有符号 16 位位掩码数组，不能当作点编号；文本输出只有模式名称明确表示已转换时才按编号解析，第 0 点有效。只使用 `ValidAFPoints` 范围内且宽高非零的矩形，优先合焦点、其次所选点，多点取外接框，手动对焦和无有效点不生成中心框。

[`raw_focus_metadata.py`](../../app_common/raw_focus_metadata.py) 对 CR3/CR2/CRW 及识别为 Canon 的 DNG 使用共享 ExifTool runner 的定向只读查询，兼容 ExifRead 不支持的 CR3 容器和 AF 数组；Sony 等 TIFF RAW 保留进程内读取。查询只在既有元数据/焦点 worker 中发生，复用 runner 的超时、取消和关闭策略，不在长按帧中提取。`CANON_FOCUS_TAGS` 同时加入批量读取，让缩略图与 BirdStamp 使用相同数据。实片 EOS R6m2 `211A7718(1).CR3`：6000×4000，1053 槽位中仅 1 点有效，中心 `(2989,1699)`、框 159×159。复现用根 `.venv` 执行 `SuperViewer/scripts_dev/focus_extract_cli.py <照片> --width 1200 --height 800`；回归见共享 `test_canon_focus.py`、`test_raw_focus_metadata.py` 和 [`test_canon_focus_integration.py`](../tests/test_canon_focus_integration.py)。

主窗口持有 `_focus_loader`、最新待处理请求及显示 request id；结果可缓存到列表，但只有当前 request id 的结果能改变当前画布。

## 5. 元数据：读取、编辑与草稿

### 读取层

共享 [`photo_meta.py`](../../app_common/exif_io/photo_meta.py) 的 `PhotoMetaDataProxy` 组合原图 EXIF、只读 ReportDB 和 XMP；可编辑字段由 XMP 最后覆盖。`PhotoMetaDataProxy.write()` 是后台直接侧车写入器；用户编辑入口经 `MetadataCommitBridge` 提交 `MetadataStore`，SQLite 成功后才确认，后台 action 再调用侧车写入器。[`writer.py`](../../app_common/exif_io/writer.py) 除写入工具还包含 `read_batch_metadata()` 与内存缓存；[`exiftool_runner.py`](../../app_common/exif_io/exiftool_runner.py) 管理共享 stay-open 进程及串行执行锁。

选中文件时，图片信息页使用列表注入的 `cached_photo_metadata_for_path()`，只查报告/浏览器缓存。这里不能改回同步 `PhotoMetaDataProxy.read()`：即使单张读取很快，也可能在 GUI 线程等待之前的目录批处理占用 ExifTool 锁。

后台数据到达后，`photo_metadata_cache_updated(paths)` 仅让当前活动图片信息页执行 `refresh_metadata_fields()`。它更新基本信息和已保存备注基线，保留未保存备注与文件名；文本没有变化时也保留光标和选区。标签到达另走 `photo_tags_cache_updated(paths)` 与 `refresh_photo_tags()`。

[`ImageInfoTabWidget`](../superviewer/image_info_tab_widget.py) 仅刷新活动页。非活动页更新逻辑路径并进入 `_pending_panels`，在用户打开时刷新。EXIF 页的 `_ExifRowsLoader` 先在后台读取 `full-display` SQLite 快照并发出首批，再在后台调用 [`exif_helpers.py`](../superviewer/exif_helpers.py) 的 `load_all_exif()`，表格配置与标签显示顺序也在该模块处理。

EXIF 页直接列出 ExifTool 从 RAW 及其他图像读取的已知标签，包含相机 MakerNote。若有对焦距离，`_camera_focus_distance_from_exiftool()` 将其提到优先区，Canon 的上下界保留各自标签和原值；Sony 仅有 ExifTool 合成距离时会明确标为估算。没有距离时不生成占位值。超焦距计算及 ExifTool 的合成超焦距均不显示。

### 从 RAW 更新拍摄时间

单独更新拍摄时间保留核心 API、CLI 和控制器兼容调用，照片列表/缩略图不再提供对应菜单项。该操作仅处理 PNG/JPG/JPEG，指定 RAW 目录后递归扫描所有层级的子目录（含隐藏目录，跳过符号链接），匹配同名文件（忽略扩展名、大小写，Unicode NFC）。缺少匹配、存在多个匹配、时间无效或写入失败均逐文件记录；控制器调用全部成功无弹框，部分失败显示可复制的文件路径及原因。操作与 CLI 用法见 [拍摄时间更新](capture_time_update.md)。

无 Qt 核心 [`capture_time_update.py`](../superviewer/capture_time_update.py) 扫描一次目录，直接读取 RAW 内嵌 EXIF 原始拍摄时间（缺失时回退数字化时间），保留亚秒与时区，通过 `PhotoMetaDataXMP` 原子写同名 XMP 的标准时间和 `date_time_original` 私有字段。同侧车去重，保护损坏侧车和扫描/读取期间发生的并发修改。原图、RAW 和 report.db 保持只读。[`CaptureTimeController`](../superviewer/capture_time_controller.py) 管理后台线程、有界结果队列、定时分批 `MetadataResultSync` 及真实线程退出等待；更新列表/信息页。每批结果按 `CaptureTimeResult.missing_raw` 保留未找到 RAW 的选择，通过 [`deselect_display_paths_silently()`](../superviewer/tagged_file_list.py) 取消本轮其他已返回结果项的选择（含成功项），不重载预览或覆盖编辑草稿；其他失败仍展示报告。回归见 [核心读写](../tests/test_capture_time_update.py)、[菜单及生命周期](../tests/test_capture_time_controller.py) 与 `test_bird_identification_controller.py` 的列表/缩略图实窗验证。

同一控制器在“拍摄信息”中提供“从同名 RAW 更新所有信息…”，支持共享格式表中的全部图像。
[`raw_xmp_update.update_all_information()`](../superviewer/raw_xmp_update.py) 复用 RAW 递归匹配，
将 RAW 旁的 XMP 原样复制到选中图像旁，同侧车去重；固定顺序获取源/目标事务锁，验证源 XML/RDF、
复制前后文件指纹，以同目录临时文件原子替换，不重写 XML 或图像。GUI worker 读取更新后的完整元数据，
经 `MetadataResultSync.sync(replace=True)` 和 `replace_photo_metadata_for_paths()` 清除旧字段、同步标签及
本地代次保护，丢弃旧标签撤销历史；已有预览/备注草稿保留。CLI 直接调用复制核心；无新依赖，
打包沿用模块收集。回归见 [`test_raw_xmp_update.py`](../tests/test_raw_xmp_update.py) 及上述控制器/实窗测试。

### 拍摄地点

图片信息页的“拍摄地点”输入框显示并编辑独立文本，回车或失焦保存，留空清除；支持原生文本复制粘贴。照片列表和缩略图的右键“拍摄信息”菜单直接平铺“修改拍摄地点…”、“复制拍摄地点”和“粘贴拍摄地点”，支持单张/多选修改、复制单张地点和向所选照片粘贴剪贴板文本。

目录右键“批量修改拍摄地点”提供“仅当前目录…”与“目录及子目录…”，固定作用于右击目录，不受当前选择或列表筛选影响。控制器通过现有浏览器线程池调用 `collect_paths()`，排除非图片并按同名侧车去重；扫描进度复用 `MetadataProgressDialog`，完成后调用同一 `edit()` 输入与后台保存流程。扫描支持停止，取消或退出不再打开输入框；空目录和扫描失败给出提示。扫描、输入与保存期间禁止重复启动，退出等待实际任务结束。

共享 [`shooting_location.py`](../../app_common/shooting_location.py) 定义 `XMP-superpicky:shooting_location`、读取优先级与 `write_shooting_location()`；仅通过 `PhotoMetaDataXMP` 写同名 XMP，不读取/推导/更改 GPS，不复用 City/State/Country 等分析字段，不写原图或 report.db。`MetadataLoader._parse_rec()` 将地点传入浏览器缓存，重新加载目录后仍可显示。核心写入函数可供脚本批处理调用；当前入口集中于 GUI 编辑和剪贴板，不另设 CLI 命令。

[`ShootingLocationController`](../superviewer/shooting_location_controller.py) 注册菜单并管理后台批次：按实际侧车去重，有界结果队列、定时分批刷新、取消保留已写结果、退出等待真实 `QThread.finished`。批量入口复用共享 `MetadataBatchController`，`LocationWriteAction` 按照片提交到浏览器的有界线程池；独立侧车并行，共用侧车只写一次。单张信息框保存仍复用 `MetadataResultSync`；两者都校验侧车指纹并同步同侧车照片；本地字段覆盖保护编辑结果免受晚到旧批次影响。刷新只改地点，不重选照片，不覆盖备注、文件名和地点草稿。读写/清空、中文、GPS 保留、部分失败和 Qt 生命周期回归见共享 [test_shooting_location.py](../../app_common/tests/test_shooting_location.py)、[test_shooting_location_ui.py](../tests/test_shooting_location_ui.py) 和 [实窗回归](../tests/test_bird_identification_controller.py)。

### 写入层

- 备注入口是 `MainWindow._save_photo_comment_from_info_panel()`；标题及 EXIF 表入口是 `_save_exif_value()`。原始照片和 RAW 不承接这些用户元数据编辑。
- 成功后必须同步显示层。`sync_saved_xmp_edit()` 读取刚提交的内存快照，将 title、comment、rating、pick 和相机字段映射到列表显示字段；标签 Subject 修改另外刷新标签缓存/版本号并清理旧标签历史。
- `SuperViewerTaggedFileListPanel.sync_metadata_edit_for_path()` 将本轮目录内的编辑字段记录在 `_local_metadata_updates_by_path`，合并后续后台批次时优先采用这些字段；这避免旧备注、标题或评级覆盖刚保存的值。UI 临时映射随目录生命周期更新，真正的已提交编辑受共享资源 revision/outbox 保护，目录切换和显式刷新都不能丢弃。
- 清除字段也是一次明确编辑：需清理显示别名；同次 XMP 提交维护 `metadata_cleared_fields`，防止删除属性后原图/report 的旧值复活。XMP 格式、命名空间、同名侧车与 XML 写入规则集中在 [`xmp_sidecar.py`](../../app_common/exif_io/xmp_sidecar.py) / `PhotoMetaDataXMP`。

通用字段由 `PhotoMetaDataXMP._write_exiftool_fields()` 在同目录临时副本中写入，收齐 ExifTool 的错误/警告后才原子提交；混合标签/标题等直接 XML 字段也随同提交。命令标签与 XML 字段名不同，例如 ISO 命令写入 `ISOSpeedRatings`，镜头使用 `Lens`。UTF-8 参数与实际读回回归见 [通用 XMP 写入测试](../../app_common/tests/test_xmp_exiftool_writes.py)。

`report.db` 只是兼容读取与补全来源。列表、元信息和焦点查询不能调用建库、schema migration 或修改 PRAGMA 的写连接。用户数据编辑不更新报告表。

[`report_db.py`](../../app_common/report_db.py) 的字段表覆盖慧眼选鸟 v10：`picked`、`aesthetic_index`、`alt_species_cn/en`、`alt_confidence` 进入元数据与 XMP 缺失字段补全。读取按实际列兼容旧库，无需修改数据库版本。`report_pick_value()` 将新版 `picked` 或旧版 `pick` 转为界面标记，负星级仍表示排除；XMP 手工标记（包括 0）优先。候选鸟种保留待确定语义，鸟种颜值与照片美学评分分开。XMP 补全只写标准 `xmpDM:pick`，编辑标记时清理旧 Pick 别名，避免旧值覆盖用户操作。回归见 [版本兼容测试](../../app_common/tests/test_report_db_version_compat.py)。

## 6. 标签树、过滤与命令历史

`PhotoTagConfig.load_tree()` / `load_tree_and_tags()` 解析缩进式 `tags.cfg`，返回 `TagTreeNode` 树及去重后的叶子词表。空行和 `#` 注释被忽略，平面配置仍可用；分组只有导航作用，只有叶子会成为 XMP Subject。标签库配置优先从照片库 `.superpicky/tags.cfg` 解析，回退到应用配置。

切换目录时，[SuperViewerTaggedFileListPanel._configure_directory_scan](../superviewer/tagged_file_list.py) 为本次 [DirectoryScanWorker](../../app_common/file_browser/_workers.py) 提供标签读取函数。先交付可用列表快照，再由扫描线程查找配置、解析词表和检查未完成的标签事务。只有当前扫描的结果可以启用对应目录的标签编辑。读取失败时禁用旧库，刷新成功后恢复。

标签由共享 `MetadataLoader` 补读。[`_start_photo_tag_cache_loader_if_needed()`](../superviewer/tagged_file_list.py) 先复用已加载字段，等候当前批次时只排入未覆盖的路径。[`_finish_meta_apply()`](../superviewer/tagged_file_list.py) 在上一批完成界面更新后重新检查缺失项并合并补读；切目录、删除文件和关闭窗口会移除过期请求。回归见 [标签读取并发测试](../tests/test_photo_tag_concurrency.py)。

标签管理页的“编辑标签…”由 [`tag_library_dialog.py`](../superviewer/tag_library_dialog.py) 提供树形草稿编辑；[`TagLibraryDraft`](../superviewer/tag_library_model.py) 按节点身份记录增删、改名和移动，支持同名叶子统一改名，保留配置注释和换行风格。空分组不能保存，以免旧格式读回时被解释成照片标签。`PhotoTagConfig.read_bytes()` / `save_bytes()` 对配置做严格快照检查和原子提交。

[`ImageInfoTabPanel_Tags`](../superviewer/image_info_tab_tags.py) 的勾选/清除作用于列表或缩略图的实际多选快照，空选择不回退到仍保留的预览图，视频不参与。顶部显示选中数量；复选框区分全选、部分选中和未选中，点击部分选中项会统一添加，再次点击会统一移除。沿用列表公开 set/clear 方法与逐照片撤销/重做，保留配置外关键词和无关元数据。Viewer 的 `photo_selection_changed` 在选择、视图切换及恢复后通知标签页，页内单次计时器合并刷新；非当前照片的标签缓存更新也会刷新多选汇总，隐藏页/长按播放/关闭期间不派发刷新。独立使用页面时保留单图 API；业务写入 API 已支持批量，无新增 CLI。回归见 [`test_tag_multi_selection.py`](../tests/test_tag_multi_selection.py)。
选择快照复用已有实际路径缓存，不把预览 JPEG 当作写入源；标签写入及撤销后，同时刷新实际源路径和仍使用报告旧路径的列表行及标签代次，不扫描或修改 `report.db`。

[`prepare_tag_edit()` / `apply_tag_edit()`](../superviewer/tag_library_transaction.py) 是不依赖 Qt 的事务接口：扫描当前目录及全部子目录的实际照片，跳过缓存和目录链接，同一 XMP 只写一次；分组/排序/新增词表不写照片，删除仅在最后一个同名叶子消失时移除 Subject。当前生效配置可能由父目录或应用共享，界面明确显示配置位置和照片同步范围。事务先严格检查配置及涉及的标签成员关系，在配置旁创建 `.tag-edit-recovery-*` 恢复目录，保存照片后才提交配置；失败或取消恢复原文件，恢复失败保留副本和清单并阻止后续标签编辑，可通过“重试恢复”继续。恢复记录不是照片元数据侧车。

[`TagLibraryController` / `TagLibraryCommand`](../superviewer/tag_library_controller.py) 将配置和照片同步作为一个整体接入现有 `CommandHistory`；模态进度窗口持有 worker 直到真实 `finished`，取消和退出等待回滚。撤销/重做只针对原文件集合和涉及的标签成员，保留无关关键词/元数据，外部冲突会停止操作。内部配置刷新保留历史；普通外部配置变更继续执行既有失效规则。刷新按 GUI 时间片更新缓存，以版本号、待重读路径和 worker 身份拒绝旧结果，随后刷新筛选及信息面板。服务函数可供批处理调用；本轮不增加独立 CLI，保存前的目录范围与影响数量确认保留在 GUI。

回归入口：`test_tag_library_model.py`、`test_tag_library_transaction.py` 和 `test_tag_library_ui_history.py`，涵盖中文往返、草稿取消、递归同步、恢复、整体历史及后台响应。

[`tag_menu.py`](../superviewer/tag_menu.py) 的 `add_filterable_tag_actions()` 接收叶子白名单和可选完整树。搜索组名会保留该组后代；搜索叶子逐层收缩。持续勾选菜单用 `checked_provider` 在每次回调后重读真实状态，同步同名叶子和清除动作，写失败也回退勾选；关闭菜单后不会遗留无主的焦点计时任务。图片信息页的“添加标签”菜单过滤已选叶子，标签管理页使用同一扁平词表。

文本过滤由 `filter_text_tokens_match()` 实现空格分词 AND：每个词可分别命中文件名、备注或任意照片标签。`_path_matches_active_filters()` 先保留共享评级/pick/focus 等条件，再叠加文本与标签条件；`_refresh_filter_scope()` 保留递归范围和异步标签补全。

```mermaid
flowchart LR
    U[菜单 / 标签页] --> P[列表公开 set/clear 方法]
    P --> H[CommandHistory.add_command]
    H --> C[Set / Clear / RestorePhotoTagStatesCommand]
    C --> S[PhotoTagSidecarStore.apply_tag_states]
    S --> X[严格读完整 subjects → 修改请求成员 → 写 XMP]
    X --> R[成功状态 + 逆状态 + 失败路径]
    R --> G[缓存 / 版本号 / 列表 / 标签信号]
    R --> H
```

`TagStates` 是 `path → tag → bool`。`PhotoTagCommandHistory` 将 `commit_photo_tag_states()` 送入所属池：已知 subjects 先用 SQLite 快照，不等 XML；冷状态在后台补齐，再提交成员增删补丁。后台同步严格合并当前 subjects，保留未配置关键词与其他属性；缺失源照片、损坏 XML、权限错误保留 outbox 并提示，不能当空标签覆盖。

`TagWriteResult.inverse_states` 只记录成功且实际变化的成员。例如 A 已有“飞行”、B 没有，批量添加后撤销只删除 B 的“飞行”。`RestorePhotoTagStatesCommand.execute()` 将成功逆状态与失败剩余命令交给共享 [`CommandHistory`](../../app_common/command_history.py) / `PartialCommandError`，部分失败可重试，无变化操作不会抹掉 redo。

历史归列表面板所有，最多 100 次；窗口的 [`TagHistoryActions`](../superviewer/tag_history_actions.py) 维护 QAction、图标和快捷键。`MainWindow.__init__()` 通过 `create_toolbar()` 创建固定的 `editToolBar`，与编辑菜单共用同一对动作，统一启用状态和命令入口；菜单重建不重建工具栏。在文字编辑器获焦时释放标签撤销快捷键，工具栏按钮仍操作标签历史。切换标签库、可用叶子集合变化、照片重命名或 EXIF 表直接修改 Subject 时清历史；同库切文件夹、单纯标签重排不清。历史不落盘。

`editToolBar` 右侧是固定的 `sendToToolBar`（[`send_to_toolbar.py`](../superviewer/send_to_toolbar.py)）：`extern_app.json` 中每个外部应用一个仅图标按钮，图标由共享 [`send_to_app/icon.py`](../../app_common/send_to_app/icon.py) 取系统应用图标，缺失时用首字占位；悬停显示应用名，状态栏提示发送动作。工具栏、“文件 → 发送到外部应用”菜单与右键“发送到:”菜单统一用共享 `external_app_display_name()` 显示名称：去掉末尾 `.app`/`.exe`，配置名为空时取路径文件名。按钮与“文件 → 发送到外部应用”菜单共用 `MainWindow._send_to_external_app()`，发送文件列表 `get_selected_file_paths()` 的全部选中文件（与右键“发送到”一致），无选择时回退当前文件。末尾齿轮按钮打开“外部应用设置”，因此未配置应用时工具栏仍显示（只剩齿轮）；设置保存后与菜单一同重建按钮。回归见 [test_send_to_toolbar.py](../tests/test_send_to_toolbar.py)。

`editToolBar` 与 `sendToToolBar` 之间是 `processToolBar`（[`process_toolbar.py`](../superviewer/process_toolbar.py) 的 `ProcessToolbar`，在控制器创建后用 `insertToolBar()` 插入）：识鸟组为“识别鸟种…”（箭头菜单“逐只识别…”）、“选择候选鸟名…”、“手动指定鸟名…”，处理组为“鸟清晰度检测”（箭头菜单“查看清晰度计算过程…”）和“批量降噪”。按钮只是右键菜单同名动作的入口，调用 `BirdIDController.start_for_paths()`、`BirdIDController.catalog.open()`、`BirdSharpnessController.start_for_paths()/show_trace()` 与 `DenoiseController.start_for_paths()`，作用于 `get_selected_file_paths()`；无选择时提示先选照片，手动指定鸟名先做带提示的写入许可检查，写入中禁用。任务也可从右键或目录菜单启动，因此工具栏连接控制器的运行状态信号 `BirdIDController/BirdSharpnessController/DenoiseController.busy_changed(bool)` 与 `BirdCatalogController.applying_changed(bool)`，不轮询。信号由 [`task_state.TaskSlot`](../superviewer/task_state.py) 保证：保存 worker 的属性（`_worker`、识鸟的 `_adopt_worker`、名录的 `_apply_worker`）是描述符，每次赋值后重算 `busy`/`applying`，仅在真正变化时发信号，启动、完成、失败、停止和关窗路径都经过同一赋值，不会漏发；识鸟批量进行中再采纳不会重复通知，停止请求在线程真正退出时才发 `False`。状态变化时工具栏换图标：运行中图标右上角加系统强调色圆点，悬停为“…进行中：点击查看进度或停止”，点击弹出与右键菜单相同的“查看…进度 / 停止…”（只读的清晰度计算过程运行中仍可打开）。关窗时 `request_shutdown()` 断开这些信号并禁用工具栏。图标是 [`file_context_menu.menu_icon()`](../superviewer/file_context_menu.py) 的线条图标（新增 `candidates`、`pencil`、`focus`、`gear` 与 `busy` 标记），随主题着色、无图片资源。回归见 [test_process_toolbar.py](../tests/test_process_toolbar.py)、[test_task_state.py](../tests/test_task_state.py)，以及识鸟/清晰度/降噪/名录控制器测试中真实启动、停止、完成与采纳路径上的信号断言。

标签筛选统一消费 `MetadataLoader` 供给的内存快照；不再启动独立 `PhotoTagCacheWorker` 全目录补读。缺失字段由共享 loader 补齐；未知标签与已知为空分别处理。跨进程变更轮询后按资源 revision 局部应用，并清除被新版本取代的 UI 保护，避免旧批次覆盖新编辑。

## 7. 状态所有权、线程与关闭

| 状态/信号 | 所有者与交接 |
| --- | --- |
| 当前目录、完整/过滤文件集、报告与实际路径映射 | `FileListPanel`；扫描 worker 返回数据，不直接操作模型 |
| `_meta_cache`、元数据行更新队列 | `FileListPanel`；`metadata_batch_ready` 校验当前 sender，计时器按预算应用 |
| 标签缓存、每路径版本号、本地编辑保护、历史 | `SuperViewerTaggedFileListPanel`；写成功后更新，旧批次合并时保护 |
| `file_selected` / 两种 `file_fast_preview_*` 信号 | 列表发出，主窗口区分正常提交和播放帧 |
| 预览请求 token、完整图 worker 与最新 pending | `PreviewPanel`；`full_preview_ready` 只报告已接收的当前完整图 |
| 焦点 request id、worker 与最新 pending | `MainWindow`；`FocusBoxLoader.focus_loaded` 回传归一化框及实际使用路径 |
| 当前信息页及延迟刷新集合 | `ImageInfoTabWidget`；不活动页不主动读文件 |
| EXIF 请求 token、worker 与最新 pending | `ImageInfoTabPanel_EXIF`；`loaded` 只能更新匹配照片，当前 worker 的 `finished` 才能交接 |
| `command_history_changed` | 列表通知 `TagHistoryActions` 更新菜单状态，历史不归菜单控件 |

`SuperViewerTaggedFileListPanel.use_unified_worker_pool` 显式启用
[`BrowserWorkPool`](../../app_common/file_browser/_work_pool.py)。每个列表只创建一个池，
切目录复用它；`MetadataLoader`、`ThumbnailLoader`、`PersistentThumbCacheWorker`
只负责提交有界窗口与回传信号，不另开 executor。优先级为可见缩略图 > 预取 >
持久缩略图，同时至少保留 2 个元数据并发额度。线程没有固定任务类型：
[`WorkerAction.execute()`](../../app_common/file_browser/_work_action.py) 是统一入口，
`MetadataReadAction`、`ThumbnailAction`、`PersistentThumbnailPlanAction`、`PersistentThumbnailAction` 分别封装元数据读取、视口缩略图、目录计划和分档生成，
[`BrowserWorkPolicy`](../../app_common/file_browser/_work_policy.py) 只选择下一类任务和额度。
生产者通过 `begin_producer()` / `end_producer()` 声明未提交完的任务需求，避免小批次
补位间隙误判整类工作结束；持久缩略图协调器进入空闲时就释放需求，不等 QThread 退出。
最后一项缩略图完成且需求释放后，元数据自动占用全部空闲 worker；反向也一样。
总线程数有界；分析批次运行中保持线程总数与分析额度不变。新缩略图到来时，借出的线程完成当前小批次后优先转回缩略图。
Qt 进度回调只更新界面/初始需求提示，实际任务完成和需求释放直接唤醒调度。
小批次（最多 8 文件）完成即回传、补位，不等待同批最慢文件。共享池的缩略图协调器通过完成回调、优先级变化及停止事件唤醒，空闲时不轮询。取消时先移除排队项，再通知等待者；运行中的任务按请求身份过滤结果，快速切回同一目录时也不会把旧结果交给新请求。回归见 [共享池](../../app_common/tests/test_browser_work_pool.py) 和 [Viewer 集成](../tests/test_browser_pool_integration.py)。

清晰度批次由 [`BirdSharpnessController`](../superviewer/bird_sharpness_controller.py) 在启动时读取
[`get_bird_sharpness_workers()`](../../app_common/superviewer_user_options.py)，再调用
[`FileListPanel.background_work_pool(analysis_workers=...)`](../../app_common/file_browser/_panel.py)。
用户选项 `bird_sharpness_workers` 为 0 时自动取 `min(6, max(1, CPU // 2))`，手动范围 1–64；
正整数环境变量 `SuperViewer_ANALYSIS_WORKERS` 优先（最大 64），非法或非正值回退用户设置。
池的 `configure_analysis_workers()` 仅在 `ANALYSIS` 没有生产者持有批次租约时改额度，
按需把同一个池扩展到至少「请求并发 + 元数据保留额度 + 1」，保留浏览配额；降低设置只收紧额度，不缩线程。
单条计算过程 / 鸟体预览即使运行或排队也不阻止改配，已有任务继续；降额后等待它们自然完成再调度到新额度。
若仍有其他分析批次租约，本批沿用当前额度，进度明确提示实际 / 请求并发及其他批次结束后的新检测才生效。
配置失败时提示原因，不启动新批次。协调线程先 `begin_producer()` 再读取实际额度，租约保持到真实完成；
无参数的 `background_work_pool()` 保留现额度。
分析仍为最低优先级，进度窗口的并发额度与共享池总线程数分别显示。该执行设置不进入
`AnalysisParams`，不改变算法结果、版本或已检测结果的复用；CLI 的 `-j/--workers` 独立控制自有执行器。

`sbt-blur-v19` 在原主评分之外保留 `head_score`、`body_score`、`mean_score`：
[`_measure_bird()` / `_part_scores()`](../../bird_sharpness/analyzer.py) 复用同一次解码和边缘场，
身体测量排除可靠头部的全部实际采样窗口，平均按两项换算后分数各占 50%。原 `body_sigma`
包含头部，继续辅助主判定；原最佳鸟排序不变，顶层三项取自同一只最佳鸟。字段唯一来源为
[`bird_sharpness_fields.py`](../../app_common/bird_sharpness_fields.py)，成功重算缺值清空 XMP 与
浏览器缓存，失败保留旧结果。旧记录不推算分项，在下次用户启动检测时按版本重算。
[`ImageInfoTabPanel_ImageInfo`](../superviewer/image_info_tab_image_info.py) 的既有表格新增三行；
计算过程复用 `TraceStep.metrics` 和逐鸟列表展示三项，旧身体统计标为“整鸟辅助（含头部）”。
每鸟步骤依次拆为鸟体、头部定位/边缘/评分、身体范围/边缘/评分、平均评分、主判定辅助，
再进入全图结论。`_part_scores()` 将本次真实身体区域、窗口并集和边缘统计交给 tracer，
显示不重复测量身体；无可靠头或无细节时在对应步骤解释空值。新增步骤使用现有图像、
指标与图表组件，横向步骤栏可滚动至末尾；切鸟按同一步骤键继续，保留视图缩放和参数。
无鸟的焦点/分块路径保持原步骤；CLI `--trace` 使用相同记录导出 PNG / JSON。
缺值为“—”，有效 0 保留，平均显示一位小数；缩略图判定徽章与模板选择器不变。
清晰度结果只写 `XMP-superpicky:bird_sharpness_*`，`browser_meta_updates()` 只合并这些字段。
列表“锐度值”和信息面板“锐度”保留独立的 SuperPicky/report `adj_sharpness`，
通过共享 `PhotoMetaDataXMP` 的报告转存流程保存到 `XMP-superpicky:adj_sharpness` /
`XMP-photoshop:City`；不再由清晰度主分或平均分覆盖，也不修改 report.db 或原图。
该存储修正不改变 `sbt-blur-v19`、测量、判定或最佳鸟选择。
共享 [`PhotoMetaDataXMP.ensure_report_sharpness()`](../../app_common/exif_io/photo_meta.py) 与普通 XMP 写入事务
复用锐度保护：已有鸟名也补齐报告锐度；存储标记缺失或为 `1` 的旧 `sbt-blur-*` 记录中，City 或锐度归档等于旧主分的字段
从只读 report `adj_sharpness` 或未污染归档恢复。无可信源则清除错误锐度，保留清晰度；
合法的不同 City 与显式用户编辑/清空保留。用户启动检测后，跳过已检测的照片也做轻量修复，
无需重算清晰度；升级不自动扫描图库。独立 `bird_sharpness_storage_version = 2` 标记存储契约。
工作线程通过 [`persisted_sharpness_updates()`](../../bird_sharpness/xmp_store.py) 读回真正保存的锐度，
经 `metadata_repaired` / `_on_metadata_repaired()` 局部刷新同名侧车关联行；
该补丁独立于 `browser_meta_updates()` 的清晰度补丁，GUI 线程不读 XMP。
Viewer 列表使用 [`SharpnessFileTableModel`](../superviewer/sharpness_file_table.py) 扩展现有
`RarityFileTableModel`：原“鸟清晰”列显示平均分，两项逻辑列追加在原列之后，表头视觉顺序为
“鸟清晰 → 头部清晰度 → 身体清晰度”。逻辑追加保留共享相机/视频/稀有度列的索引，
[`tagged_file_list.py`](../superviewer/tagged_file_list.py) 负责位置和按字体预留的可调列宽。
显示、提示和排序只读行/元数据缓存，`sort_key_for_path()` 与表头按同一数值排序，沿用元数据
小批刷新及清空、列表/缩略图切换和选择保持；旧记录缺值不回退旧主分。数值列使用主题文字色，
不套用旧主判定的颜色。共享浏览器与 BirdStamp 默认模型保持原列与显示。
回归见[分数模型](../tests/test_sharpness_file_table.py)和[列表集成](../tests/test_sharpness_list_columns.py)。
详细规则和执行顺序见[三项分数](../../docs/bird_sharpness.md#头部身体与平均清晰度v19)
及[流程 7.6](../../docs/bird_sharpness_flowchart.md#76-独立头部身体与平均分v19)。

[`BirdSharpnessProgressDialog`](../superviewer/bird_sharpness_progress.py) 用原生 `QScrollArea` 容纳
`WorkerLoadView` 的线程详情：1–64 个线程都保留各自的文件名、阶段进度点、阶段文字和已用秒数，
空闲线程继续占一行，不因线程数超过 8 而隐藏。线程较多时滚动可达全部行；总进度与停止/关闭按钮
固定在滚动区外。视图复用协调器的 `WorkerLoad` 快照和已有逐行绘制，不改变调度或分析结果。

每个池线程拥有独立的 ExifTool 读取会话，避免多个元数据线程竞争全局执行锁。
20 秒逐命令超时和目录取消同时覆盖 stay-open 与 RAW 二进制预览读取。
状态栏显示实际活跃线程数，元数据进度提示显示总预算、保留量与两类队列长度；
`[browser.pool]` / `[metadata.pool]` 日志记录排队、慢任务和总耗时。
列表保留 coordinator 至 `QThread.finished`；关闭时先取消生产者，再关闭池，
`MainWindow.closeEvent()` 等待 `has_pending_pool_work()` 清空才销毁窗口。

所有异步 UI 更新都需要“仍在当前范围/请求”检查；关闭标志之后不得补发新任务。不要用逻辑结果信号代替线程完成，也不要因为 `isRunning()` 已经为 False 就丢弃尚未处理 `finished` 的 worker 引用。

`MainWindow.closeEvent()` 首次关闭时停止导航、计时器与各面板请求，并在后台关闭 ExifTool。共享 runner 直接终止常驻子进程，避免向卡住的 stdin 写退出命令；随后用有界等待检查焦点、信息页、完整预览及 ExifTool。仍有任务则隐藏窗口、忽略此次 close 并计时重试。只有相关任务结束后才完成列表 shutdown 和退出。超时不是完成，不能在仍有活线程时销毁父窗口。

共享 [`exiftool_runner.py`](../../app_common/exif_io/exiftool_runner.py) 在并发 close/取消期间保留进程所有权，直到子进程真正结束；终止失败保留引用供重试，并继续清理其他会话。`aboutToQuit` 与 `atexit` 调用 `shutdown_exiftool_process()`，先锁定最终退出状态，再回收共享与线程独有的常驻会话，拒绝迟到的新会话。普通 `close_exiftool_process()` 仍允许后续 CLI/工作会话重新启动。Windows 常驻进程另外归属 [`_windows_job.py`](../../app_common/exif_io/_windows_job.py) 的独立、不可继承 Job Object（`KILL_ON_JOB_CLOSE`），宿主退出时由系统回收，不按进程名扫描或终止其他应用。macOS 使用同一并发清理及最终退出协议。回归见 [`test_exiftool_shutdown.py`](../../app_common/tests/test_exiftool_shutdown.py)，覆盖真实 24 个工作会话加共享会话的退出与 Windows 非正常宿主退出。

## 8. 主题与布局扩展

`UiThemeManager` 跟随 Qt 系统色彩方案，在旧 Qt 中回退到 palette 变化；`PanelThemeColors` 提供文字、边框、背景等语义色。主窗口通过 listener 更新自身控件，信息页容器广播 `apply_theme()`，共享目录/文件列表用 [`qt_theme.py`](../../app_common/qt_theme.py) 更新本层控件。

标签筛选栏的 `changeEvent()` 先调用 `super()`，随后 `_apply_tag_filter_theme()` 原地修改现有按钮样式。信息页也复用现有标签/编辑器。主题回调不重建过滤栏、不读 XMP、不刷新筛选、不改变选择或消耗延迟页刷新；要有初始化、重入和关闭保护。

布局、输入编辑、provider 注入与状态缓存应分开。新增可编辑字段先决定保存回调与显示别名，再接控件；新增外观元素优先加语义色，不在不同页面各写一组深色常量。

## 9. 常见需求 → 修改点 → 回归

| 需求 | 入口与核心 | 优先测试 |
| --- | --- | --- |
| 目录根/子目录、报告陈旧路径 | `_panel.py.load_directory()`、`_workers.py`、`_browser_core.py` | [缓存路径](../../app_common/tests/test_file_browser_cache_paths.py)、[只读报告](../../app_common/tests/test_report_db_read_only.py) |
| 文件列表新列/过滤项 | `_models.py`、`MetadataLoader._parse_rec()`、`_path_matches_active_filters()` | [列表元数据](../../app_common/tests/test_file_browser_metadata.py)、[标签过滤](../tests/test_photo_tags.py)、[镜头过滤](../tests/test_lens_filter.py) |
| 新图片格式或预览策略 | [image_formats.py](../../app_common/image_formats.py)、`preview_panel.py`、[thumb_stream.py](../../app_common/thumb_stream.py) | [预览策略](../tests/test_preview_panel_policy.py)、[目录响应](../tests/test_directory_selection_responsiveness.py)、[格式](../../app_common/tests/test_image_formats.py) |
| 连续浏览 FPS/缓存复用 | `_panel.py` 导航计时器、Main 的两个快切槽、`cached_quick_preview_for_path()` | [快切策略](../tests/test_fast_preview_policy.py)、[按键导航](../../app_common/tests/test_file_browser_key_navigation.py) |
| 新相机焦点或方向修正 | `focus_preview_loader.py`、`FocusBoxLoader`、`focus_calc.py` | [焦点预览](../tests/test_focus_preview_loader.py)、[焦点算法](../../app_common/tests/test_focus_calc.py) |
| 标签分组、搜索或持续菜单 | `PhotoTagConfig`、`tag_menu.py`、信息页 provider | [树菜单](../tests/test_tag_tree_menu.py)、[信息页菜单](../tests/test_image_info_tag_tree.py) |
| 批量标签、撤销/重做 | `PhotoTagSidecarStore`、`photo_tag_commands.py`、`TagHistoryActions` | [标签历史](../tests/test_photo_tag_history.py)、[菜单与工具栏](../tests/test_main_window_tag_history.py)、[快捷键与输入框](../tests/test_tag_history_actions.py)、[异步竞态](../tests/test_photo_tag_concurrency.py) |
| 备注/标题/EXIF 字段写入 | Main 保存回调、`metadata_edit_sync.py`、`PhotoMetaDataXMP` | [编辑同步](../tests/test_main_window_metadata_sync.py)、[中文与 XML 字段替换](../../app_common/tests/test_xmp_field_replacement.py) |
| 重命名/复制/剪切及侧车 | Main 重命名；共享 `_paste_clipboard_to_current_dir()` 及事务 helpers | [窗口文件操作](../tests/test_main_window_safety.py)、[剪贴板侧车](../../app_common/tests/test_file_browser_clipboard_sidecars.py) |
| 主题/布局/信息页懒加载 | `ui_theme.py`、`ImageInfoTabWidget`、各页 `apply_theme()` | [主窗口主题](../tests/test_main_window_theme.py)、[标签栏主题](../tests/test_tag_filter_theme.py)、[懒加载](../tests/test_image_info_lazy_loading.py) |
| 鸟清晰度阈值、字段或菜单 | [`bird_sharpness/scoring.py`](../../bird_sharpness/scoring.py)、[`bird_sharpness_fields.py`](../../app_common/bird_sharpness_fields.py)、`BirdSharpnessController` | [算法与评分](../../bird_sharpness/tests/test_bird_sharpness.py)、[无鸟复检](../../bird_sharpness/tests/test_focus_recheck.py)、[字段与显示](../../app_common/tests/test_bird_sharpness_fields.py)、[控制器](../tests/test_bird_sharpness_controller.py) |
| 连拍分组规则或菜单 | [`app_common/burst_info.py`](../../app_common/burst_info.py)、`BurstInfoController` | [规则与 XMP 读回](../../app_common/tests/test_burst_info.py)、[批量刷新与底框](../../app_common/tests/test_file_browser_burst_groups.py)、[控制器](../tests/test_burst_info_controller.py) |
| 工作线程或关窗逻辑 | 所有者的 request/finished/shutdown 方法 | [EXIF 生命周期](../tests/test_exif_worker_lifecycle.py)、[窗口关闭](../tests/test_main_window_safety.py)、[共享关闭](../../app_common/tests/test_file_browser_shutdown.py) |

重命名会先检查源图和同目录同名 XMP 的目标冲突，支持大小写改名并在失败时回滚。剪切/覆盖使用共享文件事务；源数据或目标原文件无法完整恢复时必须保留恢复文件并报告位置。新增文件动作应复用这些路径，不能只移动图片而遗漏侧车。

## 珍禽入册（鸟名归档）

[`BirdArchiveController`](../superviewer/bird_archive_ui.py) 通过文件菜单 extender 在列表和缩略图右键菜单顶部插入加粗、金色鸟章的“珍禽入册”，主菜单“文件”提供入册入口，归档设置统一放在“设置 → 用户选项 → 珍禽入册”页；用户选项左侧各 Tab 均带图标，珍禽入册沿用金色鸟章。`ArchiveOptionsForm` 由用户选项页和 `ArchiveDialog` 共用，明确显示移动/复制方式、目标目录及拍摄时间前缀；取消用户选项不写配置，确认时仅保存有修改的归档设置（未配置目录不阻止保存其他选项），实际入册仍要求选择目录。配置原子写入用户状态目录 `bird_archive.json`，不写仓库内的运行配置。控制器只在 GUI 线程快照实际源路径和报告行，`ArchiveWorker` 承担元数据读取与磁盘操作，持有至真正 `QThread.finished`；停止/关闭完成当前照片组后不再开启下一组。成功移动清除对应 A/B 旧路径预览和编辑目标，批次结束按实际源路径建立只读报告 tombstone、清除路径绑定的标签历史，并刷新当前目录。

无 Qt 核心 [`bird_archive.py`](../superviewer/bird_archive.py) 的 `archive_photos()` / `ArchiveSession` 按源目录和同 stem 分组：鸟名以 XMP 为先、报告次之、内嵌元数据保底；缺鸟名跳过，损坏 XMP 报错。默认文件名 `YYYYMMDD_HHMMSS_原文件名`，缺拍摄时间明确标记“日期未知”，可关闭前缀。鸟名和文件名经过 Windows 非法字符/设备名处理，目录与冲突索引使用 Unicode NFC 与大小写无关比较，照片及 XMP/其他扩展名占用同一 stem 时整组追加 `_002` 等序号。`archive_format_directory()` 复用共享 `image_formats`，在鸟名目录下将 RAW 和 HIF/HEIF/HEIC 放入 `RAW`、PSD 放入 `PSD`、PNG/JPG/JPEG 放入 `Export`；其他受支持格式保留鸟名目录。子目录按需创建，已有大小写不同的同名目录复用，目录不能通过符号链接逃出所属鸟名目录。旧版平铺照片可以再次入册完成分类，已经位于对应格式目录的照片不会重复入册。同组 RAW/JPEG/PSD 在所有目标格式目录中共同分配一个 stem，任一目录有冲突便整组加相同序号；每个目录各有一份同名 XMP。未选择的兄弟照片不移动，并保留它需要的源 XMP。

归档前由 `PhotoMetaDataXMP` 把缺少的报告字段保存到源侧车（保留标准 XMP 用户值），对指向源照片的显式 RDF 文件引用规范化为可迁移主资源。照片本身和 `report.db` 不写元数据。文件转移复用共享 [`transfer_file_pairs()`](../../app_common/file_transactions.py)：原剪贴板事务提取到无 Qt 模块，浏览器兼容入口保留；归档使用独占发布，避免覆盖并发出现的目标，跨卷/不支持硬链接时有复制回退，失败恢复照片和侧车；恢复不完整保留完整副本并在结果中报告路径。跨格式目录的额外 XMP 使用有作用域所有者的临时副本作为独立复制源，与所有照片及原侧车参加同一事务，避免一源多目标的回滚歧义，临时副本在成功或失败后均清理。

选中 RAW/HIF/HEIF/HEIC 时，`find_same_stem_acr_sidecar()` 按同目录、Unicode NFC 和大小写无关的 stem 查找 `.acr`，原样带入 `RAW` 子目录，使用照片分配的日期前缀与冲突序号。ACR 不解析、不生成、不写入元数据；不影响仅选择成片时的源 ACR。源目录仍有未选中的同名照片时复制保留源 ACR，否则随移动入册移走；复制入册始终保留源文件。多个匹配 ACR、非普通文件或符号链接会使该组失败。照片、XMP 和 ACR 参加同一个转移事务，ACR 暂存/发布失败及后续 XMP 失败均回滚整组。

CLI 与 GUI 共用核心：在仓库根使用共享 `.venv` 执行 `python -m SuperViewer.superviewer.bird_archive --directory <归档目录> --mode move <照片...>`；`--mode copy` 保留源图，`--no-date-prefix` 保留原名（冲突仍加序号）。CLI 显式关闭 ExifTool。模块由入口静态导入且已包含在现有 `collect_submodules("superviewer")` 打包收集中，鸟章由 QPainter 绘制，无新增资源依赖。回归：[归档规则与真实 XMP](../tests/test_bird_archive.py)、[菜单/配置/线程/真实列表和缩略图窗口](../tests/test_bird_archive_ui.py)、[共享文件事务](../../app_common/tests/test_file_transactions.py)、[现有剪贴板回滚](../../app_common/tests/test_file_browser_clipboard_sidecars.py)。

## 批量 RGB 降噪

[`DenoiseController`](../superviewer/denoise_controller.py) 通过现有目录/文件菜单 extender 接入窗口，沿用真实源路径解析，保有 `DenoiseWorker` 至实际 `QThread.finished`。窗口关闭请求取消并等待所有降噪动作结束。用户选项对话框的降噪页通过共享 `superviewer_user_options` 保存规范化配置，设置不触发图片解码或模型载入。

[`image_denoise.batch.run_batch()`](../../image_denoise/batch.py) 负责输入快照、Unicode/大小写无关输出命名、内存预算和有界提交；GUI 使用现有 `BrowserWorkPool` 的 `WorkKind.ANALYSIS` 与需求租约，CLI 使用自己拥有的有界 executor。单图 [`DenoiseAction`](../../image_denoise/actions.py) 调用无 Qt 的 [`denoise_file()`](../../image_denoise/pipeline.py)，完成高位深 sRGB 解码、可取消分块推理、元数据及 TIFF/JPEG/XMP 发布。此链路独立于受保护的预览缓存与 RAW 显示开关。

模型只在后台首次使用时加载。固定模型清单及查找在 `image_denoise.models`。Apple 芯片上的大图通过 [MPSGraphRunner](../../image_denoise/mps_graph.py) 执行同一套 FP32 权重，[构建工具](../../build_tools/denoise_mpsgraph.py) 从 NAFNet 的前向实现生成计算图并编译系统框架桥接库。原生推理失败时，`DenoiseEngine` 丢弃整张中间结果并用 PyTorch MPS 重试。算法、默认设置、资源和 CLI 详见 [批量降噪](../../docs/image_denoise.md)，回归位于 `image_denoise/tests` 和 Viewer 的 `test_denoise_controller.py`。

[CUDA 分块校准](../superviewer/denoise_cuda_calibration.py) 用真实照片运行正式分块与融合流程，对照 1、2、4 块的完整图像。索尼 RAW 同时经过 Camera RAW 的目标外观显影。[本机校准记录](../../image_denoise/cuda_profile.py) 保存通过画质和速度比较的批次及实测显存需求。`DenoiseEngine` 在匹配的 CUDA 环境读取该记录，按原顺序融合，尾数使用单块。

## SuperPicky 识鸟

[`BirdIDController`](../superviewer/bird_identification_controller.py) 在照片/目录右键菜单接入单张、多选和目录（可递归）识鸟；独立 `BirdIDWorker` 顺序访问本机 SuperPicky HTTP 服务。无 Qt 核心 [`bird_identification.py`](../superviewer/bird_identification.py) 共用原文件路径解析后的输入、扫描去重、协议校验、置信度分流和 XMP 保存，CLI 复用相同入口，不导入 SuperPicky 的模型栈。

已确认鸟种沿用 `bird_species_cn` / `bird_species_en` / `birdid_confidence` 并同步标准标题；低置信度沿用 `alt_species_*` / `alt_confidence`。完整响应保存在 XMP 的 `birdid_response`。同一事务还将服务返回的全部候选按原始顺序写入 `birdid_candidates` JSON 数组（`cn_name`、`en_name`、0–100 数值 `confidence`），自动确认、待确定和手动采纳共用 `candidate_fields()`；重新识别替换列表，手动采纳保留全部候选。共享 `PhotoMetaDataXMP.write()` 将标准与私有原生字段一次原子发布；识别期间的照片/侧车变更使该结果跳过写入。完成后按当前列表同侧车路径局部同步缓存与信息页，不重新选图；保留未提交备注，拒绝晚到回调，主窗口关闭等待真正的线程完成。识鸟进度由 [`BirdIDResultsTable`](../superviewer/bird_identification_table.py) 按每候选一行呈现；模型持有结果/候选索引与采纳状态，委托绘制可见按钮，支持双向滚动和完整字段提示。`BirdIDAdoptWorker` 调用核心 `adopt_candidate()` 后台采纳指定候选，与自动确认共用字段映射，提交前核对原图及已保存 XMP 的指纹；实际 `QThread.finished` 后才释放 worker 并同步界面，关闭时等待识别和采纳两个线程。拼音/拍摄地更新仍使用文本进度窗。

最前面的“分组”列在表格网格绘制后以连续括线连接同一 `ResultEntry` 的候选，照片间断开，选中行和滚动裁剪不打断组内连线；逻辑列追加后移到视觉首列，保留原有预览/采纳列索引。照片列使用 [`BirdIDThumbnails`](../superviewer/bird_identification_thumbnails.py) 显示等比预览及文件名；它复用共享 `ThumbnailLoader`、列表的 `ThumbnailMemoryCache`、`BrowserWorkPool` 和报告/每文件磁盘缓存解析。只请求可见照片的 256 档缩略图，同照片候选去重；表格绘制不读取磁盘或解码，保留最多 64 张结果。目录和报告上下文在识别开始时快照，隐藏/滚动/换批次使旧请求失效，协调器保有唯一 loader 至真实 `finished` 后才交接；控制器退出条件也等待预览线程结束。回归见 [识鸟表格预览测试](../tests/test_bird_identification_thumbnails.py)。

照片右键“选择候选鸟名…”通过同一 `BirdIDWorker` 的只读模式调用 [`load_saved_candidates()`](../superviewer/bird_identification_candidates.py)，不访问识鸟服务。新 `birdid_candidates` 优先，缺字段时回退完整响应；两者都缺失时兼容现有 XMP 的旧 `alt_species_*` / `alt_confidence` 和“鸟名（待确定 N%）”标题，并通过共享 `PhotoMetaDataReportDB` 只读补充旧候选。同名且分数匹配标题的四舍五入值时才补回英文名和精确分数，XMP 候选优先，旧格式只恢复单个候选，不自动确认；新版 JSON 损坏不降级为旧记录。以原始候选索引维护数据身份，表格只按置信度排序显示，保留当前已采纳项，无已采纳项时选中最高分。详情按中英文名与置信度匹配，保存保留原始响应及候选顺序，旧记录可“采纳并补存”；旧标题/alt 候选采纳时去掉标题的待确定后缀、补存候选列表，不伪造服务原文。实际写入沿用侧车指纹保护与元数据局部同步。回归见 [保存候选读取/采纳](../tests/test_bird_identification_candidates.py) 与识鸟控制器的列表/缩略图实窗测试。

旧侧车可能在多个 RDF Description 中重复追加星级、精选或分析评分。共享 `PhotoMetaDataXMP._deduplicate_photo_scalars()` 在交给 ExifTool 前只修复暂存副本中的这些已知标量，按现有读取顺序保留最后非空值；不碰未知属性、带限定信息的值或其它资源。整个写入成功才发布，失败保留原侧车。回归见 [test_xmp_exiftool_writes.py](../../app_common/tests/test_xmp_exiftool_writes.py)。

结果表以照片组为单位将待确定、可重试的采纳失败和需补存候选置顶，同一优先级保持结果到达顺序，组内保持置信度降序。采纳成功或结果过期时使用 Qt 行移动通知重排整组，维护 `first_row`、候选原始索引及持久选区，避免按钮指向另一张照片；新增置顶组不抢走已有选择。可用的“采纳 / 采纳并补存”按钮绘制绿色填充、白字和键盘焦点虚线，悬停加深；已采纳、保存中和过期等禁用状态沿用中性样式，行选中色与主题不会覆盖绿色。排序为 UI 行为，不改变 XMP 或服务结果顺序。回归见 [表格排序与绘制](../tests/test_bird_identification_table.py) 及识鸟控制器的后台采纳测试。

服务接口及返回字段限制、使用和验证见 [识鸟说明](../../docs/bird_identification.md)。

“逐只识别”由同一 `BirdIDController` / `BirdIDWorker` 管理设置、任务和关闭生命周期。多选及当前目录/递归目录一次入队，按照片顺序执行，复用一个 analyzer；SuperPicky 分类器的 `_CLASSIFIER_INFER_LOCK` 串行推理，因此不并发提交。
结果经 32 项有界队列交付，控制器定时按 8 张/8 ms 预算增量刷新，真实 `QThread.finished` 后继续排空结果才释放 worker。停止/关闭不启动后续照片，已保存结果保留。
[`PerBirdResultsTable / PerBirdResultsModel`](../superviewer/per_bird_results_table.py) 扩展原 `BirdIDResultsTable` 的模型注入与照片分组插入接口，复用预览委托、滚动和缩略图生命周期，每只鸟一行、编号保持检测身份；待确定或失败照片组置顶，隐藏整图候选采纳列。核心 `BirdIDResult.response["individuals"]` 携带本轮逐只记录（跳过时读已有列表），失败/取消标明未保存；空结果保留照片状态行。整批只开一个结果窗，顶部汇总照片及已保存鸟体状态。回归见 `test_per_bird_results_table.py`、`test_bird_identification_controller.py` 的多选/目录范围、有界交付与停止测试。
设置窗口的「前置检测」复用 `AnalysisParamsForm`，通过 `PerBirdOptions.analysis_overrides` 独立覆盖模型、检测/去重/排除等参数（会话内保留，关闭覆盖即沿用全局）；`make_analyzer()` 统一合并并强制不限制鸟数/清晰度最小鸟框，参数随结果保存 XMP，不改全局设置。
无 Qt 核心 [`per_bird_identification.py`](../superviewer/per_bird_identification.py) 调用现有
`BirdSharpnessAnalyzer.analyze()` 的最终 `birds`，按原尺寸最小宽高过滤，逐只临时 JPEG 调用服务，
将鸟名、置信度、原图区域及失败状态一次保存至 XMP 的 `birdid_individuals` 列表；
每只另存所选候选索引、学名/拼音/说明/稀有度/IUCN/国家保护等级快照及完整服务响应。
`individual_species_metadata()` 为旧记录从匹配候选恢复属性，不借用整图等级；
`IndividualBirdsPanel` 按编号、鸟名/置信度、徽章/检测信息分列，复用 `rarity_badge` 用户样式，
列表上方原生下拉框支持编号、可信度、稀有度分别升序/降序，默认编号升序，切图及刷新保留窗口内选择。
`_sorted_individuals()` 按原始数值生成独立显示顺序，缺失值始终置后，同值按编号升序；稀有度沿用逐鸟属性兼容读取。
排序只影响视图，不修改 XMP 或检测编号；悬停框、徽章刷新与设为主要鸟名都从对应显示记录取原始身份，无独立 CLI。
排序栏下方“显示编号”复用共享 `ToggleToolButton`，默认关闭、窗口内保留；`IndividualBirdHover.set_numbers_visible()` 同步 A/B 开关，
每侧 `PreviewPanel.set_photo_metadata()` 沿用拍摄信息的源图缓存入口，只保存逐鸟列表/坐标说明，开启时惰性解析、更新时失效。
`_apply_individual_numbers()` 按本侧实际 RAW 裁切映射，`IndividualBirdOverlayMixin` 在鸟区域左上角绘制原始编号，标签随字体、保持屏幕大小。
切图先清空旧缓存，后台元数据与 RAW 升级局部刷新，长按播放隐藏且不解析逐鸟列表；停止后从缓存恢复。
关闭或隐藏信息面板不改变开关，切目录保留非活动侧编号；编号不居中、不启动识别/解码、不参与导出。回归见 `test_individual_bird_numbers.py`。
编号色块使用该鸟稀有度徽章背景色；预览为空心框，独立读取 `bird_hover_color` 用户选项（默认红色）。`refresh_badges()` 同步用户配色及当前鸟名悬停框；
鸟名右键通过 `primary_requested` 交给 `PrimaryBirdController`：后台调用
`per_bird_primary.set_primary_individual()` 核对列表快照并复用候选字段映射写 XMP，
`MetadataResultSync` 同步主鸟属性；`BirdIDController.primary_bird` 持有工作线程直到 finished，
并纳入主窗口关闭等待。离线 CLI 共用相同核心，逐只记录及备注/标签/评分保留。
`TraceBirdList.set_rows(details=...)` 将扩展信息列及子控件纳入同一悬停行，清晰度 Debug 保留三列。
`birdid_individuals_info` 记录来源/坐标系/参数，CLI 共用该核心。共享 `MetadataLoader._parse_rec`
保留这两个字段，`MetadataResultSync` 局部更新图片信息而不重选照片。
[`per_bird_identification_ui.py`](../superviewer/per_bird_identification_ui.py) 将保存结果呈现在图片信息底部，
复用从 Debug 窗口抽出的 [`TraceBirdList`](../superviewer/bird_result_list.py)；
`IndividualBirdHover` 校验 A/B 源图身份，`IndividualBirdOverlayMixin` 单独绘制悬停框，
用视口实际 RAW camera crop 映射，退出悬停/切图/播放清除且不参与导出。
工具栏不提供悬停居中开关，鸟名悬停始终居中。`TraceBirdList.set_rows(name_only_hover=True)` 拆分鸟名与置信度，仅鸟名接收悬停；Debug 保留整行悬停。`IndividualBirdOverlayMixin` 按已映射的悬停框只平移，不更改 zoom；允许边缘留白，悬停期间优先于相机焦点居中，异步完整预览保留该视野。`individual_centered` 取消首张图待执行的自动适应，并更新 A/B 联动基准而不移动另一张照片；离开悬停只撤框，不主动跳回。
相关回归：`test_per_bird_identification.py`、`test_per_bird_identification_ui.py`、`test_bird_identification_controller.py`。

手动指定入口由 `BirdIDController` 持有的 [`BirdCatalogController`](../superviewer/bird_catalog_controller.py) 注册照片右键菜单，并纳入同一退出等待。无 Qt [`bird_catalog.py`](../superviewer/bird_catalog.py) 复用本机 HTTP 传输，独立调用 `/birds/search` 分页列表与 `/birds/detail` 身份绑定详情；CLI 复用协议校验和 `apply_bird()`。目录请求有代次、取消和单一待处理请求，真实 `QThread.finished` 后交接，旧搜索/详情不能启用当前选择的保存按钮。批量写入采用有界队列及定时分批 `MetadataResultSync`，网络请求前记录照片/侧车指纹，详情变化和晚到本地编辑均拒绝提交；写入只走 `PhotoMetaDataXMP` 原子事务。手动指定清除旧置信度，保留历史识别候选、用户备注和标签，保存独立的学名/各类拼音/简介/目录来源字段。回归见 [核心协议及 XMP](../tests/test_bird_catalog.py)、[Qt 生命周期](../tests/test_bird_catalog_controller.py) 与 `test_bird_identification_controller.py` 的列表/缩略图真实窗口验证。

手动指定窗口初始聚焦过滤框，URL 同行置右；双击列表鸟名和应用按钮共用保存流程。双击等待详情时以请求代次及鸟种/版本 ID 绑定待应用动作，过滤、换鸟或关窗会使其失效。保存进度及异常直接显示在原窗口，全部提交并完成缓存同步后自动关闭，不再创建独立进度/成功弹窗；部分失败保留窗口供查看原因。

## 10. 扩展与验证步骤

1. 从上表定位控件入口和状态所有者，阅读对应测试；涉及共享实现时同时检查 BirdStamp 调用。约定源图路径、显示路径、缓存路径，明确是否需要写 XMP。
2. 数据规则放在 store/helper/model；GUI 槽负责协调。长 I/O 通过已有 worker 接口扩展，增加 token/版本号和关闭检查；局部数据变动发局部信号，不整页刷新。
3. 先验证有风险的边界：缓存命中/未命中、实际路径与报告路径不一致、写失败、旧结果晚到、快速切换和关窗。标签写入还要检查已有标签与未配置 keywords 的保留。
4. 使用根 `.venv` 编译改动文件并执行对应回归；共享预览/导航变更追加 BirdStamp 对应测试。新增模块需要同步打包收集和本文定位表。

在仓库根目录，Windows PowerShell 示例：

```powershell
$env:QT_QPA_PLATFORM='offscreen'
.\.venv\Scripts\python.exe -m py_compile SuperViewer/main.py SuperViewer/superviewer/preview_panel.py
.\.venv\Scripts\python.exe -m pytest -q SuperViewer/tests
.\.venv\Scripts\python.exe -m pytest -q app_common/tests/test_file_browser_key_navigation.py app_common/tests/test_file_browser_cache_paths.py app_common/tests/test_file_browser_shutdown.py
```

macOS 使用同一根环境的 `.venv/bin/python3`。编译命令中的文件列表应换成实际改动文件；打包入口与依赖约束见根 [README](../../README.md) 和应用 [Windows spec](../SuperViewer_win.spec) / [macOS spec](../SuperViewer_mac.spec)。

Qt 测试在窗口构造前隔离 `paths_settings` 的应用/用户状态目录与共享运行选项，缓存指向临时目录；用临时图片/XMP，不对真实图库做写入 smoke。整个进程保留一个 `QApplication`，不要让 fixture 销毁后再次创建。需要完整窗口和实际事件的范例见 `test_directory_selection_responsiveness.py`、`test_main_window_theme.py`。

卡顿排查先看根 `logs/SuperViewer.log`（打包版为 `~/Library/Logs/SuperViewer/app.log`；可通过 `APP_COMMON_LOG_FILE` 重定向；超过 10 MB 滚动，保留 5 份，见 [app_common](../../app_common/README.md)）及 `perf_probe`：区分扫描、列表应用、`set_image`、信息页读取和后台批次等待。必要时使用临时只读探针或线程栈定位阻塞，再修改调度；不要先放宽等待时间或把整图解码藏进缩略图 fallback。

## 11. 视频浏览、封面与播放

视频格式和无 Qt 的探测/抽帧入口集中在共享 [`video.py`](../../app_common/video.py)：`VIDEO_EXTENSIONS`、`probe_video()`、`video_thumbnail_rgb()`。实现参考 SuperVideo 的 FFmpeg 抽帧与等比缩放方式；本工程不依赖旁边的 SuperVideo 目录。`run_video_tool()` 限制同时运行的子进程数量，设置超时、取消与 Windows 隐藏控制台，并在退出前回收进程。

- **发现与缓存**：`FileListPanel.include_videos` 默认关闭，Viewer 子类启用；`DirectoryScanWorker` 在现有照片/报告列表之后补充当前范围的视频，报告模式仍遵循子树范围。图片扩展名定义不混入视频，所以 BirdStamp 的图片发现不变。视频封面走现有按文件定位、按尺寸分档、内存/磁盘缓存路径；`_resolve_thumb_source_path()` 保持视频源身份，不复用同名照片的报告 JPEG。缩略图 worker 将停止信号传给 FFmpeg；列表模式仍不生成封面。
- **信息模型**：`MetadataLoader` 在原有 XMP/文件读取之后探测视频，把只读技术字段存入 `video_info`。Viewer 列表模型追加时长、视频分辨率、帧率、视频编码列，使用数值排序；缩略图角标显示播放符号和时长，未读到时长时显示格式。BirdStamp 不增加视频列。刷新/重建后保留角标数据。
- **选择与预览**：[`MediaPreviewPanel`](../superviewer/video_preview.py) 继承原 `PreviewPanel`，所有照片选择仍走原有小图、大图、RAW 策略。视频先复用当前尺寸封面，再由单个 `_VideoProbe` 异步补充信息与最大 1024 px 封面，显式播放、定位或逐帧操作才创建 Qt Multimedia 播放源；单纯选中文件不创建。快切只显示缓存，不开播放器、不启动探测；进入长按导航即停止旧播放，即使下一帧缓存尚未就绪。
- **播放与界面**：`VideoPlayerView` 使用 PyQt6 `QMediaPlayer` / `QAudioOutput` / `QVideoWidget`，提供上一帧、播放/暂停、下一帧、重播、定位、0.25–2 倍速和音量/静音。回放按钮、倍速和音量共用一行：上一帧/播放/下一帧/重播靠左，倍速/静音/音量靠右，中间弹性空白；毫秒时间位于时间轴上方状态行右侧，时间宽度随字体/视频时长调整，预览区吸收剩余空间。点击视频画面取得焦点后，空格切换播放（忽略空格自动重复），左右键暂停并前后移动 1 帧；Home/End 经 `seek_boundary()` 定位首帧/尾帧且保持原播放状态；时间轴和回放按钮使用同样按键，A/B 只作用于获得焦点的一侧，文件列表/输入框/音量/倍速保留原生操作。无 Qt 的 [`FrameClock`](../superviewer/video_playback.py) 从绝对帧号换算毫秒，优先使用加载后的 Qt 视频轨帧率精度，尚未加载时用探测帧率；定位严格落在帧内以避开 Qt 对前帧结束边界的包含，首尾钳制且连续步进累计目标帧，使用实际显示帧时间而非低频 positionChanged 回调计算首次步进。未知帧率禁用逐帧按钮；变帧率素材按轨道标称帧率步进，不保证与每个不等长源帧一一对应。回放属于窗口状态，不新增 CLI。`MainWindow` 在右侧堆叠容器中切换照片信息页与 `VideoInfoPanel`，视频不走照片信息、EXIF 或焦点 UI。视频模式禁用照片构图/焦点/缩放工具；不会修改照片构图设置。信息页展示容器、时长、显示分辨率、帧率、编码、总码率、音轨、大小与文件修改时间。帧率来自 FFmpeg 头信息，变帧率素材不是逐帧统计。
- **音频波形时间轴**：[`WaveformSlider`](../superviewer/waveform_slider.py) 在进度条绘制整段音轨的相对峰值包络、已播放区域和播放头，支持点击、拖动、键盘定位与悬停时间提示；首次定位加载并显示目标帧、保持暂停；播放中定位继续播放，暂停定位保持暂停。波形与播放均使用首条音轨，音量/静音/倍速不改变时间坐标。共享无 Qt 核心 [`audio_waveform()`](../../app_common/audio_waveform.py) 用 FFmpeg 在每个窗口先归约所有声道的峰值，再输出少量时间戳数据；不会混合反相声道，也不在 Python 保存整段 PCM。默认 2048 个峰值点、上限 4096，按音频时间戳保留晚开始/短音轨的空白，显示时按全段峰值归一化并开方增强弱信号。进程沿用共享并发上限、Windows 隐藏窗口、120 秒超时及取消回收；进程内 LRU 最多 16 项，以路径/大小/纳秒修改时间/时长/分辨率失效。原有 `_VideoProbe` 先发送信息/封面再提取波形，单 worker 保留至真实 `finished`；结果按选择代次过滤，快速导航不提取，切换/关闭取消。无音轨或提取失败只显示状态，已知时长仍可定位与播放。只读 CLI：`python -m app_common.audio_waveform <视频路径> --bins 2048`（使用根 `.venv`）。回归见 [test_audio_waveform.py](../../app_common/tests/test_audio_waveform.py) 与 [test_video_waveform.py](../tests/test_video_waveform.py)。
- **视频序列帧带**：[`FilmstripSlider`](../superviewer/filmstrip_slider.py) 位于音频波形上方，复用 `WaveformSlider` 的时间坐标、点击/拖动、键盘和悬停提示；两条时间轴同步播放头与定位；序列帧带和波形按下即定位，按住拖动时持续刷新实际解码画面，均经 `_seek_preserving_state()` 保留原播放意图：播放中继续播放，暂停/首次定位/结束后定位显示目标帧并保持暂停。Home/End 也走此入口，End 使用尾帧帧内时间而不是视频结束时刻。`VideoPlayerView._seek_to()` 统一提交定位，首次加载时等待 LoadedMedia 且可定位之后提交 setPosition，只有原状态为播放才调用 play，避免 seekableChanged 提前到达时定位被丢弃；等待期间空格可改变播放意图，切换文件/快切/关闭清空待定位和播放意图。`WaveformSlider.position_scrubbed` 只报告鼠标按下/移动，不把播放器同步位置误当新请求；每侧 `VideoPlayerView` 的单次计时器每 33 ms 合并为最新拖动位置，连续移动也持续取帧，两条轴共用帧内定位。松开立即提交最终位置并取消尾请求；切文件、快切、关闭和解码错误清空计时器。首次加载期间已知时长的时间轴保持可拖动，避免临时不可定位状态让 Qt 提前触发松开。两条时间轴上下对齐并占满整行，当前位置/总时长文字放在上方状态行右侧，按最宽时长及当前字体预留宽度避免播放时抖动。缩放窗口只重排已有缩略图，画面保持比例并居中裁切，尚未到达的格暂借最近已到的画面，深浅主题随调色板更新。无 Qt 核心 [`video_frames()`](../superviewer/video_frames.py) 均匀采样最多 32 帧、每帧最长边 192 px：先按 0、16、8、24… 由粗到细逐格做只解关键帧的输入定位（`-skip_frame nokey -noaccurate_seek -copyts`，不解码 GOP，关键帧不可用时该格退回精确定位），整条很快铺满；若多格解出同一关键帧（GOP 长于格距），30 秒以内的片段用一次顺序解码（`select` 每格首帧 + `showinfo` 时间）替换为精确画面，更长的视频只对这些格精确定位，精确化失败或超时保留关键帧结果。实测 10 秒 4K HEVC 首帧约 0.1 秒、32 格约 2.3 秒（原逐格精确定位约 21 秒）。短视频减少帧数，无音轨也可显示。独立 `_FilmstripProbe` 在信息探测完成后逐步交付小图，不等待波形完成；复用共享子进程并发限制、Windows 隐藏窗口和取消回收，单次最长 12 秒、整轮 45 秒。完整结果缓存最多 8 个视频（约 28 MB RGB 上限），按路径/大小/纳秒修改时间/时长/帧率失效；快速导航不抽帧，切换或关闭取消并拒绝旧结果，抽帧失败不影响波形与播放。只读提取 CLI：根 `.venv` 执行 `python -m SuperViewer.superviewer.video_frames <视频路径> --output <序列帧.png>`。回归见 [test_video_filmstrip.py](../tests/test_video_filmstrip.py) 与 [test_video_controls.py](../tests/test_video_controls.py)（真实 Qt 解码帧时间、24/29.97 fps 双向步进、首次定位保持暂停、按住时双向实时解码、播放/暂停时点击与拖动、密集移动合并与松开/切换清理、Home/End 首尾帧、加载期间播放意图、焦点与自动重复及快切清理）；A/B 键盘隔离见 [test_viewer_ab_preview.py](../tests/test_viewer_ab_preview.py)。
- **线程与关闭**：预览以 token + 路径拒绝旧结果；信息/波形和序列帧各自拥有单个 worker，只保留各自最新 pending 请求，直到旧 `QThread.finished` 被处理才交接。切文件/目录及关闭时停止播放器、清空源、取消探测与抽帧。停止音频与视频定位（`_set_player_position()`）通过 Qt 元调用释放 GIL，避免 FFmpeg 音频线程的 SIP 断连回调与 Python 主线程互等，尤其是连续首尾跳转。损坏文件/缺少工具显示错误并保留手动播放入口。
- **依赖与打包**：Viewer requirements 增加 `imageio-ffmpeg`；默认使用其平台二进制，也支持 `SUPERVIEWER_FFMPEG`、已有工程 FFmpeg 或 PATH。三个 Viewer spec（macOS、Windows 单应用和 Windows 合并）调用 `build_tools.viewer_ffmpeg.collect_viewer_ffmpeg()` 显式收集平台 FFmpeg 和资源子包；依赖或二进制缺失时直接停止构建，不能仅记录 optional-import 警告后交付不完整应用。构建脚本优先仓库根 `.venv`，Qt Multimedia hook 负责播放器插件。使用应用入口 `--check-video <path> --output <json>` 可在真实打包环境只读检查信息和封面解码，不启动目录扫描或写入缓存。Windows 64 位需要在相应环境安装 requirements 后重新构建并进行平台播放验证。

回归入口：[共享视频与扫描测试](../../app_common/tests/test_video.py)、[真实抽帧/播放/切换/关闭与混合目录测试](../tests/test_video_preview.py)，以及原有预览策略、快切、键盘导航、缓存与 BirdStamp 导航/构图网格测试。命令行信息检查可在根目录执行 `.venv/bin/python3 -m app_common.video /path/to/视频.mp4`（Windows 使用 `.venv\Scripts\python.exe`）。
### 视频完整 PNG 帧导出

列表和缩略图的视频右键提供“提取全部帧为 PNG…”，多选时只处理其中的视频。用户选项“视频处理”页通过 [`VideoFrameOptionsForm`](../superviewer/video_frame_options_form.py) 编辑 `video_frame_output_mode`（`source_subdir` 默认 / `fixed` / `ask`）、`video_frame_output_directory` 和 `video_frame_suffix`（默认 `_Frames`，可留空）。共享 `superviewer_user_options` 归一化并保存配置；后缀限制为 64 字符以内的合法文件名片段，不能用路径跳出输出根目录。表单只编辑草稿，确认后保存；固定模式校验绝对根目录，切换模式保留输入。

每批任务捕获设置快照：默认按解析后的实际视频源路径，在各自所在目录独立创建 `<视频名>_Frames`；固定模式使用指定根目录；询问模式每批选择一次，取消不启动。三种模式都使用配置的后缀，重名追加 ` (2)` 等编号。帧按 `frame_00000001.png` 起顺序保存。保留视频显示分辨率及方向，提取第一条非封面视频轨道的所有解码帧；不缩放、不按固定帧率采样，不因变帧率丢帧或补帧。

无 Qt 核心 [`export_video_frames()`](../superviewer/video_frame_export.py) 使用已有 FFmpeg 定位与并发限制，单次顺序解码并通过 image2 原子落盘。进度/错误落入受管理临时文件，不在内存积累视频像素；Windows 隐藏子进程窗口。失败和取消保留已完成的 PNG，报告数量、错误及目录，清理未完成的 `.png.tmp`；不改源视频。CLI：根 `.venv` 执行 `python -m SuperViewer.superviewer.video_frame_export <视频...> [--output <输出父目录>] [--suffix _Frames]`，省略输出父目录时使用各视频所在目录，参数独立于 GUI 设置；Ctrl+C 取消并回收进程。

[`VideoFrameExportController`](../superviewer/video_frame_export_controller.py) 注册现有文件菜单扩展，后台串行处理视频、合并帧进度并有界交付结果；复用 `BirdIDProgressDialog` 显示帧数与结果路径，目录切换不改变已提交任务，运行中禁止重复启动。取消、Esc、关闭窗口均请求停止；主窗口关闭等待 FFmpeg 回收及真实 `QThread.finished` 后才释放任务。通过既有模块收集打包，无新增依赖。真实 FFmpeg CFR/VFR、像素完整性、中文/百分号路径、重复导出、取消、批量失败与线程生命周期回归见 [`test_video_frame_export.py`](../tests/test_video_frame_export.py)。

### 图片 PNG 导出

列表和缩略图的一级右键菜单提供“导出为 PNG…”，支持单张和多选，混选视频时只导出图片。原生目录选择框默认定位到已解析的实际源图所在目录，取消不启动任务。输出使用 `<原文件名>.png`，大小写或 Unicode 等价重名均追加 ` (2)` 等编号，不覆盖原图、已有 PNG 或 XMP。

无 Qt 核心 [`export_image_png()`](../superviewer/image_png_export.py) 复用共享格式集合，HIF/HEIF/HEIC 通过 Pillow HEIF 完整解码，其他图片使用 Pillow，PSD 必要时读取共享合成图。保持像素尺寸、显示方向、透明通道及 ICC；HEIF 沿用现有 Pillow 的 8 位显示解码。RAW 只提取内嵌 JPG：检查 LibRaw 与 ExifTool 的 `JpgFromRaw` / `PreviewImage` / `ThumbnailImage` 以及 EXIF 缩略图，取像素面积最大的可解码 JPEG，按其自身 EXIF 方向导出，不解马赛克、不调用当前预览/缩略图缓存或降噪来源；没有可用 JPG 时该文件失败，继续后续文件。只含小预览的 RAW 按实际内嵌尺寸导出，进度结果显示输出尺寸。PNG 不附带源 EXIF/XMP，源图及侧车只读。临时文件与目标同目录，编码完成后原子替换预留的新文件名，失败/取消清理未完成输出。

[`ImagePngExportController`](../superviewer/image_png_export_controller.py) 注册现有菜单扩展，解析并去重实际源路径。独立后台线程串行处理，有界队列和定时器分批显示进度，运行中禁止重复启动，可重开进度窗；复用 `BirdIDProgressDialog`，停止/Esc/关闭保留已完成图片。关闭主窗口等待真实 `QThread.finished` 及结果排空，ExifTool 调用复用取消/超时和 Windows 隐藏窗口策略。没有新增依赖或共享模块改动，沿用现有模块自动收集打包。

CLI：根 `.venv` 执行 `python -m SuperViewer.superviewer.image_png_export <图片...> [--output <目录>]`；省略目录时输出到各源图所在目录，逐张打印 JSON 结果，失败返回非零，Ctrl+C 取消。回归见 [`test_image_png_export.py`](../tests/test_image_png_export.py)：真实 HEIF/JPEG/PNG、RAW 最大内嵌图/缺失/损坏、中文路径和重名、像素/方向/透明度、写入失败/取消、列表/缩略图实窗、深浅色放大字体及线程关闭。

## 独立更新器接入

[`entry.py`](../entry.py) 在导入业务模块前调用 `SuperBirdUpdater.runtime.admit_startup()`，登记当前安装目录与进程，遇到安装事务则交给独立等待/恢复进程。源码运行默认不登记。

`main()` 在窗口显示后调用 `SuperBirdUpdater.bridge.attach()`，加入手动检查入口并延迟启动后台检查。新增更新 IPC 与照片发送 IPC 分离；退出仍调用原 `MainWindow.closeEvent`，直到所有线程和外部进程实际结束。协议、下载和事务安装均位于 [SuperBirdUpdater](../../SuperBirdUpdater/README.md)，不进入预览、文件浏览或元数据逻辑。

### 视口图标工具栏

主工具栏右端的「默认布局」和「选图模式」由 [view_layout.py](../superviewer/view_layout.py) 创建。两种布局都使用三列 128 px 档缩略图和最小宽度的详情栏，窗口余宽留给单图预览。「默认布局」以最小宽度展开目录树并保留当前详情页。「选图模式」收起目录树，将这部分宽度交给预览，显示图片信息或当前视频详情。窄窗口自动缩小卡片，各栏的鼠标区域与画面一致。[主窗口](../main.py) 切换布局时保留文件选择、排序和筛选，从 A/B 返回当前照片的单图预览。现有分栏配置继续保存宽度和紧凑网格状态，分隔条和缩略图尺寸均可手动调整。

缩略图与预览按指针所在位置分别滚动和缩放。共享画布沿用滚轮角度增量，对仅上报像素增量的设备使用垂直像素增量。真实窗口的坐标分派、三列换行和 A/B 布局切换见 [test_viewing_layout.py](../tests/test_viewing_layout.py)。

各侧 `PreviewPanel` 原有底部状态栏在分辨率、缩放和来源提示后追加快门、光圈、ISO、拍摄焦距、镜头型号、机器型号，窄窗口/A/B 分栏自动换行，缺失值显示“—”。[`preview_photo_info.py`](../superviewer/preview_photo_info.py) 复用共享浏览器的字段别名与格式化；`ViewerViewportPanel.refresh_photo_info()` 根据本侧 `source_identity_path()` 取 [`cached_preview_metadata_for_path()`](../superviewer/tagged_file_list.py) 的源照片/报告缓存，不借用另一侧当前选中项，不读取 EXIF 或探测原图。`source_changed` 覆盖普通选择、RAW/降噪来源、快切和清空；后台元数据及 XMP 编辑通过 `ViewerABPreview.refresh_photo_info()` 只更新匹配源图（含已解析旧路径）的视口，保留另一侧和原分辨率/缩放/失败提示。视频继续隐藏照片状态栏。无新增显示栏、设置或 CLI；回归见 [`test_preview_photo_info.py`](../tests/test_preview_photo_info.py)。

[ViewerViewportPanel](../superviewer/viewer_ab_preview.py) 将来源、对焦点、鸟体框、构图线/线宽、焦点居中、适应窗口与缩放放在各自 A/B 视口内；主工具栏只保留 A/B 和视野同步。图标由共享 [preview_toolbar.py](../../app_common/preview_toolbar.py) 绘制，选中态沿用 `ToggleToolButton`。构图菜单直接在一级显示全部类型的互斥单选，下方通过滑动条和右侧输入框同步设置 1–32 px 整数线宽；来源菜单保持互斥单选，缩放图标菜单包含原缩放控件；悬停说明当前模式或比例。A 的显示设置独立保留在窗口会话内，B 继续兼容原设置存储，切换激活侧不复制选项。

鸟体控制器 `set_panel_enabled()` 分侧控制绘制与分析需求，共享同源结果；隐藏侧框不取消另一侧仍需要的计算。切目录保留每侧开关，长按只读缓存。改构图线、线宽与工具栏主题不触发解码或元数据读取。回归见 [test_viewer_viewport_toolbar.py](../tests/test_viewer_viewport_toolbar.py) 和 [test_bird_body_controller.py](../tests/test_bird_body_controller.py)。

## 稀有度与保护等级

识鸟核心 [`bird_identification.py`](../superviewer/bird_identification.py) 校验服务候选的 `gbif_rarity_100`（0–100，保留 0）和可空 `iucn_category`。已确认结果通过 `PhotoMetaDataXMP` 一次原子写入私有原始字段和 SuperPicky 兼容字段（`XMP-iptcExt:Event`、`XMP-iptcCore:IntellectualGenre`）；空值清除过期数据，`birdid_rarity_source` 绑定鸟名，`birdid_rarity_missing` 标记缺失字段以阻止旧报告回填空值。低置信度只保留在完整响应中。

共享 [`bird_rarity.py`](../../app_common/bird_rarity.py) 定义档位（8/25/50/75）、字段读取优先级及配置校验。无 Qt 的 [`metadata_badges.py`](../../app_common/metadata_badges.py) 通过 `BadgeDefinition` 注册字段及兼容别名、等级规则、元数据读取器、配置前缀和默认名称/颜色；`metadata_badge_style()` 为 Qt 信息页、稀有度列表列与 BirdStamp Overlay 提供同一映射。原 `rarity_badge_*` 配置兼容，新增 `iucn_badge_*`（text/background/foreground）。IUCN 默认颜色取自 [Cornell Lab Lichen 的保护状态徽章样式](https://birdsoftheworld.org/static/themes/base/public/dist/lichen-d2bf811f236a56ef92f98fa42e8be82b.css)；LC/NT/VU/EN/NE 使用深色文字，CR/EW/EX/DD 使用白字，CR(PE)/CR(PEW) 沿用 CR 红色并可独立配置，缺失/无效数据单独显示未知，不等同于 LC 或 NE。

`MetadataLoader._parse_rec` 携带等级与来源，支持重新打开目录。照片信息的 [`MetadataBadge`、`RarityBadge`、`ConservationBadge`](../superviewer/rarity_badge.py) 只读缓存，稀有度和保护等级均显示紧凑彩色徽章；初始化及主题更新保留徽章样式，不启动元数据读取。

图片信息页用圆角徽章显示 Sony ARW 的压缩级别。“格式”下方的“机内外观”一行显示 ARW、HIF 拍摄时的创意外观（如 ST、FL、VV）。共享元数据工作池调用 [read_sony_capture_info](../superviewer/sony_capture_info.py) 一次读取当前原片，按路径、大小和修改时间复用结果。RAW 类型决定有损、无损或未压缩，Sony 双值 Quality 的 RAW 档位决定 L/M/S。外观取自 MakerNotes 的 `Sony:CreativeStyle`，缺少该字段时读取 `Sony:ColorMode`，与调色页的机内外观共用索尼缩写。关闭、缺失或无法识别的外观隐藏整行。切图后忽略旧结果。

[用户选项](../superviewer/super_viewer_user_options_dialog.py)与 BirdStamp 共用 [SettingsDialog / SettingsPage](../../app_common/settings_dialog.py)：公共对话框提供可拖动缩放的窗口、固定底部的确定/取消按钮，以及 `add_page(content, title, icon)` 页面注册接口；每页统一滚动、边距和左上对齐，表单按所需尺寸显示，放大不拉散控件，小窗口可滚动访问全部选项。底层 [SidebarTabWidget](../../app_common/sidebar_tabs.py) 负责顶部对齐的左侧 Tab、横排图标和文字，避免 macOS 原生竖向 Tab 的旋转错位（回归见 [test_settings_dialog.py](../../app_common/tests/test_settings_dialog.py)、[test_sidebar_tabs.py](../../app_common/tests/test_sidebar_tabs.py) 和[双应用布局测试](../../tests/test_shared_settings_dialog.py)）。浏览与性能、批量降噪、珍禽入册、两个徽章页和鸟清晰度统一通过公共页面接口接入；配置收集和保存仍由应用负责，无新增 CLI 参数。

`MetadataBadgesForm` 共享名称、背景/文字颜色、即时预览与恢复默认，提供“稀有度徽章”和“保护等级徽章”两页。每行“显示文本”支持直接输入，也提供明确的“编辑”按钮：`_edit_text()` 打开 Qt 输入对话框，支持最多 32 个字符（如“传奇”改为“SSR”），应用后更新表单与预览，留空恢复该等级默认文本；弹窗取消保留原草稿。设置页底部“确定”才通过共享 `superviewer_user_options` 保存到 `SuperViewerUser.cfg`，设置页取消不写入；保存后当前信息面板局部刷新并保留备注草稿。扩展映射只需向共享注册表添加定义；打包沿用现有 `collect_submodules("app_common")`。回归见 `app_common/tests/test_metadata_badges.py`、`test_rarity_badge.py`、`test_badge_text_editor.py` 和 BirdStamp `test_overlay_badge.py`。

列表模式在鸟名后显示“稀有度”列，由 [`RarityFileTableModel` / `RarityBadgeDelegate`](../superviewer/rarity_file_table.py) 扩展共享模型并绘制圆角徽章，复用信息页的名称、颜色和分数提示；缺失、无效或鸟名过期的数据留空，0 分仍显示普通。只读取已有元数据，沿用增量刷新，不创建逐行控件或触发缩略图/EXIF 工作。逻辑列追加以保留原列索引，表头调整视觉顺序，默认宽 88 px 且可拖动。排序使用原始数值，列表和缩略图共用模型的 `sort_key_for_path()`；配置更新仅通知此列刷新。共享默认模型及 BirdStamp 不增加此列。

无额外资源或网络请求，现有 CLI 同步保存上述字段。测试覆盖 `test_bird_rarity.py`、`test_rarity_badge.py`、`test_thumbnail_sort_controls.py`、识鸟核心中文 XMP 回读与真实列表/缩略图窗口。字段表和文本配置示例见 [识鸟说明](../../docs/bird_identification.md)。

手动修改由 [`RarityController`](../superviewer/rarity_controller.py) 接入列表/缩略图右键“修改稀有度”及信息页按钮；支持单张和多选，快捷档位写入 0/8/25/50/75 分，也可输入 0–100 两位小数。菜单名称跟随用户徽章配置。无 Qt 核心 [`save_rarity()`](../superviewer/rarity_edit.py) 校验数值、保护已有损坏侧车与并发修改，在同一次 XMP 提交中写入 GBIF 原始/兼容字段，更新当前鸟名绑定及缺失标记，保留当前有效 IUCN。原图和 report.db 保持只读。

批量保存去重 RAW/JPEG 共用侧车，后台线程使用有界结果队列，GUI 定时分批通过 `MetadataResultSync` 同步缓存，保留预览及备注草稿；单张失败继续后续照片，取消保留已保存结果，关窗等待真实线程完成。CLI 复用核心：`python -m SuperViewer.superviewer.rarity_edit <照片...> --score 75`（使用根 `.venv`）。验证见 `test_rarity_edit.py`、`test_rarity_controller.py` 和 `test_bird_identification_controller.py` 的列表/缩略图实窗回归。

## 鸟名拼音

复制和粘贴通过共享 [`_metadata_actions.py`](../../app_common/file_browser/_metadata_actions.py) 的
`SpeciesCopyAction` / `MetadataWriteAction` 执行。`MetadataBatchWorker` 只协调有界 Future 窗口，
完成一个 action 就补充一个；复用 `BrowserWorkPool` 的元数据额度和每线程 ExifTool 会话，
显式编辑优先于目录元数据读取。未启用统一池的共享浏览器按需创建四线程编辑池，不改变
普通缩略图/方向键策略。复制只在 GUI 线程取得内存快照和提交剪贴板，侧车/EXIF 读取在池中进行；
请求代次和系统剪贴板版本拒绝旧结果，紧接复制的粘贴等待新快照。

[`MetadataBatchController`](../../app_common/file_browser/_metadata_tasks.py) 按实际侧车去重、持有选择快照，
以有界队列和定时器分批同步成功结果；写入前检查源文件，侧车锁保护并发合并。
失败保留原文件并显示路径，取消保留已提交写入，退出等待真实线程结束。
同侧车照片同步、侧车指纹及 Viewer 本地字段覆盖保护迟到结果；刷新不重新选择照片或加载预览。
进度窗口和验证清单见[设计记录](../../docs/ui-design/metadata-worker-actions.md)。共享
`test_metadata_worker_actions.py` 验证并发、剪贴板代次、取消与退出；实际字段仍由无 Qt 的
`bird_species_copy` 提供，现有脚本 API 不变，无新增 CLI 交互。

共享文件列表的“复制鸟名 / 粘贴鸟名”通过 [`bird_species_copy.py`](../../app_common/bird_species_copy.py) 保存中英文鸟名、拼音、稀有度、IUCN 保护等级和拍摄地点的复制时快照；点击复制时读取实际源图的 XMP，优先于列表缓存和只读报告，同一鸟名才沿用低优先级来源的鸟种字段。系统剪贴板仍提供纯文本鸟名。粘贴单张或多张时，将这些字段、标准兼容字段与来源/缺失标记一次写入各照片的 XMP；优先保留源照片已保存拼音，缺失时查带声调词表，未知名称清除旧拼音及别名。源照片没有的关联信息清空目标旧值，0 分稀有度保留；不复制相机参数、照片评分、备注或识别候选/置信度。成功后通过 `sync_metadata_edits_for_paths()` 更新列表缓存并保护本地修改，避免晚到批次恢复旧值。核心不依赖 Qt；复制快照属于列表交互，不新增 CLI。模块由现有 `collect_submodules("app_common")` 收集。回归见共享 `test_file_browser_species_pinyin.py` 和 Viewer `test_main_window_metadata_sync.py`。

照片信息的“拼音”行只显示已保存的拼音；已有鸟名但没有可用拼音时显示“更新拼音”按钮。照片右键支持单张/多选，目录右键支持当前目录及递归目录。[`PinyinController`](../superviewer/bird_pinyin_controller.py) 使用独立线程、本批有界结果队列与定时分批刷新；取消后保留已写结果，关闭时等待线程真正结束。

无 Qt 核心 [`PinyinUpdater`](../superviewer/bird_pinyin_update.py) 从 XMP、只读 report.db、原图元数据依次取得鸟名，查询共享 [`bird_pinyin`](../../app_common/bird_pinyin.py) 的 SuperPicky 带声调词表；未知名称跳过，已有拼音不覆盖。不需要识鸟服务或联网。写入 `XMP-superpicky:pinyin_name` 与 `pinyin_name_source`（对应鸟名，用于识别鸟名修改后的过期拼音），兼容旧别名。鸟种服务将来返回可选 `pinyin_name` 时，已确认结果也保存到同一字段。

[`MetadataResultSync`](../superviewer/metadata_result_sync.py) 共用于识鸟和拼音，验证保存后的侧车指纹再同步当前目录及同侧车行，不重新选图，不丢失备注草稿。CLI 为 `python -m SuperViewer.superviewer.bird_pinyin_cli <照片或目录> [--recursive]`。测试见 `test_bird_pinyin_update.py`、`test_bird_pinyin_controller.py` 和 `test_bird_identification_controller.py` 的列表/缩略图实窗验证。

### 通用参数分组

[SuperViewerUserOptionsDialog](../superviewer/super_viewer_user_options_dialog.py) 使用共享 [CollapsibleSection](../../app_common/collapsible_section.py)：浏览与性能拆成加载与缓存/浏览行为/诊断，降噪拆成输出文件/降噪处理，归档与两类徽章复用原表单；鸟清晰度分为并行处理、清晰度参数和可收起说明。并行处理的原生 `QSpinBox` 提供「同时检测照片数」，范围 0–64，0 显示当前自动值；旁注说明内存影响、下次新检测生效，有有效环境变量时显示覆盖提示。`option_groups` 保存视图容器，`selected_options()` 在确认时统一保存控件草稿，包括独立的 `bird_sharpness_workers` 执行设置；取消不写配置。共享外部应用设置也采用同一分组。主浏览器、导航与视口保持原有职责。组件可独立使用，Qt5/Qt6 导入与枚举回退保留；样式由组件负责，设计先查根 [UI 规范](../../docs/ui-style.md) 与 [skill](../../.agents/skills/superbird-ui-design/SKILL.md)。


## 索尼 RAW 创意外观

[SonyLookSection](../superviewer/sony_look_section.py) 用三个同级的 `CollapsibleSection` 组织「底图与降噪」「Sony PP 模拟」「风格与 LUT」。机内外观参与底图显影。基础校色位于 PP 前，主风格位于 PP 后。折叠保留选择和任务，收起风格列表时撤下悬停对照。

[固定反馈区](../superviewer/sony_look_feedback.py) 在滚动区上方放置预览、对比、四图对照和取消。显影子进程通过[工作目录快照](../superviewer/sony_look_progress.py)报告当前阶段，内置降噪按已处理块数计算百分比。无计数的阶段只显示忙碌状态。切图、取消和关闭时停止读取旧任务。

[预览桥接](../superviewer/photo_edit_preview.py) 在显影启动时切入当前视口的编辑效果，保留上一帧与视图。菜单单列磁盘降噪成片，手动选源优先于后台结果。切换主风格或强度时，[局部试算](../superviewer/sony_look_live.py)核对已缓存的 RGB16 底图、PP、蒙版和视口。后续调色无法复用时等待全图。临时覆盖层不参与导出或写回配方。

选择外观、像素来源或内置降噪强度后自动更新活动主图。预览复选框与工具栏的“调整前”共用原图。内置降噪的两项百分比初值来自批量降噪设置，随后随各视口的当前照片保留。「无机内外观」使用与批量入口一致的 sRGB 显影。选用机内外观时在现有 Sony 线性阶段的编码域内混合。两者共用[亮度和色差混合](../../image_denoise/blend.py)，独立的中间缓存保留全强度模型输出。

显影的「风格」选择器汇总品牌、富士实测、[内置滤镜](../superviewer/sony_style_catalog.py)和个人 LUT。支持显影的照片默认隐藏空的「颜色查找 LUT」步骤，已有步骤仍独立保留原 ID 和顺序。「混合与校色」可手动附加一步。拍鸟与风景沿用 A1 Looks 的六套尼康、佳能、富士模拟配方。[色表与许可](../../app_common/photo_edit/a1_looks) · [原始工具包会话](https://chatgpt.com/share/6b1bf427-f2cc-83ea-9291-d38054441db0)

人像收录 LUT Archive 作者 shisongsong 独立设计的富士 Pro 400H、Astia 100F 胶片风格，两份原始文件与 MIT 许可随包提供。[文件来源与校验值](../../app_common/photo_edit/lut_archive/SOURCES.md)

[X-T5 DR200 实拍拟合](../../app_common/photo_edit/fuji_xt5_dr200/SOURCES.md) 的 20 份 33³ 色表由 [离线工具](../../build_tools/generate_fuji_xt5.py) 采样，原始数据为 voronkovsa 的日光机身 JPEG 拟合模型。工具核对固定权重并使用随包 PX6124 的线性标定。[风格索引](../../fuji_lut/catalog.py) 为 X100VI 与 X-T5 建立两个内置组。主风格每款胶片只占一行，两个内置组和个人采集批次分别使用自己的 ID。两平台通过 [collect_photo_edit](../../build_tools/photo_edit_native.py) 一起打包色表、许可和来源，运行时无需权重。

「富士 X100VI 胶片模拟」收录 20 张从 RAWmakase 的 X100VI DR100 测量数据转换的 33³ SDR sRGB 色表。[来源和转换说明](../../app_common/photo_edit/fuji_x100vi/SOURCES.md) · [MIT 许可](../../app_common/photo_edit/fuji_x100vi/LICENSE-RAWmakase.txt)。[下拉分组](../superviewer/photo_edit_forms.py)和[浏览风格](../superviewer/sony_look_gallery.py)共用 `X100VI_LUTS` 中的稳定 ID。试用时可从「无机内外观」开始，关闭 PP 和额外校色，选择 `x100vi-reala-ace`。采集工具与个人库均无需初始化。缩略图由后台逐项生成，主线程按请求身份、照片版本和当前配方过滤迟到结果。[品牌 LUT 模块](../../app_common/photo_edit/brand_luts.py)按内置 ID 缓存渲染参数，个人库和动态色表不使用该缓存。仅用品牌 LUT 的 RAW 导出也通过 [output_sidecar](../superviewer/sony_look_worker.py) 保存可恢复的显影快照，以最终强度和输出格式为准，成片重新打开时不重复套用。

[内置预设](../../app_common/photo_edit/brand_luts.py)使用文件名作为配方 ID。显影阶段还支持导入适用于 SDR sRGB 的本地 `.cube`。[个人 LUT 库](../../app_common/photo_edit/local_luts.py)在用户状态目录的 `LUTs/library.sqlite3` 中保存原始字节和名称，以原文件 SHA-256 生成稳定 ID。在显影子进程中解析并验证成功后写入，重复导入时复用同一项，读取时校验内容。源文件移动、改名以及应用升级后均可复用。

显影分组和调色步骤导入 `.cube` 共用 `checked_cube_data()`，检查尺寸声明、输入范围和 RGB 列数，再由原生解析器核对数据。支持独立的 1D 或 3D 表，组合表会明确提示。调色页在已启用的颜色查找步骤位置执行色表，可直接处理独立 PNG、TIFF 等输入。

显影阶段的品牌风格默认选「无」，在机内外观、降噪及细节、基础校色和可选 PP 完成后的 SDR sRGB 上执行三线性插值。[显影进程](../superviewer/sony_look_worker.py)切换品牌时用 `_reuse_look_base()` 核对输入文件版本、来源和显影参数，只复用 LUT 处理前的 RGB16 底图。首次以 0% 预览时只生成底图，调高后再计算完整 LUT。大图由最多四个线程按行分块处理，每个线程独立写入结果。强度滑块与导出共用[按百分比混合的 RGB16 像素](../superviewer/sony_look_strength.py)，0% 取底图，默认 100% 取完整 LUT。后台合并连续拖动请求，主图保持全分辨率。

导出的 XMP 记录品牌预设 ID 和百分比，本地色表另存显示名，内置降噪另存亮度和彩噪强度。命令行 `--sony-look import-lut --cube <文件> --folder <工作目录>` 将个人预设 ID 写入工作目录的 `lut-id.txt`。`SUPERVIEWER_LUT_LIBRARY_DIR` 可指定独立的个人库目录。命令行 `--sony-look render --brand-lut <ID> --brand-strength <0..100>` 走同一条路径。

「自适应 · 60 / 98 / 40」选择无机内外观的 60% 亮度、98% 彩噪降噪。手调任一强度或锐化后转为自定义，保留自适应增强。[自适应](../../image_denoise/adaptive_detail.py) 复用 NAFNet 预测判断结构，在带重叠边界的条带上抑制平坦暗部噪声并锐化亮度，默认锐化 40，设为 0 时仍保留暗部处理。[经典](../../image_denoise/detail_preset.py) 沿用旧版的明暗、色彩管理与全幅照片编辑渲染。取消勾选回到相同强度的纯降噪。三者共用原片与预测，母片缓存区分预设和锐化量。成片的同名 XMP 记录实际强度及已烘焙的配方，移除继承的原片调整指令，原始文件和侧车保持不动。

自适应预设 v2 在模型确认平坦且无明显色边的暗部扩大色差采样范围。[暗部色差处理](../../image_denoise/shadow_chroma.py) 的 `suppress_lut_chroma()` 只处理各层 LUT 新增的暗部色斑，生成完整强度端点时计算一次。滑块继续在两份 RGB16 端点间混合，每层的零强度直接使用该层之前的底图。`adaptive_rgb8_rows()` 在混合后按带联合舍入，保护颜色均值、均匀色块和细边。主图及 PNG 8 位导出复用 `result_rows(display=True)`。PNG 默认 16 位，和 TIFF 一样保留母片精度。旧版预设的已有结果保留原来的量化和 XMP 版本号。

### 富士 3D LUT 采集

三份 Viewer 打包配置统一调用 [collect_fuji_charts](../../fuji_lut/bundled.py)，收集[色卡清单与来源](../../fuji_lut/charts)。对应的 `SBT00001.RAF` 仅在本机保存，按机型可选打包。缺少 RAF 时仍可构建并使用个人色卡或在向导中制卡。对已提供的色卡，除校验摘要和 RAF 布局，还核对内嵌 JPEG 的机型、MakerNote 中的手动 DR100 记录，并比对 JPEG 和 EXIF 缩略图与本批色块的排列。[default_chart](../../fuji_lut/workflow.py) 优先使用配套齐全的个人色卡，缺省读取模块旁的只读资源。手动显影时在任务目录生成可写副本。构建产物的 `--check-fuji-charts` 独立检查内置色卡与 libusb，无需连接设备。

「工具」菜单通过 [MainWindow._open_fuji_lut](../main.py) 打开[独立面板](../../fuji_lut/window.py)。[Guide](../../fuji_lut/guide.py) 在 GUI 线程控制步骤、只读检测计时、用户启动与断线恢复。单个 Worker 直接调用与 `python -m fuji_lut` 相同的 [workflow.run](../../fuji_lut/workflow.py)，无需外部启动器。停止或关闭先取消后续动作，再等待后台任务释放设备。向导不访问当前照片、调色控件或编辑配方。

[批次与来源](../../fuji_lut/tags.py) 分开记录色卡的 `chart_tag`、`chart_source` 及显影的 `batch_tag`。[批次表单](../../fuji_lut/tag_form.py) 在采集前展示入库名称，历史按保存位置和机型读取。任务按色卡完整摘要及标签校验续采，配置只在本地保存位置记录原卡路径。CUBE 文件名与 UTF-8 标题共用机型、批次、色卡来源和胶片名，借助既有内容摘要 ID 区分数值相同的不同组。个人库、风格选择器和 XMP 的 ID 规则不变。

[FilmCatalog](../../fuji_lut/catalog.py) 统一内置 X100VI 和已采集色表的胶片名称。[后台目录](../superviewer/sony_look_task.py) 通过 [local_lut_titles](../../app_common/photo_edit/local_luts.py) 读取并缓存原始 CUBE 标题，兼容旧文件名和未标记批次。采集窗口结束入库任务时发送 `library_changed`，由 [SonyLookSection](../superviewer/sony_look_section.py) 刷新目录，忽略过期的照片或库快照。[FujiStylePicker](../superviewer/fuji_style_picker.py) 让每种胶片在风格列表只占一行，按机型与批次映射到真实 ID。配方恢复、缩略图点击和前后切换共用选择入口。[风格网格](../superviewer/sony_look_gallery.py) 依照调色页滚动视口和实际栏宽排布，尺寸变化只更新显示。滑块的自动或手动宽度随[本机风格库](../superviewer/sony_look_library.py)保存，独立于照片和配方。手动超过 192 像素时，松手后用原取样区域在后台补充长边 384 像素的缩略图。「同胶片对比」和「本批胶片」按当前视口在同一份 LUT 前底图上取样，悬停不改变选择。[网格布局回归](../tests/test_sony_look_workflow.py) 验证展开定位、换列、字体和选项保留。[分组与显影回归](../tests/test_fuji_lut_groups.py) 覆盖同名、缺项、改名、异步刷新、缩放及 XMP 与 TIFF 往返。

[生成器](../../fuji_lut/raf.py) 按[机型参数](../../fuji_lut/models.py)在模板副本上建立 X-T5、X-M5、X-T50（X-Trans、3:2）或 GFX100 II、GFX100S II（Bayer、4:3）色卡。[预览生成器](../../fuji_lut/preview.py) 使用同一批色块重建内嵌 JPEG 和 EXIF 缩略图，随后重新定位感光数据并回读。窗口、命令行与[打包清单](../../fuji_lut/bundled.py)共用机型表。同尺寸机身按完整型号分开，只有 X-T5 根据固件版本跳过 REALA ACE。[批量任务](../../fuji_lut/batch.py) 在一次 [USB 会话](../../fuji_lut/camera.py) 中上传一次、逐项显影 20 种胶片。USB 回传动态范围不符时停止本批并提示换卡。手动路径支持一次性目录匹配和边显影边监看。两条路径都通过 `Step` 反馈状态，共用[回读与 RGB16 质检](../../fuji_lut/chart.py)，逐项调用 `import_local_lut` 入库，按色卡和结果摘要续采。详见[操作与验证](../../docs/fuji-lut.md)和[窗口布局](../../docs/ui-design/fuji-lut.md)。

### Sony PP 模拟 · 实验性

- 直接选中 HIF / HEIF / HEIC 时，[面板](../superviewer/sony_look_section.py)以 `heif` 和 `as-shot` 表示当前成片，在调色步骤之前显示「Sony PP 模拟」和「风格与 LUT」。[读取选项](../superviewer/sony_look_task.py)只查本地色表，不查找同名 ARW。请求预览后才在子进程用 [selected_heif_pixels](../superviewer/sony_look_as_shot.py) 按原始位深、容器方向和 SDR 色彩标记生成 RGB16。另从 ARW 选择「按拍摄时」仍需独立检查配对、色彩和画幅。
- [PPControls](../superviewer/sony_pp_controls.py) 放在基础色彩与品牌风格之间，独立选择预设、强度、白平衡并编辑菜单参数。[使用与模型说明](../../docs/sony_pp.md)列出测试命令、系数和限制。[参数快照与参考模型](../superviewer/sony_pp.py)生成 33³ 色表，白平衡由[标准 RAW 白点换算](../superviewer/sony_pp_balance.py)单独处理。细节组只存档。
- [显影进程](../superviewer/sony_look_worker.py)在 `before_pp()` 和 `before_brand()` 两处复用底图。PP 强度变化只重混原照与 PP 端点，再应用品牌风格。白平衡可选独立解码与预测。旧配方缺省和零强度保持原处理路径。[拖动预览](../superviewer/sony_pp_live.py)仅在可见范围临时绘制，[同步四图](../superviewer/sony_pp_compare.py)只读取完整结果，按相同基础校色单独计算仅品牌分支。
- [手动保存与恢复](../superviewer/sony_look_xmp.py)通过配对 ARW 的 XMP 写入可编辑显影配方。成片使用已烘焙标记保留快照。[调色底图](../superviewer/photo_edit_sources.py)把同一显影配方和实际强度交给后续导出。切图、四图对照和风格悬停不会写入这份配方。

### 调色页成片导出

- [调色页](../superviewer/image_info_tab_color_adjust.py)底部共用格式、目录和「单张导出」「批量导出」。[PhotoExport](../superviewer/photo_edit_export.py) 固定当前编辑会话快照及已选择的显影设置。单张等待或复用当前视口相同参数的 RGB16 结果，原片对照不改变导出选择。未启动显影时沿用编辑底图。
- [逐张处理](../superviewer/sony_look_batch.py) 固定列表选片，单独查找每张照片的输入、配对文件与降噪版本。通过相同的 `PhotoExport.publish` 发布。调色启用时由 [CameraRawInput](../superviewer/photo_edit_sources.py) 以实际强度读取显影结果，再通过 [export_recipe](../../app_common/photo_edit/export.py) 执行已有 Camera RAW 调整与有序调色。导入的 LUT 相对于配方来源照片读取，只复制到输出目录。调色为空时可直接发布已完成的显影，保留暗部量化和纯降噪标记。
- [单张与批量联动验证](../tests/test_photo_edit_live.py) 覆盖原片对照、任务快照、当前强度、成片像素、同名 XMP 和部分失败。「应用调色到全部图片」仍是独立的 XMP 参数操作。

### 拍鸟、校色与批量导出

- [LookControls](../superviewer/sony_look_controls.py) 让三组控件共用 [LookRecipe 和 LookLayers](../superviewer/sony_look_recipe.py)。[个人配方库](../superviewer/sony_look_library.py)将配方、收藏、缓存容量保存在本机 `LUTs/looks.sqlite3`，配方不携带路径或蒙版。[批量任务](../superviewer/sony_look_batch.py)复用降噪进度窗和后台线程，接收调色页的完整参数或右键菜单选择的显影配方。每张重新解析外部输入和配置，按当前照片的 XMP 发布。取消保留已完成的图像与 XMP。带风格的成片不登记为普通降噪预览。
- [推荐](../../image_denoise/recommendation.py)读取 ISO 和原分辨率局部统计。仅在用户点击时应用。[鸟体分割](../../image_denoise/subject.py)读取已安装的 YOLO 分割模型，可用 SAM 精修。检测到可靠眼喙时追加局部亮度细节保护。无模型或未检出时使用原全局配方。这里复用检测和关键点函数，不执行清晰度评分或写回。
- [基础色彩与品牌风格](../superviewer/sony_look_layers.py)按顺序在 RGB16 处理。基础可选本地 sRGB 色表或 [A1M2 本机 Adobe Color 近似](../superviewer/sony_look_profile.py)。后者仅用于标准显影或仅降噪，校验本机 DCP 及 XMP 大表后，根据原照增益估计双光源权重，在内存中生成 33³ 色表。影调来自中性灰测量，无法恢复 sRGB 已截断的颜色。应用包不包含 Adobe 配置。[风格浏览器](../superviewer/sony_look_gallery.py)从品牌前的底图生成缩略图，悬停预览不提交选择。
- [局部预览](../superviewer/sony_look_region.py)按原片可见范围、鸟或对焦点生成 [优先区域](../../image_denoise/priority.py)，按原网格处理重叠及滤波边界。仅对大图标准 RAW 内置降噪的纯降噪和自适应分支开放。[临时叠层](../superviewer/sony_look_overlay.py)每次重绘时检查降噪裁片，只有覆盖当前全部可见图像时才提前显示，否则保留上一帧等待全图。对焦框与构图线仍画在上层。蒙版、悬停及[对比基准](../superviewer/sony_look_compare.py)也只在画布上绘制。按住反斜杠查看对比，失焦撤销。比较不修改源像素、缩放或导出。
- 每张照片的临时目录独立缓存原片、预测、蒙版及色表端点，最后一位后台读取者退出后释放。可选的[跨图缓存](../../image_denoise/stage_cache.py)只保存模型全强度预测，按文件版本、模型和运行环境匹配并校验像素摘要。Apple Silicon 支持 [Metal 混合与暗部联合量化](../../image_denoise/metal_mix.py)，缺少桥接库或校验失败时走 CPU 路径。
- 参数和限制见[使用说明](../../docs/image_denoise.md)及[界面设计](../../docs/ui-design/viewer-bird-raw.md)。`--sony-look render` 接受 `--layers` JSON、`--cache-gb` 以及 `--viewport` 的归一化四边界。基础表、混合参数和主体结果写入导出 XMP。

### 底图与原片校验

[后台任务](../superviewer/sony_look_task.py) 在独立显影进程读取 ARW 的可用外观，在后台线程把同一份全分辨率结果交给主画布。
外观目录按原片携带的表构建，拍摄标记单独匹配。启用 Picture Profile 时可能记录为 Off，此时默认选择第一份可用表（优先 ST），并提示拍摄状态。缺少全部可用表时，RAW 来源使用 LibRaw 的标准 sRGB 显影承载品牌 LUT；外部成片沿用配对校验和颜色映射。命令行可通过 `--look none --mode raw` 使用同一底图。
RAW 来源另提供[按拍摄时](../superviewer/sony_look_as_shot.py)（命令行 `--look as-shot --mode raw`）。优先读取同目录同名的 10 位机内 HIF，核对显示画幅、可用的机身／拍摄时间和色彩标记。已核实同一曝光时保留 HIF 自身的尺寸，包括机内 M/S 尺寸。HIF 已按容器方向解码，sRGB 的 0–1023 码值按满量程精确展开至 0–65535；其他支持的 SDR 色域按 ICC 或 NCLX 转入 sRGB。没有同名 HIF 时，核对并使用 ARW 内嵌的全尺寸 8 位机内 JPEG。两种底图独立于创意外观表，均在基础校色、PP 和品牌风格之前生成。三层均关闭或强度为 0% 时保留这份 16 位底图。复用预览和发布导出时都会核对 HIF 的出现、更换或移除。有同名 HIF 但画幅、拍摄信息或格式不兼容时报告原因。XMP 以 `sony_look_base=as-shot-hif` 和 `sony_look_base_file` 记录 HIF，JPEG 沿用 `as-shot-embedded-jpeg`。
当前输入最近两份全分辨率成片可立即复用（显示缓冲区合计超过 480 MiB 时保留一份）。缓存按 RAW、外观、来源、内置降噪双强度和配对路径区分，复用前核对输入文件版本。长时间降噪时继续选择外观或调整强度只显示最终选择。
PNG、TIFF、DNG 入口自动配对同名 ARW，可在「底图与降噪」中编辑输入路径，在调色页底部指定输出目录。
支持 16 位 PNG/TIFF、8 位 PNG/JPEG 和图像/XMP 成对发布。默认使用照片编辑的目录规则，重复导出自动编号。
[PhotoEditPreviewBridge](../superviewer/photo_edit_preview.py) 让 A/B 两侧独立保留所应用的外观和调整前对照。
切图和长按导航丢弃过期响应。折叠保留任务，关闭窗口时协作取消正在发布的导出。
单张导出仅包含降噪时由后台调用
`DenoiseController.record_denoised_output` 登记，后续与普通降噪成片共同参与来源校验。

- [RAW 直接显影](../superviewer/sony_look_worker.py)使用原片的索尼外观表、光源混合权重与拍摄参数，关闭解码器自带的 RawNR 和 Marble 色噪处理，保留清晰度。切换外观时采用目标外观的默认褪色和清晰度。内置降噪在外观之前对线性 RGB
  使用项目的 NAFNet，再把局部噪声修正传回线性像素。同张照片的 NAFNet 线性 RGB 和 Adobe 重建 CFA 可跨外观复用，分别校验模型／原片或 ACR／XMP／原片的版本。Apple Silicon 优先使用 Metal，Metal 不可用时沿用原生 CPU 分带实现。使用参考实现规定的纯黑 gamma 编解码零值，避免原生查表数据随内存状态变化。以同一外观表独立核对深阴影；局部异常先用 NumPy 颜色路径重算，复核通过才发布。
- [外部成片](../superviewer/sony_look_transfer.py)在原始画幅上与同一曝光配对，从配对图像估计
  三维颜色映射，多线程按不重叠的行逐像素应用到外部图像，再对整幅成片验收。仅接受画面对齐，且全图和独立留出区域相对同张 RAW
  目标显影的 32×32 块平均 RGB 误差均不超过满量程 5% 的结果。
- [Adobe AI 降噪](../superviewer/sony_look_adobe.py)直接读取已验证的 ACR v1 单幅 Enhance/Denoise
  RGB16 缓存（分块 JPEG XL TIFF）及同名 XMP。核对 Adobe 缓存标识、原片拍摄时间、机身与画幅，
  使用三条线性化曲线、参考裁切和混合参数将降噪数据还原到 RAW 的 Bayer 阵列，再进入索尼显影链。
  如果仅同名 XMP 因调色保存而变化，后台通过 `Cache.signature()` 复核实例、拍摄配对、尺寸、
  裁切、线性化曲线和混合参数。原片、ACR 或实际降噪设置改变后拒绝复用。
  校验缓存与真实感光像素的大尺度差异和最终 5% 外观阈值。其他 ACR 结构可使用外部成片入口。
  运行时无需 Adobe 软件。

## Camera RAW 与调色

[主窗口](../main.py)保留 Camera RAW 页，使用 `setTabVisible` 隐藏其页签。[调色页](../superviewer/image_info_tab_color_adjust.py)在单一滚动区依次排列导航、配方、底图与降噪、Sony PP 模拟、风格与 LUT、直方图和有序调色步骤。顶部导航覆盖同级折叠组。定位曲线和新增组使用完整滚动页坐标。

调色页持有唯一的 `SonyLookSection`，管理显影的照片目标、批量入口、纯降噪成片登记、任务锁和关闭等待。[预览桥接](../superviewer/photo_edit_preview.py)把已选外观与调色串联。显影在途时的调色手势保留上游请求，底图在松手时核对视口、照片与工作目录后更新，自动分析和最终导出等显影结果就绪后可用。覆盖见[调色页布局](../tests/test_sony_look_workflow.py)与[显影、调色和导出](../tests/test_photo_edit_live.py)。

两个 `ImageInfoTabPanel` 子类位于 `image_info_tab_camera_raw.py`、`image_info_tab_color_adjust.py`，
共用 `image_info_tab_photo_edit.py` 和 `photo_edit_forms.py`。七组 Camera RAW 与十六类调色步骤的
模型、校验、XMP、LUT、缓存及导出位于 `app_common/photo_edit`；原生算法快照和 PyO3 适配位于
`app_common/native/photo_edit`。完整功能与 CLI 见 [照片编辑说明](../../docs/photo_edit.md)。

- `photo_edit_controller.PhotoEditController`：后台载入、有界会话、800 ms 自动保存、恢复草稿、
  外部冲突、每底图撤销历史、合并渲染请求、真实 QThread 结束及关闭等待。文件操作 guard
  先保存同 stem 的参数，后台移动／归档期间暂停编辑，完成后重新读取受影响路径。
- [photo_edit_sources](../superviewer/photo_edit_sources.py) 中的 `automatic_denoised_input` 在工作线程检查来源指纹和成片可读性。
  未固定底图时优先采用可验证的降噪成片，保留原图配方。新成片在拖动或播放期间到达会暂存通知。
  `CameraRawInputs` 按视口保留显影结果，`CameraRawInput` 复用 `result_rows` 的 RGB16 底图和已应用的品牌强度。
  降噪完成时即使正在对照原片也可使用底图。视口和在途任务分别用 `SonyLookSection.retain_resources`
  持有目录，最后一个读取者结束后才可清理。临时路径不写入配方。预览、自动分析和底栏导出
  依次使用同一底图、已启用的 Camera RAW 参数和有序调色步骤。
- [共享编辑管线](../../app_common/photo_edit/pipeline.py) 的 `_decode_file` 对 RAW 优先提取长边至少 1600 的内嵌 JPEG，
  不可用时回退完整显影，非 RAW 沿用共享解码器。解码像素和曲线前显示像素共用 `ImageCache` 字节上限，
  大图只在逐值可逆时打包为整数，完整底图和临时显影只存内存。磁盘缓存仍仅接收有界代理。
- `photo_edit_batch.PhotoEditBatch`：调色页底部“应用调色到全部图片”固定筛选后列表、实际源路径缓存与
  当前调色步骤，后台逐张载入、复制 LUT、替换当前底图的步骤并等待既有 XMP 保存完成；保留
  Camera RAW、底图选择和其他底图配方。控制器持有 QThread，计时器交接每张，保持会话上限；
  批次涉及照片暂禁编辑和同 stem 文件操作，导航暂停期间不派发新工作。过期 serial、冲突、
  失败草稿、停止及退出遵循既有保护。UI 复用 `BirdIDProgressDialog` 展示进度和逐张结果。
  列表变化不重定向批次，空筛选不回退全部文件；回归见 `test_photo_edit_batch.py`。
- `image_info_tab_color_adjust.AdjustmentGroup` 复用 `CollapsibleSection` 和 `AdjustmentForm`，
  将所有调色类型平铺，独立启用、默认展开。`adjustment_sections()` 在真实步骤间插入未使用类型，
  不改已有顺序或重复步骤；首次启用按可见位置插入。刷新按步骤身份复用表单，折叠仅为会话视图状态。
  标题“＋”菜单经 `add_step_after()` 添加独立步骤；未配置锚点以禁用步骤保留，一次事务可撤销。
  新组与“定位曲线”共用面板的单次计时器，等待布局完成后按照片、底图、分组与步骤身份拒绝失效定位。
  “定位曲线”只展开并滚动到首个曲线组，不启用或新增步骤。
- 调色页直方图下方的“一键自动调节”按钮调用 `PhotoEditController.auto_adjust()`，复用 `run_operation()` 的
  后台生命周期、源照片快照及 serial 校验。共享 `app_common.photo_edit.auto_adjust` 的
  `prepare_auto_adjustment(mode="all")` 按实际步骤顺序渲染前缀代理，调用 `auto_basic_parameters()`
  重算六类基础调节的首个组，原位保留身份，缺失组按面板次序插入；重复步骤和风格化效果保留。
  `_natural_levels()` 用合并 RGB 的 0.1%／99.9% 估计共用黑白点，最多两倍反差拉伸。
  对样本中仍有细节的通道额外保留端点余量。`_natural_curve()` 以亮度 P15／P50／P85 为初始位置，
  用最大通道 P98 判断高光余量。`_contrast_curve()` 对低反差照片加深 S 形，适度欠曝时优先提中灰，
  高反差时提暗部、收高光。P10～P90 很窄时，再比较两侧到 P0.5／P99.5 的距离（小图向内收）。
  若只有一侧延伸明显，按延伸程度调整测光重心及该侧控制点，使小主体获得更多反差，
  避免把天空噪声一起放大。亮度／对比度、曝光、自然饱和度组保持中性。
  `_protect_hues()` 用同一条样条试算普通场景的 RGB 总曲线。单调曲线保留通道次序，
  可通过中间通道在最小和最大通道之间的相对位置测量色相变化。排除近灰及零星彩点后，
  若色相偏移的 P90 超过 3°（明暗层次充分且曝光适中时为 1°），按比例减弱三点并复查。
  若减弱后最大偏移仅剩两档灰阶或更小，则保留恒等曲线。逆光分支、手动曲线和已有配方的
  渲染不变。像素回归见
  [test_photo_edit_auto_adjust.py](../../app_common/tests/test_photo_edit_auto_adjust.py)。
  `_is_backlit()` 从首个自动组的输入识别亮背景／暗主体分离，另查 P1 和中间亮度的断层，
  覆盖面积不到一成的小主体。整轮固定判断，逆光跳过色阶拉伸及校色，依据暗像素的中位数
  定位提亮点，固定中灰，按高光情况回收亮部。
  [`ToneCurve`](../../app_common/photo_edit/tone_curve.py) 用原生自然样条的分段导数极值计算
  各点的可调区间。自动估计超限时等比例收缩，手动只约束正在修改的点。
  [`ParameterForm.curve()`](../superviewer/photo_edit_forms.py) 为 Camera RAW 与调色绑定同一
  [`ToneCurveEditor`](../../app_common/photo_edit/qt_controls.py)，分别转换 0–255 点对与 0–1 输入输出字段。
  分区开关只影响编辑方式。不能无损表示的旧曲线和单色通道保留自由点编辑。
  `CurveEditor` 按 `ToneCurve.bounds()` 两端的控制点绘制范围色带，悬停选区，拖动锁定。
  实线和边界均按原生算法采样，Camera RAW 用单调三次插值，调色用自然样条。
  Camera RAW 的四段参数曲线在点曲线之前独立应用。回归见
  [图形与交互](../../app_common/tests/test_photo_edit_curve_editor.py)和
  [原生像素对照](../../app_common/tests/test_photo_edit_tone_curve.py)。
- [`ImageInfoTabPanel_PhotoEdit.bind_curve_histogram()`](../superviewer/image_info_tab_photo_edit.py)
  将本页顶部 `HistogramView` 的 RGB 路径同步到 Camera RAW 或调色页的每个 `CurveEditor`。
  同一份统计只生成一次归一化路径，曲线图按自身坐标绘制在网格下层。新建、复制的曲线组
  立即复用已有路径。照片、底图或显影版本改变时清空旧分布，按当前请求编号接收结果。
  完整预览交付直方图后，旧面板请求失效。交互与切图回归见
  [test_photo_edit_panels.py](../tests/test_photo_edit_panels.py)和
  [test_photo_edit_live.py](../tests/test_photo_edit_live.py)。
- [LiveCurvePreview](../superviewer/photo_edit_live.py) 为曲线图、滑块和数字框保留一个在途任务和最新参数。
  Camera RAW 点曲线以 `CAMERA_CURVE` 标记，直接从底图执行 Camera RAW 和全部后续调色步骤。
  含暗角、局部明暗等依赖画幅的设置时，交互帧对完整构图取样，保持画布的全分辨率源图。
  `render_for_viewer` 在首个启用的调色曲线前通过 `prepare_curve_cache` 留下屏幕像素。拖动中按底图指纹、
  显影版本和前序配方取用。刚启用曲线且没有前序处理时，可借用指纹匹配的完整默认预览或强度匹配的显影画面。
  通道独立时由原生渲染器计算 256 级映射，放大后只处理可见区域。
  后续步骤混合通道时提前准备适应窗口的样本，放大后按可见区域重新取样。内置色表保留最近两份编码，
  外部色表仅在单次交互内复用。两种路径均执行曲线之后的步骤。
  `ViewerPreviewCanvas._paint_source` 只在屏幕绘制交互帧，不改完整画布、几何或叠加层导出源。
  只有画布撤下的旧帧可归还计算线程复用，其他读取者由 Qt 写时分离保护。
  松手或键盘调值停止后用浮点输入完整渲染，按代次、视口、来源和参数版本拒收迟到帧。
  窗口级验证见 [test_photo_edit_live.py](../tests/test_photo_edit_live.py)。
  `_neutral_color_balance()` 要求 .15～.75 内近灰样本占比、三个亮度区间支持度及色偏一致性均达标，
  才等权拟合中间调通道 gamma、半量校正并整体限幅至 ±6；排除高光天空、零散色块与混合色偏。
  首组输入和当前校色组输入都需通过判断，防止明暗变换制造中性色依据；这不是语义白平衡识别。
  `AdjustmentForm.show_auto_values()` 只切换可见参数通道，各组绑定同一配方并在成功后展开。
  旧 `auto_levels()`／CLI 单模式保留兼容。结果单次撤销并走既有 XMP 保存、编辑预览与完整导出；
  `python -m app_common.photo_edit auto-adjust` 共用该 API，回归见共享 `test_photo_edit_auto_adjust.py`。
- `photo_edit_preview.PhotoEditPreviewBridge`：A/B 独立请求、直接后台渲染底图完整尺寸；显式编辑与自动调节成功（含重复参数不变）时，活动侧退出“调整前”并显示结果。
  “调整前”由 `PreviewPanel` 直接使用原图 `_FullPreviewLoader`，不读取编辑底图／配方／LUT，
  不随参数改变重新渲染；RAW 沿用默认原图预览规则。取消、令牌和线程结束保护仍有效。
  `PreviewPanel._original_preview` 每侧仅保留当前照片的一张完整默认原图及其实际裁切几何，
  按路径、大小和纳秒 mtime 校验后即时复用；加载前后指纹一致才缓存，不接收显式 RAW／降噪／编辑或缩略图。
  切照片、清空、退出释放；长按导航只比较路径，不查询指纹或复用完整帧。回归见 `test_photo_edit_original_cache.py`。
  进入编辑模式保留当前画面与视野。完整编辑请求优先，完成后直接替换，不向画布提交 900 px 代理。
  直方图从完整结果按步长取样，并取消对应的待处理面板请求。无完整结果时直方图与自动分析仍可使用有界代理。
  `PreviewPanel` 的编辑来源分支仍遵守原有快速导航／请求令牌／几何及首次适配合同。
  `ViewerABPreview` 添加第四个源模式“编辑效果”和每侧独立的前后按钮。
- `app_common.photo_edit.storage.RecipeStore` 经 `PhotoMetaDataXMP` 原子合并私有 XMP 字段；完整
  文件名区分同 stem RAW/JPEG，input key 区分原始／固定降噪版本，revision 检测外部配方变化。
- `app_common.image_pixels` 共用既有降噪的高位深解码；`image_output_paths` 统一五种目录策略；
  `image_export` 共用成片像素、元数据及成对发布。降噪公开模块保留兼容接口。
  降噪和照片编辑导出均只在配套 `.xmp` 保存 XMP，图片仅保留既有 EXIF/ICC；共享
  `exif_io.export_xmp.read_export_xmp` 合并原图内嵌字段与优先侧车，之后各流程校正几何、
  清理已烘焙配方并记录来源。图片容器不再重复内嵌侧车字段，超大 XMP 不受 JPEG 段容量限制。
- `app_common.photo_edit.file_assets` 在共享文件事务与系统原生拖放前携带 LUT。资源按内容寻址，
  源目录可能共享而不删除。降噪资产不自动搬移，来源不匹配报错。
- `build_tools.photo_edit_native.collect_photo_edit` 为全部应用 spec 校验／构建当前 ABI 的 Rust 组件，
  附带上游及依赖许可。`entry.py --check-photo-edit` 运行离线打包诊断，CI 两平台均执行。

回归入口：`tests/test_photo_edit_{controller,panels,preview}.py`、
`app_common/tests/test_photo_edit_*.py`、既有预览策略／快速导航／A-B／文件操作／降噪测试。
界面选型及验收记录见 [设计记录](../../docs/ui-design/viewer-photo-edit.md)。
