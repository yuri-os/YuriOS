"""Typed configuration (SPEC §11).

Read once at boot from the environment / `.env` into a pydantic-settings
object. No secrets in code; every knob the spec names is here, defaulted
to the spec's defaults.
"""
from __future__ import annotations

import logging
from pathlib import Path

from pydantic import PrivateAttr, field_validator
from yurios.activity import Binding
from pydantic_settings import BaseSettings, SettingsConfigDict

#: The reply-length ladder, shortest first (SPEC §38). The order is the room's:
#: "shorter" steps left, "longer" steps right. `natural` is the default.
REPLY_LENGTHS: tuple[str, ...] = ("terse", "brief", "natural", "full", "expansive")


class Config(BaseSettings):
    _explicit_transfer: bool = PrivateAttr(default=False)
    _activity: Binding | None = PrivateAttr(default=None)
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # model access (via LiteLLM — the router seam, §3.1). The model id's PREFIX
    # picks the route (openrouter/… hosted; ollama/…, lm_studio/…, or gguf/… local;
    # openai_compatible/… any other OpenAI-compatible server);
    # a bare id is assumed OpenRouter. The openrouter/ prefix is added in the provider.
    openrouter_api_key: str = ""
    # Runtime-only credential selected together with a host-owned connection
    # profile endpoint. Provider construction never falls back to the OpenRouter
    # key for a request carrying a local/custom api_base.
    connection_api_key: str = ""
    chat_model: str = "NONE"
    utility_model: str = "NONE"
    # Base url for a local LM Studio server (used only for lm_studio/… model ids;
    # OpenAI-compatible, so this is its /v1 endpoint).
    lmstudio_base_url: str = "http://localhost:1234/v1"
    # The key LM Studio asks for when its server has "Require API key" on, sent as
    # a bearer token on every call to *that* url — chat, the model list, the
    # context probe, loads and unloads, embeddings (SPEC §2.4). It pairs with
    # LMSTUDIO_BASE_URL and nothing else: a connection profile that re-points her
    # LM Studio somewhere else brings that server's key or none (§31.2).
    lmstudio_api_key: str = ""
    # Any other server that speaks OpenAI's /v1/chat/completions — a hosted
    # gateway (Venice, Orca, …), vLLM, a proxy — for openai_compatible/… ids.
    # Plain OpenAI and nothing else: none of the LM Studio behaviour above (no
    # preload, no GGUF fallback, no context probe) applies to it. The key pairs
    # with OPENAI_COMPATIBLE_BASE_URL and nothing else, as LM Studio's does (§31.2).
    openai_compatible_base_url: str = ""
    openai_compatible_api_key: str = ""
    # Load the lm_studio/… chat model and embedder at boot and pin them there, so
    # LM Studio's JIT loader stops evicting one to serve the other every turn
    # (providers/lmstudio.ensure_resident). Off = the old behaviour, one reload per
    # turn. The timeout only has to cover a cold load off disk.
    lmstudio_preload: bool = True
    lmstudio_load_timeout_s: float = 600.0
    # Start her model server when it is on this machine and not running (SPEC
    # §31.5): LM Studio through its `lms` CLI, Ollama through `ollama serve`.
    # Asked at boot, before her providers are built, and from the room's banner
    # whenever it says the server is down. Off = only ever report it.
    model_server_autostart: bool = True
    # When an lm_studio/ route cannot reach LM Studio, run its matching GGUF
    # directly through llama.cpp instead. The configured model id after
    # `lm_studio/` is its Hugging Face repo unless gguf_repo overrides it.
    # The matching Q4_K_M file is downloaded into Hugging Face's normal cache on
    # first fallback use, so an ordinary install needs no LM Studio application.
    gguf_fallback: bool = True
    gguf_repo: str = ""
    gguf_quant: str = "Q4_K_M"
    gguf_cache_dir: str = "./models"
    gguf_context_length: int = 0
    # How many layers go on the GPU: `auto` (the default) sizes it at load time
    # from the file's header and the card's free memory (providers/gguf_fit.py),
    # `-1` is all of them, `0` is CPU only, any other number is that many.
    gguf_n_gpu_layers: int | str = "auto"
    gguf_n_threads: int = 0
    # Gemma 4's mixed V-cache dimensions are impractical at a long context
    # without Flash Attention, especially when the model is fully offloaded.
    gguf_flash_attn: bool = True
    # Memory for her model's kept prompt states (SPEC §2.4): the part of her
    # prompt that comes back turn after turn is restored, not read again. A
    # state of YuriCore at 5,000 tokens is about 200 MB. 0 = keep none.
    gguf_prompt_snapshot_mb: int = 1024
    # Read her next prompt into those states while the model is idle — at
    # start, when a room opens, after her notes change — so the first turn
    # does not wait for it. Off saves the GPU time and costs that wait.
    gguf_read_ahead: bool = True
    # The context window to run her in, in tokens. 0 = don't ask for one: the
    # provider serves whatever it defaults to (for LM Studio, the per-model
    # config its own UI would load with — often far smaller than the model can
    # do, which is how a long conversation ends in "Context size has been
    # exceeded"). Set it and the number becomes real in two places: it is sent
    # as `context_length` when the model is pinned at boot (lmstudio.py), and it
    # is the ceiling the UI's context readout measures against. Bigger windows
    # cost RAM/VRAM for the KV cache, so this is your dial, not a default.
    context_length: int = 0
    # Base url for a local Ollama server. Chat routing (ollama/… ids) uses LiteLLM's
    # own default; this knob is what the settings panel queries to list the models
    # you actually have pulled (GET {base}/api/tags).
    ollama_base_url: str = "http://localhost:11434"
    # The utility model does fact-extraction + summarisation (§2.1, §2.4). When it
    # is a *reasoning* model (qwen3, r1, gemma-…-qat, …) its <think> block needs room
    # before the JSON answer — too small a budget truncates it to nothing. Reasoning
    # is ON by default and is a knob, not a hardcode: set utility_thinking=false to
    # trade some extraction quality for speed on a reasoning model.
    utility_thinking: bool = True
    utility_max_tokens: int = 2048
    # The reply voice's reasoning pass. ON by default (a reasoning chat model thinks
    # before it speaks); set chat_thinking=false to disable it for speed. A reply
    # that will be heard skips it whatever this says (SPEC §2.4, Origin.spoken).
    chat_thinking: bool = True
    save_chat_reasoning: bool = True
    # Optional provider effort while reply reasoning is on. Empty leaves the
    # provider's own default intact; common hosted values are low/medium/high.
    chat_reasoning_effort: str = ""
    # Reply/greeting token ceiling. Big enough that a *reasoning* chat model has room
    # for its <think> pass AND the reply — too small and the think block eats it all
    # and the reply comes back empty. That happened at 3200 with a hosted model on
    # medium effort, on a message that gave it something to deliberate over, so
    # the default is generous: a ceiling costs nothing until it is used, a no-think
    # model never nears it, and llama.cpp trims it to whatever the window has left.
    max_reply_tokens: int = 8192
    # How long her replies run (SPEC §38) — one of REPLY_LENGTHS, fused after the
    # history as a last-read note. A ceiling above cuts her off mid-sentence; this
    # is the knob that asks for less. Per character in `models.options`, and the
    # room's shorter/longer buttons move it live.
    reply_length: str = "natural"

    @field_validator("reply_length", mode="before")
    @classmethod
    def _known_reply_length(cls, value: object) -> str:
        # A typo in `.env` must not take her down at boot (§31.2's rule for a
        # bad override): it is the default, with a warning. The API refuses one
        # outright (world/rewire.coerce), so only a hand-edit reaches here.
        text = str(value or "").strip().lower()
        if text in REPLY_LENGTHS:
            return text
        logging.getLogger("app.config").warning(
            "REPLY_LENGTH=%r is not one of %s — using natural",
            value, ", ".join(REPLY_LENGTHS))
        return "natural"

    # embeddings — local, always (§3: the mind stays ownable). lm_studio reuses the
    # same local server as an lm_studio/ chat model (LMSTUDIO_BASE_URL), so one
    # process can back both the mind and its memory (set EMBED_MODEL + EMBED_DIM to
    # the loaded embedding model, e.g. text-embedding-nomic-embed-text-v1.5 @ 768).
    embed_backend: str = "sentence_tf"  # sentence_tf | ollama | lm_studio
    embed_model: str = "BAAI/bge-small-en-v1.5"
    embed_dim: int = 384  # MUST equal the index vector width (§3.1 Embedder.dim)

    # where to serve (used by `python -m app`; uvicorn CLI flags still override).
    # 8765 deliberately dodges the local-AI stack's defaults — SillyTavern (8000),
    # Gradio/A1111/ooba (7860), Kobold (5001), ComfyUI (8188), LM Studio (1234).
    host: str = "127.0.0.1"
    port: int = 8765
    # Required for any non-loopback bind. Remote browsers exchange it once for
    # an HttpOnly session cookie; API clients may send it as a Bearer token.
    owner_token: str = ""

    # the mind (§4)
    vault_dir: Path = Path("./vault")
    soul_src: Path = Path("../yuri-soul")
    user_name: str = "you"  # {{user}} substitution (§5.3)

    # prompt & memory knobs (§6.4, §7)
    raw_window_turns: int = 6        # raw messages kept in-prompt (3 exchanges)
    retrieval_k: int = 6             # recalled memories injected
    retrieval_min_sim: float = 0.25  # drop below this cosine similarity
    half_life_days: float = 30       # recency-decay half-life
    summary_every_n: int = 8         # summarise cadence (turns)
    summary_budget_tokens: int = 300
    lorebook_budget_tokens: int = 400
    # the §20.2 knowledge slot: the shelf, searched per turn and cited in-prompt.
    # k is small and the budget tight because a chunk is a paragraph, not a line —
    # three of them already outweigh every recalled memory put together.
    knowledge_k: int = 3             # shelf chunks injected (0 = slot off)
    knowledge_min_score: float = 0.05  # hybrid score floor, below which it's noise
    knowledge_budget_tokens: int = 900
    # her own standing list, in the conversational prompt (§22). Newest N, not
    # all of them: a goal list is a checklist that only grows, and the twelve
    # most recent open ones are what she could plausibly be about to re-promise.
    goals_in_prompt: int = 12        # 0 = the block is off
    system_budget_tokens: int = 8000  # §7.2 overflow ceiling for the system block
    temperature: float = 0.9

    # the corpus (§8) — outside the Vault, append-only, gitignored
    corpus_dir: Path = Path("./corpus")

    # Host-managed character registry.  The legacy roots above remain valid
    # inputs to the 0.1 -> 0.2 migration.
    data_dir: Path = Path("./data")
    utility_enabled: bool = True
    dream_enabled: bool = True

    # her desk and her skills (§34). Both blocks are indexes, not contents, so
    # the cost is a line per entry — but a desk that has grown to two hundred
    # notes should not quietly become the largest thing in the system block.
    workspace_enabled: bool = True   # off = no desk tools, no desk block
    workspace_digest_files: int = 20  # newest N desk files named in the prompt
    skills_enabled: bool = True      # off = no skill tools, no catalog block

    # blocks (§41): standing evaluations whose state can select overlays over
    # her persona and add a short block to every prompt. Off = no overlays, no
    # injected block, no runs — she reads as the base files say.
    blocks_enabled: bool = True
    # What all blocks together may add to a prompt (block 5a), in characters.
    # Inside the cap it is never dropped on overflow, like USER.md.
    blocks_inject_chars: int = 600
