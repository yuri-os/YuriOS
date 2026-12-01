/**
 * Local preview: a headless world, the agent bridge, and the browser view on one loopback port.
 * The world runs from the moment this starts, whether or not a browser ever connects.
 */
import { randomBytes } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { createServer as createNetServer } from 'node:net';
import { resolve, sep } from 'node:path';
import { parseArgs } from 'node:util';
import { createServer as createVite } from 'vite';
import { createBridgeHandler } from '@yuri3d/agent-bridge';
import { GenerationJobs } from '@yuri3d/asset-pipeline/jobs';
import { Backups, CharacterStore, ProjectEditor } from '@yuri3d/authoring';
import { SCENE_CLIPS, WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { EditService } from '@yuri3d/schema';
import { CompanionRelay, createAssetImportHandler, createCharacterHandler, startWorldServer } from '@yuri3d/world-host';
import { providersFor, readServices } from './services.ts';

const { values } = parseArgs({
  options: {
    project: { type: 'string', default: 'examples/m0-fixture' },
    scene: { type: 'string' },
    port: { type: 'string', default: '8770' },
    seed: { type: 'string' },
    paused: { type: 'boolean', default: false },
  },
});

const appRoot = import.meta.dirname;
const projectDir = resolve(values.project!);
const viewToken = process.env['YURI3D_VIEW_TOKEN'] ?? randomBytes(16).toString('hex');
const bridgeToken = process.env['YURI3D_BRIDGE_TOKEN'] ?? randomBytes(16).toString('hex');

const data = await loadProject(projectDir, values.scene);
/** A model file named in the manifest, which must be inside the project. */
const readAsset = async (uri: string): Promise<Uint8Array> => {
  const file = resolve(projectDir, uri);
  if (!file.startsWith(projectDir + sep)) throw new Error(`${uri} is outside the project`);
  return new Uint8Array(await readFile(file));
};
// Every file this session replaces is kept as it was first, in .yuri3d/backups.
const backups = new Backups(projectDir);
// A model or texture a job made can be chosen in the panel as soon as it is registered.
// The starter kit's assets are also what the templates use, so the library counts those uses too.
const isStarterKit = projectDir === resolve(appRoot, '../../examples/m0-fixture');
const assets = new GenerationJobs({
  projectDir,
  providers: providersFor(await readServices()),
  onManifest: (manifest) => host.useManifest(manifest),
  backups,
  requiredAssets: SCENE_CLIPS,
  alsoUsedBy: isStarterKit ? [resolve(appRoot, '../../templates')] : [],
});
// The editor needs the host to reload, and the host hands views to the editor.
const editor: EditService = { run: (call) => projectEditor.run(call) };
const host = await WorldHost.create({ data, assetBase: '/world/', inspection: true, editor, assets, seed: values.seed ? Number(values.seed) : undefined });
const projectEditor = new ProjectEditor({ projectDir, sceneName: values.scene, world: host, backups });
await assets.start();
// The character studio's library, and the relay that carries companion commands to its stage.
const characters = new CharacterStore({ projectDir, backups });
const companion = new CompanionRelay();

/** Vite's page script always opens a socket, on one fixed port unless told otherwise. */
const freePort = () => new Promise<number>((done, fail) => {
  const probe = createNetServer();
  probe.once('error', fail);
  probe.listen(0, '127.0.0.1', () => {
    const { port } = probe.address() as { port: number };
    probe.close(() => done(port));
  });
});

const vite = await createVite({
  configFile: resolve(appRoot, 'vite.config.ts'),
  // Its own port, so previews can run side by side without one page reaching another's server.
  server: { middlewareMode: true, hmr: false, ws: { host: '127.0.0.1', port: await freePort() } },
  appType: 'spa',
});

const server = await startWorldServer({
  host,
  projectDir,
  viewToken,
  port: Number(values.port),
  handlers: [
    createAssetImportHandler({ token: viewToken, assets }),
    createCharacterHandler({ token: viewToken, characters, relay: companion }),
    createBridgeHandler({ host, token: bridgeToken, artifactDir: resolve('artifacts', 'captures'), loadWorld: () => loadProject(projectDir, values.scene), editor, assets, loadScenario: async (id) => JSON.parse(await readFile(resolve(projectDir, 'scenarios', `${id}.scenario.json`), 'utf8')), readAsset, characters, companion }),
    (req, res) => {
      vite.middlewares(req, res);
      return true;
    },
  ],
});

if (values.paused) host.pause();
host.start();

const url = `http://127.0.0.1:${server.port}`;
console.log(JSON.stringify({ status: 'running', url: `${url}/?token=${viewToken}`, studio: `${url}/studio.html?token=${viewToken}`, bridge: `${url}/v1/`, bridgeToken, session: host.session, scene: data.scene.id }));

const shutdown = () => {
  host.dispose();
  assets.dispose();
  void Promise.all([server.close(), vite.close()]).then(() => process.exit(0));
};
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
