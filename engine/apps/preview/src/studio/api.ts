/** The studio's calls to the preview server: the project's characters, model import, and the companion relay. */
import type { AssetEntry, AssetManifest, Character, CharacterSummary, CharacterVersion, CompanionCommand, CompanionEvent, DeletedCharacter } from '@yuri3d/schema';

export class ApiError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

export class StudioApi {
  readonly token: string;
  constructor(token: string) {
    this.token = token;
  }

  private async post<T>(operation: string, body: unknown): Promise<T> {
    const response = await fetch(`/characters/${operation}?token=${encodeURIComponent(this.token)}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
    const answer = await response.json().catch(() => null) as { ok: boolean; result?: T; code?: string; message?: string } | null;
    if (!answer?.ok) throw new ApiError(answer?.code ?? 'FAILED', answer?.message ?? `The server answered ${response.status}`);
    return answer.result as T;
  }

  list = () => this.post<{ characters: CharacterSummary[]; deleted: DeletedCharacter[] }>('list', {});
  get = async (id: string) => (await this.post<{ character: Character }>('get', { id })).character;
  version = (id: string, version: number) => this.post<CharacterVersion>('version', { id, version });
  create = async (name: string, asset: string) => (await this.post<{ character: Character }>('create', { name, asset })).character;
  save = async (character: Character) => (await this.post<{ character: Character }>('save', { character })).character;
  saveVersion = (id: string, note: string) => this.post<CharacterVersion>('saveVersion', { id, note });
  restoreVersion = async (id: string, version: number) => (await this.post<{ character: Character }>('restoreVersion', { id, version })).character;
  deleteVersion = (id: string, version: number) => this.post<object>('deleteVersion', { id, version });
  clone = async (id: string, name: string, version?: number) => (await this.post<{ character: Character }>('clone', { id, name, ...(version !== undefined ? { version } : {}) })).character;
  remove = (id: string) => this.post<{ deleted: DeletedCharacter }>('remove', { id });
  restore = async (entry: string) => (await this.post<{ character: Character }>('restore', { entry })).character;
  report = (character: string, event: CompanionEvent) => this.post<object>('event', { character, event }).catch(() => undefined);

  /** The project's asset list, read from its files. */
  async manifest(): Promise<AssetManifest> {
    const project = await (await fetch('/world/project.json', { cache: 'no-store' })).json() as { assetManifest: string };
    return await (await fetch(`/world/${project.assetManifest}`, { cache: 'no-store' })).json() as AssetManifest;
  }

  /** Copies a VRM file into the project as a new asset in the Characters category. */
  async importModel(file: File, id?: string): Promise<AssetEntry> {
    const query = new URLSearchParams({ token: this.token, name: file.name, category: 'Characters', large: '1', ...(id ? { id } : {}) });
    const response = await fetch(`/assets/import?${query}`, { method: 'POST', body: file });
    const answer = await response.json().catch(() => null) as { ok: boolean; result?: { asset: AssetEntry }; code?: string; message?: string } | null;
    if (!answer?.ok) throw new ApiError(answer?.code ?? 'IMPORT_FAILED', answer?.message ?? `The server answered ${response.status}`);
    return answer.result!.asset;
  }

  /** Commands a host sends through the agent bridge or, later, a YuriOS connector. */
  listen(onCommand: (command: CompanionCommand, character: string | null) => void): () => void {
    const stream = new EventSource(`/characters/commands?token=${encodeURIComponent(this.token)}`);
    stream.onmessage = (message) => {
      const { command, character } = JSON.parse(message.data as string) as { command: CompanionCommand; character: string | null };
      onCommand(command, character);
    };
    return () => stream.close();
  }
}
