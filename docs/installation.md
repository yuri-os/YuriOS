# Installation

YuriOS runs on Linux, macOS, and Windows (natively from its installer, or from a checkout through
WSL). The base install includes
sentence-transformers so local memory works without an embedding server. It pulls Torch but no
CUDA is required. A fresh house waits for a model choice. **Chat only** saves
conversations without fetching memory weights. Memory and voice have separate
permissions under **House settings → Overview → Privacy and background activity**.
Review each companion there after an upgrade or restore. A missing GGUF needs
an explicit download unless YuriOS was interrupted during an approved transfer.
The camera and desktop backends are optional.

## The script

```bash
cd YuriOS
./install.sh
# Open the dashboard from the tray or use the link printed by this command
yurios pair --url http://localhost:8768
```

Pair in a private terminal. The owner token it shows grants access to the whole installation, and so
does the link or QR code until it is used, or for ten minutes. New installations generate a token automatically. Upgrades preserve existing
settings. See [Local access](security.md#local-access) for shared computers.

On Windows, run `install.bat` instead. It sets up WSL and Ubuntu, then runs this script inside
them (see [Windows](#windows)).

With no options this installs her body, local memory, MCP tools and real voice (faster-whisper ears,
the kokoro voice, silero turn-taking), then starts YuriOS as a background daemon. On a fresh install,
its model setting is `NONE`: it makes no LLM connection until you choose one. The first page you
open — the switchboard, a room or the text client — asks for it: a recommended GGUF, any Hugging
Face GGUF repository, or a model on LM Studio, Ollama, OpenRouter or another OpenAI-compatible
server, with its address and key. It checks the connection, waits out a GGUF download, restarts
YuriOS and reloads onto her. `yurios configure` followed by `yurios restart` does the same from a
terminal. Reruns preserve the existing `.env` and its model choice.
A detected working NVIDIA driver preselects CUDA; otherwise the CPU-only Torch wheel is used.
Nothing needs a cloud key.

The installer links `~/.local/bin/yurios` to this installation's isolated virtual
environment. You do not need to activate `.venv`; open a new terminal if
`~/.local/bin` was not already on your `PATH`.

The script installs system packages, [`uv`](https://docs.astral.sh/uv/), Node, the venv, her
Vault and the web build — and finishes by running the doctor, which should come back with nothing
to do.

### Which way to run her model

Her language model can run inside YuriOS (a `gguf/` model, through its own llama.cpp) or on a
server beside it. Which is best depends on the machine, and the installer's closing lines say which
it found:

| Your machine | Best way | Also works |
|---|---|---|
| Linux with an NVIDIA card | inside YuriOS: the installer puts in a GPU (Vulkan) build of llama.cpp | LM Studio, Ollama |
| Windows (the installer) with an NVIDIA card | inside YuriOS: the installer carries a GPU (Vulkan) build of llama.cpp | LM Studio, Ollama |
| Windows (the installer) with an AMD or Intel GPU | **LM Studio**, which uses any GPU | Ollama on the cards it supports |
| Windows (WSL), any GPU | **LM Studio** on Windows: the installer offers to connect it | Ollama inside WSL on an NVIDIA card |
| Linux with an AMD GPU: a Radeon, or a Ryzen AI Max (Strix Halo) | **LM Studio**, on its Vulkan or ROCm runtime | Ollama on the Radeon cards its ROCm build supports; llama.cpp's own `llama-server` |
| Mac with Apple silicon | inside YuriOS: llama.cpp is built with Metal | LM Studio, Ollama |
| No usable GPU | a hosted model on OpenRouter | a small GGUF on the CPU |

Inside YuriOS, a model runs on the CPU wherever the table doesn't say GPU. That works, but her
prompts are 7–14k tokens, and a CPU reads them slowly. `yurios status` (`Runs on`) and the room's
model readout flag it when a GPU sits unused. Any of these servers is one choice on the first page:
LM Studio, Ollama, OpenRouter, or any OpenAI-compatible server (`llama-server`, vLLM, KoboldCpp…),
given its address. [Models & connections](models.md) covers each of them.

Her local camera is a separate question: it needs an NVIDIA card or Apple silicon (see
[Selfies → Local SDXL](selfies.md#local-sdxl-diffusers)).

## The tray icon

The daemon publishes a tray icon (`TRAY_ENABLED`, on by default): one mark in the corner, a tooltip
naming who is waiting, and a right-click menu with a row per character that opens her room. It reads
the daemon in-process, so — unlike a window or an open page — it never counts as you being in the
room, and she keeps reaching out normally while it sits there.

On most desktops (KDE, XFCE, Cinnamon, MATE, Budgie) that is all there is to it — they host a tray
already, and the icon appears when the daemon starts.

**GNOME removed the system tray in 2017.** Without a shell extension there is nothing on the session
bus to draw an icon into: it is published, every call succeeds, and nothing appears. So on GNOME the
installer *asks*, and the default is **no** — installing a shell extension changes your desktop
rather than this project's directory, and it cannot take effect without a logout:

```
==> Install the GNOME tray host?
    Install the tray host? [y/N]:
```

Say yes and it installs `gnome-shell-extension-appindicator`, then **log out and back in once** —
gnome-shell only reads extensions at session start, and no program can make a running one
reconsider. You do not need to restart the daemon: it keeps watching for a tray host and registers
within a few seconds of one appearing. Say no and nothing touches your desktop; her reach-outs still
arrive as notifications, still wait in her inbox, and still mark her tile on the switchboard.

`--tray` and `--no-tray` answer it up front; piped and unattended runs never install it. Nothing is
offered on a headless box, under WSL (the tray belongs to Windows), on macOS, or on a desktop that
already hosts a tray. On Arch the extension lives in the AUR, so the installer says so rather than
reaching for an AUR helper.

## Turning the tray off, or taking it back off the machine

```
yurios tray            # what it's doing, and why you can't see it
yurios tray off        # TRAY_ENABLED=false — this project only, reversible
yurios tray on
yurios tray remove     # …and uninstall the GNOME shell extension (asks first)
```

`yurios tray` is the one to run when the icon isn't there — it separates the four causes that all
look identical from the outside:

```
YuriOS tray
  Setting    TRAY_ENABLED=true
  Daemon     waiting — no tray host — on GNOME, log out and back in once
  Tray host  none on this session — nothing can draw an icon
```

`yurios start` prints what happened to it, because an absent tray icon looks identical whether it is
switched off, has no session bus, or is waiting for a shell extension:

```
Her tray icon is up (4 character(s), 0 waiting).
Tray icon: no tray host — on GNOME, log out and back in once to load the AppIndicator extension.
```

## Uninstall

Run this from the YuriOS project directory to stop the daemon and remove the global
`~/.local/bin/yurios` launcher plus this project's `.venv`:

```bash
yurios uninstall
```

Confirm the prompt, or use `yurios uninstall --yes` for an unattended uninstall. The command
first waits for the daemon process and its health endpoint to stop; it refuses to remove anything
while YuriOS is still serving requests. It only removes the launcher installed by YuriOS when it
points at this project's virtual environment; it refuses to remove another `yurios` command or
environment. It preserves the checkout, `.env`, `.yurios/`, logs, downloaded models, Vault, and
all other local data. Re-run `./install.sh` later to recreate the virtual environment and launcher.

### Options

| Flag | What it does |
|---|---|
| `--thin` | Omits the voice stack. On a newly created `.env`, selects fake voice backends; an existing `.env` is preserved, so set its voice backends to `fake` yourself for a text-only setup |
| `--voice` | The local voice stack — already the default; kept so a rerun can name it |
| `--forge-local` | Adds the local camera (diffusers) for `SELFIE_BACKEND=diffusers` — an SDXL checkpoint rendered in-process |
| `--forge-krea2` | The same camera for a Krea 2 checkpoint (INT4, via comfy-kitchen) |
| `--gpu-voice` | Adds qwen3_tts, the designed voice — needs a CUDA GPU (and selects the GPU torch build) |
| `--cpu-torch` | The CPU-only torch + torchaudio wheels (~750 MB) |
| `--cuda-torch` | PyPI's matched CUDA torch + torchaudio pair (~4.5 GB) |
| `--web-search` | Gives her the web (`web_search`, `read_page`, `research`): pulls, configures and starts a SearXNG container, then points `.env` at it. Needs Docker, which it offers to install on a Mac |
| `--no-web-search` | Turns web search off, or leaves it off. A first unattended run does that by default; a rerun keeps web search that is already on |
| `--lmstudio-bridge` | WSL only: connects WSL to LM Studio running on Windows (see [WSL](#wsl)). Asked when a terminal is attached, yes by default (LM Studio is the recommended way to run her model on Windows) |
| `--no-lmstudio-bridge` | Never offers it |
| `--desktop` | The desktop window: her in a frameless, transparent window of her own, opened from the tray or her switchboard tile (pywebview + Qt, ~700 MB). Asked when a terminal is attached on a machine with a screen, yes by default; a rerun keeps it once installed |
| `--no-desktop` | Never offers it |
| `--tray` | Install the GNOME tray host (a shell extension; needs sudo and a logout). Never offered on a desktop that already hosts a tray |
| `--no-tray` | Never offer it, and turn her tray icon off in `.env` |
| `--pinned` | Install against `constraints.txt`, the versions the project was last known to work with — already the default; your torch build stays your choice either way |
| `--latest` | Resolve the latest upstream versions instead of `constraints.txt` |
| `--skip-system` | Don't install system packages (including the GNOME tray host) |
| `--print-extras` | Print the extras the other flags resolve to and exit — a dry run that touches nothing |
| `-h`, `--help` | The same table, from the script |

On Linux/WSL with a terminal attached, the installer **asks** which Torch build to install unless
`--cpu-torch` or `--cuda-torch` already settled it. When a working NVIDIA driver is detected,
CUDA is preselected; otherwise, piped or unattended runs keep the CPU default.

With a terminal attached it also **asks whether she should be able to search the web**, saying up
front what that needs (Docker, a ~500 MB SearXNG image, a service on port 8080) and whether Docker
is actually usable on this machine. Say yes and it does the whole setup; say no and she simply has
no web hands. Piped or unattended runs leave it off — standing up a service for somebody who isn't
there to see it is not a reasonable default. On a Mac with no Docker it offers to
install that too (Colima, through Homebrew). If Docker turns out to be unusable, the installer
continues with web search off rather than failing over an optional capability, and its last lines
say so and why. A rerun doesn't ask again once web search is on. See
[Tools](tools.md#web_search-read_page-and-research).

On a machine with a screen it also **asks whether to install her desktop window** — the frameless,
transparent window the tray's menu and her switchboard tile float her in. It is the `[desktop]`
extra (pywebview and Qt's web engine, ~700 MB), and the default is **yes**. It is not asked on WSL,
where her window is a Windows-side browser and never needs it, nor on a `--thin` install, nor in a
piped or unattended run, which leaves it out. A rerun over a venv that already has it keeps it
without asking. Without it, the tray greys her name and says why.

Contradictions are refused rather than resolved by argument order: `--thin` cannot be combined
with `--voice`, `--gpu-voice`, `--forge-local` or `--forge-krea2`.

Everything is additive and re-runnable — install `--thin` now, rerun without it later.

## Manual setup

Everything `./install.sh` does, as steps you can run yourself. Useful if you're packaging her,
don't want a script touching your system, or are working on YuriOS.

**Prerequisites.** Python **3.11–3.13** (3.12 is the tested one; the upper bound is real — see
the note in `pyproject.toml`), Node **20.19+ or 22+** for the frontend build, and `git`. For her
voice: `espeak-ng` (kokoro's phonemiser) and `libsndfile` — a text-only install needs neither.

Install `espeak-ng` as a **system** package even though a pip wheel bundles a copy: the bundled
phoneme data loses espeak-ng's own path-resolution race, and its answer to data it can't read is
to `exit(1)` the process. Kokoro checks for a working one in a child process and falls back to
the fake rather than take the server down with it.

```bash
# 1. a venv on a supported Python
python3.12 -m venv .venv && source .venv/bin/activate

# 2. YuriOS + everything .env.example selects: body, brain, direct GGUF runtime,
#    local embeddings, MCP tools, text chat, her ears, her voice, turn-taking.
#    Drop `,voice` for no voice. On Linux, take a prebuilt llama-cpp-python
#    wheel first, so pip doesn't try to compile it (that needs a C++ compiler
#    and CMake): whl/vulkan with an NVIDIA card (and libvulkan1), whl/cpu
#    without. ./install.sh does the same, checking the Vulkan wheel's hash.
pip install --no-deps --only-binary llama-cpp-python \
    --index-url https://abetlen.github.io/llama-cpp-python/whl/cpu "llama-cpp-python>=0.3.38"
pip install -e ".[test,llm,voice]"

# 3. her config. The defaults are local-first and need no cloud key. Without the
#    voice extra, set STT_BACKEND / TTS_BACKEND / VAD_BACKEND to `fake` in it.
umask 077
python -m yurios.private_state       # create .env with a private owner token on first install

# 4. her mind: the Vault, seeded once from her SOUL source (./soul-src). Idempotent —
#    it refuses rather than overwriting a Vault that already exists.
python scripts/seed_vault.py

# 5. her body: three.js/three-vrm bundled by Vite → web/dist
(cd web && npm ci && npm run build)

# 6. go
yurios doctor                      # what .env selects vs what's installed
yurios start                       # background daemon
yurios pair --url http://localhost:8768  # sign in without a tray
```

## Where the program ends and her data begins

On the computer running YuriOS, go to **House settings → Overview → Your data** and
check the version, program location and whether this is a Git checkout or installed app.
Choose **Open data folder**. The file manager opens the installation folder. The panel
also shows where the running house stores characters and conversations, which can be on
another drive. If no window opens, copy the path into your file manager.

**Check storage** measures selected files when you ask. It includes the active GGUF
cache, voice and memory models kept in the installation folder, image checkpoints,
partial downloads, current and archived conversation logs,
selfies, uploads, staged backups, character snapshots and update snapshots. Shared
model files may also be used by other apps. If you moved a whole folder to another drive
and left a link in its place, it is included. Other linked files, memory indexes, program
files and backups saved elsewhere are outside this estimate. The check leaves files
in place. Use **Check again** after a big download.

**House settings → Models → Downloaded models → Show downloads** lists completed
GGUF downloads recorded by YuriOS. Check the folder, file sizes and who uses each
model. The broader storage estimate includes weights for other features as well.
Choose **Remove** and **Confirm removal** to remove an unused file here. You may
need to download it again. A selected model, an active transfer or a model loaded
this session stays protected. Check character overrides, switch models and restart
before trying again. Shared Hub entries with multiple references, unfamiliar cache
layouts and custom model folders stay read-only.

**Reuse file** lets two installations on the same drive share the model's disk space.
YuriOS checks the file and creates a hard link. Each installation keeps its own name
for the file. Space is freed only after the last link goes away. Leave the model
contents unchanged. Your conversations, settings and other downloads stay separate.
Reuse in the download list leaves the selected model alone. The first-run picker and
the YuriCore card also let you reuse a file and select it in one step.

Discovery looks for the default `models` folder in the platform data folder,
the checkout linked by `~/.local/bin/yurios` and checkouts in `~/YuriOS`,
`~/git/YuriOS` and `~/source/repos/YuriOS`. A separate `YURIOS_ROOT` stays isolated.
If the file is unavailable, on another drive or can't be linked, choose a normal
download. YuriOS won't automatically download a replacement after a failed reuse.

**Before uninstalling**, back up your data and remove any unused downloads you
don't want to keep. The uninstall estimate covers the same categories as **Check
storage**, including custom locations. Your data normally stays on disk. On
Windows choose **No** when asked to delete it. Other folders remain in place.

Keep this folder private. Its settings can contain keys. To transfer one companion,
use [Download backup](characters.md#snapshots-backups-and-restoring) on the switchboard.

YuriOS keeps two folders apart: the **program** (the `yurios` package, the web build, the world
engine, the shipped SOUL and cards) and the **installation**, which holds everything that is
yours: `.env`, `data/` (every character's Vault, traces and photos), `.yurios/`, downloaded
models, and the Live2D runtime a room fetches on first open. Replacing a packaged app keeps this
folder. For a full backup, stop YuriOS and copy the installation folder along with any
custom storage locations you set outside it.

Which installation a `yurios` command addresses doesn't depend on the folder your terminal is in:

| | The installation is |
|---|---|
| `YURIOS_ROOT` is set | that folder |
| a packaged build | the platform's data folder: `~/.local/share/YuriOS` on Linux (or `$XDG_DATA_HOME/YuriOS`), `~/Library/Application Support/YuriOS` on macOS, `%APPDATA%\YuriOS` on Windows |
| a checkout installed by `./install.sh` | the checkout itself, as it always was |

A packaged build has no installer step. Its first command creates the folder, writes a private
`.env` with a fresh owner token, and seeds her Vault from the shipped SOUL. It never overwrites a
`.env` that exists or seeds over a house that already has a character. The [Docker](#docker) image
is laid out the same way: the program is in `/opt/yurios` and the installation is the `/yurios` volume.

## The Linux AppImage

The AppImage is the whole program in one file: Python, every library she needs, the web build,
the world engine, her desktop window, Node and git. Nothing else needs to be installed, and it
compiles and downloads no code when it runs. It needs Ubuntu 22.04, Debian 12 or newer (x86_64).

```bash
chmod +x YuriOS-0.2.0-x86_64.AppImage
./YuriOS-0.2.0-x86_64.AppImage          # or double-click it
```

The first launch makes her data folder (`~/.local/share/YuriOS`), adds YuriOS to your
applications menu, starts her and opens the house in your browser, already signed in. Later
launches open the house again, starting her first if she isn't running. If she can't start, a
desktop notification says why.

- **The `yurios` command:** the first launch also writes `~/.local/bin/yurios`, which runs the
  AppImage, so every [command](cli.md) works in a terminal as `yurios status`, `yurios stop` and
  so on. Ubuntu adds `~/.local/bin` to a terminal's PATH only if the folder existed when you
  logged in. If it's new, `yurios` works from your next login, and until then you can type
  `~/.local/bin/yurios`. A `yurios` that is already there, such as a checkout's, is left alone.
- **Stop and Help:** the tray icon's menu has **Stop YuriOS**, which does what `yurios stop`
  does, and **Help**, which opens these pages from the house itself. That copy matches the
  version you're running and works offline. The switchboard has a Help button too.
- **Start at login:** `./YuriOS-….AppImage autostart on`. It starts her and opens nothing.
- **The menu entry:** `./YuriOS-….AppImage desktop off` takes it away and later launches leave
  it away. `desktop on` puts it back.
- **Moving or replacing the file:** the menu and login entries and the `yurios` command follow
  it the next time it runs. Your data folder doesn't move.
- **Any other command:** `yurios status`, `yurios log -f` and so on, as in
  [the command line](cli.md). Without the command, use `./YuriOS-….AppImage status`.
- **Her desktop window:** included. The tray's row for her floats her on the desktop, as
  [Desktop mode](bodies.md#desktop-mode) describes.
- **Updates:** House settings → Overview → Program → **Check for updates**, or
  `yurios update`. Nothing checks by itself. An update shows its version, size and what's new,
  and installs only when you press Install twice (or run `yurios update install`). It checks
  the download against the release's signature, copies her data first, puts the new AppImage
  beside the old one under its own name, and starts it. If the new version doesn't start, the
  old one comes back by itself. `yurios update rollback` goes back to the previous version
  later. The copies of her data stay in `.yurios/updates/snapshots/` until you delete them
  (`yurios update snapshots` lists them).
- **Uninstall:** `yurios uninstall` stops her and removes the menu and login entries and the
  `yurios` command. Then delete the AppImage. Her data folder stays until you delete it yourself.
  Launching an AppImage again afterwards is a first launch: it adds the menu entry and the
  command back.

- **Your GPU:** with an NVIDIA card and its driver, her GGUF model runs on the card through
  Vulkan, as `install.sh` sets up on such a machine. Nothing to install: the AppImage carries
  both builds of llama.cpp and checks at each start which one works here. Without an NVIDIA card,
  or if the GPU build doesn't start, she runs on the processor. Her model readout (and
  `yurios status`) then says why, and LM Studio or Ollama can still serve her model on any GPU.
  Her voice and memory run on the processor either way.
- **Licenses:** `/help/licenses` lists every component the AppImage carries, with its
  license. The same list sits beside the download as
  `YuriOS-<version>-x86_64.licenses.md`. [What changed](../CHANGELOG.md) is in each release's
  notes and at `/help/changelog`.

It isn't signed: there are no code-signing certificates for YuriOS. Check a download against its
`.sha256` file. Downloaded model weights go in `~/.local/share/YuriOS/models`.

To build one from a checkout (Docker with buildx; about a 2 GB download):

```bash
packaging/appimage/build.sh             # → dist/YuriOS-<version>-x86_64.AppImage and .sha256
```

It builds the last commit, from committed files only. Your `.env`, `data/` and models never go
into it. The output targets x86-64 Linux. On Apple silicon or another ARM host, the Docker
builder needs `linux/amd64` emulation. The build can take longer under emulation.

## The macOS app

`YuriOS.app` is the whole program in one app: Python, every library she needs, the web build,
the world engine, Node and git. Nothing else needs to be installed, Xcode's tools included. It
needs a Mac with Apple silicon (M1 or later) and macOS 14 or newer. There is no Intel build.

1. Open `YuriOS-0.2.0-macos-arm64.dmg` and drag **YuriOS** onto **Applications**.
2. Open YuriOS from Applications (or Launchpad, or Spotlight).
3. The first time, macOS says it could not verify YuriOS and won't open it, because the app
   isn't signed with an Apple certificate. Choose **Done**, then open **System Settings →
   Privacy & Security**. Near the bottom it says YuriOS was blocked: choose **Open Anyway**,
   confirm with your password, and choose **Open Anyway** again. macOS asks only this once,
   and updates don't ask again.

The first launch makes her data folder (`~/Library/Application Support/YuriOS`), starts her and
opens the house in your browser, already signed in. Later launches open the house again,
starting her first if she isn't running. The app has no Dock icon of its own: it opens the
house and leaves. If she can't start, a dialog says why. If you open YuriOS from the disk
image or macOS runs it from a temporary read-only copy, it asks you to move it to Applications
first. Your data folder, login item and terminal command stay as they were.

- **Her model runs on the GPU.** Every Apple silicon Mac has Metal, and the app's llama.cpp is
  built with it, so YuriCore runs on the Mac's GPU with nothing to set up. On a 16 GB Mac
  choose YuriCore's Q4_K_M: the GPU and the rest of the Mac share that memory. Her voice and
  memory run on the processor.
- **The `yurios` command:** the first launch writes `~/.local/bin/yurios`, which runs the app.
  macOS puts that folder on no terminal's PATH, so either type `~/.local/bin/yurios status`
  or add the folder to your PATH yourself (for example,
  `echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile`). A `yurios` that is already
  there, such as a checkout's, is left alone. Without it,
  `/Applications/YuriOS.app/Contents/MacOS/YuriOS status` works too.
- **Start at login:** `yurios autostart on` adds a login item that starts her and opens
  nothing. macOS shows it under System Settings → General → Login Items, and switching it off
  there keeps it off. `yurios autostart off` removes it.
- **Moving the app:** the login item and the `yurios` command follow it the next time it
  runs. Your data folder doesn't move.
- **Updates:** as on [Linux](#the-linux-appimage): House settings → Overview → Program, or
  `yurios update`. The new app takes the old one's place in Applications in one step, and the
  old one is kept for `yurios update rollback`.
- **Uninstall the Mac app.** Run `/Applications/YuriOS.app/Contents/MacOS/YuriOS uninstall`
  if the app is in Applications. Then move the app to the Bin. The data folder stays.
  If you also have a Git checkout, the bare `yurios` command can belong to that checkout.
  The app leaves a checkout's launcher in place.
- **Quit on Mac.** Choose **House settings → Overview → Quit YuriOS** and confirm,
  or run `yurios stop`. macOS has no tray icon yet. Find help at `/help/`.
- **Licenses:** `/help/licenses` lists every component the app carries, with its license, and
  the same list sits beside the download as `YuriOS-<version>-macos-arm64.licenses.md`.

Check a download against its `.sha256` file. Downloaded model weights go in
`~/Library/Application Support/YuriOS/models`.

To build it, on an Apple silicon Mac with Xcode's command line tools (about a 2 GB download):

```bash
packaging/macos/build.sh                # → dist/YuriOS-<version>-macos-arm64.dmg, .tar.gz, .sha256
YURIOS_MACOS_BUILDER=you@mac packaging/macos/build.sh   # the same, from another machine over SSH
```

It builds the last commit, from committed files only. Your `.env`, `data/` and models never go
into it.

## Docker

An optional alternative to the script, for a machine you would rather not install Python, Node and
Torch on. The image is the script's default install — body, local memory, MCP tools and the voice,
on CPU torch, held to `constraints.txt` — with the frontends prebuilt.

```bash
cd YuriOS
docker compose up -d --build       # Dockerfile + compose.yaml
docker compose exec yurios yurios pair --url http://localhost:8768
```

**The owner token.** Inside a container she has to bind every interface (`HOST=0.0.0.0`), and a
non-loopback bind needs an `OWNER_TOKEN` — even for a browser on the same machine, because from in
there it no longer looks like loopback. First boot saves a token in the volume's `.env` unless
you supplied one. Run the pairing command above in a private terminal and open the link it prints.
The token grants owner access; keep it private. The link works once, within ten minutes, so run the
command again to sign in on another browser.

**Upgrading an older container.** Earlier versions printed the owner token in startup logs.
Rebuilding keeps the existing token. If those logs were shared, rotate the token in House settings
after upgrading. Other signed-in devices will need to pair again.

**Where she lives.** The code is in `/opt/yurios`; the installation — `.env`, `data/` (every
character's Vault, traces and photos), `.yurios/`, and the embedder's and voice's downloaded weights —
is the `yurios` volume mounted at `/yurios`. Rebuilding the image or `docker compose down` keeps it;
`docker compose down -v` deletes her. Every CLI command works through `exec`:

```bash
docker compose exec yurios yurios status
docker compose exec yurios yurios configure       # or the first-run page; then: docker compose restart
docker compose exec yurios yurios character list
```

**Reaching a model on this machine.** From the container, `localhost` is the container, so the
first boot writes `LMSTUDIO_BASE_URL=http://host.docker.internal:1234/v1` and
`OLLAMA_BASE_URL=http://host.docker.internal:11434` into `.env` (compose maps the name to the host).
The server has to listen beyond `127.0.0.1` — LM Studio's *Serve on Local Network*, or
`OLLAMA_HOST=0.0.0.0` — and then choosing the model is all that is left:

```bash
docker compose exec yurios yurios settings CHAT_MODEL=lm_studio/<model id>
#   …and LMSTUDIO_API_KEY=<key> too, if LM Studio has Require API key on
docker compose restart
```

A hosted model needs only its key in `.env`.

**From a phone.** `compose.yaml` publishes the port on `127.0.0.1` only. Set up
[secure remote access](security.md#remote-access) and pass the HTTPS address your phone uses to
`--url`. You can also set `YURIOS_URL` in Compose and use the following command after recreating
the container.

```bash
docker compose exec yurios sh -c 'yurios pair --url "$YURIOS_URL"'
```

**Build options.** `EXTRAS` picks the optional dependencies, as in the manual setup: `voice` by
default, empty for a text-only image about 2 GB smaller, or a list (`voice,llm`).

**What does not come along.** The native window (`--window`) and the tray need a desktop session.
The image is CPU-only: selfies on a local checkpoint (`forge-local`) and the CUDA voice want the
native install. House settings' **Restart** button needs `yurios start`'s supervisor, which a
container replaces — use `docker compose restart`. `HOST` is fixed by the image, so changing it in
House settings has no effect there; the published port is what decides who can reach her.

## Optional extras

The base install includes the local sentence-transformer embedder. Every other heavy backend is a
lazy import behind a seam, so each extra installs exactly one. Missing optional deps are **not** a
hard failure: the seam falls back to its fake and logs the command that fixes it.

`./install.sh` installs `[test,llm,voice]`: the test/runtime dependencies, direct GGUF runtime,
and the voice stack that the defaults select. The base dependency set already includes
sentence-transformers; model weights download only on first use. Sizes below are additive guidance rather than an exact total because Torch wheels differ by
platform and selected CPU/CUDA build:

| Install | Adds | On disk |
| --- | --- | --- |
| `pip install -e ".[test]"` | body, brain, local embeddings, MCP tools, text chat, pytest | includes Torch + sentence-transformers |
| `.[stt]` | her ears: faster-whisper — CTranslate2, **no torch** | 564 MB |
| `.[tts]` | her voice: kokoro — the CPU default, needs `espeak-ng` | 1.3 GB |
| `.[vad]` | turn-taking: silero-vad — torch, shared with `tts` | — |
| `.[test,llm,voice]` | direct GGUF runtime plus `stt` + `tts` + `vad`: **the default install** | local embeddings included |
| `.[all]` | the voice stack plus the direct GGUF runtime — still no qwen, no Qt | local embeddings included |
| `.[tts-sovits]` | `TTS_BACKEND=gpt_sovits` — client for a server you run | +2 MB |
| `.[forge-local]` | `SELFIE_BACKEND=diffusers` — local SDXL in-process, **wants CUDA**; checkpoint (~7 GB) is user-supplied | +0.1 GB |
| `.[forge-krea2]` | the same camera for a Krea 2 checkpoint (INT4, **wants CUDA**); also needs HF access to the gated `krea/Krea-2-Raw` | +40 MB |
| `.[llm]` | direct llama.cpp fallback for unavailable LM Studio; requires an approved local GGUF | platform-dependent |
| `.[voice,tts-qwen]` | `TTS_BACKEND=qwen3_tts` — the designed voice, **wants CUDA** | 2.1 GB |
| `.[desktop]` | `--window`: pywebview + Qt (PySide6, QtWebEngine) | 681 MB |
| `.[gpu]` | genuinely everything: GPU voice and Qt, on CUDA torch | 6.4 GB |

### CPU vs CUDA torch

kokoro, silero-vad and sentence-transformers all depend on torch, and on Linux the default PyPI
torch wheel bundles CUDA:

| Wheel | On disk | Download |
|---|---|---|
| torch (default PyPI) | 4.5 GB | 2.73 GB, 23 CUDA packages |
| torch (`whl/cpu` index) | 747 MB | ~195 MB |

None of that CUDA runs for the default stack: sentence-transformers and kokoro are CPU-friendly,
and the GPU belongs to your LLM anyway. Install the CPU build first and YuriOS reuses it.
`./install.sh` does this for you unless you ask for a GPU backend; by hand it is:

```bash
pip install 'torch<2.16' torchaudio --index-url https://download.pytorch.org/whl/cpu
pip install -e ".[test,llm,voice]"
```

Install **both** packages from that index. Taking torch from `whl/cpu` and letting the extras pull
torchaudio from PyPI is a silent-voice install: kokoro and silero-vad die on `libcudart.so.13` and
fall back to fakes. `yurios doctor` spots that mismatched pair and prints the fix.

## Which backends is she actually using?

```bash
yurios doctor                      # or: python -m yurios.world --check
```

It reads the same `.env` the server reads, checks each selected backend against what's
importable, and prints the exact install command for anything missing — plus the `.env` change
that avoids an embedding server where one exists (`EMBED_BACKEND=sentence_tf` is built in). It
checks her ears, her voice, turn-taking, embeddings, the hands, the camera, and —
advisory, since it's a run-time choice rather than a config one — the desktop window.

`./install.sh` runs it as its last step. If you forgot to activate the venv, it says so by name.

## Running the tests

```bash
pip install -e ".[test]"           # nothing else — the suite runs against the fakes
pytest                             # offline, no GPU
```

That is the contract the optional seams buy you: voice, camera, and desktop backends have fakes,
so the whole suite is green without loading a model or requiring CUDA — which is also why a thin
install is a *testable* install.

It runs with fake models on a `VirtualClock`, so **days of an always-on mind run in
milliseconds**. That's the only way the make-or-break component — the interrupt threshold —
ships tuned instead of vibed (the scenario battery: "the interview was Tuesday", "the dark
weekend", "the machine sleeps").

## Windows

### The installer

`YuriOS-<version>-windows-x64-setup.exe` is the whole program: Python, every library she needs,
the web build, the world engine, her desktop window, Node and git. It needs Windows 10 (version
2004 or later) or Windows 11, 64-bit, and about 3 GB free plus the model you choose. Running her
model inside YuriOS needs a processor with AVX2, which most made since 2015 have. It installs
for your account alone, so no administrator is asked, and there is no WSL and nothing to install
first.

It isn't signed: there are no code-signing certificates for YuriOS. The first time it runs,
SmartScreen says "Windows protected your PC". Choose **More info**, then **Run anyway**. Check the
download against its `.sha256` file first if you like:
`(Get-FileHash .\YuriOS-…-setup.exe).Hash` in PowerShell.

The installer puts the program in `%LOCALAPPDATA%\Programs\YuriOS` and offers to start her when you
sign in. That is off unless you tick it. Running the installer again shows your current choice and
keeps it. At the end it opens YuriOS. The first launch makes her data
folder (`%APPDATA%\YuriOS`), starts her and opens the house in your browser, already signed in.
Later launches from the Start menu open the house again, starting her first if she isn't running.
If she can't start, a message says why.

- **The `yurios` command:** the installer puts it on your `PATH`, so every [command](cli.md)
  works in a new PowerShell or Command Prompt window: `yurios status`, `yurios stop`, `yurios log`.
  No window is needed to run her, though.
- **Stop and Help:** her icon in the notification area has **Stop YuriOS** and **Help**, as on
  Linux. Click the icon to open the switchboard. Windows may tuck a new icon under the **^**
  arrow. Drag it onto the taskbar to keep it in view.
- **Start at sign-in:** `yurios autostart on` or `off`, or Settings → Apps → Startup. Switching it
  off in Settings is respected: `yurios autostart status` says so, and nothing switches it back on.
- **Her desktop window:** included. It uses Microsoft's WebView2 runtime, which Windows 11 and most
  Windows 10 computers already have. If yours doesn't, the tray says so. Everything in the browser
  works without it. To get the window, choose **Download WebView2** on
  [Microsoft's page](https://developer.microsoft.com/microsoft-edge/webview2/consumer/).
- **Your GPU:** with an NVIDIA card and its driver, her GGUF model runs on the card through
  Vulkan, as in the [AppImage](#the-linux-appimage): the installer carries both builds of
  llama.cpp and checks at each start which one works here, so there is nothing else to install.
  Without an NVIDIA card, or if the GPU build doesn't start, she runs on the processor, and her
  model readout (and `yurios status`) says why. A card with an old driver is the usual reason the
  GPU build doesn't start. The setup page says so, and updating the driver may fix it. LM Studio runs her model on any GPU, AMD
  included, and the first page you open offers it. Her voice and memory run on the processor
  either way.
- **Updates:** House settings → Overview → Program → **Check for updates**, or `yurios update`, as
  on [Linux](#the-linux-appimage). The new version goes beside the old one, and the old one stays
  until the next update, so `yurios update rollback` can go back. While it installs, an update
  needs room for its download and the new version, about 3.5 GB for 0.2. It checks first and
  says how much it needs.
- **Uninstall:** Settings → Apps → YuriOS, or `yurios uninstall`. It stops her and removes the
  program, its Start menu entry, the sign-in entry and the command. It then asks whether to delete
  her data too. The answer defaults to **No**, and her data folder stays until you delete it
  yourself.
- **Licenses:** `/help/licenses`, and `YuriOS-<version>-windows-x64.licenses.md` beside the
  download.

To build one (on a Windows machine, or from Linux or a Mac over SSH to one):

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1   # → dist\YuriOS-<version>-windows-x64-setup.exe, .zip
```

```bash
YURIOS_WINDOWS_BUILDER=user@host packaging/windows/build.sh    # the same, copied back to dist/
```

It builds the last commit, from committed files only, and needs nothing installed on the Windows
machine beforehand. It fetches its own Python, Node, git and Inno Setup, each checked against a
pinned hash. A build takes about 3 GB on the builder and a while: torch alone is a large download.

### From a checkout, through WSL

From a checkout, YuriOS runs inside WSL 2. `install.bat` does the Windows side, so
you never type a Linux command yourself. Double-click it in the cloned folder, or run `.\install.bat`
in PowerShell. It goes step by step, and you can run it again at any point:

1. **WSL.** If WSL isn't installed, it says so and asks before installing it. Installing takes one
   UAC approval and one restart of Windows. The installer reopens by itself after the restart and
   carries on. If you'd rather install WSL yourself, run `wsl --install --no-distribution` in an
   administrator PowerShell, restart, and run `install.bat` again.
2. **Ubuntu.** If WSL has no Linux distribution yet, it offers to install Ubuntu. Ubuntu asks for a
   Linux user name and password, which are separate from your Windows account. The installer asks
   for that password later, when it installs system packages with `sudo`. An existing distribution
   is used as it is: the default one, or the one `--distro NAME` names.
3. **Her copy.** It clones the folder into Ubuntu's own disk, at `~/YuriOS`. npm, the Python
   environment and her Vault are many times faster there than on `C:` reached from WSL. The Windows
   folder is left as it is. Later `git pull`s in `~/YuriOS` come from the same remote, and running
   `install.bat` again after a `git pull` on Windows fast-forwards `~/YuriOS` to match.
4. **`./install.sh`**, inside Ubuntu. Every option after `install.bat` is passed to it, for example
   `install.bat --thin`.

When it finishes, open Ubuntu and run `yurios pair --url http://localhost:8768` in a private
terminal. Open the link in your Windows browser. The files are at
`\\wsl.localhost\Ubuntu\home\<you>\YuriOS`. To manage her, open Ubuntu from the Start menu and use
`yurios status`, `yurios start` and the other `yurios` commands.

Some things to know:

- Plan for about 8 GB free on the system drive, or about 12 GB with the CUDA Torch build, plus the
  model you choose. WSL keeps Ubuntu and everything installed into it in a virtual disk there. On
  a clean Windows 11, WSL, Ubuntu and the default install took 7.5 GB. The installer warns before
  a first install when less than 12 GB is free.
- She keeps running after you close the window. WSL normally stops Ubuntu about 15 seconds after
  its last window closes, so while she runs YuriOS keeps one hidden `wsl.exe` open. It exits when she
  stops (`yurios stop`), and WSL's own setting is left alone. She doesn't start again by herself
  after Windows restarts: run `wsl -d Ubuntu -- ~/.local/bin/yurios start`.
- WSL 2 needs hardware virtualization. If it is switched off in the PC's BIOS/UEFI, WSL installs but
  can't start, and the installer says which setting to turn on.
- `./install.sh` run directly on Windows can't work. In PowerShell it opens Git Bash, which explains
  the problem and starts `install.bat` for you. For YuriOS natively on Windows, use
  [the installer](#the-installer) rather than a `pip install` into a Windows Python.
- An NVIDIA GPU is usable from WSL through the Windows driver. The installer offers the CUDA Torch
  build (her voice and local camera) when `nvidia-smi` works inside Ubuntu. Her language model is
  best run in LM Studio on Windows (below), which uses any GPU, AMD included. Ollama inside WSL
  also uses an NVIDIA card.

## WSL

Everything above works unchanged inside WSL, with one exception: the native desktop window has to
be drawn by Windows rather than the VM. See [Bodies → desktop mode on WSL](bodies.md#wsl).

Her ears are pinned to the CPU on WSL, where the GPU passthrough can't reliably load them.

**LM Studio on Windows is the recommended way to run her model.** It runs on Windows itself and
uses your GPU, while a model YuriOS loads inside WSL runs on the processor. So an interactive
install asks whether she'll use LM Studio, with yes as the default, and its closing lines say
which YuriCore quant to load there (`Yuri-OS/YuriCore-9B-GGUF`). On the first page, choose LM
Studio and pick it.

WSL can't always reach a server on the Windows side. If she'll use LM Studio, the installer finds
the route and saves it as `LMSTUDIO_BASE_URL`:

- **Localhost works** (mirrored networking): nothing to change.
- **LM Studio serves on the network:** the installer uses its Windows-facing address.
- **LM Studio listens on localhost only:** the installer adds a Windows port forward and firewall
  rule scoped to the WSL subnet. This needs one UAC approval.

Unattended installs skip the question. If `yurios configure` or the first-run page later can't reach
LM Studio, it says to rerun `./install.sh --lmstudio-bridge`. Do the same if a working bridge stops
answering after Windows restarts, because the address the bridge listens on can change.

## Upgrading

Re-run `./install.sh` — it is additive and idempotent. On the first start after upgrading from
0.1, your existing Vault and its neighbours are copied into a character root under `DATA_DIR`;
the originals stay put as a backup. See [Characters → migrating](characters.md#migrating-from-01).
