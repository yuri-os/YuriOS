/**
 * Runtime adaptive quality controller: watches frame times and nudges pixel-ratio scale, shadow
 * cadence and world detail bias so scenes stay smooth at 60 fps on modest hardware while automatically
 * unlocking higher visual polish when the machine has headroom.
 */

export type WorldQuality = 'low' | 'medium' | 'high' | 'ultra';
export type WorldQualityMode = WorldQuality | 'auto';

export interface AdaptiveSnapshot {
  /** 0 (low) .. 3 (ultra). */
  level: number;
  tier: WorldQuality;
  /** 0.7 .. 1.0 multiplier applied to the renderer's pixel ratio. */
  pixelRatioScale: number;
  /** 1 for every frame, 2 for every second frame. */
  shadowCadence: number;
  /** Multiplier applied to LOD / tree / building detail radii (0.75 .. 1.25). */
  detailScale: number;
  /** Smoothed p90 frame time from the last evaluation window, in ms. */
  p90Ms: number;
}

const TIERS: readonly WorldQuality[] = ['low', 'medium', 'high', 'ultra'];

const STEP_PROFILES: readonly { tier: WorldQuality; pixelRatioScale: number; shadowCadence: number; detailScale: number }[] = [
  { tier: 'low', pixelRatioScale: 0.85, shadowCadence: 2, detailScale: 0.75 },
  { tier: 'low', pixelRatioScale: 1.0, shadowCadence: 2, detailScale: 0.85 },
  { tier: 'medium', pixelRatioScale: 1.0, shadowCadence: 2, detailScale: 0.92 },
  { tier: 'medium', pixelRatioScale: 1.0, shadowCadence: 1, detailScale: 1.0 },
  { tier: 'high', pixelRatioScale: 1.0, shadowCadence: 1, detailScale: 1.0 },
  { tier: 'ultra', pixelRatioScale: 1.0, shadowCadence: 1, detailScale: 1.18 },
];

export interface AutoQualityOptions {
  /** Starting step index into the quality ladder (default 4 = high). */
  initialStep?: number;
  /** Target frame budget in ms (default 16.67 for 60 fps). */
  targetMs?: number;
  /** Samples collected before each evaluation (default 90 frames ~1.5s). */
  windowSize?: number;
  /** Initial frames to ignore while the world finishes streaming in (default 180). */
  warmupFrames?: number;
}

export class AutoQuality {
  private readonly samples: Float32Array;
  private readonly scratch: Float32Array;
  private readonly targetMs: number;
  private readonly windowSize: number;
  private warmupRemaining: number;
  private filled = 0;
  private step: number;
  private goodWindows = 0;
  private lastP90 = 16.67;

  constructor(options: AutoQualityOptions = {}) {
    this.windowSize = Math.max(16, options.windowSize ?? 90);
    this.samples = new Float32Array(this.windowSize);
    this.scratch = new Float32Array(this.windowSize);
    this.targetMs = options.targetMs ?? 16.67;
    this.warmupRemaining = options.warmupFrames ?? 180;
    this.step = Math.max(0, Math.min(STEP_PROFILES.length - 1, options.initialStep ?? 4));
  }

  /**
   * Feeds one frame's duration in ms. Returns a new snapshot only when the recommended settings
   * change, or null on steady frames.
   */
  sample(frameMs: number): AdaptiveSnapshot | null {
    if (!Number.isFinite(frameMs) || frameMs <= 0 || frameMs > 500) return null;
    if (this.warmupRemaining > 0) {
      this.warmupRemaining -= 1;
      return null;
    }
    this.samples[this.filled++] = frameMs;
    if (this.filled < this.windowSize) return null;
    this.filled = 0;

    this.scratch.set(this.samples);
    this.scratch.sort();
    const p90 = this.scratch[Math.min(this.windowSize - 1, Math.floor(this.windowSize * 0.9))]!;
    this.lastP90 = p90;

    const previous = this.step;
    // Hysteresis: step down promptly when missing budget, step up cautiously after two clean windows.
    if (p90 > this.targetMs * 1.28) {
      this.goodWindows = 0;
      if (this.step > 0) this.step -= 1;
    } else if (p90 < this.targetMs * 0.88) {
      this.goodWindows += 1;
      if (this.goodWindows >= 2 && this.step + 1 < STEP_PROFILES.length) {
        this.step += 1;
        this.goodWindows = 0;
      }
    } else {
      this.goodWindows = 0;
    }
    return this.step === previous ? null : this.snapshot();
  }

  snapshot(): AdaptiveSnapshot {
    const profile = STEP_PROFILES[this.step]!;
    return {
      level: TIERS.indexOf(profile.tier),
      tier: profile.tier,
      pixelRatioScale: profile.pixelRatioScale,
      shadowCadence: profile.shadowCadence,
      detailScale: profile.detailScale,
      p90Ms: Number(this.lastP90.toFixed(2)),
    };
  }
}
