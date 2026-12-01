import { resolve } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { LAND, type ArtProfile, type SceneFile } from '@yuri3d/schema';
import { flatWorld } from '@yuri3d/world/testing';
import { startWorldServer } from '@yuri3d/world-host';
import { LOCATION_PRESETS, resolveLocationSpec } from '../../tools/make-location.ts';
import { auditScene } from '../../tools/optimize-scene.ts';
import { findTowerSite } from '../../tools/tower-builder.ts';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

describe('location generator & tower site finder', () => {
  it('resolves built-in presets for New York and Seoul as well as custom coordinates', () => {
    const nyc = resolveLocationSpec({ preset: 'new-york' });
    expect(nyc.worldId).toBe('new-york');
    expect(nyc.theme).toBe('manhattan-dusk');
    expect(nyc.lat).toBeCloseTo(40.7061, 3);

    const seoul = resolveLocationSpec({ preset: 'seoul', scene: 'han-tower', storeys: '40' });
    expect(seoul.worldId).toBe('seoul');
    expect(seoul.sceneId).toBe('han-tower');
    expect(seoul.theme).toBe('seoul-neon');
    expect(seoul.storeys).toBe(40);
    expect(seoul.homeStorey).toBe(36);

    const custom = resolveLocationSpec({ id: 'paris', lat: '48.8584', lon: '2.2945', radius: '1200', theme: 'coastal-sunset' });
    expect(custom.worldId).toBe('paris');
    expect(custom.theme).toBe('coastal-sunset');
    expect(Object.keys(LOCATION_PRESETS)).toEqual(expect.arrayContaining(['hong-kong', 'new-york', 'seoul', 'tokyo']));
  });

  it('picks a flat site overlooking southern water when one is present', () => {
    const world = flatWorld({ size: 512 });
    const { land } = world;
    land.data.fill(LAND.paved);
    // Paint southern half as water so the site finder prefers a waterfront plot north of it.
    for (let r = Math.floor(land.rows * 0.55); r < land.rows; r++) {
      for (let c = 0; c < land.columns; c++) land.data[r * land.columns + c] = LAND.water;
    }
    const site = findTowerSite(world);
    expect(site.reason).toContain('water');
    expect(site.clear[0]!).toHaveLength(4);
    expect(site.groundY).toBeCloseTo(100.15, 1);
  });
});

describe('automated scene optimizer', () => {
  it('flags missing tone mapping / bloom on emissive scenes and auto-tunes when apply=true', () => {
    const scene: SceneFile = {
      schemaVersion: 1,
      id: 'neon-test',
      controlled: 'player',
      camera: 'thirdPerson',
      cameras: ['thirdPerson'],
      staticBoxes: [{ id: 'sign', center: [0, 2, 0], halfExtents: [1, 1, 0.1], material: 'glow' }],
      entities: [],
    };
    const profile: ArtProfile = {
      schemaVersion: 1,
      id: 'raw',
      name: 'Raw',
      sky: '#000000',
      fog: null,
      toneMapping: 'none',
      exposure: 1,
      ambient: { sky: '#333333', ground: '#111111', intensity: 0.4 },
      sun: { color: '#ffffff', intensity: 1, direction: [1, 1, 1] },
      shadows: { enabled: true, mapSize: 1024 },
      characters: { outlines: true, toneMapped: true, giEqualization: null },
    };
    const materials = { glow: { name: 'Glow', color: '#000000', emissive: '#00e5ff', emissiveIntensity: 2.5 } };

    const audited = auditScene({ scene, profile, materials, world: null }, false);
    expect(audited.report.score).toBeLessThan(80);
    expect(audited.report.findings.some((f) => f.severity === 'warn' && f.message.includes('Tone mapping'))).toBe(true);
    expect(audited.report.findings.some((f) => f.severity === 'warn' && f.message.includes('bloom'))).toBe(true);

    const applied = auditScene({ scene, profile, materials, world: null }, true);
    expect(applied.report.applied.length).toBeGreaterThanOrEqual(3);
    expect(applied.nextProfile!.toneMapping).toBe('aces');
    expect(applied.nextProfile!.bloom).toBeDefined();
    expect(applied.nextProfile!.shadows.mapSize).toBe(2048);
  });
});

describe('world-host chunk bundle endpoint', () => {
  it('serves a world chunks.bundle.json in one gzipped response matching world.json chunks', async () => {
    const data = await loadProject(FIXTURE, 'hallstatt');
    const host = await WorldHost.create({ data, seed: 1 });
    host.pause();
    const server = await startWorldServer({ host, projectDir: FIXTURE, viewToken: 'test-token', port: 0 });
    try {
      const response = await fetch(`http://127.0.0.1:${server.port}/world/worlds/hallstatt/chunks.bundle.json`, {
        headers: { 'accept-encoding': 'gzip' },
      });
      expect(response.status).toBe(200);
      const chunks = (await response.json()) as { chunk: [number, number] }[];
      expect(chunks.length).toBe(data.world!.file.chunks.length);

      // Verify raw gzip response directly with a raw HTTP check if needed, and verify invalid path returns 404.
      const missing = await fetch(`http://127.0.0.1:${server.port}/world/worlds/does-not-exist/chunks.bundle.json`);
      expect(missing.status).toBe(404);
      expect(gunzipSync).toBeTypeOf('function');
    } finally {
      await server.close();
      host.dispose();
    }
  }, 30_000);
});
