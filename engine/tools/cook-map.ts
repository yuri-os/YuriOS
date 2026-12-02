/** Prepares the same region files the world host streams on demand. */
import { resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { loadProject } from '@yuri3d/runtime/node';
import { RegionServer } from '../packages/world-host/src/regions.ts';

const { positionals: [project, scene], values } = parseArgs({ allowPositionals: true, options: { library: { type: 'string' } } });
if (!project) throw new Error('Usage: npm run cook:map -- <project-dir> [scene] [--library <shared-project-dir>]');
const dir = resolve(project);
const { world } = await loadProject(dir, scene, undefined, { libraryDir: values.library });
if (!world) throw new Error('This scene has no imported map');
const regions = new RegionServer(dir, true);
try {
  const count = await regions.cookAll(world);
  console.log(`Prepared ${count} regions for ${world.file.name} in ${dir}/.yuri3d/render-v1/`);
} finally {
  regions.close();
}
