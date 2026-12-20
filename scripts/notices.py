"""Write the license list a packaged program carries (SPEC §45.6).

Every packaged build (the AppImage, and the Windows and macOS builds) ships
`THIRD_PARTY_LICENSES.md` beside the program, and the release ships it beside the
download. It lists everything the build carries that YuriOS didn't write, with
the license each is under and that license's full text:

- every Python distribution installed in the build's interpreter (and in any
  extra folder, such as the GPU llama.cpp), read from its own metadata;
- the JavaScript packages the web bundle and the world engine carry, collected
  by `scripts/npm_licenses.mjs` in the frontend stage;
- the other programs and libraries the packager adds (CPython, git, Node, the X
  libraries the desktop window needs), each named with `--component`.

A component under a copyleft license (GPL, LGPL, AGPL, MPL, EPL) is also listed
where its source can be had, since shipping its binary means offering that.

    python scripts/notices.py --site <site-packages> [--site <dir>]... \\
        [--npm npm.json]... [--component 'name|version|license|source|textfile']... \\
        --notices THIRD_PARTY_NOTICES.md --out THIRD_PARTY_LICENSES.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

#: A file in a distribution that holds license text.
_TEXT_NAME = re.compile(r"^(licen[cs]e|copying|notice|authors)([._-].*)?$", re.IGNORECASE)
#: Licenses whose binaries are shipped on the promise of their source.
_COPYLEFT = re.compile(r"\b(A?GPL|LGPL|MPL|EPL)\b|GNU (Affero |Lesser |Library )?General Public"
                       r"|Mozilla Public|Eclipse Public", re.IGNORECASE)
#: The longest `License:` field kept as the license's name; longer is its text.
_NAME_MAX = 120
#: What a distribution's own metadata leaves out, by normalised name: its
#: license (None keeps the metadata's) and where its source is, when PyPI holds
#: only binaries. espeakng-loader's wheel states no license but carries the
#: espeak-ng library and data. Qt for Python is offered as "LGPL-3.0-only OR
#: GPL-2.0-only OR GPL-3.0-only"; YuriOS takes it under the LGPL, and says so,
#: with the source of the binding and of the Qt it carries.
_QT_FOR_PYTHON = ("LGPL-3.0-only (chosen from LGPL-3.0-only OR GPL-2.0-only OR "
                  "GPL-3.0-only)",
                  "https://download.qt.io/official_releases/QtForPython/ and "
                  "https://download.qt.io/official_releases/qt/")
KNOWN: dict[str, tuple[str | None, str]] = {
    "espeakng-loader": ("GPL-3.0-or-later (the espeak-ng library and data it carries)",
                        "https://github.com/espeak-ng/espeak-ng"),
}


def _known(key: str) -> tuple[str | None, str]:
    """KNOWN's answer for a normalised name; every Qt for Python wheel (the
    meta-package pulls new ones in, PySide6_Pdf among them) takes the LGPL."""
    if key.startswith("pyside6") or key == "shiboken6":
        return _QT_FOR_PYTHON
    return KNOWN.get(key, (None, ""))


@dataclass
class Component:
    name: str
    version: str
    license: str
    source: str
    group: str
    texts: list[tuple[str, str]] = field(default_factory=list)   # (file name, text)

    @property
    def copyleft(self) -> bool:
        return bool(_COPYLEFT.search(self.license))


def _license_name(meta) -> str:
    """The distribution's license, as briefly as its metadata says it."""
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return expression
    field_ = (meta.get("License") or "").strip()
    if field_ and len(field_) <= _NAME_MAX and "\n" not in field_:
        return field_
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or []
                   if c.startswith("License ::") and c.count("::") >= 2]
    if classifiers:
        return " / ".join(dict.fromkeys(classifiers))
    return "see the text below" if field_ else "not stated"


def _texts(dist) -> list[tuple[str, str]]:
    found = []
    for item in dist.files or []:
        parts = Path(str(item)).parts
        in_meta = any(part.endswith((".dist-info", ".egg-info")) for part in parts[:-1])
        if not in_meta:
            continue
        if not (_TEXT_NAME.match(parts[-1]) or "licenses" in parts[:-1]):
            continue
        try:
            text = Path(str(dist.locate_file(item))).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found.append((parts[-1], text))
    if not found:
        field_ = (dist.metadata.get("License") or "").strip()
        if len(field_) > _NAME_MAX or "\n" in field_:
            found.append(("License (from its metadata)", field_))
    return found


def python_components(sites: list[Path]) -> list[Component]:
    seen: dict[str, Component] = {}
    for dist in metadata.distributions(path=[str(site) for site in sites]):
        name = dist.metadata.get("Name") or "?"
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in seen or key == "yurios":
            continue
        version = dist.version or ""
        license_, source = _known(key)
        seen[key] = Component(name, version, license_ or _license_name(dist.metadata),
                              source or f"https://pypi.org/project/{name}/{version}/#files",
                              "Python", _texts(dist))
    return sorted(seen.values(), key=lambda c: c.name.lower())


def npm_components(paths: list[Path]) -> list[Component]:
    found = []
    for path in paths:
        for entry in json.loads(path.read_text(encoding="utf-8")):
            found.append(Component(entry["name"], entry.get("version", ""),
                                   entry.get("license") or "not stated", entry.get("source", ""),
                                   f"JavaScript ({entry.get('group', path.stem)})",
                                   [(t["file"], t["text"]) for t in entry.get("texts", [])]))
    return sorted(found, key=lambda c: (c.group, c.name.lower()))


def parse_component(spec: str) -> Component:
    """`name|version|license|source|textfile` — textfile may be empty."""
    parts = spec.split("|")
    if len(parts) != 5:
        raise ValueError(f"a component is name|version|license|source|textfile, not {spec!r}")
    name, version, license_, source, textfile = (p.strip() for p in parts)
    texts = []
    if textfile:
        path = Path(textfile)
        texts.append((path.name, path.read_text(encoding="utf-8", errors="replace")))
    return Component(name, version, license_, source, "Programs and libraries", texts)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render(components: list[Component], *, notices: str = "", title: str = "YuriOS") -> str:
    out = [f"# Third-party licenses in this {title} build", "",
           "YuriOS itself is under the Apache License 2.0 (its `LICENSE` file). This build",
           "also carries the software below, each under its own license, whose full",
           "text follows the list. Assets the World engine and the character library",
           "ship (models, textures, sounds, fonts) are listed in the notices at the end.",
           "", f"{len(components)} components.", ""]
    copyleft = [c for c in components if c.copyleft]
    if copyleft:
        out += ["## Where to get the source of copyleft components", "",
                "These are shipped under licenses that come with their source. It can be",
                "had from the address beside each, for as long as this build is offered.",
                "", "| Component | Version | License | Source |", "|---|---|---|---|"]
        out += [f"| {_cell(c.name)} | {_cell(c.version)} | {_cell(c.license)} | {c.source} |"
                for c in copyleft]
        out.append("")
    out += ["## Components", "", "| Component | Version | License | Kind |", "|---|---|---|---|"]
    out += [f"| {_cell(c.name)} | {_cell(c.version)} | {_cell(c.license)} | {c.group} |"
            for c in components]
    out += ["", "## License texts", ""]
    first_with: dict[str, str] = {}
    for c in components:
        out += [f"### {c.name} {c.version}".rstrip(), "", f"License: {c.license}", ""]
        if not c.texts:
            out += [f"No license file ships with it; its license is as stated, at {c.source}."
                    if c.source else "No license file ships with it.", ""]
        for file, text in c.texts:
            digest = hashlib.sha256(text.strip().encode()).hexdigest()
            if digest in first_with:
                out += [f"`{file}`: the same text as {first_with[digest]}.", ""]
                continue
            first_with[digest] = f"{c.name}'s `{file}`"
            fence = "````" if "```" in text else "```"
            out += [f"`{file}`:", "", fence + "text", text.rstrip(), fence, ""]
    if notices.strip():
        out += ["## Asset notices", "", notices.strip(), ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--site", type=Path, action="append", default=[])
    parser.add_argument("--npm", type=Path, action="append", default=[])
    parser.add_argument("--component", action="append", default=[])
    parser.add_argument("--notices", type=Path)
    parser.add_argument("--title", default="YuriOS")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    components = ([parse_component(spec) for spec in args.component]
                  + python_components(args.site) + npm_components(args.npm))
    unlicensed = [c.name for c in components if c.license == "not stated" and not c.texts]
    notices = args.notices.read_text(encoding="utf-8") if args.notices else ""
    args.out.write_text(render(components, notices=notices, title=args.title), encoding="utf-8")
    print(f"{args.out}: {len(components)} components, "
          f"{sum(c.copyleft for c in components)} copyleft"
          + (f"; no license found for: {', '.join(unlicensed)}" if unlicensed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
