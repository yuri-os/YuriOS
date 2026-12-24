/* The Blocks section of the mind debug page (SPEC §41.7).
 *
 * Built the way Dreams is, and for the same reason: a block is a prompt whose
 * effect is otherwise invisible until it next runs — which for slow-burn is
 * twelve turns, or twelve hours, or tonight. So the section is built around
 * the shortest loop that answers "what does this block actually do": read its
 * state and why each gate is shut, press Dry run, read the raw answer and every
 * guard's verdict. Run for real is a separate button, never a mode (the
 * Dreams lesson, in mind.js).
 *
 * Two more things only this page has:
 *   - Set state — "put her at close and talk to her" — a person's edit inside
 *     the block's schema, journaled as yours and committed at once.
 *   - The preview: her complete first-turn prompt at any stage, every passage
 *     tagged as the same at every stage or not, and a later stage's terms
 *     flagged where they reach an earlier one. The failure it exists to catch
 *     lives in the parts no overlay touches (§41.4), so it shows all of them.
 *
 * Reads go to the house (`/api/characters/<id>/blocks…`), which answers with
 * her stopped; a run, a state edit and your answer to a parked stage go to her
 * runtime (`/api/mind/blocks…`), and say so when she is not running.
 */
import { element, errorMessage } from "../shared/dom.js";
import { blockApi } from "./api.js";

const DRY_HELP = "Make the model call for real and show every guard's verdict "
  + "and what it would change — then stop. No state, no journal line, no commit; "
  + "the block's ledger does not move.";
const WET_HELP = "Run it and keep it: the state, the history, the journal line "
  + "for a stage that moved, its notes and declared writes, and a commit.";

/** The ordinary first messages the audit runs every stage against (mirrors
 *  `stage_preview.PROBES`); the box beside the select takes anything else. */
const PROBES = ["hi", "what are you", "is this your room?", "who made you",
                "what's out the window", "are you ok"];

const view = {
  running: false,
  selected: "",     // the block the lower panels are about
  report: null,     // the last run's answer
  stateFor: "",     // the block whose Set state form is open
  preview: null,    // { name, value, probe, data }
  audit: null,      // { name, data }
  editing: null,    // { name, files, path, draft }
};

const fmtValue = (v) => {
  if (v == null || v === "") return "—";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "none";
  return String(v);
};

/** Her runtime is not there: the house turns a stopped character's
 *  `/mind/…` away with 404 and the reason; a runtime with the mind off
 *  answers a run with 503. Either way the words are "start her". */
const stopped = (error) => error?.status === 404 || error?.status === 503;

/** A card's button opens a panel drawn below the run report — usually off
 *  screen, so without this the click looks like it did nothing. */
const reveal = (body) =>
  body.closest?.(".panel")?.scrollIntoView?.({ behavior: "smooth", block: "start" });

const at = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString() : "—");

/** The roster card's state lines: a stage with its sentence, a meter as a bar,
 *  flags as a list — every variable the block declares, in its order. */
function stateLines(row, kit) {
  const vars = row.spec?.state || [];
  const values = row.state?.values || {};
  return vars.map((v) => {
    const value = values[v.name];
    const label = element("span", { className: "mono", text: v.name });
    if (v.type === "meter") {
      return element("div", { className: "block-var" }, label,
        kit.meter(Number(value) - v.min, v.max - v.min),
        element("span", { text: `${fmtValue(value)} / ${v.max}` }));
    }
    if (v.type === "flags") {
      const set = new Set(value || []);
      return element("div", { className: "block-var" }, label,
        element("span", {}, ...(v.values || []).map((flag) =>
          kit.chip(`${set.has(flag) ? "✓" : "·"} ${flag}`, set.has(flag) ? "ok" : ""))));
    }
    const line = v.type === "stage" ? v.lines?.[value] : "";
    return element("div", { className: "block-var" }, label,
      element("b", { text: fmtValue(value) }),
      line ? element("span", { className: "muted", text: line }) : null);
  });
}

/** "close: days_together 9 ≥ 14 ✗ · trust 62 ≥ 65 ✗" — each gate's parts,
 *  what each read, and whether the whole expression holds. The answer to
 *  "why won't she warm up?" without reading the state file. */
function gateLines(row, kit) {
  const current = row.state?.values?.[row.spec?.gate_var];
  return Object.entries(row.gates || {}).map(([value, gate]) =>
    element("div", { className: "block-gate" },
      element("span", { className: "mono", text: value }),
      value === current ? kit.chip("here", "ok")
        : gate.holds ? kit.chip("open", "ok") : kit.chip("shut", "warn"),
      element("span", {}, ...(gate.parts || []).map((part) =>
        element("span", { className: `gate-part ${part.ok ? "ok" : "no"}`, text:
          `${part.text}${part.value != null && typeof part.value !== "boolean"
            ? ` (${fmtValue(part.value)})` : ""} ${part.ok ? "✓" : "✗"}`,
          attrs: part.error ? { title: part.error } : {} })))));
}

function pendingBox(row, actions) {
  const pending = row.state?.pending;
  if (!pending) return null;
  const yes = element("button", { className: "button wet", text: `Approve ${pending.to}`,
                                  attrs: { type: "button" } });
  yes.addEventListener("click", () => actions.decide(row.name, true, pending.id));
  const no = element("button", { className: "button", text: "Not yet",
                                 attrs: { type: "button" } });
  no.addEventListener("click", () => actions.decide(row.name, false, pending.id));
  return element("div", { className: "notice block-pending" },
    element("div", { text: `She thinks ${row.spec?.title || row.name} has reached `
      + `${pending.to} (from ${pending.from}). It waits for you.` }),
    (pending.evidence || []).length
      ? element("ul", { className: "plain" }, ...pending.evidence.map((quote) =>
        element("li", { text: `“${quote}”` })))
      : null,
    element("div", { className: "row-actions" }, yes, no));
}

function blockCard(row, actions, kit) {
  if (!row.ok) {
    const node = element("div", { className: "row" },
      element("div", { className: "row-top" },
        element("span", { className: "row-title", text: row.name }),
        kit.chip("does not load", "bad")),
      element("div", { className: "row-body error-text", text: row.error || "" }));
    const edit = element("button", { className: "button", text: "Edit files",
                                     attrs: { type: "button" } });
    edit.addEventListener("click", () => actions.edit(row.name));
    node.append(element("div", { className: "row-actions" }, edit));
    node.style.setProperty("--event-color", "var(--red)");
    return node;
  }
  const spec = row.spec || {};
  const last = row.state?.last;
  const head = element("div", { className: "row-top" },
    element("span", { className: "row-title", text: spec.title || row.name }),
    kit.chip(row.name),
    row.enabled ? kit.chip("on", "ok") : kit.chip("off", "warn"),
    kit.chip(row.identity ? "changes who she is" : "desk"),
    kit.chip(`by ${row.author}`),
    element("span", { className: "row-time", text:
      last ? `last run ${kit.relative(last.at)} — ${last.result}` : "never run" }));

  const facts = [
    `${spec.trigger} · writes ${(row.writes_words || []).join(", ") || "nothing"}`,
  ];
  // `due`/`why`/`next` come only from a running mind (BlockEngine.status);
  // "not yet — next …" already carries the next run, so it is not said twice.
  if (row.due) facts.push("due now");
  else if (row.why) facts.push(row.why);
  if (row.next && !String(row.why || "").startsWith("not yet")) facts.push(`next ${row.next}`);
  if (row.retry_at) facts.push(`failing — retries ${kit.relative(row.retry_at)}`);
  if (row.owner?.auto_apply) facts.push("you let its proposals apply without asking");

  const body = element("div", { className: "row-body" },
    element("div", { text: spec.description || "" }),
    element("div", { className: "muted", text: facts.join(" · ") }),
    ...stateLines(row, kit),
    ...gateLines(row, kit),
    pendingBox(row, actions));

  const off = !row.enabled;
  const button = (label, onClick, { wet = false, help = "", disable = false } = {}) => {
    const node = element("button", {
      className: wet ? "button wet" : "button", text: label,
      attrs: { type: "button", ...(help ? { title: help } : {}),
               ...(disable ? { disabled: "disabled", "data-off": "1" } : {}) },
    });
    node.addEventListener("click", onClick);
    return node;
  };
  const staged = Boolean(spec.overlays_by || spec.gate_var);
  const node = element("div", { className: `row${view.selected === row.name ? " on" : ""}` },
    head, body,
    element("div", { className: "row-actions" },
      button("Dry run", () => actions.run(row.name, true), { help: DRY_HELP, disable: off }),
      button("Run for real", () => actions.run(row.name, false),
             { wet: true, help: WET_HELP, disable: off }),
      (spec.state || []).length ? button("Set state…", () => actions.openState(row.name)) : null,
      staged ? button("Preview her", () => actions.openPreview(row.name)) : null,
      button("History", () => actions.history(row.name)),
      button("Edit files", () => actions.edit(row.name))));
  node.style.setProperty("--event-color", row.enabled
    ? (row.state?.pending ? "var(--amber)" : "var(--mint)") : "var(--dim)");
  return node;
}

// ------------------------------------------------------------------ the run

function runReport(report, kit) {
  if (!report) return kit.placeholder(
    "No run yet. Dry-run a block to see its prompt, its answer and every guard's verdict.");
  const j = report.judgement || {};
  const out = [];
  out.push(element("div", { className: "tiles" },
    kit.tile("Block", report.name, report.lane),
    kit.tile("Outcome", report.failed ? "failed" : report.stale ? "stale" : "ran",
             report.dry_run ? "dry run — nothing written" : "kept and committed"),
    kit.tile("Guards", String((j.verdicts || []).length),
             `${(j.verdicts || []).filter((v) => !v.ok).length} refused`)));
  if (report.failed) {
    out.push(element("div", { className: "error", text: report.failed }));
  }
  if (report.stale) {
    out.push(element("div", { className: "notice", text:
      "Its state changed while it thought — a person's edit — so this run was not "
      + "applied. The edit wins (§41.3)." }));
  }
  if (report.dry_run) {
    out.push(element("div", { className: "notice", text:
      "This was a dry run. The model call really happened; nothing below was kept — "
      + "no state, no history, no journal line, no commit. Press “Run for real” "
      + "on the block to do the same work and keep it." }));
  }
  out.push(kit.panel("Result", element("div", { className: "panel-body" },
    element("p", { text: report.result || "—" }),
    element("div", { className: "block-diff" },
      ...Object.keys({ ...(report.before || {}), ...(report.after || {}) }).map((key) => {
        const was = fmtValue(report.before?.[key]);
        const now = fmtValue(report.after?.[key]);
        return element("div", { className: "block-var" },
          element("span", { className: "mono", text: key }),
          element("span", { text: was === now ? now : `${was} → ${now}` }),
          was === now ? null : kit.chip("moved", "ok"));
      })),
    (report.journal || []).length
      ? element("div", {}, element("div", { className: "muted", text: "Journal lines" }),
        element("ul", { className: "plain" },
          ...report.journal.map((line) => element("li", { text: line }))))
      : null)));

  out.push(kit.panel("What it asked for, and what the guards said",
    element("div", { className: "panel-body" },
      element("div", { className: "muted", text: "Wanted" }),
      element("pre", { className: "json", text: JSON.stringify(j.wanted || {}, null, 2) }),
      (j.evidence || []).length
        ? element("ul", { className: "plain" },
          ...j.evidence.map((q) => element("li", { text: `“${q}”` })))
        : null,
      element("div", { className: "rows" }, ...(j.verdicts || []).map((v) =>
        element("div", { className: "row" },
          element("div", { className: "row-top" },
            kit.chip(v.step), v.ok ? kit.chip("✓", "ok") : kit.chip("✗", "bad"),
            element("span", { className: "row-body", text: v.text }))))),
      j.note ? element("p", { className: "muted", text: `note: ${j.note}` }) : null)));

  out.push(kit.panel("The prompt", element("div", {},
    kit.fold("System prompt", element("pre", { className: "json", text: report.system || "" })),
    kit.fold("Input", element("pre", { className: "json", text: report.user || "" })),
    report.gathered
      ? kit.fold("What her hands found", element("pre", { className: "json", text: report.gathered }))
      : null,
    element("div", { className: "panel-body" },
      element("div", { className: "muted", text: "Raw completion" }),
      element("pre", { className: "json", text: report.completion || "(empty)" })))));
  return element("div", { className: "stage-body" }, ...out);
}

// ---------------------------------------------------------------- set state

function stateForm(row, actions) {
  const vars = row.spec?.state || [];
  const values = row.state?.values || {};
  const inputs = {};
  const fields = vars.map((v) => {
    let input;
    if (v.type === "stage" || v.type === "choice") {
      input = element("select", { className: "input" },
        ...(v.values || []).map((value) => element("option",
          { text: value, attrs: { value } })));
      input.value = String(values[v.name] ?? "");
      if (v.name === row.spec?.pick) {      // "" is auto: she chooses (§41.5)
        input.prepend(element("option", { text: "auto — she chooses", attrs: { value: "" } }));
        if (!row.owner?.hold) input.value = "";
      }
    } else if (v.type === "meter") {
      input = element("input", { className: "input", attrs: {
        type: "number", min: String(v.min), max: String(v.max), step: "any",
        value: String(values[v.name] ?? v.min) } });
    } else if (v.type === "flags") {
      const set = new Set(values[v.name] || []);
      input = element("span", { className: "block-flags" }, ...(v.values || []).map((flag) => {
        const box = element("input", { attrs: { type: "checkbox", value: flag } });
        box.checked = set.has(flag);
        return element("label", {}, box, document.createTextNode(` ${flag}`));
      }));
    } else {
      input = element("input", { className: "input", attrs: {
        type: "text", maxlength: String(v.max_chars || 200),
        value: String(values[v.name] ?? "") } });
    }
    inputs[v.name] = { var: v, input };
    return element("div", { className: "field-row" },
      element("label", { className: "mono", text: v.name }), input);
  });
  const save = element("button", { className: "button wet", text: "Set it",
                                    attrs: { type: "button" } });
  save.addEventListener("click", () => {
    const out = {};
    let hold;
    for (const [name, { var: v, input }] of Object.entries(inputs)) {
      if (name === row.spec?.pick && input.value === "") {
        hold = false;
      } else if (v.type === "flags") {
        out[name] = [...input.querySelectorAll("input:checked")].map((box) => box.value);
      } else if (v.type === "meter") {
        out[name] = Number(input.value);
      } else {
        out[name] = input.value;
      }
    }
    actions.setState(row.name, out, hold);
  });
  const cancel = element("button", { className: "button", text: "Close",
                                     attrs: { type: "button" } });
  cancel.addEventListener("click", () => actions.closeState());
  return element("div", { className: "panel-body" },
    element("p", { className: "muted", text:
      "A person's edit, for testing: inside the block's schema, journaled as yours "
      + "and committed now. Moving a stage that owns her phase line rewrites it too. "
      + "Put her at a stage and talk to her." }),
    ...fields,
    element("div", { className: "row-actions" }, save, cancel));
}

// ------------------------------------------------------------------ preview

function previewControls(row, actions) {
  const v = (row.spec?.state || []).find((x) =>
    x.name === (row.spec?.overlays_by || row.spec?.gate_var));
  const choose = element("select", { className: "input",
                                     attrs: { "aria-label": "Stage to preview" } },
    ...(v?.values || []).map((value) => element("option", { text: value, attrs: { value } })));
  choose.value = view.preview?.name === row.name ? view.preview.value
    : String(row.state?.values?.[v?.name] ?? "");
  const probe = element("select", { className: "input",
                                    attrs: { "aria-label": "What they say first" } },
    ...PROBES.map((p) => element("option", { text: p, attrs: { value: p } })));
  probe.value = view.preview?.probe && PROBES.includes(view.preview.probe)
    ? view.preview.probe : "hi";
  const custom = element("input", { className: "input", attrs: {
    type: "text", placeholder: "or type a first message", "aria-label": "Custom first message" } });
  const show = element("button", { className: "button", text: "Show her prompt",
                                   attrs: { type: "button" } });
  show.addEventListener("click", () =>
    actions.preview(row.name, choose.value, custom.value.trim() || probe.value));
  const audit = element("button", { className: "button", text: "Audit every stage",
                                    attrs: { type: "button", title:
    "Every stage × the ordinary first messages: which later-stage terms reach a stage early." } });
  audit.addEventListener("click", () => actions.audit(row.name));
  return element("div", { className: "panel-body" },
    element("div", { className: "filters" },
      element("span", { className: "muted", text: "Her at" }), choose,
      element("span", { className: "muted", text: "when they say" }), probe, custom,
      show, audit));
}

// An early term is `{term, belongs_to}` — the words, and the stage they are
// held back for. Said as both: a bare join printed "[object Object]".
const earlyTerm = (t) => (typeof t === "string" ? t : `${t.term} (${t.belongs_to})`);

// A switched-off block is previewed as if on: an imported card's identity
// blocks land off, and this is how you read one before deciding (§41.5).
const offNote = (data) => (data.enabled === false
  ? element("p", { className: "muted", text: `${data.block} is switched off — this is `
    + "how she would read once you switch it on." })
  : null);

function previewBody(data, kit) {
  const staged = (data.passages || []).filter((p) => p.tag === "staged").length;
  const early = (data.passages || []).filter((p) => (p.early_terms || []).length);
  const out = [
    element("div", { className: "tiles" },
      kit.tile("Stage", data.value, data.block),
      kit.tile("Passages", String((data.passages || []).length),
               `${staged} change with the stage`),
      kit.tile("Early terms", String(early.length),
               early.length ? "a later stage leaks into this one" : "clean"),
      kit.tile("Lore fired", String((data.lore || []).length),
               (data.lore || []).join(", ") || "none")),
  ];
  if (early.length) {
    out.push(element("div", { className: "error", text:
      "A later stage's terms appear in this stage's prompt: "
      + [...new Set(early.flatMap((p) => p.early_terms.map(earlyTerm)))].join(", ")
      + ". If a passage is marked “same at every stage”, the term lives in the "
      + "base soul — move it into that stage's overlay." }));
  }
  out.push(element("div", { className: "rows" }, ...(data.passages || []).map((p) => {
    const node = element("div", { className: "row" },
      element("div", { className: "row-top" },
        p.tag === "same" ? kit.chip("same at every stage") : kit.chip("this stage", "ok"),
        ...(p.early_terms || []).map((t) => kit.chip(`early: ${earlyTerm(t)}`, "bad"))),
      element("pre", { className: "json passage", text: p.text }));
    node.style.setProperty("--event-color", (p.early_terms || []).length ? "var(--red)"
      : p.tag === "same" ? "var(--dim)" : "var(--mint)");
    return node;
  })));
  return element("div", { className: "stage-body" }, offNote(data), ...out);
}

function auditBody(data, kit) {
  const stages = Object.entries(data.stages || {});
  return element("div", { className: "panel-body" }, offNote(data),
    element("p", { className: data.clean ? "muted" : "error-text", text: data.clean
      ? "Clean: no later stage's terms reach an earlier stage under the ordinary first messages."
      : "Some stages carry a later stage's terms — see below." }),
    element("table", { className: "grid-table" },
      element("thead", {}, element("tr", {},
        ...["Stage", "Later terms present", "Lore fired"].map((h) => element("th", { text: h })))),
      element("tbody", {}, ...stages.map(([stage, row]) => element("tr", {},
        element("td", { className: "mono", text: stage }),
        element("td", { text: [...new Set((row.early_terms || []).map(earlyTerm))].join(", ")
          || "—" }),
        element("td", { text: (row.lore || []).join(", ") || "—" }))))),
    (data.same_at_every_stage || []).length
      ? kit.fold(`${data.same_at_every_stage.length} passages are the same at every stage`,
        element("pre", { className: "json", text: data.same_at_every_stage.join("\n\n---\n\n") }))
      : null);
}

// ------------------------------------------------------------------ history

function historyBody(row, kit) {
  const history = [...(row.state?.history || [])].reverse();
  if (!history.length) return kit.placeholder("Nothing has moved yet.");
  return element("div", { className: "rows" }, ...history.map((h) => element("div", { className: "row" },
    element("div", { className: "row-top" },
      element("span", { className: "row-title", text:
        `${h.var || "?"}: ${fmtValue(h.from)} → ${fmtValue(h.to)}` }),
      h.parked ? kit.chip("parked for you", "warn") : null,
      h.approved ? kit.chip("you said yes", "ok") : null,
      h.declined ? kit.chip("you said not yet", "warn") : null,
      kit.chip(`by ${h.by || "?"}`),
      element("span", { className: "row-time", text: at(h.at) })),
    (h.evidence || []).length
      ? element("ul", { className: "plain" }, ...h.evidence.map((q) => element("li", { text: `“${q}”` })))
      : null,
    h.run ? element("div", { className: "mono muted", text: `corr_id ${h.run}` }) : null)));
}

// ------------------------------------------------------------------- editor

function editorBody(open, actions) {
  if (!open) {
    return element("div", { className: "panel-body" },
      element("p", { className: "muted", text:
        "Pick a block above to edit its files. BLOCK.md is YAML frontmatter over the "
        + "evaluation prompt; overlays/<value>.md replaces sections of her soul at that "
        + "value. The folder is validated whole before a byte lands. Add one from the "
        + "library on her settings page (Blocks tab)." }));
  }
  const paths = Object.keys(open.files).sort((a, b) =>
    (a === "BLOCK.md" ? -1 : b === "BLOCK.md" ? 1 : a.localeCompare(b)));
  const pick = element("select", { className: "input", attrs: { "aria-label": "File" } },
    ...paths.map((p) => element("option", { text: p, attrs: { value: p } })));
  pick.value = open.path;
  pick.addEventListener("change", () => actions.pickFile(pick.value));
  const area = element("textarea", { className: "input", text: open.files[open.path] ?? "",
    attrs: { rows: "24", spellcheck: "false", "aria-label": `${open.name}/${open.path}` } });
  area.addEventListener("input", () => { open.files[open.path] = area.value; });
  const save = element("button", { className: "button", text: "Save the folder",
                                   attrs: { type: "button" } });
  save.addEventListener("click", () => actions.saveFiles(open.name, open.files));
  const close = element("button", { className: "button", text: "Close",
                                    attrs: { type: "button" } });
  close.addEventListener("click", () => actions.closeEditor());
  return element("div", { className: "panel-body" },
    element("div", { className: "filters" },
      element("span", { className: "mono", text: `vault/blocks/${open.name}/` }), pick),
    area,
    element("div", { className: "row-actions" }, save, close));
}

// ------------------------------------------------------------------ section

/** Whether a `block` event may redraw the section: not under a run in
 *  flight, a file you are editing, or a state form you are filling in. */
export function blocksIdle() {
  return !view.running && !view.editing && !view.stateFor;
}

export async function renderBlocks(kit) {
  const data = await blockApi.roster();
  const rowsBy = Object.fromEntries((data.blocks || []).map((r) => [r.name, r]));
  if (view.selected && !rowsBy[view.selected]) view.selected = "";
  const waiting = (data.blocks || []).filter((r) => r.state?.pending).length;

  const results = element("div", {}, runReport(view.report, kit));
  const statePanel = element("div", {});
  const previewPanel = element("div", {});
  const historyPanel = element("div", {});
  const editor = element("div", {});

  const buttons = () => kit.nodes.body.querySelectorAll("button");
  const setBusy = (busy) => {
    view.running = busy;
    for (const button of buttons()) button.disabled = busy || button.dataset.off === "1";
  };
  const guarded = async (work) => {
    if (view.running) return;
    setBusy(true);
    try {
      await work();
    } catch (error) {
      kit.toast(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };

  const paintState = () => statePanel.replaceChildren(view.stateFor && rowsBy[view.stateFor]
    ? stateForm(rowsBy[view.stateFor], actions)
    : kit.placeholder("Press “Set state…” on a block to put her somewhere in it."));
  const paintPreview = () => {
    const row = rowsBy[view.selected];
    if (!row || !(row.spec?.overlays_by || row.spec?.gate_var)) {
      previewPanel.replaceChildren(kit.placeholder(
        "Press “Preview her” on a staged block to see her whole first-turn prompt at any stage."));
      return;
    }
    previewPanel.replaceChildren(previewControls(row, actions),
      view.audit?.name === row.name ? auditBody(view.audit.data, kit) : "",
      view.preview?.name === row.name ? previewBody(view.preview.data, kit) : "");
  };
  const paintHistory = () => historyPanel.replaceChildren(rowsBy[view.selected]
    ? historyBody(rowsBy[view.selected], kit)
    : kit.placeholder("Press “History” on a block to see every move it made and why."));
  const paintEditor = () => editor.replaceChildren(editorBody(view.editing, actions));

  const actions = {
    run: (name, dry) => guarded(async () => {
      view.selected = name;
      results.replaceChildren(kit.placeholder(`Running ${name}…${dry
        ? " (dry run — nothing will be kept)" : " (for real — this writes to her vault)"}`));
      try {
        view.report = await blockApi.run(name, dry);
        kit.toast(view.report.failed || view.report.result || "done",
                  view.report.failed ? "error" : "ok");
      } catch (error) {
        view.report = null;
        kit.toast(stopped(error)
          ? "She isn't running — a block run needs her mind. Start her and try again."
          : errorMessage(error));
      } finally {
        results.replaceChildren(runReport(view.report, kit));
      }
      if (!dry) kit.rerender();
    }),
    decide: (name, approve, ref) => guarded(async () => {
      try {
        await blockApi.pending(name, approve, ref);
      } catch (error) {
        kit.toast(stopped(error)
          ? "She isn't running — answer a parked stage once she is (or in the chat's panel)."
          : errorMessage(error));
        // a 409 is a question answered or replaced since this page drew it:
        // draw what is waiting now rather than leave the old one up
        if (!stopped(error)) kit.rerender();
        return;
      }
      kit.toast(approve ? `${name}: you said yes` : `${name}: you said not yet`, "ok");
      kit.rerender();
    }),
    openState: (name) => {
      view.stateFor = name; view.selected = name; paintState(); reveal(statePanel);
    },
    closeState: () => { view.stateFor = ""; paintState(); },
    setState: (name, values, hold) => guarded(async () => {
      try {
        const res = await blockApi.setState(name, values, { hold });
        const moved = (res.moves || []).map((m) => `${m.var} ${fmtValue(m.to)}`).join("; ");
        kit.toast(moved ? `${name}: you set ${moved}`
          : hold === false ? `${name}: she chooses`
            : res.state?.owner?.hold ? `${name}: held there` : `${name}: nothing changed`, "ok");
        view.stateFor = "";
        kit.rerender();
      } catch (error) {
        kit.toast(stopped(error)
          ? "She isn't running — set a block's state from here once she is."
          : errorMessage(error));
      }
    }),
    openPreview: (name) => {
      view.selected = name; paintPreview(); paintHistory(); reveal(previewPanel);
    },
    preview: (name, value, probe) => guarded(async () => {
      previewPanel.replaceChildren(kit.placeholder(`Assembling her prompt at ${value}…`));
      try {
        view.preview = { name, value, probe, data: await blockApi.preview(name, value, probe) };
      } finally {
        paintPreview();
      }
    }),
    audit: (name) => guarded(async () => {
      previewPanel.replaceChildren(kit.placeholder("Assembling her prompt at every stage…"));
      try {
        view.audit = { name, data: await blockApi.audit(name) };
      } finally {
        paintPreview();
      }
    }),
    history: (name) => {
      view.selected = name; paintHistory(); paintPreview(); reveal(historyPanel);
    },
    edit: (name) => guarded(async () => {
      const res = await blockApi.files(name);
      const files = { ...(res.files || {}) };
      view.editing = { name, files, path: "BLOCK.md" in files ? "BLOCK.md" : Object.keys(files)[0] };
      view.selected = name;
      paintEditor();
      reveal(editor);
    }),
    pickFile: (path) => { view.editing.path = path; paintEditor(); },
    saveFiles: (name, files) => guarded(async () => {
      await blockApi.saveFiles(name, files);
      kit.toast(`saved ${name} — validated and in her prompt from the next turn`, "ok");
      view.editing = null;
      kit.rerender();
    }),
    closeEditor: () => { view.editing = null; paintEditor(); },
  };

  paintState();
  paintPreview();
  paintHistory();
  paintEditor();

  const out = [];
  out.push(element("div", { className: "tiles" },
    kit.tile("Blocks", data.enabled === false ? "off" : String((data.blocks || []).length),
             data.enabled === false ? "BLOCKS_ENABLED is off for the house" : "in her vault"),
    kit.tile("Mind", data.running ? "running" : "stopped",
             data.running ? "runs, state edits and approvals work" : "reads and the preview still work"),
    kit.tile("Waiting on you", String(waiting), waiting ? "a parked stage" : "nothing parked"),
    kit.tile("Library", String((data.library || []).length), "presets that ship")));
  out.push(kit.panel("Blocks", element("div", {},
    (data.blocks || []).length
      ? element("div", { className: "rows" },
        ...(data.blocks || []).map((row) => blockCard(row, actions, kit)))
      : kit.placeholder("She has no blocks. Add one from the library on her settings page."))));
  out.push(kit.panel("Last run", results));
  out.push(kit.panel("Set state", statePanel));
  out.push(kit.panel("Preview her", previewPanel));
  out.push(kit.panel("History", historyPanel));
  out.push(kit.panel("The files", editor));
  return element("div", { className: "stage-body" }, ...out);
}
