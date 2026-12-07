import { categoryOf, labelOf, type AssetEntry, type SceneModel, type StaticBox, type Vec3 } from '@yuri3d/schema';
import { footprintOf, sizeOf } from '@yuri3d/structures';
import type { PickVolume } from '@yuri3d/view';

/** Building snaps to this grid, in metres, so walls meet and rooms close. */
export const GRID = 0.5;

export const snap = (value: number, grid = GRID): number => {
  const snapped = Math.round(value / grid) * grid;
  return Object.is(snapped, -0) ? 0 : snapped;
};

export const snapPoint = (x: number, z: number): [number, number] => [snap(x), snap(z)];

/** A wall runs along x or z, so the end follows whichever way the pointer moved further. */
export function wallEnd(from: readonly [number, number], x: number, z: number): [number, number] {
  const [sx, sz] = snapPoint(x, z);
  return Math.abs(sx - from[0]) >= Math.abs(sz - from[1]) ? [sx, from[1]] : [from[0], sz];
}

/** A box to show a wall or rectangle being drawn, before it is built. */
export function outlineBox(
  a: readonly [number, number],
  b: readonly [number, number],
  height: number,
  thickness = 0.15,
): Pick<StaticBox, 'center' | 'halfExtents'> {
  const half = thickness / 2;
  return {
    center: [(a[0] + b[0]) / 2, height / 2, (a[1] + b[1]) / 2],
    halfExtents: [Math.max(half, Math.abs(b[0] - a[0]) / 2), height / 2, Math.max(half, Math.abs(b[1] - a[1]) / 2)],
  };
}

/** A short ID from a prompt, such as `double-bed-white` from "A double bed with a white duvet". */
export function slugOf(prompt: string, words = 3): string {
  const skip = new Set(['a', 'an', 'the', 'with', 'and', 'of', 'in', 'on', 'for', 'to']);
  const slug = prompt
    .toLowerCase()
    .replace(/[^a-z0-9 ]+/g, ' ')
    .split(/\s+/)
    .filter((word) => word && !skip.has(word))
    .slice(0, words)
    .join('-');
  return slug || 'generated';
}

/** Placed models are drawn in batches, so they are picked by a box around each one. */
export function modelVolumes(models: readonly SceneModel[], assets: ReadonlyMap<string, AssetEntry>): PickVolume[] {
  const volumes: PickVolume[] = [];
  for (const model of models) {
    const metrics = assets.get(model.asset)?.model;
    if (!metrics) continue;
    const scale = model.scale ?? 1;
    const [sx, sy, sz] = sizeOf(metrics).map((value) => value * scale) as [number, number, number];
    const at: Vec3 = footprintOf(model, metrics);
    volumes.push({ id: model.id, position: at, radius: Math.max(sx, sz) / 2, height: sy });
  }
  return volumes;
}

const KIND_NAMES: Record<AssetEntry['kind'], string> = {
  vrm: 'Character',
  vrma: 'Animation',
  glb: 'Model',
  image: 'Picture',
};

/** Every word must appear in the name, ID, category, tags or kind. */
export function matchesText(asset: AssetEntry, text: string): boolean {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return true;
  const haystack = [labelOf(asset), asset.id, categoryOf(asset), ...(asset.tags ?? []), KIND_NAMES[asset.kind], asset.kind]
    .join(' ')
    .toLowerCase();
  return words.every((word) => haystack.includes(word));
}

/** Undo and redo labels, in the words the panel uses. */
export const historyTitle = (verb: string, label: string | undefined): string =>
  (label ? `${verb}: ${label}` : `Nothing to ${verb.toLowerCase()}`);
