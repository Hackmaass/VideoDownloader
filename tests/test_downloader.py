from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any

from fastapi.testclient import TestClient

from app.downloader import (
    DownloadManager,
    build_format_options,
    is_playlist_url,
    parse_urls,
)
from app.main import create_app
from app.models import ContainerFormat, JobStatus, QualityPreset


def test_parse_urls_normalizes_and_deduplicates() -> None:
    raw = """
    # comment line
    https://www.youtube.com/watch?v=abc123
    youtu.be/xyz789, youtube.com/watch?v=def456
    https://www.youtube.com/watch?v=abc123
    not-a-url
    "https://www.youtube.com/shorts/short1"
    """
    parsed = parse_urls(raw)
    assert parsed == [
        "https://www.youtube.com/watch?v=abc123",
        "https://youtu.be/xyz789",
        "https://youtube.com/watch?v=def456",
        "https://www.youtube.com/shorts/short1",
    ]


def test_is_playlist_url() -> None:
    assert is_playlist_url("https://www.youtube.com/playlist?list=PL123") is True
    assert is_playlist_url("https://www.youtube.com/@SomeChannel/videos") is True
    assert is_playlist_url("https://www.youtube.com/watch?v=abc&list=PL123") is False
    assert is_playlist_url("https://youtu.be/abc") is False


def test_build_format_options() -> None:
    best_mp4 = build_format_options(QualityPreset.best, ContainerFormat.mp4)
    assert best_mp4["format"] == "bestvideo+bestaudio/best"
    assert best_mp4["merge_output_format"] == "mp4"

    hd_mkv = build_format_options(QualityPreset.q1080, ContainerFormat.mkv)
    assert hd_mkv["format"] == "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
    assert hd_mkv["merge_output_format"] == "mkv"

    auto_best = build_format_options(QualityPreset.best, ContainerFormat.auto)
    assert "merge_output_format" not in auto_best

    mp3 = build_format_options(QualityPreset.audio_mp3, ContainerFormat.mp4)
    assert mp3["format"] == "bestaudio/best"
    assert mp3["postprocessors"][0]["preferredcodec"] == "mp3"


class _FakeYoutubeDL:
    def __init__(self, opts: dict[str, Any], gate: threading.Event | None = None, active_counter: list[int] | None = None) -> None:
        self.opts = opts
        self.gate = gate
        self.active_counter = active_counter

    def __enter__(self) -> _FakeYoutubeDL:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
        if self.opts.get("extract_flat") == "in_playlist":
            return {
                "entries": [
                    {"id": "v1", "title": "Playlist One", "duration": 60},
                    {"id": "v2", "title": "Playlist Two", "duration": 120},
                ]
            }

        if not download:
            return {
                "id": url.rsplit("=", 1)[-1],
                "title": f"Title for {url}",
                "uploader": "TestChannel",
                "duration": 95,
                "height": 1080,
            }

        if self.active_counter is not None:
            self.active_counter[0] += 1
            self.active_counter[1] = max(self.active_counter[1], self.active_counter[0])

        try:
            if self.gate is not None:
                self.gate.wait(timeout=2.0)

            for hook in self.opts.get("progress_hooks", []):
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": 500,
                        "total_bytes": 1000,
                        "speed": 250000.0,
                        "eta": 2,
                        "info_dict": {"vcodec": "avc1", "acodec": "none"},
                    }
                )
            for hook in self.opts.get("postprocessor_hooks", []):
                hook({"status": "started", "info_dict": {}})
                hook({"status": "finished", "info_dict": {"filepath": str(Path(self.opts["outtmpl"]).parent / "video.mp4")}})

            return {
                "id": "vid",
                "title": f"Title for {url}",
                "requested_downloads": [{"filepath": str(Path(self.opts["outtmpl"]).parent / "video.mp4")}],
            }
        finally:
            if self.active_counter is not None:
                self.active_counter[0] -= 1

    def prepare_filename(self, info: dict[str, Any]) -> str:
        return str(Path(self.opts["outtmpl"]).parent / "video.mp4")


def _wait_until(predicate: Any, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return False


def test_concurrent_downloads_and_playlist_expansion(tmp_path: Path) -> None:
    counter = [0, 0]  # [current, max_seen]
    gate = threading.Event()
    gate.set()

    manager = DownloadManager(
        settings_path=tmp_path / "settings.json",
        ydl_factory=lambda opts: _FakeYoutubeDL(opts, gate=gate, active_counter=counter),
    )
    try:
        settings = manager.get_settings()
        settings.output_dir = str(tmp_path / "dl")
        settings.concurrency = 2
        manager.update_settings(settings)

        jobs = manager.enqueue_urls(
            [
                "https://www.youtube.com/watch?v=1",
                "https://www.youtube.com/watch?v=2",
                "https://www.youtube.com/playlist?list=PL999",
            ]
        )
        assert len(jobs) == 3

        ok = _wait_until(
            lambda: len(manager.list_jobs()) == 4
            and all(j.status == JobStatus.completed for j in manager.list_jobs())
        )
        assert ok, f"Jobs did not all complete: {manager.list_jobs()}"
        assert counter[1] <= 2
    finally:
        manager.shutdown()


def test_api_endpoints_lifecycle(tmp_path: Path) -> None:
    manager = DownloadManager(
        settings_path=tmp_path / "settings.json",
        ydl_factory=lambda opts: _FakeYoutubeDL(opts),
    )
    app = create_app(manager=manager)

    with TestClient(app) as client:
        res = client.get("/api/state")
        assert res.status_code == 200
        state = res.json()
        assert state["capabilities"]["yt_dlp_version"]
        assert state["settings"]["concurrency"] == 3

        bad = client.post("/api/downloads", json={"urls_text": "not valid"})
        assert bad.status_code == 400

        upd = client.put(
            "/api/settings",
            json={
                "output_dir": str(tmp_path / "out"),
                "quality": "1080",
                "container": "mp4",
                "concurrency": 4,
                "expand_playlists": True,
                "subtitles": False,
                "embed_thumbnail": False,
                "skip_existing": True,
            },
        )
        assert upd.status_code == 200
        assert upd.json()["quality"] == "1080"
        assert upd.json()["concurrency"] == 4

        enq = client.post(
            "/api/downloads",
            json={"urls_text": "https://www.youtube.com/watch?v=abc\nhttps://youtu.be/def"},
        )
        assert enq.status_code == 200
        created = enq.json()
        assert len(created) == 2

        ok = _wait_until(
            lambda: all(j["status"] == "completed" for j in client.get("/api/state").json()["jobs"])
        )
        assert ok

        clr = client.post("/api/downloads/actions/clear-finished")
        assert clr.status_code == 200
        assert clr.json()["cleared"] == 2
        assert client.get("/api/state").json()["jobs"] == []


def test_cancel_and_retry(tmp_path: Path) -> None:
    gate = threading.Event()
    started = threading.Event()

    class _SlowFake(_FakeYoutubeDL):
        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            if download:
                started.set()
                gate.wait(timeout=2.0)
                for hook in self.opts.get("progress_hooks", []):
                    hook(
                        {
                            "status": "downloading",
                            "downloaded_bytes": 100,
                            "total_bytes": 200,
                            "info_dict": {"vcodec": "avc1", "acodec": "none"},
                        }
                    )
            return super().extract_info(url, download=download)

    manager = DownloadManager(
        settings_path=tmp_path / "settings.json",
        ydl_factory=lambda opts: _SlowFake(opts),
    )
    try:
        settings = manager.get_settings()
        settings.output_dir = str(tmp_path / "dl")
        manager.update_settings(settings)

        jobs = manager.enqueue_urls(["https://www.youtube.com/watch?v=slow1"])
        job_id = jobs[0].id
        assert started.wait(timeout=2.0)

        cancelled = manager.cancel_job(job_id)
        assert cancelled is not None
        gate.set()

        assert _wait_until(lambda: manager.get_job(job_id).status == JobStatus.cancelled)

        retried = manager.retry_job(job_id)
        assert retried is not None
        assert _wait_until(lambda: manager.get_job(job_id).status == JobStatus.completed)
    finally:
        manager.shutdown()


def test_active_live_stream_fails_fast(tmp_path: Path) -> None:
    class _LiveFake(_FakeYoutubeDL):
        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            return {
                "id": "live1",
                "title": "Live Stream",
                "is_live": True,
                "live_status": "is_live",
            }

    manager = DownloadManager(
        settings_path=tmp_path / "settings.json",
        ydl_factory=lambda opts: _LiveFake(opts),
    )
    try:
        settings = manager.get_settings()
        settings.output_dir = str(tmp_path / "dl")
        manager.update_settings(settings)

        jobs = manager.enqueue_urls(["https://youtu.be/live1"])
        job_id = jobs[0].id
        assert _wait_until(lambda: manager.get_job(job_id).status == JobStatus.error)
        job = manager.get_job(job_id)
        assert job is not None
        assert "live stream" in (job.error or "").lower()
    finally:
        manager.shutdown()

