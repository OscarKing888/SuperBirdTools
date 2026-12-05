"""FP32 计算图的整图回退、编译开销门槛及原生像素布局回归。"""
import json
import shutil

import numpy as np
import pytest

from image_denoise import engine, mps_graph
from image_denoise.types import DenoiseCancelled


def test_graph_failure_restarts_whole_image_on_same_mps_device(tmp_path, monkeypatch):
    e = engine.DenoiseEngine("mps")
    legacy = object()
    calls = []

    class Native:
        closed = False

        def __init__(self, path, model, size):
            assert model is legacy and size == 512 and path.is_file()

        def close(self):
            self.closed = True

    path = tmp_path / "graph"
    path.touch()
    monkeypatch.setattr(engine, "MPSGraphRunner", Native)
    monkeypatch.setattr(engine, "library_path", lambda: path)

    def tiled(rgb, model, device, size, cancelled, progress):
        calls.append((model, device, size))
        if isinstance(model, Native):
            raise RuntimeError("failure after first tile")
        return rgb

    monkeypatch.setattr(e, "_run_tiled", tiled)
    rgb = np.broadcast_to(np.float32(0), (1680, 1680, 3))
    assert e._process_image(rgb, legacy, "mps", 512, None, None) is rgb
    assert e._process_image(rgb, legacy, "mps", 512, None, None) is rgb
    assert calls[0][0].closed and calls[1:] == [(legacy, "mps", 512)] * 2
    assert e._graph_disabled
    e.close()


@pytest.mark.parametrize("device,shape,size", [
    ("mps", (512, 512, 3), 512), ("mps", (415, 6000, 3), 512),
    ("mps", (2300, 2200, 3), 256), ("cpu", (2300, 2200, 3), 512),
    ("cuda", (2300, 2200, 3), 512),
])
def test_small_partial_retry_and_other_devices_keep_original_tiles(monkeypatch, device, shape, size):
    e = engine.DenoiseEngine(device)
    monkeypatch.setattr(e, "_graph_for", lambda *a: pytest.fail("unexpected compiled graph"))
    monkeypatch.setattr(e, "_run_tiled", lambda rgb, *args: rgb)
    rgb = np.broadcast_to(np.float32(0), shape)
    assert e._process_image(rgb, object(), device, size, None, None) is rgb
    e.close()


def test_cancel_does_not_restart_or_disable_the_compiled_graph(monkeypatch):
    e = engine.DenoiseEngine("mps")
    graph = object()
    monkeypatch.setattr(e, "_graph_for", lambda *a: graph)

    def cancelled(rgb, model, *args):
        assert model is graph
        raise DenoiseCancelled("cancelled")

    monkeypatch.setattr(e, "_run_tiled", cancelled)
    rgb = np.broadcast_to(np.float32(0), (2000, 1800, 3))
    with pytest.raises(DenoiseCancelled):
        e._process_image(rgb, object(), "mps", 512, None, None)
    assert not e._graph_disabled
    e.close()


def test_unavailable_graph_is_tried_only_once_per_engine(monkeypatch, tmp_path):
    binary = tmp_path / "libsuperbird_nafnet.dylib"
    binary.touch()
    attempts = []

    def unavailable(path, model, size):
        attempts.append(path)
        raise OSError("system graph unavailable")

    monkeypatch.setattr(engine, "library_path", lambda: binary)
    monkeypatch.setattr(engine, "MPSGraphRunner", unavailable)
    with engine.DenoiseEngine("mps") as denoiser:
        assert denoiser._graph_for(object(), None) is None
        assert denoiser._graph_for(object(), None) is None
    assert attempts == [binary]


def test_graph_plan_tracks_module_topology_and_references_every_weight():
    torch = pytest.importorskip("torch")
    from image_denoise.architecture import NAFNet
    from build_tools.denoise_mpsgraph import graph_plan

    with torch.device("meta"):
        model = NAFNet(width=4, middle_blk_num=1, enc_blk_nums=(1, 1), dec_blk_nums=(1, 1))
        plan = graph_plan(model)
    assert set(plan["weights"]) == set(dict(model.named_parameters()))
    assert plan["output"] == len(plan["nodes"]) - 1
    for index, node in enumerate(plan["nodes"]):
        for operand in ("x", "y", "weight", "scale", "bias"):
            if operand in node:
                assert 0 <= node[operand] < index
    assert sum(n["op"] == "gate" for n in plan["nodes"]) == 10


def test_system_graph_matches_torch_for_rgb_and_tile_edges(tmp_path):
    torch = pytest.importorskip("torch")
    path = mps_graph.library_path()
    if not path or not path.is_file() or not torch.backends.mps.is_available():
        pytest.skip("需要 Apple GPU 和已构建的 MPSGraph")
    from image_denoise.architecture import NAFNet
    from build_tools.denoise_mpsgraph import graph_plan

    with torch.random.fork_rng(), torch.inference_mode():
        torch.manual_seed(71)
        model = NAFNet(width=4, middle_blk_num=1, enc_blk_nums=(1, 1), dec_blk_nums=(1, 1)).eval()
        for name, parameter in model.named_parameters():
            if name.endswith(("beta", "gamma")):
                parameter.uniform_(-.4, .4)
        tile = torch.rand(1, 3, 48, 48)
        expected = model(tile)[0].permute(1, 2, 0).numpy()
        # 刻意传入非连续 HWC 平面，四条边也必须与模型输出一致。
        rgb = tile[0].permute(1, 2, 0).numpy()
        binary = tmp_path / path.name
        shutil.copyfile(path, binary)
        (tmp_path / "nafnet_graph.json").write_text(json.dumps(graph_plan(model)), encoding="utf-8")
        runner = mps_graph.MPSGraphRunner(binary, model, 48)
        try:
            np.testing.assert_allclose(runner.predict(rgb), expected, rtol=3e-5, atol=3e-6)
        finally:
            runner.close()
        runner.close()
        with pytest.raises(RuntimeError):
            runner.predict(rgb)
