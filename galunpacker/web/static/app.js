const state = {
  lastResult: null,
  activeTab: "overview",
  dialogueJsonPath: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let val = bytes;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

async function loadEngines() {
  const res = await fetch("/api/engines");
  const data = await res.json();
  $("#engineCount").textContent = data.engines.length;

  const badges = [];
  badges.push(`<span class="badge ok">内置引擎 ${data.engines.filter(e => e.available).length} 个</span>`);
  badges.push(
    data.bridge.garbro_available
      ? `<span class="badge ok">GARbro 桥接已就绪</span>`
      : `<span class="badge muted">GARbro 未配置(可选)</span>`
  );
  badges.push(
    data.bridge.ffmpeg_available
      ? `<span class="badge ok">FFmpeg 已就绪</span>`
      : `<span class="badge muted">FFmpeg 未检测到</span>`
  );
  $("#bridgeBadges").innerHTML = badges.join("");

  $("#engineList").innerHTML = data.engines
    .map(
      (e) => `
      <div class="engine-item">
        <div class="ename">${e.name} ${e.available ? "✅" : "⚠️"}</div>
        <div class="edesc">${e.description}${e.note ? ` (${e.note})` : ""}</div>
      </div>`
    )
    .join("");
}

function getSelectedCategories() {
  return Array.from($$("#categoryPills input:checked")).map((i) => i.value);
}

// Category pills visual toggle
$$("#categoryPills .pill").forEach((pill) => {
  pill.addEventListener("change", () => {
    const chk = pill.querySelector("input");
    pill.classList.toggle("active", chk.checked);
  });
});

// Drag & Drop upload
const dropzone = $("#dropzone");
const fileInput = $("#fileInput");

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("dragover");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", async (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  if (e.dataTransfer.files.length) {
    await uploadArchiveFile(e.dataTransfer.files[0]);
  }
});
fileInput.addEventListener("change", async () => {
  if (fileInput.files.length) {
    await uploadArchiveFile(fileInput.files[0]);
  }
});

async function uploadArchiveFile(file) {
  const fd = new FormData();
  fd.append("file", file);
  $("#progressBox").classList.remove("hidden");
  $("#progressMsg").textContent = `正在上传并扫描 ${file.name}...`;
  $("#progressFill").style.width = "35%";

  const res = await fetch("/api/upload", { method: "POST", body: fd });
  const data = await res.json();
  $("#targetPath").value = data.uploaded_path;
  $("#outputDir").value = data.default_output;
  $("#progressBox").classList.add("hidden");
  renderScanOverview(data.scan);
}

// Scan local path
$("#scanBtn").addEventListener("click", async () => {
  const target_path = $("#targetPath").value.trim();
  if (!target_path) return alert("请输入游戏目录或封包文件路径");
  const res = await fetch("/api/scan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_path, allow_carver: $("#optCarver").checked }),
  });
  const scan = await res.json();
  renderScanOverview(scan);
});

function renderScanOverview(scan) {
  $("#overviewEmpty").classList.add("hidden");
  const box = $("#overviewContent");
  box.classList.remove("hidden");

  const warningsHtml = (scan.warnings || [])
    .map((w) => `<div class="badge" style="color:#fbbf24;margin-bottom:8px;">⚠ ${w}</div>`)
    .join("");

  const previewRows = (scan.entries_preview || [])
    .slice(0, 60)
    .map(
      (e) => `
      <tr>
        <td>${e.name}</td>
        <td>${e.category_zh}</td>
        <td>${e.archive}</td>
        <td>${formatBytes(e.size)}</td>
      </tr>`
    )
    .join("");

  box.innerHTML = `
    ${warningsHtml}
    <div class="stats-row">
      <div class="stat-card"><div class="stat-label">识别引擎</div><div class="stat-val" style="font-size:15px;">${scan.detected_engines.join(" / ") || "未识别"}</div></div>
      <div class="stat-card"><div class="stat-label">封包/资源源</div><div class="stat-val">${scan.archive_files.length}</div></div>
      <div class="stat-card"><div class="stat-label">资源总条目</div><div class="stat-val">${scan.total_entries}</div></div>
      <div class="stat-card"><div class="stat-label">预计总大小</div><div class="stat-val">${formatBytes(scan.total_size)}</div></div>
    </div>
    <h3 style="font-size:14px;margin-bottom:10px;color:#cbd5ff;">内部资源预览（前 60 条）</h3>
    <table class="preview-table">
      <thead><tr><th>文件名</th><th>预测分类</th><th>来源封包</th><th>大小</th></tr></thead>
      <tbody>${previewRows || '<tr><td colspan="4" class="muted">未发现可预览条目</td></tr>'}</tbody>
    </table>
  `;
  switchTab("overview");
}

// Start extraction
$("#extractBtn").addEventListener("click", async () => {
  const target_path = $("#targetPath").value.trim();
  const output_dir = $("#outputDir").value.trim() || "./extracted_output";
  if (!target_path) return alert("请先选择封包或输入游戏路径");

  const btn = $("#extractBtn");
  btn.disabled = true;
  $("#progressBox").classList.remove("hidden");
  $("#progressMsg").textContent = "正在提交解包任务...";
  $("#progressPct").textContent = "0%";
  $("#progressFill").style.width = "5%";

  const payload = {
    target_path,
    output_dir,
    categories: getSelectedCategories(),
    convert_images: $("#optConvertImg").checked,
    parse_scripts: $("#optParseScript").checked,
    transcode_video: $("#optTranscode").checked,
    organize_by_category: $("#optOrganize").checked,
    use_external_bridge: $("#optBridge").checked,
    use_carver_fallback: $("#optCarver").checked,
  };

  const res = await fetch("/api/extract", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const { job_id } = await res.json();
  pollJob(job_id);
});

async function pollJob(jobId) {
  const timer = setInterval(async () => {
    const res = await fetch(`/api/jobs/${jobId}`);
    const job = await res.json();
    const prog = job.progress || {};
    const pct = prog.total ? Math.round((prog.current / prog.total) * 100) : 0;

    $("#progressMsg").textContent = prog.message || "解包中...";
    $("#progressPct").textContent = `${pct}%`;
    $("#progressFill").style.width = `${Math.max(pct, 5)}%`;
    $("#progressFile").textContent = prog.current_file || "";

    if (job.status === "done") {
      clearInterval(timer);
      $("#extractBtn").disabled = false;
      $("#progressFill").style.width = "100%";
      $("#progressPct").textContent = "100%";
      state.lastResult = job.result;
      state.dialogueJsonPath = job.result.script_export_json;
      updateAfterExtract(job.result);
    } else if (job.status === "error") {
      clearInterval(timer);
      $("#extractBtn").disabled = false;
      alert(`解包出错: ${job.error}`);
    }
  }, 300);
}

function updateAfterExtract(result) {
  const counts = result.category_counts || {};
  ["cg", "sprite", "bg", "video", "audio", "script"].forEach((k) => {
    const el = $(`#cnt-${k}`);
    if (el) el.textContent = counts[k] || 0;
  });

  $("#overviewEmpty").classList.add("hidden");
  const box = $("#overviewContent");
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="stats-row">
      <div class="stat-card"><div class="stat-label">提取总资源</div><div class="stat-val">${result.total_assets}</div></div>
      <div class="stat-card"><div class="stat-label">CG / 立绘 / 背景</div><div class="stat-val">${(counts.cg || 0) + (counts.sprite || 0) + (counts.bg || 0)}</div></div>
      <div class="stat-card"><div class="stat-label">剧情对话条数</div><div class="stat-val">${result.total_dialogue_lines}</div></div>
      <div class="stat-card"><div class="stat-label">解包耗时</div><div class="stat-val">${result.elapsed_seconds}s</div></div>
    </div>
    <p style="font-size:13px;margin-bottom:10px;">输出目录：<code>${result.output_dir}</code></p>
    <p style="font-size:12px;color:var(--muted);margin-bottom:14px;">使用引擎：${(result.engines_used || []).join(" / ")}</p>
    ${result.errors.length ? `<div style="color:#f87171;font-size:12px;">警告/错误：${result.errors.slice(0, 5).join("；")}</div>` : ""}
  `;

  if (state.dialogueJsonPath) {
    loadDialogues("");
  }
  switchTab("overview");
}

function switchTab(tab) {
  state.activeTab = tab;
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));

  $("#tab-overview").classList.toggle("hidden", tab !== "overview");
  $("#tab-gallery").classList.toggle("hidden", !["cg", "sprite", "bg"].includes(tab));
  $("#tab-media").classList.toggle("hidden", !["video", "audio"].includes(tab));
  $("#tab-script").classList.toggle("hidden", tab !== "script");

  if (!state.lastResult) return;

  if (["cg", "sprite", "bg"].includes(tab)) {
    renderGallery(tab);
  } else if (["video", "audio"].includes(tab)) {
    renderMedia(tab);
  }
}

$$(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

function renderGallery(category) {
  const assets = (state.lastResult?.assets || []).filter((a) => a.category === category);
  const grid = $("#galleryGrid");
  if (!assets.length) {
    grid.innerHTML = `<div class="muted" style="padding:40px;">当前分类暂无提取资源。</div>`;
    return;
  }
  grid.innerHTML = assets
    .map((a) => {
      const url = `/api/asset?path=${encodeURIComponent(a.output_path)}`;
      const dims = a.width && a.height ? `${a.width}×${a.height}` : formatBytes(a.size);
      return `
        <div class="gallery-card" data-url="${url}" data-name="${a.original_name}">
          <div class="thumb-wrap"><img src="${url}" loading="lazy" alt="${a.original_name}" /></div>
          <div class="gallery-meta">
            <div class="gallery-name" title="${a.original_name}">${a.original_name}</div>
            <div class="gallery-sub">${dims}${a.converted_from ? ` · ${a.converted_from}→PNG` : ""}</div>
          </div>
        </div>`;
    })
    .join("");

  grid.querySelectorAll(".gallery-card").forEach((card) => {
    card.addEventListener("click", () => {
      $("#lightboxImg").src = card.dataset.url;
      $("#lightboxCaption").textContent = card.dataset.name;
      $("#lightbox").classList.remove("hidden");
    });
  });
}

function renderMedia(category) {
  const assets = (state.lastResult?.assets || []).filter((a) => a.category === category);
  const list = $("#mediaList");
  if (!assets.length) {
    list.innerHTML = `<div class="muted" style="padding:40px;">当前分类暂无音视频资源。</div>`;
    return;
  }
  list.innerHTML = assets
    .map((a) => {
      const url = `/api/asset?path=${encodeURIComponent(a.output_path)}`;
      const player =
        category === "video"
          ? `<video controls preload="metadata" src="${url}"></video>`
          : `<audio controls preload="none" src="${url}"></audio>`;
      return `
        <div class="media-card">
          <h4>${a.original_name} <span class="muted" style="font-weight:400;">(${formatBytes(a.size)})</span></h4>
          ${player}
        </div>`;
    })
    .join("");
}

async function loadDialogues(q) {
  if (!state.dialogueJsonPath) {
    $("#dialogueList").innerHTML = `<div class="muted" style="padding:30px;">尚未解析到剧情对话文本。</div>`;
    return;
  }
  const res = await fetch(`/api/dialogues?json_path=${encodeURIComponent(state.dialogueJsonPath)}&q=${encodeURIComponent(q)}`);
  const data = await res.json();
  $("#dialogueStats").textContent = `共 ${data.total} 条对话`;
  $("#dialogueList").innerHTML = data.items
    .map(
      (d) => `
      <div class="dialogue-row">
        <div>${d.speaker ? `<span class="speaker-tag">${d.speaker}</span>` : ""}${d.text}</div>
        <div class="dialogue-src">${d.source_file}${d.line_number ? ` : L${d.line_number}` : ""}</div>
      </div>`
    )
    .join("");
}

let searchTimer = null;
$("#dialogueSearch").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadDialogues(e.target.value.trim()), 200);
});

$("#lightboxClose").addEventListener("click", () => $("#lightbox").classList.add("hidden"));
$("#lightbox").addEventListener("click", (e) => {
  if (e.target.id === "lightbox") $("#lightbox").classList.add("hidden");
});

loadEngines();
