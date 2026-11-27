# SuperBirdTools

单仓多应用结构：

- `app_common/`：共享通用库，作为 git submodule 维护。
- `SuperViewer/`：SuperViewer 模块，保留自身配置、图标、脚本与打包 spec。
- `SuperBirdStamp/`：SuperBirdStamp 模块，保留自身包代码、模型、资源、脚本与打包 spec。

## 开发文档导航

- [项目行为与验证约束（AGENTS）](AGENTS.md)
- [2026-09-07 审查、修复与后续建议](docs/REVIEW_2026-09-07.md)
- [SuperViewer 架构与功能定位](SuperViewer/docs/ARCHITECTURE.md)
- [SuperBirdStamp 架构与功能定位](SuperBirdStamp/docs/ARCHITECTURE.md)
- [SuperViewer 批量 RGB 降噪、模型预下载与离线打包](docs/image_denoise.md)
- [Camera RAW、调色、非破坏参数与原生构建](docs/photo_edit.md)
- [鸟清晰度检测：算法、阈值、存储与模型](docs/bird_sharpness.md)
- [鸟清晰度检测与 SuperPicky 锐度算法对比](docs/bird_sharpness_vs_superpicky.md)

## 鸟识别模型与 SuperPicky

SuperViewer 的「鸟清晰度检测」「查看清晰度计算过程」和「显示鸟体」会用到下面的模型。模型权重都不入 git；GitHub 发布包从 Ultralytics 官方资源下载并打包 `yolo11l-seg.pt`、`sam2.1_b.pt` 和基础 `yolo11n.pt`，另带 NAFNet 降噪模型。鸟眼模型仍在运行时读取已安装的 [SuperPicky（慧眼选鸟）](https://github.com/jamesphotography/SuperPicky) 文件，不随本仓库分发。

| 用途 | 模型文件 | 来源 | 缺失时 |
| --- | --- | --- | --- |
| 鸟体识别（首选，给出每只鸟的像素轮廓） | `yolo11l-seg.pt`（或 `yolo11m/s/n-seg.pt`） | Ultralytics 官方资源，GitHub 发布包自带；也可复用 SuperPicky | 改用下面的检测模型，只有鸟框 |
| 鸟体识别（备用，只有鸟框） | `yolo11n.pt`（或 `yolo11s.pt`、`yolov8n.pt`） | `python init_dev.py` 下载到 `SuperBirdStamp/models`，打包版 Viewer 自带 | 两种识别模型都没有时无法检测 |
| 鸟眼、鸟喙定位 | `cub200_keypoint_resnet50_slim.pth` | SuperPicky 安装包 | 按整只鸟测量，准确度明显下降 |

SuperPicky 的鸟眼模型：

- **怎么用**：在 [bird_sharpness/models.py](bird_sharpness/models.py) 中按 SuperPicky 的 `PartLocalizer`（ResNet50 加坐标、可见度输出头）重建网络，再加载同一份权重，输入 416 px。
- **用途**：得到左眼、右眼、鸟喙的位置与可见度。眼可见（≥ 0.5）时只测眼周头部区域的清晰度；看不到眼判「无鸟眼」，分数上限 299。
- **兼容性**：只调用模型，不调用 SuperPicky 程序。清晰度采用 0–1000 刻度，单独写入 `XMP-superpicky:bird_sharpness_*`；SuperPicky/report 锐度保留在 `XMP-photoshop:City` / `adj_sharpness`，两者互不覆盖。

模型查找顺序：

1. 环境变量 `SUPERBIRD_SHARPNESS_MODEL_DIR`；
2. 用户模型目录（在「设置 → 用户选项 → 鸟清晰度」里下载的模型）；
3. 打包程序自带的 `models` 目录；
4. 仓库的 `SuperViewer/models`、`SuperBirdStamp/models`；
5. 已安装的 SuperPicky：
   - macOS：`/Applications/SuperPicky.app/Contents/Resources/models`、`~/Applications/SuperPicky.app/...`；
   - Windows：`%ProgramFiles%\SuperPicky`、`%LOCALAPPDATA%\SuperPicky` 下的 `_internal\models` 或 `models`；
6. 与本仓库同级的 SuperPicky 源码目录 `SuperPicky/models`。

GitHub 发布版 SuperViewer 自带鸟体分割与 SAM 精细分割模型；鸟眼定位仍需安装 SuperPicky，或把 `cub200_keypoint_resnet50_slim.pth` 放进 `SuperViewer/models`。缺少鸟眼模型时按整只鸟测量，检测进度窗口会提示。SuperPicky 自带的其他模型（飞行判断 `superFlier_efficientnet.pth`、鸟种识别 `model20240824.pth`、美学评分 `cfanet_iaa_ava_res50`）目前没有使用。细节见 [鸟清晰度检测](docs/bird_sharpness.md#模型)；两者清晰度算法的区别与实测对比见 [与 SuperPicky 锐度算法对比](docs/bird_sharpness_vs_superpicky.md)。

## 目录原则

- 每个 app 只维护自己独有的资源与构建脚本。
- `app_common` 在仓库根目录平级共享，两个 app 都通过入口文件和 PyInstaller `pathex` 引用它。
- 后续新增第 3 个 app 时，直接新增一个顶层 app 目录，并复用相同模式即可。

## 开发运行

前提：

- Python `>= 3.10`
- 先安装各 app 自己的依赖，或统一建一个包含两个 app 依赖的虚拟环境
- 首次 clone 后先初始化 `app_common` 子模块

先初始化子模块：

```bash
git submodule update --init --recursive
```

初始化共享开发环境：

```bash
python init_dev.py
```

初始化完成后，日常运行、测试和打包都应使用仓库根目录的共享 `.venv`，不要改用全局 Python。

预下载全部模型到 workspace（`SuperViewer/models`，不入 git），之后 build、打包和本机检测都不再联网下载：鸟清晰度可选的 43 个 YOLO / SAM 模型（约 3.45 GB）和 NAFNet 降噪模型，每个文件按大小与 SHA-256 校验，已校验的跳过，断线自动续传。

```bash
./download_models.sh                 # macOS / Linux；Windows：download_models.bat
./download_models.sh yolo11x-seg.pt sam2.1_b.pt   # 只下载这些
./download_models.sh --dry-run       # 只看计划；--check-only 离线校验；--list 列出全部
```

GitHub 发布安装包带 `yolo11n.pt`、NAFNet 降噪模型、`yolo11l-seg.pt` 与 `sam2.1_b.pt`。CI 在构建前下载并校验，build 使用 workspace 里已校验的文件；`build_all_no_zip.sh` 也打包这四个模型（见「打包入口」），其余模型可在设置里按需下载。

从仓库根目录启动 GUI：

```bash
./run.sh
```

Windows：

```bat
run.bat
```

如果只想直接运行某个 app，也可以从仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe -m SuperViewer
.\.venv\Scripts\python.exe -m SuperBirdStamp
```

macOS：

```bash
./.venv/bin/python3 -m SuperViewer
./.venv/bin/python3 -m SuperBirdStamp
```

从根目录手动运行完整测试（应用启动和 `run.sh` / `run.bat` 都不会触发测试）：

```powershell
.\run_tests.bat
```

macOS / Linux 用 `./run_tests.sh`。脚本使用仓库 `.venv`（在 worktree 中自动使用主 checkout 的 `.venv`，也可用 `PYTHON_EXE` 指定），其余参数原样传给 pytest，例如 `./run_tests.sh SuperViewer/tests -k tag`。

GUI 测试默认以 Qt `offscreen` 运行，不在桌面弹出窗口：根目录 [conftest.py](conftest.py) 在导入任何测试前设置 `QT_QPA_PLATFORM=offscreen`，直接运行 `python -m pytest` 同样生效。需要观察真实窗口调试时加 `--show-windows`（或设置 `SUPERBIRD_TEST_SHOW_WINDOWS=1`）；显式设置的 `QT_QPA_PLATFORM` 优先。

`pytest.ini` 会加入根目录与 `SuperBirdStamp` 包路径，无需临时改用全局解释器。

如果只想直接运行入口脚本：

```powershell
.\.venv\Scripts\python.exe SuperViewer\entry.py
.\.venv\Scripts\python.exe SuperBirdStamp\entry.py
```

## 打包入口

推荐的全量打包入口：

首次构建需要 [照片编辑原生依赖](docs/photo_edit.md#源码构建与上游更新)：Rust 1.95.0、平台 C/C++ 工具与 `maturin==1.9.6`。根目录 `init_dev.py` 安装 Python 构建依赖；已有环境可用 `.venv/bin/python3 -m pip install -r build_tools/requirements-photo-edit.txt` 补齐（Windows 使用 `.venv\Scripts\python.exe`），并通过 rustup 安装固定 Rust 工具链。

macOS：

```bash
bash build_all.sh
```

Windows：

```bat
build_all.bat
```

Windows CUDA 版使用独立入口：

```bat
build_all_cuda.bat
build_all_cuda.bat --apps-only
build_all_cuda.bat --check-only
```

`build_all_cuda.bat` 在共享 `.venv` 中按需安装固定的 `torch==2.10.0+cu128`、
`torchvision==0.25.0+cu128`，对应 [PyTorch 官方 CUDA 12.8 安装源](https://pytorch.org/get-started/previous-versions/#v2100)。
这会将该环境的 CPU Torch 切换为 CUDA Torch；重复运行时已匹配的版本不会重新安装。
先验证 Torch/torchvision 原生算子，再调用 `build_all.bat --clean`，支持其模型选择等参数。
`--check-only` 只检查当前环境，不安装依赖、不清理或构建。构建机无可用 GPU 时仍可打包 CUDA
运行库，但会明确提示未验证 GPU 推理；有 GPU 时同时验证 CUDA 算子，失败则停止。
运行 CUDA 加速仍需接收方具备兼容的 NVIDIA GPU 和驱动。

CUDA 入口默认输出 `dist/cuda/SuperBirdTools`、
`dist/cuda/SuperBirdUpdater` 和 `dist/cuda/updates`，缓存为 `build/cuda`；
可用 `SUPERBIRDTOOLS_DIST_ROOT` / `SUPERBIRDTOOLS_BUILD_ROOT` 覆盖。
普通 `build_all.bat` 继续输出根目录 `dist/`，其 `--clean` 会清空整个 `dist/`，包括其中的 CUDA 产物。
CUDA 入口为本地完整包启用 ZIP64 大包输出（`SUPERBIRDTOOLS_ALLOW_LARGE_PACKAGE=1`），
允许超过 2 GiB；CI 的 `package_release.py` 和发布校验仍保留 GitHub 单附件大小限制。

Windows 完整 ZIP 按 **成品中实际的 Torch DLL** 命名，与构建机是否有 GPU 无关：
`SuperBirdTools-<版本>-windows-x86_64-cpu.zip` 或
`SuperBirdTools-<版本>-windows-x86_64-cuda.zip`，ZIP 内顶层目录同名。
普通构建入口使用 CUDA 环境时也会正确标为 `-cuda`；macOS 命名及更新分卷协议保持原样。
本地完整构建和 CI 的 `package_release.py` 共用这套规则，发布校验支持 Windows CPU/CUDA
任一种或同时提供两种，且仍要求 macOS 包。

本地只需验证应用时，可跳过更新清单、更新分卷和完整安装 ZIP：

```bash
bash build_all.sh --apps-only
```

macOS 也可直接使用免 ZIP 入口，支持传入 `--clean` 等原有参数。它在原有 `yolo11n.pt` 和 NAFNet 基础模型之外，仅额外打包 `yolo11l-seg.pt` 与 `sam2.1_b.pt`（约 218 MB）；模型须先下载到 workspace，build 前会逐个校验大小与 SHA-256，缺失或损坏时直接停止、不会联网下载：

```bash
./download_models.sh yolo11l-seg.pt sam2.1_b.pt  # 首次准备这两个额外模型
bash build_all_no_zip.sh
```

`build_all.sh` 和 Windows 的 `build_all.bat` 均支持 `--bundle-models yolo11l-seg.pt,sam2.1_b.pt` 指定额外模型，也可以用 `--bundle-all-models` 打包全部模型（如 `download_models.bat` 后 `build_all.bat --apps-only --bundle-all-models`）；GitHub 发布构建显式使用 `--bundle-models yolo11l-seg.pt,sam2.1_b.pt`，安装包和更新分卷均包含这两个模型以及基础 `yolo11n.pt` 与降噪模型；Windows 本地构建默认也带这两个额外模型，macOS 未传模型参数时仅包含基础模型。

```bat
build_all.bat --apps-only
```

`--apps-only` 仍构建 Viewer、BirdStamp 和更新器，macOS 默认仍做 hardlink 去重；
可与 `--clean` 组合。macOS 此模式也会关闭 `BIRDSTAMP_CREATE_ZIP` 的单应用 ZIP。
已有发布制品和安装清单不会刷新，不能把它们当作本次应用构建的发布包。
不加此参数时仍生成完整发布制品，CI 保持 `--clean` 全量发布流程。

macOS 全量构建统一选择并向两个子脚本传递 Python 解释器；默认优先根目录 `.venv`，
可通过 `PYTHON_BIN` 显式覆盖。BirdStamp 单独构建也优先根目录 `.venv`，仅在其不存在时
回退到 app 自己的 `.venv`，避免分析依赖和自动安装依赖时使用不同环境。
`lap` 已列入 BirdStamp requirements，供 Ultralytics 跟踪模块及打包收集使用。

同机重复构建默认保留 PyInstaller 缓存：macOS 使用 `build/SuperViewer_mac` 和
`build/BirdStamp_mac`，Windows 使用 `build/merged_win`，复用未失效的
Analysis/PYZ/EXE 及原生库处理缓存。升级 Python 或依赖、修改 spec/hooks、增删模块、
切换 CPU/CUDA 环境、缓存异常或准备正式发布时，使用全量清理：

```bash
bash build_all.sh --clean
```

```bat
build_all.bat --clean
```

日志中的 `Processing standard module hook` 是依赖分析钩子，不是重新编译
Python 标准库或 Torch/Qt 的 C/C++ 代码。PyInstaller 会分析导入关系、生成 Python
字节码归档、收集已经安装的原生库，并在 macOS 上处理库路径与代码签名。

Windows 模型校验显示“需下载 0 个”后会直接结束校验，继续 PyInstaller 打包；
`Starting PyInstaller` 标记这个阶段切换。启动脚本
[`sitecustomize.py`](build_tools/pyinstaller_bootstrap/sitecustomize.py) 让 Python
使用 `platform` 自带的本地 Windows API、注册表和环境变量回退，避免 Python 3.12+
因 WMI 无响应而在 PyInstaller 第一条日志之前卡住。该设置随构建入口的 `PYTHONPATH`
传给隔离工作进程。Windows spec 同时排除可选的 `_wmi` 模块，并在程序启动时运行
同一 bootstrap：使用本地系统信息回退，并在 Qt/Torch/NumPy 导入前预加载系统 MSVC
运行库，保证普通启动和模型诊断的 DLL 加载顺序一致。无需更改系统 WMI 服务或
虚拟环境中的库文件。

增量缓存以整个 PyInstaller 构建阶段为单位；修改任一已收集的 Python 文件后，
所属 app 的 Analysis 仍可能完整重跑，不能保证只处理改动的业务代码。
Windows 的 COLLECT 阶段及 macOS BUNDLE 阶段每次都会重新收集；
macOS 三个应用直接由 EXE 和资源生成 BUNDLE，不再创建随后删除的中间 COLLECT 目录，
所以增量模式主要节省模块图分析、动态库扫描及未变更原生库的处理时间。
命中缓存时日志仍有 `checking Analysis/PYZ/PKG/EXE`，但不应再次出现相应的
`Building ...`；如失效，前面的 `Building because ...` 会说明原因。
不要在日常构建前手工删除 `build/` 或添加 `--clean`。两个平台的 CI 发布构建
仍使用 `--clean`。Windows merged spec 会隔离两个 app 的 Analysis/PYZ 工作目录，
避免它们因覆盖同一个 `base_library.zip` 而互相使缓存失效。构建前请关闭正在
运行的 `dist` 版本及其子进程，否则 Windows 会阻止 COLLECT 重新生成产物目录。

如果只想单独打包某个 app，可直接使用模块目录内的实际脚本：

macOS：

```bash
bash SuperViewer/scripts_dev/build_mac.sh
bash SuperBirdStamp/scripts_dev/build_mac.sh
```

macOS 两个应用均携带完整的 `app_common/exif_io/exiftools_mac`（入口脚本和同版本
`lib/`），接收方无需安装 Homebrew 或 ExifTool。三份 macOS spec 在收集前使用
[`build_tools/macos_exiftool.py`](build_tools/macos_exiftool.py) 检查入口执行权限、库文件、
版本一致性，并用系统 `/usr/bin/perl` 验证；缺失或损坏时立即终止构建。构建脚本还会
检查实际 `.app` 内的副本，在临时用户目录、精简 PATH、清除 Perl/ExifTool 环境覆盖的
条件下运行包内 `--check-exiftool`，验证中文 XMP 读写和实际图片导出，失败即停止。
这些检查不打开主窗口，也不读取用户工作区。复制后的包可用同一门禁重新验证：

```bash
.venv/bin/python3 build_tools/macos_exiftool.py --app dist/SuperViewer.app
.venv/bin/python3 build_tools/macos_exiftool.py --app dist/SuperBirdStamp.app
```

Windows：

```bat
SuperViewer\\scripts_dev\\build_win.bat
SuperBirdStamp\\build_win.bat
```

## 输出布局

- 单独 build 和全量 build 都默认输出到仓库根 `dist/`
- macOS 应用构建结果位于 `dist/`：
  - `SuperViewer.app`
  - `SuperBirdStamp.app`
  - `SuperBirdUpdater.app`
- 默认全量 build 另生成 `dist/updates/` 发布制品及安装清单；`--apps-only` 跳过此步骤
- Windows 单独 build 仍输出 `dist/SuperViewer/`、`dist/SuperBirdStamp/`
- Windows 全量构建把 `SuperViewer.exe` 和 `SuperBirdStamp.exe` 放在 `dist/SuperBirdTools/`，两个 EXE 直接加载同级的 `_internal/`。独立更新器位于 `dist/SuperBirdUpdater/`。

## 应用名称、版本与 About 配置

根目录 [app_metadata.json](app_metadata.json) 保存两应用共用的版本前缀 `version`（如 `1.2`）和 `build_number`；完整显示版本固定为 `主版本.次版本.HEAD前8位`，例如 `1.2.a1b2c3d4`。前两段通过 `bump-version` 传入，第三段不能手填。`apps` 下分别配置 `product_name`（短名称）和 `subtitle`（副标题）。`window_title` 支持 `{app_name}`、`{product_name}`、`{subtitle}`、`{version}`、`{author}`，也可在某个 app 内覆盖。

[app_identity.py](app_identity.py) 供 About、主窗口、Qt 应用信息和打包共用。源码启动从 Git HEAD 生成完整版本；构建工具 [set_build_version.py](build_tools/set_build_version.py) 将完整版本写入 `build/version/app_metadata.json`，所有 spec 收集这份生成配置，打包后无需 Git。生成文件不提交，源码配置不会因为 build 变脏；相同内容不重复写入，以保留增量缓存。直接运行 spec 也会自动生成配置。

```bash
# 只查看实际版本
.venv/bin/python3 build_tools/set_build_version.py --check-only
# 生成构建配置，不改源码版本前缀
.venv/bin/python3 build_tools/set_build_version.py --build-number 2
```

Windows 使用 `.venv\Scripts\python.exe` 执行同一脚本。macOS `CFBundleShortVersionString` 使用 `主版本.次版本.0`，Windows 固定数字资源使用 `主版本.次版本.0.0`；完整 hash 版本用于应用显示、EXE 字符串资源、Tag 和安装包名。[Apple 数字版本格式](https://developer.apple.com/documentation/bundleresources/information-property-list/cfbundleshortversionstring)和 [Windows 数字版本资源](https://learn.microsoft.com/en-us/windows/win32/api/verrsrc/ns-verrsrc-vs_fixedfileinfo)不接受 hash 字母。`build_number` 继续作为 macOS 构建号；CI 使用运行编号。不要再修改两个包的 `__version__` 或 spec 中的版本常量。

两个应用各自的 [Viewer about.cfg](SuperViewer/about.cfg) 和 [BirdStamp about.cfg](SuperBirdStamp/about.cfg) 继续配置作者、链接、二维码图片。`app_name` / `version` 保留占位符，实际值取自统一配置。`images` 中的 `path` 相对于该配置文件，`size` 指显示长边，`label` 是说明，`url` 是点击链接；`images: []` 隐藏图片。二维码按窗口宽度换行，超出屏幕高度时滚动。BirdStamp 兼容用户配置目录中的 `about.cfg` 覆盖，省略图片字段时继承内置图片。完整规则见 [共享 About 文档](app_common/about_dialog/README.md)。

只读检查可直接运行，生成截图不需要打开或修改工作区：

```bash
.venv/bin/python3 SuperViewer/entry.py --check-about --output-dir /tmp/about-check
.venv/bin/python3 SuperBirdStamp/entry.py --check-about --output-dir /tmp/about-check
```

打包后的可执行文件也接受同样的 `--check-about` 参数；Windows 将输出路径替换为本机目录。

## GitHub Actions 自动构建

`.github/workflows/build-release.yml` 在下载和校验上述四个模型后，每次都以 `--clean --apps-only --bundle-models yolo11l-seg.pt,sam2.1_b.pt` 构建 Windows x86_64 和 macOS arm64 三应用套件，入口如下：

- push 到 `main` 或向 `main` 提交 Pull Request 时自动构建（只改 Markdown、`docs/`、`ai_rules/`、`.cursor/` 时跳过）。版本前两段取 `app_metadata.json`，第三段取实际 HEAD 前 8 位（PR 为 GitHub 生成的合并提交），结果保留为 14 天的 Actions artifacts，不发布 Release。同一分支或 PR 的新提交会取消尚未完成的旧构建。
- 在 GitHub Actions 页面手动运行时，可输入前两段版本号（例如 `1.2`），留空则取 `app_metadata.json`；第三段取所选 ref 的实际 HEAD 前 8 位，同样只生成 Actions artifacts。手动运行即使选择 Tag，也不发布 Release。
- 推送 `v*` tag（例如 `v1.2.a1b2c3d4`）时，先测试并校验版本规则，再构建并生成更新清单、增量分卷、完整安装包和 `SHA256SUMS.txt`；附件校验及上传全部成功后发布 GitHub Release。Tag 构建不会被取消。`bump-version` 同时推送 `main` 和 Tag 时，`main` 那次运行发现 HEAD 已有 `v*` Tag 会跳过构建，只由 Tag 构建产出该提交。

完成本轮提交并合入 `main` 后，在检出 `main` 的仓库根运行版本工具：

```bash
./bump-version.sh 1.2
```

```bat
:: Windows
bump-version.bat 1.2
```

[build_tools/bump_version.py](build_tools/bump_version.py) 先校验前两段版本号和仓库状态，再只更新 `app_metadata.json` 的前缀（`build_number` 默认保持当前值，可用 `--build-number N` 指定）。入口脚本随后直接用 Git 命令：

1. 有配置变化时，`git commit --only` 仅提交 `app_metadata.json`（`Bump version to 1.2`），保留其他暂存内容和本地运行态修改；
2. **提交完成后**读取 HEAD 的前 8 位，在该提交上创建附注 Tag `v1.2.<hash>`；避免把提交自身的 hash 写回提交内容造成循环；
3. `git -C app_common push origin main`：CI 必须能下载主仓库引用的子模块提交；
4. `git push --atomic origin main v1.2.<hash>`：`main` 与本次 Tag 要么一起推送成功，要么远端都不变。

推送要求当前 checkout 在 `main`，`app_common` 的 gitlink 提交必须已在子模块的 `main` 上。源码版本配置有未提交修改或前两段低于已提交版本时，修改文件前停止。提交失败保留文件修改；Tag 失败保留版本提交，修复后用相同前两段重跑即可补建。已有 Tag 不覆盖；在同一个 HEAD 重跑会复用相同的附注 Tag，不重复提交。如果已有新代码提交（包括合入 `origin/main` 后产生的合并提交），同一个 `1.2` 会生成新的 hash Tag，旧 Tag 保留但不批量推送。

- `--no-push`：只在本地提交和打 Tag，之后不带该参数重跑即可推送；也可在功能分支上使用。
- `--no-tag`：提交并推送 `main`，不创建或推送 Tag（只触发 `main` 的 CI 构建，不发布 Release）。
- `--no-commit`：只更新 `app_metadata.json` 的版本前缀。直接运行 `build_tools/bump_version.py` 也只支持此模式。

Tag 必须是 `v主版本.次版本.8位小写hash`，hash 必须等于 Tag 所指 commit 的前 8 位，前两段也必须与该提交的源码配置一致。旧数字三段版本、预发布后缀、错误 hash 都会在 CI 校验时被拒绝。更新器用 `release_version` 显示完整版本，同时保留旧清单的短 commit `version` 字段，兼容已发布更新器；更新顺序仍按主线 first-parent 提交数判断，不能对 hash 排大小。

本地 `build_all.sh` / `build_all.bat` 和单应用 spec 均自动生成当前 commit 版本。CI 通过 `SUPERBIRDTOOLS_BUILD_VERSION` 和 `SUPERBIRDTOOLS_BUILD_NUMBER` 传递统一版本与构建号，两个平台再次验证与各自 HEAD 一致。完整安装包名为 `SuperBirdTools-1.2.<hash>-<platform>-<arch>.zip`。CI 暂停生成与上传 `update-*.zip`、`update-*.json`，使用 `build_tools/package_release.py` 单独打包应用；Release 仅发布 Windows、macOS 两个完整 ZIP 和 `SHA256SUMS.txt`（另有 GitHub 自动提供的源码下载）。回归检查：`.venv/bin/python3 -m pytest build_tools/tests/test_bump_version.py build_tools/tests/test_set_build_version.py -q`。

进度见 [Build packages and release](https://github.com/OscarKing888/SuperBirdTools/actions/workflows/build-release.yml)，成功后的下载见 [Releases](https://github.com/OscarKing888/SuperBirdTools/releases)。也可以运行 `gh run list --workflow build-release.yml`，再运行 `gh run watch <运行ID> --exit-status`。仓库需启用 GitHub Actions；发布 job 使用工作流自带的 `GITHUB_TOKEN` 和 `contents: write` 权限，无需额外配置个人令牌。

若 checkout 报 `not our ref`，说明 `app_common` 的 gitlink 提交尚未推送到其远端；先推送子模块，再重跑失败任务。不要通过重置 gitlink 丢弃尚未发布的共享代码。

构建时只更新 `app_metadata.json`，SuperViewer、SuperBirdStamp、两者的 macOS bundle 和 Windows EXE 版本资源均读取该配置；改动只发生在 runner 的临时 checkout 中。CI 还会在打包前移除 BirdStamp 的 autosave/export-state 运行态文件，避免把本机照片路径放入发布包。

Windows 从旧双目录版首次升级时，将完整 ZIP 解压到新目录，从 `SuperBirdTools/` 启动任一主程序。旧版快捷方式须指向新的 EXE 位置。macOS 产物当前是原生 arm64。自动构建产物均未做 Windows 代码签名或 macOS Developer ID 签名/公证，首次运行时可能出现系统安全提示。

Release 已存在且本工作流的资产齐全时，会保留旧资产而不覆盖；若只存在部分资产，工作流会停止，避免新 checksum 与旧包混用。修复上传失败的草稿时，请先人工删除该草稿中本工作流生成的完整 ZIP 和 `SHA256SUMS.txt`，再重新运行；已公开版本的内容更新请使用新 Tag。当前依赖和外部模型/ffmpeg 资源尚未锁定到完整哈希，因此历史 tag 的重新构建不保证逐字节一致。

## 平台差异

- macOS：`.app` bundle 天然更偏向自包含，`build_all.sh` 采用“统一 `dist` + 构建后 hardlink 去重”的方式，减少两个 `.app` 在同一磁盘上的总占用，但不改变 bundle 自身结构
- Windows 的两个主程序使用独立的入口和同一个 PyInstaller `COLLECT`。Python、Qt、Torch、ExifTool、默认 FFmpeg 和相同的模型权重各收集一份。BirdStamp 的图标、关于页、模板和自定义资源位于 `_internal/SuperBirdStamp/`。

## 这次重组的关键点

- 不改原始两个仓库，只在 `SuperBirdTools` 中复制整理。
- 两个 app 不再各自内嵌 `app_common`，而是共享根目录 submodule。
- PyInstaller spec 已改为从各自模块目录打包，同时把仓库根加入 `pathex`。
- 每个 app 新增 `entry.py` / `__main__.py`，解决 sibling `app_common` 的导入问题。
## 自动更新

本地默认完整构建可生成独立 `SuperBirdUpdater`、短 commit 版本文件清单、并行 MD5/SHA-256 校验和文件级增量下载载荷。当前 CI/CD 暂停发布增量更新清单和分卷，新版本请下载完整 ZIP 安装；更新器代码与本地构建能力保留。

首次安装需解压整个套件，两个主应用与更新器放在同一个可写目录；下载完成后安全关闭两应用，事务安装成功后重启。配置、发布方法、命令行及恢复流程见 [更新器文档](SuperBirdUpdater/README.md)。
