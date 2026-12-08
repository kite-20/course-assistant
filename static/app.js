const $ = (selector) => document.querySelector(selector);
const state = {
  courses: [], documents: [], courseId: null, selectedId: null, page: 1, zoom: 100,
  queue: [], uploading: false, uploadCourseId: null, loadVersion: 0, rendered: false,
  view: "original", textRequest: 0, textAbort: null, pageText: "", savedPage: 1,
  extractionRequest: false,
  libraryView: "overview", searchQuery: "", searchOffset: 0, searchResult: null,
  searchRequest: 0, searchAbort: null, searchLoading: false, searchNeedsUpdate: false,
  resultOpening: 0, highlightQuery: "",
  libraryGeneration: null, libraryInvalid: false,
};
const statuses = {
  QUEUED: ["等待检查", "pending", "clock-3"],
  PROCESSING: ["检查中", "pending", "loader-circle"],
  READY: ["可预览", "", "check"],
  FAILED: ["处理失败", "failed", "circle-alert"],
};
function textState(document) {
  const done = document.text_processed_pages || 0;
  const total = document.page_count || 0;
  const empty = document.text_empty_pages || 0;
  const failed = document.text_failed_pages || 0;
  const states = {
    NOT_STARTED: ["文字未提取", "neutral", "scan-text"],
    QUEUED: ["等待提取", "pending", "clock-3"],
    PROCESSING: [`提取中 ${done}/${total} 页`, "pending", "loader-circle"],
    COMPLETE: ["文字已提取", "", "check"],
    PARTIAL: [failed ? "部分提取失败" : `含 ${empty} 个无文字页`, "pending", "circle-alert"],
    NO_TEXT: ["无可提取文字", "pending", "image"],
    FAILED: ["文字提取失败", "failed", "circle-alert"],
  };
  return states[document.text_status || "NOT_STARTED"];
}

function icons() { window.lucide.createIcons({ attrs: { "aria-hidden": "true" } }); }
function escapeHTML(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[character]));
}
function sizeLabel(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
function saveSelection() {
  if (state.libraryInvalid) return;
  try {
    localStorage.setItem("zhiye-course", state.courseId || "");
    localStorage.setItem("zhiye-document", state.selectedId || "");
    localStorage.setItem("zhiye-page", String(state.page));
    localStorage.setItem("zhiye-view", state.view);
    localStorage.setItem("zhiye-search", JSON.stringify({
      courseId: state.courseId, view: state.libraryView, query: state.searchQuery,
    }));
  } catch { /* The library still works when browser storage is disabled. */ }
}
async function api(path, options = {}) {
  const backupRequest = path.startsWith("/api/backups");
  if (state.libraryInvalid && !backupRequest) throw new Error("资料库已恢复，请重新加载页面。");
  const headers = new Headers(options.headers);
  if (state.libraryGeneration) headers.set("X-Library-Generation", state.libraryGeneration);
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Error("无法连接本机服务。请确认服务已启动，恢复连接后重试。");
  }
  const generation = response.headers.get("X-Library-Generation");
  if (!backupRequest && generation) {
    if (state.libraryGeneration && state.libraryGeneration !== generation) {
      invalidateLibrary(generation);
      throw new Error("资料库已恢复，请重新加载页面。");
    }
    if (!state.libraryGeneration) {
      try {
        const previous = localStorage.getItem("zhiye-generation");
        if (previous && previous !== generation) clearLibrarySelection();
        localStorage.setItem("zhiye-generation", generation);
      } catch {}
      state.libraryGeneration = generation;
    }
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    if (body.library_changed) invalidateLibrary();
    throw new Error(body.detail || `请求未完成（${response.status}），请重试。`);
  }
  return response.json();
}
function clearLibrarySelection() {
  try {
    for (const key of Object.keys(localStorage)) if (key.startsWith("zhiye-")) localStorage.removeItem(key);
  } catch {}
}
function invalidateLibrary(generation = "") {
  state.libraryInvalid = true;
  ++state.loadVersion;
  clearLibrarySelection();
  // The next load also clears any late selection writes from this old page.
  try { localStorage.setItem("zhiye-generation", "invalid"); } catch {}
  for (const control of document.querySelectorAll(".main button, .main input, .main select, .main textarea, .sidebar button")) {
    control.disabled = true;
  }
  $("#connection-error").hidden = false;
  $("#connection-error").innerHTML = '资料库已恢复，旧页面已暂停保存。<button class="text-button" id="reload-library">重新加载资料库</button>';
  $("#reload-library").onclick = () => location.reload();
}
function toast(message, error = false) {
  const node = document.createElement("div");
  node.className = `toast${error ? " error" : ""}`;
  node.setAttribute("role", error ? "alert" : "status");
  node.innerHTML = `<i data-lucide="${error ? "circle-alert" : "circle-check"}"></i><span>${escapeHTML(message)}</span>`;
  $("#toast-container").append(node);
  icons();
  setTimeout(() => node.remove(), error ? 9000 : 4500);
}

function renderCourses() {
  $("#course-count").textContent = state.courses.length;
  $("#course-list").innerHTML = state.courses.length
    ? state.courses.map((course) => `
      <button class="course-item ${course.id === state.courseId ? "active" : ""}" data-course="${course.id}" ${course.id === state.courseId ? 'aria-current="page"' : ""} title="${escapeHTML(course.name)}">
        <i data-lucide="book-open"></i><span class="course-name">${escapeHTML(course.name)}</span><span class="course-number">${course.document_count}</span>
      </button>`).join("")
    : '<div class="sidebar-empty">还没有课程</div>';
  const course = state.courses.find((item) => item.id === state.courseId);
  $("#page-title").textContent = course?.name || "课程资料";
  $("#upload-main").disabled = !course;
  $("#stat-documents").textContent = course?.document_count || 0;
  $("#stat-ready").textContent = course?.ready_count || 0;
  $("#stat-pages").textContent = course?.page_count || 0;
  const total = state.courses.reduce((sum, item) => sum + item.document_count, 0);
  $("#storage-total").textContent = `${state.courses.length} 门课程 · ${total} 份资料`;
  icons();
}

function renderDocuments() {
  const keyword = $("#search").value.trim().toLocaleLowerCase();
  const filter = $("#status-filter").value;
  const visible = state.documents.filter((item) => {
    const matchesState = filter === "ALL" || item.status === filter
      || (filter === "PENDING" && (["QUEUED", "PROCESSING"].includes(item.status) || ["QUEUED", "PROCESSING"].includes(item.text_status)))
      || (filter === "TEXT_FAILED" && (item.text_status === "FAILED" || item.text_failed_pages > 0))
      || (filter === "NO_TEXT" && (item.text_status === "NO_TEXT" || item.text_empty_pages > 0));
    return item.name.toLocaleLowerCase().includes(keyword) && matchesState;
  });
  $("#document-count").textContent = state.documents.length;
  $("#document-list").innerHTML = visible.map((document) => {
    const [label, cssClass, symbol] = statuses[document.status];
    const ready = document.status === "READY";
    const [textLabel, textCSS, textIcon] = textState(document);
    const date = new Date(document.created_at).toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
    return `<div class="file-row ${state.selectedId === document.id ? "selected" : ""}" data-document="${document.id}" tabindex="0" role="button" aria-label="${escapeHTML(document.name)}，${label}" aria-pressed="${state.selectedId === document.id}">
      <div class="file-identity">
        <span class="file-thumbnail">${ready ? `<img src="/api/documents/${document.id}/pages/1?thumbnail=true" alt="" loading="lazy">` : '<i data-lucide="file-text"></i>'}</span>
        <div class="file-description">
          <strong class="file-name" title="${escapeHTML(document.name)}">${escapeHTML(document.name)}</strong>
          <span class="file-meta"><span>PDF</span><span>·</span><span>${sizeLabel(document.size_bytes)}</span>${document.page_count ? `<span>·</span><span>${document.page_count} 页</span>` : ""}</span>
          ${document.error ? `<span class="file-error">${escapeHTML(document.error)}</span>` : ""}
          ${ready ? `<span class="text-file-state ${textCSS === "pending" ? "warning" : textCSS === "failed" ? "error" : ""}"><i data-lucide="${textIcon}"></i>${escapeHTML(textLabel)}</span>` : ""}
        </div>
      </div>
      <span class="status-badge ${cssClass}"><i data-lucide="${symbol}"></i>${label}</span>
      <span class="file-date date-column" title="${escapeHTML(new Date(document.created_at).toLocaleString("zh-CN"))}">${date}</span>
      ${ready
        ? `<a class="icon-button file-action" href="/api/documents/${document.id}/file?download=true" title="下载 ${escapeHTML(document.name)}" aria-label="下载 ${escapeHTML(document.name)}"><i data-lucide="download"></i></a>`
        : document.status === "FAILED" ? `<button class="icon-button file-action" data-retry="${document.id}" title="重新检查文件" aria-label="重新检查文件"><i data-lucide="rotate-ccw"></i></button>` : "<span></span>"}
    </div>`;
  }).join("");

  const empty = $("#empty-state");
  empty.hidden = visible.length > 0;
  if (!visible.length) {
    if (!state.courses.length) {
      empty.innerHTML = `<span class="empty-symbol"><i data-lucide="library"></i></span><h3>从第一门课程开始</h3><p>给课程资料留一个整齐的位置。</p><div class="empty-actions"><button class="button primary" data-action="create"><i data-lucide="plus"></i>创建课程</button><button class="text-button" data-action="demo">试用示例课程</button></div>`;
    } else if (!state.documents.length) {
      empty.innerHTML = `<span class="empty-symbol"><i data-lucide="files"></i></span><h3>课程里还没有资料</h3><p>课件、讲义、复习笔记，都可以从这里开始。</p><button class="button primary" data-action="upload"><i data-lucide="upload"></i>上传 PDF</button>`;
    } else {
      empty.innerHTML = `<span class="empty-symbol"><i data-lucide="search"></i></span><h3>没有匹配的资料</h3><button class="text-button" data-action="clear-search">清除筛选</button>`;
    }
  }
  $("#list-footer").textContent = state.documents.length ? `共 ${state.documents.length} 份资料${visible.length !== state.documents.length ? ` · 当前显示 ${visible.length} 份` : ""}` : "";
  icons();
}

function sourceRevision(documents = state.documents) {
  const fields = ["id", "name", "status", "text_status", "text_run_id", "text_updated_at",
    "text_processed_pages", "text_pages", "text_empty_pages", "text_failed_pages"];
  return JSON.stringify([...documents].sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
    .map((item) => fields.map((field) => item[field] ?? null)));
}

function highlightHTML(text, keyword) {
  if (!keyword) return escapeHTML(text);
  // Match the backend's ASCII case-insensitivity without changing Unicode offsets.
  const fold = (value) => value.replace(/[A-Z]/g, (character) => character.toLowerCase());
  const haystack = fold(text);
  const needle = fold(keyword);
  const parts = [];
  let start = 0;
  let match = haystack.indexOf(needle);
  while (match >= 0 && parts.length < 2000) {
    parts.push(escapeHTML(text.slice(start, match)), `<mark>${escapeHTML(text.slice(match, match + keyword.length))}</mark>`);
    start = match + keyword.length;
    match = haystack.indexOf(needle, start);
  }
  parts.push(escapeHTML(text.slice(start)));
  return parts.join("");
}

function invalidateSearch(message = "正在搜索正文…") {
  state.searchRequest++;
  state.resultOpening++;
  state.searchAbort?.abort();
  state.searchLoading = false;
  state.searchResult = null;
  $("#body-results").replaceChildren();
  $("#body-results").setAttribute("aria-busy", "false");
  $("#search-pagination").hidden = true;
  $("#search-retry").hidden = true;
  $("#search-empty").hidden = true;
  $("#search-summary").textContent = message;
}

function resetSearch() {
  invalidateSearch("输入正文关键词");
  state.searchQuery = "";
  state.searchOffset = 0;
  state.searchNeedsUpdate = false;
  state.highlightQuery = "";
  $("#body-query").value = "";
  $("#search-coverage").replaceChildren();
}

function setLibraryView(view) {
  if (typeof cancelOverviewOpening === "function") cancelOverviewOpening();
  state.libraryView = ["overview", "search", "qa", "retrieval", "exercises", "review"].includes(view) ? view : "files";
  $("#overview-view").hidden = state.libraryView !== "overview";
  $("#library-workspace").classList.toggle("overviewing", state.libraryView === "overview");
  $("#files-view").hidden = state.libraryView !== "files";
  $("#body-search-view").hidden = state.libraryView !== "search";
  $("#qa-view").hidden = state.libraryView !== "qa";
  $("#retrieval-view").hidden = state.libraryView !== "retrieval";
  $("#exercises-view").hidden = state.libraryView !== "exercises";
  $("#review-view").hidden = state.libraryView !== "review";
  $("#library-workspace").classList.toggle("exercising", ["exercises", "review"].includes(state.libraryView));
  for (const tab of document.querySelectorAll("[data-library]")) {
    const active = tab.dataset.library === state.libraryView;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
  }
  if (state.libraryView === "search") syncSearch();
  if (state.libraryView === "qa" && typeof syncQA === "function") syncQA(true);
  if (state.libraryView === "exercises" && typeof syncExercises === "function") syncExercises(true);
  if (state.libraryView === "review" && typeof syncReviews === "function") syncReviews(true);
  if (state.libraryView === "overview" && typeof syncOverview === "function") syncOverview(true);
  saveSelection();
}

function renderSearchCoverage(coverage) {
  const notes = [];
  if (coverage.not_started) notes.push(`${coverage.not_started} 份资料尚未提取文字`);
  if (coverage.processing) notes.push(`${coverage.processing} 份资料正在处理，结果将自动更新`);
  if (coverage.failed) notes.push(`${coverage.failed} 份资料处理或提取失败，搜索范围可能不完整`);
  if (coverage.no_text) notes.push(`${coverage.no_text} 份资料没有可提取文字，未启用 OCR`);
  else if (coverage.empty_pages) notes.push(`${coverage.empty_pages} 页没有可提取文字`);
  $("#search-coverage").innerHTML = notes.map(escapeHTML).join("；")
    + (notes.length ? '<button class="text-button" data-show-files>查看文件与处理状态</button>' : "");
}

function renderBodyResults() {
  const result = state.searchResult;
  if (!result) return;
  $("#body-results").innerHTML = result.items.map((item, index) => `
    <button class="search-result ${item.document_id === state.selectedId && item.page_number === state.page ? "selected" : ""}"
      data-result="${index}" aria-label="${escapeHTML(item.filename)}，物理页 ${item.page_number}">
      <span class="search-result-title"><i data-lucide="file-text"></i><strong>${escapeHTML(item.filename)}</strong></span>
      <span class="search-result-page">PDF 物理页 ${item.page_number} / ${item.page_count}</span>
      <span class="search-snippet">${item.leading_ellipsis ? "…" : ""}${highlightHTML(item.snippet, result.query)}${item.trailing_ellipsis ? "…" : ""}</span>
    </button>`).join("");
  $("#search-summary").textContent = `“${result.query}” · 找到 ${result.total} 个页面`;
  renderSearchCoverage(result.coverage);
  const empty = $("#search-empty");
  empty.hidden = result.total > 0;
  empty.textContent = !result.coverage.documents ? "当前课程还没有资料。"
    : !result.coverage.searchable_pages ? "当前没有可搜索的正文，请先查看文件的文字提取状态。"
      : `已提取正文中没有找到“${result.query}”，可尝试更短的连续关键词。`;
  $("#search-pagination").hidden = result.total <= result.limit;
  $("#search-page-label").textContent = `第 ${Math.floor(result.offset / result.limit) + 1} / ${Math.max(1, Math.ceil(result.total / result.limit))} 页`;
  $("#search-previous").disabled = result.offset === 0;
  $("#search-next").disabled = !result.has_more;
  icons();
}

async function runBodySearch(offset = 0) {
  if (!state.searchQuery || !state.courseId) return;
  invalidateSearch();
  state.searchOffset = offset;
  const courseId = state.courseId;
  const query = state.searchQuery;
  const revision = sourceRevision();
  const requestId = state.searchRequest;
  const controller = new AbortController();
  state.searchAbort = controller;
  state.searchLoading = true;
  state.searchNeedsUpdate = false;
  $("#body-results").setAttribute("aria-busy", "true");
  try {
    const result = await api(`/api/courses/${courseId}/search?${new URLSearchParams({ q: query, offset })}`, { signal: controller.signal });
    if (requestId !== state.searchRequest || courseId !== state.courseId || query !== state.searchQuery) return;
    if (revision !== sourceRevision() || JSON.stringify(result.revision) !== sourceRevision()) {
      invalidateSearch("资料已更新，正在刷新结果…");
      state.searchNeedsUpdate = true;
      return;
    }
    if (offset > 0 && !result.items.length) { runBodySearch(0); return; }
    state.searchResult = result;
    renderBodyResults();
  } catch (error) {
    if (error.name !== "AbortError" && requestId === state.searchRequest) {
      $("#search-summary").textContent = "正文搜索未完成";
      $("#search-empty").hidden = false;
      $("#search-empty").textContent = error.message;
      $("#search-retry").hidden = false;
    }
  } finally {
    if (requestId === state.searchRequest) {
      state.searchLoading = false;
      $("#body-results").setAttribute("aria-busy", "false");
    }
  }
}

function syncSearch(force = false) {
  if (state.libraryView !== "search" || !state.rendered) return;
  if (!state.courseId) {
    invalidateSearch("请先创建或选择课程");
    return;
  }
  if (!state.searchQuery) return;
  const changed = state.searchResult && JSON.stringify(state.searchResult.revision) !== sourceRevision();
  if (force || state.searchNeedsUpdate || changed || (!state.searchResult && !state.searchLoading && $("#search-retry").hidden)) {
    runBodySearch(changed ? 0 : state.searchOffset);
  }
}

async function openSearchResult(index) {
  const result = state.searchResult;
  const item = result?.items[index];
  if (!item) return;
  const opening = ++state.resultOpening;
  const courseId = state.courseId;
  try {
    const page = await api(`/api/documents/${item.document_id}/pages/${item.page_number}/text`);
    if (opening !== state.resultOpening || courseId !== state.courseId || result !== state.searchResult) return;
    if (page.run_id !== item.run_id || page.page?.text_hash !== item.text_hash || page.page?.status !== "TEXT") {
      invalidateSearch("该资料已重新提取，正在刷新结果…");
      state.searchNeedsUpdate = true;
      await refresh(true);
      return;
    }
    const document = state.documents.find((entry) => entry.id === item.document_id);
    if (!document || document.status !== "READY") {
      invalidateSearch("资料状态已变化，正在刷新结果…");
      state.searchNeedsUpdate = true;
      await refresh(true);
      return;
    }
    state.highlightQuery = result.query;
    state.view = "compare";
    openPreview(document, true, item.page_number);
    renderBodyResults();
  } catch (error) {
    if (opening !== state.resultOpening || courseId !== state.courseId) return;
    toast(error.message, true);
    invalidateSearch("暂时无法打开该结果，请刷新搜索。");
    $("#search-retry").hidden = false;
  }
}

$("#body-search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  state.searchQuery = $("#body-query").value.trim();
  state.searchOffset = 0;
  state.highlightQuery = "";
  saveSelection();
  if (!state.searchQuery) { invalidateSearch("请输入正文关键词"); return; }
  if (state.pageText) $("#extracted-text").textContent = state.pageText;
  runBodySearch();
});
$("#body-query").addEventListener("input", () => {
  invalidateSearch("输入后搜索正文");
  state.searchQuery = "";
  state.highlightQuery = "";
  if (state.pageText) $("#extracted-text").textContent = state.pageText;
  saveSelection();
});
$(".library-tabs").addEventListener("click", (event) => {
  const tab = event.target.closest("[data-library]");
  if (tab) setLibraryView(tab.dataset.library);
});
$(".library-tabs").addEventListener("keydown", (event) => {
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const views = ["overview", "files", "search", "qa", "exercises", "review"];
  const index = views.indexOf(state.libraryView);
  const view = event.key === "Home" ? "overview" : event.key === "End" ? "review"
    : views[(index + (event.key === "ArrowRight" ? 1 : views.length - 1)) % views.length];
  setLibraryView(view);
  $(`[data-library="${view}"]`).focus();
});
$("#search-coverage").addEventListener("click", (event) => {
  if (event.target.closest("[data-show-files]")) {
    $("#search").value = "";
    $("#status-filter").value = "ALL";
    renderDocuments();
    setLibraryView("files");
  }
});
$("#body-results").addEventListener("click", (event) => {
  const button = event.target.closest("[data-result]");
  if (button) openSearchResult(Number(button.dataset.result));
});
$("#search-retry").addEventListener("click", () => runBodySearch(state.searchOffset));
$("#search-previous").addEventListener("click", () => runBodySearch(Math.max(0, state.searchOffset - 20)));
$("#search-next").addEventListener("click", () => runBodySearch(state.searchOffset + 20));

async function refresh(quiet = false) {
  if (state.libraryInvalid || $("#backup-dialog")?.open) return;
  const version = ++state.loadVersion;
  try {
    const { items } = await api("/api/courses");
    if (state.libraryInvalid || version !== state.loadVersion) return;
    const previousCourses = JSON.stringify(state.courses);
    const previousDocuments = JSON.stringify(state.documents);
    state.courses = items;
    if (!items.some((course) => course.id === state.courseId)) {
      if (state.courseId) resetSearch();
      state.courseId = items[0]?.id || null;
      state.selectedId = null;
    }
    const courseId = state.courseId;
    const result = courseId ? await api(`/api/courses/${courseId}/documents`) : { items: [] };
    if (state.libraryInvalid || version !== state.loadVersion || courseId !== state.courseId) return;
    state.documents = result.items;
    $("#connection-error").hidden = true;
    if (!state.rendered || previousCourses !== JSON.stringify(items)) renderCourses();
    if (!state.rendered || previousDocuments !== JSON.stringify(result.items)) renderDocuments();
    state.rendered = true;
    const selected = state.documents.find((item) => item.id === state.selectedId);
    if (selected?.status === "READY") {
      if ($("#preview-panel").hidden || $("#page-image").dataset.document !== selected.id) {
        openPreview(selected, false, state.savedPage);
      } else {
        renderExtraction(selected);
        if (previousDocuments !== JSON.stringify(result.items)) loadTextPage();
      }
    } else {
      closePreview();
    }
    syncSearch(!quiet);
    if (typeof syncQA === "function") syncQA();
    if (typeof syncExercises === "function") syncExercises();
    if (typeof syncReviews === "function") syncReviews();
    if (typeof syncOverview === "function") syncOverview();
    saveSelection();
  } catch (error) {
    if (state.libraryInvalid) return;
    $("#connection-error").textContent = "未能连接本地服务。请确认应用已启动，然后点击刷新。";
    $("#connection-error").hidden = false;
    if (state.libraryView === "search" && state.searchQuery) {
      invalidateSearch("未能连接本地服务，请刷新后重试。");
      $("#search-retry").hidden = false;
    }
    if (!quiet) toast(error.message, true);
  }
}

async function selectCourse(id) {
  if (id === state.courseId) return;
  state.courseId = id;
  state.selectedId = null;
  state.documents = [];
  if (typeof resetQA === "function") resetQA();
  if (typeof resetRetrieval === "function") resetRetrieval();
  if (typeof resetExercises === "function") resetExercises();
  if (typeof resetReviews === "function") resetReviews();
  if (typeof resetOverview === "function") resetOverview();
  resetSearch();
  $("#search").value = "";
  $("#status-filter").value = "ALL";
  closePreview();
  renderCourses();
  renderDocuments();
  saveSelection();
  await refresh();
}

function openCourseDialog() {
  $("#course-form").reset();
  $("#course-error").hidden = true;
  $("#course-dialog").showModal();
  $("#course-name").focus();
}
$("#course-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("#course-name").value.trim();
  if (!name) {
    $("#course-error").textContent = "请输入课程名称。";
    $("#course-error").hidden = false;
    return;
  }
  $("#course-submit").disabled = true;
  $("#course-error").hidden = true;
  try {
    const course = await api("/api/courses", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }),
    });
    state.courseId = course.id;
    resetSearch();
    state.selectedId = null;
    $("#search").value = "";
    $("#status-filter").value = "ALL";
    closePreview();
    state.rendered = false;
    $("#course-dialog").close();
    await refresh();
    toast(`已创建课程“${course.name}”`);
  } catch (error) {
    $("#course-error").textContent = error.message;
    $("#course-error").hidden = false;
  } finally { $("#course-submit").disabled = false; }
});

function openUploadDialog() {
  const course = state.courses.find((item) => item.id === state.courseId);
  if (!course) return;
  state.uploadCourseId = course.id;
  state.queue = [];
  $("#file-input").value = "";
  $("#upload-course-name").textContent = course.name;
  renderQueue();
  $("#upload-dialog").showModal();
}
function closeUploadDialog() {
  if (!state.uploading) $("#upload-dialog").close();
}
function addFiles(files) {
  if (state.uploading) return;
  for (const file of files) {
    let error = "";
    if (!file.name.toLowerCase().endsWith(".pdf")) error = "仅支持 PDF 文件。";
    else if (!file.size) error = "文件为空，请重新选择。";
    else if (file.size > 50 * 1024 * 1024) error = "文件超过 50 MB，请拆分后上传。";
    if (!state.queue.some((item) => item.file.name === file.name && item.file.size === file.size)) {
      state.queue.push({ file, status: error ? "invalid" : "waiting", error, progress: 0 });
    }
  }
  renderQueue();
}
function renderQueue() {
  $("#upload-queue").innerHTML = state.queue.map((item, index) => {
    const labels = {
      waiting: "等待上传", uploading: item.progress === 100 ? "正在保存，请稍候…" : `正在上传 ${item.progress}%`,
      complete: "已保存，正在检查文件", error: item.error, invalid: item.error,
    };
    return `<div class="upload-item">
      <div class="upload-item-heading"><span class="upload-item-name">${escapeHTML(item.file.name)}</span><span class="upload-item-meta">${sizeLabel(item.file.size)}</span>${!state.uploading ? `<button class="icon-button small" data-remove="${index}" title="移除此文件" aria-label="移除 ${escapeHTML(item.file.name)}"><i data-lucide="x"></i></button>` : ""}</div>
      <div class="upload-item-status ${["error", "invalid"].includes(item.status) ? "error" : ""}">${escapeHTML(labels[item.status])}</div>
      ${item.status === "uploading" ? `<progress value="${item.progress}" max="100" aria-label="上传进度"></progress>` : ""}
    </div>`;
  }).join("");
  const waiting = state.queue.filter((item) => item.status === "waiting").length;
  $("#start-upload").disabled = state.uploading || waiting === 0;
  $("#start-upload").querySelector("span").textContent = state.uploading ? "正在上传…" : "开始上传";
  $("#upload-summary").textContent = state.queue.length ? `${state.queue.length} 份文件` : "";
  $("#drop-zone").disabled = state.uploading;
  $("#close-upload").disabled = state.uploading;
  icons();
}
function transferFile(item) {
  return new Promise((resolve, reject) => {
    const data = new FormData();
    data.append("file", item.file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/courses/${state.uploadCourseId}/documents`);
    xhr.setRequestHeader("X-Library-Generation", state.libraryGeneration || "");
    xhr.timeout = 120000;
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        item.progress = Math.round(event.loaded / event.total * 100);
        renderQueue();
      }
    };
    xhr.onload = () => {
      let body;
      try { body = JSON.parse(xhr.responseText); } catch { body = {}; }
      if (body.library_changed) invalidateLibrary();
      if (xhr.status >= 200 && xhr.status < 300) resolve(body);
      else reject(new Error(body.detail || "上传失败，请稍后重试。"));
    };
    xhr.onerror = () => reject(new Error("连接中断，请确认本地服务仍在运行。"));
    xhr.ontimeout = () => reject(new Error("上传超时，请检查文件大小并重试。"));
    xhr.send(data);
  });
}
$("#start-upload").addEventListener("click", async () => {
  state.uploading = true;
  renderQueue();
  let uploaded = 0;
  for (const item of state.queue.filter((entry) => entry.status === "waiting")) {
    item.status = "uploading";
    renderQueue();
    try {
      await transferFile(item);
      item.status = "complete";
      uploaded++;
    } catch (error) {
      item.status = "error";
      item.error = error.message;
    }
    renderQueue();
  }
  state.uploading = false;
  renderQueue();
  await refresh();
  if (uploaded) toast(`已保存 ${uploaded} 份文件，检查结果将显示在资料列表。`);
  if (state.queue.length && state.queue.every((item) => item.status === "complete")) {
    $("#upload-dialog").close();
  }
});

function openPreview(document, scroll = true, page = 1) {
  state.selectedId = document.id;
  state.page = page;
  setZoom(100);
  $("#preview-panel").hidden = false;
  $("#library-workspace").classList.add("with-preview");
  $("#preview-name").textContent = document.name;
  $("#preview-meta").textContent = `${document.page_count} 页 · ${sizeLabel(document.size_bytes)}`;
  $("#page-number").max = document.page_count;
  $("#page-total").textContent = `/ ${document.page_count}`;
  $("#open-original").href = `/api/documents/${document.id}/file`;
  $("#download-original").href = `/api/documents/${document.id}/file?download=true`;
  $("#page-image").dataset.document = document.id;
  setView(state.view, false);
  renderExtraction(document);
  renderDocuments();
  loadPage();
  saveSelection();
  if (state.searchResult) renderBodyResults();
  if (scroll && window.innerWidth <= 980) {
    $("#preview-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}
function closePreview() {
  state.textRequest++;
  state.textAbort?.abort();
  state.pageText = "";
  state.selectedId = null;
  $("#preview-panel").hidden = true;
  $("#library-workspace").classList.remove("with-preview", "comparing");
  $("#page-image").removeAttribute("src");
  delete $("#page-image").dataset.document;
  saveSelection();
  if (state.searchResult) renderBodyResults();
}
async function loadPage() {
  const document = state.documents.find((item) => item.id === state.selectedId);
  if (!document) return;
  state.page = Math.max(1, Math.min(document.page_count, Math.trunc(Number(state.page)) || 1));
  state.savedPage = state.page;
  $("#page-number").value = state.page;
  $("#physical-page").textContent = `第 ${state.page} 页`;
  $("#previous-page").disabled = state.page <= 1;
  $("#next-page").disabled = state.page >= document.page_count;
  $("#preview-loading").hidden = false;
  $("#preview-error").hidden = true;
  $("#page-image").hidden = true;
  $("#page-image").alt = `${document.name}，第 ${state.page} 页`;
  const url = `/api/documents/${document.id}/pages/${state.page}`;
  $("#page-image").src = url;
  $("#open-original").href = `/api/documents/${document.id}/file#page=${state.page}`;
  loadTextPage();
  saveSelection();
}

function setView(view, persist = true) {
  if (!["original", "text", "compare"].includes(view)) view = "original";
  state.view = view;
  $("#original-view").hidden = view === "text";
  $("#text-view").hidden = view === "original";
  $("#comparison-body").classList.toggle("compare", view === "compare");
  $("#library-workspace").classList.toggle("comparing", view === "compare" && !$("#preview-panel").hidden);
  for (const tab of document.querySelectorAll("[data-view]")) {
    tab.setAttribute("aria-selected", String(tab.dataset.view === view));
    tab.tabIndex = tab.dataset.view === view ? 0 : -1;
  }
  if (persist) saveSelection();
}

function renderExtraction(document) {
  const [label, css, icon] = textState(document);
  $("#extraction-status").className = `status-badge ${css}`;
  $("#extraction-status").innerHTML = `<i data-lucide="${icon}"></i>${escapeHTML(label)}`;
  const busy = ["QUEUED", "PROCESSING"].includes(document.text_status);
  const processed = document.text_processed_pages || 0;
  $("#extraction-counts").textContent = document.text_status === "NOT_STARTED" ? ""
    : busy ? `${processed} / ${document.page_count} 页`
      : `${document.text_pages} 页有文字 / 共 ${document.page_count} 页`;
  $("#extraction-progress").hidden = !busy;
  $("#extraction-progress").max = document.page_count || 1;
  $("#extraction-progress").value = processed;
  $("#extraction-notice").hidden = !document.text_error;
  $("#extraction-notice").textContent = document.text_error || "";
  $("#extraction-notice").classList.toggle("error", document.text_status === "FAILED" || document.text_failed_pages > 0);
  $("#extract-text").disabled = busy || state.extractionRequest;
  $("#extract-text span").textContent = busy ? "正在处理"
    : document.text_status === "NOT_STARTED" ? "提取文字"
      : document.text_status === "FAILED" || document.text_failed_pages > 0 ? "重试提取" : "重新提取";
  icons();
}

function textMessage(title, detail = "", retry = false) {
  state.pageText = "";
  $("#extracted-text").hidden = true;
  $("#extracted-text").textContent = "";
  $("#text-message").hidden = false;
  $("#text-message-title").textContent = title;
  $("#text-message-detail").textContent = detail;
  $("#retry-text-load").hidden = !retry;
  $("#copy-text").disabled = true;
}

async function loadTextPage(clear = true) {
  const document = state.documents.find((item) => item.id === state.selectedId);
  if (!document) return;
  const page = state.page;
  const requestId = ++state.textRequest;
  state.textAbort?.abort();
  const controller = new AbortController();
  state.textAbort = controller;
  $("#text-page-label").textContent = `第 ${page} 页文字`;
  $("#text-source").textContent = `${document.name} · PDF 物理页 ${page} / ${document.page_count}`;
  if (clear) textMessage("正在载入本页文字");
  try {
    const result = await api(`/api/documents/${document.id}/pages/${page}/text`, { signal: controller.signal });
    if (requestId !== state.textRequest || state.selectedId !== result.document_id || state.page !== result.page_number) return;
    if (result.page?.status === "TEXT") {
      state.pageText = result.page.text;
      const text = $("#extracted-text");
      const highlighted = highlightHTML(result.page.text, state.highlightQuery);
      if (text.innerHTML !== highlighted) {
        text.innerHTML = highlighted;
        $("#text-page-content").scrollTop = 0;
        if (state.highlightQuery) {
          requestAnimationFrame(() => {
            const mark = text.querySelector("mark");
            if (mark) $("#text-page-content").scrollTop = Math.max(0, mark.offsetTop - text.offsetTop - 60);
          });
        }
      }
      text.hidden = false;
      $("#text-message").hidden = true;
      $("#copy-text").disabled = false;
    } else if (result.page?.status === "EMPTY") {
      textMessage("本页没有可提取文字", "可能是扫描图片或空白页；本轮未启用 OCR，请对照原文查看。");
    } else if (result.page?.status === "FAILED") {
      textMessage("本页文字提取失败", result.page.error);
    } else if (result.extraction_status === "NOT_STARTED") {
      textMessage("本文件尚未提取文字", "可从上方开始提取，原始 PDF 会保留。");
    } else if (result.extraction_status === "FAILED") {
      textMessage("文字提取未完成", result.extraction_error || "请从上方重试提取。");
    } else if (result.extraction_status === "QUEUED") {
      textMessage("文字提取正在排队", "轮到此文件后将按页处理。");
    } else {
      textMessage("本页尚未处理", `已处理 ${result.processed_pages} / ${result.page_count} 页，完成后将自动更新。`);
    }
  } catch (error) {
    if (error.name !== "AbortError" && requestId === state.textRequest) {
      textMessage("暂时无法载入文字", error.message, true);
    }
  }
}

$("#extract-text").addEventListener("click", async () => {
  const id = state.selectedId;
  if (!id || state.extractionRequest) return;
  state.extractionRequest = true;
  $("#extract-text").disabled = true;
  if (state.searchQuery) invalidateSearch("正在重新提取，搜索结果即将更新…");
  try {
    const updated = await api(`/api/documents/${id}/text-extraction`, { method: "POST" });
    const index = state.documents.findIndex((item) => item.id === id);
    if (index >= 0) state.documents[index] = updated;
    if (state.selectedId === id) {
      renderExtraction(updated);
      loadTextPage();
    }
    renderDocuments();
    syncSearch(true);
    toast("已安排按页提取文字。");
  } catch (error) { toast(error.message, true); syncSearch(true); }
  finally {
    state.extractionRequest = false;
    const selected = state.documents.find((item) => item.id === state.selectedId);
    if (selected) renderExtraction(selected);
  }
});
$("#retry-text-load").addEventListener("click", () => loadTextPage());
$("#copy-text").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(state.pageText); toast("已复制本页文字。"); }
  catch { toast("复制未完成，请直接选择文字复制。", true); }
});
$(".preview-tabs").addEventListener("click", (event) => {
  const tab = event.target.closest("[data-view]");
  if (tab) setView(tab.dataset.view);
});
$(".preview-tabs").addEventListener("keydown", (event) => {
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const tabs = [...document.querySelectorAll("[data-view]")];
  const current = tabs.findIndex((tab) => tab.dataset.view === state.view);
  const index = event.key === "Home" ? 0 : event.key === "End" ? 2
    : (current + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
  setView(tabs[index].dataset.view);
  tabs[index].focus();
});
$("#page-image").addEventListener("load", () => {
  $("#preview-loading").hidden = true;
  $("#page-image").hidden = false;
  $("#preview-canvas").scrollTop = 0;
});
$("#page-image").addEventListener("error", () => {
  if ($("#preview-panel").hidden) return;
  $("#preview-loading").hidden = true;
  $("#preview-error").hidden = false;
  $("#preview-error p").textContent = "此页暂时无法预览，请重新加载，或打开原文件查看。";
});
function setZoom(value) {
  state.zoom = Math.max(75, Math.min(250, value));
  $("#preview-canvas").style.setProperty("--page-zoom", `${state.zoom}%`);
  $("#zoom-reset").textContent = `${state.zoom}%`;
  $("#zoom-out").disabled = state.zoom <= 75;
  $("#zoom-in").disabled = state.zoom >= 250;
}
$("#zoom-in").addEventListener("click", () => setZoom(state.zoom + 25));
$("#zoom-out").addEventListener("click", () => setZoom(state.zoom - 25));
$("#zoom-reset").addEventListener("click", () => setZoom(100));
$("#retry-preview").addEventListener("click", () => {
  $("#page-image").removeAttribute("src");
  loadPage();
});
$("#previous-page").addEventListener("click", () => { state.page--; loadPage(); });
$("#next-page").addEventListener("click", () => { state.page++; loadPage(); });
$("#page-number").addEventListener("change", () => { state.page = Math.trunc(Number($("#page-number").value)); loadPage(); });
$("#page-number").addEventListener("keydown", (event) => {
  if (event.key === "Enter") { event.preventDefault(); $("#page-number").blur(); }
});
$("#close-preview").addEventListener("click", () => { closePreview(); renderDocuments(); });

$("#course-list").addEventListener("click", (event) => {
  const item = event.target.closest("[data-course]");
  if (item) selectCourse(item.dataset.course);
});
async function onDocumentAction(event) {
  if (event.target.closest("a")) return;
  const retry = event.target.closest("[data-retry]");
  if (retry) {
    retry.disabled = true;
    try {
      await api(`/api/documents/${retry.dataset.retry}/retry`, { method: "POST" });
      toast("已重新安排文件检查。");
      await refresh();
    } catch (error) { toast(error.message, true); retry.disabled = false; }
    return;
  }
  const row = event.target.closest("[data-document]");
  const document = state.documents.find((item) => item.id === row?.dataset.document);
  if (!document) return;
  if (document.status === "READY") openPreview(document);
  else if (document.status === "FAILED") toast(document.error, true);
  else toast("文件正在检查，完成后即可打开。");
}
$("#document-list").addEventListener("click", onDocumentAction);
$("#document-list").addEventListener("keydown", (event) => {
  if (["Enter", " "].includes(event.key) && event.target.matches(".file-row")) {
    event.preventDefault();
    onDocumentAction(event);
  }
});
$("#search").addEventListener("input", renderDocuments);
$("#status-filter").addEventListener("change", renderDocuments);
$("#refresh").addEventListener("click", async () => {
  $("#refresh").disabled = true;
  await refresh();
  $("#refresh").disabled = false;
});
$("#add-course-side").addEventListener("click", openCourseDialog);
$("#add-course-main").addEventListener("click", openCourseDialog);
$("#upload-main").addEventListener("click", openUploadDialog);
$("#close-upload").addEventListener("click", closeUploadDialog);
$("#upload-dialog").addEventListener("cancel", (event) => { if (state.uploading) event.preventDefault(); });
$("#file-input").addEventListener("change", (event) => { addFiles(event.target.files); event.target.value = ""; });
$("#drop-zone").addEventListener("click", () => $("#file-input").click());
for (const eventName of ["dragover", "dragenter"]) {
  $("#drop-zone").addEventListener(eventName, (event) => {
    event.preventDefault();
    if (!state.uploading) $("#drop-zone").classList.add("dragging");
  });
}
$("#drop-zone").addEventListener("dragleave", () => $("#drop-zone").classList.remove("dragging"));
$("#drop-zone").addEventListener("drop", (event) => {
  event.preventDefault();
  $("#drop-zone").classList.remove("dragging");
  addFiles(event.dataTransfer.files);
});
$("#upload-queue").addEventListener("click", (event) => {
  const remove = event.target.closest("[data-remove]");
  if (remove && !state.uploading) {
    state.queue.splice(Number(remove.dataset.remove), 1);
    renderQueue();
  }
});
document.addEventListener("click", async (event) => {
  const closer = event.target.closest("[data-close]");
  if (closer) $(`#${closer.dataset.close}`).close();
  const action = event.target.closest("[data-action]");
  if (!action) return;
  if (action.dataset.action === "create") openCourseDialog();
  if (action.dataset.action === "upload") openUploadDialog();
  if (action.dataset.action === "clear-search") {
    $("#search").value = "";
    $("#status-filter").value = "ALL";
    renderDocuments();
  }
  if (action.dataset.action === "demo") {
    action.disabled = true;
    try {
      const course = await api("/api/demo", { method: "POST" });
      state.courseId = course.id;
      resetSearch();
      await refresh();
      toast("示例课程已加入，文件检查后即可打开。");
    } catch (error) { toast(error.message, true); action.disabled = false; }
  }
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !state.uploading) refresh(true);
});
window.addEventListener("beforeunload", (event) => {
  if (state.uploading) { event.preventDefault(); event.returnValue = ""; }
});

async function start() {
  try { await api("/api/health"); } catch (error) { toast(error.message, true); }
  try {
    state.courseId = localStorage.getItem("zhiye-course") || null;
    state.selectedId = localStorage.getItem("zhiye-document") || null;
    state.savedPage = Number(localStorage.getItem("zhiye-page")) || 1;
    state.view = localStorage.getItem("zhiye-view") || "original";
    const savedSearch = JSON.parse(localStorage.getItem("zhiye-search") || "null");
    if (savedSearch?.courseId === state.courseId) {
      state.libraryView = ["overview", "search", "qa", "exercises", "review"].includes(savedSearch.view) ? savedSearch.view : "files";
      state.searchQuery = typeof savedSearch.query === "string" ? savedSearch.query.slice(0, 80) : "";
      $("#body-query").value = state.searchQuery;
    }
  } catch { /* No persistence of the UI selection is necessary for file persistence. */ }
  icons();
  setLibraryView(state.libraryView);
  await refresh();
  setInterval(() => {
    if (!document.hidden && !state.uploading) refresh(true);
  }, 2500);
}
start();
