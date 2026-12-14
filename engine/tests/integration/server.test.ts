import { mkdtemp, rm } from 'node:fs/promises';
import { get } from 'node:http';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { WebSocket } from 'ws';
import { createBridgeHandler } from '@yuri3d/agent-bridge';
import { WorldHost } from '@yuri3d/runtime';
import { flatWorld, house } from '@yuri3d/world/testing';
import { loadProject } from '@yuri3d/runtime/node';
import type { HostToView, Welcome } from '@yuri3d/schema';
import { isLoopbackOrigin, resolveInside, startWorldServer, type WorldServer } from '@yuri3d/world-host';

import { decodeRegion, regionKey, type RegionIndex } from '../../packages/adapters/three/src/world/region.ts';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const VIEW = 'view-token';
const BRIDGE = 'bridge-token';

describe('world server', () => {
  let host: WorldHost;
  let server: WorldServer;
  let artifacts: string;
  let base: string;

  beforeEach(async () => {
    artifacts = await mkdtemp(join(tmpdir(), 'yuri3d-'));
    host = await WorldHost.create({ data: await loadProject(FIXTURE), assetBase: '/world/' });
    server = await startWorldServer({
      host,
      projectDir: FIXTURE,
      viewToken: VIEW,
      handlers: [createBridgeHandler({ host, token: BRIDGE, artifactDir: artifacts })],
    });
    base = `http://127.0.0.1:${server.port}`;
  });

  afterEach(async () => {
    host.dispose();
    await server.close();
    await rm(artifacts, { recursive: true, force: true });
  });

  const call = async (op: string, body: unknown = {}, headers: Record<string, string> = {}) => {
    const response = await fetch(`${base}/v1/${op}`, {
      method: 'POST',
      headers: { authorization: `Bearer ${BRIDGE}`, ...headers },
      body: JSON.stringify(body),
    });
    return { status: response.status, json: (await response.json()) as any };
  };

  const connect = (token = VIEW, origin?: string) => new Promise<{ socket: WebSocket; welcome: Welcome; messages: HostToView[] }>((done, fail) => {
    const socket = new WebSocket(`ws://127.0.0.1:${server.port}/view?token=${token}`, origin ? { origin } : {});
    const messages: HostToView[] = [];
    socket.on('message', (data) => {
      const message = JSON.parse(data.toString()) as HostToView;
      messages.push(message);
      if (message.type === 'welcome') done({ socket, welcome: message, messages });
    });
    socket.on('error', fail);
  });

  const waitForTick = async (tick: number) => {
    const deadline = Date.now() + 5000;
    while (host.tick < tick) {
      if (Date.now() > deadline) throw new Error(`World stuck at tick ${host.tick}`);
      await new Promise((r) => setTimeout(r, 10));
    }
  };

  it('streams generation-scoped cooked geometry that agrees with the simulation map', async () => {
    const makeMap = (height: number) => flatWorld({ buildings: [{ ...house('tower', 10, 10), height }] });
    const world = makeMap(32);
    // Keep this test's persistent render cache in its temporary project.
    await server.close();
    server = await startWorldServer({ host, projectDir: artifacts, viewToken: VIEW });
    await host.reload({ ...host.data, scene: { ...host.data.scene, world: world.settings }, world, worldPath: 'worlds/flat/' });
    const prefix = `http://127.0.0.1:${server.port}/world/worlds/flat/render-v1/`;
    const index: RegionIndex = await (await fetch(prefix + 'index.json')).json();
    expect(index.version).toBe(1);
    expect(index.counts.length).toBe(world.file.chunks.length);
    expect(index.skyline.length).toBeGreaterThan(0);
    const ordinal = index.counts.findIndex(n => n > 0);
    const [cx, cz] = world.file.chunks[ordinal]!.split('_').map(Number) as [number, number];
    const url = prefix + index.generation + '/' + regionKey(cx, cz) + '.bin';
    const [a, b] = await Promise.all([fetch(url), fetch(url)]);
    expect(a.headers.get('cache-control')).toContain('immutable');
    expect(a.headers.get('content-encoding')).toBe('gzip');
    const packed = await a.arrayBuffer();
    expect(Buffer.compare(Buffer.from(packed), Buffer.from(await b.arrayBuffer()))).toBe(0);
    const region = decodeRegion(packed);
    const chunk = region.chunks.find(c => c.data.chunk[0] === cx && c.data.chunk[1] === cz)!;
    expect(chunk.data.buildings).toEqual(world.chunk(cx, cz)!.buildings);
    expect(chunk.grass.length).toBe(64 * 64);
    const shells = region.meshes.shells!;
    expect(shells.positions.buffer).toBe(packed);
    expect(shells.indices.length).toBeGreaterThan(0);
    expect(shells.indices.every(i => i < shells.positions.length / 3)).toBe(true);
    expect(shells.bounds!.max[1]).toBeGreaterThan(shells.bounds!.min[1]);
    await host.reload({ ...host.data, world: makeMap(42) });
    expect((await fetch(url)).status).toBe(404);
    const changed: RegionIndex = await (await fetch(prefix + 'index.json')).json();
    const fresh = await fetch(prefix + changed.generation + '/' + regionKey(cx, cz) + '.bin');
    expect(decodeRegion(await fresh.arrayBuffer()).chunks[0]!.data.buildings[0]!.height).toBe(42);
  });

  describe('headless operation', () => {
    it('ticks with no view ever attached', async () => {
      host.start();
      await waitForTick(10);
      expect(host.viewCount).toBe(0);
      const health = await (await fetch(`${base}/health`)).json() as { tick: number; views: number };
      expect(health.views).toBe(0);
      expect(health.tick).toBeGreaterThan(0);
    });

    it('keeps ticking after the only view closes, and a new view picks up current state', async () => {
      host.start();
      const first = await connect();
      await waitForTick(5);
      first.socket.close();
      await new Promise((r) => first.socket.once('close', r));
      await new Promise((r) => setTimeout(r, 20));
      expect(host.viewCount).toBe(0);

      const atClose = host.tick;
      await waitForTick(atClose + 20);
      const second = await connect();
      expect(second.welcome.snapshot.tick).toBeGreaterThanOrEqual(atClose + 20);
      second.socket.close();
    });

    it('lets several views watch one world', async () => {
      host.start();
      const a = await connect();
      const b = await connect();
      expect(a.welcome.session).toBe(b.welcome.session);
      expect(host.viewCount).toBe(2);
      a.socket.close();
      b.socket.close();
    });

    it('applies keyboard input from a view', async () => {
      host.pause();
      const view = await connect();
      view.socket.send(JSON.stringify({ type: 'input', keys: ['forward'] }));
      const deadline = Date.now() + 2000;
      while (Date.now() < deadline) {
        host.stepTicks(1);
        if ((host.snapshot().actors[0]!.position[2]) < -0.05) break;
        await new Promise((r) => setTimeout(r, 2));
      }
      expect(host.snapshot().actors[0]!.position[2]).toBeLessThan(-0.05);
      view.socket.close();
    });
  });

  describe('access control', () => {
    it('refuses a view with a wrong token or a foreign origin', async () => {
      await expect(connect('wrong')).rejects.toThrow();
      await expect(connect(VIEW, 'https://evil.example')).rejects.toThrow();
      expect(host.viewCount).toBe(0);
    });

    it('refuses the bridge without its token, with the view token, or from a foreign origin', async () => {
      expect((await call('game.observe', {}, { authorization: '' })).status).toBe(401);
      expect((await call('game.observe', {}, { authorization: `Bearer ${VIEW}` })).status).toBe(401);
      expect((await call('game.observe', {}, { origin: 'https://evil.example' })).status).toBe(403);
    });

    it('binds to loopback by default', () => {
      const address = server.server.address();
      expect(typeof address === 'object' && address?.address).toBe('127.0.0.1');
    });

    it('serves project assets but nothing outside the project', async () => {
      expect((await fetch(`${base}/world/project.json`)).status).toBe(200);
      const raw = (path: string) => new Promise<number>((done, fail) => {
        get({ host: '127.0.0.1', port: server.port, path }, (res) => {
          res.resume();
          done(res.statusCode ?? 0);
        }).on('error', fail);
      });
      expect(await raw('/world/../../package.json')).toBe(404);
      expect(await raw('/world/%2e%2e/%2e%2e/package.json')).toBe(404);
      expect(await raw('/world/scenes/main.scene.json')).toBe(200);
      expect(await raw('/world/assets/CREDITS.md')).toBe(200);
      expect(await raw('/world/assets/sources.txt')).toBe(404);
    });

    it('classifies origins and contains paths', () => {
      expect(isLoopbackOrigin(undefined)).toBe(true);
      expect(isLoopbackOrigin('http://127.0.0.1:1234')).toBe(true);
      expect(isLoopbackOrigin('http://localhost:1234')).toBe(true);
      expect(isLoopbackOrigin('http://127.0.0.1.evil.example')).toBe(false);
      expect(isLoopbackOrigin('not a url')).toBe(false);
      expect(resolveInside('/a/b', '/c.json')).toBe('/a/b/c.json');
      expect(resolveInside('/a/b', '/../c.json')).toBeNull();
      expect(resolveInside('/a/b', '/%2e%2e/c.json')).toBeNull();
      expect(resolveInside('/a/b', '/%00')).toBeNull();
      expect(resolveInside('/a/b', '/%zz')).toBeNull();
    });
  });

  describe('agent bridge', () => {
    it('wraps every response with protocol, session and tick, and publishes its operations', async () => {
      const { json } = await call('project.capabilities');
      expect(json).toMatchObject({ protocol: 1, session: host.session, status: 'ok' });
      expect(json.result.operations).toContain('game.observe');
      expect(typeof json.tick).toBe('number');
    });

    it('reports unsupported operations and invalid parameters as structured errors', async () => {
      expect(await call('game.teleport')).toMatchObject({ status: 404, json: { status: 'error', error: { code: 'UNSUPPORTED_OPERATION' } } });
      expect(await call('constructor')).toMatchObject({ status: 404 });
      expect((await call('game.step', { ticks: 1e9 })).json.error.code).toBe('INVALID_PARAMS');
      expect((await call('game.input', { keys: ['fly'] })).json.error.code).toBe('INVALID_PARAMS');
    });

    it('steps exactly the requested ticks only while paused', async () => {
      expect((await call('game.step', { ticks: 5 })).json.error.code).toBe('NOT_PAUSED');
      await call('game.pause');
      const before = host.tick;
      await call('game.step', { ticks: 7 });
      expect(host.tick).toBe(before + 7);
    });

    it('moves through normal input and through semantic actions', async () => {
      await call('game.pause');
      await call('game.input', { keys: ['forward'], ticks: 60 });
      const afterInput = host.snapshot().actors.find((a) => a.id === 'player')!;
      expect(afterInput.position[2]).toBeLessThan(-1);

      // A spot clear of the props placed in the main scene: the couch stands just east of (1, 1).
      const act = await call('game.act', { type: 'MoveTo', actor: 'player', x: -1, z: 1 });
      expect(act.json.result.outcome).toMatchObject({ status: 'accepted', actionId: expect.any(String) });
      await call('game.step', { ticks: 300 });
      const observed = await call('game.observe');
      const player = observed.json.result.actors.find((a: { id: string }) => a.id === 'player');
      expect(Math.hypot(player.position[0] + 1, player.position[2] - 1)).toBeLessThan(0.15);
      expect(observed.json.result.recentEvents.some((e: { type: string }) => e.type === 'action.completed')).toBe(true);
      expect(observed.json.result.performance.tick.samples).toBeGreaterThan(0);
    });

    it('applies game rules to semantic actions', async () => {
      await call('game.pause');
      const { json } = await call('game.act', { type: 'MoveTo', actor: 'ghost', x: 0, z: 0 });
      expect(json.result.outcome).toMatchObject({ status: 'rejected', code: 'UNKNOWN_ACTOR' });
    });

    it('does not repeat a mutation with the same request ID', async () => {
      await call('game.pause');
      const headers = { 'x-request-id': 'once' };
      const first = await call('game.step', { ticks: 3 }, headers);
      const tick = host.tick;
      const second = await call('game.step', { ticks: 3 }, headers);
      expect(first.json.duplicate).toBeUndefined();
      expect(second.json.duplicate).toBe(true);
      expect(host.tick).toBe(tick);
    });

    it('explains that a headless world has no view to capture', async () => {
      const { status, json } = await call('game.capture');
      expect(status).toBe(409);
      expect(json.error.code).toBe('NO_VIEW');
    });

    it('stores a capture from a view as an artifact', async () => {
      const view = await connect();
      view.socket.on('message', (data) => {
        const message = JSON.parse(data.toString()) as HostToView;
        if (message.type !== 'capture.request') return;
        view.socket.send(JSON.stringify({
          type: 'capture.result',
          id: message.id,
          pngBase64: Buffer.from('fake-png').toString('base64'),
          tick: 3,
          viewport: [640, 360],
          camera: { position: [0, 2, 5], target: [0, 1, 0], fov: 42 },
        }));
      });
      const { json } = await call('game.capture');
      expect(json.result).toMatchObject({ captureTick: 3, viewport: [640, 360] });
      const read = await call('artifact.read', { name: json.result.artifact });
      expect(Buffer.from(read.json.result.base64, 'base64').toString()).toBe('fake-png');
      expect((await call('artifact.list')).json.result.artifacts).toContain(json.result.artifact);
      expect((await call('artifact.read', { name: '../secret' })).json.error.code).toBe('INVALID_PARAMS');
      view.socket.close();
    });

    it('resets to the fixture', async () => {
      await call('game.pause');
      await call('game.step', { ticks: 10 });
      await call('game.reset', { seed: 5 });
      expect(host.tick).toBe(0);
    });

    it('limits request size', async () => {
      const { json } = await call('game.act', { type: 'x', padding: 'y'.repeat(70 * 1024) });
      expect(json.error.code).toBe('BODY_TOO_LARGE');
    });
  });

  describe('security boundaries (HIGH-10, MED-09)', () => {
    it('rejects non-loopback Host headers (DNS rebinding)', async () => {
      const { request } = await import('node:http');
      const status = await new Promise<number>((done, fail) => {
        const req = request({ hostname: '127.0.0.1', port: server.port, path: '/health', headers: { Host: 'evil.example:1234' } }, (res) => {
          res.resume();
          done(res.statusCode ?? 0);
        });
        req.on('error', fail);
        req.end();
      });
      expect(status).toBe(403);
    });

    it('rejects symlinks escaping projectDir in /world/* and loadProject', async () => {
      const { cp, symlink, writeFile } = await import('node:fs/promises');
      const { join } = await import('node:path');
      const outside = join(artifacts, 'outside-secret.json');
      await writeFile(outside, JSON.stringify({ secret: true }), 'utf8');
      const proj = join(artifacts, 'symlink-proj');
      await cp(FIXTURE, proj, { recursive: true });
      await symlink(outside, join(proj, 'leaked.json'));

      const symServer = await startWorldServer({ host, projectDir: proj, viewToken: VIEW, requireHttpAuth: true });
      try {
        expect((await fetch(`http://127.0.0.1:${symServer.port}/world/project.json`)).status).toBe(403);
        expect((await fetch(`http://127.0.0.1:${symServer.port}/world/project.json`, {
          headers: { 'X-View-Token': VIEW },
        })).status).toBe(200);
        expect((await fetch(`http://127.0.0.1:${symServer.port}/world/leaked.json`, {
          headers: { 'X-View-Token': VIEW },
        })).status).toBe(404);
      } finally {
        await symServer.close();
      }

      // loadProject refuses both relative traversal and symlinks escaping projectDir.
      await expect(loadProject(proj, undefined, async (p) => {
        if (p.endsWith('project.json')) {
          return JSON.stringify({
            schemaVersion: 1,
            id: 'evil',
            name: 'Evil',
            entryScene: 'main',
            scenes: { main: '../outside-secret.json' },
            assetManifest: 'assets/manifest.json',
          });
        }
        return '{}';
      })).rejects.toThrow(/escapes/);

      await expect(loadProject(proj, undefined, async (p) => {
        if (p.endsWith('project.json')) {
          return JSON.stringify({
            schemaVersion: 1,
            id: 'evil',
            name: 'Evil',
            entryScene: 'main',
            scenes: { main: 'leaked.json' },
            assetManifest: 'assets/manifest.json',
          });
        }
        return '{}';
      })).rejects.toThrow(/symlink escapes/);
    });
  });
});
