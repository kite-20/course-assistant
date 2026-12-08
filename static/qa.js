const qaState = {
  courseId: null, selected: null, detail: null, items: [], version: 0,
  loading: false, sending: false, opening: 0, signature: "", modelChecked: false,
};
const qaLabels = {
  QUEUED: "等待回答", RETRIEVING: "检索中", ANSWERING: "回答中",
  COMPLETE: "完成", INSUFFICIENT: "依据不足", FAILED: "失败",
};
const qaActive = (status) => ["QUEUED", "RETRIEVING", "ANSWERING"].includes(status);

function resetQA() {
  qaState.version++;
  qaState.opening++;
  Object.assign(qaState, { courseId: state.courseId, selected: null, detail: null,
    items: [], loading: false, sending: false, signature: "" });
  $("#qa-question").value = "";
  $("#qa-input-count").textContent = "0 / 300";
  $("#qa-network-error").hidden = true;
  $("#qa-form-error").hidden = true;
  $("#qa-reload").hidden = true;
  $("#qa-submit").disabled = !state.courseId;
  $("#qa-history").disabled = false;
  $("#qa-history").innerHTML = '<option value="">还没有问答</option>';
  $("#qa-result").innerHTML = '<p class="qa-empty">还没有问答</p>';
}

function saveQuestionSelection() {
  try { localStorage.setItem(`zhiye-qa-${state.courseId}`, qaState.selected || ""); } catch {}
}

function renderQA() {
  const job = qaState.detail;
  const signature = JSON.stringify(job);
  if (signature === qaState.signature) return;
  qaState.signature = signature;
  $("#qa-submit").disabled = !state.courseId || qaState.sending || qaActive(job?.status);
  if (!job) {
    $("#qa-result").innerHTML = '<p class="qa-empty">还没有问答</p>';
    return;
  }
  const active = qaActive(job.status);
  const coverage = job.coverage || {};
  const diagnostics = job.diagnostics || {};
  const outcomeLabels = {
    retrieval_miss: "没有找到相关材料",
    evidence_gap: "相关材料缺少所问信息",
    model_abstained: "找到候选材料，模型判断依据不足",
    answer_scope_insufficient: "材料已找到，但无法可靠作答",
    model_service_error: "本机模型服务故障",
    model_format_error: "模型返回格式异常",
    answer_validation_error: "回答未通过原文核对",
    source_changed: "回答所用资料已变化",
    retrieval_error: "材料检索未完成",
    storage_error: "资料读取失败",
    interrupted: "问答已中断",
    unexpected_error: "问答意外失败",
    extractive_answer: "原文摘录回答",
  };
  const notes = [];
  if (coverage.not_started) notes.push(`${coverage.not_started} 份资料尚未提取，未参与回答`);
  if (coverage.processing) notes.push(`${coverage.processing} 份资料正在处理，未参与回答`);
  if (coverage.failed) notes.push(`${coverage.failed} 份资料存在处理失败，回答范围可能不完整`);
  if (coverage.no_text) notes.push(`${coverage.no_text} 份资料没有可提取文字，未参与回答`);
  else if (coverage.empty_pages) notes.push(`${coverage.empty_pages} 页没有文字，未参与回答`);
  if (diagnostics.oversized_passages) notes.push(`${diagnostics.oversized_passages} 段文字过长，未参与回答，范围可能不完整`);
  const sourceMap = new Map(job.sources.map((source) => [source.source_id, source]));
  $("#qa-result").innerHTML = `
    <div class="qa-result-heading"><h3>${escapeHTML(job.question)}</h3><span class="qa-status">${active ? '<span class="spinner"></span>' : ""}${escapeHTML(qaLabels[job.status])}</span></div>
    ${job.stale ? '<p class="qa-notice" role="status">资料提取批次、文字或原文件状态已变化。这是旧回答，请重新核对原文，或点击重新提问。</p>' : ""}
    ${diagnostics.outcome ? `<p class="qa-outcome">${escapeHTML(outcomeLabels[diagnostics.outcome] || "问答已结束")}</p>` : ""}
    ${notes.length ? `<div class="qa-coverage">${notes.map(escapeHTML).join("；")}<button class="text-button" data-qa-files>查看文件与处理状态</button></div>` : ""}
    ${job.message ? `<p class="qa-notice ${job.status === "FAILED" ? "error" : ""}">${escapeHTML(job.message)}</p>` : ""}
    ${active ? `<p class="qa-empty">${job.status === "QUEUED" ? "等待本机模型空闲…" : job.status === "RETRIEVING" ? "正在当前课程中查找原文…" : "本机模型正在根据原文组织回答…"}</p>` : ""}
    ${job.claims.map((claim) => {
      const source = sourceMap.get(claim.source_id);
      if (!source) return "";
      return `<div class="qa-claim"><p>${escapeHTML(claim.text)}</p>
        ${source.context ? `<small class="qa-source-context">${escapeHTML(source.context)}</small>` : ""}
        <button class="qa-citation" data-citation="${source.source_id}" title="打开原文对照"><i data-lucide="file-text"></i><span>${escapeHTML(source.filename)} · PDF 物理页 ${source.page_number}</span><i data-lucide="arrow-up-right"></i></button>
        ${diagnostics.outcome === "extractive_answer" && claim.text === claim.quote ? "" : `<blockquote class="qa-quote">${escapeHTML(claim.quote)}</blockquote>`}</div>`;
    }).join("")}
    ${!active && job.status !== "COMPLETE" && job.sources.length ? `
      <details class="qa-evidence"><summary>候选原文 · ${job.sources.length} 段 · 待核对</summary>
      ${job.sources.map((source) => `<div class="qa-evidence-item">
        ${source.context ? `<small class="qa-source-context">${escapeHTML(source.context)}</small>` : ""}
        <button class="qa-source-link" data-citation="${source.source_id}" title="打开候选原文对照"><i data-lucide="file-text"></i><span>${escapeHTML(source.filename)} · PDF 物理页 ${source.page_number}</span><i data-lucide="arrow-up-right"></i></button>
        <blockquote class="qa-quote">${escapeHTML(source.text)}</blockquote>
      </div>`).join("")}</details>` : ""}
    <div class="qa-result-footer"><small>${escapeHTML(job.model)} · ${escapeHTML(new Date(job.created_at).toLocaleString("zh-CN"))}</small>
    ${active ? "" : `<button class="button secondary compact" data-qa-retry><i data-lucide="rotate-ccw"></i>${job.status === "FAILED" ? "重试" : "重新提问"}</button>`}</div>`;
  icons();
}

async function syncQA(force = false) {
  if (state.libraryView !== "qa" || !state.courseId || !state.rendered) return;
  if (qaState.courseId !== state.courseId) {
    resetQA();
    try { qaState.selected = localStorage.getItem(`zhiye-qa-${state.courseId}`) || null; } catch {}
  }
  if (qaState.sending) return;
  if (qaState.loading && !force) return;
  const version = ++qaState.version;
  const courseId = state.courseId;
  qaState.loading = true;
  try {
    const result = await api(`/api/courses/${courseId}/questions`);
    if (version !== qaState.version || courseId !== state.courseId) return;
    qaState.items = result.items;
    if (!result.items.some((job) => job.id === qaState.selected)) qaState.selected = result.items[0]?.id || null;
    const options = result.items.length
      ? result.items.map((job) => `<option value="${job.id}">${escapeHTML(qaLabels[job.status])} · ${escapeHTML(job.question)}</option>`).join("")
      : '<option value="">还没有问答</option>';
    if ($("#qa-history").innerHTML !== options) $("#qa-history").innerHTML = options;
    $("#qa-history").value = qaState.selected || "";
    const selected = qaState.selected;
    const detail = selected ? await api(`/api/courses/${courseId}/questions/${selected}`) : null;
    if (version !== qaState.version || courseId !== state.courseId || selected !== qaState.selected) return;
    qaState.detail = detail;
    $("#qa-network-error").hidden = true;
    $("#qa-reload").hidden = true;
    saveQuestionSelection();
    renderQA();
    if (!qaState.modelChecked || force) {
      const config = await api("/api/qa/config");
      if (version !== qaState.version || courseId !== state.courseId) return;
      qaState.modelChecked = true;
      $("#qa-model-error").hidden = config.available;
      $("#qa-model-error").textContent = config.message || "";
    }
  } catch (error) {
    if (version !== qaState.version || courseId !== state.courseId) return;
    $("#qa-network-error").textContent = `${error.message} 尚未确认本次问答状态，请重新连接。`;
    $("#qa-network-error").hidden = false;
    $("#qa-reload").hidden = false;
  } finally {
    if (version === qaState.version) qaState.loading = false;
  }
}

async function submitQA(retry = false) {
  if (!state.courseId || qaState.sending) return;
  const courseId = state.courseId;
  const version = ++qaState.version;
  const selected = qaState.selected;
  const question = $("#qa-question").value.trim();
  if (!retry && (question.length < 2 || question.length > 300)) {
    toast("请输入 2–300 个字符的课程问题。", true);
    return;
  }
  qaState.sending = true;
  $("#qa-form-error").hidden = true;
  qaState.loading = false;
  $("#qa-submit").disabled = true;
  $("#qa-history").disabled = true;
  const retryButton = $("[data-qa-retry]");
  if (retryButton) retryButton.disabled = true;
  try {
    const job = await api(`/api/courses/${courseId}/questions${retry ? `/${selected}/retry` : ""}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      ...(retry ? {} : { body: JSON.stringify({ question }) }),
    });
    if (courseId !== state.courseId || version !== qaState.version) return;
    qaState.selected = job.id;
    qaState.detail = job;
    saveQuestionSelection();
    $("#qa-network-error").hidden = true;
    $("#qa-reload").hidden = true;
    renderQA();
  } catch (error) {
    if (courseId !== state.courseId || version !== qaState.version) return;
    $("#qa-form-error").textContent = `${error.message} 若连接中断，先重新连接查看是否已受理，避免重复提交。`;
    $("#qa-form-error").hidden = false;
    $("#qa-reload").hidden = false;
  } finally {
    if (courseId === state.courseId) {
      qaState.sending = false;
      $("#qa-history").disabled = false;
      qaState.signature = "";
      renderQA();
      syncQA();
    }
  }
}

async function openQACitation(sourceId) {
  const job = qaState.detail;
  const source = job?.sources.find((item) => item.source_id === sourceId);
  if (!source) return;
  const courseId = state.courseId;
  const opening = ++qaState.opening;
  try {
    const page = await api(`/api/documents/${source.document_id}/pages/${source.page_number}/text`);
    if (opening !== qaState.opening || courseId !== state.courseId
      || job.id !== qaState.selected || job.updated_at !== qaState.detail?.updated_at) return;
    const document = state.documents.find((item) => item.id === source.document_id);
    if (!document || document.status !== "READY") throw new Error("资料暂不可预览，请查看文件状态。");
    const changed = page.run_id !== source.run_id || page.page?.text_hash !== source.text_hash || page.page?.status !== "TEXT";
    state.view = "compare";
    state.highlightQuery = changed ? "" : source.text.split("\n").find((line) => line.length >= 6) || "";
    openPreview(document, true, source.page_number);
    if (changed) {
      toast("该引用的资料已重新提取，请对照当前原文重新核对旧回答。", true);
      syncQA(true);
    }
  } catch (error) {
    if (opening === qaState.opening && courseId === state.courseId) toast(error.message, true);
  }
}

$("#qa-form").addEventListener("submit", (event) => { event.preventDefault(); submitQA(); });
$("#qa-question").addEventListener("input", () => { $("#qa-input-count").textContent = `${$("#qa-question").value.length} / 300`; });
$("#qa-history").addEventListener("change", () => { qaState.selected = $("#qa-history").value || null; qaState.opening++; saveQuestionSelection(); syncQA(true); });
$("#qa-reload").addEventListener("click", () => syncQA(true));
$("#qa-result").addEventListener("click", (event) => {
  const citation = event.target.closest("[data-citation]");
  if (citation) openQACitation(Number(citation.dataset.citation));
  if (event.target.closest("[data-qa-retry]")) submitQA(true);
  if (event.target.closest("[data-qa-files]")) setLibraryView("files");
});
