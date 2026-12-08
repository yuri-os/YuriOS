/**
 * The cat's poses as numbers (SPEC §6.1, §40.7). A pose places the pelvis, bends the spine, neck and
 * tail, and puts each paw somewhere for the legs' IK to reach; the body eases between poses number by
 * number, so a paw on the floor in both poses stays on the floor while the body moves over it.
 *
 * Paw targets are in root space when `legBody` is 0 (on the floor, whatever the spine does) and in
 * the rest frame of the pelvis or chest when it is 1 (they move with the body, for lying on a side).
 */
import { LEGS, type LegId } from './anatomy.ts';

export interface LegPose {
  /** Where the paw joint goes. */
  x: number; y: number; z: number;
  /** Tilt of the hock or pastern: 0 is upright, positive leans the joint back behind the paw. */
  meta: number;
  /** How far the toes point down from level. */
  toe: number;
}

export interface BodyPose {
  /** Pelvis joint height and fore-aft place, root space. */
  hipY: number; hipZ: number;
  /** Pelvis rotation, which carries the whole spine: positive pitch is nose down, positive roll lies the cat on its right side. */
  pitch: number; roll: number; yaw: number;
  /** Bend through the back, split between the loin and the chest. */
  spinePitch: number; spineYaw: number; spineRoll: number;
  neckPitch: number; neckYaw: number;
  headPitch: number; headYaw: number; headRoll: number;
  /** Tail: base lift (positive up), curl per joint (positive up), lateral bend per joint, wrap at the base, sway amplitude. */
  tailLift: number; tailCurl: number; tailSide: number; tailWrap: number; tailSway: number;
  /** Shoulder blades swung forward (positive) or back. */
  scap: number;
  legBody: number;
  FL: LegPose; FR: LegPose; RL: LegPose; RR: LegPose;
  /** 0 ears up and forward, 1 flat back. */
  ears: number;
  /** Eyelid opening, 0 shut to 1 wide. */
  eyes: number;
}

export type PoseName =
  | 'stand' | 'walk' | 'sit' | 'loaf' | 'sphinx' | 'curl' | 'side' | 'groom' | 'groomFlank'
  | 'stretch' | 'stretchBack' | 'crouch' | 'leap' | 'land' | 'alert' | 'sniff';

const leg = (x: number, y: number, z: number, meta: number, toe: number): LegPose => ({ x, y, z, meta, toe });

/** Standing, weight even, tail low with an upward hook. The rest every other pose departs from. */
const STAND: BodyPose = {
  hipY: 0.232, hipZ: -0.140, pitch: 0, roll: 0, yaw: 0,
  spinePitch: 0, spineYaw: 0, spineRoll: 0,
  neckPitch: -0.28, neckYaw: 0, headPitch: 0.3, headYaw: 0, headRoll: 0,
  tailLift: -0.95, tailCurl: 0.075, tailSide: 0, tailWrap: 0, tailSway: 0.18,
  scap: 0, legBody: 0,
  FL: leg(0.034, 0.012, 0.080, 0.56, 0.22),
  FR: leg(-0.034, 0.012, 0.080, 0.56, 0.22),
  RL: leg(0.040, 0.014, -0.152, 0.43, 0.21),
  RR: leg(-0.040, 0.014, -0.152, 0.43, 0.21),
  ears: 0, eyes: 1,
};

const pose = (over: Partial<BodyPose>): BodyPose => ({ ...STAND, ...over });

export const POSES: Record<PoseName, BodyPose> = {
  stand: STAND,
  // Walking carries the tail up in a question mark and the head a little low; the gait owns the paws.
  walk: pose({ tailLift: 0.95, tailCurl: 0.13, tailSway: 0.12, headPitch: 0.2, neckPitch: 0.02 }),
  // Nose to the floor, investigating.
  sniff: pose({ neckPitch: 0.55, headPitch: 0.5, tailLift: -0.2, tailCurl: 0.08, scap: 0.08, ears: 0.05,
    FL: leg(0.034, 0.012, 0.092, 0.62, 0.22), FR: leg(-0.034, 0.012, 0.092, 0.62, 0.22) }),
  alert: pose({ tailLift: 0.25, tailCurl: 0.05, neckPitch: -0.3, headPitch: 0.2, ears: 0, eyes: 1.08 }),
  sit: pose({
    hipY: 0.072, hipZ: -0.118, pitch: -0.78, spinePitch: 0.08,
    neckPitch: 0.18, headPitch: 0.5,
    tailLift: 0.62, tailCurl: 0.02, tailSide: 0.17, tailWrap: 0.95, tailSway: 0.05,
    scap: 0.05,
    FL: leg(0.030, 0.012, 0.086, 0.5, 0.2), FR: leg(-0.030, 0.012, 0.086, 0.5, 0.2),
    RL: leg(0.046, 0.013, 0.002, 1.47, 0.12), RR: leg(-0.046, 0.013, 0.002, 1.47, 0.12),
  }),
  groom: pose({
    hipY: 0.072, hipZ: -0.118, pitch: -0.78, spinePitch: 0.12,
    neckPitch: 0.35, headPitch: 0.55, headYaw: -0.1,
    tailLift: 0.62, tailCurl: 0.02, tailSide: 0.17, tailWrap: 0.95, tailSway: 0.08,
    scap: 0.25,
    FL: leg(0.012, 0.165, 0.150, -1.3, -0.6), FR: leg(-0.030, 0.012, 0.086, 0.5, 0.2),
    RL: leg(0.046, 0.013, 0.002, 1.47, 0.12), RR: leg(-0.046, 0.013, 0.002, 1.47, 0.12),
    eyes: 0.5, ears: 0.15,
  }),
  groomFlank: pose({
    hipY: 0.072, hipZ: -0.118, pitch: -0.7, spinePitch: 0.15, spineYaw: 0.35,
    neckPitch: 0.45, neckYaw: 0.8, headPitch: 0.6, headYaw: 0.75, headRoll: 0.3,
    tailLift: 0.62, tailCurl: 0.02, tailSide: 0.17, tailWrap: 0.95, tailSway: 0.08,
    FL: leg(0.030, 0.012, 0.086, 0.5, 0.2), FR: leg(-0.030, 0.012, 0.086, 0.5, 0.2),
    RL: leg(0.046, 0.013, 0.002, 1.47, 0.12), RR: leg(-0.046, 0.013, 0.002, 1.47, 0.12),
    eyes: 0.45, ears: 0.15,
  }),
  loaf: pose({
    hipY: 0.088, hipZ: -0.135, pitch: 0.03, spinePitch: -0.02,
    neckPitch: -0.32, headPitch: 0.28,
    tailLift: -0.28, tailCurl: -0.01, tailSide: 0.16, tailWrap: 0.9, tailSway: 0.04,
    scap: 0.35,
    FL: leg(0.028, 0.008, 0.078, -1.55, -0.2), FR: leg(-0.028, 0.008, 0.078, -1.55, -0.2),
    RL: leg(0.052, 0.011, -0.075, 1.5, 0.1), RR: leg(-0.052, 0.011, -0.075, 1.5, 0.1),
    eyes: 0.55, ears: 0.05,
  }),
  sphinx: pose({
    hipY: 0.09, hipZ: -0.135, pitch: 0.02,
    neckPitch: -0.4, headPitch: 0.3,
    tailLift: -0.28, tailCurl: -0.01, tailSide: 0.12, tailWrap: 0.7, tailSway: 0.08,
    scap: 0.15,
    FL: leg(0.034, 0.011, 0.170, 1.42, 0.15), FR: leg(-0.034, 0.011, 0.170, 1.42, 0.15),
    RL: leg(0.052, 0.011, -0.075, 1.5, 0.1), RR: leg(-0.052, 0.011, -0.075, 1.5, 0.1),
    eyes: 0.9,
  }),
  // Asleep on its right side, curled nose to tail: the back rounded, the tail along the floor.
  curl: pose({
    hipY: 0.060, hipZ: -0.120, pitch: 0, roll: 1.3, yaw: 0.25,
    spinePitch: 1.15, spineYaw: 0, spineRoll: 0,
    neckPitch: 0.55, neckYaw: 0.1, headPitch: 0.45, headYaw: 0.2, headRoll: 0,
    tailLift: -0.2, tailCurl: -0.2, tailSide: 0.04, tailWrap: 0.1, tailSway: 0.015,
    scap: 0.45, legBody: 1,
    FL: leg(0.034, 0.080, 0.160, -1.2, -0.5), FR: leg(-0.024, 0.075, 0.150, -1.2, -0.5),
    RL: leg(0.046, 0.090, -0.010, 1.3, 0.3), RR: leg(-0.036, 0.085, -0.020, 1.3, 0.3),
    eyes: 0, ears: 0.25,
  }),
  // Stretched out on its right side, the upper legs lying over the lower ones and the tail along
  // the floor. Rolled this far, the body's left is up and its right is down, so a tail swung
  // right (`tailSide` > 0) rests on the floor rather than standing up in the air.
  side: pose({
    hipY: 0.062, hipZ: -0.13, pitch: 0, roll: 1.42, yaw: 0,
    spinePitch: -0.08, spineYaw: 0, spineRoll: 0.05,
    neckPitch: -0.05, neckYaw: 0, headPitch: 0.1, headYaw: 0, headRoll: 0.25,
    tailLift: -0.3, tailCurl: -0.08, tailSide: 0.22, tailWrap: 0.2, tailSway: 0.015,
    scap: 0.2, legBody: 1,
    FL: leg(0.016, 0.050, 0.150, 0.45, 0.45), FR: leg(-0.042, 0.040, 0.135, 0.4, 0.4),
    RL: leg(0.014, 0.060, -0.110, 0.75, 0.5), RR: leg(-0.043, 0.050, -0.095, 0.7, 0.45),
    eyes: 0, ears: 0.15,
  }),
  stretch: pose({
    hipY: 0.235, hipZ: -0.150, pitch: 0.42, spinePitch: 0.22,
    neckPitch: -0.55, headPitch: -0.15,
    tailLift: 1.1, tailCurl: 0.06, tailSway: 0.06,
    scap: 0.55,
    FL: leg(0.036, 0.011, 0.205, 1.25, 0.1), FR: leg(-0.036, 0.011, 0.205, 1.25, 0.1),
    RL: leg(0.040, 0.014, -0.150, 0.43, 0.21), RR: leg(-0.040, 0.014, -0.150, 0.43, 0.21),
    eyes: 0.35, ears: 0.2,
  }),
  stretchBack: pose({
    hipY: 0.205, hipZ: -0.120, pitch: -0.12, spinePitch: -0.1,
    neckPitch: -0.2, headPitch: 0.25,
    tailLift: 0.4, tailCurl: 0.03, tailSway: 0.04,
    FL: leg(0.034, 0.012, 0.090, 0.56, 0.22), FR: leg(-0.034, 0.012, 0.090, 0.56, 0.22),
    RL: leg(0.040, 0.030, -0.330, 0.1, -0.2), RR: leg(-0.040, 0.014, -0.150, 0.43, 0.21),
    eyes: 0.5,
  }),
  crouch: pose({
    hipY: 0.150, hipZ: -0.150, pitch: 0.06, spinePitch: 0.12,
    neckPitch: -0.25, headPitch: 0.1,
    tailLift: -0.15, tailCurl: 0.02, tailSway: 0.1,
    scap: 0.2,
    FL: leg(0.034, 0.012, 0.088, 0.75, 0.2), FR: leg(-0.034, 0.012, 0.088, 0.75, 0.2),
    RL: leg(0.042, 0.014, -0.130, 1.0, 0.15), RR: leg(-0.042, 0.014, -0.130, 1.0, 0.15),
    ears: 0, eyes: 1.05,
  }),
  leap: pose({
    hipY: 0.235, hipZ: -0.150, pitch: 0, spinePitch: -0.2,
    neckPitch: -0.2, headPitch: 0.1,
    tailLift: 0.1, tailCurl: 0.02, tailSway: 0.02,
    scap: 0.6, legBody: 1,
    FL: leg(0.034, 0.090, 0.200, 0.9, 0.3), FR: leg(-0.034, 0.090, 0.200, 0.9, 0.3),
    RL: leg(0.040, 0.090, -0.300, -0.2, -0.3), RR: leg(-0.040, 0.090, -0.300, -0.2, -0.3),
    ears: 0.1, eyes: 1,
  }),
  land: pose({
    hipY: 0.190, hipZ: -0.140, pitch: 0.05, spinePitch: 0.04,
    neckPitch: -0.15, headPitch: 0.05,
    tailLift: 0.3, tailCurl: 0.04, tailSway: 0.05,
    FL: leg(0.034, 0.012, 0.100, 0.85, 0.2), FR: leg(-0.034, 0.012, 0.100, 0.85, 0.2),
    RL: leg(0.042, 0.014, -0.140, 0.9, 0.15), RR: leg(-0.042, 0.014, -0.140, 0.9, 0.15),
  }),
};

/** The numbers of a pose, in a fixed order, so poses can be eased as flat arrays. */
const SCALARS = [
  'hipY', 'hipZ', 'pitch', 'roll', 'yaw', 'spinePitch', 'spineYaw', 'spineRoll', 'neckPitch', 'neckYaw',
  'headPitch', 'headYaw', 'headRoll', 'tailLift', 'tailCurl', 'tailSide', 'tailWrap', 'tailSway', 'scap',
  'legBody', 'ears', 'eyes',
] as const;
const LEG_KEYS = ['x', 'y', 'z', 'meta', 'toe'] as const;
export const POSE_SIZE = SCALARS.length + LEGS.length * LEG_KEYS.length;

export function poseToArray(p: BodyPose, out = new Float64Array(POSE_SIZE)): Float64Array {
  let i = 0;
  for (const k of SCALARS) out[i++] = p[k];
  for (const l of LEGS) for (const k of LEG_KEYS) out[i++] = p[l][k];
  return out;
}

export function arrayToPose(a: Float64Array, out: BodyPose = structuredClone(STAND)): BodyPose {
  let i = 0;
  for (const k of SCALARS) out[k] = a[i++]!;
  for (const l of LEGS) for (const k of LEG_KEYS) out[l][k] = a[i++]!;
  return out;
}

/** Mirrors a pose left to right, so a cat can curl or groom either way. */
export function mirrorPose(p: BodyPose): BodyPose {
  const m = structuredClone(p);
  m.roll = -p.roll; m.yaw = -p.yaw;
  m.spineYaw = -p.spineYaw; m.spineRoll = -p.spineRoll;
  m.neckYaw = -p.neckYaw; m.headYaw = -p.headYaw; m.headRoll = -p.headRoll;
  m.tailSide = -p.tailSide; m.tailWrap = -p.tailWrap;
  const swap = (a: LegId, b: LegId) => {
    m[a] = { ...p[b], x: -p[b].x };
    m[b] = { ...p[a], x: -p[a].x };
  };
  swap('FL', 'FR');
  swap('RL', 'RR');
  return m;
}
