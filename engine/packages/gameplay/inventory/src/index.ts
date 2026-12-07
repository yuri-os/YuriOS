import type { CommandOutcome, GamePackage, SimContext, World } from '@yuri3d/core';
import { checkInteraction, type VerbHandler } from '@yuri3d/gameplay-interaction';
import { Type, type Static } from '@yuri3d/schema';

export const ItemDef = Type.Object({
  id: Type.String({ minLength: 1 }),
  name: Type.String(),
  /** What a shop pays for one. Without it, shops will not take this item. */
  sellPrice: Type.Optional(Type.Integer({ minimum: 0 })),
  maxStack: Type.Optional(Type.Integer({ minimum: 1 })),
  /** What this does as a tool, such as `watering`. Tools are not used up. */
  tool: Type.Optional(Type.String()),
  /** Whether it can be given away. Defaults to true, except for tools. */
  giftable: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
export type ItemDef = Static<typeof ItemDef>;

export const ShopDef = Type.Object({
  id: Type.String({ minLength: 1 }),
  name: Type.String(),
  sells: Type.Array(Type.Object({ item: Type.String(), price: Type.Integer({ minimum: 0 }) }, { additionalProperties: false })),
}, { additionalProperties: false });
export type ShopDef = Static<typeof ShopDef>;

export const Inventory = Type.Object({
  money: Type.Integer({ minimum: 0 }),
  /** How many different stacks this can hold. */
  capacity: Type.Integer({ minimum: 1 }),
  items: Type.Array(Type.Object({ item: Type.String(), count: Type.Integer({ minimum: 1 }) }, { additionalProperties: false })),
  /** The item in hand, which planting and gifting use. */
  selected: Type.Union([Type.String(), Type.Null()]),
}, { additionalProperties: false });
export type Inventory = Static<typeof Inventory>;

const ShopRef = Type.Object({ id: Type.String() }, { additionalProperties: false });

/** Which shop entity an actor has open. Only the view cares: buying depends on reach, not on this. */
const Shopping = Type.Union([Type.String(), Type.Null()]);

const DEFAULT_MAX_STACK = 99;
const MAX_TRADE = 999;

const Count = Type.Integer({ minimum: 1, maximum: MAX_TRADE });
const SelectItem = Type.Object({ type: Type.Literal('SelectItem'), actor: Type.String(), item: Type.Union([Type.String(), Type.Null()]) }, { additionalProperties: false });
const Buy = Type.Object({ type: Type.Literal('Buy'), actor: Type.String(), shop: Type.String(), item: Type.String(), count: Count }, { additionalProperties: false });
const Sell = Type.Object({ type: Type.Literal('Sell'), actor: Type.String(), shop: Type.String(), item: Type.String(), count: Count }, { additionalProperties: false });
const CloseShop = Type.Object({ type: Type.Literal('CloseShop'), actor: Type.String() }, { additionalProperties: false });

export const inventoryOf = (world: World, actor: string) => world.get<Inventory>(actor, 'inventory');

export const countOf = (inventory: Inventory, item: string) => inventory.items.find((stack) => stack.item === item)?.count ?? 0;

const reject = (code: string, message: string): CommandOutcome => ({ status: 'rejected', code, message });

export interface InventoryView {
  money: number;
  /** Whether this game has any shops, so whether money means anything in it. */
  trades: boolean;
  capacity: number;
  selected: string | null;
  items: { item: string; name: string; count: number; sellPrice: number | null; tool: string | null }[];
  shop: { entity: string; name: string; sells: { item: string; name: string; price: number }[] } | null;
}

export type InventoryPackage = GamePackage & {
  verbs: Record<string, VerbHandler>;
  item(id: string): ItemDef | undefined;
  /** Adds all of them or none. */
  add(inventory: Inventory, item: string, count: number): boolean;
  /** Removes all of them or none. */
  remove(inventory: Inventory, item: string, count: number): boolean;
};

export function createInventoryPackage(itemDefs: readonly ItemDef[], shopDefs: readonly ShopDef[]): InventoryPackage {
  const items = new Map(itemDefs.map((item) => [item.id, item]));
  const shops = new Map(shopDefs.map((shop) => [shop.id, shop]));
  const nameOf = (item: string) => items.get(item)?.name ?? item;

  const roomFor = (inventory: Inventory, item: string, count: number) => {
    const limit = items.get(item)?.maxStack ?? DEFAULT_MAX_STACK;
    const stack = inventory.items.find((entry) => entry.item === item);
    if (stack) return stack.count + count <= limit;
    return inventory.items.length < inventory.capacity && count <= limit;
  };

  const add = (inventory: Inventory, item: string, count: number) => {
    if (!items.has(item) || !roomFor(inventory, item, count)) return false;
    const stack = inventory.items.find((entry) => entry.item === item);
    if (stack) stack.count += count;
    else inventory.items.push({ item, count });
    return true;
  };

  const remove = (inventory: Inventory, item: string, count: number) => {
    const index = inventory.items.findIndex((entry) => entry.item === item);
    const stack = inventory.items[index];
    if (!stack || stack.count < count) return false;
    stack.count -= count;
    if (stack.count === 0) {
      inventory.items.splice(index, 1);
      if (inventory.selected === item) inventory.selected = null;
    }
    return true;
  };

  /** What a trade needs, whichever way it goes: an actor with pockets, in reach of a real shop. */
  const tradeWith = (ctx: SimContext, actor: string, shopEntity: string) => {
    const inventory = inventoryOf(ctx.world, actor);
    if (!inventory) return reject('NO_INVENTORY', `${actor} cannot carry anything`);
    const ref = ctx.world.get<{ id: string }>(shopEntity, 'shop');
    const shop = ref && shops.get(ref.id);
    if (!shop) return reject('NOT_A_SHOP', `${shopEntity} is not a shop`);
    const check = checkInteraction(ctx, actor, shopEntity, 'shop');
    if (!check.ok) return reject(check.code, check.message);
    return { inventory, shop };
  };

  return {
    id: 'gameplay.inventory',
    version: '1.0.0',
    dependencies: { 'gameplay.interaction': '1.0.0' },
    item: (id) => items.get(id),
    add,
    remove,
    components: { inventory: Inventory, shop: ShopRef, shopping: Shopping },
    systems: [{
      id: 'inventory.leave-shop',
      phase: 'interaction',
      run(ctx) {
        for (const actor of ctx.world.query('shopping', 'transform')) {
          const entity = ctx.world.get<string | null>(actor, 'shopping');
          if (entity && !checkInteraction(ctx, actor, entity, 'shop').ok) ctx.world.set(actor, 'shopping', null);
        }
      },
    }],
    verbs: {
      shop(ctx, actor, target) {
        if (!inventoryOf(ctx.world, actor)) return { code: 'NO_INVENTORY', message: `${actor} cannot carry anything` };
        if (!ctx.world.get(target, 'shop')) return { code: 'NOT_A_SHOP', message: `${target} is not a shop` };
        ctx.world.set(actor, 'shopping', target);
      },
    },
    commands: [
      {
        type: 'SelectItem',
        schema: SelectItem,
        handle(command: Static<typeof SelectItem>, ctx) {
          const inventory = inventoryOf(ctx.world, command.actor);
          if (!inventory) return reject('NO_INVENTORY', `${command.actor} cannot carry anything`);
          if (command.item !== null && countOf(inventory, command.item) === 0) return reject('NOT_CARRIED', `${command.actor} has no ${nameOf(command.item)}`);
          inventory.selected = command.item;
          return { status: 'accepted' };
        },
      },
      {
        type: 'Buy',
        schema: Buy,
        handle(command: Static<typeof Buy>, ctx) {
          const trade = tradeWith(ctx, command.actor, command.shop);
          if ('status' in trade) return trade;
          const listing = trade.shop.sells.find((entry) => entry.item === command.item);
          if (!listing) return reject('NOT_SOLD_HERE', `${trade.shop.name} does not sell ${nameOf(command.item)}`);
          const cost = listing.price * command.count;
          if (trade.inventory.money < cost) return reject('NOT_ENOUGH_MONEY', `${command.count} ${nameOf(command.item)} costs ${cost}, and you have ${trade.inventory.money}`);
          if (!add(trade.inventory, command.item, command.count)) return reject('INVENTORY_FULL', `No room for ${command.count} ${nameOf(command.item)}`);
          trade.inventory.money -= cost;
          ctx.emit('shop.bought', { actor: command.actor, shop: command.shop, item: command.item, count: command.count, cost });
          return { status: 'accepted' };
        },
      },
      {
        type: 'Sell',
        schema: Sell,
        handle(command: Static<typeof Sell>, ctx) {
          const trade = tradeWith(ctx, command.actor, command.shop);
          if ('status' in trade) return trade;
          const price = items.get(command.item)?.sellPrice;
          if (price === undefined) return reject('NOT_SELLABLE', `${trade.shop.name} will not take ${nameOf(command.item)}`);
          if (!remove(trade.inventory, command.item, command.count)) return reject('NOT_CARRIED', `You do not have ${command.count} ${nameOf(command.item)}`);
          const paid = price * command.count;
          trade.inventory.money += paid;
          ctx.emit('shop.sold', { actor: command.actor, shop: command.shop, item: command.item, count: command.count, paid });
          return { status: 'accepted' };
        },
      },
      {
        type: 'CloseShop',
        schema: CloseShop,
        handle(command: Static<typeof CloseShop>, ctx) {
          if (ctx.world.get(command.actor, 'shopping')) ctx.world.set(command.actor, 'shopping', null);
          return { status: 'accepted' };
        },
      },
    ],
    observe({ world }, actor): InventoryView | null {
      const inventory = actor ? inventoryOf(world, actor) : undefined;
      if (!actor || !inventory) return null;
      const entity = world.get<string | null>(actor, 'shopping') ?? null;
      const ref = entity ? world.get<{ id: string }>(entity, 'shop') : undefined;
      const shop = ref ? shops.get(ref.id) : undefined;
      return {
        money: inventory.money,
        trades: shops.size > 0,
        capacity: inventory.capacity,
        selected: inventory.selected,
        items: inventory.items.map(({ item, count }) => ({ item, name: nameOf(item), count, sellPrice: items.get(item)?.sellPrice ?? null, tool: items.get(item)?.tool ?? null })),
        shop: entity && shop ? { entity, name: shop.name, sells: shop.sells.map((entry) => ({ item: entry.item, name: nameOf(entry.item), price: entry.price })) } : null,
      };
    },
    checkState(world) {
      const problems: string[] = [];
      for (const actor of world.query('inventory')) {
        for (const { item } of inventoryOf(world, actor)!.items) {
          if (!items.has(item)) problems.push(`${actor} carries ${item}, which this game no longer has`);
        }
      }
      return problems;
    },
    describe(event) {
      if (event.type === 'shop.bought') return `Bought ${event.data['count']} ${nameOf(String(event.data['item']))} for ${event.data['cost']}`;
      if (event.type === 'shop.sold') return `Sold ${event.data['count']} ${nameOf(String(event.data['item']))} for ${event.data['paid']}`;
      if (event.type === 'command.outcome' && event.data['status'] === 'rejected' && ['Buy', 'Sell'].includes(String(event.data['command']))) return String(event.data['message']);
      return null;
    },
  };
}
