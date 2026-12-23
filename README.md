# Mass Video Downloader

A local web interface for [`yt-dlp`](https://github.com/yt-dlp/yt-dlp) built for batch-downloading YouTube videos, Shorts, and playlists concurrently at your chosen quality.

## Features

- **Mass link input**: Paste dozens or hundreds of URLs at once (newline, space, or comma-separated) or import a `.txt` list.
- **Playlist & channel expansion**: Automatically expands playlist/channel URLs into individual parallel download jobs (toggleable).
- **Best or fixed quality**: Choose **Best Available**, **4K (2160p)**, **1440p**, **1080p**, **720p**, **480p**, **360p**, **Audio (MP3)**, or **Audio (Original Best)** with MP4/MKV/WebM/Auto container selection.
- **Concurrent downloads**: Run 1–8 simultaneous downloads with live per-video progress, speed, ETA, and aggregate throughput.
- **Queue controls**: Filter by status, cancel/retry individual items or the entire queue, clear finished items, and open the output folder directly.

## Requirements

- Python 3.10+
- `ffmpeg` on `PATH` (required by `yt-dlp` for merging high-resolution video+audio streams and MP3 extraction)

## Quick Start

### Windows (one-click)

Run `start.bat`, or in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m app
```

Then open http://127.0.0.1:8000 if your browser does not open automatically.

## Running Tests

```powershell
.venv\Scripts\pytest.exe
```
