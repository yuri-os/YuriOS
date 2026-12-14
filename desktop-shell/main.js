/**
 * The Windows frame for desktop mode (SPEC §6.5) — the half WSL can't draw.
 *
 * `python -m yurios.world --window` gives her a frameless, transparent,
 * always-on-top window through pywebview. That works on Linux and macOS, where
 * the launcher and the compositor are on the same machine. Under WSL they are
 * not: the process is in the VM and the desktop belongs to Windows, so the
 * launcher can only ask Windows to open something — and a browser window, even
 * in --app mode, cannot be transparent or frameless. She ends up in a titled box.
 *
 * This is that missing window, and nothing more: an Electron shell pointed at
 * the SAME page the server already serves. No renderer of its own, no second
 * copy of the app, no state — the page is still web/index.html at `?desktop=1`,
 * the brain is still the one in WSL. Electron is here purely because Chromium on
 * Win32 will composite a per-pixel-alpha window and a browser tab will not.
 *
 * It is launched for you: world/window.py finds this folder's electron.exe and
 * hands the window to it, falling back to the Edge window when it isn't
 * installed. Run it by hand if you like — see README.md.
 */
const { app, BrowserWindow, Notification, globalShortcut, net, shell } = require('electron');
const { allowInsecureOriginForMic, guardWindow, isLocalOrPrivateOrigin, roomURL } = require('./security.cjs');
const { EventStreamParser, feedFor } = require('./notifications.cjs');

const DEFAULT_URL = 'http://127.0.0.1:8768/?desktop=1';
const PASS_THROUGH_HOTKEY = 'Control+Alt+Y';
const NOTIFY_RETRY_MS = 5000;

/** `--name=value`, else the environment, else the built-in default. */
function argOf(name, fallback) {
  const hit = process.argv.find(a => a.startsWith(`--${name}=`));
  return hit === undefined ? fallback : hit.slice(name.length + 3);
}

const url = argOf('url', process.env.YURI_URL || DEFAULT_URL);
roomURL(url);                  // refuse file:, javascript: and embedded credentials
// The owner token, when the house has one (SPEC §11.1). The launcher hands it over
// in the environment so it is in no command line and no log line (SPEC §11.7), and
// it is taken out of the environment at once so nothing this shell starts inherits it.
// Never transmit the owner token over plaintext HTTP to a non-local/public host (MED-15).
const rawOwnerToken = process.env.YURI_OWNER_TOKEN || '';
delete process.env.YURI_OWNER_TOKEN;
const ownerToken = rawOwnerToken && isLocalOrPrivateOrigin(url) ? rawOwnerToken : '';
const width = Number(argOf('width', process.env.WINDOW_WIDTH || 360));
const height = Number(argOf('height', process.env.WINDOW_HEIGHT || 640));
const onTop = String(argOf('on-top', process.env.WINDOW_ON_TOP || 'true'))
  .toLowerCase() !== 'false';
const devTools = process.argv.includes('--dev');
let passingThrough = process.argv.includes('--click-through');

// Desktop mode hides the enter gate (web/js/main.js), so nothing clicks before
// she speaks — without this her greeting is swallowed by the autoplay policy.
app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required');

// Her ears are a getUserMedia stream, and Chromium hands those only to secure
// contexts. `localhost` is exempt by fiat; the WSL VM's address is not, and that
// is exactly the URL the launcher falls back to when Windows can't reach
// loopback — so name the origin explicitly (local/private HTTP only, MED-15).
try {
  if (allowInsecureOriginForMic(url)) {
    app.commandLine.appendSwitch(
      'unsafely-treat-insecure-origin-as-secure', new URL(url).origin);
  }
} catch { /* a malformed --url will fail louder at load time */ }

// A second instance would open a second her over the first.
if (!app.requestSingleInstanceLock()) {
  app.quit();
}

function createWindow() {
  const win = new BrowserWindow({
    title: 'yuri',
    width, height,
    frame: false,               // no title bar, no border — just her
    transparent: true,          // the point of this program (the stage clears to alpha 0)
    hasShadow: false,           // a drop shadow on a cut-out is a grey rectangle
    backgroundColor: '#00000000',
    resizable: true,
    alwaysOnTop: onTop,
    webPreferences: {
      contextIsolation: true,   // she is a web page here, not a privileged app
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,   // she keeps swaying when she isn't focused
    },
  });
  // 'screen-saver' keeps her over full-screen windows too; plain alwaysOnTop
  // loses to them, which is where a pet is most missed.
  if (onTop) win.setAlwaysOnTop(true, 'screen-saver');

  guardWindow(win, url);

  // The page already marks its drag surface for pywebview (index.html adds
  // .pywebview-drag-region to #scene in desktop mode) — teach Electron the same
  // class, and keep the controls clickable inside it.
  win.webContents.on('dom-ready', () => {
    win.webContents.insertCSS(`
      .pywebview-drag-region { -webkit-app-region: drag; }
      .controls, .controls *, .caption, #text, button, input, select, textarea,
      a, .settings, .settings * { -webkit-app-region: no-drag; }
    `);
  });

  // Authenticate via POST /api/auth/session + session.cookies.set rather than
  // putting the reusable owner token into a navigation URL or browser history (MED-15).
  let sessionReady = !ownerToken;
  const ensureSession = async () => {
    if (sessionReady || !ownerToken) return true;
    const parsed = new URL(url);
    const resp = await net.fetch(`${parsed.origin}/api/auth/session`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: ownerToken }),
    });
    if (!resp.ok) throw new Error(`auth HTTP ${resp.status}`);
    const setCookie = resp.headers.get('set-cookie') || '';
    const match = /(?:^|;\s*)yurios_owner=([^;\s]+)/.exec(setCookie);
    if (match) {
      await win.webContents.session.cookies.set({
        url: parsed.origin,
        name: 'yurios_owner',
        value: match[1],
        path: '/',
        httpOnly: true,
        secure: parsed.protocol === 'https:',
        sameSite: 'lax',
      });
    }
    sessionReady = true;
    return true;
  };
  const load = async () => {
    try {
      await ensureSession();
      await win.loadURL(url);
    } catch (err) {
      console.log(`[shell] ${url} not answering yet (${err?.message || err}); retrying…`);
      setTimeout(load, 2000);
    }
  };
  win.webContents.on('did-fail-load', (_e, code, desc, _u, isMainFrame) => {
    if (!isMainFrame) return;
    console.log(`[shell] ${url} not answering yet (${desc || code}); retrying…`);
    setTimeout(load, 2000);
  });

  if (passingThrough) win.setIgnoreMouseEvents(true, { forward: true });
  if (devTools) win.webContents.openDevTools({ mode: 'detach' });

  win.on('closed', () => app.quit());
  load();
  return win;
}

/**
 * Her reach-outs, on the desktop (SPEC §18.4).
 *
 * The mind decides, on its own, to say something first. If no page is open and
 * no Telegram bot is configured, that line has nowhere to go — it is filed in
 * her inbox and waits, which is better than the nothing it used to be, but a
 * companion who only reaches you when you happen to check is not reaching you.
 * This is the doorbell.
 *
 * It reads `/api/notifications`, NOT `/api/events`. Attaching to the event
 * stream posts a `user_present` signal, and this shell is attached for as long
 * as it is running: she would read a tray icon as company, and Gate 2 would
 * suppress the very reach-outs this exists to deliver. The notification stream
 * signals nothing.
 *
 * A 404 means notifications are off server-side (NOTIFY_ENABLED) — stop asking.
 * Anything else is the server still waking up, so keep retrying: the shell is
 * routinely launched before the voice stack has finished loading.
 *
 * The stream is read with the main process's own fetch, not an EventSource: this
 * runs outside the page, so it has none of the window's cookies, and a house
 * with an owner token answers it only with the token as a bearer header.
 */
function watchNotifications(win, base) {
  let stopped = false;
  let controller = null;
  // This shell floats one body, so it hears one character — every other runtime
  // in the house falls back to notify-send on its own, because its NotifyChannel
  // sees no shell attached.
  const feed = new URL(feedFor(base), base).href;
  const headers = { Accept: 'text/event-stream' };
  if (ownerToken) headers.Authorization = `Bearer ${ownerToken}`;

  const notify = (data) => {
    let payload;
    try { payload = JSON.parse(data); } catch { return; }
    if (payload.type !== 'notify') return;
    if (!Notification.isSupported()) return;
    const note = new Notification({ title: payload.title, body: payload.body });
    // Clicking it should land you in the room she said it from — which is the
    // whole difference between a notification and an alert.
    note.on('click', () => {
      if (win && !win.isDestroyed()) { win.show(); win.focus(); return; }
      // No window left to raise (she was closed but the shell is still up):
      // open her room in the browser rather than swallowing the click.
      const room = payload.character
        ? new URL(`/characters/${encodeURIComponent(payload.character)}/sanctuary/`, base).href
        : base;
      shell.openExternal(room);
    });
    note.show();
  };

  const open = async () => {
    if (stopped) return;
    controller = new AbortController();
    try {
      const response = await net.fetch(feed, { headers, signal: controller.signal });
      if (response.status === 404) {
        console.log('[shell] notifications are off on the server');
        return;
      }
      if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
      const parser = new EventStreamParser();
      const decoder = new TextDecoder();
      for await (const chunk of response.body) {
        for (const data of parser.push(decoder.decode(chunk, { stream: true }))) notify(data);
      }
    } catch { /* not up yet, restarted, or stopped: the retry below decides */ }
    if (!stopped) setTimeout(open, NOTIFY_RETRY_MS);
  };
  open();
  return () => { stopped = true; if (controller) controller.abort(); };
}

app.whenReady().then(() => {
  const win = createWindow();
  const stopNotifications = watchNotifications(win, url);
  app.on('will-quit', stopNotifications);

  // Click-through: she stays on screen but the mouse goes to whatever is behind
  // her. There is no frame to click when it's on, so the toggle has to be global.
  globalShortcut.register(PASS_THROUGH_HOTKEY, () => {
    passingThrough = !passingThrough;
    win.setIgnoreMouseEvents(passingThrough, { forward: true });
    console.log(`[shell] click-through ${passingThrough ? 'on' : 'off'}`);
  });

  console.log(`[shell] ${url}`);
  console.log(`[shell] drag her to move · ${PASS_THROUGH_HOTKEY} toggles click-through`);
});

app.on('will-quit', () => globalShortcut.unregisterAll());
app.on('window-all-closed', () => app.quit());
