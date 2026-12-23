const state = {
  jobs: new Map(),
  settings: null,
  filter: "all",
};

const els = {
  urlsInput: document.getElementById("urls-input"),
  urlCountBadge: document.getElementById("url-count-badge"),
  importFile: document.getElementById("import-file"),
  btnClearInput: document.getElementById("btn-clear-input"),
  btnEnqueue: document.getElementById("btn-enqueue"),
  formFeedback: document.getElementById("form-feedback"),

  quality: document.getElementById("setting-quality"),
  container: document.getElementById("setting-container"),
  containerField: document.getElementById("container-field"),
  concurrency: document.getElementById("setting-concurrency"),
  concurrencyValue: document.getElementById("concurrency-value"),
  outputDir: document.getElementById("setting-output-dir"),
  btnPickFolder: document.getElementById("btn-pick-folder"),
  btnOpenFolder: document.getElementById("btn-open-folder"),
  expandPlaylists: document.getElementById("setting-expand-playlists"),
  skipExisting: document.getElementById("setting-skip-existing"),
  subtitles: document.getElementById("setting-subtitles"),
  embedThumbnail: document.getElementById("setting-embed-thumbnail"),
  saveIndicator: document.getElementById("save-indicator"),

  pillYtdlp: document.getElementById("pill-ytdlp"),
  pillFfmpeg: document.getElementById("pill-ffmpeg"),
  pillSse: document.getElementById("pill-sse"),

  statTotal: document.getElementById("stat-total"),
  statActive: document.getElementById("stat-active"),
  statQueued: document.getElementById("stat-queued"),
  statCompleted: document.getElementById("stat-completed"),
  statFailed: document.getElementById("stat-failed"),
  statSpeed: document.getElementById("stat-speed"),
  overallFill: document.getElementById("overall-progress-fill"),
  overallText: document.getElementById("overall-progress-text"),

  queueList: document.getElementById("queue-list"),
  emptyState: document.getElementById("empty-state"),
  btnRetryFailed: document.getElementById("btn-retry-failed"),
  btnCancelAll: document.getElementById("btn-cancel-all"),
  btnClearFinished: document.getElementById("btn-clear-finished"),
};

const ACTIVE_STATUSES = new Set(["resolving", "fetching", "downloading", "merging"]);

function countDetectedUrls(text) {
  if (!text) return 0;
  const tokens = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith("#"))
    .flatMap((l) => l.split(/[\s,]+/))
    .filter((t) => /^(https?:\/\/|(www\.|m\.|music\.)?youtube\.com\/|youtu\.be\/)/i.test(t));
  return new Set(tokens).size;
}

function updateUrlBadge() {
  const n = countDetectedUrls(els.urlsInput.value);
  els.urlCountBadge.textContent = `${n} ${n === 1 ? "link" : "links"}`;
}

function formatBytes(bytes) {
  if (bytes == null || isNaN(bytes)) return "";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx++;
  }
  return `${value.toFixed(value >= 100 ? 0 : 1)} ${units[idx]}`;
}

function formatSpeed(bps) {
  if (!bps || bps <= 0) return "";
  return `${formatBytes(bps)}/s`;
}

function formatDuration(sec) {
  if (sec == null || isNaN(sec)) return "";
  const s = Math.floor(sec);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

function qualityLabel(q) {
  const labels = {
    best: "Best",
    "2160": "4K",
    "1440": "1440p",
    "1080": "1080p",
    "720": "720p",
    "480": "480p",
    "360": "360p",
    audio_mp3: "MP3",
    audio_best: "Audio Best",
  };
  return labels[q] || q;
}

function applyCapabilities(caps) {
  if (!caps) return;
  els.pillYtdlp.textContent = `yt-dlp ${caps.yt_dlp_version}`;
  els.pillYtdlp.classList.add("ok");
  if (caps.ffmpeg_available) {
    els.pillFfmpeg.textContent = "ffmpeg ready";
    els.pillFfmpeg.className = "pill ok";
  } else {
    els.pillFfmpeg.textContent = "ffmpeg missing (merges limited)";
    els.pillFfmpeg.className = "pill warn";
  }
}

function applySettingsToUI(settings) {
  if (!settings) return;
  state.settings = settings;
  els.quality.value = settings.quality;
  els.container.value = settings.container;
  els.concurrency.value = String(settings.concurrency);
  els.concurrencyValue.textContent = `${settings.concurrency} at once`;
  els.outputDir.value = settings.output_dir;
  els.expandPlaylists.checked = Boolean(settings.expand_playlists);
  els.skipExisting.checked = Boolean(settings.skip_existing);
  els.subtitles.checked = Boolean(settings.subtitles);
  els.embedThumbnail.checked = Boolean(settings.embed_thumbnail);

  const isAudio = settings.quality === "audio_mp3" || settings.quality === "audio_best";
  els.container.disabled = isAudio;
  els.containerField.style.opacity = isAudio ? "0.55" : "1";
}

function readSettingsFromUI() {
  return {
    output_dir: els.outputDir.value.trim() || (state.settings?.output_dir ?? ""),
    quality: els.quality.value,
    container: els.container.value,
    concurrency: Number(els.concurrency.value),
    expand_playlists: els.expandPlaylists.checked,
    skip_existing: els.skipExisting.checked,
    subtitles: els.subtitles.checked,
    embed_thumbnail: els.embedThumbnail.checked,
  };
}

let saveTimer = null;
async function saveSettings(immediate = false) {
  const payload = readSettingsFromUI();
  applySettingsToUI(payload);
  els.saveIndicator.textContent = "Saving...";
  const doSave = async () => {
    try {
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error("Failed to save settings");
      const saved = await res.json();
      applySettingsToUI(saved);
      els.saveIndicator.textContent = "Saved";
    } catch {
      els.saveIndicator.textContent = "Save failed";
    }
  };

  if (saveTimer) clearTimeout(saveTimer);
  if (immediate) {
    await doSave();
  } else {
    saveTimer = setTimeout(doSave, 250);
  }
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function matchesFilter(job) {
  if (state.filter === "all") return true;
  if (state.filter === "active") return ACTIVE_STATUSES.has(job.status);
  if (state.filter === "queued") return job.status === "queued";
  if (state.filter === "completed") return job.status === "completed";
  if (state.filter === "error") return job.status === "error" || job.status === "cancelled";
  return true;
}

function renderQueue() {
  const allJobs = Array.from(state.jobs.values()).sort((a, b) => b.created_at - a.created_at);

  let activeCount = 0;
  let queuedCount = 0;
  let completedCount = 0;
  let failedCount = 0;
  let totalSpeed = 0;
  let progressSum = 0;

  for (const job of allJobs) {
    if (ACTIVE_STATUSES.has(job.status)) {
      activeCount++;
      if (job.speed) totalSpeed += job.speed;
    } else if (job.status === "queued") {
      queuedCount++;
    } else if (job.status === "completed") {
      completedCount++;
    } else if (job.status === "error" || job.status === "cancelled") {
      failedCount++;
    }
    progressSum += job.status === "completed" ? 100 : job.progress || 0;
  }

  const total = allJobs.length;
  const overallPct = total > 0 ? Math.round(progressSum / total) : 0;

  els.statTotal.textContent = String(total);
  els.statActive.textContent = String(activeCount);
  els.statQueued.textContent = String(queuedCount);
  els.statCompleted.textContent = String(completedCount);
  els.statFailed.textContent = String(failedCount);
  els.statSpeed.textContent = totalSpeed > 0 ? formatSpeed(totalSpeed) : "0 MB/s";
  els.overallFill.style.width = `${overallPct}%`;
  els.overallText.textContent = `${overallPct}%`;

  const visible = allJobs.filter(matchesFilter);
  if (visible.length === 0) {
    els.queueList.innerHTML = "";
    els.queueList.appendChild(els.emptyState);
    els.emptyState.style.display = "block";
    return;
  }

  els.emptyState.style.display = "none";
  els.queueList.innerHTML = visible.map(renderJobCard).join("");
}

function renderJobCard(job) {
  const thumbHtml = job.thumbnail
    ? `<img src="${escapeHtml(job.thumbnail)}" alt="" loading="lazy" />`
    : `<span>YT</span>`;
  const durHtml = job.duration != null ? `<span class="duration-badge">${formatDuration(job.duration)}</span>` : "";

  const metaParts = [
    `<span class="status-tag status-${job.status}">${escapeHtml(job.status)}</span>`,
    `<span>${escapeHtml(qualityLabel(job.quality))}${job.quality.startsWith("audio") ? "" : " · " + escapeHtml(job.container.toUpperCase())}</span>`,
  ];
  if (job.resolution) metaParts.push(`<span>${escapeHtml(job.resolution)}</span>`);
  if (job.channel) metaParts.push(`<span>${escapeHtml(job.channel)}</span>`);

  const metricParts = [];
  if (job.status === "fetching") {
    metricParts.push("Fetching video info...");
  } else if (job.status === "resolving") {
    metricParts.push("Expanding playlist...");
  } else if (job.status === "merging") {
    metricParts.push("Merging streams...");
  } else {
    metricParts.push(`${(job.progress || 0).toFixed(0)}%`);
  }
  if (job.total_bytes) {
    metricParts.push(`${formatBytes(job.downloaded_bytes)} / ${formatBytes(job.total_bytes)}`);
  } else if (job.downloaded_bytes > 0) {
    metricParts.push(formatBytes(job.downloaded_bytes));
  }
  if (job.speed) metricParts.push(formatSpeed(job.speed));
  if (job.eta != null && ACTIVE_STATUSES.has(job.status)) metricParts.push(`ETA ${formatDuration(job.eta)}`);

  const fillClass =
    job.status === "completed"
      ? "completed"
      : job.status === "merging"
        ? "merging"
        : job.status === "error"
          ? "error"
          : "";

  const canCancel = ACTIVE_STATUSES.has(job.status) || job.status === "queued";
  const canRetry = job.status === "error" || job.status === "cancelled";
  const canOpen = job.status === "completed";

  return `
    <article class="job-card" data-job-id="${escapeHtml(job.id)}">
      <div class="thumb-wrap">
        ${thumbHtml}
        ${durHtml}
      </div>
      <div class="job-main">
        <div class="job-title-row">
          <a class="job-title" href="${escapeHtml(job.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(job.title)}">
            ${escapeHtml(job.title)}
          </a>
        </div>
        <div class="job-meta">${metaParts.join("")}</div>
        <div class="job-progress-row">
          <div class="job-track">
            <div class="job-fill ${fillClass}" style="width: ${Math.min(100, Math.max(0, job.progress || 0))}%"></div>
          </div>
          <span class="job-metrics">${escapeHtml(metricParts.join(" · "))}</span>
        </div>
        ${job.error ? `<div class="job-error">${escapeHtml(job.error)}</div>` : ""}
        ${job.filepath && job.status === "completed" ? `<div class="job-filepath" title="${escapeHtml(job.filepath)}">${escapeHtml(job.filepath)}</div>` : ""}
      </div>
      <div class="job-actions">
        ${canCancel ? `<button type="button" class="btn btn-secondary btn-sm" data-action="cancel" data-id="${escapeHtml(job.id)}">Cancel</button>` : ""}
        ${canRetry ? `<button type="button" class="btn btn-secondary btn-sm" data-action="retry" data-id="${escapeHtml(job.id)}">Retry</button>` : ""}
        ${canOpen ? `<button type="button" class="btn btn-secondary btn-sm" data-action="open" data-dir="${escapeHtml(job.output_dir)}">Folder</button>` : ""}
        <button type="button" class="btn btn-ghost btn-sm" data-action="remove" data-id="${escapeHtml(job.id)}" title="Remove">✕</button>
      </div>
    </article>
  `;
}

async function enqueueLinks() {
  const raw = els.urlsInput.value.trim();
  if (!raw) {
    setFeedback("Paste at least one YouTube URL first.", "error");
    return;
  }

  els.btnEnqueue.disabled = true;
  setFeedback("Adding links to queue...", "");
  try {
    const res = await fetch("/api/downloads", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        urls_text: raw,
        quality: els.quality.value,
        container: els.container.value,
        output_dir: els.outputDir.value.trim() || null,
        expand_playlists: els.expandPlaylists.checked,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Could not enqueue URLs");
    }
    for (const job of data) {
      state.jobs.set(job.id, job);
    }
    els.urlsInput.value = "";
    updateUrlBadge();
    renderQueue();
    setFeedback(`Added ${data.length} ${data.length === 1 ? "item" : "items"} to the download queue.`, "success");
  } catch (err) {
    setFeedback(err.message || "Failed to start downloads.", "error");
  } finally {
    els.btnEnqueue.disabled = false;
  }
}

function setFeedback(msg, kind) {
  els.formFeedback.textContent = msg;
  els.formFeedback.className = kind ? `hint ${kind}` : "hint";
}

async function handleQueueAction(e) {
  const btn = e.target.closest("button[data-action]");
  if (!btn) return;
  const action = btn.dataset.action;
  const id = btn.dataset.id;

  if (action === "cancel" && id) {
    await fetch(`/api/downloads/${encodeURIComponent(id)}/cancel`, { method: "POST" });
  } else if (action === "retry" && id) {
    await fetch(`/api/downloads/${encodeURIComponent(id)}/retry`, { method: "POST" });
  } else if (action === "remove" && id) {
    const res = await fetch(`/api/downloads/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (res.ok) {
      const existing = state.jobs.get(id);
      if (!existing || !ACTIVE_STATUSES.has(existing.status)) {
        state.jobs.delete(id);
        renderQueue();
      }
    }
  } else if (action === "open") {
    const dir = btn.dataset.dir || els.outputDir.value;
    await fetch(`/api/system/open-folder?path=${encodeURIComponent(dir)}`, { method: "POST" });
  }
}

function connectSSE() {
  const es = new EventSource("/api/events");

  es.onopen = () => {
    els.pillSse.textContent = "Live connected";
    els.pillSse.classList.add("connected");
  };

  es.onerror = () => {
    els.pillSse.textContent = "Reconnecting...";
    els.pillSse.classList.remove("connected");
  };

  es.addEventListener("snapshot", (ev) => {
    const snap = JSON.parse(ev.data);
    applyCapabilities(snap.capabilities);
    applySettingsToUI(snap.settings);
    state.jobs.clear();
    for (const job of snap.jobs) {
      state.jobs.set(job.id, job);
    }
    renderQueue();
  });

  es.addEventListener("settings", (ev) => {
    applySettingsToUI(JSON.parse(ev.data));
  });

  es.addEventListener("job", (ev) => {
    const job = JSON.parse(ev.data);
    state.jobs.set(job.id, job);
    renderQueue();
  });

  es.addEventListener("job_removed", (ev) => {
    const { id } = JSON.parse(ev.data);
    state.jobs.delete(id);
    renderQueue();
  });
}

// Event bindings
els.urlsInput.addEventListener("input", updateUrlBadge);
els.urlsInput.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
    enqueueLinks();
  }
});

els.importFile.addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  const text = await file.text();
  els.urlsInput.value = els.urlsInput.value ? `${els.urlsInput.value.trim()}\n${text}` : text;
  updateUrlBadge();
  e.target.value = "";
});

els.btnClearInput.addEventListener("click", () => {
  els.urlsInput.value = "";
  updateUrlBadge();
  setFeedback("", "");
});

els.btnEnqueue.addEventListener("click", enqueueLinks);

for (const ctrl of [
  els.quality,
  els.container,
  els.expandPlaylists,
  els.skipExisting,
  els.subtitles,
  els.embedThumbnail,
]) {
  ctrl.addEventListener("change", () => saveSettings(true));
}

els.concurrency.addEventListener("input", () => {
  els.concurrencyValue.textContent = `${els.concurrency.value} at once`;
  saveSettings(false);
});

els.outputDir.addEventListener("change", () => saveSettings(true));

els.btnPickFolder.addEventListener("click", async () => {
  const res = await fetch("/api/system/pick-folder", { method: "POST" });
  const data = await res.json();
  if (data.path) {
    els.outputDir.value = data.path;
    await saveSettings(true);
  }
});

els.btnOpenFolder.addEventListener("click", async () => {
  await fetch(`/api/system/open-folder?path=${encodeURIComponent(els.outputDir.value)}`, {
    method: "POST",
  });
});

document.querySelectorAll(".tab[data-filter]").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    state.filter = tab.dataset.filter;
    renderQueue();
  });
});

els.btnRetryFailed.addEventListener("click", async () => {
  await fetch("/api/downloads/actions/retry-failed", { method: "POST" });
});

els.btnCancelAll.addEventListener("click", async () => {
  await fetch("/api/downloads/actions/cancel-all", { method: "POST" });
});

els.btnClearFinished.addEventListener("click", async () => {
  await fetch("/api/downloads/actions/clear-finished", { method: "POST" });
});

els.queueList.addEventListener("click", handleQueueAction);

updateUrlBadge();
connectSSE();
