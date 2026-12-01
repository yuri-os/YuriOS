import type { StoryView } from '@yuri3d/gameplay-dating';
import type { SimulationLink } from '@yuri3d/runtime/view';
import type { AssetEntry, HostToView, SessionSnapshot } from '@yuri3d/schema';
import { readSave, writeSave } from './saves.ts';

const QUICK_SLOT = 'quick';
const NOTICE_MS = 2500;
const element = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;

/** Plays a story in the page, with no canvas: portraits and backgrounds are plain images. */
export function runStoryView(link: SimulationLink): void {
  const story = element('story');
  const background = element('story-background');
  const portrait = element<HTMLImageElement>('story-portrait');
  const speaker = element('story-speaker');
  const text = element('story-text');
  const choices = element('story-choices');
  const points = element('story-points');
  const log = element('story-log');
  const notice = element('notice');
  const next = element<HTMLButtonElement>('story-next');
  const skip = element<HTMLButtonElement>('story-skip');
  const fastForward = element<HTMLButtonElement>('story-ff');
  const historyButton = element<HTMLButtonElement>('story-history');

  for (const id of ['scene', 'hud', 'panel']) element(id).hidden = true;
  story.hidden = false;

  let actor: string | null = null;
  let assetBase = '';
  let assets = new Map<string, AssetEntry>();
  let shown = '';
  let requests = 0;

  const send = (type: string, extra: Record<string, unknown> = {}) => {
    const command: { type: string; [key: string]: unknown } = { type, actor, ...extra };
    if (actor) link.send({ type: 'command', command });
  };
  const urlOf = (asset: string | null) => {
    const entry = asset ? assets.get(asset) : undefined;
    return entry ? `${assetBase}${entry.uri}?v=${entry.sha256.slice(0, 12)}` : null;
  };
  const notify = (message: string) => {
    notice.textContent = message;
    setTimeout(() => {
      if (notice.textContent === message) notice.textContent = '';
    }, NOTICE_MS);
  };

  const render = (session: SessionSnapshot) => {
    actor = session.controlled;
    const view = session.packs?.['gameplay.dating'] as StoryView | null | undefined;
    if (!view) return;
    const key = JSON.stringify(view);
    if (key === shown) return;
    shown = key;

    const backgroundUrl = urlOf(view.background);
    background.style.backgroundImage = backgroundUrl ? `url("${backgroundUrl}")` : 'none';
    const portraitUrl = urlOf(view.portrait);
    portrait.hidden = !portraitUrl;
    if (portraitUrl && portrait.getAttribute('src') !== portraitUrl) portrait.src = portraitUrl;
    portrait.alt = view.speaker ?? '';
    speaker.textContent = view.ending ? `Ending: ${view.ending.name}` : view.speaker ?? '';
    text.textContent = view.text;
    choices.replaceChildren(...view.choices.map((choice, index) => {
      const option = document.createElement('button');
      option.type = 'button';
      option.textContent = `${index + 1}. ${choice.label}`;
      option.addEventListener('click', () => send('StoryChoose', { choice: index }));
      return option;
    }));
    next.disabled = !view.canAdvance;
    skip.disabled = !view.canAdvance;
    fastForward.disabled = !view.canAdvance;
    points.textContent = view.relationships.map((relation) => `${relation.name} ${relation.points}`).join('  ·  ');
    log.replaceChildren(...view.history.map((entry) => {
      const line = document.createElement('li');
      line.textContent = `${entry.choice ? `> ${entry.choice}: ` : ''}${entry.speaker ? `${entry.speaker}: ` : ''}${entry.text}`;
      return line;
    }));
  };

  const save = () => link.send({ type: 'save.request', id: `save-${++requests}` });
  const load = async () => {
    try {
      const stored = await readSave(QUICK_SLOT);
      if (stored) link.send({ type: 'load.request', id: `load-${++requests}`, save: stored });
      else notify('No saved game yet');
    } catch (error) {
      notify(`Could not read the save: ${String(error)}`);
    }
  };

  next.addEventListener('click', () => send('StoryAdvance'));
  skip.addEventListener('click', () => send('StorySkip'));
  fastForward.addEventListener('click', () => send('StorySkip', { unread: true }));
  historyButton.addEventListener('click', () => {
    log.hidden = !log.hidden;
    historyButton.setAttribute('aria-pressed', String(!log.hidden));
  });
  element('story-save').addEventListener('click', save);
  element('story-load').addEventListener('click', () => void load());
  window.addEventListener('keydown', (event) => {
    if (event.repeat) return;
    if (event.code === 'Space' && document.activeElement?.tagName !== 'BUTTON') {
      event.preventDefault();
      send('StoryAdvance');
    } else if (event.code === 'F5') {
      event.preventDefault();
      save();
    } else if (event.code === 'F9') {
      event.preventDefault();
      void load();
    } else {
      const digit = /^Digit([1-9])$/.exec(event.code);
      if (digit) send('StoryChoose', { choice: Number(digit[1]) - 1 });
    }
  });

  link.onClose(() => {
    element('error').textContent = 'Disconnected from the world. It keeps running; reload this page to view it again.';
  });
  link.onMessage((message: HostToView) => {
    switch (message.type) {
      case 'welcome':
        assetBase = message.assetBase;
        assets = new Map(message.assets.map((asset) => [asset.id, asset]));
        shown = '';
        if (message.snapshot.session) render(message.snapshot.session);
        break;
      case 'snapshot':
        if (message.snapshot.session) render(message.snapshot.session);
        break;
      case 'capture.request':
        // There is no canvas to read, so an agent is told so at once instead of timing out.
        link.send({ type: 'capture.result', id: message.id, error: 'A story scene has no 3D view. Take a page screenshot instead.', tick: 0, viewport: [0, 0], camera: { position: [0, 0, 0], target: [0, 0, 0], fov: 1 } });
        break;
      case 'save.result':
        if (!message.save) notify(`Save failed: ${message.error ?? 'no data returned'}`);
        else writeSave(QUICK_SLOT, message.save).then(() => notify('Saved'), (error: unknown) => notify(`Save failed: ${String(error)}`));
        break;
      case 'load.result':
        notify(message.error ? `Could not load: ${message.error}` : 'Loaded');
        break;
    }
  });
  window.addEventListener('pagehide', () => link.close());
}
