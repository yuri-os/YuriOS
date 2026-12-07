import { describe, expect, it } from 'vitest';
import { GRID, historyTitle, matchesText, outlineBox, slugOf, snap, snapPoint, wallEnd } from './model.ts';

describe('@yuri3d/editor model helpers (SPEC §40.10)', () => {
  it('snaps coordinates to the 0.5m building grid without -0', () => {
    expect(GRID).toBe(0.5);
    expect(snap(-0.01)).toBe(0);
    expect(Object.is(snap(-0.01), -0)).toBe(false);
    expect(snapPoint(1.26, -2.74)).toEqual([1.5, -2.5]);
  });

  it('aligns wall ends along the longer axis', () => {
    expect(wallEnd([0, 0], 3.1, 0.8)).toEqual([3, 0]);
    expect(wallEnd([0, 0], 0.6, 2.9)).toEqual([0, 3]);
  });

  it('builds outline boxes, prompt slugs, and history tooltips', () => {
    const box = outlineBox([0, 0], [4, 2], 3);
    expect(box.center).toEqual([2, 1.5, 1]);
    expect(box.halfExtents).toEqual([2, 1.5, 1]);
    expect(slugOf('A cozy oak bookshelf with paperbacks')).toBe('cozy-oak-bookshelf');
    expect(slugOf('   ')).toBe('generated');
    expect(historyTitle('Undo', 'Build room')).toBe('Undo: Build room');
    expect(historyTitle('Redo', undefined)).toBe('Nothing to redo');
  });

  it('matches assets by label, id, category, tags, or kind', () => {
    const entry = {
      id: 'prop.oak-desk',
      kind: 'glb' as const,
      uri: 'assets/prop.glb',
      sha256: 'a'.repeat(64),
      bytes: 123,
      source: 'test',
      label: 'Oak Desk',
      category: 'Furniture/Study',
      tags: ['wood', 'work'],
    };
    expect(matchesText(entry, 'oak study')).toBe(true);
    expect(matchesText(entry, 'wood model')).toBe(true);
    expect(matchesText(entry, 'velvet')).toBe(false);
  });
});
