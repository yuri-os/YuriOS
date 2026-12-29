# Channels

The sanctuary page is one frontend, not the only one. Every medium shows the same one
conversation, because a frontend is a thin view: input becomes a text turn, output is rendered
off the one event bus, and nothing talks to the brain directly.

Two seams make any medium a frontend — a shared text-turn runner inbound, and an `EventHub`
subscription outbound. Committed messages carry the channel they came from, so an adapter can
filter its own echoes. A channel that delivers proactive `message` events can receive the mind's
initiative without a separate protocol. Telegram delivers Telegram-originated replies by default;
forwarding web, voice, CLI, API, and proactive messages to it requires
`TELEGRAM_SEND_NON_TELEGRAM=true`.

A failed channel is one degraded medium, never a down host. `/api/health` and the boot board say
which are up.

## The web page

The default: `http://localhost:8768/`. See [Bodies](bodies.md).

## The terminal

```bash
yurios chat                                        # against this installation's daemon
yurios chat mika                                   # enter a card directly
yurios chat mika -m "hello"                        # one turn, then exit
python -m yurios.chat --url http://192.168.1.5:8768
python -m yurios.chat --character mika --model ollama/qwen3:8b
python -m yurios.chat --new                        # start a fresh conversation window
```

A remote thin client over `POST /api/chat` and `/api/events`. On a multi-character host it shows
the available cards at launch; pass `--character <id>` to skip the picker, or use `/cards` and
`/use <id>` while chatting. Each card keeps its own conversation session. `/model <id>` and
`/utility <id>` change the selected card's models live; use `reset` to inherit the host default.
Its SSE attach counts as presence, exactly like an open page — so she knows you're there. The
conversation window survives across runs unless you pass `--new`.

She speaks first here too: the terminal asks for the greeting on arrival (`POST /api/greeting`),
so you get the same opener a headset would. Reattaching to a conversation already going stays
quiet — the greeting is once per session per server run. The very first time you meet a character
this is where her cold open plays.

## Telegram

She's in your pocket: messages and photos sent to the bot are ordinary turns, and their replies
land back in that Telegram chat, selfies included.

### Setup

1. Make a bot with [@BotFather](https://t.me/BotFather) and copy its token.
2. Put it in `.env` (or paste it into the gear panel in her room):

   ```ini
   TELEGRAM_BOT_TOKEN=123456:ABC…
   TELEGRAM_CHAT_ID=
   ```
3. Restart, then message the bot once. It replies with the `TELEGRAM_CHAT_ID` to set.
4. Set that id and restart again.

A channel is **on when its credentials are set** — there's no separate enable flag.

With `TELEGRAM_CHAT_ID` unset she's in **pairing mode**: the bot answers with the id to configure
and processes nothing else. Once it's set she binds to exactly one chat, and strangers are
ignored.

By default it has to be a **private chat** with the bot, so a stranger in a shared room cannot use
her tools or read what she remembers about you: messages from a group are ignored, and a group's id
in `TELEGRAM_CHAT_ID` stops the channel from starting, with the reason in `/api/health`. If you
intentionally want her in a group you control (for example a private group with topics or several
companions), set `TELEGRAM_ALLOW_GROUPS=true` and restart.

Telegram is *reachable, not present*: it posts no presence signals, so a message there doesn't
make her think you're in the room. Selfies are sent as the file itself. A reply with blank
lines arrives as one message per paragraph, the way she'd send it from a phone.

### One bot, one character

Telegram's `getUpdates` is exclusive per token. Two companions sharing a bot would fight over its
updates forever and neither would be reachable — Telegram answers all but the last poller with
*"Conflict: terminated by other getUpdates request"*.

So each companion gets her own @BotFather bot, named with her registry id upper-cased:

```ini
TELEGRAM_BOT_TOKEN_MIA=…
TELEGRAM_CHAT_ID_MIA=…
```

The short way is the **gear in her own room** — the settings panel shows *her* pair and nobody
else's, so pasting a token there can never take over another companion's chat.

The unsuffixed pair stays the first companion's. Once there are others, say who keeps it:

```ini
TELEGRAM_CHARACTER=yuri
```

With that unset, the shared pair is offered to every character without her own bot and the first
runtime to start holds it; the rest report the medium as `held by <her>`, which is a healthy state
rather than a fault. A companion with no bot of her own is simply not on Telegram — she's still in
the room and the terminal.

### Sending her a photo

A photo (or an image sent "as a file") is the same ordinary turn with a picture on it, with the
caption as the words — she is shown it, and answers about it. This works when the model she is
running on can be sent pictures; when it cannot, she says so rather than ignoring what you sent.
See [Models](models.md#can-she-see-pictures).

### Cross-chat forwarding

Replies stay in the chat where they originated by default. A web, voice, CLI or API conversation
is not copied into Telegram, and the browser rooms do not show a Telegram button. To deliberately
mirror those replies into Telegram, enable this in the settings panel and restart:

```ini
TELEGRAM_SEND_NON_TELEGRAM=true
```

Telegram-originated turns always receive their reply in Telegram regardless of this setting.

## Desktop notifications

Every other channel is a place she can be *talked to*. This one only carries things outward, and
only one kind of thing: the lines she decided to say on her own when nobody was in the room.

Without it, a reach-out made at 3am with no page open and no Telegram bot configured had nowhere
to go. She still passed the interrupt gate, still spent one of the two or three interruptions she
allows herself a day — and the message sat in memory until the daemon restarted. It is now always
filed in her inbox and shown the next time you open her room; this puts it on your desktop at the
time she said it.

```ini
NOTIFY_ENABLED=true      # the default; false mutes every character on this node
NOTIFY_BACKEND=auto      # auto · shell · libnotify · off
```

On by default, and each character can be muted on her own from the **Notify** toggle on her
switchboard tile. That toggle is never locked: with the house switch off it keeps her answer and
says that nothing will ring until the house is back on.

`auto` draws through the Electron desktop shell when one is running — those notifications are
clickable and open her room — and falls back to `notify-send` otherwise (on a Mac, to macOS's own
notifications; on Windows, to her tray icon's), which is the case that matters for a headless always-on install. On Debian/Ubuntu that is the `libnotify-bin` package.
With neither available she is not silenced, only quieter: everything is still in her inbox, and
the switchboard marks her tile.

**On Windows** (the installer's YuriOS) `auto` needs nothing installed either, but it does need her
tray icon: Windows shows a notification for an icon, so `yurios tray off` silences these too. If
none appear, allow YuriOS in Settings → System → Notifications, and check that Focus assist (**Do
not disturb** on Windows 11) is off.

**On a Mac** `auto` needs nothing installed. macOS files these notifications under **Script
Editor**, so they carry its icon, and clicking one doesn't open her room. If none appear, allow
Script Editor in **System Settings → Notifications** and check that Focus is off. macOS doesn't
tell YuriOS when it hides one.

Nothing here decides to interrupt you. That decision was made before this channel saw the line,
against a daily budget, by the same gate that has always made it. This is delivery.

### The inbox

`<vault>/state/inbox.json`, per character, untracked — what she *said* is already in her journal
and in git; this file only holds which of it you have actually seen. Entering her room marks
everything pending as seen and shows it under one *while you were away* rule. There is no dismiss
button: being in the room is the acknowledgement.

`GET /api/inbox` serves it, `POST /api/inbox/read` clears it, and each character's entry in
`GET /api/characters` carries an `unread` count so the switchboard can mark her tile — including
while her runtime is down, which is exactly when an old reach-out is most worth still seeing.

## Planned

Two more mediums are shaped on the same seam (`yurios/world/channels/base.py`) and not yet
implemented:

- **WhatsApp**, over a webhook transport.
- **A game-engine NPC API** — a websocket the engine connects to: player utterances in as text
  turns with scene context, `message` events out as dialogue, and the same avatar/expression
  events as animation cues. A game is another frontend and effector set, never a second brain.

## Writing your own

Implement `yurios/world/channels/base.py`'s `Channel`. Inbound, hand text to the shared turn
runner (or just `POST /api/chat` if you're out of process); outbound, subscribe to the event bus
and render `message` events, filtering the ones whose `channel` is your own.

A channel may declare a `claim` on credentials that can only be held once — the manager gives it
to the first runtime to start and reports the medium as held for the rest.
