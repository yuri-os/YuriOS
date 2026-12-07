import type { GamePackage, SimContext } from '@yuri3d/core';
import type { VerbHandler } from '@yuri3d/gameplay-interaction';
import { Type, type Static } from '@yuri3d/schema';

export const TIME_ENTITY = '_time';

export const TimeConfig = Type.Object({
  /** Simulation ticks per game minute. At 60 ticks a second, 45 is 0.75 seconds. */
  ticksPerMinute: Type.Integer({ minimum: 1 }),
  /** Minutes after midnight. */
  dayStart: Type.Integer({ minimum: 0, maximum: 1439 }),
  /** May pass midnight: 1560 is 2am. Reaching it ends the day whether or not the player slept. */
  dayEnd: Type.Integer({ minimum: 1, maximum: 2880 }),
}, { additionalProperties: false });
export type TimeConfig = Static<typeof TimeConfig>;

export const GameClock = Type.Object({
  day: Type.Integer({ minimum: 1 }),
  /** Ticks since this day began. */
  ticks: Type.Integer({ minimum: 0 }),
  /** Minutes after the midnight that began this day, so it can pass 1440. */
  minute: Type.Integer({ minimum: 0 }),
}, { additionalProperties: false });
export type GameClock = Static<typeof GameClock>;

export const clockOf = (world: SimContext['world']) => world.get<GameClock>(TIME_ENTITY, 'clock');

export function formatTime(minute: number): string {
  const wrapped = minute % 1440;
  return `${String(Math.floor(wrapped / 60)).padStart(2, '0')}:${String(wrapped % 60).padStart(2, '0')}`;
}

export interface TimeView {
  day: number;
  minute: number;
  label: string;
}

export function createTimePackage(config: TimeConfig): GamePackage & { verbs: Record<string, VerbHandler> } {
  const startNextDay = (ctx: SimContext, clock: GameClock, reason: 'slept' | 'collapsed') => {
    clock.day += 1;
    clock.ticks = 0;
    clock.minute = config.dayStart;
    ctx.emit('time.dayStarted', { day: clock.day, reason });
  };

  return {
    id: 'gameplay.time',
    version: '1.0.0',
    components: { clock: GameClock },
    state: () => ({ [TIME_ENTITY]: { clock: { day: 1, ticks: 0, minute: config.dayStart } satisfies GameClock } }),
    // Before decisions, so everything in a tick sees the same day.
    systems: [{
      id: 'time.clock',
      phase: 'input',
      run(ctx) {
        const clock = clockOf(ctx.world);
        if (!clock) return;
        clock.ticks += 1;
        clock.minute = config.dayStart + Math.floor(clock.ticks / config.ticksPerMinute);
        if (clock.minute >= config.dayEnd) startNextDay(ctx, clock, 'collapsed');
      },
    }],
    verbs: {
      sleep(ctx) {
        const clock = clockOf(ctx.world);
        if (!clock) return { code: 'NO_CLOCK', message: 'This world has no clock' };
        startNextDay(ctx, clock, 'slept');
      },
    },
    observe({ world }): TimeView | null {
      const clock = clockOf(world);
      return clock ? { day: clock.day, minute: clock.minute, label: formatTime(clock.minute) } : null;
    },
    describe(event) {
      if (event.type !== 'time.dayStarted') return null;
      return event.data['reason'] === 'collapsed' ? `You collapsed from exhaustion. Day ${event.data['day']}.` : `Good morning. Day ${event.data['day']}.`;
    },
  };
}
