from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse
import uuid

import yt_dlp

from app.models import (
    Capabilities,
    ContainerFormat,
    DownloadJob,
    DownloadSettings,
    JobStatus,
    QualityPreset,
)

YOUTUBE_BARE_PREFIXES = (
    "youtube.com/",
    "www.youtube.com/",
    "m.youtube.com/",
    "music.youtube.com/",
    "youtu.be/",
)


def parse_urls(raw_text: str, extra_urls: Optional[list[str]] = None) -> list[str]:
    """Extract, normalize, and deduplicate HTTP(S) URLs from pasted text."""
    candidates: list[str] = []
    if raw_text:
        for line in raw_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            for token in re.split(r"[\s,]+", stripped):
                if token:
                    candidates.append(token)
    if extra_urls:
        for item in extra_urls:
            if item and item.strip():
                candidates.append(item.strip())

    seen: set[str] = set()
    result: list[str] = []
    for raw in candidates:
        cleaned = raw.strip().strip("\"'<>")
        if not cleaned or cleaned.startswith("#"):
            continue
        lower = cleaned.lower()
        if any(lower.startswith(prefix) for prefix in YOUTUBE_BARE_PREFIXES):
            cleaned = f"https://{cleaned}"
        parsed = urlparse(cleaned)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            if cleaned not in seen:
                seen.add(cleaned)
                result.append(cleaned)
    return result


def is_playlist_url(url: str) -> bool:
    """Return True when the URL points to a playlist or channel rather than a single video."""
    parsed = urlparse(url)
    path = parsed.path.lower()
    qs = parse_qs(parsed.query)
    if "/playlist" in path:
        return True
    if "list" in qs and "v" not in qs:
        return True
    if any(seg in path for seg in ("/@", "/channel/", "/c/", "/user/")):
        return True
    return False


def build_format_options(
    quality: QualityPreset,
    container: ContainerFormat,
    subtitles: bool = False,
    embed_thumbnail: bool = False,
) -> dict[str, Any]:
    """Build yt-dlp format and postprocessor options for a target quality/container."""
    postprocessors: list[dict[str, Any]] = []
    opts: dict[str, Any] = {}

    if quality == QualityPreset.audio_mp3:
        opts["format"] = "bestaudio/best"
        postprocessors.append(
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "0",
            }
        )
    elif quality == QualityPreset.audio_best:
        opts["format"] = "bestaudio/best"
    elif quality == QualityPreset.best:
        opts["format"] = "bestvideo+bestaudio/best"
        if container != ContainerFormat.auto:
            opts["merge_output_format"] = container.value
    else:
        height = int(quality.value)
        opts["format"] = f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best"
        if container != ContainerFormat.auto:
            opts["merge_output_format"] = container.value

    if subtitles:
        opts["writesubtitles"] = True
        opts["writeautomaticsub"] = True
        opts["subtitleslangs"] = ["en.*", "en"]

    if embed_thumbnail and quality != QualityPreset.audio_best and container != ContainerFormat.webm:
        opts["writethumbnail"] = True
        postprocessors.append({"key": "EmbedThumbnail"})

    if postprocessors:
        opts["postprocessors"] = postprocessors

    return opts


def detect_capabilities() -> Capabilities:
    ffmpeg_path = shutil.which("ffmpeg")
    return Capabilities(
        yt_dlp_version=getattr(yt_dlp.version, "__version__", "unknown"),
        ffmpeg_available=ffmpeg_path is not None,
        ffmpeg_path=ffmpeg_path,
    )


@dataclass
class _JobRuntime:
    job: DownloadJob
    cancel_event: threading.Event = field(default_factory=threading.Event)
    saw_video_stream: bool = False
    last_emit_ts: float = 0.0


class DownloadManager:
    """Thread-safe concurrent yt-dlp download queue with SSE event broadcasting."""

    def __init__(
        self,
        settings_path: Optional[Path] = None,
        ydl_factory: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._settings_path = settings_path
        self._ydl_factory = ydl_factory or yt_dlp.YoutubeDL
        self._settings = self._load_settings()
        self._capabilities = detect_capabilities()

        self._jobs: dict[str, _JobRuntime] = {}
        self._job_order: list[str] = []
        self._active_ids: set[str] = set()

        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()
        self._wakeup = threading.Event()
        self._shutdown = threading.Event()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ytdlp-worker")
        self._resolve_executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ytdlp-resolve")
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="download-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    def _load_settings(self) -> DownloadSettings:
        if self._settings_path and self._settings_path.exists():
            try:
                raw = json.loads(self._settings_path.read_text(encoding="utf-8"))
                return DownloadSettings.model_validate(raw)
            except Exception:
                pass
        return DownloadSettings()

    def _save_settings(self, settings: DownloadSettings) -> None:
        if not self._settings_path:
            return
        self._settings_path.parent.mkdir(parents=True, exist_ok=True)
        self._settings_path.write_text(
            settings.model_dump_json(indent=2),
            encoding="utf-8",
        )

    def get_settings(self) -> DownloadSettings:
        with self._lock:
            return self._settings.model_copy()

    def update_settings(self, new_settings: DownloadSettings) -> DownloadSettings:
        with self._lock:
            self._settings = new_settings.model_copy()
            self._save_settings(self._settings)
        self._emit("settings", self._settings.model_dump(mode="json"))
        self._wakeup.set()
        return self._settings.model_copy()

    def get_capabilities(self) -> Capabilities:
        return self._capabilities.model_copy()

    def list_jobs(self) -> list[DownloadJob]:
        with self._lock:
            return [self._jobs[jid].job.model_copy() for jid in reversed(self._job_order) if jid in self._jobs]

    def get_job(self, job_id: str) -> Optional[DownloadJob]:
        with self._lock:
            rt = self._jobs.get(job_id)
            return rt.job.model_copy() if rt else None

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers.add((loop, queue))
        return queue

    def unsubscribe(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard((loop, queue))

    def _emit(self, event_type: str, payload: Any) -> None:
        message = {"type": event_type, "data": payload}
        with self._lock:
            subscribers = list(self._subscribers)
        for loop, queue in subscribers:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(self._safe_put, queue, message)
            except RuntimeError:
                pass

    @staticmethod
    def _safe_put(queue: asyncio.Queue[dict[str, Any]], message: dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass

    def _emit_job(self, rt: _JobRuntime, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - rt.last_emit_ts) < 0.12:
            return
        rt.last_emit_ts = now
        self._emit("job", rt.job.model_dump(mode="json"))

    def enqueue_urls(
        self,
        urls: list[str],
        quality: Optional[QualityPreset] = None,
        container: Optional[ContainerFormat] = None,
        output_dir: Optional[str] = None,
        expand_playlists: Optional[bool] = None,
    ) -> list[DownloadJob]:
        with self._lock:
            settings = self._settings.model_copy()
        target_quality = quality or settings.quality
        target_container = container or settings.container
        target_dir = (output_dir or settings.output_dir).strip() or settings.output_dir
        should_expand = settings.expand_playlists if expand_playlists is None else expand_playlists

        created: list[DownloadJob] = []
        to_resolve: list[str] = []

        for url in urls:
            now = time.time()
            job_id = uuid.uuid4().hex[:12]
            resolving = should_expand and is_playlist_url(url)
            job = DownloadJob(
                id=job_id,
                url=url,
                title="Resolving playlist..." if resolving else url,
                quality=target_quality,
                container=target_container,
                output_dir=target_dir,
                status=JobStatus.resolving if resolving else JobStatus.queued,
                created_at=now,
                updated_at=now,
            )
            rt = _JobRuntime(job=job)
            with self._lock:
                self._jobs[job_id] = rt
                self._job_order.append(job_id)
            self._emit_job(rt, force=True)
            created.append(job.model_copy())
            if resolving:
                to_resolve.append(job_id)

        for job_id in to_resolve:
            self._resolve_executor.submit(self._resolve_playlist_job, job_id)

        self._wakeup.set()
        return created

    def _resolve_playlist_job(self, job_id: str) -> None:
        with self._lock:
            rt = self._jobs.get(job_id)
            if not rt or rt.cancel_event.is_set():
                return
            url = rt.job.url
            quality = rt.job.quality
            container = rt.job.container
            output_dir = rt.job.output_dir

        try:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": "in_playlist",
                "ignoreerrors": True,
            }
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            with self._lock:
                if job_id in self._jobs:
                    rt.job.status = JobStatus.error
                    rt.job.error = f"Playlist lookup failed: {exc}"
                    rt.job.updated_at = time.time()
                    self._emit_job(rt, force=True)
            return

        with self._lock:
            rt = self._jobs.get(job_id)
            if not rt or rt.cancel_event.is_set():
                return

        entries = info.get("entries") if isinstance(info, dict) else None
        if not entries:
            # Single item after all; queue it normally.
            with self._lock:
                rt.job.status = JobStatus.queued
                if isinstance(info, dict) and info.get("title"):
                    rt.job.title = info["title"]
                rt.job.updated_at = time.time()
            self._emit_job(rt, force=True)
            self._wakeup.set()
            return

        resolved_entries: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            video_url = entry.get("webpage_url") or entry.get("url")
            if not video_url and entry.get("id"):
                video_url = f"https://www.youtube.com/watch?v={entry['id']}"
            if video_url and not str(video_url).startswith(("http://", "https://")) and entry.get("id"):
                video_url = f"https://www.youtube.com/watch?v={entry['id']}"
            if video_url:
                resolved_entries.append({"url": str(video_url), "entry": entry})

        if not resolved_entries:
            with self._lock:
                rt.job.status = JobStatus.error
                rt.job.error = "No downloadable videos found in playlist."
                rt.job.updated_at = time.time()
                self._emit_job(rt, force=True)
            return

        # Replace placeholder playlist job with individual video jobs.
        with self._lock:
            self._jobs.pop(job_id, None)
            if job_id in self._job_order:
                self._job_order.remove(job_id)
        self._emit("job_removed", {"id": job_id})

        new_rts: list[_JobRuntime] = []
        for item in resolved_entries:
            entry = item["entry"]
            now = time.time()
            vid_id = uuid.uuid4().hex[:12]
            thumb = entry.get("thumbnail")
            if not thumb and isinstance(entry.get("thumbnails"), list) and entry["thumbnails"]:
                thumb = entry["thumbnails"][-1].get("url")
            duration = entry.get("duration")
            job = DownloadJob(
                id=vid_id,
                url=item["url"],
                title=entry.get("title") or item["url"],
                channel=entry.get("uploader") or entry.get("channel"),
                thumbnail=thumb,
                duration=int(duration) if isinstance(duration, (int, float)) else None,
                quality=quality,
                container=container,
                output_dir=output_dir,
                status=JobStatus.queued,
                created_at=now,
                updated_at=now,
            )
            child_rt = _JobRuntime(job=job)
            with self._lock:
                self._jobs[vid_id] = child_rt
                self._job_order.append(vid_id)
            new_rts.append(child_rt)

        for child_rt in new_rts:
            self._emit_job(child_rt, force=True)
        self._wakeup.set()

    def _scheduler_loop(self) -> None:
        while not self._shutdown.is_set():
            self._wakeup.wait(timeout=0.5)
            self._wakeup.clear()
            if self._shutdown.is_set():
                break
            self._dispatch_available()

    def _dispatch_available(self) -> None:
        to_start: list[str] = []
        with self._lock:
            limit = self._settings.concurrency
            if len(self._active_ids) >= limit:
                return
            for job_id in self._job_order:
                if len(self._active_ids) + len(to_start) >= limit:
                    break
                rt = self._jobs.get(job_id)
                if rt and rt.job.status == JobStatus.queued and not rt.cancel_event.is_set():
                    rt.job.status = JobStatus.fetching
                    rt.job.updated_at = time.time()
                    self._active_ids.add(job_id)
                    to_start.append(job_id)
                    self._emit_job(rt, force=True)

        for job_id in to_start:
            self._executor.submit(self._run_download, job_id)

    def _run_download(self, job_id: str) -> None:
        try:
            with self._lock:
                rt = self._jobs.get(job_id)
                if not rt:
                    return
                if rt.cancel_event.is_set():
                    rt.job.status = JobStatus.cancelled
                    rt.job.updated_at = time.time()
                    self._emit_job(rt, force=True)
                    return
                job = rt.job.model_copy()
                settings = self._settings.model_copy()

            os.makedirs(job.output_dir, exist_ok=True)
            outtmpl = os.path.join(job.output_dir, "%(title).180B [%(id)s].%(ext)s")

            def progress_hook(d: dict[str, Any]) -> None:
                if rt.cancel_event.is_set():
                    raise yt_dlp.utils.DownloadCancelled("Cancelled by user")

                status = d.get("status")
                info = d.get("info_dict") or {}
                vcodec = info.get("vcodec")
                acodec = info.get("acodec")

                with self._lock:
                    if status == "downloading":
                        rt.job.status = JobStatus.downloading
                        downloaded = int(d.get("downloaded_bytes") or 0)
                        total = d.get("total_bytes") or d.get("total_bytes_estimate")
                        if total and total > 0:
                            raw_pct = min(100.0, max(0.0, (downloaded / total) * 100.0))
                        elif d.get("fragment_count") and d.get("fragment_index"):
                            raw_pct = min(100.0, (d["fragment_index"] / d["fragment_count"]) * 100.0)
                        else:
                            raw_pct = rt.job.progress

                        # Map separate DASH video + audio streams smoothly from 0 -> 98%
                        is_video_only = vcodec not in (None, "none") and acodec in (None, "none")
                        is_audio_only = acodec not in (None, "none") and vcodec in (None, "none")
                        if is_video_only:
                            rt.saw_video_stream = True
                            mapped_pct = raw_pct * 0.85
                        elif is_audio_only and rt.saw_video_stream:
                            mapped_pct = 85.0 + (raw_pct * 0.13)
                        else:
                            mapped_pct = raw_pct * 0.98

                        rt.job.progress = round(max(rt.job.progress, min(98.0, mapped_pct)), 1)
                        rt.job.downloaded_bytes = downloaded
                        rt.job.total_bytes = int(total) if total else None
                        speed = d.get("speed")
                        rt.job.speed = float(speed) if speed is not None else None
                        eta = d.get("eta")
                        rt.job.eta = int(eta) if eta is not None else None
                        rt.job.updated_at = time.time()
                        self._emit_job(rt)
                    elif status == "finished":
                        filename = d.get("filename")
                        if filename and not rt.job.filepath:
                            rt.job.filepath = filename
                        rt.job.speed = None
                        rt.job.eta = None
                        rt.job.updated_at = time.time()
                        self._emit_job(rt, force=True)

            def postprocessor_hook(d: dict[str, Any]) -> None:
                if rt.cancel_event.is_set():
                    raise yt_dlp.utils.DownloadCancelled("Cancelled by user")
                status = d.get("status")
                info = d.get("info_dict") or {}
                with self._lock:
                    if status in ("started", "processing"):
                        rt.job.status = JobStatus.merging
                        rt.job.progress = max(rt.job.progress, 99.0)
                        rt.job.speed = None
                        rt.job.eta = None
                        rt.job.updated_at = time.time()
                        self._emit_job(rt, force=True)
                    elif status == "finished":
                        final_path = info.get("filepath") or info.get("_filename")
                        if final_path:
                            rt.job.filepath = str(final_path)
                        rt.job.updated_at = time.time()
                        self._emit_job(rt, force=True)

            fmt_opts = build_format_options(
                quality=job.quality,
                container=job.container,
                subtitles=settings.subtitles,
                embed_thumbnail=settings.embed_thumbnail,
            )

            ydl_opts: dict[str, Any] = {
                "outtmpl": outtmpl,
                "quiet": True,
                "no_warnings": True,
                "noprogress": True,
                "noplaylist": True if settings.expand_playlists else not is_playlist_url(job.url),
                "continuedl": True,
                "nooverwrites": settings.skip_existing,
                "overwrites": not settings.skip_existing,
                "concurrent_fragment_downloads": 4,
                "retries": 3,
                "fragment_retries": 5,
                "progress_hooks": [progress_hook],
                "postprocessor_hooks": [postprocessor_hook],
                **fmt_opts,
            }
            if shutil.which("node"):
                ydl_opts["js_runtimes"] = {"node": {}}
                ydl_opts["remote_components"] = ["ejs:github"]

            with self._ydl_factory(ydl_opts) as ydl:
                info = ydl.extract_info(job.url, download=False)
                if rt.cancel_event.is_set():
                    raise yt_dlp.utils.DownloadCancelled("Cancelled by user")

                if isinstance(info, dict):
                    with self._lock:
                        rt.job.title = info.get("title") or rt.job.title
                        rt.job.channel = info.get("uploader") or info.get("channel") or rt.job.channel
                        rt.job.thumbnail = info.get("thumbnail") or rt.job.thumbnail
                        dur = info.get("duration")
                        if isinstance(dur, (int, float)):
                            rt.job.duration = int(dur)
                        height = info.get("height")
                        if height:
                            rt.job.resolution = f"{height}p"
                        elif job.quality in (QualityPreset.audio_mp3, QualityPreset.audio_best):
                            rt.job.resolution = "Audio"

                    if info.get("is_live"):
                        raise RuntimeError(
                            "Active live stream detected — live broadcasts cannot be batch-downloaded until they finish."
                        )
                    if info.get("live_status") == "is_upcoming":
                        raise RuntimeError(
                            "Scheduled premiere or upcoming live stream has not started yet."
                        )

                    with self._lock:
                        rt.job.status = JobStatus.downloading
                        rt.job.updated_at = time.time()
                        self._emit_job(rt, force=True)

                result_info = ydl.extract_info(job.url, download=True)
                final_path = self._extract_final_filepath(ydl, result_info)

            with self._lock:
                if rt.cancel_event.is_set():
                    rt.job.status = JobStatus.cancelled
                else:
                    rt.job.status = JobStatus.completed
                    rt.job.progress = 100.0
                    rt.job.speed = None
                    rt.job.eta = 0
                    if final_path:
                        rt.job.filepath = final_path
                rt.job.updated_at = time.time()
                self._emit_job(rt, force=True)

        except yt_dlp.utils.DownloadCancelled:
            with self._lock:
                if job_id in self._jobs:
                    rt.job.status = JobStatus.cancelled
                    rt.job.speed = None
                    rt.job.eta = None
                    rt.job.updated_at = time.time()
                    self._emit_job(rt, force=True)
        except Exception as exc:
            with self._lock:
                if job_id in self._jobs:
                    if rt.cancel_event.is_set():
                        rt.job.status = JobStatus.cancelled
                    else:
                        rt.job.status = JobStatus.error
                        rt.job.error = str(exc).strip() or exc.__class__.__name__
                    rt.job.speed = None
                    rt.job.eta = None
                    rt.job.updated_at = time.time()
                    self._emit_job(rt, force=True)
        finally:
            with self._lock:
                self._active_ids.discard(job_id)
            self._wakeup.set()

    @staticmethod
    def _extract_final_filepath(ydl: Any, info: Any) -> Optional[str]:
        if isinstance(info, dict):
            req = info.get("requested_downloads")
            if isinstance(req, list) and req:
                fp = req[0].get("filepath")
                if fp:
                    return str(fp)
            if info.get("filepath"):
                return str(info["filepath"])
            try:
                prepared = ydl.prepare_filename(info)
                if prepared:
                    return str(prepared)
            except Exception:
                pass
        return None

    def cancel_job(self, job_id: str) -> Optional[DownloadJob]:
        with self._lock:
            rt = self._jobs.get(job_id)
            if not rt:
                return None
            if rt.job.status in (JobStatus.completed, JobStatus.cancelled, JobStatus.error):
                return rt.job.model_copy()
            rt.cancel_event.set()
            if rt.job.status in (JobStatus.queued, JobStatus.resolving):
                rt.job.status = JobStatus.cancelled
                rt.job.updated_at = time.time()
            self._emit_job(rt, force=True)
            return rt.job.model_copy()

    def retry_job(self, job_id: str) -> Optional[DownloadJob]:
        with self._lock:
            rt = self._jobs.get(job_id)
            if not rt:
                return None
            if rt.job.status not in (JobStatus.error, JobStatus.cancelled):
                return rt.job.model_copy()
            rt.cancel_event.clear()
            rt.saw_video_stream = False
            rt.job.status = JobStatus.queued
            rt.job.progress = 0.0
            rt.job.downloaded_bytes = 0
            rt.job.total_bytes = None
            rt.job.speed = None
            rt.job.eta = None
            rt.job.error = None
            rt.job.updated_at = time.time()
            self._emit_job(rt, force=True)
        self._wakeup.set()
        return rt.job.model_copy()

    def remove_job(self, job_id: str) -> bool:
        with self._lock:
            rt = self._jobs.get(job_id)
            if not rt:
                return False
            rt.cancel_event.set()
            if job_id in self._active_ids:
                # Cancel in-flight download first; user can remove once stopped, or remove immediately if queued/done.
                rt.job.status = JobStatus.cancelled
                rt.job.updated_at = time.time()
                self._emit_job(rt, force=True)
                return True
            self._jobs.pop(job_id, None)
            if job_id in self._job_order:
                self._job_order.remove(job_id)
        self._emit("job_removed", {"id": job_id})
        return True

    def cancel_all(self) -> int:
        count = 0
        with self._lock:
            for rt in self._jobs.values():
                if rt.job.status in (
                    JobStatus.queued,
                    JobStatus.resolving,
                    JobStatus.fetching,
                    JobStatus.downloading,
                    JobStatus.merging,
                ):
                    rt.cancel_event.set()
                    if rt.job.status in (JobStatus.queued, JobStatus.resolving):
                        rt.job.status = JobStatus.cancelled
                        rt.job.updated_at = time.time()
                    self._emit_job(rt, force=True)
                    count += 1
        return count

    def retry_failed(self) -> int:
        count = 0
        with self._lock:
            ids = [
                jid
                for jid, rt in self._jobs.items()
                if rt.job.status in (JobStatus.error, JobStatus.cancelled)
            ]
        for jid in ids:
            self.retry_job(jid)
            count += 1
        return count

    def clear_finished(self) -> int:
        removed: list[str] = []
        with self._lock:
            for jid in list(self._job_order):
                rt = self._jobs.get(jid)
                if rt and rt.job.status in (JobStatus.completed, JobStatus.cancelled, JobStatus.error):
                    self._jobs.pop(jid, None)
                    self._job_order.remove(jid)
                    removed.append(jid)
        for jid in removed:
            self._emit("job_removed", {"id": jid})
        return len(removed)

    def shutdown(self) -> None:
        self._shutdown.set()
        self.cancel_all()
        self._wakeup.set()
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._resolve_executor.shutdown(wait=False, cancel_futures=True)
