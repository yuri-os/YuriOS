import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { Simulation } from '@yuri3d/core';
import type { Inventory } from '@yuri3d/gameplay-inventory';
import type { Transform } from '@yuri3d/gameplay-locomotion';
import type { Friendship } from '@yuri3d/gameplay-social';
import { SaveError, WorldHost, createSimulation, playReplay, runScenario, stateHash, validateWorldData, type GameContent, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const load = () => loadProject(FIXTURE, 'village');
const scenario = () => JSON.parse(readFileSync(resolve(FIXTURE, 'scenarios/village-day-loop.scenario.json'), 'utf8'));

const pockets = (sim: Simulation) => sim.world.get<Inventory>('player', 'inventory')!;
const events = (sim: Simulation, type: string) => sim.eventsSince(0).filter((event) => event.type === type);

/** Puts the player next to something, so a test of a rule does not depend on walking there. */
function standAt(data: WorldData, x: number, z: number): WorldData {
  const player = data.scene.entities.find((entity) => entity.id === 'player')!;
  (player.components['transform'] as Transform).position = [x, 0.02, z];
  return data;
}

function act(sim: Simulation, command: Record<string, unknown>) {
  const requestId = `r${sim.tick}`;
  sim.submit({ ...command, type: String(command['type']), requestId });
  sim.step();
  return sim.outcome(requestId);
}

describe('the day loop, played the way a player does', () => {
  it('plants, waters, sleeps, harvests, sells, gifts, finishes the quest, then saves and reloads', async () => {
    const host = await WorldHost.create({ data: await load() });
    const report = await runScenario(host, scenario());
    expect(report.steps.filter((step) => !step.ok)).toEqual([]);
    expect(report.ok).toBe(true);
    host.dispose();
  }, 60_000);

  it('replays to the same state from the seed and the recorded commands alone', async () => {
    const data = await load();
    const host = await WorldHost.create({ data });
    const report = await runScenario(host, scenario());
    host.dispose();
    expect(report.replay.commands.length).toBeGreaterThan(20);
    expect(await playReplay(data, report.replay)).toBe(report.replay.stateHash);
  }, 60_000);

  it('notices a replay that was changed', async () => {
    const data = await load();
    const host = await WorldHost.create({ data });
    const report = await runScenario(host, scenario());
    host.dispose();
    const changed = { ...report.replay, commands: report.replay.commands.slice(0, 5) };
    expect(await playReplay(data, changed)).not.toBe(report.replay.stateHash);
  }, 60_000);

  it('reports the failing step instead of carrying on', async () => {
    const host = await WorldHost.create({ data: await load() });
    const report = await runScenario(host, { schemaVersion: 1, id: 'bad', scene: 'village', seed: 1, steps: [
      { do: 'assert', path: 'packs/gameplay.inventory/money', equals: 1 },
      { do: 'ticks', count: 5 },
    ] });
    expect(report.ok).toBe(false);
    expect(report.steps).toHaveLength(1);
    expect(report.steps[0]!.detail).toMatch(/is 60, not 1/);
    host.dispose();
  });

  it('continues a loaded game exactly as the original would have', async () => {
    const host = await WorldHost.create({ data: await load() });
    host.pause();
    host.submit({ type: 'QueueAction', actor: 'player', action: { kind: 'interact', target: 'plot-0', verb: 'plant' } });
    host.stepTicks(120);
    const save = structuredClone(host.checkpoint());
    host.stepTicks(600);
    const original = stateHash(host.simulation);
    await host.restore(save);
    host.stepTicks(600);
    expect(stateHash(host.simulation)).toBe(original);
    host.dispose();
  }, 60_000);
});

describe('farming rules', () => {
  const plant = { type: 'Interact', actor: 'player', target: 'plot-0', verb: 'plant' };
  const water = { type: 'Interact', actor: 'player', target: 'plot-0', verb: 'water' };
  const sleepNow = (sim: Simulation) => {
    const clock = sim.world.get<{ day: number }>('_time', 'clock')!;
    const day = clock.day;
    // The bed's own verb is covered by the scenario. This is the same transition, at the deadline.
    sim.world.get<{ ticks: number }>('_time', 'clock')!.ticks = 1e9;
    sim.step();
    expect(clock.day).toBe(day + 1);
  };

  it('only grows on days it was watered', async () => {
    const data = standAt(await load(), 3.9, 3.0);
    const sim = await createSimulation(data, 1);
    sim.step(2);
    expect(act(sim, plant)).toMatchObject({ status: 'accepted' });
    sleepNow(sim); // dry day
    expect(events(sim, 'farming.grew')).toHaveLength(0);
    expect(act(sim, water)).toMatchObject({ status: 'accepted' });
    sleepNow(sim);
    expect(events(sim, 'farming.grew')).toHaveLength(1);
    sim.physics!.dispose();
  });

  it('refuses everything out of reach, under the same rule as any other interaction', async () => {
    const sim = await createSimulation(await load(), 1);
    sim.step(2);
    expect(act(sim, plant)).toMatchObject({ code: 'OUT_OF_RANGE' });
    expect(pockets(sim).items.find((stack) => stack.item === 'radish-seeds')!.count).toBe(3);
    sim.physics!.dispose();
  });

  it('keeps the crop when there is no room for what it yields', async () => {
    const data = standAt(await load(), 3.9, 3.0);
    const sim = await createSimulation(data, 1);
    sim.step(2);
    act(sim, plant);
    for (let day = 0; day < 2; day++) {
      act(sim, water);
      sleepNow(sim);
    }
    pockets(sim).capacity = pockets(sim).items.length; // the radish would need one more stack
    expect(act(sim, { ...plant, verb: 'harvest' })).toMatchObject({ code: 'INVENTORY_FULL' });
    expect(sim.world.get<{ crop: string }>('plot-0', 'soil')!.crop).toBe('radish');
    sim.physics!.dispose();
  });

  it('cannot be watered without a tool', async () => {
    const sim = await createSimulation(standAt(await load(), 3.9, 3.0), 1);
    sim.step(2);
    act(sim, plant);
    pockets(sim).items = pockets(sim).items.filter((stack) => stack.item !== 'watering-can');
    expect(act(sim, water)).toMatchObject({ code: 'NO_TOOL' });
    sim.physics!.dispose();
  });

});

describe('gifts', () => {
  const vita = (sim: Simulation) => sim.world.get<Friendship>('npc-vita', 'friendship')!;
  const gift = { type: 'Interact', actor: 'player', target: 'npc-vita', verb: 'gift' };

  it('allows one a day, refuses tools, and scores by taste', async () => {
    const sim = await createSimulation(standAt(await load(), 2, -2.4), 1);
    sim.step(2);
    expect(act(sim, gift)).toMatchObject({ status: 'accepted' }); // seeds, which she dislikes
    expect(vita(sim).points).toBe(-20);
    expect(act(sim, gift)).toMatchObject({ code: 'ALREADY_GIFTED' });
    vita(sim).giftedDay = 0;
    act(sim, { type: 'SelectItem', actor: 'player', item: 'watering-can' });
    expect(act(sim, gift)).toMatchObject({ code: 'NOT_GIFTABLE' });
    expect(pockets(sim).items.some((stack) => stack.item === 'watering-can')).toBe(true);
    sim.physics!.dispose();
  });
});

describe('schedules', () => {
  const toMinute = (sim: Simulation, minute: number) => {
    sim.world.get<{ ticks: number }>('_time', 'clock')!.ticks = (minute - 360) * 45;
    sim.step();
  };
  const at = (sim: Simulation, id: string) => sim.world.get<Transform>(id, 'transform')!.position;
  const distance = (sim: Simulation, id: string, x: number, z: number) => Math.hypot(at(sim, id)[0] - x, at(sim, id)[2] - z);

  it('walks each actor to where the clock says, through normal commands', async () => {
    const sim = await createSimulation(await load(), 1);
    toMinute(sim, 720);
    sim.step(1200);
    expect(distance(sim, 'npc-vita', -1, 3)).toBeLessThan(0.7);
    toMinute(sim, 1020);
    sim.step(1200);
    expect(distance(sim, 'npc-darkness', -2.5, -2.5)).toBeLessThan(0.7);
    expect(events(sim, 'queue.started').some((event) => event.data['actor'] === 'npc-vita')).toBe(true);
    sim.physics!.dispose();
  });

  it('stands still for a conversation, then walks on', async () => {
    const sim = await createSimulation(standAt(await load(), 2, -2.4), 1);
    sim.step(2);
    expect(act(sim, { type: 'Interact', actor: 'player', target: 'npc-vita', verb: 'talk' })).toMatchObject({ status: 'accepted' });
    toMinute(sim, 720);
    const before = [...at(sim, 'npc-vita')];
    sim.step(300);
    expect(Math.hypot(at(sim, 'npc-vita')[0] - before[0]!, at(sim, 'npc-vita')[2] - before[2]!)).toBeLessThan(0.05);
    act(sim, { type: 'EndDialogue', actor: 'player' });
    sim.step(1200);
    expect(distance(sim, 'npc-vita', -1, 3)).toBeLessThan(0.7);
    sim.physics!.dispose();
  });
});

describe('the clock', () => {
  it('ends the day at the deadline, even if the player never sleeps', async () => {
    const sim = await createSimulation(await load(), 1);
    sim.world.get<{ ticks: number }>('_time', 'clock')!.ticks = (1560 - 360) * 45 - 2;
    sim.step(3);
    expect(sim.world.get<{ day: number; minute: number }>('_time', 'clock')).toMatchObject({ day: 2, minute: 360 });
    expect(events(sim, 'time.dayStarted')[0]!.data).toMatchObject({ reason: 'collapsed' });
    sim.physics!.dispose();
  });
});

describe('shops', () => {
  it('changes nothing when a trade fails', async () => {
    const sim = await createSimulation(standAt(await load(), -6, 3.8), 1);
    sim.step(2);
    const buy = { type: 'Buy', actor: 'player', shop: 'stall', item: 'radish-seeds' };
    expect(act(sim, { ...buy, count: 7 })).toMatchObject({ code: 'NOT_ENOUGH_MONEY' });
    expect(pockets(sim).money).toBe(60);
    pockets(sim).capacity = 1;
    pockets(sim).items = [{ item: 'watering-can', count: 1 }];
    expect(act(sim, { ...buy, count: 1 })).toMatchObject({ code: 'INVENTORY_FULL' });
    expect(pockets(sim).money).toBe(60);
    expect(act(sim, { type: 'Sell', actor: 'player', shop: 'stall', item: 'watering-can', count: 1 })).toMatchObject({ code: 'NOT_SELLABLE' });
    expect(act(sim, { ...buy, item: 'radish', count: 1 })).toMatchObject({ code: 'NOT_SOLD_HERE' });
    sim.physics!.dispose();
  });
});

describe('content and saves', () => {
  const rebuild = (data: WorldData, change: (content: GameContent, scene: WorldData['scene']) => void) => {
    const content = structuredClone(data.content!);
    const scene = structuredClone(data.scene);
    change(content, scene);
    return () => validateWorldData({ project: data.project, scene, manifest: data.manifest, content, artProfiles: Object.fromEntries(data.artProfiles.map((profile) => [profile.id, profile])) });
  };

  it('fails before play on references that lead nowhere', async () => {
    const data = await load();
    expect(rebuild(data, (content) => { content.crops![0]!.produceItem = 'ghost'; })).toThrow(/unknown item ghost/);
    expect(rebuild(data, (content) => { content.crops![0]!.grownModel = 'clip.idle'; })).toThrow(/not a GLB/);
    expect(rebuild(data, (content) => { content.shops![0]!.sells[0]!.item = 'ghost'; })).toThrow(/unknown item ghost/);
    expect(rebuild(data, (content) => { content.items!.push(content.items![0]!); })).toThrow(/duplicate item/);
    expect(rebuild(data, (_, scene) => { (scene.entities[0]!.components['inventory'] as Inventory).items[0]!.item = 'ghost'; })).toThrow(/unknown item ghost/);
    expect(rebuild(data, (_, scene) => { delete scene.entities.find((entity) => entity.id === 'stall')!.components['shop']; })).toThrow(/offers shop/);
    expect(rebuild(data, (_, scene) => { (scene.entities.find((entity) => entity.id === 'npc-vita')!.components['dialogue'] as { start: string }).start = 'ghost'; })).toThrow(/unknown node ghost/);
    expect(rebuild(data, (_, scene) => { scene.content = 'ghost'; })).toThrow(/unknown content/);
  });

  it('refuses a save that needs content this game no longer has, and keeps playing', async () => {
    const data = await load();
    const host = await WorldHost.create({ data });
    host.pause();
    host.stepTicks(2);
    const save = structuredClone(host.checkpoint());
    (save.entities['player']!['inventory'] as Inventory).items.push({ item: 'removed-thing', count: 1 });
    const tick = host.tick;
    await expect(host.restore(save)).rejects.toThrow(SaveError);
    await expect(host.restore(save)).rejects.toThrow(/removed-thing/);
    expect(host.tick).toBe(tick);
    host.dispose();
  });

  it('leaves the packs out of a scene that plays no content', async () => {
    const sim = await createSimulation(await loadProject(FIXTURE, 'm1'), 1);
    expect(Object.keys(sim.packageVersions)).not.toContain('gameplay.farming');
    expect(sim.world.has('_time')).toBe(false);
    sim.physics!.dispose();
  });
});
