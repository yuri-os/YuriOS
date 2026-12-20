"""The house's own help pages: `docs/`, rendered, at `/help/` (SPEC §45.7).

The tray's Help row and the switchboard's Help link open these. They are the
docs that shipped with *this* program — the same version she runs, readable with
no network — so a packaged install, which has no checkout to open a Markdown
file in, can still read how its own commands work.

The pages are rendered here rather than in the browser: Markdown to HTML with
markdown-it, raw HTML in the source escaped rather than passed through, and the
response carries a policy that runs no script at all. A link between two docs
pages becomes a link between two help pages; a link that leaves `docs/` (to the
spec, to the installer) names something a packaged program doesn't carry, so it
stays as text.
"""
from __future__ import annotations

import asyncio
import html
import re
import unicodedata
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response

from yurios import paths

from .hosting import CharacterHost

#: The pages, as shipped beside the package (SPEC §45.1: found from the
#: package's own location, never the working directory).
DOCS_DIR = paths.PROGRAM_DIR / "docs"
#: Pages about the program itself, kept beside it rather than in docs/ (SPEC
#: §45.7): the changelog, and the license list a packaged build carries, which a
#: checkout doesn't have, so there the hand-kept notices stand in for it.
PROGRAM_PAGES: dict[str, tuple[str, ...]] = {
    "changelog": ("CHANGELOG.md",),
    "licenses": ("THIRD_PARTY_LICENSES.md", "THIRD_PARTY_NOTICES.md", "LICENSE"),
}
#: What `/help/<name>` may name: one page or one picture, never a path out.
_PAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
_IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
           ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml"}
#: No script, no frame, no form: a page of text and its pictures.
POLICY = ("default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
          "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def slug(text: str) -> str:
    """A heading's anchor, as GitHub writes it: lower case, punctuation gone,
    spaces to hyphens — so a `page.md#some-heading` link in the docs lands."""
    text = unicodedata.normalize("NFKC", text).strip().lower()
    kept = "".join(ch for ch in text
                   if ch.isalnum() or ch in " -_" or unicodedata.category(ch) == "Mn")
    return kept.replace(" ", "-")


def _href(target: str, docs: Path) -> str | None:
    """Where a link in a docs page should go on the help site, or None when it
    leaves `docs/` (and so names something the help can't show)."""
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or target.startswith(("#", "/")):
        return target
    if not parts.path:
        return target
    fragment = f"#{parts.fragment}" if parts.fragment else ""
    resolved = (docs / unquote(parts.path)).resolve()
    for name, files in PROGRAM_PAGES.items():
        if resolved in {(docs.resolve().parent / file) for file in files}:
            return f"/help/{name}{fragment}"
    if not paths.is_relative_to(resolved, docs.resolve()):
        return None
    relative = PurePosixPath(resolved.relative_to(docs.resolve()).as_posix())
    if relative.suffix.lower() == ".md":
        stem = relative.with_suffix("").as_posix()
        return ("/help/" if stem == "README" else f"/help/{stem}") + fragment
    return f"/help/{relative.as_posix()}{fragment}"


def render(markdown: str, docs: Path = DOCS_DIR) -> tuple[str, str]:
    """One docs page as (title, body HTML)."""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    tokens = md.parse(markdown)
    title = ""
    seen: dict[str, int] = {}
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            inline = tokens[index + 1] if index + 1 < len(tokens) else None
            # The words as they read, not as they're written: "`yurios` stop"
            # anchors as "yurios-stop", the way GitHub has always linked it.
            text = "".join(child.content for child in (inline.children or [])
                           if child.type in ("text", "code_inline")) if inline else ""
            if token.tag == "h1" and not title:
                title = text
            anchor = slug(text)
            if anchor:
                count = seen.get(anchor, 0)
                seen[anchor] = count + 1
                token.attrSet("id", anchor if count == 0 else f"{anchor}-{count}")
        for child in token.children or []:
            if child.type == "link_open":
                href = _href(str(child.attrGet("href") or ""), docs)
                if href is None:
                    del child.attrs["href"]
                    child.attrSet("title", "not part of the built-in help")
                else:
                    child.attrSet("href", href)
            elif child.type == "image":
                src = _href(str(child.attrGet("src") or ""), docs)
                child.attrSet("src", src or "")
    return title, md.renderer.render(tokens, md.options, {})


def page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title or "Help")} · YuriOS Help</title>
<style>
  :root {{ color-scheme: dark; --ink: #e8ece9; --dim: #9aa69f; --line: #2a302d;
          --panel: #151917; --accent: #76e8bd; }}
  body {{ margin: 0; background: #0e1110; color: var(--ink);
          font: 16px/1.6 system-ui, -apple-system, "Segoe UI", sans-serif; }}
  header {{ position: sticky; top: 0; display: flex; gap: 1.25rem; align-items: center;
            padding: .75rem 1.5rem; background: rgba(14,17,16,.92);
            border-bottom: 1px solid var(--line); backdrop-filter: blur(6px); }}
  header b {{ margin-right: auto; letter-spacing: .02em; }}
  header a {{ color: var(--dim); text-decoration: none; }}
  header a:hover {{ color: var(--accent); }}
  main {{ max-width: 52rem; margin: 0 auto; padding: 1.5rem 1.5rem 4rem; }}
  h1, h2, h3, h4 {{ line-height: 1.25; margin: 2rem 0 .75rem; }}
  h1 {{ font-size: 2rem; margin-top: .5rem; }}
  h2 {{ padding-bottom: .3rem; border-bottom: 1px solid var(--line); }}
  a {{ color: var(--accent); }}
  a:not([href]) {{ color: inherit; text-decoration: underline dotted var(--dim); }}
  code {{ font: .9em/1.4 ui-monospace, "SFMono-Regular", Menlo, monospace;
          background: var(--panel); padding: .1em .35em; border-radius: 4px; }}
  pre {{ background: var(--panel); border: 1px solid var(--line); border-radius: 8px;
         padding: .9rem 1rem; overflow-x: auto; }}
  pre code {{ background: none; padding: 0; }}
  table {{ border-collapse: collapse; display: block; overflow-x: auto; margin: 1rem 0; }}
  th, td {{ border: 1px solid var(--line); padding: .4rem .65rem; text-align: left;
            vertical-align: top; }}
  th {{ background: var(--panel); }}
  blockquote {{ margin: 1rem 0; padding: .25rem 1rem; color: var(--dim);
                border-left: 3px solid var(--line); }}
  img {{ max-width: 100%; border-radius: 8px; }}
  hr {{ border: 0; border-top: 1px solid var(--line); }}
</style>
</head>
<body>
<header><b>YuriOS Help</b><a href="/help/">Contents</a><a href="/dashboard/">Switchboard</a></header>
<main>
{body}
</main>
</body>
</html>
"""


def _missing() -> str:
    return page("Help", "<h1>Help</h1><p>The help pages are not part of this "
                        "installation. They live in the <code>docs/</code> folder of "
                        "YuriOS's source.</p>")


def register(app: FastAPI, host: CharacterHost, require) -> None:  # noqa: ARG001
    headers = {"Content-Security-Policy": POLICY, "Cache-Control": "no-cache",
               "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}

    def html_response(text: str, status: int = 200) -> Response:
        return Response(text, status_code=status, media_type="text/html", headers=headers)

    def program_page(name: str) -> Response:
        for file in PROGRAM_PAGES[name]:
            source = paths.PROGRAM_DIR / file
            if source.is_file():
                text = source.read_text(encoding="utf-8", errors="replace")
                if source.suffix != ".md":          # a plain license text
                    text = f"# {file}\n\n```text\n{text}\n```\n"
                title, body = render(text)
                return html_response(page(title, body))
        return html_response(_missing(), 404)

    def show(name: str) -> Response:
        if name in PROGRAM_PAGES:
            return program_page(name)
        source = (DOCS_DIR / f"{name}.md").resolve()
        if not DOCS_DIR.is_dir():
            return html_response(_missing(), 404)
        # Resolved and held inside docs/, like a picture: a link in there to a
        # file elsewhere is not a page of the help.
        if not (paths.is_relative_to(source, DOCS_DIR.resolve()) and source.is_file()):
            return html_response(page("Not found", (
                f"<h1>Not found</h1><p>There is no help page called "
                f"<code>{html.escape(name)}</code>. See the "
                f'<a href="/help/">contents</a>.</p>')), 404)
        title, body = render(source.read_text(encoding="utf-8"))
        return html_response(page(title, body))

    @app.get("/help", include_in_schema=False)
    async def help_root():
        return RedirectResponse("/help/", status_code=307)

    # Rendered on a worker thread: the license list runs to a megabyte, and a
    # host's event loop carries every character's rooms.
    @app.get("/help/")
    async def help_index():
        return await asyncio.to_thread(show, "README")

    @app.get("/help/{name:path}")
    async def help_page(name: str):
        parts = name.split("/")
        if not all(_PAGE.fullmatch(part) for part in parts) or len(parts) > 2:
            raise HTTPException(404, "no such help page")
        suffix = Path(name).suffix.lower()
        if suffix in _IMAGES:
            path = (DOCS_DIR / name).resolve()
            if not (paths.is_relative_to(path, DOCS_DIR.resolve()) and path.is_file()):
                raise HTTPException(404, "no such picture")
            return FileResponse(path, media_type=_IMAGES[suffix], headers=headers)
        if len(parts) != 1:
            raise HTTPException(404, "no such help page")
        return await asyncio.to_thread(show, name[:-3] if name.endswith(".md") else name)
