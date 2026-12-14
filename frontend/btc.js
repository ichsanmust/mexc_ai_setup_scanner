/* BTC Desk — B1 Regime Engine (baca saja) + B2 Detektor Playbook (sinyal saja). Desain: docs/btc_desk_plan.md */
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
  pb: { summary: null, source: "LIVE", filter: "", items: [], total: 0, pageSize: 50 },
  t1p: { summary: null, filter: "", items: [], total: 0, pageSize: 50 },
};

const PB_LABELS = { P1: "Sweep & Reclaim", P2: "Trend Pullback", P3: "Squeeze Breakout & Retest" };
const PB_STATUS_CLS = { LOLOS: "is-ok", GAGAL: "is-err", EVALUASI: "is-info" };
const OUTCOME_LABELS = {
  TP: "TP",
  SL: "SL",
  BE: "BE",
  TRAIL: "Trailing",
  TIME: "Waktu habis",
  TP1_BE: "TP1 → BE",
  TP1_TRAIL: "TP1 → trailing",
  TP1_SL: "TP1 → SL",
};
const T1P_LABELS = { T1: "T1 tanpa filter", T1A: "T1 + ADX ≥ 20" };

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

/* ---------- render: playbook (B2) ---------- */
function fmtR(v, digits = 2) {
  if (v === null || v === undefined || isNaN(v)) return "-";
  const n = Number(v);
  return `<span class="${n > 0 ? "pb-pos" : n < 0 ? "pb-neg" : ""}">${n > 0 ? "+" : ""}${n.toFixed(digits).replace(".", ",")}R</span>`;
}

/** Run replay terbaru per sampel; utamakan yang memakai versi parameter live. */
function pickRuns(summary) {
  const runs = (summary && summary.replay_runs) || [];
  const pv = summary && summary.param_version;
  const pick = (sample) => runs.find((r) => r.sample === sample && r.param_version === pv) || runs.find((r) => r.sample === sample) || null;
  return { IN: pick("IN"), OUT: pick("OUT") };
}

function metricCols(stat) {
  if (!stat || !stat.signals) return ["-", "-", "-", "-", "-", "-", "-"];
  if (!stat.n) return [fmtNum(0), stat.fill_rate == null ? "-" : `${fmtNum(stat.fill_rate, 0)}%`, "-", "-", "-", "-", "-"];
  return [
    fmtNum(stat.n),
    stat.fill_rate == null ? "-" : `${fmtNum(stat.fill_rate, 0)}%`,
    stat.per_day == null ? "-" : fmtNum(stat.per_day, 2),
    stat.win_rate == null ? "-" : `${fmtNum(stat.win_rate, 0)}%`,
    fmtR(stat.avg_r),
    stat.pf == null ? "-" : fmtNum(stat.pf, 2),
    fmtR(stat.max_dd_r, 1),
  ];
}

function renderPlaybookCards() {
  const sm = state.pb.summary;
  if (!sm) return;
  const runs = pickRuns(sm);
  const cols = [
    { key: "IN", label: "In-sample", stats: runs.IN && runs.IN.summary },
    { key: "OUT", label: "Out-of-sample", stats: runs.OUT && runs.OUT.summary },
    { key: "LIVE", label: "Live", stats: sm.live },
  ];
  const rows = ["Trade terisi", "Order terisi", "Per hari", "Win rate", "Rata-rata R", "PF", "Maks DD"];
  $("pb-cards").innerHTML = Object.keys(PB_LABELS)
    .map((pb) => {
      const st = (sm.playbook_status || {})[pb] || {};
      const vals = cols.map((c) => metricCols(c.stats && c.stats.playbooks && c.stats.playbooks[pb]));
      const openLive = ((sm.live && sm.live.open) || []).filter((o) => o.playbook === pb).length;  // menunggu isi + berjalan
      return `<div class="pb-card">
        <div class="pb-card-head">
          <span class="pb-card-title">${pb} · ${esc(PB_LABELS[pb])}</span>
          ${chip(st.status || "EVALUASI", PB_STATUS_CLS[st.status] || "", st.note || "")}
        </div>
        <table class="pb-metrics">
          <thead><tr><th></th>${cols.map((c) => `<th>${c.label}</th>`).join("")}</tr></thead>
          <tbody>${rows.map((label, i) => `<tr><td>${label}</td>${vals.map((v) => `<td>${v[i]}</td>`).join("")}</tr>`).join("")}</tbody>
        </table>
        <div class="pb-card-note">${esc(st.note || "")}${openLive ? `${st.note ? " · " : ""}${openLive} kandidat live masih berjalan` : ""}</div>
      </div>`;
    })
    .join("");

  const agg = [];
  for (const c of cols) {
    const a = c.stats && c.stats.all;
    const b = c.stats && c.stats.with_b3_brakes;
    agg.push(`<div class="bd-stat"><div class="bd-stat-label">Gabungan · ${c.label}</div><div class="bd-stat-value">${a && a.n ? fmtR(a.avg_r) : "-"}</div><div class="bd-stat-sub">${a && a.n ? `${fmtNum(a.n)} kandidat · PF ${a.pf == null ? "-" : fmtNum(a.pf, 2)} · total ${fmtNum(a.total_r, 1)}R` : "belum ada data"}</div></div>`);
    if (c.key === "OUT") {
      agg.push(`<div class="bd-stat" title="Simulasi kasar rem B3: 1 posisi sekaligus, cooldown 45 menit setelah SL, stop harian −3R, maks 6/hari"><div class="bd-stat-label">OOS + rem B3</div><div class="bd-stat-value">${b && b.n ? fmtR(b.avg_r) : "-"}</div><div class="bd-stat-sub">${b && b.n ? `${fmtNum(b.n)} trade · PF ${b.pf == null ? "-" : fmtNum(b.pf, 2)} · DD ${fmtNum(b.max_dd_r, 1)}R` : "-"}</div></div>`);
    }
  }
  $("pb-agg").innerHTML = agg.join("");

  const pvChip = $("pb-pv-chip");
  pvChip.className = "ui-chip is-info";
  pvChip.innerHTML = `<span class="dot"></span>${esc(sm.param_version || "-")}`;
  const tg = $("pb-toggle");
  tg.textContent = sm.enabled ? "Detektor live: ON" : "Detektor live: OFF";
  tg.classList.toggle("ui-btn-primary", !sm.enabled);

  const sel = $("pb-source");
  const opts = [`<option value="LIVE">Kandidat live</option>`];
  for (const r of sm.replay_runs || []) {
    opts.push(`<option value="run:${r.id}">Replay #${r.id} · ${r.sample === "IN" ? "in-sample" : "out-of-sample"} ${esc(r.period_start)}→${esc(r.period_end)} · ${esc(r.param_version)}</option>`);
  }
  sel.innerHTML = opts.join("");
  if (![...sel.options].some((o) => o.value === state.pb.source)) state.pb.source = "LIVE";
  sel.value = state.pb.source;
}

function renderCandidates() {
  const body = $("pb-body");
  const items = state.pb.items;
  $("pb-count").textContent = `${fmtNum(items.length)} dari ${fmtNum(state.pb.total)} kandidat`;
  $("pb-more").classList.toggle("hidden", items.length >= state.pb.total);
  if (!items.length) {
    body.innerHTML = `<tr><td colspan="9" class="bd-empty">${
      state.pb.source === "LIVE" ? "Belum ada kandidat live. Detektor memeriksa tiap candle 5m ditutup." : "Run ini tidak punya kandidat untuk filter tersebut."
    }</td></tr>`;
    return;
  }
  body.innerHTML = items
    .map((c) => {
      const target = [c.tp1 != null ? `TP1 ${fmtNum(c.tp1, 1)}` : "", c.tp2 != null ? `${c.playbook === "P3" ? "Batas" : "TP"} ${fmtNum(c.tp2, 1)}` : ""].filter(Boolean).join("<br>");
      let result;
      if (c.status === "PENDING") result = chip("Menunggu isi", "is-quiet", "Order limit belum tersentuh harga");
      else if (c.status === "OPEN") result = chip("Berjalan", "is-info");
      else if (c.status === "NO_FILL") result = chip("Tidak terisi", "", "Limit kedaluwarsa atau harga lari ke target tanpa retest");
      else result = chip(OUTCOME_LABELS[c.outcome] || c.outcome || "-", c.r_net > 0 ? "is-ok" : c.r_net < 0 ? "is-err" : "");
      return `<tr>
        <td data-label="Waktu" class="ui-num"><div>${fmtTime(parseUtc(c.detected_at), true)}</div></td>
        <td data-label="Playbook"><div><strong>${esc(c.playbook)}</strong> ${esc(PB_LABELS[c.playbook] || "")}<div class="bd-reason">${esc(c.reason || "")}</div></div></td>
        <td data-label="Arah"><div><span class="bd-side-${esc(c.side)}">${esc(c.side)}</span></div></td>
        <td data-label="Regime"><div>${c.regime ? chip(regimeLabel(c.regime), `rg-${c.regime}`) : "-"}</div></td>
        <td data-label="Entry" class="ui-num"><div>${fmtNum(c.entry, 1)}<div class="bd-reason">${c.entry_type === "LIMIT" ? "limit" : "market"}${c.filled_at ? ` · terisi ${fmtTime(parseUtc(c.filled_at), true)}` : ""}</div></div></td>
        <td data-label="SL" class="ui-num"><div>${fmtNum(c.sl, 1)}<div class="bd-reason">${fmtPct(c.sl_pct, 2, false)}</div></div></td>
        <td data-label="Target" class="ui-num"><div>${target || "-"}</div></td>
        <td data-label="Hasil"><div>${result}${c.exit_at ? `<div class="bd-reason">${fmtTime(parseUtc(c.exit_at), true)}</div>` : ""}</div></td>
        <td data-label="R" class="ui-num"><div>${c.status === "OPEN" ? `<span class="ui-muted">MFE ${fmtNum(c.mfe_r, 2)}</span>` : c.r_net == null ? "-" : fmtR(c.r_net)}</div></td>
      </tr>`;
    })
    .join("");
}

/* ---------- Paper T1 ---------- */
function fmtTs(ts, withDate = true) {
  return ts ? fmtTime(new Date(Number(ts) * 1000), withDate) : "-";
}

function sparkline(curve, capital) {
  if (!curve || !curve.length) return `<svg class="t1p-spark" aria-hidden="true"></svg>`;
  const vals = [capital].concat(curve.map((p) => p.equity));
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  const span = hi - lo || 1;
  const pts = vals.map((v, i) => `${((i / Math.max(1, vals.length - 1)) * 100).toFixed(2)},${(30 - ((v - lo) / span) * 28 - 1).toFixed(2)}`).join(" ");
  const base = (30 - ((capital - lo) / span) * 28 - 1).toFixed(2);
  return `<svg class="t1p-spark" viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label="Kurva equity virtual"><line x1="0" x2="100" y1="${base}" y2="${base}"></line><polyline points="${pts}"></polyline></svg>`;
}

function renderT1PaperCards() {
  const sm = state.t1p.summary;
  if (!sm) return;
  const toggle = $("t1p-toggle");
  toggle.textContent = sm.enabled ? "Aktif" : "Mati";
  toggle.classList.toggle("is-ok", !!sm.enabled);
  $("t1p-start").textContent = sm.start_ts ? `Mulai ${fmtTs(sm.start_ts)} · ${fmtNum(sm.days || 0, 1)} hari` : "Belum mulai";
  const st = sm.status || {};
  const adx = st.adx || {};
  const parity = (st.parity_issues || []).length;
  const statusBits = [
    st.updated_at ? `Diproses ${fmtAgo(new Date(st.updated_at * 1000))}` : "Belum pernah diproses",
    st.last_bar_ts ? `candle 5m terakhir ${fmtTs(st.last_bar_ts + 300)}` : "",
    adx.value != null ? chip(`ADX 4h ${fmtNum(adx.value, 1)}`, adx.value >= adx.min ? "is-ok" : "is-quiet", `Filter T1+ADX membuka order bila ADX ≥ ${adx.min}`) : "",
    st.funding_events != null ? `funding ${fmtNum(st.funding_events)} event` : "",
    st.gaps_5m || st.gaps_4h ? chip(`Celah data 5m ${st.gaps_5m || 0} · 4h ${st.gaps_4h || 0}`, "is-warn") : "",
    parity ? chip(`${parity} selisih paritas`, "is-err", "Hasil putar ulang berbeda dengan jurnal; cek log server") : st.updated_at ? chip("Paritas OK", "is-ok") : "",
  ].filter(Boolean);
  $("t1p-status").innerHTML = statusBits.join(" · ");

  $("t1p-cards").innerHTML = ["T1", "T1A"]
    .map((v) => {
      const d = (sm.variants || {})[v];
      if (!d) return "";
      const s = d.stats || {};
      const e = d.expected || {};
      const ev = d.evaluation || {};
      const op = d.open;
      const armed = d.armed;
      let posHtml;
      if (op) {
        posHtml = `<div class="t1p-pos"><strong class="bd-side-${esc(op.side)}">${esc(op.side)}</strong> berjalan sejak ${fmtTime(parseUtc(op.filled_at), true)} · ${op.r_open == null ? "-" : fmtR(op.r_open)}
          <div class="t1p-pos-grid">
            <div><span>Entry</span>${fmtNum(op.entry, 1)}</div>
            <div><span>SL</span>${fmtNum(op.sl, 1)}</div>
            <div><span>TP 5R</span>${fmtNum(op.tp, 1)}</div>
            <div><span>Batas</span>${fmtTs(op.expires_ts)}</div>
          </div></div>`;
      } else if (armed) {
        posHtml = `<div class="t1p-pos">Menunggu breakout · order stop terpasang
          <div class="t1p-pos-grid">
            <div><span>Buy stop</span>${armed.long_stop == null ? '<span class="ui-muted">diblokir</span>' : fmtNum(armed.long_stop, 1)}</div>
            <div><span>Sell stop</span>${armed.short_stop == null ? '<span class="ui-muted">diblokir</span>' : fmtNum(armed.short_stop, 1)}</div>
            <div><span>Risiko/unit</span>${fmtNum(armed.risk, 1)}</div>
            <div><span>Status</span>${armed.long_stop == null && armed.short_stop == null ? "Filter ADX menahan" : "Siap"}</div>
          </div></div>`;
      } else {
        posHtml = `<div class="t1p-pos ui-muted">Belum ada order terpasang (menunggu candle 4h tertutup pertama).</div>`;
      }
      const row = (label, actual, expected) => `<tr><td>${label}</td><td>${actual}</td><td class="ui-muted">${expected}</td></tr>`;
      const pct = Math.min(100, ((s.n || 0) / (ev.min_trades || 30)) * 100);
      const evalText = ev.ready
        ? ev.passed ? chip("Lolos kriteria", "is-ok") : chip("Belum lolos kriteria", "is-err")
        : `${fmtNum(s.n || 0)} / ${fmtNum(ev.min_trades || 30)} trade menuju evaluasi`;
      const eqChange = sm.capital ? ((d.equity - sm.capital) / sm.capital) * 100 : 0;
      return `<div class="pb-card">
        <div class="pb-card-head"><div class="pb-card-title">${esc(d.label || T1P_LABELS[v])}</div><span class="ui-chip" title="Versi parameter">${esc(d.param_version || "")}</span></div>
        ${posHtml}
        <table class="pb-metrics">
          <thead><tr><th></th><th>Paper</th><th>Backtest</th></tr></thead>
          <tbody>
            ${row("Trade", fmtNum(s.n || 0), "")}
            ${row("Trade/bulan", s.trades_per_month == null ? "-" : fmtNum(s.trades_per_month, 1), fmtNum(e.trades_per_month, 1))}
            ${row("Win rate", s.n ? `${fmtNum(s.win_rate, 0)}%` : "-", `${fmtNum(e.win_rate, 0)}%`)}
            ${row("Rata-rata R", s.n ? fmtR(s.avg_r) : "-", fmtR(e.avg_r))}
            ${row("Profit factor", s.pf == null ? "-" : fmtNum(s.pf, 2), fmtNum(e.pf, 2))}
            ${row("Total R", s.n ? fmtR(s.total_r, 1) : "-", "")}
            ${row("Maks drawdown", s.n ? fmtR(s.max_dd_r, 1) : "-", fmtR(e.max_dd_r, 1))}
            ${row("Kalah beruntun", s.n ? fmtNum(s.max_losing_streak || 0) : "-", "")}
          </tbody>
        </table>
        <div class="t1p-equity"><div><div class="ui-muted" style="font-size: var(--ui-fs-xs);">Equity virtual (${fmtNum(sm.risk_pct, 1)}%/trade)</div><strong>${fmtNum(d.equity, 2)} USDT</strong> <span class="${eqChange > 0 ? "pb-pos" : eqChange < 0 ? "pb-neg" : ""}">${eqChange > 0 ? "+" : ""}${fmtNum(eqChange, 1)}%</span></div>${sparkline(d.equity_curve, sm.capital)}</div>
        <div class="t1p-eval" title="Progres menuju evaluasi"><div style="width:${pct.toFixed(1)}%"></div></div>
        <div class="pb-card-note">${evalText}. Kriteria: ≥ ${fmtNum(ev.min_trades || 30)} trade, PF ≥ ${fmtNum(ev.min_pf || 1.1, 1)} dan rata-rata R &gt; 0.</div>
      </div>`;
    })
    .join("");
}

function renderT1PaperTrades() {
  const body = $("t1p-body");
  const items = state.t1p.items;
  $("t1p-count").textContent = `${fmtNum(items.length)} dari ${fmtNum(state.t1p.total)} trade`;
  $("t1p-more").classList.toggle("hidden", items.length >= state.t1p.total);
  if (!items.length) {
    body.innerHTML = `<tr><td colspan="9" class="bd-empty">Belum ada trade paper. Breakout kanal 55 candle 4h rata-rata ±4–5 kali per bulan.</td></tr>`;
    return;
  }
  body.innerHTML = items
    .map((t) => {
      let result;
      if (t.status === "OPEN") result = chip("Berjalan", "is-info");
      else if (t.status === "VOID") result = chip("Batal (paritas)", "is-warn", "Posisi hilang dari hasil putar ulang");
      else result = chip(OUTCOME_LABELS[t.outcome] || t.outcome || "-", t.r_net > 0 ? "is-ok" : t.r_net < 0 ? "is-err" : "");
      const costs = t.status === "CLOSED" && t.fee_r != null
        ? `<div class="bd-reason">kotor ${fmtNum(t.r_gross, 2)} · biaya ${fmtNum(-t.fee_r, 2)} · funding ${fmtNum(-(t.funding_r || 0), 3)}</div>`
        : "";
      return `<tr>
        <td data-label="Terisi" class="ui-num"><div>${fmtTime(parseUtc(t.filled_at), true)}</div></td>
        <td data-label="Varian"><div><strong>${esc(t.variant)}</strong> <span class="ui-muted">${esc(T1P_LABELS[t.variant] || "")}</span></div></td>
        <td data-label="Arah"><div><span class="bd-side-${esc(t.side)}">${esc(t.side)}</span></div></td>
        <td data-label="Entry" class="ui-num"><div>${fmtNum(t.entry, 1)}<div class="bd-reason">order stop</div></div></td>
        <td data-label="SL" class="ui-num"><div>${fmtNum(t.sl, 1)}<div class="bd-reason">${fmtPct(t.sl_pct, 2, false)}</div></div></td>
        <td data-label="TP" class="ui-num"><div>${t.tp == null ? "-" : fmtNum(t.tp, 1)}</div></td>
        <td data-label="Keluar" class="ui-num"><div>${t.exit_price == null ? "-" : fmtNum(t.exit_price, 1)}${t.exit_at ? `<div class="bd-reason">${fmtTime(parseUtc(t.exit_at), true)}</div>` : ""}</div></td>
        <td data-label="Hasil"><div>${result}</div></td>
        <td data-label="R" class="ui-num"><div>${t.status === "OPEN" ? (t.r_open == null ? "-" : fmtR(t.r_open)) : t.r_net == null ? "-" : fmtR(t.r_net)}${costs}</div></td>
      </tr>`;
    })
    .join("");
}

async function loadT1PaperTrades(reset = true) {
  const offset = reset ? 0 : state.t1p.items.length;
  const q = new URLSearchParams({ limit: String(state.t1p.pageSize), offset: String(offset) });
  if (state.t1p.filter) q.set("variant", state.t1p.filter);
  const data = await api(`/api/btc/t1-paper/trades?${q}`);
  state.t1p.items = reset ? data.items : state.t1p.items.concat(data.items);
  state.t1p.total = data.total;
  renderT1PaperTrades();
}

async function loadT1Paper() {
  state.t1p.summary = await api("/api/btc/t1-paper/summary");
  renderT1PaperCards();
  await loadT1PaperTrades(true);
}

async function toggleT1Paper() {
  const sm = state.t1p.summary;
  if (!sm) return;
  const btn = $("t1p-toggle");
  btn.disabled = true;
  try {
    await api("/api/btc/t1-paper/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: !sm.enabled }),
    });
    await loadT1Paper();
    toast(state.t1p.summary.enabled ? "Paper T1 dinyalakan." : "Paper T1 dimatikan.");
  } catch (e) {
    toast(e.message || "Gagal mengubah setting paper T1", true);
  } finally {
    btn.disabled = false;
  }
}

async function refreshT1Paper() {
  const btn = $("t1p-refresh");
  btn.disabled = true;
  try {
    const res = await api("/api/btc/t1-paper/refresh", { method: "POST" });
    await loadT1Paper();
    const issues = (res.parity_issues || []).length;
    toast(issues ? `Diproses, ${issues} selisih paritas.` : "Paper T1 diproses.", issues > 0);
  } catch (e) {
    toast(e.message || "Gagal memproses paper T1", true);
  } finally {
    btn.disabled = false;
  }
}

async function loadCandidates(reset = true) {
  const src = state.pb.source;
  const offset = reset ? 0 : state.pb.items.length;
  const q = new URLSearchParams({ limit: String(state.pb.pageSize), offset: String(offset) });
  if (src.startsWith("run:")) {
    q.set("source", "REPLAY");
    q.set("run_id", src.slice(4));
  } else q.set("source", "LIVE");
  if (state.pb.filter) q.set("playbook", state.pb.filter);
  const data = await api(`/api/btc/playbooks/candidates?${q}`);
  state.pb.items = reset ? data.items : state.pb.items.concat(data.items);
  state.pb.total = data.total;
  renderCandidates();
}

async function loadPlaybooks() {
  state.pb.summary = await api("/api/btc/playbooks/summary");
  renderPlaybookCards();
  await loadCandidates(true);
}

async function togglePlaybookDetector() {
  const sm = state.pb.summary;
  if (!sm) return;
  const btn = $("pb-toggle");
  btn.disabled = true;
  try {
    await api("/api/btc/playbooks/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: !sm.enabled }),
    });
    await loadPlaybooks();
    toast(state.pb.summary.enabled ? "Detektor playbook live dinyalakan." : "Detektor playbook live dimatikan.");
  } catch (e) {
    toast(e.message || "Gagal mengubah setting detektor", true);
  } finally {
    btn.disabled = false;
  }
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
  const results = await Promise.allSettled([loadRegime(), loadGate(), loadT1Paper(), loadPlaybooks()]);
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
      else if (type === "btc_playbook_updated") loadPlaybooks().catch(() => {});
      else if (type === "btc_t1_paper_updated") loadT1Paper().catch(() => {});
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
  $("pb-toggle").addEventListener("click", togglePlaybookDetector);
  $("pb-source").addEventListener("change", (ev) => {
    state.pb.source = ev.target.value;
    loadCandidates(true).catch((e) => toast(e.message, true));
  });
  $("pb-filter").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-pb]");
    if (!btn) return;
    state.pb.filter = btn.dataset.pb;
    $("pb-filter").querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b === btn)));
    loadCandidates(true).catch((e) => toast(e.message, true));
  });
  $("t1p-toggle").addEventListener("click", toggleT1Paper);
  $("t1p-refresh").addEventListener("click", refreshT1Paper);
  $("t1p-filter").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-v]");
    if (!btn) return;
    state.t1p.filter = btn.dataset.v;
    $("t1p-filter").querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b === btn)));
    loadT1PaperTrades(true).catch((e) => toast(e.message, true));
  });
  $("t1p-more").addEventListener("click", () => loadT1PaperTrades(false).catch((e) => toast(e.message, true)));
  $("pb-more").addEventListener("click", () => loadCandidates(false).catch((e) => toast(e.message, true)));
  await loadAll();
  connectWs();
  setInterval(renderFreshness, 30000);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") loadAll();
  });
}

document.addEventListener("DOMContentLoaded", boot);
