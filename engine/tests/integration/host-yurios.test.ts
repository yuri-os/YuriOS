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
import { buildTowerScene } from '../../tools/tower-builder.ts';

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
    // MED-09: YuriOS-spawned world-host requires X-View-Token or X-Host-Token on /health and /world/*.
    expect((await fetch(`http://127.0.0.1:${second.ready.port}/health`)).status).toBe(403);
    expect((await fetch(`http://127.0.0.1:${second.ready.port}/world/project.json`)).status).toBe(403);
    const health = await (await fetch(`http://127.0.0.1:${second.ready.port}/health`, {
      headers: { 'X-Host-Token': 'ht-1' },
    })).json() as { tick: number; personaBound: boolean };
    expect(health.personaBound).toBe(true);
    expect(health.tick).toBeGreaterThanOrEqual(saved.tick);

    const exit2 = new Promise<number | null>((done) => second.proc.on('exit', done));
    second.proc.kill('SIGTERM');
    expect(await exit2).toBe(0);
  }, 30_000);

  it('builds a multi-unit house tower and auto-expands residential floors past 8 residents (SPEC §40.7)', async () => {
    const base = await buildTowerScene({
      projectDir: FIXTURE,
      sceneId: 'test-house-8',
      worldId: 'new-york',
      theme: 'manhattan-dusk',
      residentialFloors: 2,
      unitsPerFloor: 4,
      includeDefaultNpc: false,
      leaveOutMissing: true,
    });
    expect(base.counts.units).toBe(9); // penthouse duplex + 2 residential floors × 4
    expect(base.counts.liftStops).toBe(5); // G, 20, 21, 30, R

    const expanded = await buildTowerScene({
      projectDir: FIXTURE,
      sceneId: 'test-house-10',
      worldId: 'new-york',
      theme: 'manhattan-dusk',
      residentialFloors: 2,
      unitsPerFloor: 4,
      minUnits: 10,
      includeDefaultNpc: false,
      leaveOutMissing: true,
    });
    expect(expanded.counts.units).toBe(13); // penthouse duplex + auto-expanded 3 residential floors × 4
    expect(expanded.counts.liftStops).toBe(6); // G, 20, 21, 22, 30, R
    const units = expanded.scene['units'] as Array<{ id: string; anchors: Record<string, unknown>; arrival: number[]; spawn: number[] }>;
    expect(units.length).toBe(13);
    expect(units[0]?.id).toBe('penthouse');
    expect(units[0]?.anchors['stairs']).toBeDefined();
    for (const unit of units) {
      expect(unit.anchors['bed']).toBeDefined();
      expect(unit.anchors['window']).toBeDefined();
      expect(unit.anchors['desk']).toBeDefined();
      expect(unit.anchors['seat']).toBeDefined();
      expect(unit.anchors['door']).toBeDefined();
      expect(unit.arrival.length).toBe(3);
      expect(unit.spawn.length).toBe(3);
    }
  });

  it('strips hardcoded fixture demo NPCs (npc-darkness) in personaBound mode (SPEC §40.7)', async () => {
    const data = await loadProject(FIXTURE, 'new-york');
    const host = await WorldHost.create({ data, assetBase: '/worlds/ny/world/', personaBound: true });
    hosts.push(host);
    const ids = host.snapshot().actors.map((a) => a.id);
    expect(ids).toContain('player');
    expect(ids).not.toContain('npc-darkness');
  });

  it('spawns dynamic residents with host vrmUrl, relays presentation, teleports user.arrive, and gates spatial presence by freecam (SPEC §40.7)', async () => {
    const data = await loadProject(FIXTURE, 'house-tower');
    const host = await WorldHost.create({ data, assetBase: '/worlds/ht/world/', personaBound: true });
    hosts.push(host);
    const bridge = createYuriOSHostBridge({ host, statusIntervalMs: 0 });
    const received: EngineMsg[] = [];
    const conn = bridge.attach((msg) => received.push(msg));

    // Welcome lists the penthouse duplex first plus all 8 residential floor units.
    const welcome = received.find((m) => m.type === 'welcome');
    expect(welcome?.type === 'welcome').toBe(true);
    if (welcome?.type === 'welcome') {
      expect(welcome.units.length).toBe(9);
      expect(welcome.units[0]).toBe('penthouse');
    }

    // Spawn 3 dynamic residents in 3 different units with host-supplied VRM URLs.
    for (const [id, unitId] of [['yuri', 'unit-20a'], ['adia', 'unit-20b'], ['mika', 'unit-21a']] as const) {
      conn.receive({
        type: 'resident.add',
        actorId: id,
        characterId: id,
        name: id.toUpperCase(),
        unitId,
        vrmUrl: `/api/bodies/vrm/${id}.vrm`,
        metrics: { height: 1.62, eyeHeight: 1.49 },
      });
    }
    const snap1 = host.snapshot();
    const yuri = snap1.actors.find((a) => a.id === 'yuri');
    expect(yuri?.vrmUrl).toBe('/api/bodies/vrm/yuri.vrm');
    expect(yuri?.unitId).toBe('unit-20a');
    expect(yuri?.height).toBeCloseTo(1.62);

    // Forward §4 presentation op and verify it surfaces on ActorSnapshot.
    conn.receive({
      type: 'presentation',
      actorId: 'yuri',
      op: 'expression',
      params: { name: 'tender', intensity: 0.9, reset_ms: 4000 },
    });
    const snap2 = host.snapshot();
    expect(snap2.actors.find((a) => a.id === 'yuri')?.presentation?.expression?.name).toBe('tender');

    // Attach a non-freecam view and arrive at mika's unit (floor 21).
    const view = host.attachView(() => undefined);
    received.length = 0;
    conn.receive({ type: 'user.arrive', actorId: 'mika' });
    const afterArrive = [...received].reverse().find((m) => m.type === 'user');
    expect(afterArrive?.type).toBe('user');
    if (afterArrive?.type === 'user') {
      expect(afterArrive.unit).toBe('unit-21a');
      expect(afterArrive.near).toContain('mika');
      expect(afterArrive.near).not.toContain('yuri');
      expect(afterArrive.freecam).toBe(false);
    }

    // Switching the sole view into freecam immediately clears spatial presence.
    received.length = 0;
    view.receive({ type: 'view.state', freecam: true });
    const inFreecam = [...received].reverse().find((m) => m.type === 'user');
    expect(inFreecam?.type).toBe('user');
    if (inFreecam?.type === 'user') {
      expect(inFreecam.freecam).toBe(true);
      expect(inFreecam.near).toEqual([]);
    }

    // Despawning a resident removes her actor cleanly.
    conn.receive({ type: 'resident.remove', actorId: 'adia' });
    expect(host.snapshot().actors.some((a) => a.id === 'adia')).toBe(false);

    view.detach();
    conn.detach();
    bridge.dispose();
  });

  it('executes multi-storey lift moveTo intent, reports unreachable failure, and runs schedule fallback (SPEC §40.8)', async () => {
    const data = await loadProject(FIXTURE, 'house-tower');
    const host = await WorldHost.create({ data, assetBase: '/worlds/ht/world/', personaBound: true });
    hosts.push(host);
    host.pause();
    const bridge = createYuriOSHostBridge({ host, statusIntervalMs: 0 });
    const received: EngineMsg[] = [];
    const conn = bridge.attach((msg) => received.push(msg));

    conn.receive({
      type: 'resident.add',
      actorId: 'yuri',
      characterId: 'yuri',
      name: 'Yuri',
      unitId: 'unit-20a',
      vrmUrl: '/api/bodies/vrm/yuri.vrm',
      driver: 'external',
    });

    // Initial perception places Yuri in unit-20a on Floor 20.
    const initPerc = [...received].reverse().find((m) => m.type === 'perception' && m.actorId === 'yuri');
    expect(initPerc?.type).toBe('perception');
    if (initPerc?.type === 'perception') {
      expect(initPerc.location.unit).toBe('unit-20a');
      expect(initPerc.location.floor).toBe(20);
      expect(initPerc.nearby_objects.some((o) => o.label === 'window')).toBe(true);
    }

    // 1. Unreachable place reports structured failure immediately.
    conn.receive({ type: 'intent', id: 'bad-1', actorId: 'yuri', kind: 'moveTo', target: 'nonexistent-room' });
    const badOut = received.find((m) => m.type === 'outcome' && m.intent_id === 'bad-1');
    expect(badOut?.type).toBe('outcome');
    if (badOut?.type === 'outcome') expect(badOut.status).toBe('unreachable');

    // 2. Real multi-storey trip: Yuri walks out of unit-20a, takes the lift from Floor 20 -> Floor 21, and walks into unit-21a!
    received.length = 0;
    conn.receive({ type: 'intent', id: 'lift-trip', actorId: 'yuri', kind: 'moveTo', target: 'unit-21a' });
    let tripOutcome: EngineMsg | undefined;
    for (let step = 0; step < 3000; step++) {
      host.stepTicks(1);
      tripOutcome = received.find((m) => m.type === 'outcome' && m.intent_id === 'lift-trip');
      if (tripOutcome) break;
    }
    expect(tripOutcome?.type).toBe('outcome');
    if (tripOutcome?.type === 'outcome') {
      expect(tripOutcome.status).toBe('done');
    }
    const finalPerc = [...received].reverse().find((m) => m.type === 'perception' && m.actorId === 'yuri');
    expect(finalPerc?.type).toBe('perception');
    if (finalPerc?.type === 'perception') {
      expect(finalPerc.location.unit).toBe('unit-21a');
      expect(finalPerc.location.floor).toBe(21);
    }

    // 3. Hand back to schedule fallback driver: Yuri walks back toward her own unit's schedule anchor with zero external intents.
    received.length = 0;
    const beforePos = [...host.snapshot().actors.find((a) => a.id === 'yuri')!.position];
    conn.receive({ type: 'resident.driver', actorId: 'yuri', driver: 'schedule' });
    host.stepTicks(180);
    const afterPos = host.snapshot().actors.find((a) => a.id === 'yuri')!.position;
    const moved = Math.hypot(afterPos[0] - beforePos[0]!, afterPos[2] - beforePos[2]!);
    expect(moved).toBeGreaterThan(0.5);
    // Schedule driver never fabricates fake host intent outcomes.
    expect(received.some((m) => m.type === 'outcome')).toBe(false);

    conn.detach();
    bridge.dispose();
  }, 20_000);

  it('places a cottage resident at home indoors and outside on the jetty, never in a corridor (SPEC §40.8)', async () => {
    const data = await loadProject(FIXTURE, 'cottage');
    const host = await WorldHost.create({ data, assetBase: '/worlds/lc/world/', personaBound: true });
    hosts.push(host);
    host.pause();
    const bridge = createYuriOSHostBridge({ host, statusIntervalMs: 0 });
    const received: EngineMsg[] = [];
    const conn = bridge.attach((msg) => received.push(msg));
    conn.receive({ type: 'resident.add', actorId: 'yuri', characterId: 'yuri', name: 'Yuri', unitId: 'cottage', vrmUrl: '/api/bodies/vrm/yuri.vrm', driver: 'external' });
    const where = () => {
      const perception = [...received].reverse().find((m) => m.type === 'perception' && m.actorId === 'yuri');
      return perception?.type === 'perception' ? perception.location : undefined;
    };
    expect(where()).toMatchObject({ unit: 'cottage', room: 'Lakeside Cottage' });

    conn.receive({ type: 'intent', id: 'to-jetty', actorId: 'yuri', kind: 'moveTo', target: 'jetty' });
    let outcome: EngineMsg | undefined;
    for (let step = 0; step < 6000 && !outcome; step++) {
      host.stepTicks(1);
      outcome = received.find((m) => m.type === 'outcome' && m.intent_id === 'to-jetty');
    }
    expect(outcome?.type === 'outcome' ? [outcome.status, (outcome as { reason?: string }).reason] : outcome).toEqual(['done', undefined]);
    host.stepTicks(30);
    expect(where()?.room).toBe('outside');
    expect(where()?.unit).toBeUndefined();
  }, 60000);

  it('routes earshot speech only to residents within earshot and excludes distant units (SPEC §40.9)', async () => {
    const data = await loadProject(FIXTURE, 'house-tower');
    const host = await WorldHost.create({ data, assetBase: '/worlds/ht/world/', personaBound: true });
    hosts.push(host);
    host.pause();
    const bridge = createYuriOSHostBridge({ host, statusIntervalMs: 0 });
    const received: EngineMsg[] = [];
    const conn = bridge.attach((msg) => received.push(msg));

    // Yuri and Hana share unit-20a; Mina lives upstairs in unit-21a (out of earshot).
    conn.receive({
      type: 'resident.add',
      actorId: 'yuri',
      characterId: 'yuri',
      name: 'Yuri',
      unitId: 'unit-20a',
      driver: 'external',
    });
    conn.receive({
      type: 'resident.add',
      actorId: 'hana',
      characterId: 'hana',
      name: 'Hana',
      unitId: 'unit-20a',
      driver: 'external',
    });
    conn.receive({
      type: 'resident.add',
      actorId: 'mina',
      characterId: 'mina',
      name: 'Mina',
      unitId: 'unit-21a',
      driver: 'external',
    });

    received.length = 0;
    conn.receive({
      type: 'speech',
      actorId: 'yuri',
      active: true,
      text: 'Want some tea?',
    });

    const hanaHeard = received.filter((m) => m.type === 'perception' && m.actorId === 'hana' && m.heard.length > 0);
    const minaHeard = received.filter((m) => m.type === 'perception' && m.actorId === 'mina' && m.heard.length > 0);
    const yuriSelf = received.filter((m) => m.type === 'perception' && m.actorId === 'yuri' && m.heard.length > 0);

    expect(hanaHeard.length).toBe(1);
    if (hanaHeard[0]?.type === 'perception') {
      expect(hanaHeard[0].heard[0]?.speaker).toBe('yuri');
      expect(hanaHeard[0].heard[0]?.text).toBe('Want some tea?');
    }
    expect(minaHeard.length).toBe(0);
    expect(yuriSelf.length).toBe(0);

    // Subsequent perception does not replay the same heard utterance twice.
    received.length = 0;
    host.stepTicks(305);
    const hanaAgain = received.filter((m) => m.type === 'perception' && m.actorId === 'hana' && m.heard.length > 0);
    expect(hanaAgain.length).toBe(0);

    conn.detach();
    bridge.dispose();
  }, 15_000);

  it('holds a resident the user talks to: she stops, faces them, and is released when they walk off (SPEC §40.7)', async () => {
    const data = await loadProject(FIXTURE, 'house-tower');
    const host = await WorldHost.create({ data, assetBase: '/worlds/ht/world/', personaBound: true });
    hosts.push(host);
    host.pause();
    const bridge = createYuriOSHostBridge({ host, statusIntervalMs: 0 });
    const received: EngineMsg[] = [];
    const conn = bridge.attach((msg) => received.push(msg));
    conn.receive({ type: 'resident.add', actorId: 'yuri', characterId: 'yuri', name: 'Yuri', unitId: 'unit-20a', driver: 'schedule' });
    host.stepTicks(2);

    const user = host.controlled!;
    const her = host.actorLocomotionState('yuri')!.position;
    host.teleportActor(user, [her[0] + 1.4, her[1], her[2]], 0);
    received.length = 0;
    host.submit({ type: 'Interact', actor: user, target: 'yuri', verb: 'talk' } as never);
    host.stepTicks(2);

    const engagedMsgs = received.filter((m) => m.type === 'lifecycle' && m.kind === 'engaged');
    expect(engagedMsgs).toHaveLength(1);
    expect(engagedMsgs[0]).toMatchObject({ actorId: 'yuri', detail: 'talk' });
    // Turned to face the user, who stands on her +x side.
    const yaw = host.snapshot().actors.find((a) => a.id === 'yuri')!.yaw;
    expect(Math.abs(yaw - Math.PI / 2)).toBeLessThan(0.05);

    // The schedule fallback would otherwise walk her to an anchor every ~15 s.
    const before = host.actorLocomotionState('yuri')!.position;
    host.stepTicks(1900);
    const after = host.actorLocomotionState('yuri')!.position;
    expect(Math.hypot(after[0] - before[0], after[2] - before[2])).toBeLessThan(0.05);
    expect(received.some((m) => m.type === 'lifecycle' && m.kind === 'disengaged')).toBe(false);

    // Walking off releases her.
    host.teleportActor(user, [her[0] + 9, her[1], her[2]], 0);
    host.stepTicks(20);
    const released = received.filter((m) => m.type === 'lifecycle' && m.kind === 'disengaged');
    expect(released).toHaveLength(1);
    expect(released[0]).toMatchObject({ actorId: 'yuri', detail: 'the user walked away' });

    // Speech addressed to her from across the building does not stop her; from nearby it does.
    received.length = 0;
    conn.receive({ type: 'speech', actorId: 'user', active: true, text: 'hey', target: 'yuri' });
    expect(received.some((m) => m.type === 'lifecycle' && m.kind === 'engaged')).toBe(false);
    const now = host.actorLocomotionState('yuri')!.position;
    host.teleportActor(user, [now[0] + 3, now[1], now[2]], 0);
    conn.receive({ type: 'speech', actorId: 'user', active: true, text: 'hey', target: 'yuri' });
    expect(received.filter((m) => m.type === 'lifecycle' && m.kind === 'engaged')).toHaveLength(1);

    conn.detach();
    bridge.dispose();
  }, 20_000);

  it('reloads its scene from disk on scene.reload and keeps the world clock in sim mode (SPEC §40.5, §40.7)', async () => {
    const data = await loadProject(FIXTURE, 'house-tower');
    const host = await WorldHost.create({ data, personaBound: true });
    hosts.push(host);
    host.pause();
    let reloads = 0;
    const bridge = createYuriOSHostBridge({
      host,
      statusIntervalMs: 0,
      reloadScene: async () => {
        reloads += 1;
        await host.reload(await loadProject(FIXTURE, 'house-tower'));
      },
    });
    const received: EngineMsg[] = [];
    const conn = bridge.attach((msg) => received.push(msg));

    conn.receive({ type: 'scene.reload' });
    await new Promise((done) => setTimeout(done, 200));
    expect(reloads).toBe(1);
    expect(received.some((m) => m.type === 'lifecycle' && m.kind === 'scene_changed')).toBe(true);

    // `sim` sets the pace and keeps the hour; `realtime` sets the house's hour.
    host.submit({ type: 'SetTime', time: 21.5, timeScale: 0 } as never);
    host.stepTicks(1);
    conn.receive({ type: 'clock.sync', mode: 'sim', epochMs: 0, hourOfDay: 9 });
    host.stepTicks(1);
    expect(host.snapshot().environment?.time ?? 0).toBeGreaterThan(21);
    conn.receive({ type: 'clock.sync', mode: 'realtime', epochMs: 0, hourOfDay: 9 });
    host.stepTicks(1);
    expect(host.snapshot().environment?.time).toBeCloseTo(9, 1);

    conn.detach();
    bridge.dispose();

    // A world-host that cannot reload says so instead of going quiet.
    const silent = createYuriOSHostBridge({ host, statusIntervalMs: 0 });
    const said: EngineMsg[] = [];
    const conn2 = silent.attach((msg) => said.push(msg));
    conn2.receive({ type: 'scene.reload' });
    expect(said.some((m) => m.type === 'diagnostic' && m.code === 'SCENE_RELOAD_FAILED')).toBe(true);
    conn2.detach();
    silent.dispose();
  }, 30_000);
});
