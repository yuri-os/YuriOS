import type { GamePackage, SimContext, World } from '@yuri3d/core';
import { playGesture, type Interactable, type VerbHandler } from '@yuri3d/gameplay-interaction';
import { inventoryOf, type InventoryPackage } from '@yuri3d/gameplay-inventory';
import type { Transform } from '@yuri3d/gameplay-locomotion';
import { clockOf } from '@yuri3d/gameplay-time';
import { Type, type Static, type Vec3 } from '@yuri3d/schema';

export const CropDef = Type.Object({
  id: Type.String({ minLength: 1 }),
  name: Type.String(),
  seedItem: Type.String(),
  produceItem: Type.String(),
  /** Watered days until it can be harvested. A day without water adds nothing. */
  daysToGrow: Type.Integer({ minimum: 1 }),
  yield: Type.Integer({ minimum: 1 }),
  sproutModel: Type.String(),
  grownModel: Type.String(),
}, { additionalProperties: false });
export type CropDef = Static<typeof CropDef>;

export const Soil = Type.Object({
  crop: Type.Union([Type.String(), Type.Null()]),
  age: Type.Integer({ minimum: 0 }),
  watered: Type.Boolean(),
}, { additionalProperties: false });
export type Soil = Static<typeof Soil>;

const FARM_ENTITY = '_farm';
/** The last day this pack has grown crops for, so days are never counted twice. */
const FarmState = Type.Object({ day: Type.Integer({ minimum: 0 }) }, { additionalProperties: false });
type FarmState = Static<typeof FarmState>;

export const WATERING_TOOL = 'watering';

const CROP_OFFSET = 0.3;
const CROP_HEIGHT = 0.08;
const WET_HALF_EXTENTS: Vec3 = [0.6, 0.005, 0.6];
const WET_HEIGHT = 0.085;

export interface PlotView {
  id: string;
  position: Vec3;
  crop: string | null;
  grown: boolean;
  watered: boolean;
  /** The model to show on this plot, if anything is growing. */
  model: string | null;
}

export interface FarmingView {
  plots: PlotView[];
}

export function createFarmingPackage(cropDefs: readonly CropDef[], inventory: InventoryPackage): GamePackage & { verbs: Record<string, VerbHandler> } {
  const crops = new Map(cropDefs.map((crop) => [crop.id, crop]));
  const bySeed = new Map(cropDefs.map((crop) => [crop.seedItem, crop]));
  const isGrown = (soil: Soil) => soil.crop !== null && soil.age >= (crops.get(soil.crop)?.daysToGrow ?? Infinity);

  /** Offers only what makes sense now, which is also what the player sees. */
  const syncVerbs = (world: World, plot: string, soil: Soil) => {
    const interactable = world.get<Interactable>(plot, 'interactable');
    if (!interactable) return;
    const usable = soil.crop === null ? ['plant'] : isGrown(soil) ? ['harvest'] : soil.watered ? [] : ['water'];
    interactable.disabled = interactable.verbs.filter((verb) => !usable.includes(verb));
  };

  const soilOf = (ctx: SimContext, target: string) => ctx.world.get<Soil>(target, 'soil');
  const notSoil = (target: string) => ({ code: 'NOT_SOIL', message: `${target} is not soil` });

  return {
    id: 'gameplay.farming',
    version: '1.0.0',
    dependencies: { 'gameplay.interaction': '1.0.0', 'gameplay.inventory': '1.0.0', 'gameplay.time': '1.0.0' },
    components: { soil: Soil, farmState: FarmState },
    state: () => ({ [FARM_ENTITY]: { farmState: { day: 1 } satisfies FarmState } }),
    systems: [{
      id: 'farming.grow',
      phase: 'decision',
      run(ctx) {
        const clock = clockOf(ctx.world);
        const state = ctx.world.get<FarmState>(FARM_ENTITY, 'farmState');
        if (!clock || !state) return;
        // Verbs start out unset in scene data, so the first tick puts them right too.
        if (state.day === clock.day && ctx.tick > 1) return;
        const newDay = state.day !== clock.day;
        state.day = clock.day;
        for (const plot of ctx.world.query('soil')) {
          const soil = ctx.world.get<Soil>(plot, 'soil')!;
          if (newDay) {
            if (soil.crop !== null && soil.watered && !isGrown(soil)) {
              soil.age += 1;
              ctx.emit('farming.grew', { plot, crop: soil.crop, age: soil.age, grown: isGrown(soil) });
            }
            soil.watered = false;
          }
          syncVerbs(ctx.world, plot, soil);
        }
      },
    }],
    verbs: {
      plant(ctx, actor, target) {
        const soil = soilOf(ctx, target);
        if (!soil) return notSoil(target);
        const pockets = inventoryOf(ctx.world, actor);
        if (!pockets) return { code: 'NO_INVENTORY', message: `${actor} cannot carry anything` };
        const crop = pockets.selected ? bySeed.get(pockets.selected) : undefined;
        if (!crop) return { code: 'NO_SEED_SELECTED', message: 'Select some seeds first' };
        if (!inventory.remove(pockets, crop.seedItem, 1)) return { code: 'NO_SEED_SELECTED', message: 'Select some seeds first' };
        soil.crop = crop.id;
        soil.age = 0;
        soil.watered = false;
        syncVerbs(ctx.world, target, soil);
        playGesture(ctx, actor);
        ctx.emit('farming.planted', { actor, plot: target, crop: crop.id });
      },
      water(ctx, actor, target) {
        const soil = soilOf(ctx, target);
        if (!soil) return notSoil(target);
        const pockets = inventoryOf(ctx.world, actor);
        if (!pockets?.items.some(({ item }) => inventory.item(item)?.tool === WATERING_TOOL)) return { code: 'NO_TOOL', message: 'You need something to water with' };
        soil.watered = true;
        syncVerbs(ctx.world, target, soil);
        playGesture(ctx, actor);
        ctx.emit('farming.watered', { actor, plot: target, crop: soil.crop });
      },
      harvest(ctx, actor, target) {
        const soil = soilOf(ctx, target);
        if (!soil) return notSoil(target);
        const crop = soil.crop ? crops.get(soil.crop) : undefined;
        if (!crop) return { code: 'NOTHING_TO_HARVEST', message: 'Nothing is growing here' };
        const pockets = inventoryOf(ctx.world, actor);
        if (!pockets) return { code: 'NO_INVENTORY', message: `${actor} cannot carry anything` };
        if (!inventory.add(pockets, crop.produceItem, crop.yield)) return { code: 'INVENTORY_FULL', message: `No room for ${crop.name}` };
        soil.crop = null;
        soil.age = 0;
        soil.watered = false;
        syncVerbs(ctx.world, target, soil);
        playGesture(ctx, actor);
        ctx.emit('farming.harvested', { actor, plot: target, crop: crop.id, item: crop.produceItem, count: crop.yield });
      },
    },
    observe({ world }): FarmingView {
      return {
        plots: world.query('soil', 'transform').map((id) => {
          const soil = world.get<Soil>(id, 'soil')!;
          const crop = soil.crop ? crops.get(soil.crop) : undefined;
          const grown = isGrown(soil);
          return { id, position: world.get<Transform>(id, 'transform')!.position, crop: soil.crop, grown, watered: soil.watered, model: crop ? (grown ? crop.grownModel : crop.sproutModel) : null };
        }),
      };
    },
    visuals(world) {
      const plots = world.query('soil', 'transform').map((id) => ({ soil: world.get<Soil>(id, 'soil')!, position: world.get<Transform>(id, 'transform')!.position }));
      return {
        // Each plot grows four plants, as the starter crop models expect.
        models: plots.flatMap(({ soil, position }) => {
          const crop = soil.crop ? crops.get(soil.crop) : undefined;
          if (!crop) return [];
          const asset = isGrown(soil) ? crop.grownModel : crop.sproutModel;
          return [[-1, -1], [1, -1], [-1, 1], [1, 1]].map(([x, z]) => ({ asset, position: [position[0] + x! * CROP_OFFSET, CROP_HEIGHT, position[2] + z! * CROP_OFFSET] as Vec3 }));
        }),
        patches: plots.filter(({ soil }) => soil.watered).map(({ position }) => ({ center: [position[0], WET_HEIGHT, position[2]] as Vec3, halfExtents: WET_HALF_EXTENTS })),
      };
    },
    checkState(world) {
      return world.query('soil').flatMap((plot) => {
        const crop = world.get<Soil>(plot, 'soil')!.crop;
        return crop && !crops.has(crop) ? [`${plot} is growing ${crop}, which this game no longer has`] : [];
      });
    },
    describe(event) {
      const name = (crop: unknown) => crops.get(String(crop))?.name ?? String(crop);
      if (event.type === 'farming.planted') return `Planted ${name(event.data['crop'])}`;
      if (event.type === 'farming.watered') return `Watered the ${name(event.data['crop'])}`;
      if (event.type === 'farming.harvested') return `Harvested ${event.data['count']} ${name(event.data['crop'])}`;
      return null;
    },
  };
}
