import { useRef } from 'react';
import { ArrowUp, ArrowUpRight } from 'lucide-react';
import PixelBand from '../components/PixelBand';
import { Label, Mark } from '../components/ui';
import { DOCS, REPO } from '../content';
import { gsap, prefersReducedMotion, useGSAP } from '../lib/motion';

const LINKS = [
  ['Repository', REPO],
  ['Architecture', `${DOCS}/ARCHITECTURE.md`],
  ['Safety', `${DOCS}/SAFETY.md`],
  ['Evaluation', `${DOCS}/EVALUATION.md`],
] as const;

export default function Footer() {
  const ref = useRef<HTMLElement>(null);

  // Scroll: the wordmark rises into place as the footer arrives.
  useGSAP(
    () => {
      if (prefersReducedMotion()) return;
      gsap.from('.foot__word-line > span', {
        yPercent: 105,
        duration: 1.1,
        ease: 'power4.out',
        stagger: 0.1,
        scrollTrigger: { trigger: '.foot__word', start: 'top 92%', once: true },
      });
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
            <span className="grad-o">Doc</span>
            <span className="grad-b">Proof</span>
          </span>
        </p>
      </div>

      <div className="foot__meta">
        <span className="mono-s">MIT License</span>
        <span className="mono-s">HLN @ Infer-a-Thon</span>
        <a href="#top" className="mono-s foot__top" aria-label="Back to top">
          <span className="hidden sm:inline">Back to top</span>
          <ArrowUp size={13} strokeWidth={1.75} aria-hidden="true" />
        </a>
      </div>

      <div className="relative mx-[calc(-1*var(--px))] h-[clamp(120px,13vw,180px)]">
        <PixelBand />
      </div>
    </footer>
  );
}
