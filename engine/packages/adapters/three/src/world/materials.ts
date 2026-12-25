import * as THREE from 'three';
import { LAND_SURFACE, SURFACE_LAYERS } from './surfaces.ts';

/**
 * The world's materials. Lit ones are three.js standard materials with their colour, roughness and
 * glow replaced, so lights, shadows, fog and reflections work as everywhere else.
 */

/** Uniforms every world material shares, so one change reaches all of them. */
export interface WorldUniforms {
  uSurfaces: { value: THREE.Texture | null };
  uLayerScale: { value: number[] };
  /** Wetness, snow cover, rain, seconds. */
  uWeather: { value: THREE.Vector4 };
  /** 0 by day to 1 at night. */
  uNight: { value: number };
  /** Wind in metres a second, x and z. */
  uWind: { value: THREE.Vector2 };
  uLand: { value: THREE.Texture | null };
  /** Land cover origin x and z, cell size. */
  uLandInfo: { value: THREE.Vector3 };
  uLandSize: { value: THREE.Vector2 };
  uClassLook: { value: THREE.Vector4[] };
  /** Toward the sun or moon, and its light's colour times strength, for leaves and blades it shines through. */
  uSunDir: { value: THREE.Vector3 };
  uSunLight: { value: THREE.Color };
  /** One byte a building: set to hide its far shell while it is drawn whole. */
  uHidden: { value: THREE.Texture | null };
}

export function createWorldUniforms(): WorldUniforms {
  return {
    uSurfaces: { value: null },
    uLayerScale: { value: SURFACE_LAYERS.map((layer) => layer.scale) },
    uWeather: { value: new THREE.Vector4() },
    uNight: { value: 0 },
    uWind: { value: new THREE.Vector2(1, 0) },
    uLand: { value: null },
    uLandInfo: { value: new THREE.Vector3(0, 0, 1) },
    uLandSize: { value: new THREE.Vector2(1, 1) },
    uClassLook: { value: LAND_SURFACE.map((look) => new THREE.Vector4(look.layer, look.tint[0], look.tint[1], look.tint[2])) },
    uSunDir: { value: new THREE.Vector3(0, 1, 0) },
    uSunLight: { value: new THREE.Color(0, 0, 0) },
    uHidden: { value: null },
  };
}

export const NOISE_GLSL = /* glsl */ `
float yHash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
float yNoise(vec2 p) {
  vec2 i = floor(p); vec2 f = fract(p); vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(yHash(i), yHash(i + vec2(1.0, 0.0)), u.x), mix(yHash(i + vec2(0.0, 1.0)), yHash(i + vec2(1.0, 1.0)), u.x), u.y);
}
float yFbm(vec2 p) { float s = 0.0; float a = 0.5; for (int i = 0; i < 4; i++) { s += a * yNoise(p); p = p * 2.03 + 17.1; a *= 0.5; } return s; }
vec3 yToLinear(vec3 c) { return pow(c, vec3(2.2)); }
`;

/** Light coming through a thin leaf or blade toward the eye, strongest looking into the sun. */
export const THROUGH_GLSL = /* glsl */ `
uniform vec3 uSunDir;
uniform vec3 uSunLight;
vec3 yThrough(vec3 col, vec3 viewPosition) {
  vec3 ray = inverseTransformDirection(normalize(-viewPosition), viewMatrix);
  float into = pow(max(0.0, dot(ray, uSunDir)), 3.0);
  return col * vec3(1.15, 1.2, 0.55) * uSunLight * (0.05 + 0.5 * into);
}
`;

const SURFACE_GLSL = /* glsl */ `
uniform mediump sampler2DArray uSurfaces;
uniform float uLayerScale[${SURFACE_LAYERS.length}];
uniform vec4 uWeather;
uniform float uNight;
vec3 ySampleLayer(float layer, vec2 p) {
  float scale = uLayerScale[int(layer + 0.5)];
  vec3 a = texture(uSurfaces, vec3(p / scale, layer)).rgb;
  vec2 q = mat2(0.788, -0.616, 0.616, 0.788) * p / (scale * 2.3) + 0.37;
  vec3 b = texture(uSurfaces, vec3(q, layer)).rgb;
  return mix(a, b, smoothstep(0.3, 0.7, yNoise(p * 0.045)));
}
`;

function patch(material: THREE.Material, uniforms: WorldUniforms, extra: Record<string, { value: unknown }>, edit: (shader: THREE.WebGLProgramParametersWithUniforms) => void, key: string): void {
  material.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, uniforms, extra);
    edit(shader);
  };
  material.customProgramCacheKey = () => key;
}

/** Wet surfaces darken and shine; flat ground gathers puddles. Snow settles on what faces up. */
const WEATHER_GLSL = /* glsl */ `
float yWet = 0.0;
float yPuddle = 0.0;
void yWeatherColor(inout vec3 col, vec3 n, vec2 p, float porous, float snowLayer) {
  yWet = uWeather.x * (0.55 + 0.45 * n.y);
  col *= 1.0 - 0.38 * yWet * porous;
  float level = smoothstep(0.96, 0.995, n.y);
  yPuddle = level * smoothstep(0.62, 0.7, yFbm(p * 0.18) + uWeather.x * 0.25) * step(0.3, uWeather.x);
  col = mix(col, col * 0.55, yPuddle);
  float snow = uWeather.y * smoothstep(0.45, 0.8, n.y) * smoothstep(0.25, 0.55, yNoise(p * 0.4) * 0.5 + uWeather.y * 0.8);
  if (snow > 0.0) col = mix(col, snowLayer >= 0.0 ? ySampleLayer(snowLayer, p) : vec3(0.92), snow);
  yWet *= 1.0 - snow;
  yPuddle *= 1.0 - snow;
}
`;

/** The ground: each point painted by the land class under it, rock on cliffs, snow and wet on top. */
export function terrainMaterial(uniforms: WorldUniforms, snowLayer: number, rockLayer: number): THREE.MeshStandardMaterial {
  const material = new THREE.MeshStandardMaterial({ roughness: 0.95, metalness: 0 });
  patch(material, uniforms, {}, (shader) => {
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vWorldPos;\nvarying vec3 vWorldNormal;')
      .replace('#include <worldpos_vertex>', '#include <worldpos_vertex>\nvWorldPos = (modelMatrix * vec4(transformed, 1.0)).xyz;\nvWorldNormal = normalize(mat3(modelMatrix) * objectNormal);');
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>
varying vec3 vWorldPos;
varying vec3 vWorldNormal;
uniform sampler2D uLand;
uniform vec3 uLandInfo;
uniform vec2 uLandSize;
uniform vec4 uClassLook[${LAND_SURFACE.length}];
${NOISE_GLSL}
${SURFACE_GLSL}
${WEATHER_GLSL}
int yClassAt(ivec2 cell) {
  ivec2 size = ivec2(uLandSize);
  return int(texelFetch(uLand, clamp(cell, ivec2(0), size - 1), 0).r * 255.0 + 0.5);
}
vec3 yClassColor(int cls, vec2 p) { vec4 look = uClassLook[cls]; return ySampleLayer(look.x, p) * look.yzw; }
bool yHard(int cls) { return cls == 10 || cls == 13 || cls == 14 || cls == 15 || cls == 16; }
`)
      .replace('#include <map_fragment>', `
vec2 yP = vWorldPos.xz;
vec2 yWarp = vec2(yNoise(yP * 0.35), yNoise(yP * 0.35 + 7.7)) - 0.5;
vec2 yCell = (yP + yWarp * 0.5 - uLandInfo.xy) / uLandInfo.z - 0.5;
ivec2 yB = ivec2(floor(yCell));
vec2 yF = smoothstep(0.15, 0.85, fract(yCell));
int c00 = yClassAt(yB); int c10 = yClassAt(yB + ivec2(1, 0)); int c01 = yClassAt(yB + ivec2(0, 1)); int c11 = yClassAt(yB + ivec2(1, 1));
vec3 col;
if (c00 == c10 && c00 == c01 && c00 == c11) col = yClassColor(c00, yP);
else col = mix(mix(yClassColor(c00, yP), yClassColor(c10, yP), yF.x), mix(yClassColor(c01, yP), yClassColor(c11, yP), yF.x), yF.y);
vec3 yN = normalize(vWorldNormal);
float rockW = (1.0 - smoothstep(0.7, 0.86, yN.y)) * (yHard(c00) ? 0.0 : 1.0);
if (rockW > 0.0) {
  vec3 bw = pow(abs(yN), vec3(4.0)); bw /= dot(bw, vec3(1.0));
  float s = uLayerScale[${rockLayer}];
  vec3 rock = texture(uSurfaces, vec3(vWorldPos.zy / s, ${rockLayer}.0)).rgb * bw.x + texture(uSurfaces, vec3(vWorldPos.xz / s, ${rockLayer}.0)).rgb * bw.y + texture(uSurfaces, vec3(vWorldPos.xy / s, ${rockLayer}.0)).rgb * bw.z;
  // Up close it is the texture; from afar the same rock at the size of a cliff, in tilted layers, with
  // growth on what is not quite sheer. Without these a mountain is one small picture repeated.
  float far = s * 11.0;
  vec3 macro = texture(uSurfaces, vec3(vWorldPos.zy / far, ${rockLayer}.0)).rgb * bw.x + texture(uSurfaces, vec3(vWorldPos.xz / far, ${rockLayer}.0)).rgb * bw.y + texture(uSurfaces, vec3(vWorldPos.xy / far, ${rockLayer}.0)).rgb * bw.z;
  float away = smoothstep(15.0, 130.0, length(vWorldPos - cameraPosition));
  rock = mix(rock * (0.55 + macro * 1.5), macro * 1.12, away * 0.8);
  float layerY = vWorldPos.y + yFbm(yP * 0.013) * 26.0 + dot(yP, vec2(0.11, 0.06));
  float strata = yNoise(vec2(layerY * 0.16, 3.0)) * 0.6 + yNoise(vec2(layerY * 0.55, 9.0)) * 0.4;
  rock *= mix(vec3(0.7, 0.74, 0.82), vec3(1.22, 1.12, 0.98), smoothstep(0.25, 0.75, strata));
  float growth = smoothstep(0.5, 0.74, yN.y + (yFbm(yP * 0.06) - 0.45) * 0.5);
  rock = mix(rock, vec3(0.1, 0.17, 0.05) * (0.7 + strata * 0.7), growth * 0.75);
  col = mix(col, rock, rockW);
}
col *= 0.88 + 0.24 * yFbm(yP * 0.015);
yWeatherColor(col, yN, yP, 1.0, ${snowLayer}.0);
diffuseColor.rgb *= col;
`)
      .replace('#include <roughnessmap_fragment>', `float roughnessFactor = roughness;
roughnessFactor = mix(roughnessFactor, 0.35, yWet);
roughnessFactor = mix(roughnessFactor, 0.04, yPuddle);`);
  }, 'yuri3d-terrain');
  return material;
}

/**
 * Walls, roofs, floors and bridges: each vertex says which layer and tint. `exterior` lets weather
 * touch it. `shell` paints the windows of far buildings from the facade numbers and hides the
 * buildings drawn whole.
 */
export function surfaceMaterial(uniforms: WorldUniforms, options: { exterior: boolean; shell: boolean; snowLayer: number }): THREE.MeshStandardMaterial {
  const material = new THREE.MeshStandardMaterial({ roughness: 0.9, metalness: 0 });
  const { exterior, shell } = options;
  patch(material, uniforms, {}, (shader) => {
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', `#include <common>
attribute vec3 tint;
attribute float layer;
attribute vec2 uvm;
varying vec3 vTint;
varying float vLayer;
varying vec2 vUvm;
varying vec3 vWorldPos;
varying vec3 vWorldNormal;
${shell ? `attribute float building;
attribute vec4 facade0;
attribute vec4 facade1;
attribute vec4 facade2;
// Flat: the same for a whole wall, and a hash of them must not change across it with interpolation.
flat varying vec4 vF0;
flat varying vec4 vF1;
flat varying vec4 vF2;
flat varying float vBuilding;
uniform sampler2D uHidden;` : ''}`)
      .replace('#include <begin_vertex>', `#include <begin_vertex>
vTint = tint;
vLayer = layer;
vUvm = uvm;
${shell ? `vF0 = facade0; vF1 = facade1; vF2 = facade2; vBuilding = building;
{
  ivec2 hiddenSize = textureSize(uHidden, 0);
  int b = int(building + 0.5);
  if (texelFetch(uHidden, ivec2(b % hiddenSize.x, b / hiddenSize.x), 0).r > 0.5) transformed = vec3(0.0, -1.0e6, 0.0);
}` : ''}`)
      .replace('#include <worldpos_vertex>', '#include <worldpos_vertex>\nvWorldPos = (modelMatrix * vec4(transformed, 1.0)).xyz;\nvWorldNormal = normalize(mat3(modelMatrix) * objectNormal);');
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>
varying vec3 vTint;
varying float vLayer;
varying vec2 vUvm;
varying vec3 vWorldPos;
varying vec3 vWorldNormal;
${shell ? 'flat varying vec4 vF0;\nflat varying vec4 vF1;\nflat varying vec4 vF2;\nflat varying float vBuilding;' : ''}
${NOISE_GLSL}
${SURFACE_GLSL}
${WEATHER_GLSL}
float yGlass = 0.0;
vec3 yGlow = vec3(0.0);
${shell ? WINDOWS_GLSL : ''}
`)
      .replace('#include <map_fragment>', `
vec3 col = vLayer < -0.5 ? vec3(1.0) : texture(uSurfaces, vec3(vUvm / uLayerScale[int(vLayer + 0.5)], vLayer)).rgb;
col *= yToLinear(vTint) * 1.0;
vec3 yN = normalize(vWorldNormal);
${shell ? 'yPaintWindows(col);' : ''}
${exterior ? `yWeatherColor(col, yN, vWorldPos.xz, 1.0 - yGlass, ${options.snowLayer}.0);` : ''}
diffuseColor.rgb *= col;
`)
      .replace('#include <roughnessmap_fragment>', `float roughnessFactor = roughness;
${exterior ? 'roughnessFactor = mix(roughnessFactor, 0.3, yWet); roughnessFactor = mix(roughnessFactor, 0.05, yPuddle);' : ''}
roughnessFactor = mix(roughnessFactor, 0.06, yGlass);`)
      .replace('#include <metalnessmap_fragment>', `float metalnessFactor = mix(metalness, 0.25, yGlass);`)
      .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\ntotalEmissiveRadiance += yGlow;');
  }, `yuri3d-surface-${exterior ? 'out' : 'in'}-${shell ? 'shell' : 'whole'}`);
  return material;
}

/** Paints a far building's windows, frames, shop fronts and night lights, matching `layoutBuilding`. */
const WINDOWS_GLSL = /* glsl */ `
float yRect(vec2 p, vec4 r, vec2 aa) {
  vec2 lo = smoothstep(r.xz - aa, r.xz + aa, p);
  vec2 hi = 1.0 - smoothstep(r.yw - aa, r.yw + aa, p);
  return lo.x * lo.y * hi.x * hi.y;
}
vec3 yWindowPalette(float h, float tall, float shop) {
  if (shop > 0.5) {
    if (h < 0.45) return vec3(1.0, 0.80, 0.46);
    if (h < 0.78) return vec3(1.0, 0.92, 0.76);
    return vec3(0.76, 0.92, 1.0);
  }
  if (tall > 0.5) {
    // Office & high-rise towers: crisp neutral daylight, warm amber and cool office white.
    if (h < 0.44) return vec3(0.88, 0.93, 1.0);
    if (h < 0.78) return vec3(1.0, 0.84, 0.58);
    return vec3(1.0, 0.74, 0.44);
  }
  // Residential & low-rise: warm tungsten, soft cream and occasional cool interior.
  if (h < 0.52) return vec3(1.0, 0.73, 0.42);
  if (h < 0.82) return vec3(1.0, 0.86, 0.62);
  return vec3(0.86, 0.92, 1.0);
}
void yPaintWindows(inout vec3 col) {
  float bayW = vF0.x;
  vec2 p = vUvm;
  vec2 aa = fwidth(p) * 0.75;
  if (vF2.x >= 0.0) {
    vec4 door = vec4(vF2.x - vF2.y * 0.5, vF2.x + vF2.y * 0.5, vF1.y, vF2.z);
    float inDoor = yRect(p, door, aa);
    col = mix(col, vec3(0.16, 0.1, 0.07), inDoor);
  }
  if (bayW <= 0.0) return;
  float levelH = vF1.x;
  float floorY = vF1.y;
  float levels = vF1.z;
  float bays = floor(vF1.w / 4.0 + 0.01);
  float flags = mod(vF1.w + 0.01, 4.0);
  // Gentle street-level grounding so facades feel anchored to the pavement.
  col *= mix(0.86, 1.0, smoothstep(0.0, 4.5, p.y - floorY));

  float lv = floor((p.y - floorY) / levelH);
  if (lv < 0.0 || lv >= levels) return;
  float b = floor((p.x - 0.5) / bayW);
  if (b < 0.0 || b >= bays) return;
  float centre = 0.5 + bayW * (b + 0.5);
  float ly = floorY + lv * levelH;
  if (lv == 0.0 && vF2.x >= 0.0 && abs(centre - vF2.x) < 0.01) return;

  float isTower = step(10.0, levels);
  float isShop = (lv == 0.0 && mod(flags, 2.0) >= 1.0) ? 1.0 : 0.0;

  vec4 r;
  if (isShop > 0.5) {
    float w = min(bayW - 0.4, 2.6);
    r = vec4(centre - w * 0.5, centre + w * 0.5, ly + 0.35, ly + min(2.7, levelH - 0.35));
  } else {
    if (lv == 0.0 && flags >= 2.0 && mod(b, 2.0) >= 1.0) return;
    if (vF0.y < 0.4 || vF0.w < 0.4) return;
    r = vec4(centre - vF0.y * 0.5, centre + vF0.y * 0.5, ly + vF0.z, ly + vF0.z + vF0.w);
  }
  float inside = yRect(p, r, aa);
  if (inside <= 0.0) return;
  float pane = yRect(p, r + vec4(0.07, -0.07, 0.07, -0.07), aa);

  // Night occupancy: office towers light in natural floor bands; shops stay warmly lit.
  float cellHash = yHash(vec2(vBuilding * 0.73 + lv * 1.7, b * 3.1 + vF2.w * 11.0));
  float floorHash = yHash(vec2(vBuilding * 1.13, lv * 2.7 + vF2.w * 5.0));
  float occ = isShop > 0.5 ? 0.65 : isTower > 0.5 ? mix(0.22, 0.58, step(0.55, floorHash)) : 0.38;
  float lit = step(cellHash, occ) * uNight;

  vec3 frameCol = isTower > 0.5 ? vec3(0.28, 0.31, 0.36) : vec3(0.92, 0.92, 0.9);
  vec3 glassCol = isTower > 0.5 ? vec3(0.045, 0.065, 0.095) : vec3(0.05, 0.06, 0.075);
  col = mix(col, frameCol, inside - pane);
  col = mix(col, glassCol, pane);

  // Subtle interior vertical gradient (brighter ceiling, softer sill).
  float vIn = clamp((p.y - r.z) / max(0.1, r.w - r.z), 0.0, 1.0);
  float blind = mix(0.74, 1.14, smoothstep(0.1, 0.88, vIn));
  float colHash = yHash(vec2(vBuilding * 0.41 + b * 2.3, lv * 4.7 + vF2.w * 9.0));
  vec3 lightCol = yWindowPalette(colHash, isTower, isShop);
  float bright = (isShop > 0.5 ? 1.9 : 1.6) * (0.75 + 0.5 * yHash(vec2(b, lv + vBuilding)));

  yGlass = pane * (1.0 - lit);
  yGlow = lightCol * bright * blind * lit * pane;
}
`;

/** Roads, paths and railways: their surface, painted lines and rails, wet in the rain. */
export function roadMaterial(uniforms: WorldUniforms, snowLayer: number): THREE.MeshStandardMaterial {
  const material = new THREE.MeshStandardMaterial({ roughness: 0.92, metalness: 0, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -4 });
  patch(material, uniforms, {}, (shader) => {
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nattribute vec4 road;\nattribute vec2 uvm;\nvarying vec4 vRoad;\nvarying vec2 vUvm;\nvarying vec3 vWorldPos;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvRoad = road;\nvUvm = uvm;')
      .replace('#include <worldpos_vertex>', '#include <worldpos_vertex>\nvWorldPos = (modelMatrix * vec4(transformed, 1.0)).xyz;');
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>
varying vec4 vRoad;
varying vec2 vUvm;
varying vec3 vWorldPos;
${NOISE_GLSL}
${SURFACE_GLSL}
${WEATHER_GLSL}
float yMetal = 0.0;
`)
      .replace('#include <map_fragment>', `
float yLayer = vRoad.x;
float yMark = vRoad.y;
float yWidth = vRoad.z;
vec3 col = ySampleLayer(yLayer, vWorldPos.xz);
float across = vUvm.x;
vec2 aa = fwidth(vUvm) * 0.8;
float paint = 0.0;
if (yMark > 0.5 && yMark < 2.5) {
  float centre = 1.0 - smoothstep(0.06 - aa.x, 0.06 + aa.x, abs(across - yWidth * 0.5));
  float dash = step(fract(vUvm.y / 6.0), 0.45);
  paint = max(paint, centre * dash);
  if (yMark > 1.5) {
    float edge = min(abs(across - 0.35), abs(across - (yWidth - 0.35)));
    paint = max(paint, 1.0 - smoothstep(0.07 - aa.x, 0.07 + aa.x, edge));
  }
  paint *= 0.85 * smoothstep(0.2, 0.5, yNoise(vWorldPos.xz * 3.0) + 0.4);
}
if (yMark > 2.5) {
  float sleeper = step(fract(vUvm.y / 0.62), 0.38) * step(abs(across - yWidth * 0.5), 1.3);
  col = mix(col, vec3(0.28, 0.22, 0.17), sleeper);
  float rail = min(abs(across - yWidth * 0.5 - 0.72), abs(across - yWidth * 0.5 + 0.72));
  yMetal = 1.0 - smoothstep(0.035 - aa.x, 0.035 + aa.x, rail);
  col = mix(col, vec3(0.55, 0.55, 0.57), yMetal);
}
col = mix(col, vec3(0.95, 0.95, 0.92), paint);
// The edges blend into the verge.
float edgeFade = smoothstep(0.0, 0.35, across) * smoothstep(0.0, 0.35, yWidth - across);
col *= mix(0.85, 1.0, edgeFade);
yWeatherColor(col, vec3(0.0, 1.0, 0.0), vWorldPos.xz, 1.0, ${snowLayer}.0);
diffuseColor.rgb *= col;
`)
      .replace('#include <roughnessmap_fragment>', `float roughnessFactor = roughness;
roughnessFactor = mix(roughnessFactor, 0.25, yWet);
roughnessFactor = mix(roughnessFactor, 0.03, yPuddle);
roughnessFactor = mix(roughnessFactor, 0.3, yMetal);`)
      .replace('#include <metalnessmap_fragment>', 'float metalnessFactor = mix(metalness, 0.9, yMetal);');
  }, 'yuri3d-road');
  return material;
}

/** Window panes up close: thin, reflective, and streaked with rain when it rains. */
export function glassMaterial(uniforms: WorldUniforms): THREE.MeshStandardMaterial {
  const material = new THREE.MeshStandardMaterial({ color: '#8fa3ad', roughness: 0.04, metalness: 0.05, transparent: true, opacity: 0.18, side: THREE.DoubleSide, depthWrite: false });
  patch(material, uniforms, {}, (shader) => {
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nattribute vec2 uvm;\nattribute vec4 pane;\nvarying vec2 vUvm;\nflat varying vec4 vPane;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvUvm = uvm;\nvPane = pane;');
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>\nvarying vec2 vUvm;\nflat varying vec4 vPane;\nuniform vec4 uWeather;\nuniform float uNight;\n${NOISE_GLSL}`)
      .replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
// At night a lit room shows from outside as a warm pane, chosen as the building's shell chooses it
// (storey, bay, hash, number), so a window keeps its light as the building is drawn whole. From inside
// the glass stays clear.
float paneLit = vPane.x < 0.0 || !gl_FrontFacing ? 0.0 : step(yHash(vec2(vPane.w * 0.73 + vPane.x * 1.7, vPane.y * 3.1 + vPane.z * 11.0)), 0.38) * uNight;
float paneTint = yHash(vec2(vPane.w * 0.41 + vPane.y * 2.3, vPane.x * 4.7 + vPane.z * 9.0));
vec3 paneCol = paneTint < 0.5 ? vec3(1.0, 0.72, 0.40) : paneTint < 0.8 ? vec3(1.0, 0.86, 0.62) : vec3(0.84, 0.91, 1.0);
vec3 paneGlow = paneCol * 1.6 * paneLit * (0.75 + 0.5 * yHash(vec2(vPane.y, vPane.x + vPane.w)));
diffuseColor.a = mix(diffuseColor.a, 0.94, min(1.0, paneLit));
if (uWeather.z > 0.01) {
  // Drops that sit, and runs that slide down.
  vec2 g = vUvm * vec2(28.0, 18.0);
  float drop = smoothstep(0.82, 0.9, yNoise(g + floor(uWeather.w * 0.5) * 3.1));
  vec2 runCell = vec2(floor(vUvm.x * 14.0), 0.0);
  float run = step(0.85, yHash(runCell)) * smoothstep(0.4, 0.0, abs(fract(vUvm.x * 14.0) - 0.5)) * step(fract(vUvm.y * 0.6 + uWeather.w * (0.2 + yHash(runCell) * 0.4)), 0.25);
  float wet = (drop + run) * uWeather.z;
  normal = normalize(normal + vec3(dFdx(wet), dFdy(wet), 0.0) * 6.0);
  diffuseColor.a = min(1.0, diffuseColor.a + wet * 0.25);
}`)
      .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\ntotalEmissiveRadiance += paneGlow;');
  }, 'yuri3d-glass');
  return material;
}

/**
 * Lakes, harbours, the sea and streams: multi-scale waves, Beer-Lambert depth absorption, shallow
 * turquoise scatter by day, shimmering city-skyline reflections at night, lapping shore foam and
 * concentric rain ripples.
 */
export function waterMaterial(uniforms: WorldUniforms, normals: THREE.Texture): THREE.ShaderMaterial {
  const mat = new THREE.ShaderMaterial({
    transparent: true,
    fog: true,
    lights: false,
    uniforms: THREE.UniformsUtils.merge([THREE.UniformsLib.fog, {
      uNormals: { value: normals },
      uSunDir: { value: new THREE.Vector3(0, 1, 0) },
      uSunColor: { value: new THREE.Color(1, 1, 1) },
      uSky: { value: new THREE.Color(0.4, 0.55, 0.8) },
      uHorizon: { value: new THREE.Color(0.7, 0.75, 0.8) },
      uAmbient: { value: 1 },
      uDeep: { value: new THREE.Color(0.012, 0.055, 0.095) },
      uShallow: { value: new THREE.Color(0.05, 0.28, 0.27) },
      uCityGlow: { value: 1.0 },
    }]) as Record<string, THREE.IUniform>,
    vertexShader: /* glsl */ `
attribute float depth;
attribute vec2 flow;
uniform vec4 uWeather;
uniform vec2 uWind;
varying float vDepth;
varying vec2 vFlow;
varying vec3 vWorld;
#include <fog_pars_vertex>
void main() {
  vDepth = depth;
  vFlow = flow;
  vec4 world = modelMatrix * vec4(position, 1.0);
  // Subtle open-water swell, damped to zero at embankments and shorelines so banks never clip.
  float swellMask = smoothstep(0.35, 2.8, depth);
  float t = uWeather.w;
  float windBoost = 0.04 + min(0.12, length(uWind) * 0.015);
  float waveA = sin(world.x * 0.17 + world.z * 0.11 + t * 1.15);
  float waveB = cos(world.x * 0.09 - world.z * 0.21 + t * 0.85);
  world.y += (waveA * 0.6 + waveB * 0.4) * windBoost * swellMask;
  vWorld = world.xyz;
  vec4 mvPosition = viewMatrix * world;
  gl_Position = projectionMatrix * mvPosition;
  #include <fog_vertex>
}`,
    fragmentShader: /* glsl */ `
uniform sampler2D uNormals;
uniform vec3 uSunDir;
uniform vec3 uSunColor;
uniform vec3 uSky;
uniform vec3 uHorizon;
uniform float uAmbient;
uniform vec3 uDeep;
uniform vec3 uShallow;
uniform vec4 uWeather;
uniform vec2 uWind;
uniform float uNight;
uniform float uCityGlow;
varying float vDepth;
varying vec2 vFlow;
varying vec3 vWorld;
${NOISE_GLSL}
#include <fog_pars_fragment>

// Concentric expanding raindrop rings across the water surface.
float yRainRipples(vec2 p, float t) {
  vec2 cell = floor(p * 0.75);
  vec2 local = fract(p * 0.75) - 0.5;
  float h = yHash(cell);
  float phase = fract(t * 1.1 + h * 7.0);
  vec2 center = (vec2(yHash(cell + 3.1), yHash(cell + 7.7)) - 0.5) * 0.45;
  float dist = length(local - center);
  float ring = sin((dist - phase * 0.42) * 38.0) * exp(-dist * 9.0) * (1.0 - phase) * smoothstep(0.0, 0.08, phase);
  return ring;
}

// Subtle harbour/river skyline reflections broken across wave facets at night.
vec3 yNightReflections(vec3 r, vec3 n, vec2 p, float t, float fresnel) {
  float az = atan(r.x, r.z);
  float waveBreak = n.x * 4.0 + n.z * 3.5;
  float band = az * 12.0 + waveBreak;
  float id = floor(band);
  float sub = fract(band);
  float h1 = yHash(vec2(id, 3.7));
  float h2 = yHash(vec2(id + 19.0, 8.3));
  float cluster = smoothstep(0.2, 0.5, sub) * (1.0 - smoothstep(0.5, 0.82, sub));
  float shimmer = 0.65 + 0.35 * sin(p.x * 0.22 + p.y * 0.3 + t * 1.8 + h2 * 25.0);
  vec3 tint = h1 < 0.46 ? vec3(1.0, 0.76, 0.42)
    : h1 < 0.78 ? vec3(0.95, 0.90, 0.78)
    : vec3(0.55, 0.82, 0.98);
  float horizonMask = smoothstep(0.35, 0.02, abs(r.y));
  float sparkle = pow(max(0.0, 1.0 - abs(n.x * 2.0 - sin(t * 1.3 + p.x * 0.1))), 5.0);
  float strength = (0.2 + 0.55 * h2) * cluster * horizonMask * (0.35 + 0.65 * sparkle * shimmer);
  return tint * strength * (0.2 + 0.7 * fresnel) * 0.55;
}

void main() {
  float t = uWeather.w;
  vec2 p = vWorld.xz;
  float dist = length(cameraPosition - vWorld);
  vec2 drift = uWind * 0.014 + vFlow * 0.65;
  // 3 octaves of scrolling wave normals: broad harbour swell, cross-chop, and fine capillary sparkle.
  vec3 n1 = texture2D(uNormals, p * 0.024 + drift * t * 0.045).xzy * 2.0 - 1.0;
  vec3 n2 = texture2D(uNormals, p * 0.088 - drift.yx * t * 0.075 + 0.41).xzy * 2.0 - 1.0;
  vec3 n3 = texture2D(uNormals, p * 0.32 + vec2(t * 0.035, -t * 0.025)).xzy * 2.0 - 1.0;
  float distFade = 1.0 - smoothstep(180.0, 1200.0, dist) * 0.45;
  float rough = (0.34 + length(uWind) * 0.06 + uWeather.z * 0.35) * distFade;
  vec3 waveN = n1 * 0.58 + n2 * 0.46 + n3 * (0.22 + uWeather.z * 0.65);
  if (uWeather.z > 0.02 && dist < 120.0) {
    float rip = yRainRipples(p, t) + yRainRipples(p * 1.37 + 11.3, t * 1.15);
    waveN.xz += vec2(dFdx(rip), dFdy(rip)) * uWeather.z * 2.8;
  }
  vec3 n = normalize(vec3(0.0, 1.0, 0.0) + waveN * vec3(rough, 0.0, rough));
  vec3 view = normalize(cameraPosition - vWorld);
  float ndv = max(dot(n, view), 0.0);
  float fresnel = 0.03 + 0.97 * pow(1.0 - ndv, 4.6);
  vec3 r = reflect(-view, n);
  vec3 sky = mix(uHorizon, uSky, smoothstep(0.0, 0.52, max(0.0, r.y))) * max(0.12, uAmbient);

  // Beer-Lambert depth absorption + subtle turquoise subsurface scatter in sunlit shallows.
  float depth = max(vDepth, 0.0);
  float absorb = 1.0 - exp(-depth * 0.48);
  vec3 body = mix(uShallow, uDeep, absorb) * (0.32 + 0.68 * uAmbient);
  float sss = pow(max(dot(view, -uSunDir + n * 0.55), 0.0), 4.0) * (1.0 - absorb * 0.65) * max(0.0, uSunDir.y);
  body += vec3(0.06, 0.36, 0.34) * uSunColor * sss * 0.55;

  // Dual-lobe crisp sun/moon specular glitter path across wave crests.
  float specDot = max(dot(r, uSunDir), 0.0);
  float spec = pow(specDot, 360.0) * 9.0 + pow(specDot, 32.0) * 0.22;
  vec3 col = mix(body, sky, fresnel) + uSunColor * spec * smoothstep(-0.02, 0.04, uSunDir.y);

  // Shimmering night skyline & waterfront reflections.
  if (uNight > 0.01 && uCityGlow > 0.01) {
    col += yNightReflections(r, n, p, t, fresnel) * uNight * uCityGlow * (1.0 - smoothstep(800.0, 2200.0, dist) * 0.5);
  }

  // Animated lapping shoreline foam.
  float lap = sin(depth * 18.0 - t * 2.2 + yNoise(p * 0.6) * 4.0) * 0.5 + 0.5;
  float shoreBand = 1.0 - smoothstep(0.04, 0.55, depth);
  float foamNoise = smoothstep(0.38, 0.72, yNoise(p * 1.9 + t * 0.25) + lap * 0.28);
  float foam = shoreBand * foamNoise;
  col = mix(col, vec3(0.82, 0.88, 0.92) * (0.32 + 0.68 * uAmbient), foam * 0.58);

  float alpha = clamp(0.42 + absorb * 0.48 + fresnel * 0.48, 0.0, 0.97);
  alpha *= smoothstep(-0.02, 0.06, depth) * 0.92 + 0.08;
  gl_FragColor = vec4(col, max(alpha, foam * 0.72));
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
  #include <fog_fragment>
}`,
  });
  mat.uniforms['uWeather'] = uniforms.uWeather;
  mat.uniforms['uWind'] = uniforms.uWind;
  mat.uniforms['uNight'] = uniforms.uNight;
  return mat;
}

/** A normal map of soft waves that repeats, made once in code. */
export function waveNormals(size = 256): THREE.DataTexture {
  const heights = new Float32Array(size * size);
  // Sums of sines on whole periods, so the edges meet.
  const waves: [number, number, number, number][] = [];
  let seed = 7;
  const random = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  for (let i = 0; i < 24; i++) waves.push([Math.round(random() * 10 - 5) || 1, Math.round(random() * 10 - 5), random() * Math.PI * 2, 1 / (1 + i * 0.35)]);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    let h = 0;
    for (const [kx, ky, phase, amp] of waves) h += Math.sin(((kx * x + ky * y) / size) * Math.PI * 2 + phase) * amp;
    heights[y * size + x] = h;
  }
  const data = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    const dx = heights[y * size + ((x + 1) % size)]! - heights[y * size + ((x - 1 + size) % size)]!;
    const dy = heights[((y + 1) % size) * size + x]! - heights[((y - 1 + size) % size) * size + x]!;
    const length = Math.hypot(dx * 0.12, dy * 0.12, 1);
    const i = (y * size + x) * 4;
    data[i] = Math.round(((-dx * 0.12) / length * 0.5 + 0.5) * 255);
    data[i + 1] = Math.round(((-dy * 0.12) / length * 0.5 + 0.5) * 255);
    data[i + 2] = Math.round((1 / length * 0.5 + 0.5) * 255);
    data[i + 3] = 255;
  }
  const texture = new THREE.DataTexture(data, size, size);
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
  texture.magFilter = THREE.LinearFilter;
  texture.minFilter = THREE.LinearMipmapLinearFilter;
  texture.generateMipmaps = true;
  texture.needsUpdate = true;
  return texture;
}
