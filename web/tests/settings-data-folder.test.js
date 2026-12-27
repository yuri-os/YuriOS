/** @vitest-environment jsdom */
import { expect, it, vi } from "vitest";
import { dataFolderSection } from "../settings/data-folder.js";

const folders = { root: "/Users/유리/My House", data: "/Volumes/Storage/Characters" };

it("shows both locations and asks the host to open its own folder once", async () => {
  const request = vi.fn().mockResolvedValue({ ok: true });
  const panel = dataFolderSection(folders, request);
  expect([...panel.querySelectorAll("code")].map((node) => node.textContent))
    .toEqual([folders.root, folders.data]);
  const open = panel.querySelector("button");
  expect(request).not.toHaveBeenCalled();
  open.click();
  open.click();
  expect(open.disabled).toBe(true);
  expect(request).toHaveBeenCalledExactlyOnceWith("/api/house/open-data-folder",
    { method: "POST", body: {} });
  await Promise.resolve();
  expect(open.disabled).toBe(false);
});

it("leaves the path visible when there is no desktop", async () => {
  const panel = dataFolderSection(folders, async () => { throw new Error("No file manager"); });
  const open = panel.querySelector("button");
  open.click();
  await Promise.resolve();
  expect(panel.querySelector('[role="status"]').textContent).toContain("No file manager");
  expect(panel.textContent).toContain(folders.root);
  expect(open.disabled).toBe(false);
});
