"""The brain seam (SPEC §2, §9.2) — Build #1, reused unchanged, wired for voice.

This is where "the brain is Build #1's loop" becomes literal. Nothing in the
`app` package is copied or edited: `create_app()` builds the *exact* AppState you
read in ch. 31 (SoulLoader, FileMemoryStore, the LiteLLM/Ollama providers, the
CorpusLogger, the Vault-git spine), and this adapter drives it.

Only two things differ from Build #1's HTTP chat route:
  1. The reply is streamed to the voice loop, not an SSE response.
  2. One extra system block asks the model for inline expression tags (§6) — the
     single prompt change the whole avatar layer rests on.

Everything else — assemble(), recall(), the honesty constraint, remember(),
summarise(), the one-commit-per-turn discipline, the corpus line — is called,
not reimplemented. `persist()` is literally Build #1's `post_turn`.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import AsyncIterator

# The brain (yurios/app, originally Build #1) — the exact code book ch. 31 walks through.
from yurios.app.core import assemble as asm
from yurios.app.corpus import CorpusLogger  # noqa: F401 (documents the reused surface)
from yurios.app.main import AppState, create_app
from yurios.app.memory.store import Record
from yurios.app.providers.base import ReadsAhead
from yurios.app.providers.gguf_snapshots import PromptStats
from yurios.app.providers.reasoning import answer_of
from yurios.app.routes.chat import post_turn, refile_turn
from yurios.app import conversation_style, vaultgit
from yurios import blocks
from yurios.mind import development, wishes
from yurios.mind.goals import CHECK_IN
from yurios.mind.util import dt_of, estimate_tokens, ts_of_iso
from yurios.kernel import correlate

from .config import Config
from .voice.emotion import EXPRESSION_DIRECTIVE, SPOKEN_STYLE_DIRECTIVE

log = logging.getLogger("desktop.brain")


def spoken_params() -> dict:
    """What a reply's model call adds when her answer will be heard (SPEC §2.4).

    A reasoning model's think pass on the voice path delays the first spoken
    word, or empties the reply into reasoning. So a turn the room marked spoken
    asks for none, whatever `chat_thinking` says; any other turn leaves the
    model's own setting alone."""
    origin = correlate.current()
    return {"thinking": False} if origin is not None and origin.spoken else {}

# She speaks first (SPEC §9.8) — the continuity opener, reusing Build #1's cue idea.
#: How many of the previous conversation's lines a greeting opens on. Small on
#: purpose: this is a glance back over her shoulder, not the raw window.
GREETING_LOOKBACK = 6

#: How long her own line may sit unanswered before "speak first" may turn into
#: a soft note of missing them rather than nothing at all.
GREET_LONGING_S = 1800.0

GREET_CUE = ("((The room is quiet: {user} is here, and has not spoken. You may speak "
             "first if you have something to say — a thought you were having, a question, "
             "something you want them to hear. Continue the thread you were on; this is "
             "not an arrival, so do not greet them or reintroduce yourself. {context}"
             f"{asm.OWN_VOICE} Lead with an expression tag.))")

#: One of her own lines is the last thing said (SPEC §9.8). She may still speak
#: — but softly, once, and without pressing; and silence is a real answer.
GREET_UNANSWERED_FRESH = ("Your last line has not been answered yet. Do not repeat it or "
                          "press it; if you speak at all, keep it to one short, soft line — "
                          "and saying nothing is allowed.")
GREET_UNANSWERED_LONGING = ("Your last line is still unanswered, and it has been a while. "
                            "If you speak, make it one short, soft note of missing them — "
                            "something they could come back to — not another question. "
                            "Saying nothing and getting on with your own writing is allowed too.")


@dataclass
class _Pending:
    prompt: object
    turn_index: int
    soul: object
    #: another reply to a line she has already answered (SPEC §39): your line
    #: is in the window already, and her new reply replaces her last one
    again: bool = False
    #: the goals WHILE YOU WERE AWAY carried (SPEC §22.8) — heard once this
    #: turn commits, and not before: a failed turn told nobody anything
    told: tuple[str, ...] = ()
    #: optional speaker descriptor `{id, name, is_user}` (SPEC §40.9)
    speaker: dict | None = None
    # The tool loop knows the exact pass boundaries while streaming. A
    # marker inside a thought makes reconstructing them from the corpus lossy.
    said: str | None = None
    message_id: str = ""
    # The tool audit can precede persist, and overlapping sessions need distinct IDs.
    prompt_id: str | None = None
    passes: list[PromptStats] = field(default_factory=list)


class NothingToRedo(LookupError):
    """Her reply is not the last thing in this session's window any more, so
    there is no reply of hers to say again (SPEC §39.1)."""


class BrainAdapter:
    """Implements the ReplyBrain Protocol over Build #1's AppState."""

    def __init__(self, state: AppState, cfg: Config):
        self.state = state
        self.cfg = cfg
        self._pending: dict[str, _Pending] = {}
        # mind/promptlog.py, wired by the world runtime. None on Build #1's own
        # path, which keeps no such record — the same nullable seam as set_world.
        self.prompt_log = None
        # mind/knowledge.py's store, wired by MindLoop. None on Build #1's path
        # and with MIND_ENABLED=false: no shelf, no block, and every other slot
        # assembles exactly as it did.
        self.knowledge = None
        self._nearness: development.Nearness | None = None
        # mind/workspace.py's two stores (§34), wired the same way and just as
        # nullable — her desk and her skills.
        self.workspace = None
        self.skills = None
        self._on_desk_write = None
        # mind/goals.py's store (§22), wired by MindLoop and just as nullable.
        # Without it the goals block simply isn't assembled — which is Build #1's
        # behaviour and every mindless runtime's.
        self.goals = None
        self._on_goal_write = None
        self.goal_creation_available = False
        # session -> the goal ids the turn being opened told of (§22.8),
        # handed from `_open` to `_admit`, which puts them on the `_Pending`
        self._away: dict[str, tuple[str, ...]] = {}

    @property
    def hand_names(self) -> frozenset[str]:
        """The tools she may call in this reply (§7.4): none on this adapter."""
        return frozenset()

    def question_note(self, text: str) -> str:
        """Host facts to put beside a question about them (§2.5), or ""."""
        return ""

    @property
    def hands_starting(self) -> bool:
        """Whether her tools are on their way but not here yet (§7.2)."""
        return False

    def set_prompt_log(self, prompt_log) -> None:
        """Wire the sink that records what she was actually asked (SPEC §24.2)."""
        self.prompt_log = prompt_log

    def _chat_stream(self, messages: list[dict], passes: list[PromptStats] | None,
                     **params) -> AsyncIterator[str]:
        """Give each pass its own counters, held by the reply that will log it."""
        if passes is not None and self.prompt_log is not None and self.prompt_log.enabled:
            stats = PromptStats()
            passes.append(stats)
            params["prompt_stats"] = stats
        return self.state.chat.stream(
            messages, temperature=self.cfg.temperature, max_tokens=self.cfg.max_reply_tokens,
            **params, **spoken_params())

    def set_knowledge(self, store) -> None:
        """Wire the §20 shelf into the §7.1 assembly (the §20.2 knowledge slot).

        Late-bound for the same reason `set_world` is: the KnowledgeStore belongs
        to the MindLoop, which is built after the brain and not at all when the
        mind is off.
        """
        self.knowledge = store

    def set_goals(self, store, on_write=None) -> None:
        """Wire her own standing list into the §7.1 assembly (the §22 block).

        Late-bound like the shelf and the desk, and for the same reason: the
        GoalStore belongs to the MindLoop. Until this is called she talks with
        no idea what she is already working on — which is how a companion ends
        up promising the same thing three evenings running.
        """
        self.goals = store
        self._on_goal_write = on_write

    def _open_goals(self) -> tuple[list[str], bool]:
        """Her open goals, newest last, as one line each. Never raises: a
        `goals.md` somebody hand-edited into nonsense is a turn without the
        block, not a turn that doesn't happen (the shelf's rule)."""
        limit = getattr(self.cfg, "goals_in_prompt", 12)
        if self.goals is None or limit <= 0:
            return [], True
        try:
            open_goals = self.goals.open_goals()
        except Exception:       # noqa: BLE001 — a mangled goals.md
            log.warning("goal list failed; assembling without it", exc_info=True)
            return [], True
        lines: list[str] = []
        origin = correlate.current()
        if origin and origin.kind == correlate.COMPOSE:
            # The current timer would put its elapsed time straight back
            # into the cue through the list of open goals.
            open_goals = [g for g in open_goals if g.provenance != CHECK_IN]
        selected = open_goals[-limit:]
        for goal in selected:
            # The state is worth a word: "waiting" is the difference between a
            # thing she has not started and a thing she is blocked on, and only
            # one of those is worth asking them about.
            mark = "" if goal.state == "pending" else f" ({goal.state})"
            if goal.kind == "task" and goal.state == "pending" and not goal.steps:
                mark = " (planned, no work step yet)"
            if goal.kind == "task" and goal.made:
                mark += " (recorded writes: " + ", ".join(goal.made[-3:]) + ")"
            if (q := goal.meta.get("question")) and q.get("sent"):
                mark += f" (asked once: {q['text']} — accept their choice, never ask again or duplicate this task)"
            lines.append(f"[{goal.id}] {goal.text}{mark}{self._due_mark(goal)}"
                         f"{self._held_mark(goal)}")
        return lines, len(selected) == len(open_goals)

    def _due_mark(self, goal) -> str:
        """A reminder's own time: its line named the errand and never when."""
        if not goal.meta.get("timer_id") or not goal.due:
            return ""
        try:
            return f" — goes off {dt_of(ts_of_iso(goal.due)).strftime('%A %Y-%m-%d at %H:%M')}"
        except (ValueError, TypeError, OverflowError):
            return ""

    #: The hand that puts a goal's held picture into the conversation (§18.2a).
    SHOW_HELD = "show_held_picture"

    def _held_mark(self, goal) -> str:
        """What the goal line says about a picture it is holding (§22.6).

        Live, 3 Oct: two finished photos sat on two goals waiting for Gate 2,
        the list said only "(active)", and asked how her goals were going she
        said she had not taken either shot yet. The line is the one place the
        talking-self learns the picture exists.
        """
        held = getattr(goal, "held_picture", "")
        if not held:
            return ""
        user = self.cfg.user_name
        mark = f" — the picture is already taken; {user} hasn't seen it yet"
        if self.held_picture_showable:
            mark += f" (`{self.SHOW_HELD}` with this goal_id shows it to them now)"
        return mark

    @property
    def held_picture_showable(self) -> bool:
        """Whether this brain has the hand that shows a held picture. A
        mindless desktop brain has no hands at all."""
        return False

    def set_workspace(self, workspace, skills, on_write=None) -> None:
        """Wire her desk and her skills into the prompt (SPEC §34.3).

        Late-bound like the two above, and for the same reason. Either may be
        None; the corresponding block simply isn't appended.

        `on_write` is called after a desk tool changes a file. The tool server
        is a separate process and writes straight to disk, so nothing in *this*
        one would otherwise know the Vault had changed — and the tick loop only
        commits a tick it believes is dirty. Without this, a note she wrote at
        noon lands in whatever commit happens to fire next, labelled as
        something else entirely.
        """
        self.workspace = workspace
        self.skills = skills
        self._on_desk_write = on_write

    def _desk_block(self) -> str:
        """The two §34 blocks, or "" — built fresh each turn, off the files.

        Both are deliberately *indexes*, not contents. The skills catalog is one
        line per skill (name + when to reach for it) and the desk listing is one
        line per file; the bodies are behind `read_skill` and `read_note`, which
        she calls only once she has decided she wants them. That is what keeps a
        store of twenty skills and a desk of fifty notes affordable on every
        single turn.
        """
        parts = []
        try:
            catalog = self.skills.catalog() if self.skills is not None else ""
        except Exception:       # noqa: BLE001 — a mangled SKILL.md is not a lost turn
            log.warning("skill catalog failed; assembling without it", exc_info=True)
            catalog = ""
        if catalog:
            parts.append(
                "## SKILLS\n\nThings you know how to do. These are names and "
                "when-to-use lines only — call `read_skill` with the name to "
                "get the actual instructions before you follow one.\n\n"
                + catalog)
        try:
            # Which goal each goals/<id>.md is — by id alone they name nothing
            # (§22.3). Before the mind wires its store in, there are none.
            labels = self.goals.desk_labels() if self.goals is not None else None
            desk = (self.workspace.digest(
                limit=getattr(self.cfg, "workspace_digest_files", 20),
                labels=labels)
                if self.workspace is not None else "")
        except Exception:       # noqa: BLE001 — same rule as the shelf
            log.warning("workspace digest failed; assembling without it",
                        exc_info=True)
            desk = ""
        if desk:
            parts.append(
                "## YOUR DESK\n\nFiles you have written for yourself, newest "
                "first. Before changing one, call `read_note` first. Use "
                "`write_note` only to replace the entire note, `append_note` "
                "only when text belongs at the end, and `edit_note` to replace "
                "one unique passage. Set `new_text` to an empty string to remove "
                "a duplicate passage. This is "
                "your scratch space — use it when a thought needs somewhere to "
                "live between now and later.\n"
                # Asked "where is the document?", the live model answered "I've "
                # "tucked it away into my own mind" — with the path sitting right
                # here in its context. The block said what the files are and how
                # to open them, and never that they are real things with real
                # names worth saying out loud.
                "This index proves only that a path exists. Before saying a "
                "fact is in a file, call `read_note` and check the returned "
                "lines. Cite only what those lines show. Never claim to have "
                "checked a note without a successful read. If you know a fact "
                "from conversation or memory, answer from there. If you have "
                "no record, say so.\n\n" + desk)
        return "\n\n".join(parts)

    def _mind_block(self) -> str:
        """Her own recent thinking, bounded and labelled (SPEC §34.5).

        Goals only while she is working them — `active` or `waiting` — and not
        the messages she has queued (`told:`), whose words are already their
        title in the goals block, nor the night's maintenance, which is
        bookkeeping and not thought. Never raises: the shelf's rule.
        """
        if self.workspace is None:
            return ""
        working: list = []
        if self.goals is not None:
            try:
                working = [g for g in self.goals.open_goals()
                           if g.state in ("active", "waiting")
                           and not str(g.provenance).startswith("told:")
                           and not g.meta.get("auto")]
            except Exception:   # noqa: BLE001 — a mangled goals.md
                log.warning("goal list failed; on-your-mind without goals",
                            exc_info=True)
        notes: list[str] = []
        if getattr(self.cfg, "blocks_enabled", False):
            try:
                notes = blocks.on_your_mind(self.cfg.vault_dir)
            except Exception:   # noqa: BLE001 — a broken block costs its line
                log.warning("block notes unreadable; on-your-mind without them",
                            exc_info=True)
        try:
            return self.workspace.on_your_mind(
                working, user_name=self.cfg.user_name, block_notes=notes)
        except Exception:       # noqa: BLE001 — same rule as the shelf
            log.warning("on-your-mind block failed; assembling without it",
                        exc_info=True)
            return ""

    async def _pictures_block(self) -> str:
        """PICTURES YOU HAVEN'T SENT (§18.2a). A mindless desktop brain has no
        shelf and no hand to send from it, so nothing."""
        return ""

    def _question_nearness(self) -> development.Nearness | None:
        """Her embedder, asked which of her own questions a message is about
        (SPEC §43.1). Kept between turns for the vectors it has already made."""
        embedder = getattr(self.state.store, "embedder", None)
        if embedder is None:
            return None
        if self._nearness is None or self._nearness.embedder is not embedder:
            self._nearness = development.Nearness(embedder)
        return self._nearness

    async def _recall_knowledge(self, text: str) -> list:
        """The shelf, searched for this turn. Never raises: a broken index is a
        turn without the block, not a turn that doesn't happen."""
        if self.knowledge is None or self.cfg.knowledge_k <= 0:
            return []
        try:
            return await self.knowledge.asearch(text, self.cfg.knowledge_k)
        except Exception:       # noqa: BLE001 — no embedder, a half-written index
            log.warning("knowledge recall failed; assembling without the shelf",
                        exc_info=True)
            return []

    # -- construction: build the Build #1 brain from the sibling package --------
    @classmethod
    def build(cls, cfg: Config, *, chat_model=None, utility_model=None,
              embedder=None) -> "BrainAdapter":
        # create_app() runs the whole §14 wiring (incl. the "no Vault?" guard) and
        # leaves the AppState on app.state.mvw. We take the state and drop the app.
        # The injected-model params are Build #1's own test seam (§13.3) — the
        # integration test passes fakes so the whole path runs with no model.
        brain_app = create_app(cfg, chat_model=chat_model,
                               utility_model=utility_model, embedder=embedder)
        return cls(brain_app.state.mvw, cfg)

    def resolve_session(self, session_id: str | None) -> str:
        """Return a live session id: reuse the client's if valid + known, else mint
        one (Build #1's ids are server-issued 32-hex, → app/sessions.py)."""
        if session_id and self.state.sessions.get(session_id) is not None:
            return session_id
        return self.state.sessions.create()

    async def _assemble(self, session_id: str, text: str, *, window: list[dict],
                        lore, leave_out: tuple[str, ...] = (), owner_reply: bool = False,
                        speaker: dict | None = None, recall: bool = True) -> object:
        """One assembled prompt (Build #1) + the Build #2 expression block (§6).
        `recall=False` leaves out what a message brings back, for a prompt with
        no message in it yet (`read_ahead`).

        Async for the two lookups alone: each embeds the message, and an
        embedder can hold a call for seconds, so the vectors come from a worker
        while every other character on the node keeps talking (SPEC §2.4)."""
        memories = await self.state.store.arecall(text, self.cfg.retrieval_k,
                                                  leave_out=leave_out,
                                                  her_replies=False) if recall else []
        knowledge = await self._recall_knowledge(text) if recall else []
        soul = self.state.soul_loader.load()                  # read every turn (§5)
        goals, goals_complete = self._open_goals()
        store = self.state.store
        style = store.style.view(store.clock.now(), session_id, self.cfg.reply_length,
                                 reply=owner_reply)
        values = style["effective"]
        inquiry = wished = ""
        if (owner_reply and recall and text.strip() and development.enabled(self.cfg)
                and (not speaker or speaker.get("is_user") is True)):
            inquiry = await asyncio.to_thread(development.recall, self.cfg,
                                              lambda: development.motives(soul), text,
                                              reply=True, near=self._question_nearness())
            wished = await asyncio.to_thread(wishes.note, self.cfg,
                                             settings=bool(style["items"]))
        prompt = asm.assemble(
            soul,
            user_md=self.state.store.prompt_profile(session_id, reply=False),
            summary=self.state.store.read_summary(),
            memories=memories,
            knowledge=knowledge, inquiry=inquiry,
            goals=goals,
            goals_complete=goals_complete,
            goal_creation_available=self.goal_creation_available,
            # Not for a reply said again: what a hand did in the one it
            # replaces stays done (§39.2), so asking for it twice does it twice.
            hands=self.hand_names if owner_reply and not leave_out else (),
            note=self.question_note(text) if owner_reply else "",
            hands_starting=self.hands_starting and owner_reply and not leave_out,
            lore=lore,
            window=self.state.store.prompt_history(window),
            user_msg=text,
            user_name=self.cfg.user_name,
            reply_length=values["reply_length"], style=conversation_style.instructions(values),
            system_budget_tokens=self.cfg.system_budget_tokens,
            lorebook_budget_tokens=self.cfg.lorebook_budget_tokens,
            knowledge_budget_tokens=self.cfg.knowledge_budget_tokens,
            asked_of_her=wished,
            asked_her_thoughts=development.is_open(text),
            speaker=speaker)
        if owner_reply:
            prompt.directive_ids.update(r["id"] for r in style["items"] if r["scope"] == "reply")
        # Build #2's two prompt changes (§9.7): the expression tags on every
        # channel (they are stripped from shown text and drive a body when
        # there is one), and the spoken-style directive ONLY when this turn is
        # going out loud. A text turn told "this is a spoken conversation"
        # cannot text like a person; the channel is on the correlate scope,
        # and a line composed under no scope at all (a reach-out for the
        # inbox) is read, not heard.
        #
        # Both are the same every turn of a room, so they sit with her card;
        # her thinking, her desk and her pictures change now and then (§2.1).
        origin = correlate.current()
        if origin is not None and origin.channel == "voice":
            prompt.add(f"## VOICE\n\n{SPOKEN_STYLE_DIRECTIVE}", asm.STABLE)
        prompt.add(f"## EXPRESSION\n\n{EXPRESSION_DIRECTIVE}", asm.STABLE)
        for block in (self._mind_block(), self._desk_block(),
                      await self._pictures_block()):
            prompt.add(block, asm.STANDING)
        return soul, prompt

    async def _add_hands(self, prompt) -> None:
        """What a turn's prompt says about her hands. A desktop brain has none."""

    async def read_ahead(self, session_id: str, *, channel: str = "web",
                         spare: bool = False) -> bool:
        """Have her model read the part of the next turn's prompt that does not
        wait on what is said (SPEC §2.4). Changes nothing of hers: no session,
        no window, no record. True when there was something to read."""
        chat = self.state.chat
        if not isinstance(chat, ReadsAhead):
            return False
        with correlate.scope(kind=correlate.CHAT_TURN, channel=channel,
                             session_id=session_id or None,
                             spoken=channel == "voice"):
            _soul, prompt = await self._assemble(session_id, "", window=[], lore=[],
                                                 recall=False)
            await self._add_hands(prompt)
            return await chat.read_ahead(prompt.messages, spare=spare,
                                         cache_points=prompt.cache_points,
                                         **spoken_params())

    # -- the ReplyBrain seam ----------------------------------------------------
    async def stream_reply(self, session_id: str, text: str,
                           image: str | None = None,
                           speaker: dict | None = None) -> AsyncIterator[str]:
        """Assemble one turn (Build #1) + the expression directive, then stream.

        `image` is a picture the user sent with this line, already checked and
        shrunk (world/uploads.py), as the base64 data url the model reads. It
        rides *this* prompt only: what stays behind in the window, and in the
        corpus, is the note (§35), because a photo re-sent with every later turn
        would eat the window it was small enough to fit in the first place."""
        async for token in self._stream(
            session_id, text, image, again=False, speaker=speaker
        ):
            yield token

    async def stream_again(self, session_id: str, text: str,
                           image: str | None = None,
                           speaker: dict | None = None) -> AsyncIterator[str]:
        """Another reply to the line she just answered (SPEC §39.2).

        The prompt is the one that line was answered from — the same window,
        your same line last — rebuilt now, so recall and the situation are
        today's. Nothing is appended: your line is in the window already, and
        her new reply takes the place of her last one when it persists.
        Raises `NothingToRedo` before the model is called when her reply is no
        longer the last thing said."""
        async for token in self._stream(
            session_id, text, image, again=True, speaker=speaker
        ):
            yield token

    async def _stream(self, session_id: str, text: str, image: str | None,
                      *, again: bool,
                      speaker: dict | None = None) -> AsyncIterator[str]:
        soul, prompt, turn_index = await self._open(
            session_id, text, again=again, speaker=speaker)
        self._admit(
            session_id, text, image, prompt, turn_index, soul,
            again=again, speaker=speaker)
        messages = asm.with_image(prompt.messages, image) if image \
            else prompt.messages
        async for token in self._chat_stream(
                messages, self._pending[session_id].passes, cache_points=prompt.cache_points):
            yield token

    def _redo_window(self, session_id: str) -> list[dict]:
        """The window her last reply was answered from: the current one with
        that exchange — your line and her reply — taken off the end."""
        n = self.cfg.raw_window_turns
        window = self.state.sessions.window(session_id, n + 2)
        if (len(window) < 2 or window[-1]["role"] != "assistant"
                or window[-2]["role"] != "user"):
            raise NothingToRedo(session_id)
        return window[:-2][-n:] if n > 0 else []

    async def _open(self, session_id: str, text: str, *,
                    again: bool,
                    speaker: dict | None = None) -> tuple[object, object, int]:
        """The assembled prompt for a turn, and its index. A reply said again
        belongs to the turn it replaces — the one `persist` already counted."""
        turn_count = self.state.sessions.get(session_id)["turn_count"]
        leave_out: tuple[str, ...] = ()
        if again:
            window = self._redo_window(session_id)
            turn_index = max(0, turn_count - 1)
            # …and her memory of the exchange being replaced is not recalled
            # into it: the first reply was answered before it existed, and
            # recalling it would hand her the reply you asked her not to give
            leave_out = (f"turn-{session_id}-{turn_index}",)
        else:
            window = self.state.sessions.window(session_id, self.cfg.raw_window_turns)
            turn_index = turn_count
        soul, prompt = await self._assemble(
            session_id, text, window=window,
            lore=self.state.soul_loader.load().lorebook_hits(text),
            leave_out=leave_out, owner_reply=not speaker or speaker.get("is_user", True),
            speaker=speaker)
        if not speaker or speaker.get("is_user", True):
            prompt.add_reply_directives(self.state.store.directives(session_id))
        # A reply, not a greeting or a murmur: only a turn that persists can
        # mark what it told as heard, so only a turn carries the block.
        # Non-user peer turns do not report finished goals meant for the human user.
        is_user = not isinstance(speaker, dict) or bool(speaker.get("is_user", True))
        block, told = self._away_block(again=again) if is_user else ("", ())
        prompt.add(block, asm.REPLY)
        self._away[session_id] = told
        return soul, prompt, turn_index

    #: How far back WHILE YOU WERE AWAY looks, at most (SPEC §22.8). Back after
    #: a fortnight, the last few days are news; the rest is the goals page.
    AWAY_HORIZON_S = 3 * 24 * 3600

    def _away_block(self, *, again: bool) -> tuple[str, tuple[str, ...]]:
        """WHILE YOU WERE AWAY (SPEC §22.8): what she finished since you last
        wrote, that nobody has told you — and the goal ids it names.

        Live, 10 Nov: a README written at 02:17 and closed "drop-in ready";
        the next morning's conversation had no idea it existed, because the
        goals block lists open goals and this one was done. Never raises —
        the shelf's rule: a broken read costs the block, not the turn.
        """
        if self.goals is None:
            return "", ()
        try:
            log_ = getattr(self.state.sessions, "log", None)
            last = (log_.last_said("user", skip=1 if again else 0)
                    if log_ is not None else None)
            since = ts_of_iso(last) if last else None
            now = self.goals.clock.now()
            news = self.goals.unheard(since=since,
                                      oldest=now - self.AWAY_HORIZON_S)
        except Exception:       # noqa: BLE001 — a mangled goals.md, an odd stamp
            log.warning("finished-goal read failed; assembling without it",
                        exc_info=True)
            return "", ()
        if not news:
            return "", ()
        user = self.cfg.user_name
        lines = []
        for goal in news:
            when = dt_of(ts_of_iso(goal.closed)).strftime("%a %d %b, %H:%M")
            where = (f"the work is in {', '.join(goal.made[-3:])}" if goal.made
                     else f"your notes on it are in goals/{goal.id}.md")
            lines.append(f"- {goal.text} — finished {when}; {where}")
        note = (
            f"Work you finished since {user} last wrote to you, that they "
            "haven't heard about from you yet. These come from your goal "
            "list, so they really happened. Tell them in this reply: once "
            "you've answered what they said, a sentence or two in your own "
            "words about what you did, with the path, so they can open it.")
        return ("## WHILE YOU WERE AWAY\n\n" + note + "\n\n" + "\n".join(lines),
                tuple(g.id for g in news))

    def _told(self, pend: _Pending) -> None:
        """The turn that carried WHILE YOU WERE AWAY committed: those goals
        are heard, and a follow-up still waiting to say the same is settled
        (SPEC §22.8). Never raises: the turn is already kept."""
        if not pend.told or self.goals is None:
            return
        try:
            changed = self.goals.mark_heard(pend.told)
        except Exception:       # noqa: BLE001 — the reply stands either way
            log.warning("marking finished goals heard failed", exc_info=True)
            return
        if self._on_goal_write is not None:
            for goal in changed:
                self._on_goal_write(goal)

    def _admit(self, session_id: str, text: str, image: str | None, prompt,
               turn_index: int, soul, *, again: bool,
               speaker: dict | None = None) -> None:
        """Your line into the window — unless it is there already — and the
        turn marked in flight, so `persist` or `abandon` can close it."""
        if image:
            asm.mark_picture(prompt.messages)
        message_id = ""
        if not again:
            message_id = self.state.sessions.append_message(
                session_id, "user", asm.note_picture(text) if image else text,
                speaker=speaker)
        self._pending[session_id] = _Pending(
            prompt, turn_index, soul, again, message_id=message_id,
            prompt_id=self.prompt_log.reserve_id() if self.prompt_log is not None else None,
            told=self._away.pop(session_id, ()),
            speaker=dict(speaker) if isinstance(speaker, dict) else None)

    def abandon(self, session_id: str) -> None:
        """The other close-out: this turn never happened (barge-in, brain error).

        `stream_reply` appends the user's line to the session transcript before
        the first token, because the model must see it — but `persist` is what
        writes her half. A turn torn down in between must undo that half, or the
        next prompt carries an unanswered question and she answers it a second
        time alongside the new one. Idempotent, and a no-op unless *this*
        session had a reply in flight (a greeting or an ambient line appends
        nothing, so cancelling one must never touch the transcript)."""
        pend = self._pending.pop(session_id, None)
        if pend is None or pend.again:
            # A reply said again appended nothing: your line was answered
            # already, and her last reply still stands where it was (§39.2).
            return
        self.state.sessions.drop_last(session_id, "user")

    def _said(self, reply: str) -> str:
        """What she said, of what she generated: the reply less the reasoning
        pass in front of it. Everything but the corpus keeps this (SPEC §2.1)."""
        return answer_of(reply)

    async def persist(self, session_id: str, user_text: str,
                      reply: str,
                      speaker: dict | None = None) -> list[dict]:
        """Build #1's post-turn pipeline, verbatim: corpus line, then journal +
        index + USER.md + summary + exactly one git commit (SPEC §2.1, §9.6, §40.9).

        `reply` is what the model generated, and only the corpus keeps it
        whole: a reasoning model's pass is part of what it did, and training
        data. Her window, journal and memory keep what she *said* (`_said`) —
        the pass is not something she told you, and from 1 Dec 2026 it was
        being remembered, extracted from and summarised as if it were."""
        pend = self._pending.pop(session_id, None)
        if pend is None:
            return []
        effective_speaker = speaker if speaker is not None else pend.speaker
        said = pend.said if pend.said is not None else self._said(reply)
        turn_id = self.state.corpus.log_turn(
            session_id=session_id, turn_index=pend.turn_index,
            messages=pend.prompt.messages, completion=reply,
            model=self.cfg.chat_model, card_version=pend.soul.card_version,
            companion=pend.soul.name.lower(),
            template_version=pend.prompt.template_version,
            gen_params={"temperature": self.cfg.temperature},
            tags=["voice", "again"] if pend.again else ["voice"])
        if self.prompt_log is not None:
            # A pointer, not a copy: the corpus already holds this prompt, and it
            # is the record ratings.jsonl joins against. What the prompt log adds
            # is that a chat turn appears in the same timeline as everything else
            # she asked a model, in the same shape, joinable by the same id.
            self.prompt_log.record(
                kind=correlate.CHAT_TURN, model=self.cfg.chat_model,
                prompt_id=pend.prompt_id, passes=pend.passes,
                template_version=pend.prompt.template_version,
                messages_ref={"file": "corpus/turns.jsonl", "id": turn_id},
                n_messages=len(pend.prompt.messages),
                tokens_in=sum(estimate_tokens(m.get("content") or "")
                              for m in pend.prompt.messages),
                tokens_out=estimate_tokens(reply))
        record = Record(session_id=session_id, turn_index=pend.turn_index,
                        user_msg=user_text, reply=said,
                        speaker=effective_speaker, message_id=pend.message_id)
        if pend.again:
            # Another reply in the place of her last (SPEC §39.3): the line
            # takes it, and what she remembers saying follows. The turn was
            # counted the first time; the corpus keeps both replies.
            self.state.sessions.revise_last(session_id, said, turn_id=turn_id)
            await refile_turn(self.state, record)
            await asyncio.to_thread(self.state.store.consume, pend.prompt.directive_ids)
            self._told(pend)
            return []
        self.state.sessions.append_message(session_id, "assistant", said,
                                           turn_id=turn_id)
        self.state.sessions.bump_turn(session_id)
        await post_turn(self.state, record, session_id, pend.turn_index + 1)
        await asyncio.to_thread(self.state.store.consume, pend.prompt.directive_ids)
        self._told(pend)
        return []

    async def refile(self, session_id: str, user_text: str, reply: str) -> None:
        """You picked a different reply of hers to stand (SPEC §39.3): the
        window already reads it (the log's own fold), so what is left is her
        memory of the exchange — its journal line and its index row."""
        turn_count = self.state.sessions.get(session_id)["turn_count"]
        # A reply kept from 1 to 3 Dec 2026 may still carry its reasoning pass.
        record = Record(session_id=session_id,
                        turn_index=max(0, turn_count - 1),
                        user_msg=user_text, reply=self._said(reply))
        await refile_turn(self.state, record)

    # -- the greeting: she speaks first (SPEC §9.8) -------------------------------
    def _has_history(self) -> bool:
        """Has she met you yet? The journal knows (file-presence semantics, §9.8)."""
        episodic = self.state.cfg.vault_dir / "memory" / "episodic"
        return episodic.exists() and any(episodic.glob("*.md"))

    async def _retire_bootstrap(self) -> None:
        """Consumed once (§9.8): `git mv soul/BOOTSTRAP.md soul/onboarded/…` and
        commit, so file-absence now means "she has met you" and `git log` keeps
        the script that bootstrapped her inspectable. Under the Vault lock and
        off the event loop: it is git, and a turn may be committing beside it."""
        async with self.state.vault_lock:
            def retire() -> None:
                vaultgit.mv(self.state.cfg.vault_dir, "soul/BOOTSTRAP.md",
                            "soul/onboarded/BOOTSTRAP.done.md", force=True)
                vaultgit.commit(self.state.cfg.vault_dir,
                                "first session complete", now=True)
            try:
                await asyncio.to_thread(retire)
            except Exception:
                log.exception("bootstrap retirement failed (retried next greeting)")

    def cold_open(self) -> str | None:
        """The authored first message, while she has not met you (§5.4) — or None
        once she has, which is every arrival after the first.

        This is the text to **show**: a cold open is a *scene* (the card's
        `first_mes`, stage directions and all), not an utterance. The voice
        pipeline strips `*narration*` on its way to TTS, which is right for
        speech and ruinous for this — a scene-shaped cold open reaches the
        transcript as the handful of noises that happened to be in quotes. So
        callers commit what this returns and let the pipeline speak whatever it
        can of it. Pure: the retirement is `stream_greeting`'s to do."""
        soul = self.state.soul_loader.load()
        if soul.bootstrap is None or self._has_history():
            return None
        return soul.bootstrap

    def _last_words(self) -> list[dict]:
        """The tail of the conversation she is greeting them back into (§7.3).

        A greeting used to assemble on `summary.md` alone. The summary folds
        every `summary_every_n` turns, so the *last* turns of a session are
        never folded at all — and it is confident third-person prose, so a
        greeting can assert, flatly, something the transcript settled an hour
        ago. It did: the summary still said she "hasn't gotten the answer" four
        minutes after it was given, and she opened by asking for it again.

        `raw or text` for `window()`'s reason — the model must see what it
        produced. Empty lines are dropped: a selfie is a chat entry with no
        words in it, and a blank turn in the window teaches her to send one.
        """
        chatlog = getattr(self.state.sessions, "log", None)
        if chatlog is None:
            return []
        try:
            rows = chatlog.said(GREETING_LOOKBACK)
        except Exception:  # noqa: BLE001 — no transcript is not a failed greeting
            log.debug("greeting: no transcript to open on", exc_info=True)
            return []
        out = []
        for r in rows:
            content = (r.get("raw") or r.get("text") or "").strip()
            if content:
                out.append({"role": r.get("role", "assistant"),
                            "content": content})
        return out

    def _greeting_context(self) -> str:
        """What her own unanswered lines are worth saying before she speaks.

        Two bubbles into silence is a question already asked, and the host does
        not even call her for a third — but one unanswered line is an open door,
        and whether it reads as "they will be back" or "it has been a while"
        depends on the clock, not on her (SPEC §9.8)."""
        log = getattr(self.state.sessions, "log", None)
        if log is None:
            return ""
        try:
            rows = log.said(GREETING_LOOKBACK)
        except Exception:  # noqa: BLE001 — no transcript is not a failed greeting
            return ""
        trailing = []
        for row in reversed(rows):
            if row.get("role") == "user":
                break
            if row.get("role") == "assistant" and \
                    ((row.get("text") or row.get("raw") or "").strip()):
                trailing.append(row)
        if not trailing:
            return ""
        # Two or more: the world host would not have called her (`greet_is_moot`),
        # but the native window's route has no transcript ring to ask, so this
        # is its only guard — say nothing pressing, at most a soft note.
        if len(trailing) >= 2:
            return GREET_UNANSWERED_LONGING + " "
        try:
            waited = self.guard.clock.now() - ts_of_iso(str(trailing[0].get("ts") or ""))
        except (AttributeError, TypeError, ValueError):
            waited = 0.0
        note = GREET_UNANSWERED_LONGING if waited >= GREET_LONGING_S else GREET_UNANSWERED_FRESH
        return note + " "

    def _stream_unprompted(self, messages: list[dict], *,
                           passes: list[PromptStats] | None = None,
                           cache_points: tuple[int, ...] = ()) -> AsyncIterator[str]:
        """The model call behind a line she says without being asked — a
        greeting here; self-talk, an announcement and a reach-out in the world
        brain. Plain streaming; `ToolBrain` gives it her hands (SPEC §7.4).
        `cache_points` are the assembled prompt's (§2.4)."""
        return self._chat_stream(messages, passes, cache_points=cache_points)

    async def stream_greeting(self, session_id: str) -> AsyncIterator[str]:
        """Stream the continuity opener. The cue itself is NOT appended to the
        transcript (an opener is not a turn the user took), so it never pollutes
        the next window and is never persisted (§7) — but the prompt opens on the
        last few lines that WERE said, because a greeting assembled from the
        rolling summary alone speaks confidently from state up to eight turns old.

        Except on the first-ever arrival, where there is no continuity to open
        from: `BOOTSTRAP.md` is present, so she speaks its authored cold open
        verbatim instead of a completion (§5.4). No model call, and no corpus
        line — the text is hand-written SOUL, not something she generated. That
        one *does* join the session window, unlike every other opener: it is the
        scene her first reply has to follow from, and a model that never saw it
        answers into an empty room. Once the journal shows she has met you, the
        bootstrap is retired and every greeting from then on is memory-grounded."""
        cold = self.cold_open()
        if cold is not None:
            if self.state.sessions.get(session_id) is not None:
                self.state.sessions.append_message(session_id, "assistant", cold)
            for word in cold.split(" "):
                yield word + " "
            return
        if self.state.soul_loader.load().bootstrap is not None:
            await self._retire_bootstrap()

        cue = GREET_CUE.format(user=self.cfg.user_name,
                               context=self._greeting_context())
        _soul, prompt = await self._assemble(session_id, cue,
                                       window=self._last_words(), lore=[])
        # A greeting is never persisted — no corpus line, no transcript entry — so
        # without this the first thing she says every session leaves no record of
        # what it was grounded in.
        with correlate.scope(kind=correlate.GREETING, session_id=session_id):
            said: list[str] = []
            passes: list[PromptStats] = []
            try:
                async for token in self._stream_unprompted(
                        prompt.messages, passes=passes, cache_points=prompt.cache_points):
                    said.append(token)
                    yield token
            finally:
                # in `finally` so a barged-in greeting still records what it was
                # asked and how far it got
                if self.prompt_log is not None:
                    self.prompt_log.record(
                        kind=correlate.GREETING, messages=prompt.messages, passes=passes,
                        completion="".join(said), model=self.cfg.chat_model,
                        template_version=prompt.template_version)
