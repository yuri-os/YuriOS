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
import { resolve } from 'node:path';
import { buildTowerScene, writeTowerScene, type CityThemeId } from './tower-builder.ts';

function arg(name: string, fallback?: string): string | undefined {
  const index = process.argv.indexOf(`--${name}`);
  return index >= 0 && index + 1 < process.argv.length ? process.argv[index + 1] : fallback;
}

const projectDir = resolve(process.argv[2] ?? 'examples/m0-fixture');
const sceneId = arg('scene', 'house-tower')!;
const worldId = arg('world', 'new-york')!;
const theme = (arg('theme', 'manhattan-dusk')!) as CityThemeId;
const residentialFloors = Number(arg('floors', '2'));
const unitsPerFloor = Number(arg('units-per-floor', '4'));
const minUnits = Number(arg('min-units', '8'));
const dryRun = process.argv.includes('--dry-run');

const built = await buildTowerScene({
  projectDir,
  sceneId,
  worldId,
  theme,
  residentialFloors,
  unitsPerFloor,
  minUnits,
  includeDefaultNpc: false,
  leaveOutMissing: true,
});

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
