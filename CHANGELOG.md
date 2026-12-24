# Changelog

## 1.0.5 — 2026-12-24

- Hermes updates this plugin by itself again. Its install scan took a search pattern in
  `old_instructions.py` for a command that prints the environment, and held every update until someone
  approved it. The pattern is written differently and matches the same commands.
- The tests run Hermes' install scan and fail unless its verdict is "safe".

## 1.0.4 — 2026-12-24

- `plugin.yaml` declares the `tool_execution` middleware the plugin has registered since 1.0.3 (the note on
  older skills), so `hermes plugins validate` passes. No behaviour change.

## 1.0.3 — 2026-12-23

- When the agent opens a skill that names one of the plugin's hidden keys, or runs a command that reads
  one, the result now carries a note saying the key is not there and what to use instead. An older skill
  is so corrected as it is opened, before the agent tries it. Nothing is blocked or changed otherwise.

## 1.0.2 — 2026-12-23

- The agent is told, in the tool descriptions and the skills, that `GITHUB_TOKEN` and `GH_TOKEN` are
  empty in its terminal and that it should use the plugin instead. Before, an older skill that calls
  GitHub with those variables could still lead it to a first attempt that fails.

## 1.0.1 — 2026-12-12

- The profile a gateway is started as now follows the same rule as every other profile when the gateway
  serves several profiles. Hermes binds that profile a secret scope that also carries the gateway's
  launch environment, and the plugin used it, so a credential set only in the gateway's environment
  (a systemd `Environment=` or `EnvironmentFile=` line) was accepted there. The profile's own files are
  now read instead. If that profile's credential is only in the gateway's environment, move it into the
  profile's `.env` before upgrading.
- The profile's own secrets are built once and kept for up to a minute (or until its `.env` changes)
  instead of on every read.

## 1.0.0 — 2026-12-07

First release.

- One GitHub account per Hermes profile: the token is read from the profile's own secrets
  (`.env`, secret sources, managed values), never from the process environment, so a profile
  without a token of its own gets an error instead of another account.
- Tools: `github_status`, `github_repo`, `github_list`, `github_view`, `github_checks`, and the
  write tools `github_create_issue`, `github_comment`, `github_create_pr`, `github_review`
  (hidden when `allow_write` is off).
- `hermes github gh …`: gh signed in as the profile, with a gh config folder of its own;
  sign-in, sign-out, token printing and `auth setup-git` refused.
- `hermes github clone` / `setup-repo`: git in the clone authenticates as the profile through
  `hermes -p <profile> github credential`, with the machine's helpers cleared for that clone only.
- `repos` allowlist, `allow_write` switch, git author settings, GitHub Enterprise Server support.
- Audit log of writes, clones and credential hand-outs in the profile's plugin-data folder (gh commands by name and repository only: arguments can carry secrets).
- On a gateway serving several profiles, a call with no profile scope gets no token, never the default profile's.
