/* 2D Pixel Live AI Office — Zero-overhead browser canvas renderer + WS live stream */

const AUTH_TOKEN_KEY = "mexc_auth_token";
const THEME_STORAGE_KEY = "mexc_dash_theme";

const DESK_LAYOUT = [
  // Top Row: SCANNER FLOOR (4 desks)
  { id: "btc_radar",                 name: "BTC Radar",         role: "Market Mover & Intraday Reversal",     x: 145, y: 125, shirt: "#f59e0b", hair: "#fde68a", accent: "#f59e0b", icon: "BTC" },
  { id: "event_radar",               name: "Event Radar",       role: "24/7 Anomaly & 15m Queue",             x: 395, y: 125, shirt: "#06b6d4", hair: "#a5f3fc", accent: "#06b6d4", icon: "RDR" },
  { id: "autopilot",                 name: "Autopilot Hunter",  role: "Stage 1/2 Pair Triage & Auto Scan",    x: 665, y: 125, shirt: "#8b5cf6", hair: "#ddd6fe", accent: "#8b5cf6", icon: "HNT" },
  { id: "analyzer",                  name: "Setup Analyzer",    role: "Stage 3 Deep Chart AI",                x: 915, y: 125, shirt: "#3b82f6", hair: "#bfdbfe", accent: "#3b82f6", icon: "AI"  },
  // Bottom Row: AUTOMATION & EXECUTION FLOOR (5 desks)
  { id: "entry_agent",               name: "Entry Gatekeeper",  role: "Portfolio & Macro Approval AI",        x: 115, y: 348, shirt: "#10b981", hair: "#a7f3d0", accent: "#10b981", icon: "GTE" },
  { id: "risk_broker",               name: "Risk & Broker",     role: "HardRiskEngine + Paper / MEXC Live",   x: 320, y: 348, shirt: "#ec4899", hair: "#fbcfe8", accent: "#ec4899", icon: "BRK" },
  { id: "position_manager_routine",  name: "PM Routine",        role: "15m Candle & PnL Milestone AI",        x: 530, y: 348, shirt: "#14b8a6", hair: "#99f6e4", accent: "#14b8a6", icon: "PMR" },
  { id: "position_manager_critical", name: "PM Critical",       role: "BTC Shock / Invalidation / Manual AI", x: 740, y: 348, shirt: "#f97316", hair: "#fed7aa", accent: "#f97316", icon: "PMC" },
  { id: "telegram_bot",              name: "Telegram Courier",  role: "Scanner Alerts & 2-Way Approvals",     x: 945, y: 348, shirt: "#0ea5e9", hair: "#bae6fd", accent: "#0ea5e9", icon: "TG"  },
];

const CABLE_LINKS = [
  ["btc_radar", "event_radar"],
  ["event_radar", "autopilot"],
  ["autopilot", "analyzer"],
  ["analyzer", "entry_agent"],
  ["analyzer", "telegram_bot"],
  ["entry_agent", "risk_broker"],
  ["risk_broker", "telegram_bot"],
  ["position_manager_routine", "risk_broker"],
  ["position_manager_critical", "risk_broker"],
  ["btc_radar", "position_manager_critical"],
];

const STATE_COLORS = {
  IDLE: "#64748b",
  WORKING: "#38bdf8",
  SUCCESS: "#22c55e",
  WARNING: "#f59e0b",
  ALERT: "#ef4444",
  LOCKED: "#a855f7",
  OFF: "#334155",
};

const officeState = {
  agents: new Map(),
  system: {},
  events: [],
  packets: [],
  idleResetTimers: new Map(),
  selectedAgentId: "ALL",
  ws: null,
  wsReconnectTimer: null,
  demoRunning: false,
  frameTick: 0,
  lastRenderMs: 0,
  rafId: null,
  clearedSeq: 0, // event server dengan seq <= ini disembunyikan (tombol Bersihkan tetap berlaku setelah refresh)
  demoEvents: [], // log demo lokal, digabung dengan log server
  snapshotQueued: false, // snapshot yang ditunda selama demo berjalan
  authFailed: false,
  wsEverOpened: false,
  countdownStart: new Map(), // agentId -> { target, startMs } untuk progress bar countdown
  cardsSignature: "",
  canvasVisible: true,
};

const CANVAS_W = 1060;
const CANVAS_H = 475;

function getToken() {
  return localStorage.getItem(AUTH_TOKEN_KEY) || "";
}

function esc(val) {
  return String(val ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function applyTheme(theme) {
  const isDark = theme !== "light";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  localStorage.setItem(THEME_STORAGE_KEY, isDark ? "dark" : "light");
  const btn = document.getElementById("btnOfficeTheme");
  if (btn) btn.textContent = isDark ? "☀️" : "🌙";
}

function fmtWibTime(isoStr) {
  if (!isoStr) return "-";
  try {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "-";
    return d.toLocaleTimeString("id-ID", {
      timeZone: "Asia/Jakarta",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  } catch (_) {
    return "-";
  }
}

function fmtCountdown(isoStr) {
  if (!isoStr) return "";
  const targetMs = Date.parse(isoStr);
  if (!Number.isFinite(targetMs)) return "";
  const diffSec = Math.max(0, Math.floor((targetMs - Date.now()) / 1000));
  if (diffSec <= 0) return "sebentar lagi";
  const m = Math.floor(diffSec / 60);
  const s = diffSec % 60;
  if (m >= 60) {
    const h = Math.floor(m / 60);
    return `${h}j ${String(m % 60).padStart(2, "0")}m`;
  }
  if (m > 0) return `${m}m ${String(s).padStart(2, "0")}d`;
  return `${s}d`;
}

const QUIET_LABELS = {
  auto_pair_min_volume: "Volume min pool",
  min_atr_pct: "Min ATR%",
  min_confidence: "Min confidence",
  event_price_burst_pct: "Radar price burst",
  event_oi_spike_pct: "Radar OI spike",
  event_btc_shock_pct: "Radar BTC shock",
  autopilot_pool_size: "Pool Stage-1",
  autopilot_max_picks: "Maks kandidat",
};

function quietTooltip(sys) {
  const ov = sys?.quiet_market_overrides || {};
  const lines = ["Mode Market Sepi aktif: aturan scan dilonggarkan (tidak pernah diperketat)."];
  Object.entries(ov).forEach(([k, v]) => {
    if (k === "active_strategies") {
      const added = (v?.to || []).filter((s) => !(v?.from || []).includes(s));
      if (added.length) lines.push(`• Strategi + ${added.join(", ")}`);
      return;
    }
    lines.push(`• ${QUIET_LABELS[k] || k}: ${v?.from} → ${v?.to}`);
  });
  lines.push("• Range 24h min 0,5%, penalti ATR kecil/choppy Stage-1 off, R:R min −0,2");
  lines.push("• Router AI ikut memakai Mean Reversion & Contrarian Squeeze");
  return lines.join("\n");
}

function getDeskById(id) {
  return DESK_LAYOUT.find((d) => d.id === id) || null;
}

function spawnPacket(fromId, toId, label, state) {
  const a = getDeskById(fromId);
  const b = getDeskById(toId);
  if (!a || !b) return;
  officeState.packets.push({
    fromX: a.x,
    fromY: a.y + 18,
    toX: b.x,
    toY: b.y + 18,
    progress: 0,
    speed: 0.022,
    color: STATE_COLORS[state] || "#38bdf8",
    label: String(label || "").slice(0, 24),
  });
}

function setWsStatus(kind, text) {
  const el = document.getElementById("officeWsPill");
  if (!el) return;
  el.className = `office-pill ${kind}`;
  el.innerHTML = `<span class="office-dot"></span>${esc(text)}`;
}

function scheduleAutoReturnToIdle(agentId, delayMs = 6000) {
  const prev = officeState.idleResetTimers.get(agentId);
  if (prev) clearTimeout(prev);
  const timer = setTimeout(() => {
    officeState.idleResetTimers.delete(agentId);
    const cur = officeState.agents.get(agentId);
    if (!cur) return;
    const st = String(cur.state || "IDLE").toUpperCase();
    // Only auto-decay completed transient states (SUCCESS / transient WARNING)
    if (st !== "SUCCESS" && st !== "WARNING") return;
    if (agentId === "telegram_bot" && Number(cur.meta?.pending_approvals || 0) > 0) return;
    if (agentId === "event_radar" && Number(cur.meta?.pending_count || 0) > 0) return;
    officeState.agents.set(agentId, {
      ...cur,
      state: "IDLE",
      task: "Standby",
      detail: "",
      symbol: "",
    });
    renderAgentCards();
  }, delayMs);
  officeState.idleResetTimers.set(agentId, timer);
}

function getDynamicAgentName(agentId, fallbackName) {
  if (agentId === "autopilot") {
    const pmode = String(officeState.system?.pair_selection_mode || "").toUpperCase();
    if (pmode === "TOP_N") return "Top N Volume";
    if (pmode === "AUTO") return "Auto Opportunity";
    if (pmode === "CUSTOM") return "Pair Manual";
    if (pmode === "AI_EVENT_DRIVEN") return "Scheduled Scan";
    if (pmode === "AI_AUTOPILOT") {
      return officeState.system?.hybrid_radar_enabled ? "Autopilot Hybrid" : "Autopilot Hunter";
    }
  }
  return fallbackName || getDeskById(agentId)?.name || agentId;
}

function applyAgentUpdate(ag, { isInitialSnapshot = false, isStatusTickOnly = false } = {}) {
  if (!ag || !ag.id) return;
  const resolvedName = getDynamicAgentName(ag.id, ag.name);
  const existing = officeState.agents.get(ag.id);
  const normalizedAg = {
    ...ag,
    name: resolvedName,
    role: ag.id === "autopilot" && existing?.role && !isInitialSnapshot ? existing.role : ag.role,
    model: isInitialSnapshot ? ag.model : (existing?.model || ag.model || ""),
  };
  const st = String(normalizedAg.state || "IDLE").toUpperCase();
  const prevTimer = officeState.idleResetTimers.get(normalizedAg.id);
  if (prevTimer) {
    clearTimeout(prevTimer);
    officeState.idleResetTimers.delete(normalizedAg.id);
  }
  // Suppress re-animating stale completed SUCCESS/WARNING states on initial load or countdown-only ticks
  if ((isInitialSnapshot || isStatusTickOnly) && (st === "SUCCESS" || st === "WARNING")) {
    const persistentWarn =
      st === "WARNING" &&
      ((normalizedAg.id === "telegram_bot" && Number(normalizedAg.meta?.pending_approvals || 0) > 0) ||
        (normalizedAg.id === "event_radar" && Number(normalizedAg.meta?.pending_count || 0) > 0));
    if (!persistentWarn) {
      const ageMs = normalizedAg.updated_at ? (Date.now() - Date.parse(normalizedAg.updated_at)) : Infinity;
      const alreadyReturnedIdle = existing && String(existing.state || "").toUpperCase() === "IDLE";
      if ((Number.isFinite(ageMs) && ageMs > 8000) || (isStatusTickOnly && alreadyReturnedIdle)) {
        officeState.agents.set(normalizedAg.id, { ...normalizedAg, state: "IDLE", task: "Standby", detail: "", symbol: "" });
        return;
      }
    }
  }
  officeState.agents.set(normalizedAg.id, normalizedAg);
  if (st === "SUCCESS") {
    scheduleAutoReturnToIdle(normalizedAg.id, 6000);
  } else if (st === "WARNING") {
    const keepWarn =
      (normalizedAg.id === "telegram_bot" && Number(normalizedAg.meta?.pending_approvals || 0) > 0) ||
      (normalizedAg.id === "event_radar" && Number(normalizedAg.meta?.pending_count || 0) > 0);
    if (!keepWarn) {
      scheduleAutoReturnToIdle(normalizedAg.id, 7500);
    }
  }
}

function showAuthGate() {
  officeState.authFailed = true;
  clearTimeout(officeState.wsReconnectTimer);
  document.getElementById("officeApp").style.display = "none";
  document.getElementById("officeAuthGate").style.display = "block";
  setWsStatus("err", "Sesi login habis");
}

// Log yang tampil = log server (kecuali yang sudah dibersihkan) + log demo lokal, urut terbaru.
function getVisibleEvents() {
  const server = officeState.events.filter((e) => !(Number(e.seq) > 0 && Number(e.seq) <= officeState.clearedSeq));
  if (!officeState.demoEvents.length) return server;
  return [...officeState.demoEvents, ...server].sort((a, b) => Date.parse(b.at || 0) - Date.parse(a.at || 0));
}

async function fetchLiveSnapshot({ force = false } = {}) {
  if (officeState.authFailed) return null;
  if (officeState.demoRunning && !force) {
    // Jangan timpa animasi demo; sinkron sekali setelah demo selesai.
    officeState.snapshotQueued = true;
    return null;
  }
  const token = getToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const resp = await fetch("/api/agents/live-state", { headers });
  if (resp.status === 401) {
    showAuthGate();
    return null;
  }
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const data = await resp.json();
  officeState.system = data.system || {};
  (data.agents || []).forEach((ag) => applyAgentUpdate(ag, { isInitialSnapshot: true }));
  if (Array.isArray(data.recent_events)) {
    officeState.events = data.recent_events.slice(0, 80);
  }
  renderSystemSummary();
  renderAgentCards();
  renderLogFilterOptions();
  renderLogs();
  return data;
}

function connectWebSocket() {
  if (officeState.authFailed) return;
  const token = getToken();
  if (!token) {
    setWsStatus("warn", "Mode Tanpa Token");
    return;
  }
  if (officeState.ws) {
    try { officeState.ws.close(); } catch (_) {}
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${window.location.host}/ws/events?token=${encodeURIComponent(token)}`;
  setWsStatus("warn", "Menghubungkan...");

  const ws = new WebSocket(wsUrl);
  officeState.ws = ws;

  ws.onopen = () => {
    setWsStatus("ok", "Live WebSocket");
    // Setelah reconnect, sinkron ulang supaya event yang terlewat saat putus tidak membuat status basi.
    if (officeState.wsEverOpened) fetchLiveSnapshot().catch(() => {});
    officeState.wsEverOpened = true;
  };
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      const evtType = msg.type || msg.event;
      const payload = msg.data || msg.payload || {};
      if (evtType === "agent_activity") {
        if (officeState.demoRunning) return; // demo memakai papan lokal; snapshot disinkron setelah demo
        if (payload.agent && payload.agent.id) {
          applyAgentUpdate(payload.agent, { isStatusTickOnly: !payload.event });
        }
        if (payload.handoff && payload.handoff.from && payload.handoff.to) {
          spawnPacket(payload.handoff.from, payload.handoff.to, payload.handoff.label || payload.handoff.symbol, payload.handoff.state);
        }
        if (payload.event) {
          officeState.events.unshift(payload.event);
          if (officeState.events.length > 80) officeState.events.pop();
          renderLogs();
        }
        renderAgentCards();
      } else if (
        evtType === "config_updated" ||
        evtType === "btc_reversal_alert" ||
        evtType === "btc_reversal_alert_cleared" ||
        evtType === "setups_updated"
      ) {
        fetchLiveSnapshot().catch(() => {});
      }
    } catch (_) {}
  };
  ws.onclose = (ev) => {
    if (officeState.ws !== ws) return; // socket lama yang sudah diganti
    if (ev && ev.code === 4401) {
      showAuthGate(); // token tidak valid: berhenti reconnect tiap 4 detik
      return;
    }
    setWsStatus("warn", "Reconnecting...");
    clearTimeout(officeState.wsReconnectTimer);
    officeState.wsReconnectTimer = setTimeout(connectWebSocket, 4000);
  };
  ws.onerror = () => {
    try { ws.close(); } catch (_) {}
  };
}

function getScanModeLabel(sys) {
  const pmode = String(sys?.pair_selection_mode || "TOP_N").toUpperCase();
  const isHybrid = Boolean(sys?.hybrid_radar_enabled);
  const autoOn = Boolean(sys?.auto_scan_enabled);
  const iv = Number(sys?.scan_interval_minutes || 15);
  let base = "Top N by Volume";
  if (pmode === "AUTO") base = "Auto Opportunity";
  else if (pmode === "CUSTOM") base = "Custom Pairs";
  else if (pmode === "AI_EVENT_DRIVEN") return "AI Event Radar (24/7)";
  else if (pmode === "AI_AUTOPILOT") base = isHybrid ? "AI Hunter + Autopilot (Hybrid)" : "AI Hunter + Autopilot";
  return `${base} • ${autoOn ? `Auto ${iv}m` : "Manual"}`;
}

function getAutomationModeLabel(mode, { locked = true } = {}) {
  const m = String(mode || "OFF").toUpperCase();
  if (m === "PAPER") return "Auto Approval — Paper (Shadow)";
  if (m === "SEMI_AUTO") return "Semi-Auto Approval — Paper (Shadow)";
  if (m === "SEMI_AUTO_LIVE") return locked ? "Semi-Auto Approval — LIVE (Phase 6 • Terkunci)" : "Semi-Auto Approval — LIVE";
  if (m === "LIVE") return locked ? "Auto Approval — LIVE (Phase 6 • Terkunci)" : "Auto Approval — LIVE";
  return "OFF";
}

function renderSystemSummary() {
  const sys = officeState.system || {};
  const venueEl = document.getElementById("officeVenuePill");
  const mode = String(sys.automation_mode || "OFF").toUpperCase();
  const autoEnabled = Boolean(sys.automation_enabled) && mode !== "OFF";
  const isLive = autoEnabled && sys.execution_venue === "MEXC_LIVE";
  const modeLabel = autoEnabled
    ? getAutomationModeLabel(mode, { locked: Boolean(sys.phase6_live_locked) })
    : mode !== "OFF"
      ? `OFF (${getAutomationModeLabel(mode, { locked: Boolean(sys.phase6_live_locked) })} • Belum Enabled)`
      : "OFF";
  const isSemiAuto = autoEnabled && (mode === "SEMI_AUTO" || mode === "SEMI_AUTO_LIVE");

  if (venueEl) {
    if (!autoEnabled) {
      venueEl.className = "office-pill";
      venueEl.textContent = mode !== "OFF" ? "AUTOMATION OFF (Unchecked)" : "AUTOMATION OFF";
    } else if (isLive && sys.phase6_live_locked) {
      venueEl.className = "office-pill warn";
      venueEl.textContent = `🔒 ${modeLabel}`;
    } else if (isLive) {
      venueEl.className = "office-pill err";
      venueEl.textContent = `⚡ ${modeLabel}`;
    } else if (mode === "SEMI_AUTO") {
      venueEl.className = "office-pill info";
      venueEl.textContent = `🛡️ ${modeLabel}`;
    } else if (mode === "PAPER") {
      venueEl.className = "office-pill ok";
      venueEl.textContent = `🧪 ${modeLabel}`;
    } else {
      venueEl.className = "office-pill";
      venueEl.textContent = "AUTOMATION OFF";
    }
  }

  const quietOn = Boolean(sys.quiet_market_mode_enabled);
  const scanEl = document.getElementById("sumScanMode");
  if (scanEl) {
    scanEl.textContent = `Scan: ${getScanModeLabel(sys)}`;
  }
  const quietPill = document.getElementById("officeQuietPill");
  if (quietPill) {
    quietPill.style.display = quietOn ? "" : "none";
    quietPill.title = quietOn ? quietTooltip(sys) : "";
  }
  const setTxt = (id, txt, title) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = txt;
    if (title !== undefined) el.title = title;
  };
  const scanLabel = getScanModeLabel(sys);
  const [scanBase, scanSched] = scanLabel.split(" • ");
  setTxt("kpiScanMode", `${quietOn ? "🌙 " : ""}${scanBase}`, scanLabel);
  setTxt("kpiScanSub", `${scanSched || "-"}${quietOn ? " • Mode Market Sepi" : ""}`, quietOn ? quietTooltip(sys) : "");
  setTxt("kpiAutoMode", modeLabel, modeLabel);
  setTxt(
    "kpiAutoSub",
    sys.kill_switch_active
      ? "🔴 Kill switch aktif"
      : isSemiAuto
        ? `Pending approval: ${Number(sys.pending_approvals_count || 0)}`
        : `Venue: ${isLive ? "MEXC LIVE (terkunci)" : "Paper"}`,
  );
  setTxt("kpiPositions", `${sys.open_positions_count || 0} aktif`);
  setTxt("kpiPositionsSub", `${sys.pending_orders_count || 0} order LIMIT pending`);
  const btcAg = officeState.agents.get("btc_radar") || {};
  const btcAlert = String(btcAg.state || "").toUpperCase() === "ALERT";
  setTxt("kpiBtc", btcAlert ? `⚠️ ${btcAg.task || "BTC Reversal"}` : btcAg.meta?.guard_enabled === false ? "Radar OFF" : "Normal");
  setTxt("kpiBtcSub", btcAlert ? "Position Manager memicu BTC_SHOCK" : "Tidak ada reversal aktif");
  const autoEl = document.getElementById("sumAutoMode");
  if (autoEl) autoEl.textContent = `Mode AI: ${modeLabel}`;
  const openEl = document.getElementById("sumOpenPos");
  if (openEl) openEl.textContent = `Posisi Aktif: ${sys.open_positions_count || 0} (Pending: ${sys.pending_orders_count || 0})`;
  const appEl = document.getElementById("sumPendingApp");
  if (appEl) {
    const pendCount = Number(sys.pending_approvals_count || 0);
    appEl.style.display = isSemiAuto || pendCount > 0 ? "" : "none";
    appEl.textContent = `Pending Approval: ${pendCount}`;
  }
  const tgEl = document.getElementById("sumTelegram");
  if (tgEl) {
    const tgOn = Boolean(sys.telegram_enabled);
    if (!tgOn) {
      tgEl.className = "office-pill";
      tgEl.textContent = isSemiAuto ? "📨 Telegram: OFF (Approval di Web)" : "📨 Telegram: OFF";
    } else {
      const flags = [];
      if (sys.telegram_notify_new_setup) flags.push("Setup");
      if (sys.telegram_notify_entry_hit) flags.push("Entry");
      if (sys.telegram_notify_tp50_bep) flags.push("BEP");
      if (sys.telegram_notify_tp_sl) flags.push("TP/SL");
      if (isSemiAuto) flags.push("Semi-Auto");
      tgEl.className = "office-pill info";
      tgEl.textContent = `📨 Telegram: ON (${flags.length ? flags.join(", ") : "Command Only"})`;
    }
  }
  const ksEl = document.getElementById("sumKillSwitch");
  if (ksEl) ksEl.style.display = sys.kill_switch_active ? "" : "none";
}

function statePillClass(st) {
  if (st === "WORKING") return "info";
  if (st === "SUCCESS") return "ok";
  if (st === "WARNING") return "warn";
  if (st === "ALERT") return "err";
  return "";
}

function countdownProgress(agentId, isoStr) {
  const target = Date.parse(isoStr || "");
  if (!Number.isFinite(target)) {
    officeState.countdownStart.delete(agentId);
    return null;
  }
  let rec = officeState.countdownStart.get(agentId);
  if (!rec || rec.target !== target) {
    rec = { target, startMs: Date.now() };
    officeState.countdownStart.set(agentId, rec);
  }
  const span = rec.target - rec.startMs;
  if (span <= 0) return 100;
  return Math.max(0, Math.min(100, ((Date.now() - rec.startMs) / span) * 100));
}

function agentForDesk(desk) {
  return officeState.agents.get(desk.id) || { id: desk.id, name: desk.name, role: desk.role, state: "IDLE", task: "Standby" };
}

function cardRole(ag) {
  if (ag.id === "autopilot" && officeState.system?.quiet_market_mode_enabled) return `${ag.role || ""} • 🌙 Mode Sepi`;
  return ag.role || "";
}

// Render ulang kartu hanya saat isinya berubah; countdown & progress diperbarui tiap detik tanpa membangun ulang DOM.
function renderAgentCards() {
  const grid = document.getElementById("officeAgentsGrid");
  if (!grid) return;
  const sig = JSON.stringify([
    officeState.selectedAgentId,
    officeState.system?.quiet_market_mode_enabled,
    DESK_LAYOUT.map((d) => {
      const ag = agentForDesk(d);
      return [ag.name, ag.role, ag.state, ag.task, ag.symbol, ag.model, ag.next_run_at ? 1 : 0, ag.next_run_at ? "" : ag.updated_at];
    }),
  ]);
  if (sig !== officeState.cardsSignature) {
    officeState.cardsSignature = sig;
    grid.innerHTML = DESK_LAYOUT.map((desk) => {
      const ag = agentForDesk(desk);
      const st = String(ag.state || "IDLE").toUpperCase();
      const cls = [
        "agent-card",
        st === "WORKING" ? "is-working" : "",
        st === "ALERT" ? "is-alert" : "",
        st === "OFF" ? "is-off" : "",
        officeState.selectedAgentId === ag.id ? "is-selected" : "",
      ].filter(Boolean).join(" ");
      const modelLabel = ag.model || "System";
      const role = cardRole(ag);
      return `
        <div class="${cls}" data-agent-card="${esc(ag.id)}" style="--accent:${desk.accent};" role="button" tabindex="0" aria-pressed="${officeState.selectedAgentId === ag.id}">
          <div class="agent-card-top">
            <div class="agent-avatar">${esc(desk.icon)}</div>
            <div class="agent-card-head">
              <div class="agent-card-name">${esc(ag.name)}</div>
              <div class="agent-card-role" title="${esc(role)}">${esc(role)}</div>
            </div>
            <span class="office-pill ${statePillClass(st)}">${esc(st)}</span>
          </div>
          <div class="agent-card-task" title="${esc(ag.detail || ag.task || "")}">${ag.symbol ? `<strong>${esc(ag.symbol)}</strong> — ` : ""}${esc(ag.task || "Standby")}</div>
          <div class="agent-progress" data-progress-for="${esc(ag.id)}" style="${ag.next_run_at ? "" : "visibility:hidden;"}"><span></span></div>
          <div class="agent-card-meta">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:68%;" title="${esc(modelLabel)}">${esc(modelLabel)}</span>
            <span data-cd-for="${esc(ag.id)}"></span>
          </div>
        </div>
      `;
    }).join("");
  }
  updateCardCountdowns();
}

function updateCardCountdowns() {
  DESK_LAYOUT.forEach((desk) => {
    const ag = agentForDesk(desk);
    const cdEl = document.querySelector(`[data-cd-for="${desk.id}"]`);
    if (cdEl) {
      const cd = fmtCountdown(ag.next_run_at);
      const html = cd ? `<span class="cd">⏱ ${esc(cd)}</span>` : `<span>${esc(fmtWibTime(ag.updated_at))}</span>`;
      if (cdEl.innerHTML !== html) cdEl.innerHTML = html;
    }
    const bar = document.querySelector(`[data-progress-for="${desk.id}"] > span`);
    if (bar) {
      const pct = countdownProgress(desk.id, ag.next_run_at);
      bar.style.width = pct === null ? "0%" : `${pct.toFixed(1)}%`;
    }
  });
}

function selectAgent(id) {
  officeState.selectedAgentId = officeState.selectedAgentId === id ? "ALL" : id;
  const sel = document.getElementById("officeLogFilter");
  if (sel) sel.value = officeState.selectedAgentId;
  renderAgentCards();
  renderLogs();
}

function renderLogFilterOptions() {
  const sel = document.getElementById("officeLogFilter");
  if (!sel) return;
  const prevVal = sel.value || "ALL";
  sel.innerHTML = `<option value="ALL">Semua Agen (${DESK_LAYOUT.length})</option>`;
  DESK_LAYOUT.forEach((d) => {
    const ag = officeState.agents.get(d.id);
    const opt = document.createElement("option");
    opt.value = d.id;
    opt.textContent = (ag && ag.name) || d.name;
    sel.appendChild(opt);
  });
  sel.value = prevVal;
}

function renderLogs() {
  const box = document.getElementById("officeLogList");
  if (!box) return;
  const filter = officeState.selectedAgentId;
  const all = getVisibleEvents();
  const rows = filter === "ALL" ? all : all.filter((e) => e.agent_id === filter);

  if (!rows.length) {
    box.innerHTML = `<div style="color:var(--office-muted);padding:10px;">Belum ada aktivitas tercatat${filter !== "ALL" ? " untuk agen ini" : ""}. Klik <strong>▶ Demo Simulasi</strong> untuk melihat animasi alur kerja.</div>`;
    return;
  }
  box.innerHTML = rows.slice(0, 50).map((ev) => {
    const st = String(ev.state || "IDLE").toUpperCase();
    const color = STATE_COLORS[st] || "#94a3b8";
    const symTxt = ev.symbol ? `[${ev.symbol}] ` : "";
    const detailTxt = ev.detail ? ` — <span style="color:var(--office-muted);">${esc(ev.detail)}</span>` : "";
    return `
      <div class="office-log-row${ev.is_demo ? " is-demo" : ""}" style="--row-color:${color};">
        <span style="color:var(--office-muted);">${esc(fmtWibTime(ev.at))}</span>
        <strong>${esc(getDynamicAgentName(ev.agent_id, ev.agent_name))}</strong>
        <span class="office-log-state">${esc(st)}</span>
        <span>${esc(symTxt)}${esc(ev.task)}${detailTxt}</span>
      </div>
    `;
  }).join("");
}

/* ==================== 2D PIXEL CANVAS RENDERER ==================== */

function drawPixelRect(ctx, x, y, w, h, color) {
  ctx.fillStyle = color;
  ctx.fillRect(Math.round(x), Math.round(y), Math.round(w), Math.round(h));
}

function drawRoundedPill(ctx, x, y, w, h, r, fill, stroke) {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, r);
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill();
  }
  if (stroke) {
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }
}

function drawOfficeCanvas(ts) {
  const canvas = document.getElementById("officeCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const isDark = document.documentElement.getAttribute("data-theme") !== "light";
  // HiDPI: backing store mengikuti devicePixelRatio (maks 2) supaya teks tajam; koordinat gambar tetap 1060x475.
  const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
  if (canvas.width !== Math.round(CANVAS_W * dpr)) {
    canvas.width = Math.round(CANVAS_W * dpr);
    canvas.height = Math.round(CANVAS_H * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const W = CANVAS_W;
  const H = CANVAS_H;
  const tick = officeState.frameTick;

  // 1. Background pixel tile floor
  drawPixelRect(ctx, 0, 0, W, H, isDark ? "#080f1e" : "#e2e8f0");
  ctx.strokeStyle = isDark ? "rgba(148,163,184,0.06)" : "rgba(15,23,42,0.06)";
  ctx.lineWidth = 1;
  for (let gx = 0; gx < W; gx += 24) {
    ctx.beginPath();
    ctx.moveTo(gx, 0);
    ctx.lineTo(gx, H);
    ctx.stroke();
  }
  for (let gy = 0; gy < H; gy += 24) {
    ctx.beginPath();
    ctx.moveTo(0, gy);
    ctx.lineTo(W, gy);
    ctx.stroke();
  }

  // Zone dividers & headers
  drawRoundedPill(ctx, 18, 16, W - 36, 206, 12, isDark ? "rgba(30,41,59,0.45)" : "rgba(255,255,255,0.65)", isDark ? "rgba(56,189,248,0.18)" : "rgba(15,23,42,0.1)");
  drawRoundedPill(ctx, 18, 240, W - 36, 212, 12, isDark ? "rgba(30,41,59,0.45)" : "rgba(255,255,255,0.65)", isDark ? "rgba(16,185,129,0.2)" : "rgba(15,23,42,0.1)");

  ctx.font = "bold 11px ui-monospace, Menlo, monospace";
  ctx.fillStyle = isDark ? "#38bdf8" : "#0284c7";
  const scanHeader = `SCANNER & RADAR FLOOR — ${getScanModeLabel(officeState.system).toUpperCase()}`;
  ctx.fillText(scanHeader, 34, 36);
  if (officeState.system?.quiet_market_mode_enabled) {
    const qx = 34 + ctx.measureText(scanHeader).width + 12;
    const qTxt = "🌙 MODE MARKET SEPI";
    const qw = ctx.measureText(qTxt).width + 16;
    drawRoundedPill(ctx, qx, 24, qw, 17, 8, isDark ? "rgba(139,92,246,0.18)" : "rgba(139,92,246,0.12)", "rgba(139,92,246,0.55)");
    ctx.fillStyle = isDark ? "#c4b5fd" : "#6d28d9";
    ctx.fillText(qTxt, qx + 8, 36);
  }

  const floorAutoEnabled = Boolean(officeState.system?.automation_enabled) && String(officeState.system?.automation_mode || "OFF").toUpperCase() !== "OFF";
  const floorModeLabel = floorAutoEnabled
    ? getAutomationModeLabel(officeState.system?.automation_mode, {
        locked: Boolean(officeState.system?.phase6_live_locked),
      }).toUpperCase()
    : "OFF";
  ctx.fillStyle = floorAutoEnabled ? (isDark ? "#34d399" : "#059669") : (isDark ? "#64748b" : "#94a3b8");
  ctx.fillText(`AI AUTOMATION & EXECUTION FLOOR — ${floorModeLabel}`, 34, 260);

  // 2. Floor cables connecting desks
  CABLE_LINKS.forEach(([fromId, toId]) => {
    const a = getDeskById(fromId);
    const b = getDeskById(toId);
    if (!a || !b) return;
    ctx.save();
    ctx.beginPath();
    if (fromId === "btc_radar" && toId === "position_manager_critical") {
      ctx.setLineDash([5, 5]);
      ctx.strokeStyle = isDark ? "rgba(245,158,11,0.25)" : "rgba(217,119,6,0.28)";
    } else if (fromId === "analyzer" && toId === "telegram_bot") {
      const tgSetupOn = Boolean(officeState.system?.telegram_enabled && officeState.system?.telegram_notify_new_setup);
      ctx.setLineDash([5, 5]);
      ctx.strokeStyle = tgSetupOn
        ? (isDark ? "rgba(14,165,233,0.3)" : "rgba(2,132,199,0.28)")
        : (isDark ? "rgba(148,163,184,0.07)" : "rgba(71,85,105,0.08)");
    } else {
      ctx.strokeStyle = isDark ? "rgba(148,163,184,0.2)" : "rgba(71,85,105,0.22)";
    }
    ctx.lineWidth = 3;
    ctx.moveTo(a.x, a.y + 18);
    ctx.lineTo(b.x, b.y + 18);
    ctx.stroke();
    ctx.restore();
  });

  // 3. Draw each of the 8 pixel workstations + characters
  DESK_LAYOUT.forEach((desk) => {
    const ag = officeState.agents.get(desk.id) || {
      id: desk.id,
      name: desk.name,
      state: "IDLE",
      task: "Standby",
    };
    const st = String(ag.state || "IDLE").toUpperCase();
    const stColor = STATE_COLORS[st] || "#64748b";
    const isWorking = st === "WORKING";
    const isAlert = st === "ALERT";
    const isOff = st === "OFF";
    const isSelected = officeState.selectedAgentId === desk.id;

    const cx = desk.x;
    const cy = desk.y;

    // Desk aura glow when working or alert
    if (isWorking || isAlert || isSelected) {
      const pulse = 0.22 + 0.14 * Math.sin(tick * 0.18);
      ctx.save();
      ctx.fillStyle = isAlert
        ? `rgba(239, 68, 68, ${pulse})`
        : isWorking
          ? `rgba(56, 189, 248, ${pulse})`
          : "rgba(56, 189, 248, 0.14)";
      ctx.beginPath();
      ctx.roundRect(cx - 88, cy - 58, 176, 134, 12);
      ctx.fill();
      ctx.restore();
    }

    // Pixel Chair back
    drawPixelRect(ctx, cx - 16, cy - 36, 32, 22, isDark ? "#1e293b" : "#94a3b8");

    // Pixel Character (bobbing when idle, rapid typing bounce when working)
    const bobY = isOff ? 2 : isWorking ? Math.sin(tick * 0.55) * 2.5 : Math.sin(tick * 0.08 + cx) * 1.2;
    const charY = cy - 34 + bobY;

    // Head + Hair
    drawPixelRect(ctx, cx - 10, charY - 12, 20, 18, isOff ? "#64748b" : "#fde2c4");
    drawPixelRect(ctx, cx - 11, charY - 15, 22, 6, isOff ? "#475569" : desk.hair);
    // Eyes
    if (st === "IDLE" || isOff) {
      drawPixelRect(ctx, cx - 6, charY - 4, 4, 2, "#0f172a");
      drawPixelRect(ctx, cx + 2, charY - 4, 4, 2, "#0f172a");
    } else {
      drawPixelRect(ctx, cx - 6, charY - 6, 3, 4, "#0f172a");
      drawPixelRect(ctx, cx + 3, charY - 6, 3, 4, "#0f172a");
    }
    // Shirt / Torso
    drawPixelRect(ctx, cx - 13, charY + 6, 26, 16, isOff ? "#475569" : desk.shirt);
    // Animated Arms (typing fast when WORKING)
    const leftArmY = isWorking ? charY + 12 + (tick % 6 < 3 ? -3 : 2) : charY + 14;
    const rightArmY = isWorking ? charY + 12 + (tick % 6 < 3 ? 2 : -3) : charY + 14;
    drawPixelRect(ctx, cx - 18, leftArmY, 6, 8, isOff ? "#475569" : desk.shirt);
    drawPixelRect(ctx, cx + 12, rightArmY, 6, 8, isOff ? "#475569" : desk.shirt);

    // Pixel Desk Surface
    drawPixelRect(ctx, cx - 62, cy + 12, 124, 26, isDark ? "#1e293b" : "#cbd5e1");
    drawPixelRect(ctx, cx - 62, cy + 12, 124, 4, isDark ? "#334155" : "#94a3b8");
    drawPixelRect(ctx, cx - 56, cy + 38, 8, 12, isDark ? "#0f172a" : "#64748b");
    drawPixelRect(ctx, cx + 48, cy + 38, 8, 12, isDark ? "#0f172a" : "#64748b");

    // Pixel Monitor on Desk
    drawPixelRect(ctx, cx - 22, cy - 6, 44, 22, "#0f172a");
    const screenFill = isOff ? "#1e293b" : isAlert ? "#7f1d1d" : isWorking ? "#0c4a6e" : "#111827";
    drawPixelRect(ctx, cx - 19, cy - 3, 38, 16, screenFill);
    // Animated chart bars inside monitor
    if (!isOff) {
      for (let b = 0; b < 5; b++) {
        const bh = isWorking
          ? 4 + Math.abs(Math.sin(tick * 0.28 + b * 1.3)) * 10
          : 3 + ((b * 3) % 7);
        const bc = isAlert ? "#ef4444" : b % 2 === 0 ? "#22c55e" : "#38bdf8";
        drawPixelRect(ctx, cx - 15 + b * 7, cy + 12 - bh, 4, bh, bc);
      }
    }

    // Coffee Mug on right side of desk (steaming when IDLE!)
    drawPixelRect(ctx, cx + 34, cy + 16, 9, 10, "#e2e8f0");
    if (st === "IDLE") {
      const steamY = cy + 10 - ((tick * 0.4) % 8);
      drawPixelRect(ctx, cx + 37, steamY, 2, 3, "rgba(226,232,240,0.45)");
      // Floating Zzz
      const zOff = (tick * 0.35) % 14;
      ctx.font = "bold 10px ui-monospace, monospace";
      ctx.fillStyle = "rgba(148,163,184,0.75)";
      ctx.fillText("z", cx + 16, cy - 38 - zOff);
    }

    // Alert Siren Beacon (BTC_SHOCK / KILL_SWITCH)
    if (isAlert && tick % 16 < 8) {
      drawPixelRect(ctx, cx - 44, cy + 4, 12, 10, "#ef4444");
      drawPixelRect(ctx, cx - 41, cy + 1, 6, 4, "#fca5a5");
    }

    // Phase 6 Lock icon on Risk & Broker when locked
    if (st === "LOCKED") {
      ctx.font = "13px sans-serif";
      ctx.fillText("🔒", cx - 48, cy + 25);
    }

    // Agent Nameplate & Status Dot under desk
    ctx.font = "bold 11.5px -apple-system, BlinkMacSystemFont, sans-serif";
    ctx.textAlign = "center";
    ctx.fillStyle = isDark ? "#f1f5f9" : "#0f172a";
    ctx.fillText(ag.name || desk.name, cx, cy + 58);

    // Status or Countdown badge under name
    const cd = fmtCountdown(ag.next_run_at);
    const badgeTxt = isWorking
      ? (ag.symbol || "WORKING")
      : cd
        ? `⏱ ${cd}`
        : st;
    ctx.font = "bold 10px ui-monospace, Menlo, monospace";
    const bw = Math.max(54, ctx.measureText(badgeTxt).width + 14);
    drawRoundedPill(ctx, cx - bw / 2, cy + 63, bw, 16, 8, isDark ? "#0f172a" : "#ffffff", stColor);
    ctx.fillStyle = stColor;
    ctx.fillText(badgeTxt, cx, cy + 74);

    // Floating Speech Bubble when WORKING / SUCCESS / WARNING / ALERT
    if (isWorking || st === "ALERT" || st === "WARNING" || st === "SUCCESS") {
      const bubbleTxt = (ag.symbol ? `${ag.symbol}: ` : "") + String(ag.task || "");
      const clipped = bubbleTxt.length > 26 ? `${bubbleTxt.slice(0, 25)}…` : bubbleTxt;
      ctx.font = "bold 10px -apple-system, sans-serif";
      const tw = Math.min(182, Math.max(76, ctx.measureText(clipped).width + 14));
      const bx = Math.max(24, Math.min(W - tw - 24, cx - tw / 2));
      const by = cy - 72;
      drawRoundedPill(ctx, bx, by, tw, 20, 6, isDark ? "#0f172a" : "#ffffff", stColor);
      ctx.fillStyle = isDark ? "#f8fafc" : "#0f172a";
      ctx.fillText(clipped, bx + tw / 2, by + 13);
    }

    ctx.textAlign = "left";
  });

  // 4. Animate Glowing Data Packets along cables
  for (let i = officeState.packets.length - 1; i >= 0; i--) {
    const p = officeState.packets[i];
    p.progress += p.speed;
    if (p.progress >= 1) {
      officeState.packets.splice(i, 1);
      continue;
    }
    const px = p.fromX + (p.toX - p.fromX) * p.progress;
    const py = p.fromY + (p.toY - p.fromY) * p.progress;
    ctx.save();
    ctx.fillStyle = p.color;
    ctx.shadowColor = p.color;
    ctx.shadowBlur = 10;
    ctx.beginPath();
    ctx.arc(px, py, 5.5, 0, Math.PI * 2);
    ctx.fill();
    if (p.label) {
      ctx.shadowBlur = 0;
      ctx.font = "bold 9.5px ui-monospace, monospace";
      ctx.textAlign = "center";
      ctx.fillStyle = "#f8fafc";
      ctx.fillText(p.label, px, py - 9);
    }
    ctx.restore();
  }
}

const REDUCED_MOTION = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches || false;

function animationLoop(ts) {
  officeState.rafId = requestAnimationFrame(animationLoop);
  if (document.hidden || !officeState.canvasVisible) return;
  // Cap ~24 FPS (atau ~8 FPS bila pengguna memilih reduced motion) supaya CPU & baterai browser tetap ringan
  const frameMs = REDUCED_MOTION ? 125 : 42;
  if (ts - officeState.lastRenderMs < frameMs) return;
  officeState.lastRenderMs = ts;
  officeState.frameTick += 1;
  drawOfficeCanvas(ts);
}

/* ==================== INTERACTIVE DEMO SIMULATION ==================== */

async function runDemoSimulation() {
  if (officeState.demoRunning) return;
  officeState.demoRunning = true;
  officeState.snapshotQueued = false;
  const btn = document.getElementById("btnOfficeDemo");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Simulasi Berjalan...";
  }
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const simEmit = (id, state, task, sym = "", handoffTo = null, handoffLabel = "") => {
    const deskMeta = getDeskById(id);
    const prev = officeState.agents.get(id) || { id, name: deskMeta?.name || id, role: deskMeta?.role || "" };
    const updated = { ...prev, name: prev.name || deskMeta?.name || id, state, task, symbol: sym, updated_at: new Date().toISOString() };
    officeState.agents.set(id, updated);
    if (handoffTo) spawnPacket(id, handoffTo, handoffLabel || sym, state);
    officeState.demoEvents.unshift({
      at: updated.updated_at,
      agent_id: id,
      agent_name: updated.name,
      state,
      task: `[DEMO] ${task}`,
      symbol: sym,
      detail: "Simulasi visual lokal (tidak mengubah data trading)",
      is_demo: true,
    });
    if (officeState.demoEvents.length > 40) officeState.demoEvents.length = 40;
    renderAgentCards();
    renderLogs();
  };

  try {
    simEmit("btc_radar", "WORKING", "Cek struktur BTC 15m/1H", "BTC_USDT");
    await wait(900);
    simEmit("btc_radar", "IDLE", "BTC Stabil (Ranging)", "BTC_USDT");
    simEmit("event_radar", "WARNING", "Price Burst +1.8% & OI Spike", "SOL_USDT", "autopilot", "Anomali");
    await wait(1200);
    simEmit("autopilot", "WORKING", "Stage-2 Triage & Route Strategi", "SOL_USDT", "analyzer", "Breakout");
    await wait(1300);
    simEmit("autopilot", "IDLE", "Standby — menunggu jadwal scan");
    simEmit("analyzer", "WORKING", "Analisa Chart & RR 2.4x", "SOL_USDT");
    await wait(1400);
    const tgOn = Boolean(officeState.system?.telegram_enabled);
    const tgSetupOn = tgOn && Boolean(officeState.system?.telegram_notify_new_setup);

    simEmit("analyzer", "SUCCESS", "Setup A-Grade VALID!", "SOL_USDT", "entry_agent", "Setup LONG");
    if (tgSetupOn) {
      spawnPacket("analyzer", "telegram_bot", "Notif Setup", "SUCCESS");
      simEmit("telegram_bot", "SUCCESS", "Notif Setup Baru SOL_USDT", "SOL_USDT");
    }
    await wait(1100);
    simEmit("analyzer", "IDLE", "Standby — menunggu kandidat");
    const activeMode = String(officeState.system?.automation_mode || "PAPER").toUpperCase();
    const isSemiDemo = activeMode === "SEMI_AUTO" || activeMode === "SEMI_AUTO_LIVE";
    const isLiveLockedDemo = (activeMode === "LIVE" || activeMode === "SEMI_AUTO_LIVE") && Boolean(officeState.system?.phase6_live_locked);

    simEmit("entry_agent", "WORKING", "Cek Portfolio, Makro & Size", "SOL_USDT");
    await wait(1200);
    simEmit("entry_agent", "SUCCESS", "APPROVE LIMIT (85%)", "SOL_USDT", "risk_broker", "OPEN LONG");
    await wait(1100);
    if (isLiveLockedDemo) {
      simEmit("risk_broker", "LOCKED", `${activeMode} — Phase 6 Terkunci`, "SOL_USDT");
      await wait(1200);
    } else if (isSemiDemo) {
      if (tgOn) {
        simEmit("risk_broker", "WARNING", "Risk PASS → Antre Semi-Auto", "SOL_USDT", "telegram_bot", "Approval");
        await wait(1100);
        simEmit("telegram_bot", "SUCCESS", "User klik Approve Market!", "SOL_USDT", "risk_broker", "Market Fill");
        await wait(1100);
      } else {
        simEmit("risk_broker", "WARNING", "Antre Approval di Web (/automation)", "SOL_USDT");
        await wait(1200);
      }
      simEmit("risk_broker", "SUCCESS", "Paper Order OPEN terisi!", "SOL_USDT");
      await wait(1000);
    } else {
      simEmit("risk_broker", "SUCCESS", "Risk PASS → Auto Paper OPEN!", "SOL_USDT", "position_manager_routine", "Pantau");
      await wait(1100);
    }
    simEmit("position_manager_routine", "WORKING", "15m Candle +52% → BEP", "SOL_USDT", "risk_broker", "MOVE_SL");
    await wait(1200);
    simEmit("position_manager_routine", "SUCCESS", "Trailing SL aktif!", "SOL_USDT");
    await wait(1000);
    simEmit("btc_radar", "ALERT", "BTC Reversal DOWN (-1.8%)", "BTC_USDT", "position_manager_critical", "BTC_SHOCK");
    await wait(1100);
    simEmit("position_manager_critical", "WORKING", "Pantau intens (anti-panik)", "SOL_USDT");
    await wait(1200);
    simEmit("position_manager_critical", "SUCCESS", "Ketatkan SL profit-lock!", "SOL_USDT", "risk_broker", "MOVE_SL");
    await wait(1200);
  } finally {
    officeState.demoRunning = false;
    officeState.snapshotQueued = false;
    if (btn) {
      btn.disabled = false;
      btn.textContent = "▶ Demo Simulasi";
    }
    // Kembalikan papan ke status asli; log demo tetap terlihat (ditandai garis putus-putus).
    fetchLiveSnapshot({ force: true }).catch(() => {});
  }
}

/* ==================== INIT ==================== */

document.addEventListener("DOMContentLoaded", async () => {
  applyTheme(localStorage.getItem(THEME_STORAGE_KEY) || "dark");

  document.getElementById("btnOfficeTheme")?.addEventListener("click", () => {
    const curr = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(curr === "dark" ? "light" : "dark");
  });
  document.getElementById("btnOfficeRefresh")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const origHtml = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `<span class="office-spinner"></span>Memuat...`;
    try {
      await fetchLiveSnapshot();
    } catch (_) {
    } finally {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  });
  document.getElementById("btnOfficeDemo")?.addEventListener("click", runDemoSimulation);
  document.getElementById("btnClearLog")?.addEventListener("click", () => {
    officeState.clearedSeq = officeState.events.reduce((m, e) => Math.max(m, Number(e.seq) || 0), officeState.clearedSeq);
    officeState.events = [];
    officeState.demoEvents = [];
    renderLogs();
  });
  document.getElementById("officeLogFilter")?.addEventListener("change", (e) => {
    officeState.selectedAgentId = e.target.value || "ALL";
    renderAgentCards();
    renderLogs();
  });

  // Canvas click selects an agent desk to filter logs
  document.getElementById("officeCanvas")?.addEventListener("click", (e) => {
    const canvas = e.currentTarget;
    const rect = canvas.getBoundingClientRect();
    const scaleX = CANVAS_W / rect.width;
    const scaleY = CANVAS_H / rect.height;
    const mx = (e.clientX - rect.left) * scaleX;
    const my = (e.clientY - rect.top) * scaleY;
    for (const d of DESK_LAYOUT) {
      if (Math.abs(mx - d.x) <= 84 && Math.abs(my - d.y) <= 68) {
        selectAgent(d.id);
        return;
      }
    }
  });

  // Satu listener (event delegation) untuk semua kartu agen: tidak perlu memasang ulang listener tiap render.
  const grid = document.getElementById("officeAgentsGrid");
  grid?.addEventListener("click", (e) => {
    const card = e.target.closest("[data-agent-card]");
    if (card) selectAgent(card.getAttribute("data-agent-card"));
  });
  grid?.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const card = e.target.closest("[data-agent-card]");
    if (!card) return;
    e.preventDefault();
    selectAgent(card.getAttribute("data-agent-card"));
  });

  // Hentikan render canvas saat tidak terlihat di layar (scroll ke bawah) supaya CPU browser tetap ringan.
  const canvasEl = document.getElementById("officeCanvas");
  if (canvasEl && "IntersectionObserver" in window) {
    new IntersectionObserver((entries) => {
      officeState.canvasVisible = entries.some((en) => en.isIntersecting);
    }).observe(canvasEl);
  }

  await fetchLiveSnapshot().catch(() => {});
  connectWebSocket();

  // Refresh local countdown text in cards once per second (zero server calls!)
  setInterval(() => {
    if (!document.hidden && !officeState.demoRunning) {
      updateCardCountdowns();
    }
  }, 1000);

  // Light snapshot sync every 45s as safety net for DB counts
  setInterval(() => {
    if (!document.hidden && !officeState.demoRunning) {
      fetchLiveSnapshot().catch(() => {});
    }
  }, 45000);
  // Tab kembali aktif setelah lama tersembunyi: sinkron sekali (bukan polling tambahan).
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) fetchLiveSnapshot().catch(() => {});
  });

  officeState.rafId = requestAnimationFrame(animationLoop);
});
