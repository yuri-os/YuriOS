/**
 * Surfaces made from code rather than a picture model, for the ones a model will not draw flat and
 * even: road asphalt, stone setts, ploughed furrows and the granules of a flat roof. Each tiles
 * exactly, because every pattern repeats on the picture's own size. Also a computer screen's
 * contents, which a picture model always draws with the computer around them.
 *
 * The cottage's wood and stone are drawn here too — logs, boards, planks, decking, shingles,
 * fieldstone and limewash — because the picture model draws them as clip art, in perspective or
 * cut into tiles, and never with straight, even rows.
 */
import type { GeneratorProvider } from '@yuri3d/asset-pipeline';
import { encodePng, type Rgba } from '@yuri3d/asset-pipeline/png';

export type PatternName = 'asphalt' | 'setts' | 'furrows' | 'granules' | 'terminal' | 'curtain-wall' | 'terrazzo' | 'concrete'
  | 'log-wall' | 'pine-boards' | 'oak-planks' | 'deck-boards' | 'shingles' | 'fieldstone' | 'limewash';
export const PATTERNS: readonly PatternName[] = ['asphalt', 'setts', 'furrows', 'granules', 'terminal', 'curtain-wall', 'terrazzo', 'concrete', 'log-wall', 'pine-boards', 'oak-planks', 'deck-boards', 'shingles', 'fieldstone', 'limewash'];
const SIZE = 512;

function hash(x: number, y: number, seed: number): number {
  let h = (x * 374761393 + y * 668265263 + seed * 982451653) | 0;
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

/** Value noise on a lattice of `period` cells across the picture, so it wraps at the edges. */
function noise(x: number, y: number, period: number, seed: number): number {
  const fx = (x / SIZE) * period;
  const fy = (y / SIZE) * period;
  const ix = Math.floor(fx);
  const iy = Math.floor(fy);
  const tx = fx - ix;
  const ty = fy - iy;
  const sx = tx * tx * (3 - 2 * tx);
  const sy = ty * ty * (3 - 2 * ty);
  const at = (cx: number, cy: number) => hash(((cx % period) + period) % period, ((cy % period) + period) % period, seed);
  const top = at(ix, iy) + (at(ix + 1, iy) - at(ix, iy)) * sx;
  const bottom = at(ix, iy + 1) + (at(ix + 1, iy + 1) - at(ix, iy + 1)) * sx;
  return top + (bottom - top) * sy;
}

function fbm(x: number, y: number, period: number, seed: number, octaves = 4): number {
  let sum = 0;
  let amplitude = 0.5;
  let total = 0;
  for (let i = 0; i < octaves; i++) {
    sum += noise(x, y, period << i, seed + i * 17) * amplitude;
    total += amplitude;
    amplitude *= 0.5;
  }
  return sum / total;
}

const clamp = (v: number) => Math.max(0, Math.min(255, Math.round(v * 255)));

function paint(fn: (x: number, y: number) => [number, number, number]): Rgba {
  const data = new Uint8Array(SIZE * SIZE * 4);
  for (let y = 0; y < SIZE; y++) for (let x = 0; x < SIZE; x++) {
    const [r, g, b] = fn(x, y);
    const i = (y * SIZE + x) * 4;
    data[i] = clamp(r);
    data[i + 1] = clamp(g);
    data[i + 2] = clamp(b);
    data[i + 3] = 255;
  }
  return { width: SIZE, height: SIZE, data };
}

/** Dark binder with light and dark stones of aggregate, worn smoother in broad patches. */
function asphalt(seed: number): Rgba {
  return paint((x, y) => {
    const broad = fbm(x, y, 4, seed);
    const grain = noise(x, y, 160, seed + 3);
    const stone = hash(x, y, seed + 9);
    let v = 0.16 + broad * 0.07 + (grain - 0.5) * 0.08;
    if (stone > 0.965) v += 0.16 * (stone - 0.965) / 0.035;
    if (stone < 0.03) v -= 0.05;
    return [v, v, v * 1.02];
  });
}

/** Granite setts in rows, each row a run of stones whose widths fill the picture's width exactly. */
function setts(seed: number): Rgba {
  const rows = 8;
  const rowHeight = SIZE / rows;
  const joint = 4;
  const edges: number[][] = [];
  for (let r = 0; r < rows; r++) {
    const count = 7 + Math.floor(hash(r, 0, seed) * 3);
    const raw = Array.from({ length: count }, (_, i) => 0.75 + hash(r, i + 1, seed) * 0.5);
    const total = raw.reduce((a, b) => a + b, 0);
    let at = Math.floor(hash(r, 99, seed) * SIZE);
    edges.push(raw.map((w) => (at += (w / total) * SIZE) % SIZE).sort((a, b) => a - b));
  }
  return paint((x, y) => {
    const r = Math.floor(y / rowHeight);
    const row = edges[r]!;
    let i = row.findIndex((edge) => edge > x);
    if (i < 0) i = 0;
    const right = row[i]!;
    const left = row[(i - 1 + row.length) % row.length]!;
    const fromLeft = (x - left + SIZE) % SIZE;
    const fromRight = (right - x + SIZE) % SIZE;
    const fromTop = y - r * rowHeight;
    const fromBottom = (r + 1) * rowHeight - y;
    const edge = Math.min(fromLeft, fromRight, fromTop, fromBottom);
    const tint = hash(r, i, seed + 5);
    const speckle = (hash(x, y, seed + 11) - 0.5) * 0.08 + (noise(x, y, 96, seed + 13) - 0.5) * 0.1;
    if (edge < joint / 2) {
      const v = 0.2 + speckle * 0.3;
      return [v, v * 0.98, v * 0.95];
    }
    // Rounded tops: darker toward each stone's edge.
    const round = Math.min(1, (edge - joint / 2) / 9);
    const v = (0.46 + tint * 0.16 + speckle) * (0.72 + 0.28 * round);
    return [v * (1 + (tint - 0.5) * 0.06), v, v * (0.97 + tint * 0.05)];
  });
}

/** Ploughed soil: straight furrows down the picture, clods on the ridges, a few green shoots. */
function furrows(seed: number): Rgba {
  const count = 12;
  return paint((x, y) => {
    const wobble = (noise(x, y, 6, seed) - 0.5) * 10;
    const phase = ((x + wobble) / SIZE) * count;
    const ridge = 0.5 + 0.5 * Math.cos(phase * Math.PI * 2);
    const clods = noise(x, y, 64, seed + 2) * 0.6 + noise(x, y, 128, seed + 4) * 0.4;
    const damp = fbm(x, y, 3, seed + 6);
    let v = 0.2 + ridge * 0.16 + (clods - 0.5) * 0.14 - damp * 0.05;
    const shoot = ridge > 0.85 && hash(x >> 2, y >> 2, seed + 8) > 0.985;
    if (shoot) return [0.22, 0.38, 0.12];
    v = Math.max(0.05, v);
    return [v * 1.45, v * 1.08, v * 0.72];
  });
}

/** A flat roof's mineral-faced membrane: fine grey granules, weathered patches and lapped seams a metre apart. */
function granules(seed: number): Rgba {
  const seams = 4;
  return paint((x, y) => {
    const grain = hash(x, y, seed) * 0.6 + noise(x, y, 200, seed + 1) * 0.4;
    const stain = fbm(x, y, 4, seed + 3);
    const seam = Math.abs(((y / SIZE) * seams) % 1 - 0.02) < 0.012 ? 0.82 : 1;
    const v = (0.42 + (grain - 0.5) * 0.18 - (stain - 0.5) * 0.1) * seam;
    return [v, v * 1.0, v * 1.02];
  });
}

type Rgb = [number, number, number];
const inside = (x: number, y: number, [x0, y0, x1, y1]: readonly number[]) => x >= x0! && x < x1! && y >= y0! && y < y1!;
const onBorder = (x: number, y: number, [x0, y0, x1, y1]: readonly number[]) => inside(x, y, [x0!, y0!, x1!, y1!]) && !inside(x, y, [x0! + 1, y0! + 1, x1! - 1, y1! - 1]);

/**
 * A screen of a science-fiction terminal: a file list, lines of code drawn as rows of glyph blocks, a
 * line graph and meters, bright on dark navy so it glows where it is lit.
 */
function terminal(seed: number): Rgba {
  const green: Rgb = [0.24, 1, 0.6];
  const cyan: Rgb = [0.31, 0.89, 1];
  const dim: Rgb = [0.16, 0.42, 0.36];
  const LINE = 12;
  const GLYPH = 5;
  // Each code line: its indent, length in glyphs, and colour.
  const lines = Array.from({ length: 40 }, (_, i) => ({
    indent: Math.floor(hash(i, 1, seed) * 4) * 2,
    length: hash(i, 2, seed) < 0.12 ? 0 : 6 + Math.floor(hash(i, 3, seed) * 26),
    color: hash(i, 4, seed) < 0.25 ? cyan : hash(i, 4, seed) < 0.35 ? dim : green,
  }));
  const graph = [380, 140, 494, 220];
  const meters = [[380, 240, 494, 300], [380, 316, 494, 376], [380, 392, 494, 452]];
  const points = Array.from({ length: 12 }, (_, i) => 0.25 + 0.6 * (i / 11) * (0.6 + 0.4 * hash(i, 9, seed)));
  return paint((x, y) => {
    const scan = y % 3 === 0 ? 0.85 : 1;
    let color: Rgb = [0.02 + 0.015 * (y / SIZE), 0.04 + 0.02 * (y / SIZE), 0.09];
    const set = (c: Rgb, k = 1) => { color = [c[0] * k, c[1] * k, c[2] * k]; };
    // A title bar and a rule under it.
    if (inside(x, y, [18, 18, 150, 34])) set(cyan, 0.9);
    else if (y === 44 && x > 18 && x < 494) set(cyan, 0.5);
    // The file list: short dim names, one picked out.
    else if (x >= 18 && x < 130 && y >= 60 && y < 480) {
      const row = Math.floor((y - 60) / LINE);
      const length = 4 + Math.floor(hash(row, 20, seed) * 14);
      const gx = Math.floor((x - 24) / GLYPH);
      const on = (y - 60) % LINE < 6 && gx >= 0 && gx < length && (x - 24) % GLYPH < 4 && hash(gx, row + 40, seed) > 0.15;
      if (row === 3 && (y - 60) % LINE < 10) set(green, 0.35);
      if (on) set(row === 3 ? green : dim, row === 3 ? 1 : 0.9);
    } else if (x === 140 && y > 52 && y < 488) set(dim, 0.6);
    // Code: a gutter of line numbers, then glyph blocks.
    else if (x >= 150 && x < 364 && y >= 60 && y < 540) {
      const row = Math.floor((y - 60) / LINE);
      const line = lines[row];
      const within = (y - 60) % LINE;
      if (line && within < 6) {
        const gutter = x < 166 && (x - 150) % GLYPH < 4 && hash(row, 30, seed) > 0.3;
        const gx = Math.floor((x - 172) / GLYPH) - line.indent;
        const word = hash(gx >> 2, row + 60, seed) > 0.2 || gx % 7 !== 3;
        if (gutter) set(dim, 0.7);
        else if (x >= 172 && gx >= 0 && gx < line.length && (x - 172) % GLYPH < 4 && word && hash(gx, row + 80, seed) > 0.08) set(line.color);
      }
    }
    // A line graph in a bordered panel.
    else if (inside(x, y, graph)) {
      if (onBorder(x, y, graph)) set(cyan, 0.7);
      else {
        const t = ((x - graph[0]!) / (graph[2]! - graph[0]!)) * (points.length - 1);
        const i = Math.min(points.length - 2, Math.floor(t));
        const v = points[i]! + (points[i + 1]! - points[i]!) * (t - i);
        const lineY = graph[3]! - 8 - v * (graph[3]! - graph[1]! - 16);
        if (Math.abs(y - lineY) < 1.5) set(green);
        else if ((x - graph[0]!) % 19 === 0 || (y - graph[1]!) % 16 === 0) set(dim, 0.35);
      }
    }
    // Meters: a bordered panel with two bars each.
    else {
      for (const [index, meter] of meters.entries()) {
        if (!inside(x, y, meter)) continue;
        if (onBorder(x, y, meter)) set(cyan, 0.7);
        else for (let bar = 0; bar < 2; bar++) {
          const top = meter[1]! + 18 + bar * 18;
          const fill = 0.3 + 0.65 * hash(index, bar + 50, seed);
          if (y >= top && y < top + 8 && x >= meter[0]! + 8 && x < meter[2]! - 8) set(x < meter[0]! + 8 + fill * (meter[2]! - meter[0]! - 16) ? cyan : dim, x < meter[0]! + 8 + fill * (meter[2]! - meter[0]! - 16) ? 0.9 : 0.3);
        }
      }
    }
    return [color[0] * scan, color[1] * scan, color[2] * scan];
  });
}

/**
 * A tower's glass face at night, flat on: eight bays by four storeys of blue-black panes between
 * mullions and floor bands, with about a fifth of the rooms lit warm or cool.
 */
function curtainWall(seed: number): Rgba {
  const bays = 8;
  const storeys = 4;
  const bay = SIZE / bays;
  const storey = SIZE / storeys;
  const band = Math.round(storey * 0.16);
  const mullion = 3;
  return paint((x, y) => {
    const b = Math.floor(x / bay);
    const s = Math.floor(y / storey);
    const inBay = x - b * bay;
    const inStorey = y - s * storey;
    if (inStorey < band) {
      // The floor band: dark metal with a faint line along it.
      const v = 0.07 + (inStorey === Math.floor(band / 2) ? 0.05 : 0) + noise(x, y, 64, seed) * 0.03;
      return [v, v * 1.04, v * 1.12];
    }
    if (inBay < mullion || inBay >= bay - mullion) {
      const v = 0.1 + noise(x, y, 64, seed + 1) * 0.03;
      return [v, v * 1.04, v * 1.1];
    }
    const room = hash(b, s, seed);
    const up = (inStorey - band) / (storey - band);
    if (room < 0.12) {
      // A lit room: warm white, brightest toward the ceiling, with a blind half down in some.
      const blind = hash(b, s, seed + 7) < 0.4 && up < 0.35 ? 0.55 : 1;
      const v = (0.78 + 0.22 * (1 - up)) * blind * (0.85 + hash(b, s, seed + 3) * 0.15);
      return [v, v * 0.86, v * 0.64];
    }
    if (room < 0.18) {
      const v = (0.55 + 0.25 * (1 - up)) * (0.8 + hash(b, s, seed + 4) * 0.2);
      return [v * 0.55, v * 0.8, v];
    }
    // Dark glass, catching a little of the sky and the city near its top.
    const sheen = 0.035 + 0.05 * (1 - up) * (0.6 + noise(x, y, 128, seed + 2) * 0.4);
    return [sheen * 0.7, sheen * 0.9, sheen * 1.5 + 0.02];
  });
}

/** Black terrazzo: white, grey and gold chips set in dark stone, in square tiles with fine joints. */
function terrazzo(seed: number): Rgba {
  const tiles = 4;
  const tile = SIZE / tiles;
  const cell = 9;
  return paint((x, y) => {
    const jx = x % tile;
    const jy = y % tile;
    if (jx < 1 || jy < 1) return [0.3, 0.3, 0.31];
    // Chips: one round stone in some cells of a fine grid, at a random place and size.
    const cx = Math.floor(x / cell);
    const cy = Math.floor(y / cell);
    for (let dy = -1; dy <= 1; dy++) {
      for (let dx = -1; dx <= 1; dx++) {
        const gx = cx + dx;
        const gy = cy + dy;
        const kind = hash(gx, gy, seed);
        if (kind > 0.42) continue;
        const px = (gx + hash(gx, gy, seed + 1)) * cell;
        const py = (gy + hash(gx, gy, seed + 2)) * cell;
        const r = 1.5 + hash(gx, gy, seed + 3) * 4.5;
        const wx = Math.min(Math.abs(x - px), SIZE - Math.abs(x - px));
        const wy = Math.min(Math.abs(y - py), SIZE - Math.abs(y - py));
        if (wx * wx * 1.3 + wy * wy < r * r) {
          if (kind < 0.07) return [0.78, 0.6, 0.28];
          const v = kind < 0.25 ? 0.82 + hash(gx, gy, seed + 4) * 0.12 : 0.42 + hash(gx, gy, seed + 5) * 0.15;
          return [v, v, v * 1.02];
        }
      }
    }
    const v = 0.06 + noise(x, y, 64, seed + 9) * 0.04 + hash(x, y, seed + 10) * 0.02;
    return [v, v, v * 1.05];
  });
}

/** Polished concrete: soft clouds of grey, small pores and a saw-cut joint across the middle each way. */
function concrete(seed: number): Rgba {
  return paint((x, y) => {
    if (x === SIZE / 2 || y === SIZE / 2) return [0.42, 0.42, 0.43];
    const cloud = fbm(x, y, 256, seed, 5);
    const pore = hash(x, y, seed + 3) > 0.996 ? -0.12 : 0;
    const v = 0.62 + (cloud - 0.5) * 0.22 + (noise(x, y, 24, seed + 5) - 0.5) * 0.04 + pore;
    return [v, v, v * 1.02];
  });
}

// --- The cottage's wood and stone

/** A wrapping distance across the picture. */
const wrapped = (d: number) => d - SIZE * Math.round(d / SIZE);

/**
 * Wood grain at a point, as a factor on the wood's tint: growth rings drawn as lines running along
 * `u`, wavering, bunched and bent round a knot or two. `u` is in pixels along the grain and wraps
 * at the picture's size; `v` is across it; `id` picks a piece of wood.
 */
function woodGrain(u: number, v: number, id: number, seed: number, knots = 1.2): number {
  const s = seed + id * 101;
  let w = v + (fbm(u, v + id * 37, 6, s, 3) - 0.5) * 36 + (noise(u, v, 2, s + 1) - 0.5) * 30;
  let core = Infinity;
  const count = Math.floor(knots + hash(id, 11, seed));
  for (let k = 0; k < count; k++) {
    const ku = hash(id, 12 + k, seed) * SIZE;
    const kv = (hash(id, 14 + k, seed) - 0.5) * 30;
    const r = 3 + hash(id, 16 + k, seed) * 5;
    const du = wrapped(u - ku) / 2.4;
    const d = Math.hypot(du, v - kv);
    // The rings swell round the knot, so the lines near it bow out.
    w += Math.sign(v - kv || 1) * r * 2.2 * Math.exp(-((d / (r * 2.6)) ** 2));
    core = Math.min(core, d / r);
  }
  const spacing = 6 + noise(u, v + id * 53, 3, s + 2) * 5;
  const line = ((w / spacing) % 1 + 1) % 1;
  const late = ease(0.62, 0.9, line) * (1 - ease(0.93, 1, line));
  const fibre = (hash(Math.floor(v * 2), Math.floor(u / 16) % (SIZE / 16), s + 3) - 0.5) * 0.06;
  let f = 1.06 - late * 0.26 + fibre + (fbm(u, v + id * 71, 4, s + 4, 3) - 0.5) * 0.16;
  if (core < 1) f *= 0.42 + 0.3 * core + 0.12 * Math.sin(core * 14);
  else if (core < 1.35) f *= 0.82;
  return f;
}

/** Stone at a point, as a factor on its tint: cloudy, speckled and with the odd spot of lichen. */
function stoneGrain(x: number, y: number, seed: number): { f: number; lichen: number } {
  const cloud = fbm(x, y, 16, seed, 5);
  const speck = hash(x, y, seed + 5);
  let f = 0.86 + (cloud - 0.5) * 0.36 + (noise(x, y, 128, seed + 6) - 0.5) * 0.12;
  if (speck > 0.985) f += 0.14;
  else if (speck < 0.02) f -= 0.16;
  const lichen = Math.max(0, fbm(x, y, 24, seed + 7, 3) - 0.66) * 5;
  return { f, lichen };
}

/** A tint laid over grain. */
const lay = (tint: readonly number[], f: number): [number, number, number] => [tint[0]! * f, tint[1]! * (0.97 * f + 0.03), tint[2]! * (0.93 * f + 0.07)];
const shadeBy = (rgb: readonly number[], k: number): [number, number, number] => [rgb[0]! * k, rgb[1]! * k, rgb[2]! * k];
const mix = (a: readonly number[], b: readonly number[], t: number): [number, number, number] => [0, 1, 2].map((c) => a[c]! + (b[c]! - a[c]!) * t) as [number, number, number];
const ease = (a: number, b: number, x: number) => {
  const t = Math.max(0, Math.min(1, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};

/** Board edges across the picture, of roughly equal width, the last ending where the first begins. */
function boardEdges(count: number, seed: number, wobble = 0.12): number[] {
  const edges = [0];
  for (let i = 1; i < count; i++) edges.push(Math.round((SIZE * i) / count + (hash(i, 0, seed) - 0.5) * wobble * (SIZE / count)));
  edges.push(SIZE);
  return edges;
}
/** Which board a point across the boards is on, how far into it, and how wide it is. */
function boardAt(x: number, edges: readonly number[]): { index: number; into: number; width: number } {
  for (let i = 0; i < edges.length - 1; i++) if (x >= edges[i]! && x < edges[i + 1]!) return { index: i, into: x - edges[i]!, width: edges[i + 1]! - edges[i]! };
  return { index: 0, into: 0, width: 1 };
}

/** Limewash: soft clouds of cream and pale ochre from the trowel, and faint brush marks. */
function limewash(seed: number): Rgba {
  return paint((x, y) => {
    const cloud = fbm(x, y, 6, seed, 5);
    const ochre = ease(0.45, 0.75, fbm(x, y, 3, seed + 2, 3));
    const brush = (noise(x, y, 64, seed + 4) - 0.5) * 0.03 + (noise(x, y, 160, seed + 5) - 0.5) * 0.02;
    const v = 0.9 + (cloud - 0.5) * 0.12 + brush;
    return lay(mix([0.95, 0.9, 0.8], [0.93, 0.84, 0.68], ochre * 0.6), v);
  });
}

/** Round pine logs laid horizontally, rounded by light from above, with pale chinking between them and the odd check. */
function logWall(seed: number): Rgba {
  const logs = 6;
  const h = SIZE / logs;
  return paint((x, y) => {
    const k = Math.floor(y / h);
    const t = (y - k * h) / h; // 0 at the log's top, 1 at its bottom
    const chink = 0.07 + 0.025 * (noise(x, k * 31, 40, seed + 7) - 0.5) * 2;
    const tint = mix([0.74, 0.5, 0.3], [0.84, 0.6, 0.36], hash(k, 1, seed));
    const g = woodGrain(x, (t - 0.5) * h, k, seed, 1.4);
    if (t < chink || t > 1 - chink) {
      const c = 0.86 + (fbm(x, y, 64, seed + 11, 3) - 0.5) * 0.12;
      const deep = Math.min(t, 1 - t) / chink; // darker where it meets the logs
      return shadeBy([0.92 * c, 0.88 * c, 0.78 * c], 0.72 + 0.28 * deep);
    }
    const across = ((t - chink) / (1 - 2 * chink)) * 2 - 1; // -1 top, 1 bottom
    const round = Math.sqrt(Math.max(0, 1 - across * across));
    const light = 0.3 + 0.66 * Math.pow(round, 0.7) + 0.12 * Math.max(0, -across) * round;
    let rgb = shadeBy(lay(tint, g), light);
    // A check: a thin crack along some logs.
    const checkAt = 0.35 + hash(k, 4, seed) * 0.3;
    const wobbleY = (noise(x, k * 7, 12, seed + 13) - 0.5) * 0.06;
    if (hash(k, 5, seed) > 0.4 && Math.abs(t - checkAt - wobbleY) < 0.006 && noise(x, k, 6, seed + 17) > 0.45) rgb = shadeBy(rgb, 0.5);
    return rgb;
  });
}

/** Narrow knotty pine boards standing vertically, with a V-groove at each edge. */
function pineBoards(seed: number): Rgba {
  const edges = boardEdges(9, seed, 0);
  return paint((x, y) => {
    const board = boardAt(x, edges);
    const tint = mix([0.84, 0.6, 0.35], [0.9, 0.68, 0.4], hash(board.index, 1, seed));
    const g = woodGrain(y, board.into - board.width / 2, board.index, seed, 1.6);
    let rgb = lay(tint, g);
    const edge = Math.min(board.into, board.width - board.into);
    if (edge < 3.5) rgb = shadeBy(rgb, 0.45 + 0.55 * ease(0, 3.5, edge));
    if (board.into >= 3.5 && board.into < 5) rgb = shadeBy(rgb, 1.06);
    return rgb;
  });
}

/** Wide oak planks running lengthwise, each cut across once or twice at staggered joints. */
function oakPlanks(seed: number): Rgba {
  const edges = boardEdges(6, seed);
  return paint((x, y) => {
    const board = boardAt(x, edges);
    const joints = [hash(board.index, 4, seed) * SIZE, (hash(board.index, 4, seed) * SIZE + SIZE * (0.45 + hash(board.index, 5, seed) * 0.2)) % SIZE].sort((a, b) => a - b);
    // Which of the two lengths of plank this is, so each has its own grain and tone; past the second joint is the first again.
    const piece = joints.filter((j) => y >= j).length % 2;
    const tint = mix([0.62, 0.42, 0.25], [0.74, 0.52, 0.31], hash(board.index * 3 + piece, 6, seed));
    const g = woodGrain(y, board.into - board.width / 2, board.index * 3 + piece, seed, 0.8);
    let rgb = lay(tint, g);
    rgb = shadeBy(rgb, 0.96 + (fbm(x, y, 8, seed + 19, 3) - 0.5) * 0.12);
    const edge = Math.min(board.into, board.width - board.into);
    if (edge < 2) rgb = shadeBy(rgb, 0.4 + 0.3 * edge);
    for (const j of joints) if (Math.abs(y - j) < 1.2) rgb = shadeBy(rgb, 0.45);
    return rgb;
  });
}

/** Weathered deck boards running across, with dark gaps between them and nails over the joists. */
function deckBoards(seed: number): Rgba {
  const rows = 10;
  const h = SIZE / rows;
  return paint((x, y) => {
    const k = Math.floor(y / h);
    const into = y - k * h;
    // Two joints a row, so the length of board running off one side is the one coming in at the other.
    const joints = [hash(k, 4, seed) * SIZE, (hash(k, 4, seed) * SIZE + SIZE * (0.4 + hash(k, 5, seed) * 0.2)) % SIZE].sort((a, b) => a - b);
    const piece = joints.filter((j) => x >= j).length % 2;
    const tint = mix([0.58, 0.52, 0.45], [0.7, 0.6, 0.48], hash(k * 2 + piece, 1, seed));
    const g = woodGrain(x, into - h / 2, k * 2 + piece, seed, 0.9);
    let rgb = lay(tint, g);
    if (into < 3 || into > h - 1.5) return shadeBy(rgb, 0.18);
    if (into < 5) rgb = shadeBy(rgb, 0.8);
    for (const joint of joints) if (Math.abs(x - joint) < 1.2) rgb = shadeBy(rgb, 0.35);
    // Nails in pairs over each joist, and either side of the joints.
    for (const nx of [32, 160, 288, 416, ...joints.flatMap((joint) => [joint - 6, joint + 6])]) {
      for (const ny of [h * 0.3, h * 0.72]) {
        const d = Math.hypot(((x - nx + SIZE * 1.5) % SIZE) - SIZE / 2, into - ny);
        if (d < 1.8) rgb = shadeBy(rgb, 0.4);
        else if (d < 2.6) rgb = shadeBy(rgb, 1.1);
      }
    }
    return rgb;
  });
}

/** Cedar shingles in staggered rows, each lap shadowing the row below, with moss gathered in the laps. */
function shingles(seed: number): Rgba {
  const rows = 8;
  const h = SIZE / rows;
  // Each row's joints: shingles of varied width filling the picture's width exactly.
  const rowJoints = Array.from({ length: rows }, (_, r) => {
    const joints: number[] = [];
    let at = hash(r, 9, seed) * 60;
    while (at < SIZE + 60) {
      joints.push(at % SIZE);
      at += 34 + hash(joints.length, r, seed) * 40;
    }
    return joints.sort((a, b) => a - b);
  });
  return paint((x, y) => {
    const r = Math.floor(y / h);
    const into = (y - r * h) / h; // 0 at the top of the exposed part, 1 at the butt
    const joints = rowJoints[r]!;
    let index = joints.findIndex((j) => j > x);
    if (index < 0) index = joints.length;
    const left = joints[index - 1] ?? joints[joints.length - 1]! - SIZE;
    const right = joints[index] ?? joints[0]! + SIZE;
    const id = r * 31 + index;
    const tint = mix([0.5, 0.42, 0.34], [0.66, 0.53, 0.4], hash(id, 1, seed));
    const g = woodGrain(y, x - (left + right) / 2, id, seed, 0.3);
    let rgb = lay(tint, g);
    // The lap above casts a shadow on the top of the row; the butt is a little lighter.
    rgb = shadeBy(rgb, 0.62 + 0.38 * ease(0, 0.35, into) + 0.06 * ease(0.85, 1, into));
    if (into > 0.96) rgb = shadeBy(rgb, 0.55);
    const gap = Math.min(x - left, right - x);
    if (gap < 1.4) rgb = shadeBy(rgb, 0.3);
    // Moss, in patches, thickest in the shade of the laps.
    const moss = fbm(x, y, 12, seed + 21, 4) + 0.18 * (1 - ease(0, 0.4, into)) - 0.62;
    if (moss > 0) rgb = mix(rgb, lay([0.36, 0.45, 0.2], 0.85 + (g - 1) * 0.6), Math.min(0.85, moss * 6));
    return rgb;
  });
}

/** Rounded fieldstones of grey, beige and rust, set in pale mortar, with light from above. */
function fieldstone(seed: number): Rgba {
  const cells = 6;
  const cell = SIZE / cells;
  const points: [number, number][] = [];
  for (let j = 0; j < cells; j++) for (let i = 0; i < cells; i++) points.push([(i + 0.15 + hash(i, j, seed) * 0.7) * cell, (j + 0.15 + hash(i, j, seed + 1) * 0.7) * cell]);
  const palette = [[0.62, 0.61, 0.58], [0.72, 0.66, 0.55], [0.62, 0.52, 0.44], [0.5, 0.5, 0.5], [0.7, 0.69, 0.64]];
  const wrap = (d: number) => d - SIZE * Math.round(d / SIZE);
  /** How far inside its stone a point is: from the edge shared with a neighbour, and from the stone's rounded outline. */
  const edgeDistance = (x: number, y: number): { d: number; nearest: number } => {
    let d1 = Infinity;
    let d2 = Infinity;
    let nearest = 0;
    for (let n = 0; n < points.length; n++) {
      // Stones are a little wider than tall, as they are laid.
      const d = Math.hypot(wrap(x - points[n]![0]) * 0.85, wrap(y - points[n]![1]));
      if (d < d1) {
        d2 = d1;
        d1 = d;
        nearest = n;
      } else if (d < d2) d2 = d;
    }
    const radius = cell * (0.66 + hash(nearest, 6, seed) * 0.14);
    return { d: Math.min((d2 - d1) / 2, (radius - d1) * 0.9), nearest };
  };
  return paint((x, y) => {
    const { d, nearest } = edgeDistance(x, y);
    const mortar = 5 + (noise(x, y, 48, seed + 3) - 0.5) * 4;
    const g = stoneGrain(x, y, seed + nearest * 13);
    if (d < mortar) {
      const m = 0.8 + (fbm(x, y, 96, seed + 5, 3) - 0.5) * 0.14;
      return shadeBy([0.93 * m, 0.89 * m, 0.8 * m], 0.74 + 0.26 * ease(0, mortar, d));
    }
    const tint = palette[Math.floor(hash(nearest, 4, seed) * palette.length)]!;
    // Rounded: darker toward the edge, lit from above by comparing with a point a little higher.
    const above = edgeDistance(x, y - 3).d;
    const round = 0.62 + 0.38 * ease(mortar, mortar + 16, d);
    const lit = 1 + Math.max(-0.12, Math.min(0.12, (above - d) * 0.05));
    const stone = mix(tint, [0.72, 0.74, 0.5], Math.min(0.6, g.lichen));
    return shadeBy(lay(stone, g.f), round * lit);
  });
}

export function makePattern(name: PatternName, seed: number): Rgba {
  switch (name) {
    case 'asphalt': return asphalt(seed);
    case 'setts': return setts(seed);
    case 'furrows': return furrows(seed);
    case 'granules': return granules(seed);
    case 'terminal': return terminal(seed);
    case 'curtain-wall': return curtainWall(seed);
    case 'terrazzo': return terrazzo(seed);
    case 'concrete': return concrete(seed);
    case 'log-wall': return logWall(seed);
    case 'pine-boards': return pineBoards(seed);
    case 'oak-planks': return oakPlanks(seed);
    case 'deck-boards': return deckBoards(seed);
    case 'shingles': return shingles(seed);
    case 'fieldstone': return fieldstone(seed);
    case 'limewash': return limewash(seed);
  }
}

/** The `pattern` provider: params `{ pattern }`, one of `PATTERNS`. */
export const patternProvider: GeneratorProvider = {
  id: 'pattern',
  version: '1',
  categories: ['texture'],
  async generate(request) {
    const pattern = (request.params as { pattern?: string } | undefined)?.pattern;
    if (!PATTERNS.includes(pattern as PatternName)) throw new Error(`The pattern provider takes params { pattern: ${PATTERNS.join(' | ')} }`);
    const seed = request.seed ?? 1;
    return {
      bytes: encodePng(makePattern(pattern as PatternName, seed)),
      seed,
      model: `pattern ${pattern}`,
      workflow: 'drawn in code by tools/world-patterns.ts',
      license: { name: 'Made by Yuri3DEngine (Apache-2.0)', status: 'open', allowRedistribution: true, allowCommercial: true, allowViolent: null },
    };
  },
};
