import { SCHEMA_VERSION, type AssetEntry, type AssetLicense, type AssetProvenance, type GenerationRequest, type CharacterMetrics, type ClipMetrics, type ModelMetrics, type Vec3 } from '@yuri3d/schema';

export const MAX_VRM_BYTES = 50 * 1024 * 1024;
export const MAX_VRMA_BYTES = 10 * 1024 * 1024;
export const MAX_GLB_BYTES = 20 * 1024 * 1024;

export interface ModelBudget {
  triangles: number;
  materials: number;
  textures: number;
}

/** For one prop. Use a project's own budget for something larger, such as a whole building. */
export const DEFAULT_MODEL_BUDGET: ModelBudget = { triangles: 20_000, materials: 8, textures: 8 };
const LARGEST_MODEL_METRES = 200;
const SMALLEST_MODEL_METRES = 0.01;
const ALLOWED_REQUIRED_EXTENSIONS = new Set(['KHR_materials_unlit', 'KHR_texture_transform', 'KHR_mesh_quantization']);
const ALLOWED_IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp']);

export const REQUIRED_BONES = [
  'hips', 'spine', 'head',
  'leftUpperArm', 'leftLowerArm', 'leftHand', 'rightUpperArm', 'rightLowerArm', 'rightHand',
  'leftUpperLeg', 'leftLowerLeg', 'leftFoot', 'rightUpperLeg', 'rightLowerLeg', 'rightFoot',
];

export class AssetImportError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

interface GltfNode {
  children?: number[];
  translation?: number[];
  rotation?: number[];
  scale?: number[];
  matrix?: number[];
  mesh?: number;
  skin?: number;
}

interface GltfJson {
  extensions?: Record<string, any>;
  nodes?: GltfNode[];
  scenes?: { nodes?: number[] }[];
  scene?: number;
  meshes?: { primitives: { attributes: Record<string, number>; indices?: number; extensions?: unknown }[] }[];
  skins?: unknown[];
  animations?: unknown[];
  textures?: unknown[];
  extensionsRequired?: string[];
  accessors?: { count: number; min?: number[]; max?: number[] }[];
  materials?: unknown[];
  buffers?: { uri?: string }[];
  images?: { uri?: string; mimeType?: string }[];
}

/** Reads a GLB's JSON chunk, refusing malformed containers and any external dependency. */
export function readGlbJson(bytes: Uint8Array, maxBytes: number): GltfJson {
  if (bytes.byteLength > maxBytes) throw new AssetImportError('TOO_LARGE', `File exceeds the ${maxBytes} byte limit`);
  if (bytes.byteLength < 20) throw new AssetImportError('NOT_GLB', 'File is too short to be a GLB container');
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (view.getUint32(0, true) !== 0x46546c67) throw new AssetImportError('NOT_GLB', 'Missing GLB magic number');
  if (view.getUint32(4, true) !== 2) throw new AssetImportError('NOT_GLB', 'Only GLB version 2 is supported');
  if (view.getUint32(8, true) !== bytes.byteLength) throw new AssetImportError('NOT_GLB', 'GLB length does not match the file');
  const size = view.getUint32(12, true);
  if (view.getUint32(16, true) !== 0x4e4f534a || size + 20 > bytes.byteLength) {
    throw new AssetImportError('NOT_GLB', 'GLB has no valid JSON chunk');
  }
  let json: GltfJson;
  try {
    json = JSON.parse(new TextDecoder().decode(bytes.subarray(20, 20 + size)));
  } catch {
    throw new AssetImportError('NOT_GLB', 'GLB JSON chunk does not parse');
  }
  for (const item of [...(json.buffers ?? []), ...(json.images ?? [])]) {
    if (item.uri !== undefined) throw new AssetImportError('EXTERNAL_RESOURCE', 'Only embedded resources are allowed');
  }
  return json;
}

type Mat4 = number[];

const identity = (): Mat4 => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];

function multiply(a: Mat4, b: Mat4): Mat4 {
  const out = new Array<number>(16).fill(0);
  for (let c = 0; c < 4; c++) {
    for (let r = 0; r < 4; r++) {
      for (let k = 0; k < 4; k++) out[c * 4 + r]! += a[k * 4 + r]! * b[c * 4 + k]!;
    }
  }
  return out;
}

function localMatrix(node: GltfNode): Mat4 {
  if (node.matrix) return node.matrix;
  const [tx = 0, ty = 0, tz = 0] = node.translation ?? [];
  const [x = 0, y = 0, z = 0, w = 1] = node.rotation ?? [];
  const [sx = 1, sy = 1, sz = 1] = node.scale ?? [];
  return [
    (1 - 2 * (y * y + z * z)) * sx, 2 * (x * y + z * w) * sx, 2 * (x * z - y * w) * sx, 0,
    2 * (x * y - z * w) * sy, (1 - 2 * (x * x + z * z)) * sy, 2 * (y * z + x * w) * sy, 0,
    2 * (x * z + y * w) * sz, 2 * (y * z - x * w) * sz, (1 - 2 * (x * x + y * y)) * sz, 0,
    tx, ty, tz, 1,
  ];
}

function worldMatrices(json: GltfJson): Map<number, Mat4> {
  const nodes = json.nodes ?? [];
  const out = new Map<number, Mat4>();
  const visit = (index: number, parent: Mat4) => {
    const node = nodes[index];
    if (!node || out.has(index)) return;
    const world = multiply(parent, localMatrix(node));
    out.set(index, world);
    for (const child of node.children ?? []) visit(child, world);
  };
  const scene = json.scenes?.[json.scene ?? 0];
  for (const root of scene?.nodes ?? []) visit(root, identity());
  return out;
}

const nodeY = (matrices: Map<number, Mat4>, node: number | undefined) => (node === undefined ? undefined : matrices.get(node)?.[13]);

/** VRM 0.x licensing metadata, reported for information. */
function license0(meta: Record<string, string | undefined>): AssetLicense {
  const name = meta['licenseName'] ?? 'unknown';
  const open = name === 'CC0';
  const known = open || name.startsWith('CC_') || name === 'Redistribution_Prohibited';
  return {
    name,
    ...(meta['otherLicenseUrl'] ? { url: meta['otherLicenseUrl'] } : {}),
    ...(meta['author'] ? { credit: meta['author'] } : {}),
    status: open ? 'open' : known ? 'terms' : 'unknown',
    allowRedistribution: name === 'Redistribution_Prohibited' ? false : known ? true : null,
    allowCommercial: meta['commercialUssageName'] === 'Allow' ? true : meta['commercialUssageName'] === 'Disallow' ? false : null,
    allowViolent: meta['violentUssageName'] === 'Allow' ? true : meta['violentUssageName'] === 'Disallow' ? false : null,
  };
}

function license1(meta: Record<string, any>): AssetLicense {
  const authors: string[] = meta['authors'] ?? [];
  const url: string | undefined = meta['licenseUrl'];
  return {
    name: url ? 'VRM Public License 1.0' : 'unknown',
    ...(url ? { url } : {}),
    ...(authors.length ? { credit: authors.join(', ') } : {}),
    status: url ? 'terms' : 'unknown',
    allowRedistribution: typeof meta['allowRedistribution'] === 'boolean' ? meta['allowRedistribution'] : null,
    allowCommercial: meta['commercialUsage'] === undefined ? null : meta['commercialUsage'] !== 'personalNonProfit',
    allowViolent: typeof meta['allowExcessivelyViolentUsage'] === 'boolean' ? meta['allowExcessivelyViolentUsage'] : null,
  };
}

export interface VrmReport {
  metrics: CharacterMetrics;
  license: AssetLicense;
  title: string;
  warnings: string[];
}

export function inspectVrm(bytes: Uint8Array, maxBytes = MAX_VRM_BYTES): VrmReport {
  const json = readGlbJson(bytes, maxBytes);
  const vrm0 = json.extensions?.['VRM'];
  const vrm1 = json.extensions?.['VRMC_vrm'];
  if (!vrm0 && !vrm1) throw new AssetImportError('NOT_VRM', 'This is a GLB without VRM data, so it cannot be used as a character');

  const bones = new Map<string, number>();
  if (vrm1) {
    for (const [name, value] of Object.entries<{ node: number }>(vrm1.humanoid?.humanBones ?? {})) bones.set(name, value.node);
  } else {
    for (const bone of vrm0.humanoid?.humanBones ?? []) bones.set(bone.bone, bone.node);
  }
  const missing = REQUIRED_BONES.filter((name) => !bones.has(name));
  if (missing.length) throw new AssetImportError('MISSING_BONES', `Missing required humanoid bones: ${missing.join(', ')}`);

  const matrices = worldMatrices(json);
  const headY = nodeY(matrices, bones.get('head'));
  const hipsY = nodeY(matrices, bones.get('hips'));
  if (headY === undefined || hipsY === undefined || !(headY > hipsY)) {
    throw new AssetImportError('INVALID_RIG', 'Head must sit above the hips in the rest pose');
  }

  let top = -Infinity;
  let bottom = Infinity;
  let triangles = 0;
  for (const mesh of json.meshes ?? []) {
    for (const primitive of mesh.primitives) {
      const position = json.accessors?.[primitive.attributes['POSITION'] ?? -1];
      if (position?.max && position.min) {
        top = Math.max(top, position.max[1]!);
        bottom = Math.min(bottom, position.min[1]!);
      }
      const counted = primitive.indices !== undefined ? json.accessors?.[primitive.indices]?.count : position?.count;
      triangles += Math.floor((counted ?? 0) / 3);
    }
  }
  if (!Number.isFinite(top)) throw new AssetImportError('NO_GEOMETRY', 'VRM has no measurable geometry');

  const warnings: string[] = [];
  let eyeHeight: number;
  let expressions: string[];
  let springGroups: number;
  let firstPersonAnnotations: number;
  let license: AssetLicense;
  let title: string;
  if (vrm1) {
    eyeHeight = headY + (vrm1.lookAt?.offsetFromHeadBone?.[1] ?? 0.06);
    expressions = [...Object.keys(vrm1.expressions?.preset ?? {}), ...Object.keys(vrm1.expressions?.custom ?? {})];
    springGroups = json.extensions?.['VRMC_springBone']?.springs?.length ?? 0;
    firstPersonAnnotations = vrm1.firstPerson?.meshAnnotations?.length ?? 0;
    license = license1(vrm1.meta ?? {});
    title = vrm1.meta?.name ?? 'Untitled';
  } else {
    const firstPerson = vrm0.firstPerson ?? {};
    const eyeBone = nodeY(matrices, firstPerson.firstPersonBone) ?? headY;
    eyeHeight = eyeBone + (firstPerson.firstPersonBoneOffset?.y ?? 0);
    expressions = (vrm0.blendShapeMaster?.blendShapeGroups ?? []).map((group: { presetName?: string; name: string }) => (group.presetName && group.presetName !== 'unknown' ? group.presetName : group.name));
    springGroups = vrm0.secondaryAnimation?.boneGroups?.length ?? 0;
    firstPersonAnnotations = firstPerson.meshAnnotations?.length ?? 0;
    license = license0(vrm0.meta ?? {});
    title = vrm0.meta?.title ?? 'Untitled';
  }
  if (firstPersonAnnotations === 0) warnings.push('No first-person annotations; first-person view relies on automatic head splitting');

  return {
    title,
    warnings,
    license,
    metrics: {
      vrmVersion: vrm1 ? '1' : '0',
      height: round(top - bottom),
      eyeHeight: round(eyeHeight - bottom),
      footOffset: round(bottom),
      triangles,
      materials: json.materials?.length ?? 0,
      springGroups,
      expressions,
      firstPersonAnnotations,
    },
  };
}

export function inspectVrma(bytes: Uint8Array, maxBytes = MAX_VRMA_BYTES): void {
  const json = readGlbJson(bytes, maxBytes);
  if (!json.extensions?.['VRMC_vrm_animation']) throw new AssetImportError('NOT_VRMA', 'GLB has no VRMC_vrm_animation data');
}

const round = (value: number) => Math.round(value * 10000) / 10000;

export interface ModelReport {
  metrics: ModelMetrics;
  warnings: string[];
}

/** Validates a static GLB for placing in a scene. Y is up and metres are the unit, as glTF requires. */
export function inspectGlb(bytes: Uint8Array, budget: ModelBudget = DEFAULT_MODEL_BUDGET, maxBytes = MAX_GLB_BYTES): ModelReport {
  const json = readGlbJson(bytes, maxBytes);
  if (json.extensions?.['VRM'] || json.extensions?.['VRMC_vrm']) throw new AssetImportError('IS_VRM', 'This is a VRM, so import it as a character');
  if (json.extensions?.['VRMC_vrm_animation']) throw new AssetImportError('IS_VRMA', 'This is a VRMA, so import it as a clip');
  if (json.skins?.length) throw new AssetImportError('RIGGED_MODEL', 'Rigged GLB models are not supported yet. Only static models can be placed in a scene');
  const unsupported = (json.extensionsRequired ?? []).filter((name) => !ALLOWED_REQUIRED_EXTENSIONS.has(name));
  if (unsupported.length) throw new AssetImportError('UNSUPPORTED_EXTENSION', `Requires unsupported extensions: ${unsupported.join(', ')}`);
  for (const image of json.images ?? []) {
    if (image.mimeType && !ALLOWED_IMAGE_TYPES.has(image.mimeType)) throw new AssetImportError('UNSUPPORTED_IMAGE', `Image type ${image.mimeType} is not supported`);
  }

  const min: [number, number, number] = [Infinity, Infinity, Infinity];
  const max: [number, number, number] = [-Infinity, -Infinity, -Infinity];
  let triangles = 0;
  let primitives = 0;
  let missingNormals = 0;
  const matrices = worldMatrices(json);
  for (const [index, world] of matrices) {
    const mesh = json.meshes?.[json.nodes![index]!.mesh ?? -1];
    if (!mesh) continue;
    for (const primitive of mesh.primitives) {
      primitives += 1;
      const position = json.accessors?.[primitive.attributes['POSITION'] ?? -1];
      if (!position?.min || !position.max) throw new AssetImportError('NO_BOUNDS', 'A primitive has no POSITION bounds, which glTF requires');
      if (primitive.attributes['NORMAL'] === undefined) missingNormals += 1;
      triangles += Math.floor((primitive.indices !== undefined ? json.accessors?.[primitive.indices]?.count ?? 0 : position.count) / 3);
      for (const x of [position.min[0]!, position.max[0]!]) {
        for (const y of [position.min[1]!, position.max[1]!]) {
          for (const z of [position.min[2]!, position.max[2]!]) {
            for (let axis = 0; axis < 3; axis++) {
              const value = world[axis]! * x + world[axis + 4]! * y + world[axis + 8]! * z + world[axis + 12]!;
              min[axis] = Math.min(min[axis]!, value);
              max[axis] = Math.max(max[axis]!, value);
            }
          }
        }
      }
    }
  }
  if (primitives === 0) throw new AssetImportError('NO_GEOMETRY', 'GLB has no geometry in its scene');

  const size = Math.max(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
  if (!Number.isFinite(size) || size > LARGEST_MODEL_METRES || size < SMALLEST_MODEL_METRES) {
    throw new AssetImportError('WRONG_SCALE', `The model is ${size} m at its largest, so its units are probably wrong. glTF uses metres`);
  }
  const materials = json.materials?.length ?? 0;
  const textures = json.textures?.length ?? 0;
  for (const [name, value, limit] of [['triangles', triangles, budget.triangles], ['materials', materials, budget.materials], ['textures', textures, budget.textures]] as const) {
    if (value > limit) throw new AssetImportError('OVER_BUDGET', `The model has ${value} ${name}, over its budget of ${limit}`);
  }

  const warnings: string[] = [];
  if (missingNormals) warnings.push(`${missingNormals} of ${primitives} primitives have no normals, so they will be shaded flat`);
  if (min[1] < -0.05 || min[1] > 0.05) warnings.push(`The model's lowest point is ${round(min[1])} m from its origin, so it will not sit on the ground at its placement`);
  if (json.animations?.length) warnings.push('Its animations are ignored, because placed models are static');
  const bound = (values: number[]): Vec3 => [round(values[0]!), round(values[1]!), round(values[2]!)];
  return { warnings, metrics: { triangles, primitives, materials, textures, bounds: { min: bound(min), max: bound(max) } } };
}

export interface AssetSource {
  id: string;
  kind: 'vrm' | 'vrma' | 'glb' | 'image';
  file: string;
  sha256: string;
  source: string;
  /** How the editor's library names and files it. Scenes still name it by `id`. */
  label?: string;
  category?: string;
  tags?: string[];
  /** Recorded terms, for information. Overrides what a VRM states about itself. */
  license?: AssetLicense;
  clip?: ClipMetrics;
  budget?: Partial<ModelBudget>;
  provenance?: AssetProvenance;
  /** Earlier versions of a generated asset, oldest first, kept so that it can be rolled back. */
  revisions?: Omit<AssetSource, 'revisions'>[];
}

/** A provider failure. Only one marked retryable is worth trying again. */
export class GeneratorError extends Error {
  readonly code: string;
  readonly retryable: boolean;
  constructor(code: string, message: string, retryable = false) {
    super(message);
    this.code = code;
    this.retryable = retryable;
  }
}

export interface GeneratorOutput {
  bytes: Uint8Array;
  seed?: number;
  model?: string;
  workflow?: string;
  /** The terms the result comes under, such as those of the model that made it. */
  license?: AssetLicense;
}

export interface GeneratorContext {
  signal: AbortSignal;
  /** `stage` names what the provider is doing now, for people watching. */
  progress(fraction: number, stage?: string): void;
  /** The bytes of a project asset named by its SHA-256, as `references` name them. */
  reference(sha256: string): Promise<Uint8Array>;
}

/** One way of making an asset, such as a recipe, ComfyUI or a local 3D model. */
export interface GeneratorProvider {
  readonly id: string;
  readonly version: string;
  /** What it can make. A provider that does not say makes props. */
  readonly categories?: readonly GenerationRequest['category'][];
  /** How long a job may take when its request does not say. Slow local models need longer than the usual ten minutes. */
  readonly timeoutMs?: number;
  generate(request: GenerationRequest, context: GeneratorContext): Promise<GeneratorOutput>;
}

export interface ImportReportEntry {
  id: string;
  kind: AssetSource['kind'];
  file: string;
  sha256: string;
  bytes: number;
  status: 'ok' | 'failed';
  warnings: string[];
  error?: { code: string; message: string };
  metrics?: CharacterMetrics | ModelMetrics;
}

/** The same sources always give the same report, so it can be compared and kept in source control. */
export interface ImportReport {
  schemaVersion: number;
  ok: boolean;
  assets: ImportReportEntry[];
}

/** Accepts a picture a page can show. An SVG with scripts in it would run them if opened directly. */
export function inspectImage(file: string, bytes: Uint8Array): void {
  const starts = (...signature: number[]) => signature.every((value, index) => bytes[index] === value);
  if (starts(0x89, 0x50, 0x4e, 0x47) || starts(0xff, 0xd8, 0xff) || (starts(0x52, 0x49, 0x46, 0x46) && bytes[8] === 0x57)) return;
  const text = file.toLowerCase().endsWith('.svg') ? new TextDecoder().decode(bytes) : '';
  if (!text.includes('<svg')) throw new AssetImportError('UNSUPPORTED_IMAGE', `${file} is not a PNG, JPEG, WebP or SVG`);
  if (
    /<(?:[a-z0-9_.-]+:)?(?:script|foreignObject|iframe|object|embed|applet|meta|link|base|set|animate(?:Transform|Motion)?|handler|listener)\b/i.test(text)
    || /[\s/]on[a-z0-9_-]+\s*=/i.test(text)
    || /(?:javascript|vbscript|data\s*:\s*text\/html|data\s*:\s*image\/svg)/i.test(text)
    || /(?:^|[\s:])(?:href|src)\s*=\s*["']?\s*(?!#)/i.test(text)
    || /<!(?:ENTITY|DOCTYPE)\b/i.test(text)
  ) {
    throw new AssetImportError('UNSAFE_IMAGE', `${file} has scripts or outside links`);
  }
}

/** The library fields a source gives its manifest entry, left out when unset so older manifests stay as they were. */
export function describedBy(source: Pick<AssetSource, 'label' | 'category' | 'tags'>): Pick<AssetEntry, 'label' | 'category' | 'tags'> {
  return {
    ...(source.label ? { label: source.label } : {}),
    ...(source.category ? { category: source.category } : {}),
    ...(source.tags?.length ? { tags: source.tags } : {}),
  };
}

/**
 * Validates every source and builds the manifest entries. Nothing is written here, so a caller can
 * keep its previous manifest when any asset fails. `assets` is empty unless all of them passed.
 */
export function runImport(sources: readonly AssetSource[], read: (file: string) => Uint8Array, sha256Of: (bytes: Uint8Array) => string): { report: ImportReport; assets: AssetEntry[] } {
  const assets: AssetEntry[] = [];
  const entries: ImportReportEntry[] = [];
  for (const source of sources) {
    const entry: ImportReportEntry = { id: source.id, kind: source.kind, file: source.file, sha256: source.sha256, bytes: 0, status: 'ok', warnings: [] };
    entries.push(entry);
    try {
      const bytes = read(source.file);
      entry.bytes = bytes.byteLength;
      const sha256 = sha256Of(bytes);
      if (sha256 !== source.sha256) throw new AssetImportError('HASH_MISMATCH', `Expected ${source.sha256}, found ${sha256}`);
      const base = { id: source.id, kind: source.kind, uri: `assets/${source.file}`, sha256, bytes: bytes.byteLength, source: source.source, ...describedBy(source) };
      if (source.kind === 'vrm') {
        const report = inspectVrm(bytes);
        entry.warnings = report.warnings;
        entry.metrics = report.metrics;
        assets.push({ ...base, license: source.license ?? report.license, character: report.metrics });
      } else if (source.kind === 'glb') {
        const report = inspectGlb(bytes, { ...DEFAULT_MODEL_BUDGET, ...source.budget });
        entry.warnings = report.warnings;
        entry.metrics = report.metrics;
        assets.push({ ...base, ...(source.license ? { license: source.license } : {}), model: report.metrics, ...(source.provenance ? { provenance: source.provenance } : {}) });
      } else if (source.kind === 'image') {
        inspectImage(source.file, bytes);
        assets.push({ ...base, ...(source.license ? { license: source.license } : {}), ...(source.provenance ? { provenance: source.provenance } : {}) });
      } else {
        inspectVrma(bytes);
        assets.push({ ...base, ...(source.clip ? { clip: source.clip } : {}), ...(source.license ? { license: source.license } : {}) });
      }
    } catch (error) {
      entry.status = 'failed';
      entry.error = { code: error instanceof AssetImportError ? error.code : 'READ_FAILED', message: (error as Error).message };
    }
  }
  const ok = entries.every((entry) => entry.status === 'ok');
  return { report: { schemaVersion: SCHEMA_VERSION, ok, assets: entries }, assets: ok ? assets : [] };
}
