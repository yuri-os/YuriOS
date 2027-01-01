"""ToolBrain (SPEC §2.3, §7.4) — the Build #2 brain adapter, given hands.

This subclass is the whole story of "property 3a" in one file. It changes exactly
one behaviour — how a reply streams — and adds exactly one prompt block: the
situation (SPEC §2.5), so every prompt knows the time, her body, the room, and
the timers she has running. Everything else — prompt assembly, recall, the
greeting, the partner model, the corpus line, one-commit-per-turn — is the
`desktop.brain.BrainAdapter`, called, not copied.

The reply path becomes a loop of model passes:

    pass 1:  …ordinary tokens stream to the voice loop…  [[set_timer {…}]]
             └─ the lead-in sentence is already at TTS: first audio never
                waits on a tool (SPEC §7.4; the §1 budget holds)
    execute: guard → MCP call → audit line → host-side realisation (§7.5)
    pass 2:  messages + her partial reply + ((tool result…)) cue → she keeps
             talking, now knowing what her hands found — the same turn, the
             same OutEvent stream, the same barge-in cancel.

Build #1's provider seam (text tokens in/out, B1 §3.1) is untouched: the call
protocol is *in the stream*, the same discipline as B2 §6's emotion tags. That
is the price of keeping the brain byte-identical — and the seam where
native function-calling could later slot in behind the same ToolRunner.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import json
import logging
import re
from typing import AsyncIterator, Callable, Optional

from yurios.app.core import assemble as asm
from yurios.app.core import asked
from yurios.app.core.untrusted import UNTRUSTED_DATA_NOTE, frame_untrusted
from yurios.app.providers.gguf_snapshots import PromptStats
from yurios.app.providers.reasoning import PassHead
from yurios.app.providers.thoughts import CURRENT
from yurios.app.providers.usage import ACTED
from yurios.characters.setting import read_place
from yurios.desktop.brain import BrainAdapter
from yurios.desktop.config import Config
from yurios.desktop.voice.emotion import EmotionParser
from yurios.forge.planning import ChatSelfie
from yurios.mind import questions
from yurios.mind.hands import is_outside
from yurios.mind.workspace import DESK_WRITE_TOOLS

from ..kernel import correlate
from .avatar.controller import VrmController
from .gallery import Unsent
from .situation import render_situation, timers_note, without_repeated_place
from .tools.client import (
    ToolRunner, ToolSpec, arg_names_from_specs, build_directive)
from .tools.guard import Guard, Turn, failure
from .tools.timers import TimerBoard, abandon_timer_goals
from .tooltags import (
    ToolCall, ToolTagParser, native_to_markers, without_reasoning,
)

log = logging.getLogger("world.brain")


class _EchoSkipper:
    """Swallow a continuation pass's re-run of what she already said (§7.4).

    A continuation is the same turn: her partial reply is in the messages and the
    cue asks her to carry on from it. A 12B model reads that as an invitation to
    start again — every live tool turn came back with its lead-in said twice
    ("Let me see... Let me see... It says here that…"), which the user hears, the
    transcript keeps and TTS speaks.

    It matches characterwise against the previous pass, holding the candidate
    rather than swallowing it as it goes. Holding is what makes it safe: a
    continuation that merely *starts* the same way ("I'll check." → "I'll check
    the other one too.") is released whole at the point it diverges, so no
    sentence is ever left beginning mid-clause.

    Whitespace and `[emotion]` tags are skipped on both sides rather than counted
    as divergence — the model re-wraps freely and re-tags freely, and a repeat
    that opened `[tender]` where the first pass opened `[neutral]` used to defeat
    the match on its very first character. Only the words have to agree.

    Only the continuation passes are matched, never the first — the turn's first
    audio still leaves before any tool runs (§7.4). The held text is at most one
    lead-in long, and once she has diverged every later token passes straight
    through untouched.
    """

    #: Whitespace and complete `[tag]` spans: skippable on the `already` side.
    _SKIP = re.compile(r"(?:\s|\[[^\[\]]{0,24}\])+")
    #: How many times over she is allowed to have repeated herself. Live, the
    #: lead-in came back three times in one continuation; bounded so a pass that
    #: genuinely reprises a phrase cannot be swallowed indefinitely.
    _MAX_WRAPS = 3

    def __init__(self, already: str):
        self.already = already
        self.held = ""             # everything held, in order, for a divergence
        #: The tail of `held` since the last word that matched — tags and spaces
        #: that belong to whatever she says NEXT, not to the echo. Released when
        #: the echo completes, so a `[happy]` opening the new sentence still
        #: reaches the face instead of being dropped with the repeat.
        self.trail = ""
        self.i = 0
        self.open = False          # she has diverged: pass everything from here
        self.wraps = 0             # echoes absorbed so far (she can repeat twice)
        self._in_tag = False       # inside an incoming '[tag]'

    def _skip(self) -> None:
        """Advance past whitespace and emotion tags in what she already said."""
        m = self._SKIP.match(self.already, self.i)
        if m is not None:
            self.i = m.end()

    def push(self, text: str) -> str:
        if self.open:
            return text
        out: list[str] = []
        for ch in text:
            if self.open:
                out.append(ch)
                continue
            if self._in_tag:                   # an incoming tag: hold, don't match
                self.held += ch
                self.trail += ch
                if ch == "]":
                    self._in_tag = False
                continue
            if ch == "[":
                self.held += ch
                self.trail += ch
                self._in_tag = True
                continue
            if ch.isspace():
                self.held += ch                # re-wrapped, not diverged
                self.trail += ch
                continue
            self._skip()                       # …and the same on the other side
            if self.i >= len(self.already):    # an echo matched all the way
                if self.wraps < self._MAX_WRAPS:
                    # …and she sometimes says it a THIRD time. Commit this echo
                    # (drop its words, keep any pending tag) and start matching
                    # again from the top, so a repeat of the repeat also goes.
                    self.wraps += 1
                    self.held = self.trail
                    self.i = 0
                    self._skip()
                if self.i >= len(self.already):
                    # First pass was only tags/whitespace (nothing to echo), or
                    # she has already echoed it `_MAX_WRAPS` times. Live, a
                    # `[tender]` lead-in before `[[list_notes]]` walked `i` off
                    # the end of `already` and crashed the turn (IndexError).
                    out.append(self._release(self.trail) + ch)
                    self.open = True
                    continue
            self.held += ch
            if ch == self.already[self.i]:
                self.i += 1                    # still echoing
                self.trail = ""
                continue
            # A partial match only: she is saying something new that happens to
            # open the same way. Give every held character back.
            self.open = True
            out.append(self._release(self.held))
        return "".join(out)

    def _release(self, text: str) -> str:
        """`text`, minus a gap the previous pass already ended with — once an echo
        has actually been dropped, or the two passes join on a double space."""
        if self.wraps and self.already[-1:].isspace():
            text = text.lstrip(" \t")
        self.held = self.trail = ""
        return text

    def finish(self) -> str:
        """End of the pass. The held *words* matched what she already said all the
        way to here, so releasing them would be the repeat this exists to stop —
        but a trailing tag is hers to keep."""
        if self.open:
            self.held = self.trail = ""
            return ""
        return self._release(self.trail)


#: What a continuation pass is told after a tool answers (SPEC §7.4). It used to
#: say only "continue the same spoken reply", and every pass took that as room
#: for a reply of its own: on 3 Nov a "good morning" became five tool rounds and
#: ~3,300 visible characters, each round re-greeting, re-setting the scene and
#: re-asking the question the first round had already asked. Everything she says
#: after their message is one reply, and the length note (§38) covers all of it.
CONTINUATION_CUE = (
    "This is still the one reply you already started, not a new one: continue "
    "from where you left off and weave the result in naturally — never read "
    "data formats aloud. Add only what the result changes, usually a sentence "
    "or two; don't re-greet, re-set the scene, or repeat a question you already "
    "asked. The reply-length note on their message covers everything you say "
    "this turn, so if you have already said your piece, end.")


def _wrote_herself(refused: list[str], messages: list[dict]) -> bool:
    """Whether a call in another model's markup was hers, not a quotation: text
    already in the prompt must not talk her into making it (§7.4)."""
    seen = "".join("".join(str(m.get("content")).split()) for m in messages)
    return any("".join(block.split()) not in seen for block in refused)


#: How long a reply waits for a tool server that is still starting (§7.2). It
#: normally takes about a second; the reply itself takes many.
HANDS_WAIT_S = 5.0

#: The extra pass for a call she was asked for and didn't make (§7.4).
OWED_CUE = (
    "((Not finished: {owed}. Reply with ONLY that call and no other words, exactly "
    "as the TOOLS block shows. If you were asking them something first, or saying "
    "no, reply with NONE.))")


#: A reply on the voice channel that was all `*narration*`: the voice strips it
#: (SPEC §9.7), so nothing would be heard. Asked for once.
ALOUD_CUE = (
    "((They are listening, not reading, and that was only an action: they heard "
    "nothing. Now say your reply out loud — only the words you speak, no "
    "asterisks and no actions.))")


class ToolBrain(BrainAdapter):
    """BrainAdapter + the in-stream MCP tool loop (SPEC §7)."""

    def __init__(self, state, cfg: Config, *, guard: Guard,
                 timers: TimerBoard, controller: VrmController,
                 selfies=None, research=None,
                 post: Optional[Callable[..., dict]] = None):
        super().__init__(state, cfg)
        self.guard = guard
        self.timers = timers
        self.controller = controller
        self.selfies = selfies                 # SelfieLab | None (§7.6)
        self.research = research               # Researcher | None (§7.7)
        # Runtime.post_message — how a picture a goal is holding reaches the
        # chat when she shows it mid-reply (§18.2a). None: no hand to show it.
        self.post = post
        # Whether a page with her body on it is open right now (§2.5). The
        # runtime wires the hub's count in; unset means "assume so", which is
        # Build #4's behaviour and what the desktop app gets.
        self.body_visible: Optional[Callable[[], bool]] = None
        # mind/selfedit.py's door (§23), wired by the MindLoop the same way the
        # shelf and the desk are. None means the tool was never advertised.
        self.selfedit = None
        self.runner: Optional[ToolRunner] = None
        self.world = None                      # WorldModelStore, wired by the mind
        self._world_dispatch: Optional[Callable[[dict], None]] = None
        self._world_look_around: Optional[Callable[[], dict]] = None
        self._specs: list[ToolSpec] = []
        self._hands_settled: asyncio.Event | None = None
        self._directives: dict[tuple[str, ...], str] = {}
        #: (tool) -> may she use it right now? The one rule (§26.1): the house
        #: switch, her own switch and the allowlist, asked per call rather than
        #: once at boot, because the switchboard flips hers live. Unset (tests,
        #: the desktop app) admits every discovered tool.
        self.permits: Optional[Callable[[str], bool]] = None
        self._goal_tool = False
        self._arg_names: dict[str, tuple[str, ...]] = {}
        # model-verbatim record per session (markers + results), for persist():
        # the corpus should see what the model actually did, not the cleaned speech
        self._raw: dict[str, str] = {}
        # Structured evidence for REFLECT's promise review. Kept beside `_raw`
        # because it has the same lifetime: commit hands it off, abandon drops it.
        self._tool_outcomes: dict[str, list[dict]] = {}
        self._unsent_shelf: Optional[Unsent] = None

    @classmethod
    def build(cls, cfg, *, guard: Guard, timers: TimerBoard,
              controller: VrmController, selfies=None, research=None,
              post=None, chat_model=None, utility_model=None,
              embedder=None) -> "ToolBrain":
        base = BrainAdapter.build(cfg, chat_model=chat_model,
                                  utility_model=utility_model, embedder=embedder)
        return cls(base.state, base.cfg, guard=guard, timers=timers,
                   controller=controller, selfies=selfies, research=research,
                   post=post)

    def set_body_probe(self, probe: Callable[[], bool]) -> None:
        """Wire "is her body on a screen right now?" (SPEC §2.5) — the hub's
        body-viewer count, in practice. Read per prompt, never cached."""
        self.body_visible = probe

    def set_world_hands(self, dispatch: Optional[Callable[[dict], None]],
                        look_around: Optional[Callable[[], dict]]) -> None:
        """Wire host-side embodied world intent dispatch and cached perception (SPEC §40.8)."""
        self._world_dispatch = dispatch
        self._world_look_around = look_around

    def hydrate_world_look_around(self, result: str) -> str:
        """Hydrate `world_look_around` synchronously from cached WorldModelStore perception (SPEC §40.8)."""
        data = json.loads(result)
        if data.get("status") != "query":
            return result
        if self._world_look_around is not None:
            payload = self._world_look_around()
        elif self.world is not None and hasattr(self.world, "perception_snapshot"):
            payload = self.world.perception_snapshot()
        else:
            payload = {"status": "unavailable", "note": "no simulated world perception available right now"}
        return json.dumps(payload, ensure_ascii=False)

    def set_tools(self, runner: Optional[ToolRunner], specs: list[ToolSpec]) -> None:
        """Wire the discovered hands (SPEC §7.2). None/empty → she has no hands
        here — never an error, the directive simply isn't appended."""
        self.runner = runner
        self._specs = list(specs) if runner and specs else []
        self._directives = {}
        self._arg_names = arg_names_from_specs(self._specs)
        self.goal_creation_available = any(
            spec.name == "create_goal" for spec in self._specs)

    def set_hands_boot(self, settled: asyncio.Event) -> None:
        """Wire tool discovery's answer (§7.2): set once it has wired or failed."""
        self._hands_settled = settled

    @property
    def hand_names(self) -> frozenset[str]:
        return frozenset(spec.name for spec in self.offered())

    def question_note(self, text: str) -> str:
        return timers_note(text, self.timers, self.guard.clock)

    @property
    def hands_starting(self) -> bool:
        return self._hands_settled is not None and not self._hands_settled.is_set()

    async def _await_hands(self) -> None:
        """A turn in the second after a restart had no tools in its prompt, and
        she said the timer was set. Wait for them, briefly (§7.2)."""
        if self.hands_starting and self._hands_settled is not None:
            try:
                await asyncio.wait_for(self._hands_settled.wait(), HANDS_WAIT_S)
            except asyncio.TimeoutError:
                log.info("tools still starting; replying without them")

    def set_hands_policy(self, permits: Optional[Callable[[str], bool]]) -> None:
        """Wire the one rule (§26.1) — see `permits` in `__init__`."""
        self.permits = permits

    def _permitted(self, tool: str) -> bool:
        if self.permits is None:
            return True
        try:
            return bool(self.permits(tool))
        except Exception:  # noqa: BLE001 — a broken policy is no hands, not a dead turn
            log.warning("hands policy failed; offering no tools", exc_info=True)
            return False

    def offered(self) -> list[ToolSpec]:
        """The discovered tools she may use right now, in discovery order."""
        if self.runner is None:
            return []
        return [spec for spec in self._specs if self._permitted(spec.name)]

    def directive(self) -> str:
        """The ## TOOLS block for what she may use now, or "" for no hands."""
        specs = self.offered()
        if not specs:
            return ""
        # The person's name is part of the key, not a reason to clear the
        # cache: USER_NAME moves live (SPEC §11), and the block names them.
        key = (self.cfg.user_name, *(spec.name for spec in specs))
        if key not in self._directives:
            self._directives[key] = build_directive(
                specs, user_name=self.cfg.user_name,
                max_calls=self.cfg.tool_max_calls_per_turn)
        return self._directives[key]

    @property
    def goal_creation_available(self) -> bool:
        return self._goal_tool and self._permitted("create_goal") \
            and self.runner is not None

    @goal_creation_available.setter
    def goal_creation_available(self, value: bool) -> None:
        self._goal_tool = bool(value)

    @property
    def held_picture_showable(self) -> bool:
        """Whether `show_held_picture` is offered right now (§18.2a) — which is
        what decides if a goal line names it."""
        return (self.post is not None and self.goals is not None
                and any(s.name == self.SHOW_HELD for s in self.offered()))

    #: What PICTURES YOU HAVEN'T SENT opens with (§18.2a). The last sentence is
    #: for the night of 5 Oct, when she wrote "Selfie shown. Message sent with
    #: it." on her desk about a picture nobody was ever shown.
    PICTURES_NOTE = (
        "Every picture you made that {user} has never been shown in the chat, "
        "oldest first — whatever you made it for, and whether or not a goal "
        "still remembers it. Each one is finished and in your gallery; there is "
        "nothing to take again. To show one, call `{hand}` with its "
        "`picture_id` (the id in brackets) and it appears in the chat as you "
        "answer. Whether and when is yours to decide. Until that call answers "
        "`shown`, none of these has reached {user}, whatever your notes say. "
        "Each line says how many days it has left here; when they run out it "
        "leaves this list and stays in your gallery.")

    def _unsent(self) -> Optional[Unsent]:
        """Her shelf's unsent reader, built on first use: `cfg.selfie_dir` is
        the world's, and a brain with no shelf has nothing to list."""
        if self._unsent_shelf is None:
            shelf = getattr(self.cfg, "selfie_dir", None)
            if shelf is None:
                return None
            chatlog = getattr(self.state.sessions, "log", None)
            self._unsent_shelf = Unsent(shelf, getattr(chatlog, "path", None),
                                        now=self.guard.clock.now)
        return self._unsent_shelf

    async def _pictures_block(self) -> str:
        """PICTURES YOU HAVEN'T SENT (§18.2a), or "" — every one, while the hand
        that sends them is hers to use; a list she can do nothing about would
        only be something to describe.

        Off the loop: the first read of a long conversation is a few hundred
        milliseconds on a slow drive, and a host holds every character's room.
        """
        unsent = self._unsent()
        if unsent is None or not self.held_picture_showable:
            return ""
        try:
            shots = await asyncio.to_thread(unsent.pictures)
            held = {g.held_picture: g.id for g in self.goals.open_goals()
                    if g.held_picture}
        except Exception:       # noqa: BLE001 — the shelf's rule: never a lost turn
            log.warning("unsent pictures failed; assembling without them",
                        exc_info=True)
            return ""
        if not shots:
            return ""
        lines = []
        for shot in shots:
            days = shot["days_left"]
            line = (f"- [{shot['ref']}] {shot['kind']}, {shot['when']}, "
                    f"{days} day{'' if days == 1 else 's'} left")
            if shot["caption"]:
                line += f" — {shot['caption']}"
            if shot["url"] in held:
                line += f" (goal [{held[shot['url']]}] is holding it too)"
            lines.append(line)
        note = self.PICTURES_NOTE.format(user=self.cfg.user_name,
                                         hand=self.SHOW_HELD)
        return "## PICTURES YOU HAVEN'T SENT\n\n" + note + "\n\n" + "\n".join(lines)

    def set_selfedit(self, selfedit) -> None:
        """Wire the §23 self-edit door, so `propose_edit` has somewhere to land.

        Late-bound like `set_world` and `set_knowledge`: `SelfEdit` belongs to
        the MindLoop. The tool is only advertised where the mind runs, so an
        unwired door means the branch below is unreachable rather than lossy.
        """
        self.selfedit = selfedit

    def set_world(self, world) -> None:
        """Wire the mind's WorldModelStore (SPEC §19.2). This is the seam swap
        Build #4 promised: the block's place in the prompt doesn't move — what
        fills it stops being a rendering and becomes the store's situation()."""
        self.world = world

    def turn_context(self, *, channel: str, client_id: str | None = None,
                     session_id: str | None = None,
                     proactive: bool = False, spoken: bool = False):
        """Open the turn as a unit of work (world/correlate.py).

        Transport identity for tools started by this turn — which is what this
        used to carry alone — is now one part of an `Origin` that the tool audit
        and the prompt log stamp too, so a photo that arrives minutes later is
        still joinable to the sentence that asked for it.

        `proactive` is the caller saying she started this turn (a greeting, an
        ambient line): the voice route runs those through the same pump as a
        reply, and off-turn work needs to know which it inherited. `spoken` is
        the room saying her answer will be heard (SPEC §2.4).
        """
        return correlate.scope(kind=correlate.CHAT_TURN, channel=channel,
                               client_id=client_id, session_id=session_id,
                               proactive=proactive, spoken=spoken)

    # -- prompt assembly: the blocks + the situation (SPEC §19.2) ------
    async def _assemble(self, session_id: str, text: str, *, window: list[dict],
                        lore, leave_out: tuple[str, ...] = (), owner_reply: bool = False,
                        speaker: dict | None = None, recall: bool = True) -> object:
        """B2's assembly, then the present tense — so every prompt (reply,
        greeting, ambient self-talk) knows when and where she is. With the mind
        running, the block is the world model's live stage (presence, threads,
        expectations included); mindless, it degrades to Build #4's rendering
        of host state. The clock is the guard's injected one, never the wall
        clock. It changes every turn, so it is filed with this message's own
        blocks, after everything a kept prompt can reuse (§2.1, §2.5)."""
        soul, prompt = await super()._assemble(
            session_id, text, window=window,
            lore=lore, leave_out=leave_out, speaker=speaker, owner_reply=owner_reply,
            recall=recall)
        place = read_place(self.cfg.vault_dir)
        if self.world is not None:
            situation = self.world.situation()
        else:
            situation = render_situation(
                self.guard.clock, controller=self.controller,
                timers=self.timers, user_name=self.cfg.user_name,
                place=place,
                body=self.body_visible() if self.body_visible else True)
        situation = without_repeated_place(situation, place, scenario=soul.scenario,
                                           name=soul.name, user_name=self.cfg.user_name)
        prompt.add("## THE SITUATION RIGHT NOW\n\n" + situation, asm.CONTEXT)
        return soul, prompt

    async def _add_hands(self, prompt) -> None:
        """The tools directive (§7.4), after her card: the same every turn, but
        a greeting has none, and shares everything above it (§2.1)."""
        directive = self.directive()
        if directive:
            forge = getattr(self.selfies, "forge", None)
            if forge is not None and "take_selfie" in self.hand_names:
                # Wording can change while the cached MCP catalogue stays put.
                try:
                    guide = await asyncio.to_thread(forge.look_guide)
                    directive += f"\n{guide}"
                except Exception:
                    log.warning("Camera guidance unavailable", exc_info=True)
            prompt.add(f"## TOOLS\n\n{directive}", asm.HANDS)

    # -- the ReplyBrain seam, re-streamed through the tool loop ----------------
    async def stream_reply(self, session_id: str, text: str,
                           image: str | None = None,
                           speaker: dict | None = None) -> AsyncIterator[str]:
        async for token in self._stream(
            session_id, text, image, again=False, speaker=speaker
        ):
            yield token

    async def stream_again(self, session_id: str, text: str,
                           image: str | None = None,
                           speaker: dict | None = None) -> AsyncIterator[str]:
        """Another reply to the line she just answered, through the same loop
        and with the same hands (SPEC §39.2). What a hand did in the reply it
        replaces stays done — a note written is still on her desk."""
        async for token in self._stream(
            session_id, text, image, again=True, speaker=speaker
        ):
            yield token

    async def _stream(self, session_id: str, text: str, image: str | None,
                      *, again: bool,
                      speaker: dict | None = None) -> AsyncIterator[str]:
        # bookkeeping mirrors BrainAdapter._stream (B2 §2.2), with the tools
        # directive between the assembly and the admission
        await self._await_hands()
        soul, prompt, turn_index = await self._open(
            session_id, text, again=again, speaker=speaker)
        goal_status = asm.is_goal_status_request(text)
        goal_mutation = asm.is_goal_mutation_request(text)
        # Reads goals.md: a worker, like every other goal-file read on a turn.
        choices = (await asyncio.to_thread(questions.matching, self.goals, text)
                   if self.goals is not None and (speaker or {}).get("is_user", True)
                   else [])
        if choices:
            prompt.add(
                "This answers a pending choice. Acknowledge it. The existing goal "
                "will handle the work. Do not create a task or run any tools."
                if len(choices) == 1 else
                "This could answer several pending questions. Leave them open. "
                "Point to the choice buttons instead of guessing.", asm.REPLY)
        if not choices and (not goal_status or goal_mutation):
            await self._add_hands(prompt)
        # a picture you sent (§35) is marked, and your line admitted unless
        # this is a reply said again to it
        self._admit(
            session_id, text, image, prompt, turn_index, soul,
            again=again, speaker=speaker)

        raw: list[str] = []
        said: list[str] = []
        outcomes: list[dict] = []
        # The image part goes on the wire only (`with_image` copies): the
        # continuation passes below carry it too, so a tool she reaches for
        # halfway through does not cost her the picture she was looking at.
        messages = asm.with_image(prompt.messages, image) if image \
            else prompt.messages
        try:
            blocked = {"list_notes", "read_note", "count_note_lines"} \
                if goal_status else set()
            async for token in self._stream_with_tools(
                    messages, raw, outcomes, said=said, blocked_tools=blocked,
                    pending_choice=bool(choices),
                    asks=asked.read(text) if not again and not choices
                    and (speaker or {}).get("is_user", True) else None,
                    goal_about=text, user_turn=(speaker or {}).get("is_user", True),
                    prompt_id=self._pending[session_id].prompt_id,
                    passes=self._pending[session_id].passes,
                    cache_points=prompt.cache_points):
                yield token
        finally:
            self._raw[session_id] = "".join(raw)
            if session_id in self._pending:
                self._pending[session_id].said = native_to_markers("".join(said))
            self._tool_outcomes[session_id] = outcomes

    def abandon(self, session_id: str) -> None:
        """B1's rollback, plus this subclass's own half-turn state: the verbatim
        record of a turn that didn't happen must not survive to be persisted
        against the next one (§7.4)."""
        self._raw.pop(session_id, None)
        self._tool_outcomes.pop(session_id, None)
        super().abandon(session_id)

    def _said(self, reply: str) -> str:
        """B1's rule over a record with passes in it: each pass's reasoning
        comes out, her calls and their results stay (`without_reasoning`)."""
        return without_reasoning(reply)

    async def persist(self, session_id: str, user_text: str,
                      reply: str,
                      speaker: dict | None = None) -> list[dict]:
        """B1's post-turn pipeline, but the corpus gets the model-verbatim record
        — markers and tool results included — so the training log reflects what
        actually happened in the turn, not just what was spoken (§7.4, §40.9)."""
        pending = session_id in self._pending
        raw = self._raw.pop(session_id, None)
        if raw:
            # A call she wrote in her model's own markup was run like a marker;
            # the record she reads back next turn says it the way she was shown.
            raw = native_to_markers(raw)
        outcomes = self._tool_outcomes.pop(session_id, [])
        await super().persist(session_id, user_text, raw or reply, speaker=speaker)
        return outcomes if pending else []

    # -- ambient speech (SPEC §8, §9.9): the greeting pattern, with any cue ---------
    async def stream_ambient(self, session_id: str, cue: str, *,
                             allow_tools: bool = False) -> AsyncIterator[str]:
        """Self-talk / timer announcements / compose lines. Self-contained like
        stream_greeting (B2 §7): window=[], the cue never enters the transcript,
        never persisted, and strictly tool-free by default."""
        _soul, prompt = await self._assemble(session_id, cue, window=[], lore=[])
        if allow_tools:
            await self._add_hands(prompt)
        # Never persisted anywhere else, by design — which is exactly why the
        # prompt log has to see it, or half of what she says in a day is a line
        # in the journal with no reasoning behind it (SPEC §24.2). The caller's
        # scope decides whether this reads as ambient, compose, or a greeting.
        origin = correlate.current()
        kind = origin.kind if origin and origin.kind != correlate.CHAT_TURN \
            else correlate.AMBIENT
        prompt_id = self.prompt_log.reserve_id() if self.prompt_log is not None else None
        said: list[str] = []
        passes: list[PromptStats] = []
        try:
            async for token in self._stream_unprompted(
                    prompt.messages, allow_tools=allow_tools, prompt_id=prompt_id,
                    passes=passes, cache_points=prompt.cache_points):
                said.append(token)
                yield token
        finally:
            if self.prompt_log is not None:
                self.prompt_log.record(
                    kind=kind, prompt_id=prompt_id, messages=prompt.messages, completion="".join(said),
                    model=self.cfg.chat_model, cue=cue, passes=passes,
                    template_version=prompt.template_version)

    async def _stream_unprompted(self, messages: list[dict], *,
                                 prompt_id: str | None = None,
                                 passes: list[PromptStats] | None = None,
                                 allow_tools: bool = False,
                                 cache_points: tuple[int, ...] = ()) -> AsyncIterator[str]:
        """A greeting, a murmur, an announcement or a reach-out.

        Tool-free by default (SPEC §7.4, §18.3): ambient and compose cues may
        carry untrusted external excerpts (such as `RESEARCH_TELL_CUE`) and run
        outside Mind `Hands` guardrails, so `_stream_with_tools` is used only
        when a trusted caller explicitly passes `allow_tools=True` — the one
        that has put `## TOOLS` in the prompt (`stream_ambient`).
        """
        if not activity.allowed(self.cfg, "autonomy") or activity.quiet(self.cfg):
            return
        if not allow_tools:
            async for token in super()._stream_unprompted(
                    messages, passes=passes, cache_points=cache_points):
                yield token
            return
        directive = self.directive()
        if directive and messages and "## TOOLS\n" not in str(messages[0].get("content")):
            # a caller that did not put them in the prompt itself
            messages[0]["content"] += f"\n\n## TOOLS\n\n{directive}"
        async for token in self._stream_with_tools(
                messages, [], prompt_id=prompt_id, passes=passes, cache_points=cache_points):
            yield token

    def _allow_native_markup(self) -> bool:
        """DeepSeek DSML parsing is armed only for DeepSeek chat models."""
        return "deepseek" in str(getattr(self.cfg, "chat_model", "") or "").lower()

    # -- the loop of passes (SPEC §7.4) -----------------------------------------
    async def _stream_with_tools(self, messages: list[dict], raw: list[str],
                                  outcomes: list[dict] | None = None, *,
                                  prompt_id: str | None = None,
                                  passes: list[PromptStats] | None = None,
                                  said: list[str] | None = None,
                                  blocked_tools: set[str] | None = None,
                                  pending_choice: bool = False,
                                  goal_about: str = "", user_turn: bool = False,
                                  asks: asked.Asked | None = None,
                                  cache_points: tuple[int, ...] = ()
                                  ) -> AsyncIterator[str]:
        messages = list(messages)
        blocked_tools = blocked_tools or set()
        if said is None:
            said = []
        calls_made = 0
        retried = False                # one re-emit per turn for a broken marker
        prev_spoken = ""               # the last pass's speech, for the echo skip
        asks = asks or asked.Asked()
        called: list[str] = []         # every call she made this turn, run or not
        nudged_at = -1                 # len(called) when she was last asked for one
        nudging = False                # this pass is that ask: only a call counts
        nudge_mark = (0, 0)            # where the nudge (and any retry of it) began
        before = messages              # the turn as it stood before that ask
        cap = self.cfg.tool_max_calls_per_turn
        turn = self.guard.turn()      # one dedupe scope for this reply (§7.3)
        origin = correlate.current()
        # Will the voice loop strip this reply, and is somebody waiting on it?
        aloud = origin is not None and origin.channel == "voice" and origin.answering
        written: list[str] = []        # what this turn yielded…
        heard = EmotionParser()        # …and what of it the voice would say
        while True:
            parser = ToolTagParser(
                arg_names=self._arg_names,
                allow_native=self._allow_native_markup(),
            )
            # Each pass may open with its own reasoning block, and the room's
            # parser only knows the head of the whole reply: a second pass's
            # `<think>` would read to it as words she wrote (§2.4). Taken off
            # what she says only — `raw` keeps the pass verbatim.
            head = PassHead(CURRENT.get())
            at_head = True
            said_start = len(said)
            spoken_this_pass: list[str] = []
            # "Continue from where you left off" is an instruction the model takes
            # as "say it again, then continue": every live tool turn came out with
            # its lead-in doubled. The cue can't be trusted to prevent it, so the
            # echo is matched and dropped here (§7.4).
            echo = _EchoSkipper(prev_spoken) if prev_spoken else None
            armed = self.runner is not None and calls_made < cap
            call: ToolCall | None = None

            # Every pass keeps the same system message, so the same points
            # (§2.4): a continuation starts where the first pass's prompt did.
            purpose = "reply" if user_turn else "autonomy"
            extra = {"activity_purpose": purpose} if getattr(self.cfg, "_activity", None) else {}
            stream = self._chat_stream(messages, passes, cache_points=cache_points, **extra)
            try:
                async for token in stream:
                    raw.append(token)
                    # Never interpret a marker she considered as a call.
                    token = head.push(token)
                    if not token:
                        continue
                    # Match the stored reply's leading whitespace rule after
                    # a stripped pass, but preserve the stream's own layout.
                    clean = token.lstrip() if at_head and head.stripped else token
                    if clean:
                        said.append(clean)
                        at_head = False
                    speak, closed = parser.push(token)
                    if closed and armed:
                        # The pass ends at the call, so nothing after it in
                        # this chunk is hers to say yet (tooltags.said_before).
                        speak = speak[:parser.said_before]
                    if nudging:
                        speak = ""
                    if speak and echo is not None:
                        speak = echo.push(speak)
                    if speak:
                        spoken_this_pass.append(speak)
                        written.append(speak)
                        heard.push(speak)
                        yield speak
                    if closed and armed:
                        call = closed[0]           # first closed marker ends the pass
                        break
                    for extra in closed:           # markers past the cap: denied, dropped
                        verdict = "denied: per-turn cap"
                        result = "denied (per-turn cap)"
                        self.guard.audit(extra.tool, extra.args, verdict, 0.0, result)
                        if outcomes is not None:
                            outcomes.append({"tool": extra.tool, "args": extra.args,
                                             "verdict": verdict, "result": result})
            finally:
                await stream.aclose()

            held = head.finish()
            if call is None:                       # the pass ran to completion
                said.append(held)
                tail = parser.finish() + held
                if nudging:
                    tail = ""
                elif echo is not None:
                    tail = echo.push(tail) + echo.finish()
                if tail:
                    spoken_this_pass.append(tail)
                    written.append(tail)
                    heard.push(tail)
                    yield tail
                if parser.salvaged and armed:
                    # She closed the object and ran out of brackets. The call is
                    # whole; only the marker wasn't (tooltags.finish).
                    call = parser.salvaged[0]
                elif armed and not retried and (
                        parser.dropped or _wrote_herself(parser.refused, messages)):
                    # She reached for a tool and the marker was junk. Silence here
                    # is how a lost `write_note` became a note she believed she
                    # had written: the broken marker stays in `raw`, so next turn
                    # she reads it back as evidence. Say it didn't land — in the
                    # verbatim record, in the audit log, and to her — and let her
                    # write it once more.
                    retried = True
                    prev_spoken = prev_spoken if nudging else "".join(spoken_this_pass)
                    raw.append("\n[[the call above did not parse — nothing ran]]\n")
                    said.append(raw[-1])
                    self.guard.audit("(unparsed marker)", {},
                                     "dropped: malformed marker", 0.0, "")
                    messages = messages + [
                        {"role": "assistant", "content": prev_spoken},
                        {"role": "user", "content":
                            "((That tool call didn't parse, so nothing ran — no "
                            "note was saved, no tool was called. Reply with ONLY "
                            "the corrected call and no other words: don't repeat "
                            "what you just said, don't explain, don't apologise. "
                            "Exactly as the TOOLS block shows — double brackets, "
                            "the tool's name, then the JSON on ONE line with "
                            "every line break inside a string written as \\n and "
                            "every quote inside it as \\\", ending in }]] with no "
                            "space between the brackets.))"},
                    ]
                    continue
                elif nudging:
                    # She was asking first, or saying no: what she already said
                    # is the reply, and this pass (and any failed retry of it)
                    # was never part of it.
                    del raw[nudge_mark[0]:], said[nudge_mark[1]:]
                    nudging, messages = False, before
                else:
                    owed = asks.missing(called, self.hand_names)
                    if (owed and armed and not pending_choice
                            and len(called) != nudged_at):
                        nudged_at, nudging, before = len(called), True, messages
                        nudge_mark = len(raw), len(said)
                        prev_spoken = "".join(spoken_this_pass)
                        log.info("reply ended with a call still owed: %s", owed)
                        messages = messages + [
                            {"role": "assistant", "content": prev_spoken},
                            {"role": "user", "content": OWED_CUE.format(owed=owed)},
                        ]
                        continue
                    if parser.refused:
                        # The record rewrites it as a marker; say it didn't run.
                        raw.append("\n[[the call above was not made — nothing ran]]\n")
                        said.append(raw[-1])
                if call is None:
                    # The reply is over. All narration, on the voice channel, is
                    # silence to the person waiting (§9.7): ask once for words.
                    # Not after a hand: the act was the reply (§10.5).
                    if not (aloud and written and not called
                            and not heard.clean.strip()):
                        return
                    aloud = False
                    log.info("a voice reply was all narration (%d chars) — asking "
                             "her to say it", len("".join(written)))
                    messages = messages + [
                        {"role": "assistant", "content": "".join(written)},
                        {"role": "user", "content": ALOUD_CUE},
                    ]
                    prev_spoken = ""
                    # A span she left open would swallow the words that follow.
                    seam = heard.closer() + "\n"
                    raw.append(seam)
                    said.append(seam)
                    heard.push(seam)
                    yield seam
                    continue

            calls_made += 1
            called.append(call.tool)
            if nudging:
                messages = before      # the ask has been answered; the turn goes on
            else:
                prev_spoken = "".join(spoken_this_pass)
            nudging = False
            blocked = pending_choice or call.tool in blocked_tools
            refused = not blocked and (
                not self._permitted(call.tool) or
                not activity.tool_allowed(self.cfg, call.tool, background=not user_turn))
            if blocked or refused:
                if pending_choice:
                    verdict = "denied: pending goal choice"
                    result = "denied (the existing goal owns this choice and will perform the work)"
                elif blocked:
                    verdict = "denied: goal status uses the standing list"
                    result = ("denied (the authoritative open-goal list is already "
                              "in this prompt; workspace/goals contains historical notes)")
                else:
                    # Switched off, or off the allowlist, since the prompt was
                    # built — or a name she was never shown. Same answer.
                    verdict = "denied: not one of her hands right now"
                    result = f"denied ({call.tool} is not one of your hands right now)"
                self.guard.audit(call.tool, call.args, verdict, 0.0, result)
                if outcomes is not None:
                    outcomes.append({"tool": call.tool, "args": call.args,
                                     "verdict": verdict, "result": result})
            else:
                shot = ChatSelfie(call.args, goal_about) if user_turn and call.tool == "take_selfie" else None
                result = await self._execute(
                    call, turn, outcomes=outcomes, goal_about=goal_about, prompt_id=prompt_id,
                    shot=shot)
                if shot and shot.omitted:
                    # Keep the original call in raw and the audit. The next turn
                    # should only imitate fields that actually reached the lab.
                    marker = f"[[take_selfie {json.dumps(shot.history_args(), ensure_ascii=False)}]]"
                    said[said_start:] = [*spoken_this_pass, marker]
            # Wrap outside web/untrusted-tool content for the model continuation
            # without baking framing boilerplate into `conversation.jsonl` for
            # built-in web tools (`mend()` wraps those cleanly at read time).
            # Explicitly untrusted third-party MCP tools stay framed so later
            # turns still recognize them (§7.4).
            untrusted_tools = getattr(self.runner, "untrusted_tools", ())
            outside = is_outside(call.tool, call.args, untrusted_tools=untrusted_tools)
            shown = frame_untrusted(f"tool {call.tool}", result) if outside else result
            stored = shown if call.tool in untrusted_tools else result
            raw.append(f'\n[[{call.tool} → {stored}]]\n')
            said.append(raw[-1])
            # the continuation: her partial reply + the result, back to the model
            # as the SAME turn (§7.4). The partial must be in the messages or she
            # restarts the sentence.
            index_warning = ""
            if blocked:
                index_warning = (
                    " Answer from the COMPLETE or PARTIAL authoritative open-goal "
                    "list on the final user turn. Do not inspect desk files for "
                    "this status request."
                )
            elif call.tool == "list_notes":
                try:
                    payload = json.loads(result)
                    if isinstance(payload, dict) and isinstance(payload.get("files"), list):
                        index_warning = (
                            " This result is only an index of paths and sizes, not "
                            "the contents of any file. Do not say you read or reviewed "
                            "those files. Call read_note for a file you actually need; "
                            "if the requested scope exceeds this turn, say exactly what "
                            "you did and did not inspect."
                        )
                except ValueError:
                    pass
            trust_note = f" {UNTRUSTED_DATA_NOTE}" if outside else ""
            owed = asks.missing(called, self.hand_names) if calls_made < cap else ""
            owed_note = (f" Before you say anything is done: {owed}, now."
                         if owed else "")
            messages = messages + [
                {"role": "assistant", "content": prev_spoken},
                {"role": "user", "content":
                    f"[TOOL RESULT — {call.tool}]\n"
                    f"(({call.tool} returned: {shown}.{index_warning}{trust_note}{owed_note} "
                    + CONTINUATION_CUE
                    + (" Your tool budget for this turn is now spent — "
                       "finish in words." if calls_made >= cap else "")
                    + "))"},
            ]

    async def _execute(self, call: ToolCall, turn: Turn | None = None, *,
                       prompt_id: str | None = None,
                       outcomes: list[dict] | None = None,
                       goal_about: str = "",
                       shot: ChatSelfie | None = None) -> str:
        """Guard → MCP → audit → host-side realisation. Never raises: a denied or
        failed call becomes a short result string the model can speak to (§7.3)."""
        t0 = self.guard.clock.now()
        ok, reason = self.guard.check(call.tool, call.args, turn=turn)
        if not ok:
            verdict = f"denied: {reason}"
            result = f"denied ({reason})"
            self.guard.audit(call.tool, call.args, verdict, 0.0, result)
            if outcomes is not None:
                outcomes.append({"tool": call.tool, "args": call.args,
                                 "verdict": verdict, "result": result})
            return result
        try:
            text = await asyncio.wait_for(
                self.runner.call(call.tool, call.args),
                timeout=self.cfg.tool_timeout_s)
        except Exception as e:                     # timeout, tool error, transport
            dt = (self.guard.clock.now() - t0) * 1000
            why = failure(e, self.cfg.tool_timeout_s)
            self.guard.audit(call.tool, call.args, "error", dt, why)
            result = f"error ({why})"
            if outcomes is not None:
                outcomes.append({"tool": call.tool, "args": call.args,
                                 "verdict": "error", "result": result})
            return result
        goal_created = False
        if call.tool in ("create_goal", self.SHOW_HELD, "cancel_timer", "world_look_around"):
            try:
                if call.tool == "create_goal":
                    text, goal_created = self._create_goal(text, about=goal_about)
                elif call.tool == "cancel_timer":
                    text = self._cancel_timer(text)
                elif call.tool == "world_look_around":
                    text = self.hydrate_world_look_around(text)
                else:
                    text = self._show_held_picture(text)
            except Exception as e:                     # malformed contract/store failure
                dt = (self.guard.clock.now() - t0) * 1000
                why = failure(e, self.cfg.tool_timeout_s)
                self.guard.audit(call.tool, call.args, "error", dt, why)
                result = f"error ({why})"
                if outcomes is not None:
                    outcomes.append({"tool": call.tool, "args": call.args,
                                     "verdict": "error", "result": result})
                return result
        if shot is not None:
            try:
                contract = json.loads(text)
            except ValueError:
                contract = None
            if isinstance(contract, dict) and contract.get("status") == "started":
                effective = shot.reconcile(contract)
                if shot.omitted:
                    text = json.dumps(effective, ensure_ascii=False)
        # Host realization needs the complete machine-readable contract. A
        # detailed selfie `look` can push that JSON beyond the model-facing
        # result cap; truncating first makes it invalid JSON and silently skips
        # SelfieLab.start(). Only the continuation/audit copy is bounded.
        full_text = text
        text = self.guard.truncate(full_text, tool=call.tool)
        dt = (self.guard.clock.now() - t0) * 1000
        self.guard.audit(call.tool, call.args, "ok", dt, text, full=full_text,
                         source_prompt_id=prompt_id)
        if outcomes is not None:
            outcomes.append({"tool": call.tool, "args": call.args,
                              "verdict": "ok", "result": text})
        ACTED.set(True)                    # a wordless reply is still a turn (usage.py)
        # Private to the local camera. Never put the user message into the
        # tool result, the continuation, the audit or the image metadata.
        self._realise(call, full_text, extra=(
            {"_omitted": shot.omitted, "_chat_request": shot.user_text} if shot else None))
        if goal_created:
            # The write, event and audit above have no await between them: a
            # barge-in cannot leave a real goal with no audit line. The git
            # process stays off-loop, but once started is allowed to finish so
            # the user's named edit gets its own history entry.
            commit = asyncio.create_task(asyncio.to_thread(
                self.goals.vault.commit_if_dirty,
                f"goal: add {json.loads(full_text)['text'][:60]}", now=True))
            try:
                await asyncio.shield(commit)
            except asyncio.CancelledError:
                await asyncio.shield(commit)
                raise
        return text

    def _create_goal(self, result: str, *, about: str = "") -> tuple[str, bool]:
        """Realise the MCP contract against the host-owned GoalStore (SPEC §7.5).

        `goals.md` is one read-modify-write lifecycle store, so its owning process
        performs the mutation rather than the spawned tool server. The returned
        payload replaces the validation contract in the continuation: Yuri sees
        the actual id and whether an equivalent open goal already existed.
        """
        data = json.loads(result)
        if data.get("status") != "ready" or self.goals is None:
            raise RuntimeError("the standing goal store is unavailable")
        text = " ".join(str(data.get("text") or "").split())
        kind = str(data.get("kind") or "task")
        if not text or len(text) > 200 or "|" in text:
            raise ValueError("invalid standing goal text")
        if kind not in ("task", "reach_out"):
            raise ValueError("invalid standing goal kind")
        before = {goal.id for goal in self.goals.open_goals()}
        goal = self.goals.add(
            text, kind=kind,
            priority=0.7, commitment="single-minded", provenance="user:chat",
            meta={"about": about} if about else None)
        created = goal.id not in before
        if created:
            if self._on_goal_write is not None:
                self._on_goal_write(goal)
        payload = json.dumps({"status": "created" if created else "existing",
                              "id": goal.id, "text": goal.text, "kind": goal.kind,
                              "state": goal.state}, ensure_ascii=False)
        return payload, created

    def _cancel_timer(self, result: str) -> str:
        """Realise `cancel_timer` against the host-owned board (SPEC §7.5).

        The server only said which one; the board is here, so this is where it
        is found and taken off — and the payload she reads is what was actually
        cancelled. Anything that is not exactly one running timer raises, and
        `_execute` turns that into an error naming what *is* running: she must
        never say "cancelled" over a countdown that is still going, and must
        never pick one of two for herself.
        """
        data = json.loads(result)
        if data.get("status") != "ready":
            raise RuntimeError("the timer board is unavailable")
        ref = str(data.get("timer") or "")
        found = self.timers.match(ref)
        if len(found) != 1:
            running = self.timers.pending()
            listed = "; ".join(f'"{t.label}" (id {t.id})' for t in running[:6])
            if not running:
                raise ValueError("no timers are running — nothing to cancel")
            if not found:
                raise ValueError(f"no running timer matches {ref!r} — "
                                 f"running: {listed}")
            raise ValueError("more than one timer is running — say which: "
                             + listed)
        t = found[0]
        if self.timers.cancel(t.id) is None:
            raise ValueError(f'the "{t.label}" timer just went off — '
                             "too late to cancel it")
        abandon_timer_goals(self.goals, t.id)
        return json.dumps({"status": "cancelled", "id": t.id, "label": t.label,
                           "note": "it is off the board and will not go off"},
                          ensure_ascii=False)

    def _show_held_picture(self, result: str) -> str:
        """Put the picture a goal is holding into the chat, and close the goal.

        The mind's renders land on the goal and wait for Gate 2 (§18.2a), and
        Gate 2 asks whether *she* should interrupt. Mid-reply, nobody is being
        interrupted: they are here, and showing them the picture is the answer.
        So the conversation hands it over itself, as the same one entry a
        Gate 2 delivery posts, and the goal ends kept. The product is re-marked
        `deliver: chat`, which is what stops every later exit of this goal
        from filing a follow-up that sends it a second time.

        Raises on anything that is not a held picture; `_execute` turns that
        into an error she reads, so she cannot say she showed a picture that
        never posted.
        """
        data = json.loads(result)
        if data.get("status") == "ready" and self.post is not None \
                and str(data.get("picture_id") or "").strip():
            return self._show_unsent(str(data["picture_id"]).strip())
        if data.get("status") != "ready" or self.goals is None or self.post is None:
            raise RuntimeError("the standing goal store is unavailable")
        goal_id = str(data.get("goal_id") or "").strip()
        goal = self.goals.get(goal_id) if goal_id else None
        if goal is None or goal.state not in ("pending", "active", "waiting"):
            raise ValueError(f"no open goal {goal_id or '(none)'}")
        shot = goal.held_picture
        if not shot:
            raise ValueError(f"goal {goal.id} isn't holding a picture they "
                             "haven't seen")
        origin = correlate.current()
        post_kw: dict = {"image_url": shot,
                         "selfie_id": str(goal.product.get("selfie_id") or "")}
        if origin is not None and origin.channel:
            post_kw["channel"] = origin.channel
        if origin is not None and origin.client_id:
            post_kw["client_id"] = origin.client_id
        self.post("assistant", "", **post_kw)
        self.goals.update(
            goal.id, state="done",
            meta={"product": {**goal.product, "deliver": "chat"},
                  "completed_by": self.SHOW_HELD})
        # A follow-up already filed to send this same picture would otherwise
        # send it a second time through Gate 2.
        self.goals.picture_shown(shot)
        if self._on_goal_write is not None:
            self._on_goal_write(goal)
        return json.dumps({"status": "shown", "goal_id": goal.id,
                           "note": "the picture is in the chat now, above "
                                   "what you are saying; the goal is done"},
                          ensure_ascii=False)

    def _show_unsent(self, ref: str) -> str:
        """Put one picture from PICTURES YOU HAVEN'T SENT into the chat (§18.2a).

        The other door of the same hand: by the picture rather than by a goal,
        because a picture no goal holds — a night job's, a let-go follow-up's —
        has no goal to name. Every goal holding it learns it was delivered
        (`picture_shown`), so an errand already filed to send it closes instead
        of sending it again. Raises on anything not on the list, for
        `_show_held_picture`'s reason: she must never talk over a `shown` that
        did not post.
        """
        unsent = self._unsent()
        shot = unsent.find(ref) if unsent is not None else None
        if shot is None:
            raise ValueError(f"{ref} isn't a picture they haven't seen — use a "
                             "picture_id from PICTURES YOU HAVEN'T SENT")
        origin = correlate.current()
        post_kw: dict = {"image_url": shot["url"],
                         "selfie_id": shot["selfie_id"]}
        if origin is not None and origin.channel:
            post_kw["channel"] = origin.channel
        if origin is not None and origin.client_id:
            post_kw["client_id"] = origin.client_id
        self.post("assistant", "", **post_kw)
        closed = self.goals.picture_shown(shot["url"]) if self.goals is not None else []
        if self._on_goal_write is not None:
            for goal in closed:
                self._on_goal_write(goal)
        return json.dumps({"status": "shown", "picture_id": shot["ref"],
                           "note": "the picture is in the chat now, above "
                                   "what you are saying"},
                          ensure_ascii=False)

    def realise(self, tool: str, result: str, *, extra: dict | None = None) -> None:
        """`_realise` for a caller that has a tool name and a result string
        rather than a parsed marker — which is the mind (mind/loop.py).

        The same host-side effects, deliberately: a timer she set for herself at
        3am is scheduled by the same line as a timer you asked for, and a render
        she started for a goal reaches `SelfieLab.start` the same way. `extra`
        is merged into the contract before realisation, which is how the mind
        stamps `_deliver: "vault"` and `_goal_id` onto work it started (§18,
        principle 8; §22, principle 7).
        """
        self._realise(ToolCall(tool=tool, args={}), result, extra=extra)

    def _realise(self, call: ToolCall, result: str,
                 extra: dict | None = None) -> None:
        """Host-side effects (SPEC §7.5): the server returned the contract; the
        host owns the clock and the stage, so scheduling and sound happen here."""
        try:
            data = json.loads(result)
        except ValueError:
            return
        if extra:
            # Merged before every branch below, so a stamp cannot be forgotten
            # by whichever one happens to handle the tool.
            data = {**data, **extra}
        if call.tool in DESK_WRITE_TOOLS:
            # She wrote inside the Vault, from the other process (§34.2). Say so
            # here and the next tick commits it under a message that names what
            # happened; the effect is the whole point, so it runs before the
            # elif chain rather than inside it.
            if self._on_desk_write is not None:
                self._on_desk_write(call.tool, data)
            return
        if call.tool == "set_timer" and "seconds" in data:
            self.timers.add(id=data.get("id", "t"),
                            label=data.get("label", "your timer"),
                            seconds=float(data["seconds"]))
            # A synchronous operation may be the final requirement of a
            # standing goal. Close only after host realisation succeeded, and
            # only on the explicit id+flag contract the model supplied.
            self._complete_goal(data, completed_by="set_timer")
        elif call.tool == "propose_edit" and data.get("status") == "proposed":
            # The §7.5 split at its sharpest: the server said what she is asking
            # for, and the queue, the approval UI, the journal line and the git
            # commit all live here. She has already been told it was queued —
            # which is true, because `classify` sends every soul surface to the
            # queue and this branch cannot reach the constitution (the server
            # refuses it, `MindVault` refuses it, and `propose` refuses it).
            if self.selfedit is not None:
                try:
                    self.selfedit.propose(data["surface"], data.get("content", ""),
                                          reason=data.get("reason", ""),
                                          patch=data.get("patch"))
                except Exception:
                    log.exception("propose_edit: couldn't queue the proposal")
        elif call.tool == "propose_block" and data.get("status") == "proposed":
            # Her block (§41.6): the server validated the folder and said
            # whether it waits; installing it or queueing it is the host's.
            if self.selfedit is not None and isinstance(data.get("files"), dict):
                try:
                    self.selfedit.propose_block(str(data.get("name")), data["files"],
                                                reason=str(data.get("reason") or ""))
                except Exception:
                    log.exception("propose_block: couldn't place the block")
        elif call.tool == "read_page" and data.get("text"):
            # The page she just read, onto the shelf (§7.7). This is the branch
            # the whole read_page contract is shaped around: `data` here is the
            # UNtruncated result, so the store gets the page while the model got
            # 400 characters of it. Fire-and-forget — _realise is sync and the
            # turn is still streaming.
            if self.research is not None:
                self.research.shelve(data)
        elif call.tool == "research" and data.get("status") == "started":
            # start-don't-await (§7.6, again): the reading happens off-turn and
            # what she found arrives in the chat as a `message` when it's done.
            if self.research is not None:
                origin = correlate.current()
                data["_channel"] = origin.channel if origin else None
                data["_client_id"] = origin.client_id if origin else None
                data["_corr_id"] = origin.corr_id if origin else None
                self.research.start(data)
        elif (call.tool in ("world_go_to", "world_approach", "world_use")
                and data.get("status") == "queued"):
            # Start-don't-await (§7.5, §40.8): dispatch intent over `host-v1`
            # in-process; the engine reports completion/failure as `intent_outcome`.
            if self._world_dispatch is not None:
                self._world_dispatch(data)
        elif (call.tool in ("take_selfie", "show_picture")
                and data.get("status") == "started"):
            # start-don't-await (§7.6): the render happens off-turn; the photo
            # arrives in the chat as a `message` event when it's done.
            if self.selfies is not None:
                if data.get("goal_id"):
                    data["_goal_id"] = data["goal_id"]
                if data.get("completes_goal"):
                    data["_complete_goal"] = True
                origin = correlate.current()
                data["_channel"] = origin.channel if origin else None
                data["_client_id"] = origin.client_id if origin else None
                # travels into generations.jsonl, so the debug page can join a
                # rendered photo back to the turn that reached for the camera
                data["_corr_id"] = origin.corr_id if origin else None
                # …and whether the photo is an answer. She reaches for the
                # camera mid-turn, but the shot lands minutes later with no
                # turn around it, and the lab used to read that gap as her
                # speaking first — so every photo you asked for arrived marked
                # as one she volunteered (§15.5).
                data["_proactive"] = not correlate.answering()
                self.selfies.start(data)

    def _complete_goal(self, data: dict, *, completed_by: str) -> None:
        """Close one explicitly-linked goal after its synchronous effect lands."""
        if not data.get("completes_goal") or self.goals is None:
            return
        goal_id = str(data.get("goal_id") or "")
        goal = self.goals.get(goal_id) if goal_id else None
        if goal is None or goal.state not in ("pending", "active", "waiting"):
            return
        self.goals.update(
            goal.id, state="done",
            meta={"completed_by": completed_by,
                  "completion_id": str(data.get("id") or "")})
