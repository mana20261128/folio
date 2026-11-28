const state = {
  files: [],
  optimistic: [],
  results: null,
  query: "",
  error: "",
  lang: "en",
  screen: "search",
  selecting: false,
  selected: new Set(),
  filters: { status: "all", language: "all", source: "all" },
  confirm: null,
  limits: null,
  persistence: "disabled",
  ocrReady: true,
  timer: null,
  searchSeq: 0,
  user: null,
  groups: [],
  activeGroup: "all",
  auditOffset: 0,
  auditUser: "",
};

const $ = (id) => document.getElementById(id);
let csrfToken = "";
const rawFetch = window.fetch.bind(window);
window.fetch = async (input, init = {}) => {
  const method = String(init.method || "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    if (!csrfToken) {
      const ready = await rawFetch("/api/auth/csrf");
      const payload = await ready.json().catch(() => ({}));
      csrfToken = payload.csrf || "";
    }
    const headers = new Headers(init.headers || {});
    if (!headers.has("X-CSRF-Token")) headers.set("X-CSRF-Token", csrfToken);
    init = Object.assign({}, init, { headers });
  }
  return rawFetch(input, init);
};
let STRINGS = { en: {}, th: {} };
const BUSY = new Set(["uploading", "queued", "downloading", "extracting", "ocr", "indexing"]);

function t(key, vars) {
  const table = STRINGS[state.lang] || STRINGS.en || {};
  let text = table[key];
  if (text == null) text = (STRINGS.en || {})[key];
  if (text == null) text = key;
  if (vars) {
    for (const [name, value] of Object.entries(vars)) text = text.replaceAll("{" + name + "}", String(value));
  }
  return text;
}

function detectLanguage() {
  const params = new URLSearchParams(location.search);
  const fromUrl = params.get("lang");
  if (fromUrl === "en" || fromUrl === "th") return fromUrl;
  try {
    const saved = localStorage.getItem("folio.lang");
    if (saved === "en" || saved === "th") return saved;
  } catch { /* private mode */ }
  const list = navigator.languages?.length ? navigator.languages : [navigator.language || ""];
  for (const raw of list) {
    const code = String(raw || "").toLowerCase();
    if (code.startsWith("th")) return "th";
    if (code.startsWith("en")) return "en";
  }
  return "en";
}

function reducedMotion() {
  return document.documentElement.classList.contains("no-motion")
    || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function withViewTransition(fn, back) {
  document.documentElement.classList.toggle("is-back", Boolean(back));
  if (reducedMotion() || typeof document.startViewTransition !== "function") {
    fn();
    return;
  }
  document.documentElement.classList.add("vt");
  const transition = document.startViewTransition(() => fn());
  transition.finished.finally(() => document.documentElement.classList.remove("vt"));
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
    "Sign in to continue": "error.signIn",
    "Verify your email before adding files": "error.verifyEmail",
    "You can only delete your own files": "error.ownFiles",
    "Refresh the page and try again": "error.csrf",
    "Enter a valid email address": "error.badEmail",
    "Use a password of at least 8 characters": "error.shortPassword",
    "That email is already registered": "error.emailTaken",
    "Email or password is wrong": "error.badLogin",
    "Too many attempts. Wait a few minutes and try again.": "error.tooManyAttempts",
    "That verification link is invalid or expired": "error.badToken",
    "That reset link is invalid or expired": "error.resetToken",
    "Change the temporary password before continuing": "error.tempPassword",
    "Enter a display name": "error.needName",
    "Current password is wrong": "error.currentPassword",
    "An admin has to do that": "error.adminOnly",
  };
  return exact[message] ? t(exact[message]) : message;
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

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
  return (n / (1024 * 1024)).toFixed(1) + " MB";
}

function sourceLabel(source) {
  if (!source) return "";
  if (String(source).startsWith("gdrive")) return t("source.drive");
  if (String(source).startsWith("onedrive")) return t("source.onedrive");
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

function matchesFilters(file) {
  const { status, language, source } = state.filters;
  if (status === "ready" && file.status !== "ready") return false;
  if (status === "indexing" && !BUSY.has(file.status)) return false;
  if (status === "failed" && file.status !== "error") return false;
  if (language === "en" && !["en", "both"].includes(file.languages)) return false;
  if (language === "th" && !["th", "both"].includes(file.languages)) return false;
  if (language === "both" && file.languages !== "both") return false;
  if (source === "upload" && file.source && file.source !== "upload") return false;
  if (source === "gdrive" && !String(file.source || "").startsWith("gdrive")) return false;
  if (source === "onedrive" && !String(file.source || "").startsWith("onedrive")) return false;
  return true;
}

function filtersActive() {
  return Object.values(state.filters).some((value) => value !== "all");
}

function applyChrome() {
  document.title = t("meta.title");
  document.querySelector('meta[name="description"]')?.setAttribute("content", t("meta.description"));
  document.documentElement.lang = state.lang === "th" ? "th" : "en";
  $("hero-title").textContent = t("hero.title");
  $("lede").textContent = t("hero.lede");
  $("search-label").textContent = t("search.label");
  $("q").placeholder = t("search.placeholder");
  $("drop-title").textContent = t("drop.title");
  $("drop-or").textContent = t("drop.or");
  $("browse-label").textContent = t("drop.browse");
  $("drag-label").textContent = t("drag.drop");
  $("link-label").textContent = t("link.label");
  $("link-input").placeholder = t("link.placeholder");
  $("link-btn").textContent = t("link.add");
  const mb = state.limits ? Math.round((state.limits.max_upload_bytes || 0) / (1024 * 1024)) : 0;
  const pages = state.limits?.max_pages || 0;
  $("fine-print").textContent = mb && pages ? t("fine", { mb, pages }) : t("fineDefault");
  $("foot").textContent = t("foot");
  $("library-title").textContent = t("library.title");
  $("recent-label").textContent = t("section.recent");
  $("showing-label").textContent = filtersActive() ? t("section.filtered") : t("section.showingAll");
  $("select-toggle").textContent = state.selecting ? t("filter.done") : t("select.mode");
  $("filter-label").textContent = t("filter.title");
  $("filter-title").textContent = t("filter.title");
  $("filter-status-label").textContent = t("filter.status");
  $("filter-language-label").textContent = t("filter.language");
  $("filter-source-label").textContent = t("filter.source");
  $("filter-done").textContent = t("filter.done");
  $("filter-dot").hidden = !filtersActive();
  $("nav-search-label").textContent = t("nav.home");
  $("nav-library-label").textContent = t("nav.groups");
  $("nav-upload-label").textContent = t("nav.add");
  const accountLabel = $("nav-account-label");
  if (accountLabel) accountLabel.textContent = t("nav.account");
  $("brand-kicker").textContent = t("brand.kicker");
  $("shelf-title").textContent = t("shelf.title");
  $("see-all").textContent = t("shelf.seeAll");
  $("hero-cta").textContent = t("hero.cta");
  $("slide-1-title").textContent = t("slide.1.title");
  $("slide-1-body").textContent = t("slide.1.body");
  $("slide-2-title").textContent = t("slide.2.title");
  $("slide-2-body").textContent = t("slide.2.body");
  $("slide-2-cta").textContent = t("slide.2.cta");
  $("slide-3-title").textContent = t("slide.3.title");
  $("slide-3-body").textContent = t("slide.3.body");
  $("slide-3-cta").textContent = t("slide.3.cta");
  $("admin-tab-users").textContent = t("admin.tab.users");
  $("admin-tab-groups").textContent = t("admin.tab.groups");
  $("admin-tab-logs").textContent = t("admin.tab.logs");
  $("admin-tab-stats").textContent = t("admin.tab.stats");
  $("admin-users-title").textContent = t("admin.usersTitle");
  $("admin-groups-title").textContent = t("admin.groupsTitle");
  $("admin-logs-title").textContent = t("admin.logsTitle");
  $("admin-stats-title").textContent = t("admin.statsTitle");
  $("group-create").textContent = t("group.create");
  $("upload-group-label").textContent = t("upload.group");
  $("audit-prev").textContent = t("admin.prev");
  $("audit-next").textContent = t("admin.next");
  $("short-search-label").textContent = t("nav.search");
  $("short-groups-label").textContent = t("nav.groups");
  $("short-add-label").textContent = t("nav.add");
  $("account-title").textContent = t("nav.account");
  const langDock = $("nav-lang-label");
  if (langDock) langDock.textContent = state.lang === "th" ? "ไทย" : "EN";
  $("viewer-open").textContent = t("viewer.open");
  $("viewer-close").textContent = t("viewer.close");
  $("viewer-pages").setAttribute("aria-label", t("viewer.frame"));
  $("confirm-no").textContent = t("action.cancel");
  $("select-cancel").textContent = t("select.cancel");
  $("lang-switch").setAttribute("aria-label", t("lang.group"));
  $("lang-en").classList.toggle("is-active", state.lang === "en");
  $("lang-th").classList.toggle("is-active", state.lang === "th");
  $("lang-en").setAttribute("aria-pressed", String(state.lang === "en"));
  $("lang-th").setAttribute("aria-pressed", String(state.lang === "th"));
  renderChips();
}

function renderChips() {
  fillChips("filter-status", [
    ["all", t("filter.all")],
    ["ready", t("filter.ready")],
    ["indexing", t("filter.indexing")],
    ["failed", t("filter.failed")],
  ], "status");
  fillChips("filter-language", [
    ["all", t("filter.all")],
    ["en", t("filter.english")],
    ["th", t("filter.thai")],
    ["both", t("filter.both")],
  ], "language");
  fillChips("filter-source", [
    ["all", t("filter.all")],
    ["upload", t("source.upload")],
    ["gdrive", t("source.drive")],
    ["onedrive", t("source.onedrive")],
  ], "source");
}

function fillChips(id, options, key) {
  const host = $(id);
  host.replaceChildren();
  for (const [value, label] of options) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.classList.toggle("is-on", state.filters[key] === value);
    button.addEventListener("click", () => {
      state.filters[key] = value;
      render();
    });
    host.append(button);
  }
}

function setLanguage(lang) {
  state.lang = lang === "th" ? "th" : "en";
  try { localStorage.setItem("folio.lang", state.lang); } catch { /* ignore */ }
  applyChrome();
  render();
}

function showScreen(name, back) {
  const requested = name;
  if (name === "upload" || name === "account") name = "account";
  if (name === "groups") name = "library";
  document.documentElement.classList.toggle("is-back", Boolean(back));
  state.screen = name;
  $("screen-search").classList.toggle("is-on", name === "search");
  $("screen-library").classList.toggle("is-on", name === "library");
  $("screen-account").classList.toggle("is-on", name === "account");
  const dockName = requested === "upload" ? "upload" : name;
  for (const button of document.querySelectorAll(".dock button[data-screen]")) {
    button.classList.toggle("is-active", button.dataset.screen === dockName);
  }
  const hash = name === "library" ? "#library" : requested === "upload" ? "#upload" : name === "account" ? "#account" : "";
  history.replaceState(null, "", location.pathname + location.search + hash);
  moveIndicator();
  render();
}

function moveIndicator() {
  const active = document.querySelector(".dock button.is-active");
  const dock = $("dock");
  if (!active || !dock) return;
  const tab = active.dataset.screen || "search";
  const next = tab === "library" || tab === "upload" || tab === "account" ? tab : "search";
  if (document.documentElement.dataset.nav && document.documentElement.dataset.nav !== next && !reducedMotion()) {
    dock.classList.add("is-switching");
    clearTimeout(moveIndicator.timer);
    moveIndicator.timer = setTimeout(() => dock.classList.remove("is-switching"), 420);
  }
  document.documentElement.dataset.nav = next;
  dock.dataset.tab = next;
}

function thumbSrc(file) {
  const stamp = file.updated_at || file.id;
  return `/api/files/${file.id}/thumb?v=${encodeURIComponent(stamp)}`;
}

function coverNode(file, compact) {
  const card = document.createElement("article");
  card.className = "cover-card";
  const cover = document.createElement("div");
  cover.className = "cover";
  const shimmer = document.createElement("div");
  shimmer.className = "shimmer";
  cover.append(shimmer);
  if (file.thumb) {
    const img = document.createElement("img");
    img.alt = "";
    img.src = thumbSrc(file);
    img.addEventListener("load", () => cover.classList.add("is-ready"));
    img.addEventListener("error", () => cover.classList.add("is-ready"));
    cover.append(img);
  } else cover.classList.add("is-ready");
  const pill = document.createElement("span");
  pill.className = "pill " + (file.status || "");
  pill.textContent = statusLabel(file);
  cover.append(pill);
  if (state.selecting) {
    const tick = document.createElement("label");
    tick.className = "tick";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = state.selected.has(file.id);
    box.setAttribute("aria-label", t("select.aria", { name: file.filename }));
    box.addEventListener("change", () => {
      if (box.checked) state.selected.add(file.id);
      else state.selected.delete(file.id);
      renderSelectBar();
    });
    tick.append(box);
    cover.append(tick);
  }
  const name = document.createElement("h3");
  name.className = "cover-name";
  name.textContent = file.filename;
  const meta = document.createElement("p");
  meta.className = "cover-meta";
  const bits = [sourceLabel(file.source)];
  if (file.page_count) bits.push(file.page_count === 1 ? t("meta.onePage") : t("meta.pages", { count: file.page_count }));
  if (file.created_at) bits.push(ago(file.created_at));
  meta.textContent = bits.filter(Boolean).join(" · ");
  card.append(cover, name, meta);
  if (BUSY.has(file.status)) {
    const bar = document.createElement("div");
    bar.className = "bar";
    const fill = document.createElement("span");
    fill.style.width = Math.max(4, Math.min(100, file.progress || 0)) + "%";
    bar.append(fill);
    card.append(bar);
  }
  if (!compact && !state.selecting) {
    const actions = document.createElement("div");
    actions.className = "cover-actions";
    if (file.status === "ready") {
      const open = document.createElement("button");
      open.type = "button";
      open.textContent = t("action.open");
      open.addEventListener("click", () => openViewer({ file_id: file.id, filename: file.filename, page: 1, page_count: file.page_count }));
      actions.append(open);
    }
    if (file.status === "error") {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = t("action.retry");
      retry.addEventListener("click", () => retryFile(file.id));
      actions.append(retry);
    }
    if (file.can_delete) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "danger";
      remove.textContent = t("action.delete");
      remove.addEventListener("click", () => askDelete({
        ids: [file.id],
        messageKey: "confirm.deleteNamed",
        messageVars: { name: file.filename },
        yesKey: "action.deleteFile",
      }));
      actions.append(remove);
    }
    card.append(actions);
  }
  if (!state.selecting) {
    cover.addEventListener("click", () => {
      if (file.status === "ready" || file.thumb) openViewer({ file_id: file.id, filename: file.filename, page: 1, page_count: file.page_count });
    });
  }
  return card;
}

function renderLibrary() {
  const tabs = $("library-tabs");
  if (tabs) fillGroupTabs(tabs);
  renderGroupManage();
  const shown = state.files.filter(matchesFilters).filter((file) => state.activeGroup === "all" || file.group_id === state.activeGroup);
  const grid = $("library-grid");
  grid.replaceChildren();
  if (!shown.length) {
    $("library-empty").hidden = false;
    $("library-empty").textContent = state.files.length ? t("empty.filter", { needle: t("filter.title") }) : t("empty.library");
  } else {
    $("library-empty").hidden = true;
    for (const file of shown) grid.append(docRow(file));
  }
  renderSelectBar();
}

function renderSelectBar() {
  const bar = $("select-bar");
  const count = state.selected.size;
  bar.hidden = !state.selecting;
  document.body.classList.toggle("is-selecting", state.selecting);
  $("bulk-label").textContent = count === 1 ? t("bulk.selectedOne") : t("bulk.selectedMany", { count });
  $("bulk-delete").textContent = count === 1 ? t("bulk.deleteOne") : t("bulk.deleteMany", { count });
  $("bulk-delete").disabled = count === 0;
}

function renderResults() {
  const section = $("results");
  const note = $("index-note");
  const text = state.results ? indexingNote(indexingCount()) : "";
  note.hidden = !text || !state.results;
  note.textContent = text;
  if (!state.results) {
    section.hidden = true;
    $("upload-card").hidden = state.screen === "library";
    return;
  }
  section.hidden = false;
  $("upload-card").hidden = state.screen !== "upload";
  const data = state.results;
  $("results-meta").textContent = data.total
    ? t(data.total === 1 ? "results.one" : "results.many", { count: data.total, ms: data.took_ms })
    : t("results.none", { ms: data.took_ms });
  const ids = [...new Set((data.results || []).map((hit) => hit.file_id))];
  const remove = $("results-delete");
  remove.hidden = !ids.length;
  remove.textContent = ids.length === 1 ? t("results.deleteThis") : t("results.deleteMany", { count: ids.length });
  const list = $("result-list");
  const empty = $("empty-results");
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
  article.className = "result";
  const thumb = document.createElement("img");
  thumb.className = "result-thumb";
  thumb.alt = "";
  const file = state.files.find((item) => item.id === hit.file_id);
  if (file?.thumb) thumb.src = thumbSrc(file);
  const body = document.createElement("div");
  const title = document.createElement("h3");
  title.textContent = hit.filename;
  const snippet = document.createElement("p");
  snippet.className = "snippet";
  snippet.innerHTML = hit.snippet || "";
  const chip = document.createElement("span");
  chip.className = "page-chip";
  chip.textContent = hit.method === "filename" ? t("hit.file") : t("hit.page", { page: hit.page });
  if (hit.method === "ocr") chip.textContent += " · " + t("hit.scanned");
  const del = document.createElement("button");
  del.type = "button";
  del.className = "hit-delete";
  del.textContent = t("hit.delete");
  del.addEventListener("click", () => askDelete({
    ids: [hit.file_id],
    messageKey: "confirm.deleteNamed",
    messageVars: { name: hit.filename },
    yesKey: "action.deleteFile",
  }));
  body.append(title, snippet, chip, del);
  article.append(thumb, body);
  article.addEventListener("click", (event) => {
    if (event.target.closest("button")) return;
    openViewer(hit);
  });
  return article;
}

function renderActivity() {
  const host = $("activity");
  host.replaceChildren();
  const items = [...state.optimistic, ...state.files.filter((file) => BUSY.has(file.status) || file.status === "error")];
  for (const file of items) {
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
      const fill = document.createElement("span");
      fill.style.width = Math.max(4, Math.min(100, file.progress || 0)) + "%";
      bar.append(fill);
      card.append(bar);
    }
    const detail = document.createElement("p");
    detail.className = "job-detail";
    detail.textContent = file.status === "error" ? localize(file.error) || t("detail.couldNotRead") : localizeDetail(file.detail);
    card.append(detail);
    host.append(card);
  }
}

function renderReady() {
  $("ready-line").textContent = summaryText() || t("empty.shelf");
}

function renderError() {
  const el = $("form-error");
  const text = errorText();
  el.hidden = !text;
  el.textContent = text;
}

function renderConfirm() {
  const panel = $("confirm-panel");
  const back = $("confirm-back");
  if (!state.confirm) {
    panel.hidden = true;
    back.hidden = true;
    return;
  }
  panel.hidden = false;
  back.hidden = false;
  $("confirm-text").textContent = t(state.confirm.messageKey, state.confirm.messageVars);
  $("confirm-yes").textContent = t(state.confirm.yesKey || "action.delete", state.confirm.yesVars);
}

function render() {
  applyChrome();
  renderReady();
  renderError();
  renderActivity();
  renderResults();
  renderLibrary();
  renderConfirm();
  $("upload-card").classList.toggle("is-focus", state.screen === "account");
  renderShelf();
  renderAccount();
}

function askDelete(spec) {
  state.confirm = spec;
  renderConfirm();
  $("confirm-yes").focus();
}

function cancelDelete() {
  state.confirm = null;
  renderConfirm();
}

async function confirmDelete() {
  const spec = state.confirm;
  if (!spec) return;
  if (typeof spec.action === "function") {
    state.confirm = null;
    renderConfirm();
    await spec.action();
    return;
  }
  state.confirm = null;
  renderConfirm();
  const body = spec.filename ? { filename: spec.filename } : spec.all ? { all: true } : { ids: spec.ids || [] };
  try {
    const res = await fetch("/api/files/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) state.error = data.detail ? { server: data.detail } : { key: "error.deleteFailed" };
    else {
      for (const file of data.deleted || []) state.selected.delete(file.id);
      if (!(state.error && state.error.key === "error.ocrUnavailable")) state.error = "";
      if (state.results && state.query) runSearch(state.query);
    }
  } catch {
    state.error = { key: "error.deleteFailed" };
  }
  await refreshFiles();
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

let viewerObserver = null;
let viewerPreload = null;
let viewerZoom = 1;
let viewerTotal = 1;

function setViewerLabel(page) {
  const label = viewerTotal
    ? t("viewer.pageOf", { page, total: viewerTotal })
    : t("viewer.page", { page });
  $("viewer-page").textContent = label;
}

function armPage(page) {
  const slot = document.getElementById("viewer-page-" + page);
  const img = slot?.querySelector("img");
  if (img && !img.getAttribute("src")) img.src = img.dataset.src;
}

function visiblePageSpan(slot, host) {
  const pageRect = slot.getBoundingClientRect();
  const hostRect = host.getBoundingClientRect();
  const top = Math.max(pageRect.top, hostRect.top);
  const bottom = Math.min(pageRect.bottom, hostRect.bottom);
  return Math.max(0, bottom - top);
}

function syncViewerPage() {
  const host = $("viewer-pages");
  if (!host || !host.children.length) return;
  let best = null;
  let bestSpan = 0;
  for (const slot of host.children) {
    const span = visiblePageSpan(slot, host);
    if (span > bestSpan) {
      bestSpan = span;
      best = slot.dataset.page;
    }
  }
  if (best) setViewerLabel(best);
}

function watchViewerPages() {
  if (viewerObserver) viewerObserver.disconnect();
  if (viewerPreload) viewerPreload.disconnect();
  const root = $("viewer-pages");
  const thresholds = [0, 0.25, 0.5, 0.75, 1];
  viewerObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) armPage(entry.target.dataset.page);
    }
    syncViewerPage();
  }, { root, rootMargin: "0px", threshold: thresholds });
  viewerPreload = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) armPage(entry.target.dataset.page);
    }
  }, { root, rootMargin: "700px 0px", threshold: 0 });
  for (const slot of root.children) {
    viewerObserver.observe(slot);
    viewerPreload.observe(slot);
  }
  if (!root.dataset.scrollBound) {
    root.addEventListener("scroll", syncViewerPage, { passive: true });
    root.dataset.scrollBound = "1";
  }
}

function openViewer(hit) {
  const page = hit.page || 1;
  viewerTotal = hit.page_count || page;
  viewerZoom = 1;
  withViewTransition(() => {
    $("viewer").hidden = false;
    $("viewer-name").textContent = hit.filename;
    setViewerLabel(page);
    const href = `/api/files/${hit.file_id}/pdf`;
    $("viewer-open").href = href;
    fetch(`/api/files/${hit.file_id}/view`, { method: "POST" }).catch(() => {});
    const host = $("viewer-pages");
    host.style.setProperty("--page-zoom", "1");
    host.replaceChildren();
    for (let number = 1; number <= viewerTotal; number += 1) {
      const slot = document.createElement("figure");
      slot.className = "viewer-slot";
      slot.id = "viewer-page-" + number;
      slot.dataset.page = String(number);
      const img = document.createElement("img");
      img.alt = "";
      img.decoding = "async";
      img.dataset.src = `/api/files/${hit.file_id}/pages/${number}`;
      img.addEventListener("load", () => { slot.style.minHeight = "0"; });
      img.addEventListener("error", () => slot.classList.add("is-error"));
      slot.append(img);
      host.append(slot);
    }
    for (const number of [page - 1, page, page + 1]) {
      if (number >= 1 && number <= viewerTotal) armPage(number);
    }
    const target = document.getElementById("viewer-page-" + page);
    if (target && page > 1) target.scrollIntoView({ block: "start" });
    else host.scrollTop = 0;
    watchViewerPages();
    setViewerLabel(page);
    requestAnimationFrame(syncViewerPage);
    $("viewer-close").focus();
  });
}

function closeViewer() {
  withViewTransition(() => {
    if (viewerObserver) viewerObserver.disconnect();
    if (viewerPreload) viewerPreload.disconnect();
    viewerObserver = null;
    viewerPreload = null;
    $("viewer").hidden = true;
    $("viewer-pages").replaceChildren();
    $("viewer-pages").style.removeProperty("--page-zoom");
    viewerZoom = 1;
  }, true);
}

function bindViewerPinch() {
  const host = $("viewer-pages");
  let start = 0;
  let base = 1;
  const gap = (touches) => {
    const dx = touches[0].clientX - touches[1].clientX;
    const dy = touches[0].clientY - touches[1].clientY;
    return Math.hypot(dx, dy);
  };
  host.addEventListener("touchstart", (event) => {
    if (event.touches.length === 2) {
      start = gap(event.touches);
      base = viewerZoom;
    }
  }, { passive: true });
  host.addEventListener("touchmove", (event) => {
    if (event.touches.length !== 2 || !start) return;
    event.preventDefault();
    viewerZoom = Math.min(3, Math.max(1, base * gap(event.touches) / start));
    host.style.setProperty("--page-zoom", String(viewerZoom));
  }, { passive: false });
  host.addEventListener("touchend", () => { start = 0; });
}

async function refreshFiles() {
  try {
    const res = await fetch("/api/files");
    if (res.ok) {
      const data = await res.json();
      state.files = data.files || [];
      render();
    }
  } catch { /* keep the last list */ }
  finally { schedulePoll(); }
}

function schedulePoll() {
  clearTimeout(state.timer);
  const busy = state.files.some((file) => BUSY.has(file.status)) || state.optimistic.length;
  const delay = document.hidden ? 12000 : busy ? 800 : 4000;
  state.timer = setTimeout(refreshFiles, delay);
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
  } catch { /* still usable */ }
}

async function runSearch(query) {
  const seq = ++state.searchSeq;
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
    if (seq === state.searchSeq) render();
  }
}

function setQuery(query) {
  const cleaned = query.trim();
  state.query = cleaned;
  const url = new URL(location.href);
  if (cleaned) url.searchParams.set("q", cleaned);
  else url.searchParams.delete("q");
  if (state.lang) url.searchParams.set("lang", state.lang);
  history.replaceState(null, "", url.pathname + url.search + (state.screen === "library" ? "#library" : state.screen === "upload" ? "#upload" : ""));
  if (cleaned.length < 2) {
    state.results = null;
    state.searchSeq += 1;
    render();
    return;
  }
  runSearch(cleaned);
}

async function addFiles(fileList) {
  const list = [...fileList].filter(Boolean);
  if (!list.length) return;
  const locals = list.map((file) => ({ localId: crypto.randomUUID(), filename: file.name, status: "uploading", progress: 12, detail: "Uploading…" }));
  state.optimistic.push(...locals);
  state.error = "";
  render();
  const body = new FormData();
  for (const file of list) body.append("files", file);
  const groupId = $("upload-group")?.value || "";
  try {
    const res = await fetch("/api/upload" + (groupId ? "?group_id=" + encodeURIComponent(groupId) : ""), { method: "POST", body });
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
  state.optimistic.push({ localId: "link", filename: t("detail.sharedLink"), status: "downloading", progress: 8, detail: "Sending the link…" });
  render();
  try {
    const res = await fetch("/api/links", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: cleaned }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) state.error = data.detail ? { server: data.detail } : { key: "error.linkFailed" };
    else $("link-input").value = "";
  } catch {
    state.error = { key: "error.linkFailed" };
  } finally {
    state.optimistic = state.optimistic.filter((item) => item.localId !== "link");
    await refreshFiles();
  }
}

function openFilter(open) {
  $("filter-sheet").hidden = !open;
  $("filter-back").hidden = !open;
  $("filter-btn").setAttribute("aria-expanded", String(open));
}

let dragDepth = 0;
window.addEventListener("dragenter", (event) => {
  if (![...(event.dataTransfer?.types || [])].includes("Files")) return;
  dragDepth += 1;
  document.body.classList.add("is-drag");
});
window.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) document.body.classList.remove("is-drag");
});
window.addEventListener("dragover", (event) => {
  if ([...(event.dataTransfer?.types || [])].includes("Files")) event.preventDefault();
});
window.addEventListener("drop", (event) => {
  if (![...(event.dataTransfer?.types || [])].includes("Files")) return;
  event.preventDefault();
  dragDepth = 0;
  document.body.classList.remove("is-drag");
  addFiles(event.dataTransfer.files);
});

$("file-input").addEventListener("change", () => {
  addFiles($("file-input").files);
  $("file-input").value = "";
});
function browse() { $("file-input").click(); }
$("drop").addEventListener("click", browse);
$("drop").addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") { event.preventDefault(); browse(); }
});
$("search-form").addEventListener("submit", (event) => { event.preventDefault(); setQuery($("q").value); });
let debounce;
$("q").addEventListener("input", () => {
  clearTimeout(debounce);
  const value = $("q").value;
  if (!value.trim()) { setQuery(""); return; }
  debounce = setTimeout(() => setQuery(value), 280);
});
$("link-form").addEventListener("submit", (event) => { event.preventDefault(); addLink($("link-input").value); });
$("filter-btn").addEventListener("click", () => openFilter($("filter-sheet").hidden));
$("filter-back").addEventListener("click", () => openFilter(false));
$("move-back").addEventListener("click", closeMove);
$("move-cancel").addEventListener("click", closeMove);
$("filter-done").addEventListener("click", () => openFilter(false));
$("confirm-yes").addEventListener("click", confirmDelete);
$("confirm-no").addEventListener("click", cancelDelete);
$("confirm-back").addEventListener("click", cancelDelete);
$("viewer-close").addEventListener("click", closeViewer);
bindViewerPinch();
$("results-delete").addEventListener("click", () => {
  const ids = [...new Set((state.results?.results || []).map((hit) => hit.file_id))];
  const names = [...new Set((state.results?.results || []).map((hit) => hit.filename))];
  if (!ids.length) return;
  askDelete({
    ids,
    messageKey: ids.length === 1 ? "confirm.deleteNamed" : "confirm.deleteResults",
    messageVars: ids.length === 1 ? { name: names[0] } : { count: ids.length },
    yesKey: ids.length === 1 ? "action.deleteFile" : "bulk.deleteMany",
    yesVars: { count: ids.length },
  });
});
$("select-toggle").addEventListener("click", () => {
  state.selecting = !state.selecting;
  if (!state.selecting) state.selected.clear();
  render();
});
$("select-cancel").addEventListener("click", () => {
  state.selecting = false;
  state.selected.clear();
  render();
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
for (const button of document.querySelectorAll(".dock button[data-screen]")) {
  button.addEventListener("click", () => showScreen(button.dataset.screen, button.dataset.screen === "search" && state.screen === "library"));
}
const langDockButton = $("nav-lang");
if (langDockButton) langDockButton.addEventListener("click", () => setLanguage(state.lang === "th" ? "en" : "th"));
$("short-lang").addEventListener("click", () => setLanguage(state.lang === "th" ? "en" : "th"));
for (const button of document.querySelectorAll("[data-go]")) {
  button.addEventListener("click", () => showScreen(button.dataset.go));
}
const heroTrack = $("hero-track");
if (heroTrack) {
  const syncDots = () => {
    const width = heroTrack.clientWidth || 1;
    const index = Math.max(0, Math.min(2, Math.round(heroTrack.scrollLeft / width)));
    for (const dot of $("hero-dots").children) dot.classList.toggle("is-on", Number(dot.dataset.slide) === index);
  };
  heroTrack.addEventListener("scroll", syncDots, { passive: true });
  $("hero-dots").addEventListener("click", (event) => {
    const dot = event.target.closest("[data-slide]");
    if (!dot) return;
    const slide = heroTrack.children[Number(dot.dataset.slide)];
    if (slide) slide.scrollIntoView({ inline: "start", block: "nearest", behavior: reducedMotion() ? "auto" : "smooth" });
  });
}
$("see-all").addEventListener("click", () => showScreen("library"));
$("hero-cta").addEventListener("click", () => state.user ? showScreen("account") : $("q").focus());
$("show-signup").addEventListener("click", () => { $("signup-form").hidden = false; $("login-form").hidden = true; $("forgot-form").hidden = true; });
$("show-forgot").addEventListener("click", () => { $("forgot-form").hidden = false; $("login-form").hidden = true; $("signup-form").hidden = true; });
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const res = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: $("login-email").value, password: $("login-password").value }) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) { state.error = { server: data.detail }; renderError(); return; }
  state.user = data.user;
  state.error = "";
  renderAccount();
});
$("signup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const res = await fetch("/api/auth/signup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: $("signup-email").value, password: $("signup-password").value, display_name: $("signup-name").value }) });
  const data = await res.json().catch(() => ({}));
  note("signup-note", data.dev_link || data.message || data.detail || t("auth.checkEmail"));
});
$("forgot-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const res = await fetch("/api/auth/forgot", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: $("forgot-email").value }) });
  const data = await res.json().catch(() => ({}));
  note("forgot-note", data.dev_link || data.message || t("auth.checkEmail"));
});
$("token-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const res = await fetch("/api/auth/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token: $("token-form").dataset.token, password: $("token-password").value }) });
  const data = await res.json().catch(() => ({}));
  note("token-note", res.ok ? t("auth.passwordSaved") : localize(data.detail));
});
$("logout-btn").addEventListener("click", async () => {
  await fetch("/api/auth/logout", { method: "POST" });
  state.user = null;
  renderAccount();
});
$("profile-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const res = await fetch("/api/auth/profile", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ display_name: $("profile-name").value }) });
  const data = await res.json().catch(() => ({}));
  if (res.ok) state.user = data.user;
  note("profile-note", res.ok ? t("auth.saved") : localize(data.detail));
});
$("password-save").addEventListener("click", async () => {
  const res = await fetch("/api/auth/password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ current_password: $("profile-current-password").value, new_password: $("profile-new-password").value }) });
  const data = await res.json().catch(() => ({}));
  note("profile-note", res.ok ? t("auth.passwordSaved") : localize(data.detail));
});
$("email-save").addEventListener("click", async () => {
  const res = await fetch("/api/auth/email", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: $("profile-new-email").value, current_password: $("profile-current-password").value }) });
  const data = await res.json().catch(() => ({}));
  note("profile-note", data.dev_link || data.message || data.detail || t("auth.checkEmail"));
});
$("group-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  await fetch("/api/groups", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name_en: $("group-name-en").value, name_th: $("group-name-th").value }) });
  loadGroups();
});
$("audit-filter").addEventListener("change", () => {
  state.auditUser = $("audit-filter").value;
  state.auditOffset = 0;
  loadAdmin();
});
$("audit-prev").addEventListener("click", () => {
  state.auditOffset = Math.max(0, state.auditOffset - 20);
  loadAdmin();
});
$("audit-next").addEventListener("click", () => {
  state.auditOffset += 20;
  loadAdmin();
});
for (const button of document.querySelectorAll("#admin-tabs button")) {
  button.addEventListener("click", () => {
    for (const tab of document.querySelectorAll("#admin-tabs button")) tab.classList.toggle("is-on", tab === button);
    for (const name of ["users", "groups", "logs", "stats"]) {
      $("admin-panel-" + name).hidden = name !== button.dataset.admin;
    }
  });
}
$("lang-en").addEventListener("click", () => setLanguage("en"));
$("lang-th").addEventListener("click", () => setLanguage("th"));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (state.confirm) cancelDelete();
    else if (!$("move-sheet").hidden) closeMove();
    else if (!$("filter-sheet").hidden) openFilter(false);
    else if (!$("viewer").hidden) closeViewer();
    else if (state.selecting) { state.selecting = false; state.selected.clear(); render(); }
    return;
  }
  if (event.key === "/" && document.activeElement?.tagName !== "INPUT") {
    event.preventDefault();
    $("q").focus();
  }
});
window.addEventListener("resize", moveIndicator);
window.addEventListener("hashchange", () => {
  const hash = location.hash;
  if (hash === "#library" || hash === "#select") {
    state.selecting = hash === "#select";
    showScreen("library", hash !== "#select");
  } else if (hash === "#upload" || hash === "#account") {
    showScreen("account");
  } else {
    showScreen("search", true);
  }
});
document.addEventListener("visibilitychange", schedulePoll);

function groupName(group) {
  if (!group) return t("group.other");
  return state.lang === "th" ? group.name_th || group.name_en : group.name_en;
}

function fillGroupTabs(host) {
  host.replaceChildren();
  const all = document.createElement("button");
  all.type = "button";
  all.className = state.activeGroup === "all" ? "is-on" : "";
  all.textContent = t("group.all");
  all.addEventListener("click", () => { state.activeGroup = "all"; renderShelf(); renderLibrary(); });
  host.append(all);
  for (const group of state.groups) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = state.activeGroup === group.id ? "is-on" : "";
    button.textContent = groupName(group);
    button.addEventListener("click", () => { state.activeGroup = group.id; renderShelf(); renderLibrary(); });
    host.append(button);
  }
}

function renderGroupManage() {
  const host = $("group-manage");
  if (!host) return;
  host.replaceChildren();
  const group = state.groups.find((item) => item.id === state.activeGroup);
  if (!state.user || state.user.role !== "admin" || !group || group.id === "other") return;
  const en = document.createElement("input");
  en.value = group.name_en;
  en.setAttribute("aria-label", t("group.nameEn"));
  const th = document.createElement("input");
  th.value = group.name_th;
  th.setAttribute("aria-label", t("group.nameTh"));
  const save = document.createElement("button");
  save.type = "button";
  save.className = "text-btn";
  save.textContent = t("group.rename");
  save.addEventListener("click", async () => {
    await fetch("/api/groups/" + group.id, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name_en: en.value, name_th: th.value }),
    });
    await loadGroups();
    render();
  });
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "text-btn danger-text";
  remove.textContent = t("group.delete");
  remove.addEventListener("click", () => askDelete({
    messageKey: "confirm.deleteGroup",
    messageVars: { name: groupName(group) },
    yesKey: "group.delete",
    action: async () => {
      await fetch("/api/groups/" + group.id, { method: "DELETE" });
      state.activeGroup = "all";
      await loadGroups();
      await refreshFiles();
    },
  }));
  host.append(en, th, save, remove);
}

function renderShelf() {
  const tabs = $("group-tabs");
  const list = $("home-list");
  if (!tabs || !list) return;
  fillGroupTabs(tabs);
  const shown = state.files.filter((file) => state.activeGroup === "all" || file.group_id === state.activeGroup);
  list.replaceChildren();
  for (const file of shown.slice(0, 12)) list.append(docRow(file));
  const select = $("upload-group");
  if (select) {
    const current = select.value;
    select.replaceChildren();
    for (const group of state.groups) {
      const option = document.createElement("option");
      option.value = group.id;
      option.textContent = groupName(group);
      select.append(option);
    }
    if (current) select.value = current;
  }
}

function openMove(file) {
  const host = $("move-options");
  host.replaceChildren();
  $("move-title").textContent = t("group.move");
  $("move-cancel").textContent = t("action.cancel");
  for (const item of state.groups) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "move-option" + (item.id === (file.group_id || "other") ? " is-on" : "");
    button.textContent = groupName(item);
    button.addEventListener("click", async () => {
      closeMove();
      if (item.id === (file.group_id || "other")) return;
      await fetch("/api/files/" + file.id + "/group", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ group_id: item.id }),
      });
      await refreshFiles();
    });
    host.append(button);
  }
  $("move-sheet").hidden = false;
  $("move-back").hidden = false;
}

function closeMove() {
  $("move-sheet").hidden = true;
  $("move-back").hidden = true;
}

function docRow(file) {
  const row = document.createElement("article");
  row.className = "doc-row";
  const img = document.createElement("img");
  img.alt = "";
  if (file.thumb) img.src = thumbSrc(file);
  const body = document.createElement("div");
  body.className = "doc-copy";
  const title = document.createElement("h3");
  title.className = "doc-title cover-name";
  title.textContent = file.filename;
  const group = state.groups.find((item) => item.id === file.group_id);
  const sub = document.createElement("p");
  sub.className = "doc-sub";
  const bits = [groupName(group)];
  if (file.page_count) bits.push(file.page_count === 1 ? t("meta.onePage") : t("meta.pages", { count: file.page_count }));
  if (file.languages) bits.push(file.languages);
  if (file.status && file.status !== "ready") bits.push(statusLabel(file));
  sub.textContent = bits.filter(Boolean).join(" · ");
  const meta = document.createElement("p");
  meta.className = "doc-meta";
  meta.textContent = t("meta.views", { count: file.view_count || 0 });
  body.append(title, sub, meta);
  const actions = document.createElement("div");
  actions.className = "doc-actions";
  if (state.selecting && file.can_delete) {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = state.selected.has(file.id);
    box.setAttribute("aria-label", t("select.aria", { name: file.filename }));
    box.addEventListener("change", () => {
      if (box.checked) state.selected.add(file.id);
      else state.selected.delete(file.id);
      renderSelectBar();
    });
    actions.append(box);
  }
  const mine = state.user && (state.user.role === "admin" || file.owner_id === state.user.id);
  if (mine && state.groups.length && !state.selecting) {
    const move = document.createElement("button");
    move.type = "button";
    move.className = "move-chip";
    move.textContent = groupName(group);
    move.setAttribute("aria-label", t("group.move"));
    move.addEventListener("click", () => openMove(file));
    actions.append(move);
  }
  const open = document.createElement("button");
  open.type = "button";
  open.className = "pill-btn";
  open.textContent = t("action.open");
  open.addEventListener("click", () => openViewer({ file_id: file.id, filename: file.filename, page: 1, page_count: file.page_count }));
  actions.append(open);
  row.append(img, body, actions);
  return row;
}

function renderAccount() {
  const guest = $("auth-guest");
  const member = $("auth-member");
  const admin = $("admin-panel");
  if (!guest || !member) return;
  const user = state.user;
  guest.hidden = Boolean(user);
  member.hidden = !user;
  if (admin) admin.hidden = !user || user.role !== "admin";
  $("upload-card").hidden = !user || !user.email_verified;
  if (!user) return;
  $("profile-email").textContent = user.email;
  if (document.activeElement !== $("profile-name")) $("profile-name").value = user.display_name;
  if (user.role === "admin") loadAdmin();
}

async function loadGroups() {
  try {
    const res = await fetch("/api/groups");
    if (!res.ok) return;
    const data = await res.json();
    state.groups = data.groups || [];
    renderShelf();
  } catch { /* ignore */ }
}

async function loadMe() {
  try {
    const res = await fetch("/api/auth/me");
    if (!res.ok) return;
    const data = await res.json();
    state.user = data.user;
    renderAccount();
  } catch { /* ignore */ }
}

function formatWhen(iso) {
  if (!iso) return "";
  const date = new Date(String(iso).endsWith("Z") ? iso : iso + "Z");
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(state.lang === "th" ? "th-TH" : "en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function deviceOf(ua) {
  const agent = ua || "";
  const device = /iPad/.test(agent) ? "iPad" : /iPhone/.test(agent) ? "iPhone" : /Android/.test(agent) ? "Android" : /Mac/.test(agent) ? "Mac" : /Windows/.test(agent) ? "Windows" : "Desktop";
  const browser = /CriOS|Chrome|Edg/.test(agent) ? "Chrome" : /Firefox/.test(agent) ? "Firefox" : /Safari/.test(agent) ? "Safari" : "Browser";
  return device + " · " + browser;
}

function eventBadge(name) {
  const badge = document.createElement("span");
  const kind = name === "login" ? "login" : name === "logout" ? "logout" : "failed";
  badge.className = "badge badge-" + kind;
  const labels = { login: "admin.event.login", logout: "admin.event.logout", login_failed: "admin.event.login_failed" };
  badge.textContent = t(labels[name] || "admin.event.login_failed");
  return badge;
}

async function loadAdmin() {
  const query = new URLSearchParams({ offset: String(state.auditOffset), limit: "20" });
  if (state.auditUser) query.set("user_id", state.auditUser);
  const [users, logs, stats, files] = await Promise.all([
    fetch("/api/admin/users").then((res) => res.json()),
    fetch("/api/admin/audit?" + query).then((res) => res.json()),
    fetch("/api/admin/stats").then((res) => res.json()),
    fetch("/api/files").then((res) => res.json()).catch(() => ({ files: [] })),
  ]);
  const people = $("admin-users");
  people.replaceChildren();
  const filter = $("audit-filter");
  filter.replaceChildren();
  const everyone = document.createElement("option");
  everyone.value = "";
  everyone.textContent = t("admin.everyone");
  filter.append(everyone);
  for (const user of users.users || []) {
    const option = document.createElement("option");
    option.value = user.id;
    option.textContent = user.display_name || user.email;
    filter.append(option);
    const card = document.createElement("article");
    card.className = "admin-row";
    const heading = document.createElement("p");
    heading.textContent = user.display_name + " · " + user.email;
    const role = document.createElement("span");
    role.className = "badge " + (user.role === "admin" ? "badge-admin" : "badge-member");
    role.textContent = user.role === "admin" ? t("admin.role.admin") : t("admin.role.member");
    const verified = document.createElement("span");
    verified.className = "badge " + (user.email_verified ? "badge-login" : "badge-wait");
    verified.textContent = user.email_verified ? t("admin.verified") : t("admin.unverified");
    const name = document.createElement("input");
    name.value = user.display_name;
    name.setAttribute("aria-label", t("admin.edit"));
    const actions = document.createElement("div");
    actions.className = "admin-actions";
    const save = document.createElement("button");
    save.type = "button";
    save.className = "text-btn";
    save.textContent = t("admin.edit");
    save.addEventListener("click", async () => {
      await fetch(`/api/admin/users/${user.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ display_name: name.value }),
      });
      loadAdmin();
    });
    const verify = document.createElement("button");
    verify.type = "button";
    verify.className = "text-btn";
    verify.textContent = t("admin.verify");
    verify.hidden = Boolean(user.email_verified);
    verify.addEventListener("click", async () => {
      await fetch(`/api/admin/users/${user.id}/verify`, { method: "POST" });
      loadAdmin();
    });
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "text-btn";
    reset.textContent = t("admin.reset");
    reset.addEventListener("click", () => askDelete({
      messageKey: "confirm.resetPassword",
      messageVars: { name: user.display_name },
      yesKey: "admin.reset",
      action: async () => {
        const res = await fetch(`/api/admin/users/${user.id}/reset-password`, { method: "POST" });
        const data = await res.json();
        note("profile-note", data.temporary_password ? t("admin.temp", { password: data.temporary_password }) : localize(data.detail));
      },
    }));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "text-btn danger-text";
    remove.textContent = t("admin.delete");
    remove.addEventListener("click", () => askDelete({
      messageKey: "confirm.deleteUser",
      messageVars: { name: user.display_name },
      yesKey: "admin.delete",
      action: async () => {
        await fetch(`/api/admin/users/${user.id}`, { method: "DELETE" });
        loadAdmin();
      },
    }));
    actions.append(save, verify, reset, remove);
    card.append(heading, role, verified, name, actions);
    people.append(card);
  }
  filter.value = state.auditUser;
  const logHost = $("admin-logs");
  logHost.replaceChildren();
  for (const event of logs.events || []) {
    const line = document.createElement("article");
    line.className = "admin-row";
    const who = document.createElement("p");
    who.textContent = event.email || t("admin.everyone");
    const when = document.createElement("p");
    when.className = "doc-sub";
    when.textContent = formatWhen(event.created_at);
    const where = document.createElement("p");
    where.className = "doc-sub";
    where.textContent = [event.ip || "", deviceOf(event.user_agent)].filter(Boolean).join(" · ");
    line.append(who, eventBadge(event.event), when, where);
    logHost.append(line);
  }
  const total = logs.total || 0;
  const page = Math.floor((logs.offset || 0) / 20) + 1;
  const pages = Math.max(1, Math.ceil(total / 20));
  $("audit-page").textContent = t("admin.page", { page, pages });
  $("audit-prev").disabled = (logs.offset || 0) <= 0;
  $("audit-next").disabled = (logs.offset || 0) + (logs.events || []).length >= total;
  const statsHost = $("admin-stats");
  const days = stats.days || [];
  const week = days.slice(-7).reduce((sum, day) => sum + (day.views || 0), 0);
  statsHost.replaceChildren();
  const cards = document.createElement("div");
  cards.className = "stat-grid";
  const summary = [
    [t("admin.totalViewsLabel"), stats.total || 0],
    [t("admin.week"), week],
    [t("admin.files"), (files.files || []).length],
    [t("admin.members"), (users.users || []).length],
  ];
  for (const [label, value] of summary) {
    const card = document.createElement("article");
    card.className = "stat-card";
    const caption = document.createElement("span");
    caption.textContent = label;
    const strong = document.createElement("strong");
    strong.textContent = String(value);
    card.append(caption, strong);
    cards.append(card);
  }
  const peak = days.reduce((highest, day) => Math.max(highest, day.views || 0), 0);
  const scaleMax = Math.max(peak, 1);
  const block = document.createElement("div");
  block.className = "chart-block";
  const axis = document.createElement("div");
  axis.className = "chart-y";
  const topTick = document.createElement("span");
  topTick.textContent = String(peak);
  const zeroTick = document.createElement("span");
  zeroTick.textContent = "0";
  axis.append(topTick, zeroTick);
  const chart = document.createElement("div");
  chart.className = "chart";
  chart.setAttribute("aria-label", t("admin.chart"));
  for (const day of days) {
    const bar = document.createElement("span");
    if (!day.views) bar.classList.add("is-empty");
    else bar.style.height = `${(day.views / scaleMax) * 100}%`;
    bar.title = `${day.day}: ${day.views}`;
    chart.append(bar);
  }
  block.append(axis, chart);
  const labels = document.createElement("div");
  labels.className = "chart-labels";
  const first = days[0]?.day || "";
  const mid = days[Math.floor(days.length / 2)]?.day || "";
  const last = days[days.length - 1]?.day || "";
  for (const day of [first, mid, last]) {
    const span = document.createElement("span");
    span.textContent = day ? day.slice(5) : "";
    labels.append(span);
  }
  const topTitle = document.createElement("h3");
  topTitle.textContent = t("admin.top");
  const top = document.createElement("div");
  for (const item of (stats.top || []).slice(0, 10)) {
    const row = document.createElement("article");
    row.className = "top-file";
    const image = document.createElement("img");
    image.alt = "";
    image.src = "/api/files/" + item.id + "/thumb";
    const name = document.createElement("p");
    name.textContent = item.filename;
    const count = document.createElement("strong");
    count.textContent = String(item.views);
    row.append(image, name, count);
    top.append(row);
  }
  const groupTitle = document.createElement("h3");
  groupTitle.textContent = t("admin.byGroup");
  const groups = document.createElement("div");
  const groupMax = Math.max(1, ...(stats.by_group || []).map((item) => item.views));
  for (const item of stats.by_group || []) {
    const row = document.createElement("p");
    const label = state.lang === "th" ? item.name_th || item.name_en : item.name_en;
    row.textContent = label + " · " + item.views;
    const bar = document.createElement("span");
    bar.className = "group-bar";
    bar.style.width = Math.max(4, (item.views / groupMax) * 100) + "%";
    row.append(bar);
    groups.append(row);
  }
  statsHost.append(cards, block, labels, groupTitle, groups, topTitle, top);
  const groupHost = $("admin-groups");
  if (groupHost) {
    groupHost.replaceChildren();
    for (const group of state.groups) {
      const row = document.createElement("p");
      row.textContent = groupName(group) + (group.id === "other" ? "" : "");
      if (group.id !== "other") {
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "text-btn danger-text";
        remove.textContent = t("group.delete");
        remove.addEventListener("click", () => askDelete({
          messageKey: "confirm.deleteGroup",
          messageVars: { name: groupName(group) },
          yesKey: "group.delete",
          action: async () => {
            await fetch("/api/groups/" + group.id, { method: "DELETE" });
            if (state.activeGroup === group.id) state.activeGroup = "all";
            await loadGroups();
            await refreshFiles();
            loadAdmin();
          },
        }));
        row.append(remove);
      }
      groupHost.append(row);
    }
  }
}

async function verifyToken(path, token) {
  const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }) });
  const data = await res.json().catch(() => ({}));
  showScreen("account");
  $("signup-note").hidden = false;
  $("signup-form").hidden = false;
  $("signup-note").textContent = res.ok ? t("auth.verified") : localize(data.detail);
}

function note(id, text) {
  const el = $(id);
  el.hidden = !text;
  el.textContent = text || "";
}

document.documentElement.classList.add("booting");
fetch("/static/i18n.json")
  .then((res) => res.json())
  .then((catalog) => {
    STRINGS = catalog;
    state.lang = detectLanguage();
    const hash = location.hash;
    if (hash === "#library" || hash === "#select") {
      state.screen = "library";
      state.selecting = hash === "#select";
      $("screen-search").classList.remove("is-on");
      $("screen-library").classList.add("is-on");
    } else if (hash === "#upload" || hash === "#account") {
      state.screen = "account";
      $("screen-search").classList.remove("is-on");
      $("screen-account").classList.add("is-on");
    }
    const active = hash === "#upload" ? "upload" : state.screen === "library" ? "library" : state.screen === "account" ? "account" : "search";
    for (const button of document.querySelectorAll(".dock button[data-screen]")) {
      button.classList.toggle("is-active", button.dataset.screen === active);
    }
    document.documentElement.classList.remove("booting");
    applyChrome();
    requestAnimationFrame(moveIndicator);
    const initial = new URL(location.href).searchParams.get("q") || "";
    if (initial) {
      $("q").value = initial;
      setQuery(initial);
    }
    loadHealth().then(render);
    refreshFiles();
    loadGroups();
    loadMe();
    const params = new URLSearchParams(location.search);
    const verify = params.get("verify");
    const reset = params.get("reset");
    const emailToken = params.get("email");
    if (verify) verifyToken("/api/auth/verify", verify);
    else if (emailToken) verifyToken("/api/auth/verify-email", emailToken);
    else if (reset) {
      showScreen("account");
      $("login-form").hidden = true;
      $("token-form").hidden = false;
      $("token-form").dataset.token = reset;
    }
  })
  .catch(() => document.documentElement.classList.remove("booting"));
