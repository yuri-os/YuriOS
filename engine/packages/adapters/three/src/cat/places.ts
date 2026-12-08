/**
 * Where a cat might go in a unit (SPEC §40.7), read from the scene rather than authored: the rug and
 * the hearth from the boxes, windows from the walls, and the tops of the furniture, found by looking
 * straight down at the drawn models. A cushion is lower than a sofa's back, and only rays know that.
 */
import type { SceneModel, SceneUnit, StaticBox, Structures, Vec3 } from '@yuri3d/schema';
import { structureBoxes } from '@yuri3d/structures';
import { CatNav, type FloorBox, type XZ } from './nav.ts';
import { finish } from './sdf.ts';
import type { PoseName } from './pose.ts';

export type PlaceTag = 'window' | 'warm' | 'soft' | 'high' | 'rug' | 'outdoor' | 'bed' | 'desk' | 'seat' | 'floor';

export interface CatPlace {
  id: string;
  /** Where the cat settles, world space; Y is the surface it lies on. */
  pos: Vec3;
  /** The floor point it walks to first: for a raised place, where it jumps from. */
  approach: XZ;
  /** The way it faces once settled, as a yaw. */
  heading: number;
  poses: readonly PoseName[];
  tags: readonly PlaceTag[];
  weight: number;
  raised: boolean;
}

export interface CatWindow {
  center: Vec3;
  /** Unit vector out of the room, in XZ. */
  outward: XZ;
}

export interface Furniture {
  id: string;
  asset: string;
  box: FloorBox;
  tags: PlaceTag[];
}

export interface CatWorld {
  floorY: number;
  bounds: { minX: number; maxX: number; minZ: number; maxZ: number };
  center: XZ;
  nav: CatNav;
  places: CatPlace[];
  windows: CatWindow[];
  furniture: Furniture[];
}

/** Returns the height of the highest surface under (x, z) between `top` and `bottom`, or null. */
export type SurfaceProbe = (x: number, z: number, top: number, bottom: number) => number | null;

const SKIP = /wardrobe|stove|cooker|range|oven|fire|lamp|plant|pot|fig|pothos|roof|fence|lantern|barrel|hydrangea|woodpile|wheelbarrow|boat|record|tv|television|fridge|sink|bath|toilet|door|stair/i;
const SOFT = /sofa|couch|armchair|bed|cushion|ottoman|pouf|rocker|futon|beanbag/i;
const SEAT = /chair|bench|stool|rocker|seat/i;
const SURFACE = /desk|table|counter|dresser|cabinet|chest|sideboard|shelf|drawer|nightstand|bedside/i;

/** The box of a model's collider, in world space. */
function modelBox(m: SceneModel): FloorBox | null {
  if (!m.collider) return null;
  const [ox, oy, oz] = m.collider.offset ?? [0, 0, 0];
  const [hx, hy, hz] = m.collider.halfExtents;
  const [x, y, z] = m.position;
  return { minX: x + ox - hx, maxX: x + ox + hx, minY: y + oy - hy, maxY: y + oy + hy, minZ: z + oz - hz, maxZ: z + oz + hz };
}

function staticBox(b: StaticBox): FloorBox {
  return {
    minX: b.center[0] - b.halfExtents[0], maxX: b.center[0] + b.halfExtents[0],
    minY: b.center[1] - b.halfExtents[1], maxY: b.center[1] + b.halfExtents[1],
    minZ: b.center[2] - b.halfExtents[2], maxZ: b.center[2] + b.halfExtents[2],
  };
}

/** Window openings in the unit's walls, each with which way is out. */
function windowsOf(structures: Structures | undefined, unit: SceneUnit, center: XZ): CatWindow[] {
  const out: CatWindow[] = [];
  const floorY = unit.bounds.min[1];
  for (const wall of structures?.walls ?? []) {
    const wallY = wall.y ?? 0;
    if (Math.abs(wallY - floorY) > 0.6) continue;
    const dx = wall.to[0] - wall.from[0];
    const dz = wall.to[1] - wall.from[1];
    const len = Math.hypot(dx, dz);
    if (len < 1e-6) continue;
    for (const opening of wall.openings ?? []) {
      if (opening.kind !== 'window') continue;
      const t = (opening.offset + opening.width / 2) / len;
      const cx = wall.from[0] + dx * t;
      const cz = wall.from[1] + dz * t;
      if (cx < unit.bounds.min[0] - 0.5 || cx > unit.bounds.max[0] + 0.5 || cz < unit.bounds.min[2] - 0.5 || cz > unit.bounds.max[2] + 0.5) continue;
      let nx = -dz / len;
      let nz = dx / len;
      if ((cx - center[0]) * nx + (cz - center[1]) * nz < 0) { nx = -nx; nz = -nz; }
      out.push({ center: [cx, wallY + (opening.sill ?? 0.9) + opening.height / 2, cz], outward: [nx, nz] });
    }
  }
  return out;
}

/** Reads a unit's floor, walls, rugs, hearth, windows and furniture into somewhere a cat can live. */
export function catWorldFromScene(unit: SceneUnit, models: readonly SceneModel[], boxes: readonly StaticBox[], structures?: Structures): CatWorld {
  const floorY = unit.bounds.min[1];
  const bounds = { minX: unit.bounds.min[0], maxX: unit.bounds.max[0], minZ: unit.bounds.min[2], maxZ: unit.bounds.max[2] };
  const center: XZ = [(bounds.minX + bounds.maxX) / 2, (bounds.minZ + bounds.maxZ) / 2];
  const inside = (b: FloorBox, margin = 0) => b.maxX > bounds.minX - margin && b.minX < bounds.maxX + margin && b.maxZ > bounds.minZ - margin && b.minZ < bounds.maxZ + margin;
  const level = (b: FloorBox) => b.maxY > floorY - 0.2 && b.minY < floorY + 2.4;

  const obstacles: FloorBox[] = [];
  const furniture: Furniture[] = [];
  for (const m of models) {
    const box = modelBox(m);
    if (!box || !inside(box, 0.3) || !level(box)) continue;
    obstacles.push(box);
    const name = `${m.asset} ${m.id}`;
    const top = box.maxY - floorY;
    if (SKIP.test(name) || top < 0.25 || top > 1.35) continue;
    const tags: PlaceTag[] = [];
    if (SOFT.test(name)) tags.push('soft');
    if (/bed/i.test(name) && !/bedside/i.test(name)) tags.push('bed');
    if (/desk/i.test(name)) tags.push('desk');
    if (SEAT.test(name)) tags.push('seat');
    if (!tags.length && !SURFACE.test(name)) continue;
    furniture.push({ id: m.id, asset: m.asset, box, tags });
  }
  const rugs: { id: string; box: FloorBox }[] = [];
  const allBoxes = [...boxes, ...structureBoxes(structures)];
  for (const b of allBoxes) {
    const box = staticBox(b);
    if (!inside(box) || !level(box)) continue;
    if (/rug|mat\b|carpet|hearth-pad|hearth/i.test(b.id) && box.maxY <= floorY + 0.06) rugs.push({ id: b.id, box });
    obstacles.push(box);
  }
  const nav = new CatNav(bounds, floorY, obstacles);
  const windows = windowsOf(structures, unit, center);

  const places: CatPlace[] = [];
  const headingTo = (from: XZ, to: XZ) => Math.atan2(to[0] - from[0], to[1] - from[1]);
  const addFloor = (id: string, at: XZ, tags: PlaceTag[], poses: PoseName[], weight: number, face?: XZ) => {
    const spot = nav.nearestOpen(at[0], at[1], 0.9);
    if (!spot) return;
    if (places.some((p) => Math.hypot(p.pos[0] - spot[0], p.pos[2] - spot[1]) < 0.35)) return;
    places.push({
      id, pos: [spot[0], floorY, spot[1]], approach: spot, heading: headingTo(spot, face ?? center),
      poses, tags: ['floor', ...tags], weight, raised: false,
    });
  };

  // Warm spots: in front of anything with a fire in it.
  const fires = models.filter((m) => /stove|fire|hearth/i.test(`${m.asset} ${m.id}`) && !/pit/i.test(m.asset));
  for (const f of fires) {
    const box = modelBox(f);
    if (!box || !inside(box)) continue;
    const cx = (box.minX + box.maxX) / 2, cz = (box.minZ + box.maxZ) / 2;
    const dir: XZ = [center[0] - cx, center[1] - cz];
    const d = Math.hypot(dir[0], dir[1]) || 1;
    const reach = Math.max(box.maxX - box.minX, box.maxZ - box.minZ) / 2 + 0.45;
    addFloor(`warm:${f.id}`, [cx + (dir[0] / d) * reach, cz + (dir[1] / d) * reach], ['warm'], ['curl', 'loaf', 'side', 'sphinx'], 3.2, [cx, cz]);
  }
  for (const rug of rugs) {
    const cx = (rug.box.minX + rug.box.maxX) / 2, cz = (rug.box.minZ + rug.box.maxZ) / 2;
    const warm = fires.some((f) => Math.hypot(f.position[0] - cx, f.position[2] - cz) < 2.2);
    addFloor(`rug:${rug.id}`, [cx, cz], warm ? ['rug', 'warm'] : ['rug'], ['curl', 'loaf', 'side', 'sphinx', 'sit'], warm ? 2.6 : 2);
  }
  // Under each low window, looking out.
  for (const [i, w] of windows.entries()) {
    if (w.center[1] - floorY > 2.0) continue;
    addFloor(`window:${i}`, [w.center[0] - w.outward[0] * 0.55, w.center[2] - w.outward[1] * 0.55], ['window'], ['sit', 'loaf', 'sphinx'], 1.6,
      [w.center[0], w.center[2]]);
  }
  const anchors = unit.anchors;
  if (anchors['window'] && !windows.length) addFloor('window', [anchors['window'][0], anchors['window'][2]], ['window'], ['sit', 'loaf', 'sphinx'], 1.6);
  for (const name of ['hearth', 'fireplace']) {
    const a = anchors[name];
    if (a) addFloor(`warm:${name}`, [a[0], a[2]], ['warm'], ['curl', 'loaf', 'side'], 2.4);
  }
  for (const name of ['porch', 'garden']) {
    const a = anchors[name];
    if (a && a[0] >= bounds.minX && a[0] <= bounds.maxX && a[2] >= bounds.minZ && a[2] <= bounds.maxZ) {
      addFloor(`out:${name}`, [a[0], a[2]], ['outdoor'], ['sit', 'loaf', 'side', 'sphinx'], 1.2);
    }
  }
  if (!places.length) {
    const open = nav.nearestOpen(center[0], center[1], 3);
    if (open) addFloor('floor', open, [], ['curl', 'loaf', 'sit', 'sphinx'], 1);
  }
  return { floorY, bounds, center, nav, places, windows, furniture };
}

/** What a survey of one piece of furniture found. */
export interface Survey {
  places: CatPlace[];
  /** Whether the probe saw the piece at all: if not, its model has probably not loaded yet. */
  seen: boolean;
}

/** How far either side of a spot the surface must stay level for a cat to lie there, metres. */
const FOOTPRINT = 0.13;
const LEVEL = 0.035;

/**
 * Finds where a cat could lie on one piece of furniture: up to two spots where the surface stays
 * level across a lying cat's footprint, each with a clear floor point within a jump.
 */
export function surveyFurniture(world: CatWorld, f: Furniture, probe: SurfaceProbe): CatPlace[] {
  return finish(surveyFurnitureSteps(world, f, probe)).places;
}

/** `surveyFurniture` in slices: it yields after every probe, so a page can spread them over frames. */
export function* surveyFurnitureSteps(world: CatWorld, f: Furniture, probe: SurfaceProbe): Generator<void, Survey> {
  const { box } = f;
  const floorY = world.floorY;
  const top = box.maxY + 0.05;
  const bottom = floorY + 0.15;
  const usable = (h: number | null): h is number => h !== null && h >= floorY + 0.2 && h <= floorY + 1.3;
  const w = box.maxX - box.minX;
  const d = box.maxZ - box.minZ;
  const inset = 0.1;
  const nx = Math.max(1, Math.min(5, Math.round((w - inset * 2) / 0.2) + 1));
  const nz = Math.max(1, Math.min(5, Math.round((d - inset * 2) / 0.2) + 1));
  const xs = Array.from({ length: nx }, (_, i) => nx === 1 ? (box.minX + box.maxX) / 2 : box.minX + inset + (w - inset * 2) * (i / (nx - 1)));
  const zs = Array.from({ length: nz }, (_, j) => nz === 1 ? (box.minZ + box.maxZ) / 2 : box.minZ + inset + (d - inset * 2) * (j / (nz - 1)));
  let seen = false;
  const heights: (number | null)[][] = [];
  for (const x of xs) {
    const row: (number | null)[] = [];
    for (const z of zs) {
      const h = probe(x, z, top, bottom);
      if (h !== null) seen = true;
      row.push(usable(h) ? h : null);
      yield;
    }
    heights.push(row);
  }
  const candidates: { x: number; z: number; h: number; score: number; approach: XZ; jump: number }[] = [];
  for (let i = 0; i < nx; i++) for (let j = 0; j < nz; j++) {
    const h = heights[i]![j];
    if (h === null || h === undefined) continue;
    const x = xs[i]!, z = zs[j]!;
    // The nearest side with clear floor beside it is the side it jumps from.
    let best: { approach: XZ; jump: number } | null = null;
    for (const [ex, ez] of [[box.minX - 0.3, z], [box.maxX + 0.3, z], [x, box.minZ - 0.3], [x, box.maxZ + 0.3]] as const) {
      const open = world.nav.nearestOpen(ex, ez, 0.28);
      if (!open) continue;
      const jump = Math.hypot(open[0] - x, open[1] - z);
      if (jump <= 0.95 && (!best || jump < best.jump)) best = { approach: open, jump };
    }
    if (!best) continue;
    // Spots on a wide level plateau beat ones at its edge.
    let level = 0;
    for (const [di, dj] of [[1, 0], [-1, 0], [0, 1], [0, -1]] as const) {
      const n = heights[i + di]?.[j + dj];
      if (n !== null && n !== undefined && Math.abs(n - h) < 0.05) level++;
    }
    const height = h - floorY;
    const score = (f.tags.includes('soft') ? 1.4 : 1) * (1 - Math.min(0.6, best.jump * 0.4)) * (height > 0.6 ? 1.15 : 1) * (1 + level * 0.12);
    candidates.push({ x, z, h, score, ...best });
  }
  candidates.sort((a, b) => b.score - a.score);
  // Best first, check that the surface stays level under a lying cat, until two are found.
  const chosen: typeof candidates = [];
  for (const c of candidates) {
    if (chosen.some((o) => Math.hypot(o.x - c.x, o.z - c.z) < 0.4)) continue;
    let flat = true;
    for (const [dx, dz] of [[FOOTPRINT, 0], [-FOOTPRINT, 0], [0, FOOTPRINT], [0, -FOOTPRINT]] as const) {
      const h = probe(c.x + dx, c.z + dz, top, bottom);
      yield;
      if (!usable(h) || Math.abs(h - c.h) > LEVEL) {
        flat = false;
        break;
      }
    }
    if (!flat) continue;
    chosen.push(c);
    if (chosen.length >= 2) break;
  }
  const nearWindow = (x: number, z: number) => world.windows.some((win) => Math.hypot(win.center[0] - x, win.center[2] - z) < 1.3 && win.center[1] - floorY < 2.2);
  const places = chosen.map((c, k): CatPlace => {
    const tags: PlaceTag[] = [...f.tags];
    if (c.h - floorY > 0.6) tags.push('high');
    if (nearWindow(c.x, c.z)) tags.push('window');
    const soft = f.tags.includes('soft');
    const poses: PoseName[] = soft ? ['curl', 'loaf', 'side', 'sit'] : ['loaf', 'sit', 'sphinx'];
    const heading = Math.atan2(world.center[0] - c.x, world.center[1] - c.z);
    return {
      id: `${f.id}:${k}`, pos: [c.x, c.h, c.z], approach: c.approach, heading, poses, tags,
      weight: (soft ? 2.6 : 1.6) * c.score * (tags.includes('window') ? 1.25 : 1), raised: true,
    };
  });
  return { places, seen };
}
