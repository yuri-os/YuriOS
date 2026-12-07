import { deflateSync, inflateSync } from 'node:zlib';

/** An 8-bit RGBA picture, row by row from the top. */
export interface Rgba {
  width: number;
  height: number;
  data: Uint8Array;
}

export class PngError extends Error {}

const SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const MAX_PIXELS = 8192 * 8192;

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (const byte of bytes) c = CRC_TABLE[(c ^ byte) & 0xff]! ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** Reads a non-interlaced 8-bit grey, grey-alpha, RGB or RGBA PNG, which is what image generators write. */
export function decodePng(bytes: Uint8Array): Rgba {
  if (!SIGNATURE.every((value, index) => bytes[index] === value)) throw new PngError('Not a PNG');
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let width = 0;
  let height = 0;
  let colorType = -1;
  const compressed: Uint8Array[] = [];
  for (let at = 8; at + 8 <= bytes.byteLength;) {
    const length = view.getUint32(at);
    const type = String.fromCharCode(...bytes.subarray(at + 4, at + 8));
    const body = bytes.subarray(at + 8, at + 8 + length);
    if (type === 'IHDR') {
      width = view.getUint32(at + 8);
      height = view.getUint32(at + 12);
      const depth = body[8];
      colorType = body[9]!;
      if (depth !== 8) throw new PngError(`Only 8-bit PNGs are read, not ${depth}-bit`);
      if (body[12] !== 0) throw new PngError('Interlaced PNGs are not read');
      if (![0, 2, 4, 6].includes(colorType)) throw new PngError(`PNG colour type ${colorType} is not read`);
      if (width * height > MAX_PIXELS || width === 0 || height === 0) throw new PngError(`A ${width} x ${height} PNG is too large`);
    } else if (type === 'IDAT') {
      compressed.push(body);
    } else if (type === 'IEND') {
      break;
    }
    at += 12 + length;
  }
  if (colorType < 0) throw new PngError('The PNG has no header');
  const channels = ({ 0: 1, 2: 3, 4: 2, 6: 4 } as Record<number, number>)[colorType]!;
  const raw = inflateSync(Buffer.concat(compressed));
  const stride = width * channels;
  if (raw.byteLength < (stride + 1) * height) throw new PngError('The PNG ends early');
  const pixels = new Uint8Array(stride * height);
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)]!;
    const source = y * (stride + 1) + 1;
    const row = y * stride;
    for (let x = 0; x < stride; x++) {
      const value = raw[source + x]!;
      const left = x >= channels ? pixels[row + x - channels]! : 0;
      const up = y > 0 ? pixels[row - stride + x]! : 0;
      const upLeft = x >= channels && y > 0 ? pixels[row - stride + x - channels]! : 0;
      let predicted = 0;
      if (filter === 1) predicted = left;
      else if (filter === 2) predicted = up;
      else if (filter === 3) predicted = (left + up) >> 1;
      else if (filter === 4) {
        const p = left + up - upLeft;
        const pa = Math.abs(p - left);
        const pb = Math.abs(p - up);
        const pc = Math.abs(p - upLeft);
        predicted = pa <= pb && pa <= pc ? left : pb <= pc ? up : upLeft;
      } else if (filter !== 0) throw new PngError(`Unknown PNG filter ${filter}`);
      pixels[row + x] = (value + predicted) & 0xff;
    }
  }
  const data = new Uint8Array(width * height * 4);
  for (let i = 0; i < width * height; i++) {
    const s = i * channels;
    if (channels === 4) data.set(pixels.subarray(s, s + 4), i * 4);
    else if (channels === 3) data.set([pixels[s]!, pixels[s + 1]!, pixels[s + 2]!, 255], i * 4);
    else if (channels === 2) data.set([pixels[s]!, pixels[s]!, pixels[s]!, pixels[s + 1]!], i * 4);
    else data.set([pixels[s]!, pixels[s]!, pixels[s]!, 255], i * 4);
  }
  return { width, height, data };
}

/** Writes RGBA, or RGB when every pixel is opaque. The same picture always gives the same bytes. */
export function encodePng(image: Rgba): Uint8Array {
  const { width, height, data } = image;
  let opaque = true;
  for (let i = 3; i < data.length; i += 4) {
    if (data[i] !== 255) {
      opaque = false;
      break;
    }
  }
  const channels = opaque ? 3 : 4;
  const stride = width * channels;
  const raw = new Uint8Array((stride + 1) * height);
  for (let y = 0; y < height; y++) {
    const row = y * (stride + 1);
    raw[row] = 2; // "up", which suits photographs and noise well
    for (let x = 0; x < width; x++) {
      for (let c = 0; c < channels; c++) {
        const value = data[(y * width + x) * 4 + c]!;
        const above = y > 0 ? data[((y - 1) * width + x) * 4 + c]! : 0;
        raw[row + 1 + x * channels + c] = (value - above) & 0xff;
      }
    }
  }
  const chunk = (type: string, body: Uint8Array) => {
    const out = new Uint8Array(12 + body.byteLength);
    const view = new DataView(out.buffer);
    view.setUint32(0, body.byteLength);
    out.set(new TextEncoder().encode(type), 4);
    out.set(body, 8);
    view.setUint32(8 + body.byteLength, crc32(out.subarray(4, 8 + body.byteLength)));
    return out;
  };
  const header = new Uint8Array(13);
  const headerView = new DataView(header.buffer);
  headerView.setUint32(0, width);
  headerView.setUint32(4, height);
  header.set([8, opaque ? 2 : 6, 0, 0, 0], 8);
  const parts = [Uint8Array.from(SIGNATURE), chunk('IHDR', header), chunk('IDAT', new Uint8Array(deflateSync(raw, { level: 9 }))), chunk('IEND', new Uint8Array(0))];
  const out = new Uint8Array(parts.reduce((total, part) => total + part.byteLength, 0));
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += part.byteLength;
  }
  return out;
}

const smoothstep = (t: number) => {
  const x = Math.min(1, Math.max(0, t));
  return x * x * (3 - 2 * x);
};

/** Blends a picture with itself shifted by half along one axis, so its opposite edges on that axis meet. */
function wrapAxis(image: Rgba, axis: 'x' | 'y', band: number): Rgba {
  const { width, height, data } = image;
  const size = axis === 'x' ? width : height;
  const half = Math.floor(size / 2);
  const out = new Uint8Array(data.length);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const along = axis === 'x' ? x : y;
      // The original in the middle, and near the edges the shifted copy, whose edges are the original's middle.
      const keep = smoothstep(Math.min(along, size - 1 - along) / Math.max(1, band));
      const sx = axis === 'x' ? (x + half) % width : x;
      const sy = axis === 'y' ? (y + half) % height : y;
      const at = (y * width + x) * 4;
      const from = (sy * width + sx) * 4;
      for (let c = 0; c < 4; c++) out[at + c] = Math.round(data[at + c]! * keep + data[from + c]! * (1 - keep));
    }
  }
  return { width, height, data: out };
}

/**
 * Makes a picture tile without visible seams: each edge meets the opposite one exactly. A band of
 * `bandFraction` of the size on each edge is blended, so detail there can look doubled.
 */
export function makeTileable(image: Rgba, bandFraction = 0.25): Rgba {
  return wrapAxis(wrapAxis(image, 'x', image.width * bandFraction), 'y', image.height * bandFraction);
}

/**
 * Joins a picture's right edge to its left along the seam where they differ least, as image
 * quilting does, so nothing is blended and nothing looks doubled. The overlap is cut away, so the
 * result is narrower by `overlap`. The seam starts and ends at the same place, so the picture still
 * tiles the other way once that axis is done too.
 */
function quiltAxisX(image: Rgba, overlap: number): Rgba {
  const { width, height, data } = image;
  const w = Math.max(2, Math.min(Math.floor(width / 2), Math.round(overlap)));
  const base = width - w;
  const feather = 2;
  // How unlike the right band is to the left band at each row and column of the overlap. A seam on the
  // band's edge would blend nothing and leave the tile's edges unmatched, so the edges are ruled out,
  // and where seams cost the same, as across a smooth gradient, the one nearest the middle wins.
  const middle = (w - 1) / 2;
  const edgeCost = (s: number) => (s <= feather || s >= w - 1 - feather ? 1e9 : ((s - middle) / (middle || 1)) ** 2);
  const cost = new Float64Array(height * w);
  for (let y = 0; y < height; y++) {
    for (let s = 0; s < w; s++) {
      const a = (y * width + base + s) * 4;
      const b = (y * width + s) * 4;
      let sum = 0;
      for (let c = 0; c < 3; c++) {
        const d = data[a + c]! - data[b + c]!;
        sum += d * d;
      }
      cost[y * w + s] = sum + edgeCost(s);
    }
  }
  // The cheapest path down the overlap that moves at most one column a row and ends where it began.
  const total = new Float64Array(height * w);
  const from = new Int16Array(height * w);
  let best = Infinity;
  let bestPath: Int16Array | null = null;
  const stride = Math.max(1, Math.floor(w / 48));
  for (let start = 0; start < w; start += stride) {
    total.fill(Infinity);
    total[start] = cost[start]!;
    for (let y = 1; y < height; y++) {
      for (let s = 0; s < w; s++) {
        let pick = -1;
        let low = Infinity;
        for (let d = -1; d <= 1; d++) {
          const p = s + d;
          if (p < 0 || p >= w) continue;
          const v = total[(y - 1) * w + p]!;
          if (v < low) {
            low = v;
            pick = p;
          }
        }
        if (pick < 0 || low === Infinity) continue;
        total[y * w + s] = low + cost[y * w + s]!;
        from[y * w + s] = pick;
      }
    }
    let end = -1;
    let low = Infinity;
    for (let s = Math.max(0, start - 1); s <= Math.min(w - 1, start + 1); s++) {
      if (total[(height - 1) * w + s]! < low) {
        low = total[(height - 1) * w + s]!;
        end = s;
      }
    }
    if (end < 0 || low >= best) continue;
    best = low;
    const path = new Int16Array(height);
    let s = end;
    for (let y = height - 1; y >= 0; y--) {
      path[y] = s;
      s = from[y * w + s]!;
    }
    bestPath = path;
  }
  const path = bestPath ?? new Int16Array(height).fill(Math.floor(w / 2));
  const out = new Uint8Array(base * height * 4);
  for (let y = 0; y < height; y++) {
    const seam = path[y]!;
    for (let x = 0; x < base; x++) {
      const at = (y * base + x) * 4;
      const own = (y * width + x) * 4;
      if (x >= w) {
        for (let c = 0; c < 4; c++) out[at + c] = data[own + c]!;
        continue;
      }
      // Left of the seam the next tile's right band shows, right of it this one's left band, with a soft step a few pixels wide.
      const right = (y * width + base + x) * 4;
      const t = smoothstep((x - seam + feather) / (2 * feather));
      for (let c = 0; c < 4; c++) out[at + c] = Math.round(data[right + c]! * (1 - t) + data[own + c]! * t);
    }
  }
  return { width: base, height, data: out };
}

function transpose(image: Rgba): Rgba {
  const { width, height, data } = image;
  const out = new Uint8Array(data.length);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) for (let c = 0; c < 4; c++) out[(x * height + y) * 4 + c] = data[(y * width + x) * 4 + c]!;
  return { width: height, height: width, data: out };
}

/** Resamples a picture to a size by averaging the area each new pixel covers. Wraps at the edges, so a tiling picture keeps tiling. */
export function resampleTo(image: Rgba, width: number, height: number): Rgba {
  const out = new Uint8Array(width * height * 4);
  const sx = image.width / width;
  const sy = image.height / height;
  for (let y = 0; y < height; y++) {
    const y0 = y * sy;
    const y1 = y0 + sy;
    for (let x = 0; x < width; x++) {
      const x0 = x * sx;
      const x1 = x0 + sx;
      const sum = [0, 0, 0, 0];
      let weight = 0;
      for (let py = Math.floor(y0); py < Math.ceil(y1); py++) {
        const wy = Math.min(y1, py + 1) - Math.max(y0, py);
        for (let px = Math.floor(x0); px < Math.ceil(x1); px++) {
          const wx = Math.min(x1, px + 1) - Math.max(x0, px);
          const at = ((py % image.height) * image.width + (px % image.width)) * 4;
          for (let c = 0; c < 4; c++) sum[c]! += image.data[at + c]! * wx * wy;
          weight += wx * wy;
        }
      }
      for (let c = 0; c < 4; c++) out[(y * width + x) * 4 + c] = Math.round(sum[c]! / weight);
    }
  }
  return { width, height, data: out };
}

/**
 * Makes a picture tile by cutting its opposite edges together along the seams where they differ
 * least, rather than blending them, so detail near the edges is never doubled. A share
 * `overlapFraction` of each side is used up finding the seam; the result is resampled to `size`.
 */
export function quiltTileable(image: Rgba, size: number, overlapFraction = 0.2): Rgba {
  const across = quiltAxisX(image, image.width * overlapFraction);
  const both = transpose(quiltAxisX(transpose(across), image.height * overlapFraction));
  return resampleTo(both, size, size);
}

/** Halves a picture until neither side is over `largest`, averaging each 2 x 2 block, which keeps a tiling picture tiling. */
export function shrinkTo(image: Rgba, largest: number): Rgba {
  let current = image;
  while ((current.width > largest || current.height > largest) && current.width % 2 === 0 && current.height % 2 === 0) {
    const width = current.width / 2;
    const height = current.height / 2;
    const data = new Uint8Array(width * height * 4);
    const source = current;
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        for (let c = 0; c < 4; c++) {
          const at = (row: number, column: number) => source.data[(row * source.width + column) * 4 + c]!;
          data[(y * width + x) * 4 + c] = Math.round((at(2 * y, 2 * x) + at(2 * y, 2 * x + 1) + at(2 * y + 1, 2 * x) + at(2 * y + 1, 2 * x + 1)) / 4);
        }
      }
    }
    current = { width, height, data };
  }
  return current;
}

