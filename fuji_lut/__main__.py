"""python -m fuji_lut 默认打开面板；命令行模式不需要加载 Qt。"""
import argparse
from pathlib import Path
import sys

from . import tags
from .models import BODIES, XM5, XT5, model_name
from .workflow import DEFAULT, Job, ROOT, chart, default_chart, run


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        from .window import launch
        return launch()

    parser = argparse.ArgumentParser(description=f"富士 {' / '.join(BODIES)} 硬件 3D LUT 采集")
    modes = parser.add_subparsers(dest="action", required=True)
    modes.add_parser("probe", help="仅检查 USB RAW 连接")
    for action, help_text in (("batch", "单次 USB 上传，批量采集全部 20 种并加入个人库"),
                              ("finish-batch", "从显影 JPEG 目录批量生成 LUT 并加入个人库"),
                              ("selftest", "离线测试 SuperViewer 完整色表回读"),
                              ("prepare", "从本机型未压缩 RAF 生成色卡"),
                              ("capture", "USB 显影并提取 33³ LUT"),
                              ("finish", "由 X RAW STUDIO 返回的 JPEG 提取 33³ LUT")):
        mode = modes.add_parser(action, help=help_text)
        mode.add_argument("--model", type=model_name, choices=BODIES, help="目标机型，批量默认 X-T5，单项默认 X-M5，指定 RAF 时自动识别")
        mode.add_argument("--output", type=Path, default=ROOT, help="采集结果父目录")
        if action != "selftest":
            mode.add_argument("--tag", type=tags.normalize, default=argparse.SUPPRESS,
                              help="采集批次 Tag，续采需使用相同名称")
            mode.add_argument("--raf", type=Path, required=action == "prepare",
                              help="未压缩模板或准备好的色卡，回读必须选本批次色卡")
        if action in ("prepare", "capture"):
            mode.add_argument("--origin", choices=tags.ORIGINS, default="other",
                              help="新制色卡的模板来源，camera 本机拍摄，web 网络样片，other 自备模板")
        if action in ("batch", "finish-batch"):
            mode.add_argument("--no-install", dest="install", action="store_false", help="仅保存，不加入个人库")
            mode.add_argument("--fresh", dest="resume", action="store_false", help="忽略旧结果，重新采集全部模式")
        if action == "finish-batch":
            mode.add_argument("--jpeg-dir", dest="jpeg", type=Path, required=True)
        if action in ("capture", "finish"):
            mode.add_argument("--film", choices=chart.FILMS, default=DEFAULT)
            mode.add_argument("--install", action="store_true", help="校验通过后加入个人库")
        if action == "finish":
            mode.add_argument("--jpeg", type=Path, required=True)
    request = vars(parser.parse_args(args))
    if "raf" in request:
        source = request.pop("raf")
        if source is None:
            default = XT5.name if request["action"] in ("batch", "finish-batch") else XM5.name
            source = default_chart(request["model"] or default)
        request["source"] = source
    try:
        run(Job(**request), lambda n, message: print(f"{n:3d}%  {message}", flush=True))
    except (Exception, KeyboardInterrupt) as exc:
        print(f"富士 LUT 采集未完成  {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
