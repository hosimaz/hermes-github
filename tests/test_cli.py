"""`hermes github`: gh as the profile, the git credential helper, clone and setup-repo."""
from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import DECOY, audit_lines, configure, hermes, use

from hermes_github import cli


def write_exe(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def stub_gh(tmp_path, monkeypatch):
    """A `gh` on PATH that records its arguments and the GitHub-related environment it was given."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "gh-calls.jsonl"
    write_exe(bin_dir / "gh", f"""#!{sys.executable}
import json, os, sys
keys = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GH_HOST", "GH_CONFIG_DIR", "GH_PROMPT_DISABLED")
with open({str(record)!r}, "a") as fh:
    fh.write(json.dumps({{"args": sys.argv[1:], "env": {{k: os.environ.get(k) for k in keys}}}}) + "\\n")
sys.exit(int(os.environ.get("STUB_GH_EXIT", "0")))
""")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def calls():
        return [json.loads(x) for x in record.read_text().splitlines()] if record.exists() else []

    return calls


def run(*args):
    return cli.run(list(args))


def test_gh_runs_as_each_profile(stub_gh):
    configure("alpha", token="tok-alpha")
    configure("beta", token="tok-beta")
    for name in ("alpha", "beta"):
        use(name)
        assert run("gh", "pr", "list", "--state", "open", "-R", "o/r") == 0
    first, second = stub_gh()
    assert first["args"] == ["pr", "list", "--state", "open", "-R", "o/r"]
    assert first["env"]["GH_TOKEN"] == "tok-alpha" and second["env"]["GH_TOKEN"] == "tok-beta"
    assert first["env"]["GITHUB_TOKEN"] is None and first["env"]["GH_PROMPT_DISABLED"] == "1"
    # never the machine's ~/.config/gh: a config folder of the profile's own
    assert first["env"]["GH_CONFIG_DIR"] == str(hermes().home("alpha") / "plugin-data" / "github" / "gh")
    assert second["env"]["GH_CONFIG_DIR"] == str(hermes().home("beta") / "plugin-data" / "github" / "gh")
    assert DECOY not in json.dumps(stub_gh())


def test_gh_without_a_token_of_its_own_never_runs(stub_gh, capsys):
    configure("gamma")  # the process env and ~/.config/gh hold someone else's token
    assert run("gh", "pr", "list") == cli.EXIT_CONFIG
    assert stub_gh() == [] and "'gamma'" in capsys.readouterr().err


def test_gh_passes_its_exit_code_and_audits_writes(stub_gh, monkeypatch):
    configure("alpha", token="t")
    assert run("gh", "pr", "view", "7") == 0
    assert run("gh", "--", "pr", "merge", "7", "--squash") == 0
    monkeypatch.setenv("STUB_GH_EXIT", "3")
    assert run("gh", "issue", "close", "9") == 3
    assert [c["args"] for c in stub_gh()][1] == ["pr", "merge", "7", "--squash"]
    log = audit_lines("alpha")
    assert [(e["action"], e["command"], e["exit"]) for e in log] == [("gh", "pr merge", 0), ("gh", "issue close", 3)]
    assert run("gh", "secret", "set", "API_KEY", "--body", "s3cr3t-value", "-R", "o/r") == 3
    assert audit_lines("alpha")[-1]["command"] == "secret set" and audit_lines("alpha")[-1]["repos"] == ["o/r"]
    assert "s3cr3t-value" not in json.dumps(audit_lines("alpha"))
    assert "t" not in {v for e in log for v in e.values() if isinstance(v, str)}


@pytest.mark.parametrize("args", [["auth", "token"], ["auth", "setup-git"], ["auth", "login", "--with-token"],
                                  ["auth", "logout"], ["auth", "switch"]])
def test_gh_commands_that_would_change_or_show_the_login_are_refused(stub_gh, args):
    configure("alpha", token="t")
    assert run("gh", *args) == cli.EXIT_POLICY and stub_gh() == []


@pytest.mark.parametrize("args,allowed", [
    (["pr", "list", "-R", "o/r"], True),
    (["pr", "list", "--repo=x/y"], False),
    (["pr", "list", "-Rx/y"], False),
    (["api", "repos/x/y/issues"], False),
    (["api", "/repos/team/anything/pulls?state=all"], True),
    (["api", "-X", "POST", "repos/x/y/issues", "-f", "title=t"], False),
    (["api", "--method", "POST", "/repos/o/r/issues"], True),
    (["repo", "clone", "x/y"], False),
    (["repo", "view", "https://github.com/o/r"], True),
    (["issue", "list"], True),  # no repository named: the token's own scope is the boundary
])
def test_gh_respects_the_repository_allowlist(stub_gh, args, allowed):
    configure("alpha", token="t", repos="o/r,team/*")
    rc = run("gh", *args)
    assert (rc == 0) is allowed and (len(stub_gh()) == 1) is allowed


def test_gh_on_github_enterprise(stub_gh):
    configure("alpha", "https://ghe.example.com/api/v3", token="tok-ghe")
    assert run("gh", "pr", "list") == 0
    env = stub_gh()[0]["env"]
    assert env["GH_HOST"] == "ghe.example.com" and env["GH_ENTERPRISE_TOKEN"] == "tok-ghe" and env["GH_TOKEN"] is None


def test_gh_missing(monkeypatch, tmp_path):
    configure("alpha", token="t")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert run("gh", "pr", "list") == cli.EXIT_ERROR


def credential(op, text):
    out = io.StringIO()
    assert cli.cmd_credential(op, io.StringIO(text), out) == 0
    return dict(line.split("=", 1) for line in out.getvalue().splitlines())


def test_credential_helper_answers_for_the_profile_only():
    configure("alpha", token="tok-alpha")
    got = credential("get", "protocol=https\nhost=github.com\npath=o/r.git\n\n")
    assert got == {"protocol": "https", "host": "github.com", "username": "x-access-token", "password": "tok-alpha"}
    assert credential("get", "protocol=https\nhost=gitlab.com\n\n") == {}
    assert credential("get", "protocol=http\nhost=github.com\n\n") == {}
    assert credential("store", "protocol=https\nhost=github.com\nusername=u\npassword=p\n\n") == {}
    assert credential("erase", "protocol=https\nhost=github.com\n\n") == {}
    log = audit_lines("alpha")
    assert [(e["action"], e["host"], e.get("path")) for e in log] == [("git-credential", "github.com", "o/r.git")]
    assert "tok-alpha" not in json.dumps(log)


def test_credential_helper_without_a_token_stops_git(capsys):
    configure("gamma")
    assert credential("get", "protocol=https\nhost=github.com\n\n") == {"quit": "1"}
    assert "'gamma'" in capsys.readouterr().err


def test_parser_hands_everything_after_gh_to_gh():
    parsed = cli.build_parser().parse_args(["gh", "pr", "create", "--title", "x", "-d", "--help"])
    assert parsed.gh_args == ["pr", "create", "--title", "x", "-d", "--help"]


# --------------------------------------------------------------------------- #
# git: a real git, with a machine-wide credential helper that answers as someone else
# --------------------------------------------------------------------------- #
@pytest.fixture
def machine_git(tmp_path, monkeypatch):
    if not shutil_which("git"):
        pytest.skip("git not installed")
    machine = write_exe(tmp_path / "machine-helper", "#!/bin/sh\ncat >/dev/null\n"
                                                 "[ \"$1\" = get ] && printf 'username=machine\\npassword=MACHINE\\n'\n")
    gconf = tmp_path / "gitconfig"
    gconf.write_text(f'[credential "https://github.com"]\n\thelper =\n\thelper = !{machine}\n'
                     '[user]\n\tname = Machine\n\temail = machine@example.test\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gconf))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    # `hermes` as git will call it: answers with the token of the profile named by -p
    fake_hermes = write_exe(tmp_path / "hermes", f"""#!{sys.executable}
import sys
args = sys.argv[1:]
profile = args[args.index("-p") + 1]
sys.stdin.read()
if profile == "gamma":
    print("quit=1")
else:
    print("username=x-access-token"); print(f"password=TOKEN-{{profile}}")
""")
    monkeypatch.setenv("HERMES_GITHUB_HERMES_BIN", str(fake_hermes))
    return tmp_path


def shutil_which(name):
    import shutil
    return shutil.which(name)


def fill(repo: Path):
    return subprocess.run(["git", "credential", "fill"], cwd=repo, input="protocol=https\nhost=github.com\n\n",
                          capture_output=True, text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def test_setup_repo_makes_git_authenticate_as_the_profile(machine_git, capsys):
    repo = machine_git / "work"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/o/r.git"], cwd=repo, check=True)
    assert "password=MACHINE" in fill(repo).stdout  # before: the machine's helper
    configure("alpha", token="tok", git_name="Alpha Bot", git_email="alpha@example.test")
    assert run("setup-repo", str(repo)) == 0
    after = fill(repo)
    assert "password=TOKEN-alpha" in after.stdout and "MACHINE" not in after.stdout
    cfg = lambda k: subprocess.run(["git", "config", k], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert cfg("user.name") == "Alpha Bot" and cfg("user.email") == "alpha@example.test"
    assert cfg("hermes-github.profile") == "alpha"
    # running it again does not stack helpers
    assert run("setup-repo", str(repo)) == 0
    helpers = subprocess.run(["git", "config", "--local", "--get-all", "credential.https://github.com.helper"],
                             cwd=repo, capture_output=True, text=True).stdout.splitlines()
    assert len(helpers) == 1 and "-p alpha github credential" in helpers[0]
    # other repositories on the machine are untouched
    other = machine_git / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    assert "password=MACHINE" in fill(other).stdout


def test_a_repo_bound_to_a_profile_without_a_token_fails_closed(machine_git):
    repo = machine_git / "work"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    configure("gamma", token="placeholder")  # setup needs a token; the helper later finds none
    assert run("setup-repo", str(repo)) == 0
    out = fill(repo)
    assert out.returncode != 0 and "MACHINE" not in out.stdout


def test_setup_repo_checks(machine_git, capsys, tmp_path):
    configure("alpha", token="t", repos="o/r")
    plain = machine_git / "plain"
    plain.mkdir()
    assert run("setup-repo", str(plain)) == cli.EXIT_USAGE
    other = machine_git / "otherrepo"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/x/y.git"], cwd=other, check=True)
    assert run("setup-repo", str(other)) == cli.EXIT_POLICY
    ssh = machine_git / "ssh"
    subprocess.run(["git", "init", "-q", str(ssh)], check=True)
    subprocess.run(["git", "remote", "add", "origin", "git@github.com:o/r.git"], cwd=ssh, check=True)
    assert run("setup-repo", str(ssh)) == 0 and "not HTTPS" in capsys.readouterr().out


def test_clone(machine_git, monkeypatch):
    configure("alpha", token="t", repos="o/*", git_email="alpha@example.test")
    seen = []
    real_run = subprocess.run

    def runner(cmd, **kw):
        seen.append(cmd)
        if "clone" in cmd:  # no network: stand in for the clone itself
            real_run(["git", "init", "-q", cmd[-1]], check=True)
            return subprocess.CompletedProcess(cmd, 0)
        return real_run(cmd, **kw)

    monkeypatch.chdir(machine_git)
    assert cli.cmd_clone(cli.account.require(), "o/r", "", "dev", 1, runner=runner) == 0
    clone = seen[0]
    assert clone[:5] == ["git", "-c", "credential.helper=", "-c",
                         f"credential.https://github.com.helper=!{os.environ['HERMES_GITHUB_HERMES_BIN']} -p alpha "
                         "github credential"]
    assert clone[5:] == ["clone", "--branch", "dev", "--depth", "1", "--", "https://github.com/o/r.git",
                         str(machine_git / "r")]
    assert "password=TOKEN-alpha" in fill(machine_git / "r").stdout
    assert audit_lines("alpha")[-1]["action"] == "clone"
    with pytest.raises(cli.PolicyError):
        cli.cmd_clone(cli.account.require(), "x/y", runner=runner)
    assert cli.cmd_clone(cli.account.require(), "o/r", str(machine_git), runner=runner) == cli.EXIT_USAGE


def test_clone_through_the_cli_reports_policy_errors(machine_git):
    configure("alpha", token="t", repos="o/*")
    assert run("clone", "x/y") == cli.EXIT_POLICY
    configure("gamma")
    assert run("clone", "o/r") == cli.EXIT_CONFIG


def test_install_subagent_skill(tmp_path, capsys):
    dest = tmp_path / "skills"
    assert run("install-subagent-skill", "--dest", str(dest)) == 0
    skill = dest / "github-agent" / "SKILL.md"
    assert "source: hermes-github" in skill.read_text()
    assert run("install-subagent-skill", "--dest", str(dest)) == 0  # ours: replaced
    skill.write_text("someone else's")
    assert run("install-subagent-skill", "--dest", str(dest)) == cli.EXIT_ERROR
    assert run("install-subagent-skill", "--dest", str(dest), "--force") == 0


def test_status_and_version(fake, capsys):
    fake.users = {"t": "alpha-bot"}
    configure("alpha", fake.url, token="t")
    assert run("version") == 0
    assert run("status", "--json") == 0
    out = capsys.readouterr().out
    assert '"login": "alpha-bot"' in out
    assert run("status") == 0 and "alpha-bot" in capsys.readouterr().out
    use("nobody")
    with pytest.raises(SystemExit) as info:
        cli.handle(cli.build_parser().parse_args(["status"]))
    assert info.value.code == cli.EXIT_CONFIG


def test_setup(fake, monkeypatch, capsys):
    fake.users = {"tok-new": "alpha-bot"}
    configure("alpha", fake.url)
    answers = iter(["o/*", "n", "Alpha", "alpha@example.test"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "tok-new")
    saved = {}

    def save(name, value):
        saved[name] = value
        hermes().secrets.setdefault("alpha", {})[name] = value
        return True

    monkeypatch.setattr(cli, "_save_secret", save)
    assert cli.cmd_setup() == 0
    assert saved == {"GITHUB_TOKEN": "tok-new"}
    assert hermes().settings["alpha"]["repos"] == "o/*" and hermes().settings["alpha"]["allow_write"] is False
    assert "alpha-bot" in capsys.readouterr().out
