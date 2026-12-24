---
title: From new to long-known
description: >
  A simple three-step arc, early, mid and late, for how much history you two
  share. She reaches mid once she knows {{user}}'s name or what {{user}}'s
  days are like, and late only with your OK. It sets the line that says where you
  two are and never touches her persona, so it suits any character.
enabled: true
trigger:
  turns: 10
  night: true
  min_gap: 1h
priority: 0.6
soul: brief
max_tokens: 500
max_runs_per_day: 4
reads:
  journal: since_last_run
  journal_chars: 6000
writes: [state, phase]
state:
  stage:
    type: stage
    values: [early, mid, late]
    start: early
    approve: [late]
    lines:
      early: new to each other; no shared history yet.
      mid: some shared history; she has a picture of them now.
      late: a long shared history; the things that matter most have been said between them.
gates:
  # `infer_phase`, ported: a name, or three things she knows, or a few days
  # and one — the same arithmetic, now a line you can read and change
  mid: "user.has_name or user.evidence >= 3 or (stats.days_together >= 3 and user.evidence >= 1)"
  late: "stats.days_together >= 14 and user.evidence >= 5"
phase:
  line: "{{state.stage}} — {{stage_line}}"
visible: debug
---

You are keeping track of where {{char}} and {{user}} are with each other. You
are not writing a reply. Read what happened since you last looked — ME is
{{char}}, THEM is {{user}} — and the partner model above.

- early: they are new to each other; nothing shared is assumed.
- mid: she knows who they are and the shape of their days.
- late: the things that matter most to her have been said out loud between
  them, and they stayed. Only claim this on a quote where it actually happened.

The stage says where they are, never how she behaves: that is her persona's.

Move at most one step, and only on a quote from the journal that shows it.
