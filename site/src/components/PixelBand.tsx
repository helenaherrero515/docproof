import { useRef } from 'react';
import { bayer, colorIndex, densityAt, hueAt, noise2, PALETTE, ridgeAt, sizeStep } from '../lib/field';
import { prefersReducedMotion, ScrollTrigger, useGSAP } from '../lib/motion';

/**
 * A flat pixel band at the foot of the page. It starts half orange, half blue,
 * and is all blue by the time the reader reaches the bottom.
 */
export default function PixelBand({ seed = 77, cellPx = 7 }: { seed?: number; cellPx?: number }) {
  const ref = useRef<HTMLCanvasElement>(null);

  useGSAP(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    const n = noise2(seed), n2 = noise2(seed + 7);
    let W = 0, H = 0, cell = 7, cols = 0, rows = 0, sweep = 0;

    const draw = () => {
      if (!cols) return;
      const buckets: number[][] = PALETTE.map(() => []);
      for (let i = 0; i < cols; i++) {
        const u = (i + 0.5) / cols, X = (i + 0.5) / rows;
        const ridge = ridgeAt(u, 0, n);
        for (let j = 0; j < rows; j++) {
          const Y = (j + 0.5) / rows, b = bayer(i, j);
          const d = densityAt(u, X, Y, Y, ridge, 0, n, n2);
          const s = d > 0 ? sizeStep(d + b * 0.22) : 0;
          if (s) buckets[colorIndex(hueAt(u, X, Y, b, n2) + sweep, s)].push(i * cell, j * cell, s);
        }
      }
      ctx.clearRect(0, 0, W, H);
      buckets.forEach((a, c) => {
        if (!a.length) return;
        ctx.fillStyle = PALETTE[c];
        ctx.beginPath();
        for (let m = 0; m < a.length; m += 3) {
          const z = a[m + 2] === 1 ? cell : Math.max(1, Math.round(cell * a[m + 2]));
          const off = (cell - z) >> 1;
          ctx.rect(a[m] + off, a[m + 1] + off, z, z);
        }
        ctx.fill();
      });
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
      cols = Math.ceil(W / cell);
      rows = Math.ceil(H / cell);
      draw();
    };

    const ro = new ResizeObserver(size);
    ro.observe(canvas);
    size();
    if (!prefersReducedMotion()) {
      ScrollTrigger.create({
        trigger: canvas,
        start: 'top bottom',
        end: 'bottom bottom',
        onUpdate: (st) => {
          sweep = st.progress * 1.2;
          draw();
        },
      });
    }
    return () => ro.disconnect();
  }, []);

  return <canvas ref={ref} className="absolute inset-0 h-full w-full" aria-hidden="true" />;
}
