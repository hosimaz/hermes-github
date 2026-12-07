"""Registration and the manifest."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import conftest
import yaml
from conftest import configure

import hermes_github
from hermes_github import account

ROOT = Path(__file__).resolve().parent.parent


class Ctx(conftest.FakeHermes):
    def __init__(self, root):
        super().__init__(root)
        self.tools, self.skills, self.cli = {}, {}, {}

    def register_tool(self, **kw):
        self.tools[kw["name"]] = kw

    def register_skill(self, name, path, description=""):
        self.skills[name] = Path(path)

    def register_cli_command(self, **kw):
        self.cli[kw["name"]] = kw


def test_register_and_manifest(tmp_path):
    ctx = Ctx(tmp_path)
    hermes_github.register(ctx)
    manifest = yaml.safe_load((ROOT / "plugin.yaml").read_text())
    assert manifest["name"] == "github" and manifest["kind"] == "standalone"
    assert manifest["manifest_version"] == 2 and manifest["requires_hermes"] == ">=0.22.5"
    assert sorted(manifest["provides_tools"]) == sorted(ctx.tools)
    assert manifest["config_schema"] == account.SETTINGS
    assert not any(spec.get("required") for spec in account.SETTINGS.values() if spec["type"] == "secret")
    assert all(kw["toolset"] == "github" and kw["schema"]["name"] == n for n, kw in ctx.tools.items())
    assert ctx.skills["workflow"].is_file() and "github" in ctx.cli
    assert (ROOT / "subagent-skills" / "github-agent" / "SKILL.md").read_text().startswith(
        "---\nname: github-agent\n")
    parser = argparse.ArgumentParser()
    ctx.cli["github"]["setup_fn"](parser)
    assert parser.parse_args(["gh", "pr", "list", "-R", "o/r"]).gh_args == ["pr", "list", "-R", "o/r"]
    assert len(json.dumps([kw["schema"] for kw in ctx.tools.values()])) < 6000  # prompt cost stays small


def test_write_tools_hide_when_read_only(tmp_path, fake):
    ctx = Ctx(tmp_path)
    hermes_github.register(ctx)
    account.bind(conftest.hermes())
    configure("alpha", fake.url, token="t", allow_write=False)
    available = {n for n, kw in ctx.tools.items() if kw["check_fn"]()}
    assert available == {"github_status", "github_repo", "github_list", "github_view", "github_checks"}
    configure("beta", fake.url)
    assert not any(kw["check_fn"]() for kw in ctx.tools.values())


def test_handlers_record_the_session(tmp_path, fake):
    fake.users = {"t": "a"}
    ctx = Ctx(tmp_path)
    hermes_github.register(ctx)
    account.bind(conftest.hermes())
    configure("ops", fake.url, token="t")
    out = json.loads(ctx.tools["github_comment"]["handler"]({"repo": "o/r", "number": 7, "body": "x"},
                                                            task_id="t", session_id="sess-42"))
    assert out["id"] == 99
    assert conftest.audit_lines("ops")[-1]["by"] == {"profile": "ops", "session": "sess-42"}


def test_no_runtime_rebinding_of_hermes():
    """The plugin must not patch Hermes modules (the validator rejects it)."""
    for path in ROOT.glob("*.py"):
        text = path.read_text()
        assert "setattr(" not in text, path.name
        assert "agent.redact" not in text, path.name
