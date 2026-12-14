import { createHash, randomBytes } from 'node:crypto';
import { copyFile, mkdir, readFile, readdir, rename, rm, rmdir, stat, writeFile } from 'node:fs/promises';
import { readFileSync, rmSync } from 'node:fs';
import { basename, dirname, extname, resolve, sep } from 'node:path';
import { AssetCategory, AssetLabel, AssetTags, SCHEMA_VERSION, cleanCategory, cleanTags, validate, type AssetChanges, type AssetEntry, type AssetImportRequest, type AssetJobService, type AssetManifest, type AssetProvenance, type AssetUsage, type DeletedAsset, type GenerationJob, type GenerationRequest, type ModelMetrics, type TSchema } from '@yuri3d/schema';
import { AssetImportError, DEFAULT_MODEL_BUDGET, GeneratorError, describedBy, inspectGlb, inspectImage, inspectVrm, inspectVrma, runImport, type AssetSource, type GeneratorOutput, type GeneratorProvider, type ModelBudget } from './index.ts';
import { IMPORTABLE_EXTENSIONS, filesOf, findMaterialUses, findUses, importedIdFor, kindOfFile } from './library.ts';

const DEFAULT_TIMEOUT_MS = 10 * 60 * 1000;
const DEFAULT_ATTEMPTS = 2;
const JOB_DIR = '.yuri3d/jobs';
/** Names the process that runs this project's jobs, so that a second one never runs them too. */
const RUNNER_LOCK = 'runner.lock';
/** Deleted assets wait here, with their files, until restored or cleared by hand. */
const DELETED_DIR = '.yuri3d/deleted';
const ASSET_ID = /^[A-Za-z0-9._-]{1,128}$/;
const UNLIMITED: ModelBudget = { triangles: Number.MAX_SAFE_INTEGER, materials: Number.MAX_SAFE_INTEGER, textures: Number.MAX_SAFE_INTEGER };

/** A prop is a model, and the rest are pictures. */
const kindOf = (category: GenerationRequest['category']): 'glb' | 'image' => (category === 'prop' ? 'glb' : 'image');

export class JobError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

/** Whether a process is still running. One owned by another user still counts. */
function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'EPERM';
  }
}

const sha256 = (data: Uint8Array | string): string => createHash('sha256').update(data).digest('hex');

/** The same value gives the same text, whatever order its keys were written in. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value !== null && typeof value === 'object') {
    const entries = Object.entries(value).filter(([, item]) => item !== undefined).sort(([a], [b]) => (a < b ? -1 : 1));
    return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonical(item)}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

async function writeWhole(path: string, data: string | Uint8Array): Promise<void> {
  await mkdir(dirname(path), { recursive: true });
  const partial = `${path}.${randomBytes(4).toString('hex')}.partial`;
  try {
    await writeFile(partial, data);
    await rename(partial, path);
  } catch (error) {
    await rm(partial, { force: true });
    throw error;
  }
}

export interface GenerationJobsOptions {
  projectDir: string;
  providers: readonly GeneratorProvider[];
  /** Replaces a whole file. Replaceable so that tests can make a write fail. */
  write?: (path: string, data: string | Uint8Array) => Promise<void>;
  /** Told each manifest written, so a running world can offer a new asset at once. */
  onManifest?: (manifest: AssetManifest) => void;
  /** Keeps the asset list, sources and report as they were before they are first replaced. */
  backups?: { keep(file: string): Promise<void> };
  /** Assets the engine plays without a file naming them, which can never be deleted. */
  requiredAssets?: readonly string[];
  /** Other folders of JSON that name this project's assets, such as the templates of the starter kit. */
  alsoUsedBy?: readonly string[];
}

/**
 * Runs generation one job at a time and away from the simulation. A result is validated before it is
 * registered, and registering replaces the manifest only if every asset still imports, so a failed job
 * never replaces a working asset. Jobs are stored in the project, so a restart carries on with any that
 * had not finished.
 *
 * Only one process runs a project's jobs: the first to start holds `.yuri3d/jobs/runner.lock`. Another
 * process, such as the preview opened while a tool generates, lists the jobs but refuses new ones with
 * `BUSY` until that process ends. Then it takes over, with whatever the other left unfinished.
 */
export class GenerationJobs implements AssetJobService {
  private readonly projectDir: string;
  private readonly assetsDir: string;
  private readonly providers: Map<string, GeneratorProvider>;
  private readonly write: (path: string, data: string | Uint8Array) => Promise<void>;
  private readonly onManifest: (manifest: AssetManifest) => void;
  private readonly backups: { keep(file: string): Promise<void> } | undefined;
  private readonly requiredAssets: readonly string[];
  private readonly alsoUsedBy: readonly string[];
  private readonly jobs = new Map<string, GenerationJob>();
  private readonly waiting: string[] = [];
  private readonly controllers = new Map<string, { abort: AbortController; reason: 'cancel' | 'stop' | null }>();
  private running = false;
  private stopped = false;
  /** Whether this process holds the runner lock. */
  private owner = false;
  /** Set when another process held the lock at start, so its unfinished jobs are not queued here. */
  private heldBy: number | null = null;
  /** Everything that changes sources or the manifest runs here, one at a time. */
  private registry: Promise<unknown> = Promise.resolve();
  /** Saves of a job's record run in order, so an older state cannot land last. */
  private saves: Promise<unknown> = Promise.resolve();
  private idleWaiters: (() => void)[] = [];

  constructor(options: GenerationJobsOptions) {
    this.projectDir = resolve(options.projectDir);
    this.assetsDir = resolve(this.projectDir, 'assets');
    this.providers = new Map(options.providers.map((provider) => [provider.id, provider]));
    this.write = options.write ?? writeWhole;
    this.onManifest = options.onManifest ?? (() => {});
    this.backups = options.backups;
    this.requiredAssets = options.requiredAssets ?? [];
    this.alsoUsedBy = options.alsoUsedBy ?? [];
  }

  /**
   * Loads stored jobs, and queues again any that a previous run did not finish, unless another process
   * that is still running holds the runner lock. Then they are only listed.
   */
  async start(): Promise<void> {
    await this.load();
    if (await this.claim()) this.resume();
    else console.warn(`Process ${this.heldBy} runs the generation jobs of ${this.projectDir}, so this one only lists them`);
  }

  private async load(): Promise<void> {
    const dir = resolve(this.projectDir, JOB_DIR);
    const names = await readdir(dir).catch(() => [] as string[]);
    for (const name of names.filter((candidate) => candidate.endsWith('.json')).sort()) {
      try {
        const job = JSON.parse(await readFile(resolve(dir, name), 'utf8')) as GenerationJob;
        this.jobs.set(job.id, job);
      } catch {
        console.warn(`Skipping unreadable job record ${name}`);
      }
    }
  }

  private resume(): void {
    for (const job of this.jobs.values()) {
      if ((job.state === 'queued' || job.state === 'running') && !this.waiting.includes(job.id)) {
        job.state = 'queued';
        job.progress = 0;
        this.waiting.push(job.id);
      }
    }
    this.pump();
  }

  /** Takes the runner lock, unless a process that is still running has it. A lock left by one that has ended is taken over. */
  private async claim(): Promise<boolean> {
    if (this.owner) return true;
    const lock = resolve(this.projectDir, JOB_DIR, RUNNER_LOCK);
    await mkdir(dirname(lock), { recursive: true });
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        // `wx` fails if the file exists, so of two processes starting together only one gets it.
        await writeFile(lock, JSON.stringify({ pid: process.pid, dir: this.projectDir, since: new Date().toISOString() }), { flag: 'wx' });
        this.owner = true;
        this.heldBy = null;
        return true;
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
      }
      const holder = await readFile(lock, 'utf8').then((text) => JSON.parse(text) as { pid?: unknown; dir?: unknown }, () => ({}) as { pid?: unknown; dir?: unknown });
      // A lock copied with the project names a process that runs another folder, so it does not count.
      const here = holder.dir === this.projectDir;
      // A second runner in the same process is allowed, as a restart in a test is.
      if (here && holder.pid === process.pid) {
        this.owner = true;
        this.heldBy = null;
        return true;
      }
      if (here && typeof holder.pid === 'number' && alive(holder.pid)) {
        this.heldBy = holder.pid;
        return false;
      }
      await rm(lock, { force: true });
    }
    return false;
  }

  /** Makes sure this process runs the jobs, taking over from one that has ended with what it left unfinished. */
  private async takeQueue(): Promise<void> {
    if (this.owner) return;
    const listedOnly = this.heldBy !== null;
    if (!(await this.claim())) {
      throw new JobError('BUSY', `Process ${this.heldBy} runs this project's generation jobs. Wait for it to finish or stop it, or send the request to it: the preview takes asset.generate on its bridge.`);
    }
    if (listedOnly) {
      await this.load();
      this.resume();
    }
  }

  /** Stops work without recording an outcome, so the next start carries on with it. */
  dispose(): void {
    this.stopped = true;
    for (const controller of this.controllers.values()) {
      controller.reason ??= 'stop';
      controller.abort.abort();
    }
    if (this.owner) {
      this.owner = false;
      const lock = resolve(this.projectDir, JOB_DIR, RUNNER_LOCK);
      try {
        if ((JSON.parse(readFileSync(lock, 'utf8')) as { pid?: unknown }).pid === process.pid) rmSync(lock, { force: true });
      } catch {
        // Already gone, or never written.
      }
    }
  }

  /** Resolves once nothing is queued or running. */
  whenIdle(): Promise<void> {
    if (!this.running && this.waiting.length === 0) return Promise.resolve();
    return new Promise((done) => this.idleWaiters.push(done));
  }

  async submit(request: GenerationRequest): Promise<GenerationJob & { duplicate: boolean }> {
    const provider = this.providers.get(request.provider);
    if (!provider) throw new JobError('UNKNOWN_PROVIDER', `No provider called ${request.provider}. This host has: ${[...this.providers.keys()].join(', ')}`);
    const categories = provider.categories ?? ['prop'];
    if (!categories.includes(request.category)) throw new JobError('WRONG_CATEGORY', `${provider.id} makes ${categories.join(' and ')}, not ${request.category}`);
    await this.takeQueue();
    const sources = await this.readSources();
    const existing = sources.find((source) => source.id === request.assetId);
    if (existing && existing.kind !== kindOf(request.category)) throw new JobError('WRONG_KIND', `${request.assetId} is a ${existing.kind}, so a ${request.category} cannot replace it`);
    for (const hash of request.references ?? []) {
      if (!sources.some((source) => source.sha256 === hash)) throw new JobError('UNKNOWN_REFERENCE', `No asset has the SHA-256 ${hash}`);
    }

    const key = this.keyOf(request, provider);
    for (const job of this.jobs.values()) {
      if (job.key !== key) continue;
      const pending = job.state === 'queued' || job.state === 'running';
      if (pending || (job.state === 'succeeded' && job.result?.sha256 === existing?.sha256)) return { ...job, duplicate: true };
    }

    const job: GenerationJob = { id: `job-${randomBytes(8).toString('hex')}`, state: 'queued', progress: 0, attempts: 0, request, key };
    this.jobs.set(job.id, job);
    await this.save(job);
    this.waiting.push(job.id);
    this.pump();
    return { ...job, duplicate: false };
  }

  status(id: string): GenerationJob {
    const job = this.jobs.get(id);
    if (!job) throw new JobError('NOT_FOUND', `No job ${id}`);
    return { ...job };
  }

  list(): GenerationJob[] {
    return [...this.jobs.values()].map((job) => ({ ...job }));
  }

  async cancel(id: string): Promise<GenerationJob> {
    await this.takeQueue();
    const job = this.jobs.get(id);
    if (!job) throw new JobError('NOT_FOUND', `No job ${id}`);
    if (job.state === 'queued') {
      this.waiting.splice(this.waiting.indexOf(id), 1);
      job.state = 'cancelled';
      await this.save(job);
    } else if (job.state === 'running') {
      const controller = this.controllers.get(id);
      if (controller) {
        controller.reason = 'cancel';
        controller.abort.abort();
      }
    } else {
      throw new JobError('ALREADY_FINISHED', `Job ${id} already ${job.state}`);
    }
    return { ...job };
  }

  rollback(assetId: string): Promise<{ assetId: string; file: string; sha256: string }> {
    return this.exclusive(async () => {
      const sources = await this.readSources();
      const index = sources.findIndex((source) => source.id === assetId);
      if (index < 0) throw new JobError('NOT_FOUND', `No asset ${assetId}`);
      const revisions = sources[index]!.revisions ?? [];
      const previous = revisions.at(-1);
      if (!previous) throw new JobError('NO_PREVIOUS_REVISION', `${assetId} has no earlier revision`);
      const rest = revisions.slice(0, -1);
      sources[index] = { ...previous, ...(rest.length ? { revisions: rest } : {}) };
      await this.commitSources(sources);
      return { assetId, file: previous.file, sha256: previous.sha256 };
    });
  }

  reimport(): ReturnType<AssetJobService['reimport']> {
    return this.exclusive(async () => {
      const sources = await this.readSources();
      const { report, assets } = this.runImport(sources);
      for (const name of ['import-report.json', 'manifest.json']) await this.backups?.keep(resolve(this.assetsDir, name));
      await this.write(resolve(this.assetsDir, 'import-report.json'), `${JSON.stringify(report, null, 2)}\n`);
      if (report.ok) {
        await this.write(resolve(this.assetsDir, 'manifest.json'), `${JSON.stringify({ schemaVersion: SCHEMA_VERSION, assets }, null, 2)}\n`);
        this.announce({ schemaVersion: SCHEMA_VERSION, assets });
      }
      return report;
    });
  }

  // --- The library: importing, describing and deleting assets.

  importFile(request: AssetImportRequest): Promise<{ asset: AssetEntry; warnings: string[] }> {
    return this.exclusive(async () => {
      const fileName = basename(request.fileName);
      const kind = kindOfFile(fileName);
      if (!kind) throw new JobError('UNSUPPORTED_FILE', `${fileName} is not a kind of file the engine uses. It takes ${IMPORTABLE_EXTENSIONS.join(', ')} files. Export a .gltf or .fbx model as .glb first`);
      const { bytes } = request;
      const sources = await this.readSources();
      const sha = sha256(bytes);
      const same = sources.find((source) => source.sha256 === sha);
      if (same) throw new JobError('DUPLICATE_ASSET', `${fileName} is already in the project, as ${same.id}`);
      const taken = new Set(sources.map((source) => source.id));
      if (request.id !== undefined && (!ASSET_ID.test(request.id) || request.id === '.' || request.id === '..' || request.id.includes('..'))) throw new JobError('BAD_ASSET_ID', `${request.id} is not a usable ID. Use letters, digits, dots, dashes and underscores`);
      if (request.id !== undefined && taken.has(request.id)) throw new JobError('ASSET_EXISTS', `The project already has an asset called ${request.id}`);
      const id = request.id ?? importedIdFor(fileName, kind, request.texture === true, taken);
      const described = this.cleanChanges({ ...(request.label ? { label: request.label } : {}), ...(request.category ? { category: request.category } : {}), ...(request.tags ? { tags: request.tags } : {}) });

      // Every check runs before anything is written.
      let warnings: string[] = [];
      let budget: Partial<ModelBudget> | undefined;
      if (kind === 'glb') {
        if (request.allowLarge) {
          const { metrics } = inspectGlb(bytes, UNLIMITED);
          const over = { triangles: Math.max(DEFAULT_MODEL_BUDGET.triangles, metrics.triangles), materials: Math.max(DEFAULT_MODEL_BUDGET.materials, metrics.materials), textures: Math.max(DEFAULT_MODEL_BUDGET.textures, metrics.textures) };
          if (over.triangles !== DEFAULT_MODEL_BUDGET.triangles || over.materials !== DEFAULT_MODEL_BUDGET.materials || over.textures !== DEFAULT_MODEL_BUDGET.textures) budget = over;
        }
        warnings = inspectGlb(bytes, { ...DEFAULT_MODEL_BUDGET, ...budget }).warnings;
      } else if (kind === 'vrm') {
        warnings = inspectVrm(bytes).warnings;
      } else if (kind === 'vrma') {
        inspectVrma(bytes);
      } else {
        inspectImage(fileName, bytes);
      }

      const file = `runtime/imported/${id}/${sha.slice(0, 16)}${extname(fileName).toLowerCase()}`;
      const path = resolve(this.assetsDir, file);
      if (!path.startsWith(resolve(this.assetsDir, 'runtime/imported') + sep)) throw new JobError('BAD_ASSET_ID', `${id} cannot be used in a path`);
      const entry: AssetSource = { id, kind, file, sha256: sha, source: `Imported from ${fileName}`, ...describedBy(described), ...(budget ? { budget } : {}) };
      const existed = await stat(path).catch(() => null);
      if (!existed) await this.write(path, bytes);
      try {
        const assets = await this.commitSources([...sources, entry]);
        return { asset: assets.find((asset) => asset.id === id)!, warnings };
      } catch (error) {
        if (!existed) await this.removeFile(path);
        throw error;
      }
    });
  }

  describe(ids: readonly string[], changes: AssetChanges): Promise<{ assets: AssetEntry[] }> {
    return this.exclusive(async () => {
      const sources = await this.readSources();
      const clean = this.cleanChanges(changes);
      const wanted = new Set(ids);
      for (const id of wanted) if (!sources.some((source) => source.id === id)) throw new JobError('NOT_FOUND', `No asset ${id}`);
      for (const source of sources) {
        if (!wanted.has(source.id)) continue;
        for (const key of ['label', 'category', 'tags'] as const) {
          if (!(key in changes)) continue;
          const value = clean[key];
          if (value === undefined) delete source[key];
          else (source as unknown as Record<string, unknown>)[key] = value;
        }
      }
      // Names change nothing a check looks at, so the manifest is updated in place rather than imported again.
      const manifest = await this.readManifest();
      const described = new Map(sources.map((source) => [source.id, source]));
      const stale = manifest === null || [...wanted].some((id) => !manifest.assets.some((asset) => asset.id === id));
      if (stale) {
        const assets = await this.commitSources(sources);
        return { assets: assets.filter((asset) => wanted.has(asset.id)) };
      }
      const assets = manifest.assets.map((asset) => {
        if (!wanted.has(asset.id)) return asset;
        const { label: _label, category: _category, tags: _tags, ...rest } = asset;
        const source = described.get(asset.id)!;
        // The fields keep the place import gives them, after `source`.
        const ordered: Record<string, unknown> = {};
        for (const [key, value] of Object.entries(rest)) {
          ordered[key] = value;
          if (key === 'source') Object.assign(ordered, describedBy(source));
        }
        return ordered as AssetEntry;
      });
      await this.writeRegistry([
        ['sources.json', `${JSON.stringify(sources, null, 2)}\n`],
        ['manifest.json', `${JSON.stringify({ schemaVersion: SCHEMA_VERSION, assets }, null, 2)}\n`],
      ]);
      this.announce({ schemaVersion: SCHEMA_VERSION, assets });
      return { assets: assets.filter((asset) => wanted.has(asset.id)) };
    });
  }

  async usage(): Promise<AssetUsage> {
    const sources = await this.readSources();
    return {
      uses: await findUses({ projectDir: this.projectDir, ids: new Set(sources.map((source) => source.id)), required: this.requiredAssets, alsoUsedBy: this.alsoUsedBy }),
      materials: await findMaterialUses(this.projectDir),
    };
  }

  /**
   * Takes assets out of the project. Their records and files go to `.yuri3d/deleted` first, so `restore`
   * can bring them back, and a file another asset still names stays where it is.
   */
  remove(ids: readonly string[]): Promise<{ deleted: DeletedAsset[] }> {
    return this.exclusive(async () => {
      const sources = await this.readSources();
      const wanted = new Set(ids);
      for (const id of wanted) if (!sources.some((source) => source.id === id)) throw new JobError('NOT_FOUND', `No asset ${id}`);
      const uses = await findUses({ projectDir: this.projectDir, ids: wanted, required: this.requiredAssets, alsoUsedBy: this.alsoUsedBy });
      const used = [...wanted].filter((id) => uses[id]?.length);
      if (used.length) {
        const where = (id: string) => {
          const list = uses[id]!;
          if (list.some((use) => use.file === 'engine')) return `${id} is needed by the engine, which moves every character with it, so it cannot be deleted`;
          return `${id} is used by ${list[0]!.file} at ${list[0]!.path}${list.length > 1 ? ` and ${list.length - 1} more` : ''}. Take it out of there first`;
        };
        throw new JobError('ASSET_IN_USE', `Nothing was deleted. ${used.map(where).join('. ')}`);
      }

      const removed = sources.filter((source) => wanted.has(source.id));
      const remaining = sources.filter((source) => !wanted.has(source.id));
      const stamp = new Date().toISOString().replace(/[:.]/g, '-');
      const kept: { dir: string; record: DeletedAsset }[] = [];
      try {
        for (const source of removed) {
          const entry = `${stamp}-${source.id}`;
          const dir = resolve(this.projectDir, DELETED_DIR, entry);
          let bytes = 0;
          for (const file of filesOf(source)) {
            const from = this.assetPath(file);
            const size = (await stat(from).catch(() => null))?.size;
            if (size === undefined) continue;
            await mkdir(dirname(resolve(dir, 'files', file)), { recursive: true });
            await copyFile(from, resolve(dir, 'files', file));
            if (file === source.file) bytes = size;
          }
          const record: DeletedAsset = { entry, id: source.id, kind: source.kind, ...(source.label ? { label: source.label } : {}), ...(source.category ? { category: source.category } : {}), deletedAt: new Date().toISOString(), bytes };
          await this.write(resolve(dir, 'entry.json'), `${JSON.stringify({ ...record, source }, null, 2)}\n`);
          kept.push({ dir, record });
        }
        await this.commitSources(remaining);
      } catch (error) {
        for (const { dir } of kept) await rm(dir, { recursive: true, force: true });
        throw error;
      }
      // Only now is it safe to let the files go: the manifest no longer names them.
      const stillNamed = new Set(remaining.flatMap(filesOf));
      for (const source of removed) for (const file of filesOf(source)) if (!stillNamed.has(file)) await this.removeFile(this.assetPath(file));
      return { deleted: kept.map(({ record }) => record) };
    });
  }

  async deleted(): Promise<DeletedAsset[]> {
    const dir = resolve(this.projectDir, DELETED_DIR);
    const out: DeletedAsset[] = [];
    for (const entry of await readdir(dir).catch(() => [] as string[])) {
      try {
        const { source: _source, ...record } = JSON.parse(await readFile(resolve(dir, entry, 'entry.json'), 'utf8')) as DeletedAsset & { source: AssetSource };
        out.push({ ...record, entry });
      } catch {
        // Not a deleted asset's folder, or one cleared by hand.
      }
    }
    return out.sort((a, b) => (a.deletedAt < b.deletedAt ? 1 : -1));
  }

  restore(entry: string): Promise<{ asset: AssetEntry }> {
    return this.exclusive(async () => {
      if (!/^[A-Za-z0-9._-]+$/.test(entry) || entry === '.' || entry === '..' || entry.includes('..')) throw new JobError('NOT_FOUND', `No deleted asset ${entry}`);
      const deletedRoot = resolve(this.projectDir, DELETED_DIR);
      const dir = resolve(deletedRoot, entry);
      if (!dir.startsWith(deletedRoot + sep)) throw new JobError('NOT_FOUND', `No deleted asset ${entry}`);
      let source: AssetSource;
      try {
        source = (JSON.parse(await readFile(resolve(dir, 'entry.json'), 'utf8')) as { source: AssetSource }).source;
      } catch {
        throw new JobError('NOT_FOUND', `No deleted asset ${entry}`);
      }
      const sources = await this.readSources();
      if (sources.some((other) => other.id === source.id)) throw new JobError('ASSET_EXISTS', `The project has another asset called ${source.id} now. Delete or rename that one first`);
      const hashes = new Map<string, string>([...(source.revisions ?? []).map((revision) => [revision.file, revision.sha256] as const), [source.file, source.sha256]]);
      const written: string[] = [];
      try {
        for (const [file, hash] of hashes) {
          const to = this.assetPath(file);
          const from = resolve(dir, 'files', file);
          if (!await stat(from).catch(() => null)) continue;
          const there = await readFile(to).catch(() => null);
          if (there && sha256(there) === hash) continue;
          if (there) throw new JobError('FILE_EXISTS', `assets/${file} is another file now, so ${source.id} cannot be put back`);
          await mkdir(dirname(to), { recursive: true });
          await copyFile(from, to);
          written.push(to);
        }
        const assets = await this.commitSources([...sources, source]);
        await rm(dir, { recursive: true, force: true });
        return { asset: assets.find((asset) => asset.id === source.id)! };
      } catch (error) {
        for (const path of written) await this.removeFile(path);
        throw error;
      }
    });
  }

  /** Trims and tidies names, and refuses any the manifest could not hold. */
  private cleanChanges(changes: AssetChanges): { label?: string; category?: string; tags?: string[] } {
    const out: { label?: string; category?: string; tags?: string[] } = {};
    const check = (schema: TSchema, value: unknown, what: string) => {
      const result = validate(schema, value);
      if (!result.ok) throw new JobError('BAD_DESCRIPTION', `That ${what} cannot be used: ${result.errors[0]}`);
    };
    const label = typeof changes.label === 'string' ? changes.label.trim().replace(/\s+/g, ' ') : '';
    if (label) {
      check(AssetLabel, label, 'name');
      out.label = label;
    }
    const category = typeof changes.category === 'string' ? cleanCategory(changes.category) : '';
    if (category) {
      check(AssetCategory, category, 'category');
      out.category = category;
    }
    const tags = changes.tags ? cleanTags(changes.tags) : [];
    if (tags.length) {
      check(AssetTags, tags, 'set of tags');
      out.tags = tags;
    }
    return out;
  }

  /** A file the sources name, which must be inside the assets folder. */
  private assetPath(file: string): string {
    const path = resolve(this.assetsDir, file);
    if (!path.startsWith(this.assetsDir + sep)) throw new JobError('BAD_ASSET_FILE', `${file} is outside the assets folder`);
    return path;
  }

  /** Removes a file, and the folders the library made for it once they are empty. */
  private async removeFile(path: string): Promise<void> {
    await rm(path, { force: true });
    for (const root of ['runtime/imported', 'runtime/generated'].map((folder) => resolve(this.assetsDir, folder))) {
      if (!path.startsWith(root + sep)) continue;
      for (let dir = dirname(path); dir.startsWith(root + sep); dir = dirname(dir)) {
        if (await rmdir(dir).then(() => false, () => true)) break;
      }
    }
  }

  private async readManifest(): Promise<AssetManifest | null> {
    try {
      const manifest = JSON.parse(await readFile(resolve(this.assetsDir, 'manifest.json'), 'utf8')) as AssetManifest;
      return manifest.schemaVersion === SCHEMA_VERSION && Array.isArray(manifest.assets) ? manifest : null;
    } catch {
      return null;
    }
  }

  private keyOf(request: GenerationRequest, provider: GeneratorProvider): string {
    // How long to wait does not change what is made.
    const { timeoutMs: _timeout, maxAttempts: _attempts, ...identity } = request;
    return sha256(canonical({ identity, provider: provider.id, version: provider.version }));
  }

  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const result = this.registry.then(work);
    this.registry = result.catch(() => undefined);
    return result;
  }

  private save(job: GenerationJob): Promise<void> {
    const text = `${JSON.stringify(job, null, 2)}\n`;
    const result = this.saves.then(() => writeWhole(resolve(this.projectDir, JOB_DIR, `${job.id}.json`), text));
    this.saves = result.catch((error: unknown) => console.warn(`Could not store job ${job.id}: ${(error as Error).message}`));
    return this.saves as Promise<void>;
  }

  private async readSources(): Promise<AssetSource[]> {
    try {
      return JSON.parse(await readFile(resolve(this.assetsDir, 'sources.json'), 'utf8')) as AssetSource[];
    } catch {
      throw new JobError('NO_SOURCES', 'Could not read assets/sources.json');
    }
  }

  private runImport(sources: readonly AssetSource[]) {
    return runImport(sources, (file) => new Uint8Array(readFileSync(resolve(this.assetsDir, file))), sha256);
  }

  private pump(): void {
    if (this.running || this.stopped) return;
    const id = this.waiting.shift();
    if (!id) {
      for (const done of this.idleWaiters.splice(0)) done();
      return;
    }
    this.running = true;
    void this.run(this.jobs.get(id)!).finally(() => {
      this.running = false;
      this.pump();
      if (this.stopped) for (const done of this.idleWaiters.splice(0)) done();
    });
  }

  private async run(job: GenerationJob): Promise<void> {
    const provider = this.providers.get(job.request.provider);
    // Exists for the whole run, so a cancel between attempts is not lost.
    this.controllers.set(job.id, { abort: new AbortController(), reason: null });
    try {
      if (!provider) throw new JobError('UNKNOWN_PROVIDER', `No provider called ${job.request.provider}`);
      const reused = await this.earlierOutput(job);
      const output = reused ?? await this.generate(job, provider);
      if (this.stopped) return;
      delete job.stage;
      const checked = this.validate(job.request, output.bytes);
      const result = await this.exclusive(() => this.register(job, provider, output, checked.metrics, reused !== null));
      job.result = result;
      job.warnings = checked.warnings;
      job.progress = 1;
      job.state = 'succeeded';
      delete job.error;
    } catch (error) {
      if (this.stopped) return;
      const controller = this.controllers.get(job.id);
      if (controller?.reason === 'cancel') {
        job.state = 'cancelled';
      } else {
        job.state = 'failed';
        job.error = { code: (error as { code?: string }).code ?? 'GENERATION_FAILED', message: (error as Error).message };
      }
    } finally {
      this.controllers.delete(job.id);
    }
    await this.save(job);
  }

  /** A duplicate of a finished request reuses its output, because generation can be slow and costly. */
  private async earlierOutput(job: GenerationJob): Promise<GeneratorOutput | null> {
    for (const other of this.jobs.values()) {
      if (other === job || other.key !== job.key || other.state !== 'succeeded' || !other.result) continue;
      const path = resolve(this.assetsDir, other.result.file);
      if (!await stat(path).catch(() => null)) continue;
      const bytes = new Uint8Array(await readFile(path));
      if (sha256(bytes) !== other.result.sha256) continue;
      return { bytes, ...(job.request.seed === undefined ? {} : { seed: job.request.seed }) };
    }
    return null;
  }

  private async generate(job: GenerationJob, provider: GeneratorProvider): Promise<GeneratorOutput> {
    const attempts = job.request.maxAttempts ?? DEFAULT_ATTEMPTS;
    const timeoutMs = job.request.timeoutMs ?? provider.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    for (;;) {
      job.attempts += 1;
      job.state = 'running';
      job.progress = 0;
      delete job.stage;
      await this.save(job);
      try {
        return await this.attempt(job, provider, timeoutMs);
      } catch (error) {
        const retryable = error instanceof GeneratorError ? error.retryable : false;
        const controller = this.controllers.get(job.id);
        if (!retryable || controller?.reason || this.stopped || job.attempts >= attempts) throw error;
      }
    }
  }

  /** Races the provider, so one that ignores its signal still cannot hold up the queue. */
  private async attempt(job: GenerationJob, provider: GeneratorProvider, timeoutMs: number): Promise<GeneratorOutput> {
    const controller = this.controllers.get(job.id)!;
    if (controller.reason) throw new JobError('CANCELLED', 'The job was cancelled');
    const abort = new AbortController();
    controller.abort = abort;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stopped = new Promise<never>((_, reject) => {
      abort.signal.addEventListener('abort', () => {
        reject(controller.reason ? new JobError('CANCELLED', 'The job was cancelled') : new GeneratorError('TIMEOUT', `The provider took over ${timeoutMs} ms`, true));
      }, { once: true });
      timer = setTimeout(() => abort.abort(), timeoutMs);
    });
    try {
      return await Promise.race([
        provider.generate(job.request, {
          signal: abort.signal,
          progress: (fraction, stage) => {
            if (Number.isFinite(fraction)) job.progress = Math.min(1, Math.max(0, fraction));
            if (stage !== undefined) job.stage = stage;
          },
          reference: (hash) => this.reference(hash),
        }),
        stopped,
      ]);
    } finally {
      clearTimeout(timer);
    }
  }

  /** Finds a reference among the project's sources, and checks that its file still has that hash. */
  private async reference(hash: string): Promise<Uint8Array> {
    const source = (await this.readSources()).find((candidate) => candidate.sha256 === hash);
    if (!source) throw new GeneratorError('UNKNOWN_REFERENCE', `No asset has the SHA-256 ${hash}`);
    const bytes = new Uint8Array(await readFile(this.assetPath(source.file)));
    if (sha256(bytes) !== hash) throw new GeneratorError('UNKNOWN_REFERENCE', `${source.id} has changed since it was referenced`);
    return bytes;
  }

  private validate(request: GenerationRequest, bytes: Uint8Array): { metrics: ModelMetrics | undefined; warnings: string[] } {
    if (request.category !== 'prop') {
      inspectImage(`${request.assetId}.png`, bytes);
      if (bytes[0] !== 0x89) throw new AssetImportError('UNSUPPORTED_IMAGE', 'A generated picture must be a PNG');
      return { metrics: undefined, warnings: [] };
    }
    const { metrics, warnings } = inspectGlb(bytes, { ...DEFAULT_MODEL_BUDGET, ...request.budget });
    if (request.maxSize) {
      const { min, max } = metrics.bounds;
      const size = [max[0] - min[0], max[1] - min[1], max[2] - min[2]];
      if (size.some((value, axis) => value > request.maxSize![axis]!)) {
        throw new AssetImportError('TOO_LARGE', `The result is ${size.join(' x ')} m, over the limit of ${request.maxSize.join(' x ')} m`);
      }
    }
    return { metrics, warnings };
  }

  /** The new file can never replace an old one, because its name comes from its content. */
  private async register(job: GenerationJob, provider: GeneratorProvider, output: GeneratorOutput, metrics: ModelMetrics | undefined, reusedOutput: boolean): Promise<NonNullable<GenerationJob['result']>> {
    const { request } = job;
    const kind = kindOf(request.category);
    const sha = sha256(output.bytes);
    const file = `runtime/generated/${request.assetId}/${sha.slice(0, 16)}.${kind === 'glb' ? 'glb' : 'png'}`;
    const result = { assetId: request.assetId, file, uri: `assets/${file}`, sha256: sha, bytes: output.bytes.byteLength, ...(metrics ? { metrics } : {}), reusedOutput };

    const sources = await this.readSources();
    const index = sources.findIndex((source) => source.id === request.assetId);
    const existing = index >= 0 ? sources[index]! : undefined;
    if (existing && existing.kind !== kind) throw new JobError('WRONG_KIND', `${request.assetId} is a ${existing.kind}, so a ${request.category} cannot replace it`);
    if (existing?.sha256 === sha) return { ...result, file: existing.file, uri: `assets/${existing.file}` };

    const path = resolve(this.assetsDir, file);
    if (!path.startsWith(resolve(this.assetsDir, 'runtime/generated') + sep)) throw new JobError('BAD_ASSET_ID', `${request.assetId} cannot be used in a path`);
    if (!await stat(path).catch(() => null)) await this.write(path, output.bytes);

    const provenance: AssetProvenance = {
      provider: provider.id,
      providerVersion: provider.version,
      requestHash: job.key,
      ...(request.prompt === undefined ? {} : { promptHash: sha256(request.prompt) }),
      ...(request.references ? { referenceHashes: request.references } : {}),
      ...(output.seed === undefined ? {} : { seed: output.seed }),
      ...(request.artProfile === undefined ? {} : { artProfile: request.artProfile }),
      ...(output.model === undefined ? {} : { model: output.model }),
      ...(output.workflow === undefined ? {} : { workflow: output.workflow }),
    };
    const { revisions = [], ...current } = existing ?? ({} as AssetSource);
    const history = existing ? [...revisions, current as Omit<AssetSource, 'revisions'>] : [];
    const entry: AssetSource = {
      id: request.assetId,
      kind,
      file,
      sha256: sha,
      source: `Generated by ${provider.id} ${provider.version}`,
      // A new revision stays where it was filed in the library.
      ...(existing ? describedBy(existing) : {}),
      ...(output.license ? { license: output.license } : {}),
      ...(request.budget && kind === 'glb' ? { budget: request.budget } : {}),
      provenance,
      ...(history.length ? { revisions: history } : {}),
    };
    if (existing) sources[index] = entry;
    else sources.push(entry);
    await this.commitSources(sources);
    return result;
  }

  /** Writes sources, report and manifest, or restores any already written if one fails. */
  private async commitSources(sources: AssetSource[]): Promise<AssetEntry[]> {
    const { report, assets } = this.runImport(sources);
    if (!report.ok) {
      const failure = report.assets.find((entry) => entry.error);
      throw new JobError('IMPORT_FAILED', `${failure?.id}: ${failure?.error?.code}: ${failure?.error?.message}. The manifest was left as it was`);
    }
    await this.writeRegistry([
      ['sources.json', `${JSON.stringify(sources, null, 2)}\n`],
      ['import-report.json', `${JSON.stringify(report, null, 2)}\n`],
      ['manifest.json', `${JSON.stringify({ schemaVersion: SCHEMA_VERSION, assets }, null, 2)}\n`],
    ]);
    this.announce({ schemaVersion: SCHEMA_VERSION, assets });
    return assets;
  }

  /** Replaces the named files in the assets folder, all or none. */
  private async writeRegistry(files: [string, string][]): Promise<void> {
    for (const [name] of files) await this.backups?.keep(resolve(this.assetsDir, name));
    const written: [string, string | null][] = [];
    try {
      for (const [name, text] of files) {
        const path = resolve(this.assetsDir, name);
        const before = await readFile(path, 'utf8').catch(() => null);
        await this.write(path, text);
        written.push([path, before]);
      }
    } catch (error) {
      for (const [path, before] of written) {
        if (before === null) await rm(path, { force: true });
        else await this.write(path, before);
      }
      throw new JobError('WRITE_FAILED', `Could not change the asset list, so the manifest was left as it was: ${(error as Error).message}`);
    }
  }

  /** The manifest is written either way; a listener that fails cannot undo that. */
  private announce(manifest: AssetManifest): void {
    try {
      this.onManifest(manifest);
    } catch (error) {
      console.warn(`A new manifest was written, but telling the world failed: ${(error as Error).message}`);
    }
  }
}
