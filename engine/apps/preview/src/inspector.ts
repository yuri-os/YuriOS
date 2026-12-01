import type { ThreeStage } from '@yuri3d/adapter-three';
import { formatJson, type ActorSnapshot, type ArtProfile, type AssetEntry, type CameraMode, type EditCall, type EditOutcome, type EditResult, type Inspection, type ViewToHost, type Welcome } from '@yuri3d/schema';
import { AssetPreview } from './asset-preview.ts';
import { buildTree, logLines, setItemEdit, type TreeItem } from './inspector-model.ts';

const REFRESH_MS = 500;
const MAX_LOG_LINES = 80;

export interface InspectorHost {
  stage: ThreeStage;
  send(message: ViewToHost): void;
  welcome(): Welcome | null;
  profile(): ArtProfile;
  cameraMode(): CameraMode;
  actors(): readonly ActorSnapshot[];
  diagnostics(): string[];
  /** Frees the pointer, because a panel needs one. */
  release(): void;
}

const el = <K extends keyof HTMLElementTagNameMap>(tag: K, text?: string): HTMLElementTagNameMap[K] => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
};

/** A panel over the running page. It asks the host for data only while it is open. */
export class Inspector {
  private readonly host: InspectorHost;
  private readonly root = document.getElementById('inspector')!;
  private readonly preview: AssetPreview;
  private readonly summary = el('pre');
  private readonly tree = el('div');
  private readonly properties = el('pre');
  private readonly assets = el('div');
  private readonly log = el('pre');
  private readonly pauseButton = el('button', 'Pause');
  private readonly collidersBox = el('input');
  private readonly navBox = el('input');
  private readonly errors: string[] = [];
  private inspection: Inspection | null = null;
  private selected: string | null = null;
  private timer: ReturnType<typeof setInterval> | null = null;
  private requests = 0;
  private navShown = false;
  private treeKey = '';
  private readonly source = el('textarea');
  private readonly editStatus = el('p');
  private readonly diff = el('pre');
  private readonly previewButton = el('button', 'Preview');
  private readonly applyButton = el('button', 'Apply');
  private readonly deleteButton = el('button', 'Delete');
  private readonly undoButton = el('button', 'Undo');
  private readonly redoButton = el('button', 'Redo');
  /** The authored path now in the text box. */
  private sourcePath: string | null = null;
  /** The world was replaced, so the text box may be out of date. */
  private sourceStale = false;
  private edits = 0;
  private readonly editReplies = new Map<string, (result: EditResult) => void>();
  /** A change this panel asked for will replace the world, and the selection should outlast that. */
  private keepSelection = false;

  constructor(host: InspectorHost) {
    this.host = host;
    this.preview = new AssetPreview(host.welcome, host.profile);
    this.build();
    // The panel's own keys should not also move the actor or switch cameras.
    for (const panel of [this.root, document.getElementById('asset-preview')!]) {
      panel.addEventListener('keydown', (event) => {
        if (event.code !== 'F2') event.stopPropagation();
      });
    }
    window.addEventListener('error', (event) => this.errors.push(event.message));
    window.addEventListener('unhandledrejection', (event) => this.errors.push(String(event.reason)));
  }

  get open(): boolean {
    return !this.root.hidden;
  }

  toggle(): void {
    this.root.hidden = this.open;
    document.body.classList.toggle('inspecting', this.open);
    document.getElementById('inspect')!.setAttribute('aria-pressed', String(this.open));
    if (this.open) {
      this.host.release();
      this.refresh();
      this.edit({ action: 'history' }, () => {});
      this.timer = setInterval(() => this.refresh(), REFRESH_MS);
    } else {
      if (this.timer !== null) clearInterval(this.timer);
      this.timer = null;
      this.preview.close();
      this.collidersBox.checked = false;
      this.navBox.checked = false;
      this.selected = null;
      this.loadSource(null);
      this.applyOverlays();
    }
  }

  /** The world was replaced, so overlays and selection describe something that may be gone. */
  worldChanged(): void {
    this.inspection = null;
    if (!this.keepSelection) this.selected = null;
    this.sourceStale = true;
    this.navShown = false;
    this.treeKey = '';
    this.host.stage.setDebugNav(null);
    this.host.stage.setDebugSelection(null);
    if (this.open) {
      this.applyOverlays();
      this.renderAssets();
      this.refresh();
    }
  }

  receive(_id: string, inspection: Inspection): void {
    if (inspection.nav !== undefined) {
      this.navShown = this.navBox.checked;
      this.host.stage.setDebugNav(this.navBox.checked ? inspection.nav ?? null : null);
    }
    this.inspection = inspection;
    this.render();
  }

  receiveEdit(result: EditResult): void {
    this.editReplies.get(result.id)?.(result);
    this.editReplies.delete(result.id);
  }

  private edit(call: EditCall, done: (outcome: EditOutcome) => void, failed: (message: string) => void = (message) => this.showFailure(message)): void {
    const id = `edit-${++this.edits}`;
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

  /** Runs something that changes files. Whatever fails, the text box keeps what was typed. */
  private change(call: EditCall, success: string): void {
    this.keepSelection = true;
    const finish = () => {
      this.keepSelection = false;
    };
    this.edit(call, (outcome) => {
      finish();
      const changed = outcome.changes?.length ?? 0;
      this.editStatus.textContent = changed ? success : 'That changes nothing.';
      this.showDiff(outcome);
      if (this.selected !== null) this.render();
    }, (message) => {
      finish();
      this.showFailure(message);
    });
  }

  private showFailure(message: string): void {
    this.editStatus.textContent = `Not changed. ${message}`;
    this.diff.textContent = '';
  }

  private showDiff(outcome: EditOutcome): void {
    this.diff.textContent = (outcome.changes ?? []).map((change) => change.diff).join('\n');
  }

  private showHistory({ history }: EditOutcome): void {
    this.undoButton.disabled = history.undo.length === 0;
    this.redoButton.disabled = history.redo.length === 0;
    this.undoButton.title = history.undo[0] ? `Undo: ${history.undo[0]}` : '';
    this.redoButton.title = history.redo[0] ? `Redo: ${history.redo[0]}` : '';
  }

  /** Shows the selected thing as it is authored, which is not the same as how it is now running. */
  private loadSource(path: string | null): void {
    // After an edit replaces the world, the result of that edit is still what the panel should say.
    if (!this.sourceStale) {
      this.diff.textContent = '';
      this.editStatus.textContent = path ? '' : 'Select something from the scene to edit it.';
    }
    this.sourceStale = false;
    this.sourcePath = path;
    this.source.value = '';
    this.setEditable(false);
    if (!path) return;
    this.edit({ action: 'read', path }, ({ value }) => {
      if (this.sourcePath !== path) return;
      this.source.value = formatJson(value);
      this.setEditable(true);
    }, (message) => {
      if (this.sourcePath === path) this.editStatus.textContent = message;
    });
  }

  private setEditable(editable: boolean): void {
    this.source.disabled = !editable;
    this.previewButton.disabled = !editable;
    this.applyButton.disabled = !editable;
    this.deleteButton.disabled = !editable;
  }

  /** What the text box asks for, or null after saying why it cannot be read. */
  private typedEdit(): EditCall['edits'] | null {
    try {
      return setItemEdit(this.sourcePath!, this.source.value);
    } catch (error) {
      this.showFailure(`The text is not valid JSON: ${(error as Error).message}`);
      return null;
    }
  }

  private buildEditor(): HTMLElement[] {
    const row = el('div');
    row.className = 'row';
    for (const button of [this.previewButton, this.applyButton, this.deleteButton, this.undoButton, this.redoButton]) button.type = 'button';
    this.previewButton.id = 'inspect-edit-preview';
    this.applyButton.id = 'inspect-edit-apply';
    this.deleteButton.id = 'inspect-edit-delete';
    this.undoButton.id = 'inspect-edit-undo';
    this.redoButton.id = 'inspect-edit-redo';
    this.undoButton.disabled = true;
    this.redoButton.disabled = true;
    this.previewButton.addEventListener('click', () => {
      const edits = this.typedEdit();
      if (edits) {
        this.edit({ action: 'preview', edits }, (outcome) => {
          this.editStatus.textContent = outcome.changes?.length ? 'Valid. Nothing is saved until you apply it.' : 'That changes nothing.';
          this.showDiff(outcome);
        });
      }
    });
    const restarted = 'The file is saved, and the world restarted from the scene.';
    this.applyButton.addEventListener('click', () => {
      const edits = this.typedEdit();
      if (edits) this.change({ action: 'apply', edits, label: `edit ${this.sourcePath}` }, `Applied. ${restarted}`);
    });
    this.deleteButton.addEventListener('click', () => {
      this.change({ action: 'apply', edits: [{ ops: [{ op: 'remove', path: this.sourcePath! }] }], label: `delete ${this.sourcePath}` }, `Deleted, and Undo brings it back. ${restarted}`);
    });
    this.undoButton.addEventListener('click', () => this.change({ action: 'undo' }, `Undone. ${restarted}`));
    this.redoButton.addEventListener('click', () => this.change({ action: 'redo' }, `Redone. ${restarted}`));

    this.source.id = 'inspect-source';
    this.source.spellcheck = false;
    this.source.rows = 10;
    this.source.setAttribute('aria-label', 'Authored data of the selected item');
    this.editStatus.id = 'inspect-edit-status';
    this.editStatus.setAttribute('role', 'status');
    this.diff.id = 'inspect-diff';
    this.setEditable(false);
    this.editStatus.textContent = 'Select something from the scene to edit it.';
    row.append(this.previewButton, this.applyButton, this.deleteButton, this.undoButton, this.redoButton);
    return [this.source, row, this.editStatus, this.diff];
  }

  private refresh(): void {
    this.host.send({ type: 'inspect.request', id: `inspect-${++this.requests}`, nav: this.navBox.checked && !this.navShown });
  }

  private build(): void {
    const controls = el('div');
    controls.className = 'row';
    const action = (label: string, run: () => void) => {
      const button = el('button', label);
      button.type = 'button';
      button.addEventListener('click', run);
      return button;
    };
    this.pauseButton.type = 'button';
    this.pauseButton.id = 'inspect-pause';
    this.pauseButton.addEventListener('click', () => {
      this.host.send({ type: 'inspect.control', action: this.inspection?.paused ? 'resume' : 'pause' });
      this.refresh();
    });
    const step = (ticks: number) => action(`Step ${ticks}`, () => {
      this.host.send({ type: 'inspect.control', action: 'step', ticks });
      this.refresh();
    });
    controls.append(this.pauseButton, step(1), step(10), action('Screenshot', () => this.screenshot()));

    const overlays = el('div');
    overlays.className = 'row';
    const checkbox = (box: HTMLInputElement, id: string, text: string) => {
      box.type = 'checkbox';
      box.id = id;
      box.addEventListener('change', () => this.applyOverlays());
      const label = el('label');
      label.append(box, text);
      return label;
    };
    overlays.append(checkbox(this.collidersBox, 'inspect-colliders', 'Colliders'), checkbox(this.navBox, 'inspect-nav', 'Blocked cells'));

    const heading = (text: string) => el('h2', text);
    this.summary.id = 'inspect-summary';
    this.tree.id = 'inspect-tree';
    this.properties.id = 'inspect-properties';
    this.properties.textContent = 'Select something above.';
    this.assets.id = 'inspect-assets';
    this.log.id = 'inspect-log';
    this.root.append(controls, overlays, heading('World and camera'), this.summary, heading('Scene'), this.tree, heading('Properties'), this.properties, heading('Edit'), ...this.buildEditor(), heading('Assets'), this.assets, heading('Log'), this.log);
  }

  private applyOverlays(): void {
    const { stage } = this.host;
    stage.setDebugColliders(this.collidersBox.checked ? this.host.welcome()?.scene.staticBoxes ?? null : null);
    if (!this.navBox.checked) {
      this.navShown = false;
      stage.setDebugNav(null);
    } else if (!this.navShown) {
      this.refresh();
    }
    if (this.selected === null) stage.setDebugSelection(null);
  }

  private screenshot(): void {
    const { base64 } = this.host.stage.capturePng();
    const link = el('a');
    link.href = `data:image/png;base64,${base64}`;
    link.download = `yuri3d-${this.host.welcome()?.scene.id ?? 'scene'}-${this.inspection?.tick ?? 0}.png`;
    link.click();
  }

  private render(): void {
    const welcome = this.host.welcome();
    if (!welcome || !this.open) return;
    const camera = this.host.stage.cameraInfo();
    const round = (values: readonly number[]) => values.map((value) => value.toFixed(2)).join(', ');
    this.pauseButton.textContent = this.inspection?.paused ? 'Resume' : 'Pause';
    this.summary.textContent = [
      `scene   ${welcome.scene.id}`,
      `tick    ${this.inspection?.tick ?? '?'}${this.inspection?.paused ? ' (paused)' : ''}`,
      `profile ${this.host.profile().id}`,
      `camera  ${this.host.cameraMode()}, ${camera.fov.toFixed(0)}° fov`,
      `  at    ${round(camera.position)}`,
      `  aim   ${round(camera.target)}`,
    ].join('\n');

    const groups = buildTree(welcome, this.inspection, this.host.actors());
    const key = JSON.stringify(groups.map((group) => group.items.map((item) => item.label)));
    if (key !== this.treeKey) {
      this.treeKey = key;
      this.tree.replaceChildren(...groups.flatMap((group) => {
        const list = el('ul');
        for (const item of group.items) {
          const row = el('li');
          const button = el('button', item.label);
          button.type = 'button';
          button.dataset['id'] = item.id;
          button.addEventListener('click', () => {
            this.selected = this.selected === item.id ? null : item.id;
            this.render();
          });
          row.append(button);
          list.append(row);
        }
        return [el('h3', `${group.name} (${group.items.length})`), list];
      }));
      this.renderAssets();
    }
    for (const button of this.tree.querySelectorAll('button')) {
      button.setAttribute('aria-current', String(button.dataset['id'] === this.selected));
    }
    const chosen: TreeItem | undefined = groups.flatMap((group) => group.items).find((item) => item.id === this.selected);
    this.properties.textContent = chosen ? JSON.stringify(chosen.properties, null, 1) : 'Select something above.';
    this.host.stage.setDebugSelection(chosen?.box ?? null);
    const source = chosen?.source ?? null;
    if (source !== this.sourcePath || this.sourceStale) this.loadSource(source);
    this.log.textContent = logLines(this.inspection, this.host.diagnostics(), this.errors).slice(0, MAX_LOG_LINES).join('\n') || 'Nothing yet.';
  }

  private renderAssets(): void {
    const assets = this.host.welcome()?.assets ?? [];
    const kinds: [AssetEntry['kind'], string][] = [['vrm', 'Characters'], ['vrma', 'Clips'], ['glb', 'Models']];
    this.assets.replaceChildren(...kinds.flatMap(([kind, title]) => {
      const list = el('ul');
      for (const asset of assets.filter((candidate) => candidate.kind === kind)) {
        const row = el('li');
        const button = el('button', asset.id);
        button.type = 'button';
        button.dataset['asset'] = asset.id;
        button.addEventListener('click', () => void this.preview.show(asset));
        row.append(button);
        list.append(row);
      }
      return list.children.length ? [el('h3', title), list] : [];
    }));
  }
}
