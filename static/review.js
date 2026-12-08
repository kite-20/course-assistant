const reviewState = {
  course: null, version: 0, busy: false, loading: false, items: [], chosen: new Set(),
  sessionId: null, session: null, detail: null, listSignature: "", sessionSignature: "",
  timer: null, chain: Promise.resolve(), drafts: new Map(), pendingStart: null, opening: 0,
  saving: 0,
};
const reviewStatuses = { PENDING: "继续复习", MASTERED: "暂时掌握", REMOVED: "已移出" };
const reviewReasons = { MANUAL: "手动加入", DIFFERENT: "原练习与原文不同", BLANK: "原练习未填写" };
const reviewPath = (course) => `/api/courses/${course}`;
const reviewDraftKey = (course, id) => `zhiye-review-draft-${state.libraryGeneration && state.libraryGeneration !== "initial" ? state.libraryGeneration + "-" : ""}${course}-${id}`;
const reviewDate = (value) => value ? new Date(value).toLocaleString("zh-CN") : "尚未作答";
const reviewFailure = (error) => error instanceof TypeError
  ? "未能连接本机服务，请确认应用正在运行，再重新连接。"
  : error.message;

function rememberReview() {
  try {
    localStorage.setItem(`zhiye-review-${state.courseId}`, JSON.stringify({
      session: reviewState.sessionId, document: $("#review-document").value, status: $("#review-status").value,
    }));
  } catch {}
}
function reviewError(message) {
  $("#review-error").textContent = message;
  $("#review-error").hidden = false;
  $("#review-reload").hidden = false;
}
function cachedReviewDraft(course, session) {
  if (!session || session.status !== "DRAFT") return null;
  const key = reviewDraftKey(course, session.id);
  if (reviewState.drafts.has(key)) return reviewState.drafts.get(key);
  try { return JSON.parse(localStorage.getItem(key) || "null"); } catch { return null; }
}
function resetReviews() {
  flushReviewDraft();
  reviewState.version++;
  reviewState.opening++;
  Object.assign(reviewState, {
    course: state.courseId, busy: false, loading: false, items: [], chosen: new Set(),
    sessionId: null, session: null, detail: null, listSignature: "", sessionSignature: "", pendingStart: null, savedDocument: "",
  });
  $("#review-document").innerHTML = '<option value="">全部资料</option>';
  $("#review-status").value = "ACTIVE";
  try {
    const saved = JSON.parse(localStorage.getItem(`zhiye-review-${state.courseId}`) || "null");
    reviewState.sessionId = saved?.session || null;
    reviewState.savedDocument = saved?.document || "";
    if (["ACTIVE", "ALL", "PENDING", "MASTERED", "REMOVED"].includes(saved?.status)) $("#review-status").value = saved.status;
  } catch { reviewState.savedDocument = ""; }
  $("#review-list").replaceChildren();
  $("#review-session").replaceChildren();
  $("#review-detail").hidden = true;
  $("#review-detail").replaceChildren();
  $("#review-error").hidden = true;
  $("#review-reload").hidden = true;
  $("#review-session-history").innerHTML = '<option value="">还没有复习自测</option>';
  for (const el of document.querySelectorAll("#review-view button, #review-view select")) el.disabled = false;
  $("#review-start").disabled = true;
  $("#review-count").textContent = "还没有待复习题";
  updateReviewSelection();
}
function updateReviewSelection() {
  $("#review-selected-count").textContent = reviewState.chosen.size;
  $("#review-start").disabled = reviewState.busy || !reviewState.chosen.size;
}
function renderReviewList(result) {
  const signature = JSON.stringify(result);
  const available = new Set(result.items.filter((r) => !r.stale && r.status !== "REMOVED").map((r) => r.id));
  reviewState.chosen = new Set([...reviewState.chosen].filter((id) => available.has(id)));
  reviewState.items = result.items;
  if (signature !== reviewState.listSignature) {
    reviewState.listSignature = signature;
    $("#review-count").textContent = `${result.items.length} 题 · 继续复习 ${result.counts.PENDING} · 暂时掌握 ${result.counts.MASTERED}`;
    $("#review-list").innerHTML = result.items.length ? result.items.map((item) => `
      <div class="review-row" data-review-row="${item.id}">
        <label class="review-check"><input type="checkbox" data-review-select="${item.id}" ${reviewState.chosen.has(item.id) ? "checked" : ""} ${item.stale || item.status === "REMOVED" ? "disabled" : ""} aria-label="选择复习题：${escapeHTML(item.filename)}，物理页 ${item.page_number}"></label>
        <div class="review-row-content">
          <div class="review-source">${escapeHTML(item.filename)} · PDF 物理页 ${item.page_number}</div>
          <p class="review-prompt">${escapeHTML(item.before)}<span class="exercise-blank">（　　）</span>${escapeHTML(item.after)}</p>
          <p class="review-meta">${escapeHTML(reviewReasons[item.reason])} · 最近作答：${escapeHTML(reviewDate(item.last_answered_at))}${item.last_outcome ? ` · ${escapeHTML(exerciseOutcomes[item.last_outcome])}` : ""}</p>
          ${item.stale ? '<p class="qa-notice review-stale">来源已变化或不可用，暂停自测。请到填空自测从当前资料重新生成。</p>' : ""}
          <div class="review-row-actions">
            <select data-review-state="${item.id}" aria-label="复习状态：${escapeHTML(item.filename)}">${Object.entries(reviewStatuses).map(([key, label]) =>
              `<option value="${key}" ${item.status === key ? "selected" : ""}>${key === "PENDING" && item.status === "REMOVED" ? "重新加入 · 继续复习" : label}</option>`).join("")}</select>
            <button type="button" class="text-button" data-review-history="${item.id}"><i data-lucide="history"></i>历史与原文</button>
          </div>
        </div>
      </div>`).join("") : '<p class="qa-empty">当前筛选下没有待复习题。提交填空练习后会自动登记，也可以在结果中手动加入。</p>';
    icons();
  }
  updateReviewSelection();
}
function renderReviewSession() {
  const session = reviewState.session;
  if (!session) {
    $("#review-session").replaceChildren();
    reviewState.sessionSignature = "";
    return;
  }
  const signature = JSON.stringify({ ...session, answers: undefined, updated_at: undefined });
  if (signature === reviewState.sessionSignature) return;
  reviewState.sessionSignature = signature;
  const submitted = session.status === "SUBMITTED";
  const outcomes = new Map(session.results.map((r) => [r.question_id, r.outcome]));
  const answers = cachedReviewDraft(state.courseId, session) || session.answers;
  session.answers = answers;
  $("#review-session").innerHTML = `
    <div class="review-session-heading"><h3>${submitted ? "复习核对结果" : "复习自测"} · ${session.questions.length} 题</h3><span>${escapeHTML(reviewDate(session.created_at))}</span></div>
    ${session.stale ? '<p class="qa-notice" id="review-session-stale">来源已变化或不可用，旧题与记录保留。未提交的自测暂停核对，请从当前资料重新生成练习。</p>' : ""}
    <p class="exercise-rule">${escapeHTML(session.match_rule)}</p>
    ${submitted ? `<p class="exercise-summary">${session.results.filter((r) => r.outcome === "MATCH").length} / ${session.questions.length} 题与原文一致</p><p class="exercise-rule">文字核对结果已保存；复习状态由你自行标记。</p>` : ""}
    <form id="review-answer-form" autocomplete="off"><ol class="exercise-questions">
      ${session.questions.map((q, index) => `<li class="exercise-question">
        <p class="exercise-sentence">${escapeHTML(q.before)}<span class="exercise-blank">（　　）</span>${escapeHTML(q.after)}</p>
        <label for="review-answer-${q.id}" class="field-label">第 ${index + 1} 题作答</label>
        <input class="text-input review-answer" id="review-answer-${q.id}" data-review-answer="${q.id}" maxlength="200" value="${escapeHTML(answers[q.id] || "")}" ${submitted ? "readonly" : ""} aria-label="复习第 ${index + 1} 题答案">
        ${submitted ? `<div class="exercise-feedback ${outcomes.get(q.id) === "MATCH" ? "matched" : ""}">
          <strong>${escapeHTML(exerciseOutcomes[outcomes.get(q.id)])}</strong>
          <p>标准答案：<span class="review-standard">${escapeHTML(q.answer)}</span></p>
          <blockquote class="qa-quote review-original">${escapeHTML(q.original)}</blockquote>
          <button type="button" class="qa-citation" data-review-citation="${q.id}" title="打开原文对照"><i data-lucide="file-text"></i><span>${escapeHTML(q.filename)} · PDF 物理页 ${q.page_number}</span><i data-lucide="arrow-up-right"></i></button>
        </div>` : ""}
      </li>`).join("")}</ol>
      ${!submitted ? `<div class="exercise-submit-line"><span id="review-save-state" role="status">${cachedReviewDraft(state.courseId, session) ? "有待保存的作答" : "作答已保存"}</span><button id="review-submit" class="button primary" type="submit" ${session.stale ? "disabled" : ""}><i data-lucide="check"></i>提交核对</button></div>` : ""}
    </form>`;
  icons();
}
async function syncReviews(force = false) {
  if (state.libraryView !== "review" || !state.courseId || !state.rendered) return;
  if (reviewState.course !== state.courseId) resetReviews();
  if (reviewState.busy || (reviewState.loading && !force)) return;
  const course = state.courseId, version = ++reviewState.version;
  reviewState.loading = true;
  try {
    let doc = reviewState.savedDocument || $("#review-document").value;
    reviewState.savedDocument = "";
    const status = $("#review-status").value;
    const [list, history] = await Promise.all([
      api(`${reviewPath(course)}/review-items?${new URLSearchParams({ document_id: doc, status })}`),
      api(`${reviewPath(course)}/review-sessions`),
    ]);
    if (course !== state.courseId || version !== reviewState.version) return;
    const options = '<option value="">全部资料</option>' + list.documents.map((d) =>
      `<option value="${d.id}">${escapeHTML(d.name)}</option>`).join("");
    if ($("#review-document").innerHTML !== options) $("#review-document").innerHTML = options;
    $("#review-document").value = list.documents.some((d) => d.id === doc) ? doc : "";
    renderReviewList(list);
    if (!history.items.some((s) => s.id === reviewState.sessionId)) reviewState.sessionId = history.items[0]?.id || null;
    const historyHTML = history.items.length ? history.items.map((s) =>
      `<option value="${s.id}">${s.status === "DRAFT" ? "作答中" : "已提交"} · ${s.question_count} 题 · ${escapeHTML(reviewDate(s.created_at))}</option>`).join("")
      : '<option value="">还没有复习自测</option>';
    if ($("#review-session-history").innerHTML !== historyHTML) $("#review-session-history").innerHTML = historyHTML;
    $("#review-session-history").value = reviewState.sessionId || "";
    const selected = reviewState.sessionId;
    const session = selected ? await api(`${reviewPath(course)}/review-sessions/${selected}`) : null;
    if (course !== state.courseId || version !== reviewState.version || selected !== reviewState.sessionId) return;
    if (session?.status === "DRAFT" && reviewState.session?.id === session.id) session.answers = reviewState.session.answers;
    reviewState.session = session;
    renderReviewSession();
    if (reviewState.detail && !$("#review-detail").hidden) {
      const item = await api(`${reviewPath(course)}/review-items/${reviewState.detail.id}`);
      if (course !== state.courseId || version !== reviewState.version) return;
      if (JSON.stringify(item) !== JSON.stringify(reviewState.detail)) showReviewDetail(item);
    }
    if (cachedReviewDraft(course, session) && !reviewState.timer && !reviewState.saving) flushReviewDraft();
    rememberReview();
  } catch (error) {
    if (course === state.courseId && version === reviewState.version) reviewError(reviewFailure(error));
  } finally {
    if (version === reviewState.version) reviewState.loading = false;
  }
}
function queueReviewSave(course, session, answers) {
  reviewState.saving++;
  const task = async () => {
    try {
      await api(`${reviewPath(course)}/review-sessions/${session.id}`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ answers }),
      });
      const key = reviewDraftKey(course, session.id);
      if (JSON.stringify(reviewState.drafts.get(key)) === JSON.stringify(answers)) reviewState.drafts.delete(key);
      try { if (localStorage.getItem(key) === JSON.stringify(answers)) localStorage.removeItem(key); } catch {}
      if (state.courseId === course && reviewState.sessionId === session.id && !cachedReviewDraft(course, session)) {
        const label = $("#review-save-state");
        if (label) label.textContent = "作答已保存";
      }
    } catch (error) {
      if (state.courseId === course && reviewState.sessionId === session.id) {
        const label = $("#review-save-state");
        if (label) label.textContent = "尚未确认保存";
        reviewError(`${reviewFailure(error)} 输入已在当前浏览器保留，请重新连接后保存。`);
      }
    } finally { reviewState.saving--; }
  };
  reviewState.chain = reviewState.chain.then(task, task);
  return reviewState.chain;
}
function flushReviewDraft() {
  clearTimeout(reviewState.timer);
  reviewState.timer = null;
  const session = reviewState.session, course = reviewState.course;
  const answers = cachedReviewDraft(course, session);
  return answers ? queueReviewSave(course, session, { ...answers }) : reviewState.chain;
}
async function reviewAction(action, apply) {
  if (reviewState.busy) return;
  const course = state.courseId, version = ++reviewState.version;
  reviewState.busy = true;
  $("#review-error").hidden = true;
  $("#review-reload").hidden = true;
  for (const el of document.querySelectorAll("#review-view button, #review-view select")) el.disabled = true;
  for (const el of document.querySelectorAll("[data-review-answer]")) el.disabled = true;
  try {
    const result = await action();
    if (course !== state.courseId || version !== reviewState.version) return;
    if (apply) apply(result);
    reviewState.listSignature = "";
  } catch (error) {
    if (course === state.courseId && version === reviewState.version) reviewError(`${reviewFailure(error)} 已有作答不会覆盖，请重新连接查看后重试。`);
  } finally {
    if (course === state.courseId && version === reviewState.version) {
      reviewState.busy = false;
      reviewState.loading = false;
      for (const el of document.querySelectorAll("#review-view button, #review-view select")) el.disabled = false;
      for (const el of document.querySelectorAll("[data-review-answer]")) el.disabled = false;
      if (reviewState.session?.stale && $("#review-submit")) $("#review-submit").disabled = true;
      updateReviewSelection();
      syncReviews(true);
    }
  }
}
async function addExerciseToReview(button) {
  const course = state.courseId, exercise = exerciseState.selected, question = button.dataset.addReview;
  button.disabled = true;
  try {
    await api(`${reviewPath(course)}/review-items`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ exercise_id: exercise, question_id: question }),
    });
    if (course === state.courseId && exercise === exerciseState.selected) toast("已加入待复习；同一来源的同一道题只保留一个条目。");
  } catch (error) {
    if (course === state.courseId && exercise === exerciseState.selected) toast(reviewFailure(error), true);
  } finally { if (button.isConnected) button.disabled = false; }
}
function showReviewDetail(item) {
  reviewState.detail = item;
  $("#review-detail").hidden = false;
  $("#review-detail").innerHTML = `
    <div class="review-session-heading"><h3>历史与原文</h3><button type="button" class="icon-button" data-close-review-detail title="关闭历史" aria-label="关闭复习历史"><i data-lucide="x"></i></button></div>
    ${item.stale ? '<p class="qa-notice">来源已变化；这里保留旧题的原句与答案。请从当前资料重新生成练习。</p>' : ""}
    <p>标准答案：${escapeHTML(item.question.answer)}</p><blockquote class="qa-quote">${escapeHTML(item.question.original)}</blockquote>
    <button type="button" class="qa-citation" data-review-detail-citation title="打开原文对照"><i data-lucide="file-text"></i><span>${escapeHTML(item.filename)} · PDF 物理页 ${item.page_number}</span></button>
    <p class="exercise-rule">${escapeHTML(item.match_rule)}</p>
    <div class="review-answer-history">${item.history.length ? item.history.map((h) =>
      `<div class="review-history-entry"><small>${h.kind === "EXERCISE" ? "原练习" : "复习自测"} · ${escapeHTML(reviewDate(h.submitted_at))}</small><p>作答：${h.answer ? escapeHTML(h.answer) : "（空）"}</p><span>${escapeHTML(exerciseOutcomes[h.outcome])}</span></div>`).join("") : '<p class="qa-empty">还没有作答</p>'}</div>`;
  icons();
}
async function openReviewCitation(question) {
  const course = state.courseId, opening = ++reviewState.opening;
  if (!question?.document_id) return;
  try {
    const page = await api(`/api/documents/${question.document_id}/pages/${question.page_number}/text`);
    if (course !== state.courseId || opening !== reviewState.opening) return;
    const document = state.documents.find((d) => d.id === question.document_id);
    if (!document || document.status !== "READY") throw new Error("原文件暂不可用，请查看文件状态。");
    const changed = page.run_id !== question.run_id || page.page?.text_hash !== question.text_hash || page.page?.status !== "TEXT";
    state.view = "compare";
    state.highlightQuery = changed ? "" : question.original;
    openPreview(document, true, question.page_number);
    if (changed) { toast("来源已变化，请对照当前原文重新核对；旧题与答案保留。", true); syncReviews(true); }
  } catch (error) { if (course === state.courseId && opening === reviewState.opening) toast(reviewFailure(error), true); }
}

for (const selector of ["#review-document", "#review-status"]) {
  $(selector).addEventListener("change", () => {
    reviewState.chosen.clear();
    reviewState.pendingStart = null;
    rememberReview();
    syncReviews(true);
  });
}
$("#review-list").addEventListener("change", (event) => {
  const check = event.target.closest("[data-review-select]");
  if (check) {
    if (check.checked && reviewState.chosen.size >= 20) { check.checked = false; toast("一次最多选择 20 道题。", true); return; }
    if (check.checked) reviewState.chosen.add(check.dataset.reviewSelect); else reviewState.chosen.delete(check.dataset.reviewSelect);
    reviewState.pendingStart = null;
    updateReviewSelection();
  }
  const status = event.target.closest("[data-review-state]");
  if (status) {
    const course = state.courseId, id = status.dataset.reviewState, value = status.value;
    reviewAction(() => api(`${reviewPath(course)}/review-items/${id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: value }),
    }), () => { $("#review-detail").hidden = true; });
  }
});
$("#review-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-review-history]");
  if (!button) return;
  const course = state.courseId, id = button.dataset.reviewHistory;
  reviewAction(() => api(`${reviewPath(course)}/review-items/${id}`), showReviewDetail);
});
$("#review-detail").addEventListener("click", (event) => {
  if (event.target.closest("[data-close-review-detail]")) { $("#review-detail").hidden = true; reviewState.opening++; }
  if (event.target.closest("[data-review-detail-citation]")) openReviewCitation(reviewState.detail?.question);
});
$("#review-start").addEventListener("click", () => {
  if (!reviewState.chosen.size || reviewState.busy) return;
  const course = state.courseId, ids = [...reviewState.chosen];
  if (!reviewState.pendingStart) reviewState.pendingStart = crypto.randomUUID();
  const requestId = reviewState.pendingStart;
  reviewAction(async () => {
    await flushReviewDraft();
    return api(`${reviewPath(course)}/review-sessions`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_ids: ids, request_id: requestId }),
    });
  }, (session) => {
    reviewState.sessionId = session.id;
    reviewState.session = session;
    reviewState.sessionSignature = "";
    reviewState.pendingStart = null;
    $("#review-detail").hidden = true;
    renderReviewSession();
    rememberReview();
    $("#review-session").scrollIntoView({ behavior: "smooth", block: "start" });
  });
});
$("#review-session-history").addEventListener("change", () => {
  flushReviewDraft();
  reviewState.opening++;
  reviewState.sessionId = $("#review-session-history").value || null;
  reviewState.sessionSignature = "";
  $("#review-detail").hidden = true;
  rememberReview();
  syncReviews(true);
});
$("#review-session").addEventListener("input", (event) => {
  const input = event.target.closest("[data-review-answer]"), session = reviewState.session;
  if (!input || session?.status !== "DRAFT") return;
  session.answers[input.dataset.reviewAnswer] = input.value;
  const course = state.courseId, answers = { ...session.answers }, key = reviewDraftKey(course, session.id);
  reviewState.drafts.set(key, answers);
  try { localStorage.setItem(key, JSON.stringify(answers)); } catch {}
  $("#review-save-state").textContent = "正在保存作答…";
  clearTimeout(reviewState.timer);
  reviewState.timer = setTimeout(() => { reviewState.timer = null; queueReviewSave(course, session, answers); }, 400);
});
$("#review-session").addEventListener("submit", (event) => {
  event.preventDefault();
  const session = reviewState.session, course = state.courseId;
  if (!session || session.status !== "DRAFT" || session.stale || reviewState.busy) return;
  const answers = { ...session.answers };
  reviewAction(async () => {
    await flushReviewDraft();
    const result = await api(`${reviewPath(course)}/review-sessions/${session.id}/submit`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ answers }),
    });
    reviewState.drafts.delete(reviewDraftKey(course, session.id));
    try { localStorage.removeItem(reviewDraftKey(course, session.id)); } catch {}
    return result;
  }, (result) => { reviewState.session = result; reviewState.sessionSignature = ""; renderReviewSession(); });
});
$("#review-session").addEventListener("click", (event) => {
  const button = event.target.closest("[data-review-citation]");
  if (button) openReviewCitation(reviewState.session?.questions.find((q) => q.id === button.dataset.reviewCitation));
});
$("#review-reload").addEventListener("click", async () => {
  $("#review-error").hidden = true;
  $("#review-reload").hidden = true;
  const course = state.courseId;
  await flushReviewDraft();
  if (course === state.courseId) syncReviews(true);
});
window.addEventListener("beforeunload", () => {
  if (state.libraryInvalid) return;
  const session = reviewState.session, course = reviewState.course, answers = cachedReviewDraft(course, session);
  if (answers) fetch(`${reviewPath(course)}/review-sessions/${session.id}`, {
    method: "PUT", headers: { "Content-Type": "application/json", "X-Library-Generation": state.libraryGeneration || "" },
    body: JSON.stringify({ answers }), keepalive: true,
  }).catch(() => {});
});
