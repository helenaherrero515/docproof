import { useEffect, useMemo, useRef, useState } from 'react';
import { Canvas, useFrame, useThree } from '@react-three/fiber';
import * as THREE from 'three';
import { bayer, colorIndex, densityAt, edgeAt, hueAt, noise2, PALETTE, ridgeAt, sizeStep, streakAt } from '../lib/field';
import { prefersReducedMotion, type HeroStore } from '../lib/motion';

interface Props {
  store: HeroStore;
  /** Where the terrain band starts, as a share of the canvas height. */
  getTop: () => number;
}

/** Terrain drift: the noise field moves this often, in milliseconds, by `DRIFT_STEP`. */
const DRIFT_MS = 200;
const DRIFT_STEP = 0.012;

/**
 * The hero's pixel terrain as one instanced mesh of voxels.
 * Cursor: the camera leans toward the pointer, and voxels under it are repaired (orange to blue)
 * and lifted toward the viewer, then drift back. Scroll: a verify scan crosses the field left to
 * right, lifting the voxels at its front and leaving them blue behind it, while the field tilts back.
 *
 * Renders on demand: a frame is drawn only when the pointer, scroll, intro or drift changes something.
 */
export default function VoxelField({ store, getTop }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(true);
  const [dpr, setDpr] = useState(() => Math.min(1.5, window.devicePixelRatio || 1));
  const reduce = useMemo(prefersReducedMotion, []);

  useEffect(() => {
    const el = wrap.current;
    if (!el || !('IntersectionObserver' in window)) return;
    const io = new IntersectionObserver(([e]) => setVisible(e.isIntersecting), { rootMargin: '120px' });
    io.observe(el);
    return () => io.disconnect();
  }, []);

  return (
    <div ref={wrap} className="hero__art" aria-hidden="true">
      <Canvas
        flat
        dpr={dpr}
        frameloop={visible ? 'demand' : 'never'}
        camera={{ fov: 18, position: [0, 0, 300], near: 1, far: 5000 }}
        gl={{ antialias: true, alpha: true, powerPreference: 'high-performance' }}
      >
        <ambientLight intensity={Math.PI * 0.72} />
        <directionalLight position={[0.25, 0.35, 1]} intensity={Math.PI * 0.3} />
        <directionalLight position={[-1, 1.3, 0.35]} intensity={Math.PI * 0.2} />
        <Field store={store} getTop={getTop} reduce={reduce} active={visible} onSlow={() => setDpr(1)} />
      </Canvas>
    </div>
  );
}

function Field({ store, getTop, reduce, active, onSlow }: Props & { reduce: boolean; active: boolean; onSlow: () => void }) {
  const { size, camera, invalidate } = useThree();
  const cellPx = size.width < 640 ? 9 : 11;
  const cols = Math.max(8, Math.ceil(size.width / cellPx));
  const rows = Math.max(8, Math.ceil(size.height / cellPx));

  const [top, setTop] = useState(0.45);
  useEffect(() => {
    const update = () => setTop(getTop());
    update();
    document.fonts?.ready.then(update);
  }, [getTop, size.width, size.height]);

  const topRow = Math.min(rows - 1, Math.floor(top * rows));
  const bandRows = rows - topRow;
  const count = cols * bandRows;

  const [n, n2] = useMemo(() => [noise2(1046), noise2(1053)], []);
  const palette = useMemo(() => PALETTE.map((hex) => new THREE.Color(hex)), []);
  const colors = useMemo(() => new Float32Array(count * 3), [count]);
  // Per-voxel values that only change when the terrain drifts, so a frame never touches the noise.
  const cell = useMemo(
    () => ({
      size: new Float32Array(count),
      depth: new Float32Array(count),
      hue: new Float32Array(count),
      edge: new Float32Array(count),
      streak: new Float32Array(count),
      heal: new Float32Array(count),
    }),
    [count],
  );
  const mesh = useRef<THREE.InstancedMesh>(null);
  const tmp = useMemo(
    () => ({
      ray: new THREE.Raycaster(),
      plane: new THREE.Plane(new THREE.Vector3(0, 0, 1), 0),
      hit: new THREE.Vector3(),
      ndc: new THREE.Vector2(),
    }),
    [],
  );
  const st = useRef({ t: 0, baseT: -1, key: '', cx: 0, cy: 0, dist: 300, scroll: -1, intro: -1, ptr: -1, was: false, slow: 0, lowered: false });

  // The render loop runs on demand; anything that changes the store wakes it.
  useEffect(() => {
    store.wake = invalidate;
    invalidate();
    return () => {
      store.wake = () => {};
    };
  }, [store, invalidate]);

  // Drift the terrain a step at a time while the hero is on screen.
  useEffect(() => {
    if (reduce || !active) return;
    const id = window.setInterval(() => {
      st.current.t += DRIFT_STEP;
      invalidate();
    }, DRIFT_MS);
    return () => window.clearInterval(id);
  }, [reduce, active, invalidate]);

  useEffect(() => {
    mesh.current?.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
  }, [count]);

  // Fit the camera so one voxel is one cell of `cellPx` CSS pixels.
  useEffect(() => {
    const cam = camera as THREE.PerspectiveCamera;
    const dist = rows / 2 / Math.tan(THREE.MathUtils.degToRad(cam.fov / 2));
    st.current.dist = dist;
    cam.near = dist / 20;
    cam.far = dist * 4;
    cam.position.set(0, 0, dist);
    cam.lookAt(0, 0, 0);
    cam.updateProjectionMatrix();
    invalidate();
  }, [rows, camera, invalidate]);

  /**
   * Sample the noise for every voxel. The layout pass (hue, scan edge, streaks) runs when the
   * canvas resizes; a drift step only resamples the density of voxels below the ridge.
   */
  const sampleTerrain = (t: number, layout: boolean) => {
    const span = 1 - top;
    let idx = 0;
    for (let i = 0; i < cols; i++) {
      const u = (i + 0.5) / cols;
      const X = (i + 0.5) / rows;
      const ridge = ridgeAt(u, t, n);
      for (let j = topRow; j < rows; j++, idx++) {
        const Y = (j + 0.5) / rows;
        const b = bayer(i, j);
        if (layout) {
          cell.hue[idx] = hueAt(u, X, Y, b, n2);
          cell.edge[idx] = edgeAt(u, X, Y, b, n2);
          cell.streak[idx] = streakAt(X, Y, n2);
        }
        const d = densityAt(u, X, Y, (Y - top) / span, ridge, t, n, cell.streak[idx]);
        cell.size[idx] = d > 0 ? sizeStep(d + b * 0.22) : 0;
        cell.depth[idx] = 0.6 + Math.min(1.4, d) * 1.4;
      }
    }
  };

  useFrame((_, delta) => {
    const m = mesh.current;
    if (!m) return;
    const s = st.current;
    const dt = Math.min(delta, 0.05);
    const p = store.pointer;
    let animating = false;
    let dirty = false;

    // Camera: lean toward the pointer, tilt back as the hero scrolls away.
    const tx = p.on && !reduce ? p.x : 0;
    const ty = p.on && !reduce ? p.y : 0;
    const k = Math.min(1, dt * 3);
    s.cx += (tx - s.cx) * k;
    s.cy += (ty - s.cy) * k;
    if (Math.abs(tx - s.cx) > 0.0005 || Math.abs(ty - s.cy) > 0.0005) animating = true;
    const yaw = s.cx * 0.14;
    // Scroll is eased here so the scan glides between wheel steps instead of jumping.
    const prevScroll = s.scroll;
    s.scroll = s.scroll < 0 ? store.scroll : s.scroll + (store.scroll - s.scroll) * Math.min(1, dt * 7);
    if (Math.abs(store.scroll - s.scroll) > 0.0005) animating = true;
    else s.scroll = store.scroll;
    const pitch = s.cy * 0.08 - s.scroll * 0.32;
    camera.position.set(
      Math.sin(yaw) * Math.cos(pitch) * s.dist,
      Math.sin(pitch) * s.dist,
      Math.cos(yaw) * Math.cos(pitch) * s.dist,
    );
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld();

    const key = `${cols}x${rows}x${top}`;
    if (s.key !== key || s.baseT !== s.t) {
      sampleTerrain(s.t, s.key !== key);
      s.key = key;
      s.baseT = s.t;
      dirty = true;
    }

    // Repair under the pointer when it moves; repaired voxels drift back over about four seconds.
    const heal = cell.heal;
    let healing = false;
    const decay = dt * 0.22;
    for (let i = 0; i < count; i++) {
      if (heal[i] > 0) {
        heal[i] = Math.max(0, heal[i] - decay);
        healing = true;
      }
    }
    if (p.on && !reduce && p.v !== s.ptr) {
      s.ptr = p.v;
      tmp.ndc.set(p.x, p.y);
      tmp.ray.setFromCamera(tmp.ndc, camera);
      if (tmp.ray.ray.intersectPlane(tmp.plane, tmp.hit)) {
        const ci = tmp.hit.x + cols / 2;
        const cj = rows / 2 - tmp.hit.y - topRow;
        const R = 7;
        const i0 = Math.max(0, Math.floor(ci - R)), i1 = Math.min(cols - 1, Math.ceil(ci + R));
        const j0 = Math.max(0, Math.floor(cj - R)), j1 = Math.min(bandRows - 1, Math.ceil(cj + R));
        for (let i = i0; i <= i1; i++) {
          for (let j = j0; j <= j1; j++) {
            const e = 1 - Math.hypot(i + 0.5 - ci, j + 0.5 - cj) / R;
            if (e <= 0) continue;
            const v = e * e * (3 - 2 * e);
            const idx = i * bandRows + j;
            if (v > heal[idx]) {
              heal[idx] = v;
              healing = true;
            }
          }
        }
      }
    }
    if (healing) dirty = animating = true;
    if (s.scroll !== prevScroll || store.intro !== s.intro) {
      s.intro = store.intro;
      dirty = true;
    }

    if (dirty) {
      // The verify scan: its front runs from just left of the field to just past it.
      const scan = reduce ? -1 : -0.08 + s.scroll * 1.45;
      const arr = m.instanceMatrix.array as Float32Array;
      let idx = 0;
      for (let i = 0; i < cols; i++) {
        const u = (i + 0.5) / cols;
        const g0 = Math.min(1, Math.max(0, s.intro * 1.6 - u * 0.6));
        const grow = g0 * g0 * (3 - 2 * g0);
        for (let j = topRow; j < rows; j++, idx++) {
          const o = idx * 16;
          const size0 = cell.size[idx];
          const sz = size0 * grow;
          if (sz <= 0) {
            arr.fill(0, o, o + 16);
            continue;
          }
          const h = heal[idx];
          const e = cell.edge[idx];
          const ahead = (e - scan) / 0.035;
          const front = scan > -0.06 && ahead > -3 && ahead < 3 ? Math.exp(-ahead * ahead) : 0;
          const depth = cell.depth[idx];
          const w = sz * (0.87 + front * 0.13); // a gap between voxels, closed at the scan front
          arr[o] = w; arr[o + 1] = 0; arr[o + 2] = 0; arr[o + 3] = 0;
          arr[o + 4] = 0; arr[o + 5] = w; arr[o + 6] = 0; arr[o + 7] = 0;
          arr[o + 8] = 0; arr[o + 9] = 0; arr[o + 10] = depth; arr[o + 11] = 0;
          arr[o + 12] = i + 0.5 - cols / 2;
          arr[o + 13] = rows / 2 - (j + 0.5);
          arr[o + 14] = depth / 2 + h * 3.2 + front * 2.6;
          arr[o + 15] = 1;
          const ci = front > 0.45 ? 5 : e < scan ? colorIndex(1, size0) : colorIndex(cell.hue[idx] + h * 1.4, size0);
          const c = palette[ci];
          colors[idx * 3] = c.r;
          colors[idx * 3 + 1] = c.g;
          colors[idx * 3 + 2] = c.b;
        }
      }
      m.instanceMatrix.needsUpdate = true;
      if (m.instanceColor) m.instanceColor.needsUpdate = true;
    }

    // Lower the resolution if continuous animation keeps missing 30 fps. Frames after an idle gap
    // carry the whole gap as their delta, so only back-to-back frames count.
    if (s.was && !s.lowered) {
      s.slow = delta > 0.034 ? s.slow + 1 : Math.max(0, s.slow - 1);
      if (s.slow > 24) {
        s.lowered = true;
        onSlow();
      }
    }
    s.was = animating;
    if (animating) invalidate();
  });

  return (
    <instancedMesh key={count} ref={mesh} args={[undefined, undefined, count]} frustumCulled={false}>
      <boxGeometry args={[1, 1, 1]} />
      <meshLambertMaterial />
      <instancedBufferAttribute attach="instanceColor" args={[colors, 3]} />
    </instancedMesh>
  );
}
