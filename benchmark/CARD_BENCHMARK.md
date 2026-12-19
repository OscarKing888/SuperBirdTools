# CFexpress 存储卡实测

[测速程序](bench_card.py) 是独立的 Python 命令行工具，系统接口集中在 [card_device.py](card_device.py)。从仓库根目录使用项目的 Python 运行，无须安装测速软件。工具只操作指定外置卷上新建的临时文件，结果保存在另一块磁盘上的现有目录。

## 测试步骤

1. 保持读卡器、线缆、接口和电脑一致，避免同时拷贝文件。每张卡需至少 13 GiB 可用空间，文件系统须支持 12 GiB 单文件。每次测试会实际写入 15 GiB。
2. 用 `info` 查看外置卷的型号、容量、卷名和 `volume_id`。这是只读操作。卷标识用于降低选错盘的风险，读卡器序列号只标识读卡器。
3. 核实目标后把对应的 `volume_id` 填入 `--expect-id`。新旧卡各执行一次 `run`，新卡带上旧卡的 `--reference`。两个卷标识相同会停止测试。已有结果不会被覆盖，复测请改用新文件名。
4. 等程序退出并确认测试文件已清理，再通过系统安全推出、换卡。若断电或异常拔卡，只检查日志中打印的 `.sbt-card-…` 目录。程序不会自动清理上一次遗留的目录。

### macOS

将以下卷名和示例标识替换为实际值。新旧卡可以使用相同的挂载路径。

```sh
mkdir -p benchmark/output
.venv/bin/python3 -m benchmark.bench_card info "/Volumes/旧卡"
.venv/bin/python3 -m benchmark.bench_card run "/Volumes/旧卡" --expect-id "旧卡卷标识" --out benchmark/output/old.json

# 旧卡安全推出并插入新卡后，再执行下列命令。
.venv/bin/python3 -m benchmark.bench_card info "/Volumes/新卡"
.venv/bin/python3 -m benchmark.bench_card run "/Volumes/新卡" --expect-id "新卡卷标识" --reference benchmark/output/old.json --out benchmark/output/new.json
```

### Windows 64 位 PowerShell

将 `E:\` 改为当前卡的盘符根目录。使用系统自带的 Windows PowerShell 和 Storage 模块查询磁盘。

```powershell
New-Item -ItemType Directory -Force -Path benchmark\output | Out-Null
.\.venv\Scripts\python.exe -m benchmark.bench_card info 'E:\'
.\.venv\Scripts\python.exe -m benchmark.bench_card run 'E:\' --expect-id '旧卡卷标识' --out benchmark\output\old.json

# 换卡后重新确认盘符和卷标识。
.\.venv\Scripts\python.exe -m benchmark.bench_card info 'E:\'
.\.venv\Scripts\python.exe -m benchmark.bench_card run 'E:\' --expect-id '新卡卷标识' --reference benchmark\output\old.json --out benchmark\output\new.json
```

## 如何读结果

`run` 输出同名 JSON 原始计时与 Markdown 表格。带 `--reference` 时，表格同时列出硬件信息、两卡各轮结果、三轮中位数、差值及相对旧卡变化率。取出两张卡后仍可用 `-m benchmark.bench_card compare benchmark/output/old.json benchmark/output/new.json` 重新生成对比文本。报告可能包含本机挂载路径和设备标识，分享前注意检查。

| 项目 | 方法 |
| --- | --- |
| 顺序写入、读取 | 同一 12 GiB 文件先写后读，每 4 GiB 为一轮，每块 4 MiB，每 256 MiB 记录一段。每轮写入结束的同步计入耗时。 |
| 最慢分段 | 每轮取最慢 256 MiB 的写速，再取三轮中位数。查看瞬时低速还可检查 JSON 的 `write_segments_ns`。 |
| 多文件写入 | 每轮连续创建 32 个 32 MiB 文件，计时从创建至逐文件同步完成。用来观察保存多张照片时的波动，相机的缓冲区和写入策略会影响实拍结果。 |
| 4 KiB 随机读 | 每轮 2,048 个随机对齐位置，队列深度 1。统计每秒操作次数和含定位的读延迟。 |
| 回读校验 | 顺序文件和多文件均在计时外逐块比对。数据使用预生成的 128 MiB 伪随机池，每块写入位置编号。只覆盖本次测试文件。 |

macOS 使用 `F_NOCACHE`，随机读关闭预读，写完优先用 `F_FULLFSYNC`，文件系统不支持时回退到 `fsync` 并记录。Windows 使用页对齐缓冲区和 `FILE_FLAG_NO_BUFFERING`，写完调用 `os.fsync`。两平台均按十进制 MB/s 报告，文件大小用二进制 MiB 和 GiB。每轮 P95 为按耗时升序排列后第 ⌈0.95 × 样本数⌉ 项。延迟越低越好，吞吐与 IOPS 越高越好。

这些数值反映当前主机、文件系统、读卡器和卡共同的表现。卷标识可能随格式化改变，USB 桥也可能不提供卡片自身的序列号、固件、温度或寿命。测速和局部数据校验不能鉴定真伪或证明整卡可用容量。
