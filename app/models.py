from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Optional
from pydantic import BaseModel, Field


class QualityPreset(str, Enum):
    best = "best"
    q2160 = "2160"
    q1440 = "1440"
    q1080 = "1080"
    q720 = "720"
    q480 = "480"
    q360 = "360"
    audio_mp3 = "audio_mp3"
    audio_best = "audio_best"


class ContainerFormat(str, Enum):
    mp4 = "mp4"
    mkv = "mkv"
    webm = "webm"
    auto = "auto"


class JobStatus(str, Enum):
    queued = "queued"
    resolving = "resolving"
    fetching = "fetching"
    downloading = "downloading"
    merging = "merging"
    completed = "completed"
    error = "error"
    cancelled = "cancelled"


def default_download_dir() -> str:
    return str(Path.home() / "Downloads" / "VideoDownloader")


class DownloadSettings(BaseModel):
    output_dir: str = Field(default_factory=default_download_dir)
    quality: QualityPreset = QualityPreset.best
    container: ContainerFormat = ContainerFormat.mp4
    concurrency: int = Field(default=3, ge=1, le=8)
    expand_playlists: bool = True
    subtitles: bool = False
    embed_thumbnail: bool = False
    skip_existing: bool = True


class EnqueueRequest(BaseModel):
    urls_text: str = Field(default="", description="Newline or space-separated URLs")
    urls: list[str] = Field(default_factory=list)
    quality: Optional[QualityPreset] = None
    container: Optional[ContainerFormat] = None
    output_dir: Optional[str] = None
    expand_playlists: Optional[bool] = None


class DownloadJob(BaseModel):
    id: str
    url: str
    title: str
    channel: Optional[str] = None
    thumbnail: Optional[str] = None
    duration: Optional[int] = None
    resolution: Optional[str] = None
    quality: QualityPreset = QualityPreset.best
    container: ContainerFormat = ContainerFormat.mp4
    output_dir: str
    status: JobStatus = JobStatus.queued
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: Optional[int] = None
    speed: Optional[float] = None
    eta: Optional[int] = None
    filepath: Optional[str] = None
    error: Optional[str] = None
    created_at: float
    updated_at: float


class Capabilities(BaseModel):
    yt_dlp_version: str
    ffmpeg_available: bool
    ffmpeg_path: Optional[str] = None


class AppStateSnapshot(BaseModel):
    settings: DownloadSettings
    jobs: list[DownloadJob]
    capabilities: Capabilities
