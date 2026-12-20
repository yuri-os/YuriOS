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
    return `Went back to YuriOS ${state.from_version || "before"}: `
      + `${state.error || "the update was undone."}`;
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
  const facts = el("p", { textContent: "Reading the version…" });
  const links = el("p", { className: "row-links" },
    el("a", { className: "text-link", href: "/help/changelog", textContent: "What's new" }),
    el("a", { className: "text-link", href: "/help/licenses", textContent: "Licenses" }));
  const note = status();
  const offerBox = el("div", { hidden: true });
  const progress = status();
  const back = el("div", { hidden: true });
  const controls = el("div", { className: "row-links" });
  let info = null;
  let stop = null;

  const watch = () => {
    if (stop) return;
    stop = listen((event) => {
      const state = event.state;
      progress.say(stepLine(state), state?.phase === "failed" ? "error" : "");
      if (state?.phase === "done" && state.to_version && info
          && state.to_version !== info.version) {
        progress.say(`Updated to YuriOS ${state.to_version}. Reload the page to use it.`);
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
          el("p", {}, el("strong", { textContent: `YuriOS ${release.version} is out` }),
            ` (you have ${offer.current}): ${sizeLabel(offer.artifact.size)} to download. `
            + "A copy of her data is taken before anything changes, and if the new version "
            + "doesn't start, this one comes back."),
          release.notes ? el("pre", { className: "release-notes", textContent: release.notes })
            : null,
          install(release.version));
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
    const go = (restore) => async () => {
      try {
        await request("/api/house/update/rollback",
          { method: "POST", body: { restore_data: restore } });
        progress.say(`Going back to ${data.previous}…`);
        watch();
      } catch (error) {
        note.say(`Couldn't go back: ${error.message}`, "error");
      }
    };
    if (data.rollback_needs_data) {
      return [
        el("p", { textContent: "Since the update her data is in a newer layout than the "
          + "previous version reads. Going back restores the copy of her data taken before "
          + "the update, which undoes what she has done since; the data it replaces is set "
          + "aside, not deleted." }),
        confirmButton("Go back and restore her data", "This undoes what she did since; "
          + "press again", go(true)),
      ];
    }
    return [confirmButton(`Go back to ${data.previous}`, "Her house restarts; press again",
      go(false))];
  };

  request("/api/house/update").then((data) => {
    info = data;
    const commit = data.commit ? ` (${data.commit})` : "";
    facts.replaceChildren(el("strong", { textContent: `YuriOS ${data.version}` }), commit,
      data.program ? el("span", {}, " — ", el("code", { textContent: data.program })) : "");
    if (!data.packaged) {
      controls.replaceChildren(el("p", { className: "muted", textContent: "This copy runs "
        + "from a source checkout, which updates with git: git pull, then ./install.sh." }));
      return;
    }
    if (!data.can_update) {
      controls.replaceChildren(el("p", { className: "muted", textContent: "This program "
        + "can't replace itself from here: it isn't running from its program file." }));
      return;
    }
    controls.replaceChildren(check);
    if (data.state) progress.say(stepLine(data.state), data.state.phase === "failed" ? "error" : "");
    if (data.busy) watch();
    back.replaceChildren(...rollbackControls(data));
    back.hidden = !data.previous;
    if (data.snapshots?.length) {
      back.append(el("p", { className: "muted", textContent: `${data.snapshots.length} `
        + `cop${data.snapshots.length === 1 ? "y" : "ies"} of her data from before updates `
        + "are kept in .yurios/updates/snapshots; they are never deleted automatically." }));
      back.hidden = false;
    }
  }).catch((error) => {
    facts.textContent = `Couldn't read the version: ${error.message}`;
  });

  return section("Program", [facts, links, controls, note.node, offerBox, progress.node, back]);
}
