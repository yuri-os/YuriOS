import { createHash, randomBytes } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { copyFile, cp, mkdir, readdir, readFile, rename, rm, rmdir, stat, writeFile } from 'node:fs/promises';
import { basename, dirname, relative, resolve, sep } from 'node:path';
import { Scenario, sceneAssets, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { AssetManifest, Character, CharacterVersion, formatJson, parse, validate } from '@yuri3d/schema';

/** What a template says about itself, in its `template.json`. */
export interface TemplateInfo {
  id: string;
  name: string;
  description: string;
  /** The scenario that proves a project made from it plays. */
  scenario: string;
}

export interface Problem {
  /** The file the problem is in, relative to the project. */
  file: string;
  message: string;
}

export interface ValidationReport {
  ok: boolean;
  scenes: string[];
  assets: number;
  scenarios: string[];
  characters: string[];
  problems: Problem[];
}

export class ScaffoldError extends Error {
  readonly code: 'UNKNOWN_TEMPLATE' | 'TARGET_NOT_EMPTY' | 'MISSING_KIT_ASSET' | 'TEMPLATE_BROKEN';
  constructor(code: ScaffoldError['code'], message: string) {
    super(message);
    this.code = code;
  }
}

const readJson = async (path: string): Promise<unknown> => JSON.parse(await readFile(path, 'utf8'));
const exists = (path: string) => stat(path).then(() => true, () => false);

export async function listTemplates(templatesDir: string): Promise<TemplateInfo[]> {
  const found: TemplateInfo[] = [];
  for (const entry of (await readdir(templatesDir, { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name))) {
    if (!entry.isDirectory() || !(await exists(resolve(templatesDir, entry.name, 'template.json')))) continue;
    found.push((await readJson(resolve(templatesDir, entry.name, 'template.json'))) as TemplateInfo);
  }
  return found;
}

export interface ScaffoldOptions {
  template: string;
  /** Where the new project goes. It must not exist yet, or be empty. */
  target: string;
  templatesDir: string;
  /** A project whose assets the template's scenes use: the starter kit. */
  kitDir: string;
  name?: string;
  /** Checks the template and reports what would be made, without writing anything. */
  dryRun?: boolean;
}

export interface ScaffoldResult {
  dir: string;
  id: string;
  template: TemplateInfo;
  assets: string[];
  /** The asset files' total size. */
  bytes: number;
  dryRun: boolean;
  /** Null on a dry run, when there is no project yet to check. */
  validation: ValidationReport | null;
}

/** A project ID from a folder name, keeping only the characters IDs allow. */
const idFrom = (name: string) => name.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '') || 'game';

/**
 * Makes a new project from a template. The template's files are copied, and the assets its scenes
 * and material library use are copied from the kit with their provenance. Nothing is left at the
 * target if this fails.
 */
export async function scaffoldProject(options: ScaffoldOptions): Promise<ScaffoldResult> {
  const templateDir = resolve(options.templatesDir, options.template);
  const templates = await listTemplates(options.templatesDir);
  const template = templates.find((candidate) => candidate.id === options.template);
  if (!template) throw new ScaffoldError('UNKNOWN_TEMPLATE', `There is no template ${options.template}. The templates are ${templates.map((each) => each.id).join(', ')}`);
  const target = resolve(options.target);
  if (await exists(target)) {
    if (!(await stat(target)).isDirectory() || (await readdir(target)).length > 0) throw new ScaffoldError('TARGET_NOT_EMPTY', `${target} already exists and is not an empty folder`);
  }

  // The template's scenes are checked against the kit's assets before anything is written.
  const kitManifestPath = resolve(options.kitDir, 'assets/manifest.json');
  const kit = parse(AssetManifest, await readJson(kitManifestPath), 'starter kit manifest');
  const project = (await readJson(resolve(templateDir, 'project.json'))) as { scenes: Record<string, string>; assetManifest: string; materials?: Record<string, { texture?: string }> };
  const manifestPath = resolve(templateDir, project.assetManifest);
  const read = (path: string) => (resolve(path) === manifestPath ? readFile(kitManifestPath, 'utf8') : readFile(path, 'utf8'));
  const used = new Set<string>();
  for (const scene of Object.keys(project.scenes)) {
    let data: WorldData;
    try {
      data = await loadProject(templateDir, scene, read);
    } catch (error) {
      throw new ScaffoldError('TEMPLATE_BROKEN', `Template ${template.id} scene ${scene} does not load with the starter kit: ${(error as Error).message}`);
    }
    for (const id of sceneAssets(data)) used.add(id);
  }
  // The whole material library comes along, so its textures can be painted with at once.
  for (const material of Object.values(project.materials ?? {})) if (material.texture) used.add(material.texture);
  const assets = kit.assets.filter((asset) => used.has(asset.id));
  const missing = [...used].filter((id) => !assets.some((asset) => asset.id === id));
  if (missing.length > 0) throw new ScaffoldError('MISSING_KIT_ASSET', `The starter kit has no ${missing.join(', ')}, which template ${template.id} uses`);

  const id = idFrom(basename(target));
  const bytes = assets.reduce((sum, asset) => sum + asset.bytes, 0);
  const planned = { dir: target, id, template, assets: assets.map((asset) => asset.id), bytes };
  if (options.dryRun) return { ...planned, dryRun: true, validation: null };

  await mkdir(dirname(target), { recursive: true });
  const staging = `${target}.partial-${randomBytes(4).toString('hex')}`;
  try {
    await cp(templateDir, staging, { recursive: true, filter: (source) => basename(source) !== 'template.json' });
    await writeFile(resolve(staging, 'project.json'), formatJson({ ...(await readJson(resolve(templateDir, 'project.json')) as object), id, name: options.name ?? template.name }));
    for (const asset of assets) {
      const to = resolve(staging, asset.uri);
      await mkdir(dirname(to), { recursive: true });
      await copyFile(resolve(options.kitDir, asset.uri), to);
    }
    await mkdir(dirname(resolve(staging, project.assetManifest)), { recursive: true });
    await writeFile(resolve(staging, project.assetManifest), formatJson({ ...kit, assets }));
    // Provenance and credits go with the files they describe.
    const kitAssets = resolve(options.kitDir, 'assets');
    const sourcesPath = resolve(kitAssets, 'sources.json');
    if (await exists(sourcesPath)) {
      const sources = (await readJson(sourcesPath)) as { id: string }[];
      await writeFile(resolve(staging, 'assets/sources.json'), formatJson(sources.filter((source) => used.has(source.id))));
    }
    for (const notice of ['CREDITS.md', 'source/CC0-1.0.txt']) {
      if (!(await exists(resolve(kitAssets, notice)))) continue;
      await mkdir(dirname(resolve(staging, 'assets', notice)), { recursive: true });
      await copyFile(resolve(kitAssets, notice), resolve(staging, 'assets', notice));
    }
    const validation = await validateProject(staging);
    if (!validation.ok) throw new ScaffoldError('TEMPLATE_BROKEN', `A project made from ${template.id} does not validate: ${validation.problems.map((problem) => `${problem.file}: ${problem.message}`).join('; ')}`);
    if (await exists(target)) await rmdir(target);
    await rename(staging, target);
    return { ...planned, dryRun: false, validation };
  } finally {
    await rm(staging, { recursive: true, force: true });
  }
}

const sha256Of = (path: string) => new Promise<string>((done, fail) => {
  const hash = createHash('sha256');
  createReadStream(path).on('data', (chunk) => hash.update(chunk)).on('error', fail).on('end', () => done(hash.digest('hex')));
});

/**
 * Checks a whole project without running it: every scene with its content and art profiles,
 * every asset file against its manifest entry, and every scenario. Lists every problem found.
 */
export async function validateProject(projectDir: string): Promise<ValidationReport> {
  const root = resolve(projectDir);
  const problems: Problem[] = [];
  const report = (): ValidationReport => ({ ok: problems.length === 0, scenes, assets, scenarios, characters, problems });
  const scenes: string[] = [];
  const scenarios: string[] = [];
  const characters: string[] = [];
  let assets = 0;
  let project: { scenes?: Record<string, string>; assetManifest?: string };
  try {
    project = (await readJson(resolve(root, 'project.json'))) as typeof project;
  } catch (error) {
    problems.push({ file: 'project.json', message: (error as Error).message });
    return report();
  }

  const sceneIds = new Set<string>();
  // Scenes with problems of their own, so their scenarios are not reported as well.
  const brokenIds = new Set<string>();
  for (const [name, path] of Object.entries(project.scenes ?? {})) {
    try {
      const data = await loadProject(root, name);
      scenes.push(name);
      sceneIds.add(data.scene.id);
    } catch (error) {
      problems.push({ file: path, message: (error as Error).message });
      const raw = await readJson(resolve(root, path)).catch(() => null) as { id?: unknown } | null;
      if (typeof raw?.id === 'string') brokenIds.add(raw.id);
    }
  }

  const manifestFile = project.assetManifest ?? 'assets/manifest.json';
  try {
    const manifest = parse(AssetManifest, await readJson(resolve(root, manifestFile)), 'asset manifest');
    for (const asset of manifest.assets) {
      const file = resolve(root, asset.uri);
      if (!file.startsWith(root + sep)) {
        problems.push({ file: manifestFile, message: `${asset.id} points outside the project, at ${asset.uri}` });
        continue;
      }
      const info = await stat(file).catch(() => null);
      if (!info?.isFile()) {
        problems.push({ file: manifestFile, message: `${asset.id} is missing: there is no ${asset.uri}` });
        continue;
      }
      if (info.size !== asset.bytes || (await sha256Of(file)) !== asset.sha256) {
        problems.push({ file: relative(root, file), message: `${asset.id} is not the file the manifest names: it has changed since it was imported` });
        continue;
      }
      assets += 1;
    }
  } catch (error) {
    problems.push({ file: manifestFile, message: (error as Error).message });
  }

  // Characters: each definition and its saved versions, and that its model is a VRM of the project.
  const characterDir = resolve(root, 'characters');
  const models = new Set<string>();
  try {
    for (const asset of (parse(AssetManifest, await readJson(resolve(root, manifestFile)), 'asset manifest')).assets) if (asset.kind === 'vrm') models.add(asset.id);
  } catch { /* reported above */ }
  for (const id of (await exists(characterDir)) ? (await readdir(characterDir)).sort() : []) {
    const file = `characters/${id}/character.json`;
    if (!(await exists(resolve(root, file)))) continue;
    const check = async (path: string, schema: typeof Character | typeof CharacterVersion) => {
      try {
        const checked = validate(schema, await readJson(resolve(root, path)));
        if (!checked.ok) { problems.push({ file: path, message: checked.errors.join('; ') }); return null; }
        const character = 'character' in checked.value ? checked.value.character : checked.value;
        if (!models.has(character.model.asset)) problems.push({ file: path, message: `Its model ${character.model.asset} is not a VRM asset of the project` });
        return character;
      } catch (error) {
        problems.push({ file: path, message: (error as Error).message });
        return null;
      }
    };
    const character = await check(file, Character);
    if (character && character.id !== id) problems.push({ file, message: `It says its ID is ${character.id}, but its folder is ${id}` });
    const versionDir = resolve(characterDir, id, 'versions');
    for (const name of (await exists(versionDir)) ? (await readdir(versionDir)).filter((entry) => entry.endsWith('.json')).sort() : []) await check(`characters/${id}/versions/${name}`, CharacterVersion);
    if (character) characters.push(id);
  }

  const scenarioDir = resolve(root, 'scenarios');
  const scenarioFiles = (await exists(scenarioDir)) ? (await readdir(scenarioDir)).filter((name) => name.endsWith('.scenario.json')).sort() : [];
  for (const name of scenarioFiles) {
    const file = `scenarios/${name}`;
    try {
      const checked = validate(Scenario, await readJson(resolve(root, file)));
      if (!checked.ok) {
        problems.push({ file, message: checked.errors.join('; ') });
        continue;
      }
      if (sceneIds.has(checked.value.scene)) scenarios.push(checked.value.id);
      else if (!brokenIds.has(checked.value.scene)) problems.push({ file, message: `It plays scene ${checked.value.scene}, which the project does not have` });
    } catch (error) {
      problems.push({ file, message: (error as Error).message });
    }
  }
  return report();
}
