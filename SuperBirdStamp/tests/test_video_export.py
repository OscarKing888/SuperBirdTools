import tempfile
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import sys

from PIL import Image
import pytest

from birdstamp.export_frame_cache import build_source_frame_bucket_key, global_export_settings_from_settings
from birdstamp.gui.editor_renderer import _BirdStampRendererMixin
from birdstamp.gui.editor_core import draw_focus_box_overlay
from birdstamp.export_stage import (
    _compute_auto_bird_crop_plan,
    _recommended_auto_render_workers,
    _count_contiguous_rendered_frames,
    _partial_video_output_path,
    _run_ffmpeg_command,
    VideoFrameJob,
    VideoExportOptions,
    build_ffmpeg_command,
    build_template_signature_state,
    export_video,
    normalize_frame_size,
    render_video_frame,
    resolve_target_frame_size,
    resolve_video_render_workers,
    source_frame_signature_for_job,
)


def _build_sample_video_jobs(tmp_dir: Path, *, settings: dict[str, Any] | None = None) -> list[VideoFrameJob]:
    base_settings = {"draw_banner": False, "draw_text": False, "draw_focus": False}
    if settings:
        base_settings.update(settings)

    jobs: list[VideoFrameJob] = []
    for idx in range(2):
        source_path = tmp_dir / f"source_{idx + 1}.jpg"
        color = (idx * 40, 80, 120)
        image = Image.new("RGB", (96, 64), color)
        image.save(source_path)
        jobs.append(
            VideoFrameJob(
                path=source_path,
                settings=dict(base_settings),
                raw_metadata={"SourceFile": str(source_path)},
                metadata_context={},
                source_image=image,
            )
        )
    return jobs


def _close_video_jobs(jobs: list[VideoFrameJob]) -> None:
    for job in jobs:
        if job.source_image is not None:
            job.source_image.close()


def test_default_alias_cache_tracks_the_template_used_for_render(tmp_path):
    from birdstamp.export_stage import core

    path = tmp_path / '默认.json'
    paths = {'默认': path}
    job = VideoFrameJob(tmp_path / 'photo.jpg', {'template_name': 'default'}, {}, {})
    path.write_text('{"max_long_edge": 320, "fields":[]}', encoding='utf-8')
    state = build_template_signature_state([job], paths)
    assert list(state) == ['默认']
    before = source_frame_signature_for_job(job, template_paths=paths)
    assert source_frame_signature_for_job(job, template_signature_state=state) == before
    assert core._resolve_template_payload_for_render(job.settings, paths)['max_long_edge'] == 320
    path.write_text('{"max_long_edge": 640, "fields":[]}', encoding='utf-8')
    assert source_frame_signature_for_job(job, template_paths=paths) != before
    snapshot = VideoFrameJob(job.path, {'template_name': 'default', 'template_payload': {
        'name': 'default', 'max_long_edge': 160, 'fields': [],
    }}, {}, {})
    assert core._resolve_template_payload_for_render(snapshot.settings, paths)['max_long_edge'] == 160
    mixed_state = build_template_signature_state([snapshot, job], paths)
    for frame in (snapshot, job):
        assert (source_frame_signature_for_job(frame, template_paths=paths)
                == source_frame_signature_for_job(frame, template_signature_state=mixed_state))


def test_global_export_settings_include_resize_limit_for_cache_key() -> None:
    base = {
        "draw_banner": False,
        "draw_text": False,
        "draw_focus": False,
        "max_long_edge": 720,
    }

    normalized = global_export_settings_from_settings(base)

    assert normalized["max_long_edge"] == 720
    assert build_source_frame_bucket_key(global_export_settings=base) != build_source_frame_bucket_key(
        global_export_settings={**base, "max_long_edge": 1080}
    )


def test_source_frame_signature_tracks_metadata_context() -> None:
    job = VideoFrameJob(
        path=Path("sample.jpg"),
        settings={"draw_banner": True, "draw_text": True, "draw_focus": False},
        raw_metadata={"XMP-dc:Title": "旧标题"},
        metadata_context={"bird": "红胁蓝尾鸲"},
    )

    original = source_frame_signature_for_job(job)
    job.raw_metadata["XMP-dc:Title"] = "新标题"
    changed_raw = source_frame_signature_for_job(job)
    job.metadata_context["bird"] = "蓝歌鸲"
    changed_context = source_frame_signature_for_job(job)

    assert original != changed_raw
    assert changed_raw != changed_context


def test_source_frame_signature_hashes_template_content_even_when_stat_is_unchanged(tmp_path: Path) -> None:
    template_path = tmp_path / "default.json"
    template_path.write_text('{"value":"A"}', encoding="utf-8")
    original_stat = template_path.stat()
    job = VideoFrameJob(
        path=tmp_path / "sample.jpg",
        settings={"template_name": "default", "draw_banner": True, "draw_text": True},
        raw_metadata={},
        metadata_context={},
    )

    original = source_frame_signature_for_job(job, template_paths={"default": template_path})
    template_path.write_text('{"value":"B"}', encoding="utf-8")
    os.utime(template_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    changed = source_frame_signature_for_job(job, template_paths={"default": template_path})

    assert template_path.stat().st_size == original_stat.st_size
    assert changed != original


def test_precomputed_template_signature_hashes_each_active_template_once(
    monkeypatch,
    tmp_path: Path,
) -> None:
    template_path = tmp_path / "default.json"
    template_path.write_text('{"value":"A"}', encoding="utf-8")
    jobs = [
        VideoFrameJob(
            path=tmp_path / f"sample-{index}.jpg",
            settings={"template_name": "default", "draw_banner": True, "draw_text": True},
            raw_metadata={},
            metadata_context={},
        )
        for index in range(3)
    ]
    original_read_bytes = Path.read_bytes
    read_count = 0

    def tracked_read_bytes(path: Path) -> bytes:
        nonlocal read_count
        if path.resolve(strict=False) == template_path.resolve(strict=False):
            read_count += 1
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", tracked_read_bytes)
    state = build_template_signature_state(jobs, {"default": template_path})
    signatures = [
        source_frame_signature_for_job(
            job,
            template_paths={"default": template_path},
            template_signature_state=state,
        )
        for job in jobs
    ]

    assert read_count == 1
    assert len(signatures) == len(jobs)
    assert len(set(signatures)) == 1


def test_photo_override_settings_exclude_global_resize_limit() -> None:
    settings = {
        "draw_banner": False,
        "draw_text": False,
        "draw_focus": False,
        "max_long_edge": 720,
        "ratio": "no_crop",
    }

    override = _BirdStampRendererMixin()._photo_override_settings_from_snapshot(settings)

    assert "max_long_edge" not in override


def test_resolve_target_frame_size_auto_rounds_to_even() -> None:
    options = VideoExportOptions(output_path=Path("out.mp4"), frame_size_mode="auto")
    assert resolve_target_frame_size(options, (1919, 1081)) == (1920, 1082)


def test_resolve_target_frame_size_custom_uses_requested_size() -> None:
    options = VideoExportOptions(
        output_path=Path("out.mp4"),
        frame_size_mode="custom",
        frame_width=1281,
        frame_height=719,
    )
    assert resolve_target_frame_size(options, (640, 480)) == (1282, 720)


def test_build_ffmpeg_command_h265_mp4_contains_expected_flags(tmp_path) -> None:
    options = VideoExportOptions(
        output_path=tmp_path / "clip.mp4",
        container="mp4",
        codec="h265",
        fps=29.97,
        preset="slow",
        crf=18,
    )
    ffmpeg_path = tmp_path / "ffmpeg"
    command = build_ffmpeg_command(ffmpeg_path, tmp_path / "frames", options)
    assert command[:4] == [str(ffmpeg_path), "-hide_banner", "-loglevel", "error"]
    assert "-framerate" in command
    assert "29.97" in command
    assert "libx265" in command
    assert "hvc1" in command
    assert "+faststart" in command
    assert str((tmp_path / "clip.mp4").resolve()) == command[-1]


def test_build_ffmpeg_command_raw_uses_rawvideo_and_avi_suffix(tmp_path) -> None:
    options = VideoExportOptions(
        output_path=tmp_path / "clip.avi",
        container="raw",
        codec="h264",
        fps=24,
        preset="slow",
        crf=18,
    )
    command = build_ffmpeg_command(Path("/tmp/ffmpeg"), tmp_path / "frames", options)
    assert "rawvideo" in command
    assert command[command.index("-pix_fmt") + 1] == "bgr24"
    assert "rgb24" not in command
    assert "libx264" not in command
    assert "libx265" not in command
    assert "+faststart" not in command
    assert str((tmp_path / "clip.avi").resolve()) == command[-1]



def test_partial_raw_video_uses_same_bgr24_codec_args(tmp_path, monkeypatch) -> None:
    import birdstamp.export_stage as export_stage
    from birdstamp.export_stage.core import _build_partial_video_from_frames

    frame_path = tmp_path / "frame_000001.png"
    Image.new("RGB", (8, 8), (255, 0, 0)).save(frame_path)
    captured: list[list[str]] = []
    monkeypatch.setattr(
        export_stage,
        "_run_ffmpeg_command",
        lambda cmd, *, cancel_event=None, cancel_message="": captured.append(cmd),
    )
    options = VideoExportOptions(output_path=tmp_path / "clip.avi", container="raw", fps=25)

    _build_partial_video_from_frames(Path("/tmp/ffmpeg"), tmp_path, options, frame_paths=[frame_path])

    assert len(captured) == 1
    command = captured[0]
    assert command[command.index("-c:v") + 1] == "rawvideo"
    assert command[command.index("-pix_fmt") + 1] == "bgr24"
    assert command[-1].endswith(".avi")


@pytest.mark.parametrize("frame_width", [64, 65])
def test_raw_avi_export_round_trips_colors_and_orientation_with_real_ffmpeg(tmp_path, frame_width) -> None:
    import subprocess

    from birdstamp.export_stage import find_ffmpeg_executable

    ffmpeg_path = find_ffmpeg_executable()
    if ffmpeg_path is None:
        pytest.skip("ffmpeg not available")

    frame_height = 48
    top_color = (252, 0, 0)
    bottom_color = (0, 0, 252)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    frame = Image.new("RGB", (frame_width, frame_height), top_color)
    frame.paste(bottom_color, (0, frame_height // 2, frame_width, frame_height))
    frame.save(frames_dir / "frame_000001.png")

    options = VideoExportOptions(output_path=tmp_path / "clip.avi", container="raw", fps=25)
    command = build_ffmpeg_command(ffmpeg_path, frames_dir, options)
    encoded = []
    _run_ffmpeg_command(command, cancel_event=None, frame_callback=encoded.append)
    assert encoded == [1]
    output_path = tmp_path / "clip.avi"
    assert output_path.is_file()

    decoded = subprocess.run(
        [
            str(ffmpeg_path),
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(output_path),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    assert len(decoded) == frame_width * frame_height * 3
    image = Image.frombytes("RGB", (frame_width, frame_height), decoded)
    assert image.getpixel((0, 0)) == top_color
    assert image.getpixel((frame_width - 1, frame_height // 2 - 1)) == top_color
    assert image.getpixel((0, frame_height - 1)) == bottom_color
    assert image.getpixel((frame_width - 1, frame_height // 2)) == bottom_color

def test_resolve_video_render_workers_honors_auto_and_manual_limits() -> None:
    assert resolve_video_render_workers(0, 0) == 1
    assert resolve_video_render_workers(3, 2) == 2
    assert resolve_video_render_workers(1, 5) == 1


def test_recommended_auto_render_workers_prefers_physical_cpu_count() -> None:
    assert _recommended_auto_render_workers(physical_cpu_count=12, logical_cpu_count=12) == 20


def test_recommended_auto_render_workers_falls_back_to_logical_cpu_count() -> None:
    assert _recommended_auto_render_workers(physical_cpu_count=None, logical_cpu_count=16) == 12


def test_auto_render_workers_respect_available_memory(monkeypatch) -> None:
    import psutil
    import birdstamp.export_stage.core as export_core

    monkeypatch.setattr(export_core, "_detect_physical_cpu_count", lambda: 32)
    monkeypatch.setattr(export_core.os, "cpu_count", lambda: 64)
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=700 * 1024 * 1024),
    )
    assert resolve_video_render_workers(0, 100, max_frame_pixels=8_000_000) == 1

    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=8 * 1024 * 1024 * 1024),
    )
    assert resolve_video_render_workers(0, 100, max_frame_pixels=8_000_000) == 8
    assert resolve_video_render_workers(0, 100) == 4


def test_auto_render_workers_are_capped_at_eight(monkeypatch) -> None:
    import psutil
    import birdstamp.export_stage.core as export_core

    monkeypatch.setattr(export_core, "_detect_physical_cpu_count", lambda: 64)
    monkeypatch.setattr(export_core.os, "cpu_count", lambda: 128)
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=128 * 1024 * 1024 * 1024),
    )

    assert resolve_video_render_workers(0, 100, max_frame_pixels=1_000_000) == 8


def test_explicit_render_workers_are_honored_with_warning(monkeypatch) -> None:
    import psutil
    import birdstamp.export_stage.core as export_core

    monkeypatch.setattr(export_core, "_detect_physical_cpu_count", lambda: 4)
    monkeypatch.setattr(export_core.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=512 * 1024 * 1024),
    )
    warnings: list[str] = []
    monkeypatch.setattr(
        export_core._log,
        "warning",
        lambda message, *args, **_kwargs: warnings.append(message % args),
    )

    assert resolve_video_render_workers(12, 20, max_frame_pixels=8_000_000) == 12
    assert any("honoring explicit setting" in message for message in warnings)
    resolved, status_suffix = export_core._resolve_video_render_worker_status(
        12,
        20,
        max_frame_pixels=8_000_000,
    )
    assert resolved == 12
    assert "显式线程数 12 超出推荐值 1" in status_suffix
    assert "实际使用 12" in status_suffix


def test_run_ffmpeg_command_does_not_deadlock_on_large_stderr() -> None:
    command = [
        sys.executable,
        "-c",
        "import sys; sys.stderr.buffer.write(b'x' * 2000000 + b'tail-marker'); sys.exit(7)",
    ]

    with pytest.raises(RuntimeError, match="tail-marker"):
        _run_ffmpeg_command(command)


def test_normalize_frame_size_letterboxes_to_target_canvas() -> None:
    image = Image.new("RGB", (400, 200), "#FF0000")
    normalized = normalize_frame_size(image, (320, 240), background_color="#000000")
    assert normalized.size == (320, 240)
    assert normalized.getpixel((0, 0)) == (0, 0, 0)
    assert normalized.getpixel((160, 120)) == (255, 0, 0)


def test_count_contiguous_rendered_frames_stops_at_gap(tmp_path) -> None:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for name in ("frame_000001.png", "frame_000002.png", "frame_000004.png"):
        (frames_dir / name).write_bytes(b"png")
    assert _count_contiguous_rendered_frames(frames_dir, 5) == 2


def test_partial_video_output_path_marks_frame_count() -> None:
    output_path = Path("/tmp/video.mp4")
    partial_path = _partial_video_output_path(output_path, 12)
    assert partial_path.name == "video__partial_000012.mp4"


def test_draw_focus_box_overlay_uses_expected_border_colors() -> None:
    image = Image.new("RGB", (100, 100), "#FFFFFF")
    draw_focus_box_overlay(image, (0.2, 0.2, 0.8, 0.8))
    assert image.getpixel((20, 20)) == (0, 0, 0)
    assert image.getpixel((21, 21)) == (46, 255, 85)
    assert image.getpixel((24, 24)) == (46, 255, 85)
    assert image.getpixel((25, 25)) == (0, 0, 0)


def test_render_video_frame_applies_crop_box_override(tmp_path) -> None:
    source_path = tmp_path / "source.jpg"
    source_image = Image.new("RGB", (100, 50), "#FF0000")
    for x in range(50, 100):
        for y in range(50):
            source_image.putpixel((x, y), (0, 0, 255))
    source_image.save(source_path)

    job = VideoFrameJob(
        path=source_path,
        settings={
            "draw_banner": False,
            "draw_text": False,
            "draw_focus": False,
            "center_mode": "custom",
            "crop_box": [0.0, 0.0, 0.5, 1.0],
        },
        raw_metadata={"SourceFile": str(source_path)},
        metadata_context={},
        source_image=source_image,
    )

    rendered = render_video_frame(job)
    try:
        assert rendered.size == (50, 50)
        assert rendered.getpixel((10, 25)) == (255, 0, 0)
    finally:
        rendered.close()
        source_image.close()


def test_render_video_frame_no_crop_ignores_crop_box_override(tmp_path) -> None:
    source_path = tmp_path / "source.jpg"
    source_image = Image.new("RGB", (100, 50), "#FF0000")
    for x in range(50, 100):
        for y in range(50):
            source_image.putpixel((x, y), (0, 0, 255))
    source_image.save(source_path)

    job = VideoFrameJob(
        path=source_path,
        settings={
            "draw_banner": False,
            "draw_text": False,
            "draw_focus": False,
            "ratio": "no_crop",
            "crop_box": [0.0, 0.0, 0.5, 1.0],
        },
        raw_metadata={"SourceFile": str(source_path)},
        metadata_context={},
        source_image=source_image,
    )

    rendered = render_video_frame(job)
    try:
        assert rendered.size == (100, 50)
        assert rendered.getpixel((10, 25)) == (255, 0, 0)
        assert rendered.getpixel((75, 25)) == (0, 0, 255)
    finally:
        rendered.close()
        source_image.close()


def test_auto_bird_crop_padding_expands_from_bird_box_center() -> None:
    source_image = Image.new("RGB", (100, 100), "#FFFFFF")

    crop_box, outer_pad = _compute_auto_bird_crop_plan(
        image=source_image,
        bird_box=(0.4, 0.3, 0.6, 0.5),
        ratio=1.0,
        inner_top=10,
        inner_bottom=10,
        inner_left=10,
        inner_right=10,
    )

    assert outer_pad == (0, 0, 0, 0)
    assert crop_box is not None
    assert tuple(round(value, 6) for value in crop_box) == (0.4, 0.3, 0.6, 0.5)


def test_export_video_reuses_preserved_temp_frames() -> None:
    import birdstamp.export_stage as export_stage

    with tempfile.TemporaryDirectory() as tmp_dir_text:
        tmp_dir = Path(tmp_dir_text)
        jobs = _build_sample_video_jobs(tmp_dir)

        options = VideoExportOptions(
            output_path=tmp_dir / "clip.mp4",
            preserve_temp_files=True,
        )

        original_find_ffmpeg = export_stage.find_ffmpeg_executable
        original_run_ffmpeg = export_stage._run_ffmpeg_command
        original_render_video_frame = export_stage.render_video_frame
        render_calls: list[str] = []

        def fake_find_ffmpeg() -> Path:
            return tmp_dir / "ffmpeg"

        def fake_run_ffmpeg(cmd: list[str], *, cancel_event=None, cancel_message: str = "") -> None:
            Path(cmd[-1]).write_bytes(b"fake-video")

        def fake_render_video_frame(job: VideoFrameJob, **_kwargs) -> Image.Image:
            render_calls.append(job.path.name)
            return job.source_image.copy() if job.source_image is not None else Image.new("RGB", (96, 64), "#000000")

        try:
            export_stage.find_ffmpeg_executable = fake_find_ffmpeg
            export_stage._run_ffmpeg_command = fake_run_ffmpeg
            export_stage.render_video_frame = fake_render_video_frame

            first_output = export_video(jobs, options)
            assert first_output == options.output_path.resolve()
            assert sorted(render_calls) == ["source_1.jpg", "source_2.jpg"]

            render_calls.clear()
            second_output = export_video(jobs, options)
            assert second_output == options.output_path.resolve()
            assert render_calls == []
        finally:
            export_stage.find_ffmpeg_executable = original_find_ffmpeg
            export_stage._run_ffmpeg_command = original_run_ffmpeg
            export_stage.render_video_frame = original_render_video_frame
            _close_video_jobs(jobs)


def test_render_cache_key_stays_same_when_only_fps_changes() -> None:
    import birdstamp.export_stage as export_stage

    with tempfile.TemporaryDirectory() as tmp_dir_text:
        tmp_dir = Path(tmp_dir_text)
        jobs = _build_sample_video_jobs(tmp_dir)
        options_24 = VideoExportOptions(
            output_path=tmp_dir / "clip.mp4",
            fps=24.0,
            preserve_temp_files=True,
        )
        options_30 = VideoExportOptions(
            output_path=tmp_dir / "clip.mp4",
            fps=30.0,
            preserve_temp_files=True,
        )

        try:
            first_cache_key = export_stage._render_cache_key(jobs, options_24)
            second_cache_key = export_stage._render_cache_key(jobs, options_30)
            assert first_cache_key == second_cache_key
        finally:
            _close_video_jobs(jobs)


def test_export_video_uses_new_cache_dir_when_draw_focus_changes() -> None:
    import birdstamp.export_stage as export_stage

    with tempfile.TemporaryDirectory() as tmp_dir_text:
        tmp_dir = Path(tmp_dir_text)
        jobs = _build_sample_video_jobs(tmp_dir)
        options = VideoExportOptions(
            output_path=tmp_dir / "clip.mp4",
            preserve_temp_files=True,
        )

        original_find_ffmpeg = export_stage.find_ffmpeg_executable
        original_run_ffmpeg = export_stage._run_ffmpeg_command
        original_render_video_frame = export_stage.render_video_frame
        render_calls: list[str] = []

        def fake_find_ffmpeg() -> Path:
            return tmp_dir / "ffmpeg"

        def fake_run_ffmpeg(cmd: list[str], *, cancel_event=None, cancel_message: str = "") -> None:
            Path(cmd[-1]).write_bytes(b"fake-video")

        def fake_render_video_frame(job: VideoFrameJob, **_kwargs) -> Image.Image:
            render_calls.append(job.path.name)
            return job.source_image.copy() if job.source_image is not None else Image.new("RGB", (96, 64), "#000000")

        try:
            export_stage.find_ffmpeg_executable = fake_find_ffmpeg
            export_stage._run_ffmpeg_command = fake_run_ffmpeg
            export_stage.render_video_frame = fake_render_video_frame

            first_cache_key = export_stage._render_cache_key(jobs, options)
            first_work_dir = export_stage._create_video_work_dir(
                options.normalized_output_path(),
                preserve_temp_files=True,
                cache_key=first_cache_key,
            )
            export_video(jobs, options)
            assert sorted(render_calls) == ["source_1.jpg", "source_2.jpg"]

            for job in jobs:
                job.settings["draw_focus"] = True

            render_calls.clear()
            second_cache_key = export_stage._render_cache_key(jobs, options)
            second_work_dir = export_stage._create_video_work_dir(
                options.normalized_output_path(),
                preserve_temp_files=True,
                cache_key=second_cache_key,
            )
            export_video(jobs, options)
            assert first_work_dir != second_work_dir
            assert sorted(render_calls) == ["source_1.jpg", "source_2.jpg"]
        finally:
            export_stage.find_ffmpeg_executable = original_find_ffmpeg
            export_stage._run_ffmpeg_command = original_run_ffmpeg
            export_stage.render_video_frame = original_render_video_frame
            _close_video_jobs(jobs)


def test_render_cache_key_stays_same_when_crop_box_override_changes() -> None:
    import birdstamp.export_stage as export_stage

    with tempfile.TemporaryDirectory() as tmp_dir_text:
        tmp_dir = Path(tmp_dir_text)
        jobs = _build_sample_video_jobs(tmp_dir)
        options = VideoExportOptions(
            output_path=tmp_dir / "clip.mp4",
            preserve_temp_files=True,
        )
        try:
            base_key = export_stage._render_cache_key(jobs, options)
            for job in jobs:
                job.settings["crop_box"] = [0.0, 0.0, 0.8, 1.0]
            changed_key = export_stage._render_cache_key(jobs, options)
            assert changed_key == base_key
        finally:
            _close_video_jobs(jobs)


def test_export_video_rerenders_only_changed_photo_when_crop_box_changes() -> None:
    import birdstamp.export_stage as export_stage

    with tempfile.TemporaryDirectory() as tmp_dir_text:
        tmp_dir = Path(tmp_dir_text)
        jobs = _build_sample_video_jobs(tmp_dir)
        options = VideoExportOptions(
            output_path=tmp_dir / "clip.mp4",
            preserve_temp_files=True,
        )

        original_find_ffmpeg = export_stage.find_ffmpeg_executable
        original_run_ffmpeg = export_stage._run_ffmpeg_command
        original_render_video_frame = export_stage.render_video_frame
        render_calls: list[str] = []

        def fake_find_ffmpeg() -> Path:
            return tmp_dir / "ffmpeg"

        def fake_run_ffmpeg(cmd: list[str], *, cancel_event=None, cancel_message: str = "") -> None:
            Path(cmd[-1]).write_bytes(b"fake-video")

        def fake_render_video_frame(job: VideoFrameJob, **_kwargs) -> Image.Image:
            render_calls.append(job.path.name)
            return job.source_image.copy() if job.source_image is not None else Image.new("RGB", (96, 64), "#000000")

        try:
            export_stage.find_ffmpeg_executable = fake_find_ffmpeg
            export_stage._run_ffmpeg_command = fake_run_ffmpeg
            export_stage.render_video_frame = fake_render_video_frame

            export_video(jobs, options)
            assert sorted(render_calls) == ["source_1.jpg", "source_2.jpg"]

            jobs[1].settings["crop_box"] = [0.0, 0.0, 0.8, 1.0]

            render_calls.clear()
            export_video(jobs, options)
            assert render_calls == ["source_2.jpg"]
        finally:
            export_stage.find_ffmpeg_executable = original_find_ffmpeg
            export_stage._run_ffmpeg_command = original_run_ffmpeg
            export_stage.render_video_frame = original_render_video_frame
            _close_video_jobs(jobs)


def test_export_video_dirty_path_bypasses_matching_preserved_frame() -> None:
    import birdstamp.export_stage as export_stage

    with tempfile.TemporaryDirectory() as tmp_dir_text:
        tmp_dir = Path(tmp_dir_text)
        jobs = _build_sample_video_jobs(tmp_dir)
        options = VideoExportOptions(
            output_path=tmp_dir / "clip.mp4",
            preserve_temp_files=True,
        )
        original_find_ffmpeg = export_stage.find_ffmpeg_executable
        original_run_ffmpeg = export_stage._run_ffmpeg_command
        original_render_video_frame = export_stage.render_video_frame
        render_calls: list[str] = []

        def fake_find_ffmpeg() -> Path:
            return tmp_dir / "ffmpeg"

        def fake_run_ffmpeg(cmd: list[str], *, cancel_event=None, cancel_message: str = "") -> None:
            Path(cmd[-1]).write_bytes(b"fake-video")

        def fake_render_video_frame(job: VideoFrameJob, **_kwargs) -> Image.Image:
            render_calls.append(job.path.name)
            return job.source_image.copy() if job.source_image is not None else Image.new("RGB", (96, 64))

        try:
            export_stage.find_ffmpeg_executable = fake_find_ffmpeg
            export_stage._run_ffmpeg_command = fake_run_ffmpeg
            export_stage.render_video_frame = fake_render_video_frame
            export_video(jobs, options)
            render_calls.clear()

            dirty_key = str(jobs[1].path.resolve(strict=False)).casefold()
            export_video(jobs, options, dirty_path_keys={dirty_key})

            assert render_calls == ["source_2.jpg"]
        finally:
            export_stage.find_ffmpeg_executable = original_find_ffmpeg
            export_stage._run_ffmpeg_command = original_run_ffmpeg
            export_stage.render_video_frame = original_render_video_frame
            _close_video_jobs(jobs)


def test_throttled_manifest_writer_batches_and_flushes_pending_records(tmp_path, monkeypatch) -> None:
    from birdstamp import export_frame_cache

    writes: list[dict] = []
    monkeypatch.setattr(export_frame_cache, "write_frame_manifest", lambda plan, manifest, *, metadata: writes.append(dict(metadata)))
    now = [0.0]
    writer = export_frame_cache.ThrottledFrameManifestWriter(
        object(), {}, metadata_factory=lambda: {"total": 100}, min_interval_s=1.0, max_pending=32, clock=lambda: now[0]
    )
    for _ in range(31):
        writer.record_written()
    assert writes == []
    writer.record_written()  # 32nd frame reaches the batch size
    assert len(writes) == 1
    for _ in range(5):
        writer.record_written()
    now[0] = 1.5  # time budget elapsed
    writer.record_written()
    assert len(writes) == 2
    writer.record_written()
    writer.flush()  # cancel / failure / completion path persists the tail
    assert len(writes) == 3
    writer.flush()  # nothing pending: no extra rewrite
    assert len(writes) == 3
