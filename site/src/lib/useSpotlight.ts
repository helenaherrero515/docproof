import { useEffect } from 'react';
import { hasFinePointer, prefersReducedMotion } from './motion';

/**
 * Lights the hairlines of any `.cells` grid near the cursor.
 * One delegated listener sets `--mx` and `--my` on the grid under the pointer.
 */
export function useSpotlight() {
  useEffect(() => {
    if (!hasFinePointer() || prefersReducedMotion()) return;
    let current: HTMLElement | null = null;
    const clear = (el: HTMLElement | null) => {
      el?.style.removeProperty('--mx');
      el?.style.removeProperty('--my');
    };
    const move = (e: PointerEvent) => {
      const target = e.target instanceof Element ? e.target : null;
      const el = target?.closest<HTMLElement>('.cells') ?? null;
      if (current !== el) clear(current);
      current = el;
      if (!el) return;
      const r = el.getBoundingClientRect();
      el.style.setProperty('--mx', `${e.clientX - r.left}px`);
      el.style.setProperty('--my', `${e.clientY - r.top}px`);
    };
    window.addEventListener('pointermove', move, { passive: true });
    return () => {
      window.removeEventListener('pointermove', move);
      clear(current);
    };
  }, []);
}
