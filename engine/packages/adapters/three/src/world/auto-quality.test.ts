import { describe, expect, it } from 'vitest';
import { AutoQuality } from './auto-quality.ts';

describe('AutoQuality', () => {
  it('ignores warmup frames and steps down when frame times exceed budget', () => {
    const auto = new AutoQuality({ warmupFrames: 10, windowSize: 20, initialStep: 4 });
    for (let i = 0; i < 10; i++) expect(auto.sample(35)).toBeNull();
    let changed = null;
    for (let i = 0; i < 20; i++) changed = auto.sample(28) ?? changed;
    expect(changed).not.toBeNull();
    expect(changed!.tier).toBe('medium');
    expect(changed!.p90Ms).toBeGreaterThan(25);
  });

  it('steps up to ultra after two consecutive fast windows', () => {
    const auto = new AutoQuality({ warmupFrames: 0, windowSize: 16, initialStep: 4 });
    let changed = null;
    for (let i = 0; i < 16; i++) changed = auto.sample(10) ?? changed;
    // First good window builds confidence without immediately oscillating.
    expect(changed).toBeNull();
    for (let i = 0; i < 16; i++) changed = auto.sample(10) ?? changed;
    expect(changed).not.toBeNull();
    expect(changed!.tier).toBe('ultra');
    expect(changed!.detailScale).toBeGreaterThan(1);
    expect(changed!.pixelRatioScale).toBe(1);
  });
});
