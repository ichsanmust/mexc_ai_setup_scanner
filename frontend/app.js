const API_BASE = "";
const JAKARTA_TZ = "Asia/Jakarta";

function parseBackendUtcDate(val) {
  if (!val) return null;
  if (val instanceof Date) return Number.isNaN(val.getTime()) ? null : val;
  if (typeof val === "number") {
    const d = new Date(val);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const raw = String(val).trim();
  if (!raw) return null;
  const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw);
  const d = new Date(hasTz ? raw : `${raw}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatJakartaDateTime(val, withSeconds = false) {
  const d = parseBackendUtcDate(val);
  if (!d) return "-";
  const opts = {
    timeZone: JAKARTA_TZ,
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  };
  if (withSeconds) opts.second = "2-digit";
  return `${d.toLocaleString("id-ID", opts).replace(/\./g, ":")} WIB`;
}

function formatJakartaTime(val = new Date(), withSeconds = true) {
  const d = parseBackendUtcDate(val);
  if (!d) return "-";
  const opts = {
    timeZone: JAKARTA_TZ,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  };
  if (withSeconds) opts.second = "2-digit";
  return `${d.toLocaleTimeString("en-GB", opts)} WIB`;
}

function formatJakartaShortTime(val) {
  const d = parseBackendUtcDate(val);
  if (!d) return "-";
  return `${d.toLocaleTimeString("en-GB", {
    timeZone: JAKARTA_TZ,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })} WIB`;
}

function formatRelativeTimeId(val) {
  const d = parseBackendUtcDate(val);
  if (!d) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (diffSec < 15) return "Baru saja";
  if (diffSec < 60) return `${diffSec} dtk lalu`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin} mnt lalu`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr} jam lalu`;
  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay} hr lalu`;
}

function formatChartJakartaTime(time) {
  if (typeof time !== "number" || !Number.isFinite(time)) return String(time || "");
  return formatJakartaDateTime(time * 1000, false);
}

function formatChartJakartaTickMark(time, tickMarkType) {
  if (typeof time !== "number" || !Number.isFinite(time)) return String(time || "");
  const d = new Date(time * 1000);
  if (tickMarkType === 0) {
    return d.toLocaleString("en-GB", { timeZone: JAKARTA_TZ, year: "numeric" });
  }
  if (tickMarkType === 1) {
    return d.toLocaleString("id-ID", { timeZone: JAKARTA_TZ, month: "short", year: "2-digit" });
  }
  if (tickMarkType === 2) {
    return d.toLocaleString("id-ID", { timeZone: JAKARTA_TZ, day: "2-digit", month: "short" });
  }
  if (tickMarkType === 4) {
    return d.toLocaleTimeString("en-GB", {
      timeZone: JAKARTA_TZ,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  }
  return d.toLocaleTimeString("en-GB", {
    timeZone: JAKARTA_TZ,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

const AUTH_TOKEN_KEY = "mexc_auth_token";
const AUTH_USER_KEY = "mexc_auth_username";
let _authResolveWaiter = null;

function getAuthToken() {
  try {
    return localStorage.getItem(AUTH_TOKEN_KEY) || "";
  } catch (_err) {
    return "";
  }
}

function setAuthSession(token, username) {
  try {
    localStorage.setItem(AUTH_TOKEN_KEY, token || "");
    if (username) localStorage.setItem(AUTH_USER_KEY, username);
  } catch (_err) {
    // ignore storage errors
  }
  const logoutBtn = document.getElementById("btn-logout");
  if (logoutBtn) {
    logoutBtn.title = username ? `Keluar dari akun (${username})` : "Keluar dari akun";
  }
  const menuUserEl = document.getElementById("topbar-menu-username");
  if (menuUserEl) {
    menuUserEl.textContent = username || "-";
  }
}

function clearAuthSession() {
  try {
    localStorage.removeItem(AUTH_TOKEN_KEY);
    localStorage.removeItem(AUTH_USER_KEY);
  } catch (_err) {
    // ignore storage errors
  }
  const menuUserEl = document.getElementById("topbar-menu-username");
  if (menuUserEl) {
    menuUserEl.textContent = "-";
  }
}

function showLoginOverlay(errorMsg = "") {
  const overlay = document.getElementById("auth-login-overlay");
  const errEl = document.getElementById("auth-login-error");
  if (errEl) {
    if (errorMsg) {
      errEl.textContent = errorMsg;
      errEl.classList.remove("hidden");
    } else {
      errEl.textContent = "";
      errEl.classList.add("hidden");
    }
  }
  if (overlay) {
    overlay.classList.remove("hidden");
    const userInput = document.getElementById("auth-username");
    if (userInput && !userInput.value) {
      setTimeout(() => userInput.focus(), 50);
    }
  }
}

function hideLoginOverlay() {
  const overlay = document.getElementById("auth-login-overlay");
  const errEl = document.getElementById("auth-login-error");
  if (overlay) overlay.classList.add("hidden");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
}

async function apiRequest(endpoint, options = {}) {
  const headers = { ...options.headers };
  if (options.body && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  const token = getAuthToken();
  if (token && !headers.Authorization) {
    headers.Authorization = `Bearer ${token}`;
  }

  const resp = await fetch(`${API_BASE}${endpoint}`, {
    ...options,
    headers,
    referrerPolicy: "no-referrer",
  });

  if (resp.status === 204) return null;
  const data = await resp.json().catch(() => ({}));
  if (resp.status === 401 && endpoint !== "/api/auth/login") {
    clearAuthSession();
    showLoginOverlay("Sesi login berakhir atau tidak valid. Silakan masuk kembali.");
    throw new Error(data.detail || "Unauthorized. Silakan login terlebih dahulu.");
  }
  if (!resp.ok) {
    let errorMsg = `HTTP ${resp.status}`;
    if (typeof data.detail === "string") {
      errorMsg = data.detail;
    } else if (Array.isArray(data.detail)) {
      errorMsg = data.detail
        .map((err) => `${err.loc ? err.loc.slice(1).join(".") : "field"}: ${err.msg}`)
        .join("; ");
    } else if (data.detail && typeof data.detail === "object") {
      errorMsg = data.detail.message || JSON.stringify(data.detail);
    } else if (data.message) {
      errorMsg = data.message;
    }
    throw new Error(errorMsg);
  }
  return data;
}

const state = {
  statusFilter: "ALL",
  setupsSort: "updated",
  knownSetupStatuses: {},
  justChangedSetups: {},
  hasLoadedSetupsOnce: false,
  selectedSetup: null,
  chartInterval: "Min15",
  drawMode: "normal",
  drawnPositions: [],
  setupBox: null,
  activePositionId: null,
  nextPositionSeq: 1,
  chartBarsCount: 300,
  chartCandles: [],
  overlayRafPending: false,
  lastVolumeToggle: null,
  lastCandleTime: null,
  setups: [],
  setupsPage: 1,
  setupsPageSize: 20,
  setupsTotal: 0,
  runsPage: 1,
  runsPageSize: 10,
  runsTotal: 0,
  strategies: [],
  setupStrategyFilter: [],
  setupRunIdFilter: [],
  runFilterOptions: [],
  aiModels: [],
  aiSettings: null,
  scannerSettings: null,
  selectedPairs: [],
  mexcPairsCatalog: [],
  mexcPairsLoading: false,
  usdtIdrRate: null,
  usdtIdrFetchedAt: 0,
  evalFilter: "ALL",
  evalRows: [],
  evalModalRunId: null,
  evalModalPollTimer: null,
  analyticsData: null,
  includeBepInWinRate: localStorage.getItem("mexc_dash_include_bep") === "1",
  chart: null,
  chartRefreshing: false,
  chartLoading: false,
  chartRequestSeq: 0,
  renderedSetupId: null,
  renderedInterval: null,
  liveChartTimer: null,
  candleSeries: null,
  volumeSeries: null,
  ema21Series: null,
  ema50Series: null,
  ema200Series: null,
  dssChart: null,
  dssSeries: null,
  dssSignalSeries: null,
  dssByTime: {},
  latestDssMain: null,
  latestDssSig: null,
  syncingTimeRange: false,
  priceLines: [],
  strategyChart: null,
  ws: null,
  wsConnected: false,
  wsManualClose: false,
  wsReconnectTimer: null,
  wsReconnectDelayMs: 1500,
  wsPingTimer: null,
  wsSubscribedChartKey: null,
  mexcWsConnected: false,
  mexcWsError: null,
  mexcPrivateWsConnected: false,
  mexcPrivateWsError: null,
  wsLastEma: null,
  wsSetupsDebounceTimer: null,
  wsEvalRefreshTimer: null,
  wsLastHandledScanRunId: 0,
  wsChartFallbackTimer: null,
};

function showErrorBanner(title, message) {
  const banner = document.getElementById("system-error-banner");
  document.getElementById("error-banner-title").textContent = title;
  document.getElementById("error-banner-msg").textContent = message;
  banner.classList.remove("hidden");
}

function hideErrorBanner() {
  document.getElementById("system-error-banner").classList.add("hidden");
}

function showBtcReversalBanner(alert) {
  const banner = document.getElementById("btc-reversal-banner");
  if (!banner || !alert) return;
  const dir = String(alert.direction || "").toUpperCase();
  const opp = String(alert.opposing_decision || (dir === "UP" ? "SHORT" : "LONG")).toUpperCase();
  const move = Number(alert.move_pct || 0);
  const moveStr = `${move >= 0 ? "+" : ""}${move.toFixed(2)}%`;
  const priceStr = alert.btc_price ? `$${Number(alert.btc_price).toLocaleString("en-US")}` : "-";
  const syms = Array.isArray(alert.affected_symbols) && alert.affected_symbols.length
    ? alert.affected_symbols.join(", ")
    : "-";
  const count = Number(alert.affected_count || 0);
  const detectedAtStr = alert.detected_at
    ? (() => {
        const dtTxt = formatJakartaDateTime(alert.detected_at, false);
        const relTxt = formatRelativeTimeId(alert.detected_at);
        return relTxt ? `${dtTxt} (${relTxt})` : dtTxt;
      })()
    : "";
  const titleEl = document.getElementById("btc-reversal-banner-title");
  const msgEl = document.getElementById("btc-reversal-banner-msg");
  if (titleEl) {
    const timeSuffix = detectedAtStr ? ` • Terpicu: ${detectedAtStr}` : "";
    titleEl.textContent = dir === "UP"
      ? `⚠️ BTC Balik Arah NAIK (${priceStr}, ${moveStr})${timeSuffix}`
      : `⚠️ BTC Balik Arah TURUN (${priceStr}, ${moveStr})${timeSuffix}`;
  }
  if (msgEl) {
    const trigLabel =
      alert.trigger_type === "IMPULSE"
        ? "Jalur Impulse %"
        : alert.trigger_type === "STRUCTURE"
          ? "Jalur Struktur 15m"
          : "";
    const metaParts = [];
    if (trigLabel) metaParts.push(trigLabel);
    if (alert.ltf_vol_ratio !== null && alert.ltf_vol_ratio !== undefined && Number(alert.ltf_vol_ratio) > 0) {
      metaParts.push(`Vol 15m: ${Number(alert.ltf_vol_ratio).toFixed(2)}x`);
    }
    if (alert.ltf_ema50 && Number(alert.ltf_ema50) > 0) {
      const posTxt = Number(alert.btc_price || 0) >= Number(alert.ltf_ema50) ? "di atas" : "di bawah";
      metaParts.push(`${posTxt} EMA50 ($${Number(alert.ltf_ema50).toLocaleString("en-US")})`);
    }
    if (alert.htf_ema_bias) metaParts.push(`HTF 1H: ${alert.htf_ema_bias}`);
    if (alert.pct_threshold) metaParts.push(`Ambang: ${Number(alert.pct_threshold).toFixed(1)}%`);
    const metaStr = metaParts.length ? ` [${metaParts.join(" • ")}]` : "";
    msgEl.textContent =
      `Ada ${count} setup ${opp} aktif berlawanan (${syms}). Sinyal: ${alert.reason || "-"}${metaStr}. ` +
      `Pertimbangkan batalkan limit ${opp} yang masih OPEN atau amankan posisi aktif.`;
  }
  banner.classList.remove("hidden");
}

function hideBtcReversalBanner() {
  document.getElementById("btc-reversal-banner")?.classList.add("hidden");
}

async function clearBtcReversalAlertOnServer() {
  const btn = document.getElementById("btn-clear-btc-reversal");
  if (btn) btn.disabled = true;
  try {
    const res = await apiRequest("/api/market-mover/btc/reversal-alert/clear", { method: "POST" });
    hideBtcReversalBanner();
    const clearedN = Number(res?.cleared_warnings || 0);
    showToast(
      clearedN > 0
        ? `Peringatan BTC Reversal dibersihkan (${clearedN} badge WARNING direset ke VALID).`
        : "Peringatan BTC Reversal dibersihkan."
    );
    if (clearedN > 0) {
      scheduleDebouncedSetupsRefresh();
    }
  } catch (err) {
    showToast(`Gagal membersihkan peringatan BTC: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function showToast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.borderColor = isError ? "#ef4444" : "#3b82f6";
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 4500);
}

const SOUND_ENABLED_KEY = "mexc_sound_notifications_enabled";
const DASH_INCLUDE_BEP_KEY = "mexc_dash_include_bep";
let _audioCtx = null;
let trackerRunInFlight = false;
let trackerBtnLabel = "Check Outcomes";

function computeWinRateStats(tpCount, slCount, bepCount, includeBep) {
  const tp = Number(tpCount) || 0;
  const sl = Number(slCount) || 0;
  const bep = Number(bepCount) || 0;
  const wins = includeBep ? tp + bep : tp;
  const decided = wins + sl;
  const pct = decided > 0 ? Math.round((wins / decided) * 10000) / 100 : 0;
  return { tp, sl, bep, wins, decided, pct };
}

function isSoundEnabled() {
  return localStorage.getItem(SOUND_ENABLED_KEY) !== "0";
}

function getAudioContext() {
  if (typeof window === "undefined") return null;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return null;
  if (!_audioCtx) {
    _audioCtx = new Ctx();
  }
  return _audioCtx;
}

// Browser mengunci suara sampai ada interaksi pengguna yang "sah". Di layar sentuh (tablet/HP)
// pointerdown TIDAK dihitung (yang dihitung pointerup/touchend/click), jadi kunci dibuka di
// setiap interaksi sampai benar-benar berhasil, dan dipasang lagi bila browser menguncinya kembali
// (mis. tab di latar belakang / iOS menginterupsi audio).
const AUDIO_UNLOCK_EVENTS = ["pointerup", "touchend", "click", "keydown"];
let _audioUnlockListening = false;

function isAudioReady() {
  return Boolean(_audioCtx && _audioCtx.state === "running");
}

function unlockAudioContext() {
  const ctx = getAudioContext();
  if (!ctx) return;
  if (!ctx.__unlockWired) {
    ctx.__unlockWired = true;
    ctx.addEventListener?.("statechange", () => {
      if (ctx.state === "running") stopAudioUnlockListeners();
      else startAudioUnlockListeners();
      renderSoundUnlockHint();
    });
  }
  if (ctx.state !== "running") {
    ctx.resume().then(renderSoundUnlockHint).catch(() => {});
    // iOS Safari baru benar-benar membuka audio setelah ada suara yang diputar di dalam interaksi.
    try {
      const buf = ctx.createBuffer(1, 1, 22050);
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      src.start(0);
    } catch (_) {}
  }
  if (ctx.state === "running") stopAudioUnlockListeners();
  renderSoundUnlockHint();
}

function startAudioUnlockListeners() {
  if (_audioUnlockListening) return;
  _audioUnlockListening = true;
  AUDIO_UNLOCK_EVENTS.forEach((ev) => document.addEventListener(ev, unlockAudioContext, { passive: true, capture: true }));
}

function stopAudioUnlockListeners() {
  if (!_audioUnlockListening) return;
  _audioUnlockListening = false;
  AUDIO_UNLOCK_EVENTS.forEach((ev) => document.removeEventListener(ev, unlockAudioContext, { capture: true }));
}

function renderSoundUnlockHint() {
  const hint = document.getElementById("btn-sound-unlock");
  if (!hint) return;
  hint.classList.toggle("hidden", !isSoundEnabled() || isAudioReady());
}

function initSoundUnlock() {
  startAudioUnlockListeners();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || !_audioCtx || _audioCtx.state === "running") return;
    // Setelah pernah ada interaksi, beberapa browser mengizinkan resume tanpa interaksi baru.
    _audioCtx.resume().then(renderSoundUnlockHint).catch(() => {});
    startAudioUnlockListeners();
    renderSoundUnlockHint();
  });
  document.getElementById("btn-sound-unlock")?.addEventListener("click", () => {
    unlockAudioContext();
    setTimeout(() => {
      if (isAudioReady()) {
        playNotificationSound("status");
        showToast("Suara notifikasi aktif.");
      }
      renderSoundUnlockHint();
    }, 60);
  });
  renderSoundUnlockHint();
}

// Satu pilihan tema untuk semua halaman (/, /automation, /spot, /live, /flow); bawaan gelap.
const THEME_STORAGE_KEY = "mexc_dash_theme";

function getSavedTheme() {
  let saved = null;
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY);
  } catch (_) {}
  return saved === "light" ? "light" : "dark";
}

function getActiveTheme() {
  const attr = document.documentElement.getAttribute("data-theme");
  if (attr === "dark" || attr === "light") return attr;
  return getSavedTheme();
}

function isDarkTheme() {
  return getActiveTheme() === "dark";
}

function getChartThemePalette() {
  if (isDarkTheme()) {
    return {
      bg: "#111723",
      text: "#8a94a6",
      legendText: "#e6e9ef",
      grid: "rgba(148, 163, 184, 0.08)",
      border: "rgba(148, 163, 184, 0.24)",
      chartJsGrid: "rgba(148, 163, 184, 0.14)",
    };
  }
  return {
    bg: "#ffffff",
    text: "#5b6678",
    legendText: "#0f172a",
    grid: "rgba(15, 23, 42, 0.06)",
    border: "#cfd6e1",
    chartJsGrid: "#e2e7ef",
  };
}

function applyChartTheme() {
  const palette = getChartThemePalette();
  const lwOpts = {
    layout: { background: { color: palette.bg }, textColor: palette.text },
    grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
    timeScale: { borderColor: palette.border },
    rightPriceScale: { borderColor: palette.border },
  };
  if (state.chart) state.chart.applyOptions(lwOpts);
  if (state.dssChart) state.dssChart.applyOptions(lwOpts);
  if (state.strategyChart) {
    const opts = state.strategyChart.options;
    if (opts?.plugins?.legend?.labels) opts.plugins.legend.labels.color = palette.legendText;
    if (opts?.scales?.x) {
      opts.scales.x.ticks.color = palette.text;
      opts.scales.x.grid.color = palette.chartJsGrid;
    }
    if (opts?.scales?.y) {
      opts.scales.y.ticks.color = palette.text;
      opts.scales.y.grid.color = palette.chartJsGrid;
    }
    state.strategyChart.update("none");
  }
}

function renderThemeToggleButton() {
  // Tombol tema di header dan di layar login memakai pilihan yang sama (berlaku di semua halaman).
  ["btn-toggle-theme", "btn-auth-theme"].forEach((id) => renderThemeButton(document.getElementById(id)));
}

function renderThemeButton(btn) {
  if (!btn) return;
  const dark = isDarkTheme();
  btn.setAttribute("aria-pressed", String(dark));
  btn.title = dark ? "Ganti ke mode terang" : "Ganti ke mode gelap";
  btn.setAttribute("aria-label", dark ? "Ganti ke mode terang" : "Ganti ke mode gelap");
  btn.innerHTML = dark
    ? '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line></svg>'
    : '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path></svg>';
}

function setTheme(theme) {
  const next = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", next);
  try {
    localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch (_) {}
  renderThemeToggleButton();
  applyChartTheme();
}

function renderSoundToggleButton() {
  const btn = document.getElementById("btn-toggle-sound");
  if (!btn) return;
  const enabled = isSoundEnabled();
  btn.classList.toggle("is-muted", !enabled);
  btn.setAttribute("aria-pressed", String(enabled));
  btn.setAttribute("aria-checked", String(enabled));
  btn.title = enabled
    ? "Suara notifikasi perubahan status: AKTIF (klik untuk mute)"
    : "Suara notifikasi perubahan status: MATI (klik untuk aktifkan)";
  const iconSvg = enabled
    ? '<svg class="topbar-menu-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path><path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path></svg>'
    : '<svg class="topbar-menu-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><line x1="23" y1="9" x2="17" y2="15"></line><line x1="17" y1="9" x2="23" y2="15"></line></svg>';
  btn.innerHTML = `${iconSvg}<span class="topbar-menu-item-label">Suara Notifikasi</span><span class="topbar-menu-pill ${enabled ? "is-on" : "is-off"}">${enabled ? "ON" : "MUTE"}</span>`;
}

function playNotificationSound(kind = "status") {
  if (!isSoundEnabled()) return;
  const ctx = getAudioContext();
  if (!ctx) return;
  if (ctx.state !== "running") {
    // Masih terkunci browser: suara ini tidak akan terdengar. Tampilkan tanda "Ketuk untuk suara".
    ctx.resume().catch(() => {});
    startAudioUnlockListeners();
    renderSoundUnlockHint();
  }

  // Tone presets (frequency in Hz, duration in sec, delay offset in sec)
  const presets = {
    win: [
      { freq: 523.25, dur: 0.12, offset: 0.0, type: "sine", gain: 0.13 },
      { freq: 659.25, dur: 0.12, offset: 0.11, type: "sine", gain: 0.13 },
      { freq: 783.99, dur: 0.22, offset: 0.22, type: "sine", gain: 0.15 },
    ],
    loss: [
      { freq: 392.0, dur: 0.14, offset: 0.0, type: "triangle", gain: 0.13 },
      { freq: 311.13, dur: 0.24, offset: 0.14, type: "triangle", gain: 0.13 },
    ],
    new_setup: [
      { freq: 587.33, dur: 0.11, offset: 0.0, type: "sine", gain: 0.11 },
      { freq: 880.0, dur: 0.18, offset: 0.11, type: "sine", gain: 0.12 },
    ],
    status: [
      { freq: 659.25, dur: 0.11, offset: 0.0, type: "sine", gain: 0.12 },
      { freq: 880.0, dur: 0.18, offset: 0.11, type: "sine", gain: 0.13 },
    ],
  };

  const notes = presets[kind] || presets.status;
  const baseTime = ctx.currentTime + 0.01;
  for (const n of notes) {
    const osc = ctx.createOscillator();
    const gainNode = ctx.createGain();
    osc.type = n.type;
    osc.frequency.setValueAtTime(n.freq, baseTime + n.offset);
    gainNode.gain.setValueAtTime(0.0001, baseTime + n.offset);
    gainNode.gain.exponentialRampToValueAtTime(n.gain, baseTime + n.offset + 0.015);
    gainNode.gain.exponentialRampToValueAtTime(0.0001, baseTime + n.offset + n.dur);
    osc.connect(gainNode);
    gainNode.connect(ctx.destination);
    osc.start(baseTime + n.offset);
    osc.stop(baseTime + n.offset + n.dur + 0.02);
  }
}

function resolveTransitionSoundKind(transitions) {
  const joined = transitions.join(" ");
  if (/\b(HIT_TP|CLOSED_MANUAL_TP|BEP)\b/.test(joined)) return "win";
  if (/\b(HIT_SL|CLOSED_MANUAL_CL)\b/.test(joined)) return "loss";
  return "status";
}

function inferDecimalPrecision(val) {
  const n = Math.abs(Number(val));
  if (!Number.isFinite(n) || n === 0) return 4;
  if (n >= 1000) return 2;
  if (n >= 10) return 3;
  if (n >= 1) return 4;
  // Hitung digit signifikan yang wajar tanpa notasi ilmiah (maks 10 desimal)
  const str = n.toFixed(10).replace(/0+$/, "");
  const dotIdx = str.indexOf(".");
  const rawDec = dotIdx >= 0 ? str.length - dotIdx - 1 : 2;
  const magFloor = n >= 0.01 ? 5 : n >= 0.0001 ? 6 : n >= 0.00001 ? 7 : n >= 0.000001 ? 8 : n >= 0.0000001 ? 9 : 10;
  return Math.min(10, Math.max(magFloor, rawDec));
}

function fmtPrice(val) {
  if (val === null || val === undefined) return "-";
  const num = Number(val);
  if (!Number.isFinite(num)) return "-";
  if (Math.abs(num) >= 1000) return num.toLocaleString("en-US", { maximumFractionDigits: 2 });
  if (Math.abs(num) >= 1) return num.toLocaleString("en-US", { maximumFractionDigits: 4 });
  if (Math.abs(num) >= 0.001) return num.toLocaleString("en-US", { maximumFractionDigits: 8 });
  return num.toLocaleString("en-US", { maximumFractionDigits: 10 });
}

function getSetupTpRunnerState(setup) {
  const origTp = Number(setup?.take_profit || 0);
  const hist = Array.isArray(setup?.status_history) ? setup.status_history : [];
  for (let i = hist.length - 1; i >= 0; i -= 1) {
    const ev = hist[i];
    if (!ev || typeof ev !== "object") continue;
    const evName = String(ev.event || "").toUpperCase();
    if (evName === "AI_REMOVE_TP") {
      return { mode: "REMOVED", effectiveTp: null, originalTp: origTp, at: ev.at || null };
    }
    if (evName === "AI_EXTEND_TP") {
      const ntp = Number(ev.new_take_profit || 0);
      if (Number.isFinite(ntp) && ntp > 0) {
        return { mode: "EXTENDED", effectiveTp: ntp, originalTp: origTp, at: ev.at || null };
      }
    }
  }
  return { mode: "NORMAL", effectiveTp: origTp, originalTp: origTp, at: null };
}

function statusBadge(setupOrStatus, manualActionAt = null) {
  const s =
    setupOrStatus && typeof setupOrStatus === "object"
      ? setupOrStatus
      : { status: setupOrStatus, manual_action_at: manualActionAt };
  const st = s.status;
  const map = {
    OPEN: { cls: "badge-open", tip: "Setup aktif dipantau otomatis oleh Tracker ke harga live MEXC" },
    ENTRY_HIT: { cls: "badge-entry-hit", tip: "Otomatis dari Tracker: harga pasar sudah menyentuh Entry, sedang menuju TP/SL" },
    EXTENDED: { cls: "badge-extended", tip: "Expiry diperpanjang mengikuti strategi & tetap dipantau otomatis oleh Tracker" },
    HIT_TP: { cls: "badge-hit-tp", tip: "Harga menyentuh Take Profit terlebih dahulu (Win)" },
    HIT_SL: { cls: "badge-hit-sl", tip: "Harga menyentuh Stop Loss terlebih dahulu (Loss)" },
    BEP: { cls: "badge-bep", tip: "Otomatis dari Tracker: harga menyentuh SL-BEP (Break-Even Point)" },
    EXPIRED: { cls: "badge-expired", tip: "Melewati batas Setup Expiry tanpa menyentuh TP/SL" },
    MANUAL_TAKEN: { cls: "badge-manual", tip: "Order dieksekusi manual & tetap dipantau otomatis ke TP/SL/Expired" },
    MANUAL_SKIPPED: { cls: "badge-neutral", tip: "Ditandai manual oleh user untuk dilewati (tidak diambil)" },
    CLOSED_MANUAL_TP: { cls: "badge-hit-tp", tip: "Posisi ditutup manual dengan Take Profit" },
    CLOSED_MANUAL_CL: { cls: "badge-hit-sl", tip: "Posisi ditutup manual dengan Cut Loss" },
  };
  const info = map[st] || { cls: "badge-neutral", tip: st };
  const tags = [`<span class="badge ${info.cls}" title="${info.tip}">${st}</span>`];

  if (s.entry_hit_at && st !== "OPEN" && st !== "ENTRY_HIT") {
    const entryAtStr = formatJakartaDateTime(s.entry_hit_at);
    tags.push(`<span class="badge badge-entry-hit" title="Sempat menyentuh Entry pada ${escapeHtml(entryAtStr)}">ENTRY</span>`);
  }
  if (!s.entry_hit_at && !s.manual_action_at && st === "HIT_SL") {
    tags.push(`<span class="badge badge-expired" title="Harga jebol SL sebelum menyentuh Limit Entry">NO ENTRY</span>`);
  }
  if (s.missed_tp_at && !s.entry_hit_at) {
    const tpPx = s.missed_tp_price ? fmtPrice(s.missed_tp_price) : "-";
    const tpAtStr = formatJakartaDateTime(s.missed_tp_at);
    tags.push(`<span class="badge badge-missed-tp" title="Harga menembus TP (${tpPx}) pada ${escapeHtml(tpAtStr)} tanpa menyentuh Limit Entry">TP NO ENTRY</span>`);
  }
  if (s.manual_action_at && (st === "HIT_TP" || st === "HIT_SL" || st === "BEP" || st === "EXPIRED" || st === "CLOSED_MANUAL_TP" || st === "CLOSED_MANUAL_CL")) {
    tags.push(`<span class="badge badge-manual" title="Setup ini sempat ditandai Taken manual">TAKEN</span>`);
  }
  const aiMeta = getAiSetupActionMeta(s);
  if (s.sl_bep_price && st !== "BEP") {
    const bepAtStr = s.sl_bep_at ? formatJakartaDateTime(s.sl_bep_at) : "-";
    if (aiMeta.isAiManaged) {
      const slInfo = classifyAiSlBadge(s);
      tags.push(`<span class="badge ${slInfo.cls}" title="${escapeHtml(slInfo.desc)} (${fmtPrice(s.sl_bep_price)}) pada ${escapeHtml(bepAtStr)}">${escapeHtml(slInfo.label)}</span>`);
    } else {
      tags.push(`<span class="badge badge-bep" title="SL dipindah ke BEP (${fmtPrice(s.sl_bep_price)}) pada ${escapeHtml(bepAtStr)}">SL-BEP</span>`);
    }
  }
  const tpRunner = getSetupTpRunnerState(s);
  if (tpRunner.mode === "REMOVED") {
    const atStr = tpRunner.at ? formatJakartaDateTime(tpRunner.at) : "-";
    tags.push(`<span class="badge badge-tp-runner" title="TP dilepas oleh AI Position Manager (${escapeHtml(atStr)}) — posisi dikawal Trailing Stop (Plan TP awal: ${fmtPrice(tpRunner.originalTp)})">TP OPEN &bull; TRAILING</span>`);
  } else if (tpRunner.mode === "EXTENDED") {
    const atStr = tpRunner.at ? formatJakartaDateTime(tpRunner.at) : "-";
    tags.push(`<span class="badge badge-tp-runner" title="TP diperpanjang oleh AI ke ${fmtPrice(tpRunner.effectiveTp)} (${escapeHtml(atStr)})">TP EXT: ${fmtPrice(tpRunner.effectiveTp)}</span>`);
  }
  return `<div style="display:flex; flex-wrap:wrap; gap:4px;">${tags.join("")}</div>`;
}

function getAiSetupActionMeta(s) {
  const hist = Array.isArray(s?.status_history) ? s.status_history : [];
  let isAiManaged = false;
  let partialCount = 0;
  let latestPartialAt = null;
  let latestClosedPct = null;
  for (const h of hist) {
    if (!h || !h.event) continue;
    const ev = String(h.event).toUpperCase();
    if (ev.startsWith("AI_")) isAiManaged = true;
    if (ev === "AI_PARTIAL_CLOSE") {
      partialCount += 1;
      latestPartialAt = h.at || latestPartialAt;
      if (h.closed_pct != null && Number.isFinite(Number(h.closed_pct))) {
        latestClosedPct = Number(h.closed_pct);
      }
    }
  }
  return { isAiManaged, partialCount, latestPartialAt, latestClosedPct };
}

function classifyAiSlBadge(s) {
  const sl = Number(s?.sl_bep_price || 0);
  const entry = Number(s?.entry_price || 0);
  const dir = String(s?.decision || "LONG").toUpperCase();
  if (!(sl > 0) || !(entry > 0)) return { label: "MOVE_SL", cls: "badge-open", desc: "SL digeser oleh AI Position Manager" };
  const isLong = dir === "LONG";
  const inProfit = isLong ? sl > entry * 1.0025 : sl < entry * 0.9975;
  const stillLossSide = isLong ? sl < entry * 0.999 : sl > entry * 1.001;
  if (inProfit) {
    return { label: "TRAILING SL", cls: "badge-tp-runner", desc: "AI mengunci Trailing SL di area profit" };
  }
  if (stillLossSide) {
    return { label: "MOVE_SL", cls: "badge-open", desc: "AI memperketat SL untuk memperkecil risiko" };
  }
  return { label: "SL-BEP", cls: "badge-bep", desc: "AI memindahkan SL ke area BEP" };
}

function syncScanButtonsState(isRunning) {
  const running = Boolean(isRunning);
  const scanBtn = document.getElementById("btn-run-scan");
  if (scanBtn) {
    scanBtn.disabled = running;
    scanBtn.textContent = running ? "Scanning..." : "Run Scan Now";
    scanBtn.title = running
      ? "Scan sedang berjalan (hanya 1 proses scan aktif dalam satu waktu)"
      : "";
  }
  const stopBtn = document.getElementById("btn-stop-scan");
  if (stopBtn) {
    stopBtn.classList.toggle("hidden", !running);
    if (!running) {
      stopBtn.disabled = false;
      stopBtn.textContent = "Stop Scan";
    }
  }
}

async function loadHealthAndStatus() {
  const [health, scannerStatus] = await Promise.all([
    apiRequest("/api/health"),
    apiRequest("/api/scanner/status"),
    loadScanRuns(),
  ]);
  if (scannerStatus && scannerStatus.quiet_market_mode_enabled !== undefined) {
    syncQuietModeIndicators(Boolean(scannerStatus.quiet_market_mode_enabled));
  }
  if (scannerStatus && scannerStatus.last_btc_reversal_alert) {
    showBtcReversalBanner(scannerStatus.last_btc_reversal_alert);
  }

  const pill = document.getElementById("active-llm-pill");
  const label = document.getElementById("active-llm-label");
  label.textContent = `${health.active_provider} • ${health.active_model_id}${health.has_api_key ? "" : " (No API Key)"}`;
  pill.title = `Provider & Model Aktif: ${label.textContent}`;
  pill.classList.toggle("warn", !health.has_api_key);

  const badge = document.getElementById("scanner-status-badge");
  const latestRun = scannerStatus.recent_runs && scannerStatus.recent_runs[0];
  const failedSummary = scannerStatus.last_run_summary && scannerStatus.last_run_summary.status === "FAILED"
    ? scannerStatus.last_run_summary
    : null;
  const failedRun = latestRun && latestRun.status === "FAILED" ? latestRun : null;

  renderScanRuns(scannerStatus);

  const trackerBtn = document.getElementById("btn-run-tracker");
  const trackerLabelEl = document.getElementById("tracker-btn-label");
  const trackerMode = String(scannerStatus.tracker_mode || "LIVE").toUpperCase();
  const trackerSec = scannerStatus.tracker_interval_seconds || 60;
  trackerBtnLabel = trackerMode === "LIVE"
    ? `Check Outcomes (Live • ${trackerSec}s)`
    : `Check Outcomes (${trackerSec}s)`;
  if (!trackerRunInFlight) {
    if (trackerLabelEl) trackerLabelEl.textContent = trackerBtnLabel;
    else if (trackerBtn) trackerBtn.textContent = trackerBtnLabel;
  }
  if (trackerBtn) {
    trackerBtn.title = trackerMode === "LIVE"
      ? `Tracker berjalan realtime (WebSocket Live) dengan rekonsiliasi REST setiap ${trackerSec} detik. Klik untuk cek manual sekarang.`
      : `Tracker berjalan otomatis setiap ${trackerSec} detik untuk mengecek TP/SL/Expired setup OPEN. Klik untuk cek sekarang.`;
  }

  badge.className = "badge";
  if (scannerStatus.is_running) {
    badge.classList.add("badge-open");
    const pct = scannerStatus.progress?.percent;
    badge.textContent = Number.isFinite(pct) ? `Scanning... ${pct}%` : "Scanning...";
    badge.title = scannerStatus.progress?.stage_label
      ? `${scannerStatus.progress.stage_label}${scannerStatus.progress.detail ? ` — ${scannerStatus.progress.detail}` : ""}`
      : "";
  } else if (failedSummary || failedRun) {
    badge.classList.add("badge-hit-sl");
    badge.textContent = "Last Scan Failed";
    const errText = (failedSummary && failedSummary.error) || (failedRun && failedRun.error_message) || "Scan failed";
    const runId = (failedSummary && failedSummary.scan_run_id) || (failedRun && failedRun.id) || "-";
    badge.title = errText;
    showErrorBanner(`Scan Cycle #${runId} Gagal (${scannerStatus.mexc_base_url || "MEXC"})`, errText);
  } else if (latestRun && latestRun.error_message) {
    badge.classList.add("badge-expired");
    badge.textContent = "Scan Warning";
    badge.title = latestRun.error_message;
    showErrorBanner(`Scan Cycle #${latestRun.id} Selesai dengan Peringatan`, latestRun.error_message);
  } else if (scannerStatus.last_tracker_error) {
    badge.classList.add("badge-expired");
    badge.textContent = "Tracker Warning";
    badge.title = scannerStatus.last_tracker_error;
    showErrorBanner("Outcome Tracker Error", scannerStatus.last_tracker_error);
  } else {
    badge.classList.add("badge-neutral");
    badge.textContent = scannerStatus.auto_scan_enabled
      ? `Auto (${scannerStatus.scan_interval_minutes}m)`
      : "Manual Mode";
    badge.title = "";
    hideErrorBanner();
  }
  updateTopbarOverflow();
  if (scannerStatus.is_running) {
    state.scanStartingUntilMs = 0;
  }
  const effectiveRunning = Boolean(
    scannerStatus.is_running ||
    (state.scanStartingUntilMs && Date.now() < state.scanStartingUntilMs)
  );
  syncScanButtonsState(effectiveRunning);
  return scannerStatus;
}

function updatePaginationUI(prefix, page, pageSize, total) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const summaryEl = document.getElementById(`${prefix}-page-summary`);
  const infoEl = document.getElementById(`${prefix}-page-info`);
  const prevBtn = document.getElementById(`btn-${prefix}-prev`);
  const nextBtn = document.getElementById(`btn-${prefix}-next`);

  if (summaryEl) {
    if (total === 0) {
      summaryEl.textContent = "0 data";
    } else {
      const start = (page - 1) * pageSize + 1;
      const end = Math.min(total, page * pageSize);
      summaryEl.textContent = `${start}–${end} dari ${total}`;
    }
  }
  if (infoEl) infoEl.textContent = `Hal ${page} / ${totalPages}`;
  if (prevBtn) prevBtn.disabled = page <= 1;
  if (nextBtn) nextBtn.disabled = page >= totalPages;
}

async function loadScanRuns() {
  const params = new URLSearchParams();
  const { startDate, endDate } = runsRangePicker.getRange();
  if (startDate) params.set("start_date", startDate);
  if (endDate) params.set("end_date", endDate);
  if (startDate || endDate) params.set("tz_offset", "-420");

  const runIdVal = document.getElementById("filter-run-id")?.value.trim();
  if (runIdVal) params.set("run_id", runIdVal);
  const runStVal = document.getElementById("filter-run-status")?.value;
  if (runStVal && runStVal !== "ALL") params.set("status", runStVal);

  params.set("limit", String(state.runsPageSize));
  params.set("offset", String((state.runsPage - 1) * state.runsPageSize));

  let data = await apiRequest(`/api/scanner/runs?${params.toString()}`);
  state.runsTotal = data.total || 0;
  const maxPage = Math.max(1, Math.ceil(state.runsTotal / state.runsPageSize));
  if (state.runsPage > maxPage) {
    state.runsPage = maxPage;
    params.set("offset", String((state.runsPage - 1) * state.runsPageSize));
    data = await apiRequest(`/api/scanner/runs?${params.toString()}`);
  }
  renderScanRunsList(data.items || []);
  updatePaginationUI("runs", state.runsPage, state.runsPageSize, state.runsTotal);
}

function renderScanRuns(scannerStatus) {
  state.lastScannerStatus = scannerStatus;
  const meta = document.getElementById("scan-runs-meta");
  const radarInfo = scannerStatus.event_radar || {};
  // Event Radar mandiri sudah dihapus; radar kini hanya Hybrid di atas AI Hunter + Autopilot.
  const isEventRadar = false;
  const isHybridRadar =
    String(scannerStatus.pair_selection_mode || "").toUpperCase() === "AI_AUTOPILOT" &&
    Boolean(radarInfo.active);
  const pendingCount = Number(radarInfo.pending_count || 0);
  const trackedCount = Number(radarInfo.tracked_symbols || 0);
  const candleIv = radarInfo.candle_interval || "Min15";
  const pendingSyms = Array.isArray(radarInfo.pending_symbols) ? radarInfo.pending_symbols : [];
  const nextCloseTxt = radarInfo.next_close_at ? formatJakartaTimeOnly(radarInfo.next_close_at) : "";

  if (meta) {
    if (isEventRadar || isHybridRadar) {
      const modePrefix = isHybridRadar
        ? `<span class="badge badge-neutral" style="margin-right:4px;">${scannerStatus.auto_scan_enabled ? `AUTO (${scannerStatus.scan_interval_minutes}m)` : "MANUAL"}</span>`
        : "";
      const radarTitle = isHybridRadar ? "HYBRID RADAR" : "EVENT RADAR";
      const watchBadge = `<span class="badge badge-open" style="margin-right:4px;">📡 ${radarTitle} &bull; ${trackedCount} pair dipantau</span>`;
      const queueBadge = pendingCount > 0
        ? `<span class="badge badge-bep" style="margin-right:4px;" title="Pair menunggu candle ${escapeHtml(candleIv)} close: ${escapeHtml(pendingSyms.join(", "))}">⏳ Antre close ${escapeHtml(candleIv)}: ${pendingCount} pair${nextCloseTxt ? ` (${escapeHtml(nextCloseTxt)} WIB)` : ""}</span>`
        : `<span class="badge badge-neutral" style="margin-right:4px;">Standby (0 antrean)</span>`;
      meta.innerHTML = `${modePrefix}${watchBadge}${queueBadge}<span class="subtitle-sm">MEXC: ${escapeHtml(scannerStatus.mexc_base_url || "-")}</span>`;
    } else {
      const modeText = scannerStatus.auto_scan_enabled
        ? `AUTO (${scannerStatus.scan_interval_minutes}m)`
        : "MANUAL";
      meta.textContent = `Mode: ${modeText} • MEXC: ${scannerStatus.mexc_base_url || "-"}`;
    }
  }

  // Update AI Event Radar row inside topbar Status dropdown
  const radarPill = document.getElementById("event-radar-status-pill");
  const radarLabel = document.getElementById("event-radar-status-label");
  if (radarPill && radarLabel) {
    if (isEventRadar || isHybridRadar) {
      radarPill.classList.remove("hidden", "warn");
      if (pendingCount > 0) radarPill.classList.add("warn");
      const symPreview = pendingSyms.length
        ? ` (${pendingSyms.slice(0, 5).join(", ")}${pendingSyms.length > 5 ? ` +${pendingSyms.length - 5}` : ""})`
        : "";
      radarLabel.textContent = pendingCount > 0
        ? `Memantau ${trackedCount} pair • Antre close ${candleIv}: ${pendingCount} pair${nextCloseTxt ? ` @ ${nextCloseTxt} WIB` : ""}${symPreview}`
        : `Memantau ${trackedCount} pair • Standby (0 token AI)`;
      radarPill.title = pendingSyms.length
        ? `Antre close ${candleIv}: ${pendingSyms.join(", ")}`
        : `Memantau ${trackedCount} pair likuid untuk anomali harga/OI/BTC`;
    } else {
      radarPill.classList.add("hidden");
    }
  }
  syncSystemStatusSummary();
}

function formatJakartaTimeOnly(isoStr) {
  if (!isoStr) return "";
  try {
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return "";
    return dt.toLocaleTimeString("id-ID", {
      timeZone: "Asia/Jakarta",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  } catch (_) {
    return "";
  }
}

function formatStrategyProfilesSummary(cfg, fallbackStrategy = "") {
  const tfMap = cfg && cfg.strategy_timeframes && typeof cfg.strategy_timeframes === "object"
    ? cfg.strategy_timeframes
    : null;
  if (tfMap && Object.keys(tfMap).length) {
    return Object.entries(tfMap)
      .map(([name, p]) => `${name} (${p.htf || "-"}/${p.ltf || "-"} • ${p.kline_limit || "-"}b • ${p.expiry_hours || "-"}j)`)
      .join(", ");
  }
  if (cfg && (cfg.htf_interval || cfg.ltf_interval)) {
    const strats = (cfg.active_strategies || []).join(", ") || fallbackStrategy || "-";
    return `${cfg.htf_interval || "-"} / ${cfg.ltf_interval || "-"} • Candles ${cfg.kline_limit || "-"} • ${strats}`;
  }
  return (cfg && Array.isArray(cfg.active_strategies) && cfg.active_strategies.join(", ")) || fallbackStrategy || "-";
}

let _pendingStopScan = null;

function closeConfirmStopScanModal() {
  document.getElementById("confirm-stop-scan-modal")?.classList.add("hidden");
  _pendingStopScan = null;
}

function openConfirmStopScanModal(runId = null, triggerBtn = null) {
  const modal = document.getElementById("confirm-stop-scan-modal");
  if (!modal) {
    stopScanRun(runId, triggerBtn);
    return;
  }
  _pendingStopScan = { runId, triggerBtn };
  const msgEl = document.getElementById("confirm-stop-scan-msg");
  if (msgEl) {
    msgEl.textContent =
      runId !== null && runId !== undefined
        ? `Apakah Anda yakin ingin menghentikan Scan #${runId} dan mengubah statusnya menjadi CANCELLED?`
        : "Apakah Anda yakin ingin menghentikan proses scan yang sedang berjalan?";
  }
  modal.classList.remove("hidden");
}

async function stopScanRun(runId = null, triggerBtn = null) {
  const topStopBtn = document.getElementById("btn-stop-scan");
  const btn = triggerBtn || topStopBtn;
  const prevText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Stopping...";
  }
  try {
    const qs = runId !== null && runId !== undefined ? `?run_id=${encodeURIComponent(runId)}` : "";
    const res = await apiRequest(`/api/scanner/stop${qs}`, { method: "POST" });
    showToast(res.message || "Permintaan stop scan diproses.");
    if (res.stopped) {
      playNotificationSound("status");
    }
    await Promise.all([loadHealthAndStatus(), loadSetups(), loadAnalytics()]);
  } catch (err) {
    showErrorBanner("Gagal Menghentikan Scan", err.message);
    showToast(err.message, true);
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText || "Stop";
    }
  }
}

function renderScanRunsList(runs) {
  const list = document.getElementById("scan-runs-list");
  if (!runs.length) {
    list.innerHTML = `<div class="subtitle-sm">Belum ada riwayat scan.</div>`;
    return;
  }

  list.innerHTML = runs
    .map((r) => {
      const hasSetup = (r.setups_created_count ?? 0) > 0;
      const cls = `${r.status.toLowerCase()} ${hasSetup ? "has-setup" : ""}`;
      const stBadge =
        r.status === "COMPLETED"
          ? "badge-hit-tp"
          : r.status === "FAILED"
            ? "badge-hit-sl"
            : r.status === "CANCELLED"
              ? "badge-expired"
              : "badge-open";
      const timeStr = r.started_at ? formatJakartaDateTime(r.started_at) : "-";
      const hasErr = Boolean(r.error_message);
      const errBadge = hasErr
        ? `<span class="badge ${r.status === "FAILED" ? "badge-hit-sl" : "badge-expired"}">Ada Info Error</span>`
        : `<span></span>`;
      const cfg = r.settings_snapshot || null;
      const profileSummary = cfg
        ? formatStrategyProfilesSummary(cfg, r.strategy)
        : `Strategi: ${r.strategy || "-"}`;
      const cfgLine = `<div class="run-profile" title="${escapeHtml(profileSummary)}">${escapeHtml(profileSummary)}</div>`;
      const btcSnap = cfg && cfg.btc_market_mover ? cfg.btc_market_mover : null;
      const btcLine = btcSnap
        ? `<div class="run-btc">BTC Mover: <b>${escapeHtml(btcSnap.overall_regime || "-")}</b> <span class="muted-sm">(${escapeHtml(btcSnap.overall_bias || "-")})</span> &bull; Volatilitas ${escapeHtml(btcSnap.volatility_state || "-")}</div>`
        : "";
      return `
        <div class="scan-run-chip ${cls}">
          <div class="run-top">
            <button type="button" class="run-id-chip" data-eval-run="${r.id}" title="Lihat detail &amp; settingan Scan Run #${r.id}">#${r.id}</button>
            <span class="run-time">${timeStr}</span>
            <span class="badge ${stBadge}">${r.status}</span>
          </div>
          <div class="run-metrics">
            <div class="run-metric"><span>Pair</span><b>${r.top_pairs_count ?? "-"}</b></div>
            <div class="run-metric"><span>Pre-filter</span><b>${r.prefiltered_count ?? "-"}</b></div>
            <div class="run-metric"><span>AI</span><b>${r.ai_analyzed_count ?? "-"}</b></div>
            <div class="run-metric ${hasSetup ? 'metric-highlight' : ''}"><span>Setup</span><b>${r.setups_created_count ?? "-"}</b></div>
          </div>
          ${cfgLine}
          ${btcLine}
          <div class="scan-run-footer">
            ${errBadge}
            <div style="display:flex; gap:6px; align-items:center;">
              ${r.status === "RUNNING" ? `<button type="button" class="btn btn-danger btn-sm" data-stop-run="${r.id}" title="Hentikan scan ini &amp; ubah status menjadi CANCELLED">Stop</button>` : ""}
              <button type="button" class="btn btn-secondary btn-sm" data-eval-run="${r.id}">Detail Evaluasi</button>
            </div>
          </div>
        </div>`;
    })
    .join("");

  list.querySelectorAll("button[data-eval-run]").forEach((btn) => {
    btn.addEventListener("click", () => openScanEvaluationsModal(Number(btn.dataset.evalRun)));
  });
  list.querySelectorAll("button[data-stop-run]").forEach((btn) => {
    btn.addEventListener("click", () => openConfirmStopScanModal(Number(btn.dataset.stopRun), btn));
  });
}

function buildScanSettingsHtml(cfg, fallbackStrategy) {
  if (!cfg) {
    return `<div><strong>Strategi:</strong> <code>${escapeHtml(fallbackStrategy || "-")}</code> <span class="subtitle-sm">(scan lama sebelum pencatatan snapshot setting)</span></div>`;
  }
  const stratLabel = Array.isArray(cfg.active_strategies) && cfg.active_strategies.length
    ? cfg.active_strategies.join(", ")
    : fallbackStrategy || "-";
  const maxVolStr = Number(cfg.max_24h_quote_volume || 0) > 0
    ? `$${Number(cfg.max_24h_quote_volume).toLocaleString("en-US")}`
    : "Unlimited";
  const btcSnap = cfg.btc_market_mover || null;
  const btcItem = btcSnap
    ? `<div class="eval-setting-item">
          <span class="eval-setting-label">BTC Market Mover</span>
          <span class="eval-setting-value">${escapeHtml(btcSnap.overall_regime || "-")} <span class="muted-sm">(${escapeHtml(btcSnap.overall_bias || "-")})</span></span>
          <span class="eval-setting-sub">Volatilitas ${escapeHtml(btcSnap.volatility_state || "-")}${btcSnap.headline ? ` &bull; ${escapeHtml(btcSnap.headline)}` : ""}</span>
        </div>`
    : "";
  // Scan hasil trigger Hybrid Radar tercatat dengan mode AI_AUTOPILOT + blok event_radar: tampilkan sebagai Event Radar.
  const rawPairMode = String(cfg.pair_selection_mode || "TOP_N").toUpperCase();
  const pairMode = cfg.event_radar && rawPairMode !== "CUSTOM" ? "AI_EVENT_DRIVEN" : rawPairMode;
  const customPairs = Array.isArray(cfg.selected_pairs) ? cfg.selected_pairs : [];
  const manualRoutes = pairMode === "CUSTOM" && cfg.ai_autopilot && Array.isArray(cfg.ai_autopilot.routes) ? cfg.ai_autopilot.routes : null;
  const pairItem = pairMode === "CUSTOM"
    ? `<div class="eval-setting-item">
          <span class="eval-setting-label">Pemilihan Pair</span>
          <span class="eval-setting-value">Pair Manual (${customPairs.length} pair${manualRoutes ? ` &rarr; ${manualRoutes.length} routed AI` : " &bull; semua strategi"})</span>
          <span class="eval-setting-sub"><code>${escapeHtml(
            manualRoutes
              ? manualRoutes.slice(0, 6).map((r) => `${r.symbol}→${r.strategy}`).join(", ") || "-"
              : customPairs.slice(0, 8).join(", ") || "-"
          )}${!manualRoutes && customPairs.length > 8 ? ` +${customPairs.length - 8}` : ""}</code></span>
        </div>`
    : pairMode === "AI_EVENT_DRIVEN"
      ? (() => {
          const ev = cfg.event_radar || {};
          const routes = Array.isArray(ev.routes) ? ev.routes : [];
          const preview = routes.slice(0, 6).map((r) => `${r.symbol}→${r.strategy}`).join(", ");
          const srcTxt = ev.trigger_source === "AUTO_RADAR" ? "Hybrid Radar" : "Manual Scan";
          return `<div class="eval-setting-item">
          <span class="eval-setting-label">Pemilihan Pair</span>
          <span class="eval-setting-value">AI Event Radar (${srcTxt} &bull; ${routes.length} routed)</span>
          <span class="eval-setting-sub"><code>${escapeHtml(preview || "-")}${routes.length > 6 ? ` +${routes.length - 6}` : ""}</code></span>
        </div>`;
        })()
      : pairMode === "AI_AUTOPILOT"
      ? (() => {
          const ap = cfg.ai_autopilot || {};
          const routes = Array.isArray(ap.routes) ? ap.routes : [];
          const preview = routes.slice(0, 6).map((r) => `${r.symbol}→${r.strategy}`).join(", ");
          const savedTxt = ap.estimated_calls_saved != null ? ` • Hemat ~${ap.estimated_calls_saved} call AI` : "";
          const triageModelTxt = ap.triage_model ? ` • Triage: ${ap.triage_model}` : "";
          return `<div class="eval-setting-item">
          <span class="eval-setting-label">Pemilihan Pair</span>
          <span class="eval-setting-value">AI Hunter + Autopilot (Pool ${ap.pool_fetched ?? cfg.autopilot_pool_size ?? 40} &rarr; ${routes.length} routed${savedTxt})</span>
          <span class="eval-setting-sub"><code>${escapeHtml(preview || "-")}${routes.length > 6 ? ` +${routes.length - 6}` : ""}</code>${escapeHtml(triageModelTxt)}</span>
        </div>`;
        })()
      : pairMode === "AUTO"
      ? (() => {
          const autoData = cfg.auto_selection || {};
          const autoPairs = Array.isArray(autoData.selected) ? autoData.selected : (Array.isArray(cfg.auto_selected_pairs) ? cfg.auto_selected_pairs : []);
          const preview = autoPairs.slice(0, 8).map((p) => `${p.symbol} (${Math.round(p.score)})`).join(", ");
          return `<div class="eval-setting-item">
          <span class="eval-setting-label">Pemilihan Pair</span>
          <span class="eval-setting-value">Auto Opportunity (${autoPairs.length || cfg.top_n_pairs || "-"} pair &bull; AI: ${autoData.ai_ranking_used ? "Aktif" : "Nonaktif"})</span>
          <span class="eval-setting-sub"><code>${escapeHtml(preview || "-")}${autoPairs.length > 8 ? ` +${autoPairs.length - 8}` : ""}</code></span>
        </div>`;
        })()
      : `<div class="eval-setting-item">
          <span class="eval-setting-label">Pemilihan Pair</span>
          <span class="eval-setting-value">Top ${cfg.top_n_pairs ?? "-"} pair</span>
        </div>`;
  const item = (label, value, sub = "") => `
      <div class="eval-setting-item">
        <span class="eval-setting-label">${label}</span>
        <span class="eval-setting-value">${value}</span>
        ${sub ? `<span class="eval-setting-sub">${sub}</span>` : ""}
      </div>`;
  // Volume 24h mengikuti mode pemilihan pair: TOP_N memakai Min/Max, AUTO/AI_AUTOPILOT memakai liquidity floor,
  // CUSTOM melewati filter volume (pair dipilih manual).
  const fmtUsd = (v) => `$${Number(v || 0).toLocaleString("en-US")}`;
  const volumeItem = (pairMode === "AUTO" || pairMode === "AI_AUTOPILOT" || pairMode === "AI_EVENT_DRIVEN")
    ? item("Volume 24h", `<b>Min ${fmtUsd(cfg.auto_pair_min_volume ?? 2000000)}</b>`, `Likuiditas minimum (mode ${pairMode === "AI_EVENT_DRIVEN" ? "AI Event Radar" : pairMode === "AI_AUTOPILOT" ? "AI Hunter + Autopilot" : "Auto Opportunity"}, tanpa batas atas)`)
    : pairMode === "CUSTOM"
      ? item("Volume 24h", "<b>Dilewati</b>", "Mode Pilih Pair Manual tidak memakai filter volume")
      : item("Volume 24h", `<b>${fmtUsd(cfg.min_24h_quote_volume)}</b> – <b>${maxVolStr}</b>`, "Min – Max (mode Top N by Volume)");
  return `
    <div class="eval-settings-box">
      <button type="button" class="eval-settings-toggle" data-eval-settings-toggle aria-expanded="false">
        <span class="eval-settings-toggle-title">
          <span class="eval-settings-caret" aria-hidden="true"></span>
          Settingan Scan Dipakai
        </span>
        <span class="eval-settings-toggle-hint">Tampilkan</span>
      </button>
      <div class="eval-settings-content hidden" data-eval-settings-content>
        <div class="eval-settings-grid">
          ${item("Mode Scan", escapeHtml(cfg.scan_mode || "-"))}
          ${pairItem}
          ${item("Interval Scan", `<b>${cfg.scan_interval_minutes ?? "-"}m</b>`)}
          ${item("Strategi Aktif", `<code>${escapeHtml(stratLabel)}</code>`)}
          ${item("Profil Risiko", `<b>${escapeHtml(cfg.risk_profile || "CONSERVATIVE")}</b>`)}
          ${volumeItem}
          ${item("ATR Range", `<b>${cfg.min_atr_pct ?? "-"}% – ${cfg.max_atr_pct ?? "-"}%</b>`)}
          ${item("Min Confidence", `<b>${cfg.min_confidence ?? "-"}%</b>`)}
          ${item(
            "SL Cooldown per Simbol",
            cfg.sl_cooldown_minutes == null
              ? "-"
              : Number(cfg.sl_cooldown_minutes) > 0
                ? `<b>${cfg.sl_cooldown_minutes} menit</b>`
                : "Nonaktif"
          )}
          ${item(
            "Maks Pair Aktif Searah",
            cfg.max_active_same_direction == null
              ? "-"
              : Number(cfg.max_active_same_direction) > 0
                ? `<b>${cfg.max_active_same_direction} pair</b>`
                : "Tanpa batas"
          )}
          ${item(
            "AI Second-Opinion / Critic",
            cfg.ai_critic_enabled == null
              ? "-"
              : cfg.ai_critic_enabled
                ? `<b style="color: var(--success, #22c55e);">Aktif (${cfg.ai_critic_mode === "BLOCK" ? "BLOKIR" : "SARAN"})</b>`
                : "Nonaktif (OFF)"
          )}
          ${item("MEXC Base URL", `<code>${escapeHtml(cfg.mexc_base_url || "-")}</code>`)}
          ${item("LLM", `Timeout ${cfg.llm_timeout_seconds ?? "-"}s &bull; Concurrency ${cfg.llm_max_concurrency ?? "-"} &bull; MaxTok ${cfg.llm_max_tokens ?? "-"}`)}
          ${btcItem}
        </div>
        <div class="eval-settings-profiles">
          <span class="eval-setting-label">Profil Per-Strategi</span>
          <span class="eval-setting-value"><code>${escapeHtml(formatStrategyProfilesSummary(cfg, fallbackStrategy))}</code></span>
        </div>
      </div>
    </div>`;
}

function setEvalSettingsExpanded(toggle, content, expanded) {
  content.classList.toggle("hidden", !expanded);
  toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
  toggle.classList.toggle("open", expanded);
  const hint = toggle.querySelector(".eval-settings-toggle-hint");
  if (hint) hint.textContent = expanded ? "Sembunyikan" : "Tampilkan";
}

function bindEvalSettingsToggle(container = null, stateKey = "evalSettingsExpanded") {
  const root = container || document.getElementById("eval-modal-summary");
  if (!root) return;
  const toggle = root.querySelector("[data-eval-settings-toggle]");
  const content = root.querySelector("[data-eval-settings-content]");
  if (!toggle || !content) return;
  const expanded = state[stateKey] === true;
  setEvalSettingsExpanded(toggle, content, expanded);
  toggle.addEventListener("click", () => {
    const willShow = content.classList.contains("hidden");
    state[stateKey] = willShow;
    setEvalSettingsExpanded(toggle, content, willShow);
  });
}

function resolveSetupStrategyMeta(setup) {
  const sp = setup.strategy_profile || {};
  const stratObj = (state.strategies || []).find(
    (x) => String(x.name || "").toUpperCase() === String(setup.strategy_used || "").toUpperCase()
  );
  const runTfs = setup.scan_run_settings?.strategy_timeframes || {};
  const runProf = runTfs[setup.strategy_used] || runTfs[String(setup.strategy_used || "").toUpperCase()] || {};
  return {
    holdingPeriod: setup.holding_period || sp.holding_period || stratObj?.holding_period || null,
    tradeStyle: sp.trade_style || stratObj?.trade_style || null,
    htf: runProf.htf || sp.htf || stratObj?.suggested_htf || null,
    ltf: runProf.ltf || sp.ltf || stratObj?.suggested_ltf || null,
    klineLimit: runProf.kline_limit || sp.kline_limit || stratObj?.suggested_kline_limit || null,
    expiryHours: runProf.expiry_hours || sp.expiry_hours || stratObj?.suggested_expiry_hours || null,
  };
}

function stopEvalModalPolling() {
  if (state.evalModalPollTimer) {
    clearInterval(state.evalModalPollTimer);
    state.evalModalPollTimer = null;
  }
  state.evalModalRunId = null;
}

function renderEvalModalProgress(run, progress) {
  const box = document.getElementById("eval-modal-progress");
  if (!box) return;
  if (!run || run.status !== "RUNNING") {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const pct = Math.max(0, Math.min(100, Number(progress?.percent ?? 5)));
  const stageLabel = progress?.stage_label || "Scan sedang berjalan di background...";
  const detail = progress?.detail || "Menunggu pembaruan progres...";
  box.innerHTML = `
    <div class="eval-progress-header">
      <strong>${escapeHtml(stageLabel)}</strong>
      <span class="badge badge-open">${pct}%</span>
    </div>
    <div class="eval-progress-track">
      <div class="eval-progress-fill" style="width: ${pct}%;"></div>
    </div>
    <div class="eval-progress-detail">${escapeHtml(detail)}</div>
  `;
  box.classList.remove("hidden");
}

async function fetchAndRenderScanEvaluations(runId, { preserveFilter = false } = {}) {
  const data = await apiRequest(`/api/scanner/runs/${runId}/evaluations`);
  const r = data.run;
  renderEvalModalProgress(r, data.progress);
  const cfg = r.settings_snapshot || null;
  const settingsHtml = buildScanSettingsHtml(cfg, r.strategy);
  const setupNames = (data.setups || []).map((s) => `${s.symbol} (${s.decision} ${s.strategy_used})`).join(", ");
  const startedTxt = r.started_at ? formatJakartaDateTime(r.started_at, true) : "-";
  const finishedTxt = r.finished_at ? formatJakartaDateTime(r.finished_at, true) : "-";
  document.getElementById("eval-modal-summary").innerHTML = `
    <div class="eval-summary-row"><strong>Status:</strong> <span class="badge ${r.status === "FAILED" ? "badge-hit-sl" : r.status === "COMPLETED" ? "badge-hit-tp" : r.status === "CANCELLED" ? "badge-expired" : "badge-open"}">${r.status}</span> &bull; <strong>Model:</strong> ${escapeHtml(r.llm_provider || "-")} / ${escapeHtml(r.llm_model || "-")}</div>
    <div class="eval-summary-row"><strong>Waktu:</strong> Mulai ${escapeHtml(startedTxt)} &bull; Selesai ${escapeHtml(finishedTxt)}</div>
    <div class="eval-summary-metrics">
      <div class="eval-metric"><span>Top Pair</span><b>${r.top_pairs_count ?? "-"}</b></div>
      <div class="eval-metric"><span>Lolos Pre-filter</span><b>${r.prefiltered_count ?? "-"}</b></div>
      <div class="eval-metric"><span>Dianalisis AI</span><b>${r.ai_analyzed_count ?? "-"}</b></div>
      <div class="eval-metric"><span>Setup Masuk</span><b>${r.setups_created_count ?? "-"}</b></div>
    </div>
    ${buildQuietModeRunHtml(cfg)}
    ${settingsHtml}
    ${setupNames ? `<div class="eval-summary-row"><strong>Setup Terbuat:</strong> ${escapeHtml(setupNames)}</div>` : ""}
    ${r.error_message ? `<div class="eval-summary-row text-red"><strong>Error:</strong> ${escapeHtml(r.error_message)}</div>` : ""}
  `;
  bindEvalSettingsToggle();
  const setupRows = (data.setups || []).map((s) => ({
    is_setup: true,
    setup_obj: s,
    symbol: s.symbol,
    strategy_used: s.strategy_used,
    raw_decision: s.decision,
    confidence: s.confidence,
    rejection_reason: `MASUK SETUP (${s.status}) • E: ${fmtPrice(s.entry_price)} | SL: ${fmtPrice(s.stop_loss)} | TP: ${fmtPrice(s.take_profit)} | R:R ${Number(s.risk_reward_ratio).toFixed(2)} — ${s.rationale}`,
  }));
  const evalOnlyRows = (data.evaluations || []).map((e) => ({ ...e, is_setup: false }));
  state.evalRows = [...setupRows, ...evalOnlyRows];
  if (!preserveFilter) {
    state.evalFilter = "ALL";
    document.querySelectorAll("#eval-filter-tabs .tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.evalFilter === "ALL");
    });
  }
  renderEvalTable();
  return r;
}

async function openScanEvaluationsModal(runId) {
  stopEvalModalPolling();
  state.evalSettingsExpanded = false;
  state.evalModalRunId = runId;
  const modal = document.getElementById("scan-eval-modal");
  modal.classList.remove("hidden");
  document.getElementById("eval-modal-title").textContent = `Detail Evaluasi Scan #${runId}`;
  document.getElementById("eval-modal-progress")?.classList.add("hidden");
  document.getElementById("eval-modal-summary").textContent = "Memuat data evaluasi...";
  document.getElementById("eval-modal-tbody").innerHTML =
    `<tr><td colspan="5" class="empty-cell">Memuat...</td></tr>`;

  try {
    const r = await fetchAndRenderScanEvaluations(runId);
    if (r.status === "RUNNING") {
      state.evalModalPollTimer = setInterval(async () => {
        if (state.evalModalRunId !== runId || modal.classList.contains("hidden")) {
          stopEvalModalPolling();
          return;
        }
        try {
          const latestRun = await fetchAndRenderScanEvaluations(runId, { preserveFilter: true });
          if (latestRun.status !== "RUNNING") {
            stopEvalModalPolling();
            await Promise.all([loadHealthAndStatus(), loadSetups(), loadAnalytics()]);
          }
        } catch (_) {
          // Keep polling quietly on transient errors
        }
      }, 1500);
    }
  } catch (err) {
    const isNotFound = /404|tidak ditemukan|not found/i.test(String(err?.message || ""));
    document.getElementById("eval-modal-summary").textContent = isNotFound
      ? "Data riwayat scan ini telah dihapus (pruned). Data Trade Setup & evaluasi performa tetap tersimpan utuh."
      : err.message;
    document.getElementById("eval-modal-tbody").innerHTML =
      `<tr><td colspan="5" class="empty-cell">${isNotFound ? "Riwayat scan telah dibersihkan (pruned)." : "Gagal memuat detail evaluasi."}</td></tr>`;
  }
}

function renderEvalTable() {
  const filtered = state.evalRows.filter((e) => {
    if (state.evalFilter === "ALL") return true;
    if (state.evalFilter === "SETUP") return e.is_setup === true;
    if (e.is_setup) return false;
    if (state.evalFilter === "REJECTED") {
      return e.raw_decision === "LONG" || e.raw_decision === "SHORT";
    }
    return e.raw_decision === state.evalFilter;
  });

  const tbody = document.getElementById("eval-modal-tbody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">Tidak ada catatan evaluasi untuk filter ini.</td></tr>`;
    return;
  }
  tbody.innerHTML = filtered
    .map((e) => {
      const badgeCls = e.is_setup
        ? e.raw_decision === "LONG"
          ? "badge-long"
          : "badge-short"
        : e.raw_decision === "ERROR"
          ? "badge-hit-sl"
          : "badge-neutral";
      const setupTag = e.is_setup ? ' <span class="badge badge-hit-tp">SETUP</span>' : "";
      const rowCls = e.is_setup ? ' class="active-model-row"' : "";
      return `
      <tr${rowCls}${e.is_setup ? ` data-eval-setup-id="${e.setup_obj.id}" title="Klik untuk lihat chart setup ini"` : ""}>
        <td><strong>${e.symbol}</strong></td>
        <td>${e.strategy_used}</td>
        <td><span class="badge ${badgeCls}">${e.raw_decision}</span>${setupTag}</td>
        <td>${e.confidence !== null && e.confidence !== undefined ? `${e.confidence}%` : "-"}</td>
        <td>${e.rejection_reason}</td>
      </tr>`;
    })
    .join("");

  tbody.querySelectorAll("tr[data-eval-setup-id]").forEach((tr) => {
    tr.addEventListener("click", () => {
      const sid = Number(tr.dataset.evalSetupId);
      const found = state.evalRows.find((r) => r.is_setup && r.setup_obj.id === sid);
      if (found) {
        stopEvalModalPolling();
        document.getElementById("scan-eval-modal").classList.add("hidden");
        switchMainView("scanner");
        selectSetup(found.setup_obj);
        document.getElementById("candlestick-chart")?.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    });
  });
}

function getTodayJakartaYmd() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: JAKARTA_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

function shiftYmd(ymd, deltaDays) {
  const [y, m, d] = ymd.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + deltaDays));
  return dt.toISOString().slice(0, 10);
}

function formatYmdDisplay(ymd) {
  if (!ymd) return "-";
  const [y, m, d] = ymd.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.toLocaleDateString("en-US", { timeZone: "UTC", month: "short", day: "numeric", year: "numeric" });
}

function computeRangePreset(preset) {
  const today = getTodayJakartaYmd();
  const [y, m] = today.split("-").map(Number);
  if (preset === "today") {
    return { startDate: today, endDate: today };
  }
  if (preset === "last_7d") {
    return { startDate: shiftYmd(today, -6), endDate: today };
  }
  if (preset === "this_month") {
    return { startDate: `${y}-${String(m).padStart(2, "0")}-01`, endDate: today };
  }
  if (preset === "last_month") {
    const prevLast = new Date(Date.UTC(y, m - 1, 0));
    const py = prevLast.getUTCFullYear();
    const pm = prevLast.getUTCMonth() + 1;
    const pd = prevLast.getUTCDate();
    return {
      startDate: `${py}-${String(pm).padStart(2, "0")}-01`,
      endDate: `${py}-${String(pm).padStart(2, "0")}-${String(pd).padStart(2, "0")}`,
    };
  }
  if (preset === "last_3m") {
    const startDt = new Date(Date.UTC(y, m - 3, 1));
    return {
      startDate: startDt.toISOString().slice(0, 10),
      endDate: today,
    };
  }
  return { startDate: null, endDate: null };
}

function createDateRangePicker(cfg) {
  const rs = {
    preset: cfg.defaultPreset || "this_month",
    startDate: null,
    endDate: null,
    leftMonth: null,
    pendingStart: null,
    hoverDate: null,
  };

  const syncLeftMonth = () => {
    const ref = rs.endDate || rs.startDate || getTodayJakartaYmd();
    const [y, m] = ref.split("-").map(Number);
    const leftDt = new Date(Date.UTC(y, m - 2, 1));
    rs.leftMonth = { year: leftDt.getUTCFullYear(), month: leftDt.getUTCMonth() };
  };

  const renderUI = () => {
    const labelEl = document.getElementById(cfg.labelId);
    const popTextEl = document.getElementById(cfg.popTextId);
    const hintEl = document.getElementById(cfg.hintId);
    let txt = "Semua Waktu";
    if (rs.pendingStart) {
      txt = `${formatYmdDisplay(rs.pendingStart)}  \u2192  Pilih tgl akhir...`;
    } else if (rs.startDate && rs.endDate) {
      txt = `${formatYmdDisplay(rs.startDate)}  \u2192  ${formatYmdDisplay(rs.endDate)}`;
    }
    if (labelEl && !rs.pendingStart) labelEl.textContent = txt;
    if (popTextEl) popTextEl.textContent = txt;
    if (hintEl) {
      hintEl.textContent = rs.pendingStart
        ? "Klik tanggal kedua untuk menerapkan rentang."
        : "Klik tanggal mulai lalu klik tanggal akhir.";
    }
    document.querySelectorAll(`[${cfg.presetAttr}]`).forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute(cfg.presetAttr) === rs.preset);
    });
  };

  const closePopover = () => {
    const pop = document.getElementById(cfg.popoverId);
    const trigger = document.getElementById(cfg.triggerId);
    rs.pendingStart = null;
    rs.hoverDate = null;
    if (pop) pop.classList.add("hidden");
    if (trigger) trigger.setAttribute("aria-expanded", "false");
    renderUI();
  };

  const renderCalendars = () => {
    const grid = document.getElementById(cfg.gridId);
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
        const isOutside = dt.getUTCMonth() !== monthIdx;
        const isStart = rangeMin && ymd === rangeMin;
        const isEnd = rangeMax && ymd === rangeMax;
        const inRange = rangeMin && rangeMax && ymd > rangeMin && ymd < rangeMax;
        const isToday = ymd === today;
        const cls = [
          "cal-day",
          isOutside ? "is-outside" : "",
          inRange ? "in-range" : "",
          isStart ? "is-start" : "",
          isEnd ? "is-end" : "",
          isToday ? "is-today" : "",
        ]
          .filter(Boolean)
          .join(" ");
        cells.push(`<button type="button" class="${cls}" data-cal-ymd="${ymd}">${dt.getUTCDate()}</button>`);
      }

      const leftBtn =
        navKind === "prev"
          ? `<button type="button" class="cal-nav-btn" data-cal-nav="prev" title="Bulan sebelumnya">&lsaquo;</button>`
          : `<span></span>`;
      const rightBtn =
        navKind === "next"
          ? `<button type="button" class="cal-nav-btn" data-cal-nav="next" title="Bulan berikutnya">&rsaquo;</button>`
          : `<span></span>`;

      return `
        <div class="cal-month">
          <div class="cal-month-head">
            ${leftBtn}
            <span>${monthTitle}</span>
            ${rightBtn}
          </div>
          <div class="cal-weekdays">
            <span>Su</span><span>Mo</span><span>Tu</span><span>We</span><span>Th</span><span>Fr</span><span>Sa</span>
          </div>
          <div class="cal-days">${cells.join("")}</div>
        </div>`;
    };

    const ly = rs.leftMonth.year;
    const lm = rs.leftMonth.month;
    const rightDt = new Date(Date.UTC(ly, lm + 1, 1));
    grid.innerHTML =
      renderMonth(ly, lm, "prev") +
      renderMonth(rightDt.getUTCFullYear(), rightDt.getUTCMonth(), "next");

    grid.querySelector('[data-cal-nav="prev"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      const d = new Date(Date.UTC(ly, lm - 1, 1));
      rs.leftMonth = { year: d.getUTCFullYear(), month: d.getUTCMonth() };
      renderCalendars();
    });
    grid.querySelector('[data-cal-nav="next"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      const d = new Date(Date.UTC(ly, lm + 1, 1));
      rs.leftMonth = { year: d.getUTCFullYear(), month: d.getUTCMonth() };
      renderCalendars();
    });

    grid.querySelectorAll("button[data-cal-ymd]").forEach((btn) => {
      btn.addEventListener("mouseenter", () => {
        if (rs.pendingStart) {
          rs.hoverDate = btn.dataset.calYmd;
          grid.querySelectorAll("button[data-cal-ymd]").forEach((dBtn) => {
            const ymd = dBtn.dataset.calYmd;
            const lo = rs.pendingStart <= rs.hoverDate ? rs.pendingStart : rs.hoverDate;
            const hi = rs.pendingStart <= rs.hoverDate ? rs.hoverDate : rs.pendingStart;
            dBtn.classList.toggle("is-start", ymd === lo);
            dBtn.classList.toggle("is-end", ymd === hi);
            dBtn.classList.toggle("in-range", ymd > lo && ymd < hi);
          });
        }
      });
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const clicked = btn.dataset.calYmd;
        if (!rs.pendingStart) {
          rs.pendingStart = clicked;
          rs.hoverDate = clicked;
          renderUI();
          renderCalendars();
        } else {
          const s = rs.pendingStart <= clicked ? rs.pendingStart : clicked;
          const en = rs.pendingStart <= clicked ? clicked : rs.pendingStart;
          rs.pendingStart = null;
          rs.hoverDate = null;
          rs.preset = "custom";
          rs.startDate = s;
          rs.endDate = en;
          renderUI();
          renderCalendars();
          closePopover();
          if (cfg.onChange) cfg.onChange();
        }
      });
    });
  };

  const applyPreset = (preset, shouldFetch = true) => {
    const { startDate, endDate } = computeRangePreset(preset);
    rs.preset = preset;
    rs.startDate = startDate;
    rs.endDate = endDate;
    rs.pendingStart = null;
    rs.hoverDate = null;
    syncLeftMonth();
    renderUI();
    renderCalendars();
    if (shouldFetch && cfg.onChange) cfg.onChange();
  };

  const wire = () => {
    const wrap = document.getElementById(cfg.wrapId);
    const trigger = document.getElementById(cfg.triggerId);
    const pop = document.getElementById(cfg.popoverId);
    if (!wrap || !trigger || !pop) return;

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = pop.classList.contains("hidden");
      if (willOpen) {
        syncLeftMonth();
        renderUI();
        renderCalendars();
        pop.classList.remove("hidden");
        trigger.setAttribute("aria-expanded", "true");
      } else {
        closePopover();
      }
    });

    document.getElementById(cfg.closeBtnId)?.addEventListener("click", (e) => {
      e.stopPropagation();
      closePopover();
    });

    document.getElementById(cfg.clearBtnId)?.addEventListener("click", (e) => {
      e.stopPropagation();
      applyPreset("all", true);
      closePopover();
    });

    document.querySelectorAll(`[${cfg.presetAttr}]`).forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        applyPreset(btn.getAttribute(cfg.presetAttr) || cfg.defaultPreset, true);
        closePopover();
      });
    });

    document.addEventListener("click", (e) => {
      if (!wrap.contains(e.target) && !pop.classList.contains("hidden")) {
        closePopover();
      }
    });
  };

  return {
    getRange: () => ({ startDate: rs.startDate, endDate: rs.endDate, preset: rs.preset }),
    applyPreset,
    wire,
  };
}

const dashRangePicker = createDateRangePicker({
  defaultPreset: "this_month",
  wrapId: "dash-range-wrap",
  triggerId: "btn-dash-range",
  popoverId: "dash-range-popover",
  labelId: "dash-range-label",
  popTextId: "dash-popover-selected-text",
  hintId: "dash-cal-hint",
  gridId: "dash-cal-grid",
  closeBtnId: "btn-cal-close",
  clearBtnId: "btn-cal-clear",
  presetAttr: "data-range-preset",
  onChange: () => loadAnalytics(),
});

const setupsRangePicker = createDateRangePicker({
  defaultPreset: "today",
  wrapId: "setups-range-wrap",
  triggerId: "btn-setups-range",
  popoverId: "setups-range-popover",
  labelId: "setups-range-label",
  popTextId: "setups-popover-selected-text",
  hintId: "setups-cal-hint",
  gridId: "setups-cal-grid",
  closeBtnId: "btn-setups-cal-close",
  clearBtnId: "btn-setups-cal-clear",
  presetAttr: "data-setups-preset",
  onChange: () => {
    state.setupsPage = 1;
    loadSetups();
  },
});

const runsRangePicker = createDateRangePicker({
  defaultPreset: "this_month",
  wrapId: "runs-range-wrap",
  triggerId: "btn-runs-range",
  popoverId: "runs-range-popover",
  labelId: "runs-range-label",
  popTextId: "runs-popover-selected-text",
  hintId: "runs-cal-hint",
  gridId: "runs-cal-grid",
  closeBtnId: "btn-runs-cal-close",
  clearBtnId: "btn-runs-cal-clear",
  presetAttr: "data-runs-preset",
  onChange: () => {
    state.runsPage = 1;
    loadScanRuns();
  },
});

function syncIncludeBepToggleUi() {
  const toggleEl = document.getElementById("toggle-include-bep");
  if (!toggleEl) return;
  const active = Boolean(state.includeBepInWinRate);
  toggleEl.checked = active;
  const labelWrap = toggleEl.closest(".kpi-bep-toggle");
  if (labelWrap) labelWrap.classList.toggle("is-active", active);
}

async function loadAnalytics() {
  const { startDate, endDate } = dashRangePicker.getRange();
  const params = new URLSearchParams();
  if (startDate) params.set("start_date", startDate);
  if (endDate) params.set("end_date", endDate);
  if (startDate || endDate) params.set("tz_offset", "-420");
  const qs = params.toString();
  const data = await apiRequest(`/api/analytics/strategies${qs ? `?${qs}` : ""}`);
  state.analyticsData = data;
  renderAnalytics(data, { redrawChart: true });
}

let _dashExportInProgress = false;

async function exportDashboardSetupsCsv() {
  if (_dashExportInProgress) return;
  const btn = document.getElementById("btn-dash-export-csv");
  const labelEl = document.getElementById("dash-export-csv-label");
  const spinnerEl = btn ? btn.querySelector(".dash-export-spinner") : null;

  _dashExportInProgress = true;
  if (btn) {
    btn.disabled = true;
    btn.classList.add("is-loading");
    btn.setAttribute("aria-busy", "true");
  }
  if (spinnerEl) spinnerEl.classList.remove("hidden");
  if (labelEl) labelEl.textContent = "Mengunduh CSV...";

  try {
    const { startDate, endDate } = dashRangePicker.getRange();
    const params = new URLSearchParams();
    if (startDate) params.set("start_date", startDate);
    if (endDate) params.set("end_date", endDate);
    params.set("tz_offset", "-420");

    const headers = {};
    const token = getAuthToken();
    if (token) headers.Authorization = `Bearer ${token}`;

    const resp = await fetch(`${API_BASE}/api/analytics/setups/export.csv?${params.toString()}`, {
      method: "GET",
      headers,
      referrerPolicy: "no-referrer",
    });

    if (resp.status === 401) {
      clearAuthSession();
      showLoginOverlay("Sesi login berakhir atau tidak valid. Silakan masuk kembali.");
      throw new Error("Unauthorized. Silakan login terlebih dahulu.");
    }
    if (!resp.ok) {
      let errMsg = `Gagal export CSV (HTTP ${resp.status})`;
      try {
        const errData = await resp.json();
        if (errData && errData.detail) errMsg = String(errData.detail);
      } catch (_ignored) {}
      throw new Error(errMsg);
    }

    const rowCountHeader = resp.headers.get("X-Export-Row-Count");
    const rowCount = rowCountHeader !== null ? Number(rowCountHeader) : null;
    const disposition = resp.headers.get("Content-Disposition") || "";
    const fnMatch = disposition.match(/filename="?([^"]+)"?/i);
    const filename = fnMatch && fnMatch[1] ? fnMatch[1] : "mexc_setups.csv";

    const blob = await resp.blob();
    const downloadUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = downloadUrl;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(downloadUrl), 1500);

    if (Number.isFinite(rowCount)) {
      showToast(`Berhasil export ${rowCount} setup ke ${filename}`);
    } else {
      showToast(`Berhasil export data setup ke ${filename}`);
    }
  } catch (err) {
    showToast(err.message || "Gagal mengunduh file CSV.", true);
  } finally {
    _dashExportInProgress = false;
    if (btn) {
      btn.disabled = false;
      btn.classList.remove("is-loading");
      btn.removeAttribute("aria-busy");
    }
    if (spinnerEl) spinnerEl.classList.add("hidden");
    if (labelEl) labelEl.textContent = "Export CSV";
  }
}

function renderAnalytics(data, { redrawChart = true } = {}) {
  if (!data) return;
  const includeBep = Boolean(state.includeBepInWinRate);
  syncIncludeBepToggleUi();

  const openWait = data.total_open_waiting_count ?? 0;
  const entryHit = data.total_entry_hit_active_count ?? 0;
  const extendedAct = data.total_extended_active_count ?? 0;
  const manualTaken = data.total_manual_taken_count ?? 0;

  document.getElementById("kpi-total").textContent = data.total_setups;
  const totalSub = document.getElementById("kpi-total-sub");
  if (totalSub) {
    const expClean = data.total_expired_clean_count ?? 0;
    const expMissed = data.total_expired_after_missed_tp_count ?? 0;
    totalSub.innerHTML =
      `Avg R:R: <b>${data.overall_avg_rr.toFixed(2)}x</b> &bull; BEP: <b>${data.total_bep_count ?? 0}</b> &bull; ` +
      `Expired: <b>${data.total_expired_count ?? 0}</b> <span class="subtitle-sm">(Biasa:${expClean} / Setelah TP No Entry:${expMissed})</span> &bull; ` +
      `Skip: <b>${data.total_skipped_count ?? 0}</b>`;
  }

  document.getElementById("kpi-open").textContent = data.open_count;
  const openSub = document.getElementById("kpi-open-sub");
  if (openSub) {
    openSub.innerHTML = `Menunggu: <b>${openWait}</b> &bull; Entry Hit: <b>${entryHit}</b> &bull; Extended: <b>${extendedAct}</b> &bull; Taken: <b>${manualTaken}</b>`;
  }

  const overallWr = computeWinRateStats(
    data.total_tp_count ?? 0,
    data.total_sl_count ?? 0,
    data.total_bep_count ?? 0,
    includeBep
  );
  document.getElementById("kpi-winrate").textContent = `${overallWr.pct}%`;
  const wrSub = document.getElementById("kpi-winrate-sub");
  if (wrSub) {
    const tpAuto = data.total_hit_tp_auto_count ?? 0;
    const tpClosed = data.total_closed_manual_tp_count ?? 0;
    const slAuto = data.total_hit_sl_auto_count ?? 0;
    const slClosed = data.total_closed_manual_cl_count ?? 0;
    const winBreakdown = includeBep
      ? `TP:${tpAuto} / ClTP:${tpClosed} / BEP:${overallWr.bep}`
      : `TP:${tpAuto} / ClTP:${tpClosed}`;
    wrSub.innerHTML =
      `Win: <b>${overallWr.wins}</b> <span class="subtitle-sm">(${winBreakdown})</span> &bull; ` +
      `Loss: <b>${overallWr.sl}</b> <span class="subtitle-sm">(SL:${slAuto} / ClCL:${slClosed})</span>`;
  }

  const noEntryEl = document.getElementById("kpi-no-entry");
  if (noEntryEl) {
    noEntryEl.textContent = `${data.total_sl_no_entry_count ?? 0} / ${data.total_tp_no_entry_count ?? 0}`;
  }
  const noEntrySub = document.getElementById("kpi-no-entry-sub");
  if (noEntrySub) {
    noEntrySub.innerHTML = `<span class="text-red">SL No Entry: <b>${data.total_sl_no_entry_count ?? 0}</b></span> &bull; <span class="text-green">TP No Entry: <b>${data.total_tp_no_entry_count ?? 0}</b></span>`;
  }

  const breakdownEl = document.getElementById("dash-active-breakdown");
  if (breakdownEl) {
    const activeTotal = Math.max(1, data.open_count || 0);
    const items = [
      {
        badgeCls: "badge-open",
        code: "OPEN",
        label: "Menunggu Entry",
        desc: "Harga belum menyentuh Entry",
        count: openWait,
        color: "#1877f2",
      },
      {
        badgeCls: "badge-entry-hit",
        code: "ENTRY_HIT",
        label: "Sudah Entry (Sistem)",
        desc: "Berjalan menuju TP atau SL",
        count: entryHit,
        color: "#0284c7",
      },
      {
        badgeCls: "badge-extended",
        code: "EXTENDED",
        label: "Expiry Diperpanjang",
        desc: "Tambahan waktu pantau strategi",
        count: extendedAct,
        color: "#0f766e",
      },
      {
        badgeCls: "badge-manual",
        code: "TAKEN",
        label: "Diambil Manual",
        desc: "Dieksekusi manual & dipantau Tracker",
        count: manualTaken,
        color: "#7c3aed",
      },
    ];
    breakdownEl.innerHTML = items
      .map((it) => {
        const pct = data.open_count > 0 ? Math.round((it.count / activeTotal) * 100) : 0;
        return `
          <div class="active-breakdown-row">
            <div class="active-breakdown-head">
              <div><span class="badge ${it.badgeCls}">${it.code}</span> <strong>${it.label}</strong></div>
              <strong>${it.count}</strong>
            </div>
            <div class="active-breakdown-track">
              <div class="active-breakdown-fill" style="width:${pct}%; background:${it.color};"></div>
            </div>
            <div class="active-breakdown-meta">${it.desc}</div>
          </div>`;
      })
      .join("");
  }

  const detailTbody = document.getElementById("dashboard-strategy-tbody");
  if (detailTbody) {
    detailTbody.innerHTML = data.strategies
      .map((s) => {
        const sWr = computeWinRateStats(s.hit_tp_count, s.hit_sl_count, s.bep_count ?? 0, includeBep);
        const bepBadgeTip = includeBep
          ? "BEP = Break-Even Point (Kena SL-BEP, 0 Loss, saat ini dihitung sebagai Win pada Win Rate)"
          : "BEP = Break-Even Point (Kena SL-BEP, 0 Loss, tidak masuk hitungan Win Rate)";
        const wrDetailTip = includeBep
          ? `Jumlah Win (${sWr.wins} = TP/ClTP ${sWr.tp} + BEP ${sWr.bep}) dari total trade selesai yang Sudah Entry (${sWr.decided} = Win + BEP + Loss)`
          : `Jumlah Win (${sWr.wins}) dari total trade selesai yang Sudah Entry (${sWr.decided} = Win + Loss)`;
        return `
        <tr>
          <td>
            <strong>${escapeHtml(s.strategy_used)}</strong>
            <div class="subtitle-sm">Total: <b>${s.total_setups}</b> setup</div>
          </td>
          <td>
            <b>${s.open_count}</b>
            <div class="subtitle-sm">
              <span title="O = OPEN (Menunggu harga menyentuh Entry)" style="cursor:help;">O:${s.open_waiting_count ?? 0}</span>
              <span title="H = ENTRY_HIT (Sudah menyentuh Entry otomatis, sedang menuju TP/SL)" style="cursor:help;">H:${s.entry_hit_active_count ?? 0}</span>
              <span title="E = EXTENDED (Batas expiry diperpanjang sesuai strategi)" style="cursor:help;">E:${s.extended_active_count ?? 0}</span>
              <span title="T = MANUAL_TAKEN (Diambil manual &amp; tetap dipantau Tracker)" style="cursor:help;">T:${s.manual_taken_count ?? 0}</span>
            </div>
          </td>
          <td class="text-green">
            <b>${s.hit_tp_count}</b>
            <div class="subtitle-sm">
              <span title="HIT = HIT_TP (Kena Take Profit otomatis oleh Tracker)" style="cursor:help;">HIT:${s.hit_tp_auto_count ?? 0}</span>
              <span title="Cl = CLOSED_MANUAL_TP (Ditutup manual dengan Take Profit)" style="cursor:help;">Cl:${s.closed_manual_tp_count ?? 0}</span>
            </div>
          </td>
          <td class="text-red">
            <b>${s.hit_sl_count}</b>
            <div class="subtitle-sm">
              <span title="HIT = HIT_SL (Kena Stop Loss otomatis oleh Tracker)" style="cursor:help;">HIT:${s.hit_sl_auto_count ?? 0}</span>
              <span title="Cl = CLOSED_MANUAL_CL (Ditutup manual dengan Cut Loss)" style="cursor:help;">Cl:${s.closed_manual_cl_count ?? 0}</span>
            </div>
          </td>
          <td>
            <span class="badge badge-expired" title="SL No Entry = Harga langsung jebol Stop Loss sebelum menyentuh Limit Entry">SL: ${s.sl_no_entry_count ?? 0}</span>
            <span class="badge badge-missed-tp" title="TP No Entry = Harga sudah tembus Take Profit duluan tanpa menyentuh Limit Entry">TP: ${s.tp_no_entry_count ?? 0}</span>
          </td>
          <td>
            <span class="badge badge-bep" title="${bepBadgeTip}" style="cursor:help;">BEP: ${s.bep_count ?? 0}</span>
            <div class="subtitle-sm">
              <span title="Exp = EXPIRED total (Biasa + setelah TP No Entry)" style="cursor:help;">Exp: ${s.expired_count}</span> &bull;
              <span title="Expired tanpa pernah menyentuh Entry maupun TP" style="cursor:help;">Biasa: ${s.expired_clean_count ?? 0}</span> &bull;
              <span title="Expired setelah harga sempat tembus TP tanpa menyentuh Entry" style="cursor:help;">TP No Entry: ${s.expired_after_missed_tp_count ?? 0}</span> &bull;
              <span title="Skip = MANUAL_SKIPPED (Ditandai manual untuk dilewati)" style="cursor:help;">Skip: ${s.manual_skipped_count}</span>
            </div>
          </td>
          <td>
            <b>${sWr.pct}%</b> <small class="subtitle-sm" title="${wrDetailTip}" style="cursor:help;">(${sWr.wins}/${sWr.decided})</small>
            <div class="subtitle-sm" title="Rata-rata Risk-to-Reward Ratio dari seluruh setup strategi ini" style="cursor:help;">R:R <b>${Number(s.avg_rr).toFixed(2)}x</b></div>
          </td>
        </tr>`;
      })
      .join("");
  }

  if (redrawChart) {
    const palette = getChartThemePalette();
    const ctx = document.getElementById("strategyChart").getContext("2d");
    if (state.strategyChart) state.strategyChart.destroy();
    state.strategyChart = new Chart(ctx, {
      type: "bar",
      data: {
        labels: data.strategies.map((s) => s.strategy_used),
        datasets: [
          { label: "Win (TP + Closed TP)", data: data.strategies.map((s) => s.hit_tp_count), backgroundColor: "#16a34a" },
          { label: "Loss (SL + Closed CL)", data: data.strategies.map((s) => s.hit_sl_count), backgroundColor: "#e41e3f" },
          { label: "BEP (Break-Even)", data: data.strategies.map((s) => s.bep_count ?? 0), backgroundColor: "#0ea5e9" },
          { label: "Aktif", data: data.strategies.map((s) => s.open_count), backgroundColor: "#1877f2" },
          { label: "No Entry (SL/TP)", data: data.strategies.map((s) => (s.sl_no_entry_count ?? 0) + (s.tp_no_entry_count ?? 0)), backgroundColor: "#f97316" },
          { label: "Expired", data: data.strategies.map((s) => s.expired_count), backgroundColor: "#eab308" },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: palette.legendText, boxWidth: 12 } } },
        scales: {
          x: { ticks: { color: palette.text }, grid: { color: palette.chartJsGrid } },
          y: { beginAtZero: true, ticks: { color: palette.text, precision: 0 }, grid: { color: palette.chartJsGrid } },
        },
      },
    });
  }
}

const ACTIVE_STATUS_SET = new Set(["OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN"]);

function switchStatusTab(targetStatus) {
  const clean = targetStatus || "ALL";
  state.statusFilter = clean;
  document.querySelectorAll("#status-tabs .tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.status === clean);
  });
}

function updateStatusTabCounts(counts = {}) {
  document.querySelectorAll("#status-tabs .tab-count[data-count-for]").forEach((badgeEl) => {
    const key = badgeEl.dataset.countFor;
    const val = Object.prototype.hasOwnProperty.call(counts, key) ? counts[key] : 0;
    badgeEl.textContent = String(val ?? 0);
  });
}

function closeStatusNoteModal() {
  document.getElementById("status-note-modal")?.classList.add("hidden");
}

function openStatusNoteModal(setup) {
  const modal = document.getElementById("status-note-modal");
  const titleEl = document.getElementById("status-note-modal-title");
  const metaEl = document.getElementById("status-note-modal-meta");
  const bodyEl = document.getElementById("status-note-modal-body");
  if (!modal || !titleEl || !metaEl || !bodyEl) return;

  const tr = getLatestTransition(setup);
  const dirBadgeCls = setup.decision === "LONG" ? "badge-long" : "badge-short";
  titleEl.innerHTML = `Detail Status &mdash; ${escapeHtml(setup.symbol || "-")} <span class="badge ${dirBadgeCls}" style="margin-left:6px;vertical-align:middle;">${escapeHtml(setup.decision || "-")}</span>`;

  if (tr) {
    const fromPart = tr.fromStatus && tr.fromStatus !== tr.toStatus ? `${escapeHtml(tr.fromStatus)} &rarr; ` : "";
    const toLabel = tr.event === "TP_BEFORE_ENTRY" && tr.toStatus === "OPEN" ? "TP NO ENTRY" : tr.toStatus;
    const atTxt = tr.at ? formatJakartaDateTime(tr.at) : "-";
    const relTxt = tr.at ? formatRelativeTimeId(tr.at) : "";
    metaEl.innerHTML = `<strong>${fromPart}${escapeHtml(toLabel)}</strong> &bull; <span>${escapeHtml(atTxt)}${relTxt ? ` (${escapeHtml(relTxt)})` : ""}</span>`;
    bodyEl.textContent = String(tr.note || "-").trim();
  } else {
    metaEl.textContent = `Status: ${setup.status || "-"}`;
    bodyEl.textContent = "-";
  }

  modal.classList.remove("hidden");
  if (!modal.dataset.boundClose) {
    modal.dataset.boundClose = "1";
    document.getElementById("btn-close-status-note-modal")?.addEventListener("click", closeStatusNoteModal);
    document.getElementById("btn-ok-status-note-modal")?.addEventListener("click", closeStatusNoteModal);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeStatusNoteModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !modal.classList.contains("hidden")) closeStatusNoteModal();
    });
  }
}

function getLatestTransition(setup) {
  const hist = Array.isArray(setup.status_history) ? setup.status_history : [];
  let lastIdx = -1;
  for (let i = 0; i < hist.length; i++) {
    if (hist[i] && hist[i].event && hist[i].event !== "CREATED") {
      lastIdx = i;
    }
  }
  if (lastIdx >= 0) {
    const ev = hist[lastIdx];
    const prev = lastIdx > 0 && hist[lastIdx - 1] ? hist[lastIdx - 1] : null;
    return {
      fromStatus: (prev && prev.status) || "OPEN",
      toStatus: ev.status || setup.status,
      event: ev.event,
      note: ev.note || "",
      price: ev.price ?? null,
      at: ev.at || setup.updated_at,
    };
  }
  if (setup.status !== "OPEN" || setup.entry_hit_at || setup.missed_tp_at) {
    return {
      fromStatus: setup.entry_hit_at && ["HIT_TP", "HIT_SL", "BEP", "EXPIRED"].includes(setup.status) ? "ENTRY_HIT" : "OPEN",
      toStatus: setup.status,
      event: setup.missed_tp_at && setup.status === "OPEN" ? "TP_BEFORE_ENTRY" : setup.status,
      note: "",
      price: setup.resolved_price ?? setup.missed_tp_price ?? null,
      at: setup.resolved_at || setup.manual_action_at || setup.entry_hit_at || setup.missed_tp_at || setup.updated_at,
    };
  }
  return null;
}

const NEW_SETUP_WINDOW_MS = 180000;

// Setup yang baru dibuat oleh run scan (created_at masih dalam jendela waktu "baru").
function isRecentlyCreatedSetup(setup) {
  const created = parseBackendUtcDate(setup.created_at);
  if (!created) return false;
  const age = Date.now() - created.getTime();
  return age >= 0 && age < NEW_SETUP_WINDOW_MS;
}

function isRecentlyChangedSetup(setup) {
  const nowMs = Date.now();
  const live = state.justChangedSetups[setup.id];
  if (live && nowMs - live.atMs < 180000) return true;
  // Setup baru dari scan: tetap ditandai setelah refresh halaman selama masih baru.
  if (isRecentlyCreatedSetup(setup)) return true;
  const tr = getLatestTransition(setup);
  if (!tr || !tr.at) return false;
  const evDate = parseBackendUtcDate(tr.at);
  return evDate ? nowMs - evDate.getTime() < 120000 : false;
}

async function focusSetupFromTransition(changeItem) {
  if (!changeItem || !changeItem.setup_id) return;
  const newStatus = changeItem.to_status || "ALL";
  const hiddenByTab =
    state.statusFilter !== "ALL" &&
    state.statusFilter !== newStatus &&
    !(state.statusFilter === "ACTIVE" && ACTIVE_STATUS_SET.has(newStatus));
  if (hiddenByTab) {
    switchStatusTab(ACTIVE_STATUS_SET.has(newStatus) ? "ACTIVE" : "ALL");
    state.setupsPage = 1;
  }
  await loadSetups();
  let target = state.setups.find((x) => x.id === changeItem.setup_id);
  if (!target) {
    try {
      target = await apiRequest(`/api/setups/${changeItem.setup_id}`);
    } catch (_err) {
      return;
    }
  }
  if (target) {
    await selectSetup(target);
    const rowEl = document.querySelector(`#setups-tbody tr[data-id="${target.id}"]`);
    if (rowEl) {
      rowEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }
}

const RECENT_CHANGES_COLLAPSED_KEY = "mexc_recent_changes_collapsed";

function isRecentChangesCollapsed() {
  try {
    return localStorage.getItem(RECENT_CHANGES_COLLAPSED_KEY) === "1";
  } catch (_err) {
    return false;
  }
}

function setRecentChangesCollapsed(collapsed) {
  try {
    localStorage.setItem(RECENT_CHANGES_COLLAPSED_KEY, collapsed ? "1" : "0");
  } catch (_err) {
    // ignore storage errors
  }
  const bar = document.getElementById("recent-changes-strip");
  const btn = document.getElementById("btn-toggle-recent-changes");
  if (bar) bar.classList.toggle("is-collapsed", collapsed);
  if (btn) btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
}

function wireRecentChangesToggle() {
  const btn = document.getElementById("btn-toggle-recent-changes");
  if (!btn || btn.dataset.wired) return;
  btn.dataset.wired = "1";
  btn.addEventListener("click", () => {
    setRecentChangesCollapsed(!isRecentChangesCollapsed());
  });
}

// Titik 50% menuju TP: harga Partial TP opsi order manual & data netral `tp50_hit_at` (bukan saran SL→BEP).
const TP50_TARGET_PCT = 50;

function computeSetupTpMilestone(setup) {
  if (!setup) return null;
  const pct = Number(setup.tp50_hit_pct ?? TP50_TARGET_PCT);
  if (!Number.isFinite(pct) || pct <= 0) return null;
  if (setup.tp50_hit_price !== null && setup.tp50_hit_price !== undefined && Number(setup.tp50_hit_price) > 0) {
    return { pct, price: Number(setup.tp50_hit_price) };
  }
  const effEntry = Number(setup.manual_entry_price || setup.entry_price || 0);
  const tp = Number(setup.take_profit || 0);
  if (!Number.isFinite(effEntry) || !Number.isFinite(tp) || effEntry <= 0 || tp <= 0) return null;
  const price = Number((effEntry + (pct / 100) * (tp - effEntry)).toFixed(8));
  return { pct, price };
}

function renderRecentChangesStrip(changes = []) {
  const bar = document.getElementById("recent-changes-strip");
  const wrap = document.getElementById("recent-changes-chips");
  const countBadge = document.getElementById("recent-changes-count");
  const toggleBtn = document.getElementById("btn-toggle-recent-changes");
  if (!bar || !wrap) return;
  wireRecentChangesToggle();

  if (!changes.length) {
    bar.classList.add("hidden");
    wrap.innerHTML = "";
    if (countBadge) countBadge.classList.add("hidden");
    return;
  }

  const nowMs = Date.now();
  const visible = changes.slice(0, 6);
  let freshCount = 0;

  wrap.innerHTML = visible
    .map((c, idx) => {
      const evDt = parseBackendUtcDate(c.at);
      const isLive = Boolean(state.justChangedSetups[c.setup_id] && nowMs - state.justChangedSetups[c.setup_id].atMs < 180000);
      const isVeryRecent = isLive || (evDt ? nowMs - evDt.getTime() < 300000 : false);
      if (isVeryRecent) freshCount += 1;
      const fromTxt = c.from_status && c.from_status !== c.to_status ? `${escapeHtml(c.from_status)} ` : "";
      const arrowTxt = fromTxt ? `<span class="change-arrow">&rarr;</span> ` : "";
      const toLabel =
        c.event === "TP_BEFORE_ENTRY" && c.to_status === "OPEN"
          ? "TP NO ENTRY"
          : c.event === "TP_50_REACHED"
            ? "≥50% TP"
            : c.to_status;
      const rel = formatRelativeTimeId(c.at);
      return `
        <button type="button" class="change-chip ${isVeryRecent ? "is-fresh" : ""}" data-change-idx="${idx}" title="${escapeHtml(c.note || "Klik untuk fokus ke setup ini")}">
          ${isVeryRecent ? '<span class="badge badge-fresh">BARU</span>' : ""}
          <strong>${escapeHtml(c.symbol)}</strong>
          <span>${fromTxt}${arrowTxt}<b>${escapeHtml(toLabel)}</b></span>
          <span class="change-time">${escapeHtml(rel || formatJakartaShortTime(c.at))}</span>
        </button>`;
    })
    .join("");

  if (countBadge) {
    if (freshCount > 0) {
      countBadge.textContent = String(freshCount);
      countBadge.classList.remove("hidden");
    } else {
      countBadge.classList.add("hidden");
    }
  }
  if (toggleBtn) {
    toggleBtn.title = freshCount > 0
      ? `Perubahan Terbaru (${freshCount} baru) — klik untuk show/hide`
      : `Perubahan Terbaru (${visible.length} info) — klik untuk show/hide`;
  }

  setRecentChangesCollapsed(isRecentChangesCollapsed());
  bar.classList.remove("hidden");
  wrap.querySelectorAll("button[data-change-idx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = changes[Number(btn.dataset.changeIdx)];
      if (item) focusSetupFromTransition(item);
    });
  });
}

async function loadSetups({ silentSound = false } = {}) {
  const tbody = document.getElementById("setups-tbody");
  const wrap = tbody.closest(".table-wrap");
  if (!state.hasLoadedSetupsOnce) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell"><span class="setups-loader"></span> Memuat daftar setup...</td></tr>`;
  } else if (wrap) {
    wrap.classList.add("is-fetching");
  }
  try {
    await _loadSetupsInner({ silentSound });
  } finally {
    if (wrap) wrap.classList.remove("is-fetching");
  }
}

async function _loadSetupsInner({ silentSound = false } = {}) {
  const params = new URLSearchParams();
  if (state.statusFilter !== "ALL") params.set("status", state.statusFilter);
  const stratFilters = Array.isArray(state.setupStrategyFilter) ? state.setupStrategyFilter : [];
  if (stratFilters.length) params.set("strategy", stratFilters.join(","));
  const runIdFilters = Array.isArray(state.setupRunIdFilter) ? state.setupRunIdFilter : [];
  if (runIdFilters.length) params.set("scan_run_ids", runIdFilters.join(","));
  const sym = document.getElementById("filter-symbol").value.trim();
  if (sym) params.set("symbol", sym);
  const { startDate: setupsStart, endDate: setupsEnd } = setupsRangePicker.getRange();
  if (setupsStart) params.set("start_date", setupsStart);
  if (setupsEnd) params.set("end_date", setupsEnd);
  if (setupsStart || setupsEnd) params.set("tz_offset", "-420");
  const sortEl = document.getElementById("sort-setups");
  state.setupsSort = sortEl ? sortEl.value || "updated" : state.setupsSort;
  params.set("sort", state.setupsSort);

  params.set("limit", String(state.setupsPageSize));
  params.set("offset", String((state.setupsPage - 1) * state.setupsPageSize));

  let data = await apiRequest(`/api/setups?${params.toString()}`);
  state.setupsTotal = data.total || 0;
  const maxPage = Math.max(1, Math.ceil(state.setupsTotal / state.setupsPageSize));
  if (state.setupsPage > maxPage) {
    state.setupsPage = maxPage;
    params.set("offset", String((state.setupsPage - 1) * state.setupsPageSize));
    data = await apiRequest(`/api/setups?${params.toString()}`);
  }

  // Detect live status transitions across refreshes or manual tracker runs
  const liveTransitions = [];
  const liveNewSetups = [];
  const nextKnown = { ...state.knownSetupStatuses };
  const prevKnownTp50 = state.knownSetupTp50 || {};
  const nextKnownTp50 = { ...prevKnownTp50 };
  for (const s of data.items || []) {
    const prevSt = state.knownSetupStatuses[s.id];
    if (state.hasLoadedSetupsOnce && prevSt && prevSt !== s.status) {
      state.justChangedSetups[s.id] = { fromStatus: prevSt, toStatus: s.status, atMs: Date.now() };
      liveTransitions.push(`${s.symbol} (${prevSt} \u2192 ${s.status})`);
    } else if (state.hasLoadedSetupsOnce && !prevSt && !state.justChangedSetups[s.id] && isRecentlyCreatedSetup(s)) {
      // Setup baru masuk dari run scan (termasuk saat scan masih RUNNING): tandai sebagai baru.
      state.justChangedSetups[s.id] = { fromStatus: null, toStatus: s.status, atMs: Date.now(), isNew: true };
      liveNewSetups.push(`${s.symbol} ${s.decision}`);
    }
    nextKnown[s.id] = s.status;
    if (s.tp50_hit_at) nextKnownTp50[s.id] = s.tp50_hit_at;
  }
  for (const ch of data.recent_changes || []) {
    const prevSt = state.knownSetupStatuses[ch.setup_id];
    if (state.hasLoadedSetupsOnce && prevSt && prevSt !== ch.to_status) {
      if (!state.justChangedSetups[ch.setup_id] || state.justChangedSetups[ch.setup_id].toStatus !== ch.to_status) {
        state.justChangedSetups[ch.setup_id] = { fromStatus: prevSt, toStatus: ch.to_status, atMs: Date.now() };
        const txt = `${ch.symbol} (${prevSt} \u2192 ${ch.to_status})`;
        if (!liveTransitions.includes(txt)) liveTransitions.push(txt);
      }
    }
    nextKnown[ch.setup_id] = ch.to_status;
  }
  state.knownSetupStatuses = nextKnown;
  state.knownSetupTp50 = nextKnownTp50;
  state.hasLoadedSetupsOnce = true;

  if (liveTransitions.length) {
    const preview = liveTransitions.slice(0, 2).join(", ");
    const extra = liveTransitions.length > 2 ? ` (+${liveTransitions.length - 2} lagi)` : "";
    showToast(`Perubahan status: ${preview}${extra}`);
    if (!silentSound) {
      playNotificationSound(resolveTransitionSoundKind(liveTransitions));
    }
  }
  if (liveNewSetups.length) {
    const preview = liveNewSetups.slice(0, 2).join(", ");
    const extra = liveNewSetups.length > 2 ? ` (+${liveNewSetups.length - 2} lagi)` : "";
    showToast(`Setup baru masuk: ${preview}${extra}`);
    if (!silentSound && !liveTransitions.length) {
      playNotificationSound("new_setup");
    }
  }

  updateStatusTabCounts(data.status_counts || {});
  renderRecentChangesStrip(data.recent_changes || []);

  state.setups = data.items;
  updatePaginationUI("setups", state.setupsPage, state.setupsPageSize, state.setupsTotal);

  const tbody = document.getElementById("setups-tbody");
  if (!data.items.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Belum ada setup untuk filter ini.</td></tr>`;
    return;
  }

  tbody.innerHTML = data.items
    .map((s) => {
      const selectedCls = state.selectedSetup && state.selectedSetup.id === s.id ? "selected" : "";
      const fresh = isRecentlyChangedSetup(s);
      const changedCls = fresh ? "just-changed" : "";
      const dirBadge = s.decision === "LONG" ? "badge-long" : "badge-short";
      const meLine = s.manual_entry_price ? `<div class="text-accent">ME: ${fmtPrice(s.manual_entry_price)}</div>` : "";
      const rowAiMeta = getAiSetupActionMeta(s);
      const bepLineLabel = rowAiMeta.isAiManaged ? classifyAiSlBadge(s).label : "SL-BEP";
      const bepLine = s.sl_bep_price ? `<div class="text-bep">${escapeHtml(bepLineLabel)}: ${fmtPrice(s.sl_bep_price)}</div>` : "";
      const tpRunner = getSetupTpRunnerState(s);
      let tpRowHtml = `<div class="text-green">TP: ${fmtPrice(s.take_profit)}</div>`;
      if (tpRunner.mode === "REMOVED") {
        tpRowHtml = `<div class="text-green"><b>TP: Open (Trailing)</b></div><div class="subtitle-sm" title="Target TP awal sebelum dilepas AI">TP Awal: ${fmtPrice(tpRunner.originalTp)}</div>`;
      } else if (tpRunner.mode === "EXTENDED") {
        tpRowHtml = `<div class="text-green"><b>TP: ${fmtPrice(tpRunner.effectiveTp)} (Ext)</b></div><div class="subtitle-sm" title="Target TP awal sebelum diperpanjang AI">TP Awal: ${fmtPrice(tpRunner.originalTp)}</div>`;
      }
      const tpMs = tpRunner.mode === "REMOVED" ? null : computeSetupTpMilestone(s);
      const tpMsLine = tpMs
        ? `<div class="text-amber subtitle-sm" title="Target ${tpMs.pct}% menuju TP (saran pindah SL ke BEP)">TP ${tpMs.pct}%: ${fmtPrice(tpMs.price)}</div>`
        : "";
      const closeLine = s.resolved_price ? `<div>Close: ${fmtPrice(s.resolved_price)}</div>` : "";
      let pnlHtml = "";
      const isPnlTracked = s.status === "ENTRY_HIT" || s.status === "EXTENDED" || s.status === "MANUAL_TAKEN";
      if (s.unrealized_pnl_pct !== null && s.unrealized_pnl_pct !== undefined) {
        const pnl = Number(s.unrealized_pnl_pct);
        const toTp = pnl >= 0;
        pnlHtml = `<div class="subtitle-sm" title="Pnl Persentase: progres harga dari Entry. 100% = TP tercapai, 100% ke SL = SL tercapai.">Pnl Persentase:</div>
          <div data-live-pnl-setup="${s.id}" class="${toTp ? "text-green" : "text-red"}"><b>${Math.abs(pnl).toFixed(2)}%</b> ${toTp ? "to TP" : "to SL"}</div>`;
      } else if (isPnlTracked) {
        pnlHtml = `<div class="subtitle-sm">Pnl Persentase:</div>
          <div data-live-pnl-setup="${s.id}" class="subtitle-sm">-</div>`;
      }
      let tp50Html = "";
      if (rowAiMeta.isAiManaged && rowAiMeta.partialCount > 0) {
        const pctNum = rowAiMeta.latestClosedPct != null
          ? Math.round(rowAiMeta.latestClosedPct)
          : (rowAiMeta.partialCount === 1 ? 50 : Math.min(90, Math.round((1 - Math.pow(0.5, rowAiMeta.partialCount)) * 100)));
        const latestAt = rowAiMeta.latestPartialAt || s.tp50_hit_at;
        const hitTime = latestAt ? formatJakartaShortTime(latestAt) : "";
        const countSuffix = rowAiMeta.partialCount > 1 ? ` &bull; ${rowAiMeta.partialCount}x` : "";
        tp50Html = `<div class="tp50-row-alert" title="AI Position Manager telah mengeksekusi Partial TP ${rowAiMeta.partialCount}x (total ~${pctNum}% posisi ditutup, terakhir ${escapeHtml(formatJakartaDateTime(latestAt))})."><span class="badge badge-tp50-done">PARTIAL ${pctNum}%${countSuffix}${hitTime ? ` (${escapeHtml(hitTime)})` : ""}</span></div>`;
      } else if (!rowAiMeta.isAiManaged && s.tp50_hit_at) {
        const pctLbl = s.tp50_hit_pct || 50;
        const hitTime = formatJakartaShortTime(s.tp50_hit_at);
        tp50Html = `<div class="tp50-row-alert" title="Pernah mencapai ${pctLbl}% menuju TP pada ${escapeHtml(formatJakartaDateTime(s.tp50_hit_at))}."><span class="badge badge-tp50-done">&ge;${pctLbl}% TP (${escapeHtml(hitTime)})</span></div>`;
      }
      const meta = resolveSetupStrategyMeta(s);
      const holdHtml = meta.holdingPeriod
        ? `<div class="subtitle-sm">Lama: <b>${escapeHtml(meta.holdingPeriod)}</b></div>`
        : "";
      const tfParts = [];
      if (meta.htf || meta.ltf) tfParts.push(`${meta.htf || "-"}/${meta.ltf || "-"}`);
      if (meta.klineLimit) tfParts.push(`${meta.klineLimit}b`);
      if (meta.expiryHours) tfParts.push(`Exp ${meta.expiryHours}j`);
      const runChip = s.scan_run_id
        ? ` <button type="button" class="run-id-chip" data-open-run="${s.scan_run_id}" title="Klik untuk melihat detail &amp; settingan Scan Run #${s.scan_run_id}">Run #${s.scan_run_id}</button>`
        : "";
      const tfLine =
        tfParts.length || runChip
          ? `<div class="subtitle-sm">${escapeHtml(tfParts.join(" \u2022 "))}${runChip}</div>`
          : "";

      const tr = getLatestTransition(s);
      const updatedRef = (tr && tr.at) || s.updated_at || s.created_at;
      const relUpdated = formatRelativeTimeId(updatedRef);
      const hasStatusChanged = Boolean(tr);
      const updatedTimeLine = hasStatusChanged
        ? `<span class="setup-time-updated">Update: ${escapeHtml(relUpdated)} (${escapeHtml(formatJakartaShortTime(updatedRef))})</span>`
        : `<span>Dibuat: ${escapeHtml(formatRelativeTimeId(s.created_at))} (${escapeHtml(formatJakartaShortTime(s.created_at))})</span>`;
      const scanTimeLine = hasStatusChanged
        ? `<span>Scan: ${escapeHtml(formatJakartaDateTime(s.created_at))}</span>`
        : `<span>Tgl: ${escapeHtml(formatJakartaDateTime(s.created_at))}</span>`;
      const expTimeLine =
        ACTIVE_STATUS_SET.has(s.status) && s.expires_at
          ? `<span>Exp: ${escapeHtml(formatJakartaDateTime(s.expires_at))}</span>`
          : "";

      let transitionHtml = `<div class="setup-last-transition setup-last-transition-sub">Menunggu sentuh Entry (${escapeHtml(s.entry_type || "LIMIT")})</div>`;
      if (tr) {
        const fromPart = tr.fromStatus && tr.fromStatus !== tr.toStatus ? `${escapeHtml(tr.fromStatus)} &rarr; ` : "";
        const toLabel = tr.event === "TP_BEFORE_ENTRY" && tr.toStatus === "OPEN" ? "TP NO ENTRY" : tr.toStatus;
        let noteShort = "";
        if (tr.note) {
          const rawNote = String(tr.note).trim();
          const NOTE_PREVIEW_LIMIT = 95;
          if (rawNote.length > NOTE_PREVIEW_LIMIT) {
            const preview = `${rawNote.slice(0, NOTE_PREVIEW_LIMIT).trimEnd()}…`;
            noteShort = `<div class="setup-last-transition-sub">${escapeHtml(preview)} <button type="button" class="setup-note-more-btn" data-status-note-id="${s.id}">Lihat selengkapnya</button></div>`;
          } else {
            noteShort = `<div class="setup-last-transition-sub">${escapeHtml(rawNote)}</div>`;
          }
        }
        transitionHtml = `
          <div class="setup-last-transition">
            <strong>${fromPart}${escapeHtml(toLabel)}</strong> &bull; <span class="setup-last-transition-sub">${escapeHtml(relUpdated)}</span>
            ${noteShort}
          </div>`;
      }

      const freshTag = fresh ? `<span class="badge badge-fresh">BARU</span>` : "";
      let invBadgeHtml = "";
      if (ACTIVE_STATUS_SET.has(s.status) && s.invalidation_status) {
        const invSt = String(s.invalidation_status).toUpperCase();
        const invSrc = s.invalidation_source || "AUTO";
        const invTip = `${s.invalidation_detail || s.invalidation_reason || ""}${
          s.invalidation_checked_at ? ` • Dicek: ${formatJakartaDateTime(s.invalidation_checked_at)}` : ""
        }`;
        if (invSt === "INVALIDATED") {
          invBadgeHtml = `<div class="inv-row-alert" title="${escapeHtml(invTip)}"><span class="badge badge-inv-invalid">&#9888; INVALID (${escapeHtml(invSrc)})</span></div>`;
        } else if (invSt === "WARNING") {
          invBadgeHtml = `<div class="inv-row-alert" title="${escapeHtml(invTip)}"><span class="badge badge-inv-warn">&#9888; WASPADA (${escapeHtml(invSrc)})</span></div>`;
        }
      }

      return `
        <tr class="${selectedCls} ${changedCls}" data-id="${s.id}">
          <td>
            <div class="setup-pair-head">
              <strong>${escapeHtml(s.symbol)}</strong>
              <span class="badge ${dirBadge}">${s.decision}</span>
              ${freshTag}
            </div>
            <div class="setup-time-stack">
              ${updatedTimeLine}
              ${scanTimeLine}
              ${expTimeLine}
            </div>
          </td>
          <td>
            <strong>${escapeHtml(s.strategy_used)}</strong>
            ${holdHtml}
            ${tfLine}
            ${(() => {
              const ci = criticInfo(s);
              if (!ci || ci.kind === "ok") return "";
              const cls = ci.kind === "warn" ? "badge-inv-warn" : "badge-muted";
              return `<div class="inv-row-alert" title="${escapeHtml(ci.tip)}"><span class="badge ${cls}">${ci.kind === "warn" ? "&#9888; " : ""}${escapeHtml(ci.label)}</span></div>`;
            })()}
            ${s.ai_payload && s.ai_payload.scan_profile === "QUIET" ? `<div class="inv-row-alert" title="Setup dari Mode Market Sepi (filter dilonggarkan)"><span class="badge badge-muted">&#127769; Market Sepi</span></div>` : ""}
          </td>
          <td>
            <div>E: ${fmtPrice(s.entry_price)}</div>
            ${meLine}
            <div class="text-red">SL: ${fmtPrice(s.stop_loss)}</div>
            ${bepLine}
            ${tpRowHtml}
            ${tpMsLine}
            ${closeLine}
          </td>
          <td>
            <strong>${Number(s.risk_reward_ratio).toFixed(2)}x</strong>
            <div class="subtitle-sm">Conf: <b>${s.confidence}%</b></div>
            ${pnlHtml}
            ${tp50Html}
          </td>
          <td class="mexc-pos-col">
            ${buildMexcPositionMetricsHtml(s) || `<span class="subtitle-sm">-</span>`}
          </td>
          <td>
            ${statusBadge(s)}
            ${mexcOrderBadge(s.latest_order)}
            ${invBadgeHtml}
            ${transitionHtml}
          </td>
          <td>
            <div class="setup-row-actions">
              ${buildMexcRowActionBtn(s)}
              <button type="button" class="btn btn-secondary btn-sm" data-edit-setup="${s.id}">Edit</button>
              <button type="button" class="btn btn-primary btn-sm" data-view-chart="${s.id}" title="Pilih setup ini dan langsung scroll ke chart">View Chart</button>
            </div>
          </td>
        </tr>`;
    })
    .join("");

  tbody.querySelectorAll("button[data-status-note-id]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.statusNoteId);
      const found = state.setups.find((x) => x.id === id);
      if (found) openStatusNoteModal(found);
    });
  });

  tbody.querySelectorAll("button[data-open-run]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const runId = Number(btn.dataset.openRun);
      if (runId) openScanEvaluationsModal(runId);
    });
  });

  tbody.querySelectorAll("button[data-mexc-order]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.mexcOrder);
      const found = state.setups.find((x) => x.id === id);
      if (found) {
        selectSetup(found);
        openMexcOrderModal(found);
      }
    });
  });

  tbody.querySelectorAll("button[data-mexc-cancel]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.mexcCancel);
      const found = state.setups.find((x) => x.id === id);
      if (found) cancelMexcOrder(found);
    });
  });

  tbody.querySelectorAll("button[data-mexc-close]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.mexcClose);
      const found = state.setups.find((x) => x.id === id);
      if (found) closeMexcPosition(found);
    });
  });

  tbody.querySelectorAll("button[data-edit-setup]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.editSetup);
      const found = state.setups.find((x) => x.id === id);
      if (found) {
        selectSetup(found);
        openEditStatusModal(found);
      }
    });
  });

  tbody.querySelectorAll("button[data-view-chart]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = Number(btn.dataset.viewChart);
      const found = state.setups.find((x) => x.id === id);
      if (found) {
        selectSetup(found);
        const detailEl = document.querySelector("#view-scanner .detail-panel");
        if (detailEl) {
          const topbar = document.getElementById("app-topbar");
          const offset = (topbar ? topbar.getBoundingClientRect().height : 0) + 12;
          const targetY = detailEl.getBoundingClientRect().top + window.scrollY - offset;
          window.scrollTo({ top: Math.max(0, targetY), behavior: "smooth" });
        }
      }
    });
  });

  tbody.querySelectorAll("tr[data-id]").forEach((row) => {
    row.addEventListener("click", () => {
      const id = Number(row.dataset.id);
      const found = state.setups.find((x) => x.id === id);
      if (found) selectSetup(found);
    });
  });

  if (!state.selectedSetup && data.items.length) {
    selectSetup(data.items[0]);
  }
}

function updateDssLegend(mainVal, sigVal) {
  const mainEl = document.getElementById("dss-val-main");
  const sigEl = document.getElementById("dss-val-sig");
  if (mainEl) mainEl.textContent = mainVal !== null && mainVal !== undefined ? Number(mainVal).toFixed(2) : "-";
  if (sigEl) sigEl.textContent = sigVal !== null && sigVal !== undefined ? Number(sigVal).toFixed(2) : "-";
}

function initChartIfNeeded() {
  if (state.chart) return;
  const palette = getChartThemePalette();
  const container = document.getElementById("candlestick-chart");
  const initialWidth = container.clientWidth || 800;
  state.chart = LightweightCharts.createChart(container, {
    width: initialWidth,
    height: container.clientHeight || 460,
    layout: { background: { color: palette.bg }, textColor: palette.text },
    grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    handleScroll: {
      mouseWheel: true,
      pressedMouseMove: true,
      horzTouchDrag: true,
      vertTouchDrag: true,
    },
    handleScale: {
      axisPressedMouseMove: { time: true, price: true },
      axisDoubleClickReset: { time: true, price: true },
      mouseWheel: true,
      pinch: true,
    },
    kineticScroll: { mouse: true, touch: true },
    localization: { locale: "id-ID", timeFormatter: formatChartJakartaTime },
    timeScale: {
      timeVisible: true,
      secondsVisible: false,
      borderColor: palette.border,
      rightOffset: 10,
      tickMarkFormatter: formatChartJakartaTickMark,
    },
    rightPriceScale: { borderColor: palette.border, minimumWidth: 96, autoScale: true },
  });
  state.candleSeries = state.chart.addCandlestickSeries({
    upColor: "#16a34a",
    downColor: "#e41e3f",
    borderVisible: false,
    wickUpColor: "#16a34a",
    wickDownColor: "#e41e3f",
  });
  state.candleSeries.priceScale().applyOptions({
    scaleMargins: { top: 0.06, bottom: 0.24 },
  });
  state.volumeSeries = state.chart.addHistogramSeries({
    priceFormat: { type: "volume" },
    priceScaleId: "volume",
    lastValueVisible: false,
    priceLineVisible: false,
  });
  state.volumeSeries.priceScale().applyOptions({
    scaleMargins: { top: 0.78, bottom: 0 },
  });
  state.ema21Series = state.chart.addLineSeries({ color: "#1877f2", lineWidth: 1.5, title: "EMA21" });
  state.ema50Series = state.chart.addLineSeries({ color: "#d97706", lineWidth: 1.5, title: "EMA50" });
  state.ema200Series = state.chart.addLineSeries({ color: "#7c3aed", lineWidth: 1.5, title: "EMA200" });

  // Synced DSS Bressert (10 9 5 80 20 60) pane
  const dssContainer = document.getElementById("dss-chart");
  state.dssChart = LightweightCharts.createChart(dssContainer, {
    width: dssContainer.clientWidth || initialWidth,
    height: dssContainer.clientHeight || 170,
    layout: { background: { color: palette.bg }, textColor: palette.text },
    grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
    handleScale: { axisPressedMouseMove: { time: true, price: false }, mouseWheel: true, pinch: true },
    kineticScroll: { mouse: true, touch: true },
    localization: { locale: "id-ID", timeFormatter: formatChartJakartaTime },
    timeScale: {
      timeVisible: true,
      secondsVisible: false,
      borderColor: palette.border,
      rightOffset: 10,
      tickMarkFormatter: formatChartJakartaTickMark,
    },
    rightPriceScale: { borderColor: palette.border, autoScale: true, minimumWidth: 96 },
  });
  state.dssSeries = state.dssChart.addLineSeries({
    color: "#1877f2",
    lineWidth: 2,
    priceLineVisible: false,
    lastValueVisible: true,
    autoscaleInfoProvider: () => ({
      priceRange: { minValue: 0, maxValue: 100 },
      margins: { above: 6, below: 6 },
    }),
  });
  state.dssSignalSeries = state.dssChart.addLineSeries({
    color: "#e41e3f",
    lineWidth: 1.8,
    priceLineVisible: false,
    lastValueVisible: true,
    autoscaleInfoProvider: () => ({
      priceRange: { minValue: 0, maxValue: 100 },
      margins: { above: 6, below: 6 },
    }),
  });
  state.dssSeries.createPriceLine({
    price: 80,
    color: "rgba(228, 30, 63, 0.45)",
    lineWidth: 1,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: "80",
  });
  state.dssSeries.createPriceLine({
    price: 60,
    color: "#16a34a",
    lineWidth: 1.5,
    lineStyle: LightweightCharts.LineStyle.Solid,
    axisLabelVisible: true,
    title: "60",
  });
  state.dssSeries.createPriceLine({
    price: 20,
    color: "rgba(22, 163, 74, 0.45)",
    lineWidth: 1,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: "20",
  });

  state.chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    scheduleOverlayRender();
    if (state.syncingTimeRange || !range || !state.dssChart) return;
    state.syncingTimeRange = true;
    state.dssChart.timeScale().setVisibleLogicalRange(range);
    state.syncingTimeRange = false;
  });
  state.dssChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    if (state.syncingTimeRange || !range || !state.chart) return;
    state.syncingTimeRange = true;
    state.chart.timeScale().setVisibleLogicalRange(range);
    state.syncingTimeRange = false;
    scheduleOverlayRender();
  });

  let isChartPanning = false;
  container.addEventListener("pointerdown", () => {
    isChartPanning = true;
  });
  window.addEventListener("pointerup", () => {
    if (isChartPanning) {
      isChartPanning = false;
      scheduleOverlayRender();
    }
  });
  container.addEventListener("pointermove", () => {
    if (isChartPanning) scheduleOverlayRender();
  });
  container.addEventListener("wheel", () => {
    scheduleOverlayRender();
  }, { passive: true });
  container.addEventListener("dblclick", () => {
    setTimeout(scheduleOverlayRender, 30);
  });

  const handleCrosshair = (param) => {
    if (param && param.time && state.dssByTime[param.time]) {
      const pt = state.dssByTime[param.time];
      updateDssLegend(pt.dss, pt.sig);
    } else {
      updateDssLegend(state.latestDssMain, state.latestDssSig);
    }
  };
  state.chart.subscribeCrosshairMove(handleCrosshair);
  state.dssChart.subscribeCrosshairMove(handleCrosshair);

  new ResizeObserver(() => {
    state.chart.applyOptions({ width: container.clientWidth, height: container.clientHeight });
    scheduleOverlayRender();
  }).observe(container);
  new ResizeObserver(() => {
    if (dssContainer.clientWidth > 0 && dssContainer.clientHeight > 0) {
      state.dssChart.applyOptions({ width: dssContainer.clientWidth, height: dssContainer.clientHeight });
    }
  }).observe(dssContainer);
}

function scheduleOverlayRender() {
  if (state.overlayRafPending) return;
  state.overlayRafPending = true;
  requestAnimationFrame(() => {
    state.overlayRafPending = false;
    renderPositionOverlay();
  });
}

function formatPositionPrice(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "-";
  if (Math.abs(n) >= 1000) return n.toFixed(2);
  if (Math.abs(n) >= 1) return n.toFixed(4);
  const prec = inferDecimalPrecision(n);
  return n.toFixed(prec).replace(/(\.\d*?[1-9])0+$/, "$1").replace(/\.0+$/, "");
}

function roundPositionPrice(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return n;
  const prec = Math.abs(n) >= 1000 ? 2 : Math.abs(n) >= 1 ? 4 : Math.max(8, inferDecimalPrecision(n));
  return Number(n.toFixed(Math.min(10, prec)));
}

function computeChartPriceFormat(candles, setup) {
  const samples = [];
  if (setup) {
    [setup.entry_price, setup.manual_entry_price, setup.stop_loss, setup.sl_bep_price, setup.take_profit].forEach((v) => {
      if (Number.isFinite(Number(v)) && Number(v) > 0) samples.push(Number(v));
    });
  }
  const tail = Array.isArray(candles) ? candles.slice(-20) : [];
  for (const c of tail) {
    if (c && Number.isFinite(Number(c.close)) && Number(c.close) > 0) samples.push(Number(c.close));
    if (c && Number.isFinite(Number(c.low)) && Number(c.low) > 0) samples.push(Number(c.low));
  }
  const precision = samples.length
    ? Math.max(...samples.map((s) => inferDecimalPrecision(s)))
    : 4;
  const clamped = Math.min(10, Math.max(2, precision));
  const minMove = Number((10 ** -clamped).toFixed(clamped));
  return { type: "price", precision: clamped, minMove };
}

const SETUP_BOX_ID = 0;

function getAutoPositionSide() {
  if (state.selectedSetup && String(state.selectedSetup.decision).toUpperCase() === "SHORT") {
    return "SHORT";
  }
  return "LONG";
}

function parseUtcEpochSec(isoStr) {
  if (!isoStr) return NaN;
  const raw = String(isoStr).trim();
  const hasTz = /(?:Z|[+-]\d{2}:\d{2})$/i.test(raw);
  const ms = new Date(hasTz ? raw : `${raw}Z`).getTime();
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : NaN;
}

function findCandleIdxAtOrBefore(candles, targetSec) {
  if (!candles || !candles.length || !Number.isFinite(targetSec)) return -1;
  if (Number(candles[0].time) > targetSec) return 0;
  let matchIdx = 0;
  for (let i = 0; i < candles.length; i += 1) {
    if (Number(candles[i].time) <= targetSec) {
      matchIdx = i;
    } else {
      break;
    }
  }
  return matchIdx;
}

function buildSetupPositionBox(setup) {
  if (!setup) return null;
  const side = String(setup.decision).toUpperCase() === "SHORT" ? "SHORT" : "LONG";
  const hasManual =
    setup.manual_entry_price !== null &&
    setup.manual_entry_price !== undefined &&
    Number(setup.manual_entry_price) > 0;
  const entry = Number(hasManual ? setup.manual_entry_price : setup.entry_price);
  const sl = Number(setup.stop_loss);
  const tpRunner = getSetupTpRunnerState(setup);
  const baseTp = tpRunner.mode === "EXTENDED" && tpRunner.effectiveTp ? tpRunner.effectiveTp : Number(setup.take_profit);
  let tp = baseTp;
  if (tpRunner.mode === "REMOVED" && state.chartCandles.length) {
    const lastClose = Number(state.chartCandles[state.chartCandles.length - 1]?.close || 0);
    if (Number.isFinite(lastClose) && lastClose > 0) {
      tp = side === "LONG" ? Math.max(baseTp, lastClose) : Math.min(baseTp, lastClose);
    }
  }
  if (!Number.isFinite(entry) || !Number.isFinite(sl) || !Number.isFinite(tp)) return null;

  const activeStatuses = new Set(["OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN"]);
  const isFinished = !activeStatuses.has(String(setup.status || "").toUpperCase());

  let startIdx = Math.max(0, state.chartBarsCount - 1);
  if (setup.created_at && state.chartCandles.length) {
    const createdSec = parseUtcEpochSec(setup.created_at);
    const idx = findCandleIdxAtOrBefore(state.chartCandles, createdSec);
    if (idx >= 0) {
      startIdx = idx;
    }
  }

  let endIdx = Math.max(startIdx + 12, state.chartBarsCount + 6);
  if (isFinished && state.chartCandles.length) {
    const hist = Array.isArray(setup.status_history) ? setup.status_history : [];
    const lastHistAt = hist.length ? hist[hist.length - 1]?.at : null;
    const finalIso = setup.resolved_at || lastHistAt || setup.manual_action_at || setup.updated_at || setup.expires_at;
    const endedSec = parseUtcEpochSec(finalIso);
    if (Number.isFinite(endedSec)) {
      const eIdx = findCandleIdxAtOrBefore(state.chartCandles, endedSec);
      const resolvedBarIdx = eIdx >= 0 ? eIdx : state.chartCandles.length - 1;
      endIdx = Math.max(startIdx + 1, resolvedBarIdx);
    }
  }
  return {
    id: SETUP_BOX_ID,
    isSetupBox: true,
    setupId: setup.id,
    isManualEntry: hasManual,
    entryType: String(setup.entry_type || "LIMIT").toUpperCase(),
    aiEntry:
      hasManual && Math.abs(Number(setup.manual_entry_price) - Number(setup.entry_price)) > 1e-12
        ? roundPositionPrice(Number(setup.entry_price))
        : null,
    slBep:
      setup.sl_bep_price !== null && setup.sl_bep_price !== undefined && Number(setup.sl_bep_price) > 0
        ? roundPositionPrice(Number(setup.sl_bep_price))
        : null,
    slBepLabel:
      setup.sl_bep_price !== null && setup.sl_bep_price !== undefined && Number(setup.sl_bep_price) > 0
        ? (getAiSetupActionMeta(setup).isAiManaged ? classifyAiSlBadge(setup).label : "SL-BEP")
        : null,
    side,
    entry: roundPositionPrice(entry),
    sl: roundPositionPrice(sl),
    tp: roundPositionPrice(tp),
    tpRunnerMode: tpRunner.mode,
    originalTp: roundPositionPrice(tpRunner.originalTp),
    startIdx,
    endIdx,
  };
}

function ensureSetupPositionBox() {
  if (state.drawMode !== "setup" || !state.selectedSetup) return null;
  state.setupBox = buildSetupPositionBox(state.selectedSetup);
  return state.setupBox;
}

function findOverlayBoxById(id) {
  if (id === SETUP_BOX_ID) return state.setupBox;
  return state.drawnPositions.find((p) => p.id === id) || null;
}

function getAllVisibleBoxes() {
  const boxes = [];
  if (state.drawMode === "setup") {
    const sb = ensureSetupPositionBox();
    if (sb) boxes.push(sb);
  }
  for (const p of state.drawnPositions) boxes.push(p);
  return boxes;
}

function getActiveDrawnPosition() {
  const boxes = getAllVisibleBoxes();
  if (!boxes.length) return null;
  const matched = boxes.find((p) => p.id === state.activePositionId);
  if (matched) return matched;
  if (state.drawMode === "setup" && state.setupBox) return state.setupBox;
  return boxes[boxes.length - 1];
}

function updateDrawModeButtonLabel() {
  const drawBtn = document.getElementById("btn-mode-draw");
  if (drawBtn) {
    drawBtn.textContent = state.selectedSetup ? `Mode Gambar (${getAutoPositionSide()})` : "Mode Gambar";
  }
  const setupBtn = document.getElementById("btn-mode-setup");
  if (setupBtn) {
    setupBtn.textContent = state.selectedSetup ? `Kotak Setup (${getAutoPositionSide()})` : "Kotak Setup";
  }
}

function updatePositionToolBar() {
  updateDrawModeButtonLabel();
  const bar = document.getElementById("position-tool-bar");
  const summary = document.getElementById("pos-bar-summary");
  const fromSetupBtn = document.getElementById("btn-pos-from-setup");
  const applyBtn = document.getElementById("btn-pos-apply");
  const clearBtn = document.getElementById("btn-pos-clear");
  if (!bar || !summary) return;

  const isSetupMode = state.drawMode === "setup";
  const isDrawMode = state.drawMode === "draw";
  const visibleBoxes = getAllVisibleBoxes();
  const pos = getActiveDrawnPosition();
  bar.classList.toggle("hidden", !isDrawMode && !isSetupMode && !visibleBoxes.length);

  if (fromSetupBtn) {
    fromSetupBtn.textContent = "\u21ba Dari Setup";
    fromSetupBtn.classList.toggle("hidden", !isDrawMode);
  }

  if (!pos) {
    const autoSide = getAutoPositionSide();
    const zoneDesc = autoSide === "LONG" ? "hijau di atas, merah di bawah" : "merah di atas, hijau di bawah";
    if (isSetupMode) {
      summary.innerHTML = `<b>Kotak Setup</b> aktif — pilih salah satu setup di tabel untuk menampilkan kotak Entry/SL/TP otomatis.`;
    } else {
      summary.innerHTML = state.selectedSetup
        ? `<b>Mode Gambar (${autoSide})</b> (${zoneDesc}) — klik di chart untuk pasang posisi, atau klik <b>Dari Setup</b>.`
        : `<b>Mode Gambar</b> aktif — pilih salah satu setup di tabel terlebih dahulu agar arah LONG/SHORT otomatis mengikuti setup.`;
    }
    if (applyBtn) applyBtn.classList.add("hidden");
    if (clearBtn) clearBtn.classList.add("hidden");
    return;
  }

  const risk = Math.abs(pos.entry - pos.sl);
  const reward = Math.abs(pos.tp - pos.entry);
  const rr = risk > 0 ? reward / risk : 0;
  const slPct = pos.entry > 0 ? (risk / pos.entry) * 100 : 0;
  const tpPct = pos.entry > 0 ? (reward / pos.entry) * 100 : 0;
  const badgeCls = pos.side === "LONG" ? "badge-long" : "badge-short";
  const sourceTag = pos.isSetupBox
    ? ` <span class="badge badge-neutral">${pos.isManualEntry ? "Manual" : "AI"}</span>`
    : "";
  const modeHint = isSetupMode
    ? ` <span class="subtitle-sm">&bull; Mode View (hover kotak untuk R:R; pilih Mode Gambar untuk edit SL/TP)</span>`
    : state.drawMode === "normal"
      ? ` <span class="subtitle-sm">&bull; Pilih Mode Gambar untuk edit garis</span>`
      : "";

  summary.innerHTML = `<span class="badge ${badgeCls}">${pos.side}</span>${sourceTag} E: <b>${formatPositionPrice(pos.entry)}</b> &bull; <span class="text-red">SL: <b>${formatPositionPrice(pos.sl)}</b> (-${slPct.toFixed(2)}%)</span> &bull; <span class="text-green">TP: <b>${formatPositionPrice(pos.tp)}</b> (+${tpPct.toFixed(2)}%)</span> &bull; R:R: <b>${rr.toFixed(2)}</b>${modeHint}`;
  if (fromSetupBtn) fromSetupBtn.classList.toggle("hidden", !isDrawMode);
  if (applyBtn) applyBtn.classList.toggle("hidden", isSetupMode || !state.selectedSetup);
  if (clearBtn) clearBtn.classList.toggle("hidden", isSetupMode || pos.isSetupBox || state.drawnPositions.length === 0);
}

function renderPositionOverlay() {
  const overlay = document.getElementById("position-overlay");
  if (!overlay) return;
  const boxes = getAllVisibleBoxes();
  updatePositionToolBar();

  const isPlacing = state.drawMode === "draw";
  const isInteractive = state.drawMode === "draw";

  overlay.classList.toggle("placing", isPlacing);
  overlay.classList.toggle("interactive", isInteractive && boxes.length > 0);

  if (!boxes.length || !state.chart || !state.candleSeries) {
    overlay.innerHTML = "";
    return;
  }

  const ts = state.chart.timeScale();
  const cs = state.candleSeries;
  const chartEl = document.getElementById("candlestick-chart");
  const plotW = Math.max(0, (typeof ts.width === "function" ? ts.width() : 0) || ((chartEl ? chartEl.clientWidth : 800) - 96));
  const plotH = Math.max(0, (chartEl ? chartEl.clientHeight : 460) - 26);
  if (plotW > 0) overlay.style.width = `${plotW}px`;
  if (plotH > 0) overlay.style.height = `${plotH}px`;

  const active = getActiveDrawnPosition();
  const html = [];

  boxes.forEach((pos) => {
    const x1 = ts.logicalToCoordinate(Math.round(pos.startIdx));
    const x2Raw = ts.logicalToCoordinate(Math.round(pos.endIdx));
    const yEntry = cs.priceToCoordinate(pos.entry);
    const yTp = cs.priceToCoordinate(pos.tp);
    const ySl = cs.priceToCoordinate(pos.sl);

    if (x1 === null || yEntry === null || yTp === null || ySl === null) return;
    const x2 = x2Raw !== null ? x2Raw : x1 + 120;

    const left = Math.min(x1, x2);
    const width = Math.max(40, Math.abs(x2 - x1));
    const topY = Math.min(yEntry, yTp, ySl);
    const bottomY = Math.max(yEntry, yTp, ySl);
    const boxH = Math.max(12, bottomY - topY);

    // LONG: TP di atas Entry (hijau atas, merah bawah); SHORT: SL di atas Entry (merah atas, hijau bawah)
    const profitTop = Math.min(yEntry, yTp) - topY;
    const profitH = Math.max(1, Math.abs(yTp - yEntry));
    const lossTop = Math.min(yEntry, ySl) - topY;
    const lossH = Math.max(1, Math.abs(ySl - yEntry));
    const relTp = yTp - topY;
    const relSl = ySl - topY;
    const relEntry = yEntry - topY;

    const risk = Math.abs(pos.entry - pos.sl);
    const reward = Math.abs(pos.tp - pos.entry);
    const rr = risk > 0 ? (reward / risk).toFixed(2) : "0.00";
    const slPct = pos.entry > 0 ? ((risk / pos.entry) * 100).toFixed(2) : "0.00";
    const tpPct = pos.entry > 0 ? ((reward / pos.entry) * 100).toFixed(2) : "0.00";
    const isActive = active && active.id === pos.id;
    const isReadonly = state.drawMode !== "draw";
    const entryTag = pos.isSetupBox
      ? (pos.isManualEntry ? "ENTRY (MANUAL)" : `ENTRY (${pos.entryType || "LIMIT"})`)
      : pos.side;
    const isTpRemoved = pos.tpRunnerMode === "REMOVED";
    const isTpExtended = pos.tpRunnerMode === "EXTENDED";
    const tpLabelText = isTpRemoved
      ? `TP OPEN (TRAILING) • Plan ${formatPositionPrice(pos.originalTp || pos.tp)}`
      : isTpExtended
      ? `TP (EXT) ${formatPositionPrice(pos.tp)} (+${tpPct}% | ${rr}R)`
      : `TAKE PROFIT ${formatPositionPrice(pos.tp)} (+${tpPct}% | ${rr}R)`;
    const rrBadgeText = isTpRemoved ? "TRAILING RUNNER" : `R:R 1 : ${rr}`;

    html.push(`
      <div class="pos-box${pos.isSetupBox ? " is-setup-box" : ""}${isActive && !isReadonly ? " active" : ""}${isReadonly ? " readonly" : ""}${isTpRemoved ? " is-tp-open" : ""}" data-pos-id="${pos.id}" data-pos-handle="move" style="left:${left}px;top:${topY}px;width:${width}px;height:${boxH}px;">
        <div class="pos-zone-profit${isTpRemoved ? " is-open-runner" : ""}" style="top:${profitTop}px;height:${profitH}px;"></div>
        <div class="pos-zone-loss" style="top:${lossTop}px;height:${lossH}px;"></div>
        <div class="pos-rr-hover-badge">${rrBadgeText}</div>
        <div class="pos-handle pos-handle-tp" data-pos-id="${pos.id}" data-pos-handle="tp" style="top:${relTp}px;">
          <span class="pos-dot"></span>
          <span class="pos-label pos-label-tp">${tpLabelText}</span>
        </div>
        ${pos.isSetupBox ? "" : `<div class="pos-handle pos-handle-entry" data-pos-id="${pos.id}" data-pos-handle="entry" style="top:${relEntry}px;">
          <span class="pos-dot"></span>
          <span class="pos-label pos-label-entry">${entryTag} ${formatPositionPrice(pos.entry)}</span>
        </div>`}
        <div class="pos-handle pos-handle-sl" data-pos-id="${pos.id}" data-pos-handle="sl" style="top:${relSl}px;">
          <span class="pos-dot"></span>
          <span class="pos-label pos-label-sl">STOP LOSS ${formatPositionPrice(pos.sl)} (-${slPct}%)</span>
        </div>
        <div class="pos-handle-edge-r" data-pos-id="${pos.id}" data-pos-handle="resize-r" title="Geser lebar kotak"></div>
      </div>
    `);
  });

  overlay.innerHTML = html.join("");
}

function createPositionAtClick(side, clientX, clientY) {
  if (!state.selectedSetup) {
    showToast("Pilih salah satu setup terlebih dahulu untuk menggambar posisi.", true);
    return;
  }
  if (!state.chart || !state.candleSeries) {
    showToast("Chart belum siap, tunggu candlestick termuat.", true);
    return;
  }
  const chartEl = document.getElementById("candlestick-chart");
  const rect = chartEl.getBoundingClientRect();
  const relX = clientX - rect.left;
  const relY = clientY - rect.top;

  const clickPrice = state.candleSeries.coordinateToPrice(relY);
  const clickLogical = state.chart.timeScale().coordinateToLogical(relX);
  if (clickPrice === null || !Number.isFinite(clickPrice) || clickPrice <= 0 || clickLogical === null) {
    showToast("Klik tepat di area candlestick chart untuk memasang posisi.", true);
    return;
  }

  const topPrice = state.candleSeries.coordinateToPrice(20);
  const botPrice = state.candleSeries.coordinateToPrice(Math.max(60, rect.height - 50));
  const visibleSpan = topPrice && botPrice ? Math.abs(topPrice - botPrice) : clickPrice * 0.04;
  const riskUnit = Math.max(visibleSpan * 0.14, clickPrice * 0.005);

  const isLong = side === "LONG";
  const baseIdx = Math.round(clickLogical);
  const id = state.nextPositionSeq++;
  const newPos = {
    id,
    side,
    entry: roundPositionPrice(clickPrice),
    sl: roundPositionPrice(isLong ? Math.max(clickPrice * 0.05, clickPrice - riskUnit) : clickPrice + riskUnit),
    tp: roundPositionPrice(isLong ? clickPrice + riskUnit * 2 : Math.max(clickPrice * 0.05, clickPrice - riskUnit * 2)),
    startIdx: baseIdx,
    endIdx: baseIdx + 20,
  };
  state.drawnPositions = [newPos];
  state.activePositionId = id;
  renderPositionOverlay();
  return newPos;
}

function createPositionFromSelectedSetup() {
  const s = state.selectedSetup;
  if (!s) return;
  if (state.drawMode === "setup") {
    state.setupBox = buildSetupPositionBox(s);
    state.activePositionId = SETUP_BOX_ID;
    renderPositionOverlay();
    return;
  }
  const built = buildSetupPositionBox(s);
  if (!built) return;
  const id = state.nextPositionSeq++;
  state.drawnPositions = [{
    ...built,
    id,
    isSetupBox: false,
  }];
  state.activePositionId = id;
  setDrawMode("draw");
}

function syncSetupPriceLines() {
  if (!state.candleSeries) return;
  for (const pl of state.priceLines) {
    state.candleSeries.removePriceLine(pl);
  }
  state.priceLines = [];
  if (!state.selectedSetup) return;

  const isSetupBoxMode = state.drawMode === "setup";
  const setup = state.selectedSetup;
  const nextLines = [];
  const hasManualEntry =
    setup.manual_entry_price !== null &&
    setup.manual_entry_price !== undefined &&
    Number(setup.manual_entry_price) > 0;
  if (hasManualEntry && Math.abs(Number(setup.manual_entry_price) - Number(setup.entry_price)) > 1e-12) {
    nextLines.push(
      state.candleSeries.createPriceLine({
        price: Number(setup.entry_price),
        color: "#6b7280",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: "AI ENTRY",
      }),
      state.candleSeries.createPriceLine({
        price: Number(setup.manual_entry_price),
        color: "#6b21a8",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: "ENTRY (MANUAL)",
      })
    );
  } else {
    nextLines.push(
      state.candleSeries.createPriceLine({
        price: hasManualEntry ? setup.manual_entry_price : setup.entry_price,
        color: "#1877f2",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: hasManualEntry ? "ENTRY (MANUAL)" : `ENTRY (${setup.entry_type})`,
      })
    );
  }
  if (!isSetupBoxMode) {
    nextLines.push(
      state.candleSeries.createPriceLine({
        price: setup.stop_loss,
        color: "#e41e3f",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Solid,
        axisLabelVisible: true,
        title: "STOP LOSS",
      })
    );
  }
  const tpRunner = getSetupTpRunnerState(setup);
  if (tpRunner.mode === "REMOVED") {
    nextLines.push(
      state.candleSeries.createPriceLine({
        price: setup.take_profit,
        color: "#6b7280",
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dotted,
        axisLabelVisible: true,
        title: "TP AWAL (DILEPAS • TRAILING)",
      })
    );
  } else if (tpRunner.mode === "EXTENDED" && tpRunner.effectiveTp) {
    nextLines.push(
      state.candleSeries.createPriceLine({
        price: setup.take_profit,
        color: "#6b7280",
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: "TP AWAL",
      })
    );
    if (!isSetupBoxMode) {
      nextLines.push(
        state.candleSeries.createPriceLine({
          price: tpRunner.effectiveTp,
          color: "#16a34a",
          lineWidth: 2,
          lineStyle: LightweightCharts.LineStyle.Solid,
          axisLabelVisible: true,
          title: "TAKE PROFIT (EXT)",
        })
      );
    }
  } else if (!isSetupBoxMode) {
    nextLines.push(
      state.candleSeries.createPriceLine({
        price: setup.take_profit,
        color: "#16a34a",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.Solid,
        axisLabelVisible: true,
        title: "TAKE PROFIT",
      })
    );
  }
  if (
    setup.sl_bep_price !== null &&
    setup.sl_bep_price !== undefined &&
    Number(setup.sl_bep_price) > 0
  ) {
    const slLineTitle = getAiSetupActionMeta(setup).isAiManaged ? classifyAiSlBadge(setup).label : "SL-BEP";
    nextLines.push(
      state.candleSeries.createPriceLine({
        price: Number(setup.sl_bep_price),
        color: "#f59e0b",
        lineWidth: 2,
        lineStyle: LightweightCharts.LineStyle.LargeDashed,
        axisLabelVisible: true,
        title: slLineTitle,
      })
    );
  }
  state.priceLines = nextLines;
}

function setDrawMode(mode) {
  state.drawMode = mode;
  document.querySelectorAll(".btn-chip[data-draw-mode]").forEach((b) => {
    b.classList.toggle("active", b.dataset.drawMode === mode);
  });
  if (mode === "setup" && state.selectedSetup) {
    ensureSetupPositionBox();
    state.activePositionId = SETUP_BOX_ID;
  }
  syncSetupPriceLines();
  renderPositionOverlay();
}

function fitAndUnlockChart() {
  if (!state.chart || !state.candleSeries) return;
  state.chart.priceScale("right").applyOptions({ autoScale: true });
  state.candleSeries.priceScale().applyOptions({ autoScale: true });
  state.chart.timeScale().fitContent();
  if (state.dssChart) {
    state.dssChart.priceScale("right").applyOptions({ autoScale: true });
    const r = state.chart.timeScale().getVisibleLogicalRange();
    if (r) state.dssChart.timeScale().setVisibleLogicalRange(r);
  }
  // Unlock autoScale after initial fit frame so user can drag chart freely up/down & left/right
  requestAnimationFrame(() => {
    if (state.chart && state.candleSeries) {
      state.candleSeries.priceScale().applyOptions({ autoScale: false });
      state.chart.priceScale("right").applyOptions({ autoScale: false });
      renderPositionOverlay();
    }
  });
}

function formatChartIntervalLabel(interval) {
  const map = {
    Min1: "1m",
    Min5: "5m",
    Min15: "15m",
    Min60: "1H",
    Hour4: "4H",
    Day1: "1D",
  };
  return map[interval] || interval || "";
}

function setChartLoading(isLoading, message = "Memuat data chart...") {
  state.chartLoading = Boolean(isLoading);
  const stage = document.getElementById("candlestick-stage");
  const overlay = document.getElementById("chart-loading-overlay");
  const textEl = document.getElementById("chart-loading-text");
  const dssWrap = document.getElementById("dss-chart-wrap");
  const subtitle = document.getElementById("chart-subtitle");

  if (stage) stage.classList.toggle("is-loading", state.chartLoading);
  if (dssWrap) dssWrap.classList.toggle("is-loading", state.chartLoading);
  if (overlay) {
    overlay.classList.toggle("hidden", !state.chartLoading);
    overlay.setAttribute("aria-busy", state.chartLoading ? "true" : "false");
  }
  if (state.chartLoading) {
    const label = message || "Memuat data chart...";
    if (textEl) textEl.textContent = label;
    if (subtitle) {
      subtitle.innerHTML = `<span class="setups-loader" aria-hidden="true"></span><span class="chart-subtitle-loading">${escapeHtml(label)}</span>`;
    }
  }
}

async function renderSetupChart(setup, isLiveRefresh = false, loadingLabel = "") {
  if (!setup) return;
  if (isLiveRefresh && (state.chartRefreshing || state.chartLoading)) return;

  const reqSeq = ++state.chartRequestSeq;
  const requestedInterval = state.chartInterval;
  state.chartRefreshing = true;
  initChartIfNeeded();
  const dirCls = setup.decision === "LONG" ? "badge-long" : "badge-short";
  document.getElementById("chart-title").innerHTML =
    `${escapeHtml(setup.symbol)} <span class="badge ${dirCls}">${escapeHtml(setup.decision)}</span> &mdash; ${escapeHtml(setup.strategy_used)}`;

  const isNewContext =
    state.renderedSetupId !== setup.id || state.renderedInterval !== requestedInterval;

  if (!isLiveRefresh) {
    const msg =
      loadingLabel || `Memuat chart ${setup.symbol} (${formatChartIntervalLabel(requestedInterval)})...`;
    setChartLoading(true, msg);
  }

  try {
    const chartData = await apiRequest(`/api/charts/${setup.symbol}?interval=${requestedInterval}&limit=300`);
    if (reqSeq !== state.chartRequestSeq) return;

    const candles = chartData.candles || [];
    state.chartCandles = candles;
    state.chartBarsCount = candles.length || 300;
    if (isNewContext) state.setupBox = null;
    const showVolume = document.getElementById("toggle-volume")?.checked ?? true;
    const showEma = document.getElementById("toggle-ema")?.checked ?? false;
    const showDss = document.getElementById("toggle-dss")?.checked ?? true;

    const latestCandle = candles.length ? candles[candles.length - 1] : null;
    if (isNewContext || !isLiveRefresh) {
      const priceFormat = computeChartPriceFormat(candles, setup);
      state.candleSeries.applyOptions({ priceFormat });
      state.ema21Series.applyOptions({ priceFormat });
      state.ema50Series.applyOptions({ priceFormat });
      state.ema200Series.applyOptions({ priceFormat });
      state.chart.applyOptions({
        localization: {
          locale: "id-ID",
          timeFormatter: formatChartJakartaTime,
          priceFormatter: (p) => (Number.isFinite(p) ? Number(p).toFixed(priceFormat.precision) : ""),
        },
      });
    }
    const canIncrementalUpdate =
      !isNewContext &&
      isLiveRefresh &&
      latestCandle &&
      state.lastCandleTime &&
      latestCandle.time >= state.lastCandleTime &&
      state.lastVolumeToggle === showVolume;

    if (canIncrementalUpdate) {
      state.candleSeries.update(latestCandle);
      if (showVolume) {
        state.volumeSeries.update({
          time: latestCandle.time,
          value: latestCandle.volume,
          color: latestCandle.close >= latestCandle.open ? "rgba(16, 185, 129, 0.45)" : "rgba(239, 68, 68, 0.45)",
        });
      }
      if (showEma) {
        if (chartData.ema21?.length) state.ema21Series.update(chartData.ema21[chartData.ema21.length - 1]);
        if (chartData.ema50?.length) state.ema50Series.update(chartData.ema50[chartData.ema50.length - 1]);
        if (chartData.ema200?.length) state.ema200Series.update(chartData.ema200[chartData.ema200.length - 1]);
      }
    } else {
      state.candleSeries.setData(candles);
      if (state.lastVolumeToggle !== showVolume || isNewContext) {
        state.candleSeries.priceScale().applyOptions({
          scaleMargins: { top: 0.06, bottom: showVolume ? 0.24 : 0.06 },
        });
        state.lastVolumeToggle = showVolume;
      }
      state.volumeSeries.setData(
        showVolume
          ? candles.map((c) => ({
              time: c.time,
              value: c.volume,
              color: c.close >= c.open ? "rgba(16, 185, 129, 0.45)" : "rgba(239, 68, 68, 0.45)",
            }))
          : []
      );
      state.ema21Series.setData(showEma ? chartData.ema21 : []);
      state.ema50Series.setData(showEma ? chartData.ema50 : []);
      state.ema200Series.setData(showEma ? chartData.ema200 : []);
    }
    state.lastCandleTime = latestCandle ? latestCandle.time : null;
    state.wsLastEma = {
      time: latestCandle ? latestCandle.time : null,
      ema21: chartData.ema21?.length ? chartData.ema21[chartData.ema21.length - 1].value : null,
      ema50: chartData.ema50?.length ? chartData.ema50[chartData.ema50.length - 1].value : null,
      ema200: chartData.ema200?.length ? chartData.ema200[chartData.ema200.length - 1].value : null,
      prevEma21: chartData.ema21?.length > 1 ? chartData.ema21[chartData.ema21.length - 2].value : null,
      prevEma50: chartData.ema50?.length > 1 ? chartData.ema50[chartData.ema50.length - 2].value : null,
      prevEma200: chartData.ema200?.length > 1 ? chartData.ema200[chartData.ema200.length - 2].value : null,
    };

    const dssWrap = document.getElementById("dss-chart-wrap");
    if (dssWrap) dssWrap.classList.toggle("hidden", !showDss);
    const dssArr = chartData.dss || [];
    const sigArr = chartData.dss_signal || [];
    state.dssByTime = {};
    for (let i = 0; i < dssArr.length; i += 1) {
      const t = dssArr[i].time;
      state.dssByTime[t] = {
        dss: dssArr[i].value,
        sig: sigArr[i] ? sigArr[i].value : null,
      };
    }
    state.latestDssMain = dssArr.length ? dssArr[dssArr.length - 1].value : null;
    state.latestDssSig = sigArr.length ? sigArr[sigArr.length - 1].value : null;
    updateDssLegend(state.latestDssMain, state.latestDssSig);

    if (showDss && state.dssChart) {
      if (canIncrementalUpdate && dssArr.length && sigArr.length) {
        state.dssSeries.update(dssArr[dssArr.length - 1]);
        state.dssSignalSeries.update(sigArr[sigArr.length - 1]);
      } else {
        state.dssSeries.setData(dssArr);
        state.dssSignalSeries.setData(sigArr);
        const dssEl = document.getElementById("dss-chart");
        if (dssEl && dssEl.clientWidth > 0 && dssEl.clientHeight > 0) {
          state.dssChart.applyOptions({
            width: dssEl.clientWidth,
            height: dssEl.clientHeight,
          });
        }
        state.dssChart.priceScale("right").applyOptions({ autoScale: true });
      }
    } else if (state.dssSeries && state.dssSignalSeries) {
      state.dssSeries.setData([]);
      state.dssSignalSeries.setData([]);
    }

    const lastCandle = latestCandle;
    const liveStr = lastCandle ? ` • Live: ${fmtPrice(lastCandle.close)}` : "";
    document.getElementById("chart-subtitle").textContent =
      `Interval ${requestedInterval}${liveStr} • Status: ${setup.status} • Update ${formatJakartaTime()}`;

    if (isNewContext || !isLiveRefresh) {
      if (state.drawMode === "setup") {
        ensureSetupPositionBox();
      }
      syncSetupPriceLines();
      if (isNewContext) {
        fitAndUnlockChart();
      }
      state.renderedSetupId = setup.id;
      state.renderedInterval = requestedInterval;
    }
    syncChartWsSubscription();
    scheduleOverlayRender();
  } catch (err) {
    if (reqSeq !== state.chartRequestSeq) return;
    if (!isLiveRefresh) {
      document.getElementById("chart-subtitle").textContent =
        `Gagal memuat chart ${setup.symbol} (${formatChartIntervalLabel(requestedInterval)})`;
      showToast(`Gagal memuat chart ${setup.symbol}: ${err.message}`, true);
    }
  } finally {
    if (reqSeq === state.chartRequestSeq) {
      state.chartRefreshing = false;
      if (!isLiveRefresh || state.chartLoading) {
        setChartLoading(false);
      }
    }
  }
}

function selectSetup(setup) {
  const symbolChanged = state.selectedSetup && state.selectedSetup.symbol !== setup.symbol;
  state.selectedSetup = setup;
  state.setupBox = null;
  if (symbolChanged && state.drawnPositions.length) {
    state.drawnPositions = [];
    state.activePositionId = null;
  }
  renderPositionOverlay();
  document.querySelectorAll("#setups-tbody tr[data-id]").forEach((tr) => {
    tr.classList.toggle("selected", Number(tr.dataset.id) === setup.id);
  });

  const effEntry = setup.manual_entry_price ?? setup.entry_price;
  const pairMexc = String(setup.symbol || "").replace(/_/g, "");
  document.getElementById("setup-detail-body").classList.remove("hidden");
  const dPairMexc = document.getElementById("d-pair-mexc");
  if (dPairMexc) dPairMexc.textContent = pairMexc || "-";
  document.getElementById("d-entry-type").textContent = setup.manual_entry_price ? "MANUAL" : setup.entry_type;
  document.getElementById("d-entry").textContent = fmtPrice(effEntry);
  document.getElementById("d-sl").textContent = setup.sl_bep_price
    ? `${fmtPrice(setup.stop_loss)} (BEP: ${fmtPrice(setup.sl_bep_price)})`
    : fmtPrice(setup.stop_loss);
  const tpRunnerDetail = getSetupTpRunnerState(setup);
  document.getElementById("d-tp").textContent =
    tpRunnerDetail.mode === "REMOVED"
      ? `Open / Trailing (Plan awal: ${fmtPrice(tpRunnerDetail.originalTp)})`
      : tpRunnerDetail.mode === "EXTENDED" && tpRunnerDetail.effectiveTp
      ? `${fmtPrice(tpRunnerDetail.effectiveTp)} (Ext • Plan awal: ${fmtPrice(tpRunnerDetail.originalTp)})`
      : fmtPrice(setup.take_profit);
  const dTp50Row = document.getElementById("d-tp50-row");
  const dTp50Label = document.getElementById("d-tp50-label");
  const dTp50Val = document.getElementById("d-tp50");
  const tpMsDetail = computeSetupTpMilestone(setup);
  if (dTp50Row && dTp50Val) {
    if (tpMsDetail) {
      if (dTp50Label) dTp50Label.textContent = `TP ${tpMsDetail.pct}%`;
      dTp50Val.textContent = fmtPrice(tpMsDetail.price);
      dTp50Row.classList.remove("hidden");
    } else {
      dTp50Row.classList.add("hidden");
    }
  }
  document.getElementById("d-rr-conf").textContent = `${Number(setup.risk_reward_ratio).toFixed(2)}R / ${setup.confidence}%`;
  const bepBanner = document.getElementById("d-bep-suggest-banner");
  if (bepBanner) {
    if (setup.tp50_hit_at) {
      const pctLbl = setup.tp50_hit_pct || 50;
      const pxStr = setup.tp50_hit_price ? ` (${fmtPrice(setup.tp50_hit_price)})` : "";
      const timeStr = formatJakartaDateTime(setup.tp50_hit_at);
      bepBanner.classList.remove("hidden");
      bepBanner.classList.add("is-done");
      const bepDoneTxt = setup.sl_bep_price
        ? ` \u2022 SL-BEP terpasang (${fmtPrice(setup.sl_bep_price)})`
        : "";
      bepBanner.innerHTML = `
        <div class="bep-suggest-text">
          <strong>Pernah mencapai &ge;${pctLbl}% to TP${escapeHtml(pxStr)}</strong>
          <span>Tercapai pada <b>${escapeHtml(timeStr)}</b>${escapeHtml(bepDoneTxt)}</span>
        </div>
      `;
    } else {
      bepBanner.classList.add("hidden");
      bepBanner.innerHTML = "";
    }
  }
  renderSetupMexcOrderBox(setup);

  document.getElementById("d-regime").textContent = setup.market_regime;
  document.getElementById("d-ai-model").textContent = `${setup.llm_provider || "-"} / ${setup.llm_model || "-"}`;
  document.getElementById("d-expires").textContent = formatJakartaDateTime(setup.expires_at);
  document.getElementById("d-manual-entry").textContent = setup.manual_entry_price
    ? `${fmtPrice(setup.manual_entry_price)} (AI: ${fmtPrice(setup.entry_price)})`
    : "-";
  document.getElementById("d-resolved-price").textContent = setup.resolved_price
    ? fmtPrice(setup.resolved_price)
    : "-";

  const scanRefBox = document.getElementById("d-scan-run-box");
  if (scanRefBox) {
    const meta = resolveSetupStrategyMeta(setup);
    const runBadge = setup.scan_run_id
      ? `<button type="button" class="run-id-chip" id="btn-detail-run-chip" title="Klik untuk melihat detail Scan Run #${setup.scan_run_id}">Scan Run #${setup.scan_run_id}</button>`
      : `<span class="badge badge-neutral" title="Riwayat scan untuk setup ini telah dibersihkan (pruned) atau tidak tertaut">Riwayat Scan Dihapus</span>`;
    const runTimeStr = setup.scan_run_started_at
      ? ` &bull; <span class="subtitle-sm">${escapeHtml(formatJakartaDateTime(setup.scan_run_started_at))}</span>`
      : "";
    const runEvalBtn = setup.scan_run_id
      ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-detail-open-run">Lihat Evaluasi Scan #${setup.scan_run_id}</button>`
      : "";
    const profBits = [
      meta.holdingPeriod ? `Lama Trade: <b>${escapeHtml(meta.holdingPeriod)}</b>` : null,
      meta.tradeStyle ? `Gaya: <b>${escapeHtml(meta.tradeStyle)}</b>` : null,
      meta.htf || meta.ltf ? `TF: <b>${escapeHtml(meta.htf || "-")}/${escapeHtml(meta.ltf || "-")}</b>` : null,
      meta.klineLimit ? `Candles: <b>${meta.klineLimit}</b>` : null,
      meta.expiryHours ? `Expiry: <b>${meta.expiryHours}j</b>` : null,
    ]
      .filter(Boolean)
      .join(" &bull; ");
    scanRefBox.classList.remove("hidden");
    scanRefBox.innerHTML = `
      <div class="scan-ref-header">
        <div><strong>Referensi Scan &amp; Experiment:</strong> ${runBadge}${runTimeStr}</div>
        ${runEvalBtn}
      </div>
      ${profBits ? `<div><strong>Strategi (${escapeHtml(setup.strategy_used)}):</strong> ${profBits}</div>` : ""}
      ${buildScanSettingsHtml(setup.scan_run_settings, setup.strategy_used)}
    `;
    const openDetailRun = () => {
      if (setup.scan_run_id) openScanEvaluationsModal(setup.scan_run_id);
    };
    document.getElementById("btn-detail-open-run")?.addEventListener("click", openDetailRun);
    document.getElementById("btn-detail-run-chip")?.addEventListener("click", openDetailRun);
    bindEvalSettingsToggle(scanRefBox, "detailScanSettingsExpanded");
  }
  document.getElementById("d-rationale").textContent = setup.rationale;
  const rawInv = String(setup.invalidation_reason ?? "").trim();
  const isPlaceholderInv = /^(null|none|n\/a|na|nil|undefined|-|tidak ada)\.?$/i.test(rawInv);
  document.getElementById("d-invalidation").textContent =
    rawInv && !isPlaceholderInv
      ? rawInv
      : `Setup batal jika harga menembus Stop Loss (${fmtPrice(setup.stop_loss)}) atau struktur tren patah sebelum entry.`;
  renderSetupInvalidationUI(setup);

  const reasonBox = document.getElementById("d-ai-reasoning");
  if (reasonBox) {
    const aiPay = setup.ai_payload || {};
    const htfTxt = (aiPay.htf_analysis || "").trim();
    const ltfTxt = (aiPay.ltf_trigger_analysis || "").trim();
    const chk = aiPay.checklist && typeof aiPay.checklist === "object" ? aiPay.checklist : null;
    if (htfTxt || ltfTxt || chk) {
      const chkLabels = [
        ["htf_trend_ok", "HTF Trend"],
        ["pullback_or_level_ok", "Level/Pullback"],
        ["trigger_candle_ok", "Trigger Candle"],
        ["volume_ok", "Volume"],
        ["momentum_ok", "Momentum"],
        ["rr_ok", "R:R"],
      ];
      const chkHtml = chk
        ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">${chkLabels
            .map(([k, lbl]) => {
              const ok = Boolean(chk[k]);
              const cls = ok ? "badge-hit-tp" : "badge-hit-sl";
              return `<span class="badge ${cls}">${ok ? "✓" : "✗"} ${lbl}</span>`;
            })
            .join("")}</div>`
        : "";
      reasonBox.innerHTML = `${htfTxt ? `<h4>HTF Analysis</h4><p>${escapeHtml(htfTxt)}</p>` : ""}${
        ltfTxt ? `<h4>LTF Trigger Analysis</h4><p>${escapeHtml(ltfTxt)}</p>` : ""
      }${chkHtml ? `<h4>Checklist Konfluensi</h4>${chkHtml}` : ""}${criticDetailHtml(setup)}`;
      reasonBox.classList.remove("hidden");
    } else if (criticInfo(setup)) {
      reasonBox.innerHTML = criticDetailHtml(setup);
      reasonBox.classList.remove("hidden");
    } else {
      reasonBox.innerHTML = "";
      reasonBox.classList.add("hidden");
    }
  }
  const ltf = setup.features_snapshot?.ltf_15m || {};
  const htf = setup.features_snapshot?.htf_1h || {};
  const ticker = setup.features_snapshot?.market_ticker || {};
  document.getElementById("d-indicators").innerHTML = `
    <div class="snap-item"><span>HTF 1H Bias</span><strong>${htf.ema_bias || "-"}</strong></div>
    <div class="snap-item"><span>LTF RSI 14</span><strong>${ltf.rsi14 ?? "-"}</strong></div>
    <div class="snap-item"><span>LTF Vol Ratio</span><strong>${ltf.volume_ratio ?? "-"}x</strong></div>
    <div class="snap-item"><span>Funding Rate</span><strong>${ticker.funding_rate ?? "-"}</strong></div>
    <div class="snap-item"><span>Support (15m)</span><strong>${fmtPrice(ltf.nearest_support)}</strong></div>
    <div class="snap-item"><span>Resistance (15m)</span><strong>${fmtPrice(ltf.nearest_resistance)}</strong></div>
    <div class="snap-item"><span>ATR 14 (15m)</span><strong>${fmtPrice(ltf.atr14)} (${ltf.atr_pct ?? "-"}%)</strong></div>
    <div class="snap-item"><span>24h Volume</span><strong>$${Number(ticker.quote_volume_24h || 0).toLocaleString()}</strong></div>
  `;

  renderSetupHistory(setup);
  renderSetupChart(setup);
}

function renderSetupInvalidationUI(setup) {
  const banner = document.getElementById("d-invalidation-banner");
  const badge = document.getElementById("d-invalidation-badge");
  const metaEl = document.getElementById("d-invalidation-meta");
  const aiBtn = document.getElementById("btn-check-invalidation-ai");
  const isActive = Boolean(setup && ACTIVE_STATUS_SET.has(setup.status));

  if (aiBtn) {
    aiBtn.classList.toggle("hidden", !isActive);
  }

  const invSt = String(setup?.invalidation_status || "").toUpperCase();
  const invSrc = setup?.invalidation_source || "AUTO";
  const invDetail = String(setup?.invalidation_detail || "").trim();
  const checkedStr = setup?.invalidation_checked_at
    ? formatJakartaDateTime(setup.invalidation_checked_at)
    : "";

  if (badge) {
    badge.className = "badge hidden";
    if (invSt === "INVALIDATED") {
      badge.className = "badge badge-inv-invalid";
      badge.textContent = `INVALID (${invSrc})`;
    } else if (invSt === "WARNING") {
      badge.className = "badge badge-inv-warn";
      badge.textContent = `WASPADA (${invSrc})`;
    } else if (invSt === "VALID") {
      badge.className = "badge badge-inv-valid";
      badge.textContent = `VALID (${invSrc})`;
    }
  }

  if (metaEl) {
    if (invSt && (invDetail || checkedStr)) {
      const parts = [];
      if (checkedStr) parts.push(`Terakhir dicek (${invSrc}): ${checkedStr}`);
      if (invDetail) parts.push(invDetail);
      metaEl.textContent = parts.join(" • ");
      metaEl.classList.remove("hidden");
    } else {
      metaEl.textContent = "";
      metaEl.classList.add("hidden");
    }
  }

  if (banner) {
    if (isActive && (invSt === "INVALIDATED" || invSt === "WARNING")) {
      const isInv = invSt === "INVALIDATED";
      const stageTag =
        setup.status === "OPEN" || setup.status === "EXTENDED"
          ? "Setup Masih OPEN"
          : `Posisi Sudah Entry (${setup.status})`;
      const titleText = isInv
        ? `Peringatan Invalidasi Setup (${invSrc}) — ${stageTag}`
        : `Waspada Validitas Setup (${invSrc}) — ${stageTag}`;
      banner.className = `invalidation-banner ${isInv ? "" : "is-warning"}`.trim();
      banner.innerHTML = `
        <div class="bep-suggest-text">
          <strong>${escapeHtml(titleText)}</strong>
          <span>${escapeHtml(invDetail || setup.invalidation_reason || "-")}${
            checkedStr ? ` &bull; <b>${escapeHtml(checkedStr)}</b>` : ""
          }</span>
        </div>
        <button type="button" id="btn-banner-recheck-ai" class="btn btn-secondary btn-sm">Cek Ulang (AI)</button>
      `;
      document.getElementById("btn-banner-recheck-ai")?.addEventListener("click", () => {
        triggerSelectedSetupInvalidationAI();
      });
    } else {
      banner.className = "invalidation-banner hidden";
      banner.innerHTML = "";
    }
  }
}

async function triggerSelectedSetupInvalidationAI() {
  const setup = state.selectedSetup;
  if (!setup) return;
  const aiBtn = document.getElementById("btn-check-invalidation-ai");
  const bannerBtn = document.getElementById("btn-banner-recheck-ai");
  const origLabel = aiBtn ? aiBtn.textContent : "Cek Validitas (AI)";
  if (aiBtn) {
    aiBtn.disabled = true;
    aiBtn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span>Mengecek AI...`;
  }
  if (bannerBtn) {
    bannerBtn.disabled = true;
    bannerBtn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span>Mengecek AI...`;
  }
  try {
    const res = await apiRequest(`/api/setups/${setup.id}/check-invalidation-ai`, {
      method: "POST",
    });
    const updatedFields = {
      invalidation_status: res.invalidation_status,
      invalidation_detail: res.invalidation_detail,
      invalidation_source: res.invalidation_source || "AI",
      invalidation_checked_at: res.invalidation_checked_at,
    };
    Object.assign(setup, updatedFields);
    const inList = (state.setups || []).find((x) => x.id === setup.id);
    if (inList) Object.assign(inList, updatedFields);
    renderSetupInvalidationUI(setup);
    loadSetups({ silentSound: true });
    const st = String(res.invalidation_status || "VALID").toUpperCase();
    showToast(
      `Hasil Cek AI (${setup.symbol}): ${st} — ${res.invalidation_detail || ""}`,
      st === "INVALIDATED"
    );
  } catch (err) {
    showToast(`Gagal cek invalidasi AI: ${err.message}`, true);
  } finally {
    if (aiBtn) {
      aiBtn.disabled = false;
      aiBtn.textContent = origLabel;
    }
  }
}

function criticDetailHtml(setup) {
  const ci = criticInfo(setup);
  if (!ci) return "";
  const head =
    ci.kind === "warn"
      ? `<span class="badge badge-inv-warn">&#9888; ${escapeHtml(ci.label)}</span>`
      : ci.kind === "skip"
        ? `<span class="badge badge-muted">${escapeHtml(ci.label)}</span>`
        : `<span class="badge badge-hit-tp">&#10003; ${escapeHtml(ci.label)}</span>`;
  const flags = ci.flags.length
    ? `<ul style="margin:6px 0 0 18px;">${ci.flags.map((f) => `<li>${escapeHtml(f)}</li>`).join("")}</ul>`
    : "";
  const note =
    ci.kind === "warn"
      ? `<div class="subtitle-sm" style="margin-top:4px;">Mode SARAN: setup tetap ditampilkan — putuskan sendiri sebelum entry manual.</div>`
      : "";
  return `<h4>AI Critic (Tahap 2)</h4><div>${head}</div>${ci.reason ? `<p>${escapeHtml(ci.reason)}</p>` : ""}${flags}${note}`;
}

function criticInfo(setup) {
  const c = (setup && setup.ai_payload && setup.ai_payload.ai_critic) || null;
  if (!c || typeof c !== "object") return null;
  const flags = Array.isArray(c.risk_flags) ? c.risk_flags.filter(Boolean) : [];
  const reason = String(c.reason || "").trim();
  if (c.skipped) return { kind: "skip", label: "Critic gagal", tip: reason || "Critic tidak memberi jawaban (fail-open)", flags, reason };
  if (c.verdict === "REJECT") {
    return { kind: "warn", label: "Critic: berisiko", tip: [reason, ...flags].filter(Boolean).join(" • "), flags, reason };
  }
  return { kind: "ok", label: "Critic: OK", tip: reason || "Tidak ada cacat fatal", flags, reason };
}

function renderSetupHistory(setup) {
  const box = document.getElementById("d-history-list");
  if (!box) return;
  const aiPay = setup.ai_payload || {};
  const initEntry = aiPay.entry_price ?? setup.entry_price;
  const initSl = aiPay.stop_loss ?? setup.stop_loss;
  const initTp = aiPay.take_profit ?? setup.take_profit;
  const createdBaselineHtml = `<div class="history-item"><div><span class="badge badge-open">CREATED</span> <strong>Setup dibuat oleh sistem (AI ${escapeHtml(setup.entry_type || "-")})</strong> &bull; E: <b>${fmtPrice(initEntry)}</b> &bull; SL: <b>${fmtPrice(initSl)}</b> &bull; TP: <b>${fmtPrice(initTp)}</b></div><span class="subtitle-sm">${escapeHtml(formatJakartaDateTime(setup.created_at))}</span></div>`;

  const rows = [];
  if (Array.isArray(setup.status_history) && setup.status_history.length) {
    const hasCreated = setup.status_history.some((h) => h && h.event === "CREATED");
    if (!hasCreated) {
      rows.push(createdBaselineHtml);
    }
    for (const h of setup.status_history) {
      const timeTxt = h.at ? formatJakartaDateTime(h.at) : "-";
      if (h.event === "CREATED") {
        const cEntry = h.price ?? initEntry;
        const cSl = h.stop_loss ?? initSl;
        const cTp = h.take_profit ?? initTp;
        rows.push(
          `<div class="history-item"><div><span class="badge badge-open">CREATED</span> <strong>Setup dibuat oleh sistem (AI ${escapeHtml(setup.entry_type || "-")})</strong> &bull; E: <b>${fmtPrice(cEntry)}</b> &bull; SL: <b>${fmtPrice(cSl)}</b> &bull; TP: <b>${fmtPrice(cTp)}</b></div><span class="subtitle-sm">${escapeHtml(timeTxt)}</span></div>`
        );
        continue;
      }
      const pxTxt = h.price ? ` @ ${fmtPrice(h.price)}` : "";
      const slTpTxt =
        h.stop_loss != null && h.take_profit != null && (h.event === "MANUAL_TAKEN" || h.event === "RESET_OPEN" || h.event === "EXTENDED")
          ? ` (SL: ${fmtPrice(h.stop_loss)}, TP: ${fmtPrice(h.take_profit)})`
          : "";
      const expTxt = h.new_expires_at
        ? ` &bull; <span class="text-accent">Expiry baru: ${escapeHtml(formatJakartaDateTime(h.new_expires_at))}</span>`
        : "";
      rows.push(
        `<div class="history-item"><div><span class="badge badge-neutral">${escapeHtml(h.event || h.status)}</span> <strong>${escapeHtml(h.note || h.status || "")}</strong>${pxTxt}${slTpTxt}${expTxt}</div><span class="subtitle-sm">${escapeHtml(timeTxt)}</span></div>`
      );
    }
  } else {
    rows.push(createdBaselineHtml);
    if (setup.entry_hit_at) {
      rows.push(`<div class="history-item"><div><span class="badge badge-entry-hit">ENTRY_HIT</span> Tersentuh Entry @ ${fmtPrice(setup.entry_price)}</div><span class="subtitle-sm">${escapeHtml(formatJakartaDateTime(setup.entry_hit_at))}</span></div>`);
    }
    if (setup.missed_tp_at) {
      rows.push(`<div class="history-item"><div><span class="badge badge-missed-tp">TP NO ENTRY</span> Harga tembus TP @ ${fmtPrice(setup.missed_tp_price)} tanpa Entry</div><span class="subtitle-sm">${escapeHtml(formatJakartaDateTime(setup.missed_tp_at))}</span></div>`);
    }
    if (setup.resolved_at) {
      rows.push(`<div class="history-item"><div><span class="badge badge-neutral">${escapeHtml(setup.status)}</span> Selesai @ ${fmtPrice(setup.resolved_price)}</div><span class="subtitle-sm">${escapeHtml(formatJakartaDateTime(setup.resolved_at))}</span></div>`);
    }
  }
  box.innerHTML = rows.join("");
}

function parseOptionalFloatText(raw) {
  if (raw === null || raw === undefined) return null;
  const clean = String(raw).trim().replace(",", ".");
  if (!clean) return null;
  const num = Number(clean);
  return Number.isFinite(num) && num > 0 ? num : NaN;
}

async function updateManualStatus(newStatus, overrides = null) {
  if (!state.selectedSetup) return;
  const notes = overrides ? overrides.manual_notes : (state.selectedSetup.manual_notes || "");
  let manualEntry = null;
  let resolvedPrice = null;
  let stopLoss = null;
  let takeProfit = null;

  if (overrides) {
    manualEntry = overrides.manual_entry_price;
    resolvedPrice = overrides.resolved_price;
    stopLoss = overrides.stop_loss ?? null;
    takeProfit = overrides.take_profit ?? null;
  }

  try {
    const bodyObj = {
      status: newStatus,
      manual_entry_price: manualEntry,
      resolved_price: resolvedPrice,
      manual_notes: notes,
    };
    if (stopLoss !== null) bodyObj.stop_loss = stopLoss;
    if (takeProfit !== null) bodyObj.take_profit = takeProfit;
    if (overrides && overrides.sl_bep_price !== null && overrides.sl_bep_price !== undefined) {
      bodyObj.sl_bep_price = overrides.sl_bep_price;
    }
    if (overrides && overrides.live_price !== null && overrides.live_price !== undefined) {
      bodyObj.live_price = overrides.live_price;
    }
    if (overrides && overrides.extend_hours !== null && overrides.extend_hours !== undefined) {
      bodyObj.extend_hours = overrides.extend_hours;
    }

    const updated = await apiRequest(`/api/setups/${state.selectedSetup.id}/status`, {
      method: "PATCH",
      body: JSON.stringify(bodyObj),
    });
    state.selectedSetup = updated;
    selectSetup(updated);
    showToast(`Setup ${updated.symbol} diperbarui ke ${updated.status}`);
    await Promise.all([loadSetups(), loadAnalytics()]);
    return true;
  } catch (err) {
    showToast(err.message, true);
    return false;
  }
}

function syncEditStatusFields(setup) {
  const statusVal = document.getElementById("edit-status-select").value;
  const entryWrap = document.getElementById("edit-manual-entry-wrap");
  const riskWrap = document.getElementById("edit-risk-levels-wrap");
  const extendWrap = document.getElementById("edit-extend-hours-wrap");
  const bepWrap = document.getElementById("edit-sl-bep-wrap");
  const closeWrap = document.getElementById("edit-close-price-wrap");
  const closeLabel = document.getElementById("edit-close-price-label");
  const closeInput = document.getElementById("edit-close-price");

  const showEntry =
    statusVal === "OPEN" ||
    statusVal === "EXTENDED" ||
    statusVal === "MANUAL_TAKEN" ||
    statusVal === "ENTRY_HIT" ||
    statusVal === "CLOSED_MANUAL_TP" ||
    statusVal === "CLOSED_MANUAL_CL";
  const showRiskLevels =
    statusVal === "MANUAL_TAKEN" ||
    statusVal === "ENTRY_HIT" ||
    statusVal === "EXTENDED" ||
    statusVal === "OPEN";
  const showExtend = statusVal === "EXTENDED";
  const showBep = statusVal === "MOVE_SL_BEP";
  const showClose = statusVal === "CLOSED_MANUAL_TP" || statusVal === "CLOSED_MANUAL_CL";

  entryWrap.classList.toggle("hidden", !showEntry);
  if (riskWrap) riskWrap.classList.toggle("hidden", !showRiskLevels);
  if (extendWrap) extendWrap.classList.toggle("hidden", !showExtend);
  if (bepWrap) bepWrap.classList.toggle("hidden", !showBep);
  closeWrap.classList.toggle("hidden", !showClose);

  if (statusVal === "CLOSED_MANUAL_TP") {
    closeLabel.textContent = "Harga Close TP (Take Profit)";
    if (!closeInput.value && setup) closeInput.value = setup.resolved_price ?? setup.take_profit ?? "";
  } else if (statusVal === "CLOSED_MANUAL_CL") {
    closeLabel.textContent = "Harga Close CL (Cut Loss)";
    if (!closeInput.value && setup) closeInput.value = setup.resolved_price ?? setup.stop_loss ?? "";
  }
}

function openEditStatusModal(setup, presetStatus = null) {
  if (!setup) return;
  state.editingSetup = setup;
  document.getElementById("edit-status-title").textContent = `Edit Status: ${setup.symbol} (${setup.decision})`;

  const sel = document.getElementById("edit-status-select");
  const allowed = new Set(["OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN", "MANUAL_SKIPPED", "CLOSED_MANUAL_TP", "CLOSED_MANUAL_CL", "EXPIRED", "MOVE_SL_BEP"]);
  if (presetStatus && allowed.has(presetStatus)) {
    sel.value = presetStatus;
  } else {
    sel.value = allowed.has(setup.status) ? setup.status : "MANUAL_TAKEN";
  }

  const meta = resolveSetupStrategyMeta(setup);
  const extInput = document.getElementById("edit-extend-hours");
  if (extInput) extInput.value = meta.expiryHours || 12;

  document.getElementById("edit-manual-entry").value = setup.manual_entry_price ?? setup.entry_price ?? "";
  const bepInput = document.getElementById("edit-sl-bep-price");
  if (bepInput) bepInput.value = setup.sl_bep_price ?? setup.manual_entry_price ?? setup.entry_price ?? "";
  document.getElementById("edit-stop-loss").value = setup.stop_loss ?? "";
  document.getElementById("edit-take-profit").value = setup.take_profit ?? "";
  document.getElementById("edit-close-price").value = setup.resolved_price ?? "";
  document.getElementById("edit-manual-notes").value = setup.manual_notes || "";

  syncEditStatusFields(setup);
  document.getElementById("edit-status-modal").classList.remove("hidden");
}

// --- AI Models & Provider Settings Modal ---

function syncScanIntervalState() {
  const intervalWrap = document.getElementById("wrap-cfg-scan-interval");
  const intervalInput = document.getElementById("cfg-scan-interval");
  const checked = document.querySelector('input[name="scan_mode"]:checked');
  const isManual = checked ? checked.value === "manual" : false;
  if (intervalInput) {
    intervalInput.disabled = isManual;
    intervalInput.title = isManual
      ? "Nonaktif pada mode Manual Only. Pilih Auto Scan untuk mengatur interval."
      : "Jeda waktu antar siklus auto-scan (menit).";
  }
  if (intervalWrap) intervalWrap.classList.toggle("is-field-disabled", isManual);
}

function syncTelegramDetailsVisibility() {
  const enabled = document.getElementById("cfg-telegram-enabled")?.checked ?? false;
  document.getElementById("cfg-telegram-details-wrapper")?.classList.toggle("hidden", !enabled);
}

function syncTelegramFieldsUI(scannerCfg) {
  const enabledEl = document.getElementById("cfg-telegram-enabled");
  if (enabledEl) enabledEl.checked = Boolean(scannerCfg.telegram_enabled);
  const tokenInput = document.getElementById("cfg-telegram-bot-token");
  if (tokenInput) tokenInput.value = "";
  const clearTokenEl = document.getElementById("cfg-clear-telegram-token");
  if (clearTokenEl) clearTokenEl.checked = false;
  const statusEl = document.getElementById("cfg-telegram-token-status");
  if (statusEl) {
    statusEl.textContent = scannerCfg.has_telegram_bot_token
      ? `Bot Token tersimpan (${scannerCfg.telegram_bot_token_masked || "••••••••"}). Kosongkan input jika tidak ingin mengubah.`
      : "Belum ada Bot Token tersimpan.";
  }
  const chatEl = document.getElementById("cfg-telegram-chat-id");
  if (chatEl) chatEl.value = scannerCfg.telegram_chat_id || "";
  const nsEl = document.getElementById("cfg-tg-notify-new-setup");
  if (nsEl) nsEl.checked = scannerCfg.telegram_notify_new_setup !== false;
  const ehEl = document.getElementById("cfg-tg-notify-entry-hit");
  if (ehEl) ehEl.checked = scannerCfg.telegram_notify_entry_hit !== false;
  const tp50El = document.getElementById("cfg-tg-notify-tp50-bep");
  if (tp50El) tp50El.checked = scannerCfg.telegram_notify_tp50_bep !== false;
  const tpslEl = document.getElementById("cfg-tg-notify-tp-sl");
  if (tpslEl) tpslEl.checked = scannerCfg.telegram_notify_tp_sl !== false;
  syncTelegramDetailsVisibility();
}

function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function readSetupStrategyFilterFromDom() {
  const checked = Array.from(
    document.querySelectorAll('#filter-strategy-options input[name="setup_strategy_filter"]:checked')
  ).map((cb) => cb.value);
  state.setupStrategyFilter = checked;
  return checked;
}

function updateSetupStrategyFilterLabel() {
  const labelEl = document.getElementById("filter-strategy-label");
  if (!labelEl) return;
  const selected = Array.isArray(state.setupStrategyFilter) ? state.setupStrategyFilter : [];
  const total = state.strategies.length;
  if (!selected.length) {
    labelEl.textContent = "Semua Strategi";
    return;
  }
  if (total && selected.length >= total) {
    labelEl.textContent = `Semua Strategi (${selected.length})`;
    return;
  }
  if (selected.length === 1) {
    labelEl.textContent = selected[0];
    return;
  }
  const preview = selected.slice(0, 2).join(", ");
  labelEl.textContent = selected.length <= 2 ? preview : `${preview} +${selected.length - 2}`;
}

function closeStrategyFilterMenu() {
  const menu = document.getElementById("filter-strategy-menu");
  const btn = document.getElementById("btn-filter-strategy");
  if (menu) menu.classList.add("hidden");
  if (btn) btn.setAttribute("aria-expanded", "false");
}

function renderStrategyFilterDropdown() {
  const wrap = document.getElementById("filter-strategy-options");
  if (!wrap) return;
  const prevSelected = new Set(Array.isArray(state.setupStrategyFilter) ? state.setupStrategyFilter : []);
  const names = state.strategies.map((s) => s.name);
  // Keep selection only for strategies that still exist.
  state.setupStrategyFilter = names.filter((n) => prevSelected.has(n));

  if (!names.length) {
    wrap.innerHTML = `<div class="multi-select-empty subtitle-sm">Belum ada strategi.</div>`;
    updateSetupStrategyFilterLabel();
    return;
  }

  wrap.innerHTML = names
    .map(
      (n) => `
      <label class="multi-select-option" title="${escapeHtml(n)}">
        <input type="checkbox" name="setup_strategy_filter" value="${escapeHtml(n)}" ${state.setupStrategyFilter.includes(n) ? "checked" : ""} />
        <span>${escapeHtml(n)}</span>
      </label>`
    )
    .join("");

  wrap.querySelectorAll('input[name="setup_strategy_filter"]').forEach((cb) => {
    cb.addEventListener("change", () => {
      readSetupStrategyFilterFromDom();
      updateSetupStrategyFilterLabel();
      state.setupsPage = 1;
      loadSetups();
    });
  });

  updateSetupStrategyFilterLabel();
}

function setSetupStrategyFilterSelection(names, reload = true) {
  const valid = new Set(state.strategies.map((s) => s.name));
  state.setupStrategyFilter = (names || []).filter((n) => valid.has(n));
  const wrap = document.getElementById("filter-strategy-options");
  if (wrap) {
    wrap.querySelectorAll('input[name="setup_strategy_filter"]').forEach((cb) => {
      cb.checked = state.setupStrategyFilter.includes(cb.value);
    });
  }
  updateSetupStrategyFilterLabel();
  if (reload) {
    state.setupsPage = 1;
    loadSetups();
  }
}

async function loadStrategies() {
  try {
    state.strategies = await apiRequest("/api/strategies");
    renderStrategyFilterDropdown();
  } catch (err) {
    console.warn("Failed loading strategies:", err);
  }
}

function closeRunFilterMenu() {
  const menu = document.getElementById("filter-run-menu");
  const btn = document.getElementById("btn-filter-run");
  if (menu) menu.classList.add("hidden");
  if (btn) btn.setAttribute("aria-expanded", "false");
}

function updateSetupRunFilterLabel() {
  const labelEl = document.getElementById("filter-run-label");
  const chipsEl = document.getElementById("filter-run-chips");
  const selected = Array.isArray(state.setupRunIdFilter) ? state.setupRunIdFilter : [];

  if (labelEl) {
    if (!selected.length) {
      labelEl.textContent = "Semua Run ID";
    } else if (selected.length <= 2) {
      labelEl.textContent = `Run ${selected.map((id) => `#${id}`).join(", ")}`;
    } else {
      labelEl.textContent = `Run ${selected.slice(0, 2).map((id) => `#${id}`).join(", ")} +${selected.length - 2}`;
    }
  }

  if (chipsEl) {
    if (!selected.length) {
      chipsEl.innerHTML = "";
      chipsEl.classList.add("hidden");
    } else {
      chipsEl.classList.remove("hidden");
      chipsEl.innerHTML = selected
        .map(
          (id) =>
            `<span class="run-select-chip">#${escapeHtml(String(id))}<button type="button" data-remove-run-chip="${escapeHtml(String(id))}" aria-label="Hapus Run #${escapeHtml(String(id))}">&times;</button></span>`
        )
        .join("");
      chipsEl.querySelectorAll("button[data-remove-run-chip]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const rmId = Number(btn.dataset.removeRunChip);
          setSetupRunFilterSelection(state.setupRunIdFilter.filter((x) => Number(x) !== rmId));
        });
      });
    }
  }
}

function _runStatusBadgeClass(status) {
  const st = String(status || "").toUpperCase();
  if (st === "COMPLETED") return "run-status-completed";
  if (st === "RUNNING") return "run-status-running";
  if (st === "FAILED") return "run-status-failed";
  return "run-status-stopped";
}

function getFilteredRunOptions() {
  const q = String(document.getElementById("filter-run-search")?.value || "")
    .trim()
    .toLowerCase();
  const runs = Array.isArray(state.runFilterOptions) ? state.runFilterOptions : [];
  if (!q) return runs;
  return runs.filter((r) => {
    const idStr = `#${r.id}`;
    const stStr = String(r.status || "").toLowerCase();
    const dtStr = formatJakartaDateTime(r.started_at).toLowerCase();
    const stratStr = String(r.strategy || "").toLowerCase();
    return (
      idStr.includes(q) ||
      String(r.id).includes(q) ||
      stStr.includes(q) ||
      dtStr.includes(q) ||
      stratStr.includes(q)
    );
  });
}

function renderRunFilterDropdown() {
  const wrap = document.getElementById("filter-run-options");
  if (!wrap) return;
  const selectedSet = new Set((state.setupRunIdFilter || []).map(Number));
  const items = getFilteredRunOptions();

  if (!items.length) {
    wrap.innerHTML = `<div class="multi-select-empty subtitle-sm">Tidak ada Run ID yang cocok.</div>`;
    updateSetupRunFilterLabel();
    return;
  }

  wrap.innerHTML = items
    .map((r) => {
      const rid = Number(r.id);
      const checked = selectedSet.has(rid);
      const timeWib = formatJakartaDateTime(r.started_at);
      const agoStr = formatRelativeTimeId(r.started_at);
      const statusStr = String(r.status || "UNKNOWN").toUpperCase();
      const statusCls = _runStatusBadgeClass(statusStr);
      const setupsCount = Number(r.setups_created_count || 0);
      return `
        <label class="multi-select-option run-select-option ${checked ? "is-selected" : ""}">
          <input type="checkbox" name="setup_run_filter" value="${rid}" ${checked ? "checked" : ""} />
          <div class="run-opt-body">
            <div class="run-opt-top">
              <span class="run-opt-id">Run #${rid}</span>
              <span class="run-opt-right">
                <span class="run-opt-setups">${setupsCount} setup</span>
                <span class="run-status-badge ${statusCls}">${escapeHtml(statusStr)}</span>
              </span>
            </div>
            <div class="run-opt-meta">
              <span>${escapeHtml(timeWib)}</span>
              ${agoStr ? `<span class="run-opt-ago">${escapeHtml(agoStr)}</span>` : ""}
            </div>
          </div>
        </label>
      `;
    })
    .join("");

  wrap.querySelectorAll('input[name="setup_run_filter"]').forEach((cb) => {
    cb.addEventListener("change", () => {
      const rid = Number(cb.value);
      const next = new Set((state.setupRunIdFilter || []).map(Number));
      if (cb.checked) {
        next.add(rid);
      } else {
        next.delete(rid);
      }
      setSetupRunFilterSelection(Array.from(next).sort((a, b) => b - a));
    });
  });

  updateSetupRunFilterLabel();
}

function setSetupRunFilterSelection(ids, reload = true) {
  const uniq = Array.from(new Set((ids || []).map(Number).filter((n) => Number.isFinite(n) && n > 0))).sort(
    (a, b) => b - a
  );
  state.setupRunIdFilter = uniq;
  renderRunFilterDropdown();
  if (reload) {
    state.setupsPage = 1;
    loadSetups();
  }
}

async function loadRunFilterOptions() {
  try {
    const data = await apiRequest("/api/scanner/runs?limit=100&offset=0");
    state.runFilterOptions = Array.isArray(data?.items) ? data.items : [];
    renderRunFilterDropdown();
  } catch (err) {
    const wrap = document.getElementById("filter-run-options");
    if (wrap && !state.runFilterOptions.length) {
      wrap.innerHTML = `<div class="multi-select-empty subtitle-sm">Gagal memuat Run ID: ${escapeHtml(err.message)}</div>`;
    }
  }
}

function renderStrategySettingsUI(activeList = null) {
  const activeSet = new Set(
    activeList !== null
      ? activeList
      : state.strategies.filter((s) => s.is_active).map((s) => s.name)
  );

  const checksWrap = document.getElementById("cfg-strategy-list");
  if (checksWrap) {
    if (!state.strategies.length) {
      checksWrap.innerHTML = `<span class="subtitle-sm">Belum ada strategi di database.</span>`;
    } else {
      checksWrap.innerHTML = state.strategies
        .map(
          (s) => `
          <div class="strategy-check-row">
            <label class="strategy-check-item" title="${escapeHtml(s.description || s.display_name || s.name)} | Tipe: ${escapeHtml(s.trade_style || "-")} | Lama: ${escapeHtml(s.holding_period || "-")} | Sugesti: HTF ${escapeHtml(s.suggested_htf || "-")} / LTF ${escapeHtml(s.suggested_ltf || "-")}">
              <input type="checkbox" name="cfg_strategy" value="${escapeHtml(s.name)}" ${activeSet.has(s.name) ? "checked" : ""} />
              <div class="strategy-check-body">
                <div class="strategy-check-title">${escapeHtml(s.name)}</div>
                <div class="strategy-check-meta">${escapeHtml(s.trade_style || "CUSTOM")} &bull; ${escapeHtml(s.holding_period || "-")} &bull; HTF ${escapeHtml(s.suggested_htf || "-")} / LTF ${escapeHtml(s.suggested_ltf || "-")} &bull; R:R ${Number(s.min_rr).toFixed(1)}</div>
              </div>
            </label>
            <label class="strategy-router-toggle" title="Centang agar Router AI boleh memilih strategi ini (langsung tersimpan)">
              <input type="checkbox" data-strat-router="${s.id}" ${s.router_enabled !== false ? "checked" : ""} />
              <span>Router AI</span>
            </label>
          </div>`
        )
        .join("");

      // Toggle Router AI per strategi: langsung disimpan ke DB, checklist aktif yang belum disimpan tetap dipertahankan
      checksWrap.querySelectorAll("input[data-strat-router]").forEach((cb) => {
        cb.addEventListener("change", async () => {
          const id = Number(cb.dataset.stratRouter);
          const target = state.strategies.find((x) => x.id === id);
          const wantOn = cb.checked;
          cb.disabled = true;
          try {
            const updated = await apiRequest(`/api/strategies/${id}/router-toggle`, { method: "POST" });
            if (target) target.router_enabled = updated.router_enabled;
            showToast(`${updated.name}: Router AI ${updated.router_enabled ? "ON" : "OFF"}`);
            const currentActive = Array.from(
              document.querySelectorAll('input[name="cfg_strategy"]:checked')
            ).map((x) => x.value);
            renderStrategySettingsUI(currentActive);
          } catch (err) {
            cb.checked = !wantOn;
            showToast(err.message, true);
          } finally {
            cb.disabled = false;
          }
        });
      });
    }
  }

  const countEl = document.getElementById("strategies-count");
  if (countEl) {
    const activeCount = state.strategies.filter((s) => s.is_active).length;
    countEl.textContent = `Menampilkan ${state.strategies.length} strategi (${activeCount} aktif)`;
  }

  const tbody = document.getElementById("strategies-tbody");
  if (!tbody) return;
  if (!state.strategies.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">Belum ada strategi di database.</td></tr>`;
    return;
  }

  tbody.innerHTML = state.strategies
    .map(
      (s) => `
      <tr class="${s.is_active ? "active-model-row" : ""}">
        <td>
          <strong>${escapeHtml(s.name)}</strong>
          ${s.trade_style ? `<span class="badge badge-open">${escapeHtml(s.trade_style)}</span>` : ""}
          ${s.is_builtin ? '<span class="badge badge-neutral">Built-in</span>' : '<span class="badge badge-manual">Custom</span>'}
          ${s.display_name && s.display_name !== s.name ? `<br><small class="subtitle-sm">${escapeHtml(s.display_name)}</small>` : ""}
          <br><small class="subtitle-sm">${escapeHtml(s.description || (s.prompt_text || "").slice(0, 100))}</small>
        </td>
        <td><small>${escapeHtml(s.holding_period || "-")}</small></td>
        <td>
          <code>HTF ${escapeHtml(s.suggested_htf || "-")} / LTF ${escapeHtml(s.suggested_ltf || "-")}</code>
          <br><small class="subtitle-sm">Candles ${s.suggested_kline_limit || 250} • Expiry ${s.suggested_expiry_hours || 12}j</small>
        </td>
        <td><code>${Number(s.min_rr).toFixed(2)}</code></td>
        <td>
          ${s.is_active ? '<span class="badge badge-hit-tp">ACTIVE</span>' : '<span class="badge badge-neutral">Inactive</span>'}
          ${s.router_enabled === false
            ? '<br><span class="badge badge-neutral" title="Tidak dipilih Router AI (Autopilot / Event Radar / Pair Manual + Routing). Hanya dipakai di Pair Manual tanpa routing.">Router OFF</span>'
            : '<br><span class="badge badge-open" title="Boleh dipilih Router AI">Router AI</span>'}
        </td>
        <td class="col-actions">
          <div class="settings-row-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-strat-act="toggle" data-id="${s.id}">${s.is_active ? "Nonaktifkan" : "Aktifkan"}</button>
            <button type="button" class="btn btn-primary btn-sm" data-strat-act="edit" data-id="${s.id}">Edit</button>
            ${s.is_builtin ? "" : `<button type="button" class="btn btn-danger btn-sm" data-strat-act="delete" data-id="${s.id}">Hapus</button>`}
          </div>
        </td>
      </tr>`
    )
    .join("");

  tbody.querySelectorAll("button[data-strat-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = Number(btn.dataset.id);
      const act = btn.dataset.stratAct;
      const target = state.strategies.find((x) => x.id === id);
      try {
        if (act === "toggle") {
          const updated = await apiRequest(`/api/strategies/${id}/toggle`, { method: "POST" });
          showToast(`${updated.name}: ${updated.is_active ? "AKTIF" : "NONAKTIF"}`);
          await Promise.all([loadAIModalData(false), loadAnalytics(), loadBtcMarketMover()]);
        } else if (act === "edit" && target) {
          openStrategyForm(target);
        } else if (act === "delete" && target) {
          openConfirmDeleteModal({
            title: "Hapus Strategi",
            message: `Yakin ingin menghapus strategi ${target.name}? Tindakan ini tidak dapat dibatalkan.`,
            detailHtml: `
              <div class="confirm-scan-row"><span class="subtitle-sm">Kode / Nama</span><strong>${escapeHtml(target.name)} &bull; ${escapeHtml(target.display_name || "-")}</strong></div>
              <div class="confirm-scan-row"><span class="subtitle-sm">Gaya / Timeframe</span><span>${escapeHtml(target.trade_style || "-")} (${escapeHtml(target.suggested_htf || "-")}/${escapeHtml(target.suggested_ltf || "-")})</span></div>
            `,
            onConfirm: async () => {
              await apiRequest(`/api/strategies/${id}`, { method: "DELETE" });
              showToast(`Strategi ${target.name} dihapus.`);
              await Promise.all([loadAIModalData(false), loadAnalytics(), loadBtcMarketMover()]);
            },
          });
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

function normalizeIntervalOption(raw, fallback) {
  if (!raw) return fallback;
  const val = String(raw).trim();
  const map = {
    "5m": "Min5",
    min5: "Min5",
    "15m": "Min15",
    min15: "Min15",
    "30m": "Min30",
    min30: "Min30",
    "1h": "Min60",
    "60m": "Min60",
    min60: "Min60",
    "4h": "Hour4",
    hour4: "Hour4",
    "1d": "Day1",
    day1: "Day1",
  };
  return map[val.toLowerCase()] || val;
}

function setSelectOrFallback(selectId, value, fallback) {
  const sel = document.getElementById(selectId);
  if (!sel) return;
  const target = value || fallback;
  const exists = Array.from(sel.options).some((opt) => opt.value === target);
  sel.value = exists ? target : fallback;
}

function populateStrategyFormFields(strat = null) {
  const data = strat || {};
  document.getElementById("strat-code").value = data.name || "";
  document.getElementById("strat-display-name").value = data.display_name || "";
  document.getElementById("strat-min-rr").value = data.min_rr ?? 1.5;
  document.getElementById("strat-is-active").checked =
    data.is_active !== undefined ? Boolean(data.is_active) : true;
  const routerEl = document.getElementById("strat-router-enabled");
  if (routerEl) routerEl.checked = data.router_enabled !== undefined ? Boolean(data.router_enabled) : true;
  setSelectOrFallback(
    "strat-style",
    data.trade_style ? String(data.trade_style).trim().toUpperCase() : "INTRADAY",
    "INTRADAY"
  );
  document.getElementById("strat-holding-period").value =
    data.holding_period !== undefined && data.holding_period !== null ? data.holding_period : "4 - 24 Jam";
  setSelectOrFallback(
    "strat-suggested-htf",
    normalizeIntervalOption(data.suggested_htf, "Min60"),
    "Min60"
  );
  setSelectOrFallback(
    "strat-suggested-ltf",
    normalizeIntervalOption(data.suggested_ltf, "Min15"),
    "Min15"
  );
  document.getElementById("strat-suggested-limit").value = data.suggested_kline_limit || 250;
  document.getElementById("strat-suggested-expiry").value = data.suggested_expiry_hours || 12;
  document.getElementById("strat-description").value = data.description || "";
  document.getElementById("strat-prompt-text").value = data.prompt_text || "";
}

function openStrategyForm(strat = null) {
  const card = document.getElementById("strategy-form-card");
  const isEdit = Boolean(strat);
  document.getElementById("strategy-form-title").textContent = isEdit
    ? `Edit Strategi: ${strat.name}`
    : "Tambah Strategi Baru ke Database";
  document.getElementById("edit-strategy-id").value = isEdit ? String(strat.id) : "";
  const codeEl = document.getElementById("strat-code");
  codeEl.disabled = false;
  const fileEl = document.getElementById("strat-json-file");
  if (fileEl) fileEl.value = "";
  populateStrategyFormFields(strat);
  card.classList.remove("hidden");
  card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function handleStrategyJsonUpload(event) {
  const input = event.target;
  const file = input.files && input.files[0];
  if (!file) return;

  try {
    let rawText = (await file.text()).trim();
    const fenceMatch = rawText.match(/```(?:json)?\s*([\s\S]*?)```/i);
    if (fenceMatch) {
      rawText = fenceMatch[1].trim();
    }
    const parsed = JSON.parse(rawText);

    if (Array.isArray(parsed)) {
      if (!parsed.length) {
        showToast("File JSON array kosong.", true);
        return;
      }
      let okCount = 0;
      const errors = [];
      for (const item of parsed) {
        if (!item || typeof item !== "object" || !item.name || !item.prompt_text) {
          errors.push("Item tidak memiliki name/prompt_text");
          continue;
        }
        try {
          await apiRequest("/api/strategies", {
            method: "POST",
            body: JSON.stringify({
              name: String(item.name).trim(),
              display_name: item.display_name ? String(item.display_name).trim() : String(item.name).trim(),
              description: item.description ? String(item.description).trim() : null,
              trade_style: item.trade_style ? String(item.trade_style).trim().toUpperCase() : "INTRADAY",
              holding_period: item.holding_period ? String(item.holding_period).trim() : null,
              suggested_htf: normalizeIntervalOption(item.suggested_htf, "Min60"),
              suggested_ltf: normalizeIntervalOption(item.suggested_ltf, "Min15"),
              suggested_kline_limit: Number(item.suggested_kline_limit) || 250,
              suggested_expiry_hours: Number(item.suggested_expiry_hours) || 12,
              prompt_text: String(item.prompt_text).trim(),
              min_rr: Number(item.min_rr) || 1.5,
              is_active: item.is_active !== undefined ? Boolean(item.is_active) : true,
              router_enabled: item.router_enabled !== undefined ? Boolean(item.router_enabled) : true,
            }),
          });
          okCount += 1;
        } catch (err) {
          errors.push(`${item.name}: ${err.message}`);
        }
      }
      if (okCount > 0) {
        await Promise.all([loadAIModalData(false), loadAnalytics(), loadSetups()]);
      }
      if (errors.length) {
        showToast(`Impor ${okCount} strategi selesai, ${errors.length} gagal: ${errors[0]}`, okCount === 0);
      } else {
        document.getElementById("strategy-form-card").classList.add("hidden");
        showToast(`Berhasil mengimpor ${okCount} strategi dari ${file.name}.`);
      }
      return;
    }

    if (!parsed || typeof parsed !== "object") {
      showToast("Format JSON harus berupa objek strategi atau array objek.", true);
      return;
    }

    populateStrategyFormFields(parsed);
    showToast(`File '${file.name}' dimuat ke form. Periksa lalu klik Simpan Strategi.`);
  } catch (err) {
    showToast(`Gagal membaca JSON: ${err.message}`, true);
  } finally {
    input.value = "";
  }
}

async function saveStrategyForm() {
  const editId = document.getElementById("edit-strategy-id").value.trim();
  const code = document.getElementById("strat-code").value.trim();
  const displayName = document.getElementById("strat-display-name").value.trim();
  const minRr = parseNumField("strat-min-rr", 1.5);
  const isActive = document.getElementById("strat-is-active").checked;
  const routerEnabled = document.getElementById("strat-router-enabled")?.checked ?? true;
  const tradeStyle = document.getElementById("strat-style").value;
  const holdingPeriod = document.getElementById("strat-holding-period").value.trim();
  const suggestedHtf = document.getElementById("strat-suggested-htf").value;
  const suggestedLtf = document.getElementById("strat-suggested-ltf").value;
  const suggestedLimit = parseNumField("strat-suggested-limit", 250);
  const suggestedExpiry = parseNumField("strat-suggested-expiry", 12);
  const description = document.getElementById("strat-description").value.trim();
  const promptText = document.getElementById("strat-prompt-text").value.trim();

  if (!code) {
    showToast("Kode strategi wajib diisi.", true);
    return;
  }
  if (!promptText || promptText.length < 10) {
    showToast("Isi teks prompt aturan AI minimal 10 karakter.", true);
    return;
  }

  try {
    if (editId) {
      const saved = await apiRequest(`/api/strategies/${editId}`, {
        method: "PUT",
        body: JSON.stringify({
          name: code,
          display_name: displayName || code,
          description,
          trade_style: tradeStyle,
          holding_period: holdingPeriod || null,
          suggested_htf: suggestedHtf,
          suggested_ltf: suggestedLtf,
          suggested_kline_limit: suggestedLimit,
          suggested_expiry_hours: suggestedExpiry,
          prompt_text: promptText,
          min_rr: minRr,
          is_active: isActive,
          router_enabled: routerEnabled,
        }),
      });
      showToast(`Strategi ${saved.name} diperbarui.`);
    } else {
      const created = await apiRequest("/api/strategies", {
        method: "POST",
        body: JSON.stringify({
          name: code,
          display_name: displayName || code,
          description: description || null,
          trade_style: tradeStyle,
          holding_period: holdingPeriod || null,
          suggested_htf: suggestedHtf,
          suggested_ltf: suggestedLtf,
          suggested_kline_limit: suggestedLimit,
          suggested_expiry_hours: suggestedExpiry,
          prompt_text: promptText,
          min_rr: minRr,
          is_active: isActive,
          router_enabled: routerEnabled,
        }),
      });
      showToast(`Strategi baru ${created.name} disimpan ke database.`);
    }
    document.getElementById("strategy-form-card").classList.add("hidden");
    await Promise.all([loadAIModalData(false), loadAnalytics(), loadSetups()]);
  } catch (err) {
    showToast(err.message, true);
  }
}

function syncAutomationOverrideNotices(autoCfg) {
  const banner = document.getElementById("cfg-automation-override-banner");
  const modePill = document.getElementById("cfg-automation-mode-pill");
  const bannerDesc = document.getElementById("cfg-automation-banner-desc");
  const mexcNotice = document.getElementById("cfg-mexc-auto-notice");
  const mode = String(autoCfg?.mode || "OFF").toUpperCase();
  const isActive = Boolean(autoCfg?.enabled) && mode !== "OFF";

  document.querySelectorAll(".auto-active-only").forEach((el) => {
    el.classList.toggle("hidden", !isActive);
  });
  if (banner) {
    banner.classList.toggle("hidden", !isActive);
  }
  const tgEntryLbl = document.getElementById("cfg-tg-label-entry-hit");
  const tgActionLbl = document.getElementById("cfg-tg-label-tp50-bep");
  const tgCloseLbl = document.getElementById("cfg-tg-label-tp-sl");
  if (!isActive) {
    if (tgEntryLbl) {
      tgEntryLbl.innerHTML =
        '<strong>Entry Hit / Order Terisi</strong> <small class="subtitle-sm">(khusus yang sudah ada order di MEXC)</small>';
    }
    if (tgActionLbl) {
      tgActionLbl.innerHTML =
        '<strong>TP 50% / Auto SL&rarr;BEP</strong> <small class="subtitle-sm">(khusus yang sudah ada order di MEXC)</small>';
    }
    if (tgCloseLbl) {
      tgCloseLbl.innerHTML =
        '<strong>Hit TP / Hit SL / Closed BEP</strong> <small class="subtitle-sm">(khusus yang sudah ada order di MEXC)</small>';
    }
    return;
  }

  const isLiveMode = mode === "LIVE" || mode === "SEMI_AUTO_LIVE";
  const venueTag = isLiveMode ? "LIVE" : "PAPER";
  if (tgEntryLbl) {
    tgEntryLbl.innerHTML =
      `<strong>Entry Hit / Order Terisi</strong> <small class="subtitle-sm">(AI Automation [${venueTag}]: posisi terbuka atau limit terisi)</small>`;
  }
  if (tgActionLbl) {
    tgActionLbl.innerHTML =
      `<strong>Aksi AI Position Manager</strong> <small class="subtitle-sm">(AI Automation [${venueTag}]: Partial TP, Move SL, SL-BEP, Trailing SL, TP Ext / Open)</small>`;
  }
  if (tgCloseLbl) {
    tgCloseLbl.innerHTML =
      `<strong>Posisi AI Tertutup</strong> <small class="subtitle-sm">(AI Automation [${venueTag}]: HIT_TP, TRAILING_TP, HIT_SL, BEP, AI_CLOSE + Realized PnL)</small>`;
  }

  const modeLabel =
    mode === "PAPER"
      ? "Auto Approval — Paper (Shadow)"
      : mode === "SEMI_AUTO"
      ? "Semi-Auto Approval — Paper (Shadow)"
      : mode === "SEMI_AUTO_LIVE"
      ? "Semi-Auto Approval — LIVE (Phase 6 • Terkunci)"
      : mode === "LIVE"
      ? "Auto — LIVE (Phase 6 • Terkunci)"
      : mode;

  if (modePill) {
    modePill.textContent = modeLabel;
  }
  if (bannerDesc) {
    if (isLiveMode) {
      bannerDesc.innerHTML =
        "Posisi yang dikelola AI Automation memakai <strong>MEXC Live + AI Position Manager</strong> sebagai sumber kebenaran tunggal (eksekusi Live masih terkunci sampai Phase 6). Setting bertanda <strong>Fallback Manual</strong> hanya berlaku untuk setup manual, sedangkan <strong>Saran OFF</strong> aman dimatikan untuk hemat resource &amp; token.";
    } else {
      bannerDesc.innerHTML =
        "Posisi yang dikelola AI Automation memakai <strong>PaperBroker + AI Position Manager</strong> sebagai sumber kebenaran tunggal dan otomatis menyinkronkan status &amp; live PnL ke Trade Setup. Setting bertanda <strong>Fallback Manual</strong> hanya berlaku untuk setup manual, sedangkan <strong>Saran OFF</strong> aman dimatikan untuk hemat resource &amp; token.";
    }
  }
  if (mexcNotice) {
    if (!isLiveMode) {
      mexcNotice.innerHTML =
        `<strong>Mode ${escapeHtml(modeLabel)} Aktif:</strong> AI Automation berjalan 100% virtual dan <strong>tidak</strong> mengirim order ke akun MEXC. Batas <em>Max Risk / Margin / Leverage</em> di sini hanya berlaku untuk order manual (dan menjadi batas atas ganda saat nanti masuk mode LIVE).`;
    } else {
      mexcNotice.innerHTML =
        `<strong>Mode ${escapeHtml(modeLabel)} Aktif:</strong> <em>Max Risk (USDT)</em> di sini berfungsi sebagai <strong>double-cap</strong> (batas atas ganda) bersama Hard Risk Engine di <code>/automation</code>. Eksekusi MEXC Live saat ini masih terkunci aman sampai Phase 6.`;
    }
  }
}

async function loadAIModalData(syncFilterToActiveProvider = false) {
  const [data, scannerCfg, stratList, autoCfg] = await Promise.all([
    apiRequest("/api/ai/models"),
    apiRequest("/api/scanner/settings"),
    apiRequest("/api/strategies"),
    apiRequest("/api/automation/config").catch(() => null),
  ]);
  const cfg = data.settings;
  state.aiModels = data.models || [];
  state.aiSettings = cfg;
  state.scannerSettings = scannerCfg;
  state.strategies = stratList || [];
  renderStrategyFilterDropdown();
  syncAutomationOverrideNotices(autoCfg);

  const pairMode = String(scannerCfg.pair_selection_mode || "AI_AUTOPILOT").toUpperCase() === "CUSTOM" ? "CUSTOM" : "AI_AUTOPILOT";
  const pairModeRadio = document.querySelector(`input[name="pair_selection_mode"][value="${pairMode}"]`);
  if (pairModeRadio) pairModeRadio.checked = true;
  const apHybridRadarEl = document.getElementById("cfg-autopilot-event-radar");
  if (apHybridRadarEl) apHybridRadarEl.checked = Boolean(scannerCfg.autopilot_event_radar_enabled);
  const quietModeEl = document.getElementById("cfg-quiet-market-mode");
  if (quietModeEl) quietModeEl.checked = Boolean(scannerCfg.quiet_market_mode_enabled);
  syncQuietModeIndicators(Boolean(scannerCfg.quiet_market_mode_enabled));
  const manualRoutingEl = document.getElementById("cfg-manual-ai-routing");
  if (manualRoutingEl) manualRoutingEl.checked = scannerCfg.manual_ai_routing !== false;
  state.selectedPairs = Array.isArray(scannerCfg.selected_pairs) ? [...scannerCfg.selected_pairs] : [];
  syncPairSelectionModeUI();
  renderSelectedPairsChips();

  const modeVal = scannerCfg.auto_scan_enabled ? "auto" : "manual";
  const modeRadio = document.querySelector(`input[name="scan_mode"][value="${modeVal}"]`);
  if (modeRadio) modeRadio.checked = true;
  document.getElementById("cfg-scan-interval").value = scannerCfg.scan_interval_minutes;
  syncScanIntervalState();
  const trackerModeEl = document.getElementById("cfg-tracker-mode");
  if (trackerModeEl) trackerModeEl.value = String(scannerCfg.tracker_mode || "LIVE").toUpperCase();
  document.getElementById("cfg-tracker-interval").value = scannerCfg.tracker_interval_seconds;
  const invEnabledEl = document.getElementById("cfg-invalidation-check-enabled");
  const invIntervalEl = document.getElementById("cfg-invalidation-check-interval");
  if (invEnabledEl) {
    invEnabledEl.checked = scannerCfg.invalidation_check_enabled ?? true;
  }
  if (invIntervalEl) {
    invIntervalEl.value = scannerCfg.invalidation_check_interval_seconds ?? 300;
    invIntervalEl.disabled = invEnabledEl ? !invEnabledEl.checked : false;
  }
  document.getElementById("cfg-mexc-base-url").value = scannerCfg.mexc_base_url || "";
  document.getElementById("cfg-mexc-proxy-url").value = scannerCfg.mexc_proxy_url || "";
  document.getElementById("cfg-mexc-concurrency").value = scannerCfg.mexc_max_concurrency;
  syncMexcCredentialFieldsUI(scannerCfg);
  document.getElementById("cfg-llm-timeout").value = scannerCfg.llm_timeout_seconds;
  document.getElementById("cfg-llm-concurrency").value = scannerCfg.llm_max_concurrency;
  document.getElementById("cfg-llm-max-tokens").value = scannerCfg.llm_max_tokens ?? 1500;
  setGroupedNumberValue("cfg-auto-min-vol", "cfg-auto-min-vol-hint", scannerCfg.auto_pair_min_volume ?? 2000000, false);
  const apPoolEl = document.getElementById("cfg-autopilot-pool-size");
  if (apPoolEl) apPoolEl.value = scannerCfg.autopilot_pool_size ?? 40;
  const apMaxPicksEl = document.getElementById("cfg-autopilot-max-picks");
  if (apMaxPicksEl) apMaxPicksEl.value = scannerCfg.autopilot_max_picks ?? 8;
  const apAdaptBtcEl = document.getElementById("cfg-autopilot-auto-adapt-btc");
  if (apAdaptBtcEl) apAdaptBtcEl.checked = scannerCfg.autopilot_auto_adapt_btc !== false;
  const apTriageModelEl = document.getElementById("cfg-autopilot-triage-model");
  if (apTriageModelEl) {
    const activeProv = String(cfg?.active_provider || "").trim().toLowerCase();
    const savedTriage = String(scannerCfg.autopilot_triage_model_id || "").trim();
    const providerModels = (state.aiModels || []).filter(
      (m) => !activeProv || String(m.provider || "").trim().toLowerCase() === activeProv
    );
    const modelOpts = providerModels.map((m) => {
      const label = m.name && m.name !== m.model_id ? `${m.name} (${m.model_id})` : m.model_id;
      return `<option value="${escapeHtml(m.model_id)}">${escapeHtml(label)}</option>`;
    });
    apTriageModelEl.innerHTML =
      `<option value="">Gunakan Model Aktif (1 Model — Tetap Hemat Token)</option>` + modelOpts.join("");
    const hasSavedInProv = providerModels.some((m) => m.model_id === savedTriage);
    apTriageModelEl.value = hasSavedInProv ? savedTriage : "";
  }
  const evPollEl = document.getElementById("cfg-event-poll-sec");
  if (evPollEl) evPollEl.value = scannerCfg.event_radar_poll_seconds ?? 20;
  const evMaxEl = document.getElementById("cfg-event-max-pairs");
  if (evMaxEl) evMaxEl.value = scannerCfg.event_max_pairs_per_trigger ?? 5;
  const evBurstEl = document.getElementById("cfg-event-price-burst");
  if (evBurstEl) evBurstEl.value = scannerCfg.event_price_burst_pct ?? 1.2;
  const evOiEl = document.getElementById("cfg-event-oi-spike");
  if (evOiEl) evOiEl.value = scannerCfg.event_oi_spike_pct ?? 1.5;
  const evBtcEl = document.getElementById("cfg-event-btc-shock");
  if (evBtcEl) evBtcEl.value = scannerCfg.event_btc_shock_pct ?? 0.8;
  const evCdEl = document.getElementById("cfg-event-cooldown-min");
  if (evCdEl) evCdEl.value = scannerCfg.event_cooldown_minutes ?? 30;
  syncTelegramFieldsUI(scannerCfg);
  document.getElementById("cfg-min-confidence").value = scannerCfg.min_confidence;
  const slCooldownEl = document.getElementById("cfg-sl-cooldown-minutes");
  if (slCooldownEl) slCooldownEl.value = scannerCfg.sl_cooldown_minutes ?? 90;
  const slSrBufEl = document.getElementById("cfg-sl-sr-buffer-atr");
  if (slSrBufEl) slSrBufEl.value = scannerCfg.sl_sr_buffer_atr ?? 0.4;
  const maxSameDirEl = document.getElementById("cfg-max-active-same-dir");
  if (maxSameDirEl) maxSameDirEl.value = scannerCfg.max_active_same_direction ?? 5;
  const btcAlignEl = document.getElementById("cfg-btc-alignment-mode");
  if (btcAlignEl) btcAlignEl.value = scannerCfg.btc_alignment_mode || "SOFT";
  const btcAlignConfEl = document.getElementById("cfg-btc-alignment-neutral-conf");
  if (btcAlignConfEl) btcAlignConfEl.value = scannerCfg.btc_alignment_neutral_min_confidence ?? 85;
  const btcFilterSrcEl = document.getElementById("cfg-btc-filter-source");
  if (btcFilterSrcEl) btcFilterSrcEl.value = scannerCfg.btc_filter_source || "LEGACY";
  const tpMaxRrEl = document.getElementById("cfg-tp-max-rr");
  if (tpMaxRrEl) tpMaxRrEl.value = scannerCfg.tp_max_rr ?? 2.0;
  const aiCriticEl = document.getElementById("cfg-ai-critic-enabled");
  if (aiCriticEl) aiCriticEl.checked = Boolean(scannerCfg.ai_critic_enabled);
  const aiCriticModeEl = document.getElementById("cfg-ai-critic-mode");
  if (aiCriticModeEl) aiCriticModeEl.value = scannerCfg.ai_critic_mode || "ADVISORY";
  const btcGuardEl = document.getElementById("cfg-btc-reversal-guard-enabled");
  if (btcGuardEl) btcGuardEl.checked = scannerCfg.btc_reversal_guard_enabled !== false;
  const btcThrEl = document.getElementById("cfg-btc-reversal-pct-threshold");
  if (btcThrEl) btcThrEl.value = scannerCfg.btc_reversal_pct_threshold ?? 1.5;
  const btcGateThrEl = document.getElementById("cfg-btc-reversal-gate-pct-threshold");
  if (btcGateThrEl) btcGateThrEl.value = scannerCfg.btc_reversal_gate_pct_threshold ?? 1.0;
  const btcRadarPollEl = document.getElementById("cfg-btc-radar-poll-seconds");
  if (btcRadarPollEl) btcRadarPollEl.value = scannerCfg.btc_radar_poll_seconds ?? 60;
  const btcMoverIntEl = document.getElementById("cfg-btc-mover-auto-interval");
  if (btcMoverIntEl) btcMoverIntEl.value = scannerCfg.btc_mover_auto_interval_minutes ?? 15;
  const btcAlertTtlEl = document.getElementById("cfg-btc-reversal-alert-ttl");
  if (btcAlertTtlEl) btcAlertTtlEl.value = scannerCfg.btc_reversal_alert_ttl_minutes ?? 45;
  const btcRevCdEl = document.getElementById("cfg-btc-reversal-cooldown");
  if (btcRevCdEl) btcRevCdEl.value = scannerCfg.btc_reversal_cooldown_minutes ?? 30;
  const riskSel = document.getElementById("cfg-risk-profile");
  if (riskSel) {
    riskSel.value = scannerCfg.risk_profile || "CONSERVATIVE";
    if (!riskSel.dataset.boundRiskSync) {
      riskSel.dataset.boundRiskSync = "1";
      riskSel.addEventListener("change", () => {
        const defaults = { CONSERVATIVE: 70, MODERATE: 60, AGGRESSIVE: 55 };
        const confInput = document.getElementById("cfg-min-confidence");
        if (confInput && defaults[riskSel.value] !== undefined) {
          confInput.value = defaults[riskSel.value];
        }
      });
    }
  }
  document.getElementById("cfg-min-atr").value = scannerCfg.min_atr_pct;
  document.getElementById("cfg-max-atr").value = scannerCfg.max_atr_pct;

  renderStrategySettingsUI(scannerCfg.active_strategies || []);

  const radio = document.querySelector(`input[name="active_provider"][value="${cfg.active_provider}"]`);
  if (radio) radio.checked = true;
  highlightSelectedProviderCard(cfg.active_provider);

  if (syncFilterToActiveProvider && cfg.active_provider) {
    document.getElementById("ai-filter-provider").value = cfg.active_provider;
    document.getElementById("new-model-provider").value = cfg.active_provider;
  }

  const cmdFormatEl = document.getElementById("cfg-cmd-format");
  if (cmdFormatEl) cmdFormatEl.value = cfg.commandcode_api_format || "auto";
  document.getElementById("cfg-cmd-url").value = cfg.commandcode_base_url || "";
  document.getElementById("cfg-cmd-key").value = "";
  document.getElementById("cfg-cmd-key-status").textContent = cfg.has_commandcode_api_key
    ? `(${cfg.commandcode_api_key_masked})`
    : "(belum diisi)";

  document.getElementById("cfg-or-url").value = cfg.openrouter_base_url || "";
  document.getElementById("cfg-or-key").value = "";
  document.getElementById("cfg-or-key-status").textContent = cfg.has_openrouter_api_key
    ? `(${cfg.openrouter_api_key_masked})`
    : "(belum diisi)";

  document.getElementById("cfg-custom-url").value = cfg.custom_llm_base_url || "";
  document.getElementById("cfg-custom-key").value = "";
  document.getElementById("cfg-custom-key-status").textContent = cfg.has_custom_llm_api_key
    ? `(${cfg.custom_llm_api_key_masked})`
    : "(belum diisi)";

  renderAIModelsTable();
  renderQuietOverrideHints();
}

// Badge "Mode Market Sepi" di halaman depan (panel BTC Market Mover) mengikuti setting tersimpan.
function syncQuietModeIndicators(enabled) {
  document.getElementById("btc-mover-quiet-pill")?.classList.toggle("hidden", !enabled);
}

const QUIET_OVERRIDE_LABELS = {
  auto_pair_min_volume: "Volume min pool",
  min_atr_pct: "Min ATR%",
  min_confidence: "Min confidence",
  event_price_burst_pct: "Radar price burst",
  event_oi_spike_pct: "Radar OI spike",
  event_btc_shock_pct: "Radar BTC shock",
  autopilot_pool_size: "Pool Stage-1",
  autopilot_max_picks: "Maks kandidat",
  active_strategies: "Strategi",
};

// Ringkasan Mode Market Sepi untuk satu scan run (dari settings_snapshot run tersebut).
function buildQuietModeRunHtml(cfg) {
  if (!cfg || !cfg.quiet_market_mode) return "";
  const ov = cfg.quiet_market_overrides || {};
  const fmtVal = (key, v) => {
    if (Array.isArray(v)) return v.join(", ");
    if (key === "auto_pair_min_volume") {
      const n = Number(v);
      return n >= 1e6 ? `$${(n / 1e6).toLocaleString("id-ID", { maximumFractionDigits: 2 })}Jt` : `$${(n / 1e3).toLocaleString("id-ID", { maximumFractionDigits: 0 })}rb`;
    }
    return Number(v).toLocaleString("id-ID", { maximumFractionDigits: 2 });
  };
  const items = Object.entries(ov).map(([key, val]) => {
    const label = QUIET_OVERRIDE_LABELS[key] || key;
    if (key === "active_strategies") {
      const added = (val.to || []).filter((s) => !(val.from || []).includes(s));
      return `<li>${escapeHtml(label)}: + ${escapeHtml(added.join(", ") || "-")}</li>`;
    }
    return `<li>${escapeHtml(label)}: ${escapeHtml(fmtVal(key, val.from))} &rarr; <b>${escapeHtml(fmtVal(key, val.to))}</b></li>`;
  });
  const listHtml = items.length
    ? `<ul class="quiet-run-list">${items.join("")}</ul>`
    : `<div class="subtitle-sm">Tidak ada nilai yang diganti (setting Anda sudah lebih longgar dari preset).</div>`;
  return `<div class="eval-summary-row quiet-run-box"><span class="badge badge-quiet">&#127769; Mode Market Sepi</span> Scan ini memakai aturan longgar (juga range 24h min 0,5%, penalti ATR kecil/choppy Stage-1 off, R:R minimal &minus;0,2).${listHtml}</div>`;
}

// --- Mode Market Sepi: info nilai efektif per field (preset dari server, nilai user tidak ditimpa) ---
const QUIET_HINT_FIELDS = [
  { id: "cfg-auto-min-vol", key: "auto_pair_min_volume", dir: "down", money: true },
  { id: "cfg-autopilot-pool-size", key: "autopilot_pool_size", dir: "up" },
  { id: "cfg-autopilot-max-picks", key: "autopilot_max_picks", dir: "up" },
  { id: "cfg-event-price-burst", key: "event_price_burst_pct", dir: "down", suffix: "%" },
  { id: "cfg-event-oi-spike", key: "event_oi_spike_pct", dir: "down", suffix: "%" },
  { id: "cfg-event-btc-shock", key: "event_btc_shock_pct", dir: "down", suffix: "%" },
  { id: "cfg-min-atr", key: "min_atr_pct", dir: "down", suffix: "%" },
  { id: "cfg-min-confidence", key: "min_confidence", dir: "down", suffix: "%" },
];
const QUIET_HINT_WATCH_IDS = new Set([
  "cfg-quiet-market-mode",
  "cfg-risk-profile",
  ...QUIET_HINT_FIELDS.map((f) => f.id),
]);

function fmtQuietNum(val, field) {
  if (field.money) {
    const n = Number(val);
    if (n >= 1e6) return `$${(n / 1e6).toLocaleString("id-ID", { maximumFractionDigits: 2 })} Juta`;
    return `$${(n / 1e3).toLocaleString("id-ID", { maximumFractionDigits: 0 })} Ribu`;
  }
  return `${Number(val).toLocaleString("id-ID", { maximumFractionDigits: 2 })}${field.suffix || ""}`;
}

function quietHintEl(anchorId, hintId) {
  let el = document.getElementById(hintId);
  if (el) return el;
  const anchor = document.getElementById(anchorId);
  if (!anchor) return null;
  el = document.createElement("small");
  el.id = hintId;
  el.className = "quiet-override-hint hidden";
  // Taruh setelah hint angka bawaan (mis. "$2 Juta USDT") bila ada, agar urutan rapi.
  const after = document.getElementById(`${anchorId}-hint`) || anchor;
  after.insertAdjacentElement("afterend", el);
  return el;
}

function renderQuietOverrideHints() {
  const on = Boolean(document.getElementById("cfg-quiet-market-mode")?.checked);
  const preset = (state.scannerSettings && state.scannerSettings.quiet_market_preset) || {};
  const down = preset.loosen_down || {};
  const up = preset.loosen_up || {};

  QUIET_HINT_FIELDS.forEach((f) => {
    const el = quietHintEl(f.id, `${f.id}-quiet-hint`);
    if (!el) return;
    const presetVal = f.dir === "down" ? down[f.key] : up[f.key];
    if (!on || presetVal === undefined) {
      el.classList.add("hidden");
      return;
    }
    const raw = document.getElementById(f.id)?.value;
    const userVal = f.money ? parseGroupedInt(raw, 0) : Number(String(raw ?? "").replace(",", "."));
    if (!Number.isFinite(userVal)) {
      el.classList.add("hidden");
      return;
    }
    const eff = f.dir === "down" ? Math.min(userVal, presetVal) : Math.max(userVal, presetVal);
    let extra = "";
    if (f.id === "cfg-auto-min-vol" && preset.auto_min_range_pct !== undefined) {
      extra = ` &bull; range 24h min ${fmtQuietNum(preset.auto_min_range_pct, { suffix: "%" })} (normal 1,5%)`;
    }
    el.innerHTML =
      eff !== userVal
        ? `&#127769; Mode Sepi aktif: dipakai <strong>${fmtQuietNum(eff, f)}</strong> (setting Anda ${fmtQuietNum(userVal, f)} tetap tersimpan)${extra}`
        : `&#127769; Mode Sepi aktif: tetap <strong>${fmtQuietNum(userVal, f)}</strong> (setting Anda sudah lebih longgar dari preset ${fmtQuietNum(presetVal, f)})${extra}`;
    el.classList.remove("hidden");
  });

  const riskEl = quietHintEl("cfg-risk-profile", "cfg-risk-profile-quiet-hint");
  if (riskEl) {
    const relax = Number(preset.min_rr_relax ?? 0);
    if (!on || !relax) {
      riskEl.classList.add("hidden");
    } else {
      const profile = document.getElementById("cfg-risk-profile")?.value || "CONSERVATIVE";
      const profRelax = { CONSERVATIVE: 0, MODERATE: 0.2, AGGRESSIVE: 0.3 }[profile] ?? 0;
      const total = (profRelax + relax).toLocaleString("id-ID", { maximumFractionDigits: 1 });
      const floor = Number(preset.min_rr_floor ?? 1.3).toLocaleString("id-ID", { maximumFractionDigits: 1 });
      riskEl.innerHTML = `&#127769; Mode Sepi aktif: R:R minimal tiap strategi dikurangi <strong>${relax.toLocaleString("id-ID")}</strong> lagi (total <strong>&minus;${total}</strong> dengan profil ini, paling rendah ${floor}). Profil tersimpan tidak berubah.`;
      riskEl.classList.remove("hidden");
    }
  }

  const stratEl = quietHintEl("cfg-strategy-list", "cfg-strategy-list-quiet-hint");
  if (stratEl) {
    const extraStrats = Array.isArray(preset.router_strategies) ? preset.router_strategies : [];
    if (!on || !extraStrats.length) {
      stratEl.classList.add("hidden");
    } else {
      stratEl.innerHTML = `&#127769; Mode Sepi aktif: <strong>${extraStrats.map(escapeHtml).join(", ")}</strong> ikut di-scan &amp; dirouting walau tidak dicentang / router OFF. Centang strategi Anda tidak berubah.`;
      stratEl.classList.remove("hidden");
    }
  }
}

document.addEventListener("input", (ev) => {
  if (ev.target && QUIET_HINT_WATCH_IDS.has(ev.target.id)) renderQuietOverrideHints();
});
document.addEventListener("change", (ev) => {
  if (ev.target && QUIET_HINT_WATCH_IDS.has(ev.target.id)) renderQuietOverrideHints();
});

function isFreeModel(m) {
  const mid = (m.model_id || "").toLowerCase();
  const name = (m.name || "").toLowerCase();
  const desc = (m.description || "").toLowerCase();
  return mid.endsWith(":free") || mid === "openrouter/free" || name.includes("[free]") || desc.startsWith("free");
}

function highlightSelectedProviderCard(providerValue) {
  document.querySelectorAll(".provider-card").forEach((card) => {
    const radio = card.querySelector('input[name="active_provider"]');
    card.classList.toggle("selected", Boolean(radio && radio.value === providerValue));
  });
}

function renderAIModelsTable() {
  const providerFilter = document.getElementById("ai-filter-provider").value;
  const freeOnly = document.getElementById("ai-filter-free").checked;
  const search = document.getElementById("ai-filter-search").value.trim().toLowerCase();

  const filtered = state.aiModels.filter((m) => {
    if (providerFilter !== "ALL" && m.provider !== providerFilter) return false;
    if (freeOnly && !isFreeModel(m)) return false;
    if (search) {
      const hay = `${m.name} ${m.model_id} ${m.description || ""}`.toLowerCase();
      if (!hay.includes(search)) return false;
    }
    return true;
  });

  document.getElementById("ai-models-count").textContent =
    `Menampilkan ${filtered.length} dari ${state.aiModels.length} model`;

  const tbody = document.getElementById("ai-models-tbody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">Tidak ada model AI yang cocok dengan filter ini.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map(
      (m) => `
      <tr class="${m.is_active ? "active-model-row" : ""}">
        <td>
          <strong>${m.name}</strong>${isFreeModel(m) ? '<span class="badge badge-free">FREE</span>' : ""}
          <br><small class="subtitle-sm">${m.description || ""}</small>
        </td>
        <td><code>${m.model_id}</code></td>
        <td><span class="badge badge-neutral">${m.provider}</span></td>
        <td>${m.is_active ? '<span class="badge badge-hit-tp">ACTIVE</span>' : '<span class="badge badge-neutral">Inactive</span>'}</td>
        <td class="col-actions">
          <div class="settings-row-actions">
            ${m.is_active ? "" : `<button type="button" class="btn btn-secondary btn-sm" data-act="edit" data-id="${m.id}">Edit</button>`}
            ${m.is_active ? "" : `<button type="button" class="btn btn-primary btn-sm" data-act="activate" data-id="${m.id}">Pilih / Aktifkan</button>`}
            ${m.is_active ? "" : `<button type="button" class="btn btn-danger btn-sm" data-act="delete" data-id="${m.id}">Hapus</button>`}
          </div>
        </td>
      </tr>`
    )
    .join("");

  tbody.querySelectorAll("button[data-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = Number(btn.dataset.id);
      const act = btn.dataset.act;
      const modelObj = (state.aiModels || []).find((m) => m.id === id);
      try {
        if (act === "edit") {
          openEditAIModel(modelObj);
        } else if (act === "activate") {
          const res = await apiRequest(`/api/ai/models/${id}/activate`, { method: "POST" });
          showToast(res.message);
          await Promise.all([loadAIModalData(false), loadHealthAndStatus()]);
        } else if (act === "delete") {
          openConfirmDeleteModal({
            title: "Hapus Model AI",
            message: `Yakin ingin menghapus model AI ${modelObj ? modelObj.name : `#${id}`}?`,
            detailHtml: modelObj
              ? `
                <div class="confirm-scan-row"><span class="subtitle-sm">Nama Model</span><strong>${escapeHtml(modelObj.name)}</strong></div>
                <div class="confirm-scan-row"><span class="subtitle-sm">Provider / Model ID</span><code>${escapeHtml(modelObj.provider)} &bull; ${escapeHtml(modelObj.model_id)}</code></div>
              `
              : "",
            onConfirm: async () => {
              await apiRequest(`/api/ai/models/${id}`, { method: "DELETE" });
              showToast("Model AI dihapus.");
              await Promise.all([loadAIModalData(false), loadHealthAndStatus()]);
            },
          });
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

function formatGroupedInt(val) {
  const num = Number(val);
  if (!Number.isFinite(num) || num <= 0) return "0";
  return Math.round(num).toLocaleString("en-US");
}

function parseGroupedInt(raw, fallback = 0) {
  if (raw === null || raw === undefined) return fallback;
  const digits = String(raw).replace(/[^0-9]/g, "");
  if (!digits) return fallback;
  const num = Number(digits);
  return Number.isFinite(num) ? num : fallback;
}

function humanUsdtHint(num, isMax = false) {
  const n = Number(num || 0);
  if (!Number.isFinite(n) || n <= 0) {
    return isMax ? "0 = Tanpa batas atas" : "$0 (Semua volume)";
  }
  if (n >= 1_000_000_000) {
    return `$${(n / 1_000_000_000).toFixed(2).replace(/\.?0+$/, "")} Miliar USDT`;
  }
  if (n >= 1_000_000) {
    return `$${(n / 1_000_000).toFixed(2).replace(/\.?0+$/, "")} Juta USDT`;
  }
  if (n >= 1_000) {
    return `$${(n / 1_000).toFixed(1).replace(/\.0$/, "")} Ribu USDT`;
  }
  return `$${n.toLocaleString("en-US")} USDT`;
}

function setGroupedNumberValue(inputId, hintId, value, isMax = false) {
  const el = document.getElementById(inputId);
  const hintEl = document.getElementById(hintId);
  const num = Math.max(0, Math.round(Number(value || 0)));
  if (el) el.value = formatGroupedInt(num);
  if (hintEl) hintEl.textContent = humanUsdtHint(num, isMax);
}

function bindGroupedNumberInput(inputId, hintId, isMax = false) {
  const el = document.getElementById(inputId);
  const hintEl = document.getElementById(hintId);
  if (!el) return;
  el.addEventListener("input", () => {
    const raw = el.value;
    const caretPos = el.selectionStart || 0;
    const digitsRight = raw.slice(caretPos).replace(/[^0-9]/g, "").length;
    const digits = raw.replace(/[^0-9]/g, "");
    if (!digits) {
      el.value = "";
      if (hintEl) hintEl.textContent = humanUsdtHint(0, isMax);
      return;
    }
    const num = Number(digits);
    const formatted = Math.round(num).toLocaleString("en-US");
    el.value = formatted;
    if (hintEl) hintEl.textContent = humanUsdtHint(num, isMax);
    let newCaret = formatted.length;
    let seenRight = 0;
    for (let i = formatted.length - 1; i >= 0; i -= 1) {
      if (seenRight >= digitsRight) {
        newCaret = i + 1;
        break;
      }
      if (/[0-9]/.test(formatted[i])) seenRight += 1;
      if (i === 0 && seenRight >= digitsRight) newCaret = 0;
    }
    el.setSelectionRange(newCaret, newCaret);
  });
  el.addEventListener("blur", () => {
    const num = parseGroupedInt(el.value, 0);
    setGroupedNumberValue(inputId, hintId, num, isMax);
  });
}

function parseNumField(id, fallback = null) {
  const raw = document.getElementById(id).value;
  if (raw === null || raw === undefined || String(raw).trim() === "") return fallback;
  const parsed = Number(String(raw).trim().replace(",", "."));
  return Number.isFinite(parsed) ? parsed : fallback;
}

function getSelectedPairMode() {
  const checked = document.querySelector('input[name="pair_selection_mode"]:checked');
  return checked ? checked.value : "AI_AUTOPILOT";
}

function syncPairSelectionModeUI() {
  // Hanya 2 mode: AI Hunter + Autopilot (opsional Hybrid Event Radar) dan Pilih Pair Manual.
  const mode = getSelectedPairMode();
  const isCustom = mode === "CUSTOM";
  const isAutopilot = !isCustom;
  const apHybridRadarEl = document.getElementById("cfg-autopilot-event-radar");
  const manualRoutingEl = document.getElementById("cfg-manual-ai-routing");
  const isHybridRadar = isAutopilot && Boolean(apHybridRadarEl?.checked);
  const isManualRouting = isCustom && Boolean(manualRoutingEl?.checked ?? true);
  document.getElementById("cfg-custom-pairs-wrapper")?.classList.toggle("hidden", !isCustom);
  document.getElementById("cfg-auto-pairs-wrapper")?.classList.toggle("hidden", !isAutopilot);
  document.getElementById("cfg-autopilot-wrapper")?.classList.toggle("hidden", !isAutopilot);
  document.getElementById("cfg-triage-model-wrapper")?.classList.toggle("hidden", !(isAutopilot || isManualRouting));
  document.getElementById("cfg-event-radar-wrapper")?.classList.toggle("hidden", !isHybridRadar);
  const eventRadarDescEl = document.getElementById("cfg-event-radar-desc");
  if (eventRadarDescEl) {
    eventRadarDescEl.innerHTML =
      "<strong>Mode Hybrid Aktif:</strong> Auto Scan Autopilot tetap berjalan terjadwal sesuai interval. Di antara jadwal, Event Radar memantau anomali (<strong>0 token AI saat sepi</strong>), menampung antrean hingga close candle 15m, lalu scan cepat pair terpicu.";
  }
  syncScanIntervalState();

  const noticeEl = document.getElementById("cfg-risk-mode-notice");
  if (noticeEl) {
    if (isHybridRadar) {
      noticeEl.innerHTML =
        "Mode <strong>AI Hunter + Autopilot + Event Radar (Hybrid 24/7)</strong> aktif: Auto Scan terjadwal menyapu pool luas secara berkala, sementara Event Radar menjaga sela jadwal jika muncul anomali (antrean close candle 15m otomatis dibersihkan saat Autopilot baru selesai scan agar tidak double-scan).";
    } else if (isAutopilot) {
      noticeEl.innerHTML =
        "Mode <strong>AI Hunter + Autopilot</strong> aktif: Stage-1 menyapu pool luas (0 token AI) &rarr; Stage-2 AI triage memetakan tiap pair ke <strong>1 strategi terbaik</strong> &rarr; Stage-3 analisa mendalam hanya pada kandidat terpilih. Likuiditas diatur lewat <strong>Batas Minimal Likuiditas 24h</strong> di panel kiri.";
    } else if (isManualRouting) {
      noticeEl.innerHTML =
        "Mode <strong>Pilih Pair Manual + Routing AI</strong> aktif: setiap pair pilihan Anda diberi skor cepat (0 token) lalu 1x triage AI memilih <strong>1 strategi paling cocok</strong> (pair tanpa setup dilewati &amp; dicatat di Riwayat Scan). Filter ATR%, Filter Searah BTC &amp; Risk Guard tetap berlaku.";
    } else {
      noticeEl.innerHTML =
        "Mode <strong>Pilih Pair Manual (Semua Strategi)</strong> aktif: setiap pair diuji ke <strong>semua strategi aktif</strong> (boros token). Pair + strategi yang barusan NO_TRADE dilewati sampai candle LTF berikutnya close.";
    }
    noticeEl.classList.remove("hidden");
  }

  if (isCustom) {
    ensureMexcPairsCatalog();
  }
}

async function ensureMexcPairsCatalog() {
  if (state.mexcPairsCatalog.length > 0 || state.mexcPairsLoading) return;
  state.mexcPairsLoading = true;
  try {
    const res = await apiRequest("/api/mexc/pairs");
    state.mexcPairsCatalog = Array.isArray(res.items) ? res.items : [];
    const searchEl = document.getElementById("cfg-pair-search");
    if (searchEl && document.activeElement === searchEl) {
      renderPairSuggestions(searchEl.value);
    }
  } catch (_) {
    // Fallback: user can still type pair symbols manually
  } finally {
    state.mexcPairsLoading = false;
  }
}

function renderSelectedPairsChips() {
  const box = document.getElementById("cfg-selected-pairs-chips");
  const countEl = document.getElementById("cfg-selected-pairs-count");
  if (countEl) countEl.textContent = String(state.selectedPairs.length);
  if (!box) return;
  if (!state.selectedPairs.length) {
    box.innerHTML = `<span class="subtitle-sm">Belum ada pair dipilih. Ketik di atas untuk menambahkan pair (mis. BTC_USDT).</span>`;
    return;
  }
  box.innerHTML = state.selectedPairs
    .map(
      (sym) =>
        `<span class="pair-chip">${escapeHtml(sym)}<button type="button" class="pair-chip-remove" data-remove-pair="${escapeHtml(sym)}" title="Hapus ${escapeHtml(sym)}">&times;</button></span>`
    )
    .join("");
}

function normalizePastedPairToken(rawToken) {
  let tok = String(rawToken || "")
    .trim()
    .toUpperCase()
    .replace(/[\/\-]+/g, "_");
  if (!tok) return "";
  if (!tok.includes("_")) {
    if (tok.endsWith("USDT") && tok.length > 4) {
      tok = `${tok.slice(0, -4)}_USDT`;
    } else {
      tok = `${tok}_USDT`;
    }
  }
  return /^[A-Z0-9]+_[A-Z0-9]+$/.test(tok) ? tok : "";
}

function addSelectedPairSymbol(rawInput) {
  const tokens = String(rawInput || "")
    .split(/[\r\n\t,; ]+/)
    .map(normalizePastedPairToken)
    .filter(Boolean);
  if (!tokens.length) return { added: 0, skipped: 0 };
  let added = 0;
  let skipped = 0;
  for (const normalized of tokens) {
    if (state.selectedPairs.includes(normalized)) {
      skipped += 1;
      continue;
    }
    if (state.selectedPairs.length >= 100) {
      showToast("Maksimal 100 pair yang dapat dipilih.", true);
      break;
    }
    state.selectedPairs.push(normalized);
    added += 1;
  }
  if (added > 0) {
    renderSelectedPairsChips();
  }
  return { added, skipped };
}

function renderPairSuggestions(query) {
  const box = document.getElementById("cfg-pair-suggestions");
  if (!box) return;
  const q = String(query || "").trim().toUpperCase();
  const list = state.mexcPairsCatalog || [];
  if (!list.length) {
    box.classList.add("hidden");
    return;
  }
  const filtered = list
    .filter((item) => !state.selectedPairs.includes(item.symbol))
    .filter((item) => !q || item.symbol.includes(q))
    .slice(0, 20);
  if (!filtered.length) {
    box.classList.add("hidden");
    return;
  }
  box.innerHTML = filtered
    .map((item) => {
      const volM = (Number(item.amount24 || 0) / 1e6).toFixed(1);
      return `<button type="button" class="pair-suggestion-item" data-pick-pair="${escapeHtml(item.symbol)}"><strong>${escapeHtml(item.symbol)}</strong><span class="subtitle-sm">Vol $${volM}M &bull; $${Number(item.last_price || 0).toLocaleString("en-US", { maximumFractionDigits: 6 })}</span></button>`;
    })
    .join("");
  box.classList.remove("hidden");
}

function bindPairPickerEvents() {
  document.querySelectorAll('input[name="pair_selection_mode"]').forEach((el) => {
    el.addEventListener("change", syncPairSelectionModeUI);
  });
  document.getElementById("cfg-autopilot-event-radar")?.addEventListener("change", syncPairSelectionModeUI);
  document.getElementById("cfg-manual-ai-routing")?.addEventListener("change", syncPairSelectionModeUI);
  const searchEl = document.getElementById("cfg-pair-search");
  const sugBox = document.getElementById("cfg-pair-suggestions");
  if (searchEl) {
    searchEl.addEventListener("focus", () => {
      ensureMexcPairsCatalog().then(() => renderPairSuggestions(searchEl.value));
    });
    searchEl.addEventListener("input", () => {
      renderPairSuggestions(searchEl.value);
    });
    searchEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addSelectedPairSymbol(searchEl.value);
        searchEl.value = "";
        sugBox?.classList.add("hidden");
      }
    });
    searchEl.addEventListener("paste", (e) => {
      const pasted = e.clipboardData?.getData("text") || "";
      if (/[\r\n\t,; ]/.test(pasted.trim())) {
        e.preventDefault();
        const { added, skipped } = addSelectedPairSymbol(pasted);
        searchEl.value = "";
        sugBox?.classList.add("hidden");
        if (added > 0) {
          showToast(`Ditambahkan ${added} pair${skipped ? ` (${skipped} duplikat dilewati)` : ""}.`);
        } else if (skipped > 0) {
          showToast("Semua pair yang di-paste sudah ada di daftar.");
        }
      }
    });
  }
  const pasteBox = document.getElementById("cfg-pair-paste-box");
  const pasteInput = document.getElementById("cfg-pair-paste-input");
  document.getElementById("btn-toggle-paste-pairs")?.addEventListener("click", () => {
    if (!pasteBox) return;
    pasteBox.classList.toggle("hidden");
    if (!pasteBox.classList.contains("hidden")) {
      pasteInput?.focus();
    }
  });
  document.getElementById("btn-cancel-paste-pairs")?.addEventListener("click", () => {
    pasteBox?.classList.add("hidden");
  });
  document.getElementById("btn-apply-paste-pairs")?.addEventListener("click", () => {
    if (!pasteInput) return;
    const { added, skipped } = addSelectedPairSymbol(pasteInput.value);
    if (added > 0) {
      pasteInput.value = "";
      pasteBox?.classList.add("hidden");
      showToast(`Ditambahkan ${added} pair${skipped ? ` (${skipped} duplikat dilewati)` : ""}.`);
    } else if (skipped > 0) {
      showToast("Semua pair yang di-paste sudah ada di daftar.");
    } else {
      showToast("Tidak ada pair valid yang ditemukan dari teks paste.", true);
    }
  });
  document.getElementById("btn-add-custom-pair")?.addEventListener("click", () => {
    if (!searchEl) return;
    addSelectedPairSymbol(searchEl.value);
    searchEl.value = "";
    sugBox?.classList.add("hidden");
  });
  document.getElementById("btn-clear-selected-pairs")?.addEventListener("click", () => {
    state.selectedPairs = [];
    renderSelectedPairsChips();
  });
  document.getElementById("cfg-selected-pairs-chips")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-remove-pair]");
    if (!btn) return;
    const sym = btn.getAttribute("data-remove-pair");
    state.selectedPairs = state.selectedPairs.filter((s) => s !== sym);
    renderSelectedPairsChips();
  });
  sugBox?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-pick-pair]");
    if (!btn) return;
    const sym = btn.getAttribute("data-pick-pair");
    addSelectedPairSymbol(sym);
    if (searchEl) searchEl.value = "";
    renderPairSuggestions("");
  });
  document.addEventListener("click", (e) => {
    if (!sugBox || !searchEl) return;
    if (!sugBox.contains(e.target) && e.target !== searchEl) {
      sugBox.classList.add("hidden");
    }
  });
}

function syncMexcPrivateToggleUI() {
  const privEl = document.getElementById("cfg-mexc-private-enabled");
  const tradeEl = document.getElementById("cfg-mexc-trading-enabled");
  const tradeWrap = document.getElementById("wrap-cfg-mexc-trading-enabled");
  const privOn = privEl ? privEl.checked : true;
  if (tradeEl) {
    if (!privOn) tradeEl.checked = false;
    tradeEl.disabled = !privOn;
  }
  if (tradeWrap) tradeWrap.classList.toggle("is-field-disabled", !privOn);
}

function syncMexcCredentialFieldsUI(scannerCfg) {
  if (!scannerCfg) return;
  const hasKey = Boolean(scannerCfg.has_mexc_api_key);
  const hasSecret = Boolean(scannerCfg.has_mexc_api_secret);

  const mexcPrivEl = document.getElementById("cfg-mexc-private-enabled");
  if (mexcPrivEl) mexcPrivEl.checked = scannerCfg.mexc_private_enabled !== false;

  const mexcTradeEl = document.getElementById("cfg-mexc-trading-enabled");
  if (mexcTradeEl) mexcTradeEl.checked = Boolean(scannerCfg.mexc_trading_enabled);
  syncMexcPrivateToggleUI();

  const mexcKeyEl = document.getElementById("cfg-mexc-api-key");
  if (mexcKeyEl) {
    mexcKeyEl.value = "";
    mexcKeyEl.placeholder = hasKey
      ? "Tersimpan — kosongkan jika tidak diubah"
      : "Masukkan MEXC API Key";
  }
  const mexcSecretEl = document.getElementById("cfg-mexc-api-secret");
  if (mexcSecretEl) {
    mexcSecretEl.value = "";
    mexcSecretEl.placeholder = hasSecret
      ? "Tersimpan — kosongkan jika tidak diubah"
      : "Masukkan MEXC API Secret";
  }

  const clearKeyEl = document.getElementById("cfg-clear-mexc-api-key");
  if (clearKeyEl) clearKeyEl.checked = false;
  const clearSecretEl = document.getElementById("cfg-clear-mexc-api-secret");
  if (clearSecretEl) clearSecretEl.checked = false;

  const wrapClearKey = document.getElementById("wrap-clear-mexc-api-key");
  if (wrapClearKey) wrapClearKey.classList.toggle("hidden", !hasKey);
  const wrapClearSecret = document.getElementById("wrap-clear-mexc-api-secret");
  if (wrapClearSecret) wrapClearSecret.classList.toggle("hidden", !hasSecret);

  const keyStatusEl = document.getElementById("cfg-mexc-api-key-status");
  if (keyStatusEl) {
    keyStatusEl.textContent = hasKey
      ? `(Tersimpan: ${scannerCfg.mexc_api_key_masked || "****"})`
      : "(Belum diatur)";
  }
  const secretStatusEl = document.getElementById("cfg-mexc-api-secret-status");
  if (secretStatusEl) {
    secretStatusEl.textContent = hasSecret
      ? "(Tersimpan & Terenkripsi)"
      : "(Belum diatur)";
  }

  const mexcMaxRiskEl = document.getElementById("cfg-mexc-max-risk");
  if (mexcMaxRiskEl) mexcMaxRiskEl.value = scannerCfg.mexc_max_risk_usdt ?? 25;
  const mexcMaxMarginEl = document.getElementById("cfg-mexc-max-margin");
  if (mexcMaxMarginEl) mexcMaxMarginEl.value = scannerCfg.mexc_max_margin_usdt ?? 100;
  const mexcMaxLevEl = document.getElementById("cfg-mexc-max-leverage");
  if (mexcMaxLevEl) mexcMaxLevEl.value = scannerCfg.mexc_max_leverage ?? 20;
}

async function saveScannerSettings() {
  const checked = document.querySelector('input[name="scan_mode"]:checked');
  const autoScan = checked ? checked.value === "auto" : true;
  const activeStrategies = Array.from(
    document.querySelectorAll('input[name="cfg_strategy"]:checked')
  ).map((cb) => cb.value);

  if (!activeStrategies.length) {
    showToast("Pilih minimal 1 strategi aktif.", true);
    return;
  }

  const pairSelectionMode = getSelectedPairMode();
  if (pairSelectionMode === "CUSTOM" && state.selectedPairs.length === 0) {
    showToast("Pilih minimal 1 pair untuk mode Pilih Pair Manual.", true);
    return;
  }

  const payload = {
    auto_scan_enabled: autoScan,
    scan_interval_minutes: parseNumField("cfg-scan-interval"),
    tracker_mode: document.getElementById("cfg-tracker-mode")?.value || "LIVE",
    tracker_interval_seconds: parseNumField("cfg-tracker-interval"),
    invalidation_check_enabled: document.getElementById("cfg-invalidation-check-enabled")?.checked ?? true,
    invalidation_check_interval_seconds: parseNumField("cfg-invalidation-check-interval"),
    pair_selection_mode: pairSelectionMode,
    selected_pairs: state.selectedPairs,
    auto_pair_min_volume: parseGroupedInt(document.getElementById("cfg-auto-min-vol")?.value, 2000000),
    autopilot_pool_size: parseNumField("cfg-autopilot-pool-size") ?? 40,
    autopilot_max_picks: parseNumField("cfg-autopilot-max-picks") ?? 8,
    autopilot_auto_adapt_btc: document.getElementById("cfg-autopilot-auto-adapt-btc")?.checked ?? true,
    // Nilai Hybrid Radar disimpan apa adanya; radar hanya berjalan saat mode AI_AUTOPILOT.
    autopilot_event_radar_enabled: Boolean(document.getElementById("cfg-autopilot-event-radar")?.checked),
    // Mode Market Sepi hanya menyimpan checkbox; preset dipasang server saat scan, nilai lain tidak ditimpa.
    quiet_market_mode_enabled: Boolean(document.getElementById("cfg-quiet-market-mode")?.checked),
    manual_ai_routing: document.getElementById("cfg-manual-ai-routing")?.checked ?? true,
    autopilot_triage_model_id: (document.getElementById("cfg-autopilot-triage-model")?.value || "").trim(),
    event_radar_poll_seconds: parseNumField("cfg-event-poll-sec") ?? 20,
    event_max_pairs_per_trigger: parseNumField("cfg-event-max-pairs") ?? 5,
    event_price_burst_pct: parseNumField("cfg-event-price-burst") ?? 1.2,
    event_oi_spike_pct: parseNumField("cfg-event-oi-spike") ?? 1.5,
    event_btc_shock_pct: parseNumField("cfg-event-btc-shock") ?? 0.8,
    event_cooldown_minutes: parseNumField("cfg-event-cooldown-min") ?? 30,
    telegram_enabled: document.getElementById("cfg-telegram-enabled")?.checked ?? false,
    telegram_chat_id: (document.getElementById("cfg-telegram-chat-id")?.value || "").trim(),
    telegram_notify_new_setup: document.getElementById("cfg-tg-notify-new-setup")?.checked ?? true,
    telegram_notify_entry_hit: document.getElementById("cfg-tg-notify-entry-hit")?.checked ?? true,
    telegram_notify_tp50_bep: document.getElementById("cfg-tg-notify-tp50-bep")?.checked ?? true,
    telegram_notify_tp_sl: document.getElementById("cfg-tg-notify-tp-sl")?.checked ?? true,
    active_strategies: activeStrategies,
    mexc_base_url: document.getElementById("cfg-mexc-base-url").value.trim(),
    mexc_proxy_url: document.getElementById("cfg-mexc-proxy-url").value.trim(),
    mexc_max_concurrency: parseNumField("cfg-mexc-concurrency"),
    mexc_private_enabled: document.getElementById("cfg-mexc-private-enabled")?.checked ?? true,
    mexc_trading_enabled: (document.getElementById("cfg-mexc-private-enabled")?.checked ?? true)
      ? (document.getElementById("cfg-mexc-trading-enabled")?.checked ?? false)
      : false,
    mexc_max_risk_usdt: parseNumField("cfg-mexc-max-risk"),
    mexc_max_margin_usdt: parseNumField("cfg-mexc-max-margin"),
    mexc_max_leverage: parseNumField("cfg-mexc-max-leverage"),
    llm_timeout_seconds: parseNumField("cfg-llm-timeout"),
    llm_max_concurrency: parseNumField("cfg-llm-concurrency"),
    llm_max_tokens: parseNumField("cfg-llm-max-tokens"),
    min_confidence: parseNumField("cfg-min-confidence"),
    risk_profile: document.getElementById("cfg-risk-profile")?.value || "CONSERVATIVE",
    sl_cooldown_minutes: parseNumField("cfg-sl-cooldown-minutes"),
    sl_sr_buffer_atr: parseNumField("cfg-sl-sr-buffer-atr"),
    max_active_same_direction: parseNumField("cfg-max-active-same-dir"),
    btc_alignment_mode: document.getElementById("cfg-btc-alignment-mode")?.value || "SOFT",
    btc_alignment_neutral_min_confidence: parseNumField("cfg-btc-alignment-neutral-conf"),
    btc_filter_source: document.getElementById("cfg-btc-filter-source")?.value || "LEGACY",
    tp_max_rr: parseNumField("cfg-tp-max-rr"),
    ai_critic_enabled: document.getElementById("cfg-ai-critic-enabled")?.checked ?? false,
    ai_critic_mode: document.getElementById("cfg-ai-critic-mode")?.value || "ADVISORY",
    btc_reversal_guard_enabled: document.getElementById("cfg-btc-reversal-guard-enabled")?.checked ?? true,
    btc_reversal_pct_threshold: parseNumField("cfg-btc-reversal-pct-threshold"),
    btc_reversal_gate_pct_threshold: parseNumField("cfg-btc-reversal-gate-pct-threshold"),
    btc_reversal_alert_ttl_minutes: parseNumField("cfg-btc-reversal-alert-ttl"),
    btc_reversal_cooldown_minutes: parseNumField("cfg-btc-reversal-cooldown"),
    btc_mover_auto_interval_minutes: parseNumField("cfg-btc-mover-auto-interval"),
    btc_radar_poll_seconds: parseNumField("cfg-btc-radar-poll-seconds"),
    min_atr_pct: parseNumField("cfg-min-atr"),
    max_atr_pct: parseNumField("cfg-max-atr"),
  };

  const newMexcKey = document.getElementById("cfg-mexc-api-key")?.value?.trim() || "";
  const newMexcSecret = document.getElementById("cfg-mexc-api-secret")?.value?.trim() || "";
  if (document.getElementById("cfg-clear-mexc-api-key")?.checked) {
    payload.clear_mexc_api_key = true;
  } else if (newMexcKey) {
    payload.mexc_api_key = newMexcKey;
  }
  if (document.getElementById("cfg-clear-mexc-api-secret")?.checked) {
    payload.clear_mexc_api_secret = true;
  } else if (newMexcSecret) {
    payload.mexc_api_secret = newMexcSecret;
  }
  const newTgToken = document.getElementById("cfg-telegram-bot-token")?.value?.trim() || "";
  if (document.getElementById("cfg-clear-telegram-token")?.checked) {
    payload.clear_telegram_bot_token = true;
  } else if (newTgToken) {
    payload.telegram_bot_token = newTgToken;
  }

  try {
    const saved = await apiRequest("/api/scanner/settings", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.scannerSettings = saved;
    syncMexcCredentialFieldsUI(saved);
    syncTelegramFieldsUI(saved);
    loadMexcAccountStatus();
    loadHealthAndStatus();
    loadSetups({ silentSound: true });
    if (state.selectedSetup) {
      const dTp50Row = document.getElementById("d-tp50-row");
      const dTp50Label = document.getElementById("d-tp50-label");
      const dTp50Val = document.getElementById("d-tp50");
      const ms = computeSetupTpMilestone(state.selectedSetup);
      if (dTp50Row && dTp50Val) {
        if (ms) {
          if (dTp50Label) dTp50Label.textContent = `TP ${ms.pct}%`;
          dTp50Val.textContent = fmtPrice(ms.price);
          dTp50Row.classList.remove("hidden");
        } else {
          dTp50Row.classList.add("hidden");
        }
      }
    }
    const pairInfo = saved.pair_selection_mode === "CUSTOM"
      ? `Pair Manual ${(saved.selected_pairs || []).length} pair${saved.manual_ai_routing !== false ? " + Routing AI" : " (semua strategi)"}`
      : `AI Hunter + Autopilot${saved.autopilot_event_radar_enabled ? " + Hybrid Radar" : ""} (Pool ${saved.autopilot_pool_size ?? 40} → Maks ${saved.autopilot_max_picks ?? 8})`;
    showToast(`Tersimpan: ${saved.scan_mode} • ${pairInfo}${saved.quiet_market_mode_enabled ? " • 🌙 Mode Market Sepi" : ""} • ${saved.mexc_base_url}`);
    await Promise.all([loadStrategies(), loadAIModalData(false), loadHealthAndStatus(), loadAnalytics(), loadBtcMarketMover()]);
  } catch (err) {
    showToast(err.message, true);
  }
}

const COMMANDCODE_FORMAT_URLS = {
  auto: "https://api.commandcode.ai/provider/v1/chat/completions",
  openai_chat: "https://api.commandcode.ai/provider/v1/chat/completions",
  anthropic_messages: "https://api.commandcode.ai/provider/v1/messages",
  openai_responses: "https://api.commandcode.ai/provider/v1/responses",
};

function syncCommandCodeUrlForFormat() {
  const fmtEl = document.getElementById("cfg-cmd-format");
  const urlEl = document.getElementById("cfg-cmd-url");
  if (!fmtEl || !urlEl) return;
  const fmt = fmtEl.value || "auto";
  const targetUrl = COMMANDCODE_FORMAT_URLS[fmt] || COMMANDCODE_FORMAT_URLS.auto;
  const current = (urlEl.value || "").trim().replace(/\/+$/, "");
  const suffixMap = {
    auto: "/chat/completions",
    openai_chat: "/chat/completions",
    anthropic_messages: "/messages",
    openai_responses: "/responses",
  };
  if (!current) {
    urlEl.value = targetUrl;
    return;
  }
  const lower = current.toLowerCase();
  for (const suffix of ["/chat/completions", "/messages", "/responses"]) {
    if (lower.endsWith(suffix)) {
      urlEl.value = current.slice(0, current.length - suffix.length) + (suffixMap[fmt] || "/chat/completions");
      return;
    }
  }
}

async function saveAISettings() {
  const checked = document.querySelector('input[name="active_provider"]:checked');
  const cmdFormatEl = document.getElementById("cfg-cmd-format");
  const payload = {
    active_provider: checked ? checked.value : "commandcode",
    commandcode_base_url: document.getElementById("cfg-cmd-url").value,
    commandcode_api_format: cmdFormatEl ? cmdFormatEl.value : "auto",
    commandcode_api_key: document.getElementById("cfg-cmd-key").value || null,
    openrouter_base_url: document.getElementById("cfg-or-url").value,
    openrouter_api_key: document.getElementById("cfg-or-key").value || null,
    custom_llm_base_url: document.getElementById("cfg-custom-url").value,
    custom_llm_api_key: document.getElementById("cfg-custom-key").value || null,
  };
  try {
    await apiRequest("/api/ai/settings", { method: "POST", body: JSON.stringify(payload) });
    showToast("Pengaturan provider AI berhasil disimpan.");
    await Promise.all([loadAIModalData(), loadHealthAndStatus()]);
  } catch (err) {
    showToast(err.message, true);
  }
}

async function testAIConnection() {
  const resultEl = document.getElementById("ai-test-result");
  resultEl.textContent = "Menguji koneksi...";
  const checked = document.querySelector('input[name="active_provider"]:checked');
  const provider = checked ? checked.value : "commandcode";

  let baseUrl = document.getElementById("cfg-cmd-url").value;
  let apiKey = document.getElementById("cfg-cmd-key").value;
  let apiFormat = null;
  if (provider === "commandcode") {
    const cmdFormatEl = document.getElementById("cfg-cmd-format");
    apiFormat = cmdFormatEl ? cmdFormatEl.value : "auto";
  } else if (provider === "openrouter") {
    baseUrl = document.getElementById("cfg-or-url").value;
    apiKey = document.getElementById("cfg-or-key").value;
  } else if (provider === "custom") {
    baseUrl = document.getElementById("cfg-custom-url").value;
    apiKey = document.getElementById("cfg-custom-key").value;
  }

  try {
    const res = await apiRequest("/api/ai/test", {
      method: "POST",
      body: JSON.stringify({
        provider,
        base_url: baseUrl || null,
        api_format: apiFormat,
        api_key: apiKey || null,
      }),
    });
    resultEl.textContent = res.message;
    resultEl.style.color = res.success ? "#10b981" : "#ef4444";
  } catch (err) {
    resultEl.textContent = err.message;
    resultEl.style.color = "#ef4444";
  }
}

function openEditAIModel(model) {
  document.getElementById("edit-model-id").value = model.id;
  document.getElementById("new-model-name").value = model.name;
  document.getElementById("new-model-id").value = model.model_id;
  document.getElementById("new-model-provider").value = model.provider;
  document.getElementById("new-model-description").value = model.description || "";
  document.getElementById("add-model-card-title").textContent = "Edit Model AI";
  document.getElementById("btn-add-model").textContent = "Update Model";
  document.getElementById("add-model-card").classList.remove("hidden");
  document.getElementById("add-model-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function resetAddModelForm() {
  document.getElementById("edit-model-id").value = "";
  document.getElementById("new-model-name").value = "";
  document.getElementById("new-model-id").value = "";
  document.getElementById("new-model-provider").value = "commandcode";
  document.getElementById("new-model-description").value = "";
  document.getElementById("add-model-card-title").textContent = "Tambah Model AI Baru ke Database";
  document.getElementById("btn-add-model").textContent = "Simpan Model";
}

async function addAIModel() {
  const editId = document.getElementById("edit-model-id").value;
  const name = document.getElementById("new-model-name").value.trim();
  const model_id = document.getElementById("new-model-id").value.trim();
  const provider = document.getElementById("new-model-provider").value;
  const description = document.getElementById("new-model-description").value.trim();
  if (!name || !model_id) {
    showToast("Nama model dan Model ID wajib diisi.", true);
    return;
  }
  try {
    if (editId) {
      await apiRequest(`/api/ai/models/${editId}`, {
        method: "PUT",
        body: JSON.stringify({ name, model_id, provider, description: description || null }),
      });
      showToast(`Model '${name}' diperbarui.`);
    } else {
      await apiRequest("/api/ai/models", {
        method: "POST",
        body: JSON.stringify({ name, model_id, provider, description: description || null }),
      });
      showToast(`Model '${name}' ditambahkan.`);
    }
    resetAddModelForm();
    document.getElementById("add-model-card").classList.add("hidden");
    await loadAIModalData();
  } catch (err) {
    showToast(err.message, true);
  }
}

function wireEvents() {
  document.querySelectorAll("button[data-view-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchMainView(btn.dataset.viewTab || "scanner");
    });
  });

  const dashActiveBtn = document.getElementById("btn-dash-view-active");
  if (dashActiveBtn) {
    dashActiveBtn.addEventListener("click", () => {
      switchStatusTab("ACTIVE");
      state.setupsPage = 1;
      switchMainView("scanner");
      loadSetups();
    });
  }

  const includeBepToggle = document.getElementById("toggle-include-bep");
  if (includeBepToggle) {
    syncIncludeBepToggleUi();
    includeBepToggle.addEventListener("change", () => {
      state.includeBepInWinRate = Boolean(includeBepToggle.checked);
      localStorage.setItem(DASH_INCLUDE_BEP_KEY, state.includeBepInWinRate ? "1" : "0");
      syncIncludeBepToggleUi();
      if (state.analyticsData) {
        renderAnalytics(state.analyticsData, { redrawChart: false });
      }
    });
  }

  const dashExportBtn = document.getElementById("btn-dash-export-csv");
  if (dashExportBtn) {
    dashExportBtn.addEventListener("click", () => {
      exportDashboardSetupsCsv();
    });
  }

  document.querySelectorAll("#status-tabs .tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchStatusTab(btn.dataset.status);
      state.setupsPage = 1;
      loadSetups();
    });
  });

  const sortSel = document.getElementById("sort-setups");
  if (sortSel) {
    sortSel.addEventListener("change", () => {
      state.setupsSort = sortSel.value || "updated";
      state.setupsPage = 1;
      loadSetups();
    });
  }

  document.getElementById("btn-toggle-status-legend").addEventListener("click", () => {
    document.getElementById("status-legend-box").classList.toggle("hidden");
  });
  document.getElementById("btn-close-status-legend").addEventListener("click", () => {
    document.getElementById("status-legend-box").classList.add("hidden");
  });

  const runFilterWrap = document.getElementById("filter-run-wrap");
  const runFilterBtn = document.getElementById("btn-filter-run");
  const runFilterMenu = document.getElementById("filter-run-menu");
  const runFilterSearch = document.getElementById("filter-run-search");
  if (runFilterBtn && runFilterMenu) {
    runFilterBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = runFilterMenu.classList.contains("hidden");
      closeStrategyFilterMenu();
      runFilterMenu.classList.toggle("hidden", !willOpen);
      runFilterBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      if (willOpen) {
        loadRunFilterOptions();
        setTimeout(() => runFilterSearch?.focus(), 20);
      }
    });
    runFilterSearch?.addEventListener("input", () => {
      renderRunFilterDropdown();
    });
    document.getElementById("btn-filter-run-all")?.addEventListener("click", () => {
      const visibleIds = getFilteredRunOptions().map((r) => Number(r.id));
      const merged = Array.from(new Set([...(state.setupRunIdFilter || []), ...visibleIds]));
      setSetupRunFilterSelection(merged);
    });
    document.getElementById("btn-filter-run-clear")?.addEventListener("click", () => {
      if (runFilterSearch) runFilterSearch.value = "";
      setSetupRunFilterSelection([]);
    });
    document.getElementById("btn-filter-run-refresh")?.addEventListener("click", () => {
      loadRunFilterOptions();
    });
    document.addEventListener("click", (e) => {
      if (runFilterWrap && !runFilterWrap.contains(e.target)) {
        closeRunFilterMenu();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeRunFilterMenu();
    });
  }

  const strategyFilterWrap = document.getElementById("filter-strategy-wrap");
  const strategyFilterBtn = document.getElementById("btn-filter-strategy");
  const strategyFilterMenu = document.getElementById("filter-strategy-menu");
  if (strategyFilterBtn && strategyFilterMenu) {
    strategyFilterBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = strategyFilterMenu.classList.contains("hidden");
      strategyFilterMenu.classList.toggle("hidden", !willOpen);
      strategyFilterBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
    document.getElementById("btn-filter-strategy-all")?.addEventListener("click", () => {
      setSetupStrategyFilterSelection(state.strategies.map((s) => s.name));
    });
    document.getElementById("btn-filter-strategy-clear")?.addEventListener("click", () => {
      setSetupStrategyFilterSelection([]);
    });
    document.addEventListener("click", (e) => {
      if (strategyFilterWrap && !strategyFilterWrap.contains(e.target)) {
        closeStrategyFilterMenu();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeStrategyFilterMenu();
    });
  }
  document.getElementById("filter-symbol").addEventListener("input", () => {
    clearTimeout(window.__symDebounce);
    window.__symDebounce = setTimeout(() => {
      state.setupsPage = 1;
      loadSetups();
    }, 250);
  });

  document.getElementById("setups-per-page").addEventListener("change", (e) => {
    state.setupsPageSize = Number(e.target.value) || 20;
    state.setupsPage = 1;
    loadSetups();
  });
  document.getElementById("btn-setups-prev").addEventListener("click", () => {
    if (state.setupsPage > 1) {
      state.setupsPage -= 1;
      loadSetups();
    }
  });
  document.getElementById("btn-setups-next").addEventListener("click", () => {
    const maxPage = Math.max(1, Math.ceil(state.setupsTotal / state.setupsPageSize));
    if (state.setupsPage < maxPage) {
      state.setupsPage += 1;
      loadSetups();
    }
  });

  document.getElementById("filter-run-id")?.addEventListener("input", () => {
    clearTimeout(window.__runIdDebounce);
    window.__runIdDebounce = setTimeout(() => {
      state.runsPage = 1;
      loadScanRuns();
    }, 250);
  });
  document.getElementById("filter-run-status")?.addEventListener("change", () => {
    state.runsPage = 1;
    loadScanRuns();
  });
  document.getElementById("btn-reset-run-filters")?.addEventListener("click", () => {
    const idEl = document.getElementById("filter-run-id");
    const stEl = document.getElementById("filter-run-status");
    if (idEl) idEl.value = "";
    if (stEl) stEl.value = "ALL";
    state.runsPage = 1;
    runsRangePicker.applyPreset("this_month", true);
  });

  wirePruneRunsModal();

  document.getElementById("runs-per-page").addEventListener("change", (e) => {
    state.runsPageSize = Number(e.target.value) || 10;
    state.runsPage = 1;
    loadScanRuns();
  });
  document.getElementById("btn-runs-prev").addEventListener("click", () => {
    if (state.runsPage > 1) {
      state.runsPage -= 1;
      loadScanRuns();
    }
  });
  document.getElementById("btn-runs-next").addEventListener("click", () => {
    const maxPage = Math.max(1, Math.ceil(state.runsTotal / state.runsPageSize));
    if (state.runsPage < maxPage) {
      state.runsPage += 1;
      loadScanRuns();
    }
  });
  bindGroupedNumberInput("cfg-auto-min-vol", "cfg-auto-min-vol-hint", false);

  async function copyTextWithFeedback(text, btn = null) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      if (btn) {
        const prev = btn.textContent;
        btn.textContent = "Copied!";
        btn.classList.add("copied");
        setTimeout(() => {
          btn.textContent = prev;
          btn.classList.remove("copied");
        }, 1200);
      }
      showToast(`Disalin: ${text}`);
    } catch (err) {
      showToast(`Gagal copy: ${err.message}`, true);
    }
  }

  document.querySelectorAll(".copy-btn[data-copy-field]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.selectedSetup) return;
      const field = btn.dataset.copyField;
      let rawVal;
      if (field === "symbol_mexc") {
        rawVal = String(state.selectedSetup.symbol || "").replace(/_/g, "");
      } else if (field === "entry_price") {
        rawVal = state.selectedSetup.manual_entry_price ?? state.selectedSetup.entry_price;
      } else if (field === "tp_milestone_price") {
        const ms = computeSetupTpMilestone(state.selectedSetup);
        rawVal = ms ? ms.price : null;
      } else {
        rawVal = state.selectedSetup[field];
      }
      if (rawVal === null || rawVal === undefined || rawVal === "") return;
      await copyTextWithFeedback(String(rawVal), btn);
    });
  });

  function closeQuickCopyModal() {
    document.getElementById("quick-copy-modal")?.classList.add("hidden");
  }

  function openQuickCopyModal() {
    const s = state.selectedSetup;
    if (!s) return;
    const modal = document.getElementById("quick-copy-modal");
    if (!modal) return;
    const pairMexc = String(s.symbol || "").replace(/_/g, "");
    const effEntry = s.manual_entry_price ?? s.entry_price;
    const dirEl = document.getElementById("qc-dir");
    document.getElementById("qc-pair").textContent = pairMexc;
    if (dirEl) {
      dirEl.textContent = s.decision;
      dirEl.className = `badge ${s.decision === "LONG" ? "badge-long" : "badge-short"}`;
    }
    document.getElementById("qc-entry-type").textContent = s.manual_entry_price ? "MANUAL" : s.entry_type;
    document.getElementById("qc-entry").textContent = fmtPrice(effEntry);
    document.getElementById("qc-tp").textContent = fmtPrice(s.take_profit);
    const qcTp50Row = document.getElementById("qc-tp50-row");
    const qcTp50Label = document.getElementById("qc-tp50-label");
    const qcTp50Val = document.getElementById("qc-tp50");
    const qcTpMs = computeSetupTpMilestone(s);
    if (qcTp50Row && qcTp50Val) {
      if (qcTpMs) {
        if (qcTp50Label) qcTp50Label.textContent = `TP ${qcTpMs.pct}%`;
        qcTp50Val.textContent = fmtPrice(qcTpMs.price);
        qcTp50Row.classList.remove("hidden");
      } else {
        qcTp50Row.classList.add("hidden");
      }
    }
    document.getElementById("qc-sl").textContent = fmtPrice(s.stop_loss);
    const bepRow = document.getElementById("qc-bep-row");
    const bepVal = document.getElementById("qc-bep");
    if (bepRow && bepVal) {
      if (s.sl_bep_price) {
        bepVal.textContent = fmtPrice(s.sl_bep_price);
        bepRow.classList.remove("hidden");
      } else {
        bepRow.classList.add("hidden");
      }
    }
    modal.classList.remove("hidden");
  }

  document.getElementById("btn-open-quick-copy")?.addEventListener("click", openQuickCopyModal);
  document.getElementById("btn-close-quick-copy")?.addEventListener("click", closeQuickCopyModal);
  document.getElementById("btn-cancel-quick-copy")?.addEventListener("click", closeQuickCopyModal);
  document.getElementById("quick-copy-modal")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "quick-copy-modal") closeQuickCopyModal();
  });
  document.getElementById("btn-copy-all-setup")?.addEventListener("click", async (e) => {
    const s = state.selectedSetup;
    if (!s) return;
    const pairMexc = String(s.symbol || "").replace(/_/g, "");
    const effEntry = s.manual_entry_price ?? s.entry_price;
    const qcTpMsAll = computeSetupTpMilestone(s);
    const lines = [
      `Pair: ${pairMexc} (${s.decision})`,
      `Entry: ${effEntry}`,
      `TP: ${s.take_profit}`,
      ...(qcTpMsAll ? [`TP ${qcTpMsAll.pct}%: ${qcTpMsAll.price}`] : []),
      `SL: ${s.stop_loss}`,
    ];
    if (s.sl_bep_price) lines.push(`SL-BEP: ${s.sl_bep_price}`);
    await copyTextWithFeedback(lines.join("\n"), e.currentTarget);
  });

  document.getElementById("btn-close-eval-modal").addEventListener("click", () => {
    stopEvalModalPolling();
    document.getElementById("scan-eval-modal").classList.add("hidden");
  });
  document.querySelectorAll("#eval-filter-tabs .tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#eval-filter-tabs .tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.evalFilter = btn.dataset.evalFilter;
      renderEvalTable();
    });
  });

  document.querySelectorAll(".btn-chip[data-draw-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.dataset.drawMode || "normal";
      setDrawMode(mode);
    });
  });

  document.getElementById("btn-pos-from-setup")?.addEventListener("click", () => {
    if (!state.selectedSetup) {
      showToast("Pilih salah satu setup terlebih dahulu.", true);
      return;
    }
    createPositionFromSelectedSetup();
  });

  const deleteActiveDrawnPosition = () => {
    const active = getActiveDrawnPosition();
    if (!active || active.isSetupBox) return false;
    state.drawnPositions = state.drawnPositions.filter((p) => p.id !== active.id);
    state.activePositionId = state.drawnPositions.length
      ? state.drawnPositions[state.drawnPositions.length - 1].id
      : state.drawMode === "setup"
        ? SETUP_BOX_ID
        : null;
    renderPositionOverlay();
    return true;
  };

  document.getElementById("btn-pos-clear")?.addEventListener("click", deleteActiveDrawnPosition);

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Delete" && e.key !== "Backspace") return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const target = e.target;
    if (
      target &&
      (target.isContentEditable ||
        (typeof target.closest === "function" && target.closest("input, textarea, select, [contenteditable]")))
    ) {
      return;
    }
    const anyModalOpen = ["edit-status-modal", "scan-eval-modal"].some((id) => {
      const el = document.getElementById(id);
      return el && !el.classList.contains("hidden");
    });
    if (anyModalOpen) return;
    if (deleteActiveDrawnPosition()) {
      e.preventDefault();
    }
  });

  document.getElementById("btn-pos-apply")?.addEventListener("click", () => {
    const pos = getActiveDrawnPosition();
    if (!state.selectedSetup || !pos) return;
    openEditStatusModal(state.selectedSetup);
    const sel = document.getElementById("edit-status-select");
    sel.value = "MANUAL_TAKEN";
    document.getElementById("edit-manual-entry").value = pos.entry;
    document.getElementById("edit-stop-loss").value = pos.sl;
    document.getElementById("edit-take-profit").value = pos.tp;
    syncEditStatusFields(state.selectedSetup);
  });

  const posOverlay = document.getElementById("position-overlay");
  const stageEl = document.getElementById("candlestick-stage");
  if (stageEl && posOverlay) {
    const clearHoveredBoxes = () => {
      posOverlay.querySelectorAll(".pos-box.is-hovered").forEach((el) => el.classList.remove("is-hovered"));
    };
    stageEl.addEventListener("pointermove", (e) => {
      const boxes = posOverlay.querySelectorAll(".pos-box");
      if (!boxes.length) return;
      const oRect = posOverlay.getBoundingClientRect();
      const mx = e.clientX - oRect.left;
      const my = e.clientY - oRect.top;
      let matched = null;
      boxes.forEach((boxEl) => {
        const bx = boxEl.offsetLeft;
        const by = boxEl.offsetTop;
        const bw = boxEl.offsetWidth;
        const bh = boxEl.offsetHeight;
        if (mx >= bx && mx <= bx + bw && my >= by && my <= by + bh) {
          matched = boxEl;
        }
      });
      boxes.forEach((boxEl) => {
        boxEl.classList.toggle("is-hovered", boxEl === matched);
      });
    });
    stageEl.addEventListener("pointerleave", clearHoveredBoxes);
  }

  if (posOverlay) {
    posOverlay.addEventListener("pointerdown", (e) => {
      if (state.drawMode !== "draw") return;

      const handleEl = e.target.closest("[data-pos-handle]");
      if (!handleEl) {
        if (state.drawMode !== "draw") return;
        e.preventDefault();
        e.stopPropagation();
        const created = createPositionAtClick(getAutoPositionSide(), e.clientX, e.clientY);
        if (!created) return;
        const startX = e.clientX;
        const chartEl = document.getElementById("candlestick-chart");
        const onCreateMove = (ev) => {
          if (Math.abs(ev.clientX - startX) < 6 || !state.chart) return;
          const rect = chartEl.getBoundingClientRect();
          const curLog = state.chart.timeScale().coordinateToLogical(ev.clientX - rect.left);
          if (curLog !== null) {
            created.endIdx = Math.max(created.startIdx + 4, Math.round(curLog));
            renderPositionOverlay();
          }
        };
        const onCreateUp = () => {
          window.removeEventListener("pointermove", onCreateMove);
          window.removeEventListener("pointerup", onCreateUp);
        };
        window.addEventListener("pointermove", onCreateMove);
        window.addEventListener("pointerup", onCreateUp);
        return;
      }

      const targetId = Number(handleEl.dataset.posId);
      const pos = findOverlayBoxById(targetId);
      if (!pos) return;

      state.activePositionId = pos.id;
      e.preventDefault();
      e.stopPropagation();

      const handle = handleEl.dataset.posHandle;
      const chartEl = document.getElementById("candlestick-chart");
      const rect = chartEl.getBoundingClientRect();
      const startPrice = state.candleSeries.coordinateToPrice(e.clientY - rect.top);
      const startLogical = state.chart.timeScale().coordinateToLogical(e.clientX - rect.left);
      const orig = { ...pos };

      // Temporary full-width horizontal guide line with live price label on the Y-axis while dragging TP / SL / Entry
      let dragGuideLine = null;
      const guideMeta = {
        tp: { color: "#089981", title: "TP" },
        sl: { color: "#f23645", title: "SL" },
        entry: { color: "#1877f2", title: "ENTRY" },
      }[handle];
      if (guideMeta && state.candleSeries) {
        dragGuideLine = state.candleSeries.createPriceLine({
          price: pos[handle],
          color: guideMeta.color,
          lineWidth: 2,
          lineStyle: LightweightCharts.LineStyle.Dashed,
          axisLabelVisible: true,
          title: guideMeta.title,
        });
      }

      const onMove = (ev) => {
        if (!state.candleSeries || !state.chart) return;
        const curRect = chartEl.getBoundingClientRect();
        const curPrice = state.candleSeries.coordinateToPrice(ev.clientY - curRect.top);
        const curLogical = state.chart.timeScale().coordinateToLogical(ev.clientX - curRect.left);
        const isLong = pos.side === "LONG";
        const minGap = Math.max(orig.entry * 0.0005, 1e-12);

        if (handle === "tp" && curPrice !== null) {
          pos.tp = roundPositionPrice(isLong ? Math.max(pos.entry + minGap, curPrice) : Math.min(pos.entry - minGap, curPrice));
          if (dragGuideLine) dragGuideLine.applyOptions({ price: pos.tp });
        } else if (handle === "sl" && curPrice !== null) {
          pos.sl = roundPositionPrice(isLong ? Math.min(pos.entry - minGap, curPrice) : Math.max(pos.entry + minGap, curPrice));
          if (dragGuideLine) dragGuideLine.applyOptions({ price: pos.sl });
        } else if (handle === "entry" && curPrice !== null) {
          const lowBound = isLong ? pos.sl + minGap : pos.tp + minGap;
          const highBound = isLong ? pos.tp - minGap : pos.sl - minGap;
          pos.entry = roundPositionPrice(Math.min(highBound, Math.max(lowBound, curPrice)));
          if (dragGuideLine) dragGuideLine.applyOptions({ price: pos.entry });
        } else if (handle === "resize-r" && curLogical !== null) {
          pos.endIdx = Math.max(pos.startIdx + 4, curLogical);
        } else if (handle === "move") {
          if (curPrice !== null && startPrice !== null) {
            const dp = curPrice - startPrice;
            if (orig.sl + dp > 0 && orig.tp + dp > 0 && orig.entry + dp > 0) {
              pos.entry = roundPositionPrice(orig.entry + dp);
              pos.sl = roundPositionPrice(orig.sl + dp);
              pos.tp = roundPositionPrice(orig.tp + dp);
            }
          }
          if (curLogical !== null && startLogical !== null) {
            const dl = curLogical - startLogical;
            pos.startIdx = orig.startIdx + dl;
            pos.endIdx = orig.endIdx + dl;
          }
        }
        renderPositionOverlay();
      };

      const onUp = () => {
        if (dragGuideLine && state.candleSeries) {
          try {
            state.candleSeries.removePriceLine(dragGuideLine);
          } catch (_err) {
            // ignore if series was recreated
          }
          dragGuideLine = null;
        }
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
      };
      renderPositionOverlay();
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    });
  }

  document.getElementById("btn-back-to-setups")?.addEventListener("click", () => {
    const setupsEl = document.querySelector("#view-scanner .setups-panel");
    if (setupsEl) {
      const topbar = document.getElementById("app-topbar");
      const offset = (topbar ? topbar.getBoundingClientRect().height : 0) + 12;
      const targetY = setupsEl.getBoundingClientRect().top + window.scrollY - offset;
      window.scrollTo({ top: Math.max(0, targetY), behavior: "smooth" });
    }
  });

  document.getElementById("btn-reset-chart-view")?.addEventListener("click", () => {
    fitAndUnlockChart();
    showToast("Tampilan & skala harga chart di-reset (mode drag bebas tetap aktif).");
  });

  document.querySelectorAll(".btn-chip[data-interval]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".btn-chip[data-interval]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.chartInterval = btn.dataset.interval;
      if (state.selectedSetup) {
        renderSetupChart(
          state.selectedSetup,
          false,
          `Memuat timeframe ${btn.textContent.trim()} (${state.selectedSetup.symbol})...`
        );
      }
    });
  });

  document.getElementById("toggle-ema").addEventListener("change", () => {
    if (state.selectedSetup) {
      renderSetupChart(state.selectedSetup, false, "Memperbarui indikator EMA 21/50/200...");
    }
  });
  document.getElementById("toggle-volume").addEventListener("change", () => {
    if (state.selectedSetup) {
      renderSetupChart(state.selectedSetup, false, "Memperbarui indikator Volume...");
    }
  });
  document.getElementById("toggle-dss").addEventListener("change", () => {
    if (state.selectedSetup) {
      renderSetupChart(state.selectedSetup, false, "Memperbarui indikator DSS Bressert...");
    }
  });

  document.getElementById("btn-mark-skipped").addEventListener("click", () => updateManualStatus("MANUAL_SKIPPED"));
  document.getElementById("btn-check-invalidation-ai")?.addEventListener("click", () => {
    triggerSelectedSetupInvalidationAI();
  });
  document.getElementById("cfg-invalidation-check-enabled")?.addEventListener("change", (ev) => {
    const invInt = document.getElementById("cfg-invalidation-check-interval");
    if (invInt) invInt.disabled = !ev.target.checked;
  });
  document.getElementById("btn-open-edit-status").addEventListener("click", () => {
    if (state.selectedSetup) openEditStatusModal(state.selectedSetup);
  });
  document.getElementById("btn-close-edit-status").addEventListener("click", () => {
    document.getElementById("edit-status-modal").classList.add("hidden");
  });
  document.getElementById("btn-cancel-edit-status").addEventListener("click", () => {
    document.getElementById("edit-status-modal").classList.add("hidden");
  });
  document.getElementById("edit-status-select").addEventListener("change", () => {
    document.getElementById("edit-close-price").value = "";
    syncEditStatusFields(state.editingSetup);
  });
  const saveEditStatusBtn = document.getElementById("btn-save-edit-status");
  const saveEditStatusLabel = saveEditStatusBtn.textContent;
  saveEditStatusBtn.addEventListener("click", async () => {
    if (saveEditStatusBtn.disabled) return;
    saveEditStatusBtn.disabled = true;
    saveEditStatusBtn.setAttribute("aria-busy", "true");
    saveEditStatusBtn.classList.add("is-saving");
    saveEditStatusBtn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span>Menyimpan...`;
    document.getElementById("btn-cancel-edit-status").disabled = true;
    try {
      await handleSaveEditStatus();
    } finally {
      saveEditStatusBtn.disabled = false;
      saveEditStatusBtn.removeAttribute("aria-busy");
      saveEditStatusBtn.classList.remove("is-saving");
      saveEditStatusBtn.textContent = saveEditStatusLabel;
      document.getElementById("btn-cancel-edit-status").disabled = false;
    }
  });

  async function handleSaveEditStatus() {
    const statusVal = document.getElementById("edit-status-select").value;
    const entryParsed = parseOptionalFloatText(document.getElementById("edit-manual-entry").value);
    const slParsed = parseOptionalFloatText(document.getElementById("edit-stop-loss").value);
    const tpParsed = parseOptionalFloatText(document.getElementById("edit-take-profit").value);
    const closeParsed = parseOptionalFloatText(document.getElementById("edit-close-price").value);

    if (Number.isNaN(entryParsed)) {
      showToast("Harga entry manual harus berupa angka positif.", true);
      return;
    }
    if (Number.isNaN(slParsed) || Number.isNaN(tpParsed)) {
      showToast("Stop Loss dan Take Profit harus berupa angka positif.", true);
      return;
    }
    if (statusVal === "CLOSED_MANUAL_TP" || statusVal === "CLOSED_MANUAL_CL") {
      if (closeParsed === null || Number.isNaN(closeParsed)) {
        showToast("Harga close (TP / CL) wajib diisi angka positif.", true);
        return;
      }
    }

    const extRaw = document.getElementById("edit-extend-hours")?.value;
    const extParsed = extRaw ? Number(extRaw) : null;
    if (statusVal === "EXTENDED" && (!Number.isInteger(extParsed) || extParsed < 1 || extParsed > 720)) {
      showToast("Durasi perpanjang expiry harus berupa angka bulat 1–720 jam.", true);
      return;
    }

    const bepParsed = parseOptionalFloatText(document.getElementById("edit-sl-bep-price")?.value);
    if (statusVal === "MOVE_SL_BEP") {
      if (Number.isNaN(bepParsed)) {
        showToast("Harga SL-BEP harus berupa angka positif.", true);
        return;
      }
      const stSetup = state.editingSetup;
      if (stSetup) {
        const effEntry = Number(stSetup.manual_entry_price ?? stSetup.entry_price);
        const effBep = bepParsed ?? effEntry;
        const livePx = Number(stSetup.live_price);
        if (stSetup.decision === "LONG" && effBep < effEntry) {
          showToast(`SL-BEP LONG (${fmtPrice(effBep)}) tidak boleh di bawah Entry (${fmtPrice(effEntry)}).`, true);
          return;
        }
        if (stSetup.decision === "SHORT" && effBep > effEntry) {
          showToast(`SL-BEP SHORT (${fmtPrice(effBep)}) tidak boleh di atas Entry (${fmtPrice(effEntry)}).`, true);
          return;
        }
        if (Number.isFinite(livePx) && livePx > 0) {
          if (stSetup.decision === "LONG" && (livePx <= effEntry || livePx <= effBep)) {
            showToast(`Posisi LONG belum profit / harga (${fmtPrice(livePx)}) harus di atas Entry & SL-BEP.`, true);
            return;
          }
          if (stSetup.decision === "SHORT" && (livePx >= effEntry || livePx >= effBep)) {
            showToast(`Posisi SHORT belum profit / harga (${fmtPrice(livePx)}) harus di bawah Entry & SL-BEP.`, true);
            return;
          }
        }
      }
    }

    const canSendRisk = statusVal === "MANUAL_TAKEN" || statusVal === "ENTRY_HIT" || statusVal === "EXTENDED" || statusVal === "OPEN";
    const ok = await updateManualStatus(statusVal, {
      manual_entry_price:
        statusVal === "OPEN" ||
        statusVal === "EXTENDED" ||
        statusVal === "MANUAL_TAKEN" ||
        statusVal === "ENTRY_HIT" ||
        statusVal === "CLOSED_MANUAL_TP" ||
        statusVal === "CLOSED_MANUAL_CL"
          ? entryParsed
          : null,
      sl_bep_price: statusVal === "MOVE_SL_BEP" ? bepParsed : null,
      live_price: statusVal === "MOVE_SL_BEP" && state.editingSetup?.live_price ? Number(state.editingSetup.live_price) : null,
      stop_loss: canSendRisk ? slParsed : null,
      take_profit: canSendRisk ? tpParsed : null,
      resolved_price:
        statusVal === "CLOSED_MANUAL_TP" || statusVal === "CLOSED_MANUAL_CL" ? closeParsed : null,
      extend_hours: statusVal === "EXTENDED" ? extParsed : null,
      manual_notes: document.getElementById("edit-manual-notes").value,
    });
    if (ok) {
      document.getElementById("edit-status-modal").classList.add("hidden");
    }
  }

  document.getElementById("btn-dismiss-error").addEventListener("click", hideErrorBanner);
  document.getElementById("btn-dismiss-btc-reversal")?.addEventListener("click", hideBtcReversalBanner);
  document.getElementById("btn-clear-btc-reversal")?.addEventListener("click", clearBtcReversalAlertOnServer);

  const btnScanBtc = document.getElementById("btn-scan-btc-mover");
  if (btnScanBtc) btnScanBtc.addEventListener("click", triggerBtcMarketMoverScan);
  const btnToggleBtc = document.getElementById("btn-toggle-btc-mover");
  if (btnToggleBtc) {
    btnToggleBtc.addEventListener("click", () => {
      const body = document.getElementById("btc-mover-body");
      if (!body) return;
      const nextCollapsed = !body.classList.contains("hidden");
      setBtcMoverCollapsed(nextCollapsed, true);
    });
  }

  async function executeRunScan() {
    try {
      hideErrorBanner();
      state.scanStartingUntilMs = Date.now() + 8000;
      syncScanButtonsState(true);
      const res = await apiRequest("/api/scanner/run", { method: "POST" });
      showToast(res.message);

      if (!res.started) {
        state.scanStartingUntilMs = 0;
        const stNow = await loadHealthAndStatus();
        syncScanButtonsState(stNow?.is_running);
        return;
      }

      if (state.scanPollTimer) {
        clearInterval(state.scanPollTimer);
        state.scanPollTimer = null;
      }

      const prevRunId = res.prev_run_id || 0;
      let checks = 0;
      let consecutiveErrors = 0;
      const timer = setInterval(async () => {
        checks += 1;
        try {
          const st = await loadHealthAndStatus();
          consecutiveErrors = 0;
          const latest = st.recent_runs && st.recent_runs[0];
          const hasFinishedNewRun = latest && latest.id > prevRunId && latest.status !== "RUNNING";
          if (!st.is_running && (hasFinishedNewRun || checks >= 5)) {
            clearInterval(timer);
            if (state.scanPollTimer === timer) state.scanPollTimer = null;
            state.scanStartingUntilMs = 0;
            syncScanButtonsState(false);
            await Promise.all([loadSetups({ silentSound: true }), loadAnalytics()]);
            if (latest && latest.status === "FAILED") {
              showToast(`Scan #${latest.id} gagal: ${latest.error_message || "Cek banner error"}`, true);
              playNotificationSound("loss");
            } else if (latest && latest.status === "CANCELLED") {
              showToast(`Scan #${latest.id} dihentikan.`);
              playNotificationSound("status");
            } else if (latest && latest.status === "COMPLETED") {
              showToast(`Scan #${latest.id} selesai: ${latest.setups_created_count} setup baru.`);
              playNotificationSound(latest.setups_created_count > 0 ? "win" : "status");
            } else {
              playNotificationSound("status");
            }
          }
        } catch (pollErr) {
          consecutiveErrors += 1;
          if (consecutiveErrors >= 5) {
            showErrorBanner("Gangguan Koneksi Memantau Scan", pollErr.message);
          }
          // Jangan paksa enable tombol saat koneksi sempat putus; tunggu poll berikutnya memulihkan status aktual.
        }
      }, 2000);
      state.scanPollTimer = timer;
    } catch (err) {
      state.scanStartingUntilMs = 0;
      syncScanButtonsState(false);
      showErrorBanner("Gagal Menjalankan Scan", err.message);
      showToast(err.message, true);
    }
  }

  function closeConfirmRunScanModal() {
    document.getElementById("confirm-scan-modal")?.classList.add("hidden");
  }

  async function openConfirmRunScanModal() {
    const modal = document.getElementById("confirm-scan-modal");
    if (!modal) {
      executeRunScan();
      return;
    }
    try {
      const [, , freshScannerCfg] = await Promise.all([
        loadStrategies(),
        loadBtcMarketMover(),
        apiRequest("/api/scanner/settings"),
      ]);
      if (freshScannerCfg) state.scannerSettings = freshScannerCfg;
    } catch (_) {
      // Fallback to currently cached state if refresh fails
    }
    const llmLabel = document.getElementById("active-llm-label")?.textContent || "-";
    const activeStrats = (state.strategies || []).filter((s) => s.is_active);
    const scannerCfg = state.scannerSettings || {};
    const pairMode = String(scannerCfg.pair_selection_mode || "AI_AUTOPILOT").toUpperCase() === "CUSTOM" ? "CUSTOM" : "AI_AUTOPILOT";
    const customPairs = Array.isArray(scannerCfg.selected_pairs) ? scannerCfg.selected_pairs : [];

    const llmEl = document.getElementById("confirm-scan-llm");
    const pairModeEl = document.getElementById("confirm-scan-pair-mode");
    const pairsDetailEl = document.getElementById("confirm-scan-pairs-detail");

    if (llmEl) llmEl.textContent = llmLabel;
    if (pairModeEl) {
      pairModeEl.innerHTML =
        pairMode === "CUSTOM"
          ? `<span class="badge badge-open">Pilih Pair Manual${scannerCfg.manual_ai_routing !== false ? " + Routing AI" : " (Semua Strategi)"}</span>`
          : `<span class="badge badge-open">AI Hunter + Autopilot${scannerCfg.autopilot_event_radar_enabled ? " + Hybrid Radar" : ""}</span>`;
      if (scannerCfg.quiet_market_mode_enabled) {
        pairModeEl.innerHTML += ` <span class="badge badge-muted" title="Aturan scan dilonggarkan untuk market sepi / weekend">&#127769; Mode Market Sepi</span>`;
      }
    }
    if (pairsDetailEl) {
      if (pairMode === "CUSTOM") {
        if (customPairs.length) {
          const preview = customPairs.slice(0, 12);
          const extra = customPairs.length - preview.length;
          pairsDetailEl.innerHTML =
            preview.map((sym) => `<span class="badge badge-neutral">${escapeHtml(sym)}</span>`).join("") +
            (extra > 0 ? `<span class="badge badge-open">+${extra} lainnya (${customPairs.length} total)</span>` : "");
        } else {
          pairsDetailEl.innerHTML = `<span class="badge badge-hit-sl">Belum ada pair dipilih di Settings</span>`;
        }
      } else if (pairMode === "AI_AUTOPILOT") {
        const autoMin = `$${Number(scannerCfg.auto_pair_min_volume || 0).toLocaleString("en-US")}`;
        const triageLbl = scannerCfg.autopilot_triage_model_id
          ? ` • Triage: ${escapeHtml(scannerCfg.autopilot_triage_model_id)}`
          : " • 1 Model";
        pairsDetailEl.innerHTML = `<span class="badge badge-neutral">Sapu ${scannerCfg.autopilot_pool_size ?? 40} pair &rarr; Maks ${scannerCfg.autopilot_max_picks ?? 8} routed</span> <span class="subtitle-sm">Min vol: ${autoMin}${triageLbl}</span>`;
      }
    }
    renderConfirmBtcSection(activeStrats);
    modal.classList.remove("hidden");
  }

  document.getElementById("btn-run-scan").addEventListener("click", openConfirmRunScanModal);
  document.getElementById("btn-stop-scan")?.addEventListener("click", () => openConfirmStopScanModal(null));
  document.getElementById("btn-close-confirm-stop-scan")?.addEventListener("click", closeConfirmStopScanModal);
  document.getElementById("btn-cancel-confirm-stop-scan")?.addEventListener("click", closeConfirmStopScanModal);
  document.getElementById("confirm-stop-scan-modal")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "confirm-stop-scan-modal") closeConfirmStopScanModal();
  });
  document.getElementById("btn-confirm-stop-scan-ok")?.addEventListener("click", () => {
    const pending = _pendingStopScan;
    closeConfirmStopScanModal();
    if (pending) {
      stopScanRun(pending.runId, pending.triggerBtn);
    } else {
      stopScanRun(null);
    }
  });
  document.getElementById("btn-close-confirm-scan")?.addEventListener("click", closeConfirmRunScanModal);
  document.getElementById("btn-cancel-confirm-scan")?.addEventListener("click", closeConfirmRunScanModal);
  document.getElementById("confirm-scan-modal")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "confirm-scan-modal") closeConfirmRunScanModal();
  });
  document.getElementById("btn-confirm-scan-btc")?.addEventListener("click", runConfirmBtcScan);
  document.getElementById("btn-confirm-run-scan")?.addEventListener("click", () => {
    closeConfirmRunScanModal();
    executeRunScan();
  });

  document.getElementById("btn-close-confirm-delete")?.addEventListener("click", closeConfirmDeleteModal);
  document.getElementById("btn-cancel-confirm-delete")?.addEventListener("click", closeConfirmDeleteModal);
  document.getElementById("confirm-delete-modal")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "confirm-delete-modal") closeConfirmDeleteModal();
  });
  document.getElementById("btn-confirm-delete-ok")?.addEventListener("click", async () => {
    const fn = pendingDeleteAction;
    closeConfirmDeleteModal();
    if (typeof fn === "function") {
      try {
        await fn();
      } catch (err) {
        showToast(err.message, true);
      }
    }
  });

  const btnToggleSound = document.getElementById("btn-toggle-sound");
  if (btnToggleSound) {
    btnToggleSound.addEventListener("click", () => {
      unlockAudioContext();
      const nextEnabled = !isSoundEnabled();
      localStorage.setItem(SOUND_ENABLED_KEY, nextEnabled ? "1" : "0");
      renderSoundToggleButton();
      renderSoundUnlockHint();
      if (nextEnabled) {
        playNotificationSound("status");
        showToast("Suara notifikasi diaktifkan.");
      } else {
        showToast("Suara notifikasi dimatikan.");
      }
    });
  }

  document.getElementById("btn-run-tracker").addEventListener("click", async () => {
    if (trackerRunInFlight) return;
    trackerRunInFlight = true;
    const trackerBtnEl = document.getElementById("btn-run-tracker");
    const trackerLabelEl = document.getElementById("tracker-btn-label");
    trackerBtnEl.disabled = true;
    trackerBtnEl.setAttribute("aria-busy", "true");
    trackerBtnEl.classList.add("is-loading");
    if (trackerLabelEl) trackerLabelEl.textContent = "Checking...";
    else trackerBtnEl.textContent = "Checking...";
    try {
      const res = await apiRequest("/api/tracker/run", { method: "POST" });
      hideErrorBanner();
      showToast(
        `Checked ${res.checked} setup(s): EntryHit=${res.entry_hit || 0}, TP=${res.hit_tp}, SL=${res.hit_sl}, Exp=${res.expired}`
      );
      await Promise.all([loadSetups(), loadAnalytics(), loadHealthAndStatus()]);
    } catch (err) {
      showErrorBanner("Outcome Tracker Error", err.message);
      showToast(err.message, true);
    } finally {
      trackerRunInFlight = false;
      trackerBtnEl.disabled = false;
      trackerBtnEl.removeAttribute("aria-busy");
      trackerBtnEl.classList.remove("is-loading");
      if (trackerLabelEl) trackerLabelEl.textContent = trackerBtnLabel;
      else trackerBtnEl.textContent = trackerBtnLabel;
    }
  });

  document.querySelectorAll("[data-modal-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-modal-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      document.querySelectorAll(".modal-tab-pane").forEach((p) => p.classList.add("hidden"));
      document.getElementById(btn.dataset.modalTab).classList.remove("hidden");
    });
  });
  document.getElementById("btn-save-scanner-settings").addEventListener("click", saveScannerSettings);
  document.getElementById("cfg-mexc-private-enabled")?.addEventListener("change", syncMexcPrivateToggleUI);
  wireSystemStatusDropdown();
  document.getElementById("cfg-telegram-enabled")?.addEventListener("change", syncTelegramDetailsVisibility);
  document.getElementById("btn-test-telegram")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-test-telegram");
    if (btn) btn.disabled = true;
    try {
      const botToken = document.getElementById("cfg-telegram-bot-token")?.value?.trim() || "";
      const chatId = document.getElementById("cfg-telegram-chat-id")?.value?.trim() || "";
      const res = await apiRequest("/api/telegram/test", {
        method: "POST",
        body: JSON.stringify({
          bot_token: botToken || null,
          chat_id: chatId || null,
        }),
      });
      showToast(res.message || "OK", !res.success);
    } catch (err) {
      showToast(err.message || "Gagal test Telegram", true);
    } finally {
      if (btn) btn.disabled = false;
    }
  });
  bindPairPickerEvents();
  document.querySelectorAll('input[name="scan_mode"]').forEach((radio) => {
    radio.addEventListener("change", syncScanIntervalState);
  });
  document.getElementById("btn-toggle-add-strategy").addEventListener("click", () => {
    const card = document.getElementById("strategy-form-card");
    if (card.classList.contains("hidden")) {
      openStrategyForm(null);
    } else {
      card.classList.add("hidden");
    }
  });
  document.getElementById("btn-cancel-strategy-form").addEventListener("click", () => {
    document.getElementById("strategy-form-card").classList.add("hidden");
  });
  document.getElementById("btn-cancel-strategy-form-2").addEventListener("click", () => {
    document.getElementById("strategy-form-card").classList.add("hidden");
  });
  document.getElementById("btn-save-strategy").addEventListener("click", saveStrategyForm);
  document.getElementById("strat-json-file").addEventListener("change", handleStrategyJsonUpload);
  document.getElementById("btn-save-ai-settings").addEventListener("click", saveAISettings);
  document.getElementById("btn-test-ai-conn").addEventListener("click", testAIConnection);
  const cmdFormatEl = document.getElementById("cfg-cmd-format");
  if (cmdFormatEl) cmdFormatEl.addEventListener("change", syncCommandCodeUrlForFormat);
  document.getElementById("btn-toggle-add-model").addEventListener("click", () => {
    const card = document.getElementById("add-model-card");
    const wasHidden = card.classList.contains("hidden");
    if (wasHidden) resetAddModelForm();
    card.classList.toggle("hidden");
  });
  document.getElementById("btn-cancel-add-model").addEventListener("click", () => {
    resetAddModelForm();
    document.getElementById("add-model-card").classList.add("hidden");
  });
  document.getElementById("btn-add-model").addEventListener("click", addAIModel);

  document.getElementById("ai-filter-provider").addEventListener("change", renderAIModelsTable);
  document.getElementById("ai-filter-free").addEventListener("change", renderAIModelsTable);
  document.getElementById("ai-filter-search").addEventListener("input", renderAIModelsTable);
  document.querySelectorAll('input[name="active_provider"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      if (radio.checked) {
        highlightSelectedProviderCard(radio.value);
        document.getElementById("ai-filter-provider").value = radio.value;
        document.getElementById("new-model-provider").value = radio.value;
        renderAIModelsTable();
      }
    });
  });

  document.getElementById("live-chart-interval").addEventListener("change", (e) => {
    localStorage.setItem("mexc_live_chart_ms", e.target.value);
    restartLiveChartTimer();
  });

  document.getElementById("btn-close-setting-info").addEventListener("click", () => {
    document.getElementById("setting-info-box").classList.add("hidden");
  });
  document.querySelectorAll(".info-btn").forEach((btn) => {
    btn.title = btn.dataset.info || "";
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const box = document.getElementById("setting-info-box");
      document.getElementById("setting-info-title").textContent = btn.dataset.infoTitle || "Info";
      document.getElementById("setting-info-desc").textContent = btn.dataset.info || "";
      box.classList.remove("hidden");
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });
}

function restartLiveChartTimer() {
  if (state.liveChartTimer) {
    clearInterval(state.liveChartTimer);
    state.liveChartTimer = null;
  }
  stopWsChartFallbackTimer();

  const rawVal = String(document.getElementById("live-chart-interval")?.value || "ws");
  if (rawVal === "ws") {
    syncChartWsSubscription();
    if (!state.wsConnected || !state.mexcWsConnected) {
      startWsChartFallbackTimer();
    }
    return;
  }

  unsubscribeChartWs();
  const intervalMs = Number(rawVal || 0);
  if (intervalMs > 0) {
    state.liveChartTimer = setInterval(() => {
      if (state.selectedSetup && !document.hidden) {
        renderSetupChart(state.selectedSetup, true);
      }
    }, intervalMs);
  }
}

function isLiveChartWsMode() {
  return String(document.getElementById("live-chart-interval")?.value || "ws") === "ws";
}

function startWsChartFallbackTimer() {
  if (state.wsChartFallbackTimer || !isLiveChartWsMode()) return;
  state.wsChartFallbackTimer = setInterval(() => {
    if (!isLiveChartWsMode()) {
      stopWsChartFallbackTimer();
      return;
    }
    if (state.wsConnected && state.mexcWsConnected) {
      stopWsChartFallbackTimer();
      return;
    }
    if (state.selectedSetup && !document.hidden) {
      renderSetupChart(state.selectedSetup, true);
    }
  }, 5000);
}

function stopWsChartFallbackTimer() {
  if (state.wsChartFallbackTimer) {
    clearInterval(state.wsChartFallbackTimer);
    state.wsChartFallbackTimer = null;
  }
}

function updateWsStatusPill(mode = "offline", detail = "") {
  const pill = document.getElementById("ws-status-pill");
  const label = document.getElementById("ws-status-label");
  if (!pill || !label) return;
  if (!getAuthToken()) {
    pill.classList.add("hidden");
    return;
  }
  pill.classList.remove("hidden", "is-connected", "is-reconnecting", "is-offline");
  if (mode === "connected") {
    pill.classList.add("is-connected");
    const tags = [];
    if (state.mexcWsConnected) tags.push("Chart");
    if (state.mexcPrivateWsConnected) tags.push("MEXC Private");
    label.textContent = tags.length ? `WS Live • ${tags.join(" + ")}` : "WS Live";
    pill.title =
      `WebSocket App aktif` +
      ` | MEXC Public WS: ${state.mexcWsConnected ? "Connected" : "Standby"}` +
      ` | MEXC Private WS: ${state.mexcPrivateWsConnected ? "Connected" : "Off/Standby"}`;
  } else if (mode === "reconnecting") {
    pill.classList.add("is-reconnecting");
    label.textContent = "WS Reconnecting...";
    pill.title = detail || "Menyambung ulang WebSocket...";
  } else {
    pill.classList.add("is-offline");
    label.textContent = "WS Offline";
    pill.title = detail || "WebSocket tidak terhubung (fallback ke REST polling)";
  }
  syncSystemStatusSummary();
}

function syncSystemStatusSummary() {
  const trigger = document.getElementById("btn-system-status-toggle");
  const summaryEl = document.getElementById("system-status-summary");
  if (!trigger || !summaryEl) return;
  const acc = state.mexcAccount;
  const wsPill = document.getElementById("ws-status-pill");
  const llmPill = document.getElementById("active-llm-pill");

  const parts = [];
  if (acc && acc.configured && acc.connected) {
    parts.push(`$${Number(acc.usdt_available ?? 0).toFixed(2)}`);
  }
  const st = state.lastScannerStatus || {};
  const radar = st.event_radar || {};
  if (radar.active) {
    parts.push(Number(radar.pending_count || 0) > 0 ? `Radar: ${radar.pending_count}` : `Radar`);
  }
  if (wsPill && !wsPill.classList.contains("hidden")) {
    if (wsPill.classList.contains("is-connected")) parts.push("Live");
    else if (wsPill.classList.contains("is-reconnecting")) parts.push("Reconnecting");
    else parts.push("Offline");
  }
  summaryEl.textContent = parts.length ? parts.join(" • ") : "Status Sistem";

  trigger.classList.remove("is-warn", "is-error");
  if (
    (acc && acc.configured && !acc.connected) ||
    (wsPill && !wsPill.classList.contains("hidden") && wsPill.classList.contains("is-offline"))
  ) {
    trigger.classList.add("is-error");
  } else if (
    (llmPill && llmPill.classList.contains("warn")) ||
    (wsPill && !wsPill.classList.contains("hidden") && wsPill.classList.contains("is-reconnecting"))
  ) {
    trigger.classList.add("is-warn");
  }
}

function wireSystemStatusDropdown() {
  const wrap = document.getElementById("system-status-dropdown");
  const btn = document.getElementById("btn-system-status-toggle");
  const menu = document.getElementById("system-status-menu");
  if (!wrap || !btn || !menu || btn.dataset.bound) return;
  btn.dataset.bound = "1";

  const setOpen = (open) => {
    menu.classList.toggle("hidden", !open);
    wrap.classList.toggle("open", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  };

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    setOpen(menu.classList.contains("hidden"));
  });
  menu.addEventListener("click", (e) => e.stopPropagation());
  document.addEventListener("click", () => setOpen(false));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") setOpen(false);
  });
}

function sendWsJson(payload) {
  if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return false;
  try {
    state.ws.send(JSON.stringify(payload));
    return true;
  } catch (_err) {
    return false;
  }
}

function unsubscribeChartWs() {
  if (state.wsSubscribedChartKey) {
    sendWsJson({ action: "unsubscribe_chart" });
    state.wsSubscribedChartKey = null;
  }
}

function syncChartWsSubscription() {
  if (!isLiveChartWsMode() || !state.selectedSetup) {
    unsubscribeChartWs();
    return;
  }
  const sym = String(state.selectedSetup.symbol || "").trim().toUpperCase();
  const iv = String(state.chartInterval || "Min15").trim();
  if (!sym || !iv) return;

  const key = `${sym}|${iv}`;
  if (!state.wsConnected) {
    state.wsSubscribedChartKey = null;
    startWsChartFallbackTimer();
    return;
  }
  if (state.wsSubscribedChartKey === key) return;

  if (sendWsJson({ action: "subscribe_chart", symbol: sym, interval: iv, replace: true })) {
    state.wsSubscribedChartKey = key;
  }
}

function applyRealtimeChartCandle(candle) {
  if (!candle || !state.selectedSetup || !state.candleSeries || !state.chartCandles.length) return;
  if (state.chartLoading) return;

  const nextTime = Number(candle.time);
  const lastExisting = state.chartCandles[state.chartCandles.length - 1];
  if (!Number.isFinite(nextTime) || !lastExisting) return;
  if (nextTime < lastExisting.time) return;

  const isNewBar = nextTime > lastExisting.time;
  const bar = {
    time: nextTime,
    open: Number(candle.open),
    high: Number(candle.high),
    low: Number(candle.low),
    close: Number(candle.close),
    volume: Number(candle.volume || 0),
  };

  if (isNewBar) {
    state.chartCandles.push(bar);
    if (state.chartCandles.length > 320) {
      state.chartCandles.shift();
    }
  } else {
    state.chartCandles[state.chartCandles.length - 1] = bar;
  }
  state.lastCandleTime = nextTime;

  state.candleSeries.update(bar);

  const showVolume = document.getElementById("toggle-volume")?.checked ?? true;
  if (showVolume && state.volumeSeries) {
    state.volumeSeries.update({
      time: bar.time,
      value: bar.volume,
      color: bar.close >= bar.open ? "rgba(16, 185, 129, 0.45)" : "rgba(239, 68, 68, 0.45)",
    });
  }

  const showEma = document.getElementById("toggle-ema")?.checked ?? false;
  if (showEma && state.wsLastEma) {
    if (isNewBar) {
      state.wsLastEma.prevEma21 = state.wsLastEma.ema21;
      state.wsLastEma.prevEma50 = state.wsLastEma.ema50;
      state.wsLastEma.prevEma200 = state.wsLastEma.ema200;
      state.wsLastEma.time = bar.time;
    }
    const updateEmaPoint = (prevVal, period, series) => {
      if (!Number.isFinite(prevVal) || !series) return null;
      const k = 2 / (period + 1);
      const val = bar.close * k + prevVal * (1 - k);
      series.update({ time: bar.time, value: val });
      return val;
    };
    const e21 = updateEmaPoint(state.wsLastEma.prevEma21, 21, state.ema21Series);
    const e50 = updateEmaPoint(state.wsLastEma.prevEma50, 50, state.ema50Series);
    const e200 = updateEmaPoint(state.wsLastEma.prevEma200, 200, state.ema200Series);
    if (e21 !== null) state.wsLastEma.ema21 = e21;
    if (e50 !== null) state.wsLastEma.ema50 = e50;
    if (e200 !== null) state.wsLastEma.ema200 = e200;
  }

  const subtitleEl = document.getElementById("chart-subtitle");
  if (subtitleEl) {
    subtitleEl.textContent =
      `Interval ${state.chartInterval} • Live WS: ${fmtPrice(bar.close)} • Status: ${state.selectedSetup.status} • Update ${formatJakartaTime()}`;
  }

  scheduleOverlayRender();

  // When a brand new candle bar opens, trigger one silent REST refresh so DSS Bressert & EMAs resync cleanly
  if (isNewBar && !document.hidden) {
    renderSetupChart(state.selectedSetup, true);
  }
}

function scheduleDebouncedSetupsRefresh() {
  if (state.wsSetupsDebounceTimer) {
    clearTimeout(state.wsSetupsDebounceTimer);
  }
  state.wsSetupsDebounceTimer = setTimeout(async () => {
    state.wsSetupsDebounceTimer = null;
    if (!getAuthToken()) return;
    try {
      await Promise.all([loadSetups(), loadAnalytics(), loadMexcAccountStatus()]);
    } catch (_err) {
      // ignore transient error
    }
  }, 500);
}

function handleAppWsEvent(msg) {
  if (!msg || typeof msg !== "object") return;
  const type = msg.type;
  const data = msg.data || {};

  if (type === "connected") {
    state.mexcWsConnected = Boolean(data.mexc_ws_connected);
    state.mexcWsError = data.mexc_ws_error || null;
    state.mexcPrivateWsConnected = Boolean(data.mexc_private_ws_connected);
    state.mexcPrivateWsError = data.mexc_private_ws_error || null;
    updateWsStatusPill("connected");
    syncChartWsSubscription();
    if (state.mexcWsConnected) {
      stopWsChartFallbackTimer();
    } else if (isLiveChartWsMode()) {
      startWsChartFallbackTimer();
    }
    return;
  }

  if (type === "mexc_private_ws_status") {
    state.mexcPrivateWsConnected = Boolean(data.connected);
    state.mexcPrivateWsError = data.error || null;
    updateWsStatusPill(state.wsConnected ? "connected" : "offline");
    return;
  }

  if (type === "mexc_account_updated") {
    loadMexcAccountStatus().catch(() => {});
    return;
  }

  if (type === "live_price") {
    const sym = String(data.symbol || "").toUpperCase();
    const px = Number(data.price);
    const fairPxRaw = Number(data.fair_price);
    const fairPx = Number.isFinite(fairPxRaw) && fairPxRaw > 0 ? fairPxRaw : px;
    if (!sym || !Number.isFinite(px) || px <= 0) return;
    updateLiveSetupPnlCells(sym, px, fairPx);
    return;
  }

  if (type === "mexc_ws_status") {
    state.mexcWsConnected = Boolean(data.connected);
    state.mexcWsError = data.error || null;
    updateWsStatusPill(state.wsConnected ? "connected" : "offline");
    if (state.mexcWsConnected) {
      stopWsChartFallbackTimer();
      // Resync chart once upon MEXC WS reconnect to close any candle gap
      if (isLiveChartWsMode() && state.selectedSetup && !document.hidden) {
        renderSetupChart(state.selectedSetup, true);
      }
    } else if (isLiveChartWsMode()) {
      startWsChartFallbackTimer();
    }
    return;
  }

  if (type === "chart_kline") {
    if (!isLiveChartWsMode() || !state.selectedSetup) return;
    const sym = String(data.symbol || "").toUpperCase();
    const iv = String(data.interval || "");
    if (sym === String(state.selectedSetup.symbol || "").toUpperCase() && iv === state.chartInterval) {
      if (!state.mexcWsConnected) {
        state.mexcWsConnected = true;
        updateWsStatusPill("connected");
        stopWsChartFallbackTimer();
      }
      applyRealtimeChartCandle(data.candle);
    }
    return;
  }

  if (type === "scan_progress") {
    const prog = data.progress;
    const badge = document.getElementById("scanner-status-badge");
    if (badge && data.is_running && prog) {
      badge.className = "badge badge-open";
      badge.textContent = Number.isFinite(prog.percent) ? `Scanning... ${prog.percent}%` : "Scanning...";
      badge.title = prog.stage_label
        ? `${prog.stage_label}${prog.detail ? ` — ${prog.detail}` : ""}`
        : "";
    }
    syncScanButtonsState(Boolean(data.is_running));

    const modal = document.getElementById("scan-eval-modal");
    if (
      modal &&
      !modal.classList.contains("hidden") &&
      state.evalModalRunId &&
      prog &&
      Number(prog.scan_run_id) === Number(state.evalModalRunId)
    ) {
      if (!state.wsEvalRefreshTimer) {
        state.wsEvalRefreshTimer = setTimeout(async () => {
          state.wsEvalRefreshTimer = null;
          if (state.evalModalRunId && !modal.classList.contains("hidden")) {
            try {
              await fetchAndRenderScanEvaluations(state.evalModalRunId, { preserveFilter: true });
            } catch (_err) {
              // ignore transient error
            }
          }
        }, 700);
      }
    }
    return;
  }

  if (type === "scan_status") {
    const isRunning = Boolean(data.is_running);
    const runId = Number(data.scan_run_id || 0);
    const runStatus = String(data.status || "");
    syncScanButtonsState(isRunning);

    if (isRunning) {
      loadHealthAndStatus().catch(() => {});
      return;
    }

    if (state.scanPollTimer) {
      clearInterval(state.scanPollTimer);
      state.scanPollTimer = null;
    }
    state.scanStartingUntilMs = 0;

    if (runId > 0 && state.wsLastHandledScanRunId !== runId) {
      state.wsLastHandledScanRunId = runId;
      Promise.all([loadHealthAndStatus(), loadSetups({ silentSound: true }), loadAnalytics()]).catch(() => {});
      if (runStatus === "FAILED") {
        showToast(`Scan #${runId} gagal: ${data.error_message || "Cek banner error"}`, true);
        playNotificationSound("loss");
      } else if (runStatus === "CANCELLED") {
        showToast(`Scan #${runId} dihentikan.`);
        playNotificationSound("status");
      } else if (runStatus === "COMPLETED") {
        const cnt = Number(data.setups_created_count || 0);
        showToast(`Scan #${runId} selesai: ${cnt} setup baru.`);
        playNotificationSound(cnt > 0 ? "win" : "status");
      }
    }

    const modal = document.getElementById("scan-eval-modal");
    if (modal && !modal.classList.contains("hidden") && state.evalModalRunId === runId) {
      stopEvalModalPolling();
      fetchAndRenderScanEvaluations(runId, { preserveFilter: true }).catch(() => {});
    }
    return;
  }

  if (type === "setup_created" || type === "setups_updated") {
    scheduleDebouncedSetupsRefresh();
    return;
  }

  if (type === "btc_market_mover_updated") {
    loadBtcMarketMover().catch(() => {});
    return;
  }

  if (type === "btc_regime_updated") {
    loadBtcDeskRegimePill();
    return;
  }

  if (type === "btc_reversal_alert") {
    showBtcReversalBanner(data);
    playNotificationSound("new_setup");
    scheduleDebouncedSetupsRefresh();
    return;
  }

  if (type === "btc_reversal_alert_cleared") {
    hideBtcReversalBanner();
    if (Number(data?.cleared_warnings || 0) > 0) {
      scheduleDebouncedSetupsRefresh();
    }
  }
}

function updateLiveSetupPnlCells(symbol, livePrice, fairPrice = null) {
  if (!Array.isArray(state.setups) || !state.setups.length) return;
  const effFairPx = Number.isFinite(Number(fairPrice)) && Number(fairPrice) > 0 ? Number(fairPrice) : livePrice;
  for (const s of state.setups) {
    if (String(s.symbol || "").toUpperCase() !== symbol) continue;
    if (s.status === "ENTRY_HIT" || s.status === "EXTENDED" || s.status === "MANUAL_TAKEN") {
      const entry = Number(s.manual_entry_price ?? s.entry_price);
      const tp = Number(s.take_profit);
      const sl = Number(s.stop_loss);
      if (Number.isFinite(entry) && Number.isFinite(tp) && Number.isFinite(sl)) {
        let pnl = null;
        if (s.decision === "LONG") {
          if (livePrice >= entry && tp > entry) {
            pnl = ((livePrice - entry) / (tp - entry)) * 100;
          } else if (livePrice < entry && entry > sl) {
            pnl = -((entry - livePrice) / (entry - sl)) * 100;
          }
        } else {
          if (livePrice <= entry && entry > tp) {
            pnl = ((entry - livePrice) / (entry - tp)) * 100;
          } else if (livePrice > entry && sl > entry) {
            pnl = -((livePrice - entry) / (sl - entry)) * 100;
          }
        }
        if (pnl !== null && Number.isFinite(pnl)) {
          s.unrealized_pnl_pct = pnl;
          const cell = document.querySelector(`[data-live-pnl-setup="${s.id}"]`);
          if (cell) {
            const toTp = pnl >= 0;
            cell.className = toTp ? "text-green" : "text-red";
            cell.innerHTML = `<b>${Math.abs(pnl).toFixed(2)}%</b> ${toTp ? "to TP" : "to SL"}`;
          }
        }
      }
    }

    // Live update MEXC Unrealized PNL [F] (USDT, ROE%, & IDR) for active MEXC positions
    const ord = s.latest_order;
    if (ord && (ord.status === "FILLED" || ord.status === "PARTIAL")) {
      const cs = Number(ord.contract_size);
      const remVol = Number(ord.remaining_vol ?? ord.vol);
      const ordEntry = Number(ord.avg_fill_price ?? s.manual_entry_price ?? ord.entry_price);
      const margin = Number(ord.live_margin_usdt ?? ord.margin_usdt);
      if (Number.isFinite(cs) && cs > 0 && Number.isFinite(remVol) && remVol > 0 && Number.isFinite(ordEntry) && ordEntry > 0) {
        const qtyCoin = remVol * cs;
        const isShort = String(ord.side || "").toUpperCase() === "OPEN_SHORT" || s.decision === "SHORT";
        const upnl = isShort ? (ordEntry - effFairPx) * qtyCoin : (effFairPx - ordEntry) * qtyCoin;
        const roe = Number.isFinite(margin) && margin > 0 ? (upnl / margin) * 100 : null;
        ord.live_unrealized_pnl_usdt = upnl;
        ord.live_unrealized_roe_pct = roe;
        ord.live_fair_price = effFairPx;

        const cls = upnl >= 0 ? "text-green" : "text-red";
        const roePart = roe !== null ? ` <span class="mexc-pos-roe">${roe >= 0 ? "+" : ""}${roe.toFixed(2)}%</span>` : "";
        document.querySelectorAll(`[data-live-mexc-upnl-setup="${s.id}"]`).forEach((el) => {
          el.className = `mexc-pos-val ${cls}`;
          el.innerHTML = `${fmtUsdtAmount(upnl, true)}${roePart}`;
        });
        const idrTxt = fmtIdrApprox(upnl, true);
        document.querySelectorAll(`[data-live-mexc-upnl-idr-setup="${s.id}"]`).forEach((el) => {
          el.className = `mexc-pos-idr ${cls}`;
          el.textContent = idrTxt;
          el.setAttribute("data-usdt-idr", String(upnl));
          el.setAttribute("data-usdt-idr-signed", "1");
        });
      }
    }
  }
}

function connectAppWebSocket() {
  const token = getAuthToken();
  if (!token) return;
  if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
    return;
  }

  state.wsManualClose = false;
  if (state.wsReconnectTimer) {
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = null;
  }

  const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${wsProto}//${window.location.host}/ws/events?token=${encodeURIComponent(token)}`;
  updateWsStatusPill("reconnecting", "Menghubungkan WebSocket...");

  let socket;
  try {
    socket = new WebSocket(wsUrl);
  } catch (err) {
    updateWsStatusPill("offline", err.message);
    return;
  }
  state.ws = socket;

  socket.onopen = () => {
    if (state.ws !== socket) return;
    state.wsConnected = true;
    state.wsReconnectDelayMs = 1500;
    state.wsSubscribedChartKey = null;
    updateWsStatusPill("connected");
    syncChartWsSubscription();

    if (state.wsPingTimer) clearInterval(state.wsPingTimer);
    state.wsPingTimer = setInterval(() => {
      sendWsJson({ action: "ping" });
    }, 25000);
  };

  socket.onmessage = (event) => {
    try {
      const parsed = JSON.parse(event.data);
      handleAppWsEvent(parsed);
    } catch (_err) {
      // ignore non-JSON frames
    }
  };

  socket.onclose = (event) => {
    if (state.ws !== socket) return;
    state.ws = null;
    state.wsConnected = false;
    state.mexcWsConnected = false;
    state.wsSubscribedChartKey = null;
    if (state.wsPingTimer) {
      clearInterval(state.wsPingTimer);
      state.wsPingTimer = null;
    }

    if (state.wsManualClose || !getAuthToken() || event.code === 4401) {
      updateWsStatusPill("offline");
      return;
    }

    updateWsStatusPill("reconnecting", `Koneksi terputus (code ${event.code}), menyambung ulang...`);
    if (isLiveChartWsMode()) {
      startWsChartFallbackTimer();
    }

    const delay = state.wsReconnectDelayMs;
    state.wsReconnectDelayMs = Math.min(15000, Math.round(state.wsReconnectDelayMs * 1.6));
    state.wsReconnectTimer = setTimeout(() => {
      state.wsReconnectTimer = null;
      connectAppWebSocket();
    }, delay);
  };

  socket.onerror = () => {
    // onclose will handle reconnect
  };
}

function disconnectAppWebSocket() {
  state.wsManualClose = true;
  state.wsConnected = false;
  state.mexcWsConnected = false;
  state.wsSubscribedChartKey = null;
  stopWsChartFallbackTimer();
  if (state.wsReconnectTimer) {
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = null;
  }
  if (state.wsPingTimer) {
    clearInterval(state.wsPingTimer);
    state.wsPingTimer = null;
  }
  if (state.ws) {
    try {
      state.ws.close(1000, "Logout");
    } catch (_err) {
      // ignore
    }
    state.ws = null;
  }
  updateWsStatusPill("offline");
}

const MAIN_VIEWS = ["scanner", "dashboard", "runs", "settings"];

function updateTopbarOverflow() {
  const topbar = document.getElementById("app-topbar");
  const nav = document.getElementById("topbar-nav");
  const dropdown = document.getElementById("nav-overflow-dropdown");
  const menu = document.getElementById("nav-overflow-menu");
  const moreBtn = document.getElementById("btn-nav-more");
  if (!topbar || !nav || !dropdown || !menu || !moreBtn) return;

  // Kembalikan semua tab ke nav (jaga-jaga bila pernah dipindah ke dropdown lama)
  const allItems = Array.from(document.querySelectorAll("[data-nav-item]"));
  allItems.forEach((el) => nav.insertBefore(el, dropdown));
  dropdown.classList.add("hidden");
  menu.classList.add("hidden");
  moreBtn.setAttribute("aria-expanded", "false");
  moreBtn.classList.remove("has-active");
  moreBtn.innerHTML = "Lainnya &#9662;";
  moreBtn.title = "Menu lainnya";

  // Header baru (gaya /live) memberi tab tampilan baris sendiri (.sc-subbar) yang bisa digeser
  // di layar sempit, jadi tab tidak lagi dipindah ke dropdown "Lainnya".
}

function closeTopbarMenuDropdown() {
  const panel = document.getElementById("topbar-menu-panel");
  const trigger = document.getElementById("btn-topbar-menu");
  if (panel) panel.classList.add("hidden");
  if (trigger) trigger.setAttribute("aria-expanded", "false");
}

function wireTopbarDropdown() {
  const dropdown = document.getElementById("nav-overflow-dropdown");
  const menu = document.getElementById("nav-overflow-menu");
  const moreBtn = document.getElementById("btn-nav-more");
  const mainDropdown = document.getElementById("topbar-menu-dropdown");
  const mainPanel = document.getElementById("topbar-menu-panel");
  const mainBtn = document.getElementById("btn-topbar-menu");
  const themeBtn = document.getElementById("btn-toggle-theme");

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      setTheme(isDarkTheme() ? "light" : "dark");
    });
  }

  if (dropdown && menu && moreBtn) {
    moreBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeTopbarMenuDropdown();
      const willOpen = menu.classList.contains("hidden");
      menu.classList.toggle("hidden", !willOpen);
      moreBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
  }

  if (mainDropdown && mainPanel && mainBtn) {
    mainBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (menu) menu.classList.add("hidden");
      if (moreBtn) moreBtn.setAttribute("aria-expanded", "false");
      const willOpen = mainPanel.classList.contains("hidden");
      mainPanel.classList.toggle("hidden", !willOpen);
      mainBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
  }

  document.addEventListener("click", (e) => {
    if (dropdown && menu && moreBtn && !dropdown.contains(e.target)) {
      menu.classList.add("hidden");
      moreBtn.setAttribute("aria-expanded", "false");
    }
    if (mainDropdown && !mainDropdown.contains(e.target)) {
      closeTopbarMenuDropdown();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (menu) menu.classList.add("hidden");
      if (moreBtn) moreBtn.setAttribute("aria-expanded", "false");
      closeTopbarMenuDropdown();
    }
  });

  const topbar = document.getElementById("app-topbar");
  if (topbar && typeof ResizeObserver === "function") {
    new ResizeObserver(() => updateTopbarOverflow()).observe(topbar);
  }
  window.addEventListener("resize", updateTopbarOverflow);
}

function switchMainView(viewName, updateHash = true) {
  const target = MAIN_VIEWS.includes(viewName) ? viewName : "scanner";
  MAIN_VIEWS.forEach((v) => {
    const el = document.getElementById(`view-${v}`);
    if (el) el.classList.toggle("hidden", v !== target);
  });

  document.querySelectorAll("button[data-view-tab]").forEach((btn) => {
    const isAct = btn.dataset.viewTab === target;
    btn.classList.toggle("active", isAct);
    btn.setAttribute("aria-selected", isAct ? "true" : "false");
  });

  // Highlight Menu trigger when a view inside the Menu dropdown (e.g. Settings & AI) is active
  const mainBtn = document.getElementById("btn-topbar-menu");
  const mainPanel = document.getElementById("topbar-menu-panel");
  if (mainBtn && mainPanel) {
    const hasActiveInside = Boolean(mainPanel.querySelector("button[data-view-tab].active"));
    mainBtn.classList.toggle("has-active", hasActiveInside);
  }

  // Close dropdown menus after selecting a tab
  const menu = document.getElementById("nav-overflow-menu");
  const moreBtn = document.getElementById("btn-nav-more");
  if (menu) menu.classList.add("hidden");
  if (moreBtn) moreBtn.setAttribute("aria-expanded", "false");
  closeTopbarMenuDropdown();
  updateTopbarOverflow();

  if (updateHash && window.history && typeof window.history.replaceState === "function") {
    const nextHash = `#${target}`;
    if (window.location.hash !== nextHash) {
      window.history.replaceState(null, "", nextHash);
    }
  }

  if (target === "settings") {
    loadAIModalData(true);
  } else if (target === "runs") {
    loadScanRuns();
  } else if (target === "scanner") {
    loadStrategies();
    loadBtcMarketMover();
  }

  requestAnimationFrame(() => {
    if (target === "dashboard") {
      if (state.strategyChart) state.strategyChart.resize();
      else loadAnalytics();
    } else if (target === "scanner" && state.chart) {
      const container = document.getElementById("candlestick-chart");
      if (container && container.clientWidth > 0) {
        state.chart.applyOptions({ width: container.clientWidth, height: container.clientHeight });
      }
      scheduleOverlayRender();
    }
  });
}

let latestBtcMoverReport = null;
let pendingDeleteAction = null;

function closeConfirmDeleteModal() {
  pendingDeleteAction = null;
  document.getElementById("confirm-delete-modal")?.classList.add("hidden");
}

function openConfirmDeleteModal({ title, message, detailHtml = "", onConfirm }) {
  const modal = document.getElementById("confirm-delete-modal");
  if (!modal) return;
  const titleEl = document.getElementById("confirm-delete-title");
  const msgEl = document.getElementById("confirm-delete-msg");
  const detailEl = document.getElementById("confirm-delete-detail");
  if (titleEl) titleEl.textContent = title || "Konfirmasi Hapus";
  if (msgEl) msgEl.textContent = message || "Apakah Anda yakin ingin menghapus item ini?";
  if (detailEl) {
    if (detailHtml) {
      detailEl.innerHTML = detailHtml;
      detailEl.classList.remove("hidden");
    } else {
      detailEl.innerHTML = "";
      detailEl.classList.add("hidden");
    }
  }
  pendingDeleteAction = onConfirm || null;
  modal.classList.remove("hidden");
}

function _btcRegimeBadgeClass(regime) {
  if (regime === "TRENDING_UP") return "badge-hit-tp";
  if (regime === "TRENDING_DOWN" || regime === "HIGH_VOLATILITY") return "badge-hit-sl";
  if (regime === "RANGING") return "badge-open";
  return "badge-neutral";
}

const BTC_ROUTER_FIT_META = {
  COCOK: { cls: "rec-on", label: "Sering dipilih" },
  SELEKTIF: { cls: "rec-mid", label: "Selektif" },
  JARANG: { cls: "rec-off", label: "Jarang" },
  NON_ROUTER: { cls: "rec-muted", label: "Router OFF" },
  NONAKTIF: { cls: "rec-muted", label: "Nonaktif" },
};

function renderBtcMarketMover(report) {
  latestBtcMoverReport = report || null;
  const pricePill = document.getElementById("btc-mover-price-pill");
  const regimePill = document.getElementById("btc-mover-regime-pill");
  const alignPill = document.getElementById("btc-mover-align-pill");
  const subtitleEl = document.getElementById("btc-mover-subtitle");
  const bodyEl = document.getElementById("btc-mover-body");
  if (!pricePill || !bodyEl) return;

  if (!report || !report.btc) {
    pricePill.textContent = "Belum discan";
    pricePill.className = "badge badge-neutral";
    regimePill?.classList.add("hidden");
    alignPill?.classList.add("hidden");
    bodyEl.innerHTML = `<div class="subtitle-sm">Klik <strong>Scan BTC_USDT</strong> untuk membaca kondisi BTC saat ini (Scalp, Harian/Intraday, Swing) dan melihat strategi mana yang kemungkinan dipilih Router AI.</div>`;
    return;
  }

  const btc = report.btc;
  const adv = report.advisor || {};
  const chg = Number(btc.change_24h_pct || 0);
  const chgStr = `${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%`;

  pricePill.textContent = `$${Number(btc.last_price || 0).toLocaleString("en-US")} (${chgStr})`;
  pricePill.className = `badge ${chg >= 0 ? "badge-hit-tp" : "badge-hit-sl"}`;

  if (regimePill) {
    regimePill.textContent = `${btc.overall_regime || "-"} • ${btc.overall_bias || "-"}`;
    regimePill.className = `badge ${_btcRegimeBadgeClass(btc.overall_regime)}`;
  }

  const strategies = Array.isArray(adv.strategies) ? adv.strategies : [];
  const routerCount = Array.isArray(adv.router_strategies) ? adv.router_strategies.length : 0;
  if (alignPill) {
    if (adv.uses_router === false) {
      alignPill.textContent = "Tanpa Routing";
      alignPill.className = "badge badge-neutral";
    } else {
      alignPill.textContent = `Router AI: ${routerCount} strategi`;
      alignPill.className = "badge badge-open";
    }
  }

  if (subtitleEl) {
    const scannedAt = btc.scanned_at ? formatJakartaDateTime(btc.scanned_at) : "-";
    subtitleEl.textContent = `Scan BTC terakhir: ${scannedAt} • Volatilitas: ${btc.volatility_state || "-"} • Funding: ${Number(btc.funding_rate_pct || 0).toFixed(4)}%`;
  }

  const stylesObj = btc.styles || {};
  const styleOrder = ["SCALP", "INTRADAY", "SWING"];
  const stylesHtml = styleOrder
    .map((key) => {
      const st = stylesObj[key];
      if (!st) return "";
      const htf = st.htf || {};
      const ltf = st.ltf || {};
      const tfLabel = htf.interval && ltf.interval ? `${htf.interval}/${ltf.interval}` : "-";
      return `
        <div class="btc-style-box">
          <div class="btc-style-top">
            <strong>${escapeHtml(st.label || key)}</strong>
            <span class="badge ${_btcRegimeBadgeClass(st.regime)}">${escapeHtml(st.regime || "-")}</span>
          </div>
          <div class="btc-style-metrics">
            <span>TF: <b>${escapeHtml(tfLabel)}</b></span>
            <span>Bias: <b>${escapeHtml(st.bias || "-")}</b></span>
            <span>ATR: <b>${ltf.atr_pct ?? "-"}%</b></span>
            <span>RSI: <b>${ltf.rsi14 ?? "-"}</b></span>
          </div>
          <div class="btc-style-summary">${escapeHtml(st.summary || "-")}</div>
        </div>`;
    })
    .join("");

  const stratChipsHtml = strategies
    .map((r) => {
      const meta = BTC_ROUTER_FIT_META[r.fit] || BTC_ROUTER_FIT_META.NONAKTIF;
      return `<span class="btc-strat-chip ${meta.cls}" title="${escapeHtml(r.note || "")}"><b>${escapeHtml(r.name)}</b> — ${meta.label}</span>`;
    })
    .join("");

  bodyEl.innerHTML = `
    <div class="btc-mover-styles-grid">${stylesHtml}</div>
    <div class="btc-advisor-grid">
      <div class="btc-advisor-box">
        <h4>Kondisi BTC</h4>
        <p>${escapeHtml(adv.headline || "-")}</p>
        <div class="subtitle-sm">Info saja (0 token AI). Setup yang melawan arah BTC HTF otomatis ditolak oleh Filter Searah BTC di validator.</div>
      </div>
      <div class="btc-advisor-box">
        <h4>Outlook Router AI${adv.mode_label ? ` — ${escapeHtml(adv.mode_label)}` : ""}</h4>
        <p>${escapeHtml(adv.conclusion || "-")}</p>
        <div class="btc-strat-chips">${stratChipsHtml}</div>
      </div>
    </div>`;
}

const BTC_DESK_REGIME_LABELS = {
  TREND_UP: "Tren naik",
  TREND_DOWN: "Tren turun",
  RANGE: "Range",
  SQUEEZE: "Squeeze",
  SHOCK: "Shock",
  SEPI: "Sepi",
  MIXED: "Mixed",
  UNKNOWN: "Belum cukup data",
};
const BTC_DESK_REGIME_BADGE = {
  TREND_UP: "badge-hit-tp",
  TREND_DOWN: "badge-hit-sl",
  SHOCK: "badge-inv-warn",
  SEPI: "badge-quiet",
};

// Chip regime BTC Desk (Regime Engine, tahap B1) di panel Market Mover; tautan ke /btc.
async function loadBtcDeskRegimePill() {
  const pill = document.getElementById("btc-desk-regime-pill");
  if (!pill) return;
  try {
    const res = await apiRequest("/api/btc/regime?hours=1");
    const latest = res && res.latest;
    if (!latest) {
      pill.classList.add("hidden");
      return;
    }
    const label = BTC_DESK_REGIME_LABELS[latest.regime] || latest.regime;
    pill.textContent = `BTC Desk: ${label}${res.fresh ? "" : " (basi)"}`;
    pill.className = `badge ${res.fresh ? BTC_DESK_REGIME_BADGE[latest.regime] || "badge-neutral" : "badge-muted"}`;
  } catch (_err) {
    pill.classList.add("hidden");
  }
}

async function loadBtcMarketMover() {
  loadBtcDeskRegimePill();
  try {
    const res = await apiRequest("/api/market-mover/btc");
    renderBtcMarketMover(res.has_data ? res.report : null);
  } catch (err) {
    // Keep panel usable even if initial fetch fails silently
  }
}

async function triggerBtcMarketMoverScan() {
  const btn = document.getElementById("btn-scan-btc-mover");
  const prevText = btn ? btn.textContent : "Scan BTC_USDT";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Scanning BTC...";
  }
  try {
    hideErrorBanner();
    await scanBtcMarketMover();
    setBtcMoverCollapsed(false, true);
    showToast("Scan BTC_USDT selesai — kondisi BTC & outlook Router AI diperbarui.");
  } catch (err) {
    showErrorBanner("Gagal Scan BTC_USDT", err.message);
    showToast(err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  }
}

// Menjalankan scan BTC lalu memperbarui panel halaman depan (dipakai tombol di halaman & popup Run Scan)
async function scanBtcMarketMover() {
  const res = await apiRequest("/api/market-mover/btc/scan", { method: "POST" });
  renderBtcMarketMover(res.report);
  return res.report;
}

// Mengisi bagian BTC di popup Konfirmasi Run Scan dari laporan terakhir
function renderConfirmBtcSection(activeStrats = []) {
  const metaEl = document.getElementById("confirm-scan-btc-meta");
  const headlineEl = document.getElementById("confirm-scan-btc-headline");
  const outlookTitleEl = document.getElementById("confirm-scan-outlook-title");
  const outlookEl = document.getElementById("confirm-scan-outlook-text");
  const stratsEl = document.getElementById("confirm-scan-strategies");

  const btc = latestBtcMoverReport && latestBtcMoverReport.btc ? latestBtcMoverReport.btc : null;
  const adv = (latestBtcMoverReport && latestBtcMoverReport.advisor) || {};

  if (metaEl) {
    metaEl.innerHTML = btc
      ? `<span class="subtitle-sm">Scan terakhir: ${escapeHtml(btc.scanned_at ? formatJakartaDateTime(btc.scanned_at) : "-")}</span>`
      : `<span class="subtitle-sm">Belum discan. Klik Scan BTC_USDT untuk membaca kondisi terbaru.</span>`;
  }
  if (headlineEl) headlineEl.textContent = btc ? adv.headline || "-" : "Belum ada data kondisi BTC.";
  if (outlookTitleEl) {
    outlookTitleEl.textContent = `Outlook Router AI${adv.mode_label ? ` — ${adv.mode_label}` : ""}`;
  }
  if (outlookEl) outlookEl.textContent = btc ? adv.conclusion || "-" : "Belum ada outlook Router AI.";

  // Strategi Aktif memakai outlook Router AI dari scan BTC; tanpa scan, tampilkan strategi aktif biasa
  if (stratsEl) {
    const outlookStrats = btc && Array.isArray(adv.strategies) ? adv.strategies : [];
    if (outlookStrats.length) {
      stratsEl.innerHTML = outlookStrats
        .map((r) => {
          const meta = BTC_ROUTER_FIT_META[r.fit] || BTC_ROUTER_FIT_META.NONAKTIF;
          return `<span class="btc-strat-chip ${meta.cls}" title="${escapeHtml(r.note || "")}"><b>${escapeHtml(r.name)}</b> — ${meta.label}</span>`;
        })
        .join("");
    } else {
      stratsEl.innerHTML = activeStrats.length
        ? activeStrats.map((s) => `<span class="badge badge-open">${escapeHtml(s.name)}</span>`).join("")
        : `<span class="badge badge-hit-sl">Tidak ada strategi aktif</span>`;
    }
  }
}

async function runConfirmBtcScan() {
  const btn = document.getElementById("btn-confirm-scan-btc");
  const prevText = btn ? btn.textContent : "Scan BTC_USDT";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Scanning BTC...";
  }
  try {
    const activeStrats = (state.strategies || []).filter((s) => s.is_active);
    await scanBtcMarketMover();
    renderConfirmBtcSection(activeStrats);
    showToast("Scan BTC_USDT selesai — popup & halaman utama diperbarui.");
  } catch (err) {
    showToast(err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  }
}

const BTC_MOVER_COLLAPSED_KEY = "mexc_btc_mover_collapsed";

function setBtcMoverCollapsed(collapsed, persist = true) {
  const body = document.getElementById("btc-mover-body");
  const toggleBtn = document.getElementById("btn-toggle-btc-mover");
  if (body) {
    body.classList.toggle("hidden", Boolean(collapsed));
  }
  if (toggleBtn) {
    toggleBtn.textContent = collapsed ? "Tampilkan" : "Sembunyikan";
    toggleBtn.setAttribute("aria-expanded", String(!collapsed));
  }
  if (persist) {
    localStorage.setItem(BTC_MOVER_COLLAPSED_KEY, collapsed ? "1" : "0");
  }
}

function wireAuthUI() {
  const form = document.getElementById("auth-login-form");
  const passToggle = document.getElementById("btn-toggle-auth-pass");
  const passInput = document.getElementById("auth-password");
  const logoutBtn = document.getElementById("btn-logout");

  if (passToggle && passInput && !passToggle.dataset.wired) {
    const EYE_OPEN_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg>`;
    const EYE_OFF_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line></svg>`;
    passToggle.dataset.wired = "1";
    passToggle.addEventListener("click", () => {
      const isHidden = passInput.type === "password";
      passInput.type = isHidden ? "text" : "password";
      passToggle.innerHTML = isHidden ? EYE_OFF_SVG : EYE_OPEN_SVG;
      const label = isHidden ? "Sembunyikan password" : "Tampilkan password";
      passToggle.setAttribute("aria-label", label);
      passToggle.title = label;
    });
  }

  if (form && !form.dataset.wired) {
    form.dataset.wired = "1";
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const userEl = document.getElementById("auth-username");
      const submitBtn = document.getElementById("btn-auth-submit");
      const errEl = document.getElementById("auth-login-error");
      const username = (userEl?.value || "").trim();
      const password = passInput?.value || "";
      if (!username || !password) return;

      if (errEl) errEl.classList.add("hidden");
      if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = "Memverifikasi...";
      }
      try {
        const res = await apiRequest("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({ username, password }),
        });
        setAuthSession(res.access_token, res.username);
        if (passInput) passInput.value = "";
        // Cookie sesi halaman sudah dipasang oleh respons login; kembali ke halaman asal bila ada.
        if (redirectToLoginNext()) return;
        hideLoginOverlay();
        showToast(`Berhasil login sebagai ${res.username}`);
        if (_authResolveWaiter) {
          const resolve = _authResolveWaiter;
          _authResolveWaiter = null;
          resolve(true);
        } else {
          await Promise.all([
    loadStrategies(),
    loadRunFilterOptions(),
    loadHealthAndStatus(),
    loadMexcAccountStatus(),
  ]);
  await Promise.all([
    loadAnalytics(),
    loadSetups(),
    loadBtcMarketMover(),
  ]);
          connectAppWebSocket();
          restartLiveChartTimer();
        }
      } catch (err) {
        showLoginOverlay(err.message || "Username atau password salah.");
      } finally {
        if (submitBtn) {
          submitBtn.disabled = false;
          submitBtn.textContent = "Masuk";
        }
      }
    });
  }

  if (logoutBtn && !logoutBtn.dataset.wired) {
    logoutBtn.dataset.wired = "1";
    logoutBtn.addEventListener("click", async () => {
      try {
        await apiRequest("/api/auth/logout", { method: "POST" });
      } catch (_err) {
        // ignore network errors during logout
      }
      disconnectAppWebSocket();
      clearAuthSession();
      if (state.liveChartTimer) {
        clearInterval(state.liveChartTimer);
        state.liveChartTimer = null;
      }
      showLoginOverlay("");
    });
  }
}

// Halaman lain (/spot, /automation, ...) mengarahkan tamu ke "/?next=<halaman>". Setelah login,
// kembalikan pengguna ke halaman itu. Hanya halaman aplikasi yang dikenal (bukan URL bebas).
const LOGIN_NEXT_ALLOWED = ["/automation", "/automation/guide", "/spot", "/live", "/flow", "/docs", "/redoc"];

function getLoginNextPath() {
  try {
    const next = new URLSearchParams(window.location.search).get("next") || "";
    return LOGIN_NEXT_ALLOWED.includes(next) ? next : "";
  } catch (_) {
    return "";
  }
}

function clearLoginNextParam() {
  try {
    const url = new URL(window.location.href);
    if (!url.searchParams.has("next")) return;
    url.searchParams.delete("next");
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  } catch (_) {}
}

async function syncPageSession() {
  // Pasang cookie sesi halaman dari token yang sudah ada (mis. login sebelum fitur penjaga halaman).
  try {
    await apiRequest("/api/auth/session", { method: "POST" });
    return true;
  } catch (_) {
    return false;
  }
}

function redirectToLoginNext() {
  const next = getLoginNextPath();
  clearLoginNextParam();
  if (!next) return false;
  window.location.replace(next);
  return true;
}

async function ensureAuthenticated() {
  const token = getAuthToken();
  if (token) {
    try {
      const me = await apiRequest("/api/auth/me");
      if (me && me.username) {
        setAuthSession(token, me.username);
        hideLoginOverlay();
        const synced = await syncPageSession();
        // Hanya pindah bila cookie berhasil dipasang, supaya tidak bolak-balik antar halaman.
        if (synced && redirectToLoginNext()) return new Promise(() => {});
        return true;
      }
    } catch (_err) {
      clearAuthSession();
    }
  }
  showLoginOverlay("");
  return new Promise((resolve) => {
    _authResolveWaiter = resolve;
  });
}

const GLOBAL_MARKET_SESSIONS = [
  {
    id: "sydney",
    name: "Sydney",
    exchange: "ASX",
    timeZone: "Australia/Sydney",
    openMin: 10 * 60,
    closeMin: 16 * 60,
  },
  {
    id: "tokyo",
    name: "Tokyo",
    exchange: "TSE",
    timeZone: "Asia/Tokyo",
    openMin: 9 * 60,
    closeMin: 15 * 60 + 30,
    breakStartMin: 11 * 60 + 30,
    breakEndMin: 12 * 60 + 30,
  },
  {
    id: "london",
    name: "London",
    exchange: "LSE",
    timeZone: "Europe/London",
    openMin: 8 * 60,
    closeMin: 16 * 60 + 30,
  },
  {
    id: "new_york",
    name: "New York",
    exchange: "NYSE",
    timeZone: "America/New_York",
    openMin: 9 * 60 + 30,
    closeMin: 16 * 60,
  },
];

let _marketSessionsTimer = null;

function getTimezoneParts(date, timeZone) {
  const fmt = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
  const map = {};
  for (const p of fmt.formatToParts(date)) {
    map[p.type] = p.value;
  }
  const hour = Number(map.hour) % 24;
  const minute = Number(map.minute);
  const second = Number(map.second);
  const asUtc = Date.UTC(
    Number(map.year),
    Number(map.month) - 1,
    Number(map.day),
    hour,
    minute,
    second
  );
  return {
    weekday: map.weekday,
    hour,
    minute,
    second,
    totalMin: hour * 60 + minute,
    offsetMin: Math.round((asUtc - date.getTime()) / 60000),
  };
}

function formatMinutesHHMM(totalMin) {
  const norm = ((totalMin % 1440) + 1440) % 1440;
  const h = String(Math.floor(norm / 60)).padStart(2, "0");
  const m = String(norm % 60).padStart(2, "0");
  return `${h}:${m}`;
}

function formatSessionCountdown(totalMinutes) {
  const mins = Math.max(1, Math.round(totalMinutes));
  const days = Math.floor(mins / 1440);
  const hours = Math.floor((mins % 1440) / 60);
  const remMins = mins % 60;
  if (days >= 1) {
    return hours > 0 ? `${days}h ${hours}j` : `${days} hari`;
  }
  if (hours >= 1) {
    return remMins > 0 ? `${hours}j ${remMins}m` : `${hours}j`;
  }
  return `${remMins}m`;
}

function evaluateMarketSession(session, now, wibOffsetMin) {
  const local = getTimezoneParts(now, session.timeZone);
  const deltaMin = wibOffsetMin - local.offsetMin;
  const wibRange = `${formatMinutesHHMM(session.openMin + deltaMin)}–${formatMinutesHHMM(
    session.closeMin + deltaMin
  )} WIB`;
  const localClock = `${String(local.hour).padStart(2, "0")}:${String(local.minute).padStart(2, "0")}`;

  const isWeekend = local.weekday === "Sat" || local.weekday === "Sun";
  let status = "closed"; // open | break | soon | closed
  let pillLabel = "TUTUP";
  let countdownText = "";

  if (isWeekend) {
    const daysToMon = local.weekday === "Sat" ? 2 : 1;
    const minsToOpen = daysToMon * 1440 - local.totalMin + session.openMin;
    countdownText = `Buka ${formatSessionCountdown(minsToOpen)}`;
  } else if (
    session.breakStartMin !== undefined &&
    local.totalMin >= session.breakStartMin &&
    local.totalMin < session.breakEndMin
  ) {
    status = "break";
    pillLabel = "ISTIRAHAT";
    countdownText = `Lanjut ${formatSessionCountdown(session.breakEndMin - local.totalMin)}`;
  } else if (local.totalMin >= session.openMin && local.totalMin < session.closeMin) {
    status = "open";
    pillLabel = "BUKA";
    countdownText = `Tutup ${formatSessionCountdown(session.closeMin - local.totalMin)}`;
  } else if (local.totalMin < session.openMin) {
    const diff = session.openMin - local.totalMin;
    if (diff <= 30) {
      status = "soon";
      pillLabel = "SEGERA";
    }
    countdownText = `Buka ${formatSessionCountdown(diff)}`;
  } else {
    const daysToNext = local.weekday === "Fri" ? 3 : 1;
    const minsToNext = daysToNext * 1440 - local.totalMin + session.openMin;
    countdownText = `Buka ${formatSessionCountdown(minsToNext)}`;
  }

  return {
    ...session,
    status,
    pillLabel,
    countdownText,
    wibRange,
    localClock,
    localWeekday: local.weekday,
  };
}

function renderMarketSessionsBar() {
  const clockEl = document.getElementById("market-wib-clock");
  const listEl = document.getElementById("market-sessions-list");
  const overlapEl = document.getElementById("market-overlap-badge");
  if (!clockEl || !listEl) return;

  const now = new Date();
  const wib = getTimezoneParts(now, JAKARTA_TZ);
  clockEl.textContent = `${String(wib.hour).padStart(2, "0")}:${String(wib.minute).padStart(
    2,
    "0"
  )}:${String(wib.second).padStart(2, "0")} WIB`;

  const evaluated = GLOBAL_MARKET_SESSIONS.map((s) => evaluateMarketSession(s, now, wib.offsetMin));

  if (overlapEl) {
    const byId = Object.fromEntries(evaluated.map((s) => [s.id, s]));
    if (byId.london?.status === "open" && byId.new_york?.status === "open") {
      overlapEl.textContent = "Overlap London–NY";
      overlapEl.title = "Bursa London & New York sedang buka bersamaan (volatilitas tertinggi)";
      overlapEl.classList.remove("hidden");
    } else if (byId.sydney?.status === "open" && byId.tokyo?.status === "open") {
      overlapEl.textContent = "Overlap Asia–Pasifik";
      overlapEl.title = "Bursa Sydney & Tokyo sedang buka bersamaan";
      overlapEl.classList.remove("hidden");
    } else {
      overlapEl.classList.add("hidden");
    }
  }

  listEl.innerHTML = evaluated
    .map((s) => {
      const cls =
        s.status === "open"
          ? "is-open"
          : s.status === "break"
            ? "is-break"
            : s.status === "soon"
              ? "is-soon"
              : "";
      const tip = `${s.name} (${s.exchange}) • Jam lokal: ${s.localWeekday} ${s.localClock} • Jadwal WIB: ${s.wibRange} • ${s.pillLabel} (${s.countdownText})`;
      return `
        <div class="market-session-item ${cls}" title="${escapeHtml(tip)}">
          <div class="market-session-main">
            <span class="market-session-dot" aria-hidden="true"></span>
            <div class="market-session-info">
              <span class="market-session-name">${escapeHtml(s.name)} <small>(${escapeHtml(s.exchange)})</small></span>
              <span class="market-session-hours">${escapeHtml(s.wibRange)}</span>
            </div>
          </div>
          <div class="market-session-status">
            <span class="market-session-pill">${escapeHtml(s.pillLabel)}</span>
            <span class="market-session-countdown">${escapeHtml(s.countdownText)}</span>
          </div>
        </div>
      `;
    })
    .join("");
}

function initMarketSessionsBar() {
  renderMarketSessionsBar();
  if (_marketSessionsTimer) clearInterval(_marketSessionsTimer);
  _marketSessionsTimer = setInterval(renderMarketSessionsBar, 1000);
}

// =========================================================================
// MEXC Futures Private Order UI (Phase 5)
// =========================================================================
let _mexcOrderTargetSetup = null;
let _mexcOrderLastPreview = null;
let _mexcPreviewDebounce = null;
let _mexcPreviewReqId = 0;
let _mexcLastPreviewKey = null;

async function loadUsdtIdrRate(force = false) {
  const now = Date.now();
  if (!force && state.usdtIdrRate && now - state.usdtIdrFetchedAt < 10 * 60 * 1000) {
    return state.usdtIdrRate;
  }
  try {
    const res = await apiRequest("/api/market/usdt-idr");
    const rate = Number(res?.rate);
    if (Number.isFinite(rate) && rate > 1000) {
      state.usdtIdrRate = rate;
      state.usdtIdrFetchedAt = now;
      refreshVisibleIdrEquivalents();
    }
  } catch (_err) {
    // Ignore silently if offline
  }
  return state.usdtIdrRate;
}

function fmtUsdtAmount(val, signed = false) {
  const num = Number(val);
  if (!Number.isFinite(num)) return "-";
  const sign = signed && num > 0 ? "+" : "";
  return `${sign}${num.toFixed(4)} USDT`;
}

function fmtIdrApprox(usdtVal, signed = false) {
  const rate = Number(state.usdtIdrRate);
  const num = Number(usdtVal);
  if (!Number.isFinite(rate) || rate <= 0 || !Number.isFinite(num)) return "";
  const idr = num * rate;
  const absFormatted = Math.abs(idr).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const sign = idr < 0 ? "-" : signed && idr > 0 ? "+" : "";
  return `\u2248 ${sign}${absFormatted} IDR`;
}

function refreshVisibleIdrEquivalents() {
  if (!state.usdtIdrRate) return;
  document.querySelectorAll("[data-usdt-idr]").forEach((el) => {
    const raw = Number(el.getAttribute("data-usdt-idr"));
    if (!Number.isFinite(raw)) return;
    const signed = el.getAttribute("data-usdt-idr-signed") === "1";
    el.textContent = fmtIdrApprox(raw, signed);
  });
}

function buildMexcPositionMetricsHtml(setup) {
  const ord = setup && setup.latest_order;
  if (!ord || !ord.status) return "";
  const st = String(ord.status).toUpperCase();
  if (!["FILLED", "PARTIAL", "CLOSED", "LIMIT_PENDING"].includes(st)) return "";

  const isOpen = st === "FILLED" || st === "PARTIAL";
  const openTypeLbl = String(ord.open_type || "ISOLATED").toUpperCase() === "CROSS" ? "Cross" : "Isolated";
  const marginVal = ord.live_margin_usdt !== null && ord.live_margin_usdt !== undefined
    ? Number(ord.live_margin_usdt)
    : Number(ord.margin_usdt);
  const hasMargin = Number.isFinite(marginVal) && marginVal > 0;
  const marginIdr = hasMargin ? fmtIdrApprox(marginVal, false) : "";

  let upnlRow = "";
  if (isOpen) {
    const upnl = ord.live_unrealized_pnl_usdt !== null && ord.live_unrealized_pnl_usdt !== undefined
      ? Number(ord.live_unrealized_pnl_usdt)
      : null;
    const roe = ord.live_unrealized_roe_pct !== null && ord.live_unrealized_roe_pct !== undefined
      ? Number(ord.live_unrealized_roe_pct)
      : (upnl !== null && hasMargin ? (upnl / marginVal) * 100 : null);
    const hasUpnl = upnl !== null && Number.isFinite(upnl);
    const upnlCls = !hasUpnl ? "subtitle-sm" : upnl >= 0 ? "text-green" : "text-red";
    const roeTxt = roe !== null && Number.isFinite(roe)
      ? ` <span class="mexc-pos-roe">${roe >= 0 ? "+" : ""}${roe.toFixed(2)}%</span>`
      : "";
    const upnlIdr = hasUpnl ? fmtIdrApprox(upnl, true) : "";
    upnlRow = `
      <div class="mexc-pos-row">
        <div class="mexc-pos-lbl">Unrealized PNL <span class="mexc-fair-tag" title="Dihitung berdasarkan Fair Price (F) MEXC">F</span></div>
        <div class="mexc-pos-val ${upnlCls}" data-live-mexc-upnl-setup="${setup.id}">${hasUpnl ? `${fmtUsdtAmount(upnl, true)}${roeTxt}` : "-"}</div>
        <div class="mexc-pos-idr ${upnlCls}" data-live-mexc-upnl-idr-setup="${setup.id}" ${hasUpnl ? `data-usdt-idr="${upnl}" data-usdt-idr-signed="1"` : ""}>${escapeHtml(upnlIdr)}</div>
      </div>`;
  }

  let rpnlRow = "";
  if (isOpen || st === "CLOSED") {
    const rpnl = ord.live_realized_pnl_usdt !== null && ord.live_realized_pnl_usdt !== undefined
      ? Number(ord.live_realized_pnl_usdt)
      : (ord.realized_pnl_usdt !== null && ord.realized_pnl_usdt !== undefined ? Number(ord.realized_pnl_usdt) : null);
    if (rpnl !== null && Number.isFinite(rpnl)) {
      const rpnlCls = rpnl >= 0 ? "text-green" : "text-red";
      const rpnlIdr = fmtIdrApprox(rpnl, true);
      rpnlRow = `
        <div class="mexc-pos-row">
          <div class="mexc-pos-lbl">Realized PNL</div>
          <div class="mexc-pos-val mexc-pos-realized ${rpnlCls}">${fmtUsdtAmount(rpnl, true)}</div>
          <div class="mexc-pos-idr ${rpnlCls}" data-usdt-idr="${rpnl}" data-usdt-idr-signed="1">${escapeHtml(rpnlIdr)}</div>
        </div>`;
    }
  }

  const marginRow = hasMargin
    ? `
      <div class="mexc-pos-row">
        <div class="mexc-pos-lbl">Margin <span class="mexc-pos-mode">(${openTypeLbl}${ord.leverage ? ` ${ord.leverage}x` : ""})</span></div>
        <div class="mexc-pos-val">${fmtUsdtAmount(marginVal, false)}</div>
        <div class="mexc-pos-idr" data-usdt-idr="${marginVal}" data-usdt-idr-signed="0">${escapeHtml(marginIdr)}</div>
      </div>`
    : "";

  if (!marginRow && !upnlRow && !rpnlRow) return "";
  return `<div class="mexc-pos-metrics" title="Info posisi live dari MEXC Futures">${marginRow}${upnlRow}${rpnlRow}</div>`;
}

async function loadMexcAccountStatus() {
  loadUsdtIdrRate().catch(() => {});
  const pill = document.getElementById("mexc-account-pill");
  const label = document.getElementById("mexc-account-label");
  try {
    const acc = await apiRequest("/api/mexc/account");
    state.mexcAccount = acc;
    if (!pill || !label) return;
    if (!acc || !acc.configured) {
      pill.classList.add("hidden");
      return;
    }
    pill.classList.remove("hidden", "is-live", "is-dryrun", "is-error");
    if (acc.connected) {
      const bal = Number(acc.usdt_available ?? 0).toFixed(2);
      const modeTag = acc.trading_enabled ? "LIVE" : "DRY-RUN";
      pill.classList.add(acc.trading_enabled ? "is-live" : "is-dryrun");
      label.textContent = `MEXC $${bal} • ${modeTag}`;
      pill.title =
        `MEXC Futures (${acc.api_key_masked}) | Equity: $${Number(acc.usdt_equity ?? 0).toFixed(2)} | ` +
        `Margin: $${Number(acc.usdt_position_margin ?? 0).toFixed(2)} | Posisi: ${acc.open_positions_count} | ` +
        `Caps: Risk $${acc.max_risk_usdt}, Margin $${acc.max_margin_usdt}, Lev ${acc.max_leverage}x`;
    } else {
      pill.classList.add("is-error");
      label.textContent = "MEXC Offline";
      pill.title = acc.error || "Gagal terhubung ke MEXC Private API";
    }
  } catch (err) {
    state.mexcAccount = null;
    if (pill) pill.classList.add("hidden");
  }
  syncSystemStatusSummary();
}

function mexcOrderBadge(order) {
  if (!order || !order.status) return "";
  const st = String(order.status).toUpperCase();
  if (st === "LIMIT_PENDING") {
    return `<div style="margin-top:4px;"><span class="badge badge-mexc-pending" title="Order ID: ${escapeHtml(order.mexc_order_id || "-")}">MEXC: LIMIT PENDING</span></div>`;
  }
  if (st === "FILLED" || st === "PARTIAL") {
    const origVol = Number(order.vol || 0);
    const remVol = order.remaining_vol !== null && order.remaining_vol !== undefined ? Number(order.remaining_vol) : origVol;
    const remPct = order.remaining_pct !== null && order.remaining_pct !== undefined
      ? Number(order.remaining_pct)
      : (origVol > 0 ? Math.round((remVol / origVol) * 1000) / 10 : 100);
    const isPartial = st === "PARTIAL" || (origVol > 0 && remVol < origVol - 1e-9);
    const lbl = isPartial
      ? `MEXC: PARTIAL (${remVol}/${origVol} • ${remPct}%)`
      : (order.order_type === "MARKET" ? "MEXC: MARKET FILLED" : "MEXC: FILLED");
    return `<div style="margin-top:4px;"><span class="badge badge-mexc-filled" title="Fill: ${fmtPrice(order.avg_fill_price || order.entry_price)} | Sisa MEXC: ${remVol}/${origVol} kontrak (${remPct}%) | ID: ${escapeHtml(order.mexc_order_id || "-")}">${escapeHtml(lbl)}</span></div>`;
  }
  if (st === "CLOSED") {
    const pnl = order.realized_pnl_usdt !== null && order.realized_pnl_usdt !== undefined
      ? ` (${Number(order.realized_pnl_usdt) >= 0 ? "+" : ""}${Number(order.realized_pnl_usdt).toFixed(2)}$)`
      : "";
    return `<div style="margin-top:4px;"><span class="badge badge-mexc-closed">MEXC: CLOSED${escapeHtml(pnl)}</span></div>`;
  }
  if (st === "FAILED") {
    return `<div style="margin-top:4px;"><span class="badge badge-mexc-failed" title="${escapeHtml(order.error_message || "")}">MEXC: FAILED</span></div>`;
  }
  return "";
}

function buildMexcRowActionBtn(setup) {
  const acc = state.mexcAccount;
  if (!acc || !acc.configured) return "";
  const ord = setup.latest_order;
  if (ord && ord.status === "LIMIT_PENDING") {
    if (!acc.trading_enabled) return "";
    return `<button type="button" class="btn btn-danger btn-sm" data-mexc-cancel="${setup.id}" title="Batalkan Limit Order pending di MEXC">Cancel MEXC</button>`;
  }
  if (ord && ["FILLED", "PARTIAL"].includes(ord.status)) {
    if (!acc.trading_enabled) return "";
    return `<button type="button" class="btn btn-danger btn-sm" data-mexc-close="${setup.id}" title="Tutup penuh (100% Market Close) sisa posisi aktif di MEXC">Close MEXC</button>`;
  }
  const hasActiveOrder = ord && ["LIMIT_PENDING", "FILLED", "PARTIAL"].includes(ord.status);
  if (hasActiveOrder) return "";
  if (!["OPEN", "ENTRY_HIT", "EXTENDED"].includes(setup.status)) return "";

  const label = setup.status === "ENTRY_HIT" ? "Market Order" : setup.status === "OPEN" ? "Limit Order" : "Order MEXC";
  const tip = acc.trading_enabled
    ? `Buka preview & kirim ${label} ke MEXC Futures`
    : `Preview sizing & slippage ${label} (mode DRY-RUN)`;
  return `<button type="button" class="btn btn-secondary btn-sm" data-mexc-order="${setup.id}" title="${escapeHtml(tip)}">${label}</button>`;
}

function renderSetupMexcOrderBox(setup) {
  const box = document.getElementById("d-mexc-order-box");
  if (!box) return;
  const acc = state.mexcAccount;
  const ord = setup ? setup.latest_order : null;
  const canShowAction = acc && acc.configured && ["OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN"].includes(setup.status);

  if (!ord && !canShowAction) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }

  let actionsHtml = "";
  if (ord && ord.status === "LIMIT_PENDING" && acc?.trading_enabled) {
    actionsHtml = `<button type="button" id="btn-detail-mexc-cancel" class="btn btn-danger btn-sm">Cancel Order MEXC</button>`;
  } else if (ord && ["FILLED", "PARTIAL"].includes(ord.status) && acc?.trading_enabled) {
    actionsHtml = `<button type="button" id="btn-detail-mexc-close" class="btn btn-danger btn-sm">Close Position MEXC</button>`;
  } else if (canShowAction && (!ord || !["LIMIT_PENDING", "FILLED", "PARTIAL"].includes(ord.status))) {
    const syncBtn = `<button type="button" id="btn-detail-mexc-sync" class="btn btn-secondary btn-sm" title="Tautkan posisi aktif atau Limit Order yang sudah Anda buka langsung di aplikasi/web MEXC">Tautkan dari MEXC</button>`;
    if (["OPEN", "ENTRY_HIT", "EXTENDED"].includes(setup.status)) {
      const lbl = setup.status === "ENTRY_HIT" ? "Market Order MEXC" : setup.status === "OPEN" ? "Limit Order MEXC" : "Order MEXC";
      actionsHtml = `${syncBtn}<button type="button" id="btn-detail-mexc-order" class="btn btn-primary btn-sm">${lbl}</button>`;
    } else {
      actionsHtml = syncBtn;
    }
  }

  let bodyHtml = "";
  if (ord) {
    const pnlVal = ord.realized_pnl_usdt !== null && ord.realized_pnl_usdt !== undefined ? Number(ord.realized_pnl_usdt) : null;
    const pnlCls = pnlVal === null ? "" : pnlVal >= 0 ? "text-green" : "text-red";
    const pnlTxt = pnlVal === null ? "-" : `${pnlVal >= 0 ? "+" : ""}$${pnlVal.toFixed(4)}`;
    const feeTxt = ord.fee_usdt !== null && ord.fee_usdt !== undefined ? `$${Number(ord.fee_usdt).toFixed(4)}` : "-";
    const rawAutoMode = String(ord.auto_tp50_mode || "").toUpperCase();
    const autoMode = ["SL_BEP_ONLY", "TP50_AND_BEP"].includes(rawAutoMode)
      ? rawAutoMode
      : (ord.auto_tp50_bep ? "TP50_AND_BEP" : "NONE");
    const autoTp50Badge =
      autoMode === "SL_BEP_ONLY"
        ? (ord.auto_tp50_executed_at
            ? `<span class="badge badge-tp50-done">AUTO SL&rarr;BEP DONE</span>`
            : `<span class="badge badge-bep" title="Auto SL->BEP tanpa Limit Partial TP">AUTO SL&rarr;BEP${ord.tp50_target_price ? ` @ ${fmtPrice(ord.tp50_target_price)}` : ""}</span>`)
        : autoMode === "TP50_AND_BEP"
          ? (ord.auto_tp50_executed_at
              ? `<span class="badge badge-tp50-done">AUTO TP50+BEP DONE</span>`
              : `<span class="badge badge-bep" title="${ord.tp50_order_id ? `Limit TP50 ID: ${escapeHtml(ord.tp50_order_id)}` : "Menunggu posisi terisi / target TP50"}">AUTO TP50+BEP${ord.tp50_target_price ? ` @ ${fmtPrice(ord.tp50_target_price)}` : ""}</span>`)
          : "";
    const origVol = Number(ord.vol || 0);
    const remVol = ord.remaining_vol !== null && ord.remaining_vol !== undefined ? Number(ord.remaining_vol) : origVol;
    const remPct = ord.remaining_pct !== null && ord.remaining_pct !== undefined
      ? Number(ord.remaining_pct)
      : (origVol > 0 ? Math.round((remVol / origVol) * 1000) / 10 : 100);
    const posRemLine = ["FILLED", "PARTIAL"].includes(String(ord.status || "").toUpperCase())
      ? `<div class="subtitle-sm">Sisa Posisi MEXC: <strong>${remVol} / ${origVol}</strong> kontrak (${remPct}%)</div>`
      : "";
    bodyHtml = `
      <div class="mexc-order-compare-grid">
        <div class="mexc-compare-item">
          <span class="label">Order MEXC</span>
          <strong>${escapeHtml(ord.order_type)} ${escapeHtml(ord.open_type)} ${ord.leverage}x</strong>
          <div class="subtitle-sm">Vol Awal: ${origVol} &bull; ID: ${escapeHtml(ord.mexc_order_id || "-")}</div>
          ${posRemLine}
          ${autoTp50Badge ? `<div style="margin-top:4px;">${autoTp50Badge}</div>` : ""}
        </div>
        <div class="mexc-compare-item">
          <span class="label">Entry AI vs Aktual (ME)</span>
          <strong>${ord.avg_fill_price ? fmtPrice(ord.avg_fill_price) : "Pending"}</strong>
          <div class="subtitle-sm">Rencana: ${fmtPrice(setup.entry_price)}</div>
        </div>
        <div class="mexc-compare-item">
          <span class="label">Close Aktual vs TP/SL</span>
          <strong>${ord.avg_close_price ? fmtPrice(ord.avg_close_price) : "-"}</strong>
          <div class="subtitle-sm">${ord.close_reason ? escapeHtml(ord.close_reason) : `TP ${fmtPrice(ord.take_profit)} / SL ${fmtPrice(ord.stop_loss)}`}</div>
        </div>
        <div class="mexc-compare-item">
          <span class="label">Margin (${escapeHtml(ord.open_type)})</span>
          <strong>${fmtUsdtAmount(ord.live_margin_usdt ?? ord.margin_usdt, false)}</strong>
          <div class="subtitle-sm" data-usdt-idr="${Number(ord.live_margin_usdt ?? ord.margin_usdt)}" data-usdt-idr-signed="0">${escapeHtml(fmtIdrApprox(ord.live_margin_usdt ?? ord.margin_usdt, false) || `Fee: ${feeTxt}`)}</div>
        </div>
        ${["FILLED", "PARTIAL"].includes(String(ord.status || "").toUpperCase()) ? (() => {
          const uVal = ord.live_unrealized_pnl_usdt !== null && ord.live_unrealized_pnl_usdt !== undefined ? Number(ord.live_unrealized_pnl_usdt) : null;
          const rPct = ord.live_unrealized_roe_pct !== null && ord.live_unrealized_roe_pct !== undefined ? Number(ord.live_unrealized_roe_pct) : null;
          const uCls = uVal === null ? "" : uVal >= 0 ? "text-green" : "text-red";
          const uRoe = rPct !== null ? ` (${rPct >= 0 ? "+" : ""}${rPct.toFixed(2)}%)` : "";
          const rpLive = ord.live_realized_pnl_usdt !== null && ord.live_realized_pnl_usdt !== undefined ? Number(ord.live_realized_pnl_usdt) : pnlVal;
          const rpCls = rpLive === null ? "" : rpLive >= 0 ? "text-green" : "text-red";
          const rpTxt = rpLive === null ? "-" : fmtUsdtAmount(rpLive, true);
          return `
        <div class="mexc-compare-item">
          <span class="label">Unrealized PNL <span class="mexc-fair-tag">F</span></span>
          <strong class="${uCls}" data-live-mexc-upnl-setup="${setup.id}">${uVal !== null ? `${fmtUsdtAmount(uVal, true)}${uRoe}` : "-"}</strong>
          <div class="subtitle-sm ${uCls}" data-live-mexc-upnl-idr-setup="${setup.id}" ${uVal !== null ? `data-usdt-idr="${uVal}" data-usdt-idr-signed="1"` : ""}>${escapeHtml(uVal !== null ? fmtIdrApprox(uVal, true) : "")}</div>
        </div>
        <div class="mexc-compare-item">
          <span class="label">Realized PNL</span>
          <strong class="${rpCls}">${rpTxt}</strong>
          <div class="subtitle-sm ${rpCls}" ${rpLive !== null ? `data-usdt-idr="${rpLive}" data-usdt-idr-signed="1"` : ""}>${escapeHtml(rpLive !== null ? fmtIdrApprox(rpLive, true) : `Fee: ${feeTxt}`)}</div>
        </div>`;
        })() : `
        <div class="mexc-compare-item">
          <span class="label">Realized PnL &amp; Fee</span>
          <strong class="${pnlCls}">${pnlTxt}</strong>
          <div class="subtitle-sm">Fee: ${feeTxt}${pnlVal !== null && state.usdtIdrRate ? ` &bull; ${escapeHtml(fmtIdrApprox(pnlVal, true))}` : ""}</div>
        </div>`}
      </div>
      ${ord.error_message ? `<div class="subtitle-sm text-red">Error: ${escapeHtml(ord.error_message)}</div>` : ""}
    `;
  } else {
    const modeInfo = acc?.trading_enabled
      ? `Siap eksekusi live (Saldo USDT: $${Number(acc.usdt_available ?? 0).toFixed(2)}).`
      : `Mode <b>DRY-RUN</b> (<code>MEXC_TRADING_ENABLED=false</code>): Anda tetap bisa cek simulasi sizing &amp; slippage.`;
    bodyHtml = `<div class="subtitle-sm">${modeInfo}</div>`;
  }

  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="mexc-order-box-header">
      <div><strong>Eksekusi MEXC Futures</strong> ${mexcOrderBadge(ord)}</div>
      <div class="setup-row-actions">${actionsHtml}</div>
    </div>
    ${bodyHtml}
  `;

  document.getElementById("btn-detail-mexc-order")?.addEventListener("click", () => openMexcOrderModal(setup));
  document.getElementById("btn-detail-mexc-cancel")?.addEventListener("click", () => cancelMexcOrder(setup));
  document.getElementById("btn-detail-mexc-close")?.addEventListener("click", () => closeMexcPosition(setup));
  document.getElementById("btn-detail-mexc-sync")?.addEventListener("click", () => syncMexcOrderForSetup(setup));
}

async function syncMexcOrderForSetup(setup) {
  if (!setup) return;
  const btn = document.getElementById("btn-detail-mexc-sync");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Menautkan...";
  }
  try {
    const res = await apiRequest(`/api/setups/${setup.id}/order/sync`, { method: "POST" });
    const info = res.status === "FILLED"
      ? `Posisi aktif ${setup.symbol} (${Number(res.vol)} kontrak @ ${fmtPrice(res.avg_fill_price || res.entry_price)}) berhasil ditautkan!`
      : `LIMIT Order ${setup.symbol} (${Number(res.vol)} kontrak @ ${fmtPrice(res.entry_price)}) berhasil ditautkan!`;
    showToast(info);
    await Promise.all([loadMexcAccountStatus(), loadSetups()]);
    const refreshed = state.setups.find((x) => x.id === setup.id);
    if (refreshed) selectSetup(refreshed);
  } catch (err) {
    showToast(err.message || "Gagal menautkan dari MEXC", true);
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Tautkan dari MEXC";
    }
  }
}

function openMexcOrderModal(setup) {
  _mexcOrderTargetSetup = setup;
  _mexcOrderLastPreview = null;
  _mexcLastPreviewKey = null;
  if (_mexcPreviewDebounce) {
    clearTimeout(_mexcPreviewDebounce);
    _mexcPreviewDebounce = null;
  }
  const modal = document.getElementById("mexc-order-modal");
  if (!modal) return;

  const titleEl = document.getElementById("mexc-order-title");
  const dirBadge = document.getElementById("mexc-order-dir-badge");
  const statusBadgeEl = document.getElementById("mexc-order-status-badge");
  const subEl = document.getElementById("mexc-order-subtitle");
  if (titleEl) titleEl.textContent = setup.symbol;
  if (dirBadge) {
    dirBadge.textContent = setup.decision;
    dirBadge.className = `badge ${setup.decision === "SHORT" ? "badge-short" : "badge-long"}`;
  }
  if (statusBadgeEl) {
    statusBadgeEl.textContent = setup.status;
    statusBadgeEl.className = `badge ${setup.status === "ENTRY_HIT" ? "badge-entry-hit" : "badge-open"}`;
  }
  if (subEl) {
    const effEntry = setup.manual_entry_price ?? setup.entry_price;
    subEl.innerHTML = `
      <span class="mexc-level-chip">Entry: <strong>${fmtPrice(effEntry)}</strong></span>
      <span class="mexc-level-chip text-red">SL: <strong>${fmtPrice(setup.stop_loss)}</strong></span>
      <span class="mexc-level-chip text-green">TP: <strong>${fmtPrice(setup.take_profit)}</strong></span>
    `;
  }

  const orderTypeSel = document.getElementById("mo-order-type");
  if (orderTypeSel) orderTypeSel.value = "AUTO";

  const confirmCb = document.getElementById("mo-confirm-cb");
  if (confirmCb) confirmCb.checked = false;
  const noneRadio = document.querySelector('input[name="mo-auto-mode"][value="NONE"]');
  if (noneRadio) noneRadio.checked = true;

  const acc = state.mexcAccount;
  const banner = document.getElementById("mexc-order-mode-banner");
  const confirmWrap = document.getElementById("mo-confirm-wrap");
  if (banner) {
    if (!acc || !acc.trading_enabled) {
      banner.classList.remove("hidden");
      banner.innerHTML =
        "<strong>Mode DRY-RUN aktif</strong> (<code>MEXC_TRADING_ENABLED=false</code> di <code>.env</code>). " +
        "Preview sizing &amp; slippage tetap berjalan, namun pengiriman order asli dinonaktifkan.";
    } else {
      banner.classList.add("hidden");
      banner.innerHTML = "";
    }
  }
  if (confirmWrap) {
    confirmWrap.classList.toggle("hidden", !(acc && acc.trading_enabled));
  }

  modal.classList.remove("hidden");
  updateMexcSubmitButtonState();
  refreshMexcOrderPreview(true);
}

function closeMexcOrderModal() {
  const modal = document.getElementById("mexc-order-modal");
  if (modal) modal.classList.add("hidden");
  if (_mexcPreviewDebounce) {
    clearTimeout(_mexcPreviewDebounce);
    _mexcPreviewDebounce = null;
  }
  _mexcPreviewReqId += 1;
  _mexcOrderTargetSetup = null;
  _mexcOrderLastPreview = null;
  _mexcLastPreviewKey = null;
}

function _syncMexcOrderModeUI(tradingEnabled) {
  const banner = document.getElementById("mexc-order-mode-banner");
  const confirmWrap = document.getElementById("mo-confirm-wrap");
  if (banner) {
    if (!tradingEnabled) {
      banner.classList.remove("hidden");
      banner.innerHTML =
        "<strong>Mode DRY-RUN aktif</strong> (<code>MEXC_TRADING_ENABLED=false</code> di <code>.env</code>). " +
        "Preview sizing &amp; slippage tetap berjalan, namun pengiriman order asli dinonaktifkan.";
    } else {
      banner.classList.add("hidden");
      banner.innerHTML = "";
    }
  }
  if (confirmWrap) {
    confirmWrap.classList.toggle("hidden", !tradingEnabled);
  }
}

function updateMexcSubmitButtonState() {
  const btn = document.getElementById("btn-mo-submit");
  const cb = document.getElementById("mo-confirm-cb");
  const hint = document.getElementById("mo-submit-hint");
  if (!btn) return;
  const p = _mexcOrderLastPreview;
  const tradingEnabled = Boolean(p ? p.trading_enabled : state.mexcAccount?.trading_enabled);
  _syncMexcOrderModeUI(tradingEnabled);

  const ok = Boolean(p && p.can_execute && p.trading_enabled && cb && cb.checked);
  btn.disabled = !ok;

  if (hint) {
    hint.className = "mexc-submit-hint";
    if (!p) {
      hint.textContent = "Menunggu hasil preview valid dari MEXC...";
    } else if (!p.trading_enabled) {
      hint.classList.add("is-blocked");
      hint.textContent = "Mode DRY-RUN aktif (MEXC_TRADING_ENABLED=false di .env). Restart server setelah mengubah ke true.";
    } else if (!p.can_execute) {
      hint.classList.add("is-blocked");
      hint.textContent = "Order ditahan oleh Guard/validasi di atas — perbaiki parameter atau ganti Tipe Order ke Limit.";
    } else if (!cb || !cb.checked) {
      hint.textContent = "Preview valid — centang kotak konfirmasi hijau di atas untuk mengaktifkan tombol kirim order.";
    } else {
      hint.classList.add("is-ready");
      hint.textContent = "Semua validasi lolos — siap dikirim ke MEXC Futures.";
    }
  }
}

function _buildMexcOrderPayload(confirmExecute = false) {
  return {
    sizing_mode: document.getElementById("mo-sizing-mode")?.value || "MARGIN_USDT",
    amount_usdt: Number(document.getElementById("mo-amount-usdt")?.value || 0),
    leverage: parseInt(document.getElementById("mo-leverage")?.value || "50", 10),
    open_type: document.getElementById("mo-open-type")?.value || "ISOLATED",
    order_type: document.getElementById("mo-order-type")?.value || "AUTO",
    max_slippage_pct: Number(document.getElementById("mo-max-slippage")?.value || 0.5),
    ...(confirmExecute
      ? (() => {
          const selectedAutoMode =
            document.querySelector('input[name="mo-auto-mode"]:checked')?.value || "NONE";
          return {
            confirm_execute: true,
            auto_tp50_mode: selectedAutoMode,
            auto_tp50_bep: selectedAutoMode !== "NONE",
          };
        })()
      : {}),
  };
}

async function refreshMexcOrderPreview(force = false) {
  if (!_mexcOrderTargetSetup) return;
  if (_mexcPreviewDebounce) {
    clearTimeout(_mexcPreviewDebounce);
    _mexcPreviewDebounce = null;
  }
  const box = document.getElementById("mexc-order-preview-box");
  const payload = _buildMexcOrderPayload(false);
  const payloadKey = `${_mexcOrderTargetSetup.id}:${JSON.stringify(payload)}`;
  if (!force && payloadKey === _mexcLastPreviewKey) {
    return;
  }
  if (!Number.isFinite(payload.amount_usdt) || payload.amount_usdt <= 0) {
    _mexcLastPreviewKey = null;
    if (box) box.innerHTML = `<div class="text-red">Nominal USDT harus lebih besar dari 0.</div>`;
    _mexcOrderLastPreview = null;
    updateMexcSubmitButtonState();
    return;
  }

  const reqId = ++_mexcPreviewReqId;
  _mexcLastPreviewKey = payloadKey;
  if (box) {
    box.classList.add("is-loading");
    if (!box.querySelector(".mexc-preview-grid")) {
      box.innerHTML = `<div class="subtitle-sm">Menghitung preview kontrak &amp; risiko dari MEXC...</div>`;
    }
  }
  try {
    const p = await apiRequest(`/api/setups/${_mexcOrderTargetSetup.id}/order/preview`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (reqId !== _mexcPreviewReqId || !_mexcOrderTargetSetup) return;
    _mexcOrderLastPreview = p;

    const isMarketBlocked = p.order_type === "MARKET" && !p.can_execute && (p.errors || []).some((e) => /Slippage|R:R/i.test(e));
    const quickLimitTip = isMarketBlocked
      ? `<div class="mexc-alert-tip">
           <span>Harga sudah menjauh dari Entry rencana. Ingin antre di harga Entry awal (<strong>${fmtPrice(p.planned_entry_price)}</strong>)?</span>
           <button type="button" id="btn-mo-switch-limit" class="btn btn-primary btn-sm">&#8634; Ganti ke Limit Order</button>
         </div>`
      : "";
    const quickSafeLevTip = p.liq_before_sl && p.suggested_safe_leverage
      ? `<div class="mexc-alert-tip">
           <span>Leverage terlalu tinggi sehingga kena likuidasi sebelum Stop Loss. Turunkan ke batas aman?</span>
           <button type="button" id="btn-mo-safe-lev" class="btn btn-primary btn-sm">&#8634; Turunkan ke ${p.suggested_safe_leverage}x</button>
         </div>`
      : "";

    const errHtml = p.errors?.length
      ? `<div class="mexc-alert-box is-error">
           <ul class="mexc-alert-list">${p.errors.map((e) => `<li>${escapeHtml(e)}</li>`).join("")}</ul>
           ${quickLimitTip}
           ${quickSafeLevTip}
         </div>`
      : "";
    const warnHtml = p.warnings?.length
      ? `<div class="mexc-alert-box is-warn"><ul class="mexc-alert-list">${p.warnings.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul></div>`
      : "";

    const statusPill = p.can_execute
      ? `<span class="badge badge-mexc-filled">SIAP EKSEKUSI</span>`
      : `<span class="badge badge-mexc-failed">TERBLOKIR GUARD</span>`;
    const typePill = p.order_type === "LIMIT"
      ? `<span class="badge badge-open">LIMIT</span>`
      : `<span class="badge badge-mexc-pending">MARKET</span>`;

    const liqText = p.estimated_liq_price !== null && p.estimated_liq_price !== undefined
      ? fmtPrice(p.estimated_liq_price)
      : (p.open_type === "CROSS" ? "Cross (Saldo)" : "-");
    const liqCls = p.liq_before_sl ? "text-red" : "text-amber";

    if (box) {
      box.innerHTML = `
        <div class="mexc-preview-head">
          <div class="mexc-preview-head-left">
            ${typePill}
            <span class="badge badge-neutral">${escapeHtml(p.open_type)} ${p.leverage}x</span>
            <span class="badge badge-neutral">${Number(p.vol)} kontrak (${Number(p.qty_coin)} koin)</span>
          </div>
          ${statusPill}
        </div>
        <div class="mexc-preview-grid">
          <div class="mexc-preview-card"><span>Harga Eksekusi</span><strong>${fmtPrice(p.exec_entry_price)}</strong></div>
          <div class="mexc-preview-card"><span>Harga Live MEXC</span><strong>${fmtPrice(p.last_price)} (${Number(p.slippage_pct).toFixed(2)}%)</strong></div>
          <div class="mexc-preview-card"><span>Stop Loss / TP</span><strong>${fmtPrice(p.stop_loss)} / ${fmtPrice(p.take_profit)}</strong></div>
          <div class="mexc-preview-card"><span>Est. Liq Price</span><strong class="${liqCls}">${liqText}</strong></div>
          <div class="mexc-preview-card"><span>Notional / Margin</span><strong>$${Number(p.notional_usdt).toFixed(2)} / $${Number(p.estimated_margin_usdt).toFixed(2)}</strong></div>
          <div class="mexc-preview-card"><span>Saldo USDT</span><strong>${p.available_balance_usdt !== null && p.available_balance_usdt !== undefined ? `$${Number(p.available_balance_usdt).toFixed(2)}` : "-"}</strong></div>
          <div class="mexc-preview-card"><span>Potensi Rugi SL</span><strong class="text-red">-$${Number(p.estimated_loss_usdt).toFixed(2)}</strong></div>
          <div class="mexc-preview-card"><span>Potensi Profit TP</span><strong class="text-green">+$${Number(p.estimated_profit_usdt).toFixed(2)}</strong></div>
          <div class="mexc-preview-card"><span>Est. Fee</span><strong>$${Number(p.estimated_fee_usdt).toFixed(3)}</strong></div>
          <div class="mexc-preview-card"><span>R:R Aktual</span><strong>${Number(p.effective_rr).toFixed(2)}R</strong></div>
        </div>
        ${errHtml}
        ${warnHtml}
      `;
      const switchLimitBtn = document.getElementById("btn-mo-switch-limit");
      if (switchLimitBtn) {
        switchLimitBtn.addEventListener("mousedown", (e) => e.preventDefault());
        switchLimitBtn.addEventListener("click", () => {
          const sel = document.getElementById("mo-order-type");
          if (sel) {
            sel.value = "LIMIT";
            refreshMexcOrderPreview(true);
          }
        });
      }
      const safeLevBtn = document.getElementById("btn-mo-safe-lev");
      if (safeLevBtn) {
        safeLevBtn.addEventListener("mousedown", (e) => e.preventDefault());
        safeLevBtn.addEventListener("click", () => {
          const levInput = document.getElementById("mo-leverage");
          if (levInput && p.suggested_safe_leverage) {
            levInput.value = String(p.suggested_safe_leverage);
            refreshMexcOrderPreview(true);
          }
        });
      }
    }

    const pctLblEl = document.getElementById("mo-auto-pct-label");
    const tp50Info = document.getElementById("mo-auto-tp50-info");
    const tp50Radio = document.getElementById("mo-radio-tp50-bep");
    const tp50Wrap = document.getElementById("mo-radio-tp50-bep-wrap");
    if (p) {
      const pct = TP50_TARGET_PCT;
      const tp50Px = p.exec_entry_price + (p.take_profit - p.exec_entry_price) * (pct / 100);
      const riskDist = Math.abs(Number(p.exec_entry_price) - Number(p.stop_loss));
      const fullRr = riskDist > 0 ? Math.abs(Number(p.take_profit) - Number(p.exec_entry_price)) / riskDist : null;
      const fmtR = (v) => `${v >= 0 ? "+" : ""}${v.toLocaleString("id-ID", { maximumFractionDigits: 2 })}R`;
      const rrHint = fullRr
        ? `<br>Partial di <strong>${fmtR(fullRr * pct / 100)}</strong> &bull; kena TP: <strong>${fmtR(0.5 * fullRr * pct / 100 + 0.5 * fullRr)}</strong> (tanpa partial ${fmtR(fullRr)}) &bull; berbalik setelah partial: <strong>${fmtR(0.5 * fullRr * pct / 100)}</strong> (tanpa partial &minus;1R)`
        : "";
      const halfVol = Math.floor(Number(p.vol || 0) / 2);
      const canSplit = halfVol >= Number(p.min_vol || 1) && halfVol < Number(p.vol || 0);
      if (pctLblEl) pctLblEl.textContent = `(Partial di ${pct}% menuju TP)`;
      if (tp50Info) {
        if (canSplit) {
          if (tp50Radio) tp50Radio.disabled = false;
          if (tp50Wrap) tp50Wrap.classList.remove("is-disabled");
          tp50Info.innerHTML =
            `Target ${pct}% menuju TP: <strong>${fmtPrice(tp50Px)}</strong> &bull; Pasang Limit Close <strong>${halfVol} kontrak</strong> (50%) di MEXC + geser SL sisa 50% ke BEP (+0.1% fee).${rrHint}`;
        } else {
          if (tp50Radio) {
            if (tp50Radio.checked) {
              const noneRadio = document.querySelector('input[name="mo-auto-mode"][value="NONE"]');
              if (noneRadio) noneRadio.checked = true;
            }
            tp50Radio.disabled = true;
          }
          if (tp50Wrap) tp50Wrap.classList.add("is-disabled");
          tp50Info.innerHTML =
            `Tidak tersedia karena ukuran hanya <strong>${Number(p.vol || 0)} kontrak</strong> (minimal 2 kontrak). Order dikirim dengan SL &amp; TP awal saja.`;
        }
      }
    }
  } catch (err) {
    if (reqId !== _mexcPreviewReqId) return;
    _mexcLastPreviewKey = null;
    _mexcOrderLastPreview = null;
    if (box) box.innerHTML = `<div class="text-red">Gagal memuat preview: ${escapeHtml(err.message)}</div>`;
  } finally {
    if (reqId === _mexcPreviewReqId && box) box.classList.remove("is-loading");
  }
  if (reqId === _mexcPreviewReqId) {
    updateMexcSubmitButtonState();
  }
}

async function submitMexcOrder() {
  if (!_mexcOrderTargetSetup || !_mexcOrderLastPreview?.can_execute) return;
  const btn = document.getElementById("btn-mo-submit");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Mengirim ke MEXC...";
  }
  try {
    const payload = _buildMexcOrderPayload(true);
    const res = await apiRequest(`/api/setups/${_mexcOrderTargetSetup.id}/order`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    showToast(`Order MEXC ${res.order_type} ${res.symbol} berhasil (${res.status})!`);
    closeMexcOrderModal();
    await Promise.all([loadMexcAccountStatus(), loadSetups(), loadAnalytics()]);
    const refreshed = state.setups.find((x) => x.id === res.setup_id);
    if (refreshed) selectSetup(refreshed);
  } catch (err) {
    showToast(`Gagal kirim order MEXC: ${err.message}`, true);
  } finally {
    if (btn) btn.textContent = "Konfirmasi & Kirim Order";
    updateMexcSubmitButtonState();
  }
}

let _mexcCancelTargetSetup = null;
let _mexcConfirmAction = "cancel"; // "cancel" | "close"

function cancelMexcOrder(setup) {
  if (!setup) return;
  _mexcCancelTargetSetup = setup;
  _mexcConfirmAction = "cancel";
  const modal = document.getElementById("confirm-cancel-mexc-modal");
  const msgEl = document.getElementById("confirm-cancel-mexc-msg");
  const detailEl = document.getElementById("confirm-cancel-mexc-detail");
  const okBtn = document.getElementById("btn-confirm-cancel-mexc-ok");
  const ord = setup.latest_order;

  if (msgEl) {
    msgEl.innerHTML = `Batalkan <strong>LIMIT Order MEXC</strong> untuk <strong>${escapeHtml(setup.symbol)} (${escapeHtml(setup.decision)})</strong>?`;
  }
  if (detailEl) {
    detailEl.textContent = ord
      ? `Entry: ${fmtPrice(ord.entry_price)} • Vol: ${Number(ord.vol)} kontrak • ${ord.open_type} ${ord.leverage}x • Order ID: ${ord.mexc_order_id || "-"}`
      : `Setup #${setup.id}`;
  }
  if (okBtn) {
    okBtn.disabled = false;
    okBtn.textContent = "Ya, Batalkan Order";
  }
  if (modal) modal.classList.remove("hidden");
}

function closeMexcPosition(setup) {
  if (!setup) return;
  _mexcCancelTargetSetup = setup;
  _mexcConfirmAction = "close";
  const modal = document.getElementById("confirm-cancel-mexc-modal");
  const msgEl = document.getElementById("confirm-cancel-mexc-msg");
  const detailEl = document.getElementById("confirm-cancel-mexc-detail");
  const okBtn = document.getElementById("btn-confirm-cancel-mexc-ok");
  const ord = setup.latest_order;
  const origVol = ord ? Number(ord.vol || 0) : 0;
  const remVol = ord && ord.remaining_vol !== null && ord.remaining_vol !== undefined ? Number(ord.remaining_vol) : origVol;
  const remPct = ord && ord.remaining_pct !== null && ord.remaining_pct !== undefined ? Number(ord.remaining_pct) : 100;

  if (msgEl) {
    msgEl.innerHTML = `Tutup penuh (<strong>100% Market Close</strong>) posisi MEXC untuk <strong>${escapeHtml(setup.symbol)} (${escapeHtml(setup.decision)})</strong>?`;
  }
  if (detailEl) {
    detailEl.textContent = ord
      ? `Sisa Posisi MEXC: ${remVol} / ${origVol} kontrak (${remPct}%) • Entry: ${fmtPrice(ord.avg_fill_price || ord.entry_price)} • ${ord.open_type} ${ord.leverage}x — Status akan otomatis menjadi BEP / Manual TP / Manual CL.`
      : `Setup #${setup.id}`;
  }
  if (okBtn) {
    okBtn.disabled = false;
    okBtn.textContent = "Ya, Close Position";
  }
  if (modal) modal.classList.remove("hidden");
}

function closeConfirmCancelMexcModal() {
  const modal = document.getElementById("confirm-cancel-mexc-modal");
  if (modal) modal.classList.add("hidden");
  _mexcCancelTargetSetup = null;
  _mexcConfirmAction = "cancel";
}

async function executeCancelMexcOrder() {
  const setup = _mexcCancelTargetSetup;
  if (!setup) return;
  const isClose = _mexcConfirmAction === "close";
  const okBtn = document.getElementById("btn-confirm-cancel-mexc-ok");
  if (okBtn) {
    okBtn.disabled = true;
    okBtn.textContent = isClose ? "Menutup Posisi..." : "Membatalkan...";
  }
  try {
    if (isClose) {
      const closed = await apiRequest(`/api/setups/${setup.id}/order/close`, { method: "POST" });
      const pnlVal = closed?.realized_pnl_usdt !== null && closed?.realized_pnl_usdt !== undefined
        ? ` (PnL: ${Number(closed.realized_pnl_usdt) >= 0 ? "+" : ""}$${Number(closed.realized_pnl_usdt).toFixed(4)})`
        : "";
      showToast(`Posisi MEXC ${setup.symbol} berhasil ditutup penuh${pnlVal}.`);
    } else {
      await apiRequest(`/api/setups/${setup.id}/order/cancel`, { method: "POST" });
      showToast(`Order MEXC ${setup.symbol} berhasil dibatalkan.`);
    }
    closeConfirmCancelMexcModal();
    await Promise.all([loadMexcAccountStatus(), loadSetups(), loadAnalytics()]);
    const refreshed = state.setups.find((x) => x.id === setup.id);
    if (refreshed) selectSetup(refreshed);
  } catch (err) {
    showToast(`Gagal ${isClose ? "menutup posisi" : "membatalkan order"} MEXC: ${err.message}`, true);
    if (okBtn) {
      okBtn.disabled = false;
      okBtn.textContent = isClose ? "Ya, Close Position" : "Ya, Batalkan Order";
    }
  }
}

function wireMexcOrderUI() {
  document.getElementById("btn-close-mexc-order")?.addEventListener("click", closeMexcOrderModal);
  document.getElementById("btn-mo-cancel")?.addEventListener("click", closeMexcOrderModal);
  document.getElementById("btn-mo-refresh-preview")?.addEventListener("click", () => refreshMexcOrderPreview(true));
  document.getElementById("btn-mo-submit")?.addEventListener("click", submitMexcOrder);
  document.getElementById("mo-confirm-cb")?.addEventListener("change", updateMexcSubmitButtonState);
  document.getElementById("mo-confirm-cb")?.addEventListener("click", updateMexcSubmitButtonState);

  const sizingSel = document.getElementById("mo-sizing-mode");
  sizingSel?.addEventListener("change", () => {
    const lbl = document.getElementById("mo-amount-label");
    if (lbl) {
      lbl.textContent = sizingSel.value === "MARGIN_USDT" ? "Margin (USDT)" : "Risk per Trade (USDT)";
    }
  });

  ["mo-sizing-mode", "mo-amount-usdt", "mo-leverage", "mo-open-type", "mo-order-type", "mo-max-slippage"].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    const isSelect = el.tagName === "SELECT";
    if (!isSelect) {
      el.addEventListener("input", () => {
        if (_mexcPreviewDebounce) clearTimeout(_mexcPreviewDebounce);
        _mexcPreviewDebounce = setTimeout(() => {
          _mexcPreviewDebounce = null;
          refreshMexcOrderPreview(false);
        }, 350);
      });
    }
    el.addEventListener("change", () => {
      if (_mexcPreviewDebounce) {
        clearTimeout(_mexcPreviewDebounce);
        _mexcPreviewDebounce = null;
      }
      refreshMexcOrderPreview(false);
    });
  });

  document.getElementById("btn-close-confirm-cancel-mexc")?.addEventListener("click", closeConfirmCancelMexcModal);
  document.getElementById("btn-cancel-confirm-cancel-mexc")?.addEventListener("click", closeConfirmCancelMexcModal);
  document.getElementById("btn-confirm-cancel-mexc-ok")?.addEventListener("click", executeCancelMexcOrder);
  document.getElementById("confirm-cancel-mexc-modal")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "confirm-cancel-mexc-modal") closeConfirmCancelMexcModal();
  });
}

async function bootstrap() {
  wireAuthUI();
  document.getElementById("btn-auth-theme")?.addEventListener("click", () => {
    setTheme(isDarkTheme() ? "light" : "dark");
  });
  renderThemeToggleButton();
  renderSoundToggleButton();
  initMarketSessionsBar();
  initSoundUnlock();
  const savedBtcCollapsed = localStorage.getItem(BTC_MOVER_COLLAPSED_KEY) === "1";
  setBtcMoverCollapsed(savedBtcCollapsed, false);
  const savedLiveMs = localStorage.getItem("mexc_live_chart_ms");
  if (savedLiveMs !== null) {
    const sel = document.getElementById("live-chart-interval");
    if (Array.from(sel.options).some((o) => o.value === savedLiveMs)) {
      sel.value = savedLiveMs;
    }
  }
  wireEvents();
  wireMexcOrderUI();
  wireTopbarDropdown();
  dashRangePicker.wire();
  setupsRangePicker.wire();
  runsRangePicker.wire();
  dashRangePicker.applyPreset("this_month", false);
  setupsRangePicker.applyPreset("today", false);
  runsRangePicker.applyPreset("this_month", false);
  const hashView = (window.location.hash || "").replace(/^#/, "");
  const initialView = MAIN_VIEWS.includes(hashView) ? hashView : "scanner";
  switchMainView(initialView, false);

  await ensureAuthenticated();

  await Promise.all([
    loadStrategies(),
    loadRunFilterOptions(),
    loadHealthAndStatus(),
    loadMexcAccountStatus(),
  ]);
  await Promise.all([
    loadAnalytics(),
    loadSetups(),
    loadBtcMarketMover(),
  ]);
  updateTopbarOverflow();
  if (initialView === "dashboard" && state.strategyChart) {
    state.strategyChart.resize();
  }
  setInterval(() => {
    if (!getAuthToken()) return;
    loadHealthAndStatus();
    loadMexcAccountStatus();
    loadAnalytics();
    loadSetups();
  }, 30000);
  connectAppWebSocket();
  restartLiveChartTimer();
}

bootstrap().catch((err) => {
  showErrorBanner("Gagal Memuat Dashboard", err.message);
  showToast(err.message, true);
});


// --- Smart Prune Riwayat Scan Modal ---
function wirePruneRunsModal() {
  const openBtn = document.getElementById("btn-open-prune-runs");
  const modal = document.getElementById("prune-runs-modal");
  const closeBtn = document.getElementById("btn-close-prune-runs");
  const cancelBtn = document.getElementById("btn-cancel-prune-runs");
  const confirmBtn = document.getElementById("btn-confirm-prune-runs");
  const dateInput = document.getElementById("prune-before-date");
  const onlyEmptyCb = document.getElementById("prune-only-empty");
  const previewEl = document.getElementById("prune-preview-info");
  if (!openBtn || !modal || openBtn.dataset.bound) return;
  openBtn.dataset.bound = "1";

  const getDefaultBeforeDate = () => {
    const d = new Date();
    d.setDate(d.getDate() - 7);
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd}`;
  };

  let isDeleting = false;
  let lastPreview = null;

  const setBusy = (busy, labelText = "") => {
    isDeleting = busy;
    if (dateInput) dateInput.disabled = busy;
    if (onlyEmptyCb) onlyEmptyCb.disabled = busy;
    if (closeBtn) closeBtn.disabled = busy;
    if (cancelBtn) cancelBtn.disabled = busy;
    if (confirmBtn) {
      confirmBtn.disabled = busy || !(lastPreview && lastPreview.runs_matched > 0);
      if (busy) {
        confirmBtn.innerHTML = `<span class="table-spinner" style="width:13px;height:13px;border-width:2px;display:inline-block;vertical-align:-2px;margin-right:6px;"></span>Menghapus...`;
      }
    }
    if (busy && previewEl) {
      previewEl.innerHTML =
        `<span style="display:inline-flex;align-items:center;gap:8px;">` +
        `<span class="table-spinner" style="width:14px;height:14px;border-width:2px;display:inline-block;flex-shrink:0;"></span>` +
        `<span>${escapeHtml(labelText || "Sedang menghapus riwayat scan... Mohon tunggu, jangan tutup modal.")}</span>` +
        `</span>`;
    }
  };

  const refreshPreview = async () => {
    if (isDeleting) return;
    const beforeDate = dateInput?.value || "";
    const onlyEmpty = onlyEmptyCb?.checked ?? true;
    lastPreview = null;
    if (!beforeDate) {
      if (previewEl) previewEl.textContent = "Pilih tanggal batas terlebih dahulu.";
      if (confirmBtn) confirmBtn.disabled = true;
      return;
    }
    if (previewEl) {
      previewEl.innerHTML =
        `<span style="display:inline-flex;align-items:center;gap:8px;">` +
        `<span class="table-spinner" style="width:14px;height:14px;border-width:2px;display:inline-block;flex-shrink:0;"></span>` +
        `<span>Menghitung jumlah riwayat scan yang cocok...</span>` +
        `</span>`;
    }
    if (confirmBtn) confirmBtn.disabled = true;
    try {
      const res = await apiRequest("/api/scanner/runs/prune", {
        method: "POST",
        body: JSON.stringify({
          before_date: beforeDate,
          tz_offset: new Date().getTimezoneOffset(),
          only_empty: onlyEmpty,
          dry_run: true,
        }),
      });
      lastPreview = res;
      if (previewEl) previewEl.textContent = res.message || "-";
      if (confirmBtn) {
        confirmBtn.disabled = !(res.runs_matched > 0);
        confirmBtn.textContent = res.runs_matched > 0
          ? `Hapus ${res.runs_matched} Scan Run`
          : "Tidak Ada yang Dihapus";
      }
    } catch (err) {
      if (previewEl) previewEl.textContent = `Gagal preview: ${err.message}`;
      if (confirmBtn) confirmBtn.disabled = true;
    }
  };

  const closeModal = () => {
    if (isDeleting) return;
    modal.classList.add("hidden");
  };

  openBtn.addEventListener("click", () => {
    if (dateInput && !dateInput.value) dateInput.value = getDefaultBeforeDate();
    if (onlyEmptyCb) onlyEmptyCb.checked = true;
    modal.classList.remove("hidden");
    refreshPreview();
  });
  closeBtn?.addEventListener("click", closeModal);
  cancelBtn?.addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });
  dateInput?.addEventListener("change", refreshPreview);
  onlyEmptyCb?.addEventListener("change", refreshPreview);

  confirmBtn?.addEventListener("click", async () => {
    if (isDeleting) return;
    const beforeDate = dateInput?.value || "";
    const onlyEmpty = onlyEmptyCb?.checked ?? true;
    if (!beforeDate) return;
    const targetTxt = lastPreview
      ? `Sedang menghapus ${lastPreview.runs_matched} Scan Run & ${lastPreview.evaluations_matched} baris evaluasi... Mohon tunggu.`
      : "Sedang menghapus riwayat scan... Mohon tunggu.";
    setBusy(true, targetTxt);
    try {
      const res = await apiRequest("/api/scanner/runs/prune", {
        method: "POST",
        body: JSON.stringify({
          before_date: beforeDate,
          tz_offset: new Date().getTimezoneOffset(),
          only_empty: onlyEmpty,
          dry_run: false,
        }),
      });
      setBusy(false);
      showToast(res.message || "Riwayat scan berhasil dibersihkan.");
      closeModal();
      state.runsPage = 1;
      await Promise.all([loadScanRuns(), loadHealthAndStatus()]);
    } catch (err) {
      setBusy(false);
      showToast(`Gagal membersihkan riwayat: ${err.message}`, true);
      refreshPreview();
    }
  });
}
