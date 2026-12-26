# Security maintenance

Run advisory scans with the interpreter from the installation being checked:

```sh
.venv/bin/python scripts/security_audit.py --output /tmp/yurios-advisories
```

This network check audits every version in the cross-platform constraints,
including alternate Python-version pins, every installed Python distribution,
and the web, desktop-shell and engine npm lockfiles. It runs pip-audit through an isolated uv tool environment.
It returns nonzero for findings/errors and writes inventories, raw JSON reports
and exit statuses. Review skipped packages too: a private wheel or spaCy model
absent from PyPI cannot be assessed there. Scan separately installed optional
backends with their own interpreter. Native OS/driver/Qt/Cubism components also
need their vendor advisories; npm/PyPI results do not cover them comprehensively.
The offline `scripts/check.sh` gate deliberately does not depend on advisory servers.

## November 2026 remediation

The Python floors and regenerated constraints update certifi, Pillow, pypdf, MCP
(on its 1.x line), LiteLLM, aiohttp, PyJWT, filelock, multidict, urllib3, setuptools
and accelerate. Web tooling and Electron/undici are updated in their lockfiles.
Restart running clients after installation to replace cached TLS contexts.
The pin generator leaves CUDA runtime packages unpinned with the rest of the
machine's torch stack, so a dependency refresh preserves the chosen hardware build.

Night-job ZIP imports now enforce compressed, expanded, aggregate and file-count
limits before writes. Image and PDF parsers run in disposable processes with
resource budgets; format allowlists precede image decoding. This contains resource
exhaustion, and is not a native-code security sandbox. Parser limits were
verified on Linux, and on macOS in December 2026; Windows still needs validation.
macOS refuses the memory limit the parser sets on itself elsewhere, so there YuriOS
watches the parser's memory from outside and stops it past the same 1.5 GB. It looks
every 20 ms, so a fast spike can pass the limit briefly.
Electron grants only the selected origin's main-frame microphone, denying camera, display capture, popups
and foreign navigation. Linux tests cover permission decisions; an actual Windows
Electron capture/session smoke test remains necessary when packaging the shell.

Live2D runtime downloads have reviewed SHA-256 checks and browser SRI. If the
mutable Cubism URL changes, the download fails and preserves the previous file;
review the new upstream version before updating the digest and SRI together.
Bundled embedder and forge companion repositories use immutable revisions.
Custom models and checkpoints remain an explicit trust decision by the owner.
Main HTML pages send CSP, disallow framing and MIME sniffing; Live2D permits eval
for Pixi 6. Keep script policy changes covered by a real browser check.

## December 2026 hardening

Three passes on 2026-12-15 tightened the boundaries the November work left. What changes for you:

- **Signing in.** A failed owner-token attempt is rate-limited and the sign-in body is capped. A
  `next=` redirect after sign-in can only go to a page on this site. Behind a reverse proxy that
  sets a validated `X-Forwarded-Proto: https`, the session cookie is marked `Secure`. The pywebview
  window and the WSL browser fallback exchange the token for a single-use code, as the tray does.
- **Browsers.** A cross-site request cannot change anything: mutations under `/api/` need a JSON
  body (a `text/plain` form post is refused), a loopback `Origin` must match host *and* port
  exactly, and a cross-site `GET` cannot change state either. Every page is served with security
  headers, and anything a model or a file wrote is escaped before the page draws it.
- **Her hands.** Web pages and search results reach her model labelled as outside text, and so do
  the answers of an MCP server you mark `"trusted": false`. Documents you hand her and your other
  MCP servers are not labelled. Her unprompted lines are written with no tools offered, and her
  mind's own `read_page` opens only pages it was pointed at
  ([Tools](tools.md#what-she-reads-is-data-not-instructions)). A block she proposes that would put
  a line in every prompt, take hands, or write research, skills or goals waits for your yes
  ([Blocks](blocks.md)).
- **House settings.** Settings that choose a program to run (the MCP servers page, `YURIOS_NODE_BIN`,
  `TRELLIS_PYTHON`, `TRELLIS_SETUP`) change only from the machine YuriOS runs on, unless you turn on
  `REMOTE_HOST_COMMANDS` there. It is off by default, because on, a stolen token can run programs
  ([what that means](configuration.md#programs-that-run-on-this-computer)). The MCP page can be read
  from anywhere you are signed in, with secrets hidden, and both it and `SELFIE_TEMPLATES_EXTRA` must point inside the installation
  folder. `.env` writes refuse control characters and newlines in a value. Changing a connection
  profile's address clears a key saved for the old one, and a key variable can't be re-pointed at
  a different server.
- **Her Vault.** Her mind and her self-edits cannot write into `.git/`, into `soul/soul.yaml`, or
  into `soul/` outside the gated edit path, and her Vault's git runs with hooks disabled.
- **Files and models.** A local checkpoint must be `.safetensors` and is loaded only as such.
  Checkpoint downloads follow only HTTPS redirects and are size-capped; the Civitai key and the
  Hugging Face token go only to their own site, never on to where a download redirects, and a
  Hugging Face file must match its listed SHA-256. Uploaded Live2D rigs are
  checked against an extension allowlist and served sandboxed; Live2D sample downloads are pinned
  by digest. SVGs carrying scripts or handlers are refused by the world asset pipeline.
- **Worlds.** The Node process each World runs in answers only loopback callers carrying its own
  token, and world projects cannot read outside their own folders. The SearXNG container
  `install.sh --web-search` sets up listens on `127.0.0.1` only, with its image proxy off and its
  image pinned by digest.
- **The installer.** `yurios configure --api-key-stdin` reads a key without putting it in your
  shell history; installer downloads and Docker base images are pinned and verified.

## December 2026 dependency updates

pypdf moves to its 7.x line, with 7.2.0 as the floor, for a crafted PDF that could use
excessive memory ([GHSA-vxwm-8m4v-3m2w](https://github.com/advisories/GHSA-vxwm-8m4v-3m2w)).
Two development-only npm packages are updated in their lockfiles: parse5 8.1.1 under the web
tests ([GHSA-wp8c-jm64-5g84](https://github.com/advisories/GHSA-wp8c-jm64-5g84)) and semver
7.8.6 under the desktop shell's Electron downloader
([GHSA-rfgr-cjwv-66j6](https://github.com/advisories/GHSA-rfgr-cjwv-66j6)).

transformers moves to 5.27.1 for a model load anyone could trigger in its own server
([GHSA-p9cj-vqc4-6qf6](https://github.com/advisories/GHSA-p9cj-vqc4-6qf6)). YuriOS never runs that
server. The fixed releases need huggingface-hub 2.x, so that moves with it.

Pillow 13.0.0 has an open advisory with no fixed release
([GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)): a crash in `ImageMath`,
which YuriOS does not use.

## Unpatched optional dependency

`llama-cpp-python` still requires `diskcache`, currently pinned to `5.6.3`. Its pickle deserialization
[CVE-2025-69872 / GHSA-w8v5-vhqr-4h9v](https://github.com/advisories/GHSA-w8v5-vhqr-4h9v)
has no fixed upstream release at this writing. YuriOS explicitly disables the
optional completion cache at model load. GGUF model state stays in the native
in-memory context. The package is installed transitively by the optional `llm`
extra. LiteLLM's updated base dependency graph no longer requires it. Do not share
writable cache directories with untrusted users, and do not enable a pickle-backed
cache through extensions. This finding remains visible in advisory scans rather
than being suppressed. Remove the `llm` extra from deployments that do not need
direct GGUF inference, or wait for a patched upstream dependency before claiming a
clean Python advisory report.

## Local access

A fresh installation generates an owner token when it creates `.env`. The tray opens the dashboard
with a one-use code. In a private terminal you can run `yurios pair --url http://localhost:8768`
and open the link yourself. Links and QR codes carry a code that works once, for ten minutes, never
the token, so an old one in a phone's history opens nothing. The command and the pairing panel also
show the token itself, to type where there is no camera. Keep that out of screenshots and shared
logs. A token supplied through the environment must remain available each
time you start YuriOS.

On a shared computer, give each user a separate installation under a private home directory.
Other accounts on the same machine can connect to a loopback port. Upgrading preserves existing
settings, including a blank token. Run the pairing command above to protect a tokenless installation.
If someone else could read old credentials, restrict access first, then rotate them.

The installer and runtime use a private creation mask. On startup YuriOS restricts its own state
directories to the owner and removes group and other permissions from known credentials, logs and
conversation files. It leaves custom storage, shared code and unrelated files alone. Run
`yurios doctor` to check whether the filesystem honors private permissions and see warnings about
writable application directories, links or custom storage. These warnings are advisory. On a
dual-boot drive that ignores Unix permissions, protect access in both operating systems or move
the installation to private storage before sharing the computer.

## Remote access

Keep loopback binding for local-only use. For LAN or Internet access, put YuriOS
behind an authenticated HTTPS reverse proxy, set `OWNER_TOKEN` even on a loopback
bind, replace incoming forwarding headers at the proxy, forward WebSocket/SSE
connections, and restrict direct access to the backend port. Pair/login over the
HTTPS URL so tokens and cookies are not sent over cleartext HTTP. The local daemon
does not provision certificates or change the host's proxy/firewall configuration.

With a token set, the house's own links on this machine still sign in without you
typing it. A desktop window gets the token from the `.env` it reads. The Windows
desktop shell gets it in its environment, never on its command line or in the log.
The tray's menu opens pages with a code that works once, for a minute, so the token
never lands in your browser's history. A request that came through a proxy is never
treated as this machine's own, even when it arrives from 127.0.0.1. That means it
cannot open a desktop window on the host's screen.

## Uploaded character backups

File uploads restore the character's Vault files into a fresh Git repository. Local
snapshots retain their Git history. Backups restored by older builds may still carry
repository configuration from their source. For a character restored from an untrusted
file on an older build, restore again from the original backup using the updated build
before opening or editing that Vault.

## Verified results — 2026-12-24

`./scripts/check.sh --release` and the advisory scan at the top of this page, on macOS
(Apple M4, Python 3.12), after the December hardening above.

| Check | Result |
|---|---|
| Lint and typecheck | clean, 315 source files |
| Python tests | 4,387 passed, 6 skipped |
| Web tests | 567 passed |
| Desktop-shell permission tests | 10 passed |
| Engine tests | 606 passed |
| Wheel, install and dependency resolve on Python 3.11 | passed |
| Embedder, cached and cold download | passed |
| Web production build | passed |
| `uv pip check` on the installed packages | no conflicts |
| Advisories: Python constraints (165 + 4 versions) and installed (186 distributions) | `diskcache` and Pillow, both explained above; the feed lists the `diskcache` one twice |
| Advisories: web, desktop-shell and engine npm lockfiles | none |

No package was skipped by the scan. Not repeated in this run: the real-browser check of text,
Live2D, 3D and settings under CSP, and the isolated ZIP reproduction, which went from HTTP 200
with an 8 MiB write to HTTP 413 with nothing written. The last recorded results for both are from 2026-11-10.
