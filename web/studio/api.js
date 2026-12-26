const ROOT = "/api/characters";

export class ApiError extends Error {
  constructor(message, status, payload) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
    // The export refuses in two different voices — `leak` is "no", and
    // `review_required` is "not yet". The studio has to tell them apart, so the
    // exporter's structured detail is lifted onto the error rather than
    // flattened into a message string.
    const detail = payload && typeof payload === "object" ? payload.detail : null;
    const shaped = detail && typeof detail === "object" ? detail : null;
    this.code = shaped?.code || "";
    this.surface = shaped?.surface || "";
    this.field = shaped?.field || "";
    this.overlaps = shaped?.overlaps || [];
  }
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers);
  if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
  headers.set("Accept", "application/json");
  const response = await fetch(path, { ...options, headers });
  const contentType = response.headers.get("content-type") || "";
  if (response.ok && contentType.startsWith("image/")) {
    return { blob: await response.blob(), filename: filenameFrom(response) };
  }
  const payload = contentType.includes("json") ? await response.json() : await response.text();
  if (!response.ok) {
    const detail = typeof payload === "object" ? payload.detail : payload;
    const message = typeof detail === "object" && detail !== null
      ? detail.detail || "The export was refused."
      : detail || `Request failed (${response.status})`;
    throw new ApiError(message, response.status, payload);
  }
  return payload;
}

function filenameFrom(response) {
  const header = response.headers.get("content-disposition") || "";
  return header.match(/filename="([^"]+)"/)?.[1] || "character.png";
}

const at = (id, suffix = "") => `${ROOT}/${encodeURIComponent(id)}${suffix}`;

export const studioApi = Object.freeze({
  template: () => request("/api/studio/template"),
  load: (id) => request(at(id, "/studio")),
  save: (id, draft) => request(at(id, "/studio"), {
    method: "PATCH", body: JSON.stringify({ draft }),
  }),
  preview: (id, options) => request(at(id, "/studio/preview"), {
    method: "POST", body: JSON.stringify(options),
  }),
  exportCard: (id, options) => request(at(id, "/export"), {
    method: "POST", body: JSON.stringify(options),
  }),
  create: (draft, portrait) => request(ROOT, {
    method: "POST", body: JSON.stringify({ draft, portrait }),
  }),
  selfies: (id, { offset = 0, limit = 24 } = {}) =>
    request(at(id, `/selfies?offset=${offset}&limit=${limit}`)),
  // Where she is (SPEC §2.5) — a Vault file, not a card field, so it loads and
  // saves on its own. `deriveSetting` proposes a better room and writes nothing.
  setting: (id) => request(at(id, "/setting")),
  saveSetting: (id, setting) => request(at(id, "/setting"), {
    method: "PUT", body: JSON.stringify({ setting }),
  }),
  deriveSetting: (id, model) => request(at(id, "/setting/derive"), {
    method: "POST", body: JSON.stringify({ model: model || "" }),
  }),
  // Her camera's library — a whole book per character, which *replaces* the
  // shipped one rather than merging over it. DELETE is how you go back.
  selfieBook: (id) => request(at(id, "/selfie-templates")),
  saveSelfieBook: (id, book) => request(at(id, "/selfie-templates"), {
    method: "PUT", body: JSON.stringify({ book }),
  }),
  resetSelfieBook: (id) => request(at(id, "/selfie-templates"), { method: "DELETE" }),
  // How her camera words a picture, per model. Two editable scopes — hers and
  // the house's — each saved whole; read per render, so no restart follows.
  previewSelfie: (id, body) => request(at(id, "/selfie-prompts/preview"), {
    method: "POST", body: JSON.stringify(body),
  }),
  previewIdentity: (id, utility) => request(at(id, "/appearance/preview"), {
    method: "POST", body: JSON.stringify({ utility }),
  }),
  applyIdentity: (id, { identity, negative, revision }) => request(at(id, "/appearance"), {
    method: "PUT", body: JSON.stringify({ identity, negative, revision }),
  }),
  selfiePrompts: (id) => request(at(id, "/selfie-prompts")),
  saveSelfiePrompts: (id, scope, profile) => request(at(id, "/selfie-prompts"), {
    method: "PUT", body: JSON.stringify({ scope, profile }),
  }),
  resetSelfiePrompts: (id, scope) => request(
    at(id, `/selfie-prompts?scope=${encodeURIComponent(scope)}`), { method: "DELETE" }),
  setPortrait: (id, body) => request(at(id, "/portrait"), {
    method: "POST", body: JSON.stringify(body),
  }),
});

/* The house's body library and what one character wears (SPEC §6.8). */
export const bodiesApi = Object.freeze({
  list: () => request("/api/bodies"),
  add: (kind, file) => {
    const body = new FormData();
    body.append("file", file, file.name);
    return request(`/api/bodies/${encodeURIComponent(kind)}`, { method: "POST", body });
  },
  remove: (kind, id) => request(
    `/api/bodies/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`, { method: "DELETE" }),
  worn: (id) => request(at(id, "/body")),
  choose: (id, choice) => request(at(id, "/body"), {
    method: "PUT", body: JSON.stringify(choice),
  }),
});
