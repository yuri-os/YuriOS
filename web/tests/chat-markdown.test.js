/** @vitest-environment jsdom */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, expect, it, vi } from 'vitest';

const SOURCE = readFileSync(resolve(process.cwd(), 'js/chat.js'), 'utf8');

class FakeEventSource {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.close = vi.fn();
    FakeEventSource.instances.push(this);
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
  delete window.WorldChat;
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

async function room() {
  document.body.innerHTML = '<div id="messages"></div>';
  window.YuriOSRuntime = { apiPath: (path) => path, httpPath: (path) => path };
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (String(url).startsWith('/api/history')) {
      return { ok: true, json: async () => ({ messages: [] }) };
    }
    if (url === '/api/inbox') return { ok: true, json: async () => ({ entries: [] }) };
    throw new Error(`unexpected request: ${url}`);
  }));
  vi.stubGlobal('EventSource', FakeEventSource);

  // eslint-disable-next-line no-new-func
  new Function(SOURCE)();
  await window.WorldChat.connect();
  const es = FakeEventSource.instances[0];
  es.onopen();
  // live `message` events queue behind the opening backfill (chat.js), so give
  // the history fetch a tick to land before the test speaks
  await new Promise((resolve) => setTimeout(resolve, 20));
  return es;
}

let counter = 0;
const her = (es, text, extra = {}) => {
  counter += 1;
  es.onmessage({
    data: JSON.stringify({
      type: 'message', id: `m${counter}`, role: 'assistant', text,
      ts: '2026-12-01T10:00:00', ...extra,
    }),
  });
  return document.getElementById('messages').lastElementChild;
};
const bubble = () => document.querySelector('#messages .msg.her:last-of-type');

it('renders emphasis, code, lists, quotes and rules instead of a wall of text', async () => {
  const es = await room();
  her(es, '**Still here.** *she leans in* and `tea` is on.\n\n- one\n- two\n\n> quiet\n\n---');
  const html = bubble().innerHTML;

  expect(bubble().querySelector('strong').textContent).toBe('Still here.');
  expect(bubble().querySelector('em').textContent).toBe('she leans in');
  expect(bubble().querySelector('code.md-inline').textContent).toBe('tea');
  expect(bubble().querySelectorAll('.md-list li')).toHaveLength(2);
  expect(bubble().querySelector('.md-quote').textContent).toContain('quiet');
  expect(bubble().querySelector('.md-rule')).not.toBeNull();
  expect(html).not.toContain('<p class="md-p">**');
});

it('keeps a line break a line break, because three lines are three bubbles', async () => {
  const es = await room();
  her(es, 'one\ntwo\nthree');
  expect(bubble().querySelectorAll('.md-p')).toHaveLength(1);
  expect(bubble().querySelector('.md-p').innerHTML).toBe('one<br>two<br>three');
});

it('renders a fenced block as code, verbatim', async () => {
  const es = await room();
  her(es, 'look:\n```\nconst x = 1 < 2;\n```');
  const code = bubble().querySelector('pre.md-code code');
  expect(code.textContent).toBe('const x = 1 < 2;');
});

it('escapes everything: her words are text, never markup', async () => {
  const es = await room();
  her(es, '<script>window.pwned = 1</script> <img src=x onerror="window.pwned=2">');
  expect(window.pwned).toBeUndefined();
  expect(bubble().querySelector('script')).toBeNull();
  expect(bubble().querySelector('img')).toBeNull();
  expect(bubble().textContent).toContain('<script>');
});

it('links only http(s), and never opens a javascript: href', async () => {
  const es = await room();
  her(es, 'see [the docs](https://example.com/x) and [bad](javascript:alert(1))');
  const links = bubble().querySelectorAll('a');
  expect(links).toHaveLength(1);
  expect(links[0].getAttribute('href')).toBe('https://example.com/x');
  expect(links[0].getAttribute('rel')).toContain('noopener');
  expect(bubble().textContent).toContain('[bad](javascript:alert(1))');
});

it('a path on her desk is still a control — but not inside code', async () => {
  const es = await room();
  her(es, 'it is in goals/g-123.md\n\n```\ngoals/g-123.md\n```');
  const buttons = bubble().querySelectorAll('.msg-file');
  expect(buttons).toHaveLength(1);
  expect(buttons[0].dataset.path).toBe('goals/g-123.md');
  expect(bubble().querySelector('.md-code').querySelector('.msg-file')).toBeNull();
});

it('a draft is not markdown yet: half a bold is not emphasis', async () => {
  const es = await room();
  es.onmessage({ data: JSON.stringify({ type: 'draft', text: '**Still her' }) });
  await new Promise((resolve) => setTimeout(resolve, 260));
  const draft = document.querySelector('.msg.her.draft');
  expect(draft.querySelector('strong')).toBeNull();
  expect(draft.textContent).toContain('**Still her');
});

it('her own words stay plain — your **bold** is not rendered', async () => {
  const es = await room();
  es.onmessage({
    data: JSON.stringify({
      type: 'message', id: 'u1', role: 'user', text: '**bold** and goals/g-1.md',
      ts: '2026-12-01T10:00:01',
    }),
  });
  const mine = document.querySelector('.msg.you');
  expect(mine.querySelector('strong')).toBeNull();
  expect(mine.querySelector('.msg-file')).toBeNull();
  expect(mine.textContent).toContain('**bold**');
});

it('names a murmur as a murmur, not as a greeting', async () => {
  const es = await room();
  her(es, 'It is quiet in here.', { origin: 'murmur', proactive: true });
  const tag = bubble().querySelector('.who em');
  expect(tag.textContent).toBe('· murmuring to herself');
  expect(tag.className).toBe('murmur');

  her(es, 'There you are.', { proactive: true });
  expect(bubble().querySelector('.who em').textContent).toBe('· she spoke first');
});
