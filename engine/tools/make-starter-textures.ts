/**
 * Generates the starter surface textures from code, so walls and floors can be painted before any
 * texture generator is installed. Every texture tiles: its noise and pattern repeat exactly at the edges.
 * Each file gets a new hash in assets/sources.json. Run `npm run assets:import` afterwards.
 * Usage: node tools/make-starter-textures.ts <project-dir>
 */
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { deflateSync } from 'node:zlib';

const SIZE = 256;
type Rgb = [number, number, number];
type Painter = (x: number, y: number) => Rgb;

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff;
  for (const byte of bytes) crc = CRC_TABLE[(crc ^ byte) & 0xff]! ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

function chunk(type: string, data: Uint8Array): Buffer {
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const out = Buffer.alloc(body.length + 8);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE(crc32(body), body.length + 4);
  return out;
}

/** A plain RGB PNG with no metadata, so the same pixels always give the same bytes. */
export function encodePng(width: number, height: number, rgb: Uint8Array): Buffer {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8);
  const rows = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y++) rgb.subarray(y * width * 3, (y + 1) * width * 3).forEach((value, i) => (rows[y * (width * 3 + 1) + 1 + i] = value));
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', header), chunk('IDAT', deflateSync(rows, { level: 9 })), chunk('IEND', new Uint8Array())]);
}

function rng(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Smooth noise that repeats every `period` lattice cells across the texture, so it tiles. */
function tilingNoise(seed: number, period: number): (x: number, y: number) => number {
  const random = rng(seed);
  const lattice = Array.from({ length: period * period }, () => random());
  const at = (i: number, j: number) => lattice[((j % period) + period) % period * period + ((i % period) + period) % period]!;
  const smooth = (t: number) => t * t * (3 - 2 * t);
  return (x, y) => {
    const fx = (x / SIZE) * period;
    const fy = (y / SIZE) * period;
    const i = Math.floor(fx);
    const j = Math.floor(fy);
    const u = smooth(fx - i);
    const v = smooth(fy - j);
    const top = at(i, j) * (1 - u) + at(i + 1, j) * u;
    const bottom = at(i, j + 1) * (1 - u) + at(i + 1, j + 1) * u;
    return top * (1 - v) + bottom * v;
  };
}

const shade = (color: Rgb, amount: number): Rgb => color.map((channel) => Math.max(0, Math.min(255, Math.round(channel * amount)))) as Rgb;

const plaster = (): Painter => {
  const broad = tilingNoise(11, 4);
  const fine = tilingNoise(12, 32);
  return (x, y) => shade([236, 228, 212], 0.93 + broad(x, y) * 0.06 + fine(x, y) * 0.04);
};

/** Four planks across, each with its own tone and a staggered joint. */
const woodFloor = (): Painter => {
  const grain = tilingNoise(21, 64);
  const streak = tilingNoise(22, 8);
  const random = rng(23);
  const planks = Array.from({ length: 4 }, () => ({ tone: 0.86 + random() * 0.2, joint: Math.floor(random() * SIZE) }));
  return (x, y) => {
    const plank = planks[Math.floor(x / 64)]!;
    const edge = x % 64 < 2 || (y - plank.joint + SIZE) % SIZE < 2;
    if (edge) return [92, 64, 42];
    const wave = Math.sin((x * 0.9 + streak(x, y) * 40) * 0.6) * 0.04;
    return shade([170, 122, 80], plank.tone + wave + grain(x * 0.25, y) * 0.08);
  };
};

/** Eight courses of four bricks, every other course offset by half a brick. */
const brick = (): Painter => {
  const fine = tilingNoise(31, 32);
  const random = rng(32);
  const tones = Array.from({ length: 8 * 4 }, () => 0.85 + random() * 0.25);
  return (x, y) => {
    const course = Math.floor(y / 32);
    const shifted = (x + (course % 2) * 32) % SIZE;
    const mortar = y % 32 < 3 || shifted % 64 < 3;
    if (mortar) return shade([196, 188, 176], 0.95 + fine(x, y) * 0.08);
    return shade([162, 82, 60], tones[course * 4 + Math.floor(shifted / 64)]! + fine(x, y) * 0.12 - 0.06);
  };
};

/** Four by four square tiles with grout. */
const tiles = (): Painter => {
  const fine = tilingNoise(41, 16);
  return (x, y) => {
    if (x % 64 < 3 || y % 64 < 3) return [150, 146, 138];
    return shade([226, 222, 214], 0.96 + fine(x, y) * 0.06);
  };
};

const stripes = (): Painter => {
  const fine = tilingNoise(51, 32);
  return (x, y) => shade(Math.floor(x / 16) % 2 === 0 ? [214, 222, 206] : [196, 210, 190], 0.97 + fine(x, y) * 0.05);
};

/** The texture, the size in metres one copy covers, and the library entry that uses it. */
const TEXTURES: Record<string, { paint: () => Painter; tileSize: number; name: string; roughness: number }> = {
  plaster: { paint: plaster, tileSize: 2, name: 'Plaster', roughness: 0.95 },
  'wood-floor': { paint: woodFloor, tileSize: 1, name: 'Wooden floor', roughness: 0.7 },
  brick: { paint: brick, tileSize: 0.6, name: 'Brick', roughness: 0.9 },
  tiles: { paint: tiles, tileSize: 1.2, name: 'Tiles', roughness: 0.4 },
  wallpaper: { paint: stripes, tileSize: 0.5, name: 'Striped wallpaper', roughness: 0.85 },
};

export function buildTexture(name: string): Buffer {
  const painter = TEXTURES[name]!.paint();
  const rgb = new Uint8Array(SIZE * SIZE * 3);
  for (let y = 0; y < SIZE; y++) {
    for (let x = 0; x < SIZE; x++) rgb.set(painter(x, y), (y * SIZE + x) * 3);
  }
  return encodePng(SIZE, SIZE, rgb);
}

/** Library entries for these textures, keyed as a project's `materials` are. */
export function starterMaterials(): Record<string, { name: string; color: string; texture: string; tileSize: number; roughness: number }> {
  return Object.fromEntries(Object.entries(TEXTURES).map(([id, texture]) => [id, { name: texture.name, color: '#ffffff', texture: `texture.${id}`, tileSize: texture.tileSize, roughness: texture.roughness }]));
}

const LICENSE = { name: 'Apache-2.0', url: 'https://www.apache.org/licenses/LICENSE-2.0', credit: 'The Yuri3DEngine contributors', status: 'terms', allowRedistribution: true, allowCommercial: true, allowViolent: true };

if (import.meta.filename === process.argv[1]) {
  const projectDir = process.argv[2];
  if (!projectDir) {
    console.error('Usage: node tools/make-starter-textures.ts <project-dir>');
    process.exit(2);
  }
  const assetsDir = resolve(projectDir, 'assets');
  await mkdir(resolve(assetsDir, 'runtime/textures'), { recursive: true });
  const sourcesPath = resolve(assetsDir, 'sources.json');
  const sources = (JSON.parse(await readFile(sourcesPath, 'utf8')) as { id: string }[]).filter((source) => !source.id.startsWith('texture.'));
  for (const name of Object.keys(TEXTURES)) {
    const file = `runtime/textures/${name}.png`;
    const bytes = buildTexture(name);
    await writeFile(resolve(assetsDir, file), bytes);
    sources.push({ id: `texture.${name}`, kind: 'image', file, sha256: createHash('sha256').update(bytes).digest('hex'), source: 'Generated by tools/make-starter-textures.ts', license: LICENSE } as { id: string });
  }
  await writeFile(sourcesPath, `${JSON.stringify(sources, null, 2)}\n`);
  console.log(`Wrote ${Object.keys(TEXTURES).length} textures`);
}
