import type { ActivityView } from '@yuri3d/gameplay-activities';
import type { BuildingView } from '@yuri3d/gameplay-building';
import type { HorrorView } from '@yuri3d/gameplay-horror';
import type { InventoryView } from '@yuri3d/gameplay-inventory';
import type { QuestView } from '@yuri3d/gameplay-quest';
import type { TimeView } from '@yuri3d/gameplay-time';
import type { SessionSnapshot } from '@yuri3d/schema';

const element = (id: string) => document.getElementById(id)!;

export interface GameUiOptions {
  command(body: { type: string; [key: string]: unknown }): void;
  actor(): string | null;
  notify(text: string): void;
  /** Gives the pointer back, because a shop needs clicking. */
  release(): void;
  /** While a handler is set, a click on the ground goes to it instead of ordering a walk. */
  pickWorld(handler: ((x: number, z: number) => void) | null): void;
}

/** The player's view of the game packs. It only reads the session and sends normal commands. */
export class GameUi {
  private readonly status = element('game-status');
  private readonly quests = element('quest-log');
  private readonly hotbar = element('hotbar');
  private readonly shop = element('shop-panel');
  private readonly verbMenu = element('verb-menu');
  private readonly horror = element('horror-panel');
  private readonly building = element('building-panel');
  private readonly activity = element('activity-panel');
  private placing: { furnishing: string; rotation: number } | null = null;
  private activityOn = false;
  private readonly options: GameUiOptions;
  private keys = { status: '', quests: '', hotbar: '', shop: '', horror: '', building: '' };
  private lastMessage = -1;
  private items: InventoryView['items'] = [];

  constructor(options: GameUiOptions) {
    this.options = options;
  }

  /** Forgets what was shown, for a world that was replaced or loaded. Old messages are not news. */
  reset(): void {
    this.keys = { status: '', quests: '', hotbar: '', shop: '', horror: '', building: '' };
    this.setPlacing(null);
    this.lastMessage = -1;
    this.firstUpdate = true;
    this.closeVerbMenu();
  }

  private firstUpdate = true;

  update(session: SessionSnapshot): void {
    const packs = session.packs ?? {};
    this.showMessages(session);
    this.renderStatus(packs['gameplay.time'] as TimeView | null | undefined, packs['gameplay.inventory'] as InventoryView | null | undefined, packs['gameplay.building'] !== undefined);
    this.renderQuests(packs['gameplay.quest'] as QuestView | undefined);
    const inventory = packs['gameplay.inventory'] as InventoryView | null | undefined;
    this.renderHotbar(inventory);
    this.renderShop(inventory);
    this.renderHorror(packs['gameplay.horror'] as HorrorView | undefined);
    this.renderBuilding(packs['gameplay.building'] as BuildingView | undefined);
    this.renderActivity(packs['gameplay.activities'] as ActivityView | undefined);
  }

  /** Stops the activity marker, if one is moving. */
  activityAct(): void {
    const actor = this.options.actor();
    if (this.activityOn && actor) this.options.command({ type: 'ActivityAct', actor });
  }

  private renderHorror(view: HorrorView | undefined): void {
    const key = JSON.stringify(view ? [view.health, view.dead, view.hasCheckpoint, view.healing] : null);
    if (key === this.keys.horror) return;
    this.keys.horror = key;
    this.horror.hidden = !view?.health;
    this.horror.replaceChildren();
    if (!view?.health) return;
    const actor = this.options.actor();
    const bar = document.createElement('meter');
    bar.id = 'health-bar';
    bar.max = view.health.max;
    bar.low = view.health.max * 0.34;
    bar.value = view.health.current;
    const label = document.createElement('div');
    label.textContent = `Health ${view.health.current} / ${view.health.max}`;
    this.horror.append(label, bar);
    for (const heal of view.healing) {
      const use = document.createElement('button');
      use.type = 'button';
      use.dataset['heal'] = heal.item;
      use.textContent = `Use ${heal.item} (${heal.count})`;
      use.disabled = view.dead || view.health.current === view.health.max;
      use.addEventListener('click', () => this.options.command({ type: 'UseItem', actor, item: heal.item }));
      this.horror.append(use);
    }
    if (view.dead) {
      this.options.release();
      const dead = document.createElement('strong');
      dead.textContent = 'You died';
      this.horror.append(dead);
    }
    if (view.dead && view.hasCheckpoint) {
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.id = 'restore-checkpoint';
      retry.textContent = 'Back to checkpoint';
      retry.addEventListener('click', () => this.options.command({ type: 'RestoreCheckpoint', actor }));
      this.horror.append(retry);
    }
  }

  private setPlacing(next: { furnishing: string; rotation: number } | null): void {
    this.placing = next;
    this.options.pickWorld(next ? (x, z) => {
      const actor = this.options.actor();
      if (actor && this.placing) this.options.command({ type: 'PlaceObject', actor, furnishing: this.placing.furnishing, x, z, rotation: this.placing.rotation });
    } : null);
  }

  private renderBuilding(view: BuildingView | undefined): void {
    const key = JSON.stringify(view ? [view, this.placing] : null);
    if (key === this.keys.building) return;
    this.keys.building = key;
    this.building.hidden = !view;
    this.building.replaceChildren();
    if (!view) return;
    const actor = this.options.actor();
    const add = (id: string, label: string, onClick: () => void, options: { pressed?: boolean; disabled?: boolean } = {}) => {
      const go = document.createElement('button');
      go.type = 'button';
      go.dataset['build'] = id;
      go.textContent = label;
      go.disabled = options.disabled ?? false;
      if (options.pressed !== undefined) go.setAttribute('aria-pressed', String(options.pressed));
      go.addEventListener('click', onClick);
      this.building.append(go);
    };
    const force = () => { this.keys.building = ''; };
    for (const item of view.catalogue) {
      const chosen = this.placing?.furnishing === item.id;
      add(item.id, `${item.name}: ${item.price} g`, () => {
        this.setPlacing(chosen ? null : { furnishing: item.id, rotation: this.placing?.rotation ?? 0 });
        force();
      }, { pressed: chosen });
    }
    add('turn', `Turn (${(this.placing?.rotation ?? 0) * 90}°)`, () => {
      if (this.placing) this.setPlacing({ ...this.placing, rotation: (this.placing.rotation + 1) % 4 });
      force();
    }, { disabled: !this.placing });
    const newest = view.placed.at(-1);
    add('turn-last', 'Turn last placed', () => { if (newest) this.options.command({ type: 'RotateObject', actor, id: newest.id }); }, { disabled: !newest });
    add('undo', 'Undo', () => this.options.command({ type: 'UndoPlacement', actor }), { disabled: !view.canUndo });
    add('redo', 'Redo', () => this.options.command({ type: 'RedoPlacement', actor }), { disabled: !view.canRedo });
  }

  private renderActivity(view: ActivityView | undefined): void {
    const current = view?.current ?? null;
    this.activityOn = current !== null;
    this.activity.hidden = !current;
    if (!current) return;
    // The marker moves every snapshot, so these are updated in place rather than rebuilt.
    if (!this.activity.firstChild) {
      const title = document.createElement('div');
      const track = document.createElement('div');
      track.className = 'track';
      track.append(document.createElement('i'), document.createElement('b'));
      const stop = document.createElement('button');
      stop.type = 'button';
      stop.id = 'activity-act';
      stop.textContent = 'Stop (Space)';
      stop.addEventListener('click', () => this.activityAct());
      this.activity.append(title, track, stop);
    }
    this.activity.firstElementChild!.textContent = `${current.name}: ${current.triesLeft} tries, ${Math.ceil(current.ticksLeft / 60)} s`;
    const window = this.activity.querySelector<HTMLElement>('.track i')!;
    window.style.left = `${current.windowFrom * 100}%`;
    window.style.width = `${(current.windowTo - current.windowFrom) * 100}%`;
    this.activity.querySelector<HTMLElement>('.track b')!.style.left = `${current.marker * 100}%`;
  }

  private showMessages(session: SessionSnapshot): void {
    const messages = session.messages ?? [];
    const latest = messages.at(-1);
    if (latest && latest.seq > this.lastMessage) {
      // Lines from before this view connected are history, not something that just happened.
      if (!this.firstUpdate) this.options.notify(latest.text);
      this.lastMessage = latest.seq;
    }
    this.firstUpdate = false;
  }

  /** Puts the numbered item in hand. Pressing the number of the item in hand empties it. */
  selectSlot(index: number): void {
    const stack = this.items[index];
    const actor = this.options.actor();
    if (stack && actor) this.options.command({ type: 'SelectItem', actor, item: stack.item });
  }

  openVerbMenu(x: number, y: number, verbs: readonly string[], choose: (verb: string) => void): void {
    this.verbMenu.replaceChildren(...verbs.map((verb) => {
      const option = document.createElement('button');
      option.type = 'button';
      option.setAttribute('role', 'menuitem');
      option.dataset['verb'] = verb;
      option.textContent = verb[0]!.toUpperCase() + verb.slice(1);
      option.addEventListener('click', () => {
        this.closeVerbMenu();
        choose(verb);
      });
      return option;
    }));
    this.verbMenu.hidden = false;
    // Kept on screen, whatever was clicked near an edge.
    this.verbMenu.style.left = `${Math.min(x, window.innerWidth - this.verbMenu.offsetWidth - 8)}px`;
    this.verbMenu.style.top = `${Math.min(y, window.innerHeight - this.verbMenu.offsetHeight - 8)}px`;
  }

  closeVerbMenu(): void {
    this.verbMenu.hidden = true;
  }

  /** Money shows only in a game where it can be earned or spent. A horror game's pockets have none. */
  private renderStatus(time: TimeView | null | undefined, inventory: InventoryView | null | undefined, building: boolean): void {
    const funds = inventory && (inventory.trades || building || inventory.money > 0) ? `${inventory.money} g` : '';
    const text = [time ? `Day ${time.day}  ${time.label}` : '', funds].filter(Boolean).join('  ·  ');
    if (text === this.keys.status) return;
    this.keys.status = text;
    this.status.hidden = !text;
    this.status.textContent = text;
  }

  private renderQuests(view: QuestView | undefined): void {
    const key = JSON.stringify(view ?? null);
    if (key === this.keys.quests) return;
    this.keys.quests = key;
    const quests = view?.quests ?? [];
    this.quests.hidden = quests.length === 0;
    this.quests.replaceChildren(...quests.map((quest) => {
      const block = document.createElement('div');
      const title = document.createElement('strong');
      title.textContent = quest.state === 'done' ? `${quest.name} (done)` : quest.name;
      const list = document.createElement('ul');
      for (const objective of quest.objectives) {
        const line = document.createElement('li');
        line.dataset['done'] = String(objective.have >= objective.need);
        line.textContent = `${objective.text}: ${objective.have}/${objective.need}`;
        list.append(line);
      }
      block.dataset['quest'] = quest.id;
      block.dataset['state'] = quest.state;
      block.append(title, list);
      return block;
    }));
  }

  private renderHotbar(inventory: InventoryView | null | undefined): void {
    this.items = inventory?.items ?? [];
    const key = JSON.stringify([this.items, inventory?.selected ?? null]);
    if (key === this.keys.hotbar) return;
    this.keys.hotbar = key;
    this.hotbar.hidden = !inventory;
    this.hotbar.replaceChildren(...this.items.map((stack, index) => {
      const slot = document.createElement('button');
      slot.type = 'button';
      slot.dataset['item'] = stack.item;
      slot.setAttribute('aria-pressed', String(stack.item === inventory?.selected));
      slot.textContent = `${index + 1}. ${stack.name}${stack.tool ? '' : ` × ${stack.count}`}`;
      slot.addEventListener('click', () => this.selectSlot(index));
      return slot;
    }));
  }

  private renderShop(inventory: InventoryView | null | undefined): void {
    const shop = inventory?.shop ?? null;
    const key = JSON.stringify(shop ? [shop, inventory!.items, inventory!.money] : null);
    if (key === this.keys.shop) return;
    const wasOpen = this.keys.shop !== '' && this.keys.shop !== 'null';
    this.keys.shop = key;
    this.shop.hidden = !shop;
    this.shop.replaceChildren();
    if (!shop || !inventory) return;
    if (!wasOpen) this.options.release();

    const actor = this.options.actor();
    const title = document.createElement('h2');
    title.textContent = `${shop.name}  ·  ${inventory.money} g`;
    this.shop.append(title);

    const line = (label: string, action: string, disabled: boolean, onClick: () => void, name: string) => {
      const row = document.createElement('div');
      row.className = 'line';
      const text = document.createElement('span');
      text.textContent = label;
      const go = document.createElement('button');
      go.type = 'button';
      go.textContent = action;
      go.disabled = disabled;
      go.dataset['trade'] = name;
      go.addEventListener('click', onClick);
      row.append(text, go);
      return row;
    };

    const heading = (text: string) => {
      const head = document.createElement('h3');
      head.textContent = text;
      return head;
    };

    this.shop.append(heading('Buy'));
    for (const entry of shop.sells) {
      this.shop.append(line(`${entry.name}: ${entry.price} g`, 'Buy', inventory.money < entry.price, () => this.options.command({ type: 'Buy', actor, shop: shop.entity, item: entry.item, count: 1 }), `buy-${entry.item}`));
    }
    const sellable = inventory.items.filter((stack) => stack.sellPrice !== null);
    if (sellable.length > 0) this.shop.append(heading('Sell'));
    for (const stack of sellable) {
      this.shop.append(line(`${stack.name} × ${stack.count}: ${stack.sellPrice} g each`, 'Sell', false, () => this.options.command({ type: 'Sell', actor, shop: shop.entity, item: stack.item, count: 1 }), `sell-${stack.item}`));
    }
    const close = document.createElement('button');
    close.type = 'button';
    close.id = 'shop-close';
    close.textContent = 'Close';
    close.style.marginTop = '8px';
    close.addEventListener('click', () => this.options.command({ type: 'CloseShop', actor }));
    this.shop.append(close);
  }
}
