/* Per-companion permission choices. Every save quotes the snapshot reviewed,
 * even when a newer revision arrives on the lane stream (SPEC §44.6). */
import { request } from './http.js';

const modes = {
  chat: ['Chat only', 'Wait for my messages. Save the conversation here without summaries or memory search.'],
  remember: ['Chat and remember', 'Allow summaries and memory work after a conversation. No independent messages.'],
  independent: ['Independent companion', 'Also allow greetings, reach-outs, personal goals and nightly work. This uses power and can keep models busy.'],
};
const path = '/api/house/activity';
function el(tag, props, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
const note = textContent => el('p', { textContent });
const button = (textContent, onclick) => el('button', { type: 'button', textContent, onclick });

export function choices(row, setup = false) {
  const select = el('select', { name: 'activity-mode' },
    ...Object.entries(modes).map(([value, [textContent]]) => el('option', { value, textContent })));
  select.value = row.mode || 'chat';
  const description = note('');
  const node = el('div', { className: 'activity-options' },
    el('label', {}, el('strong', { textContent: setup ? 'When I close this tab' : 'Activity mode' }), select),
    description);
  const checks = [];
  function option(key, text, show = () => true) {
    const box = el('input', { type: 'checkbox', name: key, checked: !!row.allow?.includes(key) });
    const label = el('label', {}, box, el('span', { textContent: text }));
    checks.push({ box, label, show });
    node.append(label);
  }
  const remember = () => select.value !== 'chat';
  const independent = () => select.value === 'independent';
  if (row.remote) option('replies', 'Send requested replies to the selected chat provider. Prompts can include history, memories and attachments.');
  if (row.utility_remote) option('summaries', 'Send conversation excerpts for summaries and memory extraction.', remember);
  if (row.remote || row.utility_remote) option('autonomy', 'Allow calls to chat and utility providers while I’m away, including at night.', independent);
  option('memory', 'Allow memory search and indexing · ' + row.memory +
    (row.memory?.includes('Hugging Face') ? '. Missing weights will download on startup.' : ''), remember);
  if (row.embed_remote) option('embeddings', 'Send message and memory text to the embedding server.', remember);
  option('reply_tools', 'Allow tools during replies, including any configured external tools.');
  option('notify', 'Allow desktop notifications when enabled on the switchboard.', independent);
  option('tools', 'Allow independent tool use within existing tool permissions.', independent);
  if (!setup) {
    if (row.research !== 'off') option('research', 'Send searches and read web pages via ' + row.research + ' and the sites visited.');
    if (row.images !== 'off') option('images', 'Allow image generation via ' + row.images + ' and model calls for picture prompts and review.');
  }
  option('voice', 'Allow voice. First use or preload can download speech models (typically hundreds of MB). The microphone has a separate control.');
  function refresh() {
    description.textContent = modes[select.value][1];
    for (const { label, show } of checks) label.hidden = !show();
  }
  select.onchange = refresh;
  refresh();
  return { node, read: () => ({
    mode: select.value,
    allow: checks.filter(({ box, label }) => !label.hidden && box.checked).map(({ box }) => box.name),
  }) };
}

export function mountActivity(root, board = false) {
  if (!root) return;
  let source, timer, seq = 0, data, dirty = false;
  const status = el('p', { role: 'status', className: 'activity-status' });
  const report = message => { status.textContent = message; };
  const reload = button('Refresh', () => load(true));
  root.classList.add('activity-panel');
  root.append(status, reload);

  async function load(force = false) {
    const mine = ++seq;
    try {
      const next = await request(path);
      if (seq !== mine || !next?.characters) return;
      if (!force && dirty) {
        if (next.revision !== data.revision || next.boot_id !== data.boot_id ||
            next.characters.some(r => !data.characters.some(c => c.token === r.token))) {
          report('Another screen changed these settings. Refresh to review them before saving.');
        }
        return;
      }
      render(next);
    } catch (err) { report(err.message || 'Could not read activity settings.'); }
  }

  async function save(change) {
    const { boot_id, revision } = data;
    try {
      const next = await request(path, { method: 'POST', body: JSON.stringify({ boot_id, revision, ...change }) });
      seq++;
      render(next, change.id);
      report('Saved. New permissions apply immediately. Memory search may need a restart.');
    } catch (err) { report(err.message); }
  }

  async function quit() {
    if (!window.confirm('Quit YuriOS and stop every companion on this computer?')) return;
    try {
      await request('/api/house/quit', { method: 'POST', body: JSON.stringify({ boot_id: data.boot_id }) });
      report('Quit requested. You can close this tab.');
    } catch (err) { report(err.message); }
  }

  function render(next, openId) {
    data = next;
    dirty = false;
    report('');
    const quiet = data.quiet_until > 0;
    clearTimeout(timer);
    if (quiet) timer = setTimeout(() => load(), Math.max(1000, data.quiet_until * 1000 - Date.now() + 500));
    const controls = el('div', { className: 'activity-controls' },
      button(data.paused ? 'Resume background work' : 'Pause background work',
        () => save({ action: data.paused ? 'resume' : 'pause' })),
      button(quiet ? 'End quiet time' : 'Quiet until morning',
        () => save({ action: quiet ? 'unquiet' : 'quiet' })));
    if (board) {
      controls.append(el('a', { href: '/settings/', textContent: 'Privacy settings' }));
      if (data.local) controls.append(button('Quit YuriOS', quit));
    }
    const heading = el('h3', { textContent: 'Privacy and background activity' });
    const state = data.paused ? 'Paused for everyone until resumed. You can still chat, search and ask for pictures. '
      + 'New memories are saved and indexed when you resume.' :
      'Closing this tab leaves YuriOS running. Pause stops new background work for everyone. '
      + 'Replies, and searches and pictures you ask for, carry on.';
    const quietNote = quiet ? ' Quiet until ' + new Date(data.quiet_until * 1000).toLocaleString() +
      '. Approved work and charges can continue.' : ' Quiet silences interruptions until 8 am on this computer.';
    root.replaceChildren(heading, note(state + quietNote), controls,
      note('Requests already sent can finish and may still be billed.'), status);
    if (data.problem) report('Activity settings could not be read. Restore activity.json and restart YuriOS.');
    const review = data.characters.filter(r => r.review).map(r => r.name);
    if (review.length) root.append(note('Review provider permissions in House settings for ' + review.join(', ') + '.'));
    if (board) {
      if (data.characters.length === 1) {
        const [row] = data.characters;
        root.append(note(row.name + ' · ' + modes[row.mode][0]));
      }
      return;
    }
    root.append(note('Each companion has separate permissions. Changing a model, server or account can put calls on hold until you review the new connection.'),
      reload);
    for (const row of data.characters) {
      const fields = choices(row);
      fields.node.onchange = () => { dirty = true; };
      const details = el('details', { open: row.id === openId || row.review },
        el('summary', { textContent: row.name + ' · ' + modes[row.mode][0] + (row.review ? ' · review' : '') }),
        note((row.inherited ? 'House chat' : 'Chat override') + ' · ' + row.chat),
        note((row.inherits_utility ? 'House utility' : 'Utility override') + ' · ' + row.utility));
      if (row.remote || row.utility_remote || row.embed_remote || row.images === 'openrouter') {
        details.append(note('Online requests can cost money. Check your provider for actual prices and charges. These controls do not set a spending cap.'));
        if ([row.chat, row.utility].some(m => m.includes('OpenRouter')) || row.images === 'openrouter') {
          details.append(el('a', { href: 'https://openrouter.ai/activity', target: '_blank',
            rel: 'noreferrer', textContent: 'OpenRouter activity and costs ↗' }));
        }
      }
      const switches = [['mind', 'Mind'], ['summaries', 'Utility'], ['dream', 'Night jobs'], ['hands', 'Independent tools']];
      const off = switches.filter(([key]) => !row[key]).map(([, name]) => name);
      if (off.length) details.append(note('Still switched off for this companion · ' + off.join(', ')));
      if (row.remote && !row.reply) details.append(note('Online replies are on hold until you approve this provider.'));
      if (row.mode === 'independent' && !row.autonomy && !data.paused) {
        details.append(note('Independent activity is on hold. Check the Mind switch and provider permissions.'));
      }
      details.append(fields.node);
      if (row.memory_restart) details.append(note('Restart YuriOS to start memory search.'));
      if (row.budget) details.append(note('Estimated autonomous tokens today · ' +
        row.budget.spent_tokens.toLocaleString() + ' of ' + row.budget.daily_tokens.toLocaleString() +
        ' counted by the daily limit. Provider billing may differ.'));
      const usage = Object.entries(row.counts).map(([key, n]) => key + ' ' + n);
      details.append(note('Requests admitted since startup · ' + (usage.join(' · ') || 'none') + '. Includes local calls and retries.'),
        button('Save for ' + row.name, () => save({ id: row.id, token: row.token, ...fields.read() })));
      root.append(details);
    }
  }

  if (board) {
    window.addEventListener('activity-settings', () => load());
  } else if (typeof EventSource !== 'undefined') {
    source = new EventSource('/api/house/background/events');
    source.onopen = () => load();
    source.onmessage = event => {
      if (!root.isConnected) { source.close(); return; }
      let msg;
      try { msg = JSON.parse(event.data); } catch { return; }
      if (msg.type === 'activity_settings') load();
    };
  }
  window.addEventListener('pagehide', () => { source?.close(); clearTimeout(timer); }, { once: true });
  load();
  return () => { source?.close(); clearTimeout(timer); };
}
