/** Converts elapsed real time into whole simulation steps, with bounded catch-up. */
export class FixedStepClock {
  readonly stepMs: number;
  readonly maxCatchUp: number;
  droppedSteps = 0;
  private accumulator = 0;

  constructor(stepMs = 1000 / 60, maxCatchUp = 5) {
    if (!(stepMs > 0) || !(maxCatchUp >= 1)) throw new Error('Invalid clock configuration');
    this.stepMs = stepMs;
    this.maxCatchUp = maxCatchUp;
  }

  /** Returns how many steps to run now. Time beyond the catch-up limit is dropped and counted. */
  advance(elapsedMs: number): number {
    this.accumulator += Math.max(0, elapsedMs);
    let steps = Math.floor(this.accumulator / this.stepMs);
    this.accumulator -= steps * this.stepMs;
    if (steps > this.maxCatchUp) {
      this.droppedSteps += steps - this.maxCatchUp;
      steps = this.maxCatchUp;
    }
    return steps;
  }

  reset(): void {
    this.accumulator = 0;
  }
}
