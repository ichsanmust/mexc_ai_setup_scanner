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
  view: "pipeline", // "pipeline" | "office"
  pipeSig: "",
  pipeWireRaf: 0,
};

const VIEW_STORAGE_KEY = "mexc_live_view";
const PIPE_LANES = {
  scanner: ["btc_radar", "event_radar", "autopilot", "analyzer"],
  automation: ["entry_agent", "risk_broker", "position_manager_routine", "position_manager_critical", "telegram_bot"],
};
const SVG_NS = "http://www.w3.org/2000/svg";
const RING_LEN = 94.25; // 2 * PI * r(15)

const ISO_SCRIPT_SRC = "/static/live_office_iso.js?v=20261213-iso13";
let isoLoadPromise = null;
const L3D_MODULE_SRC = "/static/live_office_3d.js?v=20261213-3d17";
let live3d = null;
let live3dPromise = null;
const LIVE_VIEWS = ["pipeline", "office", "office3d"];
const L3D_QUALITY_KEY = "mexc_live3d_quality";

function is3dFullscreen() {
  const host = document.getElementById("office3dHost");
  const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
  return Boolean(host && (fsEl === host || host.classList.contains("is-pseudo-fs")));
}

function sync3dFullscreenButton() {
  const btn = document.getElementById("btn3dFullscreen");
  if (!btn) return;
  const on = is3dFullscreen();
  btn.setAttribute("aria-pressed", String(on));
  btn.setAttribute("aria-label", on ? "Keluar layar penuh" : "Layar penuh");
  btn.title = on ? "Keluar layar penuh (Esc)" : "Layar penuh (F) · Esc untuk keluar";
  btn.querySelector("use")?.setAttribute("href", on ? "#i-shrink" : "#i-expand");
}

// Fullscreen API bila tersedia; jika tidak (iPhone Safari), kanvas dibentangkan menutupi layar lewat CSS.
async function toggle3dFullscreen(force) {
  const host = document.getElementById("office3dHost");
  if (!host) return;
  const want = typeof force === "boolean" ? force : !is3dFullscreen();
  const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
  if (want) {
    const req = host.requestFullscreen || host.webkitRequestFullscreen;
    let ok = false;
    if (req) {
      try {
        // Beberapa browser tertanam tidak pernah menyelesaikan permintaan ini; batasi 800 ms lalu pakai fallback.
        const res = req.call(host);
        await Promise.race([Promise.resolve(res), new Promise((r) => setTimeout(r, 800))]);
        ok = (document.fullscreenElement || document.webkitFullscreenElement) === host;
      } catch (_) {
        ok = false;
      }
    }
    if (!ok) {
      host.classList.add("is-pseudo-fs");
      document.documentElement.classList.add("l3d-noscroll");
    }
  } else {
    if (fsEl) {
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      try {
        await exit?.call(document);
      } catch (_) {
        /* sudah keluar */
      }
    }
    host.classList.remove("is-pseudo-fs");
    document.documentElement.classList.remove("l3d-noscroll");
  }
  sync3dFullscreenButton();
  live3d?.refresh();
}

function render3dQualityButton(q, auto) {
  const btn = document.getElementById("btn3dQuality");
  if (btn) {
    btn.textContent = q === "eco" ? "Kualitas: Hemat" : "Kualitas: Tinggi";
    btn.title = q === "eco"
      ? "Hemat: tanpa bayangan, resolusi 1×, FPS lebih rendah. Klik untuk kualitas Tinggi."
      : "Tinggi: bayangan lembut & animasi 60 FPS saat bergerak. Klik untuk mode Hemat (laptop lebih adem).";
  }
  const note = document.getElementById("office3dNote");
  if (note) {
    note.textContent = auto ? "Kualitas diturunkan otomatis ke Hemat karena laptop terasa berat. Klik \"Kualitas\" untuk kembali ke Tinggi." : "";
    note.hidden = !auto;
  }
}

// Kantor 3D (Three.js) dimuat lazy lewat dynamic import: library 3D hanya diunduh saat tab ini dibuka.
function ensure3DLoaded() {
  if (live3d) return Promise.resolve(live3d);
  if (live3dPromise) return live3dPromise;
  const loading = document.getElementById("office3dLoading");
  live3dPromise = import(L3D_MODULE_SRC)
    .then((mod) => {
      live3d = mod.mount(document.getElementById("office3dHost"), {
        getAgent: (id) => agentForDesk(getDeskById(id) || { id, name: id }),
        getAgentName: getDynamicAgentName,
        stateColors: STATE_COLORS,
        fmtCountdown,
        onSelect: selectAgent,
        getSelected: () => officeState.selectedAgentId,
        getSystem: () => officeState.system,
        desks: DESK_LAYOUT,
        quality: localStorage.getItem(L3D_QUALITY_KEY) || "",
        onQualityChange: (q, auto) => {
          localStorage.setItem(L3D_QUALITY_KEY, q);
          render3dQualityButton(q, auto);
        },
      });
      render3dQualityButton(live3d.getQuality(), false);
      if (loading) loading.remove();
      live3d.setActive(officeState.view === "office3d");
      return live3d;
    })
    .catch((err) => {
      live3dPromise = null;
      if (loading) {
        loading.classList.add("is-error");
        loading.textContent = `Kantor 3D gagal dimuat (${err?.message || "error"}). Coba Refresh, atau pakai tampilan Kantor.`;
      }
      throw err;
    });
  return live3dPromise;
}

// Renderer Kantor isometrik dimuat lazy: hanya diunduh saat tab Kantor dibuka pertama kali.
function ensureIsoLoaded() {
  if (window.LiveIso) return Promise.resolve(window.LiveIso);
  if (isoLoadPromise) return isoLoadPromise;
  isoLoadPromise = new Promise((resolve, reject) => {
    const sc = document.createElement("script");
    sc.src = ISO_SCRIPT_SRC;
    sc.async = true;
    sc.onload = () => resolve(window.LiveIso);
    sc.onerror = () => {
      isoLoadPromise = null;
      reject(new Error("Gagal memuat tampilan Kantor"));
    };
    document.head.appendChild(sc);
  });
  return isoLoadPromise;
}

function getToken() {
  return localStorage.getItem(AUTH_TOKEN_KEY) || "";
}

function esc(val) {
  return String(val ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const DEMO_BTN_HTML = `<svg class="ui-icon" aria-hidden="true"><use href="#i-play"/></svg>Demo`;

function applyTheme(theme) {
  const isDark = theme !== "light";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  localStorage.setItem(THEME_STORAGE_KEY, isDark ? "dark" : "light");
  if (typeof live3d !== "undefined") live3d?.refresh();
  const btn = document.getElementById("btnOfficeTheme");
  if (btn) {
    btn.innerHTML = `<svg class="ui-icon" aria-hidden="true"><use href="#i-${isDark ? "sun" : "moon"}"/></svg>`;
    btn.setAttribute("aria-label", isDark ? "Ganti ke tema terang" : "Ganti ke tema gelap");
    btn.title = btn.getAttribute("aria-label");
  }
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
    }).replace(/\./g, ":"); // id-ID memakai titik (11.21.11); samakan dengan countdown 0:40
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
  // Format jam digital (0:40, 12:20, 1:05:00) supaya "d" (detik) tidak terbaca "hari".
  const h = Math.floor(diffSec / 3600);
  const m = Math.floor((diffSec % 3600) / 60);
  const s = String(diffSec % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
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
  lines.push("• Router AI ikut memakai Mean Reversion Scalp");
  return lines.join("\n");
}

function getDeskById(id) {
  return DESK_LAYOUT.find((d) => d.id === id) || null;
}

function spawnPacket(fromId, toId, label, state, symbol = "") {
  if (officeState.view === "pipeline") pipeSpawnPacket(fromId, toId, label, state);
  else if (officeState.view === "office3d") live3d?.handoff(fromId, toId, label, state, symbol);
  else window.LiveIso?.handoff(fromId, toId, label, state, symbol);
}

function setWsStatus(kind, text) {
  const el = document.getElementById("officeWsPill");
  if (!el) return;
  el.className = `ui-chip is-${kind}`;
  el.innerHTML = `<span class="dot"></span>${esc(text)}`;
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
  setWsStatus("err", "Sesi login habis");
  // Kembali ke layar login Scanner, lalu ke /live lagi setelah login.
  location.replace("/?next=" + encodeURIComponent(location.pathname));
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
          spawnPacket(payload.handoff.from, payload.handoff.to, payload.handoff.label || payload.handoff.symbol, payload.handoff.state, payload.handoff.symbol);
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
      venueEl.className = "ui-chip";
      venueEl.textContent = mode !== "OFF" ? "Automation OFF (belum dicentang)" : "Automation OFF";
    } else if (isLive && sys.phase6_live_locked) {
      venueEl.className = "ui-chip is-lock";
      venueEl.textContent = modeLabel;
    } else if (isLive) {
      venueEl.className = "ui-chip is-err";
      venueEl.textContent = modeLabel;
    } else if (mode === "SEMI_AUTO") {
      venueEl.className = "ui-chip is-info";
      venueEl.textContent = modeLabel;
    } else if (mode === "PAPER") {
      venueEl.className = "ui-chip is-ok";
      venueEl.textContent = modeLabel;
    } else {
      venueEl.className = "ui-chip";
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
      ? "Kill switch aktif"
      : isSemiAuto
        ? `Pending approval: ${Number(sys.pending_approvals_count || 0)}`
        : `Venue: ${isLive ? "MEXC LIVE (terkunci)" : "Paper"}`,
  );
  setTxt("kpiPositions", `${sys.open_positions_count || 0} aktif`);
  setTxt("kpiPositionsSub", `${sys.pending_orders_count || 0} order LIMIT pending`);
  const btcAg = officeState.agents.get("btc_radar") || {};
  const btcAlert = String(btcAg.state || "").toUpperCase() === "ALERT";
  setTxt("kpiBtc", btcAlert ? `${btcAg.task || "BTC Reversal"}` : btcAg.meta?.guard_enabled === false ? "Radar OFF" : "Normal");
  setTxt("kpiBtcSub", btcAlert ? "Position Manager memicu BTC_SHOCK" : "Tidak ada reversal aktif");
  const autoEl = document.getElementById("sumAutoMode");
  if (autoEl) autoEl.textContent = `Mode AI: ${modeLabel}`;
  const openEl = document.getElementById("sumOpenPos");
  if (openEl) openEl.textContent = `Posisi Aktif: ${sys.open_positions_count || 0} (Pending: ${sys.pending_orders_count || 0})`;
  const appEl = document.getElementById("sumPendingApp");
  if (appEl) {
    const pendCount = Number(sys.pending_approvals_count || 0);
    appEl.style.display = isSemiAuto || pendCount > 0 ? "" : "none";
    appEl.textContent = `${pendCount} menunggu approval`;
  }
  const tgEl = document.getElementById("sumTelegram");
  if (tgEl) {
    const tgOn = Boolean(sys.telegram_enabled);
    if (!tgOn) {
      tgEl.className = "ui-chip";
      tgEl.textContent = isSemiAuto ? "Telegram OFF · approval di web" : "Telegram OFF";
    } else {
      const flags = [];
      if (sys.telegram_notify_new_setup) flags.push("Setup");
      if (sys.telegram_notify_entry_hit) flags.push("Entry");
      if (sys.telegram_notify_tp50_bep) flags.push("BEP");
      if (sys.telegram_notify_tp_sl) flags.push("TP/SL");
      if (isSemiAuto) flags.push("Semi-Auto");
      tgEl.className = "ui-chip is-info";
      tgEl.textContent = `Telegram ON · ${flags.length ? flags.join(", ") : "command saja"}`;
    }
  }
  const ksEl = document.getElementById("sumKillSwitch");
  if (ksEl) ksEl.style.display = sys.kill_switch_active ? "" : "none";
  renderPipeLaneTitles();
}

function statePillClass(st) {
  if (st === "WORKING") return "is-info";
  if (st === "SUCCESS") return "is-ok";
  if (st === "WARNING") return "is-warn";
  if (st === "ALERT") return "is-err";
  if (st === "LOCKED") return "is-lock";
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
            <span class="ui-chip ${statePillClass(st)}">${esc(st)}</span>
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
  renderPipeline();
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
  updatePipelineTicks();
}

/* ==================== FLOW PIPELINE VIEW (DOM + SVG, tanpa loop animasi) ==================== */

function laneOf(id) {
  return PIPE_LANES.scanner.includes(id) ? "scanner" : "automation";
}

function pipeStatusText(ag) {
  const st = String(ag.state || "IDLE").toUpperCase();
  const sym = ag.symbol ? `${ag.symbol} · ` : "";
  if (["WORKING", "SUCCESS", "WARNING", "ALERT"].includes(st)) return `${sym}${ag.task || st}`;
  if (st === "OFF" || st === "LOCKED") return ag.task || st;
  const cd = fmtCountdown(ag.next_run_at);
  if (cd) return cd === "sebentar lagi" ? "Sebentar lagi" : `${cd} lagi`;
  return ag.task || "Standby";
}

function renderPipeLaneTitles() {
  const sys = officeState.system || {};
  const scanEl = document.getElementById("pipeLaneScanner");
  if (scanEl) {
    const quiet = sys.quiet_market_mode_enabled
      ? ` <span class="ui-chip is-quiet" title="${esc(quietTooltip(sys))}">🌙 Mode Market Sepi</span>`
      : "";
    scanEl.innerHTML = `<strong>Scanner &amp; Radar</strong><span>${esc(getScanModeLabel(sys))}</span>${quiet}`;
  }
  const autoEl = document.getElementById("pipeLaneAutomation");
  if (autoEl) {
    const mode = String(sys.automation_mode || "OFF").toUpperCase();
    const on = Boolean(sys.automation_enabled) && mode !== "OFF";
    const label = on ? getAutomationModeLabel(mode, { locked: Boolean(sys.phase6_live_locked) }) : "OFF";
    autoEl.innerHTML = `<strong>AI Automation &amp; Eksekusi</strong><span>${esc(label)}</span>`;
  }
}

function renderPipeline() {
  if (officeState.view !== "pipeline") return;
  const sig = JSON.stringify([
    officeState.selectedAgentId,
    DESK_LAYOUT.map((d) => {
      const ag = agentForDesk(d);
      return [ag.name, ag.state, ag.task, ag.symbol, ag.next_run_at ? 1 : 0];
    }),
    officeState.system?.telegram_enabled,
    officeState.system?.telegram_notify_new_setup,
  ]);
  if (sig !== officeState.pipeSig) {
    officeState.pipeSig = sig;
    const nodeHtml = (id) => {
      const desk = getDeskById(id);
      const ag = agentForDesk(desk);
      const st = String(ag.state || "IDLE").toUpperCase();
      const sel = officeState.selectedAgentId === id ? " is-selected" : "";
      return `
        <div class="pipe-node st-${st.toLowerCase()}${sel}" data-pipe-node="${esc(id)}" style="--accent:${desk.accent};"
             role="button" tabindex="0" aria-pressed="${officeState.selectedAgentId === id}" title="${esc(`${ag.name} — ${st}${ag.detail ? `: ${ag.detail}` : ""}`)}">
          <div class="pipe-ring-box">
            <svg class="pipe-ring" viewBox="0 0 36 36"><circle class="trk" cx="18" cy="18" r="15"/><circle class="arc" cx="18" cy="18" r="15"/></svg>
            <span class="pipe-ring-icon">${esc(desk.icon)}</span>
          </div>
          <div class="pipe-txt">
            <div class="pipe-name">${esc(ag.name)}</div>
            <div class="pipe-status" data-pipe-status></div>
          </div>
          <span class="pipe-dot" aria-hidden="true"></span>
        </div>`;
    };
    const rowS = document.getElementById("pipeRowScanner");
    const rowA = document.getElementById("pipeRowAutomation");
    if (rowS) rowS.innerHTML = PIPE_LANES.scanner.map(nodeHtml).join("");
    if (rowA) rowA.innerHTML = PIPE_LANES.automation.map(nodeHtml).join("");
    schedulePipeWires();
  }
  updatePipelineTicks();
}

// Diperbarui tiap detik: teks status + cincin countdown (hanya atribut, tidak membangun ulang DOM).
function updatePipelineTicks() {
  if (officeState.view !== "pipeline") return;
  document.querySelectorAll("[data-pipe-node]").forEach((node) => {
    const id = node.getAttribute("data-pipe-node");
    const ag = agentForDesk(getDeskById(id));
    const statusEl = node.querySelector("[data-pipe-status]");
    const txt = pipeStatusText(ag);
    if (statusEl && statusEl.textContent !== txt) statusEl.textContent = txt;
    const arc = node.querySelector(".arc");
    if (arc) {
      const pct = countdownProgress(id, ag.next_run_at);
      arc.style.strokeDashoffset = String(pct === null ? RING_LEN : RING_LEN * (1 - pct / 100));
    }
  });
}

function schedulePipeWires() {
  if (officeState.pipeWireRaf) cancelAnimationFrame(officeState.pipeWireRaf);
  officeState.pipeWireRaf = requestAnimationFrame(() => {
    officeState.pipeWireRaf = 0;
    drawPipeWires();
  });
}

function pipeRect(id, base) {
  const el = document.querySelector(`[data-pipe-node="${id}"]`);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return { l: r.left - base.left, r: r.right - base.left, t: r.top - base.top, b: r.bottom - base.top, cx: r.left - base.left + r.width / 2, cy: r.top - base.top + r.height / 2 };
}

// Rute kabel: tetangga satu jalur = garis lurus; lompat node di jalur sama = lengkung di bawah baris;
// antar jalur = kurva S lewat celah antar jalur. Hanya dihitung ulang saat layout/status berubah.
function pipeRoute(a, b, base) {
  const A = pipeRect(a, base);
  const B = pipeRect(b, base);
  if (!A || !B) return "";
  if (laneOf(a) === laneOf(b)) {
    const lane = PIPE_LANES[laneOf(a)];
    const gap = Math.abs(lane.indexOf(a) - lane.indexOf(b));
    if (gap === 1) {
      const [L, R] = A.cx < B.cx ? [A, B] : [B, A];
      const d = `M${L.r} ${L.cy} L${R.l} ${R.cy}`;
      return A.cx < B.cx ? d : `M${R.l} ${R.cy} L${L.r} ${L.cy}`;
    }
    const depth = 8 + gap * 4;
    return `M${A.cx} ${A.b} C${A.cx} ${A.b + depth}, ${B.cx} ${B.b + depth}, ${B.cx} ${B.b}`;
  }
  const midY = (A.b + B.t) / 2;
  return `M${A.cx} ${A.b} C${A.cx} ${midY + 6}, ${B.cx} ${midY - 6}, ${B.cx} ${B.t}`;
}

function drawPipeWires() {
  const svg = document.getElementById("pipeWires");
  const wrap = document.getElementById("officePipeline");
  if (!svg || !wrap || officeState.view !== "pipeline") return;
  const base = wrap.getBoundingClientRect();
  svg.setAttribute("viewBox", `0 0 ${Math.round(base.width)} ${Math.round(base.height)}`);
  const sys = officeState.system || {};
  const tgSetupOn = Boolean(sys.telegram_enabled && sys.telegram_notify_new_setup);
  const isOff = (id) => ["OFF"].includes(String(agentForDesk(getDeskById(id)).state || "").toUpperCase());
  svg.innerHTML = "";
  CABLE_LINKS.forEach(([a, b]) => {
    const d = pipeRoute(a, b, base);
    if (!d) return;
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", d);
    path.setAttribute("id", `pw-${a}-${b}`);
    const cls = ["pipe-wire"];
    if (a === "btc_radar" && b === "position_manager_critical") cls.push("is-btc");
    if ((a === "analyzer" && b === "telegram_bot" && !tgSetupOn) || isOff(a) || isOff(b)) cls.push("is-dim");
    path.setAttribute("class", cls.join(" "));
    svg.appendChild(path);
  });
}

function flashPipeNode(id) {
  const node = document.querySelector(`[data-pipe-node="${id}"]`);
  if (!node) return;
  node.classList.add("is-receiving");
  setTimeout(() => node.classList.remove("is-receiving"), 1300);
}

// Titik handoff: animasi SVG native (animateMotion) di sepanjang kabel, hanya saat ada event nyata.
function pipeSpawnPacket(fromId, toId, label, state) {
  const svg = document.getElementById("pipeWires");
  const color = STATE_COLORS[String(state || "").toUpperCase()] || "#38bdf8";
  const wiresHidden = !svg || getComputedStyle(svg).display === "none";
  if (wiresHidden || REDUCED_MOTION) {
    flashPipeNode(toId);
    return;
  }
  let path = document.getElementById(`pw-${fromId}-${toId}`);
  let reverse = false;
  let temp = null;
  if (!path) {
    path = document.getElementById(`pw-${toId}-${fromId}`);
    reverse = Boolean(path);
  }
  if (!path) {
    const wrap = document.getElementById("officePipeline");
    const d = wrap ? pipeRoute(fromId, toId, wrap.getBoundingClientRect()) : "";
    if (!d) return;
    temp = document.createElementNS(SVG_NS, "path");
    temp.setAttribute("d", d);
    temp.setAttribute("id", `pw-tmp-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`);
    temp.setAttribute("class", "pipe-wire");
    svg.appendChild(temp);
    path = temp;
  }
  path.classList.add("is-hot");
  path.style.setProperty("--hot", color);
  const g = document.createElementNS(SVG_NS, "g");
  g.setAttribute("class", "pipe-packet");
  const dot = document.createElementNS(SVG_NS, "circle");
  dot.setAttribute("r", "5");
  dot.setAttribute("fill", color);
  g.appendChild(dot);
  const txt = String(label || "").slice(0, 18);
  if (txt) {
    const t = document.createElementNS(SVG_NS, "text");
    t.setAttribute("y", "-9");
    t.setAttribute("text-anchor", "middle");
    t.textContent = txt;
    g.appendChild(t);
  }
  const anim = document.createElementNS(SVG_NS, "animateMotion");
  anim.setAttribute("dur", "1.6s");
  anim.setAttribute("begin", "indefinite");
  anim.setAttribute("fill", "freeze");
  if (reverse) {
    anim.setAttribute("keyPoints", "1;0");
    anim.setAttribute("keyTimes", "0;1");
    anim.setAttribute("calcMode", "linear");
  }
  const mp = document.createElementNS(SVG_NS, "mpath");
  mp.setAttribute("href", `#${path.id}`);
  anim.appendChild(mp);
  g.appendChild(anim);
  svg.appendChild(g);
  try { anim.beginElement(); } catch (_) {}
  setTimeout(() => flashPipeNode(toId), 1450);
  setTimeout(() => {
    g.remove();
    if (temp) temp.remove();
    else path.classList.remove("is-hot");
  }, 1750);
}

function setView(view) {
  const v = LIVE_VIEWS.includes(view) ? view : "pipeline";
  officeState.view = v;
  if (v !== "office3d" && is3dFullscreen()) toggle3dFullscreen(false);
  localStorage.setItem(VIEW_STORAGE_KEY, v);
  document.querySelectorAll(".office-view-toggle [data-view]").forEach((b) => {
    b.setAttribute("aria-selected", String(b.getAttribute("data-view") === v));
  });
  const pipe = document.getElementById("officePipeline");
  const canvasWrap = document.getElementById("officeCanvasWrap");
  if (pipe) pipe.style.display = v === "pipeline" ? "" : "none";
  if (canvasWrap) canvasWrap.style.display = v === "office" ? "" : "none";
  const wrap3d = document.getElementById("office3dWrap");
  if (wrap3d) wrap3d.style.display = v === "office3d" ? "" : "none";
  live3d?.setActive(v === "office3d");
  if (v === "office3d") ensure3DLoaded().catch(() => {});
  if (v === "office") {
    // Di layar sempit kantor lebih lebar dari layar: mulai dari tengah, sekali saja per kunjungan.
    requestAnimationFrame(() => {
      const sc = document.getElementById("officeCanvasScroll");
      if (sc && !sc.dataset.centered && sc.scrollWidth > sc.clientWidth) {
        sc.scrollLeft = (sc.scrollWidth - sc.clientWidth) / 2;
        sc.dataset.centered = "1";
      }
    });
  }
  const title = document.getElementById("stageTitle");
  if (title) title.textContent = v === "pipeline" ? "Flow Pipeline" : v === "office3d" ? "Kantor AI 3D" : "Kantor AI";
  if (v === "office") {
    ensureIsoLoaded().catch(() => {
      const t = document.getElementById("stageTitle");
      if (t) t.textContent = "Kantor AI gagal dimuat — coba Refresh";
    });
  }
  if (v === "pipeline") {
    officeState.pipeSig = "";
    renderPipeLaneTitles();
    renderPipeline();
  }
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
  sel.innerHTML = `<option value="ALL">Semua agen (${DESK_LAYOUT.length})</option>`;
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
    box.innerHTML = `<div class="office-log-empty">Belum ada aktivitas tercatat${filter !== "ALL" ? " untuk agen ini" : ""}. Tekan <strong>Demo</strong> untuk melihat simulasi alur kerja.</div>`;
    return;
  }
  box.innerHTML = rows.slice(0, 50).map((ev) => {
    const st = String(ev.state || "IDLE").toUpperCase();
    const color = STATE_COLORS[st] || "#94a3b8";
    const detailTxt = ev.detail ? ` <span class="office-log-detail">— ${esc(ev.detail)}</span>` : "";
    return `
      <div class="office-log-row${ev.is_demo ? " is-demo" : ""}" style="--row-color:${color};">
        <span class="office-log-time">${esc(fmtWibTime(ev.at))}</span>
        <span class="office-log-agent">${esc(getDynamicAgentName(ev.agent_id, ev.agent_name))}</span>
        <span class="office-log-state">${esc(st)}</span>
        <span class="office-log-text">${ev.symbol ? `<strong>${esc(ev.symbol)}</strong> ` : ""}${esc(ev.task)}${detailTxt}</span>
      </div>
    `;
  }).join("");
}

const REDUCED_MOTION = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches || false;

function animationLoop(ts) {
  officeState.rafId = requestAnimationFrame(animationLoop);
  if (document.hidden || !officeState.canvasVisible || officeState.view !== "office" || !window.LiveIso) return;
  // Kantor: ~12 FPS saat ada handoff berjalan, ~6 FPS saat tenang (cukup untuk lampu/jam/kedipan);
  // reduced motion: ~4 FPS. Pipeline tidak memakai loop ini sama sekali.
  const frameMs = REDUCED_MOTION ? 250 : window.LiveIso.hasMotion() ? 80 : 160;
  if (ts - officeState.lastRenderMs < frameMs) return;
  officeState.lastRenderMs = ts;
  officeState.frameTick += 1;
  const canvas = document.getElementById("officeCanvas");
  if (canvas) window.LiveIso.render(canvas);
}

/* ==================== INTERACTIVE DEMO SIMULATION ==================== */

async function runDemoSimulation() {
  if (officeState.demoRunning) return;
  officeState.demoRunning = true;
  officeState.snapshotQueued = false;
  const btn = document.getElementById("btnOfficeDemo");
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = `<span class="ui-spinner"></span>Simulasi berjalan…`;
  }
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const simEmit = (id, state, task, sym = "", handoffTo = null, handoffLabel = "") => {
    const deskMeta = getDeskById(id);
    const prev = officeState.agents.get(id) || { id, name: deskMeta?.name || id, role: deskMeta?.role || "" };
    const updated = { ...prev, name: prev.name || deskMeta?.name || id, state, task, symbol: sym, updated_at: new Date().toISOString() };
    officeState.agents.set(id, updated);
    if (handoffTo) spawnPacket(id, handoffTo, handoffLabel || sym, state, sym);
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
      btn.innerHTML = DEMO_BTN_HTML;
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
    btn.innerHTML = `<span class="ui-spinner"></span>`;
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
    if (!window.LiveIso) return;
    const mx = (e.clientX - rect.left) * (window.LiveIso.W / rect.width);
    const my = (e.clientY - rect.top) * (window.LiveIso.H / rect.height);
    const id = window.LiveIso.hitTest(mx, my);
    if (id) selectAgent(id);
  });

  // Kontrol kamera Kantor 3D
  document.getElementById("btn3dRotate")?.addEventListener("click", (e) => {
    const btn = e.currentTarget;
    const on = btn.getAttribute("aria-pressed") !== "true";
    const applied = live3d ? live3d.setAutoRotate(on) : false;
    btn.setAttribute("aria-pressed", String(applied));
  });
  document.getElementById("btn3dReset")?.addEventListener("click", () => live3d?.resetCamera());
  document.getElementById("btn3dQuality")?.addEventListener("click", () => {
    if (!live3d) return;
    const q = live3d.setQuality(live3d.getQuality() === "eco" ? "high" : "eco");
    localStorage.setItem(L3D_QUALITY_KEY, q);
    render3dQualityButton(q, false);
  });

  // Layar penuh Kantor 3D: tombol, tombol F, Esc untuk keluar.
  document.getElementById("btn3dFullscreen")?.addEventListener("click", () => toggle3dFullscreen());
  document.addEventListener("fullscreenchange", sync3dFullscreenButton);
  document.addEventListener("webkitfullscreenchange", sync3dFullscreenButton);
  document.addEventListener("keydown", (e) => {
    if (officeState.view !== "office3d" || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || e.target?.isContentEditable) return;
    if (e.key === "f" || e.key === "F") {
      e.preventDefault();
      toggle3dFullscreen();
    } else if (e.key === "Escape" && document.getElementById("office3dHost")?.classList.contains("is-pseudo-fs")) {
      toggle3dFullscreen(false);
    }
  });

  // Pemilih tampilan Pipeline / Kantor / Kantor 3D (diingat di browser)
  document.querySelectorAll(".office-view-toggle [data-view]").forEach((b) => {
    b.addEventListener("click", () => setView(b.getAttribute("data-view")));
  });
  const pipeWrap = document.getElementById("officePipeline");
  pipeWrap?.addEventListener("click", (e) => {
    const node = e.target.closest("[data-pipe-node]");
    if (node) selectAgent(node.getAttribute("data-pipe-node"));
  });
  pipeWrap?.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const node = e.target.closest("[data-pipe-node]");
    if (!node) return;
    e.preventDefault();
    selectAgent(node.getAttribute("data-pipe-node"));
  });
  if (pipeWrap && "ResizeObserver" in window) new ResizeObserver(() => schedulePipeWires()).observe(pipeWrap);
  setView(localStorage.getItem(VIEW_STORAGE_KEY) || "pipeline");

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
