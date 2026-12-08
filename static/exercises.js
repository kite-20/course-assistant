const exerciseState = {
  courseId: null, selected: null, attemptId: null, detail: null, version: 0,
  loading: false, busy: false, opening: 0, signature: "", optionsSignature: "",
  timer: null, chain: Promise.resolve(), saving: 0, pendingGeneration: null,
  drafts: new Map(),
};
const exerciseLabels = { READY: "可作答", INSUFFICIENT: "材料不足", FAILED: "生成失败" };
const exerciseOutcomes = { MATCH: "与原文一致", DIFFERENT: "与原文不同，待核对", BLANK: "未填写" };
const exerciseURL = (course, id) => `/api/courses/${course}/exercises/${id}`;
const draftKey = (course, id, attempt) => `zhiye-exercise-draft-${state.libraryGeneration && state.libraryGeneration !== "initial" ? state.libraryGeneration + "-" : ""}${course}-${id}-${attempt}`;

function rememberExercise() {
  try {
    localStorage.setItem(`zhiye-exercise-${state.courseId}`, JSON.stringify({
      id: exerciseState.selected, attempt: exerciseState.attemptId,
    }));
  } catch {}
}
function pendingDraft(course, detail) {
  if (!detail?.attempt || detail.attempt.status !== "DRAFT") return null;
  const key = draftKey(course, detail.id, detail.attempt.id);
  if (exerciseState.drafts.has(key)) return exerciseState.drafts.get(key);
  try {
    return JSON.parse(localStorage.getItem(key) || "null");
  } catch { return null; }
}
function resetExercises() {
  flushExerciseDraft();
  exerciseState.version++;
  exerciseState.opening++;
  Object.assign(exerciseState, {
    courseId: state.courseId, selected: null, attemptId: null, detail: null,
    loading: false, busy: false, signature: "", optionsSignature: "", pendingGeneration: null,
  });
  try {
    const saved = JSON.parse(localStorage.getItem(`zhiye-exercise-${state.courseId}`) || "null");
    exerciseState.selected = saved?.id || null;
    exerciseState.attemptId = saved?.attempt || null;
  } catch {}
  $("#exercise-error").hidden = true;
  $("#exercise-reload").hidden = true;
  $("#exercise-history").innerHTML = '<option value="">还没有练习</option>';
  $("#exercise-result").innerHTML = '<p class="qa-empty">还没有练习</p>';
  $("#exercise-document").innerHTML = '<option value="">请选择 PDF</option>';
  $("#exercise-availability").textContent = "";
  for (const control of document.querySelectorAll("#exercises-view button, #exercises-view select, #exercises-view input")) {
    control.disabled = false;
  }
  $("#exercise-create span").textContent = "生成练习";
  $("#exercise-create").disabled = !state.courseId;
}
function exerciseError(message) {
  $("#exercise-error").textContent = message;
  $("#exercise-error").hidden = false;
  $("#exercise-reload").hidden = false;
}
function renderExercises() {
  const detail = exerciseState.detail;
  const attempt = detail?.attempt;
  const submitted = attempt?.status === "SUBMITTED";
  // Polling and draft saves must not replace focused inputs while someone types.
  const signature = JSON.stringify(detail ? {
    id: detail.id, status: detail.status, stale: detail.stale, message: detail.message,
    questions: detail.questions, attemptId: attempt?.id, submitted,
    attempts: detail.attempts, results: submitted ? attempt?.results : [],
  } : null);
  if (signature === exerciseState.signature) return;
  exerciseState.signature = signature;
  if (!detail) {
    $("#exercise-result").innerHTML = '<p class="qa-empty">还没有练习</p>';
    return;
  }
  const results = new Map((attempt?.results || []).map((r) => [r.question_id, r.outcome]));
  const matched = (attempt?.results || []).filter((r) => r.outcome === "MATCH").length;
  $("#exercise-result").innerHTML = `
    <div class="qa-result-heading"><h3>${escapeHTML(detail.filename)}</h3><span class="qa-status">${escapeHTML(exerciseLabels[detail.status])} · ${detail.questions.length} 题</span></div>
    <p class="qa-notice">${escapeHTML(detail.message)}</p>
    <p id="exercise-stale" class="qa-notice" role="status" ${detail.stale ? "" : "hidden"}>来源已变化或当前不可用。这组旧题、标准答案和作答仍按出题时的原文保留，请重新核对；重新生成会使用当前文字。</p>
    ${detail.attempts.length ? `<div class="qa-history-line"><label for="exercise-attempt-history">作答记录</label><select id="exercise-attempt-history" aria-label="选择作答记录">${detail.attempts.map((a, i) =>
      `<option value="${a.id}" ${a.id === attempt?.id ? "selected" : ""}>${a.status === "DRAFT" ? "作答中" : "已提交"} · ${escapeHTML(new Date(a.created_at).toLocaleString("zh-CN"))} · ${detail.attempts.length - i}</option>`).join("")}</select></div>` : ""}
    ${attempt ? `<p class="exercise-rule">${escapeHTML(detail.match_rule)}</p>` : ""}
    ${submitted ? `<p class="exercise-summary" role="status">${matched} / ${detail.questions.length} 题与原文一致</p>` : ""}
    <form id="exercise-answer-form" autocomplete="off">
      <ol class="exercise-questions">${detail.questions.map((q, index) => `
        <li class="exercise-question" data-exercise-question="${q.id}">
          <p class="exercise-sentence">${escapeHTML(q.before)}<span class="exercise-blank" aria-label="填空处">（　　）</span>${escapeHTML(q.after)}</p>
          <label class="field-label" for="answer-${q.id}">第 ${index + 1} 题作答</label>
          <input id="answer-${q.id}" class="text-input exercise-answer" data-answer="${q.id}" maxlength="200" value="${escapeHTML(attempt?.answers[q.id] || "")}" ${submitted ? "readonly" : ""} aria-label="第 ${index + 1} 题答案">
          ${submitted ? `<div class="exercise-feedback ${results.get(q.id) === "MATCH" ? "matched" : ""}">
            <strong>${escapeHTML(exerciseOutcomes[results.get(q.id)] || "待核对")}</strong>
            <p>标准答案：<span class="exercise-standard">${escapeHTML(q.answer)}</span></p>
            <blockquote class="qa-quote exercise-original">${escapeHTML(q.original)}</blockquote>
            <button type="button" class="qa-citation exercise-citation" data-exercise-citation="${q.id}" title="打开原文对照"><i data-lucide="file-text"></i><span>${escapeHTML(q.filename)} · PDF 物理页 ${q.page_number}</span><i data-lucide="arrow-up-right"></i></button>
            <button type="button" class="text-button" data-add-review="${q.id}"><i data-lucide="bookmark-plus"></i>加入待复习</button>
          </div>` : ""}
        </li>`).join("")}</ol>
      ${attempt && !submitted ? '<div class="exercise-submit-line"><span id="exercise-save-state" role="status">作答已保存</span><button id="exercise-submit" type="submit" class="button primary"><i data-lucide="check"></i>提交核对</button></div>' : ""}
    </form>
    ${submitted ? '<p class="exercise-rule">与原文不同、未填写的题目已登记到待复习；你手动选择的掌握或移出状态会保留。</p>' : ""}
    <div class="exercise-footer"><small>${escapeHTML(new Date(detail.created_at).toLocaleString("zh-CN"))}</small>
      ${submitted ? '<button class="button secondary compact" data-exercise-again><i data-lucide="rotate-ccw"></i>再做一次</button>' : ""}
      <button class="button secondary compact" data-exercise-regenerate><i data-lucide="refresh-cw"></i>${detail.status === "READY" ? "重新生成" : "重试生成"}</button></div>`;
  icons();
  const cached = pendingDraft(state.courseId, detail);
  if (!submitted && cached) {
    detail.attempt.answers = cached;
    for (const input of document.querySelectorAll("[data-answer]")) input.value = cached[input.dataset.answer] || "";
    $("#exercise-save-state").textContent = "有待保存的作答";
  }
}

async function syncExercises(force = false) {
  if (state.libraryView !== "exercises" || !state.courseId || !state.rendered) return;
  if (exerciseState.courseId !== state.courseId) resetExercises();
  if (exerciseState.busy || (exerciseState.loading && !force)) return;
  const version = ++exerciseState.version, course = state.courseId;
  exerciseState.loading = true;
  try {
    const [options, history] = await Promise.all([
      api(`/api/courses/${course}/exercise-options`),
      api(`/api/courses/${course}/exercises`),
    ]);
    if (version !== exerciseState.version || course !== state.courseId) return;
    const optionsSignature = JSON.stringify(options.items);
    if (optionsSignature !== exerciseState.optionsSignature) {
      const selectedDoc = $("#exercise-document").value;
      $("#exercise-document").innerHTML = '<option value="">请选择 PDF</option>' + options.items.map((d) =>
        `<option value="${d.id}" ${d.eligible ? "" : "disabled"}>${escapeHTML(d.name)}${d.eligible ? "" : "（暂不可用）"}</option>`).join("");
      $("#exercise-document").value = options.items.some((d) => d.id === selectedDoc && d.eligible)
        ? selectedDoc : options.items.find((d) => d.eligible)?.id || "";
      $("#exercise-availability").innerHTML = !options.items.length ? "当前课程还没有 PDF，请先上传并提取文字。"
        : options.items.filter((d) => !d.eligible || d.empty_pages).map((d) =>
          `<div>${escapeHTML(d.name)}：${escapeHTML(d.reason || `${d.empty_pages} 个无文字页不参与出题。`)}</div>`).join("");
      exerciseState.optionsSignature = optionsSignature;
    }
    $("#exercise-create").disabled = !$("#exercise-document").value;
    if (!history.items.some((item) => item.id === exerciseState.selected)) {
      exerciseState.selected = history.items[0]?.id || null;
      exerciseState.attemptId = null;
    }
    const historyHTML = history.items.length ? history.items.map((item) =>
      `<option value="${item.id}">${escapeHTML(item.filename)} · ${item.question_count} 题 · ${escapeHTML(exerciseLabels[item.status])} · ${escapeHTML(new Date(item.created_at).toLocaleString("zh-CN"))}</option>`).join("")
      : '<option value="">还没有练习</option>';
    if ($("#exercise-history").innerHTML !== historyHTML) $("#exercise-history").innerHTML = historyHTML;
    $("#exercise-history").value = exerciseState.selected || "";
    const selected = exerciseState.selected, selectedAttempt = exerciseState.attemptId;
    const detail = selected ? await api(exerciseURL(course, selected)
      + (selectedAttempt ? `?attempt_id=${encodeURIComponent(selectedAttempt)}` : "")) : null;
    if (version !== exerciseState.version || course !== state.courseId || selected !== exerciseState.selected
      || selectedAttempt !== exerciseState.attemptId) return;
    const previous = exerciseState.detail;
    // Unacknowledged local input takes precedence over a polling response.
    if (detail?.attempt?.status === "DRAFT" && previous?.attempt?.id === detail.attempt.id) {
      detail.attempt.answers = previous.attempt.answers;
    }
    exerciseState.detail = detail;
    exerciseState.attemptId = detail?.attempt?.id || null;
    rememberExercise();
    renderExercises();
    if (pendingDraft(course, detail) && !exerciseState.saving && !exerciseState.timer) {
      flushExerciseDraft();
    }
  } catch (error) {
    if (version === exerciseState.version && course === state.courseId) exerciseError(error.message);
  } finally {
    if (version === exerciseState.version) exerciseState.loading = false;
  }
}

function queueExerciseSave(course, detail, answers) {
  const attempt = detail.attempt;
  exerciseState.saving++;
  const task = async () => {
    try {
      await api(`${exerciseURL(course, detail.id)}/attempts/${attempt.id}`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ answers }),
      });
      const key = draftKey(course, detail.id, attempt.id);
      if (JSON.stringify(exerciseState.drafts.get(key)) === JSON.stringify(answers)) exerciseState.drafts.delete(key);
      try { if (localStorage.getItem(key) === JSON.stringify(answers)) localStorage.removeItem(key); } catch {}
      if (state.courseId === course && exerciseState.detail?.attempt?.id === attempt.id) {
        const label = $("#exercise-save-state");
        if (label && !pendingDraft(course, exerciseState.detail)) label.textContent = "作答已保存";
      }
    } catch (error) {
      if (state.courseId === course && exerciseState.detail?.attempt?.id === attempt.id) {
        const label = $("#exercise-save-state");
        if (label) label.textContent = "尚未确认保存";
        exerciseError(`${error.message} 本页保留了输入，请重新连接后保存。`);
      }
    } finally { exerciseState.saving--; }
  };
  exerciseState.chain = exerciseState.chain.then(task, task);
  return exerciseState.chain;
}
function flushExerciseDraft() {
  clearTimeout(exerciseState.timer);
  exerciseState.timer = null;
  const detail = exerciseState.detail, course = exerciseState.courseId;
  const cached = pendingDraft(course, detail);
  if (cached) return queueExerciseSave(course, detail, cached);
  return exerciseState.chain;
}
async function generateExercises(retry = false) {
  if (exerciseState.busy || !state.courseId) return;
  const course = state.courseId;
  const source = retry ? exerciseState.detail?.document_id : $("#exercise-document").value;
  const count = retry ? exerciseState.detail?.requested_count : Number($("#exercise-count").value);
  if (!source || !Number.isInteger(count) || count < 1 || count > 20) {
    exerciseError("请选择可用的 PDF 和 1–20 的整数题量。");
    return;
  }
  await flushExerciseDraft();
  if (course !== state.courseId) return;
  const params = `${course}:${source}:${count}`;
  if (!exerciseState.pendingGeneration || exerciseState.pendingGeneration.params !== params || retry) {
    exerciseState.pendingGeneration = { params, id: crypto.randomUUID() };
  }
  const requestId = exerciseState.pendingGeneration.id;
  await exerciseAction(async () => api(`/api/courses/${course}/exercises`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ document_id: source, count, request_id: requestId }),
  }), "正在生成练习…");
}

async function exerciseAction(action, message) {
  if (exerciseState.busy) return;
  const course = state.courseId, version = ++exerciseState.version;
  exerciseState.busy = true;
  $("#exercise-error").hidden = true;
  $("#exercise-reload").hidden = true;
  for (const control of document.querySelectorAll("#exercises-view button, #exercises-view select, #exercises-view input")) {
    control.disabled = true;
  }
  const label = $("#exercise-create span");
  label.textContent = message;
  try {
    const detail = await action();
    if (course !== state.courseId || version !== exerciseState.version) return;
    exerciseState.selected = detail.id;
    exerciseState.attemptId = detail.attempt?.id || null;
    exerciseState.detail = detail;
    exerciseState.signature = "";
    exerciseState.pendingGeneration = null;
    rememberExercise();
    renderExercises();
  } catch (error) {
    if (course === state.courseId && version === exerciseState.version) {
      exerciseError(`${error.message} 重试会保留已有练习和作答；连接中断时请先重新连接查看记录。`);
    }
  } finally {
    if (course === state.courseId && version === exerciseState.version) {
      exerciseState.busy = false;
      exerciseState.loading = false;
      label.textContent = "生成练习";
      for (const control of document.querySelectorAll("#exercises-view button, #exercises-view select, #exercises-view input")) {
        control.disabled = false;
      }
      $("#exercise-create").disabled = !$("#exercise-document").value;
      syncExercises(true);
    }
  }
}

async function openExerciseCitation(questionId) {
  const detail = exerciseState.detail;
  const question = detail?.questions.find((q) => q.id === questionId);
  if (!question?.document_id) return;
  const course = state.courseId, opening = ++exerciseState.opening;
  try {
    const page = await api(`/api/documents/${question.document_id}/pages/${question.page_number}/text`);
    if (course !== state.courseId || opening !== exerciseState.opening || detail.id !== exerciseState.selected) return;
    const document = state.documents.find((d) => d.id === question.document_id);
    if (!document || document.status !== "READY") throw new Error("原文件暂不可用，请查看文件状态。");
    const changed = page.run_id !== question.run_id || page.page?.text_hash !== question.text_hash || page.page?.status !== "TEXT";
    state.view = "compare";
    state.highlightQuery = changed ? "" : question.original;
    openPreview(document, true, question.page_number);
    if (changed) { toast("来源已变化，旧题答案保持原样，请对照当前原文重新核对。", true); syncExercises(true); }
  } catch (error) {
    if (course === state.courseId && opening === exerciseState.opening) toast(error.message, true);
  }
}

$("#exercise-generate").addEventListener("submit", (event) => { event.preventDefault(); generateExercises(); });
$("#exercise-document").addEventListener("change", () => { $("#exercise-create").disabled = !$("#exercise-document").value; exerciseState.pendingGeneration = null; });
$("#exercise-history").addEventListener("change", () => {
  flushExerciseDraft();
  exerciseState.selected = $("#exercise-history").value || null;
  exerciseState.attemptId = null;
  exerciseState.opening++;
  exerciseState.signature = "";
  rememberExercise();
  syncExercises(true);
});
$("#exercise-reload").addEventListener("click", async () => {
  $("#exercise-error").hidden = true;
  $("#exercise-reload").hidden = true;
  await flushExerciseDraft();
  syncExercises(true);
});
$("#exercise-result").addEventListener("input", (event) => {
  const input = event.target.closest("[data-answer]"), detail = exerciseState.detail;
  if (!input || detail?.attempt?.status !== "DRAFT") return;
  detail.attempt.answers[input.dataset.answer] = input.value;
  exerciseState.drafts.set(draftKey(state.courseId, detail.id, detail.attempt.id), { ...detail.attempt.answers });
  try {
    localStorage.setItem(draftKey(state.courseId, detail.id, detail.attempt.id), JSON.stringify(detail.attempt.answers));
  } catch {}
  $("#exercise-save-state").textContent = "正在保存作答…";
  clearTimeout(exerciseState.timer);
  const course = state.courseId, answers = { ...detail.attempt.answers };
  exerciseState.timer = setTimeout(() => {
    exerciseState.timer = null;
    queueExerciseSave(course, detail, answers);
  }, 400);
});
$("#exercise-result").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (exerciseState.busy) return;
  const detail = exerciseState.detail, course = state.courseId;
  if (detail?.attempt?.status !== "DRAFT") return;
  const answers = { ...detail.attempt.answers }, attemptId = detail.attempt.id;
  await exerciseAction(async () => {
    await flushExerciseDraft();
    const result = await api(`${exerciseURL(course, detail.id)}/attempts/${attemptId}/submit`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ answers }),
    });
    exerciseState.drafts.delete(draftKey(course, detail.id, attemptId));
    try { localStorage.removeItem(draftKey(course, detail.id, attemptId)); } catch {}
    return result;
  }, "正在核对…");
});
$("#exercise-result").addEventListener("change", (event) => {
  if (event.target.id !== "exercise-attempt-history") return;
  flushExerciseDraft();
  exerciseState.attemptId = event.target.value;
  exerciseState.opening++;
  exerciseState.signature = "";
  rememberExercise();
  syncExercises(true);
});
$("#exercise-result").addEventListener("click", async (event) => {
  const addReview = event.target.closest("[data-add-review]");
  if (addReview && typeof addExerciseToReview === "function") addExerciseToReview(addReview);
  const citation = event.target.closest("[data-exercise-citation]");
  if (citation) openExerciseCitation(citation.dataset.exerciseCitation);
  if (event.target.closest("[data-exercise-regenerate]")) generateExercises(true);
  if (event.target.closest("[data-exercise-again]")) {
    const course = state.courseId, id = exerciseState.selected;
    await exerciseAction(() => api(`${exerciseURL(course, id)}/attempts`, { method: "POST" }), "准备作答…");
  }
});
window.addEventListener("beforeunload", () => {
  if (state.libraryInvalid) return;
  const detail = exerciseState.detail, course = exerciseState.courseId;
  const cached = pendingDraft(course, detail);
  if (cached) {
    // Keep the browser copy until a later acknowledged save, even if keepalive fails.
    fetch(`${exerciseURL(course, detail.id)}/attempts/${detail.attempt.id}`, {
      method: "PUT", headers: { "Content-Type": "application/json", "X-Library-Generation": state.libraryGeneration || "" },
      body: JSON.stringify({ answers: cached }), keepalive: true,
    }).catch(() => {});
  }
});
