/* The Program panel in House settings: which version this is, and updates
 * (SPEC §45.8).
 *
 * Checking asks the server to fetch and verify the signed release manifest; it
 * installs nothing. Installing starts `yurios update install` as a process of
 * its own, since it stops this very house, and the panel follows its steps
 * through an event stream, which reconnects by itself while the house restarts.
 * A finished update offers a reload; a rollback is two presses, and says so
 * when going back also means restoring her data from before the update.
 */
import { api, button, confirmButton, el, section, status } from "./ui.js";

const apiPath = (path) => window.YuriOSSettings?.apiPath(path) || path;

export function sizeLabel(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  if (bytes < 1024 ** 3) return `${Math.round(bytes / (1024 * 1024))} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

const STEPS = {
  checking: "Checking the release",
  downloading: "Downloading",
  trying: "Trying the new version",
  stopping: "Stopping her house",
  snapshot: "Copying her data",
  swapping: "Putting the new version in place",
  starting: "Starting the new version",
};

/** One line for an update's state, as `state.json` has it. */
export function stepLine(state) {
  if (!state) return "";
  const to = state.to_version ? ` ${state.to_version}` : "";
  if (state.phase === "done") {
    return state.note ? state.note : `Updated to YuriOS${to}.`;
  }
  if (state.phase === "rolled-back") {
    if (state.rolled_back_to_version) return `Went back to YuriOS ${state.rolled_back_to_version}.`;
    const why = (state.error || "").trim();
    return `Not updated; YuriOS ${state.from_version || "as it was"} is back.`
      + (why ? ` ${why}${/[.!?]$/.test(why) ? "" : "."}` : "");
  }
  if (state.phase === "failed") return `Not updated: ${state.error || "it failed."}`;
  const step = STEPS[state.phase] || state.phase;
  if (state.phase === "downloading" && state.total) {
    const pct = Math.floor((100 * (state.done || 0)) / state.total);
    return `${step} YuriOS${to}: ${sizeLabel(state.done || 0)} of ${sizeLabel(state.total)} (${pct}%)`;
  }
  return `${step}${to ? ` (YuriOS${to})` : ""}…`;
}

function follow(onState, onLost) {
  const source = new EventSource(apiPath("/api/house/update/events"));
  source.onmessage = (event) => {
    try { onState(JSON.parse(event.data)); } catch { /* a ping */ }
  };
  source.onerror = () => onLost();
  return () => source.close();
}

export function programSection({ request = api, listen = follow,
  reload = () => window.location.reload() } = {}) {
  const facts = el("p", { className: "sec-text", textContent: "Reading the version…" });
  const links = el("p", { className: "sec-text" }, el("span", { className: "row-links" },
    el("a", { className: "text-link", href: "/help/changelog", textContent: "What's new" }),
    el("a", { className: "text-link", href: "/help/licenses", textContent: "Licenses" })));
  const note = status();
  const offerBox = el("div", { hidden: true });
  const progress = status();
  const back = el("div", { hidden: true });
  const controls = el("div", { className: "row-actions" });
  const text = (words) => el("p", { className: "sec-text", textContent: words });
  let info = null;
  let stop = null;
  // The outcome on record when Install or Go back was pressed: the stream's
  // first event repeats it until the new process writes its own.
  let stale = null;

  const watch = () => {
    if (stop) return;
    stop = listen((event) => {
      const state = event.state;
      if (stale && state && state.finished === stale) return;
      stale = null;
      progress.say(stepLine(state), state?.phase === "failed" ? "error" : "");
      const now = state?.phase === "done" ? state.to_version
        : state?.phase === "rolled-back" ? state.rolled_back_to_version : null;
      if (now && info && now !== info.version) {
        progress.say(`${state.phase === "done" ? "Updated to" : "Back on"} YuriOS ${now}. `
          + "Reload the page to use it.");
        controls.replaceChildren(button("Reload", () => reload(), "button"));
      }
    }, () => {
      if (info?.busy || progress.node.textContent) {
        progress.say("Her house is restarting with the new version; this reconnects "
          + "by itself…");
      }
    });
  };

  const install = (version) => confirmButton(`Install YuriOS ${version}`,
    "Her house stops while it installs; press again", async () => {
      try {
        stale = info?.state?.finished || null;
        await request("/api/house/update/install", { method: "POST" });
        offerBox.hidden = true;
        progress.say(stepLine({ phase: "checking", to_version: version }));
        watch();
      } catch (error) {
        note.say(`Couldn't start the update: ${error.message}`, "error");
      }
    }, "button");

  const check = button("Check for updates", async () => {
    check.disabled = true;
    note.say("Asking for the latest release…");
    offerBox.hidden = true;
    try {
      const offer = await request("/api/house/update/check", { method: "POST" });
      const release = offer.release;
      if (offer.verdict === "newer") {
        note.say("");
        offerBox.replaceChildren(
          el("p", { className: "sec-text" },
            el("strong", { textContent: `YuriOS ${release.version} is out` }),
            ` (you have ${offer.current}): ${sizeLabel(offer.artifact.size)} to download. `
            + "A copy of her data is taken before anything changes, and if the new version "
            + "doesn't start, this one comes back."),
          release.notes ? el("pre", { className: "release-notes", textContent: release.notes })
            : null,
          el("div", { className: "row-actions" }, install(release.version)));
        offerBox.hidden = false;
      } else if (offer.verdict === "no-artifact") {
        note.say(`YuriOS ${release.version} is out, but not yet for this kind of install.`);
      } else {
        note.say(`YuriOS ${offer.current} is the latest version.`);
      }
    } catch (error) {
      note.say(`Couldn't check for updates: ${error.message}`, "error");
    } finally {
      check.disabled = false;
    }
  });

  const rollbackControls = (data) => {
    if (!data.previous) return [];
    const previous = data.previous_version ? `YuriOS ${data.previous_version}` : data.previous;
    const go = (restore) => async () => {
      try {
        stale = data.state?.finished || null;
        await request("/api/house/update/rollback",
          { method: "POST", body: { restore_data: restore } });
        progress.say(`Going back to ${previous}…`);
        watch();
      } catch (error) {
        note.say(`Couldn't go back: ${error.message}`, "error");
      }
    };
    if (data.rollback_needs_data) {
      return [
        text(`Since the update her data is in a newer layout than ${previous} reads. Going `
          + "back restores the copy of her data taken before the update, which undoes what "
          + "she has done since; the data it replaces is set aside, not deleted."),
        el("div", { className: "row-actions" }, confirmButton(
          `Go back to ${previous} and restore her data`,
          "This undoes what she did since; press again", go(true))),
      ];
    }
    return [el("div", { className: "row-actions" }, confirmButton(`Go back to ${previous}`,
      "Her house restarts; press again", go(false)))];
  };

  request("/api/house/update").then((data) => {
    info = data;
    const commit = data.commit ? ` (${data.commit})` : "";
    facts.replaceChildren(el("strong", { textContent: `YuriOS ${data.version}` }), commit,
      data.program ? el("span", {}, " — ", el("code", { textContent: data.program })) : "");
    if (!data.packaged) {
      controls.replaceWith(text("This copy runs from a source checkout, which updates with "
        + "git: git pull, then ./install.sh."));
      return;
    }
    if (!data.can_update) {
      controls.replaceWith(text("This program can't replace itself from here: it isn't "
        + "running from its program file."));
      return;
    }
    controls.replaceChildren(check);
    if (data.state) progress.say(stepLine(data.state), data.state.phase === "failed" ? "error" : "");
    if (data.busy) watch();
    back.replaceChildren(...rollbackControls(data));
    back.hidden = !data.previous;
    const kept = data.snapshots?.length || 0;
    if (kept) {
      back.append(el("p", { className: "sec-text" }, kept === 1
        ? "A copy of her data from before the update is kept in "
        : `${kept} copies of her data from before updates are kept in `,
      el("code", { textContent: ".yurios/updates/snapshots" }),
      ". Nothing deletes them but you."));
      back.hidden = false;
    }
  }).catch((error) => {
    facts.textContent = `Couldn't read the version: ${error.message}`;
  });

  const panel = section("Program", [facts, links, controls, note.node, offerBox,
    progress.node, back]);
  panel.classList.add("sec-prose");
  return panel;
}
