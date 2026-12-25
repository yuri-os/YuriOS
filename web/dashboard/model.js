import { STATE_META, canonicalState } from "../shared/activity-state.js";

export { STATE_META, canonicalState };

const ACCENTS = ["#88ad9b", "#a28dc0", "#ad8a74", "#7296a8", "#a2a970", "#a2768d"];

function text(value, fallback = "") {
  return value == null ? fallback : String(value);
}

function boolean(value) {
  if (typeof value === "string") return value.toLowerCase() === "true";
  return Boolean(value);
}

/* Pronouns and placeholders that collide with `You` meaning her in a system
 * prompt. The switchboard asks for a real name when USER_NAME is one of these. */
export const GENERIC_USER_NAMES = Object.freeze(["", "you", "u", "yourself", "the user"]);

export function needsUserName(value) {
  return GENERIC_USER_NAMES.includes(String(value ?? "").trim().toLowerCase());
}

export function normalizeUserName(value) {
  const name = String(value ?? "").trim();
  if (!name || name.length > 40) return "";
  if (GENERIC_USER_NAMES.includes(name.toLowerCase())) return "";
  if (/[\n\r]/.test(name)) return "";
  return name;
}

/* What the first-run ask says once your name is saved. The host applies it at
 * once (SPEC §11), so "restart" is said only when the server answered that it
 * could not — never assumed. */
export function userNameSaved(name, response) {
  return response?.restart_required
    ? { status: `Saved as ${name}. Restart YuriOS for her to use it.`,
        toast: `USER_NAME set to ${name}. Restart to apply.` }
    : { status: `Saved — they'll call you ${name} from their next line.`,
        toast: `They'll call you ${name} now.` };
}

export function initials(name) {
  const words = text(name, "?").trim().split(/\s+/).filter(Boolean);
  return (words.length > 1 ? words[0][0] + words.at(-1)[0] : words[0]?.slice(0, 2) || "?").toUpperCase();
}

function normalizeUnread(raw) {
  const source = raw && typeof raw === "object" ? raw : {};
  const count = Number(source.count);
  const selfies = Number(source.selfies);
  return {
    count: Number.isFinite(count) && count > 0 ? Math.floor(count) : 0,
    selfies: Number.isFinite(selfies) && selfies > 0 ? Math.floor(selfies) : 0,
    latest: source.latest ?? null,
  };
}

export function normalizeTags(raw) {
  const items = typeof raw === "string" ? raw.split(",") : Array.isArray(raw) ? raw : [];
  const out = [];
  const seen = new Set();
  for (const item of items) {
    const tag = text(item).trim().replace(/\s+/g, " ");
    if (!tag) continue;
    const key = tag.toLocaleLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(tag);
  }
  return out;
}

export function normalizeBlocks(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item) => item && typeof item === "object" && text(item.name).trim())
    .map((item) => {
      const name = text(item.name).trim();
      const enabled = boolean(item.enabled);
      return {
        name,
        title: text(item.title, name).trim() || name,
        enabled,
        active: item.active !== undefined ? boolean(item.active) : enabled,
        stage: item.stage ? text(item.stage).trim() : null,
        error: boolean(item.error),
      };
    });
}

export function normalizeCharacter(raw, index = 0) {
  const source = raw && typeof raw === "object" ? raw : {};
  const runtime = source.runtime && typeof source.runtime === "object" ? source.runtime : {};
  const id = text(source.id ?? source.slug ?? source.character_id).trim();
  if (!id) return null;
  const name = text(source.name ?? source.display_name, id).trim() || id;
  const state = canonicalState(source.state ?? source.status ?? runtime.state);
  const loops = source.loops && typeof source.loops === "object" ? source.loops : {};
  return {
    id,
    name,
    state,
    stateMeta: STATE_META[state],
    loopEnabled: boolean(source.loop_enabled ?? source.loop?.enabled ?? runtime.loop_enabled),
    loops: {
      mind: boolean(loops.mind ?? source.loop_enabled ?? runtime.loop_enabled),
      utility: boolean(loops.utility ?? true),
      dream: boolean(loops.dream ?? true),
      hands: boolean(loops.hands ?? true),
    },
    // Her doorbell (SPEC §18.4.6). `available` is the house switch
    // (`NOTIFY_ENABLED`): when it is off, nobody's reach-out can reach a
    // desktop, and the per-character toggle is shown but inert so the board
    // never offers you a switch that quietly does nothing.
    // Two shapes reach here: the board's `{enabled, available}`, and the bare
    // boolean the settings form posts — which the optimistic re-normalise on
    // save merges over `raw`, and which would otherwise read as "no answer"
    // and snap the switch back on in front of someone who just turned it off.
    notify: {
      enabled: boolean(typeof source.notify === "boolean"
        ? source.notify : source.notify?.enabled ?? true),
      available: boolean(typeof source.notify === "boolean"
        ? source.notify_available : source.notify?.available),
    },
    // Whether she may use a tool at all — in a reply and on her own (SPEC
    // §26.1). Read exactly like the doorbell above and for the same
    // reason: `available` is the house switch (`MIND_TOOLS_ENABLED`), and with
    // it off the per-character toggle is shown inert rather than pretending a
    // character can grant herself a capability this node has not installed.
    hands: {
      enabled: boolean(typeof source.hands === "boolean"
        ? source.hands : source.hands?.enabled ?? loops.hands ?? true),
      available: boolean(typeof source.hands === "boolean"
        ? source.hands_available : source.hands?.available),
    },
    // A card this node did not write arrives parked until someone reads it
    // through (SPEC §28) — no runtime behind any of her rooms until then.
    reviewRequired: boolean(source.review_required),
    // What she reached out about while nobody was in the room (SPEC §32.5).
    // `count` is what the tile badges; `selfies` lets it say *picture* rather
    // than *message*, because those are not the same thing to walk in on.
    unread: normalizeUnread(source.unread),
    budget: source.budget && typeof source.budget === "object" ? source.budget : null,
    tags: normalizeTags(source.tags),
    blocks: normalizeBlocks(source.blocks),
    blocksAvailable: source.blocks_available !== undefined ? boolean(source.blocks_available) : true,
    description: text(source.description ?? source.tagline ?? source.summary, "No profile note has been set."),
    avatarUrl: text(source.avatar_url ?? source.portrait_url ?? source.image_url),
    accent: text(source.accent, ACCENTS[index % ACCENTS.length]),
    model: text(source.model ?? source.model_id ?? source.settings?.model, "node default"),
    voice: text(source.voice ?? source.voice_id ?? source.settings?.voice, "default"),
    connectionProfile: text(source.connection_profile ?? source.settings?.connection_profile, "default"),
    residence: {
      world: text(source.residence?.world),
      unit: text(source.residence?.unit),
    },
    updatedAt: source.updated_at ?? source.last_active_at ?? source.last_seen ?? null,
    raw: source,
  };
}

export function normalizeCharacters(payload) {
  const rows = Array.isArray(payload) ? payload : payload?.characters;
  if (!Array.isArray(rows)) throw new TypeError("Character response must be an array or contain a characters array");
  return rows.map(normalizeCharacter).filter(Boolean).sort((a, b) =>
    a.stateMeta.rank - b.stateMeta.rank || a.name.localeCompare(b.name));
}

/** The fields of a form that differ from the baseline it was loaded with —
 *  compared as text, because a checkbox is a boolean and an input a string. A
 *  profile save sends only these (SPEC §30.4): the card fields land in her
 *  SOUL, and re-sending one she was only shown rewrites a section nobody
 *  touched. */
export function changedFields(now, baseline) {
  return Object.fromEntries(Object.entries(now).filter(
    ([name, value]) => String(value) !== String(baseline[name] ?? "")));
}

export function collectBoardTags(characters) {
  const counts = new Map();
  for (const character of characters || []) {
    const seenOnCard = new Set();
    for (const tag of character.tags || []) {
      const key = tag.toLocaleLowerCase();
      if (seenOnCard.has(key)) continue;
      seenOnCard.add(key);
      const entry = counts.get(key) || { tag, key, count: 0 };
      entry.count += 1;
      counts.set(key, entry);
    }
  }
  return [...counts.values()].sort((a, b) =>
    b.count - a.count || a.tag.localeCompare(b.tag));
}

export function collectBoardBlocks(characters) {
  const counts = new Map();
  for (const character of characters || []) {
    const seenOnCard = new Set();
    for (const block of character.blocks || []) {
      if (!block.active) continue;
      const key = block.name.toLocaleLowerCase();
      if (seenOnCard.has(key)) continue;
      seenOnCard.add(key);
      const entry = counts.get(key) || { name: block.name, title: block.title, count: 0 };
      entry.count += 1;
      counts.set(key, entry);
    }
  }
  return [...counts.values()].sort((a, b) =>
    b.count - a.count || a.name.localeCompare(b.name));
}

export function filterCharacters(characters, query, { tags = [], block = "" } = {}) {
  const needle = text(query).trim().toLocaleLowerCase();
  const wantTags = normalizeTags(tags).map((t) => t.toLocaleLowerCase());
  const wantBlock = text(block).trim().toLocaleLowerCase();
  if (!needle && !wantTags.length && !wantBlock) return characters;
  return characters.filter((character) => {
    if (wantBlock) {
      const hasBlock = (character.blocks || []).some(
        (item) => item.name.toLocaleLowerCase() === wantBlock && item.active);
      if (!hasBlock) return false;
    }
    if (wantTags.length) {
      const cardTags = new Set((character.tags || []).map((t) => t.toLocaleLowerCase()));
      if (!wantTags.every((wanted) => cardTags.has(wanted))) return false;
    }
    if (!needle) return true;
    const fields = [
      character.name, character.id, character.state, character.description, character.model,
      ...(character.tags || []),
      ...(character.blocks || []).flatMap((item) => [item.name, item.title, item.stage]),
    ];
    return fields.some((value) => text(value).toLocaleLowerCase().includes(needle));
  });
}

export function formatRelativeTime(value, now = Date.now()) {
  if (!value) return "no recent activity";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return text(value);
  const seconds = Math.round((date.getTime() - now) / 1000);
  const abs = Math.abs(seconds);
  const formatter = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  if (abs < 60) return formatter.format(seconds, "second");
  if (abs < 3600) return formatter.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return formatter.format(Math.round(seconds / 3600), "hour");
  if (abs < 604800) return formatter.format(Math.round(seconds / 86400), "day");
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: date.getFullYear() === new Date(now).getFullYear() ? undefined : "numeric" });
}

// The /log endpoint interleaves two raw row shapes with no shared vocabulary:
// tick traces ({ts: ISO string, activity_state, decided: {intention}, acted: {what, result}})
// and tool-call audits ({ts: epoch seconds, tool, verdict, result}). Neither has
// title/body/timestamp, so they need their own mapping instead of the generic one.
function logTimestamp(ts) {
  if (typeof ts === "number") return new Date(ts * 1000).toISOString();
  return text(ts);
}

// A tool result is a JSON-serialized dict (`brain.py`'s _execute), then cut
// off mid-string by the audit's 200-char cap — so it usually arrives as
// invalid, unterminated JSON. Render it as readable "key: value" lines
// instead of a raw brace-and-quote blob, tolerating the truncation.
function friendlyToolResult(raw) {
  const value = text(raw);
  const trimmed = value.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return value;
  try {
    return formatResultValue(JSON.parse(trimmed));
  } catch {
    return formatTruncatedResultFields(trimmed);
  }
}

function formatResultValue(parsed) {
  if (Array.isArray(parsed)) return parsed.map((entry) => text(entry)).join(", ");
  if (!parsed || typeof parsed !== "object") return text(parsed);
  return Object.entries(parsed)
    .filter(([, fieldValue]) => fieldValue !== null && fieldValue !== undefined && fieldValue !== "")
    .map(([key, fieldValue]) => `${key}: ${typeof fieldValue === "object" ? JSON.stringify(fieldValue) : fieldValue}`)
    .join("\n");
}

function formatTruncatedResultFields(trimmed) {
  const lines = [];
  const pairPattern = /"([^"]+)":\s*"([^"]*)("|$)/g;
  let match;
  while ((match = pairPattern.exec(trimmed))) {
    const [, key, fieldValue, closed] = match;
    lines.push(closed ? `${key}: ${fieldValue}` : `${key}: ${fieldValue}…`);
  }
  return lines.length ? lines.join("\n") : trimmed.replace(/[{}[\]"]/g, "").trim();
}

function normalizeLogRow(row, index) {
  const isToolCall = "tool" in row;
  if (isToolCall) {
    return {
      id: text(row.id, `log-${index}`),
      title: row.verdict && row.verdict !== "ok" ? `${text(row.tool, "tool call")} — ${row.verdict}` : text(row.tool, "tool call"),
      body: friendlyToolResult(row.result),
      time: logTimestamp(row.ts),
      tone: text(row.verdict),
    };
  }
  return {
    id: text(row.id, `log-${index}`),
    title: text(row.decided?.intention, text(row.activity_state, "tick")),
    body: text(row.acted?.result),
    time: logTimestamp(row.ts),
    tone: row.acted?.what === "error" ? "error" : "",
  };
}

// A tick fires every few seconds, so an idle stretch is dozens of identical
// "REST / rest" rows in a row — fold consecutive rows with the same
// title+body into one line spanning the whole stretch, rather than
// spelling out every tick.
function collapseRepeatedLogRows(items) {
  const collapsed = [];
  for (const item of items) {
    const last = collapsed[collapsed.length - 1];
    if (last && last.title === item.title && last.body === item.body) {
      last.timeEnd = item.time;
      last.count += 1;
    } else {
      collapsed.push({ ...item, timeEnd: item.time, count: 1 });
    }
  }
  return collapsed;
}

export function normalizeDetailItems(payload) {
  const rows = Array.isArray(payload) ? payload : payload?.entries ?? payload?.logs ?? payload?.events ?? payload?.items ?? [];
  if (!Array.isArray(rows)) return [];
  const items = rows.map((item, index) => {
    if (typeof item === "string") return { id: `log-${index}`, title: "Event", body: item, time: "" };
    const row = item && typeof item === "object" ? item : {};
    return normalizeLogRow(row, index);
  });
  return collapseRepeatedLogRows(items);
}

export function normalizeJournalDays(payload) {
  const days = Array.isArray(payload?.days) ? payload.days : [];
  return {
    days: days.map((row) => ({ day: text(row?.day), count: Number(row?.count) || 0 })),
    page: Number(payload?.page) || 0,
    hasMore: Boolean(payload?.has_more),
    total: Number(payload?.total) || days.length,
  };
}

export function normalizeJournalDay(payload) {
  const entries = Array.isArray(payload?.entries) ? payload.entries : [];
  return {
    day: text(payload?.day),
    entries: entries.map((row) => ({
      time: text(row?.time),
      hers: Boolean(row?.hers),
      text: text(row?.text),
    })),
  };
}

// `day` is a plain "YYYY-MM-DD" — parsed with explicit y/m/d args (not
// `new Date(day)`) so it lands on local midnight instead of UTC midnight,
// which can otherwise print as the wrong calendar day near a timezone edge.
export function formatDiaryDay(day, options) {
  const [y, m, d] = text(day).split("-").map(Number);
  if (!y || !m || !d) return text(day);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, options);
}

export function contextEntries(payload) {
  const source = payload?.context && typeof payload.context === "object" ? payload.context : payload;
  if (!source || typeof source !== "object" || Array.isArray(source)) return [];
  return Object.entries(source).map(([key, value]) => ({
    key: key.replaceAll("_", " "),
    value: typeof value === "object" ? JSON.stringify(value, null, 2) : text(value),
  }));
}

/* Sizes as a person reads them. Binary units, because that is what a file
 * manager on the same disk will say. */
export function formatBytes(value) {
  const bytes = Number(value);
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let size = bytes / 1024;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size >= 10 ? Math.round(size) : size.toFixed(1)} ${units[unit]}`;
}

/* One snapshot or backup as the board shows it (SPEC §29.8). A file the node
 * could not read still lists, with its reason, so it can be deleted. */
export function normalizeSnapshot(raw) {
  const row = raw && typeof raw === "object" ? raw : {};
  const file = text(row.snapshot).trim();
  if (!file) return null;
  const id = text(row.id).trim();
  return {
    file,
    id,
    name: text(row.name, id).trim() || id,
    createdAt: text(row.created_at),
    size: Number(row.size ?? row.bytes) || 0,
    files: Number(row.files) || 0,
    bodies: Array.isArray(row.bodies) ? row.bodies.map((body) => text(body?.title)).filter(Boolean) : [],
    error: text(row.error),
    onBoard: row.on_board == null ? true : boolean(row.on_board),
  };
}

export function normalizeSnapshots(payload) {
  const rows = Array.isArray(payload?.snapshots) ? payload.snapshots : [];
  return rows.map(normalizeSnapshot).filter(Boolean);
}

/* What an uploaded file says it holds, before anything is restored from it — and, for an upload, what
   reading it back whole found (SPEC §29.8): every file against its checksum, or, in a backup made before
   checksums, the zip's own CRCs. */
export function describeBackup(summary, verified) {
  const row = summary && typeof summary === "object" ? summary : {};
  const parts = [];
  const when = new Date(row.created_at);
  if (!Number.isNaN(when.getTime())) {
    parts.push(`taken ${when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}`);
  }
  const size = Number(row.size) > 0 ? row.size : row.bytes;
  if (Number(size) > 0) parts.push(formatBytes(size));
  if (Number(row.files) > 0) parts.push(`${Number(row.files).toLocaleString()} files`);
  const bodies = Array.isArray(row.bodies) ? row.bodies.map((body) => text(body?.title)).filter(Boolean) : [];
  if (bodies.length) parts.push(`wearing ${bodies.join(" and ")}`);
  if (verified && typeof verified === "object") {
    const count = Number(verified.files) > 0 ? `${Number(verified.files).toLocaleString()} ` : "";
    parts.push(verified.checksums
      ? `all ${count}files match their checksums`
      : "made before checksums; read back whole, no damage found");
  }
  return parts.join(" / ");
}

/** The preset of the home a character is offered first: one Skyreach, one home in it (SPEC §40.7). */
export const HOME_PRESET = "skyreach";
/** The picker's value for a home not made yet, made when the choice is saved. */
export const NEW_HOME = "new:home";

/**
 * What a character's "where she lives" picker offers, and which it starts on. Her own World, when she has
 * one. Otherwise a Skyreach: one with its home free, or, when there is none, a new one, made
 * when she moves in. It has one home, so one somebody lives in is not free.
 */
export function residenceChoices(worlds, character) {
  const list = Array.isArray(worlds) ? worlds : [];
  const current = character?.residence?.world || "";
  const freeHome = list.find((w) => w.preset === HOME_PRESET && !(w.assigned_residents || []).length);
  const options = [{ value: "", label: "None (no world)" }, ...list.map((w) => ({ value: w.id, label: w.name }))];
  const newHome = freeHome ? null : {
    // The first is Skyreach; another, for a second character, is named for her.
    name: list.some((w) => w.preset === HOME_PRESET) ? `${character?.name || "Her"}'s Skyreach` : "Skyreach",
  };
  if (newHome) options.splice(1, 0, { value: NEW_HOME, label: `${newHome.name} (new home)` });
  return { options, selected: current || (freeHome ? freeHome.id : NEW_HOME), newHome };
}
