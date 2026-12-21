"""Host-owned named provider profiles; secrets remain environment references."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .registry import atomic_write_json


_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MODEL_KEY_ENV_PREFIX = "YURIOS_MODEL_API_KEY_"


def is_model_key_env(name: str) -> bool:
    """Only the dedicated namespace may expose process secrets to model servers."""
    return name == "OPENROUTER_API_KEY" or (
        name.startswith(MODEL_KEY_ENV_PREFIX) and
        len(name) > len(MODEL_KEY_ENV_PREFIX) and
        _ENV_NAME_RE.fullmatch(name) is not None)


def key_env_for_profile(name: str) -> str:
    """The variable a profile's key is saved under when the board saves it (SPEC §31.1).

    One per profile, derived from its name, so two profiles never overwrite each
    other's key and the name alone says which profile a line in `.env` serves."""
    return MODEL_KEY_ENV_PREFIX + re.sub(r"[^A-Z0-9_]", "_", name.upper())


#: What a key saved from the board may contain: one printable ASCII token. No
#: whitespace, quotes or backslash, so the `KEY=value` line it becomes reads
#: back as exactly the value, by python-dotenv and by a person.
_SAVED_KEY_RE = re.compile(r"^[!#-&(-\[\]-~]{1,4096}$")


def valid_saved_key(value: str) -> bool:
    return _SAVED_KEY_RE.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class ConnectionProfile:
    name: str
    backend: str = "litellm"
    endpoint: str = ""
    api_key_env: str = ""

    def __post_init__(self) -> None:
        if (not isinstance(self.name, str) or not self.name or len(self.name) > 64
                or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for ch in self.name)):
            raise ValueError("connection profile names use lowercase letters, digits, '-' and '_'")
        if not isinstance(self.backend, str) or self.backend != "litellm":
            raise ValueError("connection profile backend must be litellm")
        if not isinstance(self.endpoint, str):
            raise ValueError("connection profile endpoint must be a string")
        if self.endpoint:
            if self.endpoint != self.endpoint.strip() or any(
                    character.isspace() for character in self.endpoint):
                raise ValueError("connection profile endpoint must not contain whitespace")
            parsed = urlsplit(self.endpoint)
            try:
                port = parsed.port
            except ValueError as exc:
                raise ValueError("connection profile endpoint has an invalid port") from exc
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment or (port is not None and port < 1)):
                raise ValueError(
                    "connection profile endpoint must be an http(s) URL without credentials, query, or fragment"
                )
        if not isinstance(self.api_key_env, str):
            raise ValueError("connection profile api_key_env must be a string")
        if self.api_key_env and not _ENV_NAME_RE.fullmatch(self.api_key_env):
            raise ValueError("connection profile api_key_env must be an environment variable name")
        if self.api_key_env and not is_model_key_env(self.api_key_env):
            raise ValueError(
                "connection profile credentials must use OPENROUTER_API_KEY or "
                f"the {MODEL_KEY_ENV_PREFIX}* namespace")
        if self.endpoint and self.api_key_env == "OPENROUTER_API_KEY":
            raise ValueError("OPENROUTER_API_KEY cannot be paired with a custom endpoint")


class ConnectionProfiles:
    def __init__(self, data_root: Path):
        self.path = Path(data_root).resolve() / "connections.json"
        self._profiles: dict[str, ConnectionProfile] = {}
        self._key_origins: dict[str, str] = {}
        if self.path.is_file():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if raw.get("schema_version") != 1:
                raise ValueError("unsupported connection profile schema")
            profiles = [ConnectionProfile(**row) for row in raw.get("profiles", [])]
            if len({profile.name for profile in profiles}) != len(profiles):
                raise ValueError("duplicate connection profile name")
            self._profiles = {profile.name: profile for profile in profiles}
            origins = raw.get("key_origins")
            if isinstance(origins, dict):
                self._key_origins = {
                    str(k): str(v) for k, v in origins.items()
                    if isinstance(k, str) and isinstance(v, str) and k and v
                }
            for profile in profiles:
                if profile.api_key_env and profile.endpoint:
                    self._key_origins.setdefault(profile.api_key_env, profile.endpoint)

    def _payload(self) -> dict:
        data: dict = {"schema_version": 1,
                      "profiles": [asdict(item) for item in self.list()]}
        if self._key_origins:
            data["key_origins"] = dict(sorted(self._key_origins.items()))
        return data

    def key_origin(self, key_env: str) -> str:
        """The endpoint origin a secret env var is bound to, if any (HIGH-09)."""
        return self._key_origins.get(key_env, "")

    def forget_key_origin(self, key_env: str) -> None:
        if key_env not in self._key_origins:
            return
        previous = self._key_origins.pop(key_env)
        try:
            atomic_write_json(self.path, self._payload())
        except Exception:
            self._key_origins[key_env] = previous
            raise

    def list(self) -> list[ConnectionProfile]:
        return [self._profiles[key] for key in sorted(self._profiles)]

    def get(self, name: str) -> ConnectionProfile | None:
        return self._profiles.get(name)

    def upsert(self, profile: ConnectionProfile, *, rebind_key: bool = False) -> None:
        previous = self._profiles.get(profile.name)
        previous_origins = dict(self._key_origins)
        self._profiles[profile.name] = profile
        if profile.api_key_env and profile.endpoint:
            if rebind_key or profile.api_key_env not in self._key_origins:
                self._key_origins[profile.api_key_env] = profile.endpoint
        try:
            atomic_write_json(self.path, self._payload())
        except Exception:
            if previous is None:
                del self._profiles[profile.name]
            else:
                self._profiles[profile.name] = previous
            self._key_origins = previous_origins
            raise

    def remove(self, name: str) -> None:
        previous = self._profiles.pop(name)
        try:
            atomic_write_json(self.path, self._payload())
        except Exception:
            self._profiles[name] = previous
            raise
