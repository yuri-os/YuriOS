import type { BuildingKind, WorldBuilding } from '@yuri3d/schema';
import { bboxOf, insidePolygon, insideSpans, joinRings, offsetRing, orientedBox, ringArea2, ringsOf, type Point } from './geometry.ts';

/**
 * Turns a building's footprint into a building that can be walked into: outside walls with doors
 * and windows, a floor for each storey, stairs between them, walls between rooms, and a roof. The
 * view draws this, the physics collides with it and navigation routes through its doors, so all of
 * them agree. Everything is decided from the data and the building's ID, never at random.
 */

export const PLINTH = 0.15;
const FOUNDATION = 0.6;
export const SLAB = 0.2;
export const PARTITION = 0.12;
const DOOR_HEIGHT = 2.15;
const INNER_DOOR = 0.9;
export const CORNER_MARGIN = 0.5;
export const STEP_RISE = 0.18;

export interface WallOpening {
  kind: 'door' | 'window' | 'shop';
  /** Along the wall's outer line from its start, in metres. */
  s0: number;
  s1: number;
  /** Heights above sea level. */
  y0: number;
  y1: number;
}

export interface BuildingWall {
  id: string;
  /** The outer face's line for an outside wall; the middle of a wall between rooms. */
  ax: number;
  az: number;
  bx: number;
  bz: number;
  y0: number;
  y1: number;
  thickness: number;
  exterior: boolean;
  /** Against a neighbouring building, so it has no openings and is not seen from outside. */
  shared: boolean;
  openings: WallOpening[];
  /** Where the inside face starts and ends along the wall, which corners shorten or lengthen. */
  innerS0: number;
  innerS1: number;
  /** The storey a wall between rooms belongs to, or -1 for an outside wall. */
  level: number;
}

export interface BuildingLevel {
  index: number;
  /** The floor's top. */
  y: number;
  height: number;
}

/** A straight flight from one storey to the next. */
export interface BuildingStair {
  level: number;
  /** The middle of the bottom step and of the top step. */
  from: [number, number, number];
  to: [number, number, number];
  width: number;
}

export type RoomKind = 'living' | 'bedroom' | 'kitchen' | 'bathroom' | 'hall' | 'shop' | 'office' | 'workshop' | 'worship' | 'store';

export interface BuildingRoom {
  level: number;
  /** A rectangle in the building's own axes: centre, half sizes and angle of its first axis. */
  center: Point;
  half: Point;
  angle: number;
  kind: RoomKind;
}

export type RoofSpec =
  | { kind: 'flat'; y: number }
  | { kind: 'gabled' | 'hipped'; eave: number; ridge: number; center: Point; half: Point; angle: number; overhang: number };

export interface BuildingLayout {
  id: string;
  building: WorldBuilding;
  kind: BuildingKind;
  /** The footprint's rings: the outside, then courtyards. */
  outer: number[][];
  /** The rooms' outline: inside the outside walls. */
  inner: number[][];
  floorY: number;
  foundation: number;
  wallTop: number;
  levels: BuildingLevel[];
  walls: BuildingWall[];
  stairs: BuildingStair[];
  /** The rectangle cut out of every floor above the ground for the stairs. */
  stairHole: number[] | null;
  rooms: BuildingRoom[];
  roof: RoofSpec;
  /** The front door: the middle of its sill outside, and the way out. */
  entrance: { x: number; z: number; y: number; nx: number; nz: number; width: number } | null;
  /** Whether it can be entered. Parts of buildings, such as towers on a roof, cannot. */
  interior: boolean;
  /** Seeded 0 to 1 for this building, for colours and lit windows. */
  hash: number;
  /** Height of its lowest storey's base, and the top of its walls, above sea level. */
  bottom: number;
}

export interface FacadeStyle {
  bay: number;
  windowWidth: number;
  windowHeight: number;
  sill: number;
  doorWidth: number;
  /** Shop windows on the ground floor. */
  shopfront: boolean;
  /** Industrial halls and churches: windows only high up. */
  high: boolean;
  thickness: number;
}

export function facadeStyle(kind: BuildingKind, hash: number): FacadeStyle {
  switch (kind) {
    case 'house': return { bay: 2.8 + hash * 0.6, windowWidth: 1.0 + hash * 0.3, windowHeight: 1.3, sill: 0.9, doorWidth: 1.0, shopfront: false, high: false, thickness: 0.25 };
    case 'shed': return { bay: 3.5, windowWidth: 0.8, windowHeight: 0.8, sill: 1.2, doorWidth: 1.2, shopfront: false, high: false, thickness: 0.15 };
    case 'apartments': return { bay: 3.0 + hash * 0.4, windowWidth: 1.3, windowHeight: 1.5, sill: 0.85, doorWidth: 1.6, shopfront: false, high: false, thickness: 0.3 };
    case 'retail': return { bay: 3.2, windowWidth: 1.4, windowHeight: 1.5, sill: 0.85, doorWidth: 1.4, shopfront: true, high: false, thickness: 0.3 };
    case 'commercial': return { bay: 3.4, windowWidth: 2.4, windowHeight: 1.9, sill: 0.7, doorWidth: 1.8, shopfront: false, high: false, thickness: 0.3 };
    case 'industrial': return { bay: 6, windowWidth: 3, windowHeight: 1.2, sill: 3, doorWidth: 3.5, shopfront: false, high: true, thickness: 0.3 };
    case 'civic': return { bay: 3.2, windowWidth: 1.5, windowHeight: 2.0, sill: 0.8, doorWidth: 2.0, shopfront: false, high: false, thickness: 0.35 };
    case 'religious': return { bay: 4, windowWidth: 1.2, windowHeight: 3.6, sill: 1.8, doorWidth: 2.0, shopfront: false, high: true, thickness: 0.5 };
  }
}

/** A stable 0 to 1 from text, so a building looks the same in every view and every run. */
export function hashOf(text: string, salt = 0): number {
  let h = 2166136261 ^ salt;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  h ^= h >>> 13;
  h = Math.imul(h, 0x5bd1e995);
  h ^= h >>> 15;
  return (h >>> 0) / 4294967296;
}

export interface LayoutOptions {
  /** False makes every building a closed shell, with no rooms, stairs or doors. */
  interiors?: boolean;
}

export function layoutBuilding(building: WorldBuilding, options: LayoutOptions = {}): BuildingLayout {
  const hash = hashOf(building.id);
  const kind = building.kind;
  const style = facadeStyle(kind, hash);
  const outer = ringsOf(building.points, building.holes);
  const minHeight = building.minHeight ?? 0;
  const part = minHeight > 0;
  const interior = !part && options.interiors !== false && ringArea2(outer[0]!) / 2 >= 6;
  const t = style.thickness;
  const top = building.base + building.height;
  const bottom = building.base + minHeight;
  const floorY = part ? bottom : building.base + PLINTH;
  const foundation = part ? bottom : building.base - FOUNDATION;
  const obb = orientedBox(outer[0]!);

  // The roof, and so how high the walls are.
  let roof: RoofSpec;
  let wallTop: number;
  let ceilingTop: number;
  const roofKind = building.roof ?? 'flat';
  if (roofKind !== 'flat' && !part) {
    const levelsWanted = building.levels ?? 1;
    const walls = Math.max(2.75 * levelsWanted + PLINTH, building.height * 0.55);
    const rise = Math.max(1.2, Math.min(Math.tan((40 * Math.PI) / 180) * obb.half[1], building.height - walls));
    wallTop = Math.min(top - 0.5, building.base + Math.max(walls, building.height - rise));
    wallTop = Math.max(wallTop, floorY + 2.4);
    roof = { kind: roofKind, eave: wallTop, ridge: wallTop + rise, center: obb.center, half: obb.half, angle: obb.angle, overhang: 0.45 };
    ceilingTop = wallTop;
  } else {
    wallTop = Math.max(top, floorY + 2.6);
    const slabTop = wallTop - (part ? 0 : 0.5);
    roof = { kind: 'flat', y: slabTop };
    ceilingTop = slabTop - SLAB;
  }

  // Storeys.
  let count = Math.max(1, building.levels ?? Math.round((ceilingTop - floorY) / 3));
  if (kind === 'religious' || kind === 'industrial') count = 1;
  while (count > 1 && (ceilingTop - floorY) / count < 2.6) count--;
  while ((ceilingTop - floorY) / count > 4.6 && kind !== 'religious' && kind !== 'industrial' && kind !== 'civic') count++;
  const levelHeight = (ceilingTop - floorY) / count;
  const levels: BuildingLevel[] = [];
  for (let i = 0; i < count; i++) levels.push({ index: i, y: floorY + i * levelHeight, height: levelHeight });

  // The rooms' outline: the footprint less the walls' thickness. Courtyards grow by it.
  const inner = outer.map((ring, index) => offsetRing(ring, index === 0 ? t : -t));

  // Outside walls, with windows by bays and the front door on the entrance edge.
  const walls: BuildingWall[] = [];
  const shared = new Set(building.shared ?? []);
  let entrance: BuildingLayout['entrance'] = null;
  outer.forEach((ring, ringIndex) => {
    const n = ring.length / 2;
    const innerRing = inner[ringIndex]!;
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      const ax = ring[i * 2]!;
      const az = ring[i * 2 + 1]!;
      const bx = ring[j * 2]!;
      const bz = ring[j * 2 + 1]!;
      const length = Math.hypot(bx - ax, bz - az);
      if (length < 0.05) continue;
      const ux = (bx - ax) / length;
      const uz = (bz - az) / length;
      const innerS0 = (innerRing[i * 2]! - ax) * ux + (innerRing[i * 2 + 1]! - az) * uz;
      const innerS1 = (innerRing[j * 2]! - ax) * ux + (innerRing[j * 2 + 1]! - az) * uz;
      const isShared = ringIndex === 0 && shared.has(i);
      const openings: WallOpening[] = [];
      const isEntrance = interior && ringIndex === 0 && building.entrance === i;
      if (!isShared) {
        const usable = length - 2 * CORNER_MARGIN;
        const bays = usable >= style.bay ? Math.floor(usable / style.bay) : usable >= style.windowWidth + 0.2 ? 1 : 0;
        const bayWidth = bays > 0 ? usable / bays : 0;
        let doorBay = -1;
        if (isEntrance) {
          if (bays === 0 && length >= style.doorWidth + 0.4) doorBay = -2;
          else doorBay = Math.floor((bays - 1) / 2 + (hash < 0.5 ? 0 : 0.5));
        }
        for (const level of levels) {
          for (let b = 0; b < bays; b++) {
            const centre = CORNER_MARGIN + bayWidth * (b + 0.5);
            if (level.index === 0 && b === doorBay) continue;
            if (level.index === 0 && style.shopfront && !part) {
              const w = Math.min(bayWidth - 0.4, 2.6);
              openings.push({ kind: 'shop', s0: centre - w / 2, s1: centre + w / 2, y0: level.y + 0.35, y1: level.y + Math.min(2.7, level.height - 0.35) });
              continue;
            }
            if (style.high && level.index === 0 && kind === 'industrial' && b % 2 === 1) continue;
            const w = Math.min(style.windowWidth, bayWidth - 0.4);
            const sill = Math.min(style.sill, level.height - 1);
            const h = Math.min(style.windowHeight, level.height - sill - 0.35);
            if (w < 0.4 || h < 0.4) continue;
            openings.push({ kind: 'window', s0: centre - w / 2, s1: centre + w / 2, y0: level.y + sill, y1: level.y + sill + h });
          }
        }
        if (doorBay !== -1) {
          const centre = doorBay === -2 ? length / 2 : CORNER_MARGIN + bayWidth * (doorBay + 0.5);
          const w = Math.min(style.doorWidth, (doorBay === -2 ? length : bayWidth) - 0.3);
          if (w >= 0.85) {
            openings.push({ kind: 'door', s0: centre - w / 2, s1: centre + w / 2, y0: floorY, y1: floorY + Math.min(DOOR_HEIGHT + (w > 1.5 ? 0.25 : 0), levels[0]!.height - 0.3) });
            entrance = { x: ax + ux * centre, z: az + uz * centre, y: floorY, nx: -uz, nz: ux, width: w };
          }
        }
      }
      openings.sort((p, q) => p.s0 - q.s0 || p.y0 - q.y0);
      walls.push({
        id: `${building.id}.w${ringIndex}-${i}`, ax, az, bx, bz, y0: foundation, y1: wallTop, thickness: t, exterior: true, shared: isShared,
        openings, innerS0, innerS1, level: -1,
      });
    }
  });

  const stairs: BuildingStair[] = [];
  let stairHole: number[] | null = null;
  const rooms: BuildingRoom[] = [];
  if (interior) {
    const plan = planInterior(building, inner, obb, levels, entrance, hash);
    stairs.push(...plan.stairs);
    stairHole = plan.hole;
    walls.push(...plan.walls);
    rooms.push(...plan.rooms);
  }

  return { id: building.id, building, kind, outer, inner, floorY, foundation, wallTop, levels, walls, stairs, stairHole, rooms, roof, entrance, interior, hash, bottom };
}

/** The building's own axes: along its long side (u) and across it (v). */
interface Frame {
  center: Point;
  half: Point;
  angle: number;
}

const toWorld = (frame: Frame, u: number, v: number): Point => {
  const c = Math.cos(frame.angle);
  const s = Math.sin(frame.angle);
  return [frame.center[0] + u * c - v * s, frame.center[1] + u * s + v * c];
};

function rectRing(frame: Frame, u0: number, v0: number, u1: number, v1: number): number[] {
  // Counter-clockwise seen from above, whichever way the frame turns.
  const corners = [toWorld(frame, u0, v0), toWorld(frame, u1, v0), toWorld(frame, u1, v1), toWorld(frame, u0, v1)];
  const flat = corners.flat();
  return ringArea2(flat) > 0 ? flat : [...corners].reverse().flat();
}

function rectInside(points: number[], holes: number[], frame: Frame, u0: number, v0: number, u1: number, v1: number): boolean {
  for (let a = 0; a <= 4; a++) for (let b = 0; b <= 2; b++) {
    const [x, z] = toWorld(frame, u0 + ((u1 - u0) * a) / 4, v0 + ((v1 - v0) * b) / 2);
    if (!insidePolygon(x, z, points, holes)) return false;
  }
  return true;
}

function planInterior(building: WorldBuilding, inner: number[][], obb: Frame, levels: BuildingLevel[], entrance: BuildingLayout['entrance'], hash: number): { walls: BuildingWall[]; stairs: BuildingStair[]; hole: number[] | null; rooms: BuildingRoom[] } {
  const kind = building.kind;
  const walls: BuildingWall[] = [];
  const stairs: BuildingStair[] = [];
  const rooms: BuildingRoom[] = [];
  const box = orientedBox(inner[0]!);
  const frame: Frame = { center: box.center, half: box.half, angle: box.angle };
  const [hu, hv] = frame.half;
  const { points: innerPoints, holes: innerHoles } = joinRings(inner);
  const doorUV = entrance ? toFrame(frame, entrance.x, entrance.z) : null;

  // Stairs, if there is more than one storey and room for a flight with a landing at each end.
  let hole: number[] | null = null;
  let stairU: [number, number] | null = null;
  let stairV: [number, number] | null = null;
  if (levels.length > 1) {
    const rise = levels[0]!.height;
    const width = Math.min(1.1, hv * 2 - 0.4);
    for (const steep of [0.62, 0.78, 0.95]) {
      const run = rise / steep;
      const need = run + 1.6;
      if (width < 0.8 || need > hu * 2 - 0.2) continue;
      // Against a long wall first, near an end, then further in: corners of odd shapes fail first.
      const options: [number, number][] = [];
      for (let inset = 0.05; inset <= hv - width / 2; inset += 0.6) {
        for (const side of [1, -1]) {
          const v0 = side > 0 ? hv - inset - width : -hv + inset;
          for (let u0 = -hu + 0.9; u0 <= hu - 0.9 - run + 1e-6; u0 += 0.5) options.push([u0, v0]);
          options.push([hu - 0.9 - run, v0]);
        }
      }
      for (const [u0, v0] of options) {
        if (!rectInside(innerPoints, innerHoles, frame, u0 - 0.8, v0, u0 + run + 0.8, v0 + width)) continue;
        if (doorUV && doorUV[0] > u0 - 1.2 && doorUV[0] < u0 + run + 1.2 && Math.abs(doorUV[1] - (v0 + width / 2)) < width / 2 + 1.4) continue;
        stairU = [u0, u0 + run];
        stairV = [v0, v0 + width];
        break;
      }
      if (stairU) break;
    }
    if (stairU && stairV) {
      hole = rectRing(frame, stairU[0], stairV[0], stairU[1], stairV[1]);
      const vm = (stairV[0] + stairV[1]) / 2;
      const [x0, z0] = toWorld(frame, stairU[0], vm);
      const [x1, z1] = toWorld(frame, stairU[1], vm);
      for (let i = 0; i + 1 < levels.length; i++) {
        stairs.push({ level: i, from: [x0, levels[i]!.y, z0], to: [x1, levels[i + 1]!.y, z1], width: stairV[1] - stairV[0] });
      }
    }
  }

  // Rooms: cross walls every few metres along the long side, and a corridor down a wide building.
  const open = kind === 'retail' || kind === 'industrial' || kind === 'religious' || kind === 'shed' || hu * 2 < 5.5;
  const corridor = !open && hv * 2 > 9.5;
  const roomLength = kind === 'commercial' || kind === 'civic' ? 5.5 : 4.2 + hash * 0.8;
  const crossings: number[] = [];
  if (!open) {
    const count = Math.max(0, Math.round((hu * 2) / roomLength) - 1);
    for (let k = 1; k <= count; k++) {
      let u = -hu + (hu * 2 * k) / (count + 1);
      // Keep clear of the stairs and their landings.
      if (stairU && u > stairU[0] - 1 && u < stairU[1] + 1) u = u - stairU[0] < stairU[1] - u ? stairU[0] - 1 : stairU[1] + 1;
      if (u > -hu + 1.5 && u < hu - 1.5 && !crossings.some((other) => Math.abs(other - u) < 2)) crossings.push(u);
    }
    crossings.sort((a, b) => a - b);
  }
  const corridorV: [number, number] = [-0.65, 0.65];

  levels.forEach((level) => {
    const y0 = level.y;
    const y1 = level.y + level.height - SLAB;
    const addWall = (ua: number, va: number, ub: number, vb: number, doorAt: number[]): void => {
      // No wall through the stairwell: split one that would cross it, and keep the doors where they were.
      if (stairU && stairV) {
        const [su0, su1, sv0, sv1] = [stairU[0] - 0.15, stairU[1] + 0.15, stairV[0] - 0.15, stairV[1] + 0.15];
        const alongU = Math.abs(vb - va) < 1e-6;
        const [c, lo, hi] = alongU ? [va, Math.min(ua, ub), Math.max(ua, ub)] : [ua, Math.min(va, vb), Math.max(va, vb)];
        const [k0, k1, w0, w1] = alongU ? [su0, su1, sv0, sv1] : [sv0, sv1, su0, su1];
        if (c > w0 && c < w1 && hi > k0 && lo < k1) {
          const start = alongU ? ua : va;
          const sign = (alongU ? ub - ua : vb - va) >= 0 ? 1 : -1;
          const at = (t: number) => (alongU ? [t, va] : [ua, t]) as [number, number];
          const doorsAt = (from: number) => doorAt.map((d) => start + sign * d).map((t) => (t - from) * sign).filter((d) => d > 0);
          if (k0 - lo > 0.8) {
            const [a, b] = sign > 0 ? [lo, k0] : [k0, lo];
            addWall(...at(a), ...at(b), doorsAt(a));
          }
          if (hi - k1 > 0.8) {
            const [a, b] = sign > 0 ? [k1, hi] : [hi, k1];
            addWall(...at(a), ...at(b), doorsAt(a));
          }
          return;
        }
      }
      const [ax0, az0] = toWorld(frame, ua, va);
      const [bx0, bz0] = toWorld(frame, ub, vb);
      const dx = bx0 - ax0;
      const dz = bz0 - az0;
      const length = Math.hypot(dx, dz);
      for (const [s0, s1] of insideSpans(ax0, az0, dx / length, dz / length, inner)) {
        const a = Math.max(0, s0);
        const b = Math.min(length, s1);
        if (b - a < 0.8) continue;
        const ax = ax0 + (dx / length) * a;
        const az = az0 + (dz / length) * a;
        const bx = ax0 + (dx / length) * b;
        const bz = az0 + (dz / length) * b;
        const span = b - a;
        const openings: WallOpening[] = [];
        const doors = doorAt.length ? doorAt.map((d) => d - a).filter((d) => d > 0.2 && d < span - 0.2) : [span / 2];
        for (const d of doors.length ? doors : [span / 2]) {
          const w = Math.min(INNER_DOOR, span - 0.3);
          if (w < 0.7) continue;
          const c = Math.max(w / 2 + 0.1, Math.min(span - w / 2 - 0.1, d));
          openings.push({ kind: 'door', s0: c - w / 2, s1: c + w / 2, y0, y1: y0 + Math.min(2.1, level.height - SLAB - 0.15) });
        }
        // A wall between rooms is drawn on its middle line, so both faces run its full length.
        walls.push({ id: `${building.id}.p${level.index}-${walls.length}`, ax, az, bx, bz, y0, y1, thickness: PARTITION, exterior: false, shared: false, openings, innerS0: 0, innerS1: span, level: level.index });
      }
    };
    const crossDoor = (index: number) => {
      // Alternate sides, so rooms in a row make a winding way through.
      const along = (index % 2 === 0 ? 1 : -1) * (hv - 0.9);
      return corridor ? [] : [along];
    };
    crossings.forEach((u, index) => {
      if (corridor) {
        addWall(u, -hv - 0.5, u, corridorV[0], [hv]);
        addWall(u, corridorV[1], u, hv + 0.5, [0.5]);
      } else addWall(u, -hv - 0.5, u, hv + 0.5, crossDoor(index).map((v) => v + hv + 0.5));
    });
    if (corridor) {
      const bounds = [-hu, ...crossings, hu];
      const doorsAlong = bounds.slice(0, -1).map((u, k) => (u + bounds[k + 1]!) / 2 + hu + 0.5);
      addWall(-hu - 0.5, corridorV[0], hu + 0.5, corridorV[0], doorsAlong);
      addWall(-hu - 0.5, corridorV[1], hu + 0.5, corridorV[1], doorsAlong);
    }

    // What each room is, for furniture and lights.
    const bounds = [-hu, ...crossings, hu];
    const bands: [number, number][] = corridor ? [[-hv, corridorV[0]], [corridorV[0], corridorV[1]], [corridorV[1], hv]] : [[-hv, hv]];
    for (let k = 0; k + 1 < bounds.length; k++) {
      for (const [v0, v1] of bands) {
        const u0 = bounds[k]!;
        const u1 = bounds[k + 1]!;
        const [cx, cz] = toWorld(frame, (u0 + u1) / 2, (v0 + v1) / 2);
        if (!insidePolygon(cx, cz, innerPoints, innerHoles)) continue;
        const isCorridor = corridor && v0 === corridorV[0];
        rooms.push({ level: level.index, center: [cx, cz], half: [(u1 - u0) / 2 - 0.1, (v1 - v0) / 2 - 0.1], angle: frame.angle, kind: roomKind(kind, level.index, k, bounds.length - 1, isCorridor, hash) });
      }
    }
  });
  return { walls, stairs, hole, rooms };
}

function toFrame(frame: Frame, x: number, z: number): Point {
  const c = Math.cos(frame.angle);
  const s = Math.sin(frame.angle);
  const dx = x - frame.center[0];
  const dz = z - frame.center[1];
  return [dx * c + dz * s, -dx * s + dz * c];
}

function roomKind(kind: BuildingKind, level: number, index: number, count: number, corridor: boolean, hash: number): RoomKind {
  if (corridor) return 'hall';
  switch (kind) {
    case 'retail': return level === 0 ? 'shop' : 'store';
    case 'industrial': return 'workshop';
    case 'religious': return 'worship';
    case 'shed': return 'store';
    case 'commercial':
    case 'civic': return level === 0 && index === 0 ? 'hall' : 'office';
    default: {
      const cycle: RoomKind[] = level === 0 ? ['living', 'kitchen', 'bathroom', 'hall'] : ['bedroom', 'bathroom', 'bedroom', 'living'];
      return count === 1 ? (level === 0 ? 'living' : 'bedroom') : cycle[(index + Math.floor(hash * 4)) % cycle.length]!;
    }
  }
}

/** The outer ring of a footprint's walls, for a quick test of whether a point is in the building. */
export function insideBuilding(layout: BuildingLayout, x: number, z: number): boolean {
  const { points, holes } = joinRings(layout.outer);
  const box = bboxOf(layout.outer[0]!);
  if (x < box.minX || x > box.maxX || z < box.minZ || z > box.maxZ) return false;
  return insidePolygon(x, z, points, holes);
}

/** The solid parts of a wall, as rectangles along it and up it, around its openings. */
export function wallPieces(length: number, y0: number, y1: number, openings: readonly WallOpening[], s0 = 0, s1 = length): { s0: number; s1: number; y0: number; y1: number }[] {
  const cuts = new Set<number>([s0, s1]);
  for (const opening of openings) {
    if (opening.s1 <= s0 || opening.s0 >= s1) continue;
    cuts.add(Math.max(s0, opening.s0));
    cuts.add(Math.min(s1, opening.s1));
  }
  const xs = [...cuts].sort((a, b) => a - b);
  const pieces: { s0: number; s1: number; y0: number; y1: number }[] = [];
  for (let i = 0; i + 1 < xs.length; i++) {
    const a = xs[i]!;
    const b = xs[i + 1]!;
    if (b - a < 1e-4) continue;
    const mid = (a + b) / 2;
    const holes = openings.filter((o) => o.s0 < mid && o.s1 > mid).map((o) => [Math.max(y0, o.y0), Math.min(y1, o.y1)] as const).sort((p, q) => p[0] - q[0]);
    let cursor = y0;
    for (const [h0, h1] of holes) {
      if (h0 > cursor + 1e-4) pieces.push({ s0: a, s1: b, y0: cursor, y1: h0 });
      cursor = Math.max(cursor, h1);
    }
    if (y1 > cursor + 1e-4) pieces.push({ s0: a, s1: b, y0: cursor, y1 });
  }
  // Merge pieces stacked in neighbouring columns with the same heights, to keep boxes few.
  const merged: typeof pieces = [];
  for (const piece of pieces) {
    const last = merged.find((p) => Math.abs(p.s1 - piece.s0) < 1e-4 && Math.abs(p.y0 - piece.y0) < 1e-4 && Math.abs(p.y1 - piece.y1) < 1e-4);
    if (last) last.s1 = piece.s1;
    else merged.push({ ...piece });
  }
  return merged;
}

