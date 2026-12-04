---
title: A standing check
description: >
  A blank to fill in: once a week she reads what was said about one topic and
  keeps a running note on it. Change the title and the prompt to the topic —
  their running, a project, how they've been sleeping — and it is a block.
  Desk only, so it starts at once.
enabled: false
trigger:
  every: 7d
  min_gap: 1d
priority: 0.3
soul: brief
max_tokens: 600
max_runs_per_day: 1
reads:
  journal: since_last_run
  journal_chars: 8000
  notes: 2000
writes: [notes]
visible: debug
---

Read what {{user}} said since you last looked — ME is {{char}}, THEM is
{{user}} — about THE TOPIC (write it here). Keep one note: where it stands
now, what changed, and one thing worth asking about next time. If they said
nothing about it, say so in one line.
