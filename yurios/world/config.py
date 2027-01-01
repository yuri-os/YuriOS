"""Typed configuration (SPEC §11 + §25) — extends Build #2's, which extends Build #1's.

The `desktop.config.Config` already holds every brain + voice knob
(models, Vault, STT/TTS/VAD, the loop). This subclass adds the Build #4 knobs
this build inherits — the hands, the room — and Build #5's own: the mind
(§15–§18), the budget governor (§17.3), DREAM (§21).
"""
from __future__ import annotations

from pathlib import Path

from pydantic import Field

from yurios.desktop.config import Config as VoiceConfig


class Config(VoiceConfig):
    port: int = 8768                            # +1 off Build #4's 8767
    # Whether an owner signed in from another device may change what names a
    # program this machine runs (SPEC §11.3). Off: those need a direct local
    # connection, so a stolen token reaches her and not a shell.
    remote_host_commands: bool = False
    companion_name: str = "yuri"                # the `hello` event + the chat header
    # Set by the host, not by you (host.config_for_character): which registry id
    # this runtime *is*. A single-companion install has no registry and leaves it
    # empty. It exists because a notification has to be clickable — the shell
    # needs `/characters/<id>/sanctuary/` to open the room the reach-out came
    # from, and "the character named Mia" is not a URL.
    character_id: str = ""

    # --- the hands: tools over MCP (SPEC §7) ---
    # mcp = the real in-repo MCP server over stdio (§7.2). fake = deterministic
    # offline results (tests, and a no-deps demo). off = no hands — she talks
    # about doing things instead of doing them (Build #2 behaviour).
    tools_backend: str = "mcp"                  # mcp | fake | off
    tool_max_calls_per_turn: int = 16           # calls one reply or one step may chain (§7.3)
    tool_timeout_s: float = 10.0                # per-call timeout (§7.3)
    tool_log_dir: Path = Path("./tool-logs")    # JSONL audit, one line per call (§7.3)
    tool_rate_timer: int = 6                    # calls/minute, token bucket (§7.3)
    tool_rate_goal: int = 6                     # explicit conversational goals
    tool_rate_desk: int = 20                    # her workspace + skills (§34.2):
                                                #   local writes, no outside party
                                                #   — a loop-catcher, not a ration
    timer_max_minutes: int = 1440               # set_timer upper bound (§7.1):
                                                #   a day, so "wake me tomorrow"
                                                #   is a timer and not a refusal
    tool_rate_selfedit: int = 1                 # `propose_edit` (§23) — the one
                                                #   hand that reaches at who she
                                                #   is. Deliberation, not a loop
    tool_rate_blocks: int = 2                   # `propose_block` (§41.6): a block
                                                #   is a standing decision, not
                                                #   something to draft in a loop

    # --- the web: search, read, research (SPEC §7.7) ---
    # searxng = your own metasearch instance — keyless AND third-party-less,
    # which is the local-first argument applied to the one capability that
    # usually hands your curiosity to somebody else. fake = deterministic
    # offline rows (tests, demos). off = no web hands at all: the three tools
    # aren't advertised, the SELFIE_BACKEND=off rule.
    #
    # DEFAULT IS OFF. A SearXNG instance is something you have to stand up
    # first, and a hand that always errors is worse than a hand she doesn't
    # have. Set this to `searxng` once the instance below answers.
    #
    # NOTE the instance needs `json` in its settings.yml `search.formats` — it
    # is disabled by default and the symptom is a 403 on every query.
    search_backend: str = "off"                 # searxng | fake | off
    searxng_url: str = "http://localhost:8080"
    search_results: int = 5                     # rows per web_search
    search_language: str = "auto"               # SearXNG decides; see SPEC §7.7
    search_safesearch: int = 0                  # 0 none | 1 moderate | 2 strict
    fetch_timeout_s: float = 8.0                # one page, inside TOOL_TIMEOUT_S
    fetch_max_bytes: int = 2_000_000            # read_page stops here
    research_max_pages: int = 5                 # ceiling on `research(depth=…)`
    research_max_calls: int = 100               # estimated model calls per run (§7.7)
    tool_rate_search: int = 6                   # calls/minute
    tool_rate_read: int = 6
    tool_rate_research: int = 2                 # a run is many requests — cheap
                                                #   to ask for, expensive to serve

    # --- other people's hands: third-party MCP servers (SPEC §7.2) ---
    # A JSON file in the familiar `{"mcpServers": {...}}` shape, so a server
    # config you already have somewhere else pastes straight in. Empty (the
    # default) means the in-repo server alone — exactly today's behaviour.
    # Mounting a server gives her its tools, rate-limited but not reviewed.
    mcp_servers: str = ""                       # path to mcp-servers.json
    tool_rate_external: int = 4                 # default bucket for a discovered
                                                #   tool with no rate of its own

    # --- pictures *in*: showing her something (SPEC §35) ---
    # The mirror of the camera below — that one is what she sends you, this is
    # what you can send her, and it exists only when the model on the other end
    # of the chat seam takes image parts as well as text. `auto` asks the
    # provider at boot (app/providers/vision.py) and believes the answer; `on`
    # and `off` are the override for the case it gets wrong, because a probe
    # does not get the last word on something the user can see with their own
    # eyes. Off (or a text-only model) means the composer has no paperclip and
    # POST /api/uploads is refused — an affordance that errors is worse than
    # one that isn't there.
    chat_image_input: str = "auto"              # auto | on | off
    upload_dir: Path = Path("./uploads")        # what you sent her, served at
                                                #   /api/uploads/<name>
    # Sent pictures are re-encoded before she sees them (world/uploads.py): the
    # long side is capped, EXIF orientation is applied and then dropped with the
    # rest of the metadata. The cap is a context-window knob as much as a
    # bandwidth one — an image is worth a four-figure number of tokens, and 1024
    # is about the smallest that still reads handwriting.
    chat_image_max_px: int = 1024
    upload_max_bytes: int = 12_000_000          # what the route accepts, before
                                                #   the re-encode shrinks it
    upload_keep: int = 200                      # newest N kept on disk; older
                                                #   files are pruned on save

    # --- her camera: selfies via the forge (SPEC §7.6) ---
    # openrouter = hosted generation (needs OPENROUTER_API_KEY, keeps the GPU
    # free). mock = deterministic placeholder cards, no key, no network (tests,
    # demos). off = no camera — the tool isn't advertised. A missing key
    # degrades openrouter → mock with one loud WARNING (the voice-fakes
    # philosophy). Default model: seedream — cheap enough for casual selfies;
    # sourceful/riverflow-v2.5-pro is the brand-art register (pricier, one knob).
    selfie_backend: str = "off"                 # openrouter | diffusers | mock | off
    selfie_model: str = "bytedance-seed/seedream-4.5"
    selfie_dir: Path = Path("./selfies")        # saved shots, served at /selfies/
    # Optional overlay yaml merged over the shipped template library
    # (forge/templates.py — sections merge key-by-key). The shipped library
    # stays everyday; personal registers are the user's own file, kept inside
    # the installation folder (`data/` is never committed) and never judged for
    # what is in it. Set but missing → one loud WARNING and the shipped library
    # alone.
    selfie_templates_extra: str = ""
    # Her *own* template library, which REPLACES the shipped one rather than
    # merging over it (characters/selfiebook.py). Empty, or a path with no file
    # there, means the shipped book — which is what every character has until
    # somebody edits her library in the studio. A character runtime points this
    # at `data/characters/<id>/selfie.yaml` (host.py, `config_for_character`);
    # the overlay above still layers on top of whichever base wins, so a
    # house-wide register keeps working for characters with no book of their own.
    selfie_templates: str = ""
    # Whose likeness the camera renders — an appearance yaml (forge/character.py).
    # Empty = the shipped Yuri, which is the right answer for a single-character
    # house; a character runtime points this at her own `appearance.yaml`
    # (host.py, `config_for_character`), because rendering one character with
    # another's face is the one failure a camera must never have.
    selfie_character: str = ""
    tool_rate_selfie: int = 2                   # calls/minute — images are expensive
    # `show_picture` — the same camera pointed at anything that isn't her. Its
    # own bucket rather than a share of the selfie one: they cost the same GPU
    # but they are different urges, and spending her selfie budget on a photo of
    # the rain shouldn't stop her sending you her face a minute later.
    tool_rate_picture: int = 2

    # --- the local camera: SELFIE_BACKEND=diffusers (your GPU, no third party) ---
    # An SDXL .safetensors checkpoint loaded in-process (Illustrious-lineage
    # recommended; e.g. a Pie Model from Civitai). The file is user-supplied —
    # never shipped. Defaults are the Pie author's own: DPM++ 2M / Karras /
    # 30 steps / CFG 5 / hires fix on. ~7 GB fp16 resident; cpu_offload trades
    # speed for headroom. Missing deps or checkpoint degrade to mock, loudly.
    selfie_local_model: str = ""                # path to the .safetensors checkpoint
    # House settings' Checkpoints page (SPEC §11.5): where it downloads to — blank
    # is the folder SELFIE_LOCAL_MODEL is in, else ./models/checkpoints — and
    # the Civitai key it lists and downloads with. All are read from .env
    # when used, so none waits for a restart. Hugging Face needs no key; its
    # token is for gated models, and for the gated files the krea2 backend
    # fetches (that one reads it at boot).
    selfie_checkpoint_dir: str = ""
    civitai_api_key: str = ""
    hf_token: str = ""
    selfie_local_device: str = "cuda"           # cuda | mps (either = this machine's GPU) | cpu
    selfie_local_steps: int = 30
    selfie_local_cfg: float = 5.0
    selfie_local_hires: bool = True             # the A1111 "Hires fix" second pass
    selfie_local_hires_scale: float = 1.5
    selfie_local_hires_denoise: float = 0.35
    selfie_local_cpu_offload: bool = False
    # Krea 2 checkpoints (a diffusion transformer, not a UNet) are detected from
    # the file and loaded by the krea2 backend instead — they share the knobs
    # above but need their own sampling numbers, because SDXL's 30/5.0 burns a
    # distilled Krea 2. 0 / -1 mean "read it off the checkpoint": 8 steps at
    # guidance 0.0 for a turbo/TDM export, 28 at 4.5 for a base one.
    selfie_krea2_steps: int = 0
    selfie_krea2_cfg: float = -1.0
    # Anima checkpoints (the Cosmos diffusion transformer) are detected the same
    # way and loaded by the anima backend. Their sampling is SDXL's own — ~30
    # steps at guidance 4–5 — so they use SELFIE_LOCAL_STEPS / _CFG above; the
    # hires pass is SDXL-only.
    # When a local render is requested and free VRAM won't hold the resident
    # pipeline, park her LLM for the render's duration: LM Studio models are
    # evicted and re-pinned via the boot path's ensure_resident; direct gguf/
    # contexts (llama.cpp, in-process) are closed and reloaded. Seconds of
    # render instead of a minute of offload; her brain is always restored, even
    # on a failed render.
    selfie_llm_park: bool = True
    # Room her brain needs on the card after a render, in GiB. The camera keeps
    # its pipeline warm between renders (worth ~25 s a selfie) only while this
    # much VRAM is still free with the pipeline loaded — otherwise the brain
    # reloads beside it, the card fills, and the *next* render OOMs. Raise it
    # if your chat model is bigger than ~7.5 GiB on the card.
    selfie_warm_headroom_gib: float = 7.5
    # Whether that test decides at all. Off keeps the pipeline loaded between
    # shots however little room is left for her model: quicker selfies, and on
    # a Mac every reply slower while the two swap.
    selfie_unload_when_tight: bool = True
    # How long a warm local pipeline sits unused before it is dropped (SPEC
    # §7.6a). The headroom test above asks whether her *brain* still fits
    # beside it — a hosted brain (openrouter/… chat and utility) is not on
    # this card at all, so that question answers yes forever and the
    # pipeline would otherwise stay in VRAM until restart. 0 = drop after
    # every render; negative = keep it loaded. Default one hour, matching
    # the voice stack's "empty room" convention (`VOICE_UNLOAD_AFTER_S`).
    selfie_unload_after_s: float = 3600.0

    # --- her voice, on demand (SPEC §9.9 — world/voicestack.py) ---
    # Kokoro + faster-whisper + silero are the heaviest thing a runtime holds,
    # and only /ws/voice ever wants them: the text room, /api/chat, the channels
    # and the mind all run on the brain alone. So the stack loads when a client
    # opens the audio socket and is freed when the last one closes it — a node
    # hosting six characters keeps one voice resident, not six.
    voice_preload: bool = False                 # 1 = warm at boot instead (single-companion)
    # How long an empty room keeps her voice before it's freed. A page reload is
    # a disconnect too, and paying 20 s of model loading for an F5 is worse than
    # holding the memory a minute. 0 = drop it the moment the last client goes;
    # negative = never unload once loaded.
    voice_unload_after_s: float = 60.0

    # --- the mind: the always-on tick loop (SPEC §15–§18) ---
    mind_enabled: bool = True                   # off = Build #4 behaviour minus ambient life
    mind_seed: int = 0                          # 0 = unseeded; tests pin a seed
    mind_act_threshold: float = 0.4             # gate 1: salience-to-act (§18.1)
    mind_interrupt_threshold: float = 0.6       # gate 2: salience-to-interrupt (§18.2)
    mind_max_interrupts_per_day: int = 3        # the hard daily cap (§18.2)
    mind_reach_out_gap_s: float = 300.0         # min gap between unsolicited reach-outs (0 = none)
    # Quiet hours, local: nothing she initiates goes out from the first until the
    # second, unless they are up and talking to her (§18.2). The same hour twice
    # is no quiet hours at all.
    mind_quiet_start_hour: int = 22
    mind_quiet_end_hour: int = 9
    # Missing them (§18.2d): after this long with no word either way she writes
    # first, about the silence itself. 0 = never. Everything else that makes her
    # reach out needs something to say; this needs only that they are gone.
    mind_check_in_s: float = 0.0
    mind_check_in_limit: int = Field(default=0, ge=0)
    mind_words_keep_h: float = 72.0             # hours before a decided draft is re-worded for now (0 = never)
    mind_consider_cooldown_s: float = 3600.0    # min gap between re-chewing one goal
    # How many working ticks one goal gets before it has to wait or be let go
    # (SPEC §22). The bound is what keeps "she works on it across ticks" from
    # becoming "she chews the same goal forever": three steps is enough to read
    # the desk, do a thing, and write down where it got to.
    mind_goal_max_steps: int = 3
    # How many hands one of those steps may chain before it answers (SPEC
    # §26.2), never past `tool_max_calls_per_turn`. Its own number, not the
    # reply's: each round resends the whole step, so a chain costs the square
    # of its length. On 7 Oct a goal the stock-take filed spent its step
    # rereading the desk — twelve hands, ~113k of a 200k day — before writing
    # one note. Four was enough to read and then write on a short note; on a
    # long one a step spent all four reading (30 Nov: four pages, lines 1–244
    # of a 291-line archive) and had none left to write with. Eight reads a
    # long note and still writes, three steps running.
    mind_goal_max_hands: int = 8
    # Goals of her own, out of the night's stock-take (§22.1). On, because a
    # companion who can only ever want what you asked her to want is the thing
    # this project is trying not to build — and off is one click away, next to
    # the goals themselves. The cap is what keeps an every-night job from
    # silting the list up; expiry does the rest, since these are filed
    # open-minded with a due date and `reconsider()` lets go of the ones she
    # never advanced.
    mind_goal_filing_enabled: bool = True
    mind_self_goals_max: int = 3
    # Free time (§22.7): with nothing on her list ready and nothing to react
    # to, how often she looks back over her days and decides what to do next.
    # 0 = never, which is a mind that stops the day its list runs dry.
    mind_development: bool = True               # private SOUL-directed inquiry, SPEC §43.1
    mind_muse_cooldown_s: float = 7200.0
    # A document you hand to her desk (§34.6). On: it wakes her, from any state,
    # to read it and decide what to do with it — model calls, at 4am if that is
    # when it arrived. Off: she notices it at once (a journal line, no model)
    # and decides when she is next active — ENGAGED or IDLE, i.e. once you are
    # back. Either way the decision is hers, and nothing about the file changes.
    mind_inbox_wake: bool = True
    # How long a goal sits in `waiting` on work it dispatched before the loop
    # wakes it anyway. `task_completion` is the ordinary way back; this is the
    # safety net for the run that died without posting one, because a goal
    # stranded in `waiting` is invisible to every gate she has.
    mind_dispatch_timeout_s: float = 3600.0
    # --- the soul in her private prompts (SPEC §22.4, §7.1) ---
    # Everything the mind sends a model used to be characterless: goal work, the
    # diary and the nightly stock-take got a bare instruction and a name token,
    # so two vaults with completely different cards thought in the same voice.
    # `full` gives those prompts the identity blocks a turn already carries;
    # `brief` drops the scenario and USER.md for a small utility model on a tight
    # window; `off` restores the old prompts exactly, which is what makes the
    # difference measurable rather than a matter of opinion.
    #
    # Default on, unlike every other knob that costs tokens. This is not a new
    # capability being offered cautiously — it is a defect, and a defect fix that
    # ships switched off ships the defect.
    mind_soul_in_prompts: str = "full"          # full | brief | off
    # Resend the whole step, including the configured card, on every round.
    # Opting into shorter follow-ups drops the card and situation (§22.4).
    mind_compact_followups: bool = False
    # How long a rendered preamble is reused. SoulLoader re-reads the whole soul
    # directory per call by design (§5) — right for a turn, wasteful for a night
    # of ten jobs. Invalidated by soul/ mtime regardless, so an approved
    # self-edit lands without waiting this out.
    mind_soul_cache_s: float = 300.0
    mind_daily_tokens: int = 300_000            # the budget governor's cap (§17.3)
    mind_count_local_tokens: bool = False       # …and whether gguf/, ollama/, lm_studio/ count
    # The house's background lane (SPEC §44): how many characters' own thinking
    # (goal steps, free time, reading, blocks, DREAM) may run at once on this
    # node. 0 = no limit, for a house whose models are all hosted.
    mind_background_slots: int = 1
    # Below this much free space on the data disk the lane starts nothing new
    # (0 = never hold). A step already running finishes.
    mind_background_min_free_gb: float = 2.0
    # The house ceiling on block runs per day, shared across every block (§41.2).
    # A block may also set its own lower `max_runs_per_day`.
    mind_block_runs_per_day: int = 8
    mind_dream_tick_tokens: int = 40000         # per-DREAM-tick consolidation budget (§21)
    # A research job's own budget lane (§21.2). Separate from the tick budget
    # above because a night of reading the web is an order of magnitude past a
    # diary entry: shared, either the reading never fits or it eats
    # consolidation on the night it does.
    mind_dream_research_tokens: int = 120_000
    # House ceilings on what one research job may do in a night. A job file may
    # ask for less and never for more (§26.1's two-switch rule, one layer down).
    #
    # The three have to be spendable together or the night never finishes on
    # purpose. At 10/10/12 they were not: twelve moves cannot cover ten searches
    # *and* ten pages, so both live nights ended on "out of rounds" mid-gather
    # rather than on her saying she had enough. Pages is what the corpus can
    # actually hold — `context_chars` over `step_chars` is six — searches is
    # what it takes to find six worth opening, and steps leaves room for both
    # plus the thinking in between.
    mind_dream_research_searches: int = 8
    mind_dream_research_pages: int = 6
    mind_dream_research_steps: int = 16
    mind_trace_max_bytes: int = 2_000_000       # ticks.jsonl rotates to .1 past this size
    # The rest of the observability sinks, all rotating the same way (to `.1`,
    # one generation, then gone). An always-on mind writes to these forever, so
    # a cap is not tidiness — it is the difference between a log and a leak.
    tool_log_max_bytes: int = 2_000_000         # tool-logs/calls.jsonl
    mind_signal_max_bytes: int = 2_000_000      # traces/signals.jsonl
    mind_activity_log_max_bytes: int = 512_000  # traces/activity.jsonl (tiny records)
    mind_prompt_log_max_bytes: int = 32_000_000  # traces/prompts.jsonl (whole prompts)
    mind_prompt_capture: bool = True            # off = no assembled prompts on disk
    mind_prompt_max_chars: int = 200_000        # per-message cap inside a prompt record

    # --- her hands (SPEC §26, as amended) — one rule for every call she makes ---
    # The house switch, ON by default. A hand is usable — in a reply, a greeting,
    # a reach-out, or her own goal and night work — when this is on, the
    # character's own `hands` switch is on (characters/models.py, LoopSwitches;
    # in series, so she can never talk her way past the house) and the
    # allowlist below admits it. Off means the hands are not described to her
    # at all — a capability she may not use is not advertised (the
    # SEARCH_BACKEND=off rule, generalised).
    mind_tools_enabled: bool = True
    # While she is mid-conversation, do her hands keep working? A local utility
    # model is the same machine her reply is using, and it cannot do both; a
    # hosted one can. `auto` (the default) stands down only when UTILITY_MODEL
    # is local (`ollama/`, `lm_studio/`, `gguf/`). `on` keeps working through a
    # conversation even on a local model. `off` is the old rule: always stand
    # down while she is talking. The expensive class still waits for an empty
    # room either way (SPEC §26.3). When the hands stand down, her own model
    # calls do too: your message cancels the one in flight, and her own
    # thinking waits until the conversation is over (§17.4).
    mind_tools_during_chat: str = "auto"
    # `*` (the default) is every hand this installation can offer; otherwise
    # explicit names, comma-separated. Empty means none — that is what
    # unticking every box in the settings panel saves.
    #   e.g. MIND_TOOL_ALLOWLIST=write_note,append_note,read_note,list_notes
    mind_tool_allowlist: str = "*"
    # A cap, not a governor. Unlike MIND_DAILY_TOKENS — which is a post-hoc
    # estimate and cannot stand between a call and the run it starts — this is
    # checked *before* dispatch and refuses. Rolls at local midnight, beside
    # MIND_MAX_INTERRUPTS_PER_DAY, which it is deliberately shaped like.
    mind_tool_calls_per_day: int = 64
    # Budget pressure above which the expensive class is simply unavailable.
    # Also a precondition rather than an estimate: for the mind and only the
    # mind, spending is checked before the money leaves.
    mind_tool_pressure_ceiling: float = 0.5
    # The fingerprint cooldown (world/tools/guard.py `_fingerprint`), by class.
    # `Guard.turn()` is one dedupe scope per *reply*; the mind has ticks, not
    # turns, so without a persistent ledger nothing stops it re-dispatching the
    # same call every tick forever. Going and reading the web about something is
    # days; desk work is an hour.
    #
    # An hour and not ten minutes, and the number is not free: it has to be at
    # least MIND_CONSIDER_COOLDOWN_S, which is how long a goal waits before it
    # is re-chewed. A cooldown shorter than that is not a cooldown — the goal
    # comes back round, the ledger has already forgotten, and she writes the
    # identical note every hour forever. Whichever of the two is larger wins
    # (see `Hands._cooldown_s`), so raising the consider cooldown cannot quietly
    # reopen the loop this closes.
    # Six hours, not the "minutes" a desk write first looked like it wanted:
    # with MIND_CONSIDER_COOLDOWN_S at an hour, anything under an hour is
    # inoperative and an hour exactly is one heartbeat of jitter away from being
    # inoperative. A note she wrote for a goal this morning does not want
    # rewriting this afternoon.
    mind_tool_cooldown_cheap_s: float = 21_600.0
    mind_tool_cooldown_expensive_s: float = 172_800.0   # two days
    # …and the per-tool override, when one wants its own: a `tool=seconds`
    # list, e.g. "web_search=3600,research=604800".
    mind_tool_cooldown_s: str = ""
    # The mind guard's own token buckets (§7.3). A SECOND Guard instance with
    # its own buckets, not a share of conversation's: a night of autonomous
    # work must not leave the morning's request denied, and the reverse must
    # hold too. Conservative on purpose — these are ticks, not a conversation.
    # Web matches the desk because a step chains (§26.2): at one a minute, a
    # step got one search and one page and the rest were refused. The desk is
    # conversation's 20, for the reason it is there: local files, no outside
    # party, and a step's own call cap already bounds a loop. At 4, a step
    # that read a fifth note inside a minute was refused it.
    tool_rate_mind_desk: int = 20               # calls/minute
    tool_rate_mind_web: int = 4
    tool_rate_mind_camera: int = 1
    tool_rate_mind_other: int = 1               # anything else on the allowlist

    # activity-state cadences + drift timeouts (§17.1)
    mind_engaged_cadence_s: float = 2.0
    mind_idle_cadence_s: float = 60.0
    mind_dormant_cadence_s: float = 900.0
    mind_dream_cadence_s: float = 5.0           # DREAM works in capped chunks, tick by tick
    mind_engaged_timeout_s: float = 180.0       # quiet this long → drop to IDLE
    mind_idle_timeout_s: float = 3600.0         # away this long → DORMANT
    mind_dream_start_hour: int = 2              # local window DORMANT may enter DREAM
    mind_dream_end_hour: int = 6

    # body reflexes + the murmur (§15.5 — the idle machine's windows, kept)
    idle_settle_s: float = 20.0                 # quiet after a turn before ambient life
    idle_act_min_s: float = 8.0                 # reflex window (gaze drift, pulse…)
    idle_act_max_s: float = 25.0
    idle_talk_min_s: float = 120.0              # the self-talk impulse window
    idle_talk_max_s: float = 300.0

    # --- channels: the mediums beyond this origin (SPEC §10.5) ---
    # A channel is on when its credentials are set; no separate enable flag.
    # The web page and the CLI need nothing here (they ride /api/events +
    # /api/chat on this origin); these knobs are for the outside mediums.
    telegram_bot_token: str = ""                # @BotFather token; empty = channel off
    telegram_chat_id: str = ""                  # the ONE private chat she talks in; unset =
                                                #   pairing mode (the bot tells you the id)
    # Telegram-originated turns always receive their reply there. This opt-in
    # controls whether replies from web/voice/CLI/API chats are copied there too.
    telegram_send_non_telegram: bool = False
    # Opt-in override allowing a group or channel chat id in TELEGRAM_CHAT_ID
    # (and pairing/messages from groups). Off by default so a stranger in a
    # shared room cannot reach her hands by accident (SPEC §10.5).
    telegram_allow_groups: bool = False
    # An outside account belongs to exactly one character, so with more than one
    # of them in the house each gets her own bot: TELEGRAM_BOT_TOKEN_<ID> and
    # TELEGRAM_CHAT_ID_<ID> are hers alone (host.telegram_for_character). The
    # unsuffixed pair above is the single-companion install's; this names who
    # keeps it once there are others. Unset, it is offered to every character
    # and the first runtime to start holds it (channels/manager.py).
    telegram_character: str = ""                # registry id, or "" = whoever starts first
    # Set by the host, not by you: which two variables this character's bot is
    # written in. Pairing mode names hers, and the settings panel edits hers.
    telegram_bot_token_env: str = "TELEGRAM_BOT_TOKEN"
    telegram_chat_id_env: str = "TELEGRAM_CHAT_ID"
    # The desktop notification channel (channels/notify.py) — the transport of
    # last resort for a reach-out. Unlike the others this one has no credentials
    # to be switched on by, so it needs a flag, and the flag is **on**: a
    # reach-out that reaches no screen is an interrupt she paid for and you
    # never got. It carries only `unheard` lines — what Gate 2 already decided
    # to say into an empty room — never greetings or replies, so the default
    # rings two or three times a day at most. Off here is the node-wide mute.
    notify_enabled: bool = True
    # auto = the desktop shell when one is attached, else notify-send, or
    # macOS's own notifications on a Mac.
    # shell | libnotify pin one renderer; off is the same as notify_enabled=False
    # and exists so a character can opt out without editing the house default.
    notify_backend: str = "auto"                # auto | shell | libnotify | off

    # Her tray icon (§18.4.7). ON by default: a tray icon
    # is a thing you can look at, not a thing that interrupts you, and it costs
    # nothing where there is no tray — no session bus, no watcher, or a headless
    # box and it quietly never appears. It reads the host in-process and posts
    # no presence, so it can sit there for a week without her reading it as
    # company (§18.4.5).
    tray_enabled: bool = True

    # --- the room (SPEC §6) ---
    rain_intensity: float = 0.0                 # 0..1, pushed to the scene at connect; 0 = off

    # --- the desktop window (SPEC §6.5–§6.6) ---
    # Which body `python -m yurios.world --window` floats: the VRM stage (/?desktop=1)
    # or the Build #2 Live2D client (/live2d/?desktop=1). The window
    # frame itself (WINDOW_* knobs) is inherited from the B2 config;
    # the Live2D rig inside it is the inherited AVATAR_MODEL knob.
    desktop_body: str = "vrm"                   # vrm | live2d

    # --- simulated 3D worlds (SPEC §40.4, §40.8, §40.10) ---
    # Bounds simultaneous headless Node + Rapier + city world processes.
    max_running_worlds: int = 2
    # Explicit Node >=22.18 binary path for non-interactive daemons where nvm is
    # not on PATH (recorded by install.sh, SPEC §40.13).
    yurios_node_bin: str = ""
    # Rate limit (calls/min) for embodied world tools (SPEC §40.8).
    tool_rate_world: int = 12
    # Set by CharacterHost, which runs worlds: her tool server registers the world
    # hands and her Guards hold their buckets whether or not she lives in a World
    # yet, so a residence given while she runs needs no restart (SPEC §40.8).
    world_hands: bool = False
    # Set by CharacterHost when this character has a `residence.world` binding.
    world_resident: bool = False
    # Live, flipped by the WorldBridge: her body is in a running World right now.
    # The one gate on whether her world hands are offered (SPEC §40.8).
    world_embodied: bool = False
    # P5 world authoring & asset generation (SPEC §40.10): primary ComfyUI
    # server + built-in YuriOS `forge/` fallback + local Microsoft TRELLIS (MIT).
    comfyui_url: str = ""
    comfyui_unet: str = "qwen-image-Q4_K_M.gguf"
    comfyui_lora: str = "Qwen-Image-Lightning-8steps-V1.0.safetensors"
    comfyui_clip: str = "qwen_2.5_vl_7b_fp8_scaled.safetensors"
    comfyui_vae: str = "qwen_image_vae.safetensors"
    comfyui_steps: int = 8
    world_image_fallback: str = "forge"         # forge | off
    trellis_python: str = ""
    trellis_setup: str = ""
    trellis_model: str = "microsoft/TRELLIS-image-large"
    trellis_faces: int = 16_000
    trellis_texture_size: int = 1024
    trellis_min_free_gb: float = 10.0
