import { VrmLibrary, outfitOptions, type VrmBody } from '@yuri3d/adapter-character-vrm';
import { ThreeStage } from '@yuri3d/adapter-three';
import { modelMaterials, outfitEdit, partGroups, type ArtProfile, type AssetEntry, type EditCall, type EditOutcome, type EditResult, type Outfit, type PartGroup, type Vec3, type ViewToHost, type Welcome } from '@yuri3d/schema';
import { historyTitle } from './world-editor-model.ts';

/**
 * The character editor: pick a character of the scene, take parts of its outfit off, and put on
 * parts of other characters' models. Each change is an edit of the scene file, with undo, and the
 * running world shows it as soon as it is saved.
 */

export interface CharacterEditorHost {
  send(message: ViewToHost): void;
  welcome(): Welcome | null;
  profile(): ArtProfile;
  /** Frees the pointer, because a page needs one. */
  release(): void;
}

const GROUND = { id: 'character-ground', center: [0, -0.5, 0] as Vec3, halfExtents: [20, 0.5, 20] as Vec3, color: '#7d8c78' };

const el = <K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, attributes: Record<string, string> = {}): HTMLElementTagNameMap[K] => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
};

const button = (label: string, run: () => void, attributes: Record<string, string> = {}) => {
  const node = el('button', label, { type: 'button', ...attributes });
  node.addEventListener('click', run);
  return node;
};

/** `vrm.avatar-sample-d` reads as `avatar sample d`. */
const nameOf = (asset: string) => asset.replace(/^vrm\./, '').replace(/[-_]+/g, ' ');

export class CharacterEditor {
  private readonly root = document.getElementById('character-editor')!;
  private readonly host: CharacterEditorHost;
  private readonly groups = new Map<string, Promise<PartGroup[]>>();
  private readonly replies = new Map<string, (result: EditResult) => void>();
  private counter = 0;
  private actor: string | null = null;
  private source: string | null = null;
  private stage: ThreeStage | null = null;
  /** One while the page is open, so each model is fetched once and its textures are shared. */
  private library: VrmLibrary | null = null;
  private body: VrmBody | null = null;
  /** The actor and outfit on show, or loading. */
  private shownKey = '';
  private loading = 0;
  private frame = 0;
  private orbit = 0.4;
  private tilt = 0.15;
  private distance = 3.2;
  private height = 0.9;
  private readonly canvas = el('canvas', undefined, { 'aria-label': 'The chosen character' });
  private readonly actors = el('select', undefined, { id: 'character-actor', 'aria-label': 'Character' });
  private readonly sources = el('select', undefined, { id: 'character-source', 'aria-label': 'Borrow from' });
  private readonly wearing = el('ul', undefined, { id: 'character-parts' });
  private readonly borrow = el('ul', undefined, { id: 'character-borrow' });
  private readonly status = el('p', '', { id: 'character-status', role: 'status' });
  private readonly diff = el('pre', '', { id: 'character-diff' });
  private readonly undoButton: HTMLButtonElement;
  private readonly redoButton: HTMLButtonElement;

  constructor(host: CharacterEditorHost) {
    this.host = host;
    this.undoButton = button('Undo', () => this.edit({ action: 'undo' }, 'Undone.'), { id: 'character-undo' });
    this.redoButton = button('Redo', () => this.edit({ action: 'redo' }, 'Redone.'), { id: 'character-redo' });
    this.actors.addEventListener('change', () => {
      this.actor = this.actors.value;
      this.render();
    });
    this.sources.addEventListener('change', () => {
      this.source = this.sources.value;
      void this.renderBorrow();
    });
    let dragging = false;
    this.canvas.addEventListener('pointerdown', () => { dragging = true; });
    window.addEventListener('pointerup', () => { dragging = false; });
    this.canvas.addEventListener('pointermove', (event) => {
      if (!dragging) return;
      this.orbit -= event.movementX * 0.01;
      this.tilt = Math.min(1.2, Math.max(-0.3, this.tilt + event.movementY * 0.01));
    });
    this.canvas.addEventListener('wheel', (event) => {
      event.preventDefault();
      this.distance = Math.min(8, Math.max(0.6, this.distance * (event.deltaY > 0 ? 1.1 : 0.9)));
    }, { passive: false });

    const header = el('div', undefined, { class: 'row' });
    header.append(el('h2', 'Characters'), this.undoButton, this.redoButton, button('Close (F4)', () => this.toggle(), { id: 'character-close' }));
    const reset = button('Wear it as it comes', () => this.change({}, 'Back to the model as it comes.'), { id: 'character-reset' });
    const diffBox = el('details');
    diffBox.append(el('summary', 'Last change'), this.diff);
    const side = el('aside');
    side.append(header, this.actors, this.status, el('h3', 'Wearing'), this.wearing, reset, el('h3', 'Borrow from another character'), this.sources, this.borrow, diffBox);
    this.root.append(this.canvas, side);
  }

  get open(): boolean {
    return !this.root.hidden;
  }

  toggle(): void {
    this.root.hidden = this.open;
    document.getElementById('characters')?.setAttribute('aria-pressed', String(this.open));
    if (this.open) {
      this.host.release();
      this.startStage();
      this.edit({ action: 'history' }, null);
      this.render();
    } else {
      this.stopStage();
    }
  }

  /** The world was replaced, as it is after every saved change, so show it as it is now. */
  worldChanged(): void {
    if (this.open) this.render();
  }

  receiveEdit(result: EditResult): void {
    this.replies.get(result.id)?.(result);
    this.replies.delete(result.id);
  }

  /** Undo, redo and closing from the keyboard, while the page is open. True if it used the key. */
  key(event: KeyboardEvent): boolean {
    if (event.code === 'Escape' || event.code === 'F4') {
      this.toggle();
      return true;
    }
    if (!(event.ctrlKey || event.metaKey) || event.code !== 'KeyZ') return false;
    if (event.shiftKey) this.edit({ action: 'redo' }, 'Redone.');
    else this.edit({ action: 'undo' }, 'Undone.');
    return true;
  }

  // --- What the scene has.

  private characters(): { id: string; asset: string }[] {
    return (this.host.welcome()?.snapshot.actors ?? []).flatMap((actor) => (actor.avatar ? [{ id: actor.id, asset: actor.avatar }] : []));
  }

  private outfit(): Outfit {
    return (this.actor && this.host.welcome()?.scene.outfits?.[this.actor]) || {};
  }

  private assetOf(id: string): AssetEntry | undefined {
    return this.host.welcome()?.assets.find((entry) => entry.id === id);
  }

  private urlOf(id: string): string | undefined {
    const welcome = this.host.welcome();
    const entry = this.assetOf(id);
    return welcome && entry ? `${welcome.assetBase}${entry.uri}?v=${entry.sha256.slice(0, 12)}` : undefined;
  }

  /** A model's parts, read from its file once. */
  private partsOf(asset: string): Promise<PartGroup[]> {
    // By content, so a model replaced on disk is read again.
    const key = `${asset}@${this.assetOf(asset)?.sha256 ?? ''}`;
    let pending = this.groups.get(key);
    if (!pending) {
      const url = this.urlOf(asset);
      pending = url
        ? fetch(url).then(async (response) => {
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          return partGroups(modelMaterials(new Uint8Array(await response.arrayBuffer())));
        })
        : Promise.reject(new Error(`no model ${asset}`));
      pending.catch(() => this.groups.delete(key));
      this.groups.set(key, pending);
    }
    return pending;
  }

  // --- The page.

  private render(): void {
    const characters = this.characters();
    if (!characters.some((character) => character.id === this.actor)) this.actor = characters[0]?.id ?? null;
    this.actors.replaceChildren(...characters.map((character) => new Option(`${character.id} (${nameOf(character.asset)})`, character.id, false, character.id === this.actor)));
    const asset = characters.find((character) => character.id === this.actor)?.asset;
    const others = (this.host.welcome()?.assets ?? []).filter((entry) => entry.kind === 'vrm' && entry.id !== asset);
    if (!others.some((entry) => entry.id === this.source)) this.source = others[0]?.id ?? null;
    this.sources.replaceChildren(...others.map((entry) => new Option(nameOf(entry.id), entry.id, false, entry.id === this.source)));
    if (!asset || !this.actor) {
      this.wearing.replaceChildren(el('li', 'This scene has no characters.'));
      this.borrow.replaceChildren();
      return;
    }
    void this.renderWearing(this.actor, asset);
    void this.renderBorrow();
    void this.showBody(this.actor, asset);
  }

  private async renderWearing(actor: string, asset: string): Promise<void> {
    const outfit = this.outfit();
    const hidden = new Set(outfit.hide ?? []);
    let own: PartGroup[];
    try {
      own = await this.partsOf(asset);
    } catch (error) {
      this.say(`Could not read ${nameOf(asset)}: ${String(error)}`);
      return;
    }
    if (actor !== this.actor) return;
    const items: HTMLLIElement[] = [];
    for (const group of own) {
      const item = el('li');
      const label = el('label');
      const box = el('input', undefined, { type: 'checkbox', 'data-part': group.id });
      box.checked = group.parts.some((part) => !hidden.has(part));
      if (group.kind === 'body') {
        box.disabled = true;
        label.title = 'The body cannot be taken off';
      }
      box.addEventListener('change', () => {
        const hide = box.checked ? (outfit.hide ?? []).filter((part) => !group.parts.includes(part)) : [...(outfit.hide ?? []), ...group.parts];
        this.change({ ...outfit, hide }, box.checked ? `Put ${group.label.toLowerCase()} back on.` : `Took ${group.label.toLowerCase()} off.`);
      });
      label.append(box, ` ${group.label}`);
      item.append(label);
      items.push(item);
    }
    // Parts borrowed from other models, a line for each garment.
    const borrowed = new Map<string, { asset: string; group: PartGroup }>();
    for (const worn of outfit.wear ?? []) {
      const groups = await this.partsOf(worn.asset).catch(() => [] as PartGroup[]);
      const group = groups.find((candidate) => candidate.parts.includes(worn.part)) ?? { id: worn.part, label: worn.part, kind: 'clothing' as const, parts: [worn.part] };
      borrowed.set(`${worn.asset}/${group.id}`, { asset: worn.asset, group });
    }
    if (actor !== this.actor) return;
    for (const [key, { asset: from, group }] of borrowed) {
      const item = el('li', `${group.label}, from ${nameOf(from)} `, { 'data-worn': key });
      item.append(button('Take off', () => {
        const wear = (outfit.wear ?? []).filter((worn) => !(worn.asset === from && group.parts.includes(worn.part)));
        this.change({ ...outfit, wear }, `Took the borrowed ${group.label.toLowerCase()} off.`);
      }, { 'data-take-off': key }));
      items.push(item);
    }
    this.wearing.replaceChildren(...items);
  }

  private async renderBorrow(): Promise<void> {
    const source = this.source;
    if (!source || !this.actor) {
      this.borrow.replaceChildren(el('li', 'There are no other character models in this project.'));
      return;
    }
    let groups: PartGroup[];
    try {
      groups = (await this.partsOf(source)).filter((group) => group.kind !== 'body');
    } catch (error) {
      this.borrow.replaceChildren(el('li', `Could not read ${nameOf(source)}: ${String(error)}`));
      return;
    }
    if (source !== this.source) return;
    const outfit = this.outfit();
    this.borrow.replaceChildren(...groups.map((group) => {
      const item = el('li');
      const worn = group.parts.every((part) => (outfit.wear ?? []).some((entry) => entry.asset === source && entry.part === part));
      const put = button(worn ? `${group.label} (wearing)` : `Put on ${group.label.toLowerCase()}`, () => {
        const wear = [...(outfit.wear ?? []), ...group.parts.map((part) => ({ asset: source, part }))];
        this.change({ ...outfit, wear }, `Put on ${nameOf(source)}'s ${group.label.toLowerCase()}.`);
      }, { 'data-borrow': `${source}/${group.id}` });
      put.disabled = worn;
      item.append(put);
      return item;
    }));
  }

  // --- Changes.

  private change(outfit: Outfit, success: string): void {
    const actor = this.actor;
    const asset = this.characters().find((character) => character.id === actor)?.asset;
    if (!actor || !asset) return;
    this.edit({ action: 'apply', edits: [outfitEdit(actor, asset, outfit)], label: `outfit ${actor}` }, success);
  }

  private edit(call: EditCall, success: string | null): void {
    const id = `outfit-${++this.counter}`;
    if (success) this.say('Saving…');
    this.replies.set(id, (result) => {
      if (!result.ok) {
        this.say(`Not changed. ${result.code}: ${result.message}`);
        return;
      }
      this.showHistory(result.outcome);
      if (!success) return;
      const changes = result.outcome.changes ?? [];
      this.say(changes.length ? `${success} Saved to ${changes.map((change) => change.path).join(', ')}.` : 'That changes nothing.');
      this.diff.textContent = changes.map((change) => change.diff).join('\n');
    });
    this.host.send({ type: 'edit.request', id, call });
  }

  private showHistory({ history }: EditOutcome): void {
    this.undoButton.disabled = history.undo.length === 0;
    this.redoButton.disabled = history.redo.length === 0;
    this.undoButton.title = historyTitle('Undo', history.undo[0]);
    this.redoButton.title = historyTitle('Redo', history.redo[0]);
  }

  private say(text: string): void {
    this.status.textContent = text;
  }

  // --- The character on show.

  private async showBody(actor: string, asset: string): Promise<void> {
    const stage = this.stage;
    const entry = this.assetOf(asset);
    const url = this.urlOf(asset);
    if (!stage || !entry || !url) return;
    const key = `${actor}:${JSON.stringify(this.outfit())}`;
    // Every saved change replaces the world, most of them without changing who is on show.
    if (key === this.shownKey) return;
    this.shownKey = key;
    const loading = ++this.loading;
    const idle = this.assetOf('clip.idle');
    const notes: string[] = [];
    const library = this.library ??= new VrmLibrary();
    try {
      const body = await library.load({
        url,
        actorId: `character-${actor}`,
        footOffset: entry.character?.footOffset,
        ...(idle ? { idleClipUrl: this.urlOf(idle.id)! } : {}),
        art: this.host.profile().characters,
        ...outfitOptions(this.outfit(), (id) => this.urlOf(id), (line) => notes.push(line)),
      });
      // The one on show stays until this one can be drawn without a pause.
      if (loading === this.loading && this.stage === stage) await stage.prepare(body.root);
      if (loading !== this.loading || this.stage !== stage) {
        body.dispose();
        return;
      }
      this.body?.dispose();
      this.body = body;
      stage.scene.add(body.root);
      this.height = (entry.character?.height ?? 1.5) * 0.55;
      notes.push(...body.capabilities.diagnostics.filter((line) => line.startsWith('outfit:')));
      this.canvas.dataset['shown'] = key;
      if (notes.length) this.say(notes.join(' '));
    } catch (error) {
      if (loading === this.loading) {
        this.shownKey = '';
        this.say(`Could not show ${actor}: ${String(error)}`);
      }
    }
  }

  private startStage(): void {
    if (this.stage) return;
    const stage = new ThreeStage(this.canvas);
    this.stage = stage;
    stage.applyArtProfile(this.host.profile());
    stage.setStaticBoxes([GROUND]);
    let previous = performance.now();
    const loop = (now: number) => {
      this.frame = requestAnimationFrame(loop);
      const dt = Math.min(0.1, (now - previous) / 1000);
      previous = now;
      if (this.canvas.width !== Math.floor(this.canvas.clientWidth * stage.renderer.getPixelRatio())) stage.resize(this.canvas.clientWidth, this.canvas.clientHeight);
      this.body?.update({ position: [0, 0, 0], yaw: 0, speed: 0, mode: 'idle' }, dt);
      const flat = Math.cos(this.tilt) * this.distance;
      stage.applyPose({
        position: [Math.sin(this.orbit) * flat, this.height + Math.sin(this.tilt) * this.distance, Math.cos(this.orbit) * flat],
        target: [0, this.height, 0],
        fov: 35,
      });
      stage.render();
    };
    this.frame = requestAnimationFrame(loop);
  }

  private stopStage(): void {
    cancelAnimationFrame(this.frame);
    this.loading += 1;
    this.body?.dispose();
    this.body = null;
    this.shownKey = '';
    this.library?.forgetDonors();
    this.library = null;
    this.stage?.dispose();
    this.stage = null;
  }
}
