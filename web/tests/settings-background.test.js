/** @vitest-environment jsdom */
import { expect, it, vi } from "vitest";
import { backgroundSection } from "../settings/background.js";

const local = { restartable: true, folders: {}, boot_id: "this-boot" };

it("explains background work and requires two presses with no pending edits", async () => {
  let changes = 1;
  const request = vi.fn().mockResolvedValue({ stopping: true });
  const quit = vi.fn();
  const panel = backgroundSection(local, () => changes, quit, request);
  const button = panel.querySelector("button");
  expect(panel.textContent).toContain("Closing this tab");
  expect(panel.textContent).toContain("unfinished chat model download will start over");
  button.click();
  button.click();
  expect(request).not.toHaveBeenCalled();
  expect(panel.textContent).toContain("Save or discard");
  changes = 0;
  button.click();
  expect(request).not.toHaveBeenCalled();
  button.click();
  expect(button.disabled).toBe(true);
  expect(request).toHaveBeenCalledExactlyOnceWith("/api/house/quit",
    { method: "POST", body: { boot_id: "this-boot" } });
  await Promise.resolve();
  expect(quit).toHaveBeenCalledOnce();
});

it("leaves the controls available when quit failed", async () => {
  const quit = vi.fn();
  const panel = backgroundSection(local, () => 0, quit, async () => { throw Error("Refresh"); });
  const button = panel.querySelector("button");
  button.click();
  button.click();
  await Promise.resolve();
  expect(quit).not.toHaveBeenCalled();
  expect(button.disabled).toBe(false);
  expect(panel.textContent).toContain("Refresh");
});

it("omits quit for a remote or unsupervised window", () => {
  for (const house of [{ ...local, folders: null }, { ...local, restartable: false, why_not: "Close it." }]) {
    const panel = backgroundSection(house, () => 0, vi.fn());
    expect(panel.querySelector("button")).toBeNull();
    expect(panel.textContent).toContain(house.why_not || "computer running YuriOS");
  }
});
