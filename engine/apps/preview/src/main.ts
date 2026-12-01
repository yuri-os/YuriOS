/// <reference types="vite/client" />
import type { RawWorld } from '@yuri3d/runtime';
import type { SimulationLink } from '@yuri3d/runtime/view';
import type { HostToView, Welcome } from '@yuri3d/schema';

const params = new URLSearchParams(location.search);
const errorBox = document.getElementById('error')!;
/** A packaged game: it runs its own world, has no authoring tools, and plays one scene. */
const RELEASE = import.meta.env.VITE_YURI3D_RELEASE === '1';
const WORLD_BASE = RELEASE ? './world/' : '/world/';

function socketLink(token: string): SimulationLink {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  const socket = new WebSocket(`${scheme}://${location.host}/view?token=${encodeURIComponent(token)}`);
  const outgoing: string[] = [];
  socket.addEventListener('open', () => {
    for (const message of outgoing.splice(0)) socket.send(message);
  });
  return {
    send(message) {
      const text = JSON.stringify(message);
      if (socket.readyState === WebSocket.OPEN) socket.send(text);
      else if (socket.readyState === WebSocket.CONNECTING) outgoing.push(text);
    },
    onMessage: (listener) => socket.addEventListener('message', (event) => listener(JSON.parse(event.data as string) as HostToView)),
    onClose: (listener) => socket.addEventListener('close', () => listener()),
    close: () => socket.close(),
  };
}

/** A world's files, the same ones the Node loader reads. */
async function fetchWorld(path: string): Promise<RawWorld> {
  const get = async (file: string) => {
    const response = await fetch(`${WORLD_BASE}${file}`);
    if (!response.ok) throw new Error(`Could not load ${file}: HTTP ${response.status}`);
    return response;
  };
  const file = await (await get(path)).json() as { terrain?: { file?: string }; landcover?: { file?: string }; chunks?: string[] };
  const folder = path.includes('/') ? path.slice(0, path.lastIndexOf('/') + 1) : '';
  const [terrain, landcover, chunks] = await Promise.all([
    get(`${folder}${file.terrain?.file ?? 'terrain.bin'}`).then(async (response) => new Uint8Array(await response.arrayBuffer())),
    get(`${folder}${file.landcover?.file ?? 'landcover.bin'}`).then(async (response) => new Uint8Array(await response.arrayBuffer())),
    Promise.all((file.chunks ?? []).map(async (key) => (await get(`${folder}chunks/${key}.json`)).json() as Promise<unknown>)),
  ]);
  return { file, terrain, landcover, chunks, path: folder };
}

/** Runs the whole world in this page, the way a static build will. */
async function pageLink(): Promise<SimulationLink> {
  const [{ WorldHost, createLocalLink, validateWorldData }] = await Promise.all([import('@yuri3d/runtime')]);
  const fetchJson = async (path: string) => {
    const response = await fetch(`${WORLD_BASE}${path}`);
    if (!response.ok) throw new Error(`Could not load ${path}: HTTP ${response.status}`);
    return response.json() as Promise<{ entryScene: string; scenes: Record<string, string>; assetManifest: string; artProfiles?: Record<string, string>; content?: Record<string, string> }>;
  };
  const project = await fetchJson('project.json');
  const scenePath = project.scenes[(RELEASE ? null : params.get('scene')) ?? project.entryScene];
  if (!scenePath) throw new Error('Project has no such scene');
  const artProfiles: Record<string, unknown> = {};
  for (const [id, path] of Object.entries(project.artProfiles ?? {})) artProfiles[id] = await fetchJson(path);
  const scene = await fetchJson(scenePath) as unknown as { content?: string };
  const contentPath = scene.content ? project.content?.[scene.content] : undefined;
  const characters: Record<string, unknown> = {};
  for (const entity of (scene as unknown as { entities?: { components?: { avatar?: { character?: string } } }[] }).entities ?? []) {
    const id = entity.components?.avatar?.character;
    if (id && !(id in characters)) characters[id] = await fetchJson(`characters/${id}/character.json`);
  }
  const worldId = (scene as unknown as { world?: { id?: string } }).world?.id;
  const worldPath = worldId ? (project as unknown as { worlds?: Record<string, string> }).worlds?.[worldId] : undefined;
  const world = worldPath ? await fetchWorld(worldPath) : undefined;
  const data = validateWorldData({ project, scene, characters, manifest: await fetchJson(project.assetManifest), artProfiles, ...(contentPath ? { content: await fetchJson(contentPath) } : {}), ...(world ? { world } : {}) });
  const host = await WorldHost.create({ data, assetBase: WORLD_BASE, inspection: !RELEASE });
  host.start();
  return createLocalLink(host);
}

/** Waits for the world to say what it is, then gives the same messages to whichever view draws it. */
function whenWelcomed(link: SimulationLink): Promise<{ welcome: Welcome; link: SimulationLink }> {
  return new Promise((resolve, reject) => {
    const early: HostToView[] = [];
    const listeners: ((message: HostToView) => void)[] = [];
    let welcome: Welcome | null = null;
    // A refused token closes the link before any welcome, and no view exists yet to say so.
    link.onClose(() => {
      if (!welcome) reject(new Error('Disconnected before the world answered. Check the view token in the URL, or restart the preview server.'));
    });
    link.onMessage((message) => {
      if (listeners.length > 0) for (const listener of listeners) listener(message);
      else early.push(message);
      if (!welcome && message.type === 'welcome') {
        welcome = message;
        resolve({
          welcome,
          link: {
            send: (out) => link.send(out),
            onClose: (listener) => link.onClose(listener),
            close: () => link.close(),
            onMessage(listener) {
              listeners.push(listener);
              for (const held of early.splice(0)) listener(held);
            },
          },
        });
      }
    });
  });
}

async function run(): Promise<void> {
  const token = params.get('token');
  const local = RELEASE || params.get('sim') === 'page';
  if (!local && !token) throw new Error('Open this page with the URL printed by the preview server (it carries the view token).');
  const { welcome, link } = await whenWelcomed(local ? await pageLink() : socketLink(token!));
  // Separate chunks, so a story game loads neither the renderer nor the character code.
  if (welcome.scene.presentation === 'story') (await import('./story-view.ts')).runStoryView(link);
  else await (await import('./world-view.ts')).runWorldView(link);
}

run().catch((error: unknown) => {
  errorBox.textContent = String(error);
  console.error(error);
});
