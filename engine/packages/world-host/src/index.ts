import { RegionServer } from './regions.ts';
import { createReadStream } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { extname, join, resolve, sep } from 'node:path';
import type { Duplex } from 'node:stream';
import { gzipSync } from 'node:zlib';
import { WebSocketServer, type WebSocket } from 'ws';
import type { YuriOSHostBridge } from '@yuri3d/adapter-host-yurios';
import type { WorldHost } from '@yuri3d/runtime';
import type { AssetJobService } from '@yuri3d/schema';

const MAX_VIEW_MESSAGE_BYTES = 64 * 1024 * 1024; // a 4K capture as base64 PNG fits well under this
const MAX_HOST_MESSAGE_BYTES = 1 * 1024 * 1024;

const CONTENT_TYPES: Record<string, string> = {
  '.json': 'application/json',
  '.glb': 'model/gltf-binary',
  '.vrm': 'model/gltf-binary',
  '.vrma': 'model/gltf-binary',
  '.md': 'text/plain; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.webp': 'image/webp',
  // A world's terrain and land cover grids.
  '.bin': 'application/octet-stream',
};

export type RequestHandler = (req: IncomingMessage, res: ServerResponse) => boolean | Promise<boolean>;

export interface WorldServerOptions {
  host: WorldHost;
  projectDir: string;
  /** Optional read-only shared library root used as fallback for `/world/*` assets and worlds. */
  libraryDir?: string;
  viewToken: string;
  /** Optional private token for the `/host` YuriOS control WebSocket (SPEC §40.4). */
  hostToken?: string;
  /** Optional YuriOS `host-v1` bridge attached to `/host` connections. */
  hostBridge?: YuriOSHostBridge;
  port?: number;
  hostname?: string;
  /** Tried in order for requests the server does not handle itself. */
  handlers?: RequestHandler[];
  /** Upgrade requests the view socket does not claim, such as a dev server's HMR. */
  onOtherUpgrade?: (req: IncomingMessage, socket: Duplex, head: Buffer) => void;
}

export interface WorldServer {
  port: number;
  server: Server;
  close(): Promise<void>;
}

export function isLoopbackOrigin(origin: string | undefined): boolean {
  if (!origin) return true; // non-browser clients send none; they still need the token
  try {
    const { hostname } = new URL(origin);
    return hostname === '127.0.0.1' || hostname === 'localhost' || hostname === '[::1]';
  } catch {
    return false;
  }
}

/** Resolves a request path inside the project, refusing anything that escapes it. */
export function resolveInside(root: string, requestPath: string): string | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(requestPath);
  } catch {
    return null;
  }
  if (decoded.includes('\0')) return null;
  const base = resolve(root);
  const full = resolve(base, `.${decoded.startsWith('/') ? decoded : `/${decoded}`}`);
  return full === base || full.startsWith(base + sep) ? full : null;
}

interface CachedBundle {
  mtimeMs: number;
  raw: Buffer;
  gzip: Buffer | null;
}

const chunkBundles = new Map<string, CachedBundle>();
const CHUNK_BUNDLE_SUFFIX = '/chunks.bundle.json';

function acceptsGzip(req: IncomingMessage): boolean {
  const header = req.headers['accept-encoding'];
  return typeof header === 'string' && /\bgzip\b/i.test(header);
}

async function resolveWorldDir(projectDir: string, libraryDir: string | undefined, rel: string): Promise<string | null> {
  const roots = libraryDir ? [projectDir, libraryDir] : [projectDir];
  for (const root of roots) {
    const candidate = resolveInside(root, rel);
    if (!candidate) continue;
    try {
      const info = await stat(join(candidate, 'world.json'));
      if (info.isFile()) return candidate;
    } catch {
      // try next root
    }
  }
  return null;
}

/**
 * Bundles every chunk JSON of an imported world into one JSON array in `world.json` chunk order.
 * Avoids thousands of HTTP round-trips when opening a large city such as Hong Kong.
 */
async function serveChunkBundle(projectDir: string, libraryDir: string | undefined, urlPath: string, req: IncomingMessage, res: ServerResponse): Promise<boolean> {
  if (!urlPath.endsWith(CHUNK_BUNDLE_SUFFIX)) return false;
  const relDir = urlPath.slice(0, -CHUNK_BUNDLE_SUFFIX.length) || '/';
  const worldDir = await resolveWorldDir(projectDir, libraryDir, relDir);
  if (!worldDir) {
    res.writeHead(404).end();
    return true;
  }
  const worldJsonPath = join(worldDir, 'world.json');
  try {
    const info = await stat(worldJsonPath);
    if (!info.isFile()) {
      res.writeHead(404).end();
      return true;
    }
    let cached = chunkBundles.get(worldDir);
    if (!cached || cached.mtimeMs !== info.mtimeMs) {
      const world = JSON.parse(await readFile(worldJsonPath, 'utf8')) as { chunks?: unknown };
      if (!Array.isArray(world.chunks)) {
        res.writeHead(404).end();
        return true;
      }
      const chunksDir = join(worldDir, 'chunks');
      const parts = await Promise.all(world.chunks.map(async (key) => {
        if (typeof key !== 'string' || !/^[0-9]+_[0-9]+$/.test(key)) throw new Error(`Invalid chunk key ${String(key)}`);
        return readFile(join(chunksDir, `${key}.json`), 'utf8');
      }));
      const raw = Buffer.from(`[${parts.join(',')}]`, 'utf8');
      cached = { mtimeMs: info.mtimeMs, raw, gzip: null };
      if (chunkBundles.size > 4) chunkBundles.clear();
      chunkBundles.set(worldDir, cached);
    }
    const useGzip = acceptsGzip(req);
    if (useGzip && !cached.gzip) cached.gzip = gzipSync(cached.raw, { level: 4 });
    const body = useGzip ? cached.gzip! : cached.raw;
    res.writeHead(200, {
      'content-type': 'application/json',
      'content-length': body.byteLength,
      'cache-control': 'no-cache',
      'vary': 'accept-encoding',
      ...(useGzip ? { 'content-encoding': 'gzip' } : {}),
    });
    if (req.method === 'HEAD') res.end();
    else res.end(body);
  } catch {
    res.writeHead(404).end();
  }
  return true;
}

const COMPRESSIBLE = new Set(['.bin', '.json', '.svg', '.md']);

async function resolveProjectFile(projectDir: string, libraryDir: string | undefined, urlPath: string): Promise<{ path: string; size: number } | null> {
  const roots = libraryDir ? [projectDir, libraryDir] : [projectDir];
  for (const root of roots) {
    const candidate = resolveInside(root, urlPath);
    if (!candidate) continue;
    try {
      const info = await stat(candidate);
      if (info.isFile()) return { path: candidate, size: Number(info.size) };
    } catch {
      // try next root
    }
  }
  return null;
}

async function serveProjectFile(projectDir: string, libraryDir: string | undefined, urlPath: string, req: IncomingMessage, res: ServerResponse): Promise<void> {
  if (await serveChunkBundle(projectDir, libraryDir, urlPath, req, res)) return;
  const resolved = await resolveProjectFile(projectDir, libraryDir, urlPath);
  const ext = resolved ? extname(resolved.path).toLowerCase() : '';
  const type = resolved ? CONTENT_TYPES[ext] : undefined;
  if (!resolved || !type) {
    res.writeHead(404).end();
    return;
  }
  const { path, size } = resolved;
  const securityHeaders: Record<string, string> = {
    'x-content-type-options': 'nosniff',
    'content-security-policy': "default-src 'none'; sandbox",
    ...(ext === '.svg' ? { 'content-disposition': 'attachment' } : {}),
  };
  try {
    if (COMPRESSIBLE.has(ext) && size > 16384 && acceptsGzip(req)) {
      const compressed = gzipSync(await readFile(path), { level: 4 });
      res.writeHead(200, { 'content-type': type, 'content-length': compressed.byteLength, 'content-encoding': 'gzip', 'vary': 'accept-encoding', 'cache-control': 'no-cache', ...securityHeaders });
      if (req.method === 'HEAD') res.end();
      else res.end(compressed);
      return;
    }
    res.writeHead(200, { 'content-type': type, 'content-length': size, 'cache-control': 'no-cache', ...securityHeaders });
    if (req.method === 'HEAD') res.end();
    else createReadStream(path).pipe(res);
  } catch {
    res.writeHead(404).end();
  }
}

/** The largest file the page can import: a VRM's limit, with room to spare. */
export const MAX_IMPORT_BYTES = 64 * 1024 * 1024;

function readBody(req: IncomingMessage, limit: number): Promise<Uint8Array> {
  return new Promise((done, fail) => {
    const chunks: Buffer[] = [];
    let size = 0;
    // Too large a file is read to its end and dropped, so the page still gets an answer.
    req.on('data', (chunk: Buffer) => {
      size += chunk.byteLength;
      if (size <= limit) chunks.push(chunk);
    });
    req.on('end', () => {
      if (size > limit) fail(Object.assign(new Error(`The file is over the ${Math.round(limit / 1024 / 1024)} MB import limit`), { code: 'TOO_LARGE' }));
      else done(new Uint8Array(Buffer.concat(chunks)));
    });
    req.on('error', fail);
  });
}

/**
 * `POST /assets/import?token=…&name=file.glb` with the file as the body, from the editor's asset
 * library. It takes the view token and a loopback page, as the view socket does. `label`, `category`,
 * `tags` (comma-separated), `texture=1` and `large=1` describe the asset.
 */
export function createAssetImportHandler(options: { token: string; assets: AssetJobService; maxBytes?: number }): RequestHandler {
  return async (req, res) => {
    const url = new URL(req.url ?? '/', 'http://local');
    if (url.pathname !== '/assets/import') return false;
    const reply = (status: number, body: unknown) => {
      res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' });
      res.end(JSON.stringify(body));
    };
    if (req.method !== 'POST') {
      reply(405, { ok: false, code: 'METHOD', message: 'Send the file with POST' });
      return true;
    }
    if (url.searchParams.get('token') !== options.token || !isLoopbackOrigin(req.headers.origin)) {
      reply(403, { ok: false, code: 'FORBIDDEN', message: 'Open the page with the URL the preview printed' });
      return true;
    }
    const fileName = url.searchParams.get('name');
    if (!fileName) {
      reply(400, { ok: false, code: 'NO_NAME', message: 'The file needs a name' });
      return true;
    }
    const text = (name: string) => url.searchParams.get(name) || undefined;
    try {
      const bytes = await readBody(req, options.maxBytes ?? MAX_IMPORT_BYTES);
      const tags = text('tags')?.split(',').map((tag) => tag.trim()).filter(Boolean);
      const result = await options.assets.importFile({
        fileName,
        bytes,
        ...(text('id') ? { id: text('id') } : {}),
        ...(text('label') ? { label: text('label') } : {}),
        ...(text('category') ? { category: text('category') } : {}),
        ...(tags?.length ? { tags } : {}),
        texture: url.searchParams.get('texture') === '1',
        allowLarge: url.searchParams.get('large') === '1',
      });
      reply(200, { ok: true, result });
    } catch (error) {
      const { code = 'IMPORT_FAILED', message } = error as Error & { code?: string };
      if (!res.headersSent) reply(code === 'TOO_LARGE' ? 413 : 422, { ok: false, code, message });
    }
    return true;
  };
}

export async function startWorldServer(options: WorldServerOptions): Promise<WorldServer> {
  const { host, projectDir, libraryDir, viewToken, hostToken, hostBridge, hostname = '127.0.0.1', handlers = [] } = options;

  const regions = new RegionServer(projectDir);
  const server = createServer((req, res) => {
    void (async () => {
      const url = new URL(req.url ?? '/', 'http://local');
      if (req.method === 'GET' && url.pathname === '/health') {
        res.writeHead(200, { 'content-type': 'application/json' });
        res.end(JSON.stringify({ status: 'ok', session: host.session, tick: host.tick, views: host.viewCount, paused: host.isPaused, personaBound: host.personaBound }));
        return;
      }
      if ((req.method === 'GET' || req.method === 'HEAD') && url.pathname.startsWith('/world/')) {
        if (await regions.serve(url.pathname, host.data, req, res)) return;
        await serveProjectFile(projectDir, libraryDir, url.pathname.slice('/world'.length), req, res);
        return;
      }
      for (const handler of handlers) {
        if (await handler(req, res)) return;
      }
      res.writeHead(404).end();
    })().catch((error: unknown) => {
      console.error('Request failed', error);
      if (!res.headersSent) res.writeHead(500);
      res.end();
    });
  });

  const sockets = new WebSocketServer({ noServer: true, maxPayload: MAX_VIEW_MESSAGE_BYTES });
  sockets.on('connection', (socket: WebSocket) => {
    const connection = host.attachView((message) => {
      if (socket.readyState === socket.OPEN) socket.send(JSON.stringify(message));
    });
    socket.on('message', (data) => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(data.toString());
      } catch {
        parsed = null;
      }
      connection.receive(parsed);
    });
    socket.on('close', () => connection.detach());
    socket.on('error', () => socket.close());
  });

  const hostSockets = hostToken && hostBridge ? new WebSocketServer({ noServer: true, maxPayload: MAX_HOST_MESSAGE_BYTES }) : null;
  hostSockets?.on('connection', (socket: WebSocket) => {
    const connection = hostBridge!.attach((message) => {
      if (socket.readyState === socket.OPEN) socket.send(JSON.stringify(message));
    });
    socket.on('message', (data) => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(data.toString());
      } catch {
        parsed = null;
      }
      connection.receive(parsed);
    });
    socket.on('close', () => connection.detach());
    socket.on('error', () => socket.close());
  });

  server.on('upgrade', (req, socket, head) => {
    const url = new URL(req.url ?? '/', 'http://local');
    if (url.pathname === '/host' && hostSockets && hostToken) {
      const headerToken = typeof req.headers['x-host-token'] === 'string' ? req.headers['x-host-token'] : null;
      const provided = headerToken ?? url.searchParams.get('token');
      if (provided !== hostToken || !isLoopbackOrigin(req.headers.origin)) {
        socket.write('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
        socket.destroy();
        return;
      }
      hostSockets.handleUpgrade(req, socket, head, (ws) => hostSockets.emit('connection', ws, req));
      return;
    }
    if (url.pathname !== '/view') {
      if (options.onOtherUpgrade) options.onOtherUpgrade(req, socket, head);
      else socket.destroy();
      return;
    }
    const headerViewToken = typeof req.headers['x-view-token'] === 'string' ? req.headers['x-view-token'] : null;
    const providedView = headerViewToken ?? url.searchParams.get('token');
    if (providedView !== viewToken || !isLoopbackOrigin(req.headers.origin)) {
      socket.write('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
      socket.destroy();
      return;
    }
    sockets.handleUpgrade(req, socket, head, (ws) => sockets.emit('connection', ws, req));
  });

  await new Promise<void>((done, fail) => {
    server.once('error', fail);
    server.listen(options.port ?? 0, hostname, () => done());
  });
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('Server has no port');

  return {
    port: address.port,
    server,
    close: () => new Promise((done) => {
      for (const client of sockets.clients) client.terminate();
      regions.close();
      sockets.close();
      if (hostSockets) {
        for (const client of hostSockets.clients) client.terminate();
        hostSockets.close();
      }
      server.close(() => done());
      server.closeAllConnections();
    }),
  };
}

export { CompanionRelay, characterOperations, checkedCommand, createCharacterHandler, type RelayedCommand, type RelayedEvent } from './characters.ts';
