const retrievalState = { version: 0, result: null, courseId: null, abort: null };

function resetRetrieval() {
  retrievalState.version++;
  retrievalState.abort?.abort();
  Object.assign(retrievalState, { result: null, courseId: state.courseId, abort: null });
  $("#retrieval-results").replaceChildren();
  $("#retrieval-summary").textContent = "";
  $("#retrieval-error").hidden = true;
  $("#retrieval-submit").disabled = !state.courseId;
  $("#retrieval-question").value = "";
}

$("#retrieval-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.courseId) return;
  retrievalState.abort?.abort();
  const abort = new AbortController();
  const version = ++retrievalState.version;
  const courseId = state.courseId;
  retrievalState.abort = abort;
  $("#retrieval-submit").disabled = true;
  $("#retrieval-error").hidden = true;
  $("#retrieval-results").replaceChildren();
  $("#retrieval-summary").textContent = "正在检索…";
  try {
    const result = await api(`/api/rag/courses/${courseId}/search`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      signal: abort.signal,
      body: JSON.stringify({
        question: $("#retrieval-question").value.trim(),
        mode: $("#retrieval-mode").value, top_k: Number($("#retrieval-k").value),
      }),
    });
    if (version !== retrievalState.version || courseId !== state.courseId) return;
    retrievalState.result = result;
    const d = result.diagnostics;
    $("#retrieval-summary").textContent =
      `${result.sources.length} 段证据 · ${d.chunks} 个知识分块 · ${(d.seconds * 1000).toFixed(0)} ms`;
    $("#retrieval-results").innerHTML = result.sources.length
      ? result.sources.map((source, index) => `
        <article class="retrieval-hit">
          <div class="retrieval-hit-heading"><strong>#${index + 1}</strong>
            <button class="qa-source-link" data-retrieval-source="${index}" title="打开原文">
              <i data-lucide="file-text"></i><span>${escapeHTML(source.filename)} · 物理页 ${source.page_number}</span>
              <i data-lucide="arrow-up-right"></i>
            </button>
          </div>
          ${source.context ? `<p class="qa-source-context">${escapeHTML(source.context)}</p>` : ""}
          <blockquote class="qa-quote">${escapeHTML(source.text)}</blockquote>
          <details class="retrieval-details"><summary>检索明细</summary>
            <dl><dt>向量排名</dt><dd>${source.ranking.dense_rank ?? "未召回"}</dd>
              <dt>BM25 排名</dt><dd>${source.ranking.bm25_rank ?? "未召回"}</dd>
              <dt>向量相似度</dt><dd>${source.dense_score.toFixed(4)}</dd>
              <dt>排序分值</dt><dd>${source.score.toFixed(4)}</dd></dl>
          </details>
        </article>`).join("")
      : '<p class="qa-empty">当前课程没有可检索的证据。</p>';
    icons();
  } catch (error) {
    if (error.name === "AbortError" || version !== retrievalState.version) return;
    $("#retrieval-summary").textContent = "";
    $("#retrieval-error").textContent = error.message;
    $("#retrieval-error").hidden = false;
  } finally {
    if (version === retrievalState.version) $("#retrieval-submit").disabled = !state.courseId;
  }
});

$("#retrieval-results").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-retrieval-source]");
  if (!button) return;
  const version = retrievalState.version;
  const courseId = state.courseId;
  const source = retrievalState.result?.sources[Number(button.dataset.retrievalSource)];
  if (!source) return;
  try {
    const page = await api(`/api/documents/${source.document_id}/pages/${source.page_number}/text`);
    if (version !== retrievalState.version || courseId !== state.courseId) return;
    const document = state.documents.find((item) => item.id === source.document_id);
    if (!document || document.status !== "READY") throw new Error("资料暂不可预览。");
    const changed = page.run_id !== source.run_id || page.page?.text_hash !== source.text_hash;
    state.view = "compare";
    state.highlightQuery = "";
    openPreview(document, true, source.page_number);
    if (changed) toast("资料已重新提取，请重新检索并核对引用。", true);
  } catch (error) {
    if (version === retrievalState.version && courseId === state.courseId) toast(error.message, true);
  }
});
