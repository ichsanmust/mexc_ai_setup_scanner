/* AI Automation Control Center — Protected by App Bearer JWT */

const AUTH_TOKEN_KEY = "mexc_auth_token";
const THEME_STORAGE_KEY = "mexc_dash_theme";

const SUN_ICON_SVG = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"></circle><path d="M12 2v2"></path><path d="M12 20v2"></path><path d="m4.93 4.93 1.41 1.41"></path><path d="m17.66 17.66 1.41 1.41"></path><path d="M2 12h2"></path><path d="M20 12h2"></path><path d="m6.34 17.66-1.41 1.41"></path><path d="m19.07 4.93-1.41 1.41"></path></svg>`;
const MOON_ICON_SVG = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"></path></svg>`;

function applyTheme(theme) {
  const isDark = theme === "dark";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  localStorage.setItem(THEME_STORAGE_KEY, isDark ? "dark" : "light");
  const btn = document.getElementById("btnAutoTheme");
  if (btn) {
    btn.innerHTML = isDark ? SUN_ICON_SVG : MOON_ICON_SVG;
    btn.title = isDark ? "Ganti ke mode terang" : "Ganti ke mode gelap";
    btn.setAttribute("aria-label", btn.title);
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

async function withButtonLoading(btn, loadingLabel, fn) {
  if (!btn || btn.disabled) return;
  const origHtml = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = `<span class="auto-spinner"></span>${esc(loadingLabel)}`;
  try {
    return await fn();
  } finally {
    btn.disabled = false;
    btn.innerHTML = origHtml;
  }
}

function showConfirmModal({ title, message, confirmText = "Ya, Lanjutkan", danger = true }) {
  return new Promise((resolve) => {
    const backdrop = document.getElementById("confirmModalBackdrop");
    const titleEl = document.getElementById("confirmModalTitle");
    const msgEl = document.getElementById("confirmModalMessage");
    const btnOk = document.getElementById("btnConfirmOk");
    const btnCancel = document.getElementById("btnConfirmCancel");
    if (!backdrop || !btnOk || !btnCancel) {
      resolve(window.confirm(message));
      return;
    }

    titleEl.textContent = title;
    msgEl.textContent = message;
    btnOk.textContent = confirmText;
    btnOk.className = danger ? "btn-kill" : "btn btn-primary";
    backdrop.classList.add("open");

    const cleanup = (answer) => {
      backdrop.classList.remove("open");
      btnOk.removeEventListener("click", onOk);
      btnCancel.removeEventListener("click", onCancel);
      backdrop.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKey);
      resolve(answer);
    };
    const onOk = () => cleanup(true);
    const onCancel = () => cleanup(false);
    const onBackdrop = (e) => { if (e.target === backdrop) cleanup(false); };
    const onKey = (e) => { if (e.key === "Escape") cleanup(false); };

    btnOk.addEventListener("click", onOk);
    btnCancel.addEventListener("click", onCancel);
    backdrop.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKey);
  });
}

async function apiFetch(url, options = {}) {
  const token = getToken();
  const headers = { ...(options.headers || {}) };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const resp = await fetch(url, { ...options, headers });
  if (resp.status === 401) {
    const tb = document.getElementById("autoTopbar");
    if (tb) tb.style.display = "none";
    document.getElementById("authGate").style.display = "block";
    document.getElementById("autoApp").style.display = "none";
    throw new Error("Unauthorized");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    let errMsg = `HTTP ${resp.status}`;
    if (typeof data.detail === "string" && data.detail.trim()) {
      errMsg = data.detail;
    } else if (Array.isArray(data.detail) && data.detail.length > 0) {
      errMsg = data.detail
        .map((e) => {
          const field = Array.isArray(e?.loc) ? e.loc.filter((x) => x !== "body").join(".") : "";
          const msg = e?.msg || JSON.stringify(e);
          return field ? `${field}: ${msg}` : msg;
        })
        .join(" | ");
    } else if (data.detail && typeof data.detail === "object") {
      errMsg = data.detail.message || JSON.stringify(data.detail);
    }
    throw new Error(errMsg);
  }
  return data;
}

function esc(val) {
  return String(val ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

let currentConfig = null;
const autoDateRange = {
  preset: "all",
  startDate: null,
  endDate: null,
  leftMonth: null,
  pendingStart: null,
  hoverDate: null,
};

const paperDateRange = {
  preset: "today",
  startDate: null,
  endDate: null,
  leftMonth: null,
  pendingStart: null,
  hoverDate: null,
};

function getTodayJakartaYmd() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Jakarta",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

function formatYmdDisplay(ymd) {
  if (!ymd) return "-";
  const [y, m, d] = ymd.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-US", {
    timeZone: "UTC",
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function computePresetRange(preset) {
  const today = getTodayJakartaYmd();
  const [y, m, d] = today.split("-").map(Number);
  const utcToday = new Date(Date.UTC(y, m - 1, d));
  const fmt = (dt) => dt.toISOString().slice(0, 10);
  if (preset === "today") return { start: today, end: today };
  if (preset === "last_7d") {
    const s = new Date(utcToday);
    s.setUTCDate(s.getUTCDate() - 6);
    return { start: fmt(s), end: today };
  }
  if (preset === "this_month") return { start: fmt(new Date(Date.UTC(y, m - 1, 1))), end: today };
  if (preset === "last_month") {
    const s = new Date(Date.UTC(y, m - 2, 1));
    const e = new Date(Date.UTC(y, m - 1, 0));
    return { start: fmt(s), end: fmt(e) };
  }
  if (preset === "last_3m") {
    const s = new Date(Date.UTC(y, m - 3, 1));
    return { start: fmt(s), end: today };
  }
  return { start: null, end: null };
}

function initDateRangePicker(prefix, rs, onChange, { defaultPreset = "all" } = {}) {
  if (defaultPreset && defaultPreset !== "all" && !rs.startDate && !rs.endDate) {
    const def = computePresetRange(defaultPreset);
    rs.preset = defaultPreset;
    rs.startDate = def.start;
    rs.endDate = def.end;
  }
  const syncLeftMonth = () => {
    const ref = rs.endDate || rs.startDate || getTodayJakartaYmd();
    const [y, m] = ref.split("-").map(Number);
    const leftDt = new Date(Date.UTC(y, m - 2, 1));
    rs.leftMonth = { year: leftDt.getUTCFullYear(), month: leftDt.getUTCMonth() };
  };

  const renderUI = () => {
    const labelEl = document.getElementById(`${prefix}-range-label`);
    const popTextEl = document.getElementById(`${prefix}-popover-selected-text`);
    const hintEl = document.getElementById(`${prefix}-cal-hint`);
    let txt = "Semua Waktu";
    if (rs.pendingStart) {
      txt = `${formatYmdDisplay(rs.pendingStart)} \u2192 Pilih tgl akhir...`;
    } else if (rs.startDate && rs.endDate) {
      txt = `${formatYmdDisplay(rs.startDate)} \u2192 ${formatYmdDisplay(rs.endDate)}`;
    }
    if (labelEl && !rs.pendingStart) labelEl.textContent = txt;
    if (popTextEl) popTextEl.textContent = txt;
    if (hintEl) {
      hintEl.textContent = rs.pendingStart
        ? "Klik tanggal kedua untuk menerapkan rentang."
        : "Klik tanggal mulai lalu klik tanggal akhir.";
    }
    document.querySelectorAll(`[data-${prefix}-preset]`).forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute(`data-${prefix}-preset`) === rs.preset);
    });
  };

  const closePopover = () => {
    const pop = document.getElementById(`${prefix}-range-popover`);
    const trigger = document.getElementById(`btn-${prefix}-range`);
    rs.pendingStart = null;
    rs.hoverDate = null;
    if (pop) pop.classList.add("hidden");
    if (trigger) trigger.setAttribute("aria-expanded", "false");
    renderUI();
  };

  const renderCalendars = () => {
    const grid = document.getElementById(`${prefix}-cal-grid`);
    if (!grid) return;
    if (!rs.leftMonth) syncLeftMonth();

    const today = getTodayJakartaYmd();
    const effStart = rs.pendingStart || rs.startDate;
    const effEnd = rs.pendingStart ? rs.hoverDate || rs.pendingStart : rs.endDate;
    const rangeMin = effStart && effEnd ? (effStart <= effEnd ? effStart : effEnd) : null;
    const rangeMax = effStart && effEnd ? (effStart <= effEnd ? effEnd : effStart) : null;

    const renderMonth = (year, monthIdx, navKind) => {
      const monthTitle = new Date(Date.UTC(year, monthIdx, 1)).toLocaleDateString("en-US", {
        timeZone: "UTC",
        month: "short",
        year: "numeric",
      });
      const firstDow = new Date(Date.UTC(year, monthIdx, 1)).getUTCDay();
      const cells = [];
      for (let i = 0; i < 42; i++) {
        const dt = new Date(Date.UTC(year, monthIdx, 1 - firstDow + i));
        const ymd = dt.toISOString().slice(0, 10);
        const cls = [
          "cal-day",
          dt.getUTCMonth() !== monthIdx ? "is-outside" : "",
          rangeMin && rangeMax && ymd > rangeMin && ymd < rangeMax ? "in-range" : "",
          rangeMin && ymd === rangeMin ? "is-start" : "",
          rangeMax && ymd === rangeMax ? "is-end" : "",
          ymd === today ? "is-today" : "",
        ].filter(Boolean).join(" ");
        cells.push(`<button type="button" class="${cls}" data-cal-ymd="${ymd}">${dt.getUTCDate()}</button>`);
      }
      const leftBtn = navKind === "prev" ? `<button type="button" class="cal-nav-btn" data-cal-nav="prev">&lsaquo;</button>` : `<span></span>`;
      const rightBtn = navKind === "next" ? `<button type="button" class="cal-nav-btn" data-cal-nav="next">&rsaquo;</button>` : `<span></span>`;
      return `
        <div class="cal-month">
          <div class="cal-month-head">${leftBtn}<span>${monthTitle}</span>${rightBtn}</div>
          <div class="cal-weekdays"><span>Su</span><span>Mo</span><span>Tu</span><span>We</span><span>Th</span><span>Fr</span><span>Sa</span></div>
          <div class="cal-days">${cells.join("")}</div>
        </div>`;
    };

    const ly = rs.leftMonth.year;
    const lm = rs.leftMonth.month;
    const rightDt = new Date(Date.UTC(ly, lm + 1, 1));
    grid.innerHTML = renderMonth(ly, lm, "prev") + renderMonth(rightDt.getUTCFullYear(), rightDt.getUTCMonth(), "next");

    grid.querySelectorAll("[data-cal-nav]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const delta = btn.getAttribute("data-cal-nav") === "prev" ? -1 : 1;
        const nextDt = new Date(Date.UTC(rs.leftMonth.year, rs.leftMonth.month + delta, 1));
        rs.leftMonth = { year: nextDt.getUTCFullYear(), month: nextDt.getUTCMonth() };
        renderCalendars();
      });
    });

    const updateHighlight = () => {
      const s = rs.pendingStart || rs.startDate;
      const e = rs.pendingStart ? rs.hoverDate || rs.pendingStart : rs.endDate;
      const rMin = s && e ? (s <= e ? s : e) : null;
      const rMax = s && e ? (s <= e ? e : s) : null;
      grid.querySelectorAll("[data-cal-ymd]").forEach((b) => {
        const ymd = b.getAttribute("data-cal-ymd");
        b.classList.toggle("in-range", Boolean(rMin && rMax && ymd > rMin && ymd < rMax));
        b.classList.toggle("is-start", Boolean(rMin && ymd === rMin));
        b.classList.toggle("is-end", Boolean(rMax && ymd === rMax));
      });
    };

    grid.querySelectorAll("[data-cal-ymd]").forEach((btn) => {
      const ymd = btn.getAttribute("data-cal-ymd");
      btn.addEventListener("mouseenter", () => {
        if (rs.pendingStart && rs.hoverDate !== ymd) {
          rs.hoverDate = ymd;
          updateHighlight();
        }
      });
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!rs.pendingStart) {
          rs.pendingStart = ymd;
          rs.hoverDate = ymd;
          renderUI();
          updateHighlight();
        } else {
          const a = rs.pendingStart <= ymd ? rs.pendingStart : ymd;
          const b = rs.pendingStart <= ymd ? ymd : rs.pendingStart;
          rs.preset = "custom";
          rs.startDate = a;
          rs.endDate = b;
          rs.pendingStart = null;
          rs.hoverDate = null;
          closePopover();
          onChange();
        }
      });
    });
  };

  document.getElementById(`btn-${prefix}-range`)?.addEventListener("click", (e) => {
    e.stopPropagation();
    const pop = document.getElementById(`${prefix}-range-popover`);
    const trigger = document.getElementById(`btn-${prefix}-range`);
    if (!pop) return;
    const isHidden = pop.classList.contains("hidden");
    if (isHidden) {
      syncLeftMonth();
      renderUI();
      renderCalendars();
      pop.classList.remove("hidden");
      trigger?.setAttribute("aria-expanded", "true");
    } else {
      closePopover();
    }
  });

  document.getElementById(`btn-${prefix}-cal-close`)?.addEventListener("click", closePopover);
  document.querySelectorAll(`[data-${prefix}-preset]`).forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const preset = btn.getAttribute(`data-${prefix}-preset`);
      const { start, end } = computePresetRange(preset);
      rs.preset = preset;
      rs.startDate = start;
      rs.endDate = end;
      rs.pendingStart = null;
      rs.hoverDate = null;
      closePopover();
      onChange();
    });
  });

  document.addEventListener("click", (e) => {
    const wrap = document.getElementById(`${prefix}-range-wrap`);
    const pop = document.getElementById(`${prefix}-range-popover`);
    if (pop && !pop.classList.contains("hidden") && wrap && !wrap.contains(e.target)) {
      closePopover();
    }
  });

  renderUI();
  return {
    reset() {
      const def = computePresetRange(defaultPreset);
      rs.preset = defaultPreset;
      rs.startDate = def.start;
      rs.endDate = def.end;
      rs.pendingStart = null;
      rs.hoverDate = null;
      renderUI();
    },
  };
}

function initAutoDateRangePicker(onChange) {
  return initDateRangePicker("auto", autoDateRange, onChange, { defaultPreset: "all" });
}
const pagerState = {
  paper: { page: 1, pageSize: 10, total: 0 },
  circuit: { page: 1, pageSize: 10, total: 0 },
  decisions: { page: 1, pageSize: 15, total: 0 },
};

function renderPager(containerId, stateKey, onPageChange) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const st = pagerState[stateKey];
  const totalPages = Math.max(1, Math.ceil((st.total || 0) / st.pageSize));
  if (st.page > totalPages) st.page = totalPages;
  const start = st.total ? (st.page - 1) * st.pageSize + 1 : 0;
  const end = Math.min(st.total, st.page * st.pageSize);
  el.innerHTML = `
    <span>Menampilkan <b>${start}–${end}</b> dari <b>${st.total}</b> data (Hal ${st.page}/${totalPages})</span>
    <div class="auto-pager-btns">
      <button type="button" class="btn btn-secondary" data-pg="prev" ${st.page <= 1 ? "disabled" : ""}>‹ Prev</button>
      <button type="button" class="btn btn-secondary" data-pg="next" ${st.page >= totalPages ? "disabled" : ""}>Next ›</button>
    </div>
  `;
  el.querySelector('[data-pg="prev"]')?.addEventListener("click", () => {
    if (st.page > 1) {
      st.page -= 1;
      onPageChange();
    }
  });
  el.querySelector('[data-pg="next"]')?.addEventListener("click", () => {
    if (st.page < totalPages) {
      st.page += 1;
      onPageChange();
    }
  });
}

function populateModelSelects(modelsPayload) {
  const list = Array.isArray(modelsPayload) ? modelsPayload : (modelsPayload?.models || []);
  const providerMeta = [
    { key: "custom", label: "Custom Provider" },
    { key: "commandcode", label: "CommandCode" },
    { key: "openrouter", label: "OpenRouter / Custom OpenAI-Compatible" },
  ];
  const grouped = new Map();
  list.forEach((m) => {
    const prov = String(m.provider || "other").trim().toLowerCase();
    if (!grouped.has(prov)) grouped.set(prov, []);
    grouped.get(prov).push(m);
  });

  // Sort models alphabetically inside each provider group
  grouped.forEach((arr) => {
    arr.sort((a, b) => String(a.name || a.model_id).localeCompare(String(b.name || b.model_id)));
  });

  const orderedKeys = [
    ...providerMeta.map((p) => p.key).filter((k) => grouped.has(k)),
    ...Array.from(grouped.keys()).filter((k) => !providerMeta.some((p) => p.key === k)).sort(),
  ];

  const ids = ["cfgModelEntry", "cfgModelPm", "cfgModelPmRoutine"];
  ids.forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = '<option value="">— Ikuti Active Model —</option>';

    orderedKeys.forEach((provKey) => {
      const meta = providerMeta.find((p) => p.key === provKey);
      const group = document.createElement("optgroup");
      group.label = meta ? meta.label : provKey.toUpperCase();
      grouped.get(provKey).forEach((m) => {
        const opt = document.createElement("option");
        opt.value = m.model_id;
        opt.textContent = m.is_active ? `★ ${m.name} (Active)` : m.name;
        group.appendChild(opt);
      });
      sel.appendChild(group);
    });

    if (prev) sel.value = prev;
  });
}

function syncSemiAutoModeFields() {
  const mode = String(document.getElementById("cfgMode")?.value || "OFF").toUpperCase();
  const isSemiAuto = mode === "SEMI_AUTO" || mode === "SEMI_AUTO_LIVE";
  const wrap = document.getElementById("wrapRejectCooldown");
  if (wrap) wrap.style.display = isSemiAuto ? "" : "none";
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
  const streakReduceEl = document.getElementById("cfgStreakReduceAfter");
  if (streakReduceEl) streakReduceEl.value = cfg.losing_streak_reduce_after ?? 3;
  const streakMultEl = document.getElementById("cfgStreakSizeMult");
  if (streakMultEl) streakMultEl.value = Number(cfg.losing_streak_size_multiplier ?? 0.6).toFixed(2);
  document.getElementById("cfgCooldownMin").value = cfg.cooldown_minutes;
  document.getElementById("cfgSymCooldownMin").value = cfg.symbol_sl_cooldown_minutes;
  document.getElementById("cfgMinHoldMin").value = cfg.min_hold_minutes;
  document.getElementById("cfgActionCooldownMin").value = cfg.position_action_cooldown_minutes;
  const rejectCdEl = document.getElementById("cfgRejectCooldownMin");
  if (rejectCdEl) rejectCdEl.value = cfg.semi_auto_reject_cooldown_minutes ?? 30;
  document.getElementById("cfgPmPollSec").value = cfg.position_manager_poll_seconds ?? 60;
  document.getElementById("cfgPaperBalance").value = cfg.paper_initial_balance_usdt;
  const paperLevEl = document.getElementById("cfgPaperLeverage");
  if (paperLevEl) paperLevEl.value = cfg.paper_default_leverage ?? 5;
  syncSemiAutoModeFields();

  document.getElementById("cfgModelEntry").value = cfg.entry_agent_model_id || "";
  document.getElementById("cfgModelPm").value = cfg.position_manager_model_id || "";
  document.getElementById("cfgModelPmRoutine").value = cfg.position_manager_routine_model_id || "";

  const rm = cfg.resolved_models || {};
  const fmtResolved = (r) => r ? `Efektif: ${r.model_id} (${r.provider})${r.is_override ? " • override" : " • Active Model"}` : "";
  document.getElementById("resolvedEntry").textContent = fmtResolved(rm.entry_agent);
  document.getElementById("resolvedPm").textContent = fmtResolved(rm.position_manager);
  document.getElementById("resolvedPmRoutine").textContent = fmtResolved(rm.position_manager_routine);

  const modeLabels = {
    OFF: "OFF",
    PAPER: "Auto Approval — Paper (Shadow)",
    SEMI_AUTO: "Semi-Auto Approval — Paper (Shadow)",
    SEMI_AUTO_LIVE: "Semi-Auto Approval — LIVE (Terkunci)",
    LIVE: "Auto — LIVE (Terkunci)",
  };
  const modeBadge = document.getElementById("autoModeBadge");
  const modeText = modeLabels[cfg.mode] || cfg.mode;
  modeBadge.textContent = `${modeText}${cfg.enabled ? " • ON" : " • OFF"}`;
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
    • <b>AI-Managed:</b> ${ai.trades || 0} trade | WR ${ai.winrate_pct || 0}% | Total ${fmtSignedPnl(ai.total_pnl_usdt, true, 4)} | ${fmtR(ai.sum_r)} (avg ${fmtR(ai.avg_r)}) | PF R ${fmtPfR(ai.profit_factor_r, ai.trades)}<br/>
    • <b>Static Rules (Tanpa Intervensi AI):</b> ${st.trades || 0} trade | WR ${st.winrate_pct || 0}% | Total ${fmtSignedPnl(st.total_pnl_usdt, true, 4)} | ${fmtR(st.sum_r)} (avg ${fmtR(st.avg_r)}) | PF R ${fmtPfR(st.profit_factor_r, st.trades)}
    ${comp.cancelled_before_fill ? `<br/><small style="color:var(--muted);">${comp.cancelled_before_fill} order dibatalkan sebelum terisi (tidak dihitung).</small>` : ""}
  `;
}

function fmtR(val) {
  if (val == null || Number.isNaN(Number(val))) return "-";
  const n = Number(val);
  const cls = n > 0 ? "#22c55e" : n < 0 ? "#ef4444" : "var(--muted)";
  return `<b style="color:${cls};">${n > 0 ? "+" : ""}${n.toFixed(2)}R</b>`;
}

function fmtPfR(pf, trades) {
  if (pf == null) return Number(trades || 0) > 0 ? "∞ (belum ada rugi)" : "-";
  return Number(pf).toFixed(2);
}

function fmtTokens(n) {
  if (n == null) return "-";
  const v = Number(n);
  if (v >= 1e6) return `${(v / 1e6).toFixed(2)}M`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(1)}k`;
  return String(Math.round(v));
}

let lastReadinessLoadAt = 0;

async function loadReadiness(force = false) {
  if (!force && Date.now() - lastReadinessLoadAt < 60000) return;
  lastReadinessLoadAt = Date.now();
  const rd = await apiFetch("/api/automation/paper/readiness");
  renderReadiness(rd);
}

function renderReadiness(rd) {
  const periodEl = document.getElementById("readinessPeriod");
  if (!periodEl || !rd) return;
  const ep = rd.epoch || {};
  periodEl.innerHTML = rd.since
    ? `Periode paper sejak <b>${esc(fmtUtcToWib(rd.since))} WIB</b>${ep.note ? ` — ${esc(ep.note)}` : ""}. Histori sebelumnya tetap tersimpan.`
    : `Menghitung <b>seluruh histori paper</b>. Klik <b>Mulai Periode Baru</b> setelah aturan/setting berubah agar Go/No-Go tidak tercampur data lama.`;

  const p = rd.paper || {};
  const g = rd.go_no_go || {};
  const goBadge = document.getElementById("readinessGoBadge");
  goBadge.className = `badge-pill ${g.go ? "badge-ok" : "badge-err"}`;
  goBadge.textContent = g.status || "NO-GO";
  const pct = Math.min(100, Math.round((Number(p.trades || 0) / Number(g.min_trades || 50)) * 100));
  document.getElementById("readinessPaperBox").innerHTML = `
    • Trade closed: <b>${p.trades || 0}</b> / ${g.min_trades || 50} ${g.enough_trades ? "✅" : `(kurang ${g.trades_remaining})`}
      <div style="height:6px;border-radius:4px;background:var(--border);margin:4px 0 2px;"><div style="height:6px;border-radius:4px;width:${pct}%;background:${g.enough_trades ? "#22c55e" : "#60a5fa"};"></div></div>
    • PF dalam R: <b>${fmtPfR(p.profit_factor_r, p.trades)}</b> ${g.pf_ok ? "✅" : `(syarat &gt; ${g.min_pf_r})`} | Total ${fmtR(p.sum_r)} | Rata-rata ${fmtR(p.avg_r)}<br/>
    • WR ${p.winrate_pct || 0}% (${p.wins || 0}W / ${p.losses || 0}L / ${p.breakeven || 0} BEP) | MaxDD ${Number(p.max_drawdown_r || 0).toFixed(2)}R | Losing streak terpanjang ${p.max_losing_streak || 0}<br/>
    <small style="color:var(--muted);">Belum terisi lalu dibatalkan: ${p.cancelled_before_fill || 0} | Masih open/pending: ${p.open_or_pending || 0}</small>
  `;

  const sa = rd.semi_auto || {};
  const u = rd.llm_usage || {};
  const apBadge = document.getElementById("readinessApprovalBadge");
  apBadge.className = `badge-pill ${sa.gate_ok ? "badge-ok" : sa.decided ? "badge-warn" : "badge-muted"}`;
  apBadge.textContent = sa.approval_rate_pct == null ? "Approval: -" : `Approval: ${Number(sa.approval_rate_pct).toFixed(0)}%`;
  const byT = sa.by_type || {};
  const fmtT = (k, label) => (byT[k] ? `${label} ${byT[k].approved}✓/${byT[k].rejected}✗` : "");
  const typeTxt = [fmtT("ENTRY", "Entry"), fmtT("POSITION_MGMT", "Posisi")].filter(Boolean).join(" | ");
  document.getElementById("readinessSemiBox").innerHTML = `
    • Usulan SEMI_AUTO diputuskan: <b>${sa.decided || 0}</b> / ${sa.min_decisions || 20} (disetujui ${sa.approved || 0}, ditolak ${sa.rejected || 0}, menunggu ${sa.pending || 0})${typeTxt ? `<br/><small style="color:var(--muted);">${esc(typeTxt)}</small>` : ""}<br/>
    • Panggilan LLM: <b>${u.llm_calls || 0}</b>${u.calls_per_closed_trade != null ? ` (${u.calls_per_closed_trade} per trade closed)` : ""}<br/>
    • Token tercatat: <b>${fmtTokens(u.total_tokens)}</b> dari ${u.calls_with_tokens || 0} panggilan${u.tokens_per_closed_trade != null ? ` (${fmtTokens(u.tokens_per_closed_trade)} per trade closed)` : ""}
  `;
}

function renderCounterfactualResult(cf) {
  const sumBox = document.getElementById("counterfactualSummaryBox");
  const badgeEl = document.getElementById("counterfactualAlphaBadge");
  const detailsWrap = document.getElementById("counterfactualDetailsWrap");
  if (!sumBox) return;
  if (!cf || !cf.evaluated_trades) {
    if (badgeEl) {
      badgeEl.className = "badge-pill badge-muted";
      badgeEl.textContent = "0 trade";
    }
    sumBox.style.color = "var(--muted)";
    sumBox.innerHTML = `Belum ada trade Paper berstatus <b>CLOSED</b> untuk disimulasikan What-If.`;
    if (detailsWrap) detailsWrap.style.display = "none";
    return;
  }
  const act = cf.actual_ai || {};
  const st = cf.what_if_static || {};
  const alpha = Number(cf.alpha_usdt || 0);
  if (badgeEl) {
    badgeEl.className = `badge-pill ${alpha >= 0 ? "badge-ok" : "badge-err"}`;
    badgeEl.textContent = `Alpha AI: ${alpha >= 0 ? "+" : "-"}$${Math.abs(alpha).toFixed(4)}`;
  }
  sumBox.style.color = "var(--text)";
  sumBox.innerHTML = `
    • <b>Aktual AI-Managed (${cf.evaluated_trades} trade):</b> WR ${act.winrate_pct || 0}% | Total ${fmtSignedPnl(act.total_pnl_usdt, true, 4)} | ${fmtR(act.sum_r)} | PF ${act.profit_factor || 0}<br/>
    • <b>What-If Static (SL awal, TP awal maks ${cf.tp_cap_r || 2}R):</b> WR ${st.winrate_pct || 0}% | Total ${fmtSignedPnl(st.total_pnl_usdt, true, 4)} | ${fmtR(st.sum_r)} | PF ${st.profit_factor || 0}<br/>
    • <b>Selisih dalam R (Alpha AI):</b> ${fmtR(cf.alpha_r)}<br/>
    <small style="color:var(--muted);">Terselamatkan / hemat rugi dari SL penuh: <b>${cf.saved_from_sl_count || 0}</b> dari ${cf.evaluated_trades} trade.</small>
  `;

  if (detailsWrap) {
    const rowsHtml = (cf.items || []).map((it) => `
      <tr>
        <td><b>${esc(it.symbol)}</b> <small style="color:var(--muted);">${esc(it.direction)}</small></td>
        <td>${esc(it.actual_reason)} (${fmtSignedPnl(it.actual_pnl_usdt, true, 4)})</td>
        <td>${esc(it.what_if_outcome)} (${fmtSignedPnl(it.what_if_pnl_usdt, false, 4)})</td>
        <td>${fmtSignedPnl(it.alpha_usdt, true, 4)} <small>${it.alpha_r != null ? fmtR(it.alpha_r) : ""}</small></td>
      </tr>
    `).join("");
    if (rowsHtml) {
      detailsWrap.style.display = "block";
      detailsWrap.innerHTML = `
        <details>
          <summary style="cursor:pointer;color:#60a5fa;font-weight:600;font-size:12.5px;">Lihat Rincian What-If per Trade (${cf.items.length} trade terbaru)</summary>
          <div class="auto-table-wrap" style="margin-top:8px;">
            <table class="auto-table" style="font-size:12px;">
              <thead><tr><th>Pair</th><th>Aktual (AI-Managed)</th><th>What-If (SL/TP Awal)</th><th>Selisih (Alpha AI)</th></tr></thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </details>
      `;
    } else {
      detailsWrap.style.display = "none";
    }
  }
}

function fmtPrice(val) {
  if (val == null || Number.isNaN(Number(val))) return "-";
  const n = Number(val);
  if (n === 0) return "0";
  if (Math.abs(n) >= 1000) return n.toFixed(2);
  if (Math.abs(n) >= 1) return n.toFixed(4);
  return n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

function fmtSignedPnl(val, bold = false, decimals = 4) {
  const n = Number(val || 0);
  const eps = 0.00005;
  const cls = n > eps ? "#22c55e" : n < -eps ? "#ef4444" : "var(--muted)";
  const sign = n > eps ? "+" : n < -eps ? "-" : "";
  const txt = `${sign}$${Math.abs(n).toFixed(decimals)}`;
  return `<span style="color:${cls};${bold ? "font-weight:700;" : ""}">${txt}</span>`;
}

function fmtRoiPct(pnlUsdt, marginBasisUsdt, bold = false) {
  const m = Number(marginBasisUsdt || 0);
  if (!Number.isFinite(m) || m <= 0) return "";
  const pct = (Number(pnlUsdt || 0) / m) * 100;
  if (!Number.isFinite(pct)) return "";
  const eps = 0.005;
  const cls = pct > eps ? "#22c55e" : pct < -eps ? "#ef4444" : "var(--muted)";
  const sign = pct > eps ? "+" : pct < -eps ? "-" : "";
  const txt = `(${sign}${Math.abs(pct).toFixed(2)}%)`;
  return `<span style="color:${cls};font-size:11.5px;${bold ? "font-weight:700;" : ""}">${txt}</span>`;
}

function renderPaperPositions(items) {
  const tb = document.getElementById("paperPositionsBody");
  if (!items || !items.length) {
    tb.innerHTML = '<tr><td colspan="10" style="color:var(--muted);">Belum ada posisi paper pada filter/tanggal ini.</td></tr>';
    return;
  }
  tb.innerHTML = items.map((p) => {
    const qty = Number(p.remaining_qty || p.initial_qty || 0);
    const initQty = Number(p.initial_qty || 0);
    const margin = Number(p.margin_usdt || 0);
    const risk = Number(p.risk_usdt || 0);
    const lev = Math.max(1, Number(p.leverage || 5));
    const entryNum = Number(p.avg_entry_price || p.requested_entry_price || 0);
    const initialMargin = initQty > 0 && entryNum > 0 ? (initQty * entryNum) / lev : margin;
    const st = String(p.status || "").toUpperCase();
    const isActivePos = st === "OPEN" || st === "PARTIAL";
    const isClosedPos = st === "CLOSED";
    const unrealizedRoiHtml = isActivePos ? ` ${fmtRoiPct(p.unrealized_pnl_usdt, margin, true)}` : "";
    const realizedRoiHtml = (st === "PARTIAL" || isClosedPos)
      ? ` ${fmtRoiPct(p.realized_pnl_usdt, initialMargin, isClosedPos)}`
      : "";
    const initMarginHtml = initialMargin > 0
      ? ` <small style="color:var(--muted);">(Awal: $${initialMargin.toFixed(4)})</small>`
      : "";
    const etype = esc(p.entry_type || "LIMIT");
    const symEsc = esc(p.symbol);
    const chartBtn = `<button class="btn btn-secondary" type="button" style="padding:4px 8px;font-size:11.5px;white-space:nowrap;" onclick="openPositionAuditChart(${p.id}, '${symEsc}')" title="Buka Chart Audit Posisi #${p.id} dengan titik tindakan AI">📈 Chart Audit</button>`;
    const cancelBtn = p.status === "PENDING"
      ? ` <button class="btn btn-secondary" type="button" style="padding:4px 8px;font-size:11.5px;border-color:rgba(239,68,68,0.45);color:#ef4444;" onclick="cancelPaperOrder(${p.id}, '${symEsc}')">Cancel</button>`
      : "";
    const actionBtn = `<div style="display:flex;gap:5px;flex-wrap:wrap;">${chartBtn}${cancelBtn}</div>`;
    const entryTxt = fmtPrice(p.avg_entry_price || p.requested_entry_price);
    const markTxt = p.last_mark_price ? fmtPrice(p.last_mark_price) : "-";
    const createdTxt = fmtUtcToWib(p.created_at);
    const subTimeTxt = p.closed_at
      ? `Close: ${fmtUtcToWib(p.closed_at)}`
      : p.opened_at
        ? `Fill: ${fmtUtcToWib(p.opened_at)}`
        : "Menunggu fill";
    return `
      <tr>
        <td>#${p.id}</td>
        <td style="white-space:nowrap;">
          <span>${esc(createdTxt)}</span><br/>
          <small style="color:var(--muted);">${esc(subTimeTxt)}</small>
        </td>
        <td>
          <button type="button" class="paper-pair-link" onclick="jumpToAuditForPosition(${p.id}, '${symEsc}')" title="Klik untuk filter AI Decision Audit Feed khusus Posisi #${p.id} (${symEsc})">
            <span>${symEsc}</span><span style="font-size:10.5px;opacity:0.75;">↗</span>
          </button>
          <br/><small style="color:var(--muted);">${etype} • ${lev}x</small>
        </td>
        <td><span class="badge-pill ${p.direction === "LONG" ? "badge-ok" : "badge-err"}">${esc(p.direction)}</span></td>
        <td>${esc(p.status)}${p.close_reason ? `<br/><small style="color:var(--muted);">${esc(p.close_reason)}</small>` : ""}</td>
        <td style="white-space:nowrap;">
          Margin: <b>$${margin.toFixed(4)}</b>${initMarginHtml}<br/>
          <small style="color:var(--muted);">Risk: $${risk.toFixed(4)} • Qty: ${qty >= 10 ? qty.toFixed(2) : qty.toFixed(4)}</small>
        </td>
        <td style="white-space:nowrap;">
          <span style="color:#60a5fa;font-weight:600;">E: ${entryTxt}</span><br/>
          <span style="color:#f59e0b;">M: ${markTxt}</span>
        </td>
        <td style="white-space:nowrap;">
          <span style="color:#ef4444;">SL: ${fmtPrice(p.stop_loss)}</span><br/>
          <span style="color:#22c55e;">${Number(p.take_profit || 0) > 0 ? `TP: ${fmtPrice(p.take_profit)}` : "TP: Open (Trailing)"}</span>
        </td>
        <td style="white-space:nowrap;">
          <span style="color:var(--muted);">Unrealized:</span> ${fmtSignedPnl(p.unrealized_pnl_usdt, isActivePos)}${unrealizedRoiHtml}<br/>
          <span style="color:var(--muted);">Realized:</span> ${fmtSignedPnl(p.realized_pnl_usdt, true)}${realizedRoiHtml}
        </td>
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

function fmtUtcToWib(isoStr) {
  if (!isoStr) return "-";
  const raw = isoStr.endsWith("Z") || isoStr.includes("+") ? isoStr : `${isoStr}Z`;
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return String(isoStr).replace("T", " ").slice(0, 19);
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Jakarta",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).formatToParts(dt);
  const g = (t) => parts.find((p) => p.type === t)?.value || "00";
  return `${g("year")}-${g("month")}-${g("day")} ${g("hour")}:${g("minute")}:${g("second")} WIB`;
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
    const trig = d.input_snapshot_json && typeof d.input_snapshot_json === "object" ? d.input_snapshot_json.trigger : null;
    let typeCellHtml = `<span class="badge-pill badge-muted">${esc(d.decision_type)}</span>`;
    if (d.decision_type === "POSITION_MGMT") {
      const isCrit = Boolean(trig && trig.is_critical);
      const trigName = trig && trig.trigger_type ? String(trig.trigger_type) : "";
      const tierBadge = trig
        ? (isCrit
            ? `<span class="badge-pill badge-err">CRITICAL</span>`
            : `<span class="badge-pill badge-warn">RUTIN</span>`)
        : "";
      typeCellHtml = `
        <div style="display:flex;flex-direction:column;gap:3px;align-items:flex-start;">
          <span><strong>POSITION_MGMT</strong> ${tierBadge}</span>
          ${trigName ? `<small style="color:var(--muted);">${esc(trigName)}</small>` : ""}
        </div>
      `;
    } else if (d.decision_type === "ENTRY") {
      const snapObj = d.input_snapshot_json && typeof d.input_snapshot_json === "object" ? d.input_snapshot_json : null;
      const setupInfo = snapObj && snapObj.setup ? snapObj.setup : null;
      const dir = setupInfo && setupInfo.direction ? String(setupInfo.direction).toUpperCase() : "";
      const etype = String(
        (snapObj && snapObj.recommended_entry_type) || (setupInfo && setupInfo.entry_type) || ""
      ).toUpperCase();
      const strat = setupInfo && setupInfo.strategy_used ? String(setupInfo.strategy_used) : "";
      const dirBadge = dir
        ? `<span class="badge-pill ${dir === "LONG" ? "badge-ok" : "badge-err"}">${esc(dir)}</span>`
        : `<span class="badge-pill badge-ok">AGENT</span>`;
      const subParts = [etype, strat].filter(Boolean).join(" • ") || "ENTRY_APPROVAL";
      typeCellHtml = `
        <div style="display:flex;flex-direction:column;gap:3px;align-items:flex-start;">
          <span><strong>ENTRY_APPROVAL</strong> ${dirBadge}</span>
          <small style="color:var(--muted);">${esc(subParts)}</small>
        </div>
      `;
    }
    let approvalCellHtml = "-";
    if (isPending) {
      if (d.decision_type === "ENTRY") {
        const snapObj = d.input_snapshot_json && typeof d.input_snapshot_json === "object" ? d.input_snapshot_json : null;
        const recType = String(
          (snapObj && snapObj.recommended_entry_type) || (snapObj && snapObj.setup && snapObj.setup.entry_type) || "LIMIT"
        ).toUpperCase();
        const limitCls = recType === "MARKET" ? "btn-secondary" : "btn-primary";
        const marketCls = recType === "MARKET" ? "btn-primary" : "btn-secondary";
        approvalCellHtml = `<div class="approval-actions" data-approval-cell="${d.id}" style="display:inline-flex;gap:5px;align-items:center;"><button class="btn ${limitCls}" type="button" title="Eksekusi sebagai Limit Order di harga entry setup" onclick="decideApproval(${d.id}, 'approve', this, 'LIMIT')">Limit</button><button class="btn ${marketCls}" type="button" title="Eksekusi langsung sebagai Market Order (OPEN) di harga live MEXC saat ini" onclick="decideApproval(${d.id}, 'approve', this, 'MARKET')">⚡ Market</button><button class="btn btn-secondary" type="button" onclick="decideApproval(${d.id}, 'reject', this)">Reject</button></div>`;
      } else {
        approvalCellHtml = `<div class="approval-actions" data-approval-cell="${d.id}" style="display:inline-flex;gap:6px;align-items:center;"><button class="btn btn-primary" type="button" onclick="decideApproval(${d.id}, 'approve', this)">Approve</button><button class="btn btn-secondary" type="button" onclick="decideApproval(${d.id}, 'reject', this)">Reject</button></div>`;
      }
    }
    return `
      <tr>
        <td style="white-space:nowrap;">${esc(fmtUtcToWib(d.created_at))}</td>
        <td style="white-space:nowrap;">${typeCellHtml}</td>
        <td><strong>${esc(d.symbol)}</strong></td>
        <td><strong>${esc(d.ai_action)}</strong>${d.confidence != null ? ` (${Number(d.confidence).toFixed(0)}%)` : ""}</td>
        <td>${esc(d.model_used || "-")}<br/><small style="color:var(--muted);">${esc(d.provider_used || "-")}</small></td>
        <td><span class="badge-pill ${d.risk_check_passed ? "badge-ok" : "badge-err"}">${d.risk_check_passed ? "PASS" : "BLOCK"}</span></td>
        <td><span class="badge-pill ${statusCls}">${esc(d.execution_status)}</span></td>
        <td style="min-width:360px;max-width:540px;line-height:1.45;">${esc(d.risk_reject_reason || d.reasoning || "-")}</td>
        <td style="white-space:nowrap;">${approvalCellHtml}</td>
      </tr>
    `;
  }).join("");
}

let activeDecisionPositionFilter = null;

function renderActivePosFilterChip() {
  const chip = document.getElementById("activePosFilterChip");
  if (!chip) return;
  if (!activeDecisionPositionFilter) {
    chip.style.display = "none";
    chip.innerHTML = "";
    return;
  }
  const { id, symbol } = activeDecisionPositionFilter;
  chip.style.display = "inline-flex";
  chip.innerHTML = `<span>Pos #${id} (${esc(symbol)})</span><button type="button" title="Hapus filter posisi" onclick="clearDecisionPositionFilter()">&times;</button>`;
}

window.clearDecisionPositionFilter = function () {
  activeDecisionPositionFilter = null;
  renderActivePosFilterChip();
  pagerState.decisions.page = 1;
  loadDecisionsOnly().catch(() => {});
};

window.jumpToAuditForPosition = async function (positionId, symbol) {
  const sym = String(symbol || "").trim().toUpperCase();
  activeDecisionPositionFilter = { positionId: `paper:${positionId}`, id: positionId, symbol: sym };
  renderActivePosFilterChip();
  // Clear symbol text filter so Audit Feed filters strictly by position_id FK
  const symInput = document.getElementById("filterDecisionSymbol");
  if (symInput) symInput.value = "";
  pagerState.decisions.page = 1;
  try {
    await loadDecisionsOnly();
  } catch (err) {
    showToast(`Gagal memuat audit Posisi #${positionId}: ${err.message}`);
  }
  const sec = document.getElementById("auditFeedSection");
  if (sec) {
    sec.scrollIntoView({ behavior: "smooth", block: "start" });
    sec.classList.remove("audit-flash");
    void sec.offsetWidth;
    sec.classList.add("audit-flash");
  }
  showToast(`Menampilkan AI Decision Audit Feed khusus Posisi #${positionId} (${sym})`);
};

// ---------------- Interactive Position Audit Chart (Hollow Rings + Hover Tooltip) ----------------
const auditChartState = {
  positionId: null,
  symbol: "",
  interval: "Min15",
  chartStyle: "candle", // "candle" | "line"
  overlayMode: "lines", // "lines" | "box"
  data: null,
  chart: null,
  candleSeries: null,
  resizeObserver: null,
};

function _destroyAuditChart() {
  if (auditChartState.resizeObserver) {
    try { auditChartState.resizeObserver.disconnect(); } catch (_) {}
    auditChartState.resizeObserver = null;
  }
  if (auditChartState.chart) {
    try { auditChartState.chart.remove(); } catch (_) {}
    auditChartState.chart = null;
    auditChartState.candleSeries = null;
  }
  const ringLayer = document.getElementById("auditRingLayer");
  if (ringLayer) ringLayer.innerHTML = "";
  const boxLayer = document.getElementById("auditBoxLayer");
  if (boxLayer) boxLayer.innerHTML = "";
  const tip = document.getElementById("auditChartTooltip");
  if (tip) tip.style.display = "none";
}

function _auditRingClass(ev) {
  const kind = String(ev.kind || "").toUpperCase();
  if (kind === "ENTRY") return "kind-entry";
  if (kind === "MOVE_SL") return "kind-move-sl";
  if (kind === "PARTIAL_CLOSE") return "kind-partial";
  if (kind === "TP_UPDATE") return "kind-tp-update";
  if (kind === "CLOSE") {
    return Number(ev.pnl_usdt || 0) >= 0 ? "kind-close-win" : "kind-close-loss";
  }
  if (kind === "AI_BLOCKED") return "kind-ai-blocked";
  return "kind-ai-hold";
}

function _findNearestCandleTime(candles, ts) {
  if (!candles || !candles.length) return ts;
  let best = candles[0].time;
  let bestDiff = Math.abs(best - ts);
  for (let i = 1; i < candles.length; i += 1) {
    const diff = Math.abs(candles[i].time - ts);
    if (diff < bestDiff) {
      best = candles[i].time;
      bestDiff = diff;
    }
  }
  return best;
}

function _parseIsoToEpochSec(iso) {
  if (!iso) return null;
  const raw = iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`;
  const ms = Date.parse(raw);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

function _renderAuditSetupBox() {
  const boxLayer = document.getElementById("auditBoxLayer");
  const stageEl = document.getElementById("auditChartStage");
  if (!boxLayer) return;
  if (auditChartState.overlayMode !== "box" || !auditChartState.chart || !auditChartState.candleSeries || !auditChartState.data) {
    boxLayer.innerHTML = "";
    return;
  }

  const { position: pos, candles } = auditChartState.data;
  if (!pos || !candles || !candles.length) {
    boxLayer.innerHTML = "";
    return;
  }

  const isShort = String(pos.direction || "").toUpperCase() === "SHORT";
  const entryPx = Number(pos.avg_entry_price || pos.requested_entry_price || 0);
  const slPx = Number(pos.initial_stop_loss || pos.stop_loss || 0);
  const origTp = Number(pos.original_take_profit || 0);
  const currTp = Number(pos.take_profit || 0);
  const isTpOpen = currTp <= 0 && origTp > 0;
  let tpPx = currTp > 0 ? currTp : origTp;
  if (isTpOpen && candles.length) {
    const lastClose = Number(candles[candles.length - 1].close || 0);
    if (lastClose > 0) {
      tpPx = isShort ? Math.min(origTp, lastClose) : Math.max(origTp, lastClose);
    }
  }
  if (entryPx <= 0 || slPx <= 0 || tpPx <= 0) {
    boxLayer.innerHTML = "";
    return;
  }

  const tsScale = auditChartState.chart.timeScale();
  const series = auditChartState.candleSeries;
  const stageW = stageEl ? stageEl.clientWidth : 800;

  const startSec = _parseIsoToEpochSec(pos.opened_at || pos.created_at) || Number(candles[0].time);
  const endSec = pos.closed_at ? _parseIsoToEpochSec(pos.closed_at) : Number(candles[candles.length - 1].time);
  const startTime = _findNearestCandleTime(candles, startSec);
  const endTime = _findNearestCandleTime(candles, endSec || Number(candles[candles.length - 1].time));

  const x1 = tsScale.timeToCoordinate(startTime);
  const x2Raw = tsScale.timeToCoordinate(endTime);
  const yEntry = series.priceToCoordinate(entryPx);
  const ySl = series.priceToCoordinate(slPx);
  const yTp = series.priceToCoordinate(tpPx);
  if (x1 === null || yEntry === null || ySl === null || yTp === null) {
    boxLayer.innerHTML = "";
    return;
  }

  const x2 = x2Raw !== null ? Math.max(x2Raw, x1 + 48) : Math.min(stageW - 68, x1 + 140);
  const left = Math.min(x1, x2);
  const width = Math.max(48, Math.abs(x2 - x1));
  const topY = Math.min(yEntry, ySl, yTp);
  const bottomY = Math.max(yEntry, ySl, yTp);
  const boxH = Math.max(12, bottomY - topY);

  const profitTop = Math.min(yEntry, yTp) - topY;
  const profitH = Math.max(2, Math.abs(yTp - yEntry));
  const lossTop = Math.min(yEntry, ySl) - topY;
  const lossH = Math.max(2, Math.abs(ySl - yEntry));

  const risk = Math.abs(entryPx - slPx);
  const reward = Math.abs(tpPx - entryPx);
  const rr = risk > 0 ? (reward / risk).toFixed(2) : "0.00";
  const tpTagTxt = isTpOpen ? `TP OPEN (TRAILING)` : `TP ${fmtPrice(tpPx)} (${rr}R)`;
  const tpTagTop = Math.max(2, (yTp - topY) - (isShort ? 18 : -4));
  const slTagTop = Math.max(2, (ySl - topY) - (isShort ? -4 : 18));

  boxLayer.innerHTML = `
    <div class="audit-setup-box" style="left:${left}px;top:${topY}px;width:${width}px;height:${boxH}px;">
      <div class="audit-zone-profit${isShort ? " is-short" : ""}${isTpOpen ? " is-open-runner" : ""}" style="top:${profitTop}px;height:${profitH}px;"></div>
      <div class="audit-zone-loss${isShort ? " is-short" : ""}" style="top:${lossTop}px;height:${lossH}px;"></div>
      <span class="audit-box-tag is-tp" style="top:${tpTagTop}px;">${esc(tpTagTxt)}</span>
      <span class="audit-box-tag is-sl" style="top:${slTagTop}px;">SL ${fmtPrice(slPx)}</span>
    </div>
  `;
}

function _renderAuditChartOverlays() {
  _renderAuditSetupBox();
  _renderAuditChartRings();
}

function _renderAuditChartRings() {
  const ringLayer = document.getElementById("auditRingLayer");
  const tipEl = document.getElementById("auditChartTooltip");
  const stageEl = document.getElementById("auditChartStage");
  if (!ringLayer || !auditChartState.chart || !auditChartState.candleSeries || !auditChartState.data) return;

  const { candles, events } = auditChartState.data;
  const showHold = Boolean(document.getElementById("chkAuditShowHold")?.checked);
  const visibleEvents = (events || []).filter((e) => showHold || !e.is_routine_or_blocked);

  const tsScale = auditChartState.chart.timeScale();
  const series = auditChartState.candleSeries;
  const stageW = stageEl ? stageEl.clientWidth : 800;
  const stageH = stageEl ? stageEl.clientHeight : 420;

  ringLayer.innerHTML = "";
  const placed = new Map();

  visibleEvents.forEach((ev) => {
    const snappedTime = _findNearestCandleTime(candles, ev.time_ts);
    const x = tsScale.timeToCoordinate(snappedTime);
    const y = series.priceToCoordinate(Number(ev.price));
    if (x === null || y === null || !Number.isFinite(x) || !Number.isFinite(y)) return;
    if (x < 0 || x > stageW - 60 || y < 0 || y > stageH - 24) return;

    // Tiny vertical offset if multiple events land on the exact same pixel
    const bucket = `${Math.round(x / 8)}:${Math.round(y / 8)}`;
    const count = placed.get(bucket) || 0;
    placed.set(bucket, count + 1);
    const adjY = y - count * 11;

    const ring = document.createElement("div");
    ring.className = `audit-ring ${_auditRingClass(ev)}`;
    ring.style.left = `${x}px`;
    ring.style.top = `${adjY}px`;

    const showTip = () => {
      if (!tipEl) return;
      const timeTxt = ev.time_iso ? fmtUtcToWib(ev.time_iso) : "-";
      const roleTxt = ev.decision_role || (ev.source === "ORDER" ? "PaperBroker / System" : "AI Agent");
      const roleCls = roleTxt.includes("Kritikal")
        ? "badge-err"
        : roleTxt.includes("Rutin")
        ? "badge-warn"
        : roleTxt.includes("Entry")
        ? "badge-ok"
        : "badge-muted";
      const trigTxt = ev.trigger_type ? ` <small style="color:#94a3b8;">(${esc(ev.trigger_type)})</small>` : "";
      const modelTxt = ev.model_used ? `${esc(ev.model_used)} (${esc(ev.provider_used || "-")})` : "PaperBroker / System";
      const confTxt = ev.confidence != null ? ` • Conf: <b>${Number(ev.confidence).toFixed(0)}%</b>` : "";
      const pnlTxt = ev.pnl_usdt != null && Math.abs(Number(ev.pnl_usdt)) > 0.00001
        ? `<div>PnL: ${fmtSignedPnl(ev.pnl_usdt, true, 4)}</div>`
        : "";
      tipEl.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px;">
          <strong style="color:#93c5fd;">${esc(ev.action)}</strong>
          <span class="badge-pill ${ev.status === "REJECTED" || ev.status === "FAILED" ? "badge-err" : "badge-ok"}">${esc(ev.status || "OK")}</span>
        </div>
        <div style="margin-bottom:4px;"><span class="badge-pill ${roleCls}">${esc(roleTxt)}</span>${trigTxt}</div>
        <div style="color:#cbd5e1;font-size:11px;margin-bottom:4px;">${esc(timeTxt)}</div>
        <div>Harga: <b>${fmtPrice(ev.price)}</b>${confTxt}</div>
        ${pnlTxt}
        <div style="color:#94a3b8;font-size:11px;margin-top:3px;">Model: ${modelTxt}</div>
        <div style="margin-top:5px;padding-top:5px;border-top:1px solid rgba(148,163,184,0.22);color:#e2e8f0;">${esc(ev.reasoning || "-")}</div>
      `;
      tipEl.style.display = "block";
      const tipW = tipEl.offsetWidth || 280;
      const tipH = tipEl.offsetHeight || 130;
      let left = x + 14;
      if (left + tipW > stageW - 10) left = Math.max(10, x - tipW - 14);
      let top = adjY - tipH / 2;
      if (top < 8) top = 8;
      if (top + tipH > stageH - 8) top = Math.max(8, stageH - tipH - 8);
      tipEl.style.left = `${left}px`;
      tipEl.style.top = `${top}px`;
    };

    const hideTip = () => {
      if (tipEl) tipEl.style.display = "none";
    };

    ring.addEventListener("mouseenter", showTip);
    ring.addEventListener("mouseleave", hideTip);
    ring.addEventListener("click", (e) => {
      e.stopPropagation();
      showTip();
    });
    ringLayer.appendChild(ring);
  });
}

function _renderAuditChartFromData(payload) {
  _destroyAuditChart();
  auditChartState.data = payload;
  const pos = payload.position;
  const candles = payload.candles || [];
  const canvasEl = document.getElementById("auditChartCanvas");
  const titleEl = document.getElementById("auditChartTitle");
  const badgeEl = document.getElementById("auditChartStatusBadge");
  const metaEl = document.getElementById("auditChartMeta");

  if (titleEl) {
    titleEl.textContent = `📈 Chart Audit Posisi #${pos.id} — ${pos.symbol} (${pos.direction})`;
  }
  if (badgeEl) {
    badgeEl.textContent = `${pos.status}${pos.close_reason ? ` • ${pos.close_reason}` : ""}`;
    badgeEl.className = `badge-pill ${pos.status === "CLOSED" ? (Number(pos.realized_pnl_usdt || 0) >= 0 ? "badge-ok" : "badge-err") : "badge-warn"}`;
  }
  if (metaEl) {
    metaEl.textContent = `${(payload.events || []).length} event audit • Hover/tap lingkaran untuk detail AI`;
  }

  if (!canvasEl || typeof LightweightCharts === "undefined") return;
  if (!candles.length) {
    canvasEl.innerHTML = `<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--muted);">Data candlestick MEXC tidak tersedia untuk ${esc(pos.symbol)}.</div>`;
    return;
  }
  canvasEl.innerHTML = "";

  const isDark = document.documentElement.getAttribute("data-theme") !== "light";
  const chart = LightweightCharts.createChart(canvasEl, {
    width: canvasEl.clientWidth || 800,
    height: canvasEl.clientHeight || 420,
    layout: {
      background: { type: "solid", color: isDark ? "#0b1120" : "#ffffff" },
      textColor: isDark ? "#cbd5e1" : "#334155",
    },
    grid: {
      vertLines: { color: isDark ? "rgba(148,163,184,0.08)" : "rgba(15,23,42,0.06)" },
      horzLines: { color: isDark ? "rgba(148,163,184,0.08)" : "rgba(15,23,42,0.06)" },
    },
    timeScale: {
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 8,
    },
    localization: {
      timeFormatter: (t) => fmtUtcToWib(new Date(Number(t) * 1000).toISOString()).replace(" WIB", ""),
    },
  });

  const entryRef = Number(pos.avg_entry_price || pos.requested_entry_price || 0);
  const precision = entryRef >= 1000 ? 2 : entryRef >= 1 ? 4 : entryRef >= 0.01 ? 6 : 8;
  const priceFmt = { type: "price", precision, minMove: Number((1 / Math.pow(10, precision)).toFixed(precision)) };
  let candleSeries;
  if (auditChartState.chartStyle === "line") {
    candleSeries = chart.addAreaSeries({
      lineColor: isDark ? "#64748b" : "#475569",
      topColor: isDark ? "rgba(100,116,139,0.20)" : "rgba(71,85,105,0.16)",
      bottomColor: "rgba(100,116,139,0.01)",
      lineWidth: 2,
      priceFormat: priceFmt,
    });
    candleSeries.setData(candles.map((c) => ({
      time: Number(c.time),
      value: Number(c.close),
    })));
  } else {
    candleSeries = chart.addCandlestickSeries({
      upColor: "#22c55e",
      downColor: "#ef4444",
      borderVisible: false,
      wickUpColor: "#22c55e",
      wickDownColor: "#ef4444",
      priceFormat: priceFmt,
    });
    candleSeries.setData(candles.map((c) => ({
      time: Number(c.time),
      open: Number(c.open),
      high: Number(c.high),
      low: Number(c.low),
      close: Number(c.close),
    })));
  }

  // Horizontal level lines: in "lines" mode show all; in "box" mode keep only SL AKTIF (AI MOVE) if moved
  const isBoxMode = auditChartState.overlayMode === "box";
  if (!isBoxMode && entryRef > 0) {
    candleSeries.createPriceLine({
      price: entryRef,
      color: "#3b82f6",
      lineWidth: 2,
      lineStyle: LightweightCharts.LineStyle.Dashed,
      axisLabelVisible: true,
      title: `ENTRY (${pos.direction})`,
    });
  }
  const initSl = Number(pos.initial_stop_loss || 0);
  const currSl = Number(pos.stop_loss || 0);
  if (!isBoxMode && initSl > 0) {
    candleSeries.createPriceLine({
      price: initSl,
      color: "#ef4444",
      lineWidth: 2,
      lineStyle: LightweightCharts.LineStyle.Solid,
      axisLabelVisible: true,
      title: "SL AWAL",
    });
  }
  if (currSl > 0 && Math.abs(currSl - initSl) > 1e-12) {
    let currSlTitle = "MOVE_SL";
    if (entryRef > 0) {
      const isLongPos = String(pos.direction || "LONG").toUpperCase() === "LONG";
      const inProfit = isLongPos ? currSl > entryRef * 1.0025 : currSl < entryRef * 0.9975;
      const stillLossSide = isLongPos ? currSl < entryRef * 0.999 : currSl > entryRef * 1.001;
      currSlTitle = inProfit ? "TRAILING SL" : (stillLossSide ? "MOVE_SL" : "SL-BEP");
    }
    candleSeries.createPriceLine({
      price: currSl,
      color: "#f59e0b",
      lineWidth: 2,
      lineStyle: LightweightCharts.LineStyle.LargeDashed,
      axisLabelVisible: true,
      title: currSlTitle,
    });
  }
  const origTp = Number(pos.original_take_profit || 0);
  const currTp = Number(pos.take_profit || 0);
  if (!isBoxMode) {
    if (currTp <= 0 && origTp > 0) {
      candleSeries.createPriceLine({
        price: origTp,
        color: "#6b7280",
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        axisLabelVisible: true,
        title: "TP AWAL (DILEPAS • TRAILING)",
      });
    } else if (origTp > 0 && Math.abs(currTp - origTp) > 1e-12) {
      candleSeries.createPriceLine({
        price: origTp,
        color: "#6b7280",
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: "TP AWAL",
      });
      candleSeries.createPriceLine({
        price: currTp,
        color: "#22c55e",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Solid,
        axisLabelVisible: true,
        title: "TP EXTENDED (AI)",
      });
    } else if (currTp > 0) {
      candleSeries.createPriceLine({
        price: currTp,
        color: "#22c55e",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Solid,
        axisLabelVisible: true,
        title: "TP AWAL",
      });
    }
  }

  chart.timeScale().fitContent();
  auditChartState.chart = chart;
  auditChartState.candleSeries = candleSeries;

  requestAnimationFrame(_renderAuditChartOverlays);
  chart.timeScale().subscribeVisibleLogicalRangeChange(() => requestAnimationFrame(_renderAuditChartOverlays));
  if (typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(() => {
      if (!auditChartState.chart || !canvasEl) return;
      auditChartState.chart.applyOptions({ width: canvasEl.clientWidth, height: canvasEl.clientHeight });
      requestAnimationFrame(_renderAuditChartOverlays);
    });
    ro.observe(canvasEl);
    auditChartState.resizeObserver = ro;
  }
}

async function _loadAuditChart() {
  if (!auditChartState.positionId) return;
  const metaEl = document.getElementById("auditChartMeta");
  if (metaEl) metaEl.innerHTML = `<span class="auto-spinner"></span>Memuat candle &amp; histori AI...`;
  try {
    const data = await apiFetch(
      `/api/automation/paper/positions/${auditChartState.positionId}/audit-chart?interval=${encodeURIComponent(auditChartState.interval)}&limit=250`
    );
    _renderAuditChartFromData(data);
  } catch (err) {
    showToast(`Gagal memuat Chart Audit: ${err.message}`);
    if (metaEl) metaEl.textContent = `Gagal memuat chart: ${err.message}`;
  }
}

window.openPositionAuditChart = async function (positionId, symbol = "") {
  const sym = String(symbol || "").trim().toUpperCase();
  auditChartState.positionId = positionId;
  auditChartState.symbol = sym;

  // Also auto-filter AI Decision Audit Feed strictly to this position (same as clicking pair link)
  activeDecisionPositionFilter = { positionId: `paper:${positionId}`, id: positionId, symbol: sym };
  renderActivePosFilterChip();
  const symInput = document.getElementById("filterDecisionSymbol");
  if (symInput) symInput.value = "";
  pagerState.decisions.page = 1;

  const card = document.getElementById("auditChartCard");
  if (card) {
    card.style.display = "flex";
    card.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  await Promise.all([
    _loadAuditChart(),
    loadDecisionsOnly().catch(() => {}),
  ]);
};

window.cancelPaperOrder = async function (positionId, symbol = "") {
  const symLabel = symbol ? ` (${symbol})` : "";
  const ok = await showConfirmModal({
    title: `Batalkan Order Pending #${positionId}${symLabel}?`,
    message:
      "Order LIMIT yang masih PENDING ini akan dibatalkan, margin virtual yang tertahan (frozen) akan dilepas kembali ke Available Balance, dan status Trade Setup terkait akan diubah ke MANUAL_SKIPPED.",
    confirmText: "Ya, Batalkan Order",
    danger: true,
  });
  if (!ok) return;

  try {
    await apiFetch(`/api/automation/paper/positions/${positionId}/cancel`, { method: "POST" });
    showToast(`Order Paper #${positionId}${symLabel} dibatalkan & margin dilepas.`);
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

window.decideApproval = async function (decisionId, verb, btnEl, entryType) {
  const cell = btnEl?.closest(".approval-actions") || document.querySelector(`[data-approval-cell="${decisionId}"]`);
  const buttons = cell ? Array.from(cell.querySelectorAll("button")) : (btnEl ? [btnEl] : []);
  const origHtml = btnEl ? btnEl.innerHTML : null;
  buttons.forEach((b) => { b.disabled = true; });
  if (btnEl) {
    const label =
      verb === "reject"
        ? "Rejecting..."
        : entryType === "MARKET"
          ? "Market..."
          : entryType === "LIMIT"
            ? "Limit..."
            : "Approving...";
    btnEl.innerHTML = `<span class="auto-spinner"></span>${label}`;
  }
  try {
    const qs = verb === "approve" && entryType ? `?entry_type=${encodeURIComponent(entryType)}` : "";
    const res = await apiFetch(`/api/automation/decisions/${decisionId}/${verb}${qs}`, { method: "POST" });
    showToast(res.message || `Decision #${decisionId} -> ${verb}`);
    await loadAll();
  } catch (err) {
    showToast(`Gagal: ${err.message}`);
    buttons.forEach((b) => { b.disabled = false; });
    if (btnEl && origHtml !== null) btnEl.innerHTML = origHtml;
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
    losing_streak_reduce_after: Number(document.getElementById("cfgStreakReduceAfter")?.value ?? 3),
    losing_streak_size_multiplier: Number(document.getElementById("cfgStreakSizeMult")?.value ?? 0.6),
    cooldown_minutes: Number(document.getElementById("cfgCooldownMin").value),
    symbol_sl_cooldown_minutes: Number(document.getElementById("cfgSymCooldownMin").value),
    min_hold_minutes: Number(document.getElementById("cfgMinHoldMin").value),
    position_action_cooldown_minutes: Number(document.getElementById("cfgActionCooldownMin").value),
    semi_auto_reject_cooldown_minutes: Number(document.getElementById("cfgRejectCooldownMin")?.value ?? 30),
    position_manager_poll_seconds: Number(document.getElementById("cfgPmPollSec").value),
    paper_initial_balance_usdt: Number(document.getElementById("cfgPaperBalance").value),
    paper_default_leverage: Number(document.getElementById("cfgPaperLeverage")?.value || 5),
    entry_agent_model_id: document.getElementById("cfgModelEntry").value || "",
    position_manager_model_id: document.getElementById("cfgModelPm").value || "",
    position_manager_routine_model_id: document.getElementById("cfgModelPmRoutine").value || "",
  };
  const saved = await apiFetch("/api/automation/config", { method: "POST", body: JSON.stringify(payload) });
  renderConfig(saved);
  showToast("Konfigurasi automasi tersimpan.");
}

const knownDecisionSymbols = new Set();

function updateSymbolDatalist(items) {
  const dl = document.getElementById("decisionSymbolList");
  if (!dl || !items) return;
  let changed = false;
  items.forEach((item) => {
    const sym = String(item?.symbol || "").trim().toUpperCase();
    if (sym && !knownDecisionSymbols.has(sym)) {
      knownDecisionSymbols.add(sym);
      changed = true;
    }
  });
  if (changed) {
    dl.innerHTML = Array.from(knownDecisionSymbols)
      .sort()
      .map((s) => `<option value="${esc(s)}"></option>`)
      .join("");
  }
}

function buildDecisionsUrl() {
  const st = pagerState.decisions;
  const params = new URLSearchParams({
    limit: String(st.pageSize),
    offset: String((st.page - 1) * st.pageSize),
  });
  const sym = String(document.getElementById("filterDecisionSymbol")?.value || "").trim().toUpperCase();
  const dtype = String(document.getElementById("filterDecisionType")?.value || "").trim().toUpperCase();
  const execSt = String(document.getElementById("filterDecisionStatus")?.value || "").trim().toUpperCase();
  const dFrom = autoDateRange.startDate || "";
  const dTo = autoDateRange.endDate || "";
  if (sym) params.set("symbol", sym);
  if (activeDecisionPositionFilter && activeDecisionPositionFilter.positionId) {
    params.set("position_id", activeDecisionPositionFilter.positionId);
  }
  if (dtype) params.set("decision_type", dtype);
  if (execSt) params.set("execution_status", execSt);
  if (dFrom) params.set("date_from", dFrom);
  if (dTo) params.set("date_to", dTo);
  if (dFrom || dTo) params.set("tz_offset", "-420");
  return `/api/automation/decisions?${params.toString()}`;
}

function buildPaperPositionsUrl() {
  const st = pagerState.paper;
  const params = new URLSearchParams({
    limit: String(st.pageSize),
    offset: String((st.page - 1) * st.pageSize),
  });
  const sym = String(document.getElementById("filterPaperSymbol")?.value || "").trim().toUpperCase();
  const dir = String(document.getElementById("filterPaperDirection")?.value || "").trim().toUpperCase();
  const status = String(document.getElementById("filterPaperStatus")?.value || "").trim().toUpperCase();
  const dFrom = paperDateRange.startDate || "";
  const dTo = paperDateRange.endDate || "";
  if (sym) params.set("symbol", sym);
  if (dir) params.set("direction", dir);
  if (status) params.set("status", status);
  if (dFrom) params.set("date_from", dFrom);
  if (dTo) params.set("date_to", dTo);
  if (dFrom || dTo) params.set("tz_offset", "-420");
  return `/api/automation/paper/positions?${params.toString()}`;
}

async function loadPaperPositionsOnly() {
  const st = pagerState.paper;
  const data = await apiFetch(buildPaperPositionsUrl());
  st.total = Number(data.total || 0);
  const badge = document.getElementById("paperTotalBadge");
  if (badge) badge.textContent = `${st.total} posisi`;
  updateSymbolDatalist(data.items);
  renderPaperPositions(data.items);
  renderPager("paperPositionsPager", "paper", () => loadPaperPositionsOnly().catch(() => {}));
}

async function loadCircuitEventsOnly() {
  const st = pagerState.circuit;
  const data = await apiFetch(
    `/api/automation/circuit-events?limit=${st.pageSize}&offset=${(st.page - 1) * st.pageSize}`
  );
  st.total = Number(data.total || 0);
  renderCircuitEvents(data.items);
  renderPager("circuitEventsPager", "circuit", () => loadCircuitEventsOnly().catch(() => {}));
}

async function loadDecisionsOnly() {
  const st = pagerState.decisions;
  const decisions = await apiFetch(buildDecisionsUrl());
  st.total = Number(decisions.total || 0);
  updateSymbolDatalist(decisions.items);
  renderDecisions(decisions);
  renderPager("decisionsPager", "decisions", () => loadDecisionsOnly().catch(() => {}));
}

async function loadLiveData() {
  const pSt = pagerState.paper;
  const cSt = pagerState.circuit;
  const dSt = pagerState.decisions;
  const [pf, summary, comp, positions, events, decisions] = await Promise.all([
    apiFetch("/api/automation/portfolio-state"),
    apiFetch("/api/automation/paper/summary"),
    apiFetch("/api/automation/paper/comparison"),
    apiFetch(buildPaperPositionsUrl()),
    apiFetch(`/api/automation/circuit-events?limit=${cSt.pageSize}&offset=${(cSt.page - 1) * cSt.pageSize}`),
    apiFetch(buildDecisionsUrl()),
  ]);
  pSt.total = Number(positions.total || 0);
  const paperBadge = document.getElementById("paperTotalBadge");
  if (paperBadge) paperBadge.textContent = `${pSt.total} posisi`;
  cSt.total = Number(events.total || 0);
  dSt.total = Number(decisions.total || 0);
  updateSymbolDatalist(positions.items);
  updateSymbolDatalist(decisions.items);
  renderPortfolioAndSummary(pf, summary, comp);
  loadReadiness().catch(() => {});
  renderPaperPositions(positions.items);
  renderCircuitEvents(events.items);
  renderDecisions(decisions);
  renderPager("paperPositionsPager", "paper", () => loadPaperPositionsOnly().catch(() => {}));
  renderPager("circuitEventsPager", "circuit", () => loadCircuitEventsOnly().catch(() => {}));
  renderPager("decisionsPager", "decisions", () => loadDecisionsOnly().catch(() => {}));
}

function renderScannerRef(scannerCfg) {
  const sumEl = document.getElementById("scannerRefSummary");
  const hintConf = document.getElementById("refHintMinConf");
  const hintSl = document.getElementById("refHintSlCooldown");
  const hintDir = document.getElementById("refHintSameDir");
  if (!scannerCfg) {
    if (sumEl) sumEl.textContent = "Tidak tersedia";
    return;
  }
  const minConf = scannerCfg.min_confidence ?? "-";
  const slCd = scannerCfg.sl_cooldown_minutes ?? 0;
  const maxDir = scannerCfg.max_active_same_direction ?? 0;
  const maxDirTxt = Number(maxDir) === 0 ? "0 (Bebas)" : String(maxDir);
  const slCdTxt = Number(slCd) === 0 ? "0m (OFF)" : `${slCd}m`;

  if (sumEl) {
    sumEl.innerHTML =
      `Min AI Conf: <b>${esc(String(minConf))}%</b> &bull; ` +
      `SL Cooldown: <b>${esc(slCdTxt)}</b> &bull; ` +
      `Maks Pair Searah: <b>${esc(maxDirTxt)}</b>`;
  }
  if (hintConf) hintConf.textContent = `Scanner: ${minConf}%`;
  if (hintSl) hintSl.textContent = `Scanner: ${slCdTxt}`;
  if (hintDir) hintDir.textContent = `Scanner: ${maxDirTxt}`;
}

async function loadAll() {
  const [models, cfg, scannerCfg] = await Promise.all([
    apiFetch("/api/ai/models"),
    apiFetch("/api/automation/config"),
    apiFetch("/api/scanner/settings").catch(() => null),
  ]);
  populateModelSelects(models);
  renderConfig(cfg);
  renderScannerRef(scannerCfg);
  await loadLiveData();
}

async function init() {
  applySavedTheme();
  document.getElementById("btnAutoTheme")?.addEventListener("click", () => {
    const curr = document.documentElement.getAttribute("data-theme");
    applyTheme(curr === "dark" ? "light" : "dark");
  });

  // Collapsible Hard Risk Guardrails & AI Model Config section (persisted in localStorage)
  const CFG_COLLAPSE_KEY = "mexc_auto_cfg_collapsed";
  const applyConfigCollapse = (collapsed) => {
    const sec = document.getElementById("autoConfigSection");
    const btn = document.getElementById("btnToggleConfigSection");
    const caret = document.getElementById("configToggleCaret");
    const label = document.getElementById("configToggleLabel");
    if (sec) sec.classList.toggle("hidden", collapsed);
    if (btn) btn.setAttribute("aria-expanded", String(!collapsed));
    if (caret) caret.textContent = collapsed ? "▸" : "▾";
    if (label) {
      label.textContent = collapsed
        ? "Tampilkan Pengaturan (Hard Risk Guardrails & AI Model)"
        : "Sembunyikan Pengaturan (Hard Risk Guardrails & AI Model)";
    }
    try { localStorage.setItem(CFG_COLLAPSE_KEY, collapsed ? "1" : "0"); } catch (_) {}
  };
  let savedCollapsed = false;
  try { savedCollapsed = localStorage.getItem(CFG_COLLAPSE_KEY) === "1"; } catch (_) {}
  applyConfigCollapse(savedCollapsed);
  document.getElementById("btnToggleConfigSection")?.addEventListener("click", () => {
    const sec = document.getElementById("autoConfigSection");
    applyConfigCollapse(sec ? !sec.classList.contains("hidden") : false);
  });

  // Collapsible Evaluasi Performa Paper section (persisted in localStorage)
  const EVAL_COLLAPSE_KEY = "mexc_auto_eval_collapsed";
  const applyEvalCollapse = (collapsed) => {
    const sec = document.getElementById("autoEvalSection");
    const btn = document.getElementById("btnToggleEvalSection");
    const caret = document.getElementById("evalToggleCaret");
    const label = document.getElementById("evalToggleLabel");
    if (sec) sec.classList.toggle("hidden", collapsed);
    if (btn) btn.setAttribute("aria-expanded", String(!collapsed));
    if (caret) caret.textContent = collapsed ? "▸" : "▾";
    if (label) {
      label.textContent = collapsed
        ? "Tampilkan Evaluasi Performa Paper (AI-Managed vs Static TP/SL)"
        : "Sembunyikan Evaluasi Performa Paper (AI-Managed vs Static TP/SL)";
    }
    try { localStorage.setItem(EVAL_COLLAPSE_KEY, collapsed ? "1" : "0"); } catch (_) {}
  };
  let savedEvalCollapsed = false;
  try { savedEvalCollapsed = localStorage.getItem(EVAL_COLLAPSE_KEY) === "1"; } catch (_) {}
  applyEvalCollapse(savedEvalCollapsed);
  document.getElementById("btnToggleEvalSection")?.addEventListener("click", () => {
    const sec = document.getElementById("autoEvalSection");
    applyEvalCollapse(sec ? !sec.classList.contains("hidden") : false);
  });

  // Interactive (i) info buttons for Automation settings
  const infoBox = document.getElementById("autoFieldInfoBox");
  const infoTitle = document.getElementById("autoFieldInfoTitle");
  const infoDesc = document.getElementById("autoFieldInfoDesc");
  let activeInfoBtn = null;
  document.querySelectorAll(".auto-info-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (activeInfoBtn === btn && infoBox && !infoBox.classList.contains("hidden")) {
        infoBox.classList.add("hidden");
        btn.classList.remove("active");
        activeInfoBtn = null;
        return;
      }
      if (activeInfoBtn) activeInfoBtn.classList.remove("active");
      activeInfoBtn = btn;
      btn.classList.add("active");
      if (infoTitle) infoTitle.textContent = btn.getAttribute("data-info-title") || "Info Pengaturan";
      if (infoDesc) infoDesc.textContent = btn.getAttribute("data-info") || "";
      if (infoBox) {
        infoBox.classList.remove("hidden");
        infoBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
  });
  document.getElementById("btnCloseAutoInfo")?.addEventListener("click", () => {
    if (infoBox) infoBox.classList.add("hidden");
    if (activeInfoBtn) {
      activeInfoBtn.classList.remove("active");
      activeInfoBtn = null;
    }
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
  const topbar = document.getElementById("autoTopbar");
  if (topbar) topbar.style.display = "flex";
  document.getElementById("autoApp").style.display = "flex";
  // Initialize Paper Positions 2-month Date Range Picker (default: Today WIB) BEFORE initial loadAll()
  const paperDatePicker = initDateRangePicker(
    "paper",
    paperDateRange,
    () => {
      pagerState.paper.page = 1;
      loadPaperPositionsOnly().catch(() => {});
    },
    { defaultPreset: "today" }
  );
  try {
    await loadAll();
  } catch (err) {
    showToast(`Gagal memuat data automasi: ${err.message}`);
  }

  // Audit Feed filter listeners (always reset to page 1 on filter change)
  let _filterDebounce = null;
  const triggerFilterRefresh = () => {
    clearTimeout(_filterDebounce);
    _filterDebounce = setTimeout(() => {
      pagerState.decisions.page = 1;
      loadDecisionsOnly().catch((e) => showToast(`Gagal filter audit feed: ${e.message}`));
    }, 250);
  };
  const immediateFilterRefresh = () => {
    pagerState.decisions.page = 1;
    loadDecisionsOnly().catch((e) => showToast(`Gagal filter audit feed: ${e.message}`));
  };
  const datePicker = initAutoDateRangePicker(immediateFilterRefresh);
  document.getElementById("filterDecisionSymbol")?.addEventListener("input", triggerFilterRefresh);
  document.getElementById("filterDecisionType")?.addEventListener("change", immediateFilterRefresh);
  document.getElementById("filterDecisionStatus")?.addEventListener("change", immediateFilterRefresh);
  document.getElementById("btnClearDecisionFilter")?.addEventListener("click", () => {
    ["filterDecisionSymbol", "filterDecisionType", "filterDecisionStatus"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.value = "";
    });
    activeDecisionPositionFilter = null;
    renderActivePosFilterChip();
    datePicker.reset();
    pagerState.decisions.page = 1;
    loadDecisionsOnly().catch(() => {});
  });

  // Audit Chart controls (TF buttons, Candle/Line toggle, HOLD toggle, Close button, tap outside to hide tooltip)
  document.querySelectorAll(".audit-tf-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tf = btn.getAttribute("data-tf") || "Min15";
      auditChartState.interval = tf;
      document.querySelectorAll(".audit-tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
      _loadAuditChart();
    });
  });
  document.querySelectorAll(".audit-style-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const style = btn.getAttribute("data-style") || "candle";
      auditChartState.chartStyle = style;
      document.querySelectorAll(".audit-style-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (auditChartState.data) {
        _renderAuditChartFromData(auditChartState.data);
      }
    });
  });
  document.querySelectorAll(".audit-overlay-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.getAttribute("data-overlay") || "lines";
      auditChartState.overlayMode = mode;
      document.querySelectorAll(".audit-overlay-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (auditChartState.data) {
        _renderAuditChartFromData(auditChartState.data);
      }
    });
  });
  document.getElementById("chkAuditShowHold")?.addEventListener("change", () => {
    _renderAuditChartRings();
  });
  document.getElementById("btnCloseAuditChart")?.addEventListener("click", () => {
    _destroyAuditChart();
    const card = document.getElementById("auditChartCard");
    if (card) card.style.display = "none";
  });
  document.getElementById("auditChartStage")?.addEventListener("click", () => {
    const tip = document.getElementById("auditChartTooltip");
    if (tip) tip.style.display = "none";
  });

  // Auto-refresh live KPI, Paper Positions, Circuit Events & AI Decisions every 10s
  // (only when tab is visible; does not overwrite config form inputs while editing)
  setInterval(() => {
    if (document.visibilityState === "visible") {
      loadLiveData().catch(() => {});
    }
  }, 10000);

  const btnRefresh = document.getElementById("btnRefreshAll");
  btnRefresh.addEventListener("click", () =>
    withButtonLoading(btnRefresh, "Memuat...", async () => {
      try {
        await loadAll();
        showToast("Data diperbarui.");
      } catch (e) {
        showToast(`Gagal refresh: ${e.message}`);
      }
    })
  );

  const btnQuickMode = document.getElementById("btnQuickSaveMode");
  btnQuickMode.addEventListener("click", () =>
    withButtonLoading(btnQuickMode, "Menyimpan...", async () => {
      try {
        await saveConfigPayload();
      } catch (e) {
        showToast(`Gagal simpan mode: ${e.message}`);
      }
    })
  );

  const btnSaveCfg = document.getElementById("btnSaveConfig");
  document.getElementById("cfgMode")?.addEventListener("change", (e) => {
    const modeVal = String(e.target?.value || "OFF").toUpperCase();
    const enEl = document.getElementById("cfgEnabled");
    if (enEl) enEl.checked = modeVal !== "OFF";
    syncSemiAutoModeFields();
  });
  btnSaveCfg.addEventListener("click", () =>
    withButtonLoading(btnSaveCfg, "Menyimpan...", async () => {
      try {
        await saveConfigPayload();
      } catch (e) {
        showToast(`Gagal simpan konfigurasi: ${e.message}`);
      }
    })
  );

  const btnKill = document.getElementById("btnKillSwitch");
  btnKill.addEventListener("click", async () => {
    const nextActive = !(currentConfig && currentConfig.kill_switch_active);
    const ok = await showConfirmModal({
      title: nextActive ? "🛑 Aktifkan Emergency Kill Switch?" : "🟢 Nonaktifkan Kill Switch?",
      message: nextActive
        ? "Seluruh pembukaan order baru (OPEN_ORDER) oleh AI akan langsung diblokir. Posisi yang sudah terbuka tetap aman (SL/TP dan aksi close tetap berjalan)."
        : "Kill Switch akan dilepas sehingga automasi kembali mengikuti mode yang sedang aktif.",
      confirmText: nextActive ? "Ya, Aktifkan Kill Switch" : "Ya, Nonaktifkan",
      danger: nextActive,
    });
    if (!ok) return;

    await withButtonLoading(btnKill, nextActive ? "Mengaktifkan..." : "Melepas...", async () => {
      try {
        const cfg = await apiFetch("/api/automation/kill-switch", {
          method: "POST",
          body: JSON.stringify({
            active: nextActive,
            reason: nextActive ? "Emergency Kill Switch via Dashboard" : "Resumed via Dashboard",
          }),
        });
        showToast(nextActive ? "🛑 Kill Switch AKTIF!" : "🟢 Kill Switch dinonaktifkan.");
        await loadAll();
        renderConfig(cfg);
      } catch (e) {
        showToast(`Gagal: ${e.message}`);
      }
    });
    if (currentConfig) renderConfig(currentConfig);
  });

  const btnCloseAll = document.getElementById("btnCloseAll");
  btnCloseAll.addEventListener("click", async () => {
    const ok = await showConfirmModal({
      title: "⚠ Tutup Semua Posisi Paper?",
      message:
        "Aksi ini akan langsung mengaktifkan Emergency Kill Switch, menutup paksa seluruh posisi Paper yang sedang OPEN/PARTIAL pada harga mark terakhir, dan membatalkan semua order LIMIT yang masih PENDING. Histori trade & PnL tetap tersimpan.",
      confirmText: "Ya, Close All Paper",
      danger: true,
    });
    if (!ok) return;

    await withButtonLoading(btnCloseAll, "Menutup semua...", async () => {
      try {
        const res = await apiFetch("/api/automation/close-all", { method: "POST" });
        showToast(
          `Close All selesai: ${res.closed_paper_positions.length} ditutup, ${res.canceled_paper_orders.length} dibatalkan.`
        );
        await loadAll();
      } catch (e) {
        showToast(`Gagal: ${e.message}`);
      }
    });
  });

  let paperSymDebounce = null;
  document.getElementById("filterPaperSymbol")?.addEventListener("input", () => {
    clearTimeout(paperSymDebounce);
    paperSymDebounce = setTimeout(() => {
      pagerState.paper.page = 1;
      loadPaperPositionsOnly().catch(() => {});
    }, 260);
  });
  ["filterPaperDirection", "filterPaperStatus"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => {
      pagerState.paper.page = 1;
      loadPaperPositionsOnly().catch(() => {});
    });
  });
  document.getElementById("btnResetPaperFilter")?.addEventListener("click", () => {
    const sEl = document.getElementById("filterPaperSymbol");
    const dEl = document.getElementById("filterPaperDirection");
    const stEl = document.getElementById("filterPaperStatus");
    if (sEl) sEl.value = "";
    if (dEl) dEl.value = "";
    if (stEl) stEl.value = "";
    paperDatePicker.reset();
    pagerState.paper.page = 1;
    loadPaperPositionsOnly().catch(() => {});
  });

  const btnResetPaper = document.getElementById("btnResetPaper");
  btnResetPaper.addEventListener("click", async () => {
    const ok = await showConfirmModal({
      title: "🔄 Reset Paper Account?",
      message:
        "Seluruh histori posisi Paper, order Paper, dan kurva equity virtual akan dihapus permanen dan dikembalikan ke saldo awal (Paper Balance). Aksi ini tidak bisa dibatalkan.",
      confirmText: "Ya, Reset Paper",
      danger: true,
    });
    if (!ok) return;

    await withButtonLoading(btnResetPaper, "Mereset...", async () => {
      try {
        await apiFetch("/api/automation/paper/reset", { method: "POST" });
        showToast("Paper account berhasil di-reset.");
        await loadAll();
      } catch (e) {
        showToast(`Gagal: ${e.message}`);
      }
    });
  });

  // Prune AI Decision Audit Logs Modal (with live preview + locked loading spinner)
  const pruneBackdrop = document.getElementById("pruneAuditModalBackdrop");
  const pruneDateInput = document.getElementById("pruneAuditBeforeDate");
  const pruneKeepPending = document.getElementById("pruneAuditKeepPending");
  const prunePreviewBox = document.getElementById("pruneAuditPreviewBox");
  const btnPruneCancel = document.getElementById("btnPruneAuditCancel");
  const btnPruneConfirm = document.getElementById("btnPruneAuditConfirm");
  let pruneBusy = false;
  let pruneMatchedCount = 0;

  const formatWibDateOffset = (daysAgo) => {
    const dt = new Date(Date.now() - daysAgo * 86400000);
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Jakarta",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(dt);
  };

  const buildPruneParams = (dryRun) => {
    const params = new URLSearchParams({
      tz_offset: "-420",
      keep_pending_approval: String(Boolean(pruneKeepPending?.checked ?? true)),
      dry_run: String(Boolean(dryRun)),
    });
    const bDate = String(pruneDateInput?.value || "").trim();
    if (bDate) params.set("before_date", bDate);
    return params.toString();
  };

  const refreshPrunePreview = async () => {
    if (!prunePreviewBox || !btnPruneConfirm) return;
    prunePreviewBox.innerHTML = `<span class="auto-spinner"></span>Menghitung jumlah data audit...`;
    btnPruneConfirm.disabled = true;
    try {
      const res = await apiFetch(`/api/automation/decisions/prune?${buildPruneParams(true)}`, { method: "POST" });
      pruneMatchedCount = Number(res.matched_count || 0);
      const rangeLbl = res.before_date ? `dari tanggal <b>${esc(res.before_date)}</b> ke belakang` : `<b>seluruh riwayat</b>`;
      if (pruneMatchedCount > 0) {
        prunePreviewBox.innerHTML = `Akan menghapus <b>${pruneMatchedCount.toLocaleString("id-ID")}</b> catatan audit (${rangeLbl}).`;
        btnPruneConfirm.disabled = false;
      } else {
        prunePreviewBox.innerHTML = `Tidak ada catatan audit yang cocok (${rangeLbl}).`;
        btnPruneConfirm.disabled = true;
      }
    } catch (err) {
      prunePreviewBox.innerHTML = `<span style="color:#ef4444;">Gagal cek preview: ${esc(err.message)}</span>`;
      btnPruneConfirm.disabled = true;
    }
  };

  const openPruneModal = () => {
    if (!pruneBackdrop) return;
    if (pruneDateInput && !pruneDateInput.value) {
      pruneDateInput.value = formatWibDateOffset(7);
    }
    pruneBackdrop.classList.add("open");
    refreshPrunePreview();
  };

  const closePruneModal = () => {
    if (pruneBusy || !pruneBackdrop) return;
    pruneBackdrop.classList.remove("open");
  };

  document.getElementById("btnOpenPruneAudit")?.addEventListener("click", openPruneModal);
  btnPruneCancel?.addEventListener("click", closePruneModal);
  pruneBackdrop?.addEventListener("click", (e) => {
    if (e.target === pruneBackdrop) closePruneModal();
  });
  pruneDateInput?.addEventListener("change", refreshPrunePreview);
  pruneKeepPending?.addEventListener("change", refreshPrunePreview);
  document.querySelectorAll(".btn-prune-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (pruneBusy || !pruneDateInput) return;
      const d = btn.getAttribute("data-days");
      pruneDateInput.value = d === "all" ? "" : formatWibDateOffset(Number(d));
      refreshPrunePreview();
    });
  });

  btnPruneConfirm?.addEventListener("click", async () => {
    if (pruneBusy || pruneMatchedCount <= 0) return;
    pruneBusy = true;
    const origHtml = btnPruneConfirm.innerHTML;
    btnPruneConfirm.disabled = true;
    if (btnPruneCancel) btnPruneCancel.disabled = true;
    if (pruneDateInput) pruneDateInput.disabled = true;
    if (pruneKeepPending) pruneKeepPending.disabled = true;
    btnPruneConfirm.innerHTML = `<span class="auto-spinner"></span>Menghapus ${pruneMatchedCount.toLocaleString("id-ID")} data...`;
    if (prunePreviewBox) {
      prunePreviewBox.innerHTML = `<span class="auto-spinner"></span>Sedang menghapus riwayat audit secara batch, harap tunggu...`;
    }
    try {
      const res = await apiFetch(`/api/automation/decisions/prune?${buildPruneParams(false)}`, { method: "POST" });
      showToast(`🗑 Berhasil menghapus ${Number(res.deleted_count || 0).toLocaleString("id-ID")} riwayat audit.`);
      pagerState.decisions.page = 1;
      await loadDecisionsOnly();
      pruneBusy = false;
      closePruneModal();
    } catch (err) {
      showToast(`Gagal hapus riwayat audit: ${err.message}`);
      if (prunePreviewBox) {
        prunePreviewBox.innerHTML = `<span style="color:#ef4444;">Gagal menghapus: ${esc(err.message)}</span>`;
      }
    } finally {
      pruneBusy = false;
      btnPruneConfirm.innerHTML = origHtml;
      btnPruneConfirm.disabled = false;
      if (btnPruneCancel) btnPruneCancel.disabled = false;
      if (pruneDateInput) pruneDateInput.disabled = false;
      if (pruneKeepPending) pruneKeepPending.disabled = false;
    }
  });

  const btnEpochNew = document.getElementById("btnEpochNew");
  btnEpochNew?.addEventListener("click", async () => {
    const ok = await showConfirmModal({
      title: "Mulai periode paper baru?",
      message:
        "Hitungan Go/No-Go (trade closed, PF dalam R, approval SEMI_AUTO, token LLM) dimulai dari sekarang. " +
        "Posisi dan histori paper lama TIDAK dihapus (beda dengan Reset Paper).",
      confirmText: "Ya, Mulai Periode Baru",
      danger: false,
    });
    if (!ok) return;
    await withButtonLoading(btnEpochNew, "Menyimpan...", async () => {
      try {
        await apiFetch("/api/automation/paper/epoch", {
          method: "POST",
          body: JSON.stringify({ use_now: true, note: "Dimulai dari dashboard" }),
        });
        await loadReadiness(true);
        showToast("Periode paper baru dimulai. Histori lama tetap tersimpan.");
      } catch (e) {
        showToast(`Gagal menyimpan periode: ${e.message}`);
      }
    });
  });

  const btnEpochClear = document.getElementById("btnEpochClear");
  btnEpochClear?.addEventListener("click", () =>
    withButtonLoading(btnEpochClear, "Menyimpan...", async () => {
      try {
        await apiFetch("/api/automation/paper/epoch", { method: "POST", body: JSON.stringify({ start: null }) });
        await loadReadiness(true);
        showToast("Go/No-Go kini dihitung dari seluruh histori paper.");
      } catch (e) {
        showToast(`Gagal menyimpan periode: ${e.message}`);
      }
    })
  );

  const btnCf = document.getElementById("btnRunCounterfactual");
  btnCf?.addEventListener("click", () =>
    withButtonLoading(btnCf, "Menghitung...", async () => {
      try {
        const cf = await apiFetch("/api/automation/paper/counterfactual?limit=50", { method: "POST" });
        renderCounterfactualResult(cf);
        showToast(`Simulasi What-If selesai (${cf.evaluated_trades} trade dievaluasi).`);
      } catch (e) {
        showToast(`Gagal hitung What-If: ${e.message}`);
      }
    })
  );

  const btnReconcile = document.getElementById("btnReconcile");
  btnReconcile.addEventListener("click", () =>
    withButtonLoading(btnReconcile, "Mengecek MEXC...", async () => {
      try {
        const rep = await apiFetch("/api/automation/reconcile", { method: "POST" });
        if (rep.healthy) {
          showToast(`✅ MEXC & DB sinkron sehat (${rep.mexc_open_count} posisi MEXC).`);
        } else if (rep.errors && rep.errors.length) {
          showToast(`⚠ Reconcile: ${rep.errors[0]}`);
        } else {
          showToast(
            `⚠ Reconcile: ${rep.missing_hard_sl.length} tanpa hard SL, ${rep.orphan_exchange_positions.length} orphan, ${rep.closed_locally_synced.length} disinkronkan.`
          );
        }
      } catch (e) {
        showToast(`Gagal reconcile: ${e.message}`);
      }
    })
  );
}

document.addEventListener("DOMContentLoaded", init);
