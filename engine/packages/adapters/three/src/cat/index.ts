/**
 * The resident cat (SPEC §6.1, §27, §40.7): a procedural body that lives in a unit of the scene.
 *
 * It came in off the service ducts in the sanctuary and stayed; it lives in the cottage now. Nothing
 * here is a mesh file: the coat is sculpted and skinned at load, a few milliseconds a frame, and the
 * cat reads the room it is in — floor, walls, rugs, the stove, the windows and the tops of the
 * furniture — to decide where to sleep, what to watch and whom to go and see.
 *
 * `body.ts` is the coat and skeleton, `motion.ts` the animator and gait, `mover.ts` walking and
 * jumping, `places.ts` and `nav.ts` the room, and `brain.ts` the choices. This file runs them.
 */
import type { Vec3 } from '@yuri3d/schema';
import * as THREE from 'three';
import { CatBody } from './body.ts';
import { CatBrain, nightness, type Activity, type CatPerson, type CatWeather } from './brain.ts';
import { CatAnimator } from './motion.ts';
import { CatMover, type MoveStep } from './mover.ts';
import type { XZ } from './nav.ts';
import { surveyFurnitureSteps, type CatPlace, type CatWorld, type Furniture, type SurfaceProbe, type Survey } from './places.ts';
import type { PoseName } from './pose.ts';
import { buildCatSurfaceSteps, type CatSurface } from './skin.ts';

export { catWorldFromScene, surveyFurniture, type CatPlace, type CatWorld, type SurfaceProbe } from './places.ts';
export type { Activity, CatPerson, CatWeather } from './brain.ts';
export type { PoseName } from './pose.ts';

const LYING: ReadonlySet<PoseName> = new Set(['curl', 'side']);
const LOW: ReadonlySet<PoseName> = new Set(['loaf', 'sphinx']);
const SITTING: ReadonlySet<PoseName> = new Set(['sit', 'groom', 'groomFlank']);
const WALK_SPEED = 0.42;
/** Milliseconds a frame of rays at the drawn furniture, looking for places to lie. */
const SURVEY_BUDGET_MS = 1.5;
const TROT_SPEED = 1.05;

// One body serves every cat on the page: it is the same each time, and costs a few hundred
// milliseconds to make.
let sharedSurface: CatSurface | null = null;
let sharedJob: Generator<void, CatSurface> | null = null;

function pumpSurface(budgetMs: number): CatSurface | null {
  if (sharedSurface) return sharedSurface;
  sharedJob ??= buildCatSurfaceSteps();
  const end = performance.now() + budgetMs;
  do {
    const next = sharedJob.next();
    if (next.done) {
      sharedSurface = next.value;
      sharedJob = null;
      return sharedSurface;
    }
  } while (performance.now() < end);
  return null;
}

type Look = () => Vec3 | THREE.Vector3 | null;

type Cmd =
  | { kind: 'move'; step: MoveStep; started?: boolean }
  | { kind: 'pose'; name: PoseName; rate: number; hold: number; mirror?: boolean; settle?: boolean; lick?: boolean; look?: Look; slowBlink?: number; started?: boolean }
  | { kind: 'do'; run: () => void };

export interface ProceduralCatOptions {
  /** The room, from `catWorldFromScene`. */
  world: CatWorld;
  /** Looks at the camera now and then. */
  camera?: THREE.Object3D | null;
  /** No shadows and a plainer coat, for small screens. */
  lowQuality?: boolean;
  /** Deterministic randomness, for tests. */
  rng?: () => number;
  /** Milliseconds a frame to spend making the body; Infinity makes it in the constructor. */
  buildBudgetMs?: number;
  /** Finds furniture tops. Without one the cat keeps to the floor until `setProbe`. */
  probe?: SurfaceProbe | null;
}

export class ProceduralCat {
  readonly root = new THREE.Group();
  private body: CatBody | null = null;
  private animator: CatAnimator | null = null;
  private mover: CatMover | null = null;
  private readonly brain: CatBrain;
  private readonly world: CatWorld;
  private readonly places: CatPlace[];
  private readonly survey: { item: Furniture; tries: number }[];
  private surveyIn = 0;
  private surveying: { entry: { item: Furniture; tries: number }; job: Generator<void, Survey> } | null = null;
  private probe: SurfaceProbe | null;
  private people: CatPerson[] = [];
  private readonly lastSeen = new Map<string, number>();
  private readonly lastDistance = new Map<string, number>();
  private weather: CatWeather = { hour: 14, rain: 0, snow: 0 };
  private queue: Cmd[] = [];
  private activity: Activity | null = null;
  private place: CatPlace | null;
  private hold = 0;
  private clock = 0;
  private camera: THREE.Object3D | null;
  private lowQuality: boolean;
  private readonly rng: () => number;
  private readonly budgetMs: number;
  private lookTarget = new THREE.Vector3();
  private glanceIn = 4;
  private glance: 'camera' | 'none' = 'none';
  private slowBlinkIn = 12;
  private avoidCooldown = 0;
  private arousal = 0.1;

  constructor(options: ProceduralCatOptions) {
    this.world = options.world;
    this.rng = options.rng ?? Math.random;
    this.brain = new CatBrain(this.rng);
    this.camera = options.camera ?? null;
    this.lowQuality = options.lowQuality ?? false;
    this.probe = options.probe ?? null;
    this.budgetMs = options.buildBudgetMs ?? 4;
    this.places = [...this.world.places];
    this.survey = this.world.furniture.map((item) => ({ item, tries: 0 }));
    this.root.name = 'apartment-cat';

    // It starts asleep somewhere warm or soft.
    const start = [...this.places].sort((a, b) => score(b) - score(a))[0] ?? null;
    this.place = start;
    const at = start?.pos ?? [this.world.center[0], this.world.floorY, this.world.center[1]];
    this.root.position.set(at[0], at[1], at[2]);
    this.root.rotation.y = start?.heading ?? 0;
    if (this.budgetMs === Infinity) this.mount(pumpSurface(Infinity)!);
  }

  get ready(): boolean {
    return this.body !== null;
  }

  get currentActivity(): Activity['kind'] | null {
    return this.activity?.kind ?? null;
  }

  get currentPlace(): CatPlace | null {
    return this.place;
  }

  get currentPose(): PoseName | null {
    return this.animator?.pose ?? null;
  }

  /** Every place the cat knows of so far, the surveyed furniture included. */
  get knownPlaces(): readonly CatPlace[] {
    return this.places;
  }

  setRain(intensity: number): void {
    this.weather.rain = Math.max(0, Math.min(1, intensity));
  }

  setWeather(weather: Partial<CatWeather>): void {
    Object.assign(this.weather, weather);
  }

  setCamera(camera: THREE.Object3D | null): void {
    this.camera = camera;
  }

  /** Who is in the world this frame. */
  setPeople(people: readonly CatPerson[]): void {
    for (const p of people) {
      const seen = this.lastSeen.get(p.id);
      const near = this.inUnit(p.position);
      if (near && (seen === undefined || this.clock - seen > 30)) this.brain.noticeArrival(p.id);
      if (near) this.lastSeen.set(p.id, this.clock);
    }
    this.people = people.slice();
  }

  /** Lets the cat look at the drawn furniture for places to lie, once the models have loaded. */
  setProbe(probe: SurfaceProbe | null): void {
    this.probe = probe;
    if (this.surveying) this.survey.unshift(this.surveying.entry);
    this.surveying = null;
    for (const s of this.survey) s.tries = 0;
  }

  setLowQuality(low: boolean): void {
    if (this.lowQuality === low) return;
    this.lowQuality = low;
    this.body?.setShadows(!low);
  }

  /** Sends the cat to a place now (for tests and tools). */
  goTo(place: CatPlace, pose: PoseName = 'loaf', seconds = 30): void {
    this.interrupt();
    this.activity = { kind: 'rest', place, pose, seconds, mirror: false };
    this.compile(this.activity);
  }

  update(dt: number): void {
    const step = Math.min(0.1, Math.max(0, dt));
    this.clock += step;
    if (!this.body) {
      const surface = pumpSurface(this.budgetMs);
      if (!surface) return;
      this.mount(surface);
    }
    this.surveyStep(step);
    this.think(step);
    const mover = this.mover!;
    mover.update(step);
    const dark = nightness(this.weather.hour) * 0.75;
    this.animator!.update(step, {
      speed: mover.speed, turn: mover.turn, ground: mover.ground, lookAt: this.attention(step), dark, arousal: this.arousal,
    });
  }

  dispose(): void {
    this.root.removeFromParent();
    this.body?.dispose();
    this.body = null;
  }

  private mount(surface: CatSurface): void {
    const body = new CatBody(surface, this.lowQuality);
    this.root.add(body.group);
    this.body = body;
    this.root.updateWorldMatrix(true, true);
    this.animator = new CatAnimator(body, this.root, this.rng);
    this.mover = new CatMover(this.root, this.animator, this.root.position.y);
    const lying = this.place?.poses.includes('curl') ? 'curl' : this.place?.poses[0] ?? 'loaf';
    const mirror = this.rng() < 0.5;
    this.animator.snapPose(lying, mirror);
    if (this.place) {
      this.activity = { kind: 'rest', place: this.place, pose: lying, seconds: 8 + this.rng() * 25, mirror };
      this.queue = [{ kind: 'pose', name: lying, rate: 3, hold: this.activity.seconds, mirror }];
    }
  }

  private inUnit(p: Vec3): boolean {
    const b = this.world.bounds;
    return p[0] >= b.minX && p[0] <= b.maxX && p[2] >= b.minZ && p[2] <= b.maxZ && Math.abs(p[1] - this.world.floorY) < 1.5;
  }

  private get raised(): boolean {
    return (this.mover?.ground ?? this.world.floorY) > this.world.floorY + 0.05;
  }

  /**
   * Looks at one piece of furniture at a time, a few rays a frame: a ray tests every triangle of the
   * model under it, and the furniture is loading while somebody is arriving.
   */
  private surveyStep(dt: number): void {
    if (!this.probe) return;
    if (!this.surveying) {
      this.surveyIn -= dt;
      if (this.surveyIn > 0 || !this.survey.length) return;
      const entry = this.survey.shift()!;
      this.surveying = { entry, job: surveyFurnitureSteps(this.world, entry.item, this.probe) };
    }
    const end = performance.now() + SURVEY_BUDGET_MS;
    const { entry, job } = this.surveying;
    for (;;) {
      const next = job.next();
      if (next.done) {
        this.surveying = null;
        this.surveyIn = 0.1;
        for (const p of next.value.places) this.places.push(p);
        if (!next.value.seen && ++entry.tries < 4) {
          // Nothing there: the model has probably not loaded yet, so look again later.
          this.survey.push(entry);
          this.surveyIn = 1;
        }
        return;
      }
      if (performance.now() >= end) return;
    }
  }

  // ---- Deciding and doing -------------------------------------------------------------------

  private think(dt: number): void {
    this.avoidCooldown -= dt;
    this.checkInterrupts();
    for (let guard = 0; guard < 8; guard++) {
      let cmd = this.queue[0];
      if (!cmd) {
        this.plan();
        cmd = this.queue[0];
        if (!cmd) return;
      }
      if (cmd.kind === 'do') {
        this.queue.shift();
        cmd.run();
        continue;
      }
      if (cmd.kind === 'move') {
        if (!cmd.started) {
          cmd.started = true;
          this.mover!.start(cmd.step);
        }
        if (!this.mover!.busy) {
          this.queue.shift();
          continue;
        }
        return;
      }
      if (!cmd.started) {
        cmd.started = true;
        this.animator!.setPose(cmd.name, cmd.rate, cmd.mirror ?? false);
        this.animator!.lick(cmd.lick ?? false);
        this.hold = cmd.hold;
        if (cmd.slowBlink !== undefined) this.slowBlinkIn = cmd.slowBlink;
      }
      this.hold -= dt;
      const settled = !cmd.settle || this.animator!.remaining() < 0.09 || this.hold < -2.5;
      if (this.hold <= 0 && settled) {
        this.animator!.lick(false);
        this.queue.shift();
        continue;
      }
      return;
    }
  }

  private plan(): void {
    if (this.activity?.kind === 'rest') this.brain.woke(this.activity.pose);
    const p = this.root.position;
    this.activity = this.brain.next({
      world: this.world, places: this.places, people: this.people, weather: this.weather,
      at: [p.x, p.y, p.z], place: this.place, now: this.clock,
    });
    this.compile(this.activity);
    if (!this.queue.length) this.queue.push({ kind: 'pose', name: 'sit', rate: 3, hold: 3 });
  }

  private interrupt(): void {
    this.mover?.stop();
    this.queue = [];
  }

  /** Someone walking right at the cat moves it on; someone arriving may get it up to say hello. */
  private checkInterrupts(): void {
    if (!this.mover || this.mover.airborne || !this.animator) return;
    const here = this.root.position;
    for (const person of this.people) {
      const d = Math.hypot(person.position[0] - here.x, person.position[2] - here.z);
      const prev = this.lastDistance.get(person.id) ?? d;
      this.lastDistance.set(person.id, d);
      if (Math.abs(person.position[1] - here.y) > 0.7) continue;
      const closing = d < prev - 0.002;
      if (!this.raised && this.avoidCooldown <= 0 && person.speed > 0.25 && closing && d < 0.6) {
        this.avoidCooldown = 4;
        this.avoid(person);
        return;
      }
    }
    // A rest can be cut short by someone new coming in, if the cat is in the mood.
    const a = this.activity;
    if (a?.kind === 'rest' && this.hold > 6 && this.queue.length === 1) {
      const arrival = this.people.find((p) => this.inUnit(p.position) && this.brain.wantsToVisit(p, this.clock)
        && Math.hypot(p.position[0] - here.x, p.position[2] - here.z) < 4 && p.speed > 0.2);
      if (arrival && this.rng() < 0.002 * (LYING.has(a.pose) ? 0.5 : 1.5)) this.hold = 0.5;
    }
  }

  private avoid(person: CatPerson): void {
    this.interrupt();
    this.activity = { kind: 'wander', to: [this.root.position.x, this.root.position.z] };
    this.arousal = 0.8;
    const here: XZ = [this.root.position.x, this.root.position.z];
    let away: XZ = [here[0] - person.position[0], here[1] - person.position[2]];
    const len = Math.hypot(away[0], away[1]) || 1;
    away = [here[0] + (away[0] / len) * 0.9, here[1] + (away[1] / len) * 0.9];
    this.getUp(9);
    this.walkTo(away, 0.85);
    this.queue.push({ kind: 'pose', name: 'alert', rate: 6, hold: 1.6, look: () => headOf(person) });
    this.queue.push({ kind: 'do', run: () => { this.arousal = 0.1; } });
  }

  private compile(a: Activity): void {
    const rng = this.rng;
    switch (a.kind) {
      case 'rest': {
        this.travelTo(a.place);
        const pose = a.pose;
        if (LYING.has(pose) || LOW.has(pose)) {
          // Round once before lying down.
          const h = a.place.heading;
          if (rng() < 0.7) {
            this.queue.push({ kind: 'move', step: { kind: 'turn', heading: h + Math.PI * (rng() < 0.5 ? 0.95 : -0.95) } });
            this.queue.push({ kind: 'move', step: { kind: 'turn', heading: h } });
          }
          this.queue.push({ kind: 'pose', name: 'loaf', rate: 3, hold: 0.6, settle: true, mirror: a.mirror });
        } else if (pose === 'sit') {
          this.queue.push({ kind: 'pose', name: 'sit', rate: 3.2, hold: 0.3, settle: true });
        }
        this.queue.push({ kind: 'pose', name: pose, rate: LYING.has(pose) ? 1.8 : 3, hold: a.seconds, mirror: a.mirror, slowBlink: 8 + rng() * 10 });
        break;
      }
      case 'stretch': {
        this.getUp(3);
        this.queue.push({ kind: 'pose', name: 'stretch', rate: 3.2, hold: 1.4 });
        this.queue.push({ kind: 'pose', name: 'stretchBack', rate: 3.5, hold: 1.0 });
        this.queue.push({ kind: 'pose', name: 'stand', rate: 4, hold: 0.4 });
        break;
      }
      case 'groom': {
        const pose = this.animator!.pose;
        if (LYING.has(pose)) this.queue.push({ kind: 'pose', name: 'loaf', rate: 3, hold: 0.3, settle: true });
        this.queue.push({ kind: 'pose', name: 'sit', rate: 3, hold: 0.4, settle: true });
        let left = a.seconds;
        while (left > 0) {
          const flank = rng() < 0.45;
          const t = 2.2 + rng() * 2.5;
          this.queue.push({ kind: 'pose', name: flank ? 'groomFlank' : 'groom', rate: 4, hold: t, lick: true, mirror: rng() < 0.5 });
          this.queue.push({ kind: 'pose', name: 'sit', rate: 4, hold: 0.4 + rng() * 0.8 });
          left -= t + 0.8;
        }
        break;
      }
      case 'watch': {
        this.travelTo(a.place);
        const pose: PoseName = a.place.poses.includes('sit') && rng() < 0.6 ? 'sit' : 'loaf';
        if (pose === 'loaf') this.queue.push({ kind: 'pose', name: 'loaf', rate: 3, hold: 0.3, settle: true });
        const target = a.target;
        this.queue.push({ kind: 'pose', name: pose, rate: 3, hold: a.seconds, look: () => target });
        break;
      }
      case 'wander': {
        this.getUp(4);
        this.descend();
        this.walkTo(a.to, WALK_SPEED * (0.85 + rng() * 0.3));
        this.queue.push({ kind: 'pose', name: 'sniff', rate: 4, hold: 1.2 + rng() * 1.6 });
        this.queue.push({ kind: 'pose', name: 'alert', rate: 4, hold: 1 + rng() * 1.5 });
        break;
      }
      case 'zoomies': {
        this.getUp(8);
        this.descend();
        this.arousal = 1;
        for (const p of a.points) this.walkTo(p, TROT_SPEED);
        this.queue.push({ kind: 'pose', name: 'alert', rate: 6, hold: 1.5 });
        this.queue.push({ kind: 'do', run: () => { this.arousal = 0.1; } });
        break;
      }
      case 'visit': {
        this.getUp(4);
        this.descend();
        this.approach(a.person, 2);
        break;
      }
    }
  }

  /** Walks up to someone, rubs past their legs, then sits and looks up at them. */
  private approach(id: string, retries: number): void {
    const person = () => this.people.find((p) => p.id === id) ?? null;
    this.queue.push({
      kind: 'do', run: () => {
        const p = person();
        if (!p || !this.inUnit(p.position)) return;
        const here = this.root.position;
        const dx = here.x - p.position[0];
        const dz = here.z - p.position[2];
        const d = Math.hypot(dx, dz) || 1;
        const goal: XZ = [p.position[0] + (dx / d) * 0.42, p.position[2] + (dz / d) * 0.42];
        const tail: Cmd[] = [];
        const path = this.world.nav.findPath([here.x, here.z], goal);
        if (path) tail.push({ kind: 'move', step: { kind: 'walk', path, speed: WALK_SPEED * 1.1 } });
        tail.push({
          kind: 'do', run: () => {
            const q = person();
            if (!q) return;
            const moved = Math.hypot(q.position[0] - p.position[0], q.position[2] - p.position[2]);
            if (moved > 0.7 && retries > 0) {
              this.approach(id, retries - 1);
              return;
            }
            this.rubPast(q);
          },
        });
        this.queue.unshift(...tail);
      },
    });
  }

  private rubPast(person: CatPerson): void {
    const c: XZ = [person.position[0], person.position[2]];
    const here = this.root.position;
    const a0 = Math.atan2(here.x - c[0], here.z - c[1]);
    const dir = this.rng() < 0.5 ? 1 : -1;
    const arc: XZ[] = [];
    for (let i = 1; i <= 6; i++) {
      const a = a0 + dir * (i / 6) * Math.PI * 1.15;
      const pt = this.world.nav.nearestOpen(c[0] + Math.sin(a) * 0.27, c[1] + Math.cos(a) * 0.27, 0.15);
      if (pt) arc.push(pt);
    }
    const cmds: Cmd[] = [];
    if (arc.length >= 3) cmds.push({ kind: 'move', step: { kind: 'walk', path: [[here.x, here.z], ...arc], speed: 0.3 } });
    cmds.push({
      kind: 'do', run: () => {
        const h = Math.atan2(c[0] - this.root.position.x, c[1] - this.root.position.z);
        this.queue.unshift(
          { kind: 'move', step: { kind: 'turn', heading: h } },
          { kind: 'pose', name: 'sit', rate: 3.5, hold: 4 + this.rng() * 6, look: () => headOf(this.people.find((p) => p.id === person.id) ?? person), slowBlink: 1.2 },
        );
      },
    });
    this.queue.unshift(...cmds);
  }

  /** Stands up from whatever it was doing, by way of the poses in between. */
  private getUp(rate: number): void {
    const pose = this.animator!.pose;
    if (LYING.has(pose)) {
      this.queue.push({ kind: 'pose', name: 'loaf', rate: Math.min(rate, 4), hold: 0.2, settle: true });
    }
    if (LYING.has(pose) || LOW.has(pose) || SITTING.has(pose)) {
      this.queue.push({ kind: 'pose', name: 'stand', rate, hold: 0.15, settle: true });
    }
  }

  /** Jumps down to the floor first, if it is up on something; either way it has left its place. */
  private descend(): void {
    if (this.raised) {
      const here = this.root.position;
      const from = this.place;
      const down = (from?.raised ? from.approach : null) ?? this.world.nav.nearestOpen(here.x, here.z, 1.2) ?? [here.x, here.z + 0.5];
      this.queue.push({ kind: 'move', step: { kind: 'jump', to: [down[0], this.world.floorY, down[1]] } });
    }
    this.queue.push({ kind: 'do', run: () => { this.place = null; } });
  }

  private walkTo(to: XZ, speed: number): void {
    this.queue.push({
      kind: 'do', run: () => {
        const here = this.root.position;
        const path = this.world.nav.findPath([here.x, here.z], to);
        if (path && path.length >= 2) this.queue.unshift({ kind: 'move', step: { kind: 'walk', path, speed } });
      },
    });
  }

  /** Down from wherever it is, across the floor, and up onto the place if it is raised. */
  private travelTo(place: CatPlace): void {
    const here = this.root.position;
    if (this.place === place && Math.hypot(here.x - place.pos[0], here.z - place.pos[2]) < 0.1 && Math.abs(here.y - place.pos[1]) < 0.05) {
      this.queue.push({ kind: 'move', step: { kind: 'turn', heading: place.heading } });
      return;
    }
    this.getUp(3.5);
    this.descend();
    this.walkTo(place.approach, WALK_SPEED);
    if (place.raised) {
      this.queue.push({ kind: 'move', step: { kind: 'jump', to: [...place.pos] as Vec3 } });
    } else if (Math.hypot(place.approach[0] - place.pos[0], place.approach[1] - place.pos[2]) > 0.05) {
      this.walkTo([place.pos[0], place.pos[2]], WALK_SPEED * 0.8);
    }
    this.queue.push({ kind: 'move', step: { kind: 'turn', heading: place.heading } });
    this.queue.push({ kind: 'do', run: () => { this.place = place; } });
  }

  // ---- Attention ----------------------------------------------------------------------------

  private attention(dt: number): THREE.Vector3 | null {
    const cmd = this.queue[0];
    const pose = this.animator!.pose;
    if (LYING.has(pose)) return null;
    if (cmd?.kind === 'pose' && cmd.look) {
      const t = cmd.look();
      if (t) {
        this.maybeSlowBlink(dt);
        return toVector(t, this.lookTarget);
      }
    }
    const here = this.root.position;
    // Anyone moving nearby gets watched.
    let best: CatPerson | null = null;
    let bestD = 3.5;
    for (const p of this.people) {
      const d = Math.hypot(p.position[0] - here.x, p.position[2] - here.z);
      if (d < bestD && Math.abs(p.position[1] - here.y) < 2 && (p.speed > 0.1 || d < 1.2)) { best = p; bestD = d; }
    }
    if (best) {
      if (best.speed < 0.1) this.maybeSlowBlink(dt);
      return toVector(headOf(best), this.lookTarget);
    }
    this.glanceIn -= dt;
    if (this.glanceIn <= 0) {
      this.glance = this.camera && this.rng() < 0.4 ? 'camera' : 'none';
      this.glanceIn = this.glance === 'camera' ? 2 + this.rng() * 3 : 4 + this.rng() * 8;
    }
    if (this.glance === 'camera' && this.camera && this.camera.position.distanceTo(here) < 6) {
      this.maybeSlowBlink(dt);
      return this.lookTarget.copy(this.camera.position);
    }
    return null;
  }

  private maybeSlowBlink(dt: number): void {
    this.slowBlinkIn -= dt;
    if (this.slowBlinkIn <= 0) {
      this.slowBlinkIn = 14 + this.rng() * 20;
      this.animator!.slowBlinkNow();
    }
  }
}

function score(p: CatPlace): number {
  return p.weight * (p.tags.includes('warm') ? 1.6 : 1) * (p.tags.includes('soft') ? 1.3 : 1);
}

function headOf(p: CatPerson): Vec3 {
  return [p.position[0], p.position[1] + 1.42, p.position[2]];
}

function toVector(v: Vec3 | THREE.Vector3, out: THREE.Vector3): THREE.Vector3 {
  return Array.isArray(v) ? out.set(v[0], v[1], v[2]) : out.copy(v as THREE.Vector3);
}
