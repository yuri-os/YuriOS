/**
 * Generates the surfaces worlds and rooms are drawn with, through this machine's ComfyUI (Qwen-Image),
 * and registers each as a project asset with its prompt, seed and model, the same way the asset
 * library's generation does. The few a picture model will not draw flat and even are drawn in code
 * instead (`tools/world-patterns.ts`), through the same jobs.
 * - `world`: the ground, building and bark surfaces an imported world is drawn with. A world draws
 *   with a flat colour where one is missing, so they are optional.
 * - `apartment`: the surfaces and pictures of the example apartment (`scenes/apartment.scene.json`).
 * Textures that already exist are skipped, so the run can be stopped and started again.
 * - `cottage`: the lakeside cottage's logs, boards, shingles, stone and rug (`scenes/cottage.scene.json`).
 * Usage: node tools/make-textures.ts <project-dir> [--set world|apartment|highrise|cottage] [--only <id>,<id>] [--replace]
 */
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { Backups } from '@yuri3d/authoring';
import { GenerationJobs } from '@yuri3d/asset-pipeline/jobs';
import { comfyProvider } from '@yuri3d/adapter-generator-comfyui';
import { readServices } from '../apps/preview/services.ts';
import { patternProvider, type PatternName } from './world-patterns.ts';

/** The ground layers, in the order the terrain's texture array keeps them, then building surfaces. */
export interface TextureOrder {
  id: string;
  prompt: string;
  seed: number;
  /** Drawn in code by this pattern, rather than by the picture model. */
  pattern?: PatternName;
  /** A whole picture, such as a view or a sign, sent as written and not made to tile. */
  picture?: boolean;
}

export const WORLD_TEXTURES: TextureOrder[] = [
  { id: 'texture.world-grass', prompt: 'Short green lawn grass seen from directly above, dense blades with small natural variation in colour, a few clover leaves', seed: 1101 },
  { id: 'texture.world-forest-floor', prompt: 'Forest floor seen from directly above: brown fallen needles, dry leaves, moss patches and small twigs on dark soil', seed: 1102 },
  { id: 'texture.world-dirt', prompt: 'Packed brown earth footpath seen from directly above, dry soil with small pebbles and fine cracks', seed: 1103 },
  { id: 'texture.world-rock', prompt: 'Weathered grey limestone rock face seen straight on, alpine cliff surface with cracks, lichen spots and rough grain', seed: 1104 },
  { id: 'texture.world-sand', prompt: 'Fine pale beach sand seen from directly above, with gentle ripples and tiny shell fragments', seed: 1105 },
  { id: 'texture.world-gravel', prompt: 'Grey crushed stone gravel seen from directly above, angular stones of mixed sizes', seed: 1106 },
  { id: 'texture.world-asphalt', prompt: 'Road asphalt drawn in code: dark binder with light and dark aggregate stones and broad worn patches', seed: 3107, pattern: 'asphalt' },
  { id: 'texture.world-paving', prompt: 'Granite setts drawn in code: rows of grey stones with rounded tops and dark joints', seed: 3108, pattern: 'setts' },
  { id: 'texture.world-farmland', prompt: 'Ploughed soil drawn in code: straight furrows, clods on the ridges and a few green shoots', seed: 3109, pattern: 'furrows' },
  { id: 'texture.world-meadow', prompt: 'Wild meadow seen from directly above, long green and yellow grass with small white and yellow flowers', seed: 1110 },
  { id: 'texture.world-snow', prompt: 'Close-up photograph from directly above of fresh white powder snow, uniform fine crystalline grain with very subtle soft undulations, pure white with light grey shading, no blue', seed: 2111 },
  { id: 'texture.world-mud', prompt: 'Wet dark lake-bed mud and silt seen from directly above, with small stones and sunken leaves', seed: 1112 },
  { id: 'texture.world-plaster', prompt: 'Close-up of a smooth off-white stucco render wall, uniform fine sandy grain with faint subtle mottling, one continuous surface with no joints, no tiles, no lines, no panels', seed: 2201 },
  { id: 'texture.world-brick', prompt: 'Red clay brick wall in running bond with light grey mortar joints, straight even courses', seed: 1202 },
  { id: 'texture.world-concrete', prompt: 'Close-up of a smooth light grey concrete wall, one continuous surface with fine pores and subtle mottling, no joints, no grid, no lines, no panels', seed: 2203 },
  { id: 'texture.world-stone-wall', prompt: 'Old rough stone masonry wall of grey and beige rubble stones with mortar', seed: 1204 },
  { id: 'texture.world-roof-tiles', prompt: 'Red-brown clay roof tiles in overlapping rows, seen straight on, even rows', seed: 1301 },
  { id: 'texture.world-roof-slate', prompt: 'Dark grey slate roof shingles in overlapping rows, seen straight on, even rows', seed: 1302 },
  { id: 'texture.world-roof-flat', prompt: 'Flat roof membrane drawn in code: fine grey mineral granules, weathered patches and lapped seams', seed: 3303, pattern: 'granules' },
  { id: 'texture.world-bark', prompt: 'Brown tree bark close up, deep vertical furrows and ridges', seed: 1401 },
];

/** The example apartment: a dark metal room high over a city at night, lit by neon. */
export const APARTMENT_TEXTURES: TextureOrder[] = [
  { id: 'texture.metal-deck', prompt: 'Dark steel floor deck plates with a fine diamond tread pattern, straight bolted seams between square plates, light scuffs and faint grime', seed: 4101 },
  { id: 'texture.wall-panels', prompt: 'Dark blue-grey painted metal wall panels with thin recessed seams, small rivets, a few scratches and faint grime streaks', seed: 4102 },
  { id: 'texture.fabric', prompt: 'Dark charcoal woven cotton fabric close up, soft fine weave with very subtle creases', seed: 4103 },
  { id: 'texture.city-night', prompt: 'Aerial photograph of a dense futuristic city at night seen from high up: tall towers with thousands of small lit windows, glowing pink, violet and cyan neon signs on the buildings, light rain haze, a deep blue-black sky above, distant towers fading into mist, the image filled edge to edge with the city. Nothing in the foreground, no frame, no border, no people, no readable text, no watermark.', seed: 4204, picture: true },
  { id: 'texture.neon-sign', prompt: 'A glowing neon sign on a pure black background, front view, flat and centred: the word RAMEN in bright cyan neon tubes above a simple pink neon noodle bowl, a soft glow around the tubes, no wall, no frame, no other text.', seed: 4105, picture: true },
  { id: 'texture.terminal', prompt: 'A terminal screen drawn in code: a file list, lines of green and cyan code, a line graph and meters on dark navy', seed: 4306, pattern: 'terminal' },
];

/** The Kowloon high-rise: its glass face, its lobby and stairwell, the duplex's floor, and signs. */
export const HIGHRISE_TEXTURES: TextureOrder[] = [
  { id: 'texture.tower-facade', prompt: 'A glass tower face drawn in code: eight bays by four storeys of blue-black panes between mullions and floor bands, a fifth of the rooms lit', seed: 6301, pattern: 'curtain-wall' },
  { id: 'texture.lobby-floor', prompt: 'Black terrazzo drawn in code: white, grey and gold chips in dark stone, square tiles with fine joints', seed: 6302, pattern: 'terrazzo' },
  { id: 'texture.polished-concrete', prompt: 'Polished concrete drawn in code: soft grey clouds, small pores and saw-cut joints', seed: 6303, pattern: 'concrete' },
  { id: 'texture.stairwell-wall', prompt: 'A flat painted concrete wall photographed straight on, filling the image: pale grey paint, scuffs, water stains, a few peeling stickers and small graffiti tags in pink and cyan spray paint, evenly spread over the wall. Only the flat wall, no floor, no ceiling, no stairs, no stripes, no perspective.', seed: 6214 },
  { id: 'texture.neon-vertical', prompt: 'A tall vertical neon shop sign on a pure black background, front view, flat and centred: a column of five large abstract glowing glyphs in bright pink and cyan neon tubes inside a thin glowing rectangular border, a soft glow around the tubes, no wall, no readable words.', seed: 6205, picture: true },
  { id: 'texture.neon-koi', prompt: 'A glowing neon sign on a pure black background, front view, flat and centred: a large koi fish curving in a circle drawn in bright orange and pink neon tubes, with cyan neon water ripples beneath it, a soft glow around the tubes, no wall, no frame, no text.', seed: 6206, picture: true },
  { id: 'texture.holo-ad', prompt: 'A glowing hologram graphic filling the whole image edge to edge: a translucent cyan and violet stylised lotus flower in the middle over a deep navy background with faint horizontal scan lines, small abstract glyphs in the four corners, digital noise. Flat, front on, no screen frame, no room, no ceiling, no floor, no readable words, no people.', seed: 6217, picture: true },
];

/** The lakeside cottage: a log cabin in the woods with a fieldstone chimney, plank floors and a jetty. */
export const COTTAGE_TEXTURES: TextureOrder[] = [
  // The wood, stone and limewash are drawn in code (tools/world-patterns.ts), because the picture model
  // draws them as clip art, in perspective or cut into tiles, and never with straight, even rows.
  { id: 'texture.cottage-logs', prompt: 'Log cabin wall: horizontal round pine logs with pale chinking', seed: 7101, pattern: 'log-wall' },
  { id: 'texture.cottage-pine-boards', prompt: 'Knotty pine boards standing vertically, with V-grooves', seed: 7102, pattern: 'pine-boards' },
  { id: 'texture.cottage-oak-floor', prompt: 'Oak floorboards with staggered end joints', seed: 7103, pattern: 'oak-planks' },
  { id: 'texture.cottage-shingles', prompt: 'Weathered cedar shingles in staggered rows, with moss in the laps', seed: 7104, pattern: 'shingles' },
  { id: 'texture.cottage-fieldstone', prompt: 'Rounded grey, beige and rust fieldstones in pale mortar', seed: 7105, pattern: 'fieldstone' },
  { id: 'texture.cottage-deck', prompt: 'Weathered deck boards with gaps and nail heads', seed: 7106, pattern: 'deck-boards' },
  { id: 'texture.cottage-plaster', prompt: 'Cream limewash with soft trowel clouds', seed: 7107, pattern: 'limewash' },
  { id: 'texture.cottage-tiles', prompt: 'Handmade glazed ceramic wall tiles in soft cream and sage green, small square tiles with slightly uneven glaze and thin white grout lines, seen straight on', seed: 7108 },
  { id: 'texture.cottage-wool', prompt: 'Chunky cream and oatmeal wool knit blanket texture close up, soft cable knit pattern, cosy', seed: 7109 },
  { id: 'texture.cottage-soil', prompt: 'Rich dark tilled garden soil seen from directly above, crumbly moist earth with tiny pebbles and bits of straw', seed: 7110 },
  { id: 'texture.cottage-rug', prompt: 'A rectangular handwoven wool rug photographed from directly above, filling the whole image edge to edge: a warm folk pattern of terracotta red, mustard yellow, deep teal and cream stripes and diamonds with a fringed border, soft wool texture. No floor visible, no furniture, no shadows, flat and square on, no perspective.', seed: 7211, picture: true },
];

const SETS: Record<string, TextureOrder[]> = { world: WORLD_TEXTURES, apartment: APARTMENT_TEXTURES, highrise: HIGHRISE_TEXTURES, cottage: COTTAGE_TEXTURES };

const { values, positionals } = parseArgs({ allowPositionals: true, options: { set: { type: 'string', default: 'world' }, only: { type: 'string' }, replace: { type: 'boolean', default: false } } });
const set = SETS[values.set];
if (!set) {
  console.error(`No texture set ${values.set}: choose ${Object.keys(SETS).join(' or ')}`);
  process.exit(2);
}
const projectDir = resolve(positionals[0] ?? 'examples/m0-fixture');
const only = values.only ? new Set(values.only.split(',')) : null;
const manifest = JSON.parse(await readFile(resolve(projectDir, 'assets/manifest.json'), 'utf8')) as { assets: { id: string }[] };
const have = new Set(manifest.assets.map((asset) => asset.id));
const wanted = set.filter((texture) => (!only || only.has(texture.id)) && (values.replace || !have.has(texture.id)));
if (!wanted.length) {
  console.log(`Every ${values.set} texture is already in the project.`);
  process.exit(0);
}

const services = await readServices();
const jobs = new GenerationJobs({ projectDir, providers: [comfyProvider(services.comfyui ?? { url: 'http://127.0.0.1:8188' }), patternProvider], backups: new Backups(projectDir) });
await jobs.start();
const submitted: string[] = [];
for (const texture of wanted) {
  let job;
  try {
    job = await jobs.submit(texture.pattern
      ? { assetId: texture.id, category: 'texture', provider: 'pattern', prompt: texture.prompt, seed: texture.seed, params: { pattern: texture.pattern } }
      : texture.picture
        ? { assetId: texture.id, category: 'image', provider: 'comfyui', prompt: texture.prompt, seed: texture.seed, params: { size: 1024, raw: true } }
        : { assetId: texture.id, category: 'texture', provider: 'comfyui', prompt: texture.prompt, seed: texture.seed, params: { size: 512 } });
  } catch (error) {
    // An open preview of this project runs its jobs, and refuses others until it ends.
    if ((error as { code?: string }).code !== 'BUSY') throw error;
    console.error((error as Error).message);
    process.exit(2);
  }
  submitted.push(job.id);
  console.log(`Queued ${texture.id} (${job.id})`);
}
let last = '';
const timer = setInterval(() => {
  const states = submitted.map((id) => jobs.list().find((job) => job.id === id)).map((job) => `${job?.request.assetId.replace(/^texture\.(world-)?/, '')}:${job?.state}${job?.state === 'running' ? ` ${Math.round((job.progress ?? 0) * 100)}%` : ''}`).join(' ');
  if (states !== last) console.log(states);
  last = states;
}, 5000);
await jobs.whenIdle();
clearInterval(timer);
let failed = 0;
for (const id of submitted) {
  const job = jobs.list().find((candidate) => candidate.id === id);
  if (job?.state !== 'succeeded') {
    failed++;
    console.error(`${job?.request.assetId}: ${job?.state} ${job?.error?.message ?? ''}`);
  }
}
console.log(failed ? `${failed} of ${submitted.length} failed` : `Made ${submitted.length} texture(s)`);
jobs.dispose();
process.exit(failed ? 1 : 0);
