import type { ThreeStage } from '@yuri3d/adapter-three';
import type { AssetEntry, AssetResult, BuildOp, CameraMode, EditCall, EditOutcome, EditResult, GenerationJob, GenerationRequest, SurfaceMaterial, Vec3, ViewToHost, Wall, Welcome } from '@yuri3d/schema';
import { FLOOR_Y, WALL_HEIGHT, alongWall, wallSideAt } from '@yuri3d/structures';
import { categoryOf, labelOf } from '@yuri3d/schema';
import { matchesText } from './asset-library-model.ts';
import { thumbnails } from './asset-thumbnails.ts';
import { historyTitle, modelVolumes, outlineBox, slugOf, snapPoint, wallEnd } from './world-editor-model.ts';

const POLL_MS = 1000;

export interface WorldEditorHost {
  stage: ThreeStage;
  send(message: ViewToHost): void;
  welcome(): Welcome | null;
  cameraMode(): CameraMode;
  setCamera(mode: CameraMode): void;
  /** Frees the pointer, because a panel needs one. */
  release(): void;
}

type Tool = 'select' | 'room' | 'wall' | 'door' | 'window' | 'floor' | 'paint' | 'furnish' | 'generate';

const TOOLS: [Tool, string][] = [
  ['select', 'Select'], ['room', 'Room'], ['wall', 'Wall'], ['door', 'Door'], ['window', 'Window'], ['floor', 'Floor'],
  ['paint', 'Paint'], ['furnish', 'Furnish'], ['generate', 'Generate'],
];

const HINTS: Record<Tool, string> = {
  select: 'Click a wall, floor or model to select it.',
  room: 'Click one corner of the room, then the opposite corner.',
  wall: 'Click where the wall starts, then where it ends. Walls run along the grid.',
  door: 'Click a wall where the door should be.',
  window: 'Click a wall where the window should be.',
  floor: 'Click one corner of the floor, then the opposite corner.',
  paint: 'Choose a material, then click a wall side, floor or ceiling.',
  furnish: 'Choose a model, then click the floor where it goes.',
  generate: 'Click the floor where the new thing goes, describe it, and make it.',
};

const el = <K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, attributes: Record<string, string> = {}): HTMLElementTagNameMap[K] => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
};

const button = (text: string, run: () => void, id?: string): HTMLButtonElement => {
  const node = el('button', text, { type: 'button', ...(id ? { id } : {}) });
  node.addEventListener('click', run);
  return node;
};

const field = (label: string, input: HTMLElement): HTMLLabelElement => {
  const node = el('label');
  node.append(el('span', label), input);
  return node;
};

const numberInput = (id: string, value: string, step = '0.1'): HTMLInputElement => el('input', undefined, { id, type: 'number', value, step, min: '0' });

interface JobWatch {
  id: string;
  label: string;
  done(job: GenerationJob): void;
}

/**
 * Builds, paints, furnishes and generates by building steps, which the host turns into project edits.
 * Every change is a transaction the host can undo, and an agent can make the same steps on the bridge.
 */
export class WorldEditor {
  private readonly host: WorldEditorHost;
  private readonly root = document.getElementById('world-editor')!;
  private readonly toolRow = el('div', undefined, { class: 'row', role: 'toolbar', 'aria-label': 'Tools' });
  private readonly options = el('div', undefined, { id: 'build-options' });
  private readonly status = el('p', '', { id: 'build-status', role: 'status' });
  private readonly diff = el('pre', '', { id: 'build-diff' });
  private readonly undoButton: HTMLButtonElement;
  private readonly redoButton: HTMLButtonElement;
  private readonly jobsList = el('ul', undefined, { id: 'build-jobs' });
  private tool: Tool = 'select';
  private firstPoint: [number, number] | null = null;
  private selected: string | null = null;
  private moving = false;
  private material: string | null = null;
  private modelAsset: string | null = null;
  private yaw = 0;
  private target: Vec3 | null = null;
  private reference: { sha256: string; uri: string } | null = null;
  private counter = 0;
  private readonly editReplies = new Map<string, (result: EditResult) => void>();
  private readonly assetReplies = new Map<string, (result: AssetResult) => void>();
  private readonly watched = new Map<string, JobWatch>();
  private readonly jobs = new Map<string, GenerationJob>();
  private timer: ReturnType<typeof setInterval> | null = null;
  // Inputs that outlive a redraw of the options, so what was typed is kept.
  private readonly inputs = {
    height: numberInput('build-height', String(WALL_HEIGHT)),
    outside: el('select', undefined, { id: 'build-outside' }),
    inside: el('select', undefined, { id: 'build-inside' }),
    floor: el('select', undefined, { id: 'build-floor' }),
    size: numberInput('build-size', ''),
    prompt: el('textarea', undefined, { id: 'generate-prompt', rows: '2', placeholder: 'A double bed with a white duvet and an oak headboard' }),
    modelSize: numberInput('generate-size', '2'),
    texturePrompt: el('textarea', undefined, { id: 'texture-prompt', rows: '2', placeholder: 'Pale green plaster with fine cracks' }),
    textureName: el('input', undefined, { id: 'texture-name', type: 'text', placeholder: 'Green plaster' }),
    tileSize: numberInput('texture-tile', '1.5'),
    furnishSearch: el('input', undefined, { id: 'furnish-search', type: 'search', placeholder: 'Search models' }),
  };
  /** Categories folded shut in the Furnish list. */
  private readonly folded = new Set<string>();

  constructor(host: WorldEditorHost) {
    this.host = host;
    this.undoButton = button('Undo', () => this.run({ action: 'undo' }, 'Undone.'), 'build-undo');
    this.redoButton = button('Redo', () => this.run({ action: 'redo' }, 'Redone.'), 'build-redo');
    this.build();
    this.inputs.furnishSearch.addEventListener('input', () => this.renderFurnishList());
    this.root.addEventListener('keydown', (event) => {
      if (event.code !== 'F3') event.stopPropagation();
    });
  }

  get open(): boolean {
    return !this.root.hidden;
  }

  toggle(): void {
    this.root.hidden = this.open;
    document.body.classList.toggle('building', this.open);
    document.getElementById('build')!.setAttribute('aria-pressed', String(this.open));
    if (this.open) {
      this.host.release();
      // Building is done from above, where the pointer is free and the view can orbit.
      if (this.host.cameraMode() !== 'lifeSim' && this.host.welcome()?.scene.cameras.includes('lifeSim')) this.host.setCamera('lifeSim');
      this.edit({ action: 'history' }, () => {});
      this.assetCall({ action: 'status' }, (result) => {
        for (const job of (result as { jobs: GenerationJob[] }).jobs) this.jobs.set(job.id, job);
        this.renderJobs();
      }, () => {});
      this.renderOptions();
    } else {
      this.resetPointer();
      this.host.stage.setDebugSelection(null);
    }
  }

  /** Chooses Furnish with this model, as the asset library's Place asks. */
  furnishWith(asset: string): void {
    this.modelAsset = asset;
    this.choose('furnish');
    this.say(`Click the floor where ${labelOf(this.host.welcome()?.assets.find((candidate) => candidate.id === asset) ?? { id: asset, kind: 'glb' })} goes.`);
  }

  /** The world was replaced, perhaps by this panel's own change. */
  worldChanged(): void {
    if (this.selected && !this.exists(this.selected)) this.selected = null;
    if (this.open) {
      this.renderOptions();
      this.showSelection();
    }
  }

  receiveEdit(result: EditResult): void {
    this.editReplies.get(result.id)?.(result);
    this.editReplies.delete(result.id);
  }

  receiveAsset(result: AssetResult): void {
    this.assetReplies.get(result.id)?.(result);
    this.assetReplies.delete(result.id);
  }

  /** Esc steps back out of whatever the pointer was doing. */
  cancel(): void {
    this.resetPointer();
    this.say(HINTS[this.tool]);
  }

  /** Undo and redo from the keyboard, while the panel is open. */
  key(event: KeyboardEvent): boolean {
    if (!(event.ctrlKey || event.metaKey) || event.code !== 'KeyZ') return false;
    if (event.shiftKey) this.run({ action: 'redo' }, 'Redone.');
    else this.run({ action: 'undo' }, 'Undone.');
    return true;
  }

  // --- The pointer over the world.

  /** A click on the world, in -1..1 screen coordinates. True if the editor used it. */
  click(x: number, y: number): boolean {
    const welcome = this.host.welcome();
    if (!welcome) return false;
    const ground = this.host.stage.groundPoint(x, y);
    const hit = this.host.stage.pick(x, y, this.volumes());
    const wall = hit ? this.wall(hit.id) : undefined;
    switch (this.tool) {
      case 'select':
        if (this.moving && this.selected && ground) {
          this.moving = false;
          this.change([{ op: 'move', id: this.selected, at: [ground[0], this.floorAt(hit?.id), ground[2]] }], 'Moved.');
          return true;
        }
        this.selected = hit && this.exists(hit.id) ? hit.id : null;
        this.renderOptions();
        this.showSelection();
        return true;
      case 'room':
      case 'wall':
      case 'floor': {
        if (!ground) return true;
        const point = snapPoint(ground[0], ground[2]);
        if (!this.firstPoint) {
          this.firstPoint = point;
          this.say(this.tool === 'wall' ? 'Now click where the wall ends. Esc to start again.' : 'Now click the opposite corner. Esc to start again.');
          return true;
        }
        const from = this.firstPoint;
        this.firstPoint = null;
        this.host.stage.setDebugSelection(null);
        this.change([this.shapeOp(from, this.tool === 'wall' ? wallEnd(from, ground[0], ground[2]) : point)], 'Built.');
        return true;
      }
      case 'door':
      case 'window': {
        if (!wall || !hit) {
          this.say(`Click a wall to put the ${this.tool} in.`);
          return true;
        }
        this.change([{ op: 'opening', wall: wall.id, kind: this.tool, at: alongWall(wall, [hit.point[0], hit.point[2]]) }], `Added a ${this.tool}.`);
        return true;
      }
      case 'paint': {
        if (!this.material) {
          this.say('Choose a material first.');
          return true;
        }
        if (!hit || !this.paintable(hit.id)) {
          this.say('Click a wall, floor or ceiling to paint it.');
          return true;
        }
        // The hit is on the face, half the wall's thickness off its middle, so it says which side.
        const side = wall ? wallSideAt(wall, [hit.point[0], hit.point[2]]) : undefined;
        this.change([{ op: 'paint', target: hit.id, material: this.material, ...(side ? { side } : {}) }], 'Painted.');
        return true;
      }
      case 'furnish': {
        if (!this.modelAsset) {
          this.say('Choose a model first.');
          return true;
        }
        if (!ground) return true;
        const size = Number(this.inputs.size.value);
        this.change([{ op: 'place', asset: this.modelAsset, at: [ground[0], this.floorAt(hit?.id), ground[2]], ...(this.yaw ? { yaw: this.yaw } : {}), ...(size > 0 ? { size } : {}) }], 'Placed.');
        return true;
      }
      case 'generate':
        if (!ground) return true;
        this.target = [Number(ground[0].toFixed(2)), this.floorAt(hit?.id), Number(ground[2].toFixed(2))];
        this.showTarget();
        this.renderOptions();
        return true;
    }
  }

  /** Shows what the next click would build. */
  hover(x: number, y: number): void {
    if (!this.firstPoint) return;
    const ground = this.host.stage.groundPoint(x, y);
    if (!ground) return;
    const end = this.tool === 'wall' ? wallEnd(this.firstPoint, ground[0], ground[2]) : snapPoint(ground[0], ground[2]);
    this.host.stage.setDebugSelection(this.tool === 'wall' ? outlineBox(this.firstPoint, end, this.height()) : outlineBox(this.firstPoint, end, this.tool === 'floor' ? 0.05 : this.height(), 0));
  }

  // --- Talking to the host.

  private edit(call: EditCall, done: (outcome: EditOutcome) => void, failed: (message: string) => void = (message) => this.say(`Not changed. ${message}`)): void {
    const id = `build-${++this.counter}`;
    this.editReplies.set(id, (result) => {
      if (result.ok) {
        this.showHistory(result.outcome);
        done(result.outcome);
      } else {
        failed(`${result.code}: ${result.message}`);
      }
    });
    this.host.send({ type: 'edit.request', id, call });
  }

  private assetCall(call: Extract<ViewToHost, { type: 'asset.request' }>['call'], done: (result: unknown) => void, failed: (message: string) => void = (message) => this.say(message)): void {
    const id = `asset-${++this.counter}`;
    this.assetReplies.set(id, (result) => (result.ok ? done(result.result) : failed(`${result.code}: ${result.message}`)));
    this.host.send({ type: 'asset.request', id, call });
  }

  private change(build: BuildOp[], success: string, after?: (outcome: EditOutcome) => void): void {
    this.say('Working…');
    this.edit({ action: 'apply', build }, (outcome) => {
      this.say(outcome.changes?.length ? `${success} Undo takes it back.` : 'That changes nothing.');
      if (outcome.warnings?.length) this.say(`${this.status.textContent} Warning: ${outcome.warnings.join(' ')}`);
      this.diff.textContent = (outcome.changes ?? []).map((change) => change.diff).join('\n');
      after?.(outcome);
    });
  }

  private run(call: EditCall, success: string): void {
    this.edit(call, (outcome) => {
      this.say(success);
      this.diff.textContent = (outcome.changes ?? []).map((change) => change.diff).join('\n');
    });
  }

  private showHistory({ history }: EditOutcome): void {
    this.undoButton.disabled = history.undo.length === 0;
    this.redoButton.disabled = history.redo.length === 0;
    this.undoButton.title = historyTitle('Undo', history.undo[0]);
    this.redoButton.title = historyTitle('Redo', history.redo[0]);
  }

  // --- Generation.

  private watch(job: GenerationJob, label: string, done: (job: GenerationJob) => void): void {
    this.jobs.set(job.id, job);
    if (job.state === 'succeeded') {
      done(job);
      return;
    }
    this.watched.set(job.id, { id: job.id, label, done });
    this.timer ??= setInterval(() => this.poll(), POLL_MS);
    this.renderJobs();
  }

  private poll(): void {
    if (this.watched.size === 0) {
      if (this.timer !== null) clearInterval(this.timer);
      this.timer = null;
      return;
    }
    for (const watch of [...this.watched.values()]) {
      this.assetCall({ action: 'status', job: watch.id }, (result) => {
        const job = result as GenerationJob;
        this.jobs.set(job.id, job);
        if (job.state === 'succeeded' || job.state === 'failed' || job.state === 'cancelled') {
          this.watched.delete(job.id);
          if (job.state === 'succeeded') watch.done(job);
          else this.say(job.state === 'failed' ? `${watch.label} failed. ${job.error?.code}: ${job.error?.message}` : `${watch.label} was cancelled.`);
        }
        this.renderJobs();
      }, () => this.watched.delete(watch.id));
    }
  }

  private submit(request: GenerationRequest, label: string, done: (job: GenerationJob) => void): void {
    this.say(`${label}: queued.`);
    this.assetCall({ action: 'generate', request }, (result) => this.watch(result as GenerationJob, label, done));
  }

  private makePicture(): void {
    const prompt = this.inputs.prompt.value.trim();
    if (!prompt) return this.say('Describe the thing to make first.');
    this.reference = null;
    this.submit({ assetId: `reference.${slugOf(prompt)}`, category: 'image', provider: 'comfyui', prompt, seed: Math.floor(Math.random() * 2 ** 31) }, 'The picture', (job) => {
      this.reference = { sha256: job.result!.sha256, uri: job.result!.uri };
      this.say('Here is the picture. Make the 3D model from it, or make another picture.');
      this.renderOptions();
    });
  }

  private makeModel(): void {
    const reference = this.reference;
    const prompt = this.inputs.prompt.value.trim();
    if (!reference) return this.say('Make a picture first.');
    const target = this.target;
    const size = Number(this.inputs.modelSize.value);
    const assetId = `prop.${slugOf(prompt)}-${reference.sha256.slice(0, 6)}`;
    this.submit({ assetId, category: 'prop', provider: 'trellis', prompt, references: [reference.sha256], maxAttempts: 1 }, 'The 3D model', () => {
      if (!target) {
        this.say(`Made ${assetId}. Place it with Furnish.`);
        this.modelAsset = assetId;
        return;
      }
      this.change([{ op: 'place', asset: assetId, at: target, ...(size > 0 ? { size } : {}) }], `Made and placed ${assetId}.`, (outcome) => {
        this.selected = outcome.built?.[0] ?? null;
      });
    });
  }

  private makeTexture(): void {
    const prompt = this.inputs.texturePrompt.value.trim();
    if (!prompt) return this.say('Describe the surface first.');
    const name = this.inputs.textureName.value.trim() || prompt.slice(0, 40);
    const id = slugOf(name, 4);
    const tileSize = Number(this.inputs.tileSize.value) || 1;
    this.submit({ assetId: `texture.${id}`, category: 'texture', provider: 'comfyui', prompt, seed: Math.floor(Math.random() * 2 ** 31) }, 'The texture', (job) => {
      const material: SurfaceMaterial = { name, color: '#ffffff', texture: job.result!.assetId, tileSize };
      this.change([{ op: 'material', id, material }], `Added ${name} to the materials.`, () => {
        this.material = id;
      });
    });
  }

  // --- What the panel shows.

  private build(): void {
    const header = el('div', undefined, { class: 'row' });
    header.append(el('h2', 'World editor'), this.undoButton, this.redoButton);
    this.undoButton.disabled = true;
    this.redoButton.disabled = true;
    for (const [tool, label] of TOOLS) {
      this.toolRow.append(button(label, () => this.choose(tool), `tool-${tool}`));
    }
    const diffBox = el('details');
    diffBox.append(el('summary', 'Last change'), this.diff);
    this.root.append(header, this.toolRow, this.options, this.status, diffBox, el('h3', 'Generation jobs'), this.jobsList);
    this.choose('select');
  }

  private choose(tool: Tool): void {
    this.tool = tool;
    this.resetPointer();
    for (const node of this.toolRow.querySelectorAll('button')) node.setAttribute('aria-pressed', String(node.id === `tool-${tool}`));
    this.say(HINTS[tool]);
    this.renderOptions();
    if (tool === 'generate') this.showTarget();
    else this.showSelection();
  }

  private renderOptions(): void {
    const welcome = this.host.welcome();
    if (!welcome) return;
    const materials = Object.entries(welcome.materials);
    for (const [select, fallback] of [[this.inputs.outside, 'brick'], [this.inputs.inside, 'plaster'], [this.inputs.floor, 'wood-floor']] as const) {
      const current = select.value || fallback;
      select.replaceChildren(el('option', '(plain)', { value: '' }), ...materials.map(([id, material]) => el('option', material.name, { value: id })));
      select.value = materials.some(([id]) => id === current) ? current : '';
    }
    const parts: HTMLElement[] = [];
    switch (this.tool) {
      case 'room':
        parts.push(field('Outside', this.inputs.outside), field('Inside', this.inputs.inside), field('Floor', this.inputs.floor), field('Height (m)', this.inputs.height));
        break;
      case 'wall':
        parts.push(field('Left side', this.inputs.outside), field('Right side', this.inputs.inside), field('Height (m)', this.inputs.height));
        break;
      case 'floor':
        parts.push(field('Material', this.inputs.floor));
        break;
      case 'paint': {
        const list = el('div', undefined, { class: 'swatches' });
        for (const [id, material] of materials) list.append(this.swatch(id, material, welcome));
        parts.push(list);
        break;
      }
      case 'furnish': {
        const list = el('div', undefined, { id: 'furnish-models' });
        this.renderFurnishList(list);
        const turn = el('div', undefined, { class: 'row' });
        turn.append(el('span', `Turned ${Math.round((this.yaw * 180) / Math.PI)}°`), button('Turn 90°', () => {
          this.yaw = (this.yaw + Math.PI / 2) % (Math.PI * 2);
          this.renderOptions();
        }, 'furnish-turn'));
        parts.push(this.inputs.furnishSearch, list, field('Longest side (m, blank keeps its size)', this.inputs.size), turn);
        break;
      }
      case 'generate':
        parts.push(...this.generateOptions(welcome));
        break;
      case 'select':
        parts.push(...this.selectOptions(welcome));
        break;
      default:
        break;
    }
    this.options.replaceChildren(...parts);
  }

  /** The models, in their library categories, each with its picture once drawn. */
  private renderFurnishList(list = document.getElementById('furnish-models')): void {
    const welcome = this.host.welcome();
    if (!welcome || !list) return;
    const models = welcome.assets
      .filter((candidate) => candidate.kind === 'glb' && candidate.model && matchesText(candidate, this.inputs.furnishSearch.value))
      .sort((a, b) => categoryOf(a).localeCompare(categoryOf(b)) || labelOf(a).localeCompare(labelOf(b), undefined, { numeric: true }));
    const groups = new Map<string, AssetEntry[]>();
    for (const asset of models) groups.set(categoryOf(asset), [...(groups.get(categoryOf(asset)) ?? []), asset]);
    const searching = this.inputs.furnishSearch.value.trim() !== '';
    const parts: HTMLElement[] = [];
    for (const [category, members] of groups) {
      const open = searching || !this.folded.has(category) || members.some((asset) => asset.id === this.modelAsset);
      const heading = button(`${open ? '▾' : '▸'} ${category.split('/').join(' › ')} (${members.length})`, () => {
        if (open) this.folded.add(category);
        else this.folded.delete(category);
        this.renderFurnishList();
      });
      heading.className = 'group';
      heading.setAttribute('aria-expanded', String(open));
      parts.push(heading);
      if (!open) continue;
      const tiles = el('div', undefined, { class: 'tiles' });
      for (const asset of members) {
        const choose = button('', () => {
          this.modelAsset = asset.id;
          this.renderFurnishList();
        });
        choose.title = asset.id;
        choose.setAttribute('aria-pressed', String(asset.id === this.modelAsset));
        choose.dataset['asset'] = asset.id;
        const picture = el('i');
        const ready = thumbnails.ready(asset, welcome.assetBase);
        if (ready) picture.style.backgroundImage = `url("${ready}")`;
        else void thumbnails.draw(asset, welcome.assetBase).then((url) => {
          if (url) picture.style.backgroundImage = `url("${url}")`;
        });
        choose.append(picture, el('span', labelOf(asset)));
        tiles.append(choose);
      }
      parts.push(tiles);
    }
    if (parts.length === 0) parts.push(el('p', searching ? 'No model matches.' : 'No models yet. Generate one, or import one in Assets (F6).', { class: 'note' }));
    list.replaceChildren(...parts);
  }

  private swatch(id: string, material: SurfaceMaterial, welcome: Welcome): HTMLButtonElement {
    const node = button(material.name, () => {
      this.material = id;
      this.renderOptions();
    });
    node.dataset['material'] = id;
    node.setAttribute('aria-pressed', String(id === this.material));
    const texture = material.texture ? welcome.assets.find((asset) => asset.id === material.texture) : undefined;
    const chip = el('i');
    chip.style.background = texture ? `url("${welcome.assetBase}${texture.uri}") center / cover` : material.color;
    node.prepend(chip);
    return node;
  }

  private generateOptions(welcome: Welcome): HTMLElement[] {
    const furniture = el('section', undefined, { 'aria-label': 'Furniture' });
    const where = this.target ? `Goes at ${this.target[0]}, ${this.target[2]}.` : 'Click the floor to choose where it goes.';
    const picture = el('div', undefined, { class: 'row' });
    picture.append(button(this.reference ? 'Make another picture' : 'Make picture', () => this.makePicture(), 'generate-picture'));
    const make = button('Make 3D model', () => this.makeModel(), 'generate-model');
    make.disabled = !this.reference;
    picture.append(make);
    furniture.append(el('h3', 'Furniture or a prop'), el('p', where), field('Describe it', this.inputs.prompt), field('Longest side (m)', this.inputs.modelSize), picture);
    if (this.reference) furniture.append(el('img', undefined, { id: 'generate-reference', src: `${welcome.assetBase}${this.reference.uri}`, alt: 'The picture the model will be made from' }));
    furniture.append(el('p', 'The picture takes about half a minute once ComfyUI is warm. The model takes about ten minutes, and needs most of the GPU and about 16 GB of free memory.', { class: 'note' }));

    const texture = el('section', undefined, { 'aria-label': 'Texture' });
    texture.append(el('h3', 'A wall or floor texture'), field('Describe it', this.inputs.texturePrompt), field('Name', this.inputs.textureName), field('One tile covers (m)', this.inputs.tileSize), button('Make texture', () => this.makeTexture(), 'generate-texture'));
    return [furniture, texture];
  }

  private selectOptions(welcome: Welcome): HTMLElement[] {
    if (!this.selected) return [];
    const id = this.selected;
    const model = welcome.scene.models.find((candidate) => candidate.id === id);
    const row = el('div', undefined, { class: 'row' });
    row.append(el('strong', id), button('Delete', () => {
      this.selected = null;
      this.change([{ op: 'remove', id }], `Deleted ${id}.`);
    }, 'select-delete'));
    if (model) {
      row.append(button('Turn 90°', () => this.change([{ op: 'move', id, yaw: ((model.yaw ?? 0) + Math.PI / 2) % (Math.PI * 2) }], 'Turned.'), 'select-turn'));
      row.append(button('Move', () => {
        this.moving = true;
        this.say(`Click where ${id} should go.`);
      }, 'select-move'));
    }
    const kind = model ? `a model of ${model.asset}` : this.wall(id) ? 'a wall' : 'a floor or ceiling';
    return [row, el('p', `Selected ${kind}.`)];
  }

  private renderJobs(): void {
    const recent = [...this.jobs.values()].slice(-6).reverse();
    this.jobsList.replaceChildren(...recent.map((job) => {
      const row = el('li');
      row.dataset['job'] = job.id;
      const percent = Math.round(job.progress * 100);
      row.append(el('span', `${job.request.assetId}: ${job.state}${job.state === 'running' ? ` ${percent}%${job.stage ? `, ${job.stage}` : ''}` : ''}`));
      if (job.state === 'running' || job.state === 'queued') {
        const meter = el('meter', undefined, { min: '0', max: '1', value: String(job.progress) });
        row.append(meter, button('Cancel', () => this.assetCall({ action: 'cancel', job: job.id }, () => this.say('Cancelling…'))));
      } else if (job.error) {
        row.append(el('small', `${job.error.code}: ${job.error.message}`));
      }
      return row;
    }));
    if (recent.length === 0) this.jobsList.append(el('li', 'None yet.'));
  }

  // --- Small helpers.

  private say(text: string): void {
    this.status.textContent = text;
  }

  private resetPointer(): void {
    this.firstPoint = null;
    this.moving = false;
  }

  private height(): number {
    return Number(this.inputs.height.value) > 0 ? Number(this.inputs.height.value) : WALL_HEIGHT;
  }

  private shapeOp(from: [number, number], to: [number, number]): BuildOp {
    const outside = this.inputs.outside.value;
    const inside = this.inputs.inside.value;
    const floor = this.inputs.floor.value;
    const height = this.height();
    const tall = height !== WALL_HEIGHT ? { height } : {};
    if (this.tool === 'wall') {
      return { op: 'wall', from, to, ...tall, ...(outside || inside ? { materials: { ...(outside ? { left: outside } : {}), ...(inside ? { right: inside } : {}) } } : {}) };
    }
    if (this.tool === 'floor') {
      return { op: 'floor', points: [[from[0], from[1]], [to[0], from[1]], [to[0], to[1]], [from[0], to[1]]], ...(floor ? { material: floor } : {}) };
    }
    return { op: 'room', min: from, max: to, ...tall, ...(outside ? { outside } : {}), ...(inside ? { inside, ceiling: inside } : {}), ...(floor ? { floor } : {}) };
  }

  private wall(id: string): Wall | undefined {
    return this.host.welcome()?.scene.structures.walls.find((wall) => wall.id === id);
  }

  private paintable(id: string): boolean {
    const structures = this.host.welcome()?.scene.structures;
    return !!this.wall(id) || !!structures?.floors?.some((floor) => floor.id === id) || !!structures?.ceilings?.some((ceiling) => ceiling.id === id);
  }

  private exists(id: string): boolean {
    return this.paintable(id) || !!this.host.welcome()?.scene.models.some((model) => model.id === id);
  }

  /** Things stand on a floor where one was clicked, and on the ground elsewhere. */
  private floorAt(id: string | undefined): number {
    return id && this.host.welcome()?.scene.structures.floors?.some((floor) => floor.id === id) ? FLOOR_Y : 0;
  }

  private volumes() {
    const welcome = this.host.welcome();
    if (!welcome) return [];
    return modelVolumes(welcome.scene.models, new Map<string, AssetEntry>(welcome.assets.map((asset) => [asset.id, asset])));
  }

  private showSelection(): void {
    if (!this.open || this.tool === 'generate') return;
    const volume = this.volumes().find((candidate) => candidate.id === this.selected);
    const wall = this.selected ? this.wall(this.selected) : undefined;
    if (volume) this.host.stage.setDebugSelection({ center: [volume.position[0], volume.position[1] + volume.height / 2, volume.position[2]], halfExtents: [volume.radius, volume.height / 2, volume.radius] });
    else if (wall) this.host.stage.setDebugSelection(outlineBox(wall.from, wall.to, wall.height ?? WALL_HEIGHT, (wall.thickness ?? 0.15) + 0.04));
    else this.host.stage.setDebugSelection(null);
  }

  private showTarget(): void {
    const at = this.target;
    this.host.stage.setDebugSelection(at ? { center: [at[0], at[1] + 0.05, at[2]], halfExtents: [0.25, 0.05, 0.25] } : null);
  }
}
