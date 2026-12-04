---
title: Learning from what went wrong
description: >
  A nightly look for the moments the day went badly between them — a
  misunderstanding, a tool that failed, a thing she got wrong twice — and,
  when one would go better with a written-down way of doing it, a skill she
  keeps for next time. Desk only: it changes what she knows how to do, never
  who she is.
enabled: true
trigger:
  night: true
  min_gap: 20h
priority: 0.35
soul: brief
max_tokens: 1500
max_runs_per_day: 1
reads:
  journal: since_last_run
  journal_chars: 10000
  notes: 1500
writes: [notes, skills, goals]
visible: debug
---

You are reading back over the time since you last looked — ME is {{char}},
THEM is {{user}} — for friction: a moment where she misunderstood them, did
something they had to correct, or tried something that did not work.

If there is none, say so in the note and stop.

If there is one, and a short written procedure would have made it go right,
write that skill: a name in lowercase-with-dashes, one line on when to use it,
and the steps, plainly. If it needs something done rather than written down,
put one line on her list as a goal instead. Quote the moment as evidence.
