"""Every data file under `yurios/` reaches a wheel (pyproject's package-data).

The suite reads the working tree, so a file no `[tool.setuptools.package-data]`
entry covers passes every test here and is missing from every install that is
not editable: the block library was, and a wheel listed no presets and made no
preset character (§41.7, §41.8). `scripts/smoke_install.sh` builds the wheel and
looks, but only under `check.sh --release` and only for the files it names; this
is the same question asked of every file, by the ordinary gate.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "yurios"

#: Data files that are deliberately not shipped, and why.
NOT_SHIPPED = {
    "yurios/forge/README.md": "a note for whoever reads the source, read by nothing",
}


def shipped() -> set[str]:
    table = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    data = table["tool"]["setuptools"]["package-data"]
    out: set[str] = set()
    for package, patterns in data.items():
        base = ROOT.joinpath(*package.split("."))
        for pattern in patterns:
            out.update(p.relative_to(ROOT).as_posix() for p in base.glob(pattern)
                       if p.is_file())
    return out


def data_files() -> set[str]:
    return {p.relative_to(ROOT).as_posix() for p in PACKAGE.rglob("*")
            if p.is_file() and p.suffix not in {".py", ".pyc"}
            and "__pycache__" not in p.parts and not p.name.startswith(".")}


def test_every_data_file_under_the_package_is_in_package_data():
    missing = sorted(data_files() - shipped() - set(NOT_SHIPPED))
    assert not missing, ("not in [tool.setuptools.package-data], so missing from a "
                         "wheel: " + ", ".join(missing))


def test_the_block_library_ships_whole():
    library = {f for f in data_files() if f.startswith("yurios/blocks/library/")}
    assert "yurios/blocks/library/slow-burn/card/soul.yaml" in library
    assert library <= shipped()


def test_nothing_listed_as_unshipped_has_been_picked_up_or_lost():
    for rel in NOT_SHIPPED:
        assert (ROOT / rel).is_file(), f"{rel} is gone — strike it off NOT_SHIPPED"
        assert rel not in shipped(), f"{rel} ships now — strike it off NOT_SHIPPED"
