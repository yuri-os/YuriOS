import { cp, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createYuriOSHostBridge } from '@yuri3d/adapter-host-yurios';
import { Backups, ProjectEditor } from '@yuri3d/authoring';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { EngineToHost } from '@yuri3d/schema';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const tempDirs: string[] = [];

afterEach(async () => {
  while (tempDirs.length) {
    const dir = tempDirs.pop()!;
    await rm(dir, { recursive: true, force: true });
  }
});

async function makeLibraryBackedProject(): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), 'yuri3d-p5-live-'));
  tempDirs.push(dir);
  const libProj = JSON.parse(await readFile(join(FIXTURE, 'project.json'), 'utf8')) as Record<string, unknown>;
  const scenes = libProj['scenes'] as Record<string, string>;
  const plotRel = scenes['plot']!;
  await cp(join(FIXTURE, plotRel), join(dir, plotRel), { recursive: true });
  const proj = {
    schemaVersion: 1,
    id: 'p5-live-test',
    name: 'P5 Live Test',
    entryScene: 'plot',
    scenes: { plot: plotRel },
    assetManifest: 'assets/manifest.json',
    artProfile: libProj['artProfile'],
    artProfiles: libProj['artProfiles'],
    materials: libProj['materials'],
    seed: 1,
  };
  await writeFile(join(dir, 'project.json'), JSON.stringify(proj, null, 2) + '\n', 'utf8');
  return dir;
}

describe('P5 live authoring with libraryDir, undo, displaced lifecycle, and manifest reload (SPEC §40.10)', () => {
  it('builds a room, places furniture with undo/redo, rejects bad patches, and emits displaced lifecycle', async () => {
    const projectDir = await makeLibraryBackedProject();
    const data = await loadProject(projectDir, 'plot', undefined, { libraryDir: FIXTURE });
    const host = await WorldHost.create({ data, assetBase: '/world/', personaBound: true });
    const editor = new ProjectEditor({
      projectDir,
      sceneName: 'plot',
      libraryDir: FIXTURE,
      world: host,
      backups: new Backups(projectDir),
    });

    let reloadedManifestCount = 0;
    const bridge = createYuriOSHostBridge({
      host,
      statusIntervalMs: 0,
      reloadManifest: async () => {
        reloadedManifestCount += 1;
        const fresh = await loadProject(projectDir, 'plot', undefined, { libraryDir: FIXTURE });
        host.useManifest(fresh.manifest);
      },
    });
    const events: EngineToHost[] = [];
    const conn = bridge.attach((msg) => events.push(msg));

    // Add a resident standing at (4, 0, 4), where we will build a wall right through her.
    conn.receive({
      type: 'resident.add',
      actorId: 'iris',
      characterId: 'iris',
      name: 'Iris',
      driver: 'external',
    });
    host.teleportActor('iris', [4, 0.02, 4], 0);
    events.length = 0;

    // 1. Build a room whose wall passes through x=4 (z=2..6) -> should displace iris!
    const roomRes = await editor.run({
      action: 'apply',
      build: [{ op: 'room', id: 'annex', min: [4, 2], max: [8, 6] }],
    });
    expect(roomRes.changes?.length).toBeGreaterThan(0);
    expect(roomRes.history.undo.length).toBe(1);
    expect(events.some((e) => e.type === 'lifecycle' && e.kind === 'scene_changed')).toBe(true);
    expect(events.some((e) => e.type === 'lifecycle' && e.kind === 'displaced' && e.actorId === 'iris')).toBe(true);

    // Iris is still present in the reloaded live world at a safe unobstructed position.
    const irisAfter = host.snapshot().actors.find((a) => a.id === 'iris');
    expect(irisAfter).toBeDefined();
    expect(Math.hypot(irisAfter!.position[0] - 4, irisAfter!.position[2] - 4)).toBeGreaterThan(0.2);

    // 2. Furnish with a model from the shared libraryDir manifest.
    const anyGlb = data.manifest.assets.find((a) => a.kind === 'glb' && a.model);
    expect(anyGlb).toBeDefined();
    const furnishRes = await editor.run({
      action: 'apply',
      build: [{ op: 'place', asset: anyGlb!.id, at: [6, 0.05, 4] }],
    });
    expect(furnishRes.built?.length).toBe(1);
    expect(host.data.scene.models?.some((m) => m.id === furnishRes.built![0])).toBe(true);

    // 3. Invalid patch fails cleanly and leaves live world + undo stack intact.
    await expect(
      editor.run({
        action: 'apply',
        build: [{ op: 'place', asset: 'prop.does-not-exist-anywhere', at: [6, 0, 4] }],
      }),
    ).rejects.toThrow();
    expect(host.data.scene.models?.some((m) => m.id === furnishRes.built![0])).toBe(true);

    // 4. Undo removes the placed furniture, redo puts it back.
    const undoRes = await editor.run({ action: 'undo' });
    expect(undoRes.history.redo.length).toBe(1);
    expect(host.data.scene.models?.some((m) => m.id === furnishRes.built![0])).toBe(false);

    const redoRes = await editor.run({ action: 'redo' });
    expect(redoRes.history.redo.length).toBe(0);
    expect(host.data.scene.models?.some((m) => m.id === furnishRes.built![0])).toBe(true);

    // 5. host-v1 manifest.reload triggers reloadManifest without restarting the world.
    conn.receive({ type: 'manifest.reload' });
    await new Promise((r) => setTimeout(r, 20));
    expect(reloadedManifestCount).toBe(1);

    conn.detach();
    bridge.dispose();
    host.dispose();
  });
});
