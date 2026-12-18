/** @vitest-environment jsdom */
import { expect, it, vi } from 'vitest';

it('applies and ends a scoped preset, confirms lasting edits, and resolves one shared choice', async () => {
  document.body.innerHTML = '<div class="composer"><div class="composer-input"><textarea id="text">draft</textarea></div></div>' +
    '<goal-choice data-key="q1"></goal-choice><goal-choice data-key="q1"></goal-choice>';
  const proto = HTMLDialogElement.prototype;
  const original = {close:proto.close, showModal:proto.showModal};
  proto.showModal = function () { this.open = true; };
  proto.close = function () { this.open = false; };
  const scopes = {questions:['natural','fewer'], initiative:['balanced','lead','follow'],
    listening:['normal','listen'], interruptions:['normal','quiet'],background:['normal','pause'],
    reassurance:['natural','less'], playfulness:['natural','more'], reply_length:['brief','natural']};
  const base = Object.fromEntries(Object.entries(scopes).map(([k,[v]]) => [k,v]));
  const calls = [];
  let items = [], answered = false;
  window.YuriOSRuntime = {apiPath:p => '/ava' + p,sessionKey:() => 'ava-session'};
  localStorage.setItem('ava-session','sid');
  vi.stubGlobal('confirm',vi.fn(() => true));
  vi.stubGlobal('fetch',vi.fn(async (url, init) => {
    expect(url.startsWith('/ava/api/')).toBe(true);
    expect(init.headers.get('X-Room-Session')).toBe('sid');
    const body = init.body && JSON.parse(init.body);
    if (body) calls.push(body);
    if (url.includes('/mind/questions')) {
      if (body) answered = true;
      return Response.json(answered ? {items:[], settled:{q1:'Choice saved · café'}}
        : {items:[{id:'q1',goal:'g1',choices:['café','rooftop']}]});
    }
    if (body?.dismiss) items = [];
    else if (body?.scope === 'always') Object.assign(base, body.values);
    else if (body) items = [{id:'s1', ...body}];
    return Response.json({options:scopes,always:base,effective:base,items});
  }));
  const get = selector => document.querySelector(selector);
  const click = label => [...document.querySelectorAll('button')].find(b => b.textContent === label).click();
  try {
    await import('../shared/conversation.js');
    click('Conversation');
    await vi.waitFor(() => expect(get('.style-grid')).toBeTruthy());
    click('Just listen');
    click('Apply');
    await vi.waitFor(() => expect(get('.style-chips').textContent).toContain('This session'));
    expect(calls[0]).toMatchObject({scope:'session',values:{listening:'listen',questions:'fewer'}});
    get('.style-chips button').click();
    await vi.waitFor(() => expect(get('.style-chips').textContent).toBe(''));
    click('Conversation');
    await vi.waitFor(() => expect(get('.style-grid')).toBeTruthy());
    const scope = get('dialog select');
    scope.value = 'always';
    scope.dispatchEvent(new Event('change'));
    click('Just listen');
    click('Keep me company');
    click('Review & save');
    await vi.waitFor(() => expect(get('.style-chips').textContent).toContain('Undo'));
    expect(calls[2]).toMatchObject({scope:'always',confirm:true,values:{initiative:'lead'}});
    expect(calls[2].values).not.toHaveProperty('questions');
    click('Undo lasting change');
    await vi.waitFor(() => expect(base.initiative).toBe('balanced'));
    click('Other…');
    expect(get('goal-choice input')).toBeTruthy();
    click('Back');
    click('café');
    await vi.waitFor(() => expect(document.querySelectorAll('goal-choice button')).toHaveLength(0));
    expect(calls.at(-1)).toEqual({goal:'g1',value:'café',cancel:false});
    expect(get('#text').value).toBe('draft');
  } finally {
    Object.assign(proto,original);
    vi.unstubAllGlobals();
    delete window.YuriOSRuntime;
    localStorage.clear();
  }
});
