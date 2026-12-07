import { gsap } from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { useGSAP } from '@gsap/react';

gsap.registerPlugin(ScrollTrigger, useGSAP);

export { gsap, ScrollTrigger, useGSAP };

const query = (q: string) => typeof window !== 'undefined' && window.matchMedia(q).matches;
export const prefersReducedMotion = () => query('(prefers-reduced-motion: reduce)');
export const hasFinePointer = () => query('(hover: hover) and (pointer: fine)');

/**
 * Shared between GSAP (scroll, intro) and the React Three Fiber render loop.
 * Mutated in place and read every frame; never rendered by React.
 */
export const heroStore = {
  /** 0 at the top of the page, 1 once the hero has scrolled out. */
  scroll: 0,
  /** 0 before the intro, 1 once the field has grown in. */
  intro: 0,
  /** Pointer over the hero in normalised device coordinates. */
  pointer: { x: 0, y: 0, on: false },
};

export type HeroStore = typeof heroStore;
