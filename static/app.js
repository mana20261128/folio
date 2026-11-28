const state = {
  files: [],
  optimistic: [],
  results: null,
  query: "",
  error: "",
  dismissed: new Set(),
  selected: new Set(),
  filter: "",
  confirm: null,
  viewer: null,
  limits: null,
  persistence: "disabled",
  ocrReady: true,
  lang: "en",
  timer: null,
  searchSeq: 0,
};

const $ = (id) => document.getElementById(id);
let STRINGS = { en: {}, th: {} };
const BUSY = new Set(["uploading", "queued", "downloading", "extracting", "ocr", "indexing"]);

function t(key, vars) {
  const table = STRINGS[state.lang] || STRINGS.en || {};
  let text = table[key];
  if (text == null) text = (STRINGS.en || {})[key];
  if (text == null) text = key;
  if (vars) {
    for (const [name, value] of Object.entries(vars)) {
      text = text.replaceAll("{" + name + "}", String(value));
    }
  }
  return text;
}

function detectLanguage() {
  try {
    const saved = localStorage.getItem("folio.lang");
    if (saved === "en" || saved === "th") return saved;
  } catch {
    /* private mode */
  }
  const list = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || ""];
  for (const raw of list) {
    const code = String(raw || "").toLowerCase();
    if (code.startsWith("th")) return "th";
    if (code.startsWith("en")) return "en";
  }
  return "en";
}

function statusLabel(file) {
  if (file.status === "ocr") {
    const match = /^OCR page (\d+) of (\d+)$/.exec(file.detail || "");
    if (match) return t("status.ocrPage", { current: match[1], total: match[2] });
    return t("status.ocr");
  }
  const key = "status." + (file.status || "queued");
  const label = t(key);
  return label === key ? t("status.queued") : label;
}

function indexingCount() {
  return state.files.filter((file) => BUSY.has(file.status)).length + state.optimistic.length;
}

function indexingNote(count) {
  if (count === 1) return t("note.one");
  if (count > 1) return t("note.many", { count });
  return "";
}

function summaryText() {
  const ready = state.files.filter((file) => file.status === "ready").length;
  const indexing = indexingCount();
  const failed = state.files.filter((file) => file.status === "error").length;
  const parts = [];
  if (ready) parts.push(t("summary.ready", { count: ready }));
  if (indexing) parts.push(t("summary.indexing", { count: indexing }));
  if (failed) parts.push(t("summary.failed", { count: failed }));
  return parts.join(" · ");
}

function localize(message) {
  if (!message) return "";
  const rules = [
    [/^(.*) is larger than the (.*) limit$/, (m) => t("error.tooBig", { name: m[1], limit: m[2] })],
    [/^(.*) is not a PDF$/, (m) => t("error.namedNotPdf", { name: m[1] })],
    [/^This PDF has (\d+) pages\. The limit is (\d+)\.$/, (m) => t("error.tooManyPages", { count: m[1], limit: m[2] })],
    [/^This PDF is already in the library as (.+)$/, (m) => t("error.duplicateNamed", { name: m[1] })],
    [/^The library already has (\d+) files\. Delete one and try again\.$/, (m) => t("error.tooManyFiles", { count: m[1] })],
    [/^Refusing to download from (.+)$/, (m) => t("error.refusingHost", { host: m[1] })],
    [/^Scanned pages need Tesseract/, () => t("error.noOcrData")],
    [/^No PDF files were found in that folder/, () => t("error.noPdfsInFolder")],
    [/^Paste a public Google Drive or OneDrive link\. Other/, () => t("error.onlyShareLinks")],
    [/^That is a Google Docs/, () => t("error.googleDocs")],
    [/^Google Drive did not return a PDF/, () => t("error.driveNoPdf")],
    [/^Could not open that Google Drive folder/, () => t("error.driveFolder")],
    [/^OneDrive refused that link/, () => t("error.onedriveRefused")],
  ];
  for (const [pattern, build] of rules) {
    const match = message.match(pattern);
    if (match) return build(match);
  }
  const exact = {
    "File not found": "error.notFound",
    "Only a failed file can be retried": "error.retryOnlyFailed",
    "The PDF is gone. Add it again.": "error.pdfGone",
    "Choose files to delete": "error.chooseDelete",
    "Delete fewer files at a time": "error.tooManyDelete",
    "Choose a PDF to add": "error.choosePdf",
    "The library is full. Delete a file and try again.": "error.libraryFull",
    "That query is too long": "error.queryLong",
    "Type at least 2 characters": "error.queryShort",
    "This PDF is password-protected": "error.password",
    "This PDF has no pages": "error.noPages",
    "That file is not a PDF": "error.notPdf",
    "The PDF is no longer on disk": "error.missingDisk",
    "Could not read this PDF": "error.couldNotRead",
    "Paste a Google Drive or OneDrive link": "error.pasteLink",
    "That link is too long": "error.linkLong",
    "Only http and https links can be added": "error.httpOnly",
    "Links with a username or password in them are not allowed": "error.noCredentials",
    "That link does not point at a site": "error.noHost",
    "That address is not a public share link": "error.notPublic",
    "Could not find a file id in that Google Drive link": "error.noDriveId",
    "Could not find a Google Drive file id in that link": "error.noDriveFile",
    "That file is larger than the 50 MB limit": "error.tooBig50",
    "The download was empty": "error.emptyDownload",
    "That download is not a PDF": "error.downloadNotPdf",
    "The shared file did not download as a PDF": "error.sharedNotPdf",
    "OneDrive did not return a PDF for that link": "error.onedriveNotPdf",
    "OneDrive returned an unexpected response": "error.onedriveUnexpected",
    "That OneDrive link is a folder, not a single PDF": "error.onedriveFolder",
    "Those PDFs are already in the library.": "error.alreadyAll",
    "That link is a folder. Add it again so the PDFs inside can be listed.": "error.folderAgain",
    "Search failed.": "error.searchFailed",
  };
  if (exact[message]) return t(exact[message]);
  return message;
}

function localizeDetail(detail) {
  if (!detail) return "";
  const ocr = detail.match(/^OCR page (\d+) of (\d+)$/);
  if (ocr) return t("status.ocrPage", { current: ocr[1], total: ocr[2] });
  const pages = detail.match(/^(\d+) pages? indexed(?: · (\d+) scanned)?(?: · could not read page (.+))?$/);
  if (pages) {
    let text = Number(pages[1]) === 1 ? t("detail.onePage") : t("detail.pages", { count: pages[1] });
    if (pages[2]) text += t("detail.scannedSuffix", { count: pages[2] });
    if (pages[3]) text += t("detail.unreadable", { pages: pages[3] });
    return text;
  }
  const known = {
    Queued: "status.queued",
    Downloading: "status.downloading",
    "Reading text": "status.extracting",
    Indexing: "status.indexing",
    "Listing shared folder": "detail.listing",
    "Uploading…": "status.uploading",
    "Sending the link…": "detail.sending",
  };
  if (known[detail]) return t(known[detail]);
  const batch = detail.match(/^Downloading (\d+) of (\d+)$/);
  if (batch) return t("detail.downloadingN", { current: batch[1], total: batch[2] });
  return localize(detail);
}

function errorText() {
  const error = state.error;
  if (!error) return "";
  if (typeof error === "string") return localize(error);
  if (error.key) return t(error.key, error.vars);
  const lines = [];
  for (const line of error.lines || []) lines.push(`${line.name}: ${localize(line.server)}`);
  for (const name of error.dups || []) lines.push(t("error.alreadyShelf", { name }));
  if (!lines.length && error.server) return localize(error.server);
  if (!lines.length && error.fallback) return t(error.fallback);
  return lines.join(" ");
}

function applyChrome() {
  document.title = t("meta.title");
  const description = document.querySelector('meta[name="description"]');
  if (description) description.setAttribute("content", t("meta.description"));
  document.documentElement.lang = state.lang === "th" ? "th" : "en";
  $("hero-title").textContent = t("hero.title");
  $("lede").textContent = t("hero.lede");
  $("search-label").textContent = t("search.label");
  $("q").placeholder = t("search.placeholder");
  if ($("search-btn").textContent !== t("search.searching")) $("search-btn").textContent = t("search.button");
  $("drop-title").textContent = t("drop.title");
  $("drop-or").textContent = t("drop.or");
  $("browse-label").textContent = t("drop.browse");
  $("drag-label").textContent = t("drag.drop");
  $("link-label").textContent = t("link.label");
  $("link-input").placeholder = t("link.placeholder");
  $("link-btn").textContent = t("link.add");
  $("drawer-link").placeholder = t("link.placeholderShort");
  $("drawer-link-btn").textContent = t("link.addShort");
  const mb = state.limits ? Math.round((state.limits.max_upload_bytes || 0) / (1024 * 1024)) : 0;
  const pages = state.limits ? state.limits.max_pages : 0;
  $("fine-print").textContent = mb && pages ? t("fine", { mb, pages }) : t("fineDefault");
  $("foot").textContent = t("foot");
  $("library-label").textContent = t("nav.library");
  $("drawer-title").textContent = t("library.title");
  $("drawer-close").setAttribute("aria-label", t("nav.closeLibrary"));
  $("drawer-browse").textContent = t("library.add");
  $("file-filter").placeholder = t("filter.placeholder");
  $("file-filter").previousElementSibling.textContent = t("filter.label");
  $("clear-selection").textContent = t("select.clear");
  $("results-add").textContent = t("action.addDocuments");
  $("viewer-open").textContent = t("viewer.open");
  $("viewer-close").textContent = t("viewer.close");
  $("viewer-frame").title = t("viewer.frame");
  $("confirm-no").textContent = t("action.cancel");
  $("lang-switch").setAttribute("aria-label", t("lang.group"));
  $("persist-note").textContent = state.persistence === "enabled" ? t("persist.on") : t("persist.off");
  $("lang-en").classList.toggle("is-active", state.lang === "en");
  $("lang-th").classList.toggle("is-active", state.lang === "th");
  $("lang-en").setAttribute("aria-pressed", String(state.lang === "en"));
  $("lang-th").setAttribute("aria-pressed", String(state.lang === "th"));
}

function setLanguage(lang) {
  state.lang = lang === "th" ? "th" : "en";
  try {
    localStorage.setItem("folio.lang", state.lang);
  } catch {
    /* ignore */
  }
  applyChrome();
  render();
}

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
  return (n / (1024 * 1024)).toFixed(1) + " MB";
}

function sourceLabel(source) {
  if (!source) return "";
  if (source.startsWith("gdrive")) return t("source.drive");
  if (source.startsWith("onedrive")) return t("source.onedrive");
  return t("source.upload");
}

function ago(iso) {
  if (!iso) return "";
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (Number.isNaN(seconds) || seconds < 45) return t("time.now");
  if (seconds < 3600) return t("time.min", { count: Math.round(seconds / 60) });
  if (seconds < 86400) return t("time.hr", { count: Math.round(seconds / 3600) });
  return t("time.day", { count: Math.round(seconds / 86400) });
}

async function loadHealth() {
  try {
    const res = await fetch("/api/health");
    if (!res.ok) return;
    const data = await res.json();
    state.limits = data.limits;
    state.persistence = data.persistence;
    state.ocrReady = data.ocr_ready !== false;
    if (!state.ocrReady) state.error = { key: "error.ocrUnavailable" };
    applyChrome();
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
  applyChrome();
  renderReady();
  renderError();
  renderActivity();
  renderResults();
  renderLibrary();
  renderConfirm();
}

function renderReady() {
  const files = state.files;
  const line = $("ready-line");
  const summary = summaryText();
  line.textContent = summary || t("empty.shelf");
  const count = $("library-count");
  count.textContent = String(files.length);
  count.classList.toggle("is-busy", indexingCount() > 0);
}

function renderError() {
  const el = $("form-error");
  if (!state.error) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = errorText();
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
  pill.textContent = statusLabel(file);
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
    fill.className = file.status || "";
    fill.style.width = Math.max(4, Math.min(100, file.progress || 0)) + "%";
    bar.append(fill);
    card.append(bar);
  }
  const detail = document.createElement("p");
  detail.className = "job-detail";
  detail.textContent = file.status === "error" ? localize(file.error) || t("detail.couldNotRead") : localizeDetail(file.detail);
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
    $("index-note").hidden = true;
    return;
  }
  section.hidden = false;
  const data = state.results;
  meta.textContent = data.total
    ? t(data.total === 1 ? "results.one" : "results.many", { count: data.total, ms: data.took_ms })
    : t("results.none", { ms: data.took_ms });
  const fileIds = [...new Set((data.results || []).map((hit) => hit.file_id))];
  const removeResults = $("results-delete");
  removeResults.hidden = fileIds.length === 0;
  removeResults.textContent = fileIds.length === 1 ? t("results.deleteThis") : t("results.deleteMany", { count: fileIds.length });
  const note = $("index-note");
  const text = indexingNote(indexingCount());
  note.hidden = !text;
  note.textContent = text;
  list.replaceChildren();
  if (!data.results.length) {
    empty.hidden = false;
    empty.textContent = t("results.empty", { query: data.query });
    return;
  }
  empty.hidden = true;
  for (const hit of data.results) list.append(resultCard(hit));
}

function resultCard(hit) {
  const article = document.createElement("article");
  article.className = "hit";
  const open = document.createElement("button");
  open.type = "button";
  open.className = "hit-open";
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
    flag.textContent = t("hit.scanned");
    row.append(flag);
  }
  const snippet = document.createElement("span");
  snippet.className = "snippet";
  snippet.innerHTML = hit.snippet || "";
  body.append(row, snippet);
  const chip = document.createElement("span");
  chip.className = "page-chip";
  chip.textContent = hit.method === "filename" ? t("hit.file") : t("hit.page", { page: hit.page });
  open.append(body, chip);
  open.addEventListener("click", () => openViewer(hit));
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "hit-delete";
  remove.textContent = t("hit.delete");
  remove.addEventListener("click", () =>
    askDelete({
      ids: [hit.file_id],
      messageKey: "confirm.deleteNamed",
      messageVars: { name: hit.filename },
      yesKey: "action.deleteFile",
    })
  );
  article.append(open, remove);
  return article;
}

function visibleFiles() {
  const needle = state.filter.trim().toLowerCase();
  const ranked = [...state.files].sort((a, b) => {
    const score = (file) => (file.status === "error" ? 1 : BUSY.has(file.status) ? 0 : 2);
    return score(a) - score(b);
  });
  if (!needle) return ranked;
  return ranked.filter((file) => (file.filename || "").toLowerCase().includes(needle));
}

function renderLibrary() {
  const host = $("drawer-body");
  const tools = $("drawer-tools");
  const known = new Set(state.files.map((file) => file.id));
  for (const id of [...state.selected]) {
    if (!known.has(id)) state.selected.delete(id);
  }
  host.replaceChildren();
  if (!state.files.length) {
    tools.hidden = true;
    $("bulk-bar").hidden = true;
    const empty = document.createElement("p");
    empty.className = "empty-library";
    empty.textContent = t("empty.library");
    host.append(empty);
    return;
  }
  tools.hidden = false;
  const shown = visibleFiles();
  if (!shown.length) {
    const empty = document.createElement("p");
    empty.className = "empty-library";
    empty.textContent = t("empty.filter", { needle: state.filter.trim() });
    host.append(empty);
  } else {
    for (const file of shown) host.append(fileRow(file));
  }
  const shownIds = shown.map((file) => file.id);
  const selectedShown = shownIds.filter((id) => state.selected.has(id)).length;
  const selectAll = $("select-all");
  selectAll.checked = shownIds.length > 0 && selectedShown === shownIds.length;
  selectAll.indeterminate = selectedShown > 0 && selectedShown < shownIds.length;
  selectAll.disabled = shownIds.length === 0;
  $("select-all-label").textContent = state.filter.trim() ? t("select.shown") : t("select.all");
  const matching = $("delete-matching");
  const needle = state.filter.trim();
  matching.hidden = !needle || shownIds.length === 0;
  matching.textContent = shownIds.length === 1 ? t("delete.matchOne") : t("delete.matchMany", { count: shownIds.length });
  const selected = state.files.filter((file) => state.selected.has(file.id));
  const bar = $("bulk-bar");
  bar.hidden = selected.length === 0 || state.confirm !== null;
  $("bulk-label").textContent = selected.length === 1 ? t("bulk.selectedOne") : t("bulk.selectedMany", { count: selected.length });
  $("bulk-delete").textContent = selected.length === 1 ? t("bulk.deleteOne") : t("bulk.deleteMany", { count: selected.length });
}

function fileRow(file) {
  const row = document.createElement("article");
  const tone = file.status === "ready" ? "is-ready" : file.status === "error" ? "is-error" : file.status === "ocr" ? "is-ocr" : BUSY.has(file.status) ? "is-busy" : "";
  row.className = "file-row" + (tone ? " " + tone : "");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.className = "file-check";
  box.checked = state.selected.has(file.id);
  box.setAttribute("aria-label", t("select.aria", { name: file.filename }));
  box.addEventListener("change", () => {
    if (box.checked) state.selected.add(file.id);
    else state.selected.delete(file.id);
    renderLibrary();
  });
  const main = document.createElement("div");
  const top = document.createElement("div");
  top.className = "file-top";
  const name = document.createElement("h3");
  name.className = "file-name";
  name.textContent = file.filename;
  const pill = document.createElement("span");
  pill.className = "pill " + file.status;
  pill.textContent = statusLabel(file);
  top.append(name, pill);
  const meta = document.createElement("p");
  meta.className = "file-meta";
  const bits = [sourceLabel(file.source), formatBytes(file.size_bytes)];
  if (file.page_count) {
    bits.push(file.page_count === 1 ? t("meta.onePage") : t("meta.pages", { count: file.page_count }));
  }
  if (file.ocr_pages) bits.push(file.ocr_pages === 1 ? t("meta.oneScanned") : t("meta.scanned", { count: file.ocr_pages }));
  if (file.created_at) bits.push(ago(file.created_at));
  meta.textContent = bits.filter(Boolean).join(" · ");
  const extra = document.createElement("p");
  extra.className = "file-meta";
  extra.textContent = file.status === "error" ? localize(file.error) || t("detail.failedFallback") : file.status === "ready" ? "" : localizeDetail(file.detail);
  const actions = document.createElement("div");
  actions.className = "file-actions";
  if (file.status === "error") {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.textContent = t("action.retry");
    retry.addEventListener("click", () => retryFile(file.id));
    actions.append(retry);
  }
  if (file.status === "ready") {
    const open = document.createElement("button");
    open.type = "button";
    open.textContent = t("action.open");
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
  remove.textContent = t("action.delete");
  remove.addEventListener("click", () =>
    askDelete({
      ids: [file.id],
      messageKey: "confirm.deleteNamed",
      messageVars: { name: file.filename },
      yesKey: "action.deleteFile",
    })
  );
  actions.append(remove);
  main.append(top, meta);
  if (BUSY.has(file.status)) {
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.setAttribute("role", "progressbar");
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", "100");
    bar.setAttribute("aria-valuenow", String(file.progress || 0));
    const fill = document.createElement("span");
    fill.className = file.status;
    fill.style.width = Math.max(4, Math.min(100, file.progress || 0)) + "%";
    bar.append(fill);
    main.append(bar);
  }
  if (extra.textContent) main.append(extra);
  main.append(actions);
  row.append(box, main);
  return row;
}

function askDelete(spec) {
  state.confirm = spec;
  openLibrary();
  renderConfirm();
  renderLibrary();
  $("confirm-yes").focus();
}

function renderConfirm() {
  const panel = $("confirm-panel");
  if (!state.confirm) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  $("confirm-text").textContent = t(state.confirm.messageKey, state.confirm.messageVars);
  $("confirm-yes").textContent = t(state.confirm.yesKey || "action.delete", state.confirm.yesVars);
}

function cancelDelete() {
  state.confirm = null;
  renderConfirm();
  renderLibrary();
}

async function retryFile(id) {
  try {
    const res = await fetch(`/api/files/${id}/retry`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) state.error = data.detail ? { server: data.detail } : { key: "error.retryFailed" };
    else state.error = "";
  } catch {
    state.error = { key: "error.retryFailed" };
  }
  await refreshFiles();
}

async function confirmDelete() {
  const spec = state.confirm;
  if (!spec) return;
  state.confirm = null;
  renderConfirm();
  const body = spec.filename
    ? { filename: spec.filename }
    : spec.all
      ? { all: true }
      : { ids: spec.ids || [] };
  try {
    const res = await fetch("/api/files/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      state.error = data.detail ? { server: data.detail } : { key: "error.deleteFailed" };
    } else {
      const gone = new Set((data.deleted || []).map((file) => file.id));
      for (const id of gone) state.selected.delete(id);
      state.error = "";
      if (state.results && state.query) runSearch(state.query);
    }
  } catch {
    state.error = { key: "error.deleteFailed" };
  }
  await refreshFiles();
}

function openViewer(hit) {
  const page = hit.page || 1;
  state.viewer = hit;
  $("viewer").hidden = false;
  $("viewer-name").textContent = hit.filename;
  $("viewer-page").textContent = hit.method === "filename"
    ? t("viewer.filenameMatch")
    : hit.page_count
      ? t("viewer.pageOf", { page, total: hit.page_count })
      : t("viewer.page", { page });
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
  $("search-btn").textContent = t("search.searching");
  try {
    const res = await fetch("/api/search?" + new URLSearchParams({ q: query, limit: "20" }));
    const data = await res.json();
    if (seq !== state.searchSeq) return;
    if (!res.ok) {
      state.results = { query, total: 0, took_ms: 0, results: [] };
      state.error = data.detail ? { server: data.detail } : { key: "error.searchFailed" };
    } else {
      state.results = data;
      if (!(state.error && state.error.key === "error.ocrUnavailable")) state.error = "";
    }
  } catch {
    if (seq !== state.searchSeq) return;
    state.error = { key: "error.offline" };
  } finally {
    if (seq === state.searchSeq) {
      $("search-btn").textContent = t("search.button");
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
    const lines = (data.errors || []).map((err) => ({ name: err.filename, server: err.error }));
    const dups = (data.added || []).filter((file) => file.duplicate).map((file) => file.filename);
    if (lines.length || dups.length) state.error = { lines, dups };
    else if (!res.ok) state.error = data.detail ? { server: data.detail } : { key: "error.addFailed" };
    else state.error = "";
  } catch {
    state.error = { key: "error.uploadFailed" };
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
    filename: t("detail.sharedLink"),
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
    if (!res.ok) state.error = data.detail ? { server: data.detail } : { key: "error.linkFailed" };
    else {
      $("link-input").value = "";
      $("drawer-link").value = "";
    }
  } catch {
    state.error = { key: "error.linkFailed" };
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

$("file-filter").addEventListener("input", () => {
  state.filter = $("file-filter").value;
  renderLibrary();
});
$("select-all").addEventListener("change", () => {
  const shown = visibleFiles();
  if ($("select-all").checked) {
    for (const file of shown) state.selected.add(file.id);
  } else {
    for (const file of shown) state.selected.delete(file.id);
  }
  renderLibrary();
});
$("clear-selection").addEventListener("click", () => {
  state.selected.clear();
  renderLibrary();
});
$("delete-matching").addEventListener("click", () => {
  const shown = visibleFiles();
  const needle = state.filter.trim();
  if (!needle || !shown.length) return;
  askDelete({
    filename: needle,
    messageKey: "confirm.deleteMatching",
    messageVars: { count: shown.length, needle },
    yesKey: shown.length === 1 ? "action.deleteFile" : "bulk.deleteMany",
    yesVars: { count: shown.length },
  });
});
$("bulk-delete").addEventListener("click", () => {
  const chosen = state.files.filter((file) => state.selected.has(file.id));
  if (!chosen.length) return;
  askDelete({
    ids: chosen.map((file) => file.id),
    messageKey: chosen.length === 1 ? "confirm.deleteNamed" : "confirm.deleteMany",
    messageVars: chosen.length === 1 ? { name: chosen[0].filename } : { count: chosen.length },
    yesKey: chosen.length === 1 ? "action.deleteFile" : "bulk.deleteMany",
    yesVars: { count: chosen.length },
  });
});
$("confirm-yes").addEventListener("click", confirmDelete);
$("confirm-no").addEventListener("click", cancelDelete);
$("results-delete").addEventListener("click", () => {
  const ids = [...new Set((state.results?.results || []).map((hit) => hit.file_id))];
  if (!ids.length) return;
  const names = [...new Set((state.results.results || []).map((hit) => hit.filename))];
  askDelete({
    ids,
    messageKey: ids.length === 1 ? "confirm.deleteNamed" : "confirm.deleteResults",
    messageVars: ids.length === 1 ? { name: names[0] } : { count: ids.length },
    yesKey: ids.length === 1 ? "action.deleteFile" : "bulk.deleteMany",
    yesVars: { count: ids.length },
  });
});
$("lang-en").addEventListener("click", () => setLanguage("en"));
$("lang-th").addEventListener("click", () => setLanguage("th"));

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (state.confirm) cancelDelete();
    else if (!$("viewer").hidden) closeViewer();
    else closeLibrary();
    return;
  }
  if (event.key === "/" && document.activeElement?.tagName !== "INPUT") {
    event.preventDefault();
    $("q").focus();
  }
});
document.addEventListener("visibilitychange", schedulePoll);

document.documentElement.classList.add("booting");
fetch("/static/i18n.json")
  .then((res) => res.json())
  .then((catalog) => {
    STRINGS = catalog;
    state.lang = detectLanguage();
    document.documentElement.classList.remove("booting");
    applyChrome();
    const initial = new URL(location.href).searchParams.get("q") || "";
    if (initial) {
      $("q").value = initial;
      setQuery(initial);
    }
    loadHealth().then(render);
    refreshFiles();
  })
  .catch(() => {
    document.documentElement.classList.remove("booting");
  });
