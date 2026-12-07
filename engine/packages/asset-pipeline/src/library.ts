import { readFile, readdir } from 'node:fs/promises';
import { extname, relative, resolve, sep } from 'node:path';
import { slugForId, type AssetUse } from '@yuri3d/schema';
import type { AssetSource } from './index.ts';

/** The asset kind each importable file extension gives. */
const KINDS: Record<string, AssetSource['kind']> = {
  '.vrm': 'vrm',
  '.vrma': 'vrma',
  '.glb': 'glb',
  '.png': 'image',
  '.jpg': 'image',
  '.jpeg': 'image',
  '.webp': 'image',
  '.svg': 'image',
};

export const IMPORTABLE_EXTENSIONS = Object.keys(KINDS);

/** Null for a file the engine cannot use. */
export function kindOfFile(fileName: string): AssetSource['kind'] | null {
  return KINDS[extname(fileName).toLowerCase()] ?? null;
}

/** The ID prefix each kind is given, as the starter kit and the editor's generation name them. */
export function idPrefix(kind: AssetSource['kind'], texture: boolean): string {
  if (kind === 'vrm') return 'vrm';
  if (kind === 'vrma') return 'clip';
  if (kind === 'glb') return 'prop';
  return texture ? 'texture' : 'image';
}

/** `prop.couch`, or `prop.couch-2` and so on if that is taken. */
export function uniqueId(base: string, taken: ReadonlySet<string>): string {
  if (!taken.has(base)) return base;
  for (let n = 2; ; n++) if (!taken.has(`${base}-${n}`)) return `${base}-${n}`;
}

export const importedIdFor = (fileName: string, kind: AssetSource['kind'], texture: boolean, taken: ReadonlySet<string>): string => uniqueId(`${idPrefix(kind, texture)}.${slugForId(fileName)}`, taken);

/**
 * Walks a JSON value and records each string that is a known asset ID, with its path in the form edits
 * take: list items that have an `id` are named `#id`, so a path stays the same when others move.
 */
export function usesIn(value: unknown, ids: ReadonlySet<string>, file: string, out: Record<string, AssetUse[]>, path: string[] = []): void {
  if (typeof value === 'string') {
    if (ids.has(value)) (out[value] ??= []).push({ file, path: path.join('/') });
  } else if (Array.isArray(value)) {
    value.forEach((item, index) => {
      const id = item !== null && typeof item === 'object' && typeof (item as { id?: unknown }).id === 'string' ? `#${(item as { id: string }).id}` : String(index);
      usesIn(item, ids, file, out, [...path, id]);
    });
  } else if (value !== null && typeof value === 'object') {
    for (const [key, item] of Object.entries(value)) usesIn(item, ids, file, out, [...path, key]);
  }
}

async function readJson(path: string): Promise<unknown> {
  try {
    return JSON.parse(await readFile(path, 'utf8'));
  } catch {
    return undefined;
  }
}

async function jsonFilesUnder(dir: string): Promise<string[]> {
  const out: string[] = [];
  for (const entry of await readdir(dir, { withFileTypes: true }).catch(() => [])) {
    if (entry.name.startsWith('.') || entry.name === 'node_modules') continue;
    const full = resolve(dir, entry.name);
    if (entry.isDirectory()) out.push(...await jsonFilesUnder(full));
    else if (entry.name.endsWith('.json')) out.push(full);
  }
  return out.sort();
}

export interface UsageOptions {
  projectDir: string;
  ids: ReadonlySet<string>;
  /** Assets the engine plays without any file naming them, such as the walking clips. */
  required?: readonly string[];
  /** Other folders of JSON that name this project's assets, such as the templates when this project is the starter kit. */
  alsoUsedBy?: readonly string[];
}

/**
 * Where each asset is named: the project file, every scene, content, art profile and scenario it lists,
 * and any folder given in `alsoUsedBy`. The asset records themselves are not uses.
 */
export async function findUses(options: UsageOptions): Promise<Record<string, AssetUse[]>> {
  const projectDir = resolve(options.projectDir);
  const out: Record<string, AssetUse[]> = {};
  for (const id of options.required ?? []) if (options.ids.has(id)) (out[id] ??= []).push({ file: 'engine', path: 'every character moves with it' });

  const project = await readJson(resolve(projectDir, 'project.json')) as { scenes?: Record<string, string>; content?: Record<string, string>; artProfiles?: Record<string, string> } | undefined;
  const files = new Set<string>(['project.json']);
  for (const group of [project?.scenes, project?.content, project?.artProfiles]) for (const file of Object.values(group ?? {})) files.add(file);
  for (const file of await jsonFilesUnder(resolve(projectDir, 'scenarios'))) files.add(relative(projectDir, file));
  for (const file of files) {
    const path = resolve(projectDir, file);
    if (!path.startsWith(projectDir + sep)) continue;
    usesIn(await readJson(path), options.ids, file.split(sep).join('/'), out);
  }
  for (const dir of options.alsoUsedBy ?? []) {
    for (const path of await jsonFilesUnder(dir)) usesIn(await readJson(path), options.ids, relative(projectDir, path).split(sep).join('/'), out);
  }
  return out;
}

/**
 * Where each of the project's materials is painted: the `structures` of every scene. A material that
 * nothing paints can go with its texture.
 */
export async function findMaterialUses(projectDir: string): Promise<Record<string, AssetUse[]>> {
  const root = resolve(projectDir);
  const project = await readJson(resolve(root, 'project.json')) as { scenes?: Record<string, string>; materials?: Record<string, unknown> } | undefined;
  const ids = new Set(Object.keys(project?.materials ?? {}));
  const out: Record<string, AssetUse[]> = {};
  for (const file of Object.values(project?.scenes ?? {})) {
    const path = resolve(root, file);
    if (!path.startsWith(root + sep)) continue;
    const scene = await readJson(path) as { structures?: unknown } | undefined;
    usesIn(scene?.structures, ids, file, out, ['structures']);
  }
  return out;
}

/** Every file a source keeps, its earlier revisions' included, without repeats. */
export const filesOf = (source: AssetSource): string[] => [...new Set([source.file, ...(source.revisions ?? []).map((revision) => revision.file)])];
