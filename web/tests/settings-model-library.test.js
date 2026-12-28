/** @vitest-environment jsdom */
import { expect, it, vi } from "vitest";
import { modelLibrarySection } from "../settings/model-library.js";

const file = { model: "gguf/test/demo:Q4_K_M", bytes: 5831992864, shared: true, id: "first", uses: [] };
const report = { cache: "/Users/test/Model folder", files: [file], available: [], boot_id: "this-boot" };

it("keeps removal explicit, allows cancellation and refreshes after removing only this link", async () => {
  const request = vi.fn().mockResolvedValueOnce(report).mockResolvedValueOnce({shared: true})
    .mockResolvedValueOnce({ ...report, files: [] });
  const refresh = vi.fn();
  const panel = modelLibrarySection(refresh, request);
  document.body.replaceChildren(panel);
  const show = panel.querySelector("button");
  expect(request).not.toHaveBeenCalled();
  show.click();
  await vi.waitFor(() => expect(panel.textContent).toContain("5.8 GB"));
  const remove = panel.querySelector(".model-entry button");
  remove.click();
  expect(panel.textContent).toContain("Other copies");
  expect(document.activeElement.textContent).toBe("Cancel");
  document.activeElement.click();
  expect(document.activeElement).toBe(remove);
  expect(request).toHaveBeenCalledTimes(1);
  remove.click();
  panel.querySelector(".is-armed").click();
  await vi.waitFor(() => expect(panel.textContent).toContain("Shared data remains"));
  expect(request.mock.calls[1]).toEqual(["/api/house/models/remove",
    { method: "POST", body: { boot_id: "this-boot", id: "first" } }]);
  expect(refresh).toHaveBeenCalledOnce();
  expect(document.activeElement).toBe(show);
});

it("shows dependencies without a remove action and handles a changed reuse offer", async () => {
  const request = vi.fn().mockResolvedValueOnce({ ...report,
    files: [{ ...file, blocked: "Switch models first", uses: ["Mia · chat"] }],
    available: [{ ...file, id: "elsewhere", source: "Git checkout" }] })
    .mockRejectedValueOnce(new Error("File changed."));
  const panel = modelLibrarySection(vi.fn(), request);
  panel.querySelector("button").click();
  await vi.waitFor(() => expect(panel.textContent).toContain("Mia · chat"));
  expect(panel.querySelector(".model-entry button").textContent).toBe("Reuse file");
  expect(panel.querySelectorAll(".model-entry button")).toHaveLength(1);
  panel.querySelector(".model-entry button").click();
  await vi.waitFor(() => expect(panel.textContent).toContain("File changed"));
  expect(request.mock.calls[1]).toEqual(["/api/house/models/reuse",
    { method: "POST", body: { boot_id: "this-boot", id: "elsewhere", model: file.model } }]);
  expect(panel.querySelector(".model-entry")).toBeNull();
});

it("explains a refused file and requires confirmation to discard it", async () => {
  const request = vi.fn().mockResolvedValueOnce({ ...report, files: [{ ...file, refused: true }] });
  const panel = modelLibrarySection(vi.fn(), request);
  panel.querySelector("button").click();
  await vi.waitFor(() => expect(panel.textContent).toContain("Failed its safety check"));
  const discard = panel.querySelector(".model-entry button");
  expect(discard.textContent).toBe("Discard");
  discard.click();
  expect(panel.textContent).toContain("download and check a fresh copy");
  expect(request).toHaveBeenCalledTimes(1);
});
