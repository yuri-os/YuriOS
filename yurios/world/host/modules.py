"""The files a character carries that travel as modules (SPEC §11.4).

Some of her behaviours are files rather than settings:

- **Night jobs** — `vault/dreams/<name>.md`, YAML frontmatter over the prompt
  she is given at night (§21.2). The runtime's own routes (`/api/mind/dream/
  jobs`, world/routes/mind.py) edit them only while she is running; these work
  on the file either way, so a parked character's night can be prepared before
  she is approved, and a job can be exported from one character and imported
  into another — singly as its `.md`, or as a zip of all of them.
- **Selfie scene libraries** — her `selfie.yaml` (§7.6). The studio edits the
  rows; this adds the file as a unit: export it, and parse a YAML file someone
  handed you into rows the studio's PUT accepts, to replace hers or merge in.
- **Skills** — `vault/skills/<name>/SKILL.md` (§34.3). The same store her
  catalog and tools read, editable with or without a running character.

Validation is the runner's (`validate_job_file`) and the library's
(`selfiebook.parse_text`), never a second opinion: a file this accepts is one
the night and the camera will load.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import zipfile
from collections.abc import Mapping
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
# the form parser's class: FastAPI's UploadFile is a subclass it never builds
from starlette.datastructures import UploadFile

from yurios.characters import CharacterRecord, selfiebook
from yurios.mind.dreamjobs import (BUILTIN_NAMES, JOB_KINDS, JOB_NAME_RE,
                                   DreamRunner, load_job_files,
                                   validate_job_file)
from yurios.mind.workspace import DeskFull, OutsideTheDesk, SKILL_NAME_RE, SkillStore
from yurios.security import json_object

from .hosting import CharacterHost

log = logging.getLogger("world.host")

#: One upload — a zip of job files is a few kilobytes; anything near this is
#: not a set of prompts.
MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_IMPORT_TOTAL_BYTES = 8 * 1024 * 1024
MAX_IMPORT_FILES = 64
MAX_ARCHIVE_MEMBERS = 128
# `[ \t]*`, not `\s*`: a `\s` after the closing fence would swallow the blank
# line between the frontmatter and the prompt, and a rename would rewrite more
# of the file than its one `name:` line.
_FRONT = re.compile(r"\A---[ \t]*\n(?P<front>.*?)\n---[ \t]*\n", re.S)
_NAME_LINE = re.compile(r"^name:.*$", re.M)


def with_name(text: str, name: str) -> str:
    """The same job file, its frontmatter `name:` set to `name`.

    A job is filed under the name its frontmatter declares and the runner
    refuses a file whose two names disagree — so importing `diary.md` as
    `night-diary` rewrites that one line and nothing else in the file."""
    match = _FRONT.match(text)
    if not match:
        return text
    front = match.group("front")
    front = (_NAME_LINE.sub(f"name: {name}", front, count=1) if _NAME_LINE.search(front)
             else f"name: {name}\n{front}")
    return f"---\n{front}\n---\n" + text[match.end():]


def is_job_file(filename: str) -> bool:
    """The loader's own rule (`load_job_files`): a folder's README is its
    documentation, and a dotfile is nobody's — neither is a job, so neither is
    exported, and an import of a zip that carries one passes over it quietly."""
    name = Path(filename).name
    return (name.lower().endswith(".md") and not name.startswith(".")
            and Path(name).stem.lower() != "readme")


def first_line(reason: str) -> str:
    """The sentence of a refusal, without the worked example the runner appends
    for its own editor — one line per refused file is what a status line holds."""
    return reason.split("\n", 1)[0].rstrip(": ")


def declared_name(text: str, fallback: str) -> str:
    match = _FRONT.match(text)
    found = _NAME_LINE.search(match.group("front")) if match else None
    name = found.group(0).split(":", 1)[1].strip().strip("'\"") if found else ""
    return name or fallback


def _read_job_upload(data: bytes, filename: str, *, remaining_bytes: int,
                     remaining_files: int) -> list[tuple[str, str]]:
    """Bound expanded content as it is read, on a worker thread (SPEC §11.4)."""
    if not filename.lower().endswith(".zip"):
        if not is_job_file(filename):
            return []
        if len(data) > min(MAX_IMPORT_BYTES, remaining_bytes) or remaining_files < 1:
            raise HTTPException(413, "night-job import exceeds the total size or file limit")
        text = data.decode("utf-8", "replace")
        if len(text.encode("utf-8")) > min(MAX_IMPORT_BYTES, remaining_bytes):
            raise HTTPException(413, "night-job text exceeds the size limit")
        return [(Path(filename).name, text)]
    files: list[tuple[str, str]] = []
    total = 0
    names: set[str] = set()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise HTTPException(413, "too many members in the night-job archive")
            for info in members:
                if info.is_dir() or not is_job_file(info.filename):
                    continue
                name = Path(info.filename).name
                if name.casefold() in names:
                    raise HTTPException(422, "duplicate job filename in archive")
                names.add(name.casefold())
                if len(files) >= remaining_files:
                    raise HTTPException(413, "too many night-job files in this import")
                limit = min(MAX_IMPORT_BYTES, remaining_bytes - total)
                if info.file_size > limit or limit < 0:
                    raise HTTPException(413, "expanded night-job archive exceeds the size limit")
                if info.flag_bits & 1:
                    raise HTTPException(422, "encrypted night-job archives are not supported")
                content = bytearray()
                with archive.open(info) as stream:
                    while chunk := stream.read(min(65536, limit - len(content) + 1)):
                        content.extend(chunk)
                        if len(content) > limit:
                            raise HTTPException(413, "expanded night-job archive exceeds the size limit")
                text = content.decode("utf-8", "replace")
                retained = len(text.encode("utf-8"))
                if retained > limit:
                    raise HTTPException(413, "expanded night-job text exceeds the size limit")
                total += retained
                files.append((name, text))
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise HTTPException(422, "that night-job archive cannot be read") from exc
    return files


def _skill_store(record: CharacterRecord) -> SkillStore:
    root = Path(record.paths.vault) / "skills"
    if root.is_symlink():
        raise HTTPException(400, "The skills directory must be inside this character's Vault")
    return SkillStore(root)


def _skill_path(store: SkillStore, name: str) -> Path:
    # Existing folders can predate the slug rule, but a route always addresses
    # one actual folder, including when a local symlink points at another skill.
    if not name.isprintable() or name != name.strip() or name != Path(name).name or "\\" in name:
        raise HTTPException(400, "Invalid skill folder name")
    path = store.root / name / "SKILL.md"
    if path.parent.is_symlink() or path.is_symlink():
        raise HTTPException(400, "A skill folder and its SKILL.md must be regular Vault entries")
    try:
        return store.resolve(f"{name}/SKILL.md")
    except OutsideTheDesk as exc:
        raise HTTPException(400, str(exc)) from exc


def _list_skills(record: CharacterRecord) -> list[dict]:
    store = _skill_store(record)
    rows = []
    for folder in store.names():
        try:
            _skill_path(store, folder)
        except HTTPException:
            continue
        skill = store.get(folder)
        if skill is not None:
            rows.append({"folder": folder, **skill.as_dict()})
    return rows


def _read_skill(record: CharacterRecord, name: str) -> str:
    store = _skill_store(record)
    _skill_path(store, name)
    try:
        return store.read(f"{name}/SKILL.md")
    except FileNotFoundError as exc:
        raise HTTPException(404, f"No skill called {name}") from exc


def _write_skill(record: CharacterRecord, name: str, text: str, *, create: bool) -> None:
    if create and not SKILL_NAME_RE.fullmatch(name):
        raise HTTPException(422, "Use 1–49 lowercase letters, digits and hyphens, starting with a letter or digit")
    store = _skill_store(record)
    path = _skill_path(store, name)
    if create and path.exists():
        raise HTTPException(409, f"A skill called {name} already exists")
    if not create and not path.is_file():
        raise HTTPException(404, f"No skill called {name}")
    try:
        store.write_file(name, text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except DeskFull as exc:
        raise HTTPException(413, str(exc)) from exc


def _remove_skill(record: CharacterRecord, name: str) -> None:
    store = _skill_store(record)
    if not _skill_path(store, name).is_file() or not store.remove(name):
        raise HTTPException(404, f"No skill called {name}")


def register(app: FastAPI, host: CharacterHost, require) -> None:
    skill_changes = asyncio.Lock()

    def jobs_dir(record: CharacterRecord) -> Path:
        root = Path(record.paths.vault) / DreamRunner.JOBS_DIR
        root.mkdir(parents=True, exist_ok=True)
        return root

    def job_path(record: CharacterRecord, name: str) -> Path:
        # the only place a name becomes a path, and it is built, never taken
        if not JOB_NAME_RE.match(name or ""):
            raise HTTPException(400, "a job name is lowercase letters, digits, - and _ "
                                     "(it becomes vault/dreams/<name>.md)")
        return jobs_dir(record) / f"{name}.md"

    def her_mind(record: CharacterRecord):
        rt = host.runtime(record.id)
        return getattr(rt, "mind", None) if rt is not None else None

    async def commit(record: CharacterRecord, message: str) -> None:
        """A person did this, so it is filed now (AGENTS: the line is what the
        message names) — through her running vault when she has one."""
        mind = her_mind(record)
        try:
            if mind is not None:
                mind.vault.mark_dirty()
                await asyncio.to_thread(mind.vault.commit_if_dirty, message, now=True)
            else:
                from yurios.app import vaultgit
                await asyncio.to_thread(vaultgit.commit, Path(record.paths.vault),
                                        message, now=True)
        except Exception:                       # noqa: BLE001 - the write already landed
            log.exception("could not commit %s for %s", message, record.id)

    def reload(record: CharacterRecord) -> None:
        mind = her_mind(record)
        if mind is not None and getattr(mind, "dreams", None) is not None:
            mind.dreams.reload()

    async def write_job(record: CharacterRecord, name: str, text: str) -> None:
        problem = validate_job_file(name, text)
        if problem:
            raise HTTPException(422, problem)
        path = job_path(record, name)
        mind = her_mind(record)
        if mind is not None:
            mind.vault.write(f"{DreamRunner.JOBS_DIR}/{name}.md", text)
        else:
            path.write_text(text, encoding="utf-8")

    # --- night jobs -------------------------------------------------------------

    @app.get("/api/characters/{character_id}/dream-jobs")
    async def dream_jobs(character_id: str):
        record = require(character_id)
        root = jobs_dir(record)
        jobs = []
        for spec in load_job_files(root):
            text = (root / f"{spec.name}.md").read_text(encoding="utf-8")
            jobs.append({"name": spec.name, "front": spec.front, "text": text,
                         "builtin": spec.name in BUILTIN_NAMES})
        return {"character": record.id, "name": record.display.name,
                "running": her_mind(record) is not None,
                "jobs": jobs, "kinds": sorted(JOB_KINDS), "builtins": sorted(BUILTIN_NAMES)}

    @app.put("/api/characters/{character_id}/dream-jobs/{name}")
    async def save_dream_job(character_id: str, name: str, request: Request):
        record = require(character_id)
        body = await json_object(request)
        text = body.get("text") if isinstance(body, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(422, "text must be the whole file: YAML frontmatter "
                                     "between --- lines, then the prompt body")
        await write_job(record, name, text)
        await commit(record, f"dreams: edited {name}")
        reload(record)
        return {"name": name, "text": text}

    @app.delete("/api/characters/{character_id}/dream-jobs/{name}")
    async def delete_dream_job(character_id: str, name: str):
        record = require(character_id)
        path = job_path(record, name)
        if not path.is_file():
            raise HTTPException(404, f"no job file called {name}")
        path.unlink()
        await commit(record, f"dreams: removed {name}")
        reload(record)
        return {"name": name, "deleted": True, "reverted": name in BUILTIN_NAMES}

    @app.get("/api/characters/{character_id}/dream-jobs/export")
    async def export_dream_jobs(character_id: str):
        """Every job file she has, as one zip — the night as a module."""
        record = require(character_id)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(jobs_dir(record).glob("*.md")):
                if is_job_file(path.name):
                    archive.writestr(path.name, path.read_text(encoding="utf-8"))
        return Response(buffer.getvalue(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{record.id}-night-jobs.zip"'})

    @app.post("/api/characters/{character_id}/dream-jobs/import")
    async def import_dream_jobs(character_id: str, request: Request):
        """`.md` job files, or zips of them, into her night.

        A file is filed under the name its frontmatter declares (or its own
        filename when it declares none). One that is already hers is skipped
        unless `overwrite` is set; one the runner would refuse is reported with
        the runner's own sentence. Each file stands alone — one bad job in a zip
        does not cost the others."""
        record = require(character_id)
        form = await request.form()
        overwrite = str(form.get("overwrite") or "").lower() in ("1", "true", "on")
        files: list[tuple[str, str]] = []
        expanded_bytes = 0
        for upload in form.getlist("files"):
            if not isinstance(upload, UploadFile):
                continue
            data = await upload.read(MAX_IMPORT_BYTES + 1)
            if len(data) > MAX_IMPORT_BYTES:
                raise HTTPException(413, f"{upload.filename} is larger than an import may be")
            filename = Path(upload.filename or "job.md").name
            added = await asyncio.to_thread(
                _read_job_upload, data, filename,
                remaining_bytes=MAX_IMPORT_TOTAL_BYTES - expanded_bytes,
                remaining_files=MAX_IMPORT_FILES - len(files))
            # Replacement decoding can expand invalid UTF-8. Count the retained
            # text too, so many malformed members cannot evade the request budget.
            expanded_bytes += sum(len(text.encode("utf-8")) for _, text in added)
            if expanded_bytes > MAX_IMPORT_TOTAL_BYTES:
                raise HTTPException(413, "night-job import exceeds the total size limit")
            files.extend(added)
        if not files:
            raise HTTPException(422, "no .md job files in that upload")
        imported, skipped, refused = [], [], []
        for filename, text in files:
            name = declared_name(text, Path(filename).stem.lower())
            text = with_name(text, name)
            if not JOB_NAME_RE.match(name):
                refused.append({"file": filename, "reason": f"{name!r} is not a job name"})
                continue
            if job_path(record, name).is_file() and not overwrite:
                skipped.append(name)
                continue
            try:
                await write_job(record, name, text)
            except HTTPException as exc:
                refused.append({"file": filename, "reason": first_line(str(exc.detail))})
                continue
            imported.append(name)
        if imported:
            await commit(record, f"dreams: imported {', '.join(imported)}")
            reload(record)
        return {"imported": imported, "skipped": skipped, "refused": refused}

    # --- skills (SPEC §11.4.4) ---------------------------------------------------

    @app.get("/api/characters/{character_id}/skills")
    async def character_skills(character_id: str):
        return {"skills": await asyncio.to_thread(_list_skills, require(character_id))}

    @app.get("/api/characters/{character_id}/skills/{name}")
    async def character_skill(character_id: str, name: str):
        text = await asyncio.to_thread(_read_skill, require(character_id), name)
        return {"folder": name, "text": text}

    @app.put("/api/characters/{character_id}/skills/{name}")
    async def save_character_skill(character_id: str, name: str, request: Request):
        record = require(character_id)
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(422, "Send a JSON object with the SKILL.md text") from exc
        text = body.get("text") if isinstance(body, Mapping) else None
        if not isinstance(text, str):
            raise HTTPException(422, "Send the whole SKILL.md file as text")
        create = body.get("create") is True
        async with skill_changes:
            await asyncio.to_thread(_write_skill, record, name, text, create=create)
            await commit(record, f"skills: {'added' if create else 'edited'} {name}")
        return {"folder": name}

    @app.delete("/api/characters/{character_id}/skills/{name}")
    async def delete_character_skill(character_id: str, name: str):
        record = require(character_id)
        async with skill_changes:
            await asyncio.to_thread(_remove_skill, record, name)
            await commit(record, f"skills: removed {name}")
        return {"folder": name, "deleted": True}

    # --- selfie scene libraries -----------------------------------------------------

    @app.get("/api/characters/{character_id}/selfie-templates/export")
    async def export_selfie_templates(character_id: str):
        record = require(character_id)
        book, _source = selfiebook.read_for(record)
        return Response(selfiebook.render_yaml(book, record.display.name),
                        media_type="application/x-yaml", headers={
                            "Content-Disposition":
                                f'attachment; filename="{record.id}-selfie.yaml"'})

    @app.post("/api/selfie-templates/parse")
    async def parse_selfie_templates(request: Request):
        """A YAML library as the studio's rows — for an import to replace hers or
        merge into it through the ordinary PUT. Refuses what the camera would."""
        body = await json_object(request)
        text = body.get("text") if isinstance(body, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(422, "send the YAML file's text")
        try:
            book = selfiebook.parse_text(text)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not any(book["slots"].values()):
            raise HTTPException(422, "that file names no scenes, framings, lighting, "
                                     "moods or wardrobe")
        return {"book": book}
