import { useRef } from 'react';
import { Head, Label } from '../components/ui';
import { gsap, prefersReducedMotion, useGSAP } from '../lib/motion';

const LEVELS = [
  { lvl: 'V0', name: 'Parses', body: 'The snippet is valid syntax.', where: 'No execution' },
  { lvl: 'V1', name: 'Accepted', body: 'The tool accepts the call, checked with networking off.', where: 'Networking off' },
  { lvl: 'V2', name: 'Executes', body: 'It runs against an emulator and the output matches the documented shape.', where: 'Moto emulator only' },
  { lvl: 'V3', name: 'Real', body: 'It works against the real service.', where: 'Only after a person approves' },
];

export default function Levels() {
  const ref = useRef<HTMLElement>(null);

  // Scroll: each meter fills in turn, then the level names rise.
  useGSAP(
    () => {
      if (prefersReducedMotion()) return;
      const trigger = { trigger: '.ladder', start: 'top 75%', once: true };
      gsap.from('.meter i.on', { scaleX: 0, transformOrigin: 'left center', duration: 0.45, ease: 'power3.out', stagger: 0.06, scrollTrigger: trigger });
      gsap.from('.lvl', { yPercent: 40, autoAlpha: 0, duration: 0.8, ease: 'power3.out', stagger: 0.1, scrollTrigger: trigger });
    },
    { scope: ref },
  );

  return (
    <section ref={ref} id="levels" className="sec" aria-labelledby="levels-h">
      <Label>Verification</Label>
      <Head id="levels-h" title="Labeled At The Level It Reached">
        Every fix carries the highest level its rerun passed, never a higher one. A fix that can't be run is reported as “can't verify”, not “fixed”.
      </Head>
      <ol className="cells ladder sm:grid-cols-2 xl:grid-cols-4">
        {LEVELS.map((l, i) => (
          <li key={l.lvl} className={`flex min-h-[280px] flex-col gap-2.5 p-[22px]${i === 3 ? ' gated' : ''}`}>
            <div className="meter" aria-hidden="true">
              {[0, 1, 2, 3].map((k) => (
                <i key={k} className={k <= i ? 'on' : ''} />
              ))}
            </div>
            <span className="lvl">{l.lvl}</span>
            <h3 className="mt-1 text-[18px] font-medium leading-tight tracking-[-0.015em]">{l.name}</h3>
            <p className="text-[14px] leading-[1.55] text-ink-2">{l.body}</p>
            <p className="mono-s mt-auto pt-2.5">{l.where}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}
