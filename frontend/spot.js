/* Spot Portfolio & DCA Tracker (Indodax IDR) — Protected by App Bearer JWT */

const AUTH_TOKEN_KEY = "mexc_auth_token";
const THEME_STORAGE_KEY = "mexc_dash_theme";
const SPOT_TF_STORAGE_KEY = "spot_chart_tf";
const SPOT_STYLE_STORAGE_KEY = "spot_chart_style";
const VALID_SPOT_TFS = new Set(["1", "15", "30", "60", "240", "1D", "3D", "1W"]);

const savedTf = localStorage.getItem(SPOT_TF_STORAGE_KEY);
const savedStyle = localStorage.getItem(SPOT_STYLE_STORAGE_KEY);
const spotState = {
  user: null,
  pairs: [],
  summary: null,
  transactions: [],
  txPage: 1,
  txPageSize: 10,
  selectedSymbol: "BTCIDR",
  quoteMode: "IDR",
  resolution: savedTf && VALID_SPOT_TFS.has(savedTf) ? savedTf : "1D",
  chartStyle: savedStyle === "line" ? "line" : "candle",
  chart: null,
  candleSeries: null,
  avgBuyLine: null,
  simAvgLine: null,
  chartData: null,
  chartLoadSeq: 0,
  chartAbortController: null,
  markerTxByTime: new Map(),
  ringPoints: [],
  renderedRings: [],
  hoveredCandleTime: null,
  pinnedCandleTime: null,
  ringRafPending: false,
  resizeObserver: null,
};

const SPOT_RING_HIT_RADIUS_PX = 24;

function getAuthToken() {
  return localStorage.getItem(AUTH_TOKEN_KEY) || "";
}

function showSpotToast(msg, isError = false) {
  const el = document.getElementById("spot-toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle("error", Boolean(isError));
  el.classList.add("show");
  clearTimeout(showSpotToast._t);
  showSpotToast._t = setTimeout(() => el.classList.remove("show"), 3200);
}

async function spotApi(path, opts = {}) {
  const token = getAuthToken();
  const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
  if (token) headers.Authorization = `Bearer ${token}`;
  if (opts.body && !(opts.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, Object.assign({}, opts, { headers }));
  if (resp.status === 401) {
    showAuthGate();
    throw new Error("Sesi login berakhir. Silakan login kembali.");
  }
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch (_e) {
    data = text;
  }
  if (!resp.ok) {
    const detail = (data && typeof data === "object" && data.detail) || `HTTP ${resp.status}`;
    throw new Error(String(detail));
  }
  return data;
}

function showAuthGate() {
  // Belum login / sesi habis: kembali ke layar login Scanner, lalu ke /spot lagi setelah login.
  document.getElementById("spot-app")?.classList.add("hidden");
  location.replace("/?next=" + encodeURIComponent(location.pathname));
}

const SUN_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line></svg>`;
const MOON_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path></svg>`;

function applyTheme(theme) {
  const isDark = theme === "dark";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  localStorage.setItem(THEME_STORAGE_KEY, isDark ? "dark" : "light");
  const btn = document.getElementById("btn-spot-theme");
  if (btn) {
    btn.innerHTML = isDark ? SUN_ICON_SVG : MOON_ICON_SVG;
    btn.title = isDark ? "Ganti ke mode terang" : "Ganti ke mode gelap";
    btn.setAttribute("aria-label", btn.title);
  }
  if (spotState.chart) {
    spotState.chart.applyOptions(getChartThemeOptions());
  }
}

function getChartThemeOptions() {
  const isDark = document.documentElement.getAttribute("data-theme") === "dark";
  return {
    layout: {
      background: { color: isDark ? "#111723" : "#ffffff" },
      textColor: isDark ? "#b4bccb" : "#334155",
    },
    grid: {
      vertLines: { color: isDark ? "rgba(148,163,184,0.08)" : "rgba(15,23,42,0.06)" },
      horzLines: { color: isDark ? "rgba(148,163,184,0.08)" : "rgba(15,23,42,0.06)" },
    },
    rightPriceScale: {
      borderColor: isDark ? "rgba(148,163,184,0.24)" : "#cfd6e1",
    },
    timeScale: {
      borderColor: isDark ? "rgba(148,163,184,0.24)" : "#cfd6e1",
      timeVisible: true,
      secondsVisible: false,
    },
  };
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtIdr(val, signed = false) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "-";
  const abs = Math.abs(n).toLocaleString("id-ID", { maximumFractionDigits: n < 1000 && n > -1000 ? 2 : 0 });
  const sign = n < 0 ? "-" : signed && n > 0 ? "+" : "";
  return `${sign}Rp ${abs}`;
}

function parseIdrInput(raw) {
  const s = String(raw ?? "").trim();
  if (!s) return NaN;
  // Remove thousand dots, convert decimal comma to dot
  const cleaned = s.replace(/\./g, "").replace(",", ".").replace(/[^0-9.-]/g, "");
  const n = Number(cleaned);
  return Number.isFinite(n) ? n : NaN;
}

function formatIdrInputString(raw) {
  const s = String(raw ?? "");
  // Keep only digits and first comma (Indonesian decimal separator)
  let cleaned = s.replace(/[^0-9,]/g, "");
  if (!cleaned) return "";
  const parts = cleaned.split(",");
  const intDigits = parts[0].replace(/^0+(?=\d)/, "");
  const intFormatted = intDigits.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  if (parts.length > 1) {
    return `${intFormatted || "0"},${parts.slice(1).join("").slice(0, 4)}`;
  }
  return intFormatted;
}

function formatIdrNumberForInput(num) {
  const n = Number(num);
  if (!Number.isFinite(n)) return "";
  if (n === 0) return "0";
  const str = Number.isInteger(n) ? String(n) : String(Number(n.toFixed(4))).replace(".", ",");
  return formatIdrInputString(str);
}

function attachIdrFormatter(inputEl) {
  if (!inputEl) return;
  inputEl.addEventListener("input", () => {
    const prevVal = inputEl.value;
    const prevPos = inputEl.selectionStart ?? prevVal.length;
    const digitsBeforeCursor = prevVal.slice(0, prevPos).replace(/[^0-9,]/g, "").length;
    const formatted = formatIdrInputString(prevVal);
    if (formatted !== prevVal) {
      inputEl.value = formatted;
      let newPos = 0;
      let seen = 0;
      while (newPos < formatted.length && seen < digitsBeforeCursor) {
        if (/[0-9,]/.test(formatted[newPos])) seen++;
        newPos++;
      }
      inputEl.setSelectionRange(newPos, newPos);
    }
  });
}

function fmtCompactIdr(val) {
  const n = Math.abs(Number(val) || 0);
  if (n >= 1e9) return `Rp${(n / 1e9).toFixed(2)}M`;
  if (n >= 1e6) return `Rp${(n / 1e6).toFixed(1)}jt`;
  if (n >= 1e3) return `Rp${(n / 1e3).toFixed(0)}rb`;
  return `Rp${n.toFixed(0)}`;
}

function fmtUsdt(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "-";
  return `$${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: n < 10 ? 4 : 2 })}`;
}

function fmtQty(val) {
  const n = Number(val);
  if (!Number.isFinite(n)) return "-";
  if (n === 0) return "0";
  if (Math.abs(n) < 0.01) return n.toFixed(8).replace(/\.?0+$/, "");
  if (Math.abs(n) < 1) return n.toFixed(6).replace(/\.?0+$/, "");
  return n.toLocaleString("en-US", { maximumFractionDigits: 4 });
}

function parseUtcIso(val) {
  if (!val) return null;
  const s = String(val).trim();
  const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(s);
  const d = new Date(hasTz ? s : `${s}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

function fmtWibDateTime(val) {
  const d = parseUtcIso(val);
  if (!d) return "-";
  return `${d.toLocaleString("id-ID", {
    timeZone: "Asia/Jakarta",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).replace(/\./g, ":")} WIB`;
}

function toWibInputValue(dateObj = new Date()) {
  const wib = new Date(dateObj.getTime() + 7 * 3600 * 1000);
  const pad = (x) => String(x).padStart(2, "0");
  return `${wib.getUTCFullYear()}-${pad(wib.getUTCMonth() + 1)}-${pad(wib.getUTCDate())}T${pad(wib.getUTCHours())}:${pad(wib.getUTCMinutes())}`;
}

function wibInputToUtcIso(val) {
  // datetime-local is interpreted as WIB (+07:00)
  if (!val) return new Date().toISOString();
  return new Date(`${val}:00+07:00`).toISOString();
}

function normalizePairInput(raw) {
  const clean = String(raw || "").replace(/[^A-Za-z0-9]/g, "").toUpperCase();
  if (!clean) return "BTCIDR";
  if (clean.endsWith("IDR") && clean.length > 3) return clean;
  if (clean.endsWith("USDT") && clean.length > 4) return `${clean.slice(0, -4)}IDR`;
  return `${clean}IDR`;
}

async function loadPairs() {
  try {
    const res = await spotApi("/api/spot/pairs");
    spotState.pairs = Array.isArray(res?.items) ? res.items : [];
    const dl = document.getElementById("indodax-pairs-datalist");
    if (dl) {
      dl.innerHTML = spotState.pairs
        .map((p) => `<option value="${escapeHtml(p.symbol)}"></option>`)
        .join("");
    }
  } catch (_err) {
    // fallback silently
  }
}

async function loadSummaryAndTransactions() {
  const [summary, txs] = await Promise.all([
    spotApi("/api/spot/summary"),
    spotApi("/api/spot/transactions"),
  ]);
  spotState.summary = summary;
  spotState.transactions = Array.isArray(txs) ? txs : [];

  renderKpis();
  renderAssetChips();
  renderHoldingsTable();
  populateTxSymbolFilter();
  renderTransactionsTable();
}

function renderKpis() {
  const s = spotState.summary;
  if (!s) return;
  const activeAssets = (s.assets || []).filter((a) => a.held_quantity > 1e-12);
  document.getElementById("kpi-cost-basis").textContent = fmtIdr(s.total_cost_basis_idr);
  document.getElementById("kpi-assets-count").textContent = `${activeAssets.length} aset aktif • ${(s.assets || []).length} total tercatat`;
  document.getElementById("kpi-current-value").textContent = fmtIdr(s.total_current_value_idr);
  document.getElementById("kpi-usdt-rate").textContent = s.usdt_idr_rate
    ? `Kurs Indodax USDT/IDR: ${fmtIdr(s.usdt_idr_rate)}`
    : "Kurs USDT/IDR: -";

  const upnlEl = document.getElementById("kpi-upnl");
  const upnlPctEl = document.getElementById("kpi-upnl-pct");
  const upnl = Number(s.total_unrealized_pnl_idr || 0);
  upnlEl.textContent = fmtIdr(upnl, true);
  upnlEl.className = `spot-kpi-value ${upnl > 0 ? "text-green" : upnl < 0 ? "text-red" : ""}`;
  const pct = s.total_unrealized_pnl_pct;
  upnlPctEl.textContent = pct !== null && pct !== undefined ? `${pct >= 0 ? "+" : ""}${Number(pct).toFixed(2)}% dari modal aktif` : "0.00%";
  upnlPctEl.className = `spot-kpi-sub ${pct > 0 ? "text-green" : pct < 0 ? "text-red" : ""}`;

  const rpnlEl = document.getElementById("kpi-rpnl");
  const rpnl = Number(s.total_realized_pnl_idr || 0);
  rpnlEl.textContent = fmtIdr(rpnl, true);
  rpnlEl.className = `spot-kpi-value ${rpnl > 0 ? "text-green" : rpnl < 0 ? "text-red" : ""}`;
  document.getElementById("kpi-fee").textContent = `Total Fee: ${fmtIdr(s.total_fee_idr)}`;

  const combinedEl = document.getElementById("kpi-combined-pnl");
  const combinedPctEl = document.getElementById("kpi-combined-pct");
  const combinedVal = Number(s.combined_pnl_idr !== undefined ? s.combined_pnl_idr : (Number(s.total_unrealized_pnl_idr || 0) + Number(s.total_realized_pnl_idr || 0) - Number(s.total_fee_idr || 0)));
  const combinedPct = s.combined_pnl_pct !== undefined ? s.combined_pnl_pct : (Number(s.total_cost_basis_idr || 0) > 0 ? (combinedVal / Number(s.total_cost_basis_idr)) * 100 : 0);
  combinedEl.textContent = fmtIdr(combinedVal, true);
  combinedEl.className = `spot-kpi-value ${combinedVal > 0 ? "text-green" : combinedVal < 0 ? "text-red" : ""}`;
  combinedPctEl.textContent = `${combinedPct >= 0 ? "+" : ""}${Number(combinedPct).toFixed(2)}% dari modal aktif`;
  combinedPctEl.className = `spot-kpi-sub ${combinedPct > 0 ? "text-green" : combinedPct < 0 ? "text-red" : ""}`;
}

function renderAssetChips() {
  const wrap = document.getElementById("spot-asset-chips");
  if (!wrap) return;
  const assets = (spotState.summary && spotState.summary.assets) || [];
  const list = [...assets];
  if (!list.some((a) => a.symbol === "BTCIDR")) {
    list.unshift({ symbol: "BTCIDR", base_asset: "BTC", held_quantity: 0, unrealized_pnl_pct: null });
  }
  wrap.innerHTML = list
    .map((a) => {
      const active = a.symbol === spotState.selectedSymbol ? "active" : "";
      const pctTxt =
        a.unrealized_pnl_pct !== null && a.unrealized_pnl_pct !== undefined
          ? `${a.unrealized_pnl_pct >= 0 ? "+" : ""}${Number(a.unrealized_pnl_pct).toFixed(1)}%`
          : a.held_quantity > 0
            ? fmtQty(a.held_quantity)
            : "Chart";
      return `<button type="button" class="spot-asset-chip ${active}" data-spot-chip="${escapeHtml(a.symbol)}">
        <span>${escapeHtml(a.base_asset)}/IDR</span>
        <span class="chip-sub">${escapeHtml(pctTxt)}</span>
      </button>`;
    })
    .join("");

  wrap.querySelectorAll("[data-spot-chip]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sym = btn.getAttribute("data-spot-chip");
      if (sym) selectSpotAsset(sym);
    });
  });
}

function renderHoldingsTable() {
  const tbody = document.getElementById("spot-holdings-tbody");
  if (!tbody) return;
  const assets = (spotState.summary && spotState.summary.assets) || [];
  if (!assets.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="empty-cell">Belum ada data transaksi spot. Klik "+ Catat Transaksi" untuk mencatat pembelian pertama.</td></tr>`;
    return;
  }
  tbody.innerHTML = assets
    .map((a) => {
      const upnl = a.unrealized_pnl_idr;
      const upnlCls = upnl === null || upnl === undefined ? "" : upnl >= 0 ? "text-green" : "text-red";
      const upnlTxt =
        upnl !== null && upnl !== undefined
          ? `${fmtIdr(upnl, true)} (${a.unrealized_pnl_pct >= 0 ? "+" : ""}${Number(a.unrealized_pnl_pct || 0).toFixed(2)}%)`
          : "-";
      const rpnlCls = a.realized_pnl_idr > 0 ? "text-green" : a.realized_pnl_idr < 0 ? "text-red" : "";
      return `<tr>
        <td><strong>${escapeHtml(a.base_asset)}</strong> <span class="subtitle-sm">(${escapeHtml(a.symbol)})</span></td>
        <td><strong>${fmtQty(a.held_quantity)}</strong> ${escapeHtml(a.base_asset)}</td>
        <td><strong style="color:var(--ui-warn-fg);">${a.avg_buy_price_idr ? fmtIdr(a.avg_buy_price_idr) : "-"}</strong></td>
        <td>${a.avg_buy_price_usdt ? fmtUsdt(a.avg_buy_price_usdt) : "-"}</td>
        <td>${a.live_price_idr ? fmtIdr(a.live_price_idr) : "-"}</td>
        <td>${fmtIdr(a.cost_basis_idr)}</td>
        <td><strong>${fmtIdr(a.current_value_idr)}</strong></td>
        <td class="${upnlCls}"><strong>${upnlTxt}</strong></td>
        <td class="${rpnlCls}">${fmtIdr(a.realized_pnl_idr, true)}</td>
        <td>
          <button type="button" class="btn btn-secondary btn-sm" data-view-spot-chart="${escapeHtml(a.symbol)}">Chart</button>
          <button type="button" class="btn btn-primary btn-sm" data-quick-buy="${escapeHtml(a.symbol)}">+ Tambah Transaksi</button>
        </td>
      </tr>`;
    })
    .join("");

  tbody.querySelectorAll("[data-view-spot-chart]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectSpotAsset(btn.getAttribute("data-view-spot-chart"));
      document.getElementById("spot-chart-container")?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  });
  tbody.querySelectorAll("[data-quick-buy]").forEach((btn) => {
    btn.addEventListener("click", () => openTxModal(null, btn.getAttribute("data-quick-buy")));
  });
}

function populateTxSymbolFilter() {
  const sel = document.getElementById("spot-tx-filter-symbol");
  if (!sel) return;
  const prev = sel.value || "ALL";
  const syms = [...new Set(spotState.transactions.map((t) => t.symbol))].sort();
  sel.innerHTML = `<option value="ALL">Semua Aset (${spotState.transactions.length})</option>` +
    syms.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");
  if (syms.includes(prev)) sel.value = prev;
}

function renderTransactionsTable() {
  const tbody = document.getElementById("spot-tx-tbody");
  if (!tbody) return;
  const symFilter = document.getElementById("spot-tx-filter-symbol")?.value || "ALL";
  const sideFilter = document.getElementById("spot-tx-filter-side")?.value || "ALL";

  const filtered = spotState.transactions.filter((tx) => {
    if (symFilter !== "ALL" && tx.symbol !== symFilter) return false;
    if (sideFilter !== "ALL" && tx.side !== sideFilter) return false;
    return true;
  });

  const total = filtered.length;
  const pageSize = Math.max(1, Number(spotState.txPageSize || 10));
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  if (spotState.txPage > totalPages) spotState.txPage = totalPages;
  if (spotState.txPage < 1) spotState.txPage = 1;

  const startIdx = (spotState.txPage - 1) * pageSize;
  const pageItems = filtered.slice(startIdx, startIdx + pageSize);

  const summaryEl = document.getElementById("spot-tx-page-summary");
  const infoEl = document.getElementById("spot-tx-page-info");
  const prevBtn = document.getElementById("btn-spot-tx-prev");
  const nextBtn = document.getElementById("btn-spot-tx-next");
  if (summaryEl) {
    summaryEl.textContent = total
      ? `Menampilkan ${startIdx + 1}\u2013${startIdx + pageItems.length} dari ${total} data`
      : "0 data";
  }
  if (infoEl) infoEl.textContent = `Hal ${spotState.txPage} / ${totalPages}`;
  if (prevBtn) prevBtn.disabled = spotState.txPage <= 1;
  if (nextBtn) nextBtn.disabled = spotState.txPage >= totalPages;

  if (!pageItems.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="empty-cell">Belum ada transaksi untuk filter ini.</td></tr>`;
    return;
  }

  tbody.innerHTML = pageItems
    .map((tx) => {
      const badge = tx.side === "BUY" ? `<span class="badge-buy">BUY</span>` : `<span class="badge-sell">SELL</span>`;
      return `<tr>
        <td>${escapeHtml(fmtWibDateTime(tx.executed_at))}</td>
        <td><strong>${escapeHtml(tx.base_asset)}</strong> <span class="subtitle-sm">${escapeHtml(tx.symbol)}</span></td>
        <td>${badge}</td>
        <td>${fmtIdr(tx.price_idr)}</td>
        <td><strong>${fmtQty(tx.quantity)}</strong> ${escapeHtml(tx.base_asset)}</td>
        <td><strong>${fmtIdr(tx.total_idr)}</strong></td>
        <td>${fmtIdr(tx.fee_idr)}</td>
        <td class="notes-cell">${escapeHtml(tx.notes || "-")}</td>
        <td>
          <button type="button" class="btn btn-secondary btn-sm" data-edit-tx="${tx.id}">Edit</button>
          <button type="button" class="btn btn-danger btn-sm" data-del-tx="${tx.id}">Hapus</button>
        </td>
      </tr>`;
    })
    .join("");

  tbody.querySelectorAll("[data-edit-tx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-edit-tx"));
      const tx = spotState.transactions.find((x) => x.id === id);
      if (tx) openTxModal(tx);
    });
  });
  tbody.querySelectorAll("[data-del-tx]").forEach((btn) => {
    btn.addEventListener("click", () => deleteTx(Number(btn.getAttribute("data-del-tx"))));
  });
}

function createSpotMainSeries(chart) {
  const isDark = document.documentElement.getAttribute("data-theme") === "dark";
  if (spotState.chartStyle === "line") {
    return chart.addAreaSeries({
      lineColor: isDark ? "#64748b" : "#475569",
      topColor: isDark ? "rgba(100,116,139,0.22)" : "rgba(71,85,105,0.16)",
      bottomColor: "rgba(100,116,139,0.01)",
      lineWidth: 2,
    });
  }
  return chart.addCandlestickSeries({
    upColor: "#16a34a",
    downColor: "#e41e3f",
    borderVisible: false,
    wickUpColor: "#16a34a",
    wickDownColor: "#e41e3f",
  });
}

function normalizeSpotCandles(rawCandles) {
  if (!Array.isArray(rawCandles) || !rawCandles.length) return [];
  const byTime = new Map();
  for (const c of rawCandles) {
    if (!c) continue;
    const t = Number(c.time);
    const o = Number(c.open);
    const h = Number(c.high);
    const l = Number(c.low);
    const cl = Number(c.close);
    if (!Number.isFinite(t) || !Number.isFinite(o) || !Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(cl)) {
      continue;
    }
    byTime.set(t, { time: t, open: o, high: h, low: l, close: cl });
  }
  return Array.from(byTime.values()).sort((a, b) => a.time - b.time);
}

function getSpotPriceFormat(candles, qMode) {
  const samplePx = candles.length ? Math.abs(Number(candles[candles.length - 1].close || 0)) : 0;
  if (qMode === "USDT") {
    if (samplePx > 0 && samplePx < 0.01) return { type: "price", precision: 6, minMove: 0.000001 };
    if (samplePx > 0 && samplePx < 1) return { type: "price", precision: 4, minMove: 0.0001 };
    if (samplePx > 0 && samplePx < 100) return { type: "price", precision: 3, minMove: 0.001 };
    return { type: "price", precision: 2, minMove: 0.01 };
  }
  if (samplePx >= 1000) return { type: "price", precision: 0, minMove: 1 };
  return { type: "price", precision: 2, minMove: 0.01 };
}

function setSpotSeriesCandles(candles, qMode = spotState.quoteMode) {
  if (!spotState.candleSeries) return;
  const clean = normalizeSpotCandles(candles);
  try {
    spotState.candleSeries.applyOptions({ priceFormat: getSpotPriceFormat(clean, qMode) });
  } catch (_) {}
  if (spotState.chartStyle === "line") {
    spotState.candleSeries.setData(
      clean.map((c) => ({
        time: c.time,
        value: Number(c.close),
      }))
    );
  } else {
    spotState.candleSeries.setData(clean);
  }
  try {
    spotState.chart?.priceScale("right")?.applyOptions({ autoScale: true });
  } catch (_) {}
}

function rebuildSpotSeriesForStyle() {
  if (!spotState.chart) return;
  if (spotState.candleSeries) {
    try {
      spotState.chart.removeSeries(spotState.candleSeries);
    } catch (_) {}
    spotState.candleSeries = null;
    spotState.avgBuyLine = null;
    spotState.simAvgLine = null;
  }
  spotState.candleSeries = createSpotMainSeries(spotState.chart);
  if (spotState.chartData) {
    const candles = normalizeSpotCandles(spotState.chartData.candles);
    setSpotSeriesCandles(candles, spotState.quoteMode);
    if (spotState.chartData.avg_buy_price && Number(spotState.chartData.avg_buy_price) > 0) {
      spotState.avgBuyLine = spotState.candleSeries.createPriceLine({
        price: Number(spotState.chartData.avg_buy_price),
        color: "#f59e0b",
        lineWidth: 2,
        lineStyle: window.LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: "AVG BUY",
      });
    }
    updateDcaSimulation();
    scheduleRenderRingOverlay();
  }
}
function initSpotChart() {
  const container = document.getElementById("spot-chart-container");
  if (!container || !window.LightweightCharts) return;
  if (spotState.chart) return;

  const chart = window.LightweightCharts.createChart(container, {
    width: container.clientWidth || 800,
    height: container.clientHeight || 430,
    ...getChartThemeOptions(),
    crosshair: { mode: window.LightweightCharts.CrosshairMode.Normal },
    localization: {
      locale: "id-ID",
      priceFormatter: (p) => {
        if (spotState.quoteMode === "USDT") return fmtUsdt(p);
        return fmtIdr(p);
      },
    },
  });

  const candleSeries = createSpotMainSeries(chart);

  spotState.chart = chart;
  spotState.candleSeries = candleSeries;

  // Hover & click tooltip for hollow blue/orange ring markers on candles
  chart.subscribeCrosshairMove((param) => {
    if (!param || !param.point || param.point.x < 0 || param.point.y < 0) {
      setChartRingCursor(false);
      if (spotState.hoveredCandleTime !== null) {
        spotState.hoveredCandleTime = null;
        scheduleRenderRingOverlay();
      }
      if (spotState.pinnedCandleTime === null) {
        hideSpotTooltip();
      }
      return;
    }

    const nearestRing = findNearestRenderedRing(param.point.x, param.point.y);
    const paramTime = param.time !== undefined && param.time !== null ? Number(param.time) : null;
    const hasExactCandleTx = paramTime !== null && spotState.markerTxByTime.has(paramTime);
    const activeTime = nearestRing ? nearestRing.time : hasExactCandleTx ? paramTime : null;

    setChartRingCursor(Boolean(nearestRing));

    if (spotState.hoveredCandleTime !== activeTime) {
      spotState.hoveredCandleTime = activeTime;
      scheduleRenderRingOverlay();
    }

    if (spotState.pinnedCandleTime !== null) {
      return;
    }

    if (activeTime === null) {
      hideSpotTooltip();
      return;
    }

    const anchorX = nearestRing ? nearestRing.x : param.point.x;
    const anchorY = nearestRing ? nearestRing.y : param.point.y;
    renderSpotTooltipForTime(activeTime, anchorX, anchorY, false);
  });

  // Click on/near a ring to pin/unpin its detail tooltip (ignoring chart pan drags)
  let pointerDownPos = null;
  container.addEventListener("pointerdown", (e) => {
    if (e.target && e.target.closest("#spot-chart-tooltip")) return;
    pointerDownPos = { x: e.clientX, y: e.clientY };
  }, { passive: true });

  container.addEventListener("click", (e) => {
    if (e.target && e.target.closest("#spot-chart-tooltip")) return;
    if (pointerDownPos) {
      const moved = Math.hypot(e.clientX - pointerDownPos.x, e.clientY - pointerDownPos.y);
      pointerDownPos = null;
      if (moved > 6) return;
    }
    const rect = container.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const py = e.clientY - rect.top;
    const hit = findNearestRenderedRing(px, py);
    if (hit) {
      if (spotState.pinnedCandleTime === hit.time) {
        unpinSpotTooltip();
      } else {
        spotState.pinnedCandleTime = hit.time;
        renderSpotTooltipForTime(hit.time, hit.x, hit.y, true);
        scheduleRenderRingOverlay();
      }
    } else if (spotState.pinnedCandleTime !== null) {
      unpinSpotTooltip();
    }
  });

  container.addEventListener("pointerleave", () => {
    setChartRingCursor(false);
    if (spotState.hoveredCandleTime !== null) {
      spotState.hoveredCandleTime = null;
      scheduleRenderRingOverlay();
    }
    if (spotState.pinnedCandleTime === null) {
      hideSpotTooltip();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && spotState.pinnedCandleTime !== null) {
      unpinSpotTooltip();
    }
  });

  // Keep hollow rings synced on pan/zoom/resize
  chart.timeScale().subscribeVisibleLogicalRangeChange(() => {
    scheduleRenderRingOverlay();
  });
  container.addEventListener("wheel", () => scheduleRenderRingOverlay(), { passive: true });
  container.addEventListener("pointermove", (e) => {
    if (e.buttons) scheduleRenderRingOverlay();
  }, { passive: true });

  const ro = new ResizeObserver((entries) => {
    for (const entry of entries) {
      if (entry.contentRect.width > 0) {
        chart.applyOptions({
          width: Math.floor(entry.contentRect.width),
          height: Math.floor(entry.contentRect.height || container.clientHeight || 360),
        });
        scheduleRenderRingOverlay();
      }
    }
  });
  ro.observe(container);
  spotState.resizeObserver = ro;
}

function findNearestRenderedRing(px, py, maxRadius = SPOT_RING_HIT_RADIUS_PX) {
  let best = null;
  let bestDist = maxRadius;
  for (const r of spotState.renderedRings || []) {
    const d = Math.hypot(px - r.x, py - r.y);
    if (d <= bestDist) {
      bestDist = d;
      best = r;
    }
  }
  return best;
}

function setChartRingCursor(isClickable) {
  const container = document.getElementById("spot-chart-container");
  if (!container) return;
  container.classList.toggle("is-ring-clickable", Boolean(isClickable));
}

function hideSpotTooltip() {
  const tooltipEl = document.getElementById("spot-chart-tooltip");
  if (!tooltipEl) return;
  tooltipEl.classList.add("hidden");
  tooltipEl.classList.remove("is-pinned");
}

function positionSpotTooltip(anchorX, anchorY) {
  const tooltipEl = document.getElementById("spot-chart-tooltip");
  const container = document.getElementById("spot-chart-container");
  if (!tooltipEl || !container || tooltipEl.classList.contains("hidden")) return;
  const cWidth = container.clientWidth || 600;
  const cHeight = container.clientHeight || 430;
  const ttW = tooltipEl.offsetWidth || 240;
  const ttH = tooltipEl.offsetHeight || 110;
  let left = anchorX + 18;
  if (left + ttW > cWidth - 8) left = Math.max(8, anchorX - ttW - 18);
  let top = anchorY - ttH / 2;
  if (top < 8) top = 8;
  if (top + ttH > cHeight - 8) top = Math.max(8, cHeight - ttH - 8);
  tooltipEl.style.left = `${Math.round(left)}px`;
  tooltipEl.style.top = `${Math.round(top)}px`;
}

function renderSpotTooltipForTime(candleTime, anchorX, anchorY, isPinned = false) {
  const tooltipEl = document.getElementById("spot-chart-tooltip");
  const container = document.getElementById("spot-chart-container");
  if (!tooltipEl || !container) return;
  const txList = spotState.markerTxByTime.get(Number(candleTime));
  if (!txList || !txList.length) {
    hideSpotTooltip();
    return;
  }

  const pinBar = isPinned
    ? `<div class="spot-tt-pinbar"><span>Detail terkunci</span><button type="button" class="spot-tt-close" data-spot-tt-close aria-label="Tutup detail">&times;</button></div>`
    : "";
  const hintBar = !isPinned
    ? `<div class="spot-tt-hint">Klik titik untuk kunci detail</div>`
    : "";

  const itemsHtml = txList
    .map((tx) => {
      const isBuy = String(tx.side).toUpperCase() === "BUY";
      const badge = isBuy ? `<span class="badge-buy">BUY</span>` : `<span class="badge-sell">SELL</span>`;
      const feeLine = Number(tx.fee_idr) > 0
        ? `<div class="spot-tt-row"><span class="spot-tt-lbl">Fee</span><span>${fmtIdr(tx.fee_idr)}</span></div>`
        : "";
      const noteLine = tx.notes ? `<div class="spot-tt-note">"${escapeHtml(tx.notes)}"</div>` : "";
      return `<div class="spot-tt-item">
        <div class="spot-tt-head">${badge}<span class="spot-tt-time">${escapeHtml(fmtWibDateTime(tx.executed_at))}</span></div>
        <div class="spot-tt-row"><span class="spot-tt-lbl">Harga</span><strong>${fmtIdr(tx.price_idr)}</strong></div>
        <div class="spot-tt-row"><span class="spot-tt-lbl">Total</span><strong>${fmtIdr(tx.total_idr)}</strong></div>
        <div class="spot-tt-row"><span class="spot-tt-lbl">Qty</span><span>${fmtQty(tx.quantity)} ${escapeHtml(tx.base_asset)}</span></div>
        ${feeLine}
        ${noteLine}
      </div>`;
    })
    .join("");

  tooltipEl.innerHTML = `${pinBar}${itemsHtml}${hintBar}`;
  tooltipEl.classList.toggle("is-pinned", Boolean(isPinned));
  tooltipEl.classList.remove("hidden");

  if (isPinned) {
    tooltipEl.querySelector("[data-spot-tt-close]")?.addEventListener("click", (e) => {
      e.stopPropagation();
      unpinSpotTooltip();
    });
  }

  positionSpotTooltip(anchorX, anchorY);
}

function unpinSpotTooltip() {
  if (spotState.pinnedCandleTime === null) return;
  spotState.pinnedCandleTime = null;
  hideSpotTooltip();
  scheduleRenderRingOverlay();
}

function scheduleRenderRingOverlay() {
  if (spotState.ringRafPending) return;
  spotState.ringRafPending = true;
  requestAnimationFrame(() => {
    spotState.ringRafPending = false;
    renderRingOverlay();
  });
}

function renderRingOverlay() {
  const layer = document.getElementById("spot-chart-rings-layer");
  const container = document.getElementById("spot-chart-container");
  if (!layer || !container || !spotState.chart || !spotState.candleSeries) return;
  const points = spotState.ringPoints || [];
  if (!points.length) {
    spotState.renderedRings = [];
    layer.innerHTML = "";
    return;
  }

  const timeScale = spotState.chart.timeScale();
  const plotW = Math.max(0, (container.clientWidth || 0) - 68);
  const plotH = Math.max(0, (container.clientHeight || 0) - 28);
  const html = [];
  const rendered = [];

  for (const pt of points) {
    const x = timeScale.timeToCoordinate(pt.time);
    const y = spotState.candleSeries.priceToCoordinate(pt.price);
    if (x === null || y === null || !Number.isFinite(x) || !Number.isFinite(y)) continue;
    if (x < 0 || x > plotW || y < 0 || y > plotH) continue;
    rendered.push({ x, y, time: pt.time, price: pt.price, side: pt.side });
    const cls = pt.side === "BUY" ? "is-buy" : "is-sell";
    const hov = spotState.hoveredCandleTime === pt.time ? " is-hovered" : "";
    const pin = spotState.pinnedCandleTime === pt.time ? " is-pinned" : "";
    html.push(`<div class="spot-tx-ring ${cls}${hov}${pin}" style="left:${x.toFixed(1)}px;top:${y.toFixed(1)}px;"></div>`);
  }
  spotState.renderedRings = rendered;
  layer.innerHTML = html.join("");

  if (spotState.pinnedCandleTime !== null) {
    const pinnedRing = rendered.find((r) => r.time === spotState.pinnedCandleTime);
    const tooltipEl = document.getElementById("spot-chart-tooltip");
    if (pinnedRing) {
      if (tooltipEl && tooltipEl.classList.contains("hidden")) {
        renderSpotTooltipForTime(pinnedRing.time, pinnedRing.x, pinnedRing.y, true);
      } else {
        positionSpotTooltip(pinnedRing.x, pinnedRing.y);
      }
    } else {
      hideSpotTooltip();
    }
  }
}

function snapTimestampToCandle(txSec, candles) {
  if (!candles.length) return null;
  // Find latest candle with time <= txSec (or nearest candle)
  let lo = 0;
  let hi = candles.length - 1;
  if (txSec <= candles[0].time) return candles[0].time;
  if (txSec >= candles[hi].time) return candles[hi].time;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (candles[mid].time === txSec) return candles[mid].time;
    if (candles[mid].time < txSec) lo = mid + 1;
    else hi = mid - 1;
  }
  return candles[Math.max(0, hi)].time;
}

function setChartLoading(isLoading, label = "Memuat chart...") {
  const overlay = document.getElementById("spot-chart-loading");
  const txt = document.getElementById("spot-chart-loading-text");
  if (txt) txt.textContent = label;
  if (overlay) overlay.classList.toggle("hidden", !isLoading);
}

async function loadSpotChart() {
  initSpotChart();
  if (spotState.chartAbortController) {
    try { spotState.chartAbortController.abort(); } catch (_) {}
  }
  const abortCtrl = typeof AbortController !== "undefined" ? new AbortController() : null;
  spotState.chartAbortController = abortCtrl;
  const reqSeq = ++spotState.chartLoadSeq;
  const sym = spotState.selectedSymbol;
  const qMode = spotState.quoteMode;
  const res = spotState.resolution;
  const dispPair = qMode === "USDT" ? `${sym.replace(/IDR$/, "")}USDT` : sym;

  document.getElementById("meta-pair").textContent = dispPair;
  document.getElementById("meta-live").textContent = "Memuat...";
  setChartLoading(true, `Memuat chart ${dispPair} (${res})...`);

  try {
    const data = await spotApi(
      `/api/spot/chart?symbol=${encodeURIComponent(sym)}&resolution=${encodeURIComponent(res)}&quote_mode=${encodeURIComponent(qMode)}`,
      abortCtrl ? { signal: abortCtrl.signal } : {}
    );
    // Discard stale response if user switched IDR/USDT, symbol, or timeframe mid-flight
    if (reqSeq !== spotState.chartLoadSeq) return;
    spotState.chartData = data;

    const candles = normalizeSpotCandles(data.candles);
    const isIntraday = !["1D", "3D", "1W"].includes(res);
    spotState.chart.timeScale().applyOptions({ timeVisible: isIntraday, secondsVisible: false });

    // Always recreate the main series on load so Lightweight Charts never retains stale IDR/USDT priceScale or TF range
    if (spotState.candleSeries) {
      try { spotState.chart.removeSeries(spotState.candleSeries); } catch (_) {}
      spotState.candleSeries = null;
    }
    spotState.avgBuyLine = null;
    spotState.simAvgLine = null;
    spotState.candleSeries = createSpotMainSeries(spotState.chart);

    setSpotSeriesCandles(candles, qMode);

    // Draw Avg Buy horizontal line
    if (data.avg_buy_price && Number(data.avg_buy_price) > 0) {
      spotState.avgBuyLine = spotState.candleSeries.createPriceLine({
        price: Number(data.avg_buy_price),
        color: "#d97706",
        lineWidth: 2,
        lineStyle: window.LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: `AVG BUY`,
      });
    }

    // Plot Buy (blue hollow ring) & Sell (orange hollow ring) directly on candle at execution price
    const txByTime = new Map();
    const ringPoints = [];
    const candleByTime = new Map(candles.map((c) => [c.time, c]));
    const usdtRate = Number(spotState.summary?.usdt_idr_rate || 0);
    if (candles.length && Array.isArray(data.transactions)) {
      for (const tx of data.transactions) {
        const dt = parseUtcIso(tx.executed_at);
        if (!dt) continue;
        const sec = Math.floor(dt.getTime() / 1000);
        const snapped = snapTimestampToCandle(sec, candles);
        if (!snapped) continue;
        if (!txByTime.has(snapped)) txByTime.set(snapped, []);
        txByTime.get(snapped).push(tx);

        const cdl = candleByTime.get(snapped);
        let plotPrice = Number(tx.price_idr || 0);
        if (qMode === "USDT") {
          plotPrice = usdtRate > 0 && plotPrice > 0 ? plotPrice / usdtRate : Number(cdl?.close || 0);
        }
        if (!(plotPrice > 0) && cdl) plotPrice = Number(cdl.close);
        if (plotPrice > 0) {
          ringPoints.push({
            time: snapped,
            price: plotPrice,
            side: String(tx.side || "BUY").toUpperCase(),
          });
        }
      }
    }
    spotState.markerTxByTime = txByTime;
    spotState.ringPoints = ringPoints;
    spotState.renderedRings = [];
    spotState.hoveredCandleTime = null;
    spotState.pinnedCandleTime = null;
    setChartRingCursor(false);
    hideSpotTooltip();
    spotState.candleSeries.setMarkers([]);
    if (candles.length) {
      try {
        spotState.chart.priceScale("right").applyOptions({ autoScale: true });
        spotState.chart.timeScale().fitContent();
      } catch (_) {}
      requestAnimationFrame(() => {
        if (reqSeq !== spotState.chartLoadSeq || !spotState.chart) return;
        try {
          spotState.chart.priceScale("right").applyOptions({ autoScale: true });
          spotState.chart.timeScale().fitContent();
        } catch (_) {}
        scheduleRenderRingOverlay();
      });
    } else {
      showSpotToast(`Data candle ${dispPair} (${res}) sementara kosong dari Indodax — coba refresh atau ganti TF.`, true);
    }
    scheduleRenderRingOverlay();

    // Update chart meta strip
    const assetSum = ((spotState.summary && spotState.summary.assets) || []).find((a) => a.symbol === sym);
    const fmtChartPx = (v) => (qMode === "USDT" ? fmtUsdt(v) : fmtIdr(v));
    document.getElementById("meta-pair").textContent = data.chart_symbol || sym;
    document.getElementById("meta-live").textContent = data.live_price ? fmtChartPx(data.live_price) : "-";
    document.getElementById("meta-avg-buy").textContent = data.avg_buy_price ? fmtChartPx(data.avg_buy_price) : "-";
    document.getElementById("meta-held").textContent = assetSum && assetSum.held_quantity > 0
      ? `${fmtQty(assetSum.held_quantity)} ${assetSum.base_asset}`
      : "0";
    const upnlEl = document.getElementById("meta-upnl");
    if (assetSum && assetSum.unrealized_pnl_idr !== null && assetSum.unrealized_pnl_idr !== undefined) {
      upnlEl.textContent = `${fmtIdr(assetSum.unrealized_pnl_idr, true)} (${assetSum.unrealized_pnl_pct >= 0 ? "+" : ""}${Number(assetSum.unrealized_pnl_pct || 0).toFixed(2)}%)`;
      upnlEl.className = assetSum.unrealized_pnl_idr >= 0 ? "text-green" : "text-red";
    } else {
      upnlEl.textContent = "-";
      upnlEl.className = "";
    }

    updateDcaSimulation();
  } catch (err) {
    if (err?.name === "AbortError" || reqSeq !== spotState.chartLoadSeq) return;
    document.getElementById("meta-live").textContent = "-";
    showSpotToast(`Gagal memuat chart: ${err.message}`, true);
  } finally {
    if (reqSeq === spotState.chartLoadSeq) {
      setChartLoading(false);
    }
  }
}

function updateDcaSimulation() {
  const resEl = document.getElementById("sim-result");
  if (!resEl) return;
  if (spotState.simAvgLine && spotState.candleSeries) {
    spotState.candleSeries.removePriceLine(spotState.simAvgLine);
    spotState.simAvgLine = null;
  }

  const buyIdr = parseIdrInput(document.getElementById("sim-buy-idr")?.value);
  if (!Number.isFinite(buyIdr) || buyIdr <= 0) {
    resEl.textContent = "";
    return;
  }

  const sym = spotState.selectedSymbol;
  const assetSum = ((spotState.summary && spotState.summary.assets) || []).find((a) => a.symbol === sym);
  const liveIdr = (assetSum && assetSum.live_price_idr) || (spotState.quoteMode === "IDR" ? spotState.chartData?.live_price : null);
  const simPriceInput = parseIdrInput(document.getElementById("sim-buy-price")?.value);
  const simPriceIdr = Number.isFinite(simPriceInput) && simPriceInput > 0 ? simPriceInput : Number(liveIdr || 0);

  if (!Number.isFinite(simPriceIdr) || simPriceIdr <= 0) {
    resEl.textContent = "Masukkan harga simulasi (IDR).";
    return;
  }

  const oldQty = Number(assetSum?.held_quantity || 0);
  const oldCost = Number(assetSum?.cost_basis_idr || 0);
  const oldAvg = Number(assetSum?.avg_buy_price_idr || 0);
  const addedQty = buyIdr / simPriceIdr;
  const newQty = oldQty + addedQty;
  const newCost = oldCost + buyIdr;
  const newAvgIdr = newCost / newQty;
  const diffPct = oldAvg > 0 ? ((newAvgIdr - oldAvg) / oldAvg) * 100 : 0;
  const base = sym.replace(/IDR$/, "");

  resEl.innerHTML =
    `+${fmtQty(addedQty)} ${escapeHtml(base)} &rarr; Avg Buy Baru: <span style="color:var(--ui-lock-fg);">${fmtIdr(newAvgIdr)}</span>` +
    (oldAvg > 0 ? ` (${diffPct >= 0 ? "+" : ""}${diffPct.toFixed(2)}%)` : "");

  if (spotState.candleSeries) {
    const rate = Number(spotState.summary?.usdt_idr_rate || 0);
    const linePrice = spotState.quoteMode === "USDT" && rate > 0 ? newAvgIdr / rate : newAvgIdr;
    if (linePrice > 0) {
      spotState.simAvgLine = spotState.candleSeries.createPriceLine({
        price: linePrice,
        color: "#9333ea",
        lineWidth: 2,
        lineStyle: window.LightweightCharts.LineStyle.Dotted,
        axisLabelVisible: true,
        title: "SIM AVG",
      });
    }
  }
}

function selectSpotAsset(symbol) {
  const norm = normalizePairInput(symbol);
  spotState.selectedSymbol = norm;
  const inp = document.getElementById("spot-chart-symbol-input");
  if (inp) inp.value = norm;
  renderAssetChips();
  loadSpotChart();
}

function openTxModal(tx = null, defaultSymbol = null) {
  const modal = document.getElementById("spot-tx-modal");
  const title = document.getElementById("spot-tx-modal-title");
  document.getElementById("tx-edit-id").value = tx ? String(tx.id) : "";
  document.getElementById("tx-symbol").value = tx ? tx.symbol : (defaultSymbol || spotState.selectedSymbol || "BTCIDR");
  document.getElementById("tx-side").value = tx ? tx.side : "BUY";
  document.getElementById("tx-executed-at").value = tx
    ? toWibInputValue(parseUtcIso(tx.executed_at) || new Date())
    : toWibInputValue(new Date());
  document.getElementById("tx-price-idr").value = tx ? formatIdrNumberForInput(tx.price_idr) : "";
  document.getElementById("tx-total-idr").value = tx ? formatIdrNumberForInput(tx.total_idr) : "";
  document.getElementById("tx-quantity").value = tx ? Number(tx.quantity) : "";
  document.getElementById("tx-fee-idr").value = tx ? formatIdrNumberForInput(tx.fee_idr) : "0";
  document.getElementById("tx-exchange").value = tx ? (tx.exchange || "INDODAX") : "INDODAX";
  document.getElementById("tx-notes").value = tx ? (tx.notes || "") : "";
  title.textContent = tx ? `Edit Transaksi #${tx.id}` : "Catat Transaksi Spot";
  modal.classList.remove("hidden");
}

function closeTxModal() {
  document.getElementById("spot-tx-modal")?.classList.add("hidden");
}

async function saveTxForm(e) {
  e.preventDefault();
  const editId = document.getElementById("tx-edit-id").value.trim();
  const symbol = normalizePairInput(document.getElementById("tx-symbol").value);
  const side = document.getElementById("tx-side").value;
  const executedAt = wibInputToUtcIso(document.getElementById("tx-executed-at").value);
  const priceIdr = parseIdrInput(document.getElementById("tx-price-idr").value);
  const totalParsed = parseIdrInput(document.getElementById("tx-total-idr").value);
  const qtyRaw = document.getElementById("tx-quantity").value.trim();
  const feeParsed = parseIdrInput(document.getElementById("tx-fee-idr").value);
  const feeIdr = Number.isFinite(feeParsed) && feeParsed >= 0 ? feeParsed : 0;
  const exchange = document.getElementById("tx-exchange").value.trim() || "INDODAX";
  const notes = document.getElementById("tx-notes").value.trim();

  if (!Number.isFinite(priceIdr) || priceIdr <= 0) {
    showSpotToast("Harga per koin (IDR) harus > 0.", true);
    return;
  }
  const payload = {
    symbol,
    side,
    executed_at: executedAt,
    price_idr: priceIdr,
    quantity: qtyRaw ? Number(qtyRaw) : null,
    total_idr: Number.isFinite(totalParsed) && totalParsed > 0 ? totalParsed : null,
    fee_idr: feeIdr,
    exchange,
    notes: notes || null,
  };
  if (!payload.quantity && !payload.total_idr) {
    showSpotToast("Isi Total Nominal (IDR) atau Jumlah Koin (Qty).", true);
    return;
  }

  const saveBtn = document.getElementById("btn-spot-modal-save");
  if (saveBtn) saveBtn.disabled = true;
  try {
    if (editId) {
      await spotApi(`/api/spot/transactions/${editId}`, { method: "PUT", body: JSON.stringify(payload) });
      showSpotToast("Transaksi spot diperbarui.");
    } else {
      await spotApi("/api/spot/transactions", { method: "POST", body: JSON.stringify(payload) });
      showSpotToast(`Transaksi ${side} ${symbol} berhasil dicatat.`);
    }
    closeTxModal();
    spotState.selectedSymbol = symbol;
    document.getElementById("spot-chart-symbol-input").value = symbol;
    await loadSummaryAndTransactions();
    await loadSpotChart();
  } catch (err) {
    showSpotToast(err.message, true);
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

let pendingDeleteTxId = null;
let deleteReturnFocusEl = null;

function openDeleteConfirm(txId) {
  const tx = (spotState.transactions || []).find((t) => Number(t.id) === Number(txId));
  const modal = document.getElementById("spot-del-modal");
  const detail = document.getElementById("spot-del-detail");
  if (!modal || !detail) return;
  pendingDeleteTxId = txId;
  deleteReturnFocusEl = document.activeElement;
  const rows = tx
    ? [
        ["Waktu", fmtWibDateTime(tx.executed_at)],
        ["Aset", `${tx.base_asset || ""} (${tx.symbol || ""})`],
        ["Tipe", tx.side === "BUY" ? "BUY (Beli)" : "SELL (Jual)"],
        ["Jumlah koin", `${fmtQty(tx.quantity)} ${tx.base_asset || ""}`],
        ["Total", fmtIdr(tx.total_idr)],
      ]
    : [["ID transaksi", `#${txId}`]];
  detail.innerHTML = rows.map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(String(v))}</dd>`).join("");
  modal.classList.remove("hidden");
  document.getElementById("btn-spot-del-cancel")?.focus();
}

function closeDeleteConfirm() {
  document.getElementById("spot-del-modal")?.classList.add("hidden");
  pendingDeleteTxId = null;
  if (deleteReturnFocusEl && document.contains(deleteReturnFocusEl)) deleteReturnFocusEl.focus();
  deleteReturnFocusEl = null;
}

function deleteTx(txId) {
  openDeleteConfirm(txId);
}

async function confirmDeleteTx() {
  const txId = pendingDeleteTxId;
  if (txId === null) return;
  const btn = document.getElementById("btn-spot-del-confirm");
  const cancelBtn = document.getElementById("btn-spot-del-cancel");
  if (btn) { btn.disabled = true; btn.textContent = "Menghapus…"; }
  if (cancelBtn) cancelBtn.disabled = true;
  try {
    await spotApi(`/api/spot/transactions/${txId}`, { method: "DELETE" });
    closeDeleteConfirm();
    showSpotToast(`Transaksi #${txId} dihapus.`);
    await loadSummaryAndTransactions();
    await loadSpotChart();
  } catch (err) {
    showSpotToast(err.message, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Ya, hapus"; }
    if (cancelBtn) cancelBtn.disabled = false;
  }
}

async function exportSpotCsv() {
  const symFilter = document.getElementById("spot-tx-filter-symbol")?.value || "ALL";
  const token = getAuthToken();
  try {
    const resp = await fetch(`/api/spot/transactions/export.csv?symbol=${encodeURIComponent(symFilter)}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (resp.status === 401) {
      showAuthGate();
      return;
    }
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    const disp = resp.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : "spot_transactions.csv";
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showSpotToast(`CSV diunduh: ${filename}`);
  } catch (err) {
    showSpotToast(`Gagal export CSV: ${err.message}`, true);
  }
}

function bindEvents() {
  document.getElementById("btn-spot-theme")?.addEventListener("click", () => {
    const curr = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(curr === "dark" ? "light" : "dark");
  });
  document.getElementById("btn-spot-refresh")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-spot-refresh");
    btn?.classList.add("is-spinning");
    if (btn) btn.disabled = true;
    try {
      await loadSummaryAndTransactions();
      await loadSpotChart();
      showSpotToast("Data Spot & Chart diperbarui.");
    } finally {
      btn?.classList.remove("is-spinning");
      if (btn) btn.disabled = false;
    }
  });
  document.getElementById("btn-spot-export-csv")?.addEventListener("click", exportSpotCsv);
  document.getElementById("btn-spot-add-tx")?.addEventListener("click", () => openTxModal(null, spotState.selectedSymbol));
  document.getElementById("btn-spot-modal-close")?.addEventListener("click", closeTxModal);
  document.getElementById("btn-spot-modal-cancel")?.addEventListener("click", closeTxModal);
  document.getElementById("spot-tx-form")?.addEventListener("submit", saveTxForm);
  document.getElementById("btn-spot-del-confirm")?.addEventListener("click", confirmDeleteTx);
  document.getElementById("btn-spot-del-cancel")?.addEventListener("click", closeDeleteConfirm);
  document.getElementById("btn-spot-del-close")?.addEventListener("click", closeDeleteConfirm);
  document.getElementById("spot-del-modal")?.addEventListener("click", (e) => {
    if (e.target === e.currentTarget && !document.getElementById("btn-spot-del-confirm")?.disabled) closeDeleteConfirm();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !document.getElementById("spot-del-modal")?.classList.contains("hidden")) closeDeleteConfirm();
  });

  const symInp = document.getElementById("spot-chart-symbol-input");
  const applySymbolInput = () => {
    const norm = normalizePairInput(symInp?.value || "BTCIDR");
    if (symInp) symInp.value = norm;
    if (norm !== spotState.selectedSymbol) {
      spotState.selectedSymbol = norm;
      renderAssetChips();
      loadSpotChart();
    }
  };
  symInp?.addEventListener("change", applySymbolInput);
  symInp?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      applySymbolInput();
    }
  });
  document.getElementById("spot-chart-quote-mode")?.addEventListener("change", (e) => {
    spotState.quoteMode = e.target.value;
    loadSpotChart();
  });

  const syncTfButtons = () => {
    document.querySelectorAll("#spot-chart-tf-group .spot-tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-tf") === spotState.resolution);
    });
  };
  syncTfButtons();
  document.querySelectorAll("#spot-chart-tf-group .spot-tf-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tf = btn.getAttribute("data-tf");
      if (!tf || !VALID_SPOT_TFS.has(tf) || tf === spotState.resolution) return;
      spotState.resolution = tf;
      localStorage.setItem(SPOT_TF_STORAGE_KEY, tf);
      syncTfButtons();
      loadSpotChart();
    });
  });

  const syncStyleButtons = () => {
    document.querySelectorAll("#spot-chart-style-group .spot-tf-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-chart-style") === spotState.chartStyle);
    });
  };
  syncStyleButtons();
  document.querySelectorAll("#spot-chart-style-group .spot-tf-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const style = btn.getAttribute("data-chart-style");
      if (!style || style === spotState.chartStyle) return;
      spotState.chartStyle = style === "line" ? "line" : "candle";
      localStorage.setItem(SPOT_STYLE_STORAGE_KEY, spotState.chartStyle);
      syncStyleButtons();
      rebuildSpotSeriesForStyle();
    });
  });
  document.getElementById("spot-tx-filter-symbol")?.addEventListener("change", () => {
    spotState.txPage = 1;
    renderTransactionsTable();
  });
  document.getElementById("spot-tx-filter-side")?.addEventListener("change", () => {
    spotState.txPage = 1;
    renderTransactionsTable();
  });
  document.getElementById("spot-tx-per-page")?.addEventListener("change", (e) => {
    spotState.txPageSize = Math.max(1, Number(e.target.value || 10));
    spotState.txPage = 1;
    renderTransactionsTable();
  });
  document.getElementById("btn-spot-tx-prev")?.addEventListener("click", () => {
    if (spotState.txPage > 1) {
      spotState.txPage -= 1;
      renderTransactionsTable();
    }
  });
  document.getElementById("btn-spot-tx-next")?.addEventListener("click", () => {
    spotState.txPage += 1;
    renderTransactionsTable();
  });

  // Format ribuan otomatis untuk semua input uang IDR (simulasi + modal transaksi)
  const simBuyIdrInp = document.getElementById("sim-buy-idr");
  const simBuyPxInp = document.getElementById("sim-buy-price");
  const priceInp = document.getElementById("tx-price-idr");
  const totalInp = document.getElementById("tx-total-idr");
  const feeInp = document.getElementById("tx-fee-idr");
  const qtyInp = document.getElementById("tx-quantity");

  [simBuyIdrInp, simBuyPxInp, priceInp, totalInp, feeInp].forEach(attachIdrFormatter);

  // DCA Simulator inputs
  simBuyIdrInp?.addEventListener("input", updateDcaSimulation);
  simBuyPxInp?.addEventListener("input", updateDcaSimulation);
  document.getElementById("btn-sim-clear")?.addEventListener("click", () => {
    if (simBuyIdrInp) simBuyIdrInp.value = "";
    if (simBuyPxInp) simBuyPxInp.value = "";
    updateDcaSimulation();
  });

  // Auto-calculate Qty <-> Total IDR inside Add/Edit modal
  totalInp?.addEventListener("input", () => {
    const p = parseIdrInput(priceInp.value);
    const t = parseIdrInput(totalInp.value);
    if (p > 0 && t > 0) qtyInp.value = Number((t / p).toFixed(10));
  });
  qtyInp?.addEventListener("input", () => {
    const p = parseIdrInput(priceInp.value);
    const q = Number(qtyInp.value);
    if (p > 0 && q > 0) totalInp.value = formatIdrNumberForInput(Math.round(q * p));
  });
  priceInp?.addEventListener("input", () => {
    const p = parseIdrInput(priceInp.value);
    const t = parseIdrInput(totalInp.value);
    const q = Number(qtyInp.value);
    if (p > 0 && t > 0) qtyInp.value = Number((t / p).toFixed(10));
    else if (p > 0 && q > 0) totalInp.value = formatIdrNumberForInput(Math.round(q * p));
  });

  document.getElementById("btn-tx-use-live-price")?.addEventListener("click", async () => {
    const sym = normalizePairInput(document.getElementById("tx-symbol").value);
    const assetSum = ((spotState.summary && spotState.summary.assets) || []).find((a) => a.symbol === sym);
    if (assetSum && assetSum.live_price_idr) {
      priceInp.value = formatIdrNumberForInput(assetSum.live_price_idr);
      priceInp.dispatchEvent(new Event("input"));
      return;
    }
    try {
      const ch = await spotApi(`/api/spot/chart?symbol=${encodeURIComponent(sym)}&resolution=1D&quote_mode=IDR&days=7`);
      if (ch && ch.live_price) {
        priceInp.value = formatIdrNumberForInput(ch.live_price);
        priceInp.dispatchEvent(new Event("input"));
        showSpotToast(`Harga live ${sym}: ${fmtIdr(ch.live_price)}`);
      }
    } catch (err) {
      showSpotToast(`Gagal ambil harga live ${sym}`, true);
    }
  });
}

async function bootSpotPage() {
  applyTheme(localStorage.getItem(THEME_STORAGE_KEY) || "dark");
  const token = getAuthToken();
  if (!token) {
    showAuthGate();
    return;
  }
  try {
    const me = await spotApi("/api/auth/me");
    spotState.user = me;
    const nameEl = document.getElementById("spot-user-name");
    if (nameEl) nameEl.textContent = me.username || "-";
    document.getElementById("spot-auth-gate")?.classList.add("hidden");
    document.getElementById("spot-app")?.classList.remove("hidden");
  } catch (_err) {
    showAuthGate();
    return;
  }

  bindEvents();
  await Promise.all([loadPairs(), loadSummaryAndTransactions()]);
  await loadSpotChart();
}

document.addEventListener("DOMContentLoaded", bootSpotPage);
