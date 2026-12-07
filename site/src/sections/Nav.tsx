import { ArrowUpRight } from 'lucide-react';
import Magnetic from '../components/Magnetic';
import { Mark } from '../components/ui';
import { REPO } from '../content';

const LINKS = [
  ['#problem', 'Problem'],
  ['#how', 'How it works'],
  ['#proof', 'Proof'],
  ['#safety', 'Safety'],
  ['#models', 'Models'],
] as const;

export default function Nav() {
  return (
    <header className="sticky top-0 z-40 border-b border-line bg-white/90 backdrop-blur-[10px] backdrop-saturate-150">
      <div className="mx-auto flex h-[60px] w-[min(1240px,calc(100%-24px))] items-center justify-between gap-6 px-1 md:w-[min(1240px,calc(100%-64px))]">
        <a href="#top" className="inline-flex items-center gap-[9px] text-[17px] font-medium tracking-[-0.03em]" aria-label="DocProof, back to top">
          <Mark className="h-[17px] w-5" />
          DocProof
        </a>
        <div className="flex items-center gap-7">
          <nav aria-label="Sections" className="hidden gap-6 text-[13.5px] font-medium lg:flex">
            {LINKS.map(([href, label]) => (
              <a key={href} href={href} className="opacity-80 transition-opacity hover:opacity-100">
                {label}
              </a>
            ))}
          </nav>
          <Magnetic>
            <a className="btn btn--blue btn--sm" href={REPO}>
              GitHub <ArrowUpRight className="arr" size={14} strokeWidth={1.75} aria-hidden="true" />
            </a>
          </Magnetic>
        </div>
      </div>
      {/* Reading progress; scaled by a scroll-linked GSAP tween. */}
      <span data-progress aria-hidden="true" className="absolute bottom-[-1px] left-0 h-px w-full origin-left bg-blue" style={{ transform: 'scaleX(0)' }} />
    </header>
  );
}
