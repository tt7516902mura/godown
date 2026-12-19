const TEXT = {
  checking: "Checking contents...",
  manifest_received: "Received...",
  err_no_connection: "Couldn't connect to the server.",
  err_start_failed: "Failed to start",
  err_check_failed: "Failed to check contents",
  err_no_selection: "Select at least one file",
  err_generic: "Something went wrong. Check the log above.",
  err_lost_connection: "Connection is unstable. Reconnecting...",
  err_gave_up: "Couldn't reach the server. Please try again later.",
  download_button: "Download!",
};

const STATUS_LABELS = {
  idle: "Idle",
  running: "Receiving",
  done: "Delivered",
  error: "Failed",
};

const ICONS = {
  image:
    '<svg viewBox="0 0 24 24" fill="none"><rect x="3" y="4" width="18" height="16" rx="1" stroke="currentColor" stroke-width="1.4"/><circle cx="8.5" cy="9.5" r="1.5" stroke="currentColor" stroke-width="1.4"/><path d="M21 16l-5.5-5.5L4 21" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>',
  video:
    '<svg viewBox="0 0 24 24" fill="none"><rect x="3" y="5" width="14" height="14" rx="1" stroke="currentColor" stroke-width="1.4"/><path d="M17 9.5L21 7v10l-4-2.5" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>',
  audio:
    '<svg viewBox="0 0 24 24" fill="none"><path d="M9 18V6l10-2v12" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><circle cx="6.5" cy="18" r="2.5" stroke="currentColor" stroke-width="1.4"/><circle cx="16.5" cy="16" r="2.5" stroke="currentColor" stroke-width="1.4"/></svg>',
  archive:
    '<svg viewBox="0 0 24 24" fill="none"><rect x="4" y="4" width="16" height="16" rx="1" stroke="currentColor" stroke-width="1.4"/><path d="M9 4v16M12 8h2M12 12h2M12 16h2" stroke="currentColor" stroke-width="1.4"/></svg>',
  document:
    '<svg viewBox="0 0 24 24" fill="none"><path d="M6 3h9l4 4v14H6z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><path d="M14 3v5h5" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><path d="M9 13h6M9 17h6" stroke="currentColor" stroke-width="1.4"/></svg>',
  generic:
    '<svg viewBox="0 0 24 24" fill="none"><path d="M6 3h9l4 4v14H6z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><path d="M14 3v5h5" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>',
};

function iconKeyFor(mimetype, name) {
  const mime = (mimetype || "").toLowerCase();
  if (mime.startsWith("image/")) return "image";
  if (mime.startsWith("video/")) return "video";
  if (mime.startsWith("audio/")) return "audio";
  if (mime === "application/pdf" || mime.startsWith("text/")) return "document";
  if (/zip|rar|7z|tar|gzip/.test(mime)) return "archive";

  const ext = (name.split(".").pop() || "").toLowerCase();
  if (["jpg", "jpeg", "png", "gif", "webp", "bmp", "svg"].includes(ext)) return "image";
  if (["mp4", "mkv", "mov", "avi", "webm"].includes(ext)) return "video";
  if (["mp3", "wav", "flac", "m4a", "ogg"].includes(ext)) return "audio";
  if (["pdf", "txt", "doc", "docx"].includes(ext)) return "document";
  if (["zip", "rar", "7z", "tar", "gz"].includes(ext)) return "archive";
  return "generic";
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 KB";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i += 1;
  }
  return `${value.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

const checkForm = document.getElementById("checkForm");
const usePasswordEl = document.getElementById("usePassword");
const passwordEl = document.getElementById("password");
const urlEl = document.getElementById("url");
const checkBtn = document.getElementById("checkBtn");
const statusChip = document.getElementById("statusChip");
const fileListSection = document.getElementById("fileListSection");
const fileListEl = document.getElementById("fileList");
const selectAllEl = document.getElementById("selectAll");
const selectionSummaryEl = document.getElementById("selectionSummary");
const sortButtons = document.querySelectorAll(".sort-btn");
const startBtn = document.getElementById("startBtn");
const zipNameEl = document.getElementById("zipName");
const progressSection = document.getElementById("progressSection");
const progressLabelEl = document.getElementById("progressLabel");
const progressPercentEl = document.getElementById("progressPercent");
const progressTrack = document.getElementById("progressTrack");
const progressFill = document.getElementById("progressFill");
const manifest = document.getElementById("manifest");
const manifestList = document.getElementById("manifestList");
const resultSection = document.getElementById("resultSection");

let currentListing = null; // { listing_id, files: [{id, name, size, mimetype, has_thumbnail, rel_dir}] }
const selectedIds = new Set();

// Sort state for the file list. key === null keeps the order returned by the server.
const sortState = { key: null, dir: "asc" };
const nameCollator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

usePasswordEl.addEventListener("change", () => {
  passwordEl.classList.toggle("hidden", !usePasswordEl.checked);
});

function setStatus(state) {
  statusChip.dataset.state = state;
  statusChip.textContent = STATUS_LABELS[state];
}

function renderManifest(lines) {
  manifestList.innerHTML = "";
  lines.forEach((line) => {
    const li = document.createElement("li");
    li.textContent = line;
    manifestList.appendChild(li);
  });
  manifest.scrollTop = manifest.scrollHeight;
}

async function parseJsonSafe(res) {
  try {
    return await res.json();
  } catch (e) {
    return null;
  }
}

function showFatalError(message) {
  setStatus("error");
  resultSection.classList.remove("hidden");
  resultSection.className = "stamp error";
  resultSection.textContent = message;
  startBtn.disabled = false;
  checkBtn.disabled = false;
}

// ---------------- Progress bar ----------------

function renderProgress({ percent, label, state }) {
  const value = Math.max(0, Math.min(100, Math.round(percent)));
  progressSection.classList.remove("hidden");
  progressSection.dataset.state = state;
  progressLabelEl.textContent = label;
  progressPercentEl.textContent = `${value}%`;
  progressFill.style.width = `${value}%`;
  progressTrack.setAttribute("aria-valuenow", String(value));
}

function progressLabelFor(progress, status) {
  if (status === "error") return STATUS_LABELS.error;
  if (status === "done") return "Ready";
  if (progress.phase === "zipping") return "Creating ZIP";
  if (progress.file_index > 0) return `Downloading files (${progress.file_index}/${progress.files_total})`;
  return "Starting";
}

// ---------------- Step 1: check contents (fetch the file list) ----------------

function displayPath(file) {
  return file.rel_dir ? `${file.rel_dir}/${file.name}` : file.name;
}

function sortedFiles() {
  const files = currentListing.files.slice();
  if (!sortState.key) return files;

  const sign = sortState.dir === "asc" ? 1 : -1;
  files.sort((a, b) => {
    const byName = nameCollator.compare(displayPath(a), displayPath(b));
    if (sortState.key === "name") return sign * byName;
    const bySize = (a.size || 0) - (b.size || 0);
    return bySize !== 0 ? sign * bySize : byName; // equal sizes fall back to A-Z
  });
  return files;
}

function updateSortButtons() {
  sortButtons.forEach((btn) => {
    const active = sortState.key === btn.dataset.sort;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
    btn.querySelector(".sort-arrow").textContent = active ? (sortState.dir === "asc" ? "↑" : "↓") : "";
  });
}

sortButtons.forEach((btn) => {
  btn.addEventListener("click", () => {
    if (!currentListing) return;
    const key = btn.dataset.sort;
    if (sortState.key === key) {
      sortState.dir = sortState.dir === "asc" ? "desc" : "asc";
    } else {
      sortState.key = key;
      sortState.dir = key === "size" ? "desc" : "asc"; // biggest first for size, A-Z for name
    }
    updateSortButtons();
    renderRows();
    fileListEl.scrollTop = 0;
  });
});

function renderFileList(files) {
  selectedIds.clear();
  files.forEach((file) => selectedIds.add(file.id));
  sortState.key = null;
  sortState.dir = "asc";

  updateSortButtons();
  renderRows();
  fileListSection.classList.remove("hidden");
}

// Rebuilds the rows in the current sort order. The selection is kept in selectedIds.
function renderRows() {
  const totalCount = currentListing.files.length;
  fileListEl.innerHTML = "";

  sortedFiles().forEach((file) => {
    const li = document.createElement("li");
    li.className = "file-row";

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = selectedIds.has(file.id);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) {
        selectedIds.add(file.id);
      } else {
        selectedIds.delete(file.id);
      }
      syncSelectAllState(totalCount);
      updateSelectionSummary();
    });

    const thumbWrap = document.createElement("div");
    thumbWrap.className = "file-thumb";
    const iconKey = iconKeyFor(file.mimetype, file.name);

    if (file.has_thumbnail) {
      const img = document.createElement("img");
      img.src = `/api/thumbnail/${currentListing.listing_id}/${file.id}`;
      img.alt = "";
      img.loading = "lazy";
      img.addEventListener("error", () => {
        thumbWrap.innerHTML = ICONS[iconKey];
      });
      thumbWrap.appendChild(img);
    } else {
      thumbWrap.innerHTML = ICONS[iconKey];
    }

    const meta = document.createElement("div");
    meta.className = "file-meta";
    const nameEl = document.createElement("div");
    nameEl.className = "file-name";
    nameEl.textContent = displayPath(file);
    const sizeEl = document.createElement("div");
    sizeEl.className = "file-size";
    sizeEl.textContent = formatBytes(file.size);
    meta.appendChild(nameEl);
    meta.appendChild(sizeEl);

    li.appendChild(checkbox);
    li.appendChild(thumbWrap);
    li.appendChild(meta);
    fileListEl.appendChild(li);
  });

  syncSelectAllState(totalCount);
  updateSelectionSummary();
}

function syncSelectAllState(totalCount) {
  selectAllEl.checked = selectedIds.size === totalCount;
  selectAllEl.indeterminate = selectedIds.size > 0 && selectedIds.size < totalCount;
}

function updateSelectionSummary() {
  if (!currentListing) return;
  const totalSize = currentListing.files
    .filter((f) => selectedIds.has(f.id))
    .reduce((sum, f) => sum + (f.size || 0), 0);
  selectionSummaryEl.textContent = `${selectedIds.size} selected (${formatBytes(totalSize)})`;
  startBtn.disabled = selectedIds.size === 0;
}

selectAllEl.addEventListener("change", () => {
  if (!currentListing) return;
  const checkboxes = fileListEl.querySelectorAll("input[type=checkbox]");
  if (selectAllEl.checked) {
    currentListing.files.forEach((f) => selectedIds.add(f.id));
    checkboxes.forEach((cb) => {
      cb.checked = true;
    });
  } else {
    selectedIds.clear();
    checkboxes.forEach((cb) => {
      cb.checked = false;
    });
  }
  updateSelectionSummary();
});

checkForm.addEventListener("submit", async (event) => {
  event.preventDefault();

  const url = urlEl.value.trim();
  if (!url) {
    urlEl.focus();
    return;
  }

  checkBtn.disabled = true;
  fileListSection.classList.add("hidden");
  resultSection.classList.add("hidden");
  progressSection.classList.add("hidden");
  manifest.classList.add("hidden");
  setStatus("running");
  statusChip.textContent = TEXT.checking;

  const body = {
    url,
    password: usePasswordEl.checked ? passwordEl.value : null,
  };

  let res;
  try {
    res = await fetch("/api/list", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (e) {
    checkBtn.disabled = false;
    showFatalError(TEXT.err_no_connection);
    return;
  }

  const data = await parseJsonSafe(res);
  checkBtn.disabled = false;

  if (!res.ok || !data) {
    showFatalError((data && data.error) || TEXT.err_check_failed);
    return;
  }

  setStatus("idle");
  currentListing = data;
  zipNameEl.value = data.content_id || "";
  renderFileList(data.files);
});

// ---------------- Step 2: download the selected files ----------------

async function pollStatus(jobId, failCount = 0) {
  let res;
  try {
    res = await fetch(`/api/status/${jobId}`);
  } catch (e) {
    if (failCount < 6) {
      renderManifest([TEXT.err_lost_connection]);
      setTimeout(() => pollStatus(jobId, failCount + 1), 1500);
      return;
    }
    showFatalError(TEXT.err_gave_up);
    return;
  }

  const job = await parseJsonSafe(res);
  if (!res.ok || !job || job.error) {
    if (failCount < 6) {
      setTimeout(() => pollStatus(jobId, failCount + 1), 1500);
      return;
    }
    showFatalError(TEXT.err_gave_up);
    return;
  }

  renderManifest(job.log || []);

  const progress = job.progress || { phase: "downloading", percent: 0, file_index: 0, files_total: 0 };
  renderProgress({
    percent: progress.percent,
    label: progressLabelFor(progress, job.status),
    state: job.status === "done" ? "done" : job.status === "error" ? "error" : "running",
  });

  if (job.status === "running") {
    setTimeout(() => pollStatus(jobId, 0), 500);
    return;
  }

  startBtn.disabled = false;
  resultSection.classList.remove("hidden");

  if (job.status === "done") {
    setStatus("done");
    resultSection.className = "stamp ok";
    resultSection.innerHTML = "";
    const link = document.createElement("a");
    link.href = `/download/${jobId}`;
    link.className = "download-link";
    link.textContent = TEXT.download_button;
    resultSection.appendChild(link);
  } else {
    setStatus("error");
    resultSection.className = "stamp error";
    resultSection.textContent = TEXT.err_generic;
  }
}

startBtn.addEventListener("click", async () => {
  if (!currentListing || selectedIds.size === 0) {
    showFatalError(TEXT.err_no_selection);
    return;
  }

  startBtn.disabled = true;
  setStatus("running");
  manifest.classList.remove("hidden");
  resultSection.classList.add("hidden");
  renderProgress({ percent: 0, label: "Starting", state: "running" });
  renderManifest([TEXT.manifest_received]);

  const body = {
    listing_id: currentListing.listing_id,
    selected_ids: Array.from(selectedIds),
    zip_name: zipNameEl.value.trim(),
  };

  let res;
  try {
    res = await fetch("/api/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (e) {
    showFatalError(TEXT.err_no_connection);
    return;
  }

  const data = await parseJsonSafe(res);

  if (!res.ok || !data) {
    showFatalError((data && data.error) || TEXT.err_start_failed);
    return;
  }

  if (!data.job_id) {
    showFatalError(TEXT.err_start_failed);
    return;
  }

  pollStatus(data.job_id);
});

setStatus("idle");
