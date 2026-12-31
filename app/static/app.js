/* InspectTool Offline SPA (Zero external CDN dependencies) */
"use strict";

const TYPE_LABELS = { server: "服务器", storage: "存储设备", switch: "交换机", virtualization: "虚拟化/超融合", other: "其他设备" };
const HEALTH_LABELS = { healthy: "正常", warning: "警告", critical: "严重", unknown: "未知" };
const RUN_LABELS = { success: "成功", partial: "部分失败", failed: "失败", skipped: "跳过" };
const PROTO_LABELS = { api: "REST API", redfish: "Redfish", ipmi: "IPMI", ssh: "SSH" };
const STORAGE_FAMILIES = [
  ["auto", "自动识别（推荐）"],
  ["dell_unity", "Dell Unity / Unity XT (443)"],
  ["dell_powerstore", "Dell PowerStore T (443)"],
  ["dell_sc", "Dell SC / Compellent DSM (3033/443)"],
  ["hds_vsp", "HDS VSP Gxx0 GUM/CM (443/23451)"],
  ["generic", "通用 Swordfish / Redfish (443)"],
];
const DEFAULT_PROTOCOLS_BY_TYPE = {
  server: ["redfish", "ipmi"],
  storage: ["api", "ssh", "redfish"],
  switch: ["ssh"],
  virtualization: ["ssh", "redfish"],
  other: ["ssh", "redfish"],
};
const FORMAT_LABELS = {
  h3c_sds: "H3C HDM (.sds)",
  h3c_cf22000: "H3C CF22000",
  dell_powerstore: "Dell PowerStore",
  h3c_cas: "H3C CAS JSON",
  registration_dl: "设备注册文件",
  generic_log: "通用日志/诊断包",
  portable_result: "离线回传巡检包",
  encrypted_or_binary: "加密/二进制(仅归档)",
  oob_redfish_fallback: "带外 Redfish 快照",
};
const VENDORS = ["通用", "Dell", "HPE", "华为/超聚变", "浪潮", "H3C", "联想", "Cisco", "锐捷", "Brocade", "VMware", "VxRail", "其他"];

const AI_PRESETS = {
  deepseek: { label: "DeepSeek", base_url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  qwen: { label: "通义千问 (DashScope)", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus" },
  zhipu: { label: "智谱 GLM", base_url: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4-plus" },
  ollama: { label: "本地 Ollama (离线)", base_url: "http://127.0.0.1:11434/v1", model: "qwen2.5:14b" },
  openai: { label: "OpenAI", base_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
};

const CHECK_LABELS = { online: "通讯正常", auth_failed: "认证失败", unreachable: "不可达", skipped: "跳过", unknown: "待验证" };
const ROLE_LABELS = { admin: "管理员", operator: "巡检操作员", viewer: "只读访客" };
const PERM_LABELS = {
  can_inspect: "执行巡检 / 验证 / 导入",
  can_manage_devices: "管理客户与设备",
  can_manage_reports: "生成报告 / 手工模版",
  can_delete: "删除数据（危险操作）",
  can_manage_tools: "编辑巡检指令集",
  can_manage_settings: "修改系统设置与模版",
  can_manage_users: "管理用户与权限",
};

const state = {
  view: "dashboard",
  version: "0.5.1",
  author: "lxlwork1028",
  copyright: "© 2026 lxlwork1028. All Rights Reserved.",
  brand: { app_title: "InspectTool", app_subtitle: "机房设备巡检平台", has_logo: false, logo_url: "" },
  keySource: null,
  currentUser: null,
  users: [],
  helpMarkdown: "",
  apiRefMarkdown: "",
  helpTab: "help",
  customers: [],
  currentCustomer: localStorage.getItem("inspecttool_customer") || "",
  devices: [],
  tools: [],
  offlineTools: [],
  reportPresets: [],
  redfishCatalog: [],
  logs: [],
  reports: [],
  showArchivedLogs: false,
  showArchivedReports: false,
  activeStudio: null,
  settings: null,
  ipmiStatus: null,
  templatesInfo: null,
  selectedDeviceIds: new Set(),
  inspectDeviceIds: new Set(),
  selectedLogEntries: new Set(),
  selectedReportBatches: new Set(),
  expandedLogRuns: new Set(),
  deviceFilter: { q: "", type: "", vendor: "", health: "" },
  deviceSort: { key: "", dir: "asc" },
  toolFilter: { q: "", type: "", protocol: "" },
  activeInspectJob: null,
  activeAssetJob: null,
  activeCheckJob: null,
  activeOobJob: null,
  activeSwitchJob: null,
  lastImportResult: null,
  diagTab: "import",
  pollTimer: null,
};

// ---------- Helpers ----------
function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtSize(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(2)} MB`;
}

function toast(msg, type = "ok") {
  const root = document.getElementById("toast-root");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  root.appendChild(el);
  setTimeout(() => { el.remove(); }, 3800);
}

async function api(url, opts = {}) {
  const options = { ...opts };
  if (options.json !== undefined) {
    options.headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    options.body = JSON.stringify(options.json);
    delete options.json;
  }
  const resp = await fetch(url, options);
  if (resp.status === 401 && !url.startsWith("/api/auth/")) {
    state.currentUser = null;
    showAuthOverlay(false);
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!resp.ok) {
    let detail = `请求失败 (HTTP ${resp.status})`;
    try {
      const data = await resp.json();
      if (data && data.detail) detail = data.detail;
    } catch {}
    throw new Error(detail);
  }
  return resp.json();
}

async function downloadFile(url, opts = {}) {
  const options = { ...opts };
  if (options.json !== undefined) {
    options.headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    options.body = JSON.stringify(options.json);
    delete options.json;
  }
  const resp = await fetch(url, options);
  if (!resp.ok) {
    let detail = `下载失败 (HTTP ${resp.status})`;
    try {
      const data = await resp.json();
      if (data.detail) detail = data.detail;
    } catch {}
    throw new Error(detail);
  }
  const cd = resp.headers.get("Content-Disposition") || "";
  let filename = "download";
  const mUtf = cd.match(/filename\*=UTF-8''([^;]+)/i);
  const mAsc = cd.match(/filename="?([^";]+)"?/i);
  if (mUtf) filename = decodeURIComponent(mUtf[1]);
  else if (mAsc) filename = mAsc[1];

  const blob = await resp.blob();
  const a = document.createElement("a");
  const href = URL.createObjectURL(blob);
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(href), 2000);
}

function openModal(title, bodyHtml, footerButtons = [], wide = false) {
  const backdrop = document.getElementById("modal-backdrop");
  const dialog = document.getElementById("modal-dialog");
  dialog.classList.toggle("wide", !!wide);
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").innerHTML = bodyHtml;
  const footer = document.getElementById("modal-footer");
  footer.innerHTML = "";
  for (const btnCfg of footerButtons) {
    const b = document.createElement("button");
    b.className = `btn ${btnCfg.cls || ""}`;
    b.textContent = btnCfg.label;
    b.onclick = async () => {
      if (btnCfg.onClick) {
        await btnCfg.onClick(b);
      } else {
        closeModal();
      }
    };
    footer.appendChild(b);
  }
  backdrop.classList.remove("hidden");
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
}

function confirmDialog({ title = "确认操作", message = "确定继续？", confirmText = "确认删除", danger = true } = {}) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (val) => {
      if (settled) return;
      settled = true;
      closeModal();
      resolve(val);
    };
    openModal(
      title,
      `<div style="font-size:13.5px;line-height:1.65">${esc(message).replace(/\n/g, "<br>")}</div>`,
      [
        { label: "取消", onClick: () => done(false) },
        { label: confirmText, cls: danger ? "btn-danger" : "btn-primary", onClick: () => done(true) },
      ]
    );
    const closeBtn = document.getElementById("modal-close");
    if (closeBtn) closeBtn.onclick = () => { done(false); closeBtn.onclick = closeModal; };
  });
}

function hasPerm(perm) {
  const u = state.currentUser;
  if (!u) return false;
  if (u.role === "admin") return true;
  return !!u[perm];
}

function renderMarkdownSafe(mdText) {
  const lines = String(mdText || "").replace(/\r\n/g, "\n").split("\n");
  const inline = (s) => esc(s)
    .replace(/<br\s*\/?>/gi, "<br>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>");

  // Re-allow only literal <br> markers from our own generated markdown tables
  const inlineTbl = (s) => esc(s)
    .replace(/&lt;br\s*\/?&gt;/gi, "<br>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

  const splitRow = (line) => line.replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map(c => c.replace(/\\\|/g, "|").trim());
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^```/.test(line.trim())) {
      const codeLines = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i++;
      }
      i++;
      out.push(`<pre><code>${esc(codeLines.join("\n"))}</code></pre>`);
      continue;
    }
    if (/^---+$/.test(line.trim())) {
      out.push("<hr />");
      i++;
      continue;
    }
    const hm = line.match(/^(#{1,4})\s+(.*)$/);
    if (hm) {
      const lvl = Math.min(hm[1].length, 3);
      out.push(`<h${lvl}>${inline(hm[2])}</h${lvl}>`);
      i++;
      continue;
    }
    if (/^\|/.test(line.trim()) && i + 1 < lines.length && /^\|[\s:-]+\|/.test(lines[i + 1].trim())) {
      const headers = splitRow(line);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && /^\|/.test(lines[i].trim())) {
        bodyRows.push(splitRow(lines[i]));
        i++;
      }
      out.push(`<table><thead><tr>${headers.map(h => `<th>${inlineTbl(h)}</th>`).join("")}</tr></thead><tbody>${bodyRows.map(r => `<tr>${r.map(c => `<td>${inlineTbl(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
      continue;
    }
    if (/^>\s?/.test(line)) {
      const bq = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) {
        bq.push(lines[i].replace(/^>\s?/, ""));
        i++;
      }
      out.push(`<blockquote>${bq.map(inline).join("<br>")}</blockquote>`);
      continue;
    }
    if (/^[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^[-*]\s+/.test(lines[i])) {
        items.push(`<li>${inline(lines[i].replace(/^[-*]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }
    if (/^\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${inline(lines[i].replace(/^\d+\.\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }
    if (!line.trim()) {
      i++;
      continue;
    }
    out.push(`<p>${inline(line)}</p>`);
    i++;
  }
  return out.join("\n");
}

function enc(s) {
  return encodeURIComponent(s || "");
}

// ---------- Data Loading ----------
async function loadBootstrap() {
  const [setData, custData, toolData, tplData, rfCat] = await Promise.all([
    api("/api/settings"),
    api("/api/customers"),
    api("/api/tools"),
    api("/api/templates/info"),
    api("/api/tools/redfish-catalog").catch(() => ({ commands: [] })),
  ]);
  state.version = setData.version || "0.5.1";
  state.author = setData.author || "lxlwork1028";
  state.copyright = setData.copyright || "© 2026 lxlwork1028. All Rights Reserved.";
  if (setData.brand && typeof applyBrandUI === "function") applyBrandUI(setData.brand);
  state.keySource = setData.key_source || null;
  state.settings = setData.settings;
  state.ipmiStatus = setData.ipmi_status;
  state.customers = custData.customers || [];
  state.tools = toolData.tools || [];
  state.redfishCatalog = rfCat.commands || [];
  state.templatesInfo = tplData;

  document.getElementById("version-badge").textContent = `v${state.version}`;
  const authorEl = document.getElementById("footer-author");
  const copyEl = document.getElementById("footer-copyright");
  if (authorEl) authorEl.textContent = state.author;
  if (copyEl) copyEl.textContent = state.copyright;
  syncUserUI();
  updateStatusChips();
  syncCustomerSelect();

  if (state.currentCustomer) {
    await loadCustomerData(state.currentCustomer);
  }
  renderView();
}

function syncUserUI() {
  const menu = document.getElementById("user-menu");
  const badge = document.getElementById("user-badge");
  const navUsers = document.getElementById("nav-users");
  const shutdownBtn = document.getElementById("btn-shutdown-srv");
  if (state.currentUser) {
    menu.classList.remove("hidden");
    const roleLbl = ROLE_LABELS[state.currentUser.role] || state.currentUser.role;
    badge.textContent = `${state.currentUser.display_name || state.currentUser.username} (${roleLbl})`;
    if (navUsers) navUsers.classList.toggle("hidden", !hasPerm("can_manage_users"));
    if (shutdownBtn) shutdownBtn.classList.toggle("hidden", !hasPerm("can_manage_settings"));
  } else {
    menu.classList.add("hidden");
    if (navUsers) navUsers.classList.add("hidden");
    if (shutdownBtn) shutdownBtn.classList.add("hidden");
  }
}

function updateStatusChips() {
  const ipmiChip = document.getElementById("ipmi-chip");
  const st = state.ipmiStatus;
  if (st && st.active_backend === "ipmitool") {
    ipmiChip.textContent = "IPMI: ipmitool";
    ipmiChip.className = "status-chip ok";
  } else if (st && st.active_backend === "pyghmi") {
    ipmiChip.textContent = "IPMI: 内置 pyghmi";
    ipmiChip.className = "status-chip info";
  } else {
    ipmiChip.textContent = "IPMI: 不可用";
    ipmiChip.className = "status-chip warn";
  }

  const aiChip = document.getElementById("ai-chip");
  if (state.settings && state.settings.ai && state.settings.ai.enabled) {
    aiChip.textContent = `AI: ${state.settings.ai.model || "已启用"}`;
    aiChip.className = "status-chip ok";
  } else {
    aiChip.textContent = "AI: 本地规则模式";
    aiChip.className = "status-chip";
  }
}

function syncCustomerSelect() {
  const sel = document.getElementById("global-customer");
  const names = state.customers.map(c => c.name);
  if (state.currentCustomer && !names.includes(state.currentCustomer)) {
    state.currentCustomer = names[0] || "";
  } else if (!state.currentCustomer && names.length) {
    state.currentCustomer = names[0];
  }
  localStorage.setItem("inspecttool_customer", state.currentCustomer);

  if (!names.length) {
    sel.innerHTML = `<option value="">（暂无客户）</option>`;
  } else {
    sel.innerHTML = names.map(n => `<option value="${esc(n)}" ${n === state.currentCustomer ? "selected" : ""}>${esc(n)}</option>`).join("");
  }
}

async function loadCustomersOnly() {
  const custData = await api("/api/customers");
  state.customers = custData.customers || [];
  syncCustomerSelect();
}

async function loadCustomerData(name) {
  if (!name) {
    state.devices = [];
    state.logs = [];
    state.reports = [];
    return;
  }
  const [devData, logData, repData] = await Promise.all([
    api(`/api/customers/${enc(name)}/devices`),
    api(`/api/customers/${enc(name)}/logs?include_archived=${state.showArchivedLogs ? "true" : "false"}`),
    api(`/api/customers/${enc(name)}/reports?include_archived=${state.showArchivedReports ? "true" : "false"}`),
  ]);
  state.devices = devData.devices || [];
  state.logs = logData.runs || [];
  state.reports = repData.reports || [];
  // Keep valid selections only
  const ids = new Set(state.devices.map(d => d.id));
  state.selectedDeviceIds = new Set([...state.selectedDeviceIds].filter(id => ids.has(id)));
  if (state.inspectDeviceIds.size === 0) {
    state.inspectDeviceIds = new Set(state.devices.filter(d => d.enabled).map(d => d.id));
  } else {
    state.inspectDeviceIds = new Set([...state.inspectDeviceIds].filter(id => ids.has(id)));
  }
}

function switchView(viewName) {
  state.view = viewName;
  document.querySelectorAll("#sidebar-nav .nav-item").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  renderView();
}

function setHeader(title, hint = "") {
  document.getElementById("page-title").textContent = title;
  document.getElementById("path-hint").textContent = hint;
}

// ---------- SVG Charts ----------
function renderDonutSVG(segments, dataAttr = "") {
  const total = segments.reduce((a, b) => a + b.value, 0);
  if (total === 0) {
    return `<div class="muted">暂无统计数据</div>`;
  }
  const r = 58, cx = 76, cy = 76, circ = 2 * Math.PI * r;
  let offset = 0;
  const circles = segments.filter(s => s.value > 0).map(s => {
    const dash = (s.value / total) * circ;
    const linkAttrs = dataAttr && s.filterKey ? ` class="donut-slice is-link" ${dataAttr}="${esc(s.filterKey)}"` : "";
    const titleTag = dataAttr && s.filterKey ? `<title>${esc(s.label)}：${s.value} 台（点击跳转筛选）</title>` : "";
    const node = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${s.color}" stroke-width="22" stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})"${linkAttrs}>${titleTag}</circle>`;
    offset += dash;
    return node;
  }).join("");
  const legend = segments.map(s => {
    if (dataAttr && s.filterKey) {
      return `<a href="javascript:void(0)" class="legend-item is-link" ${dataAttr}="${esc(s.filterKey)}" title="点击跳转到设备列表并筛选「${esc(s.label)}」"><span class="legend-dot" style="background:${s.color}"></span><span class="legend-label">${esc(s.label)}</span><strong>${s.value} 台</strong></a>`;
    }
    return `<div class="legend-item"><span class="legend-dot" style="background:${s.color}"></span><span>${esc(s.label)}</span><strong>${s.value} 台</strong></div>`;
  }).join("");
  return `
    <div class="chart-box">
      <svg width="152" height="152" viewBox="0 0 152 152">
        ${circles}
        <text x="${cx}" y="${cy - 4}" text-anchor="middle" font-size="22" font-weight="800" fill="currentColor">${total}</text>
        <text x="${cx}" y="${cy + 16}" text-anchor="middle" font-size="11.5" fill="#64748b">设备总数</text>
      </svg>
      <div class="legend-list">${legend}</div>
    </div>`;
}

// ---------- Render Router ----------
function renderView() {
  const root = document.getElementById("view-root");
  switch (state.view) {
    case "dashboard": renderDashboard(root); break;
    case "customers": renderCustomers(root); break;
    case "devices": renderDevices(root); break;
    case "inspect": renderInspect(root); break;
    case "tools": renderTools(root); break;
    case "logs": renderLogs(root); break;
    case "diag": renderDiag(root); break;
    case "reports": renderReports(root); break;
    case "report_studio": renderReportStudio(root); break;
    case "offline_tools": renderOfflineTools(root); break;
    case "users": renderUsers(root); break;
    case "settings": renderSettings(root); break;
    case "help": renderHelp(root); break;
    default: renderDashboard(root);
  }
}

// ---------- View 1: Dashboard ----------
function renderDashboard(root) {
  setHeader("总览仪表盘", "");
  const totalCust = state.customers.length;
  const totalDevsAll = state.customers.reduce((a, c) => a + (c.device_count || 0), 0);
  const typeCounts = { server: 0, storage: 0, switch: 0, virtualization: 0, other: 0 };
  const healthCounts = { healthy: 0, warning: 0, critical: 0, unknown: 0 };
  for (const d of state.devices) {
    typeCounts[d.device_type] = (typeCounts[d.device_type] || 0) + 1;
    healthCounts[d.last_health_status || "unknown"] = (healthCounts[d.last_health_status || "unknown"] || 0) + 1;
  }

  root.innerHTML = `
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">客户总数</div>
        <div class="kpi-value">${totalCust}</div>
        <div class="kpi-foot">纳管总设备 ${totalDevsAll} 台</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">当前客户设备</div>
        <div class="kpi-value">${state.devices.length}</div>
        <div class="kpi-foot">服 ${typeCounts.server} · 存 ${typeCounts.storage} · 交 ${typeCounts.switch} · 虚 ${typeCounts.virtualization}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">预设/自定义指令集</div>
        <div class="kpi-value">${state.tools.length}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">历史巡检批次 / 报告</div>
        <div class="kpi-value">${state.logs.length} <span class="muted" style="font-size:16px">/ ${state.reports.length}</span></div>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">快速开始</h2>
          <p class="card-subtitle">常见机房运维流程一键直达</p>
        </div>
        ${!state.customers.length ? `<button class="btn btn-teal" id="dash-seed-demo">✨ 生成演示客户与模拟日志</button>` : `<button class="btn btn-sm" id="dash-seed-demo">✨ 载入演示数据</button>`}
      </div>
      <div class="quick-grid">
        <button class="quick-card" id="qa-scan"><strong>网段扫描发现设备</strong><span>自动探测 SSH / Redfish / IPMI 并添加</span></button>
        <button class="quick-card" id="qa-devices"><strong>Excel 批量导入 / 资产导出</strong><span>按客户分类管理 device_list.json</span></button>
        <button class="quick-card" id="qa-inspect"><strong>发起设备批量巡检</strong><span>按厂家与类型匹配指令集并归集日志</span></button>
        <button class="quick-card" id="qa-reports"><strong>分析并排版巡检报告</strong><span>生成 MD 报告后自由排版输出 Word</span></button>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h2 class="card-title">当前客户设备健康分布</h2><span class="muted" style="font-size:12px">点击状态可筛选设备列表</span></div>
        ${renderDonutSVG([
          { label: "正常", value: healthCounts.healthy, color: "#16a34a", filterKey: "healthy" },
          { label: "警告", value: healthCounts.warning, color: "#d97706", filterKey: "warning" },
          { label: "严重", value: healthCounts.critical, color: "#dc2626", filterKey: "critical" },
          { label: "未巡检/未知", value: healthCounts.unknown, color: "#94a3b8", filterKey: "unknown" },
        ], "data-dash-health")}
      </div>
      <div class="card">
        <div class="card-header"><h2 class="card-title">当前客户设备类型构成</h2><span class="muted" style="font-size:12px">点击类型可筛选设备列表</span></div>
        ${renderDonutSVG([
          { label: "服务器", value: typeCounts.server, color: "#2563eb", filterKey: "server" },
          { label: "存储设备", value: typeCounts.storage, color: "#0d9488", filterKey: "storage" },
          { label: "交换机", value: typeCounts.switch, color: "#6366f1", filterKey: "switch" },
          { label: "虚拟化/超融合", value: typeCounts.virtualization, color: "#7c3aed", filterKey: "virtualization" },
          { label: "其他设备", value: typeCounts.other, color: "#64748b", filterKey: "other" },
        ], "data-dash-type")}
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">客户分类清单</h2>
        </div>
        <button class="btn btn-primary btn-sm" id="dash-add-cust">+ 新建客户</button>
      </div>
      ${state.customers.length === 0 ? `
        <div class="empty-state">
          <h3>还没有任何客户</h3>
          <p>点击「新建客户」创建你的第一个客户机房，或者点击「生成演示客户与模拟日志」快速体验完整巡检与报告排版流程。</p>
        </div>
      ` : `
        <div class="table-wrap">
          <table>
            <thead><tr><th>客户名称</th><th>联系人 / 机房位置</th><th>设备数 (服/存/交)</th><th>巡检批次</th><th>巡检报告</th><th>操作</th></tr></thead>
            <tbody>
              ${state.customers.map(c => `
                <tr>
                  <td><strong>${esc(c.name)}</strong>${c.description ? `<div class="muted" style="font-size:11.5px">${esc(c.description)}</div>` : ""}</td>
                  <td>${esc(c.contact || "-")} / ${esc(c.location || "-")}</td>
                  <td class="mono">${c.device_count} (${c.type_counts?.server || 0}/${c.type_counts?.storage || 0}/${c.type_counts?.switch || 0})</td>
                  <td class="mono">${c.inspection_run_count || 0}</td>
                  <td class="mono">${c.report_count || 0}</td>
                  <td>
                    <button class="btn btn-sm" data-pick-cust="${esc(c.name)}">进入</button>
                    <button class="btn btn-sm btn-teal" data-backup-cust="${esc(c.name)}">备份导出</button>
                    <button class="btn btn-sm" data-edit-cust="${esc(c.name)}">编辑</button>
                  </td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      `}
    </div>
  `;

  document.getElementById("qa-scan").onclick = () => openScanModal();
  document.getElementById("qa-devices").onclick = () => switchView("devices");
  document.getElementById("qa-inspect").onclick = () => switchView("inspect");
  document.getElementById("qa-reports").onclick = () => switchView("reports");
  document.getElementById("dash-add-cust").onclick = () => openCustomerModal();
  document.getElementById("dash-seed-demo").onclick = async (e) => {
    e.target.disabled = true;
    try {
      const res = await api("/api/customers/demo/seed", { method: "POST" });
      toast(`已生成演示客户「${res.customer_name}」(${res.device_count} 台设备及模拟巡检日志)`);
      await loadCustomersOnly();
      state.currentCustomer = res.customer_name;
      syncCustomerSelect();
      await loadCustomerData(state.currentCustomer);
      renderView();
    } catch (err) {
      toast(err.message, "err");
      e.target.disabled = false;
    }
  };
  root.querySelectorAll("[data-pick-cust]").forEach(b => {
    b.onclick = async () => {
      state.currentCustomer = b.dataset.pickCust;
      syncCustomerSelect();
      await loadCustomerData(state.currentCustomer);
      switchView("devices");
    };
  });
  root.querySelectorAll("[data-edit-cust]").forEach(b => {
    b.onclick = () => {
      const c = state.customers.find(x => x.name === b.dataset.editCust);
      if (c) openCustomerModal(c);
    };
  });
  root.querySelectorAll("[data-backup-cust]").forEach(b => {
    b.onclick = () => downloadFile(`/api/customers/${enc(b.dataset.backupCust)}/export-all`)
      .then(() => toast(`已开始下载「${b.dataset.backupCust}」全量数据备份`))
      .catch(err => toast(err.message, "err"));
  });
  root.querySelectorAll("[data-dash-health]").forEach(el => {
    el.onclick = (e) => {
      e.preventDefault();
      state.deviceFilter = { q: "", type: "", vendor: "", health: el.dataset.dashHealth };
      switchView("devices");
    };
  });
  root.querySelectorAll("[data-dash-type]").forEach(el => {
    el.onclick = (e) => {
      e.preventDefault();
      state.deviceFilter = { q: "", type: el.dataset.dashType, vendor: "", health: "" };
      switchView("devices");
    };
  });
}

// ---------- View 2: Devices & Assets ----------
function _ipSortValue(ip) {
  const s = String(ip || "").trim();
  const m = s.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (m) {
    return ((+m[1]) * 16777216) + ((+m[2]) * 65536) + ((+m[3]) * 256) + (+m[4]);
  }
  return Number.POSITIVE_INFINITY;
}

const _HEALTH_SORT_RANK = { critical: 0, warning: 1, healthy: 2, unknown: 3 };
const _CHECK_SORT_RANK = { online: 0, auth_failed: 1, unreachable: 2, unknown: 3 };

function filteredDevices() {
  const q = state.deviceFilter.q.trim().toLowerCase();
  const list = state.devices.filter(d => {
    if (state.deviceFilter.type && d.device_type !== state.deviceFilter.type) return false;
    if (state.deviceFilter.vendor && d.vendor !== state.deviceFilter.vendor) return false;
    if (state.deviceFilter.health && (d.last_health_status || "unknown") !== state.deviceFilter.health) return false;
    if (q) {
      const hay = `${d.name} ${d.ip} ${d.bmc_ip} ${d.vendor} ${d.model} ${d.serial_number} ${d.location} ${d.role}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  const { key, dir } = state.deviceSort || {};
  if (!key) return list;
  const mul = dir === "desc" ? -1 : 1;
  return [...list].sort((a, b) => {
    let cmp = 0;
    if (key === "bmc_ip") {
      const ia = _ipSortValue(a.bmc_ip || a.ip);
      const ib = _ipSortValue(b.bmc_ip || b.ip);
      cmp = (ia !== ib) ? (ia - ib) : String(a.bmc_ip || a.ip || "").localeCompare(String(b.bmc_ip || b.ip || ""), "zh-CN");
    } else if (key === "health_status") {
      const ha = _HEALTH_SORT_RANK[a.last_health_status || "unknown"] ?? 9;
      const hb = _HEALTH_SORT_RANK[b.last_health_status || "unknown"] ?? 9;
      cmp = ha - hb;
    } else if (key === "check_status") {
      const ca = _CHECK_SORT_RANK[a.last_check_status || "unknown"] ?? 9;
      const cb = _CHECK_SORT_RANK[b.last_check_status || "unknown"] ?? 9;
      cmp = (ca !== cb) ? (ca - cb) : ((a.last_check_ms ?? 999999) - (b.last_check_ms ?? 999999));
    } else if (key === "serial_number") {
      const sa = String(a.serial_number || (a.asset_info && a.asset_info.serial_number) || "");
      const sb = String(b.serial_number || (b.asset_info && b.asset_info.serial_number) || "");
      cmp = sa.localeCompare(sb, "zh-CN");
    } else if (key === "device_type") {
      cmp = String(TYPE_LABELS[a.device_type] || a.device_type || "").localeCompare(String(TYPE_LABELS[b.device_type] || b.device_type || ""), "zh-CN");
    } else if (key === "vendor") {
      const va = `${a.vendor || ""} ${a.model || (a.asset_info && a.asset_info.model) || ""}`;
      const vb = `${b.vendor || ""} ${b.model || (b.asset_info && b.asset_info.model) || ""}`;
      cmp = va.localeCompare(vb, "zh-CN");
    } else {
      cmp = String(a[key] || "").localeCompare(String(b[key] || ""), "zh-CN");
    }
    return cmp * mul;
  });
}

function renderDevices(root) {
  if (!state.currentCustomer) {
    setHeader("设备与资产", "");
    root.innerHTML = `<div class="card empty-state"><h3>请先创建客户</h3><p>设备按客户分类存放在 data/&lt;客户名称&gt;/device_list.json</p><button class="btn btn-primary" id="no-cust-add">+ 新建客户</button></div>`;
    document.getElementById("no-cust-add").onclick = () => openCustomerModal();
    return;
  }
  setHeader("设备与资产", `data/${state.currentCustomer}/device_list.json`);
  const list = filteredDevices();
  const allChecked = list.length > 0 && list.every(d => state.selectedDeviceIds.has(d.id));

  root.innerHTML = `
    <div class="card">
      <div class="toolbar">
        <div class="toolbar-group">
          <button class="btn btn-primary" id="dev-add">+ 添加设备</button>
          <button class="btn btn-teal" id="dev-scan">网段扫描</button>
          <button class="btn" id="dev-import-btn">导入 Excel</button>
          <input type="file" id="dev-import-file" accept=".xlsx" style="display:none" />
          <button class="btn" id="dev-tpl-dl">下载导入模版</button>
          <button class="btn" id="dev-export-btn">导出设备清单</button>
        </div>
        <div class="toolbar-group">
          <button class="btn btn-teal" id="dev-check-btn">验证通讯</button>
          <button class="btn" id="dev-asset-collect">采集资产信息</button>
          <button class="btn" id="dev-asset-export">导出资产台账</button>
          <button class="btn btn-danger" id="dev-batch-del" ${state.selectedDeviceIds.size ? "" : "disabled"}>删除选中 (${state.selectedDeviceIds.size})</button>
        </div>
      </div>

      <div class="toolbar" style="margin-top:12px">
        <div class="toolbar-group">
          <input type="text" id="dev-q" placeholder="搜索名称 / IP / 型号 / 序列号 / 位置" value="${esc(state.deviceFilter.q)}" style="width:260px" />
          <select id="dev-type">
            <option value="">全部类型</option>
            ${Object.entries(TYPE_LABELS).map(([k, v]) => `<option value="${k}" ${state.deviceFilter.type === k ? "selected" : ""}>${v}</option>`).join("")}
          </select>
          <select id="dev-vendor">
            <option value="">全部厂家</option>
            ${VENDORS.map(v => `<option value="${esc(v)}" ${state.deviceFilter.vendor === v ? "selected" : ""}>${esc(v)}</option>`).join("")}
          </select>
          <select id="dev-health">
            <option value="">全部健康状态</option>
            <option value="healthy" ${state.deviceFilter.health === "healthy" ? "selected" : ""}>正常</option>
            <option value="warning" ${state.deviceFilter.health === "warning" ? "selected" : ""}>警告</option>
            <option value="critical" ${state.deviceFilter.health === "critical" ? "selected" : ""}>严重</option>
            <option value="unknown" ${state.deviceFilter.health === "unknown" ? "selected" : ""}>未巡检/未知</option>
          </select>
        </div>
        <div class="toolbar-group" style="gap:6px">
          <span class="muted" id="dev-count-hint" style="font-size:12.5px;margin-right:4px">共 ${list.length} / ${state.devices.length} 台设备</span>
          <button class="btn btn-sm btn-ghost" id="dev-sel-all" title="勾选当前筛选出的全部设备">全选</button>
          <button class="btn btn-sm btn-ghost" id="dev-invert-sel" title="反转当前筛选列表中的勾选状态">反选</button>
          <button class="btn btn-sm btn-ghost" id="dev-sel-clr" title="清空已勾选设备">清空</button>
        </div>
      </div>

      ${state.activeCheckJob ? renderCheckJobBanner(state.activeCheckJob) : ""}
      ${state.activeAssetJob ? renderAssetJobBanner(state.activeAssetJob) : ""}

      <div class="table-wrap" style="margin-top:12px">
        <table>
          <thead>
            <tr>
              <th style="width:36px"><input type="checkbox" id="dev-check-all" ${allChecked ? "checked" : ""} /></th>
              ${[
                ["name", "设备名称 / 角色"],
                ["bmc_ip", "BMC / 带外 IP"],
                ["device_type", "类型"],
                ["vendor", "厂家 / 型号"],
                ["serial_number", "序列号 (SN)"],
              ].map(([k, lbl]) => {
                const active = state.deviceSort.key === k;
                const ind = active ? (state.deviceSort.dir === "asc" ? "▲" : "▼") : "↕";
                return `<th class="th-sort ${active ? "sorted" : ""}" data-dev-sort="${k}" title="点击排序">${lbl}<span class="sort-ind">${ind}</span></th>`;
              }).join("")}
              <th>配置摘要</th>
              <th>协议</th>
              ${[
                ["check_status", "通讯状态"],
                ["health_status", "健康状态"],
              ].map(([k, lbl]) => {
                const active = state.deviceSort.key === k;
                const ind = active ? (state.deviceSort.dir === "asc" ? "▲" : "▼") : "↕";
                return `<th class="th-sort ${active ? "sorted" : ""}" data-dev-sort="${k}" title="点击排序">${lbl}<span class="sort-ind">${ind}</span></th>`;
              }).join("")}
              <th>操作</th>
            </tr>
          </thead>
          <tbody id="dev-tbody"></tbody>
        </table>
      </div>
    </div>
  `;

  const renderDeviceRows = () => {
    const curList = filteredDevices();
    const tbody = document.getElementById("dev-tbody");
    const cnt = document.getElementById("dev-count-hint");
    const chkAll = document.getElementById("dev-check-all");
    const delBtn = document.getElementById("dev-batch-del");
    if (cnt) cnt.textContent = `共 ${curList.length} / ${state.devices.length} 台设备`;
    if (chkAll) chkAll.checked = curList.length > 0 && curList.every(d => state.selectedDeviceIds.has(d.id));
    if (delBtn) {
      delBtn.disabled = !state.selectedDeviceIds.size;
      delBtn.textContent = `删除选中 (${state.selectedDeviceIds.size})`;
    }
    tbody.innerHTML = curList.length === 0
      ? `<tr><td colspan="11" style="text-align:center;padding:32px" class="muted">暂无符合条件的设备，可通过「添加设备」「网段扫描」或「导入 Excel」批量录入。</td></tr>`
      : curList.map(d => {
        const a = d.asset_info || {};
        const cfg = [a.cpu_summary, a.memory_summary, a.disk_summary].filter(Boolean).join(" / ");
        const h = d.last_health_status || "unknown";
        const ck = d.last_check_status || "unknown";
        const ckTip = [d.last_check_protocol, d.last_check_ms != null ? `${d.last_check_ms}ms` : "", d.last_check_error].filter(Boolean).join(" · ");
        return `
          <tr>
            <td><input type="checkbox" class="dev-chk" data-id="${esc(d.id)}" ${state.selectedDeviceIds.has(d.id) ? "checked" : ""} /></td>
            <td><strong>${esc(d.name)}</strong><div class="muted" style="font-size:11.5px">${esc(d.location || d.role || "-")}</div></td>
            <td class="mono">${(d.bmc_ip || d.ip) ? esc(d.bmc_ip || d.ip) : `<span class="muted">待填写</span>`}${d.bmc_ip && d.ip && d.bmc_ip !== d.ip ? `<div class="muted" style="font-size:11.5px">管理: ${esc(d.ip)}</div>` : ""}</td>
            <td><span class="badge badge-info">${esc(TYPE_LABELS[d.device_type] || d.device_type)}</span></td>
            <td>${esc(d.vendor || "-")}<div class="muted" style="font-size:11.5px">${esc(d.model || a.model || "-")}</div></td>
            <td class="mono">${esc(d.serial_number || a.serial_number || "-")}</td>
            <td style="max-width:190px;font-size:12px">${esc(cfg || (a.collected_at ? "已采集" : "未采集"))}</td>
            <td>${(d.preferred_protocols || []).map(p => `<span class="badge badge-proto">${esc(p)}</span>`).join(" ")}</td>
            <td title="${esc(ckTip)}"><span class="badge badge-${esc(ck)}">${esc(CHECK_LABELS[ck] || "待验证")}</span>${d.last_check_protocol ? `<div class="muted mono" style="font-size:10.5px">${esc(d.last_check_protocol)}${d.last_check_ms != null ? ` ${d.last_check_ms}ms` : ""}</div>` : ""}</td>
            <td><span class="badge badge-${h}">${HEALTH_LABELS[h] || "未知"}</span></td>
            <td style="white-space:nowrap">
              <button class="btn btn-sm" data-dev-check="${esc(d.id)}" title="验证此设备通讯与认证">验证</button>
              <button class="btn btn-sm" data-dev-edit="${esc(d.id)}">编辑</button>
              <button class="btn btn-sm" data-dev-asset="${esc(d.id)}" title="单独采集此设备基础信息">采集</button>
              <button class="btn btn-sm btn-danger" data-dev-del="${esc(d.id)}">删</button>
            </td>
          </tr>`;
      }).join("");
    tbody.querySelectorAll(".dev-chk").forEach(chk => {
      chk.onchange = () => {
        if (chk.checked) state.selectedDeviceIds.add(chk.dataset.id);
        else state.selectedDeviceIds.delete(chk.dataset.id);
        renderDeviceRows();
      };
    });
    tbody.querySelectorAll("[data-dev-check]").forEach(b => {
      b.onclick = async () => {
        const dev = state.devices.find(x => x.id === b.dataset.devCheck);
        if (!dev) return;
        b.disabled = true;
        b.textContent = "...";
        try {
          const res = await api(`/api/customers/${enc(state.currentCustomer)}/devices/check-one`, {
            method: "POST",
            json: { device_id: dev.id, bmc_ip: dev.bmc_ip, ip: dev.ip, device_type: dev.device_type, vendor: dev.vendor, preferred_protocols: dev.preferred_protocols, storage_family: dev.storage_family || "auto", api_port: dev.api_port || 443, api_user: dev.api_user || "", redfish_port: dev.redfish_port, redfish_user: dev.redfish_user, ipmi_port: dev.ipmi_port, ipmi_user: dev.ipmi_user, ssh_port: dev.ssh_port, ssh_user: dev.ssh_user, timeout: 12 },
          });
          const r = res.result;
          toast(`${dev.name}: ${CHECK_LABELS[r.status] || r.status}${r.protocol ? ` (${r.protocol}, ${r.elapsed_ms}ms)` : ""}${r.error ? ` - ${r.error}` : ""}`, r.status === "online" ? "ok" : (r.status === "auth_failed" ? "err" : "warn"));
          await loadCustomerData(state.currentCustomer);
          renderView();
        } catch (err) {
          toast(err.message, "err");
          b.disabled = false;
          b.textContent = "验证";
        }
      };
    });
    tbody.querySelectorAll("[data-dev-edit]").forEach(b => {
      b.onclick = () => openDeviceModal(state.devices.find(x => x.id === b.dataset.devEdit));
    });
    tbody.querySelectorAll("[data-dev-asset]").forEach(b => {
      b.onclick = () => startAssetCollect([b.dataset.devAsset]);
    });
    tbody.querySelectorAll("[data-dev-del]").forEach(b => {
      b.onclick = async () => {
        const dev = state.devices.find(x => x.id === b.dataset.devDel);
        const ok = await confirmDialog({
          title: "确认删除设备",
          message: `确定删除设备「${dev ? dev.name : b.dataset.devDel}」？删除后不可恢复。`,
          confirmText: "确认删除",
        });
        if (!ok) return;
        try {
          await api(`/api/customers/${enc(state.currentCustomer)}/devices/${enc(b.dataset.devDel)}`, { method: "DELETE" });
          state.selectedDeviceIds.delete(b.dataset.devDel);
          toast("设备已删除");
          await loadCustomersOnly();
          await loadCustomerData(state.currentCustomer);
          renderView();
        } catch (err) { toast(err.message, "err"); }
      };
    });
  };
  renderDeviceRows();

  document.getElementById("dev-add").onclick = () => openDeviceModal();
  document.getElementById("dev-scan").onclick = () => openScanModal();
  document.getElementById("dev-tpl-dl").onclick = () => downloadFile("/api/templates/device-excel").catch(e => toast(e.message, "err"));
  document.getElementById("dev-import-btn").onclick = () => document.getElementById("dev-import-file").click();
  document.getElementById("dev-import-file").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await api(`/api/customers/${enc(state.currentCustomer)}/devices/import-excel`, { method: "POST", body: fd });
      toast(`导入完成：新增 ${res.added} 台，更新 ${res.updated} 台，跳过 ${res.skipped} 台`);
      if ((res.warnings || []).length) {
        openModal(
          "Excel 导入完成 · 自动修正说明",
          `<div style="font-size:13px;line-height:1.7">
            <p>共识别 <strong>${res.parsed_count}</strong> 台设备（新增 ${res.added} / 更新 ${res.updated} / 跳过 ${res.skipped}）。导入时做了以下自动处理：</p>
            <ul style="padding-left:18px;margin:0">${res.warnings.map(w => `<li>${esc(w)}</li>`).join("")}</ul>
          </div>`,
          [{ label: "知道了", cls: "btn-primary" }]
        );
      }
      await loadCustomersOnly();
      await loadCustomerData(state.currentCustomer);
      renderView();
    } catch (err) {
      toast(err.message, "err");
    }
    e.target.value = "";
  };
  document.getElementById("dev-export-btn").onclick = () => openExportModal("devices");
  document.getElementById("dev-asset-export").onclick = () => openExportModal("assets");
  document.getElementById("dev-sel-all").onclick = () => {
    filteredDevices().forEach(d => state.selectedDeviceIds.add(d.id));
    renderDeviceRows();
  };
  document.getElementById("dev-invert-sel").onclick = () => {
    const curList = filteredDevices();
    curList.forEach(d => {
      if (state.selectedDeviceIds.has(d.id)) state.selectedDeviceIds.delete(d.id);
      else state.selectedDeviceIds.add(d.id);
    });
    renderDeviceRows();
  };
  document.getElementById("dev-sel-clr").onclick = () => {
    state.selectedDeviceIds.clear();
    renderDeviceRows();
  };
  document.getElementById("dev-check-btn").onclick = () => {
    const ids = state.selectedDeviceIds.size ? [...state.selectedDeviceIds] : null;
    startDeviceCheck(ids);
  };
  document.getElementById("dev-asset-collect").onclick = () => {
    const ids = state.selectedDeviceIds.size ? [...state.selectedDeviceIds] : null;
    openAssetCollectModal(ids);
  };
  bindAssetJobBanner(root);
  document.getElementById("dev-batch-del").onclick = async () => {
    const ok = await confirmDialog({
      title: "确认批量删除设备",
      message: `确定删除选中的 ${state.selectedDeviceIds.size} 台设备？删除后不可恢复。`,
      confirmText: `确认删除 (${state.selectedDeviceIds.size})`,
    });
    if (!ok) return;
    try {
      const res = await api(`/api/customers/${enc(state.currentCustomer)}/devices/batch-delete`, {
        method: "POST",
        json: { device_ids: [...state.selectedDeviceIds] },
      });
      state.selectedDeviceIds.clear();
      toast(`已删除 ${res.removed} 台设备`);
      await loadCustomersOnly();
      await loadCustomerData(state.currentCustomer);
      renderView();
    } catch (err) { toast(err.message, "err"); }
  };

  let devComposing = false;
  const devQ = document.getElementById("dev-q");
  devQ.addEventListener("compositionstart", () => { devComposing = true; });
  devQ.addEventListener("compositionend", () => { devComposing = false; state.deviceFilter.q = devQ.value; renderDeviceRows(); });
  devQ.oninput = (e) => { if (!devComposing) { state.deviceFilter.q = e.target.value; renderDeviceRows(); } };
  document.getElementById("dev-type").onchange = (e) => { state.deviceFilter.type = e.target.value; renderDeviceRows(); };
  document.getElementById("dev-vendor").onchange = (e) => { state.deviceFilter.vendor = e.target.value; renderDeviceRows(); };
  document.getElementById("dev-health").onchange = (e) => { state.deviceFilter.health = e.target.value; renderDeviceRows(); };
  root.querySelectorAll("[data-dev-sort]").forEach(th => {
    th.onclick = () => {
      const k = th.dataset.devSort;
      if (state.deviceSort.key !== k) {
        state.deviceSort = { key: k, dir: "asc" };
      } else if (state.deviceSort.dir === "asc") {
        state.deviceSort = { key: k, dir: "desc" };
      } else {
        state.deviceSort = { key: "", dir: "asc" };
      }
      renderDevices(root);
    };
  });
  document.getElementById("dev-check-all").onchange = (e) => {
    const curList = filteredDevices();
    if (e.target.checked) curList.forEach(d => state.selectedDeviceIds.add(d.id));
    else curList.forEach(d => state.selectedDeviceIds.delete(d.id));
    renderDeviceRows();
  };
}

function renderCheckJobBanner(job) {
  const pct = job.total ? Math.round((job.completed / job.total) * 100) : 0;
  const stTxt = job.status === "completed" ? "已完成" : (job.status === "failed" ? `失败：${job.error || ""}` : "进行中");
  return `
    <div style="margin-top:12px;padding:12px 14px;border:1px solid var(--border);border-radius:8px;background:var(--surface-2)">
      <div style="display:flex;justify-content:space-between;font-size:13px;margin-bottom:6px">
        <strong>通讯验证任务 ${esc(stTxt)}</strong>
        <span class="mono">${job.completed}/${job.total} (正常 ${job.online || 0} / 认证失败 ${job.auth_failed || 0} / 不可达 ${job.unreachable || 0})</span>
      </div>
      <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
    </div>`;
}

async function startDeviceCheck(deviceIds) {
  try {
    const res = await api(`/api/customers/${enc(state.currentCustomer)}/devices/check`, {
      method: "POST",
      json: { device_ids: deviceIds, timeout: 12, concurrency: 10 },
    });
    state.activeCheckJob = res.job;
    toast("通讯验证任务已启动", "info");
    renderView();
    pollCheckJob(res.job.job_id);
  } catch (err) { toast(err.message, "err"); }
}

function pollCheckJob(jobId) {
  const timer = setInterval(async () => {
    try {
      const res = await api(`/api/devices/check-jobs/${jobId}`);
      state.activeCheckJob = res.job;
      if (state.view === "devices") renderDevices(document.getElementById("view-root"));
      if (res.job.status === "completed" || res.job.status === "failed") {
        clearInterval(timer);
        if (res.job.status === "completed") {
          toast(`验证完成：正常 ${res.job.online}，认证失败 ${res.job.auth_failed}，不可达 ${res.job.unreachable}`, (res.job.auth_failed || res.job.unreachable) ? "warn" : "ok");
        } else {
          toast(`验证任务失败：${res.job.error || ""}`, "err");
        }
        await loadCustomerData(state.currentCustomer);
        if (state.view === "devices") renderDevices(document.getElementById("view-root"));
      }
    } catch { clearInterval(timer); }
  }, 1000);
}

let _assetJobTimer = null;

function renderAssetJobBanner(job) {
  const pct = job.total ? Math.round((job.completed / job.total) * 100) : 0;
  const stMap = {
    running: { label: "进行中", cls: "badge-info" },
    paused: { label: "已暂停", cls: "badge-warning" },
    stopping: { label: "正在停止…", cls: "badge-warning" },
    cancelled: { label: "已停止", cls: "badge-neutral" },
    completed: { label: "已完成", cls: "badge-success" },
    failed: { label: "异常终止", cls: "badge-critical" },
  };
  const st = stMap[job.status] || { label: job.status || "处理中", cls: "badge-info" };
  const activeNames = Array.isArray(job.current_devices) && job.current_devices.length
    ? `当前：${job.current_devices.slice(0, 3).map(esc).join("、")}${job.current_devices.length > 3 ? ` 等 ${job.current_devices.length} 台` : ""}`
    : "";
  const canPause = job.status === "running";
  const canResume = job.status === "paused";
  const canStop = job.status === "running" || job.status === "paused";
  const canDismiss = job.status === "completed" || job.status === "cancelled" || job.status === "failed";
  return `
    <div id="asset-job-banner" style="margin-top:12px;padding:12px 14px;border:1px solid var(--border);border-radius:8px;background:var(--surface-2)">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;font-size:13px;margin-bottom:6px">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <strong>资产采集任务</strong>
          <span class="badge ${st.cls}">${esc(st.label)}</span>
          <span class="mono muted">${job.completed}/${job.total}（成功 ${job.succeeded || 0} / 失败 ${job.failed || 0}${job.skipped ? ` / 跳过 ${job.skipped}` : ""}）</span>
          ${activeNames ? `<span class="muted" style="font-size:12px">${activeNames}</span>` : ""}
        </div>
        <div style="display:flex;gap:6px;align-items:center">
          ${canPause ? `<button class="btn btn-sm" id="asset-job-pause">暂停</button>` : ""}
          ${canResume ? `<button class="btn btn-sm btn-primary" id="asset-job-resume">继续</button>` : ""}
          ${canStop ? `<button class="btn btn-sm btn-danger" id="asset-job-stop">停止</button>` : ""}
          ${canDismiss ? `<button class="btn btn-sm btn-ghost" id="asset-job-dismiss">关闭</button>` : ""}
        </div>
      </div>
      <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
      ${job.error ? `<div class="muted" style="color:var(--danger);font-size:12px;margin-top:6px">${esc(job.error)}</div>` : ""}
    </div>`;
}

function bindAssetJobBanner(root) {
  const job = state.activeAssetJob;
  if (!job || !root) return;
  const pBtn = root.querySelector("#asset-job-pause");
  if (pBtn) pBtn.onclick = async () => {
    try {
      const res = await api(`/api/assets/jobs/${job.job_id}/pause`, { method: "POST" });
      state.activeAssetJob = res.job;
      toast("资产采集任务已暂停（进行中的请求结束后将停住）", "info");
      if (state.view === "devices") renderDevices(document.getElementById("view-root"));
    } catch (err) { toast(err.message, "err"); }
  };
  const rBtn = root.querySelector("#asset-job-resume");
  if (rBtn) rBtn.onclick = async () => {
    try {
      const res = await api(`/api/assets/jobs/${job.job_id}/resume`, { method: "POST" });
      state.activeAssetJob = res.job;
      toast("资产采集任务已继续", "info");
      if (state.view === "devices") renderDevices(document.getElementById("view-root"));
      pollAssetJob(job.job_id);
    } catch (err) { toast(err.message, "err"); }
  };
  const sBtn = root.querySelector("#asset-job-stop");
  if (sBtn) sBtn.onclick = async () => {
    try {
      const res = await api(`/api/assets/jobs/${job.job_id}/stop`, { method: "POST" });
      state.activeAssetJob = res.job;
      toast("正在停止资产采集任务…", "warn");
      if (state.view === "devices") renderDevices(document.getElementById("view-root"));
    } catch (err) { toast(err.message, "err"); }
  };
  const dBtn = root.querySelector("#asset-job-dismiss");
  if (dBtn) dBtn.onclick = () => {
    if (_assetJobTimer) { clearInterval(_assetJobTimer); _assetJobTimer = null; }
    state.activeAssetJob = null;
    if (state.view === "devices") renderDevices(document.getElementById("view-root"));
  };
}

function openAssetCollectModal(deviceIds) {
  const scopeDesc = deviceIds && deviceIds.length
    ? `当前已勾选 <strong>${deviceIds.length}</strong> 台设备`
    : `未勾选特定设备，将针对当前客户<strong>全部启用设备</strong>（共 ${state.devices.filter(d => d.enabled !== false).length} 台）`;
  let tab = "online";

  const bodyHtml = `
    <div class="tabs" style="margin-bottom:12px">
      <button type="button" class="tab-btn active" id="ac-tab-online">在线采集资产信息</button>
      <button type="button" class="tab-btn" id="ac-tab-offline">导入离线采集资产信息</button>
    </div>
    <div id="ac-pane-online">
      <div class="muted" style="font-size:12.5px;margin-bottom:10px">
        ${scopeDesc}。自动采集整机与各部件（CPU、内存、硬盘、RAID 卡、网卡、电源、风扇、主板/机箱等）的 <strong>PN 号 / SN 号</strong>；任务启动后支持<strong>暂停 / 继续 / 停止</strong>。
      </div>
      <div class="form-grid">
        <div class="field span-2">
          <label>允许使用的采集协议</label>
          <div style="display:flex;gap:14px;flex-wrap:wrap;padding-top:4px">
            <label><input type="checkbox" class="ac-proto" value="api" checked /> 存储 REST API</label>
            <label><input type="checkbox" class="ac-proto" value="redfish" checked /> Redfish（推荐，PN/SN 最全）</label>
            <label><input type="checkbox" class="ac-proto" value="ipmi" checked /> IPMI FRU</label>
            <label><input type="checkbox" class="ac-proto" value="ssh" checked /> SSH</label>
          </div>
        </div>
        <div class="field">
          <label>单指令超时（秒）</label>
          <input type="number" id="ac-timeout" value="15" min="5" max="120" />
        </div>
        <div class="field">
          <label>并发线程数</label>
          <input type="number" id="ac-concurrency" value="5" min="1" max="20" />
        </div>
      </div>
    </div>
    <div id="ac-pane-offline" style="display:none">
      <div class="muted" style="font-size:12.5px;margin-bottom:10px">
        支持导入本平台资产 JSON、4 款单文件 Go 工具产出的 <code>results.zip</code> / <code>.json</code>，以及 H3C <code>.sds</code>、CF22000 <code>.zip</code>、PowerStore <code>.tgz</code>、TSR、onekeylog、交换机回显等离线采集包。
      </div>
      <div class="form-grid">
        <div class="field span-2">
          <label>方式一：上传文件（可多选）</label>
          <input type="file" id="ac-off-files" multiple accept=".zip,.tgz,.gz,.tar,.sds,.json,.txt,.log" />
        </div>
        <div class="field span-2">
          <label>方式二：本机路径导入（适合大包或批量目录）</label>
          <div style="display:flex;gap:8px;align-items:flex-start">
            <textarea id="ac-off-paths" rows="3" class="mono" style="flex:1" placeholder="每行一个绝对路径，或点击右侧弹窗选择"></textarea>
            <button type="button" class="btn btn-sm" id="ac-off-browse">弹窗选择文件/目录</button>
          </div>
        </div>
        <div class="field span-2">
          <label><input type="checkbox" id="ac-off-create" checked /> 未匹配到已有设备时自动新增设备（按 IP / SN / 名称匹配）</label>
        </div>
      </div>
    </div>
  `;

  openModal(
    `采集资产信息 · ${state.currentCustomer}`,
    bodyHtml,
    [
      { label: "取消" },
      {
        label: "开始在线采集",
        cls: "btn-primary",
        onClick: async () => {
          if (tab === "online") {
            const protos = [...document.querySelectorAll(".ac-proto:checked")].map(el => el.value);
            if (!protos.length) return toast("请至少勾选一种采集协议", "warn");
            const timeout = Math.max(5, Math.min(120, parseInt(document.getElementById("ac-timeout").value, 10) || 15));
            const concurrency = Math.max(1, Math.min(20, parseInt(document.getElementById("ac-concurrency").value, 10) || 5));
            closeModal();
            await startAssetCollect(deviceIds, protos, timeout, concurrency);
            return;
          }
          // Offline import
          const fileInput = document.getElementById("ac-off-files");
          const files = fileInput && fileInput.files ? [...fileInput.files] : [];
          const paths = (document.getElementById("ac-off-paths").value || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean);
          const createMissing = !!document.getElementById("ac-off-create").checked;
          if (!files.length && !paths.length) {
            return toast("请先选择上传文件或填写/选择本机路径", "warn");
          }
          try {
            let res;
            if (files.length) {
              const fd = new FormData();
              files.forEach(f => fd.append("files", f));
              fd.append("create_missing", createMissing ? "true" : "false");
              res = await api(`/api/customers/${enc(state.currentCustomer)}/assets/import-offline`, { method: "POST", body: fd });
            } else {
              res = await api(`/api/customers/${enc(state.currentCustomer)}/assets/import-offline-local`, {
                method: "POST",
                json: { paths, create_missing: createMissing },
              });
            }
            closeModal();
            toast(`离线资产导入完成：更新 ${res.updated} 台、新增 ${res.created} 台、识别部件 ${res.total_components} 个${res.skipped ? `（跳过 ${res.skipped}）` : ""}`, res.errors && res.errors.length ? "warn" : "ok");
            await loadCustomersOnly();
            await loadCustomerData(state.currentCustomer);
            if (state.view === "devices") renderDevices(document.getElementById("view-root"));
          } catch (err) { toast(err.message, "err"); }
        },
      },
    ]
  );

  setTimeout(() => {
    const tOn = document.getElementById("ac-tab-online");
    const tOff = document.getElementById("ac-tab-offline");
    const pOn = document.getElementById("ac-pane-online");
    const pOff = document.getElementById("ac-pane-offline");
    const browse = document.getElementById("ac-off-browse");
    const submitBtn = document.querySelector("#modal-footer .btn-primary");
    const setTab = (next) => {
      tab = next;
      if (tOn) tOn.classList.toggle("active", tab === "online");
      if (tOff) tOff.classList.toggle("active", tab === "offline");
      if (pOn) pOn.style.display = tab === "online" ? "" : "none";
      if (pOff) pOff.style.display = tab === "offline" ? "" : "none";
      if (submitBtn) submitBtn.textContent = tab === "online" ? "开始在线采集" : "开始导入离线资产";
    };
    if (tOn) tOn.onclick = () => setTab("online");
    if (tOff) tOff.onclick = () => setTab("offline");
    if (browse) browse.onclick = () => {
      const ta = document.getElementById("ac-off-paths");
      openInlineOfflinePathPicker((picked) => {
        if (ta) {
          const cur = (ta.value || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean);
          ta.value = [...new Set([...cur, ...picked])].join("\n");
        }
      });
    };
  }, 0);
}

function openInlineOfflinePathPicker(onApply) {
  const wrap = document.getElementById("ac-pane-offline");
  if (!wrap) return;
  let host = document.getElementById("ac-inline-fs");
  if (!host) {
    host = document.createElement("div");
    host.id = "ac-inline-fs";
    host.style.cssText = "margin-top:10px;border:1px solid var(--border);border-radius:8px;padding:10px;background:var(--surface-2);max-height:240px;overflow:auto";
    wrap.appendChild(host);
  }
  const loadDir = async (p = "") => {
    host.innerHTML = `<div class="muted" style="font-size:12px">正在读取目录...</div>`;
    try {
      const data = await api(`/api/diag/fs/list?path=${enc(p)}&mode=all`);
      const items = data.items || [];
      host.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px">
          <span class="mono muted" style="font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(data.current_path || "请选择盘符")}</span>
          <div style="display:flex;gap:4px">
            ${data.parent_path !== null && data.parent_path !== undefined ? `<button type="button" class="btn btn-sm" id="acfs-up">上一级</button>` : ""}
            ${data.current_path ? `<button type="button" class="btn btn-sm btn-primary" id="acfs-pick-dir">选当前目录</button>` : ""}
            <button type="button" class="btn btn-sm btn-ghost" id="acfs-close">收起</button>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:3px">
          ${items.slice(0, 80).map(it => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:3px 6px;border-radius:4px;background:var(--surface);font-size:12px">
              <span class="mono" style="cursor:pointer;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1" data-fs-open="${it.is_dir ? esc(it.path) : ""}" data-fs-pick="${esc(it.path)}">${it.is_dir ? "📁" : "📄"} ${esc(it.name)}</span>
              <button type="button" class="btn btn-sm btn-ghost" style="padding:1px 6px;font-size:11px" data-fs-add="${esc(it.path)}">选择</button>
            </div>`).join("") || `<div class="muted" style="font-size:12px">目录为空</div>`}
        </div>`;
      const up = host.querySelector("#acfs-up");
      if (up) up.onclick = () => loadDir(data.parent_path || "");
      const pd = host.querySelector("#acfs-pick-dir");
      if (pd) pd.onclick = () => { onApply([data.current_path]); host.remove(); };
      const cl = host.querySelector("#acfs-close");
      if (cl) cl.onclick = () => host.remove();
      host.querySelectorAll("[data-fs-open]").forEach(el => {
        el.onclick = () => { if (el.dataset.fsOpen) loadDir(el.dataset.fsOpen); };
      });
      host.querySelectorAll("[data-fs-add]").forEach(el => {
        el.onclick = () => { onApply([el.dataset.fsAdd]); toast(`已添加路径：${el.dataset.fsAdd}`, "info"); };
      });
    } catch (err) {
      host.innerHTML = `<div style="color:var(--danger);font-size:12px">${esc(err.message)}</div>`;
    }
  };
  loadDir(state.lastDiagBrowsePath || "");
}

async function startAssetCollect(deviceIds, protocols = null, timeout = 15, concurrency = 5) {
  try {
    const res = await api(`/api/customers/${enc(state.currentCustomer)}/assets/collect`, {
      method: "POST",
      json: { device_ids: deviceIds, protocols, timeout, concurrency },
    });
    state.activeAssetJob = res.job;
    toast("资产采集任务已启动", "info");
    renderView();
    pollAssetJob(res.job.job_id);
  } catch (err) { toast(err.message, "err"); }
}

function pollAssetJob(jobId) {
  if (_assetJobTimer) { clearInterval(_assetJobTimer); _assetJobTimer = null; }
  _assetJobTimer = setInterval(async () => {
    try {
      const res = await api(`/api/assets/jobs/${jobId}`);
      state.activeAssetJob = res.job;
      if (state.view === "devices") renderDevices(document.getElementById("view-root"));
      const st = res.job.status;
      if (st === "completed" || st === "cancelled" || st === "failed") {
        clearInterval(_assetJobTimer);
        _assetJobTimer = null;
        if (st === "completed") {
          toast(`资产采集完成：成功 ${res.job.succeeded}，失败 ${res.job.failed}${res.job.skipped ? `，跳过 ${res.job.skipped}` : ""}`, res.job.failed ? "warn" : "ok");
        } else if (st === "cancelled") {
          toast(`资产采集已停止：成功 ${res.job.succeeded}，失败 ${res.job.failed}，跳过 ${res.job.skipped || 0}`, "warn");
        } else {
          toast(`资产采集异常终止：${res.job.error || ""}`, "err");
        }
        await loadCustomerData(state.currentCustomer);
        if (state.view === "devices") renderDevices(document.getElementById("view-root"));
      }
    } catch {
      if (_assetJobTimer) { clearInterval(_assetJobTimer); _assetJobTimer = null; }
    }
  }, 1000);
}

// ---------- View 3: Inspect ----------
function renderInspect(root) {
  if (!state.currentCustomer) {
    setHeader("设备巡检", "");
    root.innerHTML = `<div class="card empty-state"><h3>请先创建并选择客户</h3></div>`;
    return;
  }
  setHeader("设备巡检", `输出目录：log/${state.currentCustomer}/<日期>/<时间>/`);
  const s = state.settings || {};

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">执行批量设备巡检</h2>
          <p class="card-subtitle">默认优先级：<strong>服务器优先 Redfish</strong>，<strong>存储与光/网络交换机优先 SSH</strong>；结果归集到 <span class="mono">log/${esc(state.currentCustomer)}/日期/时间/</span></p>
        </div>
        <div class="toolbar-group">
          <button class="btn btn-primary" id="ins-start-btn" ${state.inspectDeviceIds.size ? "" : "disabled"}>▶ 开始巡检 (${state.inspectDeviceIds.size} 台)</button>
        </div>
      </div>

      <div class="form-grid-3" style="margin-bottom:14px">
        <div class="field">
          <label>允许执行的协议</label>
          <div style="display:flex;gap:12px;padding-top:6px;flex-wrap:wrap">
            <label><input type="checkbox" class="ins-proto" value="api" checked /> REST API（存储优先）</label>
            <label><input type="checkbox" class="ins-proto" value="redfish" checked /> Redfish</label>
            <label><input type="checkbox" class="ins-proto" value="ipmi" checked /> IPMI</label>
            <label><input type="checkbox" class="ins-proto" value="ssh" checked /> SSH</label>
          </div>
        </div>
        <div class="field">
          <label>并发线程数 / 单指令超时(秒)</label>
          <div style="display:flex;gap:8px">
            <input type="number" id="ins-conc" min="1" max="30" value="${s.default_concurrency || 5}" style="width:90px" />
            <input type="number" id="ins-timeout" min="5" max="180" value="${s.default_timeout || 25}" style="width:90px" />
          </div>
        </div>
        <div class="field">
          <label>巡检后自动分析报告</label>
          <label style="padding-top:6px"><input type="checkbox" id="ins-auto-report" checked /> 完成后自动生成 MD 报告</label>
        </div>
      </div>

      <div class="toolbar" style="margin-bottom:10px">
        <div class="toolbar-group">
          <button class="btn btn-sm" id="ins-sel-all">全选</button>
          <button class="btn btn-sm" id="ins-sel-none">清空</button>
          <button class="btn btn-sm" data-ins-type="server">仅服务器</button>
          <button class="btn btn-sm" data-ins-type="storage">仅存储</button>
          <button class="btn btn-sm" data-ins-type="switch">仅交换机</button>
          <button class="btn btn-sm" data-ins-type="virtualization">仅虚拟化/超融合</button>
        </div>
        <span class="muted" style="font-size:12px">提示：可在每行下拉覆盖该设备本次使用的指令集</span>
      </div>

      <div class="table-wrap">
        <table>
          <thead><tr><th style="width:36px">选</th><th>设备名称</th><th>BMC / 带外 IP</th><th>类型 / 厂家</th><th>已配置账号</th><th>指定指令集（默认自动匹配）</th></tr></thead>
          <tbody>
            ${state.devices.length === 0 ? `<tr><td colspan="6" style="text-align:center;padding:28px" class="muted">当前客户暂无设备</td></tr>` :
              state.devices.map(d => {
                const creds = [
                  d.redfish_user ? "Redfish" : "",
                  d.ipmi_user ? "IPMI" : "",
                  d.ssh_user ? "SSH" : "",
                ].filter(Boolean);
                const opts = state.tools.filter(t => t.device_type === d.device_type || t.vendor === "通用");
                return `
                  <tr>
                    <td><input type="checkbox" class="ins-chk" data-id="${esc(d.id)}" ${state.inspectDeviceIds.has(d.id) ? "checked" : ""} /></td>
                    <td><strong>${esc(d.name)}</strong></td>
                    <td class="mono">${(d.bmc_ip || d.ip) ? esc(d.bmc_ip || d.ip) : `<span class="muted">待填写</span>`}${d.bmc_ip && d.ip && d.bmc_ip !== d.ip ? `<div class="muted" style="font-size:11px">管理: ${esc(d.ip)}</div>` : ""}</td>
                    <td>${esc(TYPE_LABELS[d.device_type] || d.device_type)} · ${esc(d.vendor || "通用")}</td>
                    <td>${creds.length ? creds.map(c => `<span class="badge badge-proto">${c}</span>`).join(" ") : `<span class="badge badge-warning">未配置账号</span>`}</td>
                    <td>
                      <select class="ins-tool-sel" data-id="${esc(d.id)}" style="max-width:260px">
                        <option value="">自动匹配${d.default_tool_id ? ` (默认: ${esc(d.default_tool_id)})` : ""}</option>
                        ${opts.map(t => `<option value="${esc(t.id)}">[${esc(t.protocol)}] ${esc(t.name)}</option>`).join("")}
                      </select>
                    </td>
                  </tr>`;
              }).join("")}
          </tbody>
        </table>
      </div>
    </div>

    ${state.activeInspectJob ? renderInspectProgressCard(state.activeInspectJob) : ""}
  `;

  document.getElementById("ins-sel-all").onclick = () => { state.inspectDeviceIds = new Set(state.devices.map(d => d.id)); renderInspect(root); };
  document.getElementById("ins-sel-none").onclick = () => { state.inspectDeviceIds.clear(); renderInspect(root); };
  root.querySelectorAll("[data-ins-type]").forEach(b => {
    b.onclick = () => {
      state.inspectDeviceIds = new Set(state.devices.filter(d => d.device_type === b.dataset.insType).map(d => d.id));
      renderInspect(root);
    };
  });
  root.querySelectorAll(".ins-chk").forEach(chk => {
    chk.onchange = () => {
      if (chk.checked) state.inspectDeviceIds.add(chk.dataset.id);
      else state.inspectDeviceIds.delete(chk.dataset.id);
      const cnt = state.inspectDeviceIds.size;
      const startBtn = document.getElementById("ins-start-btn");
      startBtn.textContent = `▶ 开始巡检 (${cnt} 台)`;
      startBtn.disabled = !cnt;
    };
  });
  document.getElementById("ins-start-btn").onclick = async () => {
    const protos = [...root.querySelectorAll(".ins-proto:checked")].map(x => x.value);
    if (!protos.length) return toast("请至少选择一个执行协议", "warn");
    const toolOverrides = {};
    root.querySelectorAll(".ins-tool-sel").forEach(sel => {
      if (sel.value) toolOverrides[sel.dataset.id] = [sel.value];
    });
    try {
      const res = await api("/api/inspections/start", {
        method: "POST",
        json: {
          customer_name: state.currentCustomer,
          device_ids: [...state.inspectDeviceIds],
          protocols: protos,
          tool_overrides: toolOverrides,
          concurrency: Number(document.getElementById("ins-conc").value || 5),
          timeout: Number(document.getElementById("ins-timeout").value || 25),
          auto_analyze: document.getElementById("ins-auto-report").checked,
        },
      });
      state.activeInspectJob = res.job;
      toast("巡检任务已启动，正在执行中...", "info");
      renderInspect(root);
      pollInspectJob(res.job.job_id);
    } catch (err) { toast(err.message, "err"); }
  };

  const goLogs = document.getElementById("ins-go-logs");
  if (goLogs) goLogs.onclick = () => switchView("logs");
  const goRep = document.getElementById("ins-go-reports");
  if (goRep) goRep.onclick = () => switchView("reports");
}

function renderInspectProgressCard(job) {
  const pct = job.total ? Math.round((job.completed / job.total) * 100) : 0;
  return `
    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">巡检进度 · ${job.status === "completed" ? "已完成" : "执行中"}</h2>
          <p class="card-subtitle mono">${esc(job.log_dir)}</p>
        </div>
        <div class="toolbar-group">
          <button class="btn btn-sm" id="ins-go-logs">查看原始日志</button>
          <button class="btn btn-sm btn-primary" id="ins-go-reports">查看巡检报告</button>
        </div>
      </div>
      <div style="display:flex;justify-content:space-between;margin-bottom:6px;font-size:13px">
        <span>已完成 ${job.completed} / ${job.total} 台</span>
        <span>成功 <strong style="color:var(--success)">${job.succeeded}</strong>${job.partial ? ` · 部分 <strong style="color:var(--warning)">${job.partial}</strong>` : ""} · 失败 <strong style="color:var(--danger)">${job.failed}</strong> · 跳过 ${job.skipped}</span>
      </div>
      <div class="progress-track" style="margin-bottom:14px"><div class="progress-fill" style="width:${pct}%"></div></div>
      ${job.error ? `<div class="badge badge-warning" style="margin-bottom:10px">${esc(job.error)}</div>` : ""}
      ${job.report_result ? `<div class="badge badge-healthy" style="margin-bottom:10px">已生成报告：${esc(job.report_result.report_dir)} (${esc(job.report_result.overall_status)})</div>` : ""}
      <div class="table-wrap">
        <table>
          <thead><tr><th>设备</th><th>IP</th><th>状态</th><th>已采集项</th><th>说明 / 原始文件</th></tr></thead>
          <tbody>
            ${(job.devices || []).map(d => `
              <tr>
                <td><strong>${esc(d.device_name)}</strong></td>
                <td class="mono">${esc(d.ip)}</td>
                <td><span class="badge badge-${d.status}">${RUN_LABELS[d.status] || d.status}</span></td>
                <td class="mono">${d.commands_ok || 0}${d.commands_failed ? ` (异常 ${d.commands_failed})` : ""}</td>
                <td class="mono" style="font-size:12px">${esc(d.error || d.raw_txt_file || "-")}</td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
    </div>`;
}

function pollInspectJob(jobId) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    try {
      const res = await api(`/api/inspections/jobs/${jobId}`);
      state.activeInspectJob = res.job;
      if (state.view === "inspect") renderInspect(document.getElementById("view-root"));
      if (res.job.status === "completed") {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        toast("巡检批次已完成！", res.job.failed ? "warn" : "ok");
        if (state.view === "inspect") renderInspect(document.getElementById("view-root"));
      }
    } catch {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }, 1200);
}

// ---------- View 4: Tools (Inspection Command Presets) ----------
function renderTools(root) {
  setHeader("巡检指令集", "data/inspect/tools/");
  const q = state.toolFilter.q.trim().toLowerCase();
  const list = state.tools.filter(t => {
    if (state.toolFilter.type && t.device_type !== state.toolFilter.type) return false;
    if (state.toolFilter.protocol && t.protocol !== state.toolFilter.protocol) return false;
    if (q) {
      const hay = `${t.id} ${t.name} ${t.vendor} ${t.description}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  root.innerHTML = `
    <div class="card">
      <div class="toolbar">
        <div class="toolbar-group">
          <input type="text" id="tool-q" placeholder="搜索指令集名称 / 厂家 / ID" value="${esc(state.toolFilter.q)}" style="width:240px" />
          <select id="tool-type">
            <option value="">全部设备类型</option>
            ${Object.entries(TYPE_LABELS).map(([k, v]) => `<option value="${k}" ${state.toolFilter.type === k ? "selected" : ""}>${v}</option>`).join("")}
          </select>
          <select id="tool-proto">
            <option value="">全部协议</option>
            <option value="redfish" ${state.toolFilter.protocol === "redfish" ? "selected" : ""}>Redfish</option>
            <option value="ipmi" ${state.toolFilter.protocol === "ipmi" ? "selected" : ""}>IPMI</option>
            <option value="ssh" ${state.toolFilter.protocol === "ssh" ? "selected" : ""}>SSH</option>
          </select>
        </div>
        <div class="toolbar-group">
          <button class="btn btn-teal" id="tool-api-ref">Redfish / 存储 API 参考手册</button>
          <button class="btn btn-primary" id="tool-new">+ 新建自定义指令集</button>
          <button class="btn" id="tool-reset">恢复默认预设</button>
        </div>
      </div>
    </div>

    <div class="grid-3" id="tools-grid"></div>
  `;

  const renderToolCards = () => {
    const tq = state.toolFilter.q.trim().toLowerCase();
    const curList = state.tools.filter(t => {
      if (state.toolFilter.type && t.device_type !== state.toolFilter.type) return false;
      if (state.toolFilter.protocol && t.protocol !== state.toolFilter.protocol) return false;
      if (tq) {
        const hay = `${t.id} ${t.name} ${t.vendor} ${t.description}`.toLowerCase();
        if (!hay.includes(tq)) return false;
      }
      return true;
    });
    const grid = document.getElementById("tools-grid");
    grid.innerHTML = curList.map(t => `
      <div class="tool-card">
        <div class="tool-card-top">
          <div>
            <h4>${esc(t.name)}</h4>
            <div class="mono muted" style="font-size:11.5px;margin-top:2px">${esc(t.id)}.json</div>
          </div>
          <span class="badge ${t.is_preset ? "badge-info" : "badge-healthy"}">${t.is_preset ? "预设" : "自定义"}</span>
        </div>
        <div class="tool-card-meta">
          <span class="badge badge-proto">${esc(TYPE_LABELS[t.device_type] || t.device_type)}</span>
          <span class="badge badge-proto">${esc(t.vendor)}</span>
          <span class="badge badge-proto">${esc(PROTO_LABELS[t.protocol] || t.protocol)}</span>
          <span class="muted" style="font-size:11.5px">${(t.commands || []).length} 条指令</span>
        </div>
        <p>${esc(t.description || "暂无说明")}</p>
        <div class="tool-card-actions">
          <button class="btn btn-sm" data-tool-edit="${esc(t.id)}">编辑指令</button>
          <button class="btn btn-sm" data-tool-clone="${esc(t.id)}">克隆自定义</button>
          <button class="btn btn-sm btn-danger" data-tool-del="${esc(t.id)}">删除</button>
        </div>
      </div>`).join("") || `<div class="card muted">未匹配到符合筛选条件的指令集</div>`;

    grid.querySelectorAll("[data-tool-edit]").forEach(b => {
      b.onclick = () => openToolEditor(state.tools.find(t => t.id === b.dataset.toolEdit));
    });
    grid.querySelectorAll("[data-tool-clone]").forEach(b => {
      b.onclick = () => {
        const src = state.tools.find(t => t.id === b.dataset.toolClone);
        if (!src) return;
        openModal(
          `克隆指令集：${src.name}`,
          `<div class="form-grid">
            <div class="field"><label>新指令集 ID（英文/数字/下划线）*</label><input type="text" id="cl-id" value="${esc(src.id)}_custom" /></div>
            <div class="field"><label>新指令集名称*</label><input type="text" id="cl-name" value="${esc(src.name)} (自定义)" /></div>
          </div>`,
          [
            { label: "取消" },
            {
              label: "克隆并保存", cls: "btn-primary", onClick: async () => {
                try {
                  await api(`/api/tools/${enc(src.id)}/clone`, {
                    method: "POST",
                    json: { new_id: document.getElementById("cl-id").value.trim(), new_name: document.getElementById("cl-name").value.trim() },
                  });
                  closeModal();
                  toast("已克隆为自定义指令集");
                  state.tools = (await api("/api/tools")).tools || [];
                  renderToolCards();
                } catch (err) { toast(err.message, "err"); }
              }
            }
          ]
        );
      };
    });
    grid.querySelectorAll("[data-tool-del]").forEach(b => {
      b.onclick = async () => {
        const targetTool = state.tools.find(t => t.id === b.dataset.toolDel);
        const msg = targetTool && targetTool.is_preset
          ? `确定删除预设指令集「${targetTool.name}」？（后续可随时通过顶部「恢复默认预设」找回）`
          : `确定删除指令集 ${b.dataset.toolDel}？`;
        const ok = await confirmDialog({ title: "确认删除指令集", message: msg, confirmText: "确认删除" });
        if (!ok) return;
        try {
          await api(`/api/tools/${enc(b.dataset.toolDel)}`, { method: "DELETE" });
          toast("指令集已删除");
          state.tools = (await api("/api/tools")).tools || [];
          renderToolCards();
        } catch (err) { toast(err.message, "err"); }
      };
    });
  };
  renderToolCards();

  let toolComposing = false;
  const toolQ = document.getElementById("tool-q");
  toolQ.addEventListener("compositionstart", () => { toolComposing = true; });
  toolQ.addEventListener("compositionend", () => { toolComposing = false; state.toolFilter.q = toolQ.value; renderToolCards(); });
  toolQ.oninput = (e) => { if (!toolComposing) { state.toolFilter.q = e.target.value; renderToolCards(); } };
  document.getElementById("tool-type").onchange = (e) => { state.toolFilter.type = e.target.value; renderToolCards(); };
  document.getElementById("tool-proto").onchange = (e) => { state.toolFilter.protocol = e.target.value; renderToolCards(); };
  document.getElementById("tool-api-ref").onclick = () => openApiReferenceModal();
  document.getElementById("tool-new").onclick = () => openToolEditor(null);
  document.getElementById("tool-reset").onclick = async () => {
    const ok = await confirmDialog({ title: "恢复默认预设指令集", message: "将恢复所有内置预设指令集（自定义指令集不受影响），是否继续？", confirmText: "确认恢复", danger: false });
    if (!ok) return;
    try {
      const res = await api("/api/tools/reset-presets", { method: "POST" });
      toast(`已恢复 ${res.restored_count} 套内置预设指令集`);
      const td = await api("/api/tools");
      state.tools = td.tools || [];
      renderToolCards();
    } catch (err) { toast(err.message, "err"); }
  };
}

// ---------- View 5: Logs & ZIP Export ----------
function renderLogs(root) {
  if (!state.currentCustomer) {
    setHeader("原始日志归集", "");
    root.innerHTML = `<div class="card empty-state"><h3>请先创建并选择客户</h3></div>`;
    return;
  }
  setHeader("原始日志归集", `log/${state.currentCustomer}/<日期>/<时间>/`);
  root.innerHTML = `
    <div class="card">
      <div class="toolbar">
        <div>
          <h2 class="card-title">巡检原始结果归集</h2>
          <p class="card-subtitle">点击批次展开查看原始文件；支持导入单文件工具产出的结果 JSON 压缩包 (.zip)</p>
        </div>
        <div class="toolbar-group">
          <button class="btn btn-teal btn-sm" id="log-import-go-zip">导入单文件工具结果 (.zip)</button>
          <label style="font-size:12.5px"><input type="checkbox" id="log-show-arch" ${state.showArchivedLogs ? "checked" : ""} /> 显示已归档 (&gt;30天)</label>
          <button class="btn btn-sm" id="log-archive-btn">归档&gt;30天日志</button>
          <button class="btn" id="log-sel-all-runs">全选批次</button>
          <button class="btn" id="log-clear-sel">清空选择</button>
          <button class="btn btn-primary" id="log-export-zip" ${state.selectedLogEntries.size ? "" : "disabled"}>打包导出 ZIP (${state.selectedLogEntries.size})</button>
          <button class="btn btn-danger" id="log-del-selected" ${state.selectedLogEntries.size ? "" : "disabled"}>删除选中 (${state.selectedLogEntries.size})</button>
        </div>
      </div>
    </div>

    ${state.logs.length === 0 ? `<div class="card empty-state"><h3>暂无巡检日志</h3><p>执行一次设备巡检，或点击右上角「导入单文件工具结果 (.zip)」导入离线收集的 JSON 结果包。</p></div>` :
      state.logs.map(run => {
        const runChecked = state.selectedLogEntries.has(run.rel_path);
        const isExpanded = state.expandedLogRuns.has(run.rel_path);
        const fileCount = (run.files || []).length;
        return `
          <div class="run-card">
            <div class="run-card-head">
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
                <input type="checkbox" class="log-run-chk" data-path="${esc(run.rel_path)}" ${runChecked ? "checked" : ""} />
                <button type="button" class="btn btn-sm btn-ghost log-expand-btn" data-exp="${esc(run.rel_path)}" style="padding:2px 8px;font-size:12px">${isExpanded ? "▾ 收起" : "▸ 展开"} (${fileCount})</button>
                <strong class="mono log-expand-btn" data-exp="${esc(run.rel_path)}" style="cursor:pointer">${esc(run.date_str)} ${esc(run.time_str.replace(/-/g, ":"))}</strong>
                ${run.source === "go_tool_import" ? `<span class="badge badge-info">单文件导入</span>` : ""}
                ${run.archived ? `<span class="badge badge-unknown">已归档</span>` : ""}
                <span class="badge badge-info">共 ${run.total} 台</span>
                <span class="badge badge-success">成功 ${run.succeeded}</span>
                ${run.partial ? `<span class="badge badge-warning">部分 ${run.partial}</span>` : ""}
                ${run.failed ? `<span class="badge badge-failed">失败 ${run.failed}</span>` : ""}
              </div>
              <div class="toolbar-group">
                <button class="btn btn-sm btn-teal" data-analyze-date="${esc(run.date_str)}" data-analyze-time="${esc(run.time_str)}">生成 MD 报告</button>
                <button class="btn btn-sm" data-zip-single="${esc(run.rel_path)}">导出本批 ZIP</button>
                <button class="btn btn-sm btn-danger" data-del-log-entry="${esc(run.rel_path)}" data-del-log-label="批次 ${esc(run.date_str)} ${esc(run.time_str.replace(/-/g, ':'))}">删除本批</button>
              </div>
            </div>
            ${isExpanded ? `<div class="run-files">
              ${(run.files || []).map(f => `
                <div class="run-file-row">
                  <div style="display:flex;align-items:center;gap:8px;min-width:0">
                    <input type="checkbox" class="log-file-chk" data-path="${esc(f.rel_path)}" ${state.selectedLogEntries.has(f.rel_path) ? "checked" : ""} />
                    <span class="mono" style="font-size:12.5px;overflow:hidden;text-overflow:ellipsis">${esc(f.name)}</span>
                    <span class="muted" style="font-size:11.5px">${fmtSize(f.size)}</span>
                  </div>
                  <div style="display:flex;gap:6px;flex-shrink:0">
                    <button class="btn btn-sm" data-view-log="${esc(f.rel_path)}" data-view-name="${esc(f.name)}">预览</button>
                    <button class="btn btn-sm btn-danger" data-del-log-entry="${esc(f.rel_path)}" data-del-log-label="文件 ${esc(f.name)}">删</button>
                  </div>
                </div>`).join("")}
            </div>` : ""}
          </div>`;
      }).join("")}
  `;

  const impGoBtn = document.getElementById("log-import-go-zip");
  if (impGoBtn) impGoBtn.onclick = () => openGoResultImportModal();
  root.querySelectorAll(".log-expand-btn").forEach(el => {
    el.onclick = () => {
      const rp = el.dataset.exp;
      if (state.expandedLogRuns.has(rp)) state.expandedLogRuns.delete(rp);
      else state.expandedLogRuns.add(rp);
      renderLogs(root);
    };
  });

  const logShowArch = document.getElementById("log-show-arch");
  if (logShowArch) {
    logShowArch.onchange = async () => {
      state.showArchivedLogs = logShowArch.checked;
      await loadCustomerData(state.currentCustomer);
      renderLogs(root);
    };
  }
  const logArchBtn = document.getElementById("log-archive-btn");
  if (logArchBtn) {
    logArchBtn.onclick = async () => {
      try {
        const res = await api(`/api/customers/${enc(state.currentCustomer)}/archive`, { method: "POST", json: { days: 30 } });
        toast(`归档完成：日志批次 ${res.archived_runs} 个、报告 ${res.archived_reports} 份`);
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderLogs(root);
      } catch (err) { toast(err.message, "err"); }
    };
  }
  document.getElementById("log-sel-all-runs").onclick = () => {
    state.logs.forEach(r => state.selectedLogEntries.add(r.rel_path));
    renderLogs(root);
  };
  document.getElementById("log-clear-sel").onclick = () => {
    state.selectedLogEntries.clear();
    renderLogs(root);
  };
  document.getElementById("log-export-zip").onclick = async () => {
    try {
      await downloadFile("/api/logs/export-zip", {
        method: "POST",
        json: { customer_name: state.currentCustomer, entries: [...state.selectedLogEntries] },
      });
      toast("ZIP 压缩包已开始下载");
    } catch (err) { toast(err.message, "err"); }
  };
  document.getElementById("log-del-selected").onclick = async () => {
    const entries = [...state.selectedLogEntries];
    if (!entries.length) return;
    const ok = await confirmDialog({ title: "确认删除日志", message: `确定删除选中的 ${entries.length} 个日志项（批次或文件）？删除后不可恢复。`, confirmText: "确认删除" });
    if (!ok) return;
    try {
      const res = await api("/api/logs/delete", {
        method: "POST",
        json: { customer_name: state.currentCustomer, entries },
      });
      state.selectedLogEntries.clear();
      toast(`已删除 ${res.deleted} 项日志`);
      await loadCustomersOnly();
      await loadCustomerData(state.currentCustomer);
      renderLogs(root);
    } catch (err) { toast(err.message, "err"); }
  };
  root.querySelectorAll(".log-run-chk, .log-file-chk").forEach(chk => {
    chk.onchange = () => {
      if (chk.checked) state.selectedLogEntries.add(chk.dataset.path);
      else state.selectedLogEntries.delete(chk.dataset.path);
      const btn = document.getElementById("log-export-zip");
      btn.textContent = `打包导出 ZIP (${state.selectedLogEntries.size})`;
      btn.disabled = !state.selectedLogEntries.size;
      const dbtn = document.getElementById("log-del-selected");
      if (dbtn) {
        dbtn.textContent = `删除选中 (${state.selectedLogEntries.size})`;
        dbtn.disabled = !state.selectedLogEntries.size;
      }
    };
  });
  root.querySelectorAll("[data-del-log-entry]").forEach(b => {
    b.onclick = async () => {
      const entry = b.dataset.delLogEntry;
      const label = b.dataset.delLogLabel || entry;
      const ok = await confirmDialog({ title: "确认删除日志", message: `确定删除 ${label}？删除后不可恢复。`, confirmText: "确认删除" });
      if (!ok) return;
      try {
        await api("/api/logs/delete", {
          method: "POST",
          json: { customer_name: state.currentCustomer, entries: [entry] },
        });
        state.selectedLogEntries.delete(entry);
        toast(`已删除 ${label}`);
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderLogs(root);
      } catch (err) { toast(err.message, "err"); }
    };
  });
  root.querySelectorAll("[data-zip-single]").forEach(b => {
    b.onclick = () => downloadFile("/api/logs/export-zip", {
      method: "POST",
      json: { customer_name: state.currentCustomer, entries: [b.dataset.zipSingle] },
    }).catch(e => toast(e.message, "err"));
  });
  root.querySelectorAll("[data-view-log]").forEach(b => {
    b.onclick = async () => {
      try {
        const res = await api(`/api/customers/${enc(state.currentCustomer)}/logs/content?path=${enc(b.dataset.viewLog)}`);
        openModal(`日志预览：${b.dataset.viewName}`, `<pre class="log-viewer">${esc(res.content)}</pre>`, [{ label: "关闭" }], true);
      } catch (err) { toast(err.message, "err"); }
    };
  });
  root.querySelectorAll("[data-analyze-date]").forEach(b => {
    b.onclick = () => openAnalyzeModal(b.dataset.analyzeDate, b.dataset.analyzeTime);
  });
}

// ---------- View 5.5: Diagnostic Bundles & Live Collection ----------
function openDiagPathPickerModal(onApply) {
  let curPath = state.lastDiagBrowsePath || "";
  let curMode = "supported";
  let curQuery = "";
  let lastData = null;
  const selected = new Set();

  openModal(
    "选择本地诊断文件或文件夹",
    `
      <div class="fs-picker">
        <div class="fs-picker-chips" id="fsp-chips"></div>
        <div class="fs-picker-bar">
          <button type="button" class="btn btn-sm" id="fsp-up">上一级</button>
          <input type="text" id="fsp-path-input" class="mono" placeholder="输入路径后回车跳转，留空显示盘符" />
          <button type="button" class="btn btn-sm" id="fsp-go">跳转</button>
          <select id="fsp-mode" class="select-sm" title="过滤显示类型">
            <option value="supported" selected>支持格式</option>
            <option value="dir">仅文件夹</option>
            <option value="all">全部文件</option>
          </select>
          <input type="text" id="fsp-filter" placeholder="筛选名称..." style="width:140px" />
        </div>
        <div class="fs-picker-list-wrap">
          <table class="fs-picker-table">
            <thead>
              <tr>
                <th style="width:36px"></th>
                <th>名称（点击文件夹进入，勾选文件或目录）</th>
                <th style="width:96px;text-align:right">大小</th>
                <th style="width:136px">修改时间</th>
              </tr>
            </thead>
            <tbody id="fsp-tbody">
              <tr><td colspan="4" class="muted" style="text-align:center;padding:24px">正在读取目录...</td></tr>
            </tbody>
          </table>
        </div>
        <div class="fs-picker-foot-info">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <button type="button" class="btn btn-sm" id="fsp-sel-all">全选当前页</button>
            <button type="button" class="btn btn-sm" id="fsp-sel-clear">清空勾选</button>
            <button type="button" class="btn btn-sm" id="fsp-add-cur">勾选当前目录</button>
          </div>
          <span class="muted" id="fsp-status" style="font-size:12px">已勾选 0 项</span>
        </div>
      </div>
    `,
    [
      { label: "取消" },
      {
        label: "添加到导入列表",
        cls: "btn-primary",
        onClick: () => {
          const picked = [...selected];
          if (!picked.length) return toast("请先勾选至少一个文件或文件夹", "warn");
          closeModal();
          if (onApply) onApply(picked);
        },
      },
    ],
    true
  );

  const chipsEl = document.getElementById("fsp-chips");
  const pathInput = document.getElementById("fsp-path-input");
  const upBtn = document.getElementById("fsp-up");
  const goBtn = document.getElementById("fsp-go");
  const modeSel = document.getElementById("fsp-mode");
  const filterInput = document.getElementById("fsp-filter");
  const tbody = document.getElementById("fsp-tbody");
  const statusEl = document.getElementById("fsp-status");
  const addCurBtn = document.getElementById("fsp-add-cur");

  const updateStatus = () => {
    const extra = lastData && lastData.truncated ? `（当前显示前 ${lastData.entries.length} / 共 ${lastData.total_count} 项）` : "";
    statusEl.textContent = `已勾选 ${selected.size} 项${extra}`;
  };

  const renderRows = () => {
    if (!lastData) return;
    const entries = lastData.entries || [];
    if (!entries.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="muted" style="text-align:center;padding:24px">当前目录下无匹配项</td></tr>`;
      updateStatus();
      return;
    }
    tbody.innerHTML = entries.map((item, idx) => {
      const checked = selected.has(item.path) ? "checked" : "";
      const icon = item.is_dir ? "📁" : "📄";
      const sizeTxt = item.is_dir ? "文件夹" : fmtSize(item.size);
      const nameHtml = item.is_dir
        ? `<button type="button" class="fsp-dir-link" data-idx="${idx}">${icon} ${esc(item.name)}</button>`
        : `<span class="fsp-file-label" data-idx="${idx}">${icon} ${esc(item.name)}</span>`;
      return `
        <tr>
          <td><input type="checkbox" class="fsp-chk" data-idx="${idx}" ${checked} /></td>
          <td class="fsp-name-cell">${nameHtml}</td>
          <td style="text-align:right" class="muted mono">${esc(sizeTxt)}</td>
          <td class="muted mono">${esc(item.mtime || "-")}</td>
        </tr>`;
    }).join("");

    tbody.querySelectorAll(".fsp-chk").forEach(chk => {
      chk.onchange = () => {
        const item = entries[Number(chk.dataset.idx)];
        if (!item) return;
        if (chk.checked) selected.add(item.path);
        else selected.delete(item.path);
        updateStatus();
      };
    });
    tbody.querySelectorAll(".fsp-dir-link").forEach(btn => {
      btn.onclick = () => {
        const item = entries[Number(btn.dataset.idx)];
        if (item) loadDir(item.path);
      };
    });
    tbody.querySelectorAll(".fsp-file-label").forEach(sp => {
      sp.onclick = () => {
        const item = entries[Number(sp.dataset.idx)];
        if (!item) return;
        const chk = tbody.querySelector(`.fsp-chk[data-idx="${sp.dataset.idx}"]`);
        if (selected.has(item.path)) selected.delete(item.path);
        else selected.add(item.path);
        if (chk) chk.checked = selected.has(item.path);
        updateStatus();
      };
    });
    updateStatus();
  };

  const loadDir = async (targetPath) => {
    tbody.innerHTML = `<tr><td colspan="4" class="muted" style="text-align:center;padding:24px">正在读取目录...</td></tr>`;
    try {
      const qs = new URLSearchParams({ path: targetPath || "", mode: curMode, q: curQuery });
      const data = await api(`/api/diag/fs/list?${qs.toString()}`);
      lastData = data;
      curPath = data.current_path || "";
      state.lastDiagBrowsePath = curPath;
      pathInput.value = curPath;
      upBtn.disabled = !curPath;
      addCurBtn.disabled = !curPath;

      const chipItems = [];
      if (data.roots && data.roots.length > 1) {
        chipItems.push({ label: "全部盘符", path: "" });
      }
      for (const s of (data.shortcuts || [])) chipItems.push({ label: s.name, path: s.path });
      for (const r of (data.roots || [])) chipItems.push({ label: r.name, path: r.path });
      chipsEl.innerHTML = chipItems.map((c, i) =>
        `<button type="button" class="btn btn-sm btn-ghost fsp-chip ${curPath === c.path ? "active" : ""}" data-ci="${i}">${esc(c.label)}</button>`
      ).join("");
      chipsEl.querySelectorAll(".fsp-chip").forEach(btn => {
        btn.onclick = () => loadDir(chipItems[Number(btn.dataset.ci)].path);
      });
      renderRows();
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="4" style="color:var(--danger);text-align:center;padding:24px">${esc(err.message)}</td></tr>`;
    }
  };

  upBtn.onclick = () => {
    if (!lastData) return;
    loadDir(lastData.parent_path || "");
  };
  goBtn.onclick = () => loadDir(pathInput.value.trim());
  pathInput.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); loadDir(pathInput.value.trim()); }
  };
  modeSel.onchange = () => { curMode = modeSel.value; loadDir(curPath); };
  let filterTimer = null;
  filterInput.oninput = () => {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(() => { curQuery = filterInput.value.trim(); loadDir(curPath); }, 220);
  };
  document.getElementById("fsp-sel-all").onclick = () => {
    for (const item of ((lastData && lastData.entries) || [])) selected.add(item.path);
    renderRows();
  };
  document.getElementById("fsp-sel-clear").onclick = () => {
    selected.clear();
    renderRows();
  };
  addCurBtn.onclick = () => {
    if (!curPath) return;
    selected.add(curPath);
    updateStatus();
    toast("已勾选当前目录", "ok");
  };

  loadDir(curPath);
}

function renderDiag(root) {
  if (!state.currentCustomer) {
    setHeader("诊断日志与导入", "");
    root.innerHTML = `<div class="card empty-state"><h3>请先创建并选择客户</h3></div>`;
    return;
  }
  setHeader("诊断日志与导入", `log/${state.currentCustomer}/<日期>/<时间>/`);
  const servers = state.devices.filter(d => d.device_type === "server");
  const switches = state.devices.filter(d => d.device_type === "switch");
  const aiEnabled = !!(state.settings && state.settings.ai && state.settings.ai.enabled);

  root.innerHTML = `
    <div class="card">
      <div class="tabs">
        <button class="tab-btn ${state.diagTab === "import" ? "active" : ""}" data-dtab="import">离线诊断包导入分析</button>
        <button class="tab-btn ${state.diagTab === "oob" ? "active" : ""}" data-dtab="oob">服务器带外包抓取 (.sds)</button>
        <button class="tab-btn ${state.diagTab === "switch" ? "active" : ""}" data-dtab="switch">交换机 Support 日志抓取</button>
      </div>

      ${state.diagTab === "import" ? `
        <p class="card-subtitle" style="margin-bottom:14px">
          支持自动识别 <strong>离线回传巡检包 (.tar.gz/.zip)</strong>、<strong>H3C HDM (.sds)</strong>、<strong>H3C CF22000 (3par_collect_*.zip / XML)</strong>、<strong>Dell PowerStore (service-data.tgz 流式解析)</strong>、<strong>H3C CAS v7.0 (ini_alarm + asset JSON 自动配对)</strong> 以及 VMware/VxRail/交换机/OceanStor 等诊断包与文本日志。
        </p>

        <div class="grid-2">
          <div>
            <div class="dropzone" id="diag-dropzone">
              <strong>点击选择或拖拽诊断包到此处</strong>
              <span>支持多选上传（单文件 ≤ 250 MB）；格式：.sds / .zip / .tgz / .tar.gz / .json / .xml / .diag / .txt / .log / .csv</span>
              <input type="file" id="diag-file-input" multiple accept=".sds,.zip,.tgz,.gz,.tar,.json,.xml,.txt,.log,.csv,.diag,.dl" style="display:none" />
            </div>
            <div id="diag-picked-files" class="muted" style="margin-top:8px;font-size:12.5px"></div>
            <div style="margin-top:10px;display:flex;gap:14px;align-items:center;flex-wrap:wrap">
              <button class="btn btn-primary" id="diag-upload-btn" disabled>上传并解析分析</button>
            </div>
          </div>

          <div style="display:flex;flex-direction:column;gap:8px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <label style="font-size:12.5px;font-weight:600;color:var(--text-muted)">本地路径秒级导入（推荐：适合大体积诊断包或批量目录）</label>
              <button type="button" class="btn btn-sm" id="diag-browse-btn">弹窗选择文件/目录</button>
            </div>
            <textarea id="diag-local-paths" rows="5" placeholder="每行填写一个本机文件或文件夹绝对路径，例如：&#10;D:\\巡检样本\\示例客户\\powerstore_service-data.tgz&#10;D:\\巡检样本\\示例客户\\202612巡检原始日志\\10.0.0.11"></textarea>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
              <span class="muted" style="font-size:11.5px">本地模式不会重复复制大压缩包到工程目录，可点击右上按钮多选</span>
              <button class="btn btn-teal" id="diag-local-btn">从本地路径导入分析</button>
            </div>
          </div>
        </div>

        <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border);display:flex;gap:18px;flex-wrap:wrap;align-items:center">
          <label><input type="checkbox" id="diag-auto-report" checked /> 解析完成后自动生成 MD 报告</label>
          <label><input type="checkbox" id="diag-use-ai" ${aiEnabled ? "checked" : ""} /> 启用 AI 辅助润色（未启用时使用本地规则整理）</label>
          <label style="display:inline-flex;align-items:center;gap:6px">巡检人 <input type="text" id="diag-inspector" value="${esc((state.settings && state.settings.default_inspector_name) || "运维工程师")}" style="width:130px" /></label>
        </div>

        ${state.lastImportResult ? renderDiagImportResult(state.lastImportResult) : ""}
        ${renderDiagHistoryTable(["offline_diag_import"], "已导入的诊断批次")}
      ` : ""}

      ${state.diagTab === "oob" ? `
        <p class="card-subtitle" style="margin-bottom:12px">
          通过 Redfish HTTPS / TaskService 自动发现并触发带外诊断导出（如 H3C HDM <code>.sds</code> / Dell TSR），若设备未提供标准导出地址，将自动回退采集硬件与告警明文快照。
        </p>
        <div class="form-grid-3" style="margin-bottom:12px">
          <div class="field span-2">
            <label>自定义 OEM Action URI（可选，留空自动发现）</label>
            <input type="text" id="oob-custom-uri" placeholder="例如：/redfish/v1/Managers/1/Actions/Oem/Public/HDM.CollectLog" />
          </div>
          <div class="field">
            <label>超时时间(秒)</label>
            <input type="number" id="oob-timeout" min="15" max="900" value="180" />
          </div>
        </div>
        <div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:12px">
          <label><input type="checkbox" id="oob-fallback" checked /> 未能下载诊断包时同步采集明文快照</label>
          <label><input type="checkbox" id="oob-auto-rep" checked /> 完成后自动生成 MD 报告</label>
          <button class="btn btn-primary" id="oob-start-btn" style="margin-left:auto">开始抓取带外诊断包</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th style="width:36px">选</th><th>服务器名称</th><th>管理/BMC IP</th><th>厂家 / 型号</th><th>Redfish 账号</th></tr></thead>
            <tbody>
              ${servers.length === 0 ? `<tr><td colspan="5" style="text-align:center;padding:24px" class="muted">当前客户暂无服务器设备</td></tr>` :
                servers.map(d => `
                  <tr>
                    <td><input type="checkbox" class="oob-chk" data-id="${esc(d.id)}" ${d.redfish_user ? "checked" : ""} /></td>
                    <td><strong>${esc(d.name)}</strong></td>
                    <td class="mono">${esc(d.bmc_ip || d.ip)}</td>
                    <td>${esc(d.vendor || "通用")} ${esc(d.model || "")}</td>
                    <td>${d.redfish_user ? `<span class="badge badge-healthy">${esc(d.redfish_user)}</span>` : `<span class="badge badge-warning">未配置</span>`}</td>
                  </tr>`).join("")}
            </tbody>
          </table>
        </div>
        ${state.activeOobJob ? renderDiagJobCard(state.activeOobJob) : ""}
        ${renderDiagHistoryTable(["oob_diag_collect"], "已抓取的带外诊断批次")}
      ` : ""}

      ${state.diagTab === "switch" ? `
        <p class="card-subtitle" style="margin-bottom:12px">
          通过 Paramiko SSH 执行诊断命令并通过内置 SFTP 自动拉取文件（H3C Comware <code>display diagnostic-information</code> → <code>flash:/diag_*</code>；华为 VRP；Cisco / 锐捷 <code>show tech-support</code> 流式捕获），无需安装外部 WinSCP。
        </p>
        <div style="display:flex;gap:16px;flex-wrap:wrap;align-items:center;margin-bottom:12px">
          <label><input type="checkbox" id="sw-logfiles" checked /> H3C 交换机同步执行 logfile / diagnostic-logfile save</label>
          <label>超时(秒) <input type="number" id="sw-timeout" min="15" max="900" value="180" style="width:85px" /></label>
          <label><input type="checkbox" id="sw-auto-rep" checked /> 完成后自动生成 MD 报告</label>
          <button class="btn btn-primary" id="sw-start-btn" style="margin-left:auto">开始抓取交换机 Support 日志</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th style="width:36px">选</th><th>交换机名称</th><th>管理 IP</th><th>厂家 / 型号</th><th>SSH 账号</th></tr></thead>
            <tbody>
              ${switches.length === 0 ? `<tr><td colspan="5" style="text-align:center;padding:24px" class="muted">当前客户暂无交换机设备</td></tr>` :
                switches.map(d => `
                  <tr>
                    <td><input type="checkbox" class="sw-chk" data-id="${esc(d.id)}" ${d.ssh_user ? "checked" : ""} /></td>
                    <td><strong>${esc(d.name)}</strong></td>
                    <td class="mono">${esc(d.ip)}</td>
                    <td>${esc(d.vendor || "通用")} ${esc(d.model || "")}</td>
                    <td>${d.ssh_user ? `<span class="badge badge-healthy">${esc(d.ssh_user)}</span>` : `<span class="badge badge-warning">未配置</span>`}</td>
                  </tr>`).join("")}
            </tbody>
          </table>
        </div>
        ${state.activeSwitchJob ? renderDiagJobCard(state.activeSwitchJob) : ""}
        ${renderDiagHistoryTable(["switch_support_collect"], "已抓取的交换机 Support 批次")}
      ` : ""}
    </div>
  `;

  root.querySelectorAll("[data-dtab]").forEach(btn => {
    btn.onclick = () => { state.diagTab = btn.dataset.dtab; renderDiag(root); };
  });

  if (state.diagTab === "import") {
    let pickedFiles = [];
    const dz = document.getElementById("diag-dropzone");
    const fi = document.getElementById("diag-file-input");
    const upBtn = document.getElementById("diag-upload-btn");
    const hint = document.getElementById("diag-picked-files");
    const setFiles = (flist) => {
      pickedFiles = [...flist];
      hint.textContent = pickedFiles.length ? `已选择 ${pickedFiles.length} 个文件：${pickedFiles.map(f => `${f.name} (${fmtSize(f.size)})`).join("，")}` : "";
      upBtn.disabled = !pickedFiles.length;
    };
    dz.onclick = () => fi.click();
    fi.onchange = () => setFiles(fi.files);
    dz.addEventListener("dragover", e => { e.preventDefault(); dz.classList.add("dragover"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", e => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (e.dataTransfer?.files?.length) setFiles(e.dataTransfer.files);
    });

    upBtn.onclick = async () => {
      if (!pickedFiles.length) return;
      upBtn.disabled = true;
      upBtn.textContent = "上传解析中...";
      const fd = new FormData();
      fd.append("customer_name", state.currentCustomer);
      fd.append("auto_analyze", String(document.getElementById("diag-auto-report").checked));
      fd.append("use_ai", String(document.getElementById("diag-use-ai").checked));
      fd.append("inspector_name", document.getElementById("diag-inspector").value.trim() || "运维工程师");
      for (const f of pickedFiles) fd.append("files", f);
      try {
        const res = await api("/api/diag/import-upload", { method: "POST", body: fd });
        state.lastImportResult = res;
        toast(`解析完成：共 ${res.parsed_count} 台设备/集群` + (res.report ? "，已生成 MD 报告" : ""));
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderDiag(root);
      } catch (err) {
        toast(err.message, "err");
        upBtn.disabled = false;
        upBtn.textContent = "上传并解析分析";
      }
    };

    const browseBtn = document.getElementById("diag-browse-btn");
    if (browseBtn) {
      browseBtn.onclick = () => {
        openDiagPathPickerModal((chosenPaths) => {
          const ta = document.getElementById("diag-local-paths");
          if (!ta || !chosenPaths.length) return;
          const existing = ta.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
          const merged = [...existing];
          for (const p of chosenPaths) {
            if (!merged.includes(p)) merged.push(p);
          }
          ta.value = merged.join("\n");
          toast(`已添加 ${chosenPaths.length} 个本地路径`, "ok");
        });
      };
    }

    document.getElementById("diag-local-btn").onclick = async (e) => {
      const paths = document.getElementById("diag-local-paths").value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      if (!paths.length) return toast("请输入至少一个本机文件或文件夹路径", "warn");
      e.target.disabled = true;
      e.target.textContent = "正在解析...";
      try {
        const res = await api("/api/diag/import-local", {
          method: "POST",
          json: {
            customer_name: state.currentCustomer,
            paths,
            auto_analyze: document.getElementById("diag-auto-report").checked,
            use_ai: document.getElementById("diag-use-ai").checked,
            inspector_name: document.getElementById("diag-inspector").value.trim() || "运维工程师",
          },
        });
        state.lastImportResult = res;
        toast(`本地导入解析完成：共 ${res.parsed_count} 份` + (res.report ? "，已生成 MD 报告" : ""));
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderDiag(root);
      } catch (err) {
        toast(err.message, "err");
        e.target.disabled = false;
        e.target.textContent = "从本地路径导入分析";
      }
    };

    root.querySelectorAll("[data-open-diag-studio]").forEach(b => {
      b.onclick = () => openReportStudio(b.dataset.openDiagStudio);
    });
    const goRep = document.getElementById("diag-go-rep");
    if (goRep) goRep.onclick = () => switchView("reports");
    const goLog = document.getElementById("diag-go-log");
    if (goLog) goLog.onclick = () => switchView("logs");
  }

  if (state.diagTab === "oob") {
    document.getElementById("oob-start-btn").onclick = async () => {
      const ids = [...root.querySelectorAll(".oob-chk:checked")].map(x => x.dataset.id);
      if (!ids.length) return toast("请至少勾选一台服务器", "warn");
      try {
        const res = await api("/api/diag/collect-oob", {
          method: "POST",
          json: {
            customer_name: state.currentCustomer,
            device_ids: ids,
            custom_action_uri: document.getElementById("oob-custom-uri").value.trim(),
            timeout: Number(document.getElementById("oob-timeout").value || 180),
            include_plaintext_fallback: document.getElementById("oob-fallback").checked,
            auto_analyze: document.getElementById("oob-auto-rep").checked,
          },
        });
        state.activeOobJob = res.job;
        toast("带外诊断抓取任务已启动", "info");
        renderDiag(root);
        pollDiagJob(res.job.job_id, "oob");
      } catch (err) { toast(err.message, "err"); }
    };
  }

  if (state.diagTab === "switch") {
    document.getElementById("sw-start-btn").onclick = async () => {
      const ids = [...root.querySelectorAll(".sw-chk:checked")].map(x => x.dataset.id);
      if (!ids.length) return toast("请至少勾选一台交换机", "warn");
      try {
        const res = await api("/api/diag/collect-switch", {
          method: "POST",
          json: {
            customer_name: state.currentCustomer,
            device_ids: ids,
            include_logfiles: document.getElementById("sw-logfiles").checked,
            timeout: Number(document.getElementById("sw-timeout").value || 180),
            auto_analyze: document.getElementById("sw-auto-rep").checked,
          },
        });
        state.activeSwitchJob = res.job;
        toast("交换机 Support 日志抓取任务已启动", "info");
        renderDiag(root);
        pollDiagJob(res.job.job_id, "switch");
      } catch (err) { toast(err.message, "err"); }
    };
  }

  const delLast = document.getElementById("diag-del-last");
  if (delLast) {
    delLast.onclick = async () => {
      const rel = delLast.dataset.rel;
      if (!rel) return;
      const ok = await confirmDialog({ title: "确认删除导入批次", message: `确定删除本次导入批次 ${rel}？删除后不可恢复。`, confirmText: "确认删除" });
      if (!ok) return;
      try {
        await api("/api/logs/delete", {
          method: "POST",
          json: { customer_name: state.currentCustomer, entries: [rel] },
        });
        state.lastImportResult = null;
        toast("已删除本次导入批次");
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderDiag(root);
      } catch (err) { toast(err.message, "err"); }
    };
  }
  root.querySelectorAll("[data-diag-go-logs]").forEach(b => {
    b.onclick = () => switchView("logs");
  });
  root.querySelectorAll("[data-diag-del-run]").forEach(b => {
    b.onclick = async () => {
      const rel = b.dataset.diagDelRun;
      const ok = await confirmDialog({ title: "确认删除诊断批次", message: `确定删除诊断批次 ${rel}？删除后不可恢复。`, confirmText: "确认删除" });
      if (!ok) return;
      try {
        await api("/api/logs/delete", {
          method: "POST",
          json: { customer_name: state.currentCustomer, entries: [rel] },
        });
        if (state.lastImportResult && (state.lastImportResult.log_dir || "").endsWith(rel)) {
          state.lastImportResult = null;
        }
        toast("诊断批次已删除");
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderDiag(root);
      } catch (err) { toast(err.message, "err"); }
    };
  });
}

function renderDiagHistoryTable(sources, title) {
  const srcSet = new Set(sources);
  const runs = (state.logs || []).filter(r => srcSet.has(r.source || ""));
  if (!runs.length) return "";
  return `
    <div style="margin-top:18px;padding-top:14px;border-top:1px solid var(--border)">
      <h3 style="font-size:13.5px;margin:0 0 10px">${esc(title)}（${runs.length} 批）</h3>
      <div class="table-wrap">
        <table>
          <thead><tr><th>时间</th><th>数量</th><th>目录</th><th style="width:150px">操作</th></tr></thead>
          <tbody>
            ${runs.map(r => `
              <tr>
                <td class="mono">${esc(r.date_str)} ${esc(r.time_str.replace(/-/g, ":"))}</td>
                <td>${r.total} 项（成功 ${r.succeeded} / 失败 ${r.failed}）</td>
                <td class="mono muted" style="font-size:11.5px">${esc(r.log_dir)}</td>
                <td style="white-space:nowrap">
                  <button class="btn btn-sm" data-diag-go-logs="1">查看日志</button>
                  <button class="btn btn-sm btn-danger" data-diag-del-run="${esc(r.rel_path)}">删除</button>
                </td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
    </div>`;
}

function renderDiagImportResult(res) {
  const rep = res.report;
  const relPath = (res.date_str && res.time_str) ? `${res.date_str}/${res.time_str}` : (res.log_dir || "").replace(/\\/g, "/").split("/").slice(-2).join("/");
  return `
    <div style="margin-top:18px;padding:14px 16px;border:1px solid var(--border);border-radius:8px;background:var(--surface-2)">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">
        <div>
          <strong>导入解析结果（共 ${res.parsed_count} 项${res.error_count ? `，失败 ${res.error_count} 项` : ""}）</strong>
          <div class="muted mono" style="font-size:11.5px">${esc(res.log_dir)}</div>
        </div>
        <div class="toolbar-group">
          <button class="btn btn-sm" id="diag-go-log">查看归集日志</button>
          ${rep && rep.json_file ? `<button class="btn btn-sm btn-primary" data-open-diag-studio="${esc(rep.json_file)}">进入 MD 排版</button>` : ""}
          <button class="btn btn-sm" id="diag-go-rep">报告列表</button>
          ${relPath ? `<button class="btn btn-sm btn-danger" id="diag-del-last" data-rel="${esc(relPath)}">删除本批</button>` : ""}
        </div>
      </div>
      ${rep ? `<div style="margin-bottom:10px;font-size:13px">总体结论：<strong>${esc(rep.overall_status)}</strong>（正常 ${rep.stats?.healthy || 0} / 警告 ${rep.stats?.warning || 0} / 严重 ${rep.stats?.critical || 0} / 未知 ${rep.stats?.unknown || 0}）</div>` : ""}
      <div class="table-wrap">
        <table>
          <thead><tr><th>设备/集群</th><th>类型 / 厂家</th><th>型号</th><th>序列号</th><th>识别格式</th><th>解析状态</th></tr></thead>
          <tbody>
            ${(res.devices || []).map(d => `
              <tr>
                <td><strong>${esc(d.device_name)}</strong>${d.ip && d.ip !== "-" ? `<div class="muted mono" style="font-size:11px">${esc(d.ip)}</div>` : ""}</td>
                <td>${esc(TYPE_LABELS[d.device_type] || d.device_type)} · ${esc(d.vendor || "-")}</td>
                <td>${esc(d.model || "-")}</td>
                <td class="mono">${esc(d.serial_number || "-")}</td>
                <td><span class="badge badge-info">${esc(FORMAT_LABELS[d.source_format] || d.source_format || "-")}</span></td>
                <td><span class="badge badge-${d.status}">${RUN_LABELS[d.status] || d.status}</span>${d.error ? ` <span class="muted" style="font-size:11.5px">${esc(d.error)}</span>` : ""}</td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
      ${(res.errors || []).length ? `<div class="muted" style="margin-top:8px;font-size:12px;color:var(--danger)">解析失败：${res.errors.map(e => `${esc(e.file)} (${esc(e.error)})`).join("；")}</div>` : ""}
    </div>`;
}

function renderDiagJobCard(job) {
  const pct = job.total ? Math.round((job.completed / job.total) * 100) : 0;
  return `
    <div style="margin-top:16px;padding:14px 16px;border:1px solid var(--border);border-radius:8px;background:var(--surface-2)">
      <div style="display:flex;justify-content:space-between;font-size:13px;margin-bottom:6px">
        <strong>抓取进度 · ${job.status === "completed" ? "已完成" : "执行中"}</strong>
        <span class="mono">${job.completed}/${job.total} (成功 ${job.succeeded} / 失败 ${job.failed})</span>
      </div>
      <div class="progress-track" style="margin-bottom:10px"><div class="progress-fill" style="width:${pct}%"></div></div>
      ${job.error ? `<div class="badge badge-warning" style="margin-bottom:8px">${esc(job.error)}</div>` : ""}
      ${job.report_result ? `<div class="badge badge-healthy" style="margin-bottom:8px">已生成报告：${esc(job.report_result.report_dir)}</div>` : ""}
      <div class="table-wrap">
        <table>
          <thead><tr><th>设备</th><th>IP</th><th>状态</th><th>说明</th></tr></thead>
          <tbody>
            ${(job.devices || []).map(d => `
              <tr>
                <td><strong>${esc(d.device_name)}</strong></td>
                <td class="mono">${esc(d.ip)}</td>
                <td><span class="badge badge-${d.status}">${RUN_LABELS[d.status] || d.status}</span></td>
                <td style="font-size:12px">${esc(d.note || "-")}</td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
    </div>`;
}

function pollDiagJob(jobId, kind) {
  const timer = setInterval(async () => {
    try {
      const res = await api(`/api/diag/jobs/${jobId}`);
      if (kind === "oob") state.activeOobJob = res.job;
      else state.activeSwitchJob = res.job;
      if (state.view === "diag") renderDiag(document.getElementById("view-root"));
      if (res.job.status === "completed") {
        clearInterval(timer);
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        toast("诊断日志抓取任务已完成", res.job.failed ? "warn" : "ok");
        if (state.view === "diag") renderDiag(document.getElementById("view-root"));
      }
    } catch { clearInterval(timer); }
  }, 1500);
}

function openPolishModal(title, relPath, onDone = null) {
  const ai = (state.settings && state.settings.ai) || {};
  const aiReady = !!ai.enabled;
  openModal(
    `AI 润色报告 · ${title}`,
    `<div class="form-grid">
      <div class="field span-2">
        <div style="padding:9px 12px;border-radius:7px;border:1px solid var(--border);background:var(--surface-2);font-size:12.5px;line-height:1.5">
          ${aiReady
            ? `当前模型：<strong>${esc(ai.model || "-")}</strong>。润色仅优化总结与处理建议措辞，<strong>严禁篡改实测指标或把严重故障降级为正常</strong>，完成后自动重写 .json / .md（已输出过的 .docx 会同步刷新）。`
            : `<span style="color:var(--warning)"><strong>提示：</strong>AI 大模型尚未启用，请先前往「系统与模版设置」开启 AI 并配置 API Key 后再执行润色。</span>`}
        </div>
      </div>
      <div class="field span-2">
        <label>润色要求（可选）</label>
        <textarea id="pol-prompt" rows="3" placeholder="例如：语言更加简练正式，突出需优先处理的存储容量与硬件故障风险，适合汇报客户管理层。"></textarea>
      </div>
    </div>`,
    [
      ...(aiReady ? [] : [{ label: "去系统设置", cls: "btn-teal", onClick: () => { closeModal(); switchView("settings"); } }]),
      { label: "取消" },
      {
        label: "开始 AI 润色", cls: "btn-primary", onClick: async (btn) => {
          if (!aiReady) return toast("请先在系统设置中启用 AI 大模型", "warn");
          btn.disabled = true;
          btn.textContent = "润色中...";
          try {
            const res = await api("/api/reports/polish", {
              method: "POST",
              json: {
                customer_name: state.currentCustomer,
                path: relPath,
                custom_prompt: document.getElementById("pol-prompt").value.trim(),
              },
            });
            closeModal();
            toast(`AI 润色完成（${res.report.ai_model_info || "已更新 Markdown 报告"}）`);
            await loadCustomerData(state.currentCustomer);
            if (onDone) onDone();
            else renderReports(document.getElementById("view-root"));
          } catch (err) {
            toast(err.message, "err");
            btn.disabled = false;
            btn.textContent = "开始 AI 润色";
          }
        }
      },
    ]
  );
}

// ---------- View 6: Reports (Single + Multi-Batch Merge + MD Preview/Export) ----------
function openMarkdownPreview(title, relPath) {
  openModal(
    `Markdown 报告预览 · ${title}`,
    `<div class="muted" style="padding:20px;text-align:center">正在加载...</div>`,
    [
      { label: "下载 Markdown (.md)", cls: "btn-primary", onClick: () => downloadFile(`/api/customers/${enc(state.currentCustomer)}/reports/download?path=${enc(relPath)}`).catch(e => toast(e.message, "err")) },
      { label: "关闭" },
    ],
    true
  );
  api(`/api/customers/${enc(state.currentCustomer)}/reports/content?path=${enc(relPath)}`)
    .then(res => {
      const body = document.getElementById("modal-body");
      if (body) body.innerHTML = `<div class="md-preview">${renderMarkdownSafe(res.content || "")}</div>`;
    })
    .catch(err => {
      const body = document.getElementById("modal-body");
      if (body) body.innerHTML = `<div class="auth-err">${esc(err.message)}</div>`;
    });
}

function _calcSelectedBatchSpanDays() {
  const dates = [...state.selectedReportBatches]
    .map(k => k.split("|")[0])
    .filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d))
    .map(d => new Date(`${d}T00:00:00`).getTime())
    .filter(t => !Number.isNaN(t));
  if (dates.length < 2) return 0;
  return Math.round((Math.max(...dates) - Math.min(...dates)) / 86400000);
}

function renderReports(root) {
  if (!state.currentCustomer) {
    setHeader("巡检报告", "");
    root.innerHTML = `<div class="card empty-state"><h3>请先创建并选择客户</h3></div>`;
    return;
  }
  setHeader("巡检报告", `data/${state.currentCustomer}/report/<日期>/`);

  const activeLogs = state.logs.filter(r => !r.archived);
  const batchKeys = activeLogs.map(r => `${r.date_str}|${r.time_str}`);
  for (const k of [...state.selectedReportBatches]) {
    if (!batchKeys.includes(k)) state.selectedReportBatches.delete(k);
  }
  const selCount = state.selectedReportBatches.size;
  const spanDays = _calcSelectedBatchSpanDays();
  const spanExceeded = selCount > 1 && spanDays > 15;

  root.innerHTML = `
    <div class="card">
      <div class="toolbar">
        <div>
          <h2 class="card-title">生成巡检报告（支持多批次合并 · 相差 ≤ 15 天）</h2>
          <p class="card-subtitle">勾选 1 批生成单次报告；勾选 2 批及以上将自动合并去重（日期跨度不得超过 15 天，重复设备取最新结果）。Word 仅作为最终输出，请通过「MD 排版」自定义板块与忽略项。</p>
        </div>
        <div class="toolbar-group">
          <label style="font-size:12.5px"><input type="checkbox" id="rep-show-arch" ${state.showArchivedReports ? "checked" : ""} /> 显示已归档 (&gt;30天)</label>
          <button class="btn btn-sm" id="rep-archive-btn">归档&gt;30天记录</button>
          <button class="btn btn-teal" id="rep-manual-tpl-btn" title="生成一份全健康的 MD 报告模版并直接进入排版工作台，微调后输出 Word">生成健康 MD 模版并排版</button>
          <button class="btn btn-primary" id="rep-new-btn" ${activeLogs.length && !spanExceeded ? "" : "disabled"}>${selCount > 1 ? `合并生成报告 (${selCount} 批)` : (selCount === 1 ? "生成所选批次报告" : "选择批次生成报告")}</button>
        </div>
      </div>

      ${spanExceeded ? `<div class="span-warn-box">所选巡检批次的日期跨度为 <strong>${spanDays} 天</strong>，超过了多批次合并允许的最大上限（<strong>15 天</strong>）。请取消部分较早/较晚的批次后再生成。</div>` : ""}

      ${activeLogs.length ? `
      <div style="margin-top:12px">
        <div class="toolbar" style="margin-bottom:8px">
          <div class="toolbar-group">
            <button class="btn btn-sm" id="rep-batch-all">全选批次</button>
            <button class="btn btn-sm" id="rep-batch-inv">反选</button>
            <button class="btn btn-sm" id="rep-batch-clr">清空</button>
          </div>
          <span class="muted" style="font-size:12px">已选 ${selCount} / ${activeLogs.length} 个活跃批次${selCount > 1 ? `（跨度 ${spanDays} 天）` : ""}</span>
        </div>
        <div class="table-wrap" style="max-height:220px;overflow-y:auto">
          <table>
            <thead>
              <tr>
                <th style="width:36px">选</th>
                <th>批次日期</th>
                <th>批次时间</th>
                <th>来源</th>
                <th>设备数</th>
                <th>结果统计</th>
              </tr>
            </thead>
            <tbody>
              ${activeLogs.map(r => {
                const key = `${r.date_str}|${r.time_str}`;
                return `
                  <tr>
                    <td><input type="checkbox" class="rep-batch-chk" data-key="${esc(key)}" ${state.selectedReportBatches.has(key) ? "checked" : ""} /></td>
                    <td class="mono">${esc(r.date_str)}</td>
                    <td class="mono">${esc(r.time_str.replace(/-/g, ":"))}</td>
                    <td>${esc(r.source || "在线巡检")}</td>
                    <td>${r.total || 0} 台</td>
                    <td class="muted" style="font-size:12px">成功 ${r.succeeded || 0} / 部分 ${r.partial || 0} / 失败 ${r.failed || 0}</td>
                  </tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>` : ""}
    </div>

    ${state.reports.length === 0 ? `<div class="card empty-state"><h3>暂无巡检报告</h3><p>勾选上方巡检批次生成报告，或点击「生成健康 MD 模版并排版」快速创建。</p></div>` :
      state.reports.map(r => {
        const st = r.stats || {};
        const overallCls = st.critical > 0 ? "badge-critical" : (st.warning > 0 ? "badge-warning" : "badge-healthy");
        const merged = r.merged_batches || [];
        return `
          <div class="card">
            <div class="card-header">
              <div>
                <h3 class="card-title">${esc(r.title)} ${r.archived ? `<span class="badge badge-unknown">已归档</span>` : ""} ${r.source === "manual_template" ? `<span class="badge badge-info">健康模版</span>` : ""}</h3>
                <div class="muted mono" style="font-size:11.5px;margin-top:3px">${esc(r.report_dir)} · ${esc(r.generated_at)}${merged.length > 1 ? ` · 合并 ${merged.length} 批` : ""}</div>
              </div>
              <div class="toolbar-group">
                <span class="badge ${overallCls}">${esc(r.overall_status)}</span>
              </div>
            </div>
            <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px">
              <span class="badge badge-info">共 ${st.total || 0} 台</span>
              <span class="badge badge-healthy">正常 ${st.healthy || 0}</span>
              <span class="badge badge-warning">告警 ${st.warning || 0}</span>
              <span class="badge badge-critical">严重 ${st.critical || 0}</span>
              ${st.unknown ? `<span class="badge badge-unknown">采集失败 ${st.unknown}</span>` : ""}
              ${st.ignored_issues ? `<span class="badge badge-proto">已忽略/误报 ${st.ignored_issues}</span>` : ""}
            </div>
            <p style="margin:0 0 12px;line-height:1.6">${esc(r.executive_summary)}</p>
            <div class="toolbar-group">
              ${r.json_file ? `<button class="btn btn-primary btn-sm" data-open-studio="${esc(r.json_file)}">MD 排版 / 输出 Word</button>` : ""}
              ${r.docx_file ? `<button class="btn btn-sm" data-dl-rep="${esc(r.docx_file)}">输出 Word (.docx)</button>` : ""}
              ${r.md_file ? `<button class="btn btn-teal btn-sm" data-preview-md="${esc(r.md_file)}" data-preview-title="${esc(r.title)}">预览 MD</button>` : ""}
              ${r.md_file ? `<button class="btn btn-sm" data-dl-rep="${esc(r.md_file)}">下载 MD</button>` : ""}
              ${r.json_file ? `<button class="btn btn-sm btn-polish" data-polish-rep="${esc(r.json_file)}" data-polish-title="${esc(r.title)}">${r.ai_polished ? "再次 AI 润色" : "AI 润色"}</button>` : ""}
              ${r.ai_polished ? `<span class="badge badge-info" title="${esc(r.polished_at || "")}">已润色</span>` : ""}
              <button class="btn btn-danger btn-sm" data-del-rep="${esc(r.json_file || r.docx_file || r.md_file)}" data-del-rep-title="${esc(r.title)}" style="margin-left:auto">删除报告</button>
            </div>
          </div>`;
      }).join("")}
  `;

  const repShowArch = document.getElementById("rep-show-arch");
  if (repShowArch) {
    repShowArch.onchange = async () => {
      state.showArchivedReports = repShowArch.checked;
      await loadCustomerData(state.currentCustomer);
      renderReports(root);
    };
  }
  const repArchBtn = document.getElementById("rep-archive-btn");
  if (repArchBtn) {
    repArchBtn.onclick = async () => {
      try {
        const res = await api(`/api/customers/${enc(state.currentCustomer)}/archive`, { method: "POST", json: { days: 30 } });
        toast(`归档完成：日志批次 ${res.archived_runs} 个、报告 ${res.archived_reports} 份`);
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderReports(root);
      } catch (err) { toast(err.message, "err"); }
    };
  }

  root.querySelectorAll(".rep-batch-chk").forEach(chk => {
    chk.onchange = () => {
      if (chk.checked) state.selectedReportBatches.add(chk.dataset.key);
      else state.selectedReportBatches.delete(chk.dataset.key);
      renderReports(root);
    };
  });
  const btnAll = document.getElementById("rep-batch-all");
  if (btnAll) btnAll.onclick = () => { batchKeys.forEach(k => state.selectedReportBatches.add(k)); renderReports(root); };
  const btnInv = document.getElementById("rep-batch-inv");
  if (btnInv) btnInv.onclick = () => {
    batchKeys.forEach(k => {
      if (state.selectedReportBatches.has(k)) state.selectedReportBatches.delete(k);
      else state.selectedReportBatches.add(k);
    });
    renderReports(root);
  };
  const btnClr = document.getElementById("rep-batch-clr");
  if (btnClr) btnClr.onclick = () => { state.selectedReportBatches.clear(); renderReports(root); };

  document.getElementById("rep-manual-tpl-btn").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "正在生成模版...";
    try {
      const res = await api(`/api/customers/${enc(state.currentCustomer)}/reports/manual-template`, {
        method: "POST",
        json: {},
      });
      toast(`已生成健康巡检 MD 模版，正在打开排版工作台`);
      await loadCustomersOnly();
      await loadCustomerData(state.currentCustomer);
      if (res.report && res.report.json_file) {
        await openReportStudio(res.report.json_file);
      } else {
        renderReports(root);
      }
    } catch (err) {
      toast(err.message, "err");
      btn.disabled = false;
      btn.textContent = "生成健康 MD 模版并排版";
    }
  };
  document.getElementById("rep-new-btn").onclick = () => {
    if (!activeLogs.length) return;
    if (spanExceeded) return toast(`多批次日期相差 ${spanDays} 天，不能超过 15 天`, "err");
    const selected = [...state.selectedReportBatches];
    if (selected.length > 0) {
      openAnalyzeModal(null, null, selected);
    } else {
      openAnalyzeModal(activeLogs[0].date_str, activeLogs[0].time_str);
    }
  };
  root.querySelectorAll("[data-open-studio]").forEach(b => {
    b.onclick = () => openReportStudio(b.dataset.openStudio);
  });
  root.querySelectorAll("[data-preview-md]").forEach(b => {
    b.onclick = () => openMarkdownPreview(b.dataset.previewTitle || "", b.dataset.previewMd);
  });
  root.querySelectorAll("[data-polish-rep]").forEach(b => {
    b.onclick = () => openPolishModal(b.dataset.polishTitle || "", b.dataset.polishRep);
  });
  root.querySelectorAll("[data-dl-rep]").forEach(b => {
    b.onclick = () => downloadFile(`/api/customers/${enc(state.currentCustomer)}/reports/download?path=${enc(b.dataset.dlRep)}`).catch(e => toast(e.message, "err"));
  });
  root.querySelectorAll("[data-del-rep]").forEach(b => {
    b.onclick = async () => {
      const p = b.dataset.delRep;
      const title = b.dataset.delRepTitle || p;
      if (!p) return;
      const ok = await confirmDialog({
        title: "确认删除巡检报告",
        message: `确定删除报告「${title}」（含关联的 .docx / .md / .json）？删除后不可恢复。`,
        confirmText: "确认删除",
      });
      if (!ok) return;
      try {
        await api("/api/reports/delete", {
          method: "POST",
          json: { customer_name: state.currentCustomer, path: p },
        });
        toast("巡检报告已删除");
        await loadCustomersOnly();
        await loadCustomerData(state.currentCustomer);
        renderReports(root);
      } catch (err) { toast(err.message, "err"); }
    };
  });
}

// ---------- View 7: Settings & Templates ----------
function renderSettings(root) {
  setHeader("系统与模版设置", `配置目录：data/_system/settings.json`);
  const s = state.settings || { ai: {} };
  const ai = s.ai || {};
  const ipmi = state.ipmiStatus || {};

  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">AI 大模型分析配置</h2>
            <p class="card-subtitle">支持 OpenAI 兼容协议（DeepSeek / 通义千问 / 智谱 / 本地 Ollama / vLLM）</p>
          </div>
          <button class="btn btn-sm" id="set-ai-test">测试连接</button>
        </div>

        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
          ${Object.entries(AI_PRESETS).map(([k, p]) => `<button class="btn btn-sm" data-ai-preset="${k}">${esc(p.label)}</button>`).join("")}
        </div>

        <div class="form-grid">
          <div class="field span-2">
            <label><input type="checkbox" id="ai-enabled" ${ai.enabled ? "checked" : ""} /> 启用大模型 AI 分析（关闭或调用失败时自动回退本地规则引擎）</label>
          </div>
          <div class="field span-2">
            <label>API Base URL</label>
            <input type="url" id="ai-url" value="${esc(ai.base_url || "")}" placeholder="https://api.deepseek.com/v1" />
          </div>
          <div class="field">
            <label>模型名称 (Model)</label>
            <input type="text" id="ai-model" value="${esc(ai.model || "")}" placeholder="deepseek-chat" />
          </div>
          <div class="field">
            <label>API Key ${ai.has_api_key ? `<span class="badge badge-healthy">已保存 ${esc(ai.api_key_masked)}</span>` : ""}</label>
            <input type="password" id="ai-key" placeholder="${ai.has_api_key ? "留空则保留已保存的 Key" : "sk-..."}" />
          </div>
          <div class="field">
            <label>温度 (Temperature)</label>
            <input type="number" id="ai-temp" min="0" max="1.5" step="0.1" value="${ai.temperature ?? 0.2}" />
          </div>
          <div class="field">
            <label>请求超时 (秒)</label>
            <input type="number" id="ai-timeout" min="10" max="300" value="${ai.timeout || 90}" />
          </div>
          <div class="field span-2">
            <label>系统提示词 (System Prompt)</label>
            <textarea id="ai-prompt" rows="4">${esc(ai.system_prompt || "")}</textarea>
          </div>
        </div>
      </div>

      <div style="display:flex;flex-direction:column;gap:16px">
        <div class="card">
          <div class="card-header"><h2 class="card-title">通用与协议运行环境</h2></div>
          <div class="form-grid">
            <div class="field span-2">
              <label>IPMI 执行后端检测</label>
              <div style="padding:8px 10px;border-radius:7px;background:var(--surface-2);border:1px solid var(--border);font-size:12.5px">
                当前启用：<strong>${esc(ipmi.active_backend || "none")}</strong>
                ${ipmi.ipmitool_available ? `（外部程序：${esc(ipmi.ipmitool_path)}）` : `（未检测到外部 ipmitool.exe，${ipmi.pyghmi_available ? "已自动启用内置纯 Python pyghmi" : "请安装 ipmitool 或 pyghmi"}）`}
              </div>
            </div>
            <div class="field span-2">
              <label>外部 ipmitool.exe 路径（可选）</label>
              <input type="text" id="set-ipmitool" value="${esc(s.ipmitool_path || "")}" placeholder="留空自动检测 PATH，无则回退内置 pyghmi" />
            </div>
            <div class="field">
              <label>默认巡检执行人</label>
              <input type="text" id="set-inspector" value="${esc(s.default_inspector_name || "运维工程师")}" />
            </div>
            <div class="field">
              <label>报告单位 / 部门名称</label>
              <input type="text" id="set-org" value="${esc(s.org_name || "IT 基础设施运维中心")}" />
            </div>
            <div class="field">
              <label>默认并发数</label>
              <input type="number" id="set-conc" min="1" max="30" value="${s.default_concurrency || 5}" />
            </div>
            <div class="field">
              <label>默认超时(秒)</label>
              <input type="number" id="set-timeout" min="5" max="180" value="${s.default_timeout || 25}" />
            </div>
            <div class="field">
              <label>监听地址 (Listen Host)</label>
              <input type="text" id="set-host" value="${esc(s.listen_host || "127.0.0.1")}" placeholder="127.0.0.1 或 0.0.0.0" />
            </div>
            <div class="field">
              <label>监听端口 (Listen Port)</label>
              <input type="number" id="set-port" min="1" max="65535" value="${s.listen_port || 8999}" />
            </div>
            <div class="field span-2 muted" style="font-size:12px">
              修改监听地址/端口后需重启服务生效；默认端口为 <strong>8999</strong>。命令行 <code>--host / --port</code> 或环境变量 <code>INSPECTTOOL_PORT</code> 可临时覆盖。
            </div>
            <div class="field span-2">
              <label><input type="checkbox" id="set-redact" ${s.redact_secrets_in_logs !== false ? "checked" : ""} /> 巡检原始日志中自动隐藏账号密码</label>
            </div>
          </div>
          <div style="margin-top:14px;display:flex;justify-content:flex-end">
            <button class="btn btn-primary" id="set-save-btn">保存所有设置</button>
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h2 class="card-title">品牌外观（自定义工具名称与 LOGO）</h2></div>
          <div class="form-grid">
            <div class="field"><label>工具名称</label><input type="text" id="set-app-title" value="${esc(s.app_title || "InspectTool")}" placeholder="InspectTool" /></div>
            <div class="field"><label>副标题</label><input type="text" id="set-app-subtitle" value="${esc(s.app_subtitle || "机房设备巡检平台")}" placeholder="机房设备巡检平台" /></div>
            <div class="field span-2">
              <label>平台与报告封面 LOGO（PNG / JPG / WEBP，≤ 2 MB）</label>
              <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
                <div class="brand-logo-preview" id="set-logo-preview">
                  ${state.brand && state.brand.has_logo && state.brand.logo_url
                    ? `<img src="${esc(state.brand.logo_url)}" alt="logo" />`
                    : `<span class="muted" style="font-size:11px">默认图标</span>`}
                </div>
                <div class="toolbar-group">
                  <button type="button" class="btn btn-sm btn-primary" id="set-logo-up">上传新 LOGO</button>
                  <input type="file" id="set-logo-file" accept=".png,.jpg,.jpeg,.webp" style="display:none" />
                  <button type="button" class="btn btn-sm" id="set-logo-reset" ${state.brand && state.brand.has_logo ? "" : "disabled"}>恢复默认图标</button>
                </div>
              </div>
              <div class="muted" style="font-size:11.5px;margin-top:4px">修改工具名称/副标题后点击上方「保存所有设置」生效；LOGO 上传后立即生效，同步用于登录页、侧边栏和报告封面。</div>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h2 class="card-title">安全、关于与版本信息</h2></div>
          <div style="font-size:13px;line-height:1.8">
            <div><strong>软件版本：</strong><span class="mono">v${esc(state.version)}</span></div>
            <div><strong>作者信息：</strong>${esc(state.author)}</div>
            <div><strong>版权声明：</strong>${esc(state.copyright)}</div>
            <div><strong>凭据加密：</strong>登录密码采用 <code>bcrypt</code> 单向加盐哈希；设备凭据与 API Key 采用 <code>Fernet</code> 对称加密（当前主密钥来源：${esc((state.keySource && state.keySource.label) || "本地密钥文件")}）。</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h2 class="card-title">设备导入模版管理</h2></div>
          <div style="display:flex;justify-content:space-between;align-items:center;padding:10px;border:1px solid var(--border);border-radius:7px;font-size:13px">
            <div><strong>设备导入 Excel 模版</strong><div class="muted mono" style="font-size:11.5px">templates/device_import_template.xlsx</div></div>
            <button class="btn btn-sm" id="tpl-dl-excel">下载</button>
          </div>
          <div class="muted" style="font-size:12px;margin-top:8px">提示：自 v0.4.0 起不再使用 Word 占位符模版；请在「巡检报告」→「MD 排版 / 输出 Word」中选择排版模版并输出交付版 Word。</div>
        </div>
      </div>
    </div>
  `;

  root.querySelectorAll("[data-ai-preset]").forEach(b => {
    b.onclick = () => {
      const p = AI_PRESETS[b.dataset.aiPreset];
      if (!p) return;
      document.getElementById("ai-url").value = p.base_url;
      document.getElementById("ai-model").value = p.model;
      toast(`已填入 ${p.label} 地址与默认模型，请补充 API Key 后保存`);
    };
  });

  const saveFn = async () => {
    const payload = {
      ai: {
        enabled: document.getElementById("ai-enabled").checked,
        base_url: document.getElementById("ai-url").value.trim(),
        api_key: document.getElementById("ai-key").value.trim(),
        model: document.getElementById("ai-model").value.trim(),
        temperature: Number(document.getElementById("ai-temp").value || 0.2),
        timeout: Number(document.getElementById("ai-timeout").value || 90),
        max_raw_chars_per_device: (s.ai && s.ai.max_raw_chars_per_device) || 4500,
        system_prompt: document.getElementById("ai-prompt").value,
      },
      ipmitool_path: document.getElementById("set-ipmitool").value.trim(),
      app_title: (document.getElementById("set-app-title") || {}).value?.trim() || "InspectTool",
      app_subtitle: (document.getElementById("set-app-subtitle") || {}).value?.trim() || "机房设备巡检平台",
      listen_host: document.getElementById("set-host").value.trim() || "127.0.0.1",
      listen_port: Number(document.getElementById("set-port").value || 8999),
      default_inspector_name: document.getElementById("set-inspector").value.trim() || "运维工程师",
      default_concurrency: Number(document.getElementById("set-conc").value || 5),
      default_timeout: Number(document.getElementById("set-timeout").value || 25),
      org_name: document.getElementById("set-org").value.trim() || "IT 基础设施运维中心",
      redact_secrets_in_logs: document.getElementById("set-redact").checked,
    };
    const res = await api("/api/settings", { method: "PUT", json: payload });
    state.settings = res.settings;
    state.ipmiStatus = res.ipmi_status;
    if (res.brand && typeof applyBrandUI === "function") applyBrandUI(res.brand);
    updateStatusChips();
    toast("设置已保存");
    renderSettings(root);
  };

  document.getElementById("set-save-btn").onclick = () => saveFn().catch(e => toast(e.message, "err"));
  document.getElementById("set-ai-test").onclick = async () => {
    try {
      await saveFn();
      toast("正在测试 AI 连接...", "info");
      const res = await api("/api/settings/ai/test", { method: "POST" });
      toast(`AI 连接成功（${res.model}）：${res.reply}`);
    } catch (err) { toast(err.message, "err"); }
  };
  document.getElementById("tpl-dl-excel").onclick = () => downloadFile("/api/templates/device-excel").catch(e => toast(e.message, "err"));
  document.getElementById("set-logo-up").onclick = () => document.getElementById("set-logo-file").click();
  document.getElementById("set-logo-file").onchange = async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      const res = await api("/api/settings/logo", { method: "POST", body: fd });
      if (res.brand && typeof applyBrandUI === "function") applyBrandUI(res.brand);
      toast("自定义 LOGO 已更新");
      renderSettings(root);
    } catch (err) { toast(err.message, "err"); }
    e.target.value = "";
  };
  document.getElementById("set-logo-reset").onclick = async () => {
    const ok = await confirmDialog({ title: "恢复默认图标", message: "确定清除自定义 LOGO 并恢复默认图标？", confirmText: "确认恢复", danger: false });
    if (!ok) return;
    try {
      const res = await api("/api/settings/logo", { method: "DELETE" });
      if (res.brand && typeof applyBrandUI === "function") applyBrandUI(res.brand);
      toast("已恢复默认图标");
      renderSettings(root);
    } catch (err) { toast(err.message, "err"); }
  };
}

// ---------- Modals ----------
function openCustomerModal(existing = null) {
  const isEdit = !!existing;
  openModal(
    isEdit ? `编辑客户：${existing.name}` : "新建客户",
    `<div class="form-grid">
      <div class="field span-2"><label>客户名称*（作为 data/&lt;客户名称&gt; 目录名）</label><input type="text" id="mc-name" value="${esc(existing?.name || "")}" placeholder="如：某三甲医院数据中心" /></div>
      <div class="field"><label>维保开始日期</label><input type="date" id="mc-mstart" value="${esc(existing?.maintenance_start || "")}" /></div>
      <div class="field"><label>维保结束日期</label><input type="date" id="mc-mend" value="${esc(existing?.maintenance_end || "")}" /></div>
      <div class="field"><label>联系人</label><input type="text" id="mc-contact" value="${esc(existing?.contact || "")}" /></div>
      <div class="field"><label>机房位置</label><input type="text" id="mc-loc" value="${esc(existing?.location || "")}" /></div>
      <div class="field span-2"><label>备注说明</label><textarea id="mc-desc" rows="2">${esc(existing?.description || "")}</textarea></div>
    </div>`,
    [
      ...(isEdit ? [{
        label: "删除客户", cls: "btn-danger", onClick: () => {
          closeModal();
          openDeleteCustomerModal(existing);
        }
      }] : []),
      { label: "取消" },
      {
        label: isEdit ? "保存" : "创建客户", cls: "btn-primary", onClick: async () => {
          const name = document.getElementById("mc-name").value.trim();
          const body = {
            description: document.getElementById("mc-desc").value.trim(),
            contact: document.getElementById("mc-contact").value.trim(),
            location: document.getElementById("mc-loc").value.trim(),
            maintenance_start: document.getElementById("mc-mstart").value.trim(),
            maintenance_end: document.getElementById("mc-mend").value.trim(),
          };
          try {
            if (isEdit) {
              await api(`/api/customers/${enc(existing.name)}`, { method: "PUT", json: { new_name: name, ...body } });
              state.currentCustomer = name;
              toast("客户信息已更新");
            } else {
              await api("/api/customers", { method: "POST", json: { name, ...body } });
              state.currentCustomer = name;
              toast(`已创建客户「${name}」`);
            }
            closeModal();
            await loadCustomersOnly();
            syncCustomerSelect();
            await loadCustomerData(state.currentCustomer);
            renderView();
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ]
  );
}

function openDeviceModal(existing = null) {
  const isEdit = !!existing;
  const d = existing || { device_type: "server", vendor: "Dell", storage_family: "auto", preferred_protocols: [...DEFAULT_PROTOCOLS_BY_TYPE.server], api_port: 443, redfish_port: 443, ipmi_port: 623, ssh_port: 22, enabled: true };
  const protos = d.preferred_protocols && d.preferred_protocols.length ? d.preferred_protocols : (DEFAULT_PROTOCOLS_BY_TYPE[d.device_type] || ["ssh"]);
  openModal(
    isEdit ? `编辑设备：${d.name}` : "添加设备",
    `<div class="form-grid-3">
      <div class="section-label">基础信息</div>
      <div class="field"><label>设备名称*</label><input type="text" id="md-name" value="${esc(d.name || "")}" placeholder="SRV-WEB-01" /></div>
      <div class="field"><label>BMC / 带外 IP</label><input type="text" id="md-bmc" value="${esc(d.bmc_ip || d.ip || "")}" placeholder="可留空，后续再补填" /></div>
      <div class="field"><label>独立管理/业务 IP（选填）</label><input type="text" id="md-ip" value="${esc(d.ip && d.ip !== d.bmc_ip ? d.ip : "")}" placeholder="与带外同地址时留空" /></div>
      <div class="field"><label>设备类型</label><select id="md-type">${Object.entries(TYPE_LABELS).map(([k, v]) => `<option value="${k}" ${d.device_type === k ? "selected" : ""}>${v}</option>`).join("")}</select></div>
      <div class="field"><label>厂家</label><select id="md-vendor">${VENDORS.map(v => `<option value="${esc(v)}" ${d.vendor === v ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></div>
      <div class="field"><label>型号</label><input type="text" id="md-model" value="${esc(d.model || "")}" /></div>
      <div class="field"><label>序列号 (SN)</label><input type="text" id="md-sn" value="${esc(d.serial_number || "")}" /></div>
      <div class="field"><label>业务角色</label><input type="text" id="md-role" value="${esc(d.role || "")}" /></div>
      <div class="field"><label>机房/机柜位置</label><input type="text" id="md-loc" value="${esc(d.location || "")}" /></div>

      <div class="section-label">连接协议与账号密码（编辑时密码留空保持不变）</div>
      <div class="field span-2">
        <label>首选协议</label>
        <div style="display:flex;gap:14px;padding-top:6px;flex-wrap:wrap">
          <label><input type="checkbox" class="md-proto" value="api" ${protos.includes("api") ? "checked" : ""} /> REST API</label>
          <label><input type="checkbox" class="md-proto" value="redfish" ${protos.includes("redfish") ? "checked" : ""} /> Redfish</label>
          <label><input type="checkbox" class="md-proto" value="ipmi" ${protos.includes("ipmi") ? "checked" : ""} /> IPMI</label>
          <label><input type="checkbox" class="md-proto" value="ssh" ${protos.includes("ssh") ? "checked" : ""} /> SSH</label>
        </div>
      </div>
      <div class="field">
        <label>默认巡检指令集</label>
        <select id="md-tool">
          <option value="">自动按类型+厂家匹配</option>
          ${state.tools.map(t => `<option value="${esc(t.id)}" ${d.default_tool_id === t.id ? "selected" : ""}>${esc(t.name)} (${esc(t.protocol)})</option>`).join("")}
        </select>
      </div>

      <div class="field"><label>存储 API 系列（存储设备适用）</label><select id="md-storage-fam">${STORAGE_FAMILIES.map(([k, v]) => `<option value="${k}" ${(d.storage_family || "auto") === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></div>
      <div class="field"><label>存储 API 端口</label><input type="number" id="md-api-port" value="${d.api_port || 443}" placeholder="443 / DSM 3033 / CM 23451" /></div>
      <div class="field"><label>存储 API 用户名（留空复用 Redfish/SSH）</label><input type="text" id="md-api-user" value="${esc(d.api_user || "")}" /></div>
      <div class="field"><label>存储 API 密码 ${d.has_api_password ? "✓已设" : ""}</label><input type="password" id="md-api-pwd" placeholder="${d.has_api_password ? "留空保持原密码" : "留空复用 Redfish/SSH 密码"}" /></div>

      <div class="field"><label>Redfish 端口</label><input type="number" id="md-rf-port" value="${d.redfish_port || 443}" /></div>
      <div class="field"><label>Redfish 用户名</label><input type="text" id="md-rf-user" value="${esc(d.redfish_user || "")}" /></div>
      <div class="field"><label>Redfish 密码 ${d.has_redfish_password ? "✓已设" : ""}</label><input type="password" id="md-rf-pwd" placeholder="${d.has_redfish_password ? "留空保持原密码" : ""}" /></div>

      <div class="field"><label>IPMI 端口</label><input type="number" id="md-ipmi-port" value="${d.ipmi_port || 623}" /></div>
      <div class="field"><label>IPMI 用户名</label><input type="text" id="md-ipmi-user" value="${esc(d.ipmi_user || "")}" /></div>
      <div class="field"><label>IPMI 密码 ${d.has_ipmi_password ? "✓已设" : ""}</label><input type="password" id="md-ipmi-pwd" placeholder="${d.has_ipmi_password ? "留空保持原密码" : ""}" /></div>

      <div class="field"><label>SSH 端口</label><input type="number" id="md-ssh-port" value="${d.ssh_port || 22}" /></div>
      <div class="field"><label>SSH 用户名</label><input type="text" id="md-ssh-user" value="${esc(d.ssh_user || "")}" /></div>
      <div class="field"><label>SSH 密码 ${d.has_ssh_password ? "✓已设" : ""}</label><input type="password" id="md-ssh-pwd" placeholder="${d.has_ssh_password ? "留空保持原密码" : ""}" /></div>

      <div class="field"><label>Enable 密码（交换机可选）</label><input type="password" id="md-en-pwd" placeholder="${d.has_ssh_enable_password ? "留空保持原密码" : ""}" /></div>
      <div class="field span-2"><label>备注</label><input type="text" id="md-notes" value="${esc(d.notes || "")}" /></div>
      <div class="field span-3" id="md-check-box" style="display:none"></div>
    </div>`,
    [
      {
        label: "验证通讯", cls: "btn-teal", onClick: async (btn) => {
          const box = document.getElementById("md-check-box");
          const checkPayload = {
            device_id: isEdit ? d.id : null,
            name: document.getElementById("md-name").value.trim(),
            ip: document.getElementById("md-ip").value.trim(),
            bmc_ip: document.getElementById("md-bmc").value.trim(),
            device_type: document.getElementById("md-type").value,
            vendor: document.getElementById("md-vendor").value,
            preferred_protocols: [...document.querySelectorAll(".md-proto:checked")].map(x => x.value),
            storage_family: document.getElementById("md-storage-fam").value,
            api_port: Number(document.getElementById("md-api-port").value || 443),
            api_user: document.getElementById("md-api-user").value.trim(),
            api_password: document.getElementById("md-api-pwd").value,
            redfish_port: Number(document.getElementById("md-rf-port").value || 443),
            redfish_user: document.getElementById("md-rf-user").value.trim(),
            redfish_password: document.getElementById("md-rf-pwd").value,
            ipmi_port: Number(document.getElementById("md-ipmi-port").value || 623),
            ipmi_user: document.getElementById("md-ipmi-user").value.trim(),
            ipmi_password: document.getElementById("md-ipmi-pwd").value,
            ssh_port: Number(document.getElementById("md-ssh-port").value || 22),
            ssh_user: document.getElementById("md-ssh-user").value.trim(),
            ssh_password: document.getElementById("md-ssh-pwd").value,
            ssh_enable_password: document.getElementById("md-en-pwd").value,
            timeout: 12,
          };
          if (!checkPayload.bmc_ip && !checkPayload.ip) {
            return toast("请先填写 BMC / 带外 IP 或管理 IP", "warn");
          }
          btn.disabled = true;
          btn.textContent = "验证中...";
          if (box) {
            box.style.display = "block";
            box.innerHTML = `<div class="check-result-box">正在探测端口与认证信息...</div>`;
          }
          try {
            const res = await api(`/api/customers/${enc(state.currentCustomer)}/devices/check-one`, {
              method: "POST",
              json: checkPayload,
            });
            const r = res.result;
            const infoParts = [
              `<strong>${esc(CHECK_LABELS[r.status] || r.status)}</strong>`,
              r.protocol ? `协议：${esc(r.protocol)}` : "",
              r.elapsed_ms != null ? `耗时：${r.elapsed_ms}ms` : "",
              r.vendor ? `厂商：${esc(r.vendor)}` : "",
              r.model ? `型号：${esc(r.model)}` : "",
              r.serial_number ? `序列号：${esc(r.serial_number)}` : "",
              r.bmc_version ? `BMC：${esc(r.bmc_version)}` : "",
            ].filter(Boolean).join(" · ");
            if (box) {
              box.innerHTML = `<div class="check-result-box ${esc(r.status)}">${infoParts}${r.error ? `<div style="margin-top:4px">${esc(r.error)}</div>` : ""}</div>`;
            }
            if (r.status === "online") {
              if (r.model && !document.getElementById("md-model").value.trim()) document.getElementById("md-model").value = r.model;
              if (r.serial_number && !document.getElementById("md-sn").value.trim()) document.getElementById("md-sn").value = r.serial_number;
              if (r.vendor && VENDORS.includes(r.vendor) && document.getElementById("md-vendor").value === "通用") document.getElementById("md-vendor").value = r.vendor;
            }
          } catch (err) {
            if (box) box.innerHTML = `<div class="check-result-box auth_failed">${esc(err.message)}</div>`;
          } finally {
            btn.disabled = false;
            btn.textContent = "验证通讯";
          }
        }
      },
      { label: "取消" },
      {
        label: isEdit ? "保存修改" : "添加设备", cls: "btn-primary", onClick: async () => {
          const payload = {
            name: document.getElementById("md-name").value.trim(),
            ip: document.getElementById("md-ip").value.trim(),
            bmc_ip: document.getElementById("md-bmc").value.trim(),
            device_type: document.getElementById("md-type").value,
            vendor: document.getElementById("md-vendor").value,
            model: document.getElementById("md-model").value.trim(),
            serial_number: document.getElementById("md-sn").value.trim(),
            role: document.getElementById("md-role").value.trim(),
            location: document.getElementById("md-loc").value.trim(),
            preferred_protocols: [...document.querySelectorAll(".md-proto:checked")].map(x => x.value),
            default_tool_id: document.getElementById("md-tool").value,
            storage_family: document.getElementById("md-storage-fam").value,
            api_port: Number(document.getElementById("md-api-port").value || 443),
            api_user: document.getElementById("md-api-user").value.trim(),
            api_password: document.getElementById("md-api-pwd").value,
            redfish_port: Number(document.getElementById("md-rf-port").value || 443),
            redfish_user: document.getElementById("md-rf-user").value.trim(),
            redfish_password: document.getElementById("md-rf-pwd").value,
            ipmi_port: Number(document.getElementById("md-ipmi-port").value || 623),
            ipmi_user: document.getElementById("md-ipmi-user").value.trim(),
            ipmi_password: document.getElementById("md-ipmi-pwd").value,
            ssh_port: Number(document.getElementById("md-ssh-port").value || 22),
            ssh_user: document.getElementById("md-ssh-user").value.trim(),
            ssh_password: document.getElementById("md-ssh-pwd").value,
            ssh_enable_password: document.getElementById("md-en-pwd").value,
            notes: document.getElementById("md-notes").value.trim(),
          };
          if (!payload.name && !payload.bmc_ip && !payload.ip) return toast("请至少填写设备名称或 BMC/带外 IP", "warn");
          if (!payload.preferred_protocols.length) payload.preferred_protocols = [...(DEFAULT_PROTOCOLS_BY_TYPE[payload.device_type] || ["ssh"])];
          try {
            if (isEdit) {
              await api(`/api/customers/${enc(state.currentCustomer)}/devices/${enc(d.id)}`, { method: "PUT", json: payload });
              toast("设备信息已更新");
            } else {
              await api(`/api/customers/${enc(state.currentCustomer)}/devices`, { method: "POST", json: payload });
              toast("设备已添加");
            }
            closeModal();
            await loadCustomersOnly();
            await loadCustomerData(state.currentCustomer);
            renderView();
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ],
    true
  );

  if (!isEdit) {
    const typeSel = document.getElementById("md-type");
    if (typeSel) {
      typeSel.onchange = () => {
        const defaults = DEFAULT_PROTOCOLS_BY_TYPE[typeSel.value] || ["ssh"];
        document.querySelectorAll(".md-proto").forEach(chk => {
          chk.checked = defaults.includes(chk.value);
        });
      };
    }
  }
}

function openScanModal() {
  if (!state.currentCustomer) {
    toast("请先创建并选择目标客户", "warn");
    return openCustomerModal();
  }
  let scanHosts = [];
  openModal(
    `网段扫描发现设备 → 加入「${state.currentCustomer}」`,
    `<div class="form-grid-3" style="margin-bottom:12px">
      <div class="field span-2"><label>网段或 IP 范围（支持 CIDR / 起止范围 / 逗号分隔）</label><input type="text" id="sc-target" placeholder="如：192.168.1.0/24 或 10.10.1.1-10.10.1.50" /></div>
      <div class="field"><label>TCP 端口</label><input type="text" id="sc-ports" value="22,443,80,161" /></div>
      <div class="field span-2">
        <label>高级探测选项</label>
        <div style="display:flex;gap:14px;padding-top:5px">
          <label><input type="checkbox" id="sc-ipmi" checked /> UDP 623 IPMI</label>
          <label><input type="checkbox" id="sc-rf" checked /> Redfish 识别</label>
          <label><input type="checkbox" id="sc-ssh" checked /> SSH Banner</label>
        </div>
      </div>
      <div class="field"><label>单主机超时(秒)</label><input type="number" id="sc-timeout" value="0.8" step="0.1" min="0.2" max="5" /></div>
    </div>
    <div style="display:flex;gap:8px;align-items:center;margin-bottom:10px">
      <button class="btn btn-teal" id="sc-run-btn">开始扫描</button>
      <span class="muted" id="sc-status"></span>
    </div>
    <div id="sc-results"></div>`,
    [
      { label: "关闭" },
      {
        label: "添加勾选设备", cls: "btn-primary", onClick: async () => {
          const picked = [...document.querySelectorAll(".sc-chk:checked")].map(c => scanHosts[Number(c.dataset.idx)]).filter(Boolean);
          if (!picked.length) return toast("请先勾选要添加的设备", "warn");
          const devs = picked.map(h => ({
            name: h.hostname || h.redfish_product || h.ip,
            ip: "",
            bmc_ip: h.ip,
            device_type: h.guessed_device_type || "server",
            vendor: h.guessed_vendor || "通用",
            preferred_protocols: h.suggested_protocols || ["ssh"],
            notes: `扫描发现 端口:${h.open_ports.join(",")} ${h.ssh_banner || ""}`.trim(),
          }));
          try {
            const res = await api(`/api/customers/${enc(state.currentCustomer)}/devices/batch`, { method: "POST", json: { devices: devs } });
            toast(`已添加到「${state.currentCustomer}」：新增 ${res.added}，更新 ${res.updated}`);
            closeModal();
            await loadCustomersOnly();
            await loadCustomerData(state.currentCustomer);
            renderView();
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ],
    true
  );

  document.getElementById("sc-run-btn").onclick = async (e) => {
    const target = document.getElementById("sc-target").value.trim();
    if (!target) return toast("请输入扫描网段或 IP 范围", "warn");
    const ports = document.getElementById("sc-ports").value.split(",").map(x => Number(x.trim())).filter(n => n > 0 && n <= 65535);
    const status = document.getElementById("sc-status");
    e.target.disabled = true;
    status.textContent = "扫描中，请稍候...";
    try {
      const res = await api("/api/scan", {
        method: "POST",
        json: {
          target,
          tcp_ports: ports.length ? ports : [22, 443, 80, 161],
          probe_ipmi: document.getElementById("sc-ipmi").checked,
          probe_redfish: document.getElementById("sc-rf").checked,
          probe_ssh_banner: document.getElementById("sc-ssh").checked,
          timeout: Number(document.getElementById("sc-timeout").value || 0.8),
        },
      });
      scanHosts = res.hosts || [];
      status.textContent = `已扫描 ${res.scanned_count} 个地址，发现 ${res.found_count} 台在线设备`;
      document.getElementById("sc-results").innerHTML = scanHosts.length === 0
        ? `<div class="muted" style="padding:18px;text-align:center">未发现开放指定端口的在线设备</div>`
        : `<div class="table-wrap"><table>
            <thead><tr><th>选</th><th>IP</th><th>开放端口</th><th>识别结果</th><th>推测类型/厂家</th><th>建议协议</th></tr></thead>
            <tbody>${scanHosts.map((h, i) => `
              <tr>
                <td><input type="checkbox" class="sc-chk" data-idx="${i}" checked /></td>
                <td class="mono"><strong>${esc(h.ip)}</strong>${h.hostname ? `<div class="muted" style="font-size:11px">${esc(h.hostname)}</div>` : ""}</td>
                <td class="mono">${h.open_ports.join(", ")}</td>
                <td style="font-size:12px">${esc(h.redfish_product || h.ssh_banner || "-")}</td>
                <td>${esc(TYPE_LABELS[h.guessed_device_type] || h.guessed_device_type)} · ${esc(h.guessed_vendor)}</td>
                <td>${h.suggested_protocols.map(p => `<span class="badge badge-proto">${esc(p)}</span>`).join(" ")}</td>
              </tr>`).join("")}
            </tbody></table></div>`;
    } catch (err) {
      status.textContent = `扫描失败：${err.message}`;
      toast(err.message, "err");
    } finally {
      e.target.disabled = false;
    }
  };
}

function openExportModal(kind) {
  const isAssets = kind === "assets";
  openModal(
    isAssets ? `导出客户「${state.currentCustomer}」资产台账` : `导出客户「${state.currentCustomer}」设备清单`,
    `<div class="form-grid">
      <div class="field span-2">
        <label>导出格式</label>
        <div style="display:flex;gap:16px;padding-top:6px">
          <label><input type="radio" name="exp-fmt" value="excel" checked /> Excel (.xlsx)</label>
          <label><input type="radio" name="exp-fmt" value="json" /> JSON (.json)</label>
        </div>
      </div>
      ${isAssets ? `<div class="field span-2 muted" style="font-size:12.5px">Excel 资产台账包含：<strong>总览</strong>（统计与图表）→ <strong>列表</strong>（含超链接跳转）→ <strong>每台设备独立详情页签</strong>（已采集设备列出全部部件 PN / SN；未采集设备导出基本信息）。</div>` : `<div class="field span-2"><label><input type="checkbox" id="exp-pwd" /> 导出文件中包含设备账号密码（请妥善保管导出文件）</label></div>`}
    </div>`,
    [
      { label: "取消" },
      {
        label: "立即导出", cls: "btn-primary", onClick: async () => {
          const fmt = document.querySelector('input[name="exp-fmt"]:checked').value;
          const url = isAssets
            ? `/api/customers/${enc(state.currentCustomer)}/assets/export?fmt=${fmt}`
            : `/api/customers/${enc(state.currentCustomer)}/devices/export?fmt=${fmt}&include_passwords=${document.getElementById("exp-pwd").checked}`;
          try {
            await downloadFile(url);
            closeModal();
            toast("导出已开始");
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ]
  );
}

function openToolEditor(existing) {
  const isNew = !existing;
  const tool = existing ? JSON.parse(JSON.stringify(existing)) : {
    id: "", name: "", device_type: "server", vendor: "通用", protocol: "ssh",
    is_preset: false, description: "", ssh_init_commands: [],
    commands: [{ id: "cmd_1", name: "示例指令", category: "system", command: "uname -a", description: "", enabled: true, timeout: 25, expand_members: false, max_members: 32 }],
  };

  const renderCmdRows = () => tool.commands.map((c, i) => `
    <tr>
      <td><input type="checkbox" class="tc-en" data-i="${i}" ${c.enabled !== false ? "checked" : ""} /></td>
      <td><input type="text" class="tc-name" data-i="${i}" value="${esc(c.name)}" style="width:140px" /></td>
      <td><input type="text" class="tc-cat" data-i="${i}" value="${esc(c.category || "general")}" style="width:82px" /></td>
      <td><input type="text" class="tc-cmd mono" data-i="${i}" value="${esc(c.command)}" style="width:270px" /></td>
      <td><input type="number" class="tc-to" data-i="${i}" value="${c.timeout || 25}" min="3" max="180" style="width:65px" /></td>
      <td style="text-align:center"><input type="checkbox" class="tc-exp" data-i="${i}" ${c.expand_members ? "checked" : ""} title="Redfish 展开 Members 集合" /></td>
      <td><button class="btn btn-sm btn-danger tc-del" data-i="${i}">删</button></td>
    </tr>`).join("");

  const syncFromDOM = () => {
    tool.commands.forEach((c, i) => {
      const n = document.querySelector(`.tc-name[data-i="${i}"]`);
      if (!n) return;
      c.enabled = document.querySelector(`.tc-en[data-i="${i}"]`).checked;
      c.name = n.value.trim() || c.id;
      c.category = document.querySelector(`.tc-cat[data-i="${i}"]`).value.trim() || "general";
      c.command = document.querySelector(`.tc-cmd[data-i="${i}"]`).value.trim();
      c.timeout = Number(document.querySelector(`.tc-to[data-i="${i}"]`).value || 25);
      c.expand_members = document.querySelector(`.tc-exp[data-i="${i}"]`).checked;
    });
  };

  openModal(
    isNew ? "新建自定义巡检指令集" : `编辑巡检指令集：${tool.name}`,
    `<div class="form-grid-3" style="margin-bottom:12px">
      <div class="field"><label>指令集 ID*（文件名）</label><input type="text" id="te-id" value="${esc(tool.id)}" ${isNew ? "" : "readonly"} placeholder="my_switch_h3c" /></div>
      <div class="field"><label>名称*</label><input type="text" id="te-name" value="${esc(tool.name)}" /></div>
      <div class="field"><label>协议</label><select id="te-proto">
        <option value="ssh" ${tool.protocol === "ssh" ? "selected" : ""}>SSH</option>
        <option value="redfish" ${tool.protocol === "redfish" ? "selected" : ""}>Redfish</option>
        <option value="ipmi" ${tool.protocol === "ipmi" ? "selected" : ""}>IPMI</option>
      </select></div>
      <div class="field"><label>设备类型</label><select id="te-type">${Object.entries(TYPE_LABELS).map(([k, v]) => `<option value="${k}" ${tool.device_type === k ? "selected" : ""}>${v}</option>`).join("")}</select></div>
      <div class="field"><label>厂家</label><select id="te-vendor">${VENDORS.map(v => `<option value="${esc(v)}" ${tool.vendor === v ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></div>
      <div class="field"><label>SSH 初始化命令（逗号分隔，如关闭分页）</label><input type="text" id="te-init" value="${esc((tool.ssh_init_commands || []).join(","))}" placeholder="screen-length disable" /></div>
      <div class="field span-3"><label>说明</label><input type="text" id="te-desc" value="${esc(tool.description || "")}" /></div>
    </div>
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:8px;flex-wrap:wrap">
      <strong>指令列表</strong>
      <div style="display:flex;gap:8px">
        <button class="btn btn-sm btn-teal" id="te-pick-rf" style="${tool.protocol === "redfish" ? "" : "display:none"}">+ 从 Redfish 指令库勾选</button>
        <button class="btn btn-sm" id="te-add-cmd">+ 新增一行指令</button>
      </div>
    </div>
    <div id="te-rf-picker" style="display:none;margin-bottom:10px;padding:12px;border:1px solid var(--border);border-radius:8px;background:var(--surface-2);max-height:260px;overflow:auto"></div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>启</th><th>名称</th><th>分类</th><th>执行指令 / Redfish URI</th><th>超时</th><th>展开</th><th></th></tr></thead>
        <tbody id="te-cmd-tbody">${renderCmdRows()}</tbody>
      </table>
    </div>`,
    [
      { label: "取消" },
      {
        label: "保存到 data/inspect/tools/", cls: "btn-primary", onClick: async () => {
          syncFromDOM();
          const id = document.getElementById("te-id").value.trim();
          const payload = {
            id,
            name: document.getElementById("te-name").value.trim(),
            device_type: document.getElementById("te-type").value,
            vendor: document.getElementById("te-vendor").value,
            protocol: document.getElementById("te-proto").value,
            is_preset: !!tool.is_preset,
            description: document.getElementById("te-desc").value.trim(),
            ssh_init_commands: document.getElementById("te-init").value.split(",").map(x => x.trim()).filter(Boolean),
            commands: tool.commands.filter(c => c.command).map((c, idx) => ({ ...c, id: c.id || `cmd_${idx + 1}` })),
          };
          if (!payload.id || !payload.name) return toast("请填写指令集 ID 和名称", "warn");
          try {
            if (isNew) await api("/api/tools", { method: "POST", json: payload });
            else await api(`/api/tools/${enc(id)}`, { method: "PUT", json: payload });
            closeModal();
            toast("巡检指令集已保存");
            state.tools = (await api("/api/tools")).tools || [];
            renderTools(document.getElementById("view-root"));
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ],
    true
  );

  const rebindDel = () => {
    document.querySelectorAll(".tc-del").forEach(btn => {
      btn.onclick = () => {
        syncFromDOM();
        tool.commands.splice(Number(btn.dataset.i), 1);
        document.getElementById("te-cmd-tbody").innerHTML = renderCmdRows();
        rebindDel();
      };
    });
  };
  rebindDel();
  const protoSel = document.getElementById("te-proto");
  const rfPickBtn = document.getElementById("te-pick-rf");
  const rfPicker = document.getElementById("te-rf-picker");
  protoSel.onchange = () => {
    const isRf = protoSel.value === "redfish";
    rfPickBtn.style.display = isRf ? "" : "none";
    if (!isRf) rfPicker.style.display = "none";
  };
  const renderRfPicker = () => {
    syncFromDOM();
    const existingCmds = new Set(tool.commands.map(c => (c.command || "").trim().toLowerCase()));
    const groups = {};
    (state.redfishCatalog || []).forEach(item => {
      const cat = item.category || "general";
      if (!groups[cat]) groups[cat] = [];
      groups[cat].push(item);
    });
    const catNames = { system: "系统与固件", chassis: "机箱", cpu: "处理器", memory: "内存", hardware: "PCIe/硬件", network: "网络", storage: "存储与磁盘", thermal: "散热", power: "电源", sensor: "传感器", bmc: "BMC 管理", logs: "事件日志" };
    rfPicker.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <span style="font-size:12.5px">勾选需要追加的 Redfish 指令（共 ${(state.redfishCatalog || []).length} 项可选；已存在项已置灰）：</span>
        <div style="display:flex;gap:6px">
          <button type="button" class="btn btn-sm btn-primary" id="te-rf-apply">添加所选</button>
          <button type="button" class="btn btn-sm" id="te-rf-close">收起</button>
        </div>
      </div>
      ${Object.entries(groups).map(([cat, list]) => `
        <div style="margin-bottom:8px">
          <div style="font-size:12px;font-weight:600;color:var(--text-muted);margin-bottom:4px">${esc(catNames[cat] || cat)}</div>
          <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:4px 10px">
            ${list.map((it, idx) => {
              const dup = existingCmds.has((it.command || "").trim().toLowerCase());
              return `<label style="display:flex;gap:6px;align-items:flex-start;font-size:12px;${dup ? "opacity:0.45;" : ""}">
                <input type="checkbox" class="te-rf-chk" data-rfid="${esc(it.id)}" ${dup ? "disabled" : ""} />
                <span><strong>${esc(it.name)}</strong>${it.vendor_hint && it.vendor_hint !== "通用" ? ` <span class="badge badge-info" style="font-size:10px;padding:0 5px">${esc(it.vendor_hint)}</span>` : ""}<br/><span class="mono muted" style="font-size:10.5px">${esc(it.command)}</span></span>
              </label>`;
            }).join("")}
          </div>
        </div>`).join("")}
    `;
    document.getElementById("te-rf-close").onclick = () => { rfPicker.style.display = "none"; };
    document.getElementById("te-rf-apply").onclick = () => {
      syncFromDOM();
      const picked = [...rfPicker.querySelectorAll(".te-rf-chk:checked")].map(x => x.dataset.rfid);
      if (!picked.length) return toast("请先勾选要添加的指令", "warn");
      const byId = {};
      (state.redfishCatalog || []).forEach(it => { byId[it.id] = it; });
      let added = 0;
      picked.forEach(rid => {
        const src = byId[rid];
        if (!src) return;
        const cmdId = tool.commands.some(c => c.id === src.id) ? `${src.id}_${Date.now().toString(36)}` : src.id;
        tool.commands.push({ ...src, id: cmdId, enabled: true });
        added++;
      });
      document.getElementById("te-cmd-tbody").innerHTML = renderCmdRows();
      rebindDel();
      rfPicker.style.display = "none";
      toast(`已追加 ${added} 条 Redfish 指令`);
    };
  };
  rfPickBtn.onclick = () => {
    if (rfPicker.style.display === "none") {
      renderRfPicker();
      rfPicker.style.display = "block";
    } else {
      rfPicker.style.display = "none";
    }
  };
  document.getElementById("te-add-cmd").onclick = () => {
    syncFromDOM();
    tool.commands.push({ id: `cmd_${Date.now().toString(36)}`, name: "新巡检项", category: "general", command: "", description: "", enabled: true, timeout: 25, expand_members: false, max_members: 32 });
    document.getElementById("te-cmd-tbody").innerHTML = renderCmdRows();
    rebindDel();
  };
}

function openAnalyzeModal(defaultDate, defaultTime, selectedBatchKeys = null) {
  const aiEnabled = !!(state.settings && state.settings.ai && state.settings.ai.enabled);
  const preselected = Array.isArray(selectedBatchKeys) && selectedBatchKeys.length
    ? selectedBatchKeys
    : (defaultDate && defaultTime ? [`${defaultDate}|${defaultTime}`] : []);
  const isMerge = preselected.length > 1;
  openModal(
    isMerge ? `合并生成 MD 巡检报告（已选 ${preselected.length} 批）` : "生成 MD 巡检报告",
    `<div class="form-grid">
      <div class="field span-2">
        <label>${isMerge ? "将合并以下批次（按时间顺序，重复设备以最新结果为准）" : "选择巡检批次"}</label>
        ${isMerge
          ? `<div style="padding:8px 10px;border:1px solid var(--border);border-radius:7px;background:var(--surface-2);font-size:12.5px" class="mono">${preselected.map(k => esc(k.replace("|", " "))).join("<br>")}</div>`
          : `<select id="an-batch">
              ${state.logs.map(r => `<option value="${esc(r.date_str)}|${esc(r.time_str)}" ${r.date_str === defaultDate && r.time_str === defaultTime ? "selected" : ""}>${esc(r.date_str)} ${esc(r.time_str.replace(/-/g, ":"))} (${r.total} 台设备)</option>`).join("")}
            </select>`}
      </div>
      <div class="field"><label>报告标题</label><input type="text" id="an-title" value="${esc(state.currentCustomer)} 机房设备巡检报告" /></div>
      <div class="field"><label>巡检人</label><input type="text" id="an-inspector" value="${esc((state.settings && state.settings.default_inspector_name) || "运维工程师")}" /></div>
      <div class="field span-2"><label><input type="checkbox" id="an-use-ai" ${aiEnabled ? "checked" : ""} /> 使用大模型润色汇总（关闭或失败时自动使用本地规则）</label></div>
      <div class="field span-2"><label>附加要求（可选）</label><textarea id="an-prompt" rows="2" placeholder="如：重点关注硬盘预故障与电源冗余问题"></textarea></div>
    </div>`,
    [
      { label: "取消" },
      {
        label: isMerge ? "合并并生成报告" : "生成报告", cls: "btn-primary", onClick: async (btn) => {
          const keys = isMerge ? preselected : [document.getElementById("an-batch").value];
          const batches = keys.map(k => {
            const [date_str, time_str] = k.split("|");
            return { date_str, time_str };
          });
          btn.disabled = true;
          btn.textContent = "生成中...";
          try {
            const res = await api("/api/reports/analyze", {
              method: "POST",
              json: {
                customer_name: state.currentCustomer,
                date_str: batches[0].date_str,
                time_str: batches[0].time_str,
                batches,
                use_ai: document.getElementById("an-use-ai").checked,
                generate_docx: false,
                inspector_name: document.getElementById("an-inspector").value.trim() || "运维工程师",
                report_title: document.getElementById("an-title").value.trim(),
                custom_prompt: document.getElementById("an-prompt").value.trim(),
              },
            });
            closeModal();
            toast(`MD 报告已生成，正在打开排版工作台`);
            await loadCustomersOnly();
            await loadCustomerData(state.currentCustomer);
            if (res.report && res.report.json_file) {
              await openReportStudio(res.report.json_file);
            } else {
              switchView("reports");
            }
          } catch (err) {
            toast(err.message, "err");
            btn.disabled = false;
            btn.textContent = isMerge ? "合并并生成报告" : "生成报告";
          }
        }
      }
    ]
  );
}

// ---------- View 8: Users & RBAC ----------
async function renderUsers(root) {
  setHeader("用户与权限", "data/_system/users.json（bcrypt 哈希存储）");
  if (!hasPerm("can_manage_users")) {
    root.innerHTML = `<div class="card empty-state"><h3>无权限访问</h3><p>仅系统管理员可管理用户与权限。</p></div>`;
    return;
  }
  root.innerHTML = `<div class="card"><div class="muted">正在加载用户列表...</div></div>`;
  try {
    const data = await api("/api/users");
    state.users = data.users || [];
  } catch (err) {
    root.innerHTML = `<div class="card empty-state"><h3>加载失败</h3><p>${esc(err.message)}</p></div>`;
    return;
  }
  root.innerHTML = `
    <div class="card">
      <div class="toolbar">
        <div>
          <h2 class="card-title">账号与权限管理</h2>
          <p class="card-subtitle">支持按客户隔离可见数据，以及精细控制巡检、编辑、删除等操作权限。登录密码采用 bcrypt 单向加盐哈希存储。</p>
        </div>
        <button class="btn btn-primary" id="usr-add-btn">+ 新增用户</button>
      </div>
      <div class="table-wrap" style="margin-top:12px">
        <table>
          <thead>
            <tr>
              <th>用户名</th>
              <th>显示名</th>
              <th>角色</th>
              <th>状态</th>
              <th>允许访问的客户</th>
              <th>权限</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            ${state.users.map(u => {
              const custTxt = u.role === "admin" || (u.allowed_customers || []).includes("*")
                ? "全部客户"
                : ((u.allowed_customers || []).length ? u.allowed_customers.join("、") : "（未授权）");
              const perms = u.role === "admin"
                ? ["全部权限"]
                : Object.entries(PERM_LABELS).filter(([k]) => u[k]).map(([, lbl]) => lbl.split("（")[0]);
              return `
                <tr>
                  <td class="mono"><strong>${esc(u.username)}</strong></td>
                  <td>${esc(u.display_name || "-")}</td>
                  <td><span class="badge ${u.role === "admin" ? "badge-info" : (u.role === "operator" ? "badge-healthy" : "badge-unknown")}">${esc(ROLE_LABELS[u.role] || u.role)}</span></td>
                  <td><span class="badge ${u.enabled ? "badge-healthy" : "badge-critical"}">${u.enabled ? "启用" : "禁用"}</span></td>
                  <td style="max-width:220px;font-size:12.5px">${esc(custTxt)}</td>
                  <td style="max-width:260px;font-size:12px">${perms.length ? perms.map(p => `<span class="badge badge-proto">${esc(p)}</span>`).join(" ") : `<span class="muted">仅只读查看</span>`}</td>
                  <td style="white-space:nowrap">
                    <button class="btn btn-sm" data-usr-edit="${esc(u.username)}">编辑</button>
                    <button class="btn btn-sm" data-usr-pwd="${esc(u.username)}">重置密码</button>
                    ${u.username !== "admin" ? `<button class="btn btn-sm btn-danger" data-usr-del="${esc(u.username)}">删</button>` : ""}
                  </td>
                </tr>`;
            }).join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
  document.getElementById("usr-add-btn").onclick = () => openUserModal(null);
  root.querySelectorAll("[data-usr-edit]").forEach(b => {
    b.onclick = () => openUserModal(state.users.find(x => x.username === b.dataset.usrEdit));
  });
  root.querySelectorAll("[data-usr-pwd]").forEach(b => {
    b.onclick = () => openResetPasswordModal(b.dataset.usrPwd);
  });
  root.querySelectorAll("[data-usr-del]").forEach(b => {
    b.onclick = async () => {
      const uname = b.dataset.usrDel;
      const ok = await confirmDialog({
        title: "确认删除用户",
        message: `确定删除用户「${uname}」？删除后其登录会话将立即失效。`,
        confirmText: "确认删除",
      });
      if (!ok) return;
      try {
        await api(`/api/users/${enc(uname)}`, { method: "DELETE" });
        toast(`用户 ${uname} 已删除`);
        renderUsers(root);
      } catch (err) { toast(err.message, "err"); }
    };
  });
}

function openUserModal(existing = null) {
  const isEdit = !!existing;
  const u = existing || { username: "", display_name: "", role: "operator", enabled: true, allowed_customers: [], can_inspect: true, can_delete: false, can_manage_devices: true, can_manage_reports: true, can_manage_tools: false, can_manage_settings: false, can_manage_users: false };
  const allCustNames = state.customers.map(c => c.name);
  const hasAll = u.role === "admin" || (u.allowed_customers || []).includes("*");
  const isBuiltInAdmin = isEdit && u.username === "admin";

  openModal(
    isEdit ? `编辑用户：${u.username}` : "新增用户",
    `<div class="form-grid">
      <div class="field"><label>用户名*</label><input type="text" id="mu-name" value="${esc(u.username)}" ${isEdit ? "disabled" : ""} placeholder="如：zhangsan" /></div>
      <div class="field"><label>显示名称</label><input type="text" id="mu-disp" value="${esc(u.display_name || "")}" placeholder="如：张工" /></div>
      ${isEdit ? "" : `<div class="field span-2"><label>初始密码*（至少 6 位）</label><input type="password" id="mu-pwd" placeholder="至少 6 位密码" /></div>`}
      <div class="field"><label>角色预设</label>
        <select id="mu-role" ${isBuiltInAdmin ? "disabled" : ""}>
          <option value="viewer" ${u.role === "viewer" ? "selected" : ""}>只读访客（仅查看/下载）</option>
          <option value="operator" ${u.role === "operator" ? "selected" : ""}>巡检操作员（默认不可删）</option>
          <option value="admin" ${u.role === "admin" ? "selected" : ""}>系统管理员（全部权限）</option>
        </select>
      </div>
      <div class="field" style="justify-content:flex-end"><label><input type="checkbox" id="mu-enabled" ${u.enabled !== false ? "checked" : ""} ${isBuiltInAdmin ? "disabled" : ""} /> 启用账号</label></div>
      <div class="field span-2">
        <label>客户数据访问范围</label>
        <div style="margin-bottom:6px"><label><input type="checkbox" id="mu-cust-all" ${hasAll ? "checked" : ""} ${isBuiltInAdmin ? "disabled" : ""} /> 允许访问全部客户（含未来新建客户）</label></div>
        <div class="cust-scope-list" id="mu-cust-list">
          ${allCustNames.length ? allCustNames.map(cn => `<label><input type="checkbox" class="mu-cust-chk" value="${esc(cn)}" ${(u.allowed_customers || []).includes(cn) ? "checked" : ""} ${hasAll || isBuiltInAdmin ? "disabled" : ""} /> ${esc(cn)}</label>`).join("") : `<span class="muted">暂无客户</span>`}
        </div>
      </div>
      <div class="field span-2">
        <label>细粒度操作权限</label>
        <div class="perm-grid">
          ${Object.entries(PERM_LABELS).map(([k, lbl]) => `<label><input type="checkbox" class="mu-perm" data-perm="${k}" ${u[k] || u.role === "admin" ? "checked" : ""} ${isBuiltInAdmin ? "disabled" : ""} /> ${esc(lbl)}</label>`).join("")}
        </div>
      </div>
    </div>`,
    [
      { label: "取消" },
      {
        label: isEdit ? "保存" : "创建用户", cls: "btn-primary", onClick: async () => {
          const role = document.getElementById("mu-role").value;
          const allChecked = document.getElementById("mu-cust-all").checked;
          const allowed_customers = allChecked ? ["*"] : [...document.querySelectorAll(".mu-cust-chk:checked")].map(x => x.value);
          const body = {
            display_name: document.getElementById("mu-disp").value.trim(),
            role,
            enabled: document.getElementById("mu-enabled").checked,
            allowed_customers,
          };
          document.querySelectorAll(".mu-perm").forEach(chk => { body[chk.dataset.perm] = chk.checked; });
          try {
            if (isEdit) {
              await api(`/api/users/${enc(u.username)}`, { method: "PUT", json: body });
              toast("用户权限已更新");
            } else {
              body.username = document.getElementById("mu-name").value.trim();
              body.password = document.getElementById("mu-pwd").value;
              await api("/api/users", { method: "POST", json: body });
              toast(`已创建用户 ${body.username}`);
            }
            closeModal();
            renderUsers(document.getElementById("view-root"));
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ]
  );

  const custAllChk = document.getElementById("mu-cust-all");
  const syncCustList = () => {
    const dis = custAllChk.checked || isBuiltInAdmin;
    document.querySelectorAll(".mu-cust-chk").forEach(c => { c.disabled = dis; });
  };
  if (custAllChk) custAllChk.onchange = syncCustList;
  const roleSel = document.getElementById("mu-role");
  if (roleSel && !isBuiltInAdmin) {
    roleSel.onchange = () => {
      const r = roleSel.value;
      const presets = r === "admin"
        ? { can_inspect: true, can_delete: true, can_manage_devices: true, can_manage_reports: true, can_manage_tools: true, can_manage_settings: true, can_manage_users: true }
        : (r === "operator"
          ? { can_inspect: true, can_delete: false, can_manage_devices: true, can_manage_reports: true, can_manage_tools: false, can_manage_settings: false, can_manage_users: false }
          : { can_inspect: false, can_delete: false, can_manage_devices: false, can_manage_reports: false, can_manage_tools: false, can_manage_settings: false, can_manage_users: false });
      document.querySelectorAll(".mu-perm").forEach(chk => { chk.checked = !!presets[chk.dataset.perm]; });
      if (r === "admin") { custAllChk.checked = true; syncCustList(); }
    };
  }
}

function openResetPasswordModal(username) {
  openModal(
    `重置密码 · ${username}`,
    `<div class="form-grid">
      <div class="field span-2"><label>新密码（至少 6 位）</label><input type="password" id="rp-pwd" placeholder="输入新密码" /></div>
      <div class="field span-2"><label>确认新密码</label><input type="password" id="rp-pwd2" placeholder="再次输入新密码" /></div>
    </div>`,
    [
      { label: "取消" },
      {
        label: "确认重置", cls: "btn-primary", onClick: async () => {
          const p1 = document.getElementById("rp-pwd").value;
          const p2 = document.getElementById("rp-pwd2").value;
          if (p1 !== p2) return toast("两次输入的密码不一致", "warn");
          try {
            await api(`/api/users/${enc(username)}/reset-password`, { method: "POST", json: { new_password: p1 } });
            closeModal();
            toast(`已重置 ${username} 的密码`);
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ]
  );
}

function openChangePasswordModal() {
  openModal(
    "修改本人登录密码",
    `<div class="form-grid">
      <div class="field span-2"><label>当前密码</label><input type="password" id="cp-old" /></div>
      <div class="field span-2"><label>新密码（至少 6 位）</label><input type="password" id="cp-new" /></div>
      <div class="field span-2"><label>确认新密码</label><input type="password" id="cp-new2" /></div>
    </div>`,
    [
      { label: "取消" },
      {
        label: "确认修改", cls: "btn-primary", onClick: async () => {
          const old_password = document.getElementById("cp-old").value;
          const new_password = document.getElementById("cp-new").value;
          const confirm_pwd = document.getElementById("cp-new2").value;
          if (new_password !== confirm_pwd) return toast("两次输入的新密码不一致", "warn");
          try {
            await api("/api/auth/change-password", { method: "POST", json: { old_password, new_password } });
            closeModal();
            toast("密码已修改");
          } catch (err) { toast(err.message, "err"); }
        }
      }
    ]
  );
}

// ---------- View 9: Help Docs ----------
async function renderHelp(root) {
  const tab = state.helpTab || "help";
  setHeader("帮助文档", tab === "api" ? "docs/API_REFERENCE.md" : "docs/HELP.md");
  root.innerHTML = `
    <div class="card">
      <div class="tabs">
        <button class="tab-btn ${tab === "help" ? "active" : ""}" data-htab="help">使用手册</button>
        <button class="tab-btn ${tab === "api" ? "active" : ""}" data-htab="api">Redfish 与存储 API 参考手册</button>
      </div>
      <div id="help-md-host" class="md-preview"><div class="muted">正在加载...</div></div>
    </div>
  `;
  root.querySelectorAll("[data-htab]").forEach(b => {
    b.onclick = () => { state.helpTab = b.dataset.htab; renderHelp(root); };
  });
  try {
    if (tab === "api") {
      if (!state.apiRefMarkdown) {
        const res = await api("/api/help?doc=api");
        state.apiRefMarkdown = res.content || "";
      }
      document.getElementById("help-md-host").innerHTML = renderMarkdownSafe(state.apiRefMarkdown);
    } else {
      if (!state.helpMarkdown) {
        const res = await api("/api/help?doc=help");
        state.helpMarkdown = res.content || "";
      }
      document.getElementById("help-md-host").innerHTML = renderMarkdownSafe(state.helpMarkdown);
    }
  } catch (err) {
    const host = document.getElementById("help-md-host");
    if (host) host.innerHTML = `<div class="auth-err">${esc(err.message)}</div>`;
  }
}

// ---------- Auth Overlay ----------
function showAuthOverlay(setupRequired) {
  const overlay = document.getElementById("auth-overlay");
  const titleEl = document.getElementById("auth-title");
  const subEl = document.getElementById("auth-subtitle");
  const host = document.getElementById("auth-form-host");
  document.getElementById("auth-version-meta").textContent = `v${state.version}`;
  document.getElementById("auth-author-meta").textContent = state.author;
  document.getElementById("auth-copyright-meta").textContent = state.copyright;
  overlay.classList.remove("hidden");

  if (setupRequired) {
    titleEl.textContent = "首次启动 · 初始化管理员";
    subEl.textContent = "请为内置账号 admin 设置登录密码（至少 6 位）";
    host.innerHTML = `
      <form id="auth-setup-form" class="form-grid" style="grid-template-columns:1fr">
        <div class="field"><label>管理员账号</label><input type="text" value="admin" disabled /></div>
        <div class="field"><label>设置密码</label><input type="password" id="setup-pwd1" required minlength="6" autocomplete="new-password" placeholder="至少 6 位" /></div>
        <div class="field"><label>确认密码</label><input type="password" id="setup-pwd2" required minlength="6" autocomplete="new-password" placeholder="再次输入密码" /></div>
        <button type="submit" class="btn btn-primary" style="width:100%;margin-top:6px">设置密码并进入平台</button>
        <div id="auth-err" class="auth-err hidden"></div>
      </form>`;
    document.getElementById("auth-setup-form").onsubmit = async (e) => {
      e.preventDefault();
      const p1 = document.getElementById("setup-pwd1").value;
      const p2 = document.getElementById("setup-pwd2").value;
      const errBox = document.getElementById("auth-err");
      if (p1 !== p2) {
        errBox.textContent = "两次输入的密码不一致";
        errBox.classList.remove("hidden");
        return;
      }
      try {
        const res = await api("/api/auth/setup", { method: "POST", json: { password: p1 } });
        state.currentUser = res.user;
        overlay.classList.add("hidden");
        await loadBootstrap();
        toast("管理员密码初始化完成");
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove("hidden");
      }
    };
  } else {
    const bt = (state.brand && state.brand.app_title) || "InspectTool";
    const bs = (state.brand && state.brand.app_subtitle) || "机房设备巡检平台";
    titleEl.textContent = `登录 ${bt}`;
    subEl.textContent = `${bs} · 请输入账号与密码`;
    host.innerHTML = `
      <form id="auth-login-form" class="form-grid" style="grid-template-columns:1fr">
        <div class="field"><label>用户名</label><input type="text" id="login-user" required autocomplete="username" value="admin" /></div>
        <div class="field"><label>密码</label><input type="password" id="login-pwd" required autocomplete="current-password" placeholder="请输入登录密码" /></div>
        <button type="submit" class="btn btn-primary" style="width:100%;margin-top:6px">登录</button>
        <div id="auth-err" class="auth-err hidden"></div>
      </form>`;
    document.getElementById("auth-login-form").onsubmit = async (e) => {
      e.preventDefault();
      const username = document.getElementById("login-user").value.trim();
      const password = document.getElementById("login-pwd").value;
      const errBox = document.getElementById("auth-err");
      try {
        const res = await api("/api/auth/login", { method: "POST", json: { username, password } });
        state.currentUser = res.user;
        overlay.classList.add("hidden");
        await loadBootstrap();
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove("hidden");
      }
    };
  }
}

// ---------- Wire Global Events ----------
function initApp() {
  if (localStorage.getItem("inspecttool_theme") === "dark") {
    document.body.classList.add("dark");
  }
  document.getElementById("theme-toggle").onclick = () => {
    document.body.classList.toggle("dark");
    localStorage.setItem("inspecttool_theme", document.body.classList.contains("dark") ? "dark" : "light");
  };
  document.querySelectorAll("#sidebar-nav .nav-item").forEach(btn => {
    btn.onclick = () => switchView(btn.dataset.view);
  });
  document.getElementById("global-customer").onchange = async (e) => {
    state.currentCustomer = e.target.value;
    localStorage.setItem("inspecttool_customer", state.currentCustomer);
    state.selectedDeviceIds.clear();
    state.inspectDeviceIds.clear();
    state.selectedLogEntries.clear();
    state.selectedReportBatches.clear();
    await loadCustomerData(state.currentCustomer);
    renderView();
  };
  document.getElementById("btn-quick-customer").onclick = () => openCustomerModal();
  document.getElementById("btn-change-pwd").onclick = () => openChangePasswordModal();
  document.getElementById("btn-logout").onclick = async () => {
    try { await api("/api/auth/logout", { method: "POST" }); } catch {}
    state.currentUser = null;
    state.customers = [];
    state.devices = [];
    state.logs = [];
    state.reports = [];
    syncUserUI();
    showAuthOverlay(false);
  };
  const shutdownBtn = document.getElementById("btn-shutdown-srv");
  if (shutdownBtn) {
    shutdownBtn.onclick = async () => {
      const ok = await confirmDialog({
        title: "确认退出服务",
        message: "确定停止后台 InspectTool 服务？停止后当前网页将无法访问，如需再次使用请重新双击 start.bat 启动。",
        confirmText: "停止并退出",
      });
      if (!ok) return;
      try {
        const res = await api("/api/settings/shutdown", { method: "POST" });
        if (res.managed) {
          document.body.innerHTML = `<div style="min-height:100vh;display:flex;align-items:center;justify-content:center;background:var(--bg);color:var(--text);padding:24px;text-align:center"><div><h2 style="margin-bottom:8px">InspectTool 服务已停止</h2><p class="muted">可以安全关闭此浏览器标签页；如需重新使用，请双击 start.bat 启动。</p></div></div>`;
        } else {
          toast(res.message || "已发送退出请求", "info");
        }
      } catch (err) {
        toast(err.message, "err");
      }
    };
  }
  document.getElementById("modal-close").onclick = closeModal;
  document.getElementById("modal-backdrop").onclick = (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  };

  api("/api/brand")
    .then(b => { if (typeof applyBrandUI === "function") applyBrandUI(b); })
    .catch(() => {});

  api("/api/auth/status")
    .then(async (st) => {
      state.version = st.version || state.version;
      state.author = st.author || state.author;
      state.copyright = st.copyright || state.copyright;
      state.keySource = st.key_source || null;
      if (st.setup_required) {
        showAuthOverlay(true);
      } else if (!st.authenticated) {
        showAuthOverlay(false);
      } else {
        state.currentUser = st.user;
        await loadBootstrap();
      }
    })
    .catch(err => toast(`初始化失败：${err.message}`, "err"));
}

document.addEventListener("DOMContentLoaded", initApp);
