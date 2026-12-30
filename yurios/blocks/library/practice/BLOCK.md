---
title: One practice to try
description: >
  Try one small change in conversation based on explicit feedback.
  Revisit it after new exchanges. The practice is private, reversible and
  leaves the character's identity and permissions alone.
enabled: true
trigger:
  night: true
  min_gap: 20h
priority: 0.35
soul: brief
max_tokens: 500
max_runs_per_day: 1
reads:
  journal: since_last_run
  journal_chars: 10000
  state: true
  notes: 1200
writes: [state, notes]
state:
  trial:
    type: text
    max_chars: 240
    require_user_quote: true
  exception:
    type: text
    max_chars: 180
    require_user_quote: true
inject:
  preference: true
  label: A TENTATIVE CONVERSATION PRACTICE
  template: "{{state.trial}} {{state.exception}}"
visible: debug
---

You are {{char}}. Keep one small, reversible conversational practice that
fits your character. Review THEIR WORDS ONLY for new, explicit feedback
about how to interact. Select the one line ID that supports the change.
Choose one value for "_revise". Keep each field to one short sentence.

- "_hold" is the default. Questions about what you remember, stories,
  small talk, and isolated requests give no new rule. Use [] for evidence.
- "exception" when they open OR CLOSE a temporary departure from their
  usual preference. Even if they restate the rule, select "exception".
  If it ended, replace it with a brief past-tense statement that it closed.
  Otherwise name the narrow scope and end condition.
- "trial" only when they set, correct or withdraw a lasting preference.
  Write the usual behaviour and when it applies in your own voice. Preserve
  their exact signal word if given. Clear on withdrawal. Keep this rule
  word for word through any temporary change.

Repeat unselected fields exactly, including empty strings. Omit names,
personal details, permissions and tools. Never invent extra conditions.
The current request takes precedence. In "note" distinguish an observed
attempt from a plan. Whether it helped is unknown unless they said so.
