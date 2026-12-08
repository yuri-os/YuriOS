/**
 * Moves the cat's root through the world (SPEC §40.7): along a floor path at a walk or a trot,
 * turning on the spot, and jumping — a crouch and a wiggle, a ballistic arc with the body following
 * its flight, and a landing that takes the weight on the front paws first.
 */
import type { Vec3 } from '@yuri3d/schema';
import type * as THREE from 'three';
import type { CatAnimator } from './motion.ts';
import type { XZ } from './nav.ts';

export type MoveStep =
  | { kind: 'walk'; path: XZ[]; speed: number }
  | { kind: 'turn'; heading: number }
  | { kind: 'jump'; to: Vec3 };

const GRAVITY = 9.8;
const deltaAngle = (a: number, b: number) => Math.atan2(Math.sin(b - a), Math.cos(b - a));
const damp = (a: number, b: number, rate: number, dt: number) => a + (b - a) * (1 - Math.exp(-rate * dt));

interface JumpState {
  phase: 'prep' | 'air' | 'land';
  t: number;
  from: Vec3;
  to: Vec3;
  duration: number;
  apex: number;
  up: boolean;
}

export class CatMover {
  /** Forward speed and turn rate this frame, for the gait. */
  speed = 0;
  turn = 0;
  /** World Y of whatever the cat is standing on. */
  ground: number;
  private step: MoveStep | null = null;
  private waypoint = 0;
  private jump: JumpState | null = null;
  private wiggle = 0;

  private readonly root: THREE.Object3D;
  private readonly animator: CatAnimator;

  constructor(root: THREE.Object3D, animator: CatAnimator, ground: number) {
    this.root = root;
    this.animator = animator;
    this.ground = ground;
  }

  get busy(): boolean {
    return this.step !== null;
  }

  get airborne(): boolean {
    return this.jump?.phase === 'air';
  }

  start(step: MoveStep): void {
    this.step = step;
    this.waypoint = 0;
    this.jump = null;
    if (step.kind !== 'jump') this.animator.setPose('walk', 7);
  }

  stop(): void {
    if (this.jump?.phase === 'air') return;
    this.step = null;
    this.jump = null;
    this.speed = 0;
    this.turn = 0;
    this.animator.flightPitch = 0;
  }

  /** Advances the current step; returns true while it is still going. */
  update(dt: number): boolean {
    const step = this.step;
    if (!step) {
      this.speed = damp(this.speed, 0, 10, dt);
      this.turn = 0;
      return false;
    }
    let done = false;
    if (step.kind === 'walk') done = this.walk(step, dt);
    else if (step.kind === 'turn') done = this.turnTo(step.heading, dt, 2.4) ;
    else done = this.leap(step, dt);
    if (done) {
      this.step = null;
      this.speed = 0;
      this.turn = 0;
    }
    return !done;
  }

  private turnTo(heading: number, dt: number, rate: number): boolean {
    const err = deltaAngle(this.root.rotation.y, heading);
    const turn = Math.sign(err) * Math.min(Math.abs(err), rate * dt);
    this.root.rotation.y += turn;
    this.turn = dt > 0 ? turn / dt : 0;
    this.speed = damp(this.speed, 0, 10, dt);
    return Math.abs(err) < 0.05;
  }

  private walk(step: Extract<MoveStep, { kind: 'walk' }>, dt: number): boolean {
    const p = this.root.position;
    let target = step.path[this.waypoint];
    while (target && Math.hypot(target[0] - p.x, target[1] - p.z) < (this.waypoint < step.path.length - 1 ? 0.12 : 0.03)) {
      this.waypoint++;
      target = step.path[this.waypoint];
    }
    if (!target) return true;
    const last = this.waypoint === step.path.length - 1;
    const dx = target[0] - p.x;
    const dz = target[1] - p.z;
    const dist = Math.hypot(dx, dz);
    // Remaining distance along the path, to slow for the end of it.
    let remaining = dist;
    for (let i = this.waypoint; i < step.path.length - 1; i++) {
      remaining += Math.hypot(step.path[i + 1]![0] - step.path[i]![0], step.path[i + 1]![1] - step.path[i]![1]);
    }
    const want = Math.atan2(dx, dz);
    const err = deltaAngle(this.root.rotation.y, want);
    if (Math.abs(err) > 1.1 && this.speed < 0.15) {
      // Too far round to walk into: stop and turn on the spot.
      this.turnTo(want, dt, 2.6);
      return false;
    }
    const turnRate = 2.2 + this.speed * 2;
    const turn = Math.sign(err) * Math.min(Math.abs(err), turnRate * dt);
    this.root.rotation.y += turn;
    this.turn = dt > 0 ? turn / dt : 0;
    const corner = Math.max(0.25, 1 - Math.abs(err) / 1.4);
    const desired = Math.min(step.speed * corner, remaining * 2 + 0.06);
    this.speed = damp(this.speed, desired, this.speed < desired ? 3 : 8, dt);
    const move = Math.min(this.speed * dt, last ? dist : dist + 0.2);
    p.x += Math.sin(this.root.rotation.y) * move;
    p.z += Math.cos(this.root.rotation.y) * move;
    p.y = this.ground;
    return false;
  }

  private leap(step: Extract<MoveStep, { kind: 'jump' }>, dt: number): boolean {
    const p = this.root.position;
    if (!this.jump) {
      const up = step.to[1] > p.y + 0.05;
      const rise = step.to[1] - p.y;
      this.jump = {
        phase: 'prep', t: 0, from: [p.x, p.y, p.z], to: step.to, up,
        duration: 0, apex: Math.max(p.y, step.to[1]) + (up ? 0.09 : 0.05) + Math.max(0, rise) * 0.08,
      };
      this.animator.setPose('crouch', up ? 7 : 9);
    }
    const j = this.jump;
    j.t += dt;
    if (j.phase === 'prep') {
      // Gather, face the landing, and (going up) a wiggle of the haunches while it judges the distance.
      const heading = Math.atan2(j.to[0] - p.x, j.to[2] - p.z);
      const facing = Math.hypot(j.to[0] - p.x, j.to[2] - p.z) < 0.05 || this.turnTo(heading, dt, 3.5);
      this.speed = 0;
      // The crouch's clock runs only once it faces the landing: no cat jumps sideways.
      if (!facing) j.t = Math.min(j.t, 0.1);
      const prep = j.up ? 0.62 : 0.32;
      this.wiggle = j.up && j.t > 0.2 ? Math.sin(j.t * 30) * 0.08 * Math.min(1, (j.t - 0.2) / 0.15) : 0;
      this.animator.hipWiggle = this.wiggle;
      if (j.t >= prep) {
        j.phase = 'air';
        j.t = 0;
        j.from = [p.x, p.y, p.z];
        const tUp = Math.sqrt((2 * Math.max(0.01, j.apex - j.from[1])) / GRAVITY);
        const tDown = Math.sqrt((2 * Math.max(0.01, j.apex - j.to[1])) / GRAVITY);
        j.duration = tUp + tDown;
        this.animator.hipWiggle = 0;
        this.animator.releaseGait();
        this.animator.setPose('leap', 16);
      }
      return false;
    }
    if (j.phase === 'air') {
      const k = Math.min(1, j.t / j.duration);
      const tUp = Math.sqrt((2 * Math.max(0.01, j.apex - j.from[1])) / GRAVITY);
      const time = k * j.duration;
      const vy0 = GRAVITY * tUp;
      p.x = j.from[0] + (j.to[0] - j.from[0]) * k;
      p.z = j.from[2] + (j.to[2] - j.from[2]) * k;
      p.y = j.from[1] + vy0 * time - 0.5 * GRAVITY * time * time;
      const vy = vy0 - GRAVITY * time;
      const vh = Math.hypot(j.to[0] - j.from[0], j.to[2] - j.from[2]) / j.duration;
      // The body follows its flight path, but levels out to reach for the landing with its forelegs.
      const follow = -Math.atan2(vy, Math.max(0.3, vh)) * 0.55;
      const level = follow > 0 ? Math.max(0, 1 - Math.max(0, k - 0.6) / 0.3) : 1;
      this.animator.flightPitch = Math.max(-0.7, Math.min(0.32, follow)) * level;
      this.speed = vh;
      if (k > 0.55 && this.animator.pose !== 'land') this.animator.setPose('land', 12);
      if (k >= 1) {
        p.set(j.to[0], j.to[1], j.to[2]);
        this.ground = j.to[1];
        j.phase = 'land';
        j.t = 0;
        this.speed = 0;
        this.animator.flightPitch = 0;
        this.animator.replant();
      }
      return false;
    }
    this.animator.flightPitch = 0;
    return j.t >= 0.24;
  }
}
