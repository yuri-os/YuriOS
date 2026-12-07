import type { WorldFile } from '@yuri3d/schema';

/**
 * The ground's height everywhere in a world, from the grid in `terrain.bin`. Between grid points it
 * is the same two triangles per cell that the view draws and the physics collides with, so a foot
 * planted by the simulation sits on the drawn ground.
 */
export class Heightfield {
  readonly originX: number;
  readonly originZ: number;
  readonly spacing: number;
  readonly columns: number;
  readonly rows: number;
  readonly heights: Float32Array;
  readonly min: number;
  readonly max: number;

  constructor(originX: number, originZ: number, spacing: number, columns: number, rows: number, heights: Float32Array) {
    if (heights.length !== columns * rows) throw new Error(`A ${columns} by ${rows} heightfield needs ${columns * rows} heights, not ${heights.length}`);
    this.originX = originX;
    this.originZ = originZ;
    this.spacing = spacing;
    this.columns = columns;
    this.rows = rows;
    this.heights = heights;
    let min = Infinity;
    let max = -Infinity;
    for (const h of heights) {
      if (h < min) min = h;
      if (h > max) max = h;
    }
    this.min = min;
    this.max = max;
  }

  /** Reads the 16-bit steps of a world's terrain file. */
  static fromWorld(world: WorldFile, bytes: Uint8Array): Heightfield {
    const { columns, rows, spacing, min, max } = world.terrain;
    if (bytes.byteLength < columns * rows * 2) throw new Error(`World ${world.id}: terrain file has ${bytes.byteLength} bytes, expected ${columns * rows * 2}`);
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const heights = new Float32Array(columns * rows);
    const step = (max - min) / 65535;
    for (let i = 0; i < heights.length; i++) heights[i] = min + view.getUint16(i * 2, true) * step;
    return new Heightfield(world.bounds.min[0], world.bounds.min[1], spacing, columns, rows, heights);
  }

  /** The 16-bit form `fromWorld` reads, and the range it was quantised to. */
  encode(): { bytes: Uint8Array; min: number; max: number } {
    const min = Math.floor(this.min * 100) / 100;
    const max = Math.max(min + 0.01, Math.ceil(this.max * 100) / 100);
    const bytes = new Uint8Array(this.heights.length * 2);
    const view = new DataView(bytes.buffer);
    for (let i = 0; i < this.heights.length; i++) view.setUint16(i * 2, Math.round(((this.heights[i]! - min) / (max - min)) * 65535), true);
    return { bytes, min, max };
  }

  get width(): number {
    return (this.columns - 1) * this.spacing;
  }

  get depth(): number {
    return (this.rows - 1) * this.spacing;
  }

  at(column: number, row: number): number {
    const c = Math.max(0, Math.min(this.columns - 1, column));
    const r = Math.max(0, Math.min(this.rows - 1, row));
    return this.heights[r * this.columns + c]!;
  }

  /** Height at a point. Outside the grid, the nearest edge's. */
  sample(x: number, z: number): number {
    const fx = Math.max(0, Math.min(this.columns - 1.000001, (x - this.originX) / this.spacing));
    const fz = Math.max(0, Math.min(this.rows - 1.000001, (z - this.originZ) / this.spacing));
    const c = Math.floor(fx);
    const r = Math.floor(fz);
    const u = fx - c;
    const v = fz - r;
    const h00 = this.at(c, r);
    const h10 = this.at(c + 1, r);
    const h01 = this.at(c, r + 1);
    const h11 = this.at(c + 1, r + 1);
    // Each cell is split along its (0,0)-(1,1) diagonal, as the meshes and the collider are.
    return u >= v ? h00 + (h10 - h00) * u + (h11 - h10) * v : h00 + (h01 - h00) * v + (h11 - h01) * u;
  }

  /** The upward unit normal at a point, from neighbouring heights. */
  normal(x: number, z: number, out: [number, number, number] = [0, 1, 0]): [number, number, number] {
    const d = this.spacing;
    const dx = this.sample(x + d, z) - this.sample(x - d, z);
    const dz = this.sample(x, z + d) - this.sample(x, z - d);
    const nx = -dx;
    const ny = 2 * d;
    const nz = -dz;
    const length = Math.hypot(nx, ny, nz);
    out[0] = nx / length;
    out[1] = ny / length;
    out[2] = nz / length;
    return out;
  }

  /** Steepness at a point, in radians from level. */
  slope(x: number, z: number): number {
    return Math.acos(Math.min(1, this.normal(x, z)[1]));
  }

  /** The heights of a rectangle of grid points, for a mesh or a collider of one part. */
  window(column0: number, row0: number, columns: number, rows: number): Float32Array {
    const out = new Float32Array(columns * rows);
    for (let r = 0; r < rows; r++) for (let c = 0; c < columns; c++) out[r * columns + c] = this.at(column0 + c, row0 + r);
    return out;
  }
}

/** The land-cover raster of a world: one class per cell. */
export class LandCover {
  readonly originX: number;
  readonly originZ: number;
  readonly cellSize: number;
  readonly columns: number;
  readonly rows: number;
  readonly data: Uint8Array;

  constructor(originX: number, originZ: number, cellSize: number, columns: number, rows: number, data: Uint8Array) {
    if (data.length < columns * rows) throw new Error(`A ${columns} by ${rows} land cover needs ${columns * rows} cells, not ${data.length}`);
    this.originX = originX;
    this.originZ = originZ;
    this.cellSize = cellSize;
    this.columns = columns;
    this.rows = rows;
    this.data = data;
  }

  static fromWorld(world: WorldFile, bytes: Uint8Array): LandCover {
    const { columns, rows, cellSize } = world.landcover;
    return new LandCover(world.bounds.min[0], world.bounds.min[1], cellSize, columns, rows, bytes);
  }

  /** The class at a point, or -1 outside the raster. */
  classAt(x: number, z: number): number {
    const column = Math.floor((x - this.originX) / this.cellSize);
    const row = Math.floor((z - this.originZ) / this.cellSize);
    if (column < 0 || row < 0 || column >= this.columns || row >= this.rows) return -1;
    return this.data[row * this.columns + column]!;
  }
}
