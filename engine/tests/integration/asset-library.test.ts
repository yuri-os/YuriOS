import { createServer } from 'node:http';
import { mkdir, mkdtemp, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { buildGlb, partsOf } from '@yuri3d/adapter-generator-procedural';
import type { AssetSource } from '@yuri3d/asset-pipeline';
import { GenerationJobs } from '@yuri3d/asset-pipeline/jobs';
import { encodePng } from '@yuri3d/asset-pipeline/png';
import { categoryOf, cleanCategory, defaultLabel, labelOf, slugForId, type AssetEntry, type AssetManifest } from '@yuri3d/schema';
import { createAssetImportHandler } from '@yuri3d/world-host';
import { categoryTree, describeUse, materialsOnlyUse, visibleAssets } from '../../apps/preview/src/asset-library-model.ts';
import { createHash } from 'node:crypto';

const cleanups: (() => Promise<void> | void)[] = [];
afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

const sha = (bytes: Uint8Array) => createHash('sha256').update(bytes).digest('hex');
const glb = (color: string, height = 1) => buildGlb(partsOf({ parts: [{ shape: 'box', size: [1, height, 1], color, position: [0, height / 2, 0] }] } as never), 'test');
const png = (shade: number) => encodePng({ width: 4, height: 4, data: new Uint8Array(64).fill(shade) });

/**
 * A small project: a scene that places `prop.chair`, a material painted on its floor with
 * `texture.stone`, a material nothing paints with `texture.spare`, and `prop.lamp`, which nothing uses.
 */
async function project() {
  const dir = await mkdtemp(join(tmpdir(), 'yuri3d-library-'));
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  const files: Record<string, Uint8Array> = {
    'runtime/chair.glb': glb('#aa3322'),
    'runtime/lamp.glb': glb('#2233aa', 2),
    'runtime/stone.png': png(120),
    'runtime/spare.png': png(200),
  };
  for (const [file, bytes] of Object.entries(files)) {
    await mkdir(join(dir, 'assets/runtime'), { recursive: true });
    await writeFile(join(dir, 'assets', file), bytes);
  }
  const source = (id: string, kind: AssetSource['kind'], file: string): AssetSource => ({ id, kind, file, sha256: sha(files[file]!), source: 'test' });
  const sources = [
    source('prop.chair', 'glb', 'runtime/chair.glb'),
    source('prop.lamp', 'glb', 'runtime/lamp.glb'),
    source('texture.stone', 'image', 'runtime/stone.png'),
    source('texture.spare', 'image', 'runtime/spare.png'),
  ];
  await writeFile(join(dir, 'assets/sources.json'), `${JSON.stringify(sources, null, 2)}\n`);
  await writeFile(join(dir, 'project.json'), JSON.stringify({
    schemaVersion: 1, id: 'library', name: 'Library', entryScene: 'room', scenes: { room: 'scenes/room.scene.json' }, assetManifest: 'assets/manifest.json',
    materials: { stone: { name: 'Stone', color: '#ffffff', texture: 'texture.stone' }, spare: { name: 'Spare', color: '#ffffff', texture: 'texture.spare' } },
  }));
  await mkdir(join(dir, 'scenes'));
  await writeFile(join(dir, 'scenes/room.scene.json'), JSON.stringify({
    schemaVersion: 1, id: 'room', entities: [],
    models: [{ id: 'chair-1', asset: 'prop.chair', position: [0, 0, 0] }],
    structures: { walls: [], floors: [{ id: 'floor-1', points: [[0, 0], [2, 0], [2, 2], [0, 2]], material: 'stone' }] },
  }));
  const announced: AssetManifest[] = [];
  const jobs = new GenerationJobs({ projectDir: dir, providers: [], onManifest: (manifest) => announced.push(manifest), requiredAssets: ['clip.idle'] });
  await jobs.reimport();
  const read = async <T>(file: string) => JSON.parse(await readFile(join(dir, file), 'utf8')) as T;
  return { dir, jobs, announced, manifest: () => read<AssetManifest>('assets/manifest.json'), sources: () => read<AssetSource[]>('assets/sources.json') };
}

describe('library names', () => {
  it('reads tidily without labels or categories', () => {
    expect(defaultLabel('prop.pink-couch-d315b5')).toBe('Pink couch');
    expect(defaultLabel('vrm.avatar-sample-d')).toBe('Avatar sample d');
    expect(defaultLabel('texture.wood-floor')).toBe('Wood floor');
    const entry = (id: string, kind: AssetEntry['kind']) => ({ id, kind });
    expect(categoryOf(entry('texture.brick', 'image'))).toBe('Textures');
    expect(categoryOf(entry('reference.pink-couch', 'image'))).toBe('References');
    expect(categoryOf(entry('image.bg-cafe', 'image'))).toBe('Images');
    expect(categoryOf(entry('clip.walk', 'vrma'))).toBe('Animations');
    expect(categoryOf({ ...entry('prop.bed', 'glb'), category: 'Furniture/Bedroom' })).toBe('Furniture/Bedroom');
    expect(labelOf({ ...entry('prop.bed', 'glb'), label: 'Oak bed' })).toBe('Oak bed');
    expect(cleanCategory(' Furniture // Bedroom /')).toBe('Furniture/Bedroom');
    expect(slugForId('My Couch (v2).glb')).toBe('my-couch-v2');
  });
});

describe('asset library', () => {
  it('imports a model, refuses the same file twice, and names it from the file', async () => {
    const { dir, jobs, manifest, sources } = await project();
    const bytes = glb('#33aa33', 0.5);
    const { asset } = await jobs.importFile({ fileName: 'Green Stool.glb', bytes, category: 'Furniture / Seats', label: '  Green   stool ', tags: ['Wood', 'wood', ' small '] });
    expect(asset.id).toBe('prop.green-stool');
    expect(asset).toMatchObject({ kind: 'glb', label: 'Green stool', category: 'Furniture/Seats', tags: ['wood', 'small'] });
    expect(asset.uri).toBe(`assets/runtime/imported/prop.green-stool/${sha(bytes).slice(0, 16)}.glb`);
    expect(await stat(join(dir, asset.uri)).then((info) => info.size)).toBe(bytes.byteLength);
    expect((await manifest()).assets.find((entry) => entry.id === asset.id)).toEqual(asset);
    expect((await sources()).find((entry) => entry.id === asset.id)).toMatchObject({ category: 'Furniture/Seats', source: 'Imported from Green Stool.glb' });

    await expect(jobs.importFile({ fileName: 'copy.glb', bytes })).rejects.toMatchObject({ code: 'DUPLICATE_ASSET' });
    // A second stool from another file gets the next free ID.
    expect((await jobs.importFile({ fileName: 'green stool.glb', bytes: glb('#33aa34', 0.5) })).asset.id).toBe('prop.green-stool-2');
    expect((await jobs.importFile({ fileName: 'Rough Stone.png', bytes: png(90), texture: true })).asset.id).toBe('texture.rough-stone');
    expect((await jobs.importFile({ fileName: 'poster.png', bytes: png(60) })).asset.id).toBe('image.poster');
  });

  it('refuses a file it cannot use, and writes nothing', async () => {
    const { dir, jobs, sources } = await project();
    const before = await sources();
    await expect(jobs.importFile({ fileName: 'model.gltf', bytes: new Uint8Array([1, 2, 3]) })).rejects.toMatchObject({ code: 'UNSUPPORTED_FILE' });
    await expect(jobs.importFile({ fileName: 'broken.glb', bytes: new Uint8Array(40) })).rejects.toMatchObject({ code: 'NOT_GLB' });
    await expect(jobs.importFile({ fileName: 'fake.png', bytes: new TextEncoder().encode('hello') })).rejects.toMatchObject({ code: 'UNSUPPORTED_IMAGE' });
    await expect(jobs.importFile({ fileName: 'x.glb', bytes: glb('#123456'), id: 'prop.chair' })).rejects.toMatchObject({ code: 'ASSET_EXISTS' });
    await expect(jobs.importFile({ fileName: 'x.glb', bytes: glb('#123456'), category: '/'.repeat(3) + 'a/b/c/d/e' })).rejects.toMatchObject({ code: 'BAD_DESCRIPTION' });
    expect(await sources()).toEqual(before);
    expect(await readdir(join(dir, 'assets/runtime')).then((names) => names.includes('imported') ? readdir(join(dir, 'assets/runtime/imported')) : [])).toEqual([]);
  });

  it('takes a model over the prop budget only when asked', async () => {
    const { jobs } = await project();
    // Nine colours make nine materials, one over a prop's budget of eight.
    const parts = Array.from({ length: 9 }, (_, index) => ({ shape: 'box', size: [0.2, 0.2, 0.2], color: `#${(index * 20 + 10).toString(16).padStart(2, '0')}2020`, position: [index * 0.3, 0.1, 0] }));
    const many = buildGlb(partsOf({ parts } as never), 'test');
    await expect(jobs.importFile({ fileName: 'many.glb', bytes: many, allowLarge: false })).rejects.toMatchObject({ code: 'OVER_BUDGET' });
    const { asset } = await jobs.importFile({ fileName: 'many.glb', bytes: many, allowLarge: true });
    expect(asset.model!.materials).toBe(9);
  });

  it('files and names assets in bulk, and clears a field back to its default', async () => {
    const { jobs, manifest, sources, announced } = await project();
    const reportBefore = await readFile(join((jobs as unknown as { projectDir: string }).projectDir, 'assets/import-report.json'), 'utf8');
    await jobs.describe(['prop.chair', 'prop.lamp'], { category: 'Furniture/Living room', tags: ['indoor'] });
    await jobs.describe(['prop.lamp'], { label: 'Tall lamp' });
    let lamp = (await manifest()).assets.find((asset) => asset.id === 'prop.lamp')!;
    expect(lamp).toMatchObject({ label: 'Tall lamp', category: 'Furniture/Living room', tags: ['indoor'] });
    // The fields sit where an import puts them, so a later import changes nothing.
    expect(Object.keys(lamp).slice(0, 9)).toEqual(['id', 'kind', 'uri', 'sha256', 'bytes', 'source', 'label', 'category', 'tags']);
    const described = await manifest();
    await jobs.reimport();
    expect(await manifest()).toEqual(described);
    expect(announced.at(-1)).toEqual(described);

    await jobs.describe(['prop.lamp'], { category: null, tags: null });
    lamp = (await manifest()).assets.find((asset) => asset.id === 'prop.lamp')!;
    expect(lamp.category).toBeUndefined();
    expect(lamp.tags).toBeUndefined();
    expect(lamp.label).toBe('Tall lamp');
    expect((await sources()).find((source) => source.id === 'prop.lamp')).not.toHaveProperty('category');
    await expect(jobs.describe(['prop.nothing'], { label: 'x' })).rejects.toMatchObject({ code: 'NOT_FOUND' });
    expect(reportBefore).toContain('prop.chair');
  });

  it('says where each asset and material is used', async () => {
    const { jobs } = await project();
    const { uses, materials } = await jobs.usage();
    expect(uses['prop.chair']).toEqual([{ file: 'scenes/room.scene.json', path: 'models/#chair-1/asset' }]);
    expect(uses['texture.stone']).toEqual([{ file: 'project.json', path: 'materials/stone/texture' }]);
    expect(uses['prop.lamp']).toBeUndefined();
    expect(materials['stone']).toEqual([{ file: 'scenes/room.scene.json', path: 'structures/floors/#floor-1/material' }]);
    expect(materials['spare']).toBeUndefined();
  });

  it('refuses to delete anything in use, and deletes nothing of a mixed request', async () => {
    const { jobs, sources } = await project();
    const before = await sources();
    await expect(jobs.remove(['prop.lamp', 'prop.chair'])).rejects.toMatchObject({ code: 'ASSET_IN_USE', message: expect.stringContaining('scenes/room.scene.json at models/#chair-1/asset') });
    expect(await sources()).toEqual(before);
    expect(await jobs.deleted()).toEqual([]);
  });

  it('deletes an unused asset, keeps it for restoring, and restores it as it was', async () => {
    const { dir, jobs, manifest, announced } = await project();
    await jobs.describe(['prop.lamp'], { label: 'Tall lamp', category: 'Lights' });
    const lamp = (await manifest()).assets.find((asset) => asset.id === 'prop.lamp')!;
    const { deleted } = await jobs.remove(['prop.lamp']);
    expect(deleted).toMatchObject([{ id: 'prop.lamp', kind: 'glb', label: 'Tall lamp', category: 'Lights', bytes: lamp.bytes }]);
    expect((await manifest()).assets.map((asset) => asset.id)).not.toContain('prop.lamp');
    expect(announced.at(-1)!.assets.map((asset) => asset.id)).not.toContain('prop.lamp');
    expect(await stat(join(dir, 'assets/runtime/lamp.glb')).catch(() => null)).toBeNull();
    expect(await jobs.deleted()).toEqual(deleted);

    const { asset } = await jobs.restore(deleted[0]!.entry);
    expect(asset).toEqual(lamp);
    expect((await manifest()).assets.find((entry) => entry.id === 'prop.lamp')).toEqual(lamp);
    expect(await jobs.deleted()).toEqual([]);
    await expect(jobs.restore(deleted[0]!.entry)).rejects.toMatchObject({ code: 'NOT_FOUND' });
    await expect(jobs.restore('../../etc')).rejects.toMatchObject({ code: 'NOT_FOUND' });
  });

  it('deletes an imported asset with its folder, and will not restore over a newer asset of the same ID', async () => {
    const { dir, jobs } = await project();
    const first = (await jobs.importFile({ fileName: 'stool.glb', bytes: glb('#010203') })).asset;
    const { deleted } = await jobs.remove([first.id]);
    expect(await readdir(join(dir, 'assets/runtime/imported'))).toEqual([]);
    await jobs.importFile({ fileName: 'stool.glb', bytes: glb('#040506') });
    await expect(jobs.restore(deleted[0]!.entry)).rejects.toMatchObject({ code: 'ASSET_EXISTS' });
  });

  it('counts the clips the engine needs as used', async () => {
    const { jobs } = await project();
    expect((await jobs.usage()).uses['clip.idle']).toBeUndefined();
    const withClip = new GenerationJobs({ projectDir: (jobs as unknown as { projectDir: string }).projectDir, providers: [], requiredAssets: ['prop.lamp'] });
    await expect(withClip.remove(['prop.lamp'])).rejects.toMatchObject({ code: 'ASSET_IN_USE', message: expect.stringContaining('the engine') });
  });
});

describe('import over HTTP', () => {
  it('takes a file from the page with the view token, and refuses without it', async () => {
    const { jobs, manifest } = await project();
    const handler = createAssetImportHandler({ token: 'secret', assets: jobs, maxBytes: 1024 * 1024 });
    const server = createServer((req, res) => {
      void Promise.resolve(handler(req, res)).then((handled) => {
        if (!handled) res.writeHead(404).end();
      });
    });
    await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
    cleanups.push(() => new Promise<void>((done) => server.close(() => done())));
    const { port } = server.address() as { port: number };
    const post = (query: string, body: Uint8Array, headers: Record<string, string> = {}) => fetch(`http://127.0.0.1:${port}/assets/import?${query}`, { method: 'POST', body: new Blob([body as Uint8Array<ArrayBuffer>]), headers });

    const bytes = glb('#778899');
    expect((await post('token=wrong&name=a.glb', bytes)).status).toBe(403);
    expect((await post('token=secret&name=a.glb', bytes, { origin: 'https://example.com' })).status).toBe(403);
    expect((await post('token=secret&name=a.glb', new Uint8Array(2 * 1024 * 1024))).status).toBe(413);

    const response = await post(`token=secret&name=${encodeURIComponent('Blue Box.glb')}&category=Boxes&tags=blue,%20plain`, bytes);
    expect(response.status).toBe(200);
    const { result } = await response.json() as { result: { asset: AssetEntry } };
    expect(result.asset).toMatchObject({ id: 'prop.blue-box', category: 'Boxes', tags: ['blue', 'plain'] });
    expect((await manifest()).assets.some((asset) => asset.id === 'prop.blue-box')).toBe(true);

    const again = await post('token=secret&name=b.glb', bytes);
    expect(again.status).toBe(422);
    expect(await again.json()).toMatchObject({ ok: false, code: 'DUPLICATE_ASSET' });
  });
});

describe('library page model', () => {
  const asset = (id: string, kind: AssetEntry['kind'], extra: Partial<AssetEntry> = {}): AssetEntry => ({ id, kind, uri: `assets/${id}`, sha256: '0'.repeat(64), bytes: 1, source: 'test', ...extra });
  const assets = [
    asset('vrm.mika', 'vrm'),
    asset('prop.bed', 'glb', { category: 'Furniture/Bedroom', tags: ['wood'] }),
    asset('prop.sofa', 'glb', { category: 'Furniture/Living room', label: 'Pink sofa' }),
    asset('prop.rock', 'glb'),
    asset('texture.brick', 'image'),
    asset('alpha.thing', 'image', { category: 'Archive' }),
  ];

  it('lists the usual shelves first, then the rest, with counts that include sub-categories', () => {
    const tree = categoryTree(assets);
    expect(tree.map((node) => `${node.name} ${node.count}`)).toEqual(['Characters 1', 'Props 1', 'Textures 1', 'Archive 1', 'Furniture 2']);
    expect(tree.at(-1)!.children.map((node) => node.path)).toEqual(['Furniture/Bedroom', 'Furniture/Living room']);
  });

  it('filters by shelf, words and kind, and sorts by category then name', () => {
    expect(visibleAssets(assets, { kind: 'category', path: 'Furniture' }, '', 'all', null).map((entry) => entry.id)).toEqual(['prop.bed', 'prop.sofa']);
    expect(visibleAssets(assets, { kind: 'all' }, 'pink', 'all', null).map((entry) => entry.id)).toEqual(['prop.sofa']);
    expect(visibleAssets(assets, { kind: 'all' }, 'wood bedroom', 'all', null).map((entry) => entry.id)).toEqual(['prop.bed']);
    expect(visibleAssets(assets, { kind: 'all' }, '', 'image', null).map((entry) => entry.id)).toEqual(['alpha.thing', 'texture.brick']);
    expect(visibleAssets(assets, { kind: 'unused' }, '', 'all', { 'prop.rock': [{ file: 'x', path: 'y' }] }).map((entry) => entry.id)).not.toContain('prop.rock');
  });

  it('says where an asset is used in words, and when its only use is a material nothing paints', () => {
    expect(describeUse({ file: 'scenes/plot.scene.json', path: 'models/#couch-1/asset' })).toBe('Scene plot: model couch-1');
    expect(describeUse({ file: 'project.json', path: 'materials/marble/texture' }, { marble: 'Marble floor' })).toBe('Material Marble floor');
    expect(describeUse({ file: 'scenes/farm.scene.json', path: 'entities/#mika/components/avatar/asset' })).toBe('Scene farm: entity mika');
    const material = [{ file: 'project.json', path: 'materials/marble/texture' }];
    expect(materialsOnlyUse(material, {})).toEqual(['marble']);
    expect(materialsOnlyUse(material, { marble: [{ file: 'scenes/plot.scene.json', path: 'structures/floors/#f/material' }] })).toBeNull();
    expect(materialsOnlyUse([...material, { file: 'scenes/plot.scene.json', path: 'models/#m/asset' }], {})).toBeNull();
    expect(materialsOnlyUse(undefined, {})).toEqual([]);
  });
});
