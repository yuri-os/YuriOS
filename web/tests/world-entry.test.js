/** @vitest-environment jsdom */
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createWorldSocketLink, mountWorldView } from "@yuri3d/view";
import { request } from "../shared/http.js";

vi.mock("@yuri3d/view", () => ({
  createWorldSocketLink: vi.fn(), mountWorldView: vi.fn(), analyserLevelSource: vi.fn(),
}));
vi.mock("../shared/http.js", () => ({ request: vi.fn() }));

const page = readFileSync("world/index.html", "utf8");
const world = {
  id: "new-york", scene: "new-york", state: "RUNNING", name: "New York",
  assigned_residents: [{ id: "yuri", name: "Yuri" }, { id: "mei", name: "Mei" }],
};
const streams = new Map();
const histories = [];
const arrivals = () => request.mock.calls.filter(([url]) => url.endsWith("/arrive"));
const characterStreams = () => [...streams.keys()].filter(url => url.includes("/characters/"));

beforeEach(async () => {
  vi.resetModules();
  vi.clearAllMocks();
  streams.clear();
  histories.length = 0;
  window.history.replaceState(null, "", "/worlds/new-york/?resident=yuri");
  document.body.innerHTML = new DOMParser().parseFromString(page, "text/html").body.innerHTML;
  vi.stubGlobal("EventSource", class {
    constructor(url) { streams.set(url, this); this.url = url; }
    close() { streams.delete(this.url); }
  });
  request.mockImplementation(async (url, options) => {
    if (url === "/api/worlds/new-york") return { world };
    if (url.includes("/history?")) {
      return new Promise(resolve => histories.push({ url, signal: options?.signal, resolve }));
    }
    return {};
  });
  mountWorldView.mockReturnValue({ setInputEnabled: vi.fn(), dispose: vi.fn() });
  await import("../world/world.js");
});

afterEach(() => {
  window.dispatchEvent(new Event("pagehide"));
  vi.unstubAllGlobals();
});

const room = () => document.getElementById("cp-room");

it("frames one room for the focused resident across repeated world status events", () => {
  const status = streams.get("/api/worlds/events");
  status.onmessage({ data: JSON.stringify({ type: "hello", worlds: [world] }) });
  status.onmessage({ data: JSON.stringify({ type: "world", world }) });
  expect(room().getAttribute("src")).toBe("/characters/yuri/text/?embed=world&world=new-york");
  // The framed room is the one live character subscription (SPEC §40.7): the
  // world page itself opens none and loads no history of its own.
  expect(characterStreams()).toEqual([]);
  expect(histories).toHaveLength(0);
});

it("swaps the framed room when focus changes, and keeps it when focus returns", () => {
  const chips = document.querySelectorAll(".resident-chip");
  chips[1].click();
  expect(room().getAttribute("src")).toBe("/characters/mei/text/?embed=world&world=new-york");
  chips[0].click();
  expect(room().getAttribute("src")).toBe("/characters/yuri/text/?embed=world&world=new-york");
  expect(document.getElementById("cp-name").textContent).toBe("Yuri");
});

it("opens the conversation with the resident the user talks to", () => {
  document.getElementById("cp-close").click();
  expect(document.getElementById("companion-panel").hidden).toBe(true);
  mountWorldView.mock.calls[0][2].onActorTalk("mei");
  expect(document.getElementById("companion-panel").hidden).toBe(false);
  expect(room().getAttribute("src")).toBe("/characters/mei/text/?embed=world&world=new-york");
  // Someone who does not live here is not a conversation this page can open.
  mountWorldView.mock.calls[0][2].onActorTalk("stranger");
  expect(document.getElementById("cp-name").textContent).toBe("Mei");
});

it("follows her voice switch with the world audio socket and answers its pings", () => {
  const sockets = [];
  vi.stubGlobal("WebSocket", class {
    static OPEN = 1;
    constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); }
    send(data) { this.sent.push(data); }
    close() { this.readyState = 3; this.onclose?.(); }
  });
  window.YuriWorldEmbed.setVoiceWanted(true);
  expect(sockets).toHaveLength(1);
  expect(sockets[0].url).toMatch(/\/ws\/worlds\/new-york\/audio$/);
  sockets[0].onmessage({ data: JSON.stringify({ type: "ping" }) });
  expect(sockets[0].sent.map((frame) => JSON.parse(frame).type)).toEqual(["pong"]);
  window.YuriWorldEmbed.setVoiceWanted(false);
  expect(sockets[0].readyState).toBe(3);
  expect(sockets).toHaveLength(1);
});

it.each(["lease first", "welcome first"])("arrives once for the controlling tab (%s)", order => {
  const { onLease } = createWorldSocketLink.mock.calls[0][1];
  const { onWelcome } = mountWorldView.mock.calls[0][2];
  const grant = () => onLease({ active: true });
  const [first, second] = order === "lease first" ? [grant, onWelcome] : [onWelcome, grant];
  first();
  expect(arrivals()).toHaveLength(0);
  second();
  onWelcome();
  grant();
  expect(arrivals()).toHaveLength(1);
  expect(JSON.parse(arrivals()[0][1].body)).toEqual({ actor_id: "yuri" });
});

it("skips the entry arrival for a spectator, including a later transfer of control", () => {
  const { onLease } = createWorldSocketLink.mock.calls[0][1];
  mountWorldView.mock.calls[0][2].onWelcome();
  onLease({ active: false });
  onLease({ active: true });
  expect(arrivals()).toHaveLength(0);
});
