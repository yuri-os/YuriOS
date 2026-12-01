import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { validateWorldData, type RawWorld, type WorldData } from './index.ts';

/** Reads a world's files from its folder: the description, the two grids and every chunk. */
export async function loadWorldFiles(root: string, path: string, readText: (path: string) => Promise<string> = (file) => readFile(file, 'utf8')): Promise<RawWorld> {
  const file = JSON.parse(await readText(resolve(root, path))) as { terrain?: { file?: string }; landcover?: { file?: string }; chunks?: string[] };
  const folder = dirname(resolve(root, path));
  const terrainName = file.terrain?.file ?? 'terrain.bin';
  const landName = file.landcover?.file ?? 'landcover.bin';
  if (/[\\/]/.test(terrainName) || /[\\/]/.test(landName)) throw new Error(`World ${path} names files outside its folder`);
  const chunks = await Promise.all((file.chunks ?? []).map(async (key) => {
    if (!/^[0-9]+_[0-9]+$/.test(key)) throw new Error(`World ${path} has a bad chunk name ${key}`);
    return JSON.parse(await readText(resolve(folder, 'chunks', `${key}.json`))) as unknown;
  }));
  const relative = dirname(path).replace(/\\/g, '/');
  return {
    file,
    terrain: new Uint8Array(await readFile(resolve(folder, terrainName))),
    landcover: new Uint8Array(await readFile(resolve(folder, landName))),
    chunks,
    path: relative === '.' ? '' : `${relative}/`,
  };
}

/** `read` lets a caller check changes that are not on disk yet. */
export async function loadProject(projectDir: string, sceneName?: string, read: (path: string) => Promise<string> = (path) => readFile(path, 'utf8')): Promise<WorldData> {
  const readJson = async (path: string): Promise<unknown> => JSON.parse(await read(path));
  const projectPath = resolve(projectDir, 'project.json');
  const project = (await readJson(projectPath)) as { entryScene: string; scenes: Record<string, string>; assetManifest: string; artProfiles?: Record<string, string>; content?: Record<string, string> };
  const root = dirname(projectPath);
  const name = sceneName ?? project.entryScene;
  const scenePath = project.scenes?.[name];
  if (!scenePath) throw new Error(`Project has no scene named ${name}`);
  const artProfiles: Record<string, unknown> = {};
  for (const [id, path] of Object.entries(project.artProfiles ?? {})) artProfiles[id] = await readJson(resolve(root, path));
  const scene = await readJson(resolve(root, scenePath));
  const contentPath = project.content?.[(scene as { content?: string }).content ?? ''];
  // An actor that names a character takes its definition from characters/<id>/character.json.
  const characters: Record<string, unknown> = {};
  for (const entity of (scene as { entities?: { components?: { avatar?: { character?: unknown } } }[] }).entities ?? []) {
    const id = entity.components?.avatar?.character;
    if (typeof id !== 'string' || id in characters || !/^[a-z0-9][a-z0-9-]*$/.test(id)) continue;
    try {
      characters[id] = await readJson(resolve(root, 'characters', id, 'character.json'));
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw new Error(`characters/${id}/character.json could not be read: ${(error as Error).message}`);
    }
  }
  const worldId = (scene as { world?: { id?: unknown } }).world?.id;
  const worldPath = typeof worldId === 'string' ? (project as { worlds?: Record<string, string> }).worlds?.[worldId] : undefined;
  return validateWorldData({
    ...(worldPath ? { world: await loadWorldFiles(root, worldPath, read) } : {}),
    artProfiles,
    project,
    scene,
    characters,
    ...(contentPath ? { content: await readJson(resolve(root, contentPath)) } : {}),
    manifest: await readJson(resolve(root, project.assetManifest)),
  });
}
