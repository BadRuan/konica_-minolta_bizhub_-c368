// 局域网打印服务单页：上传 → pdf.js 预览（按页面范围过滤）→ 打印设置 → 状态 / 历史。
"use strict";

// ---------- 全局状态 ----------
const state = {
  uploadId: null,      // 上传成功后的 upload_id
  filename: null,      // 原始文件名（提交打印时回传）
  pageCount: 0,        // PDF 总页数（页面范围校验用）
  previewUrl: null,    // 预览 PDF 地址
};

const $ = (id) => document.getElementById(id);

// ---------- 视图切换（状态 + 上传/预览/设置 同页，历史独立） ----------
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => switchTab(tab.dataset.tab));
});

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((t) =>
    t.classList.toggle("active", t.dataset.tab === name)
  );
  // 打印页 = 状态区（上）+ 上传设置 + 预览，三块同时可见
  const onPrint = name === "print";
  $("view-status").classList.toggle("active", onPrint);
  $("view-print").classList.toggle("active", onPrint);
  $("view-preview").classList.toggle("active", onPrint);
  $("view-history").classList.toggle("active", name === "history");
  if (name === "history") loadHistory();
}

// ---------- 上传 ----------
$("upload-btn").addEventListener("click", async () => {
  const file = $("file-input").files[0];
  const msg = $("upload-msg");
  if (!file) {
    msg.className = "msg error";
    msg.textContent = "请先选择文件";
    return;
  }
  const form = new FormData();
  form.append("file", file);
  msg.className = "msg";
  msg.textContent = "上传中…";
  try {
    const resp = await fetch("/api/uploads", { method: "POST", body: form });
    const body = await resp.json();
    if (!resp.ok) throw new Error(body.detail || `上传失败（HTTP ${resp.status}）`);
    state.uploadId = body.upload_id;
    state.filename = body.filename;
    state.pageCount = body.page_count;
    state.previewUrl = body.preview_url;
    msg.className = "msg ok";
    msg.textContent = `上传成功：${body.filename}（${body.page_count} 页）`;
    $("settings-card").hidden = false;
    $("preview-meta").textContent = `共 ${body.page_count} 页`;
    renderPreview();
  } catch (err) {
    msg.className = "msg error";
    msg.textContent = err.message;
  }
});

// ---------- 页面范围（与后端 parse_page_range 同语义） ----------
function parsePageRange(expr, total) {
  const text = (expr || "").trim();
  if (!text) return Array.from({ length: total }, (_, i) => i + 1);
  const pages = new Set();
  for (const part of text.split(",")) {
    const token = part.trim();
    const range = token.match(/^(\d+)-(\d+)$/);
    const open = token.match(/^(\d+)-$/);
    if (range) {
      const [a, b] = [Number(range[1]), Number(range[2])];
      if (a < 1 || b > total || a > b) throw new Error(`页码范围越界：${token}（1-${total}）`);
      for (let i = a; i <= b; i++) pages.add(i);
    } else if (open) {
      // 开区间：`4-` 表示到末页（与后端 parse_page_range 一致）
      const a = Number(open[1]);
      if (a < 1 || a > total) throw new Error(`页码越界：${token}（1-${total}）`);
      for (let i = a; i <= total; i++) pages.add(i);
    } else if (/^\d+$/.test(token)) {
      const n = Number(token);
      if (n < 1 || n > total) throw new Error(`页码越界：${token}（1-${total}）`);
      pages.add(n);
    } else {
      throw new Error(`页面范围格式错误：${token}`);
    }
  }
  return [...pages].sort((a, b) => a - b);
}

// ---------- 预览（pdf.js 按选中页渲染） ----------
let renderSeq = 0; // 竞态保护：丢弃过期的渲染任务

async function renderPreview() {
  const container = $("preview-pages");
  const hint = $("preview-hint");
  container.innerHTML = "";
  if (!state.previewUrl) return;
  if (typeof window.pdfjsLib === "undefined") {
    hint.hidden = false;
    hint.textContent = "pdf.js 未就绪：请先运行 scripts/fetch_pdfjs.sh（或由 Dockerfile 构建时下载）。";
    return;
  }
  let pages;
  try {
    pages = parsePageRange($("page-range").value, state.pageCount);
  } catch (err) {
    hint.hidden = false;
    hint.textContent = err.message;
    return;
  }
  hint.hidden = true;
  const seq = ++renderSeq;
  try {
    const doc = await window.pdfjsLib.getDocument(state.previewUrl).promise;
    if (seq !== renderSeq) return;
    for (const pageNo of pages) {
      if (seq !== renderSeq) return;
      const page = await doc.getPage(pageNo);
      const viewport = page.getViewport({ scale: 1.3 });
      const canvas = document.createElement("canvas");
      canvas.className = "pdf-page";
      canvas.width = viewport.width;
      canvas.height = viewport.height;
      await page.render({ canvasContext: canvas.getContext("2d"), viewport }).promise;
      container.appendChild(canvas);
    }
    hint.hidden = false;
    hint.textContent = `已渲染 ${pages.length} / ${state.pageCount} 页`;
  } catch (err) {
    hint.hidden = false;
    hint.textContent = `预览失败：${err.message}`;
  }
}

$("page-range").addEventListener("input", debounce(renderPreview, 300));

// ---------- 打印 ----------
$("print-btn").addEventListener("click", async () => {
  const msg = $("print-msg");
  if (!state.uploadId) {
    msg.className = "msg error";
    msg.textContent = "请先上传文件";
    return;
  }
  const pageRange = $("page-range").value.trim();
  try {
    parsePageRange(pageRange, state.pageCount); // 前端先校验，避免必败请求
  } catch (err) {
    msg.className = "msg error";
    msg.textContent = err.message;
    return;
  }
  // 缩放比例：10–400 的整数百分比，非法或超范围不发请求
  const scaleRaw = $("scale-percent").value.trim();
  const scalePercent = Number(scaleRaw);
  if (!/^\d+$/.test(scaleRaw) || !Number.isInteger(scalePercent)
      || scalePercent < 10 || scalePercent > 400) {
    msg.className = "msg error";
    msg.textContent = "缩放比例必须是 10–400 的整数百分比";
    return;
  }
  // 份数：1–999 的整数，非法（分数/越界）不发请求；空输入沿用默认 1
  const copiesRaw = $("copies").value.trim();
  const copies = copiesRaw === "" ? 1 : Number(copiesRaw);
  if (!Number.isInteger(copies) || copies < 1 || copies > 999) {
    msg.className = "msg error";
    msg.textContent = "份数必须是 1–999 的整数";
    return;
  }
  const payload = {
    upload_id: state.uploadId,
    filename: state.filename,
    copies: copies,
    sides: $("sides").value,
    paper_size: $("paper-size").value,
    page_range: pageRange,
    scale_percent: scalePercent,
  };
  $("print-btn").disabled = true;
  msg.className = "msg";
  msg.textContent = "提交中…（IPP 失败会自动降级 LPR）";
  try {
    const resp = await fetch("/api/prints", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await resp.json();
    if (!resp.ok) throw new Error(body.detail || `提交失败（HTTP ${resp.status}）`);
    if (body.status === "submitted") {
      msg.className = "msg ok";
      msg.textContent = body.detail
        ? `已提交（LPR 兜底）：${state.filename}`
        : `已提交打印：${state.filename}${body.job_id ? `（作业 #${body.job_id}）` : ""}`;
    } else {
      msg.className = "msg error";
      msg.textContent = `打印失败：${body.detail || "未知错误"}`;
    }
  } catch (err) {
    msg.className = "msg error";
    msg.textContent = err.message;
  } finally {
    $("print-btn").disabled = false;
  }
});

// ---------- 打印机状态（全部中文化） ----------
const STATE_TEXT = { idle: "空闲（就绪）", processing: "打印中", stopped: "已停止", unknown: "未知" };
// state_reasons 常见值中文映射；未识别的值原样展示（不丢弃）
const REASON_TEXT = {
  "other-report": "其他报告",
  "toner-low-sufficient": "墨粉不足",
  "media-empty": "缺纸",
  "media-jam": "卡纸",
  none: "无",
};
// 历史「状态」列中文化（submitted/failed 是后端仅有的两种取值，未知值原样兜底）
const STATUS_TEXT = { submitted: "已提交", failed: "失败" };
// 无信息占位原因：常态下打印机也会上报，与状态本身重复，合并展示时过滤
const NO_INFO_REASONS = new Set(["none", "other-report"]);

// checked_at（ISO 8601）→ 本地 "YYYY-MM-DD HH:MM:SS"；无法解析时原样展示
function formatCheckedAt(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

async function loadStatus() {
  const body = $("status-body");
  body.innerHTML = '<p class="hint">查询中…</p>';
  try {
    const resp = await fetch("/api/printer/status");
    const data = await resp.json();
    if (!data.online) {
      body.innerHTML = `<p><span class="dot offline"></span><strong>${escapeHtml(
        data.name || "打印机"
      )}</strong> · 离线/不可达</p><p class="hint">错误：${escapeHtml(data.error || "-")}</p>`;
      return;
    }
    // 有信息的原因合并进状态行（只看一处、但不丢信息）；无信息占位不与状态重复展示
    const reasonText = (data.state_reasons || [])
      .filter((r) => !NO_INFO_REASONS.has(r))
      .map((r) => REASON_TEXT[r] || r)
      .join("、");
    const reasonSuffix = reasonText ? `（原因：${escapeHtml(reasonText)}）` : "";
    body.innerHTML = `
      <p><span class="dot online"></span><strong>${escapeHtml(data.name)}</strong>
         · <span class="state">${escapeHtml(STATE_TEXT[data.state] || data.state)}${reasonSuffix}</span></p>
      <ul class="kv">
        <li class="kv-split"><span>状态检查时间：${escapeHtml(formatCheckedAt(data.checked_at))}</span></li>
      </ul>`;
  } catch (err) {
    body.innerHTML = `<p class="msg error">状态查询失败：${escapeHtml(err.message)}</p>`;
  }
}
$("status-refresh").addEventListener("click", loadStatus);
loadStatus(); // 状态区与打印同页，页面加载即查询

// ---------- 历史 ----------
async function loadHistory() {
  const rows = $("history-rows");
  try {
    const resp = await fetch("/api/history?limit=50");
    const data = await resp.json();
    if (!data.items.length) {
      rows.innerHTML = '<tr><td colspan="9" class="empty-cell">暂无记录</td></tr>';
      return;
    }
    rows.innerHTML = data.items
      .map(
        (item, index) => `<tr>
          <td>${index + 1}</td>
          <td title="${escapeHtml(item.error || "")}">${escapeHtml(item.filename)}</td>
          <td>${escapeHtml(item.client_ip)}</td>
          <td>${item.copies}</td>
          <td>${escapeHtml(item.duplex)}</td>
          <td>${escapeHtml(item.paper_size)}</td>
          <td>${escapeHtml(item.page_range || "全部")}</td>
          <td>${escapeHtml(formatCheckedAt(item.submitted_at))}</td>
          <td><span class="status ${item.status}">${escapeHtml(STATUS_TEXT[item.status] || item.status)}</span>${
            item.error ? ` <span title="${escapeHtml(item.error)}">⚠</span>` : ""
          }</td>
        </tr>`
      )
      .join("");
  } catch (err) {
    rows.innerHTML = `<tr><td colspan="9" class="msg error">${escapeHtml(err.message)}</td></tr>`;
  }
}
$("history-refresh").addEventListener("click", loadHistory);

// ---------- 工具 ----------
function escapeHtml(text) {
  return String(text).replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]
  );
}

function debounce(fn, wait) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}
