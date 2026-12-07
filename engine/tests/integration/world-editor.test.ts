import { describe, expect, it } from 'vitest';
import type { AssetEntry, SceneModel } from '@yuri3d/schema';
import { placement } from '@yuri3d/structures';
import { modelVolumes, outlineBox, slugOf, snap, snapPoint, wallEnd } from '../../apps/preview/src/world-editor-model.ts';

describe('the world editor\'s pointer rules', () => {
  it('snaps to the half-metre grid', () => {
    expect(snap(1.26)).toBe(1.5);
    expect(snap(-0.2)).toBe(0);
    expect(snapPoint(3.74, -2.24)).toEqual([3.5, -2]);
  });

  it('keeps a wall along whichever axis the pointer moved further', () => {
    expect(wallEnd([0, 0], 3.1, 0.6)).toEqual([3, 0]);
    expect(wallEnd([0, 0], 0.4, -2.9)).toEqual([0, -3]);
  });

  it('outlines a wall in progress as a thin box', () => {
    expect(outlineBox([0, 0], [4, 0], 2.7)).toEqual({ center: [2, 1.35, 0], halfExtents: [2, 1.35, 0.075] });
  });

  it('names generated things after the words that matter in their prompt', () => {
    expect(slugOf('A double bed with a white duvet and an oak headboard')).toBe('double-bed-white');
    expect(slugOf('!!!')).toBe('generated');
  });

  it('picks a placed model by a box around where it stands', () => {
    const metrics = { triangles: 1, primitives: 1, materials: 1, textures: 0, bounds: { min: [-1, -0.5, -0.5], max: [1, 0.5, 0.5] } as { min: [number, number, number]; max: [number, number, number] } };
    const assets = new Map<string, AssetEntry>([['prop.bed', { id: 'prop.bed', kind: 'glb', uri: 'b.glb', sha256: '0'.repeat(64), bytes: 1, source: 't', model: metrics }]]);
    const bed: SceneModel = { id: 'bed-1', asset: 'prop.bed', ...placement(metrics, [3, 0.02, 1], 0, 1) };
    const [volume] = modelVolumes([bed, { id: 'lost', asset: 'prop.none', position: [0, 0, 0] }], assets);
    expect(volume).toEqual({ id: 'bed-1', position: [3, 0.02, 1], radius: 1, height: 1 });
  });
});
