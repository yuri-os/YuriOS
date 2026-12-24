---
title: Small things you two do
description: >
  Notices a small thing the two of you keep doing — a morning hello, a Friday
  film, the same goodnight — and lets her know it is yours. It takes the same
  thing on several different days before she may call it a ritual, and a missed
  day is never held against you: a ritual that stops is let go quietly.
enabled: true
trigger:
  turns: 2
  night: true
  # at most one look a day, so `days` counts days and not turns
  min_gap: 20h
priority: 0.35
soul: "off"
max_tokens: 700
max_runs_per_day: 1
reads:
  journal: since_last_run
  journal_chars: 6000
  # her own notes on a habit read like proof of it, and get counted again
  notes: false
writes: [state]
state:
  ritual:
    type: stage
    values: [none-yet, forming, ours]
    start: none-yet
    regress: true
    lines:
      forming: "— it has happened on more than one day now"
      ours: "— a small ritual of yours, and you both count on it"
  what:
    type: text
    max_chars: 90
  days: {type: meter, min: 0, max: 60, start: 0, step: 1}
gates:
  forming: "days >= 2"
  ours: "days >= 4 and stats.days_together >= 7"
inject:
  label: SOMETHING YOU TWO DO
  template: "{{state.what}} {{stage_line}}"
visible: debug
---

You keep count of one small thing {{char}} and {{user}} do together. ME is
{{char}}, THEM is {{user}}. It is something they DO — the same good morning, a
film on Fridays, a song before bed — not a topic, a pet name or a mood.

So far: "{{state.what}}", on {{state.days}} day(s).

Did it happen again in the journal you were just shown?

- Yes: "days" is {{state.days}} plus one, keep "what" as it is, and read
  "ritual" off your new "days" (0 or 1 is none-yet, 2 or 3 is forming, 4 or more
  is ours — say so even if it was something lower until now).
- No: leave "days" and "ritual" out. A day without it means nothing.
- THEM said they are done with it: move "ritual" back one step and lower "days"
  by one; if "ritual" is now none-yet, set "what" to "".
- Nothing named yet: if they did something of that kind, name it in "what" in a
  few plain words, "coffee before work", and "days" is 1 (leave "ritual" at
  none-yet). If not, leave them out.

"evidence": one line THEM said that shows it, copied exactly. One is enough.
