/**
 * Custom animations: keyframes of humanoid bone rotations and face shapes, stored with a character
 * and laid over whatever pose the body already has. Rotations are in the VRM's normalized skeleton,
 * so the same animation fits any model.
 */
import type { VRM, VRMHumanBoneName } from '@pixiv/three-vrm';
import * as THREE from 'three';
import type { CharacterAnimation, PoseKey } from '@yuri3d/schema';

/** The bones the editor offers, in the order it lists them. */
export const CLIP_BONES = [
  'hips', 'spine', 'chest', 'upperChest', 'neck', 'head',
  'leftShoulder', 'leftUpperArm', 'leftLowerArm', 'leftHand', 'rightShoulder', 'rightUpperArm', 'rightLowerArm', 'rightHand',
  'leftUpperLeg', 'leftLowerLeg', 'leftFoot', 'rightUpperLeg', 'rightLowerLeg', 'rightFoot',
] as const;

const RAD = Math.PI / 180;
const smooth = (u: number) => u * u * (3 - 2 * u);

interface Track<T> { t: number[]; v: T[]; ease: NonNullable<PoseKey['ease']>[] }
interface Compiled {
  def: CharacterAnimation;
  bones: Map<string, Track<THREE.Quaternion>>;
  face: Map<string, Track<number>>;
}
export interface PlayingClip {
  name: string;
  time: number;
  weight: number;
  loop: boolean;
  ending: boolean;
}

/** A VRM 0.x normalized rig faces -Z under the scene's half turn, which flips rotations about X and Z. Keys are stored for +Z forward. */
const signOf = (vrm: VRM) => (vrm.meta?.metaVersion === '0' ? -1 : 1);

function compile(def: CharacterAnimation, sign: number): Compiled {
  const bones = new Map<string, Track<THREE.Quaternion>>();
  const face = new Map<string, Track<number>>();
  const euler = new THREE.Euler();
  const add = <T>(tracks: Map<string, Track<T>>, name: string, key: PoseKey, value: T) => {
    let track = tracks.get(name);
    if (!track) tracks.set(name, track = { t: [], v: [], ease: [] });
    track.t.push(Math.min(key.t, def.duration));
    track.v.push(value);
    track.ease.push(key.ease ?? 'smooth');
  };
  for (const key of [...def.keys].sort((a, b) => a.t - b.t)) {
    for (const [bone, [x, y, z]] of Object.entries(key.bones ?? {})) add(bones, bone, key, new THREE.Quaternion().setFromEuler(euler.set(x * RAD * sign, y * RAD, z * RAD * sign, 'XYZ')));
    for (const [shape, weight] of Object.entries(key.face ?? {})) add(face, shape, key, weight);
  }
  return { def, bones, face };
}

/** Where `time` falls in a track: the keys either side and how far between them, eased by the later key. */
function span<T>(track: Track<T>, time: number, duration: number, loop: boolean): { a: T; b: T; u: number } {
  const n = track.t.length;
  let next = track.t.findIndex((t) => t > time);
  if (next === 0 || next < 0) {
    // before the first key or after the last: hold, or in a loop run from the last key round to the first
    const first = track.v[0]!, last = track.v[n - 1]!;
    if (!loop || n === 1) return next === 0 ? { a: first, b: first, u: 0 } : { a: last, b: last, u: 0 };
    const gap = duration - track.t[n - 1]! + track.t[0]!;
    const into = next === 0 ? time + duration - track.t[n - 1]! : time - track.t[n - 1]!;
    return { a: last, b: first, u: gap > 0 ? ease(into / gap, track.ease[0]!) : 1 };
  }
  const t0 = track.t[next - 1]!, t1 = track.t[next]!;
  return { a: track.v[next - 1]!, b: track.v[next]!, u: ease((time - t0) / Math.max(1e-6, t1 - t0), track.ease[next]!) };
}
const ease = (u: number, how: NonNullable<PoseKey['ease']>) => (how === 'hold' ? 0 : how === 'linear' ? u : smooth(Math.min(1, Math.max(0, u))));

export class ClipPlayer {
  /** Called when a clip ends: `finished` is false when it was stopped or replaced. */
  onEnd: ((name: string, finished: boolean) => void) | null = null;
  /** Face shapes the playing clips ask for this frame, for the face rig to add. */
  readonly face: Record<string, number> = {};
  private readonly vrm: VRM;
  private readonly library = new Map<string, Compiled>();
  private readonly playing: (PlayingClip & { clip: Compiled })[] = [];
  private readonly q = new THREE.Quaternion();
  private readonly target = new THREE.Quaternion();

  constructor(vrm: VRM, animations: readonly CharacterAnimation[] = []) {
    this.vrm = vrm;
    this.setLibrary(animations);
  }

  /** Replaces the animations it knows. One that is playing carries on with its new keys. */
  setLibrary(animations: readonly CharacterAnimation[]): void {
    this.library.clear();
    for (const def of animations) this.library.set(def.id, compile(def, signOf(this.vrm)));
    for (let i = this.playing.length - 1; i >= 0; i--) {
      const fresh = this.library.get(this.playing[i]!.name);
      if (fresh) this.playing[i]!.clip = fresh;
      else this.playing.splice(i, 1);
    }
  }

  get names(): string[] {
    return [...this.library.keys()];
  }

  get active(): readonly PlayingClip[] {
    return this.playing;
  }

  /** Starts an animation by ID. Returns false if the character has none by that name. */
  play(name: string, options: { loop?: boolean; from?: number } = {}): boolean {
    const clip = this.library.get(name);
    if (!clip) return false;
    this.stop(name);
    this.playing.push({ name, clip, time: options.from ?? 0, weight: 0, loop: options.loop ?? clip.def.loop ?? false, ending: false });
    return true;
  }

  /** Lets one animation, or all of them, blend out. */
  stop(name?: string): void {
    for (const item of this.playing) if (!name || item.name === name) item.ending = true;
  }

  /** Advances the playing animations and lays them over the current pose. Call after the body pose is written and before `vrm.update`. */
  update(dt: number): void {
    for (const key of Object.keys(this.face)) delete this.face[key];
    for (let i = this.playing.length - 1; i >= 0; i--) {
      const item = this.playing[i]!;
      const { def } = item.clip;
      const fade = def.fade ?? 0.25;
      item.time += dt;
      let finished = false;
      if (item.time >= def.duration) {
        if (item.loop && !item.ending) item.time %= def.duration;
        else finished = true;
      }
      const left = def.duration - item.time;
      const goal = item.ending || (!item.loop && left < fade) ? 0 : 1;
      const step = fade > 0 ? dt / fade : 1;
      item.weight = goal > item.weight ? Math.min(1, item.weight + step) : Math.max(0, item.weight - step);
      if (finished || (item.ending && item.weight <= 0)) {
        this.playing.splice(i, 1);
        this.onEnd?.(item.name, finished && !item.ending);
        continue;
      }
      this.pose(item.clip, item.time, smooth(item.weight), item.loop);
    }
  }

  /** Lays one moment of an animation over the current pose, for the editor's time slider. */
  preview(def: CharacterAnimation, time: number, weight = 1): void {
    for (const key of Object.keys(this.face)) delete this.face[key];
    this.pose(compile(def, signOf(this.vrm)), Math.min(time, def.duration), weight, false);
  }

  private pose(clip: Compiled, time: number, weight: number, loop: boolean): void {
    if (weight <= 0) return;
    const additive = clip.def.additive ?? true;
    for (const [bone, track] of clip.bones) {
      const node = this.vrm.humanoid.getNormalizedBoneNode(bone as VRMHumanBoneName);
      if (!node) continue;
      const { a, b, u } = span(track, time, clip.def.duration, loop);
      this.q.copy(a).slerp(b, u);
      if (additive) this.target.copy(node.quaternion).multiply(this.q);
      else this.target.copy(this.q);
      node.quaternion.slerp(this.target, weight);
    }
    for (const [shape, track] of clip.face) {
      const { a, b, u } = span(track, time, clip.def.duration, loop);
      this.face[shape] = (this.face[shape] ?? 0) + (a + (b - a) * u) * weight;
    }
  }
}

/** A bone's rotation now, as the degrees a key stores, for "capture this pose" in the editor. */
export function boneDegrees(vrm: VRM, bone: string): [number, number, number] | null {
  const node = vrm.humanoid.getNormalizedBoneNode(bone as VRMHumanBoneName);
  if (!node) return null;
  const e = new THREE.Euler().setFromQuaternion(node.quaternion, 'XYZ');
  const round = (x: number) => Math.round((x / RAD) * 10) / 10 || 0;
  const sign = signOf(vrm);
  return [round(e.x * sign), round(e.y), round(e.z * sign)];
}
