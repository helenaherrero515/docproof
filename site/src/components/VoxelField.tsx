import { useEffect, useMemo, useRef, useState } from 'react';
import { Canvas, useFrame, useThree } from '@react-three/fiber';
import { PerformanceMonitor } from '@react-three/drei';
import * as THREE from 'three';
import { bayer, colorIndex, densityAt, hueAt, noise2, PALETTE, ridgeAt, sizeStep } from '../lib/field';
import { prefersReducedMotion, type HeroStore } from '../lib/motion';

interface Props {
  store: HeroStore;
  /** Where the terrain band starts, as a share of the canvas height. */
  getTop: () => number;
}

/**
 * The hero's pixel terrain as one instanced mesh of voxels.
 * Cursor: the camera leans toward the pointer, and voxels under it are repaired (orange to blue)
 * and lifted toward the viewer, then drift back. Scroll: the repair sweeps the whole field and it tilts back.
 */
export default function VoxelField({ store, getTop }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(true);
  const [dpr, setDpr] = useState(() => Math.min(2, window.devicePixelRatio || 1));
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
        frameloop={reduce ? 'demand' : visible ? 'always' : 'never'}
        camera={{ fov: 18, position: [0, 0, 300], near: 1, far: 5000 }}
        gl={{ antialias: true, alpha: true, powerPreference: 'high-performance' }}
      >
        <PerformanceMonitor onDecline={() => setDpr(1)} />
        <ambientLight intensity={Math.PI * 0.72} />
        <directionalLight position={[0.25, 0.35, 1]} intensity={Math.PI * 0.3} />
        <directionalLight position={[-1, 1.3, 0.35]} intensity={Math.PI * 0.2} />
        <Field store={store} getTop={getTop} reduce={reduce} />
      </Canvas>
    </div>
  );
}

function Field({ store, getTop, reduce }: Props & { reduce: boolean }) {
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
  const heal = useMemo(() => new Float32Array(count), [count]);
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
  const st = useRef({ t: 0, cx: 0, cy: 0, dist: 300 });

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

  useFrame((_, delta) => {
    const m = mesh.current;
    if (!m) return;
    const s = st.current;
    const dt = Math.min(delta, 0.05);
    if (!reduce) s.t += dt * 0.06;
    const p = store.pointer;

    // Camera: lean toward the pointer, tilt back as the hero scrolls away.
    const k = Math.min(1, dt * 3);
    s.cx += ((p.on ? p.x : 0) - s.cx) * k;
    s.cy += ((p.on ? p.y : 0) - s.cy) * k;
    const yaw = s.cx * 0.14;
    const pitch = s.cy * 0.08 - store.scroll * 0.32;
    camera.position.set(
      Math.sin(yaw) * Math.cos(pitch) * s.dist,
      Math.sin(pitch) * s.dist,
      Math.cos(yaw) * Math.cos(pitch) * s.dist,
    );
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld();

    // Repair under the pointer; repaired voxels drift back over about four seconds.
    const decay = dt * 0.22;
    for (let i = 0; i < count; i++) if (heal[i] > 0) heal[i] = Math.max(0, heal[i] - decay);
    if (p.on && !reduce) {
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
            if (v > heal[idx]) heal[idx] = v;
          }
        }
      }
    }

    // Write every voxel: scale from the halftone size, depth from density, colour from hue.
    const arr = m.instanceMatrix.array as Float32Array;
    const span = 1 - top;
    // Eased so the first screenful of scroll repairs only part of the field.
    const sweep = store.scroll * store.scroll * 0.95;
    const intro = store.intro;
    let idx = 0;
    for (let i = 0; i < cols; i++) {
      const u = (i + 0.5) / cols;
      const X = (i + 0.5) / rows;
      const ridge = ridgeAt(u, s.t, n);
      const g0 = Math.min(1, Math.max(0, intro * 1.6 - u * 0.6));
      const grow = g0 * g0 * (3 - 2 * g0);
      for (let j = topRow; j < rows; j++, idx++) {
        const o = idx * 16;
        const Y = (j + 0.5) / rows;
        const yt = (Y - top) / span;
        const b = bayer(i, j);
        const d = densityAt(u, X, Y, yt, ridge, s.t, n, n2);
        const size0 = d > 0 ? sizeStep(d + b * 0.22) : 0;
        const sz = size0 * grow;
        if (sz <= 0) {
          arr.fill(0, o, o + 16);
          continue;
        }
        const h = heal[idx];
        const depth = 0.6 + Math.min(1.4, d) * 1.4;
        const w = sz * 0.87; // a gap between voxels, so their sides show when the camera leans
        arr[o] = w; arr[o + 1] = 0; arr[o + 2] = 0; arr[o + 3] = 0;
        arr[o + 4] = 0; arr[o + 5] = w; arr[o + 6] = 0; arr[o + 7] = 0;
        arr[o + 8] = 0; arr[o + 9] = 0; arr[o + 10] = depth; arr[o + 11] = 0;
        arr[o + 12] = i + 0.5 - cols / 2;
        arr[o + 13] = rows / 2 - (j + 0.5);
        arr[o + 14] = depth / 2 + h * 3.2;
        arr[o + 15] = 1;
        const c = palette[colorIndex(hueAt(u, X, Y, b, n2) + sweep + h * 1.4, size0)];
        colors[idx * 3] = c.r;
        colors[idx * 3 + 1] = c.g;
        colors[idx * 3 + 2] = c.b;
      }
    }
    m.instanceMatrix.needsUpdate = true;
    if (m.instanceColor) m.instanceColor.needsUpdate = true;
  });

  return (
    <instancedMesh key={count} ref={mesh} args={[undefined, undefined, count]} frustumCulled={false}>
      <boxGeometry args={[1, 1, 1]} />
      <meshLambertMaterial />
      <instancedBufferAttribute attach="instanceColor" args={[colors, 3]} />
    </instancedMesh>
  );
}
