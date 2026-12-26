// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { editCheckpointPrompts, editRatings } from "../settings/checkpoints.js";

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it("saves only custom fields for the selected file and restores inheritance", async () => {
  // jsdom omits the browser's native dialog lifecycle.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.dispatchEvent(new Event("close")); };
  const fetch = vi.fn().mockImplementation(async () => ({ ok: true, json: async () => ({
    fields: {
      quality_positive: { inherited: "quality", override: "" },
      base_negative: { inherited: "blur", override: "old" },
    },
  }) }));
  vi.stubGlobal("fetch", fetch);
  const note = { say: vi.fn() };
  for (const reset of [false, true]) {
    await editCheckpointPrompts("one & two.safetensors", note);
    const [positive, negative] = document.querySelectorAll("dialog textarea");
    expect([positive.value, negative.value]).toEqual(["quality", "old"]);
    negative.value = "new";
    const buttons = document.querySelectorAll("dialog button");
    if (reset) buttons[0].click();
    buttons[2].click();
    await vi.waitFor(() => expect(document.querySelector("dialog")).toBeNull());
    const [url, request] = fetch.mock.calls.at(-1);
    expect(url).toBe("/api/house/checkpoints/prompts/one%20%26%20two.safetensors");
    expect(request.method).toBe("PUT");
    expect(JSON.parse(request.body)).toEqual({ quality_positive: "", base_negative: reset ? "" : "new" });
  }
});

it("edits model tags and meanings, adds and removes ratings, and restores inheritance", async () => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.dispatchEvent(new Event("close")); };
  const inherited = ["general", "sensitive", "nsfw", "explicit"].map(tag => ({ tag, meaning: tag + " definition" }));
  const fetch = vi.fn(async () => ({ ok: true, json: async () => ({
    ratings: inherited, inherited, source: "shipped",
  }) }));
  vi.stubGlobal("fetch", fetch);
  const model = "vendor/one & two";
  const click = text => [...document.querySelectorAll("dialog button")].find(b => b.textContent === text).click();
  for (const reset of [false, true]) {
    await editRatings(model, { say: vi.fn() });
    expect(fetch.mock.calls.at(-1)[0]).toBe("/api/house/selfie-ratings?model=vendor%2Fone%20%26%20two");
    click("Remove");
    click("Add rating");
    const rows = document.querySelectorAll(".ck-rating");
    expect(rows).toHaveLength(4);
    rows[0].querySelector("input").value = "custom";
    const [name, meaning] = rows[3].querySelectorAll("input,textarea");
    name.value = "formal";
    meaning.value = "A formal occasion, regardless of dress";
    if (reset) click("Use default ratings");
    click("Save ratings");
    await vi.waitFor(() => expect(document.querySelector("dialog")).toBeNull());
    const [url, request] = fetch.mock.calls.at(-1);
    expect(url).toBe("/api/house/selfie-ratings");
    expect(request.method).toBe("PUT");
    expect(JSON.parse(request.body)).toEqual({ model, ratings: reset ? null : [
      { tag: "custom", meaning: "sensitive definition" }, ...inherited.slice(2),
      { tag: "formal", meaning: "A formal occasion, regardless of dress" },
    ] });
  }
});
