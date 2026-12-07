/**
 * Builds a project's assets/manifest.json from assets/sources.json, and writes assets/import-report.json.
 * If any asset fails, the report says why and the previous manifest stays in place.
 * The files it replaces are kept first in <project>/.yuri3d/backups. A manifest from a newer engine is left alone.
 * Usage: node tools/import-assets.ts <project-dir> [--dry-run]
 * --dry-run imports and reports, and writes nothing.
 */
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { readFile, rename, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { runImport, type AssetSource } from '@yuri3d/asset-pipeline';
import { Backups } from '@yuri3d/authoring';
import { SCHEMA_VERSION, newerFormat } from '@yuri3d/schema';

const dryRun = process.argv.includes('--dry-run');
const projectDir = process.argv.slice(2).find((arg) => arg !== '--dry-run');
if (!projectDir) {
  console.error('Usage: node tools/import-assets.ts <project-dir> [--dry-run]');
  process.exit(2);
}

const assetsDir = resolve(projectDir, 'assets');
const sources = JSON.parse(await readFile(resolve(assetsDir, 'sources.json'), 'utf8')) as AssetSource[];
const { report, assets } = runImport(
  sources,
  (file) => new Uint8Array(readFileSync(resolve(assetsDir, file))),
  (bytes) => createHash('sha256').update(bytes).digest('hex'),
);

const existing = await readFile(resolve(assetsDir, 'manifest.json'), 'utf8').then(JSON.parse, () => null) as unknown;
const newer = newerFormat(existing);
if (newer !== null) {
  console.error(`assets/manifest.json is in format ${newer}, from a newer version of the engine, which writes format ${SCHEMA_VERSION}. It was left alone. Update the engine to import into this project`);
  process.exit(1);
}

if (dryRun) {
  for (const entry of report.assets) {
    for (const warning of entry.warnings) console.warn(`${entry.id}: ${warning}`);
    if (entry.error) console.error(`${entry.id}: ${entry.error.code}: ${entry.error.message}`);
  }
  const before = new Map(((existing as { assets?: { id: string; sha256: string }[] } | null)?.assets ?? []).map((asset) => [asset.id, asset.sha256]));
  const added = assets.filter((asset) => !before.has(asset.id)).map((asset) => asset.id);
  const changed = assets.filter((asset) => before.has(asset.id) && before.get(asset.id) !== asset.sha256).map((asset) => asset.id);
  const removed = [...before.keys()].filter((id) => !assets.some((asset) => asset.id === id));
  console.log(report.ok
    ? `Would write ${assets.length} assets to the manifest: ${added.length} new, ${changed.length} changed, ${removed.length} removed.${[...added.map((id) => `\n  + ${id}`), ...changed.map((id) => `\n  ~ ${id}`), ...removed.map((id) => `\n  - ${id}`)].join('')}\nNothing was written.`
    : 'The import would fail, so the manifest would be left as it is. Nothing was written.');
  process.exit(report.ok ? 0 : 1);
}

const backups = new Backups(projectDir);
/** A rename replaces the file whole, so an interrupted write cannot leave half a manifest. */
const writeWhole = async (name: string, value: unknown) => {
  const path = resolve(assetsDir, name);
  await backups.keep(path);
  await writeFile(`${path}.tmp`, `${JSON.stringify(value, null, 2)}\n`);
  await rename(`${path}.tmp`, path);
};

await writeWhole('import-report.json', report);
for (const entry of report.assets) {
  for (const warning of entry.warnings) console.warn(`${entry.id}: ${warning}`);
  if (entry.error) console.error(`${entry.id}: ${entry.error.code}: ${entry.error.message}`);
}
if (!report.ok) {
  console.error('Import failed, so the manifest was left as it was. See assets/import-report.json');
  process.exit(1);
}
await writeWhole('manifest.json', { schemaVersion: SCHEMA_VERSION, assets });
console.log(`Wrote ${assets.length} assets to the manifest`);
