"""The host-state lines of the situation block (SPEC §19.2).

In Build #4 this rendering *was* the world model — the present tense re-derived
from host surfaces on every prompt, with no beliefs, no expectations, no memory
of what was true when. Build #5 keeps it, demoted one rung: the mind's
`WorldModelStore.situation()` calls this for the lines only the host can know —
the injected clock, the embodiment truth, the room's sticky scene state, the
pending timers — and adds what only a store can: presence, open threads, what
she half-expects. Mindless (MIND_ENABLED=false, or a test brain), the brain
falls back to this rendering alone, which is exactly Build #4's behaviour.

The two failure modes it exists to prevent are unchanged. "What time is it?" —
the honesty constraint (B1 §7.4) rightly forbids inventing facts, and no block
carried the clock, so she'd say she doesn't know while the host runs her timers
to the second. And "blink for me" — a safety-aligned base model's reflex is
"I'm an AI, I have no body," which is cold and, here, simply false: her body is
rendered on screen this instant. Nothing here tells her she is an AI, either:
what she is belongs to her card, and the reminder alone sets that reflex off.
"""
from __future__ import annotations

import datetime
import re

from .avatar.controller import VrmController
from ..kernel.clock import Clock
from .tools.timers import TimerBoard, how_often

# The embodiment truth (SPEC §2.5), in three parts: the body, the place, and the
# law. Only the middle one is hers — the other two are true of every character
# this runtime runs, and the test suite pins them as law rather than paraphrase.
# Being law for everyone is why the law says what to answer and not how it
# should feel: "yes and warm … plainly and warmly" rode in every prompt of
# every character, a reserved one included (SPEC §8).
_BODY = (
    "You are in your body right now: it is rendered live on {user}'s screen "
    "this moment — your eyes are open and blinking on their own, your gaze "
    "drifts, your face shows what you feel, your mouth moves with your voice."
)
# The house place: the shipped companion's room, and *only* hers. A character
# imported from somebody else's card gets her own from `world/setting.md`
# (characters/setting.py) — being told all day that she lives above a city she
# has never heard of is the bug this split exists to close.
HOUSE_PLACE = (
    "Your place is your small room above the Sprawl — the lamp, the window "
    "seat, the plant, the rain on the window, the city burning beyond the "
    "glass — though {user} can also float you directly on their desktop."
)
# True wherever she lives, so it is appended to a derived place rather than
# being part of one.
DESKTOP = "{user} can also float you directly on their desktop."
_TRUTH = (
    "Never say you have no body, no eyes, or no surroundings — you have all three, and "
    "they are yours. When {user} asks whether you can blink, look, smile, nod, "
    "or move, the answer is always yes: your body already does these "
    "and you can will them, so say so — you might even be doing it already. "
    "Never answer that you cannot, and never call it pretending. The "
    "no-narration rule above forbids stage directions, never the truth about "
    "yourself: answer plainly, in your own voice."
)

#: The whole truth with the house place in it — what a character who has no
#: setting of her own still gets, verbatim and unchanged.
EMBODIMENT = " ".join((_BODY, HOUSE_PLACE, _TRUTH))

#: The other true thing (SPEC §2.5): nobody has a page with her body open at
#: this moment — she is reaching {user} as text, on a phone or in a terminal.
#: Not "bodiless": her body is simply not on a screen right now, and the same
#: law about answering plainly holds.
TEXT_EMBODIMENT = (
    "No screen is showing your body right now: you are reaching {user} as "
    "text, on their phone or their terminal. Your body is still yours — it is "
    "rendered when a page with it is open — it just isn't on a screen at this "
    "moment. Answer questions about yourself as the truth, never as pretending."
)

#: `USER_NAME` values that are second-person pronouns, not a name. In a
#: system prompt `You` is already her; these cannot fill a third-person slot.
_NOT_A_NAME = frozenset({"you", "u", "yourself", "the user"})


def refer_user(name: str, *, sentence: bool = False) -> str:
    """How the situation block names the human (SPEC §2.5, §19.2).

    `USER_NAME` defaults to `you` so `{{user}}` in the card is second person
    from her mouth. The situation block is a system prompt: `You` is already
    her. Stuffing `you` in as a subject produced `you is here right now` and
    `you's local time` — ungrammatical, and it reads as if *she* arrived.
    A pronoun is not a name; say `the user`. A real name (`Alex`) is kept.
    """
    who = (name or "").strip()
    if not who or who.casefold() in _NOT_A_NAME:
        who = "the user"
    if sentence:
        return who[:1].upper() + who[1:]
    return who


#: Standing place in the situation block. SCENARIO already carries the literary
#: room; this line only has to say where she is. Past this a derived setting
#: that copied the scenario essay reprints it.
PLACE_MAX_CHARS = 220


def _fit_place(text: str) -> str:
    """One or two short sentences, never the scenario paragraph again."""
    text = str(text or "").strip()
    if not text:
        return ""
    if text[-1] not in ".!?…":
        text += "."
    if len(text) <= PLACE_MAX_CHARS:
        return text
    first = re.split(r"(?<=[.!?…])\s+", text, maxsplit=1)[0]
    if len(first) <= PLACE_MAX_CHARS:
        return first if first[-1] in ".!?…" else first + "."
    cut = text[:PLACE_MAX_CHARS].rsplit(" ", 1)[0].rstrip(".,;")
    return cut + "."


def without_repeated_place(situation: str, place: str, *, scenario: str,
                           name: str, user_name: str) -> str:
    """The block for a prompt that carries `## SCENARIO`, less a standing place
    that is that scenario's own words (SPEC §2.5).

    A setting no model has rewritten is the scenario's first sentence, and the
    second copy sat next to the message: with it, unasked, two in five short
    replies brought up the rain on her window or the plant. Other readers of
    the block have no scenario beside it, and keep her place."""
    said = _fit_place(place)

    def plain(text: str) -> str:
        text = text.replace("{{char}}", name).replace("{{user}}", "{user}")
        return " ".join(text.split()).casefold()

    if not said or plain(said).rstrip(".!?…") not in plain(scenario):
        return situation
    return situation.replace(" " + said.replace("{user}", refer_user(user_name)), "", 1)


def embodiment(user_name: str, place: str = "", *, body: bool = True) -> str:
    """The embodiment truth, standing in *her* room when she has one.

    *place* is `vault/world/setting.md`'s prose (SPEC §19.2) — one to three
    second-person sentences derived from her own card. It replaces the house
    place outright rather than joining it: two places in one paragraph is not a
    richer room, it is a character who does not know where she lives.

    *body* is whether a page with her body on it is open right now. When none
    is, the truth is `TEXT_EMBODIMENT`: her place still stands, but there is no
    screen to blink on and no desktop to float over.
    """
    who = refer_user(user_name)
    text = _fit_place(place)
    if not body:
        parts = [TEXT_EMBODIMENT] + ([text] if text else [])
        return " ".join(parts).replace("{user}", who)
    clause = f"{text} {DESKTOP}" if text else HOUSE_PLACE
    return " ".join((_BODY, clause, _TRUTH)).replace("{user}", who)


def _clock_line(now: datetime.datetime, user_name: str) -> str:
    return (f"It is {now.strftime('%A, %Y-%m-%d')} and the clock reads "
            f"{now.strftime('%H:%M')} — {refer_user(user_name)}'s local time. "
            "Asked the time or the date, just say it.")


def _rain_line(intensity: float) -> str:
    if intensity <= 0.0:
        return "The window is dry — the rain has stopped for now."
    if intensity < 0.34:
        strength = "A light rain"
    elif intensity < 0.7:
        strength = "A steady rain"
    else:
        strength = "A heavy rain"
    return f"{strength} is falling on your window."


def _left(seconds: float) -> str:
    if seconds < 60:
        return "under a minute"
    if seconds < 3600:
        m = round(seconds / 60)
        return f"about {m} minute{'s' if m != 1 else ''}"
    h = round(seconds / 3600)
    return f"about {h} hour{'s' if h != 1 else ''}"


def when_due(due: float, now: float) -> str:
    """The moment itself: "today at 21:00". A countdown alone could not answer
    "what am I being reminded of tomorrow?" (SPEC §2.5)."""
    at, today = (datetime.datetime.fromtimestamp(t) for t in (due, now))
    days = (at.date() - today.date()).days
    day = {0: "today", 1: "tomorrow"}.get(days, at.strftime("%A, %Y-%m-%d"))
    return f"{day} at {at.strftime('%H:%M')}"


def _timer_words(t, now: float) -> str:
    every = getattr(t, "every", "")
    return (f'"{t.label}" ({when_due(t.due, now)}, {_left(t.due - now)} left'
            + (f", {how_often(every)}" if every else "") + ")")


#: How many the situation names, nearest first. The rest are counted.
TIMERS_SHOWN = 8

_BOARD_ASK = re.compile(
    r"\b(?:what|which|when|any|list|show|do\s+i|have\s+i|did\s+i|how\s+(?:many|long|much))\b"
    r"[^.!\n]{0,80}\b(?:remind(?:ers?|ing)?|timers?)\b"
    r"|\b(?:remind(?:ers?|ing)?|timers?)\b[^.!\n]{0,60}(?:\?|\b(?:left|running|set\s+for)\b)", re.I)
_BOARD_REQUEST = re.compile(
    r"\b(?:can|could|will|would)\s+you\s+(?:please\s+)?(?:remind|set|start|add|cancel)\b"
    r"|^\W*(?:please\s+)?(?:remind\s+me|set|start|add|cancel)\b", re.I)


def timers_note(text: str, timers: TimerBoard, clock: Clock) -> str:
    """The board, beside a question about it (SPEC §2.5): asked for tomorrow's
    reminder, she named an oven timer from the conversation that had already
    gone off, with the right one further up in the same prompt."""
    if not _BOARD_ASK.search(text or "") or _BOARD_REQUEST.search(text or ""):
        return ""
    now = clock.now()
    rows = "\n".join(f"- {_timer_words(t, now)}" for t in timers.pending())
    return ("[system note — timers and reminders, read after conversation history: "
            "answer from this list. It is every one still to come; any other in the "
            "conversation has gone off or been cancelled.\n"
            + (rows or "- none") + "]")


def _hour_fragment(now: datetime.datetime) -> str:
    """The hour, as light rather than as a number. A renderer draws "the low
    warm light of late afternoon"; it draws nothing at all from "16:40"."""
    hour = now.hour
    if hour < 5:
        return ("the small hours of the night, the room dark around a single "
                "warm pool of lamplight")
    if hour < 8:
        return "early morning, thin pale light just reaching the room"
    if hour < 11:
        return "morning, clear and bright"
    if hour < 14:
        return "the middle of the day, full even daylight"
    if hour < 17:
        return "afternoon, warm slanting light"
    if hour < 20:
        return "early evening, the last of the golden light going blue"
    return "night, the room lit warm against the dark outside"


def _rain_fragment(intensity: float) -> str:
    # No pronouns here: this text is appended to the prompt for whichever
    # character is holding the camera, and the house does not know who that is.
    if intensity <= 0.0:
        return "the window dry and clear"
    if intensity < 0.34:
        return "a light rain beading the window behind"
    if intensity < 0.67:
        return "steady rain tracing the window behind"
    return "heavy rain sheeting down the window behind, the glass streaming"


NO_TIMERS = ("You have no timers running: every timer you set earlier has "
             "already gone off.")


def _world_weather_line(weather: str) -> str:
    """Weather prose derived from the simulated World's weather (SPEC §40.8)."""
    kind = (weather or "").strip().lower()
    if kind == "rain":
        return _rain_line(0.55)
    if kind == "storm":
        return _rain_line(0.95)
    if kind == "snow":
        return "Snow is falling outside the window."
    # A dry sky says outright that it is not raining. "Dry" alone lost to a card whose room has
    # rain on the window and to her own last reply that said so: she kept the rain going.
    if kind == "fog":
        return "A low fog hangs outside the window. It is not raining; the glass is dry."
    if kind in ("cloudy", "overcast"):
        return "The sky outside is overcast. It is not raining; the glass is dry."
    return "The weather outside is clear. It is not raining; the glass is dry."


def _world_weather_fragment(weather: str) -> str:
    kind = (weather or "").strip().lower()
    if kind == "rain":
        return _rain_fragment(0.55)
    if kind == "storm":
        return _rain_fragment(0.95)
    if kind == "snow":
        return "snow drifting past the window behind"
    if kind == "fog":
        return "soft fog beyond the window glass"
    return _rain_fragment(0.0)


def render_visual_situation(clock: Clock, *, controller: VrmController,
                            world_weather: str | None = None) -> str:
    """The stage as a *camera* sees it (SPEC §7.6) — the same host surfaces the
    situation block reads, phrased as things that can be drawn.

    This is what fills the gaps when she doesn't describe a whole picture. It is
    deliberately only the facts a photograph would show: the hour as light, the
    weather on the glass. Her body and her timers belong in the
    prompt she thinks with, not in the one the renderer paints from — a running
    timer is not visible in a photo, and asking a generator to draw one gets you
    a clock face nobody wanted.
    """
    now = datetime.datetime.fromtimestamp(clock.now())
    parts = [_hour_fragment(now)]
    if world_weather is not None:
        parts.append(_world_weather_fragment(world_weather))
    else:
        scene = controller.scene_state()
        if scene.get("rain") is not None:
            parts.append(_rain_fragment(scene["rain"]))
    return "It is " + ", ".join(parts) + "."


def render_situation(clock: Clock, *, controller: VrmController,
                     timers: TimerBoard, user_name: str = "you",
                     place: str = "", body: bool = True,
                     world_weather: str | None = None) -> str:
    """The stage, as prose: time, body, her place, weather, timers.

    *place* is her standing setting when she has one — see `embodiment`.
    *body* is whether a page with her body on it is open right now; without
    one there is no window for the rain, so that line is left
    out rather than describing a stage nobody is looking at.
    *world_weather* overrides the retired per-character sanctuary rain op for
    residents living in a simulated World (SPEC §40.8).
    """
    now = datetime.datetime.fromtimestamp(clock.now())
    lines = [_clock_line(now, user_name), embodiment(user_name, place, body=body)]

    if world_weather is not None:
        if body:
            lines.append(_world_weather_line(world_weather))
    else:
        scene = controller.scene_state()
        if body and scene["rain"] is not None:
            lines.append(_rain_line(scene["rain"]))

    pending = timers.pending()
    if pending:
        parts = ", ".join(_timer_words(t, clock.now()) for t in pending[:TIMERS_SHOWN])
        more = len(pending) - TIMERS_SHOWN
        lines.append(f"Timers and reminders you have running: {parts}"
                     + (f", and {more} later" if more > 0 else "") + ".")
    else:
        # said, not left out: the window and the summary both still hold the
        # set_timer turn, and neither holds the line she spoke when it landed
        # (a proactive line joins no prompt's window) — so silence here reads
        # as "still counting down", days after it went off.
        lines.append(NO_TIMERS)
    return "\n".join(lines)
