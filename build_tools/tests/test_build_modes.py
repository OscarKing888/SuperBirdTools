"""执行真实构建入口，以轻量外部命令替身验证本地/发布流程及失败退出。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
STUB = '''\
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
stage = Path(__file__).stem
if stage == "__main__":
    spec = next(Path(arg).stem for arg in args if arg.endswith(".spec"))
    stage = "merged" if spec == "build_all_win_merged" else "SuperBirdUpdater"
elif stage == "build_stub":
    stage, *args = args
with open(os.environ["SBT_BUILD_PROBE"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"stage": stage, "args": args,
                          "bundle": os.environ.get("SUPERBIRDTOOLS_BUNDLE_MODELS")}) + "\\n")
if os.environ.get("SBT_FAIL_STAGE") == stage:
    sys.exit(73)
dist = Path(os.environ["SUPERBIRDTOOLS_DIST_ROOT"])
apps = ("SuperViewer", "SuperBirdStamp") if stage == "merged" else (stage,)
for app in apps:
    if not app.startswith("Super"):
        continue
    directory = "SuperBirdTools" if stage == "merged" else app
    executable = (dist / directory / (app + ".exe") if os.name == "nt" else
                  dist / (app + ".app") / "Contents" / "MacOS" / app)
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_text("built", encoding="utf-8")
if stage == "SuperBirdStamp" and os.environ.get("BIRDSTAMP_CREATE_ZIP") == "1":
    (dist / "SuperBirdStamp-mac.zip").write_text("zip", encoding="utf-8")
if stage == "package_release":
    assert "--local" in args and Path(args[args.index("--dist") + 1]) == dist
    (dist / "SuperBirdTools.zip").write_text("new release", encoding="utf-8")
'''


@pytest.fixture
def build_entry(tmp_path):
    repo = tmp_path / "repo with spaces"
    repo.mkdir()
    script_name = "build_all.bat" if os.name == "nt" else "build_all.sh"
    script = repo / script_name
    shutil.copy2(REPO_ROOT / script_name, script)
    for name in ("set_build_version", "download_denoise_model", "download_models", "hardlink_dedupe",
                 "package_release", "stage_windows_exiftool", "build_stub"):
        stub = repo / "build_tools" / f"{name}.py"
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(STUB, encoding="utf-8")
    module = repo / "stubs" / "PyInstaller"
    module.mkdir(parents=True)
    (module / "__init__.py").write_text("", encoding="utf-8")
    (module / "__main__.py").write_text(STUB, encoding="utf-8")
    for app in ("SuperViewer", "SuperBirdStamp"):
        child = repo / app / "scripts_dev" / "build_mac.sh"
        child.parent.mkdir(parents=True)
        child.write_text(
            f'#!/bin/bash\nexec "$PYTHON_BIN" "$SBT_BUILD_STUB" {app} "$@"\n',
            encoding="utf-8",
        )
    env = os.environ.copy()
    env.update(
        PYTHON_BIN=sys.executable, PYTHON_EXE=sys.executable,
        PYTHONPATH=str(module.parent),
        SUPERBIRDTOOLS_DIST_ROOT=str(repo / "dist"),
        SUPERBIRDTOOLS_BUILD_ROOT=str(repo / "build"),
        SBT_BUILD_PROBE=str(repo / "calls.jsonl"),
        SBT_BUILD_STUB=str(repo / "build_tools" / "build_stub.py"),
        BIRDSTAMP_CREATE_ZIP="1",
    )
    env.pop("SBT_FAIL_STAGE", None)

    def run(*args, fail="", extra_env=None):
        env["SBT_FAIL_STAGE"] = fail
        command = (["cmd", "/d", "/c", script.name] if os.name == "nt" else ["bash", str(script)])
        result = subprocess.run(command + list(args), cwd=repo, env={**env, **(extra_env or {})},
                                capture_output=True, text=True, timeout=30)
        probe = repo / "calls.jsonl"
        calls = [json.loads(line) for line in probe.read_text(encoding="utf-8").splitlines()] if probe.exists() else []
        return result, calls

    return repo, run


@pytest.mark.parametrize("apps_only", [False, True])
@pytest.mark.parametrize("clean", [False, True])
def test_build_modes_keep_apps_and_control_release_artifacts(build_entry, apps_only, clean):
    repo, run = build_entry
    dist = repo / "dist"
    (dist / "updates").mkdir(parents=True)
    (dist / "updates" / "release.zip").write_text("old release", encoding="utf-8")
    (dist / "installed-update.json").write_text("old manifest", encoding="utf-8")
    args = (["--apps-only"] if apps_only else []) + (["--clean"] if clean else [])
    result, calls = run(*args)
    assert result.returncode == 0, result.stdout + result.stderr
    for app in ("SuperViewer", "SuperBirdStamp"):
        executable = (dist / "SuperBirdTools" / f"{app}.exe" if os.name == "nt" else
                      dist / f"{app}.app" / "Contents" / "MacOS" / app)
        assert executable.read_text(encoding="utf-8") == "built"
    stages = [call["stage"] for call in calls]
    assert "SuperBirdUpdater" not in stages
    assert ("package_release" in stages) == (not apps_only)
    assert (dist / "SuperBirdTools.zip").exists() == (not apps_only)
    if not apps_only:
        assert stages[-1] == "package_release"
    if os.name != "nt":
        assert "hardlink_dedupe" in stages
        assert not (dist / "SuperBirdStamp-mac.zip").exists()
    else:
        assert stages.index("merged") < stages.index("stage_windows_exiftool")
    if clean:
        assert not (dist / "updates").exists()
        assert not (dist / "installed-update.json").exists()
    else:
        assert (dist / "updates/release.zip").read_text() == "old release"
        assert (dist / "installed-update.json").read_text() == "old manifest"
    summary = result.stdout.split("[OK] outputs:")[1]
    assert (str(dist / "SuperBirdTools.zip") in summary) == (not apps_only)
    assert "SuperBirdUpdater" not in summary


@pytest.mark.parametrize("apps_only", [False, True])
@pytest.mark.parametrize("stage", ["merged"] if os.name == "nt" else ["SuperViewer", "SuperBirdStamp"])
def test_build_failure_stops_before_release_and_success_message(build_entry, apps_only, stage):
    _, run = build_entry
    result, calls = run(*(["--apps-only"] if apps_only else []), fail=stage)
    assert result.returncode != 0
    assert calls[-1]["stage"] == stage
    assert "[OK] outputs:" not in result.stdout


def test_release_generation_failure_is_not_reported_as_success(build_entry):
    _, run = build_entry
    result, calls = run(fail="package_release")
    assert result.returncode != 0
    assert calls[-1]["stage"] == "package_release"
    assert "[OK] outputs:" not in result.stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows ExifTool staging")
@pytest.mark.parametrize("apps_only", [False, True])
def test_exiftool_failure_stops_before_release(build_entry, apps_only):
    _, run = build_entry
    result, calls = run(*(["--apps-only"] if apps_only else []), fail="stage_windows_exiftool")
    assert result.returncode != 0
    assert calls[-1]["stage"] == "stage_windows_exiftool"
    assert "[OK] outputs:" not in result.stdout


posix_only = pytest.mark.skipif(os.name == "nt", reason="build_all_no_zip.sh is the macOS entry")
# The SuperViewer PyInstaller run: its own script on macOS, the merged spec on Windows.
VIEWER_STAGE = "merged" if os.name == "nt" else "SuperViewer"


def test_bundle_all_models_verifies_first_and_reaches_the_viewer_build(build_entry):
    repo, run = build_entry
    result, calls = run("--apps-only", "--bundle-all-models")
    assert result.returncode == 0, result.stdout + result.stderr
    stages = [c["stage"] for c in calls]
    check = stages.index("download_models")
    assert calls[check]["args"] == ["--check-only", "--no-denoise"] and check < stages.index(VIEWER_STAGE)
    assert next(c for c in calls if c["stage"] == VIEWER_STAGE)["bundle"] == "all"


def test_release_builds_never_bundle_all_models(build_entry):
    repo, run = build_entry
    result, calls = run(extra_env={"SUPERBIRDTOOLS_BUNDLE_MODELS": "all"})  # inherited from the shell: ignored
    assert result.returncode == 0, result.stdout + result.stderr
    if os.name == "nt":
        names = "yolo11l-seg.pt,sam2.1_b.pt"
        check = next(c for c in calls if c["stage"] == "download_models")
        assert check["args"] == ["--check-only", "--no-denoise", names]
        assert next(c for c in calls if c["stage"] == VIEWER_STAGE)["bundle"] == names
    else:
        assert "download_models" not in [c["stage"] for c in calls]
        assert next(c for c in calls if c["stage"] == VIEWER_STAGE)["bundle"] is None


def test_missing_models_stop_the_build_before_any_app(build_entry):
    _, run = build_entry
    result, calls = run("--apps-only", "--bundle-all-models", fail="download_models")
    downloader = "download_models.bat" if os.name == "nt" else "download_models.sh"
    assert result.returncode != 0 and downloader in result.stderr
    assert [c["stage"] for c in calls][-1] == "download_models" and "[OK] outputs:" not in result.stdout


@posix_only
def test_no_zip_entry_builds_apps_with_selected_models(build_entry):
    repo, run = build_entry
    shutil.copy2(REPO_ROOT / "build_all_no_zip.sh", repo / "build_all_no_zip.sh")
    env = os.environ.copy()
    probe = repo / "calls.jsonl"
    result = subprocess.run(["bash", str(repo / "build_all_no_zip.sh")], cwd=repo, capture_output=True, text=True,
                            timeout=30, env={**env, **_entry_env(repo)})
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in probe.read_text(encoding="utf-8").splitlines()]
    stages = [c["stage"] for c in calls]
    assert "download_models" in stages and "package_release" not in stages
    assert next(c for c in calls if c["stage"] == "SuperViewer")["bundle"] == "yolo11l-seg.pt,sam2.1_b.pt"
    assert next(c for c in calls if c["stage"] == "download_models")["args"] == [
        "--check-only", "--no-denoise", "yolo11l-seg.pt,sam2.1_b.pt"]


def _entry_env(repo):
    module = repo / "stubs"
    return dict(PYTHON_BIN=sys.executable, PYTHON_EXE=sys.executable, PYTHONPATH=str(module),
                SUPERBIRDTOOLS_DIST_ROOT=str(repo / "dist"), SUPERBIRDTOOLS_BUILD_ROOT=str(repo / "build"),
                SBT_BUILD_PROBE=str(repo / "calls.jsonl"), SBT_BUILD_STUB=str(repo / "build_tools" / "build_stub.py"),
                SBT_FAIL_STAGE="")


@pytest.mark.parametrize("fail", ["", "download_models"])
@pytest.mark.parametrize("clean", [False, True])
def test_selected_models_are_verified_before_build(build_entry, fail, clean):
    _, run = build_entry
    names = "yolo11l-seg.pt,sam2.1_b.pt"
    args = ["--apps-only", "--bundle-models", names]
    if clean:
        args.append("--clean")
    result, calls = run(*args, fail=fail)
    check = next(c for c in calls if c["stage"] == "download_models")
    assert check["args"] == ["--check-only", "--no-denoise", names]
    if fail:
        assert result.returncode != 0
        assert calls[-1] == check and VIEWER_STAGE not in [c["stage"] for c in calls]
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        viewer = next(c for c in calls if c["stage"] == VIEWER_STAGE)
        assert viewer["bundle"] == names and calls.index(check) < calls.index(viewer)


@pytest.mark.parametrize("trailing", [(), ("--clean",)])
def test_bundle_models_requires_a_value(build_entry, trailing):
    _, run = build_entry
    result, calls = run("--bundle-models", *trailing)
    assert result.returncode != 0 and not calls


@pytest.mark.skipif(os.name != "nt", reason="Windows batch entry")
@pytest.mark.parametrize("mode", ["build", "check", "prepare_failure", "build_failure"])
def test_cuda_entry_checks_before_clean_and_propagates_failures(build_entry, mode):
    repo, _ = build_entry
    shutil.copy2(REPO_ROOT / "build_all_cuda.bat", repo / "build_all_cuda.bat")
    (repo / "build_tools/prepare_windows_cuda.py").write_text(STUB, encoding="utf-8")
    sentinel = repo / "dist/previous.zip"
    sentinel.parent.mkdir()
    sentinel.write_text("previous build")
    env = {**os.environ, **_entry_env(repo)}
    if mode == "prepare_failure":
        env["SBT_FAIL_STAGE"] = "prepare_windows_cuda"
    elif mode == "build_failure":
        env["SBT_FAIL_STAGE"] = "merged"
    args = ["--check-only"] if mode == "check" else ["--apps-only", "--bundle-models", "yolo11l-seg.pt,sam2.1_b.pt"]
    result = subprocess.run(["cmd", "/d", "/c", "build_all_cuda.bat", *args],
                            cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    calls = [json.loads(line) for line in (repo / "calls.jsonl").read_text().splitlines()]
    assert calls[0]["stage"] == "prepare_windows_cuda"
    assert calls[0]["args"] == ([] if mode == "check" else ["--install"])
    if mode in ("check", "prepare_failure"):
        assert len(calls) == 1 and sentinel.read_text() == "previous build"
    else:
        assert not sentinel.exists(), "CUDA builds must clean the old cache/output"
        assert next(c for c in calls if c["stage"] == "merged")["bundle"] == "yolo11l-seg.pt,sam2.1_b.pt"
        if mode == "build":
            assert (repo / "dist/SuperBirdTools/SuperViewer.exe").is_file()
            assert "package_release" not in [c["stage"] for c in calls]
    assert (result.returncode == 0) == (mode in ("build", "check")), result.stdout + result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows batch entry")
def test_cuda_entry_has_separate_default_outputs(build_entry):
    repo, _ = build_entry
    shutil.copy2(REPO_ROOT / "build_all_cuda.bat", repo / "build_all_cuda.bat")
    (repo / "build_tools/prepare_windows_cuda.py").write_text(STUB, encoding="utf-8")
    env = {**os.environ, **_entry_env(repo)}
    env.pop("SUPERBIRDTOOLS_DIST_ROOT")
    env.pop("SUPERBIRDTOOLS_BUILD_ROOT")
    sentinel = repo / "dist/cpu.zip"
    sentinel.parent.mkdir()
    sentinel.write_text("CPU package")
    result = subprocess.run(["cmd", "/d", "/c", "build_all_cuda.bat"],
                            cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sentinel.read_text() == "CPU package"
    assert (repo / "dist/cuda/SuperBirdTools.zip").is_file()
    for app in ("SuperViewer", "SuperBirdStamp"):
        assert (repo / "dist/cuda/SuperBirdTools" / f"{app}.exe").is_file()
