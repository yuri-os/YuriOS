/* Conversation controls and choices attached to delivered chat lines (SPEC §43). */
import {element as el, errorMessage} from './dom.js';
import {request} from './http.js';

const runtime = window.YuriOSRuntime;
const path = url => runtime?.apiPath(url) || url;
function api(url, body, method = 'POST') {
  const headers = {};
  try { headers['X-Room-Session'] = localStorage.getItem(runtime.sessionKey()) || ''; }
  catch { /* timed settings still work */ }
  return request(path(url), {headers, cache:'no-store', ...(body && {method, body:JSON.stringify(body)})});
}
const button = (text, click) => {
  const node = el('button', {text, attrs:{type:'button'}});
  node.addEventListener('click', click);
  return node;
};
const fields = {reply_length:'Reply length', questions:'Questions', initiative:'Initiative',
  reassurance:'Reassurance', playfulness:'Playfulness', listening:'Listening',
  background:'Background work', interruptions:'Interruptions'};
const labels = {follow:'Follow my lead', lead:'Take the lead', listen:'Just listen',
  pause:'Pause new work', quiet:'Stay quiet', normal:'Normal'};
const label = word => labels[word] || word.charAt(0).toUpperCase() + word.slice(1);
const describe = values => Object.entries(values).map(([k,v]) => fields[k] + ' · ' + label(v)).join(', ');
const presets = {
  'Just listen': {listening:'listen', questions:'fewer', initiative:'follow'},
  'Keep me company': {initiative:'lead', listening:'normal'},
  'I’m concentrating': {interruptions:'quiet', initiative:'follow'},
  'Work quietly': {background:'normal', interruptions:'quiet'},
  'Quiet until morning': {interruptions:'quiet'},
};
function select(options, value) {
  const node = el('select');
  for (const [key, text] of Object.entries(options)) node.add(new Option(text, key));
  node.value = value;
  return node;
}
function localTime(morning = false) {
  const date = new Date();
  if (morning) {
    if (date.getHours() >= 8) date.setDate(date.getDate() + 1);
    date.setHours(8,0,0,0);
  } else date.setHours(date.getHours() + 1);
  return new Date(+date - date.getTimezoneOffset()*60000).toISOString().slice(0,16);
}

const styleUrl = '/api/memory/style';
const dialog = el('dialog', {className:'conversation-style', attrs:{'aria-labelledby':'conversation-title'}});
const chips = el('div', {className:'style-chips'});
const status = el('p', {attrs:{role:'status'}});
let snapshot, timer, version = 0, undo;
function undoButton(data) {
  if (!undo) return;
  const previous = undo;
  if (Object.keys(previous.after).some(k => data.always[k] !== previous.after[k])) {
    undo = null;
    return;
  }
  const restore = button('Undo lasting change', async () => {
    if (!confirm('Restore previous settings?\n\n' + describe(previous.before))) return;
    restore.disabled = true;
    try {
      await lastingSave({...previous.before});
      undo = null;
      await refresh();
    } catch (err) {
      restore.textContent = errorMessage(err);
      restore.disabled = false;
    }
  });
  chips.append(restore);
}
async function lastingSave(values) {
  let lengthSaved = false;
  try {
    if (values.reply_length) {
      await api('/api/brain',{reply_length:values.reply_length},'PATCH');
      lengthSaved = true;
      delete values.reply_length;
    }
    if (Object.keys(values).length) await api(styleUrl, {scope:'always',values,confirm:true});
  } catch (err) {
    throw new Error((lengthSaved ? 'Length saved. ' : '') + errorMessage(err));
  }
}
async function refresh() {
  const token = ++version;
  const data = await api(styleUrl);
  if (token !== version) return snapshot || data;
  snapshot = data;
  chips.replaceChildren();
  undoButton(data);
  clearTimeout(timer);
  const times = [];
  for (const item of data.items) {
    const when = item.expires ? 'Until ' + new Date(item.expires*1000).toLocaleString()
      : item.scope === 'session' ? 'This session' : 'Next reply';
    const end = button(describe(item.values) + ' · ' + when + ' ×', async () => {
      end.disabled = true;
      try {
        await api(styleUrl, {dismiss:item.id});
        await refresh();
      } catch (err) { end.disabled = false; end.textContent = errorMessage(err); }
    });
    end.setAttribute('aria-label', 'End ' + end.textContent.slice(0,-2));
    chips.append(end);
    if (item.expires) times.push(item.expires*1000);
  }
  if (times.length) timer = setTimeout(sync, Math.min(2147483647, Math.max(1000, Math.min(...times)-Date.now()+250)));
  return data;
}
function sync() { refresh().catch(() => {}); }

function editor(data) {
  const scope = select({reply:'Next reply',session:'This session',until:'Until…',always:'Always'}, 'session');
  const until = el('input', {attrs:{type:'datetime-local','aria-label':'End time'}});
  until.value = localTime();
  const controls = {};
  const grid = el('div',{className:'style-grid'});
  const summary = el('p', {className:'style-summary',attrs:{'aria-live':'polite'}});
  const save = button('Apply', apply);
  const dirty = new Set();
  const values = () => Object.fromEntries([...dirty].filter(k => !controls[k].disabled)
    .map(k => [k,controls[k].value]));
  function preview() {
    until.hidden = scope.value !== 'until';
    for (const k of ['background','interruptions']) {
      controls[k].disabled = !['always','until'].includes(scope.value);
    }
    const changes = values();
    save.disabled = !Object.keys(changes).length;
    summary.textContent = save.disabled ? 'Choose a setting or a preset.' : describe(changes);
    save.textContent = scope.value === 'always' ? 'Review & save' : 'Apply';
  }
  const quick = el('div',{className:'style-actions'});
  for (const [name, patch] of Object.entries(presets)) {
    quick.append(button(name, () => {
      if (patch.interruptions) {
        scope.value = 'until';
        until.value = localTime(name === 'Quiet until morning');
      }
      dirty.clear();
      for (const [k,node] of Object.entries(controls)) {
        node.value = (scope.value === 'always' ? data.always : data.effective)[k];
      }
      for (const [k,v] of Object.entries(patch)) {
        controls[k].value = v;
        dirty.add(k);
      }
      preview();
    }));
  }
  for (const [k,title] of Object.entries(fields)) {
    const control = select(Object.fromEntries(data.options[k].map(v => [v,label(v)])), data.effective[k]);
    controls[k] = control;
    control.onchange = () => { dirty.add(k); preview(); };
    grid.append(el('label',{},title,control,
      el('small',{text:'Usual · ' + label(data.always[k])})));
  }
  scope.onchange = () => {
    for (const [k,node] of Object.entries(controls)) {
      if (!dirty.has(k)) node.value = (scope.value === 'always' ? data.always : data.effective)[k];
    }
    preview();
  };
  const reset = button('Use defaults', () => {
    for (const [k, node] of Object.entries(controls)) {
      if (node.disabled) continue;
      node.value = k === 'reply_length' ? 'natural' : data.options[k][0];
      dirty.add(k);
    }
    preview();
  });
  async function apply() {
    const changes = values();
    const lasting = scope.value === 'always';
    if (lasting && !window.confirm('Save for future conversations?\n\n' + describe(changes))) return;
    const expires = scope.value === 'until' ? new Date(until.value).getTime()/1000 : 0;
    if (scope.value === 'until' && !(expires > Date.now()/1000)) {
      status.textContent = 'Choose a future end time.';
      return;
    }
    save.disabled = true;
    try {
      if (lasting) {
        await lastingSave({...changes});
        undo = {before:Object.fromEntries(Object.keys(changes).map(k => [k,data.always[k]])), after:changes};
      } else {
        await api(styleUrl, {scope:scope.value, values:changes, expires});
      }
      dialog.close();
      sync();
    } catch (err) {
      status.textContent = errorMessage(err);
      save.disabled = false;
    }
  }
  status.textContent = '';
  dialog.replaceChildren(el('header',{},el('h2',{text:'Conversation',attrs:{id:'conversation-title'}}),
    button('Close', () => dialog.close())), quick,
    el('div',{className:'style-actions'},el('label',{},'Apply for ',scope),until),
    grid, el('p',{text:'Background work and interruptions affect every room for this character. Choose Until or Always to change them. Timers, requested reports and promises still arrive.'}),
    el('div',{className:'style-review'},summary,status,el('footer',{},reset,save)));
  preview();
}
async function openStyle() {
  dialog.replaceChildren(el('p',{text:'Loading preferences…'}),button('Close',()=>dialog.close()));
  dialog.showModal();
  try { const data = await refresh(); if (dialog.open) editor(data); }
  catch (err) { dialog.firstChild.textContent = errorMessage(err); }
}

const composer = document.querySelector('.composer');
if (composer) {
  document.body.append(dialog);
  const open = button('Conversation',openStyle);
  open.className = 'style-open';
  const strip = el('div',{className:'style-strip'},open,chips);
  const input = composer.querySelector('.composer-input');
  if (input) input.before(strip); else composer.prepend(strip);
  sync();
}

// The transcript carries only a question ID. A restored message can only
// offer controls if the goal still owns that exact unanswered question.
let pending = new Map(), settled = {}, query = 0, scheduled = false;
function scheduleQuestions() {
  if (scheduled) return;
  scheduled = true;
  queueMicrotask(() => { scheduled = false; loadQuestions(); });
}
async function loadQuestions() {
  const token = ++query;
  try {
    const result = await api('/api/mind/questions');
    if (token !== query) return;
    settled = result.settled || {};
    pending = new Map(result.items.map(q => [q.id,q]));
    document.querySelectorAll('goal-choice').forEach(node => node.paint());
  } catch { /* the mind can be switched off independently */ }
}
class GoalChoice extends HTMLElement {
  connectedCallback() {
    this.paint();
    if (!pending.has(this.dataset.key) && !settled[this.dataset.key]) scheduleQuestions();
  }
  paint() {
    const q = pending.get(this.dataset.key);
    this.replaceChildren();
    if (!q) {
      this.textContent = settled[this.dataset.key] || '';
      return;
    }
    const answer = async (value,cancel=false) => {
      if (!value?.trim()) return;
      if (cancel && !confirm('Cancel this plan?\n' + q.task)) return;
      this.querySelectorAll('button').forEach(b => b.disabled = true);
      try {
        await api('/api/mind/questions/' + encodeURIComponent(q.id), {goal:q.goal,value,cancel});
        pending.delete(q.id);
        this.textContent = cancel ? 'Plan cancelled' : 'Choice saved · ' + value;
        loadQuestions();
      } catch (err) {
        this.querySelectorAll('button').forEach(b => b.disabled = false);
        this.append(el('span',{attrs:{role:'alert'},text:errorMessage(err)}));
      }
    };
    for (const choice of q.choices) this.append(button(choice,()=>answer(choice)));
    const other = button('Other…', () => {
      const field = el('input',{attrs:{type:'text',maxlength:'400','aria-label':q.text,
        placeholder:'Your answer'}});
      const submit = button('Send choice',()=>answer(field.value));
      submit.disabled = true;
      field.oninput = () => { submit.disabled = !field.value.trim(); };
      field.onkeydown = ev => {
        ev.stopPropagation();
        if (ev.key === 'Enter' && !ev.isComposing) submit.click();
        if (ev.key === 'Escape') this.paint();
      };
      this.replaceChildren(field,submit,button('Back',()=>this.paint()));
      field.focus();
    });
    this.append(button('You choose',()=>answer('You choose')),other,
      button('Cancel plan',()=>answer('Cancel',true)));
  }
}
if (!customElements.get('goal-choice')) customElements.define('goal-choice',GoalChoice);
window.addEventListener('room-session',sync);
window.addEventListener('world-ev', ({detail}) => {
  if (['style','reply_length','memory','hello'].includes(detail?.type)) sync();
  if (detail?.type === 'goal_question') scheduleQuestions();
});
