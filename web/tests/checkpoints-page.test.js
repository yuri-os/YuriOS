// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderCheckpoints } from "../settings/checkpoints.js";

/* The Checkpoints page with two sites behind it (SPEC §11.5.9, §11.5.10): each is
 * listed on its own, a link goes in the search box, and an unrated preview is
 * covered until you ask for it. */

const theirs = { origin: "huggingface", id: "a/mix", version_id: "hf:a/mix", name: "mix", version: "",
  creator: "a", family: "SDXL · Illustrious", base_model: "Illustrious", status: "best", note: "As-is.",
  nsfw: false, downloads: 5, size_bytes: 7e9, precision: "fp16", file: "mix.safetensors", copies: 2,
  url: "https://huggingface.co/a/mix", images: [{ url: "https://huggingface.co/x.png", nsfw_level: null, unrated: true }],
  variants: [{ file: "mix.safetensors", size_bytes: 7e9, precision: "fp16", loads: true, recommended: true }] };
const ours = { ...theirs, origin: "civitai", id: 1, version_id: 10, name: "Ill", copies: 0, images: [],
  file: "ill.safetensors", url: "https://civitai.com/models/1",
  variants: [{ file: "ill.safetensors", size_bytes: 7e9, loads: true, recommended: true,
    mirror: { origin: "huggingface", name: "a/mix" } }] };

let calls, page, catalog;

beforeEach(() => {
  localStorage.clear();
  calls = [];
  catalog = { models: [ours, theirs], fetched_at: Date.now() / 1000, stale_sources: [], errors: [] };
  page = { key_configured: false, token_configured: false, folder: "/m", backend: "diffusers",
    sources: [{ key: "civitai", label: "Civitai" }, { key: "huggingface", label: "Hugging Face" }],
    current: { path: "", file: "", in_folder: false, pending: false }, hosted_model: "",
    local: { files: [], partial: {} }, free_bytes: 1e12, downloads: [], families: ["SDXL · Illustrious"] };
  vi.stubGlobal("fetch", vi.fn(async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : null;
    calls.push([options.method || "GET", url, body]);
    const answer = url === "/api/house/checkpoints" ? { ...page, catalog }
      : url.includes("/link") ? { id: "a/mix", name: "mix", file: "mix.safetensors", catalog }
        : url.includes("/refresh") ? { ...catalog, stale_sources: [] }
          : url.includes("/downloads") ? { version_id: body?.version_id, file: body?.file, state: "failed", error: "x" } : {};
    return { ok: true, json: async () => answer };
  }));
});
afterEach(() => { vi.unstubAllGlobals(); document.body.replaceChildren(); });

async function open() {
  const container = document.createElement("div");
  document.body.append(container);
  await renderCheckpoints(container, { needsRestart: vi.fn() });
  return container;
}
const press = (root, text) => [...root.querySelectorAll("button")].find((b) => b.textContent === text).click();

it("lists only the stale sites, each on its own", async () => {
  catalog.stale_sources = ["huggingface"];
  await open();
  expect(calls.filter(([, url]) => url.includes("/refresh")).map(([, url]) => url))
    .toEqual(["/api/house/checkpoints/refresh?source=huggingface"]);
});

it("covers an unrated preview until it is pressed, then links to the page", async () => {
  const container = await open();
  const veil = container.querySelector(".is-veiled");
  veil.closest("a").click();
  expect(container.querySelector(".is-veiled")).toBeNull();
  expect(container.querySelector('a.ck-print-link[href="https://huggingface.co/a/mix"] img')).not.toBeNull();
  expect(container.textContent).toContain("and 2 other uploads of it");
});

it("offers a Civitai file from its copy, and sends no address of its own", async () => {
  const container = await open();
  press(container, "Get it from Hugging Face instead");
  await vi.waitFor(() => expect(calls.at(-1)).toEqual(["POST", "/api/house/checkpoints/downloads",
    { version_id: 10, file: "ill.safetensors", mirror: true }]));
});

it("adds a pasted link on Enter, and searches both sites for anything else", async () => {
  const container = await open();
  const enter = (value) => {
    const box = container.querySelector(".ck-search");
    box.value = value;
    box.dispatchEvent(new Event("input"));
    box.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    return box;
  };
  const link = "https://huggingface.co/a/mix/blob/main/Mix.safetensors";
  const box = enter(link);
  await vi.waitFor(() => expect(box.value).toBe("mix"));
  expect(calls.find(([, url]) => url.endsWith("/link"))[2]).toEqual({ link });
  expect(container.textContent).toContain("Added a/mix to the list.");
  enter("some words");
  expect(calls.filter(([, url]) => url.endsWith("/search")).map(([, , body]) => body.source))
    .toEqual(["civitai", "huggingface"]);
});
