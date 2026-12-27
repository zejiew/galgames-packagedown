const GALLERY_PAGE_SIZE = 60;
const MEDIA_PAGE_SIZE = 40;
const DIALOGUE_PAGE_SIZE = 200;

const SUBCATEGORY_LABELS = {
  bgm: "BGM",
  voice: "语音",
  se: "音效",
};

const state = {
  lastResult: null,
  activeTab: "overview",
  dialogueJsonPath: null,
  dialogueTxtPath: null,
  activeJobId: null,
  pollTimer: null,
  galleryItems: [],
  galleryRendered: 0,
  galleryQuery: "",
  mediaItems: [],
  mediaRendered: 0,
  audioSubfilter: "all",
  dialogueQuery: "",
  dialogueOffset: 0,
  dialogueTotal: 0,
  lightboxIndex: -1,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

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

async function fetchJson(url, options) {
  const res = await fetch(url, options);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body && body.detail) detail = body.detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

async function loadEngines() {
  try {
    const data = await fetchJson("/api/engines");
    $("#engineCount").textContent = data.engines.length;

    const badges = [];
    badges.push(`<span class="badge ok">内置引擎 ${data.engines.filter((e) => e.available).length} 个</span>`);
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
          <div class="ename">${escapeHtml(e.name)} ${e.available ? "✅" : "⚠️"}</div>
          <div class="edesc">${escapeHtml(e.description)}${e.note ? ` (${escapeHtml(e.note)})` : ""}</div>
        </div>`
      )
      .join("");
  } catch (err) {
    $("#bridgeBadges").innerHTML = `<span class="badge muted">加载引擎失败: ${escapeHtml(err.message)}</span>`;
  }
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
  $("#progressPct").textContent = "35%";
  $("#progressFill").style.width = "35%";

  try {
    const data = await fetchJson("/api/upload", { method: "POST", body: fd });
    $("#targetPath").value = data.uploaded_path;
    $("#outputDir").value = data.default_output;
    $("#progressBox").classList.add("hidden");
    renderScanOverview(data.scan);
  } catch (err) {
    $("#progressBox").classList.add("hidden");
    alert(`上传扫描失败: ${err.message}`);
  }
}

// Scan local path
$("#scanBtn").addEventListener("click", async () => {
  const target_path = $("#targetPath").value.trim();
  if (!target_path) return alert("请输入游戏目录或封包文件路径");
  const btn = $("#scanBtn");
  btn.disabled = true;
  try {
    const scan = await fetchJson("/api/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_path, allow_carver: $("#optCarver").checked }),
    });
    renderScanOverview(scan);
  } catch (err) {
    alert(`扫描失败: ${err.message}`);
  } finally {
    btn.disabled = false;
  }
});

function renderScanOverview(scan) {
  $("#overviewEmpty").classList.add("hidden");
  const box = $("#overviewContent");
  box.classList.remove("hidden");

  const warningsHtml = (scan.warnings || [])
    .map((w) => `<div class="badge" style="color:#fbbf24;margin-bottom:8px;">⚠ ${escapeHtml(w)}</div>`)
    .join("");

  const previewRows = (scan.entries_preview || [])
    .slice(0, 60)
    .map(
      (e) => `
      <tr>
        <td>${escapeHtml(e.name)}</td>
        <td>${escapeHtml(e.category_zh)}</td>
        <td>${escapeHtml(e.archive)}</td>
        <td>${formatBytes(e.size)}</td>
      </tr>`
    )
    .join("");

  const enginesText = (scan.detected_engines || []).map(escapeHtml).join(" / ") || "未识别";
  box.innerHTML = `
    ${warningsHtml}
    <div class="stats-row">
      <div class="stat-card"><div class="stat-label">识别引擎</div><div class="stat-val" style="font-size:15px;">${enginesText}</div></div>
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

function setExtractingUi(running) {
  $("#extractBtn").disabled = running;
  $("#cancelBtn").classList.toggle("hidden", !running);
  $("#cancelBtn").disabled = false;
}

// Start extraction
$("#extractBtn").addEventListener("click", async () => {
  const target_path = $("#targetPath").value.trim();
  const output_dir = $("#outputDir").value.trim() || "./extracted_output";
  if (!target_path) return alert("请先选择封包或输入游戏路径");

  setExtractingUi(true);
  $("#progressBox").classList.remove("hidden");
  $("#progressMsg").textContent = "正在提交解包任务...";
  $("#progressPct").textContent = "0%";
  $("#progressFill").style.width = "5%";
  $("#progressFile").textContent = "";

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

  try {
    const { job_id } = await fetchJson("/api/extract", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.activeJobId = job_id;
    pollJob(job_id);
  } catch (err) {
    setExtractingUi(false);
    $("#progressBox").classList.add("hidden");
    alert(`启动解包失败: ${err.message}`);
  }
});

// Cancel running extraction
$("#cancelBtn").addEventListener("click", async () => {
  if (!state.activeJobId) return;
  $("#cancelBtn").disabled = true;
  $("#progressMsg").textContent = "正在取消解包任务...";
  try {
    await fetchJson(`/api/jobs/${state.activeJobId}/cancel`, { method: "POST" });
  } catch (_) {}
});

function pollJob(jobId) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  let failures = 0;

  state.pollTimer = setInterval(async () => {
    try {
      const job = await fetchJson(`/api/jobs/${jobId}`);
      failures = 0;
      const prog = job.progress || {};
      const pct = prog.total ? Math.round((prog.current / prog.total) * 100) : 0;

      $("#progressMsg").textContent = prog.message || "解包中...";
      $("#progressPct").textContent = `${pct}%`;
      $("#progressFill").style.width = `${Math.max(pct, 5)}%`;
      $("#progressFile").textContent = prog.current_file || "";

      if (job.status === "done" || job.status === "cancelled") {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        state.activeJobId = null;
        setExtractingUi(false);
        if (job.status === "done") {
          $("#progressFill").style.width = "100%";
          $("#progressPct").textContent = "100%";
        }
        if (job.result) {
          state.lastResult = job.result;
          state.dialogueJsonPath = job.result.script_export_json;
          state.dialogueTxtPath = job.result.script_export_txt;
          updateAfterExtract(job.result);
        }
      } else if (job.status === "error") {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        state.activeJobId = null;
        setExtractingUi(false);
        alert(`解包出错: ${job.error}`);
      }
    } catch (err) {
      failures += 1;
      if (failures >= 5) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        state.activeJobId = null;
        setExtractingUi(false);
        alert(`获取任务进度失败: ${err.message}`);
      }
    }
  }, 300);
}

function updateAfterExtract(result) {
  const counts = result.category_counts || {};
  ["cg", "sprite", "bg", "video", "audio", "script", "ui", "other"].forEach((k) => {
    const el = $(`#cnt-${k}`);
    if (el) el.textContent = counts[k] || 0;
  });

  $("#overviewEmpty").classList.add("hidden");
  const box = $("#overviewContent");
  box.classList.remove("hidden");
  const cancelBanner = result.cancelled
    ? `<div class="badge" style="color:#fbbf24;margin-bottom:12px;">⚠ 解包已取消，下方仅显示取消前已提取的资源。</div>`
    : "";
  const enginesHtml = (result.engines_used || []).map(escapeHtml).join(" / ");
  const errorsHtml = (result.errors || []).length
    ? `<div style="color:#f87171;font-size:12px;">警告/错误：${result.errors.slice(0, 5).map(escapeHtml).join("；")}</div>`
    : "";

  box.innerHTML = `
    ${cancelBanner}
    <div class="stats-row">
      <div class="stat-card"><div class="stat-label">提取总资源</div><div class="stat-val">${result.total_assets}</div></div>
      <div class="stat-card"><div class="stat-label">CG / 立绘 / 背景</div><div class="stat-val">${(counts.cg || 0) + (counts.sprite || 0) + (counts.bg || 0)}</div></div>
      <div class="stat-card"><div class="stat-label">剧情对话条数</div><div class="stat-val">${result.total_dialogue_lines}</div></div>
      <div class="stat-card"><div class="stat-label">解包耗时</div><div class="stat-val">${result.elapsed_seconds}s</div></div>
    </div>
    <p style="font-size:13px;margin-bottom:10px;">输出目录：<code>${escapeHtml(result.output_dir)}</code></p>
    <p style="font-size:12px;color:var(--muted);margin-bottom:14px;">使用引擎：${enginesHtml}</p>
    ${errorsHtml}
  `;

  // Setup dialogue download links
  const dlBox = $("#dialogueExportActions");
  if (state.dialogueJsonPath && state.dialogueTxtPath) {
    $("#downloadTxtBtn").href = `/api/asset?path=${encodeURIComponent(state.dialogueTxtPath)}`;
    $("#downloadJsonBtn").href = `/api/asset?path=${encodeURIComponent(state.dialogueJsonPath)}`;
    dlBox.classList.remove("hidden");
    loadDialogues("", true);
  } else {
    dlBox.classList.add("hidden");
  }
  switchTab("overview");
}

function switchTab(tab) {
  state.activeTab = tab;
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));

  const isGallery = ["cg", "sprite", "bg", "ui"].includes(tab);
  const isMedia = ["video", "audio"].includes(tab);

  $("#tab-overview").classList.toggle("hidden", tab !== "overview");
  $("#tab-gallery").classList.toggle("hidden", !isGallery);
  $("#tab-media").classList.toggle("hidden", !isMedia);
  $("#tab-script").classList.toggle("hidden", tab !== "script");
  $("#tab-other").classList.toggle("hidden", tab !== "other");

  if (!state.lastResult) return;

  if (isGallery) {
    state.galleryQuery = "";
    $("#gallerySearch").value = "";
    renderGallery(tab, true);
  } else if (isMedia) {
    $("#audioSubfilterBar").classList.toggle("hidden", tab !== "audio");
    renderMedia(tab, true);
  } else if (tab === "other") {
    renderOther();
  }
}

$$(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// ---- Gallery with Thumbnail API + Pagination + Search ----

function renderGallery(category, reset = true) {
  const all = (state.lastResult?.assets || []).filter((a) => a.category === category);
  const q = state.galleryQuery.toLowerCase();
  const filtered = q ? all.filter((a) => (a.original_name || "").toLowerCase().includes(q)) : all;

  const grid = $("#galleryGrid");
  if (reset) {
    state.galleryItems = filtered;
    state.galleryRendered = 0;
    grid.innerHTML = "";
  }

  $("#galleryStats").textContent = q ? `匹配 ${filtered.length} / ${all.length} 张` : `共 ${all.length} 张`;

  if (!state.galleryItems.length) {
    grid.innerHTML = `<div class="muted" style="padding:40px;">当前分类暂无匹配图像资源。</div>`;
    $("#galleryLoadMoreWrap").classList.add("hidden");
    return;
  }

  const start = state.galleryRendered;
  const batch = state.galleryItems.slice(start, start + GALLERY_PAGE_SIZE);
  const html = batch
    .map((a, idxOffset) => {
      const idx = start + idxOffset;
      const thumbUrl = `/api/thumb?path=${encodeURIComponent(a.output_path)}&size=360`;
      const safeName = escapeHtml(a.original_name);
      const dims = a.width && a.height ? `${a.width}×${a.height}` : formatBytes(a.size);
      const conv = a.converted_from ? ` · ${escapeHtml(a.converted_from)}→PNG` : "";
      return `
        <div class="gallery-card" data-idx="${idx}">
          <div class="thumb-wrap"><img src="${escapeHtml(thumbUrl)}" loading="lazy" alt="${safeName}" /></div>
          <div class="gallery-meta">
            <div class="gallery-name" title="${safeName}">${safeName}</div>
            <div class="gallery-sub">${dims}${conv}</div>
          </div>
        </div>`;
    })
    .join("");

  grid.insertAdjacentHTML("beforeend", html);
  state.galleryRendered += batch.length;

  const remaining = state.galleryItems.length - state.galleryRendered;
  const wrap = $("#galleryLoadMoreWrap");
  if (remaining > 0) {
    wrap.classList.remove("hidden");
    $("#galleryLoadMore").textContent = `加载更多图像（剩余 ${remaining} 张）`;
  } else {
    wrap.classList.add("hidden");
  }
}

$("#galleryGrid").addEventListener("click", (e) => {
  const card = e.target.closest(".gallery-card");
  if (!card) return;
  const idx = Number(card.dataset.idx);
  if (!Number.isNaN(idx)) openLightbox(idx);
});

$("#galleryLoadMore").addEventListener("click", () => renderGallery(state.activeTab, false));

let gallerySearchTimer = null;
$("#gallerySearch").addEventListener("input", (e) => {
  clearTimeout(gallerySearchTimer);
  gallerySearchTimer = setTimeout(() => {
    state.galleryQuery = e.target.value.trim();
    renderGallery(state.activeTab, true);
  }, 150);
});

// ---- Lightbox with Prev/Next Navigation & Download ----

function openLightbox(idx) {
  if (idx < 0 || idx >= state.galleryItems.length) return;
  state.lightboxIndex = idx;
  const a = state.galleryItems[idx];
  const fullUrl = `/api/asset?path=${encodeURIComponent(a.output_path)}`;
  const dims = a.width && a.height ? ` (${a.width}×${a.height})` : "";
  $("#lightboxImg").src = fullUrl;
  $("#lightboxCaption").textContent = `[${idx + 1}/${state.galleryItems.length}] ${a.original_name}${dims}`;
  $("#lightboxDownload").href = fullUrl;
  $("#lightboxDownload").setAttribute("download", a.original_name.split("/").pop() || "image.png");
  $("#lightbox").classList.remove("hidden");
}

function stepLightbox(delta) {
  if ($("#lightbox").classList.contains("hidden") || !state.galleryItems.length) return;
  const next = (state.lightboxIndex + delta + state.galleryItems.length) % state.galleryItems.length;
  openLightbox(next);
}

$("#lightboxPrev").addEventListener("click", (e) => {
  e.stopPropagation();
  stepLightbox(-1);
});
$("#lightboxNext").addEventListener("click", (e) => {
  e.stopPropagation();
  stepLightbox(1);
});

// ---- Media Tab with Audio BGM/Voice/SE Sub-filters & Pagination ----

function renderMedia(category, reset = true) {
  let assets = (state.lastResult?.assets || []).filter((a) => a.category === category);
  if (category === "audio" && state.audioSubfilter !== "all") {
    if (state.audioSubfilter === "other") {
      assets = assets.filter((a) => !a.subcategory);
    } else {
      assets = assets.filter((a) => a.subcategory === state.audioSubfilter);
    }
  }

  const list = $("#mediaList");
  if (reset) {
    state.mediaItems = assets;
    state.mediaRendered = 0;
    list.innerHTML = "";
  }

  if (category === "audio") {
    $("#mediaStats").textContent = `共 ${assets.length} 条音频`;
  }

  if (!state.mediaItems.length) {
    list.innerHTML = `<div class="muted" style="padding:40px;">当前分类暂无音视频资源。</div>`;
    $("#mediaLoadMoreWrap").classList.add("hidden");
    return;
  }

  const start = state.mediaRendered;
  const batch = state.mediaItems.slice(start, start + MEDIA_PAGE_SIZE);
  const html = batch
    .map((a) => {
      const url = escapeHtml(`/api/asset?path=${encodeURIComponent(a.output_path)}`);
      const subBadge = a.subcategory
        ? `<span class="sub-badge">${escapeHtml(SUBCATEGORY_LABELS[a.subcategory] || a.subcategory)}</span>`
        : "";
      const player =
        category === "video"
          ? `<video controls preload="metadata" src="${url}"></video>`
          : `<audio controls preload="none" src="${url}"></audio>`;
      return `
        <div class="media-card">
          <h4>${subBadge}${escapeHtml(a.original_name)} <span class="muted" style="font-weight:400;">(${formatBytes(a.size)})</span></h4>
          ${player}
        </div>`;
    })
    .join("");

  list.insertAdjacentHTML("beforeend", html);
  state.mediaRendered += batch.length;

  const remaining = state.mediaItems.length - state.mediaRendered;
  const wrap = $("#mediaLoadMoreWrap");
  if (remaining > 0) {
    wrap.classList.remove("hidden");
    $("#mediaLoadMore").textContent = `加载更多（剩余 ${remaining} 条）`;
  } else {
    wrap.classList.add("hidden");
  }
}

$("#mediaLoadMore").addEventListener("click", () => renderMedia(state.activeTab, false));

$$("#audioSubfilters .subpill").forEach((pill) => {
  pill.addEventListener("click", () => {
    state.audioSubfilter = pill.dataset.sub;
    $$("#audioSubfilters .subpill").forEach((p) => p.classList.toggle("active", p === pill));
    renderMedia("audio", true);
  });
});

// ---- Other Assets Tab ----

function renderOther() {
  const assets = (state.lastResult?.assets || []).filter((a) => a.category === "other");
  const box = $("#otherList");
  if (!assets.length) {
    box.innerHTML = `<div class="muted" style="padding:40px;">当前暂无未归类的其他资源（如需提取请在左侧勾选“其他”）。</div>`;
    return;
  }
  const rows = assets
    .slice(0, 500)
    .map((a) => {
      const url = escapeHtml(`/api/asset?path=${encodeURIComponent(a.output_path)}`);
      const fname = escapeHtml(a.original_name.split("/").pop() || "file.bin");
      return `
        <tr>
          <td>${escapeHtml(a.original_name)}</td>
          <td>${escapeHtml(a.engine_id)}</td>
          <td>${formatBytes(a.size)}</td>
          <td><a class="file-link" href="${url}" download="${fname}">下载</a></td>
        </tr>`;
    })
    .join("");
  box.innerHTML = `
    <p class="muted" style="font-size:12px;margin-bottom:10px;">共 ${assets.length} 个其他资源${assets.length > 500 ? "（仅展示前 500 条）" : ""}</p>
    <table class="preview-table">
      <thead><tr><th>文件名</th><th>引擎</th><th>大小</th><th>操作</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  `;
}

// ---- Script Reader with Pagination & Search ----

async function loadDialogues(q, reset = true) {
  if (!state.dialogueJsonPath) {
    $("#dialogueList").innerHTML = `<div class="muted" style="padding:30px;">尚未解析到剧情对话文本。</div>`;
    $("#dialogueLoadMoreWrap").classList.add("hidden");
    return;
  }
  if (reset) {
    state.dialogueQuery = q;
    state.dialogueOffset = 0;
    $("#dialogueList").innerHTML = "";
  }
  try {
    const data = await fetchJson(
      `/api/dialogues?json_path=${encodeURIComponent(state.dialogueJsonPath)}&q=${encodeURIComponent(state.dialogueQuery)}&offset=${state.dialogueOffset}&limit=${DIALOGUE_PAGE_SIZE}`
    );
    state.dialogueTotal = data.total;
    $("#dialogueStats").textContent = `共 ${data.total} 条对话`;
    const html = data.items
      .map(
        (d) => `
        <div class="dialogue-row">
          <div>${d.speaker ? `<span class="speaker-tag">${escapeHtml(d.speaker)}</span>` : ""}${escapeHtml(d.text)}</div>
          <div class="dialogue-src">${escapeHtml(d.source_file)}${d.line_number ? ` : L${d.line_number}` : ""}</div>
        </div>`
      )
      .join("");
    $("#dialogueList").insertAdjacentHTML("beforeend", html);
    state.dialogueOffset += data.items.length;

    const remaining = state.dialogueTotal - state.dialogueOffset;
    const wrap = $("#dialogueLoadMoreWrap");
    if (remaining > 0) {
      wrap.classList.remove("hidden");
      $("#dialogueLoadMore").textContent = `加载更多台词（剩余 ${remaining} 条）`;
    } else {
      wrap.classList.add("hidden");
    }
  } catch (err) {
    $("#dialogueList").innerHTML = `<div class="muted" style="padding:30px;">加载剧情失败: ${escapeHtml(err.message)}</div>`;
  }
}

$("#dialogueLoadMore").addEventListener("click", () => loadDialogues(state.dialogueQuery, false));

let searchTimer = null;
$("#dialogueSearch").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadDialogues(e.target.value.trim(), true), 200);
});

$("#lightboxClose").addEventListener("click", () => $("#lightbox").classList.add("hidden"));
$("#lightbox").addEventListener("click", (e) => {
  if (e.target.id === "lightbox") $("#lightbox").classList.add("hidden");
});
document.addEventListener("keydown", (e) => {
  if ($("#lightbox").classList.contains("hidden")) return;
  if (e.key === "Escape") $("#lightbox").classList.add("hidden");
  else if (e.key === "ArrowLeft") stepLightbox(-1);
  else if (e.key === "ArrowRight") stepLightbox(1);
});

loadEngines();
