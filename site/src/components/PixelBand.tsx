import { useRef } from 'react';
import { bayer, colorIndex, densityAt, edgeAt, hueAt, noise2, PALETTE, ridgeAt, sizeStep, streakAt } from '../lib/field';
import { gsap, prefersReducedMotion, useGSAP } from '../lib/motion';

/**
 * A flat pixel band at the foot of the page. It starts orange on the left and blue on the right;
 * as the reader reaches the bottom, the same verify scan as the hero crosses it and leaves it all blue.
 */
export default function PixelBand({ seed = 77, cellPx = 7 }: { seed?: number; cellPx?: number }) {
  const ref = useRef<HTMLCanvasElement>(null);

  useGSAP(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    const n = noise2(seed), n2 = noise2(seed + 7);
    let W = 0, H = 0, cell = 7;
    let scan = -1, drawn = NaN, raf = 0;
    // Cached per resize: x, y, square size in pixels, base hue and scan edge for every lit cell.
    let xs = new Float32Array(0), ys = xs, zs = xs, hues = xs, edges = xs, sizes = xs;

    const sample = () => {
      const cols = Math.ceil(W / cell), rows = Math.ceil(H / cell);
      const out: number[][] = [[], [], [], [], [], []];
      for (let i = 0; i < cols; i++) {
        const u = (i + 0.5) / cols, X = (i + 0.5) / rows;
        const ridge = ridgeAt(u, 0, n);
        for (let j = 0; j < rows; j++) {
          const Y = (j + 0.5) / rows, b = bayer(i, j);
          const d = densityAt(u, X, Y, Y, ridge, 0, n, streakAt(X, Y, n2));
          const s = d > 0 ? sizeStep(d + b * 0.22) : 0;
          if (!s) continue;
          const z = s === 1 ? cell : Math.max(1, Math.round(cell * s));
          const off = (cell - z) >> 1;
          out[0].push(i * cell + off);
          out[1].push(j * cell + off);
          out[2].push(z);
          out[3].push(hueAt(u, X, Y, b, n2));
          out[4].push(edgeAt(u, X, Y, b, n2));
          out[5].push(s);
        }
      }
      [xs, ys, zs, hues, edges, sizes] = out.map((a) => Float32Array.from(a));
    };

    const draw = () => {
      raf = 0;
      if (drawn === scan) return;
      drawn = scan;
      const paths = PALETTE.map(() => new Path2D());
      for (let k = 0; k < xs.length; k++) {
        const c = edges[k] < scan ? colorIndex(1, sizes[k]) : colorIndex(hues[k], sizes[k]);
        paths[c].rect(xs[k], ys[k], zs[k], zs[k]);
      }
      ctx.clearRect(0, 0, W, H);
      paths.forEach((path, c) => {
        ctx.fillStyle = PALETTE[c];
        ctx.fill(path);
      });
    };
    const request = () => {
      if (!raf) raf = requestAnimationFrame(draw);
    };

    const size = () => {
      const r = canvas.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      W = Math.round(r.width * dpr);
      H = Math.round(r.height * dpr);
      canvas.width = W;
      canvas.height = H;
      cell = Math.max(3, Math.round((r.width < 600 ? cellPx - 2 : cellPx) * dpr));
      sample();
      drawn = NaN;
      draw();
    };

    const ro = new ResizeObserver(size);
    ro.observe(canvas);
    size();
    if (!prefersReducedMotion()) {
      // The band is only on screen for the last few hundred pixels, so the scan is a timed pass
      // that plays as it arrives and rewinds when the reader scrolls back up.
      const state = { scan: -0.12 };
      gsap.to(state, {
        scan: 1.12,
        duration: 2.4,
        ease: 'power1.inOut',
        onUpdate: () => {
          // Quantised so the band only redraws when the scan has moved about a cell.
          const next = Math.round(state.scan * 200) / 200;
          if (next !== scan) {
            scan = next;
            request();
          }
        },
        scrollTrigger: { trigger: canvas, start: 'top 98%', toggleActions: 'play none none reverse' },
      });
    }
    return () => {
      ro.disconnect();
      cancelAnimationFrame(raf);
    };
  }, []);

  return <canvas ref={ref} className="absolute inset-0 h-full w-full" aria-hidden="true" />;
}
