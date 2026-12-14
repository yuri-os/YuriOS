import { randomBytes } from 'node:crypto';
import { readFile, realpath, rename, rm, writeFile } from 'node:fs/promises';
import { dirname, relative, resolve, sep } from 'node:path';
import { cutOffFloors, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { formatJson, type AssetEntry, type BuildOp, type EditCall, type EditFile, type EditOp, type EditOutcome, type EditService, type FileChange, type SurfaceMaterial } from '@yuri3d/schema';
import { BuildError, planBuild, type BuildScene } from '@yuri3d/structures';
import { Backups, type FileBackups } from './backups.ts';

export { formatJson };

const MAX_HISTORY = 100;
const MAX_DIFF_CELLS = 4_000_000;
const CONTEXT_LINES = 3;
const UNSAFE_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

export class EditError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

const isContainer = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object';

const segmentsOf = (path: string): string[] => {
  const segments = path.split('/').filter((segment) => segment !== '');
  for (const segment of segments) {
    if (UNSAFE_KEYS.has(segment)) throw new EditError('BAD_PATH', `A path cannot use ${segment}`);
  }
  return segments;
};

/** Where a segment points inside an array: `#id` finds by ID, and a number is an index. -1 when absent. */
function arrayIndex(list: unknown[], segment: string): number {
  if (segment.startsWith('#')) {
    const id = segment.slice(1);
    return list.findIndex((item) => isContainer(item) && item['id'] === id);
  }
  if (!/^\d+$/.test(segment)) return -1;
  const index = Number(segment);
  return index < list.length ? index : -1;
}

function child(parent: unknown, segment: string, path: string): unknown {
  if (Array.isArray(parent)) {
    const index = arrayIndex(parent, segment);
    if (index >= 0) return parent[index];
  } else if (isContainer(parent) && Object.hasOwn(parent, segment)) {
    return parent[segment];
  }
  throw new EditError('BAD_PATH', `Nothing at ${path}: no ${segment}`);
}

/** Reads `path`, where `models/#house/position` is the position of the model with the ID `house`. */
export function readPath(root: unknown, path: string): unknown {
  return segmentsOf(path).reduce((value, segment) => child(value, segment, path), root);
}

function applyOp(root: unknown, op: EditOp): void {
  const segments = segmentsOf(op.path);
  if (op.op === 'add') {
    const list = readPath(root, op.path);
    if (!Array.isArray(list)) throw new EditError('BAD_PATH', `Can only add to a list, and ${op.path} is not one`);
    list.push(structuredClone(op.value));
    return;
  }
  const last = segments.pop();
  if (last === undefined) throw new EditError('BAD_PATH', `${op.op} needs a path inside the file`);
  const parent = segments.reduce((value, segment) => child(value, segment, op.path), root);
  if (Array.isArray(parent)) {
    const index = arrayIndex(parent, last);
    if (index < 0) throw new EditError('BAD_PATH', `Nothing at ${op.path}: no ${last}`);
    if (op.op === 'set') parent[index] = structuredClone(op.value);
    else parent.splice(index, 1);
  } else if (isContainer(parent)) {
    if (op.op === 'set') parent[last] = structuredClone(op.value);
    else if (Object.hasOwn(parent, last)) delete parent[last];
    else throw new EditError('BAD_PATH', `Nothing at ${op.path}: no ${last}`);
  } else {
    throw new EditError('BAD_PATH', `Nothing at ${op.path}: its parent holds no fields`);
  }
}

/** A unified diff of two texts. Nothing is returned for identical ones. */
export function unifiedDiff(path: string, before: string, after: string): string {
  if (before === after) return '';
  const a = before.split('\n');
  const b = after.split('\n');
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }

  const n = endA - start;
  const m = endB - start;
  type Line = { kind: ' ' | '-' | '+'; text: string; oldLine: number; newLine: number };
  const lines: Line[] = [];
  const removed = (i: number): Line => ({ kind: '-', text: a[i]!, oldLine: i, newLine: -1 });
  const added = (j: number): Line => ({ kind: '+', text: b[j]!, oldLine: -1, newLine: j });
  for (let i = 0; i < start; i++) lines.push({ kind: ' ', text: a[i]!, oldLine: i, newLine: i });
  if (n * m > MAX_DIFF_CELLS) {
    for (let i = start; i < endA; i++) lines.push(removed(i));
    for (let j = start; j < endB; j++) lines.push(added(j));
  } else {
    // Longest common subsequence of the part that differs.
    const lengths = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        lengths[i]![j] = a[start + i] === b[start + j] ? lengths[i + 1]![j + 1]! + 1 : Math.max(lengths[i + 1]![j]!, lengths[i]![j + 1]!);
      }
    }
    let i = 0;
    let j = 0;
    while (i < n || j < m) {
      if (i < n && j < m && a[start + i] === b[start + j]) {
        lines.push({ kind: ' ', text: a[start + i]!, oldLine: start + i, newLine: start + j });
        i++;
        j++;
      } else if (i < n && (j === m || lengths[i + 1]![j]! >= lengths[i]![j + 1]!)) {
        lines.push(removed(start + i++));
      } else {
        lines.push(added(start + j++));
      }
    }
  }
  for (let i = endA, j = endB; i < a.length; i++, j++) lines.push({ kind: ' ', text: a[i]!, oldLine: i, newLine: j });

  const out = [`--- ${path}`, `+++ ${path}`];
  let index = 0;
  while (index < lines.length) {
    if (lines[index]!.kind === ' ') {
      index++;
      continue;
    }
    const first = Math.max(0, index - CONTEXT_LINES);
    let last = index;
    let scan = index;
    while (scan < lines.length && scan - last <= CONTEXT_LINES * 2) {
      if (lines[scan]!.kind !== ' ') last = scan;
      scan++;
    }
    const end = Math.min(lines.length, last + CONTEXT_LINES + 1);
    const hunk = lines.slice(first, end);
    const oldCount = hunk.filter((line) => line.kind !== '+').length;
    const newCount = hunk.filter((line) => line.kind !== '-').length;
    const oldStart = hunk.find((line) => line.oldLine >= 0)?.oldLine ?? 0;
    const newStart = hunk.find((line) => line.newLine >= 0)?.newLine ?? 0;
    out.push(`@@ -${oldStart + 1},${oldCount} +${newStart + 1},${newCount} @@`);
    for (const line of hunk) out.push(`${line.kind}${line.text}`);
    index = end;
  }
  return out.join('\n');
}

interface FileText {
  /** Absolute path. */
  file: string;
  before: string;
  after: string;
}

interface HistoryEntry {
  label: string;
  files: FileText[];
}

export interface ProjectEditorOptions {
  projectDir: string;
  /** The running scene, or the project's entry scene. */
  sceneName?: string;
  /** Optional read-only shared asset library root used as fallback (SPEC §40.5, §40.10). */
  libraryDir?: string;
  /** What replaces the running world. It must leave the old world running if it throws. */
  world: { reload(data: WorldData): Promise<void> };
  /** Replaces a whole file. Replaceable so that tests can make a write fail. */
  write?: (file: string, text: string) => Promise<void>;
  /** Keeps each file as it was before its first change. A `Backups` in the project unless given, or none if `false`. */
  backups?: FileBackups | false;
}

/** Written beside the target and renamed, so an interrupted write cannot leave half a file. */
async function writeWhole(file: string, text: string): Promise<void> {
  const partial = `${file}.${randomBytes(4).toString('hex')}.partial`;
  try {
    await writeFile(partial, text);
    await rename(partial, file);
  } catch (error) {
    await rm(partial, { force: true });
    throw error;
  }
}

/**
 * Changes project files as transactions. A change is validated and the new world is built before any
 * file is touched, and a failure at any step leaves both the files and the running world as they were.
 * History lasts as long as this object, and refuses to overwrite a file changed by anything else.
 */
export class ProjectEditor implements EditService {
  private readonly projectDir: string;
  private readonly sceneName: string | undefined;
  private readonly libraryDir: string | undefined;
  private readonly world: ProjectEditorOptions['world'];
  private readonly write: (file: string, text: string) => Promise<void>;
  private readonly backups: FileBackups | null;
  private readonly undoStack: HistoryEntry[] = [];
  private readonly redoStack: HistoryEntry[] = [];
  private queue: Promise<unknown> = Promise.resolve();

  constructor(options: ProjectEditorOptions) {
    this.projectDir = resolve(options.projectDir);
    this.sceneName = options.sceneName;
    this.libraryDir = options.libraryDir ? resolve(options.libraryDir) : undefined;
    this.world = options.world;
    this.write = options.write ?? writeWhole;
    this.backups = options.backups === false ? null : options.backups ?? new Backups(this.projectDir);
  }

  /** Calls run one at a time, so two editors cannot interleave a transaction. */
  run(call: EditCall): Promise<EditOutcome> {
    const result = this.queue.then(() => this.dispatch(call));
    this.queue = result.catch(() => undefined);
    return result;
  }

  private async dispatch(call: EditCall): Promise<EditOutcome> {
    switch (call.action) {
      case 'history':
        return { history: this.history() };
      case 'read':
        return { value: await this.read(call), history: this.history() };
      case 'preview': {
        const prepared = await this.prepare(call);
        return { changes: this.describe(prepared), ...(prepared.built ? { built: prepared.built } : {}), ...(prepared.warnings ? { warnings: prepared.warnings } : {}), history: this.history() };
      }
      case 'apply':
        return this.apply(call);
      case 'undo':
        return this.travel(this.undoStack, this.redoStack, 'before', 'after');
      case 'redo':
        return this.travel(this.redoStack, this.undoStack, 'after', 'before');
    }
  }

  private history(): EditOutcome['history'] {
    return { undo: this.undoStack.map((entry) => entry.label).reverse(), redo: this.redoStack.map((entry) => entry.label).reverse() };
  }

  private async readJson(file: string, name: string): Promise<{ text: string; value: unknown }> {
    let text: string;
    try {
      text = await readFile(file, 'utf8');
    } catch {
      throw new EditError('NOT_FOUND', `Could not read ${name}`);
    }
    try {
      return { text, value: JSON.parse(text) };
    } catch {
      throw new EditError('INVALID_FILE', `${name} is not valid JSON`);
    }
  }

  /** Verify that a path and its symlink target remain strictly inside `this.projectDir` (HIGH-10). */
  private async assertProjectPath(file: string, target: string): Promise<string> {
    if (!file.startsWith(this.projectDir + sep)) {
      throw new EditError('BAD_TARGET', `${target} is outside the project`);
    }
    const realRoot = await realpath(this.projectDir);
    let probe = file;
    while (true) {
      try {
        const realProbe = await realpath(probe);
        if (realProbe !== realRoot && !realProbe.startsWith(realRoot + sep)) {
          throw new EditError('BAD_TARGET', `${target} symlink escapes the project`);
        }
        return file;
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
        const parent = dirname(probe);
        if (parent === probe) return file;
        probe = parent;
      }
    }
  }

  /** Only project data can be named, never a path, so an edit cannot reach any other file. */
  private async fileFor(target: string): Promise<string> {
    const projectFile = await this.assertProjectPath(resolve(this.projectDir, 'project.json'), 'project');
    if (target === 'project') return projectFile;
    const { value } = await this.readJson(projectFile, 'project.json');
    const project = value as { entryScene?: string; scenes?: Record<string, string>; artProfiles?: Record<string, string> };
    let path: string | undefined;
    if (target === 'scene') path = project.scenes?.[this.sceneName ?? project.entryScene ?? ''];
    else if (target.startsWith('content:')) {
      const id = target.slice('content:'.length);
      const content = (project as { content?: Record<string, string> }).content;
      if (content && Object.hasOwn(content, id)) path = content[id];
    } else if (target.startsWith('profile:')) {
      const id = target.slice('profile:'.length);
      if (project.artProfiles && Object.hasOwn(project.artProfiles, id)) path = project.artProfiles[id];
    }
    if (!path) throw new EditError('BAD_TARGET', `The project has nothing called ${target}`);
    const file = resolve(this.projectDir, path);
    return this.assertProjectPath(file, target);
  }

  private async read(call: EditCall): Promise<unknown> {
    const target = call.target ?? 'scene';
    const file = await this.fileFor(target);
    return readPath((await this.readJson(file, target)).value, call.path ?? '');
  }

  /** Turns building steps into edits of the running scene and the project's material library. */
  private async planned(build: readonly BuildOp[]): Promise<{ edits: EditFile[]; built: string[]; label: string }> {
    const scene = (await this.readJson(await this.fileFor('scene'), 'scene')).value as BuildScene;
    const project = (await this.readJson(resolve(this.projectDir, 'project.json'), 'project.json')).value as { assetManifest?: string; materials?: Record<string, SurfaceMaterial> };
    const manifestFile = resolve(this.projectDir, project.assetManifest ?? 'assets/manifest.json');
    const merged = new Map<string, AssetEntry>();
    if (this.libraryDir) {
      const libManifest = resolve(this.libraryDir, 'assets/manifest.json');
      const libAssets = ((await this.readJson(libManifest, 'library asset manifest').catch(() => ({ value: { assets: [] } }))).value as { assets?: AssetEntry[] }).assets ?? [];
      for (const entry of libAssets) merged.set(entry.id, entry);
    }
    if (manifestFile.startsWith(this.projectDir + sep)) {
      const projAssets = ((await this.readJson(manifestFile, 'the asset manifest').catch(() => ({ value: { assets: [] } }))).value as { assets?: AssetEntry[] }).assets ?? [];
      for (const entry of projAssets) merged.set(entry.id, entry);
    }
    const assets = [...merged.values()];
    let output;
    try {
      output = planBuild({ scene, materials: project.materials ?? {}, assets }, build);
    } catch (error) {
      if (error instanceof BuildError) throw new EditError(error.code, error.message);
      throw error;
    }
    const edits: EditFile[] = [];
    const sceneOps: EditOp[] = Object.entries(output.scene).map(([path, value]) => ({ op: 'set', path, value }));
    if (sceneOps.length) edits.push({ target: 'scene', ops: sceneOps });
    if (output.materials) edits.push({ target: 'project', ops: [{ op: 'set', path: 'materials', value: output.materials }] });
    if (edits.length === 0) throw new EditError('NO_EDITS', 'Nothing to change');
    return { edits, built: output.built, label: output.label };
  }

  /** Applies edits to copies in memory, and checks the whole project as it would then load. */
  private async prepare(call: EditCall): Promise<{ files: FileText[]; data: WorldData; built?: string[]; label?: string; warnings?: string[] }> {
    if (call.build?.length && call.edits?.length) throw new EditError('NO_EDITS', 'Give edits or building steps, not both');
    const plan = call.build?.length ? await this.planned(call.build) : null;
    const edits = plan?.edits ?? call.edits;
    if (!edits?.length) throw new EditError('NO_EDITS', 'Nothing to change');
    const documents = new Map<string, { text: string; value: unknown; target: string }>();
    for (const edit of edits) {
      const target = edit.target ?? 'scene';
      const file = await this.fileFor(target);
      if (!documents.has(file)) documents.set(file, { ...(await this.readJson(file, target)), target });
      for (const op of edit.ops) applyOp(documents.get(file)!.value, op);
    }
    const files = [...documents].map(([file, document]): FileText => ({ file, before: document.text, after: formatJson(document.value) }));
    const data = await this.validate(files);
    const sceneChanged = files.some((file) => documents.get(file.file)!.target === 'scene' && file.before !== file.after);
    const warnings = sceneChanged ? await this.warningsFor(data) : [];
    return { files, data, ...(plan ? { built: plan.built, label: plan.label } : {}), ...(warnings.length ? { warnings } : {}) };
  }

  /** Rooms that the change leaves with no way in, which were not already so. */
  private async warningsFor(data: WorldData): Promise<string[]> {
    const before = new Set(cutOffFloors((await this.validate([])).scene));
    const actor = data.scene.controlled ?? 'the player';
    return cutOffFloors(data.scene)
      .filter((id) => !before.has(id))
      .map((id) => `Nothing can walk onto ${id} from where ${actor} starts: its way in is missing or blocked`);
  }

  private async validate(files: readonly FileText[]): Promise<WorldData> {
    const overlay = new Map(files.map((file) => [file.file, file.after]));
    try {
      return await loadProject(
        this.projectDir,
        this.sceneName,
        async (path) => overlay.get(path) ?? await readFile(path, 'utf8'),
        this.libraryDir ? { libraryDir: this.libraryDir } : undefined,
      );
    } catch (error) {
      throw new EditError('INVALID_EDIT', (error as Error).message);
    }
  }

  private describe({ files }: { files: readonly FileText[] }): FileChange[] {
    return files.filter((file) => file.before !== file.after).map((file) => {
      const path = relative(this.projectDir, file.file).split(sep).join('/');
      return { path, diff: unifiedDiff(path, file.before, file.after) };
    });
  }

  private async apply(call: EditCall): Promise<EditOutcome> {
    const prepared = await this.prepare(call);
    const built = { ...(prepared.built ? { built: prepared.built } : {}), ...(prepared.warnings ? { warnings: prepared.warnings } : {}) };
    const files = prepared.files.filter((file) => file.before !== file.after);
    if (files.length === 0) return { changes: [], ...built, history: this.history() };
    await this.commit(files, prepared.data);
    const first = call.edits?.[0]?.ops[0];
    const label = call.label ?? prepared.label ?? (first ? `${first.op} ${first.path || call.edits![0]!.target || 'scene'}` : 'edit');
    this.undoStack.push({ label, files });
    if (this.undoStack.length > MAX_HISTORY) this.undoStack.shift();
    this.redoStack.length = 0;
    return { changes: this.describe({ files }), ...built, history: this.history() };
  }

  private async travel(from: HistoryEntry[], to: HistoryEntry[], goal: 'before' | 'after', current: 'before' | 'after'): Promise<EditOutcome> {
    const entry = from.at(-1);
    if (!entry) throw new EditError('NOTHING_TO_DO', goal === 'before' ? 'Nothing to undo' : 'Nothing to redo');
    for (const file of entry.files) {
      if (await readFile(file.file, 'utf8').catch(() => null) !== file[current]) {
        throw new EditError('CONFLICT', `${relative(this.projectDir, file.file)} was changed outside this editor, so it was left alone`);
      }
    }
    const files = entry.files.map((file): FileText => ({ file: file.file, before: file[current], after: file[goal] }));
    await this.commit(files, await this.validate(files));
    from.pop();
    to.push(entry);
    return { changes: this.describe({ files }), history: this.history() };
  }

  /** Builds the new world first, because that is the likeliest step to fail, then writes the files. */
  private async commit(files: readonly FileText[], data: WorldData): Promise<void> {
    try {
      for (const file of files) await this.backups?.keep(file.file, file.before);
    } catch (error) {
      throw new EditError('BACKUP_FAILED', `Could not keep a backup, so nothing was changed: ${(error as Error).message}`);
    }
    try {
      await this.world.reload(data);
    } catch (error) {
      throw new EditError('BUILD_FAILED', `The new world could not be built: ${(error as Error).message}`);
    }
    const written: FileText[] = [];
    try {
      for (const file of files) {
        await this.write(file.file, file.after);
        written.push(file);
      }
    } catch (error) {
      await this.rollBack(written, error as Error);
      throw new EditError('WRITE_FAILED', `Could not write the change, so it was undone: ${(error as Error).message}`);
    }
  }

  private async rollBack(written: readonly FileText[], cause: Error): Promise<void> {
    try {
      for (const file of written) await this.write(file.file, file.before);
      await this.world.reload(await loadProject(this.projectDir, this.sceneName, undefined, this.libraryDir ? { libraryDir: this.libraryDir } : undefined));
    } catch (error) {
      throw new EditError('ROLLBACK_FAILED', `Writing failed (${cause.message}), and so did restoring the project (${(error as Error).message}). Check ${dirname(written[0]?.file ?? this.projectDir)}`);
    }
  }
}

export { BACKUP_DIR, Backups, type FileBackups } from './backups.ts';
export { CharacterError, CharacterStore, DELETED_CHARACTERS_DIR, type CharacterStoreOptions } from './characters.ts';
export { ScaffoldError, listTemplates, scaffoldProject, validateProject, type Problem, type ScaffoldOptions, type ScaffoldResult, type TemplateInfo, type ValidationReport } from './projects.ts';
