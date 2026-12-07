/**
 * Generates the default multi-unit YuriOS House Tower scene (SPEC §40.7).
 *
 * Uses the `new-york` Manhattan dusk preset by default with N residential floors × M units,
 * each furnished with TRELLIS (MIT) + CC0 starter props and semantic home anchors (`bed`,
 * `window`, `desk`, `seat`, `door`), plus lift stops on every residential floor.
 *
 * Usage:
 *   node tools/make-house-tower.ts examples/m0-fixture [--scene house-tower] [--world new-york]
 *     [--theme manhattan-dusk] [--floors 2] [--units-per-floor 4] [--min-units 8] [--dry-run]
 */
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { buildTowerScene, writeTowerScene, type CityThemeId } from './tower-builder.ts';

function arg(name: string, fallback?: string): string | undefined {
  const index = process.argv.indexOf(`--${name}`);
  return index >= 0 && index + 1 < process.argv.length ? process.argv[index + 1] : fallback;
}

const projectDir = resolve(process.argv[2] ?? 'examples/m0-fixture');
const outDirArg = arg('out-dir');
const outDir = outDirArg ? resolve(outDirArg) : projectDir;
const sceneId = arg('scene', 'house-tower')!;
const worldId = arg('world', 'new-york')!;
const theme = (arg('theme', 'manhattan-dusk')!) as CityThemeId;
const residentialFloors = Number(arg('floors', '2'));
const unitsPerFloor = Number(arg('units-per-floor', '4'));
const minUnits = Number(arg('min-units', '8'));
const storeysArg = arg('storeys');
const homeStoreyArg = arg('home-storey');
const dryRun = process.argv.includes('--dry-run');

const built = await buildTowerScene({
  projectDir,
  sceneId,
  worldId,
  theme,
  ...(storeysArg !== undefined ? { storeys: Number(storeysArg) } : {}),
  ...(homeStoreyArg !== undefined ? { homeStorey: Number(homeStoreyArg) } : {}),
  residentialFloors,
  unitsPerFloor,
  minUnits,
  includeDefaultNpc: false,
  leaveOutMissing: true,
});

if (outDir === projectDir) {
  const result = await writeTowerScene(projectDir, built, dryRun);
  console.log(JSON.stringify({
    sceneId,
    worldId,
    theme,
    units: built.counts.units,
    liftStops: built.counts.liftStops,
    models: built.counts.models,
    valid: result.valid,
    problems: result.problems,
    changed: result.changed,
  }));
  if (!result.valid) {
    process.exitCode = 1;
  }
} else {
  // Library-backed world project: write scene, profile, and merged materials into outDir.
  const projectPath = join(outDir, 'project.json');
  const project = JSON.parse(await readFile(projectPath, 'utf8')) as {
    materials?: Record<string, unknown>;
    scenes: Record<string, string>;
    artProfiles: Record<string, string>;
  };
  project.materials = { ...project.materials, ...built.materials };
  project.scenes = { ...project.scenes, [sceneId]: `scenes/${sceneId}.scene.json` };
  project.artProfiles = { ...project.artProfiles, [built.profileId]: `profiles/${built.profileId}.json` };
  if (!dryRun) {
    await mkdir(dirname(join(outDir, `scenes/${sceneId}.scene.json`)), { recursive: true });
    await mkdir(dirname(join(outDir, `profiles/${built.profileId}.json`)), { recursive: true });
    await writeFile(projectPath, `${JSON.stringify(project, null, 2)}\n`);
    await writeFile(join(outDir, `scenes/${sceneId}.scene.json`), `${JSON.stringify(built.scene, null, 2)}\n`);
    await writeFile(join(outDir, `profiles/${built.profileId}.json`), `${JSON.stringify(built.profile, null, 2)}\n`);
  }
  console.log(JSON.stringify({
    sceneId,
    worldId,
    theme,
    units: built.counts.units,
    liftStops: built.counts.liftStops,
    models: built.counts.models,
    valid: true,
    problems: [],
    changed: [`scenes/${sceneId}.scene.json`],
  }));
}
