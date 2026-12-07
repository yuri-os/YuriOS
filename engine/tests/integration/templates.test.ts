import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { listTemplates, scaffoldProject, validateProject } from '@yuri3d/authoring';
import { WorldHost, runScenario } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';

const REPO = resolve(import.meta.dirname, '../..');
const TEMPLATES = resolve(REPO, 'templates');
const KIT = resolve(REPO, 'examples/m0-fixture');
let root: string;

beforeAll(() => {
  root = mkdtempSync(join(tmpdir(), 'yuri3d-templates-'));
});
afterAll(() => rmSync(root, { recursive: true, force: true }));

describe('templates', () => {
  it('offers one for each genre', async () => {
    expect((await listTemplates(TEMPLATES)).map((template) => template.id)).toEqual(['anime-life-sim', 'cozy', 'dating-sim', 'survival-horror']);
  });

  for (const id of ['anime-life-sim', 'survival-horror', 'dating-sim', 'cozy']) {
    it(`makes a ${id} project that validates and plays its scenario`, async () => {
      const made = await scaffoldProject({ template: id, target: join(root, `my-${id}`), templatesDir: TEMPLATES, kitDir: KIT, name: 'My game' });
      expect(made.validation?.ok).toBe(true);
      expect(made.id).toBe(`my-${id}`);
      const project = JSON.parse(readFileSync(join(made.dir, 'project.json'), 'utf8'));
      expect(project.name).toBe('My game');
      expect(readdirSync(made.dir)).not.toContain('template.json');
      // Every asset copied has its provenance with it, and nothing else from the kit came along.
      const sources = JSON.parse(readFileSync(join(made.dir, 'assets/sources.json'), 'utf8')) as { id: string }[];
      expect(sources.map((source) => source.id).sort()).toEqual([...made.assets].sort());
      expect(readFileSync(join(made.dir, 'assets/CREDITS.md'), 'utf8')).toContain('Asset credits');

      const scenario = JSON.parse(readFileSync(join(made.dir, 'scenarios', `${made.template.scenario}.scenario.json`), 'utf8')) as { scene: string };
      const host = await WorldHost.create({ data: await loadProject(made.dir, scenario.scene) });
      const report = await runScenario(host, scenario);
      host.dispose();
      expect(report.steps.filter((step) => !step.ok)).toEqual([]);
      expect(report.ok).toBe(true);
    }, 120_000);
  }

  it('gives the life-sim project the whole material library, so its textures can be painted with', async () => {
    const made = await scaffoldProject({ template: 'anime-life-sim', target: join(root, 'painted'), templatesDir: TEMPLATES, kitDir: KIT });
    expect(made.assets).toEqual(expect.arrayContaining(['texture.plaster', 'texture.brick', 'vrm.victoria', 'clip.walk']));
    expect(made.assets).not.toContain('vrm.avatar-sample-d');
  });

  it('refuses a folder that has files in it, and leaves it as it was', async () => {
    const target = join(root, 'taken');
    mkdirSync(target);
    writeFileSync(join(target, 'notes.txt'), 'mine');
    await expect(scaffoldProject({ template: 'cozy', target, templatesDir: TEMPLATES, kitDir: KIT })).rejects.toMatchObject({ code: 'TARGET_NOT_EMPTY' });
    expect(readdirSync(target)).toEqual(['notes.txt']);
    await expect(scaffoldProject({ template: 'racing', target: join(root, 'racing'), templatesDir: TEMPLATES, kitDir: KIT })).rejects.toMatchObject({ code: 'UNKNOWN_TEMPLATE' });
    expect(readdirSync(root).filter((name) => name.includes('partial'))).toEqual([]);
  });
});

describe('validating a project', () => {
  it('lists every problem at once: a missing file, a changed file, a broken scene and a scenario for no scene', async () => {
    const made = await scaffoldProject({ template: 'survival-horror', target: join(root, 'broken'), templatesDir: TEMPLATES, kitDir: KIT });
    const manifest = JSON.parse(readFileSync(join(made.dir, 'assets/manifest.json'), 'utf8')) as { assets: { id: string; uri: string }[] };
    const uri = (id: string) => manifest.assets.find((asset) => asset.id === id)!.uri;
    rmSync(join(made.dir, uri('prop.key')));
    writeFileSync(join(made.dir, uri('prop.ammo')), 'not a model');
    const scenePath = join(made.dir, 'scenes/horror-room.scene.json');
    writeFileSync(scenePath, readFileSync(scenePath, 'utf8').replace('"controlled": "player"', '"controlled": "nobody"'));
    writeFileSync(join(made.dir, 'scenarios/stray.scenario.json'), JSON.stringify({ schemaVersion: 1, id: 'stray', scene: 'attic', seed: 1, steps: [{ do: 'ticks', count: 1 }] }));

    const report = await validateProject(made.dir);
    expect(report.ok).toBe(false);
    const messages = report.problems.map((problem) => `${problem.file}: ${problem.message}`);
    expect(messages).toEqual(expect.arrayContaining([
      expect.stringMatching(/^scenes\/horror-room\.scene\.json: .*unknown entity nobody/),
      expect.stringMatching(/^assets\/manifest\.json: prop\.key is missing/),
      expect.stringMatching(/ammo.*: prop\.ammo is not the file the manifest names/),
      expect.stringMatching(/^scenarios\/stray\.scenario\.json: It plays scene attic, which the project does not have/),
    ]));
    // The broken scene's own scenario is not reported a second time.
    expect(messages.filter((message) => message.includes('horror-room.scenario'))).toEqual([]);
  });

  // Every scene is built, the high-rise with all of Hong Kong's 1,579 chunk files.
  it('checks the fixture with all its scenes', async () => {
    const report = await validateProject(KIT);
    expect(report.problems).toEqual([]);
    expect(report.scenes.length).toBeGreaterThanOrEqual(13);
  }, 60_000);
});
