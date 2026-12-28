/* The switchboard is always home (SPEC §32.1). A browser remembers only
 * enough to offer a door. Neither an inbox update nor a greeting is a turn
 * this person initiated. A newly created character may reuse an old id. */
export const LAST_CHAT = 'yurios.lastChat';
export const WELCOME = 'yurios.welcome';

function read(key) {
  try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
}

function write(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* optional */ }
}

function matches(character, saved) {
  return saved?.id === character.id && !!saved.created && saved.created === character.raw.created_at;
}

export function beginWelcome(setup) {
  const created = setup.character_created_at;
  const saved = read(WELCOME);
  if (!created || !setup.character_id ||
      (saved?.created === created && saved.id === setup.character_id)) return;
  write(WELCOME, { id: setup.character_id, created });
}

export function dismissWelcome() {
  const saved = read(WELCOME);
  if (saved && !saved.done) write(WELCOME, { ...saved, done: true });
}

export function welcomeCharacter(characters) {
  const saved = read(WELCOME);
  if (!saved || saved.done) return null;
  return characters.find(c => matches(c, saved) && c.model !== 'NONE') || null;
}

export function canChat(character) {
  return !character.reviewRequired && !['attention', 'unknown', 'offline', 'starting'].includes(character.state);
}

export function lastChat(character) {
  const saved = read(LAST_CHAT);
  if (!matches(character, saved) || !canChat(character) ||
      !['sanctuary', 'live2d', 'text'].includes(saved.room) ||
      !Number.isFinite(saved.at) || !Number.isFinite(+new Date(saved.at))) return null;
  return saved;
}

function roomKind() {
  if (document.documentElement.dataset.embed === 'world') return 'sanctuary';
  if (/\/live2d\/?$/.test(location.pathname)) return 'live2d';
  return document.documentElement.dataset.room === 'Text' ? 'text' : 'sanctuary';
}

// HTTP responses, the live stream and voice acknowledgements can race. Match
// just the requests this composer sent. Order by the user's send, so a late
// response from a second tab cannot replace a newer conversation.
export function trackChat(input, id) {
  const sent = new Map();
  let completed = null;
  let starters;
  function hide() {
    starters?.remove();
    starters = null;
  }

  function save() {
    const created = window.WorldChat?.opening?.created;
    if (!completed || !created || !id) return;
    const previous = read(LAST_CHAT);
    if (!(previous?.at > completed.at && previous.at <= Date.now())) {
      write(LAST_CHAT, { id, created, ...completed });
    }
    dismissWelcome();
  }

  function opening() {
    save();
    const history = window.WorldChat?.opening;
    const composer = input?.closest('.composer');
    if (!composer || !history?.newChat || starters || sent.size || completed ||
        input.value || document.querySelector('#messages .msg.you') ||
        document.documentElement.classList.contains('desktop')) return;
    starters = document.createElement('div');
    starters.className = 'chat-starters';
    starters.setAttribute('role', 'group');
    starters.setAttribute('aria-label', 'Conversation starters');
    for (const text of ['Tell me about yourself.', 'What can we do together?']) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = text;
      button.onclick = () => {
        if (input.disabled || input.value) return;
        input.value = text;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus();
      };
      starters.append(button);
    }
    composer.prepend(starters);
    input.addEventListener('input', hide, { once: true });
  }

  if (window.WorldChat?.opening) opening();
  else window.addEventListener('room-history', opening, { once: true });
  window.addEventListener('world-ev', event => {
    if (event.detail?.type === 'message' && event.detail.role === 'user') hide();
  });
  return {
    sent(clientId) {
      hide();
      sent.set(clientId, { at: Date.now(), room: roomKind() });
      if (sent.size > 16) sent.delete(sent.keys().next().value);
    },
    replied(clientId, messageId) {
      const chat = sent.get(clientId);
      if (!chat || !messageId) return;
      sent.delete(clientId);
      if (completed && completed.at > chat.at) return;
      completed = chat;
      save();
    },
  };
}
