---
title: The weather between us
description: >
  How the last few conversations have felt, as one word she carries into the
  next one — light, easy, heavy or raw — and one line of why. It changes
  nothing about who she is; it only lets her walk in knowing how the last
  time ended.
enabled: true
trigger:
  turns: 6
  every: 8h
  min_gap: 1h
priority: 0.4
soul: brief
max_tokens: 400
max_runs_per_day: 6
reads:
  journal: since_last_run
  journal_chars: 5000
writes: [state]
state:
  weather:
    type: choice
    values: [light, easy, heavy, raw]
    start: easy
  why:
    type: text
    max_chars: 140
inject:
  label: HOW THINGS HAVE FELT LATELY
  template: "Lately it has felt {{state.weather}} between you and {{user}}: {{state.why}}"
visible: debug
---

Read the last few exchanges — ME is {{char}}, THEM is {{user}} — and say how
they felt, as one of: light (playful, quick), easy (comfortable, ordinary),
heavy (something weighing on one of them), raw (hurt, a fight, something
painful said). Then "why": one short line, in plain words, that she could
carry into the next conversation without quoting anyone.
