"""为 Apple Silicon 源码环境和打包应用编译 FP32 NAFNet 计算图。"""
from __future__ import annotations

import argparse
import hashlib
import json
import operator
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile


def graph_plan(model):
    """按模型的前向调用顺序生成固定分块的算子和具名权重清单。"""
    from torch import nn
    from torch.fx import Tracer
    from image_denoise.architecture import LayerNorm2d, SimpleGate

    class TileTracer(Tracer):
        traced_func_name = "forward_padded"

        def is_leaf_module(self, module, name):
            return isinstance(module, (LayerNorm2d, SimpleGate)) or super().is_leaf_module(module, name)

    nodes = []
    weight_names = []
    refs = {}

    def emit(op, **attributes):
        nodes.append(dict(op=op, **attributes))
        return len(nodes) - 1

    names = {id(tensor): name for name, tensor in model.named_parameters()}

    def weight(tensor, *, vector=True):
        shape = (1, 1, 1, tensor.numel()) if vector else tuple(tensor.shape)
        weight_names.append(names[id(tensor)])
        return emit("weight", buffer=len(weight_names) - 1, shape=shape)

    def apply(layer, x):
        if isinstance(layer, nn.Conv2d):
            if (layer.stride[0] != layer.stride[1] or layer.padding[0] != layer.padding[1]
                    or layer.dilation != (1, 1) or layer.padding_mode != "zeros"):
                raise ValueError("NAFNet 图遇到未支持的卷积参数")
            y = emit("conv", x=x, weight=weight(layer.weight, vector=False),
                     stride=layer.stride[0], padding=layer.padding[0], groups=layer.groups)
            return emit("add", x=y, y=weight(layer.bias)) if layer.bias is not None else y
        if isinstance(layer, LayerNorm2d):
            return emit("norm", x=x, scale=weight(layer.weight), bias=weight(layer.bias), eps=layer.eps)
        if isinstance(layer, SimpleGate):
            return emit("gate", x=x)
        if isinstance(layer, nn.AdaptiveAvgPool2d) and layer.output_size in (1, (1, 1)):
            return emit("average", x=x)
        if isinstance(layer, nn.PixelShuffle):
            return emit("shuffle", x=x, factor=layer.upscale_factor)
        if isinstance(layer, nn.Identity):
            return x
        raise ValueError(f"NAFNet 图遇到未支持的层 {type(layer).__name__}")

    for node in TileTracer().trace(model).nodes:
        if node.op == "placeholder":
            index = emit("input")
        elif node.op == "get_attr":
            index = weight(model.get_parameter(node.target))
        elif node.op == "call_module":
            index = apply(model.get_submodule(node.target), refs[node.args[0]])
        elif node.op == "call_function" and node.target in (operator.add, operator.mul):
            index = emit("add" if node.target is operator.add else "multiply",
                         x=refs[node.args[0]], y=refs[node.args[1]])
        elif node.op == "output":
            return dict(schema=1, nodes=nodes, output=refs[node.args[0]], weights=weight_names)
        else:
            raise ValueError(f"NAFNet 图遇到未支持的操作 {node.op} {node.target}")
        refs[node] = index
    raise ValueError("NAFNet 计算图缺少输出")


def prepare(repo_root):
    """构建并返回桥接库和计算图的路径，其余平台使用 PyTorch。"""
    root = Path(repo_root)
    if sys.platform != "darwin":
        return None
    arch = os.environ.get("SUPERBIRDTOOLS_TARGET_ARCH") or platform.machine()
    if arch not in ("arm64", "universal2"):
        return None
    from image_denoise.mps_graph import LIBRARY_NAME
    source = root / "image_denoise" / "native" / "nafnet_graph.mm"
    output = root / "build" / "denoise_mpsgraph" / arch
    binary, plan = output / LIBRARY_NAME, output / "nafnet_graph.json"
    digest = hashlib.sha256(arch.encode())
    for path in (source, source.with_name("shadow_quantize.h"),
                 root / "image_denoise" / "architecture.py", Path(__file__)):
        digest.update(path.read_bytes())
    signature = digest.hexdigest()
    stamp = output / "source.sha256"
    if binary.is_file() and plan.is_file() and stamp.is_file() and stamp.read_text() == signature:
        return binary, plan

    import torch
    from image_denoise.architecture import NAFNet
    # 只描图形状，不读权重、不分配数百 MB 参数，也不接触 GPU。
    with torch.device("meta"):
        record = graph_plan(NAFNet().eval())
    output.mkdir(parents=True, exist_ok=True)
    architectures = ["-arch", "arm64"]
    if arch == "universal2":
        architectures.extend(["-arch", "x86_64"])
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        staging = Path(temporary)
        subprocess.run(["xcrun", "--sdk", "macosx", "clang++", "-std=c++17", "-O3", "-dynamiclib",
                        "-fobjc-arc", "-mmacosx-version-min=13.0", *architectures,
                        "-install_name", "@rpath/" + LIBRARY_NAME, "-framework", "Foundation",
                        "-framework", "Metal", "-framework", "MetalPerformanceShaders",
                        "-framework", "MetalPerformanceShadersGraph", str(source), "-o", str(staging / binary.name)],
                       check=True)
        (staging / plan.name).write_text(json.dumps(record, separators=(",", ":")), encoding="utf-8")
        (staging / stamp.name).write_text(signature, encoding="ascii")
        for artifact in (binary, plan, stamp):
            (staging / artifact.name).replace(artifact)
    return binary, plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--optional", action="store_true", help="开发机缺少 Apple 编译工具时继续使用 PyTorch")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo))
    try:
        prepare(repo)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        if not args.optional:
            raise
        print(f"NAFNet 未构建 MPSGraph，将使用 PyTorch：{exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
