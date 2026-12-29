"""Environment sources for ``VariableResolverPort`` (DES-0008 / DES-0009).

Holds named Environment profiles (name → value maps) in memory. Names listed in
``secret_names`` are wrapped in :class:`SecretValue` on load, modelling an
adapter that injects secret-backed env vars at resolve time (DES-0008 §3.3).

Profile semantics (Q-VAR-4, first slice):
  - ``load(None)`` → empty map
  - ``load("<unknown>")`` → ``ResolveError(env_profile_not_found)`` (fail closed)

Adapter wiring (DES-0009 first slice) loads profiles from:
  - ``HEXTORY_ENV_PROFILES_FILE`` — JSON file
  - ``HEXTORY_ENV_PROFILES`` — inline JSON
JSON shape: ``{"profiles": {"staging": {"region": "eu"}}, "secret_names": ["api_token"]}``
or a bare ``{"staging": {"region": "eu"}}`` map. A configured path/value that
cannot be read fails closed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from src.ports.variable_resolver import (
    ERROR_ENV_PROFILE_NOT_FOUND,
    ERROR_INVALID_VARIABLE_NAME,
    EnvironmentSource,
    KernelVariableResolver,
    ResolveError,
    SecretValue,
    VariableResolverPort,
    is_identifier,
)


class InMemoryEnvironmentSource:
    """``EnvironmentSource`` backed by in-process dicts (tests / local CLI)."""

    def __init__(
        self,
        profiles: Optional[Mapping[str, Mapping[str, Any]]] = None,
        *,
        secret_names: Iterable[str] = (),
    ) -> None:
        self._profiles: dict[str, dict[str, Any]] = {
            str(pid): dict(values) for pid, values in (profiles or {}).items()
        }
        self._secret_names = frozenset(secret_names)
        invalid = [
            str(name)
            for values in self._profiles.values()
            for name in values
            if not is_identifier(name)
        ]
        if invalid:
            raise ResolveError(ERROR_INVALID_VARIABLE_NAME, invalid_names=invalid)

    def profile_ids(self) -> list[str]:
        return sorted(self._profiles)

    def load(self, profile_id: Optional[str]) -> dict[str, Any]:
        if profile_id is None:
            return {}
        if profile_id not in self._profiles:
            raise ResolveError(ERROR_ENV_PROFILE_NOT_FOUND, env_profile=profile_id)
        return {
            name: (
                SecretValue(value)
                if name in self._secret_names and not isinstance(value, SecretValue)
                else value
            )
            for name, value in self._profiles[profile_id].items()
        }

    def __repr__(self) -> str:
        return (
            f"InMemoryEnvironmentSource(profiles={self.profile_ids()!r}, "
            f"secret_names={sorted(self._secret_names)!r})"
        )


def _profiles_from_document(data: Any) -> tuple[dict[str, dict[str, Any]], list[str]]:
    if not isinstance(data, dict):
        raise ValueError("Environment profiles JSON must be an object")
    if "profiles" in data:
        profiles_raw = data.get("profiles") or {}
        secret_names = list(data.get("secret_names") or [])
    else:
        profiles_raw = data
        secret_names = []
    if not isinstance(profiles_raw, dict):
        raise ValueError("Environment profiles must be an object of name→map")
    profiles: dict[str, dict[str, Any]] = {}
    for pid, values in profiles_raw.items():
        if not isinstance(values, dict):
            raise ValueError(f"Environment profile {pid!r} must be a name→value object")
        profiles[str(pid)] = dict(values)
    return profiles, [str(n) for n in secret_names]


def environment_source_from_mapping(
    data: Mapping[str, Any],
    *,
    secret_names: Iterable[str] = (),
) -> InMemoryEnvironmentSource:
    profiles, nested_secrets = _profiles_from_document(dict(data))
    names = list(secret_names) or nested_secrets
    return InMemoryEnvironmentSource(profiles, secret_names=names)


def load_environment_source(
    *,
    profiles_file: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> InMemoryEnvironmentSource:
    """Load adapter Environment profiles from file / env JSON (fail closed)."""
    env = environ if environ is not None else os.environ
    path = (profiles_file or env.get("HEXTORY_ENV_PROFILES_FILE", "")).strip()
    inline = env.get("HEXTORY_ENV_PROFILES", "").strip()
    if path:
        file_path = Path(path)
        if not file_path.is_file():
            raise FileNotFoundError(f"Environment profiles file not found: {path}")
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return environment_source_from_mapping(data)
    if inline:
        data = json.loads(inline)
        return environment_source_from_mapping(data)
    return InMemoryEnvironmentSource()


def default_variable_wiring(
    *,
    variable_resolver: Optional[VariableResolverPort] = None,
    environment_source: Optional[EnvironmentSource] = None,
    profiles_file: Optional[str] = None,
) -> tuple[VariableResolverPort, EnvironmentSource]:
    """DES-0009 first-slice wiring: kernel resolver + adapter Environment source."""
    resolver = variable_resolver or KernelVariableResolver()
    source = environment_source or load_environment_source(profiles_file=profiles_file)
    return resolver, source
