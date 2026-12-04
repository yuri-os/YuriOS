/* Her blocks, as files you own (SPEC §11.4.5, §41.5).
 *
 * Mirrors Night jobs one for one — list, new, edit, delete, export one or
 * all, import, copy to another character — over the house's routes, so it
 * works with her stopped. Two things are this tab's own:
 *
 *  - From library: the presets that ship. Adding one is the consent (§41.5):
 *    a preset that changes who she is runs inside its declared writes from
 *    then on, so the list says which ones do before you press anything.
 *  - The owner switches. A block's file can ask for neither; only you, here,
 *    can let its soul proposals apply without asking, or let the chat's panel
 *    show where she is in it. They live in her state, which no card carries.
 *
 * Running a block, setting its state and the preview are the mind page's
 * (Blocks section), which this tab links to rather than duplicates.
 */
import { api, button, confirmButton, el, pickFiles, section, status } from "./ui.js";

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
  const library = el("select", { className: "set-input inline-select", ariaLabel: "Library preset" });
  let data = { blocks: [], running: false };
  let presets = [];
  let current = "";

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
    const parts = [row.author, row.identity ? "changes who she is" : "desk"];
    if (!row.enabled) parts.push("off");
    if (row.state?.pending) parts.push(`waiting for your OK: ${row.state.pending.to}`);
    const v = row.spec?.gate_var || row.spec?.overlays_by;
    if (v && row.enabled) parts.push(String(row.state?.values?.[v] ?? ""));
    return parts.filter(Boolean).join(" · ");
  }

  function drawList() {
    list.replaceChildren(...data.blocks.map((row) => {
      const item = el("button", { type: "button", className: "job-item" },
        el("span", { className: "job-name", textContent: row.name }),
        el("span", { className: "job-meta", textContent: meta(row) }));
      item.classList.toggle("on", row.name === current);
      item.setAttribute("aria-pressed", String(row.name === current));
      item.addEventListener("click", () => run(() => open(row.name)));
      return item;
    }));
  }

  async function load(select = current) {
    data = await api(base);
    drawList();
    const row = data.blocks.find((b) => b.name === select) || data.blocks[0];
    if (row) await open(row.name);
    else {
      current = "";
      editor.replaceChildren(el("p", { className: "placeholder", textContent:
        "No blocks yet. Add one from the library, start a new one, or import a .zip." }));
    }
  }

  async function open(name) {
    const res = await api(blockUrl(name));
    edit(name, res.files || {}, res.row || data.blocks.find((b) => b.name === name));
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
      el("h3", { textContent: `${name}/` }),
      fresh ? el("span", { className: "sec-count", textContent: "not saved yet" }) : null,
      row && !fresh ? el("span", { className: "sec-count", textContent:
        `${row.spec?.trigger || ""} · writes ${(row.writes_words || []).join(", ")}` }) : null);

    const facts = [];
    if (row && !row.ok) {
      facts.push(el("p", { className: "sec-status error", textContent: row.error }));
    }
    if (row?.ok && !fresh) {
      if (row.identity) {
        facts.push(el("p", { className: "sec-text", textContent: row.author === "card"
          ? "This block came with her card and changes who she is over time. It arrived "
            + "switched off: switching it on is your yes."
          : "This block changes who she is over time (persona overlays, her phase line or "
            + "soul proposals). Adding it was the consent; a stage that waits for you still asks." }));
      }
      if (row.state?.pending) {
        facts.push(el("p", { className: "sec-status warn", textContent:
          `She thinks she has reached ${row.state.pending.to}. It waits for you — answer it in `
          + "the chat's inner-life panel or on the mind page." }));
      }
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
      href: `/characters/${enc(id)}/mind#/blocks`, textContent: "Run, preview or set its state on the mind page" }) : null;

    editor.replaceChildren(head, ...facts,
      el("div", { className: "row-actions" }, pick, overlayPick, addOverlay),
      box,
      el("div", { className: "row-actions" }, save, toggle, removeFile,
        fresh ? null : el("a", { className: "button button-quiet", href: `${blockUrl(name)}/export`,
          download: `${name}.zip`, textContent: "Download .zip" }),
        others.length && !fresh ? el("span", { className: "inline-group" },
          el("span", { className: "mini-label", textContent: "copy to" }), target, copy) : null,
        remove),
      mindLink);
  }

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
  });

  const addPreset = button("Add from library", () => run(async () => {
    const preset = library.value;
    if (!preset) throw new Error("choose a preset");
    const res = await api(`${base}/install`, { method: "POST", body: { library: preset } });
    // A preset that ships its own soul (slow-burn) was written against that
    // soul: a stage-neutral one that can start at stranger. Laid over a card
    // whose constitution is already devoted, it fights the card (§41.4) — so
    // say so, rather than let the arc read as broken.
    const ownSoul = presets.find((p) => p.name === preset)?.card;
    note.say(ownSoul
      ? `Added ${res.name}. It was written for a soul of its own — check her at each stage `
        + "on the mind page (Preview her), or make a character from it on the switchboard."
      : `Added ${res.name} from the library — on, and hers from now.`, ownSoul ? "warn" : "ok");
    await load(res.name);
  }));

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
  }));

  container.replaceChildren(section("Her blocks", [
    el("p", { className: "sec-text", textContent: "A block is a small rule-bound job she "
      + "runs on herself: it watches something, keeps state, and may change a declared set of "
      + "things because of it — how close you two are, the weather between you, a habit worth "
      + "a skill. Each one is a folder in her Vault: BLOCK.md (frontmatter over the prompt it "
      + "runs) and overlays/<value>.md for the sections of her soul that change at that value. "
      + "Export carries the design, never where she is in it." }),
    el("div", { className: "row-actions toolbar" },
      nameBox, create, library, addPreset, importBlocks,
      el("label", { className: "switch-label" }, replace,
        el("span", { textContent: "imports replace blocks with the same name" })),
      el("a", { className: "button button-quiet", href: `${base}/export`,
        download: `${id}-blocks.zip`, textContent: "Export all (.zip)" })),
    note.node,
    el("div", { className: "job-split" }, list, editor),
  ]));

  try {
    presets = (await api("/api/blocks/library")).blocks || [];
  } catch {
    presets = [];
  }
  library.replaceChildren(el("option", { value: "", textContent: "library…" }),
    ...presets.filter((p) => !p.error).map((p) => el("option", { value: p.name,
      textContent: `${p.title || p.name}${p.identity ? " — changes who she is" : ""}`
        + (p.card ? " (ships its own soul)" : "") })));
  try {
    await load();
  } catch (error) {
    editor.replaceChildren(el("p", { className: "placeholder error", textContent: error.message }));
  }
}
