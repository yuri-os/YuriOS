import type { GamePackage } from '@yuri3d/core';
import { ActivityDef, createActivitiesPackage } from '@yuri3d/gameplay-activities';
import { BuildingDef, createBuildingPackage } from '@yuri3d/gameplay-building';
import { StoryDef, createDatingPackage, storyReferences } from '@yuri3d/gameplay-dating';
import { CropDef, createFarmingPackage, type Soil } from '@yuri3d/gameplay-farming';
import type { Dialogue } from '@yuri3d/gameplay-dialogue';
import { HorrorConfig, createHorrorPackage, type Lock, type Pickup } from '@yuri3d/gameplay-horror';
import type { Interactable, VerbHandler } from '@yuri3d/gameplay-interaction';
import { ItemDef, ShopDef, createInventoryPackage, type Inventory, type InventoryPackage } from '@yuri3d/gameplay-inventory';
import { QuestDef, createQuestPackage } from '@yuri3d/gameplay-quest';
import { createSocialPackage, type Friendship } from '@yuri3d/gameplay-social';
import { TimeConfig, createTimePackage } from '@yuri3d/gameplay-time';
import { SCHEMA_VERSION, Type, parse, type AssetManifest, type SceneFile, type Static, type StaticBox } from '@yuri3d/schema';

/** Which pack each one needs, in the order they are built. */
const PACKS = { time: [], inventory: [], farming: ['time', 'inventory'], social: ['inventory'], quest: ['inventory', 'social'], horror: ['inventory'], building: ['inventory'], activities: ['inventory'], dating: [] } as const;
export type PackName = keyof typeof PACKS;
/** Which section of content each pack plays with. Inventory also reads `shops`. */
const SECTIONS: Partial<Record<PackName, keyof GameContent>> = { time: 'time', inventory: 'items', farming: 'crops', quest: 'quests', horror: 'horror', building: 'building', activities: 'activities', dating: 'story' };

const PackId = Type.Union((Object.keys(PACKS) as PackName[]).map((name) => Type.Literal(name)));

/** Definitions a game's packs play with. Never saved: a save holds state that refers to them by ID. */
export const GameContent = Type.Object({
  schemaVersion: Type.Literal(SCHEMA_VERSION),
  id: Type.String({ minLength: 1 }),
  /** The game packs this content turns on. Anything not listed is not part of the running game. */
  packs: Type.Array(PackId, { minItems: 1 }),
  time: Type.Optional(TimeConfig),
  items: Type.Optional(Type.Array(ItemDef)),
  shops: Type.Optional(Type.Array(ShopDef)),
  crops: Type.Optional(Type.Array(CropDef)),
  quests: Type.Optional(Type.Array(QuestDef)),
  horror: Type.Optional(HorrorConfig),
  building: Type.Optional(BuildingDef),
  activities: Type.Optional(Type.Array(ActivityDef)),
  story: Type.Optional(StoryDef),
}, { additionalProperties: false });
export type GameContent = Static<typeof GameContent>;

function uniqueIds(kind: string, list: readonly { id: string }[]): Set<string> {
  const ids = new Set<string>();
  for (const { id } of list) {
    if (ids.has(id)) throw new Error(`Content has duplicate ${kind} ${id}`);
    ids.add(id);
  }
  return ids;
}

/** Each pack that is on has its data and what it needs, and data with no pack to use it is a mistake. */
function checkPacks(content: GameContent): void {
  const on = new Set<PackName>(content.packs);
  for (const name of on) {
    for (const need of PACKS[name]) if (!on.has(need)) throw new Error(`Pack ${name} needs pack ${need}`);
  }
  for (const [name, section] of Object.entries(SECTIONS) as [PackName, keyof GameContent][]) {
    if (on.has(name) && content[section] === undefined) throw new Error(`Pack ${name} needs \`${section}\` in the content`);
    if (!on.has(name) && content[section] !== undefined) throw new Error(`Content has \`${section}\`, but pack ${name} is not on`);
  }
  if (content.shops && !on.has('inventory')) throw new Error('Content has `shops`, but pack inventory is not on');
}

/** Fails before play on any reference that leads nowhere, between content, scene and assets. */
export function parseContent(raw: unknown, scene: SceneFile, manifest: AssetManifest): GameContent {
  const content = parse(GameContent, raw, `content ${scene.content}`);
  checkPacks(content);
  const items = uniqueIds('item', content.items ?? []);
  const shops = uniqueIds('shop', content.shops ?? []);
  uniqueIds('crop', content.crops ?? []);
  uniqueIds('quest', content.quests ?? []);
  const activities = uniqueIds('activity', content.activities ?? []);
  uniqueIds('furnishing', content.building?.furnishings ?? []);
  const needItem = (where: string, item: string) => {
    if (!items.has(item)) throw new Error(`${where} refers to unknown item ${item}`);
  };
  const assets = (kind: string) => new Set(manifest.assets.filter((asset) => asset.kind === kind).map((asset) => asset.id));
  const models = assets('glb');
  const images = assets('image');
  for (const shop of content.shops ?? []) for (const { item } of shop.sells) needItem(`Shop ${shop.id}`, item);
  for (const crop of content.crops ?? []) {
    needItem(`Crop ${crop.id}`, crop.seedItem);
    needItem(`Crop ${crop.id}`, crop.produceItem);
    for (const model of [crop.sproutModel, crop.grownModel]) {
      if (!models.has(model)) throw new Error(`Crop ${crop.id} uses ${model}, which is not a GLB in the manifest`);
    }
  }
  for (const weapon of content.horror?.weapons ?? []) {
    needItem(`Weapon ${weapon.item}`, weapon.item);
    needItem(`Weapon ${weapon.item}`, weapon.ammo);
  }
  for (const heal of content.horror?.healing ?? []) needItem(`Healing ${heal.item}`, heal.item);
  for (const activity of content.activities ?? []) if (activity.reward.item) needItem(`Activity ${activity.id}`, activity.reward.item);
  if (content.story) checkStory(content.story, images);

  const entities = new Map(scene.entities.map((entity) => [entity.id, entity.components]));
  for (const quest of content.quests ?? []) {
    const friend = quest.reward.friendship?.with;
    if (friend && !entities.get(friend)?.['friendship']) throw new Error(`Quest ${quest.id} rewards friendship with ${friend}, who cannot have any`);
  }
  for (const [id, components] of entities) {
    const where = `Entity ${id}`;
    const inventory = components['inventory'] as Inventory | undefined;
    for (const { item } of inventory?.items ?? []) needItem(where, item);
    const shop = components['shop'] as { id: string } | undefined;
    if (shop && !shops.has(shop.id)) throw new Error(`${where} is unknown shop ${shop.id}`);
    const soil = components['soil'] as Soil | undefined;
    if (soil?.crop && !content.crops?.some((crop) => crop.id === soil.crop)) throw new Error(`${where} grows unknown crop ${soil.crop}`);
    const friendship = components['friendship'] as Friendship | undefined;
    for (const item of [...(friendship?.loves ?? []), ...(friendship?.likes ?? []), ...(friendship?.dislikes ?? [])]) needItem(where, item);
    const pickup = components['pickup'] as Pickup | undefined;
    if (pickup) {
      needItem(where, pickup.item);
      if (!models.has(pickup.model)) throw new Error(`${where} shows ${pickup.model}, which is not a GLB in the manifest`);
    }
    const lock = components['lock'] as Lock | undefined;
    if (lock) needItem(where, lock.key);
    const activity = components['activity'] as { id: string } | undefined;
    if (activity && !activities.has(activity.id)) throw new Error(`${where} offers unknown activity ${activity.id}`);
    // Each of these verbs does nothing without the data it works on, so a typo would only show in play.
    const verbs = (components['interactable'] as Interactable | undefined)?.verbs ?? [];
    if (verbs.includes('shop') && !shop) throw new Error(`${where} offers shop but has no shop`);
    if (verbs.includes('gift') && !friendship) throw new Error(`${where} offers gift but has no friendship`);
    if (verbs.some((verb) => ['plant', 'water', 'harvest'].includes(verb)) && !soil) throw new Error(`${where} offers farming but has no soil`);
    if (verbs.includes('collect') && !pickup) throw new Error(`${where} offers collect but has no pickup`);
    if (verbs.includes('unlock') && !lock) throw new Error(`${where} offers unlock but has no lock`);
    if (verbs.includes('shoot') && !components['enemy']) throw new Error(`${where} offers shoot but is not an enemy`);
    if (verbs.includes('play') && !activity) throw new Error(`${where} offers play but has no activity`);
    const dialogue = components['dialogue'] as Dialogue | undefined;
    if (dialogue) {
      const targets = [dialogue.start, ...(dialogue.openings ?? []).map((opening) => opening.node), ...Object.values(dialogue.nodes).flatMap((node) => node.choices.map((choice) => choice.next).filter((next) => next !== null))];
      for (const node of targets) {
        if (!dialogue.nodes[node]) throw new Error(`${where} has dialogue leading to unknown node ${node}`);
      }
    }
  }
  return content;
}

function checkStory(story: StoryDef, images: ReadonlySet<string>): void {
  const characters = uniqueIds('character', story.characters);
  const endings = uniqueIds('ending', story.endings);
  for (const node of storyReferences(story)) {
    if (!story.nodes[node]) throw new Error(`The story leads to unknown node ${node}`);
  }
  for (const character of story.characters) {
    if (!character.portraits['neutral']) throw new Error(`Character ${character.id} has no neutral portrait`);
    for (const image of Object.values(character.portraits)) if (!images.has(image)) throw new Error(`Character ${character.id} uses ${image}, which is not an image in the manifest`);
  }
  for (const image of Object.values(story.backgrounds)) if (!images.has(image)) throw new Error(`Background uses ${image}, which is not an image in the manifest`);
  for (const [id, node] of Object.entries(story.nodes)) {
    if (node.speaker && !characters.has(node.speaker)) throw new Error(`Story node ${id} has unknown speaker ${node.speaker}`);
    if (node.background && !story.backgrounds[node.background]) throw new Error(`Story node ${id} has unknown background ${node.background}`);
    if (node.ending && !endings.has(node.ending)) throw new Error(`Story node ${id} has unknown ending ${node.ending}`);
    if (!node.ending && !node.next && !node.choices?.length && !node.branch?.length) throw new Error(`Story node ${id} leads nowhere`);
    const named = [...(node.branch ?? []).map((entry) => entry.when.character), ...(node.choices ?? []).flatMap((choice) => [...(choice.requires ? [choice.requires.character] : []), ...(choice.effects ?? []).map((effect) => effect.character)])];
    for (const character of named) if (!characters.has(character)) throw new Error(`Story node ${id} refers to unknown character ${character}`);
  }
}

/** Asset IDs the content shows, which a packaged game must carry. */
export function contentAssets(content: GameContent): string[] {
  const crops = (content.crops ?? []).flatMap((crop) => [crop.sproutModel, crop.grownModel]);
  const story = content.story ? [...content.story.characters.flatMap((character) => Object.values(character.portraits)), ...Object.values(content.story.backgrounds)] : [];
  return [...crops, ...story];
}

/** The packs a game plays with, and the verbs they answer to. Only what the content lists is built. */
export function gamePacks(content: GameContent, sceneBoxes: readonly StaticBox[] = []): { packages: GamePackage[]; verbs: Record<string, VerbHandler> } {
  const on = new Set<PackName>(content.packs);
  const packages: GamePackage[] = [];
  let verbs: Record<string, VerbHandler> = {};
  const add = <T extends GamePackage & { verbs?: Record<string, VerbHandler> }>(pack: T): T => {
    packages.push(pack);
    verbs = { ...verbs, ...pack.verbs };
    return pack;
  };
  if (on.has('time')) add(createTimePackage(content.time!));
  let inventory: InventoryPackage | null = null;
  if (on.has('inventory')) inventory = add(createInventoryPackage(content.items!, content.shops ?? []));
  if (on.has('farming')) add(createFarmingPackage(content.crops!, inventory!));
  if (on.has('social')) add(createSocialPackage(inventory!));
  if (on.has('quest')) add(createQuestPackage(content.quests!));
  if (on.has('horror')) add(createHorrorPackage(content.horror!, inventory!, sceneBoxes));
  if (on.has('building')) add(createBuildingPackage(content.building!, sceneBoxes));
  if (on.has('activities')) add(createActivitiesPackage(content.activities!, inventory!));
  if (on.has('dating')) add(createDatingPackage(content.story!));
  return { packages, verbs };
}
