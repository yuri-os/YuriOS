import type { WorldBuilding, WorldChunk, WorldRoad } from '@yuri3d/schema';
import { LAND } from '@yuri3d/schema/land';
import {
  CORNER_MARGIN, PARTITION, SLAB, facadeStyle, fillPolygon, joinRings, ringsOf, triangulatePolygon, wallPieces,
  type BuildingLayout, type BuildingWall, type Raster, type RoofSpec, type WorldModel,
} from '@yuri3d/world';
import { LAYER, PAINT, buildingLook, type BuildingLook } from './surfaces.ts';

/**
 * Turns a world into triangles: terrain tiles, building shells for far away, whole buildings with
 * rooms for near, roads, bridges and water. Plain arrays and no three.js, so a worker can build them
 * and tests can check them.
 */

export interface MeshData {
  bounds?: { min: [number, number, number]; max: [number, number, number] };
  positions: Float32Array;
  normals: Float32Array;
  indices: Uint32Array;
  /** Other attributes by name, each with its item size. */
  attributes: Record<string, { array: Float32Array; size: number }>;
}

type V3 = [number, number, number];

/** Collects vertices with any extra attributes, whose current values apply to each new vertex. */
export class MeshBuilder {
  private readonly p: number[] = [];
  private readonly n: number[] = [];
  private readonly idx: number[] = [];
  private readonly extra = new Map<string, { size: number; values: number[]; current: number[] }>();

  constructor(attributes: Record<string, number> = {}) {
    for (const [name, size] of Object.entries(attributes)) this.extra.set(name, { size, values: [], current: new Array<number>(size).fill(0) });
  }

  get vertexCount(): number {
    return this.p.length / 3;
  }

  get triangleCount(): number {
    return this.idx.length / 3;
  }

  set(name: string, ...values: number[]): this {
    const attribute = this.extra.get(name);
    if (!attribute) throw new Error(`No attribute ${name}`);
    for (let i = 0; i < attribute.size; i++) attribute.current[i] = values[i] ?? 0;
    return this;
  }

  /** A vertex. `u`, `v` fill the attribute named uvm (metres), when there is one. */
  vertex(x: number, y: number, z: number, nx: number, ny: number, nz: number, u = 0, v = 0): number {
    this.p.push(x, y, z);
    this.n.push(nx, ny, nz);
    for (const [name, attribute] of this.extra) {
      if (name === 'uvm') attribute.values.push(u, v);
      else attribute.values.push(...attribute.current);
    }
    return this.p.length / 3 - 1;
  }

  triangle(a: number, b: number, c: number): void {
    this.idx.push(a, b, c);
  }

  /** A flat polygon of three or four corners facing `normal`, wound to face it whatever order they come in. */
  face(corners: readonly V3[], normal: V3, uvs: readonly [number, number][]): void {
    const [a, b, c] = corners as [V3, V3, V3];
    const cross: V3 = [
      (b[1] - a[1]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[1] - a[1]),
      (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[2] - a[2]),
      (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]),
    ];
    const flip = cross[0] * normal[0] + cross[1] * normal[1] + cross[2] * normal[2] < 0;
    const ids = corners.map((corner, i) => this.vertex(corner[0], corner[1], corner[2], normal[0], normal[1], normal[2], uvs[i]![0], uvs[i]![1]));
    const order = flip ? [...ids].reverse() : ids;
    this.triangle(order[0]!, order[1]!, order[2]!);
    if (order.length === 4) this.triangle(order[0]!, order[2]!, order[3]!);
  }

  /** A polygon with holes at a height, facing up or down. `uvOf` maps a point to texture metres. */
  flat(rings: readonly (readonly number[])[], y: number, up: boolean): void {
    const { points, holes } = joinRings(rings.map((ring) => [...ring]));
    const triangles = triangulatePolygon(points, holes);
    if (!triangles.length) return;
    const base = this.vertexCount;
    for (let i = 0; i < points.length; i += 2) this.vertex(points[i]!, y, points[i + 1]!, 0, up ? 1 : -1, 0, points[i]!, points[i + 1]!);
    for (let i = 0; i < triangles.length; i += 3) {
      const a = triangles[i]!;
      const b = triangles[i + 1]!;
      const c = triangles[i + 2]!;
      const ax = points[a * 2]!;
      const az = points[a * 2 + 1]!;
      // Seen from above, counter-clockwise in x/z with z south is clockwise on screen: (b-a)x(c-a) has -y.
      const cross = (points[b * 2]! - ax) * (points[c * 2 + 1]! - az) - (points[b * 2 + 1]! - az) * (points[c * 2]! - ax);
      const facesUp = cross < 0;
      if (facesUp === up) this.triangle(base + a, base + b, base + c);
      else this.triangle(base + a, base + c, base + b);
    }
  }

  /**
   * A box in a wall's frame: `s` along the unit (ux, uz) from (ox, oz), `d` along the unit (nx, nz),
   * `y` up. `faces` leaves out sides no one sees. Texture metres follow the surface.
   */
  box(ox: number, oz: number, ux: number, uz: number, nx: number, nz: number, s0: number, s1: number, d0: number, d1: number, y0: number, y1: number, faces: Partial<Record<'front' | 'back' | 'start' | 'end' | 'top' | 'bottom', boolean>> = {}): void {
    const at = (s: number, d: number, y: number): V3 => [ox + ux * s + nx * d, y, oz + uz * s + nz * d];
    const on = (key: keyof typeof faces) => faces[key] !== false;
    if (on('front')) this.face([at(s0, d1, y0), at(s1, d1, y0), at(s1, d1, y1), at(s0, d1, y1)], [nx, 0, nz], [[s0, y0], [s1, y0], [s1, y1], [s0, y1]]);
    if (on('back')) this.face([at(s0, d0, y0), at(s1, d0, y0), at(s1, d0, y1), at(s0, d0, y1)], [-nx, 0, -nz], [[-s0, y0], [-s1, y0], [-s1, y1], [-s0, y1]]);
    if (on('start')) this.face([at(s0, d0, y0), at(s0, d1, y0), at(s0, d1, y1), at(s0, d0, y1)], [-ux, 0, -uz], [[d0, y0], [d1, y0], [d1, y1], [d0, y1]]);
    if (on('end')) this.face([at(s1, d0, y0), at(s1, d1, y0), at(s1, d1, y1), at(s1, d0, y1)], [ux, 0, uz], [[d0, y0], [d1, y0], [d1, y1], [d0, y1]]);
    if (on('top')) this.face([at(s0, d0, y1), at(s1, d0, y1), at(s1, d1, y1), at(s0, d1, y1)], [0, 1, 0], [[s0, d0], [s1, d0], [s1, d1], [s0, d1]]);
    if (on('bottom')) this.face([at(s0, d0, y0), at(s1, d0, y0), at(s1, d1, y0), at(s0, d1, y0)], [0, -1, 0], [[s0, d0], [s1, d0], [s1, d1], [s0, d1]]);
  }

  /** Position and normal of a vertex already added. */
  peek(index: number): [number, number, number, number, number, number] {
    return [this.p[index * 3]!, this.p[index * 3 + 1]!, this.p[index * 3 + 2]!, this.n[index * 3]!, this.n[index * 3 + 1]!, this.n[index * 3 + 2]!];
  }

  finish(): MeshData {
    const attributes: MeshData['attributes'] = {};
    for (const [name, attribute] of this.extra) attributes[name] = { array: new Float32Array(attribute.values), size: attribute.size };
    return { positions: new Float32Array(this.p), normals: new Float32Array(this.n), indices: new Uint32Array(this.idx), attributes };
  }
}

/** Every typed array a mesh holds, for handing it to another thread without copying. */
export function transferablesOf(...meshes: (MeshData | null | undefined)[]): ArrayBuffer[] {
  const out: ArrayBuffer[] = [];
  for (const mesh of meshes) {
    if (!mesh) continue;
    out.push(mesh.positions.buffer as ArrayBuffer, mesh.normals.buffer as ArrayBuffer, mesh.indices.buffer as ArrayBuffer);
    for (const attribute of Object.values(mesh.attributes)) out.push(attribute.array.buffer as ArrayBuffer);
  }
  return out;
}

// ---------------------------------------------------------------------------------------------
// Terrain

/**
 * One square of ground: `cells` quads a side from (x0, z0), `size` metres, with a skirt hanging below
 * its edges so a coarser neighbour never shows a crack. Heights outside the world are its edge's.
 */
export function terrainTile(world: WorldModel, x0: number, z0: number, size: number, cells: number): MeshData {
  const mesh = new MeshBuilder();
  const step = size / cells;
  const t = world.terrain;
  const n = cells + 1;
  const d = Math.max(step, t.spacing);
  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {
    const x = x0 + c * step;
    const z = z0 + r * step;
    const dx = t.sample(x + d, z) - t.sample(x - d, z);
    const dz = t.sample(x, z + d) - t.sample(x, z - d);
    const length = Math.hypot(dx, 2 * d, dz);
    mesh.vertex(x, t.sample(x, z), z, -dx / length, (2 * d) / length, -dz / length);
  }
  for (let r = 0; r < cells; r++) for (let c = 0; c < cells; c++) {
    const v00 = r * n + c;
    const v10 = v00 + 1;
    const v01 = v00 + n;
    const v11 = v01 + 1;
    // The same (0,0)-(1,1) split as the heightfield and the collider, wound to face up.
    mesh.triangle(v00, v11, v10);
    mesh.triangle(v00, v01, v11);
  }
  // Skirts: each edge copied down, facing out.
  const skirt = Math.max(1, step * 1.5);
  const edge = (indices: number[]) => {
    const below = indices.map((i) => {
      const p = mesh.peek(i);
      return mesh.vertex(p[0], p[1] - skirt, p[2], p[3], p[4], p[5]);
    });
    for (let i = 0; i + 1 < indices.length; i++) {
      mesh.triangle(indices[i]!, below[i]!, indices[i + 1]!);
      mesh.triangle(indices[i + 1]!, below[i]!, below[i + 1]!);
      mesh.triangle(indices[i]!, indices[i + 1]!, below[i]!);
      mesh.triangle(indices[i + 1]!, below[i + 1]!, below[i]!);
    }
  };
  const top = Array.from({ length: n }, (_, c) => c);
  const bottom = Array.from({ length: n }, (_, c) => (n - 1) * n + c);
  const left = Array.from({ length: n }, (_, r) => r * n);
  const right = Array.from({ length: n }, (_, r) => r * n + n - 1);
  for (const side of [top, bottom, left, right]) edge(side);
  return mesh.finish();
}

// ---------------------------------------------------------------------------------------------
// Buildings

/** The attributes of everything drawn with the surface material. */
export const SURFACE_ATTRIBUTES = { uvm: 2, tint: 3, layer: 1 } as const;
/** And of far building shells, whose windows the shader paints. */
export const SHELL_ATTRIBUTES = { ...SURFACE_ATTRIBUTES, building: 1, facade0: 4, facade1: 4, facade2: 4 } as const;

/**
 * The window grid of an outside wall, the way `layoutBuilding` places openings, for a shader to
 * paint: [bay width, window width, sill, window height], [level height, floor y, levels, bays + flags],
 * [door middle or -1, door width, door top, hash]. Flags: 1 shop windows on the ground floor, 2 no
 * window in odd ground-floor bays. A wall with no windows has bay width 0.
 */
export function facadeParams(layout: BuildingLayout, wall: BuildingWall): [number[], number[], number[]] {
  const length = Math.hypot(wall.bx - wall.ax, wall.bz - wall.az);
  const style = facadeStyle(layout.kind, layout.hash);
  const usable = length - 2 * CORNER_MARGIN;
  const bays = wall.shared ? 0 : usable >= style.bay ? Math.floor(usable / style.bay) : usable >= style.windowWidth + 0.2 ? 1 : 0;
  const bayWidth = bays > 0 ? usable / bays : 0;
  const level = layout.levels[0]!;
  const w = Math.min(style.windowWidth, bayWidth - 0.4);
  const sill = Math.min(style.sill, level.height - 1);
  const h = Math.min(style.windowHeight, level.height - sill - 0.35);
  const part = (layout.building.minHeight ?? 0) > 0;
  const flags = (style.shopfront && !part ? 1 : 0) + (style.high && layout.kind === 'industrial' ? 2 : 0);
  const door = wall.openings.find((opening) => opening.kind === 'door');
  const windows = bays > 0 && w >= 0.4 && h >= 0.4;
  return [
    [windows || flags & 1 ? bayWidth : 0, Math.max(0, w), sill, Math.max(0, h)],
    [level.height, layout.levels[0]!.y, layout.levels.length, bays * 4 + flags],
    [door ? (door.s0 + door.s1) / 2 : -1, door ? door.s1 - door.s0 : 0, door ? door.y1 : 0, layout.hash],
  ];
}

/** The openings a shader would paint from `facadeParams`, for checking it against the layout. */
export function paintedOpenings(params: [number[], number[], number[]]): { kind: 'window' | 'shop' | 'door'; s0: number; s1: number; y0: number; y1: number }[] {
  const [[bayWidth, w, sill, h], [levelHeight, floorY, levels, packed], [door, doorWidth, doorTop]] = params as [[number, number, number, number], [number, number, number, number], [number, number, number]];
  const bays = Math.floor(packed / 4);
  const flags = packed % 4;
  const out: ReturnType<typeof paintedOpenings> = [];
  for (let level = 0; level < levels && bayWidth > 0; level++) {
    const y = floorY + level * levelHeight;
    for (let b = 0; b < bays; b++) {
      const centre = CORNER_MARGIN + bayWidth * (b + 0.5);
      if (level === 0 && door >= 0 && Math.abs(centre - door) < 0.01) continue;
      if (level === 0 && flags & 1) {
        const sw = Math.min(bayWidth - 0.4, 2.6);
        out.push({ kind: 'shop', s0: centre - sw / 2, s1: centre + sw / 2, y0: y + 0.35, y1: y + Math.min(2.7, levelHeight - 0.35) });
        continue;
      }
      if (level === 0 && flags & 2 && b % 2 === 1) continue;
      if (w < 0.4 || h < 0.4) continue;
      out.push({ kind: 'window', s0: centre - w / 2, s1: centre + w / 2, y0: y + sill, y1: y + sill + h });
    }
  }
  if (door >= 0) out.push({ kind: 'door', s0: door - doorWidth / 2, s1: door + doorWidth / 2, y0: floorY, y1: doorTop });
  return out;
}

/** In the roof's own frame: along the ridge (u) and across it (v). */
function roofFrame(roof: Extract<RoofSpec, { kind: 'gabled' | 'hipped' }>) {
  const c = Math.cos(roof.angle);
  const s = Math.sin(roof.angle);
  const at = (u: number, v: number, y: number): V3 => [roof.center[0] + u * c - v * s, y, roof.center[1] + u * s + v * c];
  const dir = (u: number, v: number): [number, number] => [u * c - v * s, u * s + v * c];
  return { at, dir };
}

/** A pitched roof's slopes, their undersides and the gable ends, or a flat roof's top. */
function addRoof(mesh: MeshBuilder, layout: BuildingLayout, look: BuildingLook, shell: boolean): void {
  const roof = layout.roof;
  if (roof.kind === 'flat') {
    const part = (layout.building.minHeight ?? 0) > 0;
    mesh.set('tint', ...look.roofColor).set('layer', look.roofLayer);
    mesh.flat(shell || part ? layout.outer : layout.inner, shell ? layout.wallTop : roof.y, true);
    if (part) {
      mesh.set('tint', ...look.wallColor).set('layer', look.wallLayer);
      mesh.flat(layout.outer, layout.bottom, false);
    }
    return;
  }
  const { at, dir } = roofFrame(roof);
  const [hu, hv] = roof.half;
  const o = roof.overhang;
  const rise = roof.ridge - roof.eave;
  const slope = rise / hv;
  const low = roof.eave - o * slope;
  const slant = Math.hypot(1, slope);
  const ridgeHalf = roof.kind === 'hipped' ? Math.max(0, hu - hv) : hu + o;
  const under = 0.14;
  // The long sides.
  for (const side of [1, -1]) {
    const [nx, nz] = dir(0, side);
    const ny = 1 / slant;
    const normal: V3 = [(nx * slope) / slant, ny, (nz * slope) / slant];
    const corners: V3[] = [at(-(hu + o), side * (hv + o), low), at(hu + o, side * (hv + o), low), at(ridgeHalf, 0, roof.ridge), at(-ridgeHalf, 0, roof.ridge)];
    const uvs: [number, number][] = [[-(hu + o), 0], [hu + o, 0], [ridgeHalf, (hv + o) * slant], [-ridgeHalf, (hv + o) * slant]];
    mesh.set('tint', ...look.roofColor).set('layer', look.roofLayer);
    mesh.face(corners, normal, uvs);
    if (!shell) {
      mesh.set('tint', 0.55, 0.42, 0.3).set('layer', PAINT);
      mesh.face(corners.map(([x, y, z]) => [x, y - under, z] as V3), [-normal[0], -normal[1], -normal[2]], uvs);
    }
  }
  // The ends: triangles of the roof on a hipped roof, the wall's gable on a gabled one.
  for (const end of [1, -1]) {
    const [ex, ez] = dir(end, 0);
    if (roof.kind === 'hipped') {
      const normal: V3 = [(ex * slope) / slant, 1 / slant, (ez * slope) / slant];
      const corners: V3[] = [at(end * (hu + o), -(hv + o), low), at(end * (hu + o), hv + o, low), at(end * ridgeHalf, 0, roof.ridge)];
      const uvs: [number, number][] = [[-(hv + o), 0], [hv + o, 0], [0, (hv + o) * slant]];
      mesh.set('tint', ...look.roofColor).set('layer', look.roofLayer);
      mesh.face(corners, normal, uvs);
      if (!shell) {
        mesh.set('tint', 0.55, 0.42, 0.3).set('layer', PAINT);
        mesh.face(corners.map(([x, y, z]) => [x, y - under, z] as V3), [-normal[0], -normal[1], -normal[2]], uvs);
      }
    } else {
      mesh.set('tint', ...look.wallColor).set('layer', look.wallLayer);
      const corners: V3[] = [at(end * hu, -hv, roof.eave), at(end * hu, hv, roof.eave), at(end * hu, 0, roof.ridge)];
      mesh.face(corners, [ex, 0, ez], [[-hv, roof.eave], [hv, roof.eave], [0, roof.ridge]]);
      if (!shell) mesh.face(corners, [-ex, 0, -ez], [[-hv, roof.eave], [hv, roof.eave], [0, roof.ridge]]);
      // The roof's ends over the gable, seen from below.
      if (!shell) {
        mesh.set('tint', 0.55, 0.42, 0.3).set('layer', PAINT);
        for (const side of [1, -1]) {
          const corners2: V3[] = [at(end * hu, side * (hv + o), low - under), at(end * (hu + o), side * (hv + o), low - under), at(end * (hu + o), 0, roof.ridge - under), at(end * hu, 0, roof.ridge - under)];
          mesh.face(corners2, [0, -1, 0], [[0, 0], [o, 0], [o, hv], [0, hv]]);
        }
      }
    }
  }
}

/**
 * The far view of every building in a chunk: outside walls as single faces whose windows the shader
 * paints, and roofs. `firstIndex` numbers the buildings, so the renderer can hide one it draws whole.
 */
export function chunkShells(world: WorldModel, chunk: WorldChunk, firstIndex: number): MeshData | null {
  const mesh = new MeshBuilder(SHELL_ATTRIBUTES);
  chunk.buildings.forEach((building, index) => {
    const layout = world.layout(building);
    const look = buildingLook(layout.kind, layout.hash, building.colour, building.roof);
    mesh.set('building', firstIndex + index);
    for (const wall of layout.walls) {
      if (!wall.exterior || wall.shared) continue;
      const dx = wall.bx - wall.ax;
      const dz = wall.bz - wall.az;
      const length = Math.hypot(dx, dz);
      if (length < 0.05) continue;
      const [f0, f1, f2] = facadeParams(layout, wall);
      mesh.set('facade0', ...f0).set('facade1', ...f1).set('facade2', ...f2);
      mesh.set('tint', ...look.wallColor).set('layer', look.wallLayer);
      const nx = -dz / length;
      const nz = dx / length;
      const y0 = wall.y0;
      mesh.face([[wall.ax, y0, wall.az], [wall.bx, y0, wall.bz], [wall.bx, wall.y1, wall.bz], [wall.ax, wall.y1, wall.az]], [nx, 0, nz], [[0, y0], [length, y0], [length, wall.y1], [0, wall.y1]]);
    }
    mesh.set('facade0', 0, 0, 0, 0).set('facade1', 0, 0, 0, 0).set('facade2', -1, 0, 0, 0);
    addRoof(mesh, layout, look, true);
  });
  return mesh.vertexCount ? mesh.finish() : null;
}

export interface BuildingDetail {
  /** Outside surfaces: walls, reveals, frames, sills and the roof. */
  exterior: MeshData;
  /** Inside surfaces: wall faces, floors, ceilings, stairs and the walls between rooms. */
  interior: MeshData | null;
  glass: MeshData | null;
  /**
   * Door leaves, 8 numbers each: hinge x, y, z, width, height, the leaf's direction when shut (radians
   * about +y, from +x toward -z), which way it opens (+1 or -1), and whether it is an outside door (1).
   */
  doors: Float32Array;
}

const GLASS_INSET = 0.07;
const FRAME = 0.06;

/**
 * A building whole, to be walked into: openings cut through its walls, glass, rooms, floors and stairs.
 * Each pane carries its storey, bay, the building's hash and `number` (its shell's), from which the
 * glass shader lights at night the same windows the shell paints lit.
 */
export function buildingDetail(world: WorldModel, building: WorldBuilding, number = -1): BuildingDetail {
  const layout = world.layout(building);
  const look = buildingLook(layout.kind, layout.hash, building.colour, building.roof);
  const exterior = new MeshBuilder(SURFACE_ATTRIBUTES);
  const interior = new MeshBuilder(SURFACE_ATTRIBUTES);
  const glass = new MeshBuilder({ uvm: 2, pane: 4 });
  const doors: number[] = [];
  const roof = layout.roof;
  const slabTop = roof.kind === 'flat' ? roof.y : layout.wallTop;
  const ceilingTop = roof.kind === 'flat' ? roof.y - SLAB : roof.eave;

  for (const wall of layout.walls) {
    const dx = wall.bx - wall.ax;
    const dz = wall.bz - wall.az;
    const length = Math.hypot(dx, dz);
    if (length < 0.05) continue;
    const ux = dx / length;
    const uz = dz / length;
    if (wall.exterior) {
      // Outward is to the right of a counter-clockwise outline seen from above: (-uz, ux).
      const nx = -uz;
      const nz = ux;
      const t = wall.thickness;
      const openings = layout.interior ? wall.openings : [];
      // Where the shell paints this wall's windows, so a pane knows its storey and bay there.
      const [facade0, facade1] = facadeParams(layout, wall);
      const bayWidth = facade0[0] ?? 0;
      const levelHeight = facade1[0] ?? 3;
      const floorY = facade1[1] ?? 0;
      for (const piece of wallPieces(length, wall.y0, wall.y1, openings)) {
        const startsWall = piece.s0 <= 1e-4;
        const endsWall = piece.s1 >= length - 1e-4;
        exterior.set('tint', ...look.wallColor).set('layer', look.wallLayer);
        exterior.box(wall.ax, wall.az, ux, uz, nx, nz, piece.s0, piece.s1, -t, 0, piece.y0, piece.y1, {
          front: !wall.shared, back: false, start: !startsWall, end: !endsWall, top: true, bottom: piece.y0 > wall.y0 + 1e-4,
        });
        // The inside face, from wall to wall at the corners, above the floor.
        if (layout.interior || roof.kind === 'flat') {
          const s0 = startsWall ? wall.innerS0 : piece.s0;
          const s1 = endsWall ? wall.innerS1 : piece.s1;
          const y0 = Math.max(piece.y0, layout.floorY);
          const inside = Math.min(piece.y1, layout.interior ? ceilingTop : y0);
          if (inside > y0 + 1e-3) {
            interior.set('tint', ...look.paint).set('layer', LAYER['indoor-plaster']!);
            interior.box(wall.ax, wall.az, ux, uz, nx, nz, s0, s1, -t, 0, y0, inside, { front: false, back: true, start: false, end: false, top: false, bottom: false });
          }
          // A flat roof's parapet, seen from the roof.
          if (roof.kind === 'flat' && piece.y1 > slabTop + 1e-3) {
            exterior.set('tint', ...look.wallColor).set('layer', look.wallLayer);
            exterior.box(wall.ax, wall.az, ux, uz, nx, nz, s0, s1, -t, 0, Math.max(slabTop, piece.y0), piece.y1, { front: false, back: true, start: false, end: false, top: false, bottom: false });
          }
        }
      }
      for (const opening of openings) {
        const w = opening.s1 - opening.s0;
        const h = opening.y1 - opening.y0;
        if (opening.kind === 'door') {
          doors.push(wall.ax + ux * opening.s0 + nx * (-t / 2), opening.y0, wall.az + uz * opening.s0 + nz * (-t / 2), w, h, Math.atan2(-uz, ux), 1, 1);
          exterior.set('tint', ...look.trim).set('layer', PAINT);
          exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0 - 0.08, opening.s0, -t, 0.03, opening.y0, opening.y1 + 0.08, { back: false });
          exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s1, opening.s1 + 0.08, -t, 0.03, opening.y0, opening.y1 + 0.08, { back: false });
          exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0 - 0.08, opening.s1 + 0.08, -t, 0.03, opening.y1, opening.y1 + 0.08, { back: false });
          // A step up to the door from the ground outside.
          exterior.set('tint', 0.62, 0.6, 0.56).set('layer', LAYER['concrete']!);
          exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0 - 0.25, opening.s1 + 0.25, 0, 0.45, opening.y0 - 0.6, opening.y0 - 0.02, { back: false });
          continue;
        }
        const g = -Math.min(GLASS_INSET, t * 0.4);
        const storey = Math.floor((opening.y0 - floorY) / levelHeight + 1e-3);
        const bay = Math.floor(((opening.s0 + opening.s1) / 2 - CORNER_MARGIN) / bayWidth);
        if (bayWidth > 0 && number >= 0) glass.set('pane', storey, bay, layout.hash, number);
        else glass.set('pane', -1, 0, 0, 0);
        glass.face([
          [wall.ax + ux * opening.s0 + nx * g, opening.y0, wall.az + uz * opening.s0 + nz * g],
          [wall.ax + ux * opening.s1 + nx * g, opening.y0, wall.az + uz * opening.s1 + nz * g],
          [wall.ax + ux * opening.s1 + nx * g, opening.y1, wall.az + uz * opening.s1 + nz * g],
          [wall.ax + ux * opening.s0 + nx * g, opening.y1, wall.az + uz * opening.s0 + nz * g],
        ], [nx, 0, nz], [[0, 0], [w, 0], [w, h], [0, h]]);
        // Frames, a bar down the middle of a wide window, and a sill.
        exterior.set('tint', ...look.trim).set('layer', PAINT);
        const f0 = g - 0.04;
        const f1 = g + 0.03;
        exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0, opening.s0 + FRAME, f0, f1, opening.y0, opening.y1, { back: false });
        exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s1 - FRAME, opening.s1, f0, f1, opening.y0, opening.y1, { back: false });
        exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0 + FRAME, opening.s1 - FRAME, f0, f1, opening.y1 - FRAME, opening.y1, { back: false });
        exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0 + FRAME, opening.s1 - FRAME, f0, f1, opening.y0, opening.y0 + FRAME, { back: false });
        if (w > 1.1) exterior.box(wall.ax, wall.az, ux, uz, nx, nz, (opening.s0 + opening.s1) / 2 - FRAME / 2, (opening.s0 + opening.s1) / 2 + FRAME / 2, f0, f1, opening.y0 + FRAME, opening.y1 - FRAME, { back: false });
        if (opening.kind === 'window' && h > 1.2) exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0 + FRAME, opening.s1 - FRAME, f0, f1, opening.y1 - h * 0.3, opening.y1 - h * 0.3 + FRAME, { back: false });
        if (opening.kind === 'window') {
          exterior.set('tint', 0.78, 0.76, 0.72).set('layer', PAINT);
          exterior.box(wall.ax, wall.az, ux, uz, nx, nz, opening.s0 - 0.06, opening.s1 + 0.06, g, 0.06, opening.y0 - 0.06, opening.y0, { back: false });
        }
      }
      continue;
    }
    // A wall between rooms, on its middle line.
    const nx = -uz;
    const nz = ux;
    const half = PARTITION / 2;
    interior.set('tint', ...look.paint).set('layer', LAYER['indoor-plaster']!);
    for (const piece of wallPieces(length, wall.y0, wall.y1, wall.openings)) {
      interior.box(wall.ax, wall.az, ux, uz, nx, nz, piece.s0, piece.s1, -half, half, piece.y0, piece.y1, { top: false, bottom: piece.y0 > wall.y0 + 1e-4 });
    }
    for (const opening of wall.openings) {
      if (opening.kind !== 'door') continue;
      doors.push(wall.ax + ux * opening.s0, opening.y0, wall.az + uz * opening.s0, opening.s1 - opening.s0, opening.y1 - opening.y0, Math.atan2(-uz, ux), (wall.level + Math.round(opening.s0 * 10)) % 2 === 0 ? 1 : -1, 0);
    }
  }

  if (layout.interior) {
    // Floors, each with the stairwell cut out above the ground floor, and the ceiling under the next.
    const hole = layout.stairHole;
    layout.levels.forEach((level, index) => {
      const rings = index > 0 && hole ? [...layout.inner, hole] : layout.inner;
      interior.set('tint', ...look.floorColor).set('layer', look.floorLayer);
      interior.flat(rings, level.y, true);
      const ceiling = index + 1 < layout.levels.length ? layout.levels[index + 1]!.y - SLAB : ceilingTop;
      const above = index + 1 < layout.levels.length && hole ? [...layout.inner, hole] : layout.inner;
      interior.set('tint', 0.95, 0.95, 0.93).set('layer', PAINT);
      interior.flat(above, ceiling, false);
      // The edge of the slab round the stairwell.
      if (index > 0 && hole) {
        for (let i = 0; i < hole.length; i += 2) {
          const j = (i + 2) % hole.length;
          const ax = hole[i]!;
          const az = hole[i + 1]!;
          const bx = hole[j]!;
          const bz = hole[j + 1]!;
          const length = Math.hypot(bx - ax, bz - az);
          if (length < 1e-3) continue;
          interior.box(ax, az, (bx - ax) / length, (bz - az) / length, -(bz - az) / length, (bx - ax) / length, 0, length, -0.01, 0.01, level.y - SLAB, level.y, { back: false, start: false, end: false, top: false, bottom: false });
        }
      }
    });
    // Stairs: treads stepping up the line from one floor to the next, each with a riser block under it.
    for (const stair of layout.stairs) {
      const [fx, fy, fz] = stair.from;
      const [tx, ty, tz] = stair.to;
      const run = Math.hypot(tx - fx, tz - fz);
      const rise = ty - fy;
      if (run < 0.5) continue;
      const ux = (tx - fx) / run;
      const uz = (tz - fz) / run;
      const steps = Math.max(2, Math.round(rise / 0.18));
      const tread = run / steps;
      const ox = fx + uz * (stair.width / 2);
      const oz = fz - ux * (stair.width / 2);
      interior.set('tint', ...look.floorColor).set('layer', look.floorLayer);
      for (let i = 1; i < steps; i++) {
        const top = fy + (rise * i) / steps;
        interior.box(ox, oz, ux, uz, -uz, ux, tread * (i - 0.5), tread * (i + 0.5), 0, stair.width, top - rise / steps - 0.12, top);
      }
    }
  }
  addRoof(exterior, layout, look, false);
  return { exterior: exterior.finish(), interior: interior.vertexCount ? interior.finish() : null, glass: glass.vertexCount ? glass.finish() : null, doors: new Float32Array(doors) };
}

// ---------------------------------------------------------------------------------------------
// Roads, bridges and water

/** Road attributes: uv is across (metres from the left edge) and along (metres). */
export const ROAD_ATTRIBUTES = { uvm: 2, road: 4 } as const;

const ROAD_RANK: Partial<Record<WorldRoad['kind'], number>> = { motorway: 9, trunk: 8, primary: 7, secondary: 6, tertiary: 5, minor: 4, service: 3, pedestrian: 2, track: 1, path: 0, footway: 0, cycleway: 0, steps: 0, rail: 2, tram: 2 };

/**
 * How a road is drawn: [surface layer, markings, width, rank]. Markings: 0 none, 1 a dashed middle
 * line, 2 that and edge lines, 3 rails.
 */
export function roadLook(road: WorldRoad): [number, number, number, number] {
  const rank = ROAD_RANK[road.kind] ?? 0;
  if (road.kind === 'rail' || road.kind === 'tram') return [LAYER['gravel']!, 3, road.width, rank];
  if (road.unpaved || road.kind === 'track' || road.kind === 'path') return [LAYER['dirt']!, 0, road.width, rank];
  if (road.kind === 'footway' || road.kind === 'cycleway' || road.kind === 'steps' || road.kind === 'pedestrian') return [LAYER['paving']!, 0, road.width, rank];
  const markings = road.kind === 'motorway' || road.kind === 'trunk' || road.kind === 'primary' ? 2 : road.kind === 'secondary' || road.kind === 'tertiary' || (road.kind === 'minor' && road.width >= 5 && !road.oneway) ? 1 : 0;
  return [LAYER['asphalt']!, markings, road.width, rank];
}

/** Ribbons for the roads of a chunk, laid on the ground. Bridges are left to `chunkBridges`. */
export function chunkRoads(world: WorldModel, chunk: WorldChunk): MeshData | null {
  const mesh = new MeshBuilder(ROAD_ATTRIBUTES);
  const t = world.terrain;
  for (const road of chunk.roads) {
    if (road.bridge) continue;
    const look = roadLook(road);
    mesh.set('road', ...look);
    // Follow the ground every two metres or so.
    const points: number[] = [];
    for (let i = 0; i + 1 < road.points.length; i += 2) {
      const x = road.points[i]!;
      const z = road.points[i + 1]!;
      if (i > 0) {
        const px = points[points.length - 2]!;
        const pz = points[points.length - 1]!;
        const pieces = Math.ceil(Math.hypot(x - px, z - pz) / 2);
        for (let k = 1; k < pieces; k++) points.push(px + ((x - px) * k) / pieces, pz + ((z - pz) * k) / pieces);
      }
      points.push(x, z);
    }
    const n = points.length / 2;
    if (n < 2) continue;
    const half = road.width / 2;
    const lift = 0.03 + look[3] * 0.004;
    let along = 0;
    let previous = -1;
    for (let i = 0; i < n; i++) {
      const x = points[i * 2]!;
      const z = points[i * 2 + 1]!;
      // The joint's direction: the average of the pieces either side, with the width kept at corners.
      const ax = points[Math.max(0, i - 1) * 2]!;
      const az = points[Math.max(0, i - 1) * 2 + 1]!;
      const bx = points[Math.min(n - 1, i + 1) * 2]!;
      const bz = points[Math.min(n - 1, i + 1) * 2 + 1]!;
      let dx = bx - ax;
      let dz = bz - az;
      const length = Math.hypot(dx, dz) || 1;
      dx /= length;
      dz /= length;
      let scale = 1;
      if (i > 0 && i < n - 1) {
        const ix = x - ax;
        const iz = z - az;
        const il = Math.hypot(ix, iz) || 1;
        const cos = (ix / il) * dx + (iz / il) * dz;
        scale = Math.min(2, 1 / Math.max(0.5, cos));
      }
      const lx = dz * half * scale;
      const lz = -dx * half * scale;
      if (i > 0) along += Math.hypot(x - points[(i - 1) * 2]!, z - points[(i - 1) * 2 + 1]!);
      const left = mesh.vertex(x + lx, t.sample(x + lx, z + lz) + lift, z + lz, 0, 1, 0, 0, along);
      const right = mesh.vertex(x - lx, t.sample(x - lx, z - lz) + lift, z - lz, 0, 1, 0, road.width, along);
      if (previous >= 0) {
        mesh.triangle(previous, left, previous + 1);
        mesh.triangle(previous + 1, left, right);
      }
      previous = left;
    }
  }
  return mesh.vertexCount ? fixRoadWinding(mesh.finish()) : null;
}

/** Turns every road triangle to face up, whichever side of the line its left edge came out on. */
function fixRoadWinding(mesh: MeshData): MeshData {
  const p = mesh.positions;
  const ix = mesh.indices;
  for (let i = 0; i < ix.length; i += 3) {
    const a = ix[i]!;
    const b = ix[i + 1]!;
    const c = ix[i + 2]!;
    const cy = (p[b * 3 + 2]! - p[a * 3 + 2]!) * (p[c * 3]! - p[a * 3]!) - (p[b * 3]! - p[a * 3]!) * (p[c * 3 + 2]! - p[a * 3 + 2]!);
    if (cy < 0) {
      ix[i + 1] = c;
      ix[i + 2] = b;
    }
  }
  return mesh;
}

/** Bridge decks, their parapets and the piers under them, as the colliders have them. */
export function chunkBridges(world: WorldModel, chunk: WorldChunk): MeshData | null {
  const mesh = new MeshBuilder(SURFACE_ATTRIBUTES);
  for (const road of chunk.roads) {
    if (!road.bridge || !road.heights) continue;
    const look = roadLook(road);
    for (let i = 0; i + 3 < road.points.length; i += 2) {
      const ax = road.points[i]!;
      const az = road.points[i + 1]!;
      const bx = road.points[i + 2]!;
      const bz = road.points[i + 3]!;
      const ha = road.heights[i / 2]!;
      const hb = road.heights[i / 2 + 1]!;
      const run = Math.hypot(bx - ax, bz - az);
      if (run < 0.05) continue;
      const ux = (bx - ax) / run;
      const uz = (bz - az) / run;
      const nx = -uz;
      const nz = ux;
      const w = road.width / 2;
      // A sloping deck as a slanted box: top, sides and underside.
      const deck = (d0: number, d1: number, top0: number, top1: number, depth: number, layer: number, color: V3) => {
        mesh.set('tint', ...color).set('layer', layer);
        const p = (s: number, d: number, y: number): V3 => [ax + ux * s + nx * d, y, az + uz * s + nz * d];
        const slope = (top1 - top0) / run;
        const up: V3 = [-ux * slope, 1, -uz * slope];
        const l = Math.hypot(...up);
        mesh.face([p(0, d0, top0), p(run, d0, top1), p(run, d1, top1), p(0, d1, top0)], [up[0] / l, up[1] / l, up[2] / l], [[d0, 0], [d0, run], [d1, run], [d1, 0]]);
        mesh.set('layer', LAYER['concrete']!).set('tint', 0.85, 0.85, 0.83);
        mesh.face([p(0, d0, top0 - depth), p(run, d0, top1 - depth), p(run, d1, top1 - depth), p(0, d1, top0 - depth)], [0, -1, 0], [[d0, 0], [d0, run], [d1, run], [d1, 0]]);
        mesh.face([p(0, d1, top0 - depth), p(run, d1, top1 - depth), p(run, d1, top1), p(0, d1, top0)], [nx, 0, nz], [[0, top0 - depth], [run, top1 - depth], [run, top1], [0, top0]]);
        mesh.face([p(0, d0, top0 - depth), p(run, d0, top1 - depth), p(run, d0, top1), p(0, d0, top0)], [-nx, 0, -nz], [[0, top0 - depth], [run, top1 - depth], [run, top1], [0, top0]]);
      };
      deck(-w, w, ha, hb, 0.45, look[0], look[0] === LAYER['asphalt'] ? [1, 1, 1] : [0.95, 0.95, 0.95]);
      deck(w, w + 0.2, ha + 1, hb + 1, 1.45, LAYER['concrete']!, [0.85, 0.85, 0.83]);
      deck(-w - 0.2, -w, ha + 1, hb + 1, 1.45, LAYER['concrete']!, [0.85, 0.85, 0.83]);
      // A pier where the deck stands high over the ground.
      const ground = world.terrain.sample(ax, az);
      if (i > 0 && ha - ground > 3 && i % 6 === 0) {
        mesh.set('tint', 0.8, 0.8, 0.78).set('layer', LAYER['concrete']!);
        mesh.box(ax, az, ux, uz, nx, nz, -0.5, 0.5, -w * 0.6, w * 0.6, ground - 1, ha - 0.45, { top: false, bottom: false });
      }
    }
  }
  return mesh.vertexCount ? mesh.finish() : null;
}

/** Water attributes: depth to the bed below, and which way it flows (zero for still water). */
export const WATER_ATTRIBUTES = { depth: 1, flow: 2 } as const;

/**
 * Lakes, ponds and the sea as a grid of quads at their level, a cell past their outline so the banks
 * hide the edge, and streams as ribbons down their surface. Each vertex knows the depth under it.
 */
export function chunkWater(world: WorldModel, chunk: WorldChunk, cx: number, cz: number): MeshData | null {
  const mesh = new MeshBuilder(WATER_ATTRIBUTES);
  const t = world.terrain;
  const { x0, z0, x1, z1 } = world.chunkBounds(cx, cz);
  for (const water of chunk.water) {
    const rings = ringsOf(water.points, water.holes);
    let area = 0;
    for (let i = 0; i + 3 < water.points.length; i += 2) area += water.points[i]! * water.points[i + 3]! - water.points[i + 2]! * water.points[i + 1]!;
    const cell = Math.abs(area) / 2 > 4000 ? 4 : Math.abs(area) / 2 > 300 ? 2 : 1;
    const columns = Math.ceil((x1 - x0) / cell);
    const rows = Math.ceil((z1 - z0) / cell);
    const covered = new Uint8Array(columns * rows);
    const raster: Raster = { originX: x0, originZ: z0, cellSize: cell, columns, rows, data: covered };
    fillPolygon(raster, rings, 1);
    // A cell further out, so the water meets the bank under the ground and not short of it.
    const grown = covered.slice();
    for (let r = 0; r < rows; r++) for (let c = 0; c < columns; c++) {
      if (covered[r * columns + c]) continue;
      for (let dr = -1; dr <= 1 && !grown[r * columns + c]; dr++) for (let dc = -1; dc <= 1; dc++) {
        const rr = r + dr;
        const cc = c + dc;
        if (rr >= 0 && cc >= 0 && rr < rows && cc < columns && covered[rr * columns + cc]) {
          grown[r * columns + c] = 1;
          break;
        }
      }
    }
    const ids = new Map<number, number>();
    const corner = (c: number, r: number) => {
      const key = r * (columns + 1) + c;
      let id = ids.get(key);
      if (id === undefined) {
        const x = Math.min(x1, x0 + c * cell);
        const z = Math.min(z1, z0 + r * cell);
        id = mesh.set('depth', water.level - t.sample(x, z)).vertex(x, water.level, z, 0, 1, 0);
        ids.set(key, id);
      }
      return id;
    };
    mesh.set('flow', 0, 0);
    for (let r = 0; r < rows; r++) for (let c = 0; c < columns; c++) {
      if (!grown[r * columns + c]) continue;
      const a = corner(c, r);
      const b = corner(c + 1, r);
      const d = corner(c, r + 1);
      const e = corner(c + 1, r + 1);
      mesh.triangle(a, e, b);
      mesh.triangle(a, d, e);
    }
  }
  for (const stream of chunk.waterways) {
    const n = stream.points.length / 2;
    const half = stream.width / 2 + 0.4;
    let previous = -1;
    for (let i = 0; i < n; i++) {
      const x = stream.points[i * 2]!;
      const z = stream.points[i * 2 + 1]!;
      const a = Math.max(0, i - 1);
      const b = Math.min(n - 1, i + 1);
      let dx = stream.points[b * 2]! - stream.points[a * 2]!;
      let dz = stream.points[b * 2 + 1]! - stream.points[a * 2 + 1]!;
      const length = Math.hypot(dx, dz) || 1;
      dx /= length;
      dz /= length;
      const y = stream.heights[i] ?? t.sample(x, z);
      mesh.set('flow', dx, dz);
      const left = mesh.set('depth', y - t.sample(x + dz * half, z - dx * half)).vertex(x + dz * half, y, z - dx * half, 0, 1, 0);
      mesh.set('depth', y - t.sample(x - dz * half, z + dx * half)).vertex(x - dz * half, y, z + dx * half, 0, 1, 0);
      if (previous >= 0) {
        mesh.triangle(previous, left, previous + 1);
        mesh.triangle(previous + 1, left, left + 1);
      }
      previous = left;
    }
  }
  return mesh.vertexCount ? fixRoadWinding(mesh.finish()) : null;
}

// ---------------------------------------------------------------------------------------------
// Trees

/** A chunk's trees, 6 numbers each: x, y, z, scale, yaw and species. */
export function chunkTrees(world: WorldModel, cx: number, cz: number): Float32Array {
  const trees = world.trees(cx, cz);
  const out = new Float32Array(trees.length * 6);
  trees.forEach((tree, i) => out.set([tree.x, tree.y, tree.z, tree.scale, tree.yaw, tree.species], i * 6));
  return out;
}

/** Whether a land class may have grass drawn on it. Used to build the grass map. */
export const NO_GRASS = new Set<number>([LAND.water, LAND.road, LAND.rail, LAND.paved, LAND.path, LAND.building, LAND.rock, LAND.ice, LAND.sand]);
