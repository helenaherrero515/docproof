import { useRef } from 'react';
import Nav from './sections/Nav';
import Hero from './sections/Hero';
import Problem, { RunsAgainst } from './sections/Problem';
import HowItWorks from './sections/HowItWorks';
import Proof from './sections/Proof';
import Levels from './sections/Levels';
import Safety from './sections/Safety';
import Models from './sections/Models';
import Start from './sections/Start';
import Footer from './sections/Footer';
import { gsap, prefersReducedMotion, ScrollTrigger, useGSAP } from './lib/motion';
import { useSpotlight } from './lib/useSpotlight';

export default function App() {
  const root = useRef<HTMLDivElement>(null);
  useSpotlight();

  useGSAP(
    () => {
      // Reading progress in the nav.
      gsap.to('[data-progress]', { scaleX: 1, ease: 'none', scrollTrigger: { start: 0, end: 'max', scrub: 0.3 } });
      document.fonts?.ready.then(() => ScrollTrigger.refresh());
      if (prefersReducedMotion()) return;

      // Labels, headings, list rows and panels rise in as they enter, in small batches.
      const items = gsap.utils.toArray<HTMLElement>('[data-reveal]');
      gsap.set(items, { autoAlpha: 0, y: 22 });
      ScrollTrigger.batch(items, {
        start: 'top 90%',
        once: true,
        onEnter: (els) => gsap.to(els, { autoAlpha: 1, y: 0, duration: 0.8, ease: 'power3.out', stagger: 0.07, overwrite: true }),
      });
    },
    { scope: root },
  );

  return (
    <div ref={root}>
      <Nav />
      <main id="top" className="page">
        <Hero />
        <RunsAgainst />
        <Problem />
        <HowItWorks />
        <Proof />
        <Levels />
        <Safety />
        <Models />
        <Start />
        <Footer />
      </main>
    </div>
  );
}
