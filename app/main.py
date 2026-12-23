from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.downloader import DownloadManager, parse_urls
from app.models import (
    AppStateSnapshot,
    DownloadJob,
    DownloadSettings,
    EnqueueRequest,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
SETTINGS_PATH = BASE_DIR / "data" / "settings.json"


def create_app(manager: DownloadManager | None = None) -> FastAPI:
    dl_manager = manager or DownloadManager(settings_path=SETTINGS_PATH)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        yield
        dl_manager.shutdown()

    app = FastAPI(title="Mass Video Downloader", version="1.0.0", lifespan=lifespan)
    app.state.manager = dl_manager

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            '<rect width="64" height="64" rx="14" fill="#ef4444"/>'
            '<path d="M32 14v24m0 0l-10-10m10 10l10-10M16 46h32" '
            'stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
            "</svg>"
        )
        return Response(content=svg, media_type="image/svg+xml")

    @app.get("/api/state", response_model=AppStateSnapshot)
    async def get_state() -> AppStateSnapshot:
        return AppStateSnapshot(
            settings=dl_manager.get_settings(),
            jobs=dl_manager.list_jobs(),
            capabilities=dl_manager.get_capabilities(),
        )

    @app.put("/api/settings", response_model=DownloadSettings)
    async def update_settings(settings: DownloadSettings) -> DownloadSettings:
        return dl_manager.update_settings(settings)

    @app.post("/api/downloads", response_model=list[DownloadJob])
    async def enqueue_downloads(payload: EnqueueRequest) -> list[DownloadJob]:
        urls = parse_urls(payload.urls_text, payload.urls)
        if not urls:
            raise HTTPException(status_code=400, detail="No valid HTTP/HTTPS video URLs found.")
        return dl_manager.enqueue_urls(
            urls=urls,
            quality=payload.quality,
            container=payload.container,
            output_dir=payload.output_dir,
            expand_playlists=payload.expand_playlists,
        )

    @app.post("/api/downloads/{job_id}/cancel", response_model=DownloadJob)
    async def cancel_download(job_id: str) -> DownloadJob:
        job = dl_manager.cancel_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        return job

    @app.post("/api/downloads/{job_id}/retry", response_model=DownloadJob)
    async def retry_download(job_id: str) -> DownloadJob:
        job = dl_manager.retry_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")
        return job

    @app.delete("/api/downloads/{job_id}")
    async def remove_download(job_id: str) -> dict[str, bool]:
        if not dl_manager.remove_job(job_id):
            raise HTTPException(status_code=404, detail="Job not found.")
        return {"ok": True}

    @app.post("/api/downloads/actions/cancel-all")
    async def cancel_all() -> dict[str, int]:
        return {"cancelled": dl_manager.cancel_all()}

    @app.post("/api/downloads/actions/retry-failed")
    async def retry_failed() -> dict[str, int]:
        return {"retried": dl_manager.retry_failed()}

    @app.post("/api/downloads/actions/clear-finished")
    async def clear_finished() -> dict[str, int]:
        return {"cleared": dl_manager.clear_finished()}

    @app.post("/api/system/open-folder")
    async def open_folder(path: str | None = None) -> dict[str, str]:
        target = Path(path or dl_manager.get_settings().output_dir)
        target.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not open folder: {exc}")
        return {"opened": str(target)}

    @app.post("/api/system/pick-folder")
    async def pick_folder() -> dict[str, str | None]:
        """Open native OS folder picker when running locally with GUI support."""
        current = dl_manager.get_settings().output_dir

        def _choose() -> str | None:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            chosen = filedialog.askdirectory(initialdir=current if Path(current).exists() else None)
            root.destroy()
            return chosen or None

        try:
            chosen_path = await asyncio.to_thread(_choose)
            return {"path": chosen_path}
        except Exception:
            return {"path": None}

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        queue = dl_manager.subscribe(loop)

        async def stream() -> AsyncGenerator[str, None]:
            try:
                snapshot = AppStateSnapshot(
                    settings=dl_manager.get_settings(),
                    jobs=dl_manager.list_jobs(),
                    capabilities=dl_manager.get_capabilities(),
                )
                yield f"event: snapshot\ndata: {snapshot.model_dump_json()}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                        yield f"event: {msg['type']}\ndata: {json.dumps(msg['data'])}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                dl_manager.unsubscribe(loop, queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return app


app = create_app()
