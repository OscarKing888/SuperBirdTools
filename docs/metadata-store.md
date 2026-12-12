# 元数据首响应与侧车同步

两款应用共用 [`MetadataStore`](../app_common/exif_io/metadata_store.py)。SQLite 已提交的编辑是尚未同步阶段的本机持久副本；XMP 是照片可携带、可交换的最终侧车。`report.db` 仍只读，原图不写入用户元数据。

## 读取与编辑

- GUI 只读取 `peek()` 内存快照。后台 `read_many()` 读取本机 SQLite，不访问照片盘；`browser`、`full` 和显示用 profile 分别记录字段完整性，只有编辑字段的记录不能冒充完整 EXIF。
- 目录先展示有界内存/SQLite 列表及元数据快照，随后扫描、核验并增量补齐。筛选、排序及标签下拉只使用内存；活动标签过滤不再启动独立的 XML 全量 loader。
- `submit_edit()` 返回 Future；只有 SQLite 事务提交后 UI 才更新为已保存。补丁保留显式清空、零值和标签增删；未同步编辑优先于侧车、原图和报告回退。
- 完整读取记录区分“成功且没有 EXIF”与读取失败；失败占位不进入完整 profile，旧版未标记成功状态的记录在后台重新核验。BirdStamp 在批次入队和 GUI 应用两处校验 revision，迟到旧批次不能覆盖已提交编辑。
- `remember_many()` 导入后台读取结果，校验读取起始版本，拒绝用晚到旧结果覆盖新编辑。`refresh_scope()` 只重建缓存，不删除 outbox。跨应用变化由 [`MetadataStoreWatch`](../app_common/file_browser/_metadata_watch.py) 和 BirdStamp 的 `EditorMetadataStoreWatch` 每 500 毫秒在所属工作池查询 `changes_since()`，Qt 接收后局部更新，保留备注/文件名草稿、光标、选择和预览视野。
- 变更通知已消费但源读取暂时失败时，共享浏览器保留失败路径，以 0.5–30 秒退避重试；成功、目录范围变化或关闭后停止对应重试。读取期间指纹变化的临时结果仍合并已接受编辑，但标记不完整，不能作为完整缓存复用。相机字段编辑同时更新命名空间键和 `Model`、`LensModel`、`FNumber` 等裸键，保持模板与信息页一致。
- GUI 编辑完成回调也校验事务 revision；晚到的备注、EXIF 或标签回执不能覆盖更新的快照。浏览器将不完整结果作为稀疏补丁，只更新实际出现的字段，保留显式清空和零值；完整结果仍替换旧快照。BirdStamp 将字段可显示性与完整性分开，已提交的局部编辑及保留字段可立即显示，同时继续后台补读。
- 清空字段在同次 XML 发布中记录 `XMP-superpicky:metadata_cleared_fields`，防止同步完成后原图或 report.db 的旧值重新出现；再次赋值清除相应记录，外部程序写入的非空侧车字段优先于残留的清空记录。数字 `0`、`False` 不是空值。

### 浏览器批量读取

[`MetadataLoader`](../app_common/file_browser/_workers.py) 先显示本机快照，再由 worker 核验源文件、实际侧车、请求标签和报告行。首屏优先使用完整的 SQLite 结果，仅为缺失项或局部编辑复制会话记录，避免带回已清空的标题。内存或 `browser-v3` 缓存整批命中时，只有持久快照也完整且指纹一致，才直接返回带当前版本和待同步编辑的结果。部分命中时只为缺失照片读取来源，合并后统一复核。读取失败或期间发生变化时，旧快照可以暂时显示，返回值标记为不完整，下一次仍会重试。

[`XmpReadBatch`](../app_common/exif_io/xmp_sidecar.py) 在同一小批内按侧车路径共享查找结果和首轮 SHA-256 摘要。最多保留 8 份、每份不超过 128 KiB 的已读取字节，较大的侧车继续流式计算摘要。共享同名侧车的 RAW/JPEG 分别按自己的 `rdf:about` 解析。XML 解析后和浏览器记录合并后的复核都重新读取文件。

浏览器已读取侧车时，`read_batch_metadata(include_sidecars=False)` 只查询文件内字段。ExifTool 一批中有坏文件时，保留其它有效记录，出错的文件可以重试。已有的拍摄字段优先于报告投影，报告原值保留在 `report.*`，最后合并侧车并处理显式清空。共用接口的其它调用者默认仍合并侧车。

BirdStamp 照片列表和 Viewer 完整 EXIF 通过 [`read_full_metadata_snapshot()`](../app_common/exif_io/reader.py) 复用同一采样机制。无侧车的路径不逐个重扫目录，缓存整批命中时不再重复查写入版本。带侧车的 `full`、`full-pillow`、`full-display` 签名添加 `xmp-checked-v1`，避免复用旧版本可能误存的空内容。XML 读取或解析失败可重试，合法的空 RDF 仍可缓存。

## 持久化与生命周期

数据库为 `metadata-store-v1.sqlite3`：Windows 位于 `%LOCALAPPDATA%/SuperBirdTools/Data`，macOS 位于 `~/Library/Application Support/SuperBirdTools`；测试用 `SUPERBIRD_METADATA_STORE_DIR` 隔离。不可把它当作可随意删除的 Cache 数据库。

一个 SQL 所有者线程处理短事务，WAL + FULL 提交；源文件读取、ExifTool 和侧车锁均不占用 SQL 写事务。`snapshots` 有容量与访问淘汰边界；`resources`、`outbox` 保存版本与待同步补丁，不受缓存清理影响。`identity_aliases` 记录 worker 规范化的路径身份；Windows 长短文件名、目录别名共用同侧车资源。读取只查已有内存/SQLite 映射，写入及文件操作前在后台重新确认身份。`edit_intents` 按字段和标签保存事务序号，合并别名待同步记录时按字段决定新旧；旧数据库中无法确定顺序的冲突保留待同步并报告，不猜测覆盖。`changes` 为两应用提供版本变化记录，落后于保留范围的消费者重新获取快照。

`SidecarSyncAction` 在已有 `metadata_work_pool()` 执行：取得同 stem 跨进程锁，重取最新待写版本，严格读取并合并 XML，原子发布，再确认该版本。新编辑不会被旧确认清除；失败保存错误并退避重试，重启恢复。关闭先停止协调/投递，等运行中的应用 worker 真正结束，未执行编辑保留在 SQLite。

[`complete_xmp_packet()`](../app_common/exif_io/xmp_sidecar.py) 仅在可写 XMP 包的结束指令缺最后一个 `>`，且补齐后能严格解析完整的 `x:xmpmeta` 与 RDF 时，在内存中补齐该字符。浏览、配方读取和导出均不改写原侧车。保存时把修改与已有字段合并，成功后一次性发布。正文损坏、只读包尾截断或写入失败时保留原侧车和待同步编辑。XML 解析失败时，同步状态提示包含侧车路径和行列位置。同一版本重复遇到相同错误时继续退避重试，只在首次失败或原因改变时发出失败通知并记录警告。

旧 [`metadata_sqlite.py`](../app_common/exif_io/metadata_sqlite.py) 仍是可丢弃的解析/合并/目录列表缓存，`SUPERBIRD_METADATA_CACHE_DIR` 只覆盖它。其失效按资源或子树处理，读取更新访问时间；XMP 后台指纹包含 SHA-256，避免 Windows 同大小且保留 mtime 的外部修改漏检。旧缓存不迁移为用户编辑。

WAL 允许读连接在删除提交后仍返回旧快照。批量查询会保留开始时尚未完成的失效请求，返回前再倒序核对查询期间新增的失效记录，过滤受影响的行。这样即使写线程已完成删除并移除请求，旧照片也不会重新进入列表缓存。

查询路径别名、资源版本和缺少快照的待同步记录时，[`MetadataStore`](../app_common/exif_io/metadata_store.py) 先去重，再按每组最多 300 个键批量查询。读取别名超出条目上限时按 `read_alias_age` 时间索引只删除超额的旧条目，已提交的编辑和待同步队列独立保留。

## 文件操作与导出

`file_operation()` 在短 SQL 事务中保护源和目标路径/目录，拒绝该范围的新编辑，再同步受影响的 pending；整个复制、移动、改名、删除事务结束才解除保护。它在 worker 中调用，可重入，异常保留原文件和待同步编辑。生成侧车后重新解析文件配对，避免漏掉原先不存在的 XMP；目录保护包含未在当前列表中的 pending。Native Replace/Keep Both 保护目标目录；归档在读鸟名、规划目标和获取 XMP 锁之前进入屏障。超时预算涵盖等待锁和工作池调度；已经开始的原子发布完成后再返回。

Viewer 异步改名完成后，即使用户已经切换照片，也仍更新实际路径映射、相关列表和路径绑定的标签历史；保留当前目录与选择，不因迟到回调跳回原照片。

低层直接写入器也登记跨进程写入租约，并持同一侧车锁；文件操作等待此前写入结束，旧路径晚到写入被拒绝。直接分析结果发布后通知共享 Store 使相关快照失效。标签库迁移保留原有多文件恢复日志，准备、提交和恢复都遵守此屏障，事务结束后导入新的标签快照。

分析、拍摄时间及拼音更新由 worker 捕获该次直接写入的准确版本回执，待内存发布后交付结果。GUI 只比较内存 revision，不能重新查询侧车指纹，也不能把随后另一笔编辑的版本号附给旧结果。

从 RAW 整份替换 XMP 同样先同步目标和源的已接受编辑，再按固定顺序取得两侧系统锁，发布后通知 Store 失效旧快照。Windows 后台侧车读取使用允许移动/删除的共享句柄，读取字节后立即关闭，再进行 XML 解析；原子覆盖仍保留有界重试。

导出通过 `read_export_xmp()` 在侧车锁内取得 XML 与已提交补丁的固定快照，把补丁应用到输出 XML，不要求源目录可写。保留未知 XML 属性与标签，只将成片 XMP 写入独立侧车。
读取内嵌 XMP 时忽略部分 RAW 在 XML 结束后的 NUL 填充；XML 内容损坏或源侧车损坏时仍明确报错。

BirdStamp 的 [`export_snapshot.py`](../SuperBirdStamp/birdstamp/export_snapshot.py) 在导出 worker 中同时固定原始元数据、模板上下文、PhotoInfo、report 行、XMP 字节与 revision，校验期间发生编辑则重试。图片、保留 GIF/video 帧及 CLI 渲染都携带这份快照到保存端，JPEG 缓存转码也使用同一 XMP。每轮导出重新捕获；渲染过程中的新编辑不能改变本轮签名或输出侧车。成片缓存签名包含已提交 revision 和 XMP 内容摘要，输出侧车的摘要也参与配对缓存校验。

首次写入相机字段先从原图生成临时 XMP，再单独执行赋值及语义回读，最后原子发布，避免 ExifTool 初次格式转换覆盖用户赋值。

## 诊断与回归

分别观察目录缓存首屏、扫描、指纹校验、SQLite/内存命中、源文件/XML 实读及 GUI 应用耗时；worker 总完成时间不代表首屏等待时间。目录完整列表快照由扫描 worker 生成；GUI 只按变更记录增量维护元数据和预算，切目录只触碰 LRU，不再次深拷贝整目录。热目录首屏测试阻塞扫描及源文件检查，确认缓存仍先可用；后台解除阻塞后再断言外部增删改。

性能日志入口包括 `[metadata.store.read]` / `[metadata.store.commit]` 的 SQL 和排队总耗时、`[metadata.snapshot]` 首批快照、`[metadata.read_batch]` 的各来源读取时间，以及浏览器 `apply_listing.*` / `_meta_apply`。缓存恢复阶段只恢复列表选择，自动完整预览在校验后提交一次；用户主动点击仍遵守原预览加载策略。

关键覆盖位于 `test_metadata_store.py`、`test_metadata_sqlite.py`、`test_metadata_cache_resource_versions.py`、目录快照/范围测试及两应用元数据接入测试。导出补丁与源侧车不变由 `test_export_pending_metadata.py` 验证；文件事务、删除选择和目录改名回归保留。所有用例在临时数据库、临时照片和离屏 Qt 下执行。

### 2026-10-28 Windows 验证记录

600 条隔离合成缓存记录、后台校验尚未执行时：SQLite 批量查询 13.51 ms，缓存元数据批次生成 71.22 ms，内存评级/标签筛选 0.16 ms，600 条全部命中。以禁止访问的计数钩子检查照片目录，源 `stat`、`scandir`、源文件读取和 XML 解析各为 0。该测量不包含 GUI 绘制、缩略图或真实照片盘校验，不能当作真实图库的首屏总耗时；这些阶段分别保留性能日志。

`test_directory_return_displays_metadata_before_reconcile_scan` 在列表、缩略图两种模式下阻塞后台扫描，验证目录返回后缓存可显示和筛选，GUI 对照片盘的状态查询为零。`test_exif_sql_first_response_precedes_blocked_source_validation` 验证完整 EXIF 先发缓存；`test_file_barriers_in_all_pool_slots_sync_inline_without_starvation` 覆盖工作池满载时的文件同步屏障。多进程锁、崩溃重启、失败重试、晚到结果、清空字段和中文读写也有隔离回归。

共享层最后一次完整集合为 **1002 passed、1 skipped、1 deselected**；排除的日志跨进程轮换测试已在未修改的 main 复现 Windows 文件占用。BirdStamp 元数据、模板、选择、成片缓存、XMP 导出和 GIF/video 相关集合为 **184 passed、1 deselected**；排除的 PNG/JPG 跨目录导出复用测试也已在 main 复现。完整 BirdStamp 集合在 Qt/Torch 初始化时出现访问冲突，未完成，不能视为全套通过。

Viewer 原 main 上另外确认的已有失败是：`test_badge_text_editor.py` 六项离屏控件命中，`test_bird_body_integration.py::test_fast_body_identity_reuses_cached_actual_path_repair` 两项路径用例，`test_bird_identification_controller.py::test_table_candidates_buttons_and_background_adoption` 的 Return/Enter 两项，以及 `test_video_frame_options.py` 两项离屏布局。这些问题未混入本轮修复。

Viewer 最终分批验证 **1398 passed**：目录拖放文件 40 项，其余集合 1358 项；上述 12 项 main 既有失败单独排除。一次先前合跑在目录拖放期间长时间等待，该测试存在未替换的原生警告对话框路径，现改为收集警告并严格失败，避免模态窗口挂住测试；具体警告未再重现，目录拖放与移动历史、安全检查合跑另有 78 项通过。以上为 Windows 源码环境验证，未进行 macOS 或打包产物验证。


### 2026-10-28 复审修正验证

本轮复审修正资源别名与字段提交顺序、源/目标文件屏障、归档锁顺序、跨 profile 失效通知、迟到批次、导出固定版本、失败占位缓存、同步锁截止时间和目录快照更新开销。复审追加了别名重定向、别名 LRU 淘汰、失败无新通知时重试、JPEG 缓存转码、显式 provider 冻结及元数据回调的路径查询问题，并为实际时序增加隔离用例。

Windows 共享层全套 **1040 passed、1 skipped、1 deselected**（沿用上文已确认的日志轮换排除）；Viewer 归档、文件转移/历史、watch、SQLite 消费者、信息页和 EXIF 状态整合集合 **170 passed**；BirdStamp 导出、模板、GIF/video 缓存、JPEG 复用和去抖动导出集合 **161 passed、1 deselected**（沿用已确认的 PNG/JPG 跨目录复用排除）。中文修改、SQLite 未同步导出、CLI 渲染期间编辑及两个 JPEG 转码入口均实际写入临时文件并读回。完整 BirdStamp 全套及 macOS/打包验证仍未完成，不将这些专项结果表述为全平台全套通过。

一万条合成目录快照下，连续一百次单条 GUI 元数据更新约 **1.10 ms**，仅深拷贝一百个变更记录，无 stat/scandir；此前同规模单次整目录复制约 288 ms。该数据只衡量缓存维护，不包含 Qt 绘制和源盘校验。真实窗口回调另封禁源路径 resolve/realpath/stat，验证列表及等待像素状态下的元数据更新使用内存；已解码预览按原渲染流程交接，元数据刷新不重扫序列条带。

测试中 Native 移动替代后端与缩略图读取的竞争已在 fixture 隔离；窗口退出期间的 ExifTool 健康检查缓存也在 fixture 清理，避免污染后续用例。去抖动导出的旧逐字节 XMP 断言改为检查中文内容与输出尺寸，符合成片侧车几何校正契约。


BirdStamp GUI 元数据、选择及模板组合 **136 passed**；最后刷新/标准化/接力组合 **43 passed**；播放、预览及去抖动独立组合 **71 passed**。各组有重叠，不累加为全套数量。预览夹具在构造窗口前替换实际模型入口，验证进程先加载 Torch；最后 71 项没有访问冲突或挂起。生产检测代码未改动。

### 2026-10-28 macOS 复审

追加修正：GUI 旧提交回执覆盖新版本、局部快照误清空列表字段、共享 watch 重读失败后丢失重试、相机裸键与 XMP 键不一致、读取期间指纹变化漏掉已接受编辑，以及异步改名期间切换选择漏掉列表/历史更新。新增回归先复现失败再验证修复，包含临时 SQLite、中文 XMP 读回、显式清空/零值和迟到回调。

最终相关组合 **443 passed、1 skipped**；共享库全套 **983 passed、38 skipped、3 failed**。三项失败分别为 macOS Perl 加载 Windows DLL、worktree 未构建照片编辑原生组件、QLocalServer 测试监听失败，均不在本次修改路径。变更 Python 编译检查及两层 `git diff --check` 通过，运行配置未被测试修改。

根目录全套未完成：默认收集遇到两款应用同名 `test_config_paths.py` 冲突；importlib 模式又遇到既有裸模块测试导入。拆开同名文件后运行至约 62%，在 `test_video_preview.py::test_real_play_pause_seek_speed_and_switch_to_photo` 的 `QAudioOutput.setMuted()` 原生互斥锁等待处持续停住，终止该测试进程；被拆出的配置测试单独通过。另有两项 Viewer 缓存首屏测试因既有标签配置同步 `stat` 路径失败，未用桩屏蔽该问题。本记录不是全套通过或 Windows 64 位/打包验证。

### 2026-12-12 macOS 批量读取与缩略图

在 M2 Max、macOS 15.4.1、Python 3.13.12、离屏 Qt 下与 `app_common` 的 `d617b8c` 交替运行 5 轮，取耗时中位数。每轮使用新的临时应用缓存，未清空操作系统文件缓存。重复读取每轮运行 3 次。浏览器的测试从启动 `MetadataLoader.run()` 计到全部记录返回，包含首屏缓存读取，不含界面绘制。

| 测量范围 | 修改前 | 修改后 |
| --- | ---: | ---: |
| 600 个 JPEG 路径，首次读取报告字段和 XMP | 1370.9 ms | 631.8 ms |
| 同一批再次读取，核验指纹和待同步编辑 | 1149.3 ms | 283.2 ms |
| 新建面板的元数据内存缓存后重读 | 1253.5 ms | 406.6 ms |
| 5000 个路径，GUI 首次提交缩略图计划 | 32.2 ms | 1.0 ms |
| 600 次视口缩略图内存命中 | 94.7 ms | 5.7 ms |
| 120 个 JPEG 路径，首次生成三档缩略图 | 357.5 ms | 257.8 ms |
| 同一批三档缩略图均存在 | 26.2 ms | 11.5 ms |

上表使用 12 个工作线程，其中 3 个预留给元数据。600 个路径是同一张 1600 × 1200 JPEG 的硬链接，各自带中文 XMP 和模拟报告行，SQLite 预置 2.5 万条读取别名。GUI 提交只计同步调用，后台仍需准备和执行任务。缩略图为 128、256、512 三档，计时至写队列排空。生成的 JPEG 从 480 个降至 360 个，省去了重复的临时缓存。

完整元数据接口另用 180 张 PNG 和同目录 2200 个其它文件测试。无侧车时，首次读取的目录扫描从 182 次降至 2 次，耗时从 367.7 ms 降至 109.7 ms。每张都带 XMP 时，首次读取由 73.1 ms 降至 64.8 ms，再读由 22.9 ms 降至 21.2 ms。

混合样本使用仓库中的 HIF、ARW、JPEG 各一张，每张在临时目录中扩展为 10 个路径，使用 6 个工作线程。元数据首次读取为 960.2 → 915.0 ms，再读为 27.7 → 14.8 ms。三档缩略图首次生成耗时接近（1.98 → 2.01 秒），再次命中为 6.10 → 3.08 ms。每轮核对中文标题、相机字段、侧车评分和源文件哈希。修正后 30 个路径均显示侧车的 3 星，原先 10 个 HIF 路径误用内嵌的 0 星。以上样本只用于比较相同步骤，不代表不同相机、磁盘或整库的速度。

根目录离屏全套 **5677 passed、22 skipped、64 subtests passed**。跳过项依赖 Windows、特定设备、模型或原生组件。另用临时副本写入并读回中文标题、备注和 0 星评分，核对普通 JPEG、大图、RAW、HIF 的预览升级与 8、24、60 fps 连续翻图松键行为。未在 Windows 64 位或打包环境执行。
