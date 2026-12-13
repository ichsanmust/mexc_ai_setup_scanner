/* Live AI Office — tampilan "Kantor 3D" (Three.js).
 * Dimuat lazy (dynamic import) oleh live_office.js saat tab Kantor 3D dibuka pertama kali.
 * Semua digambar di browser/GPU laptop; data dari officeState yang sama dengan Pipeline & Kantor
 * (snapshot 45 detik + WebSocket) — tidak ada request server tambahan.
 *
 * Kantor selalu bergaya terang & realistis (tidak ikut tema gelap/terang halaman); suasana hanya
 * mengikuti jam WIB (siang/malam) dan kondisi sistem (alarm, kill switch, Mode Sepi).
 * Empat dinding dirender; dinding yang berada di antara kamera dan ruangan otomatis diturunkan
 * (cutaway) supaya isi kantor tetap terlihat saat diputar.
 *
 * Hemat daya: render hanya saat tab terlihat & kanvas di layar; FPS & bayangan mengikuti kualitas.
 */
import {
  ACESFilmicToneMapping,
  AdditiveBlending,
  CanvasTexture,
  CapsuleGeometry,
  CircleGeometry,
  Color,
  CylinderGeometry,
  DirectionalLight,
  DoubleSide,
  Fog,
  Group,
  HemisphereLight,
  IcosahedronGeometry,
  Mesh,
  MeshBasicMaterial,
  MeshStandardMaterial,
  PCFSoftShadowMap,
  PerspectiveCamera,
  PlaneGeometry,
  PointLight,
  Raycaster,
  RepeatWrapping,
  RingGeometry,
  Scene,
  SphereGeometry,
  SRGBColorSpace,
  TorusGeometry,
  Vector2,
  Vector3,
  WebGLRenderer,
  OrbitControls,
  CSS2DRenderer,
  CSS2DObject,
  RoundedBoxGeometry,
} from "/static/vendor/three/three-0.187.0.bundle.min.js";

/* ---------- tata letak (satuan ≈ meter; x ke kanan, z ke arah penonton) ---------- */

// Lantai: area kerja di kiri/tengah, kolom pantry + lounge di kanan, resepsionis + arsip di depan.
const ROOM = { x0: -11, x1: 15, z0: -6.5, z1: 9 };
const ROOM_CENTER = { x: (ROOM.x0 + ROOM.x1) / 2, z: (ROOM.z0 + ROOM.z1) / 2 };
const WALL_H = 3.3;
const WALL_T = 0.24;
const ROW_BACK_Z = -3.1;
const ROW_FRONT_Z = 2.9;

// gear: monitor | dual | laptop. Pengguna laptop sesekali pindah kerja ke sofa saat IDLE.
const DESKS = {
  btc_radar: { x: -8.4, z: ROW_BACK_Z, gear: "dual" },
  event_radar: { x: -5.6, z: ROW_BACK_Z, gear: "laptop" },
  autopilot: { x: -1.65, z: ROW_BACK_Z, gear: "laptop" },
  analyzer: { x: 1.15, z: ROW_BACK_Z, gear: "dual" },
  position_manager_routine: { x: 5.15, z: ROW_BACK_Z, gear: "monitor" },
  position_manager_critical: { x: 7.95, z: ROW_BACK_Z, gear: "dual" },
  entry_agent: { x: -7.0, z: ROW_FRONT_Z, variant: "meeting", lane: 2.0, gear: "laptop" },
  risk_broker: { x: -2.4, z: ROW_FRONT_Z, variant: "counter", lane: 1.6, gear: "monitor" },
  telegram_bot: { x: 6.55, z: ROW_FRONT_Z, variant: "mail", lane: -1.4, gear: "laptop" },
};
const DEFAULT_LANE = 1.4; // jarak lorong samping meja (antar meja berjarak 2,8)
const CORRIDOR_Z = 0; // lorong tengah antara baris belakang & depan
const SIDE_AISLE_X = 12.6; // lorong menuju pantry & lounge
const WALK_SPEED = 2.1; // satuan/detik
const MAX_COURIERS = 8;
const MAX_TRIPS = 2; // maksimal agen idle yang sedang ke pantry / sofa bersamaan

// Titik tujuan agen idle.
const POI = {
  coffee: { x: 13.55, z: -4.2, face: Math.PI / 2, label: "☕ ngopi di pantry" },
  water: { x: 13.55, z: -1.7, face: Math.PI / 2, label: "💧 ambil minum" },
  sofa: [
    { x: 13.75, z: 3.55, face: -Math.PI / 2 },
    { x: 13.75, z: 4.85, face: -Math.PI / 2 },
  ],
};

const ZONES = [
  { label: "RADAR", x0: -10.4, x1: -3.7, z0: -5.6, z1: -0.9, tint: "#38bdf8", floor: "carpet" },
  { label: "RISET", x0: -3.3, x1: 2.8, z0: -5.6, z1: -0.9, tint: "#8b5cf6", floor: "carpet" },
  { label: "MONITORING", x0: 3.2, x1: 9.9, z0: -5.6, z1: -0.9, tint: "#14b8a6", floor: "carpet" },
  { label: "RAPAT & EKSEKUSI", x0: -10.4, x1: 0.4, z0: 0.9, z1: 5.6, tint: "#10b981", floor: "carpet" },
  { label: "POJOK POS", x0: 3.2, x1: 9.9, z0: 0.9, z1: 5.6, tint: "#0ea5e9", floor: "carpet" },
  { label: "PANTRY", x0: 11.0, x1: 15, z0: -6.5, z1: -0.6, tint: "#f59e0b", floor: "tile" },
  { label: "LOUNGE", x0: 11.0, x1: 15, z0: 1.4, z1: 6.4, tint: "#a16207", floor: "rug" },
  { label: "RESEPSIONIS", x0: -1.2, x1: 10.2, z0: 6.3, z1: 9, tint: "#64748b", floor: "carpet" },
  { label: "ARSIP", x0: -11, x1: -5.6, z0: 6.3, z1: 9, tint: "#78716c", floor: "carpet" },
];

const SKY = {
  dawn: ["#f6a6a0", "#fcd9a8"],
  day: ["#6cc4f5", "#d6effc"],
  dusk: ["#5b3fa8", "#f29a6b"],
  night: ["#060b1d", "#1b2846"],
};

const CAM_OFFSET = new Vector3(15, 17, 21.5);

function wibPhase() {
  const d = new Date(Date.now() + 7 * 3600 * 1000);
  const hm = d.getUTCHours() * 60 + d.getUTCMinutes();
  if (hm >= 300 && hm < 420) return "dawn";
  if (hm >= 420 && hm < 1020) return "day";
  if (hm >= 1020 && hm < 1110) return "dusk";
  return "night";
}

const rand = (a, b) => a + Math.random() * (b - a);

/* ---------- tekstur yang dibuat dari kode (tanpa file gambar) ---------- */

function canvasTex(w, h, draw, repeat) {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  draw(c.getContext("2d"), w, h);
  const t = new CanvasTexture(c);
  t.colorSpace = SRGBColorSpace;
  t.anisotropy = 8;
  if (repeat) {
    t.wrapS = RepeatWrapping;
    t.wrapT = RepeatWrapping;
    t.repeat.set(repeat[0], repeat[1]);
  }
  return t;
}

function noise(g, w, h, n, alpha, light) {
  for (let i = 0; i < n; i += 1) {
    g.fillStyle = light ? `rgba(255,255,255,${Math.random() * alpha})` : `rgba(0,0,0,${Math.random() * alpha})`;
    g.fillRect(Math.random() * w, Math.random() * h, 1 + Math.random() * 2, 1 + Math.random() * 2);
  }
}

// Lantai parket kayu (bilah memanjang dengan warna & serat bervariasi).
function makeWoodTexture(repeat) {
  return canvasTex(1024, 1024, (g, w, h) => {
    const rows = 16;
    const rh = h / rows;
    for (let r = 0; r < rows; r += 1) {
      let x = -((r * 173) % 400);
      while (x < w) {
        const len = 260 + ((r * 97 + x) % 220);
        const tone = 0.86 + Math.random() * 0.14;
        g.fillStyle = `rgb(${Math.round(214 * tone)},${Math.round(186 * tone)},${Math.round(148 * tone)})`;
        g.fillRect(x, r * rh, len, rh);
        g.strokeStyle = "rgba(120,86,50,0.10)";
        g.lineWidth = 1;
        for (let k = 0; k < 6; k += 1) {
          const y = r * rh + 6 + Math.random() * (rh - 12);
          g.beginPath();
          g.moveTo(x, y);
          g.bezierCurveTo(x + len * 0.3, y + rand(-3, 3), x + len * 0.7, y + rand(-3, 3), x + len, y);
          g.stroke();
        }
        g.fillStyle = "rgba(90,60,30,0.35)";
        g.fillRect(x + len - 1, r * rh, 2, rh);
        x += len;
      }
      g.fillStyle = "rgba(90,60,30,0.30)";
      g.fillRect(0, r * rh, w, 2);
    }
    noise(g, w, h, 5000, 0.05, false);
  }, repeat);
}

// Karpet tile kantor (kotak 50×50 cm dengan serat halus); diwarnai lewat material.color.
function makeCarpetTexture(repeat) {
  return canvasTex(256, 256, (g, w, h) => {
    g.fillStyle = "#ffffff";
    g.fillRect(0, 0, w, h);
    noise(g, w, h, 9000, 0.09, false);
    g.strokeStyle = "rgba(0,0,0,0.10)";
    g.lineWidth = 2;
    g.strokeRect(1, 1, w - 2, h - 2);
  }, repeat);
}

function makeTileTexture(repeat) {
  return canvasTex(256, 256, (g, w, h) => {
    const n = 4;
    const s = w / n;
    for (let i = 0; i < n; i += 1) {
      for (let j = 0; j < n; j += 1) {
        g.fillStyle = (i + j) % 2 ? "#eceff3" : "#f8f9fb";
        g.fillRect(i * s, j * s, s, s);
      }
    }
    g.strokeStyle = "rgba(100,116,139,0.35)";
    g.lineWidth = 2;
    for (let i = 0; i <= n; i += 1) {
      g.beginPath();
      g.moveTo(i * s, 0);
      g.lineTo(i * s, h);
      g.moveTo(0, i * s);
      g.lineTo(w, i * s);
      g.stroke();
    }
  }, repeat);
}

function makeRugTexture() {
  return canvasTex(512, 512, (g, w, h) => {
    g.fillStyle = "#b9a58a";
    g.fillRect(0, 0, w, h);
    g.strokeStyle = "#8d7a60";
    g.lineWidth = 14;
    g.strokeRect(24, 24, w - 48, h - 48);
    g.strokeStyle = "#d8c8b0";
    g.lineWidth = 4;
    g.strokeRect(48, 48, w - 96, h - 96);
    noise(g, w, h, 12000, 0.08, false);
  });
}

// Cat dinding dengan tekstur halus.
function makeWallTexture(repeat) {
  return canvasTex(256, 256, (g, w, h) => {
    g.fillStyle = "#ffffff";
    g.fillRect(0, 0, w, h);
    noise(g, w, h, 6000, 0.035, false);
  }, repeat);
}

function makeKeyboardTexture() {
  return canvasTex(256, 80, (g, w, h) => {
    g.fillStyle = "#2b3242";
    g.fillRect(0, 0, w, h);
    g.fillStyle = "#4b5568";
    for (let r = 0; r < 4; r += 1) {
      for (let c = 0; c < 14; c += 1) g.fillRect(6 + c * 17.6, 6 + r * 18, 14, 14);
    }
  });
}

function makeGlowTexture() {
  return canvasTex(128, 128, (g) => {
    const grd = g.createRadialGradient(64, 64, 0, 64, 64, 64);
    grd.addColorStop(0, "rgba(255,255,255,1)");
    grd.addColorStop(0.45, "rgba(255,255,255,0.35)");
    grd.addColorStop(1, "rgba(255,255,255,0)");
    g.fillStyle = grd;
    g.fillRect(0, 0, 128, 128);
  });
}

function makeTextTexture(text, color, weight = 700, px = 64, spacing = 6) {
  const c = document.createElement("canvas");
  const g = c.getContext("2d");
  const font = `${weight} ${px}px ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`;
  g.font = font;
  g.letterSpacing = `${spacing}px`;
  c.width = Math.ceil(g.measureText(text).width) + 48;
  c.height = Math.round(px * 1.5);
  g.font = font;
  g.letterSpacing = `${spacing}px`;
  g.fillStyle = color;
  g.textBaseline = "middle";
  g.fillText(text, 20, c.height / 2 + 2);
  const t = new CanvasTexture(c);
  t.colorSpace = SRGBColorSpace;
  t.anisotropy = 4;
  return { tex: t, aspect: c.width / c.height };
}

function makeSkyTexture(phase, panes) {
  return canvasTex(512, 128, (g) => {
    const [top, bottom] = SKY[phase];
    const grd = g.createLinearGradient(0, 0, 0, 128);
    grd.addColorStop(0, top);
    grd.addColorStop(1, bottom);
    g.fillStyle = grd;
    g.fillRect(0, 0, 512, 128);
    // Siluet gedung kota di kejauhan.
    g.fillStyle = phase === "night" ? "rgba(15,23,42,0.85)" : "rgba(100,116,139,0.35)";
    for (let i = 0; i < 22; i += 1) {
      const bw = 14 + ((i * 37) % 22);
      const bh = 20 + ((i * 53) % 46);
      g.fillRect(i * 24, 128 - bh, bw, bh);
    }
    if (phase === "night") {
      g.fillStyle = "rgba(255,255,255,0.7)";
      for (let i = 0; i < 40; i += 1) g.fillRect((i * 97) % 512, (i * 37) % 60, 1.5, 1.5);
      g.fillStyle = "rgba(251,191,36,0.6)";
      for (let i = 0; i < 70; i += 1) g.fillRect((i * 53) % 512, 80 + ((i * 7) % 44), 2, 2);
    }
    g.fillStyle = "rgba(226,232,240,0.9)";
    for (let i = 1; i < panes; i += 1) g.fillRect((512 / panes) * i - 3, 0, 6, 128);
  });
}

/* ---------- kontroler utama ---------- */

export function mount(host, deps) {
  const { getAgent, getAgentName, stateColors, fmtCountdown, onSelect, getSelected, getSystem, desks: deskMeta } = deps;

  const probe = document.createElement("canvas");
  if (!(probe.getContext("webgl2") || probe.getContext("webgl"))) {
    throw new Error("Browser ini tidak mendukung WebGL");
  }

  const coarse = window.matchMedia?.("(pointer: coarse)").matches || false;
  const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches || false;
  // Kualitas: "high" = bayangan lembut, resolusi ≤1,5×, 60 FPS saat bergerak / 30 tenang;
  // "eco" = tanpa bayangan, resolusi 1×, 30 FPS saat bergerak / 15 tenang.
  let quality = deps.quality === "eco" || deps.quality === "high" ? deps.quality : coarse ? "eco" : "high";
  const maxDpr = () => (quality === "eco" || coarse ? 1 : 1.5);

  const renderer = new WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, maxDpr()));
  renderer.outputColorSpace = SRGBColorSpace;
  renderer.toneMapping = ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.0;
  renderer.shadowMap.enabled = quality === "high";
  renderer.shadowMap.type = PCFSoftShadowMap;
  renderer.domElement.className = "l3d-canvas";
  host.appendChild(renderer.domElement);

  const labels = new CSS2DRenderer();
  labels.domElement.className = "l3d-labels";
  host.appendChild(labels.domElement);

  const scene = new Scene();
  // Luar gedung gelap (seperti malam/ruang kosong) supaya kantor terang tampak menonjol.
  scene.background = new Color("#0b1220");
  scene.fog = new Fog("#0b1220", 60, 120);
  const camera = new PerspectiveCamera(34, 16 / 9, 0.5, 220);
  const camTarget = new Vector3(ROOM_CENTER.x + 0.5, 0.4, ROOM_CENTER.z - 0.4);
  camera.position.copy(camTarget).add(CAM_OFFSET);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.copy(camTarget);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.minDistance = 7;
  controls.maxDistance = 55;
  controls.maxPolarAngle = 1.36; // jangan sampai kamera masuk ke bawah lantai
  controls.minPolarAngle = 0.2;
  controls.screenSpacePanning = false;
  controls.autoRotateSpeed = 0.35;
  // Scroll mouse men-zoom hanya setelah kanvas diklik; sebelum itu scroll tetap menggulir halaman.
  controls.enableZoom = false;
  controls.update();

  /* ---------- material (palet kantor terang, tetap) ---------- */

  const W = ROOM.x1 - ROOM.x0;
  const D = ROOM.z1 - ROOM.z0;
  const M = {
    wood: new MeshStandardMaterial({ map: makeWoodTexture([W / 4, D / 4]), roughness: 0.62, metalness: 0 }),
    wall: new MeshStandardMaterial({ color: "#eef0f2", map: makeWallTexture([6, 2]), roughness: 0.95 }),
    wallCap: new MeshStandardMaterial({ color: "#9aa3b0", roughness: 0.8 }),
    skirting: new MeshStandardMaterial({ color: "#5b6472", roughness: 0.6 }),
    desk: new MeshStandardMaterial({ color: "#f4f1ea", roughness: 0.5 }),
    deskEdge: new MeshStandardMaterial({ color: "#c9a77c", roughness: 0.55 }),
    metal: new MeshStandardMaterial({ color: "#5a6372", roughness: 0.4, metalness: 0.6 }),
    darkPlastic: new MeshStandardMaterial({ color: "#1f2533", roughness: 0.45, metalness: 0.2 }),
    chair: new MeshStandardMaterial({ color: "#2f3a4d", roughness: 0.75 }),
    skin: new MeshStandardMaterial({ color: "#f0c6a0", roughness: 0.65 }),
    eye: new MeshBasicMaterial({ color: "#0f172a" }),
    shoe: new MeshStandardMaterial({ color: "#1e1b18", roughness: 0.5 }),
    pot: new MeshStandardMaterial({ color: "#e7e2d8", roughness: 0.8 }),
    leaf: new MeshStandardMaterial({ color: "#3f8f5e", roughness: 0.85, flatShading: true }),
    frame: new MeshStandardMaterial({ color: "#3b4250", roughness: 0.5, metalness: 0.4 }),
    mug: new MeshStandardMaterial({ color: "#ffffff", roughness: 0.35 }),
    coffee: new MeshStandardMaterial({ color: "#3b2414", roughness: 0.3 }),
    cabinet: new MeshStandardMaterial({ color: "#a7b0bd", roughness: 0.45, metalness: 0.35 }),
    counter: new MeshStandardMaterial({ color: "#fafafa", roughness: 0.35 }),
    counterBase: new MeshStandardMaterial({ color: "#6b7a8f", roughness: 0.6 }),
    sofa: new MeshStandardMaterial({ color: "#56708f", roughness: 0.9 }),
    glass: new MeshStandardMaterial({ color: "#bfdbfe", roughness: 0.1, metalness: 0.1, transparent: true, opacity: 0.35 }),
    keyboard: new MeshStandardMaterial({ map: makeKeyboardTexture(), roughness: 0.6 }),
    paper: new MeshStandardMaterial({ color: "#f8fafc", roughness: 0.9 }),
  };
  const carpetTex = makeCarpetTexture([1, 1]);
  const tileTex = makeTileTexture([1, 1]);
  const rugTex = makeRugTexture();
  const glowTex = makeGlowTexture();

  const hemi = new HemisphereLight("#ffffff", "#c3cad5", 1.0);
  scene.add(hemi);
  const sun = new DirectionalLight("#ffffff", 1.9);
  sun.position.set(ROOM_CENTER.x + 9, 18, ROOM_CENTER.z + 11);
  sun.target.position.set(ROOM_CENTER.x, 0, ROOM_CENTER.z);
  scene.add(sun.target);
  sun.castShadow = quality === "high";
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.camera.left = -18;
  sun.shadow.camera.right = 18;
  sun.shadow.camera.top = 14;
  sun.shadow.camera.bottom = -14;
  sun.shadow.camera.near = 1;
  sun.shadow.camera.far = 55;
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.02;
  sun.shadow.radius = 4;
  scene.add(sun);
  const BASE_LIGHT = { hemi: new Color("#ffffff"), hemiI: 1.0, sunI: 1.9 };

  const room = new Group();
  scene.add(room);

  function add(mesh, x, y, z, { cast = true, receive = true, parent = room } = {}) {
    mesh.position.set(x, y, z);
    mesh.castShadow = cast;
    mesh.receiveShadow = receive;
    parent.add(mesh);
    return mesh;
  }
  const box = (w, h, d, mat, r = 0.03) => new Mesh(new RoundedBoxGeometry(w, h, d, 2, Math.min(r, w / 2, h / 2, d / 2)), mat);

  /* ---------- lantai ---------- */

  const slab = new Mesh(new RoundedBoxGeometry(W + WALL_T * 2, 0.4, D + WALL_T * 2, 2, 0.1), M.skirting);
  add(slab, ROOM_CENTER.x, -0.2, ROOM_CENTER.z, { cast: false });
  const floor = new Mesh(new PlaneGeometry(W, D), M.wood);
  floor.rotation.x = -Math.PI / 2;
  add(floor, ROOM_CENTER.x, 0.001, ROOM_CENTER.z, { cast: false });

  const floorLabelColor = "rgba(30,41,59,0.40)";
  for (const z of ZONES) {
    const w = z.x1 - z.x0;
    const d = z.z1 - z.z0;
    let mat;
    if (z.floor === "tile") {
      const t = tileTex.clone();
      t.needsUpdate = true;
      t.repeat.set(w / 1.6, d / 1.6);
      mat = new MeshStandardMaterial({ map: t, roughness: 0.3 });
    } else if (z.floor === "rug") {
      mat = new MeshStandardMaterial({ map: rugTex, roughness: 0.95 });
    } else {
      const t = carpetTex.clone();
      t.needsUpdate = true;
      t.repeat.set(w / 0.5, d / 0.5);
      mat = new MeshStandardMaterial({ map: t, color: new Color("#c4cbd6").lerp(new Color(z.tint), 0.16), roughness: 0.98 });
    }
    const inset = z.floor === "rug" ? 0.5 : 0;
    const rug = new Mesh(new PlaneGeometry(w - inset * 2, d - inset * 2), mat);
    rug.rotation.x = -Math.PI / 2;
    add(rug, (z.x0 + z.x1) / 2, 0.006, (z.z0 + z.z1) / 2, { cast: false });
    const { tex, aspect } = makeTextTexture(z.label, floorLabelColor);
    const h = 0.38;
    const lm = new Mesh(new PlaneGeometry(h * aspect, h), new MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false }));
    lm.rotation.x = -Math.PI / 2;
    add(lm, z.x0 + 0.3 + (h * aspect) / 2, 0.012, z.z1 - 0.34, { cast: false, receive: false });
  }

  /* ---------- dinding (4 sisi) dengan cutaway otomatis ---------- */

  // Tiap dinding: segmen-segmen (boleh ada celah pintu), dekorasi menempel di sisi dalam.
  const walls = [];
  function makeWall(name, axis, coord, from, to, inward, gaps = []) {
    const g = new Group();
    room.add(g);
    const decor = new Group();
    room.add(decor);
    const segs = [];
    let cursor = from;
    const pieces = [];
    for (const [a, b] of gaps) {
      pieces.push([cursor, a]);
      cursor = b;
    }
    pieces.push([cursor, to]);
    const outer = coord - (inward * WALL_T) / 2;
    for (const [a, b] of pieces) {
      const len = b - a;
      if (len <= 0.01) continue;
      const mesh = axis === "x" ? box(len, 1, WALL_T, M.wall, 0.02) : box(WALL_T, 1, len, M.wall, 0.02);
      const mid = (a + b) / 2;
      if (axis === "x") mesh.position.set(mid, 0.5, outer);
      else mesh.position.set(outer, 0.5, mid);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      g.add(mesh);
      const cap = axis === "x" ? box(len, 0.04, WALL_T + 0.02, M.wallCap, 0.01) : box(WALL_T + 0.02, 0.04, len, M.wallCap, 0.01);
      if (axis === "x") cap.position.set(mid, 1, outer);
      else cap.position.set(outer, 1, mid);
      g.add(cap);
      const skirt = axis === "x" ? box(len, 0.12, 0.03, M.skirting, 0.01) : box(0.03, 0.12, len, M.skirting, 0.01);
      if (axis === "x") skirt.position.set(mid, 0.06, coord + inward * 0.015);
      else skirt.position.set(coord + inward * 0.015, 0.06, mid);
      room.add(skirt);
      segs.push({ mesh, cap });
    }
    // Ambang di atas celah pintu.
    for (const [a, b] of gaps) {
      const len = b - a;
      const lintel = axis === "x" ? box(len, WALL_H - 2.2, WALL_T, M.wall, 0.02) : box(WALL_T, WALL_H - 2.2, len, M.wall, 0.02);
      if (axis === "x") lintel.position.set((a + b) / 2, 2.2 + (WALL_H - 2.2) / 2, outer);
      else lintel.position.set(outer, 2.2 + (WALL_H - 2.2) / 2, (a + b) / 2);
      decor.add(lintel);
    }
    const center = axis === "x" ? new Vector3((from + to) / 2, 0, coord) : new Vector3(coord, 0, (from + to) / 2);
    const normal = axis === "x" ? new Vector3(0, 0, inward) : new Vector3(inward, 0, 0);
    const wall = { name, axis, coord, inward, segs, decor, center, normal, h: WALL_H, target: WALL_H };
    applyWallHeight(wall, WALL_H);
    walls.push(wall);
    return wall;
  }

  const CUT_H = 0.45; // tinggi dinding saat diturunkan
  function applyWallHeight(wall, h) {
    wall.h = h;
    for (const s of wall.segs) {
      s.mesh.scale.y = h;
      s.mesh.position.y = h / 2;
      s.cap.position.y = h + 0.02;
    }
    wall.decor.visible = h > WALL_H * 0.8;
  }

  const DOOR = { x0: 6.6, x1: 8.2 };
  const wallBack = makeWall("back", "x", ROOM.z0, ROOM.x0 - WALL_T, ROOM.x1 + WALL_T, 1);
  const wallFront = makeWall("front", "x", ROOM.z1, ROOM.x0 - WALL_T, ROOM.x1 + WALL_T, -1, [[DOOR.x0, DOOR.x1]]);
  const wallLeft = makeWall("left", "z", ROOM.x0, ROOM.z0, ROOM.z1, 1);
  const wallRight = makeWall("right", "z", ROOM.x1, ROOM.z0, ROOM.z1, -1);

  // Menempelkan objek ke sisi dalam dinding (u = posisi sepanjang dinding, y = tinggi).
  function onWall(wall, obj, u, y, depth = 0.03) {
    if (wall.axis === "x") {
      obj.position.set(u, y, wall.coord + wall.inward * depth);
      obj.rotation.y = wall.inward > 0 ? 0 : Math.PI;
    } else {
      obj.position.set(wall.coord + wall.inward * depth, y, u);
      obj.rotation.y = wall.inward > 0 ? Math.PI / 2 : -Math.PI / 2;
    }
    wall.decor.add(obj);
    return obj;
  }

  // Jendela: kusen + kaca bergambar langit & kota (mengikuti jam WIB).
  const windows = [];
  function addWindow(wall, u, w, panes = 4) {
    const g = new Group();
    const frame = box(w + 0.16, 1.36, 0.1, M.frame, 0.03);
    frame.position.z = -0.02;
    g.add(frame);
    const mat = new MeshBasicMaterial({ color: "#ffffff", toneMapped: false });
    const glass = new Mesh(new PlaneGeometry(w, 1.2), mat);
    glass.position.z = 0.04;
    g.add(glass);
    const sill = box(w + 0.3, 0.05, 0.18, M.counter, 0.02);
    sill.position.set(0, -0.68, 0.08);
    g.add(sill);
    onWall(wall, g, u, 2.0);
    windows.push({ mat, panes });
  }
  addWindow(wallBack, 0.4, 5.4);
  addWindow(wallLeft, 0.6, 5.0);
  addWindow(wallRight, 4.2, 3.4, 3);
  addWindow(wallFront, -4.2, 5.0);

  // Pintu kaca di dinding depan.
  {
    const door = new Group();
    const frameL = box(0.08, 2.2, 0.12, M.frame, 0.02);
    frameL.position.set(DOOR.x0 + 0.04, 1.1, ROOM.z1);
    const frameR = box(0.08, 2.2, 0.12, M.frame, 0.02);
    frameR.position.set(DOOR.x1 - 0.04, 1.1, ROOM.z1);
    const leaf = new Mesh(new PlaneGeometry(DOOR.x1 - DOOR.x0 - 0.16, 2.1), M.glass);
    leaf.position.set((DOOR.x0 + DOOR.x1) / 2, 1.06, ROOM.z1);
    const handle = box(0.04, 0.5, 0.06, M.metal, 0.02);
    handle.position.set(DOOR.x1 - 0.3, 1.05, ROOM.z1 - 0.05);
    door.add(frameL, frameR, leaf, handle);
    wallFront.decor.add(door);
    const mat = new Mesh(new PlaneGeometry(1.6, 0.9), new MeshStandardMaterial({ color: "#475569", roughness: 1 }));
    mat.rotation.x = -Math.PI / 2;
    add(mat, (DOOR.x0 + DOOR.x1) / 2, 0.009, ROOM.z1 - 0.5, { cast: false });
  }

  // Papan nama kantor di dinding depan (terlihat saat kamera diputar).
  {
    const { tex, aspect } = makeTextTexture("MEXC AI OFFICE", "#0f172a", 800, 72, 8);
    const sign = new Mesh(new PlaneGeometry(0.6 * aspect, 0.6), new MeshBasicMaterial({ map: tex, transparent: true }));
    onWall(wallFront, sign, 2.6, 2.35, 0.04);
  }

  // Layar dari tekstur canvas (TV BTC, video wall PM, jam dinding); digambar ulang ≤ 1×/detik.
  function makeScreen(wall, u, y, w, h, cw, ch, round = false) {
    const canvas = document.createElement("canvas");
    canvas.width = cw;
    canvas.height = ch;
    const tex = new CanvasTexture(canvas);
    tex.colorSpace = SRGBColorSpace;
    tex.anisotropy = 4;
    const g = new Group();
    const frame = round ? new Mesh(new CylinderGeometry(w / 2 + 0.06, w / 2 + 0.06, 0.07, 48), M.frame) : box(w + 0.12, h + 0.12, 0.08, M.darkPlastic, 0.03);
    if (round) frame.rotation.x = Math.PI / 2;
    g.add(frame);
    const screen = new Mesh(round ? new CircleGeometry(w / 2, 48) : new PlaneGeometry(w, h), new MeshBasicMaterial({ map: tex, toneMapped: false }));
    screen.position.z = 0.045;
    g.add(screen);
    onWall(wall, g, u, y, 0.06);
    return { canvas, ctx: canvas.getContext("2d"), tex };
  }

  const tv = makeScreen(wallBack, -7.0, 2.05, 3.4, 1.35, 512, 204);
  const vwall = [5.15, 6.6, 8.05].map((x) => makeScreen(wallBack, x, 2.1, 1.3, 0.95, 256, 188));
  // Jam dinding di area pantry: ruang dinding lapang, tidak berdempetan dengan layar lain.
  const clock = makeScreen(wallBack, 12.9, 2.35, 0.95, 0.95, 256, 256, true);

  /* ---------- meja + avatar ---------- */

  const deskTopGeo = new RoundedBoxGeometry(1.9, 0.06, 0.95, 2, 0.025);
  const deskEdgeGeo = new RoundedBoxGeometry(1.92, 0.03, 0.97, 1, 0.012);
  const legGeo = new RoundedBoxGeometry(0.06, 0.72, 0.8, 1, 0.02);
  const monGeo = new RoundedBoxGeometry(0.72, 0.44, 0.035, 2, 0.015);
  const monScreenGeo = new PlaneGeometry(0.66, 0.38);
  const standGeo = new CylinderGeometry(0.025, 0.04, 0.2, 10);
  const footGeo = new RoundedBoxGeometry(0.22, 0.015, 0.16, 1, 0.006);
  const kbGeo = new RoundedBoxGeometry(0.46, 0.022, 0.15, 1, 0.008);
  const kbTopGeo = new PlaneGeometry(0.44, 0.13);
  const mouseGeo = new SphereGeometry(0.035, 12, 8);
  const lapBaseGeo = new RoundedBoxGeometry(0.42, 0.018, 0.3, 1, 0.008);
  const lapLidGeo = new RoundedBoxGeometry(0.42, 0.28, 0.012, 1, 0.006);
  const lapScreenGeo = new PlaneGeometry(0.38, 0.24);
  const mugGeo = new CylinderGeometry(0.045, 0.04, 0.1, 16);
  const mugHandleGeo = new TorusGeometry(0.025, 0.008, 6, 12, Math.PI);
  const coffeeGeo = new CircleGeometry(0.04, 16);
  const stripGeo = new RoundedBoxGeometry(1.7, 0.03, 0.03, 1, 0.012);
  const seatGeo = new RoundedBoxGeometry(0.56, 0.09, 0.52, 2, 0.04);
  const backGeo = new RoundedBoxGeometry(0.56, 0.6, 0.07, 2, 0.04);
  const chairPostGeo = new CylinderGeometry(0.035, 0.035, 0.4, 8);
  const chairBaseGeo = new CylinderGeometry(0.28, 0.28, 0.03, 5);
  const bodyGeo = new CapsuleGeometry(0.21, 0.34, 6, 14);
  const headGeo = new SphereGeometry(0.19, 22, 16);
  const hairGeo = new SphereGeometry(0.205, 22, 12, 0, Math.PI * 2, 0, Math.PI * 0.5);
  const eyeGeo = new SphereGeometry(0.022, 8, 6);
  const armGeo = new CapsuleGeometry(0.058, 0.3, 4, 8);
  const handGeo = new SphereGeometry(0.055, 10, 8);
  const thighGeo = new CapsuleGeometry(0.08, 0.26, 4, 8);
  const shinGeo = new CapsuleGeometry(0.068, 0.36, 4, 8);
  const shoeGeo = new RoundedBoxGeometry(0.13, 0.07, 0.22, 1, 0.03);
  const glowGeo = new CircleGeometry(1.5, 32);
  const ringGeo = new RingGeometry(1.15, 1.25, 48);
  const folderGeo = new RoundedBoxGeometry(0.3, 0.05, 0.38, 1, 0.015);
  const cardGeo = new RoundedBoxGeometry(0.12, 0.15, 0.02, 1, 0.01);
  const kbTopMat = M.keyboard;

  // Pose kaki: duduk (paha ke depan, betis turun) vs berdiri; tinggi pinggul berdiri = STAND_Y.
  const HIP_Y = 0.6;
  const STAND_Y = 0.36;
  const SIT_HIP = -1.5;
  const SIT_KNEE = 1.5;

  function makeChair(mat = M.chair) {
    const ch = new Group();
    const seat = new Mesh(seatGeo, mat);
    seat.position.y = 0.47;
    seat.castShadow = true;
    ch.add(seat);
    const back = new Mesh(backGeo, mat);
    back.position.set(0, 0.82, -0.24);
    back.castShadow = true;
    ch.add(back);
    const post = new Mesh(chairPostGeo, M.metal);
    post.position.y = 0.23;
    ch.add(post);
    const base = new Mesh(chairBaseGeo, M.metal);
    base.position.y = 0.03;
    ch.add(base);
    return ch;
  }

  function makeMug(color = "#ffffff") {
    const g = new Group();
    const mat = color === "#ffffff" ? M.mug : new MeshStandardMaterial({ color, roughness: 0.35 });
    const cup = new Mesh(mugGeo, mat);
    cup.castShadow = true;
    g.add(cup);
    const handle = new Mesh(mugHandleGeo, mat);
    handle.rotation.z = -Math.PI / 2;
    handle.position.set(0.048, 0, 0);
    g.add(handle);
    const coffee = new Mesh(coffeeGeo, M.coffee);
    coffee.rotation.x = -Math.PI / 2;
    coffee.position.y = 0.045;
    g.add(coffee);
    return g;
  }

  function makeLaptop(screenMat) {
    const g = new Group();
    const base = new Mesh(lapBaseGeo, M.metal);
    base.castShadow = true;
    g.add(base);
    const kb = new Mesh(new PlaneGeometry(0.38, 0.16), kbTopMat);
    kb.rotation.x = -Math.PI / 2;
    kb.position.set(0, 0.011, -0.03);
    g.add(kb);
    const hinge = new Group();
    hinge.position.set(0, 0.01, 0.15);
    hinge.rotation.x = 0.32; // layar terbuka ±108°, condong menjauhi pengguna
    const lid = new Mesh(lapLidGeo, M.metal);
    lid.position.y = 0.14;
    lid.castShadow = true;
    hinge.add(lid);
    const scr = new Mesh(lapScreenGeo, screenMat);
    scr.position.set(0, 0.14, -0.008);
    scr.rotation.y = Math.PI;
    hinge.add(scr);
    g.add(hinge);
    return g;
  }

  function makeMonitor(screenMat) {
    const g = new Group();
    const foot = new Mesh(footGeo, M.darkPlastic);
    g.add(foot);
    const stand = new Mesh(standGeo, M.darkPlastic);
    stand.position.y = 0.1;
    g.add(stand);
    const bezel = new Mesh(monGeo, M.darkPlastic);
    bezel.position.y = 0.4;
    bezel.castShadow = true;
    g.add(bezel);
    const scr = new Mesh(monScreenGeo, screenMat);
    scr.position.set(0, 0.4, -0.02);
    scr.rotation.y = Math.PI;
    g.add(scr);
    return g;
  }

  function makeAvatar(shirt, hair, pants = "#334155") {
    const root = new Group();
    const shirtMat = new MeshStandardMaterial({ color: shirt, roughness: 0.6 });
    const hairMat = new MeshStandardMaterial({ color: hair, roughness: 0.75 });
    const pantsMat = new MeshStandardMaterial({ color: pants, roughness: 0.75 });
    const body = new Mesh(bodyGeo, shirtMat);
    body.position.y = 0.87;
    body.castShadow = true;
    root.add(body);
    const head = new Group();
    head.position.y = 1.4;
    const skull = new Mesh(headGeo, M.skin);
    skull.castShadow = true;
    head.add(skull);
    const hairMesh = new Mesh(hairGeo, hairMat);
    hairMesh.rotation.x = -0.25;
    hairMesh.position.set(0, 0.02, -0.02);
    head.add(hairMesh);
    for (const ex of [-0.066, 0.066]) {
      const eye = new Mesh(eyeGeo, M.eye);
      eye.position.set(ex, 0.0, 0.176);
      head.add(eye);
    }
    root.add(head);
    const arms = [];
    const hands = [];
    for (const side of [-1, 1]) {
      const pivot = new Group();
      pivot.position.set(0.26 * side, 1.06, 0);
      const arm = new Mesh(armGeo, shirtMat);
      arm.position.y = -0.18;
      arm.castShadow = true;
      pivot.add(arm);
      const hand = new Mesh(handGeo, M.skin);
      hand.position.y = -0.38;
      pivot.add(hand);
      pivot.rotation.x = -0.9;
      root.add(pivot);
      arms.push(pivot);
      hands.push(hand);
    }
    // Mug di tangan kanan (tampil saat menyeruput / membawa kopi dari pantry).
    const handMug = makeMug();
    handMug.position.set(0, -0.42, 0.05);
    handMug.rotation.x = Math.PI / 2;
    handMug.visible = false;
    arms[1].add(handMug);
    // Laptop di pangkuan (saat kerja di sofa).
    const lapLaptop = makeLaptop(new MeshBasicMaterial({ color: "#7dd3fc" }));
    lapLaptop.position.set(0, 0.72, 0.42);
    lapLaptop.visible = false;
    root.add(lapLaptop);
    // Kaki: pinggul → paha → lutut → betis → sepatu.
    const legs = [];
    for (const side of [-1, 1]) {
      const hip = new Group();
      hip.position.set(0.1 * side, HIP_Y, 0);
      const thigh = new Mesh(thighGeo, pantsMat);
      thigh.position.y = -0.2;
      thigh.castShadow = true;
      hip.add(thigh);
      const knee = new Group();
      knee.position.y = -0.4;
      const shin = new Mesh(shinGeo, pantsMat);
      shin.position.y = -0.25;
      shin.castShadow = true;
      knee.add(shin);
      const shoe = new Mesh(shoeGeo, M.shoe);
      shoe.position.set(0, -0.52, 0.05);
      shoe.castShadow = true;
      knee.add(shoe);
      hip.add(knee);
      root.add(hip);
      legs.push({ hip, knee });
    }
    const av = { root, body, head, arms, hands, legs, handMug, lapLaptop, shirtMat, hairMat, pantsMat };
    poseSit(av, 1);
    return av;
  }

  // e = 1 duduk penuh, 0 berdiri.
  function poseSit(av, e) {
    av.legs.forEach((l) => {
      l.hip.rotation.x = SIT_HIP * e;
      l.knee.rotation.x = SIT_KNEE * e;
    });
  }

  function disposeAvatar(av) {
    av.root.removeFromParent();
    av.shirtMat.dispose();
    av.hairMat.dispose();
    av.pantsMat.dispose();
  }

  /* ---------- perabot pendukung ---------- */

  function makePlant(x, z, s = 1) {
    const g = new Group();
    const pot = new Mesh(new CylinderGeometry(0.3, 0.24, 0.5, 18), M.pot);
    pot.position.y = 0.25;
    pot.castShadow = true;
    g.add(pot);
    for (const [px, py, pz, sc] of [[0, 0.95, 0, 1], [0.16, 1.35, 0.05, 0.7], [-0.14, 1.25, -0.08, 0.65]]) {
      const l = new Mesh(new IcosahedronGeometry(0.5, 0), M.leaf);
      l.position.set(px, py, pz);
      l.scale.setScalar(sc);
      l.castShadow = true;
      g.add(l);
    }
    g.position.set(x, 0, z);
    g.scale.setScalar(s);
    room.add(g);
  }
  for (const [px, pz, s] of [[-10.4, -5.9, 1.1], [10.3, -5.9, 1.2], [-10.4, 5.4, 0.95], [1.0, 5.4, 0.85], [10.4, 0.4, 0.9], [14.4, 6.4, 1.1], [5.6, 8.4, 0.9]]) {
    makePlant(px, pz, s);
  }

  // Pantry: meja dapur + kabinet atas, mesin kopi, dispenser air, kulkas, meja bulat + bangku.
  {
    const cx = 14.55;
    const base = box(0.85, 0.88, 3.4, M.counterBase, 0.03);
    add(base, cx, 0.44, -4.4);
    const top = box(0.95, 0.06, 3.5, M.counter, 0.02);
    add(top, cx - 0.04, 0.91, -4.4);
    const upper = box(0.45, 0.75, 3.4, M.counter, 0.03);
    add(upper, cx + 0.2, 2.35, -4.4);
    wallRight.decor.add(upper);
    // Mesin kopi.
    const machine = box(0.45, 0.55, 0.42, M.darkPlastic, 0.05);
    add(machine, cx - 0.05, 1.22, -4.2);
    const spout = box(0.12, 0.08, 0.1, M.metal, 0.02);
    add(spout, cx - 0.3, 1.08, -4.2);
    const cup = new Mesh(new CylinderGeometry(0.05, 0.04, 0.09, 14), M.mug);
    add(cup, cx - 0.32, 0.98, -4.2);
    const light = new Mesh(new SphereGeometry(0.025, 8, 6), new MeshBasicMaterial({ color: "#22c55e" }));
    add(light, cx - 0.28, 1.4, -4.05, { cast: false });
    // Toples & gelas.
    for (let i = 0; i < 3; i += 1) {
      const jar = new Mesh(new CylinderGeometry(0.07, 0.07, 0.18, 14), M.glass);
      add(jar, cx - 0.1, 1.03, -5.4 + i * 0.22);
    }
    // Kulkas di pojok.
    const fridge = box(0.75, 1.9, 0.75, M.cabinet, 0.05);
    add(fridge, cx - 0.05, 0.95, -6.05);
    const fh = box(0.03, 0.6, 0.04, M.metal, 0.01);
    add(fh, cx - 0.44, 1.2, -5.8);
    // Dispenser air.
    const disp = box(0.4, 1.0, 0.4, M.counter, 0.04);
    add(disp, cx, 0.5, -1.7);
    const bottle = new Mesh(new CylinderGeometry(0.15, 0.15, 0.45, 18), new MeshStandardMaterial({ color: "#7dd3fc", roughness: 0.1, transparent: true, opacity: 0.6 }));
    add(bottle, cx, 1.25, -1.7);
    const tap = box(0.08, 0.06, 0.06, M.metal, 0.01);
    add(tap, cx - 0.22, 0.75, -1.7);
    // Meja bulat + 2 bangku.
    const tableTop = new Mesh(new CylinderGeometry(0.5, 0.5, 0.05, 32), M.desk);
    add(tableTop, 12.1, 0.75, -5.6);
    const leg = new Mesh(new CylinderGeometry(0.05, 0.2, 0.73, 12), M.metal);
    add(leg, 12.1, 0.37, -5.6);
    for (const sx of [11.4, 12.8]) {
      const seat = new Mesh(new CylinderGeometry(0.2, 0.2, 0.06, 18), M.sofa);
      add(seat, sx, 0.62, -5.6);
      const sl = new Mesh(new CylinderGeometry(0.03, 0.12, 0.6, 10), M.metal);
      add(sl, sx, 0.3, -5.6);
    }
  }

  // Lounge: sofa menghadap meja kopi, karpet, lampu berdiri.
  const sofaSeatsTaken = [false, false];
  {
    const sx = 14.35;
    const base = box(0.85, 0.42, 2.6, M.sofa, 0.1);
    add(base, sx, 0.21, 4.2);
    const back = box(0.25, 0.55, 2.6, M.sofa, 0.1);
    add(back, sx + 0.33, 0.68, 4.2);
    for (const az of [2.85, 5.55]) {
      const arm = box(0.85, 0.32, 0.22, M.sofa, 0.08);
      add(arm, sx, 0.58, az);
    }
    for (const cz of [3.55, 4.85]) {
      const cushion = box(0.7, 0.12, 1.2, new MeshStandardMaterial({ color: "#6886a8", roughness: 0.95 }), 0.06);
      add(cushion, sx - 0.05, 0.47, cz);
    }
    const ct = box(0.6, 0.06, 1.3, M.deskEdge, 0.03);
    add(ct, 12.45, 0.42, 4.2);
    for (const [lx, lz] of [[12.2, 3.6], [12.7, 3.6], [12.2, 4.8], [12.7, 4.8]]) {
      const l = new Mesh(new CylinderGeometry(0.025, 0.025, 0.4, 8), M.metal);
      add(l, lx, 0.2, lz);
    }
    const mag = box(0.3, 0.02, 0.4, M.paper, 0.005);
    add(mag, 12.4, 0.46, 4.0);
    // Lampu berdiri.
    const pole = new Mesh(new CylinderGeometry(0.025, 0.025, 1.6, 8), M.metal);
    add(pole, 14.5, 0.8, 6.1);
    const shade = new Mesh(new CylinderGeometry(0.18, 0.28, 0.32, 20, 1, true), new MeshStandardMaterial({ color: "#f5ecd8", emissive: "#ffd9a0", emissiveIntensity: 0.2, side: DoubleSide }));
    add(shade, 14.5, 1.65, 6.1);
    var loungeLampShade = shade;
  }

  // Resepsionis: meja depan untuk tamu, kursi tamu, bel, bangku tunggu.
  {
    const rx = 3.4;
    const rz = 7.3;
    const desk = box(2.8, 1.05, 0.6, M.deskEdge, 0.05);
    add(desk, rx, 0.525, rz);
    const top = box(3.0, 0.06, 0.75, M.counter, 0.02);
    add(top, rx, 1.08, rz + 0.05);
    const inner = box(2.6, 0.05, 0.45, M.desk, 0.02);
    add(inner, rx, 0.76, rz - 0.4);
    const mon = box(0.6, 0.38, 0.04, M.darkPlastic, 0.02);
    add(mon, rx - 0.6, 1.0, rz - 0.42);
    const bell = new Mesh(new SphereGeometry(0.07, 14, 8, 0, Math.PI * 2, 0, Math.PI / 2), M.metal);
    add(bell, rx + 0.9, 1.11, rz + 0.15);
    const flowers = new Mesh(new IcosahedronGeometry(0.14, 0), new MeshStandardMaterial({ color: "#f472b6", flatShading: true }));
    add(flowers, rx - 1.1, 1.25, rz + 0.1);
    const vase = new Mesh(new CylinderGeometry(0.06, 0.05, 0.18, 12), M.glass);
    add(vase, rx - 1.1, 1.17, rz + 0.1);
    const chairR = makeChair();
    chairR.position.set(rx, 0, rz - 0.85);
    room.add(chairR);
    for (const gx of [rx - 0.6, rx + 0.6]) {
      const gc = makeChair(new MeshStandardMaterial({ color: "#7c8aa0", roughness: 0.8 }));
      gc.position.set(gx, 0, rz + 1.05);
      gc.rotation.y = Math.PI;
      room.add(gc);
    }
    // Bangku tunggu dekat pintu.
    const bench = box(1.8, 0.42, 0.55, M.sofa, 0.08);
    add(bench, 9.4, 0.21, 8.45);
    const bback = box(1.8, 0.5, 0.16, M.sofa, 0.06);
    add(bback, 9.4, 0.62, 8.78);
  }

  // Arsip: lemari berkas berlaci di dinding kiri + meja berkas dengan tumpukan map/binder.
  {
    for (const cz of [6.75, 7.55, 8.35]) {
      const cab = box(0.6, 1.35, 0.75, M.cabinet, 0.03);
      add(cab, -10.65, 0.675, cz);
      for (let i = 0; i < 4; i += 1) {
        const line = box(0.02, 0.01, 0.62, M.metal, 0.003);
        add(line, -10.34, 0.33 * (i + 1), cz, { cast: false });
        const h = box(0.03, 0.03, 0.18, M.metal, 0.01);
        add(h, -10.33, 0.33 * i + 0.17, cz, { cast: false });
      }
      for (let i = 0; i < 4; i += 1) {
        const b = box(0.12, 0.3, 0.26, new MeshStandardMaterial({ color: ["#2563eb", "#dc2626", "#16a34a", "#f59e0b"][i], roughness: 0.6 }), 0.01);
        add(b, -10.6, 1.5, cz - 0.24 + i * 0.15);
      }
    }
    const ft = box(1.8, 0.06, 0.9, M.desk, 0.02);
    add(ft, -8.0, 0.76, 7.6);
    for (const [lx, lz] of [[-8.8, 7.25], [-7.2, 7.25], [-8.8, 7.95], [-7.2, 7.95]]) {
      const l = box(0.06, 0.73, 0.06, M.metal, 0.01);
      add(l, lx, 0.37, lz);
    }
    const colors = ["#2563eb", "#0f766e", "#b45309", "#7c3aed", "#dc2626"];
    for (let s = 0; s < 3; s += 1) {
      for (let i = 0; i < 4 + s; i += 1) {
        const f = box(0.34, 0.04, 0.26, new MeshStandardMaterial({ color: colors[(i + s) % colors.length], roughness: 0.7 }), 0.005);
        f.rotation.y = rand(-0.15, 0.15);
        add(f, -8.6 + s * 0.55, 0.81 + i * 0.045, 7.55 + rand(-0.05, 0.05));
      }
    }
    const box1 = box(0.5, 0.35, 0.4, new MeshStandardMaterial({ color: "#c8a46e", roughness: 0.9 }), 0.01);
    add(box1, -6.6, 0.18, 8.4);
  }

  const units = new Map();
  const pickables = [];
  const PANTS = ["#334155", "#1e293b", "#3f3f46", "#44403c", "#1f2937"];

  function makeUnit(id, idx) {
    const pos = DESKS[id];
    const meta = deskMeta.find((d) => d.id === id) || {};
    const g = new Group();
    g.position.set(pos.x, 0, pos.z);
    room.add(g);

    let topY;
    if (pos.variant === "meeting") {
      const top = new Mesh(new CylinderGeometry(1.05, 1.05, 0.06, 48), M.desk);
      top.position.set(0, 0.76, 0.15);
      top.castShadow = true;
      top.receiveShadow = true;
      g.add(top);
      const edge = new Mesh(new CylinderGeometry(1.07, 1.07, 0.03, 48), M.deskEdge);
      edge.position.set(0, 0.725, 0.15);
      g.add(edge);
      const post = new Mesh(new CylinderGeometry(0.08, 0.25, 0.72, 16), M.metal);
      post.position.set(0, 0.36, 0.15);
      post.castShadow = true;
      g.add(post);
      for (const [cx, cz, ry] of [[-1.25, 0.55, Math.PI / 2.4], [1.25, 0.55, -Math.PI / 2.4], [0, 1.35, Math.PI]]) {
        const ch = makeChair();
        ch.position.set(cx, 0, cz);
        ch.rotation.y = ry;
        g.add(ch);
      }
      // Kertas rapat & gelas air.
      for (const [px, pz] of [[-0.5, 0.4], [0.45, 0.55], [0, 0.85]]) {
        const p = box(0.22, 0.005, 0.3, M.paper, 0.002);
        p.position.set(px, 0.795, pz);
        p.rotation.y = rand(-0.4, 0.4);
        g.add(p);
      }
      topY = 0.79;
    } else if (pos.variant === "counter") {
      const top = box(2.4, 0.08, 0.8, M.counter, 0.03);
      top.position.set(0, 1.02, 0.2);
      top.castShadow = true;
      g.add(top);
      const body = box(2.3, 1.0, 0.7, M.deskEdge, 0.05);
      body.position.set(0, 0.5, 0.2);
      body.castShadow = true;
      body.receiveShadow = true;
      g.add(body);
      topY = 1.06;
    } else {
      const top = new Mesh(deskTopGeo, M.desk);
      top.position.set(0, 0.76, 0);
      top.castShadow = true;
      top.receiveShadow = true;
      g.add(top);
      const edge = new Mesh(deskEdgeGeo, M.deskEdge);
      edge.position.set(0, 0.725, 0);
      g.add(edge);
      for (const lx of [-0.9, 0.9]) {
        const leg = new Mesh(legGeo, M.metal);
        leg.position.set(lx, 0.36, 0);
        leg.castShadow = true;
        g.add(leg);
      }
      // Laci kecil di bawah meja.
      const drawer = box(0.42, 0.5, 0.6, M.cabinet, 0.03);
      drawer.position.set(0.55, 0.26, 0.05);
      drawer.castShadow = true;
      g.add(drawer);
      topY = 0.79;
    }

    // Perangkat kerja menghadap kursi (layar ke arah -z / ke agen).
    const screenMat = new MeshBasicMaterial({ color: "#0b1220", toneMapped: false });
    const gearZ = pos.variant === "meeting" ? -0.25 : pos.variant === "counter" ? 0.3 : 0.18;
    let deskLaptop = null;
    if (pos.gear === "laptop") {
      deskLaptop = makeLaptop(screenMat);
      deskLaptop.position.set(0, topY, gearZ - 0.12);
      g.add(deskLaptop);
    } else {
      const xs = pos.gear === "dual" ? [-0.38, 0.38] : [0];
      for (const mx of xs) {
        const mon = makeMonitor(screenMat);
        mon.position.set(mx, topY, gearZ);
        if (xs.length > 1) mon.rotation.y = mx < 0 ? -0.18 : 0.18;
        g.add(mon);
      }
      // Keyboard + mouse.
      const kb = new Mesh(kbGeo, M.darkPlastic);
      kb.position.set(0, topY + 0.011, gearZ - 0.42);
      kb.castShadow = true;
      g.add(kb);
      const kbTop = new Mesh(kbTopGeo, kbTopMat);
      kbTop.rotation.x = -Math.PI / 2;
      kbTop.rotation.z = Math.PI;
      kbTop.position.set(0, topY + 0.023, gearZ - 0.42);
      g.add(kbTop);
      const mouse = new Mesh(mouseGeo, M.darkPlastic);
      mouse.scale.set(0.8, 0.45, 1.2);
      mouse.position.set(0.36, topY + 0.015, gearZ - 0.42);
      g.add(mouse);
      const pad = box(0.24, 0.004, 0.2, M.darkPlastic, 0.002);
      pad.position.set(0.36, topY + 0.002, gearZ - 0.42);
      g.add(pad);
    }
    // Kopi di meja + sedikit kertas.
    const deskMug = makeMug(["#ffffff", "#fde68a", "#bfdbfe", "#fecaca"][idx % 4]);
    deskMug.position.set(pos.variant === "meeting" ? -0.55 : -0.62, topY + 0.05, gearZ - 0.38);
    g.add(deskMug);
    if (pos.variant !== "meeting") {
      const paper = box(0.21, 0.004, 0.29, M.paper, 0.002);
      paper.position.set(0.7, topY + 0.003, gearZ - 0.25);
      paper.rotation.y = 0.3;
      g.add(paper);
    }

    // Strip status menyala di tepi depan meja.
    const stripMat = new MeshBasicMaterial({ color: "#64748b", toneMapped: false });
    const strip = new Mesh(stripGeo, stripMat);
    if (pos.variant === "meeting") {
      strip.geometry = new RingGeometry(1.07, 1.12, 64);
      strip.rotation.x = -Math.PI / 2;
      strip.position.set(0, 0.712, 0.15);
      stripMat.side = DoubleSide;
    } else if (pos.variant === "counter") {
      strip.scale.x = 1.3;
      strip.position.set(0, 1.0, 0.61);
    } else {
      strip.position.set(0, 0.73, 0.49);
    }
    g.add(strip);

    // Kotak surat kurir Telegram.
    let mailFlag = null;
    if (pos.variant === "mail") {
      const mb = box(0.45, 0.4, 0.55, new MeshStandardMaterial({ color: "#0ea5e9", roughness: 0.5 }), 0.08);
      mb.position.set(1.45, 0.95, 0.1);
      mb.castShadow = true;
      g.add(mb);
      const post = new Mesh(new CylinderGeometry(0.04, 0.04, 0.75, 8), M.metal);
      post.position.set(1.45, 0.38, 0.1);
      g.add(post);
      mailFlag = box(0.04, 0.2, 0.22, new MeshStandardMaterial({ color: "#ef4444" }), 0.01);
      mailFlag.position.set(1.7, 1.05, 0.25);
      g.add(mailFlag);
    }

    // Kursi + avatar di belakang meja (menghadap penonton/+z).
    const seatZ = pos.variant === "meeting" ? -1.0 : pos.variant === "counter" ? -0.55 : -0.72;
    const seatY = pos.variant === "counter" ? 0.18 : 0;
    const chair = makeChair();
    chair.position.set(0, seatY, seatZ);
    g.add(chair);
    if (seatY > 0) {
      const ext = new Mesh(new CylinderGeometry(0.035, 0.035, seatY + 0.05, 8), M.metal);
      ext.position.set(0, seatY / 2, seatZ);
      g.add(ext);
      const footrest = new Mesh(new TorusGeometry(0.22, 0.015, 6, 24), M.metal);
      footrest.rotation.x = Math.PI / 2;
      footrest.position.set(0, 0.32, seatZ);
      g.add(footrest);
    }

    const avatar = makeAvatar(meta.shirt || "#38bdf8", meta.hair || "#e2e8f0", PANTS[idx % PANTS.length]);
    avatar.root.position.set(0, seatY, seatZ + 0.04);
    g.add(avatar.root);

    const glowMat = new MeshBasicMaterial({ map: glowTex, color: "#38bdf8", transparent: true, opacity: 0, blending: AdditiveBlending, depthWrite: false });
    const glow = new Mesh(glowGeo, glowMat);
    glow.rotation.x = -Math.PI / 2;
    glow.position.set(0, 0.02, -0.2);
    g.add(glow);
    const ringMat = new MeshBasicMaterial({ color: meta.accent || "#38bdf8", transparent: true, opacity: 0, depthWrite: false });
    const ring = new Mesh(ringGeo, ringMat);
    ring.rotation.x = -Math.PI / 2;
    ring.position.set(0, 0.025, -0.2);
    g.add(ring);

    const hit = new Mesh(new RoundedBoxGeometry(2.4, 1.8, 2.2, 1, 0.1), new MeshBasicMaterial({ visible: false }));
    hit.position.set(0, 0.9, -0.2);
    hit.userData.agentId = id;
    g.add(hit);
    pickables.push(hit);

    // Jangkar nol-ukuran mengikuti titik 3D; pil label di dalamnya bisa diangkat (dengan garis penunjuk)
    // oleh layoutTags() agar tidak bertabrakan dengan label lain.
    const anchor = document.createElement("div");
    anchor.className = "l3d-anchor";
    anchor.innerHTML = `<span class="l3d-leader"></span><div class="l3d-tag"><span class="l3d-dot"></span><span class="l3d-name"></span><span class="l3d-meta"><span class="l3d-state"></span><span class="l3d-cd"></span><span class="l3d-act"></span></span></div>`;
    const tag = anchor.querySelector(".l3d-tag");
    const tagObj = new CSS2DObject(anchor);
    tagObj.position.set(0, pos.variant === "counter" ? 2.35 : 2.15, seatZ + 0.05);
    g.add(tagObj);

    const unit = {
      id,
      idx,
      group: g,
      avatar,
      chair,
      screenMat,
      stripMat,
      glowMat,
      ringMat,
      mailFlag,
      deskMug,
      deskLaptop,
      tag,
      anchor,
      tagObj,
      leader: anchor.querySelector(".l3d-leader"),
      size: null, // ukuran pil {full, compact} — diukur ulang saat teks berubah
      layout: { mode: "", off: -1 },
      els: {
        name: tag.querySelector(".l3d-name"),
        state: tag.querySelector(".l3d-state"),
        cd: tag.querySelector(".l3d-cd"),
        act: tag.querySelector(".l3d-act"),
      },
      st: "",
      out: false, // sedang berjalan (antar map / ke pantry / ke sofa)
      seatY,
      seatLocalZ: seatZ + 0.04,
      seatWorld: { x: pos.x, z: pos.z + seatZ + 0.04 },
      color: new Color("#64748b"),
      target: new Color("#64748b"),
      phase: Math.random() * Math.PI * 2,
      nextSipAt: performance.now() / 1000 + rand(6, 25),
      sipStart: -1,
      nextTripAt: performance.now() / 1000 + rand(20, 80),
    };
    units.set(id, unit);
    return unit;
  }

  Object.keys(DESKS).forEach((id, i) => makeUnit(id, i));

  /* ---------- perlengkapan dinding & suasana mengikuti kondisi sistem ---------- */

  function stOf(id) {
    return String(getAgent(id).state || "IDLE").toUpperCase();
  }

  function drawTv(t) {
    const g = tv.ctx;
    const alert = stOf("btc_radar") === "ALERT";
    const off = stOf("btc_radar") === "OFF";
    g.fillStyle = alert ? "#2a0b12" : "#081426";
    g.fillRect(0, 0, 512, 204);
    g.strokeStyle = "rgba(148,163,184,0.12)";
    g.lineWidth = 1;
    for (let y = 50; y < 204; y += 30) {
      g.beginPath();
      g.moveTo(16, y);
      g.lineTo(496, y);
      g.stroke();
    }
    g.font = "700 22px ui-sans-serif, system-ui, sans-serif";
    g.fillStyle = "#e2e8f0";
    g.fillText("BTC / USDT", 18, 32);
    g.font = "700 15px ui-monospace, Menlo, monospace";
    g.fillStyle = off ? "#64748b" : alert ? "#f87171" : "#4ade80";
    const label = off ? "RADAR OFF" : alert ? "BTC SHOCK" : "NORMAL";
    g.fillText(label, 494 - g.measureText(label).width, 32);
    if (!off) {
      g.beginPath();
      for (let i = 0; i <= 48; i += 1) {
        const x = 18 + i * 10;
        const base = alert ? 70 + i * 2.3 : 130 - Math.sin(i * 0.35) * 22 - i * 0.6;
        const y = base + Math.sin(i * 1.7 + t * 0.9) * 4;
        if (i) g.lineTo(x, y);
        else g.moveTo(x, y);
      }
      g.strokeStyle = alert ? "#ef4444" : "#22c55e";
      g.lineWidth = 3;
      g.stroke();
    }
    tv.tex.needsUpdate = true;
  }

  function drawVideoWall(t, sys) {
    const sts = [stOf("position_manager_routine"), "MID", stOf("position_manager_critical")];
    const names = ["PM ROUTINE", "POSISI", "PM CRITICAL"];
    const openPos = Number(sys.open_positions_count || 0);
    vwall.forEach((scr, idx) => {
      const g = scr.ctx;
      const st = sts[idx];
      const off = st === "OFF";
      const alert = st === "ALERT";
      g.fillStyle = off ? "#060a14" : alert ? "#2a0b12" : "#081426";
      g.fillRect(0, 0, 256, 188);
      g.font = "700 15px ui-monospace, Menlo, monospace";
      g.fillStyle = off ? "#475569" : "#94a3b8";
      g.fillText(names[idx], 14, 26);
      if (off) {
        g.fillText("OFF", 14, 52);
      } else if (idx === 1) {
        g.font = "800 64px ui-sans-serif, system-ui, sans-serif";
        g.fillStyle = openPos > 0 ? "#38bdf8" : "#64748b";
        g.fillText(String(openPos), 14, 112);
        g.font = "600 15px ui-sans-serif, system-ui, sans-serif";
        g.fillStyle = "#94a3b8";
        g.fillText(`pending ${Number(sys.pending_orders_count || 0)}`, 14, 150);
      } else {
        for (let i = 0; i < 7; i += 1) {
          const h = 24 + ((i * 29 + idx * 13) % 70) + (st === "WORKING" ? Math.abs(Math.sin(t * 2 + i)) * 26 : 0);
          g.fillStyle = alert ? "#ef4444" : i % 2 ? "#38bdf8" : "#22c55e";
          g.fillRect(16 + i * 33, 170 - h, 20, h);
        }
      }
      scr.tex.needsUpdate = true;
    });
  }

  const PHASE_ICON = { dawn: "🌅", day: "☀️", dusk: "🌅", night: "🌙" };

  function drawClock() {
    const g = clock.ctx;
    const d = new Date(Date.now() + 7 * 3600 * 1000);
    const h = d.getUTCHours();
    const m = d.getUTCMinutes();
    const s = d.getUTCSeconds();
    g.fillStyle = "#f8fafc";
    g.fillRect(0, 0, 256, 256);
    g.save();
    g.translate(128, 128);
    g.fillStyle = "#334155";
    for (let i = 0; i < 12; i += 1) {
      g.save();
      g.rotate((i / 12) * Math.PI * 2);
      g.fillRect(-3, -116, 6, i % 3 === 0 ? 20 : 11);
      g.restore();
    }
    const hand = (ang, len, w, col) => {
      g.save();
      g.rotate(ang);
      g.fillStyle = col;
      g.fillRect(-w / 2, -len, w, len + 14);
      g.restore();
    };
    hand(((h % 12) + m / 60) * (Math.PI / 6), 58, 9, "#0f172a");
    hand((m + s / 60) * (Math.PI / 30), 86, 6, "#0f172a");
    hand(s * (Math.PI / 30), 94, 2.5, "#ef4444");
    g.beginPath();
    g.arc(0, 0, 8, 0, Math.PI * 2);
    g.fillStyle = "#0f172a";
    g.fill();
    g.restore();
    g.font = "700 20px ui-sans-serif, system-ui, sans-serif";
    g.fillStyle = "#64748b";
    g.textAlign = "center";
    g.fillText(`${PHASE_ICON[wibPhase()]} WIB`, 128, 190);
    g.textAlign = "left";
    clock.tex.needsUpdate = true;
  }

  // Senja/malam: kolam cahaya lampu hangat di lantai tiap zona.
  const poolMats = [];
  for (const z of ZONES) {
    const pm = new MeshBasicMaterial({ map: glowTex, color: "#ffcf8a", transparent: true, opacity: 0, blending: AdditiveBlending, depthWrite: false });
    poolMats.push(pm);
    const pool = new Mesh(new CircleGeometry(Math.min(z.x1 - z.x0, z.z1 - z.z0) * 0.62, 40), pm);
    pool.rotation.x = -Math.PI / 2;
    add(pool, (z.x0 + z.x1) / 2, 0.015, (z.z0 + z.z1) / 2, { cast: false, receive: false });
  }

  // Sirine di dinding belakang (berputar saat ALERT / kill switch).
  const beaconMat = new MeshStandardMaterial({ color: "#7f1d1d", emissive: "#ef4444", emissiveIntensity: 0, roughness: 0.3 });
  const beamMat = new MeshBasicMaterial({ color: "#ff4d4d", transparent: true, opacity: 0, blending: AdditiveBlending, depthWrite: false, side: DoubleSide });
  const beacons = [];
  for (const bx of [-9.8, 10.4]) {
    const g = new Group();
    const dome = new Mesh(new SphereGeometry(0.2, 18, 10, 0, Math.PI * 2, 0, Math.PI / 2), beaconMat);
    g.add(dome);
    const beam = new Mesh(new CylinderGeometry(0.02, 0.9, 3.2, 16, 1, true), beamMat);
    beam.rotation.z = Math.PI / 2;
    beam.position.x = 1.6;
    const spin = new Group();
    spin.add(beam);
    g.add(spin);
    g.position.set(bx, 3.0, ROOM.z0 + 0.25);
    wallBack.decor.add(g);
    beacons.push(spin);
  }
  const alarmLight = new PointLight("#ff3b3b", 0, 34, 1.6);
  alarmLight.position.set(ROOM_CENTER.x - 2, 3.2, -1);
  scene.add(alarmLight);

  // Gembok untuk Risk & Broker saat LOCKED (LIVE terkunci).
  const lockGroup = new Group();
  {
    const lockMat = new MeshStandardMaterial({ color: "#a855f7", emissive: "#7c3aed", emissiveIntensity: 0.35, roughness: 0.35, metalness: 0.4 });
    const body = box(0.34, 0.28, 0.14, lockMat, 0.04);
    body.position.y = 0.14;
    lockGroup.add(body);
    const shackle = new Mesh(new TorusGeometry(0.11, 0.03, 8, 20, Math.PI), lockMat);
    shackle.position.y = 0.28;
    lockGroup.add(shackle);
    lockGroup.position.set(DESKS.risk_broker.x - 0.8, 1.08, DESKS.risk_broker.z + 0.3);
    lockGroup.visible = false;
    room.add(lockGroup);
  }

  // Tumpukan map approval yang menunggu, di loket Risk & Broker + badge jumlah.
  const approvalGroup = new Group();
  approvalGroup.position.set(DESKS.risk_broker.x + 0.75, 1.08, DESKS.risk_broker.z + 0.25);
  room.add(approvalGroup);
  const approvalMat = new MeshStandardMaterial({ color: "#f59e0b", emissive: "#f59e0b", emissiveIntensity: 0.2, roughness: 0.5 });
  const approvalFolders = [];
  for (let i = 0; i < 6; i += 1) {
    const f = new Mesh(folderGeo, approvalMat);
    f.position.y = 0.03 + i * 0.055;
    f.rotation.y = (i % 2 ? 0.12 : -0.08) + i * 0.03;
    f.castShadow = true;
    f.visible = false;
    approvalGroup.add(f);
    approvalFolders.push(f);
  }
  const approvalBadgeEl = document.createElement("div");
  approvalBadgeEl.className = "l3d-badge";
  const approvalBadge = new CSS2DObject(approvalBadgeEl);
  approvalBadge.position.set(0, 0.75, 0);
  approvalBadge.visible = false;
  approvalGroup.add(approvalBadge);

  const banner = document.createElement("div");
  banner.className = "l3d-banners";
  host.appendChild(banner);

  const amb = { red: 0, quiet: 0, night: 0, nightTarget: 0, kill: false, alert: false, quietOn: false };

  function readConditions() {
    const sys = getSystem() || {};
    amb.kill = Boolean(sys.kill_switch_active);
    amb.alert = Object.keys(DESKS).some((id) => stOf(id) === "ALERT");
    amb.quietOn = Boolean(sys.quiet_market_mode_enabled);
    const ph = wibPhase();
    amb.nightTarget = ph === "night" ? 1 : ph === "dusk" || ph === "dawn" ? 0.55 : 0;
    lockGroup.visible = stOf("risk_broker") === "LOCKED";
    const pending = Number(sys.pending_approvals_count || 0);
    approvalFolders.forEach((f, i) => (f.visible = i < Math.min(6, pending)));
    approvalBadge.visible = pending > 0;
    approvalBadgeEl.textContent = pending > 99 ? "99+" : `${pending} approval`;
    const chips = [];
    if (amb.kill) chips.push('<span class="l3d-banner is-kill">⛔ KILL SWITCH AKTIF — eksekusi dihentikan</span>');
    else if (amb.alert) chips.push('<span class="l3d-banner is-alert">🚨 ALERT</span>');
    if (amb.quietOn) chips.push('<span class="l3d-banner is-quiet">🌙 Mode Market Sepi</span>');
    const html = chips.join("");
    if (banner.innerHTML !== html) banner.innerHTML = html;
    const now = performance.now() / 1000;
    drawTv(now);
    drawVideoWall(now, sys);
    drawClock();
  }

  let skyPhaseNow = "";
  function applySky() {
    const ph = wibPhase();
    if (ph === skyPhaseNow) return;
    skyPhaseNow = ph;
    windows.forEach((w) => {
      w.mat.map?.dispose();
      w.mat.map = makeSkyTexture(ph, w.panes);
      w.mat.needsUpdate = true;
    });
    markDirty();
  }

  const tmpColor = new Color();
  const RED = new Color("#ff4040");
  const QUIET = new Color("#8b7cf6");
  const NIGHT = new Color("#7d93d6");
  const DUSK_SUN = new Color("#ffc59a");
  const WHITE = new Color("#ffffff");

  // Dipanggil tiap frame: transisi halus cahaya ruangan (malam, Mode Sepi, alarm).
  function updateAmbience(t, dt) {
    const k = 1 - Math.pow(0.02, dt);
    const redTarget = amb.kill ? 1 : amb.alert ? 0.6 : 0;
    amb.red += (redTarget - amb.red) * k;
    amb.quiet += ((amb.quietOn ? 1 : 0) - amb.quiet) * k;
    amb.night += (amb.nightTarget - amb.night) * k;
    const pulse = amb.red > 0.01 ? 0.55 + 0.45 * Math.sin(t * (amb.kill ? 3 : 6)) : 0;

    tmpColor.copy(BASE_LIGHT.hemi).lerp(NIGHT, amb.night * 0.35).lerp(QUIET, amb.quiet * 0.3).lerp(RED, amb.red * (0.3 + pulse * 0.25));
    hemi.color.copy(tmpColor);
    hemi.intensity = BASE_LIGHT.hemiI * (1 - amb.night * 0.3) * (1 - amb.quiet * 0.35);
    sun.intensity = BASE_LIGHT.sunI * (1 - amb.night * 0.65) * (1 - amb.quiet * 0.45) * (1 - amb.red * 0.3);
    sun.color.copy(WHITE).lerp(DUSK_SUN, amb.night > 0.3 && amb.night < 0.9 ? 0.6 : amb.night * 0.2);
    poolMats.forEach((m) => (m.opacity = amb.night * 0.22));
    loungeLampShade.material.emissiveIntensity = 0.2 + amb.night * 1.4;

    alarmLight.intensity = amb.red * pulse * 45;
    beaconMat.emissiveIntensity = amb.red * (0.6 + pulse * 2.4);
    beamMat.opacity = amb.red * 0.3;
    beacons.forEach((b, i) => (b.rotation.y = t * 4 * (i ? -1 : 1)));
    return amb.red > 0.01 || Math.abs(amb.quiet - (amb.quietOn ? 1 : 0)) > 0.01 || Math.abs(amb.night - amb.nightTarget) > 0.01;
  }

  // Dinding yang berada di antara kamera dan ruangan diturunkan (gaya "cutaway").
  const camFlat = new Vector3();
  function updateWalls(dt) {
    let moving = false;
    const k = 1 - Math.pow(0.0005, dt);
    for (const w of walls) {
      camFlat.set(camera.position.x, 0, camera.position.z).sub(w.center);
      const outside = camFlat.dot(w.normal) < -0.5; // kamera di sisi luar dinding
      w.target = outside ? CUT_H : WALL_H;
      if (Math.abs(w.h - w.target) > 0.005) {
        applyWallHeight(w, w.h + (w.target - w.h) * k);
        moving = true;
      }
    }
    return moving;
  }

  /* ---------- sinkron status agen ---------- */

  let lastSig = "";

  function syncAgents() {
    const sel = getSelected();
    const sig = [sel, ...Object.keys(DESKS).map((id) => {
      const ag = getAgent(id);
      return `${id}:${ag.state}:${getAgentName(id, ag.name)}:${ag.next_run_at || ""}`;
    })].join("|");
    if (sig === lastSig) return;
    lastSig = sig;
    for (const [id, u] of units) {
      const ag = getAgent(id);
      const st = String(ag.state || "IDLE").toUpperCase();
      u.st = st;
      u.target.set(stateColors[st] || "#64748b");
      u.els.name.textContent = getAgentName(id, ag.name);
      u.els.state.textContent = st;
      u.anchor.style.setProperty("--st", stateColors[st] || "#64748b");
      u.size = null;
      u.tag.classList.toggle("is-selected", sel === id);
      u.tag.classList.toggle("is-off", st === "OFF");
      u.avatar.root.visible = st !== "OFF"; // OFF: kursi kosong
      u.ringMat.opacity = sel === id ? 0.85 : 0;
      if (u.mailFlag) u.mailFlag.rotation.z = st === "OFF" ? 1.4 : 0; // Telegram OFF: bendera turun
    }
    updateCountdowns();
    layoutDirty = true;
    markDirty();
  }

  function updateCountdowns() {
    for (const [id, u] of units) {
      const ag = getAgent(id);
      const cd = ag.next_run_at ? fmtCountdown(ag.next_run_at) : "";
      if (u.els.cd.textContent !== cd) {
        u.els.cd.textContent = cd;
        u.size = null;
        layoutDirty = true;
      }
    }
  }

  function setActivity(u, text) {
    if (u.els.act.textContent !== text) {
      u.els.act.textContent = text;
      u.size = null;
      layoutDirty = true;
    }
  }

  /* ---------- label agen: rapi & tidak bertabrakan ---------- */

  // Tiap label dicoba berurutan: lengkap (nama + status + hitung mundur + aktivitas) → ringkas (nama saja)
  // → diangkat ke atas dengan garis penunjuk → titik warna saja. Label penting ditempatkan lebih dulu:
  // yang dipilih/di-hover, lalu ALERT, WARNING, WORKING/SUCCESS, IDLE, OFF; seri → yang lebih dekat kamera.
  // Label yang diringkas tampil lengkap lagi saat mejanya di-hover atau dipilih.
  let layoutDirty = true;
  let hoveredId = null;
  const ST_RANK = { ALERT: 5, WARNING: 4, WORKING: 3, SUCCESS: 3, LOCKED: 2, IDLE: 1, OFF: 0 };
  const tagPos = new Vector3();
  const MINI = { w: 16, h: 16 };

  function measureTag(u) {
    const el = u.tag;
    el.classList.remove("is-compact", "is-mini");
    const full = { w: el.offsetWidth, h: el.offsetHeight };
    el.classList.add("is-compact");
    const compact = { w: el.offsetWidth, h: el.offsetHeight };
    el.classList.remove("is-compact");
    u.size = { full, compact };
    u.layout.mode = "";
  }

  function overlaps(r, placed) {
    for (const p of placed) {
      if (r.x0 < p.x1 + 4 && r.x1 > p.x0 - 4 && r.y0 < p.y1 + 3 && r.y1 > p.y0 - 3) return true;
    }
    return false;
  }

  function layoutTags() {
    const w = host.clientWidth;
    const h = host.clientHeight;
    const sel = getSelected();
    const items = [];
    for (const u of units.values()) {
      if (!u.size) measureTag(u);
      u.tagObj.getWorldPosition(tagPos);
      const dist = tagPos.distanceTo(camera.position);
      tagPos.project(camera);
      if (tagPos.z > 1) continue;
      const forced = u.id === sel || u.id === hoveredId;
      items.push({
        u,
        x: ((tagPos.x + 1) / 2) * w,
        y: ((1 - tagPos.y) / 2) * h,
        rank: (forced ? 10 : 0) + (ST_RANK[u.st] ?? 1),
        dist,
        forced,
      });
    }
    items.sort((a, b) => b.rank - a.rank || a.dist - b.dist);
    const placed = [];
    const rectFor = (it, sz, off) => ({ x0: it.x - sz.w / 2, x1: it.x + sz.w / 2, y0: it.y - off - sz.h, y1: it.y - off });
    for (const it of items) {
      const { u } = it;
      let mode = "mini";
      let off = 0;
      let rect = rectFor(it, MINI, 0);
      const tries = it.forced
        ? [["full", 0]]
        : [["full", 0], ["compact", 0], ["full", 1], ["compact", 1], ["compact", 2], ["compact", 3]];
      for (const [m, step] of tries) {
        const sz = u.size[m];
        const o = step * (u.size.compact.h + 8);
        const r = rectFor(it, sz, o);
        if (it.forced || !overlaps(r, placed)) {
          mode = m;
          off = o;
          rect = r;
          break;
        }
      }
      placed.push(rect);
      if (u.layout.mode !== mode || u.layout.off !== off) {
        u.layout.mode = mode;
        u.layout.off = off;
        u.tag.classList.toggle("is-compact", mode === "compact");
        u.tag.classList.toggle("is-mini", mode === "mini");
        u.tag.style.transform = `translate(-50%, ${-off}px)`;
        u.leader.style.height = `${off}px`;
        u.leader.classList.toggle("is-on", off > 0);
      }
      u.anchor.style.zIndex = String(100 + it.rank * 10 + (it.forced ? 50 : 0));
    }
  }

  /* ---------- animasi per frame (agen di kursi) ---------- */

  function animateUnits(t, dt) {
    let moving = false;
    const k = 1 - Math.pow(0.0015, dt);
    for (const u of units.values()) {
      if (!u.color.equals(u.target)) {
        u.color.lerp(u.target, k);
        if (Math.abs(u.color.r - u.target.r) + Math.abs(u.color.g - u.target.g) + Math.abs(u.color.b - u.target.b) < 0.004) u.color.copy(u.target);
        moving = true;
      }
      const st = u.st;
      u.stripMat.color.copy(u.color);
      const lit = st === "WORKING" || st === "ALERT" || st === "SUCCESS" ? 0.75 : st === "OFF" ? 0.05 : 0.4;
      u.screenMat.color.set("#0b1220").lerp(u.color, lit);
      let glowOp = 0;
      if (st === "WORKING") glowOp = 0.22 + 0.08 * Math.sin(t * 2.2 + u.phase);
      else if (st === "ALERT") glowOp = 0.4 + 0.22 * Math.sin(t * 6 + u.phase);
      else if (st === "SUCCESS") glowOp = 0.3;
      else if (st === "WARNING") glowOp = 0.2 + 0.06 * Math.sin(t * 3 + u.phase);
      u.glowMat.color.copy(u.color);
      u.glowMat.opacity = reducedMotion ? glowOp * 0.8 : glowOp;

      const a = u.avatar;
      if (!a.root.visible || u.out) continue;
      if (amb.kill) {
        // Kill switch: semua agen diam membeku, tangan di meja.
        a.body.scale.set(1, 1, 1);
        a.arms.forEach((arm) => (arm.rotation.set(-0.9, 0, 0)));
        a.head.rotation.set(0.1, 0, 0);
        continue;
      }
      if (reducedMotion) continue;
      const breathe = Math.sin(t * 1.6 + u.phase);
      a.body.scale.set(1 + breathe * 0.012, 1 + breathe * 0.02, 1 + breathe * 0.012);
      a.head.position.y = 1.4 + breathe * 0.008;
      a.arms[0].rotation.z = 0;
      a.arms[1].rotation.z = 0;

      // Menyeruput kopi saat IDLE (sesekali): mug di meja diangkat ke mulut.
      if (st === "IDLE" && u.sipStart < 0 && t > u.nextSipAt) u.sipStart = t;
      if (u.sipStart >= 0) {
        const p = (t - u.sipStart) / 3.2;
        if (p >= 1 || st !== "IDLE") {
          u.sipStart = -1;
          u.nextSipAt = t + rand(14, 32);
          a.handMug.visible = false;
          u.deskMug.visible = true;
        } else {
          const lift = Math.sin(Math.min(1, p * 1.25) * Math.PI);
          a.handMug.visible = true;
          u.deskMug.visible = false;
          a.arms[1].rotation.x = -0.9 - lift * 1.35;
          a.arms[1].rotation.z = lift * 0.55;
          a.handMug.rotation.x = Math.PI / 2 - lift * 0.4;
          a.arms[0].rotation.x = -0.9;
          a.head.rotation.set(-lift * 0.2, 0, 0);
          continue;
        }
      }

      if (st === "WORKING") {
        a.arms[0].rotation.x = -0.95 + Math.sin(t * 14 + u.phase) * 0.08;
        a.arms[1].rotation.x = -0.95 + Math.sin(t * 14 + u.phase + 1.7) * 0.08;
        a.head.rotation.set(0.12, Math.sin(t * 0.9 + u.phase) * 0.12, 0);
      } else if (st === "ALERT") {
        a.arms[0].rotation.x = -2.6;
        a.arms[1].rotation.x = -2.6;
        a.head.rotation.set(-0.12, Math.sin(t * 5) * 0.25, 0);
      } else if (st === "SUCCESS") {
        const cheer = -2.7 + Math.sin(t * 6 + u.phase) * 0.18;
        a.arms[0].rotation.x = cheer;
        a.arms[1].rotation.x = cheer;
        a.head.rotation.set(-0.1, 0, 0);
      } else if (st === "WARNING") {
        // Berpikir: tangan kanan di dagu.
        a.arms[0].rotation.x = -0.9;
        a.arms[1].rotation.x = -2.0;
        a.arms[1].rotation.z = 0.5;
        a.head.rotation.set(0.05, Math.sin(t * 0.6 + u.phase) * 0.15, 0.06);
      } else {
        a.arms[0].rotation.x = -0.9;
        a.arms[1].rotation.x = -0.9;
        a.head.rotation.set(0.04, Math.sin(t * 0.35 + u.phase) * 0.35, 0);
      }
    }
    return moving;
  }

  /* ---------- jalur jalan ---------- */

  function sidePoint(id) {
    const p = DESKS[id];
    return { x: p.x + (p.lane ?? DEFAULT_LANE), z: p.z - 0.1 };
  }

  function dedupe(pts) {
    return pts.filter((p, i) => i === 0 || Math.hypot(p.x - pts[i - 1].x, p.z - pts[i - 1].z) > 0.01);
  }

  // Kursi → lorong samping meja → lorong tengah.
  function exitPath(id) {
    const s = units.get(id).seatWorld;
    const a = sidePoint(id);
    return [{ x: s.x, z: s.z }, { x: a.x, z: s.z }, { x: a.x, z: CORRIDOR_Z }];
  }

  // Jalur antar-meja untuk serah terima.
  function buildPath(fromId, toId, fromSeat) {
    const a = sidePoint(fromId);
    const b = sidePoint(toId);
    const pts = fromSeat ? exitPath(fromId) : [{ x: a.x, z: a.z }, { x: a.x, z: CORRIDOR_Z }];
    pts.push({ x: b.x, z: CORRIDOR_Z }, { x: b.x, z: b.z });
    return dedupe(pts);
  }

  // Jalur ke titik di kolom pantry/lounge.
  function buildPoiPath(id, poi) {
    const pts = exitPath(id);
    pts.push({ x: SIDE_AISLE_X, z: CORRIDOR_Z }, { x: SIDE_AISLE_X, z: poi.z }, { x: poi.x - 0.75 * Math.sin(poi.face), z: poi.z });
    return dedupe(pts);
  }

  function pathLength(pts) {
    let len = 0;
    for (let i = 1; i < pts.length; i += 1) len += Math.hypot(pts[i].x - pts[i - 1].x, pts[i].z - pts[i - 1].z);
    return len;
  }

  function pointAt(pts, d) {
    for (let i = 1; i < pts.length; i += 1) {
      const seg = Math.hypot(pts[i].x - pts[i - 1].x, pts[i].z - pts[i - 1].z);
      if (d <= seg || i === pts.length - 1) {
        const k = seg > 0 ? Math.min(1, d / seg) : 1;
        return {
          x: pts[i - 1].x + (pts[i].x - pts[i - 1].x) * k,
          z: pts[i - 1].z + (pts[i].z - pts[i - 1].z) * k,
          heading: Math.atan2(pts[i].x - pts[i - 1].x, pts[i].z - pts[i - 1].z),
        };
      }
      d -= seg;
    }
    const last = pts[pts.length - 1];
    return { x: last.x, z: last.z, heading: 0 };
  }

  function turnTowards(cur, target, k) {
    let diff = target - cur;
    while (diff > Math.PI) diff -= Math.PI * 2;
    while (diff < -Math.PI) diff += Math.PI * 2;
    return cur + diff * k;
  }

  function setWalkPose(av, stride, carrying, run) {
    const amp = run ? 0.8 : 0.55;
    av.legs.forEach((l, i) => {
      const s = Math.sin(stride + (i ? Math.PI : 0));
      l.hip.rotation.x = s * amp;
      l.knee.rotation.x = Math.max(0, -Math.cos(stride + (i ? Math.PI : 0))) * (run ? 1.1 : 0.7);
    });
    const swing = Math.sin(stride) * amp;
    av.arms[0].rotation.set(carrying ? -1.15 : -swing * 0.7, 0, 0);
    av.arms[1].rotation.set(carrying ? -1.15 : swing * 0.7, 0, 0);
    av.body.scale.set(1, 1, 1);
    av.head.rotation.set(run ? 0.15 : 0, 0, 0);
  }

  // Bergerak di sepanjang jalur (maju atau mundur); true bila sampai.
  function stepAlong(w, dt, reverse = false) {
    w.d = Math.min(w.len, w.d + w.speed * dt);
    const along = reverse ? w.len - w.d : w.d;
    const p = pointAt(w.path, along);
    const heading = reverse ? p.heading + Math.PI : p.heading;
    const av = w.av;
    av.root.position.x = p.x;
    av.root.position.z = p.z;
    av.root.rotation.y = turnTowards(av.root.rotation.y, heading, Math.min(1, dt * 10));
    w.stride += dt * w.speed * 4.2;
    av.root.position.y = STAND_Y + Math.abs(Math.sin(w.stride)) * 0.035;
    setWalkPose(av, w.stride, w.carrying, w.run);
    return w.d >= w.len;
  }

  // Berdiri dari / duduk ke kursi (e: 0→1). true bila selesai.
  function standSit(w, dt, up, baseY) {
    w.t += dt;
    const k = Math.min(1, w.t / 0.4);
    const e = up ? 1 - k : k;
    w.av.root.position.y = baseY * e + STAND_Y * (1 - e);
    poseSit(w.av, e);
    return k >= 1;
  }

  function leaveSeat(u) {
    u.out = true;
    room.attach(u.avatar.root);
    u.avatar.handMug.visible = false;
    u.deskMug.visible = true;
    u.sipStart = -1;
  }

  function returnToSeat(u) {
    const av = u.avatar;
    u.group.attach(av.root);
    av.root.position.set(0, u.seatY, u.seatLocalZ);
    av.root.rotation.set(0, 0, 0);
    av.arms.forEach((a) => a.rotation.set(-0.9, 0, 0));
    poseSit(av, 1);
    u.out = false;
    setActivity(u, "");
  }

  /* ---------- serah terima = orang berjalan mengantar map ---------- */

  const couriers = [];

  function makeCourierTag(text, color) {
    const el = document.createElement("div");
    el.className = "l3d-courier";
    el.style.setProperty("--st", color);
    el.textContent = text;
    return new CSS2DObject(el);
  }

  function spawnCourier(fromId, toId, label, state, symbol) {
    if (!DESKS[fromId] || !DESKS[toId] || fromId === toId) return false;
    const lbl = String(label || "");
    const run = fromId === "btc_radar" && /BTC_SHOCK|REVERSAL/i.test(lbl);
    const color = run ? "#ef4444" : stateColors[String(state || "").toUpperCase()] || "#38bdf8";
    const sym = String(symbol || "").replace(/_USDT$/i, "");
    const text = (run ? "BTC SHOCK" : sym || lbl || "Tugas").slice(0, 16);
    const fromUnit = units.get(fromId);
    // Agen sendiri berdiri & mengantar bila sedang duduk; jika sedang keluar / OFF, kurir junior yang mengantar.
    const self = Boolean(fromUnit && !fromUnit.out && fromUnit.avatar.root.visible);

    if (couriers.length >= MAX_COURIERS) finishCourier(couriers[0]);

    let av;
    if (self) {
      av = fromUnit.avatar;
      leaveSeat(fromUnit);
      setActivity(fromUnit, "📁 mengantar");
    } else {
      av = makeAvatar("#94a3b8", "#475569", "#334155");
      const card = new Mesh(cardGeo, new MeshStandardMaterial({ color: "#f8fafc" }));
      card.position.set(0.08, 0.98, 0.21);
      av.root.add(card);
      poseSit(av, 0);
      room.add(av.root);
    }

    const folderMat = new MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.3, roughness: 0.45, transparent: true });
    const folder = new Mesh(folderGeo, folderMat);
    folder.position.set(0, 0.98, 0.34);
    folder.castShadow = true;
    av.root.add(folder);
    const tag = makeCourierTag(text, color);
    tag.position.set(0, 2.1, 0);
    av.root.add(tag);

    const path = buildPath(fromId, toId, self);
    const start = pointAt(path, 0);
    if (!self) {
      av.root.position.set(start.x, STAND_Y, start.z);
      av.root.rotation.y = start.heading;
      av.root.scale.setScalar(0.01);
    }
    couriers.push({
      self, fromId, toId, unit: fromUnit, av, folder, folderMat, tag, path,
      len: pathLength(path), d: 0, speed: WALK_SPEED * (run ? 2 : 1), run,
      stage: self ? "stand" : "appear", t: 0, stride: 0, dropFrom: null, carrying: true,
    });
    return true;
  }

  function finishCourier(c) {
    const i = couriers.indexOf(c);
    if (i >= 0) couriers.splice(i, 1);
    c.tag.element.remove();
    c.tag.removeFromParent();
    c.folder.removeFromParent();
    c.folderMat.dispose();
    if (c.self) returnToSeat(c.unit);
    else disposeAvatar(c.av);
    markDirty();
  }

  function updateCouriers(dt) {
    for (const c of [...couriers]) {
      const av = c.av;
      if (c.stage === "appear") {
        c.t += dt;
        const k = Math.min(1, c.t / 0.3);
        av.root.scale.setScalar(0.01 + 0.99 * k);
        if (k >= 1) {
          c.stage = "walk";
          c.t = 0;
        }
      } else if (c.stage === "stand") {
        if (standSit(c, dt, true, c.unit.seatY)) {
          c.stage = "walk";
          c.t = 0;
        }
      } else if (c.stage === "sit") {
        if (standSit(c, dt, false, c.unit.seatY)) finishCourier(c);
      } else if (c.stage === "walk" || c.stage === "return") {
        if (stepAlong(c, dt, c.stage === "return")) {
          c.t = 0;
          c.d = 0;
          if (c.stage === "walk") {
            c.stage = "give";
          } else {
            const s = c.unit.seatWorld;
            av.root.position.set(s.x, STAND_Y, s.z);
            av.root.rotation.y = 0;
            c.stage = "sit";
          }
        }
      } else if (c.stage === "give") {
        c.t += dt;
        const target = DESKS[c.toId];
        const face = Math.atan2(target.x - av.root.position.x, target.z - av.root.position.z);
        av.root.rotation.y = turnTowards(av.root.rotation.y, face, Math.min(1, dt * 10));
        av.root.position.y = STAND_Y;
        poseSit(av, 0);
        av.arms.forEach((a) => a.rotation.set(-1.4, 0, 0));
        if (c.t > 0.35 && !c.dropFrom) {
          room.attach(c.folder);
          c.dropFrom = c.folder.position.clone();
          c.tag.element.remove();
          c.tag.removeFromParent();
          const tu = units.get(c.toId);
          if (tu) tu.color.set("#ffffff"); // meja tujuan berkedip
        }
        if (c.dropFrom) {
          const k = Math.min(1, (c.t - 0.35) / 0.4);
          const topY = target.variant === "counter" ? 1.1 : 0.83;
          c.folder.position.set(
            c.dropFrom.x + (target.x + 0.35 - c.dropFrom.x) * k,
            c.dropFrom.y + (topY - c.dropFrom.y) * k + Math.sin(k * Math.PI) * 0.25,
            c.dropFrom.z + (target.z + 0.15 - c.dropFrom.z) * k,
          );
          c.folder.rotation.y = k * 0.6;
        }
        if (c.t > 0.9) {
          // Map tetap di meja sebentar lalu memudar.
          const f = c.folder;
          const mat = c.folderMat;
          const fadeStart = performance.now();
          const fade = () => {
            const k = Math.min(1, (performance.now() - fadeStart) / 1600);
            mat.opacity = k < 0.6 ? 1 : 1 - (k - 0.6) / 0.4;
            markDirty();
            if (k < 1) requestAnimationFrame(fade);
            else {
              f.removeFromParent();
              mat.dispose();
            }
          };
          requestAnimationFrame(fade);
          c.folder = new Group();
          c.folderMat = new MeshBasicMaterial();
          c.carrying = false;
          c.t = 0;
          c.stage = c.self ? "return" : "vanish";
        }
      } else if (c.stage === "vanish") {
        c.t += dt;
        const k = Math.min(1, c.t / 0.35);
        av.root.scale.setScalar(Math.max(0.01, 1 - k));
        if (k >= 1) finishCourier(c);
      }
    }
    return couriers.length > 0;
  }

  /* ---------- agen IDLE: ngopi ke pantry / kerja di sofa ---------- */

  const trips = [];

  function maybeStartTrips(now) {
    if (amb.kill || reducedMotion || trips.length >= MAX_TRIPS) return;
    for (const u of units.values()) {
      if (trips.length >= MAX_TRIPS) break;
      if (u.st !== "IDLE" || u.out || !u.avatar.root.visible || now < u.nextTripAt) continue;
      u.nextTripAt = now + rand(70, 160);
      const laptopUser = DESKS[u.id].gear === "laptop";
      const freeSofa = sofaSeatsTaken.indexOf(false);
      if (laptopUser && freeSofa >= 0 && Math.random() < 0.55) startTrip(u, "sofa", freeSofa);
      else startTrip(u, Math.random() < 0.75 ? "coffee" : "water");
    }
  }

  function startTrip(u, kind, sofaIdx = -1) {
    const poi = kind === "sofa" ? POI.sofa[sofaIdx] : POI[kind];
    if (kind === "sofa") sofaSeatsTaken[sofaIdx] = true;
    leaveSeat(u);
    setActivity(u, kind === "sofa" ? "💻 kerja di sofa" : poi.label);
    if (kind === "sofa" && u.deskLaptop) u.deskLaptop.visible = false;
    const path = buildPoiPath(u.id, poi);
    trips.push({
      unit: u, av: u.avatar, kind, poi, sofaIdx, path, len: pathLength(path), d: 0,
      speed: WALK_SPEED * 0.85, stage: "stand", t: 0, stride: 0, carrying: false, run: false,
      stay: kind === "sofa" ? rand(22, 40) : rand(3.5, 5.5),
    });
  }

  function endTrip(tr) {
    const i = trips.indexOf(tr);
    if (i >= 0) trips.splice(i, 1);
    const u = tr.unit;
    if (tr.sofaIdx >= 0) sofaSeatsTaken[tr.sofaIdx] = false;
    if (u.deskLaptop) u.deskLaptop.visible = true;
    tr.av.lapLaptop.visible = false;
    tr.av.handMug.visible = false;
    returnToSeat(u);
    markDirty();
  }

  function updateTrips(dt, t) {
    for (const tr of [...trips]) {
      const av = tr.av;
      const u = tr.unit;
      // Ada tugas baru / kill switch / OFF: segera kembali ke meja.
      const urgent = u.st !== "IDLE" || amb.kill;
      if (!av.root.visible) {
        endTrip(tr);
        continue;
      }
      if (tr.stage === "stand") {
        if (standSit(tr, dt, true, u.seatY)) {
          tr.stage = "go";
          tr.t = 0;
        }
      } else if (tr.stage === "go") {
        if (urgent) {
          tr.stage = "back";
          tr.d = tr.len - tr.d;
          tr.speed = WALK_SPEED * 1.4;
          continue;
        }
        if (stepAlong(tr, dt)) {
          tr.stage = tr.kind === "sofa" ? "sofa-sit" : "pour";
          tr.t = 0;
        }
      } else if (tr.stage === "pour") {
        // Menghadap mesin kopi / dispenser, tangan meraih, lalu memegang gelas.
        tr.t += dt;
        av.root.rotation.y = turnTowards(av.root.rotation.y, tr.poi.face, Math.min(1, dt * 8));
        av.root.position.y = STAND_Y;
        poseSit(av, 0);
        const reach = Math.min(1, tr.t / 0.6);
        av.arms[0].rotation.set(-0.15, 0, 0);
        av.arms[1].rotation.set(-1.2 * reach, 0, 0);
        av.head.rotation.set(0.2, 0, 0);
        if (tr.t > tr.stay * 0.6) {
          av.handMug.visible = true;
          av.arms[1].rotation.set(-1.0, 0, 0.2);
        }
        if (tr.t > tr.stay || urgent) {
          tr.stage = "back";
          tr.d = 0;
          tr.carrying = false;
          tr.speed = urgent ? WALK_SPEED * 1.4 : WALK_SPEED * 0.85;
          setActivity(u, urgent ? "" : "☕ kembali ke meja");
        }
      } else if (tr.stage === "sofa-sit") {
        // Duduk di sofa dengan laptop di pangkuan, mengetik.
        tr.t += dt;
        const k = Math.min(1, tr.t / 0.5);
        const seatX = tr.poi.x;
        const fromX = tr.poi.x - 0.75 * Math.sin(tr.poi.face);
        av.root.rotation.y = turnTowards(av.root.rotation.y, tr.poi.face, Math.min(1, dt * 10));
        av.root.position.x = fromX + (seatX - fromX) * k;
        av.root.position.y = STAND_Y + (-0.08 - STAND_Y) * k;
        poseSit(av, k);
        if (k >= 1) {
          av.lapLaptop.visible = true;
          av.arms[0].rotation.set(-1.1 + Math.sin(t * 12) * 0.06, 0, 0);
          av.arms[1].rotation.set(-1.1 + Math.sin(t * 12 + 1.6) * 0.06, 0, 0);
          av.head.rotation.set(0.25, 0, 0);
        }
        if (tr.t > tr.stay || urgent) {
          tr.stage = "sofa-up";
          tr.t = 0;
          av.lapLaptop.visible = false;
        }
      } else if (tr.stage === "sofa-up") {
        tr.t += dt;
        const k = Math.min(1, tr.t / 0.5);
        const seatX = tr.poi.x;
        const toX = tr.poi.x - 0.75 * Math.sin(tr.poi.face);
        av.root.position.x = seatX + (toX - seatX) * k;
        av.root.position.y = -0.08 + (STAND_Y + 0.08) * k;
        poseSit(av, 1 - k);
        if (k >= 1) {
          tr.stage = "back";
          tr.d = 0;
          tr.speed = urgent ? WALK_SPEED * 1.4 : WALK_SPEED * 0.85;
        }
      } else if (tr.stage === "back") {
        if (stepAlong(tr, dt, true)) {
          const s = u.seatWorld;
          av.root.position.set(s.x, STAND_Y, s.z);
          av.root.rotation.y = 0;
          tr.stage = "sit";
          tr.t = 0;
        }
        if (av.handMug.visible) av.arms[1].rotation.set(-1.0, 0, 0.2);
      } else if (tr.stage === "sit") {
        if (standSit(tr, dt, false, u.seatY)) endTrip(tr);
      }
    }
    return trips.length > 0;
  }

  /* ---------- loop render hemat daya ---------- */

  let active = false;
  let onScreen = true;
  let raf = 0;
  let lastFrame = 0;
  let lastSlowTick = 0;
  let dirty = true;
  let interacting = false;
  let lastT = performance.now() / 1000;
  let timeScale = 1; // hanya untuk uji dari konsol

  function markDirty() {
    dirty = true;
  }

  controls.addEventListener("start", () => {
    interacting = true;
  });
  controls.addEventListener("end", () => {
    interacting = false;
  });
  controls.addEventListener("change", () => {
    markDirty();
    layoutDirty = true;
  });

  function frame(now) {
    raf = 0;
    if (!active || document.hidden || !onScreen) return;
    raf = requestAnimationFrame(frame);
    const fast = interacting || controls.autoRotate || dirty || couriers.length > 0 || trips.length > 0;
    const eco = quality === "eco";
    const minGap = reducedMotion ? 1000 / 12 : fast ? (eco ? 1000 / 30 : 0) : eco ? 1000 / 15 : 1000 / 30;
    if (now - lastFrame < minGap - 1) return;
    trackPerf(now, fast);
    lastFrame = now;
    const t = now / 1000;
    const dt = Math.min(0.1, Math.max(0.001, t - lastT)) * timeScale;
    lastT = t;

    if (now - lastSlowTick > 1000) {
      lastSlowTick = now;
      applySky();
      updateCountdowns();
      readConditions();
      maybeStartTrips(t);
    }
    syncAgents();
    controls.update();
    const colorsMoving = animateUnits(t, dt);
    const ambMoving = updateAmbience(t, dt);
    const wallsMoving = updateWalls(dt);
    updateCouriers(dt);
    updateTrips(dt, t);
    const r0 = performance.now();
    renderer.render(scene, camera);
    labels.render(scene, camera);
    if (layoutDirty) {
      layoutDirty = false;
      layoutTags();
    }
    perf.cpuMs += performance.now() - r0;
    dirty = colorsMoving || ambMoving || wallsMoving;
  }

  /* ---------- ukur beban & turunkan kualitas otomatis ---------- */

  const perf = { frames: 0, cpuMs: 0, since: performance.now(), fps: 0, avgCpuMs: 0, slowFastSec: 0, fastFrames: 0, fastSince: 0, lastNow: 0 };

  function trackPerf(now, fast) {
    perf.frames += 1;
    // Laptop kewalahan: saat bergerak FPS < 24 selama 4 detik berturut → pindah ke Hemat.
    // Jeda antar-frame > 250 ms / jendela tidak fokus = browser yang menahan animasi, bukan GPU berat.
    const gap = now - (perf.lastNow || now);
    perf.lastNow = now;
    if (gap > 250 || !document.hasFocus()) {
      perf.fastSince = 0;
      perf.slowFastSec = 0;
    } else if (fast && quality === "high" && !reducedMotion) {
      if (!perf.fastSince) {
        perf.fastSince = now;
        perf.fastFrames = 0;
      }
      perf.fastFrames += 1;
      const span = now - perf.fastSince;
      if (span >= 1000) {
        const fps = (perf.fastFrames * 1000) / span;
        perf.slowFastSec = fps < 24 ? perf.slowFastSec + 1 : 0;
        perf.fastSince = now;
        perf.fastFrames = 0;
        if (perf.slowFastSec >= 4) {
          perf.slowFastSec = 0;
          setQuality("eco", true);
        }
      }
    } else {
      perf.fastSince = 0;
    }
    const span = now - perf.since;
    if (span >= 2000) {
      perf.fps = Math.round((perf.frames * 1000) / span);
      perf.avgCpuMs = perf.frames ? +(perf.cpuMs / perf.frames).toFixed(2) : 0;
      perf.frames = 0;
      perf.cpuMs = 0;
      perf.since = now;
    }
  }

  function setQuality(q, auto = false) {
    const next = q === "eco" ? "eco" : "high";
    if (next === quality) return quality;
    quality = next;
    const shadows = quality === "high";
    renderer.shadowMap.enabled = shadows;
    sun.castShadow = shadows;
    scene.traverse((o) => {
      const mats = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
      mats.forEach((m) => (m.needsUpdate = true));
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, maxDpr()));
    resize();
    deps.onQualityChange?.(quality, auto);
    markDirty();
    kick();
    return quality;
  }

  function kick() {
    if (!raf && active && !document.hidden && onScreen) {
      lastT = performance.now() / 1000;
      raf = requestAnimationFrame(frame);
    }
  }

  /* ---------- ukuran, klik, visibilitas ---------- */

  function resize() {
    const w = host.clientWidth || 800;
    const h = host.clientHeight || 450;
    renderer.setSize(w, h, false);
    labels.setSize(w, h);
    camera.aspect = w / h;
    camera.fov = w / h < 1.2 ? 46 : 34;
    camera.updateProjectionMatrix();
    layoutDirty = true;
    markDirty();
    kick();
  }
  const ro = "ResizeObserver" in window ? new ResizeObserver(resize) : null;
  ro?.observe(host);
  resize();

  const io = "IntersectionObserver" in window
    ? new IntersectionObserver((entries) => {
        onScreen = entries.some((e) => e.isIntersecting);
        kick();
      })
    : null;
  io?.observe(host);

  document.addEventListener("visibilitychange", () => kick());

  const raycaster = new Raycaster();
  const ndc = new Vector2();
  let downAt = null;
  renderer.domElement.addEventListener("pointerdown", (e) => {
    downAt = { x: e.clientX, y: e.clientY };
    controls.enableZoom = true;
    host.classList.add("is-engaged");
  });
  host.addEventListener("pointerleave", () => {
    if (hoveredId) {
      hoveredId = null;
      layoutDirty = true;
      markDirty();
      kick();
    }
    controls.enableZoom = false;
    host.classList.remove("is-engaged");
  });
  renderer.domElement.addEventListener("pointerup", (e) => {
    if (!downAt) return;
    const moved = Math.hypot(e.clientX - downAt.x, e.clientY - downAt.y);
    downAt = null;
    if (moved > 6) return; // geser kamera, bukan klik
    const rect = renderer.domElement.getBoundingClientRect();
    ndc.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(ndc, camera);
    const hit = raycaster.intersectObjects(pickables, false)[0];
    if (hit) {
      onSelect(hit.object.userData.agentId);
      lastSig = "";
      markDirty();
      kick();
    }
  });
  renderer.domElement.addEventListener("pointermove", (e) => {
    if (e.buttons) return;
    const rect = renderer.domElement.getBoundingClientRect();
    ndc.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(ndc, camera);
    const hit = raycaster.intersectObjects(pickables, false)[0];
    renderer.domElement.style.cursor = hit ? "pointer" : "grab";
    const id = hit ? hit.object.userData.agentId : null;
    if (id !== hoveredId) {
      hoveredId = id;
      layoutDirty = true;
      markDirty();
      kick();
    }
  });

  applySky();
  readConditions();

  return {
    setActive(on) {
      active = Boolean(on);
      if (active) {
        lastSig = "";
        resize();
      }
      kick();
    },
    setQuality(q) {
      return setQuality(q, false);
    },
    getQuality() {
      return quality;
    },
    // Untuk cek beban: FPS rata-rata 2 detik terakhir, waktu CPU render per frame, draw call per frame.
    getStats() {
      return {
        quality,
        fps: perf.fps,
        cpuMsPerFrame: perf.avgCpuMs,
        drawCalls: renderer.info.render.calls,
        triangles: renderer.info.render.triangles,
        pixelRatio: renderer.getPixelRatio(),
        canvas: [renderer.domElement.width, renderer.domElement.height],
        trips: trips.length,
        couriers: couriers.length,
      };
    },
    setAutoRotate(on) {
      controls.autoRotate = Boolean(on) && !reducedMotion;
      kick();
      return controls.autoRotate;
    },
    resetCamera() {
      camera.position.copy(camTarget).add(CAM_OFFSET);
      controls.target.copy(camTarget);
      controls.update();
      markDirty();
      kick();
    },
    // Tema halaman tidak memengaruhi kantor; cukup sinkron ulang status.
    refresh() {
      lastSig = "";
      markDirty();
      kick();
    },
    // Serah terima: agen berdiri, berjalan lewat lorong membawa map berwarna status, lalu pulang.
    handoff(fromId, toId, label, state, symbol) {
      if (reducedMotion || !active || amb.kill) {
        const u = units.get(toId);
        if (u) u.color.set("#ffffff");
      } else {
        // Agen yang sedang ngopi / di sofa dipanggil kembali; map diantar kurir junior.
        spawnCourier(fromId, toId, label, state, symbol);
      }
      markDirty();
      kick();
    },
    debugTimeScale(k) {
      timeScale = Math.max(0.1, Math.min(20, Number(k) || 1));
      return timeScale;
    },
    // Uji: arahkan kamera (posisi & titik pandang) dari konsol.
    debugCamera(pos, target) {
      camera.position.set(...pos);
      controls.target.set(...target);
      controls.update();
      markDirty();
      kick();
    },
    // Uji: paksa agen idle pergi ke pantry / sofa sekarang.
    debugTrip(id, kind = "coffee") {
      const u = units.get(id);
      if (!u || u.out) return false;
      const free = sofaSeatsTaken.indexOf(false);
      if (kind === "sofa" && free < 0) return false;
      startTrip(u, kind, kind === "sofa" ? free : -1);
      kick();
      return true;
    },
  };
}
