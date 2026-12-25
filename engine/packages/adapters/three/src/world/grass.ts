import * as THREE from 'three';
import { grassDensity, grassLength, insidePolygon, insideRing, type WorldModel } from '@yuri3d/world';
import { NOISE_GLSL, THROUGH_GLSL, type WorldUniforms } from './materials.ts';
import { NO_GRASS } from './meshes.ts';

/**
 * Authored floor or solid-box footprint that should keep 3D grass from poking through ground-level
 * interiors and paved plazas, without wiping out surrounding parkland inside `scene.world.clear`.
 */
export type GrassFootprint =
  | { kind: 'box'; minX: number; maxX: number; minZ: number; maxZ: number; minY: number; maxY: number }
  | { kind: 'poly'; points: number[]; minX: number; maxX: number; minZ: number; maxZ: number; y: number };

/**
 * Grass and the near ground's maps. Clumps of blades are spread over a square around the camera, each
 * wrapping to stay within it as the camera moves, so a blade stays put on the ground. Where they grow
 * and how high the ground is come from small maps of the area round the camera, made again as it moves;
 * rain uses the same area's map of roofs to stop at them.
 */

/** The near maps: half-metre cells, this many a side. */
const MAP_CELLS = 256;
const MAP_CELL = 0.5;
const COVER_CELLS = 128;
const COVER_CELL = 1;

export class NearMaps {
  readonly height: THREE.DataTexture;
  readonly density: THREE.DataTexture;
  /** How long the blades grow in each cell, 0 to 1: short on a mown lawn. */
  readonly length: THREE.DataTexture;
  readonly cover: THREE.DataTexture;
  /** x0, z0 of the height and density maps, and their cell size. */
  readonly info = { value: new THREE.Vector3() };
  readonly coverInfo = { value: new THREE.Vector3() };
  private readonly world: WorldModel;
  private readonly exclusions: readonly GrassFootprint[];
  private centreX = Infinity;
  private centreZ = Infinity;
  /** A rebuild under way, a few rows a frame into spare arrays, shown when it is done. */
  private job: { cx: number; cz: number; row: number; heights: Float32Array; density: Uint8Array; length: Uint8Array } | null = null;

  constructor(world: WorldModel, exclusions: readonly GrassFootprint[] = []) {
    this.world = world;
    this.exclusions = exclusions;
    this.height = new THREE.DataTexture(new Float32Array(MAP_CELLS * MAP_CELLS), MAP_CELLS, MAP_CELLS, THREE.RedFormat, THREE.FloatType);
    this.density = new THREE.DataTexture(new Uint8Array(MAP_CELLS * MAP_CELLS), MAP_CELLS, MAP_CELLS, THREE.RedFormat, THREE.UnsignedByteType);
    this.density.magFilter = THREE.LinearFilter;
    this.density.minFilter = THREE.LinearFilter;
    this.length = new THREE.DataTexture(new Uint8Array(MAP_CELLS * MAP_CELLS).fill(255), MAP_CELLS, MAP_CELLS, THREE.RedFormat, THREE.UnsignedByteType);
    this.length.magFilter = THREE.LinearFilter;
    this.length.minFilter = THREE.LinearFilter;
    this.cover = new THREE.DataTexture(new Float32Array(COVER_CELLS * COVER_CELLS), COVER_CELLS, COVER_CELLS, THREE.RedFormat, THREE.FloatType);
  }

  private dirty = false;
  private cooked = new Map<string, Uint8Array>();
  revision = 0;

  install(cx: number, cz: number, grass: Uint8Array): void {
    this.cooked.set(`${cx}_${cz}`, grass.slice());
    this.chunkArrived(this.world.chunkBounds(cx,cz));
  }

  chunkArrived(b: { x0: number; z0: number; x1: number; z1: number }): void {
    const x = this.job?.cx ?? this.centreX, z = this.job?.cz ?? this.centreZ;
    const reach = MAP_CELLS * MAP_CELL / 2 + this.world.chunkSize;
    if (x + reach >= b.x0 && x - reach <= b.x1 && z + reach >= b.z0 && z - reach <= b.z1) this.dirty = true;
  }

  /**
   * Moves the maps with the camera. Making them again takes a share of a frame for several frames,
   * because all at once it would be a visible stall; the old maps still cover the grass meanwhile.
   * The first time it finishes at once. Returns whether new maps were shown.
   */
  update(x: number, z: number, rowsPerFrame = 24, deferFirst = false): boolean {
    const snap = 16;
    const cx = Math.round(x / snap) * snap;
    const cz = Math.round(z / snap) * snap;
    if (!this.dirty && !this.job && cx === this.centreX && cz === this.centreZ) return false;
    if (!this.job || this.job.cx !== cx || this.job.cz !== cz) {
      // A job for a place already left is started again for the new one.
      this.dirty = false;
      this.job = { cx, cz, row: 0, heights: new Float32Array(MAP_CELLS * MAP_CELLS), density: new Uint8Array(MAP_CELLS * MAP_CELLS), length: new Uint8Array(MAP_CELLS * MAP_CELLS).fill(255) };
    }
    const job = this.job;
    const first = this.centreX === Infinity && !deferFirst;
    const x0 = cx - (MAP_CELLS * MAP_CELL) / 2;
    const z0 = cz - (MAP_CELLS * MAP_CELL) / 2;
    const { terrain, land } = this.world;
    const end = first ? MAP_CELLS : Math.min(MAP_CELLS, job.row + rowsPerFrame);
    const pad = 0.6;
    const exclusions = this.exclusions.filter(fp => fp.maxX + pad >= x0 && fp.minX - pad <= x0 + MAP_CELLS*MAP_CELL
      && fp.maxZ + pad >= z0 && fp.minZ - pad <= z0 + MAP_CELLS*MAP_CELL);
    let tileX = NaN, tileZ = NaN, densityTile: Uint8Array | undefined;
    const {chunkSize, file: {bounds}} = this.world;
    const isExcluded = (px: number, pz: number, h: number): boolean => {
      for (const fp of exclusions) {
        if (px < fp.minX - pad || px > fp.maxX + pad || pz < fp.minZ - pad || pz > fp.maxZ + pad) continue;
        if (fp.kind === 'box') {
          if (h >= fp.minY - 3.0 && h <= fp.maxY + 1.0) return true;
        } else if (h >= fp.y - 3.0 && h <= fp.y + 1.5) {
          if (
            insidePolygon(px, pz, fp.points) ||
            insidePolygon(px + pad, pz, fp.points) ||
            insidePolygon(px - pad, pz, fp.points) ||
            insidePolygon(px, pz + pad, fp.points) ||
            insidePolygon(px, pz - pad, fp.points)
          ) return true;
        }
      }
      return false;
    };
    for (let r = job.row; r < end; r++) for (let c = 0; c < MAP_CELLS; c++) {
      const px = x0 + (c + 0.5) * MAP_CELL;
      const pz = z0 + (r + 0.5) * MAP_CELL;
      const i = r * MAP_CELLS + c;
      const h = terrain.sample(px, pz);
      job.heights[i] = h;
      if (exclusions.length && isExcluded(px, pz, h)) {
        job.density[i] = 0;
        continue;
      }
      const cls = land.classAt(px, pz);
      if (cls < 0 || NO_GRASS.has(cls)) {
        job.density[i] = 0;
        continue;
      }
      const gx = (px-bounds.min[0])/chunkSize, gz = (pz-bounds.min[1])/chunkSize;
      const tx = Math.floor(gx), tz = Math.floor(gz);
      if (tx !== tileX || tz !== tileZ) {
        densityTile = this.cooked.get(`${tx}_${tz}`);
        tileX = tx; tileZ = tz;
      }
      const density = densityTile?.[Math.floor((gz-tz)*64)*64 + Math.floor((gx-tx)*64)]
        ?? Math.round(255 * grassDensity(cls) * (terrain.slope(px, pz) > 0.8 ? 0.2 : 1));
      if (!density || this.world.buildingAt(px, pz)) {
        job.density[i] = 0;
        continue;
      }
      job.density[i] = density;
      job.length[i] = Math.round(255 * grassLength(cls));
    }
    job.row = end;
    if (job.row < MAP_CELLS) return false;
    this.job = null;
    this.centreX = cx;
    this.centreZ = cz;
    this.height.image.data = job.heights;
    this.density.image.data = job.density;
    this.length.image.data = job.length;
    this.info.value.set(x0, z0, MAP_CELL);
    this.height.needsUpdate = true;
    this.density.needsUpdate = true;
    this.length.needsUpdate = true;
    this.revision++;
    this.makeCover(cx, cz);
    return true;
  }

  /** What is over each metre: the tops of roofs, for rain and snow to stop at. */
  private makeCover(cx: number, cz: number): void {
    const cover = this.cover.image.data as Float32Array;
    const cx0 = cx - (COVER_CELLS * COVER_CELL) / 2;
    const cz0 = cz - (COVER_CELLS * COVER_CELL) / 2;
    cover.fill(-1e4);
    for (const building of this.world.buildingsNear(cx, cz, (COVER_CELLS * COVER_CELL) / 2)) {
      const layout = this.world.layout(building);
      const top = layout.roof.kind === 'flat' ? layout.wallTop : layout.roof.ridge;
      const ring = layout.outer[0]!;
      let minX = Infinity;
      let minZ = Infinity;
      let maxX = -Infinity;
      let maxZ = -Infinity;
      for (let i = 0; i < ring.length; i += 2) {
        minX = Math.min(minX, ring[i]!);
        maxX = Math.max(maxX, ring[i]!);
        minZ = Math.min(minZ, ring[i + 1]!);
        maxZ = Math.max(maxZ, ring[i + 1]!);
      }
      const c0 = Math.max(0, Math.floor((minX - cx0) / COVER_CELL));
      const c1 = Math.min(COVER_CELLS - 1, Math.floor((maxX - cx0) / COVER_CELL));
      const r0 = Math.max(0, Math.floor((minZ - cz0) / COVER_CELL));
      const r1 = Math.min(COVER_CELLS - 1, Math.floor((maxZ - cz0) / COVER_CELL));
      for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) {
        if (!insideRing(cx0 + (c + 0.5) * COVER_CELL, cz0 + (r + 0.5) * COVER_CELL, ring)) continue;
        const i = r * COVER_CELLS + c;
        cover[i] = Math.max(cover[i]!, top);
      }
    }
    this.coverInfo.value.set(cx0, cz0, COVER_CELL);
    this.cover.needsUpdate = true;
  }

  dispose(): void {
    this.height.dispose();
    this.density.dispose();
    this.length.dispose();
    this.cover.dispose();
  }
}

/** Reads the near height map between its cells. */
export const NEAR_HEIGHT_GLSL = /* glsl */ `
uniform sampler2D uNearHeight;
uniform vec3 uNearInfo;
float yNearHeight(vec2 p) {
  vec2 cell = (p - uNearInfo.xy) / uNearInfo.z - 0.5;
  ivec2 b = ivec2(floor(cell));
  vec2 f = fract(cell);
  ivec2 size = textureSize(uNearHeight, 0) - 1;
  float h00 = texelFetch(uNearHeight, clamp(b, ivec2(0), size), 0).r;
  float h10 = texelFetch(uNearHeight, clamp(b + ivec2(1, 0), ivec2(0), size), 0).r;
  float h01 = texelFetch(uNearHeight, clamp(b + ivec2(0, 1), ivec2(0), size), 0).r;
  float h11 = texelFetch(uNearHeight, clamp(b + ivec2(1, 1), ivec2(0), size), 0).r;
  return mix(mix(h00, h10, f.x), mix(h01, h11, f.x), f.y);
}
`;

const BLADES = 9;

/** One clump: nine blades of varied height and lean, each a tapered strip bending as it rises. */
function clumpGeometry(): THREE.BufferGeometry {
  const positions: number[] = [];
  const normals: number[] = [];
  const heights: number[] = [];
  const index: number[] = [];
  const segments = 3;
  const random = (() => {
    let s = 9;
    return () => ((s = (s * 16807) % 2147483647) / 2147483647);
  })();
  for (let blade = 0; blade < BLADES; blade++) {
    const angle = (blade / BLADES) * Math.PI * 2 + (random() - 0.5) * 0.55;
    const ox = (random() - 0.5) * 0.3;
    const oz = (random() - 0.5) * 0.3;
    const lean = 0.05 + random() * 0.2;
    const bladeHeight = 0.5 + random() * 0.5;
    const c = Math.cos(angle);
    const s = Math.sin(angle);
    const base = positions.length / 3;
    for (let k = 0; k <= segments; k++) {
      const t = k / segments;
      const width = 0.0125 * (1 - t * t * 0.92);
      const forward = lean * t * t;
      for (const side of [-1, 1]) {
        positions.push(ox + c * width * side - s * forward, t * bladeHeight, oz + s * width * side + c * forward);
        normals.push(-s * 0.22, 1, c * 0.22);
        heights.push(t);
      }
    }
    for (let k = 0; k < segments; k++) {
      const i = base + k * 2;
      index.push(i, i + 1, i + 3, i, i + 3, i + 2);
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
  geometry.setAttribute('bladeT', new THREE.Float32BufferAttribute(heights, 1));
  geometry.setIndex(index);
  return geometry;
}

export class GrassLayer {
  readonly mesh: THREE.Mesh;
  private readonly player = { value: new THREE.Vector3(0, -1e4, 0) };
  private readonly centre = { value: new THREE.Vector2() };

  private readonly maps: NearMaps;
  private readonly offsets: Float32Array;
  private readonly span: number;
  private revision = -1;

  constructor(uniforms: WorldUniforms, maps: NearMaps, radius: number, spacing: number) {
    this.maps = maps;
    // The density map snaps every 16 metres. Cover the extra half-step on each edge.
    const span = this.span = radius * 2 + 16;
    const per = Math.floor(span / spacing);
    const count = per * per;
    const offsets = this.offsets = new Float32Array(count * 4);
    let seed = 1234;
    const random = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    for (let r = 0; r < per; r++) for (let c = 0; c < per; c++) {
      const i = (r * per + c) * 4;
      offsets[i] = (c + random()) * spacing;
      offsets[i + 1] = (r + random()) * spacing;
      offsets[i + 2] = random();
      offsets[i + 3] = random();
    }
    const base = clumpGeometry();
    const geometry = new THREE.InstancedBufferGeometry();
    geometry.index = base.index;
    for (const [name, attribute] of Object.entries(base.attributes)) geometry.setAttribute(name, attribute);
    geometry.setAttribute('aOffset', new THREE.InstancedBufferAttribute(new Float32Array(offsets.length), 4).setUsage(THREE.DynamicDrawUsage));
    geometry.instanceCount = 0;
    const material = new THREE.MeshStandardMaterial({ roughness: 0.85, side: THREE.DoubleSide });
    const extra = {
      uNearHeight: { value: maps.height },
      uNearDensity: { value: maps.density },
      uNearLength: { value: maps.length },
      uNearInfo: maps.info,
      uSpan: { value: span },
      uRadius: { value: radius },
      uPlayer: this.player,
      uCentre: this.centre,
    };
    material.onBeforeCompile = (shader) => {
      Object.assign(shader.uniforms, extra, { uWind: uniforms.uWind, uWeather: uniforms.uWeather, uSunDir: uniforms.uSunDir, uSunLight: uniforms.uSunLight });
      shader.vertexShader = shader.vertexShader
        .replace('#include <common>', `#include <common>
attribute vec4 aOffset;
attribute float bladeT;
uniform sampler2D uNearDensity;
uniform sampler2D uNearLength;
uniform float uSpan;
uniform float uRadius;
uniform vec3 uPlayer;
uniform vec2 uCentre;
uniform vec2 uWind;
uniform vec4 uWeather;
varying float vBladeT;
varying float vShade;
varying float vGust;
varying float vFlower;
${NOISE_GLSL}
${NEAR_HEIGHT_GLSL}`)
        .replace('#include <begin_vertex>', `#include <begin_vertex>
{
  vec2 world = aOffset.xy;
  float d = length(world - uCentre);
  vec2 dc = (world - uNearInfo.xy) / (uNearInfo.z * vec2(textureSize(uNearDensity, 0)));
  float density = texture(uNearDensity, dc).r;
  // Thinner far out, and gone at the edge, so its end is never a line.
  float keep = density * (1.0 - smoothstep(uRadius * 0.55, uRadius * 0.98, d) * 0.85);
  float grow = step(aOffset.z, keep);
  float tall = (0.24 + 0.44 * aOffset.w) * (0.62 + 0.78 * yNoise(world * 0.14)) * (1.0 - uWeather.y * 0.7) * mix(0.65, 1.0, density) * texture(uNearLength, dc).r;
  float shrink = smoothstep(uRadius, uRadius * 0.72, d);
  float scale = grow * shrink;
  float yaw = aOffset.z * 40.0;
  float cy = cos(yaw); float sy = sin(yaw);
  vec3 p = vec3(cy * transformed.x + sy * transformed.z, transformed.y * tall, -sy * transformed.x + cy * transformed.z) * vec3(scale * (0.95 + aOffset.w * 0.85), scale, scale * (0.95 + aOffset.w * 0.85));
  float t = bladeT;
  float wave = yNoise(world * 0.065 - uWind * uWeather.w * 0.09);
  float gust = wave * 0.85 + 0.15;
  vec2 bend = uWind * 0.036 * gust * t * t + vec2(sin(uWeather.w * 2.4 + world.x * 0.9), cos(uWeather.w * 2.1 + world.y * 0.9)) * 0.018 * t;
  vec2 away = world - uPlayer.xz;
  float near = 1.0 - smoothstep(0.2, 0.95, length(away));
  float groundY = yNearHeight(world);
  bend += normalize(away + 1e-4) * near * 0.38 * t * step(abs(uPlayer.y - groundY), 1.5);
  p.xz += bend * scale;
  p.y -= dot(bend, bend) * 0.5 * t;
  transformed = p + vec3(world.x, groundY, world.y);
  vBladeT = t;
  vShade = yNoise(world * 0.25) * 0.6 + aOffset.w * 0.4;
  vGust = wave;
  vFlower = step(0.955, yHash(floor(world * 1.4))) * step(0.8, density);
}`);
      shader.fragmentShader = shader.fragmentShader
        .replace('#include <common>', '#include <common>\nvarying float vBladeT;\nvarying float vShade;\nvarying float vGust;\nvarying float vFlower;\nuniform vec4 uWeather;\n' + THROUGH_GLSL)
        .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\ntotalEmissiveRadiance += yThrough(diffuseColor.rgb, -vViewPosition) * vBladeT * (1.0 - uWeather.y);')
        .replace('#include <map_fragment>', `
vec3 root = vec3(0.06, 0.12, 0.04);
vec3 midCol = mix(vec3(0.135, 0.205, 0.085), vec3(0.21, 0.265, 0.1), vShade);
vec3 tip = mix(vec3(0.29, 0.37, 0.16), vec3(0.47, 0.46, 0.22), vShade);
vec3 col = mix(root, midCol, smoothstep(0.0, 0.45, vBladeT));
col = mix(col, tip, smoothstep(0.45, 0.95, vBladeT));
// Sunlit shimmer across rolling wind gusts.
col *= 0.82 + 0.42 * vGust * vBladeT;
// Subtle wildflower / clover tips on thick meadow patches.
vec3 blossom = mix(vec3(0.95, 0.88, 0.45), vec3(0.92, 0.94, 0.98), step(0.5, vShade));
col = mix(col, blossom, vFlower * smoothstep(0.75, 0.96, vBladeT) * (1.0 - uWeather.y));
col = mix(col, vec3(0.86, 0.89, 0.93), uWeather.y * smoothstep(0.35, 1.0, vBladeT));
col *= 1.0 - 0.28 * uWeather.x;
diffuseColor.rgb = col;`)
        .replace('#include <roughnessmap_fragment>', 'float roughnessFactor = mix(roughness, 0.32, uWeather.x);');
    };
    material.customProgramCacheKey = () => 'yuri3d-grass';
    this.mesh = new THREE.Mesh(geometry, material);
    this.mesh.frustumCulled = false;
    this.mesh.receiveShadow = true;
    this.mesh.name = 'grass';
    base.dispose();
  }

  update(cameraX: number, cameraZ: number, player: THREE.Vector3 | null): void {
    if (this.revision !== this.maps.revision) {
      this.revision = this.maps.revision;
      const geometry = this.mesh.geometry as THREE.InstancedBufferGeometry;
      const attr = geometry.getAttribute('aOffset') as THREE.InstancedBufferAttribute;
      const density = this.maps.density.image.data as Uint8Array;
      const {x: x0, y: z0} = this.maps.info.value;
      const cx = x0 + MAP_CELLS*MAP_CELL/2, cz = z0 + MAP_CELLS*MAP_CELL/2;
      let n = 0;
      for (let i = 0; this.revision && i < this.offsets.length; i += 4) {
        const ox = this.offsets[i]!, oz = this.offsets[i+1]!;
        const x = ox + this.span*Math.floor((cx-ox)/this.span+0.5);
        const z = oz + this.span*Math.floor((cz-oz)/this.span+0.5);
        const col = Math.floor((x-x0)/MAP_CELL-0.5), row = Math.floor((z-z0)/MAP_CELL-0.5);
        const cell = row*MAP_CELLS + col;
        // Bilinear sampling cannot exceed the largest of its four neighbours.
        if (Math.max(density[cell]!, density[cell+1]!, density[cell+MAP_CELLS]!, density[cell+MAP_CELLS+1]!) < this.offsets[i+2]! * 255) continue;
        attr.setXYZW(n++, x, z, this.offsets[i+2]!, this.offsets[i+3]!);
      }
      geometry.instanceCount = n;
      if (n) { attr.addUpdateRange(0,n*4); attr.needsUpdate = true; }
    }
    this.centre.value.set(cameraX, cameraZ);
    if (player) this.player.value.copy(player);
  }

  dispose(): void {
    this.mesh.removeFromParent();
    this.mesh.geometry.dispose();
    (this.mesh.material as THREE.Material).dispose();
  }
}
