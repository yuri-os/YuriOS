# Changelog

What changed in each YuriOS release, for the people who run her. The newest
release is first. A packaged program shows this file at `/help/changelog`, and
its updater shows the section for the version it offers (SPEC §45.8).

Each release has a `## <version> — <date>` heading; the updater reads the
section under it as that version's release notes, so keep the heading's shape.

## Unreleased

Everything since 0.2.0. It becomes the next release's notes.

### Install and run

- Choose what each companion may do under **Privacy and background activity**
  in House settings: chat only, chat and remember, or act on her own. Online
  replies, summaries, searches, pictures, voice and tools have separate
  permissions. If you use an online model, she keeps answering after this
  update. Review her permissions to let her write summaries, take paid
  pictures or act on her own again.
- **Pause background work** stops everyone's own activity until you resume.
  Chatting, timers, and searches and pictures you ask for carry on. A timer
  you set still sends a notification. Memory catches up when you resume.
- If the server for memory search is closed, she still starts and answers.
  Messages from that time become searchable when the server is back.
- Check model download space before choosing YuriCore. If the drive is
  short, YuriOS explains how much to free and leaves your settings alone.
- If your browser cannot open, you can quit the running copy from the
  startup window after confirming who will be disconnected.
- Review the redacted support report before saving it in House settings
  or from the startup error window. Canceling leaves no report file.

- Fast launches open the switchboard directly. After 1.5 seconds, a small
  window shows progress and elapsed time. You can hide it while YuriOS opens.
  Errors appear immediately and offer **Try again**. Repeated
  clicks share one launch even on Windows without WebView2. Closing an error
  window dismisses the message.
- Switching models during a download clears the old startup step as soon
  as that character stops using the file. Other characters can keep downloading.
- After setup, choose **Talk to Yuri** or **Text only**. Conversation starters
  fill an editable draft. On return, the switchboard offers **Continue**
  on the last companion’s card while keeping every character available.
- Setup, download and chat errors give a next step and expandable details.
  The switchboard and character drawer are easier to use on small screens
  and with a keyboard. Confirming text with an input method no longer sends it.
- House settings identifies the running program and data folders. Storage estimates
  include shared Hugging Face model weights, and uninstall explains what stays.
- **Models → Downloaded models** shows local language model sizes and who uses them.
  You can remove unused downloads or reuse a compatible file from another YuriOS
  installation on the same drive. Setup still offers reuse after a failed
  download. Reusing a checked file clears the earlier error right away.
  Retrying a download no longer loads a model a character stopped using.
- Pressing Escape repeatedly keeps first-run setup open. A missing storage
  estimate no longer interrupts uninstall.

- Opening YuriOS from a Mac disk image now asks you to move it to Applications
  before setting up your data. Existing login items and the terminal command
  keep pointing to the installed app after you eject the image.
- First-run setup keeps keyboard focus inside the model picker. It shows the
  download source, size and simpler names for the two YuriCore options.
  **Other models and services** opens the connection form. The switchboard
  accepts a nickname and offers **Skip for now**.
- Setup tabs share one download. A tab left open across a restart can no longer
  restart a new session or overwrite its model choice. After an interrupted
  first run, reopen YuriOS to download the saved choice again.
- **Check storage** in House settings → Overview estimates space used by models,
  conversation logs, photos and local backups. **Quit YuriOS** in the same place
  stops background work on this computer and disconnects other devices.
- Setup and the switchboard now show interrupted model downloads and why they
  stopped. **Retry download** starts the file again from the beginning, and
  **Dismiss** clears the message. **Keep waiting** gives a slow restart more time.
- A failed safety check explains why YuriOS stopped. You can confirm
  **Discard and download again** to have YuriOS check a fresh copy.
- YuriOS remembers a model file that failed its safety check, so a restart or a
  message no longer downloads another copy by itself. If you discard one that a
  character still uses, **Download again** brings it back. For a file in your own
  `GGUF_CACHE_DIR` folder, **Check for a new copy** looks for a corrected one.
- Switching a character to a model that is still downloading shows its progress
  and checks that it loads. Switching away from a failed model clears its warning.
  A utility model failure no longer triggers a warning about the chat model.
- An old browser tab can’t retry a newer failed download. Discarding a refused
  model also protects offline characters and LM Studio fallbacks from an
  unexpected download. If YuriOS can’t read a refused file, it explains how
  to check access before trying again.
- The free space shown before a download counts what an interrupted one left
  behind, which YuriOS removes first.
- A download cut off by a crash no longer leaves gigabytes behind: the next
  download of that model removes them.
- Startup messages point to the next step for invalid settings, a full disk, a
  folder that YuriOS cannot write to, a network port another program is using, or
  missing git.
- **Open data folder** in House settings → Overview shows where YuriOS keeps your
  settings and where it stores your characters. Only the computer running YuriOS can open it.
- A read-only installation now creates editable character files and Worlds. Vault
  history works without writing extra Git configuration files to your home folder.
- With a blank `GGUF_CACHE_DIR`, model downloads measure space and track progress
  in the Hugging Face cache you actually use.

- The desktop window runs on PySide6 (LGPL-3.0) instead of PyQt6 (GPL-3.0), so
  the AppImage is no longer bound by the GPL; the extra is ~700 MB, not ~800,
  and a rerun of `./install.sh` removes the PyQt6 an older install left.
- **A Linux AppImage.** One file that runs on Ubuntu 22.04, Debian 12 or newer
  with no Python, Node, git or build tools on the machine. It adds a menu entry,
  an open-at-login entry, a `yurios` command, a tray with Help and Stop, and her
  desktop window. It uses an NVIDIA card through Vulkan when one is there, and
  the CPU otherwise. `yurios uninstall` removes the program's entries and keeps
  her data.
- **A Windows installer.** `YuriOS-<version>-windows-x64-setup.exe` installs her
  for your account alone: no administrator, no WSL, nothing else to install
  first. It adds a Start menu entry, a start at sign-in if you tick it, a `yurios`
  command for any new terminal, and a tray icon with Help and Stop. Her desktop
  window uses Microsoft's WebView2, which Windows 11 has; on a Windows 10
  computer without it, the tray says what to install and the browser still
  works. Running the installer again keeps your sign-in choice. Updates and rollback work as on
  Linux. The uninstaller asks before it deletes her data, and the answer
  defaults to no. Like the AppImage, it uses an NVIDIA card through Vulkan when
  one is there, and the CPU otherwise; LM Studio can run her model on any other
  GPU. When a card is there but its driver is too old, setup says so instead of
  reporting no card. If she reaches out while no page is open, a Windows
  notification from her tray icon shows it. The installer is not signed, so
  Windows SmartScreen warns the first time it runs.
- **A macOS app.** `YuriOS-<version>-macos-arm64.dmg` holds `YuriOS.app`, for
  Apple silicon Macs on macOS 14 or newer: drag it to Applications, and it needs
  no Python, Node, git or Xcode tools on the Mac. Her model runs on the Mac's GPU
  through Metal. It adds a `yurios` command and an optional login item, and
  updates and rollback work as on Linux. `yurios uninstall` removes its login
  item and command and keeps her data. The app is not signed with an Apple
  certificate, so macOS asks once, in Privacy & Security, before its first open.
  There is no tray on the Mac yet.
- **The program and her data are separate.** A packaged program keeps
  everything of hers in the platform's data folder, never beside the program
  and never in the folder you ran it from (SPEC §45).
- **Help pages built in.** The house serves its own documentation at `/help/`,
  the version that matches the program, with no network.
- **Her GGUF model runs on the GPU** through a prebuilt Vulkan llama.cpp on
  Linux with an NVIDIA card. No compiler needed.
- **Windows through WSL**, with a disk-room check before a model download and a
  daemon WSL keeps running.
- **A turn waits for her model to load** instead of failing while it loads.
- **Support bundles.** `yurios doctor --bundle`, or House settings → Support
  bundle, writes a redacted zip to attach to a bug report. Nothing is sent.

- **Choosing YuriCore in House settings is one plain click.** The whole tile is
  the button, it sets both her chat and her utility model, and only the one she
  is on looks selected. The card names what each model is on now.
- `./install.sh` offers to install Docker (Colima) for web search on a Mac that
  has none. When you asked for web search and it could not be set up, the last
  lines say so and why. Running it again no longer turns web search off.

### Conversation and continuity

- Conversation controls for questions, initiative, reassurance, playfulness and
  listening. Each can be set for the next reply, the session, until a time, or
  for good.
- "Pick up where you left off" after time away, without repeating what's
  already in the chat. A goal she set herself overnight no longer shows there as
  raw JSON, and one already saved that way reads properly.
- **Together:** shared activities such as a story you write with her. Pause,
  resume, finish, and export to Markdown.
- She can ask you one missing detail for a goal, and carry on with the same goal
  once you answer.
- Up to three interests of her own, shown in Inner Life, which she can set
  aside.
- Ask her again in her last reply's place, and keep the version you go on from.
- Replies come in a length you can nudge.
- Her reply unfolds as it arrives. A line that got no reply can be sent again
  or deleted.
- **Her replies start sooner on her own model.** Her prompt now runs from what
  never changes to what changes with each message (the memories it brought back,
  what she read, the time and the room), and the built-in GGUF runner keeps the
  part that does not change in memory. A turn after her memory work no longer
  reads her whole character again: on an M4 Mac her next reply starts in about
  7 seconds instead of 32. `GGUF_PROMPT_SNAPSHOT_MB` sets the memory it may use
  (1024 by default, 0 turns it off).
- **The first reply starts sooner too.** She reads her next prompt while the
  model is idle, at start and after her notes change, and stops the moment you
  write. `GGUF_READ_AHEAD=false` turns it off.
- **Selfies no longer slow her replies on a Mac with little memory.** The camera
  unloads after a shot when her model has no room beside it.
  `SELFIE_UNLOAD_WHEN_TIGHT=false` keeps it loaded.
- **A Mac that can't hold both unloads her model while a selfie renders,** as a
  graphics card already did, instead of swapping the two for the whole render. A
  message you send meanwhile waits for the picture, and the room says she is
  taking a photo. The prompt she had read is kept meanwhile, so her next reply
  starts from it, and her own background thinking no longer takes the model
  ahead of a message that waited. `SELFIE_LLM_PARK=false` turns it off.

### Memory and ownership

- The relationship phase in her prompt says where you two are, not how she
  acts: a new character no longer reads "careful courtesy; the formality has
  not yet thawed" on every turn against a persona written warm from the start.
- A Memory page that shows where each memory came from, with Correct, Forget,
  Keep as fiction and Make temporary or lasting.
- Backups list every file's checksum, and a changed file is refused on restore.
- Export review shows where private details matched, and reviews more than
  credentials.

### Her mind

- One house-wide background queue for every character's own thinking. Chat
  always comes first, and new work waits when disk space is low.
- Goals: questions, plans, length limits, a desk file of their own, and pictures
  they hold until they're delivered.
- Documents: shelf uploads, PDFs and a desk inbox.
- Timers are promises that survive a restart.
- DREAM jobs are priced by the prompt they send, and the night's report finishes
  on time.
- `MIND_DAILY_TOKENS` now stops her own thinking for the day once it is spent,
  nights included, and counts reasoning, retries and timed-out calls. If she goes
  quiet earlier than before on a local model, raise it.
- A slow disk no longer freezes every room while she works on a goal or runs a night.
- A crash or a full disk no longer makes her act on the same thing or send the same
  message twice, and `/api/health` says when something is not being saved.

### Worlds

- **Her World:** a 3D place she lives in, with Skyreach as her default home: an
  open pavilion above a highland lake, in a more cinematic look. A Lakeside
  Cottage is there to choose too, and a character who lives in one stays.
  Residents with VRM bodies, spatial speech and a social life, a live world
  editor, and generated assets (SPEC §40).
- **Blocks:** authored story arcs and overlays a character card can carry
  (SPEC §41).

### Bodies and pictures

- Pictures through OpenRouter need `OPENROUTER_API_KEY` in `.env` or House
  settings. A key in `$OPENROUTER_TOKEN` or `~/.config/openrouter/key` is no
  longer used, so they are billed only to the account you chose. If pictures
  stopped working after the update, add your key there, restart, then allow
  her pictures again under **Privacy and background activity**. Without a key,
  she now says this in the chat.
- Each character floats in her own desktop window, in a VRM body of her own.
- A body library with previews in the studio.
- Pictures → Checkpoints: her camera's checkpoints from Civitai, with safe
  previews.
- The same page lists Hugging Face too, with no key needed, and takes a pasted
  model link. Each file is checked before you download it, not after.
- A Krea 2, video or cut-down model saved like an SDXL one is no longer called
  "SDXL, ok" and handed to a camera that can't load it.

### Security

- An owner token on every transport, including loopback.
- Untrusted-data framing for web pages, tool answers, shelf pages and documents
  you hand her, kept on in later turns, her diary and what she recalls.
- A phone's pairing link and QR code carry a code that works once, for ten
  minutes, instead of the owner token. `yurios pair` needs her running to make one.
- Telegram answers only in a private chat. If `TELEGRAM_CHAT_ID` is a group, the
  channel won't start: clear it and message the bot directly.
- File jails for her hands.
- GGUF files are checked before they load.
- The PDF reader is updated for a crafted file that could use excessive memory,
  and `transformers` for a flaw in a server YuriOS doesn't run.
- Uploading a PDF, a picture or a portrait works on macOS again. Every one was
  refused there, because macOS rejects the memory limit the file reader sets.
- The CLI talks only to this machine.

## 0.2.0 — 2026-07-29

Every companion gets a room of her own: one house holds several characters,
each with her own Vault, mind, model choice, body and voice. The switchboard
manages them, and character cards import and export with a privacy review. A
0.1 installation is copied into the new layout on first start and never moved
(SPEC §33).
