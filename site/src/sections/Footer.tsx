import { useRef } from 'react';
import { ArrowUpRight } from 'lucide-react';
import PixelBand from '../components/PixelBand';
import { Label, Mark } from '../components/ui';
import { DOCS, REPO } from '../content';
import { gsap, hasFinePointer, prefersReducedMotion, useGSAP } from '../lib/motion';

const LINKS = [
  ['Repository', REPO],
  ['Architecture', `${DOCS}/ARCHITECTURE.md`],
  ['Safety', `${DOCS}/SAFETY.md`],
  ['Evaluation', `${DOCS}/EVALUATION.md`],
] as const;

/** The wordmark, one span per letter so each can follow the cursor. */
const WORDS = [
  { cls: 'w-doc', text: 'Doc' },
  { cls: 'w-proof', text: 'Proof' },
] as const;

export default function Footer() {
  const ref = useRef<HTMLElement>(null);

  // Scroll: the wordmark rises into place as the footer arrives.
  useGSAP(
    () => {
      if (prefersReducedMotion()) return;
      gsap.from('.foot__w', {
        yPercent: 105,
        duration: 1.1,
        ease: 'power4.out',
        stagger: 0.1,
        scrollTrigger: { trigger: '.foot__word', start: 'top 92%', once: true },
        // The line masks the rise; afterwards it must not clip letters lifted by the cursor.
        onComplete: () => gsap.set('.foot__word-line', { overflow: 'visible' }),
      });
    },
    { scope: ref },
  );

  // Cursor: letters near the pointer lift, lean toward it and grow a little. "Doc" turns from
  // orange to blue under it (repaired), and "Proof" deepens.
  useGSAP(
    () => {
      const root = ref.current;
      const line = root?.querySelector<HTMLElement>('.foot__word-line');
      if (!root || !line) return;
      const words = [...line.querySelectorAll<HTMLElement>('.foot__w')];
      const letters = [...line.querySelectorAll<HTMLElement>('.ch')];
      const cx = letters.map(() => 0), cy = letters.map(() => 0);
      let fs = 100;

      // Each letter shows its own slice of its word's gradient, so the word still reads as one
      // gradient while its letters move on their own. Centres are cached for the cursor.
      // Positions come from the whole offsetParent chain, in page coordinates: they ignore
      // transforms, and a transformed word (the rise-in) becomes its letters' offsetParent.
      const pageOffset = (el: HTMLElement) => {
        let x = 0, y = 0;
        for (let n: HTMLElement | null = el; n; n = n.offsetParent as HTMLElement | null) {
          x += n.offsetLeft;
          y += n.offsetTop;
        }
        return [x, y];
      };
      const measure = () => {
        fs = parseFloat(getComputedStyle(line).fontSize) || fs;
        for (const w of words) {
          const [wx] = pageOffset(w);
          w.style.setProperty('--ww', `${w.offsetWidth}px`);
          for (const l of w.querySelectorAll<HTMLElement>('.ch')) l.style.setProperty('--lx', `${pageOffset(l)[0] - wx}px`);
        }
        letters.forEach((l, i) => {
          const [x, y] = pageOffset(l);
          cx[i] = x + l.offsetWidth / 2;
          cy[i] = y + l.offsetHeight / 2;
        });
      };
      measure();
      document.fonts?.ready.then(measure);
      const ro = new ResizeObserver(measure);
      ro.observe(line);
      if (!hasFinePointer() || prefersReducedMotion()) return () => ro.disconnect();

      const cur = letters.map(() => ({ y: 0, r: 0, s: 1, t: 0 }));
      let px = 0, py = 0, inside = false, raf = 0, last = 0;

      const tick = (now: number) => {
        raf = 0;
        const dt = last ? Math.min(0.05, (now - last) / 1000) : 1 / 60;
        last = now;
        const k = 1 - Math.exp(-dt * 11);
        const R = fs * 0.95;
        let busy = false;
        letters.forEach((el, i) => {
          const dx = px - (cx[i] - window.scrollX);
          const dy = py - (cy[i] - window.scrollY);
          const e = inside ? Math.max(0, 1 - Math.hypot(dx, dy * 1.3) / R) : 0;
          const p = e * e * (3 - 2 * e);
          const lean = Math.max(-1, Math.min(1, dx / R));
          const c = cur[i];
          const ty = -p * fs * 0.09, tr = lean * p * 6, ts = 1 + p * 0.05;
          c.y += (ty - c.y) * k;
          c.r += (tr - c.r) * k;
          c.s += (ts - c.s) * k;
          c.t += (p - c.t) * k;
          if (Math.abs(ty - c.y) > 0.05 || Math.abs(tr - c.r) > 0.01 || Math.abs(p - c.t) > 0.002) busy = true;
          el.style.transform = `translate3d(0, ${c.y.toFixed(2)}px, 0) rotate(${c.r.toFixed(2)}deg) scale(${c.s.toFixed(4)})`;
          el.style.setProperty('--t', c.t.toFixed(3));
        });
        if (busy) raf = requestAnimationFrame(tick);
        else last = 0;
      };
      const kick = () => {
        if (!raf) raf = requestAnimationFrame(tick);
      };
      const move = (e: PointerEvent) => {
        px = e.clientX;
        py = e.clientY;
        inside = true;
        kick();
      };
      const leave = () => {
        inside = false;
        kick();
      };
      root.addEventListener('pointermove', move);
      root.addEventListener('pointerleave', leave);
      return () => {
        ro.disconnect();
        cancelAnimationFrame(raf);
        root.removeEventListener('pointermove', move);
        root.removeEventListener('pointerleave', leave);
      };
    },
    { scope: ref },
  );

  return (
    <footer ref={ref} className="sec pb-0">
      <div className="cells lg:grid-cols-[1.25fr_1fr_1fr]">
        <div className="foot__cell">
          <div data-reveal className="flex h-full flex-col gap-4">
            <p className="inline-flex items-center gap-[9px] text-[19px] font-medium tracking-[-0.03em]">
              <Mark className="h-[18px] w-[21px]" />
              DocProof
            </p>
            <p className="max-w-[40ch] text-[14.5px] leading-[1.6] text-ink-2">
              Finds broken code in docs, fixes it, and proves each fix by running it in a sandbox. Nothing is pushed until a person types “yes”.
            </p>
            <p className="mono-s mt-auto pt-3">Bash · AWS CLI · Python</p>
          </div>
        </div>

        <div className="foot__cell">
          <div data-reveal className="flex h-full flex-col gap-3">
            <Label tone="o" className="mb-2" reveal={false}>
              Built for
            </Label>
            <p className="text-[19px] font-medium leading-[1.25] tracking-[-0.02em] text-balance">
              Superlinked × GeekRoom <span className="whitespace-nowrap">Infer-a-Thon</span>
            </p>
            <p className="mono-s">Track 2 · Agentic Engineering</p>
            <p className="mt-auto border-t border-dashed border-line-2 pt-4 text-[13.5px] leading-[1.55] text-ink-2">
              Superlinked has permission to republish this project as an example.
            </p>
          </div>
        </div>

        <div className="foot__cell">
          <div data-reveal>
            <Label className="mb-4" reveal={false}>
              Read
            </Label>
            <ul className="foot__links">
              {LINKS.map(([label, href], i) => (
                <li key={label}>
                  <a href={href} className="group">
                    <span className="n">{String(i + 1).padStart(2, '0')}</span>
                    {label}
                    <ArrowUpRight size={15} strokeWidth={1.5} aria-hidden="true" className="arr" />
                  </a>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>

      <div className="foot__wordwrap mt-[clamp(56px,8vw,112px)]">
        <p className="foot__word" aria-hidden="true">
          <span className="foot__word-line">
            {WORDS.map((w) => (
              <span key={w.text} className={`foot__w ${w.cls}`}>
                {[...w.text].map((c, i) => (
                  <span key={i} className="ch">
                    {c}
                  </span>
                ))}
              </span>
            ))}
          </span>
        </p>
      </div>

      <div className="foot__meta">
        <span className="mono-s">MIT License</span>
        <span className="mono-s">HLN @ Infer-a-Thon</span>
      </div>

      <div className="relative mx-[calc(-1*var(--px))] h-[clamp(120px,13vw,180px)]">
        <PixelBand />
      </div>
    </footer>
  );
}
