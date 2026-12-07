import type { GamePackage, PhysicsWorld } from '@yuri3d/core';
import type { Vec3 } from '@yuri3d/schema';
import { chunkShapes } from './colliders.ts';
import type { WorldModel } from './model.ts';

/**
 * Keeps colliders only where someone is: the chunks within `radius` of any actor. A city has far
 * more walls than a physics world should hold at once, and an actor only touches what is near it.
 */
export class WorldStreamer {
  readonly world: WorldModel;
  readonly radius: number;
  private readonly loaded = new Set<string>();

  constructor(world: WorldModel, radius = 72) {
    this.world = world;
    this.radius = radius;
  }

  get loadedChunks(): string[] {
    return [...this.loaded];
  }

  /**
   * Loads what the positions need, at most `budget` chunks, but always an actor's own chunk, so no
   * one falls through. Unloads chunks no one is near. Returns how many it loaded.
   */
  update(physics: PhysicsWorld, positions: readonly Vec3[], budget = 2): number {
    if (!physics.addStaticShapes) return 0;
    const wanted = new Set<string>();
    const urgent = new Set<string>();
    for (const [x, , z] of positions) {
      const [ox, oz] = this.world.chunkAt(x, z);
      if (this.world.hasChunk(ox, oz)) urgent.add(`${ox}_${oz}`);
      for (const [cx, cz] of this.world.chunksNear(x, z, this.radius)) wanted.add(`${cx}_${cz}`);
    }
    let made = 0;
    for (const key of [...urgent, ...wanted]) {
      if (this.loaded.has(key)) continue;
      if (made >= budget && !urgent.has(key)) continue;
      const [cx, cz] = key.split('_').map(Number) as [number, number];
      physics.addStaticShapes(`world.${key}`, chunkShapes(this.world, cx, cz));
      this.loaded.add(key);
      made++;
    }
    // Keep a margin before letting go, so walking along a chunk's edge does not load it again and again.
    const keep = new Set<string>();
    for (const [x, , z] of positions) for (const [cx, cz] of this.world.chunksNear(x, z, this.radius + this.world.chunkSize)) keep.add(`${cx}_${cz}`);
    for (const key of [...this.loaded]) {
      if (keep.has(key)) continue;
      physics.removeBody(`world.${key}`);
      this.loaded.delete(key);
    }
    return made;
  }
}

/** The simulation package that streams a world's colliders around every actor with a body. */
export function worldPackage(streamer: WorldStreamer): GamePackage {
  return {
    id: 'world.stream',
    version: '1.0.0',
    systems: [{
      id: 'world.stream',
      phase: 'input',
      run(ctx) {
        if (!ctx.physics) return;
        const positions: Vec3[] = [];
        for (const id of ctx.world.query('transform', 'capsule')) {
          const transform = ctx.world.get<{ position: Vec3 }>(id, 'transform');
          if (transform) positions.push(transform.position);
        }
        streamer.update(ctx.physics, positions);
      },
    }],
  };
}
