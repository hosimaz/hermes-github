"""GitHub operations with the plugin's rules, shared by the tools and ``hermes github``.

Rules applied here, whatever the caller:
  * the account is the active profile's own (``account.require``), never another;
  * a repository outside the profile's ``repos`` setting is refused;
  * writes need ``allow_write``;
  * every write is recorded in the profile's audit log, with who asked.
"""
from __future__ import annotations

import contextvars
import datetime as _dt
import json
import os
import re
from typing import Any, Callable, Dict, List, Optional

from .account import Account, profile_name, token_kind
from .client import Client, GitHubError

_REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
_BODY_CHARS = 4000
_COMMENT_CHARS = 1500
REVIEW_EVENTS = ("COMMENT", "APPROVE", "REQUEST_CHANGES")


class PolicyError(Exception):
    """The plugin's settings or rules do not allow this. Safe to show."""


_SESSION: contextvars.ContextVar[str] = contextvars.ContextVar("github_session", default="")


def set_session(session_id: str) -> contextvars.Token:
    """The Hermes session a tool call belongs to (tool handlers receive it as ``session_id``)."""
    return _SESSION.set(session_id or "")


def requester() -> Dict[str, str]:
    """Who asked: the profile and the Hermes session (its transcript names the person).
    From a shell, Hermes also exports the session's platform and user."""
    out: Dict[str, str] = {"profile": profile_name()}
    session = _SESSION.get()
    if session:
        out["session"] = session
    for name in ("HERMES_SESSION_PLATFORM", "HERMES_SESSION_USER_NAME", "HERMES_SESSION_USER_ID",
                 "HERMES_SESSION_CHAT_ID", "HERMES_SESSION_ID"):
        value = os.environ.get(name, "")
        if value:
            out[name.replace("HERMES_SESSION_", "").lower() or "session"] = value
    return out


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _clip(text: Any, limit: int) -> str:
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[:limit] + f"… [{len(text) - limit} more characters]"


def audit(acct: Account, entry: Dict[str, Any]) -> None:
    """Append one JSON line to the profile's audit log (never raises)."""
    path = acct.audit_path
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": _now(), **entry, "by": requester()}, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass  # auditing must never break what it records


class GitHub:
    def __init__(self, acct: Account, via: str = "tool", client: Optional[Client] = None):
        self.acct = acct
        self.via = via
        self.client = client or Client(acct.api_url, acct.token(), acct.timeout)

    # ------------------------------------------------------------------ rules
    def repo(self, value: str) -> str:
        name = (value or "").strip().removeprefix(f"https://{self.acct.host}/").removesuffix(".git").strip("/")
        if not _REPO_RE.match(name):
            raise PolicyError(f"give the repository as owner/name, got {value!r}")
        if not self.acct.repo_allowed(name):
            raise PolicyError(f"{name} is not one of the repositories this agent may work on "
                              f"(the repos setting allows: {', '.join(self.acct.repos)})")
        return name

    def _writable(self) -> None:
        if not self.acct.allow_write:
            raise PolicyError("this agent is read only on GitHub (the allow_write setting is off)")

    def _write(self, action: str, detail: Dict[str, Any], run: Callable[[], Any]) -> Any:
        self._writable()
        entry: Dict[str, Any] = {"action": action, "via": self.via, **detail}
        try:
            data = run()
        except Exception as exc:
            audit(self.acct, {**entry, "result": "failed", "error": str(exc)[:300]})
            raise
        url = data.get("html_url") if isinstance(data, dict) else None
        audit(self.acct, {**entry, "result": "ok", **({"url": url} if url else {})})
        return data

    # ------------------------------------------------------------------ reads
    def whoami(self) -> Dict[str, Any]:
        user = self.client.get("user")
        scopes, expires = self.client.scopes()
        return {"login": user.get("login"), "name": user.get("name"), "type": user.get("type"),
                "html_url": user.get("html_url"), "scopes": scopes, "token_expires": expires}

    def status(self) -> Dict[str, Any]:
        acct = self.acct
        out: Dict[str, Any] = {"profile": acct.profile, "host": acct.host,
                               "token": token_kind(acct.token())}
        warnings: List[str] = []
        try:
            me = self.whoami()
            out.update({"login": me["login"], "account_type": me["type"]})
            if me["scopes"] is not None:
                out["scopes"] = me["scopes"]
                broad = sorted(set(me["scopes"]) & {"admin:org", "delete_repo", "admin:repo_hook", "admin:enterprise",
                                                    "site_admin"})
                if broad:
                    warnings.append("the token has broad scopes it should not need: " + ", ".join(broad))
                warnings.append("a classic token reaches every repository the account can; a fine-grained token "
                                "limited to the agent's repositories is safer")
            if me["token_expires"]:
                out["token_expires"] = me["token_expires"]
            rate = self.client.get("rate_limit").get("resources", {}).get("core", {})
            out["rate_limit"] = {"remaining": rate.get("remaining"), "limit": rate.get("limit")}
        except GitHubError as exc:
            out["error"] = str(exc)
        out["repos"] = acct.repos or "any the token can reach"
        out["allow_write"] = acct.allow_write
        if acct.git_name or acct.git_email:
            out["git_author"] = f"{acct.git_name} <{acct.git_email}>"
        out["audit_log"] = str(acct.audit_path) if acct.audit_path else "off"
        if not acct.repos:
            warnings.append("no repos setting: the plugin's tools accept any repository the token can reach")
        if warnings:
            out["warnings"] = warnings
        return out

    def view_repo(self, repo: str) -> Dict[str, Any]:
        r = self.client.get(f"repos/{self.repo(repo)}")
        return {"full_name": r.get("full_name"), "description": r.get("description"), "private": r.get("private"),
                "default_branch": r.get("default_branch"), "archived": r.get("archived"),
                "open_issues": r.get("open_issues_count"), "html_url": r.get("html_url"),
                "clone_url": r.get("clone_url"), "pushed_at": r.get("pushed_at"),
                "permissions": r.get("permissions")}

    def list_items(self, repo: str, kind: str = "issues", state: str = "open", labels: str = "",
                   author: str = "", limit: int = 20) -> Dict[str, Any]:
        name = self.repo(repo)
        limit = max(1, min(int(limit or 20), 100))
        if kind not in ("issues", "pulls"):
            raise PolicyError("kind is issues or pulls")
        if state not in ("open", "closed", "all"):
            raise PolicyError("state is open, closed or all")
        if kind == "pulls":
            raw = self.client.paged(f"repos/{name}/pulls", {"state": state, "sort": "updated",
                                                            "direction": "desc"}, limit if not author else 100)
            if author:
                raw = [p for p in raw if (p.get("user") or {}).get("login", "").lower() == author.lower()][:limit]
        else:
            # the issues endpoint also lists pull requests: read a little more, then drop them
            raw = self.client.paged(f"repos/{name}/issues", {"state": state, "labels": labels or None,
                                                             "creator": author or None, "sort": "updated",
                                                             "direction": "desc"}, limit + 50)
        items = []
        for it in raw:
            if kind == "issues" and it.get("pull_request"):
                continue
            if len(items) >= limit:
                break
            entry = {"number": it.get("number"), "title": it.get("title"), "state": it.get("state"),
                     "author": (it.get("user") or {}).get("login"), "updated_at": it.get("updated_at"),
                     "labels": [l.get("name") for l in it.get("labels") or [] if isinstance(l, dict)],
                     "url": it.get("html_url")}
            if kind == "pulls":
                entry.update({"draft": it.get("draft"), "head": (it.get("head") or {}).get("ref"),
                              "base": (it.get("base") or {}).get("ref")})
            else:
                entry["comments"] = it.get("comments")
            items.append(entry)
        return {"repo": name, "kind": kind, "state": state, "count": len(items), "items": items}

    def view(self, repo: str, number: int, comments: int = 20) -> Dict[str, Any]:
        name = self.repo(repo)
        number = int(number)
        issue = self.client.get(f"repos/{name}/issues/{number}")
        out: Dict[str, Any] = {
            "repo": name, "number": number, "kind": "pull" if issue.get("pull_request") else "issue",
            "title": issue.get("title"), "state": issue.get("state"),
            "author": (issue.get("user") or {}).get("login"), "url": issue.get("html_url"),
            "labels": [l.get("name") for l in issue.get("labels") or [] if isinstance(l, dict)],
            "assignees": [a.get("login") for a in issue.get("assignees") or []],
            "created_at": issue.get("created_at"), "updated_at": issue.get("updated_at"),
            "body": _clip(issue.get("body"), _BODY_CHARS)}
        if issue.get("pull_request"):
            pr = self.client.get(f"repos/{name}/pulls/{number}")
            out.update({"draft": pr.get("draft"), "merged": pr.get("merged"),
                        "mergeable": pr.get("mergeable"), "mergeable_state": pr.get("mergeable_state"),
                        "head": (pr.get("head") or {}).get("ref"), "head_sha": (pr.get("head") or {}).get("sha"),
                        "base": (pr.get("base") or {}).get("ref"), "commits": pr.get("commits"),
                        "changed_files": pr.get("changed_files"), "additions": pr.get("additions"),
                        "deletions": pr.get("deletions")})
            reviews = self.client.paged(f"repos/{name}/pulls/{number}/reviews", {}, 50)
            out["reviews"] = [{"by": (r.get("user") or {}).get("login"), "state": r.get("state"),
                               "body": _clip(r.get("body"), _COMMENT_CHARS)} for r in reviews if r.get("state")]
        n = max(0, min(int(comments or 0), 100))
        if n and issue.get("comments"):
            total = int(issue.get("comments") or 0)
            # newest comments matter most: read back from the last page until n are in hand
            page = (total - 1) // 100 + 1
            listed: List[Any] = []
            while page >= 1 and len(listed) < n:
                chunk = self.client.request("GET", f"repos/{name}/issues/{number}/comments",
                                            params={"per_page": 100, "page": page}) or []
                listed = list(chunk) + listed
                page -= 1
            listed = listed[-n:]
            out["comments_total"] = total
            out["comments"] = [{"by": (c.get("user") or {}).get("login"), "at": c.get("created_at"),
                                "body": _clip(c.get("body"), _COMMENT_CHARS)} for c in listed]
        return out

    def checks(self, repo: str, ref: str = "", number: int = 0) -> Dict[str, Any]:
        name = self.repo(repo)
        if number:
            ref = (self.client.get(f"repos/{name}/pulls/{int(number)}").get("head") or {}).get("sha") or ""
        if not ref:
            raise PolicyError("give a pull request number or a ref (branch, tag or commit sha)")
        runs = self.client.get(f"repos/{name}/commits/{ref}/check-runs", per_page=100) or {}
        status = self.client.get(f"repos/{name}/commits/{ref}/status") or {}
        check_runs = [{"name": r.get("name"), "status": r.get("status"), "conclusion": r.get("conclusion"),
                       "url": r.get("html_url"),
                       "summary": _clip((r.get("output") or {}).get("summary") or (r.get("output") or {}).get("title"),
                                        400)} for r in runs.get("check_runs") or []]
        statuses = [{"context": s.get("context"), "state": s.get("state"), "description": s.get("description"),
                     "url": s.get("target_url")} for s in status.get("statuses") or []]
        pending = any(r["status"] != "completed" for r in check_runs) or any(s["state"] == "pending" for s in statuses)
        failed = any(r["conclusion"] in ("failure", "timed_out", "cancelled", "action_required", "startup_failure")
                     for r in check_runs) or any(s["state"] in ("failure", "error") for s in statuses)
        overall = "failing" if failed else "pending" if pending else "passing" if (check_runs or statuses) else "none"
        return {"repo": name, "ref": ref, "overall": overall, "check_runs": check_runs, "statuses": statuses}

    # ------------------------------------------------------------------ writes
    def create_issue(self, repo: str, title: str, body: str = "", labels: Optional[List[str]] = None,
                     assignees: Optional[List[str]] = None) -> Dict[str, Any]:
        name = self.repo(repo)
        if not (title or "").strip():
            raise PolicyError("an issue needs a title")
        payload: Dict[str, Any] = {"title": title.strip(), "body": body or ""}
        if labels:
            payload["labels"] = list(labels)
        if assignees:
            payload["assignees"] = list(assignees)
        data = self._write("create_issue", {"repo": name, "title": title[:200]},
                           lambda: self.client.post(f"repos/{name}/issues", payload))
        return {"number": data.get("number"), "url": data.get("html_url")}

    def comment(self, repo: str, number: int, body: str) -> Dict[str, Any]:
        name = self.repo(repo)
        if not (body or "").strip():
            raise PolicyError("a comment needs a body")
        data = self._write("comment", {"repo": name, "number": int(number), "chars": len(body)},
                           lambda: self.client.post(f"repos/{name}/issues/{int(number)}/comments", {"body": body}))
        return {"id": data.get("id"), "url": data.get("html_url")}

    def create_pr(self, repo: str, head: str, base: str, title: str, body: str = "",
                  draft: bool = False) -> Dict[str, Any]:
        name = self.repo(repo)
        if not (head or "").strip() or not (base or "").strip() or not (title or "").strip():
            raise PolicyError("a pull request needs head, base and title")
        payload = {"head": head.strip(), "base": base.strip(), "title": title.strip(), "body": body or "",
                   "draft": bool(draft)}
        data = self._write("create_pr", {"repo": name, "head": head, "base": base, "title": title[:200]},
                           lambda: self.client.post(f"repos/{name}/pulls", payload))
        return {"number": data.get("number"), "url": data.get("html_url"), "draft": data.get("draft")}

    def review(self, repo: str, number: int, event: str, body: str = "") -> Dict[str, Any]:
        name = self.repo(repo)
        event = (event or "").strip().upper()
        if event not in REVIEW_EVENTS:
            raise PolicyError("event is COMMENT, APPROVE or REQUEST_CHANGES")
        if event != "APPROVE" and not (body or "").strip():
            raise PolicyError(f"a {event} review needs a body")
        payload = {"event": event, **({"body": body} if body else {})}
        data = self._write("review", {"repo": name, "number": int(number), "event": event},
                           lambda: self.client.post(f"repos/{name}/pulls/{int(number)}/reviews", payload))
        return {"id": data.get("id"), "state": data.get("state"), "url": data.get("html_url")}
