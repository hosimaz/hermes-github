# GitHub plugin for Hermes Agent

Give each [Hermes](https://github.com/NousResearch/hermes-agent) agent its **own** GitHub account. The agent reads and opens issues and pull requests, reviews, and checks CI with tools. In its terminal, `gh` and `git` work as that same account, and so do the coding agents it starts (Claude Code, Codex). A profile without a token of its own gets an error. It never falls back to whatever account the machine is signed in as.

> A community plugin, not affiliated with Nous Research or GitHub.

Tested against api.github.com and in Hermes v0.22.5 with several profiles: as separate processes, and on one gateway serving them all. Needs Hermes **v0.22.5 or later** and, for the terminal commands, the [GitHub CLI](https://cli.github.com) and git. Pure Python standard library: nothing to install.

**Contents**

- [Why a plugin](#why-a-plugin)
- [What the agent gets](#what-the-agent-gets)
- [Set it up](#set-it-up)
- [Several agents on one machine](#several-agents-on-one-machine)
- [Settings](#settings)
- [Security](#security)
- [Troubleshooting](#troubleshooting)

---

## Why a plugin

Hermes keeps `GITHUB_TOKEN` and `GH_TOKEN` out of every command an agent runs, on purpose, and nothing (not a skill, not `terminal.env_passthrough`) can put them back. So in an agent's terminal, plain `gh` and `git` can only use what is signed in on the machine: `~/.config/gh` and the global git credential helper. When several agents share one machine and one Unix user, they all act as that one account.

This plugin reads each profile's own token through Hermes and hands it to exactly one process at a time: the tool call, the `gh` it runs, or the git that asked for a credential.

## What the agent gets

**Tools** (toolset `github`). The write tools disappear when `allow_write` is off.

| Tool | Does |
|---|---|
| `github_status` | Which account and token, which repositories it may use, rate limit, warnings. |
| `github_repo` | A repository: default branch, visibility, the agent's permissions. |
| `github_list` | Issues or pull requests, most recently updated first. |
| `github_view` | One issue or pull request: body, newest comments, and for a PR its branches, mergeability, size and reviews. |
| `github_checks` | CI check runs and commit statuses of a PR or ref, with an overall passing / failing / pending. |
| `github_create_issue` · `github_comment` · `github_create_pr` · `github_review` | Write, as the agent's account. Every write is audited. |

**`hermes github` commands** for the agent's terminal and its coding sub-agents:

```bash
hermes github gh pr list -R owner/name          # gh, signed in as this profile
hermes github gh run view 123 --log-failed
hermes github clone owner/name                  # then plain git fetch/pull/push work as this profile
hermes github setup-repo                        # the same for an existing HTTPS clone
hermes github status
```

- `hermes github gh …` runs `gh` with the profile's token in that one process and a `gh` config folder of the profile's own. The machine's `gh` login is never used. `gh auth login|logout|refresh|switch|token|setup-git` are refused, so an agent cannot switch accounts or rewrite git's global config by accident. They are guard rails, not secrecy: an agent with a shell can always get its own token (git's credential helper hands it out by design).
- `hermes github clone` and `setup-repo` set up a clone so git in it asks `hermes -p <profile> github credential` for credentials. The machine's credential helpers are cleared **for that clone only**, and the profile's git author is set. Other repositories on the machine are untouched. A clone over SSH keeps using its SSH key.

**Two skills**:
- `github:workflow` teaches the Hermes agent which route to use, and never to run plain `gh`.
- `subagent-skills/github-agent` teaches coding agents the same. Install it with `hermes github install-subagent-skill`.

**Commands for you**: `hermes github setup | status | install-subagent-skill`.

## Set it up

1. **A GitHub account for the agent.** Commits, comments and reviews show who did them, so give each agent an account of its own. Add it to the organisation or repositories it works on with the least role that does the job.
2. **A fine-grained personal access token** on that account, limited to those repositories. Typical permissions: *Contents*, *Issues* and *Pull requests* read and write; *Metadata* read; *Actions* read to see CI logs. Leave out anything administrative. A classic token works too, but it reaches every repository the account can, and `github_status` warns about it.
3. **Install and enable the plugin** for the profile:

   ```bash
   hermes plugins install hosimaz/hermes-github
   hermes -p echo plugins enable github
   ```

4. **Configure the profile**:

   ```bash
   hermes -p echo github setup      # asks for the token, repositories, writes on/off, git author
   ```

   Or by hand: `GITHUB_TOKEN` in that profile's `.env` (or a secret source), and settings with
   `hermes -p echo config set plugins.entries.github.settings.repos "my-org/*"`.

5. **Check it**: `hermes -p echo github status` shows the login.

The token must be the profile's **own**: in its `.env`, a secret source such as a vault, or Hermes' managed values. The plugin does not read `GITHUB_TOKEN` from the process environment. A token exported in a shell, or set by systemd for the whole gateway, is not the profile's and is ignored.

## Installing and updating

Let Hermes install the plugin, so it knows where the plugin came from. Install it without `--ref`: it then follows this repository, and `update` moves it to the latest version.

```bash
hermes plugins install hosimaz/hermes-github --enable
hermes plugins check-updates
hermes plugins update github
```

Restart the gateway after installing or updating (`hermes gateway restart`).

- **Run the latest version.** Only the latest release is supported; [CHANGELOG.md](CHANGELOG.md) says what each one changed.
- **Installed earlier with `--ref` or from a pack file?** That install is pinned, and `update` leaves it alone. Reinstall it once without `--ref`, and it follows the repository from then on: `hermes plugins install hosimaz/hermes-github --force --enable`.
- **Per profile:** Hermes installs into the profile it runs for and tracks the version there. Add `-p <profile>` to each command for every profile that should have the plugin.
- **A folder you copied or symlinked** into `plugins/` loads, but Hermes does not track it and will not install over it: delete the copy or link first, then install. For a git clone you made yourself, `hermes plugins adopt github` starts tracking it.

---

## Several agents on one machine

Each profile has its own token, settings, `gh` config folder and audit log under its `plugin-data/github/`. On a gateway serving several profiles, a tool call, `hermes github …` in an agent's terminal, and git in a clone that agent set up all resolve to that agent's profile. A profile without a token gets *"GitHub is not configured for the Hermes profile …"*, and git in a clone bound to it stops instead of asking another helper.

Plain `gh` and plain `git` outside prepared clones still use whatever the machine is signed in as. The skills tell agents not to use them. If the machine's own login is not meant for the agents, sign it out (`gh auth logout`) or give it a read-only account.

## Settings

Per profile, in `config.yaml` under `plugins.entries.github.settings` (the Desktop app shows them as a form):

| Setting | Default | Meaning |
|---|---|---|
| `repos` | *(empty: any the token reaches)* | `owner/name` or `owner/*`, comma-separated. Applies to the tools, `clone`, `setup-repo`, and `gh` commands that name a repository (`-R`, `gh api repos/…`, `gh repo <verb> X`). |
| `allow_write` | `true` | Off: the write tools are hidden and refuse. (`hermes github gh` can still write if the token allows it: scope the token.) |
| `git_name`, `git_email` | *(empty)* | Commit author in clones the plugin prepares. Use an email verified on the agent's account so commits link to it. |
| `api_url` | `https://api.github.com` | For GitHub Enterprise Server: `https://HOST/api/v3`. |
| `max_chars` | `30000` | Most characters of one tool result. |
| `timeout` | `60` | Seconds to wait for GitHub. |
| `audit_log` | `true` | Log writes, `gh` commands that may write, clones and credential hand-outs to `plugin-data/github/audit.log`, with the profile and session. Never the token. |

Secret: `GITHUB_TOKEN` (or `GH_TOKEN`).

## Security

- The token goes only in the `Authorization` header, only to the configured API's scheme, host and port. A redirect elsewhere is refused.
- It is never in a tool result, an error, a log line or a command line. `gh` gets it in its environment and git gets it through the credential-helper protocol. The audit log records `gh` commands by name and repository only, since arguments can carry secrets.
- An agent with a shell can obtain its own token (`hermes github credential get`), as git must. What it cannot do through the plugin is obtain another profile's.
- Hermes hides `GITHUB_TOKEN` and `GH_TOKEN` from the commands the agent runs. Skills from before the plugin that call GitHub with `GITHUB_TOKEN` or `GH_TOKEN` from the terminal fail. The plugin tells the agent so when it opens such a skill or runs such a command; to clean up for good, remove those skills from the profile's `skills/` folder, or point them at the `github_*` tools.
- The `repos` setting is a guard rail for the agent, not a security boundary. The token's own scope is the boundary, so use a fine-grained token limited to the agent's repositories.
- Agents sharing one Unix user can read each other's files, including `.env`. Separate OS users are the hard boundary.
- Issue and PR text is marked as untrusted in tool results.

See [SECURITY.md](SECURITY.md) to report a problem.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `not configured for the Hermes profile 'x'` | No `GITHUB_TOKEN` in that profile's own `.env` or secret source. A token in the shell or the gateway's environment does not count. |
| `git push` asks for a password or fails in a clone | The clone was not prepared: run `hermes github setup-repo` in it. Check `git config --local --get-all credential.https://github.com.helper`. |
| `gh` acts as the wrong account | Plain `gh` was used. Use `hermes github gh …`. |
| `not one of the repositories this agent may work on` | The `repos` setting. |
| `GitHub rejected this profile's token` | Expired or revoked. Fine-grained tokens expire; `github_status` shows when. |
