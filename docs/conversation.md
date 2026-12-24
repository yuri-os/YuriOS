# In the room

What you can do from the chat column of any room — the World, the Live2D page and the text room
all carry the same one. Only what is marked as using free time or the mind needs the
[mind](mind.md) running, and every
change shows in every room you have open, because each is an event on the one bus
([API → the event bus](api.md#the-event-bus)).

To check what she remembers about you, correct it or set something temporary, see
[Review a character's memory](memory.md).

## How long she answers

Two buttons sit beside the composer — shorter and longer — with the length she is on between
them: `terse`, `brief`, `natural`, `full` or `expansive` (SPEC §38). `natural` keeps a greeting
or small talk to a few sentences and lets a real question take a paragraph or two. A press saves
her own setting at once, with no restart, and moves the control in every open room. Stepping back
to the house's length clears hers rather than storing a copy. The house default is `REPLY_LENGTH`
([Configuration](configuration.md#brain)).

This is not `MAX_REPLY_TOKENS`: that is a ceiling that cuts a reply off mid-sentence, while the
length asks her for a shorter one.

## Another reply

Her newest reply in a room carries a small **↻** (SPEC §39), which asks her for another reply
to the same line of yours. It streams into her line rather than under it, and the reply it
replaces is kept beside it; once there are several the control reads `‹ 2/3 ↻`, and **‹** and
**›** step between them. Whichever one stands is the
one the conversation goes on from: her next prompt, her memory of the exchange and a 👍/👎 all
read that one. Going on — saying something after it — is the choice, and is recorded for training
as which reply you preferred.

Only her last reply can be asked again, and only one drawn in a room: a Telegram reply has already
been delivered and a spoken one already said. The control leaves the line the moment anything is
drawn under it. Asking again is a turn like any other, so **Stop** (or `Escape`) cancels it and a
failure leaves her line as it was. What a tool did in the reply being replaced stays done.

## A line that got no reply

If her turn on a line of yours fails, the line stays with two controls: **resend** (a fresh turn
at the bottom, which takes the old line off as the new one lands) or **× delete** (gone from the
conversation and every room). The same goes for a line YuriOS was still answering when it was
closed or crashed.

## Steering a conversation

Open **Conversation** above the message box to adjust reply length, questions, initiative,
reassurance, playfulness or listening. Choose a preset to preview its changes. **Just listen**
asks her to hold advice until you request it. **Use defaults** resets the fields for the
selected duration. Review lasting edits before saving. You can undo the last lasting edit
while the room stays open.

**Next reply** lasts through one successful reply to you. **This session** ends with the
session or a restart. **Until** survives a restart and shows your local end time. **Always**
sets what returns when temporary changes end. Use the × above the message box to end a
temporary change early. These controls also work with the mind switched off.

Background work and interruptions affect every room for this character. Choose **Until**
or **Always** to change them. **Work quietly** lets permitted work continue while holding
unsolicited messages. Timers, requested reports and anything she promised you still arrive.

In **Inner Life → Now**, **Interests** shows up to three subjects and their sources.
**Explore together** adds a suggestion to your draft. Edit it before sending.
**Set aside** removes a subject from spontaneous suggestions. You can still bring it up.
If it is one of her own plans, she keeps it but works on it last.

## Questions waiting on you

When a task needs a decision, her question appears once in chat. You can answer there or
under **Waiting for you**. Pick a choice, delegate with **You choose**, give your own
answer with **Other…**, or cancel the plan. A clear reply such as “Let's go with the café”
also works, even before she has asked. If several questions could fit, use the buttons to identify the right one.
She keeps the task open across restarts until you decide.

## Together

Open **Together** above the message box. A conversation can stay open indefinitely.
Try typing “Let's plan a trip to Japan together” or “Let's get back to our Japan trip”
in chat. Review the suggestion or choose **Send as written** to keep talking in chat.
**Save recent chat** copies up to 12 eligible lines. The original chat stays in place.

Each activity has a separate thread. **Notes & settings** holds shared context,
established decisions, open questions, an optional next step and up to four workspace
files. The model sees short excerpts from the linked files. For research it can also
use the reference library while the mind is on. Use **Your turn** to invite a contribution.
A suggested direction fills the input so you can change it before sending.

In a story, **Save scene** adds your words to the manuscript. **Add to manuscript** keeps
a contribution from the thread. Review or edit the whole text under **Manuscript**.
**More** opens the activity in Files or exports the thread as Markdown. Activity records
stay in the character's Vault and its history. Archiving or abandoning stops work and
keeps the record readable. A finished activity can be resumed. Fiction in Together stays separate from personal memory.

**Together only** is the default. **Think about it** invites one idea for the next
session. **Work on it** asks for a draft of the task you specify. These use free time
while you're away, subject to the mind, its budget and background settings. They can
draw on local material. They cannot browse, contact anyone or carry out external actions.
A pause protects the activity even if a draft is already being written.

After a break the chat can show **Pick up where you left off** with up to three shortcuts.
Resume a thread, open finished work, answer an existing question, or reach an inbox message
that's older than the chat on screen. **Show** reads back through earlier chat until the message
is drawn. A message already in the chat is marked where it sits and gets no row.
Opening a file leaves the news available for your next conversation.

The routes behind all of this are in [HTTP & event API → Conversation](api.md#conversation),
[Memory](api.md#memory) and [Together](api.md#together).
