// The pixel terrain shared by the hero's voxel field and the footer band.
// Orange is broken, blue is verified: the hue moves from one to the other left to right,
// and scrolling or the cursor pushes it further toward blue.

export type Noise = (x: number, y: number) => number;

export function rng(seed: number): () => number {
  let s = seed | 0;
  return () => {
    s = (s + 0x6d2b79f5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function noise2(seed: number): Noise {
  const r = rng(seed);
  const p = Array.from({ length: 256 }, (_, i) => i);
  for (let i = 255; i > 0; i--) {
    const j = (r() * (i + 1)) | 0;
    [p[i], p[j]] = [p[j], p[i]];
  }
  const perm = new Uint8Array(512);
  for (let i = 0; i < 512; i++) perm[i] = p[i & 255];
  const val = new Float32Array(256);
  for (let i = 0; i < 256; i++) val[i] = r();
  const h = (x: number, y: number) => val[perm[(x & 255) + perm[y & 255]]];
  return (x, y) => {
    const xi = Math.floor(x), yi = Math.floor(y);
    const xf = x - xi, yf = y - yi;
    const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
    const a = h(xi, yi), b = h(xi + 1, yi), c = h(xi, yi + 1), d = h(xi + 1, yi + 1);
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
  };
}

export const fbm = (n: Noise, x: number, y: number) =>
  n(x, y) * 0.55 + n(x * 2.03 + 17.1, y * 2.03 - 9.4) * 0.3 + n(x * 4.1 - 3.3, y * 4.1 + 21.7) * 0.15;

const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
/** Ordered-dither offset for a cell, in -0.5..0.5. */
export const bayer = (i: number, j: number) => BAYER[((j & 3) << 2) | (i & 3)] / 16 - 0.5;

/** Square halftone: a dot that grows with density until neighbours merge into solid shapes. */
export function sizeStep(q: number): number {
  if (q > 0.8) return 1;
  if (q > 0.6) return 0.72;
  if (q > 0.43) return 0.52;
  if (q > 0.29) return 0.36;
  if (q > 0.18) return 0.22;
  return 0;
}

const bump = (u: number, c: number, w: number) => Math.exp(-(((u - c) / w) ** 2));

/** Height of the ridge at u (0..1 across), as a share of the band from its top. */
export function ridgeAt(u: number, t: number, n: Noise): number {
  return (
    0.9 -
    0.78 * bump(u, 0.62, 0.2) -
    0.36 * bump(u, 0.96, 0.12) -
    0.24 * bump(u, 0.3, 0.14) -
    0.3 * bump(u, 0.1, 0.12) +
    0.1 * (n(u * 7, t * 0.15) - 0.5)
  );
}

/** Streaks through the terrain: 0.3 inside a streak, 1 elsewhere. Static, so sample it once per layout. */
export const streakAt = (X: number, Y: number, n2: Noise) => (Math.sin((X - Y * 1.7) * 10 + fbm(n2, X * 2, Y * 2) * 5) > 0.72 ? 0.3 : 1);

/**
 * Density at a cell. X and Y are isotropic (Y is 0..1 down the canvas); yt is Y within the band.
 * `streak` is `streakAt(X, Y, n2)`; only the fbm term here moves with time.
 */
export function densityAt(u: number, X: number, Y: number, yt: number, ridge: number, t: number, n: Noise, streak: number): number {
  const below = yt - ridge;
  if (below <= 0) return 0;
  const m = Math.min(1, below / 0.3);
  const d = m * m * (3 - 2 * m) * (0.45 + 0.8 * fbm(n, X * 3.4 + t, Y * 3.4 - t * 0.6)) * streak;
  return d + 0.45 * u * u * yt;
}

/** Hue runs 0..1 left to right, roughened by noise and the dither. See `colorIndex` for the split. */
export const hueAt = (u: number, X: number, Y: number, b: number, n2: Noise) => u + (n2(X * 2.2 + 40, Y * 2.2) - 0.5) * 0.4 + b * 0.12;

/**
 * Where a cell sits across the field for the verify scan: u, roughened by the dither and noise
 * so the scan front is a ragged pixel edge rather than a straight line.
 */
export const edgeAt = (u: number, X: number, Y: number, b: number, n2: Noise) => u + b * 0.035 + (n2(X * 6 + 9, Y * 6) - 0.5) * 0.08;

/** Pale, mid and full orange, then the same three in blue. */
export const PALETTE = ['#FFC4A6', '#FF8A50', '#FF5B14', '#B4C3FF', '#5C82FF', '#1F4EF5'] as const;
/** Above 0.62 the cell is blue (verified), below it orange (broken). */
export const colorIndex = (hue: number, s: number) => (hue > 0.62 ? 3 : 0) + (s >= 0.72 ? 2 : s >= 0.36 ? 1 : 0);
