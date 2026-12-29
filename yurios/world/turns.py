"""Channel-agnostic text turns (SPEC §10.5) — the inbound half of the seam.

The voice route owns the *audio* turn: mic → STT → `TurnController` → TTS,
with barge-in and latency masking. Every other medium — the terminal, Telegram,
a plain HTTP caller, one day a game engine's NPC — is a **text** conversation,
and they all share this one runner. It is the YuriOS frontend rule
("user input becomes a `user_message` signal; frontends talk to the host,
never to the brain directly") made concrete: a channel hands text in here and
renders `message` events off the EventHub; it never touches the brain.

One turn, end to end, mirroring the voice route's forks minus the audio:

  - the user's line joins the transcript (`message` on the hub) and the
    SignalBus (`user_message` — the mind's ENGAGED preempt, SPEC §15.3);
  - `turn_started`/`turn_ended` bracket the turn (the mind knows she's talking);
  - brain tokens stream through the `EmotionParser`: tags drive the face on the
    puppet lane (`controller.set_expression`, voice fork #5) and are stripped
    from the shown text; the clean text accumulates token by token with its line
    breaks kept (§10.5) — a text is shown as it was written — and goes out as a
    `draft` on the hub a sentence or a line at a time (`_Drafts`). The parser
    runs here with `strip_narration=False`: dropping `*she leans in*` is a rule
    about what reaches TTS, and on the page it took words out of the middle of
    her sentences (§9.7);
  - a clean turn persists the *verbatim* reply (tags kept, B2's corpus rule),
    commits the shown text as a `message`, and tees `turn_committed` onto the
    bus (the mind's REFLECT share: world model, promise extraction);
  - a mid-stream failure publishes `draft_cancel` and leaves **no trace** —
    no transcript entry, no persist, no signal (B2 §4.4's rule, kept).

Turns from every text channel serialise on one lock: the persist path and the
session store aren't concurrent-safe, and one companion holds one conversation
at a time. The voice route's turns are per-connection and already torn down
before a new one starts; text turns simply queue behind each other.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import datetime
import logging
import re
import sys
from contextlib import nullcontext
from typing import NoReturn

from yurios.app.conversation_style import instructions
from yurios.app.core.assemble import reply_length_note, soul_preamble
from yurios.mind import together
from yurios.app.providers.admission import InferenceAdmission, person_waiting
from yurios.app.providers.usage import ACTED, LAST_STREAM, unanswered
from yurios.desktop.voice.emotion import EmotionParser

from .thoughts import viewer

log = logging.getLogger("world.turns")


def _text_of(chunks: list[str]) -> str:
    """The shown text: line breaks kept, the gap a stripped tag leaves closed.

    `[happy] Hey. [tender] I missed you.` shows as `Hey. I missed you.` — the
    parser drops the tag and both spaces around it survive; runs of spaces
    collapse, and a line never starts or ends with one. Newlines stay: a
    text is shown as it was written (§10.5).

    The gap closes vertically too, and for the same reason. Some of what the
    parsers strip is a *whole line* — `*she reaches for her desk*`, a bracketed
    stage direction like `[warm, settling in]`, a `[[append_note {…}]]` marker
    the tool loop consumed — and what is left of that line is its two newlines.
    Three or four of those in a row is the dead space she never wrote: the model
    put a beat there, not a hole. So a run of blank lines collapses to one,
    which is the paragraph break it meant and the only one markdown renders
    anyway. Single breaks are untouched — three lines are still three bubbles.

    One break is *added*, deliberately. A stage direction that opens a line and
    is followed by speech on the same line — `*She nods.* Less frequent.` — is
    hard to read as two things: the action vanishes into the sentence it was
    meant to frame, and the room renders one italic clause running straight into
    her words. So it goes on its own line (`_ACTION_THEN_SPEECH`), which is what
    the shape means. Her verbatim text is untouched: this is the *shown* text,
    and the corpus keeps what the model actually wrote (§10.5)."""
    text = re.sub(r"[ \t]{2,}", " ", "".join(chunks))
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    text = _ACTION_THEN_SPEECH.sub(_break_after_action, text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


#: A line that opens with one or more `*stage directions*` and carries on with
#: speech on the same line. Group 1 is the run of actions (and the spaces after
#: them), group 2 the speech; the shown text puts one newline between them. A
#: line that is *only* an action does not match — there is no speech to move —
#: and nothing mid-sentence does: this is anchored at the start of a line,
#: because a leading action is the one that frames a reply. The asterisks hug
#: their words, as markdown's emphasis does, so a list bullet (`* item with
#: *emphasis*`) is never mistaken for one.
_ACTION_THEN_SPEECH = re.compile(
    r"^((?:\*(?=\S)[^*\n]+(?<=\S)\*[ \t]*)+)(\S.*)$", re.M)

#: What makes a leading `*…*` narration rather than an emphasised word: more
#: than one word (`*leans in*`), or a clause that ends (`*Sighs.*`). A lone word
#: — `*Really* nice` — is emphasis on the sentence it opens, and splitting it off
#: would strand it on a line of its own.
_NARRATION = re.compile(r"\s|[.!?…,;:—]$")


def _break_after_action(m: re.Match[str]) -> str:
    actions = m.group(1).rstrip()
    if not any(_NARRATION.search(a) for a in re.findall(r"\*([^*\n]+)\*", actions)):
        return m.group(0)
    return actions + "\n" + m.group(2)

#: Sentence enders and the line break. Cadence only — this decides when the room
#: gets a repaint, never what it shows — so `Dr.` flushing early costs one event
#: and nothing else. That is why it is this and not the sentence cutter.
_BOUNDARY = re.compile(r"[.!?…\n]")

#: Her own lines in a row, unanswered, past which the room does not need
#: another one. Two bubbles into silence is already a question; a third is
#: talking to a wall (SPEC §9.8).
GREET_MAX_UNANSWERED = 2

#: A conversation that spoke inside this window is live, and a greeting for it
#: would be a re-introduction ("there you are") in the middle of a thread. Five
#: minutes of silence is a room you left; twenty seconds is a page reload.
GREET_QUIET_S = 300.0

#: How much unpublished text may pile up before a draft goes out regardless.
#: Prose that offers no boundary — a URL, a code block, a model that forgot its
#: punctuation — still streams instead of arriving whole at commit.
DRAFT_FLUSH_CHARS = 120



def report_turn(rt, what: str, *args) -> None:
    """Tell her connection watch how a turn through her model went (SPEC §31.5).
    A route test's runtime may have none; a watch that fails never fails a turn."""
    watch = getattr(rt, "connection", None)
    if watch is None:
        return
    try:
        getattr(watch, what)(*args)
    except Exception:              # noqa: BLE001
        log.exception("connection watch: %s", what)

class _Drafts:
    """The draft cadence: what the room sees while she is still typing (§10.5).

    Every `draft` carries the whole reply so far, not a delta, so one per token
    sends the text again for every token — quadratic bytes on a bus whose queues
    are bounded at 256 and *drop* when full (`kernel/hub.py`). The drop does not
    land politely on drafts: it lands on whatever is published next, which at the
    end of a turn is her committed `message`. A long reply to a backgrounded tab
    could stream and then never commit, logged at debug and nowhere else. It is
    one bus per subscriber, so every open tab, the CLI and the dashboard each pay
    it.

    So the tokens accumulate one by one — that is what keeps her line breaks —
    and a draft goes out on a sentence, a line break, or once the unpublished
    tail reaches `DRAFT_FLUSH_CHARS`. Roughly one event per line or sentence,
    which is the cadence a reader perceives anyway.
    """

    def __init__(self, hub, *, enabled: bool = True, again: str | None = None,
                 first_word=None):
        self.hub = hub
        self.enabled = enabled          # a cold open shows its own text instead
        # the line a redo is streaming into (SPEC §39.5): every room draws the
        # draft *in* that line, not as a new bubble under it
        self.tag = {"again": again} if again else {}
        self.shown: list[str] = []      # clean text, tags stripped, breaks kept
        self._unpublished = 0
        # called once, as her first words reach the room: the typing dots have
        # done their job the moment there is something to read (§2.6)
        self._first_word = first_word
        self.reasoning: dict | None = None

    def push(self, speakable: str) -> None:
        """Accumulate one token's shown text, publishing if it closes a beat."""
        self.shown.append(speakable)
        self._unpublished += len(speakable)
        if _BOUNDARY.search(speakable) or self._unpublished >= DRAFT_FLUSH_CHARS:
            self.flush()

    def flush(self) -> None:
        """Publish the tail if anything is unpublished. Called once more when the
        stream ends, so the room never sits on a draft cut mid-sentence while the
        commit waits behind a memory-extractor call."""
        if self._unpublished and self.enabled:
            self.hub.publish("draft", {"text": self.text, **self.tag})
            if self._first_word is not None:
                first, self._first_word = self._first_word, None
                first()
        self._unpublished = 0

    @property
    def text(self) -> str:
        return _text_of(self.shown)


class RuntimeStopping(RuntimeError):
    """A request arrived after this character began shutting down."""


class NotSwipeable(Exception):
    """A line whose reply cannot be asked again (SPEC §39.1): not hers, not a
    reply she made in a turn, not from a room, or no longer the last thing said."""


class NotUnanswered(Exception):
    """A line that cannot be sent again or deleted (SPEC §2.6): not yours, or
    answered — only a line whose turn never happened can be."""


class EmptyReply(RuntimeError):
    """The model answered with nothing to show — a turn that didn't happen (SPEC §10.5).

    It used to be rolled back and then *returned*, as a success with no
    message in it, so the page drew nothing and the log said nothing: from the
    chair, she had just ignored you. It is a failure like any other now, and
    `why` is the provider's reason in words (usage.StreamTally) — a refusal, a
    reasoning pass that spent the whole reply budget, or plain silence."""

    def __init__(self, why: str):
        self.why = why
        super().__init__(unanswered(why))


class TextTurns:
    """The one text-turn runner every channel shares (built once, on Runtime)."""

    def __init__(self, rt):
        self.rt = rt
        self._lock = asyncio.Lock()
        #: the last `typing` we published, so one turn announces itself once (§2.6)
        self._typing_on = False

    def _typing(self, on: bool) -> None:
        """Say that she is composing, and stop saying it (SPEC §2.6).

        The dead air between your line and her first word is where a slow local
        model lives: a CPU spends a minute on prefill and a reasoning pass
        before the first `draft`, and the only thing saying so used to be the
        composer's own busy button — which means "your line went out", not "she
        is writing". So the turn says it, on the bus, as a `typing` event: every
        room shows the same dots, and a room opened mid-turn learns it from the
        sticky replay instead of guessing.

        Published only when it changes, so the two callers (the stream starting,
        and her first words landing) cannot put two `off`s on the wire for one
        turn. It is sticky, so the `finally` in `_pump` is load bearing: an `on`
        with no matching `off` would show her typing at a turn nobody is running,
        in every open room, until the next one."""
        if on == self._typing_on:
            return
        self._typing_on = on
        self.rt.hub.publish("typing", {"on": on}, sticky="typing")

    def greet_is_moot(self, session_id: str) -> bool:
        """Would a greeting for this session say nothing? (SPEC §9.8)

        Asked *before* the inference gate, not after. A quiet greeting makes no
        model call, so it has no business queueing behind whatever she is
        already generating: on a local model that queue is minutes, and the room
        holds the composer for the whole of it — a page reload asked for a hello
        and the room went busy instead. A session greeted this run and a viewer
        who never left (an SSE flap mints a new id inside a short rejoin) are
        both quiet.

        The flap case marks her greeted here, as the same branch does under the
        lock: knowing there is nothing to say is all that branch needs, and the
        gate is not what makes it true."""
        if not activity.allowed(self.rt.cfg, "autonomy") or activity.quiet(self.rt.cfg):
            return True
        if (self.rt.autonomous and self.rt.brain.state.store.style.policy(
                self.rt.clock.now())["interruptions"] == "quiet"):
            return True
        if session_id in self.rt.greeted:
            return True
        if self.rt.still_in_the_room():
            self.rt.greeted.add(session_id)
            return True
        # A conversation that spoke a moment ago is not an arrival. Every restart
        # empties `greeted`, so without this a page reload in the middle of a
        # thread gets an opener — and an opener that says "there you are" while
        # you are still in the sentence you were typing (SPEC §9.8).
        if self._spoke_recently():
            self.rt.greeted.add(session_id)
            return True
        # …and nobody wants a third bubble into a silence. Her own unanswered
        # run is a question already asked; the mind is where the answer to
        # "what do I do with that" belongs (journal, a goal, a note she keeps),
        # not another line into the room (SPEC §9.8).
        if self._unanswered_run() >= GREET_MAX_UNANSWERED:
            self.rt.greeted.add(session_id)
            return True
        return False

    def _unanswered_run(self) -> int:
        """How many of her lines trail the last thing you said. Read from the
        ring, newest first: anything of hers above the last user line is a
        bubble nobody picked up."""
        count = 0
        for entry in reversed(self.rt.transcript):
            role = entry.get("role")
            if role == "user":
                break
            if role != "assistant" or not (entry.get("text") or "").strip():
                continue
            if entry.get("origin") == "murmur":
                # Said to herself, not to you: it wants nothing back, so it is
                # not a question stacking up (SPEC §9.8, §15.5).
                continue
            count += 1
        return count

    def _spoke_recently(self) -> bool:
        """Did either of them say something inside `GREET_QUIET_S`? Read from the
        transcript ring, which is seeded from disk at boot, so a restart does not
        make a live conversation look like a new arrival either."""
        for entry in reversed(self.rt.transcript):
            if entry.get("role") not in ("user", "assistant"):
                continue
            if not (entry.get("text") or "").strip():
                continue
            try:
                said = datetime.datetime.fromisoformat(str(entry.get("ts") or ""))
            except (TypeError, ValueError):
                return False
            return (self.rt.clock.now() - said.timestamp()) < GREET_QUIET_S
        return False

    async def greet(self, *, channel: str,
                    session_id: str | None = None) -> dict:
        """She speaks first, in text (SPEC §7, §9.3) — the voice route's greeting
        fork with the audio taken out.

        The same three properties the voice path has, for every text channel:
        the opener comes from `brain.stream_greeting` (which plays `BOOTSTRAP.md`'s
        authored cold open on the first-ever arrival, then retires it, §5.4); it
        is committed as a **proactive** message, because she was not answering
        anything; and it is never persisted as a turn — an opener is not a turn
        the user took, so it leaves no journal entry and no corpus line.

        Greeting is once per session per run, checked and marked under the turn
        lock: a terminal that reconnects to a conversation it is already having
        is not a new arrival (the voice route's `rt.greeted`, shared with it so
        opening the CLI beside a live headset cannot greet twice). Returns
        {"session_id": …, "message": entry-or-None}; `None` means she was
        already greeted this run, or said nothing."""
        rt = self.rt
        async with self._lock:
            if rt.stopping.is_set():
                raise RuntimeStopping("character is stopping")
            session_id = rt.brain.resolve_session(session_id)
            # Asked again under the lock: the route asks first so a quiet
            # greeting never waits on the gate, but a turn may have landed
            # while this one queued — and every caller of `greet`, not only
            # the web route, owes the same rules (§9.8): greeted already, a
            # flap, a live thread, or two of her lines already unanswered.
            if self.greet_is_moot(session_id):
                return {"session_id": session_id, "message": None}
            # NOT marked greeted yet: a greeting that dies mid-stream is a
            # greeting that did not happen, and rolls back like every other turn
            # here. Marking on entry meant one failed stream cost her the
            # opener for the whole run. The turn lock serialises this method, so
            # the check above cannot race with the mark below.
            await rt.model_ready()             # her model waking (§2.4), as in `run`
            await rt.camera_done()          # the §7.6 door, as in `run`
            rt.turn_started(proactive=True)
            # A cold open is a scene, not an utterance: what she shows is the
            # card's text, whole, and the parser below only decides what a voice
            # would have said of it (the voice route's rule, §5.4).
            cold = rt.brain.cold_open()
            if cold:
                rt.hub.publish("draft", {"text": cold})
            # A text turn keeps her narration: `*she leans in*` is how she
            # shows a feeling in writing, and §9.7 already keeps the
            # spoken-style block off this prompt for that reason. Only TTS
            # strips it — there it would be read aloud.
            parser = EmotionParser(default=rt.cfg.expression_default,
                                   strip_narration=False)
            drafts = _Drafts(rt.hub, enabled=not cold)   # …unless the text is given
            prev_events = 0
            try:
                async for token in rt.brain.stream_greeting(session_id):
                    speakable = parser.push(token)
                    while len(parser.events) > prev_events:
                        rt.controller.set_expression(
                            parser.events[prev_events].expression, 1.0, reset_ms=0)
                        prev_events += 1
                    if speakable:
                        drafts.push(speakable)
                tail = parser.finish()
                if tail:
                    drafts.shown.append(tail)
                drafts.flush()
                # The stream finished, so she has now greeted this session — whether
                # or not it produced text. A silent-but-clean greeting is still an
                # arrival; only a failure above (which raised) leaves it un-marked.
                rt.greeted.add(session_id)
                entry = None
                text = cold or drafts.text
                if text:
                    entry = rt.post_message("assistant", text,
                                            proactive=True, channel=channel,
                                            session_id=session_id)
            except Exception:
                # nothing was committed and nothing was appended (a greeting
                # never puts a user line in the window), so there is nothing to
                # roll back — the draft simply never becomes a message.
                rt.hub.publish("draft_cancel", {})
                log.exception("text greeting failed mid-stream (channel %s)", channel)
                raise
            finally:
                rt.turn_ended()

            return {"session_id": session_id, "message": entry}

    async def contribute(self, key: str, revision: int, retry: str, text: str, *,
                         desk=None, session: str = "", admission: InferenceAdmission | None = None) -> dict:
        """A Together turn (SPEC §43.4) shares model admission and the park gate.
        Its only write is the shared thread, never a session, tool call or signal.
        """
        rt = self.rt
        async with person_waiting(), admission or nullcontext(), self._lock:
            if rt.stopping.is_set():
                raise RuntimeStopping("character is stopping")
            item = await asyncio.to_thread(rt.activities.read, key)
            if retry in item["requests"]:
                return item
            if item["revision"] != revision or item["status"] != "active":
                raise together.Conflict("This thread changed. Reload before sending.")
            await rt.model_ready()
            await rt.camera_done()
            rt.turn_started()
            try:
                state = rt.brain.state
                cue = text or "Take the next turn yourself. Add something new to our activity."
                messages, sources = await together.prompt(
                    item, cue, vault=rt.cfg.vault_dir, desk=desk,
                    knowledge=rt.mind.knowledge if rt.mind else None)
                soul = await asyncio.to_thread(state.soul_loader.load)
                preamble = soul_preamble(soul, user_name=rt.cfg.user_name, full=False)
                messages[0]["content"] = preamble + "\n\n" + messages[0]["content"]
                if session and not state.sessions.get(session):
                    session = ""
                style = state.store.style.view(rt.clock.now(), session, rt.cfg.reply_length)
                values = style["effective"]
                messages[-1]["content"] += ("\n" + instructions(values) + "\n"
                                             + reply_length_note(values["reply_length"]))
                raw = "".join([token async for token in state.chat.stream(
                    messages, temperature=rt.cfg.temperature, max_tokens=rt.cfg.max_reply_tokens,
                    **({"activity_purpose": "reply"} if getattr(rt.cfg, "_activity", None) else {}))])
                draft = together.contribute(item, text, raw, rt.cfg.companion_name, sources)
                saved = await asyncio.to_thread(rt.activities.save, draft, retry)
                ids = {r["id"] for r in style["items"] if r["scope"] == "reply"}
                if ids:
                    state.store.style.consume(ids)
                    rt.hub.publish("style", {})
                return saved
            finally:
                rt.turn_ended()

    async def run(self, text: str, *, channel: str,
                  admission: InferenceAdmission | None = None,
                  session_id: str | None = None,
                  client_id: str | None = None,
                  image_id: str | None = None,
                  replaces: str | None = None,
                  speaker: dict | None = None) -> dict:
        """Drive one text turn. Returns {"session_id": …, "message": entry}
        (`message` is None for an empty reply). Raises on a mid-stream brain
        failure — the caller decides how to surface it; nothing was committed.

        `speaker` is an optional `{id, name, is_user}` descriptor (SPEC §40.9).
        When omitted, the turn belongs to the human user. When `is_user` is
        False (another resident speaking in a shared World), the line is
        attributed in the transcript, prompt, and Vault without firing a human
        `user_message` preempt or writing into `USER.md`.

        `image_id` is a picture the sender put on the shelf first
        (`POST /api/uploads`, SPEC §35). It rides two lanes from here: the
        transcript entry carries its URL, so every room shows what was sent, and
        the brain gets the bytes for this one prompt. An id that no longer
        resolves raises `LookupError` rather than quietly sending the words
        alone — a picture that silently didn't arrive is the worst of the three
        outcomes.

        `replaces` is a line of yours whose turn never happened, being sent
        again (SPEC §2.6): it leaves the conversation the moment this one is
        drawn, under the same lock — so the words are on the page throughout,
        and a send refused before then leaves the old line where it was."""
        rt = self.rt
        attachment = None
        if image_id:
            attachment = rt.uploads.get(image_id)
            if attachment is None:
                raise LookupError(f"no such picture: {image_id}")
        # You are waiting before both the HTTP queue and the turn lock,
        # which her last turn's memory write may still hold. Her memory
        # work, on any character here, gives way to you (SPEC §2.6). Another
        # resident's line is not a person waiting.
        is_user = not isinstance(speaker, dict) or bool(speaker.get("is_user", True))
        async with person_waiting(is_user), admission or nullcontext(), self._lock:
            if rt.stopping.is_set():
                raise RuntimeStopping("character is stopping")
            if replaces:
                # checked again under the lock: another room may have sent or
                # deleted it since the route looked
                await asyncio.to_thread(rt.unanswered_line, replaces)
            session_id = rt.brain.resolve_session(session_id)
            user_entry = rt.post_message("user", text, channel=channel,
                                         client_id=client_id,
                                         session_id=session_id,
                                         image_url=attachment.url
                                         if attachment else None,
                                         speaker=speaker)
            if replaces:
                rt.discard_line(replaces)
            committed: list[bool] = []
            try:
                return await self._answer(user_entry, text, attachment, committed,
                                          session_id=session_id, channel=channel,
                                          client_id=client_id, speaker=speaker)
            except BaseException:
                # The turn on your line broke, was stopped, or came back empty.
                # The line stays — you said it — and every room is told it
                # never got its answer, so it can be sent again or deleted.
                # Not once the turn committed: her reply is drawn by then, and
                # a failure in filing it is not a line of yours left unanswered.
                if not committed:
                    rt.mark_unanswered(user_entry["id"])
                raise

    async def _answer(self, user_entry: dict, text: str, attachment,
                      committed: list[bool], *, session_id: str, channel: str,
                      client_id: str | None,
                      speaker: dict | None = None) -> dict:
        """The rest of `run`, once your line is drawn: her reply to it.
        `committed` gains an entry the moment the turn can no longer fail back."""
        rt = self.rt
        is_user = not isinstance(speaker, dict) or bool(speaker.get("is_user", True))
        if is_user:
            rt.signals.post("user_message", {"text": text}, source=channel)
        # A selfie may be holding her brain's VRAM right now (§7.6): wait
        # at the door rather than loading the chat model back onto a card
        # the render hasn't finished with. Her line is already in the chat
        # above, so the wait is visible as her thinking, not as a freeze.
        # BEFORE `turn_started`, always: the park's quiet gate waits on
        # that very counter, so a turn that announced itself and then
        # blocked here would be waiting on a park waiting on it.
        #
        # And before either, her model has to be there at all. After a restart
        # it is loading — minutes, the first time — and a turn that arrived then
        # used to fail on the spot. It waits instead, and the room reads "waking
        # up" with how far the load has got (§2.4), not an error.
        await rt.model_ready()
        await rt.camera_done()
        rt.turn_started(proactive=not is_user)
        try:
            # The image part is the brain's business, not the runner's: what
            # this passes is the data url, and only when there is one, so a
            # brain seam that never heard of pictures (the route tests' fake)
            # keeps its two-argument signature.
            reply_kw: dict = {}
            if attachment:
                reply_kw["image"] = rt.uploads.data_url(attachment)
            if speaker is not None:
                reply_kw["speaker"] = speaker
            raw, drafts = await self._pump(
                rt.brain.stream_reply(session_id, text, **reply_kw),
                session_id=session_id, channel=channel, client_id=client_id,
                user_reply=is_user)

            entry = None
            reply = drafts.text
            if not reply and not ACTED.get():
                self._empty(session_id, channel)
            # No words, but a hand ran: the act is the reply. It is committed —
            # her memory keeps the call, REFLECT gets its outcome — and nothing
            # is drawn, because the tool row already is. Failing it would ask
            # for a retry that does the act a second time.
            if reply:
                # `reply_to` names the request this answers, so the room that sent
                # it — and only that room — can release its composer on this line
                # rather than on the request's return (§10.5). Not `client_id`:
                # that key is the *user* line's, and the column confirms a pending
                # line by it.
                entry = rt.post_message("assistant", reply, channel=channel,
                                        session_id=session_id, reply_to=client_id,
                                        reasoning=drafts.reasoning)
        finally:
            # Posted before `turn_ended` (SPEC §7.7): a background research run
            # waiting on `wait_no_turn` always lands under this reply, never
            # above it.
            rt.turn_ended()
        rt.committing()                    # Stop waits for the rest (§29.5)
        committed.append(True)
        # Persisting is another model call — the memory extractor's — and it
        # runs *after* `turn_ended`, so as far as the parker is concerned the
        # room has already gone quiet. Held, so a render that starts in this
        # gap waits for it instead of unloading the model it is talking to
        # (§7.6). No `wait` first: the turn came through the gate at the
        # top, and this is the same turn.
        persist_kw = {"speaker": speaker} if speaker is not None else {}
        # Her reply is on screen and the request is still open: what is left is
        # the memory write, and it holds the one inference gate while it runs.
        # Name it, so a room waiting on the next thing she says can read
        # "writing in her journal" instead of dots that mean "composing".
        async with rt.busy("writing in her journal"), rt.park_gate.hold():
            tool_outcomes = await rt.brain.persist(
                session_id, text, "".join(raw), **persist_kw)
        if entry:
            rt.turn_filed(entry["id"])     # now it can be rated (§37.1)
        sig_payload: dict = {"text": text, "reply": reply,
                             "tool_outcomes": tool_outcomes}
        if speaker is not None:
            sig_payload["speaker"] = speaker
        rt.signals.post("turn_committed", sig_payload, source=channel)
        selfies = rt.selfies.active_ids(client_id) if rt.selfies else []
        return {"session_id": session_id, "message": entry,
                "user_message": user_entry, "active_selfies": selfies}

    async def _pump(self, agen, *, session_id: str, channel: str,
                    client_id: str | None,
                    again: str | None = None,
                    user_reply: bool = True) -> tuple[list[str], _Drafts]:
        """Stream one reply into the room: tags to the face, clean text out as
        drafts. Returns the model's own tokens and the drafts. A stream that
        fails is cancelled on the page and rolled back in the brain, and raises;
        the caller brackets `turn_started` / `turn_ended` around this and the
        reply post."""
        rt = self.rt
        # A text turn keeps her narration: `*she leans in*` is how she shows a
        # feeling in writing, and §9.7 already keeps the spoken-style block off
        # this prompt for that reason. Only TTS strips it — there it would be
        # read aloud.
        parser = EmotionParser(default=rt.cfg.expression_default,
                               strip_narration=False)
        raw: list[str] = []          # model output verbatim (tags kept, for persist)
        # clean text, tags stripped, breaks kept; her first word ends the dots
        drafts = _Drafts(rt.hub, again=again,
                         first_word=lambda: self._typing(False))
        prev_events = 0
        turn_context = getattr(rt.brain, "turn_context", None)
        context = turn_context(channel=channel, client_id=client_id,
                               session_id=session_id) \
            if turn_context else nullcontext()
        LAST_STREAM.set(None)        # this turn's reason, not an earlier one's
        ACTED.set(False)
        # She is composing (§2.6): from here until her first draft, or until
        # this turn ends without one — every path below runs the `finally`.
        self._typing(True)
        view = viewer(rt, again)
        capture = user_reply and rt.cfg.chat_thinking
        if capture:
            parser.viewer = view
        try:
            with context, view.observe() if capture else nullcontext():
                async for token in agen:
                    raw.append(token)
                    speakable = parser.push(token)
                    # a closed tag drives the face before the text after it
                    while len(parser.events) > prev_events:
                        rt.controller.set_expression(
                            parser.events[prev_events].expression, 1.0, reset_ms=0)
                        prev_events += 1
                    if speakable:
                        drafts.push(speakable)
                tail = parser.finish()
                if tail:
                    drafts.shown.append(tail)
                drafts.flush()
                if drafts.text and capture:
                    drafts.reasoning = await rt.thoughts.save(view)
            report_turn(rt, "turn_ok")
        except asyncio.CancelledError:
            rt.hub.publish("draft_cancel", drafts.tag)
            rt.brain.abandon(session_id)
            raise
        except Exception:
            # a turn that didn't happen leaves no trace (B2 §4.4) — including
            # in her memory: stream_reply already put the user's line in the
            # session window, and only persist writes her half, so an
            # un-rolled-back failure leaves a question the next prompt reads
            # as still unanswered (she answers it again, in the next turn).
            rt.hub.publish("draft_cancel", drafts.tag)
            rt.brain.abandon(session_id)
            log.exception("text turn failed mid-stream (channel %s)", channel)
            # was it her server? the banner asks it, and says (SPEC §31.5)
            report_turn(rt, "turn_failed", sys.exc_info()[1])
            raise
        finally:
            self._typing(False)
        return raw, drafts

    def _empty(self, session_id: str, channel: str) -> NoReturn:
        """Nothing to commit: roll the turn back and say why, in words."""
        self.rt.brain.abandon(session_id)
        tally = LAST_STREAM.get()
        why = (tally.reason() if tally else "") \
            or "her reply had nothing in it to show"
        log.warning("text turn came back empty (channel %s): %s %s",
                    channel, why, tally.detail() if tally else "")
        raise EmptyReply(why)

    async def regenerate(self, message_id: str, *, channel: str = "web",
                         admission: InferenceAdmission | None = None,
                         client_id: str | None = None) -> dict:
        """Ask her for another reply in the place of her last one (SPEC §39.2).

        The same turn again, from the line of yours it answered: streamed into
        the room as a draft like any reply, then drawn *in* her line rather than
        under it, persisted — a corpus record of its own, her memory of the
        exchange re-filed — and shared with the mind like any committed reply.
        The reply it replaces is kept on the line, one swipe back.

        Raises `KeyError` for an unknown line, `NotSwipeable` for one that is
        not her last reply, `LookupError` when the picture the line answered has
        left the shelf, and `EmptyReply` when she has nothing new to say. Every
        failure leaves the line exactly as it was."""
        rt = self.rt
        async with person_waiting(), admission or nullcontext(), self._lock:
            if rt.stopping.is_set():
                raise RuntimeStopping("character is stopping")
            session_id, you, _her = await asyncio.to_thread(
                rt.swipe_target, message_id)
            text = str(you.get("text") or "")
            reply_kw = {}
            if you.get("image_url"):
                name = str(you["image_url"]).rsplit("/", 1)[-1]
                attachment = rt.uploads.get(name)
                if attachment is None:
                    raise LookupError("the picture that line answered is no "
                                      "longer on the shelf")
                reply_kw = {"image": rt.uploads.data_url(attachment)}
            await rt.model_ready()             # her model waking (§2.4), as in `run`
            await rt.camera_done()          # the §7.6 door, as in `run`
            # every room marks the line as being said again before a word of
            # it arrives — the tab that asked, and any other one open (§39.5)
            rt.hub.publish("draft", {"text": "", "again": message_id})
            rt.turn_started()
            try:
                raw, drafts = await self._pump(
                    rt.brain.stream_again(session_id, text, **reply_kw),
                    session_id=session_id, channel=channel, client_id=client_id,
                    again=message_id)
                reply = drafts.text
                if not reply:
                    # A hand-only reply is a turn in `run`; here there would be no
                    # words to put in her line, and the line is the whole point.
                    rt.hub.publish("draft_cancel", drafts.tag)
                    self._empty(session_id, channel)
                rt.add_swipe(message_id, reply, drafts.reasoning)
            finally:
                rt.turn_ended()
            rt.committing()
            async with rt.park_gate.hold():
                tool_outcomes = await rt.brain.persist(
                    session_id, text, "".join(raw))
            rt.turn_filed(message_id)
            rt.signals.post("turn_committed",
                            {"text": text, "reply": reply,
                             "tool_outcomes": tool_outcomes}, source=channel)
            # the line as it stands now that the reply is filed — rateable —
            # rather than as it was drawn a moment before
            return {"session_id": session_id,
                    "message": rt.swipe_entry(message_id)}

    async def pick(self, message_id: str, index: int) -> dict:
        """Make one of the replies she has given on her last line the one that
        stands (SPEC §39.3): the line shows it, the next prompt continues from
        it, and her memory of the exchange is re-filed under it. Nothing is
        generated. Raises like `regenerate`, and `IndexError` for a reply the
        line does not have."""
        rt = self.rt
        async with self._lock:
            if rt.stopping.is_set():
                raise RuntimeStopping("character is stopping")
            session_id, you, her = await asyncio.to_thread(
                rt.swipe_target, message_id)
            alts = her.get("alts") or [her]
            if not 0 <= index < len(alts):
                raise IndexError(index)
            if index == her.get("swipe", 0):
                return {"session_id": session_id,
                        "message": rt._publish_swipe(her, regenerable=True)}
            entry = rt.pick_swipe(message_id, index)
            chosen = alts[index]
            await rt.brain.refile(session_id, str(you.get("text") or ""),
                                  chosen.get("raw") or chosen.get("text") or "")
            return {"session_id": session_id, "message": entry}
