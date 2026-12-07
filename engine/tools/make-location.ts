/**
 * One-command location generator: imports a real-world city or landmark from OpenFreeMap + Terrain
 * Tiles (reusing an existing world folder unless `--reimport` is passed) and creates a polished,
 * themed scene — either street-level or with a furnished high-rise tower placed automatically on a
 * scenic flat waterfront/avenue site.
 *
 * Examples:
 *   npm run yuri3d -- location examples/m0-fixture --list
 *   npm run yuri3d -- location examples/m0-fixture --preset new-york --tower
 *   npm run yuri3d -- location examples/m0-fixture --preset seoul --tower
 *   npm run yuri3d -- location examples/m0-fixture --id paris --lat 48.8584 --lon 2.2945 --radius 1200 --theme coastal-sunset
 */
import { mkdir, readFile, rename, rm, stat, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { Backups, validateProject } from '@yuri3d/authoring';
import { formatJson, type WorldChunk } from '@yuri3d/schema';
import { Heightfield } from '@yuri3d/world';
import { ImportError, importWorld } from '@yuri3d/world-import';
import { CITY_THEMES, buildTowerScene, writeTowerScene, type CityThemeId } from './tower-builder.ts';

export interface LocationPreset {
  id: string;
  name: string;
  description: string;
  lat: number;
  lon: number;
  radius: number;
  viewDistance: number;
  theme: CityThemeId;
  storeys: number;
  homeStorey: number;
}

export const LOCATION_PRESETS: Record<string, LocationPreset> = {
  'hong-kong': {
    id: 'hong-kong',
    name: 'Hong Kong, Victoria Harbour',
    description: 'Tsim Sha Tsui waterfront looking across Victoria Harbour toward Central skyline',
    lat: 22.2875,
    lon: 114.165,
    radius: 2500,
    viewDistance: 2200,
    theme: 'kowloon-night',
    storeys: 34,
    homeStorey: 30,
  },
  'new-york': {
    id: 'new-york',
    name: 'New York, Lower Manhattan',
    description: 'Hudson River waterfront and Financial District skyscraper skyline at golden-blue dusk',
    lat: 40.7061,
    lon: -74.0145,
    radius: 1800,
    viewDistance: 2000,
    theme: 'manhattan-dusk',
    storeys: 40,
    homeStorey: 36,
  },
  'new-york-midtown': {
    id: 'new-york-midtown',
    name: 'New York, Midtown & Central Park',
    description: 'Central Park South overlooking green parkland and Midtown skyscrapers',
    lat: 40.7644,
    lon: -73.9735,
    radius: 1600,
    viewDistance: 1900,
    theme: 'manhattan-dusk',
    storeys: 42,
    homeStorey: 38,
  },
  seoul: {
    id: 'seoul',
    name: 'Seoul, Yeouido & Han River',
    description: 'Yeouido waterfront and Han River parks facing the illuminated Seoul skyline',
    lat: 37.5263,
    lon: 126.9336,
    radius: 2000,
    viewDistance: 2200,
    theme: 'seoul-neon',
    storeys: 36,
    homeStorey: 32,
  },
  'seoul-gangnam': {
    id: 'seoul-gangnam',
    name: 'Seoul, Jamsil & Seokchon Lake',
    description: 'Jamsil lakefront and modern Gangnam high-rise district at night',
    lat: 37.5125,
    lon: 127.1025,
    radius: 1800,
    viewDistance: 2000,
    theme: 'seoul-neon',
    storeys: 38,
    homeStorey: 34,
  },
  tokyo: {
    id: 'tokyo',
    name: 'Tokyo, Minato & Tokyo Bay',
    description: 'Rain-slicked Tokyo Bay waterfront reflecting neon towers',
    lat: 35.6305,
    lon: 139.7765,
    radius: 1800,
    viewDistance: 2000,
    theme: 'tokyo-rain',
    storeys: 34,
    homeStorey: 30,
  },
  hallstatt: {
    id: 'hallstatt',
    name: 'Hallstatt, Austria',
    description: 'Alpine lakeside village surrounded by steep mountains and spruce forests',
    lat: 47.5622,
    lon: 13.6493,
    radius: 500,
    viewDistance: 1200,
    theme: 'coastal-sunset',
    storeys: 12,
    homeStorey: 8,
  },
};

export function resolveLocationSpec(args: {
  preset?: string;
  id?: string;
  name?: string;
  lat?: string;
  lon?: string;
  radius?: string;
  theme?: string;
  scene?: string;
  storeys?: string;
}): {
  worldId: string;
  sceneId: string;
  name: string;
  lat: number;
  lon: number;
  radius: number;
  viewDistance: number;
  theme: CityThemeId;
  storeys: number;
  homeStorey: number;
} {
  const base = args.preset ? LOCATION_PRESETS[args.preset] : undefined;
  if (args.preset && !base) {
    throw new Error(`Unknown preset "${args.preset}". Available presets: ${Object.keys(LOCATION_PRESETS).join(', ')}`);
  }
  const worldId = args.id ?? base?.id;
  if (!worldId || !/^[a-z0-9][a-z0-9-]*$/.test(worldId)) {
    throw new Error('Specify --preset <name> or --id <slug> (lower-case letters, digits and dashes)');
  }
  const sceneId = args.scene ?? worldId;
  if (!/^[a-z0-9][a-z0-9-]*$/.test(sceneId)) {
    throw new Error('The scene name may have lower-case letters, digits and dashes');
  }
  const lat = args.lat !== undefined ? Number(args.lat) : base?.lat;
  const lon = args.lon !== undefined ? Number(args.lon) : base?.lon;
  if (lat === undefined || !Number.isFinite(lat) || lat < -85 || lat > 85) throw new Error('Specify a valid --lat (-85..85) or --preset');
  if (lon === undefined || !Number.isFinite(lon) || lon < -180 || lon > 180) throw new Error('Specify a valid --lon (-180..180) or --preset');
  const radius = args.radius !== undefined ? Number(args.radius) : (base?.radius ?? 1500);
  if (!Number.isFinite(radius) || radius < 50 || radius > 10000) throw new Error('--radius must be from 50 to 10000');

  const themeId = (args.theme ?? base?.theme ?? 'seoul-neon') as CityThemeId;
  if (!(themeId in CITY_THEMES)) {
    throw new Error(`Unknown theme "${themeId}". Available themes: ${Object.keys(CITY_THEMES).join(', ')}`);
  }
  const storeys = args.storeys !== undefined ? Math.max(8, Math.min(80, Math.round(Number(args.storeys)))) : (base?.storeys ?? 34);
  const homeStorey = Math.max(4, storeys - 4);
  return {
    worldId,
    sceneId,
    name: args.name ?? base?.name ?? worldId,
    lat,
    lon,
    radius,
    viewDistance: base?.viewDistance ?? Math.min(2600, Math.round(radius * 1.1)),
    theme: themeId,
    storeys,
    homeStorey,
  };
}

async function main(): Promise<void> {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      list: { type: 'boolean', default: false },
      preset: { type: 'string' },
      id: { type: 'string' },
      name: { type: 'string' },
      lat: { type: 'string' },
      lon: { type: 'string' },
      radius: { type: 'string' },
      scene: { type: 'string' },
      theme: { type: 'string' },
      storeys: { type: 'string' },
      avatar: { type: 'string' },
      tower: { type: 'boolean', default: false },
      reimport: { type: 'boolean', default: false },
      'no-cache': { type: 'boolean', default: false },
      'leave-out-missing': { type: 'boolean', default: false },
      'dry-run': { type: 'boolean', default: false },
      json: { type: 'boolean', default: false },
    },
  });

  if (values.list) {
    if (values.json) {
      console.log(JSON.stringify({ presets: Object.values(LOCATION_PRESETS), themes: Object.keys(CITY_THEMES) }, null, 2));
    } else {
      console.log('Curated location presets:');
      for (const preset of Object.values(LOCATION_PRESETS)) {
        console.log(`  ${preset.id.padEnd(18)} ${preset.name.padEnd(32)} [${preset.theme}, r=${preset.radius}m]`);
        console.log(`  ${''.padEnd(18)} ${preset.description}`);
      }
      console.log(`\nThemes: ${Object.keys(CITY_THEMES).join(', ')}`);
      console.log('\nExample: npm run yuri3d -- location examples/m0-fixture --preset new-york --tower');
    }
    return;
  }

  const projectDir = resolve(positionals[0] ?? 'examples/m0-fixture');
  let spec;
  try {
    spec = resolveLocationSpec(values);
  } catch (error) {
    console.error((error as Error).message);
    process.exit(2);
  }

  const projectPath = join(projectDir, 'project.json');
  const projectText = await readFile(projectPath, 'utf8').catch(() => {
    console.error(`There is no project at ${projectDir}`);
    process.exit(1);
  });
  const project = JSON.parse(projectText) as {
    worlds?: Record<string, string>;
    scenes: Record<string, string>;
    artProfiles?: Record<string, string>;
    materials?: Record<string, unknown>;
  };

  const worldFolder = join(projectDir, 'worlds', spec.worldId);
  const worldExists = Boolean(await stat(join(worldFolder, 'world.json')).catch(() => null));
  const shouldImport = values.reimport || !worldExists;

  let importedSpawn: [number, number] | null = null;
  let importedTerrain: { world: Parameters<typeof Heightfield.fromWorld>[0]; bytes: Uint8Array } | null = null;

  if (shouldImport) {
    if (!values.json) console.log(`Importing ${spec.name} (${spec.lat}, ${spec.lon}, r=${spec.radius} m)...`);
    let result;
    try {
      result = await importWorld({
        id: spec.worldId,
        name: spec.name,
        lat: spec.lat,
        lon: spec.lon,
        radius: spec.radius,
        cacheDir: values['no-cache'] ? null : join(projectDir, '.yuri3d/cache/tiles'),
        log: values.json ? () => {} : (message) => console.log(`  ${message}`),
      });
    } catch (error) {
      if (error instanceof ImportError) {
        console.error(error.message);
        process.exit(1);
      }
      throw error;
    }

    if (values['dry-run']) {
      const bytes = [...result.files.values()].reduce((sum, item) => sum + item.byteLength, 0);
      console.log(values.json
        ? JSON.stringify({ dryRun: true, spec, wouldImportBytes: bytes, counts: result.world.counts }, null, 2)
        : `Would import worlds/${spec.worldId}/ (${(bytes / 1024 / 1024).toFixed(1)} MB) and create scene "${spec.sceneId}" (${values.tower ? 'tower' : 'street'}, theme ${spec.theme}). Nothing was written.`);
      return;
    }

    const backups = new Backups(projectDir);
    if (worldExists) {
      const kept = join(backups.folder, 'worlds', spec.worldId);
      await mkdir(dirname(kept), { recursive: true });
      await rename(worldFolder, kept);
    }
    const staging = `${worldFolder}.part`;
    await rm(staging, { recursive: true, force: true });
    for (const [path, contents] of result.files) {
      await mkdir(dirname(join(staging, path)), { recursive: true });
      await writeFile(join(staging, path), contents);
    }
    await writeFile(join(staging, 'world.json'), formatJson(result.world));
    await rename(staging, worldFolder);

    project.worlds = { ...(project.worlds ?? {}), [spec.worldId]: `worlds/${spec.worldId}/world.json` };
    await backups.keep(projectPath, projectText);
    await writeFile(projectPath, formatJson(project));

    // Find a road spawn near the centre if making a street-level scene.
    let bestDist = Infinity;
    for (const [path, contents] of result.files) {
      if (!path.startsWith('chunks/')) continue;
      const chunk = JSON.parse(new TextDecoder().decode(contents)) as WorldChunk;
      for (const road of chunk.roads) {
        if (road.bridge || road.kind === 'rail' || road.kind === 'tram' || road.kind === 'steps') continue;
        for (let i = 0; i + 1 < road.points.length; i += 2) {
          const d = Math.hypot(road.points[i]!, road.points[i + 1]!);
          if (d < bestDist) {
            bestDist = d;
            importedSpawn = [road.points[i]!, road.points[i + 1]!];
          }
        }
      }
    }
    importedTerrain = { world: result.world, bytes: result.files.get('terrain.bin')! };
  } else if (!values.json) {
    console.log(`Reusing existing world worlds/${spec.worldId}/ (pass --reimport to download afresh).`);
  }

  if (values.tower) {
    const built = await buildTowerScene({
      projectDir,
      sceneId: spec.sceneId,
      worldId: spec.worldId,
      theme: spec.theme,
      viewDistance: spec.viewDistance,
      storeys: spec.storeys,
      homeStorey: spec.homeStorey,
      playerAvatar: values.avatar ?? 'vrm.victoria',
      leaveOutMissing: values['leave-out-missing'],
    });
    const outcome = await writeTowerScene(projectDir, built, values['dry-run']);
    if (values.json) {
      console.log(JSON.stringify({ ok: outcome.valid, scene: spec.sceneId, world: spec.worldId, theme: spec.theme, site: built.site, counts: built.counts, changed: outcome.changed }, null, 2));
    } else {
      console.log(`Tower site: (${built.site.x0}, ${built.site.z0}) at y=${built.site.groundY} m (${built.site.reason})`);
      for (const file of outcome.changed) console.log(`Wrote ${file}`);
      console.log(`Preview it with: npm run preview -- --scene ${spec.sceneId}`);
    }
    if (!outcome.valid) {
      for (const problem of outcome.problems) console.error(`${problem.file}: ${problem.message}`);
      process.exit(1);
    }
    return;
  }

  // Street-level scenic scene with curated art profile & atmosphere.
  const theme = CITY_THEMES[spec.theme];
  const worldJson = importedTerrain?.world ?? (JSON.parse(await readFile(join(worldFolder, 'world.json'), 'utf8')) as Parameters<typeof Heightfield.fromWorld>[0]);
  const terrainBytes = importedTerrain?.bytes ?? new Uint8Array(await readFile(join(worldFolder, worldJson.terrain.file)));
  const ground = Heightfield.fromWorld(worldJson, terrainBytes);
  const spawn = importedSpawn ?? [0, 0];
  const spawnY = Math.round((ground.sample(spawn[0], spawn[1]) + 0.05) * 100) / 100;

  const scenePath = `scenes/${spec.sceneId}.scene.json`;
  const profilePath = `profiles/${theme.id}.json`;
  const scene = {
    schemaVersion: 1,
    id: spec.sceneId,
    controlled: 'player',
    camera: 'thirdPerson',
    cameras: ['thirdPerson', 'firstPerson', 'lifeSim'],
    artProfile: theme.id,
    world: { id: spec.worldId, viewDistance: spec.viewDistance },
    environment: { time: theme.time, weather: theme.weather, timeScale: theme.timeScale, cycle: theme.cycle },
    staticBoxes: [],
    entities: [{ id: 'player', components: { transform: { position: [spawn[0], spawnY, spawn[1]], yaw: 0 }, avatar: { asset: values.avatar ?? 'vrm.victoria' } } }],
  };
  const profile = {
    schemaVersion: 1,
    id: theme.id,
    name: theme.name,
    ...theme.profile,
    characters: { outlines: true, toneMapped: true, giEqualization: null },
  };

  if (values['dry-run']) {
    console.log(values.json
      ? JSON.stringify({ dryRun: true, scene: spec.sceneId, world: spec.worldId, theme: theme.id }, null, 2)
      : `Would write ${scenePath}, ${profilePath} and project.json. Nothing was written.`);
    return;
  }

  const latestProjectText = await readFile(projectPath, 'utf8');
  const latestProject = JSON.parse(latestProjectText) as typeof project;
  latestProject.worlds = { ...(latestProject.worlds ?? {}), [spec.worldId]: `worlds/${spec.worldId}/world.json` };
  latestProject.scenes = { ...latestProject.scenes, [spec.sceneId]: scenePath };
  latestProject.artProfiles = { ...(latestProject.artProfiles ?? {}), [theme.id]: profilePath };

  const backups = new Backups(projectDir);
  for (const [rel, text] of [
    ['project.json', formatJson(latestProject)],
    [scenePath, formatJson(scene)],
    [profilePath, formatJson(profile)],
  ] as const) {
    const full = join(projectDir, rel);
    const before = await readFile(full, 'utf8').catch(() => null);
    if (before === text) continue;
    if (before !== null) await backups.keep(full, before);
    await mkdir(dirname(full), { recursive: true });
    await writeFile(full, text);
    if (!values.json) console.log(`Wrote ${rel}`);
  }
  const report = await validateProject(projectDir);
  if (values.json) {
    console.log(JSON.stringify({ ok: report.ok, scene: spec.sceneId, world: spec.worldId, theme: theme.id, problems: report.problems }, null, 2));
  } else if (report.ok) {
    console.log(`The project validates. Preview it with: npm run preview -- --scene ${spec.sceneId}`);
  } else {
    for (const problem of report.problems) console.error(`${problem.file}: ${problem.message}`);
    process.exit(1);
  }
}

if (process.argv[1] === import.meta.filename) {
  await main();
}
