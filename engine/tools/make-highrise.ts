/**
 * Writes the Hong Kong high-rise scene: a 34-storey tower on the Tsim Sha Tsui waterfront in the
 * `hong-kong` world, where the InterContinental stands, with a duplex on floors 30 and 31 looking
 * south across Victoria Harbour, landscaped forecourt/promenade grounds, stairwell and lift.
 *
 * Powered by `tools/tower-builder.ts` so the same architecture and polish can generate towers in
 * any imported city (see `tools/make-location.ts`).
 *
 * Usage: node tools/make-highrise.ts [project-dir] [--dry-run] [--leave-out-missing]
 */
import { resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { buildTowerScene, writeTowerScene } from './tower-builder.ts';

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    'dry-run': { type: 'boolean', default: false },
    'leave-out-missing': { type: 'boolean', default: false },
  },
});
const projectDir = resolve(positionals[0] ?? 'examples/m0-fixture');

const built = await buildTowerScene({
  projectDir,
  sceneId: 'highrise',
  worldId: 'hong-kong',
  origin: [914, -678],
  groundY: 2.15,
  clear: [[[866, -733], [996, -733], [996, -635], [866, -635]]],
  theme: 'kowloon-night',
  viewDistance: 2200,
  storeys: 34,
  homeStorey: 30,
  leaveOutMissing: values['leave-out-missing'],
});

if (built.missingProps.length) {
  console.log(`Left out, with no model yet: ${built.missingProps.map((prop) => `prop.${prop}`).join(', ')}. Make them with tools/make-props.ts --set highrise, then run this again.`);
}
const { counts } = built;
console.log(`${counts.boxes} boxes, ${counts.walls} walls, ${counts.stairs} flights, ${counts.models} models, ${counts.lights} lights, ${counts.liftStops} lift stops`);

const outcome = await writeTowerScene(projectDir, built, values['dry-run']);
if (values['dry-run']) {
  console.log(outcome.changed.length ? `Would write ${outcome.changed.join(', ')}. Nothing was written.` : 'Nothing would change.');
  process.exit(0);
}
for (const file of outcome.changed) console.log(`Wrote ${file}`);
if (!outcome.valid) {
  for (const problem of outcome.problems) console.error(`${problem.file}: ${problem.message}`);
  process.exit(1);
}
console.log('The project validates.');
