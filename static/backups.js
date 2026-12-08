const backupState = { busy: false, checked: null, restoreToken: null };
const backupCountNames = {
  courses: "课程", documents: "PDF", document_pages: "提取页",
  qa_jobs: "问答记录", exercise_sets: "题组", exercise_attempts: "原练习作答（含草稿）",
  review_items: "复习登记（含移出）", review_sessions: "复习自测（含草稿）",
  review_answers: "逐题历史作答",
};
function backupSummary(value) {
  return `<p>备份创建于 ${escapeHTML(new Date(value.created_at).toLocaleString("zh-CN"))}</p>
    <dl class="backup-counts">${Object.entries(backupCountNames).map(([key, label]) =>
      `<div><dt>${label}</dt><dd>${value.counts[key] ?? 0}</dd></div>`).join("")}</dl>`;
}
function backupLink(value, label) {
  return `<a class="button secondary compact" href="${escapeHTML(value.download_url)}" download><i data-lucide="download"></i>${label}</a>
    <p class="backup-filename">${escapeHTML(value.filename)} · ${sizeLabel(value.size)}</p>`;
}
function backupControls() {
  const busy = backupState.busy;
  for (const id of ["create-backup", "backup-file", "close-backups", "cancel-restore", "confirm-replacement"]) {
    $(`#${id}`).disabled = busy;
  }
  $("#check-backup").disabled = busy || !$("#backup-file").files.length;
  $("#restore-backup").disabled = busy || !backupState.checked || !$("#confirm-replacement").checked;
  $("#backup-dialog").setAttribute("aria-busy", String(busy));
}
async function backupAction(action, message) {
  if (backupState.busy) return;
  backupState.busy = true;
  $("#backup-error").hidden = true;
  $("#backup-status").textContent = message;
  backupControls();
  const poll = setInterval(async () => {
    try {
      const current = await api("/api/backups/status");
      if (backupState.busy && ["backing_up", "checking", "restoring"].includes(current.phase)) {
        $("#backup-status").textContent = current.message;
      }
    } catch { /* The operation response provides the final error. */ }
  }, 700);
  try { await action(); }
  catch (error) {
    $("#backup-error").textContent = error.message;
    $("#backup-error").hidden = false;
    $("#backup-status").textContent = "操作未确认完成。可重试；恢复请求重试会先确认是否已经完成，不会重复替换。";
  } finally {
    clearInterval(poll);
    backupState.busy = false;
    backupControls();
    icons();
  }
}
$("#open-backups").addEventListener("click", async () => {
  $("#backup-dialog").showModal();
  try {
    // Flush acknowledged drafts before a backup can declare completeness.
    await flushExerciseDraft();
    await flushReviewDraft();
    const current = await api("/api/backups/status");
    $("#backup-directory").textContent = current.backup_directory;
  } catch (error) {
    $("#backup-error").textContent = error.message;
    $("#backup-error").hidden = false;
  }
});
$("#close-backups").addEventListener("click", () => $("#backup-dialog").close());
$("#backup-dialog").addEventListener("cancel", (event) => {
  if (backupState.busy) event.preventDefault();
});
window.addEventListener("beforeunload", (event) => {
  if (backupState.busy) { event.preventDefault(); event.returnValue = ""; }
});
$("#create-backup").addEventListener("click", () => backupAction(async () => {
  await flushExerciseDraft();
  await flushReviewDraft();
  if (pendingDraft(exerciseState.courseId, exerciseState.detail)
      || cachedReviewDraft(reviewState.course, reviewState.session)) {
    throw new Error("仍有草稿尚未确认保存，请先重新连接并保存，再生成完整备份。");
  }
  const result = await api("/api/backups", { method: "POST" });
  $("#backup-export-result").innerHTML = backupSummary(result) + backupLink(result, "下载完整备份");
  $("#backup-export-result").hidden = false;
  $("#backup-status").textContent = "完整备份已生成并保存在本机，可以下载。";
}, "正在生成完整备份…"));
function clearBackupCheck() {
  backupState.checked = null;
  backupState.restoreToken = null;
  $("#backup-check-result").hidden = true;
  $("#backup-confirmation").hidden = true;
  $("#confirm-replacement").checked = false;
  backupControls();
}
$("#backup-file").addEventListener("change", () => {
  clearBackupCheck();
  $("#backup-error").hidden = true;
  $("#backup-status").textContent = "文件已选择，尚未检查，也没有恢复。";
});
$("#check-backup").addEventListener("click", () => backupAction(async () => {
  const file = $("#backup-file").files[0];
  clearBackupCheck();
  if (!file || file.size > 512 * 1024 * 1024) throw new Error("请选择不超过 512 MB 的知页备份。");
  const data = new FormData();
  data.append("file", file);
  const result = await api("/api/backups/check", { method: "POST", body: data });
  backupState.checked = result;
  $("#backup-check-result").innerHTML = backupSummary(result) + "<p>清单、文件摘要、数据库及 PDF 对应检查通过。此检查一小时内有效。</p>";
  $("#backup-check-result").hidden = false;
  $("#backup-confirmation").hidden = false;
  $("#backup-status").textContent = "检查通过。当前资料没有改变，请核对摘要，再决定是否整库替换。";
}, "正在检查备份…"));
$("#confirm-replacement").addEventListener("change", backupControls);
$("#cancel-restore").addEventListener("click", () => backupAction(async () => {
  await api(`/api/backups/checks/${backupState.checked.token}`, { method: "DELETE" });
  clearBackupCheck();
  $("#backup-status").textContent = "已取消恢复，当前资料库没有改变。";
}, "正在取消…"));
$("#restore-backup").addEventListener("click", () => backupAction(async () => {
  const checked = backupState.checked;
  if (!checked || !$("#confirm-replacement").checked) return;
  backupState.restoreToken = checked.token;
  const result = await api(`/api/backups/checks/${checked.token}/restore`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ confirmed: true, generation: checked.generation }),
  });
  invalidateLibrary(result.generation);
  clearBackupCheck();
  $("#backup-confirmation").hidden = true;
  $("#backup-restore-result").hidden = false;
  $("#backup-restore-result").innerHTML = `<p>恢复成功。恢复前的资料已保存为保护备份。</p>
    ${backupLink(result.protection, "下载恢复前的保护备份")}
    <button id="backup-reload" class="button primary"><i data-lucide="refresh-cw"></i>重新加载资料库</button>`;
  $("#backup-reload").onclick = () => location.reload();
  $("#backup-status").textContent = "整库恢复完成。请重新加载，查看恢复后的课程和记录。";
}, "正在保护当前资料并恢复整库…"));
backupControls();
