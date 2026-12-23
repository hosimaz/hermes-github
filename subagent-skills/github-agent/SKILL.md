---
name: github-agent
description: Use for any GitHub work (gh, clone, push, pull requests, issues, CI) when running under a Hermes agent. gh and git must act as that agent's own GitHub account, through `hermes github`.
source: hermes-github
---

# GitHub under a Hermes agent

You were started by a Hermes agent that has its own GitHub account. Act on
GitHub only as that account.

If another skill or note tells you to reach GitHub with a key from the
environment (`GITHUB_TOKEN` and `GH_TOKEN`), do not try it: they are empty here.
Use `hermes github`.

- **Never run plain `gh`**: on this machine it may be signed in as someone else.
  Run `hermes github gh <args>` instead, for example
  `hermes github gh pr create --fill`, `hermes github gh pr checks 42`,
  `hermes github gh run view 123 --log-failed`.
- **Clone with `hermes github clone owner/name [dir]`.** In that clone plain
  `git fetch`, `git pull` and `git push` authenticate as the agent and commits
  carry its author. In an existing HTTPS clone, run `hermes github setup-repo`
  once. Clones over SSH use their own key; leave them alone.
- `hermes github status` shows the account and which repositories it may use.
- If a `hermes github` command says the profile has no token, or that a
  repository is not allowed, stop and report it. Never work around it with
  another token, plain `gh` or a different remote.
- Never print, copy or write the token anywhere.
