import type { HostToView, Vec3, ViewToHost, WorldSnapshot, ActorSnapshot } from '@yuri3d/schema';

/** How a view talks to its simulation, whether that runs in this page or in another process. */
export interface SimulationLink {
  send(message: ViewToHost): void;
  onMessage(listener: (message: HostToView) => void): void;
  onClose(listener: () => void): void;
  close(): void;
}

export interface InterpolatedActor extends ActorSnapshot {
  fromTick: number;
}

function lerpAngle(a: number, b: number, t: number): number {
  const delta = ((b - a + Math.PI) % (Math.PI * 2) + Math.PI * 2) % (Math.PI * 2) - Math.PI;
  return a + delta * t;
}

// After the interpolation reserve runs out, brake over this much time. At a
// normal walking speed an unknown wall can only be overshot by about 10 cm.
const BRAKE_MS = 150;
const MIN_RECONCILE_MS = 150;
const MAX_RECONCILE_MS = 650;
// Allow roughly a running pace of extra motion to close ordinary errors.
const CATCH_UP_METRES_PER_SECOND = 3.2;

interface PositionCorrection {
  offset: Vec3;
  durationMs: number;
  teleportSeq?: number;
}

function predictGroundMotion(actor: ActorSnapshot, previous: ActorSnapshot | undefined, intervalMs: number, lateMs: number): ActorSnapshot {
  if (actor.mode === 'idle') return actor;
  // A pair spanning a long outage describes net travel, not the current heading.
  if (intervalMs > BRAKE_MS) return { ...actor, mode: 'idle', speed: 0 };
  const dx = previous ? actor.position[0] - previous.position[0] : 0;
  const dz = previous ? actor.position[2] - previous.position[2] : 0;
  const distance = Math.hypot(dx, dz);
  const speed = intervalMs > 0 ? Math.min(actor.speed, distance * 1000 / intervalMs) : 0;
  if (!actor.grounded || !previous?.grounded || previous.teleportSeq !== actor.teleportSeq || speed === 0) {
    return { ...actor, mode: 'idle', speed: 0 };
  }
  const elapsed = Math.min(lateMs, BRAKE_MS);
  const remaining = 1 - elapsed / BRAKE_MS;
  const travel = speed * elapsed / 1000 * (1 + remaining) / 2;
  const [x, y, z] = actor.position;
  return {
    ...actor,
    position: [x + dx / distance * travel, y, z + dz / distance * travel],
    speed: speed * remaining,
    mode: remaining > 0 ? actor.mode : 'idle',
  };
}

/** Renders slightly in the past so motion stays smooth between snapshots. */
export class SnapshotBuffer {
  private readonly stepMs: number;
  private readonly delayTicks: number;
  private readonly snapshots: WorldSnapshot[] = [];
  private readonly corrections = new Map<string, PositionCorrection>();
  private sampled = false;
  private correctedAtMs = 0;
  private tickAtOrigin = 0;
  private originMs = 0;

  constructor(stepMs: number, delayMs = 70) {
    this.stepMs = stepMs;
    this.delayTicks = delayMs / stepMs;
  }

  push(snapshot: WorldSnapshot, nowMs: number): void {
    const last = this.snapshots.at(-1);
    // Anchor recovery at the pose visible immediately before the new packet.
    // Ordinary snapshots still use only interpolation between host positions.
    const underrun = last && snapshot.tick > last.tick && this.renderTick(nowMs) > last.tick;
    const before = this.sampled && underrun ? this.sample(nowMs) : null;
    if (last && snapshot.tick < last.tick) {
      this.snapshots.length = 0;
      this.sampled = false;
      this.corrections.clear();
    }
    if (last && snapshot.tick === last.tick) this.snapshots.pop();
    this.snapshots.push(snapshot);
    if (this.snapshots.length > 32) this.snapshots.shift();

    const estimated = this.tickAtOrigin + (nowMs - this.originMs) / this.stepMs;
    // Follow the host's clock, but only snap when the estimate has clearly drifted.
    if (this.snapshots.length === 1 || Math.abs(estimated - snapshot.tick) > 15) {
      this.tickAtOrigin = snapshot.tick;
      this.originMs = nowMs;
    } else {
      this.tickAtOrigin = estimated + (snapshot.tick - estimated) * 0.1;
      this.originMs = nowMs;
    }

    if (before) {
      this.corrections.clear();
      this.correctedAtMs = nowMs;
      for (const actor of this.actorsAt(this.renderTick(nowMs))) {
        const old = before.find(a => a.id === actor.id);
        if (!old || old.teleportSeq !== actor.teleportSeq) continue;
        const offset: Vec3 = [
          old.position[0] - actor.position[0],
          old.position[1] - actor.position[1],
          old.position[2] - actor.position[2],
        ];
        const distance = Math.hypot(...offset);
        if (distance < 0.0001) continue;
        const durationMs = Math.min(MAX_RECONCILE_MS, Math.max(MIN_RECONCILE_MS, 1000 * distance / CATCH_UP_METRES_PER_SECOND));
        this.corrections.set(actor.id, { offset, durationMs, teleportSeq: actor.teleportSeq });
      }
    }
  }

  latest(): WorldSnapshot | null {
    return this.snapshots.at(-1) ?? null;
  }

  sample(nowMs: number): ActorSnapshot[] {
    this.sampled = true;
    const actors = this.actorsAt(this.renderTick(nowMs));
    if (!this.corrections.size) return actors;
    const elapsed = nowMs - this.correctedAtMs;
    if (elapsed >= MAX_RECONCILE_MS) {
      this.corrections.clear();
      return actors;
    }
    return actors.map(actor => {
      const correction = this.corrections.get(actor.id);
      if (!correction || correction.teleportSeq !== actor.teleportSeq) return actor;
      if (elapsed >= correction.durationMs) return actor;
      const t = Math.max(0, elapsed / correction.durationMs);
      // Smoothstep leaves no abrupt change in correction velocity at either end.
      const weight = 1 - t * t * (3 - 2 * t);
      const { offset } = correction;
      const [x, y, z] = actor.position;
      return { ...actor, position: [x + offset[0] * weight, y + offset[1] * weight, z + offset[2] * weight] };
    });
  }

  private renderTick(nowMs: number): number {
    return this.tickAtOrigin + (nowMs - this.originMs) / this.stepMs - this.delayTicks;
  }

  private actorsAt(renderTick: number): ActorSnapshot[] {
    if (this.snapshots.length === 0) return [];
    const first = this.snapshots[0]!;
    const last = this.snapshots.at(-1)!;
    if (renderTick <= first.tick) return first.actors;
    if (renderTick === last.tick) return last.actors;
    if (renderTick > last.tick) {
      const prev = this.snapshots.at(-2);
      const intervalMs = prev ? (last.tick - prev.tick) * this.stepMs : 0;
      const lateMs = (renderTick - last.tick) * this.stepMs;
      return last.actors.map(actor => predictGroundMotion(actor, prev?.actors.find(a => a.id === actor.id), intervalMs, lateMs));
    }

    let index = 0;
    while (this.snapshots[index + 1]!.tick < renderTick) index++;
    const a = this.snapshots[index]!;
    const b = this.snapshots[index + 1]!;
    const t = (renderTick - a.tick) / (b.tick - a.tick);
    return b.actors.map((actorB) => {
      const actorA = a.actors.find((candidate) => candidate.id === actorB.id);
      if (!actorA || actorA.teleportSeq !== actorB.teleportSeq) return actorB;
      const position: Vec3 = [
        actorA.position[0] + (actorB.position[0] - actorA.position[0]) * t,
        actorA.position[1] + (actorB.position[1] - actorA.position[1]) * t,
        actorA.position[2] + (actorB.position[2] - actorA.position[2]) * t,
      ];
      return { ...actorB, position, yaw: lerpAngle(actorA.yaw, actorB.yaw, t) };
    });
  }
}
