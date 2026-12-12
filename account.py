"""Which GitHub account the active Hermes profile uses, and its settings.

Every Hermes profile has its own GitHub account, read only through Hermes:

* **Settings** live in the profile's ``config.yaml`` under
  ``plugins.entries.github.settings``. ``plugin.yaml`` declares them as
  ``config_schema``. The plugin reads them with ``ctx.get_config``, which
  resolves the profile being served on every call, also on a gateway that
  serves several profiles.
* **The token** is ``GITHUB_TOKEN`` (or ``GH_TOKEN``) in the profile's ``.env``
  or a secret source such as a vault, read with
  ``agent.secret_scope.get_secret``. On a multiplexed gateway a profile only
  ever sees its own value. Hermes already keeps both names out of every
  command the agent runs, so the plugin needs no scrub of its own.

A profile with no token of its own is "not configured". The plugin then refuses:
it never falls back to whatever ``gh`` is signed in as on the machine.
"""
from __future__ import annotations

import fnmatch
import ipaddress
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

PLUGIN_ID = "github"
TOKEN_ENV = "GITHUB_TOKEN"
TOKEN_ENV_ALT = "GH_TOKEN"
DEFAULT_API = "https://api.github.com"
_TRUE = ("1", "true", "yes", "on")

# Mirrors plugin.yaml's config_schema (a test keeps the two identical).
SETTINGS: Dict[str, Dict[str, Any]] = {
    "repos": {"type": "str", "default": "", "label": "Repositories",
              "description": "Repositories the agent may work on, comma-separated: owner/name, or owner/* for every "
                             "repository of an owner. Empty: every repository its token can reach."},
    "allow_write": {"type": "bool", "default": True, "label": "Allow writes",
                    "description": "Let the agent open issues and pull requests, comment and review. Off: read "
                                   "only."},
    "git_name": {"type": "str", "default": "", "label": "Git author name",
                 "description": "Commit author name set in repositories `hermes github clone` prepares. Empty: "
                                "leave git's own setting."},
    "git_email": {"type": "str", "default": "", "label": "Git author email",
                  "description": "Commit author email set in those repositories. Use an address verified on the "
                                 "agent's GitHub account so commits link to it."},
    "api_url": {"type": "str", "default": DEFAULT_API, "label": "API URL",
                "description": "GitHub API base URL. For GitHub Enterprise Server: https://HOST/api/v3"},
    "max_chars": {"type": "int", "default": 30000, "label": "Max characters",
                  "description": "Most characters of a result returned to the agent at once."},
    "timeout": {"type": "int", "default": 60, "label": "Timeout (seconds)",
                "description": "Seconds to wait for GitHub."},
    "audit_log": {"type": "bool", "default": True, "label": "Audit log",
                  "description": "Log every write and every use of the token by `hermes github` in the profile's "
                                 "plugin-data folder."},
    "token": {"type": "secret", "env": TOKEN_ENV, "label": "Token",
              "description": "This agent's own GitHub token: a fine-grained personal access token of its own "
                             "GitHub account, limited to the repositories it works on."},
}


class ConfigError(Exception):
    """The profile's GitHub settings are missing or invalid. Safe to show."""


# --------------------------------------------------------------------------- #
# Hermes routes (bound in register(); replaceable in tests)
# --------------------------------------------------------------------------- #
_CTX: Any = None


def bind(ctx: Any) -> None:
    """Remember the plugin context, whose ``get_config`` reads this plugin's settings."""
    global _CTX
    _CTX = ctx


def _get_config(key: str) -> Any:
    getter = getattr(_CTX, "get_config", None)
    if not callable(getter):
        return None
    try:
        return getter(key, default=None)
    except Exception:  # pragma: no cover - defensive
        logger.debug("github: could not read setting %s", key, exc_info=True)
        return None


_OWN_SCOPES: Dict[str, Any] = {}
_OWN_SCOPE_TTL = 60.0  # seconds; a secret source can change without ``.env`` changing


def _routed_scope(secret_scope) -> Optional[Any]:
    """The scope Hermes bound, when it belongs to a profile OTHER than the process's own; else None.

    Hermes builds a routed profile's scope from that profile's files alone, so it is the answer. The
    scope it binds for the process's own (launch) profile on a gateway serving several profiles also
    carries the launch environment, so that profile's files are read directly instead. A Hermes that
    cannot say whose scope it is keeps the scope as the answer.
    """
    scope = secret_scope.current_secret_scope()
    if scope is None:
        return None
    try:
        import hermes_constants
        stamped = secret_scope.current_secret_scope_home()
        if not stamped:
            return None
        if Path(stamped).resolve() == Path(hermes_constants.get_process_hermes_home()).resolve():
            return None
    except Exception:
        pass
    return scope


def _own_scope(secret_scope, home: Path) -> Any:
    """``home``'s own secrets (``.env``, secret sources, managed values), built by Hermes and kept for a
    short time, or until its ``.env`` changes, so a tool call does not rebuild it for every read."""
    import time
    try:
        stat = (home / ".env").stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = (-1, -1)
    now = time.monotonic()
    cached = _OWN_SCOPES.get(str(home))
    if cached is not None and cached[0] == stamp and now - cached[1] < _OWN_SCOPE_TTL:
        return cached[2]
    scope = secret_scope.build_profile_secret_scope(home)
    _OWN_SCOPES[str(home)] = (stamp, now, scope)
    return scope


def get_secret(name: str) -> Optional[str]:
    """The active profile's OWN secret, through Hermes: its ``.env``, secret sources and managed values.

    Never the process environment. Hermes' ``get_secret`` falls back to ``os.environ`` for the profile a
    process serves as its own, so ``hermes -p echo github …`` run from a shell holding someone else's
    ``GITHUB_TOKEN`` would act as that person. For a GitHub identity that fallback is exactly the failure
    this plugin exists to prevent, so the plugin reads the profile's secret mapping itself: the scope
    Hermes installed for this turn, or, with none installed (a single-profile process such as
    ``hermes github`` in a terminal), a fresh build of the profile's own scope.

    On a gateway serving several profiles, a call with no scope installed belongs to no profile:
    like Hermes' own ``get_secret`` (which raises there), it gets nothing, unless a profile home is
    explicitly bound to the current context.
    """
    try:
        from agent import secret_scope
    except Exception:  # not running inside Hermes
        return None
    try:
        scope = _routed_scope(secret_scope)
        if scope is None:
            import hermes_constants
            if secret_scope.is_multiplex_active():
                home = hermes_constants.get_hermes_home_override()
                if not home:
                    return None  # no profile to speak for: never the gateway's default profile
            else:
                home = hermes_constants.get_hermes_home()
            scope = _own_scope(secret_scope, Path(home))
        value = scope.get(name)
    except Exception:  # pragma: no cover - defensive: no secret is better than a wrong one
        logger.debug("github: could not read the profile's secrets", exc_info=True)
        return None
    value = None if value is None else str(value).strip()
    return value or None


def profile_name() -> str:
    try:
        return str(getattr(_CTX, "profile_name", "") or "default")
    except Exception:  # pragma: no cover - defensive
        return "default"


def data_dir() -> Optional[Path]:
    """This plugin's data folder in the active profile (survives updates and removal)."""
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:
        return None
    try:
        return Path(plugin_data_dir(PLUGIN_ID))
    except Exception:  # pragma: no cover - defensive
        logger.debug("github: no plugin data dir", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# The account
# --------------------------------------------------------------------------- #
@dataclass
class Account:
    profile: str
    values: Dict[str, Any] = field(default_factory=dict)
    secret: Callable[[str], Optional[str]] = field(default=lambda name: get_secret(name))

    def get(self, key: str) -> str:
        value = self.values.get(key)
        if value is None:
            value = SETTINGS.get(key, {}).get("default", "")
        if isinstance(value, (list, tuple)):
            return ",".join(str(v) for v in value)
        return str(value).strip()

    def flag(self, key: str) -> bool:
        value = self.values.get(key)
        if value is None:
            return bool(SETTINGS[key]["default"])
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in _TRUE

    @property
    def api_url(self) -> str:
        return (self.get("api_url") or DEFAULT_API).rstrip("/")

    @property
    def host(self) -> str:
        """The web/git host: github.com for the public API, else the API's own host."""
        host = (urlparse(self.api_url).hostname or "").lower()
        return "github.com" if host == "api.github.com" else host

    @property
    def is_enterprise(self) -> bool:
        return self.host != "github.com"

    @property
    def repos(self) -> List[str]:
        return [p.strip().lower() for p in self.get("repos").split(",") if p.strip()]

    @property
    def allow_write(self) -> bool:
        return self.flag("allow_write")

    @property
    def git_name(self) -> str:
        return self.get("git_name")

    @property
    def git_email(self) -> str:
        return self.get("git_email")

    @property
    def max_chars(self) -> int:
        return _int(self.get("max_chars"), 30_000, 2_000, 1_000_000)

    @property
    def timeout(self) -> float:
        return float(_int(self.get("timeout"), 60, 5, 600))

    @property
    def audit_path(self) -> Optional[Path]:
        if not self.flag("audit_log"):
            return None
        folder = data_dir()
        return folder / "audit.log" if folder is not None else None

    @property
    def has_token(self) -> bool:
        return self.token_or_none() is not None

    def token_or_none(self) -> Optional[str]:
        return self.secret(TOKEN_ENV) or self.secret(TOKEN_ENV_ALT)

    def token(self) -> str:
        value = self.token_or_none()
        if value:
            return value
        raise ConfigError(not_configured_message(self.profile))

    def repo_allowed(self, full_name: str) -> bool:
        patterns = self.repos
        if not patterns:
            return True
        name = (full_name or "").strip().lower()
        return any(fnmatch.fnmatchcase(name, p) for p in patterns)

    def validate(self) -> None:
        parsed = urlparse(self.api_url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise ConfigError(f"the GitHub api_url setting must be an https URL, got {self.api_url!r}")
        if parsed.scheme == "http" and not _is_local(parsed.hostname):
            raise ConfigError("the GitHub api_url setting uses plain http, which would send the token "
                              "unencrypted. Use https.")
        for pattern in self.repos:
            owner, _, name = pattern.partition("/")
            if not owner or not name or "/" in name:
                raise ConfigError(f"the repos setting takes owner/name or owner/*, got {pattern!r}")


def _is_local(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _int(value: str, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def resolve() -> Account:
    """The active profile's account (it may still lack a token)."""
    values = {key: _get_config(key) for key, spec in SETTINGS.items() if spec["type"] != "secret"}
    return Account(profile_name(), {k: v for k, v in values.items() if v is not None})


def require() -> Account:
    """The active profile's account, validated and with a token, or ConfigError."""
    acct = resolve()
    acct.validate()
    acct.token()
    return acct


def not_configured_message(profile: Optional[str] = None) -> str:
    profile = profile or profile_name()
    return (f"GitHub is not configured for the Hermes profile '{profile}': it has no {TOKEN_ENV} of its own. "
            f"Run `hermes -p {profile} github setup` (or set {TOKEN_ENV} in that profile's .env). The plugin "
            "never falls back to another account, such as the one `gh` is signed in as on this machine.")


def token_kind(token: str) -> str:
    """What kind of token this is, from its prefix (never shows the token)."""
    for prefix, kind in (("github_pat_", "fine-grained personal access token"),
                         ("ghp_", "classic personal access token"), ("gho_", "OAuth token"),
                         ("ghu_", "GitHub App user token"), ("ghs_", "GitHub App installation token")):
        if token.startswith(prefix):
            return kind
    return "token"


def hermes_command() -> str:
    """How git calls back into Hermes: the absolute path of ``hermes`` when it can be found, so a clone keeps
    working where ``hermes`` is not on PATH (cron, a login shell); else ``hermes`` itself."""
    override = os.environ.get("HERMES_GITHUB_HERMES_BIN", "").strip()
    if override:
        return override
    import shutil

    found = shutil.which("hermes")
    return found if found and " " not in found else "hermes"
