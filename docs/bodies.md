# Bodies

She has two bodies and two places to put them: a **VRM** 3D body that lives in a World — a 3D
place she walks around in, Skyreach by default — and a **Live2D** body as a lighter
second option. Either one can also float on your desktop in a frameless transparent window. There is also a **text room** with no body at all,
for when a GPU isn't what you have.

Every character carries all three, and the switchboard offers all three on her card:

| Way in | URL | Costs you |
|---|---|---|
| Her World (VRM) | `/characters/<id>/sanctuary/` | a GPU: the World and every body in it |
| Live2D | `/characters/<id>/live2d` | a 2D rig, no 3D scene |
| Text room | `/characters/<id>/text/` | nothing — no WebGL, no model download |

It's the same runtime behind all three: the same event bus, the same voice socket, the same
memory. Open whichever one the machine in front of you can afford.

All of it is driven from Python. The body is a puppet and the brain holds the strings: expression,
gaze, posture, visemes and weather are typed `avatar` events on the one event bus
([API](api.md#the-event-bus)), so a frontend is a thin view and never a second brain.

## The VRM body (default)

A full 3D body with visemes (real lip-sync from the audio the TTS produced), expressions, gaze,
blinking and idle motion. In a browser tab you meet it in her World (below); the page with her body
alone, `/characters/<id>/sanctuary/?desktop=1`, is the one the desktop window floats.

Her model is `web/models/avatar.vrm` with an idle animation at `web/models/idle.vrma`. To use a
different VRM, replace those files. Any VRM 0.x/1.0 model loads; expression presets are mapped by
name, and a rig missing a given blendshape degrades quietly rather than breaking.

Rebuild the frontend after changing anything under `web/`:

```bash
cd web && npm ci && npm run build
```

## Her home

`http://localhost:8768/characters/<id>/sanctuary/` opens the World she lives in
(`/worlds/<wid>/?resident=<id>`). If she lives nowhere yet, opening it moves her into **Skyreach**
first — an open pavilion on a highland terrace above a lake, with a fire pit and a trail down to the
shore. She gets a Skyreach nobody lives in if there is one, or a new one: the first is called
"Skyreach", a later one is named for her ("Mika's Skyreach"). A new one is not
started for you; the world page's **Start & Enter** button starts it.

The **Lakeside Cottage**, a log cabin in the woods, was the default before. A character who lives in
one stays there, and you can still make one in the Create World wizard.

To put her somewhere else, use **Move** in her drawer on the switchboard and pick any World,
including one you made in the Create World wizard. That choice stands. If you choose **None**,
she moves out, and she moves into a Skyreach again the next time you open her.

The cat lives in her World too, in its first home. It finds its own places there: in front of the
stove, on the rug, under a window, and up on the sofa or the bed. It walks round the furniture to
get to them and jumps up. It sleeps a lot, is liveliest at dawn and dusk, watches the window when
it rains, and comes over to whoever has just walked in. It's unnamed on purpose — naming it is
yours.

If no World can be made for her (the engine's files are missing), the link opens her text room
instead.

The procedural room above the Sprawl that the sanctuary used to be — lamp, rain on the window,
neon city behind the glass — was retired on 2026-12-08. It is still her lore if her card says so,
but her World is where she is.

### Performance

Cost is a first-class constraint, because this GPU is usually also holding her language model —
and on a phone it's holding the browser too. The world page has its own **Quality** menu (Auto by
default, down to Low for phones), and Auto steps the tier on the frames it measures.

The desktop window's body page picks one of three resolution tiers for you — `full`, `low` (a
window under 900 px, or a large touch display) or `phone` (a touch screen whose short side is
900 px or less) — and `?fx=full|low|phone` forces one. Whatever the tier, it also watches its own
frame clock and hands back render resolution until the frame fits.

`RAIN_INTENSITY` (0..1) sets the rain the desktop window plays as sound, and is 0 — no rain —
unless you set it. She can't change it; you can. In a World, the weather is the World's.

## Live2D

A second, much lighter body at `http://localhost:8768/live2d/` (or
`/characters/<id>/live2d`). It carries the same chat column, rides the same `/api/events` bus and
the same `/ws/voice` audio socket. The Live2D body realises expressions only — it's a guest, not a
second fully-driven puppet.

### Fetching the runtime

The Cubism Core runtime and the rigs are third-party and are **not** in this repo (proprietary
Cubism Core, plus rig licensing). You don't have to fetch them yourself: the first time a Live2D
room opens on a house without them, the house downloads the runtime and the default Hiyori rig
(about 46 MB, from Live2D's own CDN) into `web/live2d/vendor/`, the stage says so while it
works, and she appears when it lands. Her voice and the chat column work meanwhile. If the fetch
fails, the stage says why and offers **Try again**.

To fetch ahead of time, or to add the other rigs below, run the same fetcher from a shell:

```bash
python scripts/fetch_live2d.py                                  # runtime + every rig
python scripts/fetch_live2d.py --model-zip /path/to/hiyori_free_zh.zip
```

`--model-zip` (or `--airi /path/to/airi`, for a local AIRI checkout) installs Hiyori from an
archive you already have instead of downloading it. The runtime is checked against pinned
SHA-256s either way. Cubism Core is Live2D-proprietary (free under ¥10M JPY annual revenue);
Hiyori and the other rigs are Live2D Free Material.

### Choosing a rig

`AVATAR_MODEL` in `.env` (or a character's `body.model` binding) picks the rig:

| Key | Rig |
|---|---|
| `hiyori` *(default)* | Hiyori Free — the rig the expression presets were tuned on |
| `miara` | ♀ full-body, Cubism 4 — the safest of the modern rigs |
| `kei`, `ren` | ♀ Cubism 5 / 5.3 rigs — need a current Cubism Core |
| `haru`, `mao`, `natori` | Cubism SDK samples |
| `mark`, `rice`, `wanko` | minimal rigs — lip-sync only |

A typo or an unfetched rig falls back to the default body, never a blank stage.
`GET /api/config` reports which rig is actually being served and which ones are installed.

## The text room — no body

`http://localhost:8768/characters/<id>/text/` (or just `/text/` on a single-character node) — a
full-screen transcript, a composer and the mic. No WebGL context is created, no VRM is
downloaded, and none of the room's code is even in the page's bundle.

Use it when the 3D room is the wrong trade: an integrated GPU, a phone on a train, a remote or
headless session, a screen reader, or a machine whose whole GPU you'd rather leave to the model.

She knows the difference. While only text rooms, Telegram or the terminal are talking to her,
her prompt says no screen is showing her body right now and she is reaching you as text; the
moment her World, her body page or a Live2D page opens, it says her body is on screen. A companion written to
live in your phone is never told her eyes are blinking on a page nobody has open.

What you keep:

- her words, with history, timestamps, selfies and the "she spoke first" marking;
- her **voice**, and yours — TTS playback, the mic, barge-in, all unchanged;
- the **inner life** tab (journal, goals, queued self-edits), the **gallery** tab (every picture
  her camera has made, paged, each one ratable out of ten) and the `.env` settings panel;
- the context gauge and the first-audio latency readout;
- the [mute-her-voice switch](voice.md#muting-her), which starts **muted** here as on every
  other page.

Telegram forwarding is configured with `TELEGRAM_SEND_NON_TELEGRAM`; see
[Channels → Cross-chat forwarding](channels.md#cross-chat-forwarding).

What you lose: the body and the room, and with them everything addressed to them — `expression`,
`gaze`, `bone`, `mouth`, and the `rain` ambience. She still emits all of it; this page
just has nothing to draw or play it on.

The links in the sub-bar go to her other two rooms, and the tab is titled `<her name> / Text` so
it's tellable apart from `<her name> / Sanctuary` when both are open.

## Desktop mode

Set the room aside and float just her on your screen, in a frameless, transparent, always-on-top
native window:

```bash
./install.sh --desktop             # pywebview + Qt — NOT in [all]; pip: -e ".[desktop]"
python -m yurios.world --window
python -m yurios.world --window --body live2d    # overrides DESKTOP_BODY
```

![Desktop mode](img/desktop-mode.png)

Same server, same page, no browser. What `--window` *means* is the page's decision: the body page
builds no room around her (the desktop is the room), the renderer clears to alpha 0, a
neutral light rig replaces the lamp, and the camera frames the full body. Both sockets, every
avatar command, the tools and her ambient life are unchanged. `rain` arrives as sound only.

| Knob | Default | |
|---|---|---|
| `DESKTOP_BODY` | `vrm` | which body floats: `vrm` or `live2d` |
| `WINDOW_WIDTH` / `WINDOW_HEIGHT` | 360 / 640 | portrait suits a standing VRM body |
| `WINDOW_ON_TOP` | `true` | |
| `WINDOW_GUI` | *(auto)* | `""` auto (prefers Qt/Chromium when installed) · `qt` · `gtk` |

Leave `WINDOW_GUI` on auto if you can. WebKitGTK caps `requestAnimationFrame` at ~30 fps on the
reference rig, which visibly judders her idle sway; QtWebEngine (Chromium) holds 60 and is
crisper.

### If the desktop window is unavailable

When no window can open, the tray menu greys out the character rows and adds a line saying why.
Clicking that line opens this section. The line will say one of these:

- **"The desktop window isn't installed"**: a checkout installed without it. The window is
  pywebview and Qt's web engine, about 800 MB, plus the system libraries Qt draws with. Run
  `./install.sh --desktop` to add all of it, then click her row again. You don't need to restart.
- **"This build of YuriOS has no desktop window"**: a packaged build that left it out. Nothing can
  be added to a packaged build, so use a build that carries it. The Linux AppImage does.
- **"The desktop window needs Microsoft's WebView2 runtime, which isn't installed"**: some Windows
  10 computers don't have it. Choose **Download WebView2** on
  [Microsoft's page](https://developer.microsoft.com/microsoft-edge/webview2/consumer/), install it,
  then click her row again. You don't need to restart.
- **"The house has no graphical session to open a window on"**: she was started where there is no
  screen, such as over SSH, from a service, or on a server. Start her from your desktop session,
  for example from the applications menu, and the window can open.

Her room in the browser works in every case. Open it from **Open the switchboard** in the same
menu.

### If the window opens but her body doesn't

Her body is drawn with WebGL. When the display offers none, the window opens with its controls
and a note where she would be: "Her body can't be drawn here". She hears, talks and answers as
usual. Only the drawing is missing.

The usual cause is a virtual machine without 3D acceleration. Its only renderer is Mesa's software
one (`llvmpipe`), and the window's web engine refuses WebGL on it. In virt-manager, shut the VM
down, then set **Video** to *Virtio* with **3D acceleration** ticked and set **Display Spice** to
*OpenGL* with **Listen type** *None*. On real hardware, the cause is a graphics driver that isn't
working; `glxinfo -B` should name your GPU, not `llvmpipe`.

### WSL

Under WSL the window has to be drawn by Windows, not by the VM — the launcher runs inside the VM,
and the desktop belongs to Windows. All it can ask Windows for is a browser window, and a browser
window (even Edge in `--app` mode) is opaque and titled.

The fix is a ~120-line Electron shell over the *same page*. Install it once, **from Windows**
(not from WSL — it fetches a Windows binary):

```powershell
cd C:\path\to\YuriOS\desktop-shell
npm.cmd install
```

Then `python -m yurios.world --window` in WSL finds `electron.exe`, works out an address Windows
can reach her on, and she floats on the wallpaper. Skip it and you still get a window — an
app-mode Edge one, opaque and titled.

`Ctrl+Alt+Y` toggles click-through. Drag her by grabbing her — the page marks its own drag
region. There's no frame to close, so use the taskbar entry or stop the launcher in WSL. Full
detail and the manual flags are in [`desktop-shell/README.md`](../desktop-shell/README.md).

## The enter gesture

The browser page gates on one click (**Enter**; **Start & Enter** on a World that isn't running) before connecting its sockets, so the
`AudioContext` is user-activated and her greeting is actually audible. While she wakes, a **boot
board** shows the startup log — each service pending → loading → ready/failed/skipped, with
timings. Desktop mode auto-enters but still resumes a suspended audio context on the first click,
so the worst case is a quiet greeting, never a dead one.

The mic is a second, separate permission: click **start listening** (bottom-left) to hand the page
your microphone. Voice won't work until you do.

## The chrome

The character board, both bodies and the shared settings panel wear one design system — Inter for
prose, IBM Plex Mono for small uppercase labels, 1px rules on green-black, an acid-lime accent,
and mint/amber/red for live/near/failed. Entering a character shouldn't feel like leaving the app.

The chrome floats over the room and recedes: a topbar and a column at the edges, translucent,
never a frame around her. The camera is fixed and cinematic with subtle mouse parallax — a place,
not an asset inspector.
