"""GitHub plugin for Hermes Agent: registration.

Gives each Hermes profile its own GitHub account: agent tools for repositories,
issues, pull requests, reviews and CI checks, and ``hermes github …`` so that
``gh`` and ``git`` in the agent's terminal (and in the coding sub-agents it
starts) work as that account too. A profile without a token of its own gets an
error, never another account.

Modules (standard library only):
  * ``schemas`` — what the model reads about each tool
  * ``tools``   — the tool handlers
  * ``ops``     — operations with the plugin's rules (shared by tools and CLI)
  * ``client``  — the GitHub REST client (token to the configured host only)
  * ``account`` — the active profile's settings and token, through Hermes
  * ``cli``     — ``hermes github …``: gh, clone, the git credential helper
  * ``old_instructions`` — points the agent here when an older skill uses the token

No scrub module: Hermes itself keeps ``GITHUB_TOKEN`` and ``GH_TOKEN`` out of
every command the agent runs.
"""
from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Any, Callable

from . import account, cli, old_instructions, ops
from .schemas import SCHEMAS
from .tools import TOOLS, TOOLSET

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
SKILL_PATH = PLUGIN_DIR / "skills" / "workflow" / "SKILL.md"


def _with_session(handler: Callable[..., str]) -> Callable[..., str]:
    """Record the Hermes session of each call for the audit log."""

    @functools.wraps(handler)
    def call(args: Any, **kwargs: Any) -> str:
        token = ops.set_session(str(kwargs.get("session_id") or ""))
        try:
            return handler(args, **kwargs)
        finally:
            ops._SESSION.reset(token)

    return call


def register(ctx: Any) -> None:
    account.bind(ctx)
    try:
        old_instructions.register(ctx)
    except Exception:  # a missing note must not cost the tools
        logger.warning("github: could not register the note for older skills", exc_info=True)
    for name, handler, available, emoji in TOOLS:
        schema = SCHEMAS[name]
        try:
            ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=_with_session(handler),
                              check_fn=available, description=schema["description"], emoji=emoji)
        except Exception:  # one tool failing must not take the others down
            logger.warning("github: could not register %s", name, exc_info=True)
    if SKILL_PATH.exists():
        ctx.register_skill("workflow", SKILL_PATH,
                           description="Work on GitHub as this agent's own account: tools, gh, clone, push, PRs.")
    ctx.register_cli_command(
        name="github", help="This profile's own GitHub account: setup, status, gh, clone, git credential helper",
        setup_fn=cli.build_parser, handler_fn=cli.handle,
        description="Each Hermes profile has its own GitHub account. Use `hermes -p <profile> github …` for a "
                    "named profile.")


__all__ = ["register"]
