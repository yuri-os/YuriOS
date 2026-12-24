/* Her blocks, as files you own (SPEC §11.4.5, §41.5).
 *
 * Mirrors Night jobs one for one — list, new, edit, delete, export one or
 * all, import, copy to another character — over the house's routes, so it
 * works with her stopped. Two things are this tab's own:
 *
 *  - The library: the presets that ship, each a card that says what it does,
 *    when it runs and what it may change (`block-library.js` reads that off the
 *    preset itself). Adding one is the consent (§41.5): a preset that changes
 *    who she is runs inside its declared writes from then on, so those sit in a
 *    group that says so before you press anything.
 *  - The owner switches. A block's file can ask for neither; only you, here,
 *    can let its soul proposals apply without asking, or let the chat's panel
 *    show where she is in it. They live in her state, which no card carries.
 *
 * A block that is a choice between styles is chosen here: Auto leaves it to
 * her, and a style of yours holds until you give it back (§41.5). Running a
 * block, moving her along an arc and the preview are the mind page's (Blocks
 * section), which this tab links to rather than duplicates.
 */
import { api, button, confirmButton, el, pickFiles, section, status } from "./ui.js";
import { changes, choice, groups, plain, setup, splitDescription, standing, steps, when } from "./block-library.js";

const enc = encodeURIComponent;

/** A new block that loads as written: a desk block (notes only), so nothing
 *  about it needs your consent and its first dry run teaches the shape. */
function blockTemplate(name) {
  return `---
title: ${name}
description: One line saying what she keeps an eye on.
trigger: {every: 1d}
writes: [notes]
---

Read what {{user}} said since you last looked. Keep one short note on what
changed, in your own words. If nothing did, leave the note empty.
`;
}

/** The overlay file for one stage value: the sections it replaces. */
function overlayTemplate(value) {
  return `## Manner

How she carries herself at ${value}.
`;
}

const AUTHOR = { house: "from the library", card: "from her card", you: "yours", her: "her own" };

/** What a block does, drawn the same for a preset and for one she has: where
 *  she can be in it (and is, given `now`), when it runs, what it may change.
 *  `picker` stands in for the options where they can be chosen from. */
function explain(spec, name, now, picker = null) {
  const arc = picker ? null : steps(spec, name);
  const rows = [];
  if (arc) {
    rows.push(el("dt", { textContent: arc.path ? "The steps" : "The options" }),
      el("dd", {}, el(arc.path ? "ol" : "ul", { className: "block-steps" },
        ...arc.values.map((v) => {
          const here = now === v.value;
          const item = el("li", { className: here ? "here" : "" },
            el("strong", { textContent: v.label }),
            v.line ? el("span", { textContent: v.line }) : null,
            here ? el("em", { textContent: "now" })
              : now === undefined && v.start ? el("em", { textContent: "starts here" }) : null,
            v.asks ? el("em", { className: "asks", textContent: "asks you first" }) : null);
          if (here) item.setAttribute("aria-current", "step");
          return item;
        }))));
  }
  if (picker) rows.push(el("dt", { textContent: "Style" }), el("dd", {}, picker));
  rows.push(el("dt", { textContent: "When it runs" }), el("dd", { textContent: when(spec) }),
    el("dt", { textContent: "What it does" }),
    el("dd", {}, el("ul", {}, ...changes(spec).map((text) => el("li", { textContent: text })))));
  return el("dl", { className: "block-facts" }, ...rows);
}

const ORDER = (a, b) => (a === "BLOCK.md" ? -1 : b === "BLOCK.md" ? 1 : a.localeCompare(b));

export async function renderBlocks(container, character, characters) {
  const id = character.id;
  const base = `/api/characters/${enc(id)}/blocks`;
  const blockUrl = (name) => `${base}/${enc(name)}`;
  const note = status();
  note.node.setAttribute("role", "status");
  const list = el("div", { className: "job-list" });
  const editor = el("div", { className: "job-editor" });
  const nameBox = el("input", { className: "set-input inline-input", placeholder: "new-block-name",
    maxLength: 64, spellcheck: false, autocomplete: "off", ariaLabel: "New block name" });
  const replace = el("input", { type: "checkbox", className: "set-check" });
  const split = el("div", { className: "job-split" }, list, editor);
  const none = el("p", { className: "placeholder", hidden: true,
    textContent: `${character.name} has no blocks yet. Pick one from the library below.` });
  const shelf = el("div", { className: "block-library" });
  let data = { blocks: [], running: false };
  let presets = [];
  let current = "";
  let opened = "";   // the library card whose details are showing

  async function run(action) {
    note.say("");
    try {
      await action();
    } catch (error) {
      note.say(error.message, "error");
    }
  }

  function meta(row) {
    if (!row.ok) return "does not load";
    const parts = [row.enabled ? "" : "off", AUTHOR[row.author] || row.author];
    if (row.state?.pending) parts.push(`waiting for your OK: ${row.state.pending.to}`);
    const v = row.spec?.gate_var || row.spec?.overlays_by;
    const picked = choice(row);
    if (v && row.enabled) {
      parts.push(String(row.state?.values?.[v] ?? "").replaceAll("-", " ")
        + (!picked ? "" : picked.held ? " (your choice)" : picked.auto ? " (auto)" : ""));
    }
    return parts.filter(Boolean).join(" · ");
  }

  function drawList() {
    list.replaceChildren(...data.blocks.map((row) => {
      const item = el("button", { type: "button", className: "job-item" },
        el("span", { className: "job-name block-title", textContent: row.spec?.title || row.name }),
        el("span", { className: "job-meta", textContent: meta(row) }));
      item.classList.toggle("on", row.name === current);
      item.setAttribute("aria-pressed", String(row.name === current));
      item.addEventListener("click", () => run(() => open(row.name)));
      return item;
    }));
  }

  /** Hers, or the line that says there are none — never an empty split. */
  function showSplit(on) {
    split.hidden = !on;
    none.hidden = on;
  }

  async function load(select = current) {
    data = await api(base);
    drawList();
    drawShelf();
    showSplit(data.blocks.length > 0);
    const row = data.blocks.find((b) => b.name === select) || data.blocks[0];
    if (row) await open(row.name);
    else {
      current = "";
      editor.replaceChildren();
    }
  }

  async function open(name) {
    const res = await api(blockUrl(name));
    edit(name, res.files || {}, res.row || data.blocks.find((b) => b.name === name));
  }

  /** The styles as one set of radios, Auto first. A press is the edit: it is
   *  saved and in her prompt from her next turn, with nothing to confirm. */
  function stylePicker(row) {
    const pick = choice(row, character.name);
    if (!pick) return null;
    const { variable, now, nowLabel, held, auto } = pick;
    const box = el("div", { className: "block-pick" });
    box.setAttribute("role", "radiogroup");
    box.setAttribute("aria-label", row.spec.title || row.name);
    const option = (value, label, line, checked, body, said) => {
      const radio = el("input", { type: "radio", name: `pick-${row.name}`, value });
      radio.checked = checked;
      radio.addEventListener("change", () => run(async () => {
        for (const other of box.querySelectorAll("input")) other.disabled = true;
        try {
          await api(`${blockUrl(row.name)}/state`, { method: "PUT", body });
          await load(row.name);
          note.say(said, "ok");
          editor.querySelector(".block-pick input:checked")?.focus();
        } catch (error) {
          await load(row.name);     // back to what is really set
          throw error;
        }
      }));
      return el("label", { className: "block-choice" }, radio,
        el("span", {}, el("strong", { textContent: label }),
          ...[line].flat().filter(Boolean).map((text) => el("span", { textContent: text }))));
    };
    const next = data.running ? "from her next turn" : "once she is running";
    if (auto) {
      box.append(option("", "Auto", [
        `${character.name} chooses for herself.`,
        held ? "" : `Right now: ${nowLabel}.${pick.because ? ` She went by “${pick.because}”` : ""}`,
        held || data.running ? "" : "She isn't running, so she will look once she is.",
      ], !held, { hold: false },
      `${character.name} chooses for herself again. She stays at ${nowLabel} until she next looks.`));
    }
    // the lines are written to her, so "you" in them is not the reader
    box.append(el("p", { textContent: `${auto ? "Or choose for her" : "Choose one"}. `
      + "The words under each are the ones she is given, so “you” there means her." }));
    box.append(...pick.values.map((v) => option(v.value, v.label, v.line,
      v.value === now && (held || !auto), { values: { [variable]: v.value } },
      `You chose ${v.label}, ${next}. It stays until you change it.`)));
    return box;
  }

  function ownerSwitch(row, key, label, detail) {
    const box = el("input", { type: "checkbox", className: "set-check" });
    box.checked = Boolean(row.owner?.[key]);
    box.addEventListener("change", () => run(async () => {
      box.disabled = true;
      try {
        await api(`${blockUrl(row.name)}/owner`, { method: "PUT", body: { [key]: box.checked } });
        note.say(`${row.name}: ${label.toLowerCase()} — ${box.checked ? "on" : "off"}.`, "ok");
        await load(row.name);
      } finally {
        box.disabled = false;
      }
    }));
    return el("label", { className: "switch-label" }, box,
      el("span", { textContent: label }),
      detail ? el("span", { className: "mini-label", textContent: detail }) : null);
  }

  function edit(name, files, row, { fresh = false } = {}) {
    current = fresh ? "" : name;
    showSplit(true);
    drawList();
    const draft = { ...files };
    let path = "BLOCK.md" in draft ? "BLOCK.md" : Object.keys(draft).sort(ORDER)[0];
    const box = el("textarea", { className: "set-input code-box job-box", rows: 22,
      spellcheck: false, ariaLabel: `${name} file` });
    const pick = el("select", { className: "set-input inline-select", ariaLabel: "File in this block" });
    const drawPick = () => {
      pick.replaceChildren(...Object.keys(draft).sort(ORDER).map((p) =>
        el("option", { value: p, textContent: p })));
      pick.value = path;
      box.value = draft[path] ?? "";
    };
    box.addEventListener("input", () => { draft[path] = box.value; });
    pick.addEventListener("change", () => { path = pick.value; box.value = draft[path] ?? ""; });
    drawPick();

    // An overlay file for a value the block declares and has none for yet.
    const v = row?.spec?.state?.find((x) => x.name === row.spec.overlays_by);
    const overlayPick = el("select", { className: "set-input inline-select", ariaLabel: "Stage for a new overlay" });
    const addOverlay = button("Add overlay", () => {
      if (!overlayPick.value) return;
      path = `overlays/${overlayPick.value}.md`;
      draft[path] = overlayTemplate(overlayPick.value);
      drawPick();
      drawOverlayPick();
      note.say(`${path} is a draft until you save the block.`, "");
    });
    const drawOverlayPick = () => {
      const missing = (v?.values || []).filter((value) => !(`overlays/${value}.md` in draft));
      overlayPick.replaceChildren(...missing.map((value) =>
        el("option", { value, textContent: value })));
      overlayPick.hidden = !missing.length;
      addOverlay.hidden = !missing.length;
    };
    drawOverlayPick();

    const save = button(fresh ? "Create block" : "Save block", () => run(async () => {
      save.disabled = true;
      try {
        await api(blockUrl(name), { method: "PUT", body: { files: draft } });
        note.say(data.running ? `Saved ${name} — in her prompt from her next turn.`
          : `Saved ${name} — read when she next starts.`, "ok");
        nameBox.value = "";
        await load(name);
      } finally {
        save.disabled = false;
      }
    }), "settings-save");
    const removeFile = button("Remove this file", () => {
      if (path === "BLOCK.md") {
        note.say("BLOCK.md is the block — delete the block instead.", "error");
        return;
      }
      delete draft[path];
      path = "BLOCK.md";
      drawPick();
      drawOverlayPick();
      note.say("Removed from the draft — save the block to make it so.", "");
    });

    const others = characters.filter((c) => c.id !== id);
    const target = el("select", { className: "set-input inline-select", ariaLabel: "Copy to character" },
      el("option", { value: "", textContent: "choose…" }),
      ...others.map((c) => el("option", { value: c.id, textContent: c.name })));
    const copy = button("Copy", () => run(async () => {
      if (!target.value) throw new Error("choose the character to copy it to");
      await api(`${blockUrl(name)}/copy`, { method: "POST", body: { to: target.value } });
      note.say(`Copied ${name} to ${target.selectedOptions[0]?.textContent} — `
        + "the design, not where she is in it: it starts at its first stage.", "ok");
    }));

    const head = el("div", { className: "job-editor-head" },
      el("h3", { className: "block-title", textContent: row?.spec?.title || name }),
      el("span", { className: "sec-count", textContent: fresh ? "not saved yet" : `${name}/` }));

    const facts = [];
    if (row && !row.ok) {
      facts.push(el("p", { className: "sec-status error", textContent: row.error }));
    }
    if (row?.ok && !fresh) {
      const arc = steps(row.spec, character.name);
      if (row.spec.description) {
        facts.push(el("p", { className: "sec-text",
          textContent: plain(row.spec.description, character.name) }));
      }
      if (row.identity) {
        const asks = (row.spec.state || []).some((x) => x.approve?.length);
        facts.push(el("p", { className: "sec-text warn", textContent:
          "This one can change who she is. Switch it off to stop it"
          + (asks ? "; a step marked “asks you first” still waits for you." : ".") }));
      }
      if (row.state?.pending) {
        facts.push(el("p", { className: "sec-status warn", textContent:
          `She thinks she has reached ${row.state.pending.to}. It waits for you — answer it in `
          + "the chat's inner-life panel or on the mind page." }));
      }
      facts.push(explain(row.spec, character.name,
        arc ? row.state?.values?.[arc.variable] ?? null : undefined, stylePicker(row)));
      const switches = [];
      if ((row.spec?.writes || []).includes("soul_proposals")) {
        switches.push(ownerSwitch(row, "auto_apply", "Apply its soul proposals without asking me",
          "otherwise each one waits for you"));
      }
      if (row.spec?.gate_var || row.spec?.overlays_by) {
        switches.push(ownerSwitch(row, "panel", "Show where she is in it in the chat's panel",
          row.spec?.visible === "panel" ? "" : "the block keeps it hidden (visible: debug), so this has no effect"));
      }
      if (switches.length) {
        facts.push(el("div", { className: "block-owner" },
          el("span", { className: "mini-label", textContent: "Only you can set these — a block's file never can" }),
          ...switches));
      }
    }

    const toggle = !fresh && row?.ok ? button(row.enabled ? "Switch off" : "Switch on", () => run(async () => {
      await api(`${blockUrl(name)}/enabled`, { method: "POST", body: { enabled: !row.enabled } });
      note.say(`${name} is ${row.enabled ? "off" : "on"}.`, "ok");
      await load(name);
    })) : null;
    const remove = fresh ? null : confirmButton("Delete block", "Delete it and where she is in it?",
      () => run(async () => {
        await api(blockUrl(name), { method: "DELETE" });
        note.say(`Deleted ${name}.`, "ok");
        current = "";
        await load("");
      }));
    const mindLink = !fresh ? el("a", { className: "text-link",
      href: `/characters/${enc(id)}/mind#/blocks`, textContent: row?.spec?.pick
        ? "Run or preview it on the mind page" : "Run, preview or set its state on the mind page" }) : null;

    const textPart = el("details", { className: "block-files" },
      el("summary", { textContent: "Edit its text" }),
      el("p", { className: "sec-text", textContent: "BLOCK.md holds its rules, then the "
        + "instructions it runs. Each overlays/ file is the persona text used at that step." }),
      el("div", { className: "row-actions" }, pick, overlayPick, addOverlay),
      box,
      el("div", { className: "row-actions" }, save, removeFile));
    // Closed for a block that reads well above; open when the text is the point:
    // a new one, one that does not load, or a template still to be filled in.
    textPart.open = fresh || !row?.ok
      || (!row.enabled && presets.some((p) => p.name === name && p.enabled === false));

    editor.replaceChildren(...[head, ...facts,
      fresh ? null : el("div", { className: "row-actions" }, toggle, mindLink),
      textPart,
      fresh ? null : el("div", { className: "row-actions" },
        el("a", { className: "button button-quiet", href: `${blockUrl(name)}/export`,
          download: `${name}.zip`, textContent: "Download .zip" }),
        others.length ? el("span", { className: "inline-group" },
          el("span", { className: "mini-label", textContent: "copy to" }), target, copy) : null,
        remove)].filter(Boolean));
  }

  /** Bring what just happened into view: the library sits below her blocks. */
  const reveal = () => mine.scrollIntoView?.({ block: "start" });

  const add = (preset) => run(async () => {
    try {
      const res = await api(`${base}/install`, { method: "POST", body: { library: preset.name } });
      const todo = setup(preset);
      opened = "";
      await load(res.name);
      note.say(`Added “${preset.title || preset.name}”. ${todo.after}`, todo.before ? "warn" : "ok");
    } finally {
      reveal();
    }
  });

  const makeCharacter = (preset) => run(async () => {
    try {
      const res = await api(`/api/blocks/library/${enc(preset.name)}/character`,
        { method: "POST", body: { start: false } });
      note.say(`Made ${res.character.name}, a new character with “${preset.title || preset.name}”. `
        + "She is on the switchboard, not started yet.", "ok");
    } finally {
      reveal();
    }
  });

  /** A press that holds its button until the server has answered. */
  const once = (text, action, className) => {
    const node = button(text, async () => {
      node.disabled = true;
      try { await action(); } finally { node.disabled = false; }
    }, className);
    return node;
  };

  function presetCard(preset) {
    const title = preset.title || preset.name;
    const { lead, rest } = splitDescription(plain(preset.description, character.name));
    const { added, rival } = standing(preset, data.blocks);
    const { before } = setup(preset);
    const isOpen = opened === preset.name;
    const details = button(isOpen ? "Hide details" : "Details", () => {
      opened = isOpen ? "" : preset.name;
      drawShelf();
      shelf.querySelector(`[data-details="${preset.name}"]`)?.focus();
    });
    details.dataset.details = preset.name;
    details.setAttribute("aria-expanded", String(isOpen));
    details.setAttribute("aria-label", `${details.textContent}: ${title}`);
    const actions = added
      ? [button("Open", () => run(async () => { await open(preset.name); reveal(); }))]
      : preset.card
        ? [once("Make a new character", () => makeCharacter(preset), "button"),
          once(`Add to ${character.name} anyway`, () => add(preset), "button button-quiet")]
        : [once(`Add to ${character.name}`, () => add(preset), "button")];
    return el("article", { className: `block-card${isOpen ? " is-open" : ""}` },
      el("header", {}, el("h4", { textContent: title }),
        added ? el("span", { className: "block-added", textContent: "added" }) : null,
        el("code", { textContent: preset.name })),
      el("p", { textContent: isOpen && rest ? `${lead} ${rest}` : lead }),
      before && !added ? el("p", { className: "block-before", textContent: before }) : null,
      rival ? el("p", { className: "block-before", textContent: `${character.name} already has “${rival}”, `
        + "which also tracks where you two are. Only one of them can set that, so use one or the other." }) : null,
      isOpen ? explain(preset, character.name) : null,
      el("div", { className: "block-card-actions" }, ...actions, details));
  }

  function drawShelf() {
    shelf.replaceChildren(...groups(presets).map((g) => el("section", { className: "block-group" },
      el("h3", { textContent: g.title }),
      el("p", { textContent: g.text }),
      el("div", { className: "block-grid" }, ...g.presets.map(presetCard)))));
    if (!presets.length) {
      shelf.replaceChildren(el("p", { className: "placeholder", textContent: libraryNote }));
    }
  }
  let libraryNote = "loading…";

  const create = button("New block", () => {
    const name = nameBox.value.trim().toLowerCase();
    if (!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(name)) {
      note.say("a block name is lowercase letters, digits, - and _, starting with a letter or digit", "error");
      return;
    }
    if (data.blocks.some((b) => b.name === name)) {
      note.say(`${name} already exists — open it from the list`, "error");
      return;
    }
    note.say("");
    edit(name, { "BLOCK.md": blockTemplate(name) }, null, { fresh: true });
    reveal();
  });

  const importBlocks = button("Import .zip / .md", () => run(async () => {
    const files = await pickFiles({ accept: ".md,.zip,text/markdown,application/zip", multiple: true });
    if (!files.length) return;
    const form = new FormData();
    for (const file of files) form.append("files", file);
    form.append("overwrite", replace.checked ? "true" : "false");
    const res = await api(`${base}/import`, { method: "POST", form });
    const parts = [];
    if (res.imported.length) parts.push(`imported ${res.imported.join(", ")}`);
    if (res.skipped.length) parts.push(`skipped ${res.skipped.join(", ")} (already hers)`);
    for (const r of res.refused) parts.push(`${r.file}: ${r.reason}`);
    note.say(parts.join(" · ") || "nothing imported", res.refused.length ? "warn" : "ok");
    await load(res.imported[0] || current);
    reveal();
  }));

  const own = el("details", { className: "sec" },
    el("summary", { className: "sec-head" }, el("h2", { textContent: "Write, import or export" })),
    el("div", { className: "sec-body" },
      el("p", { className: "sec-text", textContent: "A block is a folder of text files, so you can "
        + "write your own or bring one from elsewhere. An export carries the design, never "
        + "where she is in it." }),
      el("div", { className: "row-actions" }, nameBox, create),
      el("div", { className: "row-actions" }, importBlocks,
        el("label", { className: "switch-label" }, replace,
          el("span", { textContent: "replace blocks with the same name" }))),
      el("div", { className: "row-actions" },
        el("a", { className: "button button-quiet", href: `${base}/export`,
          download: `${id}-blocks.zip`, textContent: "Export all (.zip)" }))));

  const mine = section(`${character.name}'s blocks`, [
    el("p", { className: "sec-text", textContent: "A block is a small job she runs on herself "
      + "between conversations. It looks back at what you two said, keeps track of one thing, "
      + "and changes only what it says it will." }),
    note.node, none, split,
  ]);
  mine.classList.add("block-hers");
  container.replaceChildren(mine,
    section("Block library", [shelf]),
    own);
  split.hidden = true;
  drawShelf();

  try {
    presets = (await api("/api/blocks/library")).blocks || [];
    libraryNote = "The library is empty.";
  } catch (error) {
    libraryNote = `Couldn't load the library: ${error.message}`;
  }
  drawShelf();
  try {
    await load();
  } catch (error) {
    showSplit(true);
    editor.replaceChildren(el("p", { className: "placeholder error", textContent: error.message }));
  }
}
