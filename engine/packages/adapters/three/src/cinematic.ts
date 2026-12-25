import * as THREE from 'three';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { FullScreenQuad } from 'three/addons/postprocessing/Pass.js';
import type { ArtProfile } from '@yuri3d/schema';

/**
 * The cinematic look an art profile can ask for (`cinematic`): the scene is drawn once off the
 * canvas with its depth, and from those two pictures come soft contact shade, haze that pools in low
 * ground and glows toward the sun, shafts of light, bloom, and a colour grade. No extra pass draws the
 * scene, so its cost depends on the size of the frame and not on what is in it.
 *
 * A pixel's alpha says how much shade it takes: a character writes 0, which keeps a face clean.
 */

export type CinematicLook = NonNullable<ArtProfile['cinematic']>;

const VERTEX = /* glsl */ `
varying vec2 vUv;
void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }`;

const DEPTH_GLSL = /* glsl */ `
uniform highp sampler2D tDepth;
uniform mat4 uProjInv;
vec3 yView(vec2 uv, float depth) {
  vec4 p = uProjInv * vec4(vec3(uv, depth) * 2.0 - 1.0, 1.0);
  return p.xyz / p.w;
}
vec3 yViewAt(vec2 uv) { return yView(uv, texture2D(tDepth, uv).r); }`;

/** Shade where surfaces meet, from a ring of depths round each pixel. Writes shade and distance. */
const SHADE = /* glsl */ `
uniform vec2 uTexel;
uniform float uProjY;
uniform float uRadius;
uniform float uStrength;
varying vec2 vUv;
${DEPTH_GLSL}
const int TAPS = 12;
void main() {
  float depth = texture2D(tDepth, vUv).r;
  if (depth >= 1.0) { gl_FragColor = vec4(1.0, 1e4, 0.0, 1.0); return; }
  vec3 p = yView(vUv, depth);
  // The nearer neighbour on each side, so a normal at an edge does not bend across it.
  vec3 r = yViewAt(vUv + vec2(uTexel.x, 0.0)) - p; vec3 l = p - yViewAt(vUv - vec2(uTexel.x, 0.0));
  vec3 u = yViewAt(vUv + vec2(0.0, uTexel.y)) - p; vec3 d = p - yViewAt(vUv - vec2(0.0, uTexel.y));
  vec3 n = normalize(cross(abs(r.z) < abs(l.z) ? r : l, abs(u.z) < abs(d.z) ? u : d));
  float reach = min(uRadius * uProjY * 0.5 / -p.z, 0.18);
  float aspect = uTexel.x / uTexel.y;
  float spin = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715)))) * 6.2831853;
  float sum = 0.0;
  for (int i = 0; i < TAPS; i++) {
    float t = (float(i) + 0.5) / float(TAPS);
    float a = spin + t * 6.2831853 * 3.0;
    vec3 v = yViewAt(vUv + vec2(cos(a) * aspect, sin(a)) * reach * t) - p;
    float vv = dot(v, v);
    float near = max(0.0, 1.0 - vv / (uRadius * uRadius));
    sum += near * near * max(0.0, dot(v, n) - 0.004 * -p.z - 0.01) / (sqrt(vv) + 0.02);
  }
  float shade = max(0.0, 1.0 - sum * 2.6 * uStrength / float(TAPS));
  // Small far detail would shimmer.
  gl_FragColor = vec4(mix(shade, 1.0, smoothstep(60.0, 140.0, -p.z)), -p.z, 0.0, 1.0);
}`;

/** Blurs the shade along one axis without crossing an edge in depth. */
const SMOOTH = /* glsl */ `
uniform sampler2D tShade;
uniform vec2 uStep;
varying vec2 vUv;
void main() {
  vec2 c = texture2D(tShade, vUv).rg;
  float sum = c.r; float total = 1.0;
  for (int i = -3; i <= 3; i++) {
    if (i == 0) continue;
    vec2 s = texture2D(tShade, vUv + uStep * float(i)).rg;
    float w = exp(-abs(s.g - c.g) * 14.0 / max(1.0, c.g * 0.25)) * (1.0 - abs(float(i)) * 0.18);
    sum += s.r * w; total += w;
  }
  gl_FragColor = vec4(sum / total, c.g, 0.0, 1.0);
}`;

/** Light spreading out from the sun wherever the sky shows past what stands before it. */
const SHAFTS = /* glsl */ `
uniform sampler2D tScene;
uniform highp sampler2D tDepth;
uniform vec2 uSun;
uniform float uAspect;
varying vec2 vUv;
void main() {
  vec2 toSun = uSun - vUv;
  vec2 stride = toSun * 0.8 / 28.0;
  vec2 at = vUv + stride * fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
  vec3 sum = vec3(0.0); float weight = 1.0; float total = 0.0;
  for (int i = 0; i < 28; i++) {
    if (at.x > 0.0 && at.x < 1.0 && at.y > 0.0 && at.y < 1.0) {
      float sky = step(1.0, texture2D(tDepth, at).r);
      vec2 off = (at - uSun) * vec2(uAspect, 1.0);
      sum += min(texture2D(tScene, at).rgb, vec3(3.0)) * sky * exp(-dot(off, off) * 9.0) * weight;
    }
    total += weight; weight *= 0.965; at += stride;
  }
  gl_FragColor = vec4(sum / total, 1.0);
}`;

const COMPOSE = /* glsl */ `
uniform sampler2D tScene;
uniform sampler2D tShade;
uniform sampler2D tShafts;
uniform mat4 uViewInv;
uniform vec3 uEye;
uniform vec3 uSunDir;
uniform vec3 uSunColor;
uniform vec3 uHazeColor;
uniform vec3 uShadeTint;
/** Density at the base, how fast it thins with height, the base's height, the glow toward the sun. */
uniform vec4 uHaze;
uniform float uShafts;
varying vec2 vUv;
${DEPTH_GLSL}
void main() {
  vec4 scene = texture2D(tScene, vUv);
  float depth = texture2D(tDepth, vUv).r;
  bool sky = depth >= 1.0;
  vec3 col = scene.rgb;
  if (!sky) {
    float shade = mix(1.0, texture2D(tShade, vUv).r, smoothstep(0.1, 0.6, scene.a));
    // Shade is never grey: what light is left there came from the sky.
    col *= mix(uShadeTint, vec3(1.0), shade);
  }
  vec3 view = yView(vUv, sky ? 0.99999 : depth);
  vec3 ray = mat3(uViewInv) * view;
  float dist = sky ? 1400.0 : length(ray);
  ray = normalize(ray);
  float eye = uHaze.x * exp(-clamp((uEye.y - uHaze.z) * uHaze.y, -3.0, 40.0));
  float k = ray.y * uHaze.y;
  float amount = eye * (abs(k * dist) < 1e-3 ? dist : (1.0 - exp(-clamp(k * dist, -30.0, 30.0))) / k);
  float haze = (1.0 - exp(-max(0.0, amount))) * (sky ? 0.75 : 1.0);
  float toward = max(0.0, dot(ray, uSunDir));
  // Cooler with the sun behind, warmer looking toward it, as air is.
  vec3 air = uHazeColor * mix(vec3(0.72, 0.88, 1.12), vec3(1.0), 0.35 + 0.65 * (dot(ray, uSunDir) * 0.5 + 0.5));
  vec3 lit = air + uSunColor * (pow(toward, 3.0) * 0.22 + pow(toward, 14.0) * 0.5) * uHaze.w;
  // Nothing within arm's reach is hazed, so a character in the foreground keeps her colours.
  col = mix(col, lit, min(haze, 0.92) * smoothstep(3.0, 30.0, dist));
  col += texture2D(tShafts, vUv).rgb * uShafts;
  gl_FragColor = vec4(max(col, 0.0), 1.0);
}`;

const FINISH = /* glsl */ `
uniform sampler2D tFrame;
uniform vec2 uTexel;
uniform vec4 uGrade; // contrast, saturation, vignette, sharpen
uniform vec3 uLow;
uniform vec3 uHigh;
varying vec2 vUv;
#include <tonemapping_pars_fragment>
vec3 yTone(vec3 c) {
#if TONE == 1
  return NeutralToneMapping(c);
#elif TONE == 2
  return ACESFilmicToneMapping(c);
#elif TONE == 3
  return AgXToneMapping(c);
#else
  return clamp(c * toneMappingExposure, 0.0, 1.0);
#endif
}
vec3 yEncode(vec3 c) { return mix(pow(c, vec3(0.41666)) * 1.055 - 0.055, c * 12.92, vec3(lessThanEqual(c, vec3(0.0031308)))); }
vec3 yAt(vec2 uv) { return yEncode(yTone(texture2D(tFrame, uv).rgb)); }
void main() {
  vec3 col = yAt(vUv);
  if (uGrade.w > 0.0) {
    vec3 a = yAt(vUv + vec2(uTexel.x, 0.0)); vec3 b = yAt(vUv - vec2(uTexel.x, 0.0));
    vec3 c = yAt(vUv + vec2(0.0, uTexel.y)); vec3 d = yAt(vUv - vec2(0.0, uTexel.y));
    vec3 lo = min(col, min(min(a, b), min(c, d))); vec3 hi = max(col, max(max(a, b), max(c, d)));
    // Held within its neighbours, so an outline gets no halo.
    col = clamp(col + (col * 4.0 - a - b - c - d) * uGrade.w * 0.25, lo, hi);
  }
  float l = dot(col, vec3(0.2126, 0.7152, 0.0722));
  col = mix(vec3(l), col, uGrade.y);
  col = mix(col, smoothstep(0.0, 1.0, col), uGrade.x);
  l = clamp(l, 0.0, 1.0);
  col += (uLow - 0.5) * (1.0 - l) * (1.0 - l) * 0.5 + (uHigh - 0.5) * l * (1.0 - l * 0.55) * 0.5;
  vec2 q = vUv - 0.5;
  col *= 1.0 - uGrade.z * smoothstep(0.18, 0.75, dot(q, q) * 1.6);
  // Less than one step of colour, so a smooth sky has no bands.
  col += (fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715)))) - 0.5) / 255.0;
  gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}`;

const TONE: Record<ArtProfile['toneMapping'], number> = { none: 0, neutral: 1, aces: 2, agx: 3 };

const pass = (fragmentShader: string, uniforms: Record<string, THREE.IUniform>, defines: Record<string, number> = {}) =>
  new THREE.ShaderMaterial({ vertexShader: VERTEX, fragmentShader, uniforms, defines, depthTest: false, depthWrite: false, toneMapped: false });

const flat = (type: THREE.TextureDataType = THREE.HalfFloatType) =>
  new THREE.WebGLRenderTarget(1, 1, { type, depthBuffer: false, minFilter: THREE.LinearFilter, magFilter: THREE.LinearFilter });

/** What the scene's light is doing this frame, which the haze and the shafts follow. */
export interface CinematicLight {
  /** From the ground toward the sun or moon. */
  direction: THREE.Vector3;
  color: THREE.Color;
  intensity: number;
  haze: THREE.Color;
}

export class CinematicPipeline {
  /** What the scene is drawn into, which shaders must be compiled for. */
  readonly target: THREE.WebGLRenderTarget;
  private readonly renderer: THREE.WebGLRenderer;
  private readonly shadeA = flat();
  private readonly shadeB = flat();
  private readonly shafts = flat();
  private readonly frame = flat();
  private readonly quad = new FullScreenQuad();
  private readonly bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), 0, 0.5, 1);
  private readonly shadePass: THREE.ShaderMaterial;
  private readonly smoothPass: THREE.ShaderMaterial;
  private readonly shaftsPass: THREE.ShaderMaterial;
  private readonly composePass: THREE.ShaderMaterial;
  private readonly finishPass: THREE.ShaderMaterial;
  private readonly sun = new THREE.Vector3();
  private readonly size = new THREE.Vector2(1, 1);
  private pixelRatio = 1;
  private look: CinematicLook = {};

  constructor(renderer: THREE.WebGLRenderer) {
    this.renderer = renderer;
    const depth = new THREE.DepthTexture(1, 1);
    this.target = new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, samples: 4, depthTexture: depth });
    const shared = { tDepth: { value: depth }, uProjInv: { value: new THREE.Matrix4() } };
    const texel = { value: new THREE.Vector2() };
    this.shadePass = pass(SHADE, { ...shared, uTexel: texel, uProjY: { value: 1 }, uRadius: { value: 1 }, uStrength: { value: 0 } });
    this.smoothPass = pass(SMOOTH, { tShade: { value: null }, uStep: { value: new THREE.Vector2() } });
    this.shaftsPass = pass(SHAFTS, { tScene: { value: this.target.texture }, tDepth: shared.tDepth, uSun: { value: new THREE.Vector2() }, uAspect: { value: 1 } });
    this.composePass = pass(COMPOSE, {
      ...shared, tScene: { value: this.target.texture }, tShade: { value: this.shadeA.texture }, tShafts: { value: this.shafts.texture },
      uViewInv: { value: new THREE.Matrix4() }, uEye: { value: new THREE.Vector3() }, uSunDir: { value: new THREE.Vector3(0, 1, 0) }, uSunColor: { value: new THREE.Color() }, uHazeColor: { value: new THREE.Color() },
      uShadeTint: { value: new THREE.Color(0.2, 0.24, 0.36) }, uHaze: { value: new THREE.Vector4(0, 0.05, 0, 0) }, uShafts: { value: 0 },
    });
    this.finishPass = pass(FINISH, {
      tFrame: { value: this.frame.texture }, uTexel: texel, uGrade: { value: new THREE.Vector4(0, 1, 0, 0) },
      uLow: { value: new THREE.Color(0.5, 0.5, 0.5) }, uHigh: { value: new THREE.Color(0.5, 0.5, 0.5) }, toneMappingExposure: { value: 1 },
    }, { TONE: 0 });
  }

  configure(profile: ArtProfile): void {
    const look = this.look = profile.cinematic ?? {};
    this.bloom.strength = profile.bloom?.strength ?? 0;
    this.bloom.radius = profile.bloom?.radius ?? 0.5;
    this.bloom.threshold = profile.bloom?.threshold ?? 1;
    this.shadePass.uniforms['uRadius']!.value = look.shade?.radius ?? 0.8;
    this.shadePass.uniforms['uStrength']!.value = look.shade?.strength ?? 0;
    const grade = look.grade;
    (this.finishPass.uniforms['uGrade']!.value as THREE.Vector4).set(grade?.contrast ?? 0, grade?.saturation ?? 1, grade?.vignette ?? 0, grade?.sharpen ?? 0);
    // Split-tone colours are read as they are written, about the middle grey that changes nothing.
    (this.finishPass.uniforms['uLow']!.value as THREE.Color).set(grade?.shadows ?? '#808080').convertLinearToSRGB();
    (this.finishPass.uniforms['uHigh']!.value as THREE.Color).set(grade?.highlights ?? '#808080').convertLinearToSRGB();
    this.finishPass.uniforms['toneMappingExposure']!.value = profile.exposure;
    if (this.finishPass.defines['TONE'] !== TONE[profile.toneMapping]) {
      this.finishPass.defines['TONE'] = TONE[profile.toneMapping];
      this.finishPass.needsUpdate = true;
    }
  }

  setSize(width: number, height: number, pixelRatio: number): void {
    if (this.size.x === width && this.size.y === height && this.pixelRatio === pixelRatio) return;
    this.size.set(width, height);
    this.pixelRatio = pixelRatio;
    const w = Math.max(1, Math.floor(width * pixelRatio));
    const h = Math.max(1, Math.floor(height * pixelRatio));
    this.target.setSize(w, h);
    this.frame.setSize(w, h);
    for (const target of [this.shadeA, this.shadeB]) target.setSize(Math.ceil(w / 2), Math.ceil(h / 2));
    this.shafts.setSize(Math.ceil(w / 4), Math.ceil(h / 4));
    this.bloom.setSize(w, h);
    (this.finishPass.uniforms['uTexel']!.value as THREE.Vector2).set(1 / w, 1 / h);
  }

  private draw(material: THREE.ShaderMaterial, target: THREE.WebGLRenderTarget | null): void {
    this.quad.material = material;
    this.renderer.setRenderTarget(target);
    this.quad.render(this.renderer);
  }

  render(scene: THREE.Scene, camera: THREE.PerspectiveCamera, light: CinematicLight): void {
    const { renderer, look } = this;
    const previous = renderer.getRenderTarget();
    const autoClear = renderer.autoClear;
    renderer.setRenderTarget(this.target);
    renderer.clear();
    renderer.render(scene, camera);
    renderer.autoClear = false;
    // The later passes are not the scene, so a shadow map asked for now waits for the next frame.
    (this.composePass.uniforms['uProjInv']!.value as THREE.Matrix4).copy(camera.projectionMatrixInverse);
    if (look.shade?.strength) {
      this.shadePass.uniforms['uProjY']!.value = camera.projectionMatrix.elements[5]!;
      this.draw(this.shadePass, this.shadeA);
      const step = this.smoothPass.uniforms['uStep']!.value as THREE.Vector2;
      this.smoothPass.uniforms['tShade']!.value = this.shadeA.texture;
      this.draw(this.smoothPass, (step.set(1 / this.shadeA.width, 0), this.shadeB));
      this.smoothPass.uniforms['tShade']!.value = this.shadeB.texture;
      this.draw(this.smoothPass, (step.set(0, 1 / this.shadeA.height), this.shadeA));
    } else {
      renderer.setRenderTarget(this.shadeA);
      renderer.setClearColor(0xffffff, 1);
      renderer.clear();
      renderer.setClearColor(0x000000, 1);
    }

    const compose = this.composePass.uniforms;
    const sunDir = (compose['uSunDir']!.value as THREE.Vector3).copy(light.direction).normalize();
    this.sun.copy(sunDir).multiplyScalar(1000).add(camera.position).project(camera);
    const ahead = -(this.sun.copy(sunDir).transformDirection(camera.matrixWorldInverse).z);
    this.sun.copy(sunDir).multiplyScalar(1000).add(camera.position).project(camera);
    const off = Math.max(Math.abs(this.sun.x), Math.abs(this.sun.y));
    const strength = (look.shafts ?? 0) * THREE.MathUtils.smoothstep(ahead, 0.1, 0.5) * (1 - THREE.MathUtils.smoothstep(off, 1.2, 2.2)) * Math.min(1, light.intensity);
    compose['uShafts']!.value = strength;
    if (strength > 0) {
      (this.shaftsPass.uniforms['uSun']!.value as THREE.Vector2).set(this.sun.x * 0.5 + 0.5, this.sun.y * 0.5 + 0.5);
      this.shaftsPass.uniforms['uAspect']!.value = this.size.x / this.size.y;
      this.draw(this.shaftsPass, this.shafts);
    }
    (compose['uViewInv']!.value as THREE.Matrix4).copy(camera.matrixWorld);
    // Not `cameraPosition`, which in a full-screen pass is the pass's own camera's.
    (compose['uEye']!.value as THREE.Vector3).setFromMatrixPosition(camera.matrixWorld);
    (compose['uSunColor']!.value as THREE.Color).copy(light.color).multiplyScalar(Math.min(1.5, light.intensity));
    (compose['uHazeColor']!.value as THREE.Color).copy(light.haze);
    (compose['uHaze']!.value as THREE.Vector4).set(look.haze?.density ?? 0, look.haze?.falloff ?? 0.05, look.haze?.base ?? 0, look.haze?.glow ?? 0);
    this.draw(this.composePass, this.frame);
    if (this.bloom.strength > 0) this.bloom.render(renderer, this.shadeB, this.frame, 0, false);
    this.draw(this.finishPass, previous);
    renderer.autoClear = autoClear;
    renderer.setRenderTarget(previous);
  }

  dispose(): void {
    for (const target of [this.target, this.shadeA, this.shadeB, this.shafts, this.frame]) target.dispose();
    this.target.depthTexture?.dispose();
    for (const material of [this.shadePass, this.smoothPass, this.shaftsPass, this.composePass, this.finishPass]) material.dispose();
    this.bloom.dispose();
    this.quad.dispose();
  }
}
