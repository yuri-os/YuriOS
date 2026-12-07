import type { ActorSnapshot, EditFile, Inspection, StaticBox, Vec3, Welcome } from '@yuri3d/schema';

export interface TreeItem {
  id: string;
  label: string;
  /** Where to draw the selection. Null for something with no place in the world. */
  box: Pick<StaticBox, 'center' | 'halfExtents'> | null;
  /** Shown as this item's properties. */
  properties: unknown;
  /** Where this is authored in the scene file. Null for something the scene file does not hold. */
  source: string | null;
}

export interface TreeGroup {
  name: string;
  items: TreeItem[];
}

const ACTOR_HALF_WIDTH = 0.35;
const ACTOR_HEIGHT = 1.6;
const MODEL_MARKER: Vec3 = [0.5, 0.5, 0.5];

/** Everything in the scene, grouped. A pure function of what the host sent, so it can be tested without a page. */
export function buildTree(welcome: Welcome, inspection: Inspection | null, actors: readonly ActorSnapshot[]): TreeGroup[] {
  const entities = inspection?.entities ?? {};
  const actorItems = actors.map((actor): TreeItem => ({
    id: actor.id,
    label: `${actor.id} (${actor.mode})`,
    box: {
      center: [actor.position[0], actor.position[1] + ACTOR_HEIGHT / 2, actor.position[2]],
      halfExtents: [ACTOR_HALF_WIDTH, ACTOR_HEIGHT / 2, ACTOR_HALF_WIDTH],
    },
    properties: entities[actor.id] ?? actor,
    source: `entities/#${actor.id}`,
  }));
  const actorIds = new Set(actors.map((actor) => actor.id));
  const boxes = new Map(welcome.scene.staticBoxes.map((box) => [box.id, box]));

  const others = Object.entries(entities)
    .filter(([id]) => !actorIds.has(id))
    .map(([id, components]): TreeItem => ({ id, label: id, box: boxes.get(id) ?? null, properties: components, source: id.startsWith('_') ? null : `entities/#${id}` }));
  const modelItems = welcome.scene.models.map((model): TreeItem => ({
    id: model.id,
    label: `${model.id} (${model.asset})`,
    box: boxes.get(model.id) ?? { center: [model.position[0], model.position[1] + MODEL_MARKER[1], model.position[2]], halfExtents: MODEL_MARKER },
    properties: { ...model, entry: welcome.assets.find((asset) => asset.id === model.asset)?.model },
    source: `models/#${model.id}`,
  }));
  const taken = new Set([...others.map((item) => item.id), ...modelItems.map((item) => item.id)]);
  const boxItems = welcome.scene.staticBoxes
    .filter((box) => !taken.has(box.id))
    .map((box): TreeItem => ({ id: box.id, label: box.id, box, properties: box, source: `staticBoxes/#${box.id}` }));

  return [
    { name: 'Actors', items: actorItems },
    { name: 'Other entities', items: others },
    { name: 'Models', items: modelItems },
    { name: 'Boxes', items: boxItems },
  ].filter((group) => group.items.length > 0);
}

/** Edits one item's whole authored data, from the text in the panel. Throws if the text is not JSON. */
export function setItemEdit(source: string, text: string): EditFile[] {
  return [{ ops: [{ op: 'set', path: source, value: JSON.parse(text) }] }];
}

/** Newest first, as one line each, because a log is read from the latest backward. */
export function logLines(inspection: Inspection | null, diagnostics: readonly string[], errors: readonly string[]): string[] {
  const events = (inspection?.events ?? []).filter((event) => event.type !== 'command.outcome');
  return [
    ...errors.map((line) => `error: ${line}`),
    ...diagnostics,
    ...events.slice().reverse().map((event) => `${event.tick}: ${event.type}${event.data === undefined ? '' : ` ${JSON.stringify(event.data)}`}`),
  ];
}
