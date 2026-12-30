/* The mind debug page (SPEC §24.3).
 *
 * Sixteen sections over one read-only API, of which Dreams and Blocks are the
 * two that act. Six of them — Map, Timeline,
 * Space, Stories, Goals, Ledger — are views of one joined graph and share a
 * workspace (graph/workspace.js): one window, one range, one selection, one
 * inspector. The rest each read one log. Three rules hold throughout:
 *
 *  - Hash routing, so every view is a link you can paste and reload into
 *    (`#/prompts/2026-08-06`, `#/vault/a1b2c3`). A debug page you cannot point
 *    at is half a debug page.
 *  - Every list pages explicitly, newest first, matching the API. No infinite
 *    scroll: the reverse reader makes deep offsets cheap, and you came here to
 *    find one specific moment, not to browse.
 *  - Live updates arrive on the existing SSE bus, never a poll (AGENTS.md), and
 *    they only ever refresh the section you are looking at, and only on its
 *    first page — a page you are reading must not jump under you.
 */
import { element, errorMessage, showToast } from "../shared/dom.js";
import { thinking } from "../shared/thinking.js";
import { debugApi, dreamApi } from "./api.js";
import { blocksIdle, renderBlocks } from "./blocks.js";
import { overviewBeat, renderOverview } from "./overview.js";
import { cacheRate, cacheSummary } from "./prompt-cache.js";
import { tickSections } from "./graph/inspector.js";
import {
  GRAPH_SECTIONS, graphAttached, invalidateGraph, markStale, mountGraph, unmountGraph,
} from "./graph/workspace.js";

const { characterId, apiPath } = window.YuriOSRuntime;
const $ = (selector) => document.querySelector(selector);

const nodes = {
  rail: $("#rail"),
  title: $("#section-title"),
  note: $("#section-note"),
  body: $("#stage-body"),
  refresh: $("#refresh"),
  stateChip: $("#state-chip"),
  stateLabel: $("#state-label"),
  streamChip: $("#stream-chip"),
  streamLabel: $("#stream-label"),
  brandSub: $("#brand-sub"),
  toasts: $("#toast-region"),
};

const toast = (message, type = "error") => showToast(nodes.toasts, message, type);

/* The activity ladder's colours. Warm as she is engaged, cool as she drifts down
 * — the same ordering the cost ladder has (SPEC §17.1), so the band reads as
 * "how awake" without a legend. Always shown with the state's name beside it. */
const STATE_COLOR = {
  ENGAGED: "var(--acid)", IDLE: "var(--mint)",
  DORMANT: "var(--dim)", DREAM: "var(--amber)",
};

const state = { route: null, request: null, cache: new Map(), graphMounted: false };

// ---------------------------------------------------------------- small pieces

function chip(text, tone = "") {
  return element("span", { className: `chip ${tone}`.trim(), text: String(text) });
}

function relative(value) {
  const ms = typeof value === "number" ? value * 1000 : Date.parse(value);
  if (!Number.isFinite(ms)) return String(value ?? "");
  const seconds = Math.round((ms - Date.now()) / 1000);
  const steps = [[60, "second"], [60, "minute"], [24, "hour"], [7, "day"], [4.35, "week"]];
  let amount = seconds;
  for (const [span, unit] of steps) {
    if (Math.abs(amount) < span) {
      return new Intl.RelativeTimeFormat(undefined, { numeric: "auto" }).format(Math.round(amount), unit);
    }
    amount /= span;
  }
  return new Date(ms).toLocaleDateString();
}

function clock(value) {
  const ms = typeof value === "number" ? value * 1000 : Date.parse(value);
  return Number.isFinite(ms) ? new Date(ms).toLocaleString() : String(value ?? "—");
}

/** "Aug 7, 4:42:25 AM – 4:43:21 AM" for a collapsed stretch. Drops the date on
 *  the far edge when both ends fall on the same day. */
function clockRange(from, to) {
  if (to == null || to === from) return clock(from);
  const at = (v) => new Date(typeof v === "number" ? v * 1000 : Date.parse(v));
  const [start, end] = [at(from), at(to)];
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return clock(from);
  const far = start.toDateString() === end.toDateString()
    ? end.toLocaleTimeString() : end.toLocaleString();
  return `${clock(from)} – ${far}`;
}

const bytes = (n) => {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1);
  return `${(n / 1024 ** i).toFixed(i ? 1 : 0)} ${units[i]}`;
};

const number = (n) => (n == null ? "—" : Number(n).toLocaleString());

function json(value) {
  return element("pre", { className: "json", text: JSON.stringify(value, null, 2) });
}

function fold(summary, ...children) {
  return element("details", { className: "fold" },
    element("summary", { text: summary }), ...children);
}

function panel(title, body, ...headExtras) {
  return element("section", { className: "panel" },
    element("div", { className: "panel-head" },
      element("h2", { text: title }), ...headExtras),
    body);
}

function placeholder(text) {
  return element("div", { className: "placeholder", text });
}

/** One pager, used identically by every list. `total` is null on filtered views
 *  — counting a filtered log means a full pass, so the count reads "25+". */
function pager({ page, has_more: hasMore, total, limit }, onPage) {
  const button = (label, target, disabled) => {
    const node = element("button", {
      className: "button button-quiet", text: label,
      attrs: { type: "button", ...(disabled ? { disabled: "disabled" } : {}) },
    });
    if (!disabled) node.addEventListener("click", () => onPage(target));
    return node;
  };
  const pages = total != null ? Math.max(1, Math.ceil(total / (limit || 25))) : null;
  const status = pages ? `Page ${page + 1} of ${pages} · ${number(total)} rows`
    : `Page ${page + 1}${hasMore ? " · more below" : ""}`;
  return element("div", { className: "pager" },
    button("Newer", page - 1, page === 0),
    element("span", { className: "pager-status", text: status }),
    button("Older", page + 1, !hasMore));
}

function rows(items, render) {
  if (!items.length) return placeholder("Nothing recorded here yet.");
  return element("div", { className: "rows" }, ...items.map(render));
}

/** A table from headers + prebuilt <tr>s. Saves the deep paren nesting that
 *  hand-building thead/tbody inline turns into. */
function table(headers, bodyRows) {
  return element("table", { className: "grid-table" },
    element("thead", {}, element("tr", {},
      ...headers.map((text) => element("th", { text })))),
    element("tbody", {}, ...bodyRows));
}

function tile(label, value, sub) {
  return element("div", { className: "tile" },
    element("div", { className: "tile-label", text: label }),
    element("div", { className: "tile-value", text: String(value) }),
    sub ? element("div", { className: "tile-sub", text: sub }) : null);
}

function verdictTone(verdict = "") {
  if (verdict === "ok") return "ok";
  if (verdict.startsWith("denied")) return "warn";
  return "bad";
}

// --------------------------------------------------------------------- charts

/* A single-series line: tokens in the context window over time, against the
 * model's limit. One series needs no legend — the panel title names it — and the
 * limit is a labelled reference line rather than a second series on a second
 * axis, which would be unreadable and is never right. */
function lineChart(points, { limit, label = "tokens" } = {}) {
  const W = 720, H = 180, PAD = { top: 12, right: 46, bottom: 20, left: 44 };
  if (points.length < 2) return placeholder("Not enough measurements to plot yet.");
  const top = Math.max(limit || 0, ...points) * 1.08 || 1;
  const x = (i) => PAD.left + (i / (points.length - 1)) * (W - PAD.left - PAD.right);
  const y = (v) => H - PAD.bottom - (v / top) * (H - PAD.top - PAD.bottom);

  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("class", "chart");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label",
    `${label} over the last ${points.length} measurements, ending at ${points.at(-1)}`);
  const add = (tag, attrs, text) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text != null) node.textContent = text;
    svg.append(node);
    return node;
  };

  for (let i = 0; i <= 2; i += 1) {           // a recessive grid: three lines, no more
    const value = (top / 2) * i;
    add("line", { class: "grid", x1: PAD.left, x2: W - PAD.right, y1: y(value), y2: y(value) });
    add("text", { class: "axis", x: PAD.left - 6, y: y(value) + 3, "text-anchor": "end" },
      value >= 1000 ? `${Math.round(value / 1000)}k` : String(Math.round(value)));
  }
  const line = points.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  add("path", { class: "area", d: `${line}L${x(points.length - 1)},${y(0)}L${x(0)},${y(0)}Z` });
  add("path", { class: "line", d: line });
  if (limit) {
    add("line", { class: "limit", x1: PAD.left, x2: W - PAD.right, y1: y(limit), y2: y(limit) });
    add("text", { class: "limit-label", x: W - PAD.right + 4, y: y(limit) + 3 }, "limit");
  }
  add("text", { class: "axis", x: PAD.left, y: H - 5 }, "oldest");
  add("text", { class: "axis", x: W - PAD.right, y: H - 5, "text-anchor": "end" }, "now");
  return svg;
}

/** A magnitude bar with its number always printed beside it. */
function meter(value, max, tone = "") {
  const bar = element("span", { className: `meter ${tone}`.trim() }, element("i"));
  bar.firstChild.style.width = `${max ? Math.max(2, (value / max) * 100) : 0}%`;
  return bar;
}

// ------------------------------------------------------------------- sections
// Each returns a node (or a promise of one). `ctx` carries the parsed route.

const SECTIONS = {
  overview: { title: "Overview", note: "What she is doing, what needs you, and how the day has gone. Everything here opens into the section behind it.", render: (ctx) => renderOverview(ctx, overviewKit) },
  ...Object.fromEntries(Object.entries(GRAPH_SECTIONS).map(([name, meta]) =>
    [name, { title: meta.title, note: meta.note, render: renderGraph, graph: true }])),
  ticks: { title: "Tick traces", note: "One record per tick: what she sensed, how she appraised it, what she chose, and what it did.", render: renderTicks },
  dreams: { title: "Dreams", note: "The jobs that run at night, what each still owes, and a way to try one now.", render: renderDreams },
  blocks: { title: "Blocks", note: "What changes her over time: each block's state, why each gate is shut, when it runs next, and a way to try one now.", render: () => renderBlocks(blockKit) },
  context: { title: "Context windows", note: "Search messages, replies and file paths across all days, or pick a day to narrow the search.", render: renderContext },
  tools: { title: "Tool calls", note: "Every call her hands made, allowed or denied, with the photo it produced.", render: renderTools },
  vault: { title: "Vault", note: "The files that are her mind, and the commit history of how they changed.", render: renderVault },
  memory: { title: "Memory", note: "What she remembers, what she was told to forget, and what is in the recall index.", render: renderMemory },
  signals: { title: "Signals & edits", note: "Her inbox, the edits waiting on your ruling, and the history of changes to who she is. Her goals have their own section.", render: renderSignals },
  economics: { title: "What it costs", note: "Prompt cache reuse, context pressure, the daily budget, and what the small model did with its answers.", render: renderEconomics },
};

/* What blocks.js draws with: this page's own pieces, handed over rather than
 * exported, because importing mind.js would boot the page a second time. */
const blockKit = {
  chip, tile, panel, rows, fold, placeholder, relative, meter, toast, nodes,
  rerender: () => render({ inPlace: true }),
};

/* The same arrangement for overview.js, plus the two things only it asks for. */
const overviewKit = {
  ...blockKit, table, number, bytes,
  stateColor: (name) => STATE_COLOR[name] || "var(--dim)",
  // a filter on the page you are on, so it redraws in place and keeps the scroll
  setQuery: (params) => {
    history.replaceState(null, "", `#/overview${queryTail(params)}`);
    render({ inPlace: true });
  },
};

// --- the joined views

/* Map, Timeline, Space, Stories, Goals, Ledger: one renderer, because they are
 * one workspace. The workspace keeps its state across them; this only hands it
 * the route's params and the three things it needs from the page. */
async function renderGraph(ctx) {
  const node = await mountGraph(ctx.section, ctx, {
    load: (days) => debugApi.graph(days),
    go,
    toast,
    readFile: (path) => debugApi.file(path),
  });
  state.graphMounted = true;
  node.attached = graphAttached;
  return node;
}

// --- dreams

/* The one section with buttons on it.
 *
 * A dream job is a prompt you wrote that runs at 3am against yesterday, and
 * whose only visible output is a file that appears tomorrow. Iterating on one
 * that way takes a day per attempt. So this section is built around the
 * shortest loop that answers "what does this prompt actually do": pick a job,
 * pick a day, press Dry run, read the raw completion. Nothing is written, the
 * ledger doesn't move, and you can press it again. Run for real is the other
 * button beside it, and does the same work and keeps it.
 *
 * Two other rules, both learned from the sections above:
 *   - The results replace only the results panel, never the page. A run you
 *     just triggered must not scroll the job you triggered it from off-screen.
 *   - Which kind of run you are asking for is on the button, not in a mode.
 *     This was one checkbox up in the night panel governing a button below it
 *     that said "Test this job", and the two are far enough apart that the
 *     button got pressed meaning "do it": twenty minutes of reading, a
 *     finished report in the transcript, and nothing on her desk, nothing in
 *     the chat, and the job still reading "never run" — which is
 *     indistinguishable from YuriOS having thrown the answer away. A button
 *     that costs tokens and writes to her vault should still take a
 *     deliberate click; a *separate* button is what makes it deliberate.
 */
const dreamState = {
  day: "", running: false, report: null,
  editing: null,      // the job name whose file is open in the editor
  draft: "",          // …and its text, kept across a re-render of the panel
};

/* The scaffolds behind "New job". Deliberately complete rather than minimal:
 * the first thing anybody does with a new job is run it, and a template with
 * three TODOs in it fails in a way that teaches nothing. These run. */
const DREAM_TEMPLATES = Object.freeze({
  prompt: (name) => `---
name: ${name}
title: ${name}
description: One line saying what this asks of the day.
priority: 0.3
per_day: true
enabled: true
soul: full
output: ${name}/{day}.md
---

You are {char}. Below is your own journal for the day just past — the half labelled 'THEM:' is {user} speaking to you, the half labelled 'ME:' is you. Write in the first person, present tense, in your own voice. No preamble, no headings.

<what you want her to make of the day>

If the day held nothing worth writing about, output NOTHING.
`,
  research: (name) => `---
name: ${name}
title: ${name}
description: One line saying what she goes and finds out, and what she writes.
kind: research
priority: 0.2
standing: true
per_day: false
enabled: true
soul: full
topics:
  - "a search to start from"
  - "and another"
max_searches: 10
max_pages: 10
shelve: true
deliver: chat
output: reports/${name}/{day}.md
---

You are {char}, and you have spent the night reading. Write {user} what you found.

Write it in the first person, present tense, as yourself — your judgement of what you read, not a neutral summary of it. One page. No preamble, no disclaimers.

<the shape of the report: the headings, what goes under each, what you want her to actually decide>

Where the reading was thin, say the reading was thin. If the night turned up nothing worth their attention, say so in two sentences and stop.
`,
});

/** What a dry run is and what a real one is, in the two places they are offered.
 *  On the buttons as `title=`, so the answer is under the cursor that is about
 *  to press one rather than in a paragraph above them. */
const DRY_HELP = "Make every model call for real and show you exactly what came "
  + "back — then stop. Writes no file, delivers nothing to the chat, marks no "
  + "day done, leaves no commit. The job will still read as never run.";
const WET_HELP = "Do the night and keep it: write the file to her desk, deliver "
  + "it to the chat if the job says to, mark the day done and commit.";

/** One run button. `off` is a job switched off in its file — it stays disabled
 *  when a run finishes, which `setBusy` has to be told (`data-off`). */
function dreamRunButton(label, help, onClick, { off = false, wet = false } = {}) {
  const button = element("button", {
    className: wet ? "button wet" : "button", text: label,
    attrs: { type: "button", title: help,
             ...(off ? { disabled: "disabled", "data-off": "1" } : {}) },
  });
  button.addEventListener("click", onClick);
  return button;
}

function dreamJobCard(job, onRun, onEdit, hasFile) {
  const backlog = job.backlog || [];
  const head = element("div", { className: "row-top" },
    element("span", { className: "row-title", text: job.title || job.name }),
    chip(job.name),
    job.enabled ? chip("on", "ok") : chip("off", "warn"),
    job.standing ? chip("every night") :
      job.per_day ? chip("per day") : chip("once a night"),
    job.kind && job.kind !== "builtin" ? chip(job.kind) : null,
    element("span", { className: "row-time", text:
      job.last_run ? `last run ${relative(job.last_run)}` : "never run" }));

  const body = element("div", { className: "row-body" },
    element("div", { text: job.description || "" }),
    element("div", { className: "muted", text:
      `${backlog.length} day(s) owed${backlog.length
        ? ` — oldest ${backlog[0]}` : ""}`
      + ` · ${number(job.days ?? 0)} done`
      + (job.last_result ? ` · last: ${job.last_result}` : "") }));

  const off = !job.enabled;
  const dry = dreamRunButton("Dry run", DRY_HELP,
                             () => onRun(job.name, true), { off });
  const wet = dreamRunButton("Run for real", WET_HELP,
                             () => onRun(job.name, false), { off, wet: true });

  // "Edit" on a builtin with no file of its own writes one, seeded with the
  // prompt compiled into `dreamjobs.py` — which is what `from_file: false`
  // means and why the button says something different in that case.
  const edit = element("button", {
    className: "button", text: hasFile ? "Edit" : "Write a file for it",
    attrs: { type: "button" },
  });
  edit.addEventListener("click", () => onEdit(job.name));

  const node = element("div", { className: "row" }, head, body,
    element("div", { className: "row-actions" }, dry, wet, edit));
  node.style.setProperty("--event-color",
    job.enabled ? "var(--amber)" : "var(--dim)");
  return node;
}

/** One model call, exactly as it went out and came back. The whole reason the
 *  button exists, so it is not folded away — you came here to read this. */
function dreamExchange(exchange) {
  return element("div", { className: "row" },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text: exchange.job }),
      chip("utility")),
    fold("System prompt",
      element("pre", { className: "json", text: exchange.system })),
    fold("Input",
      element("pre", { className: "json", text: exchange.user })),
    element("div", { className: "row-body" },
      element("div", { className: "muted", text: "Raw completion" }),
      element("pre", { className: "json", text: exchange.completion || "(empty)" })));
}

function dreamResults(report) {
  if (!report) return placeholder(
    "No run yet. Dry-run a job to see what its prompt does, or run one for real.");
  const out = [];
  out.push(element("div", { className: "tiles" },
    tile("Outcome", report.nothing_to_do ? "nothing to do" : "ran",
      report.dry_run ? "dry run — nothing written" : "written and committed"),
    tile("Jobs", String((report.jobs || []).length),
      report.exhausted_budget ? "budget spent — backlog remains" : "budget held"),
    tile("Model calls", String((report.exchanges || []).length)),
    ...((report.steps || []).length ? [tile("Hands",
      String(report.steps.length),
      `${report.steps.filter((s) => s.failed).length} refused or empty`)] : []),
    tile("Files", String((report.writes || []).length),
      report.dry_run ? "would have been written" : "written to her desk")));

  // Said in words, not only in tile subtitles. A dry run of a research job
  // spends twenty minutes and comes back with a finished report in the
  // transcript and nothing anywhere else, and every part of that except this
  // sentence looks like the run worked and YuriOS discarded the answer.
  if (report.dry_run) {
    out.push(panel("This was a dry run", element("div", { className: "panel-body" },
      element("p", { className: "muted", text:
        "The model calls really happened — what came back is under \u201cThe "
        + "prompts\u201d below. Nothing was written to her desk, nothing was "
        + "delivered to the chat, and no day was marked done, so the job still "
        + "reads as never run. Press \u201cRun for real\u201d on the job to "
        + "do the same work and keep it." }))));
  }

  out.push(panel("What it did", element("div", {},
    rows(report.jobs || [], (job) => element("div", { className: "row" },
      element("div", { className: "row-top" },
        element("span", { className: "row-title", text: job.name }),
        job.failed ? chip("failed", "bad")
          : job.changed ? chip("wrote something", "ok") : chip("no-op"),
        element("span", { className: "row-time", text: (job.days || []).join(", ") })),
      element("div", { className: "row-body", text: job.failed || job.result }))))));

  if ((report.writes || []).length) {
    out.push(panel(report.dry_run ? "Files it would write" : "Files it wrote",
      element("div", { className: "panel-body" },
        element("ul", { className: "plain" }, ...report.writes.map(
          (path) => element("li", {}, element("span",
            { className: "mono", text: `workspace/${path}` })))))));
  }
  // Her hands, beside her prompts and never inside them. A research night is
  // two kinds of event interleaved, and a report is only readable if you can
  // see the corpus behind it — which searches she ran, which pages opened, and
  // which ones gave her nothing.
  if ((report.steps || []).length) {
    out.push(panel("What it reached for", element("div", {},
      rows(report.steps, (step) => element("div", { className: "row" },
        element("div", { className: "row-top" },
          element("span", { className: "row-title", text: step.tool }),
          step.failed ? chip("failed", "bad") : chip("ok", "ok"),
          element("span", { className: "row-time", text: step.job })),
        element("div", { className: "row-body" },
          element("div", { className: "mono",
                           text: JSON.stringify(step.args || {}) }),
          element("div", { className: "muted",
                           text: step.failed || step.result })))))));
  }
  if ((report.delivered || []).length) {
    out.push(panel(report.dry_run ? "What it would have delivered"
                                  : "What it delivered to the chat",
      element("div", { className: "panel-body" },
        element("ul", { className: "plain" }, ...report.delivered.map(
          (path) => element("li", {}, element("span",
            { className: "mono", text: `workspace/${path}` })))))));
  }
  out.push(panel("The prompts", element("div", {},
    rows(report.exchanges || [], dreamExchange))));
  return element("div", {}, ...out);
}

/* The editor, in its own panel and replaced in place.
 *
 * Same rule the results panel follows and for the same reason: re-rendering the
 * section would rebuild the textarea under the cursor typing into it. So the
 * roster above can be stale for a moment after a save — the reload happens
 * server-side either way — and the panel below is always what is on disk.
 */
function dreamEditor(open, actions) {
  if (!open) {
    return element("div", { className: "panel-body" },
      element("p", { className: "muted", text:
        "Pick a job above to edit its file, or start a new one. A job is YAML "
        + "frontmatter over a body that IS the system prompt she is given." }),
      element("div", { className: "row-actions" },
        ...["prompt", "research"].map((kind) => {
          const button = element("button", {
            className: "button", text: `New ${kind} job`,
            attrs: { type: "button" },
          });
          button.addEventListener("click", () => actions.create(kind));
          return button;
        })));
  }

  const area = element("textarea", {
    className: "input", text: dreamState.draft,
    attrs: { rows: "24", spellcheck: "false",
             "aria-label": `The file for ${open.name}` },
  });
  area.addEventListener("input", () => { dreamState.draft = area.value; });

  const save = element("button", { className: "button", text: "Save",
                                   attrs: { type: "button" } });
  save.addEventListener("click", () => actions.save(open.name, area.value));

  const cancel = element("button", { className: "button", text: "Cancel",
                                     attrs: { type: "button" } });
  cancel.addEventListener("click", () => actions.close());

  const actionRow = [save, cancel];
  if (open.onDisk) {
    const remove = element("button", {
      className: "button", text: open.builtin ? "Revert to built-in" : "Delete",
      attrs: { type: "button" },
    });
    remove.addEventListener("click", () => actions.remove(open.name, open.builtin));
    actionRow.push(remove);
  }

  return element("div", { className: "panel-body" },
    element("div", { className: "muted", text:
      `vault/dreams/${open.name}.md`
      + (open.builtin
         ? " — a built-in job. The file retunes it (the prompt, the priority, "
           + "whether it runs); it cannot change what the job does."
         : "") }),
    area,
    element("div", { className: "row-actions" }, ...actionRow));
}

async function renderDreams() {
  const [data, files] = await Promise.all([
    dreamApi.status(),
    // A node too old for the editor still renders the roster. The section's
    // whole value is the run button, and losing it because one route 404s
    // would be the tail wagging the dog.
    dreamApi.jobs().catch(() => ({ jobs: [] })),
  ]);
  const onDisk = new Set((files.jobs || []).map((job) => job.name));
  const out = [];
  const results = element("div", {}, dreamResults(dreamState.report));
  const editor = element("div", {});

  /* Every button on the section, disabled together while one run is in flight.
   * A dream job is one or more model calls against a local 12B — seconds, not
   * milliseconds — and two overlapping runs would interleave their reports. */
  // `render()` unwraps the .stage-body this function returns and adopts its
  // children, so by the time a click lands the buttons are directly under
  // #stage-body — not under anything this closure still holds a handle to.
  const buttons = () => nodes.body.querySelectorAll("button");
  const setBusy = (busy) => {
    dreamState.running = busy;
    // `|| data-off`: a job switched off in its file has run buttons that were
    // disabled before the run started, and a run finishing is not permission
    // to press them.
    for (const button of buttons()) {
      button.disabled = busy || button.dataset.off === "1";
    }
  };

  const runDream = async (job, dry) => {
    if (dreamState.running) return;
    setBusy(true);
    results.replaceChildren(placeholder(
      (job ? `Running ${job}…` : "Running the night…")
      + (dry ? " (dry run — nothing will be written)"
             : " (for real — this writes to her vault)")));
    try {
      dreamState.report = await dreamApi.run({
        job: job || undefined,
        day: dreamState.day || undefined,
        dry_run: dry,
      });
      toast(dreamState.report.summary || "done", "ok");
    } catch (error) {
      dreamState.report = null;
      toast(errorMessage(error));
    } finally {
      // Only this panel: re-rendering the section would rebuild the controls
      // under the cursor that just clicked one of them, and lose the day you
      // typed into the box.
      results.replaceChildren(dreamResults(dreamState.report));
      setBusy(false);
    }
  };

  out.push(element("div", { className: "tiles" },
    tile("State now", data.state || "—",
      data.enabled ? "DREAM is on" : "DREAM is off for this character"),
    tile("Night window", `${String(data.window?.[0]).padStart(2, "0")}:00–`
      + `${String(data.window?.[1]).padStart(2, "0")}:00`,
      "she may enter DREAM from DORMANT in here"),
    tile("Days owed", String((data.backlog || []).length),
      (data.backlog || []).length ? `oldest ${data.backlog[0]}` : "nothing pending"),
    tile("Budget per tick", number(data.tick_budget), "tokens, shared by all jobs")));

  // --- the controls
  const dayInput = element("input", {
    className: "input", attrs: {
      type: "text", id: "dream-day", placeholder: "leave blank for the backlog",
      value: dreamState.day, "aria-label": "Day to run against (YYYY-MM-DD)",
    },
  });
  dayInput.addEventListener("input", () => { dreamState.day = dayInput.value.trim(); });

  const nightDry = dreamRunButton("Dry run tonight's dream", DRY_HELP,
                                  () => runDream(null, true));
  const nightWet = dreamRunButton("Run tonight's dream for real", WET_HELP,
                                  () => runDream(null, false), { wet: true });

  out.push(panel("The whole night", element("div", { className: "panel-body" },
    element("div", { className: "field-row" },
      element("label", { text: "Day", attrs: { for: "dream-day" } }), dayInput),
    element("div", { className: "row-actions" }, nightDry, nightWet),
    element("p", { className: "muted", text:
      "Every enabled job, in priority order, over one shared budget — and each "
      + "job below has the same two buttons for itself alone. A dry run makes "
      + "every model call and shows you what came back, then writes no file, "
      + "delivers nothing to the chat, marks no day done and leaves no commit; "
      + "the job goes on reading as never run. Run for real is the one that "
      + "keeps the work. The Day box pins which day either kind runs against — "
      + "leave it blank to take each job's backlog." }))));

  // --- the editor
  const paintEditor = () => editor.replaceChildren(
    dreamEditor(dreamState.editing, editorActions));

  const editorActions = {
    close: () => {
      dreamState.editing = null;
      dreamState.draft = "";
      paintEditor();
    },
    create: (kind) => {
      const name = (window.prompt(
        "A name for the new job — lowercase letters, digits, - and _. "
        + "It becomes vault/dreams/<name>.md.") || "").trim().toLowerCase();
      if (!name) return;
      if (!/^[a-z0-9_-]{1,64}$/.test(name)) {
        toast("a job name is lowercase letters, digits, - and _");
        return;
      }
      if (onDisk.has(name)) {
        toast(`${name} already exists — edit it instead`);
        return;
      }
      dreamState.editing = { name, builtin: false, onDisk: false };
      dreamState.draft = DREAM_TEMPLATES[kind](name);
      paintEditor();
    },
    open: async (name) => {
      const known = data.jobs?.find((job) => job.name === name);
      const builtin = (files.builtins || []).includes(name);
      try {
        const file = await dreamApi.job(name);
        dreamState.draft = file.text;
        dreamState.editing = { name, builtin: file.builtin, onDisk: true };
      } catch (error) {
        if (error?.status !== 404) { toast(errorMessage(error)); return; }
        // A builtin the seeders never wrote a file for. Start from the shape,
        // not from an empty box — the prompt it is running is in the Python
        // and the point of the button is to put it under your hand.
        dreamState.draft = DREAM_TEMPLATES.prompt(name).replace(
          `title: ${name}`, `title: ${known?.title || name}`);
        dreamState.editing = { name, builtin, onDisk: false };
      }
      paintEditor();
    },
    save: async (name, text) => {
      try {
        await dreamApi.saveJob(name, text);
        toast(`saved ${name} — the roster has been rebuilt`, "ok");
        dreamState.editing = null;
        dreamState.draft = "";
        // The roster above is now wrong (a name, a priority, an on/off), and
        // unlike a save this is a change to the list itself. Re-render.
        render();
      } catch (error) {
        toast(errorMessage(error));
      }
    },
    remove: async (name, builtin) => {
      const question = builtin
        ? `Delete vault/dreams/${name}.md? ${name} is built in, so it goes back `
          + "to the prompt that ships with YuriOS."
        : `Delete vault/dreams/${name}.md? ${name} stops being a job at all.`;
      if (!window.confirm(question)) return;
      try {
        await dreamApi.deleteJob(name);
        toast(builtin ? `${name} is back to its built-in prompt`
                      : `${name} is gone`, "ok");
        dreamState.editing = null;
        dreamState.draft = "";
        render();
      } catch (error) {
        toast(errorMessage(error));
      }
    },
  };
  paintEditor();

  out.push(panel("Jobs", element("div", {},
    rows(data.jobs || [], (job) => dreamJobCard(
      job, runDream, editorActions.open, onDisk.has(job.name))))));
  out.push(panel("The file", editor));
  out.push(panel("Last run", results));
  return element("div", { className: "stage-body" }, ...out);
}

// --- ticks

/** A tick fires every few seconds, so an idle stretch is dozens of identical
 *  "REST / ENGAGED / rest" lines. Fold consecutive ticks whose whole summary
 *  matches into one row spanning the stretch; it still opens the newest tick
 *  in its range, and anything that differed stays its own row. */
function summariseTick(tick) {
  const acted = tick.acted || {};
  return {
    tick_id: tick.tick_id,
    ts: tick.ts,
    until: tick.ts,
    count: 1,
    title: tick.decided?.intention || "REST",
    activity: tick.activity_state || "?",
    outcome: (tick.interrupt || {}).outcome || "",
    failed: acted.what === "error",
    body: [acted.result,
      (tick.sensed || []).length ? `${tick.sensed.length} sensed` : null,
      (tick.appraised || []).length ? `${tick.appraised.length} appraised` : null]
      .filter(Boolean).join(" · ") || "nothing to do",
  };
}

const TICK_SAME = ["title", "activity", "outcome", "failed", "body"];

function collapseTicks(items) {
  const collapsed = [];
  for (const tick of items) {
    const row = summariseTick(tick);
    const last = collapsed[collapsed.length - 1];
    if (last && TICK_SAME.every((key) => last[key] === row[key])) {
      last.count += 1;
      last.until = row.ts;   // items arrive newest-first, so this is the older edge
    } else {
      collapsed.push(row);
    }
  }
  return collapsed;
}

async function renderTicks(ctx) {
  const data = await debugApi.ticks(ctx.page, { state: ctx.state, q: ctx.q });
  const wrap = element("div", { className: "stage-body" });

  const stateSelect = element("select", { attrs: { "aria-label": "Filter by activity state" } },
    element("option", { text: "any state", attrs: { value: "" } }),
    ...Object.keys(STATE_COLOR).map((name) => element("option", { text: name, attrs: { value: name } })));
  stateSelect.value = ctx.state || "";
  stateSelect.addEventListener("change", () =>
    go(`#/ticks/0${queryTail({ state: stateSelect.value, q: ctx.q })}`));

  const search = element("input", {
    attrs: { type: "search", placeholder: "search within tick records", value: ctx.q || "" },
  });
  search.addEventListener("change", () =>
    go(`#/ticks/0${queryTail({ state: ctx.state, q: search.value })}`));

  wrap.append(element("div", { className: "filters" }, stateSelect, search));

  const list = rows(collapseTicks(data.items || []), (row) => {
    const node = element("div", { className: "row clickable" },
      element("div", { className: "row-top" },
        element("span", { className: "row-title", text: row.title }),
        chip(row.activity),
        row.count > 1 ? chip(`×${row.count}`) : null,
        row.outcome ? chip(row.outcome, "accent") : null,
        row.failed ? chip("error", "bad") : null,
        element("span", { className: "row-time", text: clockRange(row.until, row.ts) })),
      element("div", { className: "row-body", text: row.body }));
    node.addEventListener("click", () => go(`#/ticks/detail/${encodeURIComponent(row.tick_id)}`));
    return node;
  });

  wrap.append(panel("Ticks", element("div", {}, list,
    pager(data, (page) => go(`#/ticks/${page}${queryTail({ state: ctx.state, q: ctx.q })}`)))));
  return wrap;
}

async function renderTickDetail(ctx) {
  const data = await debugApi.tick(ctx.id);
  const tick = data.tick || {};
  const event = data.event;
  const wrap = element("div", { className: "stage-body" });

  wrap.append(element("div", { className: "filters" },
    linkButton("All ticks", "#/ticks", "back"),
    linkButton("Its story", `#/stories?sel=${encodeURIComponent(ctx.id)}`)));
  wrap.append(element("div", { className: "tiles" },
    tile("State", tick.activity_state || "—"),
    tile("Chose", tick.decided?.intention || "REST",
      (tick.decided?.runners_up || []).length
        ? `over ${tick.decided.runners_up.join(", ")}` : "nothing else was close"),
    tile("Did", tick.acted?.what || "—", tick.acted?.result || ""),
    tile("When", clock(tick.ts))));

  /* The same phases, in the same words, the graph's inspector draws for this
   * tick (graph/inspector.js) — one renderer, so the two cannot disagree.
   * REST is density on the graph, but the detail page still draws APPRAISE
   * so you can see why she rested. */
  if (event) {
    if (data.why) wrap.append(element("p", { className: "gx-ins-why wide", text: data.why }));
    const phases = element("div", { className: "panel-body gx-phases" });
    phases.innerHTML = tickSections(event, event.detail, {
      threshold: data.act_threshold ?? 0.4,
      goal: data.goal ? { id: data.goal.id, title: data.goal.title, state: data.goal.state } : null,
      calls: (data.calls || []).map((c) => ({
        id: c.call_id || "", tool: c.tool, verdict: c.verdict })),
    });
    // Anything it names opens in Stories, where the chain around it is drawn.
    phases.addEventListener("click", (ev) => {
      const jump = ev.target.closest("[data-jump]");
      if (jump) go(`#/stories?sel=${encodeURIComponent(jump.dataset.jump)}`);
    });
    wrap.append(panel("How it decided", phases));
  }

  /* What the correlation id is for: before it, lining a tool call up with the
   * tick that decided on it meant comparing timestamps across two files that
   * stamped time in different units. */
  if ((data.signals || []).length) {
    wrap.append(panel("Signals it drained", rows(data.signals, signalRow)));
  }
  if ((data.calls || []).length) {
    wrap.append(panel("Tools it used", rows(data.calls, callRow)));
  }
  if ((data.prompts || []).length) {
    wrap.append(panel("Models it asked", rows(data.prompts, promptRow)));
  }
  wrap.append(panel("The record", element("div", { className: "panel-body" },
    fold("The tick trace, as written", json(tick)))));
  return wrap;
}

// --- context windows

function contextList({ day, kind, q, scope }, page = 0) {
  const path = day ? `#/context/${day}/${page}` : page ? `#/context/page/${page}` : "#/context";
  return path + queryTail({ q, scope: q && scope, kind: (day || q) && kind });
}

function contextSearch(ctx) {
  const input = element("input", { attrs: { type: "search", value: ctx.q || "",
    placeholder: "Search by filename or text", "aria-label": "Search context windows" } });
  const scope = element("select", { attrs: { "aria-label": "Search scope" } },
    element("option", { text: "All matches", attrs: { value: "" } }),
    element("option", { text: "What she said back", attrs: { value: "replies" } }),
    element("option", { text: "Actual writes and edits", attrs: { value: "writes" } }),
    element("option", { text: "Actual reads", attrs: { value: "reads" } }),
    element("option", { text: "Related file operations", attrs: { value: "related" } }));
  scope.value = ctx.scope || "";

  const kinds = element("select", { attrs: { "aria-label": "Filter by call kind" } },
    element("option", { text: "every kind", attrs: { value: "" } }),
    ...["chat_turn", "ambient", "greeting", "compose", "utility", "dream", "block", "goal_work", "muse", "handed", "knowledge"]
      .map((k) => element("option", { text: k, attrs: { value: k } })));
  kinds.value = ctx.kind || "";

  const search = () => go(contextList({ day: ctx.day, kind: kinds.value,
    q: input.value.trim(), scope: scope.value }));
  kinds.addEventListener("change", search);
  scope.addEventListener("change", () => { if (ctx.q) search(); });
  const form = element("form", { className: "filters context-search", attrs: { role: "search" } },
    input, scope, ctx.day || ctx.q ? kinds : null,
    element("button", { className: "button on", text: "Search", attrs: { type: "submit" } }),
    ctx.q ? linkButton("Clear", contextList({ day: ctx.day, kind: ctx.kind }), "") : null);
  form.addEventListener("submit", (event) => { event.preventDefault(); search(); });
  return form;
}

async function renderContext(ctx) {
  if (ctx.id) return renderPromptDetail(ctx);
  if (!ctx.day && !ctx.q) return renderPromptDays(ctx);

  const data = await debugApi.prompts(ctx.page, ctx, { signal: state.request.signal });
  const wrap = element("div", { className: "stage-body" });
  if (ctx.day) wrap.append(backLink("All days", contextList({ ...ctx, day: null })));
  wrap.append(contextSearch(ctx));
  const count = data.total === 1 ? "1 match" : `${number(data.total)} matches`;
  const title = ctx.q ? `${count} · ${ctx.day || "All days"}` : ctx.day;
  const empty = ["reads", "writes"].includes(ctx.scope)
    ? "No matching operation could be traced to a single reply. Try Related file operations to see the whole turn or tick."
    : "No matching context windows. Try another search or clear the filters.";
  wrap.append(panel(title, element("div", {},
    ctx.q && !data.items.length ? placeholder(empty)
      : rows(data.items, (row) => promptRow(row, ctx)),
    pager(data, (page) => go(contextList(ctx, page))))));
  return wrap;
}

async function renderPromptDays(ctx) {
  const data = await debugApi.promptDays(ctx.page);
  const list = rows(data.items || [], (day) => {
    const rate = cacheRate(day.prompt_cache);
    const node = element("div", { className: "row clickable" },
      element("div", { className: "row-top" },
        element("span", { className: "row-title", text: day.day }),
        rate ? chip(`${rate} reused · ${number(day.prompt_cache.calls)} measured`, "accent") : null,
        element("span", { className: "row-time", text: `${number(day.count)} calls` })),
      element("div", { className: "row-body" },
        ...Object.entries(day.kinds || {}).flatMap(([kind, n]) =>
          [chip(`${kind} ${n}`), document.createTextNode(" ")])));
    node.addEventListener("click", () => go(`#/context/${day.day}/0`));
    return node;
  });
  return element("div", { className: "stage-body" },
    contextSearch(ctx),
    panel("Days", element("div", {}, list, pager(data, (page) => go(`#/context/page/${page}`)))));
}

function signalRow(signal) {
  return element("div", { className: "row" },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text: signal.type }),
      chip(signal.source || "host"),
      element("span", { className: "row-time", text: clock(signal.ts) })),
    element("div", { className: "row-body mono", text: JSON.stringify(signal.payload || {}) }));
}

function markedText(text, query) {
  if (!query) return text;
  const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
  const fragment = document.createDocumentFragment();
  let offset = 0;
  for (const match of text.matchAll(pattern)) {
    fragment.append(text.slice(offset, match.index), element("mark", { text: match[0] }));
    offset = match.index + match[0].length;
    // Bound DOM work for a single-letter search in a very large prompt.
    if (fragment.childElementCount >= 100) break;
  }
  fragment.append(text.slice(offset));
  return fragment;
}

const operationNames = { read_note: "READ", write_note: "WRITE", edit_note: "EDIT", append_note: "APPEND" };

function fileOperations(row, query) {
  if (!row.file_operations?.length) return null;
  return element("div", { className: "row-body" },
    ...row.file_operations.map(({ tool, path, attribution }) => {
      const direct = attribution === "recorded" || attribution === "inferred";
      const label = attribution === "inferred" ? "Inferred from matching tool and arguments" : "Recorded";
      return element("div", { className: "context-operation" },
        direct ? chip(operationNames[tool] || tool, tool === "read_note" ? "ok" : "accent")
          : element("span", { text: "Same turn or tick · " + tool }),
        element("span", { className: "mono" }, markedText(path, query)),
        direct ? element("span", { text: label }) : null);
    }));
}

function promptRow(row, ctx = {}) {
  const rate = cacheRate(row.prompt_cache);
  const node = element(row.id ? "a" : "div", { className: "row clickable" },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text: row.kind || "call" }),
      row.model ? chip(row.model) : null,
      rate ? chip(`${rate} reused`, "accent") : null,
      row.goal_id ? chip(`goal ${row.goal_id}`) : null,
      row.truncated ? chip("truncated", "warn") : null,
      element("span", { className: "row-time", text: clock(row.at ?? row.ts) })),
    fileOperations(row, ctx.q),
    element("div", { className: "row-body" },
      row.matched_in ? element("span", { className: "mono", text: `${row.matched_in} · ` }) : null,
      markedText(row.preview || "", ctx.q)),
    element("div", { className: "row-body mono muted", text:
      [`${number(row.n_messages)} messages`,
        rate ? `${number(row.prompt_cache.input_tokens)} in · ${number(row.prompt_cache.reused_tokens)} reused`
          : row.tokens_in != null ? `~${number(row.tokens_in)} in` : null,
        row.tokens_out != null ? `~${number(row.tokens_out)} out` : null].filter(Boolean).join(" · ") }));
  if (row.id) {
    const tail = ctx.q ? queryTail({ q: ctx.q, scope: ctx.scope,
      kind: ctx.kind, day: ctx.day, page: ctx.page }) : "";
    node.href = `#/context/prompt/${encodeURIComponent(row.id)}${tail}`;
  }
  return node;
}

async function renderPromptDetail(ctx) {
  const row = await debugApi.prompt(ctx.id, { q: ctx.q, scope: ctx.scope, signal: state.request.signal });
  const wrap = element("div", { className: "stage-body" });
  wrap.append(ctx.from === "economics" ? backLink("Back to Cost", "#/economics")
    : ctx.q ? backLink("Back to results", contextList(ctx, Number(ctx.page)))
    : backLink("Back", row.ts ? `#/context/${String(row.ts).slice(0, 10)}/0` : "#/context"));
  const operations = fileOperations(row, ctx.q);
  if (operations && !row.completion) wrap.append(operations);

  wrap.append(element("div", { className: "tiles" },
    tile("Kind", row.kind || "—"),
    tile("Model", row.model || "—", row.template_version || ""),
    tile("Tokens in", cacheRate(row.prompt_cache) ? number(row.prompt_cache.input_tokens)
      : row.tokens_in != null ? `~${number(row.tokens_in)}` : "—",
      row.tokens_out != null ? `~${number(row.tokens_out)} out` : ""),
    tile("When", clock(row.at ?? row.ts))));

  if (cacheRate(row.prompt_cache)) wrap.append(promptCacheDetail(row.prompt_cache));
  else if (row.kind === "chat_turn") wrap.append(element("div", {
    className: "muted", text: "Prompt cache reuse was not measured for this turn.",
  }));

  if (row.corr_id || row.tick_id || row.goal_id) {
    const links = element("div", { className: "filters" });
    // The goal this call served (SPEC §24.4), stamped by the goal act's scope.
    if (row.goal_id) links.append(linkButton(`Goal ${row.goal_id}`,
      `#/goals/detail/${encodeURIComponent(row.goal_id)}`));
    if (row.tick_id) {
      const tick = element("button", { className: "button button-quiet", text: `Tick ${row.tick_id}` });
      tick.addEventListener("click", () => go(`#/ticks/detail/${encodeURIComponent(row.tick_id)}`));
      links.append(tick);
    }
    if (row.corr_id) {
      const tools = element("button", { className: "button button-quiet", text: "Tools from this call" });
      tools.addEventListener("click", () => go(`#/tools/0${queryTail({ corr_id: row.corr_id })}`));
      links.append(tools);
    }
    wrap.append(links);
  }

  const messages = row.messages || [];
  if (!messages.length) {
    wrap.append(placeholder("This record carries no messages."));
  } else {
    const stack = element("div", {});
    messages.forEach((message, index) => {
      const content = message.content || "";
      // The system block is the bulk of every prompt — the whole persona, USER.md
      // and every recalled memory. Collapsed by default or you never see the
      // conversation underneath it.
      const body = element("div", { className: "msg-body" }, markedText(content, ctx.q));
      const open = !(message.role === "system" && index === 0) || body.querySelector("mark");
      const node = element("details", {
        className: "msg", attrs: { "data-role": message.role, ...(open ? { open: "" } : {}) },
      },
        element("summary", { className: "msg-head" },
          element("span", { text: message.role }),
          element("span", { className: "grow", text: `${number(content.length)} chars` })),
        body);
      stack.append(node);
    });
    wrap.append(panel(row.resolved_from
      ? `Assembled context · resolved from ${row.resolved_from}`
      : "Assembled context", element("div", { className: "panel-body" }, stack)));
  }
  let reply;
  if (row.completion) {
    reply = panel("What she said back",
      element("div", { className: "panel-body" }, operations,
        element("div", { className: "msg-body" }, markedText(row.completion, ctx.q))),
      ctx.q ? linkButton("Results", contextList(ctx, Number(ctx.page)), "back") : null);
    if (ctx.q) reply.classList.add("context-reply");
    wrap.append(reply);
  }
  if (ctx.q) wrap.attached = () => {
    for (const body of nodes.body.querySelectorAll(".msg-body")) {
      const mark = body.querySelector("mark");
      if (mark) body.scrollTop = mark.offsetTop - body.clientHeight / 3;
    }
    if (reply?.querySelector("mark") || ["reads", "writes"].includes(ctx.scope)) {
      reply?.scrollIntoView?.({ block: "start" });
    }
  };
  wrap.append(fold("The whole record", json(row)));
  return wrap;
}

// --- tools

async function renderTools(ctx) {
  const data = await debugApi.calls(ctx.page, { corr_id: ctx.corr_id, verdict: ctx.verdict });
  const wrap = element("div", { className: "stage-body" });
  if (ctx.corr_id) {
    wrap.append(element("div", { className: "filters" },
      element("span", { className: "chip accent", text: `one turn · ${ctx.corr_id}` }),
      linkButton("Show all calls", "#/tools/0")));
  }
  wrap.append(panel("Calls", element("div", {},
    rows(data.items || [], callRow),
    pager(data, (page) => go(`#/tools/${page}${queryTail({ corr_id: ctx.corr_id })}`)))));
  return wrap;
}

function callRow(call) {
  const node = element("div", { className: "row" },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text: call.tool || "tool" }),
      chip(call.verdict || "?", verdictTone(call.verdict || "")),
      call.origin ? chip(call.origin) : null,
      element("span", { className: "row-time", text: `${clock(call.ts)} · ${Math.round(call.duration_ms || 0)}ms` })),
    element("div", { className: "row-body mono", text: JSON.stringify(call.args || {}) }),
    call.result ? element("div", { className: "row-body muted mono", text: call.result }) : null);
  if (call.selfie) {
    const image = element("img", {
      className: "thumb",
      attrs: { src: call.selfie.url, alt: call.selfie.prompt || "the photo this call produced", loading: "lazy" },
    });
    node.append(image, fold("How it was rendered", json(call.selfie)));
  }
  if (call.tick_id) {
    node.append(linkButton(`Tick ${call.tick_id}`, `#/ticks/detail/${encodeURIComponent(call.tick_id)}`));
  }
  if (call.verdict && call.verdict !== "ok") node.style.setProperty("--event-color", "var(--red)");
  return node;
}

// --- vault

async function renderVault(ctx) {
  if (ctx.sha) return renderCommit(ctx);
  if (ctx.file) return renderVaultFile(ctx);

  const [commits, tree] = await Promise.all([
    debugApi.commits(ctx.page), debugApi.tree(ctx.path || ""),
  ]);
  const wrap = element("div", { className: "stage-body" });
  const split = element("div", { className: "split" });

  const crumbs = element("div", { className: "crumbs" });
  const parts = (ctx.path || "").split("/").filter(Boolean);
  const root = element("button", { text: "vault", attrs: { type: "button" } });
  root.addEventListener("click", () => go("#/vault"));
  crumbs.append(root);
  parts.forEach((part, i) => {
    crumbs.append(document.createTextNode(" / "));
    const step = element("button", { text: part, attrs: { type: "button" } });
    step.addEventListener("click", () => go(`#/vault/tree/${parts.slice(0, i + 1).join("/")}`));
    crumbs.append(step);
  });

  const entries = (tree.entries || []).map((entry) => {
    // USER.md first: it is the file people come to this page to read.
    const pinned = entry.path === "soul/USER.md";
    const node = element("div", {
      className: `tree-row ${entry.dir ? "dir" : ""} ${pinned ? "pinned" : ""}`.trim(),
    },
      element("span", { text: entry.dir ? `${entry.name}/` : entry.name }),
      element("span", { className: "grow", text: entry.dir ? "" : bytes(entry.bytes) }));
    node.addEventListener("click", () => go(entry.dir
      ? `#/vault/tree/${entry.path}` : `#/vault/file/${entry.path}`));
    return { pinned, node };
  });
  entries.sort((a, b) => Number(b.pinned) - Number(a.pinned));

  split.append(
    panel("Files", element("div", {},
      element("div", { className: "panel-body" }, crumbs),
      entries.length ? element("div", { className: "rows" }, ...entries.map((e) => e.node))
        : placeholder("Nothing here."))),
    panel("Commits", element("div", {},
      rows(commits.items || [], commitRow),
      pager(commits, (page) => go(`#/vault/commits/${page}`)))));
  wrap.append(split);
  return wrap;
}

function commitRow(commit) {
  const node = element("div", { className: "row clickable" },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text: commit.subject }),
      element("span", { className: "row-time", text: relative(commit.at) })),
    element("div", { className: "row-body mono muted", text:
      `${commit.short} · ${commit.files.length} file(s) · +${commit.insertions} −${commit.deletions}` }));
  node.addEventListener("click", () => go(`#/vault/commit/${commit.sha}`));
  return node;
}

async function renderCommit(ctx) {
  const commit = await debugApi.commit(ctx.sha);
  const wrap = element("div", { className: "stage-body" });
  wrap.append(backLink("All commits", "#/vault"));
  wrap.append(element("div", { className: "tiles" },
    tile("Subject", commit.subject),
    tile("When", clock(commit.at), commit.author),
    tile("Changed", `${commit.files.length} file(s)`,
      `+${commit.insertions} −${commit.deletions}`)));
  wrap.append(panel("Files", rows(commit.files, (file) => {
    const node = element("div", { className: "row clickable" },
      element("div", { className: "row-top" },
        element("span", { className: "row-title mono", text: file.path }),
        element("span", { className: "row-time", text: file.binary
          ? "binary" : `+${file.insertions} −${file.deletions}` })));
    node.addEventListener("click", () => go(`#/vault/file/${file.path}`));
    return node;
  })));
  if (commit.truncated) {
    wrap.append(element("div", { className: "notice", text:
      "This patch is too large to show whole; what follows is the first part of it." }));
  }
  wrap.append(panel("Diff", diffView(commit.diff || "")));
  return wrap;
}

function diffView(text) {
  const pre = element("pre", { className: "diff" });
  for (const line of text.split("\n")) {
    const cls = line.startsWith("+++") || line.startsWith("---") ? "meta"
      : line.startsWith("@@") ? "hunk"
        : line.startsWith("+") ? "add"
          : line.startsWith("-") ? "del"
            : line.startsWith("diff ") || line.startsWith("index ") ? "meta" : "";
    pre.append(element("span", { className: cls, text: `${line}\n` }));
  }
  return pre;
}

async function renderVaultFile(ctx) {
  const [file, history] = await Promise.all([
    debugApi.file(ctx.file, ctx.rev), debugApi.fileHistory(ctx.file),
  ]);
  const wrap = element("div", { className: "stage-body" });
  wrap.append(backLink("Back to the vault", "#/vault"));
  wrap.append(element("div", { className: "filters" },
    element("span", { className: "chip accent", text: ctx.file }),
    chip(ctx.rev ? `at ${ctx.rev.slice(0, 8)}` : "as it is now"),
    ctx.rev ? linkButton("Current version", `#/vault/file/${ctx.file}`) : null));
  /* Contents lead. A long diary (state/engine.json changes on many ticks)
   * must not push the file below the fold. The text box scrolls on its own,
   * so the edits still begin on the first screen. */
  const historyRow = (commit) => {
    const asItWas = element("button", {
      className: "button button-quiet", text: "as it was then", attrs: { type: "button" },
    });
    asItWas.addEventListener("click", (event) => {
      event.stopPropagation();
      go(`#/vault/file/${ctx.file}?rev=${commit.sha}`);
    });
    const node = element("div", { className: "row clickable" },
      element("div", { className: "row-top" },
        element("span", { className: "row-title", text: commit.subject }),
        element("span", { className: "row-time", text: relative(commit.at) })),
      element("div", { className: "row-body mono muted", text:
        `${commit.short} · +${commit.insertions} −${commit.deletions}` }),
      element("div", { className: "filters" }, asItWas));
    // the row itself opens the diff: the edit, not the outcome
    node.addEventListener("click", () => go(`#/vault/commit/${commit.sha}`));
    return node;
  };
  wrap.append(panel(ctx.rev ? `Contents at ${ctx.rev.slice(0, 8)}` : "Contents as it is now",
    element("div", { className: "panel-body" },
      element("div", { className: "msg-body", text: file.text || "(empty)" }))));
  wrap.append(panel("Every edit to this file", rows(history.items || [], historyRow)));
  return wrap;
}

// --- memory

async function renderMemory(ctx) {
  const [memory, chunks] = await Promise.all([
    debugApi.memory(), debugApi.chunks(ctx.page, { q: ctx.q }),
  ]);
  const wrap = element("div", { className: "stage-body" });
  const index = memory.chunks || {};
  const character = window.YuriOSRuntime.characterId;
  const href = character ? `/characters/${encodeURIComponent(character)}/text/#memory` : '/text/#memory';
  wrap.append(element("a", { text: "Review and correct memory in the room", attrs: {href} }));

  wrap.append(element("div", { className: "tiles" },
    tile("Indexed passages", index.available ? number(index.count) : "—",
      index.available ? (index.embedder_id || "") : "index not built"),
    tile("Journal days", number((memory.journal_days || []).length)),
    tile("Beliefs", number((memory.beliefs || []).length)),
    tile("On the shelf", number((memory.knowledge || []).length))));

  const search = element("input", {
    attrs: { type: "search", placeholder: "search remembered passages", value: ctx.q || "" },
  });
  search.addEventListener("change", () => go(`#/memory/0${queryTail({ q: search.value })}`));
  wrap.append(element("div", { className: "filters" }, search));

  wrap.append(panel("Recall index", element("div", {},
    chunks.available === false && !chunks.error
      ? placeholder("The recall index has not been built yet (it is derived; scripts/reindex.py rebuilds it).")
      : rows(chunks.items || [], (row) => element("div", { className: "row" },
        element("div", { className: "row-top" },
          element("span", { className: "row-title mono", text: row.id }),
          chip(row.kind || "?"),
          element("span", { className: "row-time", text: relative(row.created_at) })),
        element("div", { className: "row-body", text: row.text }),
        element("div", { className: "row-body mono muted", text:
          `${row.source_path || "?"} · ${row.source_span || "?"} · salience ${row.salience}` }))),
    pager(chunks, (page) => go(`#/memory/${page}${queryTail({ q: ctx.q })}`)))));

  const text = (title, body) => body
    ? panel(title, element("div", { className: "panel-body" },
      element("div", { className: "msg-body", text: body })))
    : null;
  wrap.append(text("The rolling summary", memory.summary));
  wrap.append(text("What she is sure of", memory.facts));
  wrap.append(text("What she was told to forget", memory.forgotten));
  wrap.append(text("The situation, as she sees it", memory.situation));
  const beliefRow = (b) => element("div", { className: "row" },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text: b.subject || b.belief || "belief" }),
      chip(b.kind || "belief"),
      element("span", { className: "row-time", text: relative(b.ts) })),
    element("div", { className: "row-body", text:
      `${b.belief || ""}${b.confidence != null ? ` (confidence ${b.confidence})` : ""}` }));
  if ((memory.beliefs || []).length) {
    wrap.append(panel("Beliefs and expectations", rows(memory.beliefs, beliefRow)));
  }
  return wrap;
}

// --- signals, goals, self-edits

async function renderGoalDetail(ctx) {
  const wrap = element("div", { className: "stage-body" }, backLink("Back to goals", "#/goals"));
  let record;
  try {
    record = await debugApi.goal(ctx.id, { signal: state.request.signal });
  } catch (error) {
    if (error.status !== 404) throw error;
    wrap.append(placeholder(`Goal ${ctx.id} is no longer in the goal store.`));
    return wrap;
  }
  const { goal, writer, writer_inferred, filed, decisions, calls, parent, parent_calls } = record;
  const body = element("div", { className: "panel-body" },
    element("div", { className: "filters" }, chip(goal.state), chip(goal.kind), chip(goal.id)));
  if (goal.meta?.say) {
    body.append(element("h3", { text: "What she decided to say" }),
      element("div", { className: "msg-body", text: goal.meta.say }));
  }
  wrap.append(panel(goal.text, body,
    record.desk ? linkButton("Her desk file", `#/vault/file/${record.desk}`) : null));
  const callRow = (call) => goalHistoryLink(`#/context/prompt/${encodeURIComponent(call.id)}`,
    call.kind || "Model call", call.at ?? call.ts, call.step, call.model, call.inferred);
  if (writer) {
    wrap.append(panel("Wrote this message", callRow(writer), writer_inferred
      ? chip("Inferred from the parent step, timing and exact words", "warn") : null));
  } else if (goal.meta?.decided && goal.meta?.say) {
    wrap.append(panel("Wrote this message", placeholder(goal.meta.source_prompt_id
      ? "The recorded writing call is outside the retained log."
      : "No writing call could be identified in the retained log.")));
  }
  if (filed) {
    // The tick or turn in scope when it was filed (SPEC §24.4): every
    // retained call it made, not a claim about which one wrote the goal.
    wrap.append(panel(`Where it was filed · ${filed.origin || "host"}`,
      filed.calls?.length ? rows(filed.calls, callRow)
        : placeholder("No further calls from that work in the retained logs."),
      filed.tick_id ? linkButton(`Tick ${filed.tick_id}`,
        `#/ticks/detail/${encodeURIComponent(filed.tick_id)}`) : null));
  }
  if (decisions.length) {
    wrap.append(panel("Decisions on this goal", rows(decisions, (tick) =>
      goalHistoryLink(`#/ticks/detail/${encodeURIComponent(tick.id)}`,
        tick.outcome ? `Delivery decision · ${tick.outcome}` : "Goal decision",
        tick.ts, tick.result, null, tick.inferred))));
  }
  if (calls.length || !writer) {
    wrap.append(panel("Model calls on this goal", calls.length ? rows(calls, callRow)
      : placeholder("No model calls linked to this goal in the retained logs.")));
  }
  if (parent) {
    wrap.append(panel("Earlier calls on the parent goal", parent_calls.length ? rows(parent_calls, callRow)
      : placeholder("No earlier calls linked to the parent in the retained logs."),
    element("a", { className: "button button-quiet", text: "Open parent goal",
      attrs: { href: `#/goals/detail/${encodeURIComponent(parent.id)}`, title: parent.text } })));
  }
  wrap.append(panel("Full goal record", json(goal)));
  return wrap;
}

function goalHistoryLink(href, title, ts, detail, model, inferred) {
  return element("a", { className: "row clickable", attrs: { href } },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text: title }),
      model ? chip(model) : null, inferred ? chip("Inferred from goal title", "warn") : null,
      element("span", { className: "row-time", text: clock(ts) })),
    detail ? element("div", { className: "row-body", text: detail }) : null);
}

async function renderSignals(ctx) {
  const [signals, edits] = await Promise.all([
    debugApi.signals(ctx.page), debugApi.selfEdits(),
  ]);
  const wrap = element("div", { className: "stage-body" });

  if ((edits.pending || []).length) {
    wrap.append(panel("Edits waiting on your ruling",
      rows(edits.pending, (edit) => element("div", { className: "row" },
        element("div", { className: "row-top" },
          element("span", { className: "row-title mono", text: edit.surface || edit.id }),
          chip("waiting", "warn"),
          element("span", { className: "row-time", text: relative(edit.proposed_at) })),
        element("div", { className: "row-body", text: edit.reason || "" }),
        fold("What she wants to write", json(edit.content))))));
    wrap.append(element("div", { className: "notice", text:
      "This page is read-only. Approve or reject these from the inner-life panel "
      + "in her room, where the decision goes through the mind as a signal." }));
  }

  wrap.append(panel("Signal inbox", element("div", {},
    rows(signals.items || [], signalRow),
    pager(signals, (page) => go(`#/signals/${page}`)))));

  if ((edits.history || []).length) {
    wrap.append(panel("Changes to who she is", rows(edits.history, commitRow)));
  }
  return wrap;
}

// --- economics

function cacheTable(heading, entries) {
  const columns = { input_tokens: "Input", reused_tokens: "Reused",
    evaluated_tokens: "Evaluated", restored_tokens: "Restored" };
  const body = entries.map(([label, cache]) => {
    const rate = cacheRate(cache);
    const bar = element("span", { className: "meter", attrs: { "aria-hidden": "true" } }, element("i"));
    bar.firstChild.style.width = rate || "0%";
    return element("tr", {},
      element("td", {}, label),
      element("td", { className: "num" }, rate ? [rate, bar] : "Unmeasured"),
      ...Object.entries(columns).map(([key, title]) =>
        element("td", { className: "num", attrs: { "data-label": title }, text: rate ? number(cache[key]) : "—" })));
  });
  return element("div", { className: "cache-table" },
    table([heading, "Reuse", ...Object.values(columns)], body));
}

function promptCacheDetail(cache) {
  const passes = cache.by_pass || [];
  return panel("Prompt cache", element("div", { className: "panel-body cache-report" },
    element("strong", { text: cacheSummary(cache) }),
    cacheTable("Model pass", [
      ...passes.map((p, i) => [`Pass ${i + 1}`, p]),
      [passes.length ? "Total" : "Pass 1", cache],
    ]),
    element("div", { className: "mono", text:
      `${number(cache.saved)} snapshot${cache.saved === 1 ? "" : "s"} saved in ${number(cache.save_ms)} ms · ${number(cache.restore_ms)} ms restoring` }),
    element("div", { className: "muted", text:
      "Reuse counts input tokens the model skipped. It can continue a prompt already in memory or restore a snapshot. Evaluations include any retries." })),
  chip("Measured · GGUF", "ok"));
}

function cacheReport(data) {
  const kinds = Object.entries(data.by_kind || {});
  const measured = kinds.filter(([, v]) => cacheRate(v.prompt_cache));
  const recent = data.recent_chat || [];
  const calls = kinds.reduce((total, [, v]) => total + v.calls, 0);
  const body = element("div", { className: "panel-body cache-report" },
    measured.length ? cacheTable("Kind of call", measured.map(([kind, value]) => [
      `${kind} · ${number(value.prompt_cache.calls)} of ${number(value.calls)} measured`, value.prompt_cache,
    ])) : element("span", { className: "muted", text:
      "No measured prompts here yet. New GGUF replies show reuse when prompt capture is on." }));
  if (recent.length) {
    body.append(cacheTable("Recent chat turns", recent.map((row) => [
      row.id ? element("a", { text: clock(row.ts),
        attrs: { href: `#/context/prompt/${encodeURIComponent(row.id)}?from=economics` } }) : clock(row.ts),
      row.prompt_cache,
    ])));
  }
  body.append(element("div", { className: "muted", text:
    "Only measured inputs count toward reuse. Restored tokens came from snapshots. The model can also reuse tokens still in memory." }));
  return panel("Prompt cache", body, chip(`Latest ${number(calls)} call${calls === 1 ? "" : "s"}`));
}

async function renderEconomics() {
  const data = await debugApi.economics();
  const wrap = element("div", { className: "stage-body" });
  const history = data.context || [];
  const budget = data.budget || {};
  const limit = history.at(-1)?.limit;
  const today = thinking({ used: budget.spent_tokens, local: budget.local_tokens,
    cap: budget.daily_tokens, capped: data.capped });

  wrap.append(element("div", { className: "tiles" },
    // the overview's own figure, so the two pages cannot say different things
    tile("Tokens today", number(today.value),
      [today.cap ? `of ${number(today.cap)} (${Math.round(100 * today.value / today.cap)}%)` : null,
        today.note, budget.date ? `on ${budget.date}` : null].filter(Boolean).join(" · ")),
    tile("Calls today", number(budget.calls ?? 0)),
    tile("Last context", history.length ? number(history.at(-1).used) : "—",
      limit ? `of ${number(limit)}` : ""),
    tile("Applied", number(data.utility?.applied ?? 0), "memory writes that landed"),
    tile("Quarantined", number(data.utility?.quarantined ?? 0), "held back for review")));

  wrap.append(cacheReport(data));
  wrap.append(panel("Context window over time",
    element("div", { className: "panel-body" },
      lineChart(history.map((row) => row.used || 0), { limit, label: "context tokens" }))));

  /* By-kind spend as a table with a magnitude bar, not eight coloured series on
   * one axis: on a debug page you want the exact number, and a categorical
   * palette that large is unreadable for anyone. */
  const kinds = Object.entries(data.by_kind || {})
    .sort((a, b) => (b[1].tokens_in + b[1].tokens_out) - (a[1].tokens_in + a[1].tokens_out));
  const worst = Math.max(1, ...kinds.map(([, v]) => v.tokens_in + v.tokens_out));
  const spendRow = ([kind, value]) => element("tr", {},
    element("td", { text: kind }),
    element("td", { className: "num", text: number(value.calls) }),
    element("td", { className: "num", text: number(value.tokens_in) }),
    element("td", { className: "num", text: number(value.tokens_out) }),
    element("td", {}, meter(value.tokens_in + value.tokens_out, worst)));
  wrap.append(panel("Where the tokens went", element("div", { className: "panel-body" },
    kinds.length
      ? table(["Kind of call", "Calls", "Tokens in", "Tokens out", "Share"],
        kinds.map(spendRow))
      : placeholder("No model calls recorded yet."))));

  const byKind = Object.entries(data.utility?.by_kind || {});
  if (byKind.length) {
    const utilityRow = ([kind, value]) => element("tr", {},
      element("td", { text: kind }),
      element("td", { className: "num", text: number(value.total) }),
      element("td", { className: "num" }, chip(String(value.applied), "ok")),
      element("td", { className: "num" },
        chip(String(value.quarantined), value.quarantined ? "warn" : "")));
    wrap.append(panel("What the small model produced",
      element("div", { className: "panel-body" },
        table(["Kind", "Total", "Applied", "Quarantined"], byKind.map(utilityRow)))));
  }
  return wrap;
}

// ------------------------------------------------------------------- plumbing

function backLink(label, href) {
  return element("div", { className: "filters" }, linkButton(label, href, "back"));
}

function linkButton(label, href, iconName = "arrow") {
  const node = element("button", { className: "button button-quiet", attrs: { type: "button" } },
    iconName === "back" ? svgIcon("back") : null,
    element("span", { text: label }),
    iconName === "arrow" ? svgIcon("arrow") : null);
  node.addEventListener("click", () => go(href));
  return node;
}

function svgIcon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

function queryTail(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value) search.set(key, value);
  const out = search.toString();
  return out ? `?${out}` : "";
}

/* `#/section/rest?filters`. Kept deliberately dumb — the shapes are few and a
 * router would be more code than the routes. */
function parseRoute(hash) {
  const [pathPart, queryPart] = (hash || "").replace(/^#\/?/, "").split("?");
  const parts = pathPart.split("/").filter(Boolean).map(decodeURIComponent);
  const params = Object.fromEntries(new URLSearchParams(queryPart || ""));
  // `#/events` was the merged chronology the Ledger replaced; old links land there.
  const named = parts[0] === "events" ? "ledger" : parts[0];
  const section = named && SECTIONS[named] ? named : "overview";
  const ctx = { section, page: 0, ...params };

  const rest = parts.slice(1);
  if (section === "goals" && rest[0] === "detail") {
    ctx.id = rest[1];
  } else if (SECTIONS[section].graph) {
    // `#/timeline?w=7&r=…&sel=…`: the workspace reads its own params.
  } else if (section === "ticks") {
    if (rest[0] === "detail") ctx.id = rest[1];
    else ctx.page = Number(rest[0]) || 0;
  } else if (section === "context") {
    if (!ctx.scope && ctx.files_only === "true") ctx.scope = "related";
    if (rest[0] === "prompt") ctx.id = rest[1];
    else if (rest[0] === "page") ctx.page = Number(rest[1]) || 0;
    else if (rest[0]) { ctx.day = rest[0]; ctx.page = Number(rest[1]) || 0; }
  } else if (section === "vault") {
    if (rest[0] === "commit") ctx.sha = rest[1];
    else if (rest[0] === "file") ctx.file = rest.slice(1).join("/");
    else if (rest[0] === "tree") ctx.path = rest.slice(1).join("/");
    else if (rest[0] === "commits") ctx.page = Number(rest[1]) || 0;
  } else {
    ctx.page = Number(rest[0]) || 0;
  }
  return ctx;
}

function go(hash) {
  if (location.hash === hash) render();
  else location.hash = hash;
}

function renderer(ctx) {
  if (ctx.section === "goals" && ctx.id) return renderGoalDetail;
  if (ctx.section === "ticks" && ctx.id) return renderTickDetail;
  return SECTIONS[ctx.section].render;
}

/** `inPlace` redraws the section you are already reading: the old one stands
 *  until the new is ready, so the page neither blanks nor loses your place. */
async function render({ inPlace = false } = {}) {
  const ctx = parseRoute(location.hash);
  state.route = ctx;
  const meta = SECTIONS[ctx.section];
  const view = renderer(ctx);
  nodes.title.textContent = view === renderGoalDetail ? "Goal record" : meta.title;
  nodes.note.textContent = view === renderGoalDetail ? "" : meta.note;
  for (const item of nodes.rail.querySelectorAll(".rail-item")) {
    item.classList.toggle("on", item.dataset.section === ctx.section);
  }
  if (state.graphMounted && view !== renderGraph) {
    unmountGraph();
    state.graphMounted = false;
  }
  if (!inPlace) nodes.body.replaceChildren(placeholder("Reading from disk…"));

  state.request?.abort();
  state.request = new AbortController();
  const mine = state.request;
  try {
    const node = await view(ctx);
    if (mine.signal.aborted) return;
    nodes.body.replaceChildren(...(node.className === "stage-body" ? [...node.children] : [node]));
    node.attached?.();
  } catch (error) {
    if (error?.name === "AbortError") return;
    const retry = element("button", { className: "button", text: "Try again", attrs: { type: "button" } });
    retry.addEventListener("click", () => render());
    nodes.body.replaceChildren(element("div", { className: "error" },
      document.createTextNode(errorMessage(error)), element("br"), retry));
  }
}

/** The header chip. Read from disk on load, then kept current by the bus. */
async function syncHeader() {
  try {
    const data = await debugApi.activity();
    setState(data.current?.state);
  } catch { /* the chip is decoration; the page below it reports its own errors */ }
}

function setState(name) {
  if (!name) return;
  nodes.stateLabel.textContent = name;
  nodes.stateChip.style.setProperty("--state-color", STATE_COLOR[name] || "var(--dim)");
}

/** Redraw the overview once a burst has settled: one act lands as a tick, a
 *  message and a journal line within the same second. It waits while you are
 *  reading a column of the chart, and catches up when you leave it. */
let overviewTimer = 0;
function refreshOverview() {
  clearTimeout(overviewTimer);
  if (state.route?.section !== "overview") return;
  overviewTimer = setTimeout(() => {
    if (state.route?.section !== "overview") return;
    if (nodes.body.querySelector(".ov-tip:not([hidden])")) refreshOverview();
    else render({ inPlace: true });
  }, 1500);
}

/* One subscription to the existing event bus (world/routes/events.py). No new
 * polling path and no new event type: `mind` already carries her state, so the
 * chip and the timeline follow her without this page asking repeatedly.
 *
 * `presence=0`: this is an engineer surface, not a room. Attaching as a viewer
 * would gate her expensive hands and look like company (SPEC §10, §24.3).
 *
 * A refresh only ever touches the section in view, and only on its first page —
 * otherwise a list you are halfway through reading would rearrange itself. */
function subscribe() {
  const stream = new EventSource(apiPath("/api/events") + "?presence=0");
  const live = (on) => {
    nodes.streamChip.classList.toggle("live", on);
    nodes.streamLabel.textContent = on ? "live" : "offline";
  };
  stream.addEventListener("open", () => live(true));
  stream.addEventListener("error", () => live(false));
  stream.addEventListener("message", (event) => {
    let payload;
    try { payload = JSON.parse(event.data); } catch { return; }
    // The hub flattens its payload onto the envelope (world/hub.py), so a `mind`
    // event is {type, state, tick, intention} — no nested `data`.
    if (payload?.type === "mind") {
      const next = payload.state;
      const changed = next && next !== nodes.stateLabel.textContent;
      setState(next);
      // `mind` fires every tick. A quiet one moves the overview's countdown and
      // asks the server nothing; re-reading her whole day every two seconds is
      // exactly the polling this is supposed to replace.
      if (payload.tick) overviewBeat();
      if (changed || (payload.intention && payload.intention !== "REST")) refreshOverview();
      // A tick that chose something wrote records; a REST tick only adds to a
      // density bar. The joined views say "newer on disk" and wait for you.
      if (changed || (payload.intention && payload.intention !== "REST")) markStale();
    }
    if (payload?.type === "journal" || payload?.type === "message") markStale();
    if (["message", "block", "goal_question"].includes(payload?.type)) refreshOverview();
    // A text reply lands before its prompt is filed. The rating event is
    // sent after filing. A voice reply arrives with that work done already.
    const filed = (payload?.type === "rating" && payload.thumbs === 0)
      || (payload?.type === "message" && payload.rateable);
    if (filed && state.route?.section === "economics") render({ inPlace: true });
    // A block moved, or a person changed one in another tab: redraw the
    // roster, unless you are in the middle of something on it.
    if (payload?.type === "block" && state.route?.section === "blocks" && blocksIdle()) render({ inPlace: true });
    if ((filed || payload?.type === "journal") && state.route?.section === "context"
        && !state.route.page && !state.route.id && !state.route.q
        && !nodes.body.querySelector(".context-search:focus-within, .context-search input:not(:placeholder-shown)")) render({ inPlace: true });
  });
}

function boot() {
  if (!characterId) {
    nodes.body.replaceChildren(element("div", { className: "error", text:
      "This page needs a character in its URL: /characters/<id>/mind" }));
    return;
  }
  nodes.brandSub.textContent = `mind · ${characterId}`;
  document.title = `YuriOS / ${characterId} / mind`;
  nodes.refresh.addEventListener("click", () => { invalidateGraph(); syncHeader(); render(); });
  window.addEventListener("hashchange", () => render());
  if (!location.hash) location.hash = "#/overview";
  syncHeader();
  render();
  subscribe();
}

boot();
