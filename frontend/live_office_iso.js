/* Live AI Office — tampilan "Kantor" isometrik flat modern.
 * Dimuat lazy oleh live_office.js saat tab Kantor dibuka pertama kali.
 * 100% digambar di browser (canvas 2D, tanpa file gambar/library). Data dari officeState yang sama
 * dengan tampilan Pipeline (snapshot 45 detik + WebSocket) — tidak ada request server tambahan.
 * Latar statis (lantai, dinding, perabot) di-cache ke canvas offscreen; tiap frame hanya agen + status.
 */
(function () {
  "use strict";

  const W = 1100;
  const H = 680;
  const OX = 400;
  const OY = 150;
  const KX = 0.9;
  const KY = 0.42;
  const FX = 760; // panjang lantai (sumbu x, ke kanan-bawah)
  const FY = 420; // lebar lantai (sumbu y, ke kiri-bawah) — lebih dalam agar baris depan tidak tertutup label baris belakang
  const WALL = 112;

  const UI_FONT = 'ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
  const UI_MONO = 'ui-monospace, "SF Mono", Menlo, Consolas, monospace';

  const P = (x, y, z = 0) => [OX + (x - y) * KX, OY + (x + y) * KY - z];

  // Posisi meja tiap agen (koordinat lantai). Orang duduk di belakang meja (y lebih kecil) menghadap penonton.
  const DESKS = {
    btc_radar: { x: 80, y: 104 },
    event_radar: { x: 196, y: 104 },
    autopilot: { x: 330, y: 104 },
    analyzer: { x: 446, y: 104 },
    position_manager_routine: { x: 580, y: 104 },
    position_manager_critical: { x: 696, y: 104 },
    entry_agent: { x: 112, y: 336, variant: "meeting" },
    risk_broker: { x: 300, y: 336, variant: "counter" },
    telegram_bot: { x: 640, y: 340, variant: "mail" },
  };

  const ZONES = [
    { label: "RADAR", x0: 22, y0: 26, x1: 254, y1: 164, tint: "56,189,248" },
    { label: "RISET", x0: 270, y0: 26, x1: 506, y1: 164, tint: "139,92,246" },
    { label: "MONITORING", x0: 522, y0: 26, x1: 744, y1: 164, tint: "20,184,166" },
    { label: "RAPAT & EKSEKUSI", x0: 22, y0: 258, x1: 420, y1: 404, tint: "16,185,129" },
    { label: "POJOK POS", x0: 540, y0: 262, x1: 744, y1: 404, tint: "14,165,233" },
  ];

  /* ---------- Tahap 5: suasana siang/malam mengikuti jam WIB ---------- */

  function wibNow() {
    const d = new Date(Date.now() + 7 * 3600 * 1000); // WIB = UTC+7 (tanpa DST)
    return { h: d.getUTCHours(), m: d.getUTCMinutes(), s: d.getUTCSeconds() };
  }

  // dawn 05:00–06:59, day 07:00–16:59, dusk 17:00–18:29, night lainnya.
  function skyPhase() {
    const { h, m } = wibNow();
    const hm = h * 60 + m;
    if (hm >= 300 && hm < 420) return "dawn";
    if (hm >= 420 && hm < 1020) return "day";
    if (hm >= 1020 && hm < 1110) return "dusk";
    return "night";
  }

  const SKY = {
    dawn: ["#fda4af", "#fcd34d"],
    day: ["#7dd3fc", "#e0f2fe"],
    dusk: ["#7c3aed", "#fb923c"],
    night: ["#020617", "#1e293b"],
  };

  function pal(dark) {
    return dark
      ? {
          bg: "#0a0f1c", floor: "#1a2234", grid: "rgba(255,255,255,0.035)", wallL: "#1e2840", wallR: "#243050",
          trim: "#34425f", base: "#141b2b", win: "#0a1222", winFrame: "#3a4866", winLight: "#fbbf24",
          deskT: "#4a5a75", deskL: "#2c3850", deskR: "#384660", chair: "#334155", chairD: "#1f2937",
          mon: "#0f172a", monEdge: "#334155", text: "#e2e8f0", muted: "#94a3b8", plate: "rgba(15,23,42,0.92)",
          skin: "#f2c9a5", eye: "#0f172a", paper: "#e2e8f0", rugA: 0.09, rugLine: 0.22, label: "rgba(226,232,240,0.34)",
          board: "#e2e8f0", screenOff: "#111827",
        }
      : {
          bg: "#e9eef5", floor: "#dfe6ef", grid: "rgba(15,23,42,0.05)", wallL: "#eef2f7", wallR: "#f7f9fc",
          trim: "#cbd5e1", base: "#cbd5e1", win: "#bfdbfe", winFrame: "#94a3b8", winLight: "#ffffff",
          deskT: "#ffffff", deskL: "#cbd5e1", deskR: "#e2e8f0", chair: "#64748b", chairD: "#475569",
          mon: "#1e293b", monEdge: "#475569", text: "#0f172a", muted: "#64748b", plate: "rgba(255,255,255,0.95)",
          skin: "#f2c9a5", eye: "#0f172a", paper: "#ffffff", rugA: 0.12, rugLine: 0.3, label: "rgba(15,23,42,0.32)",
          board: "#ffffff", screenOff: "#334155",
        };
  }

  /* ---------- helper gambar ---------- */

  function poly(c, pts, fill, stroke, lw = 1) {
    c.beginPath();
    pts.forEach((p, i) => (i ? c.lineTo(p[0], p[1]) : c.moveTo(p[0], p[1])));
    c.closePath();
    if (fill) {
      c.fillStyle = fill;
      c.fill();
    }
    if (stroke) {
      c.strokeStyle = stroke;
      c.lineWidth = lw;
      c.stroke();
    }
  }

  // Balok isometrik: sisi kiri (+y), sisi kanan (+x), lalu atas.
  function box(c, x, y, z, w, d, h, top, left, right) {
    poly(c, [P(x, y + d, z), P(x + w, y + d, z), P(x + w, y + d, z + h), P(x, y + d, z + h)], left);
    poly(c, [P(x + w, y, z), P(x + w, y + d, z), P(x + w, y + d, z + h), P(x + w, y, z + h)], right);
    poly(c, [P(x, y, z + h), P(x + w, y, z + h), P(x + w, y + d, z + h), P(x, y + d, z + h)], top);
  }

  function shade(hex, amt) {
    const n = parseInt(String(hex).replace("#", ""), 16);
    const ch = [n >> 16, (n >> 8) & 255, n & 255].map((v) =>
      Math.max(0, Math.min(255, Math.round(amt < 0 ? v * (1 + amt) : v + (255 - v) * amt))),
    );
    return `rgb(${ch[0]},${ch[1]},${ch[2]})`;
  }

  function hexToRgb(hex) {
    const n = parseInt(String(hex).replace("#", ""), 16);
    return `${n >> 16},${(n >> 8) & 255},${n & 255}`;
  }

  function floorRect(c, x0, y0, x1, y1, fill, stroke) {
    poly(c, [P(x0, y0), P(x1, y0), P(x1, y1), P(x0, y1)], fill, stroke);
  }

  function backWallRect(c, x0, x1, z0, z1, fill, stroke) {
    poly(c, [P(x0, 0, z0), P(x1, 0, z0), P(x1, 0, z1), P(x0, 0, z1)], fill, stroke);
  }

  function leftWallRect(c, y0, y1, z0, z1, fill, stroke) {
    poly(c, [P(0, y0, z0), P(0, y1, z0), P(0, y1, z1), P(0, y0, z1)], fill, stroke);
  }

  // Teks yang "menempel" di lantai (sejajar sumbu x).
  function floorText(c, dpr, text, x, y, font, color) {
    const [sx, sy] = P(x, y);
    c.save();
    c.setTransform(dpr * KX, dpr * KY, -dpr * KX, dpr * KY, dpr * sx, dpr * sy);
    c.font = font;
    c.fillStyle = color;
    c.fillText(text, 0, 0);
    c.restore();
  }

  // Teks di dinding belakang (sejajar sumbu x, tegak).
  function backWallText(c, dpr, text, x, z, font, color) {
    const [sx, sy] = P(x, 0, z);
    c.save();
    c.setTransform(dpr * KX, dpr * KY, 0, dpr, dpr * sx, dpr * sy);
    c.font = font;
    c.fillStyle = color;
    c.fillText(text, 0, 0);
    c.restore();
  }

  function pill(c, x, y, w, h, r, fill, stroke) {
    c.beginPath();
    c.roundRect(x, y, w, h, r);
    if (fill) {
      c.fillStyle = fill;
      c.fill();
    }
    if (stroke) {
      c.strokeStyle = stroke;
      c.lineWidth = 1.4;
      c.stroke();
    }
  }

  function plant(c, x, y, s = 1) {
    box(c, x - 7 * s, y - 7 * s, 0, 14 * s, 14 * s, 14 * s, "#c2410c", "#9a3412", "#7c2d12");
    const [px, py] = P(x, y, 22 * s);
    c.fillStyle = "#16a34a";
    c.beginPath();
    c.arc(px, py, 11 * s, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#22c55e";
    c.beginPath();
    c.arc(px - 4 * s, py - 6 * s, 7 * s, 0, Math.PI * 2);
    c.arc(px + 5 * s, py - 3 * s, 6 * s, 0, Math.PI * 2);
    c.fill();
  }

  /* ---------- latar statis (di-cache) ---------- */

  let bgCache = null;
  let bgKey = "";

  function buildBackground(dpr, dark, phase) {
    const cv = document.createElement("canvas");
    cv.width = Math.round(W * dpr);
    cv.height = Math.round(H * dpr);
    const c = cv.getContext("2d");
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    const k = pal(dark);

    c.fillStyle = k.bg;
    c.fillRect(0, 0, W, H);

    // Dinding kiri & belakang + list atas
    poly(c, [P(0, 0, 0), P(0, FY, 0), P(0, FY, WALL), P(0, 0, WALL)], k.wallL);
    poly(c, [P(0, 0, 0), P(FX, 0, 0), P(FX, 0, WALL), P(0, 0, WALL)], k.wallR);
    poly(c, [P(-8, -8, WALL), P(FX, -8, WALL), P(FX, 0, WALL), P(0, 0, WALL)], k.trim);
    poly(c, [P(-8, -8, WALL), P(0, 0, WALL), P(0, FY, WALL), P(-8, FY, WALL)], shade(k.trim.startsWith("#") ? k.trim : "#34425f", -0.12));
    backWallRect(c, 0, FX, 0, 5, k.base);
    leftWallRect(c, 0, FY, 0, 5, k.base);

    // Lantai + grid
    poly(c, [P(0, 0), P(FX, 0), P(FX, FY), P(0, FY)], k.floor);
    c.strokeStyle = k.grid;
    c.lineWidth = 1;
    c.beginPath();
    for (let gx = 40; gx < FX; gx += 40) {
      const a = P(gx, 0);
      const b = P(gx, FY);
      c.moveTo(a[0], a[1]);
      c.lineTo(b[0], b[1]);
    }
    for (let gy = 40; gy < FY; gy += 40) {
      const a = P(0, gy);
      const b = P(FX, gy);
      c.moveTo(a[0], a[1]);
      c.lineTo(b[0], b[1]);
    }
    c.stroke();

    // Karpet zona + label di lantai
    ZONES.forEach((zn) => {
      floorRect(c, zn.x0, zn.y0, zn.x1, zn.y1, `rgba(${zn.tint},${k.rugA})`, `rgba(${zn.tint},${k.rugLine})`);
      floorText(c, dpr, zn.label, zn.x0 + 8, zn.y0 + 16, `bold 12px ${UI_MONO}`, k.label);
    });

    // Malam / senja: kantor menyalakan lampu → kolam cahaya hangat di lantai tiap area,
    // dan di tema terang ruangan sedikit lebih redup.
    if (phase === "night" || phase === "dusk") {
      if (!dark) poly(c, [P(0, 0), P(FX, 0), P(FX, FY), P(0, FY)], "rgba(30,41,59,0.10)");
      ZONES.forEach((zn) => {
        const [lx, ly] = P((zn.x0 + zn.x1) / 2, (zn.y0 + zn.y1) / 2);
        const g = c.createRadialGradient(lx, ly, 4, lx, ly, 150);
        g.addColorStop(0, dark ? "rgba(253,224,71,0.10)" : "rgba(253,224,71,0.16)");
        g.addColorStop(1, "rgba(253,224,71,0)");
        c.fillStyle = g;
        c.beginPath();
        c.ellipse(lx, ly, 150, 72, 0, 0, Math.PI * 2);
        c.fill();
      });
    }

    // Jendela di dinding kiri (area Rapat)
    [[262, 318], [342, 398]].forEach(([y0, y1]) => {
      const [skyTop, skyBot] = SKY[phase];
      const [gx0, gy0] = P(0, y0, 96);
      const [gx1, gy1] = P(0, y0, 38);
      const g = c.createLinearGradient(gx0, gy0, gx1, gy1);
      g.addColorStop(0, skyTop);
      g.addColorStop(1, skyBot);
      leftWallRect(c, y0, y1, 38, 96, g, k.winFrame);
      if (phase === "dawn" || phase === "dusk") {
        const [sx, sy] = P(0, y0 + 30, 48);
        c.fillStyle = phase === "dawn" ? "rgba(254,240,138,0.95)" : "rgba(253,186,116,0.95)";
        c.beginPath();
        c.arc(sx, sy, 6, 0, Math.PI * 2);
        c.fill();
      }
      if (phase === "night" || phase === "dusk") {
        for (let i = 0; i < 14; i++) {
          const yy = y0 + 4 + ((i * 37) % (y1 - y0 - 8));
          const zz = 44 + ((i * 23) % 44);
          const [wx, wy] = P(0, yy, zz);
          c.fillStyle = i % 3 ? "rgba(251,191,36,0.75)" : "rgba(148,163,184,0.5)";
          if (phase === "night" || i % 2) c.fillRect(wx, wy, 2, 2);
        }
        if (phase === "night" && y0 === 262) {
          const [mx, my] = P(0, y0 + 40, 84);
          c.fillStyle = "#f8fafc";
          c.beginPath();
          c.arc(mx, my, 5, 0, Math.PI * 2);
          c.fill();
          c.fillStyle = skyTop;
          c.beginPath();
          c.arc(mx + 2.5, my - 1.5, 4.4, 0, Math.PI * 2);
          c.fill();
        }
      } else if (phase === "day") {
        const [cx, cy] = P(0, y0 + 20, 80);
        c.fillStyle = "rgba(255,255,255,0.9)";
        c.beginPath();
        c.arc(cx, cy, 5, 0, Math.PI * 2);
        c.arc(cx - 6, cy + 3, 4, 0, Math.PI * 2);
        c.fill();
      }
      const mid = (y0 + y1) / 2;
      poly(c, [P(0, mid, 38), P(0, mid, 96)], null, k.winFrame, 2);
    });
    // Pintu di dinding kiri (area Radar)
    leftWallRect(c, 60, 104, 0, 78, dark ? "#2b3754" : "#cbd5e1", k.winFrame);

    // Rangka TV (Radar), papan tulis (Riset), video wall (Monitoring) di dinding belakang
    backWallRect(c, 70, 214, 42, 100, "#0b1120", k.monEdge, 2);
    backWallRect(c, 296, 480, 40, 98, k.board, k.winFrame, 1.5);
    c.save();
    c.strokeStyle = "#3b82f6";
    c.lineWidth = 1.6;
    c.beginPath();
    [[310, 56], [340, 70], [370, 62], [400, 82], [430, 76], [462, 90]].forEach(([x, z], i) => {
      const [px, py] = P(x, 0, z);
      if (i) c.lineTo(px, py);
      else c.moveTo(px, py);
    });
    c.stroke();
    c.strokeStyle = "#ef4444";
    c.beginPath();
    const [r1x, r1y] = P(330, 0, 86);
    const [r2x, r2y] = P(380, 0, 86);
    c.moveTo(r1x, r1y);
    c.lineTo(r2x, r2y);
    c.stroke();
    c.restore();
    backWallText(c, dpr, "SETUP PIPELINE", 404, 52, `bold 8px ${UI_MONO}`, "#64748b");
    [[536, 600], [606, 670], [676, 740]].forEach(([x0, x1]) => backWallRect(c, x0, x1, 46, 94, "#0b1120", k.monEdge, 2));

    // Dekorasi lantai (diletakkan di area yang tidak menutupi meja agen)
    plant(c, 520, 396, 1.1);
    plant(c, 30, 410, 0.9);
    // Dispenser air di lorong tengah
    box(c, 470, 290, 0, 16, 16, 26, "#e2e8f0", "#cbd5e1", "#94a3b8");
    box(c, 472, 292, 26, 12, 12, 16, "#7dd3fc", "#38bdf8", "#0ea5e9");
    // Rak berkas di dinding belakang area Radar/Riset
    box(c, 226, 4, 0, 34, 14, 64, shade("#64748b", 0.2), "#475569", "#64748b");
    for (let i = 0; i < 3; i++) box(c, 228, 6, 8 + i * 18, 30, 12, 3, "#94a3b8", "#64748b", "#94a3b8");

    return cv;
  }

  /* ---------- objek dinamis ---------- */

  const handoffs = [];
  const flashUntil = new Map();
  let hitBoxes = [];

  function stateOf(ag) {
    return String(ag?.state || "IDLE").toUpperCase();
  }

  function drawTv(c, t, k) {
    const btc = agentForDesk(getDeskById("btc_radar"));
    const alert = stateOf(btc) === "ALERT";
    backWallRect(c, 74, 210, 46, 96, alert ? "#2a0d12" : "#0c1a2e");
    c.save();
    c.strokeStyle = alert ? "#ef4444" : "#22c55e";
    c.lineWidth = 1.8;
    c.beginPath();
    for (let i = 0; i <= 24; i++) {
      const x = 80 + i * 5.3;
      const base = alert ? 84 - i * 1.3 : 64 + Math.sin(i * 0.7) * 6 + i * 0.6;
      const z = base + Math.sin(i * 2.1 + t / 1600) * 2.5;
      const [px, py] = P(x, 0, z);
      if (i) c.lineTo(px, py);
      else c.moveTo(px, py);
    }
    c.stroke();
    c.restore();
    return alert;
  }

  function drawVideoWall(c, t) {
    const routine = stateOf(agentForDesk(getDeskById("position_manager_routine")));
    const critical = stateOf(agentForDesk(getDeskById("position_manager_critical")));
    const openPos = Number(officeState.system?.open_positions_count || 0);
    [[540, 596, routine], [610, 666, "MID"], [680, 736, critical]].forEach(([x0, x1, st], idx) => {
      const off = st === "OFF";
      const alert = st === "ALERT";
      backWallRect(c, x0, x1, 50, 90, off ? "#0b1120" : alert ? "#2a0d12" : "#0c1a2e");
      if (off) return;
      const bars = idx === 1 ? Math.max(1, Math.min(6, openPos || 2)) : 5;
      for (let i = 0; i < bars; i++) {
        const h = 6 + ((i * 7 + idx * 5) % 22) + (st === "WORKING" ? Math.abs(Math.sin(t / 300 + i)) * 6 : 0);
        const x = x0 + 6 + i * ((x1 - x0 - 12) / bars);
        const a = P(x, 0, 54);
        const b = P(x, 0, 54 + h);
        c.strokeStyle = alert ? "#ef4444" : i % 2 ? "#38bdf8" : "#22c55e";
        c.lineWidth = 3;
        c.beginPath();
        c.moveTo(a[0], a[1]);
        c.lineTo(b[0], b[1]);
        c.stroke();
      }
    });
  }

  let killSwitchOn = false;
  // Skala teks: canvas di tablet/HP tampil < 1100px CSS, jadi teks diperbesar (maks 1,25×) agar tetap terbaca.
  let textScale = 1;
  const fs = (px) => `${(px * textScale).toFixed(1)}px`;

  // Pose orang mengikuti status agen; saat IDLE bergiliran minum kopi / meregangkan badan / santai.
  function poseFor(id, st, t) {
    if (st === "OFF") return id === "telegram_bot" ? "read" : null; // Telegram OFF: kurir baca koran; lainnya kursi kosong
    if (killSwitchOn) return "freeze";
    if (st === "WORKING") return "typing";
    if (st === "SUCCESS") return "cheer";
    if (st === "WARNING") return "think";
    if (st === "ALERT") return "alert";
    const idx = Object.keys(DESKS).indexOf(id);
    const cyc = (t / 1000 + idx * 4.7) % 26;
    if (cyc < 3.2) return "coffee";
    if (cyc >= 13 && cyc < 15.5) return "stretch";
    return "rest";
  }

  // Ukuran tubuh dipakai bersama oleh orang duduk & orang berjalan supaya skalanya sama.
  const BODY = { w: 16, d: 11, h: 28, headR: 9, seatZ: 24, legZ: 30 };

  function drawPerson(c, k, desk, x, y, pose, t) {
    let bob = Math.sin(t / 900 + x) * 0.7;
    if (pose === "typing") bob = Math.sin(t / 140) * 0.8;
    else if (pose === "alert") bob = 3 + Math.sin(t / 90) * 1.2;
    else if (pose === "cheer") bob = 1.5 + Math.abs(Math.sin(t / 160)) * 2;
    else if (pose === "freeze") bob = 0;
    box(c, x - BODY.w / 2, y - 5, BODY.seatZ + Math.max(0, bob - 1), BODY.w, BODY.d, BODY.h, shade(desk.shirt, 0.18), desk.shirt, shade(desk.shirt, -0.22));
    const [hx, hy] = P(x + 1, y + 1, BODY.seatZ + BODY.h + 11 + bob);
    c.fillStyle = k.skin;
    c.beginPath();
    c.arc(hx, hy, BODY.headR, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = desk.hair;
    c.beginPath();
    c.arc(hx, hy - 1.5, BODY.headR + 0.6, Math.PI * 1.02, Math.PI * 1.98);
    c.fill();
    c.fillRect(hx - 9.4, hy - 3, 3, 6);
    c.fillStyle = k.eye;
    if (pose === "typing" || pose === "alert" || pose === "think") {
      c.fillRect(hx - 4.5, hy + 0.5, 2, 3);
      c.fillRect(hx + 1.5, hy + 0.5, 2, 3);
    } else if (pose === "stretch" || pose === "cheer") {
      c.fillRect(hx - 5, hy + 2, 3, 1.2); // mata terpejam / senang
      c.fillRect(hx + 1.5, hy + 2, 3, 1.2);
    } else {
      c.fillRect(hx - 4.5, hy + 1.5, 2.4, 1.6);
      c.fillRect(hx + 1.5, hy + 1.5, 2.4, 1.6);
    }
    if (pose === "alert") {
      c.fillStyle = "#b91c1c";
      c.fillRect(hx - 2, hy + 5, 4, 2); // mulut terkejut
    }
  }

  // Lengan + benda di tangan (digambar setelah meja supaya lengan di atas permukaan meja).
  function drawArms(c, desk, x, y, topZ, pose, t) {
    const sc = [shade(desk.shirt, 0.1), desk.shirt, shade(desk.shirt, -0.2)];
    const deskArm = (ax, dz) => box(c, ax, y - 22, topZ + dz, 5, 12, 3, ...sc);
    const upArm = (ax, z0, h) => box(c, ax, y - 33, z0, 5, 5, h, ...sc);
    const tap = Math.sin(t / 110) > 0 ? 1.5 : 0;
    switch (pose) {
      case "typing":
        deskArm(x - 13, tap);
        deskArm(x + 8, 1.5 - tap);
        break;
      case "coffee":
        deskArm(x - 13, 0);
        upArm(x + 9, 46, 14);
        box(c, x + 5, y - 30, 58, 6, 6, 8, "#f8fafc", "#e2e8f0", "#cbd5e1");
        break;
      case "think":
        deskArm(x - 13, 0);
        upArm(x + 6, 46, 12);
        break;
      case "stretch":
        upArm(x - 16, 50, 30);
        upArm(x + 11, 50, 30);
        break;
      case "cheer": {
        const w = Math.sin(t / 120) * 2;
        upArm(x - 16 + w, 50, 28);
        upArm(x + 11 - w, 50, 28);
        const [sx, sy] = P(x, y - 33, 86);
        c.fillStyle = "#facc15";
        [[-16, -4], [16, -2], [0, -12]].forEach(([dx, dy], i) => {
          if (Math.floor(t / 200 + i) % 2) c.fillRect(sx + dx - 1.5, sy + dy - 1.5, 3, 3);
        });
        break;
      }
      case "alert":
        upArm(x - 16, 46, 18);
        upArm(x + 11, 46, 18);
        break;
      case "read": {
        box(c, x - 16, y - 19, topZ + 10, 32, 2, 26, "#f8fafc", "#e2e8f0", "#f1f5f9");
        c.strokeStyle = "#94a3b8";
        c.lineWidth = 1;
        for (let i = 0; i < 4; i++) {
          const a = P(x - 12, y - 17, topZ + 30 - i * 5);
          const b = P(x + (i % 2 ? 4 : 12), y - 17, topZ + 30 - i * 5);
          c.beginPath();
          c.moveTo(a[0], a[1]);
          c.lineTo(b[0], b[1]);
          c.stroke();
        }
        break;
      }
      default:
        deskArm(x - 13, 0);
        deskArm(x + 8, 0);
    }
  }

  // Gerbang + gembok di depan loket Risk & Broker saat mode LIVE (Phase 6 terkunci).
  function drawLockGate(c, x, y, t) {
    for (let i = 0; i <= 8; i++) box(c, x - 41 + i * 10, y + 24, 0, 2, 2, 54, "#94a3b8", "#64748b", "#94a3b8");
    box(c, x - 42, y + 24, 54, 84, 3, 3, "#cbd5e1", "#94a3b8", "#a3b2c6");
    const [px, py] = P(x, y + 27, 34);
    c.strokeStyle = "#eab308";
    c.lineWidth = 2.4;
    c.beginPath();
    c.arc(px, py - 7, 5, Math.PI, 0);
    c.stroke();
    c.fillStyle = "#facc15";
    c.beginPath();
    c.roundRect(px - 8, py - 7, 16, 13, 3);
    c.fill();
    c.fillStyle = "#713f12";
    c.fillRect(px - 1, py - 3, 2, 5);
  }

  // Tumpukan map approval SEMI_AUTO di loket + badge jumlah.
  function drawApprovalStack(c, x, y, topZ, n) {
    const layers = Math.min(6, n);
    for (let i = 0; i < layers; i++) box(c, x - 32, y + 2, topZ + i * 3, 16, 12, 2.6, "#fbbf24", "#d97706", "#f59e0b");
    const [bx, by] = P(x - 24, y + 8, topZ + layers * 3 + 14);
    c.fillStyle = "#ef4444";
    c.beginPath();
    c.arc(bx, by, 8, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = "#ffffff";
    c.font = `bold 10px ${UI_FONT}`;
    c.textAlign = "center";
    c.fillText(n > 99 ? "99+" : String(n), bx, by + 3.5);
    c.textAlign = "left";
  }

  function drawDeskUnit(c, k, id, desk, ag, t, dark) {
    const pos = DESKS[id];
    const { x, y } = pos;
    const st = stateOf(ag);
    const off = st === "OFF";
    const selected = officeState.selectedAgentId === id;
    const stColor = STATE_COLORS[st] || "#64748b";

    // Sorotan lantai (dipilih / bekerja / alert)
    if (selected || st === "WORKING" || st === "ALERT") {
      const pulse = st === "ALERT" ? 0.18 + 0.1 * Math.sin(t / 220) : st === "WORKING" ? 0.12 + 0.05 * Math.sin(t / 400) : 0.14;
      const col = selected ? hexToRgb(desk.accent) : hexToRgb(stColor);
      floorRect(c, x - 50, y - 52, x + 50, y + 34, `rgba(${col},${pulse})`, selected ? `rgba(${col},0.6)` : null);
    }

    // Kursi
    box(c, x - 11, y - 42, 0, 22, 18, 22, k.chair, k.chairD, shade(k.chair, -0.1));
    box(c, x - 11, y - 46, 22, 22, 4, 26, shade(k.chair, 0.1), k.chairD, k.chair);

    // Orang (kursi kosong saat agen OFF, kecuali kurir Telegram yang baca koran)
    const pose = walkingFrom(id) ? null : poseFor(id, st, t);
    if (pose) drawPerson(c, k, desk, x, y - 30, pose, t);

    // Meja
    if (pos.variant === "counter") {
      box(c, x - 38, y - 10, 0, 76, 32, 36, k.deskT, shade(desk.accent, dark ? -0.45 : 0.55), shade(desk.accent, dark ? -0.3 : 0.7));
    } else if (pos.variant === "meeting") {
      box(c, x - 44, y - 10, 0, 88, 36, 30, dark ? "#5b4a3a" : "#e7d5c0", dark ? "#3f3328" : "#cdb79f", dark ? "#4b3d30" : "#dbc5ad");
    } else {
      box(c, x - 34, y - 10, 0, 68, 32, 30, k.deskT, k.deskL, k.deskR);
    }
    const topZ = pos.variant === "counter" ? 36 : 30;

    // Lengan + benda di tangan
    if (pose) drawArms(c, desk, x, y, topZ, pose, t);

    // Monitor (punggung menghadap penonton) + keyboard
    box(c, x - 2, y - 9, topZ, 4, 3, 5, k.monEdge, k.mon, k.monEdge);
    box(c, x - 17, y - 12, topZ + 5, 34, 3, 21, k.monEdge, k.mon, k.monEdge);
    if (!off && (st === "WORKING" || st === "ALERT")) {
      const a = P(x - 17, y - 12, topZ + 26);
      const b = P(x + 17, y - 12, topZ + 26);
      c.strokeStyle = stColor;
      c.lineWidth = 2;
      c.beginPath();
      c.moveTo(a[0], a[1]);
      c.lineTo(b[0], b[1]);
      c.stroke();
    }
    box(c, x - 12, y - 2, topZ, 24, 8, 1.5, dark ? "#94a3b8" : "#e2e8f0", "#64748b", "#94a3b8");

    // Barang khas tiap meja
    if (pos.variant === "meeting") {
      for (let i = 0; i < 3; i++) box(c, x + 18, y + 4, topZ + i * 2, 14, 10, 1.6, k.paper, "#cbd5e1", "#e2e8f0");
      box(c, x - 38, y + 6, topZ, 12, 9, 1.6, k.paper, "#cbd5e1", "#e2e8f0");
    } else if (pos.variant === "counter") {
      box(c, x + 20, y + 4, topZ, 8, 8, 6, "#ef4444", "#b91c1c", "#dc2626");
      box(c, x + 22, y + 6, topZ + 6, 4, 4, 6, "#1f2937", "#111827", "#1f2937");
      const pending = Number(officeState.system?.pending_approvals_count || 0);
      if (pending > 0) drawApprovalStack(c, x, y, topZ, pending);
      if (st === "LOCKED") drawLockGate(c, x, y, t);
    } else if (pos.variant === "mail") {
      box(c, x + 42, y - 4, 0, 18, 16, 38, desk.accent, shade(desk.accent, -0.25), shade(desk.accent, -0.1));
      const slot = P(x + 44, y + 12, 30);
      c.fillStyle = "#0f172a";
      c.fillRect(slot[0], slot[1], 11, 2.5);
      // Bendera kotak surat: naik saat Telegram aktif, turun + tulisan TUTUP saat OFF
      if (!off) {
        box(c, x + 60, y + 2, 26, 2, 2, 18, "#94a3b8", "#64748b", "#94a3b8");
        box(c, x + 60, y + 2, 38, 2, 10, 6, "#ef4444", "#b91c1c", "#dc2626");
      } else {
        const [tx, ty] = P(x + 51, y + 12, 20);
        c.font = `bold 7px ${UI_MONO}`;
        c.fillStyle = "#f8fafc";
        c.textAlign = "center";
        c.fillText("TUTUP", tx, ty);
        c.textAlign = "left";
      }
    } else if (pose !== "coffee") {
      box(c, x + 18, y + 6, topZ, 6, 6, 8, "#f8fafc", "#e2e8f0", "#cbd5e1");
    }

    // Lampu status di meja
    const [lx, ly] = P(x - 28, y + 12, topZ);
    c.strokeStyle = "#64748b";
    c.lineWidth = 1.5;
    c.beginPath();
    c.moveTo(lx, ly);
    c.lineTo(lx, ly - 10);
    c.stroke();
    const blink = (st === "WARNING" || st === "ALERT") && Math.floor(t / 400) % 2 === 1;
    const flashing = (flashUntil.get(id) || 0) > performance.now();
    const lampColor = off ? "#334155" : flashing ? desk.accent : stColor;
    if (!off && !blink && (st !== "IDLE" || flashing)) {
      c.fillStyle = `rgba(${hexToRgb(lampColor.startsWith("#") ? lampColor : "#38bdf8")},0.28)`;
      c.beginPath();
      c.arc(lx, ly - 13, 9, 0, Math.PI * 2);
      c.fill();
    }
    c.fillStyle = blink ? "#334155" : lampColor;
    c.beginPath();
    c.arc(lx, ly - 13, 4, 0, Math.PI * 2);
    c.fill();

    // Simpan area klik (koordinat logis canvas)
    const [cx, cyTop] = P(x, y - 30, 82);
    const [, cyBot] = P(x, y + 30, 0);
    hitBoxes.push({ id, x0: cx - 66, x1: cx + 66, y0: cyTop - 6, y1: cyBot + 40 });
  }

  function drawLabels(c, k, id, desk, ag, dark) {
    const { x, y } = DESKS[id];
    const st = stateOf(ag);
    const stColor = STATE_COLORS[st] || "#64748b";
    const [nx, ny] = P(x, y + 30, 0);
    c.textAlign = "center";
    c.font = `650 ${fs(10)} ${UI_FONT}`;
    c.fillStyle = k.text;
    c.fillText(ag.name || desk.name, nx, ny + 12 * textScale);
    const cd = fmtCountdown(ag.next_run_at);
    const chip = st === "IDLE" && cd ? `⏱ ${cd}` : st;
    c.font = `700 ${fs(8.5)} ${UI_MONO}`;
    const ts = textScale;
    const w = Math.max(40 * ts, c.measureText(chip).width + 12 * ts);
    pill(c, nx - w / 2, ny + 16 * ts, w, 13 * ts, 6.5 * ts, k.plate, st === "IDLE" && cd ? (dark ? "#38bdf8" : "#0284c7") : stColor);
    c.fillStyle = st === "IDLE" && cd ? (dark ? "#7dd3fc" : "#0369a1") : stColor;
    c.fillText(chip, nx, ny + 25.5 * ts);
    c.textAlign = "left";
  }

  function drawBubble(c, k, id, ag, dark) {
    const st = stateOf(ag);
    if (!["WORKING", "SUCCESS", "WARNING", "ALERT", "LOCKED"].includes(st)) return;
    const { x, y } = DESKS[id];
    const stColor = STATE_COLORS[st] || "#38bdf8";
    const raw = (ag.symbol ? `${ag.symbol}: ` : "") + String(ag.task || st);
    const txt = raw.length > 26 ? `${raw.slice(0, 25)}…` : raw;
    const [hx, hy] = P(x + 1, y - 29, 86);
    c.font = `600 ${fs(9)} ${UI_FONT}`;
    const ts = textScale;
    const bh = 16 * ts;
    const w = Math.min(170 * ts, c.measureText(txt).width + 14 * ts);
    let bx;
    let by;
    if (DESKS[id].variant) {
      // Meja baris depan: gelembung di samping kiri kepala (bukan di atas), supaya tidak naik
      // menutupi papan nama meja baris belakang.
      const [sx, sy] = P(x + 1, y - 29, 74);
      bx = Math.max(8, sx - 16 - w);
      by = sy - 10 * ts;
      pill(c, bx, by, w, bh, 6, k.plate, stColor);
      c.fillStyle = k.plate;
      c.beginPath();
      c.moveTo(bx + w - 1, by + bh / 2 - 4);
      c.lineTo(bx + w - 1, by + bh / 2 + 4);
      c.lineTo(bx + w + 6, by + bh / 2);
      c.closePath();
      c.fill();
    } else {
      bx = Math.max(8, Math.min(W - w - 8, hx - w / 2));
      by = hy - 4 - bh;
      pill(c, bx, by, w, bh, 6, k.plate, stColor);
      c.fillStyle = k.plate;
      c.beginPath();
      c.moveTo(hx - 4, by + bh);
      c.lineTo(hx + 4, by + bh);
      c.lineTo(hx, by + bh + 5);
      c.closePath();
      c.fill();
    }
    c.fillStyle = dark ? "#f8fafc" : "#0f172a";
    c.textAlign = "center";
    c.fillText(txt, bx + w / 2, by + bh * 0.72);
    c.textAlign = "left";
  }

  // BTC_SHOCK / ALERT: sirine berputar di dinding + lantai berdenyut merah.
  function drawAlarmFloor(c, t) {
    poly(c, [P(0, 0), P(FX, 0), P(FX, FY), P(0, FY)], `rgba(239,68,68,${0.05 + 0.04 * Math.sin(t / 250)})`);
  }

  function drawSirens(c, t) {
    [138, 634].forEach((sxw, i) => {
      const [sx, sy] = P(sxw, 0, WALL - 8);
      const ang = t / 260 + i * Math.PI;
      c.save();
      c.fillStyle = "rgba(239,68,68,0.16)";
      c.beginPath();
      c.moveTo(sx, sy);
      c.arc(sx, sy, 190, ang, ang + 0.45);
      c.closePath();
      c.fill();
      c.restore();
      c.fillStyle = Math.floor(t / 250) % 2 ? "#ef4444" : "#fca5a5";
      c.beginPath();
      c.arc(sx, sy, 7, Math.PI, 0);
      c.fill();
      c.fillStyle = "#475569";
      c.fillRect(sx - 9, sy, 18, 3);
    });
  }

  function drawKillSwitchOverlay(c) {
    c.fillStyle = "rgba(127,29,29,0.32)";
    c.fillRect(0, 0, W, H);
  }

  // Banner di pojok kiri atas (area kosong di atas dinding kiri), digambar paling akhir agar tidak tertimpa.
  function drawKillSwitchBanner(c) {
    const txt = "🔴 KILL SWITCH AKTIF — semua agen berhenti";
    c.font = `bold 13px ${UI_FONT}`;
    const w = c.measureText(txt).width + 28;
    pill(c, 16, 14, w, 28, 10, "rgba(15,23,42,0.94)", "#ef4444");
    c.fillStyle = "#fecaca";
    c.fillText(txt, 30, 33);
  }

  // Jam dinding WIB di antara papan tulis & video wall (gambar di bidang dinding belakang).
  function drawWallClock(c, dpr, k, phase) {
    const { h, m } = wibNow();
    const [cx, cy] = P(510, 0, 76);
    c.save();
    c.setTransform(dpr * KX, dpr * KY, 0, dpr, dpr * cx, dpr * cy);
    c.fillStyle = k.board;
    c.strokeStyle = k.winFrame;
    c.lineWidth = 2;
    c.beginPath();
    c.arc(0, 0, 13, 0, Math.PI * 2);
    c.fill();
    c.stroke();
    c.strokeStyle = "#0f172a";
    c.lineCap = "round";
    const hand = (ang, len, lw) => {
      c.lineWidth = lw;
      c.beginPath();
      c.moveTo(0, 0);
      c.lineTo(Math.sin(ang) * len, -Math.cos(ang) * len);
      c.stroke();
    };
    hand(((h % 12) + m / 60) * (Math.PI / 6), 7, 2.2);
    hand(m * (Math.PI / 30), 10, 1.4);
    c.restore();
    const [ix, iy] = P(510, 0, 52);
    c.font = `11px ${UI_FONT}`;
    c.textAlign = "center";
    c.fillText(phase === "night" ? "🌙" : phase === "day" ? "☀️" : "🌅", ix, iy);
    c.font = `bold 8px ${UI_MONO}`;
    c.fillStyle = k.muted;
    c.fillText(`${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")} WIB`, ix, iy + 11);
    c.textAlign = "left";
  }

  // Mode Market Sepi: lampu kantor diredupkan (tint ungu gelap di ruangan), label tetap terang.
  function drawQuietDim(c, dark) {
    poly(c, [P(0, 0, 0), P(FX, 0, 0), P(FX, FY, 0), P(0, FY, 0)], dark ? "rgba(30,27,75,0.22)" : "rgba(76,29,149,0.08)");
    poly(c, [P(0, 0, 0), P(FX, 0, 0), P(FX, 0, WALL), P(0, 0, WALL)], dark ? "rgba(30,27,75,0.18)" : "rgba(76,29,149,0.06)");
    poly(c, [P(0, 0, 0), P(0, FY, 0), P(0, FY, WALL), P(0, 0, WALL)], dark ? "rgba(30,27,75,0.18)" : "rgba(76,29,149,0.06)");
  }

  function drawHeader(c, k, dark) {
    const sys = officeState.system || {};
    c.textAlign = "right";
    c.font = `bold 11px ${UI_MONO}`;
    c.fillStyle = dark ? "#38bdf8" : "#0284c7";
    const scan = `SCANNER & RADAR — ${getScanModeLabel(sys).toUpperCase()}`;
    c.fillText(scan, W - 18, 26);
    const mode = String(sys.automation_mode || "OFF").toUpperCase();
    const on = Boolean(sys.automation_enabled) && mode !== "OFF";
    c.fillStyle = on ? (dark ? "#34d399" : "#059669") : k.muted;
    c.fillText(`AI AUTOMATION — ${on ? getAutomationModeLabel(mode, { locked: Boolean(sys.phase6_live_locked) }).toUpperCase() : "OFF"}`, W - 18, 44);
    if (sys.quiet_market_mode_enabled) {
      const q = "🌙 MODE MARKET SEPI";
      const qw = c.measureText(q).width + 16;
      pill(c, W - 18 - qw, 52, qw, 17, 8, dark ? "rgba(139,92,246,0.18)" : "rgba(139,92,246,0.12)", "rgba(139,92,246,0.55)");
      c.fillStyle = dark ? "#c4b5fd" : "#6d28d9";
      c.fillText(q, W - 26, 64.5);
    }
    c.textAlign = "left";
  }

  /* ---------- Tahap 4: kurir berjalan mengantar map ---------- */

  const CORRIDOR_Y = 222; // lorong di antara baris meja belakang & depan
  const MAX_WALKERS = 8;

  // Titik berdiri di depan/samping tiap meja (tempat menyerahkan map).
  function doorOf(id) {
    const d = DESKS[id];
    if (d.variant === "mail") return { x: d.x - 52, y: d.y - 22 };
    if (d.variant === "meeting") return { x: d.x + 58, y: d.y - 22 };
    if (d.variant === "counter") return { x: d.x + 52, y: d.y - 22 };
    return { x: d.x, y: d.y + 40 };
  }

  function seatOf(id) {
    const d = DESKS[id];
    return { x: d.x, y: d.y - 30 };
  }

  // Jalur keluar dari kursi tanpa menembus meja. Meja baris belakang: kursi ada di belakang meja,
  // jadi agen bergeser dulu ke celah samping kanan meja (x+46) baru turun ke lorong.
  // Meja baris depan: kursi di sisi lorong, cukup melangkah ke samping meja.
  const SIDE_LANE = 46;
  function exitPath(id, self) {
    const d = DESKS[id];
    const seat = seatOf(id);
    if (!d.variant) {
      const lane = { x: d.x + SIDE_LANE, y: seat.y };
      return self ? [seat, lane, { x: lane.x, y: CORRIDOR_Y }] : [{ x: lane.x, y: d.y + 40 }, { x: lane.x, y: CORRIDOR_Y }];
    }
    const door = doorOf(id);
    return self ? [seat, door, { x: door.x, y: CORRIDOR_Y }] : [door, { x: door.x, y: CORRIDOR_Y }];
  }

  function buildPath(fromId, toId, self = true) {
    const b = doorOf(toId);
    const pts = [...exitPath(fromId, self), { x: b.x, y: CORRIDOR_Y }, b];
    const out = [];
    let len = 0;
    pts.forEach((p, i) => {
      if (i > 0) len += Math.hypot(p.x - pts[i - 1].x, p.y - pts[i - 1].y);
      if (i === 0 || len - out[out.length - 1].d > 0.5) out.push({ x: p.x, y: p.y, d: len });
    });
    return { pts: out, len };
  }

  function pointAt(path, dist) {
    const pts = path.pts;
    if (dist <= 0) return { ...pts[0], dir: 1 };
    for (let i = 1; i < pts.length; i++) {
      if (dist <= pts[i].d) {
        const a = pts[i - 1];
        const b = pts[i];
        const f = (dist - a.d) / Math.max(0.001, b.d - a.d);
        const sx = (b.x - a.x) - (b.y - a.y); // arah layar horizontal → untuk membalik badan
        return { x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f, dir: sx >= 0 ? 1 : -1 };
      }
    }
    return { ...pts[pts.length - 1], dir: 1 };
  }

  // Agen yang sedang keluar dari mejanya (kursi kosong sampai ia kembali).
  function walkingFrom(id) {
    return handoffs.some((h) => h.self && h.from === id);
  }

  // Status perjalanan: pergi → serah map → kembali; kurir junior hilang di pintu tujuan.
  function walkerPos(h, now) {
    const el = (now - h.t0) / 1000;
    const goT = h.path.len / h.speed;
    if (el < goT) return { phase: "go", ...pointAt(h.path, el * h.speed) };
    if (el < goT + 0.45) return { phase: "give", ...pointAt(h.path, h.path.len) };
    const back = (el - goT - 0.45) * h.speed * 1.15;
    if (back < h.path.len) {
      const p = pointAt(h.path, h.path.len - back);
      return { phase: "back", ...p, dir: -p.dir };
    }
    return null;
  }

  function drawWalker(c, k, h, w, now) {
    const { x, y } = w;
    const running = h.run;
    const moving = w.phase !== "give";
    const cyc = moving ? Math.sin(now / (running ? 55 : 95)) : 0;
    const lift = moving ? Math.abs(cyc) * (running ? 3 : 1.6) : 0;
    const shirt = h.shirt;
    const sc = [shade(shirt, 0.18), shirt, shade(shirt, -0.22)];
    const hip = BODY.legZ + lift; // pinggang orang berdiri
    const top = hip + BODY.h; // bahu
    // bayangan
    const [sx, sy] = P(x, y, 0);
    c.fillStyle = "rgba(0,0,0,0.22)";
    c.beginPath();
    c.ellipse(sx, sy, 14, 6.5, 0, 0, Math.PI * 2);
    c.fill();
    // kaki (melangkah bergantian)
    const step = cyc * (running ? 6.5 : 4.5);
    box(c, x - 6 + step, y - 3, 0, 5, 6, hip, "#334155", "#1e293b", "#273449");
    box(c, x + 1 - step, y - 3, 0, 5, 6, hip, "#334155", "#1e293b", "#273449");
    // badan (ukuran sama dengan orang duduk)
    box(c, x - BODY.w / 2, y - 5, hip, BODY.w, BODY.d, BODY.h, ...sc);
    // kepala
    const [hx, hy] = P(x + 1, y + 1, top + 11);
    c.fillStyle = k.skin;
    c.beginPath();
    c.arc(hx, hy, BODY.headR, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = h.hair;
    c.beginPath();
    c.arc(hx, hy - 1.5, BODY.headR + 0.6, Math.PI * 1.02, Math.PI * 1.98);
    c.fill();
    c.fillStyle = k.eye;
    const ex = w.dir > 0 ? 1.4 : -1.4;
    c.fillRect(hx - 4.5 + ex, hy + 0.5, 2, 3);
    c.fillRect(hx + 1.5 + ex, hy + 0.5, 2, 3);
    if (!h.self) {
      // kurir junior: tali ID card
      c.fillStyle = "#38bdf8";
      const [lx, ly] = P(x + 1, y + 6, hip + 16);
      c.fillRect(lx - 2.5, ly, 5, 6);
    }
    // map di tangan (hanya saat pergi / menyerahkan)
    if (w.phase !== "back") {
      const fz = hip + 8 + (w.phase === "give" ? 7 : 0);
      box(c, x - 8, y + 6, fz, 16, 3, 14, shade(h.color, 0.25), h.color, shade(h.color, -0.2));
      const tag = h.folder;
      if (tag) {
        c.font = `700 ${fs(9)} ${UI_MONO}`;
        const tw = c.measureText(tag).width + 10;
        const [tx, ty] = P(x, y, top + 32);
        pill(c, tx - tw / 2, ty - 12, tw, 15, 5, "rgba(15,23,42,0.9)", h.color);
        c.fillStyle = "#f8fafc";
        c.textAlign = "center";
        c.fillText(tag, tx, ty - 1.5);
        c.textAlign = "left";
      }
      if (running) {
        // tanda seru + garis kecepatan saat BTC_SHOCK
        const [ax, ay] = P(x, y, top + 52);
        c.fillStyle = "#ef4444";
        c.font = `bold 14px ${UI_FONT}`;
        c.textAlign = "center";
        c.fillText("!", ax, ay);
        c.textAlign = "left";
        c.strokeStyle = "rgba(248,113,113,0.7)";
        c.lineWidth = 1.5;
        for (let i = 0; i < 3; i++) {
          const bx = hx - w.dir * (17 + i * 6);
          c.beginPath();
          c.moveTo(bx, hy + 8 + i * 9);
          c.lineTo(bx - w.dir * 9, hy + 8 + i * 9);
          c.stroke();
        }
      }
    } else {
      // pulang: lengan berayun, map sudah diserahkan
      box(c, x - BODY.w / 2 - 4, y - 1, hip + 8 + cyc * 3, 4, 4, 16, ...sc);
      box(c, x + BODY.w / 2, y - 1, hip + 8 - cyc * 3, 4, 4, 16, ...sc);
    }
  }

  // Mengumpulkan kurir yang masih aktif + posisi saat ini (dipakai untuk urutan gambar & flash tujuan).
  function activeWalkers(now) {
    const list = [];
    for (let i = handoffs.length - 1; i >= 0; i--) {
      const h = handoffs[i];
      const w = walkerPos(h, now);
      if (w && w.phase !== "go" && !h.delivered) {
        h.delivered = true;
        flashUntil.set(h.to, now + 1200);
      }
      if (!w || (!h.self && w.phase === "back")) {
        if (!h.delivered) flashUntil.set(h.to, now + 1200);
        handoffs.splice(i, 1);
        continue;
      }
      list.push({ h, w });
    }
    return list;
  }

  /* ---------- API untuk live_office.js ---------- */

  function render(canvas) {
    const c = canvas.getContext("2d");
    if (!c) return;
    const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    }
    const dark = document.documentElement.getAttribute("data-theme") !== "light";
    textScale = Math.min(1.25, Math.max(1, W / Math.max(1, canvas.clientWidth || W)));
    const phase = skyPhase();
    const key = `${dark ? "d" : "l"}${dpr}${phase}`;
    if (!bgCache || bgKey !== key) {
      bgCache = buildBackground(dpr, dark, phase);
      bgKey = key;
    }
    const k = pal(dark);
    const t = performance.now();
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.drawImage(bgCache, 0, 0);
    c.setTransform(dpr, 0, 0, dpr, 0, 0);

    drawTv(c, t, k);
    drawVideoWall(c, t);
    drawWallClock(c, dpr, k, phase);

    hitBoxes = [];
    killSwitchOn = Boolean(officeState.system?.kill_switch_active);
    const anyAlert = !killSwitchOn && Object.keys(DESKS).some((id) => stateOf(agentForDesk(getDeskById(id))) === "ALERT");
    if (anyAlert) drawAlarmFloor(c, t);
    const order = Object.keys(DESKS).sort((a, b) => DESKS[a].x + DESKS[a].y - (DESKS[b].x + DESKS[b].y));
    const walkers = activeWalkers(t);
    const items = order.map((id) => ({ key: DESKS[id].x + DESKS[id].y, id }));
    walkers.forEach((wk) => items.push({ key: wk.w.x + wk.w.y, wk }));
    items.sort((a, b) => a.key - b.key);
    items.forEach((it) => {
      if (it.wk) return drawWalker(c, k, it.wk.h, it.wk.w, t);
      const desk = getDeskById(it.id);
      if (desk) drawDeskUnit(c, k, it.id, desk, agentForDesk(desk), t, dark);
    });
    if (anyAlert) drawSirens(c, t);
    if (killSwitchOn) drawKillSwitchOverlay(c);
    else if (officeState.system?.quiet_market_mode_enabled) drawQuietDim(c, dark);
    order.forEach((id) => {
      const desk = getDeskById(id);
      if (desk) drawLabels(c, k, id, desk, agentForDesk(desk), dark);
    });
    order.forEach((id) => {
      const desk = getDeskById(id);
      if (desk) drawBubble(c, k, id, agentForDesk(desk), dark);
    });
    drawHeader(c, k, dark);
    if (killSwitchOn) drawKillSwitchBanner(c);
  }

  function hitTest(mx, my) {
    for (let i = hitBoxes.length - 1; i >= 0; i--) {
      const b = hitBoxes[i];
      if (mx >= b.x0 && mx <= b.x1 && my >= b.y0 && my <= b.y1) return b.id;
    }
    return null;
  }

  function handoff(fromId, toId, label, state, symbol) {
    if (!DESKS[fromId] || !DESKS[toId] || fromId === toId) return;
    if (handoffs.length >= MAX_WALKERS) handoffs.shift();
    const lbl = String(label || "");
    const run = fromId === "btc_radar" && /BTC_SHOCK|REVERSAL/i.test(lbl);
    const sym = String(symbol || "").replace(/_USDT$/i, "");
    const desk = getDeskById(fromId) || {};
    // Agen sendiri yang berjalan bila mejanya kosong (belum keluar); jika sedang keluar, kurir junior yang mengantar.
    const self = (run || !walkingFrom(fromId)) && !killSwitchOn;
    const folder = (run ? "BTC_SHOCK" : sym || lbl).slice(0, 14);
    handoffs.push({
      from: fromId,
      to: toId,
      label: lbl.slice(0, 18),
      folder,
      run,
      self,
      shirt: self ? desk.shirt || "#64748b" : "#94a3b8",
      hair: self ? desk.hair || "#334155" : "#475569",
      color: run ? "#ef4444" : STATE_COLORS[String(state || "").toUpperCase()] || "#38bdf8",
      path: buildPath(fromId, toId, self),
      speed: run ? 300 : 150,
      t0: performance.now(),
    });
  }

  // FPS lebih tinggi hanya saat ada gerakan cepat (handoff, mengetik, sirine, sorak).
  function hasMotion() {
    if (handoffs.length > 0) return true;
    return Object.keys(DESKS).some((id) => ["WORKING", "ALERT", "SUCCESS"].includes(stateOf(agentForDesk(getDeskById(id)))));
  }

  window.LiveIso = { W, H, render, hitTest, handoff, hasMotion };
})();
