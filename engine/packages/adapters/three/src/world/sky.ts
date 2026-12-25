import * as THREE from 'three';
import type { SkyLight } from '@yuri3d/world';
import { NOISE_GLSL } from './materials.ts';

/**
 * Clouds as a painter lays them in: towering banks along the horizon with bright, billowed tops and cool
 * undersides, and torn sheets overhead. Each is lit by looking a little way toward the sun for more cloud.
 */
const PAINTED_CLOUDS_GLSL = /* glsl */ `
float yHash3(vec3 p) { p = fract(p * vec3(0.1031, 0.1030, 0.0973)); p += dot(p, p.yxz + 33.33); return fract((p.x + p.y) * p.z); }
float yNoise3(vec3 p) {
  vec3 i = floor(p); vec3 f = fract(p); f = f * f * (3.0 - 2.0 * f);
  return mix(mix(mix(yHash3(i), yHash3(i + vec3(1,0,0)), f.x), mix(yHash3(i + vec3(0,1,0)), yHash3(i + vec3(1,1,0)), f.x), f.y),
             mix(mix(yHash3(i + vec3(0,0,1)), yHash3(i + vec3(1,0,1)), f.x), mix(yHash3(i + vec3(0,1,1)), yHash3(i + vec3(1,1,1)), f.x), f.y), f.z);
}
/** Rounded lumps: noise folded about its middle, so edges billow outward. */
float yBillow(vec3 p) {
  float s = 0.0; float a = 0.5;
  for (int i = 0; i < 5; i++) { s += a * (1.0 - abs(yNoise3(p) * 2.0 - 1.0)); p = p * 2.07 + 11.3; a *= 0.5; }
  return s;
}
float yBank(vec3 d, float drift) {
  vec2 ring = normalize(d.xz);
  // Where along the horizon a bank stands, and how high.
  float tall = yNoise3(vec3(ring * 1.7, drift * 0.4 + 3.0));
  float top = 0.12 + 0.5 * smoothstep(0.3, 0.75, tall) + 0.12 * uClouds;
  float body = yBillow(vec3(ring * 3.4, d.y * 5.2 + drift));
  return body - 0.34 - smoothstep(0.0, top, d.y) * 0.52 - smoothstep(top * 0.9, top * 1.4, d.y);
}
/** Overhead: a few large masses, their edges broken into puffs. */
float ySheet(vec2 uv) { return (yNoise(uv * 0.8) * 0.64 + yNoise(uv * 1.7 + 7.0) * 0.36) * 0.7 + yBillow(vec3(uv * 1.9, uTime * 0.004)) * 0.36; }
void yPaintClouds(inout vec3 col, vec3 d, float sd, float day) {
  float h = d.y;
  float drift = uTime * 0.0016;
  float dim = 0.05 + 0.95 * day;
  float low = 1.0 - smoothstep(0.05, 0.4, uSunDir.y);
  vec3 bright = mix(vec3(0.94, 0.95, 0.97), uSunColor * vec3(1.12, 0.96, 0.88), 0.3 + 0.45 * low) * mix(1.0, 0.6, uGrey) * dim;
  bright = mix(bright, vec3(0.13, 0.17, 0.28) * mix(1.0, 0.6, uGrey), uNight);
  vec3 cool = mix(mix(uHorizon, uZenith, 0.45) * 1.05, vec3(0.34, 0.37, 0.43), uGrey) * dim + vec3(0.012, 0.016, 0.03) * uNight;
  vec3 paint = col;
  // Sheets overhead.
  if (h > 0.05) {
    vec2 uv = d.xz / (h + 0.28) * 0.95 + uWind * uTime * 0.0012;
    float n = ySheet(uv);
    float edge = 0.635 - uClouds * 0.36;
    float cover = smoothstep(edge, edge + 0.09, n);
    float ahead = ySheet(uv + normalize(uSunDir.xz + 1e-4) * 0.11);
    float puff = yBillow(vec3(uv * 4.3, 2.0));
    float lit = clamp(0.66 + (n - ahead) * 2.8 + (puff - 0.6) * 1.5 - smoothstep(edge + 0.05, edge + 0.24, n) * 0.4, 0.0, 1.0);
    paint = mix(paint, mix(cool, bright, lit), cover * smoothstep(0.05, 0.24, h) * 0.86);
  }
  // Banks on the horizon.
  float bank = yBank(d, drift);
  if (bank > -0.04 && h < 0.8) {
    float cover = smoothstep(0.0, 0.055, bank);
    vec3 toward = normalize(d + (uSunDir + vec3(0.0, 0.35, 0.0)) * 0.055);
    float lit = smoothstep(-0.05, 0.13, bank - yBank(toward, drift) + 0.02);
    vec3 cloud = mix(cool, bright, lit);
    cloud += uSunColor * pow(sd, 10.0) * 0.6 * day * (1.0 - smoothstep(0.0, 0.16, bank));
    // Their feet are lost in the haze.
    cloud = mix(uHorizon, cloud, smoothstep(-0.01, 0.15, h) * 0.86);
    paint = mix(paint, cloud, cover * (1.0 - uGrey * 0.4));
  }
  col = mix(col, paint, uVivid);
}
`;

/**
 * The sky: a dome that follows the camera, its colour from the time and weather, with the sun, the
 * moon in its phase, stars at night and clouds drifting with the wind. Its horizon is the fog's
 * colour, so far ground fades into it with no seam. A blurred copy lights shiny surfaces.
 */
export class SkyDome {
  readonly mesh: THREE.Mesh<THREE.SphereGeometry, THREE.ShaderMaterial>;
  private readonly uniforms: Record<string, THREE.IUniform>;
  private readonly envScene = new THREE.Scene();
  private readonly envMesh: THREE.Mesh<THREE.SphereGeometry, THREE.ShaderMaterial>;
  private readonly pmrem: THREE.PMREMGenerator;
  private envTarget: THREE.WebGLRenderTarget | null = null;
  private envKey = '';
  private envAt = -Infinity;

  constructor(renderer: THREE.WebGLRenderer) {
    this.uniforms = {
      uSunDir: { value: new THREE.Vector3(0, 1, 0) },
      uMoonDir: { value: new THREE.Vector3(0, -1, 0) },
      uZenith: { value: new THREE.Color(0.2, 0.35, 0.7) },
      uHorizon: { value: new THREE.Color(0.7, 0.75, 0.8) },
      uSunColor: { value: new THREE.Color(1, 0.95, 0.9) },
      uClouds: { value: 0.2 },
      uGrey: { value: 0 },
      uNight: { value: 0 },
      uMoonPhase: { value: 0.5 },
      uTime: { value: 0 },
      uWind: { value: new THREE.Vector2(1, 0) },
      uHaze: { value: 0 },
      uFlash: { value: 0 },
      uCityGlow: { value: 0.5 },
      uVivid: { value: 0 },
    };
    const material = new THREE.ShaderMaterial({
      uniforms: this.uniforms,
      side: THREE.BackSide,
      depthWrite: false,
      depthTest: false,
      fog: false,
      vertexShader: /* glsl */ `
varying vec3 vDir;
void main() {
  vDir = position;
  vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  gl_Position = p.xyww;
}`,
      fragmentShader: /* glsl */ `
uniform vec3 uSunDir;
uniform vec3 uMoonDir;
uniform vec3 uZenith;
uniform vec3 uHorizon;
uniform vec3 uSunColor;
uniform float uClouds;
uniform float uGrey;
uniform float uNight;
uniform float uMoonPhase;
uniform float uTime;
uniform vec2 uWind;
uniform float uHaze;
uniform float uFlash;
uniform float uCityGlow;
uniform float uVivid;
varying vec3 vDir;
${NOISE_GLSL}
${PAINTED_CLOUDS_GLSL}
float hash3(vec3 p) { p = fract(p * 0.3183099 + 0.1); p *= 17.0; return fract(p.x * p.y * p.z * (p.x + p.y + p.z)); }
void main() {
  vec3 d = normalize(vDir);
  float h = d.y;
  vec3 col = mix(uHorizon, uZenith, pow(smoothstep(-0.02, 0.55, h), 0.55));
  if (h < 0.0) col = uHorizon * mix(1.0, 0.75, smoothstep(0.0, -0.25, h));
  // Soft urban light-pollution horizon bounce at night (cities glow warm/indigo along the skyline).
  if (uNight > 0.01 && uCityGlow > 0.01) {
    float horizonGlow = exp(-abs(h) * 8.5) * uNight * uCityGlow * (0.65 + 0.35 * uClouds);
    vec3 cityTint = mix(vec3(0.08, 0.05, 0.13), vec3(0.16, 0.10, 0.09), 0.5 + 0.5 * sin(atan(d.x, d.z) * 3.0));
    col += cityTint * horizonGlow;
  }
  float day = smoothstep(-0.12, 0.1, uSunDir.y);
  float sd = max(dot(d, uSunDir), 0.0);
  float clear = 1.0 - uClouds * 0.85;
  // Golden-hour & daytime Mie scattering halo + solar disc.
  col += uSunColor * (pow(sd, 4.0) * 0.14 + pow(sd, 24.0) * 0.35 + pow(sd, 96.0) * 0.55) * day * clear;
  col += uSunColor * smoothstep(0.99955, 0.9998, sd) * 30.0 * clear * step(-0.02, uSunDir.y);
  // Multi-magnitude tinted twinkling stars, faded near the bright urban horizon.
  if (uNight > 0.01 && h > 0.02) {
    vec3 cell = floor(d * 340.0);
    float s0 = hash3(cell);
    float star = smoothstep(0.9962, 0.9994, s0);
    float mag = 0.5 + 1.8 * pow(clamp((s0 - 0.9962) / 0.0038, 0.0, 1.0), 2.0);
    float tw = 0.65 + 0.35 * sin(uTime * (2.2 + hash3(cell + 3.0) * 2.5) + hash3(cell + 7.0) * 40.0);
    float tintH = hash3(cell + 13.0);
    vec3 starCol = tintH < 0.33 ? vec3(0.82, 0.88, 1.0) : tintH < 0.66 ? vec3(1.0, 0.97, 0.92) : vec3(1.0, 0.86, 0.72);
    float horizonFade = smoothstep(0.02, 0.22 + uCityGlow * 0.12, h);
    col += starCol * star * mag * tw * uNight * (1.0 - uClouds * 0.95) * horizonFade * 1.5;
  }
  // The moon: a disc lit by its phase, with a cool atmospheric halo.
  float md = dot(d, uMoonDir);
  if (uMoonDir.y > -0.05) {
    float mHalo = pow(max(md, 0.0), 22.0) * 0.09 + pow(max(md, 0.0), 180.0) * 0.25;
    col += vec3(0.55, 0.68, 0.95) * mHalo * uNight * (1.0 - uClouds * 0.7);
  }
  if (md > 0.9985 && uMoonDir.y > -0.05) {
    vec3 up = abs(uMoonDir.y) < 0.99 ? vec3(0.0, 1.0, 0.0) : vec3(1.0, 0.0, 0.0);
    vec3 right = normalize(cross(up, uMoonDir));
    float x = dot(d - uMoonDir, right) / 0.0545;
    float lit = uMoonPhase < 0.5 ? step(1.0 - uMoonPhase * 4.0, x) : step(x, 3.0 - uMoonPhase * 4.0);
    float disc = smoothstep(0.9985, 0.99865, md);
    col = mix(col, vec3(0.96, 0.94, 0.88) * (0.25 + 0.75 * lit) * mix(2.4, 1.2, day), disc * (1.0 - uClouds * 0.8));
  }
  // Two-layer clouds: high wispy cirrus + lower backlit cumulus with warm night city bounce.
  if (uVivid > 0.0 && h > -0.03) yPaintClouds(col, d, sd, day);
  if (h > 0.0 && uVivid < 1.0) {
    vec2 windDrift = uWind * uTime * 0.0012;
    if (uClouds > 0.02) {
      vec2 uv = d.xz / (h + 0.12) * 1.55 + windDrift;
      float n = yFbm(uv) * 0.72 + yFbm(uv * 3.1 + 4.0) * 0.28;
      float cover = smoothstep(1.0 - uClouds * 0.95, 1.12 - uClouds * 0.6, n);
      float thick = smoothstep(0.3, 1.0, n);
      vec3 lit = mix(vec3(0.96), uSunColor, 0.38) * mix(1.0, 0.55, uGrey) * (0.1 + 0.9 * day);
      vec3 shade = mix(uHorizon, vec3(0.32, 0.35, 0.4), uGrey) * (0.07 + 0.93 * day);
      vec3 nightBounce = vec3(0.16, 0.11, 0.18) * uNight * uCityGlow * (1.0 - smoothstep(0.05, 0.65, h));
      vec3 silverLining = uSunColor * pow(sd, 10.0) * 0.5 * day * (1.0 - thick) + vec3(0.5, 0.65, 0.95) * pow(max(md, 0.0), 16.0) * 0.25 * uNight * (1.0 - thick);
      vec3 cloud = mix(lit, shade, thick * (0.42 + 0.58 * uGrey)) + silverLining + nightBounce;
      col = mix(col, cloud, cover * smoothstep(0.0, 0.12, h) * (1.0 - uVivid));
    }
    // High wispy cirrus streaks even on clear skies.
    vec2 cuv = d.xz / (h + 0.22) * vec2(0.85, 2.4) + windDrift * 0.45 + 9.2;
    float cirrus = smoothstep(0.58, 0.85, yFbm(cuv)) * (0.14 + 0.18 * uClouds) * smoothstep(0.04, 0.28, h);
    vec3 cirrusCol = mix(vec3(0.14, 0.17, 0.26) + vec3(0.08, 0.05, 0.09) * uCityGlow, mix(vec3(0.95), uSunColor, 0.45), day);
    col = mix(col, cirrusCol, cirrus * (1.0 - uGrey * 0.7) * (1.0 - uVivid));
  }
  col = mix(col, uHorizon, uHaze);
  col += vec3(0.75, 0.8, 1.0) * uFlash;
  gl_FragColor = vec4(col, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
}`,
    });
    this.mesh = new THREE.Mesh(new THREE.SphereGeometry(1, 32, 16), material);
    this.mesh.frustumCulled = false;
    this.mesh.renderOrder = -1000;
    this.mesh.name = 'sky';
    this.envMesh = new THREE.Mesh(this.mesh.geometry, material);
    this.envMesh.scale.setScalar(100);
    this.envScene.add(this.envMesh);
    this.pmrem = new THREE.PMREMGenerator(renderer);
  }

  /** Sets urban night light-pollution strength (0 for rural villages, 1 for dense cities). */
  setCityGlow(glow: number): void {
    this.uniforms['uCityGlow']!.value = Math.max(0, Math.min(1.5, glow));
  }

  /** How far the sky is painted, with deep blue and banks of cloud, 0 to 1. */
  setVivid(vivid: number): void {
    this.uniforms['uVivid']!.value = vivid;
  }

  /** Follows the camera and takes this moment's sky. */
  update(camera: THREE.Camera, light: SkyLight, moonPhase: number, wind: [number, number], seconds: number, flash: number): void {
    const u = this.uniforms;
    this.mesh.position.copy(camera.position);
    this.mesh.scale.setScalar(10);
    (u['uSunDir']!.value as THREE.Vector3).set(...light.sun);
    (u['uMoonDir']!.value as THREE.Vector3).set(...light.moon);
    (u['uZenith']!.value as THREE.Color).setRGB(...light.skyColor);
    (u['uHorizon']!.value as THREE.Color).setRGB(...light.fogColor);
    const sunAltitude = light.sun[1];
    const warm = 1 - Math.min(1, Math.max(0, (sunAltitude - 0.02) / 0.33));
    (u['uSunColor']!.value as THREE.Color).setRGB(1, 0.95 - warm * 0.35, 0.9 - warm * 0.55);
    u['uClouds']!.value = light.clouds;
    u['uGrey']!.value = Math.min(1, Math.max(0, (light.turbidity - 2.5) / 9.5));
    u['uNight']!.value = light.night;
    u['uMoonPhase']!.value = moonPhase;
    u['uTime']!.value = seconds;
    (u['uWind']!.value as THREE.Vector2).set(wind[0], wind[1]);
    // Thick air hides the sky as it hides the hills.
    u['uHaze']!.value = Math.min(1, Math.max(0, (light.fogDensity - 0.0004) * 420));
    u['uFlash']!.value = flash;
  }

  /**
   * The light the sky casts on shiny and rough things, made again when it has changed enough, at
   * most every few seconds, because blurring it costs a few milliseconds.
   */
  environment(renderer: THREE.WebGLRenderer, light: SkyLight, seconds: number): THREE.Texture | null {
    const key = [this.uniforms['uVivid']!.value as number, ...light.sun.map((v) => v.toFixed(2)), light.clouds.toFixed(2), light.night.toFixed(2), light.fogDensity.toFixed(4)].join(',');
    if ((key === this.envKey || seconds - this.envAt < 3) && this.envTarget) return this.envTarget.texture;
    this.envKey = key;
    this.envAt = seconds;
    const previous = renderer.getRenderTarget();
    const flash = this.uniforms['uFlash']!.value as number;
    this.uniforms['uFlash']!.value = 0;
    const target = this.pmrem.fromScene(this.envScene, 0.04, 0.1, 1000, { size: 128 });
    this.uniforms['uFlash']!.value = flash;
    renderer.setRenderTarget(previous);
    this.envTarget?.dispose();
    this.envTarget = target;
    return target.texture;
  }

  dispose(): void {
    this.mesh.removeFromParent();
    this.mesh.geometry.dispose();
    this.mesh.material.dispose();
    this.envTarget?.dispose();
    this.pmrem.dispose();
  }
}

/**
 * Rain as streaks and snow as flakes, in a box that moves with the camera. Each falls through it and
 * starts again at the top; none fall under a roof, by the map of what covers each metre.
 */
export class Precipitation {
  readonly rain: THREE.LineSegments<THREE.BufferGeometry, THREE.ShaderMaterial>;
  readonly snow: THREE.Points<THREE.BufferGeometry, THREE.ShaderMaterial>;
  private readonly shared: Record<string, THREE.IUniform>;

  constructor(cover: THREE.Texture, coverInfo: { value: THREE.Vector3 }, drops = 14000, flakes = 9000) {
    const box = 36;
    this.shared = {
      uCentre: { value: new THREE.Vector3() },
      uBox: { value: box },
      uTime: { value: 0 },
      uAmount: { value: 0 },
      uWind: { value: new THREE.Vector2() },
      uCover: { value: cover },
      uCoverInfo: coverInfo,
      uColor: { value: new THREE.Color(0.7, 0.75, 0.8) },
    };
    const seeds = (count: number, perVertex: number) => {
      const out = new Float32Array(count * perVertex * 4);
      let s = 77;
      const random = () => ((s = (s * 16807) % 2147483647) / 2147483647);
      for (let i = 0; i < count; i++) {
        const a = random();
        const b = random();
        const c = random();
        const d = random();
        for (let k = 0; k < perVertex; k++) out.set([a, b, c, d], (i * perVertex + k) * 4);
      }
      return out;
    };
    const fall = /* glsl */ `
uniform vec3 uCentre;
uniform float uBox;
uniform float uTime;
uniform float uAmount;
uniform vec2 uWind;
uniform sampler2D uCover;
uniform vec3 uCoverInfo;
attribute vec4 seed;
varying float vAlpha;
float coverAt(vec2 p) {
  vec2 cell = (p - uCoverInfo.xy) / uCoverInfo.z;
  ivec2 size = textureSize(uCover, 0);
  if (cell.x < 0.0 || cell.y < 0.0 || cell.x >= float(size.x) || cell.y >= float(size.y)) return -1.0e4;
  return texelFetch(uCover, ivec2(cell), 0).r;
}
vec3 fallen(float speed, float drift) {
  float y = uBox - mod(seed.y * uBox + uTime * speed * (0.8 + 0.4 * seed.z), uBox);
  vec2 xz = vec2(seed.x, seed.w) * uBox + uWind * drift * (uBox - y) / speed;
  xz += vec2(sin(uTime * 0.7 + seed.z * 30.0), cos(uTime * 0.6 + seed.x * 30.0)) * drift * 0.15;
  vec3 base = uCentre - vec3(uBox * 0.5, uBox * 0.35, uBox * 0.5);
  vec3 p = vec3(mod(xz.x - base.x, uBox), y, mod(xz.y - base.z, uBox));
  return base + p;
}`;
    const rainGeometry = new THREE.BufferGeometry();
    rainGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(drops * 2 * 3), 3));
    rainGeometry.setAttribute('seed', new THREE.BufferAttribute(seeds(drops, 2), 4));
    rainGeometry.setAttribute('end', new THREE.BufferAttribute(new Float32Array(drops * 2).map((_, i) => i % 2), 1));
    this.rain = new THREE.LineSegments(rainGeometry, new THREE.ShaderMaterial({
      uniforms: this.shared,
      transparent: true,
      depthWrite: false,
      vertexShader: /* glsl */ `${fall}
attribute float end;
void main() {
  vec3 p = fallen(9.0, 1.0);
  vec3 velocity = normalize(vec3(uWind.x, -9.0, uWind.y));
  p += velocity * end * 0.55;
  float show = step(seed.z, uAmount) * step(coverAt(p.xz), p.y);
  vAlpha = show * (0.25 + 0.2 * seed.w);
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  vAlpha *= smoothstep(0.5, 2.0, -mv.z);
  gl_Position = projectionMatrix * mv;
}`,
      fragmentShader: /* glsl */ `
uniform vec3 uColor;
varying float vAlpha;
void main() {
  if (vAlpha < 0.01) discard;
  gl_FragColor = vec4(uColor, vAlpha);
  #include <colorspace_fragment>
}`,
    }));
    const snowGeometry = new THREE.BufferGeometry();
    snowGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(flakes * 3), 3));
    snowGeometry.setAttribute('seed', new THREE.BufferAttribute(seeds(flakes, 1), 4));
    this.snow = new THREE.Points(snowGeometry, new THREE.ShaderMaterial({
      uniforms: this.shared,
      transparent: true,
      depthWrite: false,
      vertexShader: /* glsl */ `${fall}
void main() {
  vec3 p = fallen(1.1, 0.8);
  float show = step(seed.z, uAmount) * step(coverAt(p.xz), p.y);
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  vAlpha = show * smoothstep(0.3, 1.5, -mv.z);
  gl_PointSize = (2.0 + seed.w * 2.5) * 30.0 / max(1.0, -mv.z);
  gl_Position = projectionMatrix * mv;
}`,
      fragmentShader: /* glsl */ `
varying float vAlpha;
void main() {
  vec2 c = gl_PointCoord - 0.5;
  float a = smoothstep(0.5, 0.15, length(c)) * vAlpha * 0.85;
  if (a < 0.01) discard;
  gl_FragColor = vec4(vec3(0.95), a);
  #include <colorspace_fragment>
}`,
    }));
    for (const object of [this.rain, this.snow]) {
      object.frustumCulled = false;
      object.name = object === this.rain ? 'rain' : 'snow';
    }
  }

  update(centre: THREE.Vector3, rain: number, snow: number, wind: [number, number], seconds: number, brightness: number): void {
    this.shared['uCentre']!.value.copy(centre);
    this.shared['uTime']!.value = seconds;
    (this.shared['uWind']!.value as THREE.Vector2).set(wind[0], wind[1]);
    (this.shared['uColor']!.value as THREE.Color).setRGB(0.55 + 0.3 * brightness, 0.6 + 0.3 * brightness, 0.65 + 0.3 * brightness);
    this.rain.visible = rain > 0.01;
    this.snow.visible = snow > 0.01;
    this.shared['uAmount']!.value = Math.max(rain, snow);
  }

  dispose(): void {
    for (const object of [this.rain, this.snow]) {
      object.removeFromParent();
      object.geometry.dispose();
      object.material.dispose();
    }
  }
}
