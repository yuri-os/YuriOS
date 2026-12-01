/**
 * Rewrites JSON files in the engine's layout, so hand-made or generated files diff like edited ones.
 * Usage: node tools/format-json.ts <file>...
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { formatJson } from '@yuri3d/schema';

for (const file of process.argv.slice(2)) writeFileSync(file, formatJson(JSON.parse(readFileSync(file, 'utf8'))));
