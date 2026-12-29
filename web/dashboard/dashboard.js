import { $, $$, element, errorMessage, setBusy, showToast } from "../shared/dom.js";
import { backupsApi, charactersApi, worldsApi } from "./api.js";
import { WELCOME, LAST_CHAT, canChat, lastChat, welcomeCharacter, dismissWelcome } from "../shared/first-chat.js";
import { startDownloadBanner } from "./downloads.js";
import { initWorldsBoard } from "./worlds.js";
import { mountActivity } from "../shared/activity.js";
import { initBackgroundStrip } from "./background.js";
import { CHARACTER_TABS, characterSettingsHash } from "../shared/character-settings.js";
import { request } from "../shared/http.js";
import { ApiError, studioApi } from "../studio/api.js";
import { exportReview } from "../shared/export-review.js";
import {
  changedFields,
  collectBoardBlocks,
  collectBoardTags,
  contextEntries,
  describeBackup,
  filterCharacters,
  formatBytes,
  formatDiaryDay,
  formatRelativeTime,
  initials,
  needsUserName,
  userNameSaved,
  normalizeCharacter,
  normalizeCharacters,
  normalizeDetailItems,
  normalizeJournalDay,
  normalizeJournalDays,
  NEW_HOME,
  HOME_PRESET,
  residenceChoices,
  normalizeSnapshots,
  normalizeTags,
  normalizeUserName,
} from "./model.js";

const elements = {
  grid: $("#character-grid"),
  welcome: $("#first-chat"),
  tagBar: $("#tag-bar"),
  tagSuggestions: $("#board-tag-suggestions"),
  empty: $("#empty-state"),
  notice: $("#notice"),
  search: $("#character-search"),
  gridView: $("#view-grid"),
  listView: $("#view-list"),
  refresh: $("#refresh"),
  summary: $("#fleet-summary"),
  pulse: $("#fleet-pulse"),
  drawer: $("#detail-drawer"),
  shade: $("#drawer-shade"),
  drawerName: $("#drawer-name"),
  drawerIdentity: $("#drawer-identity"),
  drawerMetaChips: $("#drawer-meta-chips"),
  drawerEnter: $("#drawer-enter"),
  detailContent: $("#detail-content"),
  review: $("#drawer-review"),
  approve: $("#approve-open"),
  approveError: $("#approve-error"),
  reviewDialog: $("#review-dialog"),
  reviewDialogName: $("#review-dialog-name"),
  reviewDialogApprove: $("#review-dialog-approve"),
  reviewDialogStudio: $("#review-dialog-studio"),
  reviewDialogError: $("#review-dialog-error"),
  importDialog: $("#import-dialog"),
  profileDialog: $("#profile-dialog"),
  brainDialog: $("#brain-dialog"),
  connectionDialog: $("#connection-dialog"),
  archiveDialog: $("#archive-dialog"),
  restoreDialog: $("#restore-dialog"),
  toastRegion: $("#toast-region"),
  exportButton: $("#drawer-export"),
  exportError: $("#export-error"),
  exportDialog: $("#export-dialog"),
};

const state = {
  characters: [],
  downloads: undefined,
  selectedId: null,
  tab: "journal",
  detailCache: new Map(),
  detailRequest: null,
  listRequest: null,
  view: readView(),
  // the parked character the approval dialog is asking about, and the room the
  // user was trying to open when it got in the way
  reviewId: null,
  pendingRoom: null,
  exporting: false,
  exportReviewId: null,
  // the diary's own place in the book: which day list page, or which day's
  // page is open — reset whenever a different character's drawer opens
  journal: { view: "days", page: 0, day: null },
  // active switchboard filters: SillyTavern-style tag pills (AND) + running block
  activeTags: [],
  activeBlock: "",
  savingTags: false,
};

function readView() {
  try { return localStorage.getItem("yurios.dashboard.view") === "list" ? "list" : "grid"; }
  catch { return "grid"; }
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

// this page's toast region, bound once so the ~30 call sites below stay as they were
const toast = (message, type = "success") => showToast(elements.toastRegion, message, type);

function portrait(character, className = "portrait") {
  const node = element("span", { className, attrs: { "aria-hidden": "true" } });
  if (character.avatarUrl) {
    const image = element("img", { attrs: { src: character.avatarUrl, alt: "", loading: "lazy" } });
    /* Grid view shows the card art whole rather than cropped to a circle, so
     * whatever the artwork's own shape leaves over is filled with a blurred
     * copy of itself instead of a bar of background. encodeURI keeps the
     * registry's URL from ending the url() string it lands in. */
    node.classList.add("has-art");
    node.style.setProperty("--portrait-art", `url("${encodeURI(character.avatarUrl)}")`);
    image.addEventListener("error", () => {
      node.classList.remove("has-art");
      node.style.removeProperty("--portrait-art");
      node.replaceChildren(document.createTextNode(initials(character.name)));
    }, { once: true });
    node.append(image);
  } else {
    node.textContent = initials(character.name);
  }
  return node;
}

/* Where a character can be opened (world/host.py). Three clients, one runtime:
 * the 3D sanctuary, the Live2D body (SPEC §6.6) and the bodyless text room
 * (SPEC §6.7). Every one of them is character-scoped by its path, which is what
 * shared/runtime.js reads to aim the API and socket calls. */
function rooms(character) {
  const base = `/characters/${encodeURIComponent(character.id)}`;
  return {
    sanctuary: `${base}/sanctuary/`, live2d: `${base}/live2d`, text: `${base}/text/`,
    // …and the one way in that is not a room: the debug page, which reads her
    // files rather than talking to her (SPEC §24.3).
    mind: `${base}/mind`,
  };
}

/* Her on the desktop (SPEC §6.5): the host spawns a frameless window of its
 * own, on the screen of the machine it runs on — so the button is only offered
 * to a board opened on that machine, which is also the only place the host
 * will do it from. A paired phone would be putting her on a screen it cannot see. */
const ON_THIS_MACHINE = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);

function statusChip(character) {
  const chip = element("span", { className: "status-chip" },
    element("i", { className: "status-dot", attrs: { "aria-hidden": "true" } }),
    document.createTextNode(character.stateMeta.label));
  chip.style.setProperty("--state-color", character.stateMeta.color);
  return chip;
}

/* The mark on a tile with something waiting behind it (SPEC §32.5).
 *
 * She only ever gets here by passing Gate 2 — two or three interrupts a day,
 * against a budget she spends carefully — so this is a rare mark, and it is
 * allowed to be loud. It is also, deliberately, not a number for its own sake:
 * "3" says nothing, "3 waiting · a picture" says why you would click. */
function unreadBadge(character) {
  const { count, selfies } = character.unread;
  if (!count) return null;
  const what = selfies === count ? (count === 1 ? "a picture" : "pictures")
    : selfies ? "and a picture" : (count === 1 ? "a message" : "messages");
  const label = `${count} waiting · ${what}`;
  const badge = element("span", {
    className: "unread-badge",
    attrs: { title: `${character.name} reached out — ${label}`,
      "aria-label": `${character.name} reached out: ${label}` },
  }, icon(selfies === count ? "selfie" : "message"),
     element("span", { className: "unread-count", text: String(count) }));
  if (selfies) badge.classList.add("has-selfie");
  return badge;
}

const CARD_TAG_CAP = 4;

function isTagActive(tag) {
  const key = String(tag || "").toLocaleLowerCase();
  return state.activeTags.some((item) => item.toLocaleLowerCase() === key);
}

function isBlockActive(name) {
  return Boolean(state.activeBlock)
    && state.activeBlock.toLocaleLowerCase() === String(name || "").toLocaleLowerCase();
}

function toggleTagFilter(tag) {
  const clean = String(tag || "").trim();
  if (!clean) return;
  const key = clean.toLocaleLowerCase();
  const exists = state.activeTags.some((item) => item.toLocaleLowerCase() === key);
  state.activeTags = exists
    ? state.activeTags.filter((item) => item.toLocaleLowerCase() !== key)
    : [...state.activeTags, clean];
  renderCharacters();
}

function toggleBlockFilter(name) {
  const clean = String(name || "").trim();
  if (!clean) return;
  state.activeBlock = isBlockActive(clean) ? "" : clean;
  renderCharacters();
}

function clearFilters() {
  state.activeTags = [];
  state.activeBlock = "";
  elements.search.value = "";
  renderCharacters();
}

function blockBadges(character) {
  const shown = (character.blocks || []).filter((item) =>
    item.active || (character.reviewRequired && !item.error));
  if (!shown.length) return null;
  return element("div", { className: "card-blocks", attrs: { "aria-label": "Blocks" } },
    ...shown.map((block) => {
      const active = isBlockActive(block.name);
      const cls = `block-pill${block.active ? "" : " is-off"}${active ? " is-selected" : ""}`;
      const stagePart = block.stage ? ` · ${block.stage}` : (!block.active ? " · off" : "");
      const titleText = block.active
        ? `Running block: ${block.title} (${block.name})${block.stage ? ` — stage: ${block.stage}` : ""}. Click to filter.`
        : `Block (off until reviewed): ${block.title} (${block.name})`;
      const pill = element("button", {
        className: cls,
        attrs: {
          type: "button",
          "data-action": block.active ? "filter-block" : "details",
          "data-block": block.name,
          "aria-pressed": block.active ? String(active) : undefined,
          title: titleText,
        },
      },
        element("span", { className: "block-mark", text: block.active ? "◆" : "◇", attrs: { "aria-hidden": "true" } }),
        element("span", { className: "block-name", text: block.name.toUpperCase() }),
        ...(stagePart ? [element("span", { className: "block-stage", text: stagePart })] : []));
      return pill;
    }));
}

function tagBadges(character) {
  const tags = character.tags || [];
  const cap = state.view === "list" ? tags.length : CARD_TAG_CAP;
  const visible = tags.slice(0, cap);
  const overflow = tags.length - visible.length;
  const children = visible.map((tag) => {
    const active = isTagActive(tag);
    return element("button", {
      className: `tag-pill${active ? " is-selected" : ""}`,
      text: tag,
      attrs: {
        type: "button",
        "data-action": "filter-tag",
        "data-tag": tag,
        "aria-pressed": String(active),
        title: `Filter by tag: ${tag}`,
      },
    });
  });
  if (overflow > 0) {
    children.push(element("button", {
      className: "tag-pill tag-pill-more",
      text: `+${overflow}`,
      attrs: {
        type: "button",
        "data-action": "edit-tags",
        title: `${overflow} more tag${overflow === 1 ? "" : "s"} — click to view or edit tags`,
      },
    }));
  }
  children.push(element("button", {
    className: "tag-pill tag-pill-add",
    text: tags.length ? "+" : "+ tag",
    attrs: {
      type: "button",
      "data-action": "edit-tags",
      "aria-label": `Edit tags for ${character.name}`,
      title: `Add or edit tags for ${character.name}`,
    },
  }));
  return element("div", { className: "card-tags", attrs: { "aria-label": "Tags" } }, ...children);
}

// Keep the usual three entrances. The shortcut lives on the card, so coming
// back to a house with several characters never sends you into the wrong room.
function updateShortcut(card, character) {
  const last = lastChat(character);
  const link = $(".last-chat", card);
  link.hidden = !last;
  if (!last) { link.removeAttribute("href"); return; }
  const mode = { sanctuary: "3D", live2d: "Live2D", text: "Text" }[last.room];
  link.href = rooms(character)[last.room];
  link.setAttribute("aria-label", `Continue with ${character.name} in ${mode}`);
  link.replaceChildren(element("strong", { text: "Continue" }), icon("arrow"),
    element("span", { text: `${mode} · ${formatRelativeTime(last.at)}` }));
}

function showWelcome() {
  const panel = elements.welcome;
  const c = elements.notice.hidden && welcomeCharacter(state.characters);
  const single = state.characters.length === 1;
  const first = panel.hidden;
  panel.hidden = !c;
  if (!c) return;
  const transfer = state.downloads?.find(d => d.model === c.model);
  const checking = c.model.startsWith("gguf/") && !state.downloads;
  const ready = canChat(c);
  const room = $("#welcome-room");
  const text = $("#welcome-text");
  let note = "Choose a character below to start a conversation.";
  if (single) {
    if (!ready) note = "Check the character’s status below before starting a chat.";
    else if (checking) note = state.downloads === null
      ? "Can’t check the model yet. Make sure YuriOS is running. We’ll keep checking."
      : "Checking the chat model…";
    else if (transfer?.state === "failed") note = "The model needs attention. See the download notice above.";
    else if (transfer) note = "Getting the model ready. You can follow the progress above.";
    else note = "Open the 3D world or choose text only. A simple hello is a good start.";
  }
  if ($("#welcome-note").textContent !== note) $("#welcome-note").textContent = note;
  room.hidden = text.hidden = !single || !ready || checking || !!transfer;
  if (!room.hidden) {
    room.href = rooms(c).sanctuary;
    if (room.textContent !== `Talk to ${c.name}`) room.textContent = `Talk to ${c.name}`;
    text.href = rooms(c).text;
  }
  if (first && document.activeElement === document.body && !$("dialog[open]")) {
    (room.hidden ? $("#welcome-title") : room).focus();
  }
}

function updateVisit() {
  showWelcome();
  for (const card of elements.grid.querySelectorAll("[data-character-id]")) {
    const character = state.characters.find(c => c.id === card.dataset.characterId);
    if (character) updateShortcut(card, character);
  }
}

function characterCard(character) {
  const card = element("article", { className: "character-card", attrs: { "data-character-id": character.id } });
  card.style.setProperty("--character-accent", character.accent);

  // The badge sits with the status chip because they answer the same question
  // from two sides: the chip is what she is doing, the badge is what she did
  // while you were not here.
  const waiting = unreadBadge(character);
  const top = element("div", { className: "card-top" }, portrait(character),
    ...(waiting ? [waiting] : []), statusChip(character));
  if (waiting) card.classList.add("has-unread");
  const blocksRow = blockBadges(character);
  const b = character.budget;
  const budgetSpent = Boolean(b?.spent) || (b?.daily_tokens > 0 && b.spent_tokens >= b.daily_tokens);
  const budgetHits = Number(b?.recent_hits || 0);
  const budgetNote = (budgetSpent || budgetHits >= 2)
    ? element("p", {
        className: "card-budget-warn",
        text: budgetSpent
          ? (budgetHits >= 2
              ? `Daily token cap hit (${budgetHits}× in 7d) — raise MIND_DAILY_TOKENS in Settings`
              : "Daily token cap hit — her thinking waits for midnight (Settings → Mind)")
          : `Daily token cap hit ${budgetHits}× this week — raise MIND_DAILY_TOKENS in Settings`,
      })
    : null;
  const body = element("div", { className: "card-body" },
    element("h2", { text: character.name }),
    element("a", { className: "last-chat" }),
    element("span", { className: "card-id", text: `ID / ${character.id}` }),
    ...(blocksRow ? [blocksRow] : []),
    ...(budgetNote ? [budgetNote] : []),
    element("p", { className: "card-description", text: character.description }),
    tagBadges(character));

  const switchLabel = (key, label, checked, { disabled = false, title = "" } = {}) => {
    const attrs = { type: "checkbox", "data-action": "control", "data-control": key,
      "aria-label": `Toggle ${character.name}'s ${label}` };
    if (disabled) attrs.disabled = "";
    const toggle = element("input", { attrs });
    toggle.checked = checked;
    const wrap = element("label", { className: "loop-control" }, toggle,
      element("span", { className: "switch", attrs: { "aria-hidden": "true" } }),
      element("span", { className: "loop-label" }, document.createTextNode(label)));
    if (title) wrap.title = title;
    if (disabled) wrap.classList.add("is-inert");
    return wrap;
  };
  const loopLabel = (key, label) =>
    switchLabel(key, label, character.loops[key]);
  // Off here does not silence her — she still reaches out, it is still filed in
  // her inbox and still badges this tile. It only withholds the desktop push.
  // Never locked (SPEC §18.4.6): with the house switch off her answer is still
  // hers to set, so the toggle stays live and says that nothing rings for now.
  const notifyLabel = () => switchLabel("notify", "Notify", character.notify.enabled, {
    title: notifyTitle(character),
  });
  // Her hands (SPEC §26.1): whether she may use a tool at all — in a reply,
  // and on her own. In series with the house switch, and inert-with-a-reason when the
  // house has not installed the capability — the doorbell's rule exactly.
  // Turning it off lands before her next tick and never restarts her, which is
  // what makes it a kill switch rather than a setting.
  const handsLabel = () => switchLabel("hands", "Hands", character.hands.enabled, {
    disabled: !character.hands.available,
    title: character.hands.available
      ? `Let ${character.name} use her tools — when she answers you, and on her own between conversations. Off, she has none anywhere.`
      : "Tool use is off for this node — open the gear, turn on MIND_TOOLS_ENABLED and tick the hands she may use in MIND_TOOL_ALLOWLIST.",
  });
  const details = element("button", {
    className: "open-detail",
    attrs: { type: "button", "data-action": "details", "aria-label": `Inspect ${character.name}`, title: "Inspect details" },
  }, icon("tune"));
  const enter = element("a", {
    className: "enter-character",
    text: "Enter",
    attrs: { href: rooms(character).sanctuary, "aria-label": `Enter ${character.name}'s sanctuary` },
  });
  enter.append(icon("arrow"));
  // …and the two other ways into the same runtime (SPEC §6.6, §6.7): the Live2D
  // body, and the text room for when a GPU is not what you have.
  const way = (name, label, href) => element("a", {
    className: "card-way",
    attrs: { href, title: label, "aria-label": `${label} — ${character.name}` },
  }, icon(name));
  // The mind page is not a room and carries `data-no-gate`: it reads her files
  // rather than talking to her, so it works on a parked character — who is
  // precisely the one you want to look inside before deciding about her.
  const debug = way("mind", "Debug mind", rooms(character).mind);
  debug.setAttribute("data-no-gate", "");
  // Not a room you walk into but one that comes out to you: a button, because
  // it asks the host to do something rather than taking you anywhere.
  const desktop = ON_THIS_MACHINE ? [element("button", {
    className: "card-way",
    attrs: { type: "button", "data-action": "desktop", title: "On the desktop",
      "aria-label": `Float ${character.name} on the desktop` },
  }, icon("desktop"))] : [];
  const ways = element("div", { className: "card-ways" }, enter,
    way("live2d", "Live2D body", rooms(character).live2d),
    way("text", "Text only", rooms(character).text),
    ...desktop,
    debug);
  const controls = element("div", { className: "loop-stack" },
    loopLabel("mind", "Mind"), loopLabel("utility", "Utility"), loopLabel("dream", "Dream"),
    handsLabel(), notifyLabel());
  const footer = element("div", { className: "card-footer" }, controls, ways, details);
  card.append(top, body, footer);
  updateShortcut(card, character);
  return card;
}

function renderSkeletons() {
  elements.grid.replaceChildren(...Array.from({ length: 4 }, () =>
    element("div", { className: "skeleton", attrs: { "aria-hidden": "true" } },
      element("i"), element("i"), element("i"))));
}

function renderTagBar() {
  const blocks = collectBoardBlocks(state.characters);
  const tags = collectBoardTags(state.characters);
  if (elements.tagSuggestions) {
    elements.tagSuggestions.replaceChildren(...tags.map((item) =>
      element("option", { attrs: { value: item.tag } })));
  }
  if (!elements.tagBar) return;
  const hasFilters = Boolean(state.activeBlock) || state.activeTags.length > 0;
  if (!blocks.length && !tags.length && !hasFilters) {
    elements.tagBar.hidden = true;
    elements.tagBar.replaceChildren();
    return;
  }
  const nodes = [];
  if (blocks.length || state.activeBlock) {
    const blockList = [...blocks];
    if (state.activeBlock && !blockList.some((b) => isBlockActive(b.name))) {
      blockList.unshift({ name: state.activeBlock, title: state.activeBlock, count: 0 });
    }
    nodes.push(element("span", { className: "tag-bar-label", text: "Blocks" }));
    for (const item of blockList) {
      const active = isBlockActive(item.name);
      nodes.push(element("button", {
        className: `block-pill${active ? " is-selected" : ""}`,
        attrs: {
          type: "button",
          "data-filter-block": item.name,
          "aria-pressed": String(active),
          title: `Show characters running ${item.title} (${item.name})`,
        },
      },
        element("span", { className: "block-mark", text: "◆", attrs: { "aria-hidden": "true" } }),
        element("span", { className: "block-name", text: item.name.toUpperCase() }),
        element("span", { className: "pill-count", text: String(item.count) })));
    }
  }
  if ((blocks.length || state.activeBlock) && (tags.length || state.activeTags.length)) {
    nodes.push(element("span", { className: "tag-bar-sep", attrs: { "aria-hidden": "true" } }));
  }
  if (tags.length || state.activeTags.length) {
    const tagList = [...tags];
    for (const activeTag of state.activeTags) {
      if (!tagList.some((t) => t.key === activeTag.toLocaleLowerCase())) {
        tagList.unshift({ tag: activeTag, key: activeTag.toLocaleLowerCase(), count: 0 });
      }
    }
    nodes.push(element("span", { className: "tag-bar-label", text: "Tags" }));
    for (const item of tagList) {
      const active = isTagActive(item.tag);
      nodes.push(element("button", {
        className: `tag-pill${active ? " is-selected" : ""}`,
        attrs: {
          type: "button",
          "data-filter-tag": item.tag,
          "aria-pressed": String(active),
        },
      },
        document.createTextNode(item.tag),
        element("span", { className: "pill-count", text: String(item.count) })));
    }
  }
  if (hasFilters) {
    nodes.push(element("button", {
      className: "tag-bar-clear",
      text: "Clear filters",
      attrs: { type: "button", "data-clear-filters": "" },
    }));
  }
  elements.tagBar.replaceChildren(...nodes);
  elements.tagBar.hidden = false;
}

function renderCharacters() {
  renderTagBar();
  showWelcome();
  const hasFilter = Boolean(elements.search.value.trim()) || Boolean(state.activeBlock) || state.activeTags.length > 0;
  const shown = filterCharacters(state.characters, elements.search.value, {
    tags: state.activeTags,
    block: state.activeBlock,
  });
  elements.grid.classList.toggle("list", state.view === "list");
  elements.grid.replaceChildren(...shown.map(characterCard));
  elements.empty.hidden = state.characters.length > 0 || hasFilter;

  if (!shown.length && state.characters.length) {
    const clearButton = element("button", {
      className: "detail-retry",
      text: "Clear filters",
      attrs: { type: "button", "data-clear-filters": "" },
    });
    clearButton.addEventListener("click", clearFilters);
    elements.grid.append(element("div", { className: "detail-placeholder" },
      document.createTextNode("No characters match this filter."),
      clearButton));
  }
  const active = state.characters.filter((character) => character.loopEnabled).length;
  elements.summary.textContent = `${state.characters.length} registered / ${active} loops active`;
  elements.pulse.classList.toggle("live", state.characters.length > 0);
  elements.grid.setAttribute("aria-busy", "false");
}

async function loadCharacters({ quiet = false } = {}) {
  state.listRequest?.abort();
  const request = new AbortController();
  state.listRequest = request;
  if (!quiet) {
    elements.empty.hidden = true;
    renderSkeletons();
  }
  elements.refresh.classList.add("loading");
  elements.notice.hidden = true;
  elements.grid.setAttribute("aria-busy", "true");
  try {
    state.characters = normalizeCharacters(await charactersApi.list({ signal: request.signal }));
    renderCharacters();
    syncDrawer();
  } catch (error) {
    if (error.name === "AbortError") return;
    if (!quiet) elements.grid.replaceChildren();
    elements.welcome.hidden = true;
    const retry = element("button", { className: "button button-quiet", text: "Try again",
      attrs: { type: "button" } });
    retry.onclick = () => { elements.refresh.focus(); loadCharacters({ quiet: true }); };
    const summary = [401, 403].includes(error.status)
      ? "Open YuriOS again on this computer to sign in, then try again."
      : "Couldn’t load your characters. Check that YuriOS is running, then try again.";
    elements.notice.replaceChildren(element("p", { text: summary }), retry,
      element("details", {}, element("summary", { text: "Technical details" }),
        element("p", { text: errorMessage(error) })));
    elements.notice.hidden = false;
    elements.empty.hidden = true;
    elements.summary.textContent = "node unavailable";
    elements.pulse.classList.remove("live");
    elements.grid.setAttribute("aria-busy", "false");
  } finally {
    if (state.listRequest === request) elements.refresh.classList.remove("loading");
  }
}

async function setLoop(id, key, enabled, input) {
  const character = state.characters.find((item) => item.id === id);
  if (!character) return;
  input.disabled = true;
  // `notify` is not a loop and does not live in the same bag on the record.
  const set = (value) => {
    // `notify` is not a loop and does not live in the same bag on the record;
    // `hands` is one, but it is also mirrored under its own key so the tile can
    // read the house switch beside it.
    if (key === "notify") character.notify.enabled = value;
    else character.loops[key] = value;
    if (key === "hands") character.hands.enabled = value;
    if (key === "mind") character.loopEnabled = value;
  };
  set(enabled);
  renderCharacters();
  const renderedInput = $(`[data-character-id="${CSS.escape(id)}"] [data-control="${key}"]`, elements.grid);
  if (renderedInput) renderedInput.disabled = true;
  try {
    const payload = key === "mind"
      ? await charactersApi.setLoop(id, enabled)
      : await charactersApi.setControls(id, { [key]: enabled });
    const updated = normalizeCharacter(payload?.character ?? payload);
    if (updated?.id === id) Object.assign(character, updated);
    toast(key === "notify"
      ? (!enabled
        ? `${character.name} will reach out to her inbox only — no desktop notification.`
        : character.notify.available
          ? `${character.name} can raise a desktop notification when she reaches out.`
          : `Saved. ${character.name} will ring once desktop notifications are on for this node (gear › Channels).`)
      : key === "hands"
        ? (enabled
          ? `${character.name} may reach for a tool while working her own goals.`
          : `${character.name}'s next autonomous tool call will be denied. Anything already running finishes.`)
        : `${character.name}'s ${key} work ${enabled ? "enabled" : "disabled"}.`);
  } catch (error) {
    set(!enabled);
    toast(`${key === "notify" ? "Notification" : key === "hands" ? "Hands" : "Loop"} change failed: `
      + `${errorMessage(error)}`, "error");
  }
  renderCharacters();
  syncDrawer();
}

function setView(view) {
  state.view = view;
  elements.gridView.setAttribute("aria-pressed", String(view === "grid"));
  elements.listView.setAttribute("aria-pressed", String(view === "list"));
  try { localStorage.setItem("yurios.dashboard.view", view); } catch { /* storage may be disabled */ }
  renderCharacters();
}

function selectedCharacter() {
  return state.characters.find((character) => character.id === state.selectedId);
}

function renderDrawerMetaChips(character) {
  const slot = elements.drawerMetaChips;
  if (!slot) return;
  const sections = [];

  if (character.blocks.length) {
    const manageHref = `/settings/${characterSettingsHash(character.id, "blocks")}`;
    const blockList = element("div", { className: "drawer-chip-list" },
      ...character.blocks.map((block) => {
        const cls = `block-pill${block.error ? " is-error" : !block.active ? " is-off" : ""}`;
        const suffix = block.error ? " · error"
          : !block.active ? " · off"
          : block.stage ? ` · ${block.stage}` : "";
        return element("a", {
          className: cls,
          attrs: {
            href: manageHref,
            title: `${block.title} (${block.name})${suffix} — open block settings`,
          },
        },
          element("span", { className: "block-mark", text: block.active ? "◆" : "◇", attrs: { "aria-hidden": "true" } }),
          element("span", { className: "block-name", text: block.name.toUpperCase() }),
          ...(suffix ? [element("span", { className: "block-stage", text: suffix })] : []));
      }));
    sections.push(element("div", { className: "drawer-chip-group" },
      element("div", { className: "drawer-chip-head" },
        element("span", { text: "Blocks" }),
        element("a", { text: "Manage", attrs: { href: manageHref } })),
      blockList));
  }

  const tagChips = character.tags.map((tag) =>
    element("span", { className: "tag-chip" },
      element("span", { text: tag }),
      element("button", {
        className: "tag-chip-remove",
        text: "×",
        attrs: {
          type: "button",
          "data-remove-tag": tag,
          "aria-label": `Remove tag ${tag}`,
          title: `Remove ${tag}`,
          disabled: state.savingTags ? "" : undefined,
        },
      })));

  const tagInput = element("input", {
    className: "drawer-tag-input",
    attrs: {
      id: "drawer-tag-input",
      type: "text",
      maxlength: "120",
      list: "board-tag-suggestions",
      placeholder: character.tags.length ? "Add tag…" : "Add tags (slowburn, fantasy, female…)",
      autocomplete: "off",
      disabled: state.savingTags ? "" : undefined,
    },
  });
  const addButton = element("button", {
    className: "button button-quiet drawer-tag-add",
    text: "Add",
    attrs: { type: "submit", disabled: state.savingTags ? "" : undefined },
  });
  const tagForm = element("form", {
    className: "drawer-tag-form",
    attrs: { "data-tag-form": "" },
  }, tagInput, addButton);

  sections.push(element("div", { className: "drawer-chip-group" },
    element("div", { className: "drawer-chip-head" },
      element("span", { text: "Tags" }),
      element("small", { text: "Enter or comma to add" })),
    element("div", { className: "drawer-chip-list" },
      ...(tagChips.length ? tagChips : [element("span", { className: "drawer-chip-empty", text: "No tags yet" })])),
    tagForm));

  slot.replaceChildren(...sections);
}

async function updateCharacterTags(id, nextTags, { focusInput = false } = {}) {
  const character = state.characters.find((item) => item.id === id);
  if (!character || state.savingTags) return;
  const cleaned = normalizeTags(nextTags);
  const previous = [...character.tags];
  if (cleaned.length === previous.length && cleaned.every((t, i) => t === previous[i])) return;
  state.savingTags = true;
  character.tags = cleaned;
  renderCharacters();
  if (state.selectedId === id) renderDrawerMetaChips(character);
  try {
    const response = await charactersApi.setTags(id, cleaned);
    const updated = normalizeCharacter(response?.character ?? { ...character.raw, tags: cleaned, id });
    if (updated?.id === id) Object.assign(character, updated);
  } catch (error) {
    character.tags = previous;
    toast(`Could not save tags: ${errorMessage(error)}`, "error");
  } finally {
    state.savingTags = false;
    renderCharacters();
    if (state.selectedId === id) {
      renderDrawerMetaChips(character);
      if (focusInput) $("#drawer-tag-input")?.focus();
    }
  }
}

function addTagsFromInput(input) {
  const character = selectedCharacter();
  if (!character || !input) return;
  const additions = normalizeTags(input.value);
  if (!additions.length) {
    input.value = "";
    return;
  }
  input.value = "";
  void updateCharacterTags(character.id, [...character.tags, ...additions], { focusInput: true });
}

function syncDrawer() {
  const character = selectedCharacter();
  if (!character) {
    if (state.selectedId) closeDrawer();
    return;
  }
  elements.drawerName.textContent = character.name;
  const where = rooms(character);
  const studio = `/studio/?character=${encodeURIComponent(character.id)}`;
  elements.drawerEnter.href = where.sanctuary;
  $("#drawer-live2d").href = where.live2d;
  $("#drawer-text").href = where.text;
  $("#drawer-mind").href = where.mind;
  $("#drawer-memory").href = where.text + "#memory";
  $("#drawer-studio").href = studio;
  $("#drawer-settings").replaceChildren(...CHARACTER_TABS.map(({ id, title }) =>
    element("a", { text: title, attrs: { href: `/settings/${characterSettingsHash(character.id, id)}` } })));
  // Her rooms open either way — they are worth a look before you decide — but
  // while she is parked they open onto nothing, and this says why (SPEC §28).
  elements.review.hidden = !character.reviewRequired;
  $("#review-studio").href = studio;
  const reviewBlocks = $("#review-blocks");
  if (character.reviewRequired) showCardBlocks(character.id, reviewBlocks);
  else if (reviewBlocks) {
    reviewBlocks.dataset.forCharacter = "";
    reviewBlocks.replaceChildren();
    reviewBlocks.hidden = true;
  }
  elements.drawerIdentity.style.setProperty("--character-accent", character.accent);
  // formatRelativeTime says "no recent activity" for a missing date, which
  // does not take an "updated" in front of it.
  const seen = character.updatedAt
    ? `updated ${formatRelativeTime(character.updatedAt)}` : formatRelativeTime(null);
  const worlds = worldsBoard ? worldsBoard.listWorlds() : [];
  const residenceRow = element("div", { className: "drawer-residence-row" });
  const currentWorldObj = worlds.find((w) => w.id === character.residence?.world);
  const residenceLabel = character.residence?.world
    ? `Lives in: ${currentWorldObj?.name || character.residence.world}${character.residence.unit ? ` · ${character.residence.unit}` : ""}`
    : "Not placed in a world";
  const moveToggle = element("button", {
    className: "drawer-residence-toggle",
    attrs: { type: "button" },
  }, character.residence?.world ? "Move" : "Assign");
  const moveForm = element("form", { className: "drawer-residence-form" });
  moveForm.hidden = true;
  const choices = residenceChoices(worlds, character);
  const worldSelect = element("select", { attrs: { "aria-label": "World" } },
    ...choices.options.map((option) => element("option", {
      attrs: { value: option.value, ...(option.value === choices.selected ? { selected: "selected" } : {}) },
    }, option.label)));
  const unitInput = element("input", {
    attrs: {
      type: "text",
      placeholder: "Auto unit",
      value: choices.selected === character.residence?.world ? character.residence?.unit || "" : "",
      "aria-label": "Unit",
    },
  });
  // A unit is named within one World: choosing another drops it, so the new World picks her one of its own.
  worldSelect.addEventListener("change", () => {
    unitInput.value = worldSelect.value === character.residence?.world ? character.residence?.unit || "" : "";
  });
  const saveMove = element("button", { className: "button button-primary", attrs: { type: "submit" } }, "Save");
  moveForm.append(worldSelect, unitInput, saveMove);
  moveToggle.addEventListener("click", () => {
    moveForm.hidden = !moveForm.hidden;
  });
  moveForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    setBusy(saveMove, true, "Saving...");
    try {
      let world = worldSelect.value;
      if (world === NEW_HOME) {
        // Her home does not exist yet: make it as the World wizard would, then move her in.
        const made = await worldsApi.create({ name: choices.newHome.name, preset: HOME_PRESET, clock_mode: "realtime", start: true });
        world = made?.world?.id || "";
        if (!world) throw new Error("Her home was not made");
        if (made?.warning) toast(`${choices.newHome.name}: ${made.warning}`);
      }
      const res = await worldsApi.setResidence(character.id, world, unitInput.value.trim());
      character.residence = {
        world: res?.residence?.world || "",
        unit: res?.residence?.unit || "",
      };
      syncDrawer();
      worldsBoard?.refresh?.();
      toast(character.residence.world
        ? `${character.name} moved to ${character.residence.world}${character.residence.unit ? ` · ${character.residence.unit}` : ""}`
        : `${character.name} removed from world`);
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(saveMove, false, "Saving...");
    }
  });
  residenceRow.append(
    element("small", { className: "drawer-residence", text: residenceLabel }),
    ...(worlds.length > 0 || character.residence?.world ? [moveToggle, moveForm] : []),
  );
  elements.drawerIdentity.replaceChildren(
    portrait(character),
    element("div", { className: "drawer-meta" },
      statusChip(character),
      element("small", { text: `${seen} / ${character.model}` }),
      residenceRow));
  renderDrawerMetaChips(character);
}

let drawerOpener;
function setDrawerModal(open) {
  for (const el of $$(".topbar, main.workspace, #model-downloads")) el.inert = open;
  elements.drawer.inert = !open;
}

function openDrawer(id, { focusTags = false } = {}) {
  if (!elements.drawer.classList.contains("open")) drawerOpener = document.activeElement;
  if (state.selectedId !== id) state.journal = { view: "days", page: 0, day: null };
  state.selectedId = id;
  elements.approveError.textContent = "";      // last character's start failure
  elements.exportError.textContent = "";
  syncDrawer();
  setDrawerModal(true);
  elements.drawer.classList.add("open");
  elements.drawer.setAttribute("aria-hidden", "false");
  elements.shade.hidden = false;
  document.body.style.overflow = "hidden";
  loadDetail(state.tab);
  const close = $("#drawer-close");
  (focusTags ? ($("#drawer-tag-input") || close) : close).focus();
}

function closeDrawer() {
  state.detailRequest?.abort();
  const opened = elements.drawer.classList.contains("open");
  setDrawerModal(false);
  if (opened) (drawerOpener?.isConnected && drawerOpener !== document.body
    ? drawerOpener : elements.grid).focus();
  elements.drawer.classList.remove("open");
  elements.drawer.setAttribute("aria-hidden", "true");
  elements.shade.hidden = true;
  document.body.style.overflow = "";
  state.selectedId = null;
}

async function exportCharacter(id, acknowledged = false) {
  if (!id || state.exporting) return;
  state.exporting = true;
  elements.exportError.textContent = "";
  setBusy(elements.exportButton, true, "Exporting…");
  try {
    const result = await studioApi.exportCard(id, { fit: "none", acknowledged });
    const url = URL.createObjectURL(result.blob);
    const anchor = element("a", { attrs: { href: url, download: result.filename } });
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`${result.filename} — download started.`);
  } catch (error) {
    const reviewable = error instanceof ApiError && (error.code === "review_required"
      || (error.code === "leak" && error.overlaps.length));
    if (!(error instanceof ApiError && error.code === "review_required")) {
      const message = `Export failed: ${errorMessage(error)}`;
      if (state.selectedId === id) elements.exportError.textContent = message;
      toast(message, "error");
    }
    if (reviewable) {
      // A leak opens the same dialog, to show where it is, with no way past it.
      const review = exportReview(error);
      state.exportReviewId = review.canOverride ? id : null;
      $("#export-review-title").textContent = review.title;
      $("#export-review-copy").textContent = error.message;
      $("#export-review-list").replaceChildren(...review.items);
      const confirm = $("#export-review-confirm");
      confirm.textContent = review.confirm;
      confirm.hidden = !review.canOverride;
      $("#export-review-studio").href = `/studio/?character=${encodeURIComponent(id)}`;
      openModal(elements.exportDialog);
    }
  } finally {
    state.exporting = false;
    setBusy(elements.exportButton, false, "Exporting…");
  }
}

function selectTab(tab) {
  state.tab = tab;
  $$('[role="tab"]', $("#detail-tabs")).forEach((button) =>
    button.setAttribute("aria-selected", String(button.dataset.tab === tab)));
  loadDetail(tab);
}

function detailCacheKey(id, tab) {
  return `${id}:${tab}`;
}

async function loadDetail(tab, force = false) {
  if (tab === "journal") return loadJournal(force);
  if (tab === "backups") return loadBackups(force);
  const character = selectedCharacter();
  if (!character) return;
  const id = character.id;
  const key = detailCacheKey(id, tab);
  if (!force && state.detailCache.has(key)) {
    renderDetail(tab, state.detailCache.get(key));
    return;
  }
  state.detailRequest?.abort();
  state.detailRequest = new AbortController();
  elements.detailContent.replaceChildren(element("div", { className: "detail-placeholder", text: `Loading ${tab}...` }));
  try {
    const payload = await charactersApi.detail(id, tab, { signal: state.detailRequest.signal });
    if (state.selectedId !== id || state.tab !== tab) return;
    state.detailCache.set(key, payload);
    renderDetail(tab, payload);
  } catch (error) {
    if (error.name === "AbortError") return;
    const retry = element("button", { className: "detail-retry", text: "Try again", attrs: { type: "button" } });
    retry.addEventListener("click", () => loadDetail(tab, true));
    elements.detailContent.replaceChildren(element("div", { className: "detail-error" },
      document.createTextNode(errorMessage(error)), element("br"), retry));
  }
}

const JOURNAL_ENTRY_CLAMP_CHARS = 260;

function journalCacheKey(id) {
  const { view, page, day } = state.journal;
  return view === "day" ? `${id}:journal:day:${day}` : `${id}:journal:days:${page}`;
}

async function loadJournal(force = false) {
  const character = selectedCharacter();
  if (!character) return;
  const id = character.id;
  const key = journalCacheKey(id);
  if (!force && state.detailCache.has(key)) {
    renderJournal(state.detailCache.get(key));
    return;
  }
  state.detailRequest?.abort();
  state.detailRequest = new AbortController();
  elements.detailContent.replaceChildren(element("div", { className: "detail-placeholder", text: "Loading journal..." }));
  try {
    const { view, page, day } = state.journal;
    const payload = view === "day"
      ? await charactersApi.journalDay(id, day, { signal: state.detailRequest.signal })
      : await charactersApi.journalDays(id, page, { signal: state.detailRequest.signal });
    if (state.selectedId !== id || state.tab !== "journal") return;
    state.detailCache.set(key, payload);
    renderJournal(payload);
  } catch (error) {
    if (error.name === "AbortError") return;
    const retry = element("button", { className: "detail-retry", text: "Try again", attrs: { type: "button" } });
    retry.addEventListener("click", () => loadJournal(true));
    elements.detailContent.replaceChildren(element("div", { className: "detail-error" },
      document.createTextNode(errorMessage(error)), element("br"), retry));
  }
}

function renderJournal(payload) {
  if (state.journal.view === "day") renderJournalDay(payload);
  else renderJournalDays(payload);
}

function renderJournalDays(payload) {
  const { days, page, hasMore, total } = normalizeJournalDays(payload);
  if (!days.length) {
    elements.detailContent.replaceChildren(element("div", { className: "detail-placeholder", text: "No journal entries yet." }));
    return;
  }
  const list = element("ol", { className: "diary-days" }, ...days.map((entry) =>
    element("li", {},
      element("button", { className: "diary-day-row", attrs: { type: "button", "data-open-day": entry.day } },
        element("span", { className: "diary-day-date", text: formatDiaryDay(entry.day, { weekday: "short", day: "numeric", month: "short", year: "numeric" }) }),
        element("span", { className: "diary-day-count", text: `${entry.count} ${entry.count === 1 ? "entry" : "entries"}` })))));
  const totalPages = Math.max(1, Math.ceil(total / 20));
  const pagerButton = (label, targetPage, disabled) => element("button", {
    className: "button button-quiet", text: label,
    attrs: { type: "button", "data-journal-page": String(targetPage), ...(disabled ? { disabled: "disabled" } : {}) },
  });
  const pager = element("div", { className: "diary-pager" },
    pagerButton("Newer", page - 1, page === 0),
    element("span", { className: "diary-pager-status", text: `Page ${page + 1} of ${totalPages}` }),
    pagerButton("Older", page + 1, !hasMore));
  elements.detailContent.replaceChildren(list, pager);
}

function diaryEntryRow(entry) {
  const clamp = entry.text.length > JOURNAL_ENTRY_CLAMP_CHARS;
  const textNode = element("p", { className: `diary-entry-text${clamp ? " clamped" : ""}`, text: entry.text });
  const children = [element("time", { text: entry.time }), textNode];
  if (clamp) children.push(element("button", {
    className: "diary-more", text: "Show more", attrs: { type: "button", "data-toggle-entry": "" },
  }));
  return element("li", { className: `diary-entry${entry.hers ? " diary-entry-hers" : ""}` }, ...children);
}

function renderJournalDay(payload) {
  const { day, entries } = normalizeJournalDay(payload);
  const header = element("div", { className: "diary-day-head" },
    element("button", { className: "button button-quiet", text: "← All days", attrs: { type: "button", "data-journal-back": "" } }),
    element("h3", { className: "diary-day-title", text: formatDiaryDay(day, { weekday: "long", day: "numeric", month: "long", year: "numeric" }) }));
  if (!entries.length) {
    elements.detailContent.replaceChildren(header, element("div", { className: "detail-placeholder", text: "No entries this day." }));
    return;
  }
  const list = element("ol", { className: "diary-entries" }, ...entries.map(diaryEntryRow));
  elements.detailContent.replaceChildren(header, list);
}

function toggleDiaryEntry(button) {
  const paragraph = button.previousElementSibling;
  const expanded = paragraph.classList.toggle("expanded");
  button.textContent = expanded ? "Show less" : "Show more";
}

function openJournalDay(day) {
  state.journal = { view: "day", page: state.journal.page, day };
  loadJournal();
}

function backToJournalDays() {
  state.journal = { view: "days", page: state.journal.page, day: null };
  loadJournal();
}

function changeJournalPage(page) {
  if (page < 0) return;
  state.journal = { view: "days", page, day: null };
  loadJournal();
}

function renderDetail(tab, payload) {
  if (tab === "context") {
    const entries = contextEntries(payload);
    if (!entries.length) {
      elements.detailContent.replaceChildren(element("div", { className: "detail-placeholder", text: "No context snapshot has been published." }));
      return;
    }
    const list = element("dl", { className: "context-sheet" });
    for (const row of entries) list.append(element("div", { className: "context-row" },
      element("dt", { text: row.key }), element("dd", { text: row.value || "-" })));
    const history = Array.isArray(payload?.history) ? payload.history : [];
    elements.detailContent.replaceChildren(contextChart(history), list);
    return;
  }
  const items = normalizeDetailItems(payload);
  if (!items.length) {
    elements.detailContent.replaceChildren(element("div", { className: "detail-placeholder", text: `No ${tab} entries yet.` }));
    return;
  }
  const list = element("ol", { className: "timeline" });
  for (const item of items) {
    const row = element("li", {},
      item.time ? element("time", { text: formatDetailTimeRange(item.time, item.timeEnd) }) : null,
      element("strong", { text: item.count > 1 ? `${item.title} ×${item.count}` : item.title }),
      item.body ? element("p", { text: item.body }) : null);
    if (/error|failed|reject/i.test(item.tone)) row.style.setProperty("--event-color", "var(--red)");
    list.append(row);
  }
  elements.detailContent.replaceChildren(list);
}

function contextChart(history) {
  const wrap = element("section", { className: "context-chart" },
    element("strong", { text: "Context use over time" }));
  if (history.length < 2) {
    wrap.append(element("p", { text: "History appears after model calls." }));
    return wrap;
  }
  const values = history.map((row) =>
    Number(row.pct ?? (row.limit ? row.used * 100 / row.limit : 0)) || 0);
  const width = 560, height = 120;
  const points = values.map((value, index) =>
    `${index * width / Math.max(1, values.length - 1)},${height - Math.min(100, value) * height / 100}`).join(" ");
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `Context usage history, latest ${values.at(-1).toFixed(1)} percent`);
  const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
  line.setAttribute("points", points);
  svg.append(line);
  wrap.append(svg, element("small", {
    text: `${history.length} samples / latest ${values.at(-1).toFixed(1)}%`,
  }));
  return wrap;
}

function formatDetailTimeRange(start, end) {
  if (!end || end === start) return formatDetailTime(start);
  const startDate = new Date(start);
  const endDate = new Date(end);
  if (Number.isNaN(startDate.getTime()) || Number.isNaN(endDate.getTime())) return formatDetailTime(start);
  const sameDay = startDate.toDateString() === endDate.toDateString();
  const endLabel = sameDay
    ? endDate.toLocaleTimeString(undefined, { timeStyle: "short" })
    : formatDetailTime(end);
  return `${formatDetailTime(start)} – ${endLabel}`;
}

function formatDetailTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function openModal(dialog) {
  dialog.showModal();
}

function closeModal(dialog) {
  dialog.close();
}

function validPng(file) {
  return file && (file.type === "image/png" || file.name.toLowerCase().endsWith(".png")) && file.size <= 25 * 1024 * 1024;
}

/* The cards that ship in the install's cards/ folder (SPEC §30.8) — the
 * canonical Yuri, the slow-burn one that carries her arc, whatever else is
 * there — ten to a page, the pager only once there is an eleventh. */
const SHIPPED_PAGE = 10;
const shipped = { offset: 0, seq: 0, importing: false };

async function loadShipped(offset = 0) {
  const row = $("#shipped-row");
  const seq = ++shipped.seq;
  let page;
  try {
    page = await charactersApi.shippedCards({ offset, limit: SHIPPED_PAGE });
  } catch {
    if (seq === shipped.seq) row.hidden = true;
    return;
  }
  if (seq !== shipped.seq) return;          // a later page was asked for meanwhile
  const total = Number(page.total) || 0;
  // the folder shrank under the page we were on: show its last page instead
  if (!page.cards?.length && total && offset > 0) {
    loadShipped(Math.floor((total - 1) / SHIPPED_PAGE) * SHIPPED_PAGE);
    return;
  }
  shipped.offset = page.offset ?? offset;
  row.hidden = !total;
  $("#shipped-list").replaceChildren(...(page.cards || []).map(shippedCardRow));
  const pager = $("#shipped-pager");
  pager.hidden = total <= SHIPPED_PAGE;
  const last = Math.min(shipped.offset + SHIPPED_PAGE, total);
  $("#shipped-range").textContent = `${shipped.offset + 1}–${last} of ${total}`;
  $("#shipped-prev").disabled = shipped.offset === 0;
  $("#shipped-next").disabled = last >= total;
}

function shippedCardRow(card) {
  const meta = [card.file, card.version ? `v${card.version}` : "", card.creator]
    .filter(Boolean).join(" · ");
  const text = element("div", { className: "shipped-text" },
    element("strong", { text: card.name || card.file }),
    element("small", { className: "shipped-meta", text: meta }),
    card.error
      ? element("p", { className: "shipped-note shipped-error", text: card.error })
      : card.note ? element("p", { className: "shipped-note", text: card.note,
          attrs: { title: card.note } }) : null,
    card.blocks?.length
      ? element("span", { className: "shipped-blocks", text: `Carries ${card.blocks.join(", ")}` })
      : null);
  const button = element("button", {
    className: "button button-quiet",
    attrs: { type: "button", "aria-label": `Import ${card.name || card.file} (${card.file})` },
  }, element("span", { text: "Import" }));
  if (card.error) button.dataset.broken = "true";
  button.disabled = Boolean(card.error) || shipped.importing;
  button.addEventListener("click", () => importShipped(card, button));
  return element("li", { className: "shipped-card" },
    element("img", { attrs: { src: charactersApi.shippedThumbUrl(card), alt: "",
      loading: "lazy", width: "56", height: "56" } }),
    text, button);
}

async function importShipped(card, button) {
  if (shipped.importing) return;
  const error = $("#import-error");
  error.textContent = "";
  // one at a time: a second click elsewhere would make a second character
  shipped.importing = true;
  $$("#shipped-list button").forEach((b) => { b.disabled = true; });
  setBusy(button, true, "Importing...");
  try {
    const made = await charactersApi.importShipped(card.file);
    closeModal(elements.importDialog);
    // the toast says she is on the board, so it waits until she is
    await loadCharacters({ quiet: true });
    toast(`${made?.character?.name || card.name || card.file} imported.`);
  } catch (apiError) {
    error.textContent = apiError?.status === 404
      ? `${card.file} is no longer in the cards folder.`
      : errorMessage(apiError);
    if (apiError?.status === 404) loadShipped(shipped.offset);
  } finally {
    shipped.importing = false;
    setBusy(button, false, "Importing...");
    // the page may have turned meanwhile: settle whatever rows are showing now
    $$("#shipped-list button").forEach((b) => { b.disabled = b.dataset.broken === "true"; });
  }
}

async function submitImport(event) {
  event.preventDefault();
  const file = $("#png-file").files[0];
  const error = $("#import-error");
  if (!validPng(file)) {
    error.textContent = "Choose a PNG file no larger than 25 MB.";
    return;
  }
  error.textContent = "";
  const button = $("#import-submit");
  setBusy(button, true, "Importing...");
  try {
    await charactersApi.importPng(file);
    closeModal(elements.importDialog);
    $("#import-form").reset();
    $("#file-name").textContent = "";
    toast(`${file.name} imported.`);
    await loadCharacters({ quiet: true });
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  } finally {
    setBusy(button, false, "Importing...");
  }
}

// What the profile form held once it finished loading — the baseline that says
// whether leaving it for the brain panel would throw anything away.
let profileBaseline = {};

function profileValues() {
  const form = $("#profile-form");
  // The checkboxes have to be read off the elements: FormData drops an
  // unchecked box entirely, so unticking one would look like no change at all.
  return {
    ...Object.fromEntries(new FormData(form).entries()),
    ...Object.fromEntries(["mind", "utility", "dream", "hands", "notify"].map(
      (key) => [key, form.elements[key].checked])),
  };
}

function snapshotSettings() {
  profileBaseline = profileValues();
}

function setHandsAvailability(form, available) {
  const field = form.elements.hands.closest("label");
  form.elements.hands.disabled = !available;
  if (field) {
    field.classList.toggle("is-inert", !available);
    field.title = available ? ""
      : "Autonomous tool use is off for this node — open the gear, turn on MIND_TOOLS_ENABLED and tick the hands she may use in MIND_TOOL_ALLOWLIST.";
  }
}

/* The doorbell needs a house switch as well as hers (SPEC §18.4.6), but hers is
 * never locked behind it: greying out a control because of a switch on another
 * page is a mode in a distant toggle. When `NOTIFY_ENABLED` is off the field
 * stays live — her answer is real and takes effect the moment the house rings
 * again — and says so, rather than looking as if it will ring now. */
const HOUSE_NOTIFY_OFF = "Desktop notifications are off for this whole node, so nothing rings yet. "
  + "Her answer here is kept — open the gear and turn on \"Notify on the desktop\" under Channels.";

function notifyTitle(character) {
  return character.notify.available
    ? `Let ${character.name}'s reach-outs raise a desktop notification. Her inbox fills either way.`
    : HOUSE_NOTIFY_OFF;
}

function setNotifyAvailability(form, available) {
  const field = form.elements.notify.closest("label");
  if (field) field.title = available ? "" : HOUSE_NOTIFY_OFF;
}

/* Her body (SPEC §6.8), named here and chosen on the studio's Body page — the
 * house's library of VRM and Live2D bodies lives there, with the switch that
 * picks which of the two her desktop window floats. */
const BACKEND_WORDS = { vrm: "floats as VRM", live2d: "floats as Live2D" };

function renderBodySummary(body) {
  const floats = BACKEND_WORDS[body.desktop_body] || "floats the house default";
  $("#body-summary").textContent =
    `VRM: ${body.vrm?.title || "bundled"} · Live2D: ${body.live2d?.title || "default"} · ${floats}.`;
}

async function loadBodySummary(id) {
  $("#body-summary").textContent = "Reading her body...";
  $("#body-studio-link").href = `/studio/?character=${encodeURIComponent(id)}#body`;
  try {
    const body = await charactersApi.body(id);
    if (state.selectedId === id) renderBodySummary(body);   // she may have changed mid-read
  } catch (error) {
    $("#body-summary").textContent = `Could not read her body. ${errorMessage(error)}`;
  }
}

async function openProfile() {
  const character = selectedCharacter();
  if (!character) return;
  const form = $("#profile-form");
  form.elements.name.value = character.name;
  form.elements.voice.value = character.voice === "default" ? "" : character.voice;
  form.elements.model.value = character.model === "node default" ? "" : character.model;
  form.elements.description.value = character.description === "No profile note has been set." ? "" : character.description;
  form.elements.tags.value = (character.tags || []).join(", ");
  form.elements.connection_profile.value = character.connectionProfile;
  form.elements.utility_model.value = "";
  for (const name of ["personality", "scenario", "first_mes"]) form.elements[name].value = "";
  for (const key of ["mind", "utility", "dream", "hands"]) form.elements[key].checked = character.loops[key];
  setHandsAvailability(form, character.hands.available);
  // `notify` is not one of the loops — see NotifyBinding. The house switch never
  // locks it, but when the house is off the field says why nothing will ring.
  form.elements.notify.checked = character.notify.enabled;
  setNotifyAvailability(form, character.notify.available);
  $("#profile-error").textContent = "";
  brainState.confirmSwitch = false;
  snapshotSettings();
  openModal(elements.profileDialog);
  void loadBodySummary(character.id);
  try {
    const [payload, connections] = await Promise.all([
      charactersApi.settings(character.id), charactersApi.connections(),
    ]);
    const settings = payload?.settings ?? payload;
    if (state.selectedId !== character.id || !settings || typeof settings !== "object") return;
    fillConnectionPicker(connections);
    for (const name of ["name", "voice", "model", "utility_model", "description",
      "connection_profile", "personality", "scenario", "first_mes"]) {
      if (settings[name] != null) form.elements[name].value = settings[name];
    }
    if (Array.isArray(settings.tags)) {
      form.elements.tags.value = settings.tags.join(", ");
    }
    for (const key of ["mind", "utility", "dream", "hands", "notify"]) {
      if (settings[key] != null) form.elements[key].checked = Boolean(settings[key]);
    }
    if (settings.hands_available != null) {
      setHandsAvailability(form, Boolean(settings.hands_available));
    }
    if (settings.notify_available != null) {
      setNotifyAvailability(form, Boolean(settings.notify_available));
    }
    snapshotSettings();          // the loaded record, not the registry summary
    renderConnectionSummary();
  } catch (error) {
    if (error.name !== "AbortError") $("#profile-error").textContent = `Using registry values. ${errorMessage(error)}`;
  }
}

async function submitProfile(event) {
  event.preventDefault();
  const character = selectedCharacter();
  if (!character) return;
  // Only what moved since the form loaded. The card fields are written into
  // her SOUL (SPEC §30.4), so re-sending one she was only *shown* rewrites a
  // section nobody touched — and for a character with no card.json the form
  // was shown blanks.
  const payload = changedFields(profileValues(), profileBaseline);
  if ("tags" in payload) payload.tags = normalizeTags(payload.tags);
  const error = $("#profile-error");
  error.textContent = "";
  if (!Object.keys(payload).length) {
    closeModal(elements.profileDialog);
    toast(`Nothing changed in ${character.name}'s profile.`);
    return;
  }
  const button = $("#profile-submit");
  setBusy(button, true, "Saving...");
  try {
    const response = await charactersApi.saveSettings(character.id, payload);
    const updated = normalizeCharacter(response?.character ?? { ...character.raw, ...payload, id: character.id });
    if (updated) Object.assign(character, updated);
    closeModal(elements.profileDialog);
    renderCharacters();
    syncDrawer();
    // A model or connection change lands on the live runtime (SPEC §31.4) —
    // say so, because "saved" and "she is already using it" are different news.
    const applied = response?.applied || [];
    const model = updated?.model && updated.model !== "node default" ? updated.model : null;
    toast(applied.includes("chat_model") && model
      ? `${character.name} is now on ${model} — no restart.`
      : applied.length
        ? `${character.name}'s profile saved and applied live.`
        : `${character.name}'s profile saved.`);
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  } finally {
    setBusy(button, false, "Saving...");
  }
}

/* ---- connection profiles ---------------------------------------------------
 *
 * Which server she speaks to, and the key it wants (SPEC §31.1). A profile is
 * host-owned and shared by every character that picks it; its key is
 * write-only — typed here, saved by the host into its .env under the profile's
 * own YURIOS_MODEL_API_KEY_* line, and never read back. Before this, a server
 * with "Require API key" on was reachable only by editing two files by hand.
 * The dialog opens *over* the profile panel, so a half-edited profile survives. */

const connectionState = { profiles: [], keyEnvs: [], editing: null };
const NEW_KEY = "__new__";

function fillConnectionPicker(payload, selected) {
  const select = $("#profile-form").elements.connection_profile;
  const current = selected ?? select.value;
  connectionState.profiles = Array.isArray(payload?.profiles) ? payload.profiles : [];
  connectionState.keyEnvs = Array.isArray(payload?.key_envs) ? payload.key_envs : [];
  select.replaceChildren(...connectionState.profiles.map((profile) => element("option", {
    text: profile.name, attrs: { value: profile.name },
  })));
  if (connectionState.profiles.some((profile) => profile.name === current)) select.value = current;
}

function chosenConnection() {
  const name = $("#profile-form").elements.connection_profile.value;
  return connectionState.profiles.find((profile) => profile.name === name) || null;
}

function describeKey(profile) {
  if (!profile.api_key_env && profile.house_key) {
    return profile.house_key_set ? `house key: ${profile.house_key}`
      : `no API key (${profile.house_key} is not set)`;
  }
  if (!profile.api_key_env) return "no API key";
  return profile.secret_configured ? `key: ${profile.api_key_env}`
    : `${profile.api_key_env} is not set — no key is sent`;
}

/** No key — or, on a house server's own address, the house's key, which is
 *  what a profile there with none of its own is sent · a key already on this
 *  node (by name) · a new one, typed here. */
function fillKeySource(profile) {
  const select = $("#connection-form").elements.key_source;
  const names = [...connectionState.keyEnvs];
  const current = profile?.api_key_env || "";
  if (current && !names.includes(current)) names.push(current);
  const house = profile?.house_key
    ? `${profile.house_key} — the house's key for this address${profile.house_key_set ? "" : " (not set)"}`
    : "No key — the server doesn't ask for one";
  select.replaceChildren(
    element("option", { text: house, attrs: { value: "" } }),
    ...names.map((name) => element("option", {
      text: name + (name === current ? (profile.secret_configured ? " — in use" : " — not set") : ""),
      attrs: { value: name },
    })),
    element("option", { text: "Type a new key…", attrs: { value: NEW_KEY } }));
  select.value = current;
  showNewKey();
}

function showNewKey() {
  const form = $("#connection-form");
  const source = form.elements.key_source.value;
  const typing = source === NEW_KEY;
  $("#connection-new-key").hidden = !typing;
  if (!typing) form.elements.api_key.value = "";
  $("#connection-key-forget").hidden = !forgettable(source);
}

/** A saved model key no other profile points at can be taken out of .env. */
function forgettable(source) {
  if (!source.startsWith("YURIOS_MODEL_API_KEY_")) return false;
  if (!connectionState.keyEnvs.includes(source)) return false;
  const mine = connectionState.editing?.name;
  return !connectionState.profiles.some((profile) => profile.api_key_env === source
    && profile.name !== mine);
}

async function forgetKey(button) {
  const source = $("#connection-form").elements.key_source.value;
  const editing = connectionState.editing;
  if (!forgettable(source) || !confirmClick(button, "Forget — press again")) return;
  const error = $("#connection-error");
  error.textContent = "";
  try {
    const response = await charactersApi.forgetKey(source, editing?.name);
    fillConnectionPicker(await charactersApi.connections());
    renderConnectionSummary();
    connectionState.editing = editing
      ? connectionState.profiles.find((item) => item.name === editing.name) || null : null;
    fillKeySource(connectionState.editing);
    if (response?.warning) error.textContent = response.warning;
    toast(`${source} removed from .env.`);
    if (connectionState.editing) await checkConnection(connectionState.editing.name);
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  }
}

function renderConnectionSummary() {
  const profile = chosenConnection();
  $("#connection-edit").disabled = !profile;
  $("#connection-summary").textContent = profile
    ? `${profile.endpoint || "house address for her provider"} · ${describeKey(profile)}`
    : "";
}

function openConnection(mode) {
  const profile = mode === "edit" ? chosenConnection() : null;
  if (mode === "edit" && !profile) return;
  connectionState.editing = profile;
  const form = $("#connection-form");
  form.reset();
  form.elements.name.value = profile?.name || "";
  form.elements.name.readOnly = Boolean(profile);
  form.elements.endpoint.value = profile?.endpoint || "";
  fillKeySource(profile);
  $("#connection-title").textContent = profile ? `Edit ${profile.name}` : "New connection";
  const users = profile?.used_by?.length || 0;
  $("#connection-key-note").textContent = profile && users > 1
    ? `${users} characters use this profile — a change here reaches all of them.`
    : "A key already on this node is chosen by name; its value is never shown.";
  $("#connection-check-button").hidden = !profile;
  $("#connection-delete").hidden = !profile || users > 0;
  $("#connection-check").textContent = "";
  $("#connection-error").textContent = "";
  openModal(elements.connectionDialog);
}

const SERVER_NAMES = { lmstudio: "LM Studio", ollama: "Ollama",
  openai_compatible: "The OpenAI-compatible server", openrouter: "OpenRouter" };

function checkText(result) {
  if (result?.error) return result.error;
  const count = result?.models?.length || 0;
  const server = SERVER_NAMES[result?.provider] || "Her server";
  const where = result?.url ? ` at ${result.url}` : "";
  return `${server}${where} answered — ${count} model${count === 1 ? "" : "s"} to choose from.`;
}

async function checkConnection(name) {
  const character = selectedCharacter();
  const slot = $("#connection-check");
  if (!character) return null;
  slot.textContent = "Asking her server...";
  try {
    const result = await charactersApi.checkConnection(name, character.id);
    slot.textContent = checkText(result);
    return result;
  } catch (error) {
    slot.textContent = errorMessage(error);
    return { error: errorMessage(error) };
  }
}

async function saveConnection(profile, payload) {
  const response = await charactersApi.saveConnection(profile, payload);
  fillConnectionPicker(await charactersApi.connections());
  renderConnectionSummary();
  return response;
}

async function submitConnection(event) {
  event.preventDefault();
  const form = $("#connection-form");
  const editing = connectionState.editing;
  const name = editing ? editing.name : form.elements.name.value.trim();
  const error = $("#connection-error");
  error.textContent = "";
  if (!editing && connectionState.profiles.some((profile) => profile.name === name)) {
    error.textContent = `There is already a profile named ${name} — edit it instead.`;
    return;
  }
  const source = form.elements.key_source.value;
  const key = form.elements.api_key.value.trim();
  if (source === NEW_KEY && !key) {
    error.textContent = "Paste the server's key, or choose one already on this node.";
    return;
  }
  // a typed key always lands under this profile's own name, host-side
  const payload = { endpoint: form.elements.endpoint.value.trim(),
    api_key_env: source === NEW_KEY ? "" : source };
  if (source === NEW_KEY) payload.api_key = key;
  const button = $("#connection-submit");
  setBusy(button, true, "Saving...");
  try {
    const response = await saveConnection(name, payload);
    form.elements.api_key.value = "";
    if (!editing) {
      // A new profile is offered to her, not given: picking it is a profile
      // edit like any other, saved with the panel underneath.
      $("#profile-form").elements.connection_profile.value = name;
      renderConnectionSummary();
    }
    connectionState.editing = connectionState.profiles.find((item) => item.name === name) || null;
    fillKeySource(connectionState.editing);
    const result = await checkConnection(name);
    if (response?.warning) {
      error.textContent = response.warning;
    } else if (!result?.error) {
      closeModal(elements.connectionDialog);
      toast(`${name} saved. ${checkText(result)}`);
    }
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  } finally {
    setBusy(button, false, "Saving...");
  }
}

async function deleteConnection(button) {
  const profile = connectionState.editing;
  if (!profile || !confirmClick(button, "Delete — press again")) return;
  try {
    await charactersApi.deleteConnection(profile.name);
    fillConnectionPicker(await charactersApi.connections());
    renderConnectionSummary();
    closeModal(elements.connectionDialog);
    toast(`${profile.name} deleted.`);
  } catch (apiError) {
    $("#connection-error").textContent = errorMessage(apiError);
  }
}

/* ---- her brain -------------------------------------------------------------
 *
 * A second scope on the same registry record. The profile form above writes
 * her model settings too, so these two panels are deliberately never
 * open together: "Her brain" closes the profile and "Back to profile" reopens
 * it, which re-reads /profile and so can never save a stale copy over a brain
 * change. What this panel adds is the thing a plain text box cannot say —
 * every field is tri-state, and an empty one names the .env value it inherits
 * — plus the four knobs (thinking, temperature, reply ceiling, context length)
 * the profile form has no row for at all. */

const brainState = { fields: [], initial: {}, read: {}, confirmSwitch: false, saved: false };

function brainControl(field) {
  const shown = field.value == null ? "" : String(field.value);
  const inherits = field.inherited === "" || field.inherited == null
    ? "inherit the node default" : `inherit — ${field.inherited}`;
  if (field.type === "bool") {
    // A checkbox has two states and this has three; "inherit" is not "off".
    const select = element("select", { attrs: { name: field.key } },
      element("option", { text: `inherit (${field.inherited ? "on" : "off"})`, attrs: { value: "" } }),
      element("option", { text: "on", attrs: { value: "true" } }),
      element("option", { text: "off", attrs: { value: "false" } }));
    select.value = shown;
    return { node: select, read: () => select.value };
  }
  if (field.type === "select") {
    const names = (field.options || []).filter(Boolean);
    if (shown && !names.includes(shown)) names.push(shown);   // a mix of knobs, still hers
    const select = element("select", { attrs: { name: field.key } },
      element("option", { text: `inherit (${field.inherited || "default"})`, attrs: { value: "" } }),
      ...names.map((name) => element("option", { text: name, attrs: { value: name } })));
    select.value = shown;
    return { node: select, read: () => select.value };
  }
  const input = element("input", { attrs: {
    name: field.key, type: field.type === "number" ? "number" : "text",
    value: shown, placeholder: inherits, autocomplete: "off",
    ...(field.step ? { step: field.step } : {}),
    ...(field.type === "text" ? { maxlength: "240" } : {}),
  } });
  return { node: input, read: () => input.value.trim() };
}

function brainRow(field) {
  const control = brainControl(field);
  brainState.read[field.key] = control.read;
  brainState.initial[field.key] = control.read();
  const label = element("label", { className: field.type === "model" ? "field-wide" : "" },
    element("span", { text: field.key.replace(/_/g, " ") }), control.node);
  if (field.help) label.append(element("small", { className: "field-help", text: field.help }));
  if (field.option_detail) {                 // what the level picked here means
    const detail = element("small", { className: "field-help" });
    const update = () => {
      detail.textContent = field.option_detail[control.read() || field.inherited]?.help || "";
    };
    update();
    control.node.addEventListener("change", update);
    label.append(detail);
  }
  return label;
}

function renderBrain(data) {
  brainState.fields = data.fields || [];
  brainState.read = {};
  brainState.initial = {};
  $("#brain-name").textContent = data.name ? `${data.name}'s` : "Her";
  $("#brain-scope").textContent = data.running
    ? "She is running — a save here reaches this conversation at once, no restart."
    : "She is not running — these apply the moment she starts.";
  const body = $("#brain-body");
  body.replaceChildren(...brainState.fields.map(brainRow));
  const key = data.effective?.api_key_env;
  if (key && !data.key_configured) {
    body.append(element("p", { className: "field-wide form-warn",
      text: `${key} is not set on this node — a hosted model will refuse her calls until it is.` }));
  }
}

async function openBrain() {
  const character = selectedCharacter();
  if (!character) return;
  closeModal(elements.profileDialog);
  $("#brain-error").textContent = "";
  $("#brain-body").replaceChildren(element("p", { className: "form-note", text: "Reading her record..." }));
  openModal(elements.brainDialog);
  try {
    renderBrain(await charactersApi.brain(character.id));
  } catch (error) {
    $("#brain-body").replaceChildren();
    $("#brain-error").textContent = errorMessage(error);
  }
}

async function submitBrain(event) {
  event.preventDefault();
  const character = selectedCharacter();
  if (!character) return;
  // Only what moved: an untouched field must not be written back, or "inherit"
  // would be saved as the value it was merely displaying.
  const diff = {};
  for (const [key, read] of Object.entries(brainState.read)) {
    const value = read();
    if (value !== brainState.initial[key]) diff[key] = value;
  }
  const button = $("#brain-submit");
  const error = $("#brain-error");
  error.textContent = "";
  if (!Object.keys(diff).length) {
    closeModal(elements.brainDialog);
    openProfile();
    return;
  }
  setBusy(button, true, "Saving...");
  try {
    const response = await charactersApi.saveBrain(character.id, diff);
    brainState.saved = true;
    closeModal(elements.brainDialog);
    const applied = response?.applied || [];
    const chat = response?.effective?.chat_model;
    toast(applied.includes("chat_model") && chat
      ? `${character.name} is now speaking through ${chat} — no restart.`
      : applied.length
        ? `${character.name}'s brain saved and applied live.`
        : `${character.name}'s brain saved.`);
    await loadCharacters({ quiet: true });
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  } finally {
    setBusy(button, false, "Saving...");
  }
}

/** Leaving the profile panel discards whatever is typed in it, so say so once
 *  and let the second press mean it. */
function leaveForBrain() {
  const dirty = Object.keys(changedFields(profileValues(), profileBaseline)).length > 0;
  if (dirty && !brainState.confirmSwitch) {
    brainState.confirmSwitch = true;
    $("#profile-error").textContent =
      "Unsaved profile edits — save them first, or press Her brain again to discard them.";
    return;
  }
  brainState.confirmSwitch = false;
  openBrain();
}

/* A card's blocks arrive as the card carries them — an arc switched on
 * (SPEC §41.8) — and the review is where that is confirmed, beside the
 * approval it belongs to: one box per block that changes who she is, ticked
 * when it is on. Untick one to import it switched off. A block that only keeps
 * notes needs no answer and is not listed. */
async function showCardBlocks(id, slot) {
  if (!slot) return;
  slot.dataset.forCharacter = id;
  slot.replaceChildren();
  slot.hidden = true;
  let rows = [];
  try {
    rows = (await charactersApi.blocks(id)).blocks || [];
  } catch {
    return;                       // an older host: nothing to decide here
  }
  if (slot.dataset.forCharacter !== id) return;
  const asks = rows.filter((row) => row.ok && row.identity && row.author === "card");
  if (!asks.length) return;
  slot.hidden = false;
  slot.append(
    element("p", { className: "form-note", text: "This card changes who she is over time. "
      + "Each ticked block runs once you approve her — untick one to import it switched off." }),
    ...asks.map((row) => {
      const box = element("input", { attrs: { type: "checkbox", "data-block": row.name,
        "data-was": row.enabled ? "on" : "off" } });
      box.checked = Boolean(row.enabled);
      return element("label", { className: "review-block" }, box,
        element("span", { text: `${row.name} — ${row.spec?.title || ""} `
          + `(${(row.writes_words || []).join(", ")})` }));
    }));
}

async function approveCharacter(id, { button, siblings = [], errorSlot, goTo = null, blocksSlot = null, hands } = {}) {
  const character = state.characters.find((item) => item.id === id);
  if (!character) return;
  errorSlot.textContent = "";
  setBusy(button, true, "Starting...");
  for (const other of siblings) other.disabled = true;
  try {
    // only the boxes you changed, before she starts: so her first prompt
    // already carries what you chose, and an untouched block is left alone
    for (const box of blocksSlot?.querySelectorAll("input[data-block]") || []) {
      if (box.checked !== (box.dataset.was === "on")) {
        await charactersApi.enableBlock(id, box.dataset.block, box.checked);
      }
    }
    const response = await charactersApi.approve(character.id, { hands });
    const updated = normalizeCharacter(response?.character ?? response);
    if (updated?.id === character.id) Object.assign(character, updated);
    renderCharacters();
    syncDrawer();
    // Approved and running are two different facts: she is out of review either
    // way, and a failed start is hers to report, not a reason to hide the change.
    if (response?.started === false) {
      errorSlot.textContent = `Approved, but she did not start: ${response.error || "unknown error"}`;
      toast(`${character.name} approved — start failed.`, "error");
      return;
    }
    toast(`${character.name} approved and running${hands === false ? ", without tools" : ""}.`);
    if (state.selectedId === character.id) loadDetail(state.tab, true);
    // She is up, and the click that opened this was on her way in — finish it.
    if (goTo) {
      closeModal(elements.reviewDialog);
      location.href = goTo;
    }
  } catch (error) {
    errorSlot.textContent = errorMessage(error);
  } finally {
    setBusy(button, false, "Starting...");
    for (const other of siblings) other.disabled = false;
  }
}

async function floatOnDesktop(event, character, button) {
  if (!character) return;
  // A parked character is offered review first, as at every other way in — but
  // approving her leaves you on the board: there is no page to go on to.
  if (guardRoom(event, character, null)) return;
  button.disabled = true;
  try {
    const result = await charactersApi.desktop(character.id);
    toast(result?.already_open
      ? `${character.name} is already on your desktop.`
      : `${character.name} is on her way to your desktop.`);
  } catch (error) {
    toast(errorMessage(error), "error");
  } finally {
    button.disabled = false;
  }
}

/* Every route into a character's rooms — the three links on her card, the three
 * in her drawer — runs through here first. A parked character's rooms are served
 * but empty (SPEC §28), so walking in gives a dead page and a socket that closes
 * with 4404; the door asks instead. Returns whether the click was swallowed. */
function guardRoom(event, character, href) {
  if (!character?.reviewRequired) return false;
  // …except the debug page, which is not a room (see characterCard).
  if (event.target.closest("[data-no-gate]")) return false;
  event.preventDefault();
  state.reviewId = character.id;
  state.pendingRoom = href;
  elements.reviewDialogName.textContent = character.name;
  elements.reviewDialogStudio.href = `/studio/?character=${encodeURIComponent(character.id)}`;
  elements.reviewDialogError.textContent = "";
  showCardBlocks(character.id, $("#review-dialog-blocks"));
  openModal(elements.reviewDialog);
  return true;
}

async function submitArchive(event) {
  event.preventDefault();
  const character = selectedCharacter();
  if (!character) return;
  const button = $("#archive-submit");
  const error = $("#archive-error");
  error.textContent = "";
  setBusy(button, true, "Archiving...");
  try {
    await charactersApi.archive(character.id);
    closeModal(elements.archiveDialog);
    closeDrawer();
    state.characters = state.characters.filter((item) => item.id !== character.id);
    renderCharacters();
    toast(`${character.name} moved to the archive.`);
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  } finally {
    setBusy(button, false, "Archiving...");
  }
}

// ---- the whole companion: clone, snapshot, backup (SPEC §29.8, §36.3) ------

/* A browser download of a URL the host serves as an attachment. The browser's
 * own download manager streams it, so a backup of a few hundred megabytes is
 * never held in this page. */
function download(url, filename = "") {
  const anchor = element("a", { attrs: { href: url, download: filename } });
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
}

/* The second click is the one that acts. For the two that lose something:
 * rolling her back (what she is now goes to the archive) and deleting a
 * snapshot. Arming lapses on its own, so a stray click never waits loaded. */
function confirmClick(button, armedLabel) {
  const slot = $("span", button) || button;
  if (button.dataset.armed === "true") {
    button.dataset.armed = "";
    clearTimeout(Number(button.dataset.armTimer));
    if (slot.dataset.unarmed) slot.textContent = slot.dataset.unarmed;
    return true;
  }
  button.dataset.armed = "true";
  slot.dataset.unarmed = slot.textContent;
  slot.textContent = armedLabel;
  button.dataset.armTimer = String(setTimeout(() => {
    button.dataset.armed = "";
    slot.textContent = slot.dataset.unarmed;
  }, 4000));
  return false;
}

function snapshotWhen(snapshot) {
  const date = new Date(snapshot.createdAt);
  return Number.isNaN(date.getTime()) ? snapshot.file : formatDetailTime(snapshot.createdAt);
}

function backupButton(action, iconName, label, className = "button button-quiet") {
  return element("button", { className, attrs: { type: "button", "data-backup-action": action } },
    icon(iconName), element("span", { text: label }));
}

async function loadBackups(force = false) {
  const character = selectedCharacter();
  if (!character) return;
  const id = character.id;
  const key = detailCacheKey(id, "backups");
  if (!force && state.detailCache.has(key)) {
    renderBackups(character, state.detailCache.get(key));
    return;
  }
  state.detailRequest?.abort();
  state.detailRequest = new AbortController();
  elements.detailContent.replaceChildren(element("div", { className: "detail-placeholder", text: "Loading snapshots..." }));
  try {
    const payload = await charactersApi.snapshots(id, { signal: state.detailRequest.signal });
    if (state.selectedId !== id || state.tab !== "backups") return;
    state.detailCache.set(key, payload);
    renderBackups(character, payload);
  } catch (error) {
    if (error.name === "AbortError") return;
    const retry = element("button", { className: "detail-retry", text: "Try again", attrs: { type: "button" } });
    retry.addEventListener("click", () => loadBackups(true));
    elements.detailContent.replaceChildren(element("div", { className: "detail-error" },
      document.createTextNode(errorMessage(error)), element("br"), retry));
  }
}

function renderBackups(character, payload) {
  const snapshots = normalizeSnapshots(payload);
  const actions = element("section", { className: "backup-actions" },
    element("p", { className: "backup-copy", text:
      "All of her, not just her card: her Vault and its history, memory, journal, selfies, " +
      "traces, the pictures you sent her, her settings, and any body she wears from the " +
      "library. A snapshot stays on this node. A backup is the same file, downloaded. " +
      "If she is running, she pauses while the copy is taken." }),
    element("div", { className: "backup-buttons" },
      backupButton("snapshot", "snapshot", "Take snapshot", "button button-primary"),
      backupButton("backup", "download", "Download backup")),
    element("form", { className: "clone-form", attrs: { "data-clone-form": "" } },
      element("label", {},
        element("span", { text: "Clone as" }),
        element("input", { attrs: {
          name: "name", type: "text", maxlength: "80", value: `${character.name} (copy)`,
          "aria-label": "Name for the clone", autocomplete: "off", spellcheck: "false",
        } })),
      element("button", { className: "button button-quiet", attrs: { type: "submit" } },
        icon("clone"), element("span", { text: "Clone" }))),
    element("div", { className: "form-error", attrs: { role: "alert", "data-backup-error": "" } }));
  if (!snapshots.length) {
    elements.detailContent.replaceChildren(actions,
      element("div", { className: "detail-placeholder", text: "No snapshots of her yet." }));
    return;
  }
  const list = element("ol", { className: "timeline snapshot-list" });
  for (const snapshot of snapshots) {
    const facts = snapshot.error ? snapshot.error : [
      formatBytes(snapshot.size),
      snapshot.files ? `${snapshot.files.toLocaleString()} files` : "",
      snapshot.bodies.length ? `wearing ${snapshot.bodies.join(" and ")}` : "",
    ].filter(Boolean).join(" / ");
    const row = element("li", { attrs: { "data-snapshot": snapshot.file } },
      element("time", { text: snapshotWhen(snapshot) }),
      element("strong", { text: snapshot.name }),
      element("p", { text: facts }),
      element("div", { className: "snapshot-actions" },
        snapshot.error ? null : backupButton("rollback", "restore", "Roll back to this"),
        snapshot.error ? null : backupButton("restore-copy", "plus", "Restore as copy"),
        snapshot.error ? null : backupButton("download-snapshot", "download", "Download"),
        backupButton("delete-snapshot", "close", "Delete", "button button-quiet snapshot-delete")));
    if (snapshot.error) row.style.setProperty("--event-color", "var(--red)");
    list.append(row);
  }
  elements.detailContent.replaceChildren(actions, list);
}

function backupError(message) {
  const slot = $("[data-backup-error]", elements.detailContent);
  if (slot) slot.textContent = message;
}

/* A copy stops her and starts her again. That restart failing is reported
 * beside the result, never in place of it. */
function reportSourceError(character, result) {
  if (result?.source_error) {
    toast(`${character.name} did not come back up: ${result.source_error}`, "error");
  }
}

async function afterWholeCharacterChange(id) {
  state.detailCache.delete(detailCacheKey(id, "backups"));
  await loadCharacters({ quiet: true });
  if (state.selectedId === id && state.tab === "backups") loadBackups(true);
}

async function runBackupAction(button, busyLabel, work) {
  if (button.disabled) return;
  backupError("");
  setBusy(button, true, busyLabel);
  try {
    await work();
  } catch (error) {
    const message = errorMessage(error);
    backupError(message);
    toast(message, "error");
  } finally {
    if (button.isConnected) setBusy(button, false, busyLabel);
  }
}

async function handleBackupClick(button) {
  const character = selectedCharacter();
  if (!character) return;
  const id = character.id;
  const action = button.dataset.backupAction;
  const file = button.closest("[data-snapshot]")?.dataset.snapshot;
  if (action === "snapshot") {
    return runBackupAction(button, "Taking snapshot…", async () => {
      const result = await charactersApi.takeSnapshot(id);
      toast(`Snapshot of ${character.name} kept — ${formatBytes(result.snapshot?.size)}.`);
      reportSourceError(character, result);
      await afterWholeCharacterChange(id);
    });
  }
  if (action === "backup") {
    return runBackupAction(button, "Packing…", async () => {
      const result = await charactersApi.prepareBackup(id);
      download(result.url, result.filename);
      toast(`${result.filename} (${formatBytes(result.size)}) — download started.`);
      reportSourceError(character, result);
      await loadCharacters({ quiet: true });
    });
  }
  if (!file) return;
  if (action === "download-snapshot") return download(charactersApi.snapshotUrl(id, file), `yurios-${file}`);
  if (action === "rollback") {
    if (!confirmClick(button, "Click again to roll back")) return;
    return runBackupAction(button, "Rolling back…", async () => {
      const result = await charactersApi.restoreSnapshot(id, file, "replace");
      toast(`${character.name} rolled back. What she was is in the archive (${result.archived}).`);
      reportRestore(result);
      await afterWholeCharacterChange(id);
    });
  }
  if (action === "restore-copy") {
    return runBackupAction(button, "Restoring…", async () => {
      const result = await charactersApi.restoreSnapshot(id, file, "new");
      toast(`Restored as ${result.character?.name ?? "a new character"}.`);
      reportRestore(result);
      await afterWholeCharacterChange(id);
    });
  }
  if (action === "delete-snapshot") {
    if (!confirmClick(button, "Click again to delete")) return;
    return runBackupAction(button, "Deleting…", async () => {
      await charactersApi.deleteSnapshot(id, file);
      toast("Snapshot deleted.");
      await afterWholeCharacterChange(id);
    });
  }
}

async function submitClone(form) {
  const character = selectedCharacter();
  if (!character) return;
  const button = $('button[type="submit"]', form);
  const name = form.elements.name.value.trim();
  return runBackupAction(button, "Cloning…", async () => {
    const result = await charactersApi.clone(character.id, name);
    toast(`${result.character?.name ?? name} cloned from ${character.name}.`);
    if (result.error) toast(`The clone did not start: ${result.error}`, "error");
    reportSourceError(character, result);
    await loadCharacters({ quiet: true });
  });
}

/* What a restore had to leave behind — a body the library refused, say — and
 * whether she came up. */
function reportRestore(result) {
  for (const warning of result?.warnings ?? []) toast(warning, "error");
  if (result?.error) toast(`She is back but did not start: ${result.error}`, "error");
}

// ---- the restore dialog -------------------------------------------------------

const restoreState = { upload: null, uploading: false };

function resetRestoreForm() {
  $("#restore-form").reset();
  $("#backup-file-name").textContent = "";
  $("#restore-error").textContent = "";
  $("#restore-progress").hidden = true;
  $("#restore-found").hidden = true;
  $("#restore-submit").hidden = false;
}

function dropUpload() {
  const token = restoreState.upload;
  restoreState.upload = null;
  if (token) backupsApi.cancelUpload(token).catch(() => {});
}

async function openRestore() {
  dropUpload();
  resetRestoreForm();
  openModal(elements.restoreDialog);
  await loadKept();
}

async function loadKept() {
  const list = $("#restore-kept-list");
  list.replaceChildren(element("li", { className: "kept-empty", text: "Reading what this node keeps..." }));
  try {
    const [archives, snapshots] = await Promise.all([backupsApi.archives(), backupsApi.snapshots()]);
    const rows = [];
    for (const item of archives?.archives ?? []) {
      const when = item.archived_at ? formatDetailTime(item.archived_at) : item.stamp;
      rows.push(element("li", {},
        element("div", {}, element("strong", { text: item.id }),
          element("small", { text: `archived ${when}` })),
        element("button", { className: "button button-quiet", attrs: {
          type: "button", "data-kept": "archive", "data-name": item.name } },
        icon("restore"), element("span", { text: "Restore" }))));
    }
    for (const snapshot of normalizeSnapshots(snapshots).filter((row) => !row.onBoard && !row.error)) {
      rows.push(element("li", {},
        element("div", {}, element("strong", { text: snapshot.name }),
          element("small", { text: `snapshot ${snapshotWhen(snapshot)} / ${formatBytes(snapshot.size)}` })),
        element("button", { className: "button button-quiet", attrs: {
          type: "button", "data-kept": "snapshot", "data-id": snapshot.id, "data-name": snapshot.file } },
        icon("restore"), element("span", { text: "Restore" }))));
    }
    list.replaceChildren(...(rows.length ? rows
      : [element("li", { className: "kept-empty", text: "Nothing archived, and no snapshots of anyone who has gone." })]));
  } catch (error) {
    list.replaceChildren(element("li", { className: "kept-empty", text: errorMessage(error) }));
  }
}

async function restoreKept(button) {
  const kind = button.dataset.kept;
  const name = button.dataset.name;
  setBusy(button, true, "Restoring…");
  $("#restore-error").textContent = "";
  try {
    const result = kind === "archive"
      ? await backupsApi.restoreArchive(name)
      : await charactersApi.restoreSnapshot(button.dataset.id, name, "new");
    toast(`${result.character?.name ?? "She"} is back on the board.`);
    reportRestore(result);
    await loadCharacters({ quiet: true });
    await loadKept();
  } catch (error) {
    $("#restore-error").textContent = errorMessage(error);
    if (button.isConnected) setBusy(button, false, "Restoring…");
  }
}

async function submitRestoreUpload(event) {
  event.preventDefault();
  if (restoreState.uploading) return;
  const file = $("#backup-file").files[0];
  const error = $("#restore-error");
  if (!file || !/\.zip$/i.test(file.name)) {
    error.textContent = "Choose the .zip a YuriOS backup or snapshot downloads.";
    return;
  }
  dropUpload();
  error.textContent = "";
  $("#restore-found").hidden = true;
  const progress = $("#restore-progress");
  progress.value = 0;
  progress.hidden = false;
  const button = $("#restore-submit");
  restoreState.uploading = true;
  setBusy(button, true, "Uploading…");
  try {
    const result = await backupsApi.upload(file, { onProgress: (share) => {
      progress.value = share;
      if (share >= 1) setBusy(button, true, "Reading…");
    } });
    restoreState.upload = result.upload;
    showFound(result);
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  } finally {
    restoreState.uploading = false;
    progress.hidden = true;
    setBusy(button, false, "Uploading…");
  }
}

function showFound(result) {
  const summary = result.backup ?? {};
  const name = summary.name || summary.id || "This character";
  $("#restore-found-name").textContent = name;
  $("#restore-found-detail").textContent = describeBackup(summary, result.verified);
  const replace = $("#restore-replace");
  const restoreNew = $("#restore-new");
  replace.hidden = !result.exists;
  $("span", replace).textContent = `Replace ${result.existing_name || name}`;
  $("span", restoreNew).textContent = result.exists ? "Restore as new" : `Restore ${name}`;
  $("#restore-found-copy").textContent = (result.exists
    ? `A character with this id (${summary.id}) already lives here. Replacing her moves ` +
      "what she is now into the archive, so it can still be brought back. "
    : "") +
    "A backup from a file arrives under review. The Vault starts a new Git history. " +
    "Review her on the board before you approve and start her.";
  $("#restore-found").hidden = false;
  $("#restore-submit").hidden = true;
}

async function restoreFound(mode, button) {
  const token = restoreState.upload;
  if (!token) return;
  const error = $("#restore-error");
  error.textContent = "";
  setBusy(button, true, "Restoring…");
  try {
    const result = await backupsApi.restoreUpload(token, mode);
    restoreState.upload = null;
    closeModal(elements.restoreDialog);
    const note = result.archived ? ` What was here is in the archive (${result.archived}).` : "";
    toast(`${result.character?.name ?? "She"} restored.${note}`);
    reportRestore(result);
    await loadCharacters({ quiet: true });
    if (result.character?.id && state.selectedId === result.character.id) loadDetail(state.tab, true);
  } catch (apiError) {
    error.textContent = errorMessage(apiError);
  } finally {
    if (button.isConnected) setBusy(button, false, "Restoring…");
  }
}

/* A drop zone around a file input: drag a file on, or click through to browse. */
function wireDropZone(zone, input, output) {
  input.addEventListener("change", () => { output.textContent = input.files[0]?.name || ""; });
  for (const type of ["dragenter", "dragover"]) zone.addEventListener(type, (event) => {
    event.preventDefault(); zone.classList.add("dragging");
  });
  for (const type of ["dragleave", "drop"]) zone.addEventListener(type, () => zone.classList.remove("dragging"));
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    const file = event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    output.textContent = file.name;
    input.dispatchEvent(new Event("change"));
  });
}

function wireEvents() {
  elements.grid.addEventListener("change", (event) => {
    if (event.target.dataset.action !== "control") return;
    const id = event.target.closest("[data-character-id]")?.dataset.characterId;
    if (id) setLoop(id, event.target.dataset.control, event.target.checked, event.target);
  });
  elements.grid.addEventListener("click", (event) => {
    const card = event.target.closest("[data-character-id]");
    const id = card?.dataset.characterId;
    if (!id) return;
    const tagButton = event.target.closest('[data-action="filter-tag"]');
    if (tagButton) return toggleTagFilter(tagButton.dataset.tag);
    const blockButton = event.target.closest('[data-action="filter-block"]');
    if (blockButton) return toggleBlockFilter(blockButton.dataset.block);
    if (event.target.closest('[data-action="edit-tags"]')) return openDrawer(id, { focusTags: true });
    if (event.target.closest('[data-action="details"]')) return openDrawer(id);
    const floatButton = event.target.closest('[data-action="desktop"]');
    if (floatButton) {
      return floatOnDesktop(event, state.characters.find((item) => item.id === id), floatButton);
    }
    // Enter / Live2D / Text on the card itself — the same three doors as the
    // drawer's. The mind link rides along but opts out of the gate.
    const link = event.target.closest("a[href]");
    if (link) guardRoom(event, state.characters.find((item) => item.id === id), link.href);
  });
  elements.tagBar?.addEventListener("click", (event) => {
    const tagBtn = event.target.closest("[data-filter-tag]");
    if (tagBtn) return toggleTagFilter(tagBtn.dataset.filterTag);
    const blockBtn = event.target.closest("[data-filter-block]");
    if (blockBtn) return toggleBlockFilter(blockBtn.dataset.filterBlock);
    if (event.target.closest("[data-clear-filters]")) return clearFilters();
  });
  elements.drawerMetaChips?.addEventListener("click", (event) => {
    const removeBtn = event.target.closest("[data-remove-tag]");
    if (!removeBtn) return;
    const character = selectedCharacter();
    if (!character) return;
    const target = removeBtn.dataset.removeTag.toLocaleLowerCase();
    void updateCharacterTags(
      character.id,
      character.tags.filter((t) => t.toLocaleLowerCase() !== target),
      { focusInput: true },
    );
  });
  elements.drawerMetaChips?.addEventListener("submit", (event) => {
    const form = event.target.closest("[data-tag-form]");
    if (!form) return;
    event.preventDefault();
    addTagsFromInput($("#drawer-tag-input", form));
  });
  elements.drawerMetaChips?.addEventListener("keydown", (event) => {
    const input = event.target.closest("#drawer-tag-input");
    if (!input) return;
    if (event.key === ",") {
      event.preventDefault();
      addTagsFromInput(input);
    } else if (event.key === "Backspace" && !input.value) {
      const character = selectedCharacter();
      if (character?.tags.length) {
        event.preventDefault();
        void updateCharacterTags(character.id, character.tags.slice(0, -1), { focusInput: true });
      }
    }
  });
  elements.search.addEventListener("input", renderCharacters);
  elements.gridView.addEventListener("click", () => setView("grid"));
  elements.listView.addEventListener("click", () => setView("list"));
  elements.refresh.addEventListener("click", () => loadCharacters({ quiet: true }));
  startDownloadBanner($("#model-downloads"), { onChange(downloads) {
    state.downloads = downloads;
    showWelcome();
  } });
  $("#welcome-dismiss").addEventListener("click", () => {
    dismissWelcome();
    elements.welcome.hidden = true;
    elements.grid.focus();
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) loadCharacters({ quiet: true });
  });
  window.addEventListener("storage", event => {
    if ([LAST_CHAT, WELCOME, null].includes(event.key)) updateVisit();
  });
  $("#drawer-close").addEventListener("click", closeDrawer);
  elements.exportButton.addEventListener("click", () => exportCharacter(state.selectedId));
  $("#export-review-confirm").addEventListener("click", () => {
    const id = state.exportReviewId;
    state.exportReviewId = null;
    closeModal(elements.exportDialog);
    exportCharacter(id, true);
  });
  elements.exportDialog.addEventListener("close", () => { state.exportReviewId = null; });
  elements.shade.addEventListener("click", closeDrawer);
  $("#detail-tabs").addEventListener("click", (event) => {
    const tab = event.target.closest("[data-tab]")?.dataset.tab;
    if (tab) selectTab(tab);
  });
  elements.detailContent.addEventListener("click", (event) => {
    const dayButton = event.target.closest("[data-open-day]");
    if (dayButton) return openJournalDay(dayButton.dataset.openDay);
    const pageButton = event.target.closest("[data-journal-page]");
    if (pageButton) return changeJournalPage(Number(pageButton.dataset.journalPage));
    if (event.target.closest("[data-journal-back]")) return backToJournalDays();
    const moreButton = event.target.closest("[data-toggle-entry]");
    if (moreButton) return toggleDiaryEntry(moreButton);
    const backupButton = event.target.closest("[data-backup-action]");
    if (backupButton) handleBackupClick(backupButton);
  });
  elements.detailContent.addEventListener("submit", (event) => {
    const form = event.target.closest("[data-clone-form]");
    if (!form) return;
    event.preventDefault();
    submitClone(form);
  });
  $("#restore-open").addEventListener("click", openRestore);
  $("#restore-form").addEventListener("submit", submitRestoreUpload);
  $("#restore-new").addEventListener("click", (event) => restoreFound("new", event.currentTarget));
  $("#restore-replace").addEventListener("click", (event) => restoreFound("replace", event.currentTarget));
  $("#restore-kept-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-kept]");
    if (button) restoreKept(button);
  });
  // A file read and never restored is not left waiting on the node for an hour.
  elements.restoreDialog.addEventListener("close", dropUpload);
  $("#backup-file").addEventListener("change", () => {
    dropUpload();
    $("#restore-found").hidden = true;
    $("#restore-submit").hidden = false;
    $("#restore-error").textContent = "";
  });
  wireDropZone($("#restore-drop"), $("#backup-file"), $("#backup-file-name"));
  $$(".import-open").forEach((button) => button.addEventListener("click", () => {
    $("#import-error").textContent = "";
    loadShipped(0);
    openModal(elements.importDialog);
  }));
  $$(".modal-close").forEach((button) => button.addEventListener("click", () => closeModal(button.closest("dialog"))));
  $$('dialog').forEach((dialog) => dialog.addEventListener("click", (event) => {
    if (event.target === dialog) closeModal(dialog);
  }));
  $("#import-form").addEventListener("submit", submitImport);
  // The drawer's three doors, guarded the same way the card's are. `#drawer-mind`
  // is deliberately not among them — it is a window, not a door.
  for (const link of [elements.drawerEnter, $("#drawer-live2d"), $("#drawer-text")]) {
    link.addEventListener("click", (event) => guardRoom(event, selectedCharacter(), link.href));
  }
  const drawerDesktop = $("#drawer-desktop");
  drawerDesktop.hidden = !ON_THIS_MACHINE;
  drawerDesktop.addEventListener("click", (event) =>
    floatOnDesktop(event, selectedCharacter(), drawerDesktop));
  // Each way of saying yes: `hands` left alone, or off ("without tools").
  const drawerApprovePair = [elements.approve, $("#approve-chat-only")];
  for (const [button, hands] of [[drawerApprovePair[0]], [drawerApprovePair[1], false]]) {
    const siblings = drawerApprovePair.filter((b) => b !== button);
    button.addEventListener("click", () => approveCharacter(state.selectedId, {
      button, siblings, errorSlot: elements.approveError, blocksSlot: $("#review-blocks"), hands }));
  }
  const dialogApprovePair = [elements.reviewDialogApprove, $("#review-dialog-chat-only")];
  for (const [button, hands] of [[dialogApprovePair[0]], [dialogApprovePair[1], false]]) {
    const siblings = dialogApprovePair.filter((b) => b !== button);
    button.addEventListener("click", () => approveCharacter(state.reviewId, {
      button, siblings, errorSlot: elements.reviewDialogError,
      goTo: state.pendingRoom, blocksSlot: $("#review-dialog-blocks"), hands }));
  }
  $("#shipped-prev").addEventListener("click", () =>
    loadShipped(Math.max(0, shipped.offset - SHIPPED_PAGE)));
  $("#shipped-next").addEventListener("click", () => loadShipped(shipped.offset + SHIPPED_PAGE));
  $("#profile-open").addEventListener("click", openProfile);
  $("#profile-form").addEventListener("submit", submitProfile);
  $("#brain-open").addEventListener("click", leaveForBrain);
  $("#profile-form").elements.connection_profile.addEventListener("change", renderConnectionSummary);
  $("#connection-edit").addEventListener("click", () => openConnection("edit"));
  $("#connection-new").addEventListener("click", () => openConnection("new"));
  $("#connection-form").addEventListener("submit", submitConnection);
  $("#connection-form").elements.key_source.addEventListener("change", showNewKey);
  $("#connection-check-button").addEventListener("click", () => {
    if (connectionState.editing) void checkConnection(connectionState.editing.name);
  });
  $("#connection-delete").addEventListener("click", (event) => deleteConnection(event.currentTarget));
  $("#connection-key-forget").addEventListener("click", (event) => forgetKey(event.currentTarget));
  $("#brain-form").addEventListener("submit", submitBrain);
  // Every way out of the brain panel goes back where it came from — including
  // Esc, which fires `close` without passing through either button.
  $("#brain-cancel").addEventListener("click", () => closeModal(elements.brainDialog));
  elements.brainDialog.addEventListener("close", () => {
    // Backing out returns you where you started; a completed save doesn't —
    // reopening the panel you just finished with reads as a failed save.
    if (brainState.saved) brainState.saved = false;
    else if (!elements.profileDialog.open) openProfile();
  });
  $("#archive-open").addEventListener("click", () => {
    const character = selectedCharacter();
    if (!character) return;
    $("#archive-name").textContent = character.name;
    $("#archive-error").textContent = "";
    openModal(elements.archiveDialog);
  });
  $("#archive-form").addEventListener("submit", submitArchive);
  $("#user-name-form").addEventListener("submit", submitUserName);
  $("#user-name-skip").addEventListener("click", () => {
    try { sessionStorage.setItem("yurios.skipNickname", "1"); } catch { /* storage is optional */ }
    $("#user-name-ask").hidden = true;
    $("#character-grid").focus();
  });
  wireDropZone($("#drop-zone"), $("#png-file"), $("#file-name"));
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.isComposing || $("dialog[open]")) return;
    if (elements.drawer.classList.contains("open")) {
      if (event.key === "Escape") { event.preventDefault(); closeDrawer(); }
      if (event.key === "Tab") {
        const controls = $$("a[href],button:enabled,input:enabled,select:enabled,textarea:enabled,summary", elements.drawer)
          .filter(node => !node.closest("[hidden]") && node.tabIndex >= 0 && node.getClientRects().length);
        const edge = event.shiftKey ? controls[0] : controls.at(-1);
        if (document.activeElement === edge || !elements.drawer.contains(document.activeElement)) {
          event.preventDefault();
          (event.shiftKey ? controls.at(-1) : controls[0])?.focus();
        }
      }
      return;
    }
    if (event.key === "/" && !event.ctrlKey && !event.altKey && !event.metaKey &&
        !document.activeElement.isContentEditable && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
      event.preventDefault(); elements.search.focus();
    }
  });
}

async function loadUserNameAsk() {
  const panel = $("#user-name-ask");
  const form = $("#user-name-form");
  const status = $("#user-name-status");
  if (!panel) return;
  try { if (sessionStorage.getItem("yurios.skipNickname")) return; } catch { /* private browsing */ }
  try {
    const body = await request("/api/settings");
    const field = (body.groups || []).flatMap((group) => group.fields || [])
      .find((item) => item.key === "USER_NAME");
    if (!needsUserName(field?.value)) {
      panel.hidden = true;
      return;
    }
    panel.hidden = false;
    form.hidden = false;
    status.hidden = true;
  } catch {
    // Remote binds 401 the house file; the board still has to load.
  }
}

async function submitUserName(event) {
  event.preventDefault();
  const input = $("#user-name-input");
  const status = $("#user-name-status");
  const form = $("#user-name-form");
  const name = normalizeUserName(input.value);
  status.hidden = false;
  if (!name) {
    status.textContent = "Try a name or nickname like Alex, or choose Skip for now.";
    input.focus();
    return;
  }
  const button = event.target.querySelector("[type=submit]");
  const skip = $("#user-name-skip");
  skip.disabled = true;
  setBusy(button, true, "Saving...");
  try {
    const saved = await request("/api/settings", {
      method: "POST",
      body: JSON.stringify({ USER_NAME: name }),
    });
    form.hidden = true;
    const said = userNameSaved(name, saved);
    status.textContent = said.status;
    status.focus();
    toast(said.toast);
  } catch (error) {
    status.textContent = errorMessage(error);
  } finally {
    skip.disabled = false;
    setBusy(button, false, "Saving...");
  }
}

wireEvents();
setView(state.view);
loadCharacters();
loadUserNameAsk();
const worldsBoard = initWorldsBoard({ toast });
mountActivity($("#privacy-activity"), true);
initBackgroundStrip({ root: $("#background-work"), list: $("#background-list"), toast });
