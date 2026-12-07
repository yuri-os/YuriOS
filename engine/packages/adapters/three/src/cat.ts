/**
 * Procedural apartment cat actor (SPEC §6.1, §27, §40.7).
 *
 * Ported faithfully from YuriOS's sanctuary `Cat.js` into typed Three.js so the
 * apartment cat survives the sanctuary retirement with zero external meshes:
 * procedural geometry, canvas-painted fur coat, spine/forequarter/legs/7-segment
 * tail rig, weighted perch selection (preferring window perches in rain), floor
 * walking, parabolic jump arcs, grooming, stretching, blinking, and ear flicks.
 */
import type { SceneUnit, Vec3 } from '@yuri3d/schema';
import * as THREE from 'three';

export type CatPoseName = 'stand' | 'leap' | 'sit' | 'loaf' | 'sleep' | 'groom' | 'stretch';

export interface CatPerch {
  name: string;
  /** World-space settle coordinates `[x, y, z]`. */
  pos: Vec3;
  /** Floor approach point `[x, z]` clear of furniture before jumping up. */
  approach: [number, number];
  /** Resting yaw heading in radians. */
  heading: number;
  poses: readonly CatPoseName[];
  weight: number;
  /** Multiplier applied to weight during rain weather. */
  wet: number;
}

export interface ProceduralCatOptions {
  perches: readonly CatPerch[];
  /** Floor elevation Y in world metres. */
  floorY: number;
  /** Window world target the cat watches when raining. */
  windowTarget?: Vec3;
  /** Open mid-room floor waypoint `[x, z]` used when walking around obstacles. */
  lanePoint?: [number, number];
  /** Optional circular floor obstacles `[x, z, radius]`. */
  obstacles?: readonly [number, number, number][];
  /** Optional camera reference for occasional eye contact. */
  camera?: THREE.Object3D | null;
  /** Disable shadow casting on low/mobile quality presets. */
  lowQuality?: boolean;
  /** Optional deterministic RNG `[0, 1)` for testing. */
  rng?: () => number;
}

interface PoseParams {
  y: number;
  pitch: number;
  bend: number;
  front: number;
  rear: number;
  flen: number;
  rlen: number;
  tail: number;
  curl: number;
  sway: number;
  eye: number;
  breath: number;
}

const POSES: Record<CatPoseName, PoseParams> = {
  stand:   { y: 0.200, pitch:  0,    bend: 0,    front:  0,    rear: 0,    flen: 1,    rlen: 1,    tail:  0.75, curl: 0.05, sway: 0.10, eye: 1,    breath: 0.9 },
  leap:    { y: 0.215, pitch:  0.10, bend: 0,    front: -0.75, rear: 0.85, flen: 1,    rlen: 1,    tail:  0.95, curl: 0.02, sway: 0.05, eye: 1,    breath: 1.3 },
  sit:     { y: 0.140, pitch:  0.75, bend: 0,    front:  0,    rear: 1.25, flen: 1,    rlen: 0.55, tail: -0.38, curl: 0.26, sway: 0.09, eye: 1,    breath: 0.8 },
  loaf:    { y: 0.078, pitch:  0,    bend: 0.20, front: -1.55, rear: 1.25, flen: 0.5,  rlen: 0.36, tail: -0.48, curl: 0.24, sway: 0.05, eye: 0.72, breath: 0.55 },
  sleep:   { y: 0.070, pitch:  0,    bend: 0.62, front: -1.62, rear: 1.25, flen: 0.42, rlen: 0.30, tail: -0.52, curl: 0.26, sway: 0.02, eye: 0.05, breath: 0.35 },
  groom:   { y: 0.140, pitch:  0.75, bend: 0,    front:  0,    rear: 1.25, flen: 1,    rlen: 0.55, tail: -0.38, curl: 0.26, sway: 0.12, eye: 0.55, breath: 1.0 },
  stretch: { y: 0.145, pitch: -0.30, bend: 0,    front: -1.05, rear: 0.55, flen: 1,    rlen: 1,    tail:  1.10, curl: 0.02, sway: 0.06, eye: 0.85, breath: 1.4 },
};

const HOLD: Record<CatPoseName, [number, number]> = {
  sleep: [28, 70],
  loaf: [18, 40],
  sit: [10, 24],
  groom: [5, 11],
  stretch: [1.1, 1.8],
  stand: [1.5, 4],
  leap: [0.5, 0.8],
};

type TravelStep =
  | { kind: 'walk'; to: [number, number] }
  | { kind: 'arc'; from?: Vec3; to: Vec3; dur: number; up: number; t?: number }
  | { kind: 'turn'; heading: number };

const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
const damp = (a: number, b: number, rate: number, dt: number) => lerp(a, b, 1 - Math.exp(-rate * dt));
const deltaAngle = (a: number, b: number) => Math.atan2(Math.sin(b - a), Math.cos(b - a));
const turnToward = (a: number, b: number, max: number) => a + Math.max(-max, Math.min(max, deltaAngle(a, b)));

function createFurTexture(): THREE.CanvasTexture | null {
  if (typeof document === 'undefined') return null;
  const canvas = document.createElement('canvas');
  canvas.width = 128;
  canvas.height = 128;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  ctx.fillStyle = '#332e3c';
  ctx.fillRect(0, 0, 128, 128);
  // Subtle midnight-charcoal tabby striping and soft fur grain.
  ctx.fillStyle = '#25212d';
  for (let y = 0; y < 128; y += 16) {
    ctx.fillRect(0, y, 128, 6);
  }
  ctx.fillStyle = 'rgba(138, 131, 148, 0.16)';
  for (let i = 0; i < 420; i++) {
    const x = (i * 37) % 128;
    const y = (i * 53) % 128;
    ctx.fillRect(x, y, 2, 4);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

/** Derives apartment perches from a `SceneUnit`'s semantic anchors (`window`, `seat`, `desk`, `bed`). */
export function perchesFromUnit(unit: SceneUnit): {
  perches: CatPerch[];
  floorY: number;
  windowTarget: Vec3;
  lanePoint: [number, number];
} {
  const floorY = unit.bounds.min[1];
  const centerX = (unit.bounds.min[0] + unit.bounds.max[0]) / 2;
  const centerZ = (unit.bounds.min[2] + unit.bounds.max[2]) / 2;
  const win = unit.anchors['window'] ?? [centerX, floorY, unit.bounds.max[2] - 0.8];
  const seat = unit.anchors['seat'] ?? [centerX, floorY, unit.bounds.max[2] - 3.6];
  const desk = unit.anchors['desk'] ?? [unit.bounds.max[0] - 1.2, floorY, centerZ];
  const bed = unit.anchors['bed'] ?? [unit.bounds.min[0] + 1.4, floorY, unit.bounds.min[2] + 3.8];

  const perches: CatPerch[] = [
    {
      name: 'window',
      pos: [win[0] - 0.35, floorY + 0.02, win[2]],
      approach: [win[0] - 0.35, win[2] - 0.7],
      heading: 0,
      poses: ['sleep', 'loaf', 'sit'],
      weight: 3,
      wet: 2.6,
    },
    {
      name: 'seat',
      pos: [seat[0] + 0.35, floorY + 0.44, seat[2] - 0.55],
      approach: [seat[0] + 0.35, seat[2] + 0.25],
      heading: Math.PI,
      poses: ['sleep', 'loaf', 'sit'],
      weight: 3,
      wet: 2.0,
    },
    {
      name: 'rug',
      pos: [centerX + 0.4, floorY + 0.015, Math.min(unit.bounds.max[2] - 2.2, seat[2] + 0.7)],
      approach: [centerX + 0.4, Math.min(unit.bounds.max[2] - 2.2, seat[2] + 0.7)],
      heading: 2.6,
      poses: ['sleep', 'loaf', 'groom', 'sit'],
      weight: 3,
      wet: 1.0,
    },
    {
      name: 'desk',
      pos: [desk[0] + 0.35, floorY + 0.76, desk[2]],
      approach: [desk[0] - 0.35, desk[2]],
      heading: -Math.PI / 2,
      poses: ['sit', 'loaf'],
      weight: 2,
      wet: 0.8,
    },
    {
      name: 'bed',
      pos: [bed[0] - 0.4, floorY + 0.52, bed[2]],
      approach: [bed[0] + 0.4, bed[2]],
      heading: Math.PI / 2,
      poses: ['sleep', 'loaf'],
      weight: 2,
      wet: 1.1,
    },
  ];

  return {
    perches,
    floorY,
    windowTarget: [win[0], floorY + 1.45, unit.bounds.max[2] + 0.2],
    lanePoint: [centerX, centerZ],
  };
}

export class ProceduralCat {
  readonly root = new THREE.Group();
  private readonly perches: readonly CatPerch[];
  private readonly floorY: number;
  private readonly windowTarget: THREE.Vector3;
  private readonly lanePoint: [number, number];
  private readonly obstacles: readonly [number, number, number][];
  private readonly rng: () => number;
  private camera: THREE.Object3D | null;
  private lowQuality: boolean;
  private rain = 0;

  private body!: THREE.Group;
  private torso!: THREE.Mesh;
  private fore!: THREE.Group;
  private head!: THREE.Group;
  private ears: THREE.Group[] = [];
  private eyes: THREE.Mesh[] = [];
  private legs: Array<{ group: THREE.Group; bone: THREE.Mesh; paw: THREE.Mesh; front: boolean; phase: number }> = [];
  private tailBase!: THREE.Group;
  private tail: THREE.Group[] = [];
  private readonly geometries: THREE.BufferGeometry[] = [];
  private readonly materials: THREE.Material[] = [];
  private furTexture: THREE.Texture | null = null;

  private t = 0;
  private walk = 0;
  private legPhase = 0;
  private blink = 1;
  private blinkAt: number;
  private earFlick = 0;
  private readonly lookScratch = new THREE.Vector3();
  private lookYaw = 0;
  private lookPitch = 0;
  private lookAtMode: 'ahead' | 'window' | 'camera' = 'ahead';
  private lookFor: number;

  private spot: CatPerch;
  private mode: 'idle' | 'travel' = 'idle';
  private path: TravelStep[] = [];
  private pose: PoseParams = { ...POSES.sleep };
  private poseName: CatPoseName = 'sleep';
  private target: PoseParams = { ...POSES.sleep };
  private hold: number;

  constructor(options: ProceduralCatOptions) {
    if (options.perches.length === 0) throw new Error('ProceduralCat requires at least one perch');
    this.perches = options.perches;
    this.floorY = options.floorY;
    this.windowTarget = new THREE.Vector3(...(options.windowTarget ?? [0, options.floorY + 1.45, 2.4]));
    this.lanePoint = options.lanePoint ?? [options.perches[0]!.approach[0], options.perches[0]!.approach[1]];
    this.obstacles = options.obstacles ?? [];
    this.camera = options.camera ?? null;
    this.lowQuality = options.lowQuality ?? false;
    this.rng = options.rng ?? Math.random;

    this.blinkAt = this.rand(2, 6);
    this.lookFor = this.rand(3, 7);
    this.root.name = 'apartment-cat';
    this.root.scale.setScalar(0.96);
    this.build();

    this.spot = this.perches[0]!;
    this.root.position.set(this.spot.pos[0], this.spot.pos[1], this.spot.pos[2]);
    this.root.rotation.y = this.spot.heading;
    this.hold = this.rand(10, 25);
  }

  get currentSpot(): CatPerch {
    return this.spot;
  }

  get currentMode(): 'idle' | 'travel' {
    return this.mode;
  }

  get currentPose(): CatPoseName {
    return this.poseName;
  }

  setRain(intensity: number): void {
    this.rain = Math.max(0, Math.min(1, intensity));
  }

  setCamera(camera: THREE.Object3D | null): void {
    this.camera = camera;
  }

  setLowQuality(low: boolean): void {
    if (this.lowQuality === low) return;
    this.lowQuality = low;
    this.root.traverse((obj) => {
      if ((obj as THREE.Mesh).isMesh) obj.castShadow = !low;
    });
  }

  /** Direct travel trigger (also handy for deterministic testing). */
  goToSpot(spot: CatPerch): void {
    const here = this.spot;
    const steps: TravelStep[] = [];
    if (here.pos[1] - this.floorY > 0.05) {
      steps.push({ kind: 'arc', to: [here.approach[0], this.floorY, here.approach[1]], dur: 0.5, up: 0.1 });
    }
    if (this.isBlocked(here.approach, spot.approach)) {
      steps.push({ kind: 'walk', to: this.lanePoint });
    }
    steps.push({ kind: 'walk', to: spot.approach });
    if (spot.pos[1] - this.floorY > 0.05) {
      const lift = spot.pos[1] - this.floorY;
      steps.push({ kind: 'arc', to: [...spot.pos] as Vec3, dur: 0.55, up: 0.2 + lift * 0.3 });
    } else {
      steps.push({ kind: 'walk', to: [spot.pos[0], spot.pos[2]] });
    }
    steps.push({ kind: 'turn', heading: spot.heading });
    this.path = steps;
    this.mode = 'travel';
    this.target = POSES.stand;
    this.poseName = 'stand';
    this.spot = spot;
  }

  update(dt: number): void {
    const clampedDt = Math.min(0.1, Math.max(0, dt));
    const t = (this.t += clampedDt);
    if (this.mode === 'travel') this.stepTravel(clampedDt);
    else this.stepIdle(clampedDt);
    if (this.mode !== 'travel') this.walk = damp(this.walk, 0, 8, clampedDt);
    this.stepAim(clampedDt);

    const p = this.pose;
    const q = this.target;
    p.y = damp(p.y, q.y, 3.2, clampedDt);
    p.pitch = damp(p.pitch, q.pitch, 3.2, clampedDt);
    p.bend = damp(p.bend, q.bend, 3.2, clampedDt);
    p.front = damp(p.front, q.front, 3.2, clampedDt);
    p.rear = damp(p.rear, q.rear, 3.2, clampedDt);
    p.flen = damp(p.flen, q.flen, 3.2, clampedDt);
    p.rlen = damp(p.rlen, q.rlen, 3.2, clampedDt);
    p.tail = damp(p.tail, q.tail, 3.2, clampedDt);
    p.curl = damp(p.curl, q.curl, 3.2, clampedDt);
    p.sway = damp(p.sway, q.sway, 3.2, clampedDt);
    p.eye = damp(p.eye, q.eye, 3.2, clampedDt);
    p.breath = damp(p.breath, q.breath, 3.2, clampedDt);

    const asleep = this.poseName === 'sleep';
    const bob = this.walk * Math.sin(this.legPhase * 2) * 0.008;
    this.body.position.y = p.y + bob;
    this.body.rotation.x = -p.pitch;
    this.fore.rotation.y = p.bend;
    this.body.rotation.z = this.walk * Math.sin(this.legPhase) * 0.03;

    const br = 1 + Math.sin(t * (0.9 + p.breath * 1.6)) * (0.006 + 0.012 * (1 - p.breath));
    this.torso.scale.set(0.062 * br, 0.072 * br, 0.135);

    for (const leg of this.legs) {
      const swing = this.walk * Math.sin(this.legPhase + leg.phase) * 0.5;
      leg.group.rotation.x = (leg.front ? p.front : p.rear) + p.pitch + swing;
      const len = leg.front ? p.flen : p.rlen;
      leg.bone.scale.y = len;
      leg.bone.position.y = -0.075 * len;
      leg.paw.position.y = -0.15 * len - 0.006;
    }

    let headYaw = this.lookYaw;
    let headPitch = this.lookPitch;
    if (this.poseName === 'groom') {
      const g = Math.sin(t * 3.4);
      headYaw = 0.55 * Math.sign(g);
      headPitch = 0.55 + 0.35 * Math.abs(g);
    } else if (asleep) {
      headYaw = 0.55;
      headPitch = 0.55;
    }
    this.head.rotation.y = damp(this.head.rotation.y, headYaw, 4, clampedDt);
    this.head.rotation.x = damp(this.head.rotation.x, headPitch + p.pitch, 4, clampedDt);

    this.earFlick = Math.max(0, this.earFlick - clampedDt * 3);
    if (this.rng() < (asleep ? 0.15 : 0.6) * clampedDt) this.earFlick = 1;
    this.ears.forEach((ear, i) => {
      const s = i === 0 ? -1 : 1;
      const flat = (1 - p.eye) * 0.5;
      ear.rotation.z = damp(ear.rotation.z, -0.30 * s - flat * s, 8, clampedDt);
      ear.rotation.x = damp(ear.rotation.x, flat * 0.6 + this.earFlick * 0.5 * (i ? 1 : 0.4), 9, clampedDt);
    });

    this.blinkAt -= clampedDt;
    if (this.blinkAt <= 0) {
      this.blink = 0;
      this.blinkAt = this.rand(2.5, 8);
    }
    this.blink = damp(this.blink, 1, 7, clampedDt);
    const open = Math.min(p.eye, 0.1 + 0.9 * this.blink);
    for (const eye of this.eyes) eye.scale.y = 0.009 * Math.max(0.05, open);

    this.tailBase.rotation.x = -Math.PI / 2 + p.tail + p.pitch;
    const swayAmp = p.sway + this.walk * 0.06 + this.earFlick * 0.08;
    this.tail.forEach((seg, i) => {
      seg.rotation.z = p.curl + swayAmp * Math.sin(t * 1.7 - i * 0.55) * (i / this.tail.length);
      seg.rotation.x = 0.06;
    });
  }

  dispose(): void {
    this.root.removeFromParent();
    for (const geo of this.geometries) geo.dispose();
    for (const mat of this.materials) mat.dispose();
    this.furTexture?.dispose();
    this.furTexture = null;
  }

  private rand(a: number, b: number): number {
    return a + this.rng() * (b - a);
  }

  private pick<T>(items: readonly T[]): T {
    return items[Math.floor(this.rng() * items.length)] ?? items[0]!;
  }

  private build(): void {
    this.furTexture = createFurTexture();
    const fur = new THREE.MeshStandardMaterial({
      ...(this.furTexture ? { map: this.furTexture } : { color: 0x332e3c }),
      roughness: 0.95,
      metalness: 0,
    });
    const pale = new THREE.MeshStandardMaterial({ color: 0x9a93a6, roughness: 0.95 });
    const sock = new THREE.MeshStandardMaterial({ color: 0x8a8394, roughness: 0.95 });
    const pink = new THREE.MeshStandardMaterial({ color: 0x9a5f6d, roughness: 0.8 });
    const dark = new THREE.MeshBasicMaterial({ color: 0x08070c });
    const eyeMat = new THREE.MeshBasicMaterial({ color: 0xffb86c, toneMapped: false });
    this.materials.push(fur, pale, sock, pink, dark, eyeMat);

    const sphereGeo = new THREE.SphereGeometry(1, 12, 10);
    const neckGeo = new THREE.CylinderGeometry(0.032, 0.042, 0.06, 10);
    const earOuterGeo = new THREE.ConeGeometry(0.024, 0.050, 4);
    const earInnerGeo = new THREE.ConeGeometry(0.013, 0.030, 4);
    const legGeo = new THREE.CylinderGeometry(0.023, 0.012, 0.15, 8);
    this.geometries.push(sphereGeo, neckGeo, earOuterGeo, earInnerGeo, legGeo);

    const ball = (mat: THREE.Material, sx: number, sy: number, sz: number, x: number, y: number, z: number, parent: THREE.Object3D, shadow = true) => {
      const m = new THREE.Mesh(sphereGeo, mat);
      m.scale.set(sx, sy, sz);
      m.position.set(x, y, z);
      m.castShadow = shadow && !this.lowQuality;
      parent.add(m);
      return m;
    };

    const body = new THREE.Group();
    body.position.y = POSES.sleep.y;
    this.root.add(body);
    this.body = body;

    this.torso = ball(fur, 0.062, 0.072, 0.135, 0, 0, 0, body);
    ball(fur, 0.062, 0.070, 0.078, 0, 0.008, -0.085, body);

    const fore = new THREE.Group();
    fore.position.set(0, 0, 0.060);
    body.add(fore);
    this.fore = fore;
    ball(fur, 0.056, 0.064, 0.070, 0, 0.004, 0.025, fore);
    ball(pale, 0.038, 0.040, 0.050, 0, -0.046, 0.012, fore, false);
    const neck = new THREE.Mesh(neckGeo, fur);
    neck.position.set(0, 0.030, 0.065);
    neck.rotation.x = 0.75;
    fore.add(neck);

    const head = new THREE.Group();
    head.position.set(0, 0.055, 0.105);
    fore.add(head);
    this.head = head;
    ball(fur, 0.048, 0.048, 0.050, 0, 0, 0, head);
    ball(fur, 0.029, 0.023, 0.026, 0, -0.022, 0.034, head, false);
    ball(pale, 0.018, 0.014, 0.016, 0, -0.030, 0.030, head, false);
    ball(pink, 0.006, 0.0045, 0.0045, 0, -0.020, 0.057, head, false);

    for (const s of [-1, 1]) {
      const ear = new THREE.Group();
      ear.position.set(0.030 * s, 0.038, 0.002);
      ear.rotation.z = -0.30 * s;
      head.add(ear);
      const outer = new THREE.Mesh(earOuterGeo, fur);
      outer.scale.z = 0.5;
      outer.rotation.y = Math.PI / 4;
      outer.castShadow = !this.lowQuality;
      ear.add(outer);
      const inner = new THREE.Mesh(earInnerGeo, pink);
      inner.scale.z = 0.35;
      inner.rotation.y = Math.PI / 4;
      inner.position.z = 0.006;
      ear.add(inner);
      this.ears.push(ear);
    }

    for (const s of [-1, 1]) {
      const eye = ball(eyeMat, 0.0085, 0.009, 0.0085, 0.019 * s, 0.006, 0.040, head, false);
      ball(dark, 0.0056, 0.0064, 0.005, 0.019 * s, 0.006, 0.0455, head, false);
      this.eyes.push(eye);
    }

    for (const [x, z, front] of [[0.036, 0.025, 1], [-0.036, 0.025, 1], [0.042, -0.085, 0], [-0.042, -0.085, 0]] as const) {
      const leg = new THREE.Group();
      leg.position.set(x, -0.03, z);
      (front ? fore : body).add(leg);
      const bone = new THREE.Mesh(legGeo, fur);
      bone.position.y = -0.075;
      bone.castShadow = !this.lowQuality;
      leg.add(bone);
      const paw = ball(sock, 0.015, 0.012, 0.021, 0, -0.156, 0.005, leg, false);
      this.legs.push({
        group: leg,
        bone,
        paw,
        front: Boolean(front),
        phase: (x > 0) === Boolean(front) ? 0 : Math.PI,
      });
    }

    let parent = new THREE.Group();
    parent.position.set(0, 0.030, -0.145);
    body.add(parent);
    this.tailBase = parent;
    for (let i = 0; i < 7; i++) {
      const seg = new THREE.Group();
      if (i > 0) seg.position.y = 0.030;
      parent.add(seg);
      const r0 = 0.015 - i * 0.0013;
      const segGeo = new THREE.CylinderGeometry(r0 - 0.0013, r0, 0.032, 6);
      this.geometries.push(segGeo);
      const m = new THREE.Mesh(segGeo, fur);
      m.position.y = 0.016;
      m.castShadow = !this.lowQuality;
      seg.add(m);
      this.tail.push(seg);
      parent = seg;
    }
    ball(sock, 0.011, 0.018, 0.011, 0, 0.028, 0, parent, false);
  }

  private setPose(name: CatPoseName): void {
    this.poseName = name;
    this.target = POSES[name];
    const [lo, hi] = HOLD[name];
    this.hold = this.rand(lo, hi);
  }

  private pickPose(): CatPoseName {
    const options = this.spot.poses.filter((p) => p !== this.poseName);
    return this.pick(options.length ? options : this.spot.poses);
  }

  private pickSpot(): CatPerch {
    if (this.perches.length === 1) return this.perches[0]!;
    const wet = Math.max(0, (this.rain - 0.35) / 0.65);
    let total = 0;
    const weights = this.perches.map((s) => {
      const w = s === this.spot ? 0 : s.weight * lerp(1, s.wet, wet);
      total += w;
      return w;
    });
    let r = this.rng() * total;
    for (let i = 0; i < this.perches.length; i++) {
      if ((r -= weights[i]!) <= 0) return this.perches[i]!;
    }
    return this.perches[0]!;
  }

  private stepIdle(dt: number): void {
    this.hold -= dt;
    if (this.hold > 0) return;
    if (this.poseName === 'sleep' || this.poseName === 'loaf') {
      this.setPose('stretch');
      return;
    }
    if (this.perches.length > 1 && this.rng() < 0.45) this.goToSpot(this.pickSpot());
    else this.setPose(this.pickPose());
  }

  private isBlocked(a: [number, number], b: [number, number]): boolean {
    const dx = b[0] - a[0];
    const dz = b[1] - a[1];
    const len2 = dx * dx + dz * dz || 1e-6;
    for (const [ox, oz, r] of this.obstacles) {
      let t = ((ox - a[0]) * dx + (oz - a[1]) * dz) / len2;
      t = Math.max(0, Math.min(1, t));
      const px = a[0] + dx * t - ox;
      const pz = a[1] + dz * t - oz;
      if (px * px + pz * pz < r * r) return true;
    }
    return false;
  }

  private stepTravel(dt: number): void {
    const step = this.path[0];
    if (!step) {
      this.mode = 'idle';
      this.setPose(this.pick(this.spot.poses));
      return;
    }
    const p = this.root.position;
    if (step.kind === 'walk') {
      const dx = step.to[0] - p.x;
      const dz = step.to[1] - p.z;
      const dist = Math.hypot(dx, dz);
      if (dist < 0.04) {
        this.path.shift();
        return;
      }
      const want = Math.atan2(dx, dz);
      this.root.rotation.y = turnToward(this.root.rotation.y, want, 3.4 * dt);
      if (Math.abs(deltaAngle(this.root.rotation.y, want)) < 0.5) {
        const s = Math.min(0.44 * dt, dist);
        p.x += Math.sin(this.root.rotation.y) * s;
        p.z += Math.cos(this.root.rotation.y) * s;
        this.legPhase += dt * 9.5;
        this.walk = damp(this.walk, 1, 9, dt);
      } else {
        this.walk = damp(this.walk, 0, 9, dt);
      }
      this.target = POSES.stand;
      return;
    }

    if (step.kind === 'arc') {
      if (!step.from) step.from = [p.x, p.y, p.z];
      step.t = (step.t ?? 0) + dt / step.dur;
      const k = Math.min(1, step.t);
      p.x = lerp(step.from[0], step.to[0], k);
      p.y = lerp(step.from[1], step.to[1], k) + Math.sin(k * Math.PI) * step.up;
      p.z = lerp(step.from[2], step.to[2], k);
      const dx = step.to[0] - step.from[0];
      const dz = step.to[2] - step.from[2];
      if (Math.hypot(dx, dz) > 0.02) {
        this.root.rotation.y = turnToward(this.root.rotation.y, Math.atan2(dx, dz), 6 * dt);
      }
      this.target = POSES.leap;
      this.walk = damp(this.walk, 0, 12, dt);
      if (k >= 1) this.path.shift();
      return;
    }

    this.root.rotation.y = turnToward(this.root.rotation.y, step.heading, 3.0 * dt);
    this.target = POSES.stand;
    this.walk = damp(this.walk, 0, 8, dt);
    if (Math.abs(deltaAngle(this.root.rotation.y, step.heading)) < 0.05) {
      this.root.rotation.y = step.heading;
      this.path.shift();
    }
  }

  private stepAim(dt: number): void {
    this.lookFor -= dt;
    if (this.lookFor <= 0) {
      const r = this.rng();
      const wet = 0.2 + 0.35 * this.rain;
      this.lookAtMode = r < wet ? 'window' : r < wet + 0.22 ? 'camera' : 'ahead';
      this.lookFor = this.lookAtMode === 'ahead' ? this.rand(4, 9) : this.rand(2.5, 6);
    }
    let yaw = 0;
    let pitch = 0;
    const at = this.lookAtMode === 'camera' ? this.camera?.position
      : this.lookAtMode === 'window' ? this.windowTarget : null;
    if (at && this.pose.eye > 0.4) {
      this.head.getWorldPosition(this.lookScratch);
      const dx = at.x - this.lookScratch.x;
      const dy = at.y - this.lookScratch.y;
      const dz = at.z - this.lookScratch.z;
      yaw = deltaAngle(this.root.rotation.y + this.fore.rotation.y, Math.atan2(dx, dz));
      pitch = -Math.atan2(dy, Math.hypot(dx, dz));
      if (Math.abs(yaw) > 1.15) {
        yaw = 0;
        pitch = 0;
      }
      pitch = Math.max(-0.45, Math.min(0.45, pitch));
    }
    this.lookYaw = damp(this.lookYaw, yaw, 2.6, dt);
    this.lookPitch = damp(this.lookPitch, pitch, 2.6, dt);
  }
}
