"""Fixtures: the plugin bound as ``hermes_github``, a stand-in for Hermes, and a fake GitHub.

The fake models the GitHub REST API behaviour the plugin relies on (documented
at docs.github.com/rest, API version 2022-11-28, and checked against
api.github.com): ``Bearer`` tokens, ``X-OAuth-Scopes`` for classic tokens only,
the issues list also carrying pull requests, ``Link: rel="next"`` pagination,
301 for a renamed repository, and the error bodies (``message`` plus
``errors``) of 401/403/404/422.

No network and no Hermes install needed. This directory has no ``__init__.py``
on purpose, so it can never shadow the plugin package.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
PKG = "hermes_github"
DECOY = "ghp_DECOYmachineWideTokenOfSomeoneElse000"


def _bind():
    if PKG in sys.modules:
        return sys.modules[PKG]
    spec = importlib.util.spec_from_file_location(PKG, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[PKG] = mod
    spec.loader.exec_module(mod)
    return mod


_bind()
from hermes_github import account as _account  # noqa: E402

REAL_GET_SECRET = _account.get_secret  # before clean_env replaces it


def _issue(n, title, *, pr=False, user="alice", state="open", comments=0, labels=()):
    item = {"number": n, "title": title, "state": state, "user": {"login": user}, "comments": comments,
            "labels": [{"name": l} for l in labels], "assignees": [], "body": f"body of {n}",
            "html_url": f"https://github.com/o/r/{'pull' if pr else 'issues'}/{n}",
            "created_at": "2026-12-01T00:00:00Z", "updated_at": f"2026-12-0{1 + n % 8}T00:00:00Z"}
    if pr:
        item["pull_request"] = {"url": "x"}
    return item


class FakeGitHub:
    def __init__(self):
        self.url = ""
        self.users = {}           # token -> login
        self.classic = set()      # tokens that are classic (send X-OAuth-Scopes)
        self.requests = []        # (method, path, query, auth, body)
        self.repos = {"o/r": {"full_name": "o/r", "private": True, "default_branch": "main",
                              "permissions": {"push": True}, "html_url": "https://github.com/o/r"}}
        self.renamed = {"o/old": "o/r"}
        self.issues = {i: _issue(i, f"issue {i}", comments=0) for i in range(1, 131)}
        self.issues[7] = _issue(7, "a pull request", pr=True, user="bob", comments=150)
        self.comments = {7: [{"user": {"login": "carol"}, "created_at": "t", "body": f"comment {i}"}
                             for i in range(1, 151)]}
        self.check_runs = [{"name": "tests", "status": "completed", "conclusion": "success",
                            "html_url": "https://github.com/o/r/runs/1", "output": {"title": "ok"}}]
        self.statuses = []
        self.created = []
        self.redirect_offsite = None
        self.rate_limited = False

    def handle(self, method, raw, headers, body):
        parsed = urlparse(raw)
        path, query = parsed.path, {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        auth = headers.get("Authorization", "")
        self.requests.append((method, path, query, auth, body))
        token = auth.removeprefix("Bearer ")
        login = self.users.get(token)
        if login is None:
            return 401, {}, {"message": "Bad credentials", "documentation_url": "https://docs.github.com/rest"}
        if self.rate_limited:
            return 403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1765000000"}, {
                "message": "API rate limit exceeded for user ID 1."}
        extra = {"X-OAuth-Scopes": "repo, workflow, admin:org"} if token in self.classic else {}
        if self.redirect_offsite and path == "/repos/o/away":
            return 301, {"Location": self.redirect_offsite + "/repos/o/r"}, {"message": "Moved Permanently"}
        if path == "/user":
            return 200, extra, {"login": login, "name": login.title(), "type": "User",
                                "html_url": f"https://github.com/{login}"}
        if path == "/rate_limit":
            return 200, extra, {"resources": {"core": {"remaining": 4990, "limit": 5000}}}
        m = re.match(r"^/repos/([^/]+/[^/]+)(/.*)?$", path)
        if not m:
            return 404, {}, {"message": "Not Found"}
        repo, rest = m.group(1), m.group(2) or ""
        if repo in self.renamed:
            new = self.url + f"/repos/{self.renamed[repo]}{rest}" + (f"?{parsed.query}" if parsed.query else "")
            return 301, {"Location": new}, {"message": "Moved Permanently"}
        if repo not in self.repos:
            return 404, {}, {"message": "Not Found"}
        if method == "GET" and rest == "":
            return 200, extra, self.repos[repo]
        if method == "GET" and rest == "/issues":
            items = sorted(self.issues.values(), key=lambda i: -i["number"])
            if query.get("state", "open") != "all":
                items = [i for i in items if i["state"] == query.get("state", "open")]
            if query.get("labels"):
                items = [i for i in items if set(query["labels"].split(",")) <= {l["name"] for l in i["labels"]}]
            return self.page(items, query, path)
        if method == "GET" and rest == "/pulls":
            items = [dict(i, head={"ref": "feature"}, base={"ref": "main"}, draft=False)
                     for i in self.issues.values() if i.get("pull_request")]
            return self.page(items, query, path)
        m2 = re.match(r"^/issues/(\d+)$", rest)
        if m2 and method == "GET":
            n = int(m2.group(1))
            return (200, {}, self.issues[n]) if n in self.issues else (404, {}, {"message": "Not Found"})
        m2 = re.match(r"^/issues/(\d+)/comments$", rest)
        if m2 and method == "GET":
            return self.page(self.comments.get(int(m2.group(1)), []), query, path)
        if m2 and method == "POST":
            data = json.loads(body)
            self.created.append(("comment", int(m2.group(1)), data, login))
            return 201, {}, {"id": 99, "html_url": f"https://github.com/{repo}/issues/{m2.group(1)}#c99"}
        if rest == "/issues" and method == "POST":
            data = json.loads(body)
            if not data.get("title"):
                return 422, {}, {"message": "Validation Failed",
                                 "errors": [{"resource": "Issue", "field": "title", "code": "missing_field"}]}
            self.created.append(("issue", None, data, login))
            return 201, {}, {"number": 500, "html_url": f"https://github.com/{repo}/issues/500"}
        m2 = re.match(r"^/pulls/(\d+)$", rest)
        if m2 and method == "GET":
            return 200, {}, {"number": int(m2.group(1)), "draft": False, "merged": False, "mergeable": True,
                             "mergeable_state": "clean", "head": {"ref": "feature", "sha": "abc123"},
                             "base": {"ref": "main"}, "commits": 3, "changed_files": 4, "additions": 10,
                             "deletions": 2}
        m2 = re.match(r"^/pulls/(\d+)/reviews$", rest)
        if m2 and method == "GET":
            return self.page([{"user": {"login": "dave"}, "state": "APPROVED", "body": "lgtm"}], query, path)
        if m2 and method == "POST":
            data = json.loads(body)
            self.created.append(("review", int(m2.group(1)), data, login))
            return 200, {}, {"id": 5, "state": {"APPROVE": "APPROVED"}.get(data["event"], data["event"]),
                             "html_url": "https://github.com/o/r/pull/7#review-5"}
        if rest == "/pulls" and method == "POST":
            data = json.loads(body)
            self.created.append(("pr", None, data, login))
            if data["head"] == "missing":
                return 422, {}, {"message": "Validation Failed",
                                 "errors": [{"resource": "PullRequest", "field": "head", "code": "invalid"}]}
            return 201, {}, {"number": 8, "html_url": "https://github.com/o/r/pull/8", "draft": data["draft"]}
        m2 = re.match(r"^/commits/([^/]+)/check-runs$", rest)
        if m2:
            return 200, {}, {"total_count": len(self.check_runs), "check_runs": self.check_runs}
        m2 = re.match(r"^/commits/([^/]+)/status$", rest)
        if m2:
            return 200, {}, {"state": "success", "statuses": self.statuses}
        return 404, {}, {"message": "Not Found"}

    def page(self, items, query, path):
        per = int(query.get("per_page", 30))
        page = int(query.get("page", 1))
        chunk = items[(page - 1) * per: page * per]
        headers = {}
        if page * per < len(items):
            rest = {k: v for k, v in query.items() if k != "page"}
            q = "&".join(f"{k}={v}" for k, v in {**rest, "page": page + 1}.items())
            headers["Link"] = f'<{self.url}{path}?{q}>; rel="next", <{self.url}{path}?page=99>; rel="last"'
        return 200, headers, chunk


def _serve(fake):
    class Handler(BaseHTTPRequestHandler):
        def _go(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            status, headers, payload = fake.handle(self.command, self.path, dict(self.headers), body)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = do_DELETE = _go

        def log_message(self, *a):  # quiet
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    return server


@pytest.fixture
def fake():
    f = FakeGitHub()
    server = _serve(f)
    yield f
    server.shutdown()


@pytest.fixture
def other_host():
    """A second server: anything it receives was sent to the wrong host."""
    f = FakeGitHub()
    server = _serve(f)
    yield f
    server.shutdown()


class FakeHermes:
    """Stands in for Hermes: per-profile settings (``plugins.entries.github.settings``),
    per-profile secrets (``.env``), plugin data folders, and which profile is being served."""

    def __init__(self, root: Path):
        self.root = root
        self.settings = {}
        self.secrets = {}
        self.active = "default"

    @property
    def profile_name(self):
        return self.active

    def home(self, name):
        return self.root / ".hermes" if name == "default" else self.root / ".hermes" / "profiles" / name

    def get_config(self, key, default=None):
        return self.settings.get(self.active, {}).get(key, default)

    def set_config(self, key, value):
        self.settings.setdefault(self.active, {})[key] = value

    def get_secret(self, name):
        return self.secrets.get(self.active, {}).get(name)

    def data_dir(self):
        path = self.home(self.active) / "plugin-data" / "github"
        path.mkdir(parents=True, exist_ok=True)
        return path


def hermes() -> FakeHermes:
    from hermes_github import account

    return account._CTX


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith(("GH_", "GITHUB_", "HERMES_SESSION_")) or key in ("HERMES_HOME", "GIT_CONFIG_GLOBAL"):
            monkeypatch.delenv(key, raising=False)
    # Someone else's token in the process environment and a machine-wide gh login: never to be used.
    monkeypatch.setenv("GITHUB_TOKEN", DECOY)
    monkeypatch.setenv("GH_TOKEN", DECOY)
    home = tmp_path / "home"
    (home / ".hermes").mkdir(parents=True)
    (home / ".config" / "gh").mkdir(parents=True)
    (home / ".config" / "gh" / "hosts.yml").write_text(
        f"github.com:\n    oauth_token: {DECOY}\n    user: someone-else\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    from hermes_github import account

    account.bind(FakeHermes(home))
    monkeypatch.setattr(account, "get_secret", lambda name: account._CTX.get_secret(name))
    monkeypatch.setattr(account, "data_dir", lambda: account._CTX.data_dir())
    yield home
    account.bind(None)


def configure(name, api_url=None, *, token=None, **settings):
    """Configure profile ``name`` and serve it."""
    h = hermes()
    h.settings[name] = {**({"api_url": api_url} if api_url else {}), **settings}
    h.secrets[name] = {"GITHUB_TOKEN": token} if token else {}
    h.active = name
    return h.home(name)


def use(name):
    hermes().active = name


def audit_lines(name):
    path = hermes().home(name) / "plugin-data" / "github" / "audit.log"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
