export const PHASES = ['input', 'decision', 'locomotion', 'physics', 'interaction', 'commit', 'observe'] as const;
export type Phase = (typeof PHASES)[number];

export interface OrderedSystem {
  id: string;
  phase: Phase;
  after?: string[];
}

/** Orders systems by phase, then by `after` within a phase. Cycles and bad references throw. */
export function orderSystems<T extends OrderedSystem>(systems: T[]): T[] {
  const byId = new Map<string, T>();
  for (const system of systems) {
    if (byId.has(system.id)) throw new Error(`Duplicate system: ${system.id}`);
    byId.set(system.id, system);
  }
  for (const system of systems) {
    for (const dep of system.after ?? []) {
      const target = byId.get(dep);
      if (!target) throw new Error(`System ${system.id} runs after unknown system ${dep}`);
      if (PHASES.indexOf(target.phase) > PHASES.indexOf(system.phase)) {
        throw new Error(`System ${system.id} (${system.phase}) cannot run after later-phase ${dep} (${target.phase})`);
      }
    }
  }

  const ordered: T[] = [];
  for (const phase of PHASES) {
    const pending = systems.filter((s) => s.phase === phase);
    const done = new Set(ordered.map((s) => s.id));
    while (pending.length > 0) {
      const index = pending.findIndex((s) => (s.after ?? []).every((d) => done.has(d)));
      if (index < 0) throw new Error(`System ordering cycle in ${phase}: ${pending.map((s) => s.id).join(', ')}`);
      const [next] = pending.splice(index, 1);
      ordered.push(next!);
      done.add(next!.id);
    }
  }
  return ordered;
}
