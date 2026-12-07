import { gsap } from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { SplitText } from 'gsap/SplitText';
import { useGSAP } from '@gsap/react';

gsap.registerPlugin(ScrollTrigger, SplitText, useGSAP);

export { gsap, ScrollTrigger, SplitText, useGSAP };

const query = (q: string) => typeof window !== 'undefined' && window.matchMedia(q).matches;
export const prefersReducedMotion = () => query('(prefers-reduced-motion: reduce)');
export const hasFinePointer = () => query('(hover: hover) and (pointer: fine)');

/**
 * Shared between GSAP (scroll, intro) and the React Three Fiber render loop.
 * Mutated in place and read on each rendered frame; never rendered by React.
 * The hero only renders on demand, so whoever changes a value calls `wake()`.
 */
export const heroStore = {
  /** 0 at the top of the page, 1 once the hero has scrolled out. */
  scroll: 0,
  /** 0 before the intro, 1 once the field has grown in. */
  intro: 0,
  /** Pointer over the hero in normalised device coordinates; `v` counts moves. */
  pointer: { x: 0, y: 0, on: false, v: 0 },
  /** Asks the hero for a frame. Set by the canvas once it mounts. */
  wake: () => {},
};

export type HeroStore = typeof heroStore;
