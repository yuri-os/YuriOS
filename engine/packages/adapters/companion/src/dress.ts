/**
 * Puts a character's saved look and spring settings on a body that someone else animates, such
 * as an actor in a world scene. Its outfit goes on at load, through the scene's own outfit path.
 */
import type { VRM } from '@pixiv/three-vrm';
import type { Character } from '@yuri3d/schema';
import { Look } from './look.js';
import { DEFAULT_SPRING_GROUPS } from './performer.ts';

const clamp = (x: number, low: number, high: number) => Math.min(high, Math.max(low, x));

/** Multiplies the model's own spring values by the character's, group by group. Call once per loaded body. */
export function applySprings(vrm: VRM, character: Character): number {
  const groups = { ...DEFAULT_SPRING_GROUPS, ...(character.companion?.springGroups ?? {}) };
  let changed = 0;
  for (const [group, setting] of Object.entries(character.physics ?? {})) {
    const pattern = groups[group];
    if (!pattern) continue;
    const names = new RegExp(pattern);
    for (const joint of vrm.springBoneManager?.joints ?? []) {
      if (!names.test(joint.bone.name)) continue;
      joint.settings.stiffness = Math.max(0, joint.settings.stiffness * (setting.stiffness ?? 1));
      joint.settings.dragForce = clamp(joint.settings.dragForce * (setting.drag ?? 1), 0, 1);
      joint.settings.gravityPower = Math.max(0, joint.settings.gravityPower + (setting.gravity ?? 0));
      changed++;
    }
  }
  return changed;
}

/** The skin part of the look: shade colour, softness, rim and outline. Lights and glow belong to the scene. */
export function applySkinLook(vrm: VRM, character: Character): Look | null {
  if (!character.look || !Object.keys(character.look.set).length) return null;
  const look = new Look({ vrm });
  look.set(character.look.set);
  return look;
}

export function dressBody(vrm: VRM, character: Character): { look: Look | null; springs: number } {
  return { look: applySkinLook(vrm, character), springs: applySprings(vrm, character) };
}
