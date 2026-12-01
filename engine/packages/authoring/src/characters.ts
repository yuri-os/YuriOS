/**
 * A project's characters on disk: `characters/<id>/character.json` is the working copy and
 * `characters/<id>/versions/v001.json` onwards are its saved versions. A deleted character's folder
 * moves to `.yuri3d/deleted-characters`, from where it can be put back.
 */
import { mkdir, readFile, readdir, rename, rm, stat, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import {
  CHARACTER_SCHEMA_VERSION,
  Character,
  CharacterVersion,
  characterPaths,
  formatJson,
  slugForId,
  validate,
  type CharacterService,
  type CharacterSummary,
  type DeletedCharacter,
} from '@yuri3d/schema';
import type { FileBackups } from './backups.ts';

export const DELETED_CHARACTERS_DIR = '.yuri3d/deleted-characters';

export class CharacterError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

export interface CharacterStoreOptions {
  projectDir: string;
  backups?: FileBackups;
  now?: () => Date;
}

const readJson = async (file: string): Promise<unknown> => JSON.parse(await readFile(file, 'utf8'));
const exists = async (path: string) => !!(await stat(path).catch(() => null));
const ID = /^[a-z0-9][a-z0-9-]{0,63}$/;

export class CharacterStore implements CharacterService {
  private readonly projectDir: string;
  private readonly backups: FileBackups | undefined;
  private readonly now: () => Date;

  constructor(options: CharacterStoreOptions) {
    this.projectDir = resolve(options.projectDir);
    this.backups = options.backups;
    this.now = options.now ?? (() => new Date());
  }

  private path(relative: string): string {
    return resolve(this.projectDir, relative);
  }

  private checkId(id: string): string {
    if (!ID.test(id)) throw new CharacterError('BAD_ID', `${JSON.stringify(id)} is not a character ID. Use lower-case letters, digits and hyphens`);
    return id;
  }

  private async read(file: string, label: string): Promise<Character> {
    let raw: unknown;
    try {
      raw = await readJson(file);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') throw new CharacterError('NO_CHARACTER', `There is no ${label}`);
      throw new CharacterError('UNREADABLE_CHARACTER', `${label} is not valid JSON: ${(error as Error).message}`);
    }
    const version = (raw as { schemaVersion?: unknown } | null)?.schemaVersion;
    if (typeof version === 'number' && version > CHARACTER_SCHEMA_VERSION) throw new CharacterError('NEWER_FORMAT', `${label} is in format ${version}, from a newer version of the engine, which reads format ${CHARACTER_SCHEMA_VERSION}. It was not opened or changed`);
    const checked = validate(Character, raw);
    if (!checked.ok) throw new CharacterError('INVALID_CHARACTER', `${label} is not a valid character: ${checked.errors.join('; ')}`);
    return checked.value;
  }

  private async write(file: string, value: unknown): Promise<void> {
    await this.backups?.keep(file);
    await mkdir(dirname(file), { recursive: true });
    await writeFile(file, formatJson(value));
  }

  private async ids(): Promise<string[]> {
    const names = await readdir(this.path('characters')).catch(() => [] as string[]);
    const found: string[] = [];
    for (const name of names.sort()) if (ID.test(name) && await exists(this.path(characterPaths(name).file))) found.push(name);
    return found;
  }

  private async versionNumbers(id: string): Promise<number[]> {
    const names = await readdir(this.path(`${characterPaths(id).folder}/versions`)).catch(() => [] as string[]);
    return names.map((name) => /^v(\d+)\.json$/.exec(name)).filter((match) => match !== null).map((match) => Number(match[1])).sort((a, b) => a - b);
  }

  /** The VRM assets of the project, by ID. */
  private async models(): Promise<Set<string>> {
    const project = await readJson(this.path('project.json')) as { assetManifest: string };
    const manifest = await readJson(this.path(project.assetManifest)) as { assets: { id: string; kind: string }[] };
    return new Set(manifest.assets.filter((asset) => asset.kind === 'vrm').map((asset) => asset.id));
  }

  private async checkModel(asset: string): Promise<void> {
    if (!(await this.models()).has(asset)) throw new CharacterError('NOT_A_CHARACTER_MODEL', `${asset} is not a VRM asset of this project. Import the model first`);
  }

  /** Scene names whose actors use each character. */
  private async uses(): Promise<Map<string, string[]>> {
    const project = await readJson(this.path('project.json')) as { scenes: Record<string, string> };
    const uses = new Map<string, string[]>();
    for (const [name, file] of Object.entries(project.scenes)) {
      const scene = await readJson(this.path(file)).catch(() => null) as { entities?: { components?: { avatar?: { character?: string } } }[] } | null;
      for (const entity of scene?.entities ?? []) {
        const id = entity.components?.avatar?.character;
        if (!id) continue;
        const list = uses.get(id) ?? [];
        if (!list.includes(name)) list.push(name);
        uses.set(id, list);
      }
    }
    return uses;
  }

  async list(): Promise<CharacterSummary[]> {
    const uses = await this.uses();
    const out: CharacterSummary[] = [];
    for (const id of await this.ids()) {
      const character = await this.read(this.path(characterPaths(id).file), `character ${id}`);
      const versions: CharacterSummary['versions'] = [];
      for (const number of await this.versionNumbers(id)) {
        const saved = await this.getVersion(id, number);
        versions.push({ version: number, saved: saved.saved, ...(saved.note ? { note: saved.note } : {}), asset: saved.character.model.asset });
      }
      out.push({ id, name: character.name, asset: character.model.asset, version: character.version, ...(character.parent ? { parent: character.parent } : {}), versions, usedBy: uses.get(id) ?? [] });
    }
    return out;
  }

  async get(id: string): Promise<Character> {
    return this.read(this.path(characterPaths(this.checkId(id)).file), `character ${id}`);
  }

  async getVersion(id: string, version: number): Promise<CharacterVersion> {
    const file = this.path(characterPaths(this.checkId(id)).version(version));
    let raw: unknown;
    try {
      raw = await readJson(file);
    } catch {
      throw new CharacterError('NO_VERSION', `Character ${id} has no version ${version}`);
    }
    const checked = validate(CharacterVersion, raw);
    if (!checked.ok) throw new CharacterError('INVALID_CHARACTER', `Version ${version} of ${id} is not valid: ${checked.errors.join('; ')}`);
    return checked.value;
  }

  private async freeId(wanted: string | undefined, name: string): Promise<string> {
    if (wanted !== undefined) {
      this.checkId(wanted);
      if (await exists(this.path(characterPaths(wanted).folder))) throw new CharacterError('CHARACTER_EXISTS', `There is already a character ${wanted}`);
      return wanted;
    }
    const base = slugForId(name).replace(/[._]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48) || 'character';
    for (let n = 1; ; n++) {
      const id = n === 1 ? base : `${base}-${n}`;
      if (ID.test(id) && !(await exists(this.path(characterPaths(id).folder)))) return id;
    }
  }

  async create(request: { id?: string; name: string; asset: string }): Promise<Character> {
    await this.checkModel(request.asset);
    const id = await this.freeId(request.id, request.name);
    const character: Character = { schemaVersion: CHARACTER_SCHEMA_VERSION, id, name: request.name, model: { asset: request.asset }, version: 0 };
    return this.put(character);
  }

  private async put(character: Character): Promise<Character> {
    const checked = validate(Character, character);
    if (!checked.ok) throw new CharacterError('INVALID_CHARACTER', `Not a valid character: ${checked.errors.join('; ')}`);
    await this.write(this.path(characterPaths(character.id).file), character);
    return character;
  }

  async save(character: Character): Promise<Character> {
    const checked = validate(Character, character);
    if (!checked.ok) throw new CharacterError('INVALID_CHARACTER', `Not a valid character: ${checked.errors.join('; ')}`);
    const current = await this.get(character.id);
    if (character.model.asset !== current.model.asset) await this.checkModel(character.model.asset);
    const ids = new Set<string>();
    for (const animation of character.animations ?? []) {
      if (ids.has(animation.id)) throw new CharacterError('DUPLICATE_ANIMATION', `Two animations are called ${animation.id}`);
      ids.add(animation.id);
    }
    // the store decides these, so a stale page cannot move a character back a version
    const { parent: _parent, ...rest } = character;
    return this.put({ ...rest, version: current.version, ...(current.parent ? { parent: current.parent } : {}) });
  }

  async saveVersion(id: string, note?: string): Promise<CharacterVersion> {
    const current = await this.get(id);
    const numbers = await this.versionNumbers(id);
    const version = (numbers[numbers.length - 1] ?? 0) + 1;
    const character = { ...current, version };
    const saved: CharacterVersion = { version, saved: this.now().toISOString(), ...(note?.trim() ? { note: note.trim() } : {}), character };
    await this.write(this.path(characterPaths(id).version(version)), saved);
    await this.put(character);
    return saved;
  }

  async restoreVersion(id: string, version: number): Promise<Character> {
    const saved = await this.getVersion(id, version);
    await this.checkModel(saved.character.model.asset);
    return this.put({ ...saved.character, id, version });
  }

  async deleteVersion(id: string, version: number): Promise<void> {
    await this.getVersion(id, version);
    const file = this.path(characterPaths(id).version(version));
    await this.backups?.keep(file);
    await rm(file);
  }

  async clone(id: string, request: { id?: string; name: string; version?: number }): Promise<Character> {
    const source = request.version === undefined ? await this.get(id) : (await this.getVersion(id, request.version)).character;
    const newId = await this.freeId(request.id, request.name);
    const { parent: _parent, ...rest } = source;
    return this.put({ ...rest, id: newId, name: request.name, version: 0, parent: { id, version: request.version ?? source.version } });
  }

  async remove(id: string): Promise<DeletedCharacter> {
    const character = await this.get(id);
    const scenes = (await this.uses()).get(id);
    if (scenes?.length) throw new CharacterError('CHARACTER_IN_USE', `${id} is used in ${scenes.map((scene) => `scene ${scene}`).join(', ')}. Take it out of ${scenes.length === 1 ? 'that scene' : 'those scenes'} first`);
    const deleted = this.now().toISOString();
    const entry = `${deleted.replace(/[:.]/g, '-')}_${id}`;
    const target = this.path(`${DELETED_CHARACTERS_DIR}/${entry}`);
    await mkdir(dirname(target), { recursive: true });
    await rename(this.path(characterPaths(id).folder), target);
    return { entry, id, name: character.name, deleted };
  }

  async deleted(): Promise<DeletedCharacter[]> {
    const names = await readdir(this.path(DELETED_CHARACTERS_DIR)).catch(() => [] as string[]);
    const out: DeletedCharacter[] = [];
    for (const entry of names.sort().reverse()) {
      const match = /^(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-\d+Z)_([a-z0-9-]+)$/.exec(entry);
      if (!match) continue;
      const character = await this.read(this.path(`${DELETED_CHARACTERS_DIR}/${entry}/character.json`), `deleted character ${match[2]}`).catch(() => null);
      if (character) out.push({ entry, id: match[2]!, name: character.name, deleted: match[1]!.replace(/T(\d\d)-(\d\d)-(\d\d)-(\d+)Z$/, 'T$1:$2:$3.$4Z') });
    }
    return out;
  }

  async restore(entry: string): Promise<Character> {
    const found = (await this.deleted()).find((candidate) => candidate.entry === entry);
    if (!found) throw new CharacterError('NO_DELETED_CHARACTER', `Nothing was deleted as ${entry}`);
    if (await exists(this.path(characterPaths(found.id).folder))) throw new CharacterError('CHARACTER_EXISTS', `There is already a character ${found.id}. Delete or rename it first`);
    await mkdir(this.path('characters'), { recursive: true });
    await rename(this.path(`${DELETED_CHARACTERS_DIR}/${entry}`), this.path(characterPaths(found.id).folder));
    return this.get(found.id);
  }
}
