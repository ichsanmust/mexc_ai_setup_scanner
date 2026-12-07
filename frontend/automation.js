/* AI Automation Control Center — Protected by App Bearer JWT */

const AUTH_TOKEN_KEY = "mexc_auth_token";
const THEME_STORAGE_KEY = "mexc_dash_theme";

function applyTheme(theme) {
  const isDark = theme === "dark";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  localStorage.setItem(THEME_STORAGE_KEY, isDark ? "dark" : "light");
  const btn = document.getElementById("btnAutoTheme");
  if (btn) {
    btn.textContent = isDark ? "☀️ Light" : "🌙 Dark";
    btn.title = isDark ? "Ganti ke mode terang" : "Ganti ke mode gelap";
  }
}

function applySavedTheme() {
  const saved = localStorage.getItem(THEME_STORAGE_KEY) || "dark";
  applyTheme(saved === "light" ? "light" : "dark");
}

function getToken() {
  return localStorage.getItem(AUTH_TOKEN_KEY) || "";
}

function showToast(msg) {
  const el = document.getElementById("autoToast");
  if (!el) return;
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(window._autoToastTimer);
  window._autoToastTimer = setTimeout(() => { el.style.display = "none"; }, 3500);
}

async function apiFetch(url, options = {}) {
  const token = getToken();
  const headers = { ...(options.headers || {}) };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const resp = await fetch(url, { ...options, headers });
  if (resp.status === 401) {
    document.getElementById("authGate").style.display = "block";
    document.getElementById("autoApp").style.display = "none";
    throw new Error("Unauthorized");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
  return data;
}

function esc(val) {
  return String(val ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

let currentConfig = null;

function populateModelSelects(modelsPayload) {
  const list = Array.isArray(modelsPayload) ? modelsPayload : (modelsPayload?.models || []);
  const ids = ["cfgModelEntry", "cfgModelPm", "cfgModelPmRoutine"];
  ids.forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = '<option value="">— Ikuti Active Model —</option>';
    list.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.model_id;
      opt.textContent = `${m.name} [${m.provider}]`;
      sel.appendChild(opt);
    });
    if (prev) sel.value = prev;
  });
}

function renderConfig(cfg) {
  currentConfig = cfg;
  document.getElementById("cfgEnabled").checked = !!cfg.enabled;
  document.getElementById("cfgMode").value = cfg.mode || "OFF";
  document.getElementById("cfgMaxOpen").value = cfg.max_open_positions;
  document.getElementById("cfgMaxSameDir").value = cfg.max_same_direction;
  document.getElementById("cfgMaxDailyLoss").value = cfg.max_daily_loss_pct;
  document.getElementById("cfgMaxRiskTrade").value = cfg.max_risk_per_trade_pct;
  document.getElementById("cfgMaxSpread").value = cfg.max_spread_pct;
  document.getElementById("cfgMinConf").value = cfg.min_entry_confidence;
  document.getElementById("cfgStreakLimit").value = cfg.losing_streak_limit;
  document.getElementById("cfgCooldownMin").value = cfg.cooldown_minutes;
  document.getElementById("cfgSymCooldownMin").value = cfg.symbol_sl_cooldown_minutes;
  document.getElementById("cfgMinHoldMin").value = cfg.min_hold_minutes;
  document.getElementById("cfgActionCooldownMin").value = cfg.position_action_cooldown_minutes;
  document.getElementById("cfgPmPollSec").value = cfg.position_manager_poll_seconds ?? 60;
  document.getElementById("cfgPaperBalance").value = cfg.paper_initial_balance_usdt;

  document.getElementById("cfgModelEntry").value = cfg.entry_agent_model_id || "";
  document.getElementById("cfgModelPm").value = cfg.position_manager_model_id || "";
  document.getElementById("cfgModelPmRoutine").value = cfg.position_manager_routine_model_id || "";

  const rm = cfg.resolved_models || {};
  const fmtResolved = (r) => r ? `Efektif: ${r.model_id} (${r.provider})${r.is_override ? " • override" : " • Active Model"}` : "";
  document.getElementById("resolvedEntry").textContent = fmtResolved(rm.entry_agent);
  document.getElementById("resolvedPm").textContent = fmtResolved(rm.position_manager);
  document.getElementById("resolvedPmRoutine").textContent = fmtResolved(rm.position_manager_routine);

  const modeBadge = document.getElementById("autoModeBadge");
  modeBadge.textContent = `${cfg.mode}${cfg.enabled ? " • ON" : " • OFF"}`;
  modeBadge.className = `badge-pill ${cfg.enabled && cfg.mode !== "OFF" ? "badge-ok" : "badge-muted"}`;

  const killBadge = document.getElementById("autoKillBadge");
  const btnKill = document.getElementById("btnKillSwitch");
  if (cfg.kill_switch_active) {
    killBadge.textContent = "Kill Switch AKTIF";
    killBadge.className = "badge-pill badge-err";
    btnKill.textContent = "🟢 Nonaktifkan Kill Switch";
    btnKill.classList.add("active");
  } else {
    killBadge.textContent = "Kill Switch OFF";
    killBadge.className = "badge-pill badge-ok";
    btnKill.textContent = "🛑 Emergency Kill Switch";
    btnKill.classList.remove("active");
  }
}

function renderPortfolioAndSummary(pf, summary, comp) {
  const maxLoss = Number(currentConfig?.max_daily_loss_pct || 3);
  const dailyPct = Number(pf.daily_pnl_pct || 0);
  document.getElementById("kpiDailyPnl").textContent = `${dailyPct >= 0 ? "+" : ""}${dailyPct.toFixed(2)}%`;
  document.getElementById("kpiDailySub").textContent = `PnL: ${Number(pf.daily_total_pnl_usdt || 0).toFixed(2)} USDT • Batas: -${maxLoss.toFixed(2)}%`;

  const lossRatio = dailyPct < 0 && maxLoss > 0 ? Math.min(100, (Math.abs(dailyPct) / maxLoss) * 100) : 0;
  const bar = document.getElementById("barDailyLoss");
  bar.style.width = `${lossRatio}%`;
  bar.className = `auto-progress-fill ${lossRatio >= 80 ? "danger" : lossRatio >= 50 ? "warn" : ""}`;

  document.getElementById("kpiOpenPos").textContent = `${pf.open_positions_count} / ${currentConfig?.max_open_positions || 3}`;
  document.getElementById("kpiDirSub").textContent = `LONG: ${pf.long_count} | SHORT: ${pf.short_count} | Pending: ${pf.pending_limit_count || 0}`;

  document.getElementById("kpiStreak").textContent = `${pf.consecutive_losses} / ${currentConfig?.losing_streak_limit || 3}`;
  document.getElementById("kpiCircuitSub").textContent = `${(pf.active_circuit_events || []).length} circuit breaker aktif`;

  document.getElementById("kpiPaperEquity").textContent = `${Number(summary.equity_usdt || 0).toFixed(2)} USDT`;
  const avail = Number(summary.available_balance_usdt || 0).toFixed(2);
  const usedM = Number(summary.used_margin_usdt || 0).toFixed(2);
  const frozenM = Number(summary.frozen_margin_usdt || 0).toFixed(2);
  document.getElementById("kpiPaperSub").innerHTML =
    `Avail: <b>$${avail}</b> | Used: $${usedM} | Frozen: $${frozenM}<br/>` +
    `Return: ${summary.return_pct}% | WR: ${summary.winrate_pct}% | PF: ${summary.profit_factor} | MaxDD: ${summary.max_drawdown_pct}%`;

  const ai = comp.ai_managed || {};
  const st = comp.static_rules || {};
  document.getElementById("comparisonBox").innerHTML = `
    <strong>Perbandingan Paper (AI-Managed vs Static TP/SL):</strong><br/>
    • <b>AI-Managed:</b> ${ai.trades || 0} trade | WR ${ai.winrate_pct || 0}% | Total ${Number(ai.total_pnl_usdt || 0).toFixed(2)} USDT | PF ${ai.profit_factor || 0}<br/>
    • <b>Static Rules:</b> ${st.trades || 0} trade | WR ${st.winrate_pct || 0}% | Total ${Number(st.total_pnl_usdt || 0).toFixed(2)} USDT | PF ${st.profit_factor || 0}
  `;
}

function fmtPrice(val) {
  if (val == null || Number.isNaN(Number(val))) return "-";
  const n = Number(val);
  if (n === 0) return "0";
  if (Math.abs(n) >= 1000) return n.toFixed(2);
  if (Math.abs(n) >= 1) return n.toFixed(4);
  return n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

function renderPaperPositions(items) {
  const tb = document.getElementById("paperPositionsBody");
  if (!items || !items.length) {
    tb.innerHTML = '<tr><td colspan="9" style="color:var(--muted);">Belum ada posisi paper.</td></tr>';
    return;
  }
  tb.innerHTML = items.map((p) => {
    const qty = Number(p.remaining_qty || p.initial_qty || 0);
    const margin = Number(p.margin_usdt || 0);
    const risk = Number(p.risk_usdt || 0);
    const lev = Number(p.leverage || 5);
    const etype = esc(p.entry_type || "LIMIT");
    const actionBtn = p.status === "PENDING"
      ? `<button class="btn btn-secondary" type="button" onclick="cancelPaperOrder(${p.id})">Cancel</button>`
      : "-";
    return `
      <tr>
        <td>#${p.id}</td>
        <td><strong>${esc(p.symbol)}</strong><br/><small style="color:var(--muted);">${etype} • ${lev}x</small></td>
        <td><span class="badge-pill ${p.direction === "LONG" ? "badge-ok" : "badge-err"}">${esc(p.direction)}</span></td>
        <td>${esc(p.status)}${p.close_reason ? ` (${esc(p.close_reason)})` : ""}</td>
        <td style="white-space:nowrap;">
          Margin: <b>$${margin.toFixed(2)}</b><br/>
          <small style="color:var(--muted);">Risk: $${risk.toFixed(2)} • Qty: ${qty >= 10 ? qty.toFixed(2) : qty.toFixed(4)}</small>
        </td>
        <td>${fmtPrice(p.avg_entry_price || p.requested_entry_price)} / ${p.last_mark_price ? fmtPrice(p.last_mark_price) : "-"}</td>
        <td>${fmtPrice(p.stop_loss)} / ${fmtPrice(p.take_profit)}</td>
        <td>${Number(p.unrealized_pnl_usdt || 0).toFixed(2)} / <b>${Number(p.realized_pnl_usdt || 0).toFixed(2)}</b></td>
        <td>${actionBtn}</td>
      </tr>
    `;
  }).join("");
}

function renderCircuitEvents(items) {
  const tb = document.getElementById("circuitEventsBody");
  if (!items || !items.length) {
    tb.innerHTML = '<tr><td colspan="5" style="color:var(--muted);">Tidak ada circuit event.</td></tr>';
    return;
  }
  tb.innerHTML = items.map((ev) => {
    const active = !ev.resolved_at;
    return `
      <tr>
        <td><strong>${esc(ev.event_type)}</strong></td>
        <td>${ev.trigger_value ?? "-"} / ${ev.threshold_value ?? "-"}</td>
        <td>${ev.paused_until ? esc(ev.paused_until.replace("T", " ").slice(0, 16)) : "Manual"}</td>
        <td><span class="badge-pill ${active ? "badge-err" : "badge-ok"}">${active ? "AKTIF" : "RESOLVED"}</span></td>
        <td>${active ? `<button class="btn btn-secondary" type="button" onclick="resolveCircuit(${ev.id})">Resolve</button>` : "-"}</td>
      </tr>
    `;
  }).join("");
}

function renderDecisions(data) {
  document.getElementById("decisionsTotalBadge").textContent = `${data.total || 0} keputusan`;
  const tb = document.getElementById("decisionsBody");
  const items = data.items || [];
  if (!items.length) {
    tb.innerHTML = '<tr><td colspan="9" style="color:var(--muted);">Belum ada catatan keputusan AI.</td></tr>';
    return;
  }
  tb.innerHTML = items.map((d) => {
    const isPending = d.execution_status === "PENDING_APPROVAL";
    const statusCls = d.execution_status === "EXECUTED" ? "badge-ok" : d.execution_status === "REJECTED" || d.execution_status === "FAILED" ? "badge-err" : isPending ? "badge-warn" : "badge-muted";
    return `
      <tr>
        <td style="white-space:nowrap;">${esc((d.created_at || "").replace("T", " ").slice(0, 19))}</td>
        <td>${esc(d.decision_type)}</td>
        <td><strong>${esc(d.symbol)}</strong></td>
        <td><strong>${esc(d.ai_action)}</strong>${d.confidence != null ? ` (${Number(d.confidence).toFixed(0)}%)` : ""}</td>
        <td>${esc(d.model_used || "-")}<br/><small style="color:var(--muted);">${esc(d.provider_used || "-")}</small></td>
        <td><span class="badge-pill ${d.risk_check_passed ? "badge-ok" : "badge-err"}">${d.risk_check_passed ? "PASS" : "BLOCK"}</span></td>
        <td><span class="badge-pill ${statusCls}">${esc(d.execution_status)}</span></td>
        <td style="max-width:300px;">${esc(d.risk_reject_reason || d.reasoning || "-")}</td>
        <td>${isPending ? `<button class="btn btn-primary" type="button" onclick="decideApproval(${d.id}, 'approve')">Approve</button> <button class="btn btn-secondary" type="button" onclick="decideApproval(${d.id}, 'reject')">Reject</button>` : "-"}</td>
      </tr>
    `;
  }).join("");
}

window.cancelPaperOrder = async function (positionId) {
  try {
    await apiFetch(`/api/automation/paper/positions/${positionId}/cancel`, { method: "POST" });
    showToast(`Order Paper #${positionId} dibatalkan & margin dilepas.`);
    await loadLiveData();
  } catch (err) {
    showToast(`Gagal cancel: ${err.message}`);
  }
};

window.resolveCircuit = async function (eventId) {
  try {
    await apiFetch(`/api/automation/circuit-events/${eventId}/resolve`, { method: "POST" });
    showToast(`Circuit event #${eventId} diselesaikan.`);
    await loadAll();
  } catch (err) {
    showToast(`Gagal: ${err.message}`);
  }
};

window.decideApproval = async function (decisionId, verb) {
  try {
    const res = await apiFetch(`/api/automation/decisions/${decisionId}/${verb}`, { method: "POST" });
    showToast(res.message || `Decision #${decisionId} -> ${verb}`);
    await loadAll();
  } catch (err) {
    showToast(`Gagal: ${err.message}`);
  }
};

async function saveConfigPayload() {
  const payload = {
    enabled: document.getElementById("cfgEnabled").checked,
    mode: document.getElementById("cfgMode").value,
    max_open_positions: Number(document.getElementById("cfgMaxOpen").value),
    max_same_direction: Number(document.getElementById("cfgMaxSameDir").value),
    max_daily_loss_pct: Number(document.getElementById("cfgMaxDailyLoss").value),
    max_risk_per_trade_pct: Number(document.getElementById("cfgMaxRiskTrade").value),
    max_spread_pct: Number(document.getElementById("cfgMaxSpread").value),
    min_entry_confidence: Number(document.getElementById("cfgMinConf").value),
    losing_streak_limit: Number(document.getElementById("cfgStreakLimit").value),
    cooldown_minutes: Number(document.getElementById("cfgCooldownMin").value),
    symbol_sl_cooldown_minutes: Number(document.getElementById("cfgSymCooldownMin").value),
    min_hold_minutes: Number(document.getElementById("cfgMinHoldMin").value),
    position_action_cooldown_minutes: Number(document.getElementById("cfgActionCooldownMin").value),
    position_manager_poll_seconds: Number(document.getElementById("cfgPmPollSec").value),
    paper_initial_balance_usdt: Number(document.getElementById("cfgPaperBalance").value),
    entry_agent_model_id: document.getElementById("cfgModelEntry").value || "",
    position_manager_model_id: document.getElementById("cfgModelPm").value || "",
    position_manager_routine_model_id: document.getElementById("cfgModelPmRoutine").value || "",
  };
  const saved = await apiFetch("/api/automation/config", { method: "POST", body: JSON.stringify(payload) });
  renderConfig(saved);
  showToast("Konfigurasi automasi tersimpan.");
}

async function loadLiveData() {
  const [pf, summary, comp, positions, events, decisions] = await Promise.all([
    apiFetch("/api/automation/portfolio-state"),
    apiFetch("/api/automation/paper/summary"),
    apiFetch("/api/automation/paper/comparison"),
    apiFetch("/api/automation/paper/positions?limit=30"),
    apiFetch("/api/automation/circuit-events?limit=20"),
    apiFetch("/api/automation/decisions?limit=40"),
  ]);
  renderPortfolioAndSummary(pf, summary, comp);
  renderPaperPositions(positions.items);
  renderCircuitEvents(events.items);
  renderDecisions(decisions);
}

async function loadAll() {
  const [models, cfg] = await Promise.all([
    apiFetch("/api/ai/models"),
    apiFetch("/api/automation/config"),
  ]);
  populateModelSelects(models);
  renderConfig(cfg);
  await loadLiveData();
}

async function init() {
  applySavedTheme();
  document.getElementById("btnAutoTheme")?.addEventListener("click", () => {
    const curr = document.documentElement.getAttribute("data-theme");
    applyTheme(curr === "dark" ? "light" : "dark");
  });

  if (!getToken()) {
    document.getElementById("authGate").style.display = "block";
    return;
  }
  try {
    await apiFetch("/api/auth/me");
  } catch (_) {
    document.getElementById("authGate").style.display = "block";
    return;
  }

  document.getElementById("authGate").style.display = "none";
  document.getElementById("autoApp").style.display = "flex";
  try {
    await loadAll();
  } catch (err) {
    showToast(`Gagal memuat data automasi: ${err.message}`);
  }

  // Auto-refresh live KPI, Paper Positions, Circuit Events & AI Decisions every 10s
  // (only when tab is visible; does not overwrite config form inputs while editing)
  setInterval(() => {
    if (document.visibilityState === "visible") {
      loadLiveData().catch(() => {});
    }
  }, 10000);

  document.getElementById("btnRefreshAll").addEventListener("click", () => loadAll().then(() => showToast("Data diperbarui.")));
  document.getElementById("btnQuickSaveMode").addEventListener("click", () => saveConfigPayload().catch((e) => showToast(e.message)));
  document.getElementById("btnSaveConfig").addEventListener("click", () => saveConfigPayload().catch((e) => showToast(e.message)));

  document.getElementById("btnKillSwitch").addEventListener("click", async () => {
    const nextActive = !(currentConfig && currentConfig.kill_switch_active);
    try {
      const cfg = await apiFetch("/api/automation/kill-switch", {
        method: "POST",
        body: JSON.stringify({ active: nextActive, reason: nextActive ? "Emergency Kill Switch via Dashboard" : "Resumed via Dashboard" }),
      });
      renderConfig(cfg);
      showToast(nextActive ? "🛑 Kill Switch AKTIF!" : "🟢 Kill Switch dinonaktifkan.");
      await loadAll();
    } catch (e) {
      showToast(`Gagal: ${e.message}`);
    }
  });

  document.getElementById("btnCloseAll").addEventListener("click", async () => {
    if (!confirm("Aktifkan Kill Switch dan tutup seluruh posisi Paper aktif?")) return;
    try {
      const res = await apiFetch("/api/automation/close-all", { method: "POST" });
      showToast(`Close All selesai: ${res.closed_paper_positions.length} ditutup, ${res.canceled_paper_orders.length} dibatalkan.`);
      await loadAll();
    } catch (e) {
      showToast(`Gagal: ${e.message}`);
    }
  });

  document.getElementById("btnResetPaper").addEventListener("click", async () => {
    if (!confirm("Reset seluruh histori Paper Trading ke saldo awal?")) return;
    try {
      await apiFetch("/api/automation/paper/reset", { method: "POST" });
      showToast("Paper account di-reset.");
      await loadAll();
    } catch (e) {
      showToast(`Gagal: ${e.message}`);
    }
  });

  document.getElementById("btnReconcile").addEventListener("click", async () => {
    try {
      const rep = await apiFetch("/api/automation/reconcile", { method: "POST" });
      if (rep.healthy) {
        showToast(`✅ MEXC & DB sinkron sehat (${rep.mexc_open_count} posisi MEXC).`);
      } else if (rep.errors && rep.errors.length) {
        showToast(`⚠ Reconcile: ${rep.errors[0]}`);
      } else {
        showToast(`⚠ Reconcile: ${rep.missing_hard_sl.length} tanpa hard SL, ${rep.orphan_exchange_positions.length} orphan, ${rep.closed_locally_synced.length} disinkronkan.`);
      }
    } catch (e) {
      showToast(`Gagal reconcile: ${e.message}`);
    }
  });
}

document.addEventListener("DOMContentLoaded", init);
