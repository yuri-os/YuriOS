/**
 * The cat's skeleton, sculpt and skin regions in its rest pose (SPEC §6.1, §40.7).
 *
 * Root space: the origin is on the floor under the cat's middle, +Y up, +Z the way it faces, and +X
 * its left. Lengths are metres, sized to a domestic shorthair: about 24 cm at the shoulder, 46 cm
 * from nose to rump and a 28 cm tail, with the head a little larger than life.
 *
 * No Three.js here, so the mesh can be built and checked in Node.
 */
import type { Primitive, V3 } from './sdf.ts';

export interface BoneSpec {
  name: string;
  parent: string | null;
  /** Rest position of the joint, in root space. */
  head: V3;
  /** Where the bone points at rest, in root space: its child joint, or a tip for a leaf. */
  tail: V3;
}

/** The four legs, in a fixed order the gait and the pose tables share. */
export const LEGS = ['FL', 'FR', 'RL', 'RR'] as const;
export type LegId = (typeof LEGS)[number];

export const TAIL_BONES = 10;
const TAIL_ROOT: V3 = [0, 0.238, -0.196];
const TAIL_STEP = 0.0285;
/** The tail leaves the rump a little below level. */
const TAIL_DIR: V3 = [0, -0.18, -1];

const mirror = (p: V3): V3 => [-p[0], p[1], p[2]];
const add = (a: V3, b: V3): V3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const scale = (a: V3, s: number): V3 => [a[0] * s, a[1] * s, a[2] * s];
const norm = (a: V3): V3 => scale(a, 1 / Math.hypot(a[0], a[1], a[2]));

/** Rest joints of the left legs; the right ones mirror them. */
const FRONT = {
  scapula: [0.027, 0.252, 0.026] as V3,
  shoulder: [0.038, 0.181, 0.080] as V3,
  elbow: [0.044, 0.113, 0.049] as V3,
  wrist: [0.037, 0.031, 0.068] as V3,
  paw: [0.035, 0.012, 0.080] as V3,
  toe: [0.035, 0.007, 0.101] as V3,
};
const REAR = {
  hip: [0.040, 0.212, -0.150] as V3,
  knee: [0.047, 0.128, -0.100] as V3,
  hock: [0.043, 0.058, -0.172] as V3,
  paw: [0.041, 0.014, -0.152] as V3,
  toe: [0.041, 0.008, -0.124] as V3,
};

export const SPINE = {
  pelvis: [0, 0.232, -0.140] as V3,
  spine1: [0, 0.240, -0.050] as V3,
  chest: [0, 0.232, 0.040] as V3,
  neck: [0, 0.238, 0.112] as V3,
  head: [0, 0.282, 0.160] as V3,
  nose: [0, 0.284, 0.262] as V3,
};

/** The head is sculpted at this size about the atlas joint: a touch larger than life, not a cartoon's. */
const HEAD_SCALE = 0.87;
/** A head point, as sculpted, moved to its scaled place. */
const hp = (p: V3): V3 => [
  SPINE.head[0] + (p[0] - SPINE.head[0]) * HEAD_SCALE,
  SPINE.head[1] + (p[1] - SPINE.head[1]) * HEAD_SCALE,
  SPINE.head[2] + (p[2] - SPINE.head[2]) * HEAD_SCALE,
];
const hr = (r: V3): V3 => [r[0] * HEAD_SCALE, r[1] * HEAD_SCALE, r[2] * HEAD_SCALE];

/** Where the eyes, nose and ears sit on the head, in root space at rest. */
export const FACE = {
  eye: hp([0.0200, 0.2935, 0.2222]),
  eyeRadius: 0.0104 * HEAD_SCALE,
  /** Radius of the socket carved for each eye, a little wider than the eye. */
  socketRadius: 0.0096,
  nose: hp([0, 0.2858, 0.2488]),
  ear: hp([0.0275, 0.3150, 0.1790]),
  whiskerPad: hp([0.0105, 0.2715, 0.2445]),
  mouth: hp([0, 0.2655, 0.2445]),
  headScale: HEAD_SCALE,
};

function legBones(side: 'L' | 'R'): BoneSpec[] {
  const f = side === 'L' ? FRONT : Object.fromEntries(Object.entries(FRONT).map(([k, v]) => [k, mirror(v)])) as typeof FRONT;
  const r = side === 'L' ? REAR : Object.fromEntries(Object.entries(REAR).map(([k, v]) => [k, mirror(v)])) as typeof REAR;
  return [
    { name: `scapula${side}`, parent: 'chest', head: f.scapula, tail: f.shoulder },
    { name: `humerus${side}`, parent: `scapula${side}`, head: f.shoulder, tail: f.elbow },
    { name: `radius${side}`, parent: `humerus${side}`, head: f.elbow, tail: f.wrist },
    { name: `carpus${side}`, parent: `radius${side}`, head: f.wrist, tail: f.paw },
    { name: `handToes${side}`, parent: `carpus${side}`, head: f.paw, tail: f.toe },
    { name: `femur${side}`, parent: 'pelvis', head: r.hip, tail: r.knee },
    { name: `tibia${side}`, parent: `femur${side}`, head: r.knee, tail: r.hock },
    { name: `tarsus${side}`, parent: `tibia${side}`, head: r.hock, tail: r.paw },
    { name: `footToes${side}`, parent: `tarsus${side}`, head: r.paw, tail: r.toe },
  ];
}

export function tailJoint(i: number): V3 {
  return add(TAIL_ROOT, scale(norm(TAIL_DIR), TAIL_STEP * i));
}

/** Every bone, parents before children. */
export function boneSpecs(): BoneSpec[] {
  const bones: BoneSpec[] = [
    { name: 'base', parent: null, head: [0, 0, 0], tail: [0, 0.1, 0] },
    { name: 'pelvis', parent: 'base', head: SPINE.pelvis, tail: SPINE.spine1 },
    { name: 'spine1', parent: 'pelvis', head: SPINE.spine1, tail: SPINE.chest },
    { name: 'breath', parent: 'spine1', head: SPINE.spine1, tail: add(SPINE.spine1, [0, -0.05, 0]) },
    { name: 'chest', parent: 'spine1', head: SPINE.chest, tail: SPINE.neck },
    { name: 'neck', parent: 'chest', head: SPINE.neck, tail: SPINE.head },
    { name: 'head', parent: 'neck', head: SPINE.head, tail: SPINE.nose },
  ];
  for (let i = 0; i < TAIL_BONES; i++) {
    bones.push({ name: `tail${i}`, parent: i === 0 ? 'pelvis' : `tail${i - 1}`, head: tailJoint(i), tail: tailJoint(i + 1) });
  }
  bones.push(...legBones('L'), ...legBones('R'));
  return bones;
}

/** Bone names along each leg, upper to toes. Front legs start at the scapula. */
export const LEG_CHAIN: Record<LegId, readonly string[]> = {
  FL: ['scapulaL', 'humerusL', 'radiusL', 'carpusL', 'handToesL'],
  FR: ['scapulaR', 'humerusR', 'radiusR', 'carpusR', 'handToesR'],
  RL: ['femurL', 'tibiaL', 'tarsusL', 'footToesL'],
  RR: ['femurR', 'tibiaR', 'tarsusR', 'footToesR'],
};

/** Rest paw contact points (the toes joint, on the floor), root space. */
export const REST_PAW: Record<LegId, V3> = {
  FL: [FRONT.paw[0], 0, FRONT.paw[2]],
  FR: [-FRONT.paw[0], 0, FRONT.paw[2]],
  RL: [REAR.paw[0], 0, REAR.paw[2]],
  RR: [-REAR.paw[0], 0, REAR.paw[2]],
};

/** Skin regions. Each owns sculpt primitives and a chain of bones its surface follows. */
/** Skin regions. A hind leg is two: thigh and ham, then shin, hock and paw. */
export const REGION = { body: 0, head: 1, tail: 2, FL: 3, FR: 4, RL: 5, RR: 6, RLlow: 7, RRlow: 8 } as const;

export interface RegionSpec {
  /** Joint positions along the region, one more than `bones`. */
  points: V3[];
  bones: string[];
  /** Fraction of each bone, at either end, that blends into its neighbour. */
  blend: number;
  /**
   * How far, in metres, this region's pull reaches into its neighbours' skin. Wide where a limb
   * swings against the body, so a haunch rolls instead of folding at a seam.
   */
  reach: number;
  /**
   * The share of the first limb bone (the second in `bones`) its parent keeps, fading from this at
   * the joint to nothing at the far end: the top of a thigh moves mostly with the pelvis.
   */
  rootShare?: number;
  /**
   * Extra share the parent keeps of skin lying behind the first limb bone, by how far behind it is:
   * the ham is anchored on the pelvis, and stays with it when the leg reaches back.
   */
  hamShare?: number;
  /** The chain the coat's bars and socks are measured along, when it is not `points`. */
  coatPoints?: V3[];
}

export function regionSpecs(): RegionSpec[] {
  const leg = (side: 'L' | 'R', front: boolean): RegionSpec[] => {
    const m = (p: V3) => (side === 'L' ? p : mirror(p));
    if (front) {
      return [{
        points: [FRONT.scapula, FRONT.shoulder, FRONT.elbow, FRONT.wrist, FRONT.paw, FRONT.toe].map(m),
        bones: LEG_CHAIN[side === 'L' ? 'FL' : 'FR'].slice(),
        blend: 0.22,
        reach: 0.007,
      }];
    }
    const chain = LEG_CHAIN[side === 'L' ? 'RL' : 'RR'];
    const toward = (from: V3, to: V3, d: number): V3 => {
      const v: V3 = [to[0] - from[0], to[1] - from[1], to[2] - from[2]];
      const l = Math.hypot(v[0], v[1], v[2]) || 1;
      return [from[0] + (v[0] / l) * d, from[1] + (v[1] / l) * d, from[2] + (v[2] / l) * d];
    };
    const coatPoints = [add(REAR.hip, [0, 0.045, 0.015]), REAR.hip, REAR.knee, REAR.hock, REAR.paw, REAR.toe].map(m);
    // The thigh and ham follow the pelvis and femur only. Skin at the back of the ham lies as near
    // the shin as the femur, and must not follow the shin when the leg reaches back; the lower
    // leg's own region starts with a short piece of femur, and the two blend at the knee.
    return [{
      points: [add(REAR.hip, [0, 0.045, 0.015]), REAR.hip, REAR.knee].map(m),
      bones: ['pelvis', chain[0]!],
      blend: 0.3,
      reach: 0.011,
      rootShare: 0.6,
      hamShare: 0.45,
      coatPoints,
    }, {
      points: [toward(REAR.knee, REAR.hip, 0.012), REAR.knee, REAR.hock, REAR.paw, REAR.toe].map(m),
      bones: chain.slice(),
      blend: 0.22,
      reach: 0.006,
      coatPoints,
    }];
  };
  const tailPoints: V3[] = [];
  const tailBones: string[] = [];
  for (let i = 0; i <= TAIL_BONES; i++) tailPoints.push(tailJoint(i));
  for (let i = 0; i < TAIL_BONES; i++) tailBones.push(`tail${i}`);
  return [
    {
      points: [add(SPINE.pelvis, [0, 0, -0.08]), SPINE.pelvis, SPINE.spine1, SPINE.chest, SPINE.neck, SPINE.head, SPINE.nose],
      bones: ['pelvis', 'pelvis', 'spine1', 'chest', 'neck', 'head'],
      blend: 0.5,
      reach: 0.0045,
    },
    { points: [SPINE.head, SPINE.nose], bones: ['head'], blend: 0, reach: 0.0045 },
    { points: [add(TAIL_ROOT, [0, 0, 0.03]), ...tailPoints], bones: ['pelvis', ...tailBones], blend: 0.5, reach: 0.0055, rootShare: 0.55 },
    ...leg('L', true),
    ...leg('R', true),
  ].concat(leg('L', false).slice(0, 1), leg('R', false).slice(0, 1), leg('L', false).slice(1), leg('R', false).slice(1));
}

const ell = (center: V3, radii: V3, blend: number, region: number, turn?: V3): Primitive =>
  ({ kind: 'ellipsoid', center, radii, blend, region, ...(turn ? { turn } : {}) });
const cone = (a: V3, b: V3, ra: number, rb: number, blend: number, region: number): Primitive =>
  ({ kind: 'cone', a, b, ra, rb, blend, region });
/** A head ellipsoid, sculpted at full size and scaled into place. */
const hell = (center: V3, radii: V3, blend: number): Primitive => ell(hp(center), hr(radii), blend * HEAD_SCALE, REGION.head);

/** The sculpt, in rest pose. */
export function sculpt(): Primitive[] {
  const B = REGION.body;
  const H = REGION.head;
  const prims: Primitive[] = [
    // Body: rump, loin, ribcage and breast, blended wide so the back reads as one line.
    ell([0, 0.221, -0.150], [0.049, 0.056, 0.066], 0.03, B),
    ell([0, 0.219, -0.068], [0.048, 0.057, 0.080], 0.045, B),
    ell([0, 0.205, 0.028], [0.053, 0.069, 0.077], 0.045, B),
    ell([0, 0.186, 0.083], [0.043, 0.055, 0.046], 0.03, B),
    // The loose belly skin under the loin.
    ell([0, 0.176, -0.098], [0.040, 0.030, 0.058], 0.04, B),
    // Neck, thick with the ruff.
    cone([0, 0.220, 0.092], [0, 0.270, 0.150], 0.042, 0.036, 0.035, B),

    // Head: cranium, cheeks, muzzle, whisker pads, chin, nose bridge and brows.
    hell([0, 0.296, 0.184], [0.041, 0.0355, 0.0415], 0.022),
    hell([0.0225, 0.2755, 0.2010], [0.0255, 0.0215, 0.0265], 0.016),
    hell([-0.0225, 0.2755, 0.2010], [0.0255, 0.0215, 0.0265], 0.016),
    hell([0, 0.2765, 0.2285], [0.0195, 0.0158, 0.0188], 0.012),
    hell([0.0098, 0.2715, 0.2395], [0.0112, 0.0092, 0.0102], 0.006),
    hell([-0.0098, 0.2715, 0.2395], [0.0112, 0.0092, 0.0102], 0.006),
    hell([0, 0.2625, 0.2225], [0.0095, 0.0068, 0.0105], 0.008),
    cone(hp([0, 0.3005, 0.2075]), hp([0, 0.2870, 0.2425]), 0.0158 * HEAD_SCALE, 0.0083 * HEAD_SCALE, 0.012, H),
    hell([0.0188, 0.3035, 0.2135], [0.0128, 0.0075, 0.0098], 0.008),
    hell([-0.0188, 0.3035, 0.2135], [0.0128, 0.0075, 0.0098], 0.008),
    // Sockets the eyeballs sit in.
    { ...ell(add(FACE.eye, [0, 0, -0.0008]), [FACE.socketRadius, FACE.socketRadius * 0.95, FACE.socketRadius], 0.004, H), carve: true },
    { ...ell(add(mirror(FACE.eye), [0, 0, -0.0008]), [FACE.socketRadius, FACE.socketRadius * 0.95, FACE.socketRadius], 0.004, H), carve: true },
  ];

  // Tail: tapering cones down the chain, blended into the rump.
  for (let i = 0; i < TAIL_BONES; i++) {
    const r0 = 0.0165 - 0.0068 * (i / TAIL_BONES);
    const r1 = 0.0165 - 0.0068 * ((i + 1) / TAIL_BONES);
    prims.push(cone(tailJoint(i), tailJoint(i + 1), r0, r1, i === 0 ? 0.03 : 0.006, REGION.tail));
  }
  prims.push(cone(add(TAIL_ROOT, [0, 0.004, 0.03]), tailJoint(0), 0.020, 0.0165, 0.03, REGION.tail));

  for (const side of ['L', 'R'] as const) {
    const m = (p: V3) => (side === 'L' ? p : mirror(p));
    const F = side === 'L' ? REGION.FL : REGION.FR;
    const R = side === 'L' ? REGION.RL : REGION.RR;
    const RLow = side === 'L' ? REGION.RLlow : REGION.RRlow;
    // Front: the shoulder blade under the skin, upper arm, forearm, pastern and paw.
    prims.push(ell(m([0.029, 0.226, 0.050]), [0.017, 0.032, 0.030], 0.03, F, [0, -0.62, 0]));
    prims.push(cone(m(FRONT.shoulder), m(FRONT.elbow), 0.027, 0.0185, 0.022, F));
    prims.push(cone(m(FRONT.elbow), m(FRONT.wrist), 0.0185, 0.0122, 0.012, F));
    prims.push(cone(m(FRONT.wrist), m(FRONT.paw), 0.0122, 0.0124, 0.008, F));
    prims.push(ell(m(add(FRONT.paw, [0, -0.0008, 0.0085])), [0.0150, 0.0102, 0.0188], 0.008, F));
    // Rear: thigh and ham, shin, the long hock and the paw.
    prims.push(cone(m(REAR.hip), m(REAR.knee), 0.039, 0.0235, 0.026, R));
    prims.push(ell(m([0.041, 0.170, -0.160]), [0.029, 0.048, 0.037], 0.02, R, [0, -0.35, 0]));
    prims.push(cone(m(REAR.knee), m(REAR.hock), 0.0215, 0.0118, 0.012, RLow));
    prims.push(cone(m(REAR.hock), m(REAR.paw), 0.0112, 0.0120, 0.008, RLow));
    prims.push(ell(m(add(REAR.paw, [0, -0.0012, 0.0105])), [0.0160, 0.0106, 0.0205], 0.008, RLow));
  }
  return prims;
}

/** The box the rest-pose sculpt fits in, with a margin for blends. */
export const SCULPT_BOUNDS: { min: V3; max: V3 } = {
  min: [-0.085, -0.006, -0.500],
  max: [0.085, 0.345, 0.275],
};
