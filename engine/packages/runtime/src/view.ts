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

/** Renders slightly in the past so motion stays smooth between snapshots. */
export class SnapshotBuffer {
  private readonly stepMs: number;
  private readonly delayTicks: number;
  private readonly snapshots: WorldSnapshot[] = [];
  private tickAtOrigin = 0;
  private originMs = 0;

  constructor(stepMs: number, delayMs = 70) {
    this.stepMs = stepMs;
    this.delayTicks = delayMs / stepMs;
  }

  push(snapshot: WorldSnapshot, nowMs: number): void {
    const last = this.snapshots.at(-1);
    if (last && snapshot.tick < last.tick) this.snapshots.length = 0;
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
  }

  latest(): WorldSnapshot | null {
    return this.snapshots.at(-1) ?? null;
  }

  sample(nowMs: number): ActorSnapshot[] {
    if (this.snapshots.length === 0) return [];
    const renderTick = this.tickAtOrigin + (nowMs - this.originMs) / this.stepMs - this.delayTicks;
    const first = this.snapshots[0]!;
    const last = this.snapshots.at(-1)!;
    if (renderTick <= first.tick) return first.actors;
    if (renderTick >= last.tick) return last.actors;

    let index = 0;
    while (this.snapshots[index + 1]!.tick < renderTick) index++;
    const a = this.snapshots[index]!;
    const b = this.snapshots[index + 1]!;
    const t = (renderTick - a.tick) / (b.tick - a.tick);
    return b.actors.map((actorB) => {
      const actorA = a.actors.find((candidate) => candidate.id === actorB.id);
      if (!actorA) return actorB;
      const position: Vec3 = [
        actorA.position[0] + (actorB.position[0] - actorA.position[0]) * t,
        actorA.position[1] + (actorB.position[1] - actorA.position[1]) * t,
        actorA.position[2] + (actorB.position[2] - actorA.position[2]) * t,
      ];
      return { ...actorB, position, yaw: lerpAngle(actorA.yaw, actorB.yaw, t) };
    });
  }
}
