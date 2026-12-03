import {
  categoryOf,
  labelOf,
  type AssetEntry,
  type AssetResult,
  type BuildOp,
  type EditCall,
  type EditOutcome,
  type EditResult,
  type SurfaceMaterial,
  type Vec3,
  type Wall,
  type Welcome,
} from '@yuri3d/schema';
import { FLOOR_Y, WALL_HEIGHT, alongWall, wallSideAt } from '@yuri3d/structures';
import type { EditorViewBridge } from '@yuri3d/view';
import { historyTitle, matchesText, modelVolumes, outlineBox, slugOf, snapPoint, wallEnd } from './model.ts';

export { GRID, historyTitle, matchesText, modelVolumes, outlineBox, slugOf, snap, snapPoint, wallEnd } from './model.ts';

const POLL_MS = 1000;

export type EditorTool = 'select' | 'room' | 'wall' | 'door' | 'window' | 'floor' | 'paint' | 'furnish' | 'generate';

export interface EditorAssetJob {
  id: string;
  assetId: string;
  category: 'image' | 'texture' | 'prop';
  provider: string;
  state: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';
  progress: number;
  stage?: string;
  result?: { assetId: string; sha256: string; uri: string };
  error?: { code: string; message: string };
}

export interface EditorAssetRequest {
  assetId: string;
  category: 'image' | 'texture' | 'prop';
  provider: 'auto' | 'comfyui' | 'forge' | 'trellis';
  prompt: string;
  seed?: number;
  references?: string[];
  size?: number;
}

/** Whether the host can run each kind of generation, and why not when it cannot (SPEC §40.10). */
export interface EditorProviderStatus {
  model: { ready: boolean; reason?: string };
}

export interface EditorAssetApi {
  submit(request: EditorAssetRequest): Promise<EditorAssetJob>;
  /** Optional: lets the panel disable a generator the host cannot run, instead of failing a job. */
  providers?(): Promise<EditorProviderStatus>;
  list(): Promise<EditorAssetJob[]>;
  status(jobId: string): Promise<EditorAssetJob>;
  cancel(jobId: string): Promise<EditorAssetJob>;
}

export interface MountWorldEditorOptions {
  /** Host-side asset generation API (routed through YuriOS ParkGate, SPEC §40.10). */
  assetApi?: EditorAssetApi;
  onToggle?: (open: boolean) => void;
  onStatus?: (message: string) => void;
}

export interface WorldEditorHandle {
  readonly open: boolean;
  setOpen(open: boolean): void;
  toggle(): void;
  furnishWith(assetId: string): void;
  dispose(): void;
}

const TOOLS: [EditorTool, string][] = [
  ['select', 'Select'],
  ['room', 'Room'],
  ['wall', 'Wall'],
  ['door', 'Door'],
  ['window', 'Window'],
  ['floor', 'Floor'],
  ['paint', 'Paint'],
  ['furnish', 'Furnish'],
  ['generate', 'Generate'],
];

const HINTS: Record<EditorTool, string> = {
  select: 'Click a wall, floor or model to select it.',
  room: 'Click one corner of the room, then the opposite corner.',
  wall: 'Click where the wall starts, then where it ends. Walls snap to 0.5m.',
  door: 'Click a wall where the door should go.',
  window: 'Click a wall where the window should go.',
  floor: 'Click one corner of the floor, then the opposite corner.',
  paint: 'Choose a material, then click a wall side, floor or ceiling.',
  furnish: 'Choose a model, then click the floor where it goes.',
  generate: 'Click the floor where a new prop goes, describe it, and generate.',
};

const el = <K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  attributes: Record<string, string> = {},
): HTMLElementTagNameMap[K] => {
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
  const node = el('label', undefined, { class: 'we-field' });
  node.append(el('span', label), input);
  return node;
};

const numberInput = (id: string, value: string, step = '0.1'): HTMLInputElement =>
  el('input', undefined, { id, type: 'number', value, step, min: '0' });

interface JobWatch {
  id: string;
  label: string;
  done(job: EditorAssetJob): void;
}

/**
 * Mounts the live world editor into `container` (SPEC §40.10).
 *
 * All scene edits go through `@yuri3d/authoring` transactions on `world-host` with undo/redo,
 * applied at safe simulation ticks. Asset generation routes through `options.assetApi`
 * (YuriOS's ParkGate-guarded ComfyUI / Forge / TRELLIS endpoints) when supplied.
 */
export function mountWorldEditor(
  container: HTMLElement,
  bridge: EditorViewBridge,
  options: MountWorldEditorOptions = {},
): WorldEditorHandle {
  const root = el('div', undefined, { class: 'we-shell' });
  const toolRow = el('div', undefined, { class: 'we-tools', role: 'toolbar', 'aria-label': 'Editor tools' });
  const optionsBox = el('div', undefined, { class: 'we-options' });
  const statusEl = el('p', '', { class: 'we-status', role: 'status' });
  const diffEl = el('pre', '', { class: 'we-diff' });
  const jobsList = el('ul', undefined, { class: 'we-jobs' });

  let isOpen = false;
  let disposed = false;
  let tool: EditorTool = 'select';
  let firstPoint: [number, number] | null = null;
  let selected: string | null = null;
  let moving = false;
  let material: string | null = null;
  let modelAsset: string | null = null;
  let yaw = 0;
  let target: Vec3 | null = null;
  let reference: { sha256: string; uri: string; assetId: string } | null = null;
  /** `null` until the host has said; a generator is offered until it says otherwise. */
  let providerStatus: EditorProviderStatus | null = null;
  let counter = 0;
  const editReplies = new Map<string, (result: EditResult) => void>();
  const assetReplies = new Map<string, (result: AssetResult) => void>();
  const watched = new Map<string, JobWatch>();
  const jobs = new Map<string, EditorAssetJob>();
  const folded = new Set<string>();
  let pollTimer: ReturnType<typeof setInterval> | null = null;

  const inputs = {
    height: numberInput('we-height', String(WALL_HEIGHT)),
    outside: el('select', undefined, { id: 'we-outside' }),
    inside: el('select', undefined, { id: 'we-inside' }),
    floor: el('select', undefined, { id: 'we-floor' }),
    size: numberInput('we-size', ''),
    provider: el('select', undefined, { id: 'we-provider' }),
    prompt: el('textarea', undefined, {
      id: 'we-prompt',
      rows: '2',
      placeholder: 'A warm oak bookshelf with paperbacks',
    }),
    modelSize: numberInput('we-model-size', '1.8'),
    texturePrompt: el('textarea', undefined, {
      id: 'we-texture-prompt',
      rows: '2',
      placeholder: 'Pale sage plaster with fine grain',
    }),
    textureName: el('input', undefined, { id: 'we-texture-name', type: 'text', placeholder: 'Sage plaster' }),
    tileSize: numberInput('we-tile-size', '1.5'),
    furnishSearch: el('input', undefined, { id: 'we-furnish-search', type: 'search', placeholder: 'Search models' }),
  };

  for (const [val, label] of [
    ['auto', 'Auto (ComfyUI -> Forge fallback)'],
    ['comfyui', 'ComfyUI (house setting)'],
    ['forge', 'Built-in YuriOS Forge'],
  ] as const) {
    inputs.provider.append(el('option', label, { value: val }));
  }

  const say = (text: string): void => {
    statusEl.textContent = text;
    options.onStatus?.(text);
  };

  const resetPointer = (): void => {
    firstPoint = null;
    moving = false;
  };

  const heightVal = (): number => (Number(inputs.height.value) > 0 ? Number(inputs.height.value) : WALL_HEIGHT);

  const wallById = (id: string): Wall | undefined =>
    bridge.welcome()?.scene.structures.walls.find((candidate) => candidate.id === id);

  const paintable = (id: string): boolean => {
    const structures = bridge.welcome()?.scene.structures;
    return (
      Boolean(wallById(id)) ||
      Boolean(structures?.floors?.some((f) => f.id === id)) ||
      Boolean(structures?.ceilings?.some((c) => c.id === id))
    );
  };

  const exists = (id: string): boolean =>
    paintable(id) || Boolean(bridge.welcome()?.scene.models.some((m) => m.id === id));

  const floorAt = (id: string | undefined): number =>
    id && bridge.welcome()?.scene.structures.floors?.some((f) => f.id === id) ? FLOOR_Y : 0;

  const volumes = () => {
    const welcome = bridge.welcome();
    if (!welcome) return [];
    return modelVolumes(welcome.scene.models, new Map<string, AssetEntry>(welcome.assets.map((a) => [a.id, a])));
  };

  const showSelection = (): void => {
    if (!isOpen || tool === 'generate') return;
    const volume = volumes().find((candidate) => candidate.id === selected);
    const wall = selected ? wallById(selected) : undefined;
    if (volume) {
      bridge.setDebugSelection({
        center: [volume.position[0], volume.position[1] + volume.height / 2, volume.position[2]],
        halfExtents: [volume.radius, volume.height / 2, volume.radius],
      });
    } else if (wall) {
      bridge.setDebugSelection(outlineBox(wall.from, wall.to, wall.height ?? WALL_HEIGHT, (wall.thickness ?? 0.15) + 0.04));
    } else {
      bridge.setDebugSelection(null);
    }
  };

  const showTarget = (): void => {
    const at = target;
    bridge.setDebugSelection(at ? { center: [at[0], at[1] + 0.05, at[2]], halfExtents: [0.25, 0.05, 0.25] } : null);
  };

  const undoButton = button('Undo', () => runEdit({ action: 'undo' }, 'Undone.'), 'we-undo');
  const redoButton = button('Redo', () => runEdit({ action: 'redo' }, 'Redone.'), 'we-redo');
  const closeButton = button('Done', () => setOpen(false), 'we-close');
  undoButton.disabled = true;
  redoButton.disabled = true;

  const showHistory = ({ history }: EditOutcome): void => {
    undoButton.disabled = history.undo.length === 0;
    redoButton.disabled = history.redo.length === 0;
    undoButton.title = historyTitle('Undo', history.undo[0]);
    redoButton.title = historyTitle('Redo', history.redo[0]);
  };

  const edit = (
    call: EditCall,
    done: (outcome: EditOutcome) => void,
    failed: (message: string) => void = (message) => say(`Not changed. ${message}`),
  ): void => {
    const id = `edit-${++counter}`;
    editReplies.set(id, (result) => {
      if (result.ok) {
        showHistory(result.outcome);
        done(result.outcome);
      } else {
        failed(`${result.code}: ${result.message}`);
      }
    });
    bridge.send({ type: 'edit.request', id, call });
  };

  const change = (build: BuildOp[], success: string, after?: (outcome: EditOutcome) => void): void => {
    say('Applying edit…');
    edit({ action: 'apply', build }, (outcome) => {
      say(outcome.changes?.length ? `${success} Undo takes it back.` : 'No change.');
      if (outcome.warnings?.length) say(`${statusEl.textContent} Warning: ${outcome.warnings.join(' ')}`);
      diffEl.textContent = (outcome.changes ?? []).map((item) => item.diff).join('\n');
      after?.(outcome);
    });
  };

  const runEdit = (call: EditCall, success: string): void => {
    edit(call, (outcome) => {
      say(success);
      diffEl.textContent = (outcome.changes ?? []).map((item) => item.diff).join('\n');
    });
  };

  const shapeOp = (from: [number, number], to: [number, number]): BuildOp => {
    const outside = inputs.outside.value;
    const inside = inputs.inside.value;
    const floorMat = inputs.floor.value;
    const h = heightVal();
    const tall = h !== WALL_HEIGHT ? { height: h } : {};
    if (tool === 'wall') {
      return {
        op: 'wall',
        from,
        to,
        ...tall,
        ...(outside || inside ? { materials: { ...(outside ? { left: outside } : {}), ...(inside ? { right: inside } : {}) } } : {}),
      };
    }
    if (tool === 'floor') {
      return {
        op: 'floor',
        points: [[from[0], from[1]], [to[0], from[1]], [to[0], to[1]], [from[0], to[1]]],
        ...(floorMat ? { material: floorMat } : {}),
      };
    }
    return {
      op: 'room',
      min: from,
      max: to,
      ...tall,
      ...(outside ? { outside } : {}),
      ...(inside ? { inside, ceiling: inside } : {}),
      ...(floorMat ? { floor: floorMat } : {}),
    };
  };

  // --- Asset generation (via YuriOS ParkGate API or standalone view socket) ---

  const renderJobs = (): void => {
    const recent = [...jobs.values()].slice(-6).reverse();
    jobsList.replaceChildren(
      ...recent.map((job) => {
        const row = el('li');
        row.dataset['job'] = job.id;
        const pct = Math.round((job.progress || 0) * 100);
        const stateText =
          job.state === 'running'
            ? `running ${pct}%${job.stage ? ` (${job.stage})` : ''}`
            : job.state;
        row.append(el('span', `${job.assetId} [${job.provider}]: ${stateText}`));
        if (job.state === 'running' || job.state === 'queued') {
          row.append(
            el('meter', undefined, { min: '0', max: '1', value: String(job.progress || 0) }),
            button('Cancel', () => {
              if (options.assetApi) {
                void options.assetApi.cancel(job.id).then((updated) => {
                  jobs.set(updated.id, updated);
                  renderJobs();
                });
              } else {
                const id = `asset-${++counter}`;
                bridge.send({ type: 'asset.request', id, call: { action: 'cancel', job: job.id } });
              }
              say('Cancelling job…');
            }),
          );
        } else if (job.error) {
          row.append(el('small', `${job.error.code}: ${job.error.message}`));
        }
        return row;
      }),
    );
    if (recent.length === 0) jobsList.append(el('li', 'No asset jobs yet.'));
  };

  const stopPollingIfIdle = (): void => {
    if (watched.size === 0 && pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const pollJobs = (): void => {
    if (watched.size === 0 || disposed) {
      stopPollingIfIdle();
      return;
    }
    for (const watch of [...watched.values()]) {
      if (options.assetApi) {
        void options.assetApi
          .status(watch.id)
          .then((job) => {
            jobs.set(job.id, job);
            if (job.state === 'succeeded' || job.state === 'failed' || job.state === 'cancelled') {
              watched.delete(watch.id);
              if (job.state === 'succeeded') watch.done(job);
              else if (job.state === 'failed') say(`${watch.label} failed: ${job.error?.code ?? 'ERROR'}: ${job.error?.message ?? 'failed'}`);
              else say(`${watch.label} cancelled.`);
            }
            renderJobs();
            stopPollingIfIdle();
          })
          .catch(() => {
            watched.delete(watch.id);
            stopPollingIfIdle();
          });
      } else {
        const id = `asset-${++counter}`;
        assetReplies.set(id, (res) => {
          if (!res.ok) {
            watched.delete(watch.id);
            return;
          }
          const raw = res.result as {
            id: string;
            request: { assetId: string; category: 'image' | 'texture' | 'prop'; provider: string };
            state: EditorAssetJob['state'];
            progress: number;
            stage?: string;
            result?: { assetId: string; sha256: string; uri: string };
            error?: { code: string; message: string };
          };
          const job: EditorAssetJob = {
            id: raw.id,
            assetId: raw.request.assetId,
            category: raw.request.category,
            provider: raw.request.provider,
            state: raw.state,
            progress: raw.progress,
            ...(raw.stage ? { stage: raw.stage } : {}),
            ...(raw.result ? { result: raw.result } : {}),
            ...(raw.error ? { error: raw.error } : {}),
          };
          jobs.set(job.id, job);
          if (job.state === 'succeeded' || job.state === 'failed' || job.state === 'cancelled') {
            watched.delete(watch.id);
            if (job.state === 'succeeded') watch.done(job);
            else say(`${watch.label} ${job.state}. ${job.error?.message ?? ''}`);
          }
          renderJobs();
          stopPollingIfIdle();
        });
        bridge.send({ type: 'asset.request', id, call: { action: 'status', job: watch.id } });
      }
    }
  };

  const watchJob = (job: EditorAssetJob, label: string, done: (job: EditorAssetJob) => void): void => {
    jobs.set(job.id, job);
    if (job.state === 'succeeded') {
      done(job);
      renderJobs();
      return;
    }
    if (job.state === 'failed') {
      say(`${label} failed: ${job.error?.code ?? 'ERROR'}: ${job.error?.message ?? 'failed'}`);
      renderJobs();
      return;
    }
    watched.set(job.id, { id: job.id, label, done });
    pollTimer ??= setInterval(pollJobs, POLL_MS);
    renderJobs();
  };

  const submitAsset = (request: EditorAssetRequest, label: string, done: (job: EditorAssetJob) => void): void => {
    say(`${label}: queued…`);
    if (options.assetApi) {
      void options.assetApi
        .submit(request)
        .then((job) => watchJob(job, label, done))
        .catch((err: unknown) => {
          say(`${label} failed: ${err instanceof Error ? err.message : String(err)}`);
        });
      return;
    }
    const id = `asset-${++counter}`;
    assetReplies.set(id, (res) => {
      if (!res.ok) {
        say(`${label} failed: ${res.code}: ${res.message}`);
        return;
      }
      const raw = res.result as {
        id: string;
        state: EditorAssetJob['state'];
        progress: number;
        result?: { assetId: string; sha256: string; uri: string };
        error?: { code: string; message: string };
      };
      watchJob(
        {
          id: raw.id,
          assetId: request.assetId,
          category: request.category,
          provider: request.provider,
          state: raw.state,
          progress: raw.progress,
          ...(raw.result ? { result: raw.result } : {}),
          ...(raw.error ? { error: raw.error } : {}),
        },
        label,
        done,
      );
    });
    bridge.send({
      type: 'asset.request',
      id,
      call: {
        action: 'generate',
        request: {
          assetId: request.assetId,
          category: request.category,
          provider: request.provider === 'auto' ? 'comfyui' : request.provider,
          prompt: request.prompt,
          ...(request.seed !== undefined ? { seed: request.seed } : {}),
          ...(request.references?.length ? { references: request.references } : {}),
        },
      },
    });
  };

  const selectedProvider = (): 'auto' | 'comfyui' | 'forge' => {
    const value = inputs.provider.value;
    if (value === 'comfyui' || value === 'forge') return value;
    return 'auto';
  };

  const makePicture = (): void => {
    const prompt = inputs.prompt.value.trim();
    if (!prompt) {
      say('Describe the prop first.');
      return;
    }
    reference = null;
    submitAsset(
      {
        assetId: `reference.${slugOf(prompt)}`,
        category: 'image',
        provider: selectedProvider(),
        prompt,
        seed: Math.floor(Math.random() * 2 ** 31),
      },
      'Reference picture',
      (job) => {
        if (!job.result) return;
        reference = { sha256: job.result.sha256, uri: job.result.uri, assetId: job.result.assetId };
        say('Reference ready. Generate the 3D model with TRELLIS, or try another picture.');
        renderOptions();
      },
    );
  };

  const makeModel = (): void => {
    if (providerStatus && !providerStatus.model.ready) {
      say(providerStatus.model.reason ?? '3D model generation is not available on this host.');
      return;
    }
    const prompt = inputs.prompt.value.trim();
    if (!reference && !prompt) {
      say('Describe the prop or generate a reference picture first.');
      return;
    }
    const ref = reference;
    const placeAt = target;
    const size = Number(inputs.modelSize.value);
    const suffix = ref ? ref.sha256.slice(0, 6) : Math.floor(Math.random() * 0xffffff).toString(16);
    const assetId = `prop.${slugOf(prompt || 'prop')}-${suffix}`;
    submitAsset(
      {
        assetId,
        category: 'prop',
        provider: 'trellis',
        prompt: prompt || assetId,
        ...(ref ? { references: [ref.sha256] } : {}),
      },
      '3D model (TRELLIS)',
      (job) => {
        const finalId = job.result?.assetId ?? assetId;
        if (!placeAt) {
          say(`Generated ${finalId}. Pick Furnish to place it.`);
          modelAsset = finalId;
          return;
        }
        change(
          [{ op: 'place', asset: finalId, at: placeAt, ...(size > 0 ? { size } : {}) }],
          `Generated and placed ${finalId}.`,
          (outcome) => {
            selected = outcome.built?.[0] ?? null;
          },
        );
      },
    );
  };

  const makeTexture = (): void => {
    const prompt = inputs.texturePrompt.value.trim();
    if (!prompt) {
      say('Describe the surface first.');
      return;
    }
    const name = inputs.textureName.value.trim() || prompt.slice(0, 40);
    const id = slugOf(name, 4);
    const tileSize = Number(inputs.tileSize.value) || 1.5;
    submitAsset(
      {
        assetId: `texture.${id}`,
        category: 'texture',
        provider: selectedProvider(),
        prompt,
        seed: Math.floor(Math.random() * 2 ** 31),
      },
      'Texture',
      (job) => {
        if (!job.result) return;
        const mat: SurfaceMaterial = { name, color: '#ffffff', texture: job.result.assetId, tileSize };
        change([{ op: 'material', id, material: mat }], `Added material ${name}.`, () => {
          material = id;
        });
      },
    );
  };

  // --- UI rendering ---

  const renderFurnishList = (list = root.querySelector<HTMLElement>('#we-furnish-models')): void => {
    const welcome = bridge.welcome();
    if (!welcome || !list) return;
    const models = welcome.assets
      .filter((candidate) => candidate.kind === 'glb' && candidate.model && matchesText(candidate, inputs.furnishSearch.value))
      .sort((a, b) => categoryOf(a).localeCompare(categoryOf(b)) || labelOf(a).localeCompare(labelOf(b), undefined, { numeric: true }));
    const groups = new Map<string, AssetEntry[]>();
    for (const asset of models) groups.set(categoryOf(asset), [...(groups.get(categoryOf(asset)) ?? []), asset]);
    const searching = inputs.furnishSearch.value.trim() !== '';
    const parts: HTMLElement[] = [];
    for (const [category, members] of groups) {
      const expanded = searching || !folded.has(category) || members.some((asset) => asset.id === modelAsset);
      const heading = button(`${expanded ? '▾' : '▸'} ${category.split('/').join(' › ')} (${members.length})`, () => {
        if (expanded) folded.add(category);
        else folded.delete(category);
        renderFurnishList();
      });
      heading.className = 'we-group';
      heading.setAttribute('aria-expanded', String(expanded));
      parts.push(heading);
      if (!expanded) continue;
      const tiles = el('div', undefined, { class: 'we-tiles' });
      for (const asset of members) {
        const choose = button(labelOf(asset), () => {
          modelAsset = asset.id;
          renderFurnishList();
        });
        choose.title = asset.id;
        choose.setAttribute('aria-pressed', String(asset.id === modelAsset));
        choose.dataset['asset'] = asset.id;
        tiles.append(choose);
      }
      parts.push(tiles);
    }
    if (parts.length === 0) parts.push(el('p', searching ? 'No model matches.' : 'No GLB models in manifest.', { class: 'we-note' }));
    list.replaceChildren(...parts);
  };

  const swatch = (id: string, mat: SurfaceMaterial, welcome: Welcome): HTMLButtonElement => {
    const node = button(mat.name, () => {
      material = id;
      renderOptions();
    });
    node.className = 'we-swatch';
    node.dataset['material'] = id;
    node.setAttribute('aria-pressed', String(id === material));
    const tex = mat.texture ? welcome.assets.find((a) => a.id === mat.texture) : undefined;
    const chip = el('i');
    chip.style.background = tex ? `url("${welcome.assetBase}${tex.uri}") center / cover` : mat.color;
    node.prepend(chip);
    return node;
  };

  const selectOptions = (welcome: Welcome): HTMLElement[] => {
    if (!selected) return [];
    const id = selected;
    const model = welcome.scene.models.find((candidate) => candidate.id === id);
    const row = el('div', undefined, { class: 'we-row' });
    row.append(
      el('strong', id),
      button(
        'Delete',
        () => {
          selected = null;
          change([{ op: 'remove', id }], `Deleted ${id}.`);
        },
        'we-select-delete',
      ),
    );
    if (model) {
      row.append(
        button(
          'Turn 90°',
          () => change([{ op: 'move', id, yaw: ((model.yaw ?? 0) + Math.PI / 2) % (Math.PI * 2) }], 'Turned.'),
          'we-select-turn',
        ),
        button(
          'Move',
          () => {
            moving = true;
            say(`Click where ${id} should go.`);
          },
          'we-select-move',
        ),
      );
    }
    const kind = model ? `a model (${model.asset})` : wallById(id) ? 'a wall' : 'a floor or ceiling';
    return [row, el('p', `Selected ${kind}.`, { class: 'we-note' })];
  };

  const generateOptions = (welcome: Welcome): HTMLElement[] => {
    const providerRow = field('Image provider', inputs.provider);
    const furniture = el('section', undefined, { class: 'we-section', 'aria-label': 'Generate prop' });
    const where = target ? `Placement: ${target[0]}, ${target[2]}.` : 'Click the floor to pick placement (optional).';
    const actionRow = el('div', undefined, { class: 'we-row' });
    actionRow.append(button(reference ? 'New picture' : 'Make picture', makePicture, 'we-gen-picture'));
    const modelButton = button('Make 3D model (TRELLIS)', makeModel, 'we-gen-model');
    const modelBlocked = providerStatus !== null && !providerStatus.model.ready;
    if (modelBlocked) {
      modelButton.disabled = true;
      modelButton.title = providerStatus?.model.reason ?? '3D model generation is not available on this host.';
    }
    actionRow.append(modelButton);
    furniture.append(
      el('h3', 'Furniture / Prop'),
      el('p', where, { class: 'we-note' }),
      field('Describe it', inputs.prompt),
      field('Longest side (m)', inputs.modelSize),
      actionRow,
    );
    if (modelBlocked) {
      furniture.append(el('p', providerStatus?.model.reason ?? '3D model generation is not available on this host.', { class: 'we-note', id: 'we-gen-model-note' }));
    }
    if (reference) {
      furniture.append(
        el('img', undefined, {
          class: 'we-ref-preview',
          src: `${welcome.assetBase}${reference.uri}`,
          alt: 'Reference image for 3D generation',
        }),
      );
    }

    const texture = el('section', undefined, { class: 'we-section', 'aria-label': 'Generate texture' });
    texture.append(
      el('h3', 'Wall / Floor Texture'),
      field('Describe it', inputs.texturePrompt),
      field('Material name', inputs.textureName),
      field('Tile size (m)', inputs.tileSize),
      button('Make texture', makeTexture, 'we-gen-texture'),
    );
    return [providerRow, furniture, texture];
  };

  const renderOptions = (): void => {
    const welcome = bridge.welcome();
    if (!welcome) return;
    const materials = Object.entries(welcome.materials);
    for (const [select, fallback] of [
      [inputs.outside, 'brick'],
      [inputs.inside, 'plaster'],
      [inputs.floor, 'wood-floor'],
    ] as const) {
      const current = select.value || fallback;
      select.replaceChildren(
        el('option', '(plain)', { value: '' }),
        ...materials.map(([id, mat]) => el('option', mat.name, { value: id })),
      );
      select.value = materials.some(([id]) => id === current) ? current : '';
    }
    const parts: HTMLElement[] = [];
    switch (tool) {
      case 'room':
        parts.push(
          field('Outside', inputs.outside),
          field('Inside', inputs.inside),
          field('Floor', inputs.floor),
          field('Height (m)', inputs.height),
        );
        break;
      case 'wall':
        parts.push(field('Left side', inputs.outside), field('Right side', inputs.inside), field('Height (m)', inputs.height));
        break;
      case 'floor':
        parts.push(field('Material', inputs.floor));
        break;
      case 'paint': {
        const list = el('div', undefined, { class: 'we-swatches' });
        for (const [id, mat] of materials) list.append(swatch(id, mat, welcome));
        parts.push(list);
        break;
      }
      case 'furnish': {
        const list = el('div', undefined, { id: 'we-furnish-models', class: 'we-furnish-list' });
        renderFurnishList(list);
        const turn = el('div', undefined, { class: 'we-row' });
        turn.append(
          el('span', `Yaw ${Math.round((yaw * 180) / Math.PI)}°`),
          button(
            'Turn 90°',
            () => {
              yaw = (yaw + Math.PI / 2) % (Math.PI * 2);
              renderOptions();
            },
            'we-furnish-turn',
          ),
        );
        parts.push(inputs.furnishSearch, list, field('Longest side (m, optional)', inputs.size), turn);
        break;
      }
      case 'generate':
        parts.push(...generateOptions(welcome));
        break;
      case 'select':
        parts.push(...selectOptions(welcome));
        break;
      default:
        break;
    }
    optionsBox.replaceChildren(...parts);
  };

  const choose = (nextTool: EditorTool): void => {
    tool = nextTool;
    resetPointer();
    for (const btn of toolRow.querySelectorAll('button')) {
      btn.setAttribute('aria-pressed', String(btn.id === `we-tool-${nextTool}`));
    }
    say(HINTS[nextTool]);
    renderOptions();
    if (nextTool === 'generate') showTarget();
    else showSelection();
  };

  const handleClick = (ndcX: number, ndcY: number): boolean => {
    const welcome = bridge.welcome();
    if (!welcome || !isOpen) return false;
    const ground = bridge.groundPoint(ndcX, ndcY);
    const hit = bridge.pick(ndcX, ndcY, volumes());
    const wall = hit ? wallById(hit.id) : undefined;
    switch (tool) {
      case 'select':
        if (moving && selected && ground) {
          moving = false;
          change([{ op: 'move', id: selected, at: [ground[0], floorAt(hit?.id), ground[2]] }], 'Moved.');
          return true;
        }
        selected = hit && exists(hit.id) ? hit.id : null;
        renderOptions();
        showSelection();
        return true;
      case 'room':
      case 'wall':
      case 'floor': {
        if (!ground) return true;
        const point = snapPoint(ground[0], ground[2]);
        if (!firstPoint) {
          firstPoint = point;
          say(tool === 'wall' ? 'Click where the wall ends (Esc to cancel).' : 'Click the opposite corner (Esc to cancel).');
          return true;
        }
        const from = firstPoint;
        firstPoint = null;
        bridge.setDebugSelection(null);
        change([shapeOp(from, tool === 'wall' ? wallEnd(from, ground[0], ground[2]) : point)], 'Built.');
        return true;
      }
      case 'door':
      case 'window': {
        if (!wall || !hit) {
          say(`Click a wall to add a ${tool}.`);
          return true;
        }
        change([{ op: 'opening', wall: wall.id, kind: tool, at: alongWall(wall, [hit.point[0], hit.point[2]]) }], `Added ${tool}.`);
        return true;
      }
      case 'paint': {
        if (!material) {
          say('Choose a material first.');
          return true;
        }
        if (!hit || !paintable(hit.id)) {
          say('Click a wall, floor or ceiling to paint it.');
          return true;
        }
        const side = wall ? wallSideAt(wall, [hit.point[0], hit.point[2]]) : undefined;
        change([{ op: 'paint', target: hit.id, material, ...(side ? { side } : {}) }], 'Painted.');
        return true;
      }
      case 'furnish': {
        if (!modelAsset) {
          say('Choose a model first.');
          return true;
        }
        if (!ground) return true;
        const size = Number(inputs.size.value);
        change(
          [
            {
              op: 'place',
              asset: modelAsset,
              at: [ground[0], floorAt(hit?.id), ground[2]],
              ...(yaw ? { yaw } : {}),
              ...(size > 0 ? { size } : {}),
            },
          ],
          'Placed.',
        );
        return true;
      }
      case 'generate':
        if (!ground) return true;
        target = [Number(ground[0].toFixed(2)), floorAt(hit?.id), Number(ground[2].toFixed(2))];
        showTarget();
        renderOptions();
        return true;
    }
  };

  const handleHover = (ndcX: number, ndcY: number): void => {
    if (!firstPoint || !isOpen) return;
    const ground = bridge.groundPoint(ndcX, ndcY);
    if (!ground) return;
    const end = tool === 'wall' ? wallEnd(firstPoint, ground[0], ground[2]) : snapPoint(ground[0], ground[2]);
    bridge.setDebugSelection(
      tool === 'wall'
        ? outlineBox(firstPoint, end, heightVal())
        : outlineBox(firstPoint, end, tool === 'floor' ? 0.05 : heightVal(), 0),
    );
  };

  const attachHooks = (): void => {
    bridge.setInteractionHooks({
      onClick: handleClick,
      onHover: handleHover,
      onEditResult(result) {
        editReplies.get(result.id)?.(result);
        editReplies.delete(result.id);
      },
      onAssetResult(result) {
        assetReplies.get(result.id)?.(result);
        assetReplies.delete(result.id);
      },
      onWelcome() {
        if (selected && !exists(selected)) selected = null;
        if (isOpen) {
          renderOptions();
          showSelection();
        }
      },
      onCancel() {
        resetPointer();
        bridge.setDebugSelection(null);
        say(HINTS[tool]);
      },
      onKeyDown(event) {
        if (!(event.ctrlKey || event.metaKey) || event.code !== 'KeyZ') return false;
        if (event.shiftKey) runEdit({ action: 'redo' }, 'Redone.');
        else runEdit({ action: 'undo' }, 'Undone.');
        return true;
      },
    });
  };

  const setOpen = (next: boolean): void => {
    if (isOpen === next) return;
    isOpen = next;
    container.hidden = !isOpen;
    if (isOpen) {
      bridge.release();
      if (bridge.cameraMode() !== 'lifeSim' && bridge.welcome()?.scene.cameras.includes('lifeSim')) {
        bridge.setCamera('lifeSim');
      }
      attachHooks();
      edit({ action: 'history' }, () => {});
      if (options.assetApi) {
        void options.assetApi
          .list()
          .then((list) => {
            for (const item of list) jobs.set(item.id, item);
            renderJobs();
          })
          .catch(() => {});
        void options.assetApi
          .providers?.()
          .then((status) => {
            providerStatus = status;
            if (tool === 'generate') renderOptions();
          })
          .catch(() => {});
      }
      renderOptions();
      renderJobs();
      if (tool === 'generate') showTarget();
      else showSelection();
    } else {
      resetPointer();
      bridge.setInteractionHooks(null);
    }
    options.onToggle?.(isOpen);
  };

  // Build static DOM skeleton
  const header = el('div', undefined, { class: 'we-head' });
  const headActions = el('div', undefined, { class: 'we-row' });
  headActions.append(undoButton, redoButton, closeButton);
  header.append(el('h2', 'World Editor'), headActions);
  for (const [id, label] of TOOLS) {
    toolRow.append(button(label, () => choose(id), `we-tool-${id}`));
  }
  const diffBox = el('details', undefined, { class: 'we-diff-box' });
  diffBox.append(el('summary', 'Last patch diff'), diffEl);
  root.append(header, toolRow, optionsBox, statusEl, diffBox, el('h3', 'Asset jobs', { class: 'we-subhead' }), jobsList);
  root.addEventListener('keydown', (event) => event.stopPropagation());
  inputs.furnishSearch.addEventListener('input', () => renderFurnishList());
  container.replaceChildren(root);
  container.hidden = true;
  choose('select');

  return {
    get open() {
      return isOpen;
    },
    setOpen,
    toggle() {
      setOpen(!isOpen);
    },
    furnishWith(assetId: string) {
      modelAsset = assetId;
      setOpen(true);
      choose('furnish');
    },
    dispose() {
      disposed = true;
      if (pollTimer !== null) clearInterval(pollTimer);
      pollTimer = null;
      bridge.setInteractionHooks(null);
      container.replaceChildren();
      container.hidden = true;
    },
  };
}
