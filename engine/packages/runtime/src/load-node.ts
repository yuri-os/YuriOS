import { access, readFile, realpath } from 'node:fs/promises';
import { dirname, resolve, sep } from 'node:path';
import { validateWorldData, type RawWorld, type WorldData } from './index.ts';

export interface LoadProjectOptions {
  /** Optional read-only shared library root (e.g. `engine/examples/m0-fixture`) used as fallback for assets, worlds, profiles, and characters. */
  libraryDir?: string;
}

function assertSafeRelative(rel: string, label: string): string {
  if (typeof rel !== 'string' || !rel || rel.includes('\0') || rel.includes('\\') || rel.startsWith('/') || /^[A-Za-z]:/.test(rel)) {
    throw new Error(`${label} path escapes project root: ${String(rel)}`);
  }
  for (const part of rel.split('/')) {
    if (part === '..') throw new Error(`${label} path escapes project root: ${rel}`);
  }
  return rel;
}

async function assertContained(root: string, candidate: string, label: string): Promise<string> {
  const base = resolve(root);
  const full = resolve(candidate);
  if (full !== base && !full.startsWith(base + sep)) {
    throw new Error(`${label} path escapes root: ${candidate}`);
  }
  let realBase: string;
  try {
    realBase = await realpath(base);
  } catch {
    return full;
  }
  // Check realpath of target if it exists on disk, otherwise its nearest existing ancestor.
  let probe = full;
  while (true) {
    try {
      const realProbe = await realpath(probe);
      if (realProbe !== realBase && !realProbe.startsWith(realBase + sep)) {
        throw new Error(`${label} symlink escapes root: ${candidate}`);
      }
      return full;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
      const parent = dirname(probe);
      if (parent === probe) return full;
      probe = parent;
    }
  }
}

async function resolveContained(root: string, rel: string, label: string): Promise<string> {
  assertSafeRelative(rel, label);
  return assertContained(root, resolve(root, rel), label);
}

async function exists(path: string): Promise<boolean> {
  try {
    await access(path);
    return true;
  } catch {
    return false;
  }
}

/** Reads a world's files from its folder: the description, the two grids and every chunk. */
export async function loadWorldFiles(
  root: string,
  path: string,
  readText: (path: string) => Promise<string> = (file) => readFile(file, 'utf8'),
  fallbackRoot?: string,
): Promise<RawWorld> {
  assertSafeRelative(path, 'world');
  let effectiveRoot = root;
  const primaryWorld = await resolveContained(root, path, 'world');
  if (fallbackRoot && !(await exists(primaryWorld))) {
    const fallbackWorld = await resolveContained(fallbackRoot, path, 'world');
    if (await exists(fallbackWorld)) effectiveRoot = fallbackRoot;
  }
  const worldFilePath = await resolveContained(effectiveRoot, path, 'world');
  const file = JSON.parse(await readText(worldFilePath)) as { terrain?: { file?: string }; landcover?: { file?: string }; chunks?: string[] };
  const folder = dirname(worldFilePath);
  const terrainName = file.terrain?.file ?? 'terrain.bin';
  const landName = file.landcover?.file ?? 'landcover.bin';
  if (/[\\/]/.test(terrainName) || /[\\/]/.test(landName) || terrainName === '..' || landName === '..') {
    throw new Error(`World ${path} names files outside its folder`);
  }
  const terrainPath = await assertContained(effectiveRoot, resolve(folder, terrainName), 'terrain');
  const landPath = await assertContained(effectiveRoot, resolve(folder, landName), 'landcover');
  const chunks = await Promise.all((file.chunks ?? []).map(async (key) => {
    if (!/^[0-9]+_[0-9]+$/.test(key)) throw new Error(`World ${path} has a bad chunk name ${key}`);
    const chunkPath = await assertContained(effectiveRoot, resolve(folder, 'chunks', `${key}.json`), 'chunk');
    return JSON.parse(await readText(chunkPath)) as unknown;
  }));
  const relative = dirname(path).replace(/\\/g, '/');
  return {
    file,
    terrain: new Uint8Array(await readFile(terrainPath)),
    landcover: new Uint8Array(await readFile(landPath)),
    chunks,
    path: relative === '.' ? '' : `${relative}/`,
  };
}

/** `read` lets a caller check changes that are not on disk yet. */
export async function loadProject(
  projectDir: string,
  sceneName?: string,
  read: (path: string) => Promise<string> = (path) => readFile(path, 'utf8'),
  options?: LoadProjectOptions,
): Promise<WorldData> {
  const libraryRoot = options?.libraryDir ? resolve(options.libraryDir) : undefined;
  const readJson = async (path: string): Promise<unknown> => JSON.parse(await read(path));
  const resolveWithFallback = async (root: string, rel: string, label: string): Promise<string> => {
    const primary = await resolveContained(root, rel, label);
    if (!libraryRoot || (await exists(primary))) return primary;
    const fallback = await resolveContained(libraryRoot, rel, label);
    return (await exists(fallback)) ? fallback : primary;
  };
  const projectPath = await resolveContained(projectDir, 'project.json', 'project');
  const project = (await readJson(projectPath)) as { entryScene: string; scenes: Record<string, string>; assetManifest: string; artProfiles?: Record<string, string>; content?: Record<string, string>; worlds?: Record<string, string> };
  const root = dirname(projectPath);
  const name = sceneName ?? project.entryScene;
  const scenePath = project.scenes?.[name];
  if (!scenePath) throw new Error(`Project has no scene named ${name}`);
  const artProfiles: Record<string, unknown> = {};
  for (const [id, path] of Object.entries(project.artProfiles ?? {})) {
    artProfiles[id] = await readJson(await resolveWithFallback(root, path, `artProfile ${id}`));
  }
  const scene = await readJson(await resolveWithFallback(root, scenePath, `scene ${name}`));
  const contentPath = project.content?.[(scene as { content?: string }).content ?? ''];
  // An actor that names a character takes its definition from characters/<id>/character.json.
  const characters: Record<string, unknown> = {};
  for (const entity of (scene as { entities?: { components?: { avatar?: { character?: unknown } } }[] }).entities ?? []) {
    const id = entity.components?.avatar?.character;
    if (typeof id !== 'string' || id in characters || !/^[a-z0-9][a-z0-9-]*$/.test(id)) continue;
    const resolvedChar = await resolveWithFallback(root, `characters/${id}/character.json`, `character ${id}`);
    try {
      characters[id] = await readJson(resolvedChar);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw new Error(`characters/${id}/character.json could not be read: ${(error as Error).message}`);
    }
  }
  const worldId = (scene as { world?: { id?: unknown } }).world?.id;
  const worldPath = typeof worldId === 'string' ? project.worlds?.[worldId] : undefined;

  // Merge shared library manifest with project manifest (project entries take precedence by ID).
  const projectManifestPath = await resolveContained(root, project.assetManifest, 'assetManifest');
  const libraryManifestPath = libraryRoot ? await resolveContained(libraryRoot, 'assets/manifest.json', 'library manifest') : undefined;
  let manifest: unknown;
  const hasProjectManifest = await exists(projectManifestPath);
  const hasLibraryManifest = libraryManifestPath ? await exists(libraryManifestPath) : false;
  if (hasProjectManifest && hasLibraryManifest && libraryManifestPath && projectManifestPath !== libraryManifestPath) {
    const libData = (await readJson(libraryManifestPath)) as { schemaVersion?: number; assets?: { id: string }[] };
    const projData = (await readJson(projectManifestPath)) as { schemaVersion?: number; assets?: { id: string }[] };
    const merged = new Map<string, { id: string }>();
    for (const entry of libData.assets ?? []) merged.set(entry.id, entry);
    for (const entry of projData.assets ?? []) merged.set(entry.id, entry);
    manifest = { ...libData, ...projData, assets: [...merged.values()] };
  } else if (hasProjectManifest) {
    manifest = await readJson(projectManifestPath);
  } else if (hasLibraryManifest && libraryManifestPath) {
    manifest = await readJson(libraryManifestPath);
  } else {
    manifest = await readJson(projectManifestPath);
  }

  return validateWorldData({
    ...(worldPath ? { world: await loadWorldFiles(root, worldPath, read, libraryRoot) } : {}),
    artProfiles,
    project,
    scene,
    characters,
    ...(contentPath ? { content: await readJson(await resolveWithFallback(root, contentPath, 'content')) } : {}),
    manifest,
  });
}
