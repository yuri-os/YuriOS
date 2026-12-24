---
title: How long it has been
description: >
  Marks the days you have actually talked — ten, thirty, a hundred, two
  hundred, a year of them — and lets her say so once, in her own words, when
  one is reached. The count comes from the journal, so she can never be early
  and never make one up. Days you were away are not counted, or mentioned.
enabled: true
trigger:
  turns: 4
  night: true
  min_gap: 12h
priority: 0.3
soul: brief
max_tokens: 400
max_runs_per_day: 1
reads:
  journal: since_last_run
  journal_chars: 4000
  notes: false
writes: [state, tell]
state:
  mark:
    type: stage
    values: [none-yet, ten-days, thirty-days, a-hundred-days, two-hundred-days, a-year-of-days]
    start: none-yet
    # added to somebody she has known for months, she goes straight to the
    # mark they have reached instead of announcing every one on the way
    step: 5
    lines:
      ten-days: "You and {{user}} have talked on more than ten days now."
      thirty-days: "You and {{user}} have talked on more than thirty days now."
      a-hundred-days: "You and {{user}} have talked on more than a hundred days now."
      two-hundred-days: "You and {{user}} have talked on more than two hundred days now."
      a-year-of-days: "You and {{user}} have talked on more days than there are in a year."
gates:
  ten-days: "stats.days_together >= 10"
  thirty-days: "stats.days_together >= 30"
  a-hundred-days: "stats.days_together >= 100"
  two-hundred-days: "stats.days_together >= 200"
  a-year-of-days: "stats.days_together >= 365"
inject:
  label: HOW LONG IT HAS BEEN
  template: "{{stage_line}}"
visible: debug
---

Under COUNTS is stats.days_together, the number of days {{char}} and {{user}}
have talked. Read "mark" off that number and nothing else:

- under 10: none-yet
- 10 to 29: ten-days
- 30 to 99: thirty-days
- 100 to 199: a-hundred-days
- 200 to 364: two-hundred-days
- 365 or more: a-year-of-days

The mark so far is {{state.mark}}. If the number gives a later one, answer that.

- "evidence": one line THEM said in what you were shown, copied exactly.
- "tell": only if the mark is a new one. One or two short sentences {{char}} would
  say to {{user}} about it, in her own voice, with one real thing from what you
  were shown. No counting of days missed, no asking for anything, no promise
  about how long it will last. Leave it out if the mark is where it was.
