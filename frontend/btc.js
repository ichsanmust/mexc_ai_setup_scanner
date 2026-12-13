/* BTC Desk — tahap B1 (Regime Engine, baca saja). Desain: docs/btc_desk_plan.md */
"use strict";

const AUTH_TOKEN_KEY = "mexc_auth_token";
const THEME_STORAGE_KEY = "mexc_dash_theme";
const NEAR_LEVEL_PCT = 0.25;

const REGIME_ORDER = ["TREND_UP", "TREND_DOWN", "RANGE", "SQUEEZE", "SHOCK", "SEPI", "MIXED", "UNKNOWN"];
const REGIME_FALLBACK_LABELS = {
  TREND_UP: "Tren naik",
  TREND_DOWN: "Tren turun",
  RANGE: "Range / sideways",
  SQUEEZE: "Squeeze",
  SHOCK: "Shock",
  SEPI: "Market sepi",
  MIXED: "Transisi / mixed",
  UNKNOWN: "Data belum cukup",
};
const BIAS_LABELS = { BULLISH: "Bullish", BEARISH: "Bearish", NEUTRAL: "Netral" };
const VOL_LABELS = { LOW: "Rendah", NORMAL: "Normal", ELEVATED: "Tinggi", EXTREME: "Ekstrem" };

const state = {
  regime: null,
  regimeLabels: REGIME_FALLBACK_LABELS,
  histHours: 24,
  gateHours: 24,
  ws: null,
  wsTimer: null,
};

/* ---------- util ---------- */
const $ = (id) => document.getElementById(id);

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function parseUtc(iso) {
  if (!iso) return null;
  const s = String(iso);
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? s : s + "Z");
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

/** Jam lokal dengan titik dua (11:21), plus tanggal bila bukan hari ini. */
function fmtTime(d, withDate = false) {
  if (!d || isNaN(d)) return "-";
  const t = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  if (!withDate) return t;
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return t;
  return `${pad2(d.getDate())}/${pad2(d.getMonth() + 1)} ${t}`;
}

function fmtAgo(d) {
  if (!d) return "-";
  const min = Math.max(0, Math.round((Date.now() - d.getTime()) / 60000));
  if (min < 1) return "baru saja";
  if (min < 60) return `${min} menit lalu`;
  const h = Math.floor(min / 60);
  return `${h} jam ${min % 60} menit lalu`;
}

function fmtNum(v, digits = 0) {
  if (v === null || v === undefined || isNaN(v)) return "-";
  return Number(v).toLocaleString("id-ID", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function fmtPct(v, digits = 2, signed = true) {
  if (v === null || v === undefined || isNaN(v)) return "-";
  const n = Number(v);
  const s = n.toLocaleString("id-ID", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return (signed && n > 0 ? "+" : "") + s + "%";
}

function regimeLabel(r) {
  return state.regimeLabels[r] || REGIME_FALLBACK_LABELS[r] || r || "-";
}

function chip(text, cls = "", title = "") {
  return `<span class="ui-chip ${cls}"${title ? ` title="${esc(title)}"` : ""}><span class="dot"></span>${esc(text)}</span>`;
}

function toast(msg, isError = false) {
  const el = $("bd-toast");
  el.textContent = msg;
  el.classList.toggle("error", Boolean(isError));
  el.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove("show"), 3200);
}

/* ---------- API ---------- */
function getToken() {
  return localStorage.getItem(AUTH_TOKEN_KEY) || "";
}

function goLogin() {
  $("bd-app").classList.add("hidden");
  location.replace("/?next=" + encodeURIComponent(location.pathname));
}

async function api(path, opts = {}) {
  const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const resp = await fetch(path, Object.assign({}, opts, { headers }));
  if (resp.status === 401) {
    goLogin();
    throw new Error("Sesi login berakhir.");
  }
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch (_e) {
    data = text;
  }
  if (!resp.ok) throw new Error(String((data && data.detail) || `HTTP ${resp.status}`));
  return data;
}

/* ---------- tema ---------- */
const SUN_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line></svg>`;
const MOON_ICON_SVG = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path></svg>`;

function applyTheme(theme) {
  const isDark = theme === "dark";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  localStorage.setItem(THEME_STORAGE_KEY, isDark ? "dark" : "light");
  const btn = $("btn-bd-theme");
  btn.innerHTML = isDark ? SUN_ICON_SVG : MOON_ICON_SVG;
  btn.title = isDark ? "Ganti ke mode terang" : "Ganti ke mode gelap";
  btn.setAttribute("aria-label", btn.title);
}

/* ---------- render: kondisi ---------- */
function renderFreshness() {
  const latest = state.regime && state.regime.latest;
  const el = $("bd-fresh-chip");
  if (!latest) {
    el.className = "ui-chip";
    el.innerHTML = '<span class="dot"></span><span>Belum ada data</span>';
    return;
  }
  const at = parseUtc(latest.computed_at);
  const fresh = state.regime.fresh;
  el.className = "ui-chip " + (fresh ? "is-ok" : "is-warn");
  el.title = fresh
    ? `Dihitung ${fmtTime(at, true)}. Diperbarui tiap candle 15 menit ditutup.`
    : `Snapshot lebih tua dari ${state.regime.fresh_max_minutes} menit: Gerbang Regime memakai filter lama sampai data segar lagi.`;
  el.innerHTML = `<span class="dot"></span><span>${fresh ? "Segar" : "Basi"} · ${esc(fmtAgo(at))}</span>`;
}

function renderCondition() {
  const s = state.regime && state.regime.latest;
  $("bd-cond-empty").classList.toggle("hidden", Boolean(s));
  $("bd-cond-body").classList.toggle("hidden", !s);
  renderFreshness();
  if (!s) return;

  $("bd-price").textContent = fmtNum(s.price, 1);
  const chg = Number(s.change_24h_pct);
  const chgEl = $("bd-chg");
  chgEl.textContent = isNaN(chg) ? "-" : `${fmtPct(chg)} 24 jam`;
  chgEl.className = "bd-chg " + (chg > 0 ? "bd-up" : chg < 0 ? "bd-down" : "");

  const sess = s.session || {};
  const chips = [chip(regimeLabel(s.regime), `rg-${s.regime}`, "Regime BTC saat ini")];
  chips.push(chip(`Sesi ${sess.label || "-"}`, "is-info", "Sesi pasar (UTC): Asia 00:00–07:00, London 07:00–13:30, New York 13:30–21:00, Akhir US 21:00–24:00"));
  if (sess.weekend) chips.push(chip("Akhir pekan", "is-quiet"));
  if (s.shock) chips.push(chip(`BTC Radar ${s.shock.direction} ${fmtPct(s.shock.move_pct)}`, "is-warn", s.shock.reason || ""));
  if (s.funding_extreme) chips.push(chip("Funding ekstrem", "is-warn"));
  $("bd-chips").innerHTML = chips.join("");

  $("bd-bias").textContent = BIAS_LABELS[s.bias] || s.bias || "-";
  $("bd-htf-bias").textContent = `Swing (4j): ${BIAS_LABELS[s.htf_bias] || s.htf_bias || "-"}`;
  $("bd-vol").textContent = VOL_LABELS[s.volatility_state] || s.volatility_state || "-";
  $("bd-vol-sub").textContent =
    s.vol_percentile == null ? "persentil: -" : `persentil ${fmtNum(s.vol_percentile)} (30 hari) · ATR 1j ${fmtPct(s.atr_1h_pct, 2, false)}`;
  $("bd-funding").textContent = fmtPct(s.funding_rate_pct, 4);
  $("bd-funding-sub").textContent = s.funding_extreme ? "ekstrem (≥ 0,05%)" : "normal";
  $("bd-oi").textContent = s.open_interest ? `${fmtNum(s.open_interest)} kontrak` : "-";
  const oiParts = [];
  if (s.oi_chg_1h_pct != null) oiParts.push(`1j ${fmtPct(s.oi_chg_1h_pct)}`);
  if (s.oi_chg_4h_pct != null) oiParts.push(`4j ${fmtPct(s.oi_chg_4h_pct)}`);
  $("bd-oi-sub").textContent = oiParts.length ? oiParts.join(" · ") : "perubahan muncul setelah ±1 jam data";

  $("bd-reasons").innerHTML = (s.regime_reasons || []).map((r) => `<li>${esc(r)}</li>`).join("");

  const styles = s.styles || {};
  $("bd-styles").innerHTML = ["SCALP", "INTRADAY", "SWING"]
    .filter((k) => styles[k])
    .map((k) => {
      const st = styles[k];
      return `<div class="bd-style">
        <div class="bd-style-name">${esc(st.label || k)}</div>
        <div>${chip(st.regime || "-", "")}</div>
        <div class="bd-style-sum">${esc(st.summary || "")}</div>
      </div>`;
    })
    .join("");
}

/* ---------- render: level ---------- */
function renderLevels() {
  const s = state.regime && state.regime.latest;
  const box = $("bd-levels");
  if (!s || !Array.isArray(s.levels) || !s.levels.length) {
    box.innerHTML = '<div class="bd-empty">Level kunci belum tersedia.</div>';
    return;
  }
  const rows = [];
  let priceShown = false;
  const priceRow = `<div class="bd-level is-price"><span class="bd-level-name">Harga sekarang</span><span class="bd-level-price">${fmtNum(s.price, 1)}</span><span class="bd-level-dist">—</span></div>`;
  for (const lv of s.levels) {
    if (!priceShown && lv.price <= s.price) {
      rows.push(priceRow);
      priceShown = true;
    }
    const near = lv.dist_pct != null && Math.abs(lv.dist_pct) <= NEAR_LEVEL_PCT;
    rows.push(`<div class="bd-level${near ? " is-near" : ""}">
      <span class="bd-level-name">${near ? "⚠ " : ""}${esc(lv.label)}</span>
      <span class="bd-level-price">${fmtNum(lv.price, 1)}</span>
      <span class="bd-level-dist">${fmtPct(lv.dist_pct)}</span>
    </div>`);
  }
  if (!priceShown) rows.push(priceRow);
  box.innerHTML = rows.join("");
}

/* ---------- render: riwayat ---------- */
function renderHistory() {
  const hist = (state.regime && state.regime.history) || [];
  const tl = $("bd-timeline");
  if (!hist.length) {
    tl.innerHTML = "";
    $("bd-axis-start").textContent = "-";
    $("bd-axis-end").textContent = "-";
    $("bd-legend").innerHTML = '<span class="ui-muted" style="font-size: var(--ui-fs-sm);">Belum ada riwayat.</span>';
    return;
  }
  const end = Date.now();
  const start = end - state.histHours * 3600 * 1000;
  const segs = [];
  for (let i = 0; i < hist.length; i++) {
    const from = Math.max(start, parseUtc(hist[i].computed_at).getTime());
    const to = i + 1 < hist.length ? parseUtc(hist[i + 1].computed_at).getTime() : end;
    if (to <= from) continue;
    const last = segs[segs.length - 1];
    if (last && last.regime === hist[i].regime) last.to = to;
    else segs.push({ regime: hist[i].regime, from, to });
  }
  const firstFrom = segs.length ? segs[0].from : end;
  const gap = firstFrom - start;
  const total = end - start;
  const parts = [];
  if (gap > 0) parts.push(`<span style="flex: ${gap / total}; background: transparent;" title="Belum ada data"></span>`);
  for (const sg of segs) {
    parts.push(
      `<span class="rg-bar-${esc(sg.regime)}" style="flex: ${(sg.to - sg.from) / total};" title="${esc(regimeLabel(sg.regime))}: ${fmtTime(new Date(sg.from), true)}–${fmtTime(new Date(sg.to), true)}"></span>`
    );
  }
  tl.innerHTML = parts.join("");
  $("bd-axis-start").textContent = fmtTime(new Date(start), true);
  $("bd-axis-end").textContent = "sekarang";

  const durations = {};
  for (const sg of segs) durations[sg.regime] = (durations[sg.regime] || 0) + (sg.to - sg.from);
  const covered = Object.values(durations).reduce((a, b) => a + b, 0) || 1;
  $("bd-legend").innerHTML = REGIME_ORDER.filter((r) => durations[r])
    .map((r) => chip(`${regimeLabel(r)} ${Math.round((durations[r] / covered) * 100)}%`, `rg-${r}`))
    .join("");
}

/* ---------- render: gerbang bayangan ---------- */
function renderGate(g) {
  const st = (g && g.settings) || (state.regime && state.regime.settings) || {};
  const src = st.btc_filter_source || "LEGACY";
  const srcChip = $("bd-source-chip");
  srcChip.className = "ui-chip " + (src === "REGIME" ? "is-warn" : "is-info");
  srcChip.innerHTML = `<span class="dot"></span>Sumber filter: ${src === "REGIME" ? "Regime Engine" : "Lama (F4/F6)"} · ${esc(st.btc_alignment_mode || "SOFT")}`;
  $("bd-gate-note").innerHTML =
    src === "REGIME"
      ? "Gerbang Regime <strong>sedang dipakai</strong> scanner alt menggantikan F4/F6 (kembali ke filter lama otomatis bila snapshot basi). Tabel tetap membandingkan keduanya."
      : "Mode bayangan: scanner alt tetap memakai filter BTC lama. Setiap setup alt LONG/SHORT dicatat apa yang <strong>akan</strong> diputuskan Gerbang Regime. Ganti sumber di Settings Scanner → <em>Sumber Filter BTC</em>, sebaiknya saat memulai epoch paper baru.";

  if (!g) return;
  $("bd-k-compared").textContent = fmtNum(g.compared);
  $("bd-k-nodata").textContent = g.no_data ? `${fmtNum(g.no_data)} tanpa snapshot regime` : "semua punya snapshot";
  $("bd-k-same").textContent = fmtNum(g.same);
  $("bd-k-same-pct").textContent = g.compared ? `${Math.round((g.same / g.compared) * 100)}% dari dibandingkan` : "-";
  $("bd-k-diff").textContent = fmtNum(g.different);
  $("bd-k-stricter").textContent = fmtNum(g.regime_stricter);
  $("bd-k-looser").textContent = fmtNum(g.regime_looser);

  const body = $("bd-diff-body");
  if (!g.diffs || !g.diffs.length) {
    body.innerHTML = `<tr><td colspan="6" class="bd-empty">${
      g.compared ? "Tidak ada perbedaan keputusan pada rentang ini." : "Belum ada setup alt LONG/SHORT yang dinilai scanner pada rentang ini."
    }</td></tr>`;
    return;
  }
  const verdict = (v) => (v === "PASS" ? chip("Lolos", "is-ok") : v === "REJECT" ? chip("Tolak", "is-err") : chip(v, ""));
  body.innerHTML = g.diffs
    .map(
      (d) => `<tr>
        <td data-label="Waktu" class="ui-num"><div>${fmtTime(parseUtc(d.created_at), true)}</div></td>
        <td data-label="Pair"><div><strong>${esc(d.symbol)}</strong></div></td>
        <td data-label="Strategi"><div>${esc(d.strategy)}<div class="bd-reason">conf ${esc(d.confidence)}${d.regime ? ` · BTC ${esc(regimeLabel(d.regime))}` : ""}</div></div></td>
        <td data-label="Arah"><div><span class="bd-side-${esc(d.decision)}">${esc(d.decision)}</span></div></td>
        <td data-label="Filter lama"><div>${verdict(d.legacy_verdict)}<div class="bd-reason">${esc(d.legacy_reason)}</div></div></td>
        <td data-label="Gerbang regime"><div>${verdict(d.regime_verdict)}<div class="bd-reason">${esc(d.regime_reason)}</div></div></td>
      </tr>`
    )
    .join("");
}

/* ---------- load ---------- */
async function loadRegime() {
  const data = await api(`/api/btc/regime?hours=${state.histHours}`);
  state.regime = data;
  if (data.regime_labels) state.regimeLabels = Object.assign({}, REGIME_FALLBACK_LABELS, data.regime_labels);
  renderCondition();
  renderLevels();
  renderHistory();
}

async function loadGate() {
  const g = await api(`/api/btc/gate-shadow?hours=${state.gateHours}&limit=100`);
  renderGate(g);
}

async function loadAll() {
  const results = await Promise.allSettled([loadRegime(), loadGate()]);
  const failed = results.find((r) => r.status === "rejected");
  if (failed) toast(failed.reason.message || "Gagal memuat data BTC Desk", true);
}

async function refreshNow() {
  const btn = $("btn-bd-refresh");
  btn.disabled = true;
  btn.classList.add("is-spinning");
  try {
    await api("/api/btc/regime/refresh", { method: "POST" });
    await loadRegime();
    toast("Regime BTC dihitung ulang.");
  } catch (e) {
    toast(e.message || "Gagal menghitung ulang regime", true);
  } finally {
    btn.disabled = false;
    btn.classList.remove("is-spinning");
  }
}

function bindRange(groupId, key, loader) {
  const group = $(groupId);
  group.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-hours]");
    if (!btn) return;
    state[key] = Number(btn.dataset.hours);
    group.querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b === btn)));
    loader().catch((e) => toast(e.message, true));
  });
}

/* ---------- WebSocket ---------- */
function connectWs() {
  const token = getToken();
  if (!token) return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws/events?token=${encodeURIComponent(token)}`);
  state.ws = ws;
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      const type = msg.type || msg.event;
      if (type === "btc_regime_updated") loadRegime().catch(() => {});
      else if (type === "config_updated") loadGate().catch(() => {});
      else if (type === "setups_updated") loadGate().catch(() => {});
    } catch (_e) {}
  };
  ws.onclose = (ev) => {
    if (state.ws !== ws) return;
    if (ev && ev.code === 4401) return goLogin();
    clearTimeout(state.wsTimer);
    state.wsTimer = setTimeout(connectWs, 5000);
  };
  ws.onerror = () => {
    try {
      ws.close();
    } catch (_e) {}
  };
}

/* ---------- boot ---------- */
async function boot() {
  applyTheme(document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark");
  if (!getToken()) return goLogin();
  try {
    await api("/api/auth/me");
  } catch (_e) {
    return;
  }
  $("bd-app").classList.remove("hidden");
  $("btn-bd-theme").addEventListener("click", () =>
    applyTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark")
  );
  $("btn-bd-refresh").addEventListener("click", refreshNow);
  bindRange("bd-hist-range", "histHours", loadRegime);
  bindRange("bd-gate-range", "gateHours", loadGate);
  await loadAll();
  connectWs();
  setInterval(renderFreshness, 30000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") loadAll();
  });
}

document.addEventListener("DOMContentLoaded", boot);
