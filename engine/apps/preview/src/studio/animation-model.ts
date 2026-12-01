/**
 * Edits to a custom animation, as functions from one animation to the next, so the editor panel
 * and its tests share them. Keys stay sorted by time.
 */
import type { CharacterAnimation, PoseKey } from '@yuri3d/schema';

type Degrees = [number, number, number];
const round = (x: number, step = 0.01) => Math.round(x / step) * step;
const sorted = (keys: PoseKey[]) => [...keys].sort((a, b) => a.t - b.t);
const tidy = (key: PoseKey): PoseKey => {
  const { bones, face, ...rest } = key;
  return { ...rest, ...(bones && Object.keys(bones).length ? { bones } : {}), ...(face && Object.keys(face).length ? { face } : {}) };
};

/** An ID no other animation of the character has, from a name. */
export function freeAnimationId(name: string, taken: readonly string[]): string {
  const base = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48) || 'animation';
  for (let n = 1; ; n++) {
    const id = n === 1 ? base : `${base}-${n}`;
    if (!taken.includes(id)) return id;
  }
}

export function newAnimation(name: string, taken: readonly string[]): CharacterAnimation {
  return { id: freeAnimationId(name, taken), name, duration: 2, additive: true, fade: 0.25, keys: [{ t: 0 }, { t: 1 }, { t: 2 }] };
}

export function duplicateAnimation(animation: CharacterAnimation, taken: readonly string[]): CharacterAnimation {
  const name = `${animation.name} copy`.slice(0, 80);
  return { ...structuredClone(animation), id: freeAnimationId(name, taken), name };
}

/** The key nearest a time, within `within` seconds, or -1. */
export function keyAt(animation: CharacterAnimation, time: number, within = 0.02): number {
  let best = -1;
  animation.keys.forEach((key, index) => {
    if (Math.abs(key.t - time) <= within && (best < 0 || Math.abs(key.t - time) < Math.abs(animation.keys[best]!.t - time))) best = index;
  });
  return best;
}

/** Adds a key at a time, starting as a copy of the key before it, and says which key it is. One already there is kept. */
export function withKey(animation: CharacterAnimation, time: number): { animation: CharacterAnimation; index: number } {
  const t = round(Math.min(Math.max(0, time), animation.duration));
  const existing = keyAt(animation, t);
  if (existing >= 0) return { animation, index: existing };
  const before = [...animation.keys].reverse().find((key) => key.t < t);
  const key: PoseKey = { ...(before ? structuredClone(before) : {}), t };
  const keys = sorted([...animation.keys, key]);
  return { animation: { ...animation, keys }, index: keys.indexOf(key) };
}

/** Removes a key. The last one stays, because an animation needs a key. */
export function withoutKey(animation: CharacterAnimation, index: number): CharacterAnimation {
  if (animation.keys.length <= 1) return animation;
  return { ...animation, keys: animation.keys.filter((_, i) => i !== index) };
}

const replaceKey = (animation: CharacterAnimation, index: number, change: (key: PoseKey) => PoseKey): CharacterAnimation => ({
  ...animation,
  keys: animation.keys.map((key, i) => (i === index ? tidy(change(key)) : key)),
});

/** Sets a bone's rotation in one key, in degrees, or takes the bone out of the key with null. */
export function setBone(animation: CharacterAnimation, index: number, bone: string, degrees: Degrees | null): CharacterAnimation {
  return replaceKey(animation, index, (key) => {
    const bones = { ...(key.bones ?? {}) };
    if (degrees) bones[bone] = degrees.map((x) => round(x, 0.1)) as Degrees;
    else delete bones[bone];
    return { ...key, bones };
  });
}

export function setFace(animation: CharacterAnimation, index: number, shape: string, weight: number | null): CharacterAnimation {
  return replaceKey(animation, index, (key) => {
    const face = { ...(key.face ?? {}) };
    if (weight === null) delete face[shape];
    else face[shape] = round(weight);
    return { ...key, face };
  });
}

/** Moves a key in time and says where it now is in the order. */
export function setKeyTime(animation: CharacterAnimation, index: number, time: number): { animation: CharacterAnimation; index: number } {
  const key = animation.keys[index];
  if (!key) return { animation, index };
  const moved = { ...key, t: round(Math.min(Math.max(0, time), animation.duration)) };
  const keys = sorted(animation.keys.map((other, i) => (i === index ? moved : other)));
  return { animation: { ...animation, keys }, index: keys.indexOf(moved) };
}

/** A new length. Keys past the end move to it. */
export function setDuration(animation: CharacterAnimation, duration: number): CharacterAnimation {
  const length = Math.min(600, Math.max(0.1, round(duration)));
  return { ...animation, duration: length, keys: sorted(animation.keys.map((key) => (key.t > length ? { ...key, t: length } : key))) };
}

/** Replaces a key's bones with a whole captured pose, leaving out bones that are at rest. */
export function setPose(animation: CharacterAnimation, index: number, pose: Record<string, Degrees>): CharacterAnimation {
  const bones = Object.fromEntries(Object.entries(pose).filter(([, [x, y, z]]) => Math.abs(x) + Math.abs(y) + Math.abs(z) > 0.05));
  return replaceKey(animation, index, (key) => ({ ...key, bones }));
}
