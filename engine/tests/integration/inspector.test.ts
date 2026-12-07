import { resolve } from 'node:path';
import { boxEdgePositions, closedCellPositions } from '@yuri3d/adapter-three';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { HostToView, Inspection, Welcome } from '@yuri3d/schema';
import { describe, expect, it } from 'vitest';
import { buildTree, logLines } from '../../apps/preview/src/inspector-model.ts';

const PROJECT = resolve(import.meta.dirname, '../../examples/m0-fixture');

const start = async (inspection: boolean) => {
  const host = await WorldHost.create({ data: await loadProject(PROJECT, 'farm'), seed: 1, inspection });
  host.pause();
  const messages: HostToView[] = [];
  const view = host.attachView((message) => messages.push(message));
  const results = () => messages.filter((message) => message.type === 'inspect.result') as Extract<HostToView, { type: 'inspect.result' }>[];
  return { host, view, messages, results };
};

describe('inspection through a view', () => {
  it('returns the whole world, and adds the grid only when asked', async () => {
    const { host, view, results } = await start(true);
    view.receive({ type: 'inspect.request', id: 'a', nav: false });
    view.receive({ type: 'inspect.request', id: 'b', nav: true });
    const [first, second] = results();
    expect(first!.inspection.entities['player']).toHaveProperty('transform');
    expect(first!.inspection.entities['npc-vita']).toHaveProperty('dialogue');
    expect(first!.inspection.nav).toBeUndefined();
    const nav = second!.inspection.nav!;
    expect(nav.open.length).toBe(nav.width * nav.depth);
    expect(nav.open).toContain('0');
    expect(nav.open).toContain('1');
    host.dispose();
  });

  it('pauses, resumes and steps by exactly the asked ticks, and always shows a step', async () => {
    const { host, view, messages } = await start(true);
    expect(host.isPaused).toBe(true);
    view.receive({ type: 'inspect.control', action: 'step', ticks: 7 });
    expect(host.tick).toBe(7);
    // Tick 7 is one that normal snapshots skip.
    expect(messages.filter((message) => message.type === 'snapshot').at(-1)).toMatchObject({ snapshot: { tick: 7 } });
    view.receive({ type: 'inspect.control', action: 'resume' });
    expect(host.isPaused).toBe(false);
    view.receive({ type: 'inspect.control', action: 'step', ticks: 5 }); // refused while running
    expect(host.tick).toBe(7);
    view.receive({ type: 'inspect.control', action: 'pause' });
    expect(host.isPaused).toBe(true);
    host.dispose();
  });

  it('refuses everything unless the host enabled it, as a shipped world does not', async () => {
    const { host, view, messages, results } = await start(false);
    const tick = host.tick;
    view.receive({ type: 'inspect.request', id: 'a', nav: true });
    view.receive({ type: 'inspect.control', action: 'step', ticks: 5 });
    view.receive({ type: 'inspect.control', action: 'resume' });
    expect(results()).toEqual([]);
    expect(host.tick).toBe(tick);
    expect(host.isPaused).toBe(true);
    expect(messages.filter((message) => message.type === 'error').map((message) => (message as { code: string }).code)).toEqual(['INSPECTION_DISABLED', 'INSPECTION_DISABLED', 'INSPECTION_DISABLED']);
    host.dispose();
  });

  it('rejects a step that is too large', async () => {
    const { host, view, messages } = await start(true);
    view.receive({ type: 'inspect.control', action: 'step', ticks: 100000 });
    expect(host.tick).toBe(0);
    expect(messages.at(-1)).toMatchObject({ type: 'error', code: 'INVALID_MESSAGE' });
    host.dispose();
  });
});

describe('the scene tree', () => {
  it('lists each thing once, under what it is, and places the selection', async () => {
    const { host, messages } = await start(true);
    const welcome = messages[0] as Welcome;
    const inspection = host.inspect();
    const groups = buildTree(welcome, inspection, host.snapshot().actors);
    const named = Object.fromEntries(groups.map((group) => [group.name, group.items]));
    expect(named['Actors']!.map((item) => item.id).sort()).toEqual(['npc-darkness', 'npc-vita', 'player']);
    expect(named['Models']!.length).toBe(welcome.scene.models.length);
    expect(named['Boxes']!.map((item) => item.id)).toEqual(['ground']); // model colliders are under Models

    const ids = groups.flatMap((group) => group.items.map((item) => item.id));
    expect(new Set(ids).size).toBe(ids.length);
    const house = named['Models']!.find((item) => item.id === 'house')!;
    expect(house.box).toMatchObject({ center: [-6.5, 1.5, -6.5], halfExtents: [3, 1.5, 2.5] });
    expect(house.properties).toHaveProperty('entry.triangles');
    expect(named['Actors']!.find((item) => item.id === 'player')!.properties).toHaveProperty('avatar');
    expect(house.source).toBe('models/#house');
    expect(named['Actors']!.find((item) => item.id === 'player')!.source).toBe('entities/#player');
    expect(named['Boxes']![0]!.source).toBe('staticBoxes/#ground');
    expect(groups.flatMap((group) => group.items).find((item) => item.id === '_control')?.source ?? null).toBeNull();
    host.dispose();
  });

  it('still lists the scene before the first inspection arrives', async () => {
    const { host, messages } = await start(true);
    const groups = buildTree(messages[0] as Welcome, null, host.snapshot().actors);
    expect(groups.map((group) => group.name)).toEqual(['Actors', 'Models', 'Boxes']);
    host.dispose();
  });

  it('puts the newest log lines first, and hides command noise', () => {
    const inspection: Inspection = { tick: 3, paused: false, entities: {}, events: [
      { seq: 1, tick: 1, type: 'first' },
      { seq: 2, tick: 2, type: 'command.outcome', data: {} },
      { seq: 3, tick: 3, type: 'latest', data: { a: 1 } },
    ] };
    expect(logLines(inspection, ['asset: broken'], ['boom'])).toEqual(['error: boom', 'asset: broken', '3: latest {"a":1}', '1: first']);
  });
});

describe('overlay geometry', () => {
  it('draws twelve edges per box, on its corners', () => {
    const positions = boxEdgePositions([{ center: [1, 2, 3], halfExtents: [1, 1, 1] }]);
    expect(positions.length).toBe(12 * 2 * 3);
    for (let i = 0; i < positions.length; i += 3) {
      expect([0, 2]).toContain(positions[i]);
      expect([1, 3]).toContain(positions[i + 1]);
      expect([2, 4]).toContain(positions[i + 2]);
    }
  });

  it('merges closed cells in a row, and draws nothing for open ones', () => {
    const nav = { cellSize: 1, originX: 0, originZ: 10, width: 4, depth: 2, open: '1001' + '0000' };
    const positions = closedCellPositions(nav, 0.5);
    expect(positions.length).toBe(2 * 6 * 3); // one run per row, however many cells it covers
    expect([...positions.slice(0, 3)]).toEqual([1, 0.5, 10]);
    expect(closedCellPositions({ ...nav, open: '1'.repeat(8) }, 0).length).toBe(0);
  });
});
