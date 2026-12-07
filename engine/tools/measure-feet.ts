/**
 * Loads real VRMs and clips without a browser, and reports how far the lowest skinned vertex is
 * from the ground in each locomotion state. 0 means touching; positive floats; negative sinks.
 * Usage: node tools/measure-feet.ts
 */
import { loadProject } from '@yuri3d/runtime/node';
import { measureGroundContact } from '../tests/support/feet.ts';

const { manifest } = await loadProject('examples/m0-fixture', 'm1');
for (const asset of manifest.assets.filter((candidate) => candidate.kind === 'vrm')) {
  const rows = await measureGroundContact('examples/m0-fixture', manifest, asset.id);
  for (const row of rows) {
    const cm = (value: number) => (value * 100).toFixed(1).padStart(6);
    console.log(`${asset.id.padEnd(13)} ${row.state.padEnd(4)} lowest ${cm(row.lowestMin)}..${cm(row.lowestMax)}  soles L ${cm(row.leftMean)} R ${cm(row.rightMean)}  ankle travel Y ${cm(row.ankleTravelY)} XZ ${cm(row.ankleTravelXZ)} cm  planted slip ${row.plantedSlip.toFixed(2)} drift ${row.plantedDrift.toFixed(2)} m/s  ankle lift ${cm(row.ankleLift)}`);
  }
}
