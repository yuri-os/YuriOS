// Rendering looks: skin shader styles, lights, tone mapping, glow and colour grading. Runtime only; the VRM is not touched.
//   const look = new Look({ renderer, scene, vrm, lights: { sun, hemi, back } });      (after Wardrobe: it clones some materials)
//   look.set({ soft: 0.7, shadeColor: '#f0c3bb' });   look.preset('evening');   look.changed() -> what differs from "as built"
//   look.render(scene, camera) replaces renderer.render; it goes through a composer only while glow or grading is on.
// Skin has two shaders. 'toon' is the model's own MToon material with its shadow colour, edge softness, rim and highlight
// changed. 'real' swaps the two skin materials for a lit physical material whose light wraps round the form further in
// red than in blue (a cheap stand-in for light scattering under skin) and which has a soft sheen.
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

/** Every setting, at the value that leaves the model exactly as built. */
export const DEFAULTS = {
  skinMode: 'toon', tint: '#ffffff', shadeColor: '#e7d6d8', soft: 0.4, reach: 0, rim: 0, rimColor: '#ffd9c8', sphere: 1,
  rough: 0.5, sss: 0.6, fuzz: 0.35, skinShadows: false, outline: 1,
  key: 1, keyColor: '#ffffff', keyAz: 29, keyEl: 47, ambient: 1, ambientColor: '#f2ecff', back: 1, backColor: '#d7b6ed', env: 0,
  tone: 'none', exposure: 1, bloom: 0, bloomAt: 0.9, sat: 1, contrast: 1, warmth: 0, vignette: 0,
};

/** The panel, in order. mode: shown only for that skin shader. */
export const CONTROLS = [
  { head: 'Skin' },
  { key: 'skinMode', label: 'Skin shader', options: { toon: 'Toon (as built)', real: 'Soft realistic' } },
  { key: 'tint', label: 'Skin tone', color: true },
  { key: 'shadeColor', label: 'Shadow colour', color: true, mode: 'toon' },
  { key: 'soft', label: 'Shadow edge softness', min: 0, max: 1, mode: 'toon' },
  { key: 'reach', label: 'Shadow amount', min: -0.5, max: 0.5, mode: 'toon' },
  { key: 'rim', label: 'Edge glow', min: 0, max: 1, mode: 'toon' },
  { key: 'rimColor', label: 'Edge glow colour', color: true, mode: 'toon' },
  { key: 'sphere', label: 'Highlight', min: 0, max: 2, mode: 'toon' },
  { key: 'rough', label: 'Roughness', min: 0.2, max: 0.9, mode: 'real' },
  { key: 'sss', label: 'Light under the skin', min: 0, max: 1, mode: 'real' },
  { key: 'fuzz', label: 'Soft sheen', min: 0, max: 1, mode: 'real' },
  { key: 'skinShadows', label: 'Hair and clothes shadow the skin', check: true },
  { key: 'outline', label: 'Outline thickness (everything)', min: 0, max: 3 },
  { head: 'Light' },
  { key: 'key', label: 'Main light', min: 0, max: 2 },
  { key: 'keyColor', label: 'Main light colour', color: true },
  { key: 'keyAz', label: 'Main light: round her', min: -180, max: 180, step: 1 },
  { key: 'keyEl', label: 'Main light: height', min: 5, max: 85, step: 1 },
  { key: 'ambient', label: 'Ambient light', min: 0, max: 3 },
  { key: 'ambientColor', label: 'Ambient colour', color: true },
  { key: 'back', label: 'Back light', min: 0, max: 8 },
  { key: 'backColor', label: 'Back light colour', color: true },
  { key: 'env', label: 'Room reflections (shorts, tail, realistic skin)', min: 0, max: 2 },
  { head: 'Camera' },
  { key: 'tone', label: 'Tone mapping', options: { none: 'None (as built)', neutral: 'Neutral', aces: 'Filmic (ACES)', agx: 'Filmic soft (AgX)' } },
  { key: 'exposure', label: 'Exposure', min: 0.5, max: 2 },
  { key: 'bloom', label: 'Glow', min: 0, max: 1.5 },
  { key: 'bloomAt', label: 'Glow starts at brightness', min: 0.4, max: 1.5 },
  { key: 'sat', label: 'Saturation', min: 0, max: 2 },
  { key: 'contrast', label: 'Contrast', min: 0.7, max: 1.4 },
  { key: 'warmth', label: 'Warmth', min: -1, max: 1 },
  { key: 'vignette', label: 'Vignette', min: 0, max: 1 },
];

export const PRESETS = {
  recommended: { label: 'Recommended', set: { shadeColor: '#ec9f8e', soft: 0.6, reach: 0.06, rim: 0.3, rimColor: '#ffb9a2', keyColor: '#fff3e6', ambientColor: '#fff1ea',
    back: 1.8, bloom: 0.15, sat: 1.05 } },
  original: { label: 'As built', set: {} },
  soft: { label: 'Soft anime', set: { shadeColor: '#f1c2ba', soft: 0.65, rim: 0.3, rimColor: '#ffe3d8', back: 1.8, bloom: 0.2, sat: 1.05 } },
  warm: { label: 'Warm skin', set: { shadeColor: '#ec9f8e', soft: 0.5, reach: 0.06, rim: 0.45, rimColor: '#ffb9a2', keyColor: '#fff3e6', ambientColor: '#fff1ea', bloom: 0.15 } },
  cel: { label: 'Crisp cel', set: { shadeColor: '#dfb0b6', soft: 0.03, sphere: 0.5, outline: 1.8, sat: 1.1, contrast: 1.05 } },
  evening: { label: 'Evening sun', set: { shadeColor: '#d8958c', soft: 0.55, rim: 0.4, rimColor: '#ffb07a', key: 0.9, keyColor: '#ffc796', keyAz: 62, keyEl: 20,
    ambient: 0.75, ambientColor: '#bfaeea', back: 3, backColor: '#ff9d6e', tone: 'aces', exposure: 1.2, bloom: 0.4, warmth: 0.2, vignette: 0.35 } },
  night: { label: 'Night neon', set: { shadeColor: '#9f86d6', soft: 0.5, rim: 0.5, rimColor: '#ff7ad9', key: 0.8, keyColor: '#dfe4ff', ambient: 0.7, ambientColor: '#a9a6ee',
    back: 6, backColor: '#ff5fd0', bloom: 0.4, bloomAt: 0.85, vignette: 0.4 } },
  real: { label: 'Soft realistic skin', set: { skinMode: 'real', tint: '#ffeee6', skinShadows: true, back: 2, env: 0.25 } },
};

/** The look the page starts on, and the one "Reset look" returns to. DEFAULTS stays the model as built. */
export const START = 'recommended';

const TONE = { neutral: THREE.NeutralToneMapping, aces: THREE.ACESFilmicToneMapping, agx: THREE.AgXToneMapping };
// only the diffuse term: the specular term divides by the two cosines, so light on a surface facing away from the lamp
// gives huge values along the silhouette (seen as red sparkles once glow is on)
const WRAP_FROM = 'reflectedLight.directDiffuse += irradiance * BRDF_Lambert( material.diffuseContribution );';
const WRAP_TO = 'reflectedLight.directDiffuse += saturate( ( vec3( dot( geometryNormal, directLight.direction ) ) + uSkinWrap ) / ( vec3( 1.0 ) + uSkinWrap ) ) * directLight.color * BRDF_Lambert( material.diffuseContribution );';
const GRADE = {
  name: 'YuriGrade',
  uniforms: { tDiffuse: { value: null }, sat: { value: 1 }, contrast: { value: 1 }, warmth: { value: 0 }, vignette: { value: 0 } },
  vertexShader: 'varying vec2 vUv;\nvoid main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4( position, 1.0 ); }',
  fragmentShader: `uniform sampler2D tDiffuse; uniform float sat; uniform float contrast; uniform float warmth; uniform float vignette;
varying vec2 vUv;
void main() {
  vec4 c = texture2D( tDiffuse, vUv );
  vec3 col = c.rgb * vec3( 1.0 + 0.10 * warmth, 1.0, 1.0 - 0.14 * warmth );
  float l = dot( col, vec3( 0.2126, 0.7152, 0.0722 ) );
  col = mix( vec3( l ), col, sat );
  col = ( col - 0.5 ) * contrast + 0.5;
  col *= 1.0 - vignette * smoothstep( 0.3, 1.0, length( vUv - 0.5 ) * 1.5 );
  gl_FragColor = vec4( clamp( col, 0.0, 1.0 ), c.a );
}`,
};
const clamp = THREE.MathUtils.clamp, rad = THREE.MathUtils.degToRad;
const V2 = new THREE.Vector2();

export class Look {
  /** Without renderer, scene and lights it changes the character's materials only, for a body in someone else's scene.
   *  @param {{ renderer?: any, scene?: any, vrm: any, lights?: any, test?: boolean }} options */
  constructor({ renderer = null, scene = null, vrm, lights = null, test = false }) {
    Object.assign(this, { renderer, scene, lights, test });
    this.S = { ...DEFAULTS };
    this.post = true;                               // the page turns this off at its lowest quality level
    this.base = lights && { sun: lights.sun.intensity, sunAt: lights.sun.position.clone(), hemi: lights.hemi.intensity, back: lights.back.intensity };
    this.wrap = { value: new THREE.Vector3() };     // shared by both realistic skin materials
    this.skins = []; this.outlines = [];
    vrm.scene.traverse((o) => {
      if (!o.isMesh) return;
      const list = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of list) if (m.outlineWidthFactor > 0) this.outlines.push({ m, width: m.outlineWidthFactor });
      const slot = list.findIndex((m) => /_SKIN/.test(m.name) && m.shadeColorFactor && !m.isOutline);
      if (slot < 0) return;
      const t = list[slot];
      this.skins.push({ mesh: o, slot, toon: t, edge: list.find((m) => m.isOutline && m.name === t.name + ' (Outline)') || (list.length <= 2 ? list.find((m) => m.isOutline) : null) || null, real: null, a: {
        color: t.color.clone(), shade: t.shadeColorFactor.clone(), toony: t.shadingToonyFactor, shift: t.shadingShiftFactor, matcap: t.matcapFactor.clone(),
        rim: t.parametricRimColorFactor.clone(), rimPower: t.parametricRimFresnelPowerFactor, rimLift: t.parametricRimLiftFactor, rimMix: t.rimLightingMixFactor } });
    });
    this.apply();
  }

  set(patch) { for (const k in patch) if (k in DEFAULTS && typeof patch[k] === typeof DEFAULTS[k]) this.S[k] = patch[k]; this.apply(); }
  preset(id) { this.S = { ...DEFAULTS, ...PRESETS[id].set }; this.apply(); }
  changed() { const out = {}; for (const k in DEFAULTS) if (this.S[k] !== DEFAULTS[k]) out[k] = this.S[k]; return out; }

  _real(s) {
    if (s.real) return s.real;
    const t = s.toon;
    const p = s.real = new THREE.MeshPhysicalMaterial({ name: t.name, map: t.map, side: t.side, alphaTest: t.alphaTest, transparent: t.transparent,
      metalness: 0, specularIntensity: 0.35, sheenRoughness: 0.45, emissive: 0xff4a2a, emissiveMap: t.map });
    if (t.normalMap) { p.normalMap = t.normalMap; p.normalScale.copy(t.normalScale); }
    p.onBeforeCompile = (shader) => {
      shader.uniforms.uSkinWrap = this.wrap;
      shader.fragmentShader = 'uniform vec3 uSkinWrap;\n' + shader.fragmentShader.replace('#include <lights_physical_pars_fragment>',
        THREE.ShaderChunk.lights_physical_pars_fragment.replace(WRAP_FROM, WRAP_TO));
    };
    p.customProgramCacheKey = () => 'yuri-skin-wrap-diffuse';
    return p;
  }

  apply() {
    const S = this.S, real = S.skinMode === 'real', tint = new THREE.Color(S.tint);
    for (const o of this.outlines) { o.m.outlineWidthFactor = o.width * S.outline; if (o.m.isOutline) o.m.visible = S.outline > 0; }
    for (const s of this.skins) {
      const a = s.a;
      for (const m of [s.toon, s.edge]) {
        if (!m) continue;
        m.color.copy(a.color).multiply(tint);
        if (S.shadeColor === DEFAULTS.shadeColor) m.shadeColorFactor.copy(a.shade); else m.shadeColorFactor.set(S.shadeColor);
        m.shadeColorFactor.multiply(tint);
        m.shadingToonyFactor = clamp(a.toony - (S.soft - DEFAULTS.soft), 0, 0.98);
        m.shadingShiftFactor = a.shift - S.reach;
        m.matcapFactor.copy(a.matcap).multiplyScalar(S.sphere);
        if (S.rim > 0) { m.parametricRimColorFactor.set(S.rimColor).multiplyScalar(S.rim); m.parametricRimFresnelPowerFactor = 4; m.parametricRimLiftFactor = 0; m.rimLightingMixFactor = 0.6; }
        else { m.parametricRimColorFactor.copy(a.rim); m.parametricRimFresnelPowerFactor = a.rimPower; m.parametricRimLiftFactor = a.rimLift; m.rimLightingMixFactor = a.rimMix; }
      }
      const mat = real ? this._real(s) : s.toon;
      if (Array.isArray(s.mesh.material)) s.mesh.material[s.slot] = mat; else s.mesh.material = mat;
      if (s.edge) s.edge.visible = !real && S.outline > 0;
      s.mesh.receiveShadow = S.skinShadows;
      if (real) { mat.color.copy(tint); mat.roughness = S.rough; mat.sheen = S.fuzz; mat.sheenColor.set(0xffd0c2); mat.emissiveIntensity = 0.05 * S.sss; }
    }
    this.wrap.value.set(1, 0.42, 0.28).multiplyScalar(0.6 * S.sss);

    const L = this.lights, B = this.base;
    if (!L || !this.renderer) return;
    L.sun.intensity = B.sun * S.key; L.sun.color.set(S.keyColor);
    if (S.keyAz === DEFAULTS.keyAz && S.keyEl === DEFAULTS.keyEl) L.sun.position.copy(B.sunAt);
    else L.sun.position.setFromSphericalCoords(B.sunAt.length(), rad(90 - S.keyEl), rad(S.keyAz));
    L.hemi.intensity = B.hemi * S.ambient; L.hemi.color.set(S.ambientColor);
    L.back.intensity = B.back * S.back; L.back.color.set(S.backColor);

    const r = this.renderer;
    r.toneMapping = TONE[S.tone] ?? (S.exposure === 1 ? THREE.NoToneMapping : THREE.LinearToneMapping);
    r.toneMappingExposure = S.exposure;
    if (S.env > 0 && !this.test) {
      this.envMap ??= new THREE.PMREMGenerator(r).fromScene(new RoomEnvironment(), 0.04).texture;
      this.scene.environment = this.envMap; this.scene.environmentIntensity = S.env;
    } else this.scene.environment = null;
    this.graded = S.sat !== 1 || S.contrast !== 1 || S.warmth !== 0 || S.vignette > 0;
    this.needPost = S.bloom > 0 || this.graded;
  }

  render(scene, camera) {
    const r = this.renderer;
    if (this.test || !this.post || !this.needPost) { r.render(scene, camera); return; }
    const size = r.getDrawingBufferSize(V2), S = this.S;
    if (!this.composer) {
      // four samples: the canvas's own antialiasing does not apply to an offscreen target
      this.composer = new EffectComposer(r, new THREE.WebGLRenderTarget(size.x, size.y, { type: THREE.HalfFloatType, samples: 4 }));
      this.composer.addPass(new RenderPass(scene, camera));
      this.composer.addPass(this.bloom = new UnrealBloomPass(new THREE.Vector2(size.x, size.y), 0, 0.6, 0.9));
      this.composer.addPass(new OutputPass());
      this.composer.addPass(this.grade = new ShaderPass(GRADE));
      this.size = size.clone();
    }
    if (!this.size.equals(size)) { this.size.copy(size); this.composer.setSize(size.x, size.y); }
    this.bloom.enabled = S.bloom > 0; this.bloom.strength = S.bloom; this.bloom.threshold = S.bloomAt;
    this.grade.enabled = this.graded;
    const u = this.grade.uniforms; u.sat.value = S.sat; u.contrast.value = S.contrast; u.warmth.value = S.warmth; u.vignette.value = S.vignette;
    this.composer.render();
  }
}

/** The injected line must exist exactly once in three's shader chunk (checked by test_viewer.mjs after a three upgrade). */
export const wrapPatchFits = () => THREE.ShaderChunk.lights_physical_pars_fragment.split(WRAP_FROM).length === 2;
