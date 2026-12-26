/* Pictures → Checkpoints: Civitai and Hugging Face, for her local camera (SPEC §11.5).
 *
 * Her local camera reads one .safetensors file. This page is where that file
 * comes from: the most-downloaded checkpoints of every family the camera can
 * load, each saying whether this build will load it — and, where a version
 * comes as several files (fp16 and fp32, full and pruned), which one is the best
 * match, with the others a click away — a download that runs on
 * the server while you do something else, and the button that points
 * SELFIE_LOCAL_MODEL at the file once it has landed and its header checks out.
 * What is on the disk can come off it here too: every file has a Delete except
 * the one her camera is set to, which has Stop using.
 *
 * The decisions are checkpoint-list.js's; this draws them. The list is the
 * server's cache — opening the page costs nothing, and a missing or day-old list
 * is refreshed once, in the background of the visit. Progress is polled while
 * something downloads, and only then. The search box filters that list, and
 * asks both sites for what it doesn't carry — the answer joins the cache. Each
 * site is listed and searched on its own, so a slow one never holds the other up.
 */
import {
  CIVITAI, HUGGINGFACE, STATUS_LABELS, ago, asVariant, bytes, cardState, chosenVariant, count, diskLine,
  gatedNote, isModelLink, matchesQuery, needsLookUp, normalizeQuery, originOf, paidNote, percent, previews,
  progressLine, supportIssueUrl, unlistedFiles, variantLabel, variantsOf, visibleCards,
} from "./checkpoint-list.js";
import { api, button, confirmButton, el, section, status } from "./ui.js";

const FILTER_KEY = "yurios.checkpoints.filters";
const POLL_MS = 1000;
const LOOKUP_DELAY_MS = 700;   // a pause in typing before an unmatched search asks the sites
let visit = 0;                 // a newer visit retires the older one's poll

function loadFilters() {
  const usual = { family: "all", status: "all", nsfw: false, downloaded: false, origin: "all" };
  try {
    return { ...usual, ...JSON.parse(localStorage.getItem(FILTER_KEY) || "{}") };
  } catch (_) {
    return usual;
  }
}

function saveFilters(filters) {
  try { localStorage.setItem(FILTER_KEY, JSON.stringify(filters)); } catch (_) { /* private mode */ }
}

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** A row of buttons where exactly one is pressed: two choices side by side,
 *  never a checkbox somewhere else (the house rule for modes). */
function pills(choices, current, onPick) {
  return el("div", { className: "ck-pills", role: "group" }, ...choices.map(([value, label]) => {
    const b = el("button", { type: "button", className: "ck-pill", textContent: label });
    b.setAttribute("aria-pressed", String(value === current));
    b.addEventListener("click", () => onPick(value));
    return b;
  }));
}

function verdictChip(verdict) {
  if (!verdict) return null;
  const tone = { ok: "ok", warn: "warn", unsupported: "no" }[verdict.status] || "";
  const word = { ok: "Checked", warn: "Loads, with a caveat", unsupported: "Won't load" }[verdict.status];
  return el("span", { className: `ck-verdict ${tone}`, title: verdict.note,
    textContent: `${word} · ${verdict.note}` });
}

// A checkpoint edit patches just this file's two fields in the house profile.
// Show inherited text in full without freezing it into an override on Save.
export async function editCheckpointPrompts(file, note) {
  const path = "/api/house/checkpoints/prompts/" + encodeURIComponent(file);
  let data;
  try { data = await api(path); }
  catch (e) { note.say(e.message, "error"); return; }
  const dialog = el("dialog", { className: "ck-prompts" });
  dialog.setAttribute("aria-label", "Checkpoint prompts");
  const fields = {};
  const error = status();
  function input(key, title) {
    const { override, inherited } = data.fields[key];
    const box = el("textarea", { className: "set-input", rows: 3, spellcheck: false,
      value: override || inherited, placeholder: inherited });
    fields[key] = box;
    return el("label", {}, title, box,
      el("small", { textContent: "Default · " + (inherited || "none") }));
  }
  const save = button("Save prompts", async () => {
    save.disabled = true;
    const body = Object.fromEntries(Object.entries(fields).map(([key, box]) => {
      const text = box.value.trim();
      return [key, text === data.fields[key].inherited ? "" : text];
    }));
    try {
      await api(path, { method: "PUT", body });
      dialog.close();
      note.say("Saved for " + file + ". Applies on the next shot.");
    } catch (e) { error.say(e.message, "error"); }
    finally { save.disabled = false; }
  }, "settings-save");
  dialog.append(el("h2", { textContent: "Checkpoint prompts" }),
    el("code", { textContent: file }),
    el("p", { textContent: "Shared across characters unless overridden in Studio. "
      + "Quality stays with a requested style. The character adds a rating for each selfie." }),
    input("quality_positive", "Positive quality prompt"),
    input("base_negative", "Negative prompt"),
    el("p", { textContent: "Clear a field to inherit its default. Character and shot exclusions are added separately." }),
    error.node, el("div", { className: "ck-row" },
      button("Restore defaults", () => {
        for (const [key, box] of Object.entries(fields)) box.value = data.fields[key].inherited;
      }), button("Cancel", () => dialog.close()), save));
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  document.body.append(dialog);
  dialog.showModal();
}

export async function renderCheckpoints(container, ctx) {
  const mine = ++visit;
  const here = () => mine === visit && container.isConnected;
  container.replaceChildren(el("p", { className: "placeholder", textContent: "loading…" }));

  let data;
  try {
    data = await api("/api/house/checkpoints");
  } catch (error) {
    container.replaceChildren(el("p", { className: "placeholder error", textContent: error.message }));
    return;
  }
  const filters = loadFilters();
  const refreshing = new Set();         // the sources being listed right now
  const refreshErrors = new Map();      // source → why its last listing failed
  const labelOf = (source) => data.sources.find((s) => s.key === source)?.label || source;
  const sites = (keys) => keys.map(labelOf).join(" and ");
  let polling = false;

  const local = () => ({ files: data.local.files, partial: data.local.partial,
    downloads: data.downloads });
  const fileVerdict = (name) => data.local.files.find((f) => f.file === name);

  async function reload() {
    const fresh = await api("/api/house/checkpoints");
    if (!here()) return;
    data = fresh;
    draw();
  }

  // -- downloads ------------------------------------------------------------

  async function poll() {
    if (polling) return;
    polling = true;
    try {
      while (here() && data.downloads.some((d) => d.state === "queued" || d.state === "downloading")) {
        await pause(POLL_MS);
        if (!here()) return;
        const before = new Map(data.downloads.map((d) => [d.file, d.state]));
        const { downloads } = await api("/api/house/checkpoints/downloads");
        data.downloads = downloads;
        // a job that just finished has a file (and a verdict) the folder scan
        // should show: draw the whole page again; otherwise just the bars
        if (downloads.some((d) => before.get(d.file) !== d.state)) await reload();
        else for (const d of downloads) cardViews.get(d.version_id)?.refresh();
      }
    } catch (_) {
      /* the server went away (a restart) — the next visit starts over */
    } finally {
      polling = false;
    }
  }

  /** Download stays live with no key: the server is asked (a key saved in
   *  another tab counts), and its refusal lands on the card, with the key box
   *  brought into view — a button that swallows the press says nothing. */
  async function startDownload(view, note, go, mirror = false) {
    note.say("");
    try {
      const job = await api("/api/house/checkpoints/downloads", { method: "POST",
        body: { version_id: view.version_id, file: view.file, ...(mirror ? { mirror } : {}) } });
      data.downloads = [...data.downloads.filter((d) => d.file !== job.file), job];
      cardViews.get(view.version_id)?.refresh();
      poll();
    } catch (error) {
      note.say(error.message, "error");
      go.disabled = false;               // a refusal leaves the button to press again
      const origin = originOf(view);
      if (origin === CIVITAI ? !data.key_configured && !mirror : view.gated && !data.token_configured)
        showKeyBox(origin);
    }
  }

  const keyBoxes = {};           // source → its key's input, as last drawn

  function showKeyBox(source) {
    const box = keyBoxes[source];
    if (!box?.isConnected) return;
    box.scrollIntoView({ block: "center", behavior: "smooth" });
    box.focus({ preventScroll: true });
  }

  async function cancelDownload(view, note) {
    try {
      await api(`/api/house/checkpoints/downloads/${encodeURIComponent(view.file)}`, { method: "DELETE" });
    } catch (error) {
      note.say(error.message, "error");
    }
  }

  async function useFile(file, note) {
    try {
      const answer = await api("/api/house/checkpoints/use", { method: "POST", body: { file } });
      ctx.needsRestart(`Her camera set to ${answer.file}`);
      await reload();
    } catch (error) {
      note.say(error.message, "error");
    }
  }

  async function stopUsing(note) {
    try {
      await api("/api/house/checkpoints/use", { method: "POST", body: { file: null } });
      ctx.needsRestart("Her camera has no checkpoint");
      await reload();
    } catch (error) {
      note.say(error.message, "error");
    }
  }

  async function deleteFile(file, note) {
    try {
      const answer = await api(`/api/house/checkpoints/files/${encodeURIComponent(file)}`, { method: "DELETE" });
      if (answer.restart_required)
        ctx.needsRestart(`${file} deleted, but her camera reads it until a restart`);
      await reload();
    } catch (error) {
      note.say(error.message, "error");
    }
  }

  const deleteButton = (file, size, note) =>
    confirmButton("Delete", `Delete ${bytes(size)}?`, () => deleteFile(file, note));

  // -- one card ----------------------------------------------------------------

  const cardViews = new Map();
  const picked = new Map();      // version id → the file you chose on its card, this visit
  const unveiled = new Set();    // version ids whose unrated previews you asked to see

  /** What a card's foot offers for one of its files. `view` is the card as
   *  that file (asVariant). */
  function actions(card, view, note) {
    const state = cardState(view, local());
    const job = data.downloads.find((d) => d.file === view.file);
    if (card.status === "no") {
      return [el("p", { className: "ck-unsupported" }, "Not supported yet. ",
        el("a", { className: "text-link", href: supportIssueUrl(card), target: "_blank",
          rel: "noopener", textContent: "Request support on GitHub" }))];
    }
    if (state === "downloading") {
      const bar = el("div", { className: "ck-bar" }, el("i", { style: `width:${percent(job)}%` }));
      return [bar, el("div", { className: "ck-row" },
        el("span", { className: "ck-progress", textContent: job.state === "queued"
          ? "starting…" : progressLine(job) }),
        confirmButton("Cancel", "Cancel and delete?", () => cancelDownload(view, note)))];
    }
    if (state === "downloaded") {
      const found = fileVerdict(view.file);
      const using = data.current.file === view.file && data.current.in_folder;
      return [verdictChip(found), el("div", { className: "ck-row" },
        using ? el("span", { className: "ck-using", textContent: data.current.pending
          ? "Set for her camera · waits for a restart" : "Her camera uses this" })
          : button("Use for her camera", () => useFile(view.file, note), "settings-save"),
        button("Prompts", () => editCheckpointPrompts(view.file, note)),
        button("Ratings", () => editRatings(view.file, note)),
        using ? confirmButton("Stop using", "Stop using it?", () => stopUsing(note))
          : deleteButton(view.file, found?.size_bytes, note),
      )];
    }
    if (!view.variant.loads) {
      return [el("p", { className: "ck-unsupported", textContent: "This file won't load. "
        + "Pick another one above." })];
    }
    const go = button(state === "paused" ? "Resume download" : state === "failed" ? "Try again"
      : "Download", () => { go.disabled = true; startDownload(view, note, go); }, "settings-save");
    const said = state === "paused" ? `${bytes(data.local.partial[view.file])} already here`
      : state === "failed" ? job.error : bytes(view.size_bytes);
    const part = data.local.partial[view.file];
    const copy = view.variant.mirror;
    const from = copy ? button("Get it from Hugging Face instead", () => {
      from.disabled = true;
      startDownload(view, note, from, true);
    }, "ck-ask") : null;
    if (from) from.title = `The very same file, in ${copy.name}. No key needed.`;
    return [el("div", { className: "ck-row" },
      el("span", { className: `ck-progress${state === "failed" ? " error" : ""}`, textContent: said }),
      part != null ? deleteButton(view.file, part, note) : null, go), from];
  }

  /** The files of a version, side by side: the best match marked, each one
   *  saying whether it is here already. */
  function variantPills(card, chosen, onPick) {
    const variants = variantsOf(card);
    if (variants.length < 2) return null;
    return el("div", { className: "ck-pills ck-variants", role: "group", ariaLabel: "Files" },
      ...variants.map((v) => {
        const here = ["downloaded", "downloading", "paused"].includes(cardState(asVariant(card, v), local()));
        const b = el("button", { type: "button", className: `ck-pill${v.loads ? "" : " is-off"}`,
          title: [v.recommended ? "Best match" : "", v.note, v.file].filter(Boolean).join("\n") },
        variantLabel(v), v.recommended ? el("span", { className: "ck-best", textContent: " ★" }) : null,
        here ? el("span", { className: "ck-here", textContent: " ✓" }) : null);
        b.setAttribute("aria-pressed", String(v.file === chosen.file));
        b.addEventListener("click", () => onPick(v));
        return b;
      }));
  }

  /** A card's pictures, linking to its page. Unrated ones are blurred while
   *  NSFW is off, and the first press shows them instead of following the link. */
  function printsLink(card) {
    const shots = previews(card, filters.nsfw);
    const veiled = shots.some((s) => s.veiled) && !unveiled.has(card.version_id);
    const prints = el("div", { className: `ck-prints${shots.length === 1 ? " one" : ""}${veiled ? " is-veiled" : ""}` },
      ...(shots.length ? shots.map((s) => {
        const img = el("img", { src: s.url, alt: "", loading: "lazy",
          referrerPolicy: "no-referrer", decoding: "async" });
        img.addEventListener("error", () => {       // a picture that has gone is no preview
          const around = img.parentElement;
          img.remove();
          around?.classList.add("one");
          if (around && !around.querySelector("img"))
            around.replaceChildren(el("span", { textContent: "no preview" }));
        }, { once: true });
        return img;
      })
        // hidden, not missing: an SFW-flagged model's gallery can be all R and up
        : [el("span", { textContent: !filters.nsfw && card.images?.length ? "previews hidden"
          : "no preview" })]),
      veiled ? el("span", { className: "ck-veil", textContent: "Unrated preview · show" }) : null);
    const usual = `Open on ${labelOf(originOf(card))}`;
    const link = el("a", { href: card.url, target: "_blank", rel: "noopener", className: "ck-print-link",
      title: veiled ? "Show the preview" : usual }, prints);
    link.setAttribute("aria-label", veiled ? `Show the preview of ${card.name}` : `${card.name}: ${usual}`);
    if (veiled) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        unveiled.add(card.version_id);
        const shown = printsLink(card);
        link.replaceWith(shown);
        shown.focus({ preventScroll: true });
      }, { once: true });
    }
    return link;
  }

  function cardNode(card) {
    const note = status("ck-note-line");
    const foot = el("div", { className: "ck-actions" });
    const several = variantsOf(card).length > 1;
    const refresh = () => {
      const chosen = chosenVariant(card, local(), picked.get(card.version_id));
      const view = asVariant(card, chosen);
      foot.replaceChildren(...[
        variantPills(card, chosen, (v) => { picked.set(card.version_id, v.file); note.say(""); refresh(); }),
        several && chosen.note ? el("p", { className: `ck-variant-note${chosen.loads ? "" : " error"}`,
          textContent: chosen.note }) : null,
        el("code", { className: "ck-file", textContent: view.file, title: view.file }),
        ...actions(card, view, note), note.node].filter(Boolean));
    };
    refresh();
    cardViews.set(card.version_id, { refresh });
    const gated = gatedNote(card, data.token_configured);
    const tags = el("div", { className: "ck-tags" },
      el("span", { className: "ck-tag origin", textContent: labelOf(originOf(card)) }),
      el("span", { className: `ck-status s-${card.status}`, textContent: STATUS_LABELS[card.status] || card.status }),
      card.nsfw ? el("span", { className: "ck-tag nsfw", textContent: "NSFW" }) : null,
      paidNote(card) ? el("span", { className: "ck-tag paid", textContent: "paid" }) : null,
      card.source === "week" ? el("span", { className: "ck-tag", textContent: "this week" }) : null,
      card.source === "search" ? el("span", { className: "ck-tag", textContent: "from a search" }) : null,
      card.source === "link" ? el("span", { className: "ck-tag", textContent: "from your link" }) : null,
      card.gated ? el("span", { className: "ck-tag paid", textContent: "gated" }) : null,
      card.published ? el("span", { className: "ck-tag", textContent: card.published }) : null);
    return el("article", { className: `ck-card${card.status === "no" ? " is-unsupported" : ""}` },
      printsLink(card),
      el("div", { className: "ck-meta" },
        el("h3", { className: "ck-name" }, el("a", { href: card.url, target: "_blank",
          rel: "noopener", textContent: card.name })),
        el("div", { className: "ck-sub", textContent: [card.version, card.creator,
          card.copies ? `and ${card.copies} other upload${card.copies === 1 ? "" : "s"} of it` : ""]
          .filter(Boolean).join(" · ") }),
        tags,
        // with several files, each pill carries its own size and precision
        el("div", { className: "ck-stats", textContent: [`↓ ${count(card.downloads)}`,
          ...(several ? [] : [bytes(card.size_bytes), card.precision])].filter(Boolean).join(" · ") }),
        el("p", { className: "ck-note", textContent: card.note }),
        paidNote(card) ? el("p", { className: "ck-note paid", textContent: paidNote(card) }) : null,
        gated ? el("p", { className: "ck-note paid", textContent: gated }) : null,
        foot));
  }

  // -- the page ----------------------------------------------------------------

  function cameraSection() {
    const c = data.current;
    const note = status();
    const found = c.in_folder ? fileVerdict(c.file) : null;
    const body = c.file
      ? [el("p", { className: "sec-text" }, "Her camera reads ", el("code", { textContent: c.path }),
        c.pending ? " — saved, and waiting for a restart." : "."),
      found ? el("div", { className: "ck-inline" }, verdictChip(found)) : null,
      el("div", { className: "row-actions" },
        confirmButton("Stop using", "Stop using it?", () => stopUsing(note)))]
      : [el("p", { className: "sec-text", textContent: "No checkpoint is set. Download "
        + "one below, or pick one on this machine, then press Use." })];
    body.push(el("div", { className: "row-actions" },
      button("Default ratings", () => editRatings("", note)),
      c.file && button("Checkpoint ratings", () => editRatings(c.file, note)),
      data.hosted_model && button("Hosted model ratings", () => editRatings(data.hosted_model, note))),
    note.node);
    if (!["diffusers", "krea2", "anima"].includes(data.backend))
      body.push(el("p", { className: "sec-text warn", textContent: `Her camera is set to `
        + `${data.backend || "off"}. Choosing a checkpoint here switches it to the local renderer.` }));
    body.push(el("p", { className: "sec-text ck-folder" }, "Downloads go to ",
      el("code", { textContent: data.folder }), " — ",
      el("a", { className: "text-link", href: "#/pictures/SELFIE_CHECKPOINT_DIR",
        textContent: "change the folder" }), "."));
    return section("Her camera", [...body, el("div", { className: "ck-gap" })]);
  }

  const KEYS = {
    [CIVITAI]: { title: "Civitai API key", env: "CIVITAI_API_KEY", route: "/api/house/civitai-key",
      thing: "key", saved: () => data.key_configured,
      why: "Civitai wants a key to download most checkpoints. Make one under ",
      where: "Account settings → API keys", href: "https://civitai.com/user/account" },
    [HUGGINGFACE]: { title: "Hugging Face token", env: "HF_TOKEN", route: "/api/house/huggingface-token",
      thing: "token", saved: () => data.token_configured,
      why: "Optional: most Hugging Face checkpoints download without one. A gated model needs it, "
        + "and so does Krea 2, for its text encoder (after a restart). Make a read token under ",
      where: "Settings → Access Tokens", href: "https://huggingface.co/settings/tokens" },
  };

  function keySection(source) {
    const { title, env, route, thing, saved, why, where, href } = KEYS[source];
    const have = saved();
    const note = status();
    const box = el("input", { className: "set-input inline-input ck-key", type: "password",
      autocomplete: "off", spellcheck: false,
      placeholder: have ? `paste a new ${thing} to replace it` : `paste your ${title}` });
    box.setAttribute("aria-label", title);
    keyBoxes[source] = box;
    const save = button(have ? `Replace ${thing}` : `Save ${thing}`, async () => {
      save.disabled = true;
      try {
        await api(route, { method: "PUT", body: { key: box.value } });
        await reload();
        if (source === HUGGINGFACE) refresh(source);     // gated files it opens can be checked now
      } catch (error) {
        note.say(error.message, "error");
        save.disabled = false;
      }
    }, "settings-save");
    const remove = have ? confirmButton("Remove", `Remove the ${thing}?`, async () => {
      await api(route, { method: "PUT", body: { key: null } });
      await reload();
    }) : null;
    return section(title, [
      el("p", { className: "sec-text" }, have
        ? `Saved in .env as ${env}. Downloads use it; nothing waits for a restart${
          source === HUGGINGFACE ? " except Krea 2's text encoder" : ""}.` : why,
      have ? null : el("a", { className: "text-link", target: "_blank", rel: "noopener",
        href, textContent: where }),
      have ? null : `, paste it here, and it is saved to .env as ${env}.`),
      el("div", { className: "row-actions" }, box, save, remove),
      note.node,
    ], { count: have ? "saved" : source === HUGGINGFACE ? "optional" : "not set" });
  }

  function localSection() {
    const cards = data.catalog?.models || [];
    const rows = [...data.local.files].sort((a, b) => (b.file === data.current.file) - (a.file === data.current.file));
    const downloading = new Set(data.downloads.filter((d) => ["queued", "downloading"].includes(d.state))
      .map((d) => d.file));
    const partial = Object.entries(data.local.partial).filter(([file]) => !downloading.has(file));
    if (!rows.length && !partial.length) return null;
    const unlisted = new Set(unlistedFiles(rows, cards).map((f) => f.file));
    const note = status();
    const table = el("table", { className: "grid-table" },
      el("thead", {}, el("tr", {}, ...["File", "Checked", "Size", ""].map((h) => el("th", { textContent: h })))),
      el("tbody", {}, ...rows.map((f) => {
        const using = data.current.file === f.file && data.current.in_folder;
        return el("tr", {},
          el("td", { className: "mono" }, f.file, f.title || unlisted.has(f.file)
            ? el("div", { className: "muted", textContent: [f.title, unlisted.has(f.file)
              ? "not in the list below" : ""].filter(Boolean).join(" · ") }) : null),
          el("td", {}, verdictChip(f)),
          el("td", { className: "mono muted", textContent: bytes(f.size_bytes) }),
          el("td", {}, el("div", { className: "ck-row ck-file-actions" },
            f.status === "unsupported" ? null : button("Ratings", () => editRatings(f.file, note)),
            f.status === "unsupported" ? null : button("Prompts", () => editCheckpointPrompts(f.file, note)),
            ...(using
            ? [el("span", { className: "ck-using", textContent: "in use" }),
              confirmButton("Stop using", "Stop using it?", () => stopUsing(note))]
            : [f.status === "unsupported" ? null : button("Use", () => useFile(f.file, note)),
              deleteButton(f.file, f.size_bytes, note)]))));
      }), ...partial.map(([file, size]) => el("tr", {},
        el("td", { className: "mono" }, file),
        el("td", { className: "muted", textContent: "Unfinished download" }),
        el("td", { className: "mono muted", textContent: bytes(size) }),
        el("td", {}, el("div", { className: "ck-row ck-file-actions" }, deleteButton(file, size, note)))))));
    return section("On this machine", [table, note.node], { count: diskLine(data.local, data.free_bytes) });
  }

  // -- search ------------------------------------------------------------------
  // The box filters the cached list as you type. When nothing in it answers,
  // a pause asks both sites; Enter, or the link under the box, asks any time.
  // Whatever they find joins the cached list, so the next visit has it. A
  // Hugging Face address goes in the same box, and adds the model it names.

  let query = "";
  const searching = new Map();   // source → the search it is being asked right now
  let searchNotes = { query: "", said: new Map() };    // how the last one went, by source
  const asked = new Set();       // searches already sent this visit
  let lookTimer = 0;
  const searchBox = el("input", { className: "set-input ck-search", type: "search",
    autocomplete: "off", spellcheck: false,
    placeholder: "Search, or paste a Hugging Face link" });
  searchBox.setAttribute("aria-label", "Search checkpoints, or paste a Hugging Face link");
  searchBox.addEventListener("input", () => {
    query = searchBox.value;
    drawResults();
    clearTimeout(lookTimer);
    lookTimer = setTimeout(() => {
      if (!here()) return;
      if (isModelLink(query)) addLink(query);
      else if (needsLookUp(data.catalog?.models || [], query, asked)) lookUp(query);
    }, LOOKUP_DELAY_MS);
  });
  searchBox.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    clearTimeout(lookTimer);
    if (isModelLink(query)) addLink(query);
    else lookUp(query);
  });

  function say(q, source, text, tone = "") {
    if (searchNotes.query !== q) searchNotes = { query: q, said: new Map() };
    searchNotes.said.set(source, { text, tone });
  }

  function lookUp(text) {
    const q = normalizeQuery(text);
    if (q.length < 2) return;
    asked.add(q);
    for (const { key } of data.sources) if (searching.get(key) !== q) askSource(key, q);
  }

  async function askSource(source, q) {
    const site = labelOf(source);
    searching.set(source, q);
    drawResults();
    try {
      const answer = await api("/api/house/checkpoints/search", { method: "POST", body: { query: q, source } });
      if (!here()) return;
      data.catalog = answer.catalog;
      say(q, source, !answer.found ? `${site} has nothing matching “${q}”.`
        : `${site} found ${answer.found}: ${answer.added
          ? `${answer.added} new, now in the list` : "all already in the list"}.`);
    } catch (error) {
      say(q, source, `Couldn't search ${site}: ${error.message}`, "error");
    } finally {
      if (searching.get(source) === q) searching.delete(source);
      // the whole page: a new family may have joined the pills, and a file in
      // the folder may now be listed
      if (here()) draw();
    }
  }

  let linking = "";              // the address being looked at right now

  async function addLink(text) {
    const link = text.trim();
    const q = normalizeQuery(link);
    if (linking === q) return;
    linking = q;
    drawResults();
    try {
      const answer = await api("/api/house/checkpoints/link", { method: "POST", body: { link } });
      if (!here()) return;
      data.catalog = answer.catalog;
      if (normalizeQuery(query) === q) {         // still what is in the box: show the card
        query = searchBox.value = answer.name;
        asked.add(normalizeQuery(query));
        say(normalizeQuery(query), HUGGINGFACE, `Added ${answer.id} to the list.`);
      }
    } catch (error) {
      say(q, HUGGINGFACE, `Couldn't add that link: ${error.message}`, "error");
    } finally {
      linking = "";
      if (here()) draw();
    }
  }

  // -- the list ----------------------------------------------------------------

  let listNode = null;
  let resultsNode = null;
  let countNode = null;

  function listSection() {
    const catalog = data.catalog;
    const cards = catalog?.models || [];
    const families = ["all", ...data.families.filter((f) => cards.some((c) => c.family === f))];
    const set = (patch) => { Object.assign(filters, patch); saveFilters(filters); drawList(); };
    const refreshButton = button(refreshing.size ? "Refreshing…" : "Refresh list", () => refreshAll());
    refreshButton.disabled = refreshing.size > 0;
    const hiddenNsfw = filters.nsfw ? 0 : cards.filter((c) => c.nsfw).length;
    resultsNode = el("div", { className: "ck-results" });
    const failed = [...refreshErrors.values()];
    const node = section("Checkpoints to download", [
      el("div", { className: "ck-toolbar" },
        searchBox,
        pills([["all", "Both sites"], ...data.sources.map((s) => [s.key, s.label])],
          filters.origin, (origin) => set({ origin })),
        pills(families.map((f) => [f, f === "all" ? "All families" : f.replace("SDXL · ", "")]),
          filters.family, (family) => set({ family })),
        el("div", { className: "ck-toolbar-row" },
          pills([["all", "Any status"], ["usable", "Ready + Loads"], ["best", "Ready"]],
            filters.status, (s) => set({ status: s })),
          pills([[false, "SFW only"], [true, "Include NSFW"]], filters.nsfw, (nsfw) => set({ nsfw })),
          pills([[false, "Everything"], [true, "Downloaded"]], filters.downloaded,
            (downloaded) => set({ downloaded })))),
      refreshing.size && cards.length ? el("p", { className: "sec-text", textContent: listingLine() }) : null,
      failed.length && cards.length ? el("p", { className: "sec-text warn", textContent: failed.join(" ") }) : null,
      catalog?.errors?.length ? el("p", { className: "sec-text warn", textContent:
        `Some lists didn't load: ${catalog.errors.join("; ")}` }) : null,
      resultsNode,
      el("p", { className: "sec-text ck-legal" }, "From Civitai, per base model: the 16 most downloaded "
        + "of all time (60 for Krea 2, where most files are formats the camera can't read) and the 12 most "
        + "downloaded this week. From Hugging Face: the most downloaded and trending repos whose file is one "
        + "her camera loads, checked by reading its header; its previews carry no rating. Plus whatever a "
        + `search or a link found.${hiddenNsfw ? ` ${hiddenNsfw} NSFW models hidden.` : ""} Each model's own `
        + "licence applies."),
      el("div", { className: "ck-gap" }),
    ], { count: "…", actions: [refreshButton] });
    countNode = node.querySelector(".sec-count");
    drawResults();
    return node;
  }

  function listingLine() {
    return `Listing ${sites([...refreshing])}…${refreshing.has(HUGGINGFACE)
      ? " Hugging Face takes a minute the first time: each file is checked." : ""}`;
  }

  /** The cards, and the line under the search box: everything a keystroke
   *  changes, so typing never rebuilds the box it is typing into. */
  function drawResults() {
    if (!resultsNode) return;
    const catalog = data.catalog;
    const cards = catalog?.models || [];
    const q = normalizeQuery(query);
    const shown = visibleCards(cards, { ...filters, query: q }, local());
    const matched = q ? cards.filter((c) => matchesQuery(c, q)).length : 0;
    cardViews.clear();

    const groups = new Map();
    for (const card of shown) {
      if (!groups.has(card.family)) groups.set(card.family, []);
      groups.get(card.family).push(card);
    }
    const blocks = data.families.filter((f) => groups.has(f)).map((family) => el("div", { className: "ck-family" },
      el("h3", { className: "ck-family-head" }, family,
        el("span", { className: "sec-count", textContent: String(groups.get(family).length) })),
      el("div", { className: "ck-grid" }, ...groups.get(family).map(cardNode))));

    let line = null;
    const waiting = data.sources.map((x) => x.key).filter((key) => searching.get(key) === q);
    const link = isModelLink(query);
    if (q) {
      const said = searchNotes.query === q ? [...searchNotes.said.values()] : [];
      if (linking === q) said.push({ text: "Reading that model's page…", tone: "" });
      if (waiting.length) said.push({ text: `Searching ${sites(waiting)}…`, tone: "" });
      const hidden = matched - shown.length;
      const ask = waiting.length || linking === q ? null : link
        ? button("Add this model", () => addLink(query), "ck-ask")
        : button(`Search both sites for “${q}”`, () => lookUp(q), "ck-ask");
      line = el("p", { className: "sec-text ck-search-line" },
        ...said.map(({ text, tone }) => el("span", { className: tone, textContent: text })),
        hidden > 0 ? el("span", { className: "muted", textContent:
          `${hidden} more ${hidden === 1 ? "match is" : "match"} hidden by the filters.` }) : null,
        ask);
    }
    const failed = [...refreshErrors.values()].join(" ");
    const empty = !cards.length
      ? el("p", { className: failed ? "placeholder error" : "placeholder",
        textContent: refreshing.size ? listingLine() : failed || "No list yet." })
      : shown.length || link ? null
        : el("p", { className: "placeholder", textContent: q ? (matched ? "Every match is hidden by "
          + "the filters." : waiting.length ? "Nothing in the list yet — still asking…"
          : `Nothing in the list matches “${q}”.`)
          : filters.downloaded ? "None of the listed checkpoints is on this machine yet."
            : "Nothing matches these filters." });
    resultsNode.replaceChildren(...[line, empty, ...blocks].filter(Boolean));
    const meta = catalog?.fetched_at ? `fetched ${ago(catalog.fetched_at)}` : "not fetched yet";
    if (countNode) countNode.textContent = `${shown.length} of ${cards.length} · ${meta}`;
  }

  function drawList() {
    const typing = document.activeElement === searchBox;
    const next = listSection();
    if (listNode) listNode.replaceWith(next);
    listNode = next;
    if (typing) searchBox.focus({ preventScroll: true });
  }

  function draw() {
    const typing = document.activeElement === searchBox;
    listNode = listSection();
    container.replaceChildren(...[cameraSection(), keySection(CIVITAI), keySection(HUGGINGFACE),
      localSection(), listNode]
      .filter(Boolean));
    if (typing) searchBox.focus({ preventScroll: true });
  }

  const refreshAll = () => data.sources.forEach(({ key }) => refresh(key));

  /** List one site again. Each lands as it answers. */
  async function refresh(source) {
    if (refreshing.has(source)) return;
    refreshing.add(source);
    refreshErrors.delete(source);
    drawList();
    try {
      const catalog = await api(`/api/house/checkpoints/refresh?source=${source}`, { method: "POST" });
      if (!here()) return;
      data.catalog = catalog;
    } catch (error) {
      refreshErrors.set(source, `Couldn't list ${labelOf(source)}: ${error.message}.`);
    } finally {
      refreshing.delete(source);
      if (here()) draw();
    }
  }

  draw();
  for (const source of data.catalog?.stale_sources || data.sources.map((s) => s.key)) refresh(source);
  poll();
}

// Ratings are a complete vocabulary per model. Saving an unchanged inherited
// list must leave that model following future house changes.
export async function editRatings(model, note) {
  const path = "/api/house/selfie-ratings";
  let data;
  try { data = await api(path + "?model=" + encodeURIComponent(model)); }
  catch (e) { note.say(e.message, "error"); return; }
  const dialog = el("dialog", { className: "ck-prompts ck-ratings" });
  const title = model ? "Model ratings" : "Default ratings";
  dialog.setAttribute("aria-label", title);
  const error = status();
  const list = el("div");
  function add({ tag = "", meaning = "" } = {}) {
    const name = el("input", { className: "set-input", value: tag, maxLength: 80 });
    const definition = el("textarea", { className: "set-input", value: meaning,
      rows: 2, maxLength: 1200, placeholder: "When should the character choose this rating?" });
    const row = el("div", { className: "ck-rating" },
      el("label", {}, "Prompt tag", name), el("label", {}, "Meaning", definition),
      button("Remove", () => row.remove()));
    list.append(row);
    return name;
  }
  data.ratings.forEach(add);
  const save = button("Save ratings", async () => {
    const ratings = Array.from(list.children, row => {
      const [tag, meaning] = row.querySelectorAll("input,textarea");
      return { tag: tag.value.trim(), meaning: meaning.value.trim() };
    });
    const inherit = ratings.length === data.inherited.length && ratings.every((row, i) =>
      Object.keys(row).every(key => row[key] === data.inherited[i][key]));
    save.disabled = true;
    try {
      await api(path, { method: "PUT", body: { model, ratings: inherit ? null : ratings } });
      dialog.close();
      note.say("Ratings saved. Applies on the next shot.");
    } catch (e) { error.say(e.message, "error"); }
    finally { save.disabled = false; }
  }, "settings-save");
  dialog.append(el("h2", { textContent: title }),
    el("code", { textContent: (model || "All models without overrides") + " · " + data.source }),
    el("p", { textContent: "Describe each rating in your own words. The character’s chat model chooses one tag for the scene using these definitions. Only the tag goes into the image prompt." }),
    el("p", { textContent: "Custom definitions require a separate chat model call for automatic ratings. If the model cannot choose a valid tag, the shot continues without one." }),
    list, button("Add rating", () => add().focus()), error.node,
    el("div", { className: "ck-row" },
      button(model ? "Use default ratings" : "Restore built-in ratings", () => {
        list.replaceChildren();
        data.inherited.forEach(add);
      }),
      button("Cancel", () => dialog.close()), save));
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  document.body.append(dialog);
  dialog.showModal();
}
