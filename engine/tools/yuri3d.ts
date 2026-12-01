/**
 * The engine's command line. Run `npm run yuri3d -- help` for the commands.
 * Exit codes: 0 when the command succeeded, 1 when it ran and failed, 2 when it was used wrongly.
 */
import { spawn } from 'node:child_process';
import { resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { CharacterError, CharacterStore, ScaffoldError, listTemplates, scaffoldProject, validateProject } from '@yuri3d/authoring';

const repo = resolve(import.meta.dirname, '..');
const templatesDir = resolve(repo, 'templates');
const kitDir = resolve(repo, 'examples/m0-fixture');

const HELP = `Usage: npm run yuri3d -- <command> [options]

  templates                          List the templates a project can start from
  new <template> <dir> [--name <n>]  Make a project in <dir> from a template, with its starter assets
  validate [dir]                     Check every scene, asset file and scenario, and list the problems
  play [dir] [--scene <s>]           Run the preview with the editor and the agent bridge
  scenario [dir] <id>                Play a scenario headless and keep its report and replay
  build [dir] [--scene <s>] [--out <d>]  Package a scene as a game that runs offline
  world [dir] [--scene <s>]          Run the world alone, with no browser, for views to join
  profile [dir] [--scene <s>] [--seconds <n>] [--cpu]
                                     Measure a scene in Chromium and compare it with docs/budgets.md.
                                     Set YURI3D_HEADED=1 to use a visible window and the real GPU
  import [dir]                       Fetch and import the assets in assets/sources.json
  map [dir] --id <id> --lat <lat> --lon <lon> [--radius <m>] [--name <n>] [--scene <s>]
                                     Import a square of the real world from OpenFreeMap and Terrain
                                     Tiles into worlds/<id>/, once. --scene also makes a scene on it
  location [dir] [--list] [--preset <name>] [--id <id> --lat <lat> --lon <lon>] [--tower] [--theme <t>]
                                     One-command real-world city/location generator (New York, Seoul,
                                     Tokyo, Hong Kong or custom coords) with themed profile and optional tower
  optimize [dir] [--scene <s>] [--apply] [--json]
                                     Audit and auto-tune scene lighting, bloom, shadows and world viewDistance
  character <dir> list               The project's characters, their versions and where they are used
  character <dir> new <asset> --name <n> [--id <id>]
                                     A new character on a VRM asset of the project
  character <dir> clone <id> --name <n> [--id <new>] [--version <v>]
                                     A new character that starts as a copy of another, or of one of its versions
  character <dir> version <id> [--note <text>]
                                     Keep the character as it is now as its next numbered version
  character <dir> restore-version <id> --version <v>
                                     Make a saved version the working copy again
  character <dir> model <id> <asset> [--note <text>]
                                     Give the character another VRM asset, and keep that as a new version
  character <dir> delete <id>        Remove a character no scene uses. Its files are kept for undelete
  character <dir> undelete <entry>   Put a deleted character back. list shows the entries

[dir] is the project folder, the current one if left out. --json prints a result for programs.
--dry-run on new, build and import reports what would be written, and writes nothing.
Files the preview's editor and generation replace are kept first in <project>/.yuri3d/backups,
one folder per session, the newest twenty kept. import keeps them there too.`;

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    name: { type: 'string' },
    id: { type: 'string' },
    note: { type: 'string' },
    version: { type: 'string' },
    scene: { type: 'string' },
    out: { type: 'string' },
    port: { type: 'string' },
    seed: { type: 'string' },
    seconds: { type: 'string' },
    cpu: { type: 'boolean', default: false },
    json: { type: 'boolean', default: false },
    'dry-run': { type: 'boolean', default: false },
    help: { type: 'boolean', short: 'h', default: false },
    // For map, location and optimize, passed on as they are.
    lat: { type: 'string' },
    lon: { type: 'string' },
    radius: { type: 'string' },
    spacing: { type: 'string' },
    'cell-size': { type: 'string' },
    avatar: { type: 'string' },
    'no-cache': { type: 'boolean', default: false },
    list: { type: 'boolean', default: false },
    preset: { type: 'string' },
    theme: { type: 'string' },
    storeys: { type: 'string' },
    tower: { type: 'boolean', default: false },
    reimport: { type: 'boolean', default: false },
    'leave-out-missing': { type: 'boolean', default: false },
    apply: { type: 'boolean', default: false },
  },
});
const [command, ...args] = positionals;

const usage = (message?: string): never => {
  if (message) console.error(message);
  console.error(HELP);
  process.exit(2);
};
const print = (value: unknown, text: string) => console.log(values.json ? JSON.stringify(value, null, 2) : text);
/** Runs one of the engine's scripts with this process's terminal, and exits with its code. */
const run = (script: string, scriptArgs: string[]): Promise<never> => new Promise(() => {
  const child = spawn(process.execPath, [resolve(repo, script), ...scriptArgs], { stdio: 'inherit' });
  for (const signal of ['SIGINT', 'SIGTERM'] as const) process.on(signal, () => child.kill(signal));
  child.on('exit', (code, signal) => process.exit(code ?? (signal ? 1 : 0)));
});
const optional = (flag: string, value: string | undefined) => (value === undefined ? [] : [flag, value]);

if (values.help || !command || command === 'help') usage();

switch (command) {
  case 'templates': {
    const templates = await listTemplates(templatesDir);
    print(templates, templates.map((template) => `${template.id.padEnd(18)}${template.description}`).join('\n'));
    break;
  }
  case 'new': {
    const [template, target] = args;
    if (!template || !target) usage('new needs a template and a folder');
    try {
      const made = await scaffoldProject({ template: template!, target: target!, templatesDir, kitDir, dryRun: values['dry-run'], ...(values.name ? { name: values.name } : {}) });
      if (made.dryRun) {
        print(made, `Would make ${made.dir} from ${made.template.id}, with ${made.assets.length} starter assets (${(made.bytes / 1e6).toFixed(1)} MB):\n  ${made.assets.join('\n  ')}\nNothing was written.`);
        break;
      }
      print(made, `Made ${made.dir} from ${made.template.id}, with ${made.assets.length} starter assets.\nCheck it plays: npm run yuri3d -- scenario ${target} ${made.template.scenario}\nOpen it: npm run yuri3d -- play ${target}`);
    } catch (error) {
      if (!(error instanceof ScaffoldError)) throw error;
      if (values.json) console.log(JSON.stringify({ ok: false, code: error.code, message: error.message }));
      else console.error(error.message);
      process.exit(1);
    }
    break;
  }
  case 'validate': {
    const dir = resolve(args[0] ?? '.');
    const report = await validateProject(dir);
    const summary = `${report.scenes.length} scenes, ${report.assets} asset files, ${report.characters.length} characters and ${report.scenarios.length} scenarios checked`;
    print(report, report.ok ? `${dir} is valid: ${summary}.` : `${dir} has ${report.problems.length} problems (${summary}):\n${report.problems.map((problem) => `  ${problem.file}: ${problem.message}`).join('\n')}`);
    process.exit(report.ok ? 0 : 1);
  }
  case 'play':
    await run('apps/preview/serve.ts', ['--project', args[0] ?? '.', ...optional('--scene', values.scene), ...optional('--port', values.port), ...optional('--seed', values.seed)]);
    break;
  case 'scenario': {
    const [dir, id] = args.length >= 2 ? args : ['.', args[0]];
    if (!id) usage('scenario needs a scenario ID');
    await run('tools/run-scenario.ts', [dir!, id!]);
    break;
  }
  case 'build': {
    const dir = args[0] ?? '.';
    const { loadProject } = await import('@yuri3d/runtime/node');
    const scene = values.scene ?? (await loadProject(resolve(dir))).project.entryScene;
    await run('tools/build-game.ts', [dir, scene, ...(values.out ? [values.out] : []), ...(values['dry-run'] ? ['--dry-run'] : [])]);
    break;
  }
  case 'world':
    await run('packages/world-host/src/cli.ts', ['--project', args[0] ?? '.', ...optional('--scene', values.scene), ...optional('--port', values.port), ...optional('--seed', values.seed)]);
    break;
  case 'profile':
    await run('tools/profile.ts', [args[0] ?? '.', ...optional('--scene', values.scene), ...optional('--seconds', values.seconds), ...optional('--port', values.port), ...(values.cpu ? ['--cpu'] : []), ...(values.json ? ['--json'] : [])]);
    break;
  case 'import':
    await run('tools/import-assets.ts', [args[0] ?? '.', ...(values['dry-run'] ? ['--dry-run'] : [])]);
    break;
  case 'map':
    // Everything after the command goes to the importer as it was typed.
    await run('tools/import-map.ts', process.argv.slice(process.argv.indexOf('map') + 1));
    break;
  case 'location':
    await run('tools/make-location.ts', process.argv.slice(process.argv.indexOf('location') + 1));
    break;
  case 'optimize':
    await run('tools/optimize-scene.ts', process.argv.slice(process.argv.indexOf('optimize') + 1));
    break;
  case 'character': {
    const [dir, action, first, second] = args;
    if (!dir || !action) usage('character needs the project folder and what to do');
    const store = new CharacterStore({ projectDir: resolve(dir!) });
    const need = (value: string | undefined, what: string): string => value ?? usage(`character ${action} needs ${what}`);
    const version = () => {
      const number = Number(need(values.version, '--version'));
      return Number.isInteger(number) ? number : usage('--version must be a whole number');
    };
    try {
      switch (action) {
        case 'list': {
          const [characters, deleted] = [await store.list(), await store.deleted()];
          const lines = characters.map((c) => `${c.id}  "${c.name}"  model ${c.asset}  version ${c.version} of ${c.versions.length}${c.parent ? `  from ${c.parent.id} v${c.parent.version}` : ''}${c.usedBy.length ? `  used in ${c.usedBy.join(', ')}` : ''}`);
          for (const gone of deleted) lines.push(`deleted: ${gone.id}  "${gone.name}"  entry ${gone.entry}`);
          print({ characters, deleted }, lines.join('\n') || 'No characters');
          break;
        }
        case 'new': {
          const made = await store.create({ asset: need(first, 'a VRM asset ID'), name: need(values.name, '--name'), ...(values.id ? { id: values.id } : {}) });
          print(made, `Made character ${made.id} on ${made.model.asset}`);
          break;
        }
        case 'clone': {
          const made = await store.clone(need(first, 'the character to copy'), { name: need(values.name, '--name'), ...(values.id ? { id: values.id } : {}), ...(values.version ? { version: version() } : {}) });
          print(made, `Made character ${made.id} from ${made.parent!.id} version ${made.parent!.version}`);
          break;
        }
        case 'version': {
          const saved = await store.saveVersion(need(first, 'a character ID'), values.note);
          print(saved, `Saved version ${saved.version} of ${first}`);
          break;
        }
        case 'restore-version': {
          const restored = await store.restoreVersion(need(first, 'a character ID'), version());
          print(restored, `${restored.id} is at version ${restored.version} again`);
          break;
        }
        case 'model': {
          const current = await store.get(need(first, 'a character ID'));
          await store.save({ ...current, model: { asset: need(second, 'the new VRM asset ID') } });
          const saved = await store.saveVersion(current.id, values.note ?? `Model changed from ${current.model.asset} to ${second}`);
          print(saved, `${current.id} now uses ${second}, saved as version ${saved.version}`);
          break;
        }
        case 'delete': {
          const gone = await store.remove(need(first, 'a character ID'));
          print(gone, `Deleted ${gone.id}. To put it back: character ${dir} undelete ${gone.entry}`);
          break;
        }
        case 'undelete': {
          const back = await store.restore(need(first, 'the entry to put back'));
          print(back, `Put ${back.id} back`);
          break;
        }
        default:
          usage(`character has no action ${action}`);
      }
    } catch (error) {
      if (!(error instanceof CharacterError)) throw error;
      console.error(error.message);
      process.exit(1);
    }
    break;
  }
  default:
    usage(`There is no command ${command}`);
}
