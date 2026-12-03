import { api, button, confirmButton, download, el, pickFiles, readText, section, status } from "./ui.js";

function skillTemplate(name) {
  return `---
name: ${JSON.stringify(name)}
description: ""
author: you
enabled: true
---

`;
}

export async function renderSkills(container, character) {
  const endpoint = `/api/characters/${encodeURIComponent(character.id)}/skills`;
  const skillUrl = (name) => `${endpoint}/${encodeURIComponent(name)}`;
  const note = status();
  note.node.setAttribute("role", "status");
  const list = el("div", { className: "job-list" });
  const editor = el("div", { className: "job-editor" });
  const nameBox = el("input", { className: "set-input inline-input", placeholder: "tea-timer",
    maxLength: 49, spellcheck: false, autocomplete: "off" });
  let skills = [];
  let selected = "";

  async function run(action) {
    controls.disabled = true;
    note.say("");
    try {
      await action();
    } catch (error) {
      note.say(error.message, "error");
    } finally {
      controls.disabled = false;
    }
  }

  function drawList() {
    list.replaceChildren(...skills.map((skill) => {
      const item = button(skill.folder, () => run(() => open(skill)), "job-item");
      item.replaceChildren(
        el("span", { className: "job-name", textContent: skill.folder }),
        el("span", { className: "job-meta", textContent: [
          skill.enabled ? "" : "Disabled",
          skill.description || "Missing description",
        ].filter(Boolean).join(" · ") }));
      item.classList.toggle("on", skill.folder === selected);
      item.setAttribute("aria-pressed", String(skill.folder === selected));
      return item;
    }));
  }

  async function open(skill) {
    const { text } = await api(skillUrl(skill.folder));
    edit(skill, text);
  }

  async function load(preferred = selected) {
    ({ skills } = await api(endpoint));
    const skill = skills.find(({ folder }) => folder === preferred) || skills[0];
    if (skill) {
      drawList();
      await open(skill);
    } else {
      selected = "";
      drawList();
      editor.replaceChildren(el("p", { className: "placeholder", textContent: "No skills yet." }));
    }
  }

  function edit({ folder, files = [] }, text, create = false) {
    selected = create ? "" : folder;
    drawList();
    const box = el("textarea", { className: "set-input code-box job-box", rows: 20,
      ariaLabel: "SKILL.md", spellcheck: false, value: text });
    editor.replaceChildren(
      el("div", { className: "job-editor-head" },
        el("h3", { textContent: `${folder}/SKILL.md` })),
      box,
      files.length ? el("p", { className: "sec-text", textContent: `Supporting files: ${files.join(", ")}` }) : null,
      el("div", { className: "row-actions" },
        button(create ? "Create skill" : "Save skill", () => run(async () => {
          await api(skillUrl(folder), { method: "PUT", body: { text: box.value, create } });
          if (create) nameBox.value = "";
          await load(folder);
          note.say(`Saved ${folder}.`, "ok");
        }), "settings-save"),
        button("Load .md", async () => {
          const [file] = await pickFiles({ accept: ".md,text/markdown" });
          if (file) await run(async () => { box.value = await readText(file); });
        }),
        button("Download .md", () => download("SKILL.md", box.value, "text/markdown")),
        create ? null : confirmButton("Delete skill", "Delete folder and files?", () => run(async () => {
          await api(skillUrl(folder), { method: "DELETE" });
          await load("");
          note.say(`Deleted ${folder}.`, "ok");
        }))));
  }

  const controls = el("fieldset", { className: "skill-controls" },
    el("div", { className: "row-actions toolbar" },
      el("label", { className: "inline-group" },
        el("span", { className: "mini-label", textContent: "Skill folder" }), nameBox),
      button("New skill", () => {
        const folder = nameBox.value.trim();
        if (!/^[a-z0-9][a-z0-9-]{0,48}$/.test(folder)) {
          note.say("Use lowercase letters, digits and hyphens, starting with a letter or digit.", "error");
          return;
        }
        if (skills.some((skill) => skill.folder === folder)) {
          note.say(`${folder} already exists. Select it from the list to edit it.`, "error");
          return;
        }
        note.say("");
        edit({ folder }, skillTemplate(folder), true);
        editor.querySelector("textarea").focus();
      })),
    note.node,
    el("div", { className: "job-split" }, list, editor));
  container.replaceChildren(section("Skills", [
    el("p", { className: "sec-text" }, "Write when to use the skill in ",
      el("code", { textContent: "description" }), " and put the instructions below the YAML. Set ",
      el("code", { textContent: "enabled: false" }), " to hide a skill from the prompt catalog."),
    controls,
  ]));
  await run(load);
}
