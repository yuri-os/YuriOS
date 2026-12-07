import { mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';

/** Downloads map tiles once, keeping them on disk so a second import of nearby land is offline. */
export class TileCache {
  readonly dir: string | null;
  private readonly fetcher: typeof fetch;
  private readonly log: (message: string) => void;
  private active = 0;
  private readonly waiting: (() => void)[] = [];
  private readonly limit: number;
  downloaded = 0;
  cached = 0;

  constructor(options: { dir: string | null; fetch?: typeof fetch; log?: (message: string) => void; concurrency?: number }) {
    this.dir = options.dir;
    this.fetcher = options.fetch ?? fetch;
    this.log = options.log ?? (() => {});
    this.limit = options.concurrency ?? 6;
  }

  /** The bytes at `url`, kept under `key`. A 404 is an empty tile, which map servers use for open sea. */
  async get(url: string, key: string): Promise<Uint8Array | null> {
    const path = this.dir ? join(this.dir, key) : null;
    if (path) {
      try {
        const bytes = new Uint8Array(await readFile(path));
        this.cached++;
        return bytes.byteLength ? bytes : null;
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
      }
    }
    await this.slot();
    try {
      let lastError: unknown = null;
      for (let attempt = 0; attempt < 4; attempt++) {
        try {
          const response = await this.fetcher(url, { headers: { 'user-agent': 'Yuri3DEngine-world-import/1' } });
          if (response.status === 404 || response.status === 204) {
            await this.keep(path, new Uint8Array(0));
            return null;
          }
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          const bytes = new Uint8Array(await response.arrayBuffer());
          await this.keep(path, bytes);
          this.downloaded++;
          return bytes;
        } catch (error) {
          lastError = error;
          await new Promise((done) => setTimeout(done, 500 * 2 ** attempt));
        }
      }
      throw new Error(`Could not download ${url}: ${String(lastError)}`);
    } finally {
      this.release();
    }
  }

  private async keep(path: string | null, bytes: Uint8Array): Promise<void> {
    if (!path) return;
    await mkdir(dirname(path), { recursive: true });
    const temp = `${path}.part`;
    await writeFile(temp, bytes);
    await rename(temp, path);
  }

  private async slot(): Promise<void> {
    if (this.active < this.limit) {
      this.active++;
      return;
    }
    await new Promise<void>((done) => this.waiting.push(done));
    this.active++;
  }

  private release(): void {
    this.active--;
    const next = this.waiting.shift();
    if (next) next();
    if (this.downloaded > 0 && this.downloaded % 20 === 0) this.log(`  ${this.downloaded} tiles downloaded`);
  }
}
