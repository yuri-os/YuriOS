import type { CommandOutcome, GamePackage, SimContext, World } from '@yuri3d/core';
import { propBlocks, refreshNavigation, type Prop } from '@yuri3d/gameplay-interaction';
import { inventoryOf, type Inventory } from '@yuri3d/gameplay-inventory';
import type { Capsule, Transform } from '@yuri3d/gameplay-locomotion';
import { Type, Vec3, type Static, type StaticBox } from '@yuri3d/schema';

const FLOOR_TOP = 0.25;

export const BuildingDef = Type.Object({
  /** The rectangle things may be placed in, as x then z. */
  area: Type.Object({ min: Type.Tuple([Type.Number(), Type.Number()]), max: Type.Tuple([Type.Number(), Type.Number()]) }, { additionalProperties: false }),
  /** Positions snap to multiples of this, in metres. */
  grid: Type.Number({ exclusiveMinimum: 0 }),
  furnishings: Type.Array(Type.Object({
    id: Type.String({ minLength: 1 }),
    name: Type.String(),
    price: Type.Integer({ minimum: 0 }),
    halfExtents: Vec3,
    color: Type.String(),
  }, { additionalProperties: false })),
}, { additionalProperties: false });
export type BuildingDef = Static<typeof BuildingDef>;

const Placement = Type.Object({ furnishing: Type.String(), rotation: Type.Integer({ minimum: 0, maximum: 3 }) }, { additionalProperties: false });
type Placement = Static<typeof Placement>;

const HistoryEntry = Type.Union([
  Type.Object({ op: Type.Literal('place'), id: Type.String(), furnishing: Type.String(), x: Type.Number(), z: Type.Number(), rotation: Type.Integer(), cost: Type.Integer() }, { additionalProperties: false }),
  Type.Object({ op: Type.Literal('rotate'), id: Type.String(), from: Type.Integer(), to: Type.Integer() }, { additionalProperties: false }),
]);
type HistoryEntry = Static<typeof HistoryEntry>;

const BUILDING_ENTITY = '_building';
const BuildingState = Type.Object({
  next: Type.Integer({ minimum: 1 }),
  undo: Type.Array(HistoryEntry),
  redo: Type.Array(HistoryEntry),
}, { additionalProperties: false });
type BuildingState = Static<typeof BuildingState>;

const MAX_HISTORY = 64;

const PlaceObject = Type.Object({ type: Type.Literal('PlaceObject'), actor: Type.String(), furnishing: Type.String(), x: Type.Number({ minimum: -1e5, maximum: 1e5 }), z: Type.Number({ minimum: -1e5, maximum: 1e5 }), rotation: Type.Optional(Type.Integer({ minimum: 0, maximum: 3 })) }, { additionalProperties: false });
const RotateObject = Type.Object({ type: Type.Literal('RotateObject'), actor: Type.String(), id: Type.String() }, { additionalProperties: false });
const UndoPlacement = Type.Object({ type: Type.Literal('UndoPlacement'), actor: Type.String() }, { additionalProperties: false });
const RedoPlacement = Type.Object({ type: Type.Literal('RedoPlacement'), actor: Type.String() }, { additionalProperties: false });

export interface BuildingView {
  catalogue: { id: string; name: string; price: number }[];
  placed: { id: string; furnishing: string; name: string; x: number; z: number; rotation: number }[];
  canUndo: boolean;
  canRedo: boolean;
}

const reject = (code: string, message: string): CommandOutcome => ({ status: 'rejected', code, message });

/** A quarter turn swaps a box's width and depth, which is all rotation needs to change for a footprint. */
const turned = (half: Vec3, rotation: number): Vec3 => (rotation % 2 === 0 ? half : [half[2], half[1], half[0]]);

/** Placing, turning, and undoing furniture. Every change passes the same checks, including a redo. */
export function createBuildingPackage(def: BuildingDef, sceneBoxes: readonly StaticBox[]): GamePackage {
  const catalogue = new Map(def.furnishings.map((item) => [item.id, item]));
  const standing = sceneBoxes.filter((box) => box.center[1] + box.halfExtents[1] > FLOOR_TOP);
  const stateOf = (world: World) => world.get<BuildingState>(BUILDING_ENTITY, 'buildingState')!;
  const snap = (value: number) => Math.round(value / def.grid) * def.grid;

  /** What would stop this footprint going here, or null. `self` is the one being moved. */
  const problem = (ctx: SimContext, x: number, z: number, half: Vec3, self: string | null): CommandOutcome | null => {
    const { min, max } = def.area;
    if (x - half[0] < min[0] || x + half[0] > max[0] || z - half[2] < min[1] || z + half[2] > max[1]) return reject('OUT_OF_AREA', 'It does not fit there');
    const overlaps = (cx: number, cz: number, hx: number, hz: number) => Math.abs(x - cx) < half[0] + hx && Math.abs(z - cz) < half[2] + hz;
    if (standing.some((box) => overlaps(box.center[0], box.center[2], box.halfExtents[0], box.halfExtents[2]))) return reject('OVERLAP', 'Something is already there');
    for (const id of ctx.world.query('prop', 'transform')) {
      const prop = ctx.world.get<Prop>(id, 'prop')!;
      if (id === self || !propBlocks(prop)) continue;
      const [cx, , cz] = ctx.world.get<Transform>(id, 'transform')!.position;
      if (overlaps(cx, cz, prop.halfExtents[0], prop.halfExtents[2])) return reject('OVERLAP', 'Something is already there');
    }
    for (const id of ctx.world.query('capsule', 'transform')) {
      const { radius } = ctx.world.get<Capsule>(id, 'capsule')!;
      const [cx, , cz] = ctx.world.get<Transform>(id, 'transform')!.position;
      if (overlaps(cx, cz, radius, radius)) return reject('OVERLAP', 'Someone is standing there');
    }
    return null;
  };

  const spawn = (ctx: SimContext, entry: Extract<HistoryEntry, { op: 'place' }>) => {
    const item = catalogue.get(entry.furnishing)!;
    const halfExtents = turned(item.halfExtents, entry.rotation);
    const position: Vec3 = [entry.x, halfExtents[1], entry.z];
    ctx.world.spawn(entry.id);
    ctx.world.set<Transform>(entry.id, 'transform', { position, yaw: 0 });
    ctx.world.set<Prop>(entry.id, 'prop', { halfExtents, color: item.color, placed: true });
    ctx.world.set<Placement>(entry.id, 'placement', { furnishing: entry.furnishing, rotation: entry.rotation });
    ctx.physics?.addStaticBox(entry.id, position, halfExtents);
    refreshNavigation(ctx, sceneBoxes);
  };

  const unspawn = (ctx: SimContext, id: string) => {
    ctx.physics?.removeBody(id);
    ctx.world.despawn(id);
    refreshNavigation(ctx, sceneBoxes);
  };

  const applyRotation = (ctx: SimContext, id: string, rotation: number) => {
    const prop = ctx.world.get<Prop>(id, 'prop')!;
    const placement = ctx.world.get<Placement>(id, 'placement')!;
    prop.halfExtents = turned(catalogue.get(placement.furnishing)!.halfExtents, rotation);
    placement.rotation = rotation;
    ctx.physics?.removeBody(id);
    ctx.physics?.addStaticBox(id, ctx.world.get<Transform>(id, 'transform')!.position, prop.halfExtents);
    refreshNavigation(ctx, sceneBoxes);
  };

  const remember = (state: BuildingState, entry: HistoryEntry) => {
    state.undo.push(entry);
    if (state.undo.length > MAX_HISTORY) state.undo.shift();
    state.redo.length = 0;
  };

  const pocketsOf = (ctx: SimContext, actor: string): Inventory | CommandOutcome => inventoryOf(ctx.world, actor) ?? reject('NO_INVENTORY', `${actor} has no money`);
  const failed = (value: Inventory | CommandOutcome): value is CommandOutcome => 'status' in value;

  const place = (ctx: SimContext, actor: string, entry: Extract<HistoryEntry, { op: 'place' }>): CommandOutcome => {
    const pockets = pocketsOf(ctx, actor);
    if (failed(pockets)) return pockets;
    const blocked = problem(ctx, entry.x, entry.z, turned(catalogue.get(entry.furnishing)!.halfExtents, entry.rotation), null);
    if (blocked) return blocked;
    if (pockets.money < entry.cost) return reject('NOT_ENOUGH_MONEY', `It costs ${entry.cost}, and you have ${pockets.money}`);
    pockets.money -= entry.cost;
    spawn(ctx, entry);
    ctx.emit('building.placed', { actor, id: entry.id, furnishing: entry.furnishing, cost: entry.cost });
    return { status: 'accepted' };
  };

  const rotate = (ctx: SimContext, actor: string, id: string, to: number): CommandOutcome => {
    const half = turned(catalogue.get(ctx.world.get<Placement>(id, 'placement')!.furnishing)!.halfExtents, to);
    const [x, , z] = ctx.world.get<Transform>(id, 'transform')!.position;
    const blocked = problem(ctx, x, z, half, id);
    if (blocked) return blocked;
    applyRotation(ctx, id, to);
    ctx.emit('building.rotated', { actor, id, rotation: to });
    return { status: 'accepted' };
  };

  return {
    id: 'gameplay.building',
    version: '1.0.0',
    dependencies: { 'gameplay.interaction': '1.0.0', 'gameplay.inventory': '1.0.0' },
    components: { placement: Placement, buildingState: BuildingState },
    state: () => ({ [BUILDING_ENTITY]: { buildingState: { next: 1, undo: [], redo: [] } satisfies BuildingState } }),
    commands: [
      {
        type: 'PlaceObject',
        schema: PlaceObject,
        handle(command: Static<typeof PlaceObject>, ctx) {
          const item = catalogue.get(command.furnishing);
          if (!item) return reject('UNKNOWN_FURNISHING', `No furnishing ${command.furnishing}`);
          const state = stateOf(ctx.world);
          const entry = { op: 'place' as const, id: `placed-${state.next}`, furnishing: item.id, x: snap(command.x), z: snap(command.z), rotation: command.rotation ?? 0, cost: item.price };
          const outcome = place(ctx, command.actor, entry);
          if (outcome.status === 'accepted') {
            state.next += 1;
            remember(state, entry);
          }
          return outcome;
        },
      },
      {
        type: 'RotateObject',
        schema: RotateObject,
        handle(command: Static<typeof RotateObject>, ctx) {
          const placement = ctx.world.get<Placement>(command.id, 'placement');
          if (!placement) return reject('NOT_PLACED', `${command.id} was not placed`);
          const entry = { op: 'rotate' as const, id: command.id, from: placement.rotation, to: (placement.rotation + 1) % 4 };
          const outcome = rotate(ctx, command.actor, command.id, entry.to);
          if (outcome.status === 'accepted') remember(stateOf(ctx.world), entry);
          return outcome;
        },
      },
      {
        type: 'UndoPlacement',
        schema: UndoPlacement,
        handle(command: Static<typeof UndoPlacement>, ctx) {
          const state = stateOf(ctx.world);
          const entry = state.undo.at(-1);
          if (!entry) return reject('NOTHING_TO_UNDO', 'Nothing to undo');
          if (entry.op === 'place') {
            const pockets = pocketsOf(ctx, command.actor);
            if (failed(pockets)) return pockets;
            pockets.money += entry.cost;
            unspawn(ctx, entry.id);
          } else {
            const outcome = rotate(ctx, command.actor, entry.id, entry.from);
            if (outcome.status === 'rejected') return outcome;
          }
          state.undo.pop();
          state.redo.push(entry);
          ctx.emit('building.undone', { actor: command.actor, id: entry.id, op: entry.op });
          return { status: 'accepted' };
        },
      },
      {
        type: 'RedoPlacement',
        schema: RedoPlacement,
        handle(command: Static<typeof RedoPlacement>, ctx) {
          const state = stateOf(ctx.world);
          const entry = state.redo.at(-1);
          if (!entry) return reject('NOTHING_TO_REDO', 'Nothing to redo');
          const outcome = entry.op === 'place' ? place(ctx, command.actor, entry) : rotate(ctx, command.actor, entry.id, entry.to);
          if (outcome.status === 'rejected') return outcome;
          state.redo.pop();
          state.undo.push(entry);
          return outcome;
        },
      },
    ],
    observe({ world }): BuildingView {
      const state = world.get<BuildingState>(BUILDING_ENTITY, 'buildingState');
      return {
        catalogue: def.furnishings.map(({ id, name, price }) => ({ id, name, price })),
        placed: world.query('placement', 'transform').map((id) => {
          const placement = world.get<Placement>(id, 'placement')!;
          const [x, , z] = world.get<Transform>(id, 'transform')!.position;
          return { id, furnishing: placement.furnishing, name: catalogue.get(placement.furnishing)?.name ?? placement.furnishing, x, z, rotation: placement.rotation };
        }),
        canUndo: (state?.undo.length ?? 0) > 0,
        canRedo: (state?.redo.length ?? 0) > 0,
      };
    },
    checkState(world) {
      return world.query('placement').flatMap((id) => {
        const furnishing = world.get<Placement>(id, 'placement')!.furnishing;
        return catalogue.has(furnishing) ? [] : [`${id} is ${furnishing}, which this game no longer has`];
      });
    },
    describe(event) {
      if (event.type === 'building.placed') return `Placed ${catalogue.get(String(event.data['furnishing']))?.name} for ${event.data['cost']}`;
      if (event.type === 'building.undone') return 'Undone';
      if (event.type === 'command.outcome' && event.data['status'] === 'rejected' && ['PlaceObject', 'RotateObject', 'UndoPlacement', 'RedoPlacement'].includes(String(event.data['command']))) return String(event.data['message']);
      return null;
    },
  };
}
