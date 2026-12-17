/* Owner review (SPEC §42). The room stays mounted beneath a native modal.
 * Evidence is requested on demand. A decision is always previewed against
 * the revision on screen, including across a lost response and retry. */
import { element as el, $, errorMessage } from '../shared/dom.js';
import { request } from '../shared/http.js';

const dialog = el('dialog', {className:'room-dialog memory', attrs:{'aria-labelledby':'memory-title'}});
const main = el('div', {className:'me-body'});
const status = el('p', {className:'me-status', attrs:{role:'status'}});
const chips = el('div', {className:'me-chips'});
const text = (tag, value, className) => el(tag, {text:value, className});
const row = (...children) => el('div', {className:'me-row'}, ...children);
const button = (label, click, className = '') => {
  const b = el('button', {className, text:label, attrs:{type:'button'}});
  b.addEventListener('click', click);
  return b;
};
const groups = {active:'In use', temporary:'Temporary', fiction:'Fiction', history:'History'};
const actions = {correct:'Correct', forget:'Forget', fiction:'Keep as fiction',
  temporary:'Make temporary', lasting:'Make lasting', dismiss:'End now', add:'New request'};
const instructions = {
  correct:'The replacement goes in your profile. The old entry and linked messages leave personal recall.',
  forget:'Stop using this memory in future replies? A record of this decision stays in history.',
  fiction:'Keep this as scene material. Exclude it from your personal profile and future recall.',
  temporary:'Retire this memory. It will stop applying at the end of the selected period.',
  lasting:'Keep this in your profile after this request ends. Character edits still require separate review.',
  dismiss:'Stop applying this request now.',
  add:'This request ends automatically. A lasting preference it overrides will then apply again.',
};
const date = value => value ? new Date(typeof value === 'number' ? value * 1000 :
  /^\d{4}-\d{2}-\d{2}$/.test(value) ? value + 'T00:00:00' : value)
  .toLocaleString([], {dateStyle:'medium', ...(typeof value === 'number' ? {timeStyle:'short'} : {})}) : '';
const scope = item => item.scope === 'reply' ? 'Next reply' : item.scope === 'session'
  ? 'This session' : item.expires ? 'Until ' + date(item.expires) : '';
const retryKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
  n => n.toString(16).padStart(2,'0')).join('');
let snapshot, message = '', group = 'active', search = '', filter = '';
let version = 0, expiryTimer, scroll = 0, lastItem = '';
let chipVersion = 0;
const runtime = window.YuriOSRuntime;
async function api(path, body) {
  const headers = {};
  try { headers['X-Room-Session'] = window.localStorage?.getItem(runtime.sessionKey()) || ''; }
  catch { /* timed requests work without storage */ }
  return request(runtime.apiPath('/api/memory' + path), {
    headers, cache:'no-store', ...(body ? {method:'POST', body:JSON.stringify(body)} : {}),
  });
}
const close = button('Close', () => dialog.close());
dialog.append(el('header', {}, el('h2', {attrs:{id:'memory-title'}, text:'Memory'}), close), main, status);
document.body.append(dialog);
$('.composer')?.prepend(chips);
dialog.addEventListener('close', () => {
  version++;
  main.replaceChildren();
  snapshot = null;
  refreshChips();
});

function show(...nodes) {
  main.replaceChildren(...nodes.filter(Boolean));
  main.scrollTop = 0;
  status.textContent = '';
}
function failure(error, refresh = () => load()) {
  status.textContent = errorMessage(error);
  if (error.status === 409) status.append(' ', button('Refresh', refresh));
}
async function load(notice = '') {
  const token = ++version;
  show(text('p','Opening memory…'));
  try {
    const data = await api(message ? '?message=' + encodeURIComponent(message) : '');
    if (token !== version) return;
    snapshot = data;
    list();
    status.textContent = notice;
  } catch (err) {
    if (token !== version) return;
    show(button('Try again', () => load()));
    failure(err);
  }
}

function openMemory(mid = '', view = 'active') {
  message = mid;
  group = view;
  search = filter = lastItem = '';
  scroll = 0;
  if (!dialog.open) dialog.showModal();
  return load();
}
document.addEventListener('click', e => {
  const target = e.target.closest('[data-memory]');
  if (target) openMemory(target.dataset.memory);
});
if (location.hash === '#memory') openMemory();

function summary(item) {
  const usage = {profile:'In your profile', fact:'Recalled when relevant',
    history:item.group === 'fiction' ? 'Fiction only' : 'Private record'}[item.origin];
  return [item.author, date(item.date), usage || scope(item)].filter(Boolean).join(' · ');
}

function list() {
  const nav = row(...Object.entries(groups).map(([id,label]) => {
    const b = button(label, () => {
      group = id;
      search = filter = lastItem = '';
      scroll = 0;
      list();
      $('button[aria-pressed=true]', main).focus();
    });
    b.setAttribute('aria-pressed', String(id === group));
    return b;
  }));
  const results = el('div', {className:'me-results'});
  const tools = [];
  const records = snapshot.items.filter(r => r.group === group);
  const redraw = () => {
    const shown = records.filter(r => (!filter || r.kind === filter) &&
      r.text.toLowerCase().includes(search.trim().toLowerCase()));
    const included = new Set(snapshot.included);
    shown.sort((a,b) => Number(included.has(b.id)) - Number(included.has(a.id)));
    results.replaceChildren(...shown.map(item => {
      const label = item.text || actions[item.kind] || item.kind;
      const b = button('', () => {
        scroll = main.scrollTop;
        lastItem = item.id;
        details(item);
      }, 'me-entry');
      b.dataset.uid = item.id;
      b.append(text('span', group === 'active' ? item.kind : groups[group], 'me-kind'),
        text('strong', label), text('small', summary(item)));
      if (included.has(item.id)) b.append(text('small','Wording found in the saved prompt','me-kind'));
      return b;
    }));
    if (!shown.length) results.append(text('p',search || filter ? 'No matches.' :
      {active:'No saved profile or journal facts yet.', temporary:'No active requests.',
        fiction:'No statements marked as fiction.',history:'No previous decisions.'}[group]));
  };
  if (group !== 'history') {
    const input = el('input',{attrs:{type:'search',placeholder:'Find a memory', 'aria-label':'Find a memory'}});
    input.value = search;
    input.oninput = () => { search = input.value; redraw(); };
    const kind = el('select', {attrs:{'aria-label':'Memory type'}}, new Option('All types', ''),
      ...[...new Set(records.map(r => r.kind))].map(k => new Option(k,k)));
    kind.value = filter;
    kind.onchange = () => { filter = kind.value; redraw(); };
    tools.push(row(input, group === 'active' ? kind : null));
  }
  if (group === 'active' || group === 'temporary') {
    tools.push(row(button('New temporary request', () => edit({},'add'), 'me-main')));
  }
  if (group === 'active' && message) {
    if (snapshot.statement) {
      tools.push(text('blockquote',snapshot.statement),
        button('Keep this message as fiction', () => edit({text:snapshot.statement, message},'fiction')));
    } else {
      tools.push(text('small', snapshot.included?.length
        ? 'Matching wording was supplied to the model. This cannot establish why it chose that reply.'
        : 'No verified link to this reply. Showing current memories.'));
    }
  }
  if (group === 'active' && snapshot.relationship_in_review) {
    tools.push(button('Review relationship in Inner Life', reviewPhase));
  }
  if (group === 'history') tools.push(text('small',
    'Forgetting stops working recall. Chat, journals, Vault history, provider records and backups may still contain earlier wording.'));
  const privacy = el('details', {}, text('summary','Data & privacy'), text('p',
    'Memory belongs to this character. When a hosted model is selected, it can receive profile facts, relevant memories, recent conversation and temporary requests. Forgetting cannot retract earlier requests or erase backups.'),
    el('a', {text:'Character management and backup',attrs:{href:'/',target:'_blank',rel:'noopener'}}));
  show(nav,...tools,results,privacy);
  redraw();
  main.scrollTop = scroll;
  if (lastItem) Array.from(results.children).find(b => b.dataset.uid === lastItem)?.focus({preventScroll:true});
}

function reviewPhase() {
  dialog.close();
  $('#tab-mind')?.click();
  $('[data-il-view="now"]')?.click();
}

function details(item) {
  const evidence = el('div', {className:'me-evidence'});
  const buttons = [];
  if (item.kind === 'Relationship') buttons.push(button('Review relationship',reviewPhase));
  else if (item.group === 'active') {
    for (const id of ['correct','forget','fiction','temporary']) {
      buttons.push(button(actions[id], () => edit(item,id), id === 'correct' ? 'me-main' : ''));
    }
  } else if (item.group === 'temporary') {
    buttons.push(button('Make lasting', () => edit(item,'lasting')), button('End now', () => edit(item,'dismiss')));
  }
  const source = button(item.group === 'history' ? 'Reveal private record' : 'Open source', async () => {
    try {
      const data = await api('?id=' + encodeURIComponent(item.id));
      if (!evidence.isConnected) return;
      if (snapshot.revision !== data.revision) throw {status:409,message:'This memory changed.'};
      const e = data.evidence;
      evidence.replaceChildren();
      if (e.old) evidence.append(text('blockquote',e.old));
      if (e.replacement) evidence.append(text('p','Changed to “' + e.replacement + '”'));
      if (e.previous) evidence.append(text('p','Previous wording · ' + e.previous));
      if (e.messages?.length) {
        evidence.append(text('small', 'Original exchange · ' + date(e.original_date || e.date)));
        e.messages.forEach((m,i) => evidence.append(text('blockquote',(i ? 'Reply' : e.speaker || 'You') + ' · ' + m)));
      } else if (e.from_fact || (item.origin === 'fact' && item.date)) {
        evidence.append(text('p','Based on the journal for ' + (e.original_date || item.date) + '. No exact statement was recorded.'));
      } else if (!e.old) evidence.append(text('p','Original source unavailable.'));
      source.hidden = true;
    } catch (err) { failure(err); }
  });
  const back = button('← Memory',list);
  show(row(back), text('span',item.kind,'me-kind'), text('h3',item.text || actions[item.kind]),
    text('small',summary(item)), item.group === 'temporary' ? null : row(source), evidence, row(...buttons));
  back.focus();
}

function edit(item, action, draft) {
  const form = el('form', {className:'me-form'});
  const back = () => item.id ? details(item) : list();
  const input = el('input', {attrs:{required:'',maxlength:'600',placeholder:'Just listen tonight'}});
  input.value = draft?.text ?? item.text ?? '';
  if (['correct','add'].includes(action)) form.append(el('label',
    {text:action === 'add' ? 'Request' : 'Use this wording'},input));
  const scopeSelect = el('select', {},new Option('Until a time','until'),
    new Option('Next reply','reply'),new Option('This chat session','session'));
  const until = el('input',{attrs:{type:'datetime-local',required:''}});
  const end = new Date(draft?.expires ? draft.expires*1000 : Date.now()+3600000);
  until.value = new Date(end.getTime()-end.getTimezoneOffset()*60000).toISOString().slice(0,16);
  const time = el('label',{text:'Ends at (local time)'},until);
  scopeSelect.onchange = () => {time.hidden = until.disabled = scopeSelect.value !== 'until';};
  if (draft) {
    scopeSelect.value = draft.scope;
    scopeSelect.onchange();
  }
  if (['add','temporary'].includes(action)) form.append(el('label',{text:'Duration'},scopeSelect),time);
  const submit = el('button',{text:'Review change',className:'me-main',attrs:{type:'submit'}});
  const preview = el('div',{className:'me-preview'});
  form.append(row(submit,button('Cancel',back)));
  show(text('h3',actions[action]),item.text ? text('blockquote', item.text) : null,
    text('p',instructions[action]),form,preview);
  (input.isConnected ? input : submit).focus();
  form.onsubmit = async event => {
    event.preventDefault();
    const body = {id:item.id || '', message:item.message || '', revision:snapshot.revision,
      retry:retryKey(), action, text:input.isConnected ? input.value : '',
      scope:scopeSelect.value, expires:new Date(until.value).getTime()/1000};
    const conflict = async () => {
      try {
        const latest = await api(message ? '?message=' + encodeURIComponent(message) : '');
        if (!form.isConnected) return;
        const current = item.id ? latest.items.find(r => r.id === item.id) : item;
        if (!current || current.group !== item.group || (item.message && latest.statement !== item.text)) {
          status.textContent = 'This item is no longer available. Copy your draft before returning to Memory.';
          return;
        }
        snapshot = latest;
        edit(current, action, body);
        status.textContent = 'Showing the latest version. Review your draft before confirming.';
      } catch (error) { failure(error, conflict); }
    };
    submit.disabled = true;
    try {
      const impact = await api('/preview',body);
      if (!form.isConnected) return;
      form.hidden = true;
      const apply = button('Confirm · ' + actions[action], async () => {
        apply.disabled = true;
        try {
          const saved = await api('/apply',body);
          if (!preview.isConnected) return;
          message = search = filter = lastItem = '';
          group = action === 'fiction' ? 'fiction' : ['add','temporary'].includes(action) ? 'temporary' : 'active';
          scroll = 0;
          await load(saved.index_pending ? 'Saved in your profile. Search indexing is pending.' :
            'Saved. An in-progress reply may still use its earlier context.');
          refreshChips();
        } catch (err) { apply.disabled = false; failure(err, conflict); }
      }, 'me-main');
      preview.replaceChildren();
      if (impact.replacement) preview.append(text('blockquote',impact.replacement));
      if (['temporary','add'].includes(action)) preview.append(text('p',scope(body)));
      if (impact.affected.length) preview.append(text('small','Retire from active memory'),
        ...impact.affected.map(v => text('p',v)));
      if (impact.messages) preview.append(text('p',
        'Also excludes matching source messages from recall, including other details in those messages.'));
      if (impact.short_message) preview.append(text('p',
        'This short message is matched together with its reply. If the reply is still being written, the two will be linked when it finishes.'));
      if (['forget','fiction','correct','temporary'].includes(action)) preview.append(text('p',
        'Chat, journals, change history and existing backups may still contain it. Other wording may need separate review.'));
      preview.append(row(apply,button('Go back', () => {
        preview.replaceChildren(); form.hidden = false; submit.focus();
      })));
      apply.focus();
    } catch (err) { failure(err, conflict); }
    finally { submit.disabled = false; }
  };
}

async function refreshChips() {
  const token = ++chipVersion;
  try {
    const {items} = await api('/requests');
    if (token !== chipVersion) return;
    clearTimeout(expiryTimer);
    chips.replaceChildren(...items.map(item => {
      const endNow = button('End now', async () => {
        await openMemory('', 'temporary');
        const current = snapshot?.items.find(r => r.id === item.id);
        if (dialog.open && current && group === 'temporary') edit(current,'dismiss');
      });
      endNow.setAttribute('aria-label','End request · ' + item.text);
      return row(button(item.text + ' · ' + scope(item), () => openMemory('', 'temporary')),endNow);
    }));
    const end = Math.min(...items.map(r => r.expires || Infinity));
    if (Number.isFinite(end)) expiryTimer = setTimeout(() => {
      refreshChips();
      if (dialog.open && $('.me-results',main)) load();
    }, Math.min(2147483647, Math.max(1000, end * 1000 - Date.now() + 100)));
  } catch { /* The dialog itself reports a missing memory service. */ }
}
window.addEventListener('world-ev', ({detail}) => {
  if (detail?.type !== 'memory') return;
  refreshChips();
  if (!dialog.open) return;
  if ($('.me-results', main)) load();
  else status.textContent = 'Memory changed. Saving checks for conflicts.';
});
window.addEventListener('room-session', refreshChips);
refreshChips();

// Keep a way back to an unfinished message without occupying the reader.
const backToChat = button('← Back to chat', () => $('#tab-chat')?.click(), 'room-back');
$('.composer')?.prepend(backToChat);
let unread = 0;
function chatLabel() {
  backToChat.textContent = '← Back to chat' + ($('#text')?.value ? ' · Draft' : '') +
    ($('#mic')?.classList.contains('on') ? ' · Mic on' : '') +
    (unread ? ' · ' + unread + ' new' : '');
}
window.addEventListener('room-view', ({detail}) => {
  if (detail === 'chat') unread = 0;
  chatLabel();
});
window.addEventListener('world-ev', ({detail}) => {
  const panel = document.documentElement.dataset.panel;
  if (panel && panel !== 'chat' && detail?.type === 'message' && detail.role === 'assistant') {
    unread++;
    chatLabel();
  }
});
$('#text')?.addEventListener('input', chatLabel);
if ($('#mic')) new MutationObserver(chatLabel).observe($('#mic'), {attributes:true});
