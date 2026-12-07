import { useRef } from 'react';
import { ArrowUpRight } from 'lucide-react';
import PixelBand from '../components/PixelBand';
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
        duration: 1,
        ease: 'power4.out',
        stagger: 0.12,
        scrollTrigger: { trigger: '.foot__word', start: 'top 95%', once: true },
      });
    },
    { scope: ref },
  );

  return (
    <footer ref={ref} className="sec pb-0">
      <div className="grid gap-7 lg:grid-cols-[1.3fr_1fr_1fr] lg:gap-12">
        <p className="max-w-[42ch] text-[14.5px] leading-[1.6] text-ink-2">
          DocProof finds broken code in docs, fixes it, and proves each fix by running it in a sandbox. Built for the Superlinked × GeekRoom Infer-a-Thon, Track 2: Agentic Engineering.
        </p>
        <p className="max-w-[42ch] text-[14.5px] leading-[1.6] text-ink-2">Superlinked has permission to republish this project as an example.</p>
        <ul>
          {LINKS.map(([label, href], i) => (
            <li key={label} className={i ? 'border-t border-dashed border-line-2' : ''}>
              <a href={href} className="group flex justify-between py-[9px] text-[14.5px] font-medium">
                {label}
                <ArrowUpRight size={15} strokeWidth={1.5} aria-hidden="true" className="text-ink-3 transition-[color,translate] duration-200 group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-blue" />
              </a>
            </li>
          ))}
        </ul>
      </div>
      <p className="foot__word mt-[clamp(56px,9vw,120px)]" aria-hidden="true">
        <span className="foot__word-line">
          <span className="grad-o">Doc</span>
          <span className="grad-b">Proof</span>
        </span>
      </p>
      <div className="mt-7 flex flex-wrap justify-between gap-x-6 gap-y-2">
        <span className="mono-s">MIT License</span>
        <span className="mono-s">DocProof is a working name</span>
      </div>
      <div className="relative mx-[calc(-1*var(--px))] mt-6 h-[150px]">
        <PixelBand />
      </div>
    </footer>
  );
}
