import { useEffect, useMemo, useRef, useState } from 'react';
import * as ToggleGroup from '@radix-ui/react-toggle-group';
import { rng } from '../lib/field';
import { prefersReducedMotion, ScrollTrigger, useGSAP } from '../lib/motion';

const CATEGORIES = [
  { key: 'ok', n: 722, label: 'Accepted by the CLI' },
  { key: 'file', n: 59, label: 'Needs a local file, not a doc bug' },
  { key: 'bug', n: 8, label: 'Real doc bugs the CLI rejects' },
  { key: 'ph', n: 5, label: 'Placeholder fails the schema' },
  { key: 'skip', n: 5, label: 'Skipped: Windows or needs a real shell' },
  { key: 'und', n: 1, label: 'Rejected, cause not yet decided' },
] as const;

const COLS = 40, ROWS = 20, PITCH = 13, SIZE = 10;
const VIEW_W = COLS * PITCH - 3, VIEW_H = ROWS * PITCH - 3;
const FILL: Record<string, string> = { ok: '#E5E7EC', file: '#B4C3FF', bug: '#FF5B14', ph: '#1F4EF5', skip: '#9A9EA6', und: '#0E0F11' };
const KEYS = CATEGORIES.map((c) => c.key as string);
const POP_MS = 600, FADE_MS = 250, DIMMED = 0.12;

/** back.out(2): overshoots a little, then settles. */
const backOut = (p: number) => (p - 1) * (p - 1) * (3 * (p - 1) + 2) + 1;

/**
 * The pilot sample, one square per command, in a fixed random order. Drawn on a canvas:
 * 800 separately animated SVG squares cost a full style pass on every frame of the reveal.
 */
export function WaffleChart({ focus }: { focus: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const api = useRef<{ focus: (k: string) => void } | null>(null);

  const squares = useMemo(() => {
    const keys: string[] = CATEGORIES.flatMap((c) => Array<string>(c.n).fill(c.key));
    const r = rng(7049);
    for (let i = keys.length - 1; i > 0; i--) {
      const j = (r() * (i + 1)) | 0;
      [keys[i], keys[j]] = [keys[j], keys[i]];
    }
    return keys.map((k, i) => {
      const col = i % COLS, row = Math.floor(i / COLS);
      // A diagonal wave from the top left, roughened so it reads as pixels settling.
      return { cat: KEYS.indexOf(k), x: col * PITCH, y: row * PITCH, delay: (col + row * 1.6) * 13 + r() * 90 };
    });
  }, []);

  useGSAP(
    () => {
      const canvas = ref.current;
      const ctx = canvas?.getContext('2d');
      if (!canvas || !ctx) return;
      const reduce = prefersReducedMotion();
      let scale = 1, raf = 0, last = 0;
      let t0 = reduce ? -Infinity : NaN; // NaN until the chart scrolls into view
      const alpha = KEYS.map(() => 1), target = KEYS.map(() => 1);

      const draw = (now: number) => {
        raf = 0;
        const dt = last ? now - last : 16;
        last = now;
        let busy = false;
        for (let c = 0; c < alpha.length; c++) {
          if (alpha[c] === target[c]) continue;
          const step = reduce ? 1 : dt / FADE_MS;
          alpha[c] = alpha[c] < target[c] ? Math.min(target[c], alpha[c] + step) : Math.max(target[c], alpha[c] - step);
          busy = true;
        }
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        if (Number.isNaN(t0)) return;
        ctx.setTransform(scale, 0, 0, scale, 0, 0);
        const paths = KEYS.map(() => new Path2D());
        for (const q of squares) {
          const p = Math.min(1, Math.max(0, (now - t0 - q.delay) / POP_MS));
          if (p < 1) busy = true;
          if (p <= 0) continue;
          const z = SIZE * backOut(p), off = (SIZE - z) / 2;
          paths[q.cat].rect(q.x + off, q.y + off, z, z);
        }
        paths.forEach((path, c) => {
          ctx.globalAlpha = alpha[c];
          ctx.fillStyle = FILL[KEYS[c]];
          ctx.fill(path);
        });
        ctx.globalAlpha = 1;
        if (busy) request();
      };
      const request = () => {
        if (!raf) raf = requestAnimationFrame(draw);
      };

      const fit = () => {
        const w = canvas.clientWidth;
        if (!w) return;
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(w * (VIEW_H / VIEW_W) * dpr);
        scale = canvas.width / VIEW_W;
        last = 0;
        request();
      };
      const ro = new ResizeObserver(fit);
      ro.observe(canvas);

      api.current = {
        focus: (k) => {
          KEYS.forEach((key, c) => (target[c] = !k || key === k ? 1 : DIMMED));
          if (!raf) last = 0; // the first frame after an idle spell would otherwise skip the fade
          request();
        },
      };

      if (!reduce) {
        ScrollTrigger.create({
          trigger: canvas,
          start: 'top 82%',
          once: true,
          onEnter: () => {
            t0 = performance.now();
            request();
          },
        });
      }
      return () => {
        ro.disconnect();
        cancelAnimationFrame(raf);
        api.current = null;
      };
    },
    { dependencies: [squares] },
  );

  useEffect(() => api.current?.focus(focus), [focus]);

  return (
    <canvas
      ref={ref}
      className="block h-auto w-full"
      style={{ aspectRatio: `${VIEW_W} / ${VIEW_H}` }}
      role="img"
      aria-label="800 squares, one per sampled command: 722 accepted by the CLI, 59 need a local file, 8 real doc bugs, 5 placeholders that fail the schema, 5 skipped, 1 not yet decided."
    />
  );
}

/** Legend that doubles as a filter: hover or focus previews a category, a click pins it. */
export function WaffleLegend({ pinned, onPin, onPreview }: { pinned: string; onPin: (k: string) => void; onPreview: (k: string) => void }) {
  return (
    <ToggleGroup.Root type="single" value={pinned} onValueChange={onPin} aria-label="Highlight a result in the chart" className="mt-auto">
      {CATEGORIES.map((c) => (
        <ToggleGroup.Item
          key={c.key}
          value={c.key}
          className="legend-item"
          onPointerEnter={() => onPreview(c.key)}
          onPointerLeave={() => onPreview('')}
          onFocus={() => onPreview(c.key)}
          onBlur={() => onPreview('')}
        >
          <i className={`sw w-${c.key}`} />
          <span>{c.label}</span>
          <b className="font-mono text-[12.5px] font-medium text-ink">{c.n}</b>
        </ToggleGroup.Item>
      ))}
    </ToggleGroup.Root>
  );
}

export function useWaffleFocus() {
  const [pinned, setPinned] = useState('');
  const [preview, setPreview] = useState('');
  return { pinned, setPinned, setPreview, focus: preview || pinned };
}
