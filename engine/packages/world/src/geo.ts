/**
 * Between places on the Earth and metres in a world. A world is small enough that a plane touching
 * the Earth at its origin is within centimetres of the truth across it.
 */

const A = 6378137;
const E2 = 0.00669437999014;
const RAD = Math.PI / 180;

export class LocalProjection {
  readonly lat0: number;
  readonly lon0: number;
  /** Metres per degree east and north at the origin. */
  readonly east: number;
  readonly north: number;

  constructor(lat: number, lon: number) {
    this.lat0 = lat;
    this.lon0 = lon;
    const s = Math.sin(lat * RAD);
    const w = 1 - E2 * s * s;
    const meridian = (A * (1 - E2)) / (w * Math.sqrt(w));
    const normal = A / Math.sqrt(w);
    this.east = normal * Math.cos(lat * RAD) * RAD;
    this.north = meridian * RAD;
  }

  /** `[x, z]` in metres: x east, z south. */
  toLocal(lon: number, lat: number): [number, number] {
    return [(lon - this.lon0) * this.east, -(lat - this.lat0) * this.north];
  }

  toLonLat(x: number, z: number): [number, number] {
    return [this.lon0 + x / this.east, this.lat0 - z / this.north];
  }
}

/** Web Mercator tile maths, as map tile servers number their tiles. */
export function tileOf(lon: number, lat: number, zoom: number): [number, number] {
  const n = 2 ** zoom;
  const x = ((lon + 180) / 360) * n;
  const y = ((1 - Math.log(Math.tan(lat * RAD) + 1 / Math.cos(lat * RAD)) / Math.PI) / 2) * n;
  return [x, y];
}

/** The longitude and latitude of a point on the tile grid, which may be fractional. */
export function lonLatOfTile(x: number, y: number, zoom: number): [number, number] {
  const n = 2 ** zoom;
  const lon = (x / n) * 360 - 180;
  const lat = Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n))) / RAD;
  return [lon, lat];
}
