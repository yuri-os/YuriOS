import { copyFile, mkdir, readdir, rm, stat, writeFile } from 'node:fs/promises';
import { dirname, relative, resolve, sep } from 'node:path';

/** Where backups go inside a project. `.yuri3d/` is not committed. */
export const BACKUP_DIR = '.yuri3d/backups';
const KEEP_SESSIONS = 20;

/** Anything that can keep a file as it was before it is first replaced. */
export interface FileBackups {
  keep(file: string, contents?: string): Promise<void>;
}

/**
 * Keeps each project file as it was before this session first replaced it, in one folder per session
 * under `.yuri3d/backups`, so a change can be recovered after its undo history is gone. Only the
 * newest twenty sessions are kept.
 */
export class Backups implements FileBackups {
  readonly folder: string;
  private readonly projectDir: string;
  private readonly kept = new Set<string>();
  private pruned = false;

  constructor(projectDir: string, now = new Date()) {
    this.projectDir = resolve(projectDir);
    this.folder = resolve(this.projectDir, BACKUP_DIR, now.toISOString().replace(/[:.]/g, '-'));
  }

  /** `contents` is what the file holds now, when the caller has already read it. A file that does not exist yet has nothing to keep. */
  async keep(file: string, contents?: string): Promise<void> {
    const path = resolve(file);
    if (this.kept.has(path) || !path.startsWith(this.projectDir + sep) || path.startsWith(resolve(this.projectDir, '.yuri3d') + sep)) return;
    const target = resolve(this.folder, relative(this.projectDir, path));
    if (contents === undefined && !(await stat(path).catch(() => null))?.isFile()) return;
    await mkdir(dirname(target), { recursive: true });
    if (contents === undefined) await copyFile(path, target);
    else await writeFile(target, contents);
    this.kept.add(path);
    if (!this.pruned) {
      this.pruned = true;
      await this.prune();
    }
  }

  private async prune(): Promise<void> {
    const root = resolve(this.projectDir, BACKUP_DIR);
    const sessions = (await readdir(root).catch(() => [] as string[])).sort();
    for (const old of sessions.slice(0, Math.max(0, sessions.length - KEEP_SESSIONS))) await rm(resolve(root, old), { recursive: true, force: true });
  }
}
