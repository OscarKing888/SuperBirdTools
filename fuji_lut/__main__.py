"""python -m fuji_lut 默认打开面板；命令行模式不需要加载 Qt。"""
import argparse
from pathlib import Path
import sys

from .workflow import DEFAULT, Job, READY, ROOT, chart, run


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        from .window import launch
        return launch()

    parser = argparse.ArgumentParser(description="富士 X-M5 硬件 3D LUT 采集")
    modes = parser.add_subparsers(dest="action", required=True)
    modes.add_parser("probe", help="仅检查 USB RAW 连接")
    for action, help_text in (("selftest", "离线测试 SuperViewer 完整色表回读"),
                              ("prepare", "从未压缩 X-M5 RAF 生成色卡"),
                              ("capture", "USB 显影并提取 33³ LUT"),
                              ("finish", "由 X RAW STUDIO 返回的 JPEG 提取 33³ LUT")):
        mode = modes.add_parser(action, help=help_text)
        mode.add_argument("--output", type=Path, default=ROOT, help="采集结果父目录")
        if action != "selftest":
            mode.add_argument("--raf", type=Path, required=action == "prepare", default=READY,
                              help="未压缩模板或准备好的色卡，回读必须选本批次色卡")
        if action in ("capture", "finish"):
            mode.add_argument("--film", choices=chart.FILMS, default=DEFAULT)
            mode.add_argument("--install", action="store_true", help="校验通过后加入个人库")
        if action == "finish":
            mode.add_argument("--jpeg", type=Path, required=True)
    request = vars(parser.parse_args(args))
    request["source"] = request.pop("raf", None)
    try:
        run(Job(**request), lambda n, message: print(f"{n:3d}%  {message}", flush=True))
    except (Exception, KeyboardInterrupt) as exc:
        print(f"富士 LUT 采集未完成  {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
