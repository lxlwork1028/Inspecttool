/* InspectTool v0.4.0 Views: Brand, Customers Lifecycle, Offline Go Tools, MD Layout Studio & API Ref */
"use strict";

const DEFAULT_BRAND_SVG = `<svg viewBox="0 0 28 28" width="22" height="22" fill="none">
  <rect x="3" y="4" width="22" height="6" rx="1.6" stroke="currentColor" stroke-width="2"/>
  <rect x="3" y="12" width="22" height="6" rx="1.6" stroke="currentColor" stroke-width="2"/>
  <rect x="3" y="20" width="22" height="4" rx="1.2" fill="currentColor" opacity="0.35"/>
  <circle cx="7.5" cy="7" r="1.2" fill="#34D399"/>
  <circle cx="7.5" cy="15" r="1.2" fill="#60A5FA"/>
</svg>`;

function applyBrandUI(brand) {
  const b = brand || state.brand || { app_title: "InspectTool", app_subtitle: "机房设备巡检平台", has_logo: false, logo_url: "" };
  state.brand = b;
  const title = b.app_title || "InspectTool";
  const sub = b.app_subtitle || "机房设备巡检平台";
  document.title = `${sub} · ${title}`;

  const sbTitle = document.getElementById("sidebar-brand-title");
  const sbSub = document.getElementById("sidebar-brand-sub");
  if (sbTitle) sbTitle.textContent = title;
  if (sbSub) sbSub.textContent = sub;

  const logoHtml = b.has_logo && b.logo_url
    ? `<img src="${esc(b.logo_url)}" alt="${esc(title)}" />`
    : DEFAULT_BRAND_SVG;
  const sbLogo = document.getElementById("sidebar-brand-logo");
  const authLogo = document.getElementById("auth-brand-logo");
  if (sbLogo) sbLogo.innerHTML = logoHtml;
  if (authLogo) authLogo.innerHTML = logoHtml;
}

function fmtMaintenanceBadge(c) {
  const ms = c.maintenance_start || "";
  const me = c.maintenance_end || "";
  if (!ms && !me) return `<span class="muted">未填写</span>`;
  const rangeTxt = `${ms || "未设"} 至 ${me || "未设"}`;
  let badge = "";
  if (c.maintenance_status === "expired") {
    badge = `<span class="badge badge-maint-expired">已到期 ${Math.abs(c.maintenance_days_left || 0)} 天</span>`;
  } else if (c.maintenance_status === "expiring") {
    badge = `<span class="badge badge-maint-expiring">剩余 ${c.maintenance_days_left} 天</span>`;
  } else if (c.maintenance_status === "active") {
    badge = `<span class="badge badge-maint-ok">剩余 ${c.maintenance_days_left} 天</span>`;
  }
  return `<div class="mono" style="font-size:12px">${esc(rangeTxt)}</div>${badge ? `<div style="margin-top:3px">${badge}</div>` : ""}`;
}

// ---------- Delete Customer (Backup Prompt + Admin Password Confirmation) ----------
function openDeleteCustomerModal(customer) {
  const name = customer.name;
  openModal(
    `删除客户：${name}`,
    `<div class="form-grid" style="grid-template-columns:1fr">
      <div style="padding:10px 12px;border-radius:8px;border:1px solid var(--danger);background:var(--danger-bg);font-size:12.8px;line-height:1.6;color:var(--danger)">
        <strong>高危操作：</strong>删除客户「<strong>${esc(name)}</strong>」将永久清除其设备台账、忽略规则、全部巡检报告（含归档）及关联原始日志。此操作不可恢复。
      </div>
      <div style="padding:10px 12px;border-radius:8px;border:1px solid var(--border);background:var(--surface-2);display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
        <div style="font-size:12.5px">
          <strong>建议先导出备份</strong>
          <div class="muted" style="font-size:11.8px">将客户全部设备、报告、归档与日志打包为 ZIP 下载留档</div>
        </div>
        <button type="button" class="btn btn-teal btn-sm" id="del-cust-backup-btn">先导出全部数据备份 (.zip)</button>
      </div>
      <div class="field">
        <label><input type="checkbox" id="del-cust-logs" checked /> 同时删除原始巡检日志（log/${esc(name)}/）</label>
      </div>
      <div class="field">
        <label>请输入内置管理员 <strong>admin</strong> 密码确认删除*</label>
        <input type="password" id="del-cust-admin-pwd" autocomplete="current-password" placeholder="请输入 admin 登录密码" />
      </div>
      <div id="del-cust-err" class="auth-err hidden"></div>
    </div>`,
    [
      { label: "取消" },
      {
        label: "确认永久删除",
        cls: "btn-danger",
        onClick: async (btn) => {
          const pwd = document.getElementById("del-cust-admin-pwd").value;
          const errEl = document.getElementById("del-cust-err");
          if (!pwd) {
            errEl.textContent = "请输入 admin 管理员密码以确认删除";
            errEl.classList.remove("hidden");
            return;
          }
          errEl.classList.add("hidden");
          btn.disabled = true;
          btn.textContent = "正在校验并删除...";
          try {
            await api(`/api/customers/${enc(name)}/delete`, {
              method: "POST",
              json: {
                admin_password: pwd,
                delete_logs: document.getElementById("del-cust-logs").checked,
              },
            });
            closeModal();
            toast(`客户「${name}」及其资料已删除`);
            if (state.currentCustomer === name) state.currentCustomer = "";
            await loadCustomersOnly();
            await loadCustomerData(state.currentCustomer);
            renderView();
          } catch (err) {
            errEl.textContent = err.message;
            errEl.classList.remove("hidden");
            btn.disabled = false;
            btn.textContent = "确认永久删除";
          }
        },
      },
    ]
  );

  const bkBtn = document.getElementById("del-cust-backup-btn");
  if (bkBtn) {
    bkBtn.onclick = async () => {
      bkBtn.disabled = true;
      bkBtn.textContent = "正在打包备份...";
      try {
        await downloadFile(`/api/customers/${enc(name)}/export-all`);
        toast(`已开始下载「${name}」全量数据备份 (.zip)`);
      } catch (err) {
        toast(err.message, "err");
      } finally {
        bkBtn.disabled = false;
        bkBtn.textContent = "先导出全部数据备份 (.zip)";
      }
    };
  }
}

// ---------- View: Customers Lifecycle Management ----------
function renderCustomers(root) {
  setHeader("客户管理", "维保起止周期 · 全量备份导出 · 30 天归档 · 安全删除");
  const totalCust = state.customers.length;
  const totalDevs = state.customers.reduce((a, c) => a + (c.device_count || 0), 0);
  const expiring = state.customers.filter(c => c.maintenance_status === "expiring" || c.maintenance_status === "expired").length;

  root.innerHTML = `
    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label">客户总数</div><div class="kpi-value">${totalCust}</div><div class="kpi-foot">独立目录 data/&lt;客户&gt;/</div></div>
      <div class="kpi-card"><div class="kpi-label">纳管设备总数</div><div class="kpi-value">${totalDevs}</div><div class="kpi-foot">跨客户合计</div></div>
      <div class="kpi-card"><div class="kpi-label">维保到期/临期 (≤30天)</div><div class="kpi-value" style="color:${expiring ? "var(--warning)" : "var(--success)"}">${expiring}</div><div class="kpi-foot">请在客户信息中维护起止日期</div></div>
    </div>

    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">客户列表与维保生命周期</h2>
          <p class="card-subtitle">支持导出客户全部数据（设备/报告/忽略规则/活跃与归档日志）；删除客户需输入 admin 密码并支持先导出备份</p>
        </div>
        <button class="btn btn-primary" id="cust-page-add">+ 新建客户</button>
      </div>
      ${state.customers.length === 0 ? `
        <div class="empty-state">
          <h3>暂无客户</h3>
          <p>点击「新建客户」录入客户名称与维保起止日期。</p>
        </div>
      ` : `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>客户名称</th>
                <th>维保起止日期</th>
                <th>联系人 / 位置</th>
                <th>设备数 (服/存/交/虚)</th>
                <th>巡检批次 (活跃/归档)</th>
                <th>报告数 (活跃/归档)</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              ${state.customers.map(c => `
                <tr>
                  <td><strong>${esc(c.name)}</strong>${c.description ? `<div class="muted" style="font-size:11.5px">${esc(c.description)}</div>` : ""}</td>
                  <td>${fmtMaintenanceBadge(c)}</td>
                  <td>${esc(c.contact || "-")} / ${esc(c.location || "-")}</td>
                  <td class="mono">${c.device_count} (${c.type_counts?.server || 0}/${c.type_counts?.storage || 0}/${c.type_counts?.switch || 0}/${c.type_counts?.virtualization || 0})</td>
                  <td class="mono">${c.inspection_run_count || 0} / <span class="muted">${c.archived_run_count || 0}</span></td>
                  <td class="mono">${c.report_count || 0} / <span class="muted">${c.archived_report_count || 0}</span></td>
                  <td style="white-space:nowrap">
                    <button class="btn btn-sm" data-cm-enter="${esc(c.name)}">进入</button>
                    <button class="btn btn-sm btn-teal" data-cm-export="${esc(c.name)}">导出全部数据</button>
                    <button class="btn btn-sm" data-cm-archive="${esc(c.name)}" title="将超过30天的日志和报告移入归档目录">归档&gt;30天</button>
                    <button class="btn btn-sm" data-cm-edit="${esc(c.name)}">编辑</button>
                    <button class="btn btn-sm btn-danger" data-cm-del="${esc(c.name)}">删除</button>
                  </td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      `}
    </div>
  `;

  document.getElementById("cust-page-add").onclick = () => openCustomerModal();
  root.querySelectorAll("[data-cm-enter]").forEach(b => {
    b.onclick = async () => {
      state.currentCustomer = b.dataset.cmEnter;
      syncCustomerSelect();
      await loadCustomerData(state.currentCustomer);
      switchView("devices");
    };
  });
  root.querySelectorAll("[data-cm-export]").forEach(b => {
    b.onclick = () => downloadFile(`/api/customers/${enc(b.dataset.cmExport)}/export-all`)
      .then(() => toast(`已开始下载「${b.dataset.cmExport}」全量数据备份 (.zip)`))
      .catch(err => toast(err.message, "err"));
  });
  root.querySelectorAll("[data-cm-archive]").forEach(b => {
    b.onclick = async () => {
      const cname = b.dataset.cmArchive;
      try {
        const res = await api(`/api/customers/${enc(cname)}/archive`, { method: "POST", json: { days: 30 } });
        toast(`归档完成：日志批次 ${res.archived_runs} 个、报告 ${res.archived_reports} 份`);
        await loadCustomersOnly();
        if (state.currentCustomer === cname) await loadCustomerData(cname);
        renderCustomers(root);
      } catch (err) { toast(err.message, "err"); }
    };
  });
  root.querySelectorAll("[data-cm-edit]").forEach(b => {
    b.onclick = () => {
      const c = state.customers.find(x => x.name === b.dataset.cmEdit);
      if (c) openCustomerModal(c);
    };
  });
  root.querySelectorAll("[data-cm-del]").forEach(b => {
    b.onclick = () => {
      const c = state.customers.find(x => x.name === b.dataset.cmDel);
      if (c) openDeleteCustomerModal(c);
    };
  });
}

// ---------- Import Single-File Go Tool Result JSON ZIP ----------
function openGoResultImportModal() {
  if (!state.currentCustomer) return toast("请先创建并选择客户", "warn");
  openModal(
    `导入单文件巡检工具结果 (.zip) · ${state.currentCustomer}`,
    `<div class="form-grid" style="grid-template-columns:1fr">
      <div class="muted" style="font-size:12.5px;line-height:1.6">
        支持上传 <strong>srv_inspect_tool</strong> / <strong>storage_inspect_tool</strong> / <strong>sw_inspect_tool</strong> / <strong>vmware_inspect_tool</strong> 巡检产生的 <code>.zip</code> 结果 JSON 集合包（或单个结果 <code>.json</code>），导入后生成一次标准巡检批次与 MD 报告，可直接进入排版工作台调整模块、标记忽略项并输出 Word。
      </div>
      <div class="field">
        <label>选择结果压缩包 (.zip) 或单文件 (.json)*</label>
        <input type="file" id="goimp-file" accept=".zip,.json" />
      </div>
      <div class="field">
        <label>报告标题（可选）</label>
        <input type="text" id="goimp-title" value="${esc(state.currentCustomer)} 机房设备巡检报告" />
      </div>
      <div class="field">
        <label>巡检人员</label>
        <input type="text" id="goimp-inspector" value="${esc((state.settings && state.settings.default_inspector_name) || "运维工程师")}" />
      </div>
      <div class="field">
        <label><input type="checkbox" id="goimp-open-studio" checked /> 导入完成后直接生成 MD 报告并进入排版工作台</label>
      </div>
      <div id="goimp-err" class="auth-err hidden"></div>
    </div>`,
    [
      { label: "取消" },
      {
        label: "开始导入",
        cls: "btn-primary",
        onClick: async (btn) => {
          const fi = document.getElementById("goimp-file");
          const errEl = document.getElementById("goimp-err");
          if (!fi || !fi.files || !fi.files[0]) {
            errEl.textContent = "请先选择 .zip 或 .json 文件";
            errEl.classList.remove("hidden");
            return;
          }
          errEl.classList.add("hidden");
          btn.disabled = true;
          btn.textContent = "导入解析中...";
          const openStudio = document.getElementById("goimp-open-studio").checked;
          const fd = new FormData();
          fd.append("file", fi.files[0]);
          fd.append("auto_report", String(openStudio));
          fd.append("inspector_name", document.getElementById("goimp-inspector").value.trim() || "运维工程师");
          fd.append("report_title", document.getElementById("goimp-title").value.trim());
          try {
            const res = await api(`/api/customers/${enc(state.currentCustomer)}/offline-tools/import-result-zip`, {
              method: "POST",
              body: fd,
            });
            closeModal();
            toast(`已成功导入 ${res.parsed_count} 台设备巡检结果`);
            await loadCustomersOnly();
            await loadCustomerData(state.currentCustomer);
            if (openStudio && res.report && res.report.json_file) {
              await openReportStudio(res.report.json_file);
            } else {
              switchView("logs");
            }
          } catch (err) {
            errEl.textContent = err.message;
            errEl.classList.remove("hidden");
            btn.disabled = false;
            btn.textContent = "开始导入";
          }
        },
      },
    ]
  );
}

// ---------- View: Offline Single-File Go Tools Download & Export devices.json ----------
let _offlineLatestCache = null; // { ok, updated_at, tools, error, checked }

async function refreshOfflineLatest(root, manual = false) {
  const chip = document.getElementById("ot-latest-chip");
  if (chip) chip.textContent = "正在检查最新版本...";
  try {
    const res = await api("/api/offline-tools/latest");
    _offlineLatestCache = { ...res, checked: true };
    if (manual) {
      toast(res.ok ? `已同步最新版本清单（${res.updated_at || "刚刚"}）` : `暂时无法获取最新清单（离线或网络超时），继续显示内置地址`, res.ok ? "ok" : "warn");
    }
    if (state.view === "offline_tools") renderOfflineTools(root || document.getElementById("view-root"));
  } catch (err) {
    _offlineLatestCache = { ok: false, tools: {}, error: err.message, checked: true };
    if (manual) toast(`检查更新失败：${err.message}`, "warn");
    if (chip) chip.textContent = "离线模式（显示内置地址）";
  }
}

async function renderOfflineTools(root) {
  setHeader("离线巡检工具", "静态单文件 Go 工具 · 仅分发编译产物（源码保持私有）");
  if (!state.offlineTools || !state.offlineTools.length) {
    try {
      const res = await api("/api/offline-tools");
      state.offlineTools = res.tools || [];
    } catch (err) {
      root.innerHTML = `<div class="card empty-state"><h3>加载失败</h3><p>${esc(err.message)}</p></div>`;
      return;
    }
  }
  const cust = state.currentCustomer;
  const countsByType = { server: 0, storage: 0, switch: 0, virtualization: 0 };
  for (const d of state.devices) {
    if (countsByType[d.device_type] !== undefined) countsByType[d.device_type] += 1;
  }
  const latestMap = (_offlineLatestCache && _offlineLatestCache.ok && _offlineLatestCache.tools) ? _offlineLatestCache.tools : {};
  const statusChip = !_offlineLatestCache
    ? "未检查更新"
    : (_offlineLatestCache.ok ? `已同步清单 · ${String(_offlineLatestCache.updated_at || "").slice(0, 10)}` : "离线模式（内置链接）");

  root.innerHTML = `
    <div class="card">
      <div class="toolbar">
        <div>
          <h2 class="card-title">单文件离线巡检工具（U 盘 / 隔离网命令行使用）</h2>
          <p class="card-subtitle">本平台仅负责可直连巡检与归档出报告。遇到隔离机房时，从公开二进制发布仓库直下对应单文件工具（<strong>源码仓库保持私有</strong>），并将导出的 <code>*_{工具ID}_devices.json</code> 或 <code>devices.json</code> 放到工具<strong>同目录</strong>直接启动加载（专属文件名优先匹配，4 款工具同目录互不冲突，数据目录分别为 <code>srv_data</code> / <code>storage_data</code> / <code>sw_data</code> / <code>VMware_data</code>），或启动后在界面导入 Excel/JSON。</p>
        </div>
        <div class="toolbar-group">
          <span class="badge ${_offlineLatestCache && _offlineLatestCache.ok ? "badge-success" : "badge-neutral"}" id="ot-latest-chip" style="font-size:11.5px">${esc(statusChip)}</span>
          <button class="btn btn-sm" id="ot-check-latest">检查最新版本</button>
          <button class="btn btn-primary btn-sm" id="ot-import-zip">导入结果 JSON 包 (.zip)</button>
          <label style="font-size:12.5px"><input type="checkbox" id="ot-include-pwd" /> 导出 JSON 时包含明文密码（仅限受控运维 U 盘）</label>
          ${hasPerm("can_manage_settings") ? `<button class="btn btn-sm" id="ot-edit-versions">维护版本与链接</button>` : ""}
        </div>
      </div>
    </div>

    <div class="offline-tool-grid">
      ${state.offlineTools.map(t => {
        const cnt = countsByType[t.device_type] || 0;
        const cmds = (t.usage_commands || []).join("\n");
        const rem = latestMap[t.id] || null;
        const dispVer = (rem && rem.version) ? rem.version : t.version;
        const winUrl = (rem && rem.win_url) ? rem.win_url : (t.win_url || "");
        const linuxUrl = (rem && rem.linux_url) ? rem.linux_url : (t.linux_url || "");
        const relUrl = (rem && rem.release_url) ? rem.release_url : (t.release_url || "");
        const winSize = (rem && rem.win_size) ? ` (${(rem.win_size / 1048576).toFixed(1)} MB)` : "";
        const linSize = (rem && rem.linux_size) ? ` (${(rem.linux_size / 1048576).toFixed(1)} MB)` : "";
        const winSha = (rem && rem.win_sha256) ? rem.win_sha256 : "";
        const linSha = (rem && rem.linux_sha256) ? rem.linux_sha256 : "";
        return `
          <div class="offline-tool-card">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
              <div>
                <h3 style="margin:0;font-size:16px">${esc(t.name)}</h3>
                <div class="mono muted" style="font-size:12px;margin-top:2px">${esc(t.id)} · ${esc(TYPE_LABELS[t.device_type] || t.device_type)}</div>
              </div>
              <span class="badge ${rem ? "badge-success" : "badge-info"} mono" title="${rem ? `更新于 ${esc(rem.updated_at || "")}` : "内置默认版本"}">${esc(dispVer)}${rem ? " 最新" : ""}</span>
            </div>
            <p style="margin:0;font-size:12.8px;line-height:1.55">${esc(t.summary)}</p>
            <div class="muted" style="font-size:12px"><strong>支持协议/范围：</strong>${esc(t.protocols_desc)}</div>
            <div class="muted" style="font-size:12px"><strong>单文件名称：</strong><code>${esc(t.win_binary)}</code>${winSize} / <code>${esc(t.linux_binary)}</code>${linSize}</div>
            <div class="toolbar-group">
              ${winUrl ? `<a class="btn btn-sm btn-primary" href="${esc(winUrl)}" target="_blank" rel="noopener noreferrer">下载 Windows (.exe)</a>` : ""}
              ${linuxUrl ? `<a class="btn btn-sm" href="${esc(linuxUrl)}" target="_blank" rel="noopener noreferrer">下载 Linux</a>` : ""}
              ${relUrl ? `<a class="btn btn-sm btn-ghost" href="${esc(relUrl)}" target="_blank" rel="noopener noreferrer">发布页</a>` : ""}
              ${t.repo_url ? `<a class="btn btn-sm btn-ghost" href="${esc(t.repo_url)}" target="_blank" rel="noopener noreferrer">源码仓库</a>` : ""}
              <button class="btn btn-sm btn-teal" data-ot-export="${esc(t.id)}" ${cust ? "" : "disabled"}>导出 ${cust ? `「${esc(cust)}」` : ""}devices.json (${cnt} 台)</button>
            </div>
            ${(winSha || linSha) ? `<div class="muted mono" style="font-size:10.5px;word-break:break-all;line-height:1.45">${winSha ? `Win SHA256: ${esc(winSha.slice(0, 16))}...` : ""}${winSha && linSha ? " · " : ""}${linSha ? `Linux SHA256: ${esc(linSha.slice(0, 16))}...` : ""}</div>` : ""}
            <div>
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
                <span class="muted" style="font-size:11.8px;font-weight:600">离线使用命令</span>
                <button class="btn btn-sm btn-ghost" data-ot-copy="${esc(t.id)}">复制命令</button>
              </div>
              <pre class="cli-box" id="ot-cmd-${esc(t.id)}">${esc(cmds)}</pre>
            </div>
            ${t.notes ? `<div class="muted" style="font-size:11.8px">${esc(t.notes)}</div>` : ""}
          </div>`;
      }).join("")}
    </div>
  `;

  const chkBtn = document.getElementById("ot-check-latest");
  if (chkBtn) chkBtn.onclick = () => refreshOfflineLatest(root, true);
  if (!_offlineLatestCache) {
    refreshOfflineLatest(root, false);
  }

  const impZipBtn = document.getElementById("ot-import-zip");
  if (impZipBtn) impZipBtn.onclick = () => openGoResultImportModal();
  root.querySelectorAll("[data-ot-export]").forEach(b => {
    b.onclick = async () => {
      if (!cust) return toast("请先选择客户", "warn");
      const incPwd = document.getElementById("ot-include-pwd").checked;
      try {
        await downloadFile(`/api/customers/${enc(cust)}/offline-tools/${enc(b.dataset.otExport)}/export-devices?include_passwords=${incPwd}`);
        toast(`已导出 ${b.dataset.otExport} 原生 devices.json${incPwd ? "（含明文密码，请妥善保管）" : "（密码已留空）"}`);
      } catch (err) { toast(err.message, "err"); }
    };
  });
  root.querySelectorAll("[data-ot-copy]").forEach(b => {
    b.onclick = async () => {
      const pre = document.getElementById(`ot-cmd-${b.dataset.otCopy}`);
      if (!pre) return;
      try {
        await navigator.clipboard.writeText(pre.textContent || "");
        toast("已复制使用命令");
      } catch {
        toast("复制失败，请手动选中复制", "warn");
      }
    };
  });
  const editBtn = document.getElementById("ot-edit-versions");
  if (editBtn) {
    editBtn.onclick = () => {
      openModal(
        "维护离线工具版本与下载地址",
        `<div style="display:flex;flex-direction:column;gap:10px">
          ${state.offlineTools.map((t, idx) => `
            <div style="padding:10px;border:1px solid var(--border);border-radius:8px;display:grid;grid-template-columns:140px 90px 1fr 1fr;gap:8px;align-items:center">
              <strong style="font-size:12.5px">${esc(t.name)}</strong>
              <input type="text" class="ot-e-ver" data-i="${idx}" value="${esc(t.version)}" placeholder="v1.0.0" />
              <input type="url" class="ot-e-repo" data-i="${idx}" value="${esc(t.repo_url)}" placeholder="GitHub 仓库地址" />
              <input type="url" class="ot-e-rel" data-i="${idx}" value="${esc(t.release_url)}" placeholder="Releases 下载地址" />
            </div>`).join("")}
        </div>`,
        [
          { label: "取消" },
          {
            label: "保存",
            cls: "btn-primary",
            onClick: async () => {
              const updated = state.offlineTools.map((t, idx) => ({
                ...t,
                version: document.querySelector(`.ot-e-ver[data-i="${idx}"]`).value.trim() || t.version,
                repo_url: document.querySelector(`.ot-e-repo[data-i="${idx}"]`).value.trim(),
                release_url: document.querySelector(`.ot-e-rel[data-i="${idx}"]`).value.trim(),
              }));
              try {
                const res = await api("/api/offline-tools", { method: "PUT", json: { tools: updated } });
                state.offlineTools = res.tools || updated;
                closeModal();
                toast("离线工具版本与链接已更新");
                renderOfflineTools(root);
              } catch (err) { toast(err.message, "err"); }
            },
          },
        ],
        true
      );
    };
  }
}

// ---------- API Reference Modal (for Command Sets view) ----------
async function openApiReferenceModal() {
  openModal(
    "Redfish 与存储 API 参考手册",
    `<div class="muted" style="padding:20px;text-align:center">正在加载...</div>`,
    [{ label: "关闭" }],
    true
  );
  try {
    if (!state.apiRefMarkdown) {
      const res = await api("/api/docs/api-reference");
      state.apiRefMarkdown = res.content || "";
    }
    const body = document.getElementById("modal-body");
    if (body) body.innerHTML = `<div class="md-preview">${renderMarkdownSafe(state.apiRefMarkdown)}</div>`;
  } catch (err) {
    const body = document.getElementById("modal-body");
    if (body) body.innerHTML = `<div class="auth-err">${esc(err.message)}</div>`;
  }
}

// ---------- Report MD Layout Studio ----------
async function openReportStudio(jsonPath) {
  try {
    const [detail, presetRes, rulesRes] = await Promise.all([
      api(`/api/customers/${enc(state.currentCustomer)}/reports/detail?path=${enc(jsonPath)}`),
      api("/api/reports/presets"),
      api(`/api/customers/${enc(state.currentCustomer)}/ignore-rules`),
    ]);
    state.reportPresets = presetRes.presets || [];
    state.activeStudio = {
      jsonFile: detail.json_file,
      mdFile: detail.md_file,
      docxFile: detail.docx_file,
      data: detail.data,
      markdown: detail.markdown || "",
      ignoreRules: rulesRes.rules || [],
      leftTab: "layout", // layout | anomalies | summary
      rightTab: "preview", // preview | source
      dirty: false,
    };
    switchView("report_studio");
  } catch (err) {
    toast(`打开排版工作台失败：${err.message}`, "err");
  }
}

function recomputeStudioStatsLocal(data) {
  const devices = data.devices || [];
  const anoms = data.anomalies || [];
  const active = anoms.filter(a => !a.ignored);
  const ignored = anoms.filter(a => a.ignored);
  const byDev = new Map();
  const hadAny = new Set();
  for (const a of active) {
    const k = a.device_id || a.ip || a.device_name;
    if (!k) continue;
    if (!byDev.has(k)) byDev.set(k, []);
    byDev.get(k).push(a.severity);
  }
  for (const a of anoms) {
    const k = a.device_id || a.ip || a.device_name;
    if (k) hadAny.add(k);
  }
  for (const d of devices) {
    const k = d.device_id || d.ip || d.device_name;
    if (hadAny.has(k)) {
      const sevs = byDev.get(k) || [];
      if (sevs.includes("critical")) d.health_status = "critical";
      else if (sevs.includes("warning")) d.health_status = "warning";
      else if (d.run_status === "failed" || d.run_status === "skipped") d.health_status = "unknown";
      else d.health_status = "healthy";
      d.health_label = HEALTH_LABELS[d.health_status] || "未知";
      d.list_status = d.health_status === "healthy" ? "正常" : "异常";
    }
  }
  const catMap = new Map();
  for (const a of active) {
    const ct = a.category_title || a.category || "综合检查";
    if (!catMap.has(ct)) catMap.set(ct, { title: ct, critical: 0, warning: 0, total: 0 });
    const entry = catMap.get(ct);
    if (a.severity === "critical") entry.critical += 1;
    else entry.warning += 1;
    entry.total = entry.critical + entry.warning;
  }
  data.category_stats = [...catMap.values()];
  data.stats = {
    total: devices.length,
    healthy: devices.filter(d => d.health_status === "healthy").length,
    warning: devices.filter(d => d.health_status === "warning").length,
    critical: devices.filter(d => d.health_status === "critical").length,
    unknown: devices.filter(d => d.health_status === "unknown").length,
    critical_issues: active.filter(a => a.severity === "critical").length,
    warning_issues: active.filter(a => a.severity === "warning").length,
    ignored_issues: ignored.length,
    false_positive_issues: ignored.filter(a => a.ignore_type === "false_positive").length,
  };
  data.overall_status = data.stats.critical > 0
    ? "存在严重故障（需优先处理）"
    : (data.stats.warning > 0 ? "存在告警项（需关注跟进）" : (data.stats.unknown > 0 && data.stats.healthy === 0 ? "部分设备未能完成检查" : "整体运行正常"));
}

function renderA4BarChartSVG(title, items) {
  const maxVal = Math.max(1, ...items.map(x => x.val));
  const bw = 38;
  const gap = 22;
  const w = Math.max(260, items.length * (bw + gap) + 56);
  const h = 155;
  const baseY = 118;
  const maxH = 82;
  const bars = items.map((it, i) => {
    const bh = it.val > 0 ? Math.max(4, Math.round((it.val / maxVal) * maxH)) : 0;
    const x = 34 + i * (bw + gap);
    const y = baseY - bh;
    return `
      <rect x="${x}" y="${y}" width="${bw}" height="${bh}" fill="${it.color}" rx="2"/>
      ${it.val > 0 ? `<text x="${x + bw / 2}" y="${y - 4}" text-anchor="middle" font-size="10.5" font-weight="700" fill="#262626">${it.val}</text>` : ""}
      <text x="${x + bw / 2}" y="${baseY + 14}" text-anchor="middle" font-size="10" fill="#4b5563">${esc(it.label)}</text>`;
  }).join("");
  return `
    <div class="a4-chart-card">
      <div style="font-size:11.5px;font-weight:700;color:#1f2937;margin-bottom:4px">${esc(title)}</div>
      <svg viewBox="0 0 ${w} ${h}" width="100%" style="max-height:155px">
        <line x1="24" y1="${baseY}" x2="${w - 16}" y2="${baseY}" stroke="#bfbfbf" stroke-width="1"/>
        ${bars}
      </svg>
    </div>`;
}

function stCls(lbl) {
  if (lbl === "正常" || lbl === "通过") return "st-ok";
  if (lbl === "关注" || lbl === "已忽略" || lbl === "误报") return "st-info";
  if (lbl === "告警" || lbl === "警告") return "st-warn";
  if (lbl === "严重" || lbl === "异常") return "st-crit";
  if (lbl === "失败" || lbl === "采集失败") return "st-fail";
  return "";
}

function buildStudioMarkdownPreview(data) {
  const mods = ((data.layout && data.layout.modules) || []).filter(m => m.enabled);
  const bodyTitles = [];
  let cno = 0;
  for (const m of mods) {
    if (m.id === "cover" || m.id === "toc") continue;
    cno += 1;
    bodyTitles.push([cno, m.id, m.label]);
  }
  const numMap = Object.fromEntries(bodyTitles.map(([n, id]) => [id, n]));
  const st = data.stats || {};
  const devices = data.devices || [];
  const allAnoms = data.anomalies || [];
  const activeAnoms = allAnoms.filter(a => !a.ignored);
  const ignoredAnoms = allAnoms.filter(a => a.ignored);
  const infoItems = data.info_findings || [];
  const catStats = data.category_stats || [];
  const recs = (data.recommendation_items || []).filter(r => !r.ignored && (r.text || "").trim());
  const matrixCats = data.matrix_categories || [];

  const parts = [];
  for (const m of mods) {
    const o = m.options || {};
    if (m.id === "cover") {
      const logo = o.show_logo && state.brand && state.brand.has_logo && state.brand.logo_url
        ? `<img class="a4-cover-logo" src="${esc(state.brand.logo_url)}" alt="logo" />` : "";
      parts.push(`
        <div class="a4-cover">
          ${logo}
          <h1>${esc(data.title)}</h1>
          <div style="color:#666;font-size:12.5px;margin-bottom:18px">${esc(data.org_name || "")}</div>
          <table style="max-width:400px;margin:0 auto">
            <tr><th style="width:120px">客户名称</th><td>${esc(data.customer_name)}</td></tr>
            <tr><th>巡检日期</th><td>${esc(data.inspection_date_display || data.inspection_date)}</td></tr>
            <tr><th>总体结论</th><td>${esc(data.overall_status)}</td></tr>
            <tr><th>巡检人员</th><td>${esc(data.inspector_name || "-")}</td></tr>
            ${data.reviewer_name ? `<tr><th>复核人员</th><td>${esc(data.reviewer_name)}</td></tr>` : ""}
          </table>
        </div>`);
    } else if (m.id === "toc") {
      if (bodyTitles.length) {
        parts.push(`<h2>目录</h2><div style="padding-left:10px">${bodyTitles.map(([n, , l]) => `<div style="margin:4px 0">${n}. ${esc(l)}</div>`).join("")}</div>`);
      }
    } else if (m.id === "overview") {
      const paras = (data.overview_paragraphs || [data.executive_summary || ""]).filter(Boolean);
      parts.push(`<h2>${numMap[m.id]}. 巡检概览</h2>${paras.map(p => `<p>${esc(p)}</p>`).join("")}`);
      if (o.show_kpi_table !== false) {
        parts.push(`<table><thead><tr><th>设备总数</th><th>正常</th><th>告警</th><th>严重</th><th>采集失败</th><th>严重问题</th><th>告警问题</th><th>忽略/误报</th></tr></thead><tbody><tr>
          <td style="text-align:center"><strong>${st.total || 0}</strong></td>
          <td style="text-align:center" class="st-ok">${st.healthy || 0}</td>
          <td style="text-align:center" class="st-warn">${st.warning || 0}</td>
          <td style="text-align:center" class="st-crit">${st.critical || 0}</td>
          <td style="text-align:center" class="st-fail">${st.unknown || 0}</td>
          <td style="text-align:center" class="st-crit">${st.critical_issues || 0}</td>
          <td style="text-align:center" class="st-warn">${st.warning_issues || 0}</td>
          <td style="text-align:center" class="st-info">${st.ignored_issues || 0}</td>
        </tr></tbody></table>`);
      }
    } else if (m.id === "charts") {
      const show1 = o.show_status_chart !== false;
      const show2 = o.show_category_chart !== false;
      if (show1 || show2) {
        const c1 = show1 ? renderA4BarChartSVG("图 1  设备健康状态分布（台）", [
          { label: "正常", val: st.healthy || 0, color: "#5B8C6E" },
          { label: "告警", val: st.warning || 0, color: "#C99746" },
          { label: "严重", val: st.critical || 0, color: "#B85252" },
          { label: "失败", val: st.unknown || 0, color: "#8B95A1" },
        ]) : "";
        const c2 = show2 ? renderA4BarChartSVG("图 2  问题分类统计（项）", catStats.length
          ? catStats.slice(0, 6).map(c => ({ label: c.title, val: c.total, color: c.critical > 0 ? "#B85252" : "#C99746" }))
          : [{ label: "无异常", val: 0, color: "#8B95A1" }]) : "";
        parts.push(`<h2>${numMap[m.id]}. 统计图表</h2><div class="a4-charts">${c1}${c2}</div>`);
      }
    } else if (m.id === "device_list") {
      const target = o.scope === "anomalies_only" ? devices.filter(d => d.health_status !== "healthy") : devices;
      parts.push(`<h2>${numMap[m.id]}. 设备列表</h2>`);
      if (!target.length) {
        parts.push(`<p style="color:#666">无符合条件的设备。</p>`);
      } else {
        const hdrs = ["序号", "设备名称", "管理 IP", "类型"];
        if (o.show_location) hdrs.push("位置");
        if (o.show_model !== false) hdrs.push("型号");
        if (o.show_serial !== false) hdrs.push("序列号");
        if (o.show_status !== false) hdrs.push("状态");
        const rows = target.map((d, i) => {
          const sl = d.health_status === "healthy" ? "正常" : "异常";
          const tds = [`<td>${i + 1}</td>`, `<td>${esc(d.device_name)}</td>`, `<td>${esc(d.ip || d.bmc_ip)}</td>`, `<td>${esc(d.device_type_label)}</td>`];
          if (o.show_location) tds.push(`<td>${esc(d.location || "-")}</td>`);
          if (o.show_model !== false) tds.push(`<td>${esc(d.model || "-")}</td>`);
          if (o.show_serial !== false) tds.push(`<td>${esc(d.serial_number || "-")}</td>`);
          if (o.show_status !== false) tds.push(`<td class="${stCls(sl)}">${sl}</td>`);
          return `<tr>${tds.join("")}</tr>`;
        }).join("");
        parts.push(`<table><thead><tr>${hdrs.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table>`);
      }
    } else if (m.id === "anomalies") {
      parts.push(`<h2>${numMap[m.id]}. 告警列表</h2>`);
      if (!activeAnoms.length) {
        parts.push(`<p class="st-ok">本次巡检未发现活跃的严重或告警级别问题。</p>`);
      } else {
        parts.push(`<table><thead><tr><th>#</th><th>级别</th><th>设备 / IP</th><th>巡检项</th><th>问题描述</th><th>处理建议</th></tr></thead><tbody>${
          activeAnoms.slice(0, 80).map((a, i) => `<tr>
            <td>${i + 1}</td>
            <td class="${stCls(a.severity_label)}">${esc(a.severity_label)}</td>
            <td>${esc(a.device_name)}<br>${esc(a.ip)}</td>
            <td>${esc(a.category_title || a.item)}</td>
            <td>${esc(a.detail)}</td>
            <td>${esc(a.suggestion || "-")}</td>
          </tr>`).join("")
        }</tbody></table>`);
      }
      if (o.show_category_stats !== false && catStats.length) {
        parts.push(`<div style="font-weight:700;margin:8px 0 4px">问题分类统计</div><table><thead><tr><th>巡检项</th><th>严重</th><th>告警</th><th>合计</th></tr></thead><tbody>${
          catStats.map(c => `<tr><td>${esc(c.title)}</td><td class="${c.critical ? "st-crit" : ""}">${c.critical}</td><td class="${c.warning ? "st-warn" : ""}">${c.warning}</td><td><strong>${c.total}</strong></td></tr>`).join("")
        }</tbody></table>`);
      }
      if (o.show_info_findings !== false && infoItems.length) {
        parts.push(`<div style="font-weight:700;margin:8px 0 4px">需关注的历史日志 / 提示项（不计入异常统计）</div><table><thead><tr><th>#</th><th>级别</th><th>设备</th><th>说明</th></tr></thead><tbody>${
          infoItems.slice(0, 30).map((f, i) => `<tr><td>${i + 1}</td><td class="st-info">关注</td><td>${esc(f.device_name)}</td><td>${esc(f.detail)}</td></tr>`).join("")
        }</tbody></table>`);
      }
      if (o.show_ignored !== "hidden" && ignoredAnoms.length) {
        parts.push(`<div style="font-weight:700;margin:8px 0 4px">已确认忽略 / 误报项说明（不计入异常统计）</div><table><thead><tr><th>#</th><th>标记</th><th>原级别</th><th>设备</th><th>告警内容</th><th>说明原因</th></tr></thead><tbody>${
          ignoredAnoms.map((a, i) => {
            const tl = a.ignore_type === "false_positive" ? "误报" : "已忽略";
            return `<tr><td>${i + 1}</td><td class="st-info">${tl}</td><td>${esc(a.severity_label)}</td><td>${esc(a.device_name)}</td><td>${esc(a.detail)}</td><td>${esc(a.ignore_reason || "人工确认豁免")}</td></tr>`;
          }).join("")
        }</tbody></table>`);
      }
    } else if (m.id === "recommendations") {
      parts.push(`<h2>${numMap[m.id]}. 处理意见</h2>`);
      if (!recs.length) parts.push(`<p>各设备运行状态平稳，建议保持常规巡检周期。</p>`);
      else parts.push(`<ol style="padding-left:20px">${recs.map(r => `<li style="margin:4px 0">${esc(r.text)}</li>`).join("")}</ol>`);
    } else if (m.id === "device_details") {
      const target = o.scope === "anomalies_only" ? devices.filter(d => d.health_status !== "healthy") : devices;
      parts.push(`<h2>${numMap[m.id]}. 设备详细信息</h2>`);
      const anyTbl = ["show_hw_table", "show_pools", "show_drives", "show_check_items"].some(k => o[k] !== false);
      if (anyTbl) {
        parts.push(target.length ? target.slice(0, 20).map((d, idx) => {
          const hw = d.hardware_info || {};
          const sl = d.health_status === "healthy" ? "正常" : "异常";
          const blocks = [`<h3>${numMap[m.id]}.${idx + 1} ${esc(d.device_name)}（${esc(d.ip || d.bmc_ip)}）— <span class="${stCls(sl)}">${sl}</span></h3>`];
          if (o.show_hw_table !== false) {
            blocks.push(`<table><tr><th>厂商/型号</th><td>${esc(`${d.vendor || ""} ${d.model || ""}`.trim() || "-")}</td><th>序列号</th><td>${esc(d.serial_number || "-")}</td></tr>
              <tr><th>BIOS / BMC</th><td>${esc(hw.bios_version || "-")} / ${esc(hw.bmc_version || "-")}</td><th>CPU / 内存</th><td>${esc(hw.cpu_summary || "-")} / ${esc(hw.memory_summary || "-")}</td></tr></table>`);
          }
          if (o.show_pools !== false && (d.pools || []).length) {
            blocks.push(`<table><thead><tr><th>存储池</th><th>RAID</th><th>总容量</th><th>使用率</th><th>状态</th></tr></thead><tbody>${d.pools.map(p => `<tr><td>${esc(p.name)}</td><td>${esc(p.raid)}</td><td>${esc(p.total)}</td><td>${esc(p.used_pct)}</td><td class="${stCls(p.status)}">${esc(p.status)}</td></tr>`).join("")}</tbody></table>`);
          }
          if (o.show_drives !== false && (d.drives || []).length) {
            blocks.push(`<table><thead><tr><th>槽位</th><th>类型</th><th>容量</th><th>状态</th><th>SSD 健康度</th></tr></thead><tbody>${d.drives.slice(0, 12).map(dr => `<tr><td>${esc(dr.name)}</td><td>${esc(dr.media_proto)}</td><td>${esc(dr.capacity)}</td><td class="${stCls(dr.status)}">${esc(dr.status)}</td><td>${esc(dr.ssd_health)}</td></tr>`).join("")}</tbody></table>`);
          }
          if (o.show_check_items !== false && (d.check_items || []).length) {
            blocks.push(`<table><thead><tr><th>巡检项</th><th>巡检内容</th><th>结果</th><th>说明</th></tr></thead><tbody>${d.check_items.map(ci => `<tr><td>${esc(ci.title)}</td><td>${esc(ci.content)}</td><td class="${stCls(ci.status_label)}">${esc(ci.status_label)}</td><td>${esc(ci.issue_text || "-")}</td></tr>`).join("")}</tbody></table>`);
          }
          return blocks.join("");
        }).join("") : `<p style="color:#666">当前筛选条件下无设备明细。</p>`);
        if (target.length > 20) parts.push(`<p style="color:#666">（预览仅展示前 20 台，导出 Word / Markdown 将包含全部 ${target.length} 台设备）</p>`);
      }
      if (o.show_matrix !== false && matrixCats.length && devices.length) {
        parts.push(`<div style="font-weight:700;margin:10px 0 4px">巡检项状态矩阵</div><table><thead><tr><th>管理 IP</th>${matrixCats.map(c => `<th>${esc(c.title)}</th>`).join("")}</tr></thead><tbody>${
          devices.slice(0, 30).map(d => {
            const mp = Object.fromEntries((d.check_items || []).map(ci => [ci.key, ci.status_label]));
            return `<tr><td>${esc(d.ip || d.bmc_ip)}</td>${matrixCats.map(c => `<td class="${stCls(mp[c.key])}">${esc(mp[c.key] || "-")}</td>`).join("")}</tr>`;
          }).join("")
        }</tbody></table>`);
      }
    }
  }
  parts.push(`<div style="border-top:1px solid #bfbfbf;margin-top:22px;padding-top:8px;font-size:12px">巡检人：${esc(data.inspector_name || "____")}　复核人：${esc(data.reviewer_name || "____")}　日期：${esc(data.inspection_date || "")}</div>`);
  return parts.join("");
}

function renderReportStudio(root) {
  const stObj = state.activeStudio;
  if (!stObj || !stObj.data) {
    switchView("reports");
    return;
  }
  const d = stObj.data;
  const lay = d.layout || { preset_id: "standard", modules: [] };
  const mods = lay.modules || [];
  setHeader("MD 报告排版工作台", `${d.customer_name} · ${d.title}`);

  const buildModuleOptionsHtml = (m) => {
    const o = m.options || {};
    const i = m.id;
    if (i === "cover") {
      return `
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_logo" ${o.show_logo !== false ? "checked" : ""} /> 显示平台 LOGO</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="page_break_after" ${o.page_break_after !== false ? "checked" : ""} /> 封面后分页</label>`;
    }
    if (i === "toc") {
      return `<label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="page_break_after" ${o.page_break_after !== false ? "checked" : ""} /> 目录后分页</label>`;
    }
    if (i === "overview") {
      return `<label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_kpi_table" ${o.show_kpi_table !== false ? "checked" : ""} /> 显示 KPI 指标表</label>`;
    }
    if (i === "charts") {
      return `
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_status_chart" ${o.show_status_chart !== false ? "checked" : ""} /> 设备状态分布图</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_category_chart" ${o.show_category_chart !== false ? "checked" : ""} /> 问题分类统计图</label>`;
    }
    if (i === "device_list") {
      return `
        <select class="st-opt-sel select-sm" data-mod="${i}" data-k="scope">
          <option value="all" ${o.scope !== "anomalies_only" ? "selected" : ""}>全部设备</option>
          <option value="anomalies_only" ${o.scope === "anomalies_only" ? "selected" : ""}>仅异常设备</option>
        </select>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_location" ${o.show_location ? "checked" : ""} /> 位置列</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_model" ${o.show_model !== false ? "checked" : ""} /> 型号列</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_serial" ${o.show_serial !== false ? "checked" : ""} /> 序列号列</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_status" ${o.show_status !== false ? "checked" : ""} /> 状态列</label>`;
    }
    if (i === "anomalies") {
      return `
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_category_stats" ${o.show_category_stats !== false ? "checked" : ""} /> 分类统计表</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_info_findings" ${o.show_info_findings !== false ? "checked" : ""} /> 关注提示项</label>
        <select class="st-opt-sel select-sm" data-mod="${i}" data-k="show_ignored">
          <option value="appendix" ${o.show_ignored !== "hidden" ? "selected" : ""}>已忽略：附录透明留痕</option>
          <option value="hidden" ${o.show_ignored === "hidden" ? "selected" : ""}>已忽略：完全隐藏</option>
        </select>`;
    }
    if (i === "device_details") {
      return `
        <select class="st-opt-sel select-sm" data-mod="${i}" data-k="scope">
          <option value="all" ${o.scope !== "anomalies_only" ? "selected" : ""}>全部设备</option>
          <option value="anomalies_only" ${o.scope === "anomalies_only" ? "selected" : ""}>仅异常设备</option>
        </select>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_hw_table" ${o.show_hw_table !== false ? "checked" : ""} /> 硬件配置</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_pools" ${o.show_pools !== false ? "checked" : ""} /> 存储池</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_drives" ${o.show_drives !== false ? "checked" : ""} /> 硬盘列表</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_check_items" ${o.show_check_items !== false ? "checked" : ""} /> 检查项明细</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_matrix" ${o.show_matrix !== false ? "checked" : ""} /> 状态矩阵</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="show_failed" ${o.show_failed !== false ? "checked" : ""} /> 失败明细</label>
        <label><input type="checkbox" class="st-opt" data-mod="${i}" data-k="page_break_per_device" ${o.page_break_per_device ? "checked" : ""} /> 每台分页</label>`;
    }
    return "";
  };

  root.innerHTML = `
    <div class="card" style="padding:12px 16px">
      <div class="toolbar">
        <div class="toolbar-group">
          <button class="btn btn-sm" id="stu-back">← 返回报告列表</button>
          <span class="badge ${d.stats?.critical ? "badge-critical" : (d.stats?.warning ? "badge-warning" : "badge-healthy")}" id="stu-overall-badge">${esc(d.overall_status)}</span>
          ${stObj.dirty ? `<span class="badge badge-warning">未保存修改</span>` : `<span class="badge badge-info">已同步保存</span>`}
        </div>
        <div class="toolbar-group">
          <button class="btn btn-sm btn-polish" id="stu-polish">AI 润色</button>
          <button class="btn btn-sm" id="stu-save">保存排版</button>
          <button class="btn btn-sm btn-teal" id="stu-dl-md">导出 Markdown (.md)</button>
          <button class="btn btn-sm btn-primary" id="stu-dl-docx">输出 Word (.docx)</button>
        </div>
      </div>
    </div>

    <div class="studio-shell">
      <div class="studio-left">
        <div class="card" style="padding:12px 14px">
          <div class="tabs" style="margin-bottom:10px">
            <button class="tab-btn ${stObj.leftTab === "layout" ? "active" : ""}" data-sltab="layout">模块排版</button>
            <button class="tab-btn ${stObj.leftTab === "anomalies" ? "active" : ""}" data-sltab="anomalies">告警与忽略 (${(d.anomalies || []).length})</button>
            <button class="tab-btn ${stObj.leftTab === "summary" ? "active" : ""}" data-sltab="summary">概览与建议</button>
          </div>

          ${stObj.leftTab === "layout" ? `
            <div class="field" style="margin-bottom:10px">
              <label>排版预设模版</label>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                ${(state.reportPresets || []).map(p => `
                  <button type="button" class="btn btn-sm ${lay.preset_id === p.id ? "btn-primary" : ""}" data-stu-preset="${esc(p.id)}" title="${esc(p.description || "")}">${esc(p.name)}</button>`).join("")}
                <button type="button" class="btn btn-sm btn-ghost" id="stu-save-preset">+ 存为自定义模版</button>
              </div>
            </div>
            <div class="form-grid" style="margin-bottom:10px">
              <div class="field span-2"><label>报告标题</label><input type="text" id="stu-title" value="${esc(d.title || "")}" /></div>
              <div class="field"><label>巡检人</label><input type="text" id="stu-inspector" value="${esc(d.inspector_name || "")}" /></div>
              <div class="field"><label>复核人</label><input type="text" id="stu-reviewer" value="${esc(d.reviewer_name || "")}" placeholder="可选" /></div>
            </div>
            <div class="muted" style="font-size:11.5px;margin-bottom:6px">拖拽或点击 ↑↓ 调整模块顺序（章节号自动重排）</div>
            <div class="mod-list" id="stu-mod-list">
              ${mods.map((m, idx) => `
                <div class="mod-item" draggable="true" data-midx="${idx}">
                  <div class="mod-item-head">
                    <label style="font-weight:600;font-size:13px;display:inline-flex;align-items:center;gap:6px;cursor:pointer">
                      <span class="muted" style="cursor:grab">⋮⋮</span>
                      <input type="checkbox" class="st-mod-en" data-midx="${idx}" ${m.enabled ? "checked" : ""} />
                      ${esc(m.label)}
                    </label>
                    <div style="display:flex;gap:3px">
                      <button type="button" class="btn btn-sm btn-ghost" data-mod-up="${idx}" ${idx === 0 ? "disabled" : ""} style="padding:2px 6px">↑</button>
                      <button type="button" class="btn btn-sm btn-ghost" data-mod-dn="${idx}" ${idx === mods.length - 1 ? "disabled" : ""} style="padding:2px 6px">↓</button>
                    </div>
                  </div>
                  ${buildModuleOptionsHtml(m) ? `<div class="mod-opts">${buildModuleOptionsHtml(m)}</div>` : ""}
                </div>`).join("")}
            </div>
          ` : ""}

          ${stObj.leftTab === "anomalies" ? `
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
              <span class="muted" style="font-size:12px">活跃 ${d.stats?.critical_issues + d.stats?.warning_issues || 0} 项 · 已忽略/误报 ${d.stats?.ignored_issues || 0} 项</span>
              <button type="button" class="btn btn-sm" id="stu-manage-rules">客户长期忽略规则 (${(stObj.ignoreRules || []).length})</button>
            </div>
            ${!(d.anomalies || []).length ? `<div class="muted" style="padding:16px;text-align:center">本次报告无告警项</div>` : `
              <div style="display:flex;flex-direction:column;gap:8px">
                ${(d.anomalies || []).map((a, idx) => `
                  <div class="anom-edit-card ${a.ignored ? "is-ignored" : ""}">
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
                      <div>
                        <span class="badge badge-${a.severity === "critical" ? "critical" : "warning"}">${esc(a.severity_label)}</span>
                        <strong>${esc(a.device_name)}</strong> <span class="muted mono">${esc(a.ip)}</span>
                        ${a.ignored ? `<span class="badge badge-info">${a.ignore_type === "false_positive" ? "误报" : "已忽略"}</span>` : ""}
                      </div>
                      <div style="display:flex;gap:4px">
                        ${a.ignored
                          ? `<button type="button" class="btn btn-sm" data-anom-restore="${idx}">恢复</button>`
                          : `<button type="button" class="btn btn-sm" data-anom-fp="${idx}">标记误报</button>
                             <button type="button" class="btn btn-sm" data-anom-ig="${idx}">忽略</button>`}
                      </div>
                    </div>
                    <div>${esc(a.detail)}</div>
                    ${a.ignored && a.ignore_reason ? `<div class="muted">原因：${esc(a.ignore_reason)}</div>` : ""}
                  </div>`).join("")}
              </div>`}
          ` : ""}

          ${stObj.leftTab === "summary" ? `
            <div class="field" style="margin-bottom:12px">
              <label>巡检概览综述文字（可直接修改）</label>
              <textarea id="stu-exec-summary" rows="5">${esc((d.overview_paragraphs || [d.executive_summary || ""]).join("\n"))}</textarea>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
              <label style="font-size:12.5px;font-weight:600;color:var(--text-muted)">处理意见列表（可编辑 / 忽略 / 新增）</label>
              <button type="button" class="btn btn-sm" id="stu-add-rec">+ 新增一条建议</button>
            </div>
            <div style="display:flex;flex-direction:column;gap:8px">
              ${(d.recommendation_items || []).map((r, idx) => `
                <div class="rec-edit-row ${r.ignored ? "is-ignored" : ""}">
                  <textarea class="stu-rec-txt" data-ridx="${idx}">${esc(r.text)}</textarea>
                  <div style="display:flex;flex-direction:column;gap:4px">
                    <button type="button" class="btn btn-sm" data-rec-tog="${idx}">${r.ignored ? "恢复" : "忽略"}</button>
                    <button type="button" class="btn btn-sm btn-danger" data-rec-del="${idx}">删</button>
                  </div>
                </div>`).join("")}
            </div>
          ` : ""}
        </div>
      </div>

      <div class="studio-right">
        <div class="studio-right-head">
          <div class="tabs" style="margin:0;border:0">
            <button class="tab-btn ${stObj.rightTab === "preview" ? "active" : ""}" data-srtab="preview">A4 版式预览</button>
            <button class="tab-btn ${stObj.rightTab === "source" ? "active" : ""}" data-srtab="source">Markdown 源码</button>
          </div>
          <span class="muted" style="font-size:11.8px">修改左侧后实时刷新；「保存排版」更新 Markdown，点击「输出 Word」即时生成交付版 .docx</span>
        </div>
        <div class="studio-preview-body" id="stu-preview-body"></div>
      </div>
    </div>
  `;

  const refreshPreview = () => {
    const pv = document.getElementById("stu-preview-body");
    if (!pv) return;
    if (stObj.rightTab === "preview") {
      pv.innerHTML = `<div class="a4-paper">${buildStudioMarkdownPreview(d)}</div>`;
    } else {
      pv.innerHTML = `<pre class="log-viewer" style="max-height:none">${esc(stObj.markdown || "（点击「保存排版」后刷新完整 Markdown 源码）")}</pre>`;
    }
    const ob = document.getElementById("stu-overall-badge");
    if (ob) {
      ob.textContent = d.overall_status;
      ob.className = `badge ${d.stats?.critical ? "badge-critical" : (d.stats?.warning ? "badge-warning" : "badge-healthy")}`;
    }
  };
  refreshPreview();

  const saveStudio = async (silent = false, withDocx = false) => {
    const res = await api("/api/reports/save-layout", {
      method: "POST",
      json: {
        customer_name: state.currentCustomer,
        path: stObj.jsonFile,
        title: d.title,
        inspector_name: d.inspector_name,
        reviewer_name: d.reviewer_name,
        executive_summary: d.executive_summary,
        overview_paragraphs: d.overview_paragraphs,
        layout: d.layout,
        anomalies_updates: (d.anomalies || []).map(a => ({
          id: a.id,
          ignored: !!a.ignored,
          ignore_type: a.ignore_type || "",
          ignore_reason: a.ignore_reason || "",
        })),
        recommendation_items: d.recommendation_items || [],
        generate_docx: !!withDocx,
      },
    });
    stObj.data = res.data;
    stObj.markdown = res.markdown || "";
    stObj.jsonFile = res.json_file;
    stObj.mdFile = res.md_file;
    stObj.docxFile = res.docx_file;
    stObj.dirty = false;
    await loadCustomerData(state.currentCustomer);
    if (!silent) toast(withDocx ? "已保存并生成 Word (.docx)" : "排版已保存并同步更新 Markdown");
    renderReportStudio(root);
  };

  document.getElementById("stu-back").onclick = () => {
    state.activeStudio = null;
    switchView("reports");
  };
  document.getElementById("stu-save").onclick = () => saveStudio(false, false).catch(e => toast(e.message, "err"));
  document.getElementById("stu-dl-md").onclick = async () => {
    try {
      if (stObj.dirty) await saveStudio(true, false);
      await downloadFile(`/api/customers/${enc(state.currentCustomer)}/reports/download?path=${enc(stObj.mdFile)}`);
    } catch (err) { toast(err.message, "err"); }
  };
  document.getElementById("stu-dl-docx").onclick = async () => {
    try {
      if (stObj.dirty) await saveStudio(true, true);
      await downloadFile(`/api/customers/${enc(state.currentCustomer)}/reports/download?path=${enc(stObj.docxFile)}`);
    } catch (err) { toast(err.message, "err"); }
  };
  document.getElementById("stu-polish").onclick = () => {
    if (stObj.dirty) {
      saveStudio(true).then(() => openPolishModal(d.title, stObj.jsonFile, () => openReportStudio(stObj.jsonFile))).catch(e => toast(e.message, "err"));
    } else {
      openPolishModal(d.title, stObj.jsonFile, () => openReportStudio(stObj.jsonFile));
    }
  };

  root.querySelectorAll("[data-sltab]").forEach(b => {
    b.onclick = () => { stObj.leftTab = b.dataset.sltab; renderReportStudio(root); };
  });
  root.querySelectorAll("[data-srtab]").forEach(b => {
    b.onclick = async () => {
      stObj.rightTab = b.dataset.srtab;
      if (stObj.rightTab === "source" && stObj.dirty) {
        try { await saveStudio(true); return; } catch {}
      }
      renderReportStudio(root);
    };
  });

  // Layout controls
  root.querySelectorAll("[data-stu-preset]").forEach(b => {
    b.onclick = () => {
      const p = (state.reportPresets || []).find(x => x.id === b.dataset.stuPreset);
      if (!p) return;
      d.layout = JSON.parse(JSON.stringify(p.layout));
      stObj.dirty = true;
      renderReportStudio(root);
    };
  });
  const savePresetBtn = document.getElementById("stu-save-preset");
  if (savePresetBtn) {
    savePresetBtn.onclick = () => {
      openModal(
        "保存为自定义 MD 排版模版",
        `<div class="form-grid" style="grid-template-columns:1fr">
          <div class="field"><label>模版名称*</label><input type="text" id="pr-name" placeholder="如：月度精简版" /></div>
          <div class="field"><label>备注说明</label><input type="text" id="pr-desc" placeholder="可选" /></div>
        </div>`,
        [
          { label: "取消" },
          {
            label: "保存模版",
            cls: "btn-primary",
            onClick: async () => {
              try {
                const res = await api("/api/reports/presets", {
                  method: "POST",
                  json: {
                    name: document.getElementById("pr-name").value.trim(),
                    description: document.getElementById("pr-desc").value.trim(),
                    layout: d.layout,
                  },
                });
                state.reportPresets = res.presets || state.reportPresets;
                d.layout.preset_id = res.preset.id;
                closeModal();
                toast(`已保存自定义模版「${res.preset.name}」`);
                renderReportStudio(root);
              } catch (err) { toast(err.message, "err"); }
            },
          },
        ]
      );
    };
  }
  const tIn = document.getElementById("stu-title");
  if (tIn) tIn.oninput = () => { d.title = tIn.value; stObj.dirty = true; refreshPreview(); };
  const iIn = document.getElementById("stu-inspector");
  if (iIn) iIn.oninput = () => { d.inspector_name = iIn.value; stObj.dirty = true; refreshPreview(); };
  const rIn = document.getElementById("stu-reviewer");
  if (rIn) rIn.oninput = () => { d.reviewer_name = rIn.value; stObj.dirty = true; refreshPreview(); };

  root.querySelectorAll(".st-mod-en").forEach(chk => {
    chk.onchange = () => {
      mods[Number(chk.dataset.midx)].enabled = chk.checked;
      stObj.dirty = true;
      refreshPreview();
    };
  });
  root.querySelectorAll(".st-opt").forEach(chk => {
    chk.onchange = () => {
      const m = mods.find(x => x.id === chk.dataset.mod);
      if (m) m.options[chk.dataset.k] = chk.checked;
      stObj.dirty = true;
      refreshPreview();
    };
  });
  root.querySelectorAll(".st-opt-sel").forEach(sel => {
    sel.onchange = () => {
      const m = mods.find(x => x.id === sel.dataset.mod);
      if (m) m.options[sel.dataset.k] = sel.value;
      stObj.dirty = true;
      refreshPreview();
    };
  });
  root.querySelectorAll("[data-mod-up]").forEach(b => {
    b.onclick = () => {
      const i = Number(b.dataset.modUp);
      if (i > 0) { [mods[i - 1], mods[i]] = [mods[i], mods[i - 1]]; stObj.dirty = true; renderReportStudio(root); }
    };
  });
  root.querySelectorAll("[data-mod-dn]").forEach(b => {
    b.onclick = () => {
      const i = Number(b.dataset.modDn);
      if (i < mods.length - 1) { [mods[i + 1], mods[i]] = [mods[i], mods[i + 1]]; stObj.dirty = true; renderReportStudio(root); }
    };
  });

  // Drag-and-drop reorder
  let dragIdx = -1;
  root.querySelectorAll(".mod-item").forEach(el => {
    el.addEventListener("dragstart", () => { dragIdx = Number(el.dataset.midx); el.classList.add("dragging"); });
    el.addEventListener("dragend", () => { el.classList.remove("dragging"); root.querySelectorAll(".mod-item").forEach(x => x.classList.remove("drag-over")); });
    el.addEventListener("dragover", e => { e.preventDefault(); el.classList.add("drag-over"); });
    el.addEventListener("dragleave", () => el.classList.remove("drag-over"));
    el.addEventListener("drop", e => {
      e.preventDefault();
      const targetIdx = Number(el.dataset.midx);
      if (dragIdx >= 0 && dragIdx !== targetIdx) {
        const [moved] = mods.splice(dragIdx, 1);
        mods.splice(targetIdx, 0, moved);
        stObj.dirty = true;
        renderReportStudio(root);
      }
    });
  });

  // Anomalies ignore/false-positive handlers
  const promptIgnore = (anom, igType) => {
    const lbl = igType === "false_positive" ? "标记误报" : "忽略告警";
    openModal(
      `${lbl} · ${anom.device_name}`,
      `<div class="form-grid" style="grid-template-columns:1fr">
        <div class="muted" style="font-size:12.5px;background:var(--surface-2);padding:8px 10px;border-radius:6px">${esc(anom.detail)}</div>
        <div class="field"><label>说明原因（可选，用于附录留痕）</label><input type="text" id="ig-reason" placeholder="${igType === "false_positive" ? "如：现场确认传感器误报" : "如：PSU2 未接市电，已知豁免"}" /></div>
        <div class="field"><label><input type="checkbox" id="ig-persist" /> 同时存为该客户长期忽略规则（后续新报告自动豁免）</label></div>
        <div class="field" id="ig-scope-wrap" style="display:none">
          <label>规则范围</label>
          <select id="ig-scope">
            <option value="device">仅此设备（${esc(anom.device_name)} / ${esc(anom.ip)}）</option>
            <option value="customer">该客户全部设备同类告警</option>
          </select>
          <label style="margin-top:6px">匹配关键字</label>
          <input type="text" id="ig-kw" value="${esc((anom.detail || "").slice(0, 40))}" />
        </div>
      </div>`,
      [
        { label: "取消" },
        {
          label: `确认${lbl}`,
          cls: "btn-primary",
          onClick: async () => {
            const reason = document.getElementById("ig-reason").value.trim();
            const persist = document.getElementById("ig-persist").checked;
            anom.ignored = true;
            anom.ignore_type = igType;
            anom.ignore_reason = reason;
            recomputeStudioStatsLocal(d);
            stObj.dirty = true;
            if (persist) {
              try {
                const rr = await api(`/api/customers/${enc(state.currentCustomer)}/ignore-rules`, {
                  method: "POST",
                  json: {
                    scope: document.getElementById("ig-scope").value,
                    device_id: anom.device_id || "",
                    device_name: anom.device_name || "",
                    ip: anom.ip || "",
                    category: anom.category || "",
                    keyword: document.getElementById("ig-kw").value.trim() || anom.detail.slice(0, 30),
                    ignore_type: igType,
                    reason,
                  },
                });
                stObj.ignoreRules = rr.rules || stObj.ignoreRules;
                toast("已加入客户长期忽略规则");
              } catch (err) { toast(err.message, "err"); }
            }
            closeModal();
            renderReportStudio(root);
          },
        },
      ]
    );
    const pChk = document.getElementById("ig-persist");
    if (pChk) pChk.onchange = () => { document.getElementById("ig-scope-wrap").style.display = pChk.checked ? "flex" : "none"; };
  };

  root.querySelectorAll("[data-anom-fp]").forEach(b => {
    b.onclick = () => promptIgnore(d.anomalies[Number(b.dataset.anomFp)], "false_positive");
  });
  root.querySelectorAll("[data-anom-ig]").forEach(b => {
    b.onclick = () => promptIgnore(d.anomalies[Number(b.dataset.anomIg)], "ignored");
  });
  root.querySelectorAll("[data-anom-restore]").forEach(b => {
    b.onclick = () => {
      const a = d.anomalies[Number(b.dataset.anomRestore)];
      if (!a) return;
      a.ignored = false; a.ignore_type = ""; a.ignore_reason = ""; a.rule_id = "";
      recomputeStudioStatsLocal(d);
      stObj.dirty = true;
      renderReportStudio(root);
    };
  });
  const rulesBtn = document.getElementById("stu-manage-rules");
  if (rulesBtn) {
    rulesBtn.onclick = () => {
      const rules = stObj.ignoreRules || [];
      openModal(
        `客户长期忽略规则 · ${state.currentCustomer}`,
        rules.length ? `
          <div class="table-wrap"><table><thead><tr><th>类型</th><th>范围</th><th>关键字</th><th>原因</th><th>操作</th></tr></thead><tbody>
            ${rules.map(r => `<tr>
              <td><span class="badge badge-info">${r.ignore_type === "false_positive" ? "误报" : "忽略"}</span></td>
              <td>${r.scope === "device" ? esc(r.device_name || r.ip || "单设备") : "全客户"}</td>
              <td class="mono">${esc(r.keyword)}</td>
              <td>${esc(r.reason || "-")}</td>
              <td><button class="btn btn-sm btn-danger" data-rm-rule="${esc(r.id)}">删</button></td>
            </tr>`).join("")}
          </tbody></table></div>` : `<div class="muted" style="padding:18px;text-align:center">暂无长期忽略规则</div>`,
        [{ label: "关闭" }],
        true
      );
      document.querySelectorAll("[data-rm-rule]").forEach(rb => {
        rb.onclick = async () => {
          try {
            const rr = await api(`/api/customers/${enc(state.currentCustomer)}/ignore-rules/${enc(rb.dataset.rmRule)}`, { method: "DELETE" });
            stObj.ignoreRules = rr.rules || [];
            closeModal();
            toast("已删除忽略规则");
            renderReportStudio(root);
          } catch (err) { toast(err.message, "err"); }
        };
      });
    };
  }

  // Summary & recommendations controls
  const esTa = document.getElementById("stu-exec-summary");
  if (esTa) {
    esTa.oninput = () => {
      const lines = esTa.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      d.overview_paragraphs = lines;
      d.executive_summary = lines.join("");
      stObj.dirty = true;
      refreshPreview();
    };
  }
  const addRecBtn = document.getElementById("stu-add-rec");
  if (addRecBtn) {
    addRecBtn.onclick = () => {
      d.recommendation_items = d.recommendation_items || [];
      d.recommendation_items.push({ id: `r_${Date.now()}`, text: "请填写新的处理建议...", ignored: false });
      stObj.dirty = true;
      renderReportStudio(root);
    };
  }
  root.querySelectorAll(".stu-rec-txt").forEach(ta => {
    ta.oninput = () => {
      const r = d.recommendation_items[Number(ta.dataset.ridx)];
      if (r) { r.text = ta.value; stObj.dirty = true; refreshPreview(); }
    };
  });
  root.querySelectorAll("[data-rec-tog]").forEach(b => {
    b.onclick = () => {
      const r = d.recommendation_items[Number(b.dataset.recTog)];
      if (r) { r.ignored = !r.ignored; stObj.dirty = true; renderReportStudio(root); }
    };
  });
  root.querySelectorAll("[data-rec-del]").forEach(b => {
    b.onclick = () => {
      d.recommendation_items.splice(Number(b.dataset.recDel), 1);
      stObj.dirty = true;
      renderReportStudio(root);
    };
  });
}
