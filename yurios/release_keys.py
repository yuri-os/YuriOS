"""The public keys a release manifest must be signed with (SPEC §45.8).

There are no OS code-signing certificates for YuriOS, so the updater checks a
release itself: the manifest that names the download and its SHA-256 carries an
Ed25519 signature, and only a manifest signed by one of these keys is believed.
The private halves never enter this repository; `scripts/release.py keygen`
writes one to the maintainer's own machine.

A new key ships in a release signed by an old one, and the old one stays here
until every supported install has the new one, so a key can be replaced without
stranding anyone. Remove a key only if it leaked.
"""

#: key id -> the raw 32-byte public key, base64.
KEYS: dict[str, str] = {
    # generated 2026-12-20; the private half is on the maintainer's machine only
    "yurios-release-1": "Y2NHS4nuPoo4+1SfIDs4Dlh1wG7EuLOJiTotx/yvJpU=",
}
