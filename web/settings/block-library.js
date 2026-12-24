/* What a block says about itself, in words (SPEC §11.4.5, §41.5).
 *
 * A preset's summary (`GET /api/blocks/library`) and an added block's `spec`
 * have the same shape, so one reading serves both: the library's cards and the
 * page of a block she already has. Everything here is derived from the block's
 * own declaration — a preset added to `yurios/blocks/library/` tomorrow gets a
 * card with nothing written here. No DOM: `blocks.js` draws what this decides.
 */

/** Template names as the reader's words: {{user}} is you, {{char}} is her. */
export function plain(text, name = "her") {
  return String(text || "")
    .replace(/\{\{user\}\}['’]s/g, "your").replace(/\{\{user\}\}/g, "you")
    .replace(/\{\{char\}\}/g, name)
    .replace(/\s+/g, " ").trim();
}

/** The description's first sentence, and whatever it says after that. */
export function splitDescription(text) {
  const all = String(text || "").trim();
  const at = all.search(/[.!?]\s/);
  return at < 0 ? { lead: all, rest: "" }
    : { lead: all.slice(0, at + 1), rest: all.slice(at + 1).trim() };
}

const CHANGES = {
  overlays: "Swaps in different persona text depending on where she is in it",
  phase: "Sets the line in her prompt that says where you two are",
  soul_proposals: "Suggests edits to her persona, which wait for your OK unless you say otherwise",
  tell: "May say a line to you about it",
  skills: "Can write herself a new skill",
  goals: "Can add to her own goals",
  research: "Can queue something to look up",
  notes: "Keeps private notes",
  state: "Keeps track of where things stand",
};

/** What it may touch, the weightiest first. */
export function changes(spec) {
  const writes = new Set(spec.writes || []);
  const out = Object.keys(CHANGES).filter((w) => writes.has(w)).map((w) => CHANGES[w]);
  if (spec.inject_label) out.push("Adds a short line to her prompt, so she knows it while you talk");
  return out;
}

const UNITS = { w: "week", d: "day", h: "hour", m: "minute" };
const span = (n, unit) => (n === "1" ? UNITS[unit] : `${n} ${UNITS[unit]}s`);

/** When it runs. */
export function when(spec) {
  const trigger = spec.trigger || "";
  if (!trigger || trigger === "by hand only") return "Only when you run it";
  let text = trigger.split(" · ").join(", ").replace(/\bevery (\d+)([wdhm])\b/g,
    (_, n, unit) => `every ${span(n, unit)}`);
  // counted in turns, a busy evening would read as a run every few minutes
  const gap = /^(\d+)([wdh])$/.exec(spec.min_gap || "");
  if (gap && /\bturns\b/.test(trigger)) text += `, at least ${gap[1]} ${UNITS[gap[2]]}${gap[1] === "1" ? "" : "s"} apart`;
  return text[0].toUpperCase() + text.slice(1);
}

/** The values she can be at: a `path` she moves along when gates stand between
 *  them, otherwise `options`. Null when the block has neither. */
export function steps(spec, name = "her") {
  const vars = spec.state || [];
  const v = vars.find((x) => x.name === (spec.gate_var || spec.overlays_by))
    || vars.find((x) => x.type === "stage") || vars.find((x) => x.type === "choice");
  if (!v?.values?.length) return null;
  return {
    variable: v.name,
    path: Object.keys(spec.gates || {}).length > 0,
    values: v.values.map((value) => ({
      value,
      label: value.replaceAll("-", " "),
      line: plain(v.lines?.[value], name).replace(/^[—–-]\s*/, ""),
      asks: (v.approve || []).includes(value),
      start: value === v.start,
    })),
  };
}

/** The choice a block offers, given one she has (`row`), or null when it is an
 *  arc or keeps no style. `held` is yours; otherwise she chooses, when the
 *  block runs on its own at all (`auto`). `because` is what moved her last. */
export function choice(row, name = "her") {
  const { spec, state = {} } = row || {};
  const arc = spec?.pick ? steps(spec, name) : null;
  if (!arc) return null;
  const now = state.values?.[arc.variable];
  const held = Boolean(row.owner?.hold);
  const last = (state.history || []).filter((h) => h.var === arc.variable).at(-1);
  return {
    variable: arc.variable,
    auto: Boolean(spec.trigger) && spec.trigger !== "by hand only",
    held,
    now,
    nowLabel: arc.values.find((v) => v.value === now)?.label || "",
    because: !held && last?.by === "run" && last.to === now ? last.evidence?.[0] || "" : "",
    values: arc.values.map((v) => ({ ...v, line: v.line
      || ((row.overlays || []).includes(v.value) ? "" : "Exactly as her persona is written.") })),
  };
}

const ownsPhase = (spec) => (spec?.writes || []).includes("phase");

/** Where a preset stands with this character: already hers, or in the way of
 *  one that is. Two blocks may both claim the phase line, and then only the
 *  higher priority writes it (§41.4), which looks like the other is broken. */
export function standing(preset, hers = []) {
  const mine = hers.find((row) => row.name === preset.name);
  const rival = !mine && ownsPhase(preset)
    ? hers.find((row) => row.enabled && ownsPhase(row.spec)) : null;
  return { added: Boolean(mine), rival: rival ? rival.spec.title || rival.name : "" };
}

/** What to know before adding it, and what is left to do once it is in. */
export function setup(preset) {
  if (preset.enabled === false) {
    return { before: "A template: it arrives switched off, for you to fill in.",
      after: "It is off until you fill it in: edit its text below, save, then switch it on." };
  }
  if (preset.trigger === "by hand only") {
    return preset.pick
      ? { before: "Does nothing until you choose a style for it.",
        after: "It does nothing yet: choose a style below." }
      : { before: "Does nothing until you run it on the mind page.",
        after: "It does nothing until you run it on the mind page." };
  }
  if (preset.pick) {
    return { before: "", after: "She chooses for herself from here. To choose for her, pick one below." };
  }
  if (preset.card) {
    return { before: "Written for a character of its own, who can start as a stranger.",
      after: "It was written for a character of its own, so check how she reads at each "
        + "stage with the preview on the mind page." };
  }
  return { before: "", after: "It is on, and needs nothing else from you." };
}

/** The library in the two kinds that matter when you are choosing. */
export function groups(presets) {
  const usable = presets.filter((p) => !p.error);
  return [
    { id: "identity", title: "Changes who she is",
      text: "These can alter her persona or how she sees the two of you. Adding one is your "
        + "OK for it to do that; anything marked “asks you first” still waits for you.",
      presets: usable.filter((p) => p.identity) },
    { id: "desk", title: "Notices and remembers",
      text: "These leave her persona as written. They watch for something and keep track of it.",
      presets: usable.filter((p) => !p.identity) },
  ].filter((g) => g.presets.length);
}
