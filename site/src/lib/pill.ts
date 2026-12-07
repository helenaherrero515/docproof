/**
 * Slides a container's `.seg__pill` under `target`, or fades it out when `target` is null.
 * The container must be positioned, so the target's offsets are measured from it.
 * The first placement after a hide snaps into position instead of sliding in from the last one.
 */
export function placePill(host: HTMLElement, target: HTMLElement | null) {
  const s = host.style;
  if (!target) {
    s.setProperty('--po', '0');
    host.dataset.pill = 'off';
    return;
  }
  const snap = host.dataset.pill !== 'on';
  if (snap) host.setAttribute('data-snap', '');
  s.setProperty('--pl', `${target.offsetLeft}px`);
  s.setProperty('--pt', `${target.offsetTop}px`);
  s.setProperty('--pw', `${target.offsetWidth}px`);
  s.setProperty('--ph', `${target.offsetHeight}px`);
  s.setProperty('--po', '1');
  host.dataset.pill = 'on';
  if (snap) {
    void host.offsetWidth; // commit the position before transitions come back on
    host.removeAttribute('data-snap');
  }
}
