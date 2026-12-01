/**
 * Seamless, strictly top-down (orthographic) procedural ground textures for the world terrain array.
 * Every stroke wraps cleanly across all four edges so repeating tiles never show seams or grids.
 */

function mulberry(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Smooth tileable value noise on a periodic integer grid of `period` cells. */
function periodicNoise(period: number, seed: number): (u: number, v: number) => number {
  const rng = mulberry(seed);
  const grid = new Float32Array(period * period);
  for (let i = 0; i < grid.length; i++) grid[i] = rng();
  const at = (ix: number, iy: number) => grid[((iy % period + period) % period) * period + ((ix % period + period) % period)]!;
  return (u: number, v: number) => {
    const x = u * period;
    const y = v * period;
    const x0 = Math.floor(x);
    const y0 = Math.floor(y);
    const fx = x - x0;
    const fy = y - y0;
    const sx = fx * fx * (3 - 2 * fx);
    const sy = fy * fy * (3 - 2 * fy);
    const a = at(x0, y0) * (1 - sx) + at(x0 + 1, y0) * sx;
    const b = at(x0, y0 + 1) * (1 - sx) + at(x0 + 1, y0 + 1) * sx;
    return a * (1 - sy) + b * sy;
  };
}

function periodicFbm(basePeriod: number, octaves: number, seed: number): (u: number, v: number) => number {
  const layers = Array.from({ length: octaves }, (_, i) => periodicNoise(basePeriod << i, seed + i * 97));
  return (u: number, v: number) => {
    let sum = 0;
    let amp = 0.5;
    let norm = 0;
    for (const fn of layers) {
      sum += fn(u, v) * amp;
      norm += amp;
      amp *= 0.5;
    }
    return sum / norm;
  };
}

/** Draws a callback wrapped across tile boundaries when near an edge. */
function wrapDraw(ctx: CanvasRenderingContext2D, size: number, x: number, y: number, margin: number, draw: (dx: number, dy: number) => void): void {
  const oxs = [0];
  const oys = [0];
  if (x < margin) oxs.push(size);
  else if (x > size - margin) oxs.push(-size);
  if (y < margin) oys.push(size);
  else if (y > size - margin) oys.push(-size);
  for (const dx of oxs) for (const dy of oys) draw(dx, dy);
}

function paintNoiseBase(
  ctx: CanvasRenderingContext2D,
  size: number,
  seed: number,
  colorAt: (u: number, v: number, n1: number, n2: number, grain: number) => [number, number, number],
): void {
  const img = ctx.createImageData(size, size);
  const data = img.data;
  const fbm1 = periodicFbm(6, 4, seed);
  const fbm2 = periodicFbm(18, 3, seed + 503);
  const rng = mulberry(seed + 991);
  for (let y = 0; y < size; y++) {
    const v = y / size;
    for (let x = 0; x < size; x++) {
      const u = x / size;
      const [r, g, b] = colorAt(u, v, fbm1(u, v), fbm2(u, v), rng());
      const i = (y * size + x) * 4;
      data[i] = Math.max(0, Math.min(255, Math.round(r)));
      data[i + 1] = Math.max(0, Math.min(255, Math.round(g)));
      data[i + 2] = Math.max(0, Math.min(255, Math.round(b)));
      data[i + 3] = 255;
    }
  }
  ctx.putImageData(img, 0, 0);
}

function drawTopDownGrass(ctx: CanvasRenderingContext2D, size: number, meadow: boolean): void {
  const seed = meadow ? 2107 : 1101;
  paintNoiseBase(ctx, size, seed, (_u, _v, n1, n2, g) => {
    // Rich dark soil + mossy thatch underlayer.
    const r = (meadow ? 58 : 44) + n1 * 26 + n2 * 14 + (g - 0.5) * 10;
    const gr = (meadow ? 78 : 68) + n1 * 34 + n2 * 18 + (g - 0.5) * 12;
    const b = (meadow ? 28 : 22) + n1 * 12 + (g - 0.5) * 6;
    return [r, gr, b];
  });
  const rng = mulberry(seed + 42);
  const bladeCount = Math.round((size * size) / (meadow ? 24 : 20));
  ctx.lineCap = 'round';
  // Three layered passes: dark shadowed under-blades, mid-turf blades, bright sunlit tips.
  for (let pass = 0; pass < 3; pass++) {
    const n = Math.round(bladeCount * (pass === 0 ? 0.35 : pass === 1 ? 0.4 : 0.25));
    for (let i = 0; i < n; i++) {
      const x = rng() * size;
      const y = rng() * size;
      const angle = rng() * Math.PI * 2;
      const len = (meadow ? 7 : 5.5) + rng() * (meadow ? 11 : 7.5);
      const curve = (rng() - 0.5) * len * 0.45;
      const width = (pass === 2 ? 1.0 : 1.35) + rng() * 0.9;
      const tone = rng();
      const bright = pass === 0 ? 0.62 : pass === 1 ? 0.92 : 1.18;
      const dry = meadow && tone > 0.72 ? 1 : 0;
      const r = Math.min(255, Math.round((dry ? 158 : 66 + tone * 44) * bright));
      const g = Math.min(255, Math.round((dry ? 148 : 108 + tone * 52) * bright));
      const b = Math.min(255, Math.round((dry ? 64 : 32 + tone * 20) * bright));
      ctx.strokeStyle = `rgba(${r},${g},${b},${pass === 2 ? 0.85 : 0.92})`;
      ctx.lineWidth = width;
      const cx = Math.cos(angle);
      const cy = Math.sin(angle);
      const px = -cy;
      const py = cx;
      wrapDraw(ctx, size, x, y, len + 2, (dx, dy) => {
        ctx.beginPath();
        ctx.moveTo(x + dx, y + dy);
        ctx.quadraticCurveTo(x + dx + cx * len * 0.5 + px * curve, y + dy + cy * len * 0.5 + py * curve, x + dx + cx * len, y + dy + cy * len);
        ctx.stroke();
      });
    }
  }
  if (meadow) {
    // Tiny top-down wildflower specks scattered organically.
    const flowers = Math.round((size * size) / 3600);
    for (let i = 0; i < flowers; i++) {
      const x = rng() * size;
      const y = rng() * size;
      const r = 1.4 + rng() * 1.6;
      const warm = rng() < 0.45;
      ctx.fillStyle = warm ? 'rgba(232,208,92,0.85)' : 'rgba(238,240,234,0.82)';
      wrapDraw(ctx, size, x, y, r + 2, (dx, dy) => {
        ctx.beginPath();
        ctx.arc(x + dx, y + dy, r, 0, Math.PI * 2);
        ctx.fill();
      });
    }
  }
}

function drawTopDownForestFloor(ctx: CanvasRenderingContext2D, size: number): void {
  paintNoiseBase(ctx, size, 3109, (_u, _v, n1, n2, g) => {
    const moss = Math.max(0, n1 - 0.58) * 1.6;
    const r = 56 + n2 * 24 - moss * 14 + (g - 0.5) * 14;
    const gr = 46 + n2 * 20 + moss * 34 + (g - 0.5) * 12;
    const b = 30 + n2 * 12 - moss * 6 + (g - 0.5) * 8;
    return [r, gr, b];
  });
  const rng = mulberry(3141);
  // Pine needles and twigs.
  for (let i = 0; i < 1600; i++) {
    const x = rng() * size;
    const y = rng() * size;
    const ang = rng() * Math.PI * 2;
    const len = 4 + rng() * 8;
    const v = 65 + rng() * 55;
    ctx.strokeStyle = `rgba(${Math.round(v * 1.1)},${Math.round(v * 0.78)},${Math.round(v * 0.48)},0.75)`;
    ctx.lineWidth = 0.9 + rng() * 0.7;
    wrapDraw(ctx, size, x, y, len + 2, (dx, dy) => {
      ctx.beginPath();
      ctx.moveTo(x + dx, y + dy);
      ctx.lineTo(x + dx + Math.cos(ang) * len, y + dy + Math.sin(ang) * len);
      ctx.stroke();
    });
  }
  // Scattered top-down fallen leaves.
  for (let i = 0; i < 240; i++) {
    const x = rng() * size;
    const y = rng() * size;
    const ang = rng() * Math.PI * 2;
    const rx = 3 + rng() * 3.5;
    const ry = 1.6 + rng() * 2;
    const t = rng();
    const r = Math.round(92 + t * 72);
    const g = Math.round(62 + t * 48);
    const b = Math.round(32 + t * 22);
    ctx.fillStyle = `rgba(${r},${g},${b},0.85)`;
    wrapDraw(ctx, size, x, y, rx + 2, (dx, dy) => {
      ctx.save();
      ctx.translate(x + dx, y + dy);
      ctx.rotate(ang);
      ctx.beginPath();
      ctx.ellipse(0, 0, rx, ry, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    });
  }
}

function drawTopDownDirt(ctx: CanvasRenderingContext2D, size: number): void {
  paintNoiseBase(ctx, size, 4111, (_u, _v, n1, n2, g) => {
    const r = 98 + n1 * 36 + n2 * 18 + (g - 0.5) * 18;
    const gr = 78 + n1 * 28 + n2 * 14 + (g - 0.5) * 14;
    const b = 54 + n1 * 20 + n2 * 10 + (g - 0.5) * 10;
    return [r, gr, b];
  });
  const rng = mulberry(4153);
  for (let i = 0; i < 600; i++) {
    const x = rng() * size;
    const y = rng() * size;
    const r = 0.8 + rng() * 2.2;
    const shade = 75 + rng() * 75;
    ctx.fillStyle = `rgba(${Math.round(shade * 1.05)},${Math.round(shade * 0.92)},${Math.round(shade * 0.76)},0.65)`;
    wrapDraw(ctx, size, x, y, r + 2, (dx, dy) => {
      ctx.beginPath();
      ctx.arc(x + dx, y + dy, r, 0, Math.PI * 2);
      ctx.fill();
    });
  }
}

function drawTopDownAsphalt(ctx: CanvasRenderingContext2D, size: number): void {
  paintNoiseBase(ctx, size, 5107, (_u, _v, n1, n2, g) => {
    // Realistic fine mineral aggregate tarmac with subtle tonal patchiness.
    const speckle = g > 0.88 ? 22 : g < 0.12 ? -14 : (g - 0.5) * 18;
    const base = 50 + n1 * 18 + n2 * 10 + speckle;
    return [base, base + 1, base + 3];
  });
}

function drawTopDownPaving(ctx: CanvasRenderingContext2D, size: number): void {
  const cols = 6;
  const rows = 6;
  const tileW = size / cols;
  const tileH = size / rows;
  const rng = mulberry(6121);
  // Subtle per-paver stone tones in clean running-bond architectural granite blocks.
  paintNoiseBase(ctx, size, 6133, (_u, _v, n1, n2, g) => {
    const v = 114 + n1 * 16 + n2 * 12 + (g - 0.5) * 14;
    return [v, v, v + 2];
  });
  const baseImg = ctx.getImageData(0, 0, size, size);
  const out = baseImg.data;
  const tone = Array.from({ length: rows }, () => Array.from({ length: cols }, () => 0.92 + rng() * 0.16));
  const joint = Math.max(1.5, size * 0.0045);
  for (let y = 0; y < size; y++) {
    const row = Math.floor(y / tileH) % rows;
    const ly = y - row * tileH;
    const offset = row % 2 === 1 ? tileW * 0.5 : 0;
    for (let x = 0; x < size; x++) {
      const sx = (x + offset) % size;
      const col = Math.floor(sx / tileW) % cols;
      const lx = sx - col * tileW;
      const inJoint = lx < joint || lx > tileW - joint || ly < joint || ly > tileH - joint;
      const mul = inJoint ? 0.62 : tone[row]![col]!;
      const i = (y * size + x) * 4;
      out[i] = Math.min(255, Math.round(out[i]! * mul));
      out[i + 1] = Math.min(255, Math.round(out[i + 1]! * mul));
      out[i + 2] = Math.min(255, Math.round(out[i + 2]! * mul));
    }
  }
  ctx.putImageData(baseImg, 0, 0);
}

function drawTopDownRock(ctx: CanvasRenderingContext2D, size: number): void {
  paintNoiseBase(ctx, size, 7103, (u, v, n1, n2, g) => {
    const strata = 0.5 + 0.5 * Math.sin((v * 6 + n1 * 1.4) * Math.PI * 2);
    const crack = Math.abs(n2 - 0.5) < 0.028 ? 0.68 : 1;
    const base = (106 + n1 * 38 + strata * 18 + (g - 0.5) * 16) * crack;
    return [base * 1.02, base, base * 0.96];
  });
}

const PROCEDURAL_GROUND: Readonly<Record<string, (ctx: CanvasRenderingContext2D, size: number) => void>> = {
  'texture.world-grass': (ctx, size) => drawTopDownGrass(ctx, size, false),
  'texture.world-meadow': (ctx, size) => drawTopDownGrass(ctx, size, true),
  'texture.world-forest-floor': drawTopDownForestFloor,
  'texture.world-dirt': drawTopDownDirt,
  'texture.world-asphalt': drawTopDownAsphalt,
  'texture.world-paving': drawTopDownPaving,
  'texture.world-rock': drawTopDownRock,
};

/** Returns true if `assetId` has a seamless top-down procedural replacement and paints it onto `ctx`. */
export function paintProceduralGround(assetId: string, ctx: CanvasRenderingContext2D, size: number): boolean {
  const fn = PROCEDURAL_GROUND[assetId];
  if (!fn) return false;
  fn(ctx, size);
  return true;
}
