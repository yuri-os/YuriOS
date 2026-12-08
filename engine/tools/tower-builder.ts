/**
 * Parametric builder for high-rise tower scenes standing on any imported world (Hong Kong, New York,
 * Seoul, Tokyo, etc.). Generates the tower structure, duplex penthouse, lobby, full stairwell,
 * multi-stop lift, landscaped forecourt/promenade plaza, curated art profile and materials.
 *
 * Designed so `tools/make-highrise.ts` and `tools/make-location.ts` share one clean source of truth.
 */
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { Backups, validateProject } from '@yuri3d/authoring';
import { formatJson, LAND, type WeatherKind, type WorldChunk, type WorldFile } from '@yuri3d/schema';
import { Heightfield, LandCover, WorldModel } from '@yuri3d/world';
import { Furnisher, lampTube, middle, type Piece, type Walls } from './furnish.ts';

export type CityThemeId = 'kowloon-night' | 'manhattan-dusk' | 'seoul-neon' | 'tokyo-rain' | 'coastal-sunset';

export interface CityTheme {
  id: CityThemeId;
  name: string;
  time: number;
  weather: WeatherKind;
  timeScale: number;
  cycle: boolean;
  /** Primary & secondary architectural neon accent materials. */
  neonPrimary: string;
  neonSecondary: string;
  neonCrown: string;
  keyLightColor: string;
  windowGlowColor: string;
  lobbyAccentColor: string;
  profile: {
    sky: string;
    fog: { color: string; near: number; far: number };
    toneMapping: 'aces' | 'agx' | 'neutral';
    exposure: number;
    ambient: { sky: string; ground: string; intensity: number };
    sun: { color: string; intensity: number; direction: [number, number, number] };
    shadows: { enabled: boolean; mapSize: number };
    bloom: { strength: number; radius: number; threshold: number };
    environment: number;
  };
}

export const CITY_THEMES: Record<CityThemeId, CityTheme> = {
  'kowloon-night': {
    id: 'kowloon-night',
    name: 'Kowloon night',
    time: 21.5,
    weather: 'clear',
    timeScale: 0,
    cycle: true,
    neonPrimary: 'neon-cyan',
    neonSecondary: 'neon-pink',
    neonCrown: 'neon-violet',
    keyLightColor: '#b9c9e8',
    windowGlowColor: '#4bbfff',
    lobbyAccentColor: '#00e5ff',
    profile: {
      sky: '#05050c',
      fog: { color: '#07070f', near: 6, far: 60 },
      toneMapping: 'aces',
      exposure: 1.08,
      ambient: { sky: '#4d5578', ground: '#080910', intensity: 0.35 },
      sun: { color: '#6c7fa8', intensity: 0.15, direction: [0.2, 1, -1] },
      shadows: { enabled: true, mapSize: 2048 },
      bloom: { strength: 0.64, radius: 0.54, threshold: 0.98 },
      environment: 0.24,
    },
  },
  'manhattan-dusk': {
    id: 'manhattan-dusk',
    name: 'Manhattan dusk',
    time: 19.6,
    weather: 'clear',
    timeScale: 0,
    cycle: true,
    neonPrimary: 'neon-amber',
    neonSecondary: 'neon-cyan',
    neonCrown: 'neon-amber',
    keyLightColor: '#ffd9b8',
    windowGlowColor: '#ffaa66',
    lobbyAccentColor: '#ffb86c',
    profile: {
      sky: '#101426',
      fog: { color: '#14182a', near: 10, far: 90 },
      toneMapping: 'aces',
      exposure: 1.06,
      ambient: { sky: '#6e7ca8', ground: '#1a151c', intensity: 0.42 },
      sun: { color: '#ff9d66', intensity: 0.45, direction: [-0.7, 0.25, 0.6] },
      shadows: { enabled: true, mapSize: 2048 },
      bloom: { strength: 0.52, radius: 0.48, threshold: 1.04 },
      environment: 0.28,
    },
  },
  'seoul-neon': {
    id: 'seoul-neon',
    name: 'Seoul neon night',
    time: 21.0,
    weather: 'clear',
    timeScale: 0,
    cycle: true,
    neonPrimary: 'neon-cyan',
    neonSecondary: 'neon-violet',
    neonCrown: 'neon-pink',
    keyLightColor: '#c4d8ff',
    windowGlowColor: '#5ed8ff',
    lobbyAccentColor: '#38d9ff',
    profile: {
      sky: '#060812',
      fog: { color: '#090c18', near: 8, far: 70 },
      toneMapping: 'aces',
      exposure: 1.08,
      ambient: { sky: '#52608a', ground: '#0a0b14', intensity: 0.36 },
      sun: { color: '#7892cc', intensity: 0.16, direction: [0.3, 1, -0.8] },
      shadows: { enabled: true, mapSize: 2048 },
      bloom: { strength: 0.62, radius: 0.52, threshold: 0.98 },
      environment: 0.25,
    },
  },
  'tokyo-rain': {
    id: 'tokyo-rain',
    name: 'Tokyo rain night',
    time: 22.0,
    weather: 'rain',
    timeScale: 0,
    cycle: true,
    neonPrimary: 'neon-pink',
    neonSecondary: 'neon-cyan',
    neonCrown: 'neon-violet',
    keyLightColor: '#b8c8f0',
    windowGlowColor: '#4ecaff',
    lobbyAccentColor: '#ff4f8b',
    profile: {
      sky: '#070812',
      fog: { color: '#0c0f1b', near: 6, far: 55 },
      toneMapping: 'aces',
      exposure: 1.06,
      ambient: { sky: '#4d587c', ground: '#0a0b12', intensity: 0.38 },
      sun: { color: '#7084b2', intensity: 0.12, direction: [0.1, 1, -1] },
      shadows: { enabled: true, mapSize: 2048 },
      bloom: { strength: 0.72, radius: 0.58, threshold: 0.95 },
      environment: 0.26,
    },
  },
  'coastal-sunset': {
    id: 'coastal-sunset',
    name: 'Coastal sunset',
    time: 17.75,
    weather: 'clear',
    timeScale: 0,
    cycle: true,
    neonPrimary: 'neon-amber',
    neonSecondary: 'neon-cyan',
    neonCrown: 'neon-amber',
    keyLightColor: '#ffe0c0',
    windowGlowColor: '#ff9e5e',
    lobbyAccentColor: '#ffd296',
    profile: {
      sky: '#2c2238',
      fog: { color: '#3b2b3c', near: 12, far: 120 },
      toneMapping: 'aces',
      exposure: 1.04,
      ambient: { sky: '#9e88a6', ground: '#2a201c', intensity: 0.55 },
      sun: { color: '#ff8a48', intensity: 1.1, direction: [-0.85, 0.2, 0.45] },
      shadows: { enabled: true, mapSize: 2048 },
      bloom: { strength: 0.45, radius: 0.45, threshold: 1.12 },
      environment: 0.32,
    },
  },
};

export interface TowerSite {
  /** North-west corner of the 32x24m tower footprint in world metres. */
  x0: number;
  z0: number;
  /** Ground floor elevation in metres above sea level. */
  groundY: number;
  /** Cleared polygon around the tower and its forecourt/promenade plaza. */
  clear: [number, number][][];
  score: number;
  reason: string;
}

/**
 * Automatically finds an attractive, flat, road-accessible site for a 32x24m high-rise tower in an
 * imported world. Prefers sites on level ground near roads with a view south toward water or parkland.
 */
export function findTowerSite(world: WorldModel, towerW = 32, towerD = 24): TowerSite {
  const { terrain, land } = world;
  const { min, max } = world.file.bounds;
  const margin = Math.min(220, Math.max(80, (max[0] - min[0]) * 0.12));
  const step = Math.max(16, Math.round((max[0] - min[0]) / 45));
  let best: TowerSite | null = null;

  for (let z = min[1] + margin; z <= max[1] - margin - towerD; z += step) {
    for (let x = min[0] + margin; x <= max[0] - margin - towerW; x += step) {
      const cx = x + towerW / 2;
      const cz = z + towerD / 2;
      const centerClass = land.classAt(cx, cz);
      if (centerClass < 0 || centerClass === LAND.water || centerClass === LAND.rail) continue;

      // Reject sites where any corner is submerged or on a steep cliff.
      const corners: [number, number][] = [[x, z], [x + towerW, z], [x, z + towerD], [x + towerW, z + towerD], [cx, cz]];
      let minH = Infinity;
      let maxH = -Infinity;
      let wet = false;
      for (const [px, pz] of corners) {
        if (land.classAt(px, pz) === LAND.water) {
          wet = true;
          break;
        }
        const h = terrain.sample(px, pz);
        if (h < minH) minH = h;
        if (h > maxH) maxH = h;
      }
      if (wet) continue;
      const relief = maxH - minH;
      if (relief > 4.5) continue;

      // Check south view (for the two-storey penthouse window) and north street access.
      let waterSouth = 0;
      let parkSouth = 0;
      for (let d = 30; d <= 260; d += 30) {
        const cls = land.classAt(cx, cz + d);
        if (cls === LAND.water) waterSouth += 1;
        else if (cls === LAND.park || cls === LAND.grass || cls === LAND.meadow) parkSouth += 1;
      }
      let roadNorth = 0;
      for (let d = 6; d <= 42; d += 6) {
        const cls = land.classAt(cx, z - d);
        if (cls === LAND.road || cls === LAND.paved) roadNorth += 1;
      }

      // Prefer closer to the world origin (usually the city's focal point) with flat terrain and scenic south view.
      const distNorm = Math.hypot(cx, cz) / Math.max(1, (max[0] - min[0]) * 0.5);
      const score = waterSouth * 8 + parkSouth * 4 + (roadNorth > 0 ? 12 : 0) - relief * 3.5 - distNorm * 10;
      if (!best || score > best.score) {
        const groundY = Math.round((maxH + 0.15) * 100) / 100;
        const padW = 48;
        const padN = 45;
        const padS = 38;
        const clear: [number, number][][] = [[
          [Math.round(x - padW), Math.round(z - padN)],
          [Math.round(x + towerW + padW), Math.round(z - padN)],
          [Math.round(x + towerW + padW), Math.round(z + towerD + padS)],
          [Math.round(x - padW), Math.round(z + towerD + padS)],
        ]];
        const reason = waterSouth > 0 ? 'flat waterfront overlooking water to the south' : parkSouth > 0 ? 'flat avenue overlooking parkland to the south' : 'flat central city block';
        best = { x0: Math.round(x), z0: Math.round(z), groundY, clear, score, reason };
      }
    }
  }

  if (best) return best;
  const fallbackY = Math.round((terrain.sample(0, 0) + 0.2) * 100) / 100;
  return {
    x0: -Math.round(towerW / 2),
    z0: -Math.round(towerD / 2),
    groundY: fallbackY,
    clear: [[[-56, -50], [56, -50], [56, 50], [-56, 50]]],
    score: 0,
    reason: 'world origin fallback',
  };
}

/** Loads a world folder from disk into a `WorldModel` for terrain/site queries in tooling scripts. */
export async function openWorldModel(projectDir: string, worldId: string): Promise<WorldModel> {
  const folder = join(projectDir, 'worlds', worldId);
  const file = JSON.parse(await readFile(join(folder, 'world.json'), 'utf8')) as WorldFile;
  const [terrainBytes, landBytes] = await Promise.all([
    readFile(join(folder, file.terrain.file)),
    readFile(join(folder, file.landcover.file)),
  ]);
  const chunks: WorldChunk[] = [];
  return new WorldModel(file, Heightfield.fromWorld(file, new Uint8Array(terrainBytes)), LandCover.fromWorld(file, new Uint8Array(landBytes)), chunks);
}

export interface TowerSceneOptions {
  projectDir: string;
  sceneId: string;
  worldId: string;
  /** North-west corner [x0, z0] of the 32x24m tower. Auto-detected if omitted. */
  origin?: [number, number];
  /** Lobby floor height above sea level. Auto-sampled from terrain if omitted. */
  groundY?: number;
  /** Cleared polygon(s) around the tower. Auto-generated if omitted. */
  clear?: [number, number][][];
  theme?: CityThemeId;
  viewDistance?: number;
  storeys?: number;
  homeStorey?: number;
  /** Number of multi-unit residential floors below the penthouse (SPEC §40.7). */
  residentialFloors?: number;
  /** Units per residential floor (2..6, default 4 when residentialFloors or minUnits is set). */
  unitsPerFloor?: number;
  /** Minimum addressable units; auto-expands residentialFloors when >8 residents exist (SPEC §40.7). */
  minUnits?: number;
  /** Starting storey for residential floors (default 20). */
  firstResidentialStorey?: number;
  /** Whether to include the built-in static companion NPC entity (default true for legacy scenes, false when YuriOS spawns residents dynamically). */
  includeDefaultNpc?: boolean;
  playerAvatar?: string;
  companionAvatar?: string;
  /** Include architectural canopy, landscaped plaza planters and promenade bollards (default true). */
  landscaping?: boolean;
  leaveOutMissing?: boolean;
}

export interface BuiltTowerScene {
  scene: Record<string, unknown>;
  profile: Record<string, unknown>;
  profileId: string;
  materials: Record<string, Record<string, unknown>>;
  site: { x0: number; z0: number; groundY: number; reason: string };
  counts: { boxes: number; walls: number; stairs: number; models: number; lights: number; liftStops: number; units: number };
  missingProps: string[];
}

export async function buildTowerScene(options: TowerSceneOptions): Promise<BuiltTowerScene> {
  const furnisher = await Furnisher.open(options.projectDir, options.leaveOutMissing ?? false);
  const theme = CITY_THEMES[options.theme ?? 'kowloon-night'];
  const W = 32;
  const D = 24;
  const STOREY = 3.3;
  const unitsPerFloor = Math.max(2, Math.min(6, options.unitsPerFloor ?? 4));
  // The two-story duplex penthouse on HOME/HOME+1 always counts as the first addressable unit.
  const neededResUnits = options.minUnits && options.minUnits > 1 ? options.minUnits - 1 : 0;
  const minResFloors = neededResUnits > 0 ? Math.ceil(neededResUnits / unitsPerFloor) : 0;
  const resFloors = Math.max(options.residentialFloors ?? 0, minResFloors);
  const firstResFloor = options.firstResidentialStorey ?? 20;
  const minHomeStorey = resFloors > 0 ? firstResFloor + resFloors + 2 : 30;
  const HOME = options.homeStorey ?? Math.max(30, minHomeStorey);
  const TOP = options.storeys ?? Math.max(34, HOME + 4);
  const SLAB = 0.3;
  const FACADE = 0.3;

  let x0: number;
  let z0: number;
  let G: number;
  let clear: [number, number][][];
  let reason = 'configured site';

  if (options.origin && options.groundY !== undefined && options.clear) {
    [x0, z0] = options.origin;
    G = options.groundY;
    clear = options.clear;
  } else {
    const worldModel = await openWorldModel(options.projectDir, options.worldId);
    if (options.origin) {
      [x0, z0] = options.origin;
      G = options.groundY ?? Math.round((worldModel.terrain.sample(x0 + W / 2, z0 + D / 2) + 0.15) * 100) / 100;
      clear = options.clear ?? [[[x0 - 48, z0 - 45], [x0 + W + 48, z0 - 45], [x0 + W + 48, z0 + D + 38], [x0 - 48, z0 + D + 38]]];
    } else {
      const auto = findTowerSite(worldModel, W, D);
      x0 = auto.x0;
      z0 = auto.z0;
      G = options.groundY ?? auto.groundY;
      clear = options.clear ?? auto.clear;
      reason = auto.reason;
    }
  }

  const floorY = (storey: number) => G + storey * STOREY;
  const ROOF = floorY(TOP);
  const CORE_TOP = ROOF + STOREY;
  const BASE = G - 0.25;
  const X = (u: number) => x0 + u;
  const Z = (v: number) => z0 + v;
  const IN = FACADE / 2;
  const round = (value: number) => Math.round(value * 10000) / 10000;

  const boxes: Record<string, unknown>[] = [];
  function box(id: string, u: [number, number], y: [number, number], v: [number, number], material?: string, invisible = false): void {
    boxes.push({
      id,
      center: [round(X((u[0] + u[1]) / 2)), round((y[0] + y[1]) / 2), round(Z((v[0] + v[1]) / 2))],
      halfExtents: [round((u[1] - u[0]) / 2), round((y[1] - y[0]) / 2), round((v[1] - v[0]) / 2)],
      ...(material ? { material } : {}),
      ...(invisible ? { invisible: true } : {}),
    });
  }

  type Opening = { id: string; kind: 'door' | 'window'; offset: number; width: number; height: number; sill?: number };
  const walls: Record<string, unknown>[] = [];
  function wall(id: string, from: [number, number], to: [number, number], y: number, height: number, left: string, right: string, openings: Opening[] = [], thickness?: number): void {
    walls.push({
      id,
      from: [round(X(from[0])), round(Z(from[1]))],
      to: [round(X(to[0])), round(Z(to[1]))],
      y: round(y),
      height: round(height),
      ...(thickness ? { thickness } : {}),
      materials: { left, right },
      ...(openings.length ? { openings: openings.map((opening) => ({ ...opening, offset: round(opening.offset), ...(opening.sill !== undefined ? { sill: round(opening.sill) } : {}) })) } : {}),
    });
  }
  const plan = (points: [number, number][]) => points.map(([u, v]) => [round(X(u)), round(Z(v))]);
  const ceilings: Record<string, unknown>[] = [];
  const stairs: Record<string, unknown>[] = [];

  // --- Materials
  const materials: Record<string, Record<string, unknown>> = {
    'tower-glass': { name: 'Tower glass at night', color: '#ffffff', texture: 'texture.tower-facade', tileSize: 12, tileHeight: 13.2, roughness: 0.2, metalness: 0.6, emissive: '#ffffff', emissiveIntensity: 0.72 },
    'lobby-terrazzo': { name: 'Black terrazzo', color: '#ffffff', texture: 'texture.lobby-floor', tileSize: 2.4, roughness: 0.28, metalness: 0.14 },
    'polished-concrete': { name: 'Polished concrete', color: '#8f9299', texture: 'texture.polished-concrete', tileSize: 4, roughness: 0.35 },
    stairwell: { name: 'Stairwell wall', color: '#ffffff', texture: 'texture.stairwell-wall', tileSize: 3, roughness: 0.9, emissive: '#ffffff', emissiveIntensity: 0.16 },
    'lift-steel': { name: 'Lift steel', color: '#8a93a3', roughness: 0.3, metalness: 0.7, emissive: '#9fb8ff', emissiveIntensity: 0.22 },
    'stair-concrete': { name: 'Stair concrete', color: '#7c7f86', texture: 'texture.polished-concrete', tileSize: 2, roughness: 0.8 },
    'plaza-granite': { name: 'Plaza granite paving', color: '#858a94', texture: 'texture.world-paving', tileSize: 3, roughness: 0.52, metalness: 0.08 },
    'planter-soil': { name: 'Planter garden foliage', color: '#2b4d25', texture: 'texture.world-grass', tileSize: 1.5, roughness: 0.92 },
    'neon-green': { name: 'Green exit light', color: '#000000', emissive: '#30ff7a', emissiveIntensity: 2.5 },
    'sign-koi': { name: 'Koi neon sign', color: '#000000', texture: 'texture.neon-koi', tileSize: 3, emissive: '#ffffff', emissiveIntensity: 2.6 },
    'sign-vertical': { name: 'Vertical neon sign', color: '#000000', texture: 'texture.neon-vertical', tileSize: 4, emissive: '#ffffff', emissiveIntensity: 2.6 },
    'holo-billboard': { name: 'Rooftop hologram', color: '#000000', texture: 'texture.holo-ad', tileSize: 9, emissive: '#ffffff', emissiveIntensity: 2.2 },
    'holo-lobby': { name: 'Lobby hologram', color: '#000000', texture: 'texture.holo-ad', tileSize: 3.4, emissive: '#ffffff', emissiveIntensity: 1.6 },
    'floor-lamp-glow': { name: 'Floor lamp glow', color: '#1a1816', emissive: '#ffdfb8', emissiveIntensity: 0.65, roughness: 0.6 },
  };

  // --- The façade: four walls from the lobby to the parapet
  const PARAPET = ROOF + 1.2;
  const OUT = 'tower-glass';
  const INSIDE = 'wall-panels';
  wall('facade-north', [0, 0], [W, 0], BASE, PARAPET - BASE, OUT, INSIDE, [{ id: 'street-doors', kind: 'door', offset: 14, width: 4, height: 3.25 }], FACADE);
  wall('facade-east', [W, 0], [W, D], BASE, PARAPET - BASE, OUT, INSIDE, [], FACADE);
  wall('facade-west', [0, D], [0, 0], BASE, PARAPET - BASE, OUT, INSIDE, [], FACADE);
  const southFrom = (u: number) => W - u;
  const homeBase = floorY(HOME) - SLAB;
  const resStoreys: number[] = [];
  for (let i = 0; i < resFloors; i++) resStoreys.push(firstResFloor + i);
  if (resStoreys.length > 0) {
    const resBase = floorY(firstResFloor) - SLAB;
    const resTop = floorY(firstResFloor + resFloors) - SLAB;
    wall('facade-south-lobby', [W, D], [0, D], BASE, resBase - BASE, OUT, INSIDE, [
      { id: 'lobby-glass-east', kind: 'window', offset: southFrom(29), width: 10, sill: 0.65, height: 5.4 },
      { id: 'promenade-doors', kind: 'door', offset: southFrom(18), width: 4, height: 3.25 },
      { id: 'lobby-glass-west', kind: 'window', offset: southFrom(13), width: 10, sill: 0.65, height: 5.4 },
    ], FACADE);
    const spanW = W - 2 * IN;
    const unitW = spanW / unitsPerFloor;
    for (const rf of resStoreys) {
      const rfBase = floorY(rf) - SLAB;
      const winOpenings: Opening[] = [];
      for (let uIdx = 0; uIdx < unitsPerFloor; uIdx++) {
        const u0 = IN + uIdx * unitW;
        const u1 = u0 + unitW;
        const pad = 0.55;
        const winW = Math.max(1.8, unitW - pad * 2);
        const winRight = u1 - pad;
        winOpenings.push({
          id: `res-win-${rf}-${uIdx + 1}`,
          kind: 'window',
          offset: southFrom(winRight),
          width: round(winW),
          sill: round(SLAB + 0.55),
          height: 2.15,
        });
        box(`res-glass-${rf}-${uIdx + 1}`, [u0 + pad, u1 - pad], [floorY(rf) + 0.5, floorY(rf) + 2.75], [D - IN - 0.04, D - IN], undefined, true);
      }
      wall(`facade-south-res-${rf}`, [W, D], [0, D], rfBase, STOREY, OUT, INSIDE, winOpenings, FACADE);
    }
    if (homeBase > resTop + 1e-6) {
      wall('facade-south-mid', [W, D], [0, D], resTop, homeBase - resTop, OUT, INSIDE, [], FACADE);
    }
  } else {
    wall('facade-south-lobby', [W, D], [0, D], BASE, homeBase - BASE, OUT, INSIDE, [
      { id: 'lobby-glass-east', kind: 'window', offset: southFrom(29), width: 10, sill: 0.65, height: 5.4 },
      { id: 'promenade-doors', kind: 'door', offset: southFrom(18), width: 4, height: 3.25 },
      { id: 'lobby-glass-west', kind: 'window', offset: southFrom(13), width: 10, sill: 0.65, height: 5.4 },
    ], FACADE);
  }
  const homeTop = floorY(HOME + 2);
  wall('facade-south-home', [W, D], [0, D], homeBase, homeTop - homeBase, OUT, INSIDE, [
    { id: 'harbour-window', kind: 'window', offset: southFrom(23.6), width: 15.2, sill: SLAB, height: 6.1 },
  ], FACADE);
  wall('facade-south-top', [W, D], [0, D], homeTop, PARAPET - homeTop, OUT, INSIDE, [], FACADE);

  // Invisible glass colliders and mullions.
  box('lobby-glass-east', [19, 29], [G, G + 5.9], [D - 0.05, D + 0.05], undefined, true);
  box('lobby-glass-west', [3, 13], [G, G + 5.9], [D - 0.05, D + 0.05], undefined, true);
  box('harbour-glass', [8, 24], [floorY(HOME), homeTop], [D - IN - 0.05, D - IN], undefined, true);
  for (let k = 1; k <= 7; k++) box(`harbour-mullion-${k}`, [8.4 + k * 1.9 - 0.04, 8.4 + k * 1.9 + 0.04], [floorY(HOME), floorY(HOME) + 6.4], [D - 0.06, D + 0.06], 'dark-metal');
  box('harbour-transom', [8.4, 23.6], [floorY(HOME + 1) - 0.05, floorY(HOME + 1) + 0.05], [D - 0.06, D + 0.06], 'dark-metal');
  for (const [id, u0, u1] of [['lobby-mullion-e', 23.95, 24.05], ['lobby-mullion-w', 7.95, 8.05]] as const) box(id, [u0, u1], [G + 0.4, G + 6.0], [D - 0.06, D + 0.06], 'dark-metal');
  box('lobby-transom-e', [19, 29], [G + 3.2, G + 3.28], [D - 0.06, D + 0.06], 'dark-metal');
  box('lobby-transom-w', [3, 13], [G + 3.2, G + 3.28], [D - 0.06, D + 0.06], 'dark-metal');

  // Neon up the corners, along the parapet, and architectural sky-lobby accent bands.
  const corners: [number, number, string][] = [
    [-0.08, -0.08, theme.neonPrimary],
    [W + 0.08, -0.08, theme.neonSecondary],
    [W + 0.08, D + 0.08, theme.neonPrimary],
    [-0.08, D + 0.08, theme.neonSecondary],
  ];
  corners.forEach(([u, v, material], i) => box(`corner-neon-${i + 1}`, [u - 0.08, u + 0.08], [G + 0.6, PARAPET], [v - 0.08, v + 0.08], material));
  box('parapet-neon-north', [0, W], [PARAPET, PARAPET + 0.08], [-0.16, -0.08], theme.neonCrown);
  box('parapet-neon-south', [0, W], [PARAPET, PARAPET + 0.08], [D + 0.08, D + 0.16], theme.neonCrown);
  box('parapet-neon-east', [W + 0.08, W + 0.16], [PARAPET, PARAPET + 0.08], [0, D], theme.neonCrown);
  box('parapet-neon-west', [-0.16, -0.08], [PARAPET, PARAPET + 0.08], [0, D], theme.neonCrown);

  // Subtle exterior architectural accent bands at mid-tower and beneath the penthouse.
  for (const [bandName, bandY, bandMat] of [
    ['mid', floorY(Math.floor(TOP * 0.44)), theme.neonPrimary],
    ['penthouse', floorY(HOME) - SLAB - 0.04, theme.neonSecondary],
  ] as const) {
    box(`band-${bandName}-north`, [0.2, W - 0.2], [bandY - 0.06, bandY + 0.06], [-0.18, -0.08], bandMat);
    box(`band-${bandName}-south`, [0.2, W - 0.2], [bandY - 0.06, bandY + 0.06], [D + 0.08, D + 0.18], bandMat);
    box(`band-${bandName}-east`, [W + 0.08, W + 0.18], [bandY - 0.06, bandY + 0.06], [0.2, D - 0.2], bandMat);
    box(`band-${bandName}-west`, [-0.18, -0.08], [bandY - 0.06, bandY + 0.06], [0.2, D - 0.2], bandMat);
  }

  // Signs over the street doors.
  box('sign-koi', [14.5, 17.5], [G + 4.1, G + 7.1], [-0.22, -0.16], 'sign-koi');
  box('sign-vertical-west', [10.94, 11.06], [G + 4.2, G + 8.2], [-4.15, -0.15], 'sign-vertical');
  box('sign-vertical-east', [20.94, 21.06], [G + 4.2, G + 8.2], [-4.15, -0.15], 'sign-vertical');

  // --- Landscaped architectural entrance canopy, forecourt & waterfront promenade plaza
  const plazaWalls: Walls = { west: X(-12), east: X(W + 12), north: Z(-12), south: Z(D + 12) };
  if (options.landscaping !== false) {
    // Cantilevered glass/steel street entrance canopy well above the 3.25m street doors.
    box('entrance-canopy', [11.5, 20.5], [G + 3.45, G + 3.72], [-4.2, -0.15], 'dark-metal');
    box('entrance-canopy-glow', [11.7, 20.3], [G + 3.41, G + 3.45], [-4.12, -3.96], theme.neonPrimary);
    box('promenade-canopy', [11.5, 20.5], [G + 3.45, G + 3.72], [D + 0.15, D + 3.4], 'dark-metal');
    box('promenade-canopy-glow', [11.7, 20.3], [G + 3.41, G + 3.45], [D + 3.2, D + 3.35], theme.neonSecondary);

    // Granite plaza aprons north (street forecourt) and south (harbour promenade), flush with lobby threshold.
    box('plaza-forecourt', [-4, W + 4], [G - 0.45, G - 0.04], [-9.5, -0.16], 'plaza-granite');
    box('plaza-promenade', [-4, W + 4], [G - 0.45, G - 0.04], [D + 0.16, D + 10.5], 'plaza-granite');

    // Illuminated architectural planter beds flanking both entrances (clear of central u=12..20 entry axes).
    const planters: [string, [number, number], [number, number]][] = [
      ['forecourt-planter-w', [1.5, 8.5], [-6.8, -4.6]],
      ['forecourt-planter-e', [23.5, 30.5], [-6.8, -4.6]],
      ['promenade-planter-w', [1.5, 9.5], [D + 4.4, D + 6.6]],
      ['promenade-planter-e', [22.5, 30.5], [D + 4.4, D + 6.6]],
    ];
    for (const [id, pu, pv] of planters) {
      box(id, pu, [G - 0.04, G + 0.56], pv, 'polished-concrete');
      box(`${id}-bed`, [pu[0] + 0.18, pu[1] - 0.18], [G + 0.52, G + 0.62], [pv[0] + 0.18, pv[1] - 0.18], 'planter-soil');
      box(`${id}-strip`, [pu[0] + 0.1, pu[1] - 0.1], [G + 0.02, G + 0.08], [pv[0] - 0.03, pv[0]], theme.neonPrimary);
    }

    // Lush exterior palms placed in the illuminated planters (if prop.potted-palm exists).
    const plazaPalmCoords: [string, number, number][] = [
      ['plaza-palm-nw', 5.0, -5.7],
      ['plaza-palm-ne', 27.0, -5.7],
      ['plaza-palm-sw', 5.5, D + 5.5],
      ['plaza-palm-se', 26.5, D + 5.5],
    ];
    for (const [id, u, v] of plazaPalmCoords) {
      await furnisher.place({ id, prop: 'potted-palm', fit: { height: 3.1 }, faces: 'south', at: [X(u), Z(v)], y: G + 0.58, collider: false }, plazaWalls);
    }

    // Glowing promenade light bollards along the waterfront edge.
    for (const [idx, u] of [0, 8, 12.5, 19.5, 24, 32].entries()) {
      box(`promenade-bollard-${idx + 1}`, [u - 0.12, u + 0.12], [G - 0.04, G + 0.92], [D + 9.4, D + 9.64], 'dark-metal');
      box(`promenade-bollard-cap-${idx + 1}`, [u - 0.11, u + 0.11], [G + 0.92, G + 1.04], [D + 9.41, D + 9.63], theme.neonPrimary);
    }
  }

  // --- The core: the stairwell and the lift shaft, from the lobby to above the roof
  const STAIR = { west: 2.0, east: 7.4, north: IN, south: 2.8 };
  const LIFT = { west: 7.55, east: 9.75, north: IN, south: 2.8 };
  const CORE_SOUTH = 2.875;
  const CORE_OUT = 2.95;
  wall('stair-west', [1.925, IN], [1.925, CORE_OUT], BASE, CORE_TOP - BASE, 'stairwell', INSIDE);
  wall('stair-east', [7.475, IN], [7.475, CORE_SOUTH], BASE, CORE_TOP - BASE, 'lift-steel', 'stairwell');
  wall('lift-east', [9.825, IN], [9.825, CORE_OUT], BASE, CORE_TOP - BASE, INSIDE, 'lift-steel');

  const FLIGHT = 2.8;
  const LANDING_EAST = STAIR.east - 1.3;
  const LANDING_WEST = STAIR.west + 1.3;
  const flightWidth = (STAIR.south - STAIR.north - 0.2) / 2;
  const northFlight = STAIR.north + flightWidth / 2;
  const southFlight = STAIR.south - flightWidth / 2;
  const spine = STAIR.north + flightWidth + 0.1;
  wall('stair-spine', [LANDING_WEST, spine], [LANDING_EAST, spine], BASE, ROOF + 1 - BASE, 'stairwell', 'stairwell', [], 0.2);
  if (Math.abs(LANDING_EAST - LANDING_WEST - FLIGHT) > 1e-6) throw new Error('The flights do not fit between the landings');

  const stops = new Set([0, ...resStoreys, HOME, TOP]);
  const coreHeights: [number, number, number | null][] = [];
  {
    let y = BASE;
    for (const storey of [...stops].sort((a, b) => a - b)) {
      const floor = floorY(storey);
      const start = storey === 0 ? BASE : floor;
      if (start > y + 1e-6) coreHeights.push([y, start, null]);
      const end = Math.min(CORE_TOP, floor + 3);
      coreHeights.push([start, end, storey]);
      y = end;
    }
    if (CORE_TOP > y + 1e-6) coreHeights.push([y, CORE_TOP, null]);
  }
  coreHeights.forEach(([y0, y1, storey], i) => {
    const sill = storey === null ? 0 : floorY(storey) - y0;
    const kind = sill > 1e-6 ? 'window' as const : 'door' as const;
    const opening = (id: string, offset: number, width: number): Opening[] => storey === null ? [] : [{ id, kind, offset, width, height: 2.3, ...(kind === 'window' ? { sill } : {}) }];
    // Both run from the centre line of the core wall they end against, so the joint stops them at its face.
    wall(`stair-south-${i + 1}`, [7.475, CORE_SOUTH], [1.925, CORE_SOUTH], y0, y1 - y0, INSIDE, 'stairwell', opening('stair-door', 7.475 - 7.3, 1.1));
    wall(`lift-south-${i + 1}`, [9.825, CORE_SOUTH], [7.475, CORE_SOUTH], y0, y1 - y0, INSIDE, 'lift-steel', opening('lift-door', 9.825 - 9.25, 1.2));
  });
  box('core-cap', [1.85, 9.9], [CORE_TOP, CORE_TOP + 0.3], [0, CORE_OUT], 'dark-metal');

  for (let storey = 0; storey < TOP; storey++) {
    const y = floorY(storey);
    const half = y + STOREY / 2;
    box(`landing-${storey}`, storey === 0 ? [STAIR.west, STAIR.east] : [LANDING_EAST, STAIR.east], [y - 0.2, y], [STAIR.north, STAIR.south], 'stair-concrete');
    stairs.push({ id: `flight-${storey}-a`, from: [round(X(LANDING_EAST)), round(y), round(Z(northFlight))], to: [round(X(LANDING_WEST)), round(half), round(Z(northFlight))], width: round(flightWidth), material: 'stair-concrete' });
    box(`turn-${storey}`, [STAIR.west, LANDING_WEST], [half - 0.2, half], [STAIR.north, STAIR.south], 'stair-concrete');
    stairs.push({ id: `flight-${storey}-b`, from: [round(X(LANDING_WEST)), round(half), round(Z(southFlight))], to: [round(X(LANDING_EAST)), round(y + STOREY), round(Z(southFlight))], width: round(flightWidth), material: 'stair-concrete' });
    if (!stops.has(storey)) box(`exit-light-${storey}`, [6.5, 7.1], [y + 2.25, y + 2.38], [STAIR.south - 0.03, STAIR.south], 'neon-green');
  }
  box(`landing-${TOP}`, [LANDING_EAST, STAIR.east], [ROOF - 0.2, ROOF], [STAIR.north, STAIR.south], 'stair-concrete');

  // --- The lift
  const LABELS = new Map<number, string>([[0, 'G']]);
  for (const rf of resStoreys) LABELS.set(rf, String(rf));
  LABELS.set(HOME, String(HOME));
  LABELS.set(TOP, 'R');
  const CAR_HEIGHT = 2.5;
  const entities: Record<string, unknown>[] = [];
  const liftStops: Record<string, unknown>[] = [];
  const carU = (LIFT.west + LIFT.east) / 2;
  const carV = (LIFT.north + LIFT.south) / 2;
  for (const [storey, label] of LABELS) {
    const y = floorY(storey);
    const id = label.toLowerCase();
    box(`car-floor-${id}`, [LIFT.west, LIFT.east], [y - 0.2, y], [LIFT.north, LIFT.south], 'brushed-metal');
    box(`car-ceiling-${id}`, [LIFT.west, LIFT.east], [y + CAR_HEIGHT, y + CAR_HEIGHT + 0.08], [LIFT.north, LIFT.south], 'dark-metal');
    box(`car-light-${id}`, [carU - 0.5, carU + 0.5], [y + CAR_HEIGHT - 0.03, y + CAR_HEIGHT], [carV - 0.6, carV + 0.6], 'lamp-tube');
    box(`car-back-${id}`, [LIFT.west, LIFT.east], [y, y + CAR_HEIGHT], [LIFT.north, LIFT.north + 0.05], 'lift-steel');
    const others = [...LABELS.values()].filter((other) => other !== label);
    entities.push(
      { id: `lift-door-${id}`, components: { transform: { position: [round(X(8.65)), round(y + 1.15), round(Z(CORE_SOUTH))], yaw: 0 }, prop: { halfExtents: [0.6, 1.15, 0.05], color: '#8b939e' } } },
      { id: `lift-call-${id}`, components: { transform: { position: [round(X(9.55)), round(y + 1.2), round(Z(CORE_OUT + 0.02))], yaw: 0 }, prop: { halfExtents: [0.07, 0.11, 0.02], color: '#ff2a6d' }, interactable: { label: 'Lift', verbs: ['call'], range: 1.2, uses: 0 } } },
      { id: `lift-panel-${id}`, components: { transform: { position: [round(X(LIFT.east - 0.03)), round(y + 1.25), round(Z(1.1))], yaw: 0 }, prop: { halfExtents: [0.02, 0.18, 0.09], color: '#00e5ff' }, interactable: { label: 'Lift buttons', verbs: others.map((other) => `go to ${other}`), range: 1.2, uses: 0 } } },
    );
    liftStops.push({ id, label, car: [round(X(carU)), round(y), round(Z(carV))], door: `lift-door-${id}`, call: `lift-call-${id}`, panel: `lift-panel-${id}` });
  }

  // --- The lobby
  const lobbyFloor = (id: string, u: [number, number], v: [number, number]) => box(id, u, [G - 0.4, G], v, 'lobby-terrazzo');
  lobbyFloor('lobby-floor', [IN, W - IN], [STAIR.south, D - IN]);
  lobbyFloor('lobby-floor-west', [IN, 1.85], [IN, STAIR.south]);
  lobbyFloor('lobby-floor-east', [9.9, W - IN], [IN, STAIR.south]);
  const LOBBY_TOP = floorY(2) - SLAB;
  const aroundCore: [number, number][] = [[IN, IN], [1.85, IN], [1.85, CORE_OUT], [9.9, CORE_OUT], [9.9, IN], [W - IN, IN], [W - IN, D - IN], [IN, D - IN]];
  ceilings.push({ id: 'lobby-ceiling', points: plan(aroundCore), y: round(LOBBY_TOP), material: 'dark-metal', light: false });
  box('lobby-cove-south', [IN, W - IN], [LOBBY_TOP - 0.06, LOBBY_TOP - 0.02], [D - IN - 0.06, D - IN - 0.02], theme.neonPrimary);
  box('lobby-cove-east', [W - IN - 0.06, W - IN - 0.02], [LOBBY_TOP - 0.06, LOBBY_TOP - 0.02], [IN, D - IN], theme.neonSecondary);
  box('lobby-cove-west', [IN + 0.02, IN + 0.06], [LOBBY_TOP - 0.06, LOBBY_TOP - 0.02], [CORE_OUT, D - IN], theme.neonCrown);
  box('lobby-hologram', [W - IN - 0.04, W - IN], [G + 2.2, G + 5.6], [10.3, 13.7], 'holo-lobby');
  const lobby: Walls = { west: X(IN), east: X(W - IN), north: Z(IN), south: Z(D - IN) };
  const place = (piece: Piece, room: Walls) => furnisher.place(piece, room);
  await place({ id: 'reception-desk', prop: 'reception-desk', fit: { width: 3.4 }, faces: 'north', at: [X(24), Z(9)], y: G }, lobby);
  await place({ id: 'mailboxes', prop: 'mailboxes', fit: { height: 1.8 }, faces: 'east', at: [0, Z(12)], against: 'west', y: G }, lobby);
  await place({ id: 'vending-machine', prop: 'vending-machine', fit: { height: 1.9 }, faces: 'south', at: [X(11.4), 0], against: 'north', y: G }, lobby);
  await place({ id: 'lobby-sofa', prop: 'lobby-sofa', fit: { width: 2.8 }, faces: 'south', at: [X(7.5), Z(15.6)], y: G }, lobby);
  await place({ id: 'lobby-sofa-2', prop: 'lobby-sofa', fit: { width: 2.8 }, faces: 'north', at: [X(7.5), Z(18.6)], y: G }, lobby);
  const palms = [
    await place({ id: 'palm-1', prop: 'potted-palm', fit: { height: 2.4 }, faces: 'south', at: [X(1.6), Z(22.4)], y: G, collider: false }, lobby),
    await place({ id: 'palm-2', prop: 'potted-palm', fit: { height: 2.4 }, faces: 'south', at: [X(30.4), Z(22.4)], y: G, collider: false }, lobby),
    await place({ id: 'palm-3', prop: 'potted-palm', fit: { height: 2.4 }, faces: 'south', at: [X(30.4), Z(1.6)], y: G, collider: false }, lobby),
    await place({ id: 'palm-4', prop: 'potted-palm', fit: { height: 2.4 }, faces: 'east', at: [0, Z(4.6)], against: 'west', y: G, collider: false }, lobby),
  ];
  palms.forEach((palm, i) => {
    const [u, v] = [middle(palm.x) - x0, middle(palm.z) - z0];
    box(`palm-pot-${i + 1}`, [u - 0.28, u + 0.28], [G, G + 0.6], [v - 0.28, v + 0.28], undefined, true);
  });

  // --- The corridor on the home floor
  const H30 = floorY(HOME);
  const CORRIDOR_TOP = H30 + 2.9;
  box('corridor-floor', [1.85, 24.075], [H30 - SLAB, H30], [STAIR.south, 6.0], 'polished-concrete');
  ceilings.push({ id: 'corridor-ceiling', points: plan([[1.85, CORE_OUT], [24.075, CORE_OUT], [24.075, 6], [1.85, 6]]), y: round(CORRIDOR_TOP), material: 'dark-metal', light: false });
  wall('corridor-west', [1.925, CORE_OUT], [1.925, 6.075], H30, 3, INSIDE, INSIDE);
  wall('corridor-north', [24.075, CORE_SOUTH], [9.825, CORE_SOUTH], H30, 3, INSIDE, INSIDE);
  wall('corridor-east', [24, CORE_SOUTH], [24, 6.075], H30, 3, INSIDE, INSIDE);
  wall('corridor-south', [1.925, 6.075], [8, 6.075], H30, 3, INSIDE, INSIDE);
  box('neighbour-door', [3.8, 4.9], [H30, H30 + 2.2], [5.98, 6.0], 'dark-metal');
  box('corridor-neon', [2.0, 23.9], [CORRIDOR_TOP - 0.05, CORRIDOR_TOP - 0.02], [3.0, 3.04], theme.neonPrimary);

  // --- The duplex penthouse
  const H31 = floorY(HOME + 1);
  const APT_TOP = floorY(HOME + 2) - SLAB;
  const A = { west: 8.075, east: 23.925, north: 6.15, south: D - IN };
  box('home-floor', [8, 24], [H30 - SLAB, H30], [6.0, D - IN], 'polished-concrete');
  wall('home-west', [8, 6.075], [8, D - IN], H30, APT_TOP - H30, INSIDE, INSIDE);
  wall('home-east', [24, 6.075], [24, D - IN], H30, APT_TOP - H30, INSIDE, INSIDE);
  wall('home-north', [8, 6.075], [24, 6.075], H30, APT_TOP - H30, INSIDE, INSIDE, [{ id: 'front-door', kind: 'door', offset: 6, width: 1.2, height: 2.3 }]);
  ceilings.push({ id: 'home-ceiling', points: plan([[A.west, A.north], [A.east, A.north], [A.east, A.south], [A.west, A.south]]), y: round(APT_TOP), material: 'dark-metal', light: false });
  box('home-cove-south', [A.west, A.east], [APT_TOP - 0.06, APT_TOP - 0.02], [A.south - 0.06, A.south - 0.02], theme.neonPrimary);
  box('home-cove-west', [A.west + 0.02, A.west + 0.06], [APT_TOP - 0.06, APT_TOP - 0.02], [A.north, A.south], theme.neonCrown);
  box('home-cove-east', [A.east - 0.06, A.east - 0.02], [APT_TOP - 0.06, APT_TOP - 0.02], [A.north, A.south], theme.neonCrown);

  const MEZZ_EDGE = 15;
  const STAIR_U = A.east - 0.6;
  const innerRise = H31 - H30;
  const innerRun = Math.round(innerRise / 0.17) * 0.27;
  const STAIR_FOOT = MEZZ_EDGE + 0.6;
  const STAIR_HEAD = STAIR_FOOT - innerRun;
  const HOLE_WEST = A.east - 1.3;
  box('mezzanine', [A.west, HOLE_WEST], [H31 - SLAB, H31], [A.north, MEZZ_EDGE], 'polished-concrete');
  box('mezzanine-east', [HOLE_WEST, A.east], [H31 - SLAB, H31], [A.north, STAIR_HEAD], 'polished-concrete');
  box('mezzanine-soffit-glow', [A.west + 0.2, HOLE_WEST - 0.1], [H31 - SLAB - 0.03, H31 - SLAB], [MEZZ_EDGE - 0.08, MEZZ_EDGE - 0.02], 'neon-amber');
  stairs.push({ id: 'home-stairs', from: [round(X(STAIR_U)), round(H30), round(Z(STAIR_FOOT))], to: [round(X(STAIR_U)), round(H31), round(Z(STAIR_HEAD))], width: 1.15, material: 'polished-concrete' });
  const STEPS = Math.round(innerRise / 0.17);
  for (let i = 0; i < STEPS; i += 2) {
    const tread = STAIR_FOOT - (i + 0.5) * (innerRun / STEPS);
    const top = H30 + (i + 1) * (innerRise / STEPS);
    box(`step-light-${i / 2 + 1}`, [A.east - 0.01, A.east + 0.02], [top + 0.22, top + 0.27], [tread - 0.07, tread + 0.07], 'neon-amber');
  }
  wall('mezzanine-rail', [A.west, MEZZ_EDGE], [HOLE_WEST, MEZZ_EDGE], H31, 1.05, 'dark-metal', 'dark-metal', [], 0.06);
  wall('stair-rail', [HOLE_WEST, MEZZ_EDGE], [HOLE_WEST, STAIR_HEAD], H31, 1.05, 'dark-metal', 'dark-metal', [], 0.06);
  box('rail-neon', [A.west, HOLE_WEST], [H31 + 1.05, H31 + 1.08], [MEZZ_EDGE - 0.03, MEZZ_EDGE + 0.03], theme.neonSecondary);

  const down: Walls = { west: X(A.west), east: X(A.east), north: Z(A.north), south: Z(A.south) };
  const kitchen = await place({ id: 'kitchenette', prop: 'kitchenette', fit: { width: 1.5 }, faces: 'east', at: [0, Z(7.1)], against: 'west', y: H30 }, down);
  const fridge = await place({ id: 'fridge', prop: 'mini-fridge', fit: { height: 0.86 }, faces: 'east', at: [0, kitchen.z[1] + 0.35], against: 'west', y: H30 }, down);
  await place({ id: 'kettle', prop: 'kettle', fit: { height: 0.24 }, faces: 'east', at: [middle(fridge.x), middle(fridge.z)], y: fridge.surface, collider: false }, down);
  box('wall-cabinet', [A.west, A.west + 0.45], [H30 + 1.7, H30 + 2.3], [6.2, 9.4], 'dark-metal');
  box('cabinet-light', [A.west + 0.15, A.west + 0.45], [H30 + 1.68, H30 + 1.7], [6.3, 9.3], 'neon-amber');
  box('island', [10.8, 12.8], [H30, H30 + 0.88], [7.7, 8.6], 'dark-metal');
  box('island-top', [10.75, 12.85], [H30 + 0.88, H30 + 0.92], [7.65, 8.65], 'brushed-metal');
  await place({ id: 'stool-1', prop: 'bar-stool', fit: { height: 0.78 }, faces: 'north', at: [X(11.3), Z(9.15)], y: H30 }, down);
  await place({ id: 'stool-2', prop: 'bar-stool', fit: { height: 0.78 }, faces: 'north', at: [X(12.3), Z(9.15)], y: H30 }, down);

  const desk = await place({ id: 'desk', prop: 'computer-desk', fit: { height: 0.76 }, faces: 'east', at: [0, Z(12.3)], against: 'west', y: H30 }, down);
  const deskTop = desk.surface;
  const deskFront = desk.x[1] - x0;
  const deskV = middle(desk.z) - z0;
  const wallU = A.west;
  box('monitor-stand', [wallU + 0.24, wallU + 0.3], [deskTop, deskTop + 0.34], [deskV - 0.03, deskV + 0.03], 'dark-metal');
  box('monitor-shell', [wallU + 0.175, wallU + 0.225], [deskTop + 0.17, deskTop + 0.87], [deskV - 0.54, deskV + 0.54], 'dark-metal');
  box('monitor-screen', [wallU + 0.225, wallU + 0.245], [deskTop + 0.19, deskTop + 0.85], [deskV - 0.52, deskV + 0.52], 'terminal-screen');
  box('keyboard', [deskFront - 0.29, deskFront - 0.11], [deskTop, deskTop + 0.025], [deskV - 0.2, deskV + 0.3], 'black-plastic');
  box('keyboard-glow', [deskFront - 0.28, deskFront - 0.12], [deskTop + 0.025, deskTop + 0.029], [deskV - 0.18, deskV + 0.28], 'neon-cyan');
  box('desk-glow', [deskFront - 0.05, deskFront - 0.03], [Math.max(H30 + 0.1, deskTop - 0.09), Math.max(H30 + 0.12, deskTop - 0.07)], [desk.z[0] - z0 + 0.1, desk.z[1] - z0 - 0.1], 'neon-violet');
  await place({ id: 'noodles', prop: 'noodle-cups', fit: { height: 0.16 }, faces: 'east', at: [X(deskFront - 0.22), desk.z[0] + 0.2], y: deskTop, collider: false }, down);
  await place({ id: 'chair', prop: 'gaming-chair', fit: { height: 1.28 }, faces: 'west', at: [X(deskFront + 0.55), Z(deskV)], y: H30 }, down);
  await place({ id: 'server-rack', prop: 'server-rack', fit: { height: 1.4 }, faces: 'east', at: [0, Z(14.2)], against: 'west', y: H30 }, down);

  box('rug', [13.6, 17.6], [H30, H30 + 0.01], [17.6, 21.6], 'rug-violet');
  await place({ id: 'couch', prop: 'pink-couch-d315b5', fit: { width: 2.0 }, faces: 'south', at: [X(15.6), Z(18.4)], y: H30 }, down);
  await place({ id: 'coffee-table', prop: 'coffee-table', fit: { long: 1.1 }, faces: 'south', at: [X(15.6), Z(20.2)], y: H30 }, down);
  const lamp = await place({ id: 'floor-lamp', prop: 'floor-lamp', fit: { height: 1.75 }, faces: 'south', at: [X(17.9), Z(18.2)], y: H30 }, down);
  const tube = lampTube(lamp);
  boxes.push({ id: 'lamp-tube', center: tube.center.map(round), halfExtents: tube.size.map((value) => round(value / 2)), material: 'floor-lamp-glow' });
  await place({ id: 'bookcase', prop: 'bookcase', fit: { height: 1.8 }, faces: 'west', at: [0, Z(19.6)], against: 'east', y: H30 }, down);
  await place({ id: 'plant', prop: 'monstera', fit: { height: 1.5 }, faces: 'south', turn: 0.5, at: [X(9.2), Z(22.7)], y: H30 }, down);
  box('sign-koi-home', [A.west, A.west + 0.04], [H30 + 2.4, H30 + 5.4], [17.8, 20.8], 'sign-koi');

  const up: Walls = { west: X(A.west), east: X(HOLE_WEST), north: Z(A.north), south: Z(MEZZ_EDGE) };
  const bed = await place({ id: 'bed', prop: 'double-bed', fit: { long: 2.15 }, faces: 'south', at: [X(13), 0], against: 'north', y: H31 }, up);
  box('bed-glow', [bed.x[0] - x0 + 0.15, bed.x[1] - x0 - 0.15], [H31 + 0.01, H31 + 0.03], [bed.z[0] - z0 + 0.15, bed.z[1] - z0 - 0.15], theme.neonSecondary);
  await place({ id: 'wardrobe', prop: 'wardrobe', fit: { height: 2.1 }, faces: 'east', at: [0, Z(10.6)], against: 'west', y: H31 }, up);
  await place({ id: 'arcade', prop: 'arcade-cabinet', fit: { height: 1.75 }, faces: 'south', at: [X(19.0), 0], against: 'north', y: H31 }, up);
  await place({ id: 'plant-upstairs', prop: 'monstera', fit: { height: 1.2 }, faces: 'south', at: [X(9.0), Z(14.1)], y: H31 }, up);

  // --- Addressable residential units (SPEC §40.7)
  // The two-story duplex penthouse with stairs (floors HOME & HOME+1) is always unit #0 so
  // residents and the player start in the signature duplex apartment rather than a lower floor.
  const units: Array<{
    id: string;
    label: string;
    floor: number;
    bounds: { min: [number, number, number]; max: [number, number, number] };
    arrival: [number, number, number];
    spawn: [number, number, number];
    anchors: Record<string, [number, number, number]>;
  }> = [
    {
      id: 'penthouse',
      label: 'Penthouse Duplex',
      floor: HOME,
      bounds: {
        min: [round(X(A.west)), round(H30), round(Z(A.north))],
        max: [round(X(A.east)), round(APT_TOP), round(Z(A.south))],
      },
      arrival: [round(X(19.4)), round(H30 + 0.02), round(Z(21.6))],
      spawn: [round(X(15.6)), round(H30 + 0.02), round(Z(16.5))],
      anchors: {
        door: [round(X(14.6)), round(H30 + 0.02), round(Z(7.0))],
        kitchen: [round(X(10.0)), round(H30 + 0.02), round(Z(8.2))],
        desk: [round(X(deskFront + 0.9)), round(H30 + 0.02), round(Z(deskV))],
        seat: [round(X(13.6)), round(H30 + 0.02), round(Z(18.4))],
        window: [round(X(16.0)), round(H30 + 0.02), round(Z(22.5))],
        stairs: [round(X(22.2)), round(H30 + 0.02), round(Z(16.4))],
        bed: [round(X(13.0)), round(H31 + 0.02), round(Z(9.8))],
        arcade: [round(X(19.0)), round(H31 + 0.02), round(Z(8.8))],
        wardrobe: [round(X(10.2)), round(H31 + 0.02), round(Z(10.6))],
      },
    },
  ];

  if (resStoreys.length > 0) {
    const spanW = W - 2 * IN;
    const unitW = spanW / unitsPerFloor;
    const unitLetters = 'abcdefghijklmnopqrstuvwxyz';
    for (const rf of resStoreys) {
      const y = floorY(rf);
      const ceilY = y + STOREY - SLAB;
      // Full-floor slab from corridor through all apartments.
      box(`res-floor-${rf}`, [IN, W - IN], [y - SLAB, y], [STAIR.south, D - IN], 'polished-concrete');
      // Corridor ceiling sits 2 cm below the next storey's slab bottom (`ceilY`) so the two faces never Z-fight.
      ceilings.push({
        id: `res-corr-ceil-${rf}`,
        points: plan([[IN, CORE_OUT], [W - IN, CORE_OUT], [W - IN, 6.0], [IN, 6.0]]),
        y: round(ceilY - 0.02),
        material: 'stair-concrete',
        light: { color: '#cfe0ff', intensity: 0.7 },
      });
      wall(`res-corr-north-w-${rf}`, [IN, CORE_SOUTH], [1.925, CORE_SOUTH], y, STOREY - SLAB, INSIDE, INSIDE);
      wall(`res-corr-north-e-${rf}`, [W - IN, CORE_SOUTH], [9.825, CORE_SOUTH], y, STOREY - SLAB, INSIDE, INSIDE);
      box(`res-corr-neon-${rf}`, [1.9, W - 0.3], [ceilY - 0.07, ceilY - 0.04], [3.0, 3.04], theme.neonPrimary);

      // North apartment partition wall along v = 6.075 with one 1.2m door into each unit.
      const doorOpenings: Opening[] = [];
      for (let uIdx = 0; uIdx < unitsPerFloor; uIdx++) {
        const u0 = IN + uIdx * unitW;
        const doorCenterU = u0 + unitW * 0.5;
        doorOpenings.push({
          id: `door-${rf}-${uIdx + 1}`,
          kind: 'door',
          offset: round(Math.max(0.2, doorCenterU - 0.6 - IN)),
          width: 1.2,
          height: 2.3,
        });
      }
      wall(`res-north-${rf}`, [IN, 6.075], [W - IN, 6.075], y, STOREY - SLAB, INSIDE, INSIDE, doorOpenings);

      // Demising walls between neighbouring units.
      for (let uIdx = 1; uIdx < unitsPerFloor; uIdx++) {
        const divU = IN + uIdx * unitW;
        wall(`res-div-${rf}-${uIdx}`, [divU, 6.075], [divU, D - IN], y, STOREY - SLAB, INSIDE, INSIDE);
      }

      // Furnish each unit and record its semantic home anchors.
      for (let uIdx = 0; uIdx < unitsPerFloor; uIdx++) {
        const letter = unitLetters[uIdx] ?? String(uIdx + 1);
        const unitId = `unit-${rf}${letter}`;
        const label = `Apt ${rf}${letter.toUpperCase()}`;
        const u0 = IN + uIdx * unitW + 0.08;
        const u1 = IN + (uIdx + 1) * unitW - 0.08;
        const v0 = 6.15;
        const v1 = D - IN;
        const midU = (u0 + u1) / 2;
        const roomWalls: Walls = { west: X(u0), east: X(u1), north: Z(v0), south: Z(v1) };

        ceilings.push({
          id: `res-ceil-${unitId}`,
          points: plan([[u0, v0], [u1, v0], [u1, v1], [u0, v1]]),
          y: round(ceilY - 0.02),
          material: 'stair-concrete',
          light: { color: theme.keyLightColor, intensity: 1.05 },
        });
        box(`res-cove-${unitId}`, [u0 + 0.1, u1 - 0.1], [ceilY - 0.07, ceilY - 0.04], [v1 - 0.08, v1 - 0.04], theme.neonPrimary);
        box(`res-rug-${unitId}`, [midU - 1.5, midU + 1.5], [y, y + 0.01], [17.2, 20.4], 'rug-violet');

        const uBed = await place(
          { id: `${unitId}-bed`, prop: 'double-bed', fit: { long: 2.05 }, faces: 'east', at: [0, Z(9.8)], against: 'west', y },
          roomWalls,
        );
        const uDesk = await place(
          { id: `${unitId}-desk`, prop: 'computer-desk', fit: { height: 0.76 }, faces: 'west', at: [0, Z(12.2)], against: 'east', y },
          roomWalls,
        );
        const uDeskFrontU = uDesk.x[0] - x0;
        const uDeskV = middle(uDesk.z) - z0;
        await place(
          { id: `${unitId}-chair`, prop: 'gaming-chair', fit: { height: 1.24 }, faces: 'east', at: [X(uDeskFrontU - 0.52), Z(uDeskV)], y },
          roomWalls,
        );
        const uCouch = await place(
          { id: `${unitId}-couch`, prop: 'pink-couch-d315b5', fit: { width: 1.9 }, faces: 'south', at: [X(midU), Z(18.2)], y },
          roomWalls,
        );
        await place(
          { id: `${unitId}-table`, prop: 'coffee-table', fit: { long: 1.0 }, faces: 'south', at: [X(midU), Z(19.9)], y },
          roomWalls,
        );
        await place(
          { id: `${unitId}-lamp`, prop: 'floor-lamp', fit: { height: 1.7 }, faces: 'south', at: [X(u1 - 0.55), Z(18.2)], y },
          roomWalls,
        );
        await place(
          { id: `${unitId}-plant`, prop: 'monstera', fit: { height: 1.4 }, faces: 'south', at: [X(u0 + 0.65), Z(v1 - 0.75)], y },
          roomWalls,
        );
        await place(
          { id: `${unitId}-kitchen`, prop: 'kitchenette', fit: { width: 1.45 }, faces: 'west', at: [0, Z(7.5)], against: 'east', y },
          roomWalls,
        );

        const doorAnchor: [number, number, number] = [round(X(midU)), round(y + 0.02), round(Z(v0 + 0.35))];
        const arrivalPoint: [number, number, number] = [round(X(midU)), round(y + 0.02), round(Z(v0 + 1.6))];
        const spawnPoint: [number, number, number] = [round(X(midU)), round(y + 0.02), round(Z(14.8))];
        const windowAnchor: [number, number, number] = [round(X(midU)), round(y + 0.02), round(Z(v1 - 1.1))];
        const bedAnchor: [number, number, number] = [round(middle(uBed.x) + 1.2), round(y + 0.02), round(middle(uBed.z))];
        const deskAnchor: [number, number, number] = [round(X(uDeskFrontU - 0.6)), round(y + 0.02), round(Z(uDeskV))];
        const seatAnchor: [number, number, number] = [round(middle(uCouch.x)), round(y + 0.02), round(middle(uCouch.z) + 0.9)];

        units.push({
          id: unitId,
          label,
          floor: rf,
          bounds: {
            min: [round(X(u0)), round(y), round(Z(v0))],
            max: [round(X(u1)), round(ceilY), round(Z(v1))],
          },
          arrival: arrivalPoint,
          spawn: spawnPoint,
          anchors: {
            door: doorAnchor,
            bed: bedAnchor,
            desk: deskAnchor,
            seat: seatAnchor,
            window: windowAnchor,
          },
        });
      }
    }
  }

  // --- The roof, helipad markings and hologram
  box('roof', [IN, W - IN], [ROOF - SLAB, ROOF], [STAIR.south, D - IN], 'deck-metal');
  box('roof-west', [IN, 1.85], [ROOF - SLAB, ROOF], [IN, STAIR.south], 'deck-metal');
  box('roof-east', [9.9, W - IN], [ROOF - SLAB, ROOF], [IN, STAIR.south], 'deck-metal');
  // Subtle illuminated rooftop helipad perimeter markers (flush on deck, unobstructed).
  box('helipad-n', [12.5, 19.5], [ROOF, ROOF + 0.015], [7.5, 7.65], theme.neonPrimary);
  box('helipad-s', [12.5, 19.5], [ROOF, ROOF + 0.015], [14.35, 14.5], theme.neonPrimary);
  box('helipad-w', [12.5, 12.65], [ROOF, ROOF + 0.015], [7.65, 14.35], theme.neonPrimary);
  box('helipad-e', [19.35, 19.5], [ROOF, ROOF + 0.015], [7.65, 14.35], theme.neonPrimary);
  box('billboard', [11.5, 20.5], [ROOF + 1.6, ROOF + 10.6], [20.0, 20.25], 'holo-billboard');
  box('billboard-post-west', [12.1, 12.4], [ROOF, ROOF + 1.6], [20.0, 20.3], 'dark-metal');
  box('billboard-post-east', [19.6, 19.9], [ROOF, ROOF + 1.6], [20.0, 20.3], 'dark-metal');

  // --- Lights (capped at 16, the scene budget)
  const light = (id: string, u: number, y: number, v: number, color: string, intensity: number, range: number, extra: Record<string, unknown> = {}) => ({ id, kind: 'point', position: [round(X(u)), round(y), round(Z(v))], color, intensity, range, ...extra });
  const lights = [
    { id: 'home-key', kind: 'spot', position: [round(X(16)), round(APT_TOP - 0.2), round(Z(16))], target: [round(X(15.6)), round(H30), round(Z(19.5))], color: theme.keyLightColor, intensity: 32, range: 14, angle: 50, penumbra: 0.7, shadows: true },
    light('home-window', 16, H30 + 2.2, 22.8, theme.windowGlowColor, 4, 12),
    light('home-desk', 9.2, H30 + 1.3, 12.3, '#5cf6ff', 1.6, 4),
    light('home-kitchen', 9, H30 + 1.6, 7.8, '#ffb35c', 2, 4.5),
    light('home-lamp', middle(lamp.x) - x0, tube.center[1] - 0.12, middle(lamp.z) - z0 - 0.1, '#ffdfb8', 0.45, 3.5),
    light('home-bed', 13, H31 + 1.6, 9.5, '#ff2a6d', 3, 6, { flicker: 0.05 }),
    light('home-mezzanine', 15, APT_TOP - 0.4, 10.5, '#ffc89a', 11, 11),
    light('home-arcade', 19, H31 + 1.2, 8, '#b537f2', 1.6, 4),
    light('home-stairs', HOLE_WEST + 0.33, H31 + 0.3, 14.2, '#ffd9b0', 16, 9),
    light('corridor', 10, CORRIDOR_TOP - 0.3, 4.5, '#9fb8ff', 2.5, 9),
    { id: 'lobby-key', kind: 'spot', position: [round(X(16)), round(LOBBY_TOP - 0.2), round(Z(13))], target: [round(X(16)), round(G), round(Z(13))], color: '#ffe2c4', intensity: 120, range: 16, angle: 75, penumbra: 0.8 },
    light('lobby-west', 6, G + 4, 16, '#ffd2a8', 12, 13),
    light('lobby-reception', 24, G + 2.5, 10.5, theme.lobbyAccentColor, 8, 10),
    light('lobby-hologram', W - 1.5, G + 3.5, 12, '#b537f2', 6, 10),
    light('street-koi', 16, G + 5, -1.5, '#ff8a3c', 5, 12),
    light('roof-billboard', 16, ROOF + 4.5, 18.5, '#46d7ff', 6, 18),
  ];

  const playerPos: [number, number, number] = [round(X(19.4)), round(H30 + 0.02), round(Z(21.6))];
  const includeDefaultNpc = options.includeDefaultNpc ?? (resStoreys.length === 0);

  const scene = {
    schemaVersion: 1,
    id: options.sceneId,
    controlled: 'player',
    camera: 'thirdPerson',
    cameras: ['thirdPerson', 'firstPerson', 'lifeSim'],
    artProfile: theme.id,
    world: { id: options.worldId, viewDistance: options.viewDistance ?? 1400, clear },
    environment: { time: theme.time, weather: theme.weather, timeScale: theme.timeScale, cycle: theme.cycle },
    staticBoxes: boxes,
    models: furnisher.models,
    structures: { walls, ceilings, stairs },
    lifts: [{ id: 'tower-lift', halfExtents: [round((LIFT.east - LIFT.west) / 2), CAR_HEIGHT / 2, round((LIFT.south - LIFT.north) / 2)], speed: 8, stops: liftStops }],
    lights,
    ...(units.length > 0 ? { units } : {}),
    entities: [
      { id: 'player', components: { transform: { position: playerPos, yaw: 0 }, avatar: { asset: options.playerAvatar ?? 'vrm.victoria' } } },
      ...(includeDefaultNpc
        ? [{ id: 'npc-darkness', components: { transform: { position: [round(X(16)), round(H31 + 0.02), round(Z(13.9))], yaw: 0 }, avatar: { asset: options.companionAvatar ?? 'vrm.darkness' } } }]
        : []),
      ...entities,
    ],
  };

  const profile = {
    schemaVersion: 1,
    id: theme.id,
    name: theme.name,
    ...theme.profile,
    characters: { outlines: true, toneMapped: true, giEqualization: null },
  };

  return {
    scene,
    profile,
    profileId: theme.id,
    materials,
    site: { x0, z0, groundY: G, reason },
    counts: { boxes: boxes.length, walls: walls.length, stairs: stairs.length, models: furnisher.models.length, lights: lights.length, liftStops: liftStops.length, units: units.length },
    missingProps: furnisher.missing,
  };
}

/** Writes a built tower scene, its materials and art profile into a project, with backups and validation. */
export async function writeTowerScene(projectDir: string, built: BuiltTowerScene, dryRun = false): Promise<{ changed: string[]; valid: boolean; problems: { file: string; message: string }[] }> {
  const sceneId = built.scene['id'] as string;
  const projectPath = join(projectDir, 'project.json');
  const project = JSON.parse(await readFile(projectPath, 'utf8')) as { materials?: Record<string, unknown>; scenes: Record<string, string>; artProfiles: Record<string, string> };
  project.materials = { ...project.materials, ...built.materials };
  project.scenes = { ...project.scenes, [sceneId]: `scenes/${sceneId}.scene.json` };
  project.artProfiles = { ...project.artProfiles, [built.profileId]: `profiles/${built.profileId}.json` };
  const writes: [string, string][] = [
    [projectPath, formatJson(project)],
    [join(projectDir, `scenes/${sceneId}.scene.json`), formatJson(built.scene)],
    [join(projectDir, `profiles/${built.profileId}.json`), formatJson(built.profile)],
  ];
  const pending: [string, string, string | null][] = [];
  for (const [path, text] of writes) {
    const before = await readFile(path, 'utf8').catch(() => null);
    if (before !== text) pending.push([path, text, before]);
  }
  const changed = pending.map(([path]) => path.slice(projectDir.length + 1));
  if (dryRun) return { changed, valid: true, problems: [] };

  const backups = new Backups(projectDir);
  for (const [path, text, before] of pending) {
    if (before !== null) await backups.keep(path, before);
    await mkdir(dirname(path), { recursive: true });
    await writeFile(path, text);
  }
  const report = await validateProject(projectDir);
  return { changed, valid: report.ok, problems: report.problems };
}
