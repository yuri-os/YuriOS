/* The same owner-only activity window in all three rooms (SPEC §43.4–43.5). */
import {element as el, errorMessage} from './dom.js';
import {request} from './http.js';

const names = {conversation:'Conversation', planning:'Planning', research:'Research',
  story:'Story', learning:'Learning', project:'Project', entertainment:'Entertainment',
  personal:'Personal', other:'Open-ended'};
const modes = {together:'Together only', think:'Think about it', work:'Work on it'};
// The statuses each action may start from — the same table the server keeps
// (SPEC §43.4): archived and abandoned activities stay readable, not workable.
const LIFECYCLE = {pause:['active'], resume:['paused','finished'], finish:['active','paused'],
  abandon:['active','paused','finished'], archive:['active','paused','finished','abandoned'],
  edit:['active','paused','finished']};
const hints = {
  conversation:'Explore an idea, revisit a question or just talk.',
  planning:'Set dates, a budget or constraints. Keep settled decisions in Notes.',
  story:'Write a scene or change direction. Add the parts you like to the manuscript.',
  research:'Ask about a topic. With the mind on, your reference library can supply evidence.',
  learning:'Share your level or ask for a short exercise.',
  project:'Describe what you’re making or ask for help with one part.',
  entertainment:'Say how far you’ve watched or read to avoid spoilers.',
  personal:'Share what’s on your mind. You set the pace.',
};
const label = (tag,text) => el(tag,{text});
const actions = (...nodes) => el('div',{className:'tg-actions'},...nodes);
function button(text, run, cls = '') {
  const node = el('button',{text,className:cls,attrs:{type:'button'}});
  node.onclick = run;
  return node;
}
function options(values, initial) {
  const select = el('select');
  for (const [key,title] of Object.entries(values)) select.add(new Option(title,key));
  select.value = initial;
  return select;
}
function uid() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,'0')).join('');
}
const runtime = window.YuriOSRuntime;
function api(suffix = '', body) {
  const headers = {};
  try { headers['X-Room-Session'] = localStorage.getItem(runtime.sessionKey()) || ''; } catch { /* optional */ }
  const url = '/api/mind/together' + suffix;
  return request(runtime?.apiPath(url) || url,{headers,cache:'no-store',
    ...(body ? {method:'POST',body:JSON.stringify(body)} : {})});
}

// Keep ordinary messages on their usual path. Explicit invitations open a
// review first, so a guess never stores a conversation or starts work.
export function invitation(text) {
  const line = text.trim().replace(/[.!?]+$/,'').replace(/’/g,"'");
  if (/^(?:save|turn|keep) this (?:chat|conversation|discussion)(?: as| going as| into) (?:an? )?(?:shared )?activity$/i.test(line))
    return {recent:6};
  const resume = line.match(/^(?:let's |can we |please )?(?:(?:get back to|go back to|pick up|continue) our |(?:resume|switch to) (?:our |the )?)(.{2,120})$/i);
  if (resume) return {resume:resume[1]};
  const explore = line.match(/^let's explore this together — (.+)$/i);
  if (explore) return {kind:'conversation',title:explore[1].slice(0,120)};
  const start = line.match(/^(?:let's |can we |please )?(?:start |begin )?(plan(?:ning)?|research(?:ing)?|learn(?:ing)?|discuss(?:ing)?|talk(?:ing)? about|writ(?:e|ing) (?:a )?story (?:about|called)|work(?:ing)? on) (.+?) together$/i);
  if (start) {
    const verb = start[1].toLowerCase().split(' ')[0];
    const kind = Object.entries({plan:'planning',research:'research',learn:'learning',writ:'story',work:'project'})
      .find(([prefix]) => verb.startsWith(prefix))?.[1] || 'conversation';
    return {kind,title:start[2].slice(0,120)};
  }
  return null;
}
export function matching(items, query) {
  const words = s => s.toLowerCase().match(/[\p{L}\p{N}]+/gu)?.filter(w=>!['a','an','to','the','our'].includes(w)) || [];
  const wanted = words(query);
  return items.filter(item => wanted.length && wanted.every(w=>words(item.title).includes(w)));
}

const modal = el('dialog',{className:'together',attrs:{'aria-labelledby':'tg-heading'}});
const status = el('div',{attrs:{role:'status'}});
const body = el('section',{className:'tg-body'});
const heading = el('h2',{attrs:{id:'tg-heading'}});
let dirty = false;
const canLeave = () => !dirty || confirm('Discard your unsaved changes?');
const back = button('← All',()=>{ if (canLeave()) browse(); });
const close = button('Close',()=>{ if (canLeave()) modal.close(); });
modal.addEventListener('cancel',ev=>{ if (!canLeave()) ev.preventDefault(); });
window.addEventListener('beforeunload',ev=>{
  if (modal.open && dirty) { ev.preventDefault(); ev.returnValue = ''; }
});
const normal = button('Send as written',()=>{
  if (!canLeave()) return;
  const original = offer;
  offer = null;
  modal.close();
  original?.send();
});
modal.append(el('header',{},back,heading,normal,close),status,body);
const drafts = new Map();
let catalogue, current, offer, busy = false, retry, view = 0;
function show(title, ...nodes) {
  dirty = false;
  heading.textContent = title;
  status.replaceChildren();
  normal.hidden = !offer;
  back.hidden = title === 'Together' && !current;
  body.replaceChildren(...nodes);
  body.scrollTop = 0;
  if (!modal.open) modal.showModal();
}
function accepted() {
  offer?.clear();
  body.querySelector('.tg-accept')?.remove();
  offer = null;
  normal.hidden = true;
}
function alertError(err) {
  status.replaceChildren(errorMessage(err));
  if (err.status === 409 && current) status.append(button('Reload',()=>{ if (canLeave()) openItem(current.id); }));
}
async function save(payload, id = current?.id) {
  if (busy) return;
  busy = true;
  const key = JSON.stringify([id,payload]);
  if (retry?.key !== key) retry = {key,token:uid()};
  const token = ++view;
  body.inert = true;
  back.disabled = normal.disabled = true;
  status.textContent = ['say','suggest'].includes(payload.action) ? 'Writing a contribution…' : 'Saving…';
  try {
    const item = await api(id ? '/' + id : '',{...payload,request_id:retry.token});
    retry = null;
    if (payload.action === 'say' || (payload.action === 'append' && drafts.get(id) === payload.text)) drafts.delete(id);
    if (token === view && modal.open) {
      accepted();
      render(item);
    }
  } catch (err) {
    if (token === view) alertError(err);
  } finally {
    busy = false;
    body.inert = false;
    back.disabled = normal.disabled = false;
  }
}
function change(action, values = {}) {
  return save({revision:current.revision,action,...values});
}
async function openItem(id) {
  const token = ++view;
  show('Together',label('p','Opening…'));
  try {
    const item = await api('/'+id);
    if (view === token && modal.open) render(item);
  } catch (err) { if (token === view) alertError(err); }
}

async function browse(intent = {}) {
  if (busy) {
    if (!modal.open) modal.showModal();
    return;
  }
  const token = ++view;
  current = null;
  show('Together',label('p','Opening activities…'));
  try {
    const result = await api();
    if (token !== view || !modal.open) return;
    catalogue = result;
    if (intent.kind || intent.recent) return edit(intent);
    const hits = intent.resume ? matching(result.items,intent.resume) : [];
    if (hits.length === 1) return openItem(hits[0].id);
    const list = el('div',{className:'tg-list'});
    const history = el('details',{},label('summary','Finished and archived'));
    const newOne = button('Start an activity',()=>edit({title:intent.resume || ''}),'primary');
    show('Together',actions(newOne,button('Save recent chat',()=>edit({recent:6}))),
      label('p',intent.resume ? 'Choose the activity you meant or start a new one.'
        : 'Give a conversation, a plan or a story a place to continue.'),list);
    const cards = hits.length ? hits : result.items;
    for (const item of cards) {
      const card = button('',()=>openItem(item.id),'tg-card');
      const date = new Date(item.updated*1000).toLocaleDateString(undefined,{month:'short',day:'numeric'});
      card.append(label('small',names[item.kind]+' · '+item.status+' · '+date),label('strong',item.title));
      const preview = item.draft || item.next || item.recap;
      if (preview) card.append(label('span',preview));
      (['active','paused'].includes(item.status) ? list : history).append(card);
    }
    if (history.childElementCount > 1) list.append(history);
    if (!cards.length) list.append(label('p','Try “Let’s plan a trip to Japan together” in chat.'));
  } catch (err) { if (token === view) alertError(err); }
}

function edit(item) {
  const editing = !!item.id;
  const inputs = {};
  const form = el('form');
  form.oninput = ()=>{ dirty = true; };
  function field(key, title, max, placeholder='', rows=0) {
    const input = el(rows ? 'textarea':'input',{attrs:{maxlength:max,placeholder}});
    if (rows) input.rows = rows;
    input.value = item[key] || '';
    inputs[key] = input;
    return el('label',{},title,input);
  }
  const kind = options(names,item.kind || 'conversation');
  kind.disabled = editing;
  const recent = options({0:'No chat history',2:'Last 2 lines',6:'Last 6 lines',12:'Last 12 lines'},String(item.recent || 0));
  const mode = options(modes,item.mode || 'together');
  const task = field('task','Agreed task',600,'Draft a weekend itinerary',2);
  const hint = label('small','');
  mode.onchange = () => {
    task.hidden = mode.value !== 'work';
    inputs.task.required = !task.hidden;
    hint.textContent = {
      together:'Only contribute when I ask.',
      think:'Leave one idea during free time after each exchange.',
      work:'Draft this task once during free time using shared files and available library sources. No web or external actions.',
    }[mode.value] + (mode.value !== 'together' && catalogue?.background === false ? ' Background work is currently unavailable.' : '');
  };
  mode.onchange();
  const extras = el('details',{},label('summary','Decisions, questions and next step'),
    field('decisions','Decisions / established facts',1500,'',3),
    field('questions','Open questions',1000,'',2),field('next','Next step',500));
  const about = {story:'Characters and established facts',planning:'Decisions and reservations',
    learning:'Progress and skills to review',research:'Findings and citations',entertainment:'Progress and spoiler limit'};
  kind.onchange = () => {
    inputs.decisions.parentElement.firstChild.data = about[kind.value] || 'Decisions / established facts';
  };
  kind.onchange();
  extras.open = editing;
  const selected = new Set(item.files || []);
  const files = el('details',{},label('summary','Shared workspace files · up to four'));
  const choices = el('div');
  files.append(choices);
  function fileOptions(paths) {
    choices.replaceChildren();
    for (const path of new Set([...selected,...paths])) {
      const box = el('input',{attrs:{type:'checkbox'}});
      box.checked = selected.has(path);
      box.onchange = () => {
        if (box.checked && selected.size === 4) box.checked = false;
        if (box.checked) selected.add(path); else selected.delete(path);
      };
      choices.append(el('label',{},box,path));
    }
    if (!choices.childElementCount) choices.append(label('p','No workspace files available.'));
  }
  fileOptions([]);
  files.ontoggle = async () => {
    if (!files.open) return;
    try {
      const path = '/api/mind/workspace';
      const result = await request(runtime?.apiPath(path) || path);
      fileOptions(result.files.filter(f=>!f.dir).map(f=>f.path));
    } catch { fileOptions([]); }
  };
  form.append(field('title','Title',120,'The Japan trip'),el('label',{},'Activity',kind),
    field('notes','Shared notes',2500,'Add context, a premise or constraints (optional)',3));
  inputs.title.required = true;
  if (!editing) form.append(el('label',{},'Copy recent chat into this activity',recent));
  form.append(extras,files,el('label',{},'In my absence',mode,hint),task,
    el('button',{className:'primary',text:editing ? 'Save changes':'Start',attrs:{type:'submit'}}));
  form.onsubmit = ev => {
    ev.preventDefault();
    const details = {kind:kind.value,mode:mode.value,files:[...selected]};
    for (const [key,node] of Object.entries(inputs)) details[key] = node.value.trim();
    if (editing) change('edit',{details});
    else save({details,recent:Number(recent.value)},'');
  };
  show(editing ? 'Notes & settings' : 'New activity',form);
  if (editing) body.prepend(button('← Thread',()=>{ if (canLeave()) render(current); }));
  inputs.title.focus();
}

async function download(item, manuscript=false) {
  try {
    const file = (await api()).files.find(f=>f.id===item.id);
    const result = await api('/file?path='+encodeURIComponent(file.path)+'&manuscript='+manuscript);
    const url = URL.createObjectURL(new Blob([result.text],{type:'text/markdown'}));
    const link = el('a',{attrs:{href:url,download:file.path}});
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  } catch (err) { alertError(err); }
}
function manuscript(item) {
  const field = el('textarea',{attrs:{'aria-label':'Manuscript',rows:16,maxlength:500000}});
  field.value = item.manuscript;
  field.readOnly = item.status !== 'active';
  field.oninput = ()=>{ dirty = field.value !== item.manuscript; };
  show('Manuscript',button('← Thread',()=>{ if (canLeave()) render(item); }),field,actions(
    button('Export Markdown',()=>download(item,true)),
    field.readOnly ? null : button('Save manuscript',()=>change('manuscript',{text:field.value}),'primary')));
}
function openFile(kind, path) {
  modal.close();
  window.dispatchEvent(new CustomEvent('open-'+kind,{detail:path}));
}
function render(item) {
  current = item;
  const active = item.status === 'active', story = item.kind === 'story';
  const can = action => (LIFECYCLE[action] || []).includes(item.status);
  const thread = el('div',{className:'tg-thread'});
  const more = el('details',{},label('summary','More'),actions(
    button('Open in Files',()=>openFile('together',item.id)),
    button('Export Markdown',()=>download(item)),
    ...['finish','archive','abandon'].filter(can).map(a=>button(
      {finish:'Finish',archive:'Archive',abandon:'Abandon'}[a],()=>{
        if (a !== 'abandon' || confirm('Abandon this activity? Its history will stay in Together.')) change(a);
      }))));
  const tools = actions(can('edit') ? button('Notes & settings',()=>edit(item)) : null,
    story ? button('Manuscript',()=>manuscript(item)) : null,
    can('pause') ? button('Pause',()=>change('pause')) : null,
    can('resume') ? button('Resume',()=>change('resume')) : null,more);
  thread.append(label('small',names[item.kind]+' · '+item.status+' · '+modes[item.mode]));
  if (item.recap) tools.append(el('details',{},label('summary','Recap'),label('p',item.recap)));
  if (item.pending && active) thread.append(label('small',item.mode==='work'?'Task waiting for free time':'Idea requested for next time'));
  if (item.next) thread.append(label('strong','Next · '+item.next));
  for (const path of item.files) thread.append(button(path,()=>openFile('workspace',path)));
  if (!item.history.length) thread.append(label('p',item.notes || hints[item.kind] || hints.conversation));
  const draw = entry => {
    const line = el('article',{className:entry.author==='You'?'mine':''});
    const origin = {think:' · idea',work:' · draft',import:' · from chat'}[entry.kind] || '';
    line.append(label('strong',entry.author+origin),label('div',entry.text));
    if (entry.sources?.length) line.append(label('small','References · '+entry.sources.join(', ')));
    if (story && active) {
      if (item.manuscript?.includes(entry.text)) line.append(label('small','In manuscript'));
      else line.append(button('Add to manuscript',()=>change('append',{text:entry.text})));
    }
    return line;
  };
  if (item.history.length > 30) {
    let end = item.history.length - 30;
    const older = button('Read earlier contributions',()=>{
      const start = Math.max(0,end - 30);
      older.after(...item.history.slice(start,end).map(draw));
      end = start;
      if (!end) older.remove();
    });
    thread.append(older);
  }
  thread.append(...item.history.slice(-30).map(draw));
  const compose = el('div',{className:'tg-compose'});
  if (active) {
    const input = el('textarea',{attrs:{rows:2,maxlength:6000,'aria-label':'Contribution',
      placeholder:story?'Write a scene or change direction…':'Continue this thread…'}});
    input.value = drafts.get(item.id) || '';
    input.oninput = ()=>drafts.set(item.id,input.value);
    const send = () => {
      const text = input.value.trim();
      const intent = invitation(text);
      if (intent?.resume && known(intent)) {
        offer = {clear:()=>drafts.delete(item.id),send:()=>{render(item);change('say',{text});}};
        return browse(intent);
      }
      if (text) change('say',{text});
    };
    input.onkeydown = ev => {
      if(ev.key==='Enter' && !ev.shiftKey && !ev.isComposing) {ev.preventDefault();send();}
    };
    const starts = {planning:['Compare two options','Draft a plan'],research:['Check the evidence','Find gaps in our sources'],
      learning:['Quiz me','Explain with an example'],story:['Continue the scene','Suggest a twist']};
    const directions = item.choices.length ? item.choices : starts[item.kind] || [];
    if (directions.length) compose.append(actions(...directions.map(c=>button(c,()=>{
      input.value = [input.value,c].filter(Boolean).join(' ');input.oninput();input.focus();
    }))));
    compose.append(input,actions(button('Your turn',()=>change('suggest')),
      story ? button('Save scene',()=>{if (input.value.trim()) change('append',{text:input.value});}) : null,
      button('Send',send,'primary')));
  }
  show(item.title,tools,thread,compose);
  if (offer) body.prepend(button('Continue here',()=>{
    accepted();
    compose.querySelector('textarea')?.focus();
  },'primary tg-accept'));
  thread.scrollTop = thread.scrollHeight;
}

// "Let's pick up our groceries" reads like a resume. Only an existing activity
// of that name turns a sentence into an invitation; anything else is chat.
function known(intent) {
  return matching(catalogue?.items || [],intent.resume).length > 0;
}
async function loadCatalogue() {
  try { catalogue = await api(); } catch { /* owner-only; ordinary chat still works */ }
}

// A message row exists to reach a line the column is not showing. One already
// drawn is already marked "while you were away" where it sits; a row pointing
// at it would only scroll to what is on screen.
const drawn = (messages,id) => [...messages.children].some(n=>n.dataset?.messageId===id);

async function reach(item, go) {
  go.disabled = true;
  go.textContent = 'Finding…';
  let target;
  try {
    target = await window.WorldChat?.reveal?.(item.id);
  } catch {
    go.disabled = false;
    go.textContent = 'Try again';
    return;
  }
  if (!target) {
    go.replaceWith(label('small','No longer in the chat history.'));
    return;
  }
  go.disabled = false;
  go.textContent = 'Show';
  // Centred, unless that would cut off its top: a picture is often taller than
  // the column, and one still loading grows downward after the scroll.
  const loading = [...target.querySelectorAll('img')].some(img=>!img.complete);
  const tall = target.offsetHeight > (target.parentElement?.clientHeight || window.innerHeight);
  window.WorldChat?.stopFollowing?.();
  target.scrollIntoView({block: loading || tall ? 'start' : 'center'});
  target.classList.remove('tg-found');
  void target.offsetWidth;              // restart the flash on a second click
  target.classList.add('tg-found');
}

async function welcome() {
  const messages = document.querySelector('#messages');
  if (!messages) return;
  const panel = el('aside',{className:'tg-return'});
  try {
    const items = ((await api('/return')).items || [])
      .filter(item=>item.kind!=='message' || !drawn(messages,item.id));
    if (!items.length) return;
    panel.append(actions(label('strong','Pick up where you left off'),button('Dismiss',()=>panel.remove())));
    for (const item of items) {
      const line = el('div',{className:'tg-row'},label('span',item.title));
      if (item.kind === 'activity') {
        if (item.detail) line.firstChild.append(label('small',item.detail));
        line.append(button('Resume',()=>openItem(item.id)));
      } else if (item.kind === 'file') line.append(button('Open file',()=>openFile('workspace',item.path)));
      else if (item.kind === 'question') {
        const choice = el('goal-choice',{attrs:{'data-key':item.id}});
        const answer = button('Answer',()=>{choice.hidden=false;answer.remove();});
        choice.hidden=true;
        line.append(answer,choice);
      } else {
        const go = button('Show',()=>reach(item,go));
        line.append(go);
      }
      panel.append(line);
    }
    messages.append(panel);
    messages.scrollTop = messages.scrollHeight;
    window.addEventListener('chat-sending',()=>panel.remove(),{once:true});
  } catch { /* optional preview */ }
}

const strip = document.querySelector('.style-strip');
if (strip) {
  strip.querySelector('.style-open').after(button('Together',()=>browse(),'tg-open'));
  document.body.append(modal);
  modal.addEventListener('close',()=>{
    if (modal.open) return;
    if (!busy) ++view;
    offer=null;
  });
  window.addEventListener('activity-invitation',ev=>{
    const intent = invitation(ev.detail.text);
    if (!intent || (intent.resume && !known(intent))) return;
    ev.preventDefault();
    if (busy) { modal.showModal(); return; }
    offer = ev.detail;
    browse(intent);
  });
  window.addEventListener('activity-open',ev=>openItem(ev.detail));
  loadCatalogue();
  window.addEventListener('world-ev',({detail})=>{
    if (detail?.type === 'activity' && !modal.open) loadCatalogue();
    if (detail?.type !== 'activity' || busy || !modal.open) return;
    if (current?.id === detail.id && current.revision < detail.revision)
      status.replaceChildren('New version available. ',button('Reload',()=>{ if (canLeave()) openItem(current.id); }));
    else if (!current && body.querySelector('.tg-list')) browse();
  });
  window.addEventListener('room-history',welcome,{once:true});
}
