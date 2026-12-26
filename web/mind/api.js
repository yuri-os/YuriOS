/* The debug API (yurios/world/debug.py), one method per view.
 *
 * Every path goes through `apiPath` from shared/runtime.js, which rewrites
 * `/api/x` into `/api/characters/{id}/x` from the page's own URL. Never
 * hand-build that prefix: the shim owns the encoding, and it is also what makes
 * the same code work on a single-character node where there is no prefix.
 *
 * Note the namespace is `/api/debug/*`, not `/api/mind/*` — the latter already
 * belongs to the sanctuary's inner-life panel, and the host would shadow it.
 */
import { ApiError, query, request } from "../shared/http.js";

export { ApiError };

const { apiPath } = window.YuriOSRuntime;

const get = (path, params, { signal } = {}) =>
  request(apiPath(`/api/debug${path}`) + query(params), { signal });

export const debugApi = Object.freeze({
  overview: (opts) => get("/overview", {}, opts),
  // The overview page's digest (world/debug_day.py): 24, 72 or 168 hours of it.
  day: (hours, opts) => get("/day", { hours }, opts),
  activity: (opts) => get("/activity", { limit: 1 }, opts),
  // The joined graph behind the six workspace views (world/debug_graph.py).
  // `days` 0 is everything retained.
  graph: (days, opts) => get("/graph", { days }, opts),

  ticks: (page, { state, q } = {}, opts) => get("/ticks", { page, limit: 25, state, q }, opts),
  tick: (id, opts) => get(`/ticks/${encodeURIComponent(id)}`, {}, opts),
  goal: (id, opts) => get(`/goals/${encodeURIComponent(id)}`, {}, opts),

  signals: (page, { type } = {}, opts) => get("/signals", { page, limit: 50, type }, opts),
  selfEdits: (opts) => get("/self-edits", {}, opts),

  calls: (page, { tool, verdict, corr_id } = {}, opts) =>
    get("/calls", { page, limit: 25, tool, verdict, corr_id }, opts),
  selfies: (page, opts) => get("/selfies", { page, limit: 24 }, opts),

  promptDays: (page, opts) => get("/prompts/days", { page, limit: 20 }, opts),
  prompts: (page, { day, kind, q, scope } = {}, opts) =>
    get("/prompts", { page, limit: 25, day, kind, q, scope }, opts),
  prompt: (id, { q, scope, ...opts } = {}) =>
    get(`/prompts/${encodeURIComponent(id)}`, { q, scope }, opts),

  commits: (page, { path } = {}, opts) => get("/vault/commits", { page, limit: 25, path }, opts),
  commit: (sha, opts) => get(`/vault/commits/${encodeURIComponent(sha)}`, {}, opts),
  tree: (path, opts) => get("/vault/tree", { path }, opts),
  file: (path, rev, opts) => get("/vault/file", { path, rev }, opts),
  fileHistory: (path, opts) => get("/vault/history", { path, limit: 25 }, opts),

  memory: (opts) => get("/memory", {}, opts),
  chunks: (page, { kind, q } = {}, opts) => get("/memory/chunks", { page, limit: 25, kind, q }, opts),
  chunk: (id, opts) => get(`/memory/chunks/${encodeURIComponent(id)}`, {}, opts),

  economics: (opts) => get("/economics", {}, opts),
  utility: (page, { kind } = {}, opts) => get("/utility", { page, limit: 25, kind }, opts),
});

/* The two exceptions to the note above, and to the "read-only" one in mind.js.
 *
 * DREAM's roster is not on disk in any readable form — it is the runner's list
 * of job objects, assembled from code and two ledgers — and running a job is by
 * definition not a read. Both therefore live on `/api/mind/*`, the runtime's
 * own surface, which answers 503 when the loop is off. Everything else on this
 * page works with her stopped; this section is the one that needs her awake,
 * and says so.
 *
 * The job *files* are the exception inside the exception: `vault/dreams/` is on
 * disk and readable, and a file edited with her stopped simply lands the next
 * time a runner is built. They ride here anyway rather than on the vault debug
 * surface, because the thing you do after editing a job is run it, and a roster
 * split across two clients is a roster that disagrees with itself.
 */
const mind = (path, options) => request(apiPath(`/api/mind${path}`), options);

export const dreamApi = Object.freeze({
  status: ({ signal } = {}) => mind("/dream", { signal }),
  run: (body, { signal } = {}) =>
    mind("/dream/run", { method: "POST", body: JSON.stringify(body || {}), signal }),
  jobs: ({ signal } = {}) => mind("/dream/jobs", { signal }),
  job: (name, { signal } = {}) =>
    mind(`/dream/jobs/${encodeURIComponent(name)}`, { signal }),
  saveJob: (name, text, { signal } = {}) =>
    mind(`/dream/jobs/${encodeURIComponent(name)}`,
         { method: "PUT", body: JSON.stringify({ text }), signal }),
  deleteJob: (name, { signal } = {}) =>
    mind(`/dream/jobs/${encodeURIComponent(name)}`, { method: "DELETE", signal }),
});

/* Her running mind, for the two things that are not on disk: when the next
 * heartbeat is and what the night's roster owes. 503 when she is stopped. */
export const mindApi = Object.freeze({
  snapshot: ({ signal } = {}) => mind("", { signal }),
});

/* A third exception: zeroing today's ledger is a write to the running
 * governor, so it rides the runtime's surface too — and, like DREAM, needs her
 * awake (§17.3). */
export const budgetApi = Object.freeze({
  reset: ({ signal } = {}) => mind("/budget/reset", { method: "POST", signal }),
});

/* Blocks (SPEC §41.7). Two doors, on purpose: what reads files — the roster,
 * the files, the preview and the audit — goes to the house
 * (`/api/characters/<id>/blocks…`, which `apiPath` makes of `/api/blocks…`)
 * and answers with her stopped; what needs her mind — a run, a state edit
 * journaled as yours, your answer to a parked stage — goes to her runtime. */
const house = (path, options) => request(apiPath(`/api/blocks${path}`), options);
const enc = encodeURIComponent;

export const blockApi = Object.freeze({
  roster: ({ signal } = {}) => house("", { signal }),
  files: (name, { signal } = {}) => house(`/${enc(name)}`, { signal }),
  saveFiles: (name, files, { signal } = {}) =>
    house(`/${enc(name)}`, { method: "PUT", body: JSON.stringify({ files }), signal }),
  preview: (name, value, probe, { signal } = {}) =>
    house(`/${enc(name)}/preview${query({ value, probe })}`, { signal }),
  audit: (name, { signal } = {}) => house(`/${enc(name)}/audit`, { signal }),
  run: (name, dryRun, { signal } = {}) =>
    mind(`/blocks/${enc(name)}/run`,
         { method: "POST", body: JSON.stringify({ dry_run: dryRun }), signal }),
  // `hold: false` gives a block that is a choice back to her (§41.5)
  setState: (name, values, { hold, signal } = {}) =>
    mind(`/blocks/${enc(name)}/state`,
         { method: "PUT", body: JSON.stringify({ values, hold }), signal }),
  // `ref` is the parked stage's id — the question shown, not whatever waits now
  pending: (name, approve, ref, { signal } = {}) =>
    mind(`/blocks/${enc(name)}/pending`,
         { method: "POST", body: JSON.stringify({ approve, ref }), signal }),
});
