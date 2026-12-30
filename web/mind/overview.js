/* The overview: one page of what is happening with her (SPEC §24.5).
 *
 * It is read top to bottom in the order you would ask: what is she doing, does
 * anything need me, how much of today is spent, what did the day look like, and
 * what did she do in it. Every part links into the section that answers the
 * next question, so nothing here tries to be complete.
 *
 * Three sources, and the difference matters when she is stopped:
 *   - `/debug/day` is the digest, built off disk from the graph the Timeline
 *     draws. It answers whether or not she is running.
 *   - `/debug/overview` is the log manifest and the live context meter.
 *   - `/api/mind` is her running mind: the next heartbeat and the night's
 *     roster. It 503s when she is stopped, which is an answer and not an error.
 *
 * What it draws with is handed over by mind.js (the `kit`), for blocks.js's
 * reason: importing mind.js would boot the page a second time.
 */
import { element, errorMessage } from "../shared/dom.js";
import { compact, thinking } from "../shared/thinking.js";
import { ApiError, budgetApi, debugApi, mindApi } from "./api.js";
import { cacheRate } from "./prompt-cache.js";

export const RANGES = Object.freeze([[24, "24 hours"], [72, "3 days"], [168, "7 days"]]);

const STATES = Object.freeze({
  ENGAGED: ["Engaged", "in conversation with you"],
  IDLE: ["Idle", "awake, with nobody talking to her"],
  DORMANT: ["Dormant", "drifted down to a slow heartbeat"],
  DREAM: ["Dreaming", "doing the night's work"],
  OFF: ["No heartbeat", "nothing was recorded: stopped, or the machine was asleep"],
});
const REASONS = Object.freeze({
  user_turn: "you wrote to her", engaged_timeout: "the conversation went quiet",
  idle_timeout: "a long quiet", dream_window: "her night began", dream_done: "the night's work was done",
});

/* The day's rows, top to bottom: the two of you, then her, then what it took. */
export const LANES = Object.freeze([
  ["heard", "You wrote"], ["replied", "She replied"], ["first", "She wrote first"],
  ["decisions", "Decisions"], ["models", "Model calls"], ["hands", "Tool calls"], ["photos", "Photos"],
]);

const ACTS = Object.freeze({
  talk: "Talk", reach: "Reached out", goal: "Goal work", free: "Free time", dream: "Dream",
  block: "Block", murmur: "Murmur", quiet: "Held back", upkeep: "Upkeep",
});
const SPEND = Object.freeze({
  chat_turn: "Talking with you", compose: "Writing to you first", greeting: "Greetings",
  muse: "Free time", goal_work: "Goal work", dream: "Dreaming", block: "Blocks",
  ambient: "Murmurs", utility: "Remembering",
});

/* Kept across redraws: a live refresh must not fold what you opened. */
const open = { table: false, records: false };
/* What the one-second clock reads. Null when nothing is counting. */
let beat = null;
let timer = 0;
let focusNext = "";

// ------------------------------------------------------------------ small pieces

const plural = (n, noun) => `${Number(n).toLocaleString()} ${noun}${n === 1 ? "" : "s"}`;
const hm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const sentence = (text) => (text ? text[0].toUpperCase() + text.slice(1) : "");
/* What the chip beside a row already says, her trace says again. */
const plain = (text) => sentence((text || "").replace(/^(DREAM — |free time: )/, ""));
const story = (id) => `#/stories?sel=${encodeURIComponent(id)}`;

/** "17:04" today, "Fri 17:04" this week. */
export function at(t, now = Date.now() / 1000) {
  const same = new Date(t * 1000).toDateString() === new Date(now * 1000).toDateString();
  return same ? hm(t) : `${new Date(t * 1000).toLocaleDateString([], { weekday: "short" })} ${hm(t)}`;
}

/** "3 h 10 min", for a length of time rather than a moment. */
export function lasting(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return "under a minute";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 && hours < 10 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
}

/** An appraisal names itself `kind:subject`; the page wants the subject. */
export function candidate(what = "") {
  const cut = what.indexOf(":");
  if (cut < 0) return { kind: "", text: { muse: "Free time", self_talk: "A murmur to herself",
    dream: "The night's work", promise_review: "Checking her promises" }[what] || what };
  return { kind: what.slice(0, cut), text: sentence(what.slice(cut + 1)) };
}

function link(text, href, className = "ov-more") {
  return element("a", { className, text, attrs: { href } });
}

function card(title, body, more, className = "") {
  return element("section", { className: `panel ov-card ${className}`.trim() },
    element("div", { className: "panel-head" }, element("h2", { text: title }), more || null),
    element("div", { className: "panel-body" }, body));
}

function bar(value, max, tone = "") {
  const node = element("span", { className: `meter ${tone}`.trim() }, element("i"));
  node.firstChild.style.width = `${max && value ? Math.min(100, Math.max(2, (value / max) * 100)) : 0}%`;
  return node;
}

// ----------------------------------------------------------------------- now

function heartbeatLine() {
  if (!beat) return "";
  const left = Math.round(beat.next - Date.now() / 1000);
  if (left > 0) return `Next heartbeat in ${left < 90 ? `${left} s` : lasting(left)}`;
  return left > -5 ? "Heartbeat due now" : "Working on this heartbeat";
}

function nowCard(day, live, kit) {
  const now = day.until;
  const name = day.running ? day.state.state : "STOPPED";
  const [word, gloss] = name === "STOPPED"
    ? ["Stopped", "her mind is not running; this is what she left on disk"]
    : STATES[name] || [name || "Never run", ""];
  const why = REASONS[day.state.reason] || (day.state.reason || "").replaceAll("_", " ");

  const facts = element("div", { className: "ov-facts" });
  if (day.running && day.state.since) {
    facts.append(element("span", { text: `Since ${at(day.state.since, now)}${why ? `, when ${why}` : ""}` }));
  }
  if (!day.running && day.state.last_tick) {
    facts.append(element("span", { text: `Last heartbeat ${kit.relative(day.state.last_tick)}` }));
  }
  if (live?.next_tick_at) {
    beat = { next: live.next_tick_at, cadence: live.cadence_s };
    facts.append(element("span", { className: "ov-beat", text: heartbeatLine() }));
  }

  const did = day.acts.find((row) => row.kind !== "talk" && !["murmur", "quiet"].includes(row.kind));
  const said = (who, line) => line && element("div", { className: "ov-said" },
    element("span", { className: "ov-said-who", text: `${who}, ${kit.relative(line.t)}` }),
    element("p", { text: line.text || "(no words)" }));

  const node = element("section", { className: "panel ov-now" },
    element("div", { className: "ov-state" },
      element("i", { className: "ov-lamp", attrs: { "aria-hidden": "true" } }),
      element("div", {},
        element("strong", { text: word }),
        element("span", { text: gloss }))),
    facts,
    did ? element("a", { className: "ov-last", attrs: { href: story(did.id) } },
      element("span", { className: "ov-said-who", text: `Last thing she did, ${kit.relative(did.t)}` }),
      element("p", { text: plain(did.text ? `${did.title}: ${did.text}` : did.title) })) : null,
    element("div", { className: "ov-lines" }, said("You", day.said.you), said(day.name, day.said.her)));
  node.style.setProperty("--state-color", kit.stateColor(name));
  return node;
}

function attentionCard(day, rangeName) {
  const asks = day.attention.filter((item) => item.tone === "ask");
  const list = [...asks, ...day.attention.filter((item) => item.tone !== "ask")];
  const body = list.length
    ? element("div", { className: "ov-asks" }, ...list.map((item) =>
      element("a", { className: `ov-ask ${item.tone}`, attrs: { href: item.href } },
        element("span", { className: "ov-ask-tag", text: item.tone === "ask" ? "Your call" : "Look" }),
        element("span", { className: "ov-ask-copy" },
          element("b", { text: item.title }),
          item.detail ? element("small", { text: item.detail }) : null))))
    : element("p", { className: "ov-clear", text:
      `Nothing is waiting on you, and nothing went wrong in the last ${rangeName}.` });
  return card(asks.length ? "Waiting on you" : "Needs a look", body);
}

// ---------------------------------------------------------------- today's limits

function limitTile(label, used, cap, note, extra) {
  const share = cap ? used / cap : 0;
  const tone = share >= 1 ? "bad" : share >= 0.8 ? "warn" : "";
  return element("div", { className: "tile ov-limit" },
    element("div", { className: "ov-label", text: label }),
    element("div", { className: "ov-value" },
      element("b", { text: used == null ? "—" : Number(used).toLocaleString() }),
      cap ? element("span", { text: ` of ${Number(cap).toLocaleString()}` }) : null),
    cap ? bar(used || 0, cap, tone) : null,
    element("div", { className: "tile-sub", text: share >= 1 ? `At the limit. ${note}` : note }),
    extra || null);
}

/** The one control on this page: zeroing today's ledger (§17.3). It needs the
 *  running governor, so with her stopped the button is there but off. */
function resetButton(day, budget, kit) {
  const running = Boolean(budget);
  const reset = element("button", { className: "button button-quiet tile-action", text: "Reset",
    attrs: { type: "button",
      title: running
        ? "Zero today's spend. She resumes goal work the next time she drifts down to IDLE."
        : "She is not running; the ledger can only be reset through her governor.",
      ...(running ? {} : { disabled: "disabled" }) } });
  reset.addEventListener("click", async () => {
    const spent = Number(budget.spent_tokens ?? day.limits.tokens.used).toLocaleString();
    if (!window.confirm(`Reset today's budget? ${spent} tokens spent goes back to 0.`)) return;
    reset.disabled = true;
    try {
      await budgetApi.reset();
      kit.toast("budget reset for today", "ok");
      kit.rerender();
    } catch (error) {
      reset.disabled = false;
      kit.toast(errorMessage(error));
    }
  });
  return reset;
}

function limitTiles(day, disk, live, kit) {
  const { reach_outs: reach, hands, tokens } = day.limits;
  const budget = live?.budget;
  const context = disk?.live?.context;
  const hits = Number(budget?.recent_hits ?? 0);
  const over = tokens.cap > 0 && tokens.used >= tokens.cap;
  const thought = thinking(tokens);
  // Reset zeroes what was spent from the cap: with nothing spent, there is nothing to zero.
  const controls = element("div", { className: "ov-controls" }, tokens.used > 0 ? resetButton(day, budget, kit) : null,
    over || hits >= 2 ? element("a", { className: "button button-quiet tile-action", text: "Raise limit",
      attrs: { href: "/settings/#mind", title: "Open Settings → Mind to increase MIND_DAILY_TOKENS" } }) : null);
  const spent = [over ? "Her own thinking waits for midnight" : null, thought.note,
    tokens.calls ? plural(tokens.calls, "model call") : null,
    hits >= 2 ? `cap reached on ${hits} of the last 7 days` : null,
    budget?.reset_at ? `reset at ${budget.reset_at.slice(11, 16)} from ${compact(budget.reset_from)}` : null];
  return element("div", { className: "tiles ov-limits" },
    limitTile("Reaching out today", reach.used, reach.cap, "Messages she chose to interrupt you with"),
    limitTile("Tool calls today", hands.used, hands.cap, "Her own, outside a conversation"),
    limitTile("Thinking today, in tokens", thought.value, thought.cap, spent.filter(Boolean).join(" · "), controls),
    limitTile("Context window now", context?.used, context?.limit,
      context ? "Tokens in the conversation she is holding" : "Only known while she runs"));
}

// --------------------------------------------------------------------- the day

function rangeRow(hours, kit) {
  const row = element("div", { className: "ov-range", attrs: { role: "group", "aria-label": "How far back" } },
    element("span", { text: "Show the last" }));
  for (const [value, label] of RANGES) {
    const button = element("button", { className: `button button-quiet${value === hours ? " on" : ""}`, text: label,
      attrs: { type: "button", "aria-pressed": String(value === hours), "data-hours": value } });
    button.addEventListener("click", () => {
      focusNext = `[data-hours="${value}"]`;
      kit.setQuery(value === RANGES[0][0] ? {} : { h: value });
    });
    row.append(button);
  }
  return row;
}

/** How long she spent in each state, in the ladder's order. */
export function stateTotals(ribbon) {
  const out = new Map(Object.keys(STATES).map((name) => [name, 0]));
  for (const span of ribbon) out.set(span.state, (out.get(span.state) || 0) + span.to - span.from);
  return [...out].filter(([, seconds]) => seconds > 0);
}

/** The state she spent most of one column in. */
function stateIn(ribbon, from, to) {
  const inside = ribbon.map((s) => ({ state: s.state, from: Math.max(from, s.from), to: Math.min(to, s.to) }))
    .filter((s) => s.to > s.from);
  return stateTotals(inside).sort((a, b) => b[1] - a[1])[0]?.[0];
}

function axisLabel(t, step) {
  const date = new Date(t * 1000);
  if (date.getHours() === 0) return date.toLocaleDateString([], { weekday: "short", day: "numeric" });
  return step < 6 * 3600 ? hm(t) : "";
}

function dayChart(day) {
  const { buckets, bucket_s: step, since, until } = day;
  const end = since + buckets.length * step;
  const pct = (t) => `${((t - since) / (end - since)) * 100}%`;
  const plot = element("div", { className: "ov-plot", attrs: {
    tabindex: "0", role: "group",
    "aria-label": "Her day by the clock. Left and right arrows read each column; Enter opens it in the Timeline." } });
  plot.style.setProperty("--columns", buckets.length);

  const strip = element("div", { className: "ov-ribbon" });
  for (const span of day.ribbon) {
    const seg = element("i", { className: `st-${span.state}`, attrs: {
      title: `${STATES[span.state]?.[0] || span.state}, ${at(span.from)} to ${at(span.to)} (${lasting(span.to - span.from)})` } });
    seg.style.left = pct(span.from);
    seg.style.width = `calc(${pct(since + span.to - span.from)} + .5px)`;
    strip.append(seg);
  }
  const lane = (label, body, total) => plot.append(
    element("span", { className: "ov-lane-name", text: label }), body,
    element("span", { className: "ov-lane-total", text: total }));
  lane("State", strip, "");

  for (const [key, label] of LANES) {
    const top = Math.max(1, ...buckets.map((b) => b[key]));
    lane(label, element("div", { className: "ov-bars" }, ...buckets.map((b) => {
      const mark = element("i");
      mark.style.height = b[key] ? `${Math.max(8, (b[key] / top) * 100)}%` : "0";
      return mark;
    })), day.totals[key].toLocaleString());
  }

  const axis = element("div", { className: "ov-axis" });
  const every = step === 3600 ? 3 : 1;
  buckets.forEach((b, i) => {
    const hour = new Date(b.t * 1000).getHours();
    const text = step === 3600 && hour % every ? "" : step === 3 * 3600 && hour % 12 ? "" : axisLabel(b.t, step);
    if (!text) return;
    const tick = element("span", { text });
    // a label within the last stretch would run off the plot's edge
    if (i / buckets.length > 0.94) tick.className = "end";
    tick.style.left = pct(b.t);
    axis.append(tick);
  });
  plot.append(element("span"), axis, element("span"));

  // One readout for the whole column: you aim at an hour, never at a 4px bar.
  const tip = element("div", { className: "ov-tip", attrs: { role: "status" } });
  tip.hidden = true;
  const cursor = element("div", { className: "ov-cursor" });
  cursor.hidden = true;
  const hits = element("div", { className: "ov-hits" }, cursor, tip);
  let current = -1;
  const show = (i) => {
    current = i;
    const b = buckets[i];
    const to = Math.min(b.t + step, until);
    const state = stateIn(day.ribbon, b.t, to);
    tip.replaceChildren(
      element("b", { text: `${at(b.t)} to ${hm(to)}` }),
      element("small", { text: state ? `Mostly ${STATES[state]?.[0].toLowerCase() || state}` : "No record" }),
      ...LANES.filter(([key]) => b[key]).map(([key, label]) => element("span", {},
        element("strong", { text: b[key].toLocaleString() }), document.createTextNode(` ${b[key] === 1 ? label.toLowerCase().replace(/s$/, "") : label.toLowerCase()}`))),
      element("span", { className: "muted" }, document.createTextNode(plural(b.rest, "quiet heartbeat"))));
    cursor.style.left = `${(i / buckets.length) * 100}%`;
    cursor.style.width = `${100 / buckets.length}%`;
    const right = i > buckets.length / 2;
    tip.style.left = right ? "auto" : `${((i + 1) / buckets.length) * 100}%`;
    tip.style.right = right ? `${(1 - i / buckets.length) * 100}%` : "auto";
    tip.hidden = false;
    cursor.hidden = false;
  };
  const hide = () => { tip.hidden = true; cursor.hidden = true; current = -1; };
  const openColumn = () => {
    if (current < 0) return;
    const from = Math.round(buckets[current].t);
    location.hash = `#/timeline?w=7&r=${from}-${Math.round(Math.min(from + step, until))}`;
  };
  hits.addEventListener("pointermove", (event) => {
    const box = hits.getBoundingClientRect();
    if (!box.width) return;
    show(Math.max(0, Math.min(buckets.length - 1,
      Math.floor(((event.clientX - box.left) / box.width) * buckets.length))));
  });
  hits.addEventListener("pointerleave", hide);
  hits.addEventListener("click", openColumn);
  plot.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight") show(Math.min(buckets.length - 1, current + 1));
    else if (event.key === "ArrowLeft") show(current < 0 ? buckets.length - 1 : Math.max(0, current - 1));
    else if (event.key === "Enter") openColumn();
    else if (event.key === "Escape") hide();
    else return;
    event.preventDefault();
  });
  plot.addEventListener("blur", hide);
  plot.append(hits);
  return plot;
}

function dayTable(day, kit) {
  const rows = day.buckets.map((b) => element("tr", {},
    element("td", { text: at(b.t) }),
    ...[...LANES.map(([key]) => key), "rest"].map((key) =>
      element("td", { className: "num", text: b[key].toLocaleString() }))));
  const fold = kit.fold("The same numbers as a table", element("div", { className: "ov-scroll" },
    kit.table(["From", ...LANES.map(([, label]) => label), "Quiet heartbeats"], rows)));
  fold.open = open.table;
  fold.addEventListener("toggle", () => { open.table = fold.open; });
  return fold;
}

function dayCard(day, rangeName, kit) {
  const key = element("div", { className: "ov-key" }, ...stateTotals(day.ribbon).map(([name, seconds]) =>
    element("span", {}, element("i", { className: `st-${name}` }),
      document.createTextNode(`${STATES[name]?.[0] || name} ${lasting(seconds)}`))));
  return card(`The last ${rangeName}`, element("div", {}, key, dayChart(day),
    element("p", { className: "ov-foot", text:
      "Each row is drawn against its own busiest column, with its total on the right. Click a column to open it in the Timeline." }),
    dayTable(day, kit)), link("Timeline", "#/timeline"));
}

// ----------------------------------------------------------------- what she did

function actRow(row, now) {
  const faded = ["murmur", "quiet", "upkeep"].includes(row.kind) && !row.failed;
  return element("a", { className: `ov-act${faded ? " faded" : ""}`, attrs: { href: story(row.id) } },
    element("time", { text: at(row.t, now) }),
    element("span", { className: `chip${row.failed ? " bad" : row.kind === "talk" ? " accent" : ""}`,
      text: row.failed ? "Could not" : ACTS[row.kind] || row.kind }),
    element("span", { className: "ov-act-copy" },
      element("b", { text: plain(row.title) }),
      row.text ? element("small", { text: row.text }) : null),
    row.count > 1 ? element("span", { className: "ov-times", attrs: { title: `First at ${at(row.first_t, now)}` },
      text: `${row.count}×` }) : element("span"));
}

function actsCard(day) {
  const body = day.acts.length
    ? element("div", { className: "ov-acts" }, ...day.acts.map((row) => actRow(row, day.until)))
    : element("p", { className: "ov-clear", text: "She has no recorded acts in this stretch." });
  return card("What she did", element("div", {}, body, element("p", { className: "ov-foot", text:
    `Repeats are folded into one row. Not shown: ${plural(day.upkeep, "upkeep tick")} and ${plural(day.totals.rest, "quiet heartbeat")}.` })),
  link("All stories", "#/stories"));
}

function weighingCard(day, kit) {
  const w = day.weighing;
  if (!w) return card("What she is weighing", element("p", { className: "ov-clear", text: "She has not ticked yet." }));
  const rested = w.chose === "REST";
  const best = Math.max(0, ...w.items.map((item) => item.score));
  const verdict = !w.items.length ? "Nothing was on the table, so she rested."
    : !rested ? `She chose: ${candidate(w.chose).text}.`
      : best < w.gate ? "Nothing reached the bar, so she rested."
        : "Something reached the bar, but she rested; the tick says why.";
  const rows = w.items.map((item) => {
    const track = element("span", { className: "ov-score" }, element("i"), element("em"));
    track.firstChild.style.width = `${Math.min(1, item.score) * 100}%`;
    track.lastChild.style.left = `${Math.min(1, w.gate) * 100}%`;
    return element("div", { className: "ov-weigh", attrs: { title: item.why || "" } },
      element("span", { className: "ov-weigh-name", text: candidate(item.what).text }),
      element("span", { className: "num", text: Number(item.score).toFixed(2) }), track);
  });
  return card("What she is weighing", element("div", {},
    element("p", { className: "ov-lead", text: verdict }), ...rows,
    element("p", { className: "ov-foot", text:
      `Scored ${kit.relative(w.t)}. The mark on each bar is what it takes to act: ${w.gate}.` })),
  link("This tick", `#/ticks/detail/${encodeURIComponent(w.id)}`));
}

function goalsCard(day, kit) {
  const overdue = (goal) => goal.due && Date.parse(goal.due) / 1000 < day.until;
  const row = (goal) => element("a", { className: "ov-goal", attrs: { href: `#/goals/detail/${encodeURIComponent(goal.id)}` } },
    element("b", { text: goal.title }),
    element("small", { text: [
      goal.waiting_on ? `waiting on ${goal.waiting_on}` : goal.state === "active" ? "under way" : null,
      goal.due ? `${overdue(goal) ? "was due" : "due"} ${kit.relative(goal.due)}` : "no date",
      goal.steps ? plural(goal.steps, "step") + " so far" : "not started",
    ].filter(Boolean).join(" · ") }));
  return card("On her list", day.goals.length
    ? element("div", { className: "ov-goals" }, ...day.goals.slice(0, 6).map(row),
      day.goals.length > 6 ? element("p", { className: "ov-foot", text: `and ${day.goals.length - 6} more` }) : null)
    : element("p", { className: "ov-clear", text: "No open goals." }), link("Goals", "#/goals"));
}

// ---------------------------------------------------- cost, nights and blocks

function spendCard(day) {
  const top = Math.max(1, ...day.spend.map((row) => row.tokens));
  const total = day.spend.reduce((sum, row) => sum + row.tokens, 0);
  return card("Where the thinking went", day.spend.length
    ? element("div", {}, element("p", { className: "ov-lead", text:
      `${compact(total)} tokens over ${plural(day.totals.models, "model call")}, read and written.` }),
    ...day.spend.map((row) => element("div", { className: "ov-spend" },
      element("span", {}, document.createTextNode(SPEND[row.kind] || row.kind),
        element("small", { text: ` ${plural(row.calls, "call")}` }),
        cacheRate(row.prompt_cache) ? element("small", {
          text: ` · ${cacheRate(row.prompt_cache)} reused (${row.prompt_cache.calls} measured)`,
        }) : null),
      element("span", { className: "num", text: compact(row.tokens) }), bar(row.tokens, top))))
    : element("p", { className: "ov-clear", text: "No model calls in this stretch." }), link("Cost", "#/economics"));
}

function nightsCard(live, kit) {
  const jobs = (live?.dream_jobs || []).filter((job) => job.enabled);
  const owed = live?.dream_backlog || [];
  const body = !live ? element("p", { className: "ov-clear", text: "Her night's roster is only known while she runs." })
    : !jobs.length ? element("p", { className: "ov-clear", text: "No night jobs are switched on." })
      : element("div", {}, element("p", { className: "ov-lead", text: owed.length
        ? `Still to do for ${owed.length > 3 ? plural(owed.length, "night") : owed.join(", ")}.` : "Every night is caught up." }),
      ...jobs.map((job) => element("div", { className: "ov-line" },
        element("b", { text: job.title }),
        element("span", { text: job.last_run ? kit.relative(job.last_run) : "never run" }),
        element("small", { text: [(job.backlog || []).length ? "still owed" : null, job.last_result].filter(Boolean).join(" · ") }))));
  return card("Her nights", body, link("Dreams", "#/dreams"));
}

function blocksCard(day, kit) {
  const row = (block) => element("div", { className: "ov-line" },
    element("b", { text: block.title }),
    block.error ? kit.chip("broken", "bad") : block.value != null && block.value !== ""
      ? kit.chip(String(block.value).replaceAll("-", " ")) : element("span", { text: block.at ? kit.relative(block.at) : "not run yet" }),
    element("small", { text: block.error || block.line || block.result }));
  return card("What is changing her", day.blocks.length ? element("div", {}, ...day.blocks.map(row))
    : element("p", { className: "ov-clear", text: "No blocks are switched on." }), link("Blocks", "#/blocks"));
}

function recordsFold(disk, kit) {
  const counts = disk.counts || {};
  const files = disk.files || [];
  const rows = files.map((file) => element("tr", {},
    element("td", {}, element("span", { className: "mono", text: file.path })),
    element("td", { className: "num", text: kit.number(counts[file.name] ?? 0) }),
    element("td", { className: "num", text: kit.bytes(file.bytes) }),
    element("td", { text: file.mtime ? kit.relative(file.mtime) : "—" }),
    element("td", {}, file.rotated ? kit.chip("rolled over", "warn") : element("span", { className: "muted", text: "—" }))));
  const size = files.reduce((sum, file) => sum + (file.bytes || 0), 0);
  const fold = kit.fold(`Records on disk: ${plural(files.length, "log")}, ${kit.bytes(size)}, ${plural(disk.vault?.commits ?? 0, "Vault commit")}`,
    element("div", { className: "ov-scroll" }, kit.table(["Log", "Rows", "Size", "Last written", "Older records"], rows)),
    files.some((file) => file.rotated) ? element("p", { className: "ov-foot", text:
      "Some logs have rolled over. Ticks, Tools and Signals read only the live file; this page, Context and the joined views read the rolled .1 generation too." }) : null);
  fold.classList.add("ov-records");
  fold.open = open.records;
  fold.addEventListener("toggle", () => { open.records = fold.open; });
  return fold;
}

// -------------------------------------------------------------------- the page

export async function renderOverview(ctx, kit) {
  const hours = RANGES.some(([value]) => value === Number(ctx.h)) ? Number(ctx.h) : RANGES[0][0];
  const rangeName = RANGES.find(([value]) => value === hours)[1];
  const [day, disk, live] = await Promise.all([
    // A server from before this page: say so, and still show what it can answer.
    debugApi.day(hours).catch((error) => {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }),
    debugApi.overview(),
    mindApi.snapshot().catch(() => null),
  ]);
  const wrap = element("div", { className: "stage-body" });
  beat = null;
  if (!day) {
    wrap.append(element("div", { className: "notice", text:
      "The server that is running is older than this page. Restart YuriOS to see her day here." }));
    open.records = true;
    wrap.append(recordsFold(disk, kit));
    return wrap;
  }
  wrap.append(
    element("div", { className: "ov-top" }, nowCard(day, live, kit), attentionCard(day, rangeName)),
    limitTiles(day, disk, live, kit),
    rangeRow(hours, kit),
    dayCard(day, rangeName, kit),
    element("div", { className: "ov-main" }, actsCard(day),
      element("div", { className: "ov-side" }, weighingCard(day, kit), goalsCard(day, kit), spendCard(day))),
    element("div", { className: "ov-two" }, nightsCard(live, kit), blocksCard(day, kit)),
    recordsFold(disk, kit));
  wrap.attached = () => {
    if (focusNext) kit.nodes.body.querySelector(focusNext)?.focus();
    focusNext = "";
    startClock(kit);
  };
  return wrap;
}

/** The countdown is the only thing here that moves by itself, and it reads a
 *  time she already gave: no request leaves the page to keep it honest. */
function startClock(kit) {
  clearInterval(timer);
  if (!beat) return;
  timer = setInterval(() => {
    const line = kit.nodes.body.querySelector(".ov-beat");
    if (!line) clearInterval(timer);
    else line.textContent = heartbeatLine();
  }, 1000);
}

/** A heartbeat arrived on the bus. A quiet one only moves the countdown on. */
export function overviewBeat() {
  if (beat?.cadence) beat.next = Date.now() / 1000 + beat.cadence;
}
