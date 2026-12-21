/** @vitest-environment jsdom */
import {afterEach, expect, it, vi} from 'vitest';

afterEach(() => {
  // a module that never saw its room-history still has a once-listener on
  // window; spend it here, against this test's page, not the next test's
  window.dispatchEvent(new Event('room-history'));
  vi.unstubAllGlobals();
  vi.resetModules();
  document.body.replaceChildren();
  delete window.YuriOSRuntime;
});

it('recognizes explicit invitations and refuses to guess between similar titles',async()=>{
  const {invitation,matching} = await import('../shared/together.js');
  expect(invitation('Let’s start planning a trip to Japan together.')).toEqual({kind:'planning',title:'a trip to Japan'});
  expect(invitation('Can we discuss consciousness together?')).toEqual({kind:'conversation',title:'consciousness'});
  expect(invitation('Save this chat as an activity')).toEqual({recent:6});
  expect(invitation('Continue explaining that.')).toBeNull();
  expect(invitation('I went to Japan.')).toBeNull();
  const intent = invitation("Let's get back to our Japan trip.");
  const trips = [{title:'A trip to Japan'},{title:'Winter trip to Japan'},{title:'Trip to Korea'}];
  expect(matching(trips,intent.resume)).toHaveLength(2);
  expect(matching(trips,'winter Japan')).toEqual([trips[1]]);
});

it('offers a thread before sending, preserves a draft on failure and reuses the request ID',async()=>{
  document.body.innerHTML = '<div class="style-strip"><button class="style-open"></button></div><div id="messages"></div>';
  window.YuriOSRuntime = {apiPath:p=>'/ava'+p,sessionKey:()=>'sid'};
  const proto = HTMLDialogElement.prototype;
  proto.showModal = function(){ this.open = true; };
  proto.close = function(){ this.open = false; };
  const item = {id:'a',title:'Our Japan trip',revision:3,status:'active',kind:'planning',mode:'together',
    history:[],choices:['Kyoto first'],files:[],updated:1000};
  const sent = [];
  vi.stubGlobal('fetch',vi.fn(async (url,opts)=>{
    expect(url.startsWith('/ava/api/mind/together')).toBe(true);
    if (opts.body) {
      const body = JSON.parse(opts.body);
      sent.push(body);
      if (sent.length===1) return Response.json({detail:'Try again'},{status:502});
      return Response.json({...item,revision:4,history:[{author:'You',text:body.text}]});
    }
    if (url.endsWith('/return')) return Response.json({items:[{kind:'activity',id:item.id,title:item.title}]});
    return Response.json(url.endsWith('/a') ? item : {items:[item]});
  }));
  await import('../shared/together.js');
  const clear = vi.fn();
  const click = text => [...document.querySelectorAll('.together button')].find(n=>n.textContent===text).click();
  window.dispatchEvent(new Event('room-history'));
  await vi.waitFor(()=>expect(document.querySelector('.tg-return')?.textContent).toContain('Resume'));
  const event = new CustomEvent('activity-invitation',{cancelable:true,detail:{text:'Resume our Japan trip',clear}});
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(true);
  await vi.waitFor(()=>expect(document.querySelector('.tg-compose')).toBeTruthy());
  expect(sent).toHaveLength(0);
  click('Continue here');
  expect(clear).toHaveBeenCalledOnce();
  click('Kyoto first');
  click('Send');
  await vi.waitFor(()=>expect(document.querySelector('[role=status]').textContent).toContain('Try again'));
  expect(document.querySelector('textarea').value).toBe('Kyoto first');
  click('Send');
  await vi.waitFor(()=>expect(document.querySelector('.tg-thread article')?.textContent).toContain('Kyoto first'));
  expect(sent[0]).toEqual(sent[1]);
  expect(sent[0]).toMatchObject({action:'say',text:'Kyoto first',revision:3});
  expect(document.querySelector('textarea').value).toBe('');
  Object.assign(item,{kind:'story',choices:[],history:[{author:'Yuri',text:'A train arrives.'}]});
  window.dispatchEvent(new CustomEvent('activity-open',{detail:'a'}));
  await vi.waitFor(()=>expect(document.querySelector('.tg-thread')?.textContent).toContain('A train arrives.'));
  click('Continue the scene');
  expect(document.querySelector('textarea').value).toBe('Continue the scene');
  expect(sent).toHaveLength(2);
});

it('leaves ordinary chat alone and offers no work on a closed activity',async()=>{
  document.body.innerHTML = '<div class="style-strip"><button class="style-open"></button></div><div id="messages"></div>';
  window.YuriOSRuntime = {apiPath:p=>p,sessionKey:()=>'sid'};
  const proto = HTMLDialogElement.prototype;
  proto.showModal = function(){ this.open = true; };
  proto.close = function(){ this.open = false; };
  const archived = {id:'b',title:'Station clocks',revision:2,status:'archived',kind:'conversation',
    mode:'together',history:[{author:'You',text:'Tick.'}],choices:[],files:[],updated:1000};
  const fetch = vi.fn(async url => Response.json(url.endsWith('/b') ? archived : {items:[archived]}));
  vi.stubGlobal('fetch',fetch);
  await import('../shared/together.js');
  await vi.waitFor(()=>expect(fetch).toHaveBeenCalled());
  await new Promise(r=>setTimeout(r,0));
  for (const text of ["Let's pick up our groceries", 'Can we switch to the other topic']) {
    const event = new CustomEvent('activity-invitation',{cancelable:true,detail:{text}});
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
  }
  const named = new CustomEvent('activity-invitation',{cancelable:true,detail:{text:'Resume the station clocks',clear(){}}});
  window.dispatchEvent(named);
  expect(named.defaultPrevented).toBe(true);
  window.dispatchEvent(new CustomEvent('activity-open',{detail:'b'}));
  await vi.waitFor(()=>expect(document.querySelector('.tg-thread')?.textContent).toContain('Tick.'));
  const labels = [...document.querySelectorAll('.together button')].map(b=>b.textContent);
  for (const gone of ['Resume','Pause','Notes & settings','Archive','Finish','Abandon']) expect(labels).not.toContain(gone);
  expect(labels).toContain('Export Markdown');
  expect(document.querySelector('.tg-compose textarea')).toBeNull();
});

it('gives no return row to a message already in the chat, and reads back for one that is not',async()=>{
  document.body.innerHTML = '<div class="style-strip"><button class="style-open"></button></div>'
    + '<div id="messages"><div class="msg her unheard" data-message-id="m-here"></div></div>';
  window.YuriOSRuntime = {apiPath:p=>p,sessionKey:()=>'sid'};
  const items = [{kind:'message',id:'m-here',title:'A picture'},
                 {kind:'message',id:'m-old',title:'An older note'},
                 {kind:'message',id:'m-gone',title:'Lost'}];
  vi.stubGlobal('fetch',vi.fn(async url=>Response.json(url.endsWith('/return') ? {items} : {items:[]})));
  const messages = document.querySelector('#messages');
  const older = Object.assign(document.createElement('div'),{className:'msg her'});
  older.dataset.messageId = 'm-old';
  older.scrollIntoView = vi.fn();
  window.WorldChat = {reveal:vi.fn(async id=>{
    if (id !== 'm-old') return null;
    messages.prepend(older);
    return older;
  })};
  await import('../shared/together.js');
  window.dispatchEvent(new Event('room-history'));
  await vi.waitFor(()=>expect(document.querySelector('.tg-return')).toBeTruthy());
  const rows = [...document.querySelectorAll('.tg-return .tg-row')];
  expect(rows.map(r=>r.firstChild.textContent)).toEqual(['An older note','Lost']);
  rows[0].querySelector('button').click();
  await vi.waitFor(()=>expect(older.scrollIntoView).toHaveBeenCalledWith({block:'center'}));
  expect(older.classList.contains('tg-found')).toBe(true);
  expect(rows[0].querySelector('button').textContent).toBe('Show');
  // a picture taller than the column keeps its top in view rather than centring
  Object.defineProperty(older,'offsetHeight',{value:900,configurable:true});
  Object.defineProperty(messages,'clientHeight',{value:600,configurable:true});
  rows[0].querySelector('button').click();
  await vi.waitFor(()=>expect(older.scrollIntoView).toHaveBeenLastCalledWith({block:'start'}));
  rows[1].querySelector('button').click();
  await vi.waitFor(()=>expect(rows[1].textContent).toContain('No longer in the chat history.'));
  expect(rows[1].querySelector('button')).toBeNull();
  delete window.WorldChat;
});

it('shows no panel when every row it had was a message already in the chat',async()=>{
  document.body.innerHTML = '<div class="style-strip"><button class="style-open"></button></div>'
    + '<div id="messages"><div class="msg her" data-message-id="m-here"></div></div>';
  window.YuriOSRuntime = {apiPath:p=>p,sessionKey:()=>'sid'};
  const fetch = vi.fn(async url=>Response.json(url.endsWith('/return')
    ? {items:[{kind:'message',id:'m-here',title:'A picture'}]} : {items:[]}));
  vi.stubGlobal('fetch',fetch);
  await import('../shared/together.js');
  window.dispatchEvent(new Event('room-history'));
  await vi.waitFor(()=>expect(fetch.mock.calls.some(([u])=>u.endsWith('/return'))).toBe(true));
  await new Promise(r=>setTimeout(r,0));
  expect(document.querySelector('.tg-return')).toBeNull();
});

it('keeps the Show button retryable when history read-back fails transiently',async()=>{
  document.body.innerHTML = '<div class="style-strip"><button class="style-open"></button></div>'
    + '<div id="messages"></div>';
  window.YuriOSRuntime = {apiPath:p=>p,sessionKey:()=>'sid'};
  const items = [{kind:'message',id:'m-old',title:'An older note'}];
  vi.stubGlobal('fetch',vi.fn(async url=>Response.json(url.endsWith('/return') ? {items} : {items:[]})));
  const older = Object.assign(document.createElement('div'),{className:'msg her'});
  older.dataset.messageId = 'm-old';
  older.scrollIntoView = vi.fn();
  let calls = 0;
  window.WorldChat = {reveal:vi.fn(async ()=>{
    calls += 1;
    if (calls === 1) throw new Error('history fetch failed');
    return older;
  })};
  await import('../shared/together.js');
  window.dispatchEvent(new Event('room-history'));
  await vi.waitFor(()=>expect(document.querySelector('.tg-return .tg-row button')).toBeTruthy());
  const btn = document.querySelector('.tg-return .tg-row button');
  btn.click();
  await vi.waitFor(()=>expect(btn.textContent).toBe('Try again'));
  expect(btn.disabled).toBe(false);
  expect(document.querySelector('.tg-return').textContent).not.toContain('No longer in the chat history.');
  btn.click();
  await vi.waitFor(()=>expect(older.scrollIntoView).toHaveBeenCalled());
  expect(btn.textContent).toBe('Show');
  delete window.WorldChat;
});
