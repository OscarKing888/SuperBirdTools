# SuperBirdTools UI 组件与设计规范

本文件是 SuperViewer、SuperBirdStamp 与 `app_common` 的 Qt UI 组件选型表。
行为约束以根 [AGENTS.md](../AGENTS.md) 为准；做可见 UI 前先执行
[superbird-ui-design](../.agents/skills/superbird-ui-design/SKILL.md)。参考 AIWriter Studio 的
「先定级、再查组件、缺失先登记」方法，使用本项目的 Qt 组件，不照搬网页 CSS 或浏览器断点。

## 1. 先设计再实现

1. 确认目标应用、窗口/页签、用户任务及现有状态归属。先审查同类界面和共享组件。
2. 写出简短设计清单：层级、区域、组件、默认显隐、伸缩/滚动归属、主操作位置、状态与保存语义。
   简单变更在工作说明中列清单即可；跨窗口或共享组件迁移写到 `docs/ui-design/`，与代码同提交。
3. 用布局草图或线框说明新增/重排的层级。复用已有设计且只改样式时可用当前截图标注。
   设计不默认增加审批环节；已获授权的工作可以按规范自行完成。
4. 查下表选组件。已有组件缺能力时优先扩展；确需新组件时先登记用途、接口和样式来源，再实现。
5. 实现后验证真实布局和交互，不能只检查代码或把截图漂亮等同于行为正确。

## 2. 层级与组件选型

BirdStamp 连屏切图：`SeamlessSplitEditor` 使用 `CurrentPageTabWidget`、`CollapsibleSection`、`ImageOutputOptionsForm`、`ColorEditor` 和固定 `ExportActionBar`；`SplitPreviewCanvas` 派生现有 `EditorPreviewCanvas`，在视口绘制等距分割线/编号，复用比例裁剪。工具栏用 `ToggleToolButton`，参数由主滚动区容纳，切页保留逐图构图和工作区参数。固定操作区使用原生 QPushButton：「导出当前切片（编号/总数）」「导出整组」与「取消」位于整窗底栏，整体视图中单张动作禁用；「导出整组」处理照片列表全部照片，统一切分参数并保留逐图构图，每张切片同时生成同名 XMP；单张动作仅输出当前照片的当前切片。进度、取消和完成数量沿用固定区。默认输出为每次选择目录和 PNG。比例下拉提供“小红书全屏（校准）”，选中时显示原生 QLineEdit 显示区宽高表单及可换行的计算尺寸/校准参考说明；不完整或非法输入保留但禁用导出，切换比例/折叠保留输入。每张分辨率下拉增加手机短边像素预设，保留图片比例，紧随可换行说明同时列屏幕尺寸与实际导出尺寸；仅机型选择显示说明，选择随工作区保存，手改尺寸退出不匹配预设。下拉按内容计算宽度，表单允许换行，固定导出区不移动。普通 3:5 不再标为专用比例。沿用主滚动区，长下拉名称在大字体时允许整行换行。见[设计与覆盖](ui-design/birdstamp-seamless-split.md)。

```text
L0 应用外壳：主窗口、菜单、状态栏
└─ L1 页面：编辑器、设置页、模板管理、工具对话框
   └─ L2 工作区布局：分栏、导航与页面、滚动区、常驻操作区
      └─ L3 区域容器：折叠分组 / 无标题平铺容器 / 浮动窗口
         └─ L4 内容块：表单 / 列表表格 / 预览 / 说明
            └─ L5 元件：字段 / 复选开关 / 动作 / 状态反馈
```

| 层级 / 用途 | 组件与来源 | 规范 |
| --- | --- | --- |
| L1/L2 富士 LUT 采集 | [独立工具](../fuji_lut/window.py)、共享 CollapsibleSection、原生 QLabel、QFormLayout、QPlainTextEdit 和 QProgressBar | [向导布局与状态](ui-design/fuji-lut.md)。默认自动识别，步骤说明和备用动作随进度切换。按机型保留色卡，批量与单项共用滚动表单。执行和停止常驻，折叠不打断 USB 任务。 |
| L3/L5 Viewer PP 与 L1/L4 四图对照 | [PPControls](../SuperViewer/superviewer/sony_pp_controls.py) 复用 CollapsibleSection、ScalarEditor 和原生表单。[PPComparison](../SuperViewer/superviewer/sony_pp_compare.py) 用非模态 QDialog、QWidget 和 QPainter 共用视野 | [交互与布局](ui-design/viewer-sony-pp.md)。初始关闭，高级参数折叠。对照图只读，缩放、平移和关闭不编辑配方。 |
| L5 Viewer 文件夹重命名 | `DirectoryFileController`、`ViewerDirectoryBrowser`、原生 `QMenu` / `QInputDialog` | 目录右键“重命名文件夹…”预填原名；取消不修改，非法名称/重名/权限错误提示并允许重试。磁盘根、系统文件操作中或关闭时禁用；执行前保护目录内已知编辑输入。增量更新已加载子树路径，保留选择、展开与滚动，当前目录受影响时沿新路径刷新；照片/XMP 随目录整体移动，report.db 保持只读，无新增保存选项 |
| L0 外壳 | 现有 `QMainWindow`、应用菜单/状态栏 | 不因分组重排改启动、后台线程和关闭行为 |
| L0/L2 Viewer 布局切换 | 主工具栏右端两个原生 `QAction`、[`ViewerMainSplitter`](../SuperViewer/superviewer/view_layout.py) 继承 `TriangleToggleSplitter`、已有目录和文件视图 | 两个布局共用三列 128 px 档缩略图和最小宽度的详情栏。「默认布局」以最小宽度展开目录树；「选图模式」收起目录树，腾出的宽度全部给单图预览。窄窗口自动缩小卡片。两个按钮均可重复应用，分隔条仍可拖动，布局随原有配置保存。 |
| L1 用户选项 | [`SettingsDialog / SettingsPage`](../app_common/settings_dialog.py) | 用 `add_page` 注册页面；确认/取消固定在滚动区外 |
| L2 左侧页面导航 | [`SidebarTabWidget`](../app_common/sidebar_tabs.py) | 左侧图标和文字横排。高度不足时可用滚动箭头访问首尾页，上下键跳过隐藏或禁用的页面。换肤保留当前页和输入 |
| L0/L2 BirdStamp 工作区外观 | [工作区配色与样式](../SuperBirdStamp/birdstamp/gui/editor_workspace_style.py)、原生 `QTabBar`、`QPalette` | 顶部模式与去抖动视图使用蓝色底线页签。侧栏分组、列表和底栏沿用同一深浅配色，独立滚动与动作接线由各原控件管理。见[工作区设计](ui-design/birdstamp-workspace.md) |
| L2 可调分栏 | 需要收起整块侧栏时用 [`TriangleToggleSplitter`](../app_common/triangle_toggle_splitter.py)，其余使用 `QSplitter` | 画布、目录树等独立分栏与相邻可见栏交换空间，保留其他栏的折叠状态和手动调整。表单内部使用折叠分组 |
| L2 BirdStamp 模板管理布局 | [TemplateDockWorkspace](../SuperBirdStamp/birdstamp/gui/template_dock_workspace.py)，原生 `QSplitter`、`QMainWindow` 和 `QDockWidget` | 模板列表 │ 预览编辑 │ 当前模板。列表常驻。两个编辑面板可拖动分隔线、换位、叠放和浮动。「布局」菜单可找回面板并恢复默认排列。模板属性自行滚动，预览工具在窄栏换行，画布随空间伸缩。停靠状态和栏宽存为本机视图偏好。 |
| L2 滚动与操作区 | BirdStamp [EditorWorkspaceSplitter](../SuperBirdStamp/birdstamp/gui/editor_workspace_layout.py)、原生模式栏、[ExportActionBar](../SuperBirdStamp/birdstamp/gui/editor_compact_panels.py) | 左侧照片树，中央预览，右侧参数或图层。右栏滚动显示任务参数。底栏右端聚合输出类型、设置与执行；原生 QFrame 浮层承载当前模式的输出表单，共用 QScrollArea。范围、进度和取消常驻。照片列表使用可换行的原生图标工具栏，复用 QAction 与快捷键。本机记住手动栏宽及显隐。小窗口进入 A/B 时临时收起照片栏，展开参数栏。见[布局与交互](ui-design/birdstamp-workspace.md) |
| L3 有标题分组 | [`CollapsibleSection`](../app_common/collapsible_section.py) | 替代应用自建 `QGroupBox`；内容放 `body` 或 `set_content_widget`；默认展开 |
| L3 无标题布局容器 | `QWidget` + 布局 | 不为了边框再套一层折叠组，不给每个字段单独建组 |
| L3 浮窗 | `QDialog`；已有模板/叠加窗口 | 模态与非模态按用户任务决定，复用已有保存/关闭流程 |
| L4/L5 BirdStamp 画布停靠与对齐 | [OverlaySession](../SuperBirdStamp/birdstamp/gui/overlay_edit.py)、[画布手柄和参考线](../SuperBirdStamp/birdstamp/gui/overlay_drag_guides.py)，复用现有预览画布与 QPainter | 选中组合显示可拖动的「移动整排／整组」。拖近目标时在其四边显示方向手柄，命中后高亮插入边并预览。拖动元素或整组可沿左右、上下的边和中线吸附。粉色参考线连接双方，双轴标签互相避让。手柄使用视口逻辑像素并收在可见区域内。松手一次提交组合位置与固定边。 |
| L4 表单 | `QFormLayout` / `QGridLayout` | 同级字段共享标签/控件列。BirdStamp 的[选项表单](../SuperBirdStamp/birdstamp/gui/editor_workspace_style.py)将左侧字段标题右对齐并垂直居中。窄宽度换行或滚动，不裁掉编辑控件 |
| L5 BirdStamp 字体选择 | `FontPicker` 复用共享 `FilterableComboBox`，候选项由 BirdStamp 字样委托绘制 | 文字和徽章的“内容 → 字体”直接展开搜索。每行保留系统界面字体的名称，下方用候选字体显示字样。后台准备目录和可见行字样，列表负责滚动，名称与字样跟随 Qt 调色板。选择才写入图层，旧模板的字体可以原值恢复。见[布局与覆盖](ui-design/birdstamp-font-picker.md)。 |
| L1/L5 BirdStamp 导出进度 | [ExportActionBar](../SuperBirdStamp/birdstamp/gui/editor_compact_panels.py) 与 [VideoExportPanel](../SuperBirdStamp/birdstamp/gui/editor_video_panel.py) 复用原生 `QProgressBar`、`QLabel` 和按钮 | 底栏固定，状态区水平伸缩。导出时收起静态范围说明，视频、拼图和连屏切图用阶段计数和任务百分比替换状态文字，结束后恢复。切页保留运行中的进度与取消入口。设置浮层独立滚动，折叠或切页不重置进度。沿用 Qt 主题和键盘操作，进度只在本次任务中有效。见[布局与验证](../SuperBirdStamp/docs/ARCHITECTURE.md#进度与像素复用) |
| L4 导出选项行 | BirdStamp [`ExportChoiceRow`](../SuperBirdStamp/birdstamp/gui/editor_export_choices.py) 与 `QFormLayout` | GIF 缩放选项和视频的同组选项共用按内容换行的布局。浮层读取当前表单的首选宽度，长表单在底栏上方纵向滚动。 |
| L4 成片输出设置 | [`ImageOutputOptionsForm`](../app_common/image_output_form.py) | 共享五种目录规则、格式和目录验证。切换模式保留输入，仅子目录和平级目录模式要求有效的目录名称。其他模式下无效草稿不覆盖原有目录名。BirdStamp 连屏切图从底栏浮层打开此表单 |
| L5 Viewer 风格与 LUT 分类 | [不可选标题](../SuperViewer/superviewer/photo_edit_forms.py)、[机型和批次](../SuperViewer/superviewer/fuji_style_picker.py)用原生 QComboBox 与 QPushButton，[风格网格](../SuperViewer/superviewer/sony_look_gallery.py)复用分类框、QListWidget 和原生 QSlider、QPushButton 调整大小与恢复自动，按侧栏宽度换列和可见高度排布，超出时纵向滚动 | 富士每款胶片一行，先选胶片再切机型和批次。前后切换跳过缺项。「同胶片对比」按主图视口取样，分行标机型、批次、来源。选择和导出保留原 ID，分类和折叠仅影响视图。 |
| L3/L5 Viewer 降噪与外观 | [SonyLookSection](../SuperViewer/superviewer/sony_look_section.py) 使用同级 CollapsibleSection、原生表单、LocalPathEdit 和共享 ScalarEditor | 调色页单一滚动区容纳显影配方、底图与降噪、独立 Sony PP、风格与 LUT、常规调色。底色与缓存按需显示，原有配方的多层 LUT 保留顺序。[布局与状态](ui-design/viewer-photo-edit.md#显影与风格工作区) |
| L4/L5 Viewer 显影反馈 | [显影状态区](../SuperViewer/superviewer/sony_look_feedback.py) 使用 QLabel、QProgressBar、原生取消按钮。主图复用 PreviewSourceMenu 与视口状态标签 | 预览、对比、阶段进度固定在调色滚动区之上，按任务读取分块计数，未知工作量显示忙碌态。预览区分内置降噪、磁盘成片及当前显影请求。 |
| L5 照片编辑参数 | [`ScalarEditor / CurveEditor / ColorWheel / HistogramView`](../app_common/photo_edit/qt_controls.py) | 滑块与数字双向同步；曲线与色轮支持鼠标和键盘；一次拖动一条撤销；界面色来自 palette，曲线/直方图色表示图像通道 |
| L4/L5 Viewer 调色成片导出 | [调色页](../SuperViewer/superviewer/image_info_tab_color_adjust.py) 使用原生格式框、LocalPathEdit、目录选择按钮和 add_action_row | 底栏共用格式和可伸缩目录框，最下方固定单张与批量导出。复用照片编辑输出选项、显影配方格式及现有进度窗。见[导出设计及验证](ui-design/viewer-photo-edit.md#调色页统一导出) |
| L5 Viewer 调色操作和说明 | [add_action_row](../SuperViewer/superviewer/image_info_tab_photo_edit.py) 复用原生 QPushButton，[PP 说明](../SuperViewer/superviewer/sony_pp_controls.py) 复用自动换行的 QLabel | 导航和底栏按文字宽度分配空间。嵌套表单内根据实际宽度保留完整说明所需高度，沿用现有主题。 |
| L5 曲线图背景 | [`HistogramView` 与 `CurveEditor`](../app_common/photo_edit/qt_controls.py) 共用 RGB 通道路径，`set_histogram_paths()` 只刷新绘图 | Camera RAW 与调色的每组曲线默认在网格下显示当前照片的半透明 RGB 直方图。灰阶与横轴对齐，避免遮挡范围色带、实线和控制点。无数据时只画原有曲线图。见[两页绘制与状态](ui-design/viewer-photo-edit.md#调色页分区曲线) |
| L4/L5 Viewer Camera RAW 与调色曲线 | [`ToneCurveEditor`](../app_common/photo_edit/qt_controls.py) 组合原生复选框、`CurveEditor`、三行 `ScalarEditor` 和重置按钮。`set_points(points, master=…)` 静默恢复，`changed(points, commit)` 传递归一化点和提交状态 | RGB 默认按暗部、中灰、高光分区。图内用 Qt 调色板绘制当前分区可达的两条极限曲线和其间的色带，和滑块共用 [`ToneCurve.bounds`](../app_common/photo_edit/tone_curve.py)。左右键选区，上下键调值。自由点与单色通道保留。调色页的“定位曲线”只展开和滚动。见[两页布局和覆盖](ui-design/viewer-photo-edit.md#调色页分区曲线) |
| L5 Viewer 自动调节 | [`ImageInfoTabPanel_ColorAdjust`](../SuperViewer/superviewer/image_info_tab_color_adjust.py) + 原生 `QPushButton` | 分组上方单个满行“一键自动调节”，沿用统一滚动与 palette；后台综合重算首个亮度／对比度、色阶、曲线、曝光、自然饱和度、色彩平衡组，原位更新控件并展开。色阶／曲线显示 RGB、色彩平衡显示中间调；无照片、任务中或槽位不足禁用。单次撤销、既有 XMP 保存，重复计算不叠加步骤 |
| L5/L1 Viewer 调色全部应用 | `ImageInfoTabPanel_ColorAdjust` + 原生 `QPushButton`、既有 `BirdIDProgressDialog`；`PhotoEditBatch` 调度 | 调色页底部固定“应用调色到全部图片”，作用于点击时筛选后的完整图片列表，保留每张照片的 Camera RAW 与底图。任务中入口改为查看进度；进度窗统一滚动结果并固定停止/关闭，失败逐张显示。涉及照片暂禁参数编辑，浏览、分组折叠与滚动状态保留；无新增样式或持久化选项 |
| L3/L4 Viewer 调色分组 | [`AdjustmentGroup / ImageInfoTabPanel_ColorAdjust`](../SuperViewer/superviewer/image_info_tab_color_adjust.py) + `CollapsibleSection` / `AdjustmentForm` | 16 类全部平铺、默认展开，独立启用复选框；标题右侧原生“＋”菜单在折叠时仍可添加全部类型，可重复；步骤按可见顺序执行，操作菜单保留移动、复制、移除；现有顺序与重复步骤不变。单一外层滚动、底部动作固定；展开收起不保存或渲染，刷新复用表单、通道与焦点；见[照片编辑设计](ui-design/viewer-photo-edit.md) |
| L4 照片、元数据、标签列表 | 现有共享浏览器、模型与委托 | 分组调整不重建模型，不触发缩略图/EXIF 读取 |
| L1/L5 Viewer 标签多选 | [`ImageInfoTabPanel_Tags`](../SuperViewer/superviewer/image_info_tab_tags.py) + 原生 `QCheckBox` / `QPushButton` | 顶部图片名/选中数量、多选状态说明、清除与编辑标签按钮纵向常驻；下方标签列表由单个 `QScrollArea` 伸缩滚动。部分勾选表示混合成员关系，鼠标/空格点击统一添加，全选后点击统一移除；无选择禁用写入。只更新标签汇总，保留文件选择与其他页草稿；深浅色沿用共享主题，状态仅属于当前选择，不新增保存字段 |
| L4/L5 Viewer 目录操作与文件拖放 | [`ViewerDirectoryBrowser / DirectoryDropTree / DragFileTableView / DragThumbnailView`](../SuperViewer/superviewer/file_drag_views.py)、原生 `QInputDialog`；[`DirectoryFileController`](../SuperViewer/superviewer/directory_file_controller.py) | 目录右键“新建子目录…”只创建输入名称的一级目录，增量插入并保留当前浏览/展开；列表、缩略图多选拖到目录，默认移动，实体 Ctrl 复制（macOS 使用 Qt MetaModifier）；悬停目录按 palette Highlight 描边，600 ms 展开，边缘滚动，离开/完成清除；系统拥有操作进度/冲突/取消，应用状态栏反馈结果。共享视图工厂默认不启用拖放，BirdStamp 保持原行为；见[设计与覆盖](ui-design/viewer-directory-file-operations.md) |
| L5 Viewer 拖放光标 / 目录粘贴 | [`file_drag_feedback.file_drag_cursor`](../SuperViewer/superviewer/file_drag_feedback.py)、原生 `QDrag.setDragCursor` / `QMenu`；`DirectoryFileController` | 拖放复制显示加号与“复制”，移动显示箭头与“移动”，无效目标沿用系统禁止光标；字体、颜色和 DPR 跟随视图，随实际接收动作切换，不读取图片。目录右键“粘贴到此文件夹”固定右击路径，空剪贴板/忙碌/关闭时禁用；后台系统操作携带 XMP，保留当前目录与展开，沿用移动历史、状态栏和关闭等待；无新布局、滚动或持久化设置 |
| L5 Viewer 缩略图刷新 | 既有 `file_context_menu` 的原生 `QMenu/QAction` + `FileListPanel.refresh_thumbnails` | 列表与网格一级右键“刷新缩略图”，作用于菜单打开时的单选/多选快照；无选择或退出时禁用。进度复用列表底部缩略图进度条及失败数提示；后台重建后仅更新相关缩略图，保留选择、排序、滚动与元数据，无新容器、设置或滚动区；原菜单负责主题与键盘操作 |
| L5 待剪切反馈 | 共享 `FileCutState`、`ThumbnailItemDelegate` / `CutFileNameDelegate`；Viewer 通过 `show_cut_state` 启用 | 剪贴板是唯一状态源；缩略图图片淡化并显示“待剪切”，列表文件名加提示及斜体，保留选中高亮、元数据、尺寸和滚动。复制/清空剪贴板或成功粘贴恢复；失败保留。只重绘视口，绘制不读文件、不重建模型；共享默认关闭 |
| L5 Viewer 移动撤销 / 重做 | [`FileMoveHistoryActions`](../SuperViewer/superviewer/file_move_actions.py)；原生 `QAction`、现有历史箭头图标 | 编辑菜单与目录右键共用动作；默认禁用，移动完成后启用，执行中禁用；历史由目录操作控制器持有，最多 100 批、会话内有效，部分完成可重试。标签/文本撤销保持原入口；详见[目录操作设计](ui-design/viewer-directory-file-operations.md) |
| L4 识鸟批量结果 | Viewer [`BirdIDResultsTable`](../SuperViewer/superviewer/bird_identification_table.py) / [`PerBirdResultsTable`](../SuperViewer/superviewer/per_bird_results_table.py) | 一个批次一个窗口；候选/逐只记录由模型保存，按照片分组，可见缩略图与滚动由表格统一调度；逐只汇总隐藏整图采纳动作 |
| L4/L5 图片信息逐鸟结果排序 | [`IndividualBirdsPanel`](../SuperViewer/superviewer/per_bird_identification_ui.py) + 原生 `QComboBox` + 既有 `TraceBirdList` | 列表上方提供编号/可信度/稀有度及升序/降序；默认编号升序，无结果时隐藏排序栏。只保存窗口内视图状态，切图、刷新与折叠保留选择；外层图片信息页拥有滚动。按原始数值排序，缺失值始终置后，同值按鸟编号升序；鸟编号、悬停框与主要鸟名操作保留检测身份，不改 XMP 顺序 |
| L5 逐鸟预览编号开关 | `IndividualBirdsPanel` + 共享 [`ToggleToolButton`](../app_common/toggle_button.py)，绘制由 [`IndividualBirdOverlayMixin`](../SuperViewer/superviewer/individual_bird_overlay.py) 负责 | 排序栏下方左对齐“显示编号”，默认关闭、会话内保留；空列表仍可关闭其他视口的编号。A/B 各用本侧缓存元数据，在鸟框左上角画原检测编号；标签大小不随图片缩放，深浅色取 palette，长按切图时隐藏、提交后恢复。仅影响预览，不居中、不读取原图、不改排序或导出 |
| L4/L5 Viewer 编辑预览 | 现有 `PreviewPanel` / `ViewerPreviewCanvas` / `PhotoEditPreviewBridge` | 调色与 Camera RAW 共用底图和调整顺序。“调整前”复用本侧完整默认原图。显式编辑与自动调节成功时活动侧显示编辑结果。曲线交互期间由 [LiveCurvePreview](../SuperViewer/superviewer/photo_edit_live.py) 刷新屏幕，保留完整画布、叠加层和视野。停下后更新完整结果和直方图。由原状态栏提示进度或失败。A/B 独立，长按导航仍只走缩略图，沿用原有布局和滚动区 |
| L4 图片/视频预览 | 已有 `PreviewCanvas` / `PreviewWithStatusBar` | 不改像素来源、坐标、缩放/平移和 A/B 语义；模板原有预览分组可折叠 |
| L1/L4 BirdStamp 拼图 | [`CollageEditor`](../SuperBirdStamp/birdstamp/gui/editor_collage.py) + `CollapsibleSection` / `ColorEditor` / `PreviewWithStatusBar` / `OverlayEditorDock` | 处理设置中位于去抖动之后；原生比例/分辨率组合框与联动宽高框定义最终画布（默认 3:4、1080 × 1440），单格自动计算；自定义宫格显示原生横向列数/纵向行数框，切回预设隐藏但保留数值；左侧参数和素材顺序由主滚动区容纳，右侧独立画布复用 OverlayPanel / OverlaySession，导出/取消/进度固定在 ExportActionBar。切页和折叠保留内容，拼图参数与素材、叠加层随工作区保存，后台单 worker 按版本接收并等真实 finished 交接；见[设计说明](ui-design/birdstamp-collage.md) |
| L5 Viewer 预览状态与拍摄信息 | [`PreviewPanel`](../SuperViewer/superviewer/preview_panel.py) 原有底部状态 `QLabel`；格式化 [`preview_photo_info.py`](../SuperViewer/superviewer/preview_photo_info.py) | 分辨率/缩放之后显示快门、光圈、ISO、焦距、镜头和机器型号，A/B 各侧独立；窄宽度自动换行，使用原生字体/共享主题色，缺失值显示“—”；只读源照片的浏览器/报告缓存，未选择或视频不显示拍摄信息，无新增显示栏、滚动、保存或 EXIF 读取 |
| L5 输入字段 | 原生编辑器、项目 `ColorEditor` / `PercentEditor` 等 | 复用范围、校验和信号；UI 不持有新的业务副本 |
| L5 BirdStamp 拼音注音 | [OverlayPanel](../SuperBirdStamp/birdstamp/gui/overlay_panel.py) 内容表单的原生 `QCheckBox` | 选择拼音元数据字段时，在字段选择器下显示“逐字对齐鸟名”，默认勾选。锁定时禁用，沿用表单滚动、模板和照片的撤销与保存。 |
| L1/L5 Viewer 连拍计算参数 | [`BurstInfoOptionsDialog`](../SuperViewer/superviewer/burst_info_controller.py) + 原生 `QDoubleSpinBox` / `QToolButton` / `QMenu` | 最低连拍速度以 FPS 输入（0.2–1000，最多两位小数），旁置按厂商分组的档位菜单，选择后仍可编辑；默认 4 FPS，确认后由控制器保留会话参数，取消不更新。`QFormLayout` 对齐字段，窄宽度允许换行，说明自动换行，参数区统一滚动，底部开始/取消固定；无新增折叠组或持久化，菜单沿用 Qt 主题与键盘导航 |
| L4/L5 Viewer 过滤下拉栏 | [`FilterDropdown / FilterFlowLayout`](../SuperViewer/superviewer/filter_controls.py)、共享 `FilterableComboBox`、已有 `add_filterable_tag_actions` | 镜头、鸟种名、稀有度、标签并列，窄宽度按控件换行；鸟种名与稀有度默认不限，下拉显示已选数量，菜单可连续多选、键盘切换及清除。鸟种名复用列表字段解析，去掉待确定等识别状态及置信度后按主要鸟名归并，从当前目录全部照片的缓存取选项，原生菜单负责长列表滚动，搜索不清空选择；标签搜索/分组与完全匹配保留，稀有度复用共享分档和配置名称。同项按 OR、不同过滤条件按 AND；状态由文件列表持有，关闭菜单与切换目录保留选择，不新增保存或读取 |
| L5 图片信息的索尼拍摄参数 | Viewer [InfoBadge](../SuperViewer/superviewer/rarity_badge.py) | “格式”行在 ARW 后显示压缩方式及已知档位。ARW、HIF 有可识别的创意外观时，下方显示“机内外观”和相机菜单缩写徽章（如 ST、FL、VV）。字段与基本信息共用标签宽度，窄栏可完整显示；缺少外观时整行隐藏，沿用信息页滚动。 |
| L5 Viewer 颜色选择 | [`rarity_badge.ColorButton`](../SuperViewer/superviewer/rarity_badge.py) | 颜色色块、色值及原生 QColorDialog；徽章和鸟名悬停框共用，修改设置草稿，确认设置后持久化 |
| L4 徽章配置表单 | Viewer [`MetadataBadgesForm`](../SuperViewer/superviewer/rarity_badge.py) | 显示文本输入框旁提供“编辑”按钮，使用原生 `QInputDialog`；应用更新草稿及预览，设置页确定后统一保存，取消不写配置 |
| L5 面板布尔选项 | `QCheckBox` | 启用/禁用与展开/收起分开；折叠不取消功能 |
| L5 工具栏显示开关 | [`ToggleToolButton`](../app_common/toggle_button.py) | 蓝底白字选中态；与根规范一致。折叠标题是 disclosure，不使用蓝色开关样式 |
| L4/L5 BirdStamp 去抖动选区 | [去抖动面板](../SuperBirdStamp/birdstamp/gui/editor_dejitter.py)、`CollapsibleSection`、原生 `QLabel`、`QStackedWidget`、`QPushButton` 和 `QMenu` | 分析、中断修复、续算和取消共用主按钮位置。双图分工与预检反馈在选区组内，接力链默认收起。见[工作区设计](ui-design/birdstamp-workspace.md#去抖动选区操作) |
| L5 动作 | `QPushButton` / `QToolButton`、已有菜单动作 | 主次动作位置一致，保留忙碌、取消及键盘行为 |
| L0/L5 对话框语言 | [套件 Qt 界面语言](../app_qt_language.py)、Qt 的 `qtbase_zh_CN`、`QMessageBox` 和 `QDialogButtonBox` | BirdStamp、Viewer 和更新器在创建窗口前安装简体中文翻译。保存确认显示「保存」「不保存」「取消」。沿用原生标准按钮角色、默认键和 Esc。macOS 应用包声明支持简体中文。系统界面使用其他语言或 macOS 从 Python 源码启动时，由 Qt 绘制文件、字体、颜色等对话框。 |
| L4/L5 BirdStamp 模板裁切操作 | [TemplateCropHeader](../SuperBirdStamp/birdstamp/gui/editor_compact_panels.py)、原生 `QGridLayout`、`QComboBox` 和 `QPushButton` | 模板选择跨表单左侧标签列，动作按字号和可用宽度等宽排列。布局见[工作区设计](ui-design/birdstamp-workspace.md#参数标题)。 |
| L5/L3 Viewer 同名 RAW 信息更新 | [`CaptureTimeController / CaptureTimeReport`](../SuperViewer/superviewer/capture_time_controller.py)、原生 `QAction` / `QFileDialog` / `QPlainTextEdit` | “拍摄信息”内提供“从同名 RAW 更新所有信息…”，提示整份 XMP 覆盖；单独更新拍摄时间不再提供菜单项，兼容任务互斥、运行中禁用。地点修改/复制/粘贴直接平铺在同级。失败报告使用可缩放滚动正文和固定关闭按钮，全部成功不弹窗；不改变主窗口布局，预览与备注草稿保留，未找到 RAW 的保留选择 |
| L1/L5 Viewer 清晰度模型实验入口 | [`BirdSharpnessTraceDialog`](../SuperViewer/superviewer/bird_sharpness_trace_view.py) + 原生 `QPushButton`；既有 `ModelChainHost.add_action` | 顶部左侧常驻「＋ 添加模型（实验）」，右侧保留图像来源；加载/失败时禁用，结果就绪后启用。复用模型链添加动作，空链或全部关闭后仍可直接打开；右侧停靠窗口与滚动保持原布局，参数页「预览」入口、链状态保存和正式计算参数保留 |
| L1/L4 Viewer 分项计算步骤 | 既有 `BirdSharpnessTraceDialog`、`TraceStep`、canvas、metrics/charts、横向 `QScrollArea` 步骤栏 | 每鸟顺序为鸟体 → 头部定位/边缘/评分 → 身体范围/边缘/评分 → 平均评分 → 主判定辅助 → 结论；身体显示实际排除头部窗口后的区域/边缘，平均显示两分算式，缺项解释原因。侧栏纵向滚动、步骤横向滚动，前后/播放/结论可达；切鸟保持同阶段、参数和缩放，深浅色及放大字体沿用原主题。无鸟仍用原焦点/分块步骤，不增加设置组或后台分析任务 |
| L3/L5 Viewer 清晰度并行设置 | [`SuperViewerUserOptionsDialog`](../SuperViewer/superviewer/super_viewer_user_options_dialog.py) + `CollapsibleSection` / 原生 `QSpinBox`；既有清晰度进度状态 | 鸟清晰度页独立「并行处理」组，字段「同时检测照片数」为 0–64；0 显示自动值，说明下次新检测生效、内存影响与有效环境变量覆盖。沿用页面外层滚动、主题和键盘步进；切页/折叠保留草稿，确定统一保存，取消不写配置。其他分析批次占用时，进度明确显示实际 / 请求并发和后续生效时机；配置失败提示原因、不启动批次。单条计算过程 / 鸟体预览不阻止新批次改配；运行中批次保持原额度，不改变算法参数或版本 |
| L1/L4 Viewer 清晰度进度详情 | [`BirdSharpnessProgressDialog / WorkerLoadView`](../SuperViewer/superviewer/bird_sharpness_progress.py) + 原生 `QScrollArea` | 1–64 个线程均显示原有文件名、阶段进度点/文字和已用秒数，空闲保留对应行；线程详情独立滚动且末行可达，总进度与停止/关闭固定在外。保留窗口缩放、原生滚动与深浅色 palette；复用原有负载快照和绘制，不新增配置或改变任务调度 |
| L4 Viewer 清晰度分项 | [`ImageInfoTabPanel_ImageInfo`](../SuperViewer/superviewer/image_info_tab_image_info.py) 的既有 `QLabel` 两列表格；计算过程既有 `TraceStep.metrics` / 逐鸟列表 | “鸟清晰度”后依次为头部、身体、平均清晰度，沿用单一外层滚动与主题；标签统一按字体测量宽度。缺值“—”，0 有效，平均一位小数；切图/缓存更新原位刷新。逐鸟、分布和结论复用指标显示，旧身体 σ 明确为“整鸟辅助（含头部）”；不增加设置组、模板字段或后台任务 |
| L4 Viewer 文件列表清晰度 | [`SharpnessFileTableModel`](../SuperViewer/superviewer/sharpness_file_table.py) + 既有 `FileTableView` / `QHeaderView` | 列顺序“鸟清晰（显示平均值）→ 头部清晰度 → 身体清晰度”；新列逻辑追加、表头视觉相邻，保留相机/视频/稀有度索引。三列数值排序，缺值“—”、0 有效、平均一位；头部/身体整数。统一主题文字色、按表头字体预留排序箭头，仍可调宽、横向滚动；增量更新与视图切换保留选择。原缩略图判定徽章、共享/BirdStamp 默认列不变 |
| L4/L5 Viewer 视频回放 | [`VideoPlayerView`](../SuperViewer/superviewer/video_preview.py)、`FilmstripSlider` / `WaveformSlider`、原生 `QPushButton` | 预览伸缩、两条时间轴满行；常驻单行控制：左侧上一帧/播放/下一帧/重播，中间弹性空白，右侧倍速/静音/音量；时间读数放在时间轴上方状态行右侧。视频区域空格切换播放、左右键暂停并逐帧，Home/End 定位首尾帧，时间轴按下即定位、按住拖动持续刷新目标帧，密集移动只提交最新位置，松开立即提交最终帧；点击/拖动及首尾定位均保持播放状态，首次定位显示目标帧并暂停，加载中保留拖动；音量和倍速保留原生键盘操作。状态由每侧播放器拥有，无新增持久化或滚动区 |
| L5 反馈 | `QLabel` / `QProgressBar`、现有状态组件 | 反馈靠近所属操作；不能因折叠把唯一取消入口藏掉 |
| L1 元数据批量复制粘贴 | 共享 [`MetadataProgressDialog / MetadataBatchController`](../app_common/file_browser/_metadata_tasks.py)；原生 `QLabel` / `QProgressBar` / `QTextEdit` / `QPushButton` | 鸟名粘贴与地点批量保存共用非模态进度窗口，显示完成数、正在处理数、成功/失败数；详情单独滚动，停止/关闭固定在底部，Esc/关闭请求取消并保留已完成写入。复制后台读取、主线程提交剪贴板；不改变列表选择、预览或文本草稿。见[设计与覆盖](ui-design/metadata-worker-actions.md) |
| L1 Viewer 视频逐帧导出 | 复用 [`BirdIDProgressDialog`](../SuperViewer/superviewer/bird_identification_controller.py)，由 [`VideoFrameExportController`](../SuperViewer/superviewer/video_frame_export_controller.py) 驱动 | 右键动作 → 按用户选项决定目录（询问模式才打开选择框）→ 当前视频/帧数、忙碌进度、可滚动结果、固定停止/关闭按钮；原生主题和可缩放布局，Esc/关闭取消，完成 PNG 保留，任务不绑定当前选择 |
| L1 Viewer 图片 PNG 导出 | 复用 `QFileDialog` / [`BirdIDProgressDialog`](../SuperViewer/superviewer/bird_identification_controller.py)，由 [`ImagePngExportController`](../SuperViewer/superviewer/image_png_export_controller.py) 驱动 | 列表/缩略图一级右键“导出为 PNG…” → 选择输出目录 → 当前文件、完成张数、可滚动结果、固定停止/关闭按钮；原生主题，最小 600×380，可伸缩结果区，Esc/关闭取消；后台任务持有选择快照，目录切换不影响任务；不新增持久化选项 |
| L1/L4 Viewer 视频处理选项 | `SettingsPage` + `CollapsibleSection`（视频帧提取）+ [`VideoFrameOptionsForm`](../SuperViewer/superviewer/video_frame_options_form.py) | 纵向排列目录类型、固定根目录/浏览、目录名后缀、示例与说明；分组默认展开，固定根目录仅 fixed 模式启用；外层页面统一滚动，确认/取消固定，折叠和模式切换保留草稿，配置在确认后保存 |

## 3. 折叠组 API 与样式来源

```python
from app_common.collapsible_section import CollapsibleSection

group = CollapsibleSection("参数")
form = QFormLayout(group.body)  # 不使用 QFormLayout(group)
form.setContentsMargins(0, 0, 0, 0)
form.addRow("名称", editor)
layout.addWidget(group)
# 或 group.set_content_widget(existing_widget)，复用原控件和信号。
group.set_expanded(False)
```

- `title()` / `setTitle()` 管理标题；`is_expanded()` / `set_expanded()` 管理显隐；`toggled(bool)` 仅报告折叠变化。
- `group.layout()` 是标题与正文的容器布局；正文修改用 `group.body.layout()`。不要覆盖、重设外层布局。
- 小实心三角、高 DPI 绘制、标题点击/空格、键盘焦点、单层外框及连续背景由共享组件负责。
  横向并排时收起分组仍保留短标题，长标题按可用空间省略。切换主题同步更新标题和正文，保留折叠状态。
  标题/正文之间不另画分割线，不铺不同标题底色，不复制组件 QSS 到窗口。
- 颜色取 Qt palette，跟随深浅主题；不使用固定黑/白底。组件独立使用也必须完整，不能依赖 BirdStamp 主窗口样式。
- 默认展开；已有高级参数和长说明可默认收起。折叠状态默认只在当前窗口生效，既有持久化字段保留。
  不因折叠写选项、启动任务、销毁正文、清空输入、关掉功能或重置工作区。
- `setEnabled` 仍是 Qt 控件启用状态；需要「启用这一组功能」时单独放 `QCheckBox`，不把折叠信号接到业务 enabled。
- 不做 `QGroupBox = CollapsibleSection` 别名替换；显式迁移布局、类型引用、伸缩策略及测试。
  Qt 兼容层可以保留原类型导出；第三方 UI 不在本项目强制替换。
- [`editor_collapsible.py`](../SuperBirdStamp/birdstamp/gui/editor_collapsible.py) 仅保留兼容导出、BirdStamp 页签尺寸策略和布局诊断，不能再出现第二份折叠实现。
- `app_common/ui_style/styles.py` 是历史主题资源，不是两款应用的新组件目录；新的通用组件在本表登记，样式由组件自身或共享主题模块提供。

## 4. 布局、状态与验证

- 同级块使用同一种容器、边距和标题层级；嵌套只表达真实的父子关系，避免无意义的多层边框。
- 横向并列字段共用表格/表单列，纵向标签、输入、说明和动作各自对齐；正文留白由容器和内容布局共同检查，避免双重内边距。
- 参数页顶部对齐，多余空间留在底部或预览区，不把表单行拉散。收起有 stretch 的组也必须释放实际高度。
- 收起再展开、重排、切模式和切主题后保留参数、选择、启用状态、撤销历史与原信号；隐藏不等于任务暂停。
- 验证最小支持窗口、常用尺寸、放大字体、深浅主题、键盘操作及重复展开/收起。
  实际渲染截图检查三角、文字、边界、留白与滚动可达性；测量控件几何，不只断言 `isVisible()`。
- GUI 验证按根规范隔离用户配置并离屏运行，检查运行状态文件未改动。macOS 上的 Qt Windows 样式只能检查样式差异，不能声称已通过 Windows 64 位实机验证。
- 共享组件回归：[test_collapsible_section.py](../app_common/tests/test_collapsible_section.py)；两应用设置页：[test_shared_settings_dialog.py](../tests/test_shared_settings_dialog.py)；BirdStamp 分组布局：[test_editor_groupbox_titles.py](../SuperBirdStamp/tests/test_editor_groupbox_titles.py)。

## 5. 当前覆盖与审查边界

迁移清单及本轮设计见 [统一折叠组设计](ui-design/unified-groups.md)。应用代码不再创建原生 `QGroupBox`。
Viewer 的长选项表单使用语义分组；照片列表、目录导航、预览视口及 Tab 页本身不机械套组。
新增组件或适用范围改变时，必须与实现一起更新本表和对应架构入口。

GIF 重复播放行复用 `RepeatFpsEditor`，GIF 宿主启用原生 `QCheckBox`「倒放」（默认关闭），放在 FPS 与删除之间。每遍方向和 FPS 一起保存，删除行保持对应，旧状态默认正放；沿用外层滚动与固定导出动作，视频宿主不启用该控件。
