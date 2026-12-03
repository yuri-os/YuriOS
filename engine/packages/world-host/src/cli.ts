import { randomBytes } from 'node:crypto';
import { mkdir, readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { createYuriOSHostBridge } from '@yuri3d/adapter-host-yurios';
import { Backups, ProjectEditor } from '@yuri3d/authoring';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { EditService } from '@yuri3d/schema';
import { startWorldServer } from './index.ts';

interface StdinTokens {
  viewToken?: string;
  hostToken?: string;
}

function readTokensFromStdin(timeoutMs = 5000): Promise<StdinTokens> {
  return new Promise((done, fail) => {
    let buffer = '';
    const timer = setTimeout(() => {
      cleanup();
      fail(new Error('Timed out waiting for tokens on stdin'));
    }, timeoutMs);
    const finish = () => {
      cleanup();
      const line = buffer.trim().split('\n')[0] ?? '';
      if (!line) {
        fail(new Error('No token JSON line received on stdin'));
        return;
      }
      try {
        done(JSON.parse(line) as StdinTokens);
      } catch (error) {
        fail(error);
      }
    };
    const onData = (chunk: Buffer | string) => {
      buffer += chunk.toString();
      if (buffer.includes('\n')) finish();
    };
    const onEnd = () => finish();
    const onError = (err: Error) => {
      cleanup();
      fail(err);
    };
    const cleanup = () => {
      clearTimeout(timer);
      process.stdin.off('data', onData);
      process.stdin.off('end', onEnd);
      process.stdin.off('error', onError);
    };
    process.stdin.on('data', onData);
    process.stdin.on('end', onEnd);
    process.stdin.on('error', onError);
    process.stdin.resume();
  });
}

async function atomicWriteJson(filePath: string, data: unknown): Promise<void> {
  const dir = dirname(filePath);
  await mkdir(dir, { recursive: true });
  const temp = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  const payload = JSON.stringify(data);
  try {
    await writeFile(temp, payload, 'utf8');
    await rename(temp, filePath);
  } catch (error) {
    await unlink(temp).catch(() => undefined);
    throw error;
  }
}

const { values } = parseArgs({
  options: {
    project: { type: 'string' },
    scene: { type: 'string' },
    library: { type: 'string' },
    save: { type: 'string' },
    'autosave-ms': { type: 'string', default: '30000' },
    'persona-bound': { type: 'boolean', default: false },
    'token-stdin': { type: 'boolean', default: false },
    'asset-base': { type: 'string', default: '/world/' },
    port: { type: 'string', default: '8770' },
    seed: { type: 'string' },
  },
});

if (!values.project) {
  console.error('Usage: world-host --project <dir> [--scene <name>] [--library <dir>] [--save <path>] [--persona-bound] [--token-stdin] [--port <n>] [--seed <n>]');
  process.exit(2);
}

let viewToken = process.env['YURI3D_VIEW_TOKEN'] ?? randomBytes(16).toString('hex');
let hostToken: string | undefined;

if (values['token-stdin']) {
  const tokens = await readTokensFromStdin();
  if (typeof tokens.viewToken === 'string' && tokens.viewToken.length > 0) viewToken = tokens.viewToken;
  if (typeof tokens.hostToken === 'string' && tokens.hostToken.length > 0) hostToken = tokens.hostToken;
}

const projectDir = resolve(values.project);
const libraryDir = values.library ? resolve(values.library) : undefined;
const savePath = values.save ? resolve(values.save) : undefined;
const personaBound = Boolean(values['persona-bound']);
const assetBase = values['asset-base'] || '/world/';
const autosaveMs = Math.max(0, Number(values['autosave-ms'] ?? '30000'));

const data = await loadProject(projectDir, values.scene, undefined, libraryDir ? { libraryDir } : undefined);
let projectEditor: ProjectEditor | null = null;
const editor: EditService = {
  run: (call) => {
    if (!projectEditor) throw new Error('Editor is not ready');
    return projectEditor.run(call);
  },
};
const host = await WorldHost.create({
  data,
  assetBase,
  editor,
  seed: values.seed ? Number(values.seed) : undefined,
  personaBound,
});
const backups = new Backups(projectDir);
projectEditor = new ProjectEditor({
  projectDir,
  ...(values.scene ? { sceneName: values.scene } : {}),
  ...(libraryDir ? { libraryDir } : {}),
  world: host,
  backups,
});

if (savePath) {
  try {
    const raw = JSON.parse(await readFile(savePath, 'utf8')) as unknown;
    await host.restore(raw);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
      console.error(`world-host: could not restore save ${savePath}: ${(error as Error).message}`);
    }
  }
}

let saveInFlight: Promise<void> | null = null;
const flushSave = async (): Promise<void> => {
  if (!savePath) return;
  if (saveInFlight) {
    await saveInFlight;
    return;
  }
  saveInFlight = atomicWriteJson(savePath, host.checkpoint()).finally(() => {
    saveInFlight = null;
  });
  await saveInFlight;
};

const reloadManifest = async (): Promise<void> => {
  const reloaded = await loadProject(projectDir, values.scene, undefined, libraryDir ? { libraryDir } : undefined);
  host.useManifest(reloaded.manifest);
};

const reloadScene = async (): Promise<void> => {
  const reloaded = await loadProject(projectDir, values.scene, undefined, libraryDir ? { libraryDir } : undefined);
  await host.reload(reloaded);
};

const hostBridge = hostToken
  ? createYuriOSHostBridge({ host, saveNow: flushSave, reloadManifest, reloadScene })
  : undefined;

const server = await startWorldServer({
  host,
  projectDir,
  ...(libraryDir ? { libraryDir } : {}),
  viewToken,
  ...(hostToken && hostBridge ? { hostToken, hostBridge } : {}),
  port: Number(values.port),
});

host.start();

const autosaveTimer = savePath && autosaveMs > 0
  ? setInterval(() => {
    void flushSave().catch((error: unknown) => {
      console.error('world-host: autosave failed', error);
    });
  }, autosaveMs)
  : null;

console.log(JSON.stringify({
  status: 'running',
  session: host.session,
  port: server.port,
  scene: data.scene.id,
  personaBound,
  ...(hostToken ? { protocol: 'host-v1' } : {}),
}));

let shuttingDown = false;
const shutdown = () => {
  if (shuttingDown) return;
  shuttingDown = true;
  if (autosaveTimer) clearInterval(autosaveTimer);
  host.stop();
  hostBridge?.notifyClosing('shutdown');
  void (async () => {
    try {
      await flushSave();
    } catch (error) {
      console.error('world-host: final autosave failed', error);
    }
    hostBridge?.dispose();
    host.dispose();
    await server.close();
    process.exit(0);
  })();
};
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
