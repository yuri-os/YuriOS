/**
 * Generates furnishings on this machine: a reference picture of each through ComfyUI (Qwen-Image),
 * then a textured model from that picture through Microsoft TRELLIS (MIT). Both are registered as project
 * assets with their prompt, seed, model and provenance, the same way the asset library does it.
 * The pictures come first, so a bad one can be drawn again (`--pictures --replace --only ...`)
 * before ten minutes go into its model. Assets that already exist are skipped, so a stopped run can
 * be started again.
 * Usage: node tools/make-props.ts <project-dir> [--set apartment|highrise|cottage] [--pictures | --models] [--only <name>,<name>] [--replace]
 */
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { Backups } from '@yuri3d/authoring';
import { GenerationJobs } from '@yuri3d/asset-pipeline/jobs';
import type { GenerationRequest } from '@yuri3d/schema';
import { providersFor, readServices } from '../apps/preview/services.ts';

export interface PropOrder {
  /** `reference.<name>` is the picture and `prop.<name>` the model. */
  name: string;
  prompt: string;
  seed: number;
}

/** The example apartment's furnishings: dark metal, black and violet, a lived-in flat over a neon city. */
export const APARTMENT_PROPS: PropOrder[] = [
  { name: 'loft-bed', prompt: 'A modern single bed with a low dark gunmetal metal frame, a thick charcoal grey mattress, a rumpled plum purple blanket and one grey pillow, a plain low headboard', seed: 5101 },
  { name: 'computer-desk', prompt: 'A long sleek black metal computer desk with a thin dark top, angular legs and an open lower shelf, nothing on it', seed: 5102 },
  { name: 'gaming-chair', prompt: 'A black and violet gaming office chair with a high padded back, armrests and a five-star base on wheels', seed: 5103 },
  { name: 'kitchenette', prompt: 'A compact kitchenette unit: a dark charcoal base cabinet with two doors, a brushed steel countertop with a small sink and tap and a two-ring hob', seed: 5104 },
  { name: 'mini-fridge', prompt: 'A small black mini fridge with a single door and a thin vertical chrome handle', seed: 5105 },
  { name: 'bookcase', prompt: 'A narrow dark metal bookcase with four open shelves holding books, a few small boxes and a small plant', seed: 5106 },
  { name: 'monstera', prompt: 'A tall monstera plant with large split green leaves in a matte black round pot', seed: 5107 },
  { name: 'coffee-table', prompt: 'A low rectangular coffee table with a smoked black glass top and a thin dark metal frame', seed: 5108 },
  { name: 'floor-lamp', prompt: 'A slim modern floor lamp: a round black base, a thin black pole and a long white light tube at the top', seed: 5109 },
  { name: 'kettle', prompt: 'A matte black electric kettle on its round base', seed: 5110 },
  { name: 'noodle-cups', prompt: 'Three instant cup noodle cups standing together, red and white paper cups with peel-back lids', seed: 5111 },
];

/** The high-rise's lobby and the duplex's upper floor, in the same dark metal, black and neon. */
export const HIGHRISE_PROPS: PropOrder[] = [
  { name: 'vending-machine', prompt: 'A tall drinks vending machine with a glowing front panel of rows of colourful cans and bottles behind glass, a dark metal body with cyan and pink light strips, no logos, no text', seed: 6101 },
  { name: 'mailboxes', prompt: 'A wall unit of small brushed steel apartment mailboxes in a grid of four rows and six columns, each with a slot and a tiny keyhole, on a dark metal frame', seed: 6102 },
  { name: 'reception-desk', prompt: 'A modern concierge reception desk: a long curved counter of black polished stone with a thin glowing cyan light strip along its base and two slim monitors on top', seed: 6103 },
  { name: 'lobby-sofa', prompt: 'A long low modern lobby sofa without a back, a bench seat of dark grey leather cushions on a thin black metal frame', seed: 6104 },
  { name: 'potted-palm', prompt: 'A tall indoor palm tree with green fronds in a large square matte black planter', seed: 6105 },
  { name: 'double-bed', prompt: 'A low modern double platform bed with a dark wood frame, a white mattress, a crumpled dark violet duvet, two grey pillows and a padded dark grey headboard', seed: 6106 },
  { name: 'wardrobe', prompt: 'A tall modern wardrobe with two sliding doors of dark smoked glass and a black metal frame', seed: 6107 },
  { name: 'arcade-cabinet', prompt: 'An upright retro arcade game cabinet with a glowing screen, a joystick and buttons on the control panel, black sides with pink and cyan neon stripes, no logos, no text', seed: 6108 },
  { name: 'server-rack', prompt: 'A home server rack cabinet with a glass front door, stacked black servers inside with many small blue and green indicator lights, cables neatly bundled', seed: 6109 },
  { name: 'bar-stool', prompt: 'A modern bar stool with a round black leather seat, a thin black metal stem, a round base and a footrest ring', seed: 6110 },
];

/** The lakeside cottage: warm wood, cream linen, wool and brass inside; a garden, a fire pit and a jetty outside. */
export const COTTAGE_PROPS: PropOrder[] = [
  // Inside
  { name: 'cottage-bed', prompt: 'A cosy wooden double bed with a carved honey pine headboard and footboard, a thick white duvet, plump pillows and a colourful handmade patchwork quilt folded across the foot of the bed', seed: 7301 },
  { name: 'wood-stove', prompt: 'A black cast iron wood burning stove on short curved legs with a small glass door showing glowing orange flames and logs inside, a short black flue pipe on top', seed: 7302 },
  { name: 'armchair', prompt: 'A deep cosy wingback armchair upholstered in soft mustard yellow wool with wooden feet and a chunky cream knitted throw draped over one arm', seed: 7303 },
  { name: 'sofa', prompt: 'A plump three seat sofa in sage green linen with rolled arms, wooden feet, soft cushions and two patterned throw pillows', seed: 7304 },
  { name: 'rustic-coffee-table', prompt: 'A low rustic coffee table made of a thick slab of reclaimed oak with chunky square legs, a few books and a candle on top', seed: 7305 },
  { name: 'cottage-bookcase', prompt: 'A tall wooden bookcase in warm oak with five shelves filled with old books, small potted plants, candles and ceramic jars', seed: 7306 },
  { name: 'farmhouse-table', prompt: 'A rustic farmhouse dining table of pale scrubbed pine with turned legs, nothing on it', seed: 7307 },
  { name: 'windsor-chair', prompt: 'A wooden spindle back Windsor dining chair in honey coloured wood with a saddle seat', seed: 7308 },
  { name: 'kitchen-counter', prompt: 'A farmhouse kitchen counter unit: cream painted wooden cabinets with brass knobs, a thick butcher block wooden worktop, a white ceramic farmhouse sink with a brass tap', seed: 7309 },
  { name: 'range-cooker', prompt: 'A vintage cream enamel kitchen range cooker with two oven doors, chrome handles and four burners on top, a copper kettle on one burner', seed: 7310 },
  { name: 'kitchen-dresser', prompt: 'A painted sage green kitchen dresser: closed cupboards below and open plate rack shelves above holding white plates, mugs and jars', seed: 7311 },
  { name: 'writing-desk', prompt: 'A small antique writing desk in walnut with one drawer and slender legs, a green glass banker lamp, an open notebook and a mug on top', seed: 7312 },
  { name: 'reading-lamp', prompt: 'A floor reading lamp with a slim antique brass stand and a pleated cream linen shade', seed: 7313 },
  { name: 'pine-wardrobe', prompt: 'A tall antique pine wardrobe with two panelled doors, a carved top and small brass handles', seed: 7314 },
  { name: 'fiddle-fig', prompt: 'A tall fiddle leaf fig plant with big glossy green leaves in a woven seagrass basket', seed: 7315 },
  { name: 'pothos-pot', prompt: 'A trailing pothos plant with long green and cream vines in a terracotta pot', seed: 7316 },
  { name: 'record-player', prompt: 'A vintage record player with its lid open on a small mid century walnut cabinet with tapered legs, a few records leaning beside it', seed: 7317 },
  { name: 'bedside-table', prompt: 'A small wooden bedside table with one drawer, a small brass oil lamp style table lamp and a stack of books on top', seed: 7318 },
  // Outside
  { name: 'rowboat', prompt: 'A small wooden rowboat painted white with a faded blue stripe, two wooden oars resting inside it', seed: 7401 },
  { name: 'adirondack-chair', prompt: 'A weathered wooden Adirondack chair painted soft white, slatted back and wide arms', seed: 7402 },
  { name: 'fire-pit', prompt: 'A round fire pit ring of stacked grey stones with split logs burning with low orange flames inside', seed: 7403 },
  { name: 'woodpile', prompt: 'A neat stack of split firewood logs piled on a low wooden rack, pale cut ends facing out', seed: 7404 },
  { name: 'raised-bed', prompt: 'A rectangular raised wooden garden bed filled with dark soil and rows of lettuces, herbs, carrots and a few tomato plants on canes', seed: 7405 },
  { name: 'hydrangea', prompt: 'A round blooming hydrangea bush with big clusters of soft blue and pink flowers and green leaves', seed: 7406 },
  { name: 'lantern-post', prompt: 'A short freestanding wooden garden lantern post about as tall as a person, a square dark wood post standing on the ground with a small iron arm at its top from which a black iron lantern with glass panes and a glowing candle hangs; the whole post from its foot to its top fully in view, small in the frame with space all round', seed: 7417 },
  { name: 'garden-bench', prompt: 'A weathered wooden garden bench with a slatted seat and back and simple arms', seed: 7408 },
  { name: 'wheelbarrow', prompt: 'An old wooden wheelbarrow with a single wheel, filled with orange pumpkins and a few sunflowers', seed: 7409 },
  { name: 'picket-fence', prompt: 'A straight section of white wooden picket fence with pointed pickets, two posts and two rails, about two metres long, seen from the front', seed: 7410 },
  { name: 'flower-barrel', prompt: 'A half wooden barrel planter overflowing with pink geraniums, white daisies and trailing ivy', seed: 7411 },
  { name: 'porch-rocker', prompt: 'A wooden porch rocking chair in natural honey wood with a spindle back and a plaid wool cushion on the seat', seed: 7412 },
  { name: 'window-box', prompt: 'A long narrow wooden window flower box planter overflowing with red geraniums, small white flowers and trailing green ivy', seed: 7413 },
];

const SETS: Record<string, PropOrder[]> = { apartment: APARTMENT_PROPS, highrise: HIGHRISE_PROPS, cottage: COTTAGE_PROPS };

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    set: { type: 'string', default: 'apartment' },
    pictures: { type: 'boolean', default: false },
    models: { type: 'boolean', default: false },
    only: { type: 'string' },
    replace: { type: 'boolean', default: false },
  },
});
const set = SETS[values.set];
if (!set) {
  console.error(`No prop set ${values.set}: choose ${Object.keys(SETS).join(' or ')}`);
  process.exit(2);
}
const projectDir = resolve(positionals[0] ?? 'examples/m0-fixture');
const only = values.only ? new Set(values.only.split(',')) : null;
const chosen = set.filter((order) => !only || only.has(order.name));
const doPictures = !values.models;
const doModels = !values.pictures;

type Manifest = { assets: { id: string; sha256: string }[] };
const manifest = async () => JSON.parse(await readFile(resolve(projectDir, 'assets/manifest.json'), 'utf8')) as Manifest;

const jobs = new GenerationJobs({ projectDir, providers: providersFor(await readServices()), backups: new Backups(projectDir) });
await jobs.start();

/** Submits the requests, reports progress until all are done, and says which failed. */
async function run(requests: GenerationRequest[], what: string): Promise<number> {
  if (!requests.length) {
    console.log(`No ${what} to make.`);
    return 0;
  }
  const ids: string[] = [];
  for (const request of requests) {
    let job;
    try {
      job = await jobs.submit(request);
    } catch (error) {
      // An open preview of this project runs its jobs, and refuses others until it ends.
      if ((error as { code?: string }).code !== 'BUSY') throw error;
      console.error((error as Error).message);
      process.exit(2);
    }
    ids.push(job.id);
    console.log(`Queued ${request.assetId} (${job.id})`);
  }
  let last = '';
  const timer = setInterval(() => {
    const states = ids.map((id) => jobs.list().find((job) => job.id === id)).map((job) => `${job?.request.assetId.replace(/^(reference|prop)\./, '')}:${job?.state}${job?.state === 'running' ? ` ${Math.round((job.progress ?? 0) * 100)}%` : ''}`).join(' ');
    if (states !== last) console.log(`${new Date().toISOString().slice(11, 19)} ${states}`);
    last = states;
  }, 10_000);
  await jobs.whenIdle();
  clearInterval(timer);
  let failed = 0;
  for (const id of ids) {
    const job = jobs.list().find((candidate) => candidate.id === id);
    if (job?.state !== 'succeeded') {
      failed++;
      console.error(`${job?.request.assetId}: ${job?.state} ${job?.error?.code ?? ''} ${job?.error?.message ?? ''}`);
    }
  }
  console.log(failed ? `${failed} of ${ids.length} ${what} failed` : `Made ${ids.length} ${what}`);
  return failed;
}

let failed = 0;
if (doPictures) {
  const have = new Set((await manifest()).assets.map((asset) => asset.id));
  failed += await run(chosen
    .filter((order) => values.replace || !have.has(`reference.${order.name}`))
    .map((order) => ({ assetId: `reference.${order.name}`, category: 'image', provider: 'comfyui', prompt: order.prompt, seed: order.seed, params: { size: 1024 } })), 'pictures');
}
if (doModels) {
  const assets = (await manifest()).assets;
  const requests: GenerationRequest[] = [];
  for (const order of chosen) {
    if (!values.replace && assets.some((asset) => asset.id === `prop.${order.name}`)) continue;
    const picture = assets.find((asset) => asset.id === `reference.${order.name}`);
    if (!picture) {
      console.error(`prop.${order.name} has no picture yet: run with --pictures first`);
      failed++;
      continue;
    }
    // The prompt is kept with the model's provenance. The picture is what it is made from.
    requests.push({ assetId: `prop.${order.name}`, category: 'prop', provider: 'trellis', prompt: order.prompt, references: [picture.sha256], seed: 1 });
  }
  failed += await run(requests, 'models');
}
jobs.dispose();
process.exit(failed ? 1 : 0);
