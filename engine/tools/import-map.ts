/**
 * Imports a piece of the real world into a project, once: `npm run yuri3d -- map <dir> --id <id>
 * --lat <lat> --lon <lon> --radius <m>`. Downloads OpenFreeMap vector tiles and Terrain Tiles
 * elevation, keeps them in `.yuri3d/cache/tiles` so a re-import is offline, and writes
 * `worlds/<id>/` with its entry in project.json. `--scene <name>` also makes a scene that stands on
 * it, with a player at the nearest street to the middle.
 */
import { mkdir, readFile, rename, rm, stat, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { Backups } from '@yuri3d/authoring';
import { formatJson, WorldChunk } from '@yuri3d/schema';
import { Heightfield } from '@yuri3d/world';
import { ImportError, importWorld } from '@yuri3d/world-import';

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    id: { type: 'string' },
    name: { type: 'string' },
    lat: { type: 'string' },
    lon: { type: 'string' },
    radius: { type: 'string' },
    spacing: { type: 'string' },
    'cell-size': { type: 'string' },
    seed: { type: 'string' },
    scene: { type: 'string' },
    avatar: { type: 'string' },
    'no-cache': { type: 'boolean', default: false },
    'dry-run': { type: 'boolean', default: false },
    json: { type: 'boolean', default: false },
  },
});

const fail = (message: string, code = 2): never => {
  console.error(message);
  process.exit(code);
};

const projectDir = resolve(positionals[0] ?? '.');
const id = values.id ?? fail('map needs --id, the name the world is kept under, such as hallstatt');
if (!/^[a-z0-9][a-z0-9-]*$/.test(id)) fail('The world ID may have lower-case letters, digits and dashes');
const number = (name: string, value: string | undefined, min: number, max: number): number => {
  const n = Number(value);
  if (value === undefined || !Number.isFinite(n) || n < min || n > max) fail(`--${name} must be a number from ${min} to ${max}`);
  return n;
};
const lat = number('lat', values.lat, -85, 85);
const lon = number('lon', values.lon, -180, 180);
const radius = number('radius', values.radius ?? '600', 50, 10000);
const sceneName = values.scene;
if (sceneName && !/^[a-z0-9][a-z0-9-]*$/.test(sceneName)) fail('The scene name may have lower-case letters, digits and dashes');

const projectPath = join(projectDir, 'project.json');
const projectText = await readFile(projectPath, 'utf8').catch(() => fail(`There is no project at ${projectDir}`, 1));
const project = JSON.parse(projectText) as { worlds?: Record<string, string>; scenes: Record<string, string>; [key: string]: unknown };
if (sceneName && project.scenes[sceneName] && !project.scenes[sceneName]!.includes(`${sceneName}.scene.json`)) fail(`The project already has a scene ${sceneName}`, 1);

let result;
try {
  result = await importWorld({
    id,
    name: values.name ?? id,
    lat,
    lon,
    radius,
    ...(values.spacing ? { spacing: number('spacing', values.spacing, 0.5, 50) } : {}),
    ...(values['cell-size'] ? { cellSize: number('cell-size', values['cell-size'], 0.25, 50) } : {}),
    ...(values.seed ? { seed: number('seed', values.seed, 0, 2 ** 31) } : {}),
    cacheDir: values['no-cache'] ? null : join(projectDir, '.yuri3d/cache/tiles'),
    log: values.json ? () => {} : (message) => console.log(message),
  });
} catch (error) {
  if (error instanceof ImportError) fail(error.message, 1);
  throw error;
}

const folder = join(projectDir, 'worlds', id);
const bytes = [...result.files.values()].reduce((total, file) => total + file.byteLength, 0);
const summary = { world: id, folder: `worlds/${id}`, bytes, counts: result.world.counts, warnings: result.warnings };
if (values['dry-run']) {
  console.log(values.json ? JSON.stringify({ ...summary, dryRun: true }, null, 2) : `Would write worlds/${id}/ (${(bytes / 1024 / 1024).toFixed(1)} MB) and change project.json. Nothing was written.`);
  process.exit(0);
}

// A world imported before is kept whole in this session's backup folder, then replaced.
const backups = new Backups(projectDir);
if (await stat(folder).catch(() => null)) {
  const kept = join(backups.folder, 'worlds', id);
  await mkdir(dirname(kept), { recursive: true });
  await rename(folder, kept);
}
const staging = `${folder}.part`;
await rm(staging, { recursive: true, force: true });
for (const [path, contents] of result.files) {
  await mkdir(dirname(join(staging, path)), { recursive: true });
  await writeFile(join(staging, path), contents);
}
await writeFile(join(staging, 'world.json'), formatJson(result.world));
await rename(staging, folder);

project.worlds = { ...(project.worlds ?? {}), [id]: `worlds/${id}/world.json` };

// A scene to start from: the player on the street nearest the middle.
if (sceneName) {
  let spawn: [number, number] = [0, 0];
  let best = Infinity;
  for (const [path, contents] of result.files) {
    if (!path.startsWith('chunks/')) continue;
    const chunk = JSON.parse(new TextDecoder().decode(contents)) as WorldChunk;
    for (const road of chunk.roads) {
      if (road.bridge || road.kind === 'rail' || road.kind === 'tram' || road.kind === 'steps') continue;
      for (let i = 0; i + 1 < road.points.length; i += 2) {
        const d = Math.hypot(road.points[i]!, road.points[i + 1]!);
        if (d < best) {
          best = d;
          spawn = [road.points[i]!, road.points[i + 1]!];
        }
      }
    }
  }
  const ground = Heightfield.fromWorld(result.world, result.files.get('terrain.bin')!);
  const scenePath = `scenes/${sceneName}.scene.json`;
  const scene = {
    schemaVersion: 1,
    id: sceneName,
    controlled: 'player',
    camera: 'thirdPerson',
    cameras: ['thirdPerson', 'firstPerson', 'lifeSim'],
    world: { id },
    environment: { time: 10, weather: 'clear', timeScale: 1, cycle: true },
    staticBoxes: [],
    entities: [{ id: 'player', components: { transform: { position: [spawn[0], Math.round((ground.sample(spawn[0], spawn[1]) + 0.05) * 100) / 100, spawn[1]], yaw: 0 }, avatar: { asset: values.avatar ?? 'vrm.victoria' } } }],
  };
  const sceneFile = join(projectDir, scenePath);
  await backups.keep(sceneFile);
  await mkdir(dirname(sceneFile), { recursive: true });
  await writeFile(sceneFile, formatJson(scene));
  project.scenes = { ...project.scenes, [sceneName]: scenePath };
}
await backups.keep(projectPath, projectText);
await writeFile(projectPath, formatJson(project));

console.log(values.json ? JSON.stringify(summary, null, 2)
  : `Wrote worlds/${id}/ (${(bytes / 1024 / 1024).toFixed(1)} MB)${sceneName ? ` and scenes/${sceneName}.scene.json` : ''}.\n${result.world.sources.map((source) => `Data: ${source.attribution}. ${source.license}`).join('\n')}`);
for (const warning of result.warnings) console.warn(`Warning: ${warning}`);
