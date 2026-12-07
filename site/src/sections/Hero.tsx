import { lazy, Suspense, useCallback, useEffect, useRef } from 'react';
import { ArrowRight, SquareTerminal } from 'lucide-react';
import Magnetic from '../components/Magnetic';
import { gsap, hasFinePointer, heroStore, prefersReducedMotion, ScrollTrigger, useGSAP } from '../lib/motion';

// three.js and React Three Fiber load after the text, in their own chunk.
const VoxelField = lazy(() => import('../components/VoxelField'));

export default function Hero() {
  const ref = useRef<HTMLElement>(null);
  const text = useRef<HTMLDivElement>(null);
  const h1 = useRef<HTMLHeadingElement>(null);
  const copy = useRef<HTMLDivElement>(null);
  const fine = hasFinePointer();
  // The hover repair and the scroll sweep are both off under reduced motion, so is their hint.
  const interactive = fine && !prefersReducedMotion();

  // The voxel band starts under the headline (under the buttons on narrow screens).
  // Offsets, not bounding boxes, so the intro and parallax transforms don't move it.
  const getTop = useCallback(() => {
    const s = ref.current, t = text.current, h = h1.current, c = copy.current;
    if (!s || !t || !h || !c || !s.offsetHeight) return 0.45;
    const anchor = s.offsetWidth < 760 ? c : h;
    const bottom = t.offsetTop + anchor.offsetTop + anchor.offsetHeight + 16;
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
        .from('.h1-line > span', { yPercent: 110, duration: 1.1, stagger: 0.12 })
        .from('[data-hero-fade]', { autoAlpha: 0, y: 16, duration: 0.8, stagger: 0.08 }, '-=0.7')
        .to(heroStore, { intro: 1, duration: 1.8, ease: 'power2.inOut' }, 0.15);

      // Scroll: the field is repaired and tilts back while the text drifts up.
      ScrollTrigger.create({
        trigger: ref.current,
        start: 'top top',
        end: 'bottom top',
        onUpdate: (st) => {
          heroStore.scroll = st.progress;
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
    };
    const leave = () => {
      heroStore.pointer.on = false;
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerleave', leave);
    return () => {
      el.removeEventListener('pointermove', move);
      el.removeEventListener('pointerleave', leave);
    };
  }, [fine]);

  return (
    <section ref={ref} id="hero" className="sec hero flex flex-col" aria-labelledby="hero-h">
      <Suspense fallback={null}>
        <VoxelField store={heroStore} getTop={getTop} />
      </Suspense>
      <div ref={text} className="relative z-[1] px-[var(--px)] pt-[clamp(40px,6vw,84px)]">
        <h1 ref={h1} id="hero-h" className="h1">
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
        <div ref={copy} className="mt-[clamp(24px,3vw,36px)] max-w-[380px]">
          <p data-hero-fade className="text-[15px] leading-[1.55] text-pretty text-ink-2">
            DocProof runs every command in your docs in a sandbox, sorts real doc bugs from everything else, fixes them, and proves each fix by running it again.
          </p>
          <div data-hero-fade className="mt-[22px] flex flex-wrap gap-2.5">
            <Magnetic>
              <a className="btn btn--blue" href="#proof">
                See a fix <ArrowRight className="arr" size={15} strokeWidth={1.75} aria-hidden="true" />
              </a>
            </Magnetic>
            <Magnetic>
              <a className="btn btn--line" href="#start">
                Run it <SquareTerminal size={15} strokeWidth={1.5} aria-hidden="true" />
              </a>
            </Magnetic>
          </div>
        </div>
      </div>
      {interactive && (
        <p data-hero-fade className="mono-s absolute bottom-4 right-[var(--px)] z-[1] hidden bg-ink px-2.5 py-2 text-white md:block">
          Hover the orange to repair it · scroll to verify
        </p>
      )}
    </section>
  );
}
