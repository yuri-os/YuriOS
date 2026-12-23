"""Why a model call of her own thinking was not made (SPEC §17.3, §17.4).

Apart from `prompts.py`, which raises these, because the night's consolidator
catches one and is imported far below anything that knows how to build a prompt.
"""
from __future__ import annotations


class Withheld(BaseException):
    """A model call of her own thinking that was not made, or was given up.

    The tick catches it around ACT, and it is the only place that ends it. It is a `BaseException`, the way cancellation is, so the `except Exception`
    on its way up does not read it as a failure. A failed promise review is
    retried on a backoff. A failed night job is retried tomorrow. A failed goal
    step goes into the goal's history. None of that happened here: she did not
    fail, you started talking or the day's tokens ran out. A caller that changed something before its call
    and must put it back catches this, puts it back and raises it again.
    """


class YieldedToChat(Withheld):
    """Given up for a conversation (SPEC §17.4)."""


class BudgetSpent(Withheld):
    """Refused before it was made: the day's tokens are gone (SPEC §17.3)."""

    def __init__(self) -> None:
        super().__init__("today's token budget for her own thinking is spent "
                         "(MIND_DAILY_TOKENS)")
