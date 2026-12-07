import type { AssetEntry, BuildOp, ModelMetrics, SceneModel, StaticBox, Structures, Surface, SurfaceMaterial, Vec3, Wall, WallOpening } from '@yuri3d/schema';
import { wallFrame } from './index.ts';

/**
 * Turns building steps into new scene and project data. The editor and agents both build through
 * this, so a step means the same whoever asks for it. Nothing here checks the result as a whole:
 * the project is loaded and validated afterwards, as for any other edit.
 */

export class BuildError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

export const DOOR = { width: 0.9, height: 2.1 };
export const WINDOW = { width: 1.2, height: 1.1 };

/** The parts of a scene file that building changes. */
export interface BuildScene {
  structures?: Structures;
  models?: SceneModel[];
  staticBoxes?: StaticBox[];
  [key: string]: unknown;
}

export interface BuildInput {
  scene: BuildScene;
  materials: Record<string, SurfaceMaterial>;
  assets: readonly AssetEntry[];
}

export interface BuildOutput {
  /** Top-level scene fields to replace. */
  scene: Partial<Pick<BuildScene, 'structures' | 'models' | 'staticBoxes'>>;
  /** The whole material library, when a step changed it. */
  materials?: Record<string, SurfaceMaterial>;
  /** The ID each step gave what it made or changed, in order. */
  built: string[];
  label: string;
}

const round = (value: number, places = 3) => {
  const scale = 10 ** places;
  const rounded = Math.round(value * scale) / scale;
  return Object.is(rounded, -0) ? 0 : rounded;
};

/** Every ID the scene uses, so a new one cannot clash with any of them. */
function idsOf(value: unknown, into = new Set<string>()): Set<string> {
  if (Array.isArray(value)) for (const item of value) idsOf(item, into);
  else if (value !== null && typeof value === 'object') {
    for (const [key, item] of Object.entries(value)) {
      if (key === 'id' && typeof item === 'string') into.add(item);
      else idsOf(item, into);
    }
  }
  return into;
}

/** Which side of a wall a ground point is on. `left` is on the left walking from `from` to `to`. */
export function wallSideAt(wall: Wall, point: readonly [number, number]): 'left' | 'right' {
  const dx = wall.to[0] - wall.from[0];
  const dz = wall.to[1] - wall.from[1];
  // The left of a direction (dx, dz) on the ground, seen from above with y up, is (dz, -dx).
  const across = (point[0] - wall.from[0]) * dz - (point[1] - wall.from[1]) * dx;
  return across > 0 ? 'left' : 'right';
}

/** How far along a wall from its `from` end a ground point is, within the wall's length. */
export function alongWall(wall: Wall, point: readonly [number, number]): number {
  const frame = wallFrame(wall);
  if (!frame) return 0;
  const start = frame.axis === 0 ? wall.from[0] : wall.from[1];
  const at = frame.axis === 0 ? point[0] : point[1];
  return Math.min(frame.length, Math.max(0, (at - start) * frame.sign));
}

/** A model's native size, in metres. */
export const sizeOf = (metrics: ModelMetrics): Vec3 => [0, 1, 2].map((axis) => metrics.bounds.max[axis]! - metrics.bounds.min[axis]!) as unknown as Vec3;

/** How much to scale a model so its longest side is `size`, or it is `height` tall. 1 when neither is asked. */
export function scaleFor(metrics: ModelMetrics, options: { size?: number; height?: number }): number {
  const native = sizeOf(metrics);
  if (options.size !== undefined) return options.size / Math.max(...native);
  if (options.height !== undefined) return options.height / Math.max(native[1], 1e-6);
  return 1;
}

/**
 * Where a model goes so that its footprint is centred on `at`, turned by `yaw`, and its lowest point
 * stands at `at`'s height, with a box collider around it. Generated models are rarely made standing
 * on their origin, so this is worked out from their bounds rather than assumed.
 */
export function placement(metrics: ModelMetrics, at: Vec3, yaw: number, scale: number, collider = true): Pick<SceneModel, 'position' | 'yaw' | 'scale' | 'collider'> {
  const { min, max } = metrics.bounds;
  const cx = ((min[0] + max[0]) / 2) * scale;
  const cz = ((min[2] + max[2]) / 2) * scale;
  const cos = Math.cos(yaw);
  const sin = Math.sin(yaw);
  // A turn by yaw about y, as the view applies it.
  const rx = cx * cos + cz * sin;
  const rz = -cx * sin + cz * cos;
  const [sx, sy, sz] = sizeOf(metrics).map((value) => value * scale) as [number, number, number];
  const result: Pick<SceneModel, 'position' | 'yaw' | 'scale' | 'collider'> = {
    position: [round(at[0] - rx), round(at[1] - min[1] * scale), round(at[2] - rz)],
    ...(yaw !== 0 ? { yaw: round(yaw, 4) } : {}),
    ...(Math.abs(scale - 1) > 1e-9 ? { scale: round(scale, 4) } : {}),
  };
  if (collider) {
    result.collider = {
      offset: [round(rx), round(((min[1] + max[1]) / 2) * scale), round(rz)],
      halfExtents: [round((Math.abs(cos) * sx + Math.abs(sin) * sz) / 2), round(sy / 2), round((Math.abs(sin) * sx + Math.abs(cos) * sz) / 2)],
    };
  }
  return result;
}

/** Where a placed model's footprint is centred, and the height its lowest point stands at: the `at` that placed it. */
export function footprintOf(model: SceneModel, metrics: ModelMetrics): Vec3 {
  const scale = model.scale ?? 1;
  const { min, max } = metrics.bounds;
  const yaw = model.yaw ?? 0;
  const cx = ((min[0] + max[0]) / 2) * scale;
  const cz = ((min[2] + max[2]) / 2) * scale;
  return [
    round(model.position[0] + cx * Math.cos(yaw) + cz * Math.sin(yaw)),
    round(model.position[1] + min[1] * scale),
    round(model.position[2] - cx * Math.sin(yaw) + cz * Math.cos(yaw)),
  ];
}

const lastSegment = (id: string) => id.split('.').at(-1)!.replace(/[^A-Za-z0-9_-]/g, '') || 'model';

/** Applies building steps to copies of the scene and material library, in order. */
export function planBuild(input: BuildInput, ops: readonly BuildOp[]): BuildOutput {
  const structures: Structures = structuredClone(input.scene.structures ?? { walls: [] });
  const models: SceneModel[] = structuredClone(input.scene.models ?? []);
  const boxes: StaticBox[] = structuredClone(input.scene.staticBoxes ?? []);
  const materials = structuredClone(input.materials);
  const used = idsOf(input.scene);
  const touched = { structures: false, models: false, staticBoxes: false, materials: false };
  const built: string[] = [];

  const claim = (id: string) => {
    if (used.has(id)) throw new BuildError('DUPLICATE_ID', `The scene already has something called ${id}`);
    used.add(id);
    return id;
  };
  const fresh = (base: string) => {
    for (let n = 1; ; n++) {
      if (!used.has(`${base}-${n}`)) return claim(`${base}-${n}`);
    }
  };
  const named = (id: string | undefined, base: string) => (id === undefined ? fresh(base) : claim(id));
  const model = (asset: string) => {
    const entry = input.assets.find((candidate) => candidate.id === asset);
    if (!entry) throw new BuildError('UNKNOWN_ASSET', `No asset called ${asset}`);
    if (entry.kind !== 'glb' || !entry.model) throw new BuildError('NOT_A_MODEL', `${asset} is a ${entry.kind}, not a model`);
    return entry.model;
  };
  const surfaces = () => [...(structures.floors ?? []), ...(structures.ceilings ?? [])];
  const wallById = (id: string) => structures.walls.find((wall) => wall.id === id);

  for (const op of ops) {
    switch (op.op) {
      case 'wall': {
        const wall: Wall = { id: named(op.id, 'wall'), from: op.from, to: op.to };
        if (op.height !== undefined) wall.height = op.height;
        if (op.thickness !== undefined) wall.thickness = op.thickness;
        if (op.materials) wall.materials = op.materials;
        structures.walls.push(wall);
        touched.structures = true;
        built.push(wall.id);
        break;
      }
      case 'room': {
        const id = named(op.id, 'room');
        const [x0, z0] = [Math.min(op.min[0], op.max[0]), Math.min(op.min[1], op.max[1])];
        const [x1, z1] = [Math.max(op.min[0], op.max[0]), Math.max(op.min[1], op.max[1])];
        if (x1 - x0 < 0.5 || z1 - z0 < 0.5) throw new BuildError('TOO_SMALL', 'A room must be at least 0.5 m across each way');
        // Clockwise seen from above, so the left of every wall is outside.
        const corners: [string, [number, number], [number, number]][] = [
          ['north', [x0, z0], [x1, z0]],
          ['east', [x1, z0], [x1, z1]],
          ['south', [x1, z1], [x0, z1]],
          ['west', [x0, z1], [x0, z0]],
        ];
        for (const [side, from, to] of corners) {
          const wall: Wall = { id: claim(`${id}-${side}`), from, to };
          if (op.height !== undefined) wall.height = op.height;
          if (op.thickness !== undefined) wall.thickness = op.thickness;
          if (op.outside !== undefined || op.inside !== undefined) {
            wall.materials = { ...(op.outside !== undefined ? { left: op.outside } : {}), ...(op.inside !== undefined ? { right: op.inside } : {}) };
          }
          structures.walls.push(wall);
        }
        const points: [number, number][] = [[x0, z0], [x1, z0], [x1, z1], [x0, z1]];
        const floor: Surface = { id: claim(`${id}-floor`), points, ...(op.floor !== undefined ? { material: op.floor } : {}) };
        (structures.floors ??= []).push(floor);
        if (op.ceiling !== false) {
          const ceiling: Surface = { id: claim(`${id}-ceiling`), points, y: op.height ?? 2.7 };
          if (typeof op.ceiling === 'string') ceiling.material = op.ceiling;
          (structures.ceilings ??= []).push(ceiling);
        }
        touched.structures = true;
        built.push(id);
        break;
      }
      case 'opening': {
        const wall = wallById(op.wall);
        if (!wall) throw new BuildError('UNKNOWN_TARGET', `No wall called ${op.wall}`);
        const frame = wallFrame(wall);
        if (!frame) throw new BuildError('UNKNOWN_TARGET', `${op.wall} is not a straight wall along an axis`);
        const defaults = op.kind === 'door' ? DOOR : WINDOW;
        const width = op.width ?? defaults.width;
        if (width > frame.length) throw new BuildError('TOO_WIDE', `A ${width} m ${op.kind} does not fit in ${op.wall}, which is ${frame.length} m long`);
        const opening: WallOpening = {
          id: named(op.id, `${wall.id}-${op.kind}`),
          kind: op.kind,
          offset: round(Math.min(frame.length - width, Math.max(0, op.at - width / 2))),
          width,
          height: op.height ?? defaults.height,
        };
        if (op.kind === 'window' && op.sill !== undefined) opening.sill = op.sill;
        (wall.openings ??= []).push(opening);
        wall.openings.sort((a, b) => a.offset - b.offset);
        touched.structures = true;
        built.push(opening.id);
        break;
      }
      case 'floor':
      case 'ceiling': {
        const surface: Surface = { id: named(op.id, op.op), points: op.points };
        if (op.op === 'ceiling') surface.y = op.y;
        if (op.material !== undefined) surface.material = op.material;
        if (op.op === 'floor') (structures.floors ??= []).push(surface);
        else (structures.ceilings ??= []).push(surface);
        touched.structures = true;
        built.push(surface.id);
        break;
      }
      case 'paint': {
        if (!Object.hasOwn(materials, op.material)) throw new BuildError('UNKNOWN_MATERIAL', `The library has no material called ${op.material}`);
        const wall = wallById(op.target);
        const surface = surfaces().find((candidate) => candidate.id === op.target);
        if (wall) {
          const side = op.side ?? 'both';
          wall.materials = { ...wall.materials };
          if (side !== 'right') wall.materials.left = op.material;
          if (side !== 'left') wall.materials.right = op.material;
        } else if (surface) {
          surface.material = op.material;
        } else {
          throw new BuildError('UNKNOWN_TARGET', `No wall, floor or ceiling called ${op.target}`);
        }
        touched.structures = true;
        built.push(op.target);
        break;
      }
      case 'place': {
        const metrics = model(op.asset);
        const scale = scaleFor(metrics, op);
        if (!(scale > 0 && scale <= 1000)) throw new BuildError('BAD_SIZE', `${op.asset} cannot be scaled by ${scale}`);
        const placed: SceneModel = { id: named(op.id, lastSegment(op.asset)), asset: op.asset, ...placement(metrics, op.at, op.yaw ?? 0, scale, op.collider ?? true) };
        models.push(placed);
        touched.models = true;
        built.push(placed.id);
        break;
      }
      case 'move': {
        const index = models.findIndex((candidate) => candidate.id === op.id);
        if (index < 0) throw new BuildError('UNKNOWN_TARGET', `No model called ${op.id}`);
        const current = models[index]!;
        const metrics = model(current.asset);
        const at = op.at ?? footprintOf(current, metrics);
        const { position: _position, yaw: _yaw, scale: _scale, collider, ...rest } = current;
        models[index] = { ...rest, ...placement(metrics, at, op.yaw ?? current.yaw ?? 0, current.scale ?? 1, collider !== undefined) };
        touched.models = true;
        built.push(op.id);
        break;
      }
      case 'material': {
        materials[op.id] = op.material;
        touched.materials = true;
        built.push(op.id);
        break;
      }
      case 'remove': {
        const removeFrom = <T extends { id: string }>(list: T[] | undefined) => {
          const index = list?.findIndex((item) => item.id === op.id) ?? -1;
          if (index >= 0) list!.splice(index, 1);
          return index >= 0;
        };
        if (removeFrom(structures.walls) || removeFrom(structures.floors) || removeFrom(structures.ceilings)) touched.structures = true;
        else if (structures.walls.some((wall) => removeFrom(wall.openings))) {
          for (const wall of structures.walls) if (wall.openings?.length === 0) delete wall.openings;
          touched.structures = true;
        } else if (removeFrom(models)) touched.models = true;
        else if (removeFrom(boxes)) touched.staticBoxes = true;
        else throw new BuildError('UNKNOWN_TARGET', `Nothing removable is called ${op.id}`);
        used.delete(op.id);
        built.push(op.id);
        break;
      }
    }
  }

  const first = ops[0]!;
  const what = 'id' in first && first.id ? first.id : 'target' in first ? first.target : built[0] ?? '';
  return {
    scene: {
      ...(touched.structures ? { structures } : {}),
      ...(touched.models ? { models } : {}),
      ...(touched.staticBoxes ? { staticBoxes: boxes } : {}),
    },
    ...(touched.materials ? { materials } : {}),
    built,
    label: ops.length === 1 ? `${first.op} ${what}` : `${ops.length} building steps`,
  };
}
