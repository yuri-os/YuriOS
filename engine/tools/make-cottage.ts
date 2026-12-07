/**
 * Writes the lakeside cottage: a log cabin in a clearing above a lake, for a person and their
 * companion to live in. It writes four things into the project:
 *
 * - the `lakeside` world (`worlds/lakeside/`), made in code by `tools/lakeside-world.ts`
 * - the roof, `prop.cottage-roof`, a model built from the generated shingle, log and board textures
 * - `scenes/cottage.scene.json`: the cottage with its porch, the jetty, the garden and the fire pit,
 *   the furniture, the lights, and the home's unit with its anchors (SPEC §40.7 of YuriOS)
 * - its materials, and the `lakeside-evening` art profile
 *
 * The furniture is the `cottage` set of `tools/make-props.ts`, and the surfaces the `cottage` set of
 * `tools/make-textures.ts`. `--leave-out-missing` writes the scene without the pieces not made yet.
 * Files it replaces are kept first in .yuri3d/backups, and the project is validated afterwards.
 *
 * Usage: node tools/make-cottage.ts [project-dir] [--leave-out-missing] [--dry-run]
 */
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { Backups, validateProject } from '@yuri3d/authoring';
import { formatJson } from '@yuri3d/schema';
import { chunkJson } from '@yuri3d/world-import';
import { buildRoofGlb, type RoofPlan } from './cottage-roof.ts';
import { Furnisher, middle, type Piece, type Placed, type V3, type Walls } from './furnish.ts';
import { GARDEN, GROUND, HALF, LAKE_LEVEL, PAD, WORLD_ID, buildLakeside, shoreSouthOf } from './lakeside-world.ts';

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: { 'dry-run': { type: 'boolean', default: false }, 'leave-out-missing': { type: 'boolean', default: false } },
});
const projectDir = resolve(positionals[0] ?? 'examples/m0-fixture');
const round = (value: number) => Math.round(value * 10000) / 10000;
const r3 = (p: readonly number[]): V3 => [round(p[0]!), round(p[1]!), round(p[2]!)];

// --- The plan, in metres, with the cottage's middle at the origin and the lake to the south

/** The cottage floor, on a low fieldstone plinth. */
const F = GROUND + 0.45;
/** Height of the walls to the eaves. */
const WALL_H = 2.7;
const EAVES = F + WALL_H;
const T = 0.2;
/** Wall centre lines, and the inner faces furniture stands against. */
const W = { x: 5, z: 3.75 };
const INNER: Walls = { west: -W.x + T / 2, east: W.x - T / 2, north: -W.z + T / 2, south: W.z - T / 2 };
const OUTER = { x: W.x + T / 2, z: W.z + T / 2 };
/** The porch runs the whole front, to this line, at the floor's height. */
const PORCH_TO = 6.15;
const PORCH_HALF = 5.45;
/** The front door, by its middle along the south wall, and the steps down from the porch before it. */
const DOOR_X = 0.6;
/** How far a frame stands into the opening it lines, so no face of it lies in the plane of the wall's. */
const PROUD = 0.012;
/** The stove's place on the west wall, with the chimney outside it. */
const STOVE_Z = -0.3;

const roofPlan: RoofPlan = { halfX: OUTER.x, halfZ: OUTER.z, pitch: 38, eave: 0.55, gable: 0.4, porchTo: PORCH_TO + 0.2, porchPitch: 11, porchHalfX: PORCH_HALF + 0.1, thickness: 0.16 };
const roofTan = Math.tan((roofPlan.pitch * Math.PI) / 180);
const ridgeY = EAVES + OUTER.z * roofTan + roofPlan.thickness / Math.cos((roofPlan.pitch * Math.PI) / 180);
/** The porch roof's underside at a point along z, for posts and the beam. */
const porchCeilingAt = (z: number) => EAVES - (z - OUTER.z) * Math.tan((roofPlan.porchPitch * Math.PI) / 180);

// --- The paths and the jetty, which the world's land cover follows

const STEPS_FOOT = PORCH_TO + 1.3;
const JETTY_X = 8.5;
const shore = shoreSouthOf(JETTY_X, 10);
/** The jetty starts on land and runs out over the water. */
const JETTY = { from: shore - 2.4, to: shore + 12, width: 1.6, deck: LAKE_LEVEL + 0.55 };
const paths = {
  jetty: [DOOR_X, STEPS_FOOT - 0.2, 1.4, 9.8, 3.6, 12.6, 6.4, 15.2, JETTY_X, JETTY.from - 0.6],
  firePit: [1.4, 9.8, -2.4, 11.2, -6.2, 12.4],
  woods: [-5.4, -2, -7.4, -9, -9.6, -18, -12, -30, -18, -46, -27, -64, -40, -84, -52, -104, -60, -126],
};
const FIRE_PIT: [number, number] = [-8.6, 13.2];
const footprints = [
  { minX: PAD.minX, maxX: PAD.maxX, minZ: PAD.minZ, maxZ: PORCH_TO + 0.1 },
  { minX: -OUTER.x - 0.75, maxX: -OUTER.x + 0.1, minZ: STOVE_Z - 0.6, maxZ: STOVE_Z + 0.6 },
];

const built = buildLakeside(paths, footprints);
const ground = (x: number, z: number) => built.heights.sample(x, z);

// --- Materials

const materials: Record<string, Record<string, unknown>> = {
  'cottage-logs': { name: 'Pine logs', color: '#f4e9dc', texture: 'texture.cottage-logs', tileSize: 1.4, roughness: 0.85 },
  'pine-boards': { name: 'Knotty pine boards', color: '#f6ebdc', texture: 'texture.cottage-pine-boards', tileSize: 1.2, roughness: 0.72 },
  'oak-floor': { name: 'Oak floorboards', color: '#f2e6d6', texture: 'texture.cottage-oak-floor', tileSize: 1.4, roughness: 0.55 },
  fieldstone: { name: 'Fieldstone', color: '#f0ebe4', texture: 'texture.cottage-fieldstone', tileSize: 1.6, roughness: 0.92 },
  'deck-boards': { name: 'Weathered deck boards', color: '#efe6da', texture: 'texture.cottage-deck', tileSize: 1.8, roughness: 0.85 },
  limewash: { name: 'Limewash plaster', color: '#fbf4e8', texture: 'texture.cottage-plaster', tileSize: 2.0, roughness: 0.9 },
  'kitchen-tiles': { name: 'Cream and sage tiles', color: '#ffffff', texture: 'texture.cottage-tiles', tileSize: 0.6, roughness: 0.35 },
  'folk-rug': { name: 'Folk wool rug', color: '#ffffff', texture: 'texture.cottage-rug', tileSize: 2.6, roughness: 1 },
  'knit-wool': { name: 'Chunky knit wool', color: '#ffffff', texture: 'texture.cottage-wool', tileSize: 0.9, roughness: 1 },
  'garden-soil': { name: 'Garden soil', color: '#ffffff', texture: 'texture.cottage-soil', tileSize: 1.2, roughness: 1 },
  'trim-cream': { name: 'Cream painted trim', color: '#e9dfca', roughness: 0.7 },
  'dark-oak': { name: 'Dark oak', color: '#4a3222', roughness: 0.75 },
  'honey-wood': { name: 'Honey wood', color: '#a46f3d', roughness: 0.7 },
  'iron-black': { name: 'Black iron', color: '#1e1c1b', roughness: 0.5, metalness: 0.6 },
  'bulb-warm': { name: 'Warm bulb', color: '#000000', emissive: '#ffcb78', emissiveIntensity: 3.2 },
  'shade-glow': { name: 'Lit linen shade', color: '#f3e3c8', emissive: '#ffd59a', emissiveIntensity: 1.4 },
};

// --- Boxes

const boxes: Record<string, unknown>[] = [];
function box(id: string, center: readonly number[], size: readonly number[], material?: string, invisible = false): void {
  boxes.push({ id, center: r3(center), halfExtents: r3(size.map((v) => v / 2)), ...(material ? { material } : {}), ...(invisible ? { invisible: true } : {}) });
}
/** A box from its two corners. */
function span(id: string, [x0, x1]: [number, number], [y0, y1]: [number, number], [z0, z1]: [number, number], material?: string, invisible = false): void {
  box(id, [(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2], [x1 - x0, y1 - y0, z1 - z0], material, invisible);
}

// The plinth, the floor, the porch deck and the skirt under it.
span('plinth', [-OUTER.x - 0.05, OUTER.x + 0.05], [GROUND - 0.6, F - 0.12], [-OUTER.z - 0.05, OUTER.z + 0.05], 'fieldstone');
span('floor', [-OUTER.x, OUTER.x], [F - 0.12, F], [-OUTER.z, OUTER.z], 'oak-floor');
span('porch-deck', [-PORCH_HALF, PORCH_HALF], [F - 0.1, F], [OUTER.z, PORCH_TO], 'deck-boards');
span('porch-skirt', [-PORCH_HALF + 0.08, PORCH_HALF - 0.08], [GROUND - 0.4, F - 0.1], [OUTER.z, PORCH_TO - 0.08], 'dark-oak');

// No beams under the ceiling: the life-sim camera hides a ceiling but not boxes, so they would float over the room.

// The fieldstone chimney on the west gable, and the hearth inside it.
const chimneyTop = ridgeY + 0.9;
span('chimney', [-OUTER.x - 0.72, -OUTER.x], [GROUND - 0.4, chimneyTop], [STOVE_Z - 0.55, STOVE_Z + 0.55], 'fieldstone');
span('chimney-cap', [-OUTER.x - 0.8, -OUTER.x + 0.08], [chimneyTop, chimneyTop + 0.1], [STOVE_Z - 0.63, STOVE_Z + 0.63], 'iron-black');
span('hearth-wall', [INNER.west, INNER.west + 0.07], [F, F + 2.25], [STOVE_Z - 0.85, STOVE_Z + 0.85], 'fieldstone');
span('hearth-pad', [INNER.west, INNER.west + 1.05], [F, F + 0.07], [STOVE_Z - 0.8, STOVE_Z + 0.8], 'fieldstone');
span('mantel', [INNER.west, INNER.west + 0.26], [F + 1.5, F + 1.58], [STOVE_Z - 0.95, STOVE_Z + 0.95], 'dark-oak');

// Rugs: the folk rug in the living room and a knitted one by the bed.
span('rug-living', [-4.1, -1.55], [F, F + 0.012], [STOVE_Z - 0.95, STOVE_Z + 1.05], 'folk-rug');

// --- Walls, doors and windows

interface Window { wall: 'south' | 'west' | 'east' | 'north'; at: number; width: number; height: number; sill: number }
const WINDOWS: (Window & { id: string })[] = [
  { id: 'window-sw', wall: 'south', at: -3.1, width: 1.3, height: 1.3, sill: 0.8 },
  { id: 'window-se', wall: 'south', at: 3.0, width: 1.4, height: 1.3, sill: 0.8 },
  { id: 'window-west', wall: 'west', at: 2.4, width: 0.9, height: 1.1, sill: 1.0 },
  { id: 'window-kitchen', wall: 'east', at: -1.2, width: 1.0, height: 0.9, sill: 1.2 },
  { id: 'window-bed', wall: 'north', at: 0.35, width: 1.0, height: 0.7, sill: 1.45 },
];
/** Each wall goes round the room so that its left side faces in. `along` turns a plan coordinate into a distance from the wall's start. */
const WALLS = {
  south: { from: [-W.x, W.z], to: [W.x, W.z], along: (v: number) => v + W.x },
  east: { from: [W.x, W.z], to: [W.x, -W.z], along: (v: number) => W.z - v },
  north: { from: [W.x, -W.z], to: [-W.x, -W.z], along: (v: number) => W.x - v },
  west: { from: [-W.x, -W.z], to: [-W.x, W.z], along: (v: number) => v + W.z },
} as const;
const walls = (Object.keys(WALLS) as (keyof typeof WALLS)[]).map((side) => {
  const wall = WALLS[side];
  const openings = [
    ...(side === 'south' ? [{ id: 'front-door', kind: 'door', offset: round(wall.along(DOOR_X) - 0.5), width: 1.0, height: 2.1 }] : []),
    ...WINDOWS.filter((w) => w.wall === side).map((w) => ({ id: w.id, kind: 'window', offset: round(wall.along(w.at) - w.width / 2), width: w.width, height: w.height, sill: w.sill })),
  ];
  return { id: `wall-${side}`, from: wall.from, to: wall.to, y: F, height: WALL_H, thickness: T, materials: { left: side === 'east' ? 'limewash' : 'pine-boards', right: 'cottage-logs' }, ...(openings.length ? { openings } : {}) };
});

/** Cream frames round each window on both faces, a cross of glazing bars, and a sill outside. */
for (const w of WINDOWS) {
  const alongX = w.wall === 'south' || w.wall === 'north';
  const face = w.wall === 'south' ? W.z : w.wall === 'north' ? -W.z : w.wall === 'east' ? W.x : -W.x;
  const out = w.wall === 'south' || w.wall === 'east' ? 1 : -1;
  const y0 = F + w.sill;
  const y1 = y0 + w.height;
  const at = (a: [number, number], y: [number, number], n: [number, number]) => (alongX ? [a, y, n] : [n, y, a]) as [[number, number], [number, number], [number, number]];
  const frame = 0.07;
  for (const side of [-1, 1]) {
    const n: [number, number] = [face + side * (T / 2) - 0.02, face + side * (T / 2) + 0.02];
    // Each piece stands PROUD into the opening: an edge laid in the plane of the wall's own reveal fights it for the same pixels and flickers.
    span(`${w.id}-head-${side > 0 ? 'o' : 'i'}`, ...at([w.at - w.width / 2 - frame, w.at + w.width / 2 + frame], [y1 - PROUD, y1 + frame], n), 'trim-cream');
    span(`${w.id}-left-${side > 0 ? 'o' : 'i'}`, ...at([w.at - w.width / 2 - frame, w.at - w.width / 2 + PROUD], [y0, y1], n), 'trim-cream');
    span(`${w.id}-right-${side > 0 ? 'o' : 'i'}`, ...at([w.at + w.width / 2 - PROUD, w.at + w.width / 2 + frame], [y0, y1], n), 'trim-cream');
  }
  span(`${w.id}-bar-v`, ...at([w.at - 0.02, w.at + 0.02], [y0, y1], [face - 0.025, face + 0.025]), 'trim-cream');
  span(`${w.id}-bar-h`, ...at([w.at - w.width / 2, w.at + w.width / 2], [y0 + w.height / 2 - 0.02, y0 + w.height / 2 + 0.02], [face - 0.025, face + 0.025]), 'trim-cream');
  const sillN: [number, number] = out > 0 ? [face + T / 2 - 0.02, face + T / 2 + 0.12] : [face - T / 2 - 0.12, face - T / 2 + 0.02];
  span(`${w.id}-sill`, ...at([w.at - w.width / 2 - 0.12, w.at + w.width / 2 + 0.12], [y0 - 0.05, y0 + PROUD], sillN), 'trim-cream');
}
// The front door's frame, and its leaf standing open against the wall inside.
// The jambs line the opening through the wall's whole thickness, standing PROUD of its sides, and the heads
// come down PROUD below its top: laid flush, each face shared the wall's plane and the doorway flickered.
for (const side of [-1, 1]) span(`door-frame-${side > 0 ? 'o' : 'i'}`, [DOOR_X - 0.57, DOOR_X + 0.57], [F + 2.1 - PROUD, F + 2.18], [W.z + side * (T / 2) - 0.02, W.z + side * (T / 2) + 0.02], 'trim-cream');
for (const [name, x] of [['west', DOOR_X - 0.57], ['east', DOOR_X + 0.5 - PROUD]] as const) span(`door-jamb-${name}`, [x, x + 0.07 + PROUD], [F, F + 2.1 - PROUD], [W.z - T / 2 - 0.02, W.z + T / 2 + 0.02], 'trim-cream');
// The leaf is opened right back, flat to the wall west of the door (the dresser has the wall to the east).
// Standing square to the wall it reached 0.95 m into the room beside the doorway, where the camera that
// follows her in passed it at arm's length and it filled a third of the screen.
span('door-leaf', [DOOR_X - 0.57 - 0.95, DOOR_X - 0.57], [F, F + 2.05], [W.z - T / 2 - 0.09, W.z - T / 2 - 0.04], 'honey-wood');

// --- The porch: posts, a beam, railings, festoon lights and the steps

const POST_X = [-PORCH_HALF + 0.12, -2.2, DOOR_X + 1.0, PORCH_HALF - 0.12];
const postZ = PORCH_TO - 0.12;
const beamBottom = porchCeilingAt(postZ) - 0.22;
for (const [i, x] of POST_X.entries()) span(`porch-post-${i + 1}`, [x - 0.08, x + 0.08], [F, beamBottom], [postZ - 0.08, postZ + 0.08], 'honey-wood');
span('porch-beam', [-PORCH_HALF, PORCH_HALF], [beamBottom, beamBottom + 0.2], [postZ - 0.09, postZ + 0.09], 'honey-wood');
// Railings along the front, leaving the steps open, and down each end.
const railRuns: { id: string; x: [number, number]; z: [number, number] }[] = [
  { id: 'rail-front-west', x: [-PORCH_HALF + 0.12, DOOR_X - 0.65], z: [postZ, postZ] },
  { id: 'rail-front-east', x: [DOOR_X + 0.65, PORCH_HALF - 0.12], z: [postZ, postZ] },
  { id: 'rail-west', x: [-PORCH_HALF + 0.12, -PORCH_HALF + 0.12], z: [OUTER.z + 0.05, postZ] },
  { id: 'rail-east', x: [PORCH_HALF - 0.12, PORCH_HALF - 0.12], z: [OUTER.z + 0.05, postZ] },
];
for (const run of railRuns) {
  const alongX = run.x[0] !== run.x[1];
  const [a0, a1] = alongX ? run.x : run.z;
  const across = alongX ? run.z[0] : run.x[0];
  const rail = (id: string, y: [number, number], thick: number) =>
    alongX ? span(id, [a0, a1], y, [across - thick, across + thick], 'honey-wood') : span(id, [across - thick, across + thick], y, [a0, a1], 'honey-wood');
  rail(`${run.id}-top`, [F + 0.86, F + 0.93], 0.05);
  rail(`${run.id}-bottom`, [F + 0.1, F + 0.15], 0.035);
  const count = Math.max(1, Math.floor((a1 - a0) / 0.32));
  for (let i = 1; i < count; i++) {
    const a = a0 + ((a1 - a0) * i) / count;
    if (alongX) span(`${run.id}-${i}`, [a - 0.02, a + 0.02], [F + 0.15, F + 0.86], [across - 0.02, across + 0.02], 'honey-wood');
    else span(`${run.id}-${i}`, [across - 0.02, across + 0.02], [F + 0.15, F + 0.86], [a - 0.02, a + 0.02], 'honey-wood');
  }
}
// Festoon bulbs hung in swags between the posts, under the beam. The beam is low at the porch's front, so
// they hang at head height: none over the steps, where they would be in the way of anyone coming up them.
for (let p = 0; p + 1 < POST_X.length; p++) {
  const x0 = POST_X[p]!;
  const x1 = POST_X[p + 1]!;
  const n = Math.max(3, Math.round((x1 - x0) / 0.45));
  for (let i = 1; i < n; i++) {
    const t = i / n;
    const sag = 0.28 * 4 * t * (1 - t);
    const x = x0 + (x1 - x0) * t;
    if (Math.abs(x - DOOR_X) < 0.95) continue;
    box(`festoon-${p + 1}-${i}`, [x, beamBottom - 0.05 - sag, postZ - 0.02], [0.06, 0.08, 0.06], 'bulb-warm');
  }
}
const stairs = [
  { id: 'porch-steps', from: r3([DOOR_X, GROUND, STEPS_FOOT]), to: r3([DOOR_X, F, PORCH_TO]), width: 1.2, material: 'deck-boards' },
];

// --- The jetty

const jettyHalf = JETTY.width / 2;
const headFrom = JETTY.to - 2.6;
const landEnd = JETTY.from + 0.9;
stairs.push({ id: 'jetty-step', from: r3([JETTY_X, ground(JETTY_X, JETTY.from), JETTY.from]), to: r3([JETTY_X, JETTY.deck, landEnd]), width: JETTY.width, material: 'deck-boards' });
span('jetty-deck', [JETTY_X - jettyHalf, JETTY_X + jettyHalf], [JETTY.deck - 0.1, JETTY.deck], [landEnd, headFrom], 'deck-boards');
span('jetty-head', [JETTY_X - 1.9, JETTY_X + 1.9], [JETTY.deck - 0.1, JETTY.deck], [headFrom, JETTY.to], 'deck-boards');
for (let z = landEnd + 1.2, i = 1; z < JETTY.to; z += 2.1, i++) {
  // Each post stands PROUD of the deck's edge: flush, its face and the boards' edge shared a plane.
  const half = (z < headFrom ? jettyHalf - 0.08 : 1.82) + PROUD;
  for (const side of [-1, 1]) span(`jetty-post-${i}${side > 0 ? 'e' : 'w'}`, [JETTY_X + side * half - 0.08, JETTY_X + side * half + 0.08], [LAKE_LEVEL - 1.6, JETTY.deck + 0.05], [z - 0.08, z + 0.08], 'dark-oak');
}
// Nobody walks off the jetty into the lake: unseen walls along its edges.
span('jetty-edge-west', [JETTY_X - jettyHalf - 0.05, JETTY_X - jettyHalf], [JETTY.deck, JETTY.deck + 1.2], [landEnd, headFrom], undefined, true);
span('jetty-edge-east', [JETTY_X + jettyHalf, JETTY_X + jettyHalf + 0.05], [JETTY.deck, JETTY.deck + 1.2], [landEnd, headFrom], undefined, true);
span('jetty-head-edge', [JETTY_X - 1.95, JETTY_X + 1.95], [JETTY.deck, JETTY.deck + 1.2], [JETTY.to, JETTY.to + 0.05], undefined, true);
for (const side of [-1, 1]) span(`jetty-head-side-${side > 0 ? 'e' : 'w'}`, [JETTY_X + side * 1.9 - 0.025, JETTY_X + side * 1.9 + 0.025], [JETTY.deck, JETTY.deck + 1.2], [headFrom, JETTY.to], undefined, true);

// The vegetable patch beside the raised beds, and the world's edge, which the hills hide.
span('pumpkin-patch', [GARDEN.minX + 1.2, GARDEN.maxX - 1.2], [GROUND - 0.05, GROUND + 0.04], [GARDEN.maxZ - 3.4, GARDEN.maxZ - 1.6], 'garden-soil');
const EDGE = 150;
span('edge-north', [-EDGE, EDGE], [GROUND - 30, GROUND + 80], [-EDGE - 1, -EDGE], undefined, true);
span('edge-south', [-EDGE, EDGE], [GROUND - 30, GROUND + 80], [EDGE, EDGE + 1], undefined, true);
span('edge-west', [-EDGE - 1, -EDGE], [GROUND - 30, GROUND + 80], [-EDGE, EDGE], undefined, true);
span('edge-east', [EDGE, EDGE + 1], [GROUND - 30, GROUND + 80], [-EDGE, EDGE], undefined, true);

// --- The roof, built from the textures

async function writeRoof(): Promise<boolean> {
  const manifest = JSON.parse(await readFile(join(projectDir, 'assets/manifest.json'), 'utf8')) as { assets: { id: string; uri: string }[] };
  const file = (id: string) => manifest.assets.find((asset) => asset.id === id)?.uri;
  const needed = { shingles: file('texture.cottage-shingles'), logs: file('texture.cottage-logs'), boards: file('texture.cottage-pine-boards') };
  if (!needed.shingles || !needed.logs || !needed.boards) {
    const message = 'The roof needs texture.cottage-shingles, -logs and -pine-boards: make them with tools/make-textures.ts --set cottage';
    if (!values['leave-out-missing']) throw new Error(message);
    console.warn(`${message}. The scene is written without its roof.`);
    return false;
  }
  const bytes = buildRoofGlb(roofPlan, {
    shingles: new Uint8Array(await readFile(join(projectDir, needed.shingles))),
    logs: new Uint8Array(await readFile(join(projectDir, needed.logs))),
    boards: new Uint8Array(await readFile(join(projectDir, needed.boards))),
  }, 'Yuri3DEngine tools/make-cottage.ts');
  const relative = 'runtime/props/cottage-roof.glb';
  const sourcesPath = join(projectDir, 'assets/sources.json');
  const sources = JSON.parse(await readFile(sourcesPath, 'utf8')) as Record<string, unknown>[];
  const sha256 = createHash('sha256').update(bytes).digest('hex');
  const entry = {
    id: 'prop.cottage-roof',
    kind: 'glb',
    file: relative,
    sha256,
    source: 'Generated by tools/make-cottage.ts from texture.cottage-shingles, texture.cottage-logs and texture.cottage-pine-boards',
    license: { name: 'Apache-2.0', url: 'https://www.apache.org/licenses/LICENSE-2.0', credit: 'The Yuri3DEngine contributors; textures made with Qwen-Image (Apache-2.0)', status: 'terms', allowRedistribution: true, allowCommercial: true, allowViolent: true },
    label: 'Cottage roof',
    category: 'Buildings/Cottage',
  };
  const index = sources.findIndex((source) => source.id === entry.id);
  if (index >= 0 && sources[index]!['sha256'] === sha256) return true;
  if (values['dry-run']) {
    console.log('Would write prop.cottage-roof.');
    return true;
  }
  if (index >= 0) sources[index] = entry;
  else sources.push(entry);
  await mkdir(dirname(join(projectDir, 'assets', relative)), { recursive: true });
  await writeFile(join(projectDir, 'assets', relative), bytes);
  await writeFile(sourcesPath, `${JSON.stringify(sources, null, 2)}\n`);
  execFileSync(process.execPath, [join(import.meta.dirname, 'import-assets.ts'), projectDir], { stdio: 'inherit' });
  console.log('Wrote prop.cottage-roof');
  return true;
}
const hasRoof = await writeRoof();

// --- Furniture

const furnisher = await Furnisher.open(projectDir, values['leave-out-missing']);
const models = furnisher.models;
// Its collider fills the space the roof covers, so that the life-sim camera fades the roof like a wall when it
// looks down at someone inside (a model without one never fades). It spans all the roof does: the eaves at
// the back and the porch's roof at the front, down to that roof's low edge, still above anyone's head. Cut to
// the walls, it missed a camera looking in over the porch, whose sight passed under it and through the roof.
const roofRise = round(ridgeY - EAVES);
const roofDrop = round(EAVES - porchCeilingAt(roofPlan.porchTo));
const roofZ = [-(OUTER.z + roofPlan.eave), roofPlan.porchTo] as const;
const roofHalfX = Math.max(OUTER.x + roofPlan.gable, roofPlan.porchHalfX);
if (hasRoof) models.push({ id: 'roof', asset: 'prop.cottage-roof', position: r3([0, EAVES, 0]), collider: { offset: r3([0, (roofRise - roofDrop) / 2, (roofZ[0] + roofZ[1]) / 2]), halfExtents: r3([roofHalfX, (roofRise + roofDrop) / 2, (roofZ[1] - roofZ[0]) / 2]) } });
const place = (piece: Piece, walls: Walls = INNER) => furnisher.place(piece, walls);
/** Outside, a piece stands on the ground under its middle. */
const outside = (piece: Omit<Piece, 'y'>) => place({ ...piece, y: ground(piece.at[0], piece.at[1]) });

// The living room, round the stove on the west wall.
const hearthWalls: Walls = { ...INNER, west: INNER.west + 0.07 };
const stove = await place({ id: 'wood-stove', prop: 'wood-stove', fit: { height: 1.05 }, faces: 'east', at: [0, STOVE_Z], against: 'west', y: F + 0.07 }, hearthWalls);
span('stove-flue', [middle(stove.x) - 0.08, middle(stove.x) + 0.08], [stove.top - 0.05, EAVES], [STOVE_Z - 0.08, STOVE_Z + 0.08], 'iron-black');
const sofa = await place({ id: 'sofa', prop: 'sofa', fit: { width: 2.0 }, faces: 'west', at: [-1.45, STOVE_Z + 0.15], y: F });
const coffeeTable = await place({ id: 'coffee-table', prop: 'rustic-coffee-table', fit: { long: 1.05 }, faces: 'west', at: [-2.95, STOVE_Z + 0.1], y: F });
const armchair = await place({ id: 'armchair', prop: 'armchair', fit: { height: 1.05 }, faces: 'south', turn: -0.5, at: [-3.45, -2.2], y: F });
const lamp = await place({ id: 'reading-lamp', prop: 'reading-lamp', fit: { height: 1.6 }, faces: 'south', at: [-4.45, -3.2], y: F });
await place({ id: 'bookcase', prop: 'cottage-bookcase', fit: { height: 1.95 }, faces: 'south', at: [-2.55, 0], against: 'north', y: F });
await place({ id: 'record-player', prop: 'record-player', fit: { height: 0.95 }, faces: 'south', at: [-1.35, 0], against: 'north', y: F });
// The writing desk under the west window, and its chair.
const desk = await place({ id: 'writing-desk', prop: 'writing-desk', fit: { height: 0.95 }, faces: 'east', at: [0, 2.4], against: 'west', y: F });
await place({ id: 'desk-chair', prop: 'windsor-chair', fit: { height: 0.95 }, faces: 'west', at: [desk.x[1] + 0.42, middle(desk.z)], y: F });

// The bed against the north wall, under its little window, with a table beside it and the wardrobe.
const bed = await place({ id: 'bed', prop: 'cottage-bed', fit: { long: 2.15 }, faces: 'south', at: [0.35, 0], against: 'north', y: F });
const bedside = await place({ id: 'bedside-table', prop: 'bedside-table', fit: { height: 0.72 }, faces: 'south', at: [bed.x[1] + 0.3, 0], against: 'north', y: F });
const wardrobe = await place({ id: 'wardrobe', prop: 'pine-wardrobe', fit: { height: 2.0 }, faces: 'south', at: [bedside.x[1] + 0.7, 0], against: 'north', y: F });
await place({ id: 'pothos', prop: 'pothos-pot', fit: { height: 0.4 }, faces: 'south', at: [middle(wardrobe.x), middle(wardrobe.z)], y: wardrobe.top, collider: false });
span('rug-bed', [bed.x[0] - 0.1, bed.x[1] + 0.1], [F, F + 0.012], [bed.z[1] - 0.25, bed.z[1] + 0.85], 'knit-wool');

// The kitchen along the east wall, the dresser by the door and the table in the window.
await place({ id: 'range-cooker', prop: 'range-cooker', fit: { width: 0.9 }, faces: 'west', at: [0, -2.95], against: 'east', y: F });
const counter = await place({ id: 'kitchen-counter', prop: 'kitchen-counter', fit: { width: 1.7 }, faces: 'west', at: [0, -1.2], against: 'east', y: F });
span('backsplash', [INNER.east - 0.02, INNER.east], [counter.surface, Math.min(F + 1.18, counter.surface + 0.55)], [counter.z[0], counter.z[1]], 'kitchen-tiles');
await place({ id: 'dresser', prop: 'kitchen-dresser', fit: { width: 1.05 }, faces: 'north', at: [1.72, 0], against: 'south', y: F });
const table = await place({ id: 'dining-table', prop: 'farmhouse-table', fit: { long: 1.55 }, faces: 'south', at: [3.25, 1.05], y: F });
await place({ id: 'dining-chair-north', prop: 'windsor-chair', fit: { height: 0.95 }, faces: 'south', at: [middle(table.x), table.z[0] - 0.32], y: F });
await place({ id: 'dining-chair-south', prop: 'windsor-chair', fit: { height: 0.95 }, faces: 'north', at: [middle(table.x) + 0.2, table.z[1] + 0.32], y: F });
span('pendant-cord', [middle(table.x) - 0.01, middle(table.x) + 0.01], [F + 1.95, EAVES - 0.22], [middle(table.z) - 0.01, middle(table.z) + 0.01], 'iron-black');
span('pendant-shade', [middle(table.x) - 0.2, middle(table.x) + 0.2], [F + 1.78, F + 1.95], [middle(table.z) - 0.2, middle(table.z) + 0.2], 'shade-glow');
await place({ id: 'fiddle-fig', prop: 'fiddle-fig', fit: { height: 1.7 }, faces: 'west', at: [4.35, 3.1], y: F });

// The porch: rockers either side of the door, flowers at the steps and under the windows.
await place({ id: 'rocker-west', prop: 'porch-rocker', fit: { height: 1.05 }, faces: 'south', turn: 0.25, at: [-3.9, 5.0], y: F });
await place({ id: 'rocker-east', prop: 'porch-rocker', fit: { height: 1.05 }, faces: 'south', turn: -0.25, at: [3.3, 5.0], y: F });
for (const w of WINDOWS.filter((w) => w.wall === 'south')) {
  await place({ id: `${w.id}-flowers`, prop: 'window-box', fit: { width: w.width + 0.1 }, faces: 'south', at: [w.at, W.z + T / 2 + 0.16], y: F + w.sill - 0.32, collider: false });
}
await outside({ id: 'barrel-west', prop: 'flower-barrel', fit: { height: 0.7 }, faces: 'south', at: [DOOR_X - 1.15, STEPS_FOOT - 0.1] });
await outside({ id: 'barrel-east', prop: 'flower-barrel', fit: { height: 0.7 }, faces: 'south', at: [DOOR_X + 1.15, STEPS_FOOT - 0.1] });
for (const [i, at] of ([[-4.3, 7.0], [3.6, 7.0], [-6.3, 4.6], [6.4, 4.8], [6.3, -2.6]] as [number, number][]).entries()) {
  await outside({ id: `hydrangea-${i + 1}`, prop: 'hydrangea', fit: { height: 0.95 + (i % 2) * 0.2 }, faces: 'south', turn: i * 1.3, at });
}
await outside({ id: 'woodpile', prop: 'woodpile', fit: { long: 1.7 }, faces: 'west', at: [-OUTER.x - 0.55, 2.0] });

// The kitchen garden behind its picket fence, with a gate toward the cottage.
const fence = async (id: string, at: [number, number], faces: 'south' | 'east') => outside({ id, prop: 'picket-fence', fit: { width: 2.0 }, faces, at });
for (let i = 0; i < 5; i++) {
  const x = GARDEN.minX + 1 + i * 2 - 0.5;
  await fence(`fence-north-${i + 1}`, [x + 0.5, GARDEN.minZ], 'south');
  await fence(`fence-south-${i + 1}`, [x + 0.5, GARDEN.maxZ], 'south');
}
for (let i = 0; i < 5; i++) {
  const z = GARDEN.minZ + 1.1 + i * 2.2;
  if (i !== 2) await fence(`fence-west-${i + 1}`, [GARDEN.minX - 0.5, z], 'east');
  await fence(`fence-east-${i + 1}`, [GARDEN.maxX - 0.5, z], 'east');
}
for (let i = 0; i < 3; i++) await outside({ id: `raised-bed-${i + 1}`, prop: 'raised-bed', fit: { long: 2.1 }, faces: 'east', at: [GARDEN.minX + 2 + i * 2.6, -2.1] });
await outside({ id: 'wheelbarrow', prop: 'wheelbarrow', fit: { long: 1.4 }, faces: 'west', turn: 0.4, at: [GARDEN.maxX - 2.0, 3.9] });

// The fire pit on the way down to the water, with a bench, and lanterns along the path.
const firePit = await outside({ id: 'fire-pit', prop: 'fire-pit', fit: { long: 1.25 }, faces: 'south', at: FIRE_PIT });
await outside({ id: 'fire-bench', prop: 'garden-bench', fit: { width: 1.5 }, faces: 'south', at: [FIRE_PIT[0], FIRE_PIT[1] - 1.75] });
await outside({ id: 'fire-chair', prop: 'adirondack-chair', fit: { height: 0.95 }, faces: 'east', turn: 0.5, at: [FIRE_PIT[0] - 1.8, FIRE_PIT[1] + 0.5] });
const lanterns: Placed[] = [];
// Beside the path to the jetty, on its east side, not on it.
for (const [i, at] of ([[3.3, 10.2], [8.0, 15.4]] as [number, number][]).entries()) lanterns.push(await outside({ id: `path-lantern-${i + 1}`, prop: 'lantern-post', fit: { height: 1.9 }, faces: 'west', at }));

// The jetty's head: two chairs looking out over the lake, a lantern, and the boat tied alongside.
for (const [i, dx] of [-0.85, 0.85].entries()) await place({ id: `jetty-chair-${i + 1}`, prop: 'adirondack-chair', fit: { height: 0.95 }, faces: 'south', turn: dx > 0 ? -0.15 : 0.15, at: [JETTY_X + dx, JETTY.to - 1.2], y: JETTY.deck });
const jettyLantern = await place({ id: 'jetty-lantern', prop: 'lantern-post', fit: { height: 1.9 }, faces: 'west', at: [JETTY_X + 1.65, headFrom + 0.3], y: JETTY.deck, collider: false });
await place({ id: 'rowboat', prop: 'rowboat', fit: { long: 3.3 }, faces: 'south', turn: 0.08, at: [JETTY_X - 2.7, headFrom - 0.4], y: LAKE_LEVEL - 0.28, collider: false });

// --- Lights: lamps inside, festoons, lanterns and the fire outside. The sun and sky are the world's.

const light = (id: string, p: readonly number[], color: string, intensity: number, range: number, extra: Record<string, unknown> = {}) => ({ id, kind: 'point', position: r3(p), color, intensity, range, ...extra });
const lanternAt = (p: Placed): V3 => [middle(p.x), p.top - 0.45, middle(p.z)];
const lights = [
  light('stove-fire', [stove.x[1] + 0.25, F + 0.45, STOVE_Z], '#ff8a3c', 2.6, 5.5, { flicker: 0.22 }),
  light('reading-lamp', [middle(lamp.x) + 0.15, lamp.top - 0.25, middle(lamp.z) + 0.15], '#ffd29a', 1.6, 4.5),
  light('bedside-lamp', [middle(bedside.x), bedside.top + 0.25, middle(bedside.z) + 0.1], '#ffc98c', 1.2, 3.5),
  light('desk-lamp', [middle(desk.x) + 0.1, desk.top + 0.1, middle(desk.z)], '#ffe3b5', 1.0, 3),
  light('dining-pendant', [middle(table.x), F + 1.7, middle(table.z)], '#ffd8a6', 2.2, 5.5),
  light('room-glow', [0, EAVES - 0.4, 0.4], '#ffcf9c', 1.3, 9),
  light('festoon-west', [-2.8, beamBottom - 0.3, postZ - 0.3], '#ffc070', 1.5, 5.5),
  light('festoon-east', [3.0, beamBottom - 0.3, postZ - 0.3], '#ffc070', 1.5, 5.5),
  ...lanterns.map((p, i) => light(`path-lantern-${i + 1}`, lanternAt(p), '#ffb45a', 1.4, 5.5, { flicker: 0.05 })),
  light('fire-pit', [middle(firePit.x), firePit.top + 0.25, middle(firePit.z)], '#ff7a2a', 3.4, 7.5, { flicker: 0.35 }),
  light('jetty-lantern', lanternAt(jettyLantern), '#ffb45a', 1.6, 6.5, { flicker: 0.05 }),
];

// --- The home: one unit, with the anchors a resident's mind names (SPEC §40.7)

const deckY = (y: number) => round(y + 0.02);
const units = [{
  id: 'cottage',
  label: 'Lakeside Cottage',
  floor: 0,
  // Its floor is where the bounds start: the runtime plans routes on a storey at each unit's lowest point.
  bounds: { min: r3([-W.x, F, -W.z]), max: r3([W.x, EAVES, PORCH_TO]) },
  arrival: [round(DOOR_X), deckY(F), round(5.2)],
  spawn: [-0.6, deckY(F), 1.7],
  anchors: {
    door: [round(DOOR_X), deckY(F), round(W.z - 0.6)],
    bed: [round(bed.x[1] + 0.35), deckY(F), round(middle(bed.z) + 0.3)],
    desk: [round(desk.x[1] + 0.75), deckY(F), round(middle(desk.z))],
    // In front of the sofa, halfway to the coffee table.
    seat: [round((sofa.x[0] + coffeeTable.x[1]) / 2), deckY(F), round(middle(sofa.z))],
    window: [-3.1, deckY(F), round(W.z - 0.65)],
    hearth: [round(stove.x[1] + 1.0), deckY(F), round(STOVE_Z + 1.0)],
    armchair: [round(middle(armchair.x) + 0.4), deckY(F), round(armchair.z[1] + 0.35)],
    kitchen: [round(counter.x[0] - 0.55), deckY(F), round(middle(counter.z))],
    table: [round(middle(table.x) - 1.1), deckY(F), round(middle(table.z))],
    porch: [-3.1, deckY(F), 4.6],
    garden: [round(GARDEN.minX + 4.6), deckY(GROUND), 0.9],
    firepit: [round(FIRE_PIT[0] + 1.6), deckY(ground(FIRE_PIT[0] + 1.6, FIRE_PIT[1])), round(FIRE_PIT[1])],
    jetty: [round(JETTY_X), deckY(JETTY.deck), round(JETTY.to - 2.2)],
  },
}];

// --- Scene, profile and project

// Trees are kept off the lawn, the garden, the fire pit, the path to the jetty and the track into the woods.
const ellipse = (cx: number, cz: number, rx: number, rz: number, n = 40): [number, number][] =>
  Array.from({ length: n }, (_, i) => [round(cx + Math.cos((i / n) * Math.PI * 2) * rx), round(cz + Math.sin((i / n) * Math.PI * 2) * rz)]);
const strip = (flat: number[], width: number): [number, number][][] => {
  const out: [number, number][][] = [];
  for (let i = 0; i + 3 < flat.length; i += 2) {
    const [ax, az, bx, bz] = [flat[i]!, flat[i + 1]!, flat[i + 2]!, flat[i + 3]!];
    const length = Math.hypot(bx - ax, bz - az);
    const nx = (-(bz - az) / length) * (width / 2);
    const nz = ((bx - ax) / length) * (width / 2);
    out.push([[ax + nx, az + nz], [bx + nx, bz + nz], [bx - nx, bz - nz], [ax - nx, az - nz]].map(([x, z]) => [round(x!), round(z!)] as [number, number]));
  }
  return out;
};
const clear = [ellipse(3, 7, 25, 17), ...strip(paths.woods, 5)];

const scene = {
  schemaVersion: 1,
  id: 'cottage',
  controlled: 'player',
  camera: 'thirdPerson',
  cameras: ['thirdPerson', 'firstPerson', 'lifeSim'],
  artProfile: 'lakeside-evening',
  world: { id: WORLD_ID, viewDistance: 420, clear },
  environment: { time: 17.6, dayOfYear: 228, weather: 'clear', timeScale: 0, cycle: true },
  staticBoxes: boxes,
  models,
  structures: {
    walls,
    ceilings: [{ id: 'ceiling', points: [[INNER.west, INNER.north], [INNER.east, INNER.north], [INNER.east, INNER.south], [INNER.west, INNER.south]], y: EAVES, material: 'pine-boards', light: false }],
    stairs,
  },
  lights,
  units,
  entities: [
    { id: 'player', components: { transform: { position: r3([3.2, ground(3.2, 12.4) + 0.02, 12.4]), yaw: Math.PI }, avatar: { asset: 'vrm.victoria' } } },
  ],
};

const profile = {
  schemaVersion: 1,
  id: 'lakeside-evening',
  name: 'Lakeside evening',
  sky: '#a9c6e0',
  fog: { color: '#c8d3d4', near: 60, far: 460 },
  toneMapping: 'aces',
  exposure: 1.02,
  ambient: { sky: '#d6e2f5', ground: '#4e5a3c', intensity: 0.62 },
  sun: { color: '#ffd7a3', intensity: 2.1, direction: [-0.55, 0.45, 0.7] },
  shadows: { enabled: true, mapSize: 2048 },
  bloom: { strength: 0.32, radius: 0.5, threshold: 1.12 },
  environment: 0.35,
  characters: { outlines: true, toneMapped: true, giEqualization: null },
};

// --- Writing

const worldDir = join(projectDir, 'worlds', WORLD_ID);
const projectPath = join(projectDir, 'project.json');
const project = JSON.parse(await readFile(projectPath, 'utf8')) as { materials?: Record<string, unknown>; scenes: Record<string, string>; artProfiles: Record<string, string>; worlds?: Record<string, string> };
project.materials = { ...project.materials, ...materials };
project.scenes = { ...project.scenes, cottage: 'scenes/cottage.scene.json' };
project.artProfiles = { ...project.artProfiles, 'lakeside-evening': 'profiles/lakeside-evening.json' };
project.worlds = { ...project.worlds, [WORLD_ID]: `worlds/${WORLD_ID}/world.json` };

const writes: [string, string | Uint8Array][] = [
  [projectPath, formatJson(project)],
  [join(projectDir, 'scenes/cottage.scene.json'), formatJson(scene)],
  [join(projectDir, 'profiles/lakeside-evening.json'), formatJson(profile)],
  [join(worldDir, 'world.json'), formatJson(built.world)],
  [join(worldDir, 'terrain.bin'), built.terrain],
  [join(worldDir, 'landcover.bin'), built.landcover],
  ...Object.entries(built.chunks).map(([name, chunk]) => [join(worldDir, 'chunks', `${name}.json`), chunkJson(chunk)] as [string, string]),
];

console.log(`${boxes.length} boxes, ${models.length} models, ${lights.length} lights, ${Object.keys(built.chunks).length} lake chunks; the world is ${HALF * 2} m square`);
if (furnisher.missing.length) console.warn(`Left out, not made yet: ${furnisher.missing.join(', ')}`);
const same = (a: string | Uint8Array | null, b: string | Uint8Array) => a !== null && (typeof b === 'string' ? a === b : Buffer.compare(Buffer.from(a as Uint8Array), Buffer.from(b)) === 0);
const changed: [string, string | Uint8Array, string | Uint8Array | null][] = [];
for (const [path, content] of writes) {
  const before = await readFile(path, typeof content === 'string' ? 'utf8' : undefined).then((b) => (typeof b === 'string' ? b : new Uint8Array(b)), () => null);
  if (!same(before, content)) changed.push([path, content, before]);
}
const names = changed.map(([path]) => path.slice(projectDir.length + 1)).join(', ');
if (values['dry-run']) {
  console.log(changed.length ? `Would write ${names}. Nothing was written.` : 'Nothing would change.');
  process.exit(0);
}
const backups = new Backups(projectDir);
for (const [path, content, before] of changed) {
  if (typeof before === 'string') await backups.keep(path, before);
  await mkdir(dirname(path), { recursive: true });
  await writeFile(path, content);
  console.log(`Wrote ${path.slice(projectDir.length + 1)}`);
}
const report = await validateProject(projectDir);
if (!report.ok) {
  for (const problem of report.problems) console.error(`${problem.file}: ${problem.message}`);
  process.exit(1);
}
console.log('The project validates.');
