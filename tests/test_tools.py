"""The agent tools: one account per profile, the rules, the client's safety."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import DECOY, audit_lines, configure, hermes, use

from hermes_github import account, ops, tools
from hermes_github.client import Client, GitHubError


def call(name, **args):
    return json.loads(getattr(tools, name)(args))


def tokens_sent(fake):
    return {auth.removeprefix("Bearer ") for _, _, _, auth, _ in fake.requests}


def test_each_profile_uses_its_own_account(fake):
    fake.users = {"tok-alpha": "alpha-bot", "tok-beta": "beta-bot", DECOY: "someone-else"}
    configure("alpha", fake.url, token="tok-alpha")
    configure("beta", fake.url, token="tok-beta")
    for name, token, login in (("alpha", "tok-alpha", "alpha-bot"), ("beta", "tok-beta", "beta-bot")):
        use(name)
        fake.requests.clear()
        assert call("github_status")["login"] == login
        assert tokens_sent(fake) == {token}


def test_a_profile_without_a_token_never_falls_back(fake):
    fake.users = {DECOY: "someone-else"}
    configure("gamma", fake.url)  # settings, but no token of its own; the process env holds DECOY
    out = call("github_status")
    assert out["kind"] == "not_configured" and "'gamma'" in out["error"] and "never falls back" in out["error"]
    assert fake.requests == []
    assert not tools.has_token() and not tools.can_write()


def test_status_reports_token_and_warnings(fake):
    fake.users = {"ghp_classic": "alpha-bot"}
    fake.classic = {"ghp_classic"}
    configure("alpha", fake.url, token="ghp_classic", git_name="Alpha", git_email="alpha@example.test")
    out = call("github_status")
    assert out["token"] == "classic personal access token" and out["scopes"] == ["repo", "workflow", "admin:org"]
    assert any("admin:org" in w for w in out["warnings"]) and any("fine-grained" in w for w in out["warnings"])
    assert out["git_author"] == "Alpha <alpha@example.test>" and out["rate_limit"]["remaining"] == 4990
    assert "ghp_classic" not in json.dumps(out)


def test_list_issues_excludes_pull_requests_and_pages(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t")
    out = call("github_list", repo="o/r", limit=120)  # capped at 100
    numbers = [i["number"] for i in out["items"]]
    assert numbers == list(range(130, 30, -1)) and out["note"].startswith("Titles, bodies")
    pages = [q.get("page") for m, p, q, _, _ in fake.requests if p == "/repos/o/r/issues"]
    assert pages == [None, "2"]
    fake.issues = {n: i for n, i in fake.issues.items() if n <= 10}
    assert [i["number"] for i in call("github_list", repo="o/r", limit=5)["items"]] == [10, 9, 8, 6, 5]
    prs = call("github_list", repo="o/r", kind="pulls")
    assert [p["number"] for p in prs["items"]] == [7] and prs["items"][0]["head"] == "feature"
    assert call("github_list", repo="o/r", kind="pulls", author="nobody")["items"] == []


def test_view_pull_request_with_newest_comments(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t")
    out = call("github_view", repo="o/r", number=7, comments=60)
    assert out["kind"] == "pull" and out["head_sha"] == "abc123" and out["reviews"][0]["state"] == "APPROVED"
    assert out["comments_total"] == 150 and len(out["comments"]) == 60
    assert out["comments"][-1]["body"] == "comment 150" and out["comments"][0]["body"] == "comment 91"
    issue = call("github_view", repo="o/r", number=3, comments=0)
    assert issue["kind"] == "issue" and "comments" not in issue


def test_checks(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t")
    assert call("github_checks", repo="o/r", number=7)["overall"] == "passing"
    assert any(p == "/repos/o/r/commits/abc123/check-runs" for _, p, _, _, _ in fake.requests)
    fake.check_runs.append({"name": "lint", "status": "completed", "conclusion": "failure", "output": {}})
    assert call("github_checks", repo="o/r", ref="main")["overall"] == "failing"
    fake.check_runs = [{"name": "slow", "status": "in_progress", "conclusion": None, "output": {}}]
    assert call("github_checks", repo="o/r", ref="main")["overall"] == "pending"
    fake.check_runs = []
    assert call("github_checks", repo="o/r", ref="main")["overall"] == "none"
    assert call("github_checks", repo="o/r")["kind"] == "not_allowed"


def test_writes_are_done_as_the_profile_and_audited(fake, monkeypatch):
    fake.users = {"tok-alpha": "alpha-bot"}
    configure("alpha", fake.url, token="tok-alpha")
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "rocketchat")
    token = ops.set_session("sess-1")
    try:
        assert call("github_create_issue", repo="o/r", title="Bug", body="x", labels="a,b")["number"] == 500
        assert call("github_comment", repo="o/r", number=7, body="hello")["id"] == 99
        assert call("github_create_pr", repo="o/r", head="feature", base="main", title="T", draft="true")["draft"]
        assert call("github_review", repo="o/r", number=7, event="approve")["state"] == "APPROVED"
    finally:
        ops._SESSION.reset(token)
    kinds = [(k, d.get("labels"), login) for k, _, d, login in fake.created]
    assert kinds == [("issue", ["a", "b"], "alpha-bot"), ("comment", None, "alpha-bot"),
                     ("pr", None, "alpha-bot"), ("review", None, "alpha-bot")]
    log = audit_lines("alpha")
    assert [e["action"] for e in log] == ["create_issue", "comment", "create_pr", "review"]
    assert all(e["result"] == "ok" and e["by"] == {"profile": "alpha", "session": "sess-1",
                                                   "platform": "rocketchat"} for e in log)
    assert "tok-alpha" not in json.dumps(log)


def test_failed_write_is_audited_and_explained(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t")
    out = call("github_create_pr", repo="o/r", head="missing", base="main", title="T")
    assert out["kind"] == "invalid" and "head" in out["error"]
    assert audit_lines("alpha")[-1]["result"] == "failed"


def test_read_only_profile(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t", allow_write=False)
    assert tools.has_token() and not tools.can_write()
    out = call("github_comment", repo="o/r", number=7, body="hi")
    assert out["kind"] == "not_allowed" and fake.created == []


def test_repository_allowlist(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t", repos="o/r, team/*")
    assert call("github_repo", repo="o/r")["default_branch"] == "main"
    for repo in ("other/r", "o/r2"):
        out = call("github_repo", repo=repo)
        assert out["kind"] == "not_allowed" and "team/*" in out["error"]
    assert call("github_repo", repo="not a repo")["kind"] == "not_allowed"
    configure("bad", fake.url, token="t", repos="justanowner")
    assert call("github_repo", repo="o/r")["kind"] == "not_configured"


def test_review_and_input_rules(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t")
    assert call("github_review", repo="o/r", number=7, event="REQUEST_CHANGES")["kind"] == "not_allowed"
    assert call("github_review", repo="o/r", number=7, event="merge")["kind"] == "not_allowed"
    assert call("github_create_issue", repo="o/r", title=" ")["kind"] == "not_allowed"
    assert call("github_view", repo="o/r", number="x")["kind"] == "not_allowed"
    assert fake.created == []


def test_result_is_bounded(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t", max_chars=2000)
    out = call("github_list", repo="o/r", limit=100)
    assert out["truncated"] is True and len(out["partial"]) == 2000


def test_errors(fake):
    fake.users = {"good": "a"}
    configure("alpha", fake.url, token="tok-revoked-zz")
    out = call("github_repo", repo="o/r")
    assert out["kind"] == "auth" and "tok-revoked-zz" not in out["error"]
    configure("beta", fake.url, token="good")
    assert call("github_repo", repo="o/missing")["kind"] == "not_found"
    fake.rate_limited = True
    out = call("github_repo", repo="o/r")
    assert out["kind"] == "rate_limit" and "1765000000" in out["error"]


def test_renamed_repository_redirect_is_followed_on_the_same_host(fake):
    fake.users = {"t": "a"}
    configure("alpha", fake.url, token="t")
    assert call("github_repo", repo="o/old")["full_name"] == "o/r"


def test_token_is_never_sent_to_another_host(fake, other_host):
    fake.users = {"t": "a"}
    fake.redirect_offsite = other_host.url
    fake.repos["o/away"] = {}
    configure("alpha", fake.url, token="t")
    out = call("github_repo", repo="o/away")
    assert out["kind"] == "redirect" and other_host.requests == []


def test_client_never_shows_the_token(fake):
    client = Client(fake.url, "ghp_secretvalue123456")
    assert "ghp_secret" not in repr(client)
    with pytest.raises(GitHubError) as info:
        client.get("user")
    assert "ghp_secret" not in str(info.value)


def test_api_url_rules():
    acct = account.Account("p", {"api_url": "http://github.example.com/api/v3"}, secret=lambda n: "t")
    with pytest.raises(account.ConfigError):
        acct.validate()
    acct = account.Account("p", {"api_url": "https://ghe.example.com/api/v3"}, secret=lambda n: "t")
    acct.validate()
    assert acct.host == "ghe.example.com" and acct.is_enterprise
    assert account.Account("p", {}, secret=lambda n: None).host == "github.com"


def test_token_kinds():
    assert account.token_kind("github_pat_x") == "fine-grained personal access token"
    assert account.token_kind("ghs_x") == "GitHub App installation token"
    assert account.token_kind("opaque") == "token"


def test_gh_token_is_accepted_when_github_token_is_absent(fake):
    fake.users = {"t2": "alt"}
    configure("alt", fake.url)
    hermes().secrets["alt"] = {"GH_TOKEN": "t2"}
    assert call("github_status")["login"] == "alt"


def _fake_hermes_modules(monkeypatch, scope, built, multiplex=False, override=None):
    import sys
    import types
    from conftest import REAL_GET_SECRET
    agent = types.ModuleType("agent")
    ss = types.ModuleType("agent.secret_scope")
    ss.current_secret_scope = lambda: scope
    ss.is_multiplex_active = lambda: multiplex
    ss.build_profile_secret_scope = lambda home: built.setdefault(str(home), {"GITHUB_TOKEN": f"built-{home}"})
    agent.secret_scope = ss
    hc = types.ModuleType("hermes_constants")
    hc.get_hermes_home = lambda: Path("/profiles/echo")
    hc.get_hermes_home_override = lambda: override
    monkeypatch.setitem(sys.modules, "agent", agent)
    monkeypatch.setitem(sys.modules, "agent.secret_scope", ss)
    monkeypatch.setitem(sys.modules, "hermes_constants", hc)
    REAL_GET_SECRET.__globals__["_OWN_SCOPES"].clear()
    return ss, hc


def test_launch_profile_scope_is_not_trusted_for_secrets(monkeypatch):
    from conftest import REAL_GET_SECRET
    """On a gateway serving several profiles Hermes binds the launch profile a scope that also holds the
    launch environment. The profile's own files are read instead, so the environment is never used."""
    built = {}
    ss, hc = _fake_hermes_modules(monkeypatch, {"GITHUB_TOKEN": "from-launch-env"}, built, multiplex=True,
                                  override="/profiles/echo")
    ss.current_secret_scope_home = lambda: None
    hc.get_process_hermes_home = lambda: Path("/profiles/echo")
    assert REAL_GET_SECRET("GITHUB_TOKEN") == "built-/profiles/echo"


def test_a_routed_profile_scope_is_the_answer(monkeypatch):
    from conftest import REAL_GET_SECRET
    built = {}
    ss, hc = _fake_hermes_modules(monkeypatch, {"GITHUB_TOKEN": "routed"}, built, multiplex=True,
                                  override="/profiles/beta")
    ss.current_secret_scope_home = lambda: "/profiles/beta"
    hc.get_process_hermes_home = lambda: Path("/profiles/echo")
    assert REAL_GET_SECRET("GITHUB_TOKEN") == "routed" and built == {}


def test_secret_comes_from_the_installed_scope_never_the_environment(monkeypatch):
    from conftest import REAL_GET_SECRET
    _fake_hermes_modules(monkeypatch, {"GITHUB_TOKEN": " scoped "}, {})
    assert REAL_GET_SECRET("GITHUB_TOKEN") == "scoped"
    assert REAL_GET_SECRET("GH_TOKEN") is None  # in os.environ (the decoy), not in the scope


def test_without_a_scope_the_profile_own_secrets_are_built(monkeypatch):
    from conftest import REAL_GET_SECRET
    built = {}
    _fake_hermes_modules(monkeypatch, None, built)
    assert REAL_GET_SECRET("GITHUB_TOKEN") == "built-/profiles/echo" and list(built) == ["/profiles/echo"]
    assert REAL_GET_SECRET("GH_TOKEN") is None


def test_outside_hermes_there_is_no_secret():
    from conftest import REAL_GET_SECRET
    assert REAL_GET_SECRET("GITHUB_TOKEN") is None  # os.environ holds the decoy; it is never read


def test_unscoped_call_on_a_multiplexed_gateway_gets_no_token(monkeypatch):
    """With several profiles in one process, an unscoped call must not get the default profile's token."""
    from conftest import REAL_GET_SECRET
    built = {}
    _fake_hermes_modules(monkeypatch, None, built, multiplex=True)
    assert REAL_GET_SECRET("GITHUB_TOKEN") is None and built == {}
    _fake_hermes_modules(monkeypatch, None, built, multiplex=True, override="/profiles/beta")
    assert REAL_GET_SECRET("GITHUB_TOKEN") == "built-/profiles/beta"
