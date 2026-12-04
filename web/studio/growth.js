/* Growth — how she changes (SPEC §28.1, §41).
 *
 * The card author's half of blocks. The settings tab manages blocks as files
 * and the mind page runs them; this is where an arc is *designed*: a stage at
 * a time, what she is at each one (the overlay that replaces sections of her
 * persona), what lets her in (the gate), the prompt that judges it, and the
 * preview that answers the one question an arc lives or dies by — is the
 * stranger really a stranger, or does the devoted card bleed through the parts
 * no overlay reaches (§41.4)?
 *
 * Blocks are not draft fields: they are files in her vault, written straight
 * through the house's routes (`/api/characters/<id>/blocks…`), validated whole
 * before a byte lands. What is written here travels on the card with her soul
 * files; where she is in it never does.
 */
import { request } from "../shared/http.js";

const enc = encodeURIComponent;
const PROBES = ["hi", "what are you", "is this your room?", "who made you",
                "what's out the window", "are you ok"];

/** A staged block that loads as written: three stages, a gate on each later
 *  one, the last waiting for the owner. Everything an author changes first is
 *  a word in it, not a missing key. */
function arcTemplate(name) {
  return `---
title: ${name}
description: How she changes with them over time.
trigger: {turns: 12, every: 12h}
writes: [state, overlays, notes]
visible: debug
state:
  stage:
    type: stage
    values: [first, second, third]
    start: first
    approve: [third]
    lines:
      first: "she is still finding her feet with them"
      second: "she is easy with them now"
      third: "she trusts them completely"
gates:
  second: "stats.turns >= 25 and stats.days_together >= 2"
  third: "stats.days_together >= 10"
overlays: {by: stage, target: PERSONA.md}
---

Read what {{user}} and {{char}} said since you last looked. Decide whether
{{char}} has moved to the next stage, and quote the line that shows it.
`;
}

function overlayTemplate(value) {
  return `## Manner

How she carries herself at ${value}.
`;
}

/** Which studio fields an overlay file replaces: `personality:` in its
 *  frontmatter, and the PERSONA headings it carries. Read off the text, the
 *  same way the overlay merge reads it (blocks/overlay.py). */
function touches(text) {
  const out = new Set();
  const front = /^---\n([\s\S]*?)\n---/.exec(text || "");
  if (front && /^personality\s*:/m.test(front[1])) out.add("personality");
  for (const [, heading] of (text || "").matchAll(/^##\s+(?:PERSONA\.md#)?([^\n#]+?)\s*$/gm)) {
    const key = heading.trim().toLowerCase();
    if (key === "manner" || key === "appearance") out.add(key);
  }
  return out;
}

/** Rough tokens: the studio's budget panel counts the same way (chars / 4). */
const tokens = (text) => Math.ceil((text || "").length / 4);

/* What the rest of the studio reads: which fields a block overlays (the
 * Manner marker) and which blocks the card carries (the Export section). */
const cache = { id: "", rows: [], files: {} };

export async function loadGrowth(id) {
  cache.id = id;
  try {
    const data = await request(`/api/characters/${enc(id)}/blocks`);
    cache.rows = data.blocks || [];
    const staged = cache.rows.filter((r) => (r.overlays || []).length);
    const files = await Promise.all(staged.map((r) =>
      request(`/api/characters/${enc(id)}/blocks/${enc(r.name)}`).catch(() => null)));
    cache.files = Object.fromEntries(staged.map((r, i) => [r.name, files[i]?.files || {}]));
  } catch {
    cache.rows = [];
    cache.files = {};
  }
  return cache;
}

/** "Overlaid by slow-burn at acquaintance, friend, close, devoted" for a field
 *  key, or "" — shown beside Manner and the personality line, because an
 *  author editing the base Manner is editing the first stage only. */
export function overlaidNote(key) {
  const parts = [];
  for (const row of cache.rows) {
    if (!row.enabled) continue;
    const values = Object.entries(cache.files[row.name] || {})
      .filter(([path, text]) => path.startsWith("overlays/") && touches(text).has(key))
      .map(([path]) => path.slice("overlays/".length, -3));
    if (values.length) parts.push(`${row.name} at ${values.join(", ")}`);
  }
  return parts.length ? `Overlaid by ${parts.join("; ")} — this is her first stage` : "";
}

/** The blocks this card will carry, with their declared writes. */
export function carried() {
  return cache.rows.filter((r) => r.ok).map((r) => ({
    name: r.name, writes: r.writes_words || [], identity: r.identity,
  }));
}

// ------------------------------------------------------------------ the control

export function growthControl({ id, element, toast }) {
  const wrap = element("div", { className: "field field-growth" });
  if (!id) {
    wrap.append(element("p", { className: "field-hint", text:
      "Save her first — blocks are files in her vault, and a draft has none yet." }));
    return wrap;
  }
  const view = { selected: "", stage: "", files: null, preview: null, audit: null };
  const list = element("div", { className: "growth-list" });
  const pane = element("div", { className: "growth-pane" });
  const note = element("p", { className: "field-hint growth-note", attrs: { role: "status" } });
  const say = (text, tone = "") => { note.textContent = text; note.dataset.tone = tone; };

  const button = (label, onClick, className = "button button-quiet") => {
    const node = element("button", { className, text: label, attrs: { type: "button" } });
    node.addEventListener("click", onClick);
    return node;
  };

  async function refresh(select = view.selected) {
    await loadGrowth(id);
    drawList();
    const row = cache.rows.find((r) => r.name === select) || cache.rows[0];
    if (row) await open(row.name);
    else pane.replaceChildren(element("p", { className: "field-hint", text:
      "No blocks on this card. Add one from the library, or start a blank arc." }));
  }

  function drawList() {
    list.replaceChildren(...cache.rows.map((row) => {
      const stages = row.spec?.state?.find((v) => v.name === row.spec?.overlays_by)?.values || [];
      const card = element("button", { className: `growth-card${row.name === view.selected ? " on" : ""}`,
        attrs: { type: "button", "aria-pressed": String(row.name === view.selected) } },
        element("strong", { text: `${row.name} · ${row.spec?.title || ""}` }),
        element("small", { text: row.ok
          ? [stages.length ? `stage arc · ${stages.length} stages` : "desk",
             row.spec?.trigger, row.enabled ? "" : "off"].filter(Boolean).join(" · ")
          : "does not load" }),
        element("small", { text: row.ok ? `writes ${(row.writes_words || []).join(", ")}` : row.error }));
      card.addEventListener("click", () => open(row.name).catch((e) => say(e.message, "error")));
      return card;
    }));
  }

  async function open(name) {
    view.selected = name;
    const res = await request(`/api/characters/${enc(id)}/blocks/${enc(name)}`);
    view.files = { ...(res.files || {}) };
    const row = res.row || cache.rows.find((r) => r.name === name);
    const stageVar = row?.spec?.state?.find((v) => v.name === row.spec.overlays_by);
    if (!stageVar?.values?.includes(view.stage)) view.stage = stageVar?.values?.[1] || stageVar?.values?.[0] || "";
    view.preview = null;
    view.audit = null;
    drawList();
    drawPane(row);
  }

  async function save(name, files) {
    try {
      await request(`/api/characters/${enc(id)}/blocks/${enc(name)}`,
        { method: "PUT", body: JSON.stringify({ files }) });
      say(`Saved ${name}. It travels on the card with her soul files.`, "ok");
      toast?.(`${name} saved`);
      await refresh(name);
    } catch (error) {
      say(error.message, "error");
    }
  }

  function drawPane(row) {
    if (!row) return;
    const files = view.files;
    const stageVar = row.spec?.state?.find((v) => v.name === row.spec?.overlays_by);
    const out = [];
    if (!row.ok) out.push(element("p", { className: "growth-error", text: row.error }));

    if (stageVar) {
      const approve = new Set(stageVar.approve || []);
      const start = stageVar.start ?? stageVar.values[0];
      const strip = element("div", { className: "growth-stages", attrs: { role: "tablist" } },
        ...stageVar.values.map((value, i) => {
          const tab = button(`${value}${approve.has(value) ? " ★" : ""}`, () => {
            view.stage = value;
            drawPane(row);
          }, `growth-stage${value === view.stage ? " on" : ""}`);
          tab.setAttribute("role", "tab");
          tab.setAttribute("aria-selected", String(value === view.stage));
          return i ? [element("span", { className: "growth-dash", text: "─" }), tab] : [tab];
        }).flat());
      out.push(element("div", { className: "growth-row" },
        element("span", { className: "field-label", text: "Stages" }), strip));

      const value = view.stage;
      const path = `overlays/${value}.md`;
      const gate = row.spec?.gates?.[value];
      const gateLine = value === start
        ? "Where she starts. Her soul as written in the other sections is this stage."
        : gate ? `Enter when  ${gate}` : "No gate: a run may move her here whenever it judges she is.";
      const stagePane = [element("p", { className: "growth-gate", text: gateLine })];
      if (approve.has(value)) {
        stagePane.push(element("p", { className: "field-hint", text:
          "★ She waits for the owner's OK before entering this stage." }));
      }
      if (path in files) {
        const area = element("textarea", { attrs: { rows: "14", spellcheck: "false",
          "aria-label": `Overlay at ${value}` } });
        area.value = files[path];
        area.addEventListener("input", () => {
          files[path] = area.value;
          budget.textContent = budgetLine(files);
        });
        const replaced = [...touches(files[path])];
        stagePane.push(element("small", { className: "field-hint", text:
          "Replaces " + (replaced.length ? replaced.join(", ") : "the sections it names")
          + " at this stage — frontmatter keys replace keys, a ## heading replaces that section, "
          + "## EXAMPLES.md#… / ## WORLD.md#… reach the examples and the lore." }), area,
        element("div", { className: "growth-actions" },
          button("Remove this stage's overlay", () => { delete files[path]; drawPane(row); })));
      } else if (value !== start) {
        stagePane.push(element("p", { className: "field-hint", text:
          `No overlay: at ${value} she reads as her base soul (first stage) — `
          + "overlays do not inherit from earlier stages." }),
        button(`Write an overlay for ${value}`, () => {
          files[path] = overlayTemplate(value);
          drawPane(row);
        }));
      }
      out.push(element("div", { className: "growth-stage-pane" }, ...stagePane));
    }

    const budget = element("p", { className: "field-hint", text: budgetLine(files) });
    if (stageVar) out.push(budget);

    const evaluation = element("textarea", { attrs: { rows: "16", spellcheck: "false",
      "aria-label": "BLOCK.md" } });
    evaluation.value = files["BLOCK.md"] || "";
    evaluation.addEventListener("input", () => { files["BLOCK.md"] = evaluation.value; });
    out.push(element("div", { className: "growth-row growth-col" },
      element("span", { className: "field-label", text: "Evaluation — BLOCK.md" }),
      element("small", { className: "field-hint", text:
        "Frontmatter: the trigger, what it may write, its state and the gates. "
        + "Below it, the prompt the judging run is given." }),
      evaluation));

    out.push(element("div", { className: "growth-actions" },
      button("Save block", () => save(row.name, files), "button button-primary")));

    if (stageVar) out.push(previewBox(row, stageVar));
    pane.replaceChildren(...out);
  }

  function budgetLine(files) {
    const sizes = Object.entries(files).filter(([p]) => p.startsWith("overlays/"))
      .map(([p, t]) => [p.slice("overlays/".length, -3), tokens(t)]);
    if (!sizes.length) return "";
    const [stage, size] = sizes.reduce((a, b) => (b[1] > a[1] ? b : a));
    return `Prompt budget: the largest overlay is ${stage}, about ${size} tokens. `
      + "Check her prompt at that stage — it is the one that overflows first.";
  }

  // An early term is `{term, belongs_to}`; a bare join printed "[object Object]".
  const earlyTerm = (t) => (typeof t === "string" ? t : `${t.term} (${t.belongs_to})`);

  function previewBox(row, stageVar) {
    const box = element("div", { className: "growth-preview" });
    const stage = element("select", { attrs: { "aria-label": "Preview her at" } },
      ...stageVar.values.map((v) => element("option", { text: v, attrs: { value: v } })));
    stage.value = view.preview?.value || stageVar.values[0];
    const probe = element("select", { attrs: { "aria-label": "Saying" } },
      ...PROBES.map((p) => element("option", { text: p, attrs: { value: p } })));
    probe.value = view.preview?.probe || "what are you";
    const show = button("Show her prompt", async () => {
      say("Assembling her whole first-turn prompt…");
      try {
        const data = await request(`/api/characters/${enc(id)}/blocks/${enc(row.name)}/preview`
          + `?value=${enc(stage.value)}&probe=${enc(probe.value)}`);
        view.preview = { value: stage.value, probe: probe.value, data };
        say("");
        drawPane(row);
      } catch (error) {
        say(error.message, "error");
      }
    });
    const audit = button("Audit every stage", async () => {
      say("Assembling her prompt at every stage…");
      try {
        view.audit = await request(`/api/characters/${enc(id)}/blocks/${enc(row.name)}/audit`);
        say(view.audit.clean ? "Clean: no stage carries a later stage's terms."
          : "A later stage leaks into an earlier one — see below.", view.audit.clean ? "ok" : "error");
        drawPane(row);
      } catch (error) {
        say(error.message, "error");
      }
    });
    box.append(element("div", { className: "growth-row" },
      element("span", { className: "field-label", text: "Preview her at" }), stage,
      element("span", { className: "field-label", text: "saying" }), probe, show, audit),
    element("small", { className: "field-hint", text:
      "Her whole first-turn prompt from the saved files, greeting to hard limits. Passages "
      + "that are the same at every stage are marked; a later stage's terms inside them are "
      + "flagged — that is the base soul giving the arc away." }));

    const off = [view.preview?.data, view.audit].find((d) => d?.enabled === false);
    if (off) {
      box.append(element("small", { className: "field-hint", text: `${row.name} is switched `
        + "off — previewed as she would read once you switch it on." }));
    }
    if (view.audit) {
      box.append(element("ul", { className: "growth-audit" },
        ...Object.entries(view.audit.stages || {}).map(([v, s]) => element("li", {
          className: (s.early_terms || []).length ? "bad" : "" },
        element("strong", { text: v }),
        element("span", { text: (s.early_terms || []).length
          ? `early: ${[...new Set(s.early_terms.map(earlyTerm))].join(", ")}` : "clean" })))));
    }
    const data = view.preview?.data;
    if (data) {
      box.append(...(data.passages || []).map((p) => element("div", {
        className: `growth-passage ${p.tag}${(p.early_terms || []).length ? " early" : ""}` },
      element("small", { text: (p.tag === "same" ? "same at every stage" : `at ${data.value}`)
        + ((p.early_terms || []).length ? ` · early: ${p.early_terms.map(earlyTerm).join(", ")}` : "") }),
      element("pre", { text: p.text }))));
    }
    return box;
  }

  // --- the head: add one
  const presets = element("select", { attrs: { "aria-label": "Library preset" } },
    element("option", { text: "from library…", attrs: { value: "" } }));
  request("/api/blocks/library").then((data) => {
    presets.append(...(data.blocks || []).filter((p) => !p.error).map((p) =>
      element("option", { text: `${p.name} — ${p.title}`, attrs: { value: p.name } })));
  }).catch(() => {});
  const add = button("Add", async () => {
    if (!presets.value) { say("choose a preset", "error"); return; }
    try {
      const res = await request(`/api/characters/${enc(id)}/blocks/install`,
        { method: "POST", body: JSON.stringify({ library: presets.value }) });
      say(`Added ${res.name}.`, "ok");
      await refresh(res.name);
    } catch (error) {
      say(error.message, "error");
    }
  });
  const nameBox = element("input", { attrs: { type: "text", placeholder: "new-arc",
    "aria-label": "Name for a blank arc", spellcheck: "false" } });
  const blank = button("Blank arc", async () => {
    const name = nameBox.value.trim().toLowerCase();
    if (!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(name)) {
      say("a block name is lowercase letters, digits, - and _", "error");
      return;
    }
    if (cache.rows.some((r) => r.name === name)) {
      say(`${name} already exists`, "error");
      return;
    }
    await save(name, { "BLOCK.md": arcTemplate(name),
                       "overlays/second.md": overlayTemplate("second"),
                       "overlays/third.md": overlayTemplate("third") });
  });

  wrap.append(
    element("div", { className: "growth-row growth-head" },
      element("span", { className: "field-label", text: "Blocks on this card" }),
      presets, add, nameBox, blank),
    element("small", { className: "field-hint", text:
      "A block changes her over time inside limits you write: the model judges where things "
      + "stand, and the code applies it. A card carries the design — her progress through it "
      + "never leaves, and a new owner starts at the first stage. A block arrives as you ship it, "
      + "on or off; whoever imports her sees each one that changes who she is at review." }),
    note, list, pane);
  refresh().catch((error) => say(error.message, "error"));
  return wrap;
}
