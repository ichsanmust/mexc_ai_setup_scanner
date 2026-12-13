# Three.js (vendored)

Dipakai oleh tampilan **Kantor 3D** di `/live` (`frontend/live_office_3d.js`). Disimpan di proyek
(bukan CDN) supaya /live tidak bergantung pada pihak luar.

- Versi: `three@0.187.0` (npm, lisensi MIT — lihat `LICENSE`).
- File: `three-0.187.0.bundle.min.js` = ESM satu file berisi seluruh `three.module.js` + addon
  `OrbitControls`, `CSS2DRenderer`/`CSS2DObject`, `RoundedBoxGeometry`.
- Dibuat dengan esbuild:

```bash
cat > entry.js <<'X'
export * from "./package/build/three.module.js";
export { OrbitControls } from "./package/examples/jsm/controls/OrbitControls.js";
export { CSS2DRenderer, CSS2DObject } from "./package/examples/jsm/renderers/CSS2DRenderer.js";
export { RoundedBoxGeometry } from "./package/examples/jsm/geometries/RoundedBoxGeometry.js";
X
esbuild entry.js --bundle --format=esm --minify --legal-comments=eof \
  --alias:three=./package/build/three.module.js --outfile=three-<versi>.bundle.min.js
```

Nama file memuat versi, jadi cache browser otomatis diperbarui saat versi diganti.
