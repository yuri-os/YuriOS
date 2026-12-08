/**
 * The cat's animator (SPEC §6.1, §27, §40.7): eases the body between poses, walks it with planted
 * paws, and layers the small things that make it look alive — breathing, blinks, slow blinks, ear
 * twitches, a tail that sways and flicks, and a head that turns toward what it is watching.
 *
 * The gait works in world space. A paw in stance stays exactly where it landed, so nothing slides;
 * a paw in swing arcs to where its rest place will be halfway through its next stance. Standing
 * still, a paw steps only when the body has turned or drifted away from it.
 */
import * as THREE from 'three';
import { LEGS, type LegId } from './anatomy.ts';
import { restMotion, type BodyMotion, type CatBody } from './body.ts';
import { arrayToPose, mirrorPose, POSE_SIZE, poseToArray, POSES, type BodyPose, type PoseName } from './pose.ts';

const TAU = Math.PI * 2;
const _v = new THREE.Vector3();
const _w = new THREE.Vector3();
const _q = new THREE.Quaternion();
const damp = (a: number, b: number, rate: number, dt: number) => a + (b - a) * (1 - Math.exp(-rate * dt));

/** Phase offsets: a walk puts each paw down a quarter-cycle after the one before it, hind first. */
const WALK_OFFSETS: Record<LegId, number> = { RL: 0, FL: 0.25, RR: 0.5, FR: 0.75 };
/** A trot moves diagonal pairs together. */
const TROT_OFFSETS: Record<LegId, number> = { RL: 0, FR: 0.04, RR: 0.5, FL: 0.54 };

interface LegState {
  planted: THREE.Vector3;
  from: THREE.Vector3;
  to: THREE.Vector3;
  /** 0..1 through the swing, or -1 in stance. */
  swing: number;
  /** World-space paw position this frame. */
  now: THREE.Vector3;
}

export interface MotionInput {
  /** Forward speed, m/s, and turning rate, rad/s, of the root this frame. */
  speed: number;
  turn: number;
  /** Ground height under the root, world Y. */
  ground: number;
  /** A world point to look at, or null to look ahead. */
  lookAt: THREE.Vector3 | null;
  /** 0 bright daylight to 1 night, for the pupils. */
  dark: number;
  /** Arousal 0..1: perks the ears, widens the pupils and speeds the breath. */
  arousal: number;
}

export class CatAnimator {
  readonly motion: BodyMotion = restMotion();
  private readonly current = new Float64Array(POSE_SIZE);
  private readonly target = new Float64Array(POSE_SIZE);
  private readonly scratch: BodyPose;
  private rate = 3;
  private poseName: PoseName = 'curl';
  /** Extra pelvis pitch, for a body following its flight path. */
  flightPitch = 0;
  /** Haunches swung side to side, before a jump. */
  hipWiggle = 0;

  private readonly legs = {} as Record<LegId, LegState>;
  private phase = 0;
  private offsets = WALK_OFFSETS;
  private gaitWeight = 0;
  private stepping = false;
  private time = 0;
  private blinkIn = 3;
  private blinkT = 1;
  private slowBlink = 0;
  private slowBlinkT = -1;
  private earTwitchIn = 4;
  private earTwitch = 0;
  private earSide = 1;
  private flickIn = 6;
  private flick = 0;
  private lickPhase = 0;
  private headYaw = 0;
  private headPitch = 0;
  private eyeYaw = 0;
  private eyePitch = 0;
  private pupil = 0.5;
  private readonly rng: () => number;
  private readonly body: CatBody;
  private readonly root: THREE.Object3D;

  constructor(body: CatBody, root: THREE.Object3D, rng: () => number) {
    this.body = body;
    this.root = root;
    this.rng = rng;
    poseToArray(POSES.curl, this.current);
    poseToArray(POSES.curl, this.target);
    this.scratch = arrayToPose(this.current);
    for (const leg of LEGS) {
      this.legs[leg] = { planted: new THREE.Vector3(), from: new THREE.Vector3(), to: new THREE.Vector3(), swing: -1, now: new THREE.Vector3() };
    }
    this.replant();
  }

  get pose(): PoseName {
    return this.poseName;
  }

  /** Eases toward a pose at `rate` (per second; 3 is a relaxed shift, 10 a quick one). */
  setPose(name: PoseName, rate = 3, mirror = false): void {
    this.poseName = name;
    this.rate = rate;
    poseToArray(mirror ? mirrorPose(POSES[name]) : POSES[name], this.target);
  }

  /** Jumps straight to a pose, as on spawning. */
  snapPose(name: PoseName, mirror = false): void {
    this.setPose(name, 3, mirror);
    this.current.set(this.target);
  }

  /** How far the body still is from its target pose: 0 when it has arrived. */
  remaining(): number {
    let d = 0;
    for (let i = 0; i < POSE_SIZE; i++) d = Math.max(d, Math.abs(this.target[i]! - this.current[i]!));
    return d;
  }

  /** Puts every paw down where it rests now, as after a jump or a teleport. */
  replant(): void {
    this.root.updateWorldMatrix(true, false);
    for (const leg of LEGS) {
      const s = this.legs[leg];
      this.neutral(leg, s.planted);
      s.now.copy(s.planted);
      s.swing = -1;
    }
  }

  /** Starts a slow blink: the cat's way of saying it is at ease with whoever it is looking at. */
  slowBlinkNow(): void {
    if (this.slowBlinkT < 0) this.slowBlinkT = 0;
  }

  /** Licking, for grooming: a quick nod of the head. */
  lick(on: boolean): void {
    this.lickPhase = on ? Math.max(this.lickPhase, 0.0001) : 0;
  }

  /** Swish the tail tip once: irritation, or attention. */
  flickTail(): void {
    this.flick = 1;
  }

  /** Drops the gait at once, as at take-off, so no paw is held back at the old plants. */
  releaseGait(): void {
    this.gaitWeight = 0;
    this.stepping = false;
    this.motion.gaitPaws = null;
    this.motion.gaitWeight = 0;
    this.replant();
  }

  /** Where a paw rests under the standing body, world space. */
  private neutral(leg: LegId, out: THREE.Vector3): THREE.Vector3 {
    const p = POSES.stand[leg];
    return out.set(p.x, p.y, p.z).applyMatrix4(this.root.matrixWorld);
  }

  update(dt: number, input: MotionInput): void {
    this.time += dt;
    const m = this.motion;
    m.time = this.time;

    // Pose easing, number by number.
    const k = 1 - Math.exp(-this.rate * dt);
    for (let i = 0; i < POSE_SIZE; i++) this.current[i] = this.current[i]! + (this.target[i]! - this.current[i]!) * k;
    const pose = arrayToPose(this.current, this.scratch);
    pose.pitch += this.flightPitch;
    pose.yaw += this.hipWiggle;
    pose.spineYaw -= this.hipWiggle * 1.6;

    this.stepGait(dt, input, pose);
    this.stepFace(dt, input, pose);

    // Breath: slow in sleep, quicker when roused.
    const asleep = pose.eyes < 0.15;
    m.breathRate = damp(m.breathRate, asleep ? 0.32 : 0.45 + input.arousal * 0.35 + Math.abs(input.speed) * 0.4, 2, dt);
    m.breathDepth = damp(m.breathDepth, asleep ? 0.026 : 0.016, 2, dt);

    // Tail flick and licking.
    this.flickIn -= dt;
    if (this.flickIn <= 0) {
      this.flickIn = 3 + this.rng() * 9;
      if (!asleep && this.rng() < 0.6) this.flick = 1;
    }
    this.flick = Math.max(0, this.flick - dt * 2.2);
    m.tailFlick = Math.sin((1 - this.flick) * Math.PI * 2) * this.flick * 0.45;
    if (this.lickPhase > 0) {
      this.lickPhase += dt;
      m.lick = Math.max(0, Math.sin(this.lickPhase * TAU * 2.6)) * 0.16;
    } else {
      m.lick = damp(m.lick, 0, 10, dt);
    }

    this.body.apply(pose, m);
  }

  private stepGait(dt: number, input: MotionInput, pose: BodyPose): void {
    const m = this.motion;
    const moving = Math.abs(input.speed) > 0.03;
    const speed = Math.abs(input.speed);
    this.root.updateWorldMatrix(true, false);

    // Which legs have been left behind by turning or drifting.
    let needs = false;
    const tmp = _v;
    for (const leg of LEGS) {
      const s = this.legs[leg];
      if (s.swing >= 0) { needs = true; continue; }
      this.neutral(leg, tmp);
      tmp.y = s.planted.y;
      if (tmp.distanceTo(s.planted) > 0.04) needs = true;
    }
    const wantGait = (moving || needs || this.stepping) && this.poseName === 'walk';
    this.gaitWeight = damp(this.gaitWeight, wantGait || this.stepping ? 1 : 0, wantGait ? 14 : 5, dt);
    if (!wantGait && !this.stepping) {
      // Out of the gait: hold the paws where they were planted while the pose takes over, then
      // keep the plants following the body so the next step starts clean.
      if (this.gaitWeight < 0.02) {
        this.replant();
        m.gaitPaws = null;
        m.gaitWeight = 0;
      } else {
        m.gaitPaws = { FL: this.legs.FL.now, FR: this.legs.FR.now, RL: this.legs.RL.now, RR: this.legs.RR.now };
        m.gaitWeight = this.gaitWeight;
      }
      m.bob = damp(m.bob, 0, 6, dt);
      m.sway = damp(m.sway, 0, 6, dt);
      m.scapL = damp(m.scapL, 0, 6, dt);
      m.scapR = damp(m.scapR, 0, 6, dt);
      return;
    }

    if (!this.stepping) this.offsets = speed > 0.75 ? TROT_OFFSETS : WALK_OFFSETS;
    const stride = 0.17 + 0.26 * Math.min(speed, 1.4);
    const cycle = moving ? Math.max(0.36, Math.min(1.1, stride / Math.max(speed, 0.05))) : 0.62;
    const duty = moving ? (speed > 0.75 ? 0.48 : 0.62) : 0.55;
    const lift = moving ? 0.026 + 0.012 * Math.min(1, speed) : 0.022;
    const prevPhase = this.phase;
    this.phase = (this.phase + dt / cycle) % 1;
    // Velocity of the root, to land swinging paws ahead of where the body will be.
    const velocity = _w.set(0, 0, 1).applyQuaternion(this.root.getWorldQuaternion(_q)).setY(0).normalize().multiplyScalar(input.speed);
    let anySwinging = false;

    for (const leg of LEGS) {
      const s = this.legs[leg];
      const local = (this.phase + this.offsets[leg]) % 1;
      const prevLocal = (prevPhase + this.offsets[leg]) % 1;
      const inSwing = local >= duty;
      if (inSwing && s.swing < 0 && (prevLocal < duty || prevLocal > local)) {
        // Lift off: aim for where this paw's rest place will be mid-way through its next stance.
        this.neutral(leg, tmp);
        const remaining = (1 - local) * cycle;
        const ahead = (remaining + duty * cycle * 0.5);
        s.from.copy(s.planted);
        s.to.copy(tmp).addScaledVector(velocity, ahead);
        s.to.y = input.ground + POSES.stand[leg].y;
        // A paw already where it needs to be stays put while standing still.
        if (!moving && s.from.distanceTo(s.to) < 0.02) {
          s.swing = -1;
        } else {
          s.swing = 0;
        }
      }
      if (s.swing >= 0) {
        anySwinging = true;
        s.swing = Math.min(1, inSwing ? (local - duty) / (1 - duty) : 1);
        const e = s.swing * s.swing * (3 - 2 * s.swing);
        s.now.lerpVectors(s.from, s.to, e);
        s.now.y += Math.sin(Math.PI * s.swing) * lift * Math.min(1, s.from.distanceTo(s.to) / 0.08 + 0.3);
        if (s.swing >= 1 || !inSwing) {
          s.planted.copy(s.to);
          s.now.copy(s.to);
          s.swing = -1;
        }
      } else {
        s.planted.y = input.ground + POSES.stand[leg].y;
        s.now.copy(s.planted);
      }
    }
    this.stepping = !moving && anySwinging;

    // The body rides the steps: a bob twice a stride, a roll toward the planted side, and shoulder
    // blades that rock with the front legs.
    const bobAmp = moving ? 0.004 + 0.003 * Math.min(1, speed) : 0.0015;
    m.bob = damp(m.bob, -Math.abs(Math.sin(this.phase * TAU)) * bobAmp + bobAmp * 0.5, 20, dt);
    m.sway = damp(m.sway, Math.sin(this.phase * TAU + 0.6) * (moving ? 0.035 : 0.01), 12, dt);
    const scapOf = (leg: LegId) => {
      const s = this.legs[leg];
      const inv = this.root.worldToLocal(_v.copy(s.now));
      return Math.max(-0.35, Math.min(0.35, (inv.z - pose[leg].z) * 3.2));
    };
    m.scapL = damp(m.scapL, scapOf('FL'), 12, dt);
    m.scapR = damp(m.scapR, scapOf('FR'), 12, dt);
    m.gaitPaws = { FL: this.legs.FL.now, FR: this.legs.FR.now, RL: this.legs.RL.now, RR: this.legs.RR.now };
    m.gaitWeight = this.gaitWeight;
  }

  private stepFace(dt: number, input: MotionInput, pose: BodyPose): void {
    const m = this.motion;
    // Look: the head turns toward the target within what a neck allows; the eyes lead.
    let yaw = 0;
    let pitch = 0;
    if (input.lookAt && pose.eyes > 0.3) {
      const head = this.body.bones.get('head')!;
      const from = _w.setFromMatrixPosition(head.matrixWorld);
      const to = _v.copy(input.lookAt).sub(from);
      to.applyQuaternion(this.body.bones.get('chest')!.getWorldQuaternion(_q).invert());
      yaw = Math.atan2(to.x, to.z);
      pitch = -Math.atan2(to.y, Math.hypot(to.x, to.z));
      if (Math.abs(yaw) > 1.9) { yaw = 0; pitch = 0; }
      yaw = Math.max(-1.25, Math.min(1.25, yaw));
      pitch = Math.max(-0.6, Math.min(0.55, pitch - pose.neckPitch - pose.headPitch));
    }
    this.headYaw = damp(this.headYaw, yaw, 3.2, dt);
    this.headPitch = damp(this.headPitch, pitch, 3.2, dt);
    this.eyeYaw = damp(this.eyeYaw, Math.max(-0.35, Math.min(0.35, (yaw - this.headYaw) * 1.5)), 14, dt);
    this.eyePitch = damp(this.eyePitch, Math.max(-0.25, Math.min(0.25, (pitch - this.headPitch) * 1.5)), 14, dt);
    m.lookYaw = this.headYaw;
    m.lookPitch = this.headPitch;
    m.eyeYaw = this.eyeYaw;
    m.eyePitch = this.eyePitch;

    // Blinks, and the long, slow blink.
    this.blinkIn -= dt;
    if (this.blinkIn <= 0) {
      this.blinkIn = 2.5 + this.rng() * 6;
      this.blinkT = 0;
    }
    this.blinkT = Math.min(1, this.blinkT + dt / 0.16);
    let blink = this.blinkT < 0.5 ? 1 - this.blinkT * 2 : (this.blinkT - 0.5) * 2;
    if (this.slowBlinkT >= 0) {
      this.slowBlinkT += dt;
      const t = this.slowBlinkT;
      this.slowBlink = t < 0.7 ? t / 0.7 : t < 1.3 ? 1 : Math.max(0, 1 - (t - 1.3) / 0.8);
      if (t > 2.1) this.slowBlinkT = -1;
      blink = Math.min(blink, 1 - this.slowBlink * 0.92);
    }
    m.blink = blink;

    // Pupils: slits in daylight, round in the dark or when keyed up.
    this.pupil = damp(this.pupil, Math.min(1, 0.12 + input.dark * 0.7 + input.arousal * 0.35), 1.5, dt);
    m.pupil = this.pupil;

    // Ears: one flicks now and then, and both swivel a little toward where the head is turning.
    this.earTwitchIn -= dt;
    if (this.earTwitchIn <= 0) {
      this.earTwitchIn = 1.5 + this.rng() * 6;
      this.earTwitch = 1;
      this.earSide = this.rng() < 0.5 ? 1 : -1;
    }
    this.earTwitch = Math.max(0, this.earTwitch - dt * 5);
    const twitch = Math.sin(this.earTwitch * Math.PI) * 0.55;
    const toward = this.headYaw * 0.35;
    m.earLeft = damp(m.earLeft, (this.earSide === 1 ? twitch : 0) + Math.max(0, toward) - input.arousal * 0.1, 18, dt);
    m.earRight = damp(m.earRight, (this.earSide === -1 ? twitch : 0) + Math.max(0, -toward) - input.arousal * 0.1, 18, dt);
  }
}
