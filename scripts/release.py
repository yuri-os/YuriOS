"""Make the signed release manifest the updater reads (SPEC §45.8).

    python scripts/release.py keygen
        Write a new Ed25519 release key to ~/.config/yurios-release/ (mode 600) and
        print the line to add to yurios/release_keys.py. Keep a backup of the key
        somewhere safe and offline: without it no install can be sent an update.

    python scripts/release.py manifest --version 0.3.0 \\
        --artifact linux-x86_64-appimage=dist/YuriOS-0.3.0-x86_64.AppImage \\
        --artifact windows-x86_64=dist/YuriOS-0.3.0-windows-x64.zip [--artifact …] \\
        [--layout N] [--notes-from CHANGELOG.md] [--out dist/]
        Write yurios-release.json and yurios-release.json.sig. Each artifact's URL is
        the GitHub release asset's (`v<version>` tag) unless given as target=path=url.
        Publishing them (with the artifacts) is a separate, deliberate step.

    python scripts/release.py verify dist/yurios-release.json
        Check a manifest's signature against the program's own keys.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

KEY_DIR = Path(os.environ.get("YURIOS_RELEASE_KEY_DIR")
               or Path.home() / ".config" / "yurios-release")
RELEASES = "https://github.com/yuri-os/YuriOS/releases/download"


def _key_path(key_id: str) -> Path:
    return KEY_DIR / f"{key_id}.pem"


def keygen(key_id: str) -> int:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path = _key_path(key_id)
    if path.exists():
        print(f"{path} already exists; not replacing a release key.", file=sys.stderr)
        return 1
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(KEY_DIR, 0o700)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                           serialization.PublicFormat.Raw)
    print(f"Wrote {path} (keep a backup of it offline).")
    print("Add to yurios/release_keys.py KEYS:")
    print(f'    "{key_id}": "{base64.b64encode(public).decode()}",')
    return 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest(args) -> int:
    from cryptography.hazmat.primitives import serialization

    from yurios import datalayout, update

    artifacts = {}
    for spec in args.artifact:
        parts = spec.split("=", 2)
        if len(parts) < 2:
            print(f"--artifact is target=path[=url], not {spec!r}", file=sys.stderr)
            return 2
        target, path = parts[0], Path(parts[1])
        url = parts[2] if len(parts) == 3 else f"{RELEASES}/v{args.version}/{path.name}"
        artifacts[target] = {"name": path.name, "url": url, "size": path.stat().st_size,
                             "sha256": _sha256(path)}
    notes = ""
    if args.notes_from:
        notes = update.notes_for(Path(args.notes_from).read_text(encoding="utf-8"),
                                 args.version)
        if not notes:
            print(f"{args.notes_from} has no `## {args.version} — <date>` section.",
                  file=sys.stderr)
            return 1
    doc = {"schema": update.SCHEMA, "version": args.version,
           "date": args.date or date.today().isoformat(), "notes": notes,
           "layout": args.layout or datalayout.LAYOUT, "artifacts": artifacts}
    body = (json.dumps(doc, indent=2) + "\n").encode()
    update.parse(body)                                  # what the program will accept
    key = serialization.load_pem_private_key(_key_path(args.key).read_bytes(), password=None)
    signature = key.sign(body)                          # type: ignore[call-arg]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "yurios-release.json").write_bytes(body)
    (out / "yurios-release.json.sig").write_text(json.dumps(
        {"key": args.key, "signature": base64.b64encode(signature).decode()}) + "\n")
    update.verify(body, (out / "yurios-release.json.sig").read_bytes())
    print(f"Wrote {out / 'yurios-release.json'} and its .sig, signed with {args.key}.")
    return 0


def verify(path: Path) -> int:
    from yurios import update

    body = path.read_bytes()
    key = update.verify(body, path.with_name(path.name + ".sig").read_bytes())
    release = update.parse(body)
    print(f"{path}: YuriOS {release.version}, signed with {key}; "
          f"{', '.join(release.artifacts) or 'no artifacts'}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    gen = sub.add_parser("keygen")
    gen.add_argument("--id", default="yurios-release-1")
    make = sub.add_parser("manifest")
    make.add_argument("--version", required=True)
    make.add_argument("--artifact", action="append", default=[])
    make.add_argument("--layout", type=int)
    make.add_argument("--date")
    make.add_argument("--notes-from")
    make.add_argument("--key", default="yurios-release-1")
    make.add_argument("--out", default=str(ROOT / "dist"))
    check = sub.add_parser("verify")
    check.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    if args.action == "keygen":
        return keygen(args.id)
    if args.action == "manifest":
        return manifest(args)
    return verify(args.path)


if __name__ == "__main__":
    sys.exit(main())
