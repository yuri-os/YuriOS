// The JavaScript packages a packaged program carries, with their license texts,
// for scripts/notices.py (SPEC §45.6). Run in the frontend build stage, after
// `npm ci`, once per project:
//
//   node scripts/npm_licenses.mjs <project-dir> <label> > out.json
//
// "Carries" means a package the lockfile does not mark dev-only: those are what
// the web bundle is built from and what the engine keeps after `npm prune
// --omit=dev`. Its license text is read from its own folder in node_modules.
import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join } from "node:path";

const [project, label] = process.argv.slice(2);
if (!project || !label) {
  console.error("usage: node npm_licenses.mjs <project-dir> <label>");
  process.exit(2);
}
const lock = JSON.parse(readFileSync(join(project, "package-lock.json"), "utf8"));
const TEXT = /^(licen[cs]e|copying|notice)(\.|-|$)/i;
const out = [];
for (const [where, entry] of Object.entries(lock.packages ?? {})) {
  if (!where.includes("node_modules/") || entry.dev || entry.link) continue;
  const folder = join(project, where);
  const name = where.slice(where.lastIndexOf("node_modules/") + "node_modules/".length);
  const texts = [];
  if (existsSync(folder)) {
    for (const file of readdirSync(folder).sort()) {
      if (TEXT.test(file)) {
        try {
          texts.push({ file, text: readFileSync(join(folder, file), "utf8") });
        } catch {
          // a directory named LICENSES, or unreadable: the summary still names it
        }
      }
    }
  }
  out.push({
    name,
    version: entry.version ?? "",
    license: entry.license ?? "",
    source: `https://www.npmjs.com/package/${name}/v/${entry.version ?? ""}`,
    group: label,
    texts,
  });
}
process.stdout.write(JSON.stringify(out));
