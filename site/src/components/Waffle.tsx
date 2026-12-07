import { useMemo, useRef, useState } from 'react';
import * as ToggleGroup from '@radix-ui/react-toggle-group';
import { rng } from '../lib/field';
import { gsap, prefersReducedMotion, useGSAP } from '../lib/motion';

const CATEGORIES = [
  { key: 'ok', n: 722, label: 'Accepted by the CLI' },
  { key: 'file', n: 59, label: 'Needs a local file, not a doc bug' },
  { key: 'bug', n: 8, label: 'Real doc bugs the CLI rejects' },
  { key: 'ph', n: 5, label: 'Placeholder fails the schema' },
  { key: 'skip', n: 5, label: 'Skipped: Windows or needs a real shell' },
  { key: 'und', n: 1, label: 'Rejected, cause not yet decided' },
] as const;

const COLS = 40, PITCH = 13, SIZE = 10;

/** The pilot sample, one square per command, in a fixed random order. */
export function WaffleChart({ focus }: { focus: string }) {
  const ref = useRef<SVGSVGElement>(null);

  const squares = useMemo(() => {
    const keys: string[] = CATEGORIES.flatMap((c) => Array<string>(c.n).fill(c.key));
    const r = rng(7049);
    for (let i = keys.length - 1; i > 0; i--) {
      const j = (r() * (i + 1)) | 0;
      [keys[i], keys[j]] = [keys[j], keys[i]];
    }
    return keys.map((k, i) => (
      <rect key={i} x={(i % COLS) * PITCH} y={Math.floor(i / COLS) * PITCH} width={SIZE} height={SIZE} className={`w-${k}`} />
    ));
  }, []);

  // Scroll: the squares assemble in random order when the chart comes into view.
  // Scale only: the rects transition opacity in CSS (for the legend filter), and a
  // ScrollTrigger refresh mid-transition would record a half-faded opacity as the end value.
  useGSAP(
    () => {
      if (prefersReducedMotion()) return;
      gsap.from('rect', {
        scale: 0,
        transformOrigin: '50% 50%',
        duration: 0.45,
        ease: 'back.out(2)',
        stagger: { each: 0.0016, from: 'random' },
        scrollTrigger: { trigger: ref.current, start: 'top 82%', once: true },
      });
    },
    { scope: ref },
  );

  return (
    <svg
      ref={ref}
      className="waffle"
      viewBox={`0 0 ${COLS * PITCH - 3} ${20 * PITCH - 3}`}
      data-focus={focus || undefined}
      role="img"
      aria-label="800 squares, one per sampled command: 722 accepted by the CLI, 59 need a local file, 8 real doc bugs, 5 placeholders that fail the schema, 5 skipped, 1 not yet decided."
    >
      {squares}
    </svg>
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
