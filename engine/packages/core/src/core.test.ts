import { describe, expect, it } from 'vitest';
import { Type } from '@yuri3d/schema';
import { FixedStepClock, SeededRng, Simulation, orderSystems, selectBodyTier, type GamePackage, type SystemDef } from './index.ts';

const sys = (id: string, phase: SystemDef['phase'], after?: string[]): SystemDef => ({ id, phase, after, run() {} });

describe('FixedStepClock', () => {
  it('turns elapsed time into whole steps and keeps the remainder', () => {
    const clock = new FixedStepClock(10);
    expect(clock.advance(25)).toBe(2);
    expect(clock.advance(5)).toBe(1);
  });

  it('limits catch-up and reports the overrun', () => {
    const clock = new FixedStepClock(10, 3);
    expect(clock.advance(1000)).toBe(3);
    expect(clock.droppedSteps).toBe(97);
  });
});

describe('SeededRng', () => {
  it('repeats from a seed and resumes from saved state', () => {
    const a = new SeededRng(7);
    const b = new SeededRng(7);
    expect([a.next(), a.next()]).toEqual([b.next(), b.next()]);
    const resumed = new SeededRng(0);
    resumed.state = a.state;
    expect(resumed.next()).toBe(a.next());
  });
});

describe('orderSystems', () => {
  it('orders by phase, then by dependency', () => {
    const ordered = orderSystems([sys('c', 'observe'), sys('b', 'input', ['a']), sys('a', 'input')]);
    expect(ordered.map((s) => s.id)).toEqual(['a', 'b', 'c']);
  });

  it('rejects cycles, unknown references, duplicates and backward phase dependencies', () => {
    expect(() => orderSystems([sys('a', 'input', ['b']), sys('b', 'input', ['a'])])).toThrow(/cycle/);
    expect(() => orderSystems([sys('a', 'input', ['ghost'])])).toThrow(/unknown/);
    expect(() => orderSystems([sys('a', 'input'), sys('a', 'input')])).toThrow(/Duplicate/);
    expect(() => orderSystems([sys('a', 'input', ['b']), sys('b', 'commit')])).toThrow(/later-phase/);
  });
});

describe('Simulation', () => {
  const counter: GamePackage = {
    id: 'counter',
    version: '1.0.0',
    components: { count: Type.Object({ value: Type.Integer() }) },
    commands: [{
      type: 'Add',
      schema: Type.Object({ type: Type.Literal('Add'), entity: Type.String(), by: Type.Integer() }),
      handle(command: { entity: string; by: number }, ctx) {
        const count = ctx.world.get<{ value: number }>(command.entity, 'count');
        if (!count) return { status: 'rejected', code: 'NO_ENTITY', message: command.entity };
        count.value += command.by;
        return { status: 'accepted' };
      },
    }],
  };

  const build = () => {
    const sim = new Simulation({ seed: 1, packages: [counter] });
    sim.spawnFromData('a', { count: { value: 0 } });
    return sim;
  };

  it('applies commands only at a tick boundary', () => {
    const sim = build();
    sim.submit({ type: 'Add', entity: 'a', by: 2 });
    expect(sim.world.get<{ value: number }>('a', 'count')?.value).toBe(0);
    sim.step();
    expect(sim.world.get<{ value: number }>('a', 'count')?.value).toBe(2);
  });

  it('rejects unknown and invalid commands without changing state', () => {
    const sim = build();
    sim.submit({ type: 'Nope', requestId: 'r1' });
    sim.submit({ type: 'Add', entity: 'a', by: 'lots', requestId: 'r2' });
    sim.submit({ type: 'Add', entity: 'ghost', by: 1, requestId: 'r3' });
    sim.step();
    expect(sim.outcome('r1')).toMatchObject({ status: 'rejected', code: 'UNKNOWN_COMMAND' });
    expect(sim.outcome('r2')).toMatchObject({ status: 'rejected', code: 'INVALID_COMMAND' });
    expect(sim.outcome('r3')).toMatchObject({ status: 'rejected', code: 'NO_ENTITY' });
    expect(sim.world.get<{ value: number }>('a', 'count')?.value).toBe(0);
  });

  it('does not repeat a command with a request ID it already handled', () => {
    const sim = build();
    sim.submit({ type: 'Add', entity: 'a', by: 1, requestId: 'same' });
    sim.step();
    sim.submit({ type: 'Add', entity: 'a', by: 1, requestId: 'same' });
    sim.step();
    expect(sim.world.get<{ value: number }>('a', 'count')?.value).toBe(1);
  });

  it('fails before play on bad package or scene data', () => {
    expect(() => new Simulation({ seed: 1, packages: [counter, counter] })).toThrow(/Duplicate package/);
    expect(() => new Simulation({ seed: 1, packages: [{ id: 'x', version: '1.0.0', dependencies: { counter: '2.0.0' } }, counter] })).toThrow(/requires counter@2/);
    expect(() => new Simulation({ seed: 1, packages: [{ id: 'x', version: '1.0.0', dependencies: { ghost: '1.0.0' } }] })).toThrow(/missing package/);
    expect(() => new Simulation({ seed: 1, packages: [{ id: 'x', version: '1.0.0', requiresPhysics: true }] })).toThrow(/physics/);
    const sim = build();
    expect(() => sim.spawnFromData('b', { mystery: {} })).toThrow(/unknown component/);
    expect(() => sim.spawnFromData('b', { count: { value: 'x' } })).toThrow(/count/);
  });

  it('keeps bounded event history and releases subscribers', () => {
    const sim = new Simulation({ seed: 1, packages: [counter], eventHistory: 2 });
    sim.spawnFromData('a', { count: { value: 0 } });
    const seen: string[] = [];
    const off = sim.subscribe((e) => seen.push(e.type));
    for (let i = 0; i < 4; i++) {
      sim.submit({ type: 'Add', entity: 'a', by: 1 });
      sim.step();
    }
    off();
    sim.submit({ type: 'Add', entity: 'a', by: 1 });
    sim.step();
    expect(seen).toHaveLength(4);
    expect(sim.eventsSince(0)).toHaveLength(2);
  });
});

describe('selectBodyTier', () => {
  const at = (distance: number, visible = true) => selectBodyTier({ controlled: false, visible, distance });

  it('uses full detail for the controlled actor and conversation participants at any distance', () => {
    expect(selectBodyTier({ controlled: true, visible: false, distance: 99 })).toBe('full');
    expect(selectBodyTier({ controlled: false, inConversation: true, visible: false, distance: 99 })).toBe('full');
  });

  it('reduces detail with distance and when off screen', () => {
    expect(at(2)).toBe('full');
    expect(at(8)).toBe('reduced');
    expect(at(30)).toBe('distant');
    expect(at(2, false)).toBe('distant');
  });
});
