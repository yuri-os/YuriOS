import type { CameraZone, Vec3 } from '@yuri3d/schema';

/** Where a rig wants the camera. A renderer applies it; rigs never touch one. */
export interface CameraPose {
  position: Vec3;
  target: Vec3;
  fov: number;
}

const MAX_PITCH = 1.4;

export interface LookSettings {
  sensitivity: number;
  invertY: boolean;
}

export const DEFAULT_LOOK: LookSettings = { sensitivity: 0.0022, invertY: false };

/** Applies a pointer movement. Yaw 0 looks along +Z, and moving the pointer right turns right. */
export function applyLookDelta(yaw: number, pitch: number, dx: number, dy: number, settings: LookSettings = DEFAULT_LOOK): { yaw: number; pitch: number } {
  const vertical = (settings.invertY ? 1 : -1) * dy * settings.sensitivity;
  return {
    yaw: yaw - dx * settings.sensitivity,
    pitch: Math.max(-MAX_PITCH, Math.min(MAX_PITCH, pitch + vertical)),
  };
}

/** Eye offset ahead of the head when looking level, and the extra when looking straight down. */
const EYE_FORWARD = 0.05;
const EYE_FORWARD_DOWN = 0.2;

/**
 * The eye moves forward as the view tips down, so the opening where the head was hidden stays
 * behind the camera. The most it moves is within the capsule radius, so it cannot enter a wall.
 */
export function firstPersonPose(eye: Vec3, yaw: number, pitch: number, fov = 70): CameraPose {
  const flat = Math.cos(pitch);
  const forward = EYE_FORWARD + EYE_FORWARD_DOWN * Math.max(0, -Math.sin(pitch));
  const position: Vec3 = [eye[0] + Math.sin(yaw) * forward, eye[1], eye[2] + Math.cos(yaw) * forward];
  return {
    position,
    target: [position[0] + Math.sin(yaw) * flat, position[1] + Math.sin(pitch), position[2] + Math.cos(yaw) * flat],
    fov,
  };
}

/** How long the first-person eye takes to follow the head's offset from the feet, in seconds. */
export const EYE_EASE_SECONDS = 0.5;

/**
 * The first-person eye: where the feet are now, plus the head's offset from them, eased.
 *
 * The head sways with the walk, about 4.5 cm across and 5.5 cm up and down a stride on Yuri, and a
 * camera fixed to it lurches once a step. The offset is eased over half a second, which leaves about
 * a third of a one-second sway, while sitting, crouching and lying down still take the eye with the
 * head. It is held in the body's own frame, so turning moves the eye with the body at once, and the
 * feet are not eased at all, so moving stays as quick as the controls.
 */
export class EyeFollower {
  private offset: Vec3 | null = null;
  private readonly seconds: number;

  constructor(seconds = EYE_EASE_SECONDS) {
    this.seconds = seconds;
  }

  /**
   * `head` and `drawnFeet`/`drawnYaw` are measured on the body as it was last drawn, and `feet` and
   * `yaw` are where it is this frame.
   */
  update(head: Vec3, drawnFeet: Vec3, drawnYaw: number, feet: Vec3, yaw: number, dtSeconds: number): Vec3 {
    const local = turn([head[0] - drawnFeet[0], head[1] - drawnFeet[1], head[2] - drawnFeet[2]], -drawnYaw);
    const offset = this.offset;
    if (!offset) this.offset = local;
    else {
      const share = 1 - Math.exp(-Math.max(0, dtSeconds) / this.seconds);
      for (let i = 0; i < 3; i++) offset[i] = offset[i]! + (local[i]! - offset[i]!) * share;
    }
    const [x, y, z] = turn(this.offset!, yaw);
    return [feet[0] + x, feet[1] + y, feet[2] + z];
  }

  /** Forgets the offset, for another body or after the camera has been elsewhere. */
  reset(): void {
    this.offset = null;
  }
}

/** Turns a vector about +Y as a body with this yaw is turned: yaw 0 faces +Z. */
function turn(v: Vec3, yaw: number): Vec3 {
  const c = Math.cos(yaw);
  const s = Math.sin(yaw);
  return [v[0] * c + v[2] * s, v[1], -v[0] * s + v[2] * c];
}

export interface LifeSimLimits {
  minDistance: number;
  maxDistance: number;
  minTilt: number;
  maxTilt: number;
  /** The pivot stays within this distance of the world's center. */
  panRadius: number;
}

export const DEFAULT_LIFE_SIM_LIMITS: LifeSimLimits = { minDistance: 4, maxDistance: 30, minTilt: 0.35, maxTilt: 1.35, panRadius: 40 };

const PAN_SPEED = 0.9; // pivot speed per second, as a fraction of camera distance
const ROTATE_SPEED = 1.6; // rad/s
const FOCUS_RATE = 8;
const PIVOT_HEIGHT = 0.9;
/** How far the camera stays from a box, which keeps the near plane out of it too. */
const CAMERA_CLEARANCE = 0.3;
/** How quickly the camera returns to its orbit once a wall no longer holds it in. */
const COLLISION_RELEASE_RATE = 4;
const MAX_COLLISION_STEPS = 8;

/** A solid box the camera must stay out of. */
export interface CameraBlocker {
  center: Vec3;
  halfExtents: Vec3;
}

const insideBox = (point: Vec3, box: CameraBlocker, margin: number): boolean =>
  Math.abs(point[0] - box.center[0]) < box.halfExtents[0] + margin &&
  Math.abs(point[1] - box.center[1]) < box.halfExtents[1] + margin &&
  Math.abs(point[2] - box.center[2]) < box.halfExtents[2] + margin;

const along = (from: Vec3, to: Vec3, share: number): Vec3 => [from[0] + (to[0] - from[0]) * share, from[1] + (to[1] - from[1]) * share, from[2] + (to[2] - from[2]) * share];

/** How far along a segment, from 0 to 1 or beyond, a point inside a box leaves it. */
function shareAtExit(point: Vec3, from: Vec3, to: Vec3, box: CameraBlocker, margin: number): number {
  let exit = Infinity;
  for (let axis = 0; axis < 3; axis++) {
    const delta = to[axis]! - from[axis]!;
    if (Math.abs(delta) < 1e-9) continue;
    const face = box.center[axis]! + Math.sign(delta) * (box.halfExtents[axis]! + margin);
    exit = Math.min(exit, (face - point[axis]!) / delta);
  }
  return exit;
}

/**
 * The smallest share of the way from a camera to its target, at or after `start`, that is clear of
 * every box. Returns null when the target itself is enclosed, so no point on the line is clear.
 */
export function clearShare(from: Vec3, to: Vec3, boxes: readonly CameraBlocker[], start = 0, margin = CAMERA_CLEARANCE): number | null {
  let share = start;
  for (let step = 0; step < MAX_COLLISION_STEPS; step++) {
    const point = along(from, to, share);
    const box = boxes.find((candidate) => insideBox(point, candidate, margin));
    if (!box) return share;
    // A hair past the face, so the same box does not match again.
    share += shareAtExit(point, from, to, box, margin) + 1e-6;
    if (share >= 1) return null;
  }
  return null;
}

/** Raises a point until it is above every box it would be inside. */
export function liftClear(point: Vec3, boxes: readonly CameraBlocker[], margin = CAMERA_CLEARANCE): Vec3 {
  let y = point[1];
  for (let step = 0; step < MAX_COLLISION_STEPS; step++) {
    const box = boxes.find((candidate) => insideBox([point[0], y, point[2]], candidate, margin));
    if (!box) break;
    y = box.center[1] + box.halfExtents[1] + margin + 1e-6;
  }
  return [point[0], y, point[2]];
}

/** Elevated orbit around a pivot on the ground. Holds view state only, so it never affects a save. */
export class LifeSimRig {
  pivotX = 0;
  pivotZ = 0;
  /** The ground's height under the pivot: zero in a room, the terrain's on an imported world. */
  pivotY = 0;
  /** The direction the camera looks across the ground, with the same convention as actor yaw. */
  yaw = Math.PI;
  tilt = 0.85;
  distance = 13;
  private limits: LifeSimLimits;
  private focusGoal: [number, number] | null = null;
  fov = 42;
  /** The share of the way to the pivot a wall is holding the camera. */
  private pulledIn = 0;

  constructor(limits: LifeSimLimits = DEFAULT_LIFE_SIM_LIMITS) {
    this.limits = limits;
  }

  /** How far the view may zoom and pan: a room's limits, or a world's, which are far wider. */
  setLimits(limits: LifeSimLimits): void {
    this.limits = limits;
    this.distance = Math.max(limits.minDistance, Math.min(limits.maxDistance, this.distance));
  }

  /** Moves the pivot relative to the view, from held input of -1 to 1. Panning ends any focus move. */
  pan(right: number, forward: number, dt: number): void {
    if (right === 0 && forward === 0) return;
    this.focusGoal = null;
    const step = PAN_SPEED * this.distance * dt;
    const x = this.pivotX + (Math.sin(this.yaw) * forward - Math.cos(this.yaw) * right) * step;
    const z = this.pivotZ + (Math.cos(this.yaw) * forward + Math.sin(this.yaw) * right) * step;
    const reach = Math.hypot(x, z);
    const scale = reach > this.limits.panRadius ? this.limits.panRadius / reach : 1;
    this.pivotX = x * scale;
    this.pivotZ = z * scale;
  }

  rotate(turn: number, dt: number): void {
    this.yaw += turn * ROTATE_SPEED * dt;
  }

  /** Moves the view by a pointer drag, in radians. */
  drag(yawDelta: number, tiltDelta: number): void {
    this.yaw += yawDelta;
    this.tilt = Math.max(this.limits.minTilt, Math.min(this.limits.maxTilt, this.tilt + tiltDelta));
  }

  zoom(factor: number): void {
    this.distance = Math.max(this.limits.minDistance, Math.min(this.limits.maxDistance, this.distance * factor));
  }

  focus(x: number, z: number, immediately = false): void {
    if (immediately) {
      this.pivotX = x;
      this.pivotZ = z;
      this.focusGoal = null;
    } else {
      this.focusGoal = [x, z];
    }
  }

  /**
   * `blockers` keep the camera out of solid boxes. It moves in along its line to the pivot, at once
   * when a wall requires it and gradually when one no longer does. A box between the camera and
   * the pivot is allowed: the cutaway handles that, and it never touches colliders.
   */
  update(dt: number, blockers: readonly CameraBlocker[] = []): CameraPose {
    if (this.focusGoal) {
      const blend = 1 - Math.exp(-dt * FOCUS_RATE);
      this.pivotX += (this.focusGoal[0] - this.pivotX) * blend;
      this.pivotZ += (this.focusGoal[1] - this.pivotZ) * blend;
      if (Math.hypot(this.focusGoal[0] - this.pivotX, this.focusGoal[1] - this.pivotZ) < 0.01) this.focusGoal = null;
    }
    const flat = Math.cos(this.tilt) * this.distance;
    const orbit: Vec3 = [this.pivotX - Math.sin(this.yaw) * flat, this.pivotY + PIVOT_HEIGHT + Math.sin(this.tilt) * this.distance, this.pivotZ - Math.cos(this.yaw) * flat];
    const target: Vec3 = [this.pivotX, this.pivotY + PIVOT_HEIGHT, this.pivotZ];
    const eased = this.pulledIn * Math.exp(-dt * COLLISION_RELEASE_RATE);
    const easedClear = eased < 0.001 ? 0 : eased;
    // A wall on the way back holds the camera on the pivot's side until the eased point is past it,
    // so the camera hops over the wall in one frame and is never drawn inside it.
    const required = clearShare(orbit, target, blockers);
    if (required === null) {
      // The pivot is inside a box, as when panned into a wall, so only going up can clear it.
      this.pulledIn = easedClear;
      return { position: liftClear(along(orbit, target, easedClear), blockers), target, fov: this.fov };
    }
    const held = clearShare(orbit, target, blockers, Math.max(required, easedClear)) ?? required;
    this.pulledIn = held;
    return { position: along(orbit, target, held), target, fov: this.fov };
  }
}

export interface ThirdPersonSettings {
  distance: number;
  /** How far right of the actor the view is centred, so the actor does not block what is ahead. */
  shoulder: number;
  /** The share of the actor's height the camera looks at. */
  aimHeight: number;
  fov: number;
}

export const DEFAULT_THIRD_PERSON: ThirdPersonSettings = { distance: 3.2, shoulder: 0.45, aimHeight: 0.88, fov: 60 };

/** How far along a line, from 0 to 1, it first comes within `margin` of a box it did not start in. */
function reachBeforeBoxes(from: Vec3, to: Vec3, boxes: readonly CameraBlocker[], margin: number): number {
  let reach = 1;
  for (const box of boxes) {
    if (insideBox(from, box, margin)) continue;
    let enter = 0;
    let leave = 1;
    for (let axis = 0; axis < 3 && enter <= leave; axis++) {
      const delta = to[axis]! - from[axis]!;
      const near = box.center[axis]! - box.halfExtents[axis]! - margin - from[axis]!;
      const far = box.center[axis]! + box.halfExtents[axis]! + margin - from[axis]!;
      if (Math.abs(delta) < 1e-9) {
        if (near > 0 || far < 0) leave = -1;
        continue;
      }
      enter = Math.max(enter, Math.min(near / delta, far / delta));
      leave = Math.min(leave, Math.max(near / delta, far / delta));
    }
    if (enter <= leave) reach = Math.min(reach, enter);
  }
  return reach;
}

/** Behind and over the shoulder of an actor. Anything between pulls the camera in at once, and it eases back out. */
export class ThirdPersonRig {
  private readonly settings: ThirdPersonSettings;
  /** The share of the full distance the camera is out at. */
  private reach = 1;

  constructor(settings: ThirdPersonSettings = DEFAULT_THIRD_PERSON) {
    this.settings = settings;
  }

  update(feet: Vec3, height: number, yaw: number, pitch: number, dt: number, blockers: readonly CameraBlocker[] = []): CameraPose {
    const { distance, shoulder, aimHeight, fov } = this.settings;
    const target: Vec3 = [feet[0] - Math.cos(yaw) * shoulder, feet[1] + height * aimHeight, feet[2] + Math.sin(yaw) * shoulder];
    const flat = Math.cos(pitch) * distance;
    const full: Vec3 = [target[0] - Math.sin(yaw) * flat, target[1] - Math.sin(pitch) * distance, target[2] - Math.cos(yaw) * flat];
    const clear = reachBeforeBoxes(target, full, blockers, CAMERA_CLEARANCE);
    const eased = clear - (clear - this.reach) * Math.exp(-dt * COLLISION_RELEASE_RATE);
    this.reach = clear < this.reach ? clear : clear - eased < 0.001 ? clear : eased;
    return { position: along(target, full, this.reach), target, fov };
  }
}

/** Plays authored zone cameras. It cuts on a change of zone, or eases where the new zone asks to. */
export class FixedZoneRig {
  private zone: string | null = null;
  private pose: CameraPose | null = null;
  private blendFrom: CameraPose | null = null;
  private blendElapsed = 0;
  /** How many times the camera has changed zones, for checking transitions. */
  changes = 0;

  update(zone: CameraZone, focus: Vec3, dt: number): CameraPose {
    const wanted: CameraPose = { position: zone.position, target: zone.track ? focus : zone.target, fov: zone.fov ?? 45 };
    if (this.zone !== zone.id) {
      if (this.zone !== null) this.changes += 1;
      this.blendFrom = this.zone !== null && (zone.blendSeconds ?? 0) > 0 ? this.pose : null;
      this.blendElapsed = 0;
      this.zone = zone.id;
    }
    if (!this.blendFrom) return (this.pose = wanted);
    this.blendElapsed += dt;
    const share = Math.min(1, this.blendElapsed / zone.blendSeconds!);
    if (share >= 1) {
      this.blendFrom = null;
      return (this.pose = wanted);
    }
    const eased = share * share * (3 - 2 * share);
    return (this.pose = {
      position: along(this.blendFrom.position, wanted.position, eased),
      target: along(this.blendFrom.target, wanted.target, eased),
      fov: this.blendFrom.fov + (wanted.fov - this.blendFrom.fov) * eased,
    });
  }
}

/** Whether a line segment passes through a box, for showing what stands between camera and actor. */
export function segmentHitsBox(from: Vec3, to: Vec3, center: Vec3, halfExtents: Vec3): boolean {
  let start = 0;
  let end = 1;
  for (let axis = 0; axis < 3; axis++) {
    const origin = from[axis]! - center[axis]!;
    const delta = to[axis]! - from[axis]!;
    const half = halfExtents[axis]!;
    if (Math.abs(delta) < 1e-9) {
      if (Math.abs(origin) > half) return false;
      continue;
    }
    const a = (-half - origin) / delta;
    const b = (half - origin) / delta;
    start = Math.max(start, Math.min(a, b));
    end = Math.min(end, Math.max(a, b));
    if (start > end) return false;
  }
  return true;
}
