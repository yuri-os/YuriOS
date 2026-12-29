/* YuriCore in one click, at the top of the Models page (SPEC §11.3.4).
 *
 * YuriCore-9B is the model made for YuriOS. The model rows below this card can
 * already be pointed at it — provider GGUF, the repo, the quant — but that is
 * four fields and a choice of quant nobody should have to make blind. So the
 * card offers both published quants, says which one this machine's card should
 * run and why (the server works it out from the card and each file's real
 * size: yurios/models.py `yuricore_choices`), and one click puts both her
 * models on it, with the GGUF offload left to `auto`, and starts the download.
 *
 * Each quant is one button, the whole tile. "Recommended" is a word on it and
 * nothing more: only the quant both her models are on is drawn as chosen, and
 * the line above the tiles names what each of them is on now.
 */
import { api, button, el, section, status } from "./ui.js";
import { interruptionNote, spaceNote } from "../shared/model-space.js";

/** The two rows a pick writes over, saved or not. */
const PICKED = ["CHAT_MODEL", "UTILITY_MODEL"];
const POLL_MS = 2000;

/** What a tile says it is, or what pressing it does. `selected` is what the
 *  .env holds, which a restart may still be waiting on; a selected quant not
 *  on disk offers its download, which is how a failed or interrupted one
 *  starts again. */
export function tileAction(choice, current) {
  const chat = current.chat === choice.id;
  const utility = current.utility === choice.id;
  if (choice.reuse) return { label: `Reuse from ${choice.reuse.source} for chat and utility`,
    selected: chat && utility, enabled: true };
  if (chat && utility) {
    const on = "Selected for chat and utility";
    if (choice.download) return { label: `${on} — ${choice.download.detail}`, selected: true, enabled: false };
    return choice.downloaded ? { label: on, selected: true, enabled: false }
      : { label: `${on} — not downloaded yet. Click to download`, selected: true, enabled: true };
  }
  const only = chat ? "Only her chat model is on this. " : utility ? "Only her utility model is on this. " : "";
  return { label: `${only}Click to use for chat and utility`, selected: false, enabled: true };
}

/** One quant's tile: what it is, what it costs, why it is or isn't the one.
 *  aria-disabled, not disabled: the tile in use keeps its focus and its words. */
export function choiceTile(choice, { current, onPick, space }) {
  const cached = space?.required_bytes?.[choice.id] === 0;
  const action = tileAction(choice, current);
  if (cached && !choice.downloaded && !choice.download && !choice.reuse) {
    action.label = "Check and use the cached file for chat and utility";
  }
  const estimate = choice.download || choice.downloaded ? "" : choice.reuse
    ? "No extra download space needed." : spaceNote(space, choice.id);
  const tile = el("button", { type: "button",
    className: `yuricore-choice${action.selected ? " is-selected" : ""}` },
  el("span", { className: "yuricore-choice-head" },
    el("i", { className: "yuricore-dot", ariaHidden: "true" }),
    el("strong", { textContent: choice.label }),
    choice.recommended ? el("span", { className: "yuricore-badge",
      textContent: "Recommended for this machine" }) : null),
  el("span", { className: "yuricore-why", textContent: choice.hardware }),
  el("span", { className: "yuricore-facts",
    textContent: (choice.reuse ? `${choice.size} · shared on this computer`
      : `${choice.size} ${choice.downloaded || cached ? "· already downloaded" : "download"}`)
      + ` · ${choice.needs} · ${choice.note}` }),
  estimate ? el("span", { className: "yuricore-why", textContent: estimate }) : null,
  el("span", { className: "yuricore-action", textContent: action.label }));
  tile.dataset.quant = choice.quant;
  tile.setAttribute("aria-pressed", String(action.selected));
  tile.setAttribute("aria-disabled", String(!action.enabled));
  tile.addEventListener("click", () => {
    if (tile.getAttribute("aria-disabled") !== "true") onPick(choice, tile);
  });
  return tile;
}

/** What her two models are on now, in words. */
export function nowLine(offer) {
  const name = (id) => offer.choices.find((c) => c.id === id)?.label
    || (!id || String(id).toUpperCase() === "NONE" ? "none chosen" : id);
  const chat = name(offer.chat_model);
  const utility = name(offer.utility_model);
  return (chat === utility ? `Chat and utility model: ${chat}.`
    : `Chat model: ${chat}. Utility model: ${utility}.`)
    + (offer.restart_pending ? " Saved — takes effect when YuriOS restarts." : "");
}

/** What the page says after a click, from what the server did. */
export function pickedLine(choice, res) {
  const going = (res.downloads || []).find((d) => d.model === res.model);
  let after = "";
  if (going && ["starting", "downloading", "checking"].includes(going.state)) after = " — downloading now";
  else if (going && going.state === "failed") after = ` — ${going.detail || going.error || "its download failed"}`;
  return (res.restart_required ? `Saved ${choice.label} for both her models`
    : `${choice.label} is already selected`) + after;
}

export function gpuLine(gpu, apple = false) {
  if (gpu) return `This machine: ${gpu.name}, ${gpu.total_gb} GB of GPU memory.`;
  return apple ? "This machine: a Mac with Apple silicon. YuriCore runs on its GPU."
    : "No NVIDIA GPU found on this machine — YuriCore runs on the CPU.";
}

/** The card. `ctx.saved(line)` is told what was saved, so the page can redraw
 *  its rows from the server and keep the restart promise. */
export function yuricoreSection(ctx) {
  const line = el("p", { className: "yuricore-gpu", textContent: "Looking at this machine's GPU…" });
  const now = el("p", { className: "yuricore-now" });
  const tiles = el("div", { className: "yuricore-choices" });
  const separate = el("div", { className: "model-actions", hidden: true });
  const note = status();
  const body = el("div", { className: "yuricore" },
    el("p", { className: "yuricore-intro", textContent: "The model made for YuriOS: "
      + "fine-tuned on her own prompts, tools and background loops. Click one to make it "
      + "both her chat model and her utility model. The choice saves immediately. "
      + "Reusing a file shares disk space and keeps conversations separate. " + interruptionNote }),
    line, now, tiles, separate, note.node);
  const card = section("YuriCore — one-click setup", body);
  card.classList.add("sec-yuricore");
  let busy = false;

  async function pick(choice, tile) {
    if (busy) return;
    // The rows a pick replaces are no reason to refuse it; any other edit
    // would be lost when the page is redrawn.
    const unsaved = ctx.unsaved(PICKED);
    if (unsaved) {
      note.say(`Save or discard your ${unsaved} other unsaved change${unsaved === 1 ? "" : "s"} first`
        + " — choosing YuriCore redraws this page.", "error");
      return;
    }
    busy = true;
    const action = tile.querySelector(".yuricore-action");
    const said = action.textContent;
    tiles.setAttribute("aria-busy", "true");
    action.textContent = "Saving…";
    note.say("");
    try {
      const res = await api("/api/models/yuricore", { method: "POST",
        body: { quant: choice.quant, reuse_id: choice.reuse?.id } });
      await ctx.saved(pickedLine(choice, res), { restart: Boolean(res.restart_required) });
    } catch (error) {
      note.say(`Could not save ${choice.label}: ${error.message}`, "error");
      action.textContent = said;
    } finally {
      busy = false;
      tiles.removeAttribute("aria-busy");
    }
  }

  let polling = false;
  let timer, revision = 0;

  function schedule() {
    timer = setTimeout(() => { if (card.isConnected) refresh(); }, POLL_MS);
  }

  async function refresh() {
    // A library change can request a refresh while a poll is still in flight.
    clearTimeout(timer);
    const request = ++revision;
    let offer;
    try {
      offer = await api("/api/models/yuricore");
      if (request !== revision) return;
      if (busy) return schedule();                  // keep the saving button in place
      if (!Array.isArray(offer?.choices)) throw new Error("Missing model choices.");
      draw(offer);
    } catch (error) {
      if (request !== revision) return;
      const temporary = !error.status || error.status >= 500 || [408, 429].includes(error.status);
      if (polling && offer === undefined && temporary) {
        schedule();
        return;
      }
      polling = false;
      line.textContent = "";
      note.say(`YuriCore's choices are unavailable: ${error.message}`, "error");
    }
  }

  function draw(offer) {
    line.textContent = gpuLine(offer.gpu, offer.apple_silicon);
    now.textContent = nowLine(offer);
    const current = { chat: offer.chat_model, utility: offer.utility_model };
    // A click saves at once, so a tile stays where it is when the badge moves.
    const shown = [...tiles.children].map((t) => t.dataset.quant);
    const place = (c) => { const at = shown.indexOf(c.quant); return at < 0 ? shown.length : at; };
    const choices = [...offer.choices].sort((a, b) => place(a) - place(b));
    const focused = [tiles, separate].find(group => group.contains(document.activeElement));
    const held = focused && document.activeElement.dataset.quant;
    tiles.replaceChildren(...choices.map((c) => choiceTile(c, { current, onPick: pick, space: offer.space })));
    const found = choices.filter(c => c.reuse);
    separate.hidden = !found.length;
    separate.replaceChildren(...found.map(c => {
      const copy = button([`Download a separate copy of ${c.label} (${c.size})`,
        spaceNote(offer.space, c.id)].filter(Boolean).join(" · "),
        () => pick({ ...c, reuse: null }, tiles.querySelector(`[data-quant="${c.quant}"]`)));
      copy.dataset.quant = c.quant;
      return copy;
    }));
    if (held) focused.querySelector(`[data-quant="${held}"]`)?.focus();
    // a transfer moves, and a card still being tried gets its answer
    polling = offer.checking || choices.some(c => c.download);
    if (polling) schedule();
  }

  card.addEventListener("refresh", refresh);
  refresh();
  return card;
}
