"""The Telegram channel (SPEC §10.5) — she's in your pocket.

A thin adapter on the `base.Channel` contract, raw Bot API over httpx — no
bot-framework dependency for two HTTP calls:

  - **inbound**: one long-poll task on `getUpdates`. A text message from *the
    one configured chat* becomes an ordinary text turn (`rt.turns.run`), with
    a `typing…` chat action while she thinks. A photo becomes the same turn with
    a picture on it (SPEC §35) — downloaded, shrunk onto her upload shelf and
    handed to the model, when the model she runs on can see; when it cannot, she
    says so in words rather than ignoring what you sent. Telegram is an asynchronous
    inbox, so the channel never posts `user_present` — she is *reachable*
    there, not watched; the `user_message` signal each real message produces
    is what preempts the mind to ENGAGED.
  - **outbound**: one delivery task draining an EventHub subscription. Every
    committed assistant `message` — replies to any channel, greetings, and
    the mind's proactive lines — is sent to the chat, so a reach-out decided
    at 3pm lands on your phone even though no page is open. A selfie entry
    sends the PNG itself (the file is local; a chat client can't reach
    `/selfies/`). The sanctuary's telegram switch flips `sending_enabled` at
    runtime (routes/channels.py): inbound keeps working — she still reads you
    there — but nothing leaves for the chat while it's off.

Single-user discipline (the companion is one-on-one, SPEC §1): messages from
any chat but `TELEGRAM_CHAT_ID` are dropped, and that chat has to be a private
one. A private chat's id *is* the person's, so naming the chat names who may
speak; a group's id names a room, where everyone in it would share her hands and
read what she remembers about you. So a group is never paired, answered or
written to, and a group id refuses to start. With the id unset the channel
starts in **pairing mode**: it replies to the first message with the chat id
to put in `.env` and processes nothing — binding her to a stranger's DM by
accident is the failure this refuses.

One bot, one character: `getUpdates` is exclusive per token, so each character
gets her own credentials — `TELEGRAM_BOT_TOKEN_<ID>` / `TELEGRAM_CHAT_ID_<ID>`,
resolved per runtime in `world/host.py` — and the adapter carries the name of
its own chat-id variable so pairing mode asks for hers.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import logging
import re
from pathlib import Path

import httpx

from yurios.world.turns import EmptyReply

from .base import Channel

log = logging.getLogger("world.telegram")

API_BASE = "https://api.telegram.org"
POLL_TIMEOUT_S = 50          # Telegram's long-poll window
RETRY_BACKOFF_S = 3.0        # after a network error; polling is idempotent
MAX_MESSAGE_CHARS = 4096     # Telegram's hard sendMessage cap


def _is_private_id(chat_id: str) -> bool:
    """Whether a chat id can be one person's: groups and channels are negative
    numbers, or an `@name`."""
    return chat_id.isascii() and chat_id.isdigit()


def _bubbles(text: str) -> list[str]:
    """Blank-line-separated paragraphs, empties dropped: one message each."""
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


class TelegramChannel(Channel):
    name = "telegram"

    def __init__(self, token: str, chat_id: str = "", *,
                 selfie_dir: Path | None = None,
                 chat_id_env: str = "TELEGRAM_CHAT_ID",
                 sending_enabled: bool = False,
                 allow_groups: bool = False,
                 api_base: str = API_BASE,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.token = token
        self.chat_id = str(chat_id or "").strip()
        self.selfie_dir = selfie_dir
        # which variable pairing mode should name. With more than one character
        # in the house each has her own bot, so the answer is hers —
        # TELEGRAM_CHAT_ID_MIA, not the shared TELEGRAM_CHAT_ID (SPEC §10.5).
        self.chat_id_env = chat_id_env or "TELEGRAM_CHAT_ID"
        self.allow_groups = bool(allow_groups)
        self.api_base = api_base
        self._transport = transport          # tests inject a MockTransport
        # Telegram turns always answer where they arrived. This controls only
        # cross-chat copies from the browser, voice, CLI and API.
        self.sending_enabled = sending_enabled
        self.rt = None
        self._client: httpx.AsyncClient | None = None
        self._tasks: list[asyncio.Task] = []
        self._queue: asyncio.Queue | None = None
        # per-chat session ids, this process's lifetime: her *memory* is the
        # Vault; this only keeps the short conversation window stitched.
        self._sessions: dict[str, str | None] = {}

    # ---- lifecycle ----

    @property
    def claim(self) -> tuple[str, str]:
        """One bot, one character. Telegram's getUpdates is exclusive per token,
        so the chat belongs to whichever character starts first; give a second
        character its own TELEGRAM_BOT_TOKEN to reach her there too."""
        return (self.name, self.token)

    async def start(self, rt) -> str:
        if self.chat_id and not self.allow_groups and not _is_private_id(self.chat_id):
            raise ValueError(
                f"{self.chat_id_env} is a group or channel, not a private chat. "
                "Clear it, restart, and message the bot directly — or set "
                "TELEGRAM_ALLOW_GROUPS=true if this group is intentionally yours")
        self.rt = rt
        self._client = httpx.AsyncClient(
            base_url=f"{self.api_base}/bot{self.token}",
            timeout=httpx.Timeout(POLL_TIMEOUT_S + 10, connect=10),
            transport=self._transport)
        me = await self._api("getMe")        # validates the token, loudly, now
        self._queue = rt.hub.subscribe(viewer=False)
        self._tasks = [
            asyncio.create_task(self._poll(), name="telegram-poll"),
            asyncio.create_task(self._deliver(), name="telegram-deliver"),
        ]
        who = "@" + me.get("username", "?")
        return who if self.chat_id else f"{who} · pairing ({self.chat_id_env} unset)"

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._queue is not None and self.rt is not None:
            self.rt.hub.unsubscribe(self._queue)
            self._queue = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ---- the Bot API ----

    async def _api(self, method: str, **params):
        resp = await self._client.post(f"/{method}", json=params)
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"telegram {method}: "
                               f"{data.get('description', resp.status_code)}")
        return data["result"]

    # ---- inbound: long poll → text turns ----

    async def _poll(self) -> None:
        offset = None
        while True:
            try:
                updates = await self._api(
                    "getUpdates", timeout=POLL_TIMEOUT_S,
                    allowed_updates=["message"],
                    **({"offset": offset} if offset is not None else {}))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — the net flaps; polling resumes
                log.warning("telegram poll error (retrying): %s", e)
                await asyncio.sleep(RETRY_BACKOFF_S)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    await self._handle_update(update)
                except asyncio.CancelledError:
                    raise
                except Exception:   # one bad message never stops the inbox
                    log.exception("telegram update failed")

    async def _handle_update(self, update: dict) -> None:
        msg = update.get("message") or {}
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if not chat_id:
            return
        if not self.allow_groups and msg["chat"].get("type") != "private":
            log.warning("telegram: ignoring a message from a group; message the "
                        "bot in a private chat (or set TELEGRAM_ALLOW_GROUPS=true)")
            return
        if not self.chat_id:                 # pairing mode: introduce, bind nothing
            log.warning("telegram: message from chat %s but %s is unset — set "
                        "%s=%s to pair", chat_id, self.chat_id_env,
                        self.chat_id_env, chat_id)
            await self._api("sendMessage", chat_id=chat_id, text=(
                "This companion isn't paired yet. If this is your bot, set "
                f"{self.chat_id_env}={chat_id} in its .env and restart."))
            return
        if chat_id != self.chat_id:          # one person, one chat (SPEC §1)
            log.warning("telegram: ignoring message from unconfigured chat %s",
                        chat_id)
            return
        # A photo arrives as `photo` (compressed, several sizes) or as a
        # `document` (sent uncompressed), and its words — when there are any —
        # arrive as the caption rather than as text.
        text = msg.get("text") or msg.get("caption") or ""
        picture = None
        if self._picture_file(msg) is not None:
            if not self.rt.image_input:
                await self._api("sendMessage", chat_id=chat_id, text=(
                    "(I can't see pictures with the model I'm running — "
                    "tell me about it instead?)"))
                return
            picture = await self._take_photo(msg)
            if picture is None:                  # the download failed; say so
                await self._api("sendMessage", chat_id=chat_id, text=(
                    "(That picture didn't come through — try sending it again?)"))
                return
        if not text and picture is None:
            await self._api("sendMessage", chat_id=chat_id,
                            text="(I can only read text and pictures here, for now.)")
            return
        await self._api("sendChatAction", chat_id=chat_id, action="typing")
        try:
            result = await self.rt.turns.run(
                text, channel=self.name, session_id=self._sessions.get(chat_id),
                image_id=picture.id if picture else None)
        except EmptyReply as e:              # silence reads as being ignored; say so
            await self._api("sendMessage", chat_id=chat_id, text=(
                f"(No reply came back — {e.why}. Try sending it again?)"))
            return
        self._sessions[chat_id] = result["session_id"]
        # the reply itself arrives via _deliver — one outbound path, no echoes

    # ---- outbound: the hub → the chat ----

    async def _deliver(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                await self._deliver_event(event)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — a dropped line, not a dead channel
                log.warning("telegram delivery failed: %s", e)

    async def _deliver_event(self, event: dict) -> None:
        """Send one hub event to the chat, if it's hers to hear: committed
        assistant lines only (drafts and puppet traffic stay in the room).
        Telegram replies always return here; other origins require opt-in."""
        if not self.chat_id:
            return
        if event.get("type") != "message" or event.get("role") != "assistant":
            return
        if event.get("channel") != self.name and activity.quiet(getattr(self.rt, "cfg", None)):
            return
        if event.get("channel") != self.name and not self.sending_enabled:
            return
        text = event.get("text", "")
        image = self._selfie_path(event.get("image_url"))
        if image is not None:
            await self._send_photo(image, caption=text)
            return
        if not text:
            return
        # A blank line is where she hit send (SPEC §10.5): each paragraph is
        # its own bubble, the way a person double- and triple-texts. Each
        # bubble is still cut at Telegram's cap.
        for bubble in _bubbles(text):
            for i in range(0, len(bubble), MAX_MESSAGE_CHARS):
                await self._api("sendMessage", chat_id=self.chat_id,
                                text=bubble[i:i + MAX_MESSAGE_CHARS])

    # ---- inbound pictures (SPEC §35) ----

    def _picture_file(self, msg: dict) -> dict | None:
        """The file object to fetch, if this message is (or carries) a picture.

        `photo` is Telegram's compressed ladder, smallest first — the last entry
        is the biggest, and the biggest is the one worth showing her, because the
        shelf re-encodes it down to `CHAT_IMAGE_MAX_PX` anyway (world/uploads.py).
        A `document` is the same picture sent uncompressed, and refusing that
        would mean "I can see your photos unless you sent them properly"."""
        photos = msg.get("photo")
        if isinstance(photos, list) and photos:
            return max(photos, key=lambda p: p.get("file_size") or p.get("width") or 0)
        document = msg.get("document")
        if isinstance(document, dict) and \
                str(document.get("mime_type", "")).startswith("image/"):
            return document
        return None

    async def _take_photo(self, msg: dict):
        """Download the picture and put it on her shelf. None on any failure —
        the caller answers in words, because a picture that vanished silently is
        the one thing worse than one that was refused."""
        file = self._picture_file(msg) or {}
        size = file.get("file_size") or 0
        if size and size > self.rt.cfg.upload_max_bytes:
            log.warning("telegram: picture is %d bytes, over UPLOAD_MAX_BYTES", size)
            return None
        try:
            described = await self._api("getFile", file_id=file["file_id"])
            # The file itself is served off a different path than the API, so
            # this is the one absolute URL this adapter builds by hand.
            max_bytes = self.rt.cfg.upload_max_bytes
            raw = bytearray()
            async with self._client.stream(
                    "GET",
                    f"{self.api_base}/file/bot{self.token}/{described['file_path']}"
            ) as response:
                response.raise_for_status()
                declared = int(response.headers.get("content-length") or 0)
                if declared and declared > max_bytes:
                    log.warning("telegram: picture is %d bytes, over UPLOAD_MAX_BYTES",
                                declared)
                    return None
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > max_bytes:
                        log.warning("telegram: picture exceeded UPLOAD_MAX_BYTES (%d)",
                                    max_bytes)
                        return None
                    raw.extend(chunk)
            data = bytes(raw)
        except asyncio.CancelledError:
            raise
        except Exception as e:      # noqa: BLE001 — a flaky net, an expired id
            log.warning("telegram: could not fetch the picture (%s)", e)
            return None
        try:
            return await self.rt.save_upload(data)
        except Exception as e:      # noqa: BLE001 — not an image, a full disk
            log.warning("telegram: could not keep the picture (%s)", e)
            return None

    def _selfie_path(self, image_url: str | None) -> Path | None:
        """A `message` with an image carries a local `/selfies/<name>` URL;
        resolve it against the selfie dir (jailed, like the route is)."""
        if not image_url or self.selfie_dir is None:
            return None
        base = self.selfie_dir.resolve()
        path = (base / Path(image_url).name).resolve()
        return path if path.parent == base and path.is_file() else None

    async def _send_photo(self, path: Path, caption: str) -> None:
        resp = await self._client.post(
            "/sendPhoto",
            data={"chat_id": self.chat_id, "caption": caption[:1024]},
            files={"photo": (path.name, path.read_bytes(), "image/png")})
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"telegram sendPhoto: {data.get('description')}")
