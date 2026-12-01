import { categoryOf, cleanTags, defaultLabel, labelOf, slugForId, type ArtProfile, type AssetCall, type AssetEntry, type AssetResult, type AssetUsage, type DeletedAsset, type EditCall, type EditResult, type SurfaceMaterial, type ViewToHost, type Welcome } from '@yuri3d/schema';
import { AssetPreview } from './asset-preview.ts';
import { KIND_NAMES, categoryTree, describeUse, formatBytes, isGenerated, isImported, knownCategories, materialsOnlyUse, visibleAssets, type CategoryNode, type KindFilter, type Shelf } from './asset-library-model.ts';
import { thumbnails } from './asset-thumbnails.ts';

/**
 * The asset library: every model, character, clip, texture and picture in the project, filed in
 * categories, with search, import, naming and deleting. Changes go to the project's asset records
 * through the host, so the world and the editor's lists show them at once.
 */

export interface AssetLibraryHost {
  send(message: ViewToHost): void;
  welcome(): Welcome | null;
  profile(): ArtProfile;
  /** Frees the pointer, because a page needs one. */
  release(): void;
  /** Closes the library and opens the world editor's Furnish tool with this model chosen. */
  furnish(asset: string): void;
}

const IMPORTABLE = '.glb,.vrm,.vrma,.png,.jpg,.jpeg,.webp,.svg';
const KIND_OF_EXTENSION: Record<string, AssetEntry['kind']> = { glb: 'glb', vrm: 'vrm', vrma: 'vrma', png: 'image', jpg: 'image', jpeg: 'image', webp: 'image', svg: 'image' };
const GLYPHS: Record<AssetEntry['kind'], string> = { vrm: 'Character', vrma: 'Animation', glb: 'Model', image: 'Picture' };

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

const field = (label: string, input: HTMLElement): HTMLLabelElement => {
  const node = el('label');
  node.append(el('span', label), input);
  return node;
};

const kindOfFile = (name: string): AssetEntry['kind'] | null => KIND_OF_EXTENSION[name.split('.').pop()?.toLowerCase() ?? ''] ?? null;

interface Staged {
  file: File;
  kind: AssetEntry['kind'] | null;
  name: HTMLInputElement;
  state: HTMLElement;
}

export class AssetLibrary {
  private readonly root = document.getElementById('asset-library')!;
  private readonly host: AssetLibraryHost;
  private readonly preview: AssetPreview;
  private readonly replies = new Map<string, (result: AssetResult) => void>();
  private readonly editReplies = new Map<string, (result: EditResult) => void>();
  private counter = 0;
  private shelf: Shelf = { kind: 'all' };
  private selected = new Set<string>();
  /** Where a shift-click range starts. */
  private anchor: string | null = null;
  private usage: AssetUsage | null = null;
  private deleted: DeletedAsset[] = [];
  private staged: Staged[] = [];
  private confirming: string[] | null = null;
  private busy = false;
  private readonly expanded = new Set<string>();
  private readonly observer: IntersectionObserver;
  private readonly search = el('input', undefined, { id: 'library-search', type: 'search', placeholder: 'Search names, tags and IDs', 'aria-label': 'Search assets' });
  private readonly kind = el('select', undefined, { id: 'library-kind', 'aria-label': 'Kind of asset' });
  private readonly picker = el('input', undefined, { type: 'file', multiple: '', accept: IMPORTABLE, hidden: '', id: 'library-file' });
  private readonly shelves = el('nav', undefined, { id: 'library-shelves', 'aria-label': 'Categories' });
  private readonly grid = el('div', undefined, { id: 'library-grid', role: 'listbox', 'aria-multiselectable': 'true', 'aria-label': 'Assets', tabindex: '-1' });
  private readonly details = el('aside', undefined, { id: 'library-details', 'aria-label': 'Selected asset' });
  private readonly status = el('p', '', { id: 'library-status', role: 'status' });
  private readonly categories = el('datalist', undefined, { id: 'library-categories' });
  private readonly count = el('span', '', { id: 'library-count' });

  constructor(host: AssetLibraryHost) {
    this.host = host;
    this.preview = new AssetPreview(host.welcome, host.profile);
    this.observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        this.observer.unobserve(entry.target);
        void this.fillThumbnail(entry.target as HTMLElement);
      }
    }, { root: this.grid, rootMargin: '200px' });

    this.kind.append(new Option('Every kind', 'all'), ...Object.entries(KIND_NAMES).map(([value, name]) => new Option(`${name}s`, value)));
    this.search.addEventListener('input', () => this.renderGrid());
    this.kind.addEventListener('change', () => this.renderGrid());
    this.picker.addEventListener('change', () => {
      this.stage([...this.picker.files ?? []]);
      this.picker.value = '';
    });
    this.root.addEventListener('dragover', (event) => {
      if (!event.dataTransfer?.types.includes('Files')) return;
      event.preventDefault();
      this.root.classList.add('dropping');
    });
    this.root.addEventListener('dragleave', (event) => {
      if (event.target === this.root || !this.root.contains(event.relatedTarget as Node)) this.root.classList.remove('dropping');
    });
    this.root.addEventListener('drop', (event) => {
      event.preventDefault();
      this.root.classList.remove('dropping');
      this.stage([...event.dataTransfer?.files ?? []]);
    });

    const header = el('header', undefined, { class: 'row' });
    header.append(
      el('h2', 'Assets'),
      this.count,
      this.search,
      this.kind,
      button('Import…', () => this.picker.click(), { id: 'library-import', title: 'Or drop files anywhere on this page' }),
      this.picker,
      button('Close (F6)', () => this.toggle(), { id: 'library-close' }),
    );
    this.root.append(header, this.shelves, this.grid, this.details, this.categories);
  }

  get open(): boolean {
    return !this.root.hidden;
  }

  toggle(): void {
    this.root.hidden = this.open;
    document.getElementById('assets')?.setAttribute('aria-pressed', String(this.open));
    if (this.open) {
      this.host.release();
      this.confirming = null;
      this.render();
      this.refreshUsage();
      this.search.focus();
    } else {
      this.preview.close();
    }
  }

  /** The world or its asset list changed, perhaps by this page. */
  worldChanged(): void {
    if (!this.open) return;
    const ids = new Set(this.host.welcome()?.assets.map((asset) => asset.id));
    for (const id of this.selected) if (!ids.has(id)) this.selected.delete(id);
    this.render();
    this.refreshUsage();
  }

  receiveAsset(result: AssetResult): void {
    this.replies.get(result.id)?.(result);
    this.replies.delete(result.id);
  }

  receiveEdit(result: EditResult): void {
    this.editReplies.get(result.id)?.(result);
    this.editReplies.delete(result.id);
  }

  /** Escape steps back: out of a preview, a question, a selection, then the page. True if it used the key. */
  key(event: KeyboardEvent): boolean {
    const typing = event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLSelectElement;
    if (event.code === 'F6') {
      this.toggle();
      return true;
    }
    if (event.code === 'Escape') {
      if (!document.getElementById('asset-preview')!.hidden) this.preview.close();
      else if (this.confirming) {
        this.confirming = null;
        this.renderDetails();
      } else if (this.staged.length) {
        this.staged = [];
        this.renderDetails();
      } else if (this.selected.size && !typing) this.select([]);
      else this.toggle();
      return true;
    }
    if (typing) return false;
    if ((event.ctrlKey || event.metaKey) && event.code === 'KeyA') {
      this.select(this.visible().map((asset) => asset.id));
      return true;
    }
    if ((event.code === 'Delete' || event.code === 'Backspace') && this.selected.size && this.shelf.kind !== 'deleted') {
      this.confirming = [...this.selected];
      this.renderDetails();
      return true;
    }
    return false;
  }

  // --- Talking to the host.

  private call(call: AssetCall, done: (result: unknown) => void, failed: (code: string, message: string) => void = (code, message) => this.say(`${code}: ${message}`, true)): void {
    const id = `library-${++this.counter}`;
    this.replies.set(id, (result) => (result.ok ? done(result.result) : failed(result.code, result.message)));
    this.host.send({ type: 'asset.request', id, call });
  }

  private edit(call: EditCall): Promise<void> {
    return new Promise((done, fail) => {
      const id = `library-edit-${++this.counter}`;
      this.editReplies.set(id, (result) => (result.ok ? done() : fail(new Error(`${result.code}: ${result.message}`))));
      this.host.send({ type: 'edit.request', id, call });
    });
  }

  private refreshUsage(): void {
    this.call({ action: 'usage' }, (result) => {
      this.usage = result as AssetUsage;
      this.renderShelves();
      // Cards mark what is unused, and the side pane says what uses the chosen one.
      this.renderGrid();
    }, () => {
      // Without a job service, as in a page that runs its own world, the library only looks.
      this.usage = null;
    });
    this.call({ action: 'deleted' }, (result) => {
      this.deleted = (result as { deleted: DeletedAsset[] }).deleted;
      this.renderShelves();
      if (this.shelf.kind === 'deleted') this.renderGrid();
    }, () => {});
  }

  private say(text: string, problem = false): void {
    this.status.textContent = text;
    this.status.classList.toggle('problem', problem);
  }

  // --- What is shown.

  private assets(): AssetEntry[] {
    return this.host.welcome()?.assets ?? [];
  }

  private visible(): AssetEntry[] {
    return visibleAssets(this.assets(), this.shelf, this.search.value, this.kind.value as KindFilter, this.usage?.uses ?? null);
  }

  private render(): void {
    this.categories.replaceChildren(...knownCategories(this.assets()).map((path) => new Option(path)));
    this.renderShelves();
    this.renderGrid();
  }

  private renderShelves(): void {
    const assets = this.assets();
    const shelfButton = (shelf: Shelf, label: string, count: number, depth = 0, node?: CategoryNode) => {
      const row = el('li');
      const current = JSON.stringify(shelf) === JSON.stringify(this.shelf);
      if (node?.children.length) {
        const open = this.expanded.has(node.path) || (this.shelf.kind === 'category' && this.shelf.path.startsWith(`${node.path}/`));
        row.append(button(open ? '▾' : '▸', () => {
          if (open) this.expanded.delete(node.path);
          else this.expanded.add(node.path);
          this.renderShelves();
        }, { class: 'twisty', 'aria-label': `${open ? 'Fold' : 'Unfold'} ${label}`, 'aria-expanded': String(open) }));
      }
      const choose = button('', () => {
        this.shelf = shelf;
        this.confirming = null;
        this.render();
        this.renderDetails();
      }, { 'aria-current': String(current), 'data-shelf': shelf.kind === 'category' ? `category:${shelf.path}` : shelf.kind });
      choose.style.paddingLeft = `${6 + depth * 14}px`;
      choose.append(el('span', label), el('small', String(count)));
      row.append(choose);
      return row;
    };
    const tree = el('ul');
    tree.append(shelfButton({ kind: 'all' }, 'All assets', assets.length));
    const walk = (nodes: CategoryNode[], depth: number) => {
      for (const node of nodes) {
        tree.append(shelfButton({ kind: 'category', path: node.path }, node.name, node.count, depth, node));
        const open = this.expanded.has(node.path) || (this.shelf.kind === 'category' && this.shelf.path.startsWith(`${node.path}/`));
        if (open) walk(node.children, depth + 1);
      }
    };
    walk(categoryTree(assets), 1);
    const lists = el('ul');
    lists.append(
      shelfButton({ kind: 'generated' }, 'Generated', assets.filter(isGenerated).length),
      shelfButton({ kind: 'imported' }, 'Imported', assets.filter(isImported).length),
    );
    if (this.usage) lists.append(shelfButton({ kind: 'unused' }, 'Not used', assets.filter((asset) => !this.usage!.uses[asset.id]?.length).length));
    lists.append(shelfButton({ kind: 'deleted' }, 'Deleted', this.deleted.length));
    this.shelves.replaceChildren(el('h3', 'Categories'), tree, el('h3', 'Lists'), lists);
  }

  private renderGrid(): void {
    const welcome = this.host.welcome();
    if (!welcome) return;
    this.observer.disconnect();
    if (this.shelf.kind === 'deleted') {
      this.renderDeleted();
      return;
    }
    const assets = this.visible();
    this.count.textContent = `${assets.length} of ${welcome.assets.length}`;
    const groups = new Map<string, AssetEntry[]>();
    for (const asset of assets) groups.set(categoryOf(asset), [...(groups.get(categoryOf(asset)) ?? []), asset]);
    const parts: HTMLElement[] = [];
    for (const [category, members] of groups) {
      if (groups.size > 1 || this.shelf.kind !== 'category' || this.shelf.path !== category) parts.push(el('h3', category.split('/').join(' › ')));
      const cards = el('div', undefined, { class: 'cards' });
      for (const asset of members) cards.append(this.card(asset, welcome));
      parts.push(cards);
    }
    if (assets.length === 0) {
      const empty = this.search.value || this.kind.value !== 'all' ? 'Nothing here matches. Try other words, or every kind.' : this.shelf.kind === 'unused' ? 'Everything here is used somewhere.' : 'Nothing here yet. Import files with the button above, or drop them on this page.';
      parts.push(el('p', empty, { class: 'empty' }));
    }
    this.grid.replaceChildren(...parts);
    this.renderDetails();
  }

  private card(asset: AssetEntry, welcome: Welcome): HTMLButtonElement {
    const card = button('', () => {}, { class: 'card', role: 'option', 'aria-selected': String(this.selected.has(asset.id)), 'data-id': asset.id, title: asset.id });
    card.addEventListener('click', (event) => this.choose(asset.id, event));
    card.addEventListener('dblclick', () => void this.preview.show(asset));
    const thumb = el('span', undefined, { class: `thumb kind-${asset.kind}` });
    const ready = thumbnails.ready(asset, welcome.assetBase);
    if (ready) thumb.append(el('img', undefined, { src: ready, alt: '', loading: 'lazy', draggable: 'false' }));
    else {
      thumb.append(el('span', GLYPHS[asset.kind], { class: 'glyph' }));
      if (asset.kind !== 'vrma') this.observer.observe(card);
    }
    const used = this.usage ? (this.usage.uses[asset.id]?.length ? 'used' : 'unused') : '';
    if (used) card.dataset['used'] = used;
    card.append(thumb, el('span', labelOf(asset), { class: 'name' }), el('span', `${KIND_NAMES[asset.kind]} · ${formatBytes(asset.bytes)}`, { class: 'meta' }));
    return card;
  }

  private async fillThumbnail(card: HTMLElement): Promise<void> {
    const welcome = this.host.welcome();
    const asset = welcome?.assets.find((candidate) => candidate.id === card.dataset['id']);
    if (!welcome || !asset) return;
    const url = await thumbnails.draw(asset, welcome.assetBase).catch(() => null);
    if (url && card.isConnected) card.querySelector('.thumb')!.replaceChildren(el('img', undefined, { src: url, alt: '', draggable: 'false' }));
  }

  private renderDeleted(): void {
    this.count.textContent = `${this.deleted.length} deleted`;
    const cards = el('div', undefined, { class: 'cards' });
    for (const entry of this.deleted) {
      const card = button('', () => this.select([entry.entry]), { class: 'card', role: 'option', 'aria-selected': String(this.selected.has(entry.entry)), 'data-id': entry.entry, title: entry.id });
      const thumb = el('span', undefined, { class: `thumb kind-${entry.kind}` });
      thumb.append(el('span', GLYPHS[entry.kind], { class: 'glyph' }));
      card.append(thumb, el('span', entry.label ?? defaultLabel(entry.id), { class: 'name' }), el('span', `Deleted ${new Date(entry.deletedAt).toLocaleDateString()}`, { class: 'meta' }));
      cards.append(card);
    }
    this.grid.replaceChildren(this.deleted.length ? cards : el('p', 'Nothing has been deleted.', { class: 'empty' }));
    this.renderDetails();
  }

  /** Click picks one, Ctrl or Cmd adds or takes away one, and Shift picks a run. */
  private choose(id: string, event: MouseEvent): void {
    if (event.shiftKey && this.anchor) {
      const ids = this.visible().map((asset) => asset.id);
      const [from, to] = [ids.indexOf(this.anchor), ids.indexOf(id)].sort((a, b) => a - b);
      if (from! >= 0) {
        this.select(ids.slice(from, to! + 1), false);
        return;
      }
    }
    if (event.ctrlKey || event.metaKey) {
      const next = new Set(this.selected);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      this.anchor = id;
      this.select([...next], false);
      return;
    }
    this.anchor = id;
    this.select([id], false);
  }

  private select(ids: string[], moveAnchor = true): void {
    this.selected = new Set(ids);
    if (moveAnchor) this.anchor = ids[0] ?? null;
    this.confirming = null;
    this.staged = [];
    for (const card of this.grid.querySelectorAll<HTMLElement>('.card')) card.setAttribute('aria-selected', String(this.selected.has(card.dataset['id']!)));
    this.renderDetails();
  }

  // --- The side pane.

  private renderDetails(): void {
    const welcome = this.host.welcome();
    if (!welcome) return;
    let parts: HTMLElement[];
    if (this.staged.length) parts = this.importForm();
    else if (this.shelf.kind === 'deleted') parts = this.deletedDetails();
    else {
      const chosen = welcome.assets.filter((asset) => this.selected.has(asset.id));
      if (chosen.length === 0) parts = this.summary(welcome);
      else if (chosen.length === 1) parts = this.single(chosen[0]!, welcome);
      else parts = this.several(chosen);
    }
    this.details.replaceChildren(this.status, ...parts);
  }

  private summary(welcome: Welcome): HTMLElement[] {
    const by = (kind: AssetEntry['kind']) => welcome.assets.filter((asset) => asset.kind === kind).length;
    const total = welcome.assets.reduce((sum, asset) => sum + asset.bytes, 0);
    const lines = el('dl');
    for (const [name, value] of [['Characters', by('vrm')], ['Animations', by('vrma')], ['Models', by('glb')], ['Pictures', by('image')], ['On disk', formatBytes(total)]] as const) lines.append(el('dt', name), el('dd', String(value)));
    return [
      el('h3', 'This project'),
      lines,
      el('p', 'Click an asset to see and change it. Ctrl-click or Shift-click picks several, to file or delete them together. Double-click to look at one up close.', { class: 'note' }),
      el('p', 'Import .glb models, .vrm characters, .vrma animations and .png, .jpg, .webp or .svg pictures with Import, or drop them on this page.', { class: 'note' }),
    ];
  }

  private single(asset: AssetEntry, welcome: Welcome): HTMLElement[] {
    const parts: HTMLElement[] = [];
    const big = el('div', undefined, { class: `hero thumb kind-${asset.kind}` });
    const ready = thumbnails.ready(asset, welcome.assetBase);
    if (ready) big.append(el('img', undefined, { src: ready, alt: '' }));
    else {
      big.append(el('span', GLYPHS[asset.kind], { class: 'glyph' }));
      if (asset.kind !== 'vrma') void thumbnails.draw(asset, welcome.assetBase).then((url) => url && big.isConnected && big.replaceChildren(el('img', undefined, { src: url, alt: '' })));
    }
    parts.push(big, el('h3', labelOf(asset), { id: 'library-title' }));

    // Names and filing.
    const name = el('input', undefined, { id: 'library-label', type: 'text', placeholder: defaultLabel(asset.id), maxlength: '80' });
    name.value = asset.label ?? '';
    const category = el('input', undefined, { id: 'library-category', type: 'text', list: 'library-categories', placeholder: categoryOf(asset), maxlength: '120' });
    category.value = asset.category ?? '';
    const tags = el('input', undefined, { id: 'library-tags', type: 'text', placeholder: 'wood, bedroom, small', maxlength: '400' });
    tags.value = (asset.tags ?? []).join(', ');
    const save = button('Save', () => {
      const tagList = cleanTags(tags.value.split(','));
      this.describe([asset.id], {
        label: name.value.trim() || null,
        category: category.value.trim() || null,
        tags: tagList.length ? tagList : null,
      }, 'Saved.');
    }, { id: 'library-save' });
    save.disabled = true;
    const form = el('form', undefined, { class: 'describe' });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (!save.disabled) save.click();
    });
    form.addEventListener('input', () => {
      save.disabled = this.busy || (name.value.trim() === (asset.label ?? '') && category.value.trim() === (asset.category ?? '') && tags.value.trim() === (asset.tags ?? []).join(', '));
    });
    const hint = el('p', 'Leave a field blank for the usual one. Slashes make sub-categories, as in Furniture/Bedroom.', { class: 'note' });
    form.append(field('Name', name), field('Category', category), field('Tags, comma between', tags), save, hint);
    parts.push(form);

    // What it is.
    const facts = el('dl');
    const fact = (term: string, value: string) => facts.append(el('dt', term), el('dd', value));
    fact('ID', asset.id);
    fact('Kind', KIND_NAMES[asset.kind]);
    fact('Size', formatBytes(asset.bytes));
    if (asset.model) {
      const { min, max } = asset.model.bounds;
      fact('Measures', `${(max[0] - min[0]).toFixed(2)} × ${(max[1] - min[1]).toFixed(2)} × ${(max[2] - min[2]).toFixed(2)} m`);
      fact('Triangles', asset.model.triangles.toLocaleString());
      fact('Materials', `${asset.model.materials}, with ${asset.model.textures} textures`);
    }
    if (asset.character) {
      fact('Height', `${asset.character.height.toFixed(2)} m`);
      fact('Triangles', asset.character.triangles.toLocaleString());
      fact('VRM', asset.character.vrmVersion === '1' ? '1.0' : '0.x');
    }
    if (asset.clip) fact('Length', `${asset.clip.durationSeconds.toFixed(1)} s${asset.clip.loop ? ', loops' : ''}`);
    if (asset.provenance) fact('Made by', `${asset.provenance.provider} ${asset.provenance.providerVersion}`);
    else fact('Source', asset.source);
    if (asset.license) fact('Licence', asset.license.name);
    if (asset.tags?.length) fact('Tags', asset.tags.join(', '));
    const details = el('details', undefined, { class: 'facts', open: '' });
    details.append(el('summary', 'Details'), facts);
    parts.push(details);

    // Where it is used.
    const uses = this.usage?.uses[asset.id] ?? [];
    const materialNames = Object.fromEntries(Object.entries(welcome.materials).map(([id, material]) => [id, material.name]));
    const usedBy = el('ul', undefined, { id: 'library-uses' });
    if (!this.usage) usedBy.append(el('li', 'Finding out…'));
    else if (uses.length === 0) usedBy.append(el('li', 'Nothing uses it.'));
    else for (const use of uses.slice(0, 12)) usedBy.append(el('li', describeUse(use, materialNames), { title: `${use.file}: ${use.path}` }));
    if (uses.length > 12) usedBy.append(el('li', `and ${uses.length - 12} more`));
    parts.push(el('h4', 'Used by'), usedBy);

    // What can be done with it.
    const actions = el('div', undefined, { class: 'row actions' });
    actions.append(button('Look closer', () => void this.preview.show(asset), { id: 'library-preview' }));
    if (asset.kind === 'glb' && asset.model && welcome.scene.presentation === 'world') actions.append(button('Place in the world', () => this.host.furnish(asset.id), { id: 'library-place' }));
    const material = Object.entries(welcome.materials).find(([, candidate]) => candidate.texture === asset.id);
    if (asset.kind === 'image' && !material) {
      actions.append(button('Make a wall or floor material', () => this.addMaterial(asset, 1).then(
        (name) => this.say(`Added ${name} to the materials. Paint with it in the world editor (F3).`),
        (error: Error) => this.say(`No material added. ${error.message}`, true),
      ), { id: 'library-material' }));
    }
    actions.append(button('Delete…', () => {
      this.confirming = [asset.id];
      this.renderDetails();
    }, { id: 'library-delete', class: 'danger' }));
    parts.push(actions);
    if (this.confirming) parts.push(this.confirmDelete([asset], welcome));
    return parts;
  }

  private several(chosen: AssetEntry[]): HTMLElement[] {
    const parts: HTMLElement[] = [el('h3', `${chosen.length} assets chosen`)];
    const list = el('ul', undefined, { class: 'chosen' });
    for (const asset of chosen.slice(0, 10)) list.append(el('li', labelOf(asset)));
    if (chosen.length > 10) list.append(el('li', `and ${chosen.length - 10} more`));
    parts.push(list);

    const ids = chosen.map((asset) => asset.id);
    const shared = new Set(chosen.map((asset) => asset.category ?? ''));
    const category = el('input', undefined, { id: 'library-category', type: 'text', list: 'library-categories', placeholder: shared.size === 1 ? categoryOf(chosen[0]!) : 'Several', maxlength: '120' });
    if (shared.size === 1) category.value = chosen[0]!.category ?? '';
    const move = button('Move', () => this.describe(ids, { category: category.value.trim() || null }, `Moved ${ids.length} assets.`), { id: 'library-move' });
    const tag = el('input', undefined, { id: 'library-add-tag', type: 'text', placeholder: 'A tag to add', maxlength: '32' });
    const addTag = button('Add tag', () => {
      const [extra] = cleanTags([tag.value]);
      if (!extra) return;
      // Each keeps its own tags, so each is described on its own, in one go on the host's side.
      this.describeEach(chosen, (asset) => ({ tags: cleanTags([...(asset.tags ?? []), extra]) }), `Tagged ${ids.length} assets ${extra}.`);
    }, { id: 'library-tag' });
    const moveRow = el('div', undefined, { class: 'row' });
    moveRow.append(category, move);
    const tagRow = el('div', undefined, { class: 'row' });
    tagRow.append(tag, addTag);
    parts.push(el('h4', 'File them under'), moveRow, el('h4', 'Tag them'), tagRow);
    const actions = el('div', undefined, { class: 'row actions' });
    actions.append(button(`Delete ${chosen.length}…`, () => {
      this.confirming = ids;
      this.renderDetails();
    }, { id: 'library-delete', class: 'danger' }));
    parts.push(actions);
    const welcome = this.host.welcome();
    if (this.confirming && welcome) parts.push(this.confirmDelete(chosen, welcome));
    return parts;
  }

  /**
   * Asks before deleting, and says plainly what stops it. A texture whose only use is a material that
   * nothing paints can go with that material.
   */
  private confirmDelete(chosen: AssetEntry[], welcome: Welcome): HTMLElement {
    const box = el('div', undefined, { class: 'confirm', role: 'alertdialog', 'aria-label': 'Delete' });
    if (!this.usage) {
      box.append(el('p', 'Checking what uses them…'));
      return box;
    }
    const blocked: string[] = [];
    const materials: string[] = [];
    for (const asset of chosen) {
      const only = materialsOnlyUse(this.usage.uses[asset.id], this.usage.materials);
      if (only === null) blocked.push(asset.id);
      else materials.push(...only);
    }
    const materialNames = Object.fromEntries(Object.entries(welcome.materials).map(([id, material]) => [id, material.name]));
    if (blocked.length) {
      const names = blocked.map((id) => labelOf(chosen.find((asset) => asset.id === id)!));
      box.append(el('p', `${names.join(', ')} ${blocked.length === 1 ? 'is' : 'are'} still used, so nothing can be deleted yet. Take ${blocked.length === 1 ? 'it' : 'them'} out of the places under “Used by” first.`));
      if (blocked.length < chosen.length) box.append(button('Choose only the unused ones', () => this.select(chosen.map((asset) => asset.id).filter((id) => !blocked.includes(id)))));
      box.append(button('Keep', () => {
        this.confirming = null;
        this.renderDetails();
      }));
      return box;
    }
    const what = chosen.length === 1 ? `Delete ${labelOf(chosen[0]!)}?` : `Delete these ${chosen.length} assets?`;
    box.append(el('p', what, { class: 'question' }));
    if (materials.length) box.append(el('p', `This also takes ${materials.map((id) => materialNames[id] ?? id).join(', ')} out of the materials, since nothing is painted with ${materials.length === 1 ? 'it' : 'them'}.`));
    box.append(el('p', 'Deleted assets are kept under Lists › Deleted, and can be put back from there.', { class: 'note' }));
    const row = el('div', undefined, { class: 'row' });
    const yes = button('Delete', () => void this.remove(chosen.map((asset) => asset.id), materials), { id: 'library-confirm-delete', class: 'danger' });
    row.append(yes, button('Keep', () => {
      this.confirming = null;
      this.renderDetails();
    }, { id: 'library-keep' }));
    box.append(row);
    queueMicrotask(() => yes.focus());
    return box;
  }

  private deletedDetails(): HTMLElement[] {
    const entry = this.deleted.find((candidate) => this.selected.has(candidate.entry));
    if (!entry) return [el('h3', 'Deleted'), el('p', 'Assets deleted from the library wait here, with their files, in the project’s .yuri3d/deleted folder. Choose one to put it back.', { class: 'note' })];
    const facts = el('dl');
    for (const [term, value] of [['ID', entry.id], ['Kind', KIND_NAMES[entry.kind]], ['Size', formatBytes(entry.bytes)], ['Category', entry.category ?? '(the usual one)'], ['Deleted', new Date(entry.deletedAt).toLocaleString()]]) facts.append(el('dt', term!), el('dd', value!));
    return [
      el('h3', entry.label ?? defaultLabel(entry.id)),
      facts,
      button('Put it back', () => {
        this.busy = true;
        this.say('Putting it back…');
        this.call({ action: 'restore', entry: entry.entry }, (result) => {
          this.busy = false;
          const { asset } = result as { asset: AssetEntry };
          this.say(`${labelOf(asset)} is back.`);
          this.shelf = { kind: 'category', path: categoryOf(asset) };
          this.selected = new Set([asset.id]);
          this.refreshUsage();
          this.render();
        }, (code, message) => {
          this.busy = false;
          this.say(`Not put back. ${code}: ${message}`, true);
        });
      }, { id: 'library-restore' }),
    ];
  }

  // --- Changes.

  private describe(ids: string[], changes: Extract<AssetCall, { action: 'describe' }>['changes'], success: string): void {
    this.busy = true;
    this.say('Saving…');
    this.call({ action: 'describe', assets: ids, changes }, () => {
      this.busy = false;
      this.say(success);
      // The new asset list arrives as a new welcome, which redraws the page.
    }, (code, message) => {
      this.busy = false;
      this.say(`Not saved. ${code}: ${message}`, true);
    });
  }

  /** One describe per asset, for changes that differ between them, reported once all are done. */
  private describeEach(chosen: AssetEntry[], change: (asset: AssetEntry) => Extract<AssetCall, { action: 'describe' }>['changes'], success: string): void {
    let left = chosen.length;
    let failed = '';
    this.say('Saving…');
    for (const asset of chosen) {
      this.call({ action: 'describe', assets: [asset.id], changes: change(asset) }, () => {
        if (--left === 0) this.say(failed || success, !!failed);
      }, (code, message) => {
        failed = `Not all saved. ${code}: ${message}`;
        if (--left === 0) this.say(failed, true);
      });
    }
  }

  private async remove(ids: string[], materials: string[]): Promise<void> {
    this.busy = true;
    this.confirming = null;
    this.say('Deleting…');
    try {
      // The material goes first, as an edit with undo, so the texture is then unused.
      if (materials.length) await this.edit({ action: 'apply', label: `remove materials ${materials.join(', ')}`, edits: [{ target: 'project', ops: materials.map((id) => ({ op: 'remove' as const, path: `materials/${id}` })) }] });
    } catch (error) {
      this.busy = false;
      this.say(`Nothing was deleted. ${(error as Error).message}`, true);
      return;
    }
    this.call({ action: 'delete', assets: ids }, (result) => {
      this.busy = false;
      const { deleted } = result as { deleted: DeletedAsset[] };
      this.say(`Deleted ${deleted.length === 1 ? (deleted[0]!.label ?? defaultLabel(deleted[0]!.id)) : `${deleted.length} assets`}. Lists › Deleted can put ${deleted.length === 1 ? 'it' : 'them'} back.`);
      this.selected.clear();
      this.refreshUsage();
    }, (code, message) => {
      this.busy = false;
      this.say(`Nothing was deleted. ${code}: ${message}`, true);
      this.refreshUsage();
    });
  }

  /** Adds a material that tiles the picture, as an edit with undo. Resolves with the material's name. */
  private async addMaterial(asset: AssetEntry, tileSize: number): Promise<string> {
    const materials = this.host.welcome()?.materials ?? {};
    const base = slugForId(asset.id.replace(/^(texture|image)\./, ''));
    let id = base;
    for (let n = 2; materials[id]; n++) id = `${base}-${n}`;
    const material: SurfaceMaterial = { name: labelOf(asset), color: '#ffffff', texture: asset.id, tileSize };
    await this.edit({ action: 'apply', label: `material ${id}`, build: [{ op: 'material', id, material }] });
    return material.name;
  }

  // --- Importing.

  private stage(files: File[]): void {
    if (files.length === 0) return;
    this.confirming = null;
    this.staged = files.map((file) => {
      const name = el('input', undefined, { type: 'text', placeholder: defaultLabel(slugForId(file.name)), maxlength: '80', 'aria-label': `Name for ${file.name}` });
      return { file, kind: kindOfFile(file.name), name, state: el('small') };
    });
    this.renderDetails();
  }

  private importForm(): HTMLElement[] {
    const usable = this.staged.filter((item) => item.kind);
    const list = el('ul', undefined, { class: 'staged', id: 'library-staged' });
    for (const item of this.staged) {
      const row = el('li');
      row.append(el('strong', item.file.name), el('span', item.kind ? `${KIND_NAMES[item.kind]} · ${formatBytes(item.file.size)}` : 'Not a kind of file the engine uses', { class: item.kind ? 'meta' : 'meta problem' }));
      if (item.kind) row.append(item.name);
      row.append(item.state);
      list.append(row);
    }
    const shelfCategory = this.shelf.kind === 'category' ? this.shelf.path : '';
    const category = el('input', undefined, { id: 'import-category', type: 'text', list: 'library-categories', placeholder: 'The usual one for each kind', maxlength: '120' });
    category.value = shelfCategory;
    const tags = el('input', undefined, { id: 'import-tags', type: 'text', placeholder: 'wood, bedroom', maxlength: '400' });
    const texture = el('input', undefined, { id: 'import-texture', type: 'checkbox' });
    const tile = el('input', undefined, { id: 'import-tile', type: 'number', value: '1', min: '0.05', step: '0.05' });
    const large = el('input', undefined, { id: 'import-large', type: 'checkbox' });
    const parts: HTMLElement[] = [el('h3', `Import ${usable.length} file${usable.length === 1 ? '' : 's'}`), list, field('Category', category), field('Tags, comma between', tags)];
    if (usable.some((item) => item.kind === 'image')) {
      const option = el('label', undefined, { class: 'check' });
      option.append(texture, el('span', 'Pictures are textures: add each to the materials, to paint walls and floors with'));
      parts.push(option, field('One tile covers (m)', tile));
    }
    if (usable.some((item) => item.kind === 'glb')) {
      const option = el('label', undefined, { class: 'check' });
      option.append(large, el('span', 'Allow models over a prop’s budget of 20,000 triangles and 8 materials, such as buildings'));
      parts.push(option);
    }
    const go = button(`Import`, () => void this.importAll(category.value.trim(), cleanTags(tags.value.split(',')), texture.checked, Number(tile.value) || 1, large.checked), { id: 'import-go' });
    go.disabled = usable.length === 0 || this.busy;
    const row = el('div', undefined, { class: 'row' });
    row.append(go, button('Cancel', () => {
      this.staged = [];
      this.renderDetails();
    }, { id: 'import-cancel' }));
    parts.push(row);
    return parts;
  }

  private async importAll(category: string, tags: string[], texture: boolean, tileSize: number, large: boolean): Promise<void> {
    const token = new URLSearchParams(location.search).get('token');
    if (!token) {
      this.say('Importing needs the preview server. Open the page with the URL it printed.', true);
      return;
    }
    this.busy = true;
    const done: AssetEntry[] = [];
    let failures = 0;
    for (const item of this.staged) {
      if (!item.kind) continue;
      item.state.textContent = 'Importing…';
      item.state.className = '';
      const query = new URLSearchParams({ token, name: item.file.name });
      if (item.name.value.trim()) query.set('label', item.name.value.trim());
      if (category) query.set('category', category);
      if (tags.length) query.set('tags', tags.join(','));
      if (texture && item.kind === 'image') query.set('texture', '1');
      if (large) query.set('large', '1');
      try {
        const response = await fetch(`/assets/import?${query}`, { method: 'POST', body: item.file });
        const reply = await response.json() as { ok: true; result: { asset: AssetEntry; warnings: string[] } } | { ok: false; code: string; message: string };
        if (!reply.ok) throw new Error(`${reply.code}: ${reply.message}`);
        done.push(reply.result.asset);
        item.state.textContent = reply.result.warnings.length ? `Imported as ${reply.result.asset.id}. ${reply.result.warnings.join(' ')}` : `Imported as ${reply.result.asset.id}.`;
        if (texture && item.kind === 'image') await this.addMaterial(reply.result.asset, tileSize).catch((error: Error) => {
          item.state.textContent += ` No material was added: ${error.message}`;
        });
      } catch (error) {
        failures += 1;
        item.state.textContent = (error as Error).message;
        item.state.className = 'problem';
      }
    }
    this.busy = false;
    if (failures === 0) {
      this.staged = [];
      this.selected = new Set(done.map((asset) => asset.id));
      this.anchor = done[0]?.id ?? null;
      this.shelf = done.length === 1 ? { kind: 'category', path: categoryOf(done[0]!) } : { kind: 'imported' };
      this.say(`Imported ${done.length === 1 ? labelOf(done[0]!) : `${done.length} files`}.`);
    } else {
      // The ones that went in leave the list, so Import again tries only the rest.
      this.staged = this.staged.filter((item) => !done.some((asset) => asset.source === `Imported from ${item.file.name}`));
      this.say(`${done.length} imported, ${failures} not. The reasons are beside each file.`, true);
    }
    // The new asset list may have come before or after the replies.
    this.render();
  }

}
