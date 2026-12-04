export const CHARACTER_TABS = Object.freeze([
  { id: "settings", title: "Settings" },
  { id: "jobs", title: "Night jobs" },
  { id: "scenes", title: "Selfie scenes" },
  { id: "skills", title: "Skills" },
  { id: "blocks", title: "Blocks" },
]);

export function characterSettingsHash(characterId, tab = "settings") {
  return `#/character/${encodeURIComponent(characterId)}/${tab}`;
}
