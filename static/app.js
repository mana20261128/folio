const state = {
  files: [],
  optimistic: [],
  results: null,
  query: "",
  error: "",
  dismissed: new Set(),
  pendingDelete: null,
  viewer: null,
  limits: null,
  persistence: "disabled",
  ocrReady: true,
  timer: null,
  searchSeq: 0,
};

const $ = (id) => document.getElementById(id);
const STATUS_LABEL = {
  uploading: "Uploading",
  queued: "Queued",
  downloading: "Downloading",
  extracting: "Reading text",
  ocr: "Reading scan",
  indexing: "Indexing",
  ready: "Ready",
  error: "Failed",
};
const BUSY = new Set(["uploading", "queued", "downloading", "extracting", "ocr", "indexing"]);

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
  return (n / (1024 * 1024)).toFixed(1) + " MB";
}

function sourceLabel(source) {
  if (!source) return "";
  if (source.startsWith("gdrive")) return "Google Drive";
  if (source.startsWith("onedrive")) return "OneDrive";
  return "Upload";
}

function ago(iso) {
  if (!iso) return "";
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (Number.isNaN(seconds) || seconds < 45) return "just now";
  if (seconds < 3600) return Math.round(seconds / 60) + " min ago";
  if (seconds < 86400) return Math.round(seconds / 3600) + " hr ago";
  return Math.round(seconds / 86400) + " d ago";
}

async function loadHealth() {
  try {
    const res = await fetch("/api/health");
    if (!res.ok) return;
    const data = await res.json();
    state.limits = data.limits;
    state.persistence = data.persistence;
    state.ocrReady = data.ocr_ready !== false;
    const mb = Math.round((data.limits?.max_upload_bytes || 0) / (1024 * 1024));
    const pages = data.limits?.max_pages;
    if (mb && pages) {
      $("fine-print").textContent =
        `Everyone who opens this app shares one library. Up to ${mb} MB and ${pages} pages per PDF.`;
    }
    $("persist-note").textContent =
      data.persistence === "enabled"
        ? "Saved across restarts."
        : "Stored on this server only.";
    if (!state.ocrReady) {
      state.error = "OCR is not available, so scanned pages cannot be read.";
    }
  } catch {
    /* the page still works if health is briefly unreachable */
  }
}

async function refreshFiles() {
  try {
    const res = await fetch("/api/files");
    if (res.ok) {
      const data = await res.json();
      state.files = data.files || [];
      render();
    }
  } catch {
    /* keep the last list */
  } finally {
    schedulePoll();
  }
}

function schedulePoll() {
  clearTimeout(state.timer);
  const busy = state.files.some((file) => BUSY.has(file.status)) || state.optimistic.length > 0;
  const delay = document.hidden ? 12000 : busy ? 800 : 4000;
  state.timer = setTimeout(refreshFiles, delay);
}

function render() {
  const searching = state.results !== null;
  document.body.classList.toggle("is-results", searching);
  renderReady();
  renderError();
  renderActivity();
  renderResults();
  renderLibrary();
}

function renderReady() {
  const files = state.files;
  const ready = files.filter((file) => file.status === "ready").length;
  const busy = files.filter((file) => BUSY.has(file.status)).length + state.optimistic.length;
  const line = $("ready-line");
  if (busy) line.textContent = busy === 1 ? "Indexing 1 document…" : `Indexing ${busy} documents…`;
  else if (ready === 0) line.textContent = "Nothing on the shelf yet.";
  else line.textContent = ready === 1 ? "1 document ready to search." : `${ready} documents ready to search.`;
  const count = $("library-count");
  count.textContent = String(files.length);
  count.classList.toggle("is-busy", busy > 0);
}

function renderError() {
  const el = $("form-error");
  if (!state.error) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = state.error;
}

function jobCard(file) {
  const card = document.createElement("article");
  card.className = "job";
  const top = document.createElement("div");
  top.className = "job-top";
  const title = document.createElement("h3");
  title.textContent = file.filename;
  const pill = document.createElement("span");
  pill.className = "pill " + (file.status || "queued");
  pill.textContent = STATUS_LABEL[file.status] || file.status;
  top.append(title, pill);
  card.append(top);
  if (file.status !== "error") {
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.setAttribute("role", "progressbar");
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", "100");
    bar.setAttribute("aria-valuenow", String(file.progress || 0));
    const fill = document.createElement("span");
    fill.style.width = Math.max(4, Math.min(100, file.progress || 0)) + "%";
    bar.append(fill);
    card.append(bar);
  }
  const detail = document.createElement("p");
  detail.className = "job-detail";
  detail.textContent = file.status === "error" ? file.error || "Could not read this PDF" : file.detail || "";
  card.append(detail);
  return card;
}

function renderActivity() {
  const host = $("activity");
  host.replaceChildren();
  const items = [
    ...state.optimistic,
    ...state.files.filter((file) => {
      if (state.dismissed.has(file.id)) return false;
      return BUSY.has(file.status) || file.status === "error";
    }),
  ];
  for (const file of items) host.append(jobCard(file));
}

function renderResults() {
  const section = $("results");
  const list = $("result-list");
  const empty = $("empty-results");
  const meta = $("results-meta");
  if (state.results === null) {
    section.hidden = true;
    return;
  }
  section.hidden = false;
  const data = state.results;
  const noun = data.total === 1 ? "page" : "pages";
  meta.textContent = data.total
    ? `${data.total} ${noun} · ${data.took_ms} ms`
    : `No pages · ${data.took_ms} ms`;
  list.replaceChildren();
  if (!data.results.length) {
    empty.hidden = false;
    empty.textContent = `Nothing matched “${data.query}”. Try fewer words, or a shorter Thai phrase.`;
    return;
  }
  empty.hidden = true;
  for (const hit of data.results) list.append(resultButton(hit));
}

function resultButton(hit) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "hit";
  const body = document.createElement("span");
  body.className = "hit-body";
  const row = document.createElement("span");
  row.className = "hit-title-row";
  const title = document.createElement("span");
  title.className = "hit-title";
  title.textContent = hit.filename;
  row.append(title);
  if (hit.method === "ocr") {
    const flag = document.createElement("span");
    flag.className = "flag";
    flag.textContent = "Scanned";
    row.append(flag);
  }
  const snippet = document.createElement("span");
  snippet.className = "snippet";
  snippet.innerHTML = hit.snippet || "";
  body.append(row, snippet);
  const chip = document.createElement("span");
  chip.className = "page-chip";
  chip.textContent = hit.method === "filename" ? "File" : `Page ${hit.page}`;
  button.append(body, chip);
  button.addEventListener("click", () => openViewer(hit));
  return button;
}

function renderLibrary() {
  const host = $("drawer-body");
  host.replaceChildren();
  if (!state.files.length) {
    const empty = document.createElement("p");
    empty.className = "empty-library";
    empty.textContent = "The shelf is empty. Drop a PDF to add the first one.";
    host.append(empty);
    return;
  }
  const ranked = [...state.files].sort((a, b) => {
    const score = (file) => (file.status === "error" ? 1 : BUSY.has(file.status) ? 0 : 2);
    return score(a) - score(b);
  });
  for (const file of ranked) host.append(fileRow(file));
}

function fileRow(file) {
  const row = document.createElement("article");
  row.className = "file-row";
  const top = document.createElement("div");
  top.className = "file-top";
  const name = document.createElement("h3");
  name.className = "file-name";
  name.textContent = file.filename;
  const pill = document.createElement("span");
  pill.className = "pill " + file.status;
  pill.textContent = STATUS_LABEL[file.status] || file.status;
  top.append(name, pill);
  const meta = document.createElement("p");
  meta.className = "file-meta";
  const bits = [sourceLabel(file.source), formatBytes(file.size_bytes)];
  if (file.page_count) {
    bits.push(file.page_count === 1 ? "1 page" : `${file.page_count} pages`);
  }
  if (file.ocr_pages) bits.push(file.ocr_pages === 1 ? "1 scanned" : `${file.ocr_pages} scanned`);
  if (file.created_at) bits.push(ago(file.created_at));
  meta.textContent = bits.filter(Boolean).join(" · ");
  const extra = document.createElement("p");
  extra.className = "file-meta";
  extra.textContent = file.status === "error" ? file.error || "" : file.detail || "";
  const actions = document.createElement("div");
  actions.className = "file-actions";
  if (file.status === "ready") {
    const open = document.createElement("button");
    open.type = "button";
    open.textContent = "Open";
    open.addEventListener("click", () =>
      openViewer({
        file_id: file.id,
        filename: file.filename,
        page: 1,
        page_count: file.page_count,
      })
    );
    actions.append(open);
  }
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "danger";
  const confirming = state.pendingDelete === file.id;
  remove.textContent = confirming ? "Confirm remove" : "Remove";
  remove.addEventListener("click", () => onDelete(file, confirming));
  actions.append(remove);
  row.append(top, meta);
  if (extra.textContent) row.append(extra);
  row.append(actions);
  return row;
}

async function onDelete(file, confirming) {
  if (!confirming) {
    state.pendingDelete = file.id;
    renderLibrary();
    return;
  }
  state.pendingDelete = null;
  const res = await fetch(`/api/files/${file.id}`, { method: "DELETE" });
  if (!res.ok && res.status !== 204) {
    state.error = "Could not remove that file.";
  }
  await refreshFiles();
}

function openViewer(hit) {
  const page = hit.page || 1;
  state.viewer = hit;
  $("viewer").hidden = false;
  $("viewer-name").textContent = hit.filename;
  const total = hit.page_count ? ` of ${hit.page_count}` : "";
  $("viewer-page").textContent = hit.method === "filename" ? "Matched the file name" : `Page ${page}${total}`;
  const href = `/api/files/${hit.file_id}/pdf?page=${page}#page=${page}`;
  $("viewer-open").href = href;
  const frame = $("viewer-frame");
  frame.src = "about:blank";
  frame.src = href;
  $("viewer-close").focus();
}

function closeViewer() {
  state.viewer = null;
  $("viewer").hidden = true;
  $("viewer-frame").src = "about:blank";
}

function openLibrary() {
  $("drawer").hidden = false;
  $("backdrop").hidden = false;
  $("library-btn").setAttribute("aria-expanded", "true");
  $("drawer-close").focus();
}

function closeLibrary() {
  $("drawer").hidden = true;
  $("backdrop").hidden = true;
  $("library-btn").setAttribute("aria-expanded", "false");
}

async function runSearch(query) {
  const seq = ++state.searchSeq;
  $("search-btn").textContent = "Searching";
  try {
    const res = await fetch("/api/search?" + new URLSearchParams({ q: query, limit: "20" }));
    const data = await res.json();
    if (seq !== state.searchSeq) return;
    if (!res.ok) {
      state.results = { query, total: 0, took_ms: 0, results: [] };
      state.error = data.detail || "Search failed.";
    } else {
      state.results = data;
      if (!state.error.startsWith("OCR")) state.error = "";
    }
  } catch {
    if (seq !== state.searchSeq) return;
    state.error = "Could not reach Folio. Try again.";
  } finally {
    if (seq === state.searchSeq) {
      $("search-btn").textContent = "Search";
      render();
    }
  }
}

function setQuery(query) {
  const cleaned = query.trim();
  state.query = cleaned;
  const url = new URL(location.href);
  if (cleaned) url.searchParams.set("q", cleaned);
  else url.searchParams.delete("q");
  history.replaceState(null, "", url);
  if (cleaned.length < 2) {
    state.results = null;
    state.searchSeq++;
    render();
    return;
  }
  runSearch(cleaned);
}

async function addFiles(fileList) {
  const list = [...fileList].filter(Boolean);
  if (!list.length) return;
  const locals = list.map((file) => ({
    localId: crypto.randomUUID(),
    filename: file.name,
    status: "uploading",
    progress: 12,
    detail: "Uploading…",
  }));
  state.optimistic.push(...locals);
  state.error = "";
  render();
  const body = new FormData();
  for (const file of list) body.append("files", file);
  try {
    const res = await fetch("/api/upload", { method: "POST", body });
    const data = await res.json().catch(() => ({}));
    const messages = [];
    for (const err of data.errors || []) messages.push(`${err.filename}: ${err.error}`);
    for (const file of data.added || []) {
      if (file.duplicate) messages.push(`${file.filename} is already on the shelf.`);
    }
    if (!res.ok && !messages.length) messages.push(data.detail || "Could not add those files.");
    state.error = messages.join(" ");
  } catch {
    state.error = "Could not upload those files.";
  } finally {
    const ids = new Set(locals.map((item) => item.localId));
    state.optimistic = state.optimistic.filter((item) => !ids.has(item.localId));
    await refreshFiles();
  }
}

async function addLink(url) {
  const cleaned = url.trim();
  if (!cleaned) return;
  state.error = "";
  state.optimistic.push({
    localId: "link",
    filename: "Shared link",
    status: "downloading",
    progress: 8,
    detail: "Sending the link…",
  });
  render();
  try {
    const res = await fetch("/api/links", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: cleaned }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) state.error = data.detail || "Could not add that link.";
    else {
      $("link-input").value = "";
      $("drawer-link").value = "";
    }
  } catch {
    state.error = "Could not add that link.";
  } finally {
    state.optimistic = state.optimistic.filter((item) => item.localId !== "link");
    await refreshFiles();
  }
}

function hasFiles(event) {
  return [...(event.dataTransfer?.types || [])].includes("Files");
}

let dragDepth = 0;
window.addEventListener("dragenter", (event) => {
  if (!hasFiles(event)) return;
  dragDepth += 1;
  document.body.classList.add("is-drag");
});
window.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) document.body.classList.remove("is-drag");
});
window.addEventListener("dragover", (event) => {
  if (hasFiles(event)) event.preventDefault();
});
window.addEventListener("drop", (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault();
  dragDepth = 0;
  document.body.classList.remove("is-drag");
  addFiles(event.dataTransfer.files);
});

$("file-input").addEventListener("change", () => {
  addFiles($("file-input").files);
  $("file-input").value = "";
});
function browse() {
  $("file-input").click();
}
$("drop").addEventListener("click", browse);
$("drop").addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    browse();
  }
});
$("drawer-browse").addEventListener("click", browse);

$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  setQuery($("q").value);
});
let debounce;
$("q").addEventListener("input", () => {
  clearTimeout(debounce);
  const value = $("q").value;
  if (!value.trim()) {
    setQuery("");
    return;
  }
  debounce = setTimeout(() => setQuery(value), 280);
});

$("link-form").addEventListener("submit", (event) => {
  event.preventDefault();
  addLink($("link-input").value);
});
$("drawer-link-form").addEventListener("submit", (event) => {
  event.preventDefault();
  addLink($("drawer-link").value);
});

$("library-btn").addEventListener("click", () => {
  if ($("drawer").hidden) openLibrary();
  else closeLibrary();
});
$("results-add").addEventListener("click", openLibrary);
$("drawer-close").addEventListener("click", closeLibrary);
$("backdrop").addEventListener("click", () => {
  closeLibrary();
  closeViewer();
});
$("viewer-close").addEventListener("click", closeViewer);
$("brand").addEventListener("click", (event) => {
  event.preventDefault();
  $("q").value = "";
  setQuery("");
  closeViewer();
  closeLibrary();
  window.scrollTo({ top: 0, behavior: "smooth" });
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (!$("viewer").hidden) closeViewer();
    else closeLibrary();
    return;
  }
  if (event.key === "/" && document.activeElement?.tagName !== "INPUT") {
    event.preventDefault();
    $("q").focus();
  }
});
document.addEventListener("visibilitychange", schedulePoll);

const initial = new URL(location.href).searchParams.get("q") || "";
if (initial) {
  $("q").value = initial;
  setQuery(initial);
}
loadHealth().then(render);
refreshFiles();
