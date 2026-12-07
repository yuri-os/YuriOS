import type { CommandOutcome, GamePackage, SimContext, World } from '@yuri3d/core';
import { CONTROL_ENTITY, type Control } from '@yuri3d/gameplay-control';
import { clearActionQueue, playGesture, refreshNavigation, propBlocks, type ActionQueue, type Interactable, type Prop, type VerbHandler } from '@yuri3d/gameplay-interaction';
import { inventoryOf, countOf, type InventoryPackage } from '@yuri3d/gameplay-inventory';
import { navigateTo, stopNavigation, type Capsule, type Locomotion, type Transform } from '@yuri3d/gameplay-locomotion';
import { Type, type Static, type StaticBox, type Vec3 } from '@yuri3d/schema';

export const HorrorConfig = Type.Object({
  /** What each weapon spends, and what one use of it does. It must be in hand to fire. */
  weapons: Type.Array(Type.Object({ item: Type.String(), ammo: Type.String(), damage: Type.Integer({ minimum: 1 }) }, { additionalProperties: false })),
  healing: Type.Array(Type.Object({ item: Type.String(), amount: Type.Integer({ minimum: 1 }) }, { additionalProperties: false })),
}, { additionalProperties: false });
export type HorrorConfig = Static<typeof HorrorConfig>;

export const Health = Type.Object({ current: Type.Integer({ minimum: 0 }), max: Type.Integer({ minimum: 1 }) }, { additionalProperties: false });
export type Health = Static<typeof Health>;

export const Enemy = Type.Object({
  /** How far it can see, in metres, with a clear line. */
  sight: Type.Number({ exclusiveMinimum: 0 }),
  attackRange: Type.Number({ exclusiveMinimum: 0 }),
  damage: Type.Integer({ minimum: 1 }),
  cooldownTicks: Type.Integer({ minimum: 1 }),
  /** Ticks without seeing its prey before it gives up. */
  patienceTicks: Type.Integer({ minimum: 1 }),
  state: Type.Union([Type.Literal('idle'), Type.Literal('chase'), Type.Literal('attack'), Type.Literal('dead')]),
  prey: Type.Union([Type.String(), Type.Null()]),
  nextAttack: Type.Integer({ minimum: 0 }),
  nextRoute: Type.Integer({ minimum: 0 }),
  lastSeen: Type.Integer({ minimum: 0 }),
}, { additionalProperties: false });
export type Enemy = Static<typeof Enemy>;

/** Something to pick up. `model` is what stands for it in the world. */
export const Pickup = Type.Object({ item: Type.String(), count: Type.Integer({ minimum: 1 }), model: Type.String() }, { additionalProperties: false });
export type Pickup = Static<typeof Pickup>;

export const Lock = Type.Object({ key: Type.String() }, { additionalProperties: false });
export type Lock = Static<typeof Lock>;

const CHECKPOINT_ENTITY = '_checkpoint';
/** The whole world as it was, apart from this entity. */
const Checkpoint = Type.Object({ entities: Type.Record(Type.String(), Type.Record(Type.String(), Type.Unknown())) }, { additionalProperties: false });
type Checkpoint = Static<typeof Checkpoint>;

/** How often a chasing enemy looks for a new route. */
const ROUTE_TICKS = 30;
const PICKUP_HEIGHT = 0.05;

const UseItem = Type.Object({ type: Type.Literal('UseItem'), actor: Type.String(), item: Type.String() }, { additionalProperties: false });
const RestoreCheckpoint = Type.Object({ type: Type.Literal('RestoreCheckpoint'), actor: Type.String() }, { additionalProperties: false });

export interface HorrorView {
  health: Health | null;
  dead: boolean;
  hasCheckpoint: boolean;
  /** What the player's items can do, so an interface need not know the rules. */
  healing: { item: string; count: number; amount: number }[];
  enemies: { id: string; state: Enemy['state']; health: number }[];
}

const reject = (code: string, message: string): CommandOutcome => ({ status: 'rejected', code, message });
const flatDistance = (a: Vec3, b: Vec3) => Math.hypot(a[0] - b[0], a[2] - b[2]);

/** Survival horror: health, scarce resources, keys and doors, enemies that hunt, and checkpoints. */
export function createHorrorPackage(config: HorrorConfig, inventory: InventoryPackage, sceneBoxes: readonly StaticBox[]): GamePackage & { verbs: Record<string, VerbHandler> } {
  const weapons = new Map(config.weapons.map((weapon) => [weapon.item, weapon]));
  const healing = new Map(config.healing.map((heal) => [heal.item, heal]));
  const nameOf = (item: string) => inventory.item(item)?.name ?? item;
  const alive = (world: World, id: string) => (world.get<Health>(id, 'health')?.current ?? 0) > 0;

  const hurt = (ctx: SimContext, target: string, amount: number, by: string) => {
    const health = ctx.world.get<Health>(target, 'health');
    if (!health || health.current === 0) return;
    health.current = Math.max(0, health.current - amount);
    ctx.emit('horror.damaged', { actor: target, by, amount, current: health.current });
    if (health.current > 0) return;
    const locomotion = ctx.world.get<Locomotion>(target, 'locomotion');
    if (locomotion) locomotion.disabled = true;
    clearActionQueue(ctx, target);
    const enemy = ctx.world.get<Enemy>(target, 'enemy');
    if (enemy) {
      enemy.state = 'dead';
      const interactable = ctx.world.get<Interactable>(target, 'interactable');
      if (interactable) interactable.disabled = [...interactable.verbs];
      ctx.emit('horror.enemy-killed', { actor: by, enemy: target });
    } else {
      ctx.emit('horror.died', { actor: target, by });
    }
  };

  /** Whether one actor can see another: in range, and nothing solid along the line between their eyes. */
  const sees = (ctx: SimContext, from: string, to: string, range: number) => {
    const here = ctx.world.get<Transform>(from, 'transform')!.position;
    const there = ctx.world.get<Transform>(to, 'transform')!.position;
    const distance = flatDistance(here, there);
    if (distance > range) return false;
    if (!ctx.physics || distance < 1e-3) return true;
    const eye = (ctx.world.get<Capsule>(from, 'capsule')?.height ?? 1.5) * 0.9;
    const hit = ctx.physics.raycast([here[0], here[1] + eye, here[2]], [(there[0] - here[0]) / distance, 0, (there[2] - here[2]) / distance], distance, from);
    return !hit || hit.id === to;
  };

  /** Records the whole world, for `RestoreCheckpoint` to put back. */
  const recordCheckpoint = (ctx: SimContext) => {
    const entities = ctx.world.serialize();
    delete entities[CHECKPOINT_ENTITY];
    if (!ctx.world.has(CHECKPOINT_ENTITY)) ctx.world.spawn(CHECKPOINT_ENTITY);
    ctx.world.set<Checkpoint>(CHECKPOINT_ENTITY, 'checkpoint', { entities });
  };

  const hunt = (ctx: SimContext) => {
    // The start of the scene is the first checkpoint, so dying before reaching one is not a dead end.
    if (!ctx.world.has(CHECKPOINT_ENTITY)) recordCheckpoint(ctx);
    for (const id of ctx.world.query('enemy', 'transform', 'locomotion')) {
      const enemy = ctx.world.get<Enemy>(id, 'enemy')!;
      if (enemy.state === 'dead') continue;
      const position = ctx.world.get<Transform>(id, 'transform')!.position;
      const prey = ctx.world.query('health', 'transform')
        .filter((other) => other !== id && !ctx.world.get(other, 'enemy') && alive(ctx.world, other))
        .sort((a, b) => flatDistance(position, ctx.world.get<Transform>(a, 'transform')!.position) - flatDistance(position, ctx.world.get<Transform>(b, 'transform')!.position))[0];

      if (!prey) {
        if (enemy.state !== 'idle') stopNavigation(ctx, id);
        enemy.state = 'idle';
        enemy.prey = null;
        continue;
      }
      const seen = sees(ctx, id, prey, enemy.sight);
      if (seen) enemy.lastSeen = ctx.tick;
      if (enemy.state === 'idle') {
        if (!seen) continue;
        enemy.state = 'chase';
        enemy.prey = prey;
        enemy.nextRoute = 0;
        ctx.emit('horror.spotted', { actor: prey, enemy: id });
      }
      if (ctx.tick - enemy.lastSeen > enemy.patienceTicks) {
        stopNavigation(ctx, id);
        enemy.state = 'idle';
        enemy.prey = null;
        ctx.emit('horror.lost', { actor: prey, enemy: id });
        continue;
      }
      const there = ctx.world.get<Transform>(prey, 'transform')!.position;
      const inReach = flatDistance(position, there) <= enemy.attackRange && seen;
      if (!inReach) {
        enemy.state = 'chase';
        if (ctx.tick >= enemy.nextRoute) {
          enemy.nextRoute = ctx.tick + ROUTE_TICKS;
          navigateTo(ctx, id, there[0], there[2]);
        }
        continue;
      }
      if (enemy.state !== 'attack') stopNavigation(ctx, id);
      enemy.state = 'attack';
      const transform = ctx.world.get<Transform>(id, 'transform')!;
      transform.yaw = Math.atan2(there[0] - position[0], there[2] - position[2]);
      if (ctx.tick >= enemy.nextAttack) {
        enemy.nextAttack = ctx.tick + enemy.cooldownTicks;
        playGesture(ctx, id);
        hurt(ctx, prey, enemy.damage, id);
      }
    }
  };

  /** Puts the world back as the checkpoint recorded it, with nobody part-way through anything. */
  const restore = (ctx: SimContext, saved: Checkpoint) => {
    const { world, physics } = ctx;
    for (const id of world.ids()) {
      if (id === CHECKPOINT_ENTITY) continue;
      // Bodies are rebuilt below from what was saved.
      if (world.get(id, 'capsule') || world.get(id, 'prop')) physics?.removeBody(id);
      world.despawn(id);
    }
    for (const [id, components] of Object.entries(saved.entities)) {
      world.spawn(id);
      for (const [name, data] of Object.entries(components)) world.set(id, name, structuredClone(data));
      const transform = components['transform'] as Transform | undefined;
      const capsule = components['capsule'] as Capsule | undefined;
      const prop = components['prop'] as Prop | undefined;
      if (transform && capsule) physics?.addCapsule(id, transform.position, capsule.radius, capsule.height);
      if (transform && prop && propBlocks(prop)) physics?.addStaticBox(id, transform.position, prop.halfExtents);
    }
    for (const id of world.query('actionQueue')) world.get<ActionQueue>(id, 'actionQueue')!.items.length = 0;
    for (const id of world.query('locomotion')) {
      const locomotion = world.get<Locomotion>(id, 'locomotion')!;
      Object.assign(locomotion, { input: [0, 0], facing: null, goal: null, path: [], actionId: null, finished: null, stuckTicks: 0, replans: 0, running: false });
    }
    const control = world.get<Control>(CONTROL_ENTITY, 'control');
    if (control) {
      control.keys = [];
      control.frameYaw = null;
    }
    refreshNavigation(ctx, sceneBoxes);
  };

  return {
    id: 'gameplay.horror',
    version: '1.0.0',
    dependencies: { 'gameplay.interaction': '1.0.0', 'gameplay.inventory': '1.0.0', 'gameplay.locomotion': '1.0.0', 'gameplay.control': '1.0.0' },
    components: { health: Health, enemy: Enemy, pickup: Pickup, lock: Lock, checkpoint: Checkpoint },
    systems: [{ id: 'horror.hunt', phase: 'decision', run: hunt }],
    verbs: {
      collect(ctx, actor, target) {
        const pickup = ctx.world.get<Pickup>(target, 'pickup');
        if (!pickup) return { code: 'NOT_A_PICKUP', message: `${target} cannot be picked up` };
        const pockets = inventoryOf(ctx.world, actor);
        if (!pockets) return { code: 'NO_INVENTORY', message: `${actor} cannot carry anything` };
        if (!inventory.add(pockets, pickup.item, pickup.count)) return { code: 'INVENTORY_FULL', message: `No room for ${nameOf(pickup.item)}` };
        playGesture(ctx, actor);
        ctx.emit('horror.collected', { actor, item: pickup.item, count: pickup.count });
        ctx.world.despawn(target);
      },
      unlock(ctx, actor, target) {
        const lock = ctx.world.get<Lock>(target, 'lock');
        const prop = ctx.world.get<Prop>(target, 'prop');
        if (!lock || !prop) return { code: 'NOT_LOCKED', message: `${target} has no lock` };
        const pockets = inventoryOf(ctx.world, actor);
        if (!pockets || countOf(pockets, lock.key) === 0) return { code: 'LOCKED', message: `It is locked. It needs the ${nameOf(lock.key)}` };
        inventory.remove(pockets, lock.key, 1);
        prop.opened = true;
        ctx.physics?.removeBody(target);
        const interactable = ctx.world.get<Interactable>(target, 'interactable');
        if (interactable) interactable.disabled = [...interactable.verbs];
        refreshNavigation(ctx, sceneBoxes);
        playGesture(ctx, actor);
        ctx.emit('horror.unlocked', { actor, door: target, key: lock.key });
      },
      shoot(ctx, actor, target) {
        if (!ctx.world.get(target, 'enemy')) return { code: 'NOT_AN_ENEMY', message: `${target} is not a threat` };
        const pockets = inventoryOf(ctx.world, actor);
        const weapon = pockets?.selected ? weapons.get(pockets.selected) : undefined;
        if (!pockets || !weapon) return { code: 'NO_WEAPON', message: 'Take a weapon in hand first' };
        if (!inventory.remove(pockets, weapon.ammo, 1)) return { code: 'NO_AMMO', message: `Out of ${nameOf(weapon.ammo)}` };
        playGesture(ctx, actor);
        ctx.emit('horror.fired', { actor, target, weapon: weapon.item, ammoLeft: countOf(pockets, weapon.ammo) });
        hurt(ctx, target, weapon.damage, actor);
      },
      rest(ctx, actor, target) {
        recordCheckpoint(ctx);
        ctx.emit('horror.checkpoint', { actor, at: target });
      },
    },
    commands: [
      {
        type: 'UseItem',
        schema: UseItem,
        handle(command: Static<typeof UseItem>, ctx) {
          const health = ctx.world.get<Health>(command.actor, 'health');
          const pockets = inventoryOf(ctx.world, command.actor);
          if (!health || !pockets) return reject('UNKNOWN_ACTOR', `${command.actor} cannot use items`);
          if (health.current === 0) return reject('INCAPACITATED', `${command.actor} cannot do that now`);
          const heal = healing.get(command.item);
          if (!heal) return reject('NOT_USABLE', `${nameOf(command.item)} cannot be used like that`);
          if (health.current === health.max) return reject('FULL_HEALTH', 'You are not hurt');
          if (!inventory.remove(pockets, command.item, 1)) return reject('NOT_CARRIED', `You have no ${nameOf(command.item)}`);
          health.current = Math.min(health.max, health.current + heal.amount);
          ctx.emit('horror.healed', { actor: command.actor, item: command.item, current: health.current });
          return { status: 'accepted' };
        },
      },
      {
        type: 'RestoreCheckpoint',
        schema: RestoreCheckpoint,
        handle(_command: Static<typeof RestoreCheckpoint>, ctx) {
          const saved = ctx.world.get<Checkpoint>(CHECKPOINT_ENTITY, 'checkpoint');
          if (!saved) return reject('NO_CHECKPOINT', 'There is no checkpoint yet');
          restore(ctx, saved);
          ctx.emit('horror.restored', {});
          return { status: 'accepted' };
        },
      },
    ],
    observe({ world }, actor): HorrorView {
      const health = actor ? world.get<Health>(actor, 'health') ?? null : null;
      const pockets = actor ? inventoryOf(world, actor) : undefined;
      return {
        health,
        dead: health?.current === 0,
        hasCheckpoint: world.has(CHECKPOINT_ENTITY),
        healing: (pockets?.items ?? []).flatMap(({ item, count }) => {
          const heal = healing.get(item);
          return heal ? [{ item, count, amount: heal.amount }] : [];
        }),
        enemies: world.query('enemy').map((id) => ({ id, state: world.get<Enemy>(id, 'enemy')!.state, health: world.get<Health>(id, 'health')?.current ?? 0 })),
      };
    },
    visuals(world) {
      return {
        models: world.query('pickup', 'transform').map((id) => {
          const [x, , z] = world.get<Transform>(id, 'transform')!.position;
          return { asset: world.get<Pickup>(id, 'pickup')!.model, position: [x, PICKUP_HEIGHT, z] as Vec3 };
        }),
      };
    },
    describe(event) {
      switch (event.type) {
        case 'horror.collected': return `Picked up ${nameOf(String(event.data['item']))}`;
        case 'horror.unlocked': return 'The door unlocks';
        case 'horror.spotted': return 'Something has noticed you';
        case 'horror.enemy-killed': return 'It stops moving';
        case 'horror.died': return 'You died';
        case 'horror.checkpoint': return 'Progress recorded';
        case 'horror.restored': return 'Back at the last checkpoint';
        case 'horror.healed': return `Used ${nameOf(String(event.data['item']))}`;
        case 'command.outcome':
          return event.data['status'] === 'rejected' && ['UseItem', 'RestoreCheckpoint'].includes(String(event.data['command'])) ? String(event.data['message']) : null;
        default: return null;
      }
    },
  };
}
