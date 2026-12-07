import { useRef } from 'react';
import { ArrowUpRight } from 'lucide-react';
import Magnetic from '../components/Magnetic';
import { Mark } from '../components/ui';
import { REPO } from '../content';
import { ScrollTrigger, useGSAP } from '../lib/motion';
import { placePill } from '../lib/pill';

const LINKS = [
  ['#problem', 'Problem'],
  ['#how', 'How it works'],
  ['#proof', 'Proof'],
  ['#safety', 'Safety'],
  ['#models', 'Models'],
] as const;

export default function Nav() {
  const ref = useRef<HTMLElement>(null);
  const links = useRef<HTMLElement>(null);

  useGSAP(
    () => {
      const nav = ref.current, host = links.current;
      if (!nav || !host) return;
      const anchors = [...host.querySelectorAll<HTMLAnchorElement>('a')];

      // Scroll-spy: a white pill slides under the link of the section being read.
      let active = -1;
      const show = (i: number) => {
        if (i === active) return;
        active = i;
        anchors.forEach((a, k) => a.toggleAttribute('data-on', k === i));
        placePill(host, anchors[i] ?? null);
      };
      LINKS.forEach(([href], i) => {
        const section = document.querySelector(href);
        if (!section) return;
        ScrollTrigger.create({
          trigger: section,
          start: 'top 45%',
          end: 'bottom 45%',
          onToggle: (st) => (st.isActive ? show(i) : active === i && show(-1)),
        });
      });
      const ro = new ResizeObserver(() => active >= 0 && placePill(host, anchors[active]));
      ro.observe(host);

      // Reading down tucks the links away and shrinks the brand to its mark; any scroll back up
      // (more than a few pixels, so a trackpad's jitter doesn't flicker it) brings them back.
      let compact = false, turn = 0;
      const setCompact = (on: boolean, y: number) => {
        compact = on;
        turn = y;
        nav.toggleAttribute('data-compact', on);
      };
      ScrollTrigger.create({
        start: 0,
        end: 'max',
        onUpdate: (st) => {
          const y = st.scroll();
          if (y < 120) {
            if (compact) setCompact(false, y);
            turn = Math.min(turn, y);
          } else if (!compact) {
            if (y < turn) turn = y;
            else if (y - turn > 12) setCompact(true, y);
          } else if (y > turn) turn = y;
          else if (turn - y > 12) setCompact(false, y);
        },
      });
      return () => ro.disconnect();
    },
    { scope: ref },
  );

  return (
    <header ref={ref} className="nav">
      {/* Reading progress, orange to blue; scaled by a scroll-linked GSAP tween. */}
      <span data-progress aria-hidden="true" className="nav__progress" style={{ transform: 'scaleX(0)' }} />
      <a href="#top" className="nav__brand glass" aria-label="DocProof, back to top">
        <Mark className="h-[16px] w-[19px] flex-none" />
        <span className="nav__word">DocProof</span>
      </a>
      <nav ref={links} aria-label="Sections" className="nav__links seg glass">
        <span className="seg__pill" aria-hidden="true" />
        {LINKS.map(([href, label]) => (
          <a key={href} href={href}>
            {label}
          </a>
        ))}
      </nav>
      <Magnetic>
        <a className="btn btn--blue btn--sm" href={REPO}>
          GitHub <ArrowUpRight className="arr" size={14} strokeWidth={1.75} aria-hidden="true" />
        </a>
      </Magnetic>
    </header>
  );
}
