/** @vitest-environment jsdom */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { beginWelcome, dismissWelcome, lastChat, trackChat, welcomeCharacter,
  LAST_CHAT } from '../shared/first-chat.js';
import { normalizeCharacter } from '../dashboard/model.js';

const setup = { character_id: 'yuri', character_created_at: 'generation-a' };
const yuri = normalizeCharacter({ id: 'yuri', state: 'ready', created_at: 'generation-a', model: 'custom' });
const mika = normalizeCharacter({ id: 'mika', state: 'idle', created_at: 'generation-b', model: 'custom' });
let input;

beforeEach(() => {
  document.body.innerHTML = '<div class="composer"><input id="text"></div>';
  input = document.querySelector('input');
  window.WorldChat = { opening: { created: 'generation-a', newChat: true } };
  beginWelcome(setup);
});

afterEach(() => {
  vi.useRealTimers();
  window.localStorage.clear();
  delete window.WorldChat;
  document.body.replaceChildren();
  document.documentElement.removeAttribute('data-room');
  document.documentElement.removeAttribute('data-embed');
  history.replaceState({}, '', '/');
});

it('only shows the welcome after setup, and remembers dismissal', () => {
  expect(welcomeCharacter([{ ...yuri, model: 'NONE' }])).toBeNull();
  expect(welcomeCharacter([mika])).toBeNull();
  expect(welcomeCharacter([yuri, mika])).toBe(yuri);
  dismissWelcome();
  beginWelcome(setup);
  expect(welcomeCharacter([yuri])).toBeNull();
});

it('starters fill an editable draft and never send a request', () => {
  const send = vi.fn();
  input.addEventListener('keydown', send);
  trackChat(input, 'yuri');
  expect(document.querySelectorAll('.chat-starters button')).toHaveLength(2);
  document.querySelector('.chat-starters button').click();
  expect(input.value).toBe('Tell me about yourself.');
  expect(document.activeElement).toBe(input);
  expect(send).not.toHaveBeenCalled();
  expect(document.querySelector('.chat-starters')).toBeNull();
  expect(lastChat(yuri)).toBeNull();
});

it('keeps an existing draft when opening history is late', () => {
  window.WorldChat.opening = null;
  trackChat(input, 'yuri');
  input.value = 'My own words';
  window.WorldChat.opening = { newChat: true, created: 'generation-a' };
  window.dispatchEvent(new Event('room-history'));
  expect(document.querySelector('.chat-starters')).toBeNull();
  expect(input.value).toBe('My own words');
});

it('never offers a starter over a previous conversation', () => {
  window.WorldChat.opening.newChat = false;
  trackChat(input, 'yuri');
  expect(document.querySelector('.chat-starters')).toBeNull();
});

it.each([
  ['/characters/yuri/text/', 'Text', '', 'text'],
  ['/characters/yuri/text/?embed=world', 'Text', 'world', 'sanctuary'],
  ['/live2d/?character=yuri', '', '', 'live2d'],
])('remembers only an answered turn from this composer on %s', (path, room, embed, expected) => {
  history.replaceState({}, '', path);
  document.documentElement.dataset.room = room;
  document.documentElement.dataset.embed = embed;
  const chat = trackChat(input, yuri.id);
  chat.sent('request');
  chat.replied('greeting', 'message');
  chat.replied('request', null);
  expect(lastChat(yuri)).toBeNull();
  expect(welcomeCharacter([yuri])).toBe(yuri);
  chat.replied('request', 'reply');
  expect(lastChat(yuri)?.room).toBe(expected);
  expect(welcomeCharacter([yuri])).toBeNull();
  expect(Object.keys(lastChat(yuri)).sort()).toEqual(['at', 'created', 'id', 'room']);
  expect(lastChat(mika)).toBeNull();
  expect(lastChat({ ...yuri, reviewRequired: true })).toBeNull();
  expect(lastChat({ ...yuri, state: 'offline' })).toBeNull();
  expect(lastChat({ ...yuri, raw: { created_at: 'replacement' } })).toBeNull();
  window.dispatchEvent(new CustomEvent('world-ev', { detail: { type: 'message', role: 'assistant' } }));
  expect(lastChat(yuri)?.room).toBe(expected);
});

it('keeps a newer conversation when an older request finishes last', () => {
  vi.useFakeTimers();
  const chat = trackChat(input, 'yuri');
  chat.sent('old');
  vi.advanceTimersByTime(100);
  localStorage.setItem(LAST_CHAT, JSON.stringify({ id: 'mika', room: 'text', at: Date.now(), created: 'generation-b' }));
  chat.replied('old', 'late');
  expect(lastChat(yuri)).toBeNull();
  expect(lastChat(mika)?.room).toBe('text');
});

it('ignores corrupted storage and never treats a stored URL as a destination', () => {
  localStorage.setItem(LAST_CHAT, 'invalid');
  expect(lastChat(yuri)).toBeNull();
  localStorage.setItem(LAST_CHAT, JSON.stringify({ id: 'yuri', room: 'https://example.com/', at: Date.now(), created: 'generation-a' }));
  expect(lastChat(yuri)).toBeNull();
});
