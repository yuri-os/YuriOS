import { describe, expect, it } from 'vitest';
import { RULES, allowed, checkFile, importsOf } from '../../tools/check-architecture.ts';

describe('architecture checker', () => {
  it('finds static, type-only, re-exported and dynamic imports', () => {
    const source = `
      import a from 'a';
      import type { B } from 'b';
      export * from 'c';
      export { d } from 'd';
      import 'e';
      const f = await import('f');
    `;
    expect(importsOf(source)).toEqual(['a', 'b', 'c', 'd', 'e', 'f']);
  });

  it('matches exact and wildcard patterns', () => {
    expect(allowed('three/addons/x.js', ['three/*'])).toBe(true);
    expect(allowed('threeish', ['three/*'])).toBe(false);
    expect(allowed('three', ['three'])).toBe(true);
  });

  it('flags forbidden and package-escaping imports', () => {
    const source = `import 'three';\nimport '../../other/x.ts';\nimport './ok.ts';`;
    const violations = checkFile('/repo/packages/core', '/repo/packages/core/src/a.ts', source, []);
    expect(violations).toHaveLength(2);
  });

  it('keeps core free of rendering, physics and browser dependencies', () => {
    const core = RULES.find((rule) => rule.path === 'packages/core')!;
    for (const banned of ['three', '@dimforge/rapier3d-compat', '@pixiv/three-vrm', 'node:fs']) {
      expect(allowed(banned, core.allow)).toBe(false);
    }
  });

  it('confines VRM and renderer libraries to their adapters', () => {
    for (const rule of RULES) {
      if (!['packages/adapters/character-vrm', 'packages/adapters/companion'].includes(rule.path)) expect(allowed('@pixiv/three-vrm', rule.allow)).toBe(false);
      if (!['packages/adapters/three', 'packages/adapters/character-vrm', 'packages/adapters/companion', 'packages/adapters/generator-procedural', 'packages/view/src'].includes(rule.path)) expect(allowed('three', rule.allow)).toBe(false);
    }
  });

  it('keeps the shipped world host free of the development bridge', () => {
    const host = RULES.find((rule) => rule.path === 'packages/world-host')!;
    expect(allowed('@yuri3d/agent-bridge', host.allow)).toBe(false);
  });

  it('keeps @yuri3d/view free of agent-bridge, authoring, host-yurios, and Node APIs (SPEC §40.13)', () => {
    const view = RULES.find((rule) => rule.path === 'packages/view/src')!;
    for (const banned of ['@yuri3d/agent-bridge', '@yuri3d/authoring', '@yuri3d/adapter-host-yurios', 'node:fs', 'ws']) {
      expect(allowed(banned, view.allow)).toBe(false);
    }
  });

  it('confines @yuri3d/adapter-host-yurios to world-host only (SPEC §40.2)', () => {
    for (const rule of RULES) {
      if (rule.path !== 'packages/world-host') {
        expect(allowed('@yuri3d/adapter-host-yurios', rule.allow)).toBe(false);
      }
    }
  });
});
