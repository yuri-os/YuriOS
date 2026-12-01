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

