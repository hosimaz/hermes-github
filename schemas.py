"""What the model reads about each tool. Kept short: every tool costs prompt space on every turn."""
from __future__ import annotations

from typing import Any, Dict

_REPO = {"type": "string", "description": "owner/name"}
_NUMBER = {"type": "integer", "description": "Issue or pull request number"}


def _tool(name: str, description: str, properties: Dict[str, Any], required: list) -> Dict[str, Any]:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


SCHEMAS: Dict[str, Dict[str, Any]] = {
    "github_status": _tool(
        "github_status",
        "This agent's own GitHub account: login, token, which repositories it may use, rate limit, warnings. "
        "For anything the other github_ tools lack, run `hermes github gh …` in the terminal (gh signed in as "
        "this agent; plain `gh` may be someone else)."
        " GITHUB_TOKEN and GH_TOKEN are empty in the terminal: even if a skill says to call GitHub "
        "with them, use these tools, or `hermes github …` in the terminal.",
        {}, []),
    "github_repo": _tool(
        "github_repo", "A repository: description, default branch, visibility, this agent's permissions.",
        {"repo": _REPO}, ["repo"]),
    "github_list": _tool(
        "github_list", "List a repository's issues or pull requests, most recently updated first.",
        {"repo": _REPO,
         "kind": {"type": "string", "enum": ["issues", "pulls"], "default": "issues"},
         "state": {"type": "string", "enum": ["open", "closed", "all"], "default": "open"},
         "labels": {"type": "string", "description": "Comma-separated labels (issues only)"},
         "author": {"type": "string", "description": "GitHub login"},
         "limit": {"type": "integer", "default": 20, "maximum": 100}},
        ["repo"]),
    "github_view": _tool(
        "github_view",
        "One issue or pull request with its body and newest comments; for a pull request also branches, "
        "mergeability, size and reviews.",
        {"repo": _REPO, "number": _NUMBER,
         "comments": {"type": "integer", "default": 20, "description": "Newest comments to include (0-100)"}},
        ["repo", "number"]),
    "github_checks": _tool(
        "github_checks", "CI checks and commit statuses of a pull request's head or of a ref, with an overall "
                         "passing / failing / pending.",
        {"repo": _REPO, "number": {"type": "integer", "description": "Pull request number"},
         "ref": {"type": "string", "description": "Branch, tag or commit sha (instead of number)"}},
        ["repo"]),
    "github_create_issue": _tool(
        "github_create_issue", "Open an issue as this agent. Search first (github_list) to avoid a duplicate.",
        {"repo": _REPO, "title": {"type": "string"}, "body": {"type": "string", "description": "Markdown"},
         "labels": {"type": "array", "items": {"type": "string"}},
         "assignees": {"type": "array", "items": {"type": "string"}}},
        ["repo", "title"]),
    "github_comment": _tool(
        "github_comment", "Comment on an issue or pull request as this agent.",
        {"repo": _REPO, "number": _NUMBER, "body": {"type": "string", "description": "Markdown"}},
        ["repo", "number", "body"]),
    "github_create_pr": _tool(
        "github_create_pr", "Open a pull request as this agent. Push the head branch first.",
        {"repo": _REPO, "head": {"type": "string", "description": "Branch with the changes (owner:branch for a fork)"},
         "base": {"type": "string", "description": "Branch to merge into"}, "title": {"type": "string"},
         "body": {"type": "string", "description": "Markdown"}, "draft": {"type": "boolean", "default": False}},
        ["repo", "head", "base", "title"]),
    "github_review": _tool(
        "github_review", "Review a pull request as this agent: COMMENT, APPROVE or REQUEST_CHANGES.",
        {"repo": _REPO, "number": _NUMBER,
         "event": {"type": "string", "enum": ["COMMENT", "APPROVE", "REQUEST_CHANGES"]},
         "body": {"type": "string", "description": "Markdown; required unless APPROVE"}},
        ["repo", "number", "event"]),
}
