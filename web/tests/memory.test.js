/** @vitest-environment jsdom */
import { expect, it, vi } from 'vitest';

it('opens from a reply, shows evidence, then previews and confirms the same scoped decision', async () => {
  document.body.innerHTML = '<button data-memory="m1">Check memory</button>' +
    '<footer class="composer"><textarea id="text">unsent</textarea></footer>';
  const item = {id:'a',group:'active',origin:'profile',kind:'Preference',text:'Enjoys crowds.'};
  const posts = [];
  const get = selector => document.querySelector(selector);
  const click = label => [...document.querySelectorAll('button')].find(b => b.textContent === label).click();
  const proto = HTMLDialogElement.prototype;
  const original = proto.showModal;
  proto.showModal = function () { this.open = true; };
  window.YuriOSRuntime = {apiPath:p => '/ava' + p,sessionKey:() => 'ava-session'};
  localStorage.setItem('ava-session','sid');
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    expect(url.startsWith('/ava/api/memory')).toBe(true);
    expect(init.headers.get('X-Room-Session')).toBe('sid');
    if (init.body) posts.push(JSON.parse(init.body));
    if (url.endsWith('/requests')) return Response.json({items:[]});
    if (url.endsWith('/preview')) return Response.json({affected:[item.text],messages:2,replacement:'Quiet places.'});
    if (url.endsWith('/apply')) return Response.json({saved:true});
    if (url.endsWith('?id=a')) return Response.json({revision:'v1',evidence:{messages:['I visited a fair.']}});
    return Response.json({revision:'v1',items:[item],included:['a']});
  }));
  try {
    await import('../js/memory.js');
    click('Check memory');
    await vi.waitFor(() => expect(get('.me-entry')?.textContent).toContain('saved prompt'));
    expect(fetch.mock.calls.some(([url]) => url.endsWith('?message=m1'))).toBe(true);
    get('.me-entry').click();
    click('Open source');
    await vi.waitFor(() => expect(get('.me-evidence').textContent).toContain('visited a fair'));
    click('Correct');
    get('.me-form input').value = 'Quiet places.';
    click('Review change');
    await vi.waitFor(() => expect(get('.me-preview').textContent).toContain('backups'));
    expect(posts).toHaveLength(1);
    click('Confirm · Correct');
    await vi.waitFor(() => expect(get('.me-status').textContent).toContain('Saved'));
    expect(posts[0]).toEqual(expect.objectContaining({id:'a',revision:'v1',text:'Quiet places.'}));
    expect(posts[1]).toEqual(posts[0]);
    expect(get('#text').value).toBe('unsent');
  } finally {
    proto.showModal = original;
    vi.unstubAllGlobals();
    delete window.YuriOSRuntime;
    localStorage.clear();
  }
});
