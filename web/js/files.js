/* The files tab browses the character's SOUL (SPEC §23.4), workspace, and
 * research shelf. It can write only workspace scratch; research sources stay
 * intact and can be copied to the desk before changing them. The
 * one way onto the shelf is adding a document of your own for her to look
 * things up in (SPEC §20.1) — a new source, never an edit to one already there.
 * The desk takes one too, into inbox/: not searched, but read on purpose and
 * hers to decide about (§34.6). */
(() => {
  const runtimeReady = window.YuriOSRuntime
    ? Promise.resolve()
    : import('/shared/runtime.js').catch(() => {});
  const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;
  const panel = document.getElementById('files');
  if (!panel) return;

  // `id` is what appears in fs:// paths, `kind` is
  // the API namespace the volume's files live under.
  const VOLUMES = [
    { id: 'soul', kind: 'soul', label: 'Character files', mode: 'Read only', desc: 'Profile and character settings' },
    { id: 'workspace', kind: 'workspace', label: 'Workspace', mode: 'Editable', desc: 'Notes, reports and her inbox' },
    { id: 'together', kind: 'together', label: 'Together', mode: 'Read only', desc: 'Shared activities and manuscripts' },
    { id: 'shelf', kind: 'research', label: 'Reference library', mode: 'Originals', desc: 'Documents for future questions' },
  ];

  const state = {
    soul: [], together: [], workspace: [], research: [], errors: {},
    active: null, dirty: false, loading: false,
    cwd: [], // fs path segments, e.g. ['workspace', 'research']; [] is the mount table
    adding: false, saving: false, search: '', choosing: false,
    // [{text, error}] per volume — what the last documents you added came to
    addNotes: { research: [], workspace: [] },
  };
  let serial = 0;
  let refreshSerial = 0;
  let renderedDirectory;

  function esc(value) {
    const node = document.createElement('div');
    node.textContent = value ?? '';
    return node.innerHTML.replaceAll('"', '&quot;');
  }

  function bytes(value = 0) {
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${Math.ceil(value / 1024)} KB`;
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  }

  function stamp(value) {
    if (!value) return '';
    const date = new Date(value * 1000);
    return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString([], {
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
  }

  function soulStamp(value, long = false) {
    if (!Number.isFinite(value)) return '';
    const date = new Date(value * 1000);
    const label = long
      ? `Last updated ${date.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}`
      : date.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    return `<time class="fs-mtime" datetime="${date.toISOString()}">${esc(label)}</time>`;
  }

  async function request(path, init) {
    await runtimeReady;
    const response = await fetch(apiPath(path), init);
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  }

  // A FastAPI refusal arrives as {"detail": "…"}; show the sentence, not the JSON.
  function reason(error) {
    const text = error?.message || '';
    try { return JSON.parse(text).detail || text; } catch { return text; }
  }

  // ------------------------------------------------------------------ icons
  // Stroked currentColor SVG, per house style: glyph fonts are tofu on Linux.
  const ICON = {
    folder: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 4.5h4l1.8 2H14v7H2z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/></svg>',
    file: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2h5.5L13 5.5V14H4z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/><path d="M9.5 2v3.5H13" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/></svg>',
    up: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 13V4M3.5 8.5L8 4l4.5 4.5" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    drive: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2" y="4" width="12" height="8" fill="none" stroke="currentColor" stroke-width="1.2"/><path d="M11 8.5h1.5" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg>',
  };

  // -------------------------------------------------------------- navigation
  function volume() {
    return VOLUMES.find(v => v.id === state.cwd[0]) || null;
  }

  function filesOf(kind) {
    return state[kind];
  }

  function fileName(file, kind) {
    return kind === 'research' ? file.name : file.path;
  }

  // Inside the current directory. Folders are derived from path prefixes so a
  // dir the server never listed still opens. A folder's mtime is the newest
  // change among its contents, not the directory inode. Newest first, files
  // and folders in one list — the date is the order, not the kind.
  function children() {
    const vol = volume();
    if (!vol) return { dirs: [], docs: [] };
    const prefix = state.cwd.length > 1 ? state.cwd.slice(1).join('/') + '/' : '';
    const dirs = new Map();
    const docs = [];
    for (const file of filesOf(vol.kind)) {
      const path = fileName(file, vol.kind);
      if (!path.startsWith(prefix)) continue;
      const rest = path.slice(prefix.length);
      if (!rest) continue;
      const slash = rest.indexOf('/');
      const mtime = file.mtime || 0;
      if (slash === -1) {
        if (file.dir) dirs.set(rest, Math.max(dirs.get(rest) || 0, mtime));
        else docs.push(file);
      } else {
        const name = rest.slice(0, slash);
        dirs.set(name, Math.max(dirs.get(name) || 0, mtime));
      }
    }
    const byDate = (a, b) => (b.mtime || 0) - (a.mtime || 0)
      || String(a.name || '').localeCompare(String(b.name || ''));
    const dirList = [...dirs.entries()]
      .map(([name, mtime]) => ({ name, mtime }))
      .sort(byDate);
    docs.sort((a, b) => {
      const dm = (b.mtime || 0) - (a.mtime || 0);
      if (dm) return dm;
      return fileName(a, vol.kind).localeCompare(fileName(b, vol.kind));
    });
    return { dirs: dirList, docs };
  }

  // ------------------------------------------------------------------ render
  function addressBar() {
    const parts = ['<button class="fs-seg fs-root-seg" data-depth="-1">Files</button>'];
    state.cwd.forEach((seg, i) => {
      parts.push('<span class="fs-slash">/</span>');
      parts.push(`<button class="fs-seg" data-depth="${i}">${esc(i ? seg : volume().label)}</button>`);
    });
    return `<div class="fs-addr"><span class="fs-prompt" aria-hidden="true"></span>${parts.join('')}</div>`;
  }

  function row(icon, name, meta, attrs, cls = '') {
    return `<button class="fs-row${cls}"${attrs}>` +
      `<span class="fs-icon">${icon}</span>` +
      `<span class="fs-name">${esc(name)}</span>${meta}</button>`;
  }

  function recent() {
    const query = state.search.toLowerCase().trim();
    const all = VOLUMES.flatMap(v => filesOf(v.kind).filter(f => !f.dir)
      .map(file => ({ v, file, path: fileName(file, v.kind) })))
      .filter(r => r.path.toLowerCase().includes(query))
      .sort((a,b) => (b.file.mtime || 0) - (a.file.mtime || 0));
    return '<h3>' + (query ? `Found ${all.length} files` : 'Recent files') + '</h3>' +
      all.slice(0, query ? all.length : 6).map(({v,file,path}) =>
        row(ICON.file, path, `<small>${v.label}</small><small>${stamp(file.mtime)}</small>`,
            ` data-kind="${v.kind}" data-path="${esc(path)}"`)).join('') +
      (!all.length ? '<p class="fs-empty">No matching files.</p>' : '');
  }

  function listing() {
    const vol = volume();
    if (!vol) {
      // Mount table: the root of the virtual file system.
      const mounts = VOLUMES.map(v => {
        const count = filesOf(v.kind).filter(f => !f.dir).length;
        const status = state.errors[v.kind] ? 'unavailable' : `${count} ${count === 1 ? 'file' : 'files'}`;
        return `<button class="fs-vol" data-vol="${v.id}">` +
          `<span class="fs-icon">${ICON.drive}</span>` +
          `<span class="fs-vol-name">${esc(v.label)}<small>${esc(v.desc)}</small></span>` +
          `<span class="fs-vol-meta"><em>${v.mode}</em>${status}</span></button>`;
      }).join('');
      return `<label class="fs-search">Find a file<input type="search" placeholder="Search by name or folder" value="${esc(state.search)}"></label>
        <div class="fs-list"><div class="fs-choices"${state.search ? ' hidden' : ''}>
        ${state.choosing ? `<h3>Add a document</h3>
        <p>Markdown, text or PDF. PDFs are converted to text. A matching name may replace an existing document.</p>
        <button data-dest="workspace">Give her something to read <small>Deliver to her inbox</small></button>
        <button data-dest="shelf">Save for future questions <small>Index in the reference library</small></button>` : mounts}</div>
        <div class="fs-recent">${recent()}</div></div>`;
    }
    const { dirs, docs } = children();
    const rows = [];
    if (state.cwd.length) {
      rows.push(row(ICON.up, '..', '<small></small>', ' data-up="1"'));
    }
    if (state.errors[vol.kind]) {
      return `<div class="fs-list">${rows.join('')}<p class="fs-empty fs-error">` +
        `${esc(state.errors[vol.kind])}</p></div>`;
    }
    const items = [
      ...dirs.map(dir => ({ kind: 'dir', name: dir.name, mtime: dir.mtime || 0 })),
      ...docs.map(doc => ({ kind: 'file', doc, mtime: doc.mtime || 0 })),
    ].sort((a, b) => (b.mtime - a.mtime)
      || String(a.kind === 'dir' ? a.name : fileName(a.doc, vol.kind))
        .localeCompare(String(b.kind === 'dir' ? b.name : fileName(b.doc, vol.kind))));
    for (const item of items) {
      if (item.kind === 'dir') {
        rows.push(row(ICON.folder, item.name,
          `<small>dir</small><small class="fs-mtime">${stamp(item.mtime)}</small>`,
          ` data-dir="${esc(item.name)}"`, ' folder'));
        continue;
      }
      const doc = item.doc;
      const path = fileName(doc, vol.kind);
      const name = path.slice(path.lastIndexOf('/') + 1);
      const active = state.active?.kind === vol.kind && state.active?.path === path;
      const meta = vol.kind === 'soul'
        ? `${soulStamp(doc.mtime)}<span class="fs-purpose">${esc(doc.description)}</span>`
        : `<small>${bytes(doc.bytes)}</small><small class="fs-mtime">${stamp(doc.mtime)}</small>`;
      rows.push(row(ICON.file, name, meta,
        ` data-path="${esc(path)}"${active ? ' data-on="1"' : ''}`,
        vol.kind === 'soul' ? ' fs-soul-row' : ''));
    }
    const body = rows.length
      ? rows.join('')
      : '<p class="fs-empty">empty directory</p>';
    const total = docs.reduce((sum, doc) => sum + (doc.bytes || 0), 0);
    return `<div class="fs-list">${body}</div>` +
      addBar(vol.kind) +
      `<div class="fs-status">${dirs.length + docs.length} objects · ${bytes(total)} · ${vol.mode}</div>`;
  }

  // Where a document you add goes, by volume — two different gifts. The shelf
  // indexes it for conversation to search (§20.1); the desk puts it in inbox/
  // for her to read and decide what to do with (§34.6).
  const ADD = {
    research: {
      url: '/api/mind/research',
      hint: '.md, .txt or .pdf · indexed for future questions',
      said: (file, r) => `${r.name === file.name ? file.name : `${file.name} → ${r.name}`} · ${cost(r)}`,
    },
    workspace: {
      url: '/api/mind/workspace/inbox',
      hint: ".md, .txt or .pdf · lands in inbox/ · she reads it and decides what to do with it",
      said: (file, r) => `${file.name} → ${r.path} · ${handed(r)}`,
    },
  };

  // Adding lives on the volume it adds to: a button beside its listing, and
  // the listing itself takes a drop.
  function addBar(kind) {
    if (!ADD[kind]) return '';
    return '<div class="fs-shelf-bar">' +
      `<button class="fs-add"${state.adding ? ' disabled' : ''}>add a document</button>` +
      '<input class="fs-pick" type="file" accept=".md,.txt,.pdf,text/markdown,text/plain,application/pdf" multiple hidden>' +
      `<div class="fs-shelf-note" role="status">${addNote(kind)}</div></div>`;
  }

  function addNote(kind) {
    const notes = state.addNotes[kind] || [];
    if (!notes.length) return `<span>${esc(ADD[kind].hint)}</span>`;
    return notes.map(note =>
      `<span${note.error ? ' class="fs-error"' : ''}>${esc(note.text)}</span>` +
      (note.path && !state.adding ? `<button data-added="${esc(note.path)}">Open document</button>` : '')).join('');
  }

  function handed(r) {
    const when = !r.noticed ? 'her mind is off — mention it to her'
      : r.wakes ? "she'll read it now" : "she'll read it when you're back";
    return r.replaced ? `replaced · ${when}` : when;
  }

  function cost(shelved) {
    if (shelved.unchanged) return 'already on the shelf, unchanged';
    const calls = shelved.calls || 0;
    return `${shelved.replaced ? 'replaced' : 'shelved'} · about ${calls} model ` +
      `call${calls === 1 ? '' : 's'}${shelved.digested ? ' · read for notes' : ''}`;
  }

  function browser() {
    return `<section class="fs-os" aria-label="Files">
      ${volume() ? addressBar() : `<header class="fs-titlebar"><h2>Files</h2>
      <button class="fs-choose">${state.choosing ? 'Cancel' : 'Add document'}</button></header>`}
      ${listing()}</section>`;
  }

  function detail() {
    const active = state.active;
    if (!active) {
      return `<section class="fs-detail fs-idle"><span class="fs-cursor">_</span>` +
        '<h2>select a document</h2><p>Choose a recent file or open a folder to get started.</p></section>';
    }
    if (state.loading) {
      return `<section class="fs-detail fs-idle"><span class="fs-cursor">_</span>` +
        `<h2>opening ${esc(active.path)}</h2><p>reading the local file system…</p></section>`;
    }
    const soul = active.kind === 'soul';
    const meta = `${bytes(active.bytes)}${soul ? ` · ${soulStamp(active.mtime, true)}`
      : active.mtime ? ` · ${stamp(active.mtime)}` : ''}`;
    const vol = VOLUMES.find(v => v.kind === active.kind);
    const fsPath = `fs://${vol ? vol.id : active.kind}/${active.path}`;
    const mode = { workspace: 'workspace / editable', research: 'research / source file',
      together: 'together / read-only', soul: 'soul / read-only' }[active.kind];
    const action = active.kind === 'workspace'
      ? `<button class="fs-save"${state.dirty ? '' : ' disabled'}>save file</button>`
      : active.kind === 'research' ? '<button class="fs-fork">Edit a copy</button>'
      : active.kind === 'together' ? '<button data-activity>Open in Together</button>'
      : active.path === 'USER.md' ? '<button data-memory>Manage memory</button>' : '';
    const body = active.kind === 'workspace'
      ? `<textarea class="fs-editor" spellcheck="false" aria-label="${esc(active.path)}">${esc(active.draft ?? active.text)}</textarea>`
      : `<pre class="fs-source">${esc(active.text)}</pre>`;
    const foot = active.kind === 'workspace'
      ? `<span class="fs-write-state" role="status">${state.dirty ? 'unsaved changes' : 'saved to local workspace'}</span>`
      : active.kind === 'together' ? '<span>Saved with the activity</span>'
      : soul
        ? (active.truncated ? '<span>preview truncated</span>' : '')
        : '<span>source files stay original · make a working copy to edit</span>';
    return `<section class="fs-detail"><div class="fs-back">
      <button data-close-file>← Files</button>${active.plan ? '<button data-return-plan>Back to plan</button>' : ''}</div><header class="fs-file-head">` +
      `<div><p class="fs-breadcrumb">${mode} · ${esc(fsPath)}</p><h2>${esc(active.path)}</h2>` +
      (soul ? `<p class="fs-purpose">${esc(active.description)}</p>` : '') +
      `<small>${meta}</small></div>${action}</header>${body}` +
      (foot ? `<footer class="fs-foot">${foot}</footer>` : '') + '</section>';
  }

  function render() {
    const focus = panel.querySelector(':focus');
    const selection = focus?.matches('.fs-search input, .fs-editor') && {
      selector:focus.matches('.fs-editor') ? '.fs-editor' : '.fs-search input',
      start:focus.selectionStart, end:focus.selectionEnd, scroll:focus.scrollTop,
    };
    const directory = state.cwd.join('/');
    const scroll = directory === renderedDirectory ? panel.querySelector('.fs-list')?.scrollTop : 0;
    panel.classList.toggle('reading-file', !!state.active && !state.loading);
    panel.innerHTML = `<div class="fs-shell">` + `${browser()}${detail()}</div>`;
    if (state.saving) panel.querySelector('.fs-save')?.setAttribute('disabled', '');
    if (scroll) panel.querySelector('.fs-list').scrollTop = scroll;
    renderedDirectory = directory;
    if (selection) {
      const field = panel.querySelector(selection.selector);
      field?.focus({preventScroll:true});
      field?.setSelectionRange(selection.start,selection.end);
      if (field) field.scrollTop = selection.scroll;
    }
  }

  async function refresh({ reload = false } = {}) {
    // Do not let an SSE refresh erase text the person is still composing.
    if (state.dirty || state.saving) return;
    const token = ++refreshSerial;
    const results = await Promise.allSettled(VOLUMES.map(({ kind }) => request(`/api/mind/${kind}`)));
    if (token !== refreshSerial || state.dirty || state.saving) return;
    for (const [i, { kind }] of VOLUMES.entries()) {
      const result = results[i];
      state[kind] = result.status === 'fulfilled' ? result.value.files || [] : [];
      state.errors[kind] = result.status === 'rejected'
        ? reason(result.reason) || 'the local service did not answer' : '';
    }
    if (reload && state.active) {
      const { kind, path } = state.active;
      if (filesOf(kind).some(file => fileName(file, kind) === path && !file.dir)) {
        return openFile(kind, path, state.active.plan);
      }
      ++serial;
      state.active = null;
      state.loading = false;
    }
    render();
  }

  function leaveEditor(next) {
    if (!state.dirty) { next(); return; }
    const ask = document.createElement('dialog');
    ask.className = 'room-dialog fs-confirm';
    ask.innerHTML = '<h2>Unsaved changes</h2><p>Save this file before leaving?</p>' +
      '<form method="dialog"><button value="stay" autofocus>Stay</button>' +
      '<button value="discard">Discard</button><button value="save">Save</button></form>';
    document.body.append(ask);
    ask.addEventListener('close', async () => {
      ask.remove();
      if (ask.returnValue === 'save') await save();
      if (ask.returnValue === 'discard') state.dirty = false;
      if (!state.dirty) next();
    });
    ask.showModal();
  }

  async function openFile(kind, path, plan = false) {
    if (state.dirty) return leaveEditor(() => openFile(kind, path, plan));
    const from = filesOf(kind).find(file => fileName(file, kind) === path);
    if (!from || from.dir) return;
    const token = ++serial;
    state.active = { ...from, kind, path, plan, text: '' };
    state.dirty = false;
    state.loading = true;
    render();
    try {
      const query = `${kind === 'research' ? 'name' : 'path'}=${encodeURIComponent(path)}`;
      const data = await request(`/api/mind/${kind}/file?${query}`);
      if (token !== serial) return;
      state.active.text = data.text;
      state.active.revision = data.revision;
      if (kind === 'soul') {
        state.active.bytes = data.bytes;
        state.active.mtime = data.mtime;
        state.active.truncated = data.truncated;
      }
      state.loading = false;
      render();
    } catch (error) {
      if (token !== serial) return;
      state.loading = false;
      state.active = null;
      render();
      panel.querySelector('.fs-os')?.insertAdjacentHTML('afterbegin',
        `<p class="fs-error" role="alert">${esc(error.message || 'Could not open that file')}</p>`);
    }
  }

  async function save() {
    const current = state.active;
    if (!current || !state.dirty || state.saving) return;
    const text = current.draft;
    state.saving = true;
    ++refreshSerial;
    const button = panel.querySelector('.fs-save');
    button.disabled = true;
    button.textContent = 'Saving…';
    try {
      const data = await request('/api/mind/workspace/file', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: current.path, text, revision: current.revision }),
      });
      if (current !== state.active) return;
      Object.assign(current, {text, revision: data.revision, bytes: data.file.bytes,
        mtime: data.file.mtime});
      state.dirty = current.draft !== text;
      panel.querySelector('.fs-write-state').textContent = state.dirty
        ? 'Newer edits still unsaved' : 'Saved to workspace';
    } catch (error) {
      if (current === state.active) panel.querySelector('.fs-write-state').textContent =
        reason(error) || 'Save failed. Your changes are still here.';
    } finally {
      state.saving = false;
      if (current === state.active && !state.dirty) refresh();
      const saveButton = panel.querySelector('.fs-save');
      if (saveButton) {
        saveButton.disabled = !state.dirty;
        saveButton.textContent = 'Save file';
      }
    }
  }

  // One request per file, so one refusal doesn't cost the rest. The note is
  // written in place as well as kept in state: a refresh is skipped while a
  // desk file has unsaved changes, and this must not be what loses them.
  async function add(files, kind) {
    const target = ADD[kind];
    if (!target || !files.length || state.adding) return;
    state.adding = true;
    state.addNotes[kind] = [];
    const paint = () => {
      if (volume()?.kind !== kind) return;
      const note = panel.querySelector('.fs-shelf-note');
      if (note) note.innerHTML = addNote(kind);
      const button = panel.querySelector('.fs-add');
      if (button) button.disabled = state.adding;
    };
    paint();
    for (const file of files) {
      const body = new FormData();
      body.append('file', file, file.name);
      try {
        // A PDF goes on as the .md of its text, and a name may be tidied.
        const answer = await request(target.url, { method: 'POST', body });
        state.addNotes[kind].push({ text: target.said(file, answer), path: answer.path || answer.name });
      } catch (error) {
        state.addNotes[kind].push({ text: `${file.name}: ${reason(error)}`, error: true });
      }
      paint();
    }
    state.adding = false;
    paint();
    await refresh();
  }

  async function forkResearch() {
    if (!state.active || state.active.kind !== 'research') return;
    const path = `research/${state.active.path}`;
    if (state.workspace.some(file => file.path === path) &&
        !window.confirm(`${path} already exists. Replace it?`)) return;
    try {
      await request('/api/mind/workspace/file', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, text: state.active.text }),
      });
      await refresh();
      state.cwd = ['workspace', 'research'];
      openFile('workspace', path);
    } catch (error) {
      panel.querySelector('.fs-foot')?.insertAdjacentHTML('beforeend',
        `<span class="fs-error">${esc(error.message || 'could not make a copy')}</span>`);
    }
  }

  panel.addEventListener('click', (event) => {
    if (event.target.closest('[data-close-file], [data-return-plan]')) {
      const plan = event.target.closest('[data-return-plan]');
      leaveEditor(() => {
        ++serial;
        state.active = null;
        render();
        if (plan) document.getElementById('tab-mind')?.click();
        else panel.querySelector('.fs-search input, .fs-seg')?.focus();
      });
      return;
    }
    if (event.target.closest('.fs-choose')) {
      state.choosing = !state.choosing;
      state.search = '';
      render();
      panel.querySelector('[data-dest], .fs-choose')?.focus();
      return;
    }
    const dest = event.target.closest('[data-dest]');
    if (dest) {
      state.cwd = [dest.dataset.dest];
      state.choosing = false;
      render();
      panel.querySelector('.fs-pick')?.click();
      return;
    }
    const volButton = event.target.closest('.fs-vol');
    if (volButton) {
      state.cwd = [volButton.dataset.vol];
      render();
      return;
    }
    const seg = event.target.closest('.fs-seg');
    if (seg) {
      const depth = Number(seg.dataset.depth);
      state.cwd = depth < 0 ? [] : state.cwd.slice(0, depth + 1);
      render();
      return;
    }
    const up = event.target.closest('.fs-row[data-up]');
    if (up) {
      state.cwd = state.cwd.slice(0, -1);
      render();
      return;
    }
    const dir = event.target.closest('.fs-row[data-dir]');
    if (dir) {
      state.cwd = [...state.cwd, dir.dataset.dir];
      render();
      return;
    }
    const added = event.target.closest('[data-added]');
    if (added) return openFile(volume().kind, added.dataset.added);
    const file = event.target.closest('.fs-row[data-path]');
    if (file) {
      const vol = volume();
      openFile(file.dataset.kind || vol.kind, file.dataset.path);
      return;
    }
    if (event.target.closest('[data-activity]'))
      window.dispatchEvent(new CustomEvent('activity-open', {detail:state.active.id}));
    if (event.target.closest('.fs-save')) save();
    if (event.target.closest('.fs-fork')) forkResearch();
    if (event.target.closest('.fs-add')) panel.querySelector('.fs-pick')?.click();
  });

  panel.addEventListener('change', (event) => {
    if (!event.target.matches('.fs-pick')) return;
    add([...event.target.files], volume()?.kind);
  });

  // Dropping files anywhere on a volume that takes them adds them; on the mount
  // table, or anywhere else, a drop is left to the browser.
  const takesDrop = (event) => Boolean(ADD[volume()?.kind]) &&
    event.target.closest?.('.fs-os') && [...(event.dataTransfer?.types || [])].includes('Files');
  panel.addEventListener('dragover', (event) => {
    if (!takesDrop(event)) return;
    event.preventDefault();
    panel.querySelector('.fs-os')?.classList.add('fs-dropping');
  });
  panel.addEventListener('dragleave', (event) => {
    if (!event.relatedTarget || !panel.querySelector('.fs-os')?.contains(event.relatedTarget)) {
      panel.querySelector('.fs-os')?.classList.remove('fs-dropping');
    }
  });
  panel.addEventListener('drop', (event) => {
    panel.querySelector('.fs-os')?.classList.remove('fs-dropping');
    if (!takesDrop(event)) return;
    event.preventDefault();
    add([...event.dataTransfer.files], volume()?.kind);
  });

  panel.addEventListener('input', (event) => {
    if (event.target.matches('.fs-search input')) {
      state.search = event.target.value;
      panel.querySelector('.fs-choices').hidden = !!state.search;
      panel.querySelector('.fs-recent').innerHTML = recent();
      return;
    }
    if (!event.target.matches('.fs-editor')) return;
    state.active.draft = event.target.value;
    // The pending PUT may replace the old baseline. Even Undo back to
    // that baseline is an edit until we know which text the server kept.
    state.dirty = state.saving || event.target.value !== state.active.text;
    const save = panel.querySelector('.fs-save');
    const note = panel.querySelector('.fs-write-state');
    if (save) save.disabled = state.saving || !state.dirty;
    if (note) note.textContent = state.dirty ? 'unsaved changes' : 'saved to local workspace';
  });

  window.addEventListener('beforeunload', event => {
    if (state.dirty) { event.preventDefault(); event.returnValue = ''; }
  });
  window.addEventListener('open-together', event => {
    leaveEditor(async () => {
      document.getElementById('tab-files')?.click();
      await refresh();
      const file = state.together.find(f=>f.id===event.detail);
      if (file) openFile('together',file.path);
    });
  });
  window.addEventListener('open-workspace', event => {
    leaveEditor(async () => {
      document.getElementById('tab-files')?.click();
      await refresh();
      const path = event.detail;
      if (state.workspace.some(f => f.path === path)) openFile('workspace', path, true);
      else panel.querySelector('.fs-os')?.insertAdjacentHTML('afterbegin',
        '<p role="alert">That file is no longer available.</p>');
    });
  });
  window.addEventListener('files-open', () => refresh({ reload: true }));
  window.addEventListener('files-refresh', () => refresh({ reload: true }));
  window.addEventListener('world-ev', (event) => {
    const type = event.detail?.type;
    if (!panel.hidden && type === 'activity') refresh({reload:state.active?.kind === 'together'});
    if (!panel.hidden && type === 'memory' && state.active?.path === 'USER.md') refresh({reload:true});
    if (!panel.hidden && (type === 'research_status' || type === 'shelf')) refresh();
  });
})();
