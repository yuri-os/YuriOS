/**
 * Writes Skyreach: an open pavilion on a highland terrace over a lake, looking out at a great broken
 * ring on its island, with spires of rock, stones hanging in the air and mountains round it all. It
 * writes into the project:
 *
 * - the `skyreach` world (`worlds/skyreach/`), made in code by `tools/skyreach-world.ts`
 * - its large models, `prop.sky-*`, made by `tools/skyreach-models.ts`
 * - `scenes/skyreach.scene.json`, with the home's unit and anchors (SPEC §40.7 of YuriOS)
 * - its materials, and the `skyreach` art profile
 *
 * The furniture is the cottage's. Files it replaces are kept first in .yuri3d/backups, and the project
 * is validated afterwards.
 *
 * Usage: node tools/make-skyreach.ts [project-dir]
 */
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { Backups, validateProject } from '@yuri3d/authoring';
import { formatJson } from '@yuri3d/schema';
import { chunkJson } from '@yuri3d/world-import';
import { Furnisher, middle, type Piece, type V3, type Walls } from './furnish.ts';
import { boulder, brokenRing, column, floatingStone, modelGlb, spire, type Model } from './skyreach-models.ts';
import { GROUND, ISLAND, LAKE_LEVEL, TRAIL, WORLD_ID, buildSkyreach } from './skyreach-world.ts';

const projectDir = resolve(process.argv[2] ?? 'examples/m0-fixture');
const round = (value: number) => Math.round(value * 10000) / 10000;
const r3 = (p: readonly number[]): V3 => [round(p[0]!), round(p[1]!), round(p[2]!)];

// --- The pavilion, in metres: closed to the north and part of the west, open to the view

/** Its floor, one low step above the terrace. */
const F = GROUND + 0.16;
const ROOM = { x0: -7, x1: 7, z0: -5, z1: 3.6 };
const T = 0.24;
const TOP = F + 3.3;
const INNER: Walls = { west: ROOM.x0 + T, east: ROOM.x1 - T, north: ROOM.z0 + T, south: ROOM.z1 };
const built = buildSkyreach([{ minX: ROOM.x0 - 0.2, maxX: ROOM.x1 + 0.2, minZ: ROOM.z0 - 0.2, maxZ: 8.8 }]);
const ground = (x: number, z: number) => built.heights.sample(x, z);

const materials: Record<string, Record<string, unknown>> = {
  'sky-terrace': { name: 'Pale terrace stone', color: '#e4ddd2', texture: 'texture.world-paving', tileSize: 2.4, roughness: 0.82 },
  'sky-wall': { name: 'Pale cut stone', color: '#ece5da', texture: 'texture.world-stone-wall', tileSize: 2.6, roughness: 0.9 },
  'sky-roof': { name: 'Slate roof', color: '#7f8a99', texture: 'texture.world-roof-slate', tileSize: 2.2, roughness: 0.7 },
  'sky-bronze': { name: 'Dark bronze', color: '#4c4540', roughness: 0.42, metalness: 0.55 },
  'sky-light': { name: 'Ring light', color: '#000000', emissive: '#ffbf72', emissiveIntensity: 3 },
};

const boxes: Record<string, unknown>[] = [];
function span(id: string, x: [number, number], y: [number, number], z: [number, number], material: string): void {
  boxes.push({ id, center: r3([middle(x), middle(y), middle(z)]), halfExtents: r3([(x[1] - x[0]) / 2, (y[1] - y[0]) / 2, (z[1] - z[0]) / 2]), material });
}
span('floor', [ROOM.x0, ROOM.x1], [GROUND - 0.8, F], [ROOM.z0, ROOM.z1], 'oak-floor');
span('terrace', [-9, 9], [GROUND - 0.8, F - 0.02], [ROOM.z1, 8.6], 'sky-terrace');
span('terrace-lip', [-9.2, 9.2], [GROUND - 0.8, F - 0.08], [8.6, 8.9], 'sky-bronze');
span('wall-north', [ROOM.x0, ROOM.x1], [F, TOP], [ROOM.z0, ROOM.z0 + T], 'sky-wall');
span('wall-west', [ROOM.x0, ROOM.x0 + T], [F, TOP], [ROOM.z0 + T, 0.2], 'sky-wall');
span('wall-east', [ROOM.x1 - T, ROOM.x1], [F, TOP], [ROOM.z0 + T, -1.2], 'sky-wall');
for (const [i, x] of [ROOM.x0 + 0.12, -2.4, 2.4, ROOM.x1 - 0.12].entries()) span(`post-${i}`, [x - 0.11, x + 0.11], [F, TOP], [ROOM.z1 - 0.3, ROOM.z1 - 0.08], 'sky-bronze');
span('beam-south', [ROOM.x0 - 0.5, ROOM.x1 + 0.5], [TOP, TOP + 0.26], [ROOM.z1 - 0.34, ROOM.z1 - 0.04], 'sky-bronze');
span('beam-light', [ROOM.x0, ROOM.x1], [TOP - 0.03, TOP], [ROOM.z1 - 0.23, ROOM.z1 - 0.17], 'sky-light');
span('roof-boards', [ROOM.x0 - 0.7, ROOM.x1 + 0.7], [TOP + 0.26, TOP + 0.34], [ROOM.z0 - 0.5, ROOM.z1 + 1.3], 'pine-boards');
span('roof', [ROOM.x0 - 0.8, ROOM.x1 + 0.8], [TOP + 0.34, TOP + 0.52], [ROOM.z0 - 0.6, ROOM.z1 + 1.4], 'sky-roof');
for (const [side, x] of [['west', [ROOM.x0, ROOM.x0 + T]], ['east', [ROOM.x1 - T, ROOM.x1]]] as const) span(`plate-${side}`, [x[0], x[1]], [TOP, TOP + 0.26], [ROOM.z0, ROOM.z1 - 0.34], 'sky-bronze');
span('plate-north', [ROOM.x0 + T, ROOM.x1 - T], [TOP, TOP + 0.26], [ROOM.z0, ROOM.z0 + T], 'sky-bronze');
/** Residents plan their way from one level to another by its stairs, so even a low step is one. */
const stairs = [
  { id: 'terrace-step-south', from: r3([1.6, GROUND, 9.7]), to: r3([1.6, F - 0.02, 8.6]), width: 3.2, material: 'sky-terrace' },
  { id: 'terrace-step-east', from: r3([10.1, GROUND, 5.6]), to: r3([9, F - 0.02, 5.6]), width: 1.6, material: 'sky-terrace' },
];
span('rug', [-3.3, 0.7], [F, F + 0.012], [-2.4, 0.9], 'folk-rug');

// --- The large models

async function writeModels(): Promise<void> {
  const made: [string, string, Model][] = [
    ['sky-ring', 'Broken ring', brokenRing(74)],
    ['sky-spire-a', 'Rock spire, tall', spire('spire-a', 3, 96, 15, 0.07)],
    ['sky-spire-b', 'Rock spire, leaning', spire('spire-b', 11, 72, 17, 0.16)],
    ['sky-spire-c', 'Rock spire, broad', spire('spire-c', 19, 54, 20, -0.06)],
    ['sky-stone-a', 'Hanging stone', floatingStone('stone-a', 5, 12)],
    ['sky-stone-b', 'Hanging stone, small', floatingStone('stone-b', 23, 8)],
    ['sky-boulder-a', 'Boulder', boulder('boulder-a', 4, 2)],
    ['sky-boulder-b', 'Boulder, rough', boulder('boulder-b', 15, 2)],
    ['sky-column', 'Column', column('column', 7, 8.4, true)],
    ['sky-column-broken', 'Broken column', column('column-broken', 13, 5.2, false)],
  ];
  const manifest = JSON.parse(await readFile(join(projectDir, 'assets/manifest.json'), 'utf8')) as { assets: { id: string; uri: string }[] };
  const rockUri = manifest.assets.find((asset) => asset.id === 'texture.world-rock')?.uri;
  if (!rockUri) throw new Error('The models need texture.world-rock: make it with tools/make-textures.ts');
  const cutUri = manifest.assets.find((asset) => asset.id === 'texture.world-concrete')?.uri;
  if (!cutUri) throw new Error('The models need texture.world-concrete: make it with tools/make-textures.ts');
  const rock = new Uint8Array(await readFile(join(projectDir, rockUri)));
  const cut = new Uint8Array(await readFile(join(projectDir, cutUri)));
  const sourcesPath = join(projectDir, 'assets/sources.json');
  const sources = JSON.parse(await readFile(sourcesPath, 'utf8')) as Record<string, unknown>[];
  let changed = false;
  for (const [name, label, model] of made) {
    const bytes = modelGlb(model, rock, cut, [1, 0.66, 0.3], 'Yuri3DEngine tools/make-skyreach.ts');
    const sha256 = createHash('sha256').update(bytes).digest('hex');
    const file = `runtime/props/${name}.glb`;
    const entry = {
      id: `prop.${name}`, kind: 'glb', file, sha256, source: 'Generated by tools/make-skyreach.ts, with texture.world-rock and texture.world-concrete',
      license: { name: 'Apache-2.0', url: 'https://www.apache.org/licenses/LICENSE-2.0', credit: 'The Yuri3DEngine contributors; texture made with Qwen-Image (Apache-2.0)', status: 'terms', allowRedistribution: true, allowCommercial: true, allowViolent: true },
      label, category: 'Landscape/Skyreach',
    };
    const index = sources.findIndex((source) => source['id'] === entry.id);
    if (index >= 0 && sources[index]!['sha256'] === sha256) continue;
    if (index >= 0) sources[index] = entry;
    else sources.push(entry);
    await writeFile(join(projectDir, 'assets', file), bytes);
    changed = true;
    console.log(`Wrote prop.${name}, ${model.parts.reduce((n, p) => n + p.indices.length / 3, 0)} triangles, ${Math.round(bytes.byteLength / 1024)} KB`);
  }
  if (!changed) return;
  await writeFile(sourcesPath, `${JSON.stringify(sources, null, 2)}\n`);
  execFileSync(process.execPath, [join(import.meta.dirname, 'import-assets.ts'), projectDir], { stdio: 'inherit' });
}
await writeModels();

const furnisher = await Furnisher.open(projectDir);
const models = furnisher.models;
/** A large model with its foot sunk into the ground, and a collider only where a person can reach it. */
function set(id: string, asset: string, [x, z]: [number, number], options: { y?: number; sink?: number; yaw?: number; scale?: number; half?: V3 } = {}): void {
  const y = options.y ?? ground(x, z) - (options.sink ?? 0);
  models.push({
    id, asset: `prop.${asset}`, position: r3([x, y, z]), ...(options.yaw ? { yaw: round(options.yaw) } : {}), ...(options.scale ? { scale: options.scale } : {}),
    ...(options.half ? { collider: { offset: [0, options.half[1], 0], halfExtents: options.half } } : {}),
  });
}
set('ring', 'sky-ring', [ISLAND.x, ISLAND.z], { y: LAKE_LEVEL + 4, yaw: 0.28 });
// Spires step back from the near left to the far right, so the eye is led round behind the ring.
([
  ['spire-near', 'sky-spire-c', [-86, 96], 0.4, 0.95], ['spire-west', 'sky-spire-a', [-150, 214], 1.9, 1.05], ['spire-west-far', 'sky-spire-b', [-214, 318], 4.1, 1.35],
  ['spire-shore', 'sky-spire-b', [-62, 338], 2.6, 0.85], ['spire-east', 'sky-spire-a', [176, 196], 3.7, 0.9], ['spire-east-low', 'sky-spire-c', [214, 246], 5.2, 1.1],
  ['spire-far', 'sky-spire-a', [128, 372], 0.9, 1.45], ['spire-far-b', 'sky-spire-c', [-8, 402], 2.2, 1.5], ['spire-north', 'sky-spire-b', [-128, -96], 1.2, 0.9],
] as [string, string, [number, number], number, number][]).forEach(([id, asset, at, yaw, scale]) => set(id, asset, at, { sink: 5, yaw, scale }));
// Stones that left the ring and never fell.
([
  [-34, 236, 168, 0.4, 1], [84, 244, 176, 1.7, 0.8], [66, 276, 204, 2.9, 0.55], [-58, 268, 191, 4.4, 0.7], [104, 226, 151, 5.5, 0.5], [-92, 188, 160, 0.9, 0.9], [20, 214, 206, 3.3, 0.4],
] as [number, number, number, number, number][]).forEach(([x, z, y, yaw, scale], i) => set(`stone-${i + 1}`, i % 2 ? 'sky-stone-b' : 'sky-stone-a', [x, z], { y, yaw, scale }));
// What is left of a colonnade along the terrace and down the trail.
([
  ['sky-column', [-17.5, -6], 0.1], ['sky-column-broken', [-14.6, 5], 0.8], ['sky-column', [13.6, 14.4], 0.4], ['sky-column-broken', [19.5, 17.5], 2.1],
  ['sky-column-broken', [46, 13.6], 1.2], ['sky-column', [77, 9], 0.3], ['sky-column-broken', [100, 40], 2.6], ['sky-column', [88, 84], 1.1], ['sky-column-broken', [57, 86], 0.2],
] as [string, [number, number], number][]).forEach(([asset, at, yaw], i) => set(`ruin-${i + 1}`, asset, at, { yaw, sink: 0.3, half: asset === 'sky-column' ? [1.05, 4.6, 1.05] : [1.05, 2.6, 1.05] }));
// Boulders, by scale: each model is about two metres in radius.
([
  [-20, 13, 0.9], [-26, -5, 1.5], [22, -9, 1.2], [27, 21, 0.7], [-17.4, 14.6, 0.45], [66, 20, 1.2], [104, 50, 1.6], [70, 99, 1.1], [30, 108, 1.3], [-30, 116, 2.1],
] as [number, number, number][]).forEach(([x, z, scale], i) => set(`boulder-${i + 1}`, i % 2 ? 'sky-boulder-b' : 'sky-boulder-a', [x, z], { yaw: i * 1.7, scale, sink: scale * 0.25, half: r3([1.6 * scale, 0.75 * scale, 1.5 * scale]) }));

// --- The home

const place = (piece: Piece) => furnisher.place({ y: F, ...piece }, INNER);
const outside = (piece: Omit<Piece, 'y'>) => furnisher.place({ ...piece, y: ground(piece.at[0], piece.at[1]) }, INNER);
const bed = await place({ id: 'bed', prop: 'cottage-bed', fit: { long: 2.2 }, faces: 'south', at: [-5.2, 0], against: 'north' });
const bedside = await place({ id: 'bedside-table', prop: 'bedside-table', fit: { height: 0.7 }, faces: 'south', at: [bed.x[1] + 0.32, 0], against: 'north' });
const sofa = await place({ id: 'sofa', prop: 'sofa', fit: { width: 2.2 }, faces: 'south', at: [-1.3, -2.0] });
const coffee = await place({ id: 'coffee-table', prop: 'rustic-coffee-table', fit: { long: 1.1 }, faces: 'south', at: [-1.3, 0.1] });
const armchair = await place({ id: 'armchair', prop: 'armchair', fit: { height: 1.05 }, faces: 'west', turn: -0.5, at: [1.0, -0.5] });
const lamp = await place({ id: 'reading-lamp', prop: 'reading-lamp', fit: { height: 1.65 }, faces: 'south', at: [0.5, -2.1] });
await place({ id: 'bookcase', prop: 'cottage-bookcase', fit: { height: 2 }, faces: 'south', at: [-1.2, 0], against: 'north' });
await place({ id: 'record-player', prop: 'record-player', fit: { height: 0.95 }, faces: 'south', at: [0.6, 0], against: 'north' });
const desk = await place({ id: 'writing-desk', prop: 'writing-desk', fit: { height: 0.95 }, faces: 'east', at: [0, -1.1], against: 'west' });
await place({ id: 'desk-chair', prop: 'windsor-chair', fit: { height: 0.95 }, faces: 'west', at: [desk.x[1] + 0.42, middle(desk.z)] });
const counter = await place({ id: 'kitchen-counter', prop: 'kitchen-counter', fit: { width: 1.8 }, faces: 'south', at: [3.4, 0], against: 'north' });
await place({ id: 'range-cooker', prop: 'range-cooker', fit: { width: 0.9 }, faces: 'south', at: [5.2, 0], against: 'north' });
const table = await place({ id: 'dining-table', prop: 'farmhouse-table', fit: { long: 1.6 }, faces: 'south', at: [4.4, 0.9] });
await place({ id: 'dining-chair-west', prop: 'windsor-chair', fit: { height: 0.95 }, faces: 'east', at: [table.x[0] - 0.3, middle(table.z)] });
await place({ id: 'dining-chair-east', prop: 'windsor-chair', fit: { height: 0.95 }, faces: 'west', at: [table.x[1] + 0.3, middle(table.z)] });
await place({ id: 'fiddle-fig', prop: 'fiddle-fig', fit: { height: 1.9 }, faces: 'south', at: [6.1, -2.3] });
const deck = F - 0.02;
const firePit = await place({ id: 'fire-pit', prop: 'fire-pit', fit: { long: 1.3 }, faces: 'south', at: [-5.4, 6.4], y: deck });
await place({ id: 'terrace-chair-1', prop: 'adirondack-chair', fit: { height: 0.95 }, faces: 'south', turn: 0.4, at: [-7.2, 5.4], y: deck });
await place({ id: 'terrace-chair-2', prop: 'adirondack-chair', fit: { height: 0.95 }, faces: 'south', turn: -0.4, at: [-3.7, 5.2], y: deck });
await place({ id: 'terrace-bench', prop: 'garden-bench', fit: { width: 1.6 }, faces: 'south', at: [5.6, 6.6], y: deck });
for (const [i, at] of ([[-8.2, 8], [8.2, 8], [8.2, 4.4]] as [number, number][]).entries()) await place({ id: `planter-${i + 1}`, prop: i === 1 ? 'flower-barrel' : 'hydrangea', fit: { height: 0.9 }, faces: 'south', turn: i, at, y: deck });
const lanterns = [];
for (const [i, at] of ([[16, 9.4], [33, 17], [60, 8]] as [number, number][]).entries()) lanterns.push(await outside({ id: `trail-lantern-${i + 1}`, prop: 'lantern-post', fit: { height: 2 }, faces: 'west', at }));

const light = (id: string, p: readonly number[], color: string, intensity: number, range: number, flicker = 0) => ({ id, kind: 'point', position: r3(p), color, intensity, range, ...(flicker ? { flicker } : {}) });
const lights = [
  light('room-glow', [-1.5, TOP - 0.5, -1], '#ffcf9c', 7, 12),
  light('kitchen-glow', [4.4, TOP - 0.6, -1.4], '#ffd8a6', 5, 9),
  light('eaves-west', [-3.6, TOP - 0.3, ROOM.z1 + 1], '#ffc98a', 5, 10),
  light('eaves-east', [3.6, TOP - 0.3, ROOM.z1 + 1], '#ffc98a', 5, 10),
  light('reading-lamp', [middle(lamp.x), lamp.top - 0.2, middle(lamp.z) + 0.2], '#ffd29a', 2.6, 5),
  light('bedside-lamp', [middle(bedside.x), bedside.top + 0.3, middle(bedside.z) + 0.1], '#ffc98c', 1.2, 3.5),
  light('fire-pit', [middle(firePit.x), firePit.top + 0.3, middle(firePit.z)], '#ff8a3a', 6, 10, 0.35),
  ...lanterns.map((p, i) => light(`trail-lantern-${i + 1}`, [middle(p.x), p.top - 0.45, middle(p.z)], '#ffb45a', 1.5, 6, 0.05)),
];

const stand = (y: number) => round(y + 0.02);
const units = [{
  id: 'skyreach', label: 'Skyreach Terrace', floor: 0,
  bounds: { min: r3([ROOM.x0, F, ROOM.z0]), max: r3([ROOM.x1, TOP, 8.6]) },
  arrival: [0.6, stand(deck), 7.4],
  spawn: [1.6, stand(F), 2.2],
  anchors: {
    door: [0.6, stand(F), 2.9],
    bed: [round(bed.x[1] + 0.35), stand(F), round(bed.z[1] - 0.2)],
    desk: [round(desk.x[1] + 1.1), stand(F), round(middle(desk.z) + 0.9)],
    seat: [round(middle(sofa.x)), stand(F), round((sofa.z[1] + coffee.z[0]) / 2)],
    window: [-1, stand(deck), 8],
    hearth: [round(firePit.x[1] + 0.7), stand(deck), round(firePit.z[1] + 0.5)],
    armchair: [round(armchair.x[0] - 0.35), stand(F), round(armchair.z[1] + 0.5)],
    kitchen: [round(middle(counter.x)), stand(F), round(counter.z[1] + 0.5)],
    table: [round(middle(table.x)), stand(F), round(table.z[1] + 0.5)],
    porch: [2.6, stand(deck), 6.6],
  },
}];

const ellipse = (cx: number, cz: number, rx: number, rz: number, n = 32): [number, number][] =>
  Array.from({ length: n }, (_, i) => [round(cx + Math.cos((i / n) * Math.PI * 2) * rx), round(cz + Math.sin((i / n) * Math.PI * 2) * rz)]);
const strips = TRAIL.slice(1).map(([bx, bz], i): [number, number][] => {
  const [ax, az] = TRAIL[i]!;
  const length = Math.hypot(bx - ax, bz - az);
  const nx = (-(bz - az) / length) * 4;
  const nz = ((bx - ax) / length) * 4;
  return [[ax + nx, az + nz], [bx + nx, bz + nz], [bx - nx, bz - nz], [ax - nx, az - nz]].map(([x, z]) => [round(x!), round(z!)]);
});
const scene = {
  schemaVersion: 1,
  id: WORLD_ID,
  controlled: 'player',
  camera: 'thirdPerson',
  cameras: ['thirdPerson', 'firstPerson', 'lifeSim'],
  artProfile: WORLD_ID,
  // No trees on the terrace, on the trail, or across the view from one to the other.
  world: { id: WORLD_ID, viewDistance: 1000, clear: [ellipse(0, 0, 34, 28), [[-34, 14], [44, 14], [64, 66], [-54, 66]], ...strips] },
  environment: { time: 16.4, dayOfYear: 205, weather: 'clear', timeScale: 0, cycle: true },
  staticBoxes: boxes,
  structures: { walls: [], stairs },
  models,
  lights,
  units,
  entities: [{ id: 'player', components: { transform: { position: r3([1.5, ground(1.5, 12.4) + 0.02, 12.4]), yaw: 0 }, avatar: { asset: 'vrm.victoria' } } }],
};

const profile = {
  schemaVersion: 1,
  id: WORLD_ID,
  name: 'Skyreach',
  sky: '#6fa8dc',
  fog: { color: '#a9cbe6', near: 120, far: 900 },
  toneMapping: 'neutral',
  exposure: 0.95,
  ambient: { sky: '#bcd4ff', ground: '#5d6650', intensity: 0.9 },
  sun: { color: '#ffe2b8', intensity: 3, direction: [-0.55, 0.5, 0.7] },
  shadows: { enabled: true, mapSize: 4096 },
  characters: { outlines: true, toneMapped: true, giEqualization: 0.3, rim: { color: '#dfeaff', strength: 0.3, width: 0.45 }, light: 0.6, clean: true },
  bloom: { strength: 0.12, radius: 0.6, threshold: 1.35 },
  environment: 0.4,
  cinematic: {
    shade: { strength: 1.1, radius: 0.9 },
    haze: { density: 0.003, falloff: 0.04, base: 98, glow: 0.8 },
    shafts: 0.22,
    grade: { contrast: 0.2, saturation: 1.06, shadows: '#747f94', highlights: '#898073', vignette: 0.22, sharpen: 0.35 },
    vivid: 1,
  },
};

const worldDir = join(projectDir, 'worlds', WORLD_ID);
const projectPath = join(projectDir, 'project.json');
const project = JSON.parse(await readFile(projectPath, 'utf8')) as Record<string, Record<string, unknown>>;
project['materials'] = { ...project['materials'], ...materials };
project['scenes'] = { ...project['scenes'], [WORLD_ID]: `scenes/${WORLD_ID}.scene.json` };
project['artProfiles'] = { ...project['artProfiles'], [WORLD_ID]: `profiles/${WORLD_ID}.json` };
project['worlds'] = { ...project['worlds'], [WORLD_ID]: `worlds/${WORLD_ID}/world.json` };
const backups = new Backups(projectDir);
for (const [path, content] of [
  [projectPath, formatJson(project)],
  [join(projectDir, `scenes/${WORLD_ID}.scene.json`), formatJson(scene)],
  [join(projectDir, `profiles/${WORLD_ID}.json`), formatJson(profile)],
  [join(worldDir, 'world.json'), formatJson(built.world)],
  [join(worldDir, 'terrain.bin'), built.terrain],
  [join(worldDir, 'landcover.bin'), built.landcover],
  ...Object.entries(built.chunks).map(([name, chunk]) => [join(worldDir, 'chunks', `${name}.json`), chunkJson(chunk)]),
] as [string, string | Uint8Array][]) {
  const before = await readFile(path).catch(() => null);
  if (before && Buffer.compare(before, Buffer.from(content)) === 0) continue;
  if (before && typeof content === 'string') await backups.keep(path, before.toString('utf8'));
  await mkdir(dirname(path), { recursive: true });
  await writeFile(path, content);
  console.log(`Wrote ${path.slice(projectDir.length + 1)}`);
}
console.log(`${boxes.length} boxes, ${models.length} models, ${lights.length} lights`);
const report = await validateProject(projectDir);
if (!report.ok) {
  for (const problem of report.problems) console.error(`${problem.file}: ${problem.message}`);
  process.exit(1);
}
console.log('The project validates.');
