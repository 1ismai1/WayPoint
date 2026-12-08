import json
import os
from pathlib import Path

import keyring

from app.config import BACKEND_DIR

SERVICE_NAME = "careerops_auto_applier"
_SCOPES_INDEX_KEY = "__scopes__"
# Scope names that mean "use this login on any job site without its own".
CATCH_ALL_SCOPES = ("default", "everything", "all", "any", "global", "*")


def _read_env_defaults(env_file: Path | None) -> tuple[str, str] | None:
    email = os.getenv("ATS_DEFAULT_EMAIL", "").strip()
    password = os.getenv("ATS_DEFAULT_PASSWORD", "")

    if (not email or not password) and env_file is not None and env_file.is_file():
        parsed: dict[str, str] = {}
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            parsed[k.strip()] = v.strip().strip('"').strip("'")
        email = email or parsed.get("ATS_DEFAULT_EMAIL", "").strip()
        password = password or parsed.get("ATS_DEFAULT_PASSWORD", "")

    if email and password:
        return (email, password)
    return None


class CredentialStore:
    """OS keyring-backed ATS credential store with zero secret leakage."""

    def __init__(
        self,
        service: str = SERVICE_NAME,
        env_file: Path | None = BACKEND_DIR / ".env",
    ) -> None:
        self.service = service
        self.env_file = env_file

    @staticmethod
    def normalize_scope(scope: str) -> str:
        return scope.strip().lower() or "default"

    @staticmethod
    def _normalize_scope(scope: str) -> str:
        return CredentialStore.normalize_scope(scope)

    def _load_scopes_index(self) -> dict[str, str]:
        raw = keyring.get_password(self.service, _SCOPES_INDEX_KEY)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def _save_scopes_index(self, index: dict[str, str]) -> None:
        keyring.set_password(self.service, _SCOPES_INDEX_KEY, json.dumps(index))

    def set_credentials(self, scope: str, email: str, password: str) -> None:
        """Store ATS credentials for a tenant scope (or 'default') in OS keyring."""
        norm_scope = self._normalize_scope(scope)
        payload = json.dumps({"email": email.strip(), "password": password})
        keyring.set_password(self.service, f"cred:{norm_scope}", payload)

        index = self._load_scopes_index()
        index[norm_scope] = email.strip()
        self._save_scopes_index(index)

    def _read_keyring_scope(self, norm_scope: str) -> tuple[str, str] | None:
        raw = keyring.get_password(self.service, f"cred:{norm_scope}")
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        email = data.get("email")
        password = data.get("password")
        if email and password:
            return (str(email), str(password))
        return None

    def get_exact_credentials(self, scope: str) -> tuple[str, str] | None:
        """Retrieve (email, password) strictly for an exact scope with no catch-all fallback."""
        return self._read_keyring_scope(self.normalize_scope(scope))

    def delete_credentials(self, scope: str) -> bool:
        """Delete credentials for an exact scope from OS keyring and scope index."""
        norm_scope = self.normalize_scope(scope)
        index = self._load_scopes_index()
        existed = norm_scope in index or self._read_keyring_scope(norm_scope) is not None
        try:
            keyring.delete_password(self.service, f"cred:{norm_scope}")
        except Exception:  # noqa: BLE001
            pass
        if norm_scope in index:
            del index[norm_scope]
            self._save_scopes_index(index)
        return existed

    def get_credentials(self, scope: str) -> tuple[str, str] | None:
        """Retrieve (email, password) for scope, falling back to 'default' and .env."""
        norm_scope = self._normalize_scope(scope)
        creds = self._read_keyring_scope(norm_scope)
        if creds is not None:
            return creds

        # No site-specific login: fall back to a catch-all one, saved as
        # "default" or under a name like "everything" / "all".
        for catch_all in CATCH_ALL_SCOPES:
            if catch_all == norm_scope:
                continue
            fallback = self._read_keyring_scope(catch_all)
            if fallback is not None:
                return fallback

        return _read_env_defaults(self.env_file)

    def has_credentials(self, scope: str) -> bool:
        """Return True if credentials exist for scope (or via 'default'/env fallback)."""
        return self.get_credentials(scope) is not None

    def list_configured_scopes(self) -> list[dict]:
        """List configured scopes with email and configured=True; never returns passwords."""
        index = self._load_scopes_index()
        env_defaults = _read_env_defaults(self.env_file)
        if env_defaults is not None and "default" not in index:
            index["default"] = env_defaults[0]

        return [
            {"scope": scope, "email": email, "configured": True}
            for scope, email in sorted(index.items())
        ]
