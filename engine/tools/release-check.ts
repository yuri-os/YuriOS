/**
 * Checks a built game: no development code in its scripts, and nothing in its world folder but what
 * its manifest and project name. `build` runs this after every build.
 * Usage: node tools/release-check.ts <built-game-dir>
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';

/**
 * Strings found only in development code: the bridge's operations, the editor, the inspector, the
 * character page and the generators. If one is in a built script, that code was not left out.
 * `world.build` is matched in quotes, as the operation's name, because a world's own code reads
 * `world.buildingAt` and the like.
 */
export const DEVELOPMENT_MARKERS = ['inspect-edit-preview', 'scenario.run', 'project.edit', 'asset.generate', 'World editor', 'generate-texture', '"world.build"', "'world.build'", 'Wear it as it comes', 'character-source', 'character.outfit', 'GENERATOR_UNAVAILABLE', 'game.capture', 'library-confirm-delete', '/assets/import'];

const filesIn = (dir: string): string[] => readdirSync(dir).flatMap((name) => {
  const full = join(dir, name);
  return statSync(full).isDirectory() ? filesIn(full) : [full];
});

export function checkRelease(out: string): string[] {
  const root = resolve(out);
  const problems: string[] = [];
  const all = filesIn(root);
  for (const file of all.filter((each) => /\.(m?js|html)$/.test(each))) {
    const text = readFileSync(file, 'utf8');
    for (const marker of DEVELOPMENT_MARKERS) if (text.includes(marker)) problems.push(`${relative(root, file)} holds development code: ${/^["']/.test(marker) ? `"${marker.slice(1, -1)}"` : `"${marker}"`}`);
  }
  const world = resolve(root, 'world');
  const project = JSON.parse(readFileSync(resolve(world, 'project.json'), 'utf8')) as { scenes: Record<string, string>; assetManifest: string; artProfiles?: Record<string, string>; content?: Record<string, string>; worlds?: Record<string, string> };
  const manifest = JSON.parse(readFileSync(resolve(world, project.assetManifest), 'utf8')) as { assets: { id: string; uri: string; bytes: number }[] };
  const expected = new Set(['project.json', project.assetManifest, ...Object.values(project.scenes), ...Object.values(project.artProfiles ?? {}), ...Object.values(project.content ?? {})].map((path) => resolve(world, path)));
  // An imported world's own files: its heights, land cover and chunks, beside its world.json.
  for (const path of Object.values(project.worlds ?? {})) {
    const file = resolve(world, path);
    const folder = dirname(file);
    const data = JSON.parse(readFileSync(file, 'utf8')) as { terrain: { file: string }; landcover: { file: string }; chunks: string[] };
    expected.add(file);
    for (const name of [data.terrain.file, data.landcover.file, ...data.chunks.map((key) => `chunks/${key}.json`)]) expected.add(resolve(folder, name));
  }
  for (const asset of manifest.assets) {
    const file = resolve(world, asset.uri);
    expected.add(file);
    const size = statSync(file, { throwIfNoEntry: false })?.size;
    if (size !== asset.bytes) problems.push(`world/${asset.uri} is ${size === undefined ? 'missing' : `${size} bytes, not ${asset.bytes}`}`);
  }
  for (const file of all.filter((each) => each.startsWith(world + sep))) {
    if (!expected.has(file)) problems.push(`${relative(root, file)} is in the game, but nothing in it uses that file`);
  }
  return problems;
}

if (import.meta.main) {
  const out = process.argv[2];
  if (!out) {
    console.error('Usage: node tools/release-check.ts <built-game-dir>');
    process.exit(2);
  }
  const problems = checkRelease(out);
  for (const problem of problems) console.error(problem);
  console.log(problems.length === 0 ? `${resolve(out)} passes the release checks` : `${problems.length} release problems`);
  process.exit(problems.length === 0 ? 0 : 1);
}
