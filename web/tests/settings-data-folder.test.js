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

it("measures on demand, labels partial results and replaces them on refresh", async () => {
  const request = vi.fn().mockResolvedValueOnce({
    bytes: { models: 2300000000, conversations: 8200, media: 3100000, backups: 0 }, partial: true,
  }).mockRejectedValueOnce(new Error("Try later."));
  const panel = dataFolderSection(folders, request);
  const measure = panel.querySelectorAll("button")[1];
  expect(request).not.toHaveBeenCalled();
  measure.click();
  measure.click();
  expect(request).toHaveBeenCalledExactlyOnceWith("/api/house/storage");
  await Promise.resolve();
  expect([...panel.querySelectorAll("dd")].map((node) => node.textContent))
    .toEqual(["2.3 GB", "8 kB", "3 MB", "0 B"]);
  expect(panel.textContent).toContain("incomplete");
  measure.click();
  await Promise.resolve();
  expect(panel.querySelector("dl")).toBeNull();
  expect(panel.textContent).toContain("Try later");
  expect(measure.disabled).toBe(false);
});
