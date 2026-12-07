"""``hermes github …``: this profile's own GitHub account, from a shell.

Hermes keeps ``GITHUB_TOKEN`` and ``GH_TOKEN`` out of every command the agent
runs, on purpose, so a plain ``gh`` or ``git`` in the agent's terminal can only
use whatever account is signed in on the machine. These commands run inside
Hermes, read the profile's own token the way the tools do, and hand it to
exactly one child:

* ``hermes github gh …`` runs ``gh`` signed in as this profile. The token is set
  only in that ``gh`` process (and the ``git`` it starts), with a ``gh`` config
  folder of the profile's own, so the machine's ``gh`` login is never used.
* ``hermes github clone owner/name`` clones over HTTPS and sets the clone up so
  that every later ``git fetch``/``push`` in it authenticates as this profile,
  through ``hermes -p <profile> github credential`` (a git credential helper),
  and commits with the profile's git author.
* ``hermes github setup-repo [PATH]`` does the same for an existing clone.

With no token of its own, a profile gets an error, never another account.

Exit codes: 0 ok · 1 GitHub/API error · 2 usage · 4 not allowed by this agent's
settings · 5 not configured; ``gh`` passes through its own exit code.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import account
from .client import VERSION, GitHubError
from .ops import GitHub, PolicyError, audit

EXIT_ERROR, EXIT_USAGE, EXIT_POLICY, EXIT_CONFIG = 1, 2, 4, 5
PLUGIN_DIR = Path(__file__).resolve().parent
SUBAGENT_SKILL_DIR = PLUGIN_DIR / "subagent-skills" / "github-agent"
SUBAGENT_SKILL_NAME = "github-agent"
_MARKER = "source: hermes-github"

# Never passed on to gh: tokens and settings that would point it at another account.
_GH_ENV_DROP = frozenset({"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST",
                          "GH_CONFIG_DIR"})
# gh commands that would sign in, print the token or change git for everyone on the machine.
_GH_BLOCKED = {("auth", "login"), ("auth", "logout"), ("auth", "refresh"), ("auth", "switch"),
               ("auth", "setup-git"), ("auth", "token")}


def _emit(data: Any) -> None:
    sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")


def _err(message: str) -> None:
    print(f"hermes github: {message}", file=sys.stderr)


def build_parser(p: Optional[argparse.ArgumentParser] = None) -> argparse.ArgumentParser:
    """The ``hermes github`` command tree (on ``p``, or a standalone parser for tests)."""
    p = p or argparse.ArgumentParser(prog="hermes github")
    p.description = ("GitHub as this Hermes profile's own account. Use `hermes -p <profile> github …` for another "
                     "profile.")
    p.epilog = "Exit codes: 0 ok, 1 error, 2 usage, 4 not allowed, 5 not configured; `gh` passes its own through."
    sub = p.add_subparsers(dest="github_command")

    sub.add_parser("setup", help="configure this profile's GitHub account")
    s = sub.add_parser("status", help="account, token, repositories and warnings")
    s.add_argument("--json", action="store_true")
    sub.add_parser("version")
    s = sub.add_parser("gh", help="run gh signed in as this profile: hermes github gh pr list …",
                       prefix_chars="\x00")  # everything after `gh` belongs to gh, flags included
    s.add_argument("gh_args", nargs=argparse.REMAINDER)
    s = sub.add_parser("clone", help="clone a repository so git in it works as this profile")
    s.add_argument("repo", help="owner/name")
    s.add_argument("dir", nargs="?", default="")
    s.add_argument("--branch", "-b", default="")
    s.add_argument("--depth", type=int, default=0)
    s = sub.add_parser("setup-repo", help="make git in an existing HTTPS clone work as this profile")
    s.add_argument("path", nargs="?", default=".")
    s = sub.add_parser("credential", help="git credential helper (git calls this; not for people)")
    s.add_argument("operation", choices=["get", "store", "erase"])
    s = sub.add_parser("install-subagent-skill", help="copy the sub-agent skill for Claude Code / Codex")
    s.add_argument("--dest", action="append", help="skills folder (repeatable; default ~/.claude/skills)")
    s.add_argument("--force", action="store_true", help="replace a github-agent skill this plugin did not install")
    return p


def run_args(args: argparse.Namespace) -> int:
    cmd = getattr(args, "github_command", None) or "status"
    if cmd == "version":
        print(VERSION)
        return 0
    if cmd == "setup":
        return cmd_setup()
    if cmd == "install-subagent-skill":
        dests = [Path(d) for d in (args.dest or [str(Path.home() / ".claude" / "skills")])]
        return cmd_install_subagent_skill(dests, force=args.force)
    if cmd == "credential":
        return cmd_credential(args.operation, sys.stdin, sys.stdout)
    try:
        acct = account.require()
        if cmd == "gh":
            return cmd_gh(acct, list(args.gh_args or []))
        if cmd == "clone":
            return cmd_clone(acct, args.repo, args.dir, args.branch, args.depth)
        if cmd == "setup-repo":
            return cmd_setup_repo(acct, Path(args.path))
        if cmd == "status":
            st = GitHub(acct, via="cli").status()
            if getattr(args, "json", False):
                _emit(st)
            else:
                for k, v in st.items():
                    if k == "warnings":
                        v = "\n" + "\n".join(f"  - {i}" for i in v)
                    elif isinstance(v, (list, dict)):
                        v = json.dumps(v, default=str)
                    print(f"{k + ':':15} {v}")
            return 0
    except account.ConfigError as exc:
        _err(str(exc))
        return EXIT_CONFIG
    except PolicyError as exc:
        _err(f"not allowed: {exc}")
        return EXIT_POLICY
    except GitHubError as exc:
        _err(str(exc))
        return EXIT_ERROR
    except OSError as exc:
        _err(str(exc))
        return EXIT_ERROR
    return EXIT_USAGE  # pragma: no cover - argparse rejects unknown commands


def run(argv: Optional[List[str]] = None) -> int:
    """Parse and run (tests)."""
    return run_args(build_parser().parse_args(argv))


def handle(args: argparse.Namespace) -> None:
    """``hermes github`` entry point. Hermes ignores a command's return value, so exit with it."""
    rc = run_args(args)
    if rc:
        sys.exit(rc)


# --------------------------------------------------------------------------- #
# gh
# --------------------------------------------------------------------------- #
def gh_config_dir() -> Path:
    """A gh config folder of the profile's own (never the machine's ~/.config/gh)."""
    base = account.data_dir()
    folder = (base / "gh") if base is not None else Path(tempfile.mkdtemp(prefix="hermes-github-gh-"))
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:  # pragma: no cover
        pass
    return folder


def gh_env(acct: account.Account, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment for one gh child: this profile's token and nothing that points elsewhere."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if k not in _GH_ENV_DROP}
    env["GH_CONFIG_DIR"] = str(gh_config_dir())
    env["GH_PROMPT_DISABLED"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if acct.is_enterprise:
        env["GH_HOST"] = acct.host
        env["GH_ENTERPRISE_TOKEN"] = acct.token()
    else:
        env["GH_TOKEN"] = acct.token()
    return env


def _gh_repos(args: List[str]) -> List[str]:
    """Repositories a gh command names (best effort: -R/--repo, `gh api repos/…`, `gh repo <verb> X`)."""
    found: List[str] = []
    for i, a in enumerate(args):
        if a in ("-R", "--repo") and i + 1 < len(args):
            found.append(args[i + 1])
        elif a.startswith("--repo="):
            found.append(a.split("=", 1)[1])
        elif a.startswith("-R") and len(a) > 2:
            found.append(a[2:])
    positional = [a for a in args if not a.startswith("-")]
    if positional[:1] == ["api"]:
        for word in positional[1:]:  # the path may follow flag values such as `-X POST`
            path = word.lstrip("/")
            if path.startswith("repos/"):
                bits = path.split("/")
                if len(bits) >= 3:
                    found.append(f"{bits[1]}/{bits[2].split('?')[0]}")
    if positional[:1] == ["repo"] and len(positional) > 2 and positional[1] in (
            "view", "clone", "fork", "edit", "delete", "archive", "unarchive", "rename", "sync", "set-default"):
        found.append(positional[2])
    return [r.removeprefix("https://github.com/").removesuffix(".git") for r in found if "/" in r]


def cmd_gh(acct: account.Account, args: List[str], runner=subprocess.run) -> int:
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        _err("give gh's arguments: hermes github gh pr list")
        return EXIT_USAGE
    words = [a for a in args if not a.startswith("-")]
    if tuple(words[:2]) in _GH_BLOCKED:
        _err(f"`gh {' '.join(words[:2])}` is not available here: this profile is signed in through Hermes with its "
             "own token (`hermes github setup` changes it), so gh must not be signed in, out or switched here.")
        return EXIT_POLICY
    for repo in _gh_repos(args):
        if not acct.repo_allowed(repo):
            _err(f"not allowed: {repo} is not one of the repositories this agent may work on "
                 f"(the repos setting allows: {', '.join(acct.repos)})")
            return EXIT_POLICY
    gh = shutil.which("gh")
    if not gh:
        _err("the GitHub CLI (gh) is not installed; the github_ tools still work")
        return EXIT_ERROR
    env = gh_env(acct)
    rc = runner([gh, *args], env=env).returncode
    if _is_write(words):
        # the command and repositories only: arguments can carry secrets (`gh secret set --body …`, `-f k=v`)
        audit(acct, {"action": "gh", "via": "cli", "command": " ".join(words[:2]),
                     **({"repos": sorted(set(repos))} if (repos := _gh_repos(args)) else {}), "exit": rc})
    return rc


_READ_VERBS = {"list", "view", "status", "diff", "checks", "search", "browse", "download", "watch", "logs"}


def _is_write(words: List[str]) -> bool:
    """Whether a gh command may change something (audited); reads are not logged."""
    if not words:
        return False
    if words[0] == "api":
        return True  # a method flag decides; log every raw API call
    if words[0] in ("search", "status", "browse", "--version", "version", "help"):
        return False
    return not (len(words) > 1 and words[1] in _READ_VERBS)


# --------------------------------------------------------------------------- #
# git
# --------------------------------------------------------------------------- #
def helper_command(profile: str) -> str:
    return f"!{account.hermes_command()} -p {profile} github credential"


def _git(args: List[str], cwd: Optional[Path] = None, runner=subprocess.run, **kw) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _GH_ENV_DROP}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return runner(["git", *args], cwd=str(cwd) if cwd else None, env=env, **kw)


def configure_repo(acct: account.Account, path: Path, runner=subprocess.run) -> List[str]:
    """Bind a clone to this profile: its own credential helper (the machine's are cleared for this repo only)
    and, if set, the profile's git author. Returns what was set."""
    done = []
    url_key = f"credential.https://{acct.host}.helper"
    for key in ("credential.helper", url_key):
        _git(["config", "--local", "--unset-all", key], path, runner)
    # An empty helper clears every helper git collected from the machine's config before this one.
    _git(["config", "--local", "--add", "credential.helper", ""], path, runner, check=True)
    _git(["config", "--local", "--add", url_key, helper_command(acct.profile)], path, runner, check=True)
    _git(["config", "--local", "credential.useHttpPath", "false"], path, runner, check=True)
    _git(["config", "--local", "hermes-github.profile", acct.profile], path, runner, check=True)
    done.append(f"git in this clone authenticates to {acct.host} as the Hermes profile '{acct.profile}'")
    if acct.git_name:
        _git(["config", "--local", "user.name", acct.git_name], path, runner, check=True)
    if acct.git_email:
        _git(["config", "--local", "user.email", acct.git_email], path, runner, check=True)
    if acct.git_name or acct.git_email:
        done.append(f"commits are authored as {acct.git_name} <{acct.git_email}>")
    return done


def cmd_clone(acct: account.Account, repo: str, dest: str = "", branch: str = "", depth: int = 0,
              runner=subprocess.run) -> int:
    name = GitHub(acct, via="cli", client=_NoClient()).repo(repo)
    target = Path(dest or name.split("/")[1]).expanduser().resolve()
    if target.exists() and any(target.iterdir()):
        _err(f"{target} already exists and is not empty")
        return EXIT_USAGE
    helper = helper_command(acct.profile)
    args = ["-c", "credential.helper=", "-c", f"credential.https://{acct.host}.helper={helper}", "clone"]
    if branch:
        args += ["--branch", branch]
    if depth:
        args += ["--depth", str(depth)]
    args += ["--", f"https://{acct.host}/{name}.git", str(target)]
    rc = _git(args, None, runner).returncode
    audit(acct, {"action": "clone", "via": "cli", "repo": name, "dir": str(target), "exit": rc})
    if rc:
        return rc
    for line in configure_repo(acct, target, runner):
        print(line)
    print(f"cloned {name} into {target}")
    return 0


def cmd_setup_repo(acct: account.Account, path: Path, runner=subprocess.run) -> int:
    path = path.expanduser().resolve()
    top = _git(["rev-parse", "--show-toplevel"], path, runner, capture_output=True, text=True)
    if top.returncode:
        _err(f"{path} is not a git repository")
        return EXIT_USAGE
    root = Path(top.stdout.strip())
    remote = _git(["remote", "get-url", "origin"], root, runner, capture_output=True, text=True).stdout.strip()
    prefix = f"https://{acct.host}/"
    if remote and not remote.startswith(prefix):
        print(f"note: origin is {remote}, not HTTPS on {acct.host}; git uses its own setup (an SSH key, for example) "
              "for it. Only HTTPS remotes on that host use this profile's token.")
    elif remote:
        repo = remote[len(prefix):].removesuffix(".git").strip("/")
        if not acct.repo_allowed(repo):
            _err(f"not allowed: {repo} is not one of the repositories this agent may work on")
            return EXIT_POLICY
    for line in configure_repo(acct, root, runner):
        print(line)
    audit(acct, {"action": "setup-repo", "via": "cli", "dir": str(root), "remote": remote})
    return 0


class _NoClient:
    """Clone checks only the repository name; it needs no API call."""


def cmd_credential(operation: str, stdin, stdout) -> int:
    """git's credential helper protocol. Answers only for this profile's own host, only over https."""
    request: Dict[str, str] = {}
    for line in stdin:
        line = line.rstrip("\n")
        if not line:
            break
        key, _, value = line.partition("=")
        request[key] = value
    if operation != "get":
        return 0  # nothing is stored or erased: the token lives in the profile's secrets
    acct = account.resolve()
    host = request.get("host", "").lower()
    if request.get("protocol") != "https" or host != acct.host:
        return 0  # not ours: let git carry on
    token = acct.token_or_none()
    if not token:
        print(f"hermes github: {account.not_configured_message(acct.profile)}", file=sys.stderr)
        stdout.write("quit=1\n")  # stop git here, never fall through to another account
        return 0
    stdout.write(f"protocol=https\nhost={host}\nusername=x-access-token\npassword={token}\n")
    stdout.flush()
    audit(acct, {"action": "git-credential", "via": "git", "host": host,
                 **({"path": request["path"]} if request.get("path") else {})})
    return 0


# --------------------------------------------------------------------------- #
# setup
# --------------------------------------------------------------------------- #
def _save_secret(name: str, value: str) -> bool:
    """Store a secret in the active profile's .env with Hermes' own writer."""
    try:
        from hermes_cli.config import save_env_value
    except Exception:
        return False
    try:
        save_env_value(name, value)
        return True
    except Exception as exc:
        print(f"could not save {name}: {exc}", file=sys.stderr)
        return False


def cmd_setup() -> int:
    ctx = account._CTX
    if ctx is None or not callable(getattr(ctx, "set_config", None)):
        print("hermes github setup must run inside Hermes (`hermes [-p <profile>] github setup`).", file=sys.stderr)
        return EXIT_CONFIG
    print(f"GitHub account for the Hermes profile '{account.profile_name()}'")
    print("Best: a GitHub account of the agent's own and a fine-grained personal access token limited to the")
    print("repositories it works on (Contents, Issues, Pull requests: read and write; Metadata: read).\n")
    token = getpass.getpass("Token (hidden; empty keeps the current one): ").strip()
    repos = input("Repositories it may work on (owner/name or owner/*, comma-separated; empty = any its token "
                  "reaches): ").strip()
    write = (input("Allow it to open issues and pull requests, comment and review? [Y/n]: ").strip().lower() or "y")
    name = input("Git author name for its commits (empty = leave git's own): ").strip()
    email = input("Git author email (verified on its GitHub account): ").strip()
    ctx.set_config("repos", repos)
    ctx.set_config("allow_write", not write.startswith("n"))
    ctx.set_config("git_name", name)
    ctx.set_config("git_email", email)
    if token and not _save_secret(account.TOKEN_ENV, token):
        print(f"\nSet {account.TOKEN_ENV} in this profile's .env yourself; it was not saved.", file=sys.stderr)
        return EXIT_CONFIG
    if not account.resolve().has_token:
        print(f"No token yet: set {account.TOKEN_ENV} in this profile's .env.", file=sys.stderr)
        return EXIT_CONFIG
    print("\nSaved: settings in plugins.entries.github.settings, the token in this profile's .env.")
    print("Testing...\n")
    return run(["status"])


def cmd_install_subagent_skill(dests: List[Path], force: bool = False) -> int:
    for dest in dests:
        target = dest.expanduser() / SUBAGENT_SKILL_NAME
        if target.exists():
            skill = target / "SKILL.md"
            ours = skill.exists() and _MARKER in skill.read_text(encoding="utf-8", errors="replace")
            if not ours and not force:
                print(f"{target} exists and was not installed by this plugin; leaving it alone "
                      "(re-run with --force to replace it)", file=sys.stderr)
                return EXIT_ERROR
            shutil.rmtree(target)
        shutil.copytree(SUBAGENT_SKILL_DIR, target)
        print(f"installed {target}")
    return 0
