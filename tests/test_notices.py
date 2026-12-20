"""The license list a packaged build carries (scripts/notices.py, SPEC §45.6)."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import notices


def dist(site: Path, name: str, version: str, meta: str, files: dict[str, str]) -> None:
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n"
                                   + meta)
    record = [f"{info.name}/METADATA,,"]
    for path, text in files.items():
        target = info / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        record.append(f"{info.name}/{path},,")
    (info / "RECORD").write_text("\n".join(record) + "\n")


def test_each_python_package_is_listed_with_its_license_and_text(tmp_path):
    dist(tmp_path, "alpha", "1.0", "License-Expression: MIT\n", {"licenses/LICENSE": "MIT text"})
    dist(tmp_path, "beta", "2.0", "Classifier: License :: OSI Approved :: BSD License\n",
         {"COPYING": "BSD text"})
    dist(tmp_path, "gamma", "3.0", "License: GPL-3.0-or-later\n", {})
    found = {c.name: c for c in notices.python_components([tmp_path])}
    assert found["alpha"].license == "MIT" and found["alpha"].texts == [("LICENSE", "MIT text")]
    assert found["beta"].license == "BSD License" and found["beta"].texts[0][1] == "BSD text"
    assert found["gamma"].copyleft and not found["alpha"].copyleft


def test_a_license_written_into_the_metadata_field_is_kept_as_text(tmp_path):
    dist(tmp_path, "delta", "1.0", "License: Copyright (c) someone\n Permission is hereby\n", {})
    (component,) = notices.python_components([tmp_path])
    assert component.license == "see the text below"
    assert "Permission is hereby" in component.texts[0][1]


def test_a_package_whose_metadata_says_nothing_gets_what_is_known(tmp_path):
    dist(tmp_path, "espeakng-loader", "0.2.4", "", {})
    (component,) = notices.python_components([tmp_path])
    assert "GPL-3.0" in component.license and component.copyleft
    assert component.source == "https://github.com/espeak-ng/espeak-ng"


def test_every_qt_for_python_wheel_is_taken_under_the_lgpl(tmp_path):
    """Qt for Python offers LGPL-3.0 OR GPL; the list says which one we take, for
    every wheel the meta-package pulls in, the ones nobody named included."""
    three_ways = "License-Expression: LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only\n"
    for name in ("PySide6", "PySide6_Essentials", "PySide6_Pdf", "shiboken6"):
        dist(tmp_path, name, "6.12.1", three_ways, {})
    for component in notices.python_components([tmp_path]):
        assert component.license.startswith("LGPL-3.0-only (chosen"), component.name
        assert "download.qt.io" in component.source


def test_javascript_packages_come_from_the_collector(tmp_path):
    collected = tmp_path / "web.json"
    collected.write_text(json.dumps([{"name": "three", "version": "0.185.1", "license": "MIT",
                                      "source": "https://www.npmjs.com/package/three/v/0.185.1",
                                      "group": "web",
                                      "texts": [{"file": "LICENSE", "text": "MIT three"}]}]))
    (component,) = notices.npm_components([collected])
    assert (component.name, component.group, component.texts) == (
        "three", "JavaScript (web)", [("LICENSE", "MIT three")])


def test_the_list_names_copyleft_sources_and_prints_a_shared_text_once(tmp_path):
    text = tmp_path / "copying"
    text.write_text("GNU GENERAL PUBLIC LICENSE v2")
    git = notices.parse_component(f"git|2.34.1|GPL-2.0-only|https://example.org/git|{text}")
    same = notices.Component("other", "1", "GPL-2.0-only", "https://example.org/other",
                             "Python", [("COPYING", "GNU GENERAL PUBLIC LICENSE v2\n")])
    out = notices.render([git, same], notices="# Third-Party Notices\n- an asset")
    sources = out[out.index("## Where to get the source"):out.index("## Components")]
    assert "https://example.org/git" in sources and "https://example.org/other" in sources
    assert out.count("GNU GENERAL PUBLIC LICENSE v2") == 1
    assert "the same text as git's `copying`" in out
    assert out.rstrip().endswith("- an asset")


def test_the_script_writes_the_file(tmp_path):
    dist(tmp_path / "site", "alpha", "1.0", "License-Expression: MIT\n", {"LICENSE": "x"})
    out = tmp_path / "THIRD_PARTY_LICENSES.md"
    assert notices.main(["--site", str(tmp_path / "site"), "--out", str(out)]) == 0
    assert "| alpha | 1.0 | MIT | Python |" in out.read_text()
