import { SeededRng, type GamePackage, type SimContext } from '@yuri3d/core';
import { clockOf } from '@yuri3d/gameplay-time';
import { Type, WeatherKind, type EnvironmentState, type SceneEnvironment, type Static } from '@yuri3d/schema';

/**
 * Time of day and weather, as simulation state, so every view and every replay sees the same sky
 * and a character can know it is raining. When a scene also runs the game clock, the hour follows
 * it. The weather draws from its own seeded generator, so turning it on changes no other dice.
 */

export const ENVIRONMENT_ENTITY = '_environment';
const TICKS_PER_SECOND = 60;
/** How long the weather takes to turn, in ticks. */
const TURN_TICKS = 25 * TICKS_PER_SECOND;

export const EnvironmentComponent = Type.Object({
  time: Type.Number({ minimum: 0, maximum: 24 }),
  day: Type.Integer({ minimum: 1 }),
  dayOfYear: Type.Integer({ minimum: 1, maximum: 366 }),
  latitude: Type.Number({ minimum: -90, maximum: 90 }),
  weather: WeatherKind,
  previous: WeatherKind,
  intensity: Type.Number({ minimum: 0, maximum: 1 }),
  wind: Type.Tuple([Type.Number(), Type.Number()]),
  wetness: Type.Number({ minimum: 0, maximum: 1 }),
  snow: Type.Number({ minimum: 0, maximum: 1 }),
  /** Game minutes per real second. */
  timeScale: Type.Number({ minimum: 0, maximum: 3600 }),
  cycle: Type.Boolean(),
  /** The tick the weather may next change by itself. */
  nextChange: Type.Integer({ minimum: 0 }),
  rng: Type.Integer({ minimum: 0 }),
  /** Where the wind is heading, in radians, which drifts. */
  windAngle: Type.Number(),
}, { additionalProperties: false });
export type EnvironmentComponent = Static<typeof EnvironmentComponent>;

export const environmentOf = (world: SimContext['world']) => world.get<EnvironmentComponent>(ENVIRONMENT_ENTITY, 'environment');

/** Where each weather tends to go next, and how likely. Snow only follows cold weather. */
const NEXT: Record<WeatherKind, [WeatherKind, number][]> = {
  clear: [['clear', 0.45], ['cloudy', 0.4], ['fog', 0.15]],
  cloudy: [['clear', 0.35], ['cloudy', 0.2], ['overcast', 0.3], ['rain', 0.15]],
  overcast: [['cloudy', 0.3], ['rain', 0.4], ['fog', 0.15], ['snow', 0.15]],
  fog: [['clear', 0.4], ['cloudy', 0.4], ['overcast', 0.2]],
  rain: [['overcast', 0.4], ['rain', 0.2], ['storm', 0.2], ['cloudy', 0.2]],
  storm: [['rain', 0.7], ['overcast', 0.3]],
  snow: [['snow', 0.3], ['overcast', 0.5], ['cloudy', 0.2]],
};

const WIND: Record<WeatherKind, number> = { clear: 1.5, cloudy: 3, overcast: 4, fog: 0.5, rain: 5, storm: 13, snow: 3 };

/** The state a view needs, without the generator's bookkeeping. */
export function publicEnvironment(state: EnvironmentComponent): EnvironmentState {
  return {
    time: state.time,
    day: state.day,
    dayOfYear: state.dayOfYear,
    latitude: state.latitude,
    weather: state.weather,
    previous: state.previous,
    intensity: state.intensity,
    wind: state.wind,
    wetness: state.wetness,
    snow: state.snow,
  };
}

export function initialEnvironment(settings: SceneEnvironment, latitude: number, seed: number): EnvironmentComponent {
  const weather = settings.weather ?? 'clear';
  const rng = new SeededRng(seed ^ 0x5eed);
  const windAngle = rng.next() * Math.PI * 2;
  const speed = WIND[weather];
  return {
    time: settings.time ?? 10,
    day: 1,
    dayOfYear: settings.dayOfYear ?? 172,
    latitude: settings.latitude ?? latitude,
    weather,
    previous: weather,
    intensity: 1,
    wind: [Math.cos(windAngle) * speed, Math.sin(windAngle) * speed],
    wetness: weather === 'rain' || weather === 'storm' ? 1 : 0,
    snow: weather === 'snow' ? 0.6 : 0,
    timeScale: settings.timeScale ?? 0,
    cycle: settings.cycle ?? false,
    nextChange: Math.round((4 + rng.next() * 6) * 60 * TICKS_PER_SECOND),
    rng: rng.state,
    windAngle,
  };
}

function changeWeather(state: EnvironmentComponent, to: WeatherKind, immediate: boolean): void {
  if (to === state.weather && state.intensity >= 1) return;
  state.previous = immediate ? to : state.weather;
  state.weather = to;
  state.intensity = immediate ? 1 : 0;
}

export function createEnvironmentPackage(settings: SceneEnvironment, latitude: number, seed: number): GamePackage {
  return {
    id: 'gameplay.environment',
    version: '1.0.0',
    components: { environment: EnvironmentComponent },
    state: () => ({ [ENVIRONMENT_ENTITY]: { environment: initialEnvironment(settings, latitude, seed) } }),
    systems: [{
      id: 'environment.advance',
      phase: 'input',
      run(ctx) {
        const state = environmentOf(ctx.world);
        if (!state) return;
        const clock = clockOf(ctx.world);
        if (clock) {
          // The game clock owns the hour where there is one, so sleeping brings the morning.
          state.time = (clock.minute % 1440) / 60;
          state.day = clock.day;
        } else if (state.timeScale > 0) {
          state.time += (ctx.dt * state.timeScale) / 60;
          while (state.time >= 24) {
            state.time -= 24;
            state.day += 1;
            state.dayOfYear = (state.dayOfYear % 365) + 1;
          }
        }
        const rng = new SeededRng(state.rng);
        if (state.cycle && ctx.tick >= state.nextChange) {
          const options = NEXT[state.weather].filter(([kind]) => kind !== 'snow' || coldSeason(state));
          const total = options.reduce((sum, [, weight]) => sum + weight, 0);
          let roll = rng.next() * total;
          let next = state.weather;
          for (const [kind, weight] of options) {
            roll -= weight;
            if (roll <= 0) {
              next = kind;
              break;
            }
          }
          changeWeather(state, next, false);
          state.nextChange = ctx.tick + Math.round((3 + rng.next() * 7) * 60 * TICKS_PER_SECOND);
          ctx.emit('environment.weather', { weather: next });
        }
        if (state.intensity < 1) {
          state.intensity = Math.min(1, state.intensity + 1 / TURN_TICKS);
          if (state.intensity >= 1) state.previous = state.weather;
        }
        // Wind leans toward what the weather brings and wanders a little.
        state.windAngle += (rng.next() - 0.5) * 0.002;
        const speed = WIND[state.previous] + (WIND[state.weather] - WIND[state.previous]) * state.intensity;
        const gust = 1 + 0.15 * Math.sin(ctx.tick * 0.013) * Math.sin(ctx.tick * 0.0071);
        state.wind = [Math.round(Math.cos(state.windAngle) * speed * gust * 1000) / 1000, Math.round(Math.sin(state.windAngle) * speed * gust * 1000) / 1000];
        state.rng = rng.state;
        const raining = (state.weather === 'rain' || state.weather === 'storm') ? state.intensity : (state.previous === 'rain' || state.previous === 'storm') ? 1 - state.intensity : 0;
        const snowing = state.weather === 'snow' ? state.intensity : state.previous === 'snow' ? 1 - state.intensity : 0;
        // Wet in about half a minute of rain; dry in a few minutes after.
        state.wetness = clamp(state.wetness + (raining > 0.2 ? raining / (30 * TICKS_PER_SECOND) : -1 / (240 * TICKS_PER_SECOND)));
        state.snow = clamp(state.snow + (snowing > 0.2 ? snowing / (120 * TICKS_PER_SECOND) : -1 / (600 * TICKS_PER_SECOND)));
      },
    }],
    commands: [
      {
        type: 'SetWeather',
        schema: Type.Object({ type: Type.Literal('SetWeather'), weather: WeatherKind, immediate: Type.Optional(Type.Boolean()), cycle: Type.Optional(Type.Boolean()) }),
        handle(command: { weather: WeatherKind; immediate?: boolean; cycle?: boolean }, ctx) {
          const state = environmentOf(ctx.world);
          if (!state) return { status: 'rejected', code: 'NO_ENVIRONMENT', message: 'This scene has no environment' };
          changeWeather(state, command.weather, command.immediate ?? false);
          if (command.immediate && command.weather !== 'rain' && command.weather !== 'storm') state.wetness = Math.min(state.wetness, 0.3);
          if (command.immediate && (command.weather === 'rain' || command.weather === 'storm')) state.wetness = 1;
          if (command.cycle !== undefined) state.cycle = command.cycle;
          ctx.emit('environment.weather', { weather: command.weather });
          return { status: 'accepted' };
        },
      },
      {
        type: 'SetTime',
        schema: Type.Object({ type: Type.Literal('SetTime'), time: Type.Number({ minimum: 0, maximum: 24 }), timeScale: Type.Optional(Type.Number({ minimum: 0, maximum: 3600 })) }),
        handle(command: { time: number; timeScale?: number }, ctx) {
          const state = environmentOf(ctx.world);
          if (!state) return { status: 'rejected', code: 'NO_ENVIRONMENT', message: 'This scene has no environment' };
          if (clockOf(ctx.world)) return { status: 'rejected', code: 'CLOCK_OWNS_TIME', message: 'This scene keeps time with its game clock' };
          state.time = command.time % 24;
          if (command.timeScale !== undefined) state.timeScale = command.timeScale;
          return { status: 'accepted' };
        },
      },
    ],
    observe({ world }) {
      const state = environmentOf(world);
      return state ? publicEnvironment(state) : null;
    },
  };
}

function coldSeason(state: EnvironmentComponent): boolean {
  const north = state.latitude >= 0;
  const d = state.dayOfYear;
  const winter = north ? d < 75 || d > 320 : d > 150 && d < 260;
  return winter || Math.abs(state.latitude) > 60;
}

const clamp = (v: number) => Math.max(0, Math.min(1, v));

export { sunDirection } from '@yuri3d/world';
