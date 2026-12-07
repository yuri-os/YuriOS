import type { BuildingKind } from '@yuri3d/schema';
import { LAND } from '@yuri3d/schema/land';

/**
 * The surfaces a world is drawn with, as layers of one texture array, and what each land class and
 * kind of building is made of. Shared by the mesh builders and the shaders, so their numbers agree.
 */

export interface SurfaceLayer {
  /** The project asset it is drawn from. A missing asset draws as its colour with a little noise. */
  asset: string;
  /** Linear-ish sRGB colour, also the stand-in when the texture is missing. */
  color: [number, number, number];
  /** Metres one repeat of the texture covers. */
  scale: number;
}

export const SURFACE_LAYERS: SurfaceLayer[] = [
  { asset: 'texture.world-grass', color: [0.33, 0.45, 0.2], scale: 3 },
  { asset: 'texture.world-forest-floor', color: [0.3, 0.25, 0.16], scale: 3.5 },
  { asset: 'texture.world-dirt', color: [0.45, 0.36, 0.25], scale: 3 },
  { asset: 'texture.world-rock', color: [0.5, 0.49, 0.46], scale: 6 },
  { asset: 'texture.world-sand', color: [0.78, 0.7, 0.52], scale: 3 },
  { asset: 'texture.world-gravel', color: [0.5, 0.49, 0.47], scale: 2 },
  { asset: 'texture.world-asphalt', color: [0.2, 0.2, 0.21], scale: 4 },
  { asset: 'texture.world-paving', color: [0.48, 0.47, 0.45], scale: 2.5 },
  { asset: 'texture.world-farmland', color: [0.42, 0.33, 0.22], scale: 5 },
  { asset: 'texture.world-meadow', color: [0.42, 0.5, 0.24], scale: 3.5 },
  { asset: 'texture.world-snow', color: [0.92, 0.94, 0.97], scale: 4 },
  { asset: 'texture.world-mud', color: [0.25, 0.22, 0.17], scale: 3 },
  { asset: 'texture.world-plaster', color: [0.86, 0.84, 0.78], scale: 3 },
  // Nine courses to a copy, so a course is the 7.5 cm of a real brick and its joint.
  { asset: 'texture.world-brick', color: [0.6, 0.32, 0.24], scale: 0.7 },
  { asset: 'texture.world-concrete', color: [0.62, 0.62, 0.6], scale: 3.5 },
  { asset: 'texture.world-stone-wall', color: [0.6, 0.56, 0.5], scale: 3 },
  { asset: 'texture.world-roof-tiles', color: [0.55, 0.25, 0.17], scale: 2.5 },
  { asset: 'texture.world-roof-slate', color: [0.25, 0.26, 0.28], scale: 2.5 },
  { asset: 'texture.world-roof-flat', color: [0.4, 0.4, 0.4], scale: 4 },
  { asset: 'texture.world-bark', color: [0.36, 0.28, 0.2], scale: 1.2 },
  { asset: 'texture.wood-floor', color: [0.55, 0.38, 0.22], scale: 2 },
  { asset: 'texture.tiles', color: [0.82, 0.82, 0.8], scale: 1.5 },
  { asset: 'texture.marble-floor', color: [0.85, 0.84, 0.82], scale: 2 },
  { asset: 'texture.plaster', color: [0.9, 0.89, 0.86], scale: 2.5 },
];

/**
 * Layers by short name: `texture.world-brick` is `brick`. The project's own textures, used indoors,
 * are `indoor-` and their name, so `texture.plaster` is `indoor-plaster` and never shadows `plaster`.
 */
export const LAYER = Object.fromEntries(SURFACE_LAYERS.map((layer, index) => [layer.asset.startsWith('texture.world-') ? layer.asset.slice('texture.world-'.length) : `indoor-${layer.asset.replace(/^texture\./, '')}`, index])) as Record<string, number>;
/** A surface with no texture: its colour only. */
export const PAINT = -1;

/** Each land class: the ground layer under it and a tint over that. */
export const LAND_SURFACE: { layer: number; tint: [number, number, number] }[] = (() => {
  const out: { layer: number; tint: [number, number, number] }[] = [];
  const set = (cls: number, layer: string, tint: [number, number, number] = [1, 1, 1]) => {
    out[cls] = { layer: LAYER[layer]!, tint };
  };
  set(LAND.grass, 'grass');
  set(LAND.forest, 'forest-floor');
  set(LAND.scrub, 'meadow', [0.85, 0.85, 0.75]);
  set(LAND.farmland, 'farmland');
  set(LAND.meadow, 'meadow');
  set(LAND.park, 'grass', [0.95, 1.05, 0.95]);
  set(LAND.sand, 'sand');
  set(LAND.rock, 'rock');
  set(LAND.wetland, 'mud', [0.8, 1, 0.75]);
  set(LAND.ice, 'snow');
  set(LAND.paved, 'paving');
  set(LAND.residential, 'grass', [0.95, 0.98, 0.9]);
  set(LAND.water, 'mud');
  set(LAND.road, 'asphalt');
  set(LAND.path, 'dirt');
  set(LAND.rail, 'gravel');
  set(LAND.building, 'paving', [0.8, 0.8, 0.8]);
  for (let i = 0; i < out.length; i++) out[i] ??= { layer: LAYER['grass']!, tint: [1, 1, 1] };
  return out;
})();

/** What a building is made of and painted, decided by its kind and hash so it never changes. */
export interface BuildingLook {
  wallLayer: number;
  wallColor: [number, number, number];
  roofLayer: number;
  roofColor: [number, number, number];
  floorLayer: number;
  floorColor: [number, number, number];
  paint: [number, number, number];
  trim: [number, number, number];
}

const PLASTER_COLORS: [number, number, number][] = [
  [1, 0.97, 0.9], [0.98, 0.9, 0.72], [0.95, 0.82, 0.7], [0.88, 0.92, 0.95], [0.97, 0.95, 0.94], [0.9, 0.95, 0.85], [0.98, 0.86, 0.8], [0.85, 0.82, 0.78],
];
const PAINTS: [number, number, number][] = [[0.93, 0.92, 0.88], [0.9, 0.88, 0.82], [0.86, 0.9, 0.92], [0.94, 0.9, 0.86], [0.88, 0.9, 0.85]];

/** A CSS colour such as #aabbcc or a few names, as 0 to 1 channels. Null if it cannot be read. */
export function parseColour(text: string | undefined): [number, number, number] | null {
  if (!text) return null;
  const names: Record<string, string> = { white: '#f2f0ea', grey: '#9a9a98', gray: '#9a9a98', red: '#a8503c', brown: '#7a5a40', yellow: '#e2c88a', beige: '#dccaa6', orange: '#d89060', pink: '#e0a8a0', green: '#8aa078', blue: '#8aa0b8', black: '#333333', tan: '#c8b090', cream: '#efe6cc', maroon: '#7a3a30', silver: '#b8b8b8' };
  const hex = (names[text.toLowerCase()] ?? text).replace('#', '');
  const full = hex.length === 3 ? hex.split('').map((c) => c + c).join('') : hex;
  if (!/^[0-9a-f]{6}$/i.test(full)) return null;
  return [parseInt(full.slice(0, 2), 16) / 255, parseInt(full.slice(2, 4), 16) / 255, parseInt(full.slice(4, 6), 16) / 255];
}

export function buildingLook(kind: BuildingKind, hash: number, colour?: string, roof?: string): BuildingLook {
  const pick = <T>(items: readonly T[], salt: number) => items[Math.floor(((hash * 9301 + salt * 49297) % 1) * items.length) % items.length]!;
  const r = (salt: number) => (hash * (salt * 7919 + 1) * 104729) % 1;
  let wall: string;
  switch (kind) {
    case 'house': wall = r(1) < 0.72 ? 'plaster' : r(1) < 0.86 ? 'stone-wall' : 'brick'; break;
    case 'apartments': wall = r(1) < 0.55 ? 'plaster' : r(1) < 0.8 ? 'brick' : 'concrete'; break;
    case 'retail': case 'commercial': wall = r(1) < 0.45 ? 'plaster' : r(1) < 0.75 ? 'concrete' : 'brick'; break;
    case 'industrial': wall = r(1) < 0.7 ? 'concrete' : 'brick'; break;
    case 'civic': wall = r(1) < 0.5 ? 'stone-wall' : 'plaster'; break;
    case 'religious': wall = r(1) < 0.55 ? 'plaster' : 'stone-wall'; break;
    case 'shed': wall = r(1) < 0.6 ? 'plaster' : 'concrete'; break;
  }
  const given = parseColour(colour);
  const wallColor: [number, number, number] = given ?? (wall === 'plaster' ? pick(PLASTER_COLORS, 2) : wall === 'brick' ? [1, 0.95 + r(3) * 0.1, 0.9] : [0.95 + r(3) * 0.08, 0.95 + r(3) * 0.06, 0.95]);
  const pitched = roof === 'gabled' || roof === 'hipped';
  const roofLayer = pitched ? (r(4) < 0.7 ? LAYER['roof-tiles']! : LAYER['roof-slate']!) : LAYER['roof-flat']!;
  const roofColor: [number, number, number] = pitched ? [0.85 + r(5) * 0.3, 0.85 + r(5) * 0.2, 0.85 + r(6) * 0.15] : [0.9 + r(5) * 0.15, 0.9 + r(5) * 0.15, 0.9 + r(5) * 0.15];
  const floorLayer = kind === 'house' || kind === 'apartments' ? LAYER['indoor-wood-floor']! : kind === 'religious' || kind === 'civic' ? LAYER['indoor-marble-floor']! : kind === 'industrial' || kind === 'shed' ? LAYER['concrete']! : LAYER['indoor-tiles']!;
  return {
    wallLayer: LAYER[wall]!,
    wallColor,
    roofLayer,
    roofColor,
    floorLayer,
    floorColor: [1, 1, 1],
    paint: pick(PAINTS, 7),
    trim: r(8) < 0.6 ? [0.95, 0.95, 0.93] : [0.25, 0.22, 0.2],
  };
}
