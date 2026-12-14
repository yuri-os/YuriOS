/**
 * Packages one scene as a game that runs with no network and no development tools.
 * Usage: node tools/build-game.ts <project-dir> <scene> [out-dir] [--dry-run]
 * --dry-run lists what would be packaged, and writes nothing.
 */
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { SURFACE_LAYERS } from '@yuri3d/adapter-three/world';
import { sceneAssets, sceneMaterials } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { formatJson } from '@yuri3d/schema';
import { checkRelease } from './release-check.ts';

const SERVER = `// Serves this game on loopback, because browsers will not run it straight from a file.
import { createReadStream, realpathSync, statSync } from 'node:fs';
import { createServer } from 'node:http';
import { extname, join, resolve, sep } from 'node:path';

const root = realpathSync(import.meta.dirname);
const types = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.bin': 'application/octet-stream', '.wasm': 'application/wasm', '.glb': 'model/gltf-binary', '.vrm': 'model/gltf-binary', '.vrma': 'model/gltf-binary', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.webp': 'image/webp' };
const port = Number(process.argv[2] ?? 8780);

createServer((req, res) => {
  try {
    const path = decodeURIComponent(new URL(req.url, 'http://local').pathname);
    const candidate = resolve(join(root, path === '/' ? 'index.html' : path));
    const file = realpathSync(candidate);
    const type = types[extname(file).toLowerCase()];
    if (!type || !file.startsWith(root + sep) || !statSync(file).isFile()) throw new Error('not servable');
    const headers = { 'content-type': type, 'x-content-type-options': 'nosniff' };
    if (type === 'image/svg+xml') headers['content-security-policy'] = "default-src 'none'; sandbox";
    res.writeHead(200, headers);
    createReadStream(file).pipe(res);
  } catch {
    res.writeHead(404).end();
  }
}).listen(port, '127.0.0.1', () => console.log(\`Open http://127.0.0.1:\${port}/\`));
`;

const dryRun = process.argv.includes('--dry-run');
const [projectArg, sceneName, outArg] = process.argv.slice(2).filter((arg) => arg !== '--dry-run');
if (!projectArg || !sceneName) {
  console.error('Usage: node tools/build-game.ts <project-dir> <scene> [out-dir] [--dry-run]');
  process.exit(2);
}
const repo = resolve(import.meta.dirname, '..');
const projectDir = resolve(projectArg);
const out = resolve(outArg ?? 'dist/game');
const data = await loadProject(projectDir, sceneName);

// Only what this scene can reach, so other scenes and their assets stay out of the package.
const used = sceneAssets(data);
// A world is drawn with surfaces the renderer names itself, which no scene file mentions.
if (data.scene.world) for (const layer of SURFACE_LAYERS) used.add(layer.asset);
const materials = sceneMaterials(data);
const assets = data.manifest.assets.filter((asset) => used.has(asset.id));

if (dryRun) {
  const bytes = assets.reduce((sum, asset) => sum + asset.bytes, 0);
  console.log(`Would build ${sceneName} to ${out} with ${assets.length} assets (${(bytes / 1e6).toFixed(1)} MB) and ${Object.keys(materials).length} materials:`);
  for (const asset of assets) console.log(`  ${asset.id}  ${asset.uri}  ${(asset.bytes / 1e6).toFixed(2)} MB`);
  console.log('Nothing was written.');
  process.exit(0);
}
// The build empties its folder first, so it only ever empties an earlier build.
if (existsSync(out) && readdirSync(out).length > 0 && !existsSync(resolve(out, 'serve.mjs'))) {
  console.error(`${out} has files in it and is not an earlier build, so it was left alone. Choose an empty folder with --out`);
  process.exit(1);
}

execFileSync(process.execPath, [resolve(repo, 'node_modules/vite/bin/vite.js'), 'build', resolve(repo, 'apps/preview'), '--outDir', out, '--emptyOutDir'], {
  cwd: repo,
  env: { ...process.env, VITE_YURI3D_RELEASE: '1' },
  stdio: ['ignore', 'ignore', 'inherit'],
});

const world = resolve(out, 'world');
rmSync(world, { recursive: true, force: true });
const write = (path: string, value: unknown) => {
  const file = resolve(world, path);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, formatJson(value));
};

for (const asset of assets) {
  const target = resolve(world, asset.uri);
  mkdirSync(dirname(target), { recursive: true });
  copyFileSync(resolve(projectDir, asset.uri), target);
}

const scenePath = `scenes/${sceneName}.scene.json`;
const contentPath = data.scene.content ? `content/${data.scene.content}.json` : null;
write(scenePath, data.scene);
if (contentPath) write(contentPath, data.content);
// The characters its actors name, which the page reads when it loads the scene.
for (const [id, character] of Object.entries(data.characters ?? {})) write(`characters/${id}/character.json`, character);
write('assets/manifest.json', { ...data.manifest, assets });
const artProfiles: Record<string, string> = {};
for (const profile of data.artProfiles) {
  artProfiles[profile.id] = `profiles/${profile.id}.json`;
  write(artProfiles[profile.id]!, profile);
}
// The world the scene stands on, with its heights, land cover and chunks, and no other.
let worlds: Record<string, string> | null = null;
if (data.scene.world && data.world) {
  const id = data.scene.world.id;
  const from = dirname(resolve(projectDir, data.project.worlds![id]!));
  const file = data.world.file;
  for (const name of ['world.json', file.terrain.file, file.landcover.file, ...file.chunks.map((key) => `chunks/${key}.json`)]) {
    const target = resolve(world, `worlds/${id}`, name);
    mkdirSync(dirname(target), { recursive: true });
    copyFileSync(resolve(from, name), target);
  }
  worlds = { [id]: `worlds/${id}/world.json` };
}
const { content: _content, materials: _materials, worlds: _worlds, ...project } = data.project;
write('project.json', {
  ...project,
  ...(Object.keys(materials).length > 0 ? { materials } : {}),
  entryScene: sceneName,
  scenes: { [sceneName]: scenePath },
  assetManifest: 'assets/manifest.json',
  artProfiles,
  ...(contentPath ? { content: { [data.scene.content!]: contentPath } } : {}),
  ...(worlds ? { worlds } : {}),
});
writeFileSync(resolve(out, 'serve.mjs'), SERVER);
const problems = checkRelease(out);
if (problems.length > 0) {
  for (const problem of problems) console.error(problem);
  console.error(`The build in ${out} failed its release checks`);
  process.exit(1);
}
console.log(`Built ${sceneName} to ${out} with ${assets.length} assets. Start it with: node ${resolve(out, 'serve.mjs')}`);
