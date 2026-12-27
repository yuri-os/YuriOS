/* The settings panel (SPEC §11, → desktop/routes/settings.py).
 *
 * ONE file, served raw at /shared/settings.js and loaded by both frontends — the
 * VRM sanctuary (web/index.html, where Vite folds it into the bundle) and the
 * vendored Live2D client (web/live2d/index.html, a classic script). It is a
 * framework-free IIFE on purpose so the same source runs in both without a build
 * step in the middle. Both pages carry the identical <dialog id="settings"> markup;
 * everything here is driven by element ids.
 *
 * The gear in the masthead opens the dialog. We fetch the schema + current values
 * from /api/settings, render one control per field, and POST back only the fields
 * the user actually changed — so the hand-written comments in .env survive.
 * Everything is read at server boot, so a save asks for a restart rather than
 * pretending to hot-apply.
 *
 * The table is EVERY knob the running config declares (yurios/envfile.py), which
 * is around two hundred of them — so the header grows a filter box, built here
 * rather than added to each page's markup. It narrows by key and by help text,
 * and hides a group once nothing in it matches, which is what makes "where is
 * the setting for X" a question the panel can answer.
 *
 * The CHAT_MODEL / UTILITY_MODEL fields (type "model") get a richer control: a
 * provider dropdown (LM Studio · Ollama · OpenRouter · Custom) beside a model box
 * you can type into OR fill from a live "browse" of what that provider is serving
 * (GET /api/models?provider=…). The stored .env value is the LiteLLM id — the
 * provider prefix + the model — which we split apart on load and re-join on save.
 *
 * OWNER_TOKEN is the one field that is not really a text box. Its value has to
 * end up on a *different device* — the phone you want to read her from — so
 * beside it sit two buttons: "generate" mints one server-side and applies it to
 * the running boundary at once, and "pair a phone" opens a panel of QR codes,
 * one per address this machine might be reachable at. Scanning opens
 * /auth?code=… and the phone is in, with nothing typed. The code works once and
 * for ten minutes, so each opening of the panel draws a new one. Both talk to
 * /api/pairing (SPEC §11.1); the panel says out loud when the bind is loopback
 * and no phone can reach her whatever it scans.
 *
 * Above all of that sits a second panel with a different owner: HER brain
 * (GET|PATCH /api/brain, world/host.py — SPEC §31.2, §31.4). Those fields belong to one
 * character's registry record rather than to the file, every one of them blank
 * by default meaning *inherit the .env below*, and — because the providers behind
 * her voice are two small objects, not a process — a save applies to the running
 * conversation at once. So one dialog carries two scopes with two honest
 * promises: hers now, the house's on restart. `rows` carries the scope, which is
 * what keeps the diff going to the right endpoint.
 *
 * The board's House settings is a whole page rather than this dialog
 * (web/settings/, SPEC §11.2) — the switchboard is not standing in anybody's
 * room, so it has no brain panel to show — and it renders the very same rows.
 * Everything below up to the dialog is published as window.YuriOSSettings —
 * `createForm` is a row builder plus the baseline a save diffs against — so the
 * page lays the fields out its own way without a second copy of the model
 * picker, the pairing panel or the vocabulary boxes. The dialog wiring at the
 * bottom runs only where a <dialog id="settings"> exists. */
(() => {
  const runtimeReady = window.YuriOSRuntime
    ? Promise.resolve()
    : import('/shared/runtime.js').catch(() => {});
  const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;

  const el = (tag, props = {}, ...kids) => {
    const n = Object.assign(document.createElement(tag), props);
    for (const k of kids) if (k != null) n.append(k);
    return n;
  };

  // provider id ⇄ the LiteLLM prefix its model ids carry (see providers/openrouter.py
  // _route + app/config.py). "custom" is the escape hatch: the value is written
  // verbatim, prefix and all, so any route LiteLLM understands stays reachable.
  const PROVIDERS = [
    { id: "lmstudio", label: "LM Studio", prefix: "lm_studio/" },
    { id: "ollama", label: "Ollama", prefix: "ollama/" },
    // in-process llama.cpp: the id is a Hugging Face repo plus the quant
    // beside it — `gguf/owner/name:Q4_K_M` (SPEC §2.4)
    { id: "gguf", label: "GGUF (built-in)", prefix: "gguf/" },
    { id: "openai_compatible", label: "OpenAI-compatible", prefix: "openai_compatible/" },
    { id: "openrouter", label: "OpenRouter", prefix: "openrouter/" },
    { id: "custom", label: "Custom", prefix: "" },
  ];

  function splitModel(value) {
    const v = value || "";
    for (const p of PROVIDERS) {
      if (p.prefix && v.startsWith(p.prefix))
        return { provider: p.id, model: v.slice(p.prefix.length) };
    }
    return { provider: "custom", model: v };
  }

  function joinModel(providerId, model) {
    const m = (model || "").trim();
    const p = PROVIDERS.find((x) => x.id === providerId)
      || PROVIDERS.find((x) => x.id === "custom");
    if (p.id === "custom" || !p.prefix) return m;
    return m.startsWith(p.prefix) ? m : p.prefix + m;   // don't double a pasted prefix
  }

  // A repository is pasted the way the browser shows it — its page's address —
  // and the hub wants `owner/name`. Anything else comes back as typed.
  function hfRepo(text) {
    const t = (text || "").trim();
    const page = t.match(/^(?:https?:\/\/)?(?:www\.)?(?:huggingface\.co|hf\.co)\/(.*)$/i);
    return page ? page[1].split("/").filter(Boolean).slice(0, 2).join("/") : t;
  }

  // `owner/name[:quant]` → { repo, quant } — llama.cpp's own `-hf` spelling
  function splitGguf(text) {
    const t = hfRepo(text);
    const at = t.indexOf(":");
    return at < 0 ? { repo: t, quant: "" }
      : { repo: hfRepo(t.slice(0, at)), quant: t.slice(at + 1).trim() };
  }

  // ---- the browsable model combobox, shared by chat + embedding fields ----
  // The "browse" list is a real dropdown we render ourselves, NOT a native
  // <datalist> — a datalist silently filters its options against whatever is
  // already typed in the box, so a manually-entered model would hide the very
  // list you clicked browse to see. Ours shows every model on browse and only
  // narrows as you type into it.
  //
  // `getProviderId()` is read live at browse time — for chat it's the provider
  // dropdown beside the box; for embeddings it's the EMBED_BACKEND select above.
  // `hints[provider]` short-circuits the fetch with a message for providers that
  // have nothing to list (custom ids; sentence_tf, which is an in-process HF repo).
  //
  // A local server that says which models it has in memory (`loaded`, from
  // LM Studio's or Ollama's own API) gets those first and marked active, so the
  // one it is running is not a hunt through everything on disk.
  //
  // `own[provider]` takes browse over entirely, for a provider whose list is not
  // a list of model ids (GGUF: the quants of the repo typed in the box).
  function attachBrowse(input, getProviderId, hints, own = {}) {
    const browse = el("button", { type: "button", className: "set-browse", textContent: "browse" });
    const status = el("span", { className: "set-model-status" });
    const list = el("div", { className: "set-model-list", hidden: true });
    // a server that wants a key takes it here (/shared/key-fix.js, SPEC §31.1)
    const fix = el("div", { className: "set-key-fix", hidden: true });
    let all = [];              // last fetched models
    let loaded = [];           // which of them the server has in memory
    let fetchedFor = null;     // which provider `all` was fetched for

    function clearFix() { fix.hidden = true; fix.replaceChildren(); }

    // one listing's answer, from browse or from a key just given
    function accept(data, p, warning = "") {
      clearFix();
      if (data.error) {
        status.textContent = data.error;
        if (data.key && window.YuriOSKeyFix) {
          fix.append(window.YuriOSKeyFix.render(data.key, {
            apiPath, inputClass: "set-input", buttonClass: "set-browse",
            onListing: (next, said) => accept(next, p, said),
            retry: () => { fetchedFor = null; browseModels(); },
          }));
          fix.hidden = false;
        }
        return;
      }
      all = data.models || []; fetchedFor = p;
      loaded = Array.isArray(data.loaded) ? data.loaded : [];
      status.textContent = (all.length ? `${all.length} available` : "none loaded there")
        + (warning ? ` — ${warning}` : "");
      renderList("");                       // browse shows ALL, ignoring the typed value
      if (all.length) { show(); input.focus(); }
    }

    function renderList(filter) {
      list.replaceChildren();
      const q = (filter || "").trim().toLowerCase();
      const active = new Set(loaded);
      const ordered = [...all.filter((m) => active.has(m)), ...all.filter((m) => !active.has(m))];
      const shown = (q ? ordered.filter((m) => m.toLowerCase().includes(q)) : ordered).slice(0, 500);
      if (!shown.length) {
        list.append(el("div", { className: "set-model-empty",
          textContent: all.length ? "no match" : "nothing to show" }));
        return;
      }
      for (const m of shown) {
        const opt = el("button", { type: "button", className: "set-model-opt", textContent: m });
        if (active.has(m)) {
          opt.classList.add("is-active");
          opt.append(el("span", { className: "set-model-active", textContent: "active" }));
        }
        // mousedown (not click) so we win the race against the input's blur
        opt.addEventListener("mousedown", (e) => { e.preventDefault(); input.value = m; hide(); });
        list.append(opt);
      }
    }
    const show = () => { list.hidden = false; };
    const hide = () => { list.hidden = true; };

    async function browseModels() {
      await runtimeReady;
      const p = getProviderId();
      if (own[p]) { hide(); clearFix(); own[p](); return; }
      if (hints && hints[p] != null) { status.textContent = hints[p]; hide(); clearFix(); return; }
      if (fetchedFor === p && all.length) {   // already have them — just reopen, full list
        renderList(""); show(); input.focus(); return;
      }
      status.textContent = "loading…";
      clearFix();
      try {
        const r = await fetch(apiPath("/api/models?provider=" + encodeURIComponent(p)));
        accept(await r.json(), p);
      } catch (e) {
        status.textContent = "couldn't load: " + e;
      }
    }

    browse.addEventListener("click", browseModels);
    input.addEventListener("input", () => { if (!list.hidden) renderList(input.value); });
    input.addEventListener("focus", () => {
      if (all.length && fetchedFor === getProviderId()) { renderList(input.value); show(); }
    });
    input.addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); });

    return { browse, list, status, hide, fix, clearFix };
  }

  // the chat/utility model field: a provider dropdown + the browsable box. The
  // provider is a prefix baked into the stored id, so we split it off / rejoin it.
  function modelField(f) {
    const id = "set-" + f.key;
    const current = f.value == null ? "" : String(f.value);
    // An empty box is not "the bare provider prefix" — for a character override
    // it is the whole point: inherit whatever the .env says. So the provider
    // starts on the id being inherited, and read() answers "" until something
    // is actually typed.
    const { provider, model } = splitModel(current || (f.inherited || ""));
    const sel = el("select", { className: "set-input set-model-provider" });
    for (const p of PROVIDERS)
      sel.append(el("option", { value: p.id, textContent: p.label, selected: p.id === provider }));
    const input = el("input", {
      id, className: "set-input set-model-name", type: "text",
      value: "", autocomplete: "off",
      placeholder: f.inherited ? `inherit — ${f.inherited}` : "model id (or click browse)",
    });
    // GGUF only: which file of the repository. The choices are the hub's own
    // listing of whatever repo is typed, so any repository gets its real quants;
    // "" leaves it to GGUF_QUANT.
    const quant = el("select", { className: "set-input set-model-quant",
      title: "which quant of this repository to download" });
    const b = attachBrowse(input, () => sel.value, { custom: "custom: type the full id" },
      { gguf: () => listQuants() });
    // GGUF only: is the file on this machine yet, and how far along is it?
    const dl = el("div", { className: "set-model-download", hidden: true });
    const dlText = el("span", { className: "set-model-download-text" });
    const dlBar = el("progress", { className: "set-model-download-bar", max: 1, value: 0 });
    dl.append(dlBar, dlText);

    function fillQuants(names, keep) {
      quant.replaceChildren(el("option", { value: "", textContent: "default quant" }));
      const all = keep && !names.includes(keep) ? [keep, ...names] : names;
      for (const n of all) quant.append(el("option", { value: n, textContent: n }));
      quant.value = keep || "";
    }
    let asked = "";           // the repo the quant list belongs to
    async function listQuants() {
      const { repo, quant: typed } = splitGguf(input.value);
      if (!repo) {
        b.status.textContent = "type a Hugging Face repo (owner/name or its address) to list its quants";
        return;
      }
      input.value = repo;     // a pasted address or `:quant` settles into the two boxes
      const keep = typed || quant.value;
      asked = repo;
      b.status.textContent = `asking Hugging Face what ${repo} serves…`;
      try {
        await runtimeReady;
        const r = await fetch(apiPath("/api/models/gguf?repo=" + encodeURIComponent(repo)));
        const data = await r.json();
        if (asked !== repo) return;               // a newer repo was typed meanwhile
        const names = data.quants || [];
        fillQuants(names, keep);
        b.status.textContent = data.error
          || `${names.length} quant${names.length === 1 ? "" : "s"} in ${data.repo || repo}`;
        if (names.length && !keep) quant.focus();
        watchDownload();
      } catch (e) {
        b.status.textContent = "couldn't list its quants: " + e;
      }
    }
    // leaving the repo box is asking "what's in it?" — no browse click needed
    input.addEventListener("change", () => {
      if (sel.value === "gguf" && splitGguf(input.value).repo !== asked) listQuants();
    });

    // While a download runs, the row polls its status once a second — the same
    // trade /api/boot makes: this page has no event stream of its own to listen on.
    let watching = null;
    const ACTIVE = new Set(["starting", "downloading", "checking"]);
    function savedId() {
      if (sel.value !== "gguf" || !input.value.trim()) return "";
      const { repo, quant: typed } = splitGguf(input.value.trim().replace(/^gguf\//, ""));
      const q = quant.value || typed;
      return joinModel("gguf", q ? `${repo}:${q}` : repo);
    }
    function paint(snap) {
      dl.hidden = false;
      dl.dataset.state = snap.state;
      dlText.textContent = snap.state === "missing"
        ? "not downloaded yet — saving starts the download"
        : snap.state === "downloaded" ? "downloaded" : snap.detail;
      const sized = snap.state === "downloading" && snap.total_bytes > 0;
      dlBar.hidden = !(sized || snap.state === "starting" || snap.state === "checking");
      if (sized) dlBar.value = snap.done_bytes / snap.total_bytes;
      else dlBar.removeAttribute("value");        // indeterminate while it can't say
    }
    async function watchDownload(model = savedId()) {
      clearTimeout(watching);
      if (!model) { dl.hidden = true; return; }
      try {
        await runtimeReady;
        const r = await fetch(apiPath("/api/models/gguf/download?model=" + encodeURIComponent(model)));
        const snap = await r.json();
        if (model !== savedId()) return;            // the row moved on meanwhile
        paint(snap);
        if (ACTIVE.has(snap.state)) watching = setTimeout(() => watchDownload(model), 1000);
      } catch (_) { /* the server is restarting; the next save or load asks again */ }
    }
    // a different quant is a different file: say whether that one is here
    quant.addEventListener("change", () => watchDownload());
    document.addEventListener("yurios:settings-saved", (e) => {
      const mine = savedId();
      if (mine && (e.detail?.downloads || []).some((d) => d.model === mine)) watchDownload(mine);
    });

    function show(providerId, rest) {
      sel.value = providerId;
      quant.hidden = providerId !== "gguf";
      if (providerId === "gguf") {
        const parts = splitGguf(rest);
        input.value = parts.repo;
        fillQuants([], parts.quant);
      } else {
        input.value = rest;
        fillQuants([], "");
      }
      asked = "";
      dl.hidden = true;
      clearTimeout(watching);
      if (providerId === "gguf" && rest) watchDownload();
    }
    show(provider, current ? model : "");

    // a model id belongs to its provider: a new provider starts on an empty
    // box, and the stale list (and key) for the old one goes with it
    sel.addEventListener("change", () => { show(sel.value, ""); b.hide(); b.clearFix(); b.status.textContent = ""; });
    const combo = el("div", { className: "set-model" },
      el("div", { className: "set-model-row" }, sel, input, quant, b.browse), b.list, dl, b.fix);
    document.addEventListener("mousedown", (e) => { if (!combo.contains(e.target)) b.hide(); });
    return {
      node: combo, status: b.status,
      read: () => {
        if (!input.value.trim()) return "";
        return sel.value === "gguf" ? savedId() : joinModel(sel.value, input.value);
      },
      write: (value) => {
        const parts = splitModel(String(value ?? ""));
        show(parts.provider, parts.model);
        b.hide();
      },
    };
  }

  // the embedding model field: no provider dropdown of its own — the "provider" IS
  // the EMBED_BACKEND select rendered just above it (read live). The id is bare, so
  // read() returns it verbatim. sentence_tf has no server to list, so it hints HF.
  function embedModelField(f) {
    const id = "set-" + f.key;
    const backendId = "set-" + (f.backend_key || "EMBED_BACKEND");
    const input = el("input", {
      id, className: "set-input set-model-name", type: "text",
      value: f.value == null ? "" : String(f.value),
      placeholder: "embedding model", autocomplete: "off",
    });
    const getProvider = () => (document.getElementById(backendId)?.value || "");
    const b = attachBrowse(input, getProvider, {
      sentence_tf: "sentence_tf runs in-process — type a HuggingFace repo id (e.g. BAAI/bge-small-en-v1.5)",
    });
    const combo = el("div", { className: "set-model" },
      el("div", { className: "set-model-row" }, input, b.browse), b.list, b.fix);
    document.addEventListener("mousedown", (e) => { if (!combo.contains(e.target)) b.hide(); });
    return { node: combo, read: () => input.value, status: b.status,
      write: (value) => { input.value = String(value ?? ""); b.hide(); } };
  }

  // ---- OWNER_TOKEN: the field whose value has to reach another device ----
  //
  // Everything here is drawn in JS rather than added to each page's markup:
  // four pages carry the settings <dialog>, and a pairing panel that only one
  // of them had would be the kind of drift this file exists to avoid.
  function pairingPanel(input) {
    const panel = el("div", { className: "set-pair", hidden: true });
    const status = el("p", { className: "set-pair-note" });
    const frame = el("div", { className: "set-pair-frame" });
    const link = el("a", { className: "set-pair-link", target: "_blank",
      rel: "noreferrer" });
    // The token in the clear, HERE and not in the field above: that one stays
    // write-only ("blank keeps what is there"), and filling it would make
    // merely looking at this panel read as an unsaved change. This is the place
    // the secret is handed over, so this is the place it is legible — for the
    // device that cannot use a camera.
    const token = el("code", { className: "set-pair-token" });
    const others = el("div", { className: "set-pair-others" });
    panel.append(status, frame, link, token, others);

    function draw(data, minted) {
      status.classList.toggle("warn", !data.reachable);
      const lines = [];
      if (minted) lines.push("New token — every other session is signed out.");
      if (!data.configured)
        lines.push(data.live ? "No owner token yet. Generate one to pair."
          : "A token is saved, but she is running without one. Restart her, then "
            + "open this again.");
      if (!data.reachable)
        lines.push(`HOST=${data.host || "unset"} is loopback: nothing off this `
          + "machine can reach her. Set HOST to 0.0.0.0, save, and restart, "
          + "then open this again for a code to scan.");
      else if (!data.live && data.configured)
        // The code below is good now and dies with this process (SPEC §11.1), so
        // the restart comes before opening the panel, never before scanning.
        lines.push("She is running on a different token from the one saved in "
          + ".env. If you changed it there, restart her and open this again: "
          + "that restart voids this code and signs out a phone that used it.");
      const links = data.links || [];
      if (data.configured && data.reachable && !links.length)
        lines.push("No address on this machine looks reachable from a phone.");
      if (links.length)
        lines.push("Scan this with the phone's camera: it opens her already signed "
          + "in. It works once, within ten minutes. For another device, close this "
          + "and open it again.");
      status.textContent = lines.join(" ");
      frame.replaceChildren();
      link.textContent = "";
      link.removeAttribute("href");
      token.textContent = data.token || "";
      others.replaceChildren();
      if (data.configured) input.placeholder = "configured — leave blank to keep";
      if (!links.length) { panel.hidden = false; return; }
      const chosen = links[0];
      frame.innerHTML = chosen.qr;                 // server-built <svg>, no markup from us
      link.href = chosen.url;
      link.textContent = chosen.origin;
      if (links.length > 1) {
        others.append(el("span", { className: "set-pair-others-label",
          textContent: "other addresses:" }));
        for (const other of links.slice(1)) {
          const pick = el("button", { type: "button", className: "set-reveal",
            textContent: other.origin });
          pick.addEventListener("click", () => {
            links.splice(links.indexOf(other), 1);
            links.unshift(other);
            draw(data, false);
          });
          others.append(pick);
        }
      }
      panel.hidden = false;
    }

    async function show(minted, data) {
      await runtimeReady;
      status.textContent = "loading…";
      panel.hidden = false;
      try {
        const payload = data || await fetch(apiPath("/api/pairing"))
          .then((r) => r.json());
        draw(payload, minted);
      } catch (e) {
        status.textContent = "couldn't read the pairing state: " + e;
      }
    }

    return { node: panel, show,
      toggle: () => (panel.hidden ? show(false) : (panel.hidden = true)) };
  }

  function ownerTokenExtras(ctl, wrap, say) {
    const pair = pairingPanel(ctl.input);
    const generate = el("button", { type: "button", className: "set-reveal",
      textContent: "generate" });
    const open = el("button", { type: "button", className: "set-reveal",
      textContent: "pair a phone" });
    generate.addEventListener("click", async () => {
      await runtimeReady;
      generate.disabled = true;
      try {
        const r = await fetch(apiPath("/api/pairing/token"), { method: "POST" });
        const data = await r.json();
        if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
        // Written and applied by that one call, so there is nothing for save()
        // to send afterwards — which is why nothing here touches the field.
        await pair.show(true, data);
      } catch (e) {
        say("could not generate a token: " + e);
      } finally {
        generate.disabled = false;
      }
    });
    open.addEventListener("click", () => pair.toggle());
    wrap.append(generate, open);
    return pair.node;
  }

  function control(f) {
    const id = "set-" + f.key;
    if (f.type === "select") {
      const s = el("select", { id, className: "set-input" });
      for (const opt of f.options || [])
        s.append(el("option", { value: opt, textContent: opt, selected: String(f.value) === opt }));
      // keep an unknown current value selectable rather than silently losing it
      if (f.value && !(f.options || []).includes(String(f.value)))
        s.append(el("option", { value: f.value, textContent: f.value + " (current)", selected: true }));
      return { node: s, read: () => s.value,
        write: (value) => {
          const v = String(value ?? "");
          if (![...s.options].some((o) => o.value === v))
            s.append(el("option", { value: v, textContent: v }));
          s.value = v;
        } };
    }
    if (f.type === "bool") {
      const c = el("input", { id, type: "checkbox", className: "set-check", checked: !!f.value });
      return { node: c, read: () => c.checked,
        write: (value) => { c.checked = value === true || String(value) === "true"; } };
    }
    // A closed vocabulary the .env stores as a comma-separated list. A text box
    // over one of these is the field you cannot fill in — MIND_TOOL_ALLOWLIST
    // names tools that exist nowhere but in the source — so the whole
    // vocabulary is on screen with what each name does beside it, and the value
    // is what you ticked. `option_groups` heads each run of options with the
    // one sentence that is true of all of them, which is what keeps the same
    // word ("cheap", "expensive") off fifteen consecutive rows.
    if (f.type === "multi") {
      const chosen = new Set(String(f.value ?? "").split(",")
        .map((s) => s.trim()).filter(Boolean));
      // `f.all` is the token that means "every option, including ones a later
      // build adds" — ticked in full it is what gets saved, so a new hand is
      // not left off a list that was meant to be everything.
      const listedAll = (f.options || []).every((name) => chosen.has(name));
      if (f.all && chosen.has(f.all)) {
        chosen.delete(f.all);
        for (const name of f.options || []) chosen.add(name);
      }
      const detail = f.option_detail || {};
      const box = el("div", { className: "set-multi", id });
      box.setAttribute("role", "group");
      box.setAttribute("aria-label", f.key.toLowerCase());
      const boxes = [];
      let heading = null;
      const add = (name, d = {}) => {
        if (d.group !== heading) {
          heading = d.group;
          box.append(el("p", { className: "set-multi-head" },
            el("span", { className: "set-multi-head-name", textContent: heading || "" }),
            el("span", { className: "set-multi-head-note",
              textContent: (f.option_groups || {})[heading] || "" })));
        }
        const check = el("input", { type: "checkbox", className: "set-check",
          checked: chosen.has(name), id: id + "-" + name });
        boxes.push({ name, check });
        const said = el("span", { className: "set-multi-text" },
          el("span", { className: "set-multi-help", textContent: d.help || "" }));
        // Under the description rather than beside it: three of the expensive
        // hands share one backend, and a right-hand column of repeated notes
        // squeezed every description into three ragged lines.
        if (d.note) said.append(el("span", { className: "set-multi-note", textContent: d.note }));
        const row = el("label", { className: "set-multi-opt", htmlFor: check.id },
          check, el("span", { className: "set-multi-name", textContent: name }), said);
        if (d.note) row.classList.add("is-inert");
        box.append(row);
      };
      for (const name of f.options || []) add(name, detail[name]);
      // A name in the file that this build has never heard of stays on screen
      // and stays ticked: silently dropping it would save the removal of a
      // setting nobody asked to remove.
      for (const name of chosen)
        if (!(f.options || []).includes(name))
          add(name, { group: "unknown", note: "not a name this build knows" });
      return { node: box,
        write: (value) => {
          const want = new Set(String(value ?? "").split(",").map((n) => n.trim()).filter(Boolean));
          const every = f.all && want.has(f.all);
          for (const b of boxes) b.check.checked = every || want.has(b.name);
        },
        read: () => {
          const ticked = boxes.filter((b) => b.check.checked).map((b) => b.name);
          const every = f.options || [];
          // A file that already names every option by hand keeps its words:
          // opening the panel and saving is not a request to rewrite it.
          if (f.all && every.length && every.every((name) => ticked.includes(name))
              && !(listedAll && String(f.value ?? "").trim() !== f.all))
            return f.all;
          return ticked.join(",");
        } };
    }
    const input = el("input", {
      id, className: "set-input",
      type: f.type === "password" ? "password" : (f.type === "number" ? "number" : "text"),
      value: f.type === "password" ? "" : (f.value == null ? "" : f.value),
    });
    if (f.type === "password") {
      input.autocomplete = "new-password";
      input.placeholder = f.configured
        ? "configured — leave blank to keep"
        : "not configured";
      let removeRequested = false;
      const remove = el("button", {
        type: "button", className: "set-reveal", textContent: "remove",
        disabled: !f.configured,
      });
      remove.addEventListener("click", () => {
        removeRequested = true;
        input.value = "";
        input.placeholder = "will be removed on save";
        remove.disabled = true;
      });
      input.addEventListener("input", () => {
        if (input.value) {
          removeRequested = false;
          remove.disabled = false;
          input.placeholder = "replacement owner secret";
        }
      });
      return { node: input, read: () => removeRequested ? null : input.value,
        input, remove };
    }
    if (f.step) input.step = f.step;
    if (f.min != null) input.min = f.min;
    if (f.max != null) input.max = f.max;
    let datalist = null;
    if (f.suggest && f.suggest.length) {
      const listId = id + "-list";
      input.setAttribute("list", listId);
      datalist = el("datalist", { id: listId });
      for (const s of f.suggest) datalist.append(el("option", { value: s }));
    }
    const read = () => (f.type === "number"
      ? (input.value === "" ? "" : Number(input.value))
      : input.value);
    const write = (value) => { input.value = value == null ? "" : String(value); };
    return { node: input, datalist, read, write, input };
  }

  // ---- her own brain: the same controls, tri-stated on "inherit" ----
  // Every control here has a third state the .env panel has no use for: empty,
  // meaning "whatever the house runs". A checkbox cannot say that, so booleans
  // become a three-option select; the numbers and the endpoint say it with a
  // placeholder naming the value they would inherit.
  function brainControl(f) {
    const id = "brain-" + f.key;
    const shown = f.value == null ? "" : String(f.value);
    if (f.type === "model") return modelField({ ...f, key: "brain-" + f.key });
    if (f.type === "bool") {
      const s = el("select", { id, className: "set-input" });
      const inherited = f.inherited ? "on" : "off";
      s.append(el("option", { value: "", textContent: `inherit (${inherited})`,
        selected: shown === "" }));
      s.append(el("option", { value: "true", textContent: "on", selected: shown === "true" }));
      s.append(el("option", { value: "false", textContent: "off", selected: shown === "false" }));
      return { node: s, read: () => s.value,
        write: (value) => { s.value = value == null ? "" : String(value); } };
    }
    if (f.type === "select") {
      // a value the list does not offer (a mix of knobs) is still hers: show it
      const names = (f.options || []).filter(Boolean);
      if (shown && !names.includes(shown)) names.push(shown);
      const s = el("select", { id, className: "set-input" },
        el("option", { value: "", textContent: `inherit (${f.inherited || "default"})` }),
        ...names.map((name) => el("option", { value: name, textContent: name })));
      s.value = shown;
      return { node: s, read: () => s.value,
        write: (value) => { s.value = value == null ? "" : String(value); } };
    }
    const input = el("input", {
      id, className: "set-input", type: f.type === "number" ? "number" : "text",
      value: shown, autocomplete: "off",
      placeholder: f.inherited === "" || f.inherited == null
        ? "inherit" : `inherit — ${f.inherited}`,
    });
    if (f.step) input.step = f.step;
    return { node: input, read: () => input.value.trim(),
      write: (value) => { input.value = value == null ? "" : String(value); } };
  }

  // The row's name: the page's label when the table gives one, with the .env
  // key beside it — still the word in the file and the one `yurios settings`
  // takes — or the bare key where there is none.
  function rowHead(f, bare) {
    const head = el("div", { className: "set-key" });
    if (!f.label) { head.textContent = bare; return head; }
    head.append(el("span", { className: "set-label", textContent: f.label }),
      el("code", { className: "set-env", textContent: f.key }));
    return head;
  }

  const shownValue = (v) => (typeof v === "boolean" ? (v ? "on" : "off")
    : (String(v ?? "") === "" ? "empty" : String(v)));

  // The way back to a value: a note that appears only while the control is off
  // it — "default" under every untouched row would be noise, and under a moved
  // one it is the undo — with a button that puts it back. Live, not drawn once:
  // it follows the control as you type, and the reset is an ordinary edit (a
  // change event), so it is saved, diffed and discarded like any other.
  function backNote(ctl, target, say) {
    if (!ctl.write) return null;
    const note = el("div", { className: "set-default" });
    const reset = el("button", { type: "button", className: "set-reset", textContent: "reset" });
    note.append(el("span", { textContent: say }), reset);
    const update = () => { note.hidden = String(ctl.read() ?? "") === String(target ?? ""); };
    reset.addEventListener("click", (event) => {
      event.preventDefault();
      ctl.write(target);
      ctl.node.dispatchEvent(new Event("change", { bubbles: true }));
      update();
    });
    update();
    return { node: note, update };
  }

  function defaultNote(f, ctl) {
    if (f.default == null || f.type === "password") return null;
    return backNote(ctl, f.default, "changed · default " + shownValue(f.default) + " ·");
  }

  // Something this device may see and not change (SPEC §11.3): why, how to change
  // it anyway, and how to unlock it — with what that costs — where it was met.
  function lockNote(lock, { open = false } = {}) {
    return el("details", { className: "set-lock", open },
      el("summary", { textContent: "Locked on this device: why, and how to unlock it" }),
      el("p", { textContent: lock.why }),
      el("p", {}, el("strong", { textContent: "Change it without unlocking: " }), lock.instead),
      el("p", {}, el("strong", { textContent: "Unlock it for other devices: " }),
        "in a terminal on that computer, run"),
      el("pre", { textContent: (lock.unlock || []).join("\n") }),
      el("p", { className: "set-lock-risk" },
        el("strong", { textContent: "Warning: " }), lock.risk));
  }

  /* One settings form: the rows it has drawn, and what each said when drawn —
   * the baseline save() diffs against, so only what you touched is sent. The
   * dialog builds one, the House settings page builds another; `say` is where a
   * row reports trouble of its own (the pairing button's errors). */
  function createForm(say = () => {}) {
    let rows = [];           // {key, scope, read} — the source of truth for a save
    let initial = {};        // scope:key → value as drawn (the diff baseline)
    const controls = new Map();   // key → its .env control, for write() below
    const track = (scope, key, read) => {
      rows.push({ key, scope, read });
      initial[`${scope}:${key}`] = read();
    };
    // a row with a live note keeps it in step with its control
    const follow = (row, note) => {
      if (!note) return;
      row.append(note.node);
      for (const type of ["input", "change"]) row.addEventListener(type, note.update);
    };

    function brainRow(f) {
      const label = el("label", { className: "set-row" });
      const ctl = brainControl(f);
      const wrap = el("div", { className: "set-ctl" }, ctl.node);
      if (f.type !== "model") label.htmlFor = "brain-" + f.key;
      track("brain", f.key, ctl.read);
      label.dataset.key = f.key;
      label.dataset.type = f.type;
      label.dataset.match = [f.key, f.label || "", f.help || ""].join(" ").toLowerCase();
      label.append(rowHead(f, f.key.replace(/_/g, " ")), wrap);
      if (f.help) label.append(el("div", { className: "set-help", textContent: f.help }));
      if (f.option_detail) {                 // what the level picked here means
        const node = el("div", { className: "set-help" });
        const update = () => {
          node.textContent = f.option_detail[ctl.read() || f.inherited]?.help || "";
        };
        update();
        follow(label, { node, update });
      }
      // hers alone until she gives it back: clearing the override inherits the house
      const inherited = f.type === "bool" ? (f.inherited ? "on" : "off") : shownValue(f.inherited);
      follow(label, backNote(ctl, "", `her own · the house says ${inherited} ·`));
      if (ctl.status) label.append(ctl.status);
      return label;
    }

    function fieldRow(f, { scope = "env" } = {}) {
      // A row is a <label> for its one control — except a vocabulary field,
      // which is a group of controls each with a label of its own. Nesting those
      // inside an outer <label> is invalid HTML, and browsers make it visible: a
      // label with no `for` binds to its FIRST labelable descendant, so clicking
      // "research" would tick "research" and toggle "write_note" with it.
      const label = el(f.type === "multi" || f.locked ? "div" : "label", { className: "set-row" });
      const head = rowHead(f, f.key.toLowerCase());
      const wrap = el("div", { className: "set-ctl" });

      let ctl;
      let pairPanel = null;
      if (f.type === "model" || f.type === "embed_model") {
        ctl = f.type === "embed_model" ? embedModelField(f) : modelField(f);
        wrap.append(ctl.node);
      } else {
        ctl = control(f);
        if (label.tagName === "LABEL") label.htmlFor = "set-" + f.key;   // click-to-focus
        wrap.append(ctl.node);
        if (ctl.datalist) wrap.append(ctl.datalist);
        if (f.type === "password" && ctl.input) {
          const reveal = el("button", { type: "button", className: "set-reveal", textContent: "show" });
          reveal.addEventListener("click", () => {
            const hidden = ctl.input.type === "password";
            ctl.input.type = hidden ? "text" : "password";
            reveal.textContent = hidden ? "hide" : "show";
          });
          wrap.append(reveal);
          wrap.append(ctl.remove);
          if (f.key === "OWNER_TOKEN") pairPanel = ownerTokenExtras(ctl, wrap, say);
        }
      }

      // Out of the save as well as out of reach: one locked row in a save has
      // the server refuse all of it, with every other change in it.
      if (f.locked) {
        for (const part of wrap.querySelectorAll("input, select, textarea, button"))
          part.disabled = true;
      } else {
        track(scope, f.key, ctl.read);
        if (scope === "env") controls.set(f.key, ctl);
      }
      label.dataset.key = f.key;
      // Filter text: the key, the label, the help, and — for a vocabulary
      // field — every name in it, so "selfie" finds the row that lets her take one.
      label.dataset.match = [f.key, f.label || "", f.help || "", ...(f.options || []),
                             ...Object.values(f.option_detail || {})
                               .map((d) => d.help || "")]
        .join(" ").toLowerCase();
      if (f.relevant_if) label.dataset.relevantIf = JSON.stringify(f.relevant_if);
      label.append(head, wrap);
      if (f.help) label.append(el("div", { className: "set-help", textContent: f.help }));
      if (f.locked) {
        label.classList.add("is-locked");
        label.append(lockNote(f.locked));
      } else follow(label, defaultNote(f, ctl));
      if (ctl.status) label.append(ctl.status);
      if (pairPanel) label.append(pairPanel);      // under the field it belongs to
      return label;
    }

    // scope → {key: value} for every row that no longer says what it was drawn with
    function diffs() {
      const out = { brain: {}, env: {} };
      for (const row of rows) {
        out[row.scope] ||= {};
        const now = row.read();
        if (String(now) !== String(initial[`${row.scope}:${row.key}`]))
          out[row.scope][row.key] = now;
      }
      return out;
    }

    // a save landed: what was sent is the new baseline
    function settle(scope, values, keys = Object.keys(values)) {
      for (const k of keys) initial[`${scope}:${k}`] = values[k];
    }

    // Read or fill in a drawn row as if by hand: the edit is unsaved until the
    // page's one save, like any other.
    const read = (key) => controls.get(key)?.read();
    function write(key, value) {
      const ctl = controls.get(key);
      if (!ctl?.write) return;
      ctl.write(value);
      ctl.node.dispatchEvent(new Event("change", { bubbles: true }));
    }

    function reset() { rows = []; initial = {}; controls.clear(); }

    return { brainRow, fieldRow, track, diffs, settle, reset, read, write };
  }

  // Which rows apply under the controls' current values (`relevant_if`): a
  // row's rules name other fields by key and the values under which it means
  // anything. Marked, not hidden — whoever owns the layout decides what an
  // irrelevant row looks like.
  function relevance(root) {
    for (const row of root.querySelectorAll(".set-row[data-relevant-if]")) {
      let rules = {};
      try { rules = JSON.parse(row.dataset.relevantIf || "{}"); } catch (_) {}
      row.dataset.relevant = String(Object.entries(rules).every(([key, allowed]) => {
        const input = document.getElementById("set-" + key);
        const value = input?.type === "checkbox" ? String(input.checked) : String(input?.value ?? "");
        return (allowed || []).map(String).includes(value);
      }));
    }
  }

  // POST the .env half of a diff. Returns the server's answer as it is; the
  // caller settles its own baseline from `written`.
  async function saveEnv(diff) {
    await runtimeReady;
    const r = await fetch(apiPath("/api/settings"), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(diff),
    });
    const res = await r.json();
    if (!r.ok) throw new Error(res.detail || `HTTP ${r.status}`);
    // a GGUF saved just now has started downloading (SPEC §2.4): its picker
    // row is listening, wherever this save came from
    document.dispatchEvent(new CustomEvent("yurios:settings-saved", { detail: res }));
    return res;
  }

  window.YuriOSSettings = Object.freeze({
    createForm, lockNote, relevance, saveEnv, ready: runtimeReady, apiPath,
  });

  // ---- the dialog: the gear in every room ------------------------------------
  const dlg = document.getElementById("settings");
  if (!dlg) return;
  const body = document.getElementById("settings-body");
  const note = document.getElementById("settings-note");
  // A save that waits for a restart offers it right there (the house's own
  // route, SPEC §11.3) — drawn here rather than in each room's markup.
  const restartButton = el("button", { type: "button", className: "settings-restart",
    textContent: "restart YuriOS", hidden: true });
  document.getElementById("settings-save")?.before(restartButton);
  const pathEl = document.getElementById("settings-path");
  const form = createForm((text) => { note.textContent = text; });
  let loaded = false;
  let brain = null;        // the character's own brain panel, if this node has one
  let filterBox = null;    // the header's narrowing box, built on first load

  function brainSection(data) {
    const sec = el("section", { className: "set-group set-group-live" });
    sec.append(el("h3", { className: "set-group-title",
      textContent: `${data.name || "this character"} · her own brain` }));
    const running = data.running
      ? "Saved here, applied to this conversation at once — no restart."
      : "She is not running; these apply the moment she starts.";
    sec.append(el("p", { className: "set-scope-note",
      textContent: `Hers alone. Leave a field empty to inherit the .env below. ${running}` }));
    for (const f of data.fields) sec.append(form.brainRow(f));
    const key = data.effective?.api_key_env;
    if (key && !data.key_configured) {
      sec.append(el("p", { className: "set-scope-warn",
        textContent: `${key} is not set — a hosted model will refuse her calls until it is.` }));
    }
    return sec;
  }

  // The character panel is optional: a build with no registry behind it (the
  // Build #2 desktop app) 404s here, and a node with nothing running answers
  // 503 — both mean "no character to configure", not an error to show.
  async function loadBrain() {
    try {
      const r = await fetch(apiPath("/api/brain"));
      if (!r.ok) return null;
      const data = await r.json();
      return Array.isArray(data?.fields) ? data : null;
    } catch (e) {
      return null;
    }
  }

  // ---- the filter -----------------------------------------------------------
  // Matching is on the key and on the one-line help, because half of what you
  // are looking for you know by description rather than by name: "telegram"
  // finds the credentials, "context" finds CONTEXT_LENGTH and the budgets.
  function applyFilter() {
    const q = (filterBox?.value || "").trim().toLowerCase();
    for (const section of body.querySelectorAll(".set-group")) {
      let shown = 0;
      for (const row of section.querySelectorAll(".set-row")) {
        const active = row.dataset.relevant !== "false";
        const hit = active && (!q || (row.dataset.match || "").includes(q));
        row.hidden = !hit;
        shown += hit ? 1 : 0;
      }
      section.hidden = !shown;
    }
    // …only when there is something to have failed to match: with no groups at
    // all the panel is reporting an error, and "no setting matches that" on top
    // of it would be answering a question nobody asked.
    const groups = [...body.querySelectorAll(".set-group")];
    const empty = q && groups.length && !groups.some((section) => !section.hidden);
    body.querySelector(".set-nomatch")?.toggleAttribute("hidden", !empty);
    const advanced = body.querySelector(".set-advanced");
    if (advanced) {
      advanced.hidden = ![...advanced.querySelectorAll(".set-group")]
        .some((section) => !section.hidden);
      if (q && !advanced.hidden) advanced.open = true;
    }
  }

  function applyRelevance() {
    relevance(body);
    applyFilter();
  }

  function ensureFilter() {
    if (filterBox) return;
    filterBox = el("input", { type: "search", className: "settings-filter",
      placeholder: "filter settings", autocomplete: "off",
      "aria-label": "filter settings" });
    filterBox.addEventListener("input", applyFilter);
    pathEl.parentElement.insertBefore(filterBox, pathEl.nextSibling);
  }

  async function load() {
    await runtimeReady;
    // The two panels are fetched together and fail apart: the .env editor lives
    // in her runtime and answers nothing while she is parked, which must not
    // take the character panel — the very screen you would fix that from — down
    // with it.
    const [settings, brainData] = await Promise.all([
      fetch(apiPath("/api/settings")).then((r) => r.json()).catch((e) => ({ error: e })),
      loadBrain(),
    ]);
    pathEl.textContent = settings.env_path || "";
    body.textContent = "";
    form.reset();
    brain = brainData;
    if (brain) {
      body.append(brainSection(brain));
      body.append(el("p", { className: "set-scope-note set-scope-house",
        textContent: "Everything below is stored in the house's .env and applies "
          + "after restart. Character channel credentials use her own named key." }));
    }
    if (Array.isArray(settings.groups)) {
      const ordinary = settings.groups.filter((g) => !g.advanced);
      const advancedGroups = settings.groups.filter((g) => g.advanced);
      const appendGroup = (parent, g) => {
        const sec = el("section", { className: "set-group" });
        sec.append(el("h3", { className: "set-group-title", textContent: g.group }));
        for (const f of g.fields) sec.append(form.fieldRow(f));
        parent.append(sec);
      };
      for (const g of ordinary) appendGroup(body, g);
      if (advancedGroups.length) {
        const count = advancedGroups.reduce((n, g) => n + g.fields.length, 0);
        const advanced = el("details", { className: "set-advanced" });
        advanced.append(el("summary", { className: "set-advanced-title",
          textContent: `Advanced settings · ${count}` }));
        for (const g of advancedGroups) appendGroup(advanced, g);
        body.append(advanced);
      }
    } else {
      body.append(el("p", { className: "settings-loading",
        textContent: "couldn't load the .env panel: "
          + (settings.error || settings.detail || "unavailable") }));
    }
    body.append(el("p", { className: "settings-loading set-nomatch", hidden: true,
      textContent: "no setting matches that" }));
    ensureFilter();
    applyRelevance();       // also reapplies a filter left in the box
    loaded = true;
  }

  // Her fields go to her registry record and take effect on the running
  // conversation; the .env fields go to the file and wait for a restart. Both
  // are sent, and the note says which of the two things happened.
  async function saveBrain(diff) {
    const r = await fetch(apiPath("/api/brain"), {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(diff),
    });
    const res = await r.json();
    if (!r.ok) throw new Error(res.detail || `HTTP ${r.status}`);
    form.settle("brain", diff);
    const applied = res.applied || [];
    if (applied.includes("chat_model"))
      return `${brainName()} is now speaking through ${res.effective.chat_model}`;
    return `${applied.length ? "applied" : "saved"} ${brainName()}'s settings`;
  }

  const brainName = () => (brain && brain.name) || "she";

  async function saveDialogEnv(diff) {
    const res = await saveEnv(diff);
    const n = (res.written || []).length;
    form.settle("env", diff, res.written || []);
    return { restart: !!res.restart_required,
             text: res.restart_required
               ? `${n} .env setting${n === 1 ? "" : "s"} saved — restart to apply`
               : "saved" };
  }

  // The house, asked directly (not through her runtime's path): whether the
  // supervisor would start it again, and which boot this is.
  async function houseState() {
    try {
      const r = await fetch("/api/house", { cache: "no-store", signal: AbortSignal.timeout?.(5000) });
      return r.ok ? await r.json() : null;
    } catch (_) { return null; }
  }

  async function offerRestart() {
    const house = await houseState();
    if (house?.restartable) { restartButton.hidden = false; restartButton.disabled = false; return; }
    // nothing would start it again (or no house to ask): say how, once
    note.textContent += house?.why_not ? ` — ${house.why_not}` : " — restart YuriOS yourself";
  }

  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function restartHouse() {
    restartButton.disabled = true;
    const before = (await houseState())?.boot_id;
    if (!before) {
      note.textContent = "Couldn’t reach YuriOS. Check your connection and try again.";
      restartButton.disabled = false;
      return;
    }
    try {
      const r = await fetch("/api/house/restart", { method: "POST" });
      if (!r.ok) {
        const res = await r.json().catch(() => ({}));
        throw new Error(res.detail || `HTTP ${r.status}`);
      }
    } catch (e) {
      note.textContent = "restart refused: " + (e.message || e);
      restartButton.disabled = false;
      return;
    }
    await waitForHouse(before);
  }

  async function waitForHouse(before) {
    note.textContent = "restarting YuriOS — this page reloads when it is back…";
    // a new boot, not just an open port: the old server answers while it stops
    const started = Date.now();
    while (Date.now() - started < 180_000) {
      await pause(1000);
      const house = await houseState();
      if (house?.boot_id && house.boot_id !== before) { location.reload(); return; }
    }
    note.textContent = "YuriOS is taking longer than expected. Keep waiting or open it again "
      + "on the computer where it’s installed. ";
    const wait = el("button", { type: "button", className: "settings-restart", textContent: "Keep waiting" });
    wait.addEventListener("click", () => waitForHouse(before));
    note.append(wait);
  }
  restartButton.addEventListener("click", restartHouse);

  async function save() {
    await runtimeReady;
    restartButton.hidden = true;
    const diffs = form.diffs();
    const changedBrain = Object.keys(diffs.brain).length;
    const changedEnv = Object.keys(diffs.env).length;
    if (!changedBrain && !changedEnv) { note.textContent = "no changes"; return; }
    note.textContent = "saving…";
    note.classList.remove("restart");
    const said = [];
    let restart = false;
    try {
      if (changedBrain) said.push(await saveBrain(diffs.brain));
      if (changedEnv) {
        const res = await saveDialogEnv(diffs.env);
        restart = res.restart;
        said.push(res.text);
      }
      note.textContent = said.join(" · ");
      note.classList.toggle("restart", restart);
      if (restart) await offerRestart();
    } catch (e) {
      note.textContent = "save failed: " + e;
    }
  }

  document.getElementById("settings-open").addEventListener("click", async () => {
    // Reloaded on every open once a character panel is in play: what it reports
    // — which model she is actually on, whether she is running — is live state,
    // and a stale panel about a running companion is worse than a lost draft.
    if (!loaded || brain) await load();
    note.textContent = "";
    note.classList.remove("restart");
    restartButton.hidden = true;
    dlg.showModal();
  });
  document.getElementById("settings-close").addEventListener("click", () => dlg.close());
  document.getElementById("settings-save").addEventListener("click", save);
  body.addEventListener("change", applyRelevance);
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });  // click backdrop
})();
