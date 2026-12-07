# Changelog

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
