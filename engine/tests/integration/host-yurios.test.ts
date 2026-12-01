import { spawn } from 'node:child_process';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { WebSocket } from 'ws';
import { createYuriOSHostBridge } from '@yuri3d/adapter-host-yurios';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { EngineToHost, HOST_PROTOCOL_VERSION, HostToEngine, validate, type EngineToHost as EngineMsg } from '@yuri3d/schema';
import { startWorldServer, type WorldServer } from '@yuri3d/world-host';

const ENGINE_ROOT = resolve(import.meta.dirname, '../..');
const FIXTURE = resolve(ENGINE_ROOT, 'examples/m0-fixture');
const CONTRACT_FIXTURE = resolve(ENGINE_ROOT, 'packages/schema/fixtures/host-v1.json');

describe('host-v1 protocol and YuriOS world-host integration (P1)', () => {
  const tempDirs: string[] = [];
  const servers: WorldServer[] = [];
  const hosts: WorldHost[] = [];

  afterEach(async () => {
    for (const host of hosts.splice(0)) host.dispose();
    for (const server of servers.splice(0)) await server.close();
    for (const dir of tempDirs.splice(0)) await rm(dir, { recursive: true, force: true });
  });

  it('validates every shared host-v1 contract fixture', async () => {
    const raw = JSON.parse(await readFile(CONTRACT_FIXTURE, 'utf8')) as {
      protocol: string;
      hostToEngine: { valid: unknown[]; invalid: unknown[] };
      engineToHost: { valid: unknown[]; invalid: unknown[] };
    };
    expect(raw.protocol).toBe(HOST_PROTOCOL_VERSION);
    for (const msg of raw.hostToEngine.valid) {
      expect(validate(HostToEngine, msg).ok, JSON.stringify(msg)).toBe(true);
    }
    for (const msg of raw.hostToEngine.invalid) {
      expect(validate(HostToEngine, msg).ok, JSON.stringify(msg)).toBe(false);
    }
    for (const msg of raw.engineToHost.valid) {
      expect(validate(EngineToHost, msg).ok, JSON.stringify(msg)).toBe(true);
    }
    for (const msg of raw.engineToHost.invalid) {
      expect(validate(EngineToHost, msg).ok, JSON.stringify(msg)).toBe(false);
    }
  });

  it('speaks host-v1 on /host, emits diagnostics on bad ops, and blocks rewind on persona-bound worlds', async () => {
    const data = await loadProject(FIXTURE, 'main');
    const host = await WorldHost.create({ data, assetBase: '/world/', personaBound: true });
    hosts.push(host);
    let saveCalls = 0;
    const bridge = createYuriOSHostBridge({
      host,
      saveNow: async () => { saveCalls += 1; },
      statusIntervalMs: 0,
    });
    const server = await startWorldServer({
      host,
      projectDir: FIXTURE,
      viewToken: 'v-tok',
      hostToken: 'h-tok',
      hostBridge: bridge,
    });
    servers.push(server);

    // Wrong host token is refused.
    const rejected = await new Promise<number>((done) => {
      const ws = new WebSocket(`ws://127.0.0.1:${server.port}/host`, { headers: { 'x-host-token': 'wrong' } });
      ws.on('unexpected-response', (_req, res) => done(res.statusCode ?? 0));
    });
    expect(rejected).toBe(403);

    // Valid /host connection receives welcome and responds to hello, save.now, and unknown ops.
    const received: EngineMsg[] = [];
    const ws = new WebSocket(`ws://127.0.0.1:${server.port}/host`, { headers: { 'x-host-token': 'h-tok' } });
    ws.on('message', (buf) => received.push(JSON.parse(buf.toString()) as EngineMsg));
    await new Promise<void>((done, fail) => {
      ws.on('open', () => done());
      ws.on('error', fail);
    });

    const waitFor = async (predicate: (m: EngineMsg) => boolean) => {
      const deadline = Date.now() + 2000;
      while (Date.now() < deadline) {
        const hit = received.find(predicate);
        if (hit) return hit;
        await new Promise((r) => setTimeout(r, 10));
      }
      throw new Error(`Timed out waiting for message; got ${JSON.stringify(received)}`);
    };

    const welcome = await waitFor((m) => m.type === 'welcome');
    expect(welcome.type === 'welcome' && welcome.protocol).toBe('host-v1');

    ws.send(JSON.stringify({ type: 'save.now', requestId: 'req-1' }));
    const saved = await waitFor((m) => m.type === 'lifecycle' && m.kind === 'saved' && m.requestId === 'req-1');
    expect(saved.type).toBe('lifecycle');
    expect(saveCalls).toBe(1);

    // Unknown op produces diagnostic without crashing.
    ws.send(JSON.stringify({ type: 'totally.unknown', payload: 123 }));
    const diag = await waitFor((m) => m.type === 'diagnostic' && m.rawType === 'totally.unknown');
    expect(diag.type).toBe('diagnostic');

    // Unsupported protocol version produces diagnostic without crashing.
    ws.send(JSON.stringify({ type: 'hello', protocol: 'host-v99', worldId: 'test', personaBound: true }));
    const protoDiag = await waitFor((m) => m.type === 'diagnostic' && m.code === 'UNSUPPORTED_PROTOCOL');
    expect(protoDiag.type).toBe('diagnostic');

    // Persona-bound view refuses load.request.
    const viewWs = new WebSocket(`ws://127.0.0.1:${server.port}/view?token=v-tok`);
    const viewMsgs: unknown[] = [];
    viewWs.on('message', (buf) => viewMsgs.push(JSON.parse(buf.toString())));
    await new Promise<void>((done) => viewWs.on('open', () => done()));
    viewWs.send(JSON.stringify({ type: 'load.request', id: 'l1', save: host.checkpoint() }));
    const deadline = Date.now() + 2000;
    while (Date.now() < deadline && !viewMsgs.some((m) => (m as { type?: string }).type === 'load.result')) {
      await new Promise((r) => setTimeout(r, 10));
    }
    const loadResult = viewMsgs.find((m) => (m as { type?: string }).type === 'load.result') as { error?: string } | undefined;
    expect(loadResult?.error).toContain('REWIND_DISABLED');

    viewWs.close();
    ws.close();
    bridge.dispose();
  });

  it('resolves shared assets and scenes through --library fallback', async () => {
    const dir = await mkdtemp(join(tmpdir(), 'yuri3d-lib-'));
    tempDirs.push(dir);
    await mkdir(join(dir, 'scenes'), { recursive: true });
    // Project copies only project.json + scene, referencing shared manifest & assets in FIXTURE via libraryDir.
    const srcProject = JSON.parse(await readFile(join(FIXTURE, 'project.json'), 'utf8')) as Record<string, unknown>;
    await writeFile(join(dir, 'project.json'), JSON.stringify({
      ...srcProject,
      id: 'lightweight-world',
      name: 'Lightweight',
      entryScene: 'main',
      scenes: { main: 'scenes/main.scene.json' },
    }), 'utf8');
    await writeFile(join(dir, 'scenes/main.scene.json'), await readFile(join(FIXTURE, 'scenes/main.scene.json'), 'utf8'), 'utf8');

    const data = await loadProject(dir, 'main', undefined, { libraryDir: FIXTURE });
    expect(data.scene.id).toBe('main');
    expect(data.manifest.assets.length).toBeGreaterThan(10);

    const host = await WorldHost.create({ data, assetBase: '/world/' });
    hosts.push(host);
    const server = await startWorldServer({ host, projectDir: dir, libraryDir: FIXTURE, viewToken: 'v' });
    servers.push(server);

    const manifestRes = await fetch(`http://127.0.0.1:${server.port}/world/assets/manifest.json`);
    expect(manifestRes.status).toBe(200);
  });

  it('boots cli.ts with --token-stdin and restores autosave after SIGTERM restart', async () => {
    const dir = await mkdtemp(join(tmpdir(), 'yuri3d-cli-'));
    tempDirs.push(dir);
    const saveFile = join(dir, 'saves', 'autosave.json');

    const runCli = () => new Promise<{ proc: ReturnType<typeof spawn>; ready: { port: number; session: string; protocol: string } }>((done, fail) => {
      const proc = spawn(process.execPath, [
        resolve(ENGINE_ROOT, 'packages/world-host/src/cli.ts'),
        '--project', FIXTURE,
        '--scene', 'main',
        '--save', saveFile,
        '--autosave-ms', '60000',
        '--persona-bound',
        '--token-stdin',
        '--port', '0',
      ], { stdio: ['pipe', 'pipe', 'pipe'] });
      let out = '';
      let err = '';
      proc.stderr.on('data', (c: Buffer) => { err += c.toString(); });
      proc.stdout.on('data', (c: Buffer) => {
        out += c.toString();
        const nl = out.indexOf('\n');
        if (nl >= 0) {
          try {
            done({ proc, ready: JSON.parse(out.slice(0, nl)) as { port: number; session: string; protocol: string } });
          } catch (e) {
            fail(e);
          }
        }
      });
      proc.on('exit', (code) => {
        if (!out.includes('\n')) fail(new Error(`cli exited ${code}: ${err}`));
      });
      proc.stdin.write(`${JSON.stringify({ viewToken: 'vt-1', hostToken: 'ht-1' })}\n`);
      proc.stdin.end();
    });

    const first = await runCli();
    expect(first.ready.protocol).toBe('host-v1');
    // Let it tick a bit, then SIGTERM so it flushes autosave.
    await new Promise((r) => setTimeout(r, 250));
    const exitPromise = new Promise<number | null>((done) => first.proc.on('exit', done));
    first.proc.kill('SIGTERM');
    expect(await exitPromise).toBe(0);

    const saved = JSON.parse(await readFile(saveFile, 'utf8')) as { tick: number };
    expect(saved.tick).toBeGreaterThan(0);

    // Restart from the same autosave and confirm tick continues from >= saved.tick.
    const second = await runCli();
    const health = await (await fetch(`http://127.0.0.1:${second.ready.port}/health`)).json() as { tick: number; personaBound: boolean };
    expect(health.personaBound).toBe(true);
    expect(health.tick).toBeGreaterThanOrEqual(saved.tick);

    const exit2 = new Promise<number | null>((done) => second.proc.on('exit', done));
    second.proc.kill('SIGTERM');
    expect(await exit2).toBe(0);
  }, 15_000);
});
