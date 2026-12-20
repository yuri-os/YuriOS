"""The house's help pages: `docs/`, rendered at `/help/` (SPEC §45.7)."""
from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from yurios.world import tray
from yurios.world.host import help as help_pages


@pytest.fixture
def client():
    app = FastAPI()
    help_pages.register(app, None, None)
    return TestClient(app)


def test_the_contents_page_is_the_docs_readme_and_runs_no_script(client):
    response = client.get("/help/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    policy = response.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src" not in policy
    assert "<script" not in response.text
    assert client.get("/help", follow_redirects=False).headers["location"] == "/help/"


def test_a_page_is_reached_with_or_without_its_md(client):
    assert client.get("/help/installation").status_code == 200
    assert client.get("/help/installation.md").text == client.get("/help/installation").text


def test_links_between_docs_become_links_between_help_pages():
    _, body = help_pages.render("See [the CLI](cli.md#yurios-stop), [home](README.md) "
                                "and ![a picture](img/switchboard.png).")
    assert 'href="/help/cli#yurios-stop"' in body
    assert 'href="/help/"' in body
    assert 'src="/help/img/switchboard.png"' in body


def test_a_link_out_of_the_docs_stays_text_and_the_web_stays_a_link():
    _, body = help_pages.render("[the spec](../SPEC.md#45) and [a site](https://example.com/x)")
    assert "SPEC.md" not in body and "the spec</a>" in body
    assert re.search(r'<a title="not part of the built-in help">the spec</a>', body)
    assert 'href="https://example.com/x"' in body


def test_raw_html_in_a_page_is_shown_not_run():
    _, body = help_pages.render("<script>alert(1)</script>\n\nhello <b>there</b>")
    assert "<script>" not in body and "&lt;script&gt;" in body


def test_headings_anchor_the_way_github_links_them():
    title, body = help_pages.render("# Installation\n\n## The `yurios` command\n\n"
                                    "## §45.6 The Linux AppImage\n\n## Again\n\n## Again\n")
    assert title == "Installation"
    for anchor in ("the-yurios-command", "456-the-linux-appimage", "again", "again-1"):
        assert f'id="{anchor}"' in body


def test_every_link_between_the_shipped_docs_lands_on_a_page_and_a_heading():
    """A docs edit that renames a heading another page links to would leave a
    help link going nowhere; GitHub's renderer hid that, this one shows it."""
    pages, anchors = {}, {}
    for source in sorted(help_pages.DOCS_DIR.glob("*.md")):
        _, body = help_pages.render(source.read_text(encoding="utf-8"))
        name = "" if source.stem == "README" else source.stem
        pages[name] = body
        anchors[name] = set(re.findall(r'id="([^"]+)"', body))
    broken = []
    for name, body in pages.items():
        for href in re.findall(r'href="/help/([^"]*)"', body):
            target, _, fragment = href.partition("#")
            if "." in target.rsplit("/", 1)[-1]:
                assert (help_pages.DOCS_DIR / target).is_file(), href
                continue
            if target in help_pages.PROGRAM_PAGES:      # beside the program, not in docs/
                continue
            if target not in pages or (fragment and fragment not in anchors[target]):
                broken.append(f"{name or 'README'} → /help/{href}")
    assert broken == []


def test_the_tray_row_about_the_desktop_window_lands_on_its_section(client):
    path, _, anchor = tray.DESKTOP_HELP.partition("#")
    response = client.get(path)
    assert response.status_code == 200
    assert f'id="{anchor}"' in response.text


def test_pictures_are_served_and_nothing_outside_the_docs_is(client):
    picture = client.get("/help/img/switchboard.png")
    assert picture.status_code == 200 and picture.headers["content-type"] == "image/png"
    for path in ("/help/..%2Fpyproject.toml", "/help/%2E%2E/SPEC", "/help/img/../../SPEC.md",
                 "/help/a/b/c", "/help/img/missing.png", "/help/.env"):
        assert client.get(path).status_code == 404, path


def test_a_page_that_does_not_exist_says_so_and_points_home(client):
    response = client.get("/help/no-such-page")
    assert response.status_code == 404
    assert 'href="/help/"' in response.text


def test_an_installation_without_docs_says_where_they_are(client, tmp_path, monkeypatch):
    monkeypatch.setattr(help_pages, "DOCS_DIR", tmp_path / "docs")
    response = client.get("/help/")
    assert response.status_code == 404
    assert "docs/" in response.text


def test_a_link_in_docs_to_a_file_elsewhere_is_not_served(client, tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "README.md").write_text("# Help\n")
    (docs / "cli.md").write_text("# CLI\n")
    secret = tmp_path / "elsewhere.md"
    secret.write_text("# not for the help\nOWNER_TOKEN=x\n")
    (docs / "leak.md").symlink_to(secret)
    (docs / "alias.md").symlink_to(docs / "cli.md")          # inside docs: fine
    monkeypatch.setattr(help_pages, "DOCS_DIR", docs)
    response = client.get("/help/leak")
    assert response.status_code == 404 and "OWNER_TOKEN" not in response.text
    assert client.get("/help/alias").status_code == 200


def test_the_changelog_is_a_help_page_and_docs_link_to_it(client):
    response = client.get("/help/changelog")
    assert response.status_code == 200 and "<h1" in response.text and "Changelog" in response.text
    _, body = help_pages.render("See [what changed](../CHANGELOG.md#unreleased).")
    assert 'href="/help/changelog#unreleased"' in body


def test_the_license_list_is_the_builds_when_it_has_one(client, tmp_path, monkeypatch):
    monkeypatch.setattr(help_pages.paths, "PROGRAM_DIR", tmp_path)
    (tmp_path / "LICENSE").write_text("Apache License\n<i>raw</i>")
    assert "Apache License" in client.get("/help/licenses").text   # the last stand-in
    assert "<i>raw</i>" not in client.get("/help/licenses").text
    (tmp_path / "THIRD_PARTY_NOTICES.md").write_text("# Third-Party Notices\n")
    assert "Third-Party Notices" in client.get("/help/licenses").text
    (tmp_path / "THIRD_PARTY_LICENSES.md").write_text("# Third-party licenses in this build\n")
    assert "Third-party licenses in this build" in client.get("/help/licenses").text


def test_a_build_without_any_license_file_says_where_they_are(client, tmp_path, monkeypatch):
    monkeypatch.setattr(help_pages.paths, "PROGRAM_DIR", tmp_path)
    assert client.get("/help/licenses").status_code == 404
