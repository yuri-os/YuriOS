import { execFileSync, spawnSync } from 'node:child_process';
import { copyFixture } from '../support/fixture.ts';
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { BACKUP_DIR, Backups, ProjectEditor, scaffoldProject, validateProject } from '@yuri3d/authoring';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { afterEach, describe, expect, it } from 'vitest';

const REPO = resolve(import.meta.dirname, '../..');
const FIXTURE = resolve(REPO, 'examples/m0-fixture');
const cleanups: (() => Promise<void> | void)[] = [];
afterEach(async () => {
  for (const cleanup of cleanups.splice(0)) await cleanup();
});

/** A throwaway copy of the project without its large binaries. */
async function copy(filter: (source: string) => boolean = (source) => !/\.(vrm|vrma|glb|png)$/.test(source)) {
  const dir = await copyFixture('yuri3d-safety-', filter);
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  return dir;
}
const bumped = (text: string, key = 'schemaVersion', to = 2) => text.replace(`"${key}": 1`, `"${key}": ${to}`);

describe('files from a newer engine', () => {
  it('are refused by name, with what to do, for a project, a scene and an asset manifest', async () => {
    const dir = await copy();
    const project = join(dir, 'project.json');
    const original = await readFile(project, 'utf8');
    await writeFile(project, bumped(original));
    await expect(loadProject(dir, 'farm')).rejects.toMatchObject({ code: 'NEWER_FORMAT', message: expect.stringMatching(/^This project is in format 2, from a newer version of the engine, which reads format 1\. It was not opened or changed\. Update the engine/) });
    await writeFile(project, original);

    const scene = join(dir, 'scenes/house.scene.json');
    await writeFile(scene, bumped(await readFile(scene, 'utf8')));
    await expect(loadProject(dir, 'house')).rejects.toMatchObject({ code: 'NEWER_FORMAT', message: expect.stringContaining('This scene is in format 2') });
    // Checking the project builds every scene, the high-rise with all of Hong Kong.
    const report = await validateProject(dir);
    expect(report.problems).toContainEqual({ file: 'scenes/house.scene.json', message: expect.stringContaining('newer version of the engine') });
  }, 60_000);

  it('a newer save is refused as from the future, even with fields this engine does not know', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE, 'farm'), seed: 1 });
    cleanups.push(() => host.dispose());
    const save = host.checkpoint();
    await expect(host.restore({ ...save, formatVersion: 2, weather: 'rain' })).rejects.toMatchObject({ code: 'FUTURE_SAVE', message: expect.stringContaining('This save is in format 2') });
  });

  it('a newer asset manifest is not written over by an import, even a dry one', async () => {
    const dir = await copy(() => true);
    const manifest = join(dir, 'assets/manifest.json');
    const newer = bumped(await readFile(manifest, 'utf8'));
    await writeFile(manifest, newer);
    for (const args of [[], ['--dry-run']]) {
      const run = spawnSync(process.execPath, ['tools/import-assets.ts', dir, ...args], { cwd: REPO, encoding: 'utf8' });
      expect(run.status).toBe(1);
      expect(run.stderr).toContain('from a newer version of the engine');
    }
    expect(await readFile(manifest, 'utf8')).toBe(newer);
    expect(await readdir(dir)).not.toContain('.yuri3d');
  }, 60_000);
});

describe('dry runs', () => {
  it('new reports the assets it would copy and writes nothing', async () => {
    const root = await mkdtemp(join(tmpdir(), 'yuri3d-dry-'));
    cleanups.push(() => rm(root, { recursive: true, force: true }));
    const plan = await scaffoldProject({ template: 'cozy', target: join(root, 'room'), templatesDir: resolve(REPO, 'templates'), kitDir: FIXTURE, dryRun: true });
    expect(plan).toMatchObject({ dryRun: true, validation: null, id: 'room' });
    expect(plan.assets).toContain('vrm.vita');
    expect(plan.bytes).toBeGreaterThan(10_000_000);
    expect(await readdir(root)).toEqual([]);
  });

  it('build lists the package and writes nothing, and never empties a folder that is not an earlier build', async () => {
    const out = await mkdtemp(join(tmpdir(), 'yuri3d-out-'));
    cleanups.push(() => rm(out, { recursive: true, force: true }));
    const dry = execFileSync(process.execPath, ['tools/build-game.ts', 'examples/m0-fixture', 'cozy-room', out, '--dry-run'], { cwd: REPO, encoding: 'utf8' });
    expect(dry).toMatch(/Would build cozy-room .* with 5 assets/);
    expect(dry).toContain('vrm.vita');
    expect(await readdir(out)).toEqual([]);

    await writeFile(join(out, 'thesis.txt'), 'mine');
    const refused = spawnSync(process.execPath, ['tools/build-game.ts', 'examples/m0-fixture', 'cozy-room', out], { cwd: REPO, encoding: 'utf8' });
    expect(refused.status).toBe(1);
    expect(refused.stderr).toContain('is not an earlier build, so it was left alone');
    expect(await readdir(out)).toEqual(['thesis.txt']);
  }, 60_000);

  it('import reports what would change and writes nothing', async () => {
    const dir = await copy(() => true);
    const before = await readFile(join(dir, 'assets/manifest.json'), 'utf8');
    const dry = execFileSync(process.execPath, ['tools/import-assets.ts', dir, '--dry-run'], { cwd: REPO, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    expect(dry).toMatch(/Would write \d+ assets to the manifest: 0 new, 0 changed, 0 removed\./);
    expect(await readFile(join(dir, 'assets/manifest.json'), 'utf8')).toBe(before);
    expect(await readdir(dir)).not.toContain('.yuri3d');
  }, 60_000);
});

describe('backups', () => {
  it('keep each file as it was before its first change in a session, and survive undo', async () => {
    const dir = await copy();
    const host = await WorldHost.create({ data: await loadProject(dir, 'farm'), seed: 1 });
    host.pause();
    cleanups.push(() => host.dispose());
    const backups = new Backups(dir);
    const editor = new ProjectEditor({ projectDir: dir, sceneName: 'farm', world: host, backups });
    const scenePath = join(dir, 'scenes/farm.scene.json');
    const original = await readFile(scenePath, 'utf8');
    const move = (position: number[]) => editor.run({ action: 'apply', edits: [{ ops: [{ op: 'set', path: 'models/#house/position', value: position }] }] });
    await move([5, 0, 5]);
    await move([6, 0, 6]);
    await editor.run({ action: 'undo' });

    const kept = join(backups.folder, 'scenes/farm.scene.json');
    expect(await readFile(kept, 'utf8')).toBe(original);
    expect(backups.folder.startsWith(join(dir, BACKUP_DIR))).toBe(true);
    // One folder for the session, holding only the file that changed.
    expect(await readdir(join(dir, BACKUP_DIR))).toHaveLength(1);
    expect(await readdir(backups.folder)).toEqual(['scenes']);
  });

  it('keep only the newest twenty sessions', async () => {
    const dir = await copy();
    const root = join(dir, BACKUP_DIR);
    for (let day = 1; day <= 22; day += 1) await mkdir(join(root, `2026-10-${String(day).padStart(2, '0')}T00-00-00-000Z`), { recursive: true });
    await new Backups(dir, new Date('2026-11-05T00:00:00Z')).keep(join(dir, 'project.json'));
    const sessions = (await readdir(root)).sort();
    expect(sessions).toHaveLength(20);
    expect(sessions[0]).toBe('2026-10-04T00-00-00-000Z');
    expect(sessions.at(-1)).toBe('2026-11-05T00-00-00-000Z');
  });
});
