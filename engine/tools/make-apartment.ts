/**
 * Writes the example apartment: its materials into project.json, the `neon-night` art profile, and
 * scenes/apartment.scene.json with the room, its lights and its furniture.
 *
 * The furniture is the `prop.*` models that `tools/make-props.ts --set apartment` generates. Each is scaled
 * by the size that matters for it (a desk by its height, a kitchenette by its width), turned to face into
 * the room, stood against its wall and given a box collider. What stands on a piece, such as the monitor
 * on the desk or the kettle on the fridge, goes on that piece's top, measured from its model's triangles,
 * so this can be run again after the models are made again.
 *
 * Files it replaces are kept first in .yuri3d/backups, and the project is validated afterwards.
 * Usage: node tools/make-apartment.ts [project-dir] [--dry-run]
 */
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { Backups, validateProject } from '@yuri3d/authoring';
import { formatJson } from '@yuri3d/schema';
import { Furnisher, lampTube, middle, type Piece, type V3 } from './furnish.ts';

const { values, positionals } = parseArgs({ allowPositionals: true, options: { 'dry-run': { type: 'boolean', default: false } } });
const projectDir = resolve(positionals[0] ?? 'examples/m0-fixture');

const furnisher = await Furnisher.open(projectDir);

// --- The room

const H = 3.05;
const T = 0.15;
const INNER = 5 - T / 2;
/** The room's inner wall faces. */
const WALL = { west: -INNER, east: INNER, north: -4 + T / 2, south: 4 - T / 2 } as const;

const materials: Record<string, Record<string, unknown>> = {
  'deck-metal': { name: 'Steel deck plates', color: '#4f545c', texture: 'texture.metal-deck', tileSize: 2.0, roughness: 0.55, metalness: 0.5 },
  'wall-panels': { name: 'Metal wall panels', color: '#8d96a6', texture: 'texture.wall-panels', tileSize: 2.4, roughness: 0.6, metalness: 0.35 },
  'dark-metal': { name: 'Dark metal', color: '#2a2d36', roughness: 0.45, metalness: 0.8 },
  'brushed-metal': { name: 'Brushed metal', color: '#7d8591', roughness: 0.35, metalness: 0.9 },
  'black-plastic': { name: 'Black plastic', color: '#15161c', roughness: 0.55 },
  'fabric-dark': { name: 'Dark fabric', color: '#5a5f72', texture: 'texture.fabric', tileSize: 0.6, roughness: 1 },
  'fabric-plum': { name: 'Plum fabric', color: '#9b4a72', texture: 'texture.fabric', tileSize: 0.6, roughness: 1 },
  'rug-violet': { name: 'Violet rug', color: '#5b4a8a', texture: 'texture.fabric', tileSize: 0.4, roughness: 1 },
  'neon-cyan': { name: 'Cyan neon', color: '#000000', emissive: '#00e5ff', emissiveIntensity: 2.8 },
  'neon-pink': { name: 'Pink neon', color: '#000000', emissive: '#ff2a6d', emissiveIntensity: 2.8 },
  'neon-violet': { name: 'Violet neon', color: '#000000', emissive: '#b537f2', emissiveIntensity: 2.8 },
  'lamp-tube': { name: 'Lamp tube', color: '#000000', emissive: '#eef3ff', emissiveIntensity: 2.6 },
  'neon-amber': { name: 'Amber light', color: '#000000', emissive: '#ffb35c', emissiveIntensity: 3 },
  'city-night': { name: 'City at night', color: '#000000', texture: 'texture.city-night', tileSize: 30, tileHeight: 30, emissive: '#ffffff', emissiveIntensity: 0.9 },
  'sign-ramen': { name: 'Ramen sign', color: '#000000', texture: 'texture.neon-sign', tileSize: 1.2, emissive: '#ffffff', emissiveIntensity: 2.5 },
  'terminal-screen': { name: 'Terminal screen', color: '#000000', texture: 'texture.terminal', tileSize: 1.04, tileHeight: 0.66, emissive: '#ffffff', emissiveIntensity: 1.6 },
};

const round = (value: number) => Math.round(value * 10000) / 10000;
const boxes: Record<string, unknown>[] = [];
function box(id: string, center: V3, size: V3, material?: string, invisible = false): void {
  boxes.push({ id, center: center.map(round), halfExtents: size.map((value) => round(value / 2)), ...(material ? { material } : {}), ...(invisible ? { invisible: true } : {}) });
}

// What everyone stands on: the floors are drawn, and this is walked on.
box('ground', [-1.5, -0.5, 0], [13.2, 1, 8.2], undefined, true);
// The city far below and beyond the window, and two near towers for depth at the window's edges.
box('city', [0, -2, -16], [30, 30, 0.1], 'city-night');
box('tower-west', [-4.6, -6, -7.5], [3.2, 26, 2.4], 'dark-metal');
box('tower-east', [4.8, -6, -9.2], [3.6, 26, 3], 'dark-metal');
[0.6, 1.3, 2.1, 2.9, 3.6].forEach((y, i) => box(`tower-west-light-${i + 1}`, [-2.98, y, -7.2 + (i % 2) * 0.5], [0.04, 0.05, 0.4 + 0.2 * (i % 3)], i % 2 ? 'neon-pink' : 'neon-cyan'));
// Window frame, sill and mullion, on the north wall's opening (x -2.2 to 2.2, y 0.95 to 2.45).
box('window-head', [0, 2.49, -4], [4.56, 0.09, 0.22], 'dark-metal');
box('window-sill', [0, 0.91, -3.96], [4.56, 0.09, 0.3], 'dark-metal');
box('window-jamb-west', [-2.24, 1.7, -4], [0.09, 1.62, 0.22], 'dark-metal');
box('window-jamb-east', [2.24, 1.7, -4], [0.09, 1.62, 0.22], 'dark-metal');
box('window-mullion', [0, 1.7, -4], [0.05, 1.5, 0.1], 'dark-metal');
// Cove neon along the ceiling's edges, and upright accents in the corners by the window.
box('cove-north', [0, 2.97, -INNER + 0.03], [9.6, 0.04, 0.04], 'neon-cyan');
box('cove-south', [0, 2.97, INNER - 0.03], [9.6, 0.04, 0.04], 'neon-pink');
box('cove-west', [-INNER + 0.03, 2.97, 0], [0.04, 0.04, 7.6], 'neon-violet');
box('cove-east', [INNER - 0.03, 2.97, 0], [0.04, 0.04, 7.6], 'neon-violet');
box('accent-nw', [-4.6, 1.6, -3.88], [0.04, 2.6, 0.04], 'neon-cyan');
box('accent-ne', [4.6, 1.6, -3.88], [0.04, 2.6, 0.04], 'neon-pink');
box('sign-ramen', [-3.5, 1.95, -3.9], [1.2, 1.2, 0.03], 'sign-ramen');
// The wall cabinet over the kitchenette, lit underneath, and the rug in the middle of the room.
box('cabinet', [-4.67, 2.15, -3.0], [0.5, 0.45, 1.4], 'dark-metal');
box('cabinet-light', [-4.45, 1.91, -3.0], [0.3, 0.02, 1.3], 'neon-amber');
box('rug', [1.2, 0.005, 1.4], [3.2, 0.01, 2.2], 'rug-violet');
// The hallway's lift door at its far end, with a keypad, and the front door's keypad.
box('lift-door', [-7.9, 1.05, 2.6], [0.06, 2.1, 1.2], 'brushed-metal');
box('lift-keypad', [-7.86, 1.15, 1.75], [0.03, 0.16, 0.1], 'neon-cyan');
box('door-keypad', [-4.86, 1.15, 1.85], [0.03, 0.16, 0.1], 'neon-pink');

// --- The furniture

// The pink couch, made earlier in the asset library, faces north from the south wall.
furnisher.models.push({ id: 'couch', asset: 'prop.pink-couch-d315b5', position: [1.6, 0.431, 3.25], yaw: 3.14159, collider: { offset: [-0.004, -0.002, -0.007], halfExtents: [0.994, 0.428, 0.512] } });
const models = furnisher.models;
const place = (piece: Piece) => furnisher.place(piece, WALL);


// The desk on the west wall, with the monitor, keyboard and noodles on it, and the chair before it.
const desk = await place({ id: 'desk', prop: 'computer-desk', fit: { height: 0.76 }, faces: 'east', at: [0, -0.6], against: 'west' });
const deskTop = desk.surface;
const deskFront = desk.x[1];
const deskZ = middle(desk.z);
box('monitor-stand', [WALL.west + 0.27, deskTop + 0.17, deskZ], [0.06, 0.34, 0.06], 'dark-metal');
box('monitor-shell', [WALL.west + 0.2, deskTop + 0.52, deskZ], [0.05, 0.7, 1.08], 'dark-metal');
box('monitor-screen', [WALL.west + 0.235, deskTop + 0.52, deskZ], [0.02, 0.66, 1.04], 'terminal-screen');
box('keyboard', [deskFront - 0.2, deskTop + 0.0125, deskZ + 0.05], [0.18, 0.025, 0.5], 'black-plastic');
box('keyboard-glow', [deskFront - 0.2, deskTop + 0.027, deskZ + 0.05], [0.16, 0.004, 0.46], 'neon-cyan');
box('desk-glow', [deskFront - 0.04, Math.max(0.1, deskTop - 0.08), deskZ], [0.02, 0.02, desk.z[1] - desk.z[0] - 0.2], 'neon-violet');
await place({ id: 'noodles', prop: 'noodle-cups', fit: { height: 0.16 }, faces: 'east', at: [deskFront - 0.22, desk.z[0] + 0.2], y: deskTop, collider: false });
await place({ id: 'chair', prop: 'gaming-chair', fit: { height: 1.28 }, faces: 'west', at: [deskFront + 0.55, deskZ] });

// The kitchenette in the north-west corner, and the fridge beside it with the kettle on top, since the
// sink and hob fill the counter.
const kitchen = await place({ id: 'kitchenette', prop: 'kitchenette', fit: { width: 1.1 }, faces: 'east', at: [0, -3.3], against: 'west' });
const fridge = await place({ id: 'fridge', prop: 'mini-fridge', fit: { height: 0.86 }, faces: 'east', at: [0, kitchen.z[1] + 0.33], against: 'west' });
await place({ id: 'kettle', prop: 'kettle', fit: { height: 0.24 }, faces: 'east', at: [middle(fridge.x), middle(fridge.z)], y: fridge.surface, collider: false });

// The bed with its head to the east wall, glowing underneath.
const bed = await place({ id: 'bed', prop: 'loft-bed', fit: { long: 2.1 }, faces: 'west', at: [0, -2.2], against: 'east' });
box('bed-glow', [middle(bed.x), 0.012, middle(bed.z)], [bed.x[1] - bed.x[0] - 0.25, 0.02, bed.z[1] - bed.z[0] - 0.25], 'neon-pink');

// Shelves on the east wall, a plant by the window, and a table before the couch.
await place({ id: 'bookcase', prop: 'bookcase', fit: { height: 1.8 }, faces: 'west', at: [0, 1.5], against: 'east' });
await place({ id: 'plant', prop: 'monstera', fit: { height: 1.35 }, faces: 'south', turn: 0.5, at: [2.75, -3.35] });
await place({ id: 'coffee-table', prop: 'coffee-table', fit: { long: 1.1 }, faces: 'north', at: [1.6, 2.05] });

// A floor lamp in the corner. Its generated tube is white but not lit, so a glowing strip is laid in it.
const lamp = await place({ id: 'floor-lamp', prop: 'floor-lamp', fit: { height: 1.75 }, faces: 'south', at: [3.15, 3.4] });
const tube = lampTube(lamp);
box('lamp-tube', tube.center, tube.size, 'lamp-tube');

// --- Light, look and scene

const lights = [
  { id: 'key', kind: 'spot', position: [2.5, 2.9, 2.5], target: [-0.5, 0.6, -1], color: '#b9c9e8', intensity: 42, range: 18, angle: 42, penumbra: 0.72, shadows: true },
  { id: 'window-spill', kind: 'spot', position: [0, 1.9, -3.6], target: [0.3, 0.4, 1.5], color: '#6ca9dc', intensity: 24, range: 14, angle: 33, penumbra: 0.72 },
  { id: 'window-fill', kind: 'point', position: [0, 1.7, -3.4], color: '#4bbfff', intensity: 3.4, range: 9 },
  { id: 'bed-fill', kind: 'point', position: [4.4, 1.35, -2.25], color: '#ff286f', intensity: 2.4, range: 6 },
  { id: 'desk-fill', kind: 'point', position: [-4.2, 1.28, -0.58], color: '#5cf6ff', intensity: 1.4, range: 4 },
  { id: 'ramen-neon', kind: 'point', position: [-3.4, 1.9, -3.5], color: '#00e5ff', intensity: 2.4, range: 5.5, flicker: 0.08 },
  { id: 'bed-neon', kind: 'point', position: [3.4, 1.6, -2.6], color: '#ff2a6d', intensity: 3, range: 6, flicker: 0.06 },
  { id: 'desk-neon', kind: 'point', position: [-4.2, 1.5, -0.6], color: '#b537f2', intensity: 2, range: 4.5 },
  { id: 'kitchen-lamp', kind: 'point', position: [-4.4, 1.8, -3.0], color: '#ffb35c', intensity: 1.6, range: 3.5 },
  { id: 'floor-lamp', kind: 'point', position: [round(tube.center[0]), round(tube.center[1] - 0.12), round(tube.center[2] - 0.1)], color: '#e4ecff', intensity: 2.2, range: 5 },
];

const walls = [
  { id: 'wall-south', from: [-5, 4], to: [5, 4], height: H, materials: { left: 'wall-panels', right: 'wall-panels' } },
  { id: 'wall-east', from: [5, 4], to: [5, -4], height: H, materials: { left: 'wall-panels', right: 'wall-panels' } },
  { id: 'wall-north', from: [5, -4], to: [-5, -4], height: H, materials: { left: 'wall-panels', right: 'dark-metal' }, openings: [{ id: 'city-window', kind: 'window', offset: 2.8, width: 4.4, height: 1.5, sill: 0.95 }] },
  { id: 'wall-west', from: [-5, -4], to: [-5, 4], height: H, materials: { left: 'wall-panels', right: 'wall-panels' }, openings: [{ id: 'front-door', kind: 'door', offset: 6.1, width: 1.0, height: 2.1 }] },
  { id: 'hall-north', from: [-5, 1.2], to: [-8, 1.2], height: H, materials: { left: 'wall-panels', right: 'dark-metal' } },
  { id: 'hall-west', from: [-8, 1.2], to: [-8, 4], height: H, materials: { left: 'wall-panels', right: 'dark-metal' } },
  { id: 'hall-south', from: [-8, 4], to: [-5, 4], height: H, materials: { left: 'wall-panels', right: 'dark-metal' } },
];
const room = [[-5, -4], [5, -4], [5, 4], [-5, 4]];
const hall = [[-8, 1.2], [-5, 1.2], [-5, 4], [-8, 4]];

const scene = {
  schemaVersion: 1,
  id: 'apartment',
  controlled: 'player',
  camera: 'thirdPerson',
  cameras: ['thirdPerson', 'lifeSim', 'firstPerson'],
  artProfile: 'neon-night',
  staticBoxes: boxes,
  models,
  structures: {
    walls,
    floors: [{ id: 'floor-room', points: room, material: 'deck-metal' }, { id: 'floor-hall', points: hall, material: 'deck-metal' }],
    // The neon and the lamps light the room, so its ceiling adds no bulbs.
    ceilings: [
      { id: 'ceiling-room', points: room, y: H, material: 'dark-metal', light: false },
      { id: 'ceiling-hall', points: hall, y: H, material: 'dark-metal', light: { color: '#9fb8ff', intensity: 0.7 } },
    ],
  },
  lights,
  entities: [
    { id: 'player', components: { transform: { position: [-6.4, 0.02, 2.6], yaw: 1.5708 }, avatar: { asset: 'vrm.victoria' } } },
    { id: 'npc-darkness', components: { transform: { position: [1.2, 0.02, -3.0], yaw: 3.14159 }, avatar: { asset: 'vrm.darkness' } } },
  ],
};

const profile = {
  schemaVersion: 1,
  id: 'neon-night',
  name: 'Neon night',
  sky: '#05050c',
  fog: { color: '#07070f', near: 6, far: 60 },
  toneMapping: 'aces',
  exposure: 1.14,
  ambient: { sky: '#4d5578', ground: '#080910', intensity: 0.35 },
  sun: { color: '#6c7fa8', intensity: 0.15, direction: [0.2, 1, -1] },
  shadows: { enabled: true, mapSize: 2048 },
  characters: { outlines: true, toneMapped: true, giEqualization: null },
  bloom: { strength: 0.55, radius: 0.45, threshold: 1.1 },
  environment: 0.2,
};

// --- Writing

const projectPath = join(projectDir, 'project.json');
const projectText = await readFile(projectPath, 'utf8');
const project = JSON.parse(projectText) as { materials?: Record<string, unknown>; scenes: Record<string, string>; artProfiles: Record<string, string> };
project.materials = { ...project.materials, ...materials };
project.scenes = { ...project.scenes, apartment: 'scenes/apartment.scene.json' };
project.artProfiles = { ...project.artProfiles, 'neon-night': 'profiles/neon-night.json' };
const writes: [string, string][] = [
  [projectPath, formatJson(project)],
  [join(projectDir, 'scenes/apartment.scene.json'), formatJson(scene)],
  [join(projectDir, 'profiles/neon-night.json'), formatJson(profile)],
];

console.log(`${boxes.length} boxes, ${models.length} models, ${lights.length} lights and ${Object.keys(materials).length} materials`);
const changed: [string, string, string | null][] = [];
for (const [path, text] of writes) {
  const before = await readFile(path, 'utf8').catch(() => null);
  if (before !== text) changed.push([path, text, before]);
}
const names = changed.map(([path]) => path.slice(projectDir.length + 1)).join(', ');
if (values['dry-run']) {
  console.log(changed.length ? `Would write ${names}. Nothing was written.` : 'Nothing would change.');
  process.exit(0);
}
const backups = new Backups(projectDir);
for (const [path, text, before] of changed) {
  if (before !== null) await backups.keep(path, before);
  await mkdir(dirname(path), { recursive: true });
  await writeFile(path, text);
  console.log(`Wrote ${path.slice(projectDir.length + 1)}`);
}
const report = await validateProject(projectDir);
if (!report.ok) {
  for (const problem of report.problems) console.error(`${problem.file}: ${problem.message}`);
  process.exit(1);
}
console.log('The project validates.');
