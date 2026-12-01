/* YuriCore in one click, at the top of the Models page (SPEC §11.3.4).
 *
 * YuriCore-9B is the model made for YuriOS. The model rows below this card can
 * already be pointed at it — provider GGUF, the repo, the quant — but that is
 * four fields and a choice of quant nobody should have to make blind. So the
 * card offers both published quants, says which one this machine's card should
 * run and why (the server works it out from the card and each file's real
 * size: yurios/models.py `yuricore_choices`), and one click puts both her
 * models on it, with the GGUF offload left to `auto`, and starts the download.
 * The rows below then show that download, as any saved GGUF does.
 */
import { api, button, el, section, status } from "./ui.js";

/** What a tile's button offers. "Selected" is what the .env holds, which a
 *  restart may still be waiting on; a selected quant not on disk yet offers
 *  its download, which is how a failed or interrupted one starts again. */
export function tileAction(choice, current) {
  const selected = current.chat === choice.id && current.utility === choice.id;
  if (!selected) return { label: `Use ${choice.quant}`, enabled: true };
  return choice.downloaded ? { label: "Selected", enabled: false }
    : { label: "Selected — download", enabled: true };
}

/** One quant's tile: what it is, what it costs, why it is or isn't the one. */
export function choiceTile(choice, { current, onPick }) {
  const action = tileAction(choice, current);
  const pick = button(action.label, () => onPick(choice),
    choice.recommended ? "button button-primary" : "button button-quiet");
  pick.disabled = !action.enabled;
  return el("div", { className: `yuricore-choice${choice.recommended ? " is-recommended" : ""}` },
    el("div", { className: "yuricore-choice-head" },
      el("strong", { textContent: choice.label }),
      choice.recommended ? el("span", { className: "yuricore-badge", textContent: "Recommended" }) : null),
    el("p", { className: "yuricore-why", textContent: choice.hardware }),
    el("p", { className: "yuricore-facts",
      textContent: `${choice.size} download${choice.downloaded ? " · already downloaded" : ""}`
        + ` · ${choice.needs} · ${choice.note}` }),
    pick);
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

export function gpuLine(gpu) {
  return gpu ? `This machine: ${gpu.name}, ${gpu.total_gb} GB of GPU memory.`
    : "No NVIDIA GPU found on this machine — YuriCore runs on the CPU (or Apple silicon).";
}

/** The card. `ctx.saved(line)` is told what was saved, so the page can redraw
 *  its rows from the server and keep the restart promise. */
export function yuricoreSection(ctx) {
  const body = el("div", { className: "yuricore" },
    el("p", { className: "yuricore-intro", textContent: "The model made for YuriOS: "
      + "fine-tuned on her own prompts, tools and background loops. One click sets "
      + "her reply voice and her utility model to it and starts the download." }));
  const line = el("p", { className: "yuricore-gpu", textContent: "Looking at this machine's GPU…" });
  const tiles = el("div", { className: "yuricore-choices" });
  const note = status();
  body.append(line, tiles, note.node);
  const card = section("YuriCore — one-click setup", body);
  card.classList.add("sec-yuricore");

  async function pick(choice) {
    const unsaved = ctx.unsaved();
    if (unsaved) {
      note.say(`Save or discard your ${unsaved} unsaved change${unsaved === 1 ? "" : "s"} first`
        + " — choosing YuriCore redraws this page.", "error");
      return;
    }
    const was = [...tiles.querySelectorAll("button")].map((b) => [b, b.disabled]);
    for (const [b] of was) b.disabled = true;
    note.say(`Saving ${choice.label}…`);
    try {
      const res = await api("/api/models/yuricore", { method: "POST", body: { quant: choice.quant } });
      await ctx.saved(pickedLine(choice, res), { restart: Boolean(res.restart_required) });
    } catch (error) {
      note.say(`Could not save ${choice.label}: ${error.message}`, "error");
      for (const [b, disabled] of was) b.disabled = disabled;    // a "Selected" stays shut
    }
  }

  api("/api/models/yuricore").then((offer) => {
    line.textContent = gpuLine(offer.gpu);
    const current = { chat: offer.chat_model, utility: offer.utility_model };
    tiles.replaceChildren(...offer.choices.map((c) => choiceTile(c, { current, onPick: pick })));
  }).catch((error) => {
    line.textContent = "";
    note.say(`YuriCore's choices are unavailable: ${error.message}`, "error");
  });
  return card;
}
