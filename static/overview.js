const overviewState = { course: null, version: 0, loading: false, signature: "", data: null, abort: null, opening: 0 };
function cancelOverviewOpening() { overviewState.opening++; }
function resetOverview() {
  overviewState.abort?.abort();
  Object.assign(overviewState, { course: state.courseId, version: overviewState.version + 1,
    opening: overviewState.opening + 1, loading: false, signature: "", data: null });
  $("#overview-content").innerHTML = '<p class="qa-empty">正在读取学习概览…</p>';
  $("#overview-content").setAttribute("aria-busy", "false");
  $("#overview-error").hidden = true;
  $("#overview-retry").hidden = true;
}
const overviewDate = (value) => new Date(value).toLocaleString("zh-CN");
function overviewRecords(records, empty) {
  const labels = { DRAFT: "继续草稿", SUBMITTED: "查看结果", ...qaLabels,
    INSUFFICIENT: "依据不足", FAILED: "失败" };
  return records.length ? records.map((r) => `
    <button type="button" class="overview-record" data-overview-kind="${r.kind}" data-overview-id="${r.id}" ${r.exercise_id ? `data-overview-exercise="${r.exercise_id}"` : ""}>
      <i data-lucide="${r.kind === "qa" ? "messages-square" : r.kind === "review" ? "bookmark-check" : "notebook-pen"}"></i>
      <span><strong>${escapeHTML(r.title)}</strong><small>${escapeHTML(overviewDate(r.time))}${r.question_count !== undefined ? ` · ${r.question_count} 题` : ""}</small></span>
      <span class="overview-record-status">${escapeHTML(r.kind === "exercise" && r.status === "INSUFFICIENT" ? "材料不足" : labels[r.status])}</span>
      <i data-lucide="chevron-right"></i>
    </button>`).join("") : `<p class="qa-empty">${empty}</p>`;
}
function renderOverview(data) {
  const signature = JSON.stringify(data);
  if (signature === overviewState.signature) return;
  overviewState.signature = signature;
  const documentsOpen = $("#overview-documents")?.open || false;
  const d = data.documents, p = data.practice, r = data.review;
  const textLabels = { NOT_STARTED: "未提取", QUEUED: "等待提取", PROCESSING: "提取中",
    COMPLETE: "全部有文字", PARTIAL: "部分页面无文字或失败", NO_TEXT: "无可提取文字", FAILED: "提取失败" };
  const metric = (name, value, key) => `<div class="overview-metric"><span>${name}</span><strong data-overview-count="${key}">${value}</strong></div>`;
  $("#overview-content").innerHTML = `
    <section class="overview-section">
      <div class="overview-heading"><h3>资料情况</h3><button class="text-button" data-overview-view="files"><i data-lucide="files"></i>文件列表</button></div>
      <div class="overview-metrics">
        ${metric("课程资料", d.total, "documents")}
        ${metric("问答可检索", d.qa_searchable, "searchable")}
        ${metric("可用于填空", d.cloze_eligible, "cloze")}
        ${metric("暂不可参与学习", d.unavailable, "unavailable")}
      </div>
      ${!d.total ? '<p class="qa-empty">课程里还没有资料。</p><button class="button secondary compact" data-overview-upload><i data-lucide="upload"></i>上传 PDF</button>' : `
      <p class="overview-note">问答可检索与可用于填空可能重叠；暂不可参与学习指两者都不能使用。可检索只表示有原文，不保证模型可用或一定能回答。</p>
      <div class="overview-text-states">${Object.entries(d.extraction_states).filter(([, n]) => n).map(([key, n]) => `<span>${textLabels[key]} ${n}</span>`).join("")}</div>
      <details id="overview-documents" ${documentsOpen ? "open" : ""}><summary>资料明细 · ${d.total} 份${d.limited ? ` · ${d.limited} 份可用范围不完整` : ""}</summary>
      ${d.items.map((doc) => `<div class="overview-document">
        <button class="overview-file" data-overview-document="${doc.id}"><i data-lucide="file-text"></i><span>${escapeHTML(doc.name)}</span><i data-lucide="arrow-up-right"></i></button>
        <p>${escapeHTML(statuses[doc.status][0])} · ${textLabels[doc.text_status]} · 当前文字页 ${doc.text_pages}${doc.empty_pages ? ` · 无文字页 ${doc.empty_pages}` : ""}${doc.failed_pages ? ` · 失败页 ${doc.failed_pages}` : ""}</p>
        <p>${doc.qa_searchable ? "问答可检索" : "暂不能参与问答"} · ${doc.cloze_eligible ? "可用于填空" : "暂不能生成填空"}</p>
        ${doc.reason || doc.error ? `<p class="overview-document-reason">${escapeHTML([doc.reason, doc.status === "FAILED" || doc.text_status === "FAILED" || doc.failed_pages ? doc.error : null].filter(Boolean).join(" ") || doc.error)}</p>` : ""}
      </div>`).join("")}</details>`}
    </section>
    <section class="overview-section">
      <div class="overview-heading"><h3>练习与自测</h3><button class="text-button" data-overview-view="exercises"><i data-lucide="notebook-pen"></i>填空自测</button></div>
      <div class="overview-metrics">
        ${metric("原练习已提交", p.exercise_submitted, "exercise-submitted")}
        ${metric("复习自测已提交", p.review_submitted, "review-submitted")}
        ${metric("原练习草稿", p.exercise_drafts, "exercise-drafts")}
        ${metric("复习自测草稿", p.review_drafts, "review-drafts")}
      </div>
      <p class="overview-note">一次提交算一次，重复确认不多计；同题再次自测分别计次。草稿不计入已提交。</p>
      ${!p.exercise_submitted && !p.review_submitted && !p.exercise_drafts && !p.review_drafts ? '<p class="qa-empty">还没有练习或复习自测记录。</p>' : ""}
      <h4>待完成草稿 · 最近 5 次</h4>
      ${overviewRecords(data.drafts, "没有待完成的草稿。")}
    </section>
    <section class="overview-section">
      <div class="overview-heading"><h3>待复习</h3><button class="text-button" data-overview-view="review"><i data-lucide="bookmark-check"></i>待复习列表</button></div>
      <div class="overview-metrics">
        ${metric("列表中的题", r.active, "review-active")}
        ${metric("继续复习", r.pending, "pending")}
        ${metric("暂时掌握", r.mastered, "mastered")}
        ${metric("来源变化或不可用", r.stale, "stale")}
      </div>
      <p class="overview-note">列表中的题 = 继续复习 + 暂时掌握；已移出的 ${r.removed} 题不计入。来源变化或不可用与前两种状态重叠，不另加到总数；这些题暂停自测。</p>
      <p class="overview-note">当前可选入自测 ${r.available} 题。暂时掌握来自你的手动标记，不代表系统判断已理解。</p>
      ${!r.active ? '<p class="qa-empty">当前没有待复习题，可从填空结果加入。</p>' : ""}
    </section>
    <section class="overview-section">
      <div class="overview-heading"><h3>最近记录</h3><span>每类最多 5 条</span></div>
      <h4>原练习 · 按最近保存时间</h4>${overviewRecords(data.recent.exercises, "还没有原练习记录。")}
      <h4>复习自测 · 按最近保存时间</h4>${overviewRecords(data.recent.reviews, "还没有复习自测记录。")}
      <h4>课程问答 · 按提问时间</h4>${overviewRecords(data.recent.questions, "还没有问答记录。")}
    </section>`;
  icons();
}
async function syncOverview(force = false) {
  if (state.libraryView !== "overview" || !state.rendered) return;
  if (overviewState.course !== state.courseId) resetOverview();
  if (!state.courseId) {
    $("#overview-content").innerHTML = '<p class="qa-empty">还没有课程。</p><button class="button secondary compact" data-overview-create><i data-lucide="plus"></i>创建课程</button>';
    return;
  }
  if (overviewState.loading && !force) return;
  overviewState.abort?.abort();
  const course = state.courseId, version = ++overviewState.version;
  const abort = new AbortController();
  overviewState.abort = abort;
  overviewState.loading = true;
  $("#overview-content").setAttribute("aria-busy", "true");
  try {
    const data = await api(`/api/courses/${course}/overview`, { signal: abort.signal });
    if (course !== state.courseId || version !== overviewState.version) return;
    overviewState.data = data;
    $("#overview-error").hidden = true;
    $("#overview-retry").hidden = true;
    renderOverview(data);
  } catch (error) {
    if (error.name === "AbortError" || course !== state.courseId || version !== overviewState.version) return;
    $("#overview-error").textContent = `${error instanceof TypeError ? "未能连接本机服务，请确认应用已启动。" : error.message} 当前数字尚未更新，请重新读取。`;
    $("#overview-error").hidden = false;
    $("#overview-retry").hidden = false;
  } finally {
    if (version === overviewState.version) {
      overviewState.loading = false;
      $("#overview-content").setAttribute("aria-busy", "false");
    }
  }
}
async function openOverviewRecord(button) {
  const course = state.courseId, opening = ++overviewState.opening;
  const current = () => course === state.courseId && opening === overviewState.opening && state.libraryView === "overview";
  const kind = button.dataset.overviewKind, id = button.dataset.overviewId;
  button.disabled = true;
  try {
    if (kind === "exercise") {
      const exercise = button.dataset.overviewExercise;
      await flushExerciseDraft();
      if (!current()) return;
      const detail = await api(`${exerciseURL(course, exercise)}${id !== exercise ? `?attempt_id=${encodeURIComponent(id)}` : ""}`);
      if (!current()) return;
      if (exerciseState.courseId !== course) resetExercises();
      Object.assign(exerciseState, { selected: exercise, attemptId: detail.attempt?.id || null,
        detail, signature: "", version: exerciseState.version + 1, loading: false });
      rememberExercise();
      renderExercises();
      setLibraryView("exercises");
    } else if (kind === "review") {
      await flushReviewDraft();
      if (!current()) return;
      const session = await api(`/api/courses/${course}/review-sessions/${id}`);
      if (!current()) return;
      if (reviewState.course !== course) resetReviews();
      Object.assign(reviewState, { sessionId: id, session, sessionSignature: "",
        version: reviewState.version + 1, loading: false });
      $("#review-detail").hidden = true;
      rememberReview();
      renderReviewSession();
      setLibraryView("review");
    } else if (kind === "qa") {
      const detail = await api(`/api/courses/${course}/questions/${id}`);
      if (!current()) return;
      if (qaState.courseId !== course) resetQA();
      Object.assign(qaState, { selected: id, detail, signature: "", version: qaState.version + 1, loading: false });
      saveQuestionSelection();
      renderQA();
      setLibraryView("qa");
    }
  } catch (error) {
    if (course === state.courseId && opening === overviewState.opening) toast(
      error instanceof TypeError ? "未能连接本机服务，请恢复连接后重试。" : error.message, true);
  } finally { if (button.isConnected) button.disabled = false; }
}
$("#overview-retry").addEventListener("click", () => syncOverview(true));
$("#overview-content").addEventListener("click", (event) => {
  const view = event.target.closest("[data-overview-view]");
  if (view) {
    if (view.dataset.overviewView === "files") { $("#search").value = ""; $("#status-filter").value = "ALL"; renderDocuments(); }
    setLibraryView(view.dataset.overviewView);
  }
  if (event.target.closest("[data-overview-create]")) openCourseDialog();
  if (event.target.closest("[data-overview-upload]")) openUploadDialog();
  const record = event.target.closest("[data-overview-kind]");
  if (record) openOverviewRecord(record);
  const file = event.target.closest("[data-overview-document]");
  if (file) {
    $("#search").value = "";
    $("#status-filter").value = "ALL";
    setLibraryView("files");
    renderDocuments();
    const doc = state.documents.find((d) => d.id === file.dataset.overviewDocument);
    if (doc?.status === "READY") openPreview(doc);
    else { closePreview(); renderDocuments(); }
    const row = [...document.querySelectorAll("[data-document]")].find((el) => el.dataset.document === file.dataset.overviewDocument);
    row?.scrollIntoView({ behavior: "smooth", block: "center" });
    row?.focus({ preventScroll: true });
  }
});
