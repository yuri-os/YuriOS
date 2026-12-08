/**
 * What the cat decides to do next (SPEC §27, §40.7). No Three.js: it weighs the hour, the weather,
 * how long it has been up and who is about, and picks an activity; the cat carries it out.
 *
 * Cats sleep most of the day and are busiest at dawn and dusk. This one wakes with a stretch, often
 * grooms, goes to see whoever has come in, watches the window when it rains, keeps warm by the fire
 * when it is cold, and now and then tears round the room for no reason at all.
 */
import type { Vec3 } from '@yuri3d/schema';
import type { XZ } from './nav.ts';
import type { CatPlace, CatWorld } from './places.ts';
import type { PoseName } from './pose.ts';

export interface CatPerson {
  id: string;
  position: Vec3;
  /** Metres per second. */
  speed: number;
  /** The one the player drives. */
  controlled: boolean;
}

export interface CatWeather {
  /** Hours after midnight. */
  hour: number;
  /** 0..1. */
  rain: number;
  snow: number;
}

export type Activity =
  | { kind: 'rest'; place: CatPlace; pose: PoseName; seconds: number; mirror: boolean }
  | { kind: 'groom'; seconds: number }
  | { kind: 'watch'; place: CatPlace; seconds: number; target: Vec3 }
  | { kind: 'wander'; to: XZ }
  | { kind: 'visit'; person: string }
  | { kind: 'stretch' }
  | { kind: 'zoomies'; points: XZ[] };

export type ActivityKind = Activity['kind'];

const LYING: ReadonlySet<PoseName> = new Set(['curl', 'side', 'loaf', 'sphinx']);

export interface BrainContext {
  world: CatWorld;
  places: readonly CatPlace[];
  people: readonly CatPerson[];
  weather: CatWeather;
  /** Where the cat is now, and the place it is at, if any. */
  at: Vec3;
  place: CatPlace | null;
  /** Seconds since the cat began, for spacing out visits. */
  now: number;
}

function weighted<T>(items: readonly T[], weight: (t: T) => number, rng: () => number): T | null {
  let total = 0;
  const ws = items.map((t) => { const w = Math.max(0, weight(t)); total += w; return w; });
  if (total <= 0) return null;
  let r = rng() * total;
  for (let i = 0; i < items.length; i++) if ((r -= ws[i]!) <= 0) return items[i]!;
  return items[items.length - 1] ?? null;
}

/** 1 at night, 0 by day, with an hour or so of dusk and dawn either side. */
export function nightness(hour: number): number {
  const h = ((hour % 24) + 24) % 24;
  if (h >= 7.5 && h <= 17.5) return 0;
  if (h >= 20 || h <= 5) return 1;
  return h < 12 ? (7.5 - h) / 2.5 : (h - 17.5) / 2.5;
}

/** 1 around dawn and dusk, when cats are busiest. */
export function twilight(hour: number): number {
  const h = ((hour % 24) + 24) % 24;
  const near = (c: number) => Math.max(0, 1 - Math.abs(h - c) / 1.8);
  return Math.max(near(6.5), near(19));
}

export class CatBrain {
  /** 0 worn out to 1 fully rested. */
  energy = 0.4;
  private awakeActs = 0;
  private last: ActivityKind | null = 'rest';
  private lastPlace: string | null = null;
  private readonly visited = new Map<string, number>();
  private wokeFromRest = false;

  private readonly rng: () => number;

  constructor(rng: () => number) {
    this.rng = rng;
  }

  /** The cat has just stopped resting in `pose`: after a sleep it nearly always stretches. */
  woke(pose: PoseName): void {
    this.wokeFromRest = this.rng() < (pose === 'curl' || pose === 'side' ? 0.8 : LYING.has(pose) ? 0.25 : 0);
  }

  /** Someone the cat has not seen for a while has come close: worth a visit soon. */
  noticeArrival(id: string): void {
    this.visited.delete(id);
  }

  /** Visible for the cat to decide whether to interrupt a rest to go and see someone. */
  wantsToVisit(person: CatPerson, now: number): boolean {
    const seen = this.visited.get(person.id);
    return (seen === undefined || now - seen > 240) && this.energy > 0.25;
  }

  next(ctx: BrainContext): Activity {
    const { world, weather, rng } = { ...ctx, rng: this.rng };
    const night = nightness(weather.hour);
    const dusk = twilight(weather.hour);
    const cold = Math.min(1, night * 0.55 + weather.rain * 0.3 + weather.snow * 0.7);

    if (this.wokeFromRest) {
      this.wokeFromRest = false;
      return this.commit({ kind: 'stretch' }, null);
    }

    const inUnit = ctx.people.filter((p) => {
      const [x, , z] = p.position;
      return x >= world.bounds.minX && x <= world.bounds.maxX && z >= world.bounds.minZ && z <= world.bounds.maxZ
        && Math.abs(p.position[1] - world.floorY) < 1.5;
    });
    const visitable = inUnit.filter((p) => this.wantsToVisit(p, ctx.now));
    const windowPlaces = ctx.places.filter((p) => p.tags.includes('window'));

    const options: { kind: ActivityKind; w: number }[] = [
      { kind: 'rest', w: 0.25 + this.awakeActs * 0.85 + (1 - this.energy) * 2.2 + night * 1.6 + (weather.hour > 11 && weather.hour < 15 ? 0.7 : 0) },
      { kind: 'groom', w: this.last === 'groom' ? 0 : this.last === 'stretch' ? 2.2 : 1.2 },
      { kind: 'watch', w: windowPlaces.length ? (1 + weather.rain * 3.5 + dusk * 1.5) * (this.last === 'watch' ? 0.15 : 1) : 0 },
      { kind: 'wander', w: (1.3 + dusk * 1.5) * (this.last === 'wander' ? 0.5 : 1) },
      { kind: 'visit', w: visitable.length ? 1.8 + (visitable.some((p) => p.controlled) ? 1 : 0) : 0 },
      { kind: 'zoomies', w: this.energy > 0.55 && this.last !== 'zoomies' ? 0.12 + dusk * 0.6 + (weather.hour >= 21 || weather.hour < 2 ? 0.3 : 0) : 0 },
    ];
    const pick = weighted(options, (o) => o.w, rng)?.kind ?? 'rest';

    if (pick === 'visit') {
      const person = visitable.find((p) => p.controlled && rng() < 0.6) ?? visitable[Math.floor(rng() * visitable.length)]!;
      this.visited.set(person.id, ctx.now);
      return this.commit({ kind: 'visit', person: person.id }, null);
    }
    if (pick === 'groom') return this.commit({ kind: 'groom', seconds: 7 + rng() * 9 }, null);
    if (pick === 'watch') {
      const place = weighted(windowPlaces, (p) => p.weight * (p.id === this.lastPlace ? 0.3 : 1), rng);
      const win = place ? nearestWindow(world, place) : null;
      if (place && win) return this.commit({ kind: 'watch', place, seconds: 14 + rng() * 22 + weather.rain * 20, target: win }, place.id);
    }
    if (pick === 'wander') {
      const here: XZ = [ctx.at[0], ctx.at[2]];
      for (let t = 0; t < 8; t++) {
        const to = world.nav.randomOpen(rng);
        if (!to) break;
        const d = Math.hypot(to[0] - here[0], to[1] - here[1]);
        if (d > 0.9 && d < 4.5) return this.commit({ kind: 'wander', to }, null);
      }
    }
    if (pick === 'zoomies') {
      const points: XZ[] = [];
      for (let t = 0; t < 12 && points.length < 3; t++) {
        const p = world.nav.randomOpen(rng);
        const prev = points[points.length - 1] ?? [ctx.at[0], ctx.at[2]];
        if (p && Math.hypot(p[0] - prev[0], p[1] - prev[1]) > 1.5) points.push(p);
      }
      if (points.length >= 2) return this.commit({ kind: 'zoomies', points }, null);
    }
    return this.rest(ctx, night, cold);
  }

  private rest(ctx: BrainContext, night: number, cold: number): Activity {
    const rng = this.rng;
    const idle = ctx.people.filter((p) => p.speed < 0.15);
    const place = weighted(ctx.places, (p) => {
      let w = p.weight;
      if (p.tags.includes('warm')) w *= 1 + cold * 2.2;
      if (p.tags.includes('window')) w *= 1 + ctx.weather.rain * 1.5;
      if (p.tags.includes('bed')) w *= 1 + night * 1.2;
      if (p.tags.includes('soft')) w *= 1.25;
      if (p.tags.includes('outdoor')) w *= ctx.weather.rain > 0.25 || ctx.weather.snow > 0.2 ? 0.02 : 0.7 * (1 - night * 0.7);
      if (idle.some((h) => Math.hypot(h.position[0] - p.pos[0], h.position[2] - p.pos[2]) < 1.7)) w *= 2.2;
      if (p.id === this.lastPlace) w *= 0.15;
      return w;
    }, rng) ?? ctx.places[0];
    if (!place) return this.commit({ kind: 'groom', seconds: 8 }, null);
    const pose = weighted(place.poses, (name) => {
      if (name === 'curl') return 2.6 + night * 2 + cold * 2;
      if (name === 'side') return place.tags.includes('warm') ? 3.2 : 1.1 * (1 - cold);
      if (name === 'loaf') return 2;
      if (name === 'sphinx') return 1.1;
      return 0.6;
    }, rng) ?? 'loaf';
    const span: Record<string, [number, number]> = { curl: [55, 160], side: [45, 130], loaf: [25, 70], sphinx: [18, 45], sit: [12, 30] };
    const [lo, hi] = span[pose] ?? [20, 40];
    const seconds = (lo + rng() * (hi - lo)) * (pose === 'curl' || pose === 'side' ? 1 + night * 0.6 : 1);
    return this.commit({ kind: 'rest', place, pose, seconds, mirror: rng() < 0.5 }, place.id);
  }

  private commit(a: Activity, place: string | null): Activity {
    if (a.kind === 'rest') {
      this.energy = Math.min(1, this.energy + a.seconds / 140);
      this.awakeActs = 0;
    } else {
      this.energy = Math.max(0, this.energy - (a.kind === 'zoomies' ? 0.25 : 0.1));
      this.awakeActs++;
    }
    this.last = a.kind;
    if (place) this.lastPlace = place;
    return a;
  }
}

/** The window nearest a place, as a point to stare at. */
export function nearestWindow(world: CatWorld, place: CatPlace): Vec3 | null {
  let best: Vec3 | null = null;
  let bestD = Infinity;
  for (const w of world.windows) {
    const d = Math.hypot(w.center[0] - place.pos[0], w.center[2] - place.pos[2]);
    if (d < bestD) {
      bestD = d;
      best = [w.center[0] + w.outward[0] * 3, w.center[1] - 0.3, w.center[2] + w.outward[1] * 3];
    }
  }
  return best;
}
