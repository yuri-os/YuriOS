/** @vitest-environment jsdom */
import {afterEach, expect, it, vi} from 'vitest';

afterEach(() => {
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
