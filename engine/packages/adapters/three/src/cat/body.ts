/**
 * The cat's body in Three.js (SPEC §6.1, §27, §40.7): one skinned coat over a 45-bone skeleton,
 * with eyes, lids, ears, nose and whiskers riding the head bone.
 *
 * `apply` poses it: forward kinematics for the spine, neck, head and tail, then analytic IK that
 * puts each paw where the pose or the gait asks while the knee points forward and the elbow back.
 */
import * as THREE from 'three';
import { boneSpecs, FACE, LEG_CHAIN, LEGS, SPINE, TAIL_BONES, type LegId } from './anatomy.ts';
import type { BodyPose } from './pose.ts';
import type { CatSurface } from './skin.ts';

/** What the motion layer adds on top of a pose each frame. */
export interface BodyMotion {
  /** World-space paw positions from the gait, and how much they override the pose's. */
  gaitPaws: Record<LegId, THREE.Vector3> | null;
  gaitWeight: number;
  /** Extra head turn toward whatever the cat is looking at, radians. */
  lookYaw: number;
  lookPitch: number;
  /** Where the eyes point within the head, radians. */
  eyeYaw: number;
  eyePitch: number;
  /** 0 a slit, 1 round. */
  pupil: number;
  /** Multiplies the pose's eyelid opening: 0 during a blink. */
  blink: number;
  /** Seconds, for the tail's sway and the breathing. */
  time: number;
  breathRate: number;
  breathDepth: number;
  /** Extra per-ear swivel, radians, for twitches and listening. */
  earLeft: number;
  earRight: number;
  /** Lateral sway and vertical bob from the gait, metres and radians. */
  bob: number;
  sway: number;
  /** Shoulder-blade swing per front leg from the gait. */
  scapL: number;
  scapR: number;
  /** A licking nod, radians. */
  lick: number;
  /** Tail flick on top of the sway, radians. */
  tailFlick: number;
}

export function restMotion(): BodyMotion {
  return {
    gaitPaws: null, gaitWeight: 0, lookYaw: 0, lookPitch: 0, eyeYaw: 0, eyePitch: 0, pupil: 0.5, blink: 1,
    time: 0, breathRate: 0.45, breathDepth: 0.02, earLeft: 0, earRight: 0, bob: 0, sway: 0, scapL: 0, scapR: 0,
    lick: 0, tailFlick: 0,
  };
}

const _v1 = new THREE.Vector3();
const _v2 = new THREE.Vector3();
const _v3 = new THREE.Vector3();
const _q1 = new THREE.Quaternion();
const _s = new THREE.Vector3();
const _m = new THREE.Matrix4();
/** Scratch for the leg solver, kept apart from the vectors `aim` uses. */
const _leg = {
  target: new THREE.Vector3(), inBody: new THREE.Vector3(), local: new THREE.Vector3(), dirA: new THREE.Vector3(),
  dirB: new THREE.Vector3(), ankle: new THREE.Vector3(), hip: new THREE.Vector3(), dir: new THREE.Vector3(),
  pole: new THREE.Vector3(), knee: new THREE.Vector3(), reached: new THREE.Vector3(),
};
const PUPIL_RINGS = 4;
const PUPIL_SEGMENTS = 20;

function srgb(hex: number): THREE.Color {
  return new THREE.Color().setHex(hex, THREE.SRGBColorSpace);
}

/** A canvas-painted iris: amber with a dark limbal ring and fibres. Null off the page. */
function irisTexture(): THREE.CanvasTexture | null {
  if (typeof document === 'undefined') return null;
  const size = 128;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  const c = size / 2;
  const g = ctx.createRadialGradient(c, c, 0, c, c, c);
  g.addColorStop(0, '#f6cf63');
  g.addColorStop(0.45, '#e6a73a');
  g.addColorStop(0.78, '#b8741e');
  g.addColorStop(0.9, '#5a3510');
  g.addColorStop(1, '#2a1a0c');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  // Radial fibres.
  for (let i = 0; i < 140; i++) {
    const a = (i / 140) * Math.PI * 2 + Math.sin(i * 12.9898) * 0.05;
    const r0 = c * (0.15 + 0.1 * ((i * 7) % 5) / 5);
    const r1 = c * (0.62 + 0.2 * ((i * 13) % 7) / 7);
    ctx.strokeStyle = i % 3 === 0 ? 'rgba(255, 236, 160, 0.22)' : 'rgba(120, 70, 20, 0.22)';
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(c + Math.cos(a) * r0, c + Math.sin(a) * r0);
    ctx.lineTo(c + Math.cos(a) * r1, c + Math.sin(a) * r1);
    ctx.stroke();
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

/** A sphere whose UVs look straight down its +Z axis, so a flat iris painting lands undistorted. */
function eyeballGeometry(r: number): THREE.BufferGeometry {
  const geo = new THREE.SphereGeometry(r, 24, 16);
  const pos = geo.getAttribute('position') as THREE.BufferAttribute;
  const uv = geo.getAttribute('uv') as THREE.BufferAttribute;
  for (let i = 0; i < pos.count; i++) uv.setXY(i, pos.getX(i) / r * 0.5 + 0.5, pos.getY(i) / r * 0.5 + 0.5);
  return geo;
}

/** An eyelid: half a sphere, fur on the outside and darker toward its edge. */
function lidGeometry(r: number, upper: boolean, fur: THREE.Color, rim: THREE.Color): THREE.BufferGeometry {
  const geo = new THREE.SphereGeometry(r, 24, 10, 0, Math.PI * 2, upper ? 0 : Math.PI / 2, Math.PI / 2);
  const pos = geo.getAttribute('position') as THREE.BufferAttribute;
  const colors = new Float32Array(pos.count * 3);
  const c = new THREE.Color();
  for (let i = 0; i < pos.count; i++) {
    const edge = Math.abs(pos.getY(i)) / r;
    c.copy(rim).lerp(fur, Math.min(1, Math.max(0, (edge - 0.2) / 0.25)));
    colors.set([c.r, c.g, c.b], i * 3);
  }
  geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  return geo;
}

/** A cupped, triangular ear: the inner face pink and pale, the back furred, the tip dark. */
function earGeometry(inner: boolean, colors: { fur: THREE.Color; dark: THREE.Color; pink: THREE.Color; pale: THREE.Color }): THREE.BufferGeometry {
  const W = 0.050 * FACE.headScale;
  const H = 0.046 * FACE.headScale;
  const CUP = 0.010 * FACE.headScale;
  const T = 0.0018;
  const nu = 10;
  const nv = 10;
  const positions: number[] = [];
  const cols: number[] = [];
  const c = new THREE.Color();
  for (let j = 0; j <= nv; j++) {
    const v = j / nv;
    for (let i = 0; i <= nu; i++) {
      const u = (i / nu) * 2 - 1;
      const hw = (W / 2) * Math.pow(1 - v, 0.8) * (1 + 0.18 * Math.sin(Math.PI * v));
      const x = u * hw;
      const y = v * H;
      const cup = CUP * (1 - u * u) * Math.pow(1 - v, 0.6);
      const z = inner ? -cup : -cup - T - 0.003 * (1 - u * u) * (1 - v);
      positions.push(x, y, z);
      if (inner) {
        const centre = (1 - Math.abs(u)) * (1 - v);
        // Fur at the rims, pink skin deep in the cup, pale tufts low down.
        c.copy(colors.fur).lerp(colors.pink, Math.min(1, Math.max(0, centre * 2.2 - 0.35)) * 0.85);
        c.lerp(colors.pale, Math.max(0, 0.55 - v * 1.6) * (1 - Math.abs(u) * 0.6) * 0.8);
      } else {
        c.copy(colors.fur);
      }
      c.lerp(colors.dark, Math.max(0, (v - 0.72) / 0.28));
      cols.push(c.r, c.g, c.b);
    }
  }
  const index: number[] = [];
  for (let j = 0; j < nv; j++) {
    for (let i = 0; i < nu; i++) {
      const a = j * (nu + 1) + i;
      const b = a + 1;
      const d = a + nu + 1;
      const e = d + 1;
      if (inner) index.push(a, b, e, a, e, d);
      else index.push(a, e, b, a, d, e);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(cols, 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return geo;
}

/** The nose leather: a small rounded triangle, point down. */
function noseGeometry(): THREE.BufferGeometry {
  const geo = new THREE.SphereGeometry(1, 14, 10);
  const pos = geo.getAttribute('position') as THREE.BufferAttribute;
  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i), y = pos.getY(i), z = pos.getZ(i);
    const narrow = 1 + Math.min(0, y) * 0.62;
    pos.setXYZ(i, x * 0.0064 * narrow, y * 0.0043, z * 0.0040);
  }
  geo.computeVertexNormals();
  return geo;
}

/** Whiskers and brow whiskers for one side, as line segments in head-bone space. */
/**
 * Whiskers as thin tapered tubes, lit like the coat: lines are drawn a full pixel wide and unlit, so
 * they glowed white in a dark room and looked as heavy across the room as up close.
 */
function whiskerGeometry(side: 1 | -1, origin: THREE.Vector3, brow: THREE.Vector3): { muzzle: THREE.BufferGeometry; brow: THREE.BufferGeometry } {
  const build = (strands: { start: THREE.Vector3; dir: THREE.Vector3; length: number; droop: number; radius: number }[]) => {
    const positions: number[] = [];
    const normals: number[] = [];
    const index: number[] = [];
    const SEG = 6;
    const SIDES = 3;
    const t = new THREE.Vector3(), n = new THREE.Vector3(), b = new THREE.Vector3(), p = new THREE.Vector3(), q = new THREE.Vector3(), d = new THREE.Vector3();
    for (const s of strands) {
      const base = positions.length / 3;
      const at = (k: number, out: THREE.Vector3) => {
        const u = k / SEG;
        return out.copy(s.start).addScaledVector(s.dir, s.length * u).setY(s.start.y + s.dir.y * s.length * u - s.droop * u * u);
      };
      for (let k = 0; k <= SEG; k++) {
        at(k, p);
        at(Math.min(SEG, k + 1), q);
        if (k === SEG) at(k - 1, d).sub(p).negate();
        else d.copy(q).sub(p);
        t.copy(d).normalize();
        n.set(0, 1, 0).cross(t);
        if (n.lengthSq() < 1e-8) n.set(1, 0, 0);
        n.normalize();
        b.copy(t).cross(n);
        const r = s.radius * (1 - 0.88 * (k / SEG));
        for (let j = 0; j < SIDES; j++) {
          const a = (j / SIDES) * Math.PI * 2;
          const nx = n.x * Math.cos(a) + b.x * Math.sin(a), ny = n.y * Math.cos(a) + b.y * Math.sin(a), nz = n.z * Math.cos(a) + b.z * Math.sin(a);
          positions.push(p.x + nx * r, p.y + ny * r, p.z + nz * r);
          normals.push(nx, ny, nz);
        }
      }
      for (let k = 0; k < SEG; k++) {
        for (let j = 0; j < SIDES; j++) {
          const a = base + k * SIDES + j, c = base + k * SIDES + ((j + 1) % SIDES);
          index.push(a, c, a + SIDES, c, c + SIDES, a + SIDES);
        }
      }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    g.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
    g.setIndex(index);
    return g;
  };
  const muzzle = [];
  for (let k = 0; k < 5; k++) {
    muzzle.push({
      start: origin.clone().add(new THREE.Vector3(side * 0.003, 0.0045 - k * 0.0022, -0.001 * k)),
      dir: new THREE.Vector3(side * 1, 0.12 - k * 0.07, 0.35 - k * 0.06).normalize(),
      length: 0.056 + (k === 1 || k === 2 ? 0.01 : 0),
      droop: 0.008 + k * 0.002,
      radius: 0.00032,
    });
  }
  const brows = [];
  for (let k = 0; k < 2; k++) {
    brows.push({
      start: brow.clone().add(new THREE.Vector3(side * k * 0.004, 0, -k * 0.002)),
      dir: new THREE.Vector3(side * 0.7, 0.5, -0.25).normalize(),
      length: 0.02 - k * 0.003,
      droop: -0.002,
      radius: 0.00024,
    });
  }
  return { muzzle: build(muzzle), brow: build(brows) };
}

interface LegRig {
  upper: THREE.Bone;
  lower: THREE.Bone;
  meta: THREE.Bone;
  toes: THREE.Bone;
  front: boolean;
  side: 1 | -1;
}

export class CatBody {
  readonly group = new THREE.Group();
  readonly bones = new Map<string, THREE.Bone>();
  readonly mesh: THREE.SkinnedMesh;
  private readonly restDir = new Map<THREE.Bone, THREE.Vector3>();
  private readonly restLen = new Map<THREE.Bone, number>();
  private readonly restPos = new Map<string, THREE.Vector3>();
  private readonly legs = {} as Record<LegId, LegRig>;
  private readonly geometries: THREE.BufferGeometry[] = [];
  private readonly materials: THREE.Material[] = [];
  private readonly textures: THREE.Texture[] = [];
  private readonly eyes: { pivot: THREE.Object3D; ball: THREE.Object3D; pupil: THREE.Mesh; upper: THREE.Object3D; lower: THREE.Object3D }[] = [];
  private readonly ears: { pivot: THREE.Object3D; side: 1 | -1 }[] = [];
  private pupilShape = -1;
  private readonly rootQ = new THREE.Quaternion();
  private readonly bodyQ = new THREE.Quaternion();
  private readonly shadowCasters: THREE.Mesh[] = [];
  private readonly bone: (name: string) => THREE.Bone;

  constructor(surface: CatSurface, lowQuality: boolean) {
    this.group.name = 'cat-body';
    this.bone = (name: string) => {
      const b = this.bones.get(name);
      if (!b) throw new Error(`cat: no bone ${name}`);
      return b;
    };
    const specs = boneSpecs();
    const ordered: THREE.Bone[] = [];
    for (const spec of specs) {
      const bone = new THREE.Bone();
      bone.name = `cat.${spec.name}`;
      const parentHead = spec.parent ? specs.find((s) => s.name === spec.parent)!.head : [0, 0, 0];
      bone.position.set(spec.head[0] - parentHead[0], spec.head[1] - parentHead[1], spec.head[2] - parentHead[2]);
      (spec.parent ? this.bone(spec.parent) : this.group).add(bone);
      this.bones.set(spec.name, bone);
      ordered.push(bone);
      const dir = new THREE.Vector3(spec.tail[0] - spec.head[0], spec.tail[1] - spec.head[1], spec.tail[2] - spec.head[2]);
      this.restLen.set(bone, dir.length());
      this.restDir.set(bone, dir.normalize());
      this.restPos.set(spec.name, new THREE.Vector3(...spec.head));
    }
    this.group.updateMatrixWorld(true);

    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(surface.positions, 3));
    geo.setAttribute('normal', new THREE.BufferAttribute(surface.normals, 3));
    geo.setAttribute('color', new THREE.BufferAttribute(surface.colors, 3));
    geo.setAttribute('skinIndex', new THREE.Uint16BufferAttribute(surface.skinIndex, 4));
    geo.setAttribute('skinWeight', new THREE.Float32BufferAttribute(surface.skinWeight, 4));
    geo.setIndex(new THREE.BufferAttribute(surface.indices, 1));
    // Generous bounds, since poses move the coat well away from the rest shape.
    geo.boundingSphere = new THREE.Sphere(new THREE.Vector3(0, 0.15, -0.08), 0.5);
    geo.boundingBox = new THREE.Box3(new THREE.Vector3(-0.4, -0.05, -0.55), new THREE.Vector3(0.4, 0.5, 0.45));
    this.geometries.push(geo);

    const coat = lowQuality
      ? new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.9, metalness: 0 })
      : new THREE.MeshPhysicalMaterial({
        vertexColors: true, roughness: 0.82, metalness: 0,
        sheen: 0.85, sheenRoughness: 0.55, sheenColor: srgb(0x9a929e),
      });
    coat.name = 'cat-coat';
    this.materials.push(coat);
    const mesh = new THREE.SkinnedMesh(geo, coat);
    mesh.name = 'cat-coat';
    mesh.castShadow = !lowQuality;
    mesh.receiveShadow = !lowQuality;
    this.shadowCasters.push(mesh);
    this.group.add(mesh);
    mesh.bind(new THREE.Skeleton(ordered));
    this.mesh = mesh;

    for (const leg of LEGS) {
      const chain = LEG_CHAIN[leg].map((n) => this.bone(n));
      const front = leg[0] === 'F';
      const offset = front ? 1 : 0;
      this.legs[leg] = {
        upper: chain[offset]!, lower: chain[offset + 1]!, meta: chain[offset + 2]!, toes: chain[offset + 3]!,
        front, side: leg[1] === 'L' ? 1 : -1,
      };
    }
    this.buildFace(lowQuality);
  }

  private buildFace(lowQuality: boolean): void {
    const head = this.bone('head');
    const headRest = new THREE.Vector3(...SPINE.head);
    const local = (p: readonly [number, number, number], side = 1) => new THREE.Vector3(p[0] * side, p[1], p[2]).sub(headRest);

    const fur = srgb(0x5a5560);
    const rim = srgb(0x1a171c);
    const iris = irisTexture();
    if (iris) this.textures.push(iris);
    const eyeMat = new THREE.MeshPhysicalMaterial({
      ...(iris ? { map: iris, emissiveMap: iris } : { color: 0xe0a030 }),
      emissive: 0xffffff, emissiveIntensity: 0.12,
      roughness: 0.25, metalness: 0, clearcoat: 1, clearcoatRoughness: 0.04,
    });
    const pupilMat = new THREE.MeshPhysicalMaterial({ color: 0x050405, roughness: 0.2, clearcoat: 1, clearcoatRoughness: 0.04, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 });
    const lidMat = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.85 });
    this.materials.push(eyeMat, pupilMat, lidMat);

    const r = FACE.eyeRadius;
    const ballGeo = eyeballGeometry(r);
    const upperGeo = lidGeometry(r * 1.13, true, fur, rim);
    const lowerGeo = lidGeometry(r * 1.12, false, fur, rim);
    this.geometries.push(ballGeo, upperGeo, lowerGeo);
    for (const side of [1, -1] as const) {
      const pivot = new THREE.Object3D();
      pivot.position.copy(local(FACE.eye, side));
      // Eyes look forward and a little out, their outer corners raised.
      pivot.rotation.set(-0.08, 0.15 * side, 0.18 * side, 'YXZ');
      head.add(pivot);
      const ball = new THREE.Mesh(ballGeo, eyeMat);
      pivot.add(ball);
      const pupilGeo = new THREE.BufferGeometry();
      pupilGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array((1 + PUPIL_RINGS * PUPIL_SEGMENTS) * 3), 3));
      pupilGeo.setAttribute('normal', new THREE.BufferAttribute(new Float32Array((1 + PUPIL_RINGS * PUPIL_SEGMENTS) * 3), 3));
      const index: number[] = [];
      const ringStart = (k: number) => 1 + k * PUPIL_SEGMENTS;
      for (let i = 0; i < PUPIL_SEGMENTS; i++) index.push(0, ringStart(0) + i, ringStart(0) + ((i + 1) % PUPIL_SEGMENTS));
      for (let k = 0; k < PUPIL_RINGS - 1; k++) {
        for (let i = 0; i < PUPIL_SEGMENTS; i++) {
          const a = ringStart(k) + i, b = ringStart(k) + ((i + 1) % PUPIL_SEGMENTS);
          const c = ringStart(k + 1) + i, d = ringStart(k + 1) + ((i + 1) % PUPIL_SEGMENTS);
          index.push(a, c, d, a, d, b);
        }
      }
      pupilGeo.setIndex(index);
      this.geometries.push(pupilGeo);
      const pupil = new THREE.Mesh(pupilGeo, pupilMat);
      ball.add(pupil);
      const upper = new THREE.Mesh(upperGeo, lidMat);
      const lower = new THREE.Mesh(lowerGeo, lidMat);
      pivot.add(upper, lower);
      this.eyes.push({ pivot, ball, pupil, upper, lower });
    }

    const earColors = { fur, dark: srgb(0x2a262d), pink: srgb(0xc98f98), pale: srgb(0xd8d0d2) };
    const earMat = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.9, side: THREE.FrontSide });
    this.materials.push(earMat);
    const innerGeo = earGeometry(true, earColors);
    const outerGeo = earGeometry(false, earColors);
    this.geometries.push(innerGeo, outerGeo);
    for (const side of [1, -1] as const) {
      const pivot = new THREE.Object3D();
      pivot.position.copy(local(FACE.ear, side));
      head.add(pivot);
      const inner = new THREE.Mesh(innerGeo, earMat);
      const outer = new THREE.Mesh(outerGeo, earMat);
      outer.castShadow = !lowQuality;
      this.shadowCasters.push(outer);
      pivot.add(inner, outer);
      this.ears.push({ pivot, side });
    }

    const noseMat = new THREE.MeshStandardMaterial({ color: srgb(0xa66f78), roughness: 0.42 });
    const noseGeo = noseGeometry();
    this.materials.push(noseMat);
    this.geometries.push(noseGeo);
    const nose = new THREE.Mesh(noseGeo, noseMat);
    nose.position.copy(local(FACE.nose));
    nose.rotation.x = -0.35;
    head.add(nose);

    // The mouth: a short philtrum line and the two curves of the upper lip.
    const m = local(FACE.mouth);
    const n = local(FACE.nose);
    const mouthPts: number[] = [n.x, n.y - 0.0035, n.z - 0.0006, m.x, m.y + 0.001, m.z - 0.0005];
    for (const side of [1, -1]) {
      let prev = new THREE.Vector3(m.x, m.y + 0.001, m.z - 0.0005);
      for (let i = 1; i <= 4; i++) {
        const t = i / 4;
        // Down from the philtrum and round, the corners drawn back and a little up: a cat's mouth.
        const p = new THREE.Vector3(side * 0.0080 * t, m.y + 0.001 - 0.0026 * Math.sin(t * Math.PI * 0.85) + 0.0010 * t * t, m.z - 0.0004 - 0.0060 * t * t);
        mouthPts.push(prev.x, prev.y, prev.z, p.x, p.y, p.z);
        prev = p;
      }
    }
    const mouthGeo = new THREE.BufferGeometry();
    mouthGeo.setAttribute('position', new THREE.Float32BufferAttribute(mouthPts, 3));
    const mouthMat = new THREE.LineBasicMaterial({ color: 0x1a1518, transparent: true, opacity: 0.55 });
    this.geometries.push(mouthGeo);
    this.materials.push(mouthMat);
    head.add(new THREE.LineSegments(mouthGeo, mouthMat));

    // Whiskers: a soft off-white at the muzzle, the brow's few darker, as on a charcoal tabby.
    const whiskerMat = new THREE.MeshStandardMaterial({ color: srgb(0xcfc7bb), roughness: 0.5 });
    const browMat = new THREE.MeshStandardMaterial({ color: srgb(0x5d5658), roughness: 0.55 });
    this.materials.push(whiskerMat, browMat);
    for (const side of [1, -1] as const) {
      const pad = local(FACE.whiskerPad, side).add(new THREE.Vector3(side * 0.006, 0, 0.001));
      const brow = local(FACE.eye, side).add(new THREE.Vector3(side * 0.004, 0.0125, 0.002));
      const g = whiskerGeometry(side, pad, brow);
      this.geometries.push(g.muzzle, g.brow);
      head.add(new THREE.Mesh(g.muzzle, whiskerMat), new THREE.Mesh(g.brow, browMat));
    }
  }

  setShadows(cast: boolean): void {
    for (const mesh of this.shadowCasters) mesh.castShadow = cast;
  }

  /** Poses the skeleton for this frame. */
  apply(p: BodyPose, motion: BodyMotion): void {
    const b = this.bone;
    const pelvis = b('pelvis');
    pelvis.position.set(0, p.hipY + motion.bob, p.hipZ);
    pelvis.rotation.set(p.pitch, p.yaw, p.roll + motion.sway, 'YXZ');
    b('spine1').rotation.set(p.spinePitch * 0.5, p.spineYaw * 0.5 - motion.sway * 0.6, p.spineRoll * 0.5, 'YXZ');
    b('chest').rotation.set(p.spinePitch * 0.5, p.spineYaw * 0.5 + motion.sway * 0.3, p.spineRoll * 0.5 - motion.sway * 0.8, 'YXZ');
    b('neck').rotation.set(p.neckPitch + motion.lookPitch * 0.4, p.neckYaw + motion.lookYaw * 0.45, 0, 'YXZ');
    b('head').rotation.set(p.headPitch + motion.lookPitch * 0.6 + motion.lick, p.headYaw + motion.lookYaw * 0.55, p.headRoll, 'YXZ');

    const breath = Math.sin(motion.time * Math.PI * 2 * motion.breathRate) * motion.breathDepth;
    b('breath').scale.set(1 + breath, 1 + breath * 0.8, 1);

    const sway = p.tailSway;
    for (let i = 0; i < TAIL_BONES; i++) {
      const bone = b(`tail${i}`);
      const wave = Math.sin(motion.time * 1.6 - i * 0.5) * sway * (0.2 + i / TAIL_BONES) * 0.35;
      const flick = motion.tailFlick * Math.max(0, (i - 5) / 4);
      if (i === 0) bone.rotation.set(p.tailLift, p.tailWrap * 0.5 + wave, 0, 'YXZ');
      else if (i === 1) bone.rotation.set(p.tailCurl, p.tailWrap * 0.5 + p.tailSide + wave, 0, 'YXZ');
      else bone.rotation.set(p.tailCurl, p.tailSide + wave + flick, 0, 'YXZ');
    }
    b('scapulaL').rotation.set(-(p.scap + motion.scapL), 0, 0);
    b('scapulaR').rotation.set(-(p.scap + motion.scapR), 0, 0);

    this.group.updateWorldMatrix(true, true);
    for (const leg of LEGS) this.solveLeg(leg, p, motion);
    this.poseFace(p, motion);
  }

  private solveLeg(id: LegId, p: BodyPose, motion: BodyMotion): void {
    const rig = this.legs[id];
    const lp = p[id];
    const bodyBone = this.bone(rig.front ? 'chest' : 'pelvis');
    const bodyRest = this.restPos.get(rig.front ? 'chest' : 'pelvis')!;
    const rootM = this.group.matrixWorld;
    const rootQ = this.rootQ;
    const bodyQ = this.bodyQ;
    rootM.decompose(_v1, rootQ, _s);
    bodyBone.matrixWorld.decompose(_v2, bodyQ, _s);

    // Target paw joint: in root space, in the body's rest frame, or from the gait.
    const target = _leg.target.set(lp.x, lp.y, lp.z).applyMatrix4(rootM);
    if (p.legBody > 0) {
      const inBody = _leg.inBody.set(lp.x - bodyRest.x, lp.y - bodyRest.y, lp.z - bodyRest.z).applyMatrix4(bodyBone.matrixWorld);
      target.lerp(inBody, p.legBody);
    }
    const gait = motion.gaitPaws?.[id];
    if (gait && motion.gaitWeight > 0) target.lerp(gait, motion.gaitWeight);

    // The hock or pastern leans back from the paw by `meta`, in the same blend of frames.
    const metaLocal = _leg.local.set(0, Math.cos(lp.meta), -Math.sin(lp.meta));
    const metaDir = _leg.dirA.copy(metaLocal).applyQuaternion(rootQ);
    if (p.legBody > 0) metaDir.lerp(_leg.dirB.copy(metaLocal).applyQuaternion(bodyQ), p.legBody).normalize();
    const lenMeta = this.restLen.get(rig.meta)!;
    const ankle = _leg.ankle.copy(target).addScaledVector(metaDir, lenMeta);

    const hip = _leg.hip.setFromMatrixPosition(rig.upper.matrixWorld);
    const l1 = this.restLen.get(rig.upper)!;
    const l2 = this.restLen.get(rig.lower)!;
    const dir = _leg.dir.copy(ankle).sub(hip);
    let dist = dir.length();
    if (dist > 1e-6) dir.divideScalar(dist);
    else dir.set(0, -1, 0);
    dist = Math.min(Math.max(dist, Math.abs(l1 - l2) + 1e-4), (l1 + l2) * 0.9995);

    // Knees point forward and a little out; elbows back and a little out.
    const perp = _leg.pole.set(rig.side * 0.25, 0, rig.front ? -1 : 1).applyQuaternion(bodyQ);
    perp.addScaledVector(dir, -perp.dot(dir));
    if (perp.lengthSq() < 1e-8) perp.set(0, 0, rig.front ? -1 : 1);
    perp.normalize();
    const cosA = Math.min(1, Math.max(-1, (l1 * l1 + dist * dist - l2 * l2) / (2 * l1 * dist)));
    const sinA = Math.sqrt(1 - cosA * cosA);
    const knee = _leg.knee.copy(hip).addScaledVector(dir, l1 * cosA).addScaledVector(perp, l1 * sinA);
    const reached = _leg.reached.copy(hip).addScaledVector(dir, dist);

    this.aim(rig.upper, _v3.copy(knee).sub(hip));
    this.aim(rig.lower, _v3.copy(reached).sub(knee));
    this.aim(rig.meta, _v3.copy(metaDir).negate());
    const toeLocal = _leg.local.set(0, -Math.sin(lp.toe), Math.cos(lp.toe));
    const toeDir = _leg.dirA.copy(toeLocal).applyQuaternion(rootQ);
    if (p.legBody > 0) toeDir.lerp(_leg.dirB.copy(toeLocal).applyQuaternion(bodyQ), p.legBody).normalize();
    this.aim(rig.toes, toeDir);
  }

  /** Turns a bone so it points along a world direction, with the least twist from rest. */
  private aim(bone: THREE.Bone, worldDir: THREE.Vector3): void {
    const parent = bone.parent!;
    parent.matrixWorld.decompose(_v1, _q1, _s);
    const local = _v1.copy(worldDir).applyQuaternion(_q1.invert()).normalize();
    bone.quaternion.setFromUnitVectors(this.restDir.get(bone)!, local);
    bone.updateMatrixWorld(true);
  }

  private poseFace(p: BodyPose, motion: BodyMotion): void {
    const open = Math.max(0, Math.min(1.15, p.eyes * motion.blink));
    for (const eye of this.eyes) {
      eye.upper.rotation.x = THREE.MathUtils.lerp(0.16, -0.84, Math.min(1, open)) - Math.max(0, open - 1) * 0.9;
      eye.lower.rotation.x = THREE.MathUtils.lerp(0.12, 0.6, Math.min(1, open));
      eye.ball.rotation.set(-motion.eyePitch, motion.eyeYaw, 0, 'YXZ');
    }
    const shape = Math.round(motion.pupil * 40) / 40;
    if (shape !== this.pupilShape) {
      this.pupilShape = shape;
      const r = FACE.eyeRadius * 1.012;
      const w = r * (0.1 + 0.55 * shape);
      const h = r * (0.82 - 0.12 * shape);
      for (const eye of this.eyes) {
        const attr = eye.pupil.geometry.getAttribute('position') as THREE.BufferAttribute;
        const normal = eye.pupil.geometry.getAttribute('normal') as THREE.BufferAttribute;
        attr.setXYZ(0, 0, 0, r);
        normal.setXYZ(0, 0, 0, 1);
        for (let k = 0; k < PUPIL_RINGS; k++) {
          const f = (k + 1) / PUPIL_RINGS;
          for (let i = 0; i < PUPIL_SEGMENTS; i++) {
            const a = (i / PUPIL_SEGMENTS) * Math.PI * 2;
            const x = Math.cos(a) * w * f;
            const y = Math.sin(a) * h * f;
            const z = Math.sqrt(Math.max(0, r * r - x * x - y * y));
            attr.setXYZ(1 + k * PUPIL_SEGMENTS + i, x, y, z);
            normal.setXYZ(1 + k * PUPIL_SEGMENTS + i, x / r, y / r, z / r);
          }
        }
        normal.needsUpdate = true;
        attr.needsUpdate = true;
        eye.pupil.geometry.computeBoundingSphere();
      }
    }
    const flat = Math.max(0, Math.min(1, p.ears));
    for (const ear of this.ears) {
      const extra = ear.side === 1 ? motion.earLeft : motion.earRight;
      ear.pivot.rotation.set(-0.12 - flat * 0.75, ear.side * (0.30 + flat * 0.6 + extra), ear.side * (0.24 + flat * 0.6), 'YXZ');
    }
  }

  /** Rest pose world position of a named joint, in root space (for tests and tools). */
  jointRest(name: string): THREE.Vector3 {
    return this.restPos.get(name)!.clone();
  }

  /** Current position of a joint in the body group's space. */
  jointNow(name: string, out = new THREE.Vector3()): THREE.Vector3 {
    _m.copy(this.group.matrixWorld).invert();
    return out.setFromMatrixPosition(this.bone(name).matrixWorld).applyMatrix4(_m);
  }

  dispose(): void {
    this.group.removeFromParent();
    for (const g of this.geometries) g.dispose();
    for (const m of this.materials) m.dispose();
    for (const t of this.textures) t.dispose();
    this.mesh.skeleton.dispose();
  }
}

