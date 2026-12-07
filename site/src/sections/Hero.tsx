import { lazy, Suspense, useCallback, useEffect, useRef } from 'react';
import { ArrowRight, SquareTerminal } from 'lucide-react';
import Magnetic from '../components/Magnetic';
import { gsap, hasFinePointer, heroStore, prefersReducedMotion, ScrollTrigger, useGSAP } from '../lib/motion';

// three.js and React Three Fiber load after the text, in their own chunk.
const VoxelField = lazy(() => import('../components/VoxelField'));

export default function Hero() {
  const ref = useRef<HTMLElement>(null);
  const text = useRef<HTMLDivElement>(null);
  const copy = useRef<HTMLDivElement>(null);
  const fine = hasFinePointer();

  // The voxel band starts under the buttons.
  // Offsets, not bounding boxes, so the intro and parallax transforms don't move it.
  const getTop = useCallback(() => {
    const s = ref.current, t = text.current, c = copy.current;
    if (!s || !t || !c || !s.offsetHeight) return 0.45;
    const bottom = t.offsetTop + c.offsetTop + c.offsetHeight + 12;
    return Math.min(0.78, Math.max(0.2, bottom / s.offsetHeight));
  }, []);

  useGSAP(
    () => {
      if (prefersReducedMotion()) {
        heroStore.intro = 1;
        return;
      }
      heroStore.intro = 0;
      gsap
        .timeline({ defaults: { ease: 'power4.out' } })
        .from('[data-hero-pill]', { autoAlpha: 0, y: 10, scale: 0.96, duration: 0.9 }, 0)
        .from('.h1-line > span', { yPercent: 110, duration: 1.1, stagger: 0.12 }, 0.08)
        .from('[data-hero-fade]', { autoAlpha: 0, y: 16, duration: 0.8, stagger: 0.08 }, '-=0.7')
        .to(heroStore, { intro: 1, duration: 1.8, ease: 'power2.inOut', onUpdate: () => heroStore.wake() }, 0.15);

      // Scroll: a verify scan crosses the field and it tilts back while the text drifts up.
      ScrollTrigger.create({
        trigger: ref.current,
        start: 'top top',
        end: 'bottom top',
        onUpdate: (st) => {
          heroStore.scroll = st.progress;
          heroStore.wake();
        },
      });
      gsap.to(text.current, {
        y: -70,
        ease: 'none',
        scrollTrigger: { trigger: ref.current, start: 'top top', end: 'bottom top', scrub: true },
      });
    },
    { scope: ref },
  );

  // Cursor: hand the pointer to the render loop in normalised device coordinates.
  useEffect(() => {
    const el = ref.current;
    if (!el || !fine || prefersReducedMotion()) return;
    const move = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      heroStore.pointer.x = ((e.clientX - r.left) / r.width) * 2 - 1;
      heroStore.pointer.y = -(((e.clientY - r.top) / r.height) * 2 - 1);
      heroStore.pointer.on = true;
      heroStore.pointer.v++;
      heroStore.wake();
    };
    const leave = () => {
      heroStore.pointer.on = false;
      heroStore.wake();
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerleave', leave);
    return () => {
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerleave', leave);
    };
  }, [fine]);

  return (
    <section ref={ref} id="hero" className="hero flex flex-col" aria-labelledby="hero-h">
      <div className="hero__glow" aria-hidden="true" />
      <Suspense fallback={null}>
        <VoxelField store={heroStore} getTop={getTop} />
      </Suspense>
      <div ref={text} className="relative z-[1] flex flex-col items-center px-[var(--px)] pt-[clamp(36px,5.5vw,76px)] text-center">
        <a href="#proof" className="pill glass mb-[clamp(20px,2.4vw,30px)]" data-hero-pill>
          <span className="live" aria-hidden="true">
            <i />
          </span>
          Live run, December 7, 2026
          <span className="sep hidden sm:block" aria-hidden="true" />
          <span className="go hidden sm:inline-flex">
            Case files <ArrowRight size={13} strokeWidth={2} aria-hidden="true" />
          </span>
        </a>
        <h1 id="hero-h" className="h1">
          <span className="h1-line">
            <span>
              <span className="grad-o">Broken snippets</span> in.
            </span>
          </span>
          <span className="h1-line">
            <span>
              <span className="grad-b">Verified fixes</span> out.
            </span>
          </span>
        </h1>
        <div ref={copy} className="mt-[clamp(20px,2.6vw,30px)] max-w-[540px]">
          <p data-hero-fade className="text-[16px] leading-[1.55] text-pretty text-ink-2">
            DocProof runs every command in your docs in a sandbox, sorts real doc bugs from everything else, fixes them, and proves each fix by running it again.
          </p>
          <div data-hero-fade className="mt-[24px] flex flex-wrap justify-center gap-2.5">
            <Magnetic>
              <a className="btn btn--blue" href="#proof">
                See a fix <ArrowRight className="arr" size={15} strokeWidth={1.75} aria-hidden="true" />
              </a>
            </Magnetic>
            <Magnetic>
              <a className="btn btn--line glass" href="#start">
                Run it <SquareTerminal size={15} strokeWidth={1.5} aria-hidden="true" />
              </a>
            </Magnetic>
          </div>
        </div>
      </div>
    </section>
  );
}
