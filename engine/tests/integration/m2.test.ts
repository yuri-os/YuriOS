import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { cp, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import { AssetImportError, inspectGlb, runImport, type AssetSource } from '@yuri3d/asset-pipeline';
import { WorldHost, validateWorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { HostToView, Welcome } from '@yuri3d/schema';
import { describe, expect, it } from 'vitest';
import { buildAll } from '../../tools/make-starter-props.ts';

const REPO = resolve(import.meta.dirname, '../..');
const PROJECT = resolve(REPO, 'examples/m0-fixture');
const run = promisify(execFile);
const sha = (bytes: Uint8Array) => createHash('sha256').update(bytes).digest('hex');
const props = buildAll();

/** Rewrites a GLB's JSON chunk, to make files that are broken in one specific way. */
function withJson(bytes: Uint8Array, edit: (json: any) => void): Uint8Array {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const size = view.getUint32(12, true);
  const json = JSON.parse(new TextDecoder().decode(bytes.subarray(20, 20 + size)));
  edit(json);
  const text = new TextEncoder().encode(JSON.stringify(json));
  const padded = new Uint8Array((text.byteLength + 3) & ~3).fill(0x20);
  padded.set(text);
  const rest = bytes.subarray(20 + size);
  const out = new Uint8Array(20 + padded.byteLength + rest.byteLength);
  const header = new DataView(out.buffer);
  header.setUint32(0, 0x46546c67, true);
  header.setUint32(4, 2, true);
  header.setUint32(8, out.byteLength, true);
  header.setUint32(12, padded.byteLength, true);
  header.setUint32(16, 0x4e4f534a, true);
  out.set(padded, 20);
  out.set(rest, 20 + padded.byteLength);
  return out;
}
const codeOf = (action: () => unknown) => {
  try {
    action();
  } catch (error) {
    return (error as AssetImportError).code;
  }
  return 'accepted';
};

describe('GLB import', () => {
  it('builds the same bytes every time, and every prop passes with no warnings', () => {
    expect(Object.keys(props).length).toBeGreaterThanOrEqual(8);
    for (const [name, bytes] of Object.entries(buildAll())) {
      expect(sha(bytes)).toBe(sha(props[name]!));
      const report = inspectGlb(bytes);
      expect(report.warnings).toEqual([]);
      expect(report.metrics.triangles).toBeGreaterThan(0);
      expect(report.metrics.bounds.min[1]).toBeCloseTo(0, 1);
    }
  });

  it('refuses what cannot be placed, with a code for each reason', () => {
    const fence = props['fence']!;
    expect(codeOf(() => inspectGlb(new Uint8Array(40)))).toBe('NOT_GLB');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.buffers[0].uri = 'x.bin'; })))).toBe('EXTERNAL_RESOURCE');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.extensions = { VRMC_vrm: {} }; })))).toBe('IS_VRM');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.extensions = { VRMC_vrm_animation: {} }; })))).toBe('IS_VRMA');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.skins = [{}]; })))).toBe('RIGGED_MODEL');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.extensionsRequired = ['KHR_draco_mesh_compression']; })))).toBe('UNSUPPORTED_EXTENSION');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.images = [{ mimeType: 'image/ktx2' }]; })))).toBe('UNSUPPORTED_IMAGE');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.nodes = [{}]; })))).toBe('NO_GEOMETRY');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.nodes[0].scale = [1000, 1000, 1000]; })))).toBe('WRONG_SCALE');
    expect(codeOf(() => inspectGlb(withJson(fence, (json) => { json.nodes[0].scale = [0.001, 0.001, 0.001]; })))).toBe('WRONG_SCALE');
    expect(codeOf(() => inspectGlb(fence, { triangles: 10, materials: 8, textures: 8 }))).toBe('OVER_BUDGET');
    expect(codeOf(() => inspectGlb(fence, { triangles: 1000, materials: 1, textures: 8 }))).toBe('OVER_BUDGET');
  });

  it('warns about a model off the ground, measuring through its node transforms', () => {
    const report = inspectGlb(withJson(props['fence']!, (json) => { json.nodes[0].translation = [0, 2, 0]; }));
    expect(report.metrics.bounds.min[1]).toBeCloseTo(2);
    expect(report.warnings.join()).toMatch(/lowest point/);
  });

  it('gives no manifest entries if any one asset fails, and reports why', () => {
    const good = props['fence']!;
    const sources: AssetSource[] = [
      { id: 'prop.good', kind: 'glb', file: 'good', sha256: sha(good), source: 'test' },
      { id: 'prop.changed', kind: 'glb', file: 'good', sha256: 'f'.repeat(64), source: 'test' },
      { id: 'prop.missing', kind: 'glb', file: 'missing', sha256: 'f'.repeat(64), source: 'test' },
    ];
    const { report, assets } = runImport(sources, (file) => {
      if (file === 'missing') throw new Error('no such file');
      return good;
    }, sha);
    expect(report.ok).toBe(false);
    expect(assets).toEqual([]);
    expect(report.assets.map((entry) => entry.status)).toEqual(['ok', 'failed', 'failed']);
    expect(report.assets.map((entry) => entry.error?.code)).toEqual([undefined, 'HASH_MISMATCH', 'READ_FAILED']);
  });

  it('does not need licence terms to import', () => {
    const bytes = props['soil']!;
    const { report, assets } = runImport([{ id: 'prop.soil', kind: 'glb', file: 'soil', sha256: sha(bytes), source: 'test' }], () => bytes, sha);
    expect(report.ok).toBe(true);
    expect(assets[0]!.license).toBeUndefined();
  });

  it('writes an identical report on every run, and keeps the manifest when an import fails', async () => {
    const dir = await mkdtemp(join(tmpdir(), 'yuri3d-import-'));
    try {
      await cp(join(PROJECT, 'assets'), join(dir, 'assets'), { recursive: true });
      const tool = resolve(REPO, 'tools/import-assets.ts');
      await run(process.execPath, [tool, dir], { cwd: REPO });
      const first = await readFile(join(dir, 'assets/import-report.json'), 'utf8');
      const manifest = await readFile(join(dir, 'assets/manifest.json'), 'utf8');
      await run(process.execPath, [tool, dir], { cwd: REPO });
      expect(await readFile(join(dir, 'assets/import-report.json'), 'utf8')).toBe(first);
      // The committed files must be what the tool produces.
      expect(first).toBe(await readFile(join(PROJECT, 'assets/import-report.json'), 'utf8'));
      expect(manifest).toBe(await readFile(join(PROJECT, 'assets/manifest.json'), 'utf8'));

      await writeFile(join(dir, 'assets/runtime/props/fence.glb'), 'not a model');
      await expect(run(process.execPath, [tool, dir], { cwd: REPO })).rejects.toMatchObject({ code: 1 });
      expect(await readFile(join(dir, 'assets/manifest.json'), 'utf8')).toBe(manifest);
      const failed = JSON.parse(await readFile(join(dir, 'assets/import-report.json'), 'utf8'));
      expect(failed.ok).toBe(false);
      expect(failed.assets.find((entry: { id: string }) => entry.id === 'prop.fence').error.code).toBe('HASH_MISMATCH');
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  }, 60_000);
});

describe('scene models', () => {
  it('collide where their collider is, and the farm is walkable', async () => {
    const data = await loadProject(PROJECT, 'farm');
    const host = await WorldHost.create({ data, seed: 1 });
    host.pause();
    const messages: HostToView[] = [];
    host.attachView((message) => messages.push(message));
    const welcome = messages[0] as Welcome;
    expect(welcome.scene.models.length).toBe(data.scene.models!.length);
    const house = welcome.scene.staticBoxes.find((box) => box.id === 'house')!;
    expect(house).toMatchObject({ invisible: true, center: [-6.5, 1.5, -6.5], halfExtents: [3, 1.5, 2.5] });

    const outcomeOf = (x: number, z: number) => {
      const requestId = `walk-${x}-${z}`;
      host.submit({ type: 'MoveTo', actor: 'player', x, z, requestId } as never);
      host.stepTicks(1);
      return host.outcome(requestId);
    };
    expect(outcomeOf(-6.5, -6.5)?.status).toBe('rejected'); // inside the house
    expect(outcomeOf(5, 9)?.status).toBe('accepted'); // open ground beyond the field
    // Through the gap in the fence and into the field.
    host.submit({ type: 'MoveTo', actor: 'player', x: 4.6, z: 4.4 } as never);
    host.stepTicks(1200);
    const player = host.snapshot().actors.find((actor) => actor.id === 'player')!;
    expect(Math.hypot(player.position[0] - 4.6, player.position[2] - 4.4)).toBeLessThan(0.5);
    host.dispose();
  });

  it('refuses a model with a bad reference or a duplicate ID', async () => {
    const data = await loadProject(PROJECT, 'farm');
    const raw = { project: data.project, manifest: data.manifest, artProfiles: Object.fromEntries(data.artProfiles.map((profile) => [profile.id, profile])) };
    const withModels = (models: unknown[]) => ({ ...raw, scene: { ...data.scene, models } });
    expect(() => validateWorldData(withModels([{ id: 'a', asset: 'prop.nothing', position: [0, 0, 0] }]))).toThrow(/unknown asset/);
    expect(() => validateWorldData(withModels([{ id: 'a', asset: 'vrm.vita', position: [0, 0, 0] }]))).toThrow(/not a GLB/);
    expect(() => validateWorldData(withModels([{ id: 'player', asset: 'prop.rock', position: [0, 0, 0] }]))).toThrow(/duplicate ID/);
    expect(() => validateWorldData(withModels([{ id: 'ground', asset: 'prop.rock', position: [0, 0, 0] }]))).toThrow(/duplicate ID/);
  });
});

describe('transactional reload', () => {
  it('swaps in a new world and tells every view', async () => {
    const host = await WorldHost.create({ data: await loadProject(PROJECT, 'm1'), seed: 1 });
    host.pause();
    const messages: HostToView[] = [];
    host.attachView((message) => messages.push(message));
    host.stepTicks(30);
    await host.reload(await loadProject(PROJECT, 'farm'));
    const last = messages.at(-1) as Welcome;
    expect(last.type).toBe('welcome');
    expect(last.scene.id).toBe('farm');
    expect(host.data.scene.id).toBe('farm');
    expect(host.snapshot().actors.map((actor) => actor.id)).toContain('npc-vita');
    host.stepTicks(10);
    expect(host.tick).toBe(40); // the clock goes on through a reload (SPEC §40.10)
    host.dispose();
  });

  it('keeps the clock, the event sequence and the sky through a live edit of the same scene', async () => {
    const data = await loadProject(PROJECT, 'house-tower');
    const host = await WorldHost.create({ data, seed: 1, personaBound: true });
    host.pause();
    host.submit({ type: 'SetTime', time: 21.5, timeScale: 0 } as never);
    host.stepTicks(120);
    const before = host.checkpoint() as { tick: number; eventSeq: number; actionCounter: number };
    const timeBefore = host.snapshot().environment?.time;
    expect(timeBefore).toBeCloseTo(21.5, 5);
    await host.reload(await loadProject(PROJECT, 'house-tower'));
    const after = host.checkpoint() as { tick: number; eventSeq: number; actionCounter: number };
    expect(host.tick).toBe(120);
    expect(after.eventSeq).toBe(before.eventSeq);
    expect(after.actionCounter).toBe(before.actionCounter);
    expect(host.snapshot().environment?.time).toBeCloseTo(21.5, 5);
    host.dispose();
  });

  it('keeps the game clock day and minute through a live edit of a clock-driven scene', async () => {
    const data = await loadProject(PROJECT, 'village');
    const host = await WorldHost.create({ data, seed: 1 });
    host.pause();
    host.stepTicks(180);
    const timeBefore = host.snapshot().session?.packs?.['gameplay.time'] as { day: number; minute: number } | undefined;
    expect(timeBefore).toBeDefined();
    expect(timeBefore!.minute).toBeGreaterThan(360);
    await host.reload(await loadProject(PROJECT, 'village'));
    host.stepTicks(1);
    const timeAfter = host.snapshot().session?.packs?.['gameplay.time'] as { day: number; minute: number } | undefined;
    expect(timeAfter?.day).toBe(timeBefore!.day);
    expect(timeAfter?.minute).toBeGreaterThanOrEqual(timeBefore!.minute);
    host.dispose();
  });

  it('leaves the running world untouched when the new one cannot be built', async () => {
    const data = await loadProject(PROJECT, 'm1');
    const host = await WorldHost.create({ data, seed: 1 });
    host.pause();
    const messages: HostToView[] = [];
    host.attachView((message) => messages.push(message));
    host.submit({ type: 'Input', keys: ['forward'] } as never);
    host.stepTicks(60);
    const before = JSON.stringify(host.snapshot());
    const count = messages.length;

    const broken = { ...data, scene: { ...data.scene, entities: [...data.scene.entities, { id: 'bad', components: { transform: { position: 'nowhere' } } }] } };
    await expect(host.reload(broken as never)).rejects.toThrow();
    expect(JSON.stringify(host.snapshot())).toBe(before);
    expect(host.data).toBe(data);
    expect(messages.length).toBe(count);

    host.stepTicks(60); // it still runs, and movement carries on
    expect(JSON.stringify(host.snapshot())).not.toBe(before);
    host.dispose();
  });
});
